#include <omp.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    int workers = argc > 1 ? atoi(argv[1]) : 4;
    if (workers < 1 || workers > 64) return 2;
    omp_set_dynamic(0);
    unsigned long long sum = 0;
    int actual = 0;
    #pragma omp parallel num_threads(workers) reduction(+:sum)
    {
        #pragma omp single
        actual = omp_get_num_threads();
        #pragma omp for schedule(dynamic,17)
        for (int i = 0; i < 100001; i++) sum += i;
    }
    printf("%d %llu\n", actual, sum);
    return actual != workers || sum != 5000050000ULL;
}
