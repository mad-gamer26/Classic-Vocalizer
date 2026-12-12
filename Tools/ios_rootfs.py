#!/usr/bin/env python3
"""Decrypts an iOS restore image's root filesystem so it can be mounted.

Every root filesystem from iPhone OS 1.0 through iOS 9 ships as an Apple encrypted disk
image - the "encrcdsa" format - and the key for each build is public, catalogued per
firmware on The iPhone Wiki. The scheme is simple enough to do here rather than reach for
vfdecrypt: the published 36-byte key is an AES-128 key followed by an HMAC-SHA1 key, the
image is cut into fixed-size blocks, and each block is decrypted with AES-128-CBC under an
initialisation vector derived from its own index.

    ios_rootfs.py decrypt <encrypted.dmg> <key> <output.dmg>
    ios_rootfs.py header  <encrypted.dmg>

The output is a plain HFS+ image that `hdiutil attach` will mount, which is what
Tools/setup.sh expects to find at ~/ios3 and friends.
"""
import hashlib
import hmac
import struct
import sys

from Crypto.Cipher import AES

BLOCK_IV_LENGTH = 16


def read_header(path):
    """The few fields of the v2 header that matter: where the data is and how it is cut.

    Laid out big-endian as: magic[8], version, iv size, five unknowns, uuid[16],
    block size, data size, data offset.
    """
    with open(path, "rb") as f:
        head = f.read(72)
    if len(head) < 72 or head[:8] != b"encrcdsa":
        raise SystemExit("%s is not an Apple encrypted disk image" % path)
    version, = struct.unpack_from(">I", head, 8)
    if version != 2:
        raise SystemExit("%s is encrypted image version %d; only 2 is handled" % (path, version))
    block_size, = struct.unpack_from(">I", head, 52)
    data_size, = struct.unpack_from(">Q", head, 56)
    data_offset, = struct.unpack_from(">Q", head, 64)
    return block_size, data_size, data_offset


def decrypt(path, key_hex, out_path):
    key = bytes.fromhex(key_hex.strip())
    if len(key) != 36:
        raise SystemExit("the key should be 72 hex characters (36 bytes), got %d bytes" % len(key))
    aes_key, hmac_key = key[:16], key[16:]

    block_size, data_size, data_offset = read_header(path)
    print("    block size %d, payload %d bytes at offset %d" % (block_size, data_size, data_offset))

    written = 0
    index = 0
    report_every = max(1, (data_size // block_size) // 20)
    with open(path, "rb") as src, open(out_path, "wb") as dst:
        src.seek(data_offset)
        while written < data_size:
            chunk = src.read(block_size)
            if not chunk:
                break
            # The initialisation vector for a block is derived from its index alone, which
            # is what lets any block be decrypted without reading the ones before it.
            iv = hmac.new(hmac_key, struct.pack(">I", index), hashlib.sha1).digest()[:BLOCK_IV_LENGTH]
            plain = AES.new(aes_key, AES.MODE_CBC, iv).decrypt(chunk)
            remaining = data_size - written
            if len(plain) > remaining:
                plain = plain[:remaining]
            dst.write(plain)
            written += len(plain)
            index += 1
            if index % report_every == 0:
                print("      %3d%%" % (100 * written // data_size), flush=True)

    # Check the result is a filesystem image rather than noise, so a wrong key is reported
    # here instead of as a mount failure later. Some of these root filesystems decrypt to a
    # raw HFS+ volume, which carries its signature 1024 bytes in; others decrypt to a
    # compressed disk image, which is recognised by the "koly" trailer at the very end.
    with open(out_path, "rb") as f:
        f.seek(1024)
        volume = f.read(2)
        f.seek(-512, 2)
        trailer = f.read(4)
    if volume in (b"H+", b"HX"):
        kind = "raw %s volume" % volume.decode()
    elif trailer == b"koly":
        kind = "compressed disk image"
    else:
        raise SystemExit("decrypted to neither a volume nor a disk image, so the key is wrong")
    print("    wrote %s (%.0f MB), %s" % (out_path, written / 1e6, kind))


def main():
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    command = sys.argv[1]
    if command == "header":
        block_size, data_size, data_offset = read_header(sys.argv[2])
        print("    block size %d, payload %d bytes at offset %d" % (block_size, data_size, data_offset))
    elif command == "decrypt":
        if len(sys.argv) != 5:
            raise SystemExit("usage: ios_rootfs.py decrypt <encrypted.dmg> <key> <output.dmg>")
        decrypt(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
