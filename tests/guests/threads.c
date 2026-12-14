#define _GNU_SOURCE
#include <errno.h>
#include <time.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

enum { WORKERS = 8, UPDATES = 6000 };
static _Thread_local unsigned tls_word = 17;
static pthread_barrier_t barrier;
static pthread_cond_t cond = PTHREAD_COND_INITIALIZER;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER, robust;
static unsigned arrived, gate, protected_count, detached_done;
static atomic_uint counter;
static int tids[WORKERS], failure;
static unsigned payload;

static void check(int bad) { if (bad) __atomic_store_n(&failure, 1, __ATOMIC_RELAXED); }
static void *worker(void *arg) {
    unsigned id = (uintptr_t)arg;
    unsigned char *page = mmap(NULL, 4096, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANONYMOUS, -1, 0);
    if (page == MAP_FAILED) abort();
    page[0] = id;
    check(tls_word != 17);
    tls_word = id + 29;
    tids[id] = syscall(SYS_gettid);
    cpu_set_t available;
    int cpu = sched_getcpu();
    check(cpu < 0 || sched_getaffinity(0, sizeof(available), &available) ||
          cpu >= CPU_SETSIZE || !CPU_ISSET(cpu, &available));
    if (cpu >= 0 && cpu < CPU_SETSIZE) {
        cpu_set_t single;
        CPU_ZERO(&single);
        CPU_SET(cpu,&single);
        check(sched_setaffinity(0,sizeof(single),&single) || sched_getcpu() != cpu);
    }
    pthread_mutex_lock(&lock);
    arrived++;
    pthread_cond_broadcast(&cond);
    while (!gate) pthread_cond_wait(&cond, &lock);
    check(payload != 0x31415926);
    pthread_mutex_unlock(&lock);
    for (unsigned i = 0; i < UPDATES; i++) {
        atomic_fetch_add_explicit(&counter, 1, memory_order_relaxed);
        if ((i & 31) == 0) {
            pthread_mutex_lock(&lock);
            protected_count++;
            pthread_mutex_unlock(&lock);
        }
    }
    pthread_barrier_wait(&barrier);
    check(counter != WORKERS*UPDATES || page[0] != id);
    munmap(page, 4096);
    return (void *)(uintptr_t)tls_word;
}

static void *leave_locked(void *unused) {
    (void)unused;
    if (pthread_mutex_lock(&robust)) abort();
    return NULL;
}

static void *detached(void *unused) {
    (void)unused;
    pthread_mutex_lock(&lock);
    detached_done++;
    pthread_cond_signal(&cond);
    pthread_mutex_unlock(&lock);
    return NULL;
}

int main(int argc, char **argv) {
    if (argc > 1 && argv[1][0] == 'r') {
        pthread_mutexattr_t attr;
        pthread_mutexattr_init(&attr);
        if (pthread_mutexattr_setrobust(&attr,PTHREAD_MUTEX_ROBUST) || pthread_mutex_init(&robust,&attr)) return 1;
        pthread_t t;
        if (pthread_create(&t,NULL,leave_locked,NULL) || pthread_join(t,NULL)) return 2;
        if (pthread_mutex_lock(&robust) != EOWNERDEAD || pthread_mutex_consistent(&robust)) return 3;
        pthread_mutex_unlock(&robust);
        puts("robust owner death ok");
        return 0;
    }
    int word = 9;
    struct timespec timeout = {.tv_nsec = 1000000};
    if (syscall(SYS_futex,&word,128,9,&timeout,0,0) != -1 || errno != ETIMEDOUT) return 5;
    if (syscall(SYS_futex,&word,128,8,NULL,0,0) != -1 || errno != EAGAIN) return 6;
    if (nanosleep(&timeout,NULL)) return 7;
    int main_tid = syscall(SYS_gettid);
    pthread_t threads[WORKERS];
    pthread_barrier_init(&barrier, NULL, WORKERS);
    for (unsigned i=0; i<WORKERS; i++)
        if (pthread_create(&threads[i],NULL,worker,(void *)(uintptr_t)i)) return 1;
    pthread_mutex_lock(&lock);
    while (arrived != WORKERS) pthread_cond_wait(&cond,&lock);
    payload = 0x31415926;
    gate = 1;
    pthread_cond_broadcast(&cond);
    pthread_mutex_unlock(&lock);
    for (unsigned i=0; i<WORKERS; i++) {
        void *value;
        if (pthread_join(threads[i],&value) || (uintptr_t)value != i+29) return 2;
        check(tids[i] == main_tid || tids[i] <= 0);
        for (unsigned j=0; j<i; j++) check(tids[i] == tids[j]);
    }
    check(tls_word != 17 || protected_count != WORKERS*((UPDATES+31)/32));
    pthread_barrier_destroy(&barrier);
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr,PTHREAD_CREATE_DETACHED);
    for (unsigned i=0; i<16; i++) {
        pthread_t t;
        if (pthread_create(&t,&attr,detached,NULL)) return 4;
    }
    pthread_attr_destroy(&attr);
    pthread_mutex_lock(&lock);
    while (detached_done < 16) pthread_cond_wait(&cond,&lock);
    pthread_mutex_unlock(&lock);
    if (failure) return 3;
    puts("TLS, TID, mutex, condvar, barrier, atomic count, mmap, join and detach ok");
    return 0;
}
