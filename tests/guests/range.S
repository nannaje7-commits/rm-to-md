.text
.global _start
_start:
    adrp x2, bytes
    add x2, x2, :lo12:bytes
    add x2, x2, #16
    add x3, x2, #64
    ldr x5, [sp, #16]
    ldrb w5, [x5]
    cmp w5, #'h'
    b.ne 1f
    mov x2, #0x100000000
    add x3, x2, #8
1:  cmp w5, #'s'
    b.ne 2f
    sub x3, x2, #1
2:  cmp w5, #'p'
    b.ne 3f
    sub x3, x3, #3
3:  movi v0.4s, #3
    movi v1.4s, #7
loop:
    ldur w0, [x2, #-8]
    ldp w6, w7, [x2]
    ldr w4, [x2], #8
    dup v2.4s, w4
    .rept 8
    add v0.4s, v0.4s, v1.4s
    eor v1.16b, v1.16b, v2.16b
    shl v1.4s, v1.4s, #1
    .endr
    stur w0, [x2, #-8]
    cmp x2, x3
    b.lo loop
    adrp x1, result
    add x1, x1, :lo12:result
    stp q0, q1, [x1]
    stp w6, w7, [x1, #32]
    mrs x4, nzcv
    str x4, [x1, #40]
    mov x0, #1
    mov x2, #48
    mov x8, #64
    svc #0
    mov x0, #0
    mov x8, #93
    svc #0
.data
.balign 16
bytes:
.rept 32
.word 0x22334455, 0x9abcdef1
.endr
.bss
.balign 16
result: .skip 48
