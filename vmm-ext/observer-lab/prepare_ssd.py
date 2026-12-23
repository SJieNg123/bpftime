#!/usr/bin/env python3
"""One-time preparation. Creates a NEW regular file, never opens an old file for writing."""

import argparse
from pathlib import Path
import os
import shutil
import hashlib
from study import SIZE


def create(path, size=SIZE):
    d = Path(path).absolute()
    if not d.parent.is_dir() or d.parent.resolve().is_relative_to(Path("/dev")):
        raise ValueError("supply a new filename on a mounted SSD filesystem")
    if d.exists() or d.is_symlink():
        raise FileExistsError(str(d))
    if shutil.disk_usage(d.parent).free < size + (1 << 30):
        raise OSError("insufficient space, need 8 GiB plus 1 GiB free")
    h = hashlib.sha256()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(d, flags, 0o600)
    with os.fdopen(fd, "wb") as f:
        for at in range(0, size, 4 << 20):
            data = os.urandom(min(4 << 20, size - at))
            h.update(data)
            f.write(data)
            if (at + len(data)) % (1 << 30) == 0:
                print(f"{(at + len(data)) >> 30} GiB written", flush=True)
        f.flush()
        os.fsync(f.fileno())
    print(f"Created {d} ({size} bytes) sha256={h.hexdigest()}")
    return h.hexdigest()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("filename", type=Path)
    create(ap.parse_args().filename)
