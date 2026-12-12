"""Loads a `voiced` Mach-O (ARMv7) and exposes the facts the recompiler needs.

The layout is read from the Mach-O itself, so the same code handles the engine
from iOS 4, iOS 5, iOS 6 and iOS 7.
"""
import struct

import lief

LAZY_SECTIONS = ('__la_symbol_ptr', '__lazy_symbol')


class Image:
    def __init__(self, path):
        self.path = path
        self.raw = open(path, 'rb').read()
        b = lief.MachO.parse(path).at(0)
        self.macho = b

        segs = [s for s in b.segments if s.name not in ('__PAGEZERO', '__LINKEDIT') and s.virtual_size]
        self.image_lo = min(s.virtual_address for s in segs)
        self.image_hi = max(s.virtual_address + s.virtual_size for s in segs)
        self.mem = bytearray(self.image_hi - self.image_lo)
        for s in segs:
            off = s.virtual_address - self.image_lo
            self.mem[off:off + s.file_size] = self.raw[s.file_offset:s.file_offset + s.file_size]
        # segments as (vm addr, file offset, file size), for the runtime's own loader
        self.segments = [(s.virtual_address, s.file_offset, s.file_size) for s in segs]

        sections = {}
        for s in b.sections:
            sections.setdefault(s.name, []).append(s)
        text = sections['__text'][0]
        self.text_lo = text.virtual_address
        self.text_hi = text.virtual_address + text.size
        # Two generations of import stubs. iOS 4 and later use `__symbolstub1`: one 4-byte
        # `ldr pc, [lazy ptr]` per pointer, reached indirectly. iPhone OS 3 uses the older
        # `__symbol_stub4`: 12 bytes of ARM code per pointer, called straight from Thumb with
        # `blx`. Either way the stubs sit in the same order as the pointers they load, so a
        # call landing in the section is a call to that import.
        stub = sections.get('__symbolstub1', [None])[0]
        self.stub_stride = 4
        if stub is None:
            stub = sections.get('__symbol_stub4', [None])[0]
            if stub is not None:
                self.stub_stride = 12
        self.stub_lo = stub.virtual_address if stub else 0
        self.stub_hi = (stub.virtual_address + stub.size) if stub else 0
        self.lazy_lo = 0
        for name in LAZY_SECTIONS:
            if name in sections:
                self.lazy_lo = sections[name][0].virtual_address
                break

        data_seg = [s for s in b.segments if s.name == '__DATA']
        self.data_lo = data_seg[0].virtual_address if data_seg else self.image_hi

        # Unnamed bindings are local relocations — iPhone OS 3 carries 93 of them in
        # __nl_symbol_ptr — and the addresses they name already hold the right value. Binding
        # them to an import would overwrite data with a stub address.
        self.binds = sorted((bi.address, bi.symbol.name) for bi in b.bindings if bi.symbol.name)
        by_addr = dict(self.binds)
        self.stub_names = {}
        for a in range(self.stub_lo, self.stub_hi, self.stub_stride):
            ptr = self.lazy_lo + (a - self.stub_lo) // self.stub_stride * 4
            if ptr in by_addr:
                self.stub_names[a] = by_addr[ptr]

        # Where code pointers (vtables, dispatch tables, static initialisers) may be found:
        # the read-only constants in __TEXT and the initialized parts of __DATA.
        self.data_ranges = []
        for s in b.sections:
            seg = s.segment.name if s.segment else ''
            if s.size and (s.name == '__const' or (seg == '__DATA' and s.name in
                                                   ('__data', '__cfstring', '__nl_symbol_ptr', '__mod_init_func'))):
                self.data_ranges.append((s.virtual_address, s.virtual_address + s.size))
        self.data_ranges.sort()

        self.symbols = {}
        for s in b.symbols:
            v = s.value
            if v and self.text_lo <= (v & ~1) < self.text_hi:
                self.symbols.setdefault(v & ~1, s.name)

    def bytes_at(self, addr, n):
        o = addr - self.image_lo
        return bytes(self.mem[o:o + n])

    def u32(self, addr):
        return struct.unpack_from('<I', self.mem, addr - self.image_lo)[0]

    def u16(self, addr):
        return struct.unpack_from('<H', self.mem, addr - self.image_lo)[0]

    def u8(self, addr):
        return self.mem[addr - self.image_lo]

    def in_image(self, addr, n=1):
        return self.image_lo <= addr and addr + n <= self.image_hi

    def is_code(self, addr):
        return self.text_lo <= addr < self.text_hi

    def symbol(self, name):
        """Address (Thumb bit cleared) of a defined symbol, e.g. '_ve_ttsInitialize'."""
        for a, n in self.symbols.items():
            if n == name:
                return a
        return None

    def data_words(self):
        """Every aligned 32-bit word in the data-ish sections (addr, value)."""
        seen = set()
        for lo, hi in self.data_ranges:
            lo = (lo + 3) & ~3
            for a in range(lo, hi - 3, 4):
                if a in seen:
                    continue
                seen.add(a)
                yield a, self.u32(a)
