#!/usr/bin/env bash
# Builds the recompiled engines into a single Windows DLL, for the NVDA add-on to load.
#
# Runs under Git for Windows' bash with the mingw-w64 toolchain on PATH. Nothing here is used
# by the iOS or macOS build: the Windows-only shims live in Engine/win32 and are force-included,
# so the shared engine sources compile unchanged.
#
# usage: Windows/build_dll.sh <engine dir> <out dir> [generation ...]
set -euo pipefail

ENGINE="${1:?usage: $0 <engine dir> <out dir> [generation ...]}"
OUT="${2:?usage: $0 <engine dir> <out dir> [generation ...]}"
shift 2
GENERATIONS=("$@")
[[ ${#GENERATIONS[@]} -gt 0 ]] || GENERATIONS=(ios3 ios4 ios5 ios6 ios7)

CC="${CC:-gcc}"
JOBS="${JOBS:-$(nproc)}"
CFLAGS=(-O2 -std=gnu11 -w -ffp-contract=off -fno-strict-aliasing
        "-I$ENGINE/runtime" "-I$ENGINE/include" "-I$ENGINE/generated" "-I$ENGINE/win32"
        -include cv_win32.h)

mkdir -p "$OUT/obj"
list="$OUT/sources.txt"
: > "$list"
for f in "$ENGINE"/runtime/*.c "$ENGINE"/win32/*.c; do echo "$f" >> "$list"; done
for gen in "${GENERATIONS[@]}"; do
    for f in "$ENGINE/generated/$gen"/guest_*.c; do
        # macOS archives leave ._ resource forks behind; they are not source.
        [[ "$(basename "$f")" == ._* ]] && continue
        echo "$f" >> "$list"
    done
done
count=$(wc -l < "$list")
echo "==> compiling $count files for ${GENERATIONS[*]} with $JOBS jobs"

compile_one() {
    src="$1"; out="$2"; shift 2
    obj="$out/obj/$(echo "$src" | sed 's|[/\\:]|_|g').o"
    "$CC" "${CFLAGS[@]}" -c "$src" -o "$obj"
}
export -f compile_one
export CC OUT
export CFLAGS_STR="${CFLAGS[*]}"

# A file is recompiled when its object is missing or older than the source or either shim.
newest_shim=$(ls -t "$ENGINE"/win32/cv_win32.h "$ENGINE"/win32/sys/mman.h 2>/dev/null | head -1)
< "$list" xargs -P "$JOBS" -I{} bash -c '
    src="{}"
    obj="'"$OUT"'/obj/$(echo "$src" | sed "s|[/\\\\:]|_|g").o"
    if [ -f "$obj" ] && [ "$obj" -nt "$src" ] && [ "$obj" -nt "'"$newest_shim"'" ]; then exit 0; fi
    exec '"$CC"' '"${CFLAGS[*]}"' -c "$src" -o "$obj"
'

echo "==> linking classicVocalizer.dll"
# Statically linked so the add-on ships one file and does not depend on the build machine.
"$CC" -shared -o "$OUT/classicVocalizer.dll" "$OUT"/obj/*.o \
    -static -static-libgcc -lwinpthread -Wl,--export-all-symbols -Wl,--out-implib,"$OUT/libclassicVocalizer.a"
ls -l "$OUT/classicVocalizer.dll"
