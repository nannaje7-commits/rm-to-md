# RTM 0.3 兼容范围

| 项目 | 当前实现 |
| --- | --- |
| 宿主 | 小端 Linux x86-64，4 KiB 页。Clang 19、GCC 14 和 glibc 2.41 已验证。导出文件保留宿主动态加载器和 libc 依赖 |
| 客户格式 | 小端 ELF64、AArch64、静态 ET_EXEC。按 PT_LOAD 装载数据并清零 BSS。可剥离符号和节表 |
| 地址空间 | 64 位客户寄存器、低 4 GiB 虚拟窗口。ELF 装载地址低于 3 GiB。8 MiB 初始栈，客户页权限，brk 和私有 mmap |
| 标量整数 | 加减与进位、移位与旋转、逻辑立即数、位域、提取、条件比较和选择、乘加、长乘和高半乘、整数除法、前导零计数、反转 |
| 控制流 | B、BL、BR、BLR、RET、条件分支、CBZ/CBNZ、TBZ/TBNZ、PC 相对地址、SVC 0。间接目标可以是文件支持的可执行段中任一对齐指令字 |
| 访存 | 字节至 128 位，带符号/无符号载入、字面量、寄存器偏移、前后索引和成对指令。跨线程的独占读写、成对独占读写、获取/释放、内存屏障、64 字节 DC ZVA |
| 原子指令 | 基础独占指令和 LSE 整数原子操作。覆盖 CAS/CASP、SWP、LDADD、LDCLR、LDEOR、LDSET、有符号和无符号最小/最大值，以及对应的获取/释放变体 |
| SIMD | 整数 NEON 的常用逻辑、比较、加减、乘与乘加、立即数移位、部分窄化/长乘、成对与水平运算、ZIP/UZP/TRN/EXT、元素复制和搬移、LD1/ST1 连续向量。支持若干 FMOV 位搬移 |
| 系统状态 | 每个线程独立的 NZCV 和 TPIDR_EL0，单调时钟计数器及频率、DCZID_EL0 和固定 MIDR 识别值。HWCAP 公布 ATOMICS 位，HWCAP2 为 0 |
| 进程环境 | 一个客户进程，多个客户线程。共享客户地址空间和文件描述符，每个客户线程对应一个宿主线程。客户系统调用带有当前进程的文件权限 |
| 已运行的应用 | 静态 glibc 和 musl 的 POSIX 线程、GCC libgomp 的 OpenMP 整数归约、LZ4 1.10.0 单线程和多线程 CLI、zlib 1.3.1 的 minigzip、freestanding SHA-256 |

## 系统调用接口

- 文件操作包括 `openat`、`close`、`lseek`、`read`、`write`、`readv`、`writev`、`readlinkat`、`fstat`、`newfstatat` 和 `ioctl(TIOCGWINSZ)`。
- 内存操作包括 `brk`、`mmap`、`munmap`、`mprotect` 和部分 `madvise`。支持私有匿名和私有文件映射。地址空间变更以进程为单位加锁。静态代码页受保护。
- `clone` 和 `clone3` 支持 glibc 和 musl 使用的共享地址空间、文件表、文件系统上下文和信号处理表的线程模式。覆盖设置客户栈、TLS、父子 TID 和退出清零。支持 `exit`、`exit_group`、`set_tid_address`、获取 PID/TID/PPID 和 UID/GID，以及读写线程的客户信号屏蔽字。
- `futex` 支持 WAIT、WAKE、WAIT_BITSET、WAKE_BITSET、REQUEUE、CMP_REQUEUE 和 WAKE_OP。支持设置和查询本线程的 robust list，以及线程退出时的普通 robust mutex 所有者死亡恢复。
- 还支持 `sched_getaffinity`、`sched_setaffinity`、`sched_yield`、`getcpu`、`nanosleep`、`clock_nanosleep`、`clock_gettime` 和 `getrandom`。一般未知系统调用返回客户 Linux 的 `-ENOSYS`，未知 ioctl 返回 `-ENOTTY`。
- 含缓冲区的系统调用在调用宿主前验证客户范围和权限。文件和 `/proc` 路径由宿主解析。读取 `/proc/self/exe` 反映运行中的 AMD64 产物。已实现的系统调用子集适合可信的单进程命令行程序。

## 当前限制与诊断

线程兼容范围以单个静态客户进程为限。进程型 `clone` / `fork`、客户异步信号进入处理器、依赖信号的线程取消、PI futex 和跨进程共享内存均在当前范围之外。实际并行度由程序的工作线程、可用 CPU、调度和同步开销决定。[线程实现与实测](threads.md)

静态 ET_EXEC 以外的动态加载器、共享库、PIE、重叠装载页、可写可执行段以及 JIT/自修改代码在当前范围之外。指令集覆盖整数和部分整数 NEON，尚缺 AArch32、Thumb、SVE、SME、浮点算术与 FPCR/FPSR 精确异常。全系统启动所需的内核、MMU 特权态及设备模型也在当前范围之外。

格式错误及不受支持的 ELF 布局在翻译阶段报告。执行到缺失实现的指令时，程序向 stderr 报告客户 PC 与指令字并以 126 退出。非法控制流目标也会得到地址诊断。越界和访问无权限页可能以宿主 SIGSEGV 结束。当前未模拟 Linux 的客户信号帧及所有架构异常细节。

翻译器扫描整个文件支持的可执行段。一次编译可能包含冷函数和位于段内的数据。编译成功表示生成了宿主程序，具体输入所覆盖的执行路径决定它能否完整运行。实际兼容性用例和原始测量保存在项目内。[验证脚本](../tests/check.py) · [性能报告](performance.md)
