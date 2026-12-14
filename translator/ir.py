"""Small lowering vocabulary. Integer expressions have explicit guest widths."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Insn:
    lines: tuple = ()
    target: int | str | None = None
    condition: str | None = None
    stop: bool = False


def stmt(*lines):
    return Insn(tuple(line for line in lines if line))


def bits(word, lo, count):
    return (word >> lo) & ((1 << count) - 1)


def signed(value, width):
    sign = 1 << (width - 1)
    return (value ^ sign) - sign


def number(value):
    return f"0x{value & ((1 << 64) - 1):x}ULL"


def uint(width):
    return f"u{width}"


def cast(width, expr):
    return f"({uint(width)})({expr})"


def reg(idx, width=64, sp=False):
    if idx == 31 and not sp:
        return "0ULL" if width == 64 else "0U"
    return f"r{idx}" if width == 64 else cast(width, f"r{idx}")


def put(idx, width, expr, sp=False):
    if idx == 31 and not sp:
        # A discarded load can still fault.
        return f"(void)({expr});"
    return f"r{idx} = {cast(width, expr)};"


def extend(value, option):
    width = 8 << (option & 3)
    if option & 4:
        return f"(u64)(i{width})({value})"
    return cast(width, value)


def shifted(value, kind, amount, width):
    if not amount:
        return value
    if kind == 3:
        return f"ror{width}({value}, {amount})"
    if kind == 2:
        return f"({uint(width)})((i{width})({value}) >> {amount})"
    op = ("<<", ">>")[kind]
    return f"(({uint(width)})({value}) {op} {amount})"


CONDITIONS = ("zf", "!zf", "cf", "!cf", "nf", "!nf", "vf", "!vf",
              "(cf && !zf)", "(!cf || zf)", "nf == vf", "nf != vf",
              "(!zf && nf == vf)", "(zf || nf != vf)", "1", "1")


def arithmetic(rd, width, left, right, sub, flags, carry=False, sp=False):
    typ = uint(width)
    operator = "-" if sub else "+"
    lines = [f"{typ} a = {left}, b = {right};"]
    adjust = ""
    if carry:
        lines.append(f"{typ} extra = {'!cf' if sub else 'cf'};")
        adjust = f" {operator} extra"
    lines.append(f"{typ} result = a {operator} b{adjust};")
    if flags:
        cexpr = "a >= b" if sub else "result < a"
        if carry:
            cexpr = "(a > b || (a == b && !extra))" if sub else "(result < a || (extra && result == a))"
        vsign = "(a ^ b)" if sub else "~(a ^ b)"
        lines.extend([f"nf = result >> {width - 1};", "zf = result == 0;",
                      f"cf = {cexpr};", f"vf = ({vsign} & (a ^ result)) >> {width - 1};"])
    lines.append(put(rd, width, "result", sp))
    return stmt(*lines)


def rotate(value, rot, size):
    mask = (1 << size) - 1
    return ((value >> rot) | (value << (size - rot))) & mask


def bit_masks(n, imms, immr, width, logical):
    length = ((n << 6) | (~imms & 63)).bit_length() - 1
    if length < 1 or (1 << length) > width:
        return None
    size = 1 << length
    s, r = imms % size, immr % size
    if logical and s == size - 1:
        return None
    w = rotate((1 << (s + 1)) - 1, r, size)
    t = (1 << ((s - r) % size + 1)) - 1
    repeat = ((1 << width) - 1) // ((1 << size) - 1)
    return w * repeat, t * repeat
