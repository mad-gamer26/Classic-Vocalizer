import AVFoundation

/// Launch with `-selftest` to synthesize a sample with every Classic voice — all four
/// releases — through the system speech stack (the same path VoiceOver uses) and print a
/// report to stdout.
enum SelfTest {
    static var requested: Bool { CommandLine.arguments.contains("-selftest") }

    static func run() async {
        setvbuf(stdout, nil, _IOLBF, 0)
        AVSpeechSynthesisProviderVoice.updateSpeechVoices()
        var voices: [AVSpeechSynthesisVoice] = []
        for _ in 0..<20 {
            voices = AVSpeechSynthesisVoice.speechVoices().filter { $0.identifier.contains("Classic-Vocalizer.voice.") }
            if !voices.isEmpty { break }
            try? await Task.sleep(for: .milliseconds(500))
        }
        print("SELFTEST voices: \(voices.count)")
        for (tag, release) in [("ios3.", "iPhone OS 3"), ("ios4.", "iOS 4"), ("ios5.", "iOS 5"),
                               ("ios6.", "iOS 6"), ("ios7.", "iOS 7")] {
            let inRelease = voices.filter { $0.identifier.contains(".\(tag)") }
            print("SELFTEST release \(release): \(inRelease.count) voices")
        }
        let synthesizer = AVSpeechSynthesizer()
        if let control = AVSpeechSynthesisVoice(language: "en-US"), !control.identifier.contains("ClassicVocalizer") {
            let r = await render("Control sample.", voice: control, with: synthesizer)
            let (seconds, peak) = (r.seconds, r.peak)
            print(String(format: "SELFTEST control %@: %.2fs audio, peak %.2f", control.identifier, seconds, peak))
        }
        var failures = 0
        for voice in voices.sorted(by: { ($0.identifier, $0.language) < ($1.identifier, $1.language) }) {
            let r = await render(Samples.text(for: voice.language), voice: voice, with: synthesizer)
            let (seconds, peak) = (r.seconds, r.peak)
            let ok = seconds > 0.3 && peak > 0.05
            if !ok { failures += 1 }
            print(String(format: "SELFTEST %@ %@ %@: %.2fs audio, peak %.2f", ok ? "PASS" : "FAIL", voice.language, voice.name, seconds, peak))
        }
        print("SELFTEST done: \(voices.count - failures)/\(voices.count) passed")

        // The rest of the checks use iOS 4's Samantha, the voice they were measured with.
        guard let samantha = voices.first(where: { $0.identifier.hasSuffix(".ios4.en-US.Samantha") })
        else { return }
        // Warm latency: time until the first audible sample arrives.
        for text in ["Mail, 3 unread messages.", "Button. Double-tap to open.", "Settings", "Heading level 1."] {
            let r = await render(text, voice: samantha, with: synthesizer)
            print(String(format: "SELFTEST latency %.0f ms to first audible sample (%.2fs audio) for \"%@\"", r.latency * 1000, r.seconds, text))
        }
        for rate: Float in [AVSpeechUtteranceMinimumSpeechRate, 0.25, AVSpeechUtteranceDefaultSpeechRate, 0.75, AVSpeechUtteranceMaximumSpeechRate] {
            let r = await render("The quick brown fox jumps over the lazy dog.", voice: samantha, with: synthesizer, rate: rate)
            print(String(format: "SELFTEST rate %.2f -> %.2fs audio", rate, r.seconds))
        }
        // VoiceOver sends each part of an element as its own SSML sentence; each must end exactly like a
        // sentence (falling intonation + sentence pause), i.e. match the capitalized reference text.
        // Like iOS 4's VoiceOver, every SSML sentence / break-separated part is its own utterance:
        // the request must last as long as its parts spoken one by one. Rendering a part on its own
        // lets the system trim that part's leading silence (up to ~150 ms before a plosive), so the
        // combined request may be longer by that much per boundary, never shorter.
        let partCases: [(String, [String])] = [
            (#"<speak><prosody rate="100%"><s>VAL</s><s>Beta</s><s><break time="0.0ms"/></s></prosody></speak>"#, ["VAL", "Beta"]),
            (#"<speak><s>General</s><s>Button</s></speak>"#, ["General", "Button"]),
            (#"<speak><s>Airplane Mode</s><s>Switch button</s><s>off</s></speak>"#, ["Airplane Mode", "Switch button", "off"]),
            (#"<speak><s>Settings</s><s>2 new items</s></speak>"#, ["Settings", "2 new items"]),
            (#"<speak>Airplane Mode<break time="0.0ms"/>Switch button<break/>off</speak>"#, ["Airplane Mode", "Switch button", "off"]),
        ]
        for (ssml, parts) in partCases {
            var sum = 0.0
            for part in parts { sum += await render(part, voice: samantha, with: synthesizer).seconds }
            let got = await render(ssml: ssml, voice: samantha, with: synthesizer).seconds
            let ok = got >= sum - 0.02 && got <= sum + 0.15 * Double(parts.count - 1) + 0.02
            print(String(format: "SELFTEST parts %@ %@: %.2fs, parts spoken separately %.2fs",
                         ok ? "PASS" : "FAIL", parts.joined(separator: " | "), got, sum))
        }
        // macOS VoiceOver's <voice> parts are joined by a space into one utterance.
        let macParts = await render(ssml: #"<speak><lang xml:lang="en"><voice name="">Log Out Matthew</voice><voice name="">ellipsis</voice><voice name="">Command Shift <say-as interpret-as="characters">q</say-as></voice></lang></speak>"#,
                                    voice: samantha, with: synthesizer)
        let macReference = await render("Log Out Matthew ellipsis Command Shift q", voice: samantha, with: synthesizer)
        print(String(format: "SELFTEST voices %@ <voice> parts: %.2fs, reference \"Log Out Matthew ellipsis Command Shift q\" %.2fs",
                     abs(macParts.seconds - macReference.seconds) < 0.03 ? "PASS" : "FAIL", macParts.seconds, macReference.seconds))
        let short = await render(ssml: "<speak><s>Hello</s><s>world</s></speak>", voice: samantha, with: synthesizer)
        let long = await render(ssml: #"<speak>Hello<break time="1.5s"/>world</speak>"#, voice: samantha, with: synthesizer)
        print(String(format: "SELFTEST breaks %@ 1.5s break: %.2fs, expected %.2fs + 1.22s = %.2fs",
                     abs(long.seconds - (short.seconds + 1.22)) < 0.03 ? "PASS" : "FAIL", long.seconds, short.seconds, short.seconds + 1.22))

        // iOS 4's VoiceServices pronunciation rules (user_rules.txt) must apply through the system path:
        // with the rule, "Mac OS X" renders exactly like "Mac OS ten".
        for (original, rewritten) in [("Mac OS X", "Mac OS ten "), ("Panic! At the Disco", "Panic At the Disco"),
                                      ("Update iOS today", "Update I O S today"), ("ios", "I O S")] {
            let a = await render(original, voice: samantha, with: synthesizer)
            let b = await render(rewritten, voice: samantha, with: synthesizer)
            print(String(format: "SELFTEST rules %@ \"%@\" %.3fs == \"%@\" %.3fs",
                         abs(a.seconds - b.seconds) < 0.002 ? "PASS" : "FAIL", original, a.seconds, rewritten, b.seconds))
        }

        // Keep renderings for offline comparison with the engines' direct output: one from
        // 2010 and one from iOS 7, whose voices run at a different pitch scale.
        let dump = FileManager.default.temporaryDirectory.appendingPathComponent("selftest-samantha.caf")
        _ = await render("Hello! This is Samantha, from iOS four. VoiceOver on, twelve new messages from Doctor Smith.",
                         voice: samantha, with: synthesizer, dumpTo: dump)
        print("SELFTEST dumped \(dump.path)")
        if let samantha7 = voices.first(where: { $0.identifier.contains(".voice.ios7.en-US.") }) {
            let dump7 = FileManager.default.temporaryDirectory.appendingPathComponent("selftest-samantha-ios7.caf")
            _ = await render("The quick brown fox jumps over the lazy dog.",
                             voice: samantha7, with: synthesizer, dumpTo: dump7)
            print("SELFTEST dumped \(dump7.path)")
        }
    }

    static func render(_ text: String, voice: AVSpeechSynthesisVoice, with synthesizer: AVSpeechSynthesizer,
                               rate: Float = AVSpeechUtteranceDefaultSpeechRate,
                               pitch: Float = 1,
                               dumpTo url: URL? = nil) async -> RenderResult {
        let utterance = AVSpeechUtterance(string: text)
        utterance.voice = voice
        utterance.rate = rate
        utterance.pitchMultiplier = pitch
        let collector = BufferCollector(dumpTo: url)
        synthesizer.write(utterance, toBufferCallback: collector.callback)
        return await collector.result(timeout: 20)
    }
}

extension SelfTest {
    fileprivate static func render(ssml: String, voice: AVSpeechSynthesisVoice,
                                   with synthesizer: AVSpeechSynthesizer) async -> RenderResult {
        guard let utterance = AVSpeechUtterance(ssmlRepresentation: ssml) else { return RenderResult() }
        utterance.voice = voice
        let collector = BufferCollector(dumpTo: nil)
        synthesizer.write(utterance, toBufferCallback: collector.callback)
        return await collector.result(timeout: 20)
    }
}

struct RenderResult {
    var seconds = 0.0
    var peak: Float = 0
    var latency = -1.0
    /// Cheap fingerprint of the audio, for telling two renderings apart.
    var signature: UInt64 = 0
}

/// Receives synthesized buffers on the speech system's queue (not the main actor).
private final class BufferCollector: @unchecked Sendable {
    private let lock = NSLock()
    private let start = Date()
    private var frames = 0.0, rate = 1.0
    private var value = RenderResult()
    private var file: AVAudioFile?
    private let url: URL?
    private var continuation: CheckedContinuation<RenderResult, Never>?
    private var finished = false

    init(dumpTo url: URL?) { self.url = url }

    nonisolated var callback: AVSpeechSynthesizer.BufferCallback {
        { [self] buffer in
            guard let pcm = buffer as? AVAudioPCMBuffer else { return }
            if pcm.frameLength == 0 { finish(); return }
            lock.lock()
            rate = pcm.format.sampleRate
            frames += Double(pcm.frameLength)
            if let samples = pcm.floatChannelData?[0] {
                for i in 0..<Int(pcm.frameLength) {
                    let a = abs(samples[i])
                    value.peak = max(value.peak, a)
                    if a > 0.01, value.latency < 0 { value.latency = Date().timeIntervalSince(start) }
                    let quantised = UInt64(bitPattern: Int64(samples[i] * 32768))
                    value.signature = value.signature &* 31 &+ quantised
                }
            }
            if let url {
                if file == nil { file = try? AVAudioFile(forWriting: url, settings: pcm.format.settings) }
                try? file?.write(from: pcm)
            }
            lock.unlock()
        }
    }

    nonisolated func result(timeout: Double) async -> RenderResult {
        await withCheckedContinuation { c in
            lock.lock()
            continuation = c
            let done = finished
            lock.unlock()
            if done { resume() }
            DispatchQueue.global().asyncAfter(deadline: .now() + timeout) { self.finish() }
        }
    }

    private nonisolated func finish() {
        lock.lock(); finished = true; file = nil; lock.unlock()
        resume()
    }

    private nonisolated func resume() {
        lock.lock()
        let c = continuation
        continuation = nil
        value.seconds = frames / rate
        let v = value
        lock.unlock()
        c?.resume(returning: v)
    }
}
