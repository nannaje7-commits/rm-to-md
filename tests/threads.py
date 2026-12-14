"""Exercise the native ABI, guest libc threads and the translated Linux entry."""
import os
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
base = Path(sys.argv[1]).resolve()
qemu = os.environ.get("QEMU", "qemu-aarch64")


def output(cmd):
    return subprocess.check_output(cmd, timeout=60)


normal = output([qemu, base.with_suffix(".a64")])
for workers_run in range(6):
    assert output([base.with_suffix(".rtm")]) == normal
assert output([root/"rtm","run",base.with_suffix(".a64")]) == normal
native = root/"build/threads.native"
assert output([base.with_suffix(".rtm"), "robust"]) == output([native, "robust"])
print(normal.decode().strip(), "and robust owner death passed", flush=True)
