# -*- coding: utf-8 -*-
"""Turkish123 - Kodi video add-on for Turkish TV series (English subtitles).

Data flow (verified 2026-12-02):

  Browse / search / genres  ->  WordPress REST API
      https://theturkish123.com/wp-json/wp/v2/mp_show
          ?search=<term>          full text search over shows
          ?orderby=title&order=asc  A-Z
          ?mp_genre=<term id>       shows in one genre
      Titles come back as SEO-heavy strings ("... In English Subtitles: Story,
      Cast & Episodes"), so they are trimmed back to the show name.

  Episodes of a show  ->  scrape the show page
      <nav id="mp-series-reference-episodes-grid">
        <a class="mp-series-reference-episode" href=".../episode/<slug>/">
          <span>Episode 5</span></a> ...
      The REST API cannot filter episodes by show (mp_collection is empty), and
      the grid is server-rendered, so it is the reliable source. Links arrive
      newest-first and are re-sorted ascending here.

  Stream  ->  the makkiplay player plugin
      The episode page exposes data-episode-id and a per-page signed token in
          var MakkiPlayEpisodePlayer = { ... "frameToken":"<expiry>.<hmac>" ... }
      The player JS then loads an iframe with
          admin-ajax.php?action=makkiplay_episode_player_frame
              &episode_id=<id>&source_index=<n>&mptw_token=<token>
      which returns an HTML page holding a JSON blob:
          <script type="application/json" id="mptw-config">{ "url": "<m3u8>", ... }
      The playlist is served from video.twimg.com (X/Twitter amplify_video):
      270p/360p/720p/1080p renditions plus separate audio-only tracks.

  English subtitles
      The site's episodes are *hardsubbed*: the English translation is burned
      into the video, and mptw-config carries "subtitles": [] for these sources.
      Nothing extra is needed to see them. The config does support external
      subtitle tracks, so any entries that do appear are downloaded to the
      add-on data folder and attached to the ListItem as real subtitle files.
"""

import os
import re
import sys
import gzip
import json
import html as html_module
import traceback

import xbmc
import xbmcgui
import xbmcplugin
import xbmcaddon
import xbmcvfs

if sys.version_info.major >= 3:
    from urllib.request import urlopen, Request
    from urllib.parse import parse_qs, urlencode, quote_plus
else:  # pragma: no cover - Kodi 18 and older
    from urllib2 import urlopen, Request
    from urllib import urlencode, quote_plus
    from urlparse import parse_qs

PLUGIN_URL = sys.argv[0]
HANDLE = int(sys.argv[1])

ADDON = xbmcaddon.Addon()
ADDON_ID = ADDON.getAddonInfo('id')
ADDON_PATH = ADDON.getAddonInfo('path')

BASE_URL = 'https://theturkish123.com'
API = BASE_URL + '/wp-json/wp/v2'
FRAME_ENDPOINT = BASE_URL + '/wp-admin/admin-ajax.php?action=makkiplay_episode_player_frame'

USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
HTTP_TIMEOUT = 30
PAGE_SIZE = 30


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log(message, level=xbmc.LOGINFO):
    xbmc.log('Turkish123 - %s' % message, level)


def notify(message, error=False):
    try:
        xbmcgui.Dialog().notification(
            'Turkish123', message,
            xbmcgui.NOTIFICATION_ERROR if error else xbmcgui.NOTIFICATION_INFO,
            5000)
    except Exception:
        pass


def build_url(**params):
    return '%s?%s' % (PLUGIN_URL, urlencode(params))


def _decode_body(response):
    raw = response.read()
    if (response.headers.get('Content-Encoding') or '').lower() == 'gzip':
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    return raw


def _request(url, referer=None, ajax=False):
    headers = {
        'User-Agent': USER_AGENT,
        'Accept-Encoding': 'gzip',
    }
    if referer:
        headers['Referer'] = referer
    if ajax:
        headers['X-Requested-With'] = 'XMLHttpRequest'
    return Request(url, headers=headers)


def fetch_bytes(url, referer=None, ajax=False):
    try:
        response = urlopen(_request(url, referer, ajax), timeout=HTTP_TIMEOUT)
        return _decode_body(response)
    except Exception as exc:
        log('Fetch failed for %s: %s' % (url, exc), xbmc.LOGWARNING)
        return None


def fetch_text(url, referer=None, ajax=False):
    body = fetch_bytes(url, referer, ajax)
    if body is None:
        return None
    return body.decode('utf-8', 'replace')


def fetch_json(url, referer=None):
    body = fetch_bytes(url, referer)
    if not body:
        return None
    try:
        return json.loads(body.decode('utf-8', 'replace'))
    except ValueError as exc:
        log('Bad JSON from %s: %s' % (url, exc), xbmc.LOGWARNING)
        return None


def apply_info(list_item, title=None, plot=None, genres=None,
               season=None, episode=None, year=None):
    """Kodi 19 (setInfo) and Kodi 20+ (getVideoInfoTag) compatible."""
    try:
        tag = list_item.getVideoInfoTag()
    except AttributeError:
        info = {}
        if title:
            info['title'] = title
        if plot:
            info['plot'] = plot
        if genres:
            info['genre'] = genres
        if season is not None:
            info['season'] = season
        if episode is not None:
            info['episode'] = episode
        if year:
            info['year'] = year
        if info:
            list_item.setInfo('video', info)
        return

    if title:
        tag.setTitle(title)
    if plot:
        tag.setPlot(plot)
    if genres:
        try:
            tag.setGenres(genres)
        except AttributeError:
            pass
    if season is not None:
        tag.setSeason(season)
    if episode is not None:
        tag.setEpisode(episode)
    if year:
        try:
            tag.setYear(year)
        except AttributeError:
            pass


def adaptive_available():
    try:
        return xbmc.getCondVisibility('System.HasAddon(inputstream.adaptive)') == 1
    except Exception:
        return True


def _plain(value):
    """Decode HTML entities and strip tags."""
    if not value:
        return ''
    text = re.sub(r'<[^>]+>', ' ', value)
    return re.sub(r'\s+', ' ', html_module.unescape(text)).strip()


_SEO_TAILS = re.compile(
    r'\s+(?:in\s+english\s+subtitles|english\s+subtitles|with\s+english\s+subtitles)'
    r'.*$', re.IGNORECASE)


def clean_title(raw):
    """Trim the SEO tail off show titles.

    The API returns e.g. "Yeraltı Series in English Subtitles by Turkish123:
    Story, Cast & Episodes"; the useful part is "Yeraltı Series".
    """
    title = _plain(raw)
    trimmed = _SEO_TAILS.sub('', title)
    trimmed = re.sub(r'\s+by\s+Turkish123.*$', '', trimmed, flags=re.IGNORECASE)
    trimmed = trimmed.strip(' -–|:')
    return trimmed or title


# ---------------------------------------------------------------------------
# WordPress REST helpers
# ---------------------------------------------------------------------------

def api_shows(params):
    query = {'per_page': PAGE_SIZE, '_embed': 1}
    query.update(params)
    return fetch_json('%s/mp_show?%s' % (API, urlencode(query))) or []


def _show_from_api(item):
    slug = item.get('slug') or ''
    link = item.get('link') or (BASE_URL + '/show/' + slug + '/')

    title = clean_title((item.get('title') or {}).get('rendered', ''))

    poster = ''
    embedded = item.get('_embedded') or {}
    media = (embedded.get('wp:featuredmedia') or [{}])[0]
    if isinstance(media, dict):
        poster = media.get('source_url') or ''

    plot = _plain((item.get('excerpt') or {}).get('rendered', ''))

    genres = []
    for group in embedded.get('wp:term') or []:
        for term in group or []:
            name = _plain(term.get('name') or '')
            if name and name not in genres:
                genres.append(name)

    return {'title': title, 'url': link, 'poster': poster,
            'plot': plot, 'genres': genres, 'slug': slug}


def _add_show(list_item_show):
    show = list_item_show
    list_item = xbmcgui.ListItem(label=show['title'])
    art = {'icon': ADDON_PATH + '/icon.png',
           'fanart': ADDON_PATH + '/fanart.jpg'}
    if show.get('poster'):
        art['poster'] = show['poster']
        art['thumb'] = show['poster']
    list_item.setArt(art)
    apply_info(list_item, title=show['title'],
               plot=show.get('plot') or None,
               genres=show.get('genres') or None)
    list_item.setProperty('IsPlayable', 'false')
    xbmcplugin.addDirectoryItem(
        handle=HANDLE,
        url=build_url(action='episodes', url=show['url']),
        listitem=list_item, isFolder=True)


def list_shows(params, heading=None):
    shows = api_shows(params)

    if not shows:
        notify('No shows found.')
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    log('Listing %d shows' % len(shows))
    for item in shows:
        _add_show(_show_from_api(item))

    xbmcplugin.setContent(HANDLE, 'tvshows')
    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def search_shows(query=None):
    if query is None:
        keyboard = xbmc.Keyboard('', 'Search TV shows')
        keyboard.doModal()
        if not keyboard.isConfirmed():
            return
        query = keyboard.getText()

    query = (query or '').strip()
    if not query:
        return

    log('Searching for %r' % query)
    # search_columns limits the match to the post title; without it WordPress
    # also matches body text, so "ask" returned 14 of the 15 shows instead of 3.
    shows = api_shows({'search': query, 'search_columns': 'post_title'})

    if not shows:
        notify('No shows matched "%s".' % query)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    for item in shows:
        _add_show(_show_from_api(item))

    xbmcplugin.setContent(HANDLE, 'tvshows')
    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Genres
# ---------------------------------------------------------------------------

def list_genres():
    terms = fetch_json('%s/mp_genre?per_page=100' % API) or []
    terms = [t for t in terms if t.get('count')]

    if not terms:
        notify('Could not load genres.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    for term in sorted(terms, key=lambda t: _plain(t.get('name', '')).lower()):
        name = _plain(term.get('name', ''))
        label = '%s (%d)' % (name, term.get('count') or 0)
        list_item = xbmcgui.ListItem(label=label)
        list_item.setArt({'icon': ADDON_PATH + '/icon.png',
                          'fanart': ADDON_PATH + '/fanart.jpg'})
        apply_info(list_item, title=name)
        xbmcplugin.addDirectoryItem(
            handle=HANDLE,
            url=build_url(action='genre', id=term['id'], name=name),
            listitem=list_item, isFolder=True)

    xbmcplugin.setContent(HANDLE, 'files')
    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Episodes of one show
# ---------------------------------------------------------------------------

_EPISODE_LINK = re.compile(
    r'<a[^>]+class="[^"]*mp-series-reference-episode[^"]*"[^>]+'
    r'href="([^"]*?/episode/[^"]+)"[^>]*>(.*?)</a>',
    re.DOTALL | re.IGNORECASE)


def _episode_number(label, url):
    for source in (label, url):
        match = re.search(r'(\d+)\s*(?:$|[/-])', source.strip())
        if match:
            return int(match.group(1))
    return None


def parse_episodes(html):
    """Return show episodes sorted ascending by episode number."""
    episodes = []
    seen = set()

    for url, inner in _EPISODE_LINK.findall(html):
        if url in seen:
            continue
        seen.add(url)

        label = _plain(inner) or 'Episode'
        number = _episode_number(label, url)
        if number is None:
            match = re.search(r'episode[-_](\d+)', url, re.IGNORECASE)
            number = int(match.group(1)) if match else None

        episodes.append({'url': url, 'label': label, 'number': number})

    episodes.sort(key=lambda e: (e['number'] is None, e['number'] or 0))
    return episodes


def list_episodes(show_url):
    html = fetch_text(show_url)
    if not html:
        notify('Could not load this show.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    show_title = ''
    match = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.DOTALL)
    if match:
        show_title = clean_title(match.group(1))

    episodes = parse_episodes(html)
    if not episodes:
        log('No episode links on %s' % show_url, xbmc.LOGWARNING)
        notify('No episodes found for this show.')
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    log('%d episodes for %r' % (len(episodes), show_title))

    for episode in episodes:
        if episode['number'] is not None:
            label = 'Episode %d' % episode['number']
        else:
            label = episode['label']

        list_item = xbmcgui.ListItem(label=label)
        list_item.setArt({'icon': ADDON_PATH + '/icon.png',
                          'fanart': ADDON_PATH + '/fanart.jpg'})
        apply_info(list_item, title=label,
                   plot='English subtitles',
                   season=1, episode=episode['number'])
        list_item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(
            handle=HANDLE,
            url=build_url(action='play', url=episode['url']),
            listitem=list_item, isFolder=False)

    xbmcplugin.setContent(HANDLE, 'episodes')
    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Stream resolution
# ---------------------------------------------------------------------------

def _player_config(episode_url):
    """Return the mptw-config dict for an episode page, or None."""
    html = fetch_text(episode_url)
    if not html:
        return None

    token_match = re.search(r'"frameToken":"([^"]+)"', html)
    episode_match = re.search(r'data-episode-id="(\d+)"', html)
    if not token_match or not episode_match:
        log('Episode page carried no player token', xbmc.LOGWARNING)
        return None

    token = token_match.group(1)
    episode_id = episode_match.group(1)

    # A page may offer several sources; try each until one resolves.
    indexes = re.findall(r'data-source-index="(\d+)"', html) or ['0']
    tried = []
    for index in dict.fromkeys(indexes):
        frame_url = '%s&episode_id=%s&source_index=%s&mptw_token=%s' % (
            FRAME_ENDPOINT, episode_id, index, token)
        frame = fetch_text(frame_url, referer=episode_url, ajax=True)
        tried.append(index)
        if not frame:
            continue

        match = re.search(
            r'<script type="application/json" id="mptw-config">(.*?)</script>',
            frame, re.DOTALL)
        if not match:
            continue
        try:
            config = json.loads(match.group(1))
        except ValueError as exc:
            log('Bad mptw-config: %s' % exc, xbmc.LOGWARNING)
            continue
        if config.get('url'):
            log('Source index %s resolved' % index)
            return config

    log('No playable source (tried indexes %s)' % tried, xbmc.LOGWARNING)
    return None


def _subtitle_dir():
    path = xbmcvfs.translatePath(
        'special://profile/addon_data/%s/subtitles' % ADDON_ID)
    if not xbmcvfs.exists(path):
        xbmcvfs.mkdirs(path)
    return path


def attach_subtitles(list_item, subtitles):
    """Download any external subtitle tracks and attach them to the item.

    The Turkish123 sources are normally hardsubbed (English burned in) and
    report an empty list, so this only matters if a source grows real tracks.
    """
    if not subtitles:
        return 0

    folder = _subtitle_dir()
    paths = []
    for index, track in enumerate(subtitles):
        if isinstance(track, str):
            track = {'url': track}
        url = track.get('url') or track.get('src') or track.get('file')
        if not url:
            continue
        if url.startswith('//'):
            url = 'https:' + url

        data = fetch_bytes(url)
        if not data:
            continue

        extension = 'vtt' if b'WEBVTT' in data[:64] else 'srt'
        path = os.path.join(folder, 'track%d.%s' % (index, extension))
        try:
            handle = xbmcvfs.File(path, 'wb')
            handle.write(data)
            handle.close()
            paths.append(path)
        except Exception as exc:
            log('Could not save subtitle: %s' % exc, xbmc.LOGWARNING)

    if paths:
        try:
            list_item.setSubtitles(paths)
            log('Attached %d subtitle track(s)' % len(paths))
        except Exception as exc:
            log('setSubtitles failed: %s' % exc, xbmc.LOGWARNING)
    return len(paths)


def play_episode(episode_url):
    log('Resolving: %s' % episode_url)
    config = _player_config(episode_url)

    if not config:
        notify('Could not resolve a stream for this episode.', error=True)
        xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())
        return

    stream_url = config['url']
    if stream_url.startswith('//'):
        stream_url = 'https:' + stream_url

    log('Playing: %s' % stream_url)

    list_item = xbmcgui.ListItem(path=stream_url)
    list_item.setContentLookup(False)
    title = _plain(config.get('title') or '')
    if title:
        apply_info(list_item, title=title)

    if '.m3u8' in stream_url:
        list_item.setMimeType('application/vnd.apple.mpegurl')
        if adaptive_available():
            list_item.setProperty('inputstream', 'inputstream.adaptive')
        else:
            log('inputstream.adaptive missing - using default player',
                xbmc.LOGWARNING)

    attach_subtitles(list_item, config.get('subtitles') or [])

    xbmcplugin.setResolvedUrl(HANDLE, True, list_item)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def show_root():
    entries = [
        (32010, 'Search', build_url(action='search'), 'search'),
        (32011, 'All Shows (A-Z)',
         build_url(action='list', sort='az'), 'shows'),
        (32012, 'Latest Shows',
         build_url(action='list', sort='latest'), 'shows'),
        (32013, 'Genres', build_url(action='genres'), 'genres'),
    ]

    for string_id, fallback, url, kind in entries:
        label = ADDON.getLocalizedString(string_id) or fallback
        list_item = xbmcgui.ListItem(label=label)
        list_item.setArt({'icon': ADDON_PATH + '/icon.png',
                          'fanart': ADDON_PATH + '/fanart.jpg'})
        apply_info(list_item, title=label)
        xbmcplugin.addDirectoryItem(
            handle=HANDLE, url=url, listitem=list_item, isFolder=True)

    xbmcplugin.setContent(HANDLE, 'files')
    xbmcplugin.endOfDirectory(HANDLE)


def run():
    params = {}
    if len(sys.argv) > 2 and sys.argv[2]:
        params_str = sys.argv[2]
        if params_str.startswith('?'):
            params_str = params_str[1:]
        params = {k: v[0] for k, v in parse_qs(params_str).items() if v}

    log('Params: %s' % params)

    action = params.get('action', '')
    try:
        if action == 'play' and params.get('url'):
            play_episode(params['url'])
        elif action == 'episodes' and params.get('url'):
            list_episodes(params['url'])
        elif action == 'genres':
            list_genres()
        elif action == 'genre' and params.get('id'):
            list_shows({'mp_genre': params['id']})
        elif action == 'search':
            search_shows(params.get('query'))
        elif action == 'list' and params.get('sort') == 'az':
            list_shows({'orderby': 'title', 'order': 'asc'})
        elif action == 'list':
            list_shows({'orderby': 'date', 'order': 'desc'})
        else:
            show_root()
    except Exception as exc:
        log('Unhandled error: %s' % exc, xbmc.LOGERROR)
        log(traceback.format_exc(), xbmc.LOGERROR)
        notify('Turkish123 error: %s' % exc, error=True)
        try:
            xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        except Exception:
            pass


if __name__ == '__main__':
    run()
