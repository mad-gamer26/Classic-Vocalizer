import Foundation
import Security
import os

/// One of the releases whose engine and voices this project carries.
nonisolated struct VoiceRelease: Sendable, Hashable {
    /// Engine generation name: "ios4" ... "ios7".
    let name: String
    /// How it is shown to people, e.g. "iOS 5".
    let label: String
    /// Folder inside the extension bundle holding that release's `voiced.bin` and
    /// `TTSResources`; iOS 4's sit at the top level.
    let directory: String?
    /// The voice-data format its engine reads, which is also how Apple's asset catalog
    /// tells the enhanced voices of one release from another. iOS 4 had no downloads.
    let formatVersion: String?
    /// Whether this release's enhanced voices can be spoken at a pitch of their own choosing.
    /// iOS 5's and iOS 6's cannot: the engine answers a pitch change with NUAN_E_NOTSUPPORTED
    /// and speaks at the voice's natural pitch. iOS 7's lifted that and shift pitch properly.
    let enhancedTakesPitch: Bool

    static let all: [VoiceRelease] = [
        VoiceRelease(name: "ios3", label: "iPhone OS 3", directory: "ios3", formatVersion: nil,
                     enhancedTakesPitch: false),
        VoiceRelease(name: "ios4", label: "iOS 4", directory: nil, formatVersion: nil,
                     enhancedTakesPitch: false),
        VoiceRelease(name: "ios5", label: "iOS 5", directory: "ios5", formatVersion: "3",
                     enhancedTakesPitch: false),
        VoiceRelease(name: "ios6", label: "iOS 6", directory: "ios6", formatVersion: "4",
                     enhancedTakesPitch: false),
        VoiceRelease(name: "ios7", label: "iOS 7", directory: "ios7", formatVersion: "5",
                     enhancedTakesPitch: true),
    ]

    static func named(_ name: String) -> VoiceRelease? { all.first { $0.name == name } }

    /// The releases whose enhanced voices can be downloaded.
    static var downloadable: [VoiceRelease] { all.filter { $0.formatVersion != nil } }
}

/// An enhanced voice that has been downloaded and unpacked into the shared container.
struct InstalledVoice: Sendable, Hashable {
    let release: VoiceRelease
    /// Locale folder name as Apple's catalog spells it, e.g. "en-GB".
    let locale: String
    /// Voice name read from the voice's own broker header, e.g. "Daniel".
    let name: String
    let directory: URL
    let sizeInBytes: Int64
}

/// Where downloaded voices live, and how both the app and the extension find them.
///
/// The app writes into an App Group container and the extension only reads from it, so a
/// voice downloaded once is visible to the speech system without copying it again.
nonisolated enum VoiceStore {
    /// Honor the signing account's App Group, including identifiers rewritten during sideloading.
    static let groupIdentifiers: [String] = {
        let signed = entitledGroups
        if !signed.isEmpty { return signed }
        #if os(iOS)
        return ["group.com.matthewdovi.Classic-Vocalizer"]
        #else
        return []
        #endif
    }()

    /// The first shared container available to this signed process.
    static let container: URL? = {
        for id in groupIdentifiers {
            if let url = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: id) {
                return url
            }
        }
        return nil
    }()

    /// Why the shared container is or is not there. The app and the extension can only pass
    /// voices between them through an App Group, so when that is missing nothing else works,
    /// and the reason is worth telling apart: a copy of the app re-signed without the
    /// entitlement — which is what sideloading tools do when the signing account cannot create
    /// App Groups — looks the same from the outside as a provisioning problem.
    enum ContainerStatus {
        case ready(URL)
        /// Signed without `com.apple.security.application-groups`.
        case notEntitled
        /// Entitled, but the system handed back no container for any of the groups.
        case noContainer(entitled: [String])

        var explanation: String? {
            switch self {
            case .ready:
                return nil
            case .notEntitled:
                return "This copy of the app was signed without the App Group entitlement, so "
                    + "the app and the voice extension have no folder in common and downloaded "
                    + "voices cannot reach the speech system. Re-signing tools drop that "
                    + "entitlement when the signing account cannot create App Groups. Install a "
                    + "build signed by an account that can, and the downloads will work."
            case .noContainer(let entitled):
                return "The app is entitled to \(entitled.joined(separator: ", ")) but the "
                    + "system gave it no folder for it, so there is nowhere both the app and "
                    + "the voice extension can read. Reinstalling the app usually restores it."
            }
        }
    }

    /// The app groups this copy of the app is actually signed for.
    static var entitledGroups: [String] {
        #if os(macOS)
        guard let task = SecTaskCreateFromSelf(nil),
              let value = SecTaskCopyValueForEntitlement(
                task, "com.apple.security.application-groups" as CFString, nil)
        else { return [] }
        return (value as? [String]) ?? []
        #else
        // iOS does not offer SecTask to Swift, so the embedded provisioning profile answers
        // instead — and it is the thing a re-signing tool rewrites. The profile is a CMS blob
        // with its plist in the clear, so the plist is lifted out by its delimiters.
        guard let url = Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision"),
              let raw = try? Data(contentsOf: url),
              let start = raw.range(of: Data("<?xml".utf8)),
              let end = raw.range(of: Data("</plist>".utf8), in: start.upperBound..<raw.endIndex),
              let profile = try? PropertyListSerialization.propertyList(
                from: raw[start.lowerBound..<end.upperBound], format: nil) as? [String: Any],
              let entitlements = profile["Entitlements"] as? [String: Any]
        else { return [] }
        return entitlements["com.apple.security.application-groups"] as? [String] ?? []
        #endif
    }

    static var containerStatus: ContainerStatus {
        if let url = container { return .ready(url) }
        let entitled = entitledGroups
        return entitled.isEmpty ? .notEntitled : .noContainer(entitled: entitled)
    }

    /// `<container>/Voices`, created on demand.
    static func root(creating: Bool = false) -> URL? {
        guard let container else { return nil }
        let url = container.appendingPathComponent("Voices", isDirectory: true)
        if creating {
            try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        }
        return url
    }

    /// Where one voice's files go: `<container>/Voices/<release>/<locale>`.
    static func directory(release: VoiceRelease, locale: String) -> URL? {
        root()?.appendingPathComponent(release.name, isDirectory: true)
            .appendingPathComponent(locale, isDirectory: true)
    }

    static func isInstalled(release: VoiceRelease, locale: String) -> Bool {
        guard let dir = directory(release: release, locale: locale) else { return false }
        return FileManager.default.fileExists(atPath: dir.appendingPathComponent("broker.hdr").path)
    }

    /// Every downloaded voice, newest releases last. A directory only counts when it holds a
    /// usable `broker.hdr`, so a half-finished install is ignored.
    static func installed() -> [InstalledVoice] {
        guard let root = root() else { return [] }
        var out: [InstalledVoice] = []
        for release in VoiceRelease.all {
            let releaseDir = root.appendingPathComponent(release.name, isDirectory: true)
            let locales = (try? FileManager.default.contentsOfDirectory(atPath: releaseDir.path)) ?? []
            for locale in locales.sorted() {
                let dir = releaseDir.appendingPathComponent(locale, isDirectory: true)
                guard let header = try? String(contentsOf: dir.appendingPathComponent("broker.hdr"),
                                               encoding: .isoLatin1),
                      let name = brokerTag("voice", in: header) else { continue }
                out.append(InstalledVoice(release: release, locale: locale, name: name,
                                          directory: dir, sizeInBytes: size(of: dir)))
            }
        }
        return out
    }

    /// The voices one downloaded pack provides: a pack covers one language of one release, and
    /// holds a voice for each broker header inside it.
    static func installedVoices(release: VoiceRelease, locale: String) -> [String] {
        guard let dir = directory(release: release, locale: locale),
              let files = try? FileManager.default.contentsOfDirectory(atPath: dir.path) else { return [] }
        return files.filter { $0 == "broker.hdr" || $0.hasSuffix(".broker.hdr") }.compactMap { file in
            guard let header = try? String(contentsOf: dir.appendingPathComponent(file), encoding: .isoLatin1)
            else { return nil }
            return brokerTag("voice", in: header)
        }
    }

    /// Deletes a whole pack, so every voice it provided goes with it.
    static func remove(release: VoiceRelease, locale: String) throws {
        guard let dir = directory(release: release, locale: locale) else { return }
        try FileManager.default.removeItem(at: dir)
    }

    static func size(of directory: URL) -> Int64 {
        let keys: [URLResourceKey] = [.fileSizeKey]
        guard let files = try? FileManager.default.contentsOfDirectory(at: directory,
                                                                      includingPropertiesForKeys: keys)
        else { return 0 }
        return files.reduce(0) { $0 + Int64((try? $1.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0) }
    }

    /// Deletes every installed pack, leaving the container empty.
    static func removeAll() throws {
        guard let root = root(), FileManager.default.fileExists(atPath: root.path) else { return }
        try FileManager.default.removeItem(at: root)
    }

    // MARK: - Pronunciation dictionaries

    /// Apple's enhanced packs carry the voice alone: the front-end files that hold its
    /// pronunciations — the user dictionary (`userdct_enu.dat`, where "Wi-Fi" and "Mac OS X"
    /// live) and the rewrite rules (`user_rules.txt`) — ship only with the compact voices. The
    /// enhanced `broker.hdr` still asks for the dictionary by broker string, exactly as the
    /// compact one does, so without them an enhanced voice falls back to letter-to-sound and
    /// mispronounces every word Apple wrote down. On the device one set of these files served
    /// both qualities of a language; here each pack is given its own copy of its release's.
    private static func isDictionary(_ name: String) -> Bool {
        name == "user_rules.txt" || name.contains("userdct")
    }

    /// The bundle holding the compact voices. Inside the extension that is the main bundle;
    /// the app reaches it through its own PlugIns folder.
    private static let resourcesBundle: Bundle = {
        if let plugIns = Bundle.main.builtInPlugInsURL,
           let names = try? FileManager.default.contentsOfDirectory(atPath: plugIns.path),
           let appex = names.first(where: { $0.hasSuffix(".appex") }),
           let bundle = Bundle(url: plugIns.appendingPathComponent(appex)) {
            return bundle
        }
        return .main
    }()

    /// Where a release's bundled compact voice for one language lives.
    static func compactDirectory(release: VoiceRelease, locale: String) -> URL? {
        guard let base = resourcesBundle.resourceURL else { return nil }
        let root = release.directory.map { base.appendingPathComponent($0) } ?? base
        let dir = root.appendingPathComponent("TTSResources").appendingPathComponent(locale)
        return FileManager.default.fileExists(atPath: dir.path) ? dir : nil
    }

    /// The pronunciation files the compact voice has and the installed pack has not. Apple
    /// wrote rewrite rules for some languages only, so what a pack owes is measured against its
    /// own release rather than against a fixed list.
    static func missingDictionaries(release: VoiceRelease, locale: String) -> [String] {
        guard let pack = directory(release: release, locale: locale),
              FileManager.default.fileExists(atPath: pack.path),
              let compact = compactDirectory(release: release, locale: locale),
              let names = try? FileManager.default.contentsOfDirectory(atPath: compact.path)
        else { return [] }
        return names.filter {
            isDictionary($0) && !FileManager.default.fileExists(atPath: pack.appendingPathComponent($0).path)
        }
    }

    /// The voice's own name, as its broker header gives it — "Alva" for Swedish on iOS 6.
    /// Each release has exactly one voice per language, so the name identifies it. Read from
    /// the bundled compact voice, which is always present, and kept because the app asks for
    /// all of them whenever the downloads screen is drawn.
    private static let names = OSAllocatedUnfairLock<[String: String]>(initialState: [:])

    static func voiceName(release: VoiceRelease, locale: String) -> String? {
        let key = "\(release.name)/\(locale)"
        if let known = names.withLock({ $0[key] }) { return known }
        guard let dir = compactDirectory(release: release, locale: locale),
              let header = try? String(contentsOf: dir.appendingPathComponent("broker.hdr"),
                                       encoding: .isoLatin1),
              let name = brokerTag("voice", in: header) else { return nil }
        names.withLock { $0[key] = name }
        return name
    }

    /// Copies the compact voice's dictionary and rules into an installed pack, skipping what
    /// is already there, and answers how many files it added.
    @discardableResult
    static func addDictionaries(release: VoiceRelease, locale: String) -> Int {
        guard let pack = directory(release: release, locale: locale),
              let compact = compactDirectory(release: release, locale: locale) else { return 0 }
        var added = 0
        for name in missingDictionaries(release: release, locale: locale) {
            do {
                try FileManager.default.copyItem(at: compact.appendingPathComponent(name),
                                                 to: pack.appendingPathComponent(name))
                added += 1
            } catch {
                continue
            }
        }
        return added
    }

    /// Does the same for every pack already on disk, so a pack installed by an earlier version
    /// — or one whose copy was interrupted — is put right. The app runs this at every launch,
    /// because on iOS the extension is given the shared container read-only.
    @discardableResult
    static func addMissingDictionaries() -> Int {
        installed().reduce(0) { $0 + addDictionaries(release: $1.release, locale: $1.locale) }
    }

    /// First `<name>value</name>` in a broker header (they are small XML fragments).
    static func brokerTag(_ name: String, in text: String) -> String? {
        guard let open = text.range(of: "<\(name)>"),
              let close = text.range(of: "</\(name)>", range: open.upperBound..<text.endIndex) else { return nil }
        let value = text[open.upperBound..<close.lowerBound].trimmingCharacters(in: .whitespacesAndNewlines)
        return value.isEmpty ? nil : value
    }
}
