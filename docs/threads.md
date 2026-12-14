# RTM 0.3.0 多核执行

本页保存 0.3.0 的初版多核测量。0.3.1 的报告将两版生成的程序放在同一轮中对照。[0.3.1 实测](performance-0.3.1.md)

RTM 把 AArch64 Linux 静态 ELF 预编译为 AMD64 Linux 程序。客户创建线程时，运行时为它创建一个宿主 pthread。Linux 可以让不同客户线程在不同 CPU 上同时执行同一份已翻译代码。单线程客户继续沿一条指令流运行。

## 固定工作量与测量口径

测试机是 KVM 中的 Intel Xeon Gold 6248，开放 8 个 vCPU，虚拟拓扑每核一个硬件线程，进程组没有 CPU 时间配额。RTM 与 QEMU 11.1.3 执行相同的静态 AArch64 ELF。原生对照从相同源码用 GCC 为 AMD64 编译，带 `-O2 -march=native`。以下时间包含进程启动、客户线程创建与回收以及文件 I/O。RTM 预先编译，QEMU 使用常规 Linux user-mode 启动。

每个并发度都绑定到相同的 N 个可用 CPU。整数程序新建 N−1 个 pthread，主线程也分担工作。它把固定的 256 个块分给所有线程，每块进行 100 万次有数据依赖的整数更新，最后合并校验和。共享计数器则让所有线程原子递增同一地址，共 2,097,152 次，同时校验最终计数和所有返回旧值之和。LZ4 运行未修改的上游 1.10.0 CLI，使用 `-T1/2/4/8` 设置工作线程，另外的读写线程也受同一 CPU 集合约束。快速压缩使用 128 MiB 混合文本与伪随机数据，高压缩使用独立生成的 32 MiB 输入。[LZ4 上游版本](https://github.com/lz4/lz4/releases/tag/v1.10.0) · [基准源码](../bench/threads.py)

每种组合预热一次，再轮换 CPU 数和执行器顺序，记录七次独立进程的中位耗时。每次都校验全部输出的 SHA-256，每种并发度的压缩参考文件都做解压回读。平均占用核数按子进程累计用户态加内核态 CPU 时间除以墙钟时间计算，表中取七轮中位数。逐轮时间、CPU 亲和性、输入输出与可执行文件摘要均保存在原始记录。[原始 JSON](threads-xeon6248.json)

## 各负载耗时与 CPU 使用量

单位为毫秒。最后一列是同一个执行器 1 vCPU 的耗时除以 8 vCPU 的耗时。

| 负载 | 执行器 | 1 vCPU | 2 vCPU | 4 vCPU | 8 vCPU | 8 核相对 1 核 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 独立整数计算 | RTM 0.3 | 737.98 | 370.64 | 193.17 | 100.53 | 7.34× |
| 独立整数计算 | QEMU 11.1.3 | 868.29 | 461.42 | 249.80 | 156.14 | 5.56× |
| 独立整数计算 | 原生 AMD64 | 573.07 | 286.56 | 145.53 | 78.90 | 7.26× |
| 共享原子计数器 | RTM 0.3 | 40.83 | 121.77 | 126.37 | 131.34 | 0.31× |
| 共享原子计数器 | QEMU 11.1.3 | 66.37 | 171.06 | 181.26 | 182.48 | 0.36× |
| 共享原子计数器 | 原生 AMD64 | 17.31 | 32.97 | 42.94 | 53.78 | 0.32× |
| LZ4 快速压缩 | RTM 0.3 | 227.39 | 144.29 | 112.81 | 118.27 | 1.92× |
| LZ4 快速压缩 | QEMU 11.1.3 | 824.85 | 459.06 | 288.51 | 280.79 | 2.94× |
| LZ4 快速压缩 | 原生 AMD64 | 151.25 | 95.98 | 88.35 | 102.21 | 1.48× |
| LZ4 高压缩 | RTM 0.3 | 1142.85 | 638.19 | 324.43 | 213.96 | 5.34× |
| LZ4 高压缩 | QEMU 11.1.3 | 10316.02 | 5207.86 | 2661.68 | 1448.19 | 7.12× |
| LZ4 高压缩 | 原生 AMD64 | 487.12 | 263.97 | 143.34 | 103.56 | 4.70× |

下表给出 RTM 实际占用的平均核数。最后一列比较两种翻译器在相同 8 vCPU 配额下的运行时间。

| 负载 | 1 vCPU | 2 vCPU | 4 vCPU | 8 vCPU | 8 vCPU 上 QEMU 用时 / RTM 用时 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 独立整数计算 | 1.00 | 1.99 | 3.89 | 7.41 | 1.55× |
| 共享原子计数器 | 0.99 | 1.96 | 3.83 | 7.49 | 1.39× |
| LZ4 快速压缩 | 1.00 | 1.71 | 2.36 | 2.36 | 2.37× |
| LZ4 高压缩 | 1.00 | 1.80 | 3.69 | 5.82 | 6.77× |

独立整数计算在 8 vCPU 上实际平均占用 7.41 个核。共享计数器也占用了 7.49 个核，但所有写入都要在同一缓存行上取得所有权，墙钟时间增至单核的 3.22 倍。快速压缩从 4 到 8 vCPU 的中位耗时由 112.81 ms 增至 118.27 ms，原生对照也出现相同趋势。高压缩的 32 MiB 输入可分成 8 个 4 MiB 作业，8 vCPU 时平均占用 5.82 个核。[上游 LZ4 读写与作业划分](https://github.com/lz4/lz4/blob/v1.10.0/programs/lz4io.c)

## 验证范围

静态 glibc 和 musl 都通过线程本地变量、独立 TID、互斥锁、条件变量、屏障、join、detach 和 robust mutex 所有者死亡测试。原始 clone 与 clone3 测试另外核对客户栈、TLS、通用寄存器、SIMD 和 NZCV。原子测试让 LL/SC 和 LSE 线程更新同一地址，8 字节标量和 16 字节 CASP 的最终值都逐项校验。对跨缓存行的重叠普通写，还检查了 ABA 后独占写返回失败。[线程测试](../tests/guests/threads.c) · [跨线程原子测试](../tests/guests/atomic_threads.c)

GCC OpenMP 的动态调度归约在 8 个工作线程下得到 5,000,050,000。限制为两个 vCPU 时，32 个 pthread 和 32 个 OpenMP 线程也完成了各自的正确性测试。基础回归包含 951 份 A64 指令状态快照和 90 份优化控制流状态快照。实际扩展性能测到 8 vCPU。[OpenMP 测试](../tests/guests/openmp.c) · [基础回归](../tests/check.py)

## 线程和共享内存

- 执行到 `SVC` 时，翻译器先把寄存器和标志写回。父、子线程都从下一条客户指令继续。子线程获得指定的客户栈、TLS 和返回值 0。父线程获得实际宿主线程 ID。每个线程独立保存整数、SIMD、NZCV 和独占访问状态。[Linux clone ABI](https://man7.org/linux/man-pages/man2/clone.2.html)
- 共享地址空间中的 futex 等待和唤醒交给宿主内核。线程退出时清理普通 robust futex 的所有者，并按客户 ABI 清零 TID、唤醒等待者。glibc 和 musl 自己实现的互斥锁、条件变量、屏障和 join 可以通过这条路径协作。[futex](https://man7.org/linux/man-pages/man2/futex.2.html) · [清零 TID](https://man7.org/linux/man-pages/man2/set_tid_address.2.html) · [robust futex ABI](https://docs.kernel.org/locking/robust-futex-ABI.html)
- 首个客户线程创建前，普通存储直接访问宿主内存。进入并行模式后，某页第一次执行独占加载时，运行时通过 Linux membarrier 同步已有写入。此后用 64 字节为粒度记录写入代数。即使另一线程把值改回原样，旧的独占存储也会失败。普通数据页可继续走快速存储，缺少 expedited membarrier 的内核从启动并行模式起监视全部页。[membarrier](https://man7.org/linux/man-pages/man2/membarrier.2.html)
- LSE 的 LDADD 和 SWP 分别映射为宿主 XADD 和 XCHG，竞争同一地址时一次宿主读改写就能返回旧值。CAS 使用宿主比较交换，16 字节 CASP 会检查宿主 CMPXCHG16B 能力。它和同地址的独占指令、普通写入协作。客户辅助向量公布 `HWCAP_ATOMICS`，允许 libc 选用 LSE 实现。[AArch64 ELF HWCAP](https://www.kernel.org/doc/html/latest/arch/arm64/elf_hwcaps.html)

## 高压缩循环的优化

对 16 MiB 输入运行 LZ4 HC 的探索性采样中，约 85% 的用户态周期样本落在同一客户函数的两个翻译区域，另有约 10% 落在区域查找和分派。旧版切分策略在这段函数的第一个候选窗口内，最好的切点仍跨越 48 条直接控制流边。每次跨区域需要把寄存器状态写回内存并重新分派。

0.3 保留默认的 384 至 768 条指令候选窗口。如果最优切点仍跨越超过 8 条本地直接边，会在最多 3072 条指令内重新寻找切点。该规则把这里的 2797 条客户指令保留在同一区域。一次独立的前后对照中，相同的 16 MiB、4 vCPU 和 `-T4 -9` 从 1796 ms 降到 200 ms，各执行器生成了相同的压缩文件。这组诊断数据与上方的 32 MiB 七轮正式基准使用不同输入长度。[区域切分源码](../translator/codegen.py)

另一次逐项替换实验使用相同的客户 ELF，把 LSE 加法从宿主比较交换重试改为 XADD。8 线程的共享计数器从 232.53 ms 降到 132.98 ms，4 线程从 230.05 ms 降到 125.14 ms，均为七轮中位数。[诊断原始记录](threads-diagnostics-xeon6248.json)

## 首次翻译和单线程成本

本机从头翻译多线程 LZ4 静态 ELF 用时 74.65 秒。后续可直接运行生成的 AMD64 文件。为量出线程支持对既有程序的影响，还将 0.2 和 0.3 的产物绑定同一 vCPU，交错运行七轮。16 MiB SHA-256 从 90.36 ms 增至 96.59 ms，直方图从 131.45 ms 增至 137.19 ms，NEON 从 115.72 ms 到 116.04 ms，二进制 GCD 从 74.21 ms 降至 72.73 ms。[诊断原始记录](threads-diagnostics-xeon6248.json)

## 复现

```sh
make test-threads test-openmp
make test-threads-musl MUSL_CC=/path/to/aarch64-linux-musl-gcc
make build/parallel.rtm build/parallel.native
make lz4-mt
make build/lz4-mt.rtm
python3 bench/threads.py --lz4 --rounds 7 --qemu /path/to/qemu-aarch64 --output build/threads.json
```

`make bench-threads` 运行仓库自带的独立整数计算和共享原子计数器。`make bench-threads-lz4` 一次构建并运行四项负载，环境变量 `QEMU` 可指定对照引擎。离线构建 LZ4 可使用 `python3 bench/build_lz4.py --threads --archive /path/to/lz4.tar.gz`。有 8 个以上可用 CPU 的机器可用 `--threads 1,2,4,8,16` 指定测量点。

当前实现的主要边界是静态 ET_EXEC、一个客户进程和 4 GiB 客户地址窗口。线程栈和客户堆共用这个窗口。进程型 fork、跨进程共享映射、PI futex 和异步客户信号处理尚待实现。[完整兼容表](compatibility.md)
