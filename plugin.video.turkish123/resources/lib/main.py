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
    from urllib.error import HTTPError
    from urllib.parse import parse_qs, urlencode, quote_plus
    from concurrent.futures import ThreadPoolExecutor
else:  # pragma: no cover - Kodi 18 and older
    from urllib2 import urlopen, Request, HTTPError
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


def apply_info(list_item, title=None, plot=None, episode=None, season=None):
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
        if season is not None:
            info['season'] = season
        if info:
            list_item.setInfo('video', info)
        return

    if title:
        tag.setTitle(title)
    if plot:
        tag.setPlot(plot)
    if episode is not None:
        tag.setEpisode(episode)
    if season is not None:
        tag.setSeason(season)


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
# Turkish episodes are long (typically 90-150 minutes) while clips, teasers and
# "special section" extracts are minutes. Duration is therefore a far stronger
# signal than the title, and videos.list returns it for 50 ids per quota unit.
ISO_DURATION = re.compile(r'PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?')
DURATIONS_CACHE_VERSION = 1

try:
    MIN_EPISODE_MINUTES = int(ADDON.getSetting('min_episode_minutes') or 20)
except ValueError:
    MIN_EPISODE_MINUTES = 20
MIN_EPISODE_SECONDS = MIN_EPISODE_MINUTES * 60


def iso_seconds(value):
    """'PT2H15M10S' -> 8110."""
    match = ISO_DURATION.match(value or '')
    if not match:
        return None
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _durations_path():
    folder = xbmcvfs.translatePath(
        'special://profile/addon_data/%s/' % ADDON.getAddonInfo('id'))
    if not xbmcvfs.exists(folder):
        xbmcvfs.mkdirs(folder)
    return folder + 'durations.json'


def _read_durations():
    try:
        handle = xbmcvfs.File(_durations_path())
        raw = handle.read()
        handle.close()
        data = json.loads(raw)
        if data.get('version') == DURATIONS_CACHE_VERSION:
            return data.get('durations') or {}
    except Exception:
        pass
    return {}


def _write_durations(durations):
    try:
        handle = xbmcvfs.File(_durations_path(), 'w')
        handle.write(json.dumps({'version': DURATIONS_CACHE_VERSION,
                                 'durations': durations}).encode('utf-8'))
        handle.close()
    except Exception as exc:
        log('Could not save durations: %s' % exc, xbmc.LOGWARNING)


def ensure_durations(video_ids):
    """Return {video_id: seconds}, fetching only the ids we have not seen.

    videos.list accepts 50 ids per call and costs 1 quota unit, so this is
    cheap: a 450-episode show is 9 units, once.
    """
    known = _read_durations()
    missing = [vid for vid in video_ids if vid not in known]
    if not missing or not api_available():
        return known

    for start in range(0, len(missing), 50):
        chunk = missing[start:start + 50]
        payload = api_get('videos', part='contentDetails',
                          id=','.join(chunk),
                          fields='items(id,contentDetails/duration)')
        if not payload or _API_FAILED['flag']:
            break
        for item in payload.get('items') or []:
            seconds = iso_seconds((item.get('contentDetails') or {}).get('duration'))
            if item.get('id') and seconds is not None:
                known[item['id']] = seconds

    _write_durations(known)
    return known



MONTH_AFTER = re.compile(
    r"^\s*['\u2019]?\s*(?:ocak|şubat|subat|mart|nisan|mayıs|mayis|haziran"
    r"|temmuz|ağustos|agustos|eylül|eylul|ekim|kasım|kasim|aralık|aralik"
    r"|january|february|march|april|may|june|july|august|september|october"
    r"|november|december)\b",
    re.IGNORECASE)


def _clip_shaped(prefix):
    """True when the text before the episode marker reads like a scene title.

    Separators alone are NOT a signal: real show names contain them
    ("Sen Anlat Karadeniz | Lifeline - Episode 1", "Kertenkele | The Lizard").
    An earlier version rejected any '|' and silently dropped 260 real episodes of
    a series. What does mark a scene is a sentence with '!' or '?', or a very
    long prefix.
    """
    core = prefix.rstrip(' -–:|').strip()
    if '!' in core or '?' in core:
        return True
    return len(core) > 40


BOLUM_FIRST = re.compile(r'^(?P<pre>.*?)\bb[oö]l[üu]m\s*(?P<num>\d+)\b(?P<post>.*)$',
                         re.IGNORECASE)


def _turkish_episode(title):
    """(episode_number, show_name) for a Turkish-style episode title."""
    match = FULL_EPISODE.match(title.strip())
    if not match:
        # "Bölüm 12" - the number after the marker
        alt = BOLUM_FIRST.match(title.strip())
        if not alt:
            return None
        prefix = alt.group('pre').strip()
        if not prefix:
            # "Bölüm 12 - Uzak Şehir": the show name follows the marker
            tail = _clean_show_name(alt.group('post').strip(' -–:|'))
            return (int(alt.group('num')), tail) if tail else None
        if _clip_shaped(prefix):
            return None
        # "İlk Bölüm 21 Kasım'da" is a launch date, not episode 21
        if MONTH_AFTER.match(alt.group('post')):
            return None
        return int(alt.group('num')), (_clean_show_name(prefix) or prefix)
    prefix = match.group('pre').strip()
    if not prefix or _clip_shaped(prefix):
        return None
    # A trailing "| Tam Bölüm | Yeni Diziler 2025" is channel noise, but a tail
    # that continues the sentence means this is a scene clip, not an episode.
    tail = re.split(r'\s*\|\s*', match.group('post').strip())[0].strip()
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

    prefix = title[:match.start()].strip(' -–:|,')
    if not prefix or _clip_shaped(prefix) or len(prefix) > 30:
        return None

    show = _clean_show_name(prefix)
    if not show:
        return None
    return int(match.group(1)), show


HASH_NUMBER = re.compile(r'(?:^|\s)#(\d{1,4})\s*$')


def parse_episode(title):
    """Return {number, show, english} for a full episode, else None."""
    if not title or NOT_EPISODE.search(title):
        return None

    found = _turkish_episode(title)
    english = False
    if not found:
        found = _english_episode(title)
        # only claim English subtitles when the title actually says so
        english = bool(found) and bool(ENGLISH_MARK.search(title))
    if not found:
        # some channels number episodes as a trailing hashtag: "Show Name #6"
        hashed = HASH_NUMBER.search(title.strip())
        if hashed:
            show = _clean_show_name(title[:hashed.start()])
            if show:
                found = (int(hashed.group(1)), show)
                english = bool(ENGLISH_MARK.search(title))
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
    r'\b(final|son|sezon|season|bolum|bölüm|episode|english|subtitles?|sub|dub|hd|4k)\b'
    r'|\b(the|a|an)\b',
    re.IGNORECASE)


def show_key(name):
    """Normalised grouping key so the same show from two channels merges."""
    key = name.lower()
    key = re.sub(r'\(.*?\)', ' ', key)
    key = GROUP_STOPWORDS.sub(' ', key)
    key = re.sub(r'[^0-9a-zğüşıöçâî ]+', ' ', key)
    return re.sub(r'\s+', ' ', key).strip()


# ---------------------------------------------------------------------------
# YouTube Data API (optional, needs a free API key)
# ---------------------------------------------------------------------------
# The Data API is what makes *complete* series listings possible: a show is a
# playlist, and playlistItems.list returns its episodes in order for 1 quota
# unit per 50. Quota is 10,000 units/day; search.list is the expensive one
# (100 units) and is therefore opt-in.
#
# Note the API never returns a playable stream - playback always comes from the
# YouTube add-on or yt-dlp.
API_BASE = 'https://www.googleapis.com/youtube/v3'

API_KEY = (ADDON.getSetting('api_key') or '').strip()
API_SEARCH = ADDON.getSetting('api_search') == 'true'
PLAYER_MODE = ADDON.getSetting('player') or '0'
try:
    CACHE_MINUTES = int(ADDON.getSetting('cache_minutes') or 45)
except ValueError:
    CACHE_MINUTES = 45

# playlists that are clearly not a series
NOT_A_SHOW = re.compile(
    r'promo|teaser|trailer|clip|short|highlight|best of|fragman|tan[ıi]t[ıi]m'
    r'|behind the scenes|scene|sahne|interview|compilation|music'
    r'|shotrs|shortz'
    r'|\bözet\b|\bexclusive\b|\bbloopers?\b',
    re.IGNORECASE)

# Playlist titles carry the show name plus a trailing descriptor. Strip it so
# "Elif Full Episodes", "Elif Episodes with English Subtitle" and "Elif" all
# collapse onto the same show instead of appearing three times.
PLAYLIST_NOISE = re.compile(
    r'^(?:the\s+)?(?:full\s+)?episodes?\s*[-–:|]\s*'
    r'|[|:\-–]\s*(?:the\s+)?(?:full\s+)?episodes?.*$'
    r'|\b(?:the\s+)?(?:full\s+)?episodes?\b.*$'
    r'|\bwith\s+english\b.*$'
    r'|\benglish\s+sub(?:titles?)?\b.*$'
    r'|\b\d+\.?\s*sezon\b.*$'
    r'|\bsezon\s*\d+\b.*$'
    r'|\bseason\s*\d+\b.*$'
    r'|\s\bS\d{1,2}\b.*$'
    r'|\bb[oö]l[üu]mler\b.*$'
    r'|#\w+',
    re.IGNORECASE)

# Non-Turkish dub/lektor playlists: these are Turkish shows re-voiced into
# another language, which is not what this add-on is for.
FOREIGN_MARK = re.compile(
    r'farsi|\u062f\u0648\u0628\u0644\u0647|urdu|hindi|arabic|\u0639\u0631\u0628\u064a'
    r'|polski|polskie|lektor|napisy|pl\b|deutsch|german|espa\u00f1ol|latino|latin'
    r'|portugu|italian|italiano|\u0440\u0443\u0441\u0441\u043a|russk|sub indo'
    r'|indonesia|bahasa|viet|thai|\u4e2d\u6587|\ud55c\uad6d|t\u00fcrk\u00e7e dublaj',
    re.IGNORECASE)

# playlist names that are not a show at all
GENERIC_NAMES = {'all', 'best', 'top', 'mixed', 'trending', 'latest', 'watch',
                 'videos', 'playlist', 'new', 'popular'}


def clean_playlist_title(title):
    """Reduce a playlist title to the show name."""
    cleaned = PLAYLIST_NOISE.sub(' ', title or '')
    cleaned = re.sub(r'[|:\-–,\s]+$', '', cleaned)
    cleaned = re.sub(r'^[|:\-–,\s]+', '', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned or (title or '').strip()


_API_FAILED = {'flag': False}


def api_available():
    return bool(API_KEY) and not _API_FAILED['flag']


def api_get(endpoint, **params):
    """GET a Data API endpoint. Returns dict, or None on any failure.

    Uses its own request rather than fetch_text so that Google's JSON *error*
    body is still readable - that is how a bad key or exhausted quota is
    detected, and it must stop further calls rather than fail 40 times.
    """
    if not API_KEY or _API_FAILED['flag']:
        return None

    params['key'] = API_KEY
    url = '%s/%s?%s' % (API_BASE, endpoint, urlencode(params))

    try:
        request = Request(url, headers={'User-Agent': USER_AGENT,
                                        'Accept-Encoding': 'gzip'})
        response = urlopen(request, timeout=HTTP_TIMEOUT)
        raw = response.read()
        if (response.headers.get('Content-Encoding') or '').lower() == 'gzip':
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        payload = json.loads(raw.decode('utf-8', 'replace'))
    except HTTPError as exc:
        payload = None
        try:
            payload = json.loads(exc.read().decode('utf-8', 'replace'))
        except Exception:
            pass

        reason = ''
        message = str(exc)
        if isinstance(payload, dict):
            error = payload.get('error') or {}
            message = error.get('message') or message
            try:
                reason = error['errors'][0]['reason']
            except Exception:
                pass

        log('API %s failed (%s): %s' % (endpoint, exc.code, message),
            xbmc.LOGWARNING)
        if reason in ('quotaExceeded', 'dailyLimitExceeded'):
            notify('YouTube API quota exhausted for today.', error=True)
        # bad key / API not enabled / quota gone - do not keep trying this session
        _API_FAILED['flag'] = True
        return None
    except Exception as exc:
        log('API %s network error: %s' % (endpoint, exc), xbmc.LOGWARNING)
        return None

    if isinstance(payload, dict) and payload.get('error'):
        log('API %s error: %s' % (endpoint, payload['error'].get('message')),
            xbmc.LOGWARNING)
        _API_FAILED['flag'] = True
        return None
    return payload


def best_thumb(snippet):
    """Largest thumbnail URL in a snippet (maxres > standard > high > ...)."""
    thumbs = (snippet or {}).get('thumbnails') or {}
    for size in ('maxres', 'standard', 'high', 'medium', 'default'):
        entry = thumbs.get(size) or {}
        if entry.get('url'):
            return entry['url']
    return ''


BATCH_URL = 'https://www.googleapis.com/batch/youtube/v3'
BATCH_CHUNK = 12          # big batches truncate: 40 parts ~3MB broke parsing


def _parse_batch_response(raw):
    """Split a multipart batch response into ordered JSON payloads."""
    payloads = []
    for part in re.split(r'--batch_[^\\r\\n]+', raw or ''):
        status_at = part.find('HTTP/1.1')
        if status_at < 0:
            continue

        status = re.search(r'HTTP/1\.1\s+(\d{3})', part[status_at:])
        # The body starts after the *embedded* response's own blank line, not
        # after the part headers - finding the first "\r\n\r\n" lands on the
        # part header terminator and the JSON never gets seen.
        line_end = part.find('\r\n', status_at)
        body_at = part.find('\r\n\r\n', line_end if line_end >= 0 else status_at)
        body = part[body_at + 4:].strip() if body_at >= 0 else ''

        if status and status.group(1) == '200' and body.startswith('{'):
            try:
                payloads.append(json.loads(body))
                continue
            except ValueError:
                log('Batch part was not valid JSON', xbmc.LOGWARNING)
        payloads.append(None)
    return payloads


def api_batch(sub_requests):
    """Run many API calls in a single HTTP round trip.

    Quota is still charged per sub-request - Google bills by call, not by round
    trip - but latency drops from one round trip each to one for the whole
    batch, which is what makes a 40-channel crawl feel instant.
    """
    if not API_KEY or _API_FAILED['flag'] or not sub_requests:
        return [None] * len(sub_requests)

    results = []
    for start in range(0, len(sub_requests), BATCH_CHUNK):
        chunk = sub_requests[start:start + BATCH_CHUNK]
        boundary = 'kodi_tdizi_%d' % int(time.time() * 1000)

        parts = []
        for index, (endpoint, params) in enumerate(chunk, start=1):
            query = dict(params)
            query['key'] = API_KEY
            parts.append(
                '--%s\r\nContent-Type: application/http\r\n'
                'Content-ID: <item%d>\r\n\r\n'
                'GET /youtube/v3/%s?%s HTTP/1.1\r\n\r\n'
                % (boundary, index, endpoint, urlencode(query)))
        body = ''.join(parts) + '--%s--\r\n' % boundary

        try:
            request = Request(
                BATCH_URL, data=body.encode('utf-8'),
                headers={'Content-Type': 'multipart/mixed; boundary=%s' % boundary,
                         'User-Agent': USER_AGENT,
                         'Content-Length': str(len(body.encode('utf-8')))})
            response = urlopen(request, timeout=max(HTTP_TIMEOUT, 45))
            raw = response.read().decode('utf-8', 'replace')
        except HTTPError as exc:
            log('Batch request failed (%s)' % exc.code, xbmc.LOGWARNING)
            results.extend([None] * len(chunk))
            continue
        except Exception as exc:
            log('Batch request error: %s' % exc, xbmc.LOGWARNING)
            results.extend([None] * len(chunk))
            continue

        parsed = _parse_batch_response(raw)
        if len(parsed) < len(chunk):
            parsed.extend([None] * (len(chunk) - len(parsed)))
        results.extend(parsed[:len(chunk)])

    return results


def api_playlists(channel_id):
    """Every playlist of a channel (1 unit)."""
    payload = api_get('playlists', part='snippet,contentDetails',
                      channelId=channel_id, maxResults=50)
    if not payload:
        return []

    out = []
    for item in payload.get('items') or []:
        snippet = item.get('snippet') or {}
        title = _plain(snippet.get('title'))
        if not title or NOT_A_SHOW.search(title):
            continue
        out.append({
            'id': item.get('id'),
            'title': title,
            'count': (item.get('contentDetails') or {}).get('itemCount') or 0,
            'thumb': best_thumb(snippet),
        })
    return out


def api_playlist_videos(playlist_id, max_pages=12):
    """All items of a playlist, paginated (1 unit per 50)."""
    videos = []
    token = None
    for _ in range(max_pages):
        params = {'part': 'snippet,contentDetails', 'playlistId': playlist_id,
                  'maxResults': 50}
        if token:
            params['pageToken'] = token
        payload = api_get('playlistItems', **params)
        if not payload:
            break

        for item in payload.get('items') or []:
            snippet = item.get('snippet') or {}
            content = item.get('contentDetails') or {}
            video_id = content.get('videoId') or (snippet.get('resourceId') or {}).get('videoId')
            title = _plain(snippet.get('title'))
            if not video_id or not title:
                continue
            videos.append({'id': video_id, 'title': title,
                           'thumb': best_thumb(snippet),
                           'published': snippet.get('publishedAt') or ''})

        token = payload.get('nextPageToken')
        if not token:
            break
    return videos


def api_search_channels(query):
    """search.list type=channel (100 units - only when explicitly enabled)."""
    payload = api_get('search', part='snippet', q=query, type='channel',
                      maxResults=25)
    if not payload:
        return []
    out = []
    for item in payload.get('items') or []:
        snippet = item.get('snippet') or {}
        cid = (snippet.get('channelId')
               or ((item.get('id') or {}).get('channelId')))
        name = _plain(snippet.get('channelTitle') or snippet.get('title'))
        if cid and name:
            out.append((cid, name))
    return out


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


_SUBS_TAIL = re.compile(r'\s*[|\-–]?\s*[\[(\(]?\s*(?:with\s+)?english\s+'
                        r'(?:sub(?:titles?)?|dub)\b.*$', re.IGNORECASE)


_HASHTAG = re.compile(r'#\w+')
_EDGE_SEP = re.compile(r'^[-–:|,\s]+|[-–:|,\s]+$')


def _show_pattern(name):
    """Regex for a show name that tolerates apostrophe variants.

    The API returns "Ferıha and Emır’s Love Story" while the video title uses a
    straight apostrophe, so a plain escaped match never strips the prefix and
    every row repeats the show name.
    """
    pattern = re.escape(name.strip())
    pattern = pattern.replace("\\'", "['\u2019\u2018`]")
    pattern = pattern.replace("\u2019", "['\u2019\u2018`]")
    return pattern


def episode_label(number, title, show_name=None):
    """Tidy, scannable label for an episode row.

    Inside a show folder the show name is redundant, so it is dropped; what is
    left is 'E06' when nothing distinguishes the episode, or 'E06 · extra text'.
    Hashtags ("#Ceykar #7stagesoflove"), subtitle/quality tails and pipe-suffixes
    are removed - they are noise repeated on every row.
    """
    text = (title or '').strip()
    cleaned = text

    if number is not None:
        cleaned = re.sub(r'\b(?:episode|b[oö]l[üu]m)\s*0*%d\b' % number, ' ',
                         cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'\b0*%d\s*\.?\s*(?:episode|b[oö]l[üu]m)\b' % number, ' ',
                         cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'\s*#0*%d\s*$' % number, ' ', cleaned)

    # season text is redundant once the label carries "S2E01"
    cleaned = re.sub(r'\b(?:season|sezon)\s*\d+\b|\b\d+\.?\s*(?:sezon|season)\b'
                     r'|\bS\d{1,2}\b', ' ', cleaned, flags=re.IGNORECASE)
    cleaned = _HASHTAG.sub(' ', cleaned)
    cleaned = _SUBS_TAIL.sub(' ', cleaned)
    cleaned = re.split(r'\s*\|\s*', cleaned)[0]
    cleaned = re.sub(r'[\(\[][^\)\]]*\b(?:4k|uhd|hd|fhd|full)\b[^\)\]]*[\)\]]',
                     ' ', cleaned, flags=re.IGNORECASE)

    if show_name:
        cleaned = re.sub(r'^\s*' + _show_pattern(show_name) + r'\s*[-–:|,]?\s*', '',
                         cleaned, flags=re.IGNORECASE)

    cleaned = re.sub(r'\s{2,}', ' ', cleaned)
    cleaned = _EDGE_SEP.sub('', cleaned).strip()

    if number is None:
        return cleaned or text

    prefix = 'E%02d' % number
    return '%s · %s' % (prefix, cleaned) if cleaned else prefix


def season_from(title):
    """Season number when the title states one, else None."""
    match = re.search(r'\bseason\s*(\d+)', title or '', re.IGNORECASE)
    if not match:
        match = re.search(r'\b(\d+)\s*\.?\s*sezon\b', title or '', re.IGNORECASE)
    return int(match.group(1)) if match else None


def _add_video(video, channel_name, show_name=None):
    title = video['title']
    number = video.get('number')
    english = video.get('english')
    thumb = (video.get('thumb')
             or 'https://i.ytimg.com/vi/%s/hqdefault.jpg' % video['id'])

    season = season_from(title)
    label = episode_label(number, title, show_name)
    if season is not None and number is not None and label.startswith('E'):
        label = 'S%d%s' % (season, label)
    list_item = xbmcgui.ListItem(label=label)
    list_item.setArt({'thumb': thumb, 'poster': thumb,
                      'icon': ADDON_PATH + '/icon.png',
                      'fanart': ADDON_PATH + '/fanart.jpg'})
    note = ('English subtitles are burned into the video.' if english else
            'Turkish audio - this channel carries no English subtitles.')
    apply_info(list_item, title=title,
               plot='%s\n\n%s' % (channel_name, note),
               season=season_from(title), episode=number)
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
SHOW_CACHE_VERSION = 3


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
        if time.time() - data.get('time', 0) > CACHE_MINUTES * 60:
            return None
        return data.get('shows')
    except Exception:
        return None


def _write_cache(shows):
    try:
        handle = xbmcvfs.File(_cache_path(), 'w')
        handle.write(json.dumps({'version': SHOW_CACHE_VERSION,
                                 'time': time.time(),
                                 'shows': shows}).encode('utf-8'))
        handle.close()
    except Exception as exc:
        log('Could not write cache: %s' % exc, xbmc.LOGWARNING)


EPISODE_CACHE_VERSION = 1


def _episode_cache_path():
    folder = xbmcvfs.translatePath(
        'special://profile/addon_data/%s/' % ADDON.getAddonInfo('id'))
    if not xbmcvfs.exists(folder):
        xbmcvfs.mkdirs(folder)
    return folder + 'episodes_cache.json'


def _read_episode_cache():
    try:
        handle = xbmcvfs.File(_episode_cache_path())
        raw = handle.read()
        handle.close()
        data = json.loads(raw)
        if data.get('version') != EPISODE_CACHE_VERSION:
            return {}
        return data.get('playlists') or {}
    except Exception:
        return {}


def _write_episode_cache(playlists):
    try:
        handle = xbmcvfs.File(_episode_cache_path(), 'w')
        handle.write(json.dumps({'version': EPISODE_CACHE_VERSION,
                                 'playlists': playlists}).encode('utf-8'))
        handle.close()
    except Exception as exc:
        log('Could not write episode cache: %s' % exc, xbmc.LOGWARNING)


def cached_episodes(playlist_id, refresh=False):
    """Episode list for a playlist, cached per playlist id.

    A long-running show is 20+ API pages; without this every open re-fetched the
    whole thing (Elif: 1060 episodes = 22 units and several seconds).
    """
    store = _read_episode_cache()
    entry = store.get(playlist_id)

    if entry and not refresh:
        if time.time() - entry.get('time', 0) <= CACHE_MINUTES * 60:
            log('Episode cache hit for %s (%d episodes)'
                % (playlist_id, len(entry.get('items') or [])))
            return entry.get('items') or []

    items = api_playlist_videos(playlist_id)
    if items:
        store[playlist_id] = {'time': time.time(), 'items': items}
        # keep the cache from growing forever
        if len(store) > 40:
            oldest = sorted(store.items(), key=lambda kv: kv[1].get('time', 0))
            store = dict(oldest[-40:])
        _write_episode_cache(store)
    return items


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
    """One entry per (season, episode), preferring English subs.

    Several channels upload the same episode, so a raw merge shows "1, 1, 1".
    The season is part of the key, otherwise merging season playlists loses
    every S1E01 behind S2E01.
    """
    by_number = {}
    for episode in episodes:
        number = (episode.get('season'), episode.get('number'))
        current = by_number.get(number)
        if current is None:
            by_number[number] = episode
            continue
        better = (bool(episode.get('english')), len(episode.get('title') or ''))
        worse = (bool(current.get('english')), len(current.get('title') or ''))
        if better > worse:
            by_number[number] = episode

    return [by_number[n] for n in sorted(
        by_number, key=lambda k: (k[0] is None, k[0] or 0, k[1] or 0))]


CHANNEL_CACHE_TTL = 24 * 60 * 60      # the channel set changes slowly


def _channel_cache_path():
    folder = xbmcvfs.translatePath(
        'special://profile/addon_data/%s/' % ADDON.getAddonInfo('id'))
    if not xbmcvfs.exists(folder):
        xbmcvfs.mkdirs(folder)
    return folder + 'channels_cache.json'


def cached_discovery(limit=40):
    """Channel discovery, cached for a day (it is 6 full search pages)."""
    try:
        handle = xbmcvfs.File(_channel_cache_path())
        raw = handle.read()
        handle.close()
        data = json.loads(raw)
        if time.time() - data.get('time', 0) <= CHANNEL_CACHE_TTL:
            channels = [tuple(pair) for pair in data.get('channels') or []]
            if channels:
                log('Channel cache hit (%d channels)' % len(channels))
                return channels
    except Exception:
        pass

    channels = discover_channels(limit=limit)
    if channels:
        try:
            handle = xbmcvfs.File(_channel_cache_path(), 'w')
            handle.write(json.dumps({'time': time.time(),
                                     'channels': channels}).encode('utf-8'))
            handle.close()
        except Exception as exc:
            log('Could not cache channels: %s' % exc, xbmc.LOGWARNING)
    return channels


def configured_channels():
    """Channels to crawl: the settings list, else free scraped discovery."""
    raw = (ADDON.getSetting('api_channels') or '').strip()
    if raw:
        ids = [part.strip() for part in re.split(r'[,\s]+', raw) if part.strip()]
        return [(cid, cid) for cid in ids]
    return cached_discovery()


EPISODE_WORDS = re.compile(r'b[oö]l[üu]m|episode|full|tam b[oö]l[üu]m', re.IGNORECASE)


def order_candidates(pool):
    """Rank a show's playlists: real episode collections first, then by size.

    A show can be split over many playlists ("ARAFTA", "Arafta S1", "Arafta S2",
    plus teaser/shots collections). Titles that say Bölüm/Episode/Full are far
    more likely to hold episodes, so they are fetched first; teaser playlists are
    often the largest, which is why size alone is the wrong signal.
    """
    return sorted(pool, key=lambda item: (
        0 if EPISODE_WORDS.search(item.get('title') or '') else 1,
        -(item.get('count') or 0)))


def crawl_playlist_shows():
    """Build the show index from channels' playlists (needs an API key).

    A playlist *is* a show here: playlistItems.list then returns its episodes in
    order for 1 quota unit per 50, which is what makes complete series listings
    possible.
    """
    each = configured_channels()
    if not each:
        return {}

    # One batch round trip for every channel instead of one call per channel.
    started = time.time()
    fields = ('items(id,snippet(title,thumbnails),contentDetails/itemCount),'
              'nextPageToken')
    payloads = api_batch([('playlists',
                           {'part': 'snippet,contentDetails',
                            'fields': fields,
                            'channelId': cid, 'maxResults': 50})
                          for cid, _ in each])

    if not any(payloads):
        # batch unusable (bad key / API off) - try one direct call to confirm,
        # then fall back to the scraper rather than failing 40 times
        api_playlists(each[0][0])
        log('API unusable - falling back to the scraper', xbmc.LOGWARNING)
        return {}

    log('Batched %d channel queries in %.2fs'
        % (len(each), time.time() - started))

    batches = []
    for payload in payloads:
        items = []
        for item in (payload or {}).get('items') or []:
            snippet = item.get('snippet') or {}
            title = _plain(snippet.get('title'))
            if not title or NOT_A_SHOW.search(title):
                continue
            items.append({
                'id': item.get('id'),
                'title': title,
                'count': (item.get('contentDetails') or {}).get('itemCount') or 0,
                'thumb': best_thumb(snippet),
            })
        batches.append(items)

    skip = clip_playlists()
    shows = {}
    for (cid, channel_name), playlists in zip(each, batches):
        for playlist in playlists:
            display = clean_playlist_title(playlist['title'])
            if NOT_A_SHOW.search(display) or FOREIGN_MARK.search(playlist['title']):
                continue
            if display.lower().strip(' .!') in GENERIC_NAMES:
                continue
            if re.match(r'^(?:top|best)\s*\d+$', display, re.IGNORECASE):
                continue
            if playlist['id'] in skip:
                continue
            key = show_key(display)
            if not key:
                continue
            entry = {
                'playlist': playlist['id'],
                'count': playlist['count'],
                'thumb': playlist.get('thumb') or '',
                'channel': channel_name,
                'title': playlist['title'],
            }
            existing = shows.get(key)
            if not existing:
                entry['name'] = display
                entry['candidates'] = [entry['playlist']]
                shows[key] = entry
                continue

            # Several playlists can map to one show ("ARAFTA" teaser playlist,
            # "Arafta S1", "Arafta S2"). Keep the largest as the primary and
            # remember the rest so episode listing can fall back to a better one.
            pool = existing.setdefault('pool', [
                {'id': existing['playlist'],
                 'count': existing.get('count', 0),
                 'title': existing.get('title') or entry['title']}])
            if not any(item['id'] == playlist['id'] for item in pool):
                pool.append({'id': playlist['id'],
                             'count': playlist['count'],
                             'title': playlist['title']})
            existing['pool'] = order_candidates(pool)
            if playlist['count'] > existing.get('count', 0):
                existing.update(entry)
    log('API index: %d playlists from %d channels' % (len(shows), len(each)))
    return shows


def cache_age_minutes():
    """Age of the cached index in minutes, or None when there is no cache."""
    try:
        handle = xbmcvfs.File(_cache_path())
        raw = handle.read()
        handle.close()
        data = json.loads(raw)
        if data.get('version') != SHOW_CACHE_VERSION:
            return None
        return int((time.time() - data.get('time', 0)) / 60)
    except Exception:
        return None


def load_index(force=False):
    """Show index, from the API when a key is configured."""
    if api_available():
        cached = None if force else _read_cache()
        if cached:
            return cached
        shows = crawl_playlist_shows()
        if shows:
            _write_cache(shows)
            return shows
        log('API index empty - falling back to the scraper', xbmc.LOGWARNING)
    return crawl_shows(force=force)


def list_shows():
    shows = load_index()

    if not shows:
        notify('Could not load shows from YouTube.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    ordered = sorted(
        shows.items(),
        key=lambda kv: (-(kv[1].get('count') if kv[1].get('playlist')
                          else len(kv[1].get('episodes') or [])),
                        kv[1]['name'].lower()))

    for key, bucket in ordered:
        count = bucket.get('count') if bucket.get('playlist') else len(bucket.get('episodes') or [])
        count = count or 0
        label = '%s (%d episode%s)' % (bucket['name'], count,
                                       '' if count == 1 else 's')
        list_item = xbmcgui.ListItem(label=label)
        if bucket.get('playlist'):
            thumb = bucket.get('thumb') or (ADDON_PATH + '/fanart.jpg')
        else:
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


CLIP_LIST_VERSION = 1


def _clip_list_path():
    folder = xbmcvfs.translatePath(
        'special://profile/addon_data/%s/' % ADDON.getAddonInfo('id'))
    if not xbmcvfs.exists(folder):
        xbmcvfs.mkdirs(folder)
    return folder + 'clip_playlists.json'


def clip_playlists():
    try:
        handle = xbmcvfs.File(_clip_list_path())
        raw = handle.read()
        handle.close()
        data = json.loads(raw)
        if data.get('version') == CLIP_LIST_VERSION:
            return set(data.get('ids') or [])
    except Exception:
        pass
    return set()


def mark_clip_playlist(playlist_id):
    ids = clip_playlists()
    if playlist_id in ids:
        return
    ids.add(playlist_id)
    try:
        handle = xbmcvfs.File(_clip_list_path(), 'w')
        handle.write(json.dumps({'version': CLIP_LIST_VERSION,
                                 'ids': sorted(ids)}).encode('utf-8'))
        handle.close()
        log('Marked playlist %s as a clips list' % playlist_id)
    except Exception as exc:
        log('Could not save clip list: %s' % exc, xbmc.LOGWARNING)


def _episodes_from_playlist(playlist_id, bucket):
    """Full episodes of one playlist.

    Duration decides whether an item is an episode: Turkish episodes run 90-150
    minutes and clips are minutes, which is far more reliable than the title
    (scene clips often contain "21. Bölüm" while a real episode's title may carry
    no number at all). The title is still used to read the episode number.
    When durations are unavailable, the title heuristics decide.
    """
    videos = cached_episodes(playlist_id)
    if not videos:
        return []

    durations = ensure_durations([video['id'] for video in videos])
    episodes = []
    fallback_index = 0

    for video in videos:
        fallback_index += 1
        seconds = durations.get(video['id'])
        parsed = parse_episode(video['title'])

        if seconds is not None:
            if seconds < MIN_EPISODE_SECONDS:
                continue                     # short -> clip, regardless of title
        elif not parsed:
            continue                         # no duration and no number -> skip

        number = parsed['number'] if parsed else fallback_index
        episodes.append({
            'id': video['id'],
            'title': video['title'],
            'thumb': video.get('thumb') or '',
            'number': number,
            'season': season_from(video['title']),
            'english': bool(ENGLISH_MARK.search(video['title'])),
            'duration': seconds,
            'channel': bucket.get('channel') or bucket['name'],
            'published': video.get('published', ''),
        })
    return episodes


def show_episodes(key):
    shows = load_index()
    bucket = shows.get(key)

    if not bucket:
        notify('That show is no longer in the index.')
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    if bucket.get('playlist'):
        # Several playlists can map to one show ("ARAFTA" teasers, "Arafta S1",
        # "Arafta S2"). Try up to three and keep whichever holds the most real
        # episodes, then stop early once one looks convincing.
        pool = bucket.get('pool') or [
            {'id': bucket['playlist'], 'count': bucket.get('count', 0),
             'title': bucket.get('title') or ''}]
        pool = order_candidates(pool)[:10]

        gathered = []
        best_playlist = pool[0]['id'] if pool else bucket['playlist']
        used = 0
        fetched_items = 0

        for item in pool:
            playlist_items = cached_episodes(item['id'])
            fetched_items += len(playlist_items)
            found = _episodes_from_playlist(item['id'], bucket)
            if found:
                used += 1
            gathered.extend(found)

        log('%s: merged %d episodes from %d/%d candidate playlists'
            % (bucket['name'], len(gathered), used, len(pool)))
        episodes = dedupe_episodes(gathered)

        if not episodes and not fetched_items:
            # Nothing came back at all - the API failed, this is NOT a clips
            # playlist. Never prune on this, or a transient error wipes the index.
            notify('Could not load episodes from YouTube. Try again.')
            xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
            return

        if not episodes:
            mark_clip_playlist(best_playlist)
            # drop it from the index so it stops advertising episodes it lacks
            stored = load_index()
            if key in stored:
                stored.pop(key)
                _write_cache(stored)
                log('%s removed from the index (no full episodes)' % bucket['name'])
            notify('No full episodes in this playlist.')
            xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
            return

        bucket['episodes'] = episodes
        bucket['playlist'] = best_playlist

        # The playlist's itemCount counts clips too, so the label could claim
        # "201 episodes" when there are 1. Store the real count once known.
        if bucket.get('count') != len(episodes):
            log('%s: %s items -> %d full episodes (count updated)'
                % (bucket['name'], bucket.get('count'), len(episodes)))
            bucket['count'] = len(episodes)
            stored = load_index()
            if key in stored:
                stored[key]['count'] = len(episodes)
                stored[key]['playlist'] = best_playlist
                _write_cache(stored)
    else:
        try:
            deepen_show(key, bucket)
        except Exception as exc:
            log('Deepen failed: %s' % exc, xbmc.LOGWARNING)

        episodes = bucket['episodes']

    log('%s -> %d episodes' % (bucket['name'], len(episodes)))
    for video in episodes:
        _add_video(video, video.get('channel') or bucket['name'], bucket['name'])

    xbmcplugin.setContent(HANDLE, 'episodes')
    xbmcplugin.endOfDirectory(HANDLE)


def refresh_shows():
    try:
        _write_episode_cache({})
    except Exception:
        pass
    shows = load_index(force=True)
    notify('Re-crawled YouTube: %d shows.' % len(shows))
    list_shows()


# ---------------------------------------------------------------------------
# Playback
# ---------------------------------------------------------------------------

def adaptive_available():
    try:
        return xbmc.getCondVisibility('System.HasAddon(inputstream.adaptive)') == 1
    except Exception:
        return True


def youtube_addon_available():
    try:
        return xbmc.getCondVisibility('System.HasAddon(%s)' % YOUTUBE_PLUGIN) == 1
    except Exception:
        return True


def ytdlp_available():
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:
        return False


def ytdlp_stream(video_id):
    """Resolve a direct stream with yt-dlp, when the module is available."""
    try:
        import yt_dlp
    except Exception:
        return None

    options = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'format': 'best[protocol^=m3u8]/best[protocol^=http]/best',
    }
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(
                'https://www.youtube.com/watch?v=%s' % video_id, download=False)
        return info.get('url')
    except Exception as exc:
        log('yt-dlp failed for %s: %s' % (video_id, exc), xbmc.LOGWARNING)
        return None


def play_video(video_id):
    """Play via the YouTube add-on, or yt-dlp, per the Player setting.

    'Auto' prefers the YouTube add-on (it handles the DASH/hls plumbing and
    updates itself) and falls back to yt-dlp so playback survives the add-on
    being missing or broken.
    """
    want_addon = PLAYER_MODE in ('0', '1')
    want_ytdlp = PLAYER_MODE in ('0', '2')

    if want_addon and youtube_addon_available():
        log('Playing via YouTube add-on: %s' % video_id)
        list_item = xbmcgui.ListItem(path='plugin://%s/play/?video_id=%s'
                                    % (YOUTUBE_PLUGIN, video_id))
        list_item.setContentLookup(False)
        xbmcplugin.setResolvedUrl(HANDLE, True, list_item)
        return

    if want_ytdlp:
        url = ytdlp_stream(video_id)
        if url:
            log('Playing via yt-dlp: %s' % url[:90])
            list_item = xbmcgui.ListItem(path=url)
            list_item.setContentLookup(False)
            if '.m3u8' in url:
                list_item.setMimeType('application/vnd.apple.mpegurl')
                if adaptive_available():
                    list_item.setProperty('inputstream', 'inputstream.adaptive')
            xbmcplugin.setResolvedUrl(HANDLE, True, list_item)
            return
        log('yt-dlp could not resolve %s' % video_id, xbmc.LOGWARNING)

    if want_addon:
        notify('Install "YouTube" (plugin.video.youtube), or the yt-dlp module, '
               'to play these videos.', error=True)
    else:
        notify('Could not resolve this video.', error=True)
    xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def show_root():
    age = cache_age_minutes()
    if age is None:
        refresh_label = 'Refresh YouTube Index (no cache yet)'
    else:
        refresh_label = 'Refresh YouTube Index (cached %d min ago)' % age

    entries = [
        (32010, 'Shows (grouped)', build_url(action='shows')),
        (32011, 'Search', build_url(action='search')),
        (32012, 'Browse Channels', build_url(action='browse')),
        (32013, 'Newest Episodes', build_url(action='newest')),
        (32014, refresh_label, build_url(action='refresh')),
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
# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def show_root():
    age = cache_age_minutes()
    if age is None:
        refresh_label = 'Refresh YouTube Index (no cache yet)'
    else:
        refresh_label = 'Refresh YouTube Index (cached %d min ago)' % age

    entries = [
        (32010, 'Shows (grouped)', build_url(action='shows')),
        (32011, 'Search', build_url(action='search')),
        (32012, 'Browse Channels', build_url(action='browse')),
        (32013, 'Newest Episodes', build_url(action='newest')),
        (32014, refresh_label, build_url(action='refresh')),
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
