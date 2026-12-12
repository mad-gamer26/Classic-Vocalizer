"""The `voiced` builds Classic Vocalizer recompiles, and what differs between them.

Every generation ships the same Nuance "VE" engine behind the same platform interface;
only the addresses move. The interface tables are the ones VoiceServices passes to
ve_ttsInitialize in its VE_INSTALL struct (heap at +0x08, critical section at +0x10,
data stream at +0x18, data mapping at +0x1c), read from each daemon's own call site.

Each generation is pinned to the last build of its release, except iOS 7, which stays at
7.0. Tools/recompiler/retarget.py re-derives everything below when a build is replaced.
"""

# The broker object VoiceServices builds for the engine. Up to iOS 6 it ends with a pointer
# to an array of resource directories; iOS 7 keeps those directories inside the object.
BROKER_IOS4 = {'size': 0x1c, 'inline_paths': False}
BROKER_IOS7 = {'size': 0x34, 'inline_paths': True}

# The engine's pitch parameter (VE parameter 4). Up to iOS 6 it is 1..100 with 50 as the
# voice's own pitch; iOS 7 takes a percentage of it instead, 50..200. Measured with
# Samantha: iOS 6 gives 71 Hz at 1, 165 Hz at 50 and 267 Hz at 100; iOS 7 gives 90 Hz at
# 50, 181 Hz at 100 and 362 Hz at 200.
PITCH_OFFSET = {'min': 1, 'normal': 50, 'max': 100}
PITCH_PERCENT = {'min': 50, 'normal': 100, 'max': 200}

API_NAMES = ('Initialize', 'UnInitialize', 'Open', 'Close', 'SetOutDevice', 'SetParamList',
             'GetParamList', 'ProcessText2Speech', 'ResourceLoad', 'GetLanguageList',
             'GetVoiceList', 'Stop')

GENERATIONS = {
    # iPhone OS 3.1.3 (7E18). Stripped, like iOS 4, and the same ARMv7 Nuance SDK. The
    # addresses were carried over from 3.0 by Tools/recompiler/retarget.py: all twelve
    # entry points and all four tables are unique by content, the code shifted by a uniform
    # 0x85c and the data by 0x1020.
    'ios3': {
        'broker': BROKER_IOS4,
        'pitch': PITCH_OFFSET,
        'release': 'iPhone OS 3.1.3',
        'prefix': 'g3_',
        'sha1': '7b1a1e48173b947126ed9b69ba914de6b83de9eb',
        'api': {
            'Initialize': 0xc0510, 'UnInitialize': 0xc0334, 'Open': 0xbf914, 'Close': 0xbf700,
            'SetOutDevice': 0xbdbb0, 'SetParamList': 0xbece0, 'GetParamList': 0xbe58c,
            'ProcessText2Speech': 0xbf61c, 'ResourceLoad': 0xbe438, 'GetLanguageList': 0xbdcdc,
            'GetVoiceList': 0xbe05c, 'Stop': 0xbe35c,
        },
        'iface': {'heap': 0x190c54, 'crit': 0x190c44, 'stream': 0x190c28, 'map': 0x190bfc},
        'known_functions': 'Tools/recompiler/voiced_functions.txt',
    },
    # iOS 4.3.5 (8L1). Stripped. Carried over from 4.0 by retarget.py: the daemon around it
    # grew, but the engine moved as a block, every entry point by 0x10fc and every table by
    # 0x4c34. ProcessText2Speech was edited in this release and so has no matching prologue;
    # it was confirmed at the common shift instruction by instruction instead.
    'ios4': {
        'broker': BROKER_IOS4,
        'pitch': PITCH_OFFSET,
        'release': 'iOS 4.3.5',
        'prefix': 'g4_',
        'sha1': 'dc6dde22d1f84637a89bb185d8d2925092663f3f',
        'api': {
            'Initialize': 0xc9618, 'UnInitialize': 0xc8f20, 'Open': 0xc90f0, 'Close': 0xc87fc,
            'SetOutDevice': 0xc83b0, 'SetParamList': 0xca98c, 'GetParamList': 0xc9fa8,
            'ProcessText2Speech': 0xca738, 'ResourceLoad': 0xca85c, 'GetLanguageList': 0xc84dc,
            'GetVoiceList': 0xc9d0c, 'Stop': 0xc86f8,
        },
        'iface': {'heap': 0x1c4968, 'crit': 0x1c4958, 'stream': 0x1c493c, 'map': 0x1c4910},
        'known_functions': 'Tools/recompiler/voiced_functions.txt',
    },
    # iOS 5.1.1 (9B208). Unstripped: the engine keeps its own symbols, so only the tables
    # had to be matched, and in this release they did not move.
    'ios5': {
        'broker': BROKER_IOS4,
        'pitch': PITCH_OFFSET,
        'release': 'iOS 5.1.1',
        'prefix': 'g5_',
        'sha1': 'de281aa8dacc9c20566041d4aa31c209931ff0b2',
        'api_symbol': '_vauto_tts%s',
        'iface': {'heap': 0x204a34, 'crit': 0x204a44, 'stream': 0x204a60, 'map': 0x204a80},
    },
    # iOS 6.1.3 (10B329). Unstripped, and the tables did not move here either.
    'ios6': {
        'broker': BROKER_IOS4,
        'pitch': PITCH_OFFSET,
        'release': 'iOS 6.1.3',
        'prefix': 'g6_',
        'sha1': '318c69d07182c97c70f7a0567fc92fdc2f0fd494',
        'api_symbol': '_vauto_tts%s',
        'iface': {'heap': 0x208b08, 'crit': 0x208b18, 'stream': 0x208b28, 'map': 0x208b44},
    },
    # iOS 7.0 (11A465), which exports the VE API itself. The only .0 build still used: it is
    # the release whose pitch scale and broker layout the app's iOS 7 voices depend on.
    'ios7': {
        'broker': BROKER_IOS7,
        'pitch': PITCH_PERCENT,
        'release': 'iOS 7',
        'prefix': 'g7_',
        'sha1': '01133861b13f663b0640fa66ff2a26ef7c357b64',
        'api_symbol': '_ve_tts%s',
        'iface': {'heap': 0x25b008, 'crit': 0x25b018, 'stream': 0x25b028, 'map': 0x25b044},
    },
}


def api_addresses(gen, img):
    """VE entry points for a generation: fixed addresses (iOS 4) or the binary's own symbols."""
    cfg = GENERATIONS[gen]
    if 'api' in cfg:
        return dict(cfg['api'])
    out = {}
    for name in API_NAMES:
        sym = cfg['api_symbol'] % name
        addr = img.symbol(sym)
        if addr is None:
            raise SystemExit(f'{gen}: {sym} is not in {img.path}')
        out[name] = addr
    return out
