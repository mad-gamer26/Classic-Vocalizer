import AVFAudio
import Foundation
import os

/// Runs the recompiled Vocalizer engine for one request, streaming into a `SpeechStream`.
/// Always called on the audio unit's serial synthesis queue.
enum Synthesizer {
    static func run(document: SSMLDocument, voice: ClassicVoice, enhanced: Bool, stream: SpeechStream,
                    markers: @escaping ([AVSpeechSynthesisMarker]) -> Void) {
        defer { stream.finish() }
        let job = Job(stream: stream, markers: markers)
        for piece in document.pieces {
            if stream.isCancelled { break }
            switch piece {
            case .pause(let seconds):
                job.writeSilence(frames: Int(seconds * stream.sampleRate))
            case .speech(let text, let offset, let prosody, _):
                // iOS 5's and iOS 6's enhanced voices cannot be pitched: their engines answer
                // a pitch change with NUAN_E_NOTSUPPORTED and go on speaking at the voice's own
                // pitch. Rather than ignore the request, that part is spoken from the compact
                // data, which can be pitched. iOS 7's enhanced voices shift pitch themselves,
                // so they keep it.
                let pitched = prosody.pitch != 1 && !voice.release.enhancedTakesPitch
                guard let engine = EngineCache.shared.engine(for: voice, enhanced: enhanced && !pitched)
                else { return }
                // Like iOS 4's VoiceOver (-[VOTOutputRequest addString:] + one startSpeakingString:
                // per action), every part (each SSML <s>, or text between breaks) is its own
                // utterance: sent to the engine unchanged, ending with the engine's own final
                // intonation and silence. No punctuation is added.
                let units = Array(text.utf16)
                guard units.contains(where: { !(Unicode.Scalar($0).map { Character($0).isWhitespace } ?? true) }) else { continue }
                // The engine's own scales differ by release, so the multipliers go through
                // the C API, which knows which engine this voice belongs to.
                let engineRate = Double(cv_engine_sample_rate(engine))
                Logger.audioUnit.debug("Speech engine: \(engineRate) Hz; output: \(stream.sampleRate) Hz")
                job.setEngineRate(engineRate)
                cv_engine_set_prosody_scaled(engine, prosody.rate, prosody.pitch, CV_DEFAULT_VOLUME)
                job.gain = Float(max(0, min(prosody.volume, 4)))
                job.segments = [Segment(engineStart: 0, documentStart: offset, length: units.count)]
                job.pieceStart = job.framesWritten
                let status = units.withUnsafeBufferPointer { buf in
                    cv_engine_speak(engine, buf.baseAddress, buf.count, Job.audioCallback, Job.markerCallback,
                                    Unmanaged.passUnretained(job).toOpaque())
                }
                job.flushMarkers()
                if status != 0, !stream.isCancelled {
                    Logger.audioUnit.error("synthesis failed: \(String(cString: cv_engine_last_error(engine)), privacy: .public)")
                    EngineCache.shared.discard(voice)
                    return
                }
            }
        }
    }

}

/// Maps the engine's text offsets back to the SSML document's text (for word markers).
struct Segment {
    let engineStart: Int
    let documentStart: Int
    let length: Int
}

/// State shared with the C callbacks for one request.
private final class Job {
    let stream: SpeechStream
    let deliver: ([AVSpeechSynthesisMarker]) -> Void
    var gain: Float = 1
    var segments: [Segment] = []
    var pieceStart = 0
    var framesWritten = 0
    private var pending: [AVSpeechSynthesisMarker] = []
    private var scratch = [Float](repeating: 0, count: 8192)
    /// 2010's voices are 16 kHz and the later ones 22.05 kHz, but the audio unit has one
    /// output format, so the older voices are resampled on the way out.
    private var resampler: Resampler?
    private var requiresResampling = false
    private var sourceRate: Double?
    private var rateScale = 1.0

    init(stream: SpeechStream, markers: @escaping ([AVSpeechSynthesisMarker]) -> Void) {
        self.stream = stream
        self.deliver = markers
    }

    func setEngineRate(_ engineRate: Double) {
        let rate = engineRate > 0 ? engineRate : stream.sampleRate
        guard rate != sourceRate else { return }
        sourceRate = rate
        self.rateScale = stream.sampleRate / rate
        self.requiresResampling = rate != stream.sampleRate
        self.resampler = requiresResampling ? Resampler(from: rate, to: stream.sampleRate) : nil
    }

    static let audioCallback: CVAudioCallback = { ctx, samples, count in
        let job = Unmanaged<Job>.fromOpaque(ctx!).takeUnretainedValue()
        return job.write(samples!, count) ? 0 : 1
    }

    static let markerCallback: CVMarkerCallback = { ctx, marker in
        let job = Unmanaged<Job>.fromOpaque(ctx!).takeUnretainedValue()
        job.addMarker(marker!.pointee)
    }

    /// Returns false when synthesis should stop.
    func write(_ samples: UnsafePointer<Int16>, _ count: Int) -> Bool {
        flushMarkers()
        if scratch.count < count { scratch = [Float](repeating: 0, count: count) }
        let scale = gain / 32768
        for i in 0..<count { scratch[i] = max(-1, min(1, Float(samples[i]) * scale)) }
        return scratch.withUnsafeBufferPointer { buf in
            if !requiresResampling { return push(buf.baseAddress!, count) }
            guard let resampler else {
                Logger.audioUnit.error("Could not resample speech to the render bus")
                return false
            }
            return resampler.convert(buf.baseAddress!, count) { out, n in self.push(out, n) }
        }
    }

    /// Silence is written at the output rate, so it skips the resampler.
    func writeSilence(frames: Int) {
        var left = frames
        while left > 0, !stream.isCancelled {
            let n = min(left, scratch.count)
            for i in 0..<n { scratch[i] = 0 }
            let ok = scratch.withUnsafeBufferPointer { push($0.baseAddress!, n) }
            guard ok else { return }
            left -= n
        }
    }

    private func push(_ samples: UnsafePointer<Float>, _ count: Int) -> Bool {
        var done = 0
        while done < count {
            if stream.isCancelled { return false }
            let n = cv_ring_write(stream.ring, samples + done, count - done)
            done += n
            if n > 0 { stream.dataReady.signal() }
            if n == 0 { usleep(2000) }   // render thread is behind; wait for space
        }
        framesWritten += done
        return !stream.isCancelled
    }

    func addMarker(_ m: CVMarker) {
        let type: AVSpeechSynthesisMarker.Mark
        switch m.type {
        case CVMarkerWord: type = .word
        case CVMarkerSentence: type = .sentence
        default: return
        }
        // Map the engine's offset (which includes inserted sentence breaks) back to the document.
        let offset = Int(m.text_offset)
        guard let seg = segments.last(where: { $0.engineStart <= offset }),
              offset < seg.engineStart + seg.length else { return }
        let length = min(Int(m.text_length), seg.engineStart + seg.length - offset)
        let range = NSRange(location: seg.documentStart + offset - seg.engineStart, length: length)
        let frame = pieceStart + Int((Double(m.sample_offset) * rateScale).rounded())
        pending.append(AVSpeechSynthesisMarker(markerType: type, forTextRange: range,
                                               atByteSampleOffset: frame * MemoryLayout<Float>.size))
    }

    func flushMarkers() {
        guard !pending.isEmpty else { return }
        deliver(pending)
        pending.removeAll()
    }
}

/// Engines are cheap (~4 MB each, voice data is memory-mapped) but take a few ms to start,
/// so recently used voices stay loaded.
final class EngineCache: @unchecked Sendable {
    static let shared = EngineCache()
    private var engines: [(locale: String, engine: OpaquePointer)] = []
    private let limit = 4

    /// The engine for one voice, at the asked-for quality.
    ///
    /// A voice never goes silent because its enhanced data could not be loaded. The pack lives
    /// in the shared container, which is not always readable — on iOS the files are protected
    /// until the device has been unlocked once after a restart, and a pack can also be
    /// half-written or damaged. In any of those cases the voice falls back to the compact data
    /// that ships inside the extension and always loads.
    func engine(for voice: ClassicVoice, enhanced: Bool) -> OpaquePointer? {
        if enhanced, let engine = load(voice, enhanced: true) { return engine }
        return load(voice, enhanced: false)
    }

    private func load(_ voice: ClassicVoice, enhanced: Bool) -> OpaquePointer? {
        let key = voice.key(enhanced: enhanced)
        let directory: URL
        if enhanced {
            guard let installed = voice.enhancedDirectory else {
                discard(key)
                return nil
            }
            directory = installed
        } else {
            directory = voice.compactDirectory
        }
        if let i = engines.firstIndex(where: { $0.locale == key }) {
            let hit = engines.remove(at: i)
            engines.append(hit)
            return hit.engine
        }
        guard let common = voice.commonDirectory, let image = voice.engineImageURL else {
            Logger.audioUnit.error("voice resources missing from the extension bundle")
            return nil
        }
        var error = [CChar](repeating: 0, count: 512)
        // Both kinds of voice load the same way: the directory holding this voice's broker.hdr,
        // plus its release's shared components.
        guard let engine = cv_engine_create_dirs(voice.release.name, image.path,
                                                 directory.path, common.path,
                                                 voice.resourceLocale, VoiceCatalog.supplementalRules,
                                                 &error, error.count) else {
            let level = enhanced ? "falling back to the compact voice" : "no voice to fall back on"
            let reason = String(cString: error)
            Logger.audioUnit.error("cannot load \(key, privacy: .public) (\(level, privacy: .public)): \(reason, privacy: .public)")
            return nil
        }
        engines.append((key, engine))
        if engines.count > limit {
            cv_engine_destroy(engines.removeFirst().engine)
        }
        return engine
    }

    func discard(_ voice: ClassicVoice) {
        discard(voice.key(enhanced: true))
        discard(voice.key(enhanced: false))
    }

    private func discard(_ key: String) {
        if let i = engines.firstIndex(where: { $0.locale == key }) {
            cv_engine_destroy(engines.remove(at: i).engine)
        }
    }
}
