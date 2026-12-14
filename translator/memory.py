"""A64 address modes, transfers, and shared-memory atomics."""
from .ir import bits, cast, extend, number, put, reg, signed, stmt


def transfer(rt, size, op, vector, addr):
    width = 8 << size
    if op == 0:
        value = f"q{rt}" if vector else reg(rt)
        return [f"store{width}(mem, {addr}, {value});", "reservation = 0;"]
    value = f"load{width}(mem, {addr})"
    if vector:
        return [f"q{rt} = {value};"]
    if op > 1:
        value = f"(i{width})({value})"
    return [put(rt, 32 if op == 3 else 64, value)]


def memory(pc, w):
    rt, rn, rt2, rm = bits(w, 0, 5), bits(w, 5, 5), bits(w, 10, 5), bits(w, 16, 5)
    base = reg(rn, sp=True)
    vector = bool(w & 1 << 26)
    size = bits(w, 30, 2)
    if w & 0x3b000000 == 0x18000000:  # literal
        addr = number(pc + (signed(bits(w, 5, 19), 19) << 2))
        if vector:
            return stmt(*transfer(rt, size + 2, 1, True, addr)) if size < 3 else None
        if size == 3:  # PRFM
            return stmt()
        return stmt(*transfer(rt, 3 if size == 1 else 2, 2 if size == 2 else 1, False, addr))

    if w & 0x3a000000 == 0x28000000:  # pair
        load = bits(w, 22, 1)
        if size == 3 or (not vector and size == 1 and not load):
            return None
        scale = size + 2 if vector else (3 if size == 2 else 2)
        mode = bits(w, 23, 2)
        offset = number(signed(bits(w, 15, 7), 7) << scale)
        addr = base if mode == 1 else f"{base} + {offset}"
        op = 2 if not vector and size == 1 else load
        lines = [f"u64 addr = {addr};", *transfer(rt, scale, op, vector, "addr"),
                 *transfer(rt2, scale, op, vector, f"addr + {1 << scale}")]
        if mode in (1, 3):
            lines.append(put(rn, 64, f"addr + {offset}" if mode == 1 else "addr", sp=True))
        return stmt(*lines)

    # LSE CAS and CASP, including acquire/release variants.
    if w & 0x3fa07c00 == 0x08a07c00 or w & 0xbfa07c00 == 0x08207c00:
        pair = not bits(w, 23, 1)
        if pair and ((rm | rt) & 1):
            return None
        unit = (4 << bits(w, 30, 1)) if pair else (1 << size)
        width = 8 * unit
        def argument(r):
            low = f"(u{width}){reg(r)}"
            return f"((u128)(u{width}){reg(r+1)} << {width}) | {low}" if pair else low
        lines = [f"u128 old = atomic_rmw({base}, {unit*(1+pair)}, 9, {argument(rt)}, {argument(rm)});",
                 put(rm, 64, f"(u{width})old"), "reservation = 0;"]
        if pair:
            lines.append(put(rm+1, 64, f"(u{width})(old >> {width})"))
        return stmt(*lines)
    if w & 0x3f200c00 == 0x38200000:  # LDADD, LDCLR, EOR, SET, MIN/MAX, SWP
        kind = bits(w, 12, 4)
        if kind > 8:
            return None
        if kind in (0, 8):
            return stmt(put(rt, 64, f"fetch{8 << size}(mem, {base}, {reg(rm)}, {kind}, RTM_MEMORY_MODE)"),
                        "reservation = 0;")
        return stmt(put(rt, 64, f"atomic_rmw({base}, {1 << size}, {kind}, {reg(rm)}, 0)"),
                    "reservation = 0;")
    if w & 0x3a000000 == 0x38000000:
        op = bits(w, 22, 2)
        if vector and op >= 2:
            if size != 0:
                return None
            size, op = 4, op & 1
        if not vector and (size == 3 and op == 3 or size == 2 and op == 3):
            return None
        mode = bits(w, 10, 2)
        writeback = False
        if w & 1 << 24:
            offset = number(bits(w, 10, 12) << size)
        elif w & 1 << 21:
            option = bits(w, 13, 3)
            if mode != 2 or option & 2 == 0:
                return None
            shift = size * bits(w, 12, 1)
            offset = f"((u64)({extend(reg(rm), option)}) << {shift})"
        else:
            offset = number(signed(bits(w, 12, 9), 9))
            writeback = mode in (1, 3)
        if not vector and size == 3 and op == 2:  # prefetch hint
            return stmt() if not writeback else None
        addr = base if writeback and mode == 1 else f"{base} + {offset}"
        lines = [f"u64 addr = {addr};", *transfer(rt, size, op, vector, "addr")]
        if writeback:
            lines.append(put(rn, 64, f"addr + {offset}" if mode == 1 else "addr", sp=True))
        return stmt(*lines)

    if w & 0x3f000000 == 0x08000000:
        ordered, load, pair = bits(w, 23, 1), bits(w, 22, 1), bits(w, 21, 1)
        if (ordered and (pair or not w & 0x8000)) or (not pair and rt2 != 31) or (load or ordered) and rm != 31:
            return None
        if pair and size < 2:
            return None
        nbytes = (1 + pair) << size
        lines = [f"u64 addr = {base};", f"check_alignment(addr, {nbytes});"]
        token = f"((addr << 5) | {nbytes})"
        if ordered:
            if not load:
                lines.append("__atomic_thread_fence(__ATOMIC_RELEASE);")
            lines.extend(transfer(rt, size, int(load), False, "addr"))
            lines.append("__atomic_thread_fence(__ATOMIC_ACQUIRE);" if load else
                         "__atomic_thread_fence(__ATOMIC_SEQ_CST);")
        elif load:
            width = 8 << size
            lines.extend([f"u128 observed = exclusive_load(addr, {nbytes}, &s->exclusive_version);",
                          put(rt, 64, f"(u{width})observed")])
            if pair:
                lines.append(put(rt2, 64, f"(u{width})(observed >> {width})"))
            lines.append(f"reservation = {token};")
        else:
            width = 8 << size
            value = f"(u{width}){reg(rt)}"
            if pair:
                value = f"((u128)(u{width}){reg(rt2)} << {width}) | {value}"
            lines.extend([f"bool ok = reservation == {token} && "
                          f"exclusive_store(addr, {nbytes}, s->exclusive_version, {value});",
                          "reservation = 0;", put(rm, 32, "!ok")])
        return stmt(*lines)

    # LD1/ST1, consecutive vectors in memory; each element has identical byte order.
    if w & 0xbf200000 == 0x0c000000:
        count = {7: 1, 10: 2, 6: 3, 2: 4}.get(bits(w, 12, 4))
        post, q = bits(w, 23, 1), bits(w, 30, 1)
        if not count or not post and rm != 0:
            return None
        lines = [f"u64 addr = {base};"]
        for i in range(count):
            lines.extend(transfer((rt + i) % 32, 3 + q, bits(w, 22, 1), True, f"addr + {i * (8 << q)}"))
        if post:
            delta = str(count * (8 << q)) if rm == 31 else reg(rm)
            lines.append(put(rn, 64, f"addr + {delta}", sp=True))
        return stmt(*lines)
    return None
