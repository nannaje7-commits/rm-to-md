#include "rtm.h"

/* Columns of the affine maps T^(2^k), followed by their bias. */
u64 jump64(const u8 *table, unsigned bits, u64 value, u64 count) {
    const u64 *powers = (const u64 *)table;
    while (count) {
        const u64 *cols = powers + (bits + 1) * __builtin_ctzll(count);
        u64 next = cols[bits];
        while (value) {
            next ^= cols[__builtin_ctzll(value)];
            value &= value - 1;
        }
        value = next;
        count &= count - 1;
    }
    return value;
}

u128 jump128(const u8 *table, unsigned bits, u128 value, u64 count) {
    const u128 *powers = (const u128 *)table;
    while (count) {
        const u128 *cols = powers + (bits + 1) * __builtin_ctzll(count);
        u128 next = cols[bits];
        for (unsigned part = 0; part < 2; part++) {
            u64 v = (u64)(value >> (64 * part));
            while (v) {
                next ^= cols[part*64 + __builtin_ctzll(v)];
                v &= v - 1;
            }
        }
        value = next;
        count &= count - 1;
    }
    return value;
}
