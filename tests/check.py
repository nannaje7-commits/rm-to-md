"""End-to-end checks through the CLI and exported host executable."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import random
import resource
import struct
import subprocess
import tempfile

from differential import program
from optimizations import cases as optimization_cases

QEMU = os.environ.get("QEMU", "qemu-aarch64")
CC = os.environ.get("AARCH64_CC", "aarch64-linux-gnu-gcc")
GUEST = ["-static", "-nostdlib", "-ffreestanding", "-O2", "-Wl,--build-id=none"]
ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def run(cmd, *, rc=0, data=b"", env=None):
    p = subprocess.run(cmd, input=data, capture_output=True, env=env, timeout=120)
    if p.returncode != rc:
        raise AssertionError(f"{cmd}: expected exit {rc}, got {p.returncode}\n{p.stderr.decode(errors='replace')}")
    return p.stdout


def compare(guest, native, *, argv=(), rc=0, data=b"", env=None):
    ref = run([QEMU, guest, *argv], rc=rc, data=data, env=env)
    actual = run([native, *argv], rc=rc, data=data, env=env)
    if ref != actual:
        at = next((i for i,(a,b) in enumerate(zip(ref, actual)) if a != b), min(len(ref),len(actual)))
        raise AssertionError(f"{guest}: output differs at byte {at}, snapshot {at//200}, "
                             f"offset {at%200}, expected {ref[at:at+8].hex()}, got {actual[at:at+8].hex()}")
    return actual


def suite(tmp):
    guest, native = tmp / "guest", tmp / "host"
    def assemble(*files):
        run([CC, *GUEST, *files, "-o", guest])
    def translate(*options):
        run(["./rtm", "compile", *options, guest, "-o", native])

    for name, rc in [("indirect",17), ("memory",0), ("abi",0)]:
        source = Path("tests/guests") / name
        files = ["examples/start.S", source.with_suffix(".c")] if name == "abi" else [source.with_suffix(".S")]
        assemble(*files)
        for mode in ("region", "block"):
            translate("--mode", mode)
            compare(guest, native, argv=["keep"], rc=rc, env=dict(os.environ, RTM_MARK="ok"))
    print("PASS indirect entries, BLR, addressing, exclusives, ELF stack and Linux ABI in both modes", flush=True)

    assembly, count = program()
    path = tmp / "matrix.S"
    path.write_text(assembly)
    assemble(path)
    translate()
    assert len(compare(guest,native)) == count*200
    print(f"PASS {count} A64 instruction snapshots against QEMU ({count*200} bytes)", flush=True)

    assembly, count = optimization_cases()
    path.write_text(assembly)
    assemble(path)
    for mode in ("region", "block"):
        translate("--mode", mode)
        assert len(compare(guest, native)) == count*80
    # The host checks also prove that the intended fast paths were reached.
    import sys
    sys.path.insert(0, str(ROOT))
    from translator.codegen import partition
    from translator.elf import Elf
    from translator.linear import JumpTables, linear_loops
    from translator.predicate import predicated_paths
    regions = partition(Elf(guest.read_bytes()), "region")
    tables = JumpTables()
    assert sum(len(linear_loops(r, tables)) for r in regions) == 8
    assert sum(len(predicated_paths(r)[0]) for r in regions) == 8
    print(f"PASS {count} optimized CFG state snapshots in two modes, eight affine recurrences and eight predicated paths", flush=True)

    from translator.ranges import range_loops
    from translator.codegen import vector_loop
    assemble("tests/guests/range.S")
    ranges = [loop for r in partition(Elf(guest.read_bytes()), "region") if vector_loop(r)
              for loop in range_loops(r).values()]
    assert len(ranges) == 1
    translate()
    for arg in ("normal", "short", "partial"):
        assert len(compare(guest, native, argv=[arg])) == 48
    compare(guest, native, argv=["high"], rc=-11)
    assemble("tests/guests/wrap.S")
    translate()
    for arg in ("w", "x"):
        # Even 2^32 / 2^64 XOR toggles cancel. Final SUBS is 1-1.
        assert run([native, arg]) == struct.pack("<3Q", 37, 0, 0x60000000)
    print("PASS induction bounds, volatile faults, and full 32/64-bit counter wrap", flush=True)

    rng = random.Random(27)
    for n in [0,1,55,56,63,64,65,8191,8192,8193,65537]:
        data = rng.randbytes(n)
        digest = compare("build/sha256.a64", "build/sha256.rtm", data=data)
        assert digest == hashlib.sha256(data).hexdigest().encode() + b"\n"
    for op in "xghv":
        for n,seed in [(0,0),(1,42),(9999,2**64-1)]:
            args = [op,str(n),str(seed)]
            assert compare("build/kernels.a64","build/kernels.rtm",argv=args) == run(["build/kernels.native",*args])
    print("PASS SHA-256 padding and streaming, four compute kernels and native checksums", flush=True)

    # Remove all section metadata, retaining the file-backed executable segment.
    image = bytearray(Path("build/hello.a64").read_bytes())
    struct.pack_into("<Q", image, 40, 0)
    struct.pack_into("<HHH", image, 58, 0, 0, 0)
    guest.write_bytes(image)
    translate("--cpu","x86-64")
    expect = compare(guest,native)
    cache = tmp / "cache dir"
    env = dict(os.environ, RTM_CACHE_DIR=str(cache))
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(lambda _: run(["./rtm","run",guest],env=env),range(2))) == [expect,expect]
    executables = [p for p in cache.iterdir() if os.access(p, os.X_OK)]
    assert len(executables) == 1
    # A cache hit through the native launcher must work with Python absent.
    no_python = tmp / "path"
    no_python.mkdir()
    (no_python / "python3").write_text("#!/bin/sh\nexit 101\n")
    (no_python / "python3").chmod(0o755)
    warm_env = dict(env, PATH=str(no_python) + os.pathsep + os.environ["PATH"])
    assert run(["./rtm","run","--",guest],env=warm_env) == expect
    pipe_env = dict(env, RTM_CACHE_DIR=str(tmp / "pipe-cache"))
    assert run(["./rtm","run","/dev/stdin"],data=bytes(image),env=pipe_env) == expect
    run(["./rtm","run","--cpu","x86-64","--mode","block",guest],env=env)
    assert run(["./rtm","run","--cpu","x86-64","--mode","block",guest],env=warm_env) == expect
    image[image.index(b"Hello from")] = ord("Y")
    guest.write_bytes(image)
    assert run(["./rtm","run",guest],env=env) == b"Y" + expect[1:]
    print("PASS sectionless input, baseline AMD64, concurrent cache publication, native hits and content invalidation", flush=True)

    original = native.read_bytes()
    for bad in [image[:60], b"not an ELF", image[:16]+b"\x03\x00"+image[18:], image[:18]+b"\x3e\x00"+image[20:]]:
        guest.write_bytes(bad)
        run(["./rtm","compile",guest,"-o",native],rc=1)
        assert native.read_bytes() == original
    for body, rc in [(".inst 0",126), ("mov x0,#0\nldr xzr,[x0]",-11),
                     ("mov x0,#0x100000000\nldr wzr,[x0]",-11), ("adr x0,_start\nstr wzr,[x0]",-11)]:
        path.write_text(".text\n.global _start\n_start:\n" + body + "\n")
        assemble(path)
        translate()
        p = subprocess.run([native],capture_output=True,timeout=10)
        assert p.returncode == rc, (body, p.returncode)
        if rc == 126:
            assert b"unsupported A64 instruction 0x00000000 at guest PC" in p.stderr
    for target in ("mov x0,#0x8000", "adr x0,_start\nadd x0,x0,#1"):
        path.write_text(".text\n.global _start\n_start:\n" + target + "\nbr x0\n")
        assemble(path)
        translate()
        p = subprocess.run([native], capture_output=True, timeout=10)
        assert p.returncode == 126 and b"invalid instruction address" in p.stderr
    print("PASS malformed ELF, atomic output replacement, instruction traps and inaccessible addresses")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="build") as directory:
        suite(Path(directory))
