"""Run the same upstream LZ4 ELF on opposite ends of the compressibility range."""
import argparse
import json
import os
from pathlib import Path
import random
import statistics
import tempfile

from measure import BUILD, QEMU, digest, timed, version


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qemu", default=QEMU)
    ap.add_argument("--previous-dir", type=Path)
    ap.add_argument("--cpu", type=int)
    ap.add_argument("--rounds", type=int, default=7)
    ap.add_argument("--output", type=Path, default=BUILD / "corpora.json")
    args = ap.parse_args()
    allowed = os.sched_getaffinity(0)
    cpu = min(allowed) if args.cpu is None else args.cpu
    if cpu not in allowed or args.rounds < 1:
        ap.error("select an available CPU and a positive sample count")
    os.sched_setaffinity(0, {cpu})
    guest = BUILD / "lz4-cli.a64"
    engines = {"qemu": [args.qemu, guest], "rtm": [BUILD / "lz4-cli.rtm"],
               "native": [BUILD / "lz4-cli.native"]}
    if args.previous_dir:
        engines["previous"] = [args.previous_dir.resolve() / "lz4-cli.rtm"]
    result = {"guest_sha256": digest(guest), "qemu": version(args.qemu), "cpu": cpu,
              "rounds": args.rounds, "rtm_sha256": digest(BUILD / "lz4-cli.rtm"), "cases": {}}
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        root = Path(tmp)
        raw, frame, out = (root / name for name in ("raw", "frame", "output"))
        for corpus in ("repeated", "random"):
            rng = random.Random(71819)
            block = bytes(range(256)) * 4096
            with raw.open("wb") as stream:
                for _ in range(32):
                    stream.write(block if corpus == "repeated" else rng.randbytes(1 << 20))
            timed([*engines["native"], "-1zc"], input_path=raw, output_path=frame)
            for op, flag, inp, ref in [("compress", "-1zc", raw, frame), ("decompress", "-dc", frame, raw)]:
                expected = digest(ref)
                sample = {name: [] for name in engines}
                order = list(engines)
                for r in range(args.rounds + 1):
                    first = r % len(order)
                    for name in order[first:] + order[:first]:
                        elapsed = timed([*engines[name], flag], input_path=inp, output_path=out)
                        if digest(out) != expected:
                            raise RuntimeError(f"{name} {op} {corpus}: output mismatch")
                        if r:
                            sample[name].append(elapsed)
                medians = {name: statistics.median(times) for name, times in sample.items()}
                key = f"{corpus} {op}"
                result["cases"][key] = {"input_bytes": inp.stat().st_size, "frame_bytes": frame.stat().st_size,
                                       "input_sha256": digest(inp), "stdout_sha256": expected,
                                       "samples_ms": sample, "median_ms": medians}
                print(key, {n: round(v, 2) for n,v in medians.items()}, flush=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
