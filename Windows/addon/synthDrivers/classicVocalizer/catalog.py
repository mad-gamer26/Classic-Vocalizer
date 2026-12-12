# Apple's catalogue of enhanced voices, and installing one.
#
# The catalogue has sat untouched on Apple's servers since 2016 and is plain XML over HTTPS; the
# assets are ordinary zip files whose SHA-1 the catalogue publishes. Each release picks its own
# voices by format version, exactly as the device did.

import hashlib
import os
import plistlib
import shutil
import tempfile
import urllib.request
import zipfile

from . import voices

CATALOG_URL = ("https://mesu.apple.com/assets/com_apple_MobileAsset_VoiceServicesVocalizerVoice/"
               "com_apple_MobileAsset_VoiceServicesVocalizerVoice.xml")
FORMAT_VERSIONS = {info["formatVersion"]: release
                   for release, info in voices.RELEASES.items() if info["formatVersion"]}


class CatalogError(Exception):
    pass


class Pack:
    """One downloadable voice, as the catalogue describes it."""

    def __init__(self, release, locale, url, downloadSize, digest):
        self.release = release
        self.locale = locale
        self.url = url
        self.downloadSize = downloadSize
        self.digest = digest
        self.id = "%s/%s" % (release, locale)

    @property
    def installed(self):
        return os.path.isfile(os.path.join(
            voices.enhancedDirectory(self.release, self.locale), "broker.hdr"))

    @property
    def installedSize(self):
        return voices.packSize(self.release, self.locale)


def fetch(timeout=30):
    """Reads the catalogue and returns the packs, alphabetically by voice name."""
    try:
        with urllib.request.urlopen(CATALOG_URL, timeout=timeout) as response:
            data = response.read()
        catalog = plistlib.loads(data)
    except Exception as e:
        raise CatalogError(str(e))
    packs = []
    for asset in catalog.get("Assets", []):
        release = FORMAT_VERSIONS.get(asset.get("FormatVersion"))
        locale = asset.get("Language")
        if not release or not locale:
            continue
        digest = asset.get("_Measurement")
        base, path = asset.get("__BaseURL", ""), asset.get("__RelativePath", "")
        if not digest or not base or not path:
            continue
        packs.append(Pack(release, locale, base + path,
                          int(asset.get("_DownloadSize") or 0), bytes(digest)))
    packs.sort(key=lambda pack: voices.voiceSortKey(pack.release, pack.locale))
    return packs


def install(pack, onProgress=None, shouldStop=None):
    """Downloads, verifies, unpacks and installs one voice. Returns its size on disk.

    Everything happens in a temporary folder beside the final one, so a cancelled or failed
    download never leaves a half-written voice where the engine might load it.
    """
    target = voices.enhancedDirectory(pack.release, pack.locale)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    staging = tempfile.mkdtemp(prefix="cv-", dir=os.path.dirname(target))
    try:
        archive = os.path.join(staging, "voice.zip")
        _download(pack, archive, onProgress, shouldStop)
        if _digest(archive) != pack.digest:
            raise CatalogError("the download did not match the checksum Apple published")
        if onProgress:
            onProgress(None)                      # None means "unpacking"
        unpacked = os.path.join(staging, "unpacked")
        with zipfile.ZipFile(archive) as z:
            z.extractall(unpacked)
        os.remove(archive)
        source = _voiceFolder(unpacked)
        os.replace(os.path.join(source, "broker.hdr.asset"),
                   os.path.join(source, "broker.hdr"))
        if shouldStop and shouldStop():
            raise CatalogError("cancelled")
        # Publish the broker and dictionaries in the same rename.
        voices.addDictionaries(pack.release, pack.locale, source)
        if os.path.isdir(target) and not voices.removePack(pack.release, pack.locale):
            # Windows will not delete a file that is still open, and moving onto a directory
            # that still exists would nest the new voice inside the old one.
            raise CatalogError("the copy already installed is in use; restart NVDA and try again")
        shutil.move(source, target)
        return voices.packSize(pack.release, pack.locale)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _download(pack, path, onProgress, shouldStop):
    total = pack.downloadSize
    done = 0
    with urllib.request.urlopen(pack.url, timeout=60) as response, open(path, "wb") as out:
        while True:
            if shouldStop and shouldStop():
                raise CatalogError("cancelled")
            chunk = response.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if onProgress and total:
                onProgress(min(1.0, done / total))


def _digest(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.digest()


def _voiceFolder(root):
    """The voice's files sit in a directory of their own, named like "AssetData/en-GB.tmp"."""
    for base, _, files in os.walk(root):
        if "broker.hdr.asset" in files:
            return base
    raise CatalogError("the archive holds no voice")
