import SwiftUI

/// Browse and download Apple's enhanced Vocalizer voices, release by release.
///
/// Each row is a single control to a screen reader: its label says what activating it will do
/// ("Download British English, 111 MB", "Stop downloading … 42 percent", "Remove …"), and the
/// button drawn inside the row is hidden from accessibility so it cannot be reached separately.
struct EnhancedVoicesView: View {
    @StateObject private var manager = EnhancedVoiceManager()
    @State private var pendingRemoval: EnhancedVoice?
    @State private var askingToRemove = false
    @State private var askingToRemoveAll = false

    var body: some View {
        List {
            Section {
                Text("These are the enhanced voices Apple offered as downloads for iOS 5, 6 and 7. "
                     + "Each one is fetched from Apple's own servers and checked against the checksum "
                     + "published there. They are large, so pick the ones you want.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                Text("Downloads appear in the system voice list alongside the compact voices. "
                     + "For example, choose Samantha Enhanced (iOS 5) to hear the downloaded voice.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                if manager.installedCount > 0 {
                    LabeledContent("Installed", value: Self.size(manager.installedTotal))
                    Button("Delete all voices", role: .destructive) { askingToRemoveAll = true }
                        .accessibilityLabel("Delete all voices, \(manager.installedCount) "
                                            + "\(manager.installedCount == 1 ? "voice" : "voices"), "
                                            + Self.size(manager.installedTotal))
                }
                // Without an App Group there is nowhere the app and the extension can meet,
                // so say so before anything is downloaded rather than after it fails.
                if let problem = VoiceStore.containerStatus.explanation {
                    Label(problem, systemImage: "exclamationmark.triangle.fill")
                        .foregroundStyle(.orange)
                        .font(.callout)
                }
                if let error = manager.catalogError {
                    Label(error, systemImage: "exclamationmark.triangle")
                        .foregroundStyle(.orange)
                    Button("Try again") { Task { await manager.load() } }
                }
            }

            if manager.isLoading && manager.voices.isEmpty {
                Section { HStack { ProgressView(); Text("Reading Apple's voice catalog…") } }
            }

            ForEach(VoiceRelease.downloadable, id: \.name) { release in
                let voices = manager.voices(of: release)
                if !voices.isEmpty {
                    Section {
                        ForEach(voices) { voice in row(voice) }
                    } header: {
                        HStack {
                            Text("\(release.label) — \(voices.count) voices")
                            Spacer()
                            Button("Download all") { manager.installAll(of: release) }
                                .font(.caption)
                                .buttonStyle(.borderless)
                        }
                    }
                }
            }
        }
        .navigationTitle("Enhanced Voices")
        .task { if manager.voices.isEmpty { await manager.load() } }
        .refreshable { await manager.load() }
        .confirmationDialog("Remove this voice?", isPresented: $askingToRemove,
                            titleVisibility: .visible, presenting: pendingRemoval) { voice in
            Button("Remove \(voice.name)", role: .destructive) {
                manager.remove(voice)
                pendingRemoval = nil
            }
            Button("Cancel", role: .cancel) { pendingRemoval = nil }
        } message: { voice in
            Text(removalWarning(for: voice))
        }
        .confirmationDialog("Delete all voices?", isPresented: $askingToRemoveAll,
                            titleVisibility: .visible) {
            Button("Delete all voices", role: .destructive) { manager.removeAll() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("This deletes every enhanced voice you have downloaded — "
                 + "\(manager.installedCount) in all, \(Self.size(manager.installedTotal)). "
                 + "The compact voices stay installed. You can "
                 + "download any of them again.")
        }
    }

    @ViewBuilder
    private func row(_ voice: EnhancedVoice) -> some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(voice.name)
                Text("\(voice.languageName) — \(detail(of: voice))")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            control(for: voice)
                .accessibilityHidden(true)
        }
        .contentShape(Rectangle())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilityLabel(of: voice))
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { activate(voice) }
    }

    @ViewBuilder
    private func control(for voice: EnhancedVoice) -> some View {
        switch manager.state(of: voice) {
        case .available:
            Button("Get") { manager.install(voice) }
                .buttonStyle(.borderless)
        case .downloading(let fraction):
            HStack(spacing: 8) {
                ProgressView(value: fraction).frame(width: 70)
                Button("Stop") { manager.cancel(voice) }
                    .buttonStyle(.borderless)
            }
        case .unpacking, .removing:
            ProgressView()
        case .installed:
            HStack(spacing: 8) {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
                Button("Remove", role: .destructive) { ask(toRemove: voice) }
                    .buttonStyle(.borderless)
            }
        case .failed:
            Button("Retry") { manager.install(voice) }
                .buttonStyle(.borderless)
        }
    }

    /// What activating the row does, which is also what its accessibility label promises.
    private func activate(_ voice: EnhancedVoice) {
        switch manager.state(of: voice) {
        case .available, .failed: manager.install(voice)
        case .downloading: manager.cancel(voice)
        case .unpacking, .removing: break
        case .installed: ask(toRemove: voice)
        }
    }

    private func ask(toRemove voice: EnhancedVoice) {
        pendingRemoval = voice
        askingToRemove = true
    }

    private func removalWarning(for voice: EnhancedVoice) -> String {
        "This deletes the enhanced \(voice.name) for \(voice.release.label). The compact "
            + "\(voice.name) stays installed."
    }

    /// The voice's name first and its language after it, the way the list reads them.
    private func accessibilityLabel(of voice: EnhancedVoice) -> String {
        let who = "\(voice.name), \(voice.languageName)"
        switch manager.state(of: voice) {
        case .available:
            return "Download \(who), \(Self.size(voice.downloadSize))"
        case .downloading(let fraction):
            return "Stop downloading \(who), \(Int(fraction * 100)) percent of "
                + Self.size(voice.downloadSize)
        case .unpacking:
            return "Unpacking \(who)"
        case .removing:
            return "Removing \(who)"
        case .installed(let bytes):
            return "Remove \(who), \(Self.size(bytes))"
        case .failed(let message):
            return "Download \(who), \(Self.size(voice.downloadSize)). Last attempt failed: \(message)"
        }
    }

    private func detail(of voice: EnhancedVoice) -> String {
        switch manager.state(of: voice) {
        case .available: return Self.size(voice.downloadSize) + " download"
        case .downloading(let fraction): return "Downloading \(Int(fraction * 100))% of \(Self.size(voice.downloadSize))"
        case .unpacking: return "Unpacking…"
        case .removing: return "Removing…"
        case .installed(let bytes): return "Installed, \(Self.size(bytes))"
        case .failed(let message): return message
        }
    }

    private static func size(_ bytes: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
    }
}
