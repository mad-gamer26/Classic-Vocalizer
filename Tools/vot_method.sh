#!/bin/bash
# Finds an Objective-C method in a VoiceOver binary and disassembles it.
#
#   vot_method.sh <vot binary> <selector> [instruction count]
#
# The implementation addresses come from the Mach-O's Objective-C metadata, where the low
# bit is the Thumb flag rather than part of the address. Selector references in these
# binaries are built with movw/movt rather than literal pool loads, so reading the
# disassembly is the only way to see which selector a call site is sending.
set -uo pipefail

binary="${1:?usage: vot_method.sh <vot binary> <selector> [count]}"
selector="${2:?}"
count="${3:-80}"

imp=$(otool -oV "$binary" 2>/dev/null | awk -v sel="$selector" '
    $1 == "name" && $3 == sel { found = 1; next }
    found && $1 == "imp" { print $2; exit }
')

if [[ -z "$imp" ]]; then
    echo "   $selector: not found in $(basename "$binary")" >&2
    exit 1
fi

# Clear the Thumb bit to get the real entry point.
start=$(python3 -c "print(hex(int('$imp', 16) & ~1))")
stop=$(python3 -c "print(hex((int('$imp', 16) & ~1) + $count * 2))")

echo "   $selector at $start (imp $imp)"
xcrun llvm-objdump -d --triple=thumbv7-apple-ios \
    --start-address="$start" --stop-address="$stop" "$binary" 2>/dev/null | tail -n +5
