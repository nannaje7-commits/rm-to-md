"""Version straight-line loops when all addresses of an induction stream fit."""
from dataclasses import dataclass
import re

from .ir import bits, signed


ACCESS = re.compile(r'\b(load|store)(8|16|32|64|128)\(mem,')
WRITE = re.compile(r'^r(\d+) = ')


@dataclass
class RangeLoop:
    guard: str
    body: list
    condition: str
    exit: int

    def emit(self, label):
        return [f"if ({self.guard}) {{", "do {", *self.body, f"}} while ({self.condition});",
                f"goto {label}{self.exit:x};", "}"]


def offsets(w, base):
    """Return offsets from the pre-instruction base, size in bytes and writeback."""
    if bits(w, 5, 5) != base:
        return None
    size = bits(w, 30, 2)
    if w & 0x3a000000 == 0x28000000:
        vector = bits(w, 26, 1)
        width = 1 << (size + 2 if vector else 3 if size == 2 else 2)
        move = signed(bits(w, 15, 7), 7) * width
        mode = bits(w, 23, 2)
        return (0 if mode == 1 else move), 2 * width, (move if mode in (1,3) else 0)
    if w & 0x3a000000 != 0x38000000:
        return None
    width = 16 if bits(w, 26, 1) and bits(w, 23, 1) else 1 << size
    if bits(w, 24, 1):
        return bits(w, 10, 12) * width, width, 0
    if bits(w, 21, 1):
        return None
    move, mode = signed(bits(w, 12, 9), 9), bits(w, 10, 2)
    return (0 if mode == 1 else move), width, (move if mode in (1,3) else 0)


def version(region, first, last, ptr, end, cond):
    if 31 in (ptr, end) or ptr == end:
        return None
    advance, lo, hi, refs = 0, 0, 0, 0
    body = []
    for pc, op in region.ops[first:last]:
        if op.stop or op.target is not None:
            return None
        w = region.words[pc]
        count = sum(bool(ACCESS.search(line)) for line in op.lines)
        stream = offsets(w, ptr) if count else None
        writes = [int(m[1]) for line in op.lines if (m := WRITE.match(line))]
        if end in writes:
            return None
        if stream:
            offset, size, move = stream
            lo = min(lo, advance + offset)
            hi = max(hi, advance + offset + size)
            # A loaded pointer can overwrite a base independently of writeback.
            if writes.count(ptr) != int(bool(move)) or move < 0:
                return None
            advance += move
            refs += count
        elif ptr in writes:
            if (w & 0xff8003ff != (0x91000000 | ptr << 5 | ptr)):
                return None
            advance += bits(w, 10, 12) << (12 * bits(w, 22, 1))
        lines = [ACCESS.sub(r'raw_\1\2(mem,', line) for line in op.lines] if stream else op.lines
        body.extend(["{", *lines, "}"])
    if not 0 < advance <= 4096 or not refs:
        return None
    a, b = f"r{ptr}", f"r{end}"
    guard = [f"{a} {'<' if cond == 1 else '<='} {b}", f"{b} <= VA_SIZE - {hi}"]
    if lo < 0:
        guard.append(f"{a} >= {-lo}")
    if cond == 1 and advance != 1:
        guard.append(f"({b} - {a}) % {advance} == 0")
    pc, back = region.ops[last]
    return RangeLoop(" && ".join(guard), body, back.condition, pc + 4)


def range_loops(region):
    result = {}
    for j, (pc, back) in enumerate(region.ops):
        w = region.words[pc]
        if (w & 0xff000010 != 0x54000000 or not isinstance(back.target, int) or
                not region.start <= back.target < pc or pc - back.target > 256 or pc + 4 >= region.end):
            continue
        cmpw = region.words[pc - 4]
        if cmpw & 0xffe0fc1f != 0xeb00001f:
            continue
        a, b, cond = bits(cmpw, 5, 5), bits(cmpw, 16, 5), w & 15
        first = (back.target - region.start) // 4
        candidates = []
        if cond in (1,3,9):  # CMP ptr,end / NE, LO, LS
            candidates.append((a,b))
        if cond in (1,2,8):  # CMP end,ptr / NE, HS, HI
            candidates.append((b,a))
        for ptr, end in candidates:
            loop = version(region, first, j, ptr, end, cond)
            if loop:
                result[back.target] = loop
                break
    return result
