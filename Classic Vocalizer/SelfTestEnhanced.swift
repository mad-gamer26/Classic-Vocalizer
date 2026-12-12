import AVFoundation

/// Launch with `-selftest-enhanced` to take one enhanced voice all the way through: read
/// Apple's catalog, download and verify it, install it into the shared container, and speak
/// with it through the system speech stack.
///
/// The system publishes a newly added voice on the app's next launch, so the check prints
/// "needs another launch" the first time and passes when run again.
enum EnhancedSelfTest {
    static var requested: Bool { CommandLine.arguments.contains("-selftest-enhanced") }

    static func run() async {
        setvbuf(stdout, nil, _IOLBF, 0)
        guard let container = VoiceStore.container else {
            print("ENHANCED FAIL no shared container: "
                  + (VoiceStore.containerStatus.explanation ?? "reason unknown"))
            return
        }
        print("ENHANCED container \(container.path)")

        // Every pack on disk should carry its release's dictionary, whenever it was installed.
        let packs = VoiceStore.installed()
        let bare = packs.filter {
            !VoiceStore.missingDictionaries(release: $0.release, locale: $0.locale).isEmpty
        }
        if bare.isEmpty {
            print("ENHANCED PASS dictionaries: all \(packs.count) installed packs carry "
                  + "everything their compact voice has")
        } else {
            print("ENHANCED FAIL dictionaries: \(bare.count) of \(packs.count) packs are short — "
                  + bare.map { "\($0.release.name)/\($0.locale)" }.joined(separator: ", "))
        }

        let catalog: [EnhancedVoice]
        do {
            catalog = try await EnhancedVoiceCatalog.fetch()
        } catch {
            print("ENHANCED FAIL catalog: \(error.localizedDescription)")
            return
        }
        let byRelease = Dictionary(grouping: catalog, by: { $0.release.label })
            .mapValues(\.count)
            .sorted { $0.key < $1.key }
            .map { "\($0.key): \($0.value)" }
            .joined(separator: ", ")
        print("ENHANCED PASS catalog: \(catalog.count) voices (\(byRelease))")

        // The smallest voice keeps the test quick; any of them exercises the same path.
        // `-enhanced-voice ios5/pt-BR` picks a particular one instead.
        let arguments = CommandLine.arguments
        let wantedID = arguments.firstIndex(of: "-enhanced-voice").flatMap { i in
            i + 1 < arguments.count ? arguments[i + 1] : nil
        }
        let candidates = wantedID.map { id in catalog.filter { $0.id == id } } ?? catalog
        guard let voice = candidates.min(by: { $0.downloadSize < $1.downloadSize }) else {
            print("ENHANCED FAIL catalog held no voices")
            return
        }
        let mb = Double(voice.downloadSize) / 1e6
        print(String(format: "ENHANCED subject %@ %@ (%.0f MB)", voice.release.label, voice.locale, mb))

        if arguments.contains("-enhanced-remove-all") {
            let before = VoiceStore.installed().count
            do { try VoiceStore.removeAll() } catch {
                print("ENHANCED FAIL delete all: \(error.localizedDescription)")
                return
            }
            let after = VoiceStore.installed().count
            print(after == 0
                  ? "ENHANCED PASS delete all: removed \(before) packs, none left"
                  : "ENHANCED FAIL delete all: \(after) of \(before) packs are still installed")
            return
        }
        if arguments.contains("-enhanced-remove") {
            await remove(voice)
            return
        }
        if VoiceStore.isInstalled(release: voice.release, locale: voice.locale) {
            print("ENHANCED already installed, skipping the download")
        } else {
            let start = Date()
            do {
                let bytes = try await EnhancedVoiceManager.download(voice, progress: { _ in }, unpacking: {})
                print(String(format: "ENHANCED PASS downloaded, verified and installed %.0f MB in %.0fs",
                             Double(bytes) / 1e6, -start.timeIntervalSinceNow))
            } catch {
                print("ENHANCED FAIL install: \(error.localizedDescription)")
                return
            }
        }

        let installed = VoiceStore.installed()
        guard let entry = installed.first(where: { $0.release == voice.release && $0.locale == voice.locale }) else {
            print("ENHANCED FAIL the installed voice is not in the shared container")
            return
        }
        print("ENHANCED PASS on disk as \(entry.name), \(entry.directory.lastPathComponent)"
              + String(format: ", %.0f MB", Double(entry.sizeInBytes) / 1e6))

        // Apple's packs hold the voice alone; without the compact voice's dictionary and rules
        // an enhanced voice mispronounces everything Apple wrote down, "Wi-Fi" among it.
        let files = (try? FileManager.default.contentsOfDirectory(atPath: entry.directory.path)) ?? []
        let copied = files.filter { $0.contains("userdct") || $0 == "user_rules.txt" }.sorted()
        let short = VoiceStore.missingDictionaries(release: voice.release, locale: voice.locale)
        if short.isEmpty && !copied.isEmpty {
            print("ENHANCED PASS pronunciations: \(copied.joined(separator: ", ")) in the pack")
        } else {
            print("ENHANCED FAIL pronunciations: the pack is missing \(short.joined(separator: ", "))")
        }

        let name = VoiceStore.voiceName(release: voice.release, locale: voice.locale) ?? entry.name
        let suffix = ".\(voice.release.name).\(voice.locale).\(name)"
        EnhancedVoiceManager.refreshSystemVoices()
        var compact: AVSpeechSynthesisVoice?
        var enhanced: AVSpeechSynthesisVoice?
        for _ in 0..<20 {
            let voices = AVSpeechSynthesisVoice.speechVoices()
            compact = voices.first { $0.identifier.hasSuffix(suffix) }
            enhanced = voices.first { $0.identifier.hasSuffix(suffix + ".enhanced") }
            if compact != nil && enhanced != nil { break }
            try? await Task.sleep(for: .milliseconds(500))
        }
        guard let compact, let enhanced else {
            print("ENHANCED FAIL the system does not list both qualities for \(name)")
            return
        }
        print("ENHANCED PASS system lists \(compact.name) and \(enhanced.name)")

        let synthesizer = AVSpeechSynthesizer()
        let line = "This is the enhanced voice, downloaded from Apple."
        let withoutPack = await SelfTest.render(line, voice: compact, with: synthesizer)
        let raisedWithout = await SelfTest.render(line, voice: compact, with: synthesizer, pitch: 1.4)
        let withPack = await SelfTest.render(line, voice: enhanced, with: synthesizer)
        let raised = await SelfTest.render(line, voice: enhanced, with: synthesizer, pitch: 1.4)

        for text in ["Selected.",
                     "This is a longer sentence to test how quickly audio starts playing while the rest of the sentence is being synthesized."] {
            for voice in [compact, enhanced] {
                let result = await SelfTest.render(text, voice: voice, with: synthesizer)
                if result.latency >= 0 {
                    print(String(format: "ENHANCED latency %@: %.0f ms to first audible buffer (%d characters)",
                                 voice.name, result.latency * 1000, text.count))
                } else {
                    print("ENHANCED FAIL latency: no audio from \(voice.name)")
                }
            }
        }

        let ok = withPack.seconds > 0.3 && withPack.peak > 0.05
        print(String(format: "ENHANCED %@ spoke %.2fs of audio, peak %.2f",
                     ok ? "PASS" : "FAIL", withPack.seconds, withPack.peak))
        if withPack.signature != withoutPack.signature {
            print("ENHANCED PASS immediate: the voice speaks from the pack as soon as it is "
                  + "installed, with no reinstall")
        } else {
            print("ENHANCED FAIL immediate: the voice sounds the same with the pack and without")
        }
        // iOS 7's enhanced voices shift pitch themselves; iOS 5's and iOS 6's cannot, so a
        // pitch change is spoken from the compact data and sounds exactly like the compact
        // voice at that pitch.
        let fellBack = raised.signature == raisedWithout.signature
        if voice.release.enhancedTakesPitch {
            print(fellBack
                  ? "ENHANCED FAIL pitch: \(voice.release.label) should shift pitch on the "
                      + "enhanced data, but it fell back to the compact data"
                  : "ENHANCED PASS pitch: \(voice.release.label) shifts pitch on the enhanced "
                      + "data, as its engine does")
        } else {
            print(fellBack
                  ? "ENHANCED PASS pitch: \(voice.release.label) cannot pitch its enhanced data, "
                      + "so a pitch change is spoken from the compact data"
                  : "ENHANCED FAIL pitch: \(voice.release.label) did not fall back to the "
                      + "compact data for a pitch change")
        }
    }

    /// Deletes one downloaded pack.
    private static func remove(_ voice: EnhancedVoice) async {
        guard VoiceStore.installed()
            .contains(where: { $0.release == voice.release && $0.locale == voice.locale }) else {
            print("ENHANCED remove: \(voice.id) is not installed")
            return
        }
        do {
            try VoiceStore.remove(release: voice.release, locale: voice.locale)
            EnhancedVoiceManager.refreshSystemVoices()
        } catch {
            print("ENHANCED FAIL remove: \(error.localizedDescription)")
            return
        }
        if VoiceStore.isInstalled(release: voice.release, locale: voice.locale) {
            print("ENHANCED FAIL the pack for \(voice.id) is still installed")
        } else {
            print("ENHANCED PASS removed \(voice.id); the compact voice remains installed")
            guard let name = VoiceStore.voiceName(release: voice.release, locale: voice.locale) else { return }
            let suffix = ".\(voice.release.name).\(voice.locale).\(name)"
            for _ in 0..<20 {
                let ids = AVSpeechSynthesisVoice.speechVoices().map(\.identifier)
                if ids.contains(where: { $0.hasSuffix(suffix) }),
                   !ids.contains(where: { $0.hasSuffix(suffix + ".enhanced") }) {
                    print("ENHANCED PASS system list removed the enhanced entry and kept the compact entry")
                    return
                }
                try? await Task.sleep(for: .milliseconds(500))
            }
            print("ENHANCED FAIL system voice list did not reflect the removal")

        }
    }

}
