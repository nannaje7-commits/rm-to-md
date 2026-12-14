import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile

name = sys.argv[1] if len(sys.argv) > 1 else "libc"
guest = f"build/{name}.a64"
host = f"build/{name}.rtm"
for size in [0, 1234, 65536, 131073]:
    data = random.Random(size).randbytes(size)
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "file with spaces"
        path.write_bytes(data)
        ref = subprocess.check_output([os.environ.get("QEMU","qemu-aarch64"), guest, path])
        actual = subprocess.check_output([host, path])
        checksum = 5381
        for byte in data:
            checksum = (checksum * 33 ^ byte) & ((1 << 64) - 1)
        assert ref == actual == f"{size} bytes {checksum:016x}\n".encode()
print(f"PASS {name} file I/O, malloc/free and formatted output")
