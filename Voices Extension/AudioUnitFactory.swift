import AVFoundation

/// Principal class of the extension: the system instantiates the speech synthesizer through it.
public final class AudioUnitFactory: NSObject, AUAudioUnitFactory {
    public func beginRequest(with context: NSExtensionContext) {}

    @objc public func createAudioUnit(with componentDescription: AudioComponentDescription) throws -> AUAudioUnit {
        try ClassicVocalizerAudioUnit(componentDescription: componentDescription, options: [])
    }
}
