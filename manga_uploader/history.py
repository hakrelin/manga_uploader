"""本地发布记录。每个章节、平台独立写入，不保存账号凭据和请求正文。"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from pathlib import Path

from .preflight import inspect_chapters


def normalize(result):
    if result.status == "failed" and (
        "提交结果待核实" in result.message or result.url
        or result.details.get("draft_ulgid") or result.details.get("drafts")
        or result.details.get("urls")
    ):
        result.status = "partial"
    return result


def receipt(result):
    normalize(result)
    extra = result.details or {}
    links = list(dict.fromkeys(u for u in [result.url, *(extra.get("urls") or []), *(extra.get("drafts") or [])]
                               if isinstance(u, str) and u.startswith(("https://", "http://"))))
    return dict(platform=result.platform, chapter=result.chapter, title=result.title,
                links=links, pages=extra.get("pages"), comments=extra.get("comments"),
                unconfirmed=bool(extra.get("unconfirmed")) or "待核实" in result.message or "无法确认" in result.message,
                url=result.url or "", status=result.status, message=result.message[:800],
                draft=bool(extra.get("draft") or extra.get("drafts")),
                account=extra.get("account", ""), resume_comments=extra.get("resume_comments"))


class Journal:
    def __init__(self, output, source, chapters, names, signatures, *, single=False, checkpoint=None, pairs=None):
        self.path = Path(output) / "history" / (time.strftime("%Y%m%d-%H%M%S-") + str(time.time_ns()) + uuid.uuid4().hex + ".json")
        self.lock = threading.Lock()
        self.checkpoint = checkpoint
        self.data = dict(id=self.path.stem, source=str(Path(source).resolve()),
                         time=time.strftime("%Y-%m-%d %H:%M:%S"), single=single,
                         rows=[dict(platform=name, chapter=ch.key, title=ch.title,
                                    signature=signatures[ch.key], status="pending", message="尚未提交")
                               for ch in chapters for name in names if pairs is None or (name, ch.key) in pairs])
        self.write()

    def write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
        if self.checkpoint:
            self.checkpoint(self.data["rows"])

    def update(self, name, chapter, result=None):
        with self.lock:
            row = next(r for r in self.data["rows"] if (r["platform"], r["chapter"]) == (name, chapter.key))
            if result is None:
                row.update(started=time.strftime("%H:%M:%S"), status="partial", message="正在提交或任务中断，请核对平台记录")
            else:
                record = receipt(result)
                record["pages"] = record["pages"] or len(chapter.pages)
                row.update(record, finished=time.strftime("%H:%M:%S"))
            self.write()

    def track_upload(self, name, chapter, config):
        from .upload_progress import track
        row = next(r for r in self.data["rows"] if (r["platform"], r["chapter"]) == (name, chapter.key))

        def update(submitting, done, reused):
            with self.lock:
                row.update(uploaded=done, reused=reused, pages=len(chapter.pages),
                           status="partial" if submitting else "pending",
                           message="已开始提交，请核对平台记录" if submitting else
                                   f"图片上传 {done}/{len(chapter.pages)}，尚未提交主帖")
                self.write()

        return track(self.path.parent.parent, self.data["source"], name, config, chapter, row["signature"], update)

    def submit(self, name, chapter, action, config=None):
        self.update(name, chapter)
        if config is None:
            result = normalize(action())
        else:
            with self.track_upload(name, chapter, config) as progress:
                result = action()
                if not progress.submitting and progress.position and result.status != "ok" and not result.url:
                    result.status = "failed"
                    result.message = "图片阶段失败，尚未发帖。" + result.message.replace("提交结果待核实", "图片上传中断")
                result = normalize(result)
        try:
            self.update(name, chapter, result)
        except OSError:
            logging.exception("提交后写入记录失败，请核对平台记录")
        return result


def recent(output, limit=100):
    folder = Path(output) / "history"
    jobs = []
    for path in sorted(folder.glob("*.json"), key=lambda p: p.name, reverse=True):
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
            if (isinstance(job, dict) and job.get("id") == path.stem and isinstance(job.get("rows"), list)
                    and job.get("time") and all(isinstance(r, dict) and r.get("status") and r.get("platform")
                                                and r.get("chapter") for r in job["rows"])):
                jobs.append(job)
        except (OSError, ValueError):
            continue
        if len(jobs) >= limit:
            break
    return jobs


def previous(jobs, chapters, names, signatures):
    found = {}
    for job in jobs:
        for row in job["rows"]:
            key = (row["platform"], row.get("signature"))
            if key not in found and row["status"] in ("ok", "partial"):
                found[key] = job["time"]
    return [f"{name} · {ch.title or ch.key}（{found[name, signatures[ch.key]]}）"
            for ch in chapters for name in names if (name, signatures[ch.key]) in found]

def diagnostics(version, entries, jobs, enabled):
    """仅输出白名单统计和分类，不复制日志正文、路径、账号、URL 或用户文本。"""
    import io
    import zipfile
    from .runner import PLATFORM_CLASSES

    categories = {"登录": "登录", "Cookie": "登录", "代理": "网络", "Timeout": "超时",
                  "超时": "超时", "403": "拒绝访问", "风控": "风控", "验证码": "验证",
                  "图片": "图片处理", "上传": "上传", "发布": "发布"}
    categories = {"登录失效": "登录失效", "请重新登录": "登录失效", "缺少 Cookie": "缺少凭据",
                  "待核实": "回执待核实", "验证码": "需验证码", "403": "访问受限",
                  "超时": "超时", "Timeout": "超时", "风控": "风控", "评论区": "评论失败",
                  "无法读取": "图片读取失败", **categories}
    def reason(msg):
        return next((v for k, v in categories.items() if k in msg), "其他")
    events = []
    for entry in entries[-200:]:
        level = entry.get("level")
        if level in ("INFO", "WARNING", "ERROR", "WARN", "CRITICAL"):
            msg = entry.get("msg", "")
            events.append(dict(level=level, category=reason(msg), position=len(events)+1,
                               platforms=[k for k in PLATFORM_CLASSES if k in msg.lower()]))
    statuses = {"pending", "ok", "failed", "partial", "skipped"}
    results = [dict(platform=r["platform"], status=r["status"], task=index,
                    draft=bool(r.get("draft")), reason=reason(r.get("message") or "") if r["status"] != "ok" else "")
               for index, j in enumerate(jobs[:20], 1) for r in j["rows"]
               if r.get("platform") in PLATFORM_CLASSES and r.get("status") in statuses]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("diagnostics.json", json.dumps(dict(
            version=version, enabled=[k for k in enabled if k in PLATFORM_CLASSES],
            events=events, results=results), ensure_ascii=False, indent=2))
    return buf.getvalue()
