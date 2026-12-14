#ifndef RTM_H
#define RTM_H
#define _GNU_SOURCE
#include <limits.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#if !defined(__linux__) || !defined(__x86_64__) || __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "RTM requires a little-endian AMD64 Linux host"
#endif

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef __uint128_t u128;
typedef int8_t i8;
typedef int16_t i16;
typedef int32_t i32;
typedef int64_t i64;
typedef __int128_t i128;

#define VECTOR_TYPE(T) typedef T v##T __attribute__((vector_size(16)));
VECTOR_TYPE(u8) VECTOR_TYPE(u16) VECTOR_TYPE(u32) VECTOR_TYPE(u64)
VECTOR_TYPE(i8) VECTOR_TYPE(i16) VECTOR_TYPE(i32) VECTOR_TYPE(i64)
#define HALF_TYPE(T) typedef T h##T __attribute__((vector_size(8)));
HALF_TYPE(u8) HALF_TYPE(u16) HALF_TYPE(u32) HALF_TYPE(u64)
HALF_TYPE(i8) HALF_TYPE(i16) HALF_TYPE(i32) HALF_TYPE(i64)

typedef struct {
    u64 x[32]; /* x[31] holds SP. The zero register has no storage. */
    u128 v[32];
    bool nf, zf, cf, vf;
    u64 reservation, tls, exclusive_version;
    bool syscall_pending, parallel;
} State;

typedef struct {
    u64 va, offset, filesz, memsz;
    unsigned flags;
} Segment;

typedef struct {
    u64 start, end;
    u64 (*run)(State *, u8 *, u64);
} Region;

const Region *lookup(u64 pc);
extern const Region regions[];
extern const Segment segments[];
extern const u8 guest_image[], jump_data[];
u64 jump64(const u8 *table, unsigned bits, u64 value, u64 count);
u128 jump128(const u8 *table, unsigned bits, u128 value, u64 count);
extern const u64 entry_pc, phdr_addr;
extern const unsigned phdr_count;
extern const size_t segment_count, region_count;
extern u8 *arena;

#define VA_SIZE (1ULL << 32)
#define PAGE_SIZE_G 4096ULL
#define STACK_TOP 0xfff00000ULL
#define STACK_BOTTOM (STACK_TOP - (8ULL << 20))

_Noreturn void bad_instruction(u64 pc, u32 word);
_Noreturn void bad_target(u64 pc);
_Noreturn void memory_fault(u64 addr);
u64 counter_ticks(void);
_Noreturn void run_guest(State *state, u64 pc);
u64 guest_syscall(State *state, u64 resume_pc, u64 nr, u64 a, u64 b, u64 c, u64 d, u64 e, u64 f);
void init_memory(void);
bool guest_span(u64 addr, u64 size, int prot);
const char *guest_path(u64 addr);
u64 guest_brk(u64 addr);
i64 guest_mmap(u64 addr, u64 len, u64 prot, u64 flags, int fd, u64 offset);
i64 guest_munmap(u64 addr, u64 len);
i64 guest_madvise(u64 addr, u64 len, int advice);
i64 guest_mprotect(u64 addr, u64 len, u64 prot);

static inline void check_alignment(u64 addr, unsigned alignment) {
    if (__builtin_expect((addr & (alignment - 1)) != 0, 0)) memory_fault(addr);
}

/* Translated units know the thread mode from the current register frame. */
extern bool guest_parallel;
#ifndef RTM_MEMORY_MODE
#define RTM_MEMORY_MODE __atomic_load_n(&guest_parallel, __ATOMIC_ACQUIRE)
#endif

u128 exclusive_load(u64 addr, unsigned size, u64 *version);
bool exclusive_store(u64 addr, unsigned size, u64 version, u128 value);
u128 atomic_rmw(u64 addr, unsigned size, unsigned op, u128 arg, u128 expected);
void monitor_init(void);
void monitor_join(void);
void monitor_leave(void);
enum { PAGE_ORDINARY, PAGE_PROMOTING, PAGE_MONITORED };
enum { WRITER_IDLE, WRITER_ACTIVE, WRITER_CLAIMED };
typedef struct MonitorWriter {
    unsigned phase;
    struct MonitorWriter *next;
} MonitorWriter;
extern u8 monitor_pages[VA_SIZE / PAGE_SIZE_G];
extern _Thread_local MonitorWriter monitor_writer __attribute__((tls_model("local-exec")));

static inline void finish_ordinary(void) {
    __atomic_store_n(&monitor_writer.phase, WRITER_IDLE, __ATOMIC_RELEASE);
}

static inline bool begin_ordinary(u64 addr, unsigned size) {
    if ((addr & (PAGE_SIZE_G - 1)) > PAGE_SIZE_G - size) return false;
    __atomic_store_n(&monitor_writer.phase, WRITER_ACTIVE, __ATOMIC_RELAXED);
    __atomic_signal_fence(__ATOMIC_SEQ_CST);
    if (__atomic_load_n(&monitor_pages[addr / PAGE_SIZE_G], __ATOMIC_ACQUIRE) == PAGE_ORDINARY)
        return true;
    finish_ordinary();
    return false;
}

void monitored_store(u64 addr, unsigned size, u128 value);
typedef struct KernelWrite {
    u64 addr, size;
    struct KernelWrite *next;
} KernelWrite;
void kernel_write_begin(KernelWrite *span, u64 addr, u64 size);
void kernel_write_end(KernelWrite *span);
i64 guest_clone(State *state, u64 pc, u64 flags, u64 sp, u64 ptid, u64 tls, u64 ctid);
i64 guest_clone3(State *state, u64 pc, u64 addr, u64 size);
_Noreturn void guest_exit(int status);
#ifdef RTM_PROFILE_GENERATE
_Noreturn void guest_exit_group(int status);
#else
#define guest_exit_group _exit
#endif
i64 thread_syscall(u64 nr, u64 a, u64 b, u64 c, u64 d, u64 e, u64 f);

/* Packed scalar and SIMD cells express the guest's unaligned operands.
   Shared writes are issued as AMD64 memory operations by the monitor. */
#define MEMORY_ACCESS(BITS, STORAGE, MOV, REG) \
    typedef struct __attribute__((packed, may_alias)) { STORAGE value; } Cell##BITS; \
    static inline void native_store##BITS(u8 *mem, u64 addr, u##BITS val) { \
        __asm__ volatile(MOV : "=m"(*(Cell##BITS *)(mem + addr)) : REG((STORAGE)val)); \
    } \
    static inline u##BITS raw_load##BITS(u8 *mem, u64 addr) { \
        return (u##BITS)((const volatile Cell##BITS *)(mem + addr))->value; \
    } \
    static inline void put##BITS(u8 *mem, u64 addr, u##BITS val, bool multi) { \
        volatile Cell##BITS *cell = (volatile Cell##BITS *)(mem + addr); \
        if (!multi) { \
            cell->value = (STORAGE)val; \
            return; \
        } \
        if (begin_ordinary(addr, sizeof(val))) { \
            native_store##BITS(mem, addr, val); \
            finish_ordinary(); \
        } else { \
            monitored_store(addr, sizeof(val), val); \
        } \
    } \
    static inline u##BITS load##BITS(u8 *mem, u64 addr) { \
        if (__builtin_expect(addr > VA_SIZE - sizeof(u##BITS), 0)) memory_fault(addr); \
        return raw_load##BITS(mem, addr); \
    } \
    static inline void checked_put##BITS(u8 *mem, u64 addr, u##BITS val, bool multi) { \
        if (__builtin_expect(addr > VA_SIZE - sizeof(u##BITS), 0)) memory_fault(addr); \
        put##BITS(mem, addr, val, multi); \
    }
MEMORY_ACCESS(8, u8, "movb %b1,%0", "q")
MEMORY_ACCESS(16, u16, "movw %w1,%0", "r")
MEMORY_ACCESS(32, u32, "movl %k1,%0", "r")
MEMORY_ACCESS(64, u64, "movq %1,%0", "r")
MEMORY_ACCESS(128, vu8, "movdqu %1,%0", "x")
#undef MEMORY_ACCESS

/* A scalar LSE access cannot cross a page after the alignment check. */
#define FETCH_WORD(BITS) \
    static inline u##BITS native_fetch##BITS(u8 *mem, u64 addr, u##BITS val, unsigned op) { \
        u##BITS *p = (u##BITS *)(mem + addr); \
        if (op == 0) return __atomic_fetch_add(p, val, __ATOMIC_SEQ_CST); \
        return __atomic_exchange_n(p, val, __ATOMIC_SEQ_CST); \
    } \
    static inline u##BITS fetch##BITS(u8 *mem, u64 addr, u##BITS val, unsigned op, bool multi) { \
        check_alignment(addr, sizeof(val)); \
        if (__builtin_expect(addr > VA_SIZE - sizeof(val), 0)) memory_fault(addr); \
        if (multi && !begin_ordinary(addr, sizeof(val))) \
            return atomic_rmw(addr, sizeof(val), op, val, 0); \
        u##BITS old = native_fetch##BITS(mem, addr, val, op); \
        if (multi) finish_ordinary(); \
        return old; \
    }
FETCH_WORD(8) FETCH_WORD(16) FETCH_WORD(32) FETCH_WORD(64)
#undef FETCH_WORD

#define raw_store8(m,a,v) put8((m),(a),(v),RTM_MEMORY_MODE)
#define store8(m,a,v) checked_put8((m),(a),(v),RTM_MEMORY_MODE)
#define raw_store16(m,a,v) put16((m),(a),(v),RTM_MEMORY_MODE)
#define store16(m,a,v) checked_put16((m),(a),(v),RTM_MEMORY_MODE)
#define raw_store32(m,a,v) put32((m),(a),(v),RTM_MEMORY_MODE)
#define store32(m,a,v) checked_put32((m),(a),(v),RTM_MEMORY_MODE)
#define raw_store64(m,a,v) put64((m),(a),(v),RTM_MEMORY_MODE)
#define store64(m,a,v) checked_put64((m),(a),(v),RTM_MEMORY_MODE)
#define raw_store128(m,a,v) put128((m),(a),(v),RTM_MEMORY_MODE)
#define store128(m,a,v) checked_put128((m),(a),(v),RTM_MEMORY_MODE)

static inline u32 ctz32(u32 x) { return x ? (u32)__builtin_ctz(x) : 32; }
static inline u64 ctz64(u64 x) { return x ? (u64)__builtin_ctzll(x) : 64; }

#ifndef __has_builtin
#define __has_builtin(x) 0
#endif
#if __has_builtin(__builtin_rotateright64) && __has_builtin(__builtin_rotateright32)
static inline u64 ror64(u64 v, unsigned shift) { return __builtin_rotateright64(v, shift); }
static inline u32 ror32(u32 v, unsigned shift) { return __builtin_rotateright32(v, shift); }
#else
static inline u64 ror64(u64 v, unsigned shift) { return (v >> (shift & 63)) | (v << (-shift & 63)); }
static inline u32 ror32(u32 v, unsigned shift) { return (v >> (shift & 31)) | (v << (-shift & 31)); }
#endif

#define INTEGER_OPS(BITS, CLZ, MINIMUM) \
    static inline unsigned clz##BITS(u##BITS val) { return val ? (unsigned)CLZ(val) : BITS; } \
    static inline u##BITS udiv##BITS(u##BITS a, u##BITS b) { return b ? a / b : 0; } \
    static inline u##BITS sdiv##BITS(i##BITS a, i##BITS b) { \
        if (b == 0) return 0; \
        if (a == MINIMUM && b == -1) return (u##BITS)a; \
        return (u##BITS)(a / b); \
    }
INTEGER_OPS(32, __builtin_clz, INT32_MIN)
INTEGER_OPS(64, __builtin_clzll, INT64_MIN)

static inline u64 rbit64(u64 x) {
    x = ((x >> 1) & 0x5555555555555555ULL) | ((x & 0x5555555555555555ULL) << 1);
    x = ((x >> 2) & 0x3333333333333333ULL) | ((x & 0x3333333333333333ULL) << 2);
    x = ((x >> 4) & 0x0f0f0f0f0f0f0f0fULL) | ((x & 0x0f0f0f0f0f0f0f0fULL) << 4);
    return __builtin_bswap64(x);
}
static inline u32 rbit32(u32 x) { return rbit64(x) >> 32; }
#endif
