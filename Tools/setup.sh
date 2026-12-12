#!/bin/bash
# Extracts the speech engines + voices from mounted iOS root filesystems, recompiles each
# engine to C, and builds the host test tools.
#
# usage: Tools/setup.sh <iPhone OS 3 root> <iOS 4 root> [iOS 5 root] [iOS 6 root] [iOS 7 root]
#        Tools/setup.sh ~/ios3-latest ~/ios4-latest ~/ios5-latest ~/ios6-latest ~/ios7
#
# Each root is optional except where noted; every one given adds its own engine and voices.
# Each must be the build its generation is pinned to in Tools/recompiler/generations.py --
# the last build of that release, except iOS 7, which is 7.0 -- because the recompiler's
# addresses only describe that one binary. The expected SHA-1 is read from there, so the
# two can never disagree.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
: "${1:?usage: $0 <iPhone OS 3 root> <iOS 4 root> [iOS 5 root] [iOS 6 root] [iOS 7 root]}"
ROOTS=("$@")

# generation | destination under Vendor/
GENERATIONS=(
    "ios3 ios3"
    "ios4 ."
    "ios5 ios5"
    "ios6 ios6"
    "ios7 ios7"
)

# The build each generation is pinned to, straight out of the recompiler's own table.
pinned() {
    python3 -c "import sys; sys.path.insert(0, '$ROOT/Tools/recompiler')
from generations import GENERATIONS
print(GENERATIONS['$1']['$2'])"
}

echo "==> Copying engine binaries and voices into Vendor/"
for i in "${!GENERATIONS[@]}"; do
    read -r gen dest <<< "${GENERATIONS[$i]}"
    src="${ROOTS[$i]-}"
    [[ -n "$src" ]] || { echo "    $gen: not given, skipping"; continue; }
    vs="$src/System/Library/PrivateFrameworks/VoiceServices.framework"
    [[ -f "$vs/Support/voiced" && -d "$vs/TTSResources" ]] || {
        echo "error: $vs doesn't contain voiced + TTSResources" >&2; exit 1; }
    out="$ROOT/Vendor/$dest"
    mkdir -p "$out"
    cp "$vs/Support/voiced" "$out/voiced.bin"
    rsync -a --delete "$vs/TTSResources/" "$out/TTSResources/"
    sha1="$(pinned "$gen" sha1)"
    got="$(shasum "$out/voiced.bin" | cut -d' ' -f1)"
    if [[ "$got" != "$sha1" ]]; then
        echo "error: $gen voiced sha1 is $got, expected $sha1 ($(pinned "$gen" release))." >&2
        echo "       The recompiler's addresses are specific to that build. Either point this" >&2
        echo "       at that build's root filesystem, or re-derive the addresses for the one" >&2
        echo "       you have with Tools/recompiler/retarget.py and update generations.py." >&2
        exit 1
    fi
    echo "    $gen: $(pinned "$gen" release) ok"
done

echo "==> Preparing Python environment (build/venv)"
python3 -m venv "$ROOT/build/venv"
"$ROOT/build/venv/bin/pip" install -q -r "$ROOT/Tools/requirements.txt"

echo "==> Recompiling the ARMv7 engines to C (Engine/generated)"
for entry in "${GENERATIONS[@]}"; do
    read -r gen dest <<< "$entry"
    [[ -f "$ROOT/Vendor/$dest/voiced.bin" ]] || continue
    "$ROOT/build/venv/bin/python" "$ROOT/Tools/recompiler/gen.py" \
        "$gen" "$ROOT/Vendor/$dest/voiced.bin" "$ROOT/Engine/generated/$gen"
done

echo "==> Building host test tools (build/engine-host)"
make -C "$ROOT/Engine" -j"$(sysctl -n hw.ncpu)" >/dev/null
"$ROOT/build/engine-host/cvsay" "$ROOT/Vendor/voiced.bin" "$ROOT/Vendor/TTSResources" en-US \
    "Classic Vocalizer is ready." "$ROOT/build/ready.wav"

echo
echo "Done. Open 'Classic Vocalizer.xcodeproj' and run the Classic Vocalizer scheme."
echo "Optional: verify a generation against the original ARM code with"
echo "    CV_GEN=ios7 build/venv/bin/python Tools/reference/difftest.py"
