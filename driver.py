#!/usr/bin/env python3
"""rm to md — static Linux AArch64 to AMD64 binary translation."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

from translator.elf import Elf

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / "runtime"
VERSION = "0.3.2"


def compiler():
    names = [os.environ["CC"]] if "CC" in os.environ else ["clang", "clang-19", "cc"]
    for name in names:
        path = shutil.which(name)
        if path:
            return Path(path).resolve()
    raise ValueError("AMD64 C compiler not found: " + ", ".join(names))


def cache_key(data, mode, cc, cpu):
    h = hashlib.sha256()
    h.update(hashlib.sha256(data).digest())
    h.update(cpu.encode())
    if cpu == "native":
        # Architecture options selected by the local compiler depend on CPUID.
        first_cpu = Path("/proc/cpuinfo").read_text().split("\n\n", 1)[0]
        for line in first_cpu.splitlines():
            if line.split(":", 1)[0].strip() in {"vendor_id", "cpu family", "model", "stepping", "flags"}:
                h.update(line.encode())
    h.update(f"{mode}/{cc}/{cc.stat().st_mtime_ns}/{cc.stat().st_size}".encode())
    for path in [Path(__file__).resolve(), *sorted((ROOT / "translator").glob("*.py")), *sorted(RUNTIME.glob("*.[ch]"))]:
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def translate(elf, mode, cc, cpu, dst, *, profile_generate=False, profile_use=None):
    from translator.codegen import generate

    c_profile = []
    link_profile = []
    if profile_generate or profile_use:
        if "clang" not in subprocess.check_output([cc, "--version"], text=True).splitlines()[0].lower():
            raise ValueError("profile-guided compilation requires Clang (set CC to its path)")
        if profile_generate:
            c_profile = ["-fprofile-generate", "-fprofile-update=atomic", "-DRTM_PROFILE_GENERATE"]
            link_profile = ["-fprofile-generate"]
        else:
            if not profile_use.is_file():
                raise ValueError(f"profile is not a regular file: {profile_use}")
            if dst.exists() and dst.samefile(profile_use):
                raise ValueError("output and input profile refer to the same file")
            c_profile = [f"-fprofile-use={profile_use.resolve()}", "-Werror=profile-instr-out-of-date"]
    with tempfile.TemporaryDirectory(prefix=".rtm-", dir=dst.parent) as temp:
        work = Path(temp)
        sources = generate(elf, work, mode)
        # LLVM includes the source path in the profile name of static functions.
        # Keep that path stable across checkouts and installed copies of RTM.
        if c_profile:
            (work / "runtime").symlink_to(RUNTIME, target_is_directory=True)
            sources.extend(str(Path("runtime") / f.name) for f in sorted(RUNTIME.glob("*.c")))
        else:
            sources.extend(sorted(str(f) for f in RUNTIME.glob("*.c")))
        flags = ["-std=gnu11", "-pthread", "-O3", f"-march={cpu}", "-fno-math-errno", "-I", str(RUNTIME)]
        def compile_unit(item):
            n, src = item
            obj = f"unit_{n}.o"
            extra = ["-fno-unroll-loops"] if src.startswith("compact_") else []
            if src.endswith(".c"):
                extra.extend(c_profile)
            subprocess.run([cc, *flags, *extra, "-c", src, "-o", obj], cwd=work, check=True)
            return obj
        jobs = min(4, len(os.sched_getaffinity(0)), len(sources))
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            objects = list(pool.map(compile_unit, enumerate(sources)))
        subprocess.run([cc, "-pthread", *objects, *link_profile, "-o", "program"], cwd=work, check=True)
        os.replace(work / "program", dst)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"rm to md (rtm) {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="translate once, cache and run with guest argv")
    build = sub.add_parser("compile", help="produce a standalone AMD64 executable")
    for p in (run, build):
        p.add_argument("--mode", choices=("region", "block"), default="region", help="translation unit (default: region)")
        p.add_argument("--cpu", choices=("native", "x86-64"), default="native",
                       help="AMD64 code generation target (default: this host)")
        p.add_argument("elf")
    run.add_argument("args", nargs=argparse.REMAINDER)
    build.add_argument("-o", required=True, type=Path, metavar="OUTPUT")
    profiles = build.add_mutually_exclusive_group()
    profiles.add_argument("--profile-generate", action="store_true",
                          help="emit a training executable (set LLVM_PROFILE_FILE when running it)")
    profiles.add_argument("--profile-use", type=Path, metavar="PROFDATA",
                          help="optimize with a merged Clang profile from this guest and mode")
    args = parser.parse_args()
    if sys.platform != "linux" or platform.machine() not in ("x86_64", "amd64"):
        raise ValueError("RTM requires a Linux AMD64 host")
    data = Path(args.elf).read_bytes()
    elf = Elf(data)
    cc = compiler()
    if args.command == "compile":
        if args.o.exists() and args.o.samefile(args.elf):
            raise ValueError("output and guest input refer to the same file")
        translate(elf, args.mode, cc, args.cpu, args.o.absolute(),
                  profile_generate=args.profile_generate, profile_use=args.profile_use)
        return
    root = os.environ.get("RTM_CACHE_DIR") or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "rtm"
    cache = Path(root)
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = cache / cache_key(data, args.mode, cc, args.cpu)
    if not target.is_file():
        with target.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not target.is_file():
                translate(elf, args.mode, cc, args.cpu, target)
    os.execv(target, [str(args.elf), *args.args])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"rtm: {exc}")
