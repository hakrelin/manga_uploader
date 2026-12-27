"""本地 Web 前端服务：起 HTTP 服务、JSON API、SSE 日志流，并自动拉起浏览器。

运行方式：
    python -m manga_uploader --web [--port N] [--no-browser]

后端引擎（Runner / publishers / config）原样复用，前端是 web/ 目录下的 Vue3 页面。
只绑定 127.0.0.1；写操作 API 需带启动时生成的 CSRF token。
"""

from __future__ import annotations

import copy
import json
import logging
import mimetypes
import re
import secrets
import shutil
import socket
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

from . import build_stamp
from . import composer, meta_store
from .staff_credits import article_credits, search_users
from .comic import find_meta_file, load_chapters, platform_meta, read_meta
from .config import (
    AppConfig,
    CommonConfig,
    ConfigError,
    DEFAULT_SETTINGS,
    REQUIRED_COOKIES,
    load_config,
)
from .history import diagnostics, inspect_chapters, previous, recent
from .preflight import review
from .models import Chapter
from .runner import PLATFORM_CLASSES, Runner
from .util import IMAGE_EXTS, get_logger, human_size, setup_logging
from .webui import (
    ARCHIVE_EXTS,
    PLATFORM_CARDS,
    add_tail_page,
    build_app,
    config_profiles_path,
    read_bcover,
    delete_profile_config,
    extract_archive,
    format_full_preview,
    import_staging_base,
    looks_like_full_comic,
    load_config_profiles,
    normalize_profile_name,
    preview_profile_config,
    read_staff_rows,
    rename_profile_config,
    save_config,
    save_config_with_profile,
    save_profile_config,
    set_active_profile,
    stage_images,
    switch_profile_config,
    sync_cookies_into_active_profile,
    unwrap_single_dir,
    upsert_staff_page,
    write_page_order,
    write_quick_meta,
    write_bcover,
    write_staff_rows,
    bilibili_create_list,
    bilibili_my_lists,
    bilibili_qr_new,
    bilibili_qr_poll,
    update_platform_cookies,
)
from .remote_client import _json_request, retry_job, schedule_job, validate_schedule_content

LOGGER_NAME = "manga_uploader"
DEFAULT_PORT = 8970
MAX_PORT_TRIES = 20
LOG_CAPACITY = 2000

WEB_DIR = Path(__file__).resolve().parent / "web"


# ---------------------------------------------------------------- 日志环形缓冲

class LogRing:
    """带序号与条件变量的日志环形缓冲，供 SSE 增量推送。"""

    def __init__(self, capacity: int = LOG_CAPACITY) -> None:
        self.entries: list[dict[str, Any]] = []
        self.cond = threading.Condition()
        self.seq = 0
        self.capacity = capacity

    def append(self, level: str, msg: str, progress: Optional[dict] = None,
               *, publish_issues: Optional[list] = None) -> int:
        with self.cond:
            self.seq += 1
            entry: dict[str, Any] = {"seq": self.seq, "level": level, "msg": msg}
            if isinstance(progress, dict) and progress:
                entry["progress"] = progress
            if publish_issues is not None:
                entry["publish_issues"] = publish_issues
            self.entries.append(entry)
            if len(self.entries) > self.capacity:
                self.entries = self.entries[-self.capacity:]
            self.cond.notify_all()
            return self.seq

    def tail(self, since: int) -> tuple[list[dict[str, Any]], int]:
        with self.cond:
            entries = [e for e in self.entries if e["seq"] > since]
            last = self.entries[-1]["seq"] if self.entries else since
            return entries, last


class RingHandler(logging.Handler):
    """把 manga_uploader 的日志转发到环形缓冲。"""

    def __init__(self, ring: LogRing, level: int = logging.INFO) -> None:
        super().__init__(level=level)
        self.ring = ring
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:  # pragma: no cover
            return
        progress = getattr(record, "progress", None)
        if not isinstance(progress, dict):
            progress = None
        self.ring.append(record.levelname, msg, progress=progress)


# ---------------------------------------------------------------- 全局状态

class ServerState:
    def __init__(self, config_path: Optional[str] = None) -> None:
        self.ring = LogRing()
        self.publish_lock = threading.Lock()
        self.running = False
        self.qr_lock = threading.Lock()
        self.qr_session: Any = None
        self.qr_key = ""
        # 「浏览器登录」状态：后台线程去开浏览器、读 Cookie，前端轮询这个字典
        self.browser_login_lock = threading.Lock()
        self.browser_login: dict[str, Any] = {
            "status": "idle",  # idle/starting/waiting/ok/error/cancelled
            "platform": "",
            "message": "",
            "cookies": {},
            "saved": False,
            "started_at": 0.0,
            "updated_at": 0.0,
        }
        self.browser_login_stop = False
        self.browser_login_thread: Optional[threading.Thread] = None
        self.config_path = config_path


# ---------------------------------------------------------------- 配置载荷

def _app_to_payload(app: AppConfig) -> dict[str, Any]:
    common = {}
    for field in CommonConfig.__dataclass_fields__:
        if field == "confirm":
            continue
        common[field] = getattr(app.common, field)
    platforms = {}
    for key, cfg in app.platforms.items():
        platforms[key] = {
            "enabled": cfg.enabled,
            "cookies": dict(cfg.cookies),
            "settings": dict(cfg.settings),
        }
    return {"common": common, "platforms": platforms}


def _default_payload() -> dict[str, Any]:
    from .config import PlatformConfig

    platforms = {
        key: PlatformConfig(
            name=key, enabled=True, cookies={}, settings=dict(DEFAULT_SETTINGS.get(key, {}))
        )
        for key in DEFAULT_SETTINGS
    }
    return _app_to_payload(AppConfig(common=CommonConfig(), platforms=platforms))


def _load_payload(config_path: Optional[str] = None) -> tuple[dict[str, Any], Optional[str]]:
    """加载 config.yaml 成前端载荷；找不到时返回默认配置 + 提示。"""
    try:
        app = load_config(config_path)
        return _app_to_payload(app), None
    except ConfigError as exc:
        return _default_payload(), str(exc)


def _cookie_diff(
    page_payload: dict[str, Any], disk_payload: dict[str, Any]
) -> dict[str, list[str]]:
    """比较「页面里的配置」与「磁盘 config.yaml」的 Cookie 差异。

    发布 / 定时任务用的是**页面里的配置**（前端真值）。如果用户是在另一个
    标签页、或切换过预设，页面里的 Cookie 可能已经不是磁盘里的那一份，
    “填的是 A、发出去是 B”多半就是这么来的。只报「两边都非空且不同」的
    字段，避免用户单纯没点保存时也弹提示。
    """
    page_platforms = (page_payload or {}).get("platforms") or {}
    disk_platforms = (disk_payload or {}).get("platforms") or {}
    if not isinstance(page_platforms, dict) or not isinstance(disk_platforms, dict):
        return {}
    diff: dict[str, list[str]] = {}
    for key, page_cfg in page_platforms.items():
        if not isinstance(page_cfg, dict):
            continue
        disk_cfg = disk_platforms.get(key)
        disk_cookies = (disk_cfg or {}).get("cookies") or {}
        names = sorted(
            str(cname)
            for cname, cvalue in (page_cfg.get("cookies") or {}).items()
            if str(cvalue or "").strip()
            and str(disk_cookies.get(cname) or "").strip()
            and str(cvalue).strip() != str(disk_cookies.get(cname)).strip()
        )
        if names:
            diff[str(key)] = names
    return diff


def _stale_account_warning(
    state: Any, payload: dict[str, Any], keys: list[str]
) -> str:
    """页面 Cookie 与 config.yaml 不一致时的提示文本（无差异返回空串）。"""
    try:
        disk_payload, _ = _load_payload(getattr(state, "config_path", None))
        diff = _cookie_diff(payload, disk_payload)
    except Exception:
        return ""
    rows = []
    for key, fields in diff.items():
        if keys and key not in keys:
            continue
        label = PLATFORM_CLASSES[key].display_name if key in PLATFORM_CLASSES else key
        rows.append(f"{label}（{'/'.join(fields)}）")
    if not rows:
        return ""
    return (
        "注意：页面里的 Cookie 与 config.yaml 不一致 —— "
        + "、".join(rows)
        + "。本次按**页面里**的配置执行；若你刚在另一个标签页/预设下改过账号，"
        "请先核对下面的“使用账号”再继续"
    )


def _enabled_with_cookie(payload: dict[str, Any]) -> list[str]:
    """与旧 GUI 语义一致：启用且填了必需 Cookie 的平台。"""
    result = []
    for key, cfg in build_app(payload).platforms.items():
        if key not in PLATFORM_CLASSES or not cfg.enabled:
            continue
        missing = [name for name in REQUIRED_COOKIES.get(key, []) if not cfg.cookies.get(name)]
        if missing:
            continue
        result.append(key)
    return result


def _filled_but_disabled(payload: dict[str, Any], targets: list[str]) -> list[str]:
    """填了 Cookie 却没启用、因此不会发布的平台。

    这是“明明点了发布却没发出去”最常见的原因：Cookie 齐、开关关着，
    `_enabled_with_cookie` 直接跳过，页面上也不会有任何错误。
    """
    skipped = []
    for key, cfg in build_app(payload).platforms.items():
        if key in targets or key not in PLATFORM_CLASSES or cfg.enabled:
            continue
        required = REQUIRED_COOKIES.get(key, [])
        filled = (
            all(cfg.cookies.get(name) for name in required)
            if required
            else any(str(v or "").strip() for v in cfg.cookies.values())
        )
        if filled:
            skipped.append(f"{PLATFORM_CLASSES[key].display_name}（{key}）")
    return skipped


# 漫画信息顶层字段（与 tkinter GUI BASE_FIELDS / composer.fields 对齐）
WEB_META_FIELDS: list[tuple[str, str]] = [
    ("event", "展会"),
    ("event_en", "展会罗马音"),
    ("author", "作者/画师"),
    ("author_en", "作者罗马音"),
    ("circle", "社团"),
    ("circle_en", "社团罗马音"),
    ("group", "汉化组"),
    ("title", "中文标题"),
    ("title_jp", "日文原标题"),
    ("title_en", "英文/罗马音标题"),
    ("series", "系列/tag 中文"),
    ("series_en", "系列英文"),
    ("series_jp", "系列日文"),
    ("language", "语言"),
    ("tags", "标签"),
    ("chapter_name", "章节名"),
    ("description", "简介"),
]


def _editable_fields(top):
    meta: dict[str, str] = {}
    for key, _label in WEB_META_FIELDS:
        value = top.get(key)
        if key == "tags":
            meta[key] = ",".join(str(t) for t in value) if isinstance(value, list) else str(value or "")
        else:
            meta[key] = str(value or "")
    # 各平台发布内容（PLATFORM_SCHEMA 文字字段，来自 manga.json platforms）
    platforms_meta = top.get("platforms") if isinstance(top.get("platforms"), dict) else {}
    platforms_content: dict[str, dict[str, str]] = {}
    for plat, schema in composer.PLATFORM_SCHEMA.items():
        p = platforms_meta.get(plat) if isinstance(platforms_meta.get(plat), dict) else {}
        fields: dict[str, str] = {}
        for f in schema:
            value = p.get(f["key"])
            # 标签可能被手写成数组，展示成逗号分隔字符串
            fields[f["key"]] = (
                ", ".join(str(v) for v in value)
                if isinstance(value, (list, tuple))
                else str(value if value is not None else "")
            )
        platforms_content[plat] = fields
    return {"book": meta, "platforms": platforms_content}


def _chapter_summary(comic_dir: str) -> dict[str, Any]:
    root = Path(comic_dir)
    chapters = load_chapters(comic_dir, strict=False)
    meta_file = find_meta_file(root)
    top = read_meta(meta_file) if meta_file else {}
    if not isinstance(top, dict):
        top = {}
    total_pages = sum(len(c.pages) for c in chapters)
    total_bytes = sum(p.stat().st_size for c in chapters for p in c.pages)
    over = sum(
        1
        for chapter in chapters
        for p in chapter.pages
        if p.stat().st_size > 10 * 1024 * 1024
    )
    editable = _editable_fields(top)
    return {
        "meta": editable["book"],
        "platforms_content": editable["platforms"],
        "revision": meta_store.revision(editable),
        "chapters": len(chapters),
        "pages": total_pages,
        "size": human_size(total_bytes),
        "over_10mb": over,
        "dir": comic_dir,
        "has_meta_file": meta_file is not None,
    }


# 这些字段不是“按漫画信息组合”出来的（来自 config.yaml 或手填），
# 前端判断“自动值 / 手写覆盖”时跳过它们
PLATFORM_SETTING_FIELDS: dict[str, set[str]] = {
    "ehentai": {"category", "language", "langtype"},
    "bilibili": {"list_name"},
    "tieba": {"forum"},
    "zaimanhua": {"cate"},
}


def _compose_platform_content(
    chapter: Chapter, data: dict[str, Any], tags: list[str]
) -> dict[str, dict[str, str]]:
    """把漫画信息组合成各平台发布内容（composer 的那套规则）。"""
    return {
        "ehentai": {
            "category": str(
                ((data.get("platforms") or {}).get("ehentai") or {}).get("category") or ""
            ),
            "language": str(
                ((data.get("platforms") or {}).get("ehentai") or {}).get("language")
                or "Chinese"
            ),
            "langtype": str(
                ((data.get("platforms") or {}).get("ehentai") or {}).get("langtype") or ""
            ),
            "gname_en": composer.ehentai_title_en(chapter),
            "gname_jp": composer.ehentai_title_jp(chapter),
            "comment": composer.ehentai_comment(chapter),
        },
        "bilibili": {
            "title": composer.platform_title(chapter, "bilibili"),
            "description": composer.platform_body(chapter, "bilibili"),
            # 标签默认用漫画顶层标签；文集沿用已保存值（需手选/手填）
            "tags": ", ".join(tags),
            "list_name": str(
                ((data.get("platforms") or {}).get("bilibili") or {}).get("list_name") or ""
            ),
        },
        "tieba": {
            "title": composer.platform_title(chapter, "tieba"),
            "description": composer.platform_body(chapter, "tieba"),
        },
        "zaimanhua": {
            "work_name": composer.zaim_work_name(chapter),
            "chapter_name": composer.zaim_chapter_name(chapter),
            "introduction": composer.zaim_introduction(chapter),
            "cate": str(
                ((data.get("platforms") or {}).get("zaimanhua") or {}).get("cate") or ""
            ),
        },
        "xiaoheihe": {
            "title": composer.xiaoheihe_title(chapter),
            "description": composer.xiaoheihe_body(chapter),
        },
    }


def _book_to_compose(comic_dir: str, book: dict[str, Any]) -> dict[str, Any]:
    """把漫画信息表单组合成各平台发布内容（纯计算，不写盘）。

    - 读取磁盘 manga.json 作为基底（保留已保存字段与 platforms 覆盖），
      仅用表单中出现的字段覆盖；
    - tags 表单为逗号分隔字符串，构造时转列表；
    - 用 composer 的平台函数生成「各平台发布内容」栏目展示值。
    """
    root = Path(comic_dir)
    meta_file = find_meta_file(root)
    top = read_meta(meta_file) if meta_file else {}
    if not isinstance(top, dict):
        top = {}
    data = copy.deepcopy(top)
    for key, value in (book or {}).items():
        if value is None:
            continue
        data[key] = value
    # 语言留空默认 Chinese（栏位默认值）
    if not str(data.get("language") or "").strip():
        data["language"] = "Chinese"
    # 罗马音留空时用本地引擎生成，供“填写后自动填入罗马音框”
    for source_key, target_key in (
        ("event", "event_en"),
        ("author", "author_en"),
        ("circle", "circle_en"),
    ):
        source = str(data.get(source_key) or "").strip()
        if source and not str(data.get(target_key) or "").strip():
            roma = composer.to_romaji_title_case(source)
            if roma and roma != source:
                data[target_key] = roma
    jp = str(data.get("title_jp") or "").strip()
    if jp and not str(data.get("title_en") or "").strip():
        roma = composer.to_romaji_title_case(jp)
        if roma and roma != jp:
            data["title_en"] = roma
    data.setdefault("title", root.name)

    # 章节直接用 root 单本语义：标题/简介取合并后的顶层值
    tags_raw = data.get("tags")
    if isinstance(tags_raw, str):
        tags = [p.strip() for p in tags_raw.split(",") if p.strip()]
    elif isinstance(tags_raw, list):
        tags = [str(t).strip() for t in tags_raw if str(t).strip()]
    else:
        tags = []
    chapter = Chapter(
        key="root",
        title=str(data.get("title") or root.name),
        description=str(data.get("description") or "").strip(),
        tags=tags,
        author=str(data.get("author") or "").strip(),
        source_dir=root,
        raw=data,
    )

    romaji = {
        key: str(data.get(key) or "")
        for key in ("event_en", "author_en", "circle_en", "title_en")
    }

    composed = _compose_platform_content(chapter, data, tags)
    # “纯自动”组合结果：忽略 manga.json 里已存的平台覆盖，只用漫画信息算一遍。
    # 前端拿它判断页面上的值到底是自动组合出来的、还是用户手写的覆盖：
    # 两者一样就不再当成手写，避免“改过标题/简介后各平台内容却不更新”。
    plain = copy.deepcopy(data)
    plain.pop("platforms", None)
    plain_chapter = Chapter(
        key="root",
        title=str(plain.get("title") or root.name),
        description=str(plain.get("description") or "").strip(),
        tags=tags,
        author=str(plain.get("author") or "").strip(),
        source_dir=root,
        raw=plain,
    )
    auto = _compose_platform_content(plain_chapter, plain, tags)
    for plat, self_ref in PLATFORM_SETTING_FIELDS.items():
        for key in self_ref:
            if plat in auto and key in auto[plat]:
                auto[plat][key] = ""
    return {
        "platforms_content": composed,
        "platforms_auto": auto,
        "romaji": romaji,
        "language": str(data.get("language") or "Chinese"),
    }


@meta_store.serialized
def _save_comic_meta(
    comic_dir: str,
    book: dict[str, Any],
    platforms: Optional[dict[str, dict[str, Any]]] = None,
    *, versions=None, expected=None,
) -> Path:
    """把漫画信息顶层字段与各平台发布内容写回漫画目录的 manga.json（不存在则创建）。

    book 允许 WEB_META_FIELDS 任一字段；tags 传逗号分隔字符串，写回时转数组。
    platforms 形如 {平台: {字段: 值}}，空值字段会被移除（不再覆盖）。
    """
    root = Path(comic_dir)
    meta_file = find_meta_file(root)
    data = read_meta(meta_file) if meta_file else {}
    before = _editable_fields(data)
    if expected is not None and expected != meta_store.revision(before):
        raise ValueError("漫画信息已在其他窗口修改。请先保留当前编辑内容，再重新载入漫画。")
    changed = False
    for key, _label in WEB_META_FIELDS:
        if key not in book:
            continue
        value = book.get(key)
        if key == "tags":
            raw = value if isinstance(value, list) else [
                t.strip() for t in str(value or "").split(",") if t.strip()
            ]
            if raw != data.get("tags"):
                if raw:
                    data["tags"] = raw
                else:
                    data.pop("tags", None)
                changed = True
            continue
        text = str(value or "").strip()
        if text != (data.get(key) or ""):
            if text:
                data[key] = text
            else:
                data.pop(key, None)
            changed = True
    if platforms:
        data.setdefault("platforms", {})
        existing = data["platforms"]
        if not isinstance(existing, dict):
            existing = {}
            data["platforms"] = existing
        # 与“按漫画信息自动组合”结果一致的平台字段不写：它们不是手写覆盖，
        # 写进 manga.json 等于把自动内容固化，以后改标题/简介就不跟着变了
        # （旧版本就是这么写的，所以这里顺手把一致值清掉，等于自愈）
        try:
            auto = _book_to_compose(comic_dir, dict(book or {})).get("platforms_auto") or {}
        except Exception:
            auto = {}
        for plat, fields in platforms.items():
            if not isinstance(fields, dict):
                continue
            auto_fields = auto.get(plat) if isinstance(auto.get(plat), dict) else {}
            store = existing.get(plat)
            if not isinstance(store, dict):
                store = {}
            touched = False
            for fkey, fval in fields.items():
                text = str(fval or "").strip()
                expected = str(auto_fields.get(fkey) or "").strip()
                if text and expected and text == expected:
                    text = ""
                if text:
                    if store.get(fkey) != text:
                        store[fkey] = text
                        touched = True
                else:
                    if fkey in store:
                        store.pop(fkey, None)
                        touched = True
            if touched:
                existing[plat] = store
                changed = True
    # 单本导入生成的 chapters 里 folder="root" 条目同步标题/简介
    chapters = data.get("chapters")
    if isinstance(chapters, list):
        for entry in chapters:
            if isinstance(entry, dict) and str(entry.get("folder")) == "root":
                for k in ("title", "description"):
                    if k in book and str(book.get(k) or "").strip() != before["book"][k]:
                        entry[k] = str(book.get(k) or "").strip()
    path = meta_file or (root / "manga.json")
    if not changed and path.exists():
        return path
    if versions and meta_file and before != _editable_fields(data):
        versions.keep(before)
    from .webui import _dump_meta
    _dump_meta(path, data)
    return path


# ---------------------------------------------------------------- HTTP 服务

def _check_future_publish_at(value: Any) -> str:
    """校验发布时间是将来；否则云端会“立刻”执行（用户会以为定时没生效）。

    接受 epoch 秒或网页 datetime-local 的本地时间字符串（按 UTC+8 解释）。
    """
    text = str(value or "").strip()
    if not text:
        raise ValueError("请选择发布时间")
    try:
        stamp = float(text)
    except ValueError:
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"发布时间格式不对：{text}") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
        stamp = dt.timestamp()
    if stamp < time.time() - 120:
        raise ValueError("发布时间已经过去，请选择将来的时间（否则云端会立刻发布出去）")
    return text


class WebHandler(BaseHTTPRequestHandler):
    server: "MangaServer"
    protocol_version = "HTTP/1.1"

    # ---------- 基础 ----------

    def log_message(self, fmt: str, *args: Any) -> None:
        get_logger("web").debug(fmt, *args)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _json(self, code: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _check_csrf(self) -> bool:
        token = self.headers.get("X-CSRF-Token", "")
        return bool(token) and secrets.compare_digest(token, self.server.csrf_token)

    def _check_qr_csrf(self, query: dict[str, list[str]]) -> bool:
        token = (query.get("token") or [""])[0]
        return bool(token) and secrets.compare_digest(token, self.server.csrf_token)

    # ---------- 入口 ----------

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            self._route_get(parsed)
        else:
            self._serve_static(parsed.path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            self._json(404, {"error": "not found"})
            return
        if not self._check_csrf():
            self._json(403, {"error": "CSRF token 无效，请刷新页面后重试"})
            return
        self._route_post(parsed)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-CSRF-Token")
        self.end_headers()

    # ---------- 静态 ----------

    def _serve_static(self, path: str) -> None:
        if path in ("", "/"):
            self._serve_index()
            return
        rel = path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        if WEB_DIR not in target.parents and target != WEB_DIR:
            self._json(404, {"error": "not found"})
            return
        if not target.is_file():
            self._json(404, {"error": "not found"})
            return
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix.lower() == ".html":
            # 页面里的 __CSRF_TOKEN__ / __VERSION__ 占位符要替换掉（单图速发页也走这里）
            html = target.read_text(encoding="utf-8")
            html = html.replace("__CSRF_TOKEN__", self.server.csrf_token)
            html = html.replace("__VERSION__", build_stamp())
            body = html.encode("utf-8")
        else:
            body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _serve_index(self) -> None:
        index = WEB_DIR / "index.html"
        if not index.is_file():
            self._json(500, {"error": "web/index.html 缺失"})
            return
        html = index.read_text(encoding="utf-8")
        html = html.replace("__CSRF_TOKEN__", self.server.csrf_token)
        html = html.replace("__VERSION__", build_stamp())
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    # ---------- GET API ----------

    def _route_get(self, parsed) -> None:
        path = parsed.path
        if path == "/api/state":
            payload, note = _load_payload(self.server.state.config_path)
            self._json(
                200,
                {
                    "version": build_stamp(),
                    "config": payload,
                    "cards": PLATFORM_CARDS,
                    "advanced_defaults": {k: {field: val for field, val in settings.items()
                                              if field in {"submit_attempts", "submit_retry_wait", "image_delay",
                                                           "upload_sleep", "forum_interval", "publish_attempts",
                                                           "zip_max_mb", "zip_split_uploads"}}
                                          for k, settings in DEFAULT_SETTINGS.items()},
                    "platforms": list(PLATFORM_CLASSES),
                    "running": self.server.state.running,
                    "note": note,
                },
            )
        elif path in ("/api/history", "/api/diagnostics"):
            if not self._check_csrf():
                self._json(403, {"error": "请刷新页面后再试"})
                return
            app, _ = self._single_app()
            jobs = recent(app.common.output_dir)
            if path == "/api/history":
                self._json(200, {"jobs": jobs})
                return
            body = diagnostics(build_stamp(), self.server.state.ring.tail(0)[0], jobs,
                               [k for k, cfg in app.platforms.items() if cfg.enabled])
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", "attachment; filename=diagnostics.zip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/config-profiles":
            self._api_config_profiles_get()
        elif path == "/api/single":
            self._api_single_state()
        elif path == "/api/events":
            self._handle_events(parse_qs(parsed.query))
        elif path == "/api/proxy/detect":
            from .http_client import detect_system_proxy

            url = detect_system_proxy()
            if url and any(mark in url for mark in ("@", "?", "#")):
                url = "已检测到系统代理（地址已隐藏）"
            self._json(200, {"url": url})
        elif path == "/api/ip":
            self._api_exit_ip(parse_qs(parsed.query))
        elif path == "/api/ai":
            self._json(200, {"ai": _ai_read(self._config_path())})
        elif path == "/api/dict":
            rows = _dict_load()
            self._json(200, {"rows": rows})
        elif path == "/api/qr/start":
            self._qr_start()
        elif path == "/api/qr/status":
            self._qr_status(parse_qs(parsed.query))
        elif path == "/api/browser-login/status":
            self._json(200, {"ok": True, "state": self._browser_login_snapshot()})
        elif path == "/api/pick":
            self._pick_dir((parse_qs(parsed.query).get("kind") or ["dir"])[0])
        elif path == "/api/page":
            self._api_page(parse_qs(parsed.query))
        elif path == "/api/staff":
            self._api_staff_get(parse_qs(parsed.query))
        elif path == "/api/bcover":
            self._api_bcover()
        else:
            self._json(404, {"error": f"未知接口：{path}"})

    def _handle_events(self, query: dict[str, list[str]]) -> None:
        if not self._check_qr_csrf(query):
            self._json(403, {"error": "CSRF token 无效"})
            return
        try:
            since = int((query.get("since") or ["0"])[0] or 0)
        except ValueError:
            since = 0
        ring = self.server.state.ring
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            while True:
                entries, _last = ring.tail(since)
                for entry in entries:
                    self.wfile.write(
                        f"data: {json.dumps(entry, ensure_ascii=False)}\n\n".encode("utf-8")
                    )
                    since = entry["seq"]
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                with ring.cond:
                    ring.cond.wait(timeout=15.0)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:
            pass

    def _qr_start(self) -> None:
        try:
            import qrcode  # noqa: F401
        except ImportError:
            self._json(
                200,
                {
                    "ok": False,
                    "error": "扫码登录需要 qrcode 库：pip install qrcode[pil]；"
                    "或用浏览器登录后粘贴 Cookie。",
                },
            )
            return
        try:
            session, qr_url, qrcode_key = bilibili_qr_new(build_app(self._load_payload()))
        except Exception as exc:
            self._json(200, {"ok": False, "error": f"获取二维码失败：{exc}"})
            return
        with self.server.state.qr_lock:
            self.server.state.qr_session = session
            self.server.state.qr_key = qrcode_key
        import qrcode as _qr
        from io import BytesIO

        img = _qr.make(qr_url)
        buf = BytesIO()
        img.save(buf, format="PNG")
        body = buf.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _qr_status(self, query: dict[str, list[str]]) -> None:
        with self.server.state.qr_lock:
            session = self.server.state.qr_session
            key = self.server.state.qr_key
        if session is None or not key:
            self._json(200, {"ok": False, "status": "idle", "error": "没有进行中的扫码"})
            return
        result = bilibili_qr_poll(session, key)
        self._json(200, result)

    # ---------- 浏览器登录（打开真实浏览器登录并把 Cookie 抓回来） ----------

    def _browser_login_snapshot(self) -> dict[str, Any]:
        state = self.server.state
        with state.browser_login_lock:
            data = dict(state.browser_login)
        data["cookies"] = dict(data.get("cookies") or {})
        started = float(data.get("started_at") or 0.0)
        data["elapsed"] = max(0.0, time.time() - started) if started else 0.0
        data["running"] = str(data.get("status")) in ("starting", "waiting")
        return data

    def _browser_login_update(self, **fields: Any) -> None:
        state = self.server.state
        with state.browser_login_lock:
            state.browser_login.update(fields)
            state.browser_login["updated_at"] = time.time()

    def _api_browser_login_start(self) -> None:
        from . import browser_login

        data = self._read_json()
        platform = str(data.get("platform") or "").strip().lower()
        try:
            spec = browser_login.spec_for(platform)
        except browser_login.BrowserLoginError as exc:
            self._json(400, {"error": str(exc)})
            return
        state = self.server.state
        with state.browser_login_lock:
            running = str(state.browser_login.get("status")) in ("starting", "waiting")
        if running:
            self._json(
                200,
                {
                    "ok": False,
                    "error": "已经有一个浏览器登录在等待中",
                    "state": self._browser_login_snapshot(),
                },
            )
            return
        try:
            timeout = float(data.get("timeout") or 600.0)
        except (TypeError, ValueError):
            timeout = 600.0
        state.browser_login_stop = False
        self._browser_login_update(
            status="starting",
            platform=platform,
            message=f"正在启动浏览器打开 {spec.label} 登录页…",
            cookies={},
            saved=False,
            saved_path="",
            saved_profile="",
            started_at=time.time(),
        )
        state.ring.append(
            "INFO", f"🌐 浏览器登录：正在打开 {spec.label} 登录页（{spec.url}）"
        )
        thread = threading.Thread(
            target=self._browser_login_worker,
            args=(platform, bool(data.get("save", True)), timeout),
            name=f"browser-login-{platform}",
            daemon=True,
        )
        state.browser_login_thread = thread
        thread.start()
        self._json(200, {"ok": True, "url": spec.url, "state": self._browser_login_snapshot()})

    def _api_browser_login_stop(self) -> None:
        self._read_json()
        self.server.state.browser_login_stop = True
        self._browser_login_update(message="正在取消浏览器登录…")
        self._json(200, {"ok": True, "state": self._browser_login_snapshot()})

    def _browser_login_worker(self, platform: str, save: bool, timeout: float) -> None:
        """后台线程：开浏览器 → 等登录 → 读 Cookie → 落盘。"""
        from . import browser_login

        state = self.server.state

        def on_status(message: str) -> None:
            self._browser_login_update(status="waiting", message=message)

        try:
            cookies = browser_login.grab_cookies(
                platform,
                timeout=timeout,
                should_stop=lambda: state.browser_login_stop,
                on_status=on_status,
            )
        except browser_login.BrowserLoginCancelled as exc:
            self._browser_login_update(status="cancelled", message=str(exc))
            state.ring.append("INFO", f"🌐 浏览器登录已取消：{exc}")
            return
        except browser_login.BrowserLoginError as exc:
            self._browser_login_update(status="error", message=str(exc))
            state.ring.append("ERROR", f"🌐 浏览器登录失败：{exc}")
            return
        except Exception as exc:  # noqa: BLE001 - 后台线程不能把异常吞成静默
            self._browser_login_update(status="error", message=f"浏览器登录异常：{exc}")
            state.ring.append("ERROR", f"🌐 浏览器登录异常：{exc}")
            return

        saved_path = ""
        synced_profile = ""
        if save:
            try:
                saved_path = str(update_platform_cookies(self._config_path(), platform, cookies))
            except Exception as exc:  # noqa: BLE001
                self._browser_login_update(
                    status="ok",
                    cookies=cookies,
                    saved=False,
                    message=f"已拿到 Cookie，但写入 config.yaml 失败：{exc}（可在页面上点「保存配置」）",
                )
                state.ring.append("ERROR", f"🌐 浏览器登录：写入 config.yaml 失败：{exc}")
                return
            # 预设也要跟着更新：否则切走再切回来又变回旧账号（贴吧发错号的根源之一）
            try:
                synced_profile = sync_cookies_into_active_profile(
                    config_profiles_path(self._config_path()), platform, cookies
                )
            except Exception as exc:  # noqa: BLE001
                state.ring.append("ERROR", f"🌐 浏览器登录：同步配置预设失败：{exc}")
        label = browser_login.spec_for(platform).label
        names = "、".join(sorted(cookies)) or "（空）"
        message = f"已获取 {label} 的 Cookie：{names}"
        if saved_path:
            message += "，并已保存到 config.yaml"
        if synced_profile:
            message += f"，同时更新配置预设「{synced_profile}」"
        self._browser_login_update(
            status="ok",
            cookies=cookies,
            saved=bool(saved_path),
            saved_path=saved_path,
            saved_profile=synced_profile,
            message=message,
        )
        state.ring.append("INFO", f"🌐 {message}")

    def _api_page(self, query: dict[str, list[str]]) -> None:
        """返回某章节的页图。name（文件名）优先于 index——URL 按文件而不是按页号，
        前端纯前端排序后同一文件 URL 不变，浏览器缓存天然命中；max<=0/缺省 → 原图直发。"""
        try:
            comic_dir = (query.get("dir") or [""])[0]
            chapter_key = (query.get("chapter") or [""])[0]
            page_name = (query.get("name") or [""])[0]
            index = int((query.get("index") or ["0"])[0])
            raw_max = (query.get("max") or [""])[0]
            max_px = int(raw_max) if str(raw_max).strip() else 0
        except ValueError:
            self._json(400, {"error": "参数错误"})
            return
        if not comic_dir or not chapter_key:
            self._json(400, {"error": "缺少参数"})
            return
        try:
            chapters = load_chapters(comic_dir, strict=False)
        except Exception as exc:
            self._json(404, {"error": str(exc)})
            return
        chapter = next((c for c in chapters if c.key == chapter_key), None)
        if chapter is None:
            self._json(404, {"error": "页面不存在"})
            return
        if page_name:
            path = next((p for p in chapter.pages if p.name == page_name), None)
            if path is None:
                self._json(404, {"error": f"页面不存在：{page_name}"})
                return
        else:
            if index < 0 or index >= len(chapter.pages):
                self._json(404, {"error": "页面不存在"})
                return
            path = chapter.pages[index]

        if max_px <= 0:
            # 原图直发：流式写回，不整读进内存、不做任何压缩
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            size = path.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            try:
                with open(path, "rb") as fh:
                    shutil.copyfileobj(fh, self.wfile, 256 * 1024)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        from io import BytesIO

        from PIL import Image

        max_px = min(720, max(120, max_px))
        try:
            with Image.open(path) as img:
                img.thumbnail((max_px, max_px))
                buf = BytesIO()
                img.convert("RGB").save(buf, "JPEG", quality=80)
        except Exception as exc:
            self._json(500, {"error": f"读取图片失败：{exc}"})
            return
        body = buf.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=300")
        self.end_headers()
        self.wfile.write(body)

    def _pick_dir(self, kind: str = "dir") -> None:
        """kind=dir → 弹目录框；kind=file → 弹文件框（压缩包/图片）并直接导入。"""
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            if kind == "file":
                path = filedialog.askopenfilename(
                    title="选择漫画压缩包/图片/文件夹内容（ZIP / CBZ / 7Z / RAR / 图片）",
                    filetypes=[
                        ("压缩包 / 图片", "*.zip *.cbz *.7z *.rar *.jpg *.jpeg *.png *.gif *.webp"),
                        ("压缩包", "*.zip *.cbz *.7z *.rar"),
                        ("图片", "*.jpg *.jpeg *.png *.gif *.webp"),
                        ("所有文件", "*.*"),
                    ],
                )
            else:
                path = filedialog.askdirectory(
                    title="选择漫画文件夹（子目录=各话，或直接放图片）"
                )
            root.destroy()
        except Exception as exc:
            self._json(200, {"ok": False, "error": f"无法弹出选择框：{exc}"})
            return
        if not path:
            self._json(200, {"ok": False, "picked": ""})
            return
        path = str(Path(path).resolve())
        if kind == "file":
            suffix = Path(path).suffix.lower()
            try:
                if suffix in ARCHIVE_EXTS:
                    comic = _import_archive_path(path)
                elif suffix in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
                    comic = _import_single_image(path)
                else:
                    self._json(200, {"ok": False, "error": "请选择 ZIP / CBZ / 7Z / RAR 压缩包或图片"})
                    return
            except Exception as exc:
                self._json(200, {"ok": False, "error": f"导入失败：{exc}"})
                return
            self._json(200, {"ok": True, "dir": str(comic)})
            return
        self._json(200, {"ok": True, "picked": path})

    # ---------- POST API ----------

    def _route_post(self, parsed) -> None:
        path = parsed.path
        if path == "/api/config":
            self._api_config()
        elif path == "/api/config-profiles":
            self._api_config_profiles()
        elif path == "/api/retry-single":
            self._api_retry_single()
        elif path in ("/api/single", "/api/single-review"):
            self._api_single_publish(review_only=path == "/api/single-review")
        elif path == "/api/ip":
            data = self._read_json()
            self._api_exit_ip({"platform": [data.get("platform")]}, data.get("config"))
        elif path == "/api/check":
            self._api_check()
        elif path == "/api/accounts":
            self._api_accounts()
        elif path == "/api/plan":
            self._api_plan()
        elif path == "/api/preview":
            self._api_preview()
        elif path == "/api/preflight":
            self._api_review()
        elif path == "/api/publish":
            self._api_publish()
        elif path == "/api/load":
            self._api_load()
        elif path == "/api/meta":
            self._api_meta()
        elif path == "/api/compose":
            self._api_compose()
        elif path == "/api/romaji":
            self._api_romaji()
        elif path == "/api/ai":
            self._api_ai_save()
        elif path == "/api/ai/test":
            self._api_ai_test()
        elif path == "/api/dict":
            self._api_dict_save()
        elif path == "/api/import-path":
            self._api_import_path()
        elif path == "/api/import":
            self._api_import()
        elif path == "/api/staff":
            self._api_staff_save()
        elif path == "/api/staff/render":
            self._api_staff_render()
        elif path == "/api/tail":
            self._api_tail_add()
        elif path == "/api/bcover":
            self._api_bcover()
        elif path == "/api/bilibili/staff-search":
            data = self._read_json()
            keyword = data.get("keyword")
            try:
                from .http_client import resolve_proxy_candidates
                app = build_app(data.get("config") or self._load_payload())
                bili = app.platforms["bilibili"]
                routes = resolve_proxy_candidates(bili.settings, app.common)
                users = search_users(keyword, bili.cookies, routes)
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception:
                self._json(502, {"error": "B 站搜索暂不可用，请检查 B 站登录状态或直接填写 UID"})
            else:
                self._json(200, {"users": users})
        elif path == "/api/bilibili/lists":
            self._api_bilibili_lists()
        elif path == "/api/bilibili/list-create":
            self._api_bilibili_list_create()
        elif path == "/api/browser-login/start":
            self._api_browser_login_start()
        elif path == "/api/browser-login/stop":
            self._api_browser_login_stop()
        elif path == "/api/apply":
            self._api_apply_edits()
        elif path == "/api/remote-schedule":
            self._api_remote_schedule()
        elif path == "/api/remote-jobs":
            self._api_remote_jobs()
        elif path == "/api/remote-job":
            self._api_remote_job()
        else:
            self._json(404, {"error": f"未知接口：{path}"})

    # ---------- 云端定时发布（代理到 remote_scheduler） ----------

    def _cloud_opts(self, data: dict[str, Any]) -> tuple[str, str]:
        server = str(data.get("server") or "").strip()
        token = str(data.get("token") or "").strip()
        if not server:
            raise ValueError("缺少云端服务器地址 server")
        if not token:
            raise ValueError("缺少云端 token")
        return server, token

    def _preflight_error(self, app: AppConfig, names: list[str], *, single=False, summary=None) -> Optional[dict]:
        for name in names:
            if name not in PLATFORM_CLASSES or name not in app.platforms:
                raise ValueError(f"未知平台：{name}")
            app.platforms[name].enabled = True
        failures = Runner(app).preflight(names, summary=summary, single=single)
        if not failures:
            return None
        return {"error": "发布前检查未通过，本次未发布。请修改账号或网络设置后再试。",
                "preflight": [{"platform": r.platform, "message": r.message} for r in failures]}

    def _api_review(self):
        try:
            data, files = self._read_publish_request()
            folder = str(data.get("dir") or "").strip()
            if not folder:
                raise ValueError("请先加载漫画")
            names = list(dict.fromkeys(data.get("platforms") or []))
            only = data.get("chapters") or None
            app = self._app_from(data)
            checks = []
            problem = self._preflight_error(app, names, summary=checks)
            if problem:
                self._json(409, problem)
                return
            chapters = load_chapters(folder, only_chapters=only)
            report = review(app, names, chapters, checks, edits=data.get("edits"), uploads=files)
            report["issues"] = validate_schedule_content(folder, names, only)
            report["stale"] = _cookie_diff(data["config"], self._load_payload())
            report["accounts"] = Runner(app).accounts(names)
            self._json(200, report)
        except Exception as exc:
            self._json(400, {"error": str(exc)})

    def _api_remote_schedule(self) -> None:
        data = self._read_json()
        try:
            server, token = self._cloud_opts(data)
            comic_dir = str(data.get("dir") or "").strip()
            if not comic_dir:
                raise ValueError("缺少漫画目录 dir")
            platforms = [str(p).strip() for p in (data.get("platforms") or []) if str(p).strip()]
            if not platforms:
                raise ValueError("请至少选择一个平台")
            chapters = [str(c).strip() for c in (data.get("chapters") or []) if str(c).strip()] or None
            publish_at = _check_future_publish_at(data.get("publish_at"))
            problems = validate_schedule_content(comic_dir, platforms, chapters)
            if problems:
                raise ValueError("内容不完整，无法创建定时任务：" + "；".join(problems))
            probe_app = build_app(data.get("config") or {})
            problem = None if data.get("dry_run") else self._preflight_error(probe_app, platforms)
            if problem:
                self._json(409, problem)
                return
            # 记下“这个任务会用哪个账号”：打包的是此刻页面里的 Cookie，
            # 之后再改账号也不会影响已排队的任务，所以要留个快照给用户核对。
            stale_note = _stale_account_warning(
                self.server.state, data.get("config") or {}, platforms
            )
            if stale_note:
                self.server.state.ring.append("WARN", stale_note)
            account_snapshot: dict[str, str] = {}
            try:
                for name in platforms:  # 与云端执行时一致：任务点名的平台强制启用
                    if name in probe_app.platforms:
                        probe_app.platforms[name].enabled = True
                account_snapshot = Runner(probe_app).accounts(platforms)
            except Exception as exc:
                self.server.state.ring.append("WARN", f"云端定时任务账号探测失败：{exc}")
            if data.get("accounts") and account_snapshot != data["accounts"]:
                raise ValueError("定时任务账号与确认时不一致，请重新检查")
            chapters_to_send = load_chapters(comic_dir, only_chapters=chapters)
            report = review(probe_app, platforms, chapters_to_send, [])
            if data.get("marker") and report["marker"] != data["marker"]:
                raise ValueError("定时任务内容已经变化，请重新确认")
            signatures = report["signatures"]
            warnings = previous(recent(probe_app.common.output_dir), chapters_to_send, platforms, signatures)
            if warnings and not data.get("allow_duplicate"):
                self._json(409, {"error": "已有相同图片记录：" + "、".join(warnings[:8]), "duplicate": True})
                return
            job = schedule_job(
                server=server,
                token=token,
                comic_dir=comic_dir,
                config_payload=data.get("config") or {},
                platforms=platforms,
                publish_at=publish_at,
                chapters=chapters,
                title=str(data.get("title") or "").strip(),
                dry_run=bool(data.get("dry_run")),
                accounts=account_snapshot,
            )
        except Exception as exc:
            self.server.state.ring.append("ERROR", f"云端定时提交失败：{exc}")
            self._json(400, {"error": f"提交失败：{exc}"})
            return
        acc_text = "；".join(
            f"{PLATFORM_CLASSES[k].display_name if k in PLATFORM_CLASSES else k}={v}"
            for k, v in (job.get("accounts") or {}).items()
        )
        self.server.state.ring.append(
            "INFO",
            f"云端定时任务已创建：{job['id']}（{job.get('publish_at_text')}）"
            + (f"，使用账号：{acc_text}" if acc_text else ""),
        )
        self._json(200, {"ok": True, "job": job})

    def _api_remote_jobs(self) -> None:
        data = self._read_json()
        try:
            server, token = self._cloud_opts(data)
            result = _json_request(server, token, "GET", "/api/jobs", timeout=30)
        except Exception as exc:
            self._json(200, {"ok": False, "error": str(exc), "jobs": []})
            return
        self._json(200, {"ok": True, "jobs": result.get("jobs") or []})

    def _api_remote_job(self) -> None:
        data = self._read_json()
        try:
            server, token = self._cloud_opts(data)
            job_id = str(data.get("id") or "").strip()
            action = str(data.get("action") or "detail").strip()
            if not job_id:
                raise ValueError("缺少任务 id")
            if action == "cancel":
                result = _json_request(server, token, "POST", f"/api/jobs/{job_id}/cancel", timeout=60)
            elif action == "retry":
                result = retry_job(server, token, job_id)
            elif action == "delete":
                _json_request(server, token, "DELETE", f"/api/jobs/{job_id}", timeout=60)
                self._json(200, {"ok": True})
                return
            else:
                result = _json_request(server, token, "GET", f"/api/jobs/{job_id}", timeout=60)
        except Exception as exc:
            self._json(200, {"ok": False, "error": str(exc)})
            return
        self._json(200, {"ok": True, "job": result.get("job")})

    def _load_payload(self) -> dict[str, Any]:
        """读磁盘 config.yaml 的前端载荷（用于和页面配置比对）。"""
        payload, _ = _load_payload(self.server.state.config_path)
        return payload

    def _config_path(self) -> Path:
        explicit = self.server.state.config_path
        if explicit:
            try:
                return load_config(explicit).path or Path(explicit)
            except ConfigError:
                return Path(explicit)
        # 未指定路径时，按「启动目录 → 项目根目录」找已有配置；
        # 都找不到则落在启动目录，由 save_config 新建
        for root in (Path.cwd(), Path(__file__).resolve().parent.parent):
            for name in ("config.yaml", "config.yml", "config.json"):
                candidate = root / name
                if candidate.is_file():
                    return candidate
        return Path.cwd() / "config.yaml"

    def _api_config(self) -> None:
        data = self._read_json()
        payload = data.get("config")
        if not isinstance(payload, dict) or not payload:
            self._json(400, {"error": "空请求体"})
            return
        try:
            result = save_config_with_profile(
                self._config_path(),
                config_profiles_path(self._config_path()),
                payload,
            )
        except Exception as exc:
            self.server.state.ring.append(
                "ERROR",
                f"保存配置失败：{exc}",
            )
            self._json(500, {"error": f"保存失败：{exc}"})
            return
        profile = result.get("profile") or ""
        message = f"已保存配置：{result.get('path')}"
        if profile:
            message += f"（同时更新配置预设「{profile}」）"
        self.server.state.ring.append("INFO", message)
        self._json(
            200,
            {"ok": True, "path": result.get("path"), "profile": profile},
        )

    # ---------- 单图速发（贴吧 / B站动态 / 小黑盒） ----------

    def _single_app(self):
        """按磁盘 config.yaml 构建发布用的 AppConfig（单图速发不改页面状态）。"""
        from .webui import build_app

        payload, _ = _load_payload(self.server.state.config_path)
        return build_app(payload), payload

    def _api_single_state(self) -> None:
        """单图速发：哪些平台可用 + 默认文案（前端据此置灰/预填）。"""
        from .single import SINGLE_LABELS, SINGLE_PLATFORMS, platform_ready

        try:
            app, _ = self._single_app()
        except Exception as exc:  # noqa: BLE001
            self._json(200, {"ok": False, "error": f"读取配置失败：{exc}", "platforms": []})
            return
        rows = []
        for key in SINGLE_PLATFORMS:
            ok, reason = platform_ready(app, key)
            cfg = app.platforms.get(key)
            target = ""
            if cfg is not None:
                if key == "tieba":
                    target = str(cfg.get("forum") or "")
                elif key == "xiaoheihe":
                    target = str(cfg.get("topic_ids") or "")
                elif key == "bilibili":
                    target = "图文动态"
            rows.append(
                {
                    "key": key,
                    "label": SINGLE_LABELS.get(key, key),
                    "enabled": bool(cfg and cfg.enabled),
                    "ok": ok,
                    "reason": reason,
                    "target": target,
                }
            )
        self._json(200, {"ok": True, "platforms": rows})

    def _api_retry_single(self):
        from .single import SINGLE_PLATFORMS, SinglePost, publish_single
        state = self.server.state
        data = self._read_json()
        with state.publish_lock:
            if state.running:
                self._json(409, {"error": "已有任务正在运行"})
                return
            state.running = True
        try:
            app = self._app_from(data)
            name = data.get("platform")
            job = next((j for j in recent(app.common.output_dir)
                        if j["id"] == data.get("id") and j.get("single")), None)
            if not job or name not in SINGLE_PLATFORMS:
                raise ValueError("未找到速发任务")
            row = next((r for r in job["rows"] if r["platform"] == name), None)
            if not row or row["status"] not in ("failed", "pending"):
                raise ValueError("该项不允许自动重试")
            folder = Path(job["source"]).resolve()
            root = (self._config_path().parent / "output" / "single").resolve()
            if folder.parent != root or not folder.is_dir():
                raise ValueError("原始速发目录已移动或删除")
            images = sorted(folder.glob("image-*"))
            if not images or any(p.is_symlink() for p in images):
                raise ValueError("速发原图不可用")
            info = json.loads((folder / "post.json").read_text(encoding="utf-8"))
            post = SinglePost(image=images[0], images=images, **info)
            problem = self._preflight_error(app, [name], single=True)
            if not problem:
                results = publish_single(app, post, [name], workdir=folder, record=True,
                                         expected_signature=row["signature"])
        except FileExistsError as exc:
            problem = {"error": str(exc) + " 请先检查最新的速发记录。"}
        except Exception as exc:
            problem = {"error": str(exc)}
        finally:
            with state.publish_lock:
                state.running = False
        if problem:
            self._json(409, problem)
        else:
            self._json(200, {"ok": True, "status": results[0].status})

    def _api_single_publish(self, *, review_only=False) -> None:
        """单图速发：multipart（payload + image）→ 依次发到勾选的平台。"""
        from .single import (
            MAX_IMAGES,
            SINGLE_PLATFORMS,
            SinglePost,
            DuplicateSubmission,
            publish_single,
        )

        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            self._json(400, {"error": "请用 multipart/form-data 提交（含图片）"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 512 * 1024 * 1024:
            self._json(400, {"error": "请求体大小异常"})
            return
        boundary_match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type)
        if not boundary_match:
            self._json(400, {"error": "缺少 multipart boundary"})
            return
        boundary = boundary_match.group(1) or boundary_match.group(2)
        try:
            fields, files = _split_multipart(self.rfile.read(length), boundary)
        except Exception as exc:  # noqa: BLE001
            self._json(400, {"error": f"解析上传内容失败：{exc}"})
            return
        try:
            data = json.loads(fields.get("payload") or "{}")
        except ValueError:
            self._json(400, {"error": "payload 不是合法 JSON"})
            return
        if not isinstance(data, dict):
            self._json(400, {"error": "payload 格式不对"})
            return
        if not files:
            self._json(400, {"error": "没有收到图片"})
            return
        if len(files) > MAX_IMAGES:
            self._json(400, {"error": f"一次最多 {MAX_IMAGES} 张图（B站动态单条上限），当前 {len(files)} 张"})
            return
        platforms = list(dict.fromkeys(str(p) for p in (data.get("platforms") or []) if str(p) in SINGLE_PLATFORMS))
        if not platforms:
            self._json(400, {"error": "请至少选择一个平台"})
            return

        heybox_cookie = str(data.get("heybox_cookie") or "").strip() if "xiaoheihe" in platforms else ""
        if heybox_cookie and ("=" not in heybox_cookie or re.search(r"[\r\n\x00]", heybox_cookie)):
            self._json(400, {"error": "请粘贴小黑盒请求头中完整的单行 Cookie"})
            return

        try:
            app, _ = self._single_app()
            if heybox_cookie:
                app.platforms["xiaoheihe"].cookies = {"cookie": heybox_cookie}
            checks = []
            problem = self._preflight_error(app, platforms, single=True, summary=checks)
            if problem:
                self._json(409, problem)
                return
        except Exception as exc:
            self._json(400, {"error": f"发布前检查失败：{exc}"})
            return
        stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(4)
        workdir = Path(self._config_path()).parent / "output" / "single" / stamp
        workdir.mkdir(parents=True, exist_ok=True)
        image_paths: list[Path] = []
        for index, (filename, blob) in enumerate(files, 1):
            suffix = Path(str(filename or "")).suffix.lower()
            if suffix not in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"):
                suffix = ".jpg"
            # 顺序就是前端的排列顺序（multipart part 顺序）
            path = workdir / f"image-{index:02d}{suffix}"
            path.write_bytes(blob)
            image_paths.append(path)

        post = SinglePost(
            image=image_paths[0],
            images=image_paths,
            url=str(data.get("url") or ""),
            author=str(data.get("author") or ""),
            translator=str(data.get("translator") or ""),
            typesetter=str(data.get("typesetter") or ""),
            proofreader=str(data.get("proofreader") or ""),
            title=str(data.get("title") or ""),
            caption=str(data.get("caption") or ""),
            note=str(data.get("note") or ""),
        )
        review_only = review_only or bool(data.get("review_only"))
        if review_only or data.get("marker"):
            from .single import build_chapter
            try:
                chapter = build_chapter(post, platforms, workdir=workdir)
                report = review(app, platforms, [chapter], checks, single=True)
                if review_only:
                    self._json(200, report)
                    return
                if data["marker"] != report["marker"] or data.get("checks") != checks:
                    raise ValueError("图片或账号检查结果发生变化，请重新确认")
            except Exception as exc:
                shutil.rmtree(workdir, ignore_errors=True)
                self._json(409, {"error": str(exc)})
                return
            finally:
                if review_only:
                    shutil.rmtree(workdir, ignore_errors=True)
        state = self.server.state
        with state.publish_lock:
            if state.running:
                shutil.rmtree(workdir, ignore_errors=True)
                self._json(409, {"error": "已有发布任务在运行，请等它结束"})
                return
            state.running = True
        try:
            for key in platforms:
                state.ring.append(
                    "INFO",
                    f"单图速发：开始发布到 {key}（{len(image_paths)} 张图，"
                    f"{image_paths[0].name}…）",
                )
            results = publish_single(
                app,
                post,
                platforms,
                workdir=workdir, record=True, allow_duplicate=data.get("allow_duplicate") is True,
                progress=lambda key, msg: state.ring.append("INFO", msg),
            )
        except DuplicateSubmission as exc:
            shutil.rmtree(workdir, ignore_errors=True)
            failure = (409, {"error": str(exc), "duplicate": True})
        except Exception as exc:  # noqa: BLE001
            state.ring.append("ERROR", f"单图速发失败：{exc}")
            failure = (500, {"error": f"发布失败：{exc}"})
        else:
            failure = None
        finally:
            with state.publish_lock:
                state.running = False
        if failure:
            self._json(*failure)
            return

        rows = []
        for result in results:
            rows.append(
                {
                    "platform": result.platform,
                    "status": result.status,
                    "url": result.url or "",
                    "urls": list((result.details or {}).get("urls") or []),
                    "draft": bool(result.details.get("draft")),
                    "message": result.message or "",
                }
            )
            mark = {"ok": "✓", "partial": "待核实"}.get(result.status, "✗")
            state.ring.append(
                "INFO",
                f"单图速发 {mark} {result.platform}：{result.message or result.status}"
                + (f" {result.url}" if result.url else ""),
            )
        self._json(200, {"ok": True, "results": rows, "skipped": []})

    def _api_config_profiles_get(self) -> None:
        """列出配置预设（只含名称/时间，不含 Cookie 等敏感内容）。"""
        profiles_path = config_profiles_path(self._config_path())
        try:
            data = load_config_profiles(profiles_path)
        except Exception as exc:
            self._json(500, {"error": f"读取配置预设失败：{exc}"})
            return
        rows = []
        for name, entry in data["profiles"].items():
            if not isinstance(entry, dict):
                continue
            rows.append(
                {
                    "name": name,
                    "updated_at": str(entry.get("updated_at") or ""),
                }
            )
        self._json(200, {"active": data["active"], "profiles": rows})

    def _api_config_profiles(self) -> None:
        """配置预设：save / apply / preview / switch / rename / delete。"""
        data = self._read_json()
        action = str(data.get("action") or "")
        profiles_path = config_profiles_path(self._config_path())
        try:
            if action == "save":
                name = normalize_profile_name(data.get("name"))
                created, _ = save_profile_config(
                    profiles_path, name, data.get("config")
                )
                # apply：保存预设的同时把它写进 config.yaml 并设为当前。
                # 否则保存完页面还是“没保存过”的状态，切走一次就被旧快照盖回去。
                applied = bool(data.get("apply"))
                payload = None
                if applied:
                    payload = data.get("config") if isinstance(data.get("config"), dict) else {}
                    try:
                        save_config(self._config_path(), payload)
                        set_active_profile(profiles_path, name)
                    except Exception as exc:  # noqa: BLE001
                        self.server.state.ring.append(
                            "ERROR", f"配置预设已保存，但写入 config.yaml 失败：{exc}"
                        )
                        self._json(
                            200,
                            {
                                "ok": True,
                                "created": created,
                                "applied": False,
                                "warning": f"预设已保存，但写入 config.yaml 失败：{exc}",
                            },
                        )
                        return
                self.server.state.ring.append(
                    "INFO",
                    f"已保存配置预设：{name}"
                    + ("（新建）" if created else "（覆盖）")
                    + ("，并已设为当前" if applied else ""),
                )
                self._json(
                    200,
                    {
                        "ok": True,
                        "created": created,
                        "applied": applied,
                        "active": name if applied else None,
                        "config": payload,
                    },
                )
                return
            if action == "preview":
                preview = preview_profile_config(
                    profiles_path, self._config_path(), data.get("name")
                )
                self._json(
                    200,
                    {
                        "ok": True,
                        "changes": preview["sets"],
                        "clears": preview["clears"],
                        "drops": preview["drops"],
                    },
                )
                return
            if action == "switch":
                name = normalize_profile_name(data.get("name"))
                payload = switch_profile_config(
                    profiles_path, self._config_path(), name
                )
                self.server.state.ring.append("INFO", f"已切换到配置预设：{name}")
                self._json(
                    200, {"ok": True, "active": name, "config": payload}
                )
                return
            if action == "rename":
                result = rename_profile_config(
                    profiles_path, data.get("old"), data.get("new")
                )
                old = normalize_profile_name(data.get("old"))
                new = normalize_profile_name(data.get("new"))
                self.server.state.ring.append(
                    "INFO", f"配置预设已重命名：{old} → {new}"
                )
                self._json(200, {"ok": True, "active": result["active"]})
                return
            if action == "delete":
                name = normalize_profile_name(data.get("name"))
                deleted = delete_profile_config(profiles_path, name)
                if not deleted:
                    self._json(400, {"error": f"找不到配置：{name}"})
                    return
                self.server.state.ring.append("INFO", f"已删除配置预设：{name}")
                self._json(200, {"ok": True, "deleted": name})
                return
            self._json(400, {"error": f"未知操作：{action}"})
        except ConfigError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            self.server.state.ring.append("ERROR", f"配置预设操作失败：{exc}")
            self._json(500, {"error": f"操作失败：{exc}"})

    def _api_exit_ip(self, query: dict[str, list[str]], config=None) -> None:
        """查某个平台实际走代理后的出口 IP / 地区（用来确认 e-hentai 节点）。"""
        from .http_client import BLOCKED_UPLOAD_COUNTRIES, lookup_exit_ip

        from .http_client import HttpClient, resolve_proxy_candidates, OVERSEAS_PLATFORMS

        key = str((query.get("platform") or ["ehentai"])[0] or "ehentai").strip().lower()
        try:
            app = build_app(config or self._load_payload())
            if key not in PLATFORM_CLASSES:
                raise ValueError("未知平台")
            routes = resolve_proxy_candidates(app.platforms[key].settings, app.common,
                                              prefer_direct=key not in OVERSEAS_PLATFORMS)
            # IP 查询服务不应接收任何发布账号的 Cookie。
            client = HttpClient(proxy_candidates=routes, retries=0)
        except Exception as exc:
            self._json(400, {"ok": False, "error": f"平台不可用：{exc}"})
            return
        try:
            ip, country = lookup_exit_ip(client)
        except Exception as exc:  # noqa: BLE001
            self._json(
                200,
                {
                    "ok": False,
                    "error": f"检测失败（连不上 IP 查询服务，或代理不通）：{exc}",
                },
            )
            return
        finally:
            client.close()
        note = BLOCKED_UPLOAD_COUNTRIES.get(country or "", "") if key == "ehentai" else ""
        self._json(
            200,
            {
                "ok": True,
                "platform": key,
                "ip": ip,
                "country": country,
                "note": note,
                "blocked": bool(note),
                "proxy": client.active_proxy_label,
            },
        )

    def _app_from(self, payload: dict[str, Any]) -> AppConfig:
        try:
            return build_app(payload.get("config") or {})
        except Exception as exc:
            raise ConfigError(f"配置解析失败：{exc}") from exc

    def _api_accounts(self) -> None:
        """探测当前配置下各平台会用哪个账号（发布/定时前给用户核对）。"""
        data = self._read_json()
        try:
            app = self._app_from(data)
        except ConfigError as exc:
            self._json(400, {"error": str(exc)})
            return
        names = [str(n) for n in (data.get("platforms") or [])] or None
        runner = Runner(app)
        try:
            accounts = runner.accounts(names)
        except Exception as exc:
            self._json(200, {"ok": False, "error": f"账号探测失败：{exc}", "accounts": {}})
            return
        # 顺带告诉前端：页面里的 Cookie 和磁盘 config.yaml 是否对不上
        self._json(
            200,
            {
                "ok": True,
                "accounts": accounts,
                "stale": _cookie_diff(data.get("config") or {}, self._load_payload()),
            },
        )

    def _api_check(self) -> None:
        data = self._read_json()
        try:
            app = self._app_from(data)
        except ConfigError as exc:
            self._json(400, {"error": str(exc)})
            return
        names = [str(n) for n in (data.get("platforms") or [])] or None
        runner = Runner(app)
        try:
            results = runner.check(names)
        except Exception as exc:
            self._json(500, {"error": f"检查失败：{exc}"})
            return
        for r in results:
            mark = "✓" if r.ok else "✗"
            self.server.state.ring.append("INFO", f"{mark} {r.platform}: {r.message}")
        self._json(200, {"results": [{"platform": r.platform, "ok": r.ok, "message": r.message} for r in results]})

    def _api_plan(self) -> None:
        data = self._read_json()
        comic_dir = str(data.get("dir") or "").strip()
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        try:
            app = self._app_from(data)
        except ConfigError as exc:
            self._json(400, {"error": str(exc)})
            return
        names = [str(n) for n in (data.get("platforms") or [])] or None
        only = [str(c) for c in (data.get("chapters") or [])] or None
        runner = Runner(app)
        try:
            plan = runner.build_plan(comic_dir, names=names, only_chapters=only)
        except Exception as exc:
            self._json(500, {"error": f"生成计划失败：{exc}"})
            return
        text = _format_plan_text(plan)
        self._json(200, {"text": text})

    def _api_preview(self) -> None:
        data = self._read_json()
        comic_dir = str(data.get("dir") or "").strip()
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        try:
            app = self._app_from(data)
        except ConfigError as exc:
            self._json(400, {"error": str(exc)})
            return
        names = [str(n) for n in (data.get("platforms") or [])] or None
        only = [str(c) for c in (data.get("chapters") or [])] or None
        runner = Runner(app)
        try:
            preview = runner.build_full_preview(comic_dir, names=names, only_chapters=only)
        except Exception as exc:
            self._json(500, {"error": f"全文预览失败：{exc}"})
            return
        self._json(200, {"text": format_full_preview(preview), "chapters": _preview_struct(preview)})

    def _read_publish_request(self) -> tuple[dict[str, Any], dict[str, bytes]]:
        """发布/应用请求体：纯 JSON（无页面改动）或 multipart（payload + 新页图 blob）。

        multipart 里 payload 字段是 JSON：{dir, config?, chapters?, edits}；
        其余带 filename 的 part 都是待物化的新页图，filename 即清单里的 upload 引用。
        """
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            return self._read_json(), {}
        boundary_match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type)
        if not boundary_match:
            raise ValueError("缺少 multipart boundary")
        boundary = boundary_match.group(1) or boundary_match.group(2)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 512 * 1024 * 1024:
            raise ValueError("请求体大小异常")
        fields, files = _split_multipart(self.rfile.read(length), boundary)
        data = json.loads(fields.get("payload") or "{}")
        if not isinstance(data, dict):
            raise ValueError("payload 不是合法 JSON")
        return data, {name: content for name, content in files}

    def _api_publish(self) -> None:
        try:
            data, upload_files = self._read_publish_request()
        except Exception as exc:
            self._json(400, {"error": f"发布请求解析失败：{exc}"})
            return
        comic_dir = str(data.get("dir") or "").strip()
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        state = self.server.state
        with state.publish_lock:
            if state.running:
                self._json(409, {"error": "已有发布任务在运行，请等待完成"})
                return
            state.running = True
        try:
            app = self._app_from(data)
            names = [k for k, v in data["config"]["platforms"].items()
                     if v.get("enabled") and k in PLATFORM_CLASSES]
            problem = self._preflight_error(app, names)
            if not problem and data.get("accounts") and Runner(app).accounts(names) != data["accounts"]:
                raise ValueError("发布账号与确认时不一致，请重新检查")
        except Exception as exc:
            with state.publish_lock:
                state.running = False
            self._json(400, {"error": f"发布前检查失败：{exc}"})
            return
        if problem:
            with state.publish_lock:
                state.running = False
            self._json(409, problem)
            return
        # 页面编辑的真值在前端：发布前按清单把增/删/改/排序一次性落盘
        try:
            if data.get("marker"):
                pending = load_chapters(comic_dir, only_chapters=data.get("chapters") or None)
                report = review(app, names, pending, [], edits=data.get("edits"), uploads=upload_files)
                if report["marker"] != data["marker"]:
                    raise ValueError("内容已经变化，请重新预检")
            _materialize_edits(comic_dir, data.get("edits"), upload_files)
        except Exception as exc:
            with state.publish_lock:
                state.running = False
            self._json(400, {"error": f"落盘页面改动失败：{exc}"})
            return
        only = [str(c) for c in (data.get("chapters") or [])] or None
        try:
            chapters = load_chapters(comic_dir, only_chapters=only)
            runner = Runner(app)
            if not data.get("marker"):
                runner.validate_targets(chapters, names)
            content_issues = [] if data.get("retry_id") else validate_schedule_content(comic_dir, names, only)
            signatures = report["signatures"] if data.get("marker") else inspect_chapters(chapters)
            jobs = recent(app.common.output_dir)
            retry_id = data.get("retry_id")
            resume_comments = None
            if retry_id:
                original = next((j for j in jobs if j["id"] == retry_id), None)
                if not original or original.get("source") != str(Path(comic_dir).resolve()) or len(names) != 1 or not only or len(only) != 1:
                    raise ValueError("未找到对应的单项重试记录")
                row = next((r for r in original["rows"] if r["platform"] == names[0]
                            and r["chapter"] == only[0]), None)
                if row and names[0] == "xiaoheihe" and row["status"] == "partial":
                    resume_comments = row.get("resume_comments")
                if not row or (not resume_comments and row["status"] not in ("failed", "pending")) or (
                    row["signature"] != signatures.get(only[0])
                ):
                    raise ValueError("任务状态或图片已变化，请加载原目录核对")
            warnings = previous(jobs, chapters, names, signatures)
            if retry_id:
                later = jobs[:jobs.index(original)]
                if previous(later, chapters, names, signatures):
                    raise ValueError("已有后续投稿记录，请查看最新一条，避免重复提交")
            problem = None
            if content_issues and not data.get("allow_incomplete"):
                problem = {"error": "请核对发布内容：" + "；".join(content_issues[:5]), "incomplete": True}
            elif warnings and not resume_comments and not data.get("allow_duplicate"):
                problem = {"error": "相同图片已有投稿或待核实记录，请先核对：" + "、".join(warnings[:8]),
                           "duplicate": True}
        except Exception as exc:
            problem = {"error": str(exc), "duplicate": False}
        if problem:
            with state.publish_lock:
                state.running = False
            self._json(409, dict(problem, applied=bool(data.get("edits"))))
            return
        state.ring.append("INFO", f"开始发布到：{', '.join(names)}（章节 {only or '全部'}）")
        skipped = _filled_but_disabled(data.get("config") or {}, names)
        if skipped:
            state.ring.append(
                "WARN",
                "以下平台已填 Cookie 但「启用此平台」是关的，本次不会发布："
                + "、".join(skipped)
                + "（展开平台卡片打开开关后再发）",
            )
        stale = _stale_account_warning(state, data.get("config") or {}, names)
        if stale:
            state.ring.append("WARN", stale)

        def worker() -> None:
            try:
                runner = Runner(app)
                results = runner.run_publish(
                    comic_dir, names=names, only_chapters=only, confirm=False, prechecked=True, signatures=signatures, resume_comments=resume_comments
                )
                ok = sum(1 for r in results if r.status == "ok")
                partial = sum(1 for r in results if r.status == "partial")
                failed = sum(1 for r in results if r.status == "failed")
                skipped = sum(1 for r in results if r.status == "skipped")
                issues = [
                    {"platform": r.platform, "title": r.title, "status": r.status,
                     "message": r.message}
                    for r in results if r.status != "ok"
                ]
                state.ring.append(
                    "WARNING" if issues else "INFO",
                    f"发布完成：成功 {ok}，部分成功或待核实 {partial}，失败 {failed}，跳过 {skipped}",
                    publish_issues=issues,
                )
                for r in results:
                    url = f" {r.url}" if r.url else ""
                    state.ring.append(
                        "INFO",
                        f"  [{r.status}] {r.platform} {r.title}: {r.message}{url}",
                    )
            except Exception as exc:
                state.ring.append("ERROR", f"发布任务异常：{exc}")
            finally:
                with state.publish_lock:
                    state.running = False

        threading.Thread(target=worker, daemon=True).start()
        self._json(200, {"ok": True, "running": True})

    def _api_load(self) -> None:
        data = self._read_json()
        comic_dir = str(data.get("dir") or "").strip()
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        try:
            with meta_store.lock:
                summary = _chapter_summary(comic_dir)
                summary["backups"] = meta_store.Versions(self._config_path(), comic_dir).list()
        except Exception as exc:
            self._json(500, {"error": f"加载失败：{exc}"})
            return
        self._json(200, summary)

    def _api_meta(self) -> None:
        data = self._read_json()
        comic_dir = str(data.get("dir") or "").strip()
        book = data.get("book")
        platforms = data.get("platforms")
        if not comic_dir or not Path(comic_dir).is_dir():
            self._json(400, {"error": "漫画目录不存在"})
            return
        try:
            with meta_store.lock:
                versions = meta_store.Versions(self._config_path(), comic_dir)
                if "restore" in data:
                    saved = versions.get(data["restore"])
                    book, platforms = saved["book"], saved["platforms"]
                if not isinstance(book, dict):
                    raise ValueError("缺少漫画信息")
                path = _save_comic_meta(comic_dir, book,
                    platforms=platforms if isinstance(platforms, dict) else None,
                    versions=versions, expected=data.get("revision"))
                editable = _editable_fields(read_meta(path))
                result = {"ok": True, "path": str(path), "revision": meta_store.revision(editable),
                          "backups": versions.list()}
                if "restore" in data:
                    result.update(meta=editable["book"], platforms_content=editable["platforms"])
        except Exception as exc:
            self._json(500, {"error": f"保存失败：{exc}"})
            return
        self.server.state.ring.append("INFO", f"已保存漫画内容：{path}")
        self._json(200, result)

    def _api_compose(self) -> None:
        """按当前漫画信息实时组合各平台发布内容（只计算不写盘）。"""
        data = self._read_json()
        comic_dir = str(data.get("dir") or "").strip()
        book = data.get("book")
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        book = book if isinstance(book, dict) else {}
        try:
            composed = _book_to_compose(comic_dir, book)
        except Exception as exc:
            logging.getLogger(LOGGER_NAME).error(
                "组合失败：%s", exc, exc_info=True,
            )
            self._json(500, {"error": f"组合失败：{exc}"})
            return
        self._json(200, {"ok": True, **composed})

    def _api_romaji(self) -> None:
        """事件/作者/社团→ *_en、日文标题→ title_en。配置了 AI(账号页) 则优先 AI，失败回退本地。"""
        data = self._read_json()
        values = data.get("values")
        if not isinstance(values, dict):
            self._json(400, {"error": "缺少 values"})
            return
        ai_cfg = _ai_read(self._config_path())
        use_ai = composer.ai_config_is_ready(ai_cfg)

        def _conv(text: str, kind: str) -> str:
            if use_ai:
                try:
                    return composer.ai_to_romaji(text, kind=kind, cfg=ai_cfg)
                except Exception:
                    pass
            return composer.to_romaji_title_case(text)

        out: dict[str, str] = {}
        for source_key, kind in (("event", "name"), ("author", "name"), ("circle", "name")):
            target = source_key + "_en"
            text = str(values.get(source_key) or "").strip()
            if text:
                out[target] = _conv(text, kind)
        jp = str(values.get("title_jp") or "").strip()
        if jp:
            out["title_en"] = _conv(jp, "title")
        self._json(200, {"ok": True, "romaji": out, "engine": "ai" if use_ai else "local"})

    def _api_ai_save(self) -> None:
        data = self._read_json()
        ai = data.get("ai")
        if not isinstance(ai, dict):
            self._json(400, {"error": "缺少 ai"})
            return
        try:
            _ai_write(self._config_path(), ai)
        except Exception as exc:
            self._json(500, {"error": f"保存失败：{exc}"})
            return
        self._json(200, {"ok": True})

    def _api_ai_test(self) -> None:
        data = self._read_json()
        ai = data.get("ai")
        if not isinstance(ai, dict) or not composer.ai_config_is_ready(ai):
            self._json(200, {"ok": False, "error": "AI 未配置完整（需开关+地址+Key+模型）"})
            return
        try:
            out = composer.ai_to_romaji("例大祭", kind="name", cfg=ai)
        except Exception as exc:
            self._json(200, {"ok": False, "error": f"AI 请求失败：{exc}"})
            return
        self._json(200, {"ok": True, "result": out})

    def _api_dict_save(self) -> None:
        data = self._read_json()
        rows = data.get("rows")
        if not isinstance(rows, list):
            self._json(400, {"error": "缺少 rows"})
            return
        try:
            _dict_write(rows)
        except Exception as exc:
            self._json(500, {"error": f"保存失败：{exc}"})
            return
        self._json(200, {"ok": True})

    def _api_import_path(self) -> None:
        """按本地压缩包路径直接导入（供路径输入框用）。"""
        data = self._read_json()
        raw_path = str(data.get("path") or "").strip()
        if not raw_path:
            self._json(400, {"error": "缺少路径"})
            return
        if Path(raw_path).suffix.lower() not in ARCHIVE_EXTS:
            self._json(400, {"error": "路径不是 ZIP / CBZ / 7Z / RAR 压缩包"})
            return
        if not Path(raw_path).is_file():
            self._json(404, {"error": f"文件不存在：{raw_path}"})
            return
        try:
            comic = _import_archive_path(raw_path)
        except Exception as exc:
            self._json(500, {"error": f"导入失败：{exc}"})
            return
        self.server.state.ring.append("INFO", f"已从压缩包导入：{raw_path}")
        self._json(200, {"ok": True, "dir": str(comic)})

    # ---------- 漫画导入（multipart 上传） ----------

    def _api_import(self) -> None:
        content_type = self.headers.get("Content-Type", "")
        boundary_match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type)
        if not boundary_match:
            self._json(400, {"error": "缺少 multipart boundary"})
            return
        boundary = boundary_match.group(1) or boundary_match.group(2)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 1024 * 1024 * 1024:
            self._json(400, {"error": "请求体大小异常"})
            return
        body = self.rfile.read(length)
        try:
            fields, files = _split_multipart(body, boundary)
        except ValueError as exc:
            self._json(400, {"error": f"解析上传失败：{exc}"})
            return
        if not files:
            self._json(400, {"error": "没有收到任何文件"})
            return
        try:
            comic_dir = _import_files(fields, files)
        except Exception as exc:
            self._json(500, {"error": f"导入失败：{exc}"})
            return
        self.server.state.ring.append("INFO", f"已导入漫画：{comic_dir}")
        self._json(200, {"ok": True, "dir": str(comic_dir)})

    # ---------- 页面清单落盘（发布时按前端 JSON 物化） ----------

    def _apply_local_pages(self, comic_dir: str, chapter_key: str, pages) -> None:
        """把前端带来的本地页序落盘（页序的真值在前端，磁盘随操作前对齐）。

        pages 为该章节完整文件名列表；集合必须与磁盘章节页面完全一致。
        """
        if not isinstance(pages, list) or not pages:
            return
        chapters = load_chapters(comic_dir, strict=False)
        chapter = next((c for c in chapters if c.key == chapter_key), None)
        if chapter is None:
            raise ValueError(f"找不到章节：{chapter_key}")
        valid = {p.name for p in chapter.pages}
        names = [str(p) for p in pages]
        if set(names) != valid or len(names) != len(valid):
            raise ValueError("pages 必须恰好是当前章节的全部页面文件")
        write_page_order(comic_dir, chapter_key, names)

    # ---------- 尾页（内置素材直接追加到章节末尾） ----------

    def _api_tail_add(self) -> None:
        data = self._read_json()
        comic_dir = str(data.get("dir") or "").strip()
        chapter_key = str(data.get("chapter") or "").strip() or "root"
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        try:
            count, name, added = add_tail_page(comic_dir, chapter_key)
        except Exception as exc:
            self._json(500, {"error": f"加尾页失败：{exc}"})
            return
        self.server.state.ring.append(
            "INFO",
            f"{'已添加尾页' if added else '章节已有尾页（跳过）'}："
            f"{Path(comic_dir).name}（{chapter_key}，{name}，共 {count} 页）",
        )
        self._json(200, {"ok": True, "added": added, "name": name, "pages": count})

    # ---------- B站专栏文集（列出 / 新建） ----------

    def _api_bilibili_lists(self) -> None:
        """列出当前 B站 账号的专栏文集（用页面里的 Cookie，只读）。"""
        data = self._read_json()
        try:
            lists = bilibili_my_lists(data.get("config") or {})
        except Exception as exc:
            self._json(200, {"ok": False, "lists": [], "error": str(exc)})
            return
        self._json(200, {"ok": True, "lists": lists})

    def _api_bilibili_list_create(self) -> None:
        """新建 B站 专栏文集（同名时复用已有的）。"""
        data = self._read_json()
        name = str(data.get("name") or "").strip()
        try:
            info = bilibili_create_list(data.get("config") or {}, name)
        except Exception as exc:
            self._json(200, {"ok": False, "error": str(exc)})
            return
        self.server.state.ring.append(
            "INFO",
            f"{'已有同名文集' if info.get('existing') else '已新建 B站 专栏文集'}："
            f"{info.get('name')}（id={info.get('id')}）",
        )
        self._json(200, {"ok": True, **info})

    def _api_bcover(self) -> None:
        """GET 读 B站封面设置；POST 保存设置并可上传自定义封面文件。"""
        if self.command == "GET":
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            comic_dir = (query.get("dir") or [""])[0].strip()
            chapter_key = (query.get("chapter") or [""])[0].strip() or "root"
            if not comic_dir:
                self._json(400, {"error": "缺少漫画目录"})
                return
            try:
                info = read_bcover(comic_dir, chapter_key)
            except Exception as exc:
                self._json(500, {"error": f"读取 B站封面设置失败：{exc}"})
                return
            self._json(200, {"ok": True, **info})
            return
        # POST：multipart，字段 dir/chapter/cover(JSON)，可选 file=自定义封面图
        content_type = self.headers.get("Content-Type", "")
        boundary_match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type)
        if not boundary_match:
            self._json(400, {"error": "缺少 multipart boundary"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 64 * 1024 * 1024:
            self._json(400, {"error": "请求体大小异常"})
            return
        body = self.rfile.read(length)
        try:
            fields, files = _split_multipart(
                body, boundary_match.group(1) or boundary_match.group(2)
            )
        except ValueError as exc:
            self._json(400, {"error": f"解析上传失败：{exc}"})
            return
        comic_dir = str(fields.get("dir") or "").strip()
        chapter_key = str(fields.get("chapter") or "").strip() or "root"
        try:
            payload = json.loads(fields.get("cover") or "{}")
        except (TypeError, ValueError):
            payload = {}
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        if not isinstance(payload, dict):
            self._json(400, {"error": "cover 必须是 JSON 对象"})
            return
        cover_data = None
        if files:
            cover_data = files[0][1]
        try:
            write_bcover(comic_dir, chapter_key, payload, cover_data=cover_data)
        except Exception as exc:
            self._json(500, {"error": f"保存 B站封面失败：{exc}"})
            return
        self.server.state.ring.append(
            "INFO",
            f"已保存 B站封面设置：{Path(comic_dir).name}（{chapter_key}，"
            f"mode={payload.get('mode', 'first')}）",
        )
        self._json(200, {"ok": True})

    # ---------- Staff 页（后端零渲染：只管名单存取 + 成品 PNG 落页） ----------

    def _staff_target(self) -> tuple[Optional[str], Optional[str]]:
        data = self._read_json()
        comic_dir = str(data.get("dir") or "").strip()
        chapter_key = str(data.get("chapter") or "").strip() or "root"
        return comic_dir or None, chapter_key

    def _api_staff_get(self, query: dict[str, list[str]]) -> None:
        """读章节的 staff 数据（rows + 背景页 + 职位条目位置/大小）。"""
        comic_dir = (query.get("dir") or [""])[0].strip()
        chapter_key = (query.get("chapter") or [""])[0].strip() or "root"
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        try:
            saved = read_staff_rows(comic_dir, chapter_key)
        except Exception as exc:
            self._json(500, {"error": f"读取 staff 名单失败：{exc}"})
            return
        rows = saved["rows"] if saved else None
        bg = saved["bg"] if saved else None
        layout = saved.get("layout") if saved else None
        self._json(200, {"ok": True, "rows": rows, "bg": bg, "layout": layout})

    def _api_staff_save(self) -> None:
        """保存 staff 名单 + 背景页选择 + 职位条目位置/大小到 manga.json。

        没带 layout 字段（旧前端）时不动已存的布局覆盖值。
        """
        data = self._read_json()
        comic_dir = str(data.get("dir") or "").strip()
        chapter_key = str(data.get("chapter") or "").strip() or "root"
        rows = data.get("rows")
        bg = data.get("bg")
        layout = data.get("layout") if "layout" in data else None
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        if not isinstance(rows, list):
            self._json(400, {"error": "名单每行需填写职位、名字，可选填 B 站空间"})
            return
        if not isinstance(bg, int):
            bg = None
        try:
            count = write_staff_rows(comic_dir, chapter_key, rows, bg, layout)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        except Exception as exc:
            self._json(500, {"error": f"保存 staff 名单失败：{exc}"})
            return
        self.server.state.ring.append(
            "INFO", f"已保存 staff 名单：{Path(comic_dir).name}（{chapter_key}，{count} 行）"
        )
        self._json(200, {"ok": True, "rows": count, "credits": article_credits({"staff": {"rows": rows}})})

    def _api_apply_edits(self) -> None:
        """检查点：把前端带来的页面全体副本物化落盘（动文件 + 写 manga.json 页序）。

        与发布同一条物化路径（_materialize_edits），但不触发发布。编辑期间前端
        零请求攒改动，点了「应用改动」才让磁盘与 JSON 对齐——git commit 式检查点。
        """
        try:
            data, upload_files = self._read_publish_request()
        except Exception as exc:
            self._json(400, {"error": f"请求解析失败：{exc}"})
            return
        comic_dir = str(data.get("dir") or "").strip()
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        try:
            with self.server.state.publish_lock:
                if self.server.state.running:
                    self._json(409, {"error": "发布进行中，请稍后再应用改动"})
                    return
                _materialize_edits(comic_dir, data.get("edits"), upload_files)
        except Exception as exc:
            logging.getLogger(LOGGER_NAME).error(
                "应用页面改动失败：%s", exc, exc_info=True,
            )
            self._json(400, {"error": f"应用页面改动失败：{exc}"})
            return
        self.server.state.ring.append(
            "INFO", f"已应用页面改动：{Path(comic_dir).name}"
        )
        self._json(200, {"ok": True})

    def _api_staff_render(self) -> None:
        """接收前端 canvas 渲染好的 staff 页 PNG，落成第 2 页（重复生成覆盖）。"""
        content_type = self.headers.get("Content-Type", "")
        boundary_match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type)
        if not boundary_match:
            self._json(400, {"error": "缺少 multipart boundary"})
            return
        boundary = boundary_match.group(1) or boundary_match.group(2)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 512 * 1024 * 1024:
            self._json(400, {"error": "请求体大小异常"})
            return
        body = self.rfile.read(length)
        try:
            fields, files = _split_multipart(body, boundary)
        except ValueError as exc:
            self._json(400, {"error": f"解析上传失败：{exc}"})
            return
        comic_dir = str(fields.get("dir") or "").strip()
        chapter_key = str(fields.get("chapter") or "").strip() or "root"
        if not comic_dir:
            self._json(400, {"error": "缺少漫画目录"})
            return
        try:  # 前端带来的本地页序先落盘，staff 页插回位置才符合当前所见
            self._apply_local_pages(
                comic_dir, chapter_key, json.loads(fields.get("pages") or "null"),
            )
        except Exception as exc:
            self._json(400, {"error": f"页序不一致：{exc}"})
            return
        if not files:
            self._json(400, {"error": "没有收到 staff 页图片"})
            return
        _name, data = files[0]
        try:
            count = upsert_staff_page(comic_dir, chapter_key, data)
        except Exception as exc:
            self._json(500, {"error": f"staff 页落页失败：{exc}"})
            return
        self.server.state.ring.append(
            "INFO", f"已生成 staff 页：{Path(comic_dir).name}（{chapter_key}，共 {count} 页）"
        )
        try:
            chapters = load_chapters(comic_dir, strict=False)
            chapter = next((c for c in chapters if c.key == chapter_key), None)
            names = [p.name for p in chapter.pages] if chapter else []
        except Exception:
            names = []
        self._json(200, {"ok": True, "pages": count, "names": names})


def _materialize_edits(
    comic_dir: str,
    edits: Any,
    upload_files: dict[str, bytes],
) -> None:
    """按前端提交的页面全体副本把改动一次性落盘（发布前调用）。

    edits 形如 {章节key: {"pages": [item...]}}——pages 是该章**最终每一页**的完整
    有序列表，前端保证每页都在；item 三型：
      {"keep": 名}                     引用磁盘现有页；
      {"rename": 新名, "from": 旧名}   重命名磁盘文件（001 重命名等）；
      {"set": 名, "upload": 引用}      新内容写入（插入/替换，原子覆盖）。
    两阶段事务：先做全部校验并把重命名源/新内容暂存为临时文件（此阶段任何
    失败都会把暂存原样退回，磁盘零损伤），再统一提交（同目录 os.replace/
    unlink，实际不会失败）。重命名两阶段化顺带保证 002→001 / 001→002 这类
    交换不互相覆盖。每章处理完按 pages 顺序写 manga.json 页序；磁盘上有、
    清单里没有的页面文件一律删除（差集即删除）。
    """
    if not edits:
        return
    if not isinstance(edits, dict):
        raise ValueError("edits 必须是 {章节: {pages}}")
    chapters = load_chapters(comic_dir, strict=False)
    # 先检查整批上传，避免后一个章节的新图损坏时前一个章节已被覆盖。
    from io import BytesIO
    from PIL import Image

    available = {c.key: {p.name for p in c.pages} for c in chapters}
    for key, edit in edits.items():
        items = edit.get("pages") if isinstance(edit, dict) else None
        if key not in available or not isinstance(items, list) or not items:
            raise ValueError(f"章节不存在或页面清单为空：{key}")
        used = set()
        sources = set()
        for item in items:
            if not isinstance(item, dict) or len({"keep", "rename", "set"} & item.keys()) != 1:
                raise ValueError(f"章节 {key} 的页面清单不合法")
            name = str(item.get("set") or item.get("rename") or item.get("keep") or "")
            if not name or Path(name).name != name or Path(name).suffix.lower() not in IMAGE_EXTS:
                raise ValueError(f"无效图片名称：{name}")
            if name.casefold() in used:
                raise ValueError(f"最终页名重复：{name}")
            used.add(name.casefold())
            if "set" in item:
                blob = upload_files.get(str(item.get("upload") or ""))
                if not blob:
                    raise ValueError(f"缺少上传的页面内容：{name}")
                try:
                    with Image.open(BytesIO(blob)) as im:
                        im.load()
                except Exception as exc:
                    raise ValueError(f"{key} 的新图片 {name} 无法读取，原图未修改") from exc
            else:
                source = item.get("keep") if "keep" in item else item.get("from")
                if source not in available[key] or source in sources:
                    raise ValueError(f"页面不存在或被重复使用：{source}")
                sources.add(source)
    for chapter_key, edit in edits.items():
        chapter = next((c for c in chapters if c.key == str(chapter_key)), None)
        if chapter is None:
            raise ValueError(f"找不到章节：{chapter_key}")
        if not isinstance(edit, dict):
            raise ValueError(f"章节 {chapter_key} 的编辑清单不合法")
        folder = chapter.source_dir
        by_name = {p.name: p for p in chapter.pages}
        items = edit.get("pages") or []
        moving_away = {
            str(it.get("from"))
            for it in items if isinstance(it, dict) and "rename" in it
        }
        # ---- 阶段一：全量校验 + 暂存（失败即整体回滚，磁盘零损伤） ----
        staged: list[tuple[Path, str]] = []  # (暂存文件, 最终名)
        staged_renames: list[tuple[str, Path]] = []  # (原名, 暂存文件)——回滚用
        try:
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError(f"章节 {chapter_key} 存在不合法的清单项")
                if "keep" in item:
                    name = str(item["keep"])
                    if name not in by_name:
                        raise ValueError(f"页面不存在：{name}（章节 {chapter_key}）")
                    staged.append((by_name[name], name))
                elif "rename" in item:
                    new_name, old_name = str(item["rename"]), str(item.get("from") or "")
                    page = by_name.get(old_name)
                    if page is None:
                        raise ValueError(f"页面不存在：{old_name}（章节 {chapter_key}）")
                    tmp = folder / f".mu_tmp_{time.time_ns()}_{len(staged)}{page.suffix}"
                    page.replace(tmp)
                    staged_renames.append((old_name, tmp))
                    staged.append((tmp, new_name))
                elif "set" in item:
                    name = str(item["set"])
                    data = upload_files.get(str(item.get("upload") or ""))
                    if data is None:
                        raise ValueError(
                            f"缺少上传的页面内容：{item.get('upload')}（章节 {chapter_key}）"
                        )
                    tmp = folder / f".mu_tmp_{time.time_ns()}_{len(staged)}{Path(name).suffix}"
                    tmp.write_bytes(data)
                    staged.append((tmp, name))
                else:
                    raise ValueError(f"章节 {chapter_key} 存在不合法的清单项")
        except Exception:
            # 回滚：重命名的暂存文件退回原名，其余暂存删除
            for old_name, tmp in staged_renames:
                tmp.replace(folder / old_name)
            handled = {id(t) for _, t in staged_renames}
            for tmp, _ in staged:
                if id(tmp) not in handled and tmp.exists():
                    tmp.unlink()
            raise

        # ---- 阶段二：统一提交（同目录 replace/unlink，实际不会失败） ----
        # rename/set 的目标可能与“最终清单之外”的磁盘旧页同名
        # （例如删除第 2 页后把第 3 页重命名为 002）。先清掉这些差集旧页，
        # 避免 replace 覆盖后被 unlink 误删新内容。rename 源已在阶段一
        # 移入暂存目录，此处不会误删。
        final_wanted = {
            str(it["keep"]) if "keep" in it else
            str(it["rename"]) if "rename" in it else
            str(it["set"]) if "set" in it else ""
            for it in items if isinstance(it, dict)
        }
        for name, page in by_name.items():
            if name not in final_wanted and name not in moving_away:
                try:
                    page.unlink()
                except FileNotFoundError:
                    pass
        final: list[Path] = []
        consumed = {old for old, _ in staged_renames}
        for tmp, new_name in staged:
            target = folder / new_name
            if tmp != target:
                tmp.replace(target)
            final.append(target)
        final_names = {p.name for p in final}
        if len(final_names) != len(final):
            raise ValueError(f"章节 {chapter_key} 的最终页名有重复")
        for name, page in by_name.items():
            if name not in final_names and name not in consumed:
                try:
                    page.unlink()
                except FileNotFoundError:
                    pass
        if final:
            write_page_order(comic_dir, str(chapter_key), [p.name for p in final])


def _page_versions(pages) -> dict[str, str]:
    """同名替换时更新预览 URL，单纯调整页序可继续复用缓存。"""
    versions = {}
    for path in pages:
        try:
            stat = path.stat()
        except OSError:
            continue
        versions[path.name] = f"{stat.st_mtime_ns:x}-{stat.st_size:x}-{stat.st_ino:x}"
    return versions


def _preview_struct(preview) -> list[dict[str, Any]]:
    """把全文预览结果转成前端通用的发布示意图结构(不解析平台专属内容)。"""
    out: list[dict[str, Any]] = []
    for chapter, rows in preview:
        out.append(
            {
                "key": chapter.key,
                "title": chapter.title,
                "author": chapter.author,
                "description": chapter.description,
                "page_count": len(chapter.pages),
                "credits": article_credits(chapter.raw),
                "biliMode": platform_meta(chapter, "bilibili").get("publish_mode"),
                "biliTitle": composer.platform_title(chapter, "bilibili"),
                "biliBody": composer.platform_body(chapter, "bilibili"),
                "pages": [p.name for p in chapter.pages],
                "pageVersions": _page_versions(chapter.pages),
                "platforms": [
                    {"key": name, "lines": [str(line) for line in lines]}
                    for name, lines in rows
                ],
            }
        )
    return out


def _format_plan_text(plan) -> str:
    lines = ["=" * 60, "【发布计划】", "=" * 60]
    for chapter, steps in plan:
        size = sum(p.stat().st_size for p in chapter.pages)
        lines.append(f"\n■ 章节：{chapter.title}（{chapter.key}）")
        lines.append(f"  页面：{len(chapter.pages)} 张 / {human_size(size)}")
        if chapter.description:
            desc = chapter.description if len(chapter.description) <= 60 else chapter.description[:57] + "…"
            lines.append(f"  简介：{desc}")
        if not steps:
            lines.append("  无可用平台（均未启用或配置缺失）")
        for name, rows in steps:
            lines.append(f"  ● {name}")
            for row in rows:
                lines.append(f"      - {row}")
    return "\n".join(lines)


def _import_archive_path(archive_path: str) -> Path:
    """本地压缩包直接解压进导入缓存：完整漫画原样用，否则按单本暂存补 manga.json。"""
    from .util import is_image

    base = import_staging_base()
    archive = Path(archive_path)
    work = base / f"import_{int(time.time_ns() % 10**9)}"
    work.mkdir(parents=True, exist_ok=False)
    extracted = extract_archive(archive, work / "unpacked")
    extracted = unwrap_single_dir(extracted)
    if looks_like_full_comic(extracted):
        return extracted
    images = sorted(
        (p for p in extracted.iterdir() if p.is_file() and is_image(p)),
        key=lambda p: p.stem.lower(),
    )
    if not images:
        raise ValueError("压缩包里没有找到漫画图片（jpg/png/gif/webp）")
    staged = stage_images(images, title_hint=archive.stem)
    write_quick_meta(
        staged, {"title": archive.stem, "author": "", "description": ""}
    )
    return staged


def _import_single_image(image_path: str) -> Path:
    """单张图片当单本导入（暂存 + 补 manga.json，标题先取文件名，可再编辑）。"""
    src = Path(image_path)
    staged = stage_images([src], title_hint=src.stem)
    write_quick_meta(staged, {"title": src.stem, "author": "", "description": ""})
    return staged


def _overrides_path() -> Path:
    return Path(composer.__file__).resolve().parent / "data" / "romaji_overrides.json"


def _dict_load() -> list[list[str]]:
    path = _overrides_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    return [[str(k), str(v)] for k, v in (data.items() if isinstance(data, dict) else [])]


def _dict_write(rows: list[Any]) -> None:
    merged: dict[str, str] = {}
    for row in rows:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            key = str(row[0]).strip()
            if key:
                merged[key] = str(row[1]).strip()
    path = _overrides_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")


def _ai_read(config_path: Path) -> dict[str, Any]:
    if not config_path.is_file():
        return {}
    try:
        import yaml

        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    ai = raw.get("ai") if isinstance(raw, dict) else None
    return ai if isinstance(ai, dict) else {}


def _ai_write(config_path: Path, ai: dict[str, Any]) -> None:
    import yaml

    raw: dict[str, Any] = {}
    if config_path.is_file():
        try:
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        except Exception:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    cleaned = {k: v for k, v in ai.items() if k in ("enabled", "base_url", "api_key", "model", "timeout", "prompt")}
    raw["ai"] = cleaned
    config_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _split_multipart(
    body: bytes, boundary: str
) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    """轻量 multipart 解析：按 boundary 切分，避开 email 全量建树的慢与内存膨胀。

    兼容中文文件名的 filename*=utf-8''… 编码。返回 (普通字段, [(文件名, 内容)])。
    """
    delim = f"--{boundary}".encode()
    parts = body.split(delim)
    fields: dict[str, str] = {}
    files: list[tuple[str, bytes]] = []
    for seg in parts[1:]:
        if seg.startswith(b"--"):  # 结束分隔符 "--\r\n"
            break
        seg = seg.lstrip(b"\r\n")
        hi = seg.find(b"\r\n\r\n")
        if hi < 0:
            continue
        head = seg[:hi]
        content = seg[hi + 4:]
        if content.endswith(b"\r\n"):
            content = content[:-2]
        cd = ""
        for hline in head.decode("utf-8", "replace").split("\r\n"):
            hname, _, hval = hline.partition(":")
            if hname.strip().lower() == "content-disposition":
                cd = hval
                break
        name_m = re.search(r'name="([^"]*)"', cd)
        fn_m = re.search(r'filename="([^"]*)"', cd)
        fn_star = re.search(r"filename\*=(?:UTF-8|utf-8)''([^;\r\n]*)", cd)
        filename = None
        if fn_star:
            filename = unquote(fn_star.group(1))
        elif fn_m:
            filename = fn_m.group(1)
        if filename is not None:
            files.append((filename, content))
        elif name_m:
            value = content.decode("utf-8", errors="replace").strip()
            fields[name_m.group(1)] = value
    return fields, files


def _import_files(fields: dict[str, str], files: list[tuple[str, bytes]]) -> Path:
    """按上传来源落地到导入缓存：压缩包解压 / 文件夹上传 / 多图暂存。"""
    from .util import is_image

    base = import_staging_base()
    meta = {
        "title": fields.get("meta_title", ""),
        "author": fields.get("meta_author", ""),
        "description": fields.get("meta_desc", ""),
    }
    stamp = time.strftime("%Y%m%d-%H%M%S")

    # 1) 拖入文件夹上传：文件按相对路径摆放，保留 manga.json/章节结构
    if str(fields.get("folder_upload") or "").strip() == "1":
        work = base / f"import_{int(time.time_ns() % 10**9)}"
        work.mkdir(parents=True, exist_ok=False)
        for name, data in files:
            rel = Path(str(name).replace("\\", "/"))
            # 只留相对路径，防路径穿越/盘符
            parts = [p for p in rel.parts if p not in ("", ".", "..")]
            if not parts:
                continue
            target = work.joinpath(*parts)
            if work.resolve() not in target.resolve().parents and target.resolve() != work.resolve():
                raise ValueError(f"文件夹上传路径越界：{name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        extracted = unwrap_single_dir(work)
        if looks_like_full_comic(extracted):
            return extracted
        images = sorted(
            (
                p
                for p in extracted.rglob("*")
                if p.is_file() and is_image(p)
            ),
            key=lambda p: p.stem.lower(),
        )
        if not images:
            raise ValueError("文件夹里没有找到漫画图片（jpg/png/gif/webp）")
        staged = stage_images(
            images, title_hint=meta.get("title") or extracted.name or "comic"
        )
        write_quick_meta(staged, meta)
        return staged

    # 2) 压缩包上传（ZIP / CBZ / 7Z / RAR）
    archives = [
        (name, data)
        for name, data in files
        if Path(name).suffix.lower() in ARCHIVE_EXTS
    ]
    if archives:
        # 只处理第一个压缩包，避免歧义
        name, data = archives[0]
        work = base / f"import_{int(time.time_ns() % 10**9)}"
        work.mkdir(parents=True, exist_ok=False)
        archive_path = work / name
        archive_path.write_bytes(data)
        extracted = extract_archive(archive_path, work / "unpacked")
        extracted = unwrap_single_dir(extracted)
        if looks_like_full_comic(extracted):
            return extracted
        images = sorted(
            (p for p in extracted.iterdir() if p.is_file() and is_image(p)),
            key=lambda p: p.stem.lower(),
        )
        if not images:
            raise ValueError("压缩包里没有找到漫画图片（jpg/png/gif/webp）")
        staged = stage_images(images, title_hint=meta.get("title") or name)
        write_quick_meta(staged, meta)
        return staged

    # 3) 多张图片直接上传
    images = [
        (name, data)
        for name, data in files
        if Path(name).suffix.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp")
    ]
    if not images:
        raise ValueError("没有找到图片或 ZIP/CBZ/7Z/RAR 压缩包")
    images.sort(key=lambda pair: pair[0].lower())
    work = base / f"import_{int(time.time_ns() % 10**9)}"
    work.mkdir(parents=True, exist_ok=False)
    temp_paths: list[Path] = []
    for name, data in images:
        p = work / name
        p.write_bytes(data)
        temp_paths.append(p)
    staged = stage_images(temp_paths, title_hint=meta.get("title") or "comic")
    write_quick_meta(staged, meta)
    return staged


# ---------------------------------------------------------------- 服务入口

class MangaServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], state: ServerState) -> None:
        super().__init__(addr, WebHandler)
        self.state = state
        self.csrf_token = secrets.token_urlsafe(16)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """浏览器中途取消连接（拖拽/上传/SSE/刷新）是常态，不打整段 traceback。"""
        exc = sys.exc_info()[1]
        if isinstance(
            exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError)
        ):
            get_logger("web").debug("客户端断开连接：%r", exc)
        else:
            super().handle_error(request, client_address)


def _find_free_port(
    start: int = DEFAULT_PORT, tries: int = MAX_PORT_TRIES, host: str = "127.0.0.1"
) -> int:
    for offset in range(tries):
        port = start + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"端口 {start}~{start + tries - 1} 均被占用")


def _lan_ip() -> str:
    """取一个局域网可达的本机 IP（不实际发包）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def run_server(
    port: Optional[int] = None,
    *,
    open_browser: bool = True,
    verbose: bool = False,
    config_path: Optional[str] = None,
    host: str = "127.0.0.1",
) -> None:
    setup_logging(verbose=verbose)
    state = ServerState(config_path=config_path)
    ring_handler = RingHandler(state.ring, level=logging.DEBUG if verbose else logging.INFO)
    logging.getLogger(LOGGER_NAME).addHandler(ring_handler)

    listen_port = port or _find_free_port(host=host)
    server = MangaServer((host, listen_port), state)
    browse_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{browse_host}:{listen_port}/"
    get_logger("web").info("manga-uploader Web 前端已启动：%s", url)
    if host in ("0.0.0.0", "::"):
        get_logger("web").info("已绑定 %s，局域网访问：http://%s:%d/", host, _lan_ip(), listen_port)
    if config_path:
        get_logger("web").info("配置文件：%s", Path(config_path).resolve())

    if open_browser:
        threading.Timer(0.3, lambda: _open_url(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        get_logger("web").info("已停止")
    finally:
        server.server_close()


def _open_url(url: str) -> None:
    """拉起系统默认浏览器；失败把网址复制到剪贴板兜底。"""
    try:
        if webbrowser.open(url, new=2):
            return
    except Exception:
        pass
    try:
        import subprocess

        if __import__("sys").platform == "win32":
            subprocess.Popen(["cmd", "/c", "start", "", url])
        else:
            subprocess.Popen(["xdg-open", url])
        return
    except Exception:
        pass
    print(f"请手动在浏览器打开：{url}")
