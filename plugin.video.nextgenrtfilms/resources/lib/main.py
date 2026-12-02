# -*- coding: utf-8 -*-
"""NextGen RT Films - Kodi video plugin.

Browses the rt.doc documentary film catalogue and plays individual films.

Where the catalogue comes from, in priority order:

  1. The JSON endpoint the addon was originally written against
     (``rtd.rt.com/films/?json=true&...``). As of 2026-12 it no longer returns
     JSON - the host now serves the rt.doc single page app as text/html - so the
     response is validated before it is parsed, and a non-JSON body simply falls
     through to the next source.
  2. The server-rendered /films listing, scraped for /films/<id>-<slug> links.
  3. sitemap.xml, which lists every film URL. This is the only source that
     still works while the site's Elasticsearch backend is down, so it is
     paginated locally to keep browsing usable.

Upstream status (2026-12-02): every /films/<id> detail page returns HTTP 500
(Go panic: nil *elastic.Client), so playback cannot resolve until the site
recovers. That failure is reported to the user rather than shown as an empty
folder.
"""

import sys
import re
import gzip
import json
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
FILMS_PAGE_URL = BASE_URL + '/films'
SITEMAP_URL = BASE_URL + '/sitemap.xml'

# The historical JSON endpoint. Kept first because it is the richest source
# (titles, plots, thumbnails, paging) whenever it is serving JSON again.
FILMS_API_URL = ('https://rtd.rt.com/films/'
                 '?json=true&letter=&order=aired&page={page}&search=')
FILMS_API_BASE = 'https://rtd.rt.com'

USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
HTTP_TIMEOUT = 30

# Page size used when we have to paginate a flat list (scrape / sitemap).
FALLBACK_PAGE_SIZE = 60


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log(message, level=xbmc.LOGINFO):
    xbmc.log('NextGen RT Films - %s' % message, level)


def notify(message, error=False):
    try:
        xbmcgui.Dialog().notification(
            'NextGen RT Films', message,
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


def fetch_bytes(url):
    """Fetch a URL and return the raw body, or None on failure."""
    try:
        request = Request(url, headers={
            'User-Agent': USER_AGENT,
            'Accept-Encoding': 'gzip',
        })
        response = urlopen(request, timeout=HTTP_TIMEOUT)
        return _decode_body(response)
    except Exception as exc:
        log('Fetch failed for %s: %s' % (url, exc), xbmc.LOGWARNING)
        return None


def fetch_text(url):
    body = fetch_bytes(url)
    if body is None:
        return None
    return body.decode('utf-8', 'replace')


def apply_info(list_item, title=None, plot=None, genres=None):
    """Set ListItem metadata on both Kodi 19 and Kodi 20+."""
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


def adaptive_available():
    try:
        return xbmc.getCondVisibility('System.HasAddon(inputstream.adaptive)') == 1
    except Exception:
        return True


def _slug_to_title(slug):
    """Turn ``495-men-of-salt`` into ``Men of Salt``.

    Some catalogue entries have an empty slug (``679--``), in which case we fall
    back to the numeric id so the entry still has a unique, meaningful label.
    """
    numeric_id = re.match(r'^(\d+)', slug)
    slug = re.sub(r'^\d+-', '', slug).strip('-')
    title = slug.replace('-', ' ').replace('_', ' ').strip()
    if title == title.lower():
        title = title.title()
    title = re.sub(r'\s+', ' ', title).strip()
    if not title:
        return 'Film %s' % (numeric_id.group(1) if numeric_id else '')
    return title


# ---------------------------------------------------------------------------
# Catalogue sources
# ---------------------------------------------------------------------------

def _films_from_json(page):
    """Try the JSON endpoint. Returns (films, pagination) or (None, None)."""
    url = FILMS_API_URL.format(page=page)
    raw = fetch_bytes(url)
    if not raw:
        return None, None

    text = raw.decode('utf-8', 'replace').lstrip()
    if not text.startswith('{'):
        log('JSON endpoint returned non-JSON (now %.60r) - falling back'
            % text[:60], xbmc.LOGWARNING)
        return None, None

    try:
        payload = json.loads(text)
    except ValueError as exc:
        log('JSON decode failed: %s' % exc, xbmc.LOGWARNING)
        return None, None

    data = payload.get('json_data') or {}
    films = []
    for entry in data.get('films') or []:
        title = (entry.get('title') or '').strip()
        film_url = (entry.get('film_url') or '').strip()
        if not title or not film_url:
            continue
        if not film_url.startswith('http'):
            film_url = FILMS_API_BASE + film_url

        thumbnail = (entry.get('filename') or '').strip()
        films.append({
            'title': title,
            'url': film_url,
            'plot': (entry.get('title_extra') or '').strip(),
            'genre': (entry.get('headline') or '').strip(),
            'thumbnail': thumbnail if thumbnail.startswith('http') else '',
        })

    pager = data.get('pager_data') or {}
    pagination = {
        'current_page': int(pager.get('current_page') or page),
        'last_page': int(pager.get('last_page') or page),
        'total_entries': int(pager.get('total_entries') or len(films)),
    }

    log('JSON source: %d films (page %d/%d)'
        % (len(films), pagination['current_page'], pagination['last_page']))
    return films, pagination


def _films_from_listing_html(html):
    """Scrape /films for /films/<id>-<slug> links. Returns [] if none."""
    films = []
    seen = set()
    for slug in re.findall(r'href=["\'][^"\']*?/films/([0-9][^"\'/>?#]*)[^"\']*["\']',
                           html):
        if slug in seen:
            continue
        seen.add(slug)
        films.append({
            'title': _slug_to_title(slug),
            'url': BASE_URL + '/films/' + slug,
            'plot': '',
            'genre': '',
            'thumbnail': '',
        })

    log('HTML listing source: %d films' % len(films))
    return films


def _listing_meta(html):
    """Map slug -> {'title':..., 'thumb':...} from the /films cards.

    Each card is rendered twice: a desktop variant (``dcard-title``) holding a
    clickbait headline, and a mobile variant (``mcard-title``) holding the real
    programme title. Prefer the latter.

    Artwork sits in the card's ``<figure>`` as a lazy-loaded
    ``<img data-src="https://cdn.arteldoc.com/images/...">`` (352x198, 16:9).

    The listing only server-renders one page of films (37 at time of writing) and
    its "load more" button is AJAX, so ``?page=N`` returns identical markup. This
    map is therefore used to *enrich* the full sitemap catalogue rather than to
    enumerate it.
    """
    meta = {}

    # Artwork first: pair each film link with the image inside the same card.
    for block in re.findall(r'(?s)<article[^>]*>(.*?)</article>', html):
        link = re.search(r'/films/([0-9][^"\'/>?#]*)', block)
        image = re.search(r'<img[^>]+data-src=["\']([^"\']+)["\']', block)
        if not link:
            continue
        entry = meta.setdefault(link.group(1), {})
        if image and not entry.get('thumb'):
            entry['thumb'] = image.group(1)

    # Titles: dcard first, then mcard so the mobile (real) title wins.
    pattern = re.compile(
        r'class="[^"]*?(mcard|dcard)-title[^"]*"[^>]*>'
        r'\s*<a[^>]+href=["\'][^"\']*?/films/([0-9][^"\'/>?#]*)[^"\']*["\'][^>]*>'
        r'(.*?)</a>',
        re.DOTALL | re.IGNORECASE)
    for wanted in ('dcard', 'mcard'):
        for variant, slug, inner in pattern.findall(html):
            if variant.lower() != wanted:
                continue
            title = _text_of(inner)
            if title and len(title) > 1:
                meta.setdefault(slug, {})['title'] = title

    log('Listing supplied metadata for %d films' % len(meta))
    return meta


def _text_of(fragment):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', fragment)).strip()


def _films_from_sitemap(html):
    """Every /films/ entry in sitemap.xml."""
    films = []
    seen = set()
    for slug in re.findall(r'<loc>[^<]*?/films/([^<]+)</loc>', html):
        slug = slug.strip().strip('/')
        if not slug or slug in seen:
            continue
        seen.add(slug)
        films.append({
            'title': _slug_to_title(slug),
            'url': BASE_URL + '/films/' + slug,
            'plot': '',
            'genre': '',
            'thumbnail': '',
        })

    log('Sitemap source: %d films' % len(films))
    return films


def _paginate(films, page):
    total = len(films)
    last_page = max(1, (total + FALLBACK_PAGE_SIZE - 1) // FALLBACK_PAGE_SIZE)
    page = min(max(1, page), last_page)
    start = (page - 1) * FALLBACK_PAGE_SIZE
    return films[start:start + FALLBACK_PAGE_SIZE], {
        'current_page': page,
        'last_page': last_page,
        'total_entries': total,
    }


def _slug_of(film):
    return film['url'].rsplit('/films/', 1)[-1]


def collect_films(page):
    """Return (films_for_page, pagination) from the union of available sources.

    Neither catalogue source is complete on its own:
      * sitemap.xml lists ~340 films but is stale - it stops at film id ~735
        while the site is publishing ids around 3395;
      * the /films listing server-renders only the newest ~37 and its pager is
        AJAX, so ``?page=N`` returns identical markup.

    So the two are merged by slug. The listing also carries the real programme
    titles, which are used wherever both sources know a film.
    """
    films, pagination = _films_from_json(page)
    if films:
        return films, pagination

    merged = {}
    order = []

    def add(film):
        slug = _slug_of(film)
        if slug not in merged:
            merged[slug] = film
            order.append(slug)

    sitemap = fetch_text(SITEMAP_URL)
    if sitemap:
        for film in _films_from_sitemap(sitemap):
            add(film)

    html = fetch_text(FILMS_PAGE_URL)
    if html:
        meta = _listing_meta(html)
        for film in _films_from_listing_html(html):
            add(film)
        for slug, entry in meta.items():
            if slug not in merged:
                continue
            if entry.get('title'):
                merged[slug]['title'] = entry['title']
            if entry.get('thumb'):
                merged[slug]['thumbnail'] = entry['thumb']

    catalogue = [merged[slug] for slug in order]
    if not catalogue:
        return [], {'current_page': 1, 'last_page': 1, 'total_entries': 0}

    catalogue.sort(key=lambda film: film['title'].lower())
    log('Catalogue union: %d films' % len(catalogue))
    return _paginate(catalogue, page)


# ---------------------------------------------------------------------------
# Directory
# ---------------------------------------------------------------------------

def _add_film_item(film):
    list_item = xbmcgui.ListItem(label=film['title'])
    apply_info(list_item, title=film['title'], plot=film.get('plot') or None,
               genres=[film['genre']] if film.get('genre') else ['Documentary'])
    # Films the listing page exposes get their real 16:9 still; older
    # sitemap-only entries (the listing's pager is AJAX, so it cannot be paged)
    # fall back to the addon fanart so every row has a thumbnail of equal shape.
    thumb = film.get('thumbnail') or (ADDON_PATH + '/fanart.jpg')
    list_item.setArt({'thumb': thumb,
                      'poster': thumb,
                      'icon': ADDON_PATH + '/icon.png',
                      'fanart': ADDON_PATH + '/fanart.jpg'})
    list_item.setProperty('IsPlayable', 'true')
    xbmcplugin.addDirectoryItem(
        handle=HANDLE, url=build_url(action='play', url=film['url']),
        listitem=list_item, isFolder=False)


def _latest_films():
    """Films the /films page renders, with their real titles and stills."""
    html = fetch_text(FILMS_PAGE_URL)
    if not html:
        return []

    films = _films_from_listing_html(html)
    meta = _listing_meta(html)
    for film in films:
        entry = meta.get(_slug_of(film), {})
        if entry.get('title'):
            film['title'] = entry['title']
        if entry.get('thumb'):
            film['thumbnail'] = entry['thumb']

    films = [film for film in films if film['title']]
    films.sort(key=lambda film: film['title'].lower())
    return films


def list_latest():
    """Default view: the newest films, mirroring rt.doc's own /films page."""
    films = _latest_films()

    if not films:
        log('Latest listing unavailable - falling back to the full catalogue',
            xbmc.LOGWARNING)
        list_all(1)
        return

    log('Showing %d latest films' % len(films))
    for film in films:
        _add_film_item(film)

    browse = xbmcgui.ListItem(label='[COLOR yellow]All Films (A-Z) →[/COLOR]')
    browse.setArt({'thumb': ADDON_PATH + '/fanart.jpg',
                   'poster': ADDON_PATH + '/fanart.jpg',
                   'icon': ADDON_PATH + '/icon.png',
                   'fanart': ADDON_PATH + '/fanart.jpg'})
    xbmcplugin.addDirectoryItem(
        handle=HANDLE, url=build_url(action='list', page=1),
        listitem=browse, isFolder=True)

    xbmcplugin.endOfDirectory(HANDLE)


def list_all(page=1):
    """The full catalogue (sitemap union listing), paginated locally."""
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1

    try:
        films, pagination = collect_films(page)
    except Exception as exc:
        log('Catalogue fetch failed: %s' % exc, xbmc.LOGERROR)
        notify('Could not load the film catalogue.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    if not films:
        log('No films from any source', xbmc.LOGWARNING)
        notify('No films found. The RT Doc site appears to be down.', error=True)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    log('Showing %d films (page %d/%d, %d total)'
        % (len(films), pagination['current_page'], pagination['last_page'],
           pagination['total_entries']))

    for film in films:
        _add_film_item(film)

    current_page = pagination['current_page']
    last_page = pagination['last_page']

    if current_page < last_page:
        next_item = xbmcgui.ListItem(
            label='[COLOR yellow]Next Page (%d/%d) →[/COLOR]'
                  % (current_page + 1, last_page))
        xbmcplugin.addDirectoryItem(
            handle=HANDLE, url=build_url(action='list', page=current_page + 1),
            listitem=next_item, isFolder=True)

    if current_page > 1:
        prev_item = xbmcgui.ListItem(
            label='[COLOR yellow]← Previous Page (%d/%d)[/COLOR]'
                  % (current_page - 1, last_page))
        xbmcplugin.addDirectoryItem(
            handle=HANDLE, url=build_url(action='list', page=current_page - 1),
            listitem=prev_item, isFolder=True)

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
        log('Film page fetch failed', xbmc.LOGWARNING)
        return None

    for extractor in (_extract_m3u8_url, _extract_file_pattern,
                      _extract_url_pattern, _extract_source_tag,
                      _extract_mp4_url, _extract_from_iframe):
        stream_url = extractor(html)
        if stream_url:
            return stream_url

    log('No stream URL found in film page', xbmc.LOGWARNING)
    return None


def play_video(page_url):
    log('Playing film page: %s' % page_url)
    stream_url = get_stream_url(page_url)

    if not stream_url:
        notify('Could not resolve a stream for this film.', error=True)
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

    try:
        if action == 'play' and params.get('url'):
            play_video(params['url'])
        elif action == 'list':
            list_all(params.get('page', 1))
        else:
            list_latest()
    except Exception as exc:
        log('Unhandled error: %s' % exc, xbmc.LOGERROR)
        log(traceback.format_exc(), xbmc.LOGERROR)
        notify('RT Films error: %s' % exc, error=True)
        try:
            xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        except Exception:
            pass


if __name__ == '__main__':
    run()
