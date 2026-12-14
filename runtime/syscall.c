#include "rtm.h"
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>


/* The four architecture-specific O_* bits occupy different positions. */
static int open_flags(u64 arm) {
    int host = (int)(arm & ~(040000 | 0100000 | 0200000 | 0400000));
    if (arm & 040000) host |= O_DIRECTORY;
    if (arm & 0100000) host |= O_NOFOLLOW;
    if (arm & 0200000) host |= O_DIRECT;
    if (arm & 0400000) host |= O_LARGEFILE;
    return host;
}

typedef struct {
    u64 dev, ino;
    u32 mode, nlink, uid, gid;
    u64 rdev, pad;
    i64 size;
    i32 blksize, pad2;
    i64 blocks;
    struct timespec times[3];
    u64 unused;
} ArmStat;
_Static_assert(sizeof(ArmStat) == 128, "AArch64 stat ABI");

static i64 write_stat(u64 addr, const struct stat *st) {
    if (!guest_span(addr, sizeof(ArmStat), PROT_WRITE)) return -EFAULT;
    ArmStat out = {
        .dev = st->st_dev, .ino = st->st_ino, .mode = st->st_mode, .nlink = st->st_nlink,
        .uid = st->st_uid, .gid = st->st_gid, .rdev = st->st_rdev, .size = st->st_size,
        .blksize = st->st_blksize, .blocks = st->st_blocks,
        .times = {st->st_atim, st->st_mtim, st->st_ctim}
    };
    KernelWrite w;
    kernel_write_begin(&w, addr, sizeof(out));
    memcpy(arena + addr, &out, sizeof(out));
    kernel_write_end(&w);
    return 0;
}

static i64 vector_io(bool output, int fd, u64 addr, u64 count) {
    if (count > IOV_MAX) return -EINVAL;
    if (!guest_span(addr, count * 16, PROT_READ)) return -EFAULT;
    struct iovec host[IOV_MAX];
    for (size_t i = 0; i < count; i++) {
        u64 base = load64(arena, addr + i * 16), len = load64(arena, addr + i * 16 + 8);
        if (!guest_span(base, len, output ? PROT_READ : PROT_WRITE)) return -EFAULT;
        host[i].iov_base = len ? arena + base : NULL;
        host[i].iov_len = len;
    }
    KernelWrite spans[IOV_MAX];
    if (!output) {
        for (size_t i = 0; i < count; i++) {
            u64 base = host[i].iov_len ? (u8 *)host[i].iov_base - arena : 0;
            kernel_write_begin(&spans[i], base, host[i].iov_len);
        }
    }
    i64 res = output ? writev(fd, host, count) : readv(fd, host, count);
    int error = errno;
    if (!output) for (size_t i = count; i > 0; i--) kernel_write_end(&spans[i-1]);
    return res < 0 ? -error : res;
}

u64 guest_syscall(State *state, u64 resume_pc, u64 nr, u64 a, u64 b, u64 c, u64 d, u64 e, u64 f) {
    i64 res;
    const char *path;
    struct stat st;
    KernelWrite out = {0};
    switch (nr) {
    case 29: /* ioctl */
        if (b != TIOCGWINSZ) return -ENOTTY;
        if (!guest_span(c, sizeof(struct winsize), PROT_WRITE)) return -EFAULT;
        kernel_write_begin(&out, c, sizeof(struct winsize));
        res = ioctl(a, TIOCGWINSZ, arena + c);
        break;
    case 56: /* openat */
        path = guest_path(b);
        if (!path) return -errno;
        res = openat((int)a, path, open_flags(c), (mode_t)d);
        break;
    case 57: res = close((int)a); break;
    case 62: res = lseek((int)a, (i64)b, c); break;
    case 63: case 64: /* read, write */
        if (!guest_span(b, c, nr == 63 ? PROT_WRITE : PROT_READ)) return -EFAULT;
        kernel_write_begin(&out, b, nr == 63 ? c : 0);
        res = nr == 63 ? read(a, c ? arena + b : NULL, c) : write(a, c ? arena + b : NULL, c);
        break;
    case 65: case 66: return vector_io(nr == 66, a, b, c);
    case 78: /* readlinkat */
        path = guest_path(b);
        if (!path) return -errno;
        if (!guest_span(c, d, PROT_WRITE)) return -EFAULT;
        if (!d) return -EINVAL;
        kernel_write_begin(&out, c, d);
        res = readlinkat((int)a, path, (char *)arena + c, d);
        break;
    case 79: /* newfstatat */
        path = guest_path(b);
        if (!path) return -errno;
        if (fstatat((int)a, path, &st, d) < 0) return -errno;
        return write_stat(c, &st);
    case 80:
        if (fstat((int)a, &st) < 0) return -errno;
        return write_stat(b, &st);
    case 93: guest_exit((int)a);
    case 94: guest_exit_group((int)a);
    case 96: case 98: case 99: case 100: case 122: case 123: case 124:
    case 135: case 168: case 178: return thread_syscall(nr,a,b,c,d,e,f);
    case 101: case 115: { /* nanosleep / clock_nanosleep */
        u64 req = nr == 101 ? a : c, rem = nr == 101 ? b : d;
        if (!guest_span(req, sizeof(struct timespec), PROT_READ)) return -EFAULT;
        struct timespec duration, left;
        memcpy(&duration, arena + req, sizeof(duration));
        int error = clock_nanosleep(nr == 101 ? CLOCK_MONOTONIC : (int)a,
                                    nr == 101 ? 0 : (int)b, &duration, &left);
        if (error == EINTR && rem && (nr == 101 || !(b & TIMER_ABSTIME))) {
            if (!guest_span(rem, sizeof(left), PROT_WRITE)) return -EFAULT;
            store64(arena, rem, left.tv_sec);
            store64(arena, rem + 8, left.tv_nsec);
        }
        return -error;
    }
    case 113: { /* clock_gettime */
        if (!guest_span(b, sizeof(struct timespec), PROT_WRITE)) return -EFAULT;
        struct timespec ts;
        if (clock_gettime((int)a, &ts)) return -errno;
        store64(arena, b, ts.tv_sec);
        store64(arena, b + 8, ts.tv_nsec);
        return 0;
    }
    case 172: return getpid();
    case 173: return getppid();
    case 174: return getuid();
    case 175: return geteuid();
    case 176: return getgid();
    case 177: return getegid();
    case 214: return guest_brk(a);
    case 215: return guest_munmap(a, b);
    case 220: return guest_clone(state,resume_pc,a,b,c,d,e);
    case 435: return guest_clone3(state,resume_pc,a,b);
    case 222: return guest_mmap(a, b, c, d, e, f);
    case 226: return guest_mprotect(a, b, c);
    case 233: return guest_madvise(a,b,(int)c);
    case 278:
        if (!guest_span(a, b, PROT_WRITE)) return -EFAULT;
        kernel_write_begin(&out, a, b);
        res = getrandom(b ? arena + a : NULL, b, c);
        break;
    default: return -ENOSYS;
    }
    int error = errno;
    kernel_write_end(&out);
    return res == -1 ? -error : res;
}
