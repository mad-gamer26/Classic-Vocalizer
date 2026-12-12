import Compression
import Foundation

/// Just enough of the zip format to unpack Apple's voice assets: neither platform offers a
/// zip reader, and these archives are plain stored-or-deflated entries under 4 GB.
nonisolated enum ZipReader {
    enum Failure: LocalizedError {
        case notAZip
        case unsupportedCompression(UInt16)
        case corrupt(String)

        var errorDescription: String? {
            switch self {
            case .notAZip: "The download is not a zip archive."
            case .unsupportedCompression(let method): "The archive uses compression method \(method)."
            case .corrupt(let what): "The archive is damaged (\(what))."
            }
        }
    }

    private struct Entry {
        let name: String
        let method: UInt16
        let compressedSize: Int
        let uncompressedSize: Int
        let crc32: UInt32
        let localHeaderOffset: Int
    }

    /// Unpacks `archive` into `destination`, keeping the entries' relative paths, and returns
    /// the file names it wrote. `keep` decides which entries are wanted.
    ///
    /// Entries are written as they decompress, in chunks, because a voice can hold a file of
    /// a couple of hundred megabytes and a phone will not stand for holding one in memory.
    @discardableResult
    static func extract(_ archive: URL, to destination: URL,
                        keep: (String) -> Bool = { _ in true }) throws -> [String] {
        let data = try Data(contentsOf: archive, options: .mappedIfSafe)
        var written: [String] = []
        for entry in try entries(in: data) where keep(entry.name) {
            if entry.name.hasSuffix("/") { continue }
            let target = destination.appendingPathComponent(entry.name)
            try FileManager.default.createDirectory(at: target.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try write(entry, from: data, to: target)
            written.append(entry.name)
        }
        return written
    }

    private static func write(_ entry: Entry, from data: Data, to target: URL) throws {
        let body = try body(of: entry, in: data)
        FileManager.default.createFile(atPath: target.path, contents: nil)
        let handle = try FileHandle(forWritingTo: target)
        defer { try? handle.close() }

        var crc: UInt32 = 0xFFFF_FFFF
        var total = 0

        func emit(_ chunk: Data) throws {
            try handle.write(contentsOf: chunk)
            crc = crc32(chunk, continuing: crc)
            total += chunk.count
        }

        switch entry.method {
        case 0:
            // Stored: copy it through in pieces.
            var offset = 0
            while offset < body.count {
                let size = min(4 << 20, body.count - offset)
                try emit(body.subdata(in: (body.startIndex + offset)..<(body.startIndex + offset + size)))
                offset += size
            }
        case 8:
            try inflate(body, emit: emit)
        default:
            throw Failure.unsupportedCompression(entry.method)
        }

        guard total == entry.uncompressedSize else {
            throw Failure.corrupt("\(entry.name) is \(total) bytes, expected \(entry.uncompressedSize)")
        }
        guard crc ^ 0xFFFF_FFFF == entry.crc32 else { throw Failure.corrupt("checksum of \(entry.name)") }
    }

    // MARK: - Reading the archive

    private static func entries(in data: Data) throws -> [Entry] {
        // The end-of-central-directory record sits in the last 64 KB, after any comment.
        let signature: [UInt8] = [0x50, 0x4b, 0x05, 0x06]
        let tail = max(0, data.count - 66_000)
        var eocd: Int?
        var i = data.count - 22
        while i >= tail {
            if Array(data[i..<i + 4]) == signature { eocd = i; break }
            i -= 1
        }
        guard let eocd else { throw Failure.notAZip }
        let count = Int(u16(data, eocd + 10))
        var offset = Int(u32(data, eocd + 16))
        var out: [Entry] = []
        for _ in 0..<count {
            guard offset + 46 <= data.count, u32(data, offset) == 0x0201_4b50 else {
                throw Failure.corrupt("central directory")
            }
            let nameLength = Int(u16(data, offset + 28))
            let extraLength = Int(u16(data, offset + 30))
            let commentLength = Int(u16(data, offset + 32))
            let name = String(decoding: data[(offset + 46)..<(offset + 46 + nameLength)])
            out.append(Entry(name: name,
                             method: u16(data, offset + 10),
                             compressedSize: Int(u32(data, offset + 20)),
                             uncompressedSize: Int(u32(data, offset + 24)),
                             crc32: u32(data, offset + 16),
                             localHeaderOffset: Int(u32(data, offset + 42))))
            offset += 46 + nameLength + extraLength + commentLength
        }
        return out
    }

    /// The entry's bytes as stored in the archive, still compressed.
    private static func body(of entry: Entry, in data: Data) throws -> Data {
        let header = entry.localHeaderOffset
        guard header + 30 <= data.count, u32(data, header) == 0x0403_4b50 else {
            throw Failure.corrupt("header of \(entry.name)")
        }
        let start = header + 30 + Int(u16(data, header + 26)) + Int(u16(data, header + 28))
        let end = start + entry.compressedSize
        guard end <= data.count else { throw Failure.corrupt("body of \(entry.name)") }
        return data[start..<end]
    }

    /// Raw DEFLATE, which is what zip stores and what COMPRESSION_ZLIB decodes. The output is
    /// handed over in chunks as it is produced, so nothing large is held in memory.
    private static func inflate(_ input: Data, emit: (Data) throws -> Void) throws {
        var stream = compression_stream(dst_ptr: UnsafeMutablePointer<UInt8>(bitPattern: 1)!, dst_size: 0,
                                       src_ptr: UnsafePointer<UInt8>(bitPattern: 1)!, src_size: 0,
                                       state: nil)
        guard compression_stream_init(&stream, COMPRESSION_STREAM_DECODE, COMPRESSION_ZLIB)
                == COMPRESSION_STATUS_OK else {
            throw Failure.corrupt("decompressor")
        }
        defer { compression_stream_destroy(&stream) }

        let chunkSize = 4 << 20
        var chunk = Data(count: chunkSize)
        var finished = false
        try input.withUnsafeBytes { src in
            stream.src_ptr = src.bindMemory(to: UInt8.self).baseAddress!
            stream.src_size = src.count
            while !finished {
                var produced = 0
                var status = COMPRESSION_STATUS_OK
                chunk.withUnsafeMutableBytes { dst in
                    stream.dst_ptr = dst.bindMemory(to: UInt8.self).baseAddress!
                    stream.dst_size = chunkSize
                    status = compression_stream_process(&stream, Int32(COMPRESSION_STREAM_FINALIZE.rawValue))
                    produced = chunkSize - stream.dst_size
                }
                if status == COMPRESSION_STATUS_ERROR { throw Failure.corrupt("compressed data") }
                if produced > 0 { try emit(chunk.prefix(produced)) }
                if status == COMPRESSION_STATUS_END { finished = true }
                else if produced == 0 { throw Failure.corrupt("decompressor made no progress") }
            }
        }
    }

    // MARK: - Small helpers

    private static func u16(_ d: Data, _ at: Int) -> UInt16 {
        UInt16(d[at]) | UInt16(d[at + 1]) << 8
    }

    private static func u32(_ d: Data, _ at: Int) -> UInt32 {
        UInt32(d[at]) | UInt32(d[at + 1]) << 8 | UInt32(d[at + 2]) << 16 | UInt32(d[at + 3]) << 24
    }

    private static let crcTable: [UInt32] = (0..<256).map { i -> UInt32 in
        var c = UInt32(i)
        for _ in 0..<8 { c = (c & 1) != 0 ? 0xEDB8_8320 ^ (c >> 1) : c >> 1 }
        return c
    }

    /// CRC-32 over successive chunks; the caller conditions the value at both ends.
    static func crc32(_ data: Data, continuing seed: UInt32) -> UInt32 {
        var c = seed
        data.withUnsafeBytes { bytes in
            for byte in bytes.bindMemory(to: UInt8.self) {
                c = crcTable[Int((c ^ UInt32(byte)) & 0xFF)] ^ (c >> 8)
            }
        }
        return c
    }
}

private extension String {
    nonisolated init(decoding bytes: Data) {
        self = String(data: bytes, encoding: .utf8) ?? String(decoding: bytes, as: UTF8.self)
    }
}
