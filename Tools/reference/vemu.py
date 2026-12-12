"""Reference implementation: runs the original ARMv7 engine inside a `voiced` binary
under the Unicorn CPU emulator, with libc provided from Python.

This is the ground truth the recompiled engines are checked against (see difftest.py).
It is slow (seconds per sentence) and only meant for verification. $CV_GEN selects the
generation (ios4 ... ios7); $CV_VOICED and $CV_TTS override the files it uses.
"""
import struct, sys, os, math, functools, wave
import lief
from unicorn import *
from unicorn.arm_const import *

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(REPO, 'Tools', 'recompiler'))
from image import Image                                    # noqa: E402
from generations import GENERATIONS, api_addresses          # noqa: E402

GEN = os.environ.get('CV_GEN', 'ios4')
_VENDOR = os.path.join(REPO, 'Vendor') if GEN == 'ios4' else os.path.join(REPO, 'Vendor', GEN)
VOICED = os.environ.get('CV_VOICED', os.path.join(_VENDOR, 'voiced.bin'))
TTS = os.environ.get('CV_TTS', os.path.join(_VENDOR, 'TTSResources'))

IMAGE = Image(VOICED)
IMG_LO = IMAGE.image_lo & ~0xfff
IMG_HI = (IMAGE.image_hi + 0xfff) & ~0xfff
HEAP_LO, HEAP_HI = 0x10000000, 0x30000000
STACK_LO, STACK_HI = 0x7e000000, 0x7f000000
THUNK = 0xfff00000

# VE API entry points (Thumb) and the platform interface tables, per generation
_API = api_addresses(GEN, IMAGE)
VE_INITIALIZE = _API['Initialize']
VE_OPEN = _API['Open']
VE_CLOSE = _API['Close']
VE_UNINIT = _API['UnInitialize']
VE_SETOUTDEVICE = _API['SetOutDevice']
VE_SETPARAMLIST = _API['SetParamList']
VE_GETPARAMLIST = _API['GetParamList']
VE_PROCESS = _API['ProcessText2Speech']
VE_RESOURCELOAD = _API['ResourceLoad']
VE_GETLANGLIST = _API['GetLanguageList']
VE_GETVOICELIST = _API['GetVoiceList']
_IFACE = GENERATIONS[GEN]['iface']
IFACE_HEAP, IFACE_CRIT, IFACE_STREAM, IFACE_MAP = _IFACE['heap'], _IFACE['crit'], _IFACE['stream'], _IFACE['map']
SAMPLE_RATES = [(16, 16000), (22, 22050), (11, 11025), (8, 8000)]


class GuestExit(Exception):
    pass


class Emu:
    def __init__(self, trace_blocks=False):
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A8)
        uc.reg_write(UC_ARM_REG_C1_C0_2, uc.reg_read(UC_ARM_REG_C1_C0_2) | (0xf << 20))
        uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        data = open(VOICED, 'rb').read()
        # The recompiled runtime gives the guest one flat address space, so a stray read
        # through a null pointer sees zeros there; map the first page so both agree.
        uc.mem_map(0, 0x1000)
        uc.mem_map(IMG_LO, IMG_HI - IMG_LO)
        for vmaddr, fileoff, filesize in IMAGE.segments:
            uc.mem_write(vmaddr, data[fileoff:fileoff + filesize])
        uc.mem_map(HEAP_LO, HEAP_HI - HEAP_LO)
        uc.mem_map(STACK_LO, STACK_HI - STACK_LO)
        uc.mem_map(THUNK, 0x10000)
        uc.mem_write(THUNK, struct.pack('<I', 0xe12fff1e) * (0x10000 // 4))
        self.heap_top = HEAP_LO + 0x100000  # low heap area reserved for globals
        self.static_top = HEAP_LO
        self.allocs = {}
        self.free_lists = {}
        self.files = {}
        self.next_fh = 0x100
        self.thunks = {}
        self.thunk_names = []
        self.out_pcm = bytearray()
        self.markers = []
        self.log = []
        self._bind_imports()
        self._patch_arm_stubs()
        uc.hook_add(UC_HOOK_CODE, self._on_thunk, begin=THUNK, end=THUNK + 0xffff)
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._on_bad_mem)
        self.blocks = set() if trace_blocks else None
        self.trace = [] if os.environ.get('CV_TRACE') else None
        if os.environ.get('CV_WATCH'):
            w = int(os.environ['CV_WATCH'], 16)
            uc.hook_add(UC_HOOK_CODE, self._on_watch, begin=w, end=w)
        if self.trace is not None:
            uc.hook_add(UC_HOOK_BLOCK, self._on_trace_block, begin=IMG_LO, end=IMG_HI)
        if trace_blocks:
            uc.hook_add(UC_HOOK_BLOCK, self._on_block, begin=IMG_LO, end=IMG_HI)
        self.pending = None

    def _on_watch(self, uc, addr, size, ud):
        sp = uc.reg_read(UC_ARM_REG_SP)
        regs = [uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
        stack = [self.r32(sp + 4 * i) for i in range(4)]
        print('watch %08x: r0=%08x r1=%08x r2=%08x r3=%08x | stack %s'
              % (addr, *regs, ' '.join('%08x' % x for x in stack)), file=sys.stderr)

    def _on_trace_block(self, uc, addr, size, ud):
        self.trace.append((addr, uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1),
                           uc.reg_read(UC_ARM_REG_R2), uc.reg_read(UC_ARM_REG_R3)))

    # ---------------------------------------------------------------- memory
    def r32(self, a): return struct.unpack('<I', self.uc.mem_read(a, 4))[0]
    def w32(self, a, v): self.uc.mem_write(a, struct.pack('<I', v & 0xffffffff))
    def r16(self, a): return struct.unpack('<H', self.uc.mem_read(a, 2))[0]
    def w16(self, a, v): self.uc.mem_write(a, struct.pack('<H', v & 0xffff))
    def rb(self, a, n): return bytes(self.uc.mem_read(a, n)) if n else b''
    def wb(self, a, b): self.uc.mem_write(a, bytes(b))

    def rstr(self, a, maxn=1 << 20):
        out = bytearray()
        while len(out) < maxn:
            chunk = self.uc.mem_read(a + len(out), 64)
            i = chunk.find(0)
            if i >= 0:
                out += chunk[:i]
                return bytes(out)
            out += chunk
        return bytes(out)

    def static(self, size, align=16):
        a = (self.static_top + align - 1) & ~(align - 1)
        self.static_top = a + size
        assert self.static_top < HEAP_LO + 0x100000
        return a

    def malloc(self, n):
        n = max(16, (n + 15) & ~15)
        fl = self.free_lists.get(n)
        if fl:
            a = fl.pop()
        else:
            a = self.heap_top
            self.heap_top += n
            if self.heap_top > HEAP_HI:
                raise MemoryError('guest heap exhausted')
        self.allocs[a] = n
        return a

    def free(self, a):
        if a == 0: return
        n = self.allocs.pop(a, None)
        if n is None:
            print(f'warning: free of unknown {a:#x}', file=sys.stderr)
            return
        self.free_lists.setdefault(n, []).append(a)

    # --------------------------------------------------------------- imports
    def _bind_imports(self):
        b = lief.MachO.parse(VOICED).at(0)
        data_syms = {}
        for bi in b.bindings:
            name = bi.symbol.name
            addr = bi.address
            # iPhone OS 3 binaries carry local relocations in __nl_symbol_ptr with no symbol
            # name. They already hold the right value; putting a thunk there corrupts data.
            if not name:
                continue
            if name in DATA_IMPORTS:
                if name not in data_syms:
                    data_syms[name] = self._make_data_import(name)
                self.w32(addr, data_syms[name])
            else:
                if name not in self.thunks:
                    t = THUNK + 4 * len(self.thunk_names)
                    self.thunks[name] = t
                    self.thunk_names.append(name)
                self.w32(addr, self.thunks[name])
        # host-side thunks used as callbacks
        for name in ('host_outnotify', 'host_return'):
            t = THUNK + 4 * len(self.thunk_names)
            self.thunks[name] = t
            self.thunk_names.append(name)

    def _patch_arm_stubs(self):
        """iPhone OS 3 reaches its imports through `__symbol_stub4`: three words of ARM code
        per import, `ldr ip, [pc]` then `ldr pc, [ip]` then the pointer. Called from Thumb with
        `blx`, that double indirection trips the emulator up, so each stub is replaced with a
        single `ldr pc, [pc, #-4]` and its thunk address — the same shortcut the recompiled
        engine takes when it maps a stub address straight onto an import."""
        if IMAGE.stub_stride != 12:
            return
        for addr, name in IMAGE.stub_names.items():
            thunk = self.thunks.get(name)
            if thunk is None:
                continue
            self.wb(addr, struct.pack('<II', 0xe51ff004, thunk))

    def _make_data_import(self, name):
        if name == '__DefaultRuneLocale':
            a = self.static(3200)
            import ctypes
            # runetype bits from host libc via ctypes isXXX (Darwin _CTYPE_* masks)
            libc = ctypes.CDLL(None)
            CT = dict(A=0x100, C=0x200, D=0x400, G=0x800, L=0x1000, P=0x2000, S=0x4000, U=0x8000, X=0x10000, B=0x20000, R=0x40000)
            rt = []
            for c in range(256):
                m = 0
                if c < 128:
                    ch = chr(c)
                    if ch.isalpha(): m |= CT['A']
                    if c < 32 or c == 127: m |= CT['C']
                    if ch.isdigit(): m |= CT['D'] | 0  # digit value in low bits
                    if 33 <= c <= 126: m |= CT['G']
                    if ch.islower(): m |= CT['L']
                    if 33 <= c <= 126 and not ch.isalnum(): m |= CT['P']
                    if c in (9, 10, 11, 12, 13, 32): m |= CT['S']
                    if ch.isupper(): m |= CT['U']
                    if ch in '0123456789abcdefABCDEF': m |= CT['X']
                    if c in (9, 32): m |= CT['B']
                    if 32 <= c <= 126: m |= CT['R']
                    if ch.isdigit(): m |= c - 48
                    elif ch in 'abcdef': m |= c - 87
                    elif ch in 'ABCDEF': m |= c - 55
                rt.append(m)
            self.wb(a, b'RuneMagA'.ljust(8, b'\0'))
            self.wb(a + 8, b'NONE'.ljust(32, b'\0'))
            self.wb(a + 52, struct.pack('<256I', *rt))
            self.wb(a + 52 + 1024, struct.pack('<256i', *[ord(chr(c).lower()) if c < 128 else c for c in range(256)]))
            self.wb(a + 52 + 2048, struct.pack('<256i', *[ord(chr(c).upper()) if c < 128 else c for c in range(256)]))
            return a
        if name in ('___stderrp', '___stdoutp'):
            # iPhone OS 3's engine imports stdout as well as stderr; both are FILE *
            # variables, so each needs a pointer to a handle rather than a code thunk.
            a = self.static(4)
            handle = self.static(0x60)
            self.files[handle] = sys.stderr if name == '___stderrp' else sys.stdout
            if name == '___stderrp':
                self.stderr_handle = handle
            self.w32(a, handle)
            return a
        return self.static(64)

    # ----------------------------------------------------------- execution
    def _on_bad_mem(self, uc, access, addr, size, value, ud):
        pc = uc.reg_read(UC_ARM_REG_PC)
        print(f'!! unmapped access {access} at {addr:#x} size {size} pc={pc:#x} lr={uc.reg_read(UC_ARM_REG_LR):#x}', file=sys.stderr)
        return False

    def _on_block(self, uc, addr, size, ud):
        thumb = uc.reg_read(UC_ARM_REG_CPSR) >> 5 & 1
        self.blocks.add(addr | thumb)

    def reg(self, r): return self.uc.reg_read(r)

    def args(self, n):
        """Fetch n 32-bit args (r0-r3 then stack)."""
        regs = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
        sp = self.reg(UC_ARM_REG_SP)
        out = []
        for i in range(n):
            out.append(self.reg(regs[i]) if i < 4 else self.r32(sp + 4 * (i - 4)))
        return out

    def _on_thunk(self, uc, addr, size, ud):
        idx = (addr - THUNK) // 4
        name = self.thunk_names[idx]
        if name == 'host_return':
            uc.emu_stop()
            self.pending = ('return',)
            return
        fn = getattr(self, 'hle' + name, None)
        if fn is None:
            uc.emu_stop()
            self.pending = ('missing', name)
            return
        try:
            r = fn()
        except GuestCall as gc:
            # needs re-entrant guest execution: stop and let driver handle
            uc.emu_stop()
            self.pending = ('reentrant', name, gc)
            return
        except GuestExit as e:
            uc.emu_stop()
            self.pending = ('exit', str(e))
            return
        if r is not None:
            if isinstance(r, tuple):
                uc.reg_write(UC_ARM_REG_R0, r[0] & 0xffffffff)
                uc.reg_write(UC_ARM_REG_R1, r[1] & 0xffffffff)
            else:
                uc.reg_write(UC_ARM_REG_R0, r & 0xffffffff)
        if self.pending_jump is not None:
            uc.reg_write(UC_ARM_REG_PC, self.pending_jump)
            self.pending_jump = None
        # else fall through to 'bx lr' at thunk

    pending_jump = None

    def call(self, fn, *args):
        """Call guest function fn (thumb bit included) with 32-bit args."""
        uc = self.uc
        saved = {r: uc.reg_read(r) for r in (UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC)} if False else None
        sp = self.call_sp if hasattr(self, 'call_sp') else STACK_HI - 0x100
        regs = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
        stack_args = list(args[4:])
        sp -= 4 * len(stack_args)
        sp &= ~7
        for i, v in enumerate(stack_args):
            self.w32(sp + 4 * i, v)
        for i, v in enumerate(args[:4]):
            uc.reg_write(regs[i], v & 0xffffffff)
        uc.reg_write(UC_ARM_REG_SP, sp)
        uc.reg_write(UC_ARM_REG_LR, self.thunks['host_return'])
        start = fn
        while True:
            self.pending = None
            uc.emu_start(start, 0xffffffff)
            p = self.pending
            if p is None:
                raise RuntimeError(f'emulation stopped unexpectedly at pc={uc.reg_read(UC_ARM_REG_PC):#x}')
            if p[0] == 'return':
                return uc.reg_read(UC_ARM_REG_R0)
            if p[0] == 'missing':
                raise NotImplementedError(f'HLE missing: {p[1]} (lr={uc.reg_read(UC_ARM_REG_LR):#x})')
            if p[0] == 'exit':
                raise RuntimeError('guest exit: ' + p[1])
            if p[0] == 'reentrant':
                gc = p[2]
                lr = uc.reg_read(UC_ARM_REG_LR)
                ctx = uc.context_save()
                sp_now = uc.reg_read(UC_ARM_REG_SP)
                old = getattr(self, 'call_sp', None)
                self.call_sp = sp_now - 0x40
                r = gc.run(self)
                if old is None: del self.call_sp
                else: self.call_sp = old
                uc.context_restore(ctx)
                uc.reg_write(UC_ARM_REG_R0, (r or 0) & 0xffffffff)
                start = lr
                continue

    # -------------------------------------------------------------- libc HLE
    def hle_malloc(self): return self.malloc(self.args(1)[0])
    def hle_calloc(self):
        n, s = self.args(2); a = self.malloc(n * s); self.wb(a, b'\0' * (n * s)); return a
    def hle_realloc(self):
        p, n = self.args(2)
        a = self.malloc(n)
        if p:
            old = self.allocs.get(p, 0)
            self.wb(a, self.rb(p, min(old, n)))
            self.free(p)
        return a
    def hle_free(self): self.free(self.args(1)[0]); return 0
    def hle_malloc_size(self): return self.allocs.get(self.args(1)[0], 0)

    def hle___maskrune(self):
        """Darwin's isalpha() and friends call this outside the ASCII fast path:
        __maskrune(c, f) is the character's runetype bits masked with f. iPhone OS 3's
        engine imports it; iOS 4's does not."""
        ch, f = self.args(2)
        ch = ch - (1 << 32) if ch >> 31 else ch
        t = 0
        if 0 <= ch < 128:
            c = chr(ch)
            if c.isalpha(): t |= 0x100
            if ch < 32 or ch == 127: t |= 0x200
            if c.isdigit(): t |= 0x400
            if 33 <= ch <= 126: t |= 0x800
            if c.islower(): t |= 0x1000
            if 33 <= ch <= 126 and not c.isalnum(): t |= 0x2000
            if ch in (9, 10, 11, 12, 13, 32): t |= 0x4000
            if c.isupper(): t |= 0x8000
            if c in '0123456789abcdefABCDEF': t |= 0x10000
            if ch in (9, 32): t |= 0x20000
            if 32 <= ch <= 126: t |= 0x40000
            if c.isdigit(): t |= ch - 48
            elif c in 'abcdef': t |= ch - 87
            elif c in 'ABCDEF': t |= ch - 55
        return t & f

    def hle_memcpy(self):
        d, s, n = self.args(3); self.wb(d, self.rb(s, n)); return d
    hle_memmove = hle_memcpy
    def hle___memcpy_chk(self):
        d, s, n, _ = self.args(4); self.wb(d, self.rb(s, n)); return d
    hle___memmove_chk = hle___memcpy_chk
    def hle_memset(self):
        d, c, n = self.args(3); self.wb(d, bytes([c & 0xff]) * n); return d
    def hle___memset_chk(self):
        d, c, n, _ = self.args(4); self.wb(d, bytes([c & 0xff]) * n); return d
    def hle_memcmp(self):
        a, b, n = self.args(3); x, y = self.rb(a, n), self.rb(b, n)
        for i in range(n):
            if x[i] != y[i]: return x[i] - y[i]
        return 0
    def hle_memchr(self):
        a, c, n = self.args(3); i = self.rb(a, n).find(bytes([c & 0xff])); return a + i if i >= 0 else 0
    def hle_strlen(self): return len(self.rstr(self.args(1)[0]))
    def hle_strcmp(self):
        a, b = self.args(2); x, y = self.rstr(a), self.rstr(b)
        return (x > y) - (x < y)
    def hle_strncmp(self):
        a, b, n = self.args(3); x, y = self.rstr(a, n)[:n], self.rstr(b, n)[:n]
        return (x > y) - (x < y)
    def hle_strcpy(self):
        d, s = self.args(2); self.wb(d, self.rstr(s) + b'\0'); return d
    def hle___strcpy_chk(self):
        d, s, _ = self.args(3); self.wb(d, self.rstr(s) + b'\0'); return d
    def hle_strncpy(self):
        d, s, n = self.args(3); x = self.rstr(s, n)[:n]; self.wb(d, x + b'\0' * (n - len(x))); return d
    def hle___strncpy_chk(self):
        d, s, n, _ = self.args(4); x = self.rstr(s, n)[:n]; self.wb(d, x + b'\0' * (n - len(x))); return d
    def hle_strlcpy(self):
        d, s, n = self.args(3); x = self.rstr(s)
        if n: self.wb(d, x[:n - 1] + b'\0')
        return len(x)
    def hle_strcat(self):
        d, s = self.args(2); l = len(self.rstr(d)); self.wb(d + l, self.rstr(s) + b'\0'); return d
    def hle___strcat_chk(self):
        d, s, _ = self.args(3); l = len(self.rstr(d)); self.wb(d + l, self.rstr(s) + b'\0'); return d
    def hle_strncat(self):
        d, s, n = self.args(3); l = len(self.rstr(d)); self.wb(d + l, self.rstr(s, n)[:n] + b'\0'); return d
    def hle_strchr(self):
        a, c = self.args(2); s = self.rstr(a); c &= 0xff
        if c == 0: return a + len(s)
        i = s.find(bytes([c])); return a + i if i >= 0 else 0
    def hle_strrchr(self):
        a, c = self.args(2); s = self.rstr(a); c &= 0xff
        if c == 0: return a + len(s)
        i = s.rfind(bytes([c])); return a + i if i >= 0 else 0
    def hle_strstr(self):
        a, b = self.args(2); i = self.rstr(a).find(self.rstr(b)); return a + i if i >= 0 else 0
    def hle_strpbrk(self):
        a, b = self.args(2); s, set_ = self.rstr(a), set(self.rstr(b))
        for i, c in enumerate(s):
            if c in set_: return a + i
        return 0
    def hle_strspn(self):
        a, b = self.args(2); s, set_ = self.rstr(a), set(self.rstr(b)); i = 0
        while i < len(s) and s[i] in set_: i += 1
        return i
    def _strtol(self, signed):
        p, endp, base = self.args(3); s = self.rstr(p).decode('latin1')
        i = 0
        while i < len(s) and s[i] in ' \t\n\r\f\v': i += 1
        neg = False
        if i < len(s) and s[i] in '+-': neg = s[i] == '-'; i += 1
        if base in (0, 16) and s[i:i + 2].lower() == '0x': i += 2; base = 16
        elif base == 0 and s[i:i + 1] == '0': base = 8
        elif base == 0: base = 10
        v = 0; st = i
        while i < len(s) and s[i].isalnum() and int(s[i], 36) < base: v = v * base + int(s[i], 36); i += 1
        if endp: self.w32(endp, p + (i if i > st else 0))
        v = -v if neg else v
        if signed: v = max(-2**31, min(2**31 - 1, v))
        return v & 0xffffffff
    def hle_strtol(self): return self._strtol(True)
    def hle_strtoul(self): return self._strtol(False)
    def hle_atoi(self):
        s = self.rstr(self.args(1)[0]).decode('latin1').strip(); i = 0
        if s[:1] in '+-': i = 1
        while i < len(s) and s[i].isdigit(): i += 1
        try: return int(s[:i]) & 0xffffffff
        except ValueError: return 0
    def hle___tolower(self):
        c = self.args(1)[0]; return ord(chr(c).lower()) if c < 128 else c
    def hle___toupper(self):
        c = self.args(1)[0]; return ord(chr(c).upper()) if c < 128 else c

    def hle___divsi3(self):
        a, b = [x - (1 << 32) if x & 0x80000000 else x for x in self.args(2)]
        if b == 0: return 0
        q = abs(a) // abs(b); return -q if (a < 0) != (b < 0) else q
    def hle___modsi3(self):
        a, b = [x - (1 << 32) if x & 0x80000000 else x for x in self.args(2)]
        if b == 0: return 0
        r = abs(a) % abs(b); return -r if a < 0 else r
    def hle___udivsi3(self):
        a, b = self.args(2); return a // b if b else 0
    def hle___umodsi3(self):
        a, b = self.args(2); return a % b if b else 0
    def hle_floor(self):
        lo, hi = self.args(2); d = struct.unpack('<d', struct.pack('<II', lo, hi))[0]
        return struct.unpack('<II', struct.pack('<d', math.floor(d)))
    def hle_lroundf(self):
        f = struct.unpack('<f', struct.pack('<I', self.args(1)[0]))[0]
        return int(math.copysign(math.floor(abs(f) + 0.5), f))

    def hle_pthread_mutex_lock(self): return 0
    hle_pthread_mutex_unlock = hle_pthread_mutex_lock
    hle_pthread_mutex_init = hle_pthread_mutex_lock
    hle_pthread_mutex_destroy = hle_pthread_mutex_lock
    def hle_pthread_once(self):
        once, fn = self.args(2)
        if self.r32(once) != 0x30b1bcba + 1:
            self.w32(once, 0x30b1bcba + 1)
            raise GuestCall(lambda emu: emu.call(fn))
        return 0
    def hle_pthread_key_create(self):
        k, d = self.args(2); self.keys = getattr(self, 'keys', {}); n = len(self.keys) + 1; self.keys[n] = 0; self.w32(k, n); return 0
    def hle_pthread_getspecific(self): return getattr(self, 'keys', {}).get(self.args(1)[0], 0)
    def hle_pthread_setspecific(self):
        k, v = self.args(2); self.keys[k] = v; return 0
    def hle_pthread_self(self): return 0x1234

    def hle_setjmp(self):
        buf = self.args(1)[0]
        regs = [UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9,
                UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_SP, UC_ARM_REG_LR]
        for i, r in enumerate(regs):
            self.w32(buf + 4 * i, self.reg(r))
        for i in range(8):
            self.wb(buf + 40 + 8 * i, struct.pack('<Q', self.uc.reg_read(UC_ARM_REG_D8 + i)))
        return 0
    def hle_longjmp(self):
        buf, val = self.args(2)
        regs = [UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9,
                UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_SP, UC_ARM_REG_LR]
        for i, r in enumerate(regs):
            self.uc.reg_write(r, self.r32(buf + 4 * i))
        for i in range(8):
            self.uc.reg_write(UC_ARM_REG_D8 + i, struct.unpack('<Q', self.rb(buf + 40 + 8 * i, 8))[0])
        self.pending_jump = self.r32(buf + 36)
        return val or 1

    def hle_qsort(self):
        base, n, size, cmp = self.args(4)
        def run(emu):
            elems = [emu.rb(base + i * size, size) for i in range(n)]
            tmp = emu.malloc(size * 2)
            def c(x, y):
                emu.wb(tmp, x); emu.wb(tmp + size, y)
                r = emu.call(cmp, tmp, tmp + size)
                return r - (1 << 32) if r & 0x80000000 else r
            # stable merge sort (matches BSD qsort semantics well enough for a total order)
            elems.sort(key=functools.cmp_to_key(c))
            emu.free(tmp)
            emu.wb(base, b''.join(elems))
            return 0
        raise GuestCall(run)

    def hle___assert_rtn(self):
        f, file, line, expr = self.args(4)
        raise GuestExit(f'assert {self.rstr(expr)} {self.rstr(file)}:{line}')
    def hle_abort(self): raise GuestExit('abort')
    def hle_exit(self): raise GuestExit('exit')

    # stdio / files
    def _new_handle(self, obj):
        h = self.static(0x60) if False else self.malloc(0x60)
        self.files[h] = obj
        return h
    def hle_fopen(self):
        p, m = self.args(2)
        path = self.rstr(p).decode('utf-8', 'surrogateescape')
        mode = self.rstr(m).decode('utf-8', 'surrogateescape')
        try:
            f = open(path, mode.replace('t', '') if 'b' in mode else mode + 'b')
        except OSError:
            return 0
        return self._new_handle(f)
    def hle_fclose(self):
        h = self.args(1)[0]; f = self.files.pop(h, None)
        if f and f not in (sys.stderr,): f.close()
        self.free(h); return 0
    def hle_fread(self):
        buf, sz, n, h = self.args(4); d = self.files[h].read(sz * n); self.wb(buf, d); return len(d) // sz if sz else 0
    def hle_fwrite(self):
        buf, sz, n, h = self.args(4)
        f = self.files[h]; d = self.rb(buf, sz * n)
        if f is sys.stderr: self.log.append(d.decode('latin1'))
        else: f.write(d)
        return n
    def hle_fseek(self):
        h, off, whence = self.args(3); off = off - (1 << 32) if off & 0x80000000 else off
        self.files[h].seek(off, whence); return 0
    def hle_ftell(self): return self.files[self.args(1)[0]].tell()
    def hle_ferror(self): return 0
    def hle_fflush(self): return 0
    def hle_fileno(self):
        h = self.args(1)[0]; f = self.files[h]
        self.fdmap = getattr(self, 'fdmap', {}); fd = 10 + len(self.fdmap); self.fdmap[fd] = f.name; return fd
    def _stat_into(self, path, buf):
        st = os.stat(path)
        b = bytearray(108)
        struct.pack_into('<iHH', b, 0, 0, 0o100644, 1)
        struct.pack_into('<q', b, 60, st.st_size)
        struct.pack_into('<i', b, 76, 4096)
        self.wb(buf, b)
    def hle_stat(self):
        p, buf = self.args(2)
        try: self._stat_into(self.rstr(p).decode('utf-8', 'surrogateescape'), buf); return 0
        except OSError: return 0xffffffff
    def hle_fstat(self):
        fd, buf = self.args(2); self._stat_into(self.fdmap[fd], buf); return 0
    def hle_open(self):
        p, fl = self.args(2); path = self.rstr(p).decode('utf-8', 'surrogateescape')
        if not os.path.exists(path): return 0xffffffff
        self.fdmap = getattr(self, 'fdmap', {}); fd = 10 + len(self.fdmap); self.fdmap[fd] = path; return fd
    def hle_close(self): return 0
    def hle_mmap(self):
        addr, ln, prot, flags, fd, offlo, offhi = self.args(7)
        a = self.malloc(ln)
        with open(self.fdmap[fd], 'rb') as f:
            f.seek(offlo); d = f.read(ln)
        self.wb(a, d + b'\0' * (ln - len(d)) if len(d) < ln else d)
        return a
    def hle_munmap(self): self.free(self.args(1)[0]); return 0
    def hle_sysconf(self): return 4096
    def hle_ftime(self):
        buf = self.args(1)[0]; self.wb(buf, b'\0' * 12); return 0
    def hle_times(self):
        buf = self.args(1)[0]; self.wb(buf, b'\0' * 16); return 0

    # printf family
    def _format(self, fmt, argfetch):
        out = bytearray(); i = 0
        while i < len(fmt):
            c = fmt[i]
            if c != 0x25: out.append(c); i += 1; continue
            j = i + 1
            while j < len(fmt) and chr(fmt[j]) in '-+ #0': j += 1
            flags = fmt[i + 1:j].decode()
            width = ''
            if j < len(fmt) and fmt[j] == 0x2a: width = str(argfetch()); j += 1
            while j < len(fmt) and chr(fmt[j]).isdigit(): width += chr(fmt[j]); j += 1
            prec = None
            if j < len(fmt) and fmt[j] == 0x2e:
                j += 1; prec = ''
                if j < len(fmt) and fmt[j] == 0x2a: prec = str(argfetch()); j += 1
                while j < len(fmt) and chr(fmt[j]).isdigit(): prec += chr(fmt[j]); j += 1
            ln = ''
            while j < len(fmt) and chr(fmt[j]) in 'hlLqjzt': ln += chr(fmt[j]); j += 1
            conv = chr(fmt[j]); j += 1
            spec = '%' + flags + width + ('.' + prec if prec is not None else '')
            if conv == '%': out += b'%'
            elif conv in 'di':
                v = argfetch()
                if ln in ('ll', 'q'): v |= argfetch() << 32; v = v - (1 << 64) if v >> 63 else v
                else: v = v - (1 << 32) if v & 0x80000000 else v
                if ln == 'h': v = ((v & 0xffff) ^ 0x8000) - 0x8000
                out += (spec + 'd') .__mod__(v).encode()
            elif conv in 'uxXo':
                v = argfetch()
                if ln in ('ll', 'q'): v |= argfetch() << 32
                if ln == 'h': v &= 0xffff
                out += (spec + conv).__mod__(v).encode()
            elif conv == 'c': out += (spec + 'c').__mod__(argfetch() & 0xff).encode('latin1')
            elif conv == 's':
                p = argfetch(); s = self.rstr(p).decode('latin1') if p else '(null)'
                out += (spec + 's').__mod__(s).encode('latin1')
            elif conv == 'p': out += ('0x%x' % argfetch()).encode()
            elif conv in 'feEgG':
                lo = argfetch(); hi = argfetch()
                out += (spec + conv).__mod__(struct.unpack('<d', struct.pack('<II', lo, hi))[0]).encode()
            else: out += b'?'
            i = j
        return bytes(out)
    def _fetcher(self, first_arg_index):
        idx = [first_arg_index]
        def f():
            v = self.args(idx[0] + 1)[idx[0]]; idx[0] += 1; return v
        return f
    def _valist(self, p):
        cur = [p]
        def f():
            v = self.r32(cur[0]); cur[0] += 4; return v
        return f
    def hle_sprintf(self):
        d, fmt = self.args(2); s = self._format(self.rstr(fmt), self._fetcher(2)); self.wb(d, s + b'\0'); return len(s)
    def hle___sprintf_chk(self):
        d, _, _, fmt = self.args(4); s = self._format(self.rstr(fmt), self._fetcher(4)); self.wb(d, s + b'\0'); return len(s)
    def hle_snprintf(self):
        d, n, fmt = self.args(3); s = self._format(self.rstr(fmt), self._fetcher(3))
        if n: self.wb(d, s[:n - 1] + b'\0')
        return len(s)
    def hle_vsnprintf(self):
        d, n, fmt, va = self.args(4); s = self._format(self.rstr(fmt), self._valist(va))
        if n: self.wb(d, s[:n - 1] + b'\0')
        return len(s)
    def hle_fprintf(self):
        h, fmt = self.args(2); s = self._format(self.rstr(fmt), self._fetcher(2)); self.log.append(s.decode('latin1')); return len(s)
    def hle_printf(self):
        fmt = self.args(1)[0]; s = self._format(self.rstr(fmt), self._fetcher(1)); self.log.append(s.decode('latin1')); return len(s)
    def hle_putchar(self): return self.args(1)[0]
    def hle_fputc(self): return self.args(1)[0]

    # CFDictionary with C-string keys (only used by voiced's mapping cache)
    # --- what the iOS 5 and later platform layers add: attribute-based mutexes,
    # fortified string/printf forms, and CFStrings used as dictionary keys
    hle_pthread_mutexattr_init = hle_pthread_mutex_lock
    hle_pthread_mutexattr_settype = hle_pthread_mutex_lock
    hle_pthread_mutexattr_destroy = hle_pthread_mutex_lock
    hle_pthread_mutex_trylock = hle_pthread_mutex_lock
    def hle_getpagesize(self): return 4096
    def _memset_pattern(self, size):
        d, pat, n = self.args(3)
        p = self.rb(pat, size)
        if n: self.wb(d, (p * (n // size + 1))[:n])
        return 0
    def hle_memset_pattern16(self): return self._memset_pattern(16)
    def hle_memset_pattern8(self): return self._memset_pattern(8)
    def hle_memset_pattern4(self): return self._memset_pattern(4)
    def hle_strlcat(self):
        d, s, n = self.args(3)
        cur, add = self.rstr(d), self.rstr(s)
        if n > len(cur) + 1:
            self.wb(d + len(cur), add[:n - len(cur) - 1] + b'\0')
        return len(cur) + len(add)
    def hle___strlcpy_chk(self):
        d, s, n, _ = self.args(4); x = self.rstr(s)
        if n: self.wb(d, x[:n - 1] + b'\0')
        return len(x)
    def hle___strlcat_chk(self):
        d, s, n, _ = self.args(4)
        cur, add = self.rstr(d), self.rstr(s)
        if n > len(cur) + 1:
            self.wb(d + len(cur), add[:n - len(cur) - 1] + b'\0')
        return len(cur) + len(add)
    def hle___snprintf_chk(self):
        d, n, _flags, _dstlen, fmt = self.args(5)
        x = self._format(self.rstr(fmt), self._fetcher(5))
        if n: self.wb(d, x[:n - 1] + b'\0')
        return len(x)
    def hle___vsnprintf_chk(self):
        d, n, _flags, _dstlen, fmt, va = self.args(6)
        x = self._format(self.rstr(fmt), self._valist(va))
        if n: self.wb(d, x[:n - 1] + b'\0')
        return len(x)
    def _arg64(self, i):
        a = self.args(i + 2)
        return a[i] | (a[i + 1] << 32)
    def _ret64(self, v):
        v &= (1 << 64) - 1
        self.uc.reg_write(UC_ARM_REG_R1, v >> 32)
        return v & 0xffffffff
    def hle___divdi3(self):
        a, b = s64(self._arg64(0)), s64(self._arg64(2))
        return self._ret64(0 if b == 0 else int(a / b) if a * b < 0 else a // b)
    def hle___moddi3(self):
        a, b = s64(self._arg64(0)), s64(self._arg64(2))
        q = 0 if b == 0 else (int(a / b) if a * b < 0 else a // b)
        return self._ret64(a - b * q if b else 0)
    def hle___udivdi3(self):
        a, b = self._arg64(0), self._arg64(2)
        return self._ret64(a // b if b else 0)
    def hle___umoddi3(self):
        a, b = self._arg64(0), self._arg64(2)
        return self._ret64(a % b if b else 0)

    def hle___divmodsi4(self):
        a, b, rem = self.args(3)
        a, b = s32(a), s32(b)
        q, r = (0, 0) if b == 0 else (int(a / b) if a * b < 0 else a // b, a - b * (int(a / b) if a * b < 0 else a // b))
        if rem: self.w32(rem, r)
        return q & 0xffffffff
    def hle___udivmodsi4(self):
        a, b, rem = self.args(3)
        if rem: self.w32(rem, a % b if b else 0)
        return (a // b) if b else 0
    def hle___stack_chk_fail(self):
        raise NotImplementedError('guest stack check failed')
    def hle_CFStringCreateWithCString(self):
        _alloc, cstr, _enc = self.args(3)
        if not cstr: return 0
        d = self.rstr(cstr)
        a = self.malloc(len(d) + 1); self.wb(a, d + b'\0')
        return a
    def hle_CFRelease(self):
        a = self.args(1)[0]
        if a in self.allocs: self.free(a)
        return 0
    def hle_CFRetain(self): return self.args(1)[0]
    def hle_CFStringHasPrefix(self):
        a, b = self.args(2)
        return 1 if self.rstr(a).startswith(self.rstr(b)) else 0
    def hle_CFStringGetCStringPtr(self): return self.args(2)[0]
    def hle_CFStringGetLength(self): return len(self.rstr(self.args(1)[0]))
    def hle_CFEqual(self):
        a, b = self.args(2); return 1 if self.rstr(a) == self.rstr(b) else 0

    def hle_CFDictionaryCreateMutable(self):
        self.dicts = getattr(self, 'dicts', {}); h = self.malloc(16); self.dicts[h] = {}; return h
    def hle_CFDictionaryGetValue(self):
        d, k = self.args(2); return self.dicts[d].get(self.rstr(k), 0)
    def hle_CFDictionarySetValue(self):
        d, k, v = self.args(3); self.dicts[d][self.rstr(k)] = v; return 0
    def hle_CFDictionaryRemoveValue(self):
        d, k = self.args(2); self.dicts[d].pop(self.rstr(k), None); return 0

    # ---------------------------------------------------------- VE callback
    def hlehost_outnotify(self):
        a, b, ud, msg = self.args(4)
        ev = self.r32(msg)
        od = self.r32(msg + 8)
        self.events.append(ev)
        if ev == 8:  # OUTBUFREQ
            self.w32(od + 4, self.pcm_cap)
            self.w32(od + 8, self.pcm_buf)
            self.w32(od + 0xc, 0x24 * 32)
            self.w32(od + 0x10, self.mrk_buf)
        elif ev == 0x10:  # OUTBUFDONE
            n = self.r32(od + 4)
            self.out_pcm += self.rb(self.r32(od + 8), n)
            m = self.r32(od + 0xc)
            mb = self.r32(od + 0x10)
            for k in range(m // 0x24 if m < 0x24 * 64 else 0):
                self.markers.append(struct.unpack('<9I', self.rb(mb + 0x24 * k, 0x24)))
            self.bufdone.append((n, m))
        return 0


class GuestCall(Exception):
    def __init__(self, fn):
        self.fn = fn
    def run(self, emu):
        return self.fn(emu)


DATA_IMPORTS = {'___stderrp', '___stdoutp', '__DefaultRuneLocale', '___CFConstantStringClassReference', '_kCFAllocatorDefault',
                '_kCFAllocatorNull', '_kCFBooleanFalse', '_kCFBooleanTrue', '_kCFNull', '_kCFRunLoopCommonModes',
                '_kCFRunLoopDefaultMode', '_kCFTypeArrayCallBacks', '_kCFTypeDictionaryKeyCallBacks',
                '_kCFTypeDictionaryValueCallBacks', '_kCFTypeSetCallBacks', '_kCFURLFileDirectoryContents',
                '_kVSErrorDomain', '_kVSFrameworkPath', '_kVSKeywordIndexDidChangeNotification',
                '_kVSLogBundlePlistExtension', '_kVSServerRecognitionErrorCodeKey',
                '_kVSServerRecognitionErrorNotification', '_kVSServerRecognitionPreparedNotification',
                '_kVSServerRecognitionResultsKey', '_kVSServerRecognitionResultsNotification',
                '_kVSServerRecognitionStartedNotification', '_kVSServerSpeechContinuedNotification',
                '_kVSServerSpeechErrorCodeKey', '_kVSServerSpeechFinishedKey', '_kVSServerSpeechMarkCharLengthKey',
                '_kVSServerSpeechMarkCharOffsetKey', '_kVSServerSpeechMarkStartedNotification',
                '_kVSServerSpeechMarkTypeKey', '_kVSServerSpeechPausedNotification',
                '_kVSServerSpeechStartedNotification', '_kVSServerSpeechStoppedNotification',
                '_kVSSpeechTextClassAttribute', '__kCFSystemVersionBuildVersionKey', '___ActiveLogOptions',
                '_NDR_record', '_mach_task_self_', '_CPIntegerMethods', '_CPStringMethods', '_NXArgc', '_NXArgv',
                '_environ', '___progname'}


def load_broker(emu, lang):
    """Builds the broker object VoiceServices hands the engine, as its own daemon does."""
    ldir = f'{TTS}/{lang}'
    raw = open(f'{ldir}/broker.hdr', 'rb').read()
    dv = None
    body = raw
    if raw.startswith(b'defaultvoice:'):
        nl = raw.index(b'\n')
        dv = raw[13:nl]
        body = raw[nl + 1:]
    hdr = emu.malloc(len(body) + 1); emu.wb(hdr, body + b'\0')
    dva = 0
    if dv:
        dva = emu.malloc(len(dv) + 1); emu.wb(dva, dv + b'\0')
    paths = []
    for p in (ldir, f'{TTS}/common'):
        a = emu.malloc(len(p) + 1); emu.wb(a, p.encode() + b'\0'); paths.append(a)
    broker = GENERATIONS[GEN]['broker']
    obj = emu.malloc(broker['size'])
    emu.wb(obj, b'\0' * broker['size'])
    for i, v in enumerate([hdr, hdr, dva, 0xffffffff, len(body), 2]):
        emu.w32(obj + 4 * i, v)
    if broker['inline_paths']:                    # iOS 7 keeps the directories in the object
        emu.w32(obj + 0x18, paths[0]); emu.w32(obj + 0x1c, paths[1])
    else:
        pa = emu.malloc(8); emu.w32(pa, paths[0]); emu.w32(pa + 4, paths[1])
        emu.w32(obj + 0x18, pa)
    return obj, (dv.decode() if dv else None)


def s32(v): return v - (1 << 32) if v & 0x80000000 else v


def s64(v): return v - (1 << 64) if v & (1 << 63) else v


def synth(lang, text, out_wav=None, voice=None, trace=False, rate=None):
    emu = Emu(trace_blocks=trace)
    emu.events = []; emu.bufdone = []
    emu.pcm_cap = 0x2000
    emu.pcm_buf = emu.malloc(emu.pcm_cap)
    emu.mrk_buf = emu.malloc(0x24 * 32)
    broker, dv = load_broker(emu, lang)
    inst = emu.malloc(0x2c)
    emu.wb(inst, b'\0' * 0x2c)
    emu.w16(inst, 0x520)
    emu.w32(inst + 4, emu.r32(broker))
    emu.w32(inst + 8, IFACE_HEAP)
    emu.w32(inst + 0x10, IFACE_CRIT)
    emu.w32(inst + 0x18, IFACE_STREAM)
    emu.w32(inst + 0x1c, IFACE_MAP)
    emu.w32(inst + 0x20, broker)
    hs = emu.malloc(8)
    r = emu.call(VE_INITIALIZE | 1, inst, hs)
    print('ve_ttsInitialize ->', hex(r), file=sys.stderr)
    if r: print(''.join(emu.log)[-3000:], file=sys.stderr); return None
    h0, h1 = emu.r32(hs), emu.r32(hs + 4)
    # languages
    nlang = emu.malloc(4); emu.w32(nlang, 0)
    r = emu.call(VE_GETLANGLIST | 1, h0, h1, 0, nlang)
    n = emu.r16(nlang)
    langs = emu.malloc(0x106 * max(n, 1)); emu.w16(nlang, n)
    r = emu.call(VE_GETLANGLIST | 1, h0, h1, langs, nlang)
    lname = emu.rstr(langs).decode()
    print('languages:', n, lname, file=sys.stderr)
    nv = emu.malloc(4); emu.w32(nv, 0)
    r = emu.call(VE_GETVOICELIST | 1, h0, h1, langs, 0, 0, nv)
    n = emu.r16(nv)
    vl = emu.malloc(0x282 * max(n, 1)); emu.w16(nv, n)
    r = emu.call(VE_GETVOICELIST | 1, h0, h1, langs, 0, vl, nv)
    voices = [emu.rstr(vl + 0x282 * i + 0x100).decode() for i in range(emu.r16(nv))]
    print('voices:', voices, 'default', dv, file=sys.stderr)
    voice = voice or dv or voices[0]
    ph = emu.malloc(8)
    r = emu.call(VE_OPEN | 1, h0, h1, 0, 0, ph, 0)
    print('ve_ttsOpen ->', hex(r), file=sys.stderr)
    i0, i1 = emu.r32(ph), emu.r32(ph + 4)
    params = emu.malloc(0x84 * 4); emu.wb(params, b'\0' * 0x84 * 4)
    emu.w32(params, 7); emu.wb(params + 4, lname.encode() + b'\0')
    emu.w32(params + 0x84, 8); emu.wb(params + 0x88, voice.encode() + b'\0')
    emu.w32(params + 0x18c, 0xc); emu.w16(params + 0x190, 1)
    emu.sample_rate = 0
    for code, hz in SAMPLE_RATES:
        emu.w32(params + 0x108, 1); emu.w16(params + 0x10c, code)
        r = emu.call(VE_SETPARAMLIST | 1, i0, i1, params, 4)
        if r == 0:
            emu.sample_rate = hz
            break
    print(f've_ttsSetParamList -> {r:#x} at {emu.sample_rate} Hz', file=sys.stderr)
    if rate:
        emu.wb(params, b'\0' * 0x84); emu.w32(params, 3); emu.w16(params + 4, rate)
        print('rate ->', hex(emu.call(VE_SETPARAMLIST | 1, i0, i1, params, 1)), file=sys.stderr)
    rules = f'{TTS}/{lang}/user_rules.txt'
    if os.path.exists(rules):
        d = open(rules, 'rb').read()
        rb = emu.malloc(len(d)); emu.wb(rb, d)
        hres = emu.malloc(8)
        r = emu.call(VE_RESOURCELOAD | 1, i0, i1, emu.static(64) if False else emu_str(emu, 'application/x-vocalizer-rettt+text'), len(d), rb, hres)
        print('ve_ttsResourceLoad ->', hex(r), file=sys.stderr)
    od = emu.malloc(8)
    emu.w32(od, 0x5555)  # user data
    emu.w32(od + 4, emu.thunks['host_outnotify'])
    r = emu.call(VE_SETOUTDEVICE | 1, i0, i1, od)
    print('ve_ttsSetOutDevice ->', hex(r), file=sys.stderr)
    tb = text.encode('utf-16-le')
    ta = emu.malloc(len(tb) + 1); emu.wb(ta, tb + b'\0')
    it = emu.malloc(12); emu.w32(it, 0); emu.w32(it + 4, len(tb)); emu.w32(it + 8, ta)
    import time; t = time.time()
    r = emu.call(VE_PROCESS | 1, i0, i1, it)
    print(f've_ttsProcessText2Speech -> {r:#x} in {time.time()-t:.1f}s, {len(emu.out_pcm)} bytes pcm, events {sorted(set(emu.events))}', file=sys.stderr)
    if r and r != 0x80000807:
        print(''.join(emu.log)[-3000:], file=sys.stderr)
    if emu.trace is not None:
        with open(os.environ['CV_TRACE'], 'w') as f:
            for a, r0, r1, r2, r3 in emu.trace:
                f.write(f'{a:08x} {r0:08x} {r1:08x} {r2:08x} {r3:08x}\n')
        print(f'trace: {len(emu.trace)} blocks -> {os.environ["CV_TRACE"]}', file=sys.stderr)
    if out_wav:
        w = wave.open(out_wav, 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(emu.sample_rate or 16000)
        w.writeframes(bytes(emu.out_pcm)); w.close()
    emu.voices = voices
    return emu


def emu_str(emu, s):
    a = emu.malloc(len(s) + 1); emu.wb(a, s.encode() + b'\0'); return a


if __name__ == '__main__':
    lang = sys.argv[1] if len(sys.argv) > 1 else 'en-US'
    text = sys.argv[2] if len(sys.argv) > 2 else 'Hello! This is Samantha, from iOS four.'
    out = sys.argv[3] if len(sys.argv) > 3 else f'reference_{lang}.wav'
    synth(lang, text, out)
