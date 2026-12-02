# -*- coding: utf-8 -*-
"""NextGen RT TV Series - Kodi video plugin.

Browses RT Doc (rt.doc) documentary series and plays their episodes.

Page structure relied on here (rtdoc.tv, checked against archived copies):

  Series index (/serials)
    <h2 class="mini-card__title ..."><a href="/serials/322-city-police">City Police</a></h2>
    ... duplicated once for the desktop card and once for the mobile card.

  Series page (/serials/<id>-<slug>)
    <ul class="seasons__list">
      <li class="seasons__item"><button class="seasons__switcher ...">
        <span>1 Season</span></button></li> ...
    </ul>
    <div class="seasons__slider ...">        <- one slider PER SEASON
      ...
      <a href="/episodes/518-motosquad"> Episode 1 <br> Motosquad </a>
    </div>

  The old implementation assumed the page listed every episode of every season
  inline and simply divided the episode count evenly across the detected season
  count. That is wrong (each slider holds only its own season's episodes), and
  it raised ZeroDivisionError whenever there were fewer episode links than
  seasons. This version assigns episodes to seasons from the slider they
  actually live in.

Upstream status (2026-12-02): rtdoc.tv's Elasticsearch backend is down, so
/serials renders empty and every /films, /episodes and /serials detail page
returns HTTP 500. Listings therefore fall back to sitemap.xml, and failures are
reported to the user instead of silently showing an empty folder.
"""

import sys
import re
import gzip
import traceback

import xbmc
import xbmcgui
import xbmcplugin
import xbmcaddon

if sys.version_info.major >= 3:
    from urllib.request import urlopen, Request
    from urllib.parse import parse_qs, urlencode
else:  # pragma: no cover - Kodi 18 and older
    from urllib2 import urlopen, Request
    from urllib import urlencode
    from urlparse import parse_qs

# Plugin constants
PLUGIN_URL = sys.argv[0]
HANDLE = int(sys.argv[1])

ADDON = xbmcaddon.Addon()
ADDON_PATH = ADDON.getAddonInfo('path')

BASE_URL = 'https://en.rtdoc.tv'
SERIALS_URL = BASE_URL + '/serials'
SITEMAP_URL = BASE_URL + '/sitemap.xml'

USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
HTTP_TIMEOUT = 30

# Nav labels that must never be treated as a series title.
IGNORED_TITLES = {'films', 'tv series', 'on air', 'live', 'collections',
                  'profile', 'serials', 'home'}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log(message, level=xbmc.LOGINFO):
    xbmc.log('NextGen RT TV Series - %s' % message, level)


def notify(message, error=False):
    try:
        xbmcgui.Dialog().notification(
            'NextGen RT TV Series', message,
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


def fetch_text(url):
    """Fetch a URL and return decoded text, or None on failure."""
    try:
        request = Request(url, headers={
            'User-Agent': USER_AGENT,
            'Accept-Encoding': 'gzip',
        })
        response = urlopen(request, timeout=HTTP_TIMEOUT)
        return _decode_body(response).decode('utf-8', 'replace')
    except Exception as exc:
        log('Fetch failed for %s: %s' % (url, exc), xbmc.LOGWARNING)
        return None


def apply_info(list_item, title=None, genres=None, season=None, episode=None):
    """Set ListItem metadata on both Kodi 19 and Kodi 20+."""
    try:
        tag = list_item.getVideoInfoTag()
    except AttributeError:
        info = {}
        if title:
            info['title'] = title
        if genres:
            info['genre'] = genres
        if season is not None:
            info['season'] = season
        if episode is not None:
            info['episode'] = episode
        if info:
            list_item.setInfo('video', info)
        return

    if title:
        tag.setTitle(title)
    if genres:
        try:
            tag.setGenres(genres)
        except AttributeError:
            pass
    if season is not None:
        tag.setSeason(season)
    if episode is not None:
        tag.setEpisode(episode)


def adaptive_available():
    try:
        return xbmc.getCondVisibility('System.HasAddon(inputstream.adaptive)') == 1
    except Exception:
        return True


def _slug_to_title(slug):
    """Turn ``322-city-police`` into ``City Police``.

    Some catalogue entries have an empty slug (``684--``); fall back to the
    numeric id so every row still has a unique label.
    """
    numeric_id = re.match(r'^(\d+)', slug)
    slug = re.sub(r'^\d+-', '', slug).strip('-')
    title = slug.replace('-', ' ').replace('_', ' ').strip()
    if title == title.lower():
        title = title.title()
    title = re.sub(r'\s+', ' ', title).strip()
    if not title:
        return 'Series %s' % (numeric_id.group(1) if numeric_id else '')
    return title


def _absolute(path):
    """Join a site-relative path onto BASE_URL."""
    if path.startswith('http'):
        return path
    return BASE_URL + ('/' + path.lstrip('/'))


def _text(fragment):
    """Strip tags and collapse whitespace."""
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', fragment)).strip()


# ---------------------------------------------------------------------------
# Series listing
# ---------------------------------------------------------------------------

def _series_from_index(html):
    """Parse /serials into [(url, title)].

    Each card appears twice (desktop + mobile), so results are de-duplicated by
    URL.
    """
    pattern = re.compile(
        r'href=["\'][^"\']*?/serials/([0-9][^"\'/>?#]*)[^"\']*["\'][^>]*>(.*?)</a>',
        re.DOTALL | re.IGNORECASE)

    # Artwork per card: the poster lives in the card's <figure> as a lazy
    # <img data-src="https://cdn.arteldoc.com/...">. Index it by slug first so it
    # can be attached to the matching anchor.
    thumbs = {}
    for block in re.findall(r'(?s)<article[^>]*>(.*?)</article>', html):
        link = re.search(r'/serials/([0-9][^"\'/>?#]*)', block)
        image = re.search(r'<img[^>]+data-src=["\']([^"\']+)["\']', block)
        if link and image:
            thumbs.setdefault(link.group(1), image.group(1))

    series = []
    seen = set()
    for slug, inner in pattern.findall(html):
        if slug in seen:
            continue
        title = _text(inner)
        if not title or title.lower() in IGNORED_TITLES:
            continue
        seen.add(slug)
        series.append({'url': BASE_URL + '/serials/' + slug,
                       'title': title,
                       'thumb': thumbs.get(slug, '')})

    log('Parsed %d series from index' % len(series))
    return series


def _series_from_sitemap(html):
    """Parse sitemap.xml into [(url, title)] for every /serials/ entry."""
    series = []
    seen = set()
    for slug in re.findall(r'<loc>[^<]*?/serials/([^<]+)</loc>', html):
        slug = slug.strip().strip('/')
        if not slug or slug in seen:
            continue
        seen.add(slug)
        series.append({'url': BASE_URL + '/serials/' + slug,
                       'title': _slug_to_title(slug),
                       'thumb': ''})

    log('Parsed %d series from sitemap' % len(series))
    return series


def list_series():
    """Top level: every documentary series on rt.doc."""
    series = []

    html = fetch_text(SERIALS_URL)
    if html:
        series = _series_from_index(html)

    if not series:
        log('Series index empty - falling back to sitemap', xbmc.LOGWARNING)
        sitemap = fetch_text(SITEMAP_URL)
        if sitemap:
            series = _series_from_sitemap(sitemap)

    if not series:
        notify('Could not load the RT Doc catalogue. The site appears to be down.',
               error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    for entry in sorted(series, key=lambda item: item['title'].lower()):
        title = entry['title']
        list_item = xbmcgui.ListItem(label=title)
        thumb = entry.get('thumb') or (ADDON_PATH + '/fanart.jpg')
        list_item.setArt({
            'thumb': thumb,
            'poster': thumb,
            'icon': ADDON_PATH + '/icon.png',
            'fanart': ADDON_PATH + '/fanart.jpg',
        })
        apply_info(list_item, title=title, genres=['Documentary'])
        xbmcplugin.addDirectoryItem(
            handle=HANDLE,
            url=build_url(action='episodes', url=entry['url']),
            listitem=list_item, isFolder=True)

    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Episode parsing
# ---------------------------------------------------------------------------

def _season_numbers(html):
    """Season numbers advertised by the season switcher, in page order."""
    numbers = []
    for block in re.findall(r'seasons__switcher[^>]*>(.*?)</button>', html,
                            re.DOTALL | re.IGNORECASE):
        match = re.search(r'(\d+)\s*Season', block, re.IGNORECASE)
        if match:
            numbers.append(int(match.group(1)))
    return numbers


# Each slider carries its own season number in an aria-label, e.g.
#   <div class="seasons__grid" aria-label="Серии 2 сезона">
# Reading it removes any dependence on slider order matching switcher order.
_SLIDER_LABEL_PATTERNS = (
    re.compile(r'aria-label="[^"]*?(\d+)\s*сезон', re.IGNORECASE),
    re.compile(r'aria-label="[^"]*?season\s*(\d+)', re.IGNORECASE),
)


def _season_from_slider(slider_html, fallback):
    """Best-effort season number for one slider block."""
    for pattern in _SLIDER_LABEL_PATTERNS:
        match = pattern.search(slider_html)
        if match:
            return int(match.group(1))
    return fallback


def _parse_episode_anchor(inner_html):
    """Split ``Episode 1 <br> Motosquad`` into (episode_number, title)."""
    text = re.sub(r'<br\s*/?>', '\n', inner_html, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', ' ', text)
    parts = [re.sub(r'\s+', ' ', part).strip() for part in text.split('\n')]
    parts = [part for part in parts if part]

    if not parts:
        return None, None

    number = None
    match = re.match(r'Episode\s+(\d+)\b', parts[0], re.IGNORECASE)
    if match:
        number = int(match.group(1))
        title = ' '.join(parts[1:]) or parts[0]
    else:
        title = ' '.join(parts)

    return number, title.strip() or None


def _episodes_in(fragment):
    """Extract [{slug, episode, title, thumb}] from an HTML fragment.

    Each episode card is an ``<article>`` holding both the episode still
    (``<img data-src=...>``, 352x198) and the ``/episodes/<id>-<slug>`` link, so
    cards are walked one at a time to pair the two.
    """
    episodes = []
    seen = set()

    def collect(slug, inner, thumb):
        if slug in seen:
            return
        seen.add(slug)
        number, title = _parse_episode_anchor(inner)
        episodes.append({'slug': slug, 'episode': number,
                         'title': title or _slug_to_title(slug),
                         'thumb': thumb or ''})

    anchor = re.compile(
        r'<a[^>]+href=["\'][^"\']*?/episodes/([0-9][^"\'/>?#]*)[^"\']*["\'][^>]*>(.*?)</a>',
        re.DOTALL | re.IGNORECASE)
    image = re.compile(r'<img[^>]+data-src=["\']([^"\']+)["\']')

    cards = re.findall(r'(?s)<article[^>]*>(.*?)</article>', fragment)
    if cards:
        for card in cards:
            link = anchor.search(card)
            if not link:
                continue
            shot = image.search(card)
            collect(link.group(1), link.group(2), shot.group(1) if shot else '')
    else:
        # No card markup - fall back to bare anchors, without artwork.
        for slug, inner in anchor.findall(fragment):
            collect(slug, inner, '')

    return episodes


def parse_episodes(html):
    """Return [{title, url, season, episode}] for a series page.

    Episodes are assigned to the season slider they physically appear in. If
    the page does not expose sliders, every episode is treated as season 1 in
    document order.
    """
    seasons = _season_numbers(html)
    sliders = re.split(r'class=["\']seasons__slider[^"\']*["\']', html)[1:]

    episodes = []
    global_seen = set()

    if sliders:
        for index, slider_html in enumerate(sliders):
            if index < len(seasons):
                positional = seasons[index]
            elif seasons:
                positional = seasons[-1]
            else:
                positional = 1

            season = _season_from_slider(slider_html, positional)

            for item in _episodes_in(slider_html):
                if item['slug'] in global_seen:
                    continue
                global_seen.add(item['slug'])
                episodes.append({
                    'title': item['title'],
                    'url': BASE_URL + '/episodes/' + item['slug'],
                    'thumb': item['thumb'],
                    'season': season,
                    'episode': item['episode'],
                })
    else:
        log('No season sliders found - treating page as a single season',
            xbmc.LOGWARNING)
        for item in _episodes_in(html):
            if item['slug'] in global_seen:
                continue
            global_seen.add(item['slug'])
            episodes.append({
                'title': item['title'],
                'url': BASE_URL + '/episodes/' + item['slug'],
                'thumb': item['thumb'],
                'season': 1,
                'episode': item['episode'],
            })

    log('Parsed %d episodes across seasons %s'
        % (len(episodes), sorted({ep['season'] for ep in episodes})))
    return episodes


# ---------------------------------------------------------------------------
# Episode listing
# ---------------------------------------------------------------------------

def _add_episode_item(episode, fallback_number):
    number = episode.get('episode') or fallback_number
    season = episode.get('season', 1)
    title = episode['title']

    label = 'S%02dE%02d - %s' % (season, number, title)
    list_item = xbmcgui.ListItem(label=label)
    thumb = episode.get('thumb') or (ADDON_PATH + '/fanart.jpg')
    list_item.setArt({
        'thumb': thumb,
        'poster': thumb,
        'icon': ADDON_PATH + '/icon.png',
        'fanart': ADDON_PATH + '/fanart.jpg',
    })
    apply_info(list_item, title=title, genres=['Documentary'],
               season=season, episode=number)
    list_item.setProperty('IsPlayable', 'true')
    xbmcplugin.addDirectoryItem(
        handle=HANDLE,
        url=build_url(action='play', url=episode['url']),
        listitem=list_item, isFolder=False)


def _load_episodes(series_url):
    html = fetch_text(series_url)
    if not html:
        return None
    return parse_episodes(html)


def list_episodes(series_url):
    """Show season folders for a multi-season series, else the episodes."""
    episodes = _load_episodes(series_url)

    if episodes is None:
        notify('Could not load this series. The site may be down.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    if not episodes:
        notify('No episodes found for this series.')
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    by_season = {}
    for episode in episodes:
        by_season.setdefault(episode.get('season', 1), []).append(episode)

    if len(by_season) > 1:
        for season in sorted(by_season, reverse=True):
            season_episodes = by_season[season]
            label = 'Season %d (%d episodes)' % (season, len(season_episodes))
            list_item = xbmcgui.ListItem(label=label)
            apply_info(list_item, title=label, genres=['Documentary'],
                       season=season)
            xbmcplugin.addDirectoryItem(
                handle=HANDLE,
                url=build_url(action='season', url=series_url, season=season),
                listitem=list_item, isFolder=True)
    else:
        for index, episode in enumerate(episodes):
            _add_episode_item(episode, index + 1)

    xbmcplugin.endOfDirectory(HANDLE)


def list_season_episodes(series_url, season_number):
    """Show the episodes of one season."""
    episodes = _load_episodes(series_url)

    if episodes is None:
        notify('Could not load this series. The site may be down.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    season_episodes = [ep for ep in episodes
                       if ep.get('season') == season_number]

    if not season_episodes:
        notify('No episodes found for season %d.' % season_number)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    for index, episode in enumerate(season_episodes):
        _add_episode_item(episode, index + 1)

    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Playback
# ---------------------------------------------------------------------------

def _extract_m3u8_url(html):
    match = re.search(r'(https?://[^"\'\s<>]+\.m3u8[^"\'\s<>]*)', html)
    if match:
        log('Found m3u8 URL: %s' % match.group(1))
        return match.group(1)
    return None


def _extract_file_pattern(html):
    match = re.search(r'file\s*:\s*["\']([^"\']+)["\']', html)
    if match:
        log('Found stream URL (file pattern): %s' % match.group(1))
        return match.group(1)
    return None


def _extract_url_pattern(html):
    match = re.search(r'url\s*:\s*["\']([^"\']+\.m3u8[^"\']*)["\']', html)
    if match:
        log('Found stream URL (url pattern): %s' % match.group(1))
        return match.group(1)
    return None


def _extract_source_tag(html):
    match = re.search(r'<source[^>]+src=["\']([^"\']+)["\']', html, re.DOTALL)
    if match:
        log('Found stream URL (source tag): %s' % match.group(1))
        return match.group(1)
    return None


def _extract_mp4_url(html):
    match = re.search(r'(https?://[^"\'\s<>]+\.mp4[^"\'\s<>]*)', html)
    if match:
        log('Found MP4 URL: %s' % match.group(1))
        return match.group(1)
    return None


def _extract_from_iframe(html):
    match = re.search(r'<iframe[^>]+src=["\']([^"\']+)["\']', html, re.DOTALL)
    if not match:
        return None

    iframe_url = match.group(1).strip()
    if iframe_url.startswith('//'):
        iframe_url = 'https:' + iframe_url
    elif not iframe_url.startswith('http'):
        return None

    if 'rumble.com' in iframe_url or 'odysee.com' in iframe_url:
        log('Skipping unsupported embed: %s' % iframe_url, xbmc.LOGWARNING)
        return None

    iframe_html = fetch_text(iframe_url)
    if not iframe_html:
        return None
    return _extract_m3u8_url(iframe_html)


def get_stream_url(page_url):
    html = fetch_text(page_url)
    if not html:
        log('Episode page fetch failed', xbmc.LOGWARNING)
        return None

    for extractor in (_extract_m3u8_url, _extract_file_pattern,
                      _extract_url_pattern, _extract_source_tag,
                      _extract_mp4_url, _extract_from_iframe):
        stream_url = extractor(html)
        if stream_url:
            return stream_url

    log('No stream URL found in episode page', xbmc.LOGWARNING)
    return None


def play_episode(page_url):
    log('Playing episode page: %s' % page_url)
    stream_url = get_stream_url(page_url)

    if not stream_url:
        notify('Could not resolve a stream for this episode.', error=True)
        xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())
        return

    log('Resolved to stream: %s' % stream_url)
    list_item = xbmcgui.ListItem(path=stream_url)
    list_item.setContentLookup(False)

    if '.m3u8' in stream_url:
        list_item.setMimeType('application/vnd.apple.mpegurl')
        if adaptive_available():
            list_item.setProperty('inputstream', 'inputstream.adaptive')
        else:
            log('inputstream.adaptive missing - using default player',
                xbmc.LOGWARNING)

    xbmcplugin.setResolvedUrl(HANDLE, True, list_item)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run():
    params = {}
    if len(sys.argv) > 2 and sys.argv[2]:
        params_str = sys.argv[2]
        if params_str.startswith('?'):
            params_str = params_str[1:]
        params = {k: v[0] for k, v in parse_qs(params_str).items() if v}

    log('Params: %s' % params)

    action = params.get('action', '')
    url = params.get('url', '')

    try:
        if action == 'play' and url:
            play_episode(url)
        elif action == 'season' and url:
            list_season_episodes(url, int(params.get('season') or 1))
        elif action == 'episodes' and url:
            list_episodes(url)
        else:
            list_series()
    except Exception as exc:
        log('Unhandled error: %s' % exc, xbmc.LOGERROR)
        log(traceback.format_exc(), xbmc.LOGERROR)
        notify('RT TV Series error: %s' % exc, error=True)
        try:
            xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        except Exception:
            pass


if __name__ == '__main__':
    run()
