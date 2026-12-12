# Classic Vocalizer for NVDA.
#
# The voices from iPhone OS 3, iOS 4, iOS 5, iOS 6 and iOS 7, spoken by the engines those
# releases shipped: Nuance's Vocalizer, recompiled from 32-bit ARM to C and built as a DLL. On
# the same text its output is byte-identical to the original ARM code's.
#
# The engine is a recompiled virtual machine with one set of registers, so it must be touched by
# one thread only. Everything that reaches it — loading a voice, setting prosody, synthesising,
# destroying it — happens on this driver's own worker thread; NVDA's calls only record what is
# wanted and wake the worker. Nothing cancels by freeing an engine out from under a synthesis.

import ctypes
import os
import queue
import threading
from collections import OrderedDict

import nvwave
import synthDriverHandler
from logHandler import log
from speech.commands import (
    BreakCommand,
    IndexCommand,
    PitchCommand,
    RateCommand,
    VolumeCommand,
)
from synthDriverHandler import SynthDriver, VoiceInfo, synthDoneSpeaking, synthIndexReached

from . import library, voices

#: Audio is handed to NVDA in pieces this big, so speech starts before a long sentence has
#: finished synthesising. 40 ms is short enough to be imperceptible and long enough to be cheap.
CHUNK_MS = 40

#: How many engines stay loaded. One voice at each quality, plus room to flip between voices in
#: the settings list without rebuilding.
ENGINE_CACHE = 4


class SynthDriver(synthDriverHandler.SynthDriver):
    name = "classicVocalizer"
    description = "Classic Vocalizer"

    supportedSettings = (
        SynthDriver.VoiceSetting(),
        SynthDriver.RateSetting(),
        SynthDriver.PitchSetting(),
        SynthDriver.VolumeSetting(),
    )
    supportedCommands = {IndexCommand, BreakCommand, PitchCommand, RateCommand, VolumeCommand}
    supportedNotifications = {synthIndexReached, synthDoneSpeaking}

    @classmethod
    def check(cls):
        return library.available() and bool(voices.discover())

    def __init__(self):
        super().__init__()
        self._lib = library.load()
        self._voices = voices.discover()
        if not self._voices:
            raise RuntimeError("no Classic Vocalizer voices are installed")
        voices.addMissingDictionaries()

        self._wanted = next((i for i in self._voices if i.endswith("/en-US")),
                            next(iter(self._voices)))
        self._rate, self._pitch, self._volume = 50, 50, 100

        self._engines = []            # [(key, pointer)], least recently used first
        self._loaded = None           # (key, pointer, voice, enhanced) in use
        self._player = None
        self._playerLock = threading.Lock()
        self._pending = bytearray()
        self._speechGeneration = 0
        self._activeGeneration = 0
        self._audio = library.CVAudioCallback(self._onAudio)
        self._noMarkers = library.CVMarkerCallback(0)
        self._queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="ClassicVocalizer", daemon=True)
        self._thread.start()

    def terminate(self):
        self.cancel()
        self._queue.put(None)
        self._thread.join(timeout=10)
        self._swapPlayer(None)

    # ------------------------------------------------------------------ voices

    def _getAvailableVoices(self):
        entries = OrderedDict()
        downloaded = set(voices.installed())
        compactVoices = sorted(
            self._voices.values(),
            key=lambda voice: voices.voiceSortKey(voice.release, voice.locale, voice.name),
        )
        for compact in compactVoices:
            entries[compact.id] = VoiceInfo(compact.id, compact.displayName, compact.language)
            if (compact.release, compact.locale) in downloaded:
                enhanced = voices.Voice(compact.release, compact.locale, compact.name, enhanced=True)
                entries[enhanced.id] = VoiceInfo(enhanced.id, enhanced.displayName, enhanced.language)
        return entries

    def refreshVoices(self):
        """Rebuild NVDA's voice and settings-ring caches after a download or removal."""
        self._availableVoices = self._getAvailableVoices()
        if self._wanted not in self._availableVoices:
            self._wanted = self._wanted.removesuffix("/enhanced")
            self.saveSettings()
        import globalVars
        if globalVars.settingsRing:
            globalVars.settingsRing.updateSupportedSettings(self)

    def _get_voice(self):
        return self._wanted

    def _set_voice(self, identifier):
        """Only records the choice. The worker loads it on the next utterance."""
        if identifier in self.availableVoices:
            self._wanted = identifier

    def _get_language(self):
        return self._voices[self._wanted.removesuffix("/enhanced")].language

    # ---------------------------------------------------------------- prosody

    def _get_rate(self):
        return self._rate

    def _set_rate(self, value):
        self._rate = max(0, min(100, int(value)))

    def _get_pitch(self):
        return self._pitch

    def _set_pitch(self, value):
        self._pitch = max(0, min(100, int(value)))

    def _get_volume(self):
        return self._volume

    def _set_volume(self, value):
        self._volume = max(0, min(100, int(value)))

    def _multipliers(self, offsets):
        """NVDA's three sliders as multipliers of the voice's own speed and pitch.

        The engine takes multipliers where 1.0 leaves the voice as recorded, and clamps speed to
        between a half and four times. Both scales are geometric and centred on the middle of
        the slider, so 50 is the voice unchanged and every 25 points of rate doubles or halves
        it. The offsets are the adjustments a speech sequence asked for, in percentage points.
        """
        rate = max(0, min(100, self._rate + offsets[0]))
        pitch = max(0, min(100, self._pitch + offsets[1]))
        volume = max(0, min(100, self._volume + offsets[2]))
        return 2.0 ** ((rate - 50) / 25.0), 2.0 ** ((pitch - 50) / 50.0), max(1, volume)

    # ----------------------------------------------------------------- speech

    def speak(self, speechSequence):
        pieces, text, offsets = [], [], [0, 0, 0]

        def flush():
            if text:
                pieces.append(("text", "".join(text), tuple(offsets)))
                del text[:]

        for item in speechSequence:
            if isinstance(item, str):
                text.append(item)
            elif isinstance(item, IndexCommand):
                flush()
                pieces.append(("index", item.index, None))
            elif isinstance(item, BreakCommand):
                flush()
                pieces.append(("break", item.time, None))
            elif isinstance(item, RateCommand):
                flush()
                offsets[0] = item.offset
            elif isinstance(item, PitchCommand):
                flush()
                offsets[1] = item.offset
            elif isinstance(item, VolumeCommand):
                flush()
                offsets[2] = item.offset
        flush()
        self._queue.put((self._speechGeneration, pieces))

    def cancel(self):
        """Stops at once. The flag makes the audio callback abort the synthesis in flight, so
        the worker returns from the engine by itself — no one reaches in and frees anything."""
        self._speechGeneration += 1
        deferred = []
        try:
            while True:
                item = self._queue.get_nowait()
                if item is None or item[0] == "release":
                    deferred.append(item)
                self._queue.task_done()
        except queue.Empty:
            pass
        for item in deferred:
            self._queue.put(item)
        player = self._currentPlayer()
        if player:
            player.stop()

    def releaseEngines(self, voiceId=None, timeout=10):
        """Unloads cached engines, so the files they hold can be replaced or deleted.

        Windows refuses to delete a file that is still open, and an engine keeps its voice's
        data open for as long as it is loaded. Downloading over a pack or removing one therefore
        has to ask first. The work happens on the worker thread, like everything else that
        touches an engine, and this waits for it.
        """
        finished = threading.Event()
        self._queue.put(("release", voiceId, finished))
        return finished.wait(timeout)

    def pause(self, switch):
        player = self._currentPlayer()
        if player:
            player.pause(switch)

    # ------------------------------------------------------------ the worker

    def _run(self):
        try:
            while True:
                pieces = self._queue.get()
                if pieces is None:
                    break
                if isinstance(pieces, tuple) and pieces[0] == "release":
                    _, voiceId, finished = pieces
                    self._release(voiceId)
                    finished.set()
                    continue
                self._activeGeneration, pieces = pieces
                self._pending.clear()
                try:
                    self._speakPieces(pieces)
                except Exception:
                    log.exception("Classic Vocalizer: synthesis failed")
                if not self._isCancelled():
                    synthDoneSpeaking.notify(synth=self)
        finally:
            for _, pointer in self._engines:
                self._lib.cv_engine_destroy(pointer)
            self._engines = []
            self._loaded = None

    def _release(self, voiceId):
        keep = []
        for key, pointer in self._engines:
            if voiceId is None or key.startswith(voiceId + "/"):
                if self._loaded and self._loaded[1] == pointer:
                    self._loaded = None
                self._lib.cv_engine_destroy(pointer)
            else:
                keep.append((key, pointer))
        self._engines = keep

    def _isCancelled(self):
        return self._activeGeneration != self._speechGeneration

    def _speakPieces(self, pieces):
        for kind, payload, offsets in pieces:
            if self._isCancelled():
                return
            if kind == "index":
                self._flush(index=payload)
            elif kind == "break":
                rate = self._sampleRate()
                self._emit(bytes(2 * int(rate * payload / 1000.0)))
            elif payload.strip():
                self._synthesise(payload, offsets)
        self._flush()
        player = self._currentPlayer()
        if player and not self._isCancelled():
            player.idle()

    def _synthesise(self, text, offsets):
        rate, pitch, volume = self._multipliers(offsets)
        engine = self._engine(pitchIsNormal=abs(pitch - 1.0) < 1e-9)
        if not engine:
            return
        self._lib.cv_engine_set_prosody_scaled(engine, rate, pitch, volume)
        units = text.encode("utf-16-le")
        buffer = (ctypes.c_uint16 * (len(units) // 2)).from_buffer_copy(units)
        self._lib.cv_engine_speak(engine, buffer, len(buffer), self._audio, self._noMarkers, None)

    def _onAudio(self, ctx, samples, count):
        """Called by the engine as it produces audio, on this same thread."""
        if self._isCancelled():
            return 1                                  # non-zero ends the synthesis
        self._pending += ctypes.string_at(samples, count * 2)
        if len(self._pending) >= self._chunkBytes:
            self._emit(bytes(self._pending))
            del self._pending[:]
        return 0

    # ----------------------------------------------------------------- engines

    def _engine(self, pitchIsNormal):
        """The engine for the wanted voice at the right quality, loading it if need be.

        An enhanced pack that will not load — the download was interrupted, the files are
        damaged — never silences the voice: the compact data that ships with the add-on always
        loads, and is used instead.
        """
        identifier = self._wanted
        voice = self._voices.get(identifier.removesuffix("/enhanced"))
        if voice is None:
            return None
        if identifier != voice.id:
            voice = voices.Voice(voice.release, voice.locale, voice.name, enhanced=True)
        enhanced = voice.wantsEnhanced(pitchIsNormal)
        for wanted in (enhanced, False) if enhanced else (False,):
            key = voice.key(wanted)
            pointer = self._cached(key)
            if pointer is None:
                pointer = self._create(voice, wanted, key)
            if pointer:
                self._use(key, pointer, voice)
                return pointer
        return None

    def _cached(self, key):
        for index, (cachedKey, pointer) in enumerate(self._engines):
            if cachedKey == key:
                self._engines.append(self._engines.pop(index))
                return pointer
        return None

    def _create(self, voice, enhanced, key):
        error = ctypes.create_string_buffer(512)
        rules = voices.RULES.encode("mbcs") if os.path.isfile(voices.RULES) else None
        pointer = self._lib.cv_engine_create_dirs(
            voice.release.encode("ascii"),
            voices.enginePath(voice.release).encode("mbcs"),
            voice.directory(enhanced).encode("mbcs"),
            voices.commonDirectory(voice.release).encode("mbcs"),
            voice.locale.encode("ascii"),
            rules, error, ctypes.sizeof(error),
        )
        if not pointer:
            log.error("Classic Vocalizer: cannot load %s (%s): %s"
                      % (key, "falling back to the compact voice" if enhanced else "no fallback",
                         error.value.decode("mbcs", "replace")))
            return None
        self._engines.append((key, pointer))
        while len(self._engines) > ENGINE_CACHE:
            _, old = self._engines.pop(0)
            if self._loaded and self._loaded[1] == old:
                self._loaded = None
            self._lib.cv_engine_destroy(old)
        return pointer

    def _use(self, key, pointer, voice):
        if self._loaded and self._loaded[0] == key:
            return
        self._loaded = (key, pointer, voice)
        rate = self._lib.cv_engine_sample_rate(pointer)
        if self._sampleRate() != rate or self._currentPlayer() is None:
            self._swapPlayer(nvwave.WavePlayer(
                channels=1, samplesPerSec=rate, bitsPerSample=16,
                outputDevice=_outputDevice(),
            ))

    def _sampleRate(self):
        with self._playerLock:
            return self._player.samplesPerSec if self._player else 16000

    @property
    def _chunkBytes(self):
        return 2 * int(self._sampleRate() * CHUNK_MS / 1000.0)

    # ------------------------------------------------------------------- audio

    def _currentPlayer(self):
        """The player, taken under the lock so it is never read while being swapped.

        Everything then calls the player *outside* the lock. `feed` blocks while the audio
        device is full and only returns when it drains or when `stop` is called from another
        thread — so holding the lock across it would leave the thread that wants to stop waiting
        for the thread that is feeding, and NVDA's main thread would freeze.
        """
        with self._playerLock:
            return self._player

    def _swapPlayer(self, player):
        """Puts a new player in place and closes the old one — the closing done outside the
        lock, because it too can wait on the audio device."""
        with self._playerLock:
            previous, self._player = self._player, player
        if previous is not None:
            previous.close()

    def _emit(self, data, onDone=None):
        player = self._currentPlayer()
        if player and not self._isCancelled():
            player.feed(data, onDone=onDone)

    def _flush(self, index=None):
        """Hands over whatever audio is buffered, with an index attached when there is one, so
        the index is reported once the audio before it has actually been heard."""
        onDone = None
        if index is not None:
            def onDone(index=index):
                synthIndexReached.notify(synth=self, index=index)
        data = bytes(self._pending)
        del self._pending[:]
        if data:
            self._emit(data, onDone=onDone)
        elif onDone:
            self._emit(b"\0\0", onDone=onDone)


def _outputDevice():
    try:
        import config
        return config.conf["audio"]["outputDevice"]
    except Exception:
        return None
