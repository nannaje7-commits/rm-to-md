"""A64 base integer and control instructions, decoded from little-endian words."""
from .ir import (CONDITIONS, Insn, arithmetic, bit_masks, bits, cast, extend, number,
                 put, reg, shifted, signed, stmt)
from .memory import memory
from .neon import neon


def decode(pc, w):
    rd, rn, ra, rm = bits(w, 0, 5), bits(w, 5, 5), bits(w, 10, 5), bits(w, 16, 5)
    width = 64 if w >> 31 else 32
    n, m = reg(rn, width), reg(rm, width)
    cond = CONDITIONS[bits(w, 12, 4)]
    kind, amt = bits(w, 22, 2), bits(w, 10, 6)
    sub, flags = bool(w & 1 << 30), bool(w & 1 << 29)

    def immediate(lo, count, shift=0):
        return signed(bits(w, lo, count), count) << shift

    def result(expr):
        return stmt(put(rd, width, expr))

    def unknown():
        return Insn((f"bad_instruction({number(pc)}, 0x{w:08x}U);",), stop=True)

    if w & 0x7c000000 == 0x14000000:  # B, BL
        link = (put(30, 64, number(pc + 4)),) if w >> 31 else ()
        return Insn(link, pc + immediate(0, 26, 2))
    if w & 0xff000010 == 0x54000000:
        return Insn(target=pc + immediate(5, 19, 2), condition=CONDITIONS[w & 15])
    if w & 0x7e000000 == 0x34000000:
        return Insn(target=pc + immediate(5, 19, 2),
                    condition=f"{reg(rd, width)} {'!=' if w & 1 << 24 else '=='} 0")
    if w & 0x7e000000 == 0x36000000:
        bit = ((w >> 31) << 5) | bits(w, 19, 5)
        return Insn(target=pc + immediate(5, 14, 2),
                    condition=f"(({reg(rd)} >> {bit}) & 1) == {bits(w, 24, 1)}")
    branch = w & 0xfffffc1f
    if branch in (0xd61f0000, 0xd63f0000, 0xd65f0000):
        lines = [f"u64 dest = {reg(rn)};"]
        if branch == 0xd63f0000:
            lines.append(put(30, 64, number(pc + 4)))
        return Insn(tuple(lines), "dest")
    if w == 0xd4000001:
        return Insn(("reservation = 0;", "s->syscall_pending = true;"), number(pc + 4))
    if w in (0xd503201f, 0xd503203f, 0xd50320ff, 0xd503233f, 0xd503237f,
             0xd50323bf, 0xd50323ff, 0xd503241f, 0xd503245f, 0xd503249f, 0xd50324df, 0xd503251f):
        return stmt()  # Hints on a CPU without pointer authentication / BTI enforcement.
    if w & 0xfffff0ff in (0xd50330bf, 0xd503309f, 0xd50330df):
        return stmt('__atomic_thread_fence(__ATOMIC_SEQ_CST);')
    if w & 0xfffff0ff == 0xd503305f:
        return stmt("reservation = 0;")
    system = w & ~31
    if system in (0xd53bd040, 0xd51bd040):
        return stmt(put(rd, 64, "tls")) if system == 0xd53bd040 else stmt(f"tls = {reg(rd)};")
    if system == 0xd53b4200:
        return result("((u64)nf << 31) | ((u64)zf << 30) | ((u64)cf << 29) | ((u64)vf << 28)")
    if system == 0xd51b4200:
        return stmt(*[f"{flag} = ({reg(rd)} >> {pos}) & 1;" for pos, flag in enumerate(("vf","cf","zf","nf"), 28)])
    if system == 0xd53b00e0:  # DCZID_EL0: 4 << 4 bytes.
        return result("4")
    if system == 0xd50b7420:  # DC ZVA
        return stmt(f"u64 addr = {reg(rd)} & ~63ULL;",
                    *(f"store128(mem, addr + {off}, 0);" for off in range(0, 64, 16)), "reservation = 0;")
    if system == 0xd5380000:
        return result("0x410fd030U")  # Cortex-A53 identification for libc dispatch.
    if system in (0xd53be000, 0xd53be040):
        return result("1000000000ULL" if system == 0xd53be000 else "counter_ticks()")

    if w & 0x1f000000 == 0x10000000:  # ADR, ADRP
        offset = signed((bits(w, 5, 19) << 2) | bits(w, 29, 2), 21)
        value = (pc & ~4095) + (offset << 12) if w >> 31 else pc + offset
        return stmt(put(rd, 64, number(value)))
    if w & 0x1f800000 == 0x11000000:
        imm = bits(w, 10, 12) << (12 * bits(w, 22, 1))
        return arithmetic(rd, width, reg(rn, width, True), number(imm), sub, flags, sp=not flags)
    if w & 0x1f200000 == 0x0b000000 and kind != 3 and amt < width:
        return arithmetic(rd, width, n, shifted(m, kind, amt, width), sub, flags)
    if w & 0x1fe00000 == 0x0b200000 and bits(w, 10, 3) <= 4:
        operand = f"((u64)({extend(reg(rm), bits(w, 13, 3))}) << {bits(w, 10, 3)})"
        return arithmetic(rd, width, reg(rn, width, True), operand, sub, flags, sp=not flags)
    if w & 0x1fe0fc00 == 0x1a000000:
        return arithmetic(rd, width, n, m, sub, flags, carry=True)

    shifted_logic = w & 0x1f000000 == 0x0a000000 and amt < width
    imm_logic = w & 0x1f800000 == 0x12000000
    if shifted_logic or imm_logic:
        opc = bits(w, 29, 2)
        if imm_logic:
            masks = bit_masks(bits(w, 22, 1), amt, bits(w, 16, 6), width, True)
            if not masks:
                return unknown()
            rhs = number(masks[0])
        else:
            rhs = shifted(m, kind, amt, width)
            if w & 1 << 21:
                rhs = f"~({rhs})"
        expr = f"{n} {('&', '|', '^', '&')[opc]} ({rhs})"
        if opc == 3:
            return stmt(f"u{width} result = {expr};", f"nf = result >> {width - 1};",
                        "zf = result == 0;", "cf = 0;", "vf = 0;", put(rd, width, "result"))
        return stmt(put(rd, width, expr, sp=imm_logic))
    if w & 0x1f800000 == 0x12800000:
        opc, shift = bits(w, 29, 2), bits(w, 21, 2) * 16
        if shift >= width or opc == 1:
            return unknown()
        val = number(bits(w, 5, 16) << shift)
        if opc == 0:
            val = "~" + val
        if opc == 3:
            val = f"({reg(rd, width)} & ~{number(0xffff << shift)}) | {val}"
        return result(val)
    if w & 0x1f800000 == 0x13000000:
        opc, immr = bits(w, 29, 2), bits(w, 16, 6)
        if opc == 3 or bits(w, 22, 1) != w >> 31 or max(amt, immr) >= width:
            return unknown()
        wm, tm = bit_masks(w >> 31, amt, immr, width, False)
        low = f"ror{width}({n}, {immr}) & {number(wm & tm)}"
        if opc == 2:
            return result(low)
        if opc == 1:
            return result(f"({reg(rd, width)} & ~{number(wm & tm)}) | ({low})")
        return result(f"(-(({n} >> {amt}) & 1ULL) & ~{number(tm)}) | ({low})")
    if w & 0x7fa00000 == 0x13800000 and bits(w, 22, 1) == w >> 31 and amt < width:
        if rn == rm:
            return result(f"ror{width}({n}, {amt})")
        return result(f"({n} << {width - amt}) | ({m} >> {amt})" if amt else m)
    if w & 0x3fe00800 == 0x1a800000:
        other = ("{}", "({} + 1ULL)", "~{}", "(-{})")[bits(w, 30, 1) * 2 + bits(w, 10, 1)].format(m)
        return result(f"{cond} ? {n} : {other}")
    if w & 0x3fe00410 == 0x3a400000:  # CCMN, CCMP
        rhs = str(rm) if w & 1 << 11 else m
        calc = arithmetic(31, width, n, rhs, sub, True).lines
        other = [f"{f} = {bits(w, i, 1)};" for i, f in enumerate(("vf", "cf", "zf", "nf"))]
        return stmt(f"if ({cond}) {{", *calc, "} else {", *other, "}")

    if w & 0x7fe00000 == 0x1ac00000:
        op = bits(w, 10, 6)
        if op in (2, 3):
            return result(f"{'sdiv' if op == 3 else 'udiv'}{width}({n}, {m})")
        if op in (8, 9, 10, 11):
            return result(shifted(n, op - 8, f"({m} & {width - 1})", width))
    if w & 0x7fff0000 == 0x5ac00000:
        op = bits(w, 10, 6)
        if op == 0:
            return result(f"rbit{width}({n})")
        if op == 1:
            return result(f"(({n} & 0x00ff00ff00ff00ffULL) << 8) | (({n} >> 8) & 0x00ff00ff00ff00ffULL)")
        if op == 2:
            if width == 32:
                return result(f"__builtin_bswap32({n})")
            return result(f"ror64(__builtin_bswap64({n}), 32)")
        if op == 3 and width == 64:
            return result(f"__builtin_bswap64({n})")
        if op in (4, 5):
            val = n if op == 4 else f"({n} ^ (u{width})((i{width}){n} >> {width - 1}))"
            return result(f"clz{width}({val})" + (" - 1" if op == 5 else ""))
    if w & 0x7fe00000 == 0x1b000000:
        product = f"((u{width}){n} * (u{width}){m})"
        return result(f"{reg(ra, width)} {'-' if w & 0x8000 else '+'} {product}")
    long_op = w & 0xffe00000
    if long_op in (0x9b200000, 0x9ba00000):
        typ = "i32" if long_op == 0x9b200000 else "u32"
        return result(f"{reg(ra)} {'-' if w & 0x8000 else '+'} (u64)({typ}){n} * (u64)({typ}){m}")
    if w & 0xffe0fc00 in (0x9b407c00, 0x9bc07c00):
        product = f"(i128)(i64){n} * (i64){m}" if long_op == 0x9b400000 else f"(u128){n} * {m}"
        return result(f"(u128)({product}) >> 64")

    return memory(pc, w) or neon(w) or unknown()
