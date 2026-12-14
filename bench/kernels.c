#include "../examples/io.h"

static uint64_t decimal(const char *p) {
    uint64_t n = 0;
    while (*p >= '0' && *p <= '9') n = n * 10 + (*p++ - '0');
    return n;
}

/* A loop-carried dependency chain, with little memory traffic. */
static uint64_t xorshift(uint64_t x) {
    x ^= x << 13;
    x ^= x >> 7;
    return x ^ (x << 17);
}

/* Stein's binary GCD exercises data-dependent branches and bit scans. */
static uint32_t gcd(uint32_t a, uint32_t b) {
    if (!a || !b) return a | b;
    unsigned common = __builtin_ctz(a | b);
    a >>= __builtin_ctz(a);
    do {
        b >>= __builtin_ctz(b);
        if (a > b) { uint32_t t = a; a = b; b = t; }
        b -= a;
    } while (b);
    return a << common;
}

static uint32_t slots[65536];
static uint64_t histogram(uint64_t count, uint64_t x) {
    for (uint64_t i = 0; i < count; i++) {
        x = xorshift(x);
        slots[x & 65535]++;
    }
    for (unsigned i = 0; i < 65536; i++) x += (uint64_t)slots[i] * (i + 1);
    return x;
}

typedef uint32_t lanes __attribute__((vector_size(16)));
static uint64_t simd(uint64_t count, uint64_t seed) {
    lanes a = {(uint32_t)seed, (uint32_t)(seed >> 32), 3, 5}, b = {17, 31, 43, 53};
    for (uint64_t i = 0; i < count; i++) {
        a += b;
        a = (a << 7) ^ (a >> 25);
        b ^= a;
        b += (lanes){11, 7, 5, 3};
    }
    return ((uint64_t)(a[0] ^ a[2]) << 32) | (b[1] ^ b[3]);
}

int guest_main(int argc, char **argv) {
    if (argc != 4) return 2;
    uint64_t n = decimal(argv[2]), seed = decimal(argv[3]), result = seed;
    switch (argv[1][0]) {
    case 'x': for (uint64_t i = 0; i < n; i++) result = xorshift(result); break;
    case 'g':
        for (uint64_t i = 0; i < n; i++) {
            seed = xorshift(seed);
            result += gcd(seed >> 32, (uint32_t)seed);
        }
        break;
    case 'h': result = histogram(n, seed); break;
    case 'v': result = simd(n, seed); break;
    default: return 2;
    }
    char out[17];
    for (int i = 15; i >= 0; i--) {
        out[i] = "0123456789abcdef"[result & 15];
        result >>= 4;
    }
    out[16] = '\n';
    return write_all(out, sizeof(out));
}
