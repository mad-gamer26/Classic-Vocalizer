import AVFAudio
import Foundation

/// A bundled compact voice and the information needed to find its optional enhanced pack.
struct ClassicVoice: Sendable {
    let release: VoiceRelease
    /// TTSResources folder name, e.g. "en-US".
    let resourceLocale: String
    /// BCP 47 tag used by today's speech APIs, e.g. "nb-NO" for the "no-NO" folder.
    let language: String
    let name: String
    let gender: AVSpeechSynthesisVoiceGender
    let version: String
    let sizeInBytes: Int64
    /// The bundled compact data: `broker.hdr` and the voice's own files.
    let compactDirectory: URL

    /// e.g. "….voice.v2.ios7.en-GB.Daniel". The release is part of the identifier, so the same
    /// voice from two releases is two entries in the system's list. The "v2" is the naming
    /// scheme: macOS and iOS remember a voice's displayed name by its identifier and never
    /// rename it, so renaming the voices means giving them fresh identifiers.
    var identifier: String {
        "\(VoiceCatalog.identifierPrefix)v2.\(release.name).\(resourceLocale).\(name)"
    }

    /// "Daniel (iOS 7)".
    var displayName: String { "\(name) (\(release.label))" }

    /// The downloaded enhanced data for this voice, when there is any. Looked up each time,
    /// because a pack can arrive or be deleted while the extension is running.
    var enhancedDirectory: URL? {
        guard let dir = VoiceStore.directory(release: release, locale: resourceLocale),
              FileManager.default.fileExists(atPath: dir.appendingPathComponent("broker.hdr").path)
        else { return nil }
        return dir
    }

    /// Identifies the loaded engine by release, language and quality.
    func key(enhanced: Bool) -> String {
        "\(release.name)/\(resourceLocale)\(enhanced ? "/enhanced" : "")"
    }

    /// The shared components of that release, which every one of its voices needs.
    var commonDirectory: URL? { VoiceCatalog.resources(for: release)?.appendingPathComponent("common") }
    var engineImageURL: URL? { VoiceCatalog.engineImage(for: release) }
}

enum VoiceCatalog {
    static let identifierPrefix = "com.matthewdovi.Classic-Vocalizer.voice."

    /// Folder names whose language tag differs on current systems.
    private static let languageOverrides = ["no-NO": "nb-NO"]

    static var bundle: Bundle { Bundle(for: ClassicVocalizerAudioUnit.self) }

    /// Each release's files sit together in the bundle: iOS 4's at the top, the later ones in
    /// their own folder.
    private static func file(_ name: String, of release: VoiceRelease) -> URL? {
        guard let base = bundle.resourceURL else { return nil }
        let directory = release.directory.map { base.appendingPathComponent($0) } ?? base
        let url = directory.appendingPathComponent(name)
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }

    static func resources(for release: VoiceRelease) -> URL? { file("TTSResources", of: release) }
    static func engineImage(for release: VoiceRelease) -> URL? { file("voiced.bin", of: release) }

    private static let compactVoices: [ClassicVoice] = VoiceRelease.all.flatMap(loadBundled)

    static var providerVoices: [AVSpeechSynthesisProviderVoice] {
        compactVoices.flatMap { voice -> [AVSpeechSynthesisProviderVoice] in
            let compact = providerVoice(voice, enhancedDirectory: nil)
            guard let directory = voice.enhancedDirectory else { return [compact] }
            return [compact, providerVoice(voice, enhancedDirectory: directory)]
        }
    }

    private static func providerVoice(_ voice: ClassicVoice,
                                      enhancedDirectory: URL?) -> AVSpeechSynthesisProviderVoice {
        let enhanced = enhancedDirectory != nil
        let result = AVSpeechSynthesisProviderVoice(
            name: enhanced ? "\(voice.name) Enhanced (\(voice.release.label))" : voice.displayName,
            identifier: voice.identifier + (enhanced ? ".enhanced" : ""),
            primaryLanguages: [voice.language],
            supportedLanguages: [voice.language])
        result.gender = voice.gender
        result.voiceSize = enhancedDirectory.map(VoiceStore.size(of:)) ?? voice.sizeInBytes
        result.version = voice.version
        return result
    }

    /// Classic Vocalizer's pronunciation additions (Engine/rules/classic_rules.txt), appended to
    /// each voice's own rewrite rules.
    static let supplementalRules: String? = bundle.url(forResource: "classic_rules", withExtension: "txt")
        .flatMap { try? String(contentsOf: $0, encoding: .utf8) }

    /// Accepts both the provider identifier and the system's bundle-prefixed form.
    static func voice(withIdentifier identifier: String) -> (voice: ClassicVoice, enhanced: Bool)? {
        let enhanced = identifier.hasSuffix(".enhanced")
        let wanted = enhanced ? String(identifier.dropLast(".enhanced".count)) : identifier
        guard let voice = compactVoices.first(where: {
            wanted == $0.identifier || wanted.hasSuffix("." + $0.identifier)
        }) else { return nil }
        return (voice, enhanced)
    }

    private static func loadBundled(_ release: VoiceRelease) -> [ClassicVoice] {
        guard let root = resources(for: release), engineImage(for: release) != nil,
              let folders = try? FileManager.default.contentsOfDirectory(atPath: root.path) else { return [] }
        return folders.sorted().compactMap { folder in
            let dir = root.appendingPathComponent(folder)
            guard folder.contains("-"),
                  let header = try? String(contentsOf: dir.appendingPathComponent("broker.hdr"),
                                           encoding: .isoLatin1) else { return nil }
            return voice(from: header, release: release, locale: folder, directory: dir,
                         size: VoiceStore.size(of: dir))
        }
    }

    private static func voice(from header: String, release: VoiceRelease, locale: String,
                              directory: URL, size: Int64) -> ClassicVoice? {
        guard let name = VoiceStore.brokerTag("voice", in: header) else { return nil }
        let gender: AVSpeechSynthesisVoiceGender
        switch VoiceStore.brokerTag("gender", in: header)?.lowercased() {
        case "female": gender = .female
        case "male": gender = .male
        default: gender = .unspecified
        }
        return ClassicVoice(release: release,
                            resourceLocale: locale,
                            language: languageOverrides[locale] ?? locale,
                            name: name,
                            gender: gender,
                            version: VoiceStore.brokerTag("voiceversion", in: header) ?? "5.2",
                            sizeInBytes: size,
                            compactDirectory: directory)
    }
}
