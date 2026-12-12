#!/usr/bin/env python3
"""Mirrors Apple's enhanced Vocalizer voice assets so they survive the catalog going away.

The catalog has been untouched on Apple's servers since 2016 and nothing else distributes
these files, so a local copy is the only insurance. Each asset is saved exactly as served,
verified against the SHA-1 the catalog publishes, and skipped if it is already here and good.

usage: Tools/mirror_enhanced.py [destination]   (default Vendor/enhanced)
"""
import hashlib, json, os, plistlib, sys, time, urllib.request

CATALOG = ("https://mesu.apple.com/assets/com_apple_MobileAsset_VoiceServicesVocalizerVoice/"
           "com_apple_MobileAsset_VoiceServicesVocalizerVoice.xml")
RELEASES = {"3": "ios5", "4": "ios6", "5": "ios7"}


def sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 << 20), b""):
            h.update(chunk)
    return h.digest()


def fetch(url, path):
    tmp = path + ".part"
    with urllib.request.urlopen(url) as r, open(tmp, "wb") as f:
        while chunk := r.read(4 << 20):
            f.write(chunk)
    os.replace(tmp, path)


def main():
    dest = sys.argv[1] if len(sys.argv) > 1 else "Vendor/enhanced"
    os.makedirs(dest, exist_ok=True)
    catalog = os.path.join(dest, "catalog.xml")
    fetch(CATALOG, catalog)
    assets = [a for a in plistlib.load(open(catalog, "rb"))["Assets"]
              if a.get("FormatVersion") in RELEASES]
    total = sum(a["_DownloadSize"] for a in assets)
    print(f"MIRROR catalog: {len(assets)} assets, {total/1e9:.2f} GB", flush=True)

    manifest, done, kept, bytes_got = [], 0, 0, 0
    start = time.time()
    for a in sorted(assets, key=lambda x: (x["FormatVersion"], x["Language"])):
        release = RELEASES[a["FormatVersion"]]
        folder = os.path.join(dest, release)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, a["Language"] + ".zip")
        want = a["_Measurement"]
        if os.path.exists(path) and sha1(path) == want:
            kept += 1
        else:
            fetch(a["__BaseURL"] + a["__RelativePath"], path)
            got = sha1(path)
            if got != want:
                print(f"MIRROR FAIL {release}/{a['Language']}: checksum mismatch", flush=True)
                os.remove(path)
                continue
            bytes_got += os.path.getsize(path)
        done += 1
        manifest.append({"release": release, "formatVersion": a["FormatVersion"],
                         "language": a["Language"], "file": f"{release}/{a['Language']}.zip",
                         "downloadSize": a["_DownloadSize"],
                         "unarchivedSize": a.get("_UnarchivedSize"),
                         "sha1": want.hex(), "masteredVersion": a.get("_MasteredVersion", ""),
                         "url": a["__BaseURL"] + a["__RelativePath"]})
        print(f"MIRROR {done}/{len(assets)} {release}/{a['Language']} "
              f"{a['_DownloadSize']/1e6:.0f} MB ok", flush=True)

    with open(os.path.join(dest, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1, sort_keys=True)
    on_disk = sum(os.path.getsize(os.path.join(dest, m["file"])) for m in manifest)
    print(f"MIRROR DONE {len(manifest)}/{len(assets)} verified, {on_disk/1e9:.2f} GB on disk, "
          f"{kept} already had, {bytes_got/1e9:.2f} GB fetched, {time.time()-start:.0f}s",
          flush=True)


if __name__ == "__main__":
    main()
