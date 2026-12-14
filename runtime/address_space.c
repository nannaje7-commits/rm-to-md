#include "rtm.h"
#include <elf.h>
#include <errno.h>
#include <stdio.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

enum { MAPPED = 8, IMAGE_CODE = 16 };
static pthread_mutex_t maps = PTHREAD_MUTEX_INITIALIZER;
static u8 pages[VA_SIZE / PAGE_SIZE_G];
static u64 heap_start, heap_end;
u8 *arena;

static u64 page_up(u64 v) { return (v + PAGE_SIZE_G - 1) & -PAGE_SIZE_G; }
static u64 page_down(u64 v) { return v & -PAGE_SIZE_G; }

static void fatal(const char *msg) {
    perror(msg);
    exit(125);
}

static bool in_bounds(u64 addr, u64 len) {
    return addr < VA_SIZE && len <= VA_SIZE - addr;
}

bool guest_span(u64 addr, u64 len, int prot) {
    if (!len) return true;
    if (!in_bounds(addr, len)) return false;
    unsigned required = MAPPED | prot;
    for (u64 p = addr / PAGE_SIZE_G; p <= (addr + len - 1) / PAGE_SIZE_G; p++)
        if ((__atomic_load_n(&pages[p], __ATOMIC_ACQUIRE) & required) != required) return false;
    return true;
}

const char *guest_path(u64 addr) {
    for (size_t n = 0; n < PATH_MAX;) {
        size_t span = PAGE_SIZE_G - ((addr + n) % PAGE_SIZE_G);
        if (span > PATH_MAX - n) span = PATH_MAX - n;
        if (!guest_span(addr + n, span, PROT_READ)) {
            errno = EFAULT;
            return NULL;
        }
        if (memchr(arena + addr + n, 0, span)) return (const char *)(arena + addr);
        n += span;
    }
    errno = ENAMETOOLONG;
    return NULL;
}

static void mark(u64 addr, u64 len, int value) {
    for (u64 off = 0; off < len; off += PAGE_SIZE_G)
        __atomic_store_n(&pages[(addr+off)/PAGE_SIZE_G], value, __ATOMIC_RELEASE);
}

static bool free_pages(u64 addr, u64 len) {
    for (u64 off = 0; off < len; off += PAGE_SIZE_G)
        if (pages[(addr + off) / PAGE_SIZE_G]) return false;
    return true;
}

static bool has_code(u64 addr, u64 len) {
    for (u64 off = 0; off < len; off += PAGE_SIZE_G)
        if (pages[(addr + off) / PAGE_SIZE_G] & IMAGE_CODE) return true;
    return false;
}

static int replace(u64 addr, u64 len, int prot, int flags, int fd, u64 offset) {
    KernelWrite w;
    kernel_write_begin(&w, addr, len);
    void *p = mmap(arena + addr, len, prot, MAP_FIXED | flags, fd, offset);
    int error = errno;
    kernel_write_end(&w);
    return p == MAP_FAILED ? -error : 0;
}

void init_memory(void) {
    arena = mmap(NULL, VA_SIZE, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (arena == MAP_FAILED) fatal("rtm: reserving guest address space");
    for (size_t i = 0; i < segment_count; i++) {
        const Segment *s = &segments[i];
        u64 first = page_down(s->va), end = page_up(s->va + s->memsz);
        if (mprotect(arena + first, end - first, PROT_READ | PROT_WRITE)) fatal("rtm: loading ELF");
        if (s->filesz) memcpy(arena + s->va, guest_image + s->offset, s->filesz);
        int prot = ((s->flags & (PF_R | PF_X)) ? PROT_READ : 0) | ((s->flags & PF_W) ? PROT_WRITE : 0);
        if (mprotect(arena + first, end - first, prot)) fatal("rtm: protecting ELF");
        mark(first, end - first, MAPPED | prot | ((s->flags & PF_X) ? IMAGE_CODE : 0));
        heap_start = end;
    }
    heap_end = heap_start;
    if (mprotect(arena + STACK_BOTTOM, STACK_TOP - STACK_BOTTOM, PROT_READ | PROT_WRITE))
        fatal("rtm: creating guest stack");
    mark(STACK_BOTTOM, STACK_TOP - STACK_BOTTOM, MAPPED | PROT_READ | PROT_WRITE);
}

static i64 unmap_locked(u64 addr, u64 len) {
    if (!len || addr % PAGE_SIZE_G || !in_bounds(addr, len)) return -EINVAL;
    len = page_up(len);
    if (has_code(addr, len)) return -EPERM;
    int err = replace(addr, len, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (!err) mark(addr, len, 0);
    return err;
}

static i64 protect_locked(u64 addr, u64 len, u64 prot) {
    if (addr % PAGE_SIZE_G || !in_bounds(addr, len)) return -EINVAL;
    if (prot & ~(u64)(PROT_READ | PROT_WRITE)) return -EOPNOTSUPP;
    len = page_up(len);
    if (!guest_span(addr, len, 0)) return -ENOMEM;
    if (has_code(addr, len)) return -EPERM;
    if (mprotect(arena + addr, len, prot)) return -errno;
    mark(addr, len, MAPPED | prot);
    return 0;
}

static i64 map_locked(u64 addr, u64 len, u64 prot, u64 flags, int fd, u64 offset) {
    if (!len || len > STACK_BOTTOM || offset % PAGE_SIZE_G) return -EINVAL;
    if (prot & ~(u64)(PROT_READ | PROT_WRITE)) return -EOPNOTSUPP;
    const u64 allowed = MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED | MAP_FIXED_NOREPLACE |
                        MAP_NORESERVE | MAP_DENYWRITE | MAP_STACK;
    if (!(flags & MAP_PRIVATE) || flags & ~allowed) return -EOPNOTSUPP;
    len = page_up(len);
    if (flags & (MAP_FIXED | MAP_FIXED_NOREPLACE)) {
        if (addr < PAGE_SIZE_G || addr % PAGE_SIZE_G || !in_bounds(addr, len)) return -EINVAL;
        if (has_code(addr, len)) return -EPERM;
        if ((flags & MAP_FIXED_NOREPLACE) && !free_pages(addr, len)) return -EEXIST;
    } else {
        addr = page_down(addr);
        if (!addr || addr > STACK_BOTTOM - len || !free_pages(addr, len)) {
            u64 run = 0;
            for (addr = 0xc0000000; addr < STACK_BOTTOM; addr += PAGE_SIZE_G) {
                run = pages[addr / PAGE_SIZE_G] ? 0 : run + PAGE_SIZE_G;
                if (run == len) break;
            }
            if (run != len) return -ENOMEM;
            addr += PAGE_SIZE_G - len;
        }
    }
    int host_flags = MAP_PRIVATE | (flags & (MAP_ANONYMOUS | MAP_NORESERVE));
    int err = replace(addr, len, prot, host_flags, fd, offset);
    if (err) return err;
    mark(addr, len, MAPPED | prot);
    return addr;
}

static u64 brk_locked(u64 addr) {
    if (addr < heap_start || addr > 0xc0000000) return heap_end;
    u64 old = page_up(heap_end), end = page_up(addr);
    if (end > old) {
        if (!free_pages(old, end - old) || mprotect(arena + old, end - old, PROT_READ | PROT_WRITE))
            return heap_end;
        mark(old, end - old, MAPPED | PROT_READ | PROT_WRITE);
    } else if (end < old && unmap_locked(end, old - end)) {
        return heap_end;
    }
    heap_end = addr;
    return heap_end;
}


i64 guest_mmap(u64 addr, u64 len, u64 prot, u64 flags, int fd, u64 offset) {
    pthread_mutex_lock(&maps);
    i64 result = map_locked(addr, len, prot, flags, fd, offset);
    pthread_mutex_unlock(&maps);
    return result;
}

i64 guest_munmap(u64 addr, u64 len) {
    pthread_mutex_lock(&maps);
    i64 result = unmap_locked(addr, len);
    pthread_mutex_unlock(&maps);
    return result;
}

i64 guest_mprotect(u64 addr, u64 len, u64 prot) {
    pthread_mutex_lock(&maps);
    i64 result = protect_locked(addr, len, prot);
    pthread_mutex_unlock(&maps);
    return result;
}

u64 guest_brk(u64 addr) {
    pthread_mutex_lock(&maps);
    u64 result = brk_locked(addr);
    pthread_mutex_unlock(&maps);
    return result;
}

i64 guest_madvise(u64 addr, u64 len, int advice) {
    if (addr % PAGE_SIZE_G || !in_bounds(addr, len)) return -EINVAL;
    bool discard = advice == MADV_DONTNEED || advice == MADV_FREE;
    if (!discard && advice != MADV_NORMAL && advice != MADV_RANDOM &&
        advice != MADV_SEQUENTIAL && advice != MADV_WILLNEED &&
        advice != MADV_HUGEPAGE && advice != MADV_NOHUGEPAGE) return -EINVAL;
    pthread_mutex_lock(&maps);
    i64 result = -ENOMEM;
    if (guest_span(addr, len, 0)) {
        result = -EPERM;
        if (!discard || !has_code(addr, page_up(len))) {
            KernelWrite w;
            kernel_write_begin(&w, addr, discard ? page_up(len) : 0);
            result = madvise(arena + addr, len, advice) < 0 ? -errno : 0;
            kernel_write_end(&w);
        }
    }
    pthread_mutex_unlock(&maps);
    return result;
}
