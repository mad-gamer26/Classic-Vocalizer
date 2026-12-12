"""Recursive-descent code discovery for the Thumb-2 engine code in voiced.

Produces a set of guest functions, each a set of decoded instructions reachable
from its entry via intra-procedural control flow. Calls, tail calls and code
pointers found in literal pools/data become new function entries.
"""
import capstone
from capstone.arm import *

from image import Image

NORETURN_IMPORTS = {'_abort', '_exit', '___assert_rtn', '_longjmp', '___stack_chk_fail'}

# VE API for iOS 4's voiced (identified from VoiceServices' VSVocalizer.c call sites).
# Later engines export the same entry points under their own symbol names; see generations.py.
API = {
    've_ttsInitialize': 0xc851c,
    've_ttsUnInitialize': 0xc7e24,
    've_ttsOpen': 0xc7ff4,
    've_ttsClose': 0xc7700,
    've_ttsSetOutDevice': 0xc72b4,
    've_ttsSetParamList': 0xc9890,
    've_ttsGetParamList': 0xc8eac,
    've_ttsProcessText2Speech': 0xc963c,
    've_ttsResourceLoad': 0xc9760,
    've_ttsGetLanguageList': 0xc73e0,
    've_ttsGetVoiceList': 0xc8c10,
    've_ttsStop': 0xc75fc,
}


class Decoder:
    def __init__(self, img):
        self.img = img
        self.md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB)
        self.md.detail = True
        self.cache = {}        # addr -> CsInsn
        self.bad = set()       # addresses that failed to decode

    def run(self, addr):
        """Decode a straight-line run starting at addr (keeps IT context within the run).

        The instructions an `it` governs are re-decoded and overwrite anything cached for
        them: a run that started inside the block would have decoded them unconditionally,
        and the conditional form is the real one.
        """
        if addr in self.cache:
            return
        code = self.img.bytes_at(addr, 0x800)
        last = addr
        it_left = 0
        for ins in self.md.disasm(code, addr):
            if ins.address != addr and ins.address in self.cache and it_left == 0:
                return
            self.cache[ins.address] = ins
            if it_left:
                it_left -= 1
            if ins.id == ARM_INS_IT:
                it_left = len(ins.mnemonic) - 1     # "it" 1, "itt"/"ite" 2, ... up to 4
            last = ins.address + ins.size
            if is_terminator(ins, self.img):
                return
        if last - addr < 0x7f0:
            self.bad.add(last)

    def get(self, addr):
        if addr not in self.cache:
            self.run(addr)
        return self.cache.get(addr)


def is_branch_to_imm(ins):
    return ins.id in (ARM_INS_B, ARM_INS_CBZ, ARM_INS_CBNZ)


def is_return(ins):
    """bx lr / pop {pc} / ldr pc, [sp], #4 / mov pc, lr (the switch idiom is checked first)."""
    if ins.id == ARM_INS_BX:
        return ins.operands[0].reg == ARM_REG_LR
    if ins.id in (ARM_INS_POP,):
        return any(o.reg == ARM_REG_PC for o in ins.operands)
    if ins.id == ARM_INS_LDR:
        return ins.operands[0].reg == ARM_REG_PC and ins.operands[1].mem.base == ARM_REG_SP
    if ins.id == ARM_INS_MOV:
        return ins.operands[0].reg == ARM_REG_PC and ins.operands[1].type == ARM_OP_REG and ins.operands[1].reg == ARM_REG_LR
    if ins.id in (ARM_INS_LDM,):
        return ins.operands[0].reg == ARM_REG_SP and any(o.reg == ARM_REG_PC for o in ins.operands[1:])
    return False


def writes_pc(ins):
    if ins.id in (ARM_INS_POP, ARM_INS_LDM, ARM_INS_LDR, ARM_INS_MOV, ARM_INS_ADD, ARM_INS_LDMDB):
        for op in ins.operands:
            if op.type == ARM_OP_REG and op.reg == ARM_REG_PC and op.access & capstone.CS_AC_WRITE:
                return True
        if ins.id in (ARM_INS_POP, ARM_INS_LDM, ARM_INS_LDMDB):
            return any(op.type == ARM_OP_REG and op.reg == ARM_REG_PC for op in ins.operands[1 if ins.id != ARM_INS_POP else 0:])
        if ins.id in (ARM_INS_LDR, ARM_INS_MOV, ARM_INS_ADD):
            return ins.operands[0].type == ARM_OP_REG and ins.operands[0].reg == ARM_REG_PC
    return False


def call_target(ins):
    if ins.id in (ARM_INS_BL, ARM_INS_BLX) and ins.operands[0].type == ARM_OP_IMM:
        return ins.operands[0].imm
    return None


def is_terminator(ins, img):
    """True if control never falls through to the next instruction."""
    uncond = ins.cc in (ARM_CC_AL, ARM_CC_INVALID)
    if ins.id in (ARM_INS_UDF, ARM_INS_BKPT):
        return True
    if ins.id in (ARM_INS_TBB, ARM_INS_TBH):
        return True
    if not uncond:
        return False
    if ins.id == ARM_INS_B:
        return True
    if ins.id == ARM_INS_BX:
        return True
    if writes_pc(ins):
        return True
    t = call_target(ins)
    if t is not None and img.stub_names.get(t) in NORETURN_IMPORTS:
        return True
    return False


def table_bound(dec, ins, reg, preds):
    """Find `cmp reg, #N` guarding a TBB/TBH within the few preceding instructions."""
    a = ins.address
    for _ in range(8):
        p = preds.get(a)
        if p is None:
            # linear predecessor
            for sz in (2, 4):
                q = dec.cache.get(a - sz)
                if q is not None and q.size == sz:
                    p = q
                    break
        if p is None:
            return None
        if p.id == ARM_INS_CMP and p.operands[0].type == ARM_OP_REG and p.operands[0].reg == reg \
                and p.operands[1].type == ARM_OP_IMM:
            return p.operands[1].imm + 1
        a = p.address
    return None


def jump_table(dec, img, ins, preds):
    """Targets of a TBB/TBH switch."""
    mem = ins.operands[0].mem
    idx = mem.index
    n = table_bound(dec, ins, idx, preds)
    base = ins.address + 4
    esz = 1 if ins.id == ARM_INS_TBB else 2
    targets = []
    if n is None:
        # conservative: read until an entry points before the table end or outside text
        n = 0
        end = None
        while n < 1024:
            e = img.u8(base + n) if esz == 1 else img.u16(base + 2 * n)
            t = base + 2 * e
            if end is None or t < end:
                end = t if end is None else min(end, t)
            if base + esz * (n + 1) > end:
                break
            n += 1
        n = max(n, 1)
        print(f'warning: unbounded table at {ins.address:#x}, guessed {n} entries')
    for i in range(n):
        e = img.u8(base + i) if esz == 1 else img.u16(base + 2 * i)
        targets.append(base + 2 * e)
    return targets


def prev_insns(dec, addr, n=12):
    """Up to n instructions preceding addr in straight-line order."""
    out = []
    a = addr
    while len(out) < n:
        p = None
        for sz in (2, 4):
            q = dec.cache.get(a - sz)
            if q is not None and q.size == sz:
                p = q
                break
        if p is None:
            break
        out.append(p)
        a = p.address
    return out


def reg_written(ins, reg):
    return ins.operands and ins.operands[0].type == ARM_OP_REG and ins.operands[0].reg == reg \
        and ins.id not in (ARM_INS_CMP, ARM_INS_CMN, ARM_INS_TST, ARM_INS_TEQ, ARM_INS_STR, ARM_INS_STRB,
                           ARM_INS_STRH, ARM_INS_STRD, ARM_INS_PUSH, ARM_INS_STM, ARM_INS_STMDB,
                           ARM_INS_B, ARM_INS_BL, ARM_INS_BLX, ARM_INS_CBZ, ARM_INS_CBNZ, ARM_INS_IT)


def computed_jump(dec, img, ins):
    """Resolve `adr rX, tbl; add rX, rX, rI, lsl #2; mov pc, rX` style switches.

    Returns (index_reg, base, count) or None."""
    op = ins.operands
    if ins.id == ARM_INS_MOV and op[0].reg == ARM_REG_PC and op[1].type == ARM_OP_REG:
        rx = op[1].reg
    elif ins.id == ARM_INS_BX and op[0].type == ARM_OP_REG and op[0].reg != ARM_REG_LR:
        rx = op[0].reg
    else:
        return None
    prev = prev_insns(dec, ins.address)
    idx = base = None
    k = 0
    while k < len(prev):
        p = prev[k]
        if reg_written(p, rx):
            po = p.operands
            if idx is None and p.id == ARM_INS_ADD and len(po) == 3 and po[1].type == ARM_OP_REG and po[1].reg == rx \
                    and po[2].type == ARM_OP_REG and po[2].shift.type == ARM_SFT_LSL and po[2].shift.value == 2:
                idx = po[2].reg
            elif idx is not None and p.id in (ARM_INS_ADDW, ARM_INS_ADR, ARM_INS_ADD) and po[-1].type == ARM_OP_IMM \
                    and (p.id == ARM_INS_ADR or (len(po) == 3 and po[1].type == ARM_OP_REG and po[1].reg == ARM_REG_PC)):
                base = ((p.address + 4) & ~3) + po[-1].imm
                break
            else:
                return None
        k += 1
    if idx is None or base is None:
        return None
    count = None
    for p in prev[k:] + prev_insns(dec, prev[-1].address if prev else ins.address, 8):
        if p.id == ARM_INS_CMP and p.operands[0].type == ARM_OP_REG and p.operands[0].reg == idx \
                and p.operands[1].type == ARM_OP_IMM:
            count = p.operands[1].imm + 1
            break
    if count is None:
        return None
    return idx, base, count


class Function:
    def __init__(self, entry):
        self.entry = entry
        self.insns = {}          # addr -> CsInsn
        self.targets = set()     # label addresses (branch targets)
        self.tables = {}         # tbb/tbh addr -> [targets]
        self.calls = set()       # direct call targets (guest)
        self.tailcalls = set()
        self.literal_ptrs = set()
        self.pic_ptrs = set()
        self.computed = {}       # addr of computed jump -> index register


def literal_value(img, ins):
    """Value loaded by `ldr rX, [pc, #imm]`, if this is a literal load."""
    if ins.id == ARM_INS_LDR and len(ins.operands) == 2 and ins.operands[1].type == ARM_OP_MEM \
            and ins.operands[1].mem.base == ARM_REG_PC and ins.operands[1].mem.index == 0:
        a = ((ins.address + 4) & ~3) + ins.operands[1].mem.disp
        if img.in_image(a, 4):
            return img.u32(a)
    return None


def pic_value(ins, pic):
    """Value of `add rX, pc` when rX holds a literal (PIC address formation)."""
    op = ins.operands
    if ins.id == ARM_INS_ADD and len(op) == 2 and op[1].type == ARM_OP_REG and op[1].reg == ARM_REG_PC \
            and op[0].reg in pic:
        return (pic[op[0].reg] + ins.address + 4) & 0xffffffff
    return None


def track_pic(ins, lv, pic):
    op = ins.operands
    # PIC addresses are formed either from a literal pool entry or, in the later engines,
    # from a movw/movt immediate pair, before `add rX, pc`.
    mn = ins.mnemonic
    if len(op) == 2 and op[0].type == ARM_OP_REG and op[1].type == ARM_OP_IMM:
        if mn.startswith('movw'):
            pic[op[0].reg] = op[1].imm & 0xffff
            return
        if mn.startswith('movt'):
            pic[op[0].reg] = (pic.get(op[0].reg, 0) & 0xffff) | ((op[1].imm & 0xffff) << 16)
            return
    if lv is not None:
        pic[op[0].reg] = lv
        return
    if op and op[0].type == ARM_OP_REG and reg_written(ins, op[0].reg):
        pic.pop(op[0].reg, None)
    for o in op[1:]:
        if o.type == ARM_OP_REG and o.access & 2:
            pic.pop(o.reg, None)


def explore(dec, img, entry, entries):
    f = Function(entry)
    work = [entry]
    preds = {}
    while work:
        a = work.pop()
        if a in f.insns:
            continue
        cur = a
        pic = {}                          # reg -> literal awaiting `add reg, pc`
        while True:
            ins = dec.get(cur)
            if ins is None:
                f.insns[cur] = None       # undecodable -> trap
                break
            f.insns[cur] = ins
            nxt = cur + ins.size
            lv = literal_value(img, ins)
            if lv is not None and lv & 1 and img.is_code(lv & ~1):
                f.literal_ptrs.add(lv & ~1)
            pv = pic_value(ins, pic)
            # A PIC-formed code address is a function the engine may call indirectly. The
            # later compilers leave the Thumb bit off here and set it at the call, so the
            # address alone has to be enough, hence the stricter look at the target.
            if pv is not None and img.is_code(pv & ~1) and (pv & 1 or pv % 2 == 0) \
                    and looks_like_code(dec, pv & ~1):
                f.pic_ptrs.add(pv & ~1)
            track_pic(ins, lv, pic)
            t = call_target(ins)
            if t is not None:
                if img.stub_lo <= t < img.stub_hi:
                    pass
                elif img.is_code(t) and ins.id == ARM_INS_BL:
                    f.calls.add(t)
            if ins.id in (ARM_INS_B, ARM_INS_CBZ, ARM_INS_CBNZ):
                tgt = ins.operands[-1].imm
                if tgt != entry and tgt in entries:
                    f.tailcalls.add(tgt)
                elif img.is_code(tgt):
                    f.targets.add(tgt)
                    preds.setdefault(tgt, ins)
                    work.append(tgt)
            if ins.id in (ARM_INS_TBB, ARM_INS_TBH):
                tg = jump_table(dec, img, ins, preds)
                f.tables[cur] = tg
                for t2 in tg:
                    f.targets.add(t2)
                    work.append(t2)
            elif writes_pc(ins) or ins.id == ARM_INS_BX:
                cj = computed_jump(dec, img, ins)
                if cj is not None:
                    idx, base, count = cj
                    tg = [base + 4 * i for i in range(count)]
                    f.tables[cur] = tg
                    f.computed[cur] = idx
                    for t2 in tg:
                        f.targets.add(t2)
                        work.append(t2)
            if is_terminator(ins, img):
                break
            preds.setdefault(nxt, ins)
            if nxt in f.insns:
                break
            cur = nxt
    if entry in f.targets:
        pass
    return f


def plausible_entry(dec, addr, known):
    """A code pointer found in data is accepted only if it looks like a real function start."""
    if addr in known:
        return True
    ins = dec.get(addr)
    if ins is None:
        return False
    if ins.id == ARM_INS_PUSH and any(o.reg == ARM_REG_LR for o in ins.operands):
        return True
    return False


BAD_MNEMONICS = ('cdp', 'ldc', 'stc', 'mcr', 'mrc', 'bxns', 'blxns', 'udf', 'bkpt', 'svc', 'hint', 'smc',
                 'hvc', 'wfi', 'wfe', 'sev', 'yield', 'cps', 'srs', 'rfe', 'dbg', 'dmb', 'dsb', 'isb', 'clrex',
                 'ldrex', 'strex', 'pld', 'pli', 'setend')


def looks_like_code(dec, addr, limit=40):
    """Heuristic for leaf functions reached only through pointers: a clean decode that ends
    in a return/branch within `limit` instructions, without system/coprocessor/NEON oddities."""
    a = addr
    for _ in range(limit):
        ins = dec.get(a)
        if ins is None:
            return False
        m = ins.mnemonic
        # NEON is ordinary code in the iOS 7 engine, so only genuinely unlikely
        # instructions (system, coprocessor, exclusive access) argue against code here.
        if m.startswith(BAD_MNEMONICS):
            return False
        if ins.bytes[:2] == b'\0\0':
            return False
        if is_terminator(ins, dec.img):
            return True
        a += ins.size
    return False


def branch_target(img, addr):
    """Target of the wide unconditional branch at addr, from its encoding."""
    hw1, hw2 = img.u16(addr), img.u16(addr + 2)
    sign = (hw1 >> 10) & 1
    j1, j2 = (hw2 >> 13) & 1, (hw2 >> 11) & 1
    i1, i2 = 1 - (j1 ^ sign), 1 - (j2 ^ sign)
    imm = (sign << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3ff) << 12) | ((hw2 & 0x7ff) << 1)
    if sign:
        imm -= 1 << 25
    return (addr + 4 + imm) & 0xffffffff


def branch_table_starts(img):
    """Slots of the "table of branches" switches the later compilers emit.

    The code computes `table + index * 4` and jumps there, so every slot is entered on its
    own and has to exist as a function. They are recognised from their encoding (a run of
    wide unconditional branches), without decoding anything speculatively.
    """
    starts = set()
    a = img.text_lo & ~1
    while a < img.text_hi - 4:
        run = []
        b = a
        while b < img.text_hi - 4:
            hw1, hw2 = img.u16(b), img.u16(b + 2)
            if (hw1 & 0xf800) != 0xf000 or (hw2 & 0xd000) != 0x9000:
                break
            run.append(b)
            b += 4
        # a table is preceded by the jump into it: `mov pc, rX` or `bx rX`
        if len(run) >= 3 and a > img.text_lo:
            before = img.u16(a - 2)
            if (before & 0xff87) == 0x4687 or (before & 0xff87) == 0x4700:
                starts.update(run)
                # the slots are tail calls, so their targets are function entries too
                for slot in run:
                    t = branch_target(img, slot)
                    if t is not None and img.is_code(t):
                        starts.add(t)
        a = b + 2 if b == a else b
    return starts


def gap_starts(img, dec, funcs):
    """Starts of the stretches of __text no discovered function covers.

    Leaf helpers that are only ever called through a function pointer can lack both a
    symbol and a `push {lr}` prologue (comparators, accessors), so they are found by
    looking at what is left over instead. This needs the binary's symbol table to tell
    code from the data the compiler placed between functions, so it only runs on the
    iOS 5, 6 and 7 engines, which kept theirs."""
    if not img.symbols:
        return set()
    last_symbol = max(img.symbols)
    covered = bytearray(img.text_hi - img.text_lo)
    for f in funcs.values():
        for a, ins in f.insns.items():
            n = ins.size if ins is not None else 2
            for k in range(n):
                i = a - img.text_lo + k
                if 0 <= i < len(covered):
                    covered[i] = 1
    starts = set()
    a = img.text_lo
    while a < min(last_symbol, img.text_hi - 4):
        if covered[a - img.text_lo]:
            a += 1
            continue
        end = a
        while end < img.text_hi and not covered[end - img.text_lo]:
            end += 1
        cur = (a + 1) & ~1
        while cur < end - 2:
            if img.u16(cur) in (0x0000, 0xbf00):      # padding between functions
                cur += 2
                continue
            if looks_like_code(dec, cur, 200):
                starts.add(cur)
            break
        a = end
    return starts


def discover(img, extra_entries=(), use_data_pointers=True, known_functions=(), prologue_sweep=True,
             api=None, gap_sweep=True):
    dec = Decoder(img)
    known = set(known_functions)
    api = API if api is None else api
    TEXT_LO, TEXT_HI = img.text_lo, img.text_hi
    entries = set(api.values()) | set(extra_entries) | {k for k in known if TEXT_LO <= k < TEXT_HI}
    if use_data_pointers:
        words = dict(img.data_words())
        strong = {a for a, v in words.items()
                  if v & 1 and TEXT_LO <= (v & ~1) < TEXT_HI and plausible_entry(dec, v & ~1, known)}
        for a in strong:
            entries.add(words[a] & ~1)
        # leaf functions in vtables: accept when adjacent to a strong code pointer
        for a, v in words.items():
            if a not in strong and v & 1 and TEXT_LO <= (v & ~1) < TEXT_HI \
                    and (a >= img.data_lo or a - 4 in strong or a + 4 in strong) and looks_like_code(dec, v & ~1):
                entries.add(v & ~1)
    funcs = {}
    changed = True
    while changed:
        changed = False
        for e in sorted(entries - set(funcs)):
            funcs[e] = explore(dec, img, e, entries)
            f = funcs[e]
            for t in f.calls | f.pic_ptrs | {p for p in f.literal_ptrs if plausible_entry(dec, p, known)}:
                if t not in entries:
                    entries.add(t)
                    changed = True
            changed = changed or bool(f.calls - set(funcs))
        # entries discovered later may turn intra-procedural branches into tail calls;
        # re-explore functions whose targets now include an entry
        for e, f in list(funcs.items()):
            if (f.targets - {e}) & entries:
                funcs[e] = explore(dec, img, e, entries)
    if prologue_sweep:
        covered = set()
        for f in funcs.values():
            covered |= set(f.insns)
        extra = set()
        for a in range(TEXT_LO, TEXT_HI, 2):
            if a in covered:
                continue
            hw = img.u16(a)
            if (hw & 0xff00) == 0xb500 and looks_like_code(dec, a, 200):
                extra.add(a)
        if extra:
            return discover(img, set(extra_entries) | extra, use_data_pointers, known_functions, False,
                            api, gap_sweep)
    if gap_sweep:
        extra = set(extra_entries) | (branch_table_starts(img) - set(funcs))
        if extra - set(extra_entries):
            dec, funcs = discover(img, extra, use_data_pointers, known_functions, False, api, False)
        for _ in range(6):
            new = gap_starts(img, dec, funcs) - set(funcs)
            if not new:
                break
            extra |= new
            dec, funcs = discover(img, extra, use_data_pointers, known_functions, False, api, False)
    return dec, funcs


if __name__ == '__main__':
    import sys, collections
    img = Image(sys.argv[1])
    known = [int(l, 16) for l in open(sys.argv[2])] if len(sys.argv) > 2 and not sys.argv[2].startswith('--') else []
    dec, funcs = discover(img, use_data_pointers='--nodata' not in sys.argv, known_functions=known)
    n = sum(len(f.insns) for f in funcs.values())
    print(f'{len(funcs)} functions, {n} instructions (with duplication), {len(dec.cache)} unique')
    bad = sum(1 for f in funcs.values() for i in f.insns.values() if i is None)
    print('undecodable', bad)
    lo = min(funcs); hi = max(funcs)
    print(f'range {lo:#x}-{hi:#x}')
    cnt = collections.Counter()
    for f in funcs.values():
        for i in f.insns.values():
            if i is not None:
                cnt[i.mnemonic.split('.')[0]] += 1
    print(sorted(cnt.items(), key=lambda x: -x[1]))
