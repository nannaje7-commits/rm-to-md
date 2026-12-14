.text
.global _start
_start:
    adrp x9,scratch
    add x9,x9,:lo12:scratch
    mov x0,#-1
    str x0,[x9,#1]
    ldrsb w1,[x9,#2]
    mov w5,#-1
    cmp x1,x5
    b.ne fail
    ldrsh x1,[x9,#2]
    cmn x1,#1
    b.ne fail
    mov x3,#12
    mov x4,#95
    stp w3,w4,[x9,#12]!
    ldp w1,w2,[x9],#8
    sub x9,x9,#4
    cmp x1,#12
    b.ne fail
    cmp x2,#95
    b.ne fail
    mov w0,#-1
    ldr w1,[x9,w0,sxtw #2]
    cmp w1,#12
    b.ne fail
    ldaxr w1,[x9]
    add w1,w1,#1
    stlxr w2,w1,[x9]
    cbnz w2,fail
    ldar w0,[x9]
    cmp w0,#96
    b.ne fail
    ldxr w0,[x9]
    clrex
    stxr w2,w0,[x9]
    cbz w2,fail
    sub x9,x9,#16
    movi v0.16b,#0x51
    movi v1.16b,#0x73
    st1 {v0.16b,v1.16b},[x9],#32
    sub x9,x9,#32
    ld1 {v2.16b,v3.16b},[x9]
    umov w3,v2.b[15]
    umov w4,v3.b[0]
    cmp w3,#0x51
    b.ne fail
    cmp w4,#0x73
    b.ne fail
    mov x0,#0
    b exit
fail:
    mov x0,#1
exit:
    mov x8,#93
    svc #0
.bss
.balign 64
scratch: .skip 128
