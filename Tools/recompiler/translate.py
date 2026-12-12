"""Static recompiler: Thumb-2 guest functions (from discover.py) -> C source.

Model
-----
* Each guest function becomes `void <prefix>F_xxxxxxxx(CPU *c)`.
* r0-r12, sp, lr and the NZCV flags live in C locals inside a function; they are
  spilled to / reloaded from `c` around calls, returns and tail calls.
* Guest memory is `c->mem` (see rt.h); all accesses are masked to the guest space.
* Calls to guest functions are direct C calls; indirect calls go through vm_call().
  A callee "returns" by storing the popped PC in c->ret; callers verify it.
* Imports (libc etc.) are dispatched by index to the runtime (hle.c).
"""
import struct

import capstone
from capstone.arm import *

from discover import is_return, computed_jump, literal_value

REGN = {}
for i in range(13):
    REGN[getattr(capstone.arm, f'ARM_REG_R{i}')] = f'r{i}'
REGN.update({ARM_REG_SB: 'r9', ARM_REG_SL: 'r10', ARM_REG_FP: 'r11', ARM_REG_IP: 'r12',
             ARM_REG_SP: 'sp', ARM_REG_LR: 'lr'})
LOCALS = [f'r{i}' for i in range(13)] + ['sp', 'lr']

COND = {
    ARM_CC_EQ: 'Z', ARM_CC_NE: '!Z', ARM_CC_HS: 'C', ARM_CC_LO: '!C', ARM_CC_MI: 'N', ARM_CC_PL: '!N',
    ARM_CC_VS: 'V', ARM_CC_VC: '!V', ARM_CC_HI: '(C && !Z)', ARM_CC_LS: '(!C || Z)', ARM_CC_GE: '(N == V)',
    ARM_CC_LT: '(N != V)', ARM_CC_GT: '(!Z && N == V)', ARM_CC_LE: '(Z || N != V)',
}

SFT = {ARM_SFT_ASR: 'asr', ARM_SFT_LSL: 'lsl', ARM_SFT_LSR: 'lsr', ARM_SFT_ROR: 'ror', ARM_SFT_RRX: 'rrx'}


class Unsupported(Exception):
    pass


def hx(v):
    return f'0x{v & 0xffffffff:08x}u'


class FuncGen:
    def __init__(self, img, md, func, entries, imports, setjmp_idx, dispatch_needed, prefix=''):
        self.img = img
        self.prefix = prefix
        self.md = md
        self.f = func
        self.entries = entries
        self.imports = imports          # name -> index
        self.setjmp_names = setjmp_idx
        self.out = []
        self.labels = set(func.targets) | {func.entry}
        self.unsupported = []
        self.tmp = 0

    # ------------------------------------------------------------ helpers
    def emit(self, s):
        self.out.append(s)

    def reg(self, r, addr=None):
        if r == ARM_REG_PC:
            return hx(addr + 4)
        n = REGN.get(r)
        if n is None:
            raise Unsupported(f'register {self.md.reg_name(r)}')
        return n

    def rname(self, r):
        return self.md.reg_name(r)

    def spill(self):
        return 'SPILL();'

    def reload(self):
        return 'RELOAD();'

    def shifted(self, op, addr, want_carry):
        """Expression for a register operand with optional immediate shift.
        Returns (expr, carry_expr_or_None). carry_expr is only produced when want_carry."""
        v = self.reg(op.reg, addr)
        st, sv = op.shift.type, op.shift.value
        if st == 0 or (st == ARM_SFT_LSL and sv == 0):
            return v, None
        if st == ARM_SFT_LSL:
            e = f'({v} << {sv})'
            c = f'(({v} >> {32 - sv}) & 1)'
        elif st == ARM_SFT_LSR:
            if sv == 32:
                e, c = '0u', f'({v} >> 31)'
            else:
                e, c = f'({v} >> {sv})', f'(({v} >> {sv - 1}) & 1)'
        elif st == ARM_SFT_ASR:
            if sv >= 32:
                e, c = f'(uint32_t)((int32_t){v} >> 31)', f'({v} >> 31)'
            else:
                e, c = f'(uint32_t)((int32_t){v} >> {sv})', f'(({v} >> {sv - 1}) & 1)'
        elif st == ARM_SFT_ROR:
            e = f'ROR32({v}, {sv})'
            c = f'({e} >> 31)'
        elif st == ARM_SFT_RRX:
            e = f'((C << 31) | ({v} >> 1))'
            c = f'({v} & 1)'
        else:
            raise Unsupported(f'shift type {st}')
        return e, (c if want_carry else None)

    def operand2(self, op, addr, want_carry, ins=None):
        if op.type == ARM_OP_IMM:
            return hx(op.imm), (self.imm_carry(ins, op.imm) if want_carry else None)
        if op.type == ARM_OP_REG:
            return self.shifted(op, addr, want_carry)
        raise Unsupported('operand2 type')

    def imm_carry(self, ins, imm):
        """Carry-out of ThumbExpandImm_C (only for 32-bit modified-immediate encodings)."""
        if ins is None or ins.size != 4:
            return None
        hw1, hw2 = struct.unpack('<HH', bytes(ins.bytes))
        i = (hw1 >> 10) & 1
        imm3 = (hw2 >> 12) & 7
        if (i << 1 | imm3 >> 2) == 0:  # imm12<11:10> == 00
            return None
        return '1' if imm & 0x80000000 else '0'

    def mem_addr(self, op, addr):
        m = op.mem
        if m.base == ARM_REG_PC:
            base = hx(((addr + 4) & ~3))
        else:
            base = self.reg(m.base)
        if m.index:
            idx = self.reg(m.index)
            if op.shift.type == ARM_SFT_LSL and op.shift.value:
                idx = f'({idx} << {op.shift.value})'
            elif op.shift.type not in (0, ARM_SFT_LSL):
                raise Unsupported('index shift')
            return f'({base} {"-" if op.subtracted else "+"} {idx})'
        if m.disp:
            return f'({base} + {hx(m.disp)})'
        return base

    def label(self, a):
        return f'L_{a:08x}'

    def fn(self, a):
        return f'{self.prefix}F_{a:08x}'

    def goto_or_tail(self, tgt):
        if self.img.stub_lo <= tgt < self.img.stub_hi and self.img.stub_names.get(tgt) in self.imports:
            idx = self.imports[self.img.stub_names[tgt]]
            return f'{{ SPILL(); vm_import(c, {idx}); c->ret = c->r[14]; return; }}'
        if tgt == self.f.entry or (tgt in self.labels and tgt not in self.entries):
            return f'goto {self.label(tgt)};'
        if tgt in self.entries:
            return f'{{ SPILL(); {self.fn(tgt)}(c); return; }}'
        if tgt in self.labels:
            return f'goto {self.label(tgt)};'
        return f'{{ SPILL(); vm_trap(c, {hx(tgt)}, "branch to unknown code"); return; }}'

    # --------------------------------------------------------- main emitter
    def gen(self):
        f = self.f
        name = self.fn(f.entry)
        self.emit(f'void {name}(CPU *c) {{')
        self.emit('  PROLOGUE();')
        self.emit(f'  CV_ENTER({hx(f.entry)});')
        self.emit(f'  goto {self.label(f.entry)};')
        addrs = sorted(f.insns)
        for k, a in enumerate(addrs):
            ins = f.insns[a]
            if ins is not None:
                nxt = a + ins.size
                if (k + 1 >= len(addrs) or addrs[k + 1] != nxt) and nxt in f.insns:
                    self.labels.add(nxt)
        for k, a in enumerate(addrs):
            ins = f.insns[a]
            if a in self.labels:
                self.emit(f'{self.label(a)}:;')
                self.emit(f'  CV_BLOCK({hx(a)});')
            if ins is None:
                self.emit(f'  SPILL(); vm_trap(c, {hx(a)}, "undecodable instruction"); return;')
                continue
            try:
                body, falls = self.insn(ins)
            except (Unsupported, TypeError, KeyError, IndexError, AttributeError) as e:
                self.unsupported.append((a, ins.mnemonic, ins.op_str, str(e)))
                body, falls = [f'SPILL(); vm_trap(c, {hx(a)}, "unsupported: {ins.mnemonic} {ins.op_str}"); return;'], False
            cc = ins.cc
            conditional = cc not in (ARM_CC_AL, ARM_CC_INVALID) and ins.id not in (ARM_INS_B, ARM_INS_IT)
            self.emit(f'  /* {a:06x}: {ins.mnemonic} {ins.op_str} */')
            if conditional:
                self.emit(f'  if ({COND[cc]}) {{')
                for s in body:
                    self.emit('    ' + s)
                self.emit('  }')
                falls = True
            else:
                for s in body:
                    self.emit('  ' + s)
            if falls:
                nxt = a + ins.size
                if k + 1 >= len(addrs) or addrs[k + 1] != nxt:
                    if nxt in f.insns:
                        self.emit(f'  goto {self.label(nxt)};')
                    else:
                        self.emit(f'  SPILL(); vm_trap(c, {hx(nxt)}, "fell off decoded code"); return;')
        self.emit('}')
        # late labels (fallthrough targets discovered while emitting)
        text = '\n'.join(self.out)
        for a in sorted(self.labels):
            lab = f'{self.label(a)}:;'
            if lab not in text and a in f.insns:
                raise RuntimeError(f'label {a:#x} missing in {name}')
        return text

    def insn(self, ins):
        """Returns (list of C statements, falls_through)."""
        i = ins.id
        a = ins.address
        op = ins.operands
        S = ins.update_flags
        nm = self.md.insn_name(i)

        if i in (ARM_INS_IT, ARM_INS_NOP, ARM_INS_HINT):
            return [], True

        # ---------------------------------------------------- branches
        if i == ARM_INS_B:
            tgt = op[0].imm
            if ins.cc in (ARM_CC_AL, ARM_CC_INVALID):
                return [self.goto_or_tail(tgt)], False
            return [f'if ({COND[ins.cc]}) {self.goto_or_tail(tgt)}'], True
        if i in (ARM_INS_CBZ, ARM_INS_CBNZ):
            r = self.reg(op[0].reg)
            test = f'{r} == 0' if i == ARM_INS_CBZ else f'{r} != 0'
            return [f'if ({test}) {self.goto_or_tail(op[1].imm)}'], True
        if i in (ARM_INS_BL, ARM_INS_BLX) and op[0].type == ARM_OP_IMM:
            tgt = op[0].imm
            ret = (a + ins.size) | 1
            if self.img.stub_lo <= tgt < self.img.stub_hi:
                name = self.img.stub_names.get(tgt)
                if name is None:
                    raise Unsupported('unknown stub')
                idx = self.imports[name]
                if name == '_setjmp':
                    return [f'lr = {hx(ret)};', 'SPILL();',
                            'if (_setjmp(*vm_setjmp_prepare(c)) == 0) c->r[0] = 0;', 'RELOAD();'], True
                return [f'lr = {hx(ret)};', 'SPILL();', f'vm_import(c, {idx}); /* {name} */', 'RELOAD();'], True
            if i == ARM_INS_BLX or tgt not in self.entries:
                raise Unsupported('call to non-entry')
            return [f'lr = {hx(ret)};', 'SPILL();', f'{self.fn(tgt)}(c);',
                    f'CHECKRET({hx(ret)}, {hx(a)});', 'RELOAD();'], True
        if i == ARM_INS_BLX:
            ret = (a + ins.size) | 1
            t = self.reg(op[0].reg)
            return [f'{{ uint32_t _t = {t}; lr = {hx(ret)}; SPILL(); vm_call(c, _t);',
                    f'  CHECKRET({hx(ret)}, {hx(a)}); RELOAD(); }}'], True
        if a in self.f.tables:
            return self.switch(ins), False
        if is_return(ins):
            return self.ret(ins), False
        if i == ARM_INS_BX or (i == ARM_INS_MOV and op[0].reg == ARM_REG_PC):
            t = self.reg(op[1 if i == ARM_INS_MOV else 0].reg, a)
            return [f'{{ uint32_t _t = {t}; SPILL(); vm_call(c, _t); return; }}'], False

        # ---------------------------------------------------- data processing
        dp = self.data_processing(ins)
        if dp is not None:
            return dp, True
        ls = self.load_store(ins)
        if ls is not None:
            return ls
        vf = self.vfp(ins)
        if vf is not None:
            return vf, True
        raise Unsupported(nm)

    # ------------------------------------------------------------- returns
    def ret(self, ins):
        i = ins.id
        op = ins.operands
        if i == ARM_INS_BX:
            return ['c->ret = lr; SPILL(); CV_LEAVE(); return;']
        if i == ARM_INS_MOV:
            return ['c->ret = lr; SPILL(); CV_LEAVE(); return;']
        if i == ARM_INS_LDR:
            imm = op[2].imm if len(op) > 2 else 0
            return [f'c->ret = LD32(sp); sp += {hx(imm)}; SPILL(); CV_LEAVE(); return;']
        regs = [o.reg for o in (op if i == ARM_INS_POP else op[1:])]
        out = []
        off = 0
        for r in regs:
            if r == ARM_REG_PC:
                out.append(f'c->ret = LD32(sp + {off});')
            else:
                out.append(f'{self.reg(r)} = LD32(sp + {off});')
            off += 4
        out.append(f'sp += {off};')
        out.append('SPILL(); CV_LEAVE(); return;')
        return out

    def switch(self, ins):
        a = ins.address
        tg = self.f.tables[a]
        if ins.id in (ARM_INS_TBB, ARM_INS_TBH):
            idx = self.reg(ins.operands[0].mem.index)
            cases = ' '.join(f'case {k}: goto {self.label(t)};' for k, t in enumerate(tg))
            return [f'switch ({idx}) {{ {cases} default: break; }}',
                    f'SPILL(); vm_trap(c, {hx(a)}, "switch index out of range"); return;']
        # computed jump: dispatch on the jump target itself
        op = ins.operands
        t = self.reg(op[1 if ins.id == ARM_INS_MOV else 0].reg, a)
        cases = ' '.join(f'case {hx(x & ~1)}: goto {self.label(x)};' for x in tg)
        return [f'switch ({t} & ~1u) {{ {cases} default: break; }}',
                f'SPILL(); vm_trap(c, {hx(a)}, "computed jump to unknown target"); return;']

    # -------------------------------------------------------- data processing
    def setnz(self, r):
        return f'N = {r} >> 31; Z = {r} == 0;'

    def data_processing(self, ins):
        i = ins.id
        a = ins.address
        op = ins.operands
        S = ins.update_flags
        n = len(op)

        def dst():
            if op[0].reg == ARM_REG_PC:
                raise Unsupported('write to pc')
            return self.reg(op[0].reg)

        if i in (ARM_INS_ADD, ARM_INS_ADDW, ARM_INS_SUB, ARM_INS_SUBW, ARM_INS_ADC, ARM_INS_SBC, ARM_INS_RSB,
                 ARM_INS_CMP, ARM_INS_CMN):
            if i in (ARM_INS_CMP, ARM_INS_CMN):
                d = None
                x = self.reg(op[0].reg, a)
                y, _ = self.operand2(op[1], a, False, ins)
                S = True
            else:
                d = dst()
                if n == 2:
                    x = self.reg(op[0].reg, a)
                    y, _ = self.operand2(op[1], a, False, ins)
                else:
                    if op[1].type == ARM_OP_REG and op[1].reg == ARM_REG_PC and op[2].type == ARM_OP_IMM:
                        x = hx((a + 4) & ~3)    # ADR-style (addw/subw rd, pc, #imm)
                    else:
                        x = self.reg(op[1].reg, a)
                    y, _ = self.operand2(op[2], a, False, ins)
            kind = {ARM_INS_ADD: 'add', ARM_INS_ADDW: 'add', ARM_INS_CMN: 'add', ARM_INS_SUB: 'sub',
                    ARM_INS_SUBW: 'sub', ARM_INS_CMP: 'sub', ARM_INS_ADC: 'adc', ARM_INS_SBC: 'sbc',
                    ARM_INS_RSB: 'rsb'}[i]
            if kind == 'rsb':
                x, y, kind = y, x, 'sub'
            if not S:
                e = {'add': f'{x} + {y}', 'sub': f'{x} - {y}', 'adc': f'{x} + {y} + C',
                     'sbc': f'{x} - {y} - !C'}[kind]
                return [f'{d} = {e};']
            fnm = {'add': 'ADDS', 'sub': 'SUBS', 'adc': 'ADCS', 'sbc': 'SBCS'}[kind]
            if d is None:
                return [f'(void){fnm}({x}, {y});']
            return [f'{d} = {fnm}({x}, {y});']

        if i in (ARM_INS_AND, ARM_INS_ORR, ARM_INS_EOR, ARM_INS_BIC, ARM_INS_ORN, ARM_INS_TST, ARM_INS_TEQ):
            if i in (ARM_INS_TST, ARM_INS_TEQ):
                d = None
                x = self.reg(op[0].reg, a)
                y, cy = self.operand2(op[1], a, True, ins)
                S = True
            else:
                d = dst()
                if n == 2:
                    x = self.reg(op[0].reg, a)
                    y, cy = self.operand2(op[1], a, S, ins)
                else:
                    x = self.reg(op[1].reg, a)
                    y, cy = self.operand2(op[2], a, S, ins)
            e = {ARM_INS_AND: f'{x} & {y}', ARM_INS_TST: f'{x} & {y}', ARM_INS_ORR: f'{x} | {y}',
                 ARM_INS_EOR: f'{x} ^ {y}', ARM_INS_TEQ: f'{x} ^ {y}', ARM_INS_BIC: f'{x} & ~({y})',
                 ARM_INS_ORN: f'{x} | ~({y})'}[i]
            if not S:
                return [f'{d} = {e};']
            out = ['{', f'  uint32_t _r = {e};']
            if cy is not None:
                out.append(f'  C = {cy};')
            out.append(f'  N = _r >> 31; Z = _r == 0;')
            if d:
                out.append(f'  {d} = _r;')
            out.append('}')
            return [' '.join(out)]

        if i in (ARM_INS_MOV, ARM_INS_MOVS, ARM_INS_MVN, ARM_INS_MOVW):
            d = dst()
            y, cy = self.operand2(op[1], a, S, ins)
            if i == ARM_INS_MVN:
                y = f'~({y})'
            if not S:
                return [f'{d} = {y};']
            out = f'{{ uint32_t _r = {y}; ' + (f'C = {cy}; ' if cy else '') + f'N = _r >> 31; Z = _r == 0; {d} = _r; }}'
            return [out]
        if i == ARM_INS_MOVT:
            d = dst()
            return [f'{d} = ({d} & 0xffffu) | ({hx(op[1].imm & 0xffff)} << 16);']
        if i == ARM_INS_ADR:
            return [f'{dst()} = {hx(((a + 4) & ~3) + op[1].imm)};']

        if i in (ARM_INS_LSL, ARM_INS_LSR, ARM_INS_ASR, ARM_INS_ROR, ARM_INS_RRX):
            d = dst()
            kind = {ARM_INS_LSL: 'LSL', ARM_INS_LSR: 'LSR', ARM_INS_ASR: 'ASR', ARM_INS_ROR: 'ROR', ARM_INS_RRX: 'RRX'}[i]
            if i == ARM_INS_RRX:
                src = self.reg(op[1].reg)
                if S:
                    return [f'{{ uint32_t _s = {src}; uint32_t _r = (C << 31) | (_s >> 1); C = _s & 1; N = _r >> 31; Z = _r == 0; {d} = _r; }}']
                return [f'{d} = (C << 31) | ({src} >> 1);']
            if n == 2:
                src, amt = self.reg(op[0].reg), op[1]
            else:
                src, amt = self.reg(op[1].reg), op[2]
            if amt.type == ARM_OP_IMM:
                k = amt.imm
                if kind in ('LSR', 'ASR') and k == 0:
                    k = 32
                amt_e = str(k)
                fnm = f'{kind}_I'
            else:
                amt_e = f'({self.reg(amt.reg)} & 0xff)'
                fnm = f'{kind}_R'
            if S:
                return [f'{{ uint32_t _r = {fnm}C({src}, {amt_e}, &C); N = _r >> 31; Z = _r == 0; {d} = _r; }}']
            return [f'{d} = {fnm}({src}, {amt_e});']

        if i in (ARM_INS_MUL, ARM_INS_MLA, ARM_INS_MLS):
            d = dst()
            x, y = self.reg(op[1].reg), self.reg(op[2].reg)
            if n == 2:
                x, y = self.reg(op[0].reg), self.reg(op[1].reg)
            e = f'{x} * {y}'
            if i == ARM_INS_MLA:
                e = f'{self.reg(op[3].reg)} + {x} * {y}'
            elif i == ARM_INS_MLS:
                e = f'{self.reg(op[3].reg)} - {x} * {y}'
            if S:
                return [f'{{ uint32_t _r = {e}; N = _r >> 31; Z = _r == 0; {d} = _r; }}']
            return [f'{d} = {e};']
        if i in (ARM_INS_UMULL, ARM_INS_SMULL, ARM_INS_UMLAL, ARM_INS_SMLAL):
            lo, hi = self.reg(op[0].reg), self.reg(op[1].reg)
            x, y = self.reg(op[2].reg), self.reg(op[3].reg)
            if i in (ARM_INS_UMULL, ARM_INS_UMLAL):
                e = f'(uint64_t){x} * (uint64_t){y}'
            else:
                e = f'(uint64_t)((int64_t)(int32_t){x} * (int64_t)(int32_t){y})'
            if i in (ARM_INS_UMLAL, ARM_INS_SMLAL):
                e = f'({e}) + (((uint64_t){hi} << 32) | {lo})'
            s = f'{{ uint64_t _p = {e}; {lo} = (uint32_t)_p; {hi} = (uint32_t)(_p >> 32);'
            if S:
                s += f' N = {hi} >> 31; Z = _p == 0;'
            return [s + ' }']
        if i in (ARM_INS_SMULBB, ARM_INS_SMULBT, ARM_INS_SMULTB, ARM_INS_SMULTT, ARM_INS_SMLABB, ARM_INS_SMLABT,
                 ARM_INS_SMLATB, ARM_INS_SMLATT):
            nm = self.md.insn_name(i)
            d = dst()
            x, y = self.reg(op[1].reg), self.reg(op[2].reg)
            hx_ = lambda r, t: f'(int32_t)(int16_t)({r} >> 16)' if t == 't' else f'(int32_t)(int16_t){r}'
            e = f'(uint32_t)({hx_(x, nm[-2])} * {hx_(y, nm[-1])})'
            if nm.startswith('smla'):
                e = f'{e} + {self.reg(op[3].reg)}'
            return [f'{d} = {e};']
        if i in (ARM_INS_SMLAD, ARM_INS_SMLSD, ARM_INS_SMUAD, ARM_INS_SMUSD):
            d = dst()
            x, y = self.reg(op[1].reg), self.reg(op[2].reg)
            p1 = f'(int32_t)(int16_t){x} * (int32_t)(int16_t){y}'
            p2 = f'(int32_t)(int16_t)({x} >> 16) * (int32_t)(int16_t)({y} >> 16)'
            sign = '+' if i in (ARM_INS_SMLAD, ARM_INS_SMUAD) else '-'
            e = f'(uint32_t)(({p1}) {sign} ({p2}))'
            if i in (ARM_INS_SMLAD, ARM_INS_SMLSD):
                e = f'{e} + {self.reg(op[3].reg)}'
            return [f'{d} = {e};']

        if i in (ARM_INS_SMMUL, ARM_INS_SMMLA, ARM_INS_SMMLS):
            # the top 32 bits of a signed 32x32 product; the "r" forms round instead of truncating
            d = dst()
            x, y = self.reg(op[1].reg), self.reg(op[2].reg)
            prod = f'((int64_t)(int32_t){x} * (int32_t){y})'
            if i == ARM_INS_SMMUL:
                e = prod
            else:
                acc = f'((int64_t)(int32_t){self.reg(op[3].reg)} << 32)'
                e = f'({acc} + {prod})' if i == ARM_INS_SMMLA else f'({acc} - {prod})'
            if ins.mnemonic.split('.')[0].endswith('r'):
                e = f'({e} + 0x80000000LL)'
            return [f'{d} = (uint32_t)(({e}) >> 32);']

        if i in (ARM_INS_UXTB16, ARM_INS_SXTB16, ARM_INS_UXTAB16, ARM_INS_SXTAB16):
            # extends bytes 0 and 2 into halfwords, keeping them in one register
            d = dst()
            acc = None
            if i in (ARM_INS_UXTAB16, ARM_INS_SXTAB16):
                acc = self.reg(op[1].reg)
                src_op = op[2]
            else:
                src_op = op[1]
            src = self.reg(src_op.reg)
            if src_op.shift.type == ARM_SFT_ROR and src_op.shift.value:
                src = f'ROR32({src}, {src_op.shift.value})'
            elif src_op.shift.type not in (0,):
                raise Unsupported('extend shift')
            e = f'(({src}) & 0x00ff00ffu)' if i in (ARM_INS_UXTB16, ARM_INS_UXTAB16) else f'SXTB16({src})'
            if acc:
                e = f'ADD16({acc}, {e})'
            return [f'{d} = {e};']

        if i in (ARM_INS_SXTB, ARM_INS_SXTH, ARM_INS_UXTB, ARM_INS_UXTH, ARM_INS_SXTAB, ARM_INS_SXTAH,
                 ARM_INS_UXTAB, ARM_INS_UXTAH):
            d = dst()
            acc = None
            if i in (ARM_INS_SXTAB, ARM_INS_SXTAH, ARM_INS_UXTAB, ARM_INS_UXTAH):
                acc = self.reg(op[1].reg)
                src_op = op[2]
            else:
                src_op = op[1]
            src = self.reg(src_op.reg)
            if src_op.shift.type == ARM_SFT_ROR and src_op.shift.value:
                src = f'ROR32({src}, {src_op.shift.value})'
            elif src_op.shift.type not in (0,):
                raise Unsupported('extend shift')
            e = {ARM_INS_SXTB: f'(uint32_t)(int32_t)(int8_t){src}', ARM_INS_SXTAB: f'(uint32_t)(int32_t)(int8_t){src}',
                 ARM_INS_SXTH: f'(uint32_t)(int32_t)(int16_t){src}', ARM_INS_SXTAH: f'(uint32_t)(int32_t)(int16_t){src}',
                 ARM_INS_UXTB: f'({src} & 0xffu)', ARM_INS_UXTAB: f'({src} & 0xffu)',
                 ARM_INS_UXTH: f'({src} & 0xffffu)', ARM_INS_UXTAH: f'({src} & 0xffffu)'}[i]
            if acc:
                e = f'{acc} + {e}'
            return [f'{d} = {e};']
        if i == ARM_INS_REV:
            return [f'{dst()} = __builtin_bswap32({self.reg(op[1].reg)});']
        if i == ARM_INS_REV16:
            s = self.reg(op[1].reg)
            return [f'{dst()} = ((({s}) >> 8) & 0x00ff00ffu) | ((({s}) << 8) & 0xff00ff00u);']
        if i == ARM_INS_REVSH:
            s = self.reg(op[1].reg)
            return [f'{dst()} = (uint32_t)(int32_t)(int16_t)(((({s}) & 0xff) << 8) | ((({s}) >> 8) & 0xff));']
        if i == ARM_INS_CLZ:
            s = self.reg(op[1].reg)
            return [f'{dst()} = {s} ? (uint32_t)__builtin_clz({s}) : 32u;']
        if i == ARM_INS_RBIT:
            return [f'{dst()} = RBIT32({self.reg(op[1].reg)});']
        if i in (ARM_INS_UBFX, ARM_INS_SBFX):
            s = self.reg(op[1].reg)
            lsb, w = op[2].imm, op[3].imm
            if i == ARM_INS_UBFX:
                mask = (1 << w) - 1
                return [f'{dst()} = ({s} >> {lsb}) & {hx(mask)};']
            return [f'{dst()} = (uint32_t)((int32_t)({s} << {32 - lsb - w}) >> {32 - w});']
        if i == ARM_INS_BFI:
            d = dst()
            s = self.reg(op[1].reg)
            lsb, w = op[2].imm, op[3].imm
            mask = ((1 << w) - 1) << lsb
            return [f'{d} = ({d} & ~{hx(mask)}) | (({s} << {lsb}) & {hx(mask)});']
        if i == ARM_INS_BFC:
            d = dst()
            lsb, w = op[1].imm, op[2].imm
            mask = ((1 << w) - 1) << lsb
            return [f'{d} &= ~{hx(mask)};']
        if i in (ARM_INS_SDIV, ARM_INS_UDIV):
            raise Unsupported('div')
        return None

    # ----------------------------------------------------------- load/store
    def load_store(self, ins):
        i = ins.id
        a = ins.address
        op = ins.operands
        LD = {ARM_INS_LDR: 'LD32', ARM_INS_LDRB: 'LD8', ARM_INS_LDRH: 'LD16', ARM_INS_LDRSB: 'LDS8',
              ARM_INS_LDRSH: 'LDS16'}
        ST = {ARM_INS_STR: 'ST32', ARM_INS_STRB: 'ST8', ARM_INS_STRH: 'ST16'}
        if i in LD or i in ST:
            rt = op[0].reg
            m = op[1]
            if rt == ARM_REG_PC:
                raise Unsupported('load to pc')
            # literal load: constant-fold from the image
            if i in LD and m.mem.base == ARM_REG_PC and not m.mem.index:
                la = ((a + 4) & ~3) + m.mem.disp
                n = {ARM_INS_LDR: 4, ARM_INS_LDRB: 1, ARM_INS_LDRH: 2, ARM_INS_LDRSB: 1, ARM_INS_LDRSH: 2}[i]
                raw = self.img.bytes_at(la, n)
                v = int.from_bytes(raw, 'little', signed=i in (ARM_INS_LDRSB, ARM_INS_LDRSH)) & 0xffffffff
                return [f'{self.reg(rt)} = {hx(v)};'], True
            base = self.reg(m.mem.base) if m.mem.base != ARM_REG_PC else None
            post = len(op) > 2 and op[2].type == ARM_OP_IMM
            if post:
                ea = base
                upd = f'{base} += {hx(op[2].imm)};'
            else:
                ea = self.mem_addr(m, a)
                upd = f'{base} = _ea;' if ins.writeback else None
            r = self.reg(rt)
            out = [f'{{ uint32_t _ea = {ea};']
            if i in LD:
                if upd and post:
                    out.append(f'uint32_t _v = {LD[i]}(_ea); {upd} {r} = _v; }}')
                elif upd:
                    out.append(f'uint32_t _v = {LD[i]}(_ea); {upd} {r} = _v; }}')
                else:
                    out.append(f'{r} = {LD[i]}(_ea); }}')
            else:
                out.append(f'{ST[i]}(_ea, {r});' + (f' {upd}' if upd else '') + ' }')
            return [' '.join(out)], True
        if i in (ARM_INS_LDRD, ARM_INS_STRD):
            r1, r2 = self.reg(op[0].reg), self.reg(op[1].reg)
            m = op[2]
            if m.mem.base == ARM_REG_PC:
                la = ((a + 4) & ~3) + m.mem.disp
                return [f'{r1} = {hx(self.img.u32(la))}; {r2} = {hx(self.img.u32(la + 4))};'], True
            base = self.reg(m.mem.base)
            post = len(op) > 3 and op[3].type == ARM_OP_IMM
            if post:
                ea, upd = base, f'{base} += {hx(op[3].imm)};'
            else:
                ea = self.mem_addr(m, a)
                upd = f'{base} = _ea;' if ins.writeback else ''
            if i == ARM_INS_LDRD:
                return [f'{{ uint32_t _ea = {ea}; uint32_t _a = LD32(_ea), _b = LD32(_ea + 4); {upd} {r1} = _a; {r2} = _b; }}'], True
            return [f'{{ uint32_t _ea = {ea}; ST32(_ea, {r1}); ST32(_ea + 4, {r2}); {upd} }}'], True
        if i in (ARM_INS_PUSH, ARM_INS_STMDB) and (i == ARM_INS_PUSH or op[0].reg == ARM_REG_SP and ins.writeback):
            regs = [o.reg for o in (op if i == ARM_INS_PUSH else op[1:])]
            nreg = len(regs)
            out = [f'{{ uint32_t _ea = sp - {4 * nreg};']
            for k, r in enumerate(regs):
                out.append(f'ST32(_ea + {4 * k}, {self.reg(r)});')
            out.append('sp = _ea; }')
            return [' '.join(out)], True
        if i in (ARM_INS_LDM, ARM_INS_STM, ARM_INS_LDMDB, ARM_INS_STMDB, ARM_INS_POP):
            if i == ARM_INS_POP:
                base, regs, wb = 'sp', [o.reg for o in op], True
            else:
                base, regs, wb = self.reg(op[0].reg), [o.reg for o in op[1:]], ins.writeback
            if ARM_REG_PC in regs:
                raise Unsupported('ldm pc (non-return)')
            nreg = len(regs)
            db = i in (ARM_INS_LDMDB, ARM_INS_STMDB)
            out = [f'{{ uint32_t _ea = {base}' + (f' - {4 * nreg}' if db else '') + ';']
            load = i in (ARM_INS_LDM, ARM_INS_LDMDB, ARM_INS_POP)
            tmp = []
            for k, r in enumerate(regs):
                if load:
                    out.append(f'uint32_t _v{k} = LD32(_ea + {4 * k});')
                    tmp.append(f'{self.reg(r)} = _v{k};')
                else:
                    out.append(f'ST32(_ea + {4 * k}, {self.reg(r)});')
            base_in_list = load and op[0].reg in regs if i != ARM_INS_POP else False
            if wb and not base_in_list:
                out.append(f'{base} = {base} ' + ('-' if db else '+') + f' {4 * nreg};')
            out += tmp
            out.append('}')
            return [' '.join(out)], True
        return None

    # ------------------------------------------------------------------ VFP
    def vreg(self, r):
        """('s', n) or ('d', n) for a VFP register id."""
        nm = self.md.reg_name(r)
        if nm[0] in 'sd' and nm[1:].isdigit():
            return nm[0], int(nm[1:])
        if nm[0] == 'q':
            raise Unsupported('q register')
        return None

    def vlanes(self, r):
        """The single-precision lanes a d or q register covers, or None for an s register."""
        nm = self.md.reg_name(r)
        if nm[1:].isdigit():
            n = int(nm[1:])
            if nm[0] == 'd':
                return [2 * n, 2 * n + 1]
            if nm[0] == 'q':
                return [4 * n, 4 * n + 1, 4 * n + 2, 4 * n + 3]
        return None

    def vregs(self, r):
        """The 64-bit registers a d or q operand covers, as d numbers."""
        nm = self.md.reg_name(r)
        if nm[0] == 'd' and nm[1:].isdigit():
            return [int(nm[1:])]
        if nm[0] == 'q' and nm[1:].isdigit():
            n = int(nm[1:])
            return [2 * n, 2 * n + 1]
        raise Unsupported('neon register')

    def vget(self, r):
        k, n = self.vreg(r)
        return f'VGETS({n})' if k == 's' else f'VGETD({n})'

    def vset(self, r, e):
        k, n = self.vreg(r)
        return f'VSETS({n}, {e});' if k == 's' else f'VSETD({n}, {e});'

    def vfp(self, ins):
        i = ins.id
        a = ins.address
        op = ins.operands
        nm = self.md.insn_name(i)
        mn = ins.mnemonic.split('.')
        dts = [x for x in mn[1:] if x not in ('w', 'n')]

        if i in (ARM_INS_VLDR, ARM_INS_VSTR):
            k, n = self.vreg(op[0].reg)
            m = op[1]
            if m.mem.base == ARM_REG_PC:
                la = ((a + 4) & ~3) + m.mem.disp
                if i == ARM_INS_VSTR:
                    raise Unsupported('vstr pc')
                if k == 's':
                    return [f'VSETSU({n}, {hx(self.img.u32(la))});']
                return [f'VSETSU({2 * n}, {hx(self.img.u32(la))}); VSETSU({2 * n + 1}, {hx(self.img.u32(la + 4))});']
            ea = self.mem_addr(m, a)
            if i == ARM_INS_VLDR:
                if k == 's':
                    return [f'VSETSU({n}, LD32({ea}));']
                return [f'{{ uint32_t _ea = {ea}; VSETSU({2 * n}, LD32(_ea)); VSETSU({2 * n + 1}, LD32(_ea + 4)); }}']
            if k == 's':
                return [f'ST32({ea}, VGETSU({n}));']
            return [f'{{ uint32_t _ea = {ea}; ST32(_ea, VGETSU({2 * n})); ST32(_ea + 4, VGETSU({2 * n + 1})); }}']
        if i in (ARM_INS_VPUSH, ARM_INS_VPOP, ARM_INS_VLDMIA, ARM_INS_VSTMIA, ARM_INS_VLDMDB, ARM_INS_VSTMDB):
            if i in (ARM_INS_VPUSH, ARM_INS_VPOP):
                base, regs, wb = 'sp', [o.reg for o in op], True
            else:
                base, regs, wb = self.reg(op[0].reg), [o.reg for o in op[1:]], ins.writeback
            words = []
            for r in regs:
                k, n = self.vreg(r)
                words += [2 * n, 2 * n + 1] if k == 'd' else [n]
            nb = 4 * len(words)
            db = i in (ARM_INS_VPUSH, ARM_INS_VLDMDB, ARM_INS_VSTMDB)
            load = i in (ARM_INS_VPOP, ARM_INS_VLDMIA, ARM_INS_VLDMDB)
            out = [f'{{ uint32_t _ea = {base}' + (f' - {nb}' if db else '') + ';']
            for k, w in enumerate(words):
                out.append(f'VSETSU({w}, LD32(_ea + {4 * k}));' if load else f'ST32(_ea + {4 * k}, VGETSU({w}));')
            if wb:
                out.append(f'{base} = {base} ' + ('-' if db else '+') + f' {nb};')
            out.append('}')
            return [' '.join(out)]
        if i in (ARM_INS_VMOV, ARM_INS_FCONSTS, ARM_INS_FCONSTD):
            if op[-1].type == ARM_OP_FP:
                k, n = self.vreg(op[0].reg)
                v = op[-1].fp
                if k == 's':
                    return [f'VSETSU({n}, {hx(struct.unpack("<I", struct.pack("<f", v))[0])});']
                bits = struct.unpack('<Q', struct.pack('<d', v))[0]
                return [f'VSETSU({2 * n}, {hx(bits & 0xffffffff)}); VSETSU({2 * n + 1}, {hx(bits >> 32)});']
            if op[-1].type == ARM_OP_IMM:
                dt = dts[0] if dts else ''
                if not (dt[:1] in ('i', 'f', 's', 'u') and dt[1:].isdigit()):
                    raise Unsupported('vmov imm dt')
                esize = int(dt[1:])
                if esize not in (8, 16, 32, 64):
                    raise Unsupported('vmov imm dt')
                imm = op[-1].imm & ((1 << esize) - 1) if esize < 64 else op[-1].imm & 0xffffffffffffffff
                val = 0
                for k in range(64 // esize):
                    val |= imm << (k * esize)
                out = []
                for n in self.vregs(op[0].reg):
                    out.append(f'VSETSU({2 * n}, {hx(val & 0xffffffff)}); VSETSU({2 * n + 1}, {hx(val >> 32)});')
                return [' '.join(out)]
            kinds = [self.vreg(o.reg) if o.reg not in REGN else ('r', REGN[o.reg]) for o in op]
            if len(op) == 2:
                (k0, n0), (k1, n1) = kinds
                if k0 == 's' and k1 == 'r':
                    return [f'VSETSU({n0}, {n1});']
                if k0 == 'r' and k1 == 's':
                    return [f'{n0} = VGETSU({n1});']
                if k0 == 's' and k1 == 's':
                    return [f'VSETSU({n0}, VGETSU({n1}));']
                if k0 == 'd' and k1 == 'd':
                    return [f'VSETSU({2 * n0}, VGETSU({2 * n1})); VSETSU({2 * n0 + 1}, VGETSU({2 * n1 + 1}));']
            if len(op) == 3:
                (k0, n0), (k1, n1), (k2, n2) = kinds
                if k0 == 'd' and k1 == 'r' and k2 == 'r':
                    return [f'VSETSU({2 * n0}, {n1}); VSETSU({2 * n0 + 1}, {n2});']
                if k0 == 'r' and k1 == 'r' and k2 == 'd':
                    return [f'{{ uint32_t _a = VGETSU({2 * n2}), _b = VGETSU({2 * n2 + 1}); {n0} = _a; {n1} = _b; }}']
            if len(op) == 4:
                (k0, n0), (k1, n1), (k2, n2), (k3, n3) = kinds
                if k0 == 's' and k1 == 's' and k2 == 'r':
                    return [f'VSETSU({n0}, {n2}); VSETSU({n1}, {n3});']
                if k0 == 'r' and k2 == 's':
                    return [f'{{ uint32_t _a = VGETSU({n2}), _b = VGETSU({n3}); {n0} = _a; {n1} = _b; }}']
            raise Unsupported('vmov form')
        if i in (ARM_INS_VMRS, ARM_INS_FMSTAT):
            if i == ARM_INS_FMSTAT or op[0].reg == ARM_REG_APSR_NZCV or self.md.reg_name(op[0].reg) == 'apsr_nzcv':
                return ['N = c->fpscr >> 31; Z = (c->fpscr >> 30) & 1; C = (c->fpscr >> 29) & 1; V = (c->fpscr >> 28) & 1;']
            return [f'{self.reg(op[0].reg)} = c->fpscr;']
        if i == ARM_INS_VMSR:
            return [f'c->fpscr = {self.reg(op[1].reg)};']

        if i in (ARM_INS_VLD1, ARM_INS_VST1):
            # contiguous 64-bit registers to or from memory; the element size only matters
            # for lane forms, which this engine doesn't use
            mem = op[-1]
            if mem.type != ARM_OP_MEM:
                raise Unsupported('neon ld/st form')
            words = []
            for o in op[:-1]:
                if o.type != ARM_OP_REG or getattr(o, 'neon_lane', -1) not in (-1, None):
                    raise Unsupported('neon lane form')
                for n in self.vregs(o.reg):
                    words += [2 * n, 2 * n + 1]
            base = self.reg(mem.mem.base)
            load = i == ARM_INS_VLD1
            out = [f'{{ uint32_t _ea = {base};']
            for k, w in enumerate(words):
                out.append(f'VSETSU({w}, LD32(_ea + {4 * k}));' if load else f'ST32(_ea + {4 * k}, VGETSU({w}));')
            if ins.writeback:
                step = self.reg(mem.mem.index) if mem.mem.index else str(4 * len(words))
                out.append(f'{base} = {base} + {step};')
            out.append('}')
            return [' '.join(out)]

        if i in (ARM_INS_VORR, ARM_INS_VAND, ARM_INS_VEOR, ARM_INS_VBIC, ARM_INS_VORN):
            if len(op) != 3 or any(o.type != ARM_OP_REG for o in op):
                raise Unsupported('neon bitwise form')
            kinds = [self.vreg(o.reg) for o in op]
            if any(k is None or k[0] != 'd' for k in kinds):
                raise Unsupported('neon bitwise register')
            (_, n0), (_, n1), (_, n2) = kinds
            y = {ARM_INS_VORR: '{b}', ARM_INS_VAND: '{b}', ARM_INS_VEOR: '{b}',
                 ARM_INS_VBIC: '~{b}', ARM_INS_VORN: '~{b}'}[i]
            o = {ARM_INS_VORR: '|', ARM_INS_VORN: '|', ARM_INS_VAND: '&',
                 ARM_INS_VBIC: '&', ARM_INS_VEOR: '^'}[i]
            out = []
            for w in (0, 1):
                b = y.format(b=f'VGETSU({2 * n2 + w})')
                out.append(f'VSETSU({2 * n0 + w}, VGETSU({2 * n1 + w}) {o} {b});')
            return [' '.join(out)]

        # arithmetic
        if not dts:
            raise Unsupported('vfp no dt')
        k0 = self.vreg(op[0].reg)
        if k0 is None:
            raise Unsupported('vfp operand')
        if i == ARM_INS_VCVT:
            return self.vcvt(ins, dts)
        dt = dts[0]
        if dt not in ('f32', 'f64'):
            raise Unsupported(f'vfp dt {dt}')
        vector = dt == 'f32' and k0[0] == 'd'
        if i in (ARM_INS_VCMP, ARM_INS_VCMPE):
            x = self.vget(op[0].reg)
            y = '0.0' if op[1].type in (ARM_OP_IMM, ARM_OP_FP) else self.vget(op[1].reg)
            return [f'c->fpscr = VFP_CMP(c->fpscr, {x}, {y});']
        bin_ops = {ARM_INS_VADD: '({x} + {y})', ARM_INS_VSUB: '({x} - {y})', ARM_INS_VMUL: '({x} * {y})',
                   ARM_INS_VDIV: '({x} / {y})', ARM_INS_VNMUL: '(-({x} * {y}))'}
        acc_ops = {ARM_INS_VMLA: '({d} + ({x} * {y}))', ARM_INS_VMLS: '({d} - ({x} * {y}))',
                   ARM_INS_VNMLA: '(-{d} - ({x} * {y}))', ARM_INS_VNMLS: '(-{d} + ({x} * {y}))'}
        un_ops = {ARM_INS_VNEG: '(-{x})', ARM_INS_VABS: 'VABS({x})', ARM_INS_VSQRT: 'VSQRT({x})'}
        if vector:
            # NEON 2 x f32 on a D register
            d = k0[1]
            regs = [self.vreg(o.reg) for o in op]
            if any(r is None or r[0] != 'd' for r in regs):
                raise Unsupported('neon operand')
            out = []
            for lane in (0, 1):
                g = lambda r: f'VGETS({2 * r[1] + lane})'
                if i in bin_ops:
                    e = bin_ops[i].format(x=g(regs[1]), y=g(regs[2]))
                elif i in acc_ops:
                    e = acc_ops[i].format(d=g(regs[0]), x=g(regs[1]), y=g(regs[2]))
                elif i in un_ops:
                    e = un_ops[i].format(x=g(regs[1])).replace('VABS', 'fabsf').replace('VSQRT', 'sqrtf')
                else:
                    raise Unsupported('neon op')
                out.append(f'float _l{lane} = FZ32({e});')
            return ['{ ' + ' '.join(out) + f' VSETS({2 * d}, _l0); VSETS({2 * d + 1}, _l1); }}']
        abs_fn = 'fabsf' if dt == 'f32' else 'fabs'
        sqrt_fn = 'sqrtf' if dt == 'f32' else 'sqrt'
        if i in bin_ops:
            e = bin_ops[i].format(x=self.vget(op[1].reg), y=self.vget(op[2].reg))
        elif i in acc_ops:
            e = acc_ops[i].format(d=self.vget(op[0].reg), x=self.vget(op[1].reg), y=self.vget(op[2].reg))
        elif i in un_ops:
            e = un_ops[i].format(x=self.vget(op[1].reg)).replace('VABS', abs_fn).replace('VSQRT', sqrt_fn)
        else:
            raise Unsupported(f'vfp {self.md.insn_name(i)}')
        return [self.vset(op[0].reg, e)]

    def vcvt(self, ins, dts):
        op = ins.operands
        if len(op) != 2:
            raise Unsupported('vcvt fixed point')
        to, frm = dts[0], dts[1]
        mn = ins.mnemonic
        rnd = mn.startswith('vcvtr')
        # NEON converts every lane of a d or q register; VFP converts one value
        dst_lanes, src_lanes = self.vlanes(op[0].reg), self.vlanes(op[1].reg)
        if dst_lanes and src_lanes and len(dst_lanes) == len(src_lanes):
            if to == 'f32' and frm in ('s32', 'u32'):
                out = []
                for d, s in zip(dst_lanes, src_lanes):
                    v = f'VGETSU({s})'
                    out.append(f'VSETS({d}, (float){"(int32_t)" if frm == "s32" else ""}{v});')
                return [' '.join(out)]
            if to in ('s32', 'u32') and frm == 'f32':
                fnc = 'CVT_S32' if to == 's32' else 'CVT_U32'
                out = [f'VSETSU({d}, {fnc}((double)VGETS({s})));' for d, s in zip(dst_lanes, src_lanes)]
                return [' '.join(out)]
        src = self.vget(op[1].reg)
        if to in ('f32', 'f64') and frm in ('s32', 'u32'):
            k, n = self.vreg(op[1].reg)
            raw = f'VGETSU({n})'
            e = f'(int32_t){raw}' if frm == 's32' else f'{raw}'
            e = f'({"float" if to == "f32" else "double"}){e}'
            return [self.vset(op[0].reg, e)]
        if to in ('s32', 'u32') and frm in ('f32', 'f64'):
            k, n = self.vreg(op[0].reg)
            fnc = {'s32': 'CVT_S32', 'u32': 'CVT_U32'}[to] + ('_RN' if rnd else '')
            return [f'VSETSU({n}, {fnc}((double){src}));']
        if to == 'f64' and frm == 'f32':
            return [self.vset(op[0].reg, f'(double){src}')]
        if to == 'f32' and frm == 'f64':
            return [self.vset(op[0].reg, f'(float){src}')]
        raise Unsupported(f'vcvt {to}.{frm}')
