"""Jump ahead in side-effect-free A64 loops with a proven affine bit recurrence."""
from collections.abc import Callable
from dataclasses import dataclass
from .ir import bit_masks, bits, reg, rotate


@dataclass
class BitOp:
    dest: int
    sources: tuple
    apply: Callable[..., int]


def bit_op(w, width):
    """Every admitted operation is affine over GF(2), including its constant."""
    if (32 << (w >> 31)) != width:
        return None
    rd, rn, rm = w & 31, bits(w, 5, 5), bits(w, 16, 5)
    mask = (1 << width) - 1
    shift = bits(w, 10, 6)
    if w & 0x1f000000 == 0x0a000000 and shift < width:
        code, kind, invert = bits(w, 29, 2), bits(w, 22, 2), bits(w, 21, 1)
        if code != 2 and not (code == 1 and rn == 31):
            return None
        def logical(a, b):
            if kind == 0:
                b = (b << shift) & mask
            elif kind == 1:
                b >>= shift
            elif kind == 2:
                b = (((b ^ (1 << (width-1))) - (1 << (width-1))) >> shift) & mask
            else:
                b = rotate(b, shift, width)
            return a ^ b ^ (mask if invert else 0)
        return BitOp(rd, (rn, rm), logical)
    if w & 0x1f800000 == 0x12000000:
        code = bits(w, 29, 2)
        masks = bit_masks(bits(w, 22, 1), shift, bits(w, 16, 6), width, True)
        if not masks or code == 3 or rd == 31:  # flag writes and SP are separate state
            return None
        const = masks[0]
        fn = (lambda a: a & const, lambda a: a | const, lambda a: a ^ const)[code]
        return BitOp(rd, (rn,), fn)
    if w & 0x7fa00000 == 0x13800000 and bits(w, 22, 1) == w >> 31 and shift < width:
        return BitOp(rd, (rn, rm), lambda a, b: ((a << (width-shift)) | (b >> shift)) & mask)
    if w & 0x1f800000 == 0x13000000 and bits(w, 22, 1) == w >> 31:
        immr, opc = bits(w, 16, 6), bits(w, 29, 2)
        if max(immr, shift) >= width or opc == 3:
            return None
        write, top = bit_masks(w >> 31, shift, immr, width, False)
        keep = write & top
        def field(a):
            return rotate(a, immr, width) & keep
        if opc == 0:
            return BitOp(rd, (rn,), lambda a: field(a) | ((-(a >> shift & 1)) & (mask ^ top)))
        if opc == 1:
            return BitOp(rd, (rn, rd), lambda a, old: field(a) | (old & (mask ^ keep)))
        return BitOp(rd, (rn,), field)
    if w & 0x1f800000 == 0x12800000:
        opc, pos = bits(w, 29, 2), 16*bits(w, 21, 2)
        if pos >= width or opc == 1:
            return None
        val = bits(w, 5, 16) << pos
        if opc == 3:
            return BitOp(rd, (rd,), lambda a: (a & ~(65535 << pos)) | val)
        return BitOp(rd, (), lambda: val ^ (mask if opc == 0 else 0))
    return None


def apply(columns, value):
    result = 0
    while value:
        lowest = value & -value
        result ^= columns[lowest.bit_length()-1]
        value ^= lowest
    return result


class JumpTables:
    def __init__(self):
        self.blob = bytearray()
        self.offsets = {}

    def add(self, columns, bias, count_bits):
        key = (tuple(columns), bias, count_bits)
        if key not in self.offsets:
            size = 8 if len(columns) <= 64 else 16
            self.blob.extend(bytes(-len(self.blob) % size))
            self.offsets[key] = len(self.blob)
            for _ in range(count_bits):
                for value in (*columns, bias):
                    self.blob.extend(value.to_bytes(size, "little"))
                # Composition of (A, b) with itself is (A*A, A*b XOR b).
                bias ^= apply(columns, bias)
                columns = [apply(columns, value) for value in columns]
        return self.offsets[key]


def summarize(body, tables):
    words = body[:-1]
    branch = body[-1]
    conditional = branch & 0xff00001f == 0x54000001
    compare = words[-1]
    if conditional and compare & 0x7fe0fc1f == 0x6b00001f:
        counter, bound = bits(compare,5,5), bits(compare,16,5)
        cw = 32 << (compare >> 31)
        words = words[:-1]
        set_flags = False
    elif conditional and compare & 0x7f800000 == 0x71000000:
        counter, bound, cw = compare & 31, 31, 32 << (compare >> 31)
        set_flags = True
    elif branch & 0x7f000000 == 0x35000000:  # CBNZ, binding the count register directly
        counter, bound, cw = branch & 31, 31, 32 << (branch >> 31)
        set_flags = False
    else:
        return None
    if counter == 31 or counter == bound:
        return None
    steps, ops, written, live_in = [], [], set(), set()
    width = 0
    for i, w in enumerate(words):
        if w == 0xd503201f:
            continue
        if w & 0x1f800000 == 0x11000000:
            touches_flags = bool(w & 1 << 29)
            if (w & 31 != counter or bits(w,5,5) != counter or (32 << (w >> 31)) != cw or
                    bits(w,10,13) != 1 or touches_flags != (set_flags and i == len(words)-1)):
                return None
            steps.append(-1 if w & 1 << 30 else 1)
            continue
        width = width or (32 << (w >> 31))
        op = bit_op(w, width)
        if op is None or op.dest in (counter, bound, 31):
            return None
        reads = set(op.sources) - {31}
        if counter in reads:
            return None
        live_in |= reads - written
        written.add(op.dest)
        ops.append(op)
    if len(steps) != 1 or not (live_in & written) or len(live_in) > 2:
        return None
    state = sorted(live_in)
    dimension = width * len(state)
    mask = (1 << width)-1
    def iteration(packed):
        values = {r: (packed >> (width*i)) & mask for i,r in enumerate(state)}
        values[31] = 0
        for op in ops:
            values[op.dest] = op.apply(*(values[r] for r in op.sources))
        return sum(values[r] << (width*i) for i,r in enumerate(state))
    bias = iteration(0)
    columns = [iteration(1 << bit) ^ bias for bit in range(dimension)]
    offset = tables.add(columns, bias, cw)
    typ = "u64" if dimension <= 64 else "u128"
    pack = " | ".join(f"(({typ}){reg(r,width)} << {width*i})" for i,r in enumerate(state))
    step = steps[0]
    c, end = reg(counter,cw), reg(bound,cw)
    delta = f"{end} - {c}" if step == 1 else f"{c} - {end}"
    # Preserve the final iteration literally. It defines all non-carried
    # temporaries, W zero extension and the precise terminal NZCV.
    lines = ["{", f"u{cw} skip = (u{cw})({delta} - 1U);", "if (skip >= 4096) {",
             f"{typ} value = jump{typ[1:]}(jump_data + {offset}, {dimension}, {pack}, skip);"]
    for i,r in enumerate(state):
        if r in written:
            lines.append(f"r{r} = (u{width})(value >> {width*i});")
    lines += [f"r{counter} = (u{cw})({end} {'-' if step == 1 else '+'} 1U);", "}", "}"]
    return lines


def linear_loops(region, tables):
    result = {}
    for pc, op in region.ops:
        dest = op.target
        if not isinstance(dest, int) or not region.start <= dest < pc or pc-dest > 192:
            continue
        first = (dest-region.start) // 4
        last = (pc-region.start) // 4
        if any(insn.stop or insn.target is not None for _, insn in region.ops[first:last]):
            continue
        body = [region.words[at] for at in range(dest, pc+4, 4)]
        lines = summarize(body, tables)
        if lines:
            result[dest] = lines
    return result
