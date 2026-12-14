#include <stddef.h>
#include <stdint.h>

static long call(long nr, long a, long b, long c, long d, long e, long f) {
    register long x8 __asm__("x8") = nr;
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    register long x3 __asm__("x3") = d;
    register long x4 __asm__("x4") = e;
    register long x5 __asm__("x5") = f;
    __asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5) : "memory", "cc");
    return x0;
}

int guest_main(int argc, char **argv) {
    if (argc != 2 || argv[1][0] != 'k') return 2;
    char **env = argv + argc + 1;
    int found = 0;
    while (*env) {
        const char *s = *env++, *needle = "RTM_MARK=ok";
        while (*needle && *s == *needle) { s++; needle++; }
        if (!*needle && !*s) found = 1;
    }
    if (!found) return 3;
    const unsigned long *aux = (const unsigned long *)(env+1);
    int pages = 0, random_bytes = 0, phdr = 0;
    for (; aux[0]; aux += 2) {
        if (aux[0] == 6 && aux[1] == 4096) pages = 1;
        if (aux[0] == 25 && aux[1]) random_bytes = 1;
        if (aux[0] == 3 && aux[1]) phdr = 1;
    }
    if (!(pages && random_bytes && phdr)) return 4;
    long ptr = call(222,0,8192,3,0x22,-1,0);
    if (ptr < 0) return 5;
    *(int *)(ptr+4094) = 12345;
    if (call(226,ptr+4096,4096,1,0,0,0)) return 6;
    if (*(int *)(ptr+4094) != 12345) return 7;
    if (call(215,ptr,8192,0,0,0,0)) return 8;
    if (call(64,1,ptr,1,0,0,0) != -14) return 9;
    if (call(64,1,0x100000001L,16,0,0,0) != -14) return 10;
    long base = call(214,0,0,0,0,0,0);
    if (call(214,base+4096,0,0,0,0,0) != base+4096) return 11;
    *(long *)base = 221;
    if (call(214,base,0,0,0,0,0) != base) return 12;
    if (call(4000,0,0,0,0,0,0) != -38) return 13;
    return 0;
}
