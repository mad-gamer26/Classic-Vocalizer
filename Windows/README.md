# Classic Vocalizer on Windows

A 64-bit add-on for NVDA 2026.1 or later carrying the same voices as the iOS and macOS app: iPhone OS 3, iOS 4, iOS 5,
iOS 6 and iOS 7, 174 in all, spoken by those releases' own engines.

Nothing in the Apple project changes to build this. The engine sources are shared and compile
unaltered; everything Windows needs lives in `Engine/win32` and in this folder.

## What it is

* `addon/synthDrivers/classicVocalizer/` — the driver. `__init__.py` is the `SynthDriver`,
  `library.py` the ctypes binding, `voices.py` what voices exist and which data each utterance
  should use, `catalog.py` Apple's catalogue of enhanced voices and installing one.
* `addon/globalPlugins/classicVocalizer/` — the **Classic Vocalizer** page in NVDA's Settings,
  which lists installed enhanced voices. Add opens the catalogue of voices available to download.
* `build_dll.sh` — builds the recompiled engines into `classicVocalizer.dll`.
* `make_addon.sh` — packages the driver, the DLL, the pronunciation rules and the voices into a
  `.nvda-addon`.

## Building

Run [firmware setup](../README.md#building) on a Mac first. The Windows build uses the
generated C in `Engine/generated/`, plus the compact voice assets from `Vendor/`. Keep
both sets of files local to your build environment.

From the repository root in Git Bash on Windows, with an x86-64 MinGW-w64 toolchain
including Winpthreads, Python 3 or `zip`, and the generated files available:

```sh
mkdir -p engine-data/ios4
cp Vendor/voiced.bin engine-data/ios4/
cp -R Vendor/TTSResources engine-data/ios4/
for release in ios3 ios5 ios6 ios7; do
    mkdir -p "engine-data/$release"
    cp "Vendor/$release/voiced.bin" "engine-data/$release/"
    cp -R "Vendor/$release/TTSResources" "engine-data/$release/"
done

bash Windows/build_dll.sh Engine out ios3 ios4 ios5 ios6 ios7
bash Windows/make_addon.sh Windows/addon out/classicVocalizer.dll engine-data out/Classic-Vocalizer.nvda-addon
```

For cross-compilation from Linux, set `CC=x86_64-w64-mingw32-gcc` for the DLL command.
Install your local build in NVDA, restart NVDA, and choose **Classic Vocalizer** in
**Speech** settings. The **Classic Vocalizer** category lists installed enhanced voices.
**Add** opens the download picker.

## The Windows shims

Five things the engine expects from a Unix host are not there, and all five are supplied without
touching shared code — `Engine/win32` is on the include path and `cv_win32.h` is force-included:

* **`sys/mman.h`.** Reserving the guest arena becomes `VirtualAlloc`; clearing part of it becomes
  a `memset`, because the memory is already committed. Mapping a voice's data file over a chosen
  address inside the arena is not something Windows can do, so that is reported as unavailable
  and the runtime takes the path it already has for hosts whose pages are too large: anonymous
  pages plus a read.
* **`_setjmp` and `_longjmp`.** The recompiled code uses Darwin's one-argument spellings; Windows
  x64 also wants a frame address, and mingw's own `setjmp` macro supplies one. Both spellings
  arrive at the same macro, so it dispatches on how many arguments it was given.
* **Binary files.** Windows opens files in text mode by default, which turns CR LF into LF and
  makes voice data read short. `cv_win32_init.c` sets the module's default to binary once.
* **`pread`, `getpagesize`, `strlcpy`, `strlcat`.** Small enough to write out.

## Correctness

The point of the project is that the engines produce exactly what the originals did, and that
holds on Windows too. Synthesising "Hello! My name is Samantha." through iOS 4's Samantha gives
36,288 frames at 16 kHz whose PCM is **byte-identical** to the macOS build's — same SHA-1.

## Enhanced voices

The Classic Vocalizer page in NVDA's Settings lists everything Apple published for iOS 5, 6 and
7 — 108 voices — and downloads them from Apple's own servers, checking each against the SHA-1 the
catalogue publishes. Downloads go to `%APPDATA%\nvda\classicVocalizer\voices\`, which is
NVDA's own folder rather than the add-on's, so reinstalling or updating the add-on never throws
away gigabytes of voices.

Each download adds a separate **Enhanced** choice in NVDA's Speech settings. The compact
voice keeps its original identifier, and deleting a download removes the Enhanced choice.
If it was selected, NVDA returns to the compact voice from that release.

* **Pitch.** iOS 5's and iOS 6's enhanced voices cannot be pitched — their engines answer a pitch
  change with "not supported" and carry on at the voice's own pitch — so anything but the natural
  pitch is spoken from the compact data. Measured: the raised-pitch output of a downloaded
  iOS 5 voice is byte-identical to the compact voice's. iOS 7's enhanced voices shift pitch
  themselves and keep it.
* **Pronunciations.** Apple's packs carry the voice alone; the user dictionary and the rewrite
  rules ship only with the compact voices, so each pack is given a copy of its release's. A
  language whose compact voice has no rewrite rules gets the dictionary alone.
* **A pack that will not load never silences a voice.** If the enhanced data is damaged or
  half-written, the compact data inside the add-on is used instead — verified byte-identical to
  the compact voice, with the reason in NVDA's log.

## Threads, and why

The engine is a recompiled virtual machine with one set of registers, so only one thread may be
inside it. Everything that reaches it — loading a voice, setting prosody, synthesising,
destroying it — happens on the driver's own worker thread; NVDA's calls only record what is
wanted and wake the worker.

Two bugs came of getting this wrong, and both are worth remembering.

The first was a crash, fixed in 1.1. NVDA speaks a preview as you arrow through
the voice list, so `_set_voice` arrives on the main thread while the worker is mid-synthesis. The
first version destroyed the engine there and then, which freed the virtual machine under the
thread running it: a use-after-free, and a minidump. Cancelling now sets a flag that the audio
callback reports back to the engine, so synthesis unwinds by itself and nothing is ever freed
beneath it. 400 interleaved voice changes and utterances in under a second leave it unmoved.

The second was a freeze, fixed in 1.2, and it was caused by the fix for the first. Guarding the
player with a lock was right; holding that lock across a call into the player was not.
`WavePlayer.feed` blocks while the audio device is full and returns when it drains **or when
`stop` is called from another thread** — so with the lock held across `feed`, the thread that
wanted to stop waited on the thread that was feeding, and the only call that could have freed it
could never run. NVDA's watchdog reported the core unresponsive with its main thread sitting in
`cancel` and the worker inside `feed`. The lock now guards nothing but reading and writing the
player reference; every call into the player happens outside it, which is how NVDA's own espeak
and oneCore drivers do it. The regression test uses a player whose `feed` blocks until `stop`
arrives, and it reproduces the freeze against the old code.

Audio is handed over in 40 ms pieces as the engine produces it rather than a sentence at a time,
so speech starts promptly: 12-14 ms from a warm engine, and 26 ms for a sentence that takes 24
seconds to say.
