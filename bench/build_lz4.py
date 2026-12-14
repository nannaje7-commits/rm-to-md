"""Build the unmodified LZ4 1.10.0 CLI from a pinned release archive."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

URL = "https://deb.debian.org/debian/pool/main/l/lz4/lz4_1.10.0.orig.tar.gz"
DIGEST = "537512904744b35e232912055ccf8ec66d768639ff3abe5788d90d792ec5f48b"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="use an existing release tarball")
    parser.add_argument("--threads", action="store_true", help="build the upstream pthread worker pool")
    args = parser.parse_args()
    out = Path("build").resolve()
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as temp:
        work = Path(temp)
        archive = args.archive.resolve() if args.archive else work / "source.tar.gz"
        if not args.archive:
            subprocess.run(["curl","--fail","--location","--retry","2",URL,"-o",archive],check=True)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != DIGEST:
            raise SystemExit("LZ4 1.10.0 archive digest mismatch")
        for suffix, cc, flags in [("a64",os.environ.get("AARCH64_CC","aarch64-linux-gnu-gcc"),"-O2"),
                                  ("native",os.environ.get("CC","cc"),"-O2 -march=native")]:
            root = work / suffix
            root.mkdir()
            subprocess.run(["tar","xf",archive,"-C",root],check=True)
            programs = root / "lz4-1.10.0" / "programs"
            subprocess.run(["make","-C",programs,"-j4","lz4",f"CC={cc}",f"CFLAGS={flags}",
                            "LDFLAGS=-static",f"HAVE_MULTITHREAD={int(args.threads)}"],check=True)
            name = "lz4-mt" if args.threads else "lz4-cli"
            shutil.move(programs / "lz4", out / f"{name}.{suffix}")


if __name__ == "__main__":
    main()
