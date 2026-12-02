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
import json
import time
import traceback

import xbmc
import xbmcgui
import xbmcplugin
import xbmcaddon
import xbmcvfs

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
_VIDEO_BLOCK = re.compile(r'"videoRenderer":\{(.*?)"ownerText"', re.DOTALL)
_SEARCH_VIDEO_ID = re.compile(r'"videoId":"([\w-]{11})"')
_VIDEO_TITLE = re.compile(r'"title":\{"runs":\[\{"text":"([^"]+)"')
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
    """(episode_number, show_name) for a Turkish-style episode title."""
    match = FULL_EPISODE.match(title.strip())
    if not match:
        return None
    prefix = match.group('pre').strip()
    if not prefix or ' - ' in prefix or '–' in prefix or len(prefix) > 40:
        return None
    tail = match.group('post').strip()
    if tail and not tail.startswith('(') and not tail.startswith('['):
        return None

    show = _clean_show_name(prefix)
    return int(match.group('num')), (show or prefix)


_SHOW_NOISE = re.compile(
    r'\b(4k|uhd|hd|fhd|full\s*hd|full|1080p|720p|turkish|drama|series)\b',
    re.IGNORECASE)


def _clean_show_name(name):
    """Tidy a parsed show name: drop quality words and trailing separators."""
    cleaned = _SHOW_NOISE.sub(' ', name)
    cleaned = re.sub(r'\(.*?\)', ' ', cleaned)
    cleaned = re.sub(r'[|\-–:,\s]+$', '', cleaned)
    cleaned = re.sub(r'^[|\-–:,\s]+', '', cleaned)
    return re.sub(r'\s+', ' ', cleaned).strip()


def _english_episode(title):
    """(episode_number, show_name) for an English-style episode title.

    Real uploads look like any of these, so the ' - ' / '|' separators cannot be
    treated as clip markers:
        Family Episode 73 (English Subtitles)
        Ezel - Episode 1 | Full HD with English Subtitles | Turkish Drama
        Ezel 4K Episode 31 | Turkish Series with English Subtitles
    What separates them from clips is that the show name directly precedes
    "Episode N"; promos are already rejected by NOT_EPISODE.
    """
    match = ENGLISH_EPISODE.search(title)
    if not match:
        return None
    if not ENGLISH_MARK.search(title):
        return None

    prefix = title[:match.start()].strip(' -–:|,')
    if not prefix or len(prefix) > 30:
        return None

    show = _clean_show_name(prefix)
    if not show:
        return None
    return int(match.group(1)), show


def parse_episode(title):
    """Return {number, show, english} for a full episode, else None."""
    if not title or NOT_EPISODE.search(title):
        return None

    found = _turkish_episode(title)
    english = False
    if not found:
        found = _english_episode(title)
        english = bool(found)
    if not found:
        return None

    number, show = found
    return {'number': number, 'show': show, 'english': english}


def episode_from_title(title):
    """Backwards-compatible (number, is_english) tuple."""
    parsed = parse_episode(title)
    return (parsed['number'], parsed['english']) if parsed else None


# ---------------------------------------------------------------------------
# Grouping by show
# ---------------------------------------------------------------------------

GROUP_STOPWORDS = re.compile(
    r'\b(final|son|sezon|season|bolum|bölüm|episode|english|subtitles?|sub|dub|hd|4k)\b',
    re.IGNORECASE)


def show_key(name):
    """Normalised grouping key so the same show from two channels merges."""
    key = name.lower()
    key = re.sub(r'\(.*?\)', ' ', key)
    key = GROUP_STOPWORDS.sub(' ', key)
    key = re.sub(r'[^0-9a-zğüşıöçâî ]+', ' ', key)
    return re.sub(r'\s+', ' ', key).strip()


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
# Crawl + group by show (cached)
# ---------------------------------------------------------------------------
# Grouping by channel is wrong: one channel hosts many shows ("Turkish Dramas -
# English Subtitles" carries New Bride, Ezel, Laundry Box...) and one show can
# span channels. So the crawl is by channel but the *index* is by show name,
# parsed out of each episode title.
SHOW_CACHE_TTL = 45 * 60      # seconds
SHOW_CACHE_VERSION = 2


def _cache_path():
    folder = xbmcvfs.translatePath(
        'special://profile/addon_data/%s/' % ADDON.getAddonInfo('id'))
    if not xbmcvfs.exists(folder):
        xbmcvfs.mkdirs(folder)
    return folder + 'shows_cache.json'


def _read_cache():
    try:
        handle = xbmcvfs.File(_cache_path())
        raw = handle.read()
        handle.close()
        data = json.loads(raw)
        if data.get('version') != SHOW_CACHE_VERSION:
            return None
        if time.time() - data.get('time', 0) > SHOW_CACHE_TTL:
            return None
        return data.get('shows')
    except Exception:
        return None


def _write_cache(shows):
    try:
        handle = xbmcvfs.File(_cache_path(), 'w')
        handle.write(json.dumps({'version': SHOW_CACHE_VERSION,
                                 'time': time.time(), 'shows': shows}))
        handle.close()
    except Exception as exc:
        log('Could not write cache: %s' % exc, xbmc.LOGWARNING)


def crawl_shows(force=False):
    """Crawl discovered channels and group every episode under its show name.

    Returns {show_key: {'name': display, 'episodes': [...]}}.
    """
    if not force:
        cached = _read_cache()
        if cached:
            log('Using cached show index (%d shows)' % len(cached))
            return cached

    channels = discover_channels(limit=60)
    if not channels:
        return {}

    names = dict(channels)
    ids = [cid for cid, _ in channels]

    if ThreadPoolExecutor is not None:
        with ThreadPoolExecutor(max_workers=10) as pool:
            batches = list(pool.map(fetch_channel, ids))
    else:
        batches = [fetch_channel(cid) for cid in ids]

    shows = {}
    for cid, videos in zip(ids, batches):
        channel_name = names.get(cid, '')
        for video in videos:
            parsed = parse_episode(video['title'])
            if not parsed:
                continue

            key = show_key(parsed['show'])
            if not key:
                continue

            bucket = shows.setdefault(key, {'name': parsed['show'].strip(),
                                            'episodes': []})
            # prefer the longest display name seen (usually the fuller title)
            if len(parsed['show']) > len(bucket['name']):
                bucket['name'] = parsed['show'].strip()

            bucket['episodes'].append({
                'id': video['id'],
                'title': video['title'],
                'number': parsed['number'],
                'english': parsed['english'],
                'channel': channel_name,
                'published': video.get('published', ''),
            })

    for bucket in shows.values():
        bucket['episodes'] = dedupe_episodes(bucket['episodes'])

    _write_cache(shows)
    log('Crawled %d channels -> %d shows' % (len(channels), len(shows)))
    return shows


def search_videos(query, limit=40):
    """YouTube web search -> [{id, title}]."""
    html = fetch_text(SEARCH_URL + quote_plus(query))
    if not html:
        return []

    videos = []
    seen = set()
    for block in _VIDEO_BLOCK.findall(html):
        vid = _SEARCH_VIDEO_ID.search(block)
        title = _VIDEO_TITLE.search(block)
        if not vid or not title:
            continue
        if vid.group(1) in seen:
            continue
        seen.add(vid.group(1))
        videos.append({'id': vid.group(1), 'title': _plain(title.group(1))})
        if len(videos) >= limit:
            break
    return videos


def deepen_show(key, bucket):
    """Search YouTube for the show to find episodes beyond the feed window.

    The channel feed only exposes a channel's ~15 latest uploads, so a show with
    a long run looks short. A targeted search usually surfaces more of it.
    """
    name = bucket['name']
    queries = ['%s English Subtitles full episode' % name if any(
                   e.get('english') for e in bucket['episodes'])
               else '%s bölüm' % name,
               '%s episode' % name]

    known = {episode['id'] for episode in bucket['episodes']}
    added = 0

    for query in queries:
        for video in search_videos(query):
            if video['id'] in known:
                continue
            parsed = parse_episode(video['title'])
            if not parsed or show_key(parsed['show']) != key:
                continue
            known.add(video['id'])
            bucket['episodes'].append({
                'id': video['id'],
                'title': video['title'],
                'number': parsed['number'],
                'english': parsed['english'],
                'channel': 'YouTube search',
                'published': '',
            })
            added += 1

    if added:
        bucket['episodes'] = dedupe_episodes(bucket['episodes'])
        log('Deepened %r: +%d episodes (%d total)'
            % (name, added, len(bucket['episodes'])))
    return added


def dedupe_episodes(episodes):
    """One entry per episode number, preferring English subs then richer titles.

    Several channels upload the same episode, so a raw merge shows "1, 1, 1".
    """
    by_number = {}
    for episode in episodes:
        number = episode.get('number')
        current = by_number.get(number)
        if current is None:
            by_number[number] = episode
            continue
        better = (bool(episode.get('english')), len(episode.get('title') or ''))
        worse = (bool(current.get('english')), len(current.get('title') or ''))
        if better > worse:
            by_number[number] = episode

    return [by_number[n] for n in sorted(by_number)]


def list_shows():
    shows = crawl_shows()

    if not shows:
        notify('Could not load shows from YouTube.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    ordered = sorted(shows.items(),
                     key=lambda kv: (-len(kv[1]['episodes']), kv[1]['name'].lower()))

    for key, bucket in ordered:
        count = len(bucket['episodes'])
        label = '%s (%d episode%s)' % (bucket['name'], count,
                                       '' if count == 1 else 's')
        list_item = xbmcgui.ListItem(label=label)
        first = bucket['episodes'][0]
        thumb = 'https://i.ytimg.com/vi/%s/hqdefault.jpg' % first['id']
        list_item.setArt({'thumb': thumb, 'poster': thumb,
                          'icon': ADDON_PATH + '/icon.png',
                          'fanart': ADDON_PATH + '/fanart.jpg'})
        apply_info(list_item, title=bucket['name'],
                   plot='%d episode%s grouped from YouTube channels.'
                        % (count, '' if count == 1 else 's'))
        xbmcplugin.addDirectoryItem(
            handle=HANDLE, url=build_url(action='show', key=key),
            listitem=list_item, isFolder=True)

    xbmcplugin.setContent(HANDLE, 'tvshows')
    xbmcplugin.endOfDirectory(HANDLE)


def show_episodes(key):
    shows = crawl_shows()
    bucket = shows.get(key)

    if not bucket:
        notify('That show is no longer in the index.')
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    try:
        deepen_show(key, bucket)
    except Exception as exc:
        log('Deepen failed: %s' % exc, xbmc.LOGWARNING)

    episodes = bucket['episodes']
    log('%s -> %d episodes' % (bucket['name'], len(episodes)))

    for video in episodes:
        _add_video(video, video.get('channel') or bucket['name'])

    xbmcplugin.setContent(HANDLE, 'episodes')
    xbmcplugin.endOfDirectory(HANDLE)


def refresh_shows():
    shows = crawl_shows(force=True)
    notify('Re-crawled YouTube: %d shows.' % len(shows))
    list_shows()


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
        (32010, 'Shows (grouped)', build_url(action='shows')),
        (32011, 'Search', build_url(action='search')),
        (32012, 'Browse Channels', build_url(action='browse')),
        (32013, 'Newest Episodes', build_url(action='newest')),
        (32014, 'Refresh YouTube Index', build_url(action='refresh')),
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
        elif action == 'shows':
            list_shows()
        elif action == 'show' and params.get('key'):
            show_episodes(params['key'])
        elif action == 'refresh':
            refresh_shows()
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
