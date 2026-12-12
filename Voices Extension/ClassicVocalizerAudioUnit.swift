import AVFAudio
import AudioToolbox
import Foundation
import os

/// Speech synthesis provider exposing the classic Vocalizer voices (iOS 4 through
/// iOS 7) to the system: VoiceOver, Spoken Content and AVSpeechSynthesizer.
final class ClassicVocalizerAudioUnit: AVSpeechSynthesisProviderAudioUnit {
    /// The initial format. A host can negotiate a different rate before rendering.
    private let format = AVAudioFormat(standardFormatWithSampleRate: SpeechStream.defaultSampleRate, channels: 1)!
    private var busArray: AUAudioUnitBusArray!
    private let current = OSAllocatedUnfairLock<SpeechStream?>(initialState: nil)
    private let synthesisQueue = DispatchQueue(label: "ClassicVocalizer.synthesis", qos: .userInteractive)

    override init(componentDescription: AudioComponentDescription,
                  options: AudioComponentInstantiationOptions = []) throws {
        try super.init(componentDescription: componentDescription, options: options)
        let bus = try AUAudioUnitBus(format: format)
        bus.maximumChannelCount = 1
        busArray = AUAudioUnitBusArray(audioUnit: self, busType: .output, busses: [bus])
    }

    override var outputBusses: AUAudioUnitBusArray { busArray }

    override var speechVoices: [AVSpeechSynthesisProviderVoice] {
        get { VoiceCatalog.providerVoices }
        set {}
    }

    override func allocateRenderResources() throws {
        let output = busArray[0].format
        guard output.commonFormat == .pcmFormatFloat32, output.channelCount == 1,
              output.sampleRate.isFinite, output.sampleRate > 0 else {
            throw NSError(domain: NSOSStatusErrorDomain, code: Int(kAudioUnitErr_FormatNotSupported))
        }
        try super.allocateRenderResources()
    }

    // MARK: - Requests

    override func synthesizeSpeechRequest(_ request: AVSpeechSynthesisProviderRequest) {
        let stream = SpeechStream(sampleRate: busArray[0].format.sampleRate)
        Logger.audioUnit.debug("Speech render bus: \(stream.sampleRate) Hz")
        let previous = current.withLock { slot -> SpeechStream? in
            defer { slot = stream }
            return slot
        }
        previous?.cancel()

        guard let selection = VoiceCatalog.voice(withIdentifier: request.voice.identifier) else {
            Logger.audioUnit.error("unknown voice \(request.voice.identifier, privacy: .public)")
            stream.finish()
            return
        }
        let document = SSMLDocument(ssml: request.ssmlRepresentation)
        let metadata = speechSynthesisOutputMetadataBlock
        synthesisQueue.async {
            Synthesizer.run(document: document, voice: selection.voice, enhanced: selection.enhanced, stream: stream) { markers in
                metadata?(markers, request)
            }
        }
    }

    override func cancelSpeechRequest() {
        let stream = current.withLock { slot -> SpeechStream? in
            defer { slot = nil }
            return slot
        }
        stream?.cancel()
    }

    // MARK: - Rendering

    override var internalRenderBlock: AUInternalRenderBlock {
        let current = self.current
        return { actionFlags, _, frameCount, _, outputData, _, _ in
            let buffers = UnsafeMutableAudioBufferListPointer(outputData)
            let frames = Int(frameCount)
            guard let first = buffers.first, let out = first.mData?.assumingMemoryBound(to: Float.self) else {
                return kAudioUnitErr_InvalidParameter
            }
            var produced = 0
            var complete = true
            if let stream = current.withLockIfAvailable({ $0 }) ?? nil {
                // The system may render faster than realtime (it buffers ahead or writes to a file),
                // so wait briefly for the synthesis thread instead of padding with silence.
                let deadline = DispatchTime.now() + .milliseconds(250)
                while true {
                    produced += cv_ring_read(stream.ring, out + produced, frames - produced)
                    if produced == frames || cv_ring_is_finished(stream.ring) != 0 { break }
                    if stream.dataReady.wait(timeout: deadline) == .timedOut { break }
                }
                complete = produced < frames && cv_ring_is_finished(stream.ring) != 0 && cv_ring_available(stream.ring) == 0
                if complete {
                    _ = current.withLockIfAvailable { slot in
                        if slot === stream { slot = nil }
                    }
                }
            }
            if produced < frames {
                (out + produced).update(repeating: 0, count: frames - produced)
            }
            for i in 0..<buffers.count {
                if i > 0, let data = buffers[i].mData {
                    data.copyMemory(from: out, byteCount: frames * MemoryLayout<Float>.size)
                }
                buffers[i].mDataByteSize = UInt32(frames * MemoryLayout<Float>.size)
            }
            if complete {
                actionFlags.pointee.insert(.offlineUnitRenderAction_Complete)
            }
            return noErr
        }
    }
}

extension Logger {
    static let audioUnit = Logger(subsystem: "com.matthewdovi.Classic-Vocalizer", category: "AudioUnit")
}

/// Audio for one request, handed from the synthesis thread to the render thread.
final class SpeechStream: @unchecked Sendable {
    static let defaultSampleRate = Double(CV_SAMPLE_RATE_MAX)
    let sampleRate: Double
    /// ~30 s of audio; the producer waits when the consumer falls behind.
    let ring: UnsafeMutablePointer<CVAudioRing>

    init(sampleRate: Double = SpeechStream.defaultSampleRate) {
        self.sampleRate = sampleRate
        ring = cv_ring_create(Int(sampleRate) * 30)!
    }
    /// Signalled whenever audio is written or the stream ends.
    let dataReady = DispatchSemaphore(value: 0)
    private let cancelled = OSAllocatedUnfairLock(initialState: false)

    var isCancelled: Bool { cancelled.withLock { $0 } }

    func cancel() {
        cancelled.withLock { $0 = true }
        finish()
    }

    func finish() {
        cv_ring_finish(ring)
        dataReady.signal()
    }

    deinit { cv_ring_destroy(ring) }
}
