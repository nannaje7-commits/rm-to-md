"""Read the load image. Translation does not depend on symbols or section headers."""
from dataclasses import dataclass
import struct

PAGE = 4096
IMAGE_LIMIT = 0xC0000000
ELF_HEADER = struct.Struct("<16sHHIQQQIHHHHHH")
PROGRAM_HEADER = struct.Struct("<IIQQQQQQ")


@dataclass(frozen=True)
class Segment:
    flags: int
    offset: int
    address: int
    filesz: int
    memsz: int


class Elf:
    def __init__(self, data):
        self.data = data
        if len(data) < ELF_HEADER.size:
            raise ValueError("truncated ELF header")
        ident, kind, arch, version, self.entry, phoff, _, _, ehsize, entsize, count, *_ = ELF_HEADER.unpack_from(data)
        if ident[:7] != b"\x7fELF\x02\x01\x01" or arch != 183 or version != 1:
            raise ValueError("expected a little-endian ELF64 AArch64 executable")
        if kind != 2:
            raise ValueError("RTM requires a static ET_EXEC image (PIE and shared objects are unsupported)")
        if ehsize != ELF_HEADER.size or entsize != PROGRAM_HEADER.size or not count or phoff + count * entsize > len(data):
            raise ValueError("invalid ELF program header table")
        self.phnum = count
        self.phdr = 0
        self.segments = []
        for i in range(count):
            tag, flags, off, va, _, filesz, memsz, align = PROGRAM_HEADER.unpack_from(data, phoff + i * entsize)
            if tag in (2, 3):
                raise ValueError("dynamic linking is unsupported (PT_DYNAMIC or PT_INTERP)")
            if tag != 1:
                continue
            if filesz > memsz or (filesz and off + filesz > len(data)):
                raise ValueError("invalid PT_LOAD file extent")
            if not memsz:
                continue
            if va < PAGE or va + memsz > IMAGE_LIMIT or flags & ~7 or flags & 3 == 3:
                raise ValueError("unsupported PT_LOAD address or permissions (writable code is unsupported)")
            if align > 1 and (align & (align - 1) or (va - off) % align):
                raise ValueError("invalid PT_LOAD alignment")
            if off <= phoff and phoff + count * entsize <= off + filesz:
                self.phdr = va + phoff - off
            self.segments.append(Segment(flags, off, va, filesz, memsz))
        self.segments.sort(key=lambda s: s.address)
        for left, right in zip(self.segments, self.segments[1:]):
            if (left.address + left.memsz + PAGE - 1) // PAGE > right.address // PAGE:
                raise ValueError("overlapping PT_LOAD pages are unsupported")
        if self.entry % 4 or not any(s.flags & 1 and s.address <= self.entry and
                                     self.entry + 4 <= s.address + s.filesz for s in self.segments):
            raise ValueError("entry is outside aligned file-backed executable code")

    def code(self):
        for seg in self.segments:
            if seg.flags & 1:
                first = (seg.address + 3) & ~3
                for pc in range(first, seg.address + seg.filesz - 3, 4):
                    yield pc, struct.unpack_from("<I", self.data, seg.offset + pc - seg.address)[0]
