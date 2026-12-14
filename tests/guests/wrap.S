.text
.global _start
_start:
    ldr x9, [sp, #16]
    ldrb w9, [x9]
    mov x0, #37
    mov x6, #0
    cmp w9, #'w'
    b.ne full
half:
    eor w0, w0, #1
    subs w6, w6, #1
    b.ne half
    b done
full:
    eor x0, x0, #1
    subs x6, x6, #1
    b.ne full
done:
    sub sp, sp, #32
    stp x0, x6, [sp]
    mrs x4, nzcv
    str x4, [sp, #16]
    mov x0, #1
    mov x1, sp
    mov x2, #24
    mov x8, #64
    svc #0
    mov x0, #0
    mov x8, #93
    svc #0
