"""Differentials for optimized CFGs, including secondary entry and wraparound."""
import random


def cases():
    rng = random.Random(519)
    code = [".text", ".global _start", "_start:", "adrp x20, out",
            "add x20, x20, :lo12:out"]
    bodies = []
    count = 0

    def invoke(target, overrides, flags=0xa):
        nonlocal count
        values = [overrides.get(r, rng.getrandbits(64)) for r in range(8)]
        # Inline constants avoid literal-pool distance limits.
        for r, value in enumerate(values):
            code.append(f"movz x{r}, #{value & 65535}")
            code.extend(f"movk x{r}, #{value >> shift & 65535}, lsl #{shift}"
                        for shift in (16,32,48) if (value >> shift) & 65535)
        code.extend([f"mov x9,#{flags << 28}", "msr nzcv,x9", f"bl {target}"])
        code.extend(f"stp x{r},x{r+1},[x20],#16" for r in range(0,8,2))
        code.extend(["mrs x9,nzcv", "stp x9,x30,[x20],#16"])
        count += 1

    for width, reg in [(32,"w"), (64,"x")]:
        for kind in ("compare","flags","cbnz"):
            name = f"affine_{kind}_{width}"
            loop = [f"{name}:", f"eor {reg}4,{reg}0,{reg}1,ror #7",
                    f"{name}_middle:", f"sbfm {reg}3,{reg}0,#5,#17",
                    f"eon {reg}1,{reg}4,{reg}1,asr #3", f"bfm {reg}1,{reg}3,#19,#9",
                    f"extr {reg}0,{reg}4,{reg}1,#12", f"orr {reg}0,{reg}0,#0x11"+("111111" if width == 32 else "11111111111111"),
                    f"eor {reg}0,{reg}0,#0xff", f"movk {reg}1,#128,lsl #16"]
            if kind == "compare":
                loop += [f"add {reg}6,{reg}6,#1", f"cmp {reg}6,{reg}7", f"b.ne {name}"]
            elif kind == "flags":
                loop += [f"subs {reg}6,{reg}6,#1", f"b.ne {name}"]
            else:
                loop += [f"sub {reg}6,{reg}6,#1", f"cbnz {reg}6,{name}"]
            bodies.extend([*loop,"ret"])
            mask = (1 << width)-1
            for n in (1, 4096, 4097, 4098, 7943, 32773):
                start = mask - 909
                counters = {6:start, 7:(start+n)&mask} if kind == "compare" else {6:n}
                invoke(name,counters)
            # Computed call into the middle. The first partial iteration has
            # a live-in temporary and must execute before the optimized header.
            side = f"side_{name}"
            bodies.extend([f"{side}:", f"adr x10,{name}", "add x10,x10,#4", "br x10"])
            invoke(side,counters)

    # These maps are invertible on both state words. Upper and lower halves
    # stay sensitive to their initial values after thousands of iterations.
    for width, p in [(32,"w"), (64,"x")]:
        name = f"mix_{width}"
        bodies.extend([f"{name}:", f"eor {p}1,{p}1,{p}0", f"ror {p}0,{p}0,#9",
                       f"eor {p}0,{p}0,{p}1,lsl #14", f"eor {p}0,{p}0,{p}1",
                       f"ror {p}1,{p}1,#21", "subs x6,x6,#1", f"b.ne {name}", "ret"])
        for n in (4097, 65537, 85913):
            invoke(name, {6:n})

    # The conditional path writes overlapping source/destination registers.
    # Both choices, equality, signed overflow and entry past CMP are observable.
    for width, p in [(32,"w"),(64,"x")]:
        for cond in ("lo","hi","lt","gt"):
            name = f"predicate_{width}_{cond}"
            bodies += [f"{name}:", f"cmp {p}0,{p}1", f"{name}_split:", f"b.{cond} {name}_yes",
                       f"subs {p}0,{p}0,{p}1", f"b.ne {name}_join", "mov x4,#0x3456", "ret",
                       f"{name}_yes:", f"sub {p}2,{p}1,{p}0", f"mov {p}1,{p}0",
                       f"eor {p}0,{p}1,{p}2", f"b {name}_join", f"{name}_join:",
                       "mov x4,#0x1234","ret"]
            for l,r in [(0,0),(0,1),(7,2),(1 << (width-1),(1 << (width-1))-1)]:
                invoke(name,{0:l,1:r})
            side = f"side_{name}"
            bodies.extend([f"{side}:",f"adr x10,{name}","add x10,x10,#4","br x10"])
            invoke(side,{0:3,1:5},flags=4)

    # An extra guest-visible store / a carry-bit input disqualifies a recurrence.
    for name, operation in [("visible", "str x0,[x20]"), ("carry", "adc x0,x0,x1")]:
        bodies.extend([f"{name}:", "eor x0,x0,x0,lsl #13", operation, "subs x6,x6,#1",
                       f"b.ne {name}", "ret"])
        invoke(name,{6:8195})
    code.extend(["mov x0,#1","adrp x1,out","add x1,x1,:lo12:out","sub x2,x20,x1",
                 "mov x8,#64","svc #0","mov x0,#0","mov x8,#93","svc #0",*bodies,
                 ".bss",".balign 16",f"out: .skip {count*80+16}"])
    return "\n".join(code)+"\n", count
