import AVFAudio
import Foundation

/// Converts the 16 kHz audio of the iOS 4 voices to the audio unit's 22.05 kHz output.
/// `AVAudioConverter` keeps its filter state between calls, so successive blocks of one
/// utterance join without a seam.
final class Resampler {
    private let converter: AVAudioConverter
    private let inputFormat: AVAudioFormat
    private let ratio: Double
    private var input: AVAudioPCMBuffer
    private var output: AVAudioPCMBuffer

    init?(from inputRate: Double, to outputRate: Double) {
        guard let inFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: inputRate,
                                           channels: 1, interleaved: false),
              let outFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: outputRate,
                                            channels: 1, interleaved: false),
              let converter = AVAudioConverter(from: inFormat, to: outFormat),
              let input = AVAudioPCMBuffer(pcmFormat: inFormat, frameCapacity: 8192),
              let output = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: 16384) else { return nil }
        converter.sampleRateConverterQuality = AVAudioQuality.max.rawValue
        self.converter = converter
        self.inputFormat = inFormat
        self.ratio = outputRate / inputRate
        self.input = input
        self.output = output
    }

    /// Feeds `count` samples and passes the converted audio to `sink`.
    /// Returns what `sink` returned, or true if the conversion produced nothing.
    func convert(_ samples: UnsafePointer<Float>, _ count: Int,
                 sink: (UnsafePointer<Float>, Int) -> Bool) -> Bool {
        var done = 0
        while done < count {
            let chunk = min(count - done, Int(input.frameCapacity))
            input.frameLength = AVAudioFrameCount(chunk)
            input.floatChannelData![0].update(from: samples + done, count: chunk)
            done += chunk

            let needed = AVAudioFrameCount(Double(chunk) * ratio) + 64
            if output.frameCapacity < needed {
                guard let bigger = AVAudioPCMBuffer(pcmFormat: output.format, frameCapacity: needed) else { return false }
                output = bigger
            }
            var supplied = false
            var error: NSError?
            let status = converter.convert(to: output, error: &error) { [input] _, outStatus in
                if supplied {
                    outStatus.pointee = .noDataNow
                    return nil
                }
                supplied = true
                outStatus.pointee = .haveData
                return input
            }
            if status == .error { return false }
            let produced = Int(output.frameLength)
            if produced > 0, !sink(output.floatChannelData![0], produced) { return false }
        }
        return true
    }
}
