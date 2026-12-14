"""If-convert short integer paths guarded by a strict register comparison."""
import re

from .ir import bits, reg


REGISTER = re.compile(r'\br(\d+)\b')
STRICT = {3: ("u", "<"), 8: ("u", ">"), 11: ("i", "<"), 12: ("i", ">")}


def taken_arm(region, start, join):
    """Clone a short, non-faulting chain into SSA temporaries."""
    values, lines = {}, []
    for pc in range(start, min(start + 24, region.end), 4):
        w = region.words[pc]
        op = region.ops[(pc - region.start) // 4][1]
        if w & 0xfc000000 == 0x14000000:
            return (values, lines) if op.target == join and values else None
        arithmetic = w & 0x1f200000 == 0x0b000000 or w & 0x1f800000 == 0x11000000
        logical = w & 0x1f000000 == 0x0a000000 and bits(w, 29, 2) != 3
        rd = w & 31
        if rd == 31 or op.stop or not (logical or (arithmetic and not bits(w, 29, 1))):
            return None
        name = f"taken_{pc:x}"
        # The ordinary decoder defines the exact W/X semantics of each clone.
        lines.extend([f"u64 {name};", "{"])
        for line in op.lines:
            def source(m):
                return values.get(int(m[1]), m[0])
            lhs = f"r{rd} = "
            if line.startswith(lhs):
                lines.append(f"{name} = " + REGISTER.sub(source, line[len(lhs):]))
            else:
                lines.append(REGISTER.sub(source, line))
        lines.append("}")
        values[rd] = name
    return None


def predicated_paths(region):
    rewrites, labels = {}, set()
    for i, (pc, _) in enumerate(region.ops[:-3]):
        cmp_word, cond, sub, back = (region.words[pc + j] for j in (0, 4, 8, 12))
        if (cmp_word & 0x7fe0fc1f != 0x6b00001f or sub | 31 != cmp_word or
                cond & 0xff000010 != 0x54000000 or cond & 15 not in STRICT or
                back & 0xff00001f != 0x54000001 or pc + 16 >= region.end):
            continue
        split = region.ops[i + 1][1].target
        join = region.ops[i + 3][1].target
        if not (region.start <= join < region.end and pc + 12 < split < region.end):
            continue
        arm = taken_arm(region, split, join)
        if not arm:
            continue
        values, lines = arm
        width = 32 << (cmp_word >> 31)
        sign, compare = STRICT[cond & 15]
        rd = sub & 31
        a, b = reg(bits(cmp_word, 5, 5), width), reg(bits(cmp_word, 16, 5), width)
        out = ["{", f"u{width} a = {a}, b = {b}, diff = a - b;",
               f"bool take = ({sign}{width})a {compare} ({sign}{width})b;", *lines]
        # Snapshot both choices before committing any destination. Each arm
        # leaves the architectural flags equal to those of the original CMP.
        dests = sorted(set(values) | ({rd} if rd != 31 else set()))
        for r in dests:
            false = "diff" if r == rd else f"r{r}"
            out.append(f"u64 selected_{r} = take ? {values.get(r, f'r{r}')} : {false};")
        out.extend(f"r{r} = selected_{r};" for r in dests)
        out.extend([f"nf = diff >> {width-1};", "zf = diff == 0;", "cf = a >= b;",
                    f"vf = ((a ^ b) & (a ^ diff)) >> {width-1};",
                    f"if (diff) goto L{join:x};", f"goto L{pc+16:x};", "}"])
        rewrites[pc] = out
        labels.add(pc + 16)
    return rewrites, labels
