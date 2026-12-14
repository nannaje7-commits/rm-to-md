#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>

extern int exercise_lse(void *p);
extern int interference(void *target, void *counter);
extern void add_mixed(void *target, unsigned count, unsigned lse);
extern void add_pair(void *target, unsigned count);
static _Alignas(64) unsigned char data[128];
static _Alignas(64) atomic_uint completed;
static _Alignas(64) atomic_uint stop;
static _Alignas(64) uint64_t scalar, pair[2];
static pthread_barrier_t ready;
enum { WORKERS = 6, UPDATES = 3000 };
enum { PAGE_COUNT = 96 };
static struct {
    _Alignas(4096) uint64_t word;
    _Alignas(64) atomic_uint progress;
} pages[PAGE_COUNT];
static atomic_uint selected;

static void *write_pages(void *unused) {
    (void)unused;
    for (unsigned step = 1; ; step++) {
        unsigned i = atomic_load_explicit(&selected, memory_order_acquire);
        if (i == PAGE_COUNT) return NULL;
        uint64_t bits = -(uint64_t)(step & 1);
        __asm__ volatile("str %0,[%1]" :: "r"(bits), "r"(&pages[i].word) : "memory");
        atomic_store_explicit(&pages[i].progress, step, memory_order_release);
    }
}

static void *add(void *arg) {
    pthread_barrier_wait(&ready);
    add_mixed(&scalar, UPDATES, (uintptr_t)arg & 1);
    add_pair(pair, UPDATES);
    return NULL;
}

static void *writer(void *unused) {
    (void)unused;
    unsigned i = 0;
    while (!atomic_load_explicit(&stop, memory_order_relaxed)) {
        /* Overlaps the first two bytes of the next cache line. */
        uint32_t pattern = i & 1 ? 0 : UINT32_MAX;
        __asm__ volatile("stur %w0,[%1,#-2]" :: "r"(pattern), "r"(data + 64) : "memory");
        atomic_store_explicit(&completed, ++i, memory_order_release);
    }
    return NULL;
}

int main(void) {
    if (exercise_lse(data)) return 1;
    pthread_t t;
    if (pthread_create(&t, NULL, writer, NULL)) return 2;
    for (int i = 0; i < 500; i++)
        if (interference(data + 64, &completed) == 0) return 3;
    atomic_store(&stop, 1);
    if (pthread_join(t, NULL) || exercise_lse(data)) return 4;
    pthread_t threads[WORKERS];
    if (pthread_barrier_init(&ready, NULL, WORKERS)) return 5;
    for (unsigned i = 0; i < WORKERS; i++)
        if (pthread_create(&threads[i], NULL, add, (void *)(uintptr_t)i)) return 6;
    for (unsigned i = 0; i < WORKERS; i++)
        if (pthread_join(threads[i], NULL)) return 7;
    pthread_barrier_destroy(&ready);
    if (scalar != WORKERS*UPDATES || pair[0] != scalar || pair[1] != scalar) return 8;
    if (pthread_create(&t, NULL, write_pages, NULL)) return 9;
    for (unsigned i = 0; i < PAGE_COUNT; i++) {
        atomic_store_explicit(&selected, i, memory_order_release);
        while (!atomic_load_explicit(&pages[i].progress, memory_order_acquire)) {}
        if (interference(&pages[i].word, &pages[i].progress) == 0) return 10;
    }
    atomic_store_explicit(&selected, PAGE_COUNT, memory_order_release);
    if (pthread_join(t, NULL)) return 11;
    puts("LSE, CASP, mixed atomic updates, overlapping stores and first reservations on 96 pages ok");
    return 0;
}
