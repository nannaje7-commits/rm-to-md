#include "rtm.h"
#include <elf.h>
#include <errno.h>
#include <inttypes.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/auxv.h>
#include <sys/random.h>
#include <time.h>
#include <unistd.h>

_Noreturn void bad_instruction(u64 pc, u32 word) {
    fprintf(stderr, "rtm: unsupported A64 instruction 0x%08x at guest PC 0x%" PRIx64 "\n", word, pc);
    exit(126);
}

_Noreturn void bad_target(u64 pc) {
    fprintf(stderr, "rtm: invalid instruction address 0x%" PRIx64 "\n", pc);
    exit(126);
}

_Noreturn void memory_fault(u64 addr) {
    fprintf(stderr, "rtm: invalid guest memory access at 0x%" PRIx64 "\n", addr);
    raise(SIGSEGV);
    _exit(128 + SIGSEGV);
}

u64 counter_ticks(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (u64)ts.tv_sec * 1000000000ULL + ts.tv_nsec;
}

static u64 push(u64 *sp, const void *src, size_t len) {
    if (len > *sp - STACK_BOTTOM) {
        fputs("rtm: guest arguments exceed stack space\n", stderr);
        exit(125);
    }
    *sp -= len;
    memcpy(arena + *sp, src, len);
    return *sp;
}

static u64 make_stack(int argc, char **argv, char **env) {
    size_t envc = 0;
    while (env[envc]) envc++;
    u64 *table = calloc((size_t)argc + envc + 48, sizeof(u64));
    if (!table) { perror("rtm: initial stack"); exit(125); }
    u64 sp = STACK_TOP;
    size_t n = 0;
    table[n++] = argc;
    for (int i = 0; i < argc; i++) table[n++] = push(&sp, argv[i], strlen(argv[i]) + 1);
    table[n++] = 0;
    for (size_t i = 0; i < envc; i++) table[n++] = push(&sp, env[i], strlen(env[i]) + 1);
    table[n++] = 0;
    u8 random[16];
    for (size_t i = 0; i < sizeof(random);) {
        ssize_t res = getrandom(random + i, sizeof(random) - i, 0);
        if (res < 0 && errno == EINTR) continue;
        if (res <= 0) { perror("rtm: AT_RANDOM"); exit(125); }
        i += res;
    }
    const Elf64_Ehdr *header = (const Elf64_Ehdr *)guest_image;
    u64 phdr = phdr_addr ? phdr_addr : push(&sp, guest_image + header->e_phoff, phdr_count * sizeof(Elf64_Phdr));
    u64 aux[][2] = {
        {AT_PHDR, phdr}, {AT_PHENT, sizeof(Elf64_Phdr)}, {AT_PHNUM, phdr_count},
        {AT_PAGESZ, PAGE_SIZE_G}, {AT_BASE, 0}, {AT_ENTRY, entry_pc},
        {AT_UID, getuid()}, {AT_EUID, geteuid()}, {AT_GID, getgid()}, {AT_EGID, getegid()},
        {AT_SECURE, getauxval(AT_SECURE)}, {AT_CLKTCK, sysconf(_SC_CLK_TCK)}, {AT_HWCAP, 1U << 8} /* AArch64 HWCAP_ATOMICS */,
        {AT_HWCAP2, 0}, {AT_RANDOM, push(&sp, random, sizeof(random))}, {AT_EXECFN, table[1]},
        {AT_PLATFORM, push(&sp, "aarch64", 8)}, {AT_NULL, 0}
    };
    memcpy(table + n, aux, sizeof(aux));
    size_t bytes = n * sizeof(u64) + sizeof(aux);
    sp -= (sp - bytes) & 15;
    push(&sp, table, bytes);
    free(table);
    return sp;
}

_Noreturn void run_guest(State *state, u64 pc) {
    const Region *r = lookup(pc);
    for (;;) {
        if (pc & 3) bad_target(pc);
        if (pc < r->start || pc >= r->end) r = lookup(pc);
        pc = r->run(state, arena, pc);
        if (state->syscall_pending) {
            state->syscall_pending = false;
            u64 *x = state->x;
            x[0] = guest_syscall(state, pc, x[8], x[0], x[1], x[2], x[3], x[4], x[5]);
        }
    }
}

int main(int argc, char **argv, char **envp) {
    init_memory();
    State state = {0};
    state.x[31] = make_stack(argc, argv, envp);
    run_guest(&state, entry_pc);
}
