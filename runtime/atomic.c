#include "rtm.h"
#include <cpuid.h>
#include <pthread.h>
#include <errno.h>
#include <linux/membarrier.h>
#include <sched.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <stdlib.h>

/* Even sequence numbers identify committed generations. The low bit is a
   writer lock. Aliasing two lines in the table can cause a spurious STXR. */
enum { GRANULE = 64, STRIPES = 4096 };
typedef struct __attribute__((aligned(64))) { u64 sequence; } Stripe;
static Stripe stripes[STRIPES];
static KernelWrite *writers;
static unsigned writer_count;
static pthread_mutex_t writers_lock = PTHREAD_MUTEX_INITIALIZER;

/* New atomic pages transition once, before their first reservation. A
   private expedited membarrier supplies the store/load ordering on behalf of
   ordinary writers. Each writer publishes a short, nonblocking critical section
   around the page check and store. Promotion waits out pre-existing writes. */
u8 monitor_pages[VA_SIZE / PAGE_SIZE_G];
_Thread_local _Alignas(64) MonitorWriter monitor_writer;
static MonitorWriter *registered;
static bool wide_cas;
static pthread_mutex_t registration = PTHREAD_MUTEX_INITIALIZER;

void monitor_init(void) {
    unsigned a, b, c, d;
    wide_cas = __get_cpuid(1, &a, &b, &c, &d) && (c & bit_CMPXCHG16B);
    if (syscall(SYS_membarrier, MEMBARRIER_CMD_REGISTER_PRIVATE_EXPEDITED, 0, 0) < 0)
        memset(monitor_pages, PAGE_MONITORED, sizeof(monitor_pages));
    monitor_join();
}

void monitor_join(void) {
    pthread_mutex_lock(&registration);
    monitor_writer.next = registered;
    registered = &monitor_writer;
    pthread_mutex_unlock(&registration);
}

void monitor_leave(void) {
    pthread_mutex_lock(&registration);
    MonitorWriter **at = &registered;
    while (*at != &monitor_writer) at = &(*at)->next;
    *at = monitor_writer.next;
    pthread_mutex_unlock(&registration);
}

static void prepare_atomic(u64 addr) {
    u8 *mode = &monitor_pages[addr/PAGE_SIZE_G];
    if (!__atomic_load_n(&guest_parallel, __ATOMIC_ACQUIRE) ||
        __atomic_load_n(mode, __ATOMIC_ACQUIRE) == PAGE_MONITORED) return;
    pthread_mutex_lock(&registration);
    if (__atomic_load_n(mode, __ATOMIC_RELAXED) != PAGE_MONITORED) {
        __atomic_store_n(mode, PAGE_PROMOTING, __ATOMIC_RELEASE);
        long rc;
        do rc = syscall(SYS_membarrier, MEMBARRIER_CMD_PRIVATE_EXPEDITED, 0, 0);
        while (rc < 0 && errno == EINTR);
        if (rc < 0) {
            /* The private command registered at startup. GLOBAL provides the
               same ordering if a later runtime policy restricts the command. */
            do rc = syscall(SYS_membarrier, MEMBARRIER_CMD_GLOBAL, 0, 0);
            while (rc < 0 && errno == EINTR);
            if (rc < 0) { perror("rtm: synchronizing atomic page"); _exit(125); }
        }
        /* Claim only the operation active at the barrier. Its release store
           retires this claim. Later writes publish ACTIVE, never CLAIMED. */
        for (MonitorWriter *w = registered; w; w = w->next) {
            unsigned active = WRITER_ACTIVE;
            if (__atomic_compare_exchange_n(&w->phase, &active, WRITER_CLAIMED, false,
                                            __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
                while (__atomic_load_n(&w->phase, __ATOMIC_ACQUIRE) == WRITER_CLAIMED)
                    sched_yield();
            }
        }
        __atomic_store_n(mode, PAGE_MONITORED, __ATOMIC_RELEASE);
    }
    pthread_mutex_unlock(&registration);
}

static unsigned stripe_index(u64 addr) { return (addr / GRANULE) % STRIPES; }

static u64 lock_stripe(unsigned i) {
    u64 seq;
    for (;;) {
        seq = __atomic_load_n(&stripes[i].sequence, __ATOMIC_RELAXED);
        if (!(seq & 1) && __atomic_compare_exchange_n(&stripes[i].sequence, &seq, seq + 1,
                                        false, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) return seq;
        __asm__ volatile("pause");
    }
}

static void release(unsigned i, u64 seq) {
    __atomic_store_n(&stripes[i].sequence, seq, __ATOMIC_RELEASE);
}

/* The host instructions access potentially unaligned guest memory. */
static inline void write_word(u64 addr, unsigned size, u128 value) {
    switch (size) {
    case 1: native_store8(arena, addr, value); break;
    case 2: native_store16(arena, addr, value); break;
    case 4: native_store32(arena, addr, value); break;
    case 8: native_store64(arena, addr, value); break;
    case 16: native_store128(arena, addr, value); break;
    default: abort();
    }
}

static inline u128 read_word(u64 addr, unsigned size) {
    switch (size) {
    case 1: return raw_load8(arena, addr);
    case 2: return raw_load16(arena, addr);
    case 4: return raw_load32(arena, addr);
    case 8: return raw_load64(arena, addr);
    case 16: return raw_load128(arena, addr);
    default: abort();
    }
}

void monitored_store(u64 addr, unsigned size, u128 value) {
    unsigned first = stripe_index(addr), last = stripe_index(addr + size - 1);
    if (first == last) {
        u64 seq = lock_stripe(first);
        write_word(addr, size, value);
        release(first, seq + 2);
        return;
    }
    if (first > last) { unsigned tmp = first; first = last; last = tmp; }
    u64 a = lock_stripe(first), b = lock_stripe(last);
    write_word(addr, size, value);
    release(last, b + 2);
    release(first, a + 2);
}

u128 exclusive_load(u64 addr, unsigned size, u64 *version) {
    check_alignment(addr, size);
    if (addr > VA_SIZE - size) memory_fault(addr);
    prepare_atomic(addr);
    unsigned i = stripe_index(addr);
    u64 seq = lock_stripe(i);
    u128 value = read_word(addr, size);
    *version = seq;
    release(i, seq);
    return value;
}

static bool pending_write(u64 addr, unsigned size) {
    if (!__atomic_load_n(&writer_count, __ATOMIC_ACQUIRE)) return false;
    bool found = false;
    pthread_mutex_lock(&writers_lock);
    for (KernelWrite *w = writers; w; w = w->next) {
        if (addr < w->addr + w->size && w->addr < addr + size) { found = true; break; }
    }
    pthread_mutex_unlock(&writers_lock);
    return found;
}

bool exclusive_store(u64 addr, unsigned size, u64 version, u128 value) {
    check_alignment(addr, size);
    if (addr > VA_SIZE - size) memory_fault(addr);
    unsigned i = stripe_index(addr);
    u64 expected = version;
    if (!__atomic_compare_exchange_n(&stripes[i].sequence, &expected, version + 1,
                                     false, __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) return false;
    bool valid = !pending_write(addr, size);
    if (valid) write_word(addr, size, value);
    release(i, version + 2);
    return valid;
}

static void invalidate(u64 addr, u64 size) {
    u64 count = (addr + size - 1)/GRANULE - addr/GRANULE + 1;
    if (count > STRIPES) count = STRIPES;
    unsigned first = stripe_index(addr);
    for (unsigned n = 0; n < count; n++) {
        unsigned i = (first + n) % STRIPES;
        u64 seq = lock_stripe(i);
        release(i, seq + 2);
    }
}

/* A blocking read may coexist with futexes elsewhere in the same page. Hold
   no mutex across the host system call, and track only its destination. */
void kernel_write_begin(KernelWrite *w, u64 addr, u64 size) {
    w->size = 0;
    if (!size || !__atomic_load_n(&guest_parallel, __ATOMIC_ACQUIRE)) return;
    w->addr = addr;
    w->size = size;
    pthread_mutex_lock(&writers_lock);
    w->next = writers;
    writers = w;
    __atomic_add_fetch(&writer_count, 1, __ATOMIC_RELEASE);
    pthread_mutex_unlock(&writers_lock);
    invalidate(addr, size);
}

void kernel_write_end(KernelWrite *w) {
    if (!w->size) return;
    invalidate(w->addr, w->size);
    pthread_mutex_lock(&writers_lock);
    KernelWrite **p = &writers;
    while (*p != w) p = &(*p)->next;
    *p = w->next;
    __atomic_sub_fetch(&writer_count, 1, __ATOMIC_RELEASE);
    pthread_mutex_unlock(&writers_lock);
}

/* Kernel futex operations may update the same user word using a native RMW. */
static u128 replace_word(u64 addr, unsigned size, u128 old, u128 next) {
    u8 *p = arena + addr;
#define CAS_CASE(N) case sizeof(u##N): { \
        u##N seen = old; \
        __atomic_compare_exchange_n((u##N *)p, &seen, (u##N)next, false, \
                                    __ATOMIC_SEQ_CST, __ATOMIC_RELAXED); \
        return seen; \
    }
    switch (size) {
    CAS_CASE(8) CAS_CASE(16) CAS_CASE(32) CAS_CASE(64)
    case 16:
        if (wide_cas) {
            u64 lo = (u64)old, hi = (u64)(old >> 64);
            __asm__ volatile("lock cmpxchg16b %0"
                : "+m"(*(Cell128 *)p), "+a"(lo), "+d"(hi)
                : "b"((u64)next), "c"((u64)(next >> 64)) : "cc", "memory");
            return ((u128)hi << 64) | lo;
        }
        write_word(addr, size, next);
        return old;
    default: abort();
    }
#undef CAS_CASE
}

/* ADD and SWP return the old word directly with XADD and XCHG on AMD64. */
static u64 fetch_word(u64 addr, unsigned size, unsigned op, u64 arg) {
    switch (size) {
    case 1: return native_fetch8(arena, addr, arg, op);
    case 2: return native_fetch16(arena, addr, arg, op);
    case 4: return native_fetch32(arena, addr, arg, op);
    case 8: return native_fetch64(arena, addr, arg, op);
    default: abort();
    }
}

static u128 rmw_value(unsigned op, u128 old, u128 arg, u128 sign) {
    switch (op) {
    case 1: return old & ~arg;
    case 2: return old ^ arg;
    case 3: return old | arg;
    case 4: return (old ^ sign) > (arg ^ sign) ? old : arg;
    case 5: return (old ^ sign) < (arg ^ sign) ? old : arg;
    case 6: return old > arg ? old : arg;
    case 7: return old < arg ? old : arg;
    default: abort();
    }
}

static bool rmw_step(u64 addr, unsigned size, unsigned op, u128 arg,
                     u128 expected, u128 sign, u128 *result) {
    if (op == 0 || op == 8) {
        *result = fetch_word(addr, size, op, (u64)arg);
        return true;
    }
    if (op == 9) {
        if (size == 16 && !wide_cas) {
            /* In this case the caller holds the stripe, including all CASP peers. */
            *result = read_word(addr, size);
            if (*result == expected) write_word(addr, size, arg);
        } else {
            *result = replace_word(addr, size, expected, arg);
        }
        return true;
    }
    *result = read_word(addr, size);
    return replace_word(addr, size, *result, rmw_value(op, *result, arg, sign)) == *result;
}

u128 atomic_rmw(u64 addr, unsigned size, unsigned op, u128 arg, u128 expected) {
    check_alignment(addr, size);
    if (addr > VA_SIZE - size) memory_fault(addr);
    u128 mask = size == 16 ? ~(u128)0 : (((u128)1 << (8*size)) - 1);
    u128 sign = (u128)1 << (8*size - 1), result;
    arg &= mask;
    expected &= mask;
    if (size != 16 || wide_cas) {
        if (!__atomic_load_n(&guest_parallel, __ATOMIC_ACQUIRE)) {
            while (!rmw_step(addr, size, op, arg, expected, sign, &result)) {}
            return result;
        }
        while (begin_ordinary(addr, size)) {
            bool done = rmw_step(addr, size, op, arg, expected, sign, &result);
            finish_ordinary();
            if (done) return result;
        }
    }
    prepare_atomic(addr);
    unsigned i = stripe_index(addr);
    u64 seq = lock_stripe(i);
    while (!rmw_step(addr, size, op, arg, expected, sign, &result)) {}
    release(i, op == 9 && result != expected ? seq : seq + 2);
    return result;
}
