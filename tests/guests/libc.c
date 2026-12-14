#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    FILE *f = fopen(argv[1], "rb");
    if (!f) return 3;
    unsigned char *buf = malloc(65536);
    if (!buf) return 4;
    size_t n, total = 0;
    unsigned long long hash = 5381;
    while ((n = fread(buf, 1, 65536, f)) > 0) {
        total += n;
        for (size_t i = 0; i < n; i++) hash = (hash * 33) ^ buf[i];
    }
    free(buf);
    if (ferror(f) || fclose(f)) return 5;
    printf("%zu bytes %016llx\n", total, hash);
    return 0;
}
