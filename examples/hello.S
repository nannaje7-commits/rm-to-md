.file "hello.S"
.text
.global _start
_start:
    mov x0, #1
    adr x1, message
    mov x2, #(end_message - message)
    mov x8, #64
    svc #0
    mov x0, #0
    mov x8, #93
    svc #0
.section .rodata
message: .ascii "Hello from AArch64 on rm to md!\n"
end_message:
.section .note.GNU-stack,"",@progbits
