# -*- coding: utf-8 -*-
"""NextGen RT News - Kodi video plugin.

Lists the RT live channels and resolves each to its HLS playlist.

Endpoint churn (verified 2026-12-02, see HANDOFF.md):
  * rt.com moved to rt-english.com, actualidad.rt.com -> actualidad-rt.com,
    arabic.rt.com -> rtarabic.com, de.rt.com -> de-rt.com,
    francais.rt.com -> rtenfrancais.tv. The old hosts still 301, but we use
    the canonical ones directly to avoid an extra round trip.
  * rtd.rt.com/on-air/ no longer redirects to a player - it lands on the
    rtdoc.tv homepage, which carries no stream. The working RT Doc live page
    is https://en.rtdoc.tv/live.
  * RT America was shut down in 2022; rtamerica.rttv.com returns 404 and
    /on-air/rt-america-air simply redirects to the generic /on-air/ page, so
    the old "RT News - US" entry could never play and has been removed.
"""

import sys
import re
import gzip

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

USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
HTTP_TIMEOUT = 30

# (page url, string id, fallback label, known-good playlist)
#
# The playlist is only a safety net: we always try to scrape it off the page
# first so the addon keeps working when the CDN paths change.
# (page url, string id, fallback label, known-good playlist, channel tile)
#
# The tile is a generated 640x360 image from resources/media/ (see
# .devtools/make_channel_tiles.py). RT's per-language sites expose no usable
# 16:9 channel artwork - only the English on-air page carries a live still, and
# every other live-<lang>.jpeg 404s - so a uniform generated set is used instead
# of a mix of differently sized logos.
RT_STREAMS = [
    ('https://rt-english.com/on-air/', 32010, 'RT News - Global',
     'https://rt-glb.rttv.com/dvr/rtnews/playlist.m3u8', 'channel_global.png'),
    ('https://en.rtdoc.tv/live', 32012, 'RT News - Documentaries',
     'https://rt-rtd.rttv.com/dvr/rtdoc/playlist.m3u8', 'channel_docs.png'),
    ('https://actualidad-rt.com/en_vivo2', 32013, 'RT News - ESP',
     'https://rt-esp.rttv.com/dvr/rtesp/playlist.m3u8', 'channel_esp.png'),
    ('https://rtarabic.com/live/', 32014, 'RT News - ARAB',
     'https://rt-arb.rttv.com/dvr/rtarab/playlist.m3u8', 'channel_arab.png'),
    ('https://de-rt.com/livetv/', 32015, 'RT News - DE',
     'https://rt-ger.rttv.com/dvr/rtdeutsch/playlist.m3u8', 'channel_de.png'),
    ('https://rtenfrancais.tv/en-direct/rt', 32016, 'RT News - FR',
     'https://rt-fra.rttv.com/dvr/rtfrance/playlist.m3u8', 'channel_fr.png'),
    ('https://rt.rs/livetv/', 32017, 'RT News - RS',
     'https://rt-srb.rttv.com/dvr/rtbalkan/playlist.m3u8', 'channel_rs.png'),
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log(message, level=xbmc.LOGINFO):
    xbmc.log('NextGen RT News - %s' % message, level)


def notify(message, error=False):
    try:
        xbmcgui.Dialog().notification(
            'NextGen RT News', message,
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


def apply_info(list_item, title=None, genres=None):
    """Set ListItem metadata on both Kodi 19 and Kodi 20+.

    addon.xml advertises xbmc.python 3.0.1 (Kodi 19), but
    getVideoInfoTag() only exists from Kodi 20, so fall back to setInfo().
    """
    try:
        tag = list_item.getVideoInfoTag()
    except AttributeError:
        info = {}
        if title:
            info['title'] = title
        if genres:
            info['genre'] = genres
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


def adaptive_available():
    try:
        return xbmc.getCondVisibility('System.HasAddon(inputstream.adaptive)') == 1
    except Exception:
        return True


# ---------------------------------------------------------------------------
# Stream extraction
# ---------------------------------------------------------------------------

def _extract_m3u8_url(html):
    """Extract an HLS playlist URL, preferring RT's own CDN."""
    match = re.search(r'(https?://[^"\'\s<>]*rttv\.com/[^"\'\s<>]+\.m3u8[^"\'\s<>]*)', html)
    if not match:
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


def _extract_from_iframe(html):
    """Follow an <iframe> embed one level and look for a playlist."""
    match = re.search(r'<iframe[^>]+src=["\']([^"\']+)["\']', html, re.DOTALL)
    if not match:
        return None

    iframe_url = match.group(1).strip()
    if iframe_url.startswith('//'):
        iframe_url = 'https:' + iframe_url
    elif not iframe_url.startswith('http'):
        return None

    # Rumble/Odysee embeds cannot be resolved to a direct stream.
    if 'rumble.com' in iframe_url or 'odysee.com' in iframe_url:
        log('Skipping unsupported embed: %s' % iframe_url, xbmc.LOGWARNING)
        return None

    iframe_html = fetch_text(iframe_url)
    if not iframe_html:
        return None
    return _extract_m3u8_url(iframe_html)


def get_stream_url(page_url, fallback=None):
    """Resolve a channel page to a playable playlist URL."""
    log('Fetching page: %s' % page_url)
    html = fetch_text(page_url)

    if html:
        for extractor in (_extract_m3u8_url, _extract_file_pattern,
                          _extract_url_pattern, _extract_source_tag,
                          _extract_from_iframe):
            stream_url = extractor(html)
            if stream_url:
                return stream_url
        log('No stream URL found in page HTML', xbmc.LOGWARNING)
    else:
        log('Page fetch failed', xbmc.LOGWARNING)

    if fallback:
        log('Falling back to known-good playlist: %s' % fallback, xbmc.LOGWARNING)
        return fallback

    return None


# ---------------------------------------------------------------------------
# Directory / playback
# ---------------------------------------------------------------------------

def list_videos():
    """List the available RT live channels."""
    for page_url, string_id, fallback_label, _playlist, tile in RT_STREAMS:
        label = ADDON.getLocalizedString(string_id) or fallback_label
        list_item = xbmcgui.ListItem(label=label)
        tile_path = ADDON_PATH + '/resources/media/' + tile
        list_item.setArt({
            'thumb': tile_path,
            'poster': tile_path,
            'icon': ADDON_PATH + '/icon.png',
            'fanart': ADDON_PATH + '/fanart.jpg',
        })
        apply_info(list_item, title=label, genres=['News'])
        list_item.setProperty('IsPlayable', 'true')
        xbmcplugin.addDirectoryItem(
            handle=HANDLE, url=build_url(action='play', url=page_url),
            listitem=list_item, isFolder=False)

    xbmcplugin.endOfDirectory(HANDLE)


def play_video(page_url):
    """Resolve a channel page and hand the playlist to Kodi."""
    fallback = None
    for known_url, _sid, _label, playlist, _tile in RT_STREAMS:
        if known_url == page_url:
            fallback = playlist
            break

    log('Playing channel page: %s' % page_url)
    stream_url = get_stream_url(page_url, fallback)

    if not stream_url:
        notify('Could not find a stream for this channel.', error=True)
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


def run():
    """Main entry point."""
    params = {}
    if len(sys.argv) > 2 and sys.argv[2]:
        params_str = sys.argv[2]
        if params_str.startswith('?'):
            params_str = params_str[1:]
        params = {k: v[0] for k, v in parse_qs(params_str).items() if v}

    log('Params: %s' % params)

    action = params.get('action', '')
    if action == 'play' and params.get('url'):
        play_video(params['url'])
    else:
        list_videos()


if __name__ == '__main__':
    run()
