import AVFoundation
import Combine
import SwiftUI

struct ContentView: View {
    @StateObject private var speech = SpeechController()
    @State private var text = ""
    @State private var rate: Float = AVSpeechUtteranceDefaultSpeechRate
    @State private var showingEnhanced = false

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                controls
                Divider()
                voiceList
            }
            .navigationTitle("Classic Vocalizer")
            .toolbar {
                Button {
                    showingEnhanced = true
                } label: {
                    Label("Enhanced voices", systemImage: "arrow.down.circle")
                }
            }
            .navigationDestination(isPresented: $showingEnhanced) { EnhancedVoicesView() }
        }
        .onAppear { speech.reload() }
        .onReceive(speech.voiceListChanges) { _ in speech.reload() }
    }

    /// Everything that is not a voice lives above the list, so the list is only voices.
    private var controls: some View {
        VStack(alignment: .leading, spacing: 10) {
            TextField("Type something to speak, or choose a voice for a sample", text: $text, axis: .vertical)
                .lineLimit(1...4)
                .textFieldStyle(.roundedBorder)
            HStack {
                Text("Rate")
                Slider(value: $rate, in: AVSpeechUtteranceMinimumSpeechRate...AVSpeechUtteranceMaximumSpeechRate)
                    .accessibilityLabel("Speech rate")
                if speech.isSpeaking {
                    Button(role: .destructive) { speech.stop() } label: {
                        Label("Stop", systemImage: "stop.fill")
                    }
                }
            }
        }
        .padding()
    }

    @ViewBuilder
    private var voiceList: some View {
        if speech.isLoadingVoices {
            ProgressView("Loading voices…")
                .frame(maxHeight: .infinity)
        } else if speech.groups.isEmpty {
            VStack(spacing: 8) {
                Label("Voices not registered yet", systemImage: "waveform.badge.exclamationmark")
                    .font(.headline)
                Text("Classic Vocalizer voices will appear here when the system registers them.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
            }
            .padding()
            .frame(maxHeight: .infinity)
        } else {
            List {
                ForEach(speech.groups, id: \.release) { group in
                    Section {
                        ForEach(group.voices, id: \.identifier) { voice in
                            voiceRow(voice)
                        }
                    } header: {
                        Text("\(group.release) — \(group.voices.count) voices")
                    } footer: {
                        if group.release == speech.groups.last?.release { Text(Self.setupHint) }
                    }
                }
            }
        }
    }

    private func voiceRow(_ voice: AVSpeechSynthesisVoice) -> some View {
        Button {
            let sample = Samples.greeting(for: voice.language, name: Self.shortName(voice))
            speech.speak(text.isEmpty ? sample : text, voice: voice, rate: rate)
        } label: {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(Self.shortName(voice))
                    Text(Self.languageName(voice))
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                if speech.speakingVoice == voice.identifier {
                    Image(systemName: "speaker.wave.2.fill")
                        .foregroundStyle(.tint)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private static func languageName(_ voice: AVSpeechSynthesisVoice) -> String {
        Locale.current.localizedString(forIdentifier: voice.language) ?? voice.language
    }

    /// The system's name carries the release, as in "Samantha (iOS 5)", and the list is
    /// already grouped by release, so a row shows the voice's name on its own.
    private static func shortName(_ voice: AVSpeechSynthesisVoice) -> String {
        guard voice.name.hasSuffix(")"), let open = voice.name.lastIndex(of: "(") else { return voice.name }
        return String(voice.name[..<open]).trimmingCharacters(in: .whitespaces)
    }

    private static var setupHint: String {
        #if os(macOS)
        "To use a voice system-wide, choose it in System Settings › Accessibility › Spoken Content › System Voice, or in VoiceOver Utility › Speech."
        #else
        "To use a voice with VoiceOver, go to Settings › Accessibility › VoiceOver › Speech › Voice, choose the language, then pick a voice marked (iOS 4) through (iOS 7). Spoken Content voices are in Settings › Accessibility › Spoken Content › Voices."
        #endif
    }
}

/// The voices of one release, as shown in its own section.
struct VoiceGroup: Sendable {
    let release: String
    let voices: [AVSpeechSynthesisVoice]
}

@MainActor
final class SpeechController: NSObject, ObservableObject, AVSpeechSynthesizerDelegate {
    @Published private(set) var isLoadingVoices = true
    private var voiceIDs: [String] = []
    private var reloadTask: Task<Void, Never>?
    private var reloadPending = false
    @Published private(set) var groups: [VoiceGroup] = []
    @Published private(set) var speakingVoice: String?
    var isSpeaking: Bool { speakingVoice != nil }
    private let synthesizer = AVSpeechSynthesizer()

    override init() {
        super.init()
        synthesizer.delegate = self
    }

    var voiceListChanges: AnyPublisher<Notification, Never> {
        let name: Notification.Name
        if #available(iOS 17.0, macOS 14.0, *) {
            name = AVSpeechSynthesizer.availableVoicesDidChangeNotification
        } else {
            name = EnhancedVoiceManager.voicesDidChange
        }
        return NotificationCenter.default.publisher(for: name)
            .receive(on: DispatchQueue.main)
            .eraseToAnyPublisher()
    }

    func reload() {
        reloadPending = true
        guard reloadTask == nil else { return }
        reloadTask = Task { [weak self] in
            while let self, self.reloadPending {
                self.reloadPending = false
                let groups = await Self.loadGroups()
                let ids = groups.flatMap { $0.voices.map(\.identifier) }
                if ids != self.voiceIDs {
                    self.voiceIDs = ids
                    self.groups = groups
                }
                if self.isLoadingVoices { self.isLoadingVoices = false }
            }
            self?.reloadTask = nil
        }
    }

    @concurrent nonisolated private static func loadGroups() async -> [VoiceGroup] {
        let releases = [("ios3", "iPhone OS 3"), ("ios4", "iOS 4"),
                        ("ios5", "iOS 5"), ("ios6", "iOS 6"), ("ios7", "iOS 7")]
        let voices = AVSpeechSynthesisVoice.speechVoices()
            .filter { $0.identifier.contains("com.matthewdovi.Classic-Vocalizer.voice.") }
            .sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
        return releases.compactMap { tag, title in
            let voices = voices.filter { $0.identifier.contains(".\(tag).") }
            return voices.isEmpty ? nil : VoiceGroup(release: title, voices: voices)
        }
    }

    func speak(_ text: String, voice: AVSpeechSynthesisVoice, rate: Float) {
        synthesizer.stopSpeaking(at: .immediate)
        let utterance = AVSpeechUtterance(string: text)
        utterance.voice = voice
        utterance.rate = rate
        speakingVoice = voice.identifier
        synthesizer.speak(utterance)
    }

    func stop() {
        synthesizer.stopSpeaking(at: .immediate)
        speakingVoice = nil
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        Task { @MainActor in self.speakingVoice = nil }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        Task { @MainActor in self.speakingVoice = nil }
    }
}
