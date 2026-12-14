"""Fixed-work strong scaling across guest pthread counts and host CPU affinities."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import statistics
import subprocess
import tempfile
import time

from measure import BUILD, ROOT, QEMU, compiler, digest, version, write_lz4_corpus


def measure(cmd, cpus, stdin, out):
    os.sched_setaffinity(0, cpus)
    with open(stdin or os.devnull, "rb") as source, out.open("wb") as dest:
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        start = time.perf_counter_ns()
        subprocess.run(cmd, stdin=source, stdout=dest, check=True)
        wall = (time.perf_counter_ns() - start) / 1e6
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime) * 1000
    return {"wall_ms": wall, "cpu_ms": cpu}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rounds", type=int, default=7)
    ap.add_argument("--threads", default=None, help="comma-separated thread/core counts, including 1")
    ap.add_argument("--iterations", type=int, default=1000000, help="updates per block, 256 blocks")
    ap.add_argument("--lz4", action="store_true")
    ap.add_argument("--baseline-dir", type=Path,
                    help="compare with earlier translations named parallel.rtm and lz4-mt.rtm")
    ap.add_argument("--qemu", default=QEMU)
    ap.add_argument("--output", type=Path, default=BUILD / "threads.json")
    args = ap.parse_args()
    allowed = sorted(os.sched_getaffinity(0))
    counts = ([int(s) for s in args.threads.split(",")] if args.threads else
              [n for n in (1,2,4,8) if n <= len(allowed)])
    if 1 not in counts or len(counts) != len(set(counts)) or not all(1 <= n <= min(128,len(allowed)) for n in counts):
        ap.error("choose unique counts supported by the affinity mask, including 1")
    if args.rounds < 1 or args.iterations < 1:
        ap.error("rounds and iterations must be positive")
    info = Path("/proc/cpuinfo").read_text().split("\n\n",1)[0].splitlines()
    result = {"utc":datetime.datetime.now(datetime.timezone.utc).isoformat(), "kernel":platform.release(),
              "processor":next(line.split(":",1)[1].strip() for line in info if line.startswith("model name")),
              "allowed_cpus":allowed, "counts":counts, "rounds":args.rounds, "qemu":version(args.qemu),
              "rtm":version(ROOT/"rtm"), "iterations_per_block":args.iterations, "workloads":{}}
    fingerprint = hashlib.sha256()
    for path in [ROOT/"driver.py", *sorted((ROOT/"translator").glob("*.py")), *sorted((ROOT/"runtime").glob("*.[ch]"))]:
        fingerprint.update(path.read_bytes())
    result["translator_sha256"] = fingerprint.hexdigest()
    result["compiler"] = version(compiler())
    result["guest_compiler"] = version(os.environ.get("AARCH64_CC", "aarch64-linux-gnu-gcc"))
    result["native_compiler"] = version(os.environ.get("CC", "cc"))
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        stage = Path(tmp)
        out = stage / "stdout"
        cases = [("Integer mix", "parallel", None, [str(args.iterations)]),
                 ("Shared atomic counter", "parallel", None, ["8192", "shared"])]
        if args.lz4:
            corpus = stage / "corpus"
            write_lz4_corpus(corpus, 128, 23719, b"thread=7 status=ok stage=encode block=2013 elapsed=17ms\n")
            cases.append(("LZ4 fast", "lz4-mt", corpus, ["-1zc"]))
            hc = stage / "hc-corpus"
            write_lz4_corpus(hc, 32)
            cases.append(("LZ4 HC", "lz4-mt", hc, ["-9zc"]))
        try:
            for name, image, source, arguments in cases:
                guest = BUILD / f"{image}.a64"
                cmds = {"rtm":[BUILD/f"{image}.rtm"], "qemu":[args.qemu,guest],
                        "native":[BUILD/f"{image}.native"]}
                if args.baseline_dir:
                    cmds["baseline"] = [args.baseline_dir.resolve() / f"{image}.rtm"]
                params = {n:[f"-T{n}" if source else str(n), *arguments] for n in counts}
                data = {"guest_sha256":digest(guest), "rtm_sha256":digest(cmds["rtm"][0]),
                        "native_sha256":digest(cmds["native"][0]), "input_bytes":source.stat().st_size if source else 0,
                        "input_sha256":digest(source) if source else None, "counts":{}}
                if args.baseline_dir:
                    data["baseline_sha256"] = digest(cmds["baseline"][0])
                result["workloads"][name] = data
                expected = {}
                for n in counts:
                    measure(cmds["native"]+params[n], allowed[:n], source, out)
                    expected[n] = digest(out)
                    if source:
                        unpacked = stage / "restored"
                        measure(cmds["native"]+["-dc"], allowed[:n], out, unpacked)
                        if digest(unpacked) != data["input_sha256"]:
                            raise RuntimeError("native compressed stream failed to round-trip")
                    data["counts"][n] = {"cpus":allowed[:n], "argv":params[n], "stdout_sha256":expected[n],
                                         "samples":{engine:[] for engine in cmds}}
                if not source and len(set(expected.values())) != 1:
                    raise RuntimeError("native checksum changed with worker count")
                for r in range(args.rounds+1):
                    order = counts[r%len(counts):] + counts[:r%len(counts)]
                    for n in order:
                        engines = list(cmds)
                        k = (r+counts.index(n)) % len(engines)
                        for engine in engines[k:]+engines[:k]:
                            sample = measure(cmds[engine]+params[n], allowed[:n], source, out)
                            if digest(out) != expected[n]:
                                raise RuntimeError(f"{name} {n} {engine}: incorrect guest output")
                            if r: data["counts"][n]["samples"][engine].append(sample)
                for n in counts:
                    row = data["counts"][n]
                    row["median_ms"] = {k:statistics.median(x["wall_ms"] for x in v) for k,v in row["samples"].items()}
                    row["median_cpu_over_wall"] = {k:statistics.median(x["cpu_ms"]/x["wall_ms"] for x in v)
                                                   for k,v in row["samples"].items()}
                for n in counts:
                    row = data["counts"][n]
                    row["speedup_over_one"] = {k:data["counts"][1]["median_ms"][k]/t for k,t in row["median_ms"].items()}
                    print(name, n, {k:round(t,2) for k,t in row["median_ms"].items()}, flush=True)
        finally:
            os.sched_setaffinity(0, allowed)
    args.output.write_text(json.dumps(result,indent=2,allow_nan=False)+"\n")


if __name__ == "__main__":
    main()
