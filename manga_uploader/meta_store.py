"""Serialize local metadata edits and keep a small history of editable fields."""
import hashlib
import json
import os
import tempfile
import threading
import time
from functools import wraps
from pathlib import Path


lock = threading.RLock()


def serialized(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with lock:
            return fn(*args, **kwargs)
    return wrapped


def atomic_write(path: Path, text: str) -> None:
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
    try:
        with tmp:
            tmp.write(text)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def revision(snapshot):
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


class Versions:
    def __init__(self, config: Path, comic: str):
        key = revision(os.path.normcase(str(Path(comic).resolve())))
        self.folder = config.parent / ".meta_backups" / key

    def files(self):
        return sorted((p for p in self.folder.glob("*.json") if p.stem.isdecimal()), reverse=True)

    def list(self):
        return [{"id": p.stem, "time": int(p.stem) // 1_000_000} for p in self.files()[:5]]

    def get(self, key):
        for p in self.files()[:5]:
            if key == p.stem:
                return json.loads(p.read_text(encoding="utf-8"))
        raise ValueError("该备份已失效，请重新选择")

    def keep(self, snapshot):
        self.folder.mkdir(parents=True, exist_ok=True)
        text = json.dumps(snapshot, ensure_ascii=False)
        files = self.files()
        if files and files[0].read_text(encoding="utf-8") == text:
            return
        atomic_write(self.folder / f"{time.time_ns()}.json", text)
        for old in self.files()[5:]:
            old.unlink()
