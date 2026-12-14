# rm to md (RTM)

RTM 把 **Linux AArch64 静态 ELF** 提前翻译为 **Linux AMD64 可执行文件**。输入是已经链接好的 ARM 机器码，可以剥离符号和节表。翻译器按控制流组织代码，对整数寄存器、NZCV 和部分 NEON 操作做专门处理，再交给本机 Clang 或 GCC 优化。生成的程序直接执行 AMD64 机器码，运行时依赖宿主 libc。

**RTM 0.3.2** 支持用代表性输入训练程序，再根据实际执行频率生成 AMD64 代码。使用 `rtm compile --profile-generate` 生成训练程序，合并采样文件后用 `--profile-use` 编译可交付的程序。开启这个模式需要 Clang 和配套的 LLVM 性能分析工具。[使用方法与独立输入实测](docs/performance-0.3.2.md)

**RTM 0.3.1** 在 Xeon Gold 6248 的 8 个 vCPU 上，四项固定负载的吞吐几何平均为同机 AMD64 原生程序的 **73.0%**，同轮测试的 0.3.0 为 **62.3%**。单核整数计算从 736 ms 降到 572 ms，原生耗时 571 ms。8 核 LZ4 高压缩从 195 ms 降到 175 ms，原生为 121 ms。静态 glibc、musl 的 pthread 程序和 GCC OpenMP 都可运行，每个客户线程对应一个宿主线程。[0.3.1 实测与回退项](docs/performance-0.3.1.md) · [多线程设计](docs/threads.md) · [兼容范围](docs/compatibility.md) · [0.2 单线程历史基准](docs/performance.md)

## 运行

在 x86-64 Linux 上，翻译已有 ELF 需要 Python 3.10+、宿主 C 编译器和 libc 开发文件。构建本机缓存启动器还需要 OpenSSL 开发文件。构建示例需要 AArch64 交叉编译器，运行对照测试需要 QEMU。以下命令适用于 Debian 13。

```sh
apt-get install git make clang-19 gcc libc6-dev libssl-dev gcc-aarch64-linux-gnu libc6-dev-arm64-cross qemu-user
git clone https://github.com/nannaje7-commits/rm-to-md.git
cd rm-to-md
make
./build/hello.rtm
printf abc | ./build/sha256.rtm
```

最后一行输出 `ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad`。

已有 AArch64 程序时，只需 `make launcher` 就能构建本机缓存启动器。可用 `make install PREFIX="$HOME/.local"` 把 `rtm` 安装到用户目录。ELF 路径之后的参数全部传给客户程序，标准输入、输出和退出码均可用于管道。

```sh
./rtm run build/hello.a64
./rtm compile build/sha256.a64 -o build/sha256-amd64
printf abc | ./build/sha256-amd64
```

`compile` 会把客户镜像嵌入产物，可以单独复制产物到具有兼容 CPU 指令和 libc 的 AMD64 Linux 主机。默认 `--cpu native` 针对当前 CPU，`--cpu x86-64` 选择通用 AMD64 指令集。直接运行产物时，客户的 `argv[0]` 是该产物的调用名称。通过 `rtm run` 调用时则是传入的客户 ELF 路径。

`run` 首次运行时编译。本机启动器会校验缓存标识，命中后直接用 `exec` 进入生成的 AMD64 程序。缺少启动器时由 Python 驱动处理。缓存位于 `$XDG_CACHE_HOME/rtm` 或 `~/.cache/rtm`。可用 `RTM_CACHE_DIR` 指定目录。默认按 `clang`、`clang-19`、`cc` 的顺序选择宿主编译器，可用 `CC` 指定路径。缓存标识包含客户文件内容、翻译器与运行时源码、编译器路径和文件元数据、翻译模式及相应 CPU 信息。并发进程通过文件锁共享一次翻译，成功链接后原子发布产物。

需要使用多个核心时，用客户程序自己的线程参数。这个示例用 8 个线程分担共 2.56 亿次整数更新。把 `8` 改成 `1` 可以复核相同的结果。

```sh
make build/parallel.rtm
./build/parallel.rtm 8 1000000
```

## 验证和复现实验

```sh
make test
make test-glibc
make test-threads test-openmp
make bench
make bench-threads
```

`make test` 比较指令状态、控制流、地址访问、Linux ABI、异常路径、流式摘要和并发缓存。`make test-glibc` 验证静态 glibc 的文件、堆和标准 I/O。`make test-threads test-openmp` 验证线程同步、原子操作、系统调用恢复和 OpenMP。使用 AArch64 musl 工具链可执行 `make test-musl test-threads-musl MUSL_CC=/path/to/aarch64-linux-musl-gcc`。

`make bench` 只使用仓库自带负载，结果写入 `build/benchmark.json`。完整基准另需 `curl` 和 `tar`。`make bench-lz4` 取回固定摘要的 LZ4 1.10.0 源码，构建单线程 CLI，加入压缩、解压及基本块消融实验。`make bench-full` 额外构建上游 zlib 1.3.1，使用另一份 8 MiB 语料测量 minigzip 的压缩和解压。可通过 `QEMU_ALT=/path/to/another/qemu-aarch64` 额外测量另一版 TCG。已有源码归档时，先运行 `python3 bench/build_lz4.py --archive /path/to/lz4.tar.gz`，再运行完整计时命令。[基准方法和命令](docs/performance.md)

## 项目结构

| 路径 | 职责 |
| --- | --- |
| `rtm`、`driver.py`、`launcher/` | 命令行、本机缓存启动器、编译和链接 |
| `translator/elf.py` | ELF 校验和按程序头读取机器码 |
| `translator/{decode,ir,memory,neon}.py` | A64 指令解码及其整数、访存、条件码和向量语义 |
| `translator/codegen.py` | 控制流区域、活跃性分析、代码生成和间接入口 |
| `translator/{predicate,linear,ranges,inline}.py` | 条件分支合并、仿射跳步、访存范围分析和叶函数内联 |
| `runtime/` | 共享地址空间、入口栈、区域调度、Linux 系统调用、线程生命周期和跨线程原子访问 |
| `examples/`、`tests/`、`bench/` | 可运行示例、差分验证和性能实验 |

当前版本面向静态单进程、多线程用户态，覆盖整数和部分整数 NEON。动态链接、AArch32/Thumb、浮点算术、进程型 fork 及异步客户信号处理在当前范围之外。执行到缺失指令时会报告客户 PC 和指令字。[详细兼容范围](docs/compatibility.md)

## 许可证

RTM 使用 MIT 许可证。基准脚本下载的 LZ4 和 zlib 各自使用上游的许可证。[MIT 许可证全文](LICENSE)
