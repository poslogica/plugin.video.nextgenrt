# -*- coding: utf-8 -*-
"""Turkish Dizi - Turkish TV series from the broadcasters' official YouTube channels.

Source change (v2.0.0): this add-on used to scrape theturkish123.com. It now
reads YouTube instead, where the Turkish networks and producers publish full
episodes themselves (ATV, Star TV, Show TV, Kanal D, NOW, TRT and the individual
series channels).

Why YouTube:
  * official channels publish the episodes themselves - no third-party ripping
  * no API key: YouTube's public RSS feed works without one
      https://www.youtube.com/feeds/videos.xml?channel_id=UC...
    and returns the channel's latest ~15 uploads
  * stable ids; the player is handed off to the YouTube add-on, so no signature
    deciphering is done here

Trade-off the user accepted: these channels carry **Turkish audio and no English
subtitles**. Only Turkish auto-generated captions exist, and YouTube blocks
fetching translated captions from a plain client, so the English subtitles the
old scraper provided are gone.

Channel discovery: each series has its own channel, and a channel's RSS mixes
full episodes with clips/shorts/promos, so the catalogue below was built by
searching YouTube per series and keeping only channels whose feed actually
contains episode entries ("... Bölüm"). Channels that only post clips were
dropped. The 15-item feed window means this lists *recent* episodes per series,
not an entire archive.
"""

import os
import re
import sys
import gzip
import html as html_module
import traceback

import xbmc
import xbmcgui
import xbmcplugin
import xbmcaddon

if sys.version_info.major >= 3:
    from urllib.request import urlopen, Request
    from urllib.parse import parse_qs, urlencode, quote_plus
    from concurrent.futures import ThreadPoolExecutor
else:  # pragma: no cover - Kodi 18 and older
    from urllib2 import urlopen, Request
    from urllib import urlencode, quote_plus
    from urlparse import parse_qs
    ThreadPoolExecutor = None

PLUGIN_URL = sys.argv[0]
HANDLE = int(sys.argv[1])

ADDON = xbmcaddon.Addon()
ADDON_PATH = ADDON.getAddonInfo('path')

USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
HTTP_TIMEOUT = 20
FEED_URL = 'https://www.youtube.com/feeds/videos.xml?channel_id='
YOUTUBE_PLUGIN = 'plugin.video.youtube'

# Curated catalogue: series -> official YouTube channel id.
# Only channels whose feed contains real episode entries are listed.
SERIES = [
    ('Ateş Kuşları', 'UCrBKSuGdfEkQ78IzsXDzpBw'),
    ('Altı Üstü İstanbul', 'UCpMth28h0W_ycDlZ5KxABDw'),
    ('Ben Bu Cihana Sığmazam', 'UCIqv8kcV_-VKoOXB1WXKQqA'),
    ('Bir Küçük Gün Işığı', 'UCYxUNS_x6VXjBClighzE2gw'),
    ('Bir Zamanlar Çukurova', 'UCdWD3k5SQUGXpHDkioiTFCw'),
    ('Çukur', 'UCTAkwLbVzHxsbgsp6cRsPDg'),
    ('Emanet', 'UCQHAB0-Wq0FXGhrdZin9Y4A'),
    ('Hercai', 'UC2l92bN_FWHjZZPdOYnZveg'),
    ('Kızılcık Şerbeti', 'UCRfLDCtkSwmTdwHrbmC78Xg'),
    ('Kuruluş Osman', 'UCGR1XmkoQedeJMT2ajRHvsw'),
    ('Taşacak Bu Deniz', 'UCx7gLo8iS4ofgNfBENUxWDA'),
    ('Teşkilat', 'UCt8FO3MT1fWD-UI7hnutj8A'),
    ('Uzak Şehir', 'UCBmIU28lqzGn_7ehXaJuzhA'),
    ('Yargı', 'UCN5uB_vZCRnlTQIeHgjeMug'),
]

# Titles that are never a full episode.
NOT_EPISODE = re.compile(
    r'fragman|teaser|trailer|promo|tan[ıi]t[ıi]m|k[ıi]sa b[oö]l[üu]m'
    r'|#shorts?\b|behind the scenes',
    re.IGNORECASE)

# A full episode looks like "Uzak Şehir 75. Bölüm" or
# "Kuruluş Osman | 63. Bölüm (4K Ultra HD)": a short prefix, the episode marker,
# and at most a bracketed quality tag after it.
# Scene clips instead read "Alya ... Öğrendi! - Uzak Şehir 75. Bölüm": a long
# description, then " - ", then the series and episode. Matching merely on
# "Bölüm" pulls in dozens of those, so the shape is checked explicitly.
FULL_EPISODE = re.compile(
    r'^(?P<pre>.*?)(?P<num>\d+)\s*\.?\s*B[oö]l[üu]m(?P<post>.*)$',
    re.IGNORECASE)
_QUALITY_TAG = re.compile(r'^[\(\[].*[\)\]]$')


def is_full_episode(title):
    """True only for a full-episode upload, not a scene clip or trailer."""
    if not title or NOT_EPISODE.search(title):
        return False

    match = FULL_EPISODE.match(title.strip())
    if not match:
        return False

    prefix = match.group('pre').strip()
    if not prefix or ' - ' in prefix or '–' in prefix:
        return False
    if len(prefix) > 40:
        return False

    tail = match.group('post').strip()
    if tail and not _QUALITY_TAG.match(tail):
        return False
    return True


def episode_number(title):
    match = FULL_EPISODE.match(title.strip())
    return int(match.group('num')) if match else None


# ---------------------------------------------------------------------------
# English-subtitled search
# ---------------------------------------------------------------------------
# The official broadcaster channels carry no English, but other channels publish
# full episodes with the translation burned in and say so in the title, e.g.
# "Family Episode 73 (English Subtitles)" (World of Turkish Series, 3.3M subs)
# or "UZAK SEHIR EPISODE 44 FULL WITH ENGLISH SUB". Those have no `en` caption
# track - the English is hardsubbed into the picture - so the title is the only
# signal, and it is a reliable one for these uploads.
ENGLISH_MARK = re.compile(r'english\s*(?:subtitles?|subs?|sub\b)', re.IGNORECASE)
_SEARCH_URL = 'https://www.youtube.com/results?search_query='
_VIDEO_BLOCK = re.compile(r'"videoRenderer":\{(.*?)"ownerText"', re.DOTALL)
_SEARCH_ID = re.compile(r'"videoId":"([\w-]{11})"')
_SEARCH_TITLE = re.compile(r'"title":\{"runs":\[\{"text":"([^"]+)"')


def is_english_episode(title):
    """True for a YouTube result that is an English-subtitled full episode."""
    if not title or not ENGLISH_MARK.search(title):
        return False
    if NOT_EPISODE.search(title):
        return False
    # scene clips on these channels carry a long descriptive prefix
    return len(title) <= 110


def english_episode_number(title):
    match = re.search(r'episode\s*(\d+)', title, re.IGNORECASE)
    if match:
        return int(match.group(1))
    match = re.search(r'(\d+)\s*\.?\s*b[oö]l[üu]m', title, re.IGNORECASE)
    return int(match.group(1)) if match else None


def search_youtube(query, limit=30):
    """Return [{id,title}] for a YouTube web search."""
    html = fetch_text(_SEARCH_URL + quote_plus(query))
    if not html:
        return []

    results = []
    seen = set()
    for block in _VIDEO_BLOCK.findall(html):
        video = _SEARCH_ID.search(block)
        title = _SEARCH_TITLE.search(block)
        if not video or not title:
            continue
        if video.group(1) in seen:
            continue
        seen.add(video.group(1))
        results.append({'id': video.group(1),
                        'title': _plain(title.group(1).encode()
                                        .decode('unicode_escape', 'ignore')
                                        if '\\u' in title.group(1)
                                        else title.group(1))})
        if len(results) >= limit:
            break
    return results


def list_english(query=None):
    """Search YouTube for English-subtitled episodes of a series."""
    if query is None:
        keyboard = xbmc.Keyboard('', 'Series name (English subtitled)')
        keyboard.doModal()
        if not keyboard.isConfirmed():
            return
        query = keyboard.getText()

    query = (query or '').strip()
    if not query:
        return

    log('English search: %r' % query)
    found = search_youtube('%s English Subtitles full episode' % query)

    episodes = []
    for video in found:
        if not is_english_episode(video['title']):
            continue
        video['number'] = english_episode_number(video['title'])
        episodes.append(video)

    # also accept a bare "Family Episode 73 (English Subtitles)" style result
    episodes.sort(key=lambda v: (v['number'] is None, v['number'] or 0))

    if not episodes:
        notify('No English-subtitled episodes found for "%s".' % query)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    log('English results: %d' % len(episodes))
    for video in episodes:
        _add_video(video, query, english=True)

    xbmcplugin.setContent(HANDLE, 'episodes')
    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log(message, level=xbmc.LOGINFO):
    xbmc.log('Turkish Dizi - %s' % message, level)


def notify(message, error=False):
    try:
        xbmcgui.Dialog().notification(
            'Turkish Dizi', message,
            xbmcgui.NOTIFICATION_ERROR if error else xbmcgui.NOTIFICATION_INFO,
            5000)
    except Exception:
        pass


def build_url(**params):
    return '%s?%s' % (PLUGIN_URL, urlencode(params))


def fetch_text(url):
    try:
        request = Request(url, headers={
            'User-Agent': USER_AGENT,
            'Accept-Encoding': 'gzip',
            'Accept-Language': 'en-US,en;q=0.9',
        })
        response = urlopen(request, timeout=HTTP_TIMEOUT)
        raw = response.read()
        if (response.headers.get('Content-Encoding') or '').lower() == 'gzip':
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        return raw.decode('utf-8', 'replace')
    except Exception as exc:
        log('Fetch failed for %s: %s' % (url, exc), xbmc.LOGWARNING)
        return None


def apply_info(list_item, title=None, plot=None, episode=None):
    """Kodi 19 (setInfo) and Kodi 20+ (getVideoInfoTag) compatible."""
    try:
        tag = list_item.getVideoInfoTag()
    except AttributeError:
        info = {}
        if title:
            info['title'] = title
        if plot:
            info['plot'] = plot
        if episode is not None:
            info['episode'] = episode
        if info:
            list_item.setInfo('video', info)
        return

    if title:
        tag.setTitle(title)
    if plot:
        tag.setPlot(plot)
    if episode is not None:
        tag.setEpisode(episode)


def youtube_available():
    try:
        return xbmc.getCondVisibility('System.HasAddon(%s)' % YOUTUBE_PLUGIN) == 1
    except Exception:
        return True


def _plain(value):
    return re.sub(r'\s+', ' ', html_module.unescape(value or '')).strip()


# ---------------------------------------------------------------------------
# Channel feed
# ---------------------------------------------------------------------------

_ENTRY = re.compile(r'<entry>(.*?)</entry>', re.DOTALL)
_TITLE = re.compile(r'<title>([^<]*)</title>')
_VIDEO_ID = re.compile(r'<yt:videoId>([^<]+)</yt:videoId>')
_PUBLISHED = re.compile(r'<published>([^<]+)</published>')


def fetch_channel(channel_id):
    """Return the channel's recent uploads as dicts."""
    xml = fetch_text(FEED_URL + channel_id)
    if not xml:
        return []

    videos = []
    for raw in _ENTRY.findall(xml):
        video_id = _VIDEO_ID.search(raw)
        title = _TITLE.search(raw)
        if not video_id or not title:
            continue

        name = _plain(title.group(1))
        published = _PUBLISHED.search(raw)
        videos.append({
            'id': video_id.group(1),
            'title': name,
            'published': published.group(1) if published else '',
        })
    return videos


def episodes_of(channel_id):
    """Only the entries that are full episodes, ascending by episode number."""
    episode_list = []
    for video in fetch_channel(channel_id):
        if not is_full_episode(video['title']):
            continue
        video['number'] = episode_number(video['title'])
        episode_list.append(video)

    episode_list.sort(key=lambda v: (v['number'] is None, v['number'] or 0))
    return episode_list


def fetch_many(series):
    """Fetch every channel concurrently; returns [(series_name, videos)]."""
    names = [name for name, _ in series]
    channels = [channel_id for _, channel_id in series]

    if ThreadPoolExecutor is None:
        return [(name, fetch_channel(cid)) for name, cid in zip(names, channels)]

    with ThreadPoolExecutor(max_workers=8) as pool:
        gathered = list(pool.map(fetch_channel, channels))
    return list(zip(names, gathered))


# ---------------------------------------------------------------------------
# Directory building
# ---------------------------------------------------------------------------

def _add_video(video, series_name, english=False):
    title = video['title']
    number = video.get('number')

    list_item = xbmcgui.ListItem(label=title)
    list_item.setArt({
        'thumb': 'https://i.ytimg.com/vi/%s/hqdefault.jpg' % video['id'],
        'icon': ADDON_PATH + '/icon.png',
        'fanart': ADDON_PATH + '/fanart.jpg',
        'poster': 'https://i.ytimg.com/vi/%s/hqdefault.jpg' % video['id'],
    })
    note = ('English subtitles are burned into the video.'
            if english else
            'Turkish audio - the official channel carries no English subtitles.')
    apply_info(list_item, title=title,
               plot='%s\n\n%s' % (series_name, note),
               episode=number)
    list_item.setProperty('IsPlayable', 'true')

    xbmcplugin.addDirectoryItem(
        handle=HANDLE, url=build_url(action='play', id=video['id']),
        listitem=list_item, isFolder=False)


def list_series():
    for name, channel_id in SERIES:
        list_item = xbmcgui.ListItem(label=name)
        list_item.setArt({'icon': ADDON_PATH + '/icon.png',
                          'fanart': ADDON_PATH + '/fanart.jpg'})
        apply_info(list_item, title=name,
                   plot='Full episodes on the official YouTube channel.\n'
                        'Turkish audio - no English subtitles.')
        xbmcplugin.addDirectoryItem(
            handle=HANDLE,
            url=build_url(action='episodes', channel=channel_id, name=name),
            listitem=list_item, isFolder=True)

    xbmcplugin.setContent(HANDLE, 'tvshows')
    xbmcplugin.endOfDirectory(HANDLE)


def list_episodes(channel_id, series_name):
    episodes = episodes_of(channel_id)

    if not episodes:
        notify('No full episodes in this channel\'s recent uploads.')
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    log('%d episodes for %s' % (len(episodes), series_name))
    for video in episodes:
        _add_video(video, series_name)

    xbmcplugin.setContent(HANDLE, 'episodes')
    xbmcplugin.endOfDirectory(HANDLE)


def list_latest():
    """Newest full episodes across every curated channel."""
    episodes = []

    for series_name, videos in fetch_many(SERIES):
        for video in videos:
            if not is_full_episode(video['title']):
                continue
            video['number'] = episode_number(video['title'])
            video['series'] = series_name
            episodes.append(video)

    episodes.sort(key=lambda v: v['published'], reverse=True)

    if not episodes:
        notify('Could not load episodes from YouTube.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    log('Latest: %d episodes' % len(episodes))
    for video in episodes[:60]:
        _add_video(video, video.get('series') or 'Turkish series')

    xbmcplugin.setContent(HANDLE, 'episodes')
    xbmcplugin.endOfDirectory(HANDLE)


def search_series(query=None):
    if query is None:
        keyboard = xbmc.Keyboard('', 'Search series')
        keyboard.doModal()
        if not keyboard.isConfirmed():
            return
        query = keyboard.getText()

    query = (query or '').strip()
    if not query:
        return

    needle = query.lower()
    matches = [(n, c) for n, c in SERIES if needle in n.lower()]

    if not matches:
        notify('No series matched "%s".' % query)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    for name, channel_id in matches:
        list_item = xbmcgui.ListItem(label=name)
        list_item.setArt({'icon': ADDON_PATH + '/icon.png',
                          'fanart': ADDON_PATH + '/fanart.jpg'})
        apply_info(list_item, title=name)
        xbmcplugin.addDirectoryItem(
            handle=HANDLE,
            url=build_url(action='episodes', channel=channel_id, name=name),
            listitem=list_item, isFolder=True)

    xbmcplugin.setContent(HANDLE, 'tvshows')
    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Playback
# ---------------------------------------------------------------------------

def play_video(video_id):
    """Hand the video to the YouTube add-on, which resolves the stream."""
    if not youtube_available():
        notify('Install "YouTube" (plugin.video.youtube) to play these videos.',
               error=True)
        xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())
        return

    target = ('plugin://%s/play/?video_id=%s' % (YOUTUBE_PLUGIN, video_id))
    log('Playing via YouTube add-on: %s' % target)

    list_item = xbmcgui.ListItem(path=target)
    list_item.setContentLookup(False)
    xbmcplugin.setResolvedUrl(HANDLE, True, list_item)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def show_root():
    entries = [
        (32010, 'Search (series A-Z)', build_url(action='search')),
        (32011, 'Latest Episodes', build_url(action='latest')),
        (32012, 'Series (A-Z)', build_url(action='series')),
        (32013, 'English Subtitled (search)', build_url(action='english')),
    ]

    for string_id, fallback, url in entries:
        label = ADDON.getLocalizedString(string_id) or fallback
        list_item = xbmcgui.ListItem(label=label)
        list_item.setArt({'icon': ADDON_PATH + '/icon.png',
                          'fanart': ADDON_PATH + '/fanart.jpg'})
        apply_info(list_item, title=label)
        xbmcplugin.addDirectoryItem(handle=HANDLE, url=url,
                                    listitem=list_item, isFolder=True)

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
        if action == 'play' and params.get('id'):
            play_video(params['id'])
        elif action == 'episodes' and params.get('channel'):
            list_episodes(params['channel'], params.get('name') or 'Turkish series')
        elif action == 'latest':
            list_latest()
        elif action == 'series':
            list_series()
        elif action == 'search':
            search_series(params.get('query'))
        elif action == 'english':
            list_english(params.get('query'))
        else:
            show_root()
    except Exception as exc:
        log('Unhandled error: %s' % exc, xbmc.LOGERROR)
        log(traceback.format_exc(), xbmc.LOGERROR)
        notify('Turkish Dizi error: %s' % exc, error=True)
        try:
            xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        except Exception:
            pass


if __name__ == '__main__':
    run()
