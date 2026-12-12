# Voice identities and on-disk resources for Classic Vocalizer.

import os
from locale import strxfrm
import shutil
from collections import OrderedDict

HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLED = os.path.join(HERE, "engines")
RULES = os.path.join(HERE, "classic_rules.txt")

# Oldest first, with the format version Apple's asset catalogue uses for that release's
# enhanced voices. iPhone OS 3 and iOS 4 never had downloads.
RELEASES = OrderedDict((
    ("ios3", {"label": "iPhone OS 3", "formatVersion": None, "enhancedTakesPitch": False}),
    ("ios4", {"label": "iOS 4", "formatVersion": None, "enhancedTakesPitch": False}),
    ("ios5", {"label": "iOS 5", "formatVersion": "3", "enhancedTakesPitch": False}),
    ("ios6", {"label": "iOS 6", "formatVersion": "4", "enhancedTakesPitch": False}),
    ("ios7", {"label": "iOS 7", "formatVersion": "5", "enhancedTakesPitch": True}),
))

# Folder names whose language tag differs from the tag current systems use.
LANGUAGE_OVERRIDES = {"no-NO": "nb-NO"}


def storageRoot():
    """Where downloads live: NVDA's own user folder, not the add-on's, so that updating or
    reinstalling the add-on never throws away gigabytes of voices."""
    try:
        import globalVars
        base = globalVars.appArgs.configPath
    except Exception:
        base = os.path.join(os.environ.get("APPDATA", HERE), "nvda")
    return os.path.join(base, "classicVocalizer", "voices")


def enhancedDirectory(release, locale):
    return os.path.join(storageRoot(), release, locale)


def compactDirectory(release, locale):
    return os.path.join(BUNDLED, release, "TTSResources", locale)


def enginePath(release):
    return os.path.join(BUNDLED, release, "voiced.bin")


def commonDirectory(release):
    return os.path.join(BUNDLED, release, "TTSResources", "common")


def brokerTag(header, name):
    """First <name>value</name> in a broker header; they are small XML fragments."""
    opening, closing = "<%s>" % name, "</%s>" % name
    start = header.find(opening)
    if start < 0:
        return None
    start += len(opening)
    end = header.find(closing, start)
    return header[start:end] if end > start else None


def _readHeader(directory):
    try:
        with open(os.path.join(directory, "broker.hdr"), "r", encoding="latin-1") as f:
            return f.read()
    except OSError:
        return None


def voiceName(release, locale):
    header = _readHeader(compactDirectory(release, locale))
    return brokerTag(header, "voice") if header else None


def voiceSortKey(release, locale, name=None):
    name = name or voiceName(release, locale) or locale
    return strxfrm(name.casefold()), release, locale


class Voice:
    """One entry in the list NVDA shows."""

    def __init__(self, release, locale, name, enhanced=False):
        self.release = release
        self.locale = locale
        self.name = name
        self.compactId = "%s/%s" % (release, locale)
        self.enhanced = enhanced
        self.id = self.compactId + "/enhanced" if enhanced else self.compactId
        self.label = RELEASES[release]["label"]
        quality = " Enhanced" if enhanced else ""
        self.displayName = "%s%s (%s)" % (name, quality, self.label)
        self.language = LANGUAGE_OVERRIDES.get(locale, locale).replace("-", "_")

    @property
    def hasEnhanced(self):
        return os.path.isfile(os.path.join(enhancedDirectory(self.release, self.locale),
                                           "broker.hdr"))

    def directory(self, enhanced):
        """The data to speak from. Enhanced when it is there and wanted, compact otherwise."""
        if enhanced and self.hasEnhanced:
            return enhancedDirectory(self.release, self.locale)
        return compactDirectory(self.release, self.locale)

    def wantsEnhanced(self, pitchIsNormal):
        """iOS 5's and iOS 6's enhanced voices cannot be pitched — their engines answer a pitch
        change with "not supported" and carry on at the voice's own pitch — so anything but the
        natural pitch is spoken from the compact data, which can be pitched. iOS 7's enhanced
        voices shift pitch themselves and keep it."""
        if not self.enhanced or not self.hasEnhanced:
            return False
        return pitchIsNormal or RELEASES[self.release]["enhancedTakesPitch"]

    def key(self, enhanced):
        return "%s/%s" % (self.compactId, "enhanced" if enhanced else "compact")


def discover():
    """Every voice the add-on carries, oldest release first."""
    found = OrderedDict()
    for release in RELEASES:
        root = os.path.join(BUNDLED, release, "TTSResources")
        if not os.path.isdir(root):
            continue
        for locale in sorted(os.listdir(root)):
            if "-" not in locale:
                continue
            name = voiceName(release, locale)
            if name:
                voice = Voice(release, locale, name)
                found[voice.id] = voice
    return found


# ------------------------------------------------------------------ dictionaries

def _isDictionary(name):
    return name == "user_rules.txt" or "userdct" in name


def missingDictionaries(release, locale, pack=None):
    """What the compact voice has and the downloaded pack has not.

    Apple's enhanced packs carry the voice alone: the user dictionary — where entries like
    "Wi-Fi" live — and the rewrite rules ship only with the compact voices, although the
    enhanced broker header asks for the dictionary just the same. Without them an enhanced
    voice falls back to letter-to-sound and mispronounces everything Apple wrote down. What a
    pack owes is measured against its own release, because Apple wrote rewrite rules for some
    languages only.
    """
    pack = pack or enhancedDirectory(release, locale)
    compact = compactDirectory(release, locale)
    if not os.path.isdir(pack) or not os.path.isdir(compact):
        return []
    return [n for n in os.listdir(compact)
            if _isDictionary(n) and not os.path.isfile(os.path.join(pack, n))]


def addDictionaries(release, locale, pack=None):
    """Copies the compact voice's dictionary and rules into a pack; answers how many it added."""
    compact = compactDirectory(release, locale)
    pack = pack or enhancedDirectory(release, locale)
    added = 0
    for name in missingDictionaries(release, locale, pack):
        try:
            shutil.copy2(os.path.join(compact, name), os.path.join(pack, name))
            added += 1
        except OSError:
            continue
    return added


def addMissingDictionaries():
    """Repairs every pack on disk. Run at start-up, so a pack installed by an older version —
    or one whose copy was interrupted — is put right before anything speaks."""
    added = 0
    for release, locale in installed():
        added += addDictionaries(release, locale)
    return added


# ---------------------------------------------------------------- what is installed

def installed():
    """(release, locale) for every downloaded pack."""
    out = []
    root = storageRoot()
    for release in RELEASES:
        directory = os.path.join(root, release)
        if not os.path.isdir(directory):
            continue
        for locale in sorted(os.listdir(directory)):
            if os.path.isfile(os.path.join(directory, locale, "broker.hdr")):
                out.append((release, locale))
    return out


def packSize(release, locale):
    total = 0
    for root, _, files in os.walk(enhancedDirectory(release, locale)):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def removePack(release, locale):
    """Deletes a pack. Answers whether every file went: Windows will not delete a file that is
    still open, so a caller that has not released the engine first may leave some behind."""
    directory = enhancedDirectory(release, locale)
    shutil.rmtree(directory, ignore_errors=True)
    parent = os.path.join(storageRoot(), release)
    try:
        if not os.listdir(parent):
            os.rmdir(parent)
    except OSError:
        pass
    return not os.path.exists(directory)
