"""Build the unmodified upstream zlib 1.3.1 minigzip program for both ISAs."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

URL = "https://deb.debian.org/debian/pool/main/z/zlib/zlib_1.3.dfsg+really1.3.1.orig.tar.gz"
DIGEST = "60dd315c07f616887caa029408308a018ace66e3d142726a97db164b3b8f69fb"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    out = Path("build").resolve()
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        work = Path(tmp)
        archive = args.archive.resolve() if args.archive else work / "source.tar.gz"
        if not args.archive:
            subprocess.run(["curl", "--fail", "--location", "--retry", "2", URL, "-o", archive], check=True)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != DIGEST:
            raise SystemExit("zlib 1.3.1 archive digest mismatch")
        for suffix, cc, flags in [("a64", os.environ.get("AARCH64_CC", "aarch64-linux-gnu-gcc"), "-O2"),
                                  ("native", os.environ.get("CC", "cc"), "-O2 -march=native")]:
            root = work / suffix
            root.mkdir()
            subprocess.run(["tar", "xf", archive, "-C", root], check=True)
            src = root / "zlib-1.3.1"
            env = dict(os.environ, CC=cc, CFLAGS=flags, LDFLAGS="-static")
            subprocess.run(["./configure", "--static"], cwd=src, env=env, check=True)
            subprocess.run(["make", "-j4", "minigzip"], cwd=src, env=env, check=True)
            shutil.copy2(src / "minigzip", out / f"minigzip.{suffix}")


if __name__ == "__main__":
    main()
