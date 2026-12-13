# Classic Vocalizer

The text-to-speech voices from **iPhone OS 3, iOS 4, iOS 5, iOS 6 and iOS 7** — 174 voices in all, including Samantha, Serena, Daniel, Karen, Kyoko, Ting-Ting and Yannick — running natively on current iOS and macOS as **system voices**. They're available to VoiceOver, Spoken Content, and any app that uses `AVSpeechSynthesizer`. On Windows, they are available through the [NVDA add-on](Windows/README.md).

Each of those releases shipped Nuance's *Vocalizer* engine as 32-bit ARM code inside `VoiceServices.framework/Support/voiced`, in a voice-data format only that release's engine reads. Modern Apple hardware can't run that code, and iOS doesn't allow the just-in-time compilation an emulator would need. This project **statically recompiles all five engines from ARMv7/Thumb-2 machine code to C**, compiles that C for arm64 (and x86_64), and exposes them through one Speech Synthesis Provider Audio Unit extension.

This is a source distribution under the [MIT license](LICENSE). Building the full app or add-on requires locally supplied firmware and voice resources. See [Building](#building) for the required versions.

## Install with AltStore Classic

On your iPhone, open **Sources** in AltStore Classic and add [MG Apps](https://apps.mad-gamer.com/). Then find **Classic Vocalizer** in that source and tap **Install**.

## Voices

**iPhone OS 3.1.3** (33 voices, 16 kHz), appearing as "*Name* (iPhone OS 3)". The same
languages as iOS 4, and 28 of the 33 recordings are byte-identical to iOS 4's. What differs
is the text front end: every broker header, 34 grapheme-to-phoneme files, 26 user
dictionaries, 18 system dictionaries, 18 tokenisers and 17 rule files, so most of these
voices are the same recordings reading differently. Four were re-recorded — Paulina (es-MX),
Mikko (fi-FI), Kyoko (ja-JP) and Sin-Ji (zh-HK) — and Russian is a different voice
altogether: Katerina here, Milena from iOS 4 on.

**iOS 4.3.5** (33 voices, 16 kHz). They appear as "*Name* (iOS 4)".

| Locale | Voice | Locale | Voice | Locale | Voice |
|---|---|---|---|---|---|
| cs-CZ | Zuzana | fi-FI | Mikko | pl-PL | Agata |
| da-DK | Ida | fr-CA | Julie | pt-BR | Raquel |
| de-DE | Yannick | fr-FR | Virginie | pt-PT | Joana |
| el-GR | Alexandros | hi-IN | Lekha | ro-RO | Simona |
| en-AU | Karen | hu-HU | Eszter | ru-RU | Milena |
| en-GB | Serena | id-ID | Damayanti | sk-SK | Laura |
| en-US | Samantha | it-IT | Silvia | sv-SE | Oskar |
| es-ES | Diego | ja-JP | Kyoko | th-TH | Narisa |
| es-MX | Paulina | ko-KR | Narae | tr-TR | Aylin |
| nl-BE | Ellen | nb-NO | Stine | zh-CN | Ting-Ting |
| nl-NL | Claire | zh-HK | Sin-Ji | zh-TW | Ya-Ling |

**iOS 5 and iOS 6** (36 voices each, 22.05 kHz), appearing as "*Name* (iOS 5)" and "(iOS 6)". They add Arabic, Irish and South African English, and replace many of the 2010 voices: Anna (de-DE), Daniel (en-GB), Moira (en-IE), Tessa (en-ZA), Monica (es-ES), Thomas (fr-FR), Yuna (ko-KR), Xander (nl-NL), Alva (sv-SE), Maged (ar-SA).

**iOS 7** (36 voices, 22.05 kHz), appearing as "(iOS 7)", with another round of new voices: Tarik (ar-SA), Sara (da-DK), Melina (el-GR), Satu (fi-FI), Amelie (fr-CA), Mariska (hu-HU), Alice (it-IT), Nora (nb-NO), Zosia (pl-PL), Luciana (pt-BR), Ioana (ro-RO), Kanya (th-TH), Yelda (tr-TR), Mei-Jia (zh-TW).

## Enhanced voices

Apple published a second, much larger version of each voice — the "enhanced" ones VoiceOver
downloaded on demand — and still serves them. The app's **Enhanced Voices** screen lists all
108 of them (36 per release), downloads any you pick, and hands them to the same engines.

A download adds a separate voice, such as **Samantha Enhanced (iOS 5)**. The compact
**Samantha (iOS 5)** keeps its identifier and remains available. After installing or
deleting a pack, the app asks the system to refresh the provider's voice list. The app listens for the system's voice-list change notification.

- The catalog comes from `https://mesu.apple.com/assets/com_apple_MobileAsset_VoiceServicesVocalizerVoice/…xml`,
  the asset type `vsassetd` used on the device. Each release picks its own voices by format
  version (3 for iOS 5, 4 for iOS 6, 5 for iOS 7), exactly as the device did.
- Each download is checked against the SHA-1 the catalog publishes, unpacked with a small zip
  reader (neither platform has one — `Classic Vocalizer/ZipReader.swift`), and installed into an
  App Group container the app writes and the extension reads.
- `cv_engine_create_dirs` loads them from the container against their release's bundled
  `common` folder. Which data a voice speaks from is decided per request, so a pack that
  arrives or is deleted while the extension is running is picked up immediately.
- Sizes are substantial: 29–219 MB each, about 3.5 GB per release, 10.7 GB for all three.
- **An unavailable pack never silences a voice.** The packs live in the shared container, which
  is not always readable: iOS protects its files until the device has been unlocked once after a
  restart, and a pack can also be half-written or damaged. If the enhanced data will not load
  for any reason, the voice speaks from the compact data inside the extension, which always
  loads. `-selftest-enhanced` checks this by making a pack's `broker.hdr` unreadable and
  confirming the voice still speaks, and that what comes out is exactly the compact rendering.
- **Pronunciations.** Apple's packs carry the voice alone. The front-end files that hold its
  pronunciations — the user dictionary (`userdct_*.dat`, where "Wi-Fi" and "Mac OS X" live) and
  the rewrite rules (`user_rules.txt`) — ship only with the compact voices, although the
  enhanced `broker.hdr` asks for the dictionary by the same broker string the compact one does.
  Without them an enhanced voice falls back to letter-to-sound: iOS 5 Samantha reads "Wi-Fi" in
  0.93s rather than the 1.15s of the dictionary's *why-fye*. So every pack is given a copy of
  its release's compact files, on download and again at every launch for packs installed
  earlier — the app does this, because on iOS the extension has the container read-only. A
  language whose compact voice has no rewrite rules, such as Danish or Slovak, gets the
  dictionary alone; what a pack owes is measured against its own release, not a fixed list.
- Removing a language pack deletes the enhanced data for every voice in it, and those voices
  go back to their compact data at once.
- **Pitch**, which each release handled differently, and this follows them:
  - **iOS 5 and iOS 6 enhanced voices cannot be pitched at all.** The engine answers a pitch
    change with `NUAN_E_NOTSUPPORTED` (0x80000001) and goes on speaking at the voice's own
    pitch — measured, the F0 stays at 182 Hz whether 0.7×, 1.0× or 1.4× is asked for. The
    daemon checks for exactly that value, logs "You can't set the rate/pitch on this footprint"
    and carries on; rate and volume still apply. It was **VoiceOver** that made up for this: at
    `vot+0x16a08` (iOS 6) and `vot+0x13af6` (iOS 5) it calls `setFootprint:1` — compact, per the
    `setUseCompactVoice:` mapping of true → 1, false → 4 — for any utterance carrying a pitch,
    and leaves the footprint alone when speaking at the normal pitch of 0.5. So a pitch change
    here is spoken from the compact data.
  - **iOS 7's enhanced voices shift pitch themselves.** The engine accepts the parameter and
    the F0 tracks the request: 152, 214 and 288 Hz for 0.7×, 1.0× and 1.4×. Its VoiceOver drops
    the substitution — `setFootprint:` survives only in the preference mapping — so nothing
    falls back and the enhanced voice is heard at the asked-for pitch.

### Keeping a copy

The catalog is a dependency nobody controls. It has sat untouched on Apple's servers since 2016
— the XML was last modified in June of that year, the assets in January — and nothing else
distributes these files, so if it is ever migrated or retired the voices are simply gone.
`Tools/mirror_enhanced.py` takes a local copy of all 108:

```sh
build/venv/bin/python Tools/mirror_enhanced.py        # into Vendor/enhanced, 10.65 GB
```

It saves each asset exactly as served, verifies it against the SHA-1 the catalog publishes,
and skips anything already present and correct, so an interrupted run resumes. Beside the
assets it writes the catalog itself and a `manifest.json` giving each one's language, release,
format version, sizes, digest and original URL, so the set still describes itself once the
catalog is gone. Everything lands under `Vendor/`, which is git-ignored — this is Apple's and
Nuance's material and stays on your own disk.

`-selftest-enhanced` runs the whole path — catalog, download, checksum, install, dictionaries,
speech — checks that the system lists both qualities, renders the same line with each,
and checks whether pitch changes fall back to the compact data. It also measures request-to-first-audio latency
for a short and a longer utterance through both voices. Use the project's default C optimization
settings for this comparison because unoptimized generated engine code takes substantially
longer to prepare speech. `-enhanced-voice ios6/pt-BR` aims it at one voice and `-enhanced-remove`
takes that one away again.

## The app

One window, or one screen on iPhone: a box to type in, a rate slider, and a list of the
installed voices grouped by release, each row the voice's name with its language beneath.
Tapping a voice speaks the text, or, if the box is empty, introduces itself in its own
language — "Hei! Jeg heter Nora.", "こんにちは！私の名前はKyokoです。" The engines transliterate a
Latin name inside another script rather than spelling it out, so the names are used as the
voices' own broker headers give them. The toolbar opens the Enhanced Voices screen, and the
voice list updates automatically after downloads and removals.

The Enhanced Voices screen reads the same way, since each release has exactly one voice per
language: the voice's name, with its language and size beneath it.

Every row of the Enhanced Voices screen is a single control to VoiceOver, labelled with what
activating it will do — "Download Daniel, British English, 111 MB", "Stop downloading Daniel,
British English, 42 percent of 111 MB", "Remove Daniel, British English, 124 MB" — and the
button drawn inside the row is hidden from accessibility so it cannot be reached on its own.
Removing one asks for confirmation first, and "Delete all voices" in the header removes every
download at once, naming the count and size before it does.

## Building

On a Mac, use Xcode 26 or later and Python 3.9 or later. Supply mounted root filesystems you
have permission to use for the five builds below. The Apple app and the complete Windows
add-on use assets from all five releases.

| Release | Build |
|---|---|
| iPhone OS 3.1.3 | 7E18 |
| iOS 4.3.5 | 8L1 |
| iOS 5.1.1 | 9B208 |
| iOS 6.1.3 | 10B329 |
| iOS 7.0 | 11A465 |

```sh
Tools/setup.sh ~/ios3 ~/ios4 ~/ios5 ~/ios6 ~/ios7
```

This does four things:

1. Copies each `voiced` and `TTSResources` into `Vendor/` (iOS 4 at the top, the others in `Vendor/ios3`, `ios5`, `ios6`, `ios7`).
2. Checks that every `voiced` is the expected build, by comparing its sha1 with the one pinned in `Tools/recompiler/generations.py`.
3. Runs the recompiler once per engine, writing about 5M lines of C into `Engine/generated/<generation>/` in a couple of minutes.
4. Builds the command-line test tools into `build/engine-host/`.

If you use the optional `Tools/ios_rootfs.py` helper to prepare a root filesystem, install
`pycryptodome` in its Python environment. The setup script expects filesystems that are already
mounted.

Open `Classic Vocalizer.xcodeproj`, choose the same signing team for the app and Voices
extension, and run the **Classic Vocalizer** scheme on a Mac or iPhone. If your team needs
unique bundle identifiers, change both targets' identifiers together. On iOS, provision the
same App Group for the app and extension so they can share downloaded voices. On macOS, the
App Group prefix comes from the selected signing team.

See the [Windows build instructions](Windows/README.md) for packaging the NVDA add-on with
the files generated by setup.

### Turning the voices on

- **iPhone:** go to Settings › Accessibility › VoiceOver › Speech › Voice (or Spoken Content › Voices), pick the language, then pick a voice marked *(iPhone OS 3)* or *(iOS 4)* through *(iOS 7)*.
- **Mac:** go to System Settings › Accessibility › Spoken Content › System Voice › Manage Voices, or VoiceOver Utility › Speech.

The app lists every registered Classic voice and plays a sample in each language.

## How it works

```
voiced (ARMv7 Mach-O; one per release)
  │  Tools/recompiler/discover.py   recursive-descent disassembly (capstone): 4.5k–6.8k functions,
  │                                 TBB/TBH, computed-jump and branch-table switches, PIC function
  │                                 pointers, vtables, and the gaps between symbols
  │  Tools/recompiler/translate.py  one C function per guest function; registers + flags in C locals
  ▼
Engine/generated/<gen>/*.c          553k–826k guest instructions per engine → portable C
Engine/runtime/
  vm.c        256 MB private guest address space, buddy heap, mmap of voice files,
              indirect-call dispatch, setjmp/longjmp mapped onto host frames, fault containment
  hle.c       the ~90 libc/CoreFoundation imports the engine uses (stdio, strings, printf with
              guest varargs, qsort with guest comparators, ctype tables, …)
  vocalizer.c drives the Vocalizer "VE" API exactly as VoiceServices' VSVocalizer.c did,
              for whichever engine a voice belongs to (Tools/recompiler/generations.py)
Engine/include/ClassicVocalizer.h   small C API: create engine, set prosody, speak (PCM + markers)
  ▼
Voices Extension/                   AVSpeechSynthesisProviderAudioUnit (com.apple.AudioUnit):
                                    voice catalog, SSML → text + prosody, streaming render,
                                    word/sentence markers for highlighting
```

Some notable details:

- **Entry points.** iOS 4's `voiced` is stripped, so they were identified from VoiceServices' own call sites: `ve_ttsInitialize` at `0xc851c`, `ve_ttsProcessText2Speech` at `0xc963c`, and so on. The iOS 5, 6 and 7 binaries kept their symbol tables, so theirs are read from the binary (`Tools/recompiler/generations.py`).
- **What changed between releases.** The voice-data format (2 through 5), the sample rate (16 kHz, then 22.05 kHz), the pitch scale (1–100 around 50 up to iOS 6; a 50–200 percentage of the voice's own pitch in iOS 7), the C library the engine leans on (fortified string and printf functions, attribute-based mutexes, CoreFoundation strings), and, in iOS 7, the layout of the broker object VoiceServices passes in. The platform interfaces (heap, critical section, data stream, data mapping) are the same in all four. `cv_engine_set_prosody_scaled` takes rate and pitch as multipliers and maps them to whichever scale an engine uses.
- **Calls and returns.** Guest calls are native C calls, and returns are checked. A callee "returns" by publishing its PC, and the caller verifies it, so a mistranslation fails loudly instead of silently corrupting audio.
- **Unsupported instructions.** The five that the translator can't handle are data bytes misread as code; nothing executes them. If one ever ran, it would stop the engine with an error rather than misbehave.
- **Performance.** Synthesis runs about 70–100× faster than realtime. Each voice uses about 4 MB of memory, because voice data is memory-mapped.

## Verification

Every recompiled engine produces **byte-identical** PCM to its original ARM code running under the Unicorn CPU emulator (`Tools/reference/vemu.py`). That holds for all 174 voices and a set of stress texts: numbers, dates, currency, URLs, CJK, Thai, and long paragraphs.

```sh
build/venv/bin/python Tools/reference/difftest.py                 # iOS 4: 47/47 byte-identical
CV_GEN=ios3 build/venv/bin/python Tools/reference/difftest.py     # iPhone OS 3: 47/47
CV_GEN=ios7 build/venv/bin/python Tools/reference/difftest.py     # iOS 7: 50/50
build/engine-host/cvtest Vendor/voiced.bin Vendor/TTSResources en-US   # stop / reuse / determinism
CVSAY_GEN=ios7 build/engine-host/cvsay Vendor/ios7/voiced.bin Vendor/ios7/TTSResources it-IT "Ciao" out.wav
```

When an engine misbehaves, both sides can be traced: build with `-DCV_TRACE` (add `-DCV_TRACE_BLOCKS` for basic blocks) and run the emulator with `CV_TRACE=<file>`; the first divergence in the two traces is the mistranslated instruction.

To check the system integration end to end, launch the app with `-selftest`. It synthesizes every voice through `AVSpeechSynthesizer` and reports on each one, then measures latency and rate and saves a rendering for comparison:

```sh
open -n --stdout /dev/stdout -a "Classic Vocalizer.app" --args -selftest
```

The audio the system receives is sample-identical to the engine's output, apart from about 30 ms of leading silence that the system trims. Warm latency is under 10 ms.

## Releasing a new iOS build

The [MG Apps feed](https://apps.mad-gamer.com/) is maintained separately from GitHub Releases. Publishing an IPA does not update the feed.

1. Publish the GitHub release and upload the final iOS IPA.
2. Update Classic Vocalizer’s entry in `/var/www/apps/index.json` on the source server. Set `downloadURL` to the published IPA asset’s direct download URL, `size` to its exact size in bytes, and `date` to the release’s publication timestamp in ISO 8601 format. Read `version`, `buildVersion`, and `minOSVersion` from `CFBundleShortVersionString`, `CFBundleVersion`, and `MinimumOSVersion` in the final IPA’s app `Info.plist`. If the app’s bundle identifier or permissions changed, update `bundleIdentifier` and `appPermissions` as well.
3. Fetch the live feed and confirm that the version, build, file size, and download URL match the published asset. Refresh MG Apps in AltStore Classic and confirm the new build appears and installs.

## Known limitations

- **Emoji and other characters outside the Basic Multilingual Plane** make the 2010 engine reject the entire utterance. They're replaced with spaces before synthesis.
- **The iOS Simulator can't register third-party voices.** Its voice-database service can't write its store, so this affects every speech provider extension there. Use a real device. The engine itself runs and passes its tests in the Simulator (`xcrun simctl spawn … cvtest`).
- **Unsandboxed command-line tools** that use `AVSpeechSynthesizer` get Apple voices in place of third-party ones. Test through the app, as `-selftest` does.
- **Renaming a voice needs a new identifier.** macOS and iOS remember a voice's displayed name by its identifier and never rename an existing one, so the identifiers carry a scheme version (`…voice.v2.ios4.en-US.Samantha`) that changes when the names do. Anyone who had one of these voices selected has to pick it again afterwards.
- **The system refreshes the provider list asynchronously.** The app requests a refresh
  after installing or removing a voice pack. The speech provider registers under
  `com.apple.AudioUnit` with component type `ausp` and reads the current App Group catalog
  when the system asks. Live additions and removals were verified on macOS and iOS 27.3.
- **Each engine is specific to one build.** The addresses in `Tools/recompiler/generations.py` match the `voiced` binaries from iPhone OS 3.1.3 (7E18), iOS 4.3.5 (8L1), iOS 5.1.1 (9B208), iOS 6.1.3 (10B329) and iOS 7.0 (11A465); `Tools/setup.sh` checks each one's sha1 against that table. When a build is swapped for another, `Tools/recompiler/retarget.py` re-derives the twelve entry points and the four interface tables from the one already pinned, by matching code and the targets of each table, and prints the replacement block.
- **iPhone OS 3 is an older Mach-O.** Its imports go through `__symbol_stub4` — twelve bytes of
  ARM code per import, called straight from Thumb with `blx` — rather than the `__symbolstub1`
  indirection of iOS 4 and later, so `Tools/recompiler/image.py` handles both strides and the
  reference emulator rewrites each stub as a direct jump to its thunk. The binary also carries
  93 unnamed local relocations in `__nl_symbol_ptr`; binding those as imports overwrites data
  with stub addresses, which is why both the recompiler and the emulator skip bindings with no
  symbol name. Its engine additionally imports `__maskrune` and `___stdoutp`, which iOS 4's
  does not.
- **One output rate.** The audio unit renders at 22.05 kHz, the rate of the iOS 5 and later voices; the 16 kHz voices from 2010 are resampled up to it (`Voices Extension/Resampler.swift`).

## License and third-party material

The original source and documentation in this repository are available under the
[MIT license](LICENSE). The Vocalizer engine and voice resources belong to their respective
rights holders. The MIT license covers the original code in this repository.

`Vendor/`, `Engine/generated/`, firmware images, downloaded voice packs, and built installers
are excluded from the source distribution. The generated C is translated from the firmware
engine, and the installers built with those assets contain third-party material. Use and
redistribute that material only where you have the necessary rights.
