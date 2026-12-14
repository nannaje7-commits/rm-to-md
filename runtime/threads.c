#include "rtm.h"
#include <errno.h>
#include <linux/futex.h>
#include <linux/sched.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

bool guest_parallel;
static unsigned live_threads = 1;
static _Thread_local u64 clear_tid, robust_head, guest_mask;

typedef struct {
    State state;
    u64 pc, flags, ptid, ctid, mask;
    pthread_mutex_t lock;
    pthread_cond_t ready;
    pid_t tid;
} Start;

static bool word_ptr(u64 addr, int prot) {
    return addr && !(addr & 3) && guest_span(addr, 4, prot);
}

static void *start_guest(void *arg) {
    Start *start = arg;
    monitor_join();
    State state = start->state;
    u64 pc = start->pc;
    guest_mask = start->mask;
    clear_tid = (start->flags & CLONE_CHILD_CLEARTID) ? start->ctid : 0;
    int tid = (int)syscall(SYS_gettid);
    if (start->flags & CLONE_PARENT_SETTID) store32(arena, start->ptid, tid);
    if (start->flags & CLONE_CHILD_SETTID) store32(arena, start->ctid, tid);
    pthread_mutex_lock(&start->lock);
    start->tid = tid;
    pthread_cond_signal(&start->ready);
    pthread_mutex_unlock(&start->lock);
    run_guest(&state, pc);
}

i64 guest_clone(State *s, u64 pc, u64 flags, u64 sp, u64 ptid, u64 tls, u64 ctid) {
    const u64 required = CLONE_VM | CLONE_THREAD | CLONE_SIGHAND;
    const u64 supported = required | CLONE_FS | CLONE_FILES | CLONE_SYSVSEM | CLONE_SETTLS |
        CLONE_PARENT_SETTID | CLONE_CHILD_SETTID | CLONE_CHILD_CLEARTID | CLONE_DETACHED;
    if ((flags & required) != required || (flags & ~supported)) return -ENOSYS;
    /* This backend shares the file table and filesystem context via pthreads. */
    if ((flags & (CLONE_FS | CLONE_FILES)) != (CLONE_FS | CLONE_FILES)) return -ENOSYS;
    if (sp && (sp > VA_SIZE || sp & 15)) return -EINVAL;
    if ((flags & CLONE_PARENT_SETTID) && !word_ptr(ptid, PROT_WRITE)) return -EFAULT;
    if ((flags & CLONE_CHILD_SETTID) && !word_ptr(ctid, PROT_WRITE)) return -EFAULT;
    Start start = {.state = *s, .pc = pc, .flags = flags, .ptid = ptid, .ctid = ctid, .mask = guest_mask,
                   .lock = PTHREAD_MUTEX_INITIALIZER, .ready = PTHREAD_COND_INITIALIZER};
    start.state.x[0] = 0;
    start.state.x[31] = sp ? sp : s->x[31];
    if (flags & CLONE_SETTLS) start.state.tls = tls;
    start.state.reservation = 0;
    /* Only the original guest thread can make the first clone call. */
    if (!s->parallel) monitor_init();
    start.state.parallel = s->parallel = true;
    __atomic_store_n(&guest_parallel, true, __ATOMIC_RELEASE);
    pthread_attr_t attr;
    int err = pthread_attr_init(&attr);
    if (err) return -err;
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_mutex_lock(&start.lock);
    __atomic_add_fetch(&live_threads, 1, __ATOMIC_RELAXED);
    pthread_t thread;
    err = pthread_create(&thread, &attr, start_guest, &start);
    pthread_attr_destroy(&attr);
    if (err) __atomic_sub_fetch(&live_threads, 1, __ATOMIC_RELAXED);
    else while (!start.tid) pthread_cond_wait(&start.ready, &start.lock);
    pid_t tid = start.tid;
    pthread_mutex_unlock(&start.lock);
    pthread_cond_destroy(&start.ready);
    pthread_mutex_destroy(&start.lock);
    return err ? -err : tid;
}

i64 guest_clone3(State *state, u64 pc, u64 addr, u64 size) {
    if (size < CLONE_ARGS_SIZE_VER0) return -EINVAL;
    if (size > PAGE_SIZE_G) return -E2BIG;
    if (!guest_span(addr, size, PROT_READ)) return -EFAULT;
    struct clone_args args = {0};
    memcpy(&args, arena + addr, size < sizeof(args) ? size : sizeof(args));
    for (size_t i = sizeof(args); i < size; i++) if (arena[addr+i]) return -E2BIG;
    if (args.set_tid_size || args.cgroup || args.exit_signal) return -ENOSYS;
    if (!!args.stack != !!args.stack_size || args.stack > VA_SIZE || args.stack_size > VA_SIZE - args.stack)
        return -EINVAL;
    return guest_clone(state, pc, args.flags, args.stack + args.stack_size,
                       args.parent_tid, args.tls, args.child_tid);
}

static i64 guest_futex(u64 a, int op, u32 val, u64 d, u64 e, u32 val3) {
    int cmd = op & FUTEX_CMD_MASK;
    if (a & 3) return -EINVAL;
    if (!word_ptr(a, PROT_READ)) return -EFAULT;
    void *other = NULL, *arg4 = NULL;
    struct timespec timeout;
    switch (cmd) {
    case FUTEX_WAIT: case FUTEX_WAIT_BITSET:
        if (d) {
            if (!guest_span(d, sizeof(timeout), PROT_READ)) return -EFAULT;
            memcpy(&timeout, arena + d, sizeof(timeout));
            arg4 = &timeout;
        }
        break;
    case FUTEX_REQUEUE: case FUTEX_CMP_REQUEUE: case FUTEX_WAKE_OP:
        if (e & 3) return -EINVAL;
        if (!word_ptr(e, cmd == FUTEX_WAKE_OP ? PROT_READ|PROT_WRITE : PROT_READ)) return -EFAULT;
        other = arena + e;
        arg4 = (void *)(uintptr_t)(u32)d;
        break;
    case FUTEX_WAKE: case FUTEX_WAKE_BITSET: break;
    default: return -ENOSYS;
    }
    KernelWrite w;
    kernel_write_begin(&w, e, cmd == FUTEX_WAKE_OP ? 4 : 0);
    long ret = syscall(SYS_futex, arena + a, op, val, arg4, other, val3);
    int error = errno;
    kernel_write_end(&w);
    return ret == -1 ? -error : ret;
}

static void robust_owner(u64 node, i64 offset, u32 tid) {
    if (node & 1) return; /* priority-inheritance futexes use a different protocol */
    u64 addr = node + (u64)offset;
    if (!word_ptr(addr, PROT_READ|PROT_WRITE)) return;
    u32 old = load32(arena, addr);
    while ((old & FUTEX_TID_MASK) == tid) {
        u32 changed = (old & FUTEX_WAITERS) | FUTEX_OWNER_DIED;
        u32 observed = atomic_rmw(addr, 4, 9, changed, old);
        if (observed == old) {
            if (old & FUTEX_WAITERS) syscall(SYS_futex, arena + addr, FUTEX_WAKE, 1, NULL, NULL, 0);
            break;
        }
        old = observed;
    }
}

static void robust_exit(void) {
    if (!robust_head || !guest_span(robust_head, 24, PROT_READ)) return;
    u64 node = load64(arena, robust_head), pending = load64(arena, robust_head+16);
    i64 offset = (i64)load64(arena, robust_head+8);
    u32 tid = (u32)syscall(SYS_gettid);
    for (unsigned i = 0; i < 2048 && (node & ~1ULL) != robust_head; i++) {
        u64 item = node & ~1ULL;
        if (!guest_span(item, 8, PROT_READ)) break;
        u64 next = load64(arena, item);
        if (node != pending) robust_owner(node, offset, tid);
        node = next;
    }
    if (pending) robust_owner(pending, offset, tid);
}

#ifdef RTM_PROFILE_GENERATE
extern int __llvm_profile_write_file(void);

static void write_profile(void) {
    __llvm_profile_write_file();
}

_Noreturn void guest_exit_group(int status) {
    /* Guest process exit bypasses the host atexit handlers. A terminating
       guest thread can race another caller of exit_group. */
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    pthread_once(&once, write_profile);
    _exit(status);
}
#endif

_Noreturn void guest_exit(int status) {
    robust_exit();
    if (word_ptr(clear_tid, PROT_WRITE)) {
        store32(arena, clear_tid, 0);
        syscall(SYS_futex, arena + clear_tid, FUTEX_WAKE, 1, NULL, NULL, 0);
    }
    if (__atomic_load_n(&guest_parallel, __ATOMIC_ACQUIRE)) monitor_leave();
    if (__atomic_sub_fetch(&live_threads, 1, __ATOMIC_ACQ_REL) == 0) guest_exit_group(status);
    pthread_exit(NULL);
}

i64 thread_syscall(u64 nr, u64 a, u64 b, u64 c, u64 d, u64 e, u64 f) {
    long n;
    switch (nr) {
    case 96: clear_tid = a; return syscall(SYS_gettid);
    case 98: return guest_futex(a, (int)b, (u32)c, d, e, (u32)f);
    case 99:
        if (b != 24) return -EINVAL;
        robust_head = a;
        return 0;
    case 100:
        if (a && a != (u64)syscall(SYS_gettid)) return -ENOSYS;
        if (!guest_span(b, 8, PROT_WRITE) || !guest_span(c, 8, PROT_WRITE)) return -EFAULT;
        store64(arena, b, robust_head);
        store64(arena, c, 24);
        return 0;
    case 122: case 123: {
        if (!guest_span(c, b, nr == 122 ? PROT_READ : PROT_WRITE)) return -EFAULT;
        KernelWrite w;
        kernel_write_begin(&w, c, nr == 123 ? b : 0);
        n = syscall(nr == 122 ? SYS_sched_setaffinity : SYS_sched_getaffinity, (int)a, b, arena+c);
        int error = errno;
        kernel_write_end(&w);
        return n < 0 ? -error : n;
    }
    case 124: return sched_yield();
    case 135: { /* Guest signal mask, inherited by clone. */
        if (d != 8) return -EINVAL;
        if ((b && !guest_span(b,8,PROT_READ)) || (c && !guest_span(c,8,PROT_WRITE))) return -EFAULT;
        u64 old = guest_mask;
        if (b) {
            u64 mask = load64(arena,b) & ~((1ULL << (SIGKILL-1)) | (1ULL << (SIGSTOP-1)));
            if (a == SIG_BLOCK) guest_mask |= mask;
            else if (a == SIG_UNBLOCK) guest_mask &= ~mask;
            else if (a == SIG_SETMASK) guest_mask = mask;
            else return -EINVAL;
        }
        if (c) store64(arena,c,old);
        return 0;
    }
    case 168: { /* getcpu */
        if ((a && !guest_span(a,4,PROT_WRITE)) || (b && !guest_span(b,4,PROT_WRITE))) return -EFAULT;
        unsigned cpu, node;
        n = syscall(SYS_getcpu, &cpu, &node, NULL);
        if (n < 0) return -errno;
        if (a) store32(arena,a,cpu);
        if (b) store32(arena,b,node);
        return 0;
    }
    case 178: return syscall(SYS_gettid);
    default: return -ENOSYS;
    }
}
