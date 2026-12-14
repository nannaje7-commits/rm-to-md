/* Fast cache hits. The Python driver owns parsing, locking, compilation and
   publication on a miss. Hash inputs follow driver.py's cache_key exactly. */
#define _GNU_SOURCE
#include <ctype.h>
#include <glob.h>
#include <inttypes.h>
#include <limits.h>
#include <openssl/evp.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static bool hash_file(EVP_MD_CTX *key, const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) return false;
    EVP_MD_CTX *file = EVP_MD_CTX_new();
    unsigned char buf[32768], digest[EVP_MAX_MD_SIZE];
    unsigned int size;
    bool ok = file && EVP_DigestInit_ex(file, EVP_sha256(), NULL);
    size_t n;
    while (ok && (n = fread(buf, 1, sizeof(buf), f)) > 0)
        ok = EVP_DigestUpdate(file, buf, n);
    ok = ok && !ferror(f) && EVP_DigestFinal_ex(file, digest, &size) && EVP_DigestUpdate(key, digest, size);
    EVP_MD_CTX_free(file);
    fclose(f);
    return ok;
}

static bool hash_sources(EVP_MD_CTX *key, const char *driver) {
    if (!hash_file(key, driver)) return false;
    char dir[PATH_MAX], pattern[PATH_MAX];
    if (!realpath(driver, dir)) return false;
    *strrchr(dir, '/') = '\0';
    const char *parts[] = {"translator/*.py", "runtime/*.[ch]"};
    for (size_t i = 0; i < 2; i++) {
        if (snprintf(pattern, sizeof(pattern), "%s/%s", dir, parts[i]) >= (int)sizeof(pattern)) return false;
        glob_t paths = {0};
        bool ok = glob(pattern, 0, NULL, &paths) == 0;
        for (size_t j = 0; ok && j < paths.gl_pathc; j++)
            ok = hash_file(key, paths.gl_pathv[j]);
        globfree(&paths);
        if (!ok) return false;
    }
    return true;
}

static bool hash_cpu(EVP_MD_CTX *key) {
    FILE *f = fopen("/proc/cpuinfo", "r");
    if (!f) return false;
    char *line = NULL;
    size_t size = 0;
    bool ok = true;
    while (ok && getline(&line, &size, f) > 1) {
        const char *sep = strchr(line, ':');
        if (!sep) continue;
        size_t len = sep - line;
        while (len && isspace((unsigned char)line[len-1])) len--;
        const char *names[] = {"vendor_id", "cpu family", "model", "stepping", "flags"};
        for (size_t i = 0; i < sizeof(names)/sizeof(*names); i++) {
            if (strlen(names[i]) == len && memcmp(names[i], line, len) == 0) {
                ok = EVP_DigestUpdate(key, line, strcspn(line, "\n"));
                break;
            }
        }
    }
    ok = ok && !ferror(f);
    free(line);
    fclose(f);
    return ok;
}

static bool find_executable(const char *cc, char *real) {
    if (!*cc) return false;
    if (strchr(cc, '/')) return access(cc, X_OK) == 0 && realpath(cc, real);
    const char *path = getenv("PATH");
    char *dirs = strdup(path ? path : "/bin:/usr/bin");
    if (!dirs) return false;
    bool found = false;
    char *cursor = dirs, *dir;
    while (!found && (dir = strsep(&cursor, ":")) != NULL) {
        char file[PATH_MAX];
        int n = snprintf(file, sizeof(file), "%s/%s", *dir ? dir : ".", cc);
        if (n > 0 && n < (int)sizeof(file) && access(file, X_OK) == 0)
            found = realpath(file, real) != NULL;
    }
    free(dirs);
    return found;
}

static bool find_cc(char *real) {
    const char *override = getenv("CC");
    if (override) return find_executable(override, real);
    const char *names[] = {"clang", "clang-19", "cc"};
    for (size_t i = 0; i < sizeof(names)/sizeof(*names); i++)
        if (find_executable(names[i], real)) return true;
    return false;
}

static bool build_key(char hex[65], const char *driver, const char *guest, const char *mode, const char *cpu) {
    char cc[PATH_MAX];
    struct stat st;
    /* The driver must be the only reader of a pipe-backed ELF on a miss. */
    if (stat(guest, &st) || !S_ISREG(st.st_mode)) return false;
    if (!find_cc(cc) || stat(cc, &st) || !S_ISREG(st.st_mode)) return false;
    int64_t ns = (int64_t)st.st_mtim.tv_sec * 1000000000 + st.st_mtim.tv_nsec;
    char stamp[PATH_MAX + 100];
    int n = snprintf(stamp, sizeof(stamp), "%s/%s/%" PRId64 "/%" PRIdMAX, mode, cc, ns, (intmax_t)st.st_size);
    EVP_MD_CTX *key = EVP_MD_CTX_new();
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int len;
    bool ok = key && EVP_DigestInit_ex(key, EVP_sha256(), NULL) && hash_file(key, guest) &&
              EVP_DigestUpdate(key, cpu, strlen(cpu)) && (strcmp(cpu, "native") || hash_cpu(key)) &&
              EVP_DigestUpdate(key, stamp, (size_t)n) && hash_sources(key, driver) &&
              EVP_DigestFinal_ex(key, digest, &len) && len == 32;
    EVP_MD_CTX_free(key);
    if (!ok) return false;
    for (size_t i = 0; i < 32; i++) sprintf(hex + 2*i, "%02x", digest[i]);
    return true;
}

static void try_cached(const char *driver, char **args) {
    const char *mode = "region", *cpu = "native";
    while (*args && **args == '-') {
        if (!strcmp(*args, "--")) { args++; break; }
        if (!args[1]) return;
        if (!strcmp(*args, "--mode")) mode = args[1];
        else if (!strcmp(*args, "--cpu")) cpu = args[1];
        else return; /* argparse handles other spellings and diagnostics. */
        args += 2;
    }
    if (!*args || (strcmp(mode, "region") && strcmp(mode, "block")) ||
        (strcmp(cpu, "native") && strcmp(cpu, "x86-64"))) return;
    char hex[65], target[PATH_MAX];
    if (!build_key(hex, driver, *args, mode, cpu)) return;
    const char *dir = getenv("RTM_CACHE_DIR"), *xdg = getenv("XDG_CACHE_HOME");
    int n;
    if (dir && *dir) n = snprintf(target, sizeof(target), "%s/%s", dir, hex);
    else if (xdg && *xdg) n = snprintf(target, sizeof(target), "%s/rtm/%s", xdg, hex);
    else {
        const char *base = getenv("HOME");
        if (!base || !*base) return;
        n = snprintf(target, sizeof(target), "%s/.cache/rtm/%s", base, hex);
    }
    if (n > 0 && n < (int)sizeof(target)) execv(target, args);
}

int main(int argc, char **argv) {
    if (argc < 4) return 1;
    try_cached(argv[1], argv + 3);
    argv[0] = "python3";
    execvp(argv[0], argv);
    perror("rtm: loading the compiler driver");
    return 1;
}
