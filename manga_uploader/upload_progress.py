"""只复用同账号、同参数、同内容的短期图片回执。永不缓存发帖请求。"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit

_active = ContextVar("upload_progress", default=None)
TTL = 3600


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


class UploadProgress:
    def __init__(self, folder, key, update):
        self.path = Path(folder) / ".upload-progress" / (key + ".json")
        self.update = update
        self.started = time.time()
        self.pages = {}
        self.submitting = False
        self.reused = 0
        self.position = 0
        self.completed = 0
        if self.path.parent.is_dir():
            for old in self.path.parent.glob("*.json"):
                try:
                    if self.started - old.stat().st_mtime > TTL:
                        old.unlink(missing_ok=True)
                except OSError:
                    continue
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if 0 <= self.started - saved["created"] < TTL and isinstance(saved["pages"], dict):
                self.pages = saved["pages"]
                self.started = saved["created"]
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def flush(self):
        try:
            if not self.pages:
                self.path.unlink(missing_ok=True)
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(f".{time.time_ns()}.tmp")
            tmp.write_text(json.dumps(dict(created=self.started, pages=self.pages)), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            logging.warning("图片回执未保存，重试时将重新上传")

    def before_submit(self):
        if not self.submitting:
            self.update(True, self.completed, self.reused)
            self.submitting = True
            self.pages.clear()
            self.flush()

    def upload(self, page, group, action):
        if self.submitting:
            return action()
        self.position += 1
        if self.position == 1:
            self.update(False, 0, 0)
        digest = hashlib.sha256()
        with page.path.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(block)
        key = _hash([self.position, group, digest.hexdigest()])
        if key in self.pages:
            value = self.pages[key]
            self.reused += 1
        else:
            value = action()
            url = value if isinstance(value, str) else value.get("img_src") or value.get("url")
            parsed = urlsplit(url or "")
            # 不把签名链接、登录凭据或临时授权参数写进缓存。
            if parsed.scheme in ("http", "https") and parsed.hostname and not (
                    parsed.query or parsed.fragment or parsed.username or parsed.password):
                self.pages[key] = value
                self.flush()
        self.completed += 1
        self.update(False, self.completed, self.reused)
        return value


@contextmanager
def track(folder, source, platform, config, chapter, signature, update):
    key = _hash([str(Path(source).resolve()), platform, config.cookies, config.settings, chapter.key, signature])
    progress = UploadProgress(folder, key, update)
    token = _active.set(progress)
    try:
        yield progress
    finally:
        _active.reset(token)


def cached_upload(page, group, action):
    progress = _active.get()
    return progress.upload(page, group, action) if progress else action()


def before_submit():
    progress = _active.get()
    if progress:
        progress.before_submit()
