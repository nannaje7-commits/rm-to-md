.file "start.S"
.text
.global _start
#ifdef __aarch64__
.type _start, %function
_start:
    ldr x0, [sp]
    add x1, sp, #8
    bl guest_main
    mov x8, #93
    svc #0
#elif defined(__x86_64__)
.type _start, @function
_start:
    mov (%rsp), %rdi
    lea 8(%rsp), %rsi
    and $-16, %rsp
    call guest_main
    mov %eax, %edi
    mov $60, %eax
    syscall
#endif
.section .note.GNU-stack,"",%progbits
