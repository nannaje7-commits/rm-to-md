# RTM 0.3.2 的性能实验

0.3.2 在 `rtm compile` 中增加了 Clang 的执行反馈优化（PGO）。训练程序统计实际经过的分支并记录执行次数，Clang 在第二次编译时用这些信息安排基本块和内联决策。RTM 在最后一个客户线程退出或客户调用 `exit_group` 时写出计数。训练使用原子计数，可合并多个进程的运行记录。[Clang 的 PGO 文档](https://clang.llvm.org/docs/UsersManual.html#profile-guided-optimization) · [公开命令行回归测试](../tests/profile.py)

## 训练与测量

测试机是 Xeon Gold 6248 的 8 vCPU Linux 虚拟机。比较三份程序，分别为常规翻译、带执行反馈的翻译和同源码 GCC 14.2 构建的 AMD64 原生程序。两份翻译使用同一份上游 LZ4 1.10.0 的 AArch64 静态 ELF 和 Clang 19.1.7。训练输入为单独生成的 16 MiB 日志与随机字节混合流，在 1 和 4 个线程下各运行快速和高压缩两种模式。每次训练的压缩输出均与原生程序逐字节一致。

验证时重新使用上一轮报告的输入，包括 32 MiB 混合流、128 MiB 另一种日志混合流、32 MiB 随机字节和 32 MiB 重复字节。每项固定 CPU 亲和性，预热后轮换引擎执行九轮。每次计时都核对完整压缩流的 SHA-256。表列出墙钟时间中位数，节省时间的百分比按相同负载的常规翻译计算。[逐轮计时与输入摘要](profile-0.3.2-xeon6248.json)

| LZ4 工作负载 | 线程 | 常规 RTM（ms） | PGO（ms） | 原生 AMD64（ms） | PGO 耗时变化 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 高压缩，混合输入 | 1 | 1014.67 | 937.64 | 472.20 | -7.6% |
| 高压缩，混合输入 | 8 | 214.56 | 184.30 | 112.51 | -14.1% |
| 快速压缩，混合输入 | 1 | 169.41 | 169.18 | 130.09 | -0.1% |
| 快速压缩，混合输入 | 8 | 113.86 | 113.16 | 99.38 | -0.6% |
| 高压缩，随机输入 | 8 | 412.47 | 465.90 | 184.95 | +13.0% |
| 高压缩，重复输入 | 8 | 41.37 | 39.36 | 31.52 | -4.9% |

在混合输入的 8 线程高压缩对照中，PGO 在九轮中有七轮用时较短，中位数减少 14.1%。单线程高压缩的九轮均有改善。8 线程压随机数据的九轮都增加了耗时。

在 8 线程高压缩混合输入上，三轮独立硬件计数的中位数分别为常规 RTM 82.0 亿条、PGO 92.4 亿条、原生 36.0 亿条用户态指令。0.3.1 热点采样与本次反汇编都指向逐字匹配循环，两次 64 位读取各自检查客户地址，随后比较读取结果。去掉重复检查需要证明两路地址都有效，并保留提前失配时的读取和故障顺序。

常规 LZ4 产物为 14.01 MB，PGO 产物为 15.81 MB。表中耗时仅覆盖最终程序运行。训练、合并及两次静态编译的时间另计。

## 共享原子计数器

AArch64 原程序里，循环次数变量与共享计数器相距 8 字节，在同一条 64 字节缓存线上。AMD64 原生程序的两个变量相距 64 字节。反汇编显示，两种程序都在每次原子加之后重新读取循环次数。对照实验单独将 `bench/parallel.c` 的 `iterations` 声明为 64 字节对齐，分别重新编译两个架构，再用常规 RTM 翻译新的 ARM 程序。经符号表验证，调整后两个架构的间距都是 64 字节。[基准源码](../bench/parallel.c)

八线程更新同一个计数器 2,097,152 次，原布局 RTM 的九轮中位数为 100.3 ms，原生为 49.8 ms。统一对齐后，RTM 为 131.7 ms，原生为 52.8 ms。重新链接会同时影响其他数据与代码的位置，这项对照能说明单独对齐循环次数没有缩小实测差距。原子操作的总数和返回旧值的校验和在四份程序中都相同。

## 复现执行反馈优化

在 Debian 13 上，Clang 19 的插桩运行库和合并工具分别在 `libclang-rt-19-dev` 与 `llvm-19`。在项目根目录使用匹配的 Clang 和 llvm-profdata。以下命令生成本次实验的训练流、记录四次运行，并编译可直接执行的 AMD64 产物。

```sh
make lz4-mt
mkdir -p build/lz4-profile
PYTHONPATH=bench python3 - <<'PY'
from pathlib import Path
from measure import write_lz4_corpus
record = b'valid operation=read path=/opt/catalog user=training state=complete\n'
write_lz4_corpus(Path('build/lz4-profile/train.bin'), 16, 30121, record)
PY
CC=clang-19 ./rtm compile --profile-generate build/lz4-mt.a64 -o build/lz4-profile/train
for threads in 1 4; do
    for level in 1 9; do
        LLVM_PROFILE_FILE="build/lz4-profile/t${threads}-l${level}.profraw" \
            build/lz4-profile/train "-T${threads}" "-${level}zc" < build/lz4-profile/train.bin > /dev/null
    done
done
llvm-profdata-19 merge build/lz4-profile/t*-l*.profraw -o build/lz4-profile/lz4.profdata
CC=clang-19 ./rtm compile --profile-use build/lz4-profile/lz4.profdata \
    build/lz4-mt.a64 -o build/lz4-mt-profiled.rtm
```

训练和最终翻译使用同一份 ELF、同一个 RTM 与 Clang 版本，以及相同的 `--mode` 和 `--cpu`。并发运行训练程序时，可以令 `LLVM_PROFILE_FILE` 包含 `%p`，让每个进程写入单独文件。对自己的负载，可用实际输入分布训练，另留一组数据测量运行时间。
