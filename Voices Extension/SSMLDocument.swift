import Foundation

/// Plain text plus prosody, flattened from the SSML that the system hands to speech
/// synthesis providers (VoiceOver, Spoken Content and AVSpeechSynthesizer all use SSML).
struct SSMLDocument {
    struct Prosody: Equatable {
        /// Speed multiplier (1 = normal).
        var rate = 1.0
        /// Pitch multiplier (1 = normal).
        var pitch = 1.0
        /// Linear gain (1 = normal).
        var volume = 1.0
    }

    enum Piece {
        /// Text to speak. `offset` is its UTF-16 offset in `text`, which marker ranges refer to.
        /// `endsSentence` is set for text closed by an SSML `<s>`/`<p>` boundary (VoiceOver sends
        /// each part of an element, e.g. "General" and "Button", as its own `<s>`).
        case speech(String, offset: Int, Prosody, endsSentence: Bool)
        case pause(seconds: Double)
    }

    private(set) var text = ""
    private(set) var pieces: [Piece] = []

    init(ssml: String) {
        let parser = Parser()
        self = parser.parse(ssml) ? parser.document : SSMLDocument(plainText: Self.stripTags(ssml))
    }

    init(plainText: String) {
        append(plainText, Prosody())
    }

    fileprivate mutating func append(_ string: String, _ prosody: Prosody) {
        guard !string.isEmpty else { return }
        let offset = text.utf16.count
        text += string
        if case .speech(let previous, let start, let p, false)? = pieces.last, p == prosody {
            pieces[pieces.count - 1] = .speech(previous + string, offset: start, p, endsSentence: false)
        } else {
            pieces.append(.speech(string, offset: offset, prosody, endsSentence: false))
        }
    }

    /// Adds a space unless the text already ends in whitespace (or nothing has been said yet).
    fileprivate mutating func appendSeparator(_ prosody: Prosody) {
        guard let last = text.last, !last.isWhitespace else { return }
        if case .speech(_, _, _, true)? = pieces.last { return }   // a new utterance follows anyway
        append(" ", prosody)
    }

    /// Closes the current sentence so following text starts a new one.
    fileprivate mutating func endSentence() {
        guard case .speech(let text, let start, let p, false)? = pieces.last else { return }
        pieces[pieces.count - 1] = .speech(text, offset: start, p, endsSentence: true)
    }

    fileprivate mutating func appendPause(_ seconds: Double) {
        guard seconds > 0 else { return }
        pieces.append(.pause(seconds: min(seconds, 10)))
    }

    private static func stripTags(_ s: String) -> String {
        s.replacingOccurrences(of: "<[^>]+>", with: " ", options: .regularExpression)
    }

    // MARK: - Parsing

    private final class Parser: NSObject, XMLParserDelegate {
        var document = SSMLDocument(plainText: "")
        private var prosodyStack = [Prosody()]
        /// Elements whose text content is replaced (sub) or dropped.
        private var skipDepth = 0
        private var spellDepth = 0

        func parse(_ ssml: String) -> Bool {
            let trimmed = ssml.trimmingCharacters(in: .whitespacesAndNewlines)
            guard trimmed.hasPrefix("<"), let data = trimmed.data(using: .utf8) else { return false }
            let parser = XMLParser(data: data)
            parser.delegate = self
            return parser.parse()
        }

        func parser(_ parser: XMLParser, didStartElement name: String, namespaceURI: String?,
                    qualifiedName: String?, attributes: [String: String] = [:]) {
            var current = prosodyStack.last ?? Prosody()
            switch name.lowercased() {
            case "prosody":
                if let r = attributes["rate"] { current.rate *= Self.rate(r) }
                if let p = attributes["pitch"] { current.pitch *= Self.pitch(p) }
                if let v = attributes["volume"] { current.volume *= Self.volume(v) }
            case "break":
                // Every break ends the current utterance (VoiceOver closes most requests with
                // <break time="0.0ms"/>), so the next part is spoken as its own utterance.
                // Breaks up to half a second (the system's default "medium" break is 325 ms) are just
                // that; longer explicit breaks add the time beyond the natural pause as silence.
                if attributes["strength"]?.lowercased() != "none" {
                    document.endSentence()
                    let seconds = Self.breakSeconds(attributes)
                    if seconds > 0.5 { document.appendPause(seconds - Self.sentencePause) }
                }
            case "sub":
                if let alias = attributes["alias"], skipDepth == 0 {
                    document.append(alias, current)
                }
                skipDepth += 1
            case "say-as":
                if let how = attributes["interpret-as"]?.lowercased(),
                   how == "characters" || how == "spell-out" || how == "letters" {
                    spellDepth += 1
                }
            case "emphasis":
                current.rate *= 0.9
                current.volume *= 1.2
            case "p", "s", "paragraph", "sentence":
                // Each part is its own utterance (iPhone VoiceOver wraps each part in <s>).
                document.endSentence()
            case "voice":
                // macOS VoiceOver wraps each part in <voice name=""> with nothing between them
                // ("Log Out Matthew", "ellipsis"); on the Mac the parts are separated by a space only.
                document.appendSeparator(current)
            default:
                break
            }
            prosodyStack.append(current)
        }

        func parser(_ parser: XMLParser, didEndElement name: String, namespaceURI: String?, qualifiedName: String?) {
            prosodyStack.removeLast()
            switch name.lowercased() {
            case "sub":
                skipDepth -= 1
            case "say-as":
                spellDepth = max(0, spellDepth - 1)
            case "s", "sentence":
                document.endSentence()
            case "p", "paragraph":
                document.endSentence()
                document.appendPause(0.3)
            default:
                break
            }
        }

        func parser(_ parser: XMLParser, foundCharacters string: String) {
            guard skipDepth == 0 else { return }
            let text = spellDepth > 0 ? string.map(String.init).joined(separator: " ") : string
            document.append(text, prosodyStack.last ?? Prosody())
        }

        // MARK: attribute values

        private static func number(_ s: String, suffix: String) -> Double? {
            guard s.hasSuffix(suffix) else { return nil }
            return Double(s.dropLast(suffix.count).trimmingCharacters(in: .whitespaces))
        }

        static func rate(_ raw: String) -> Double {
            let s = raw.trimmingCharacters(in: .whitespaces).lowercased()
            switch s {
            case "x-slow": return 0.5
            case "slow": return 0.75
            case "medium", "default": return 1
            case "fast": return 1.5
            case "x-fast": return 2
            default: break
            }
            if let p = number(s, suffix: "%") {
                return (s.hasPrefix("+") || s.hasPrefix("-")) ? max(0.1, 1 + p / 100) : max(0.1, p / 100)
            }
            return Double(s).map { max(0.1, $0) } ?? 1
        }

        static func pitch(_ raw: String) -> Double {
            let s = raw.trimmingCharacters(in: .whitespaces).lowercased()
            switch s {
            case "x-low": return 0.7
            case "low": return 0.85
            case "medium", "default": return 1
            case "high": return 1.15
            case "x-high": return 1.3
            default: break
            }
            if let st = number(s, suffix: "st") { return pow(2, st / 12) }
            if let hz = number(s, suffix: "hz") {
                return (s.hasPrefix("+") || s.hasPrefix("-")) ? max(0.25, 1 + hz / 170) : max(0.25, hz / 170)
            }
            if let p = number(s, suffix: "%") {
                return (s.hasPrefix("+") || s.hasPrefix("-")) ? max(0.25, 1 + p / 100) : max(0.25, p / 100)
            }
            return Double(s).map { max(0.25, $0) } ?? 1
        }

        static func volume(_ raw: String) -> Double {
            let s = raw.trimmingCharacters(in: .whitespaces).lowercased()
            switch s {
            case "silent": return 0
            case "x-soft": return 0.25
            case "soft": return 0.5
            case "medium", "default": return 1
            case "loud": return 1.4
            case "x-loud": return 1.8
            default: break
            }
            if let db = number(s, suffix: "db") { return pow(10, db / 20) }
            if let p = number(s, suffix: "%") {
                return (s.hasPrefix("+") || s.hasPrefix("-")) ? max(0, 1 + p / 100) : max(0, p / 100)
            }
            if let v = Double(s) { return (s.hasPrefix("+") || s.hasPrefix("-")) ? max(0, 1 + v / 100) : max(0, v / 100) }
            return 1
        }

        /// Silence the engine leaves between two sentences at normal rate (measured: 284 ms).
        static let sentencePause = 0.28

        static func breakSeconds(_ attributes: [String: String]) -> Double {
            if let t = attributes["time"]?.trimmingCharacters(in: .whitespaces).lowercased() {
                if let ms = number(t, suffix: "ms") { return ms / 1000 }
                if let sec = number(t, suffix: "s") { return sec }
            }
            switch attributes["strength"]?.lowercased() {
            case "none", "x-weak": return 0
            case "weak": return 0.1
            case "strong": return 0.5
            case "x-strong": return 1
            default: return 0.25
            }
        }
    }
}
