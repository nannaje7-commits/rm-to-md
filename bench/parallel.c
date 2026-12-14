/* Independent blocks, the same number of updates at every thread count. */
#define _GNU_SOURCE
#include <inttypes.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { BLOCKS = 256, MAX_WORKERS = 128 };
static uint64_t results[BLOCKS];
static unsigned workers, iterations;
static pthread_barrier_t start;
static _Alignas(64) _Atomic uint64_t counter;
static int shared;

static void *work(void *p) {
    unsigned id = (uintptr_t)p;
    pthread_barrier_wait(&start);
    if (shared) {
        uint64_t sum = 0;
        for (unsigned block = id; block < BLOCKS; block += workers)
            for (unsigned i = 0; i < iterations; i++)
                sum += atomic_fetch_add_explicit(&counter, 1, memory_order_relaxed);
        results[id] = sum;
        return NULL;
    }
    for (unsigned block = id; block < BLOCKS; block += workers) {
        uint64_t x = (block + UINT64_C(117)) * UINT64_C(0x9e3779b97f4a7c15);
        for (unsigned i = 0; i < iterations; i++) {
            x ^= x >> 29;
            x *= UINT64_C(0xd6e8feb86659fd93);
            x = (x << 17) | (x >> 47);
            x += i;
        }
        results[block] = x;
    }
    return NULL;
}

int main(int argc, char **argv) {
    if (argc != 3 && (argc != 4 || strcmp(argv[3], "shared"))) return 2;
    shared = argc == 4;
    workers = strtoul(argv[1], NULL, 10);
    iterations = strtoul(argv[2], NULL, 10);
    if (!workers || workers > MAX_WORKERS || !iterations) return 2;
    pthread_t threads[MAX_WORKERS];
    if (pthread_barrier_init(&start, NULL, workers)) return 1;
    for (unsigned i = 1; i < workers; i++)
        if (pthread_create(&threads[i], NULL, work, (void *)(uintptr_t)i)) return 1;
    work(NULL);
    for (unsigned i = 1; i < workers; i++) if (pthread_join(threads[i], NULL)) return 1;
    pthread_barrier_destroy(&start);
    uint64_t sum = 0;
    if (shared) {
        uint64_t count = (uint64_t)BLOCKS * iterations;
        for (unsigned i = 0; i < workers; i++) sum += results[i];
        if (counter != count || sum != (count/2)*(count-1)) return 1;
    } else {
        for (unsigned i = 0; i < BLOCKS; i++) sum ^= results[i];
    }
    printf("%016" PRIx64 "\n", sum);
    return 0;
}
