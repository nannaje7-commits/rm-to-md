"""Exercise LLVM profiling through the public compiler and both guest exit paths."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    tool = os.environ.get("LLVM_PROFDATA") or shutil.which("llvm-profdata") or "llvm-profdata-19"
    cases = [
        ("hello", [[]], b"Hello from AArch64 on rm to md!\n"),
        ("clone", [[], ["clone3"]], b""),
    ]
    with tempfile.TemporaryDirectory(dir="build") as tmp:
        dest = Path(tmp).resolve()
        for name, arguments, expected in cases:
            guest = f"build/{name}.a64"
            collect, optimized = dest / "training", dest / "optimized"
            subprocess.run(["./rtm", "compile", "--profile-generate", guest, "-o", collect], check=True)
            env = dict(os.environ, LLVM_PROFILE_FILE=str(dest / f"{name}-%p.profraw"))
            for args in arguments:
                assert subprocess.check_output([collect, *args], env=env, timeout=30) == expected
            raw = list(dest.glob(f"{name}-*.profraw"))
            assert len(raw) == len(arguments)
            profile = dest / f"{name}.profdata"
            subprocess.run([tool, "merge", *raw, "-o", profile], check=True)
            summary = subprocess.check_output([tool, "show", "--all-functions", profile])
            assert b"region_" in summary
            subprocess.run(["./rtm", "compile", "--profile-use", profile, guest, "-o", optimized], check=True)
            unused = dest / "unused.profraw"
            env["LLVM_PROFILE_FILE"] = str(unused)
            for args in arguments:
                assert subprocess.check_output([optimized, *args], env=env, timeout=30) == expected
            assert not unused.exists()

        saved = optimized.read_bytes()
        invalid = dest / "invalid.profdata"
        invalid.write_bytes(b"invalid")
        failed = subprocess.run(["./rtm", "compile", "--profile-use", invalid, guest, "-o", optimized],
                                capture_output=True)
        assert failed.returncode and optimized.read_bytes() == saved
    print("PASS profile generation, merged runs, last-thread exit, exit_group and atomic output replacement")


if __name__ == "__main__":
    main()
