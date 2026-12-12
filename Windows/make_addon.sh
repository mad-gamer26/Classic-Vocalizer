#!/usr/bin/env bash
# Assembles the NVDA add-on: the driver, the DLL, the pronunciation rules and the voices.
#
# usage: Windows/make_addon.sh <addon source dir> <dll> <engine data root> <out .nvda-addon>
#
# The engine data root holds one directory per release — ios3 ios4 ios5 ios6 ios7 — each with a
# voiced.bin and a TTSResources folder, which is the layout the driver expects. On Apple
# platforms iOS 4's files sit at the top of Vendor/; here every release looks the same.
set -euo pipefail

SRC="${1:?usage: $0 <addon src> <dll> <engine data root> <out>}"
DLL="${2:?}"
DATA="${3:?}"
OUT="${4:?}"
OUT="$(cd "$(dirname "$OUT")" && pwd)/$(basename "$OUT")"

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
DRIVER="$STAGE/synthDrivers/classicVocalizer"

mkdir -p "$DRIVER" "$STAGE/globalPlugins/classicVocalizer"
cp "$SRC/manifest.ini" "$STAGE/"
cp "$SRC"/synthDrivers/classicVocalizer/*.py "$DRIVER/"
cp "$SRC"/globalPlugins/classicVocalizer/*.py "$STAGE/globalPlugins/classicVocalizer/"
cp "$DLL" "$DRIVER/classicVocalizer.dll"
RULES="$(cd "$(dirname "$0")/.." && pwd)/Engine/rules/classic_rules.txt"
[ -f "$RULES" ] && cp "$RULES" "$DRIVER/"

for release in ios3 ios4 ios5 ios6 ios7; do
    if [[ ! -f "$DATA/$release/voiced.bin" || ! -d "$DATA/$release/TTSResources/common" ]]; then
        echo "Missing engine or voice resources for $release" >&2
        exit 1
    fi
    mkdir -p "$DRIVER/engines/$release"
    cp "$DATA/$release/voiced.bin" "$DRIVER/engines/$release/"
    cp -RL "$DATA/$release/TTSResources" "$DRIVER/engines/$release/"
done

# macOS leaves resource forks in archives; they are not part of the add-on.
find "$STAGE" -name '._*' -delete -o -name '.DS_Store' -delete

rm -f "$OUT"
# Git for Windows has no zip. Python is used instead of .NET because .NET writes backslashes as
# path separators, which the zip format does not allow and Python's own zipfile — the one NVDA
# unpacks add-ons with — does not read back as directories.
if command -v zip > /dev/null; then
    ( cd "$STAGE" && zip -qry "$OUT" . )
else
    "${PYTHON:-$(command -v python3 || command -v python)}" - "$STAGE" "$OUT" <<'PYZIP'
import os, sys, zipfile
stage, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for root, _, files in os.walk(stage):
        for name in sorted(files):
            full = os.path.join(root, name)
            z.write(full, os.path.relpath(full, stage).replace(os.sep, "/"))
PYZIP
fi

echo "==> $OUT"
ls -l "$OUT"
