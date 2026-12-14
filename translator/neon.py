"""Integer Advanced SIMD. 128-bit vector expressions lower to AMD64 SSE."""
from .ir import bits, number, put, reg, stmt


def neon(w):
    rd, rn, rm = bits(w, 0, 5), bits(w, 5, 5), bits(w, 16, 5)
    q, size = bits(w, 30, 1), bits(w, 22, 2)
    lane = 8 << size
    wide = 128 if q else 64
    unsigned = bits(w, 29, 1)

    def dest(expr):
        if not q:
            expr = f"(vu64)(u128)({expr}) & (vu64){{UINT64_MAX, 0}}"
        return stmt(f"q{rd} = (u128)({expr});")

    def lanes(r, sign="u"):
        return f"((v{sign}{lane})q{r})" if q else f"((h{sign}{lane})(u64)q{r})"

    def write_lanes(expr):
        return stmt(f"q{rd} = (u{wide})({expr});")

    def vector_op(op, sign="u"):
        return write_lanes(f"{lanes(rn, sign)} {op} {lanes(rm, sign)}")

    # Scalar FMOV copies bits, zeroing the rest of the vector on a SIMD write.
    op = w & 0xfffffc00
    if op in (0x1e270000, 0x9e670000):
        return stmt(f"q{rd} = {reg(rn, 64 if w >> 31 else 32)};")
    if op in (0x1e260000, 0x9e660000):
        return stmt(put(rd, 64 if w >> 31 else 32, f"q{rn}"))

    if op in (0x1e204000, 0x1e604000):
        scalar = 32 if op == 0x1e204000 else 64
        return stmt(f"q{rd} = (u{scalar})q{rn};")
    if w & 0xffe0fc00 == 0x5e000400:  # scalar DUP (element)
        imm = bits(w, 16, 5)
        if not imm or imm == 16:
            return None
        size = (imm & -imm).bit_length() - 1
        return stmt(f"q{rd} = ((vu{8 << size})q{rn})[{imm >> (size+1)}];")
    if w & 0xff800400 in (0x5f000400, 0x7f000400) and bits(w, 16, 7) >= 64:
        shift = 128 - bits(w, 16, 7)
        opcode = bits(w, 11, 5)
        if opcode == 0:
            if unsigned and shift == 64:
                return stmt(f"q{rd} = 0;")
            return stmt(f"q{rd} = (u64)(({'u64' if unsigned else 'i64'})q{rn} >> {min(shift, 63)});")
        if opcode == 10 and not unsigned:
            return stmt(f"q{rd} = (u64)q{rn} << {64-shift};")

    # Permutations use constant shuffle indices, visible to the host compiler.
    permute = w & 0xbf20fc00
    if permute in (0x0e003800, 0x0e007800, 0x0e001800, 0x0e005800, 0x0e002800, 0x0e006800):
        count, half = wide // lane, 128 // lane
        if count < 2:
            return None
        second = bits(w, 14, 1)
        family = bits(w, 12, 2)
        if family == 3:  # ZIP
            indices = [(i//2 + second * count//2) + (i%2) * half for i in range(count)]
        elif family == 1:  # UZP
            indices = [(half if i >= count//2 else 0) + 2*(i % (count//2)) + second for i in range(count)]
        else:  # TRN
            indices = [(i//2)*2 + second + (i%2)*half for i in range(count)]
        mask = ", ".join(map(str, indices + [0] * (half - count)))
        return dest(f"__builtin_shufflevector((vu{lane})q{rn}, (vu{lane})q{rm}, {mask})")
    reverse = w & 0xbf3ffc00
    if reverse in (0x0e200800, 0x2e200800, 0x0e201800):
        group = {0x0e200800: 64, 0x2e200800: 32, 0x0e201800: 16}[reverse] // lane
        if group < 2:
            return None
        mask = ", ".join(str(i ^ (group - 1)) for i in range(128 // lane))
        return dest(f"__builtin_shufflevector((vu{lane})q{rn}, (vu{lane})q{rn}, {mask})")
    long_op = w & 0x9f20fc00
    if long_op in (0x0e20c000, 0x0e208000, 0x0e20a000) and lane < 64:
        sign = "u" if unsigned else "i"
        count, outlane = 64 // lane, 2*lane
        def extend_half(r):
            subseq = ", ".join(f"((v{sign}{lane})q{r})[{i + q*count}]" for i in range(count))
            return f"(vu{outlane}){{{subseq}}}"
        lines = [f"vu{outlane} a = {extend_half(rn)}, b = {extend_half(rm)};"]
        if long_op == 0x0e20c000:
            lines.append(f"q{rd} = (u128)(a * b);")
        else:
            opchar = "+" if long_op == 0x0e208000 else "-"
            lines.append(f"q{rd} = (u128)((vu{outlane})q{rd} {opchar} a * b);")
        return stmt(*lines)

    op = w & 0x9f20fc00
    if op == 0x0e209400 and lane < 64:  # MLA/MLS
        return dest(f"(vu{lane})q{rd} {'-' if unsigned else '+'} (vu{lane})q{rn} * (vu{lane})q{rm}")
    if w & 0xdfe0fc00 == 0x5ee08400:  # scalar ADD/SUB D
        return stmt(f"q{rd} = (u64)q{rn} {'-' if unsigned else '+'} (u64)q{rm};")
    if op in (0x0e20a400, 0x0e20ac00) and lane < 64:  # MAXP/MINP
        typ, count = f"v{'u' if unsigned else 'i'}{lane}", wide // lane
        cmp = ">" if op == 0x0e20a400 else "<"
        select = [f"({v}[{i}] {cmp} {v}[{i+1}] ? {v}[{i}] : {v}[{i+1}])"
                  for v in ("a", "b") for i in range(0, count, 2)]
        return stmt(f"{typ} a = ({typ})q{rn}, b = ({typ})q{rm};",
                    f"q{rd} = (u128)({typ}){{" + ", ".join(select) + "};")
    if w & 0xbf80fc00 == 0x0f008400:  # SHRN, SHRN2
        imm = bits(w, 16, 7)
        if not 8 <= imm < 64:
            return None
        lane = 1 << (imm.bit_length() - 1)
        terms = [f"(u{lane})(a[{i}] >> {2*lane-imm})" for i in range(64 // lane)]
        narrow = f"(u128)(vu{lane}){{" + ", ".join(terms) + "}"
        result = f"((u128)(u64)q{rd}) | (({narrow}) << 64)" if q else narrow
        return stmt(f"vu{lane*2} a = (vu{lane*2})q{rn};", f"q{rd} = {result};")
    if op == 0x0e201c00:
        a, b, d = ((f"((vu8)q{i})" if q else f"((u64)q{i})") for i in (rn, rm, rd))
        value = (f"{a} & {b}", f"{a} & ~{b}", f"{a} | {b}", f"{a} | ~{b}",
                 f"{a} ^ {b}", f"({d} & {a}) | (~{d} & {b})",
                 f"({b} & {a}) | (~{b} & {d})", f"(~{b} & {a}) | ({b} & {d})")
        return dest(value[unsigned * 4 + size])
    if op in (0x0e208400, 0x0e209c00, 0x0e203400, 0x0e203c00, 0x0e208c00):
        if lane == 64 and (not q or op == 0x0e209c00):
            return None
        if op == 0x0e208400:
            return vector_op("-" if unsigned else "+")
        if op == 0x0e209c00:
            return None if unsigned else vector_op("*")
        if op == 0x0e208c00:
            if unsigned:
                return vector_op("==")
            return dest(f"(((vu{lane})q{rn} & (vu{lane})q{rm}) != (vu{lane}){{0}})")
        return vector_op(">" if op == 0x0e203400 else ">=", "u" if unsigned else "i")

    if w & 0xbffffc00 == 0x0e205800:  # CNT, population count per byte
        counts = ", ".join(f"__builtin_popcount((unsigned)a[{i}])" for i in range(wide // 8))
        return stmt(f"vu8 a = (vu8)q{rn};", f"q{rd} = (u128)(vu8){{{counts}}};")
    if w & 0xbf3ffc00 == 0x0e31b800 and lane <= 32 and (q or lane != 32):
        return stmt(f"vu{lane} a = (vu{lane})q{rn};",
                    f"q{rd} = (u{lane})(" + " + ".join(f"(u64)a[{i}]" for i in range(wide // lane)) + ");")
    if w & 0xfffffc00 == 0x5ef1b800:
        return stmt(f"q{rd} = (u64)((q{rn} >> 64) + q{rn});")
    if w & 0xbf20fc00 == 0x0e20bc00 and (lane != 64 or q):
        count = wide // lane
        terms = [f"(u{lane})((u64){v}[{i}] + {v}[{i+1}])" for v in ("a", "b") for i in range(0, count, 2)]
        return stmt(f"vu{lane} a = (vu{lane})q{rn}, b = (vu{lane})q{rm};",
                    f"q{rd} = (u128)(vu{lane}){{" + ", ".join(terms) + "};")

    if w & 0x9fe08400 == 0x0e000400:
        imm5, imm4 = bits(w, 16, 5), bits(w, 11, 4)
        if imm5 == 0:
            return None
        size = (imm5 & -imm5).bit_length() - 1
        lane = 8 << size
        if lane > 64:
            return None
        index = imm5 >> (size + 1)
        a = f"((vu{lane})q{rn})[{index}]"
        if unsigned and q:  # INS (element)
            return stmt(f"vu{lane} a = (vu{lane})q{rd};",
                        f"a[{index}] = ((vu{lane})q{rn})[{imm4 >> size}];", f"q{rd} = (u128)a;")
        if unsigned:
            return None
        if imm4 in (0, 1) and (lane != 64 or q):
            value = a if imm4 == 0 else reg(rn, 64 if lane == 64 else 32)
            return dest(f"((vu{lane}){{0}} + (u{lane})({value}))")
        if imm4 == 3 and q:
            return stmt(f"vu{lane} a = (vu{lane})q{rd};", f"a[{index}] = {reg(rn)};", f"q{rd} = (u128)a;")
        if imm4 in (5, 7):
            dest_width = 64 if q else 32
            if (imm4 == 5 and lane >= dest_width or imm4 == 7 and (lane == 64) != bool(q)):
                return None
            value = f"(i{lane})({a})" if imm4 == 5 else a
            return stmt(put(rd, dest_width, value))
    if w & 0x9ff80c00 == 0x0f000400:  # MOVI/MVNI/ORR/BIC
        imm = bits(w, 16, 3) << 5 | bits(w, 5, 5)
        mode = bits(w, 12, 4)
        if mode < 8:
            unit, value = 32, imm << ((mode // 2) * 8)
        elif mode < 12:
            unit, value = 16, imm << (((mode - 8) // 2) * 8)
        elif mode < 14:
            shift = 8 * (mode - 11)
            unit, value = 32, ((imm + 1) << shift) - 1
        elif mode == 14:
            unit, value = 8, imm
            if unsigned:
                unit, value = 64, sum(255 << (8*i) for i in range(8) if imm & 1 << i)
        else:
            return None
        value *= ((1 << 64) - 1) // ((1 << unit) - 1)
        if unsigned and mode != 14:
            value ^= (1 << 64) - 1
        full = number(value)
        if q:
            full = f"(((u128){full} << 64) | {full})"
        if mode < 12 and mode & 1:
            full = f"q{rd} {'&' if unsigned else '|'} {full}"
        return dest(full)
    if w & 0x9f800400 == 0x0f000400:
        imm = bits(w, 16, 7)
        if imm < 8:
            return None
        lane = 1 << (imm.bit_length() - 1)
        if lane == 64 and not q:
            return None
        opcode = bits(w, 11, 5)
        if opcode == 10 and not unsigned:
            return write_lanes(f"{lanes(rn)} << {imm - lane}")
        if opcode == 0:
            shift = 2 * lane - imm
            if shift == lane:
                if unsigned:
                    return dest("0")
                shift -= 1
            return write_lanes(f"{lanes(rn, 'u' if unsigned else 'i')} >> {shift}")
    if w & 0xbfe08400 == 0x2e000000:  # EXT across a pair of vectors.
        shift = bits(w, 11, 4) * 8
        if shift >= wide:
            return None
        if not shift:
            return dest(f"q{rn}")
        return dest(f"((u{wide})q{rn} >> {shift}) | ((u{wide})q{rm} << {wide-shift})")
    if w & 0xbf3ffc00 == 0x0e209800 and (lane != 64 or q):
        return dest(f"((vu{lane})q{rn} == (vu{lane}){{0}})")
    return None
