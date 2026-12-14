// No libc. Exercise the syscall return boundary with caller-saved SIMD, NZCV,
// GPRs, a supplied guest stack and TLS. The optional argument selects clone3.
.text
.global _start
_start:
    ldr x19,[sp]
    adr x20, args
    adr x21, flags
    ldr x0,[x21]
    adrp x1, stack_end
    add x1,x1,:lo12:stack_end
    adrp x2, parent_tid
    add x2,x2,:lo12:parent_tid
    mov x3,#0x7300
    adrp x4, child_tid
    add x4,x4,:lo12:child_tid
    mov x8,#220
    cmp x19,#1
    b.eq ready
    mov x0,x20
    mov x1,#88
    mov x8,#435
ready:
    mov x9,#0x6300
    msr tpidr_el0,x9
    mov x7,#47
    movi v5.16b,#0x6c
    mov x9,#0xa0000000
    msr nzcv,x9
    svc #0
    mrs x10,nzcv
    cbz x0,child
    tbnz x0,#63,fail
    mov x21,x0
    adr x23,parent_tid
    ldr w24,[x23]
    cmp w24,w21
    b.ne fail
    mrs x22,tpidr_el0
    mov x11,#0x6300
    cmp x22,x11
    b.ne fail
    adr x23,child_tid
wait:
    ldar w2,[x23]
    cbz w2,finish
    mov x0,x23
    mov x1,#0
    mov x3,#0
    mov x4,#0
    mov x5,#0
    mov x8,#98
    svc #0
    b wait
finish:
    adr x9,ok
    ldar w9,[x9]
    cmp w9,#1
    b.ne fail
    mov x0,#0
    mov x8,#94
    svc #0
child:
    mov x11,#0xa0000000
    cmp x10,x11
    b.ne child_bad
    cmp x7,#47
    b.ne child_bad
    umov w9,v5.b[5]
    cmp w9,#0x6c
    b.ne child_bad
    adrp x9,stack_end
    add x9,x9,:lo12:stack_end
    mov x11,sp
    cmp x9,x11
    b.ne child_bad
    mrs x9,tpidr_el0
    mov x11,#0x7300
    cmp x9,x11
    b.ne child_bad
    mov x8,#178
    svc #0
    adr x9,child_tid
    ldr w9,[x9]
    cmp w0,w9
    b.ne child_bad
    mov w9,#1
    adr x11,ok
    stlr w9,[x11]
child_bad:
    mov x0,#0
    mov x8,#93
    svc #0
fail:
    mov x0,#1
    mov x8,#94
    svc #0
.balign 8
flags: .quad 0x013d0f00
args:
    .quad 0x013d0f00,0,child_tid,parent_tid,0,stack_base,16384,0x7300,0,0,0
.data
.balign 8
parent_tid: .word 0
child_tid: .word 1
ok: .word 0
.bss
.balign 16
stack_base: .skip 16384
stack_end:
