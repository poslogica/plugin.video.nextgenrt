# -*- coding: utf-8 -*-
"""NextGen - a single hub for the NextGen add-on pack.

Kodi has no API for an add-on to create a home-menu entry: the home menu is
rendered by the skin. What this add-on provides is the *target* such an entry
points at - one screen listing RT News, RT Films, RT TV Series and PressTV
Documentaries, each of which opens in place.

Typical home-menu shortcut (skin-specific):

    ActivateWindow(Videos,"plugin://plugin.video.nextgen/",return)

Each row's URL is the member add-on's own ``plugin://`` path with
``isFolder=True``, so Kodi lists that add-on directly - this hub never runs a
builtin and never changes the window itself.

Do NOT "launch" a member with ``xbmc.executebuiltin('ActivateWindow(...)')`` and
then call ``endOfDirectory()``: ``endOfDirectory`` tells Kodi the listing for the
row's URL is finished, which restores the window to that row, which runs this
plugin again, which calls ActivateWindow again - an endless loop. Point the row
at the target URL instead and let Kodi do the navigation.
"""

import sys

import xbmc
import xbmcgui
import xbmcplugin
import xbmcaddon

if sys.version_info.major >= 3:
    from urllib.parse import parse_qs, urlencode
else:  # pragma: no cover - Kodi 18 and older
    from urllib import urlencode
    from urlparse import parse_qs

PLUGIN_URL = sys.argv[0]
HANDLE = int(sys.argv[1])

ADDON = xbmcaddon.Addon()
ADDON_PATH = ADDON.getAddonInfo('path')

# (addon id, fallback label, one-line description)
MEMBERS = [
    ('plugin.video.nextgenrt', 'RT News',
     'Live RT News channels'),
    ('plugin.video.nextgenrtfilms', 'RT Films',
     'RT Doc documentary films'),
    ('plugin.video.nextgenrttvseries', 'RT TV Series',
     'RT Doc documentary series'),
    ('plugin.video.nextgenpresstv', 'PressTV Documentaries',
     'PressTV documentaries and live'),
    ('plugin.video.turkish123', 'Turkish123',
     'Turkish TV series with English subtitles'),
]


def log(message, level=xbmc.LOGINFO):
    xbmc.log('NextGen - %s' % message, level)


def notify(message, error=False):
    try:
        xbmcgui.Dialog().notification(
            'NextGen', message,
            xbmcgui.NOTIFICATION_ERROR if error else xbmcgui.NOTIFICATION_INFO,
            5000)
    except Exception:
        pass


def build_url(**params):
    return '%s?%s' % (PLUGIN_URL, urlencode(params))


def apply_info(list_item, title=None, plot=None, genres=None):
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


def _member_art(addon_id):
    """Borrow the target add-on's own icon/fanart, when it is installed."""
    try:
        other = xbmcaddon.Addon(addon_id)
        path = other.getAddonInfo('path')
        return path + '/icon.png', path + '/fanart.jpg'
    except Exception:
        return ADDON_PATH + '/icon.png', ADDON_PATH + '/fanart.jpg'


def is_installed(addon_id):
    try:
        return xbmc.getCondVisibility('System.HasAddon(%s)' % addon_id) == 1
    except Exception:
        return True


def list_members():
    """One row per NextGen add-on."""
    installed = 0

    for addon_id, fallback_label, description in MEMBERS:
        available = is_installed(addon_id)

        label = fallback_label
        try:
            label = xbmcaddon.Addon(addon_id).getAddonInfo('name') or fallback_label
        except Exception:
            pass

        icon, fanart = _member_art(addon_id)
        list_item = xbmcgui.ListItem(label=label)
        list_item.setArt({'thumb': icon, 'poster': icon,
                          'icon': icon, 'fanart': fanart})
        apply_info(list_item, title=label,
                   plot=description if available
                   else description + '\n\n(This add-on is not installed.)',
                   genres=['Video'])

        if available:
            installed += 1
            # Hand Kodi the member's own plugin path. It lists that add-on
            # directly, so there is no window-changing builtin here at all.
            xbmcplugin.addDirectoryItem(
                handle=HANDLE, url='plugin://%s/' % addon_id,
                listitem=list_item, isFolder=True)
        else:
            # Make the gap visible rather than silently missing.
            list_item.setLabel('%s  [COLOR grey](not installed)[/COLOR]' % label)
            xbmcplugin.addDirectoryItem(
                handle=HANDLE, url='', listitem=list_item, isFolder=False)

    log('Listed %d of %d add-ons' % (installed, len(MEMBERS)))
    xbmcplugin.setContent(HANDLE, 'files')
    xbmcplugin.endOfDirectory(HANDLE, succeeded=installed > 0)


def run():
    params = {}
    if len(sys.argv) > 2 and sys.argv[2]:
        params_str = sys.argv[2]
        if params_str.startswith('?'):
            params_str = params_str[1:]
        params = {k: v[0] for k, v in parse_qs(params_str).items() if v}

    log('Params: %s' % params)

    # Only one screen: the member rows carry their own plugin:// URLs, so there
    # is nothing to dispatch. Any legacy ?action=open row just lists the hub.
    list_members()


if __name__ == '__main__':
    run()
