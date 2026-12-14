#ifndef EXAMPLE_IO_H
#define EXAMPLE_IO_H
#include <stddef.h>
#include <stdint.h>

static inline long stream_io(int output, void *data, size_t size) {
#ifdef __aarch64__
    register long x8 __asm__("x8") = output ? 64 : 63;
    register long x0 __asm__("x0") = output;
    register void *x1 __asm__("x1") = data;
    register size_t x2 __asm__("x2") = size;
    __asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2) : "memory", "cc");
    return x0;
#elif defined(__x86_64__)
    long res;
    __asm__ volatile("syscall" : "=a"(res) : "a"((long)output), "D"((long)output),
                     "S"(data), "d"(size) : "rcx", "r11", "memory", "cc");
    return res;
#endif
}

static inline int write_all(void *buf, size_t len) {
    unsigned char *data = buf;
    while (len) {
        long n = stream_io(1, data, len);
        if (n == -4) continue;
        if (n <= 0) return 1;
        data += n;
        len -= n;
    }
    return 0;
}
#endif
