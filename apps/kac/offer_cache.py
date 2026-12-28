"""Session-private, disposable cache for rendered pages and fitted JPEGs."""
import hashlib
import os
from pathlib import Path
import tempfile
import time

TTL = 3600
LIMIT = 512 * 1024**2


def key(data):
    return hashlib.sha256(data).hexdigest()


def read(name):
    path = Path(os.environ["KAC_CACHE"]) / name
    try:
        if time.time() - path.stat().st_mtime < TTL:
            data = path.read_bytes()
            if hashlib.sha256(data[32:]).digest() == data[:32]:
                return data[32:]
    except OSError:
        pass
    return None


def save(name, data):
    root = Path(os.environ["KAC_CACHE"])
    if len(data) > LIMIT // 4:
        return
    temp = None
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(hashlib.sha256(data).digest())
            stream.write(data)
        temp.replace(root / name)
    except OSError:
        if temp:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def prune(root):
    # The worker is serial. Clean across sessions, including interrupted writes.
    try:
        files = [(f.stat().st_mtime, f) for f in root.glob("*/*") if f.is_file()]
        size = 0
        for stamp, f in sorted(files, reverse=True):
            length = f.stat().st_size
            if time.time() - stamp > TTL or size + length > LIMIT:
                f.unlink(missing_ok=True)
            else:
                size += length
        for folder in root.glob("*"):
            try:
                folder.rmdir()
            except OSError:
                pass
    except OSError:
        pass
