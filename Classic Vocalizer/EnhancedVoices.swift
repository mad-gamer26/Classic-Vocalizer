import AVFoundation
import Combine
import CryptoKit
import Foundation
import os

/// One enhanced ("premium") voice as Apple's asset catalog lists it.
nonisolated struct EnhancedVoice: Identifiable, Sendable, Hashable {
    let release: VoiceRelease
    /// Locale as the catalog spells it, e.g. "en-GB".
    let locale: String
    let downloadSize: Int64
    let installedSize: Int64
    let url: URL
    /// SHA-1 the catalog gives for the download.
    let digest: Data
    let masteredVersion: String

    var id: String { "\(release.name)/\(locale)" }

    /// The language's name in the reader's own language, e.g. "British English".
    var languageName: String {
        Locale.current.localizedString(forIdentifier: locale) ?? locale
    }

    /// The voice this download provides, e.g. "Daniel". One per release and language.
    var name: String {
        VoiceStore.voiceName(release: release, locale: locale) ?? languageName
    }
}

/// Reads Apple's catalog of enhanced Vocalizer voices.
///
/// Every release queries the same catalog and picks its own voices by format version — the
/// same thing `vsassetd` did on the device (see the README).
nonisolated enum EnhancedVoiceCatalog {
    static let url = URL(string: "https://mesu.apple.com/assets/"
                         + "com_apple_MobileAsset_VoiceServicesVocalizerVoice/"
                         + "com_apple_MobileAsset_VoiceServicesVocalizerVoice.xml")!

    enum Failure: LocalizedError {
        case badResponse(Int)
        case unreadable

        var errorDescription: String? {
            switch self {
            case .badResponse(let code): "Apple's voice catalog answered with HTTP \(code)."
            case .unreadable: "Apple's voice catalog could not be read."
            }
        }
    }

    @concurrent static func fetch() async throws -> [EnhancedVoice] {
        var request = URLRequest(url: url)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        let (data, response) = try await URLSession.shared.data(for: request)
        if let http = response as? HTTPURLResponse, http.statusCode != 200 {
            throw Failure.badResponse(http.statusCode)
        }
        guard let plist = try PropertyListSerialization.propertyList(from: data, format: nil)
                as? [String: Any],
              let assets = plist["Assets"] as? [[String: Any]] else {
            throw Failure.unreadable
        }
        let byFormat = Dictionary(uniqueKeysWithValues: VoiceRelease.downloadable.map { ($0.formatVersion!, $0) })
        return assets.compactMap { entry in
            guard let version = entry["FormatVersion"] as? String, let release = byFormat[version],
                  let locale = entry["Language"] as? String,
                  let base = entry["__BaseURL"] as? String, let path = entry["__RelativePath"] as? String,
                  let url = URL(string: base + path),
                  let digest = entry["_Measurement"] as? Data else { return nil }
            return EnhancedVoice(release: release,
                                 locale: locale,
                                 downloadSize: (entry["_DownloadSize"] as? NSNumber)?.int64Value ?? 0,
                                 installedSize: (entry["_UnarchivedSize"] as? NSNumber)?.int64Value ?? 0,
                                 url: url,
                                 digest: digest,
                                 masteredVersion: entry["_MasteredVersion"] as? String ?? "")
        }
        // By voice name, the way the rows read, with the language only breaking ties.
        .sorted {
            ($0.release.name, $0.name.localizedLowercase, $0.languageName)
                < ($1.release.name, $1.name.localizedLowercase, $1.languageName)
        }
    }
}

/// Downloads enhanced voices into the shared container and keeps the UI informed.
@MainActor
final class EnhancedVoiceManager: ObservableObject {
    enum State: Equatable {
        case available
        case downloading(Double)      // 0...1
        case unpacking
        case removing
        case installed(Int64)         // bytes on disk
        case failed(String)
    }

    @Published private(set) var voices: [EnhancedVoice] = []
    @Published private(set) var states: [String: State] = [:]
    @Published private(set) var catalogError: String?
    @Published private(set) var isLoading = false

    private var tasks: [String: Task<Void, Never>] = [:]
    private var removal: Task<Void, Never>?
    private var removingAll = false

    var installedTotal: Int64 {
        states.values.reduce(0) { total, state in
            if case .installed(let bytes) = state { return total + bytes }
            return total
        }
    }

    func voices(of release: VoiceRelease) -> [EnhancedVoice] {
        voices.filter { $0.release == release }
    }

    func state(of voice: EnhancedVoice) -> State {
        states[voice.id] ?? .available
    }

    /// How many packs are on disk, which is what "Delete all packs" would remove.
    var installedCount: Int {
        states.values.reduce(0) { count, state in
            if case .installed = state { return count + 1 }
            return count
        }
    }

    /// Deletes all downloaded voices.
    func removeAll() {
        guard removal == nil else { return }
        removingAll = true
        let downloads = Array(tasks.values)
        downloads.forEach { $0.cancel() }
        states = states.mapValues { _ in .removing }
        removal = Task {
            for download in downloads { await download.value }
            do {
                try await Task.detached(priority: .userInitiated) { try VoiceStore.removeAll() }.value
                states = [:]
                Self.refreshSystemVoices()
            } catch {
                catalogError = error.localizedDescription
                let remaining = await Task.detached(priority: .utility) { VoiceStore.installed() }.value
                states = Dictionary(uniqueKeysWithValues: remaining.map {
                    ("\($0.release.name)/\($0.locale)", .installed($0.sizeInBytes))
                })
            }
            removingAll = false
            removal = nil
        }
    }

    /// Reads the catalog, then marks whatever is already on disk as installed.
    func load() async {
        isLoading = true
        defer { isLoading = false }
        let installed = await Task.detached(priority: .utility) { VoiceStore.installed() }.value
        var snapshot = states
        for pack in installed {
            let id = "\(pack.release.name)/\(pack.locale)"
            if snapshot[id] == nil { snapshot[id] = .installed(pack.sizeInBytes) }
        }
        states = snapshot
        do {
            voices = try await EnhancedVoiceCatalog.fetch()
            catalogError = nil
        } catch {
            catalogError = error.localizedDescription
        }
    }

    func install(_ voice: EnhancedVoice) {
        guard removal == nil, tasks[voice.id] == nil else { return }
        states[voice.id] = .downloading(0)
        tasks[voice.id] = Task { [weak self] in
            do {
                let bytes = try await Self.download(voice) { progress in
                    Task { @MainActor [weak self] in
                        if case .downloading = self?.state(of: voice) { self?.states[voice.id] = .downloading(progress) }
                    }
                } unpacking: {
                    Task { @MainActor [weak self] in
                        if case .downloading = self?.state(of: voice) { self?.states[voice.id] = .unpacking }
                    }
                }
                await MainActor.run {
                    if self?.removingAll == false {
                        self?.states[voice.id] = .installed(bytes)
                        Self.refreshSystemVoices()
                    }
                    self?.tasks[voice.id] = nil
                }
            } catch {
                await MainActor.run {
                    if self?.removingAll == false {
                        self?.states[voice.id] = Task.isCancelled ? .available : .failed(error.localizedDescription)
                    }
                    self?.tasks[voice.id] = nil
                }
            }
        }
    }

    func cancel(_ voice: EnhancedVoice) {
        tasks[voice.id]?.cancel()
    }

    func remove(_ voice: EnhancedVoice) {
        guard removal == nil else { return }
        states[voice.id] = .removing
        removal = Task {
            do {
                try await Task.detached(priority: .userInitiated) {
                    try VoiceStore.remove(release: voice.release, locale: voice.locale)
                }.value
                states[voice.id] = .available
                Self.refreshSystemVoices()
            } catch {
                states[voice.id] = .failed(error.localizedDescription)
            }
            removal = nil
        }
    }

    func installAll(of release: VoiceRelease) {
        for voice in voices(of: release) where state(of: voice) == .available {
            install(voice)
        }
    }

    static let voicesDidChange = Notification.Name("ClassicVocalizer.voicesDidChange")

    private static var registrationTask: Task<Void, Never>?
    private static var registrationPending = false

    static func refreshSystemVoices() {
        registrationPending = true
        guard registrationTask == nil else { return }
        registrationTask = Task {
            while registrationPending {
                registrationPending = false
                await updateProvider()
                if #unavailable(iOS 17.0, macOS 14.0) {
                    NotificationCenter.default.post(name: voicesDidChange, object: nil)
                }
            }
            registrationTask = nil
        }
    }

    @concurrent nonisolated private static func updateProvider() async {
        AVSpeechSynthesisProviderVoice.updateSpeechVoices()
    }

    // MARK: - The work

    enum InstallFailure: LocalizedError {
        case noContainer
        case digestMismatch
        case noVoiceInArchive

        var errorDescription: String? {
            switch self {
            case .noContainer:
                VoiceStore.containerStatus.explanation ?? "The shared voice folder is unavailable."
            case .digestMismatch: "The download did not match the checksum Apple published."
            case .noVoiceInArchive: "The download did not contain a voice."
            }
        }
    }

    /// SHA-1 of a file, read in chunks so a large voice never sits in memory.
    nonisolated private static func digest(of file: URL) throws -> Data {
        let handle = try FileHandle(forReadingFrom: file)
        defer { try? handle.close() }
        var hasher = Insecure.SHA1()
        while let chunk = try handle.read(upToCount: 4 << 20), !chunk.isEmpty {
            hasher.update(data: chunk)
        }
        return Data(hasher.finalize())
    }

    /// Downloads, verifies, unpacks and installs one voice; returns its size on disk.
    /// Everything happens inside the shared container so the final move is a rename.
    @concurrent nonisolated static func download(_ voice: EnhancedVoice,
                         progress: @escaping (Double) -> Void,
                         unpacking: @escaping () -> Void) async throws -> Int64 {
        guard let root = VoiceStore.root(creating: true) else { throw InstallFailure.noContainer }
        let staging = root.appendingPathComponent(".staging/\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: staging, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: staging) }

        // URLSession streams the download to a file of its own; it is then moved into the
        // staging folder, hashed from disk and checked against the catalog.
        let archive = staging.appendingPathComponent("voice.zip")
        try await DownloadJob(expected: voice.downloadSize, progress: progress)
            .run(voice.url, to: archive)
        try Task.checkCancellation()
        guard try digest(of: archive) == voice.digest else { throw InstallFailure.digestMismatch }

        unpacking()
        let unpacked = staging.appendingPathComponent("unpacked", isDirectory: true)
        try ZipReader.extract(archive, to: unpacked)
        try? FileManager.default.removeItem(at: archive)

        // The voice's files sit in a directory of their own, named like "AssetData/en-GB.tmp".
        guard let header = FileManager.default.enumerator(at: unpacked, includingPropertiesForKeys: nil)?
            .compactMap({ $0 as? URL })
            .first(where: { $0.lastPathComponent == "broker.hdr.asset" }) else {
            throw InstallFailure.noVoiceInArchive
        }
        let voiceDirectory = header.deletingLastPathComponent()
        try FileManager.default.moveItem(at: header,
                                        to: voiceDirectory.appendingPathComponent("broker.hdr"))

        guard let target = VoiceStore.directory(release: voice.release, locale: voice.locale) else {
            throw InstallFailure.noContainer
        }
        try FileManager.default.createDirectory(at: target.deletingLastPathComponent(),
                                                withIntermediateDirectories: true)
        try Task.checkCancellation()
        if FileManager.default.fileExists(atPath: target.path) {
            try FileManager.default.removeItem(at: target)
        }
        try FileManager.default.moveItem(at: voiceDirectory, to: target)
        // The pack holds the voice alone; its pronunciations come from the compact voice.
        VoiceStore.addDictionaries(release: voice.release, locale: voice.locale)
        return VoiceStore.size(of: target)
    }
}

/// Runs one download, reporting progress, and hands back the file it wrote.
nonisolated private final class DownloadJob: NSObject, URLSessionDownloadDelegate, @unchecked Sendable {
    private let expected: Int64
    private let progress: (Double) -> Void
    private var continuation: CheckedContinuation<Void, Error>?
    private let cancellation = OSAllocatedUnfairLock(initialState: (session: URLSession?.none, cancelled: false))
    private var destination: URL?
    private var lastReportedPercent = 0

    init(expected: Int64, progress: @escaping (Double) -> Void) {
        self.expected = expected
        self.progress = progress
    }

    func run(_ url: URL, to file: URL) async throws {
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, Error>) in
                continuation = c
                destination = file
                let session = URLSession(configuration: .default, delegate: self, delegateQueue: nil)
                let started = cancellation.withLock { state in
                    guard !state.cancelled else { return false }
                    state.session = session
                    session.downloadTask(with: url).resume()
                    return true
                }
                if !started {
                    continuation = nil
                    session.invalidateAndCancel()
                    c.resume(throwing: CancellationError())
                }
            }
        } onCancel: {
            let session = cancellation.withLock { state in
                state.cancelled = true
                return state.session
            }
            session?.invalidateAndCancel()
        }
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask,
                    didWriteData bytesWritten: Int64, totalBytesWritten written: Int64,
                    totalBytesExpectedToWrite expectedToWrite: Int64) {
        let total = expectedToWrite > 0 ? expectedToWrite : expected
        guard total > 0 else { return }
        let percent = Int(min(1, Double(written) / Double(total)) * 100)
        guard percent > lastReportedPercent else { return }
        lastReportedPercent = percent
        progress(Double(percent) / 100)
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask,
                    didFinishDownloadingTo location: URL) {
        defer { continuation = nil }
        if let http = downloadTask.response as? HTTPURLResponse, http.statusCode != 200 {
            continuation?.resume(throwing: EnhancedVoiceCatalog.Failure.badResponse(http.statusCode))
            return
        }
        guard let destination else { return }
        do {
            try? FileManager.default.removeItem(at: destination)
            // The session's file and the container are on the same volume, so this is a rename;
            // a copy covers the case where they are not.
            do { try FileManager.default.moveItem(at: location, to: destination) }
            catch { try FileManager.default.copyItem(at: location, to: destination) }
            progress(1)
            continuation?.resume()
        } catch {
            continuation?.resume(throwing: error)
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        session.finishTasksAndInvalidate()
        cancellation.withLock { $0.session = nil }
        if let error, continuation != nil {
            continuation?.resume(throwing: error)
            continuation = nil
        }
    }
}

/// Speaks or renders one utterance and waits for it to end, so the extension is loaded.
