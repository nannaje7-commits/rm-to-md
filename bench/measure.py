"""Fresh processes, identical guest ELF and input, verified output on every sample."""
import argparse
from contextlib import ExitStack
from dataclasses import dataclass
import datetime
import hashlib
import gzip
import json
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from driver import compiler, VERSION

BUILD = ROOT / "build"
QEMU = os.environ.get("QEMU", "qemu-aarch64")
SEED = "1234567891"


def write_lz4_corpus(path, mib, seed=12345, record=b"2026-12-07 worker=7 event=sync file=src/runtime.c result=ok elapsed=19ms\n"):
    rng = random.Random(seed)
    prefix = (record * 256)[:12288]
    assert len(prefix) == 12288
    with path.open("wb") as stream:
        for _ in range(mib * 64):
            stream.write(prefix)
            stream.write(rng.randbytes(4096))


def digest(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
        return h.hexdigest()


def timed(cmd, *, input_path=None, output_path=None, env=None):
    with ExitStack() as stack:
        stdin = stack.enter_context(open(input_path or os.devnull,"rb"))
        stdout = stack.enter_context(open(output_path or os.devnull,"wb"))
        start = time.perf_counter_ns()
        subprocess.run(cmd, check=True, stdin=stdin, stdout=stdout, env=env)
        return (time.perf_counter_ns()-start)/1e6


@dataclass
class Case:
    name: str
    image: str
    args: list
    stdin: Path | None = None
    expected: str | None = None


def workloads(stage, lz4, zlib=False):
    sha_input = stage / "sha-input"
    with sha_input.open("wb") as f:
        for _ in range(16):
            f.write(bytes(range(256)) * 4096)
    sha_expected = hashlib.sha256((digest(sha_input)+"\n").encode()).hexdigest()
    cases = [Case(name,"kernels",[op,str(count),SEED]) for name,op,count in
             [("Xorshift64","x",96000000),("Binary GCD","g",1200000),
              ("Histogram","h",64000000),("NEON 4x32","v",90000000)]]
    cases.append(Case("SHA-256","sha256",[],sha_input,sha_expected))
    if lz4:
        corpus = stage / "lz4-input"
        write_lz4_corpus(corpus, 64)
        compressed = stage / "reference.lz4"
        timed([BUILD/"lz4-cli.native","-1zc"],input_path=corpus,output_path=compressed)
        cases += [Case("LZ4 compress","lz4-cli",["-1zc"],corpus,digest(compressed)),
                  Case("LZ4 decompress","lz4-cli",["-dc"],compressed,digest(corpus))]
    if zlib:
        corpus = stage / "zlib-input"
        rng = random.Random(20019)
        # Variable-length repeated records and fresh binary payloads, independent
        # of the LZ4 corpus and seed. The standard Python reader verifies gzip.
        dictionary = [rng.randbytes(rng.randrange(24, 224)) for _ in range(256)]
        with corpus.open("wb") as f:
            while f.tell() < 8 << 20:
                f.write(dictionary[rng.randrange(256)] * rng.randrange(1, 12))
                f.write(rng.randbytes(rng.randrange(32, 256)))
            f.truncate(8 << 20)
        zipped = stage / "reference.gz"
        timed([BUILD/"minigzip.native", "-6"], input_path=corpus, output_path=zipped)
        with gzip.open(zipped, "rb") as stream:
            if hashlib.sha256(stream.read()).hexdigest() != digest(corpus):
                raise RuntimeError("reference gzip did not round-trip")
        cases += [Case("zlib deflate", "minigzip", ["-6"], corpus, digest(zipped)),
                  Case("zlib inflate", "minigzip", ["-d"], zipped, digest(corpus))]
    return cases


def version(command):
    return subprocess.check_output([command,"--version"], text=True).splitlines()[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rounds",type=int,default=7)
    ap.add_argument("--cpu",type=int,help="logical CPU, default: first allowed")
    ap.add_argument("--output",type=Path,default=BUILD/"benchmark.json")
    ap.add_argument("--lz4",action="store_true",help="include the upstream CLI built by make lz4")
    ap.add_argument("--zlib", action="store_true", help="include the pinned upstream zlib minigzip CLI")
    ap.add_argument("--previous-dir", type=Path, help="directory of previous RTM image.rtm executables")
    ap.add_argument("--qemu-alt",default=os.environ.get("QEMU_ALT"),help="also time another qemu-aarch64 executable")
    ap.add_argument("--ablate",action="store_true",help="also time RTM with basic-block regions")
    args = ap.parse_args()
    if args.rounds < 1:
        ap.error("--rounds must be positive")
    available = os.sched_getaffinity(0)
    cpu = min(available) if args.cpu is None else args.cpu
    if cpu not in available:
        ap.error("requested CPU is outside the current affinity mask")
    if args.previous_dir:
        args.previous_dir = args.previous_dir.resolve()
    os.chdir(ROOT)
    info = Path("/proc/cpuinfo").read_text().split("\n\n",1)[0].splitlines()
    model = next(line.split(":",1)[1].strip() for line in info if line.startswith("model name"))
    result = {
        "utc": datetime.datetime.now(datetime.timezone.utc).isoformat(), "kernel":platform.release(),
        "rtm_release":VERSION, "rtm_cc":version(compiler()), "processor":model, "logical_cpu":cpu, "compile_affinity":sorted(available), "rounds":args.rounds, "qemu":version(QEMU),
        "host_cc":version(os.environ.get("CC","cc")), "guest_cc":version(os.environ.get("AARCH64_CC","aarch64-linux-gnu-gcc")),
        "options":{"guest":"-O2 (AArch64 baseline)","rtm":"-O3 -march=native, -fno-unroll-loops on code units containing large vector loops","native":"-O2 -march=native"},
        "builds":{}, "cases":{}
    }
    if args.qemu_alt:
        result["qemu_alt"] = version(args.qemu_alt)
    translator_hash = hashlib.sha256()
    for path in [ROOT/"rtm", ROOT/"driver.py", ROOT/"launcher"/"cache_exec.c", *sorted((ROOT/"translator").glob("*.py")), *sorted((ROOT/"runtime").glob("*.[ch]"))]:
        translator_hash.update(path.read_bytes())
    result["translator_sha256"] = translator_hash.hexdigest()
    with tempfile.TemporaryDirectory(dir=BUILD) as temp:
        stage = Path(temp)
        cache_env = dict(os.environ,RTM_CACHE_DIR=str(stage/"cache"))
        out = stage / "stdout"
        cases = workloads(stage,args.lz4,args.zlib)
        for image in sorted({c.image for c in cases} | {"hello"}):
            guest = BUILD / f"{image}.a64"
            artifact = stage / f"{image}.rtm"
            elapsed = timed(["./rtm","compile",guest,"-o",artifact])
            result["builds"][image] = {"sha256":digest(guest),"guest_bytes":guest.stat().st_size,
                                       "output_bytes":artifact.stat().st_size,"compile_ms":elapsed}
            if args.previous_dir:
                previous = args.previous_dir / f"{image}.rtm"
                result["builds"][image]["previous_artifact_sha256"] = digest(previous)
            if args.ablate and image in ("kernels","sha256"):
                timed(["./rtm","compile","--mode","block",guest,"-o",stage/f"{image}.block"])
        # Every cached CLI timing below is a hit. Also measure a first run in
        # an empty cache, including Python, compilation, linking and execution.
        for image in sorted({c.image for c in cases} | {"hello"}):
            first = next((c for c in cases if c.image == image),Case("hello","hello",[]))
            cmd = ["./rtm","run",BUILD/f"{image}.a64",*first.args]
            elapsed = timed(cmd,input_path=first.stdin,output_path=out,env=cache_env)
            result["builds"][image]["first_run_ms"] = elapsed
            result["builds"][image]["first_run_case"] = first.name
        os.sched_setaffinity(0,{cpu})
        for case in [*cases,Case("Hello startup","hello",[])]:
            guest = BUILD/f"{case.image}.a64"
            cmds = {"qemu":[QEMU,guest], "rtm":[stage/f"{case.image}.rtm"], "cached_cli":["./rtm","run",guest]}
            if args.previous_dir:
                cmds["previous"] = [args.previous_dir / f"{case.image}.rtm"]
            if args.qemu_alt:
                cmds["qemu_alt"] = [args.qemu_alt, guest]
            if case.image != "hello":
                cmds["native"] = [BUILD/f"{case.image}.native"]
            if args.ablate and case.image in ("kernels","sha256"):
                cmds["block"] = [stage/f"{case.image}.block"]
            order = list(cmds)
            ref = case.expected
            samples = {engine:[] for engine in order}
            for r in range(args.rounds+1):
                # Rotate first position to distribute scheduling and thermal drift.
                for engine in order[r%len(order):]+order[:r%len(order)]:
                    elapsed = timed([*cmds[engine],*case.args],input_path=case.stdin,output_path=out,env=cache_env)
                    check = digest(out)
                    if ref is None:
                        ref = check
                    if check != ref:
                        raise RuntimeError(f"{case.name}: {engine} returned different output ({check} vs {ref})")
                    if r:
                        samples[engine].append(elapsed)
            med = {key:statistics.median(vals) for key,vals in samples.items()}
            speed = med["qemu"]/med["rtm"]
            row = {"image":case.image, "argv":case.args, "stdout_sha256":ref,
                   "input_bytes":case.stdin.stat().st_size if case.stdin else 0,
                   "input_sha256":digest(case.stdin) if case.stdin else None,
                   "samples_ms":samples, "median_ms":med, "qemu_over_rtm":speed}
            result["cases"][case.name] = row
            print(f"{case.name:16} QEMU {med['qemu']:8.2f} ms    RTM {med['rtm']:8.2f} ms    {speed:.2f}x",flush=True)
        result["geomean_qemu_over_rtm"] = statistics.geometric_mean(result["cases"][c.name]["qemu_over_rtm"] for c in cases)
        groups = {"all": cases,
                  "original_seven": [c for c in cases if c.image != "minigzip"],
                  "original_without_xorshift": [c for c in cases if c.image != "minigzip" and c.name != "Xorshift64"],
                  "upstream_clis": [c for c in cases if c.image in ("lz4-cli", "minigzip")],
                  "applications": [c for c in cases if c.image != "kernels"]}
        result["groups"] = {}
        for group, selected in groups.items():
            if not selected:
                continue
            rows = [result["cases"][c.name]["median_ms"] for c in selected]
            engines = sorted(set.intersection(*(set(row) for row in rows)) - {"rtm","block"})
            result["groups"][group] = {"cases": [c.name for c in selected],
                "over_rtm": {e: statistics.geometric_mean(r[e]/r["rtm"] for r in rows) for e in engines},
                "qemu_over_cached_cli": statistics.geometric_mean(r["qemu"]/r["cached_cli"] for r in rows)}
        os.sched_setaffinity(0,available)
    args.output.write_text(json.dumps(result,indent=2,ensure_ascii=False,allow_nan=False)+"\n")
    print(f"geomean {result['geomean_qemu_over_rtm']:.2f}x  {args.output}")


if __name__ == "__main__":
    main()
