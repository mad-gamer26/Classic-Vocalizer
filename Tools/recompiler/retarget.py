"""Re-derives a generation's pinned addresses when its engine build changes.

generations.py pins, per build, a SHA-1, the twelve VE entry points and the four addresses
of the engine's built-in callback tables. Replacing a build with a later one from the same
release invalidates all of them, and the later builds of iPhone OS 3 and iOS 4 are
stripped, so the entry points cannot simply be read back out of a symbol table.

Every address is recovered from the build already pinned, by content, on the same
principle the iPhone OS 3 addresses were originally found with: the compiler emits the
same code across point releases of one engine, so a function can be recognised by its
own bytes and a table by what it points at.

  * An entry point is matched by its prologue, tried at 48 bytes and shortened until it is
    unique. One that was edited in the newer build has no matching prologue at all, and is
    instead predicted from the shift the other eleven agree on and confirmed instruction
    by instruction, ignoring the operands that name an address.
  * A callback table is matched by the identity of the functions it points at, each found
    by the same prologue search, then by looking for those addresses at the old table's
    spacing. Entries that are small shared wrappers have no unique prologue, so a table of
    nothing but those is matched by its own difference vector, or failing that from the
    sibling tables it shares a run of data with.

    retarget.py <generation> <path to the new voiced>

It prints the block to paste into generations.py. Nothing is written: the generated engine
is rebuilt from generations.py afterwards, and Tools/reference/difftest.py is what proves
the result, by running the recompiled C against the real ARM code under Unicorn.
"""
import hashlib
import os
import struct
import sys

import capstone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, HERE)

from generations import API_NAMES, GENERATIONS, api_addresses   # noqa: E402
from image import Image                                        # noqa: E402

# Shortened until unique: 48 bytes is more than enough to tell two functions apart, and 16
# is the least that still is, being eight Thumb instructions.
WINDOWS = (48, 32, 24, 16)
IFACE_KEYS = ('heap', 'crit', 'stream', 'map')
VERIFY_INSNS = 64


def find_all(img, needle, limit=4096):
    hits, start = [], 0
    mem = bytes(img.mem)
    while len(hits) < limit:
        i = mem.find(needle, start)
        if i < 0:
            break
        hits.append(i + img.image_lo)
        start = i + 1
    return hits


def match_function(old, new, va):
    """The new address of the function at `va`, by the longest prologue that is unique."""
    for length in WINDOWS:
        body = old.bytes_at(va & ~1, length)
        if len(body) < length:
            continue
        hits = [h for h in find_all(new, body) if new.is_code(h)]
        if len(hits) == 1:
            return hits[0], length
    return None, None


def disassemble(img, va, count):
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB)
    md.detail = True
    return list(md.disasm(img.bytes_at(va & ~1, count * 4), va & ~1, count))


def same_code(old, new, old_va, new_va):
    """Whether two addresses hold the same instructions, ignoring the addresses named.

    A branch's target and a pc-relative load's operand both move with the function, so the
    operands are compared only for instructions that name neither.
    """
    a, b = disassemble(old, old_va, VERIFY_INSNS), disassemble(new, new_va, VERIFY_INSNS)
    if len(a) != len(b) or not a:
        return 0, max(len(a), len(b))
    agree = 0
    for x, y in zip(a, b):
        if x.mnemonic != y.mnemonic:
            break
        relative = x.mnemonic.startswith(('b', 'cb')) or 'pc' in x.op_str
        if not relative and x.op_str != y.op_str:
            break
        agree += 1
    return agree, len(a)


def common_shift(resolved):
    shifts = {new_va - old_va for old_va, new_va in resolved}
    return shifts.pop() if len(shifts) == 1 else None


def table_length(img, va):
    """How many leading words of a table are pointers to Thumb code."""
    n = 0
    while img.in_image(va + 4 * n, 4):
        w = img.u32(va + 4 * n)
        if not (w & 1) or not img.is_code(w & ~1):
            break
        n += 1
    return n


def data_runs(img, n):
    """Every run of `n` consecutive words, in the data sections, that are all code pointers."""
    run = []
    previous = None
    for addr, word in img.data_words():
        if previous is not None and addr != previous + 4:
            run = []
        previous = addr
        run = run + [(addr, word)] if (word & 1 and img.is_code(word & ~1)) else []
        if len(run) >= n:
            yield run[-n][0], [w for _, w in run[-n:]]


def match_table(old, new, va, report):
    n = table_length(old, va)
    if not n:
        report('no Thumb pointers at 0x%06x' % va)
        return None
    entries = [old.u32(va + 4 * i) for i in range(n)]

    slots = {}
    for i, target in enumerate(entries):
        found, _ = match_function(old, new, target)
        if found is not None:
            slots[i] = found | 1
    candidates = []
    if slots:
        first = min(slots)
        for base in [h - 4 * first for h in find_all(new, struct.pack('<I', slots[first]))]:
            if base % 4 or not any(lo <= base < hi for lo, hi in new.data_ranges):
                continue
            if all(new.in_image(base + 4 * i, 4) and new.u32(base + 4 * i) == w
                   for i, w in slots.items()):
                candidates.append(base)
        report('%d of %d entries matched by prologue, %d candidate%s'
               % (len(slots), n, len(candidates), '' if len(candidates) == 1 else 's'))
        if len(candidates) == 1:
            return candidates[0]

    gaps = [entries[i + 1] - entries[i] for i in range(n - 1)]
    by_gap = [base for base, words in data_runs(new, n)
              if [words[i + 1] - words[i] for i in range(n - 1)] == gaps]
    report('%d candidate%s by difference vector' % (len(by_gap), '' if len(by_gap) == 1 else 's'))
    if len(by_gap) == 1:
        return by_gap[0]
    both = [b for b in by_gap if b in candidates]
    return both[0] if len(both) == 1 else None


def match_by_sibling(old, new, va, resolved, report):
    """A table's new address from the ones already resolved, when they all moved together."""
    shift = common_shift(resolved)
    if shift is None:
        report('the tables already resolved did not move by one common distance')
        return None
    predicted = va + shift
    want, got = table_length(old, va), table_length(new, predicted)
    if want != got:
        report('0x%06x + 0x%x holds %d pointers, not %d' % (va, shift, got, want))
        return None
    report("from the siblings' common shift 0x%x, %d pointers as before" % (shift, got))
    return predicted


def match_by_shift(old, new, va, resolved, report):
    """An entry point's new address from the others, when they all moved by one distance."""
    shift = common_shift(resolved)
    if shift is None:
        report('the entry points already resolved did not move by one common distance')
        return None
    predicted = va + shift
    agree, total = same_code(old, new, va, predicted)
    if not total or agree < total:
        report('0x%06x + 0x%x differs at instruction %d of %d' % (va, shift, agree, total))
        return None
    report('from the others\' common shift 0x%x, %d instructions identical' % (shift, agree))
    return predicted


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    gen, new_path = sys.argv[1], sys.argv[2]
    cfg = GENERATIONS[gen]
    old_path = os.path.join(ROOT, 'Vendor', 'voiced.bin' if gen == 'ios4'
                            else os.path.join(gen, 'voiced.bin'))
    old, new = Image(old_path), Image(new_path)
    sha1 = hashlib.sha1(new.raw).hexdigest()
    print('%s: %s -> %s' % (gen, os.path.relpath(old_path, ROOT), new_path))
    print('  sha1 %s -> %s' % (cfg['sha1'], sha1))

    old_api = api_addresses(gen, old)
    symbol = cfg.get('api_symbol')
    missing = []

    print('  entry points:')
    out_api, pending = {}, []
    for name in API_NAMES:
        if symbol:
            # Still symbolic in this generation: read the new address straight out.
            found = new.symbol(symbol % name)
            if found is not None:
                out_api[name] = found
                print('    %-20s %-28s 0x%06x' % (name, symbol % name, found))
                continue
            print('    %-20s %s absent from the new build' % (name, symbol % name))
        found, length = match_function(old, new, old_api[name])
        if found is None:
            pending.append(name)
            print('    %-20s 0x%06x -> no unique prologue' % (name, old_api[name]))
        else:
            out_api[name] = found
            print('    %-20s 0x%06x -> 0x%06x  (unique on %d bytes)'
                  % (name, old_api[name], found, length))
    for name in pending:
        found = match_by_shift(old, new, old_api[name],
                               [(old_api[n], out_api[n]) for n in out_api],
                               lambda m, n=name: print('    %-20s %s' % (n, m)))
        if found is None:
            missing.append(name)
        else:
            out_api[name] = found
            print('    %-20s 0x%06x -> 0x%06x' % (name, old_api[name], found))

    print('  callback tables:')
    out_iface, pending = {}, []
    for key in IFACE_KEYS:
        va = cfg['iface'][key]
        found = match_table(old, new, va, lambda m, k=key: print('    %-7s %s' % (k, m)))
        if found is None:
            pending.append(key)
        else:
            out_iface[key] = found
            print('    %-7s 0x%06x -> 0x%06x' % (key, va, found))
    for key in pending:
        found = match_by_sibling(old, new, cfg['iface'][key],
                                 [(cfg['iface'][k], out_iface[k]) for k in out_iface],
                                 lambda m, k=key: print('    %-7s %s' % (k, m)))
        if found is None:
            missing.append(key)
        else:
            out_iface[key] = found
            print('    %-7s 0x%06x -> 0x%06x' % (key, cfg['iface'][key], found))

    print()
    if missing:
        print('  unresolved: %s' % ', '.join(missing))
    print('  ----- for generations.py -----')
    print("    'sha1': '%s'," % sha1)
    if not symbol and len(out_api) == len(API_NAMES):
        print("    'api': {" + ', '.join("'%s': 0x%x" % (n, out_api[n]) for n in API_NAMES) + '},')
    print("    'iface': {" + ', '.join("'%s': 0x%x" % (k, out_iface[k])
                                       for k in IFACE_KEYS if k in out_iface) + '},')
    return 1 if missing else 0


if __name__ == '__main__':
    sys.exit(main())
