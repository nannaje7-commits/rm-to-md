PREFIX ?= /usr/local
AARCH64_CC ?= aarch64-linux-gnu-gcc
MUSL_CC ?= aarch64-linux-musl-gcc
QEMU ?= qemu-aarch64
export QEMU AARCH64_CC
GUESTFLAGS = -O2 -static -ffreestanding -fno-stack-protector -nostdlib -Wl,--build-id=none
ENGINE = rtm driver.py $(wildcard translator/*.py runtime/*.[ch])

.PHONY: all launcher install dist examples test test-musl test-glibc lz4 bench bench-lz4 zlib bench-full clean
all: launcher examples
launcher: build/rtm-run

build/rtm-run: launcher/cache_exec.c | build
	$(CC) -O2 -Wall -Wextra $< -lcrypto -o $@
examples: build/hello.rtm build/sha256.rtm

install: launcher
	install -d "$(DESTDIR)$(PREFIX)/bin" "$(DESTDIR)$(PREFIX)/libexec/rtm/translator" "$(DESTDIR)$(PREFIX)/libexec/rtm/runtime"
	install -m 755 rtm build/rtm-run "$(DESTDIR)$(PREFIX)/libexec/rtm"
	install -m 644 driver.py "$(DESTDIR)$(PREFIX)/libexec/rtm"
	install -m 644 translator/*.py "$(DESTDIR)$(PREFIX)/libexec/rtm/translator"
	install -m 644 runtime/*.[ch] "$(DESTDIR)$(PREFIX)/libexec/rtm/runtime"
	ln -snf ../libexec/rtm/rtm "$(DESTDIR)$(PREFIX)/bin/rtm"

dist: | build
	tar --exclude=__pycache__ --transform='s,^,rtm-0.3.2/,' -czf build/rtm-0.3.2.tar.gz README.md LICENSE Makefile .gitignore rtm driver.py launcher translator runtime examples tests bench docs

build:
	mkdir -p $@

build/hello.a64: examples/hello.S | build
	$(AARCH64_CC) $(GUESTFLAGS) $< -o $@

build/sha256.a64: examples/sha256.c examples/start.S examples/io.h | build
	$(AARCH64_CC) $(GUESTFLAGS) examples/start.S $< -o $@

build/kernels.a64: bench/kernels.c examples/start.S examples/io.h | build
	$(AARCH64_CC) $(GUESTFLAGS) examples/start.S $< -o $@

build/sha256.native: examples/sha256.c examples/start.S examples/io.h | build
	$(CC) $(GUESTFLAGS) -march=native examples/start.S $< -o $@

build/kernels.native: bench/kernels.c examples/start.S examples/io.h | build
	$(CC) $(GUESTFLAGS) -march=native examples/start.S $< -o $@

build/%.rtm: build/%.a64 $(ENGINE)
	./rtm compile $< -o $@

build/libc.a64: tests/guests/libc.c | build
	$(MUSL_CC) -static -O2 $< -o $@

build/glibc.a64: tests/guests/libc.c | build
	$(AARCH64_CC) -static -O2 $< -o $@

test-glibc: build/glibc.rtm
	python3 tests/libc_io.py glibc

lz4: | build
	python3 bench/build_lz4.py

zlib: | build
	python3 bench/build_zlib.py

test-musl: build/libc.rtm
	python3 tests/libc_io.py

test: launcher examples build/kernels.rtm build/kernels.native
	python3 tests/check.py

.PHONY: test-profile
test-profile: build/hello.a64 build/clone.a64
	python3 tests/profile.py

bench: launcher build/sha256.a64 build/kernels.a64 build/sha256.native build/kernels.native build/hello.a64
	python3 bench/measure.py

bench-lz4: launcher lz4 build/sha256.a64 build/kernels.a64 build/sha256.native build/kernels.native build/hello.a64
	python3 bench/measure.py --ablate --lz4

bench-full: launcher lz4 zlib build/sha256.a64 build/kernels.a64 build/sha256.native build/kernels.native build/hello.a64
	python3 bench/measure.py --ablate --lz4 --zlib

clean:
	$(RM) -r build

.PHONY: lz4-mt test-threads test-threads-musl bench-threads bench-threads-lz4
lz4-mt: build/lz4-mt.a64 build/lz4-mt.native

build/lz4-mt.a64 build/lz4-mt.native &: bench/build_lz4.py | build
	python3 bench/build_lz4.py --threads

build/parallel.a64: bench/parallel.c | build
	$(AARCH64_CC) -static -O2 -pthread $< -o $@

build/parallel.native: bench/parallel.c | build
	$(CC) -static -O2 -march=native -pthread $< -o $@

build/threads.a64: tests/guests/threads.c | build
	$(AARCH64_CC) -static -O2 -pthread $< -o $@

build/threads-musl.a64: tests/guests/threads.c | build
	$(MUSL_CC) -static -O2 -pthread $< -o $@

test-threads: build/threads.rtm build/threads.native build/clone.rtm build/atomic-threads.rtm
	python3 tests/threads.py build/threads
	timeout 30 build/clone.rtm
	timeout 30 build/clone.rtm clone3
	timeout 30 build/atomic-threads.rtm

test-threads-musl: build/threads-musl.rtm build/threads.native
	python3 tests/threads.py build/threads-musl

bench-threads: build/parallel.rtm build/parallel.native
	python3 bench/threads.py

bench-threads-lz4: build/parallel.rtm build/parallel.native build/lz4-mt.rtm build/lz4-mt.native
	python3 bench/threads.py --lz4

build/threads.native: tests/guests/threads.c | build
	$(CC) -static -O2 -pthread $< -o $@

build/clone.a64: tests/guests/clone.S | build
	$(AARCH64_CC) $(GUESTFLAGS) $< -o $@

build/atomic-threads.a64: tests/guests/atomic_threads.c tests/guests/atomics.S | build
	$(AARCH64_CC) -static -O2 -pthread $^ -o $@

build/openmp.a64: tests/guests/openmp.c | build
	$(AARCH64_CC) -static -O2 -fopenmp $< -o $@

.PHONY: test-openmp
test-openmp: build/openmp.rtm
	timeout 60 build/openmp.rtm 8
