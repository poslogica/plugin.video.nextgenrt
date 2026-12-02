"""Minimal Kodi module stubs so the addons can be exercised outside Kodi.

This is a *test harness only* - it is not shipped in the addon zips.
Everything the addons touch (xbmc, xbmcgui, xbmcplugin, xbmcaddon) is
implemented just far enough to record what the addon tried to do.
"""

import os
import sys
import types

STATE = {
    'log': [],
    'items': [],
    'ended': None,
    'resolved': None,
    'notifications': [],
    'builtins': [],
}


def reset():
    STATE['log'] = []
    STATE['items'] = []
    STATE['ended'] = None
    STATE['resolved'] = None
    STATE['notifications'] = []
    STATE['builtins'] = []


class _InfoTag(object):
    def __init__(self, item):
        self._item = item

    def setTitle(self, v):
        self._item.info['title'] = v

    def setPlot(self, v):
        self._item.info['plot'] = v

    def setGenres(self, v):
        self._item.info['genre'] = v

    def setYear(self, v):
        self._item.info['year'] = v

    def setEpisode(self, v):
        self._item.info['episode'] = v

    def setSeason(self, v):
        self._item.info['season'] = v

    def setTvShowTitle(self, v):
        self._item.info['tvshowtitle'] = v


class ListItem(object):
    def __init__(self, label='', path=''):
        self.label = label
        self.path = path
        self.info = {}
        self.art = {}
        self.properties = {}
        self.mimetype = None
        self.content_lookup = True

    def setInfo(self, info_type, info):
        self.info.update(info)

    def setArt(self, art):
        self.art.update(art)

    def setProperty(self, key, value):
        self.properties[key] = value

    def getProperty(self, key):
        return self.properties.get(key)

    def setMimeType(self, mimetype):
        self.mimetype = mimetype

    def setContentLookup(self, value):
        self.content_lookup = value

    def getVideoInfoTag(self):
        return _InfoTag(self)

    def __repr__(self):
        return '<ListItem %r>' % self.label


class Dialog(object):
    def notification(self, heading, message, icon=None, time=5000):
        STATE['notifications'].append((heading, message))

    def ok(self, heading, message):
        STATE['notifications'].append((heading, message))
        return True


NOTIFICATION_INFO = 'info'
NOTIFICATION_WARNING = 'warning'
NOTIFICATION_ERROR = 'error'
LOGDEBUG, LOGINFO, LOGWARNING, LOGERROR = 0, 1, 2, 3


class Addon(object):
    def __init__(self, addon_id=None):
        # Addon('other.id') must resolve that add-on, not this one - the hub
        # relies on it to borrow each member's name and icon.
        self._id = addon_id if addon_id else STATE.get('addon_id', 'test.addon')
        self._path = STATE.get('addon_path', '/tmp/addon')
        self._strings = STATE.get('strings', {})

    def getAddonInfo(self, key):
        if key == 'path':
            return STATE.get('paths', {}).get(self._id, self._path)
        if key == 'id':
            return self._id
        if key == 'name':
            return STATE.get('names', {}).get(self._id, self._id)
        return ''

    def getLocalizedString(self, string_id):
        return self._strings.get(int(string_id), '')

    def getSetting(self, key):
        return STATE.get('settings', {}).get(key, '')

    def setSetting(self, key, value):
        STATE.setdefault('settings', {})[key] = value


def install(addon_path, addon_id='test.addon', strings=None):
    """Register stub modules in sys.modules and return STATE."""
    reset()
    STATE['addon_path'] = addon_path
    STATE['addon_id'] = addon_id
    STATE['strings'] = strings or {}
    STATE.setdefault('paths', {})
    STATE.setdefault('names', {})
    STATE.setdefault('settings', {})

    xbmc = types.ModuleType('xbmc')
    xbmc.LOGDEBUG = LOGDEBUG
    xbmc.LOGINFO = LOGINFO
    xbmc.LOGWARNING = LOGWARNING
    xbmc.LOGERROR = LOGERROR
    xbmc.log = lambda msg, level=LOGINFO: STATE['log'].append((level, msg))
    xbmc.executebuiltin = lambda cmd: STATE['builtins'].append(cmd)
    xbmc.getCondVisibility = lambda cond: STATE.get('has_adaptive', 1)

    xbmcgui = types.ModuleType('xbmcgui')
    xbmcgui.ListItem = ListItem
    xbmcgui.Dialog = Dialog
    xbmcgui.NOTIFICATION_INFO = NOTIFICATION_INFO
    xbmcgui.NOTIFICATION_WARNING = NOTIFICATION_WARNING
    xbmcgui.NOTIFICATION_ERROR = NOTIFICATION_ERROR

    xbmcplugin = types.ModuleType('xbmcplugin')
    xbmcplugin.addDirectoryItem = lambda handle, url, listitem, isFolder=False: STATE['items'].append(
        {'url': url, 'label': listitem.label, 'folder': isFolder,
         'playable': listitem.properties.get('IsPlayable'), 'item': listitem})
    xbmcplugin.endOfDirectory = lambda handle, succeeded=True, **kw: STATE.update(
        {'ended': succeeded})
    xbmcplugin.setResolvedUrl = lambda handle, succeeded, listitem: STATE.update(
        {'resolved': {'ok': succeeded, 'item': listitem}})
    xbmcplugin.setContent = lambda handle, content: STATE.update(
        {'content': content})

    xbmcaddon = types.ModuleType('xbmcaddon')
    xbmcaddon.Addon = Addon

    xbmcvfs = types.ModuleType('xbmcvfs')
    xbmcvfs.translatePath = lambda p: p.replace(
        'special://profile/', '/tmp/kodi-profile/').replace(
        'special://home/', '/tmp/kodi-home/')
    xbmcvfs.exists = lambda p: os.path.exists(p)
    xbmcvfs.mkdirs = lambda p: os.makedirs(p, exist_ok=True)

    class _File(object):
        def __init__(self, path, mode='r'):
            self._f = open(path, mode if 'b' in mode else mode + 'b')

        def write(self, data):
            if isinstance(data, str):
                data = data.encode('utf-8')
            self._f.write(data)

        def read(self):
            data = self._f.read()
            return data.decode('utf-8') if isinstance(data, bytes) else data

        def close(self):
            self._f.close()

    xbmcvfs.File = _File
    sys.modules['xbmcvfs'] = xbmcvfs

    sys.modules['xbmc'] = xbmc
    sys.modules['xbmcgui'] = xbmcgui
    sys.modules['xbmcplugin'] = xbmcplugin
    sys.modules['xbmcaddon'] = xbmcaddon
    return STATE


def run_addon(addon_root, argv_tail):
    """Import an addon's resources.lib.main and call run() with a fake argv."""
    sys.path.insert(0, addon_root)
    for name in list(sys.modules):
        if name == 'resources' or name.startswith('resources.'):
            del sys.modules[name]
    saved_argv = sys.argv
    sys.argv = ['plugin://test', '1'] + list(argv_tail)
    try:
        import importlib
        module = importlib.import_module('resources.lib.main')
        module.run()
    finally:
        sys.argv = saved_argv
        try:
            sys.path.remove(addon_root)
        except ValueError:
            pass
    return STATE


def summary(state):
    thumbs = [i['item'].art.get('thumb', '') for i in state['items']]
    return {
        'ended': state['ended'],
        'items': len(state['items']),
        'with_thumb': sum(1 for t in thumbs if t),
        'thumb_sample': [t.rsplit('/', 1)[-1][:52] for t in thumbs if t][:3],
        'first_labels': [i['label'] for i in state['items'][:8]],
        'resolved': (state['resolved'] or {}).get('ok'),
        'notifications': state['notifications'],
        'builtins': state['builtins'],
        'errors': [m for lvl, m in state['log'] if lvl >= LOGWARNING][:10],
    }
