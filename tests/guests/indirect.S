.text
.global _start
_start:
    mov x0, #1
    adr x4, between
    br x4
    mov x0, #55
    rbit w0, w0
between:
    clz w0, w0
    cmp w0, #31
    b.ne fail
    adr x30, middle
    blr x30
    cmp x0,#37
    b.ne fail
    adr x4, entering
    br x4
    .inst 0xffffffff
    nop
entering:
    mov x1,#7
loop:
    add x0,x0,#2
    subs x1,x1,#1
    b.ne loop
    cmp x0,#51
    b.ne fail
    mov x0,#17
    b exit
middle:
    add x0,x0,#6
    ret
fail:
    mov x0,#1
exit:
    mov x8,#93
    svc #0
