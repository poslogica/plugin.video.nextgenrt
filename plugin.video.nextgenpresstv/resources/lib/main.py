# -*- coding: utf-8 -*-
"""NextGen PressTV Documentaries - Kodi video plugin.

Scrapes https://www.presstv.co.uk/doc for documentary VOD and exposes it as a
Kodi directory tree.

Notes on the 2026-12 site move (see HANDOFF.md):
  * presstv.ir was retired - the domain now serves an EXPIRED certificate
    (CN=presstv.co.uk, notAfter 2026-11-22) and redirects to presstv.co.uk.
    Every request to presstv.ir fails TLS verification, so all URLs here use
    presstv.co.uk.
  * VOD playlists live on video.presstv.co.uk, live on live.presstv.co.uk.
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

BASE_URL = 'https://www.presstv.co.uk'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
HTTP_TIMEOUT = 30

# (path, string id, fallback label)
CATEGORIES = [
    ('/doc', 32018, 'Latest Documentaries'),
    ('/doc/section/601', 32010, 'PressTV - Iran'),
    ('/doc/section/602', 32011, 'PressTV - Imperialism'),
    ('/doc/section/603', 32012, 'PressTV - Resistance'),
    ('/doc/section/604', 32013, 'PressTV - Biography'),
    ('/doc/section/605', 32014, 'PressTV - Religion'),
    ('/doc/section/606', 32015, 'PressTV - West Asia'),
    ('/doc/section/607', 32016, 'PressTV - World'),
    ('/live', 32017, 'PressTV - Live Stream'),
]

LIVE_PATH = '/live'


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log(message, level=xbmc.LOGINFO):
    xbmc.log('NextGen PressTV - %s' % message, level)


def notify(message, error=False):
    """Show a Kodi toast. Never let a failed notification break playback."""
    try:
        xbmcgui.Dialog().notification(
            'NextGen PressTV', message,
            xbmcgui.NOTIFICATION_ERROR if error else xbmcgui.NOTIFICATION_INFO,
            5000)
    except Exception:
        pass


def build_url(**params):
    """Build a plugin:// URL with properly encoded parameters."""
    return '%s?%s' % (PLUGIN_URL, urlencode(params))


def _decode_body(response):
    """Read an HTTP response body, honouring Content-Encoding."""
    raw = response.read()
    encoding = (response.headers.get('Content-Encoding') or '').lower()
    if encoding == 'gzip':
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass  # fall through and try the raw bytes
    return raw


def fetch_text(url):
    """Fetch a URL and return decoded text, or None on any failure."""
    try:
        request = Request(url, headers={
            'User-Agent': USER_AGENT,
            'Accept-Encoding': 'gzip',
        })
        response = urlopen(request, timeout=HTTP_TIMEOUT)
        body = _decode_body(response)
        return body.decode('utf-8', 'replace')
    except Exception as exc:
        log('Fetch failed for %s: %s' % (url, exc), xbmc.LOGWARNING)
        return None


def apply_info(list_item, title=None, plot=None, genres=None, year=None):
    """Set video metadata on a ListItem across Kodi 19 and Kodi 20+.

    Kodi 20+ exposes ListItem.getVideoInfoTag(); Kodi 19 does not, so fall back
    to the legacy setInfo() call. addon.xml still advertises xbmc.python 3.0.1
    (Kodi 19), so this shim matters.
    """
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
    if year:
        try:
            tag.setYear(year)
        except AttributeError:
            pass


def add_art(list_item, thumb=None):
    """Attach artwork; thumbnails fall back to the addon fanart for a uniform look."""
    shot = thumb or (ADDON_PATH + '/fanart.jpg')
    list_item.setArt({
        'thumb': shot,
        'poster': shot,
        'icon': ADDON_PATH + '/icon.png',
        'fanart': ADDON_PATH + '/fanart.jpg',
    })


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def _extract_m3u8_url(html):
    """Extract an HLS playlist URL from page HTML."""
    # Prefer the PressTV video host so we do not latch onto an ad or tracker.
    match = re.search(r'(https?://video\.presstv\.[a-z.]+/[^"\'\s<>]+\.m3u8[^"\'\s<>]*)', html)
    if not match:
        match = re.search(r'(https?://[^"\'\s<>]+\.m3u8[^"\'\s<>]*)', html)
    if match:
        log('Found m3u8 URL: %s' % match.group(1))
        return match.group(1)
    return None


def _extract_mp4_url(html):
    """Extract a direct MP4 URL from page HTML."""
    match = re.search(r'(https?://video\.presstv\.[a-z.]+/[^"\'\s<>]+\.mp4[^"\'\s<>]*)', html)
    if not match:
        match = re.search(r'(https?://[^"\'\s<>]+\.mp4[^"\'\s<>]*)', html)
    if match:
        log('Found MP4 URL: %s' % match.group(1))
        return match.group(1)
    return None


def _extract_file_pattern(html):
    """Extract the URL from a player config ``file: "..."`` value."""
    match = re.search(r'file\s*:\s*["\']([^"\']+)["\']', html)
    if match:
        log('Found stream URL (file pattern): %s' % match.group(1))
        return match.group(1)
    return None


def _extract_source_tag(html):
    """Extract a URL from a <source> tag."""
    match = re.search(r'<source[^>]+src=["\']([^"\']+)["\']', html, re.DOTALL)
    if match:
        log('Found stream URL (source tag): %s' % match.group(1))
        return match.group(1)
    return None


def _extract_from_iframe(html):
    """Follow an <iframe> embed one level and look for a playlist."""
    match = re.search(r'<iframe[^>]+src=["\']([^"\']+)["\']', html, re.DOTALL)
    if not match:
        return None

    iframe_url = match.group(1).strip()
    if not iframe_url or iframe_url.startswith('//'):
        iframe_url = 'https:' + iframe_url
    elif not iframe_url.startswith('http'):
        iframe_url = BASE_URL + iframe_url

    iframe_html = fetch_text(iframe_url)
    if not iframe_html:
        return None
    return _extract_m3u8_url(iframe_html) or _extract_file_pattern(iframe_html)


def resolve_stream_url(page_url):
    """Resolve a documentary page to a playable stream URL."""
    html = fetch_text(page_url)
    if not html:
        return None

    for extractor in (_extract_file_pattern, _extract_m3u8_url, _extract_mp4_url,
                      _extract_source_tag, _extract_from_iframe):
        stream_url = extractor(html)
        if stream_url:
            return stream_url

    log('No stream URL found on %s' % page_url, xbmc.LOGWARNING)
    return None


# ---------------------------------------------------------------------------
# Directory building
# ---------------------------------------------------------------------------

def _slug_to_title(slug):
    """Turn a URL slug into a readable title.

    Slugs are inconsistently cased on the site - some are already
    "Ajax-Operation-1953", others are "fight-for-peace-p2". Only apply
    title-casing when the slug carries no capitalisation of its own, so we do
    not turn "Hormuz-The-Story-of-a-Strait" into "Hormuz The Story Of A Strait".
    """
    spacing_fixed = slug.replace('-', ' ').replace('_', ' ').strip()

    if spacing_fixed == spacing_fixed.lower():
        title = spacing_fixed.title()
    else:
        title = spacing_fixed

    title = re.sub(r'\s+', ' ', title).strip()
    # PressTV suffixes most documentary slugs with "-PressTV".
    title = re.sub(r'\s*PressTV$', '', title, flags=re.IGNORECASE).strip()
    return title


def extract_documentaries(html):
    """Return [{url, title, thumb}] for every /doc/Detail/ link on a page.

    The site emits unquoted attributes (``href=/doc/Detail/...``), so the
    patterns deliberately accept both quoted and bare values. Each card is::

        <a href=/doc/Detail/2026/08/19/774674/slug class=...>
          <div ...><img src=//cdn.presstv.co.uk/Photo/....jpg
                       alt="Ajax Operation: The 1953 coup in Iran">
          ...

    The ``alt`` text is a better title than the URL slug, so it is preferred;
    the image (protocol-relative, so given https:) becomes the thumbnail.
    """
    documents = []
    seen = set()

    anchor = re.compile(
        r'<a\s+href=(?:"|\')?/doc/Detail/([^"\'\s>]+)(?:"|\')?[^>]*>(.*?)</a>',
        re.DOTALL | re.IGNORECASE)

    for slug, inner in anchor.findall(html):
        path = '/doc/Detail/' + slug
        if path in seen:
            continue
        seen.add(path)

        image = re.search(r'<img[^>]+src=(?:"|\')?(//[^"\'\s>]+)', inner, re.IGNORECASE)
        alt = re.search(r'alt=(?:"|\')([^"\']*)', inner, re.IGNORECASE)

        title = (alt.group(1).strip() if alt else '') or \
            _slug_to_title(slug.rstrip('/').split('/')[-1])
        if len(title) < 3:
            continue

        documents.append({
            'url': BASE_URL + path,
            'title': title,
            'thumb': ('https:' + image.group(1)) if image else '',
        })

    log('Extracted %d documentaries' % len(documents))
    return documents


def show_categories():
    """Top level: browse the documentary categories plus the live stream."""
    for path, string_id, fallback in CATEGORIES:
        label = ADDON.getLocalizedString(string_id) or fallback
        list_item = xbmcgui.ListItem(label=label)
        add_art(list_item)
        apply_info(list_item, title=label)
        is_playable = path == LIVE_PATH
        if is_playable:
            list_item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(
            handle=HANDLE, url=build_url(action='browse', url=path),
            listitem=list_item, isFolder=not is_playable)

    xbmcplugin.endOfDirectory(HANDLE)


def browse_documentaries(path):
    """List the documentaries inside a category (or resolve the live stream)."""
    page_url = BASE_URL + path if path.startswith('/') else path

    if path.rstrip('/') == LIVE_PATH:
        play_stream(page_url)
        return

    html = fetch_text(page_url)
    if not html:
        notify('Could not load PressTV (%s). Site may be down.' % page_url, error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    documents = extract_documentaries(html)
    if not documents:
        log('No documentaries found on %s' % page_url, xbmc.LOGWARNING)
        notify('No documentaries found in this category.')
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    for doc in documents:
        list_item = xbmcgui.ListItem(label=doc['title'])
        add_art(list_item, thumb=doc.get('thumb'))
        apply_info(list_item, title=doc['title'], genres=['Documentary'])
        list_item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(
            handle=HANDLE, url=build_url(action='play', url=doc['url']),
            listitem=list_item, isFolder=False)

    xbmcplugin.endOfDirectory(HANDLE)


# ---------------------------------------------------------------------------
# Playback
# ---------------------------------------------------------------------------

def play_stream(page_url):
    """Resolve a documentary/live page and hand the stream to Kodi."""
    log('Resolving stream from: %s' % page_url)
    stream_url = resolve_stream_url(page_url)

    if not stream_url:
        notify('Could not resolve a stream for this video.', error=True)
        xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())
        return

    log('Playing: %s' % stream_url)
    list_item = xbmcgui.ListItem(path=stream_url)
    list_item.setContentLookup(False)

    is_hls = '.m3u8' in stream_url
    if is_hls:
        list_item.setMimeType('application/vnd.apple.mpegurl')
        if _adaptive_available():
            list_item.setProperty('inputstream', 'inputstream.adaptive')
        else:
            log('inputstream.adaptive missing - falling back to default player',
                xbmc.LOGWARNING)

    xbmcplugin.setResolvedUrl(HANDLE, True, list_item)


def _adaptive_available():
    try:
        return xbmc.getCondVisibility('System.HasAddon(inputstream.adaptive)') == 1
    except Exception:
        return True


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run():
    if len(sys.argv) > 2 and sys.argv[2]:
        params_str = sys.argv[2]
        if params_str.startswith('?'):
            params_str = params_str[1:]
        params = {k: v[0] for k, v in parse_qs(params_str).items() if v}
    else:
        params = {}

    action = params.get('action', '')
    url = params.get('url', '')
    log('Params: %s' % params)

    try:
        if action == 'browse' and url:
            browse_documentaries(url)
        elif action == 'play' and url:
            play_stream(url)
        else:
            show_categories()
    except Exception as exc:
        log('Unhandled error: %s' % exc, xbmc.LOGERROR)
        log(traceback.format_exc(), xbmc.LOGERROR)
        notify('PressTV addon error: %s' % exc, error=True)
        try:
            xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        except Exception:
            pass


if __name__ == '__main__':
    run()
