# -*- coding: utf-8 -*-
"""Turkish Dizi - Turkish TV series from YouTube, discovered dynamically.

Nothing is hard-coded to a particular broadcaster or channel. Every screen is
built from a live YouTube web search, so the add-on always reflects what is
actually on YouTube right now:

  Browse / Search  -> YouTube channel search (scraped `channelRenderer` blocks)
      Several seed queries ("turkish series", "turkish dizi", "turkish drama",
      "turkish series english subtitles") are merged and de-duplicated, which
      surfaces hundreds of different channels rather than a fixed pack.
  Channel -> episodes -> the channel's public RSS feed
      youtube.com/feeds/videos.xml?channel_id=UC...
      Far more stable than parsing the watch page, and needs no API key.
  Play -> handed to plugin.video.youtube (declared dependency).

Episode detection accepts both naming conventions found in the wild:
  * Turkish:  "Uzak Şehir 75. Bölüm", "Kuruluş Osman | 63. Bölüm (4K Ultra HD)"
  * English:  "Family Episode 73 (English Subtitles)"
and rejects the clips that dominate these channels ("... - Uzak Şehir 75. Bölüm"
scene clips, Fragman / Teaser / Promo / Tanıtım / #shorts).

Subtitles: some channels burn an English translation into the picture (that is
what "(English Subtitles)" in the title means - there is no `en` caption track);
others are English-dubbed and expose `en` auto-captions. The official Turkish
broadcaster channels carry neither, so their episodes are Turkish audio only.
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
SEARCH_URL = 'https://www.youtube.com/results?search_query='
CHANNEL_FILTER = '&sp=EgIQAg%253D%253D'   # YouTube's "channel" result filter

# Seed queries used to build the browse list. Each returns ~20 channels, so the
# merged list is broad and changes over time - nothing here is a catalogue of
# specific shows, only search terms.
DISCOVERY_QUERIES = [
    'turkish series',
    'turkish dizi',
    'turkish drama',
    'turkish series full episode',
    'turkish series english subtitles',
    'türk dizisi',
]

NOT_EPISODE = re.compile(
    r'fragman|teaser|trailer|promo|tan[ıi]t[ıi]m|k[ıi]sa b[oö]l[üu]m'
    r'|#shorts?\b|behind the scenes|best of|özet',
    re.IGNORECASE)

# Turkish naming: short prefix, the marker, optional bracketed quality tag.
FULL_EPISODE = re.compile(
    r'^(?P<pre>.*?)(?P<num>\d+)\s*\.?\s*B[oö]l[üu]m(?P<post>.*)$',
    re.IGNORECASE)
# English naming: "Family Episode 73 (English Subtitles)" and similar.
ENGLISH_EPISODE = re.compile(r'\bepisode\s*(\d+)\b', re.IGNORECASE)
ENGLISH_MARK = re.compile(r'english\s*(?:subtitles?|subs?|sub\b|dub)', re.IGNORECASE)

_CHANNEL_BLOCK = re.compile(
    r'"channelRenderer":\{(.*?)"subscriberCountText"', re.DOTALL)
_CHANNEL_ID = re.compile(r'"channelId":"(UC[\w-]{20,24})"')
_CHANNEL_NAME = re.compile(r'"title":\{"simpleText":"([^"]+)"')
_ENTRY = re.compile(r'<entry>(.*?)</entry>', re.DOTALL)
_TITLE = re.compile(r'<title>([^<]*)</title>')
_VIDEO_ID = re.compile(r'<yt:videoId>([^<]+)</yt:videoId>')
_PUBLISHED = re.compile(r'<published>([^<]+)</published>')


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
# Episode detection
# ---------------------------------------------------------------------------

def _turkish_episode(title):
    match = FULL_EPISODE.match(title.strip())
    if not match:
        return None
    prefix = match.group('pre').strip()
    if not prefix or ' - ' in prefix or '–' in prefix or len(prefix) > 40:
        return None
    tail = match.group('post').strip()
    if tail and not re.match(r'^[\(\[]', tail):
        return None
    return int(match.group('num'))


def episode_from_title(title):
    """Return (episode_number, is_english) for a full episode, else None."""
    if not title or NOT_EPISODE.search(title):
        return None

    number = _turkish_episode(title)
    if number is not None:
        return number, bool(ENGLISH_MARK.search(title))

    # English-style titles are shorter sentences and carry the sub/dub marker.
    if ENGLISH_MARK.search(title) and ' - ' not in title and '|' not in title:
        match = ENGLISH_EPISODE.search(title)
        if match:
            return int(match.group(1)), True
    return None


# ---------------------------------------------------------------------------
# Dynamic discovery
# ---------------------------------------------------------------------------

def search_channels(query):
    """Live YouTube channel search -> [(channel_id, name)]."""
    html = fetch_text(SEARCH_URL + quote_plus(query) + CHANNEL_FILTER)
    if not html:
        return []

    found = []
    seen = set()
    for block in _CHANNEL_BLOCK.findall(html):
        cid = _CHANNEL_ID.search(block)
        name = _CHANNEL_NAME.search(block)
        if not cid or not name:
            continue
        if cid.group(1) in seen:
            continue
        seen.add(cid.group(1))
        found.append((cid.group(1), _plain(name.group(1))))
    return found


def discover_channels(queries=None, limit=60):
    """Merge channel searches for several seed queries, de-duplicated."""
    queries = queries or DISCOVERY_QUERIES
    merged = []
    seen = set()

    # run the queries concurrently - each is a full search page (~1 MB)
    if ThreadPoolExecutor is not None:
        with ThreadPoolExecutor(max_workers=4) as pool:
            batches = list(pool.map(search_channels, queries))
    else:
        batches = [search_channels(q) for q in queries]

    for batch in batches:
        for cid, name in batch:
            if cid in seen:
                continue
            seen.add(cid)
            merged.append((cid, name))
            if len(merged) >= limit:
                return merged
    return merged


def add_channel(channel_id, name):
    list_item = xbmcgui.ListItem(label=name)
    list_item.setArt({'icon': ADDON_PATH + '/icon.png',
                      'fanart': ADDON_PATH + '/fanart.jpg'})
    apply_info(list_item, title=name,
               plot='Turkish series channel discovered on YouTube.')
    xbmcplugin.addDirectoryItem(
        handle=HANDLE,
        url=build_url(action='episodes', channel=channel_id, name=name),
        listitem=list_item, isFolder=True)


def list_browse():
    channels = discover_channels()
    if not channels:
        notify('Could not reach YouTube.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    log('Discovered %d channels' % len(channels))
    for cid, name in channels:
        add_channel(cid, name)

    xbmcplugin.setContent(HANDLE, 'tvshows')
    xbmcplugin.endOfDirectory(HANDLE)


def do_search(query=None):
    if query is None:
        keyboard = xbmc.Keyboard('', 'Search Turkish shows')
        keyboard.doModal()
        if not keyboard.isConfirmed():
            return
        query = keyboard.getText()

    query = (query or '').strip()
    if not query:
        return

    # A series search is far more useful when it also matches the show name
    # rather than requiring the exact channel name.
    queries = [query, '%s turkish series' % query, '%s episode' % query]
    channels = discover_channels(queries, limit=40)

    if not channels:
        notify('Nothing found for "%s".' % query)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    log('Search %r -> %d channels' % (query, len(channels)))
    for cid, name in channels:
        add_channel(cid, name)

    xbmcplugin.setContent(HANDLE, 'tvshows')
    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Channel -> episodes
# ---------------------------------------------------------------------------

def fetch_channel(channel_id):
    xml = fetch_text(FEED_URL + channel_id)
    if not xml:
        return []

    videos = []
    for raw in _ENTRY.findall(xml):
        video_id = _VIDEO_ID.search(raw)
        title = _TITLE.search(raw)
        if not video_id or not title:
            continue
        published = _PUBLISHED.search(raw)
        videos.append({
            'id': video_id.group(1),
            'title': _plain(title.group(1)),
            'published': published.group(1) if published else '',
        })
    return videos


def episodes_of(channel_id):
    """Full episodes only, numbered, ascending."""
    episodes = []
    for video in fetch_channel(channel_id):
        parsed = episode_from_title(video['title'])
        if not parsed:
            continue
        video['number'], video['english'] = parsed
        episodes.append(video)

    episodes.sort(key=lambda v: v['number'])
    return episodes


def _add_video(video, channel_name):
    title = video['title']
    english = video.get('english')
    thumb = 'https://i.ytimg.com/vi/%s/hqdefault.jpg' % video['id']

    list_item = xbmcgui.ListItem(label=title)
    list_item.setArt({'thumb': thumb, 'poster': thumb,
                      'icon': ADDON_PATH + '/icon.png',
                      'fanart': ADDON_PATH + '/fanart.jpg'})
    note = ('English subtitles are burned into the video.' if english else
            'Turkish audio - this channel carries no English subtitles.')
    apply_info(list_item, title=title,
               plot='%s\n\n%s' % (channel_name, note),
               episode=video.get('number'))
    list_item.setProperty('IsPlayable', 'true')

    xbmcplugin.addDirectoryItem(
        handle=HANDLE, url=build_url(action='play', id=video['id']),
        listitem=list_item, isFolder=False)


def list_episodes(channel_id, channel_name):
    episodes = episodes_of(channel_id)

    if not episodes:
        notify('No full episodes in this channel\'s recent uploads.')
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    log('%d episodes for %s' % (len(episodes), channel_name))
    for video in episodes:
        _add_video(video, channel_name)

    xbmcplugin.setContent(HANDLE, 'episodes')
    xbmcplugin.endOfDirectory(HANDLE)


def list_newest():
    """Newest full episodes across the channels discovered right now."""
    channels = discover_channels(limit=30)
    if not channels:
        notify('Could not reach YouTube.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    names = dict(channels)
    ids = [cid for cid, _ in channels]

    if ThreadPoolExecutor is not None:
        with ThreadPoolExecutor(max_workers=10) as pool:
            batches = list(pool.map(fetch_channel, ids))
    else:
        batches = [fetch_channel(cid) for cid in ids]

    episodes = []
    for cid, videos in zip(ids, batches):
        for video in videos:
            parsed = episode_from_title(video['title'])
            if not parsed:
                continue
            video['number'], video['english'] = parsed
            video['channel'] = names.get(cid, '')
            episodes.append(video)

    episodes.sort(key=lambda v: v['published'], reverse=True)

    if not episodes:
        notify('No episodes found in recent uploads.')
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    # Date order alone fills the screen with one channel that just bulk-uploaded
    # a whole season ("The Scorpion 69, 68, 67..."). Take a couple of episodes per
    # channel first so the list shows variety, then append the remainder.
    per_channel = 2
    counts = {}
    varied = []
    remainder = []
    for video in episodes:
        owner = video.get('channel') or ''
        if counts.get(owner, 0) < per_channel:
            counts[owner] = counts.get(owner, 0) + 1
            varied.append(video)
        else:
            remainder.append(video)

    mixed = varied + remainder
    log('Newest: %d episodes from %d channels (%d after variety pass)'
        % (len(episodes), len(channels), len(varied)))

    for video in mixed[:60]:
        _add_video(video, video.get('channel') or 'Turkish series')

    xbmcplugin.setContent(HANDLE, 'episodes')
    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Playback
# ---------------------------------------------------------------------------

def play_video(video_id):
    if not youtube_available():
        notify('Install "YouTube" (plugin.video.youtube) to play these videos.',
               error=True)
        xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())
        return

    log('Playing via YouTube add-on: %s' % video_id)
    list_item = xbmcgui.ListItem(path='plugin://%s/play/?video_id=%s'
                                % (YOUTUBE_PLUGIN, video_id))
    list_item.setContentLookup(False)
    xbmcplugin.setResolvedUrl(HANDLE, True, list_item)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def show_root():
    entries = [
        (32010, 'Browse Turkish Shows', build_url(action='browse')),
        (32011, 'Search', build_url(action='search')),
        (32012, 'Newest Episodes', build_url(action='newest')),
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

    try:
        action = params.get('action', '')
        if action == 'play' and params.get('id'):
            play_video(params['id'])
        elif action == 'episodes' and params.get('channel'):
            list_episodes(params['channel'], params.get('name') or 'Turkish series')
        elif action == 'browse':
            list_browse()
        elif action == 'newest':
            list_newest()
        elif action == 'search':
            do_search(params.get('query'))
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
