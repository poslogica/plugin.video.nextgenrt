#!/usr/bin/env python3
"""Exercise the addons against the live upstream sites.

Usage: python3 .devtools/smoke_test.py presstv|rtnews|rtfilms|rttvseries|all
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import kodi_stub  # noqa: E402

ADDONS = {
    'presstv': 'plugin.video.nextgenpresstv',
    'rtnews': 'plugin.video.nextgenrt',
    'rtfilms': 'plugin.video.nextgenrtfilms',
    'rttvseries': 'plugin.video.nextgenrttvseries',
}

# Mirror the real strings.po ids so label lookups behave like Kodi.
STRINGS = {
    # RT news / presstv channel ids
    32010: 'Channel 32010', 32011: 'Channel 32011', 32012: 'Channel 32012',
    32013: 'Channel 32013', 32014: 'Channel 32014', 32015: 'Channel 32015',
    32016: 'Channel 32016', 32017: 'Channel 32017', 32018: 'Channel 32018',
}


def run(name, argv_tail):
    addon_dir = os.path.join(REPO, ADDONS[name])
    kodi_stub.install(addon_dir, ADDONS[name], STRINGS)
    state = kodi_stub.run_addon(addon_dir, argv_tail)
    return kodi_stub.summary(state), state


def show(title, name, argv_tail):
    print('=' * 78)
    print('%s   (%s %s)' % (title, name, ' '.join(argv_tail) or '<root>'))
    print('=' * 78)
    try:
        summary, state = run(name, argv_tail)
    except Exception as exc:
        import traceback
        print('CRASH: %s' % exc)
        traceback.print_exc()
        return None
    print(json.dumps(summary, indent=2, default=str)[:2500])
    return state


def main():
    which = sys.argv[1] if len(sys.argv) > 1 else 'all'

    if which in ('presstv', 'all'):
        show('PressTV root menu', 'presstv', [])
        show('PressTV category (Iran 601)', 'presstv',
             ['?action=browse&url=/doc/section/601'])
        show('PressTV latest', 'presstv', ['?action=browse&url=/doc'])
        show('PressTV live', 'presstv', ['?action=browse&url=/live'])

    if which in ('rtnews', 'all'):
        show('RT News root menu', 'rtnews', [])

    if which in ('rtfilms', 'all'):
        show('RT Films page 1', 'rtfilms', [])

    if which in ('rttvseries', 'all'):
        show('RT TV Series root', 'rttvseries', [])


if __name__ == '__main__':
    main()
