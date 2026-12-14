"""Seeded instruction-level differentials. Snapshot every observable test register."""
import random


def program():
    rng = random.Random(0x41524D)
    source = [".text", ".global _start", "_start:", "adr x21, initial",
              "adrp x20, output", "add x20, x20, :lo12:output"]
    for i in range(0, 8, 2):
        source += [f"ldp x{i},x{i+1},[x21],#16", f"ldp q{i},q{i+1},[x21],#32"]
    snapshots = 0

    def observe(instruction):
        nonlocal snapshots
        source.extend([instruction, "bl snapshot"])
        snapshots += 1

    for width, prefix in [(32, "w"), (64, "x")]:
        source.extend(["mov x3,#0x8123", "mov x18,#0x60000000", "msr nzcv,x18"])
        for shift in (0, 1, width // 2, width - 1):
            observe(f"extr {prefix}1,{prefix}3,{prefix}3,#{shift}")
        for boundary in [0, 1, (1 << width)-1, (1 << (width-1))-1, 1 << (width-1)]:
            source.append(f"mov {prefix}0, #{boundary}")
            for op in ("adds", "subs"):
                observe(f"{op} {prefix}1,{prefix}0,#1")
                observe(f"adcs {prefix}1,{prefix}0,{prefix}1")
                observe(f"sbcs {prefix}1,{prefix}1,{prefix}0")
        # Division by zero and signed MIN/-1 both have architectural results.
        source += [f"mov {prefix}1,#-1", f"mov {prefix}2,#{1 << (width-1)}"]
        observe(f"sdiv {prefix}3,{prefix}2,{prefix}1")
        observe(f"udiv {prefix}3,{prefix}1,{prefix}zr")
        for value in range(16):
            source += [f"mov x18,#{value << 28}", "msr nzcv,x18"]
            for cond in ("eq","ne","cs","cc","mi","pl","vs","vc","hi","ls","ge","lt","gt","le","al","nv"):
                observe(f"csinc {prefix}3,{prefix}1,{prefix}2,{cond}")
        for _ in range(110):
            d, a, b, c = [f"{prefix}{rng.randrange(8)}" for _ in range(4)]
            amt, rot = rng.randrange(width), rng.randrange(width)
            family = rng.randrange(9)
            if family == 0:
                op = rng.choice(("and","orr","eor","ands","bics","bic","orn","eon"))
                ins = f"{op} {d},{a},{b},{rng.choice(('lsl','lsr','asr','ror'))} #{amt}"
            elif family == 1:
                ins = f"{rng.choice(('adds','subs','sub','add'))} {d},{a},{b},asr #{amt}"
            elif family == 2:
                ins = f"{rng.choice(('bfm','ubfm','sbfm'))} {d},{a},#{amt},#{rot}"
            elif family == 3:
                ins = f"{rng.choice(('madd','msub'))} {d},{a},{b},{c}"
            elif family == 4:
                ins = f"{rng.choice(('ccmn','ccmp'))} {a},{b},#{rng.randrange(16)},{rng.choice(('ge','vs','hi','lt'))}"
            elif family == 5:
                ins = f"{rng.choice(('clz','cls','rbit','rev','rev16'))} {d},{a}"
            elif family == 6:
                ins = f"extr {d},{a},{b},#{amt}"
            elif family == 7:
                ins = f"{rng.choice(('lslv','lsrv','asrv','rorv','udiv','sdiv','adcs','sbcs'))} {d},{a},{b}"
            else:
                ins = f"movk {d},#{rng.getrandbits(16)},lsl #{rng.randrange(width//16)*16}"
            observe(ins)

    for op in ["smulh x1,x2,x3", "umulh x2,x4,x1", "smaddl x2,w0,w1,x3", "umsubl x4,w0,w1,x2",
               "add x2,x4,w3,sxtw #3", "subs w3,w7,w1,sxtb #2", "and x6,x5,#0xff00ff00ff00ff00",
               "eor w4,w5,#0x00ffff00", "mov x0,sp", "sub sp,sp,#32", "add sp,sp,#32",
               "sub x0,sp,x0", "adds xzr,x0,#1", "add w0,w0,#1"]:
        # Snapshot records only invariant VA differences, not randomized stack addresses.
        if op in ("mov x0,sp", "sub sp,sp,#32", "add sp,sp,#32"):
            source.append(op)
        else:
            observe(op)
    for _ in range(120):
        a,b,d = [rng.randrange(8) for _ in range(3)]
        shape = rng.choice(("8b","16b","4h","8h","2s","4s"))
        op = rng.choice(("add","sub","mul","mla","mls","cmhi","cmeq","zip1","zip2","uzp1","trn2","addp","umaxp"))
        observe(f"{op} v{d}.{shape},v{a}.{shape},v{b}.{shape}")
    for ins in ("cnt v2.8b,v1.8b", "cnt v3.16b,v0.16b", "movi v1.2d,#0xff00ff00ff00ff00", "movi v4.4s,#0x56,msl #8",
                "movi v3.8b,#0xea", "mvni v1.4s,#0xdf,lsl #16", "bic v1.4s,#0x77,lsl #8",
                "dup v4.2d,x0", "mov v0.d[1],x2", "dup v2.4s,v0.s[2]", "umov w1,v0.h[5]",
                "smov x2,v1.s[3]", "ins v0.s[1],v3.s[3]", "rev64 v0.16b,v1.16b",
                "rev32 v3.8h,v0.8h", "ext v2.8b,v0.8b,v1.8b,#7", "ushr v2.2d,v0.2d,#64",
                "sshr v2.8h,v0.8h,#16", "shl v3.2s,v0.2s,#31", "shrn2 v0.8h,v4.4s,#13",
                "smlal v2.4s,v1.4h,v3.4h", "umull2 v4.2d,v3.4s,v2.4s",
                "addv s1,v4.4s", "addp d2,v0.2d"):
        observe(ins)
    source.extend(["mov x0,#1", "adrp x1,output", "add x1,x1,:lo12:output", "sub x2,x20,x1",
                   "mov x8,#64", "svc #0", "mov x0,#0", "mov x8,#93", "svc #0",
                   "snapshot:"])
    source.extend(f"stp x{i},x{i+1},[x20],#16" for i in range(0,8,2))
    source.extend(f"stp q{i},q{i+1},[x20],#32" for i in range(0,8,2))
    source.extend(["mrs x18,nzcv", "str x18,[x20],#8", "ret", ".balign 16", "initial:"])
    source.extend(f".quad 0x{rng.getrandbits(64):x}" for _ in range(24))
    source.extend([".bss", ".balign 16", f"output: .skip {snapshots * 200}"])
    return "\n".join(source) + "\n", snapshots
