"""单图速发：一张图 + 来源链接 + 作者/翻译/嵌字，一键发到贴吧 / B站 / 小黑盒。

和「整本漫画发布」共用同一套 publisher，只是把 Chapter 缩减成一页，并把
标题/正文固定在 platforms.<key> 里（composer.platform_title / platform_body
会优先用这份覆盖值），所以各平台发出去的文案完全一致。

文案格式（与常见汉化单图一致）：

    https://x.com/.../status/123
    作者：𓆝
    翻译：Nonothird
    嵌字：hakre

空字段自动跳过；链接可自动去掉推特分享参数。
"""

from __future__ import annotations

import json
import copy
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .config import AppConfig
from .history import Journal, inspect_chapters, normalize, previous, recent
from .models import Chapter, PublishResult
from .publishers.base import PublisherError
from .runner import PLATFORM_CLASSES
from .util import get_logger

LOGGER = get_logger("single")

# 单图速发支持的平台（顺序即界面顺序）
SINGLE_PLATFORMS: tuple[str, ...] = ("tieba", "bilibili", "xiaoheihe")

SINGLE_LABELS = {
    "tieba": "百度贴吧",
    "bilibili": "B站动态",
    "xiaoheihe": "小黑盒",
}

# 署名行：键 → 显示名（顺序固定，空的跳过）
CREDIT_FIELDS: tuple[tuple[str, str], ...] = (
    ("author", "作者"),
    ("translator", "翻译"),
    ("typesetter", "嵌字"),
    ("proofreader", "校对"),
)

# 各平台正文/标题上限：贴吧标题 80、小黑盒标题 30、B站动态整条 900
TITLE_LIMITS = {"tieba": 80, "bilibili": 60, "xiaoheihe": 30}
DEFAULT_TITLE = "汉化单图"

# 一次速发最多几张：取各平台单条上限里最小的那个（B站动态 9 张/条）
MAX_IMAGES = 9

# 分享链接里没用的追踪参数（推特/微博等），拼进正文前清掉
_SHARE_PARAMS = {
    "s", "t", "a", "cn", "ref_src", "ref_url", "share_id", "from", "spm",
    "share_token", "share_from", "weibo_id",
}


def clean_share_url(url: str) -> str:
    """去掉分享链接里的追踪参数（`?s=19&a=xxx` 之类），其余原样保留。"""
    text = str(url or "").strip()
    if not text:
        return ""
    if not re.match(r"^https?://", text, re.I):
        return text
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    if not parts.query:
        return text
    kept = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _SHARE_PARAMS
    ]
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment)
    )


@dataclass
class SinglePost:
    """一次速发要发出去的全部内容（1–N 张图 + 同一份文案）。"""

    image: Path
    url: str = ""
    author: str = ""
    translator: str = ""
    typesetter: str = ""
    proofreader: str = ""
    title: str = ""
    caption: str = ""
    note: str = ""
    images: list[Path] = field(default_factory=list)

    def images_or_default(self) -> list[Path]:
        """按顺序返回要发的图片：优先 images，其次单个 image。"""
        picked = [Path(p) for p in (self.images or []) if str(p or "").strip()]
        if not picked and self.image is not None:
            picked = [Path(self.image)]
        return picked

    def credit_lines(self) -> list[str]:
        lines: list[str] = []
        for key, label in CREDIT_FIELDS:
            value = str(getattr(self, key, "") or "").strip()
            if value:
                lines.append(f"{label}：{value}")
        return lines

    def build_caption(self) -> str:
        """链接一行 + 署名若干行 +（可选）补充说明。用户手改过 caption 就用他的。"""
        if str(self.caption or "").strip():
            return str(self.caption).strip()
        lines: list[str] = []
        link = clean_share_url(self.url)
        if link:
            lines.append(link)
        extra = str(self.note or "").strip()
        if extra:
            if lines:
                lines.append("")
            lines.append(extra)
        credits = self.credit_lines()
        if credits:
            if lines:
                lines.append("")
            lines.extend(credits)
        return "\n".join(lines).strip()

    def build_title(self) -> str:
        title = str(self.title or "").strip() or DEFAULT_TITLE
        return title


def build_chapter(post: SinglePost, platforms: Iterable[str], *, workdir: Path) -> Chapter:
    """把速发请求包成一个 Chapter（1–N 页），并给每个平台写入同一份标题/正文。"""
    images = post.images_or_default()
    if not images:
        raise ValueError("没有选择图片")
    if len(images) > MAX_IMAGES:
        raise ValueError(
            f"一次最多 {MAX_IMAGES} 张图（B站动态单条上限），当前选了 {len(images)} 张"
        )
    for image in images:
        if not Path(image).is_file():
            raise ValueError(f"图片不存在：{image}")
    title = post.build_title()
    caption = post.build_caption()
    per_platform: dict[str, Any] = {}
    for key in platforms:
        limit = TITLE_LIMITS.get(key, 60)
        # B站动态没有“标题”字段，标题会拼成正文首行；单图速发时不要多这一行
        per_platform[key] = {
            "title": "" if key == "bilibili" else title[:limit],
            "description": caption,
        }
    # B站动态的正文整条上限 900 字（caption = 标题 + 正文 + 话题）
    return Chapter(
        key="single",
        title=title,
        description=caption,
        tags=[],
        pages=list(images),
        source_dir=Path(workdir),
        raw={"platforms": per_platform},
    )


def platform_ready(app: AppConfig, key: str) -> tuple[bool, str]:
    """这个平台现在能不能发（Cookie / 必要设置是否齐）。返回 (ok, 说明)。"""
    cfg = app.platforms.get(key)
    if cfg is None:
        return False, "配置里没有这个平台"
    required = {
        "tieba": ("BDUSS",),
        "bilibili": ("SESSDATA", "bili_jct"),
        "xiaoheihe": ("cookie",),
    }.get(key, ())
    missing = [name for name in required if not str(cfg.cookies.get(name) or "").strip()]
    if missing:
        return False, "缺少 Cookie：" + "/".join(missing)
    if key == "tieba" and not str(cfg.get("forum") or "").strip():
        return False, "还没设置贴吧吧名（平台账号 → 贴吧 → 目标吧名）"
    return True, ""


def _publisher_settings(key: str, cfg: Any) -> dict[str, Any]:
    """单图速发时强制的发布方式（不动磁盘配置）。"""
    settings = dict(cfg.settings or {})
    if key == "tieba":
        # 速发：所有图放同一楼（9 张以内一楼放完），不再拆「首楼 1 张 + 续楼」
        settings["floor_mode"] = "single"
        settings["max_pages_per_post"] = max(
            int(settings.get("max_pages_per_post") or 0), MAX_IMAGES
        )
    elif key == "bilibili":
        settings["publish_mode"] = "dynamic"      # 单图发图文动态，不发专栏
        settings.setdefault("max_pages_per_post", 9)
    elif key == "xiaoheihe":
        settings["publish_mode"] = "image_text"   # 单图发图文，不发长文
    return settings


class DuplicateSubmission(FileExistsError):
    """已有相同内容记录，需用户明确确认。"""


def publish_single(
    app: AppConfig,
    post: SinglePost,
    platforms: Iterable[str],
    *,
    workdir: Path,
    progress: Optional[Callable[[str, str], None]] = None,
    record=False, allow_duplicate=False, expected_signature=None,
) -> list[PublishResult]:
    """把同一张图依次发到指定平台，返回每个平台的结果。"""
    keys = list(dict.fromkeys(key for key in platforms if key in SINGLE_PLATFORMS))
    if not keys:
        raise ValueError("没有选择任何平台")
    chapter = build_chapter(post, keys, workdir=workdir)
    signatures = inspect_chapters([chapter])
    journal = None
    if record:
        if expected_signature and signatures["single"] != expected_signature:
            raise ValueError("原图发生变化，请重新选择图片")
        if not allow_duplicate and previous(recent(app.common.output_dir), [chapter], keys, signatures):
            raise DuplicateSubmission("相同图片已有投稿或待核实记录。请先在任务中心核对，仍要再次提交吗？")
        info = {key: getattr(post, key) for key in ("url", "author", "translator",
                "typesetter", "proofreader", "title", "caption", "note")}
        (workdir / "post.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        journal = Journal(app.common.output_dir, workdir, [chapter], keys, signatures, single=True)
    results: list[PublishResult] = []
    for key in keys:
        cfg = app.platforms.get(key)
        if cfg is None:
            results.append(PublishResult.failed(key, chapter, "配置里没有这个平台"))
            continue
        ready, reason = platform_ready(app, key)
        if not ready:
            results.append(PublishResult.failed(key, chapter, reason))
            continue
        if progress:
            progress(key, f"开始发布到{SINGLE_LABELS.get(key, key)}")
        # 复制一份平台配置：单图只在这一份里改发布方式，不污染 config.yaml
        local = copy.deepcopy(cfg)
        local.enabled = True
        local.settings = _publisher_settings(key, cfg)
        publisher_cls = PLATFORM_CLASSES[key]
        try:
            publisher = publisher_cls(local, app.common, output_dir=str(workdir))
        except TypeError:  # pragma: no cover - 兼容没有 output_dir 参数的实现
            publisher = publisher_cls(local, app.common)
        def send():
            try:
                return publisher.publish(chapter)
            except PublisherError as exc:
                return PublishResult.failed(key, chapter, str(exc))
            except Exception as exc:
                LOGGER.exception("单图发布到 %s 失败", key)
                return PublishResult.failed(key, chapter, f"未预期错误：{exc}")
            finally:
                if getattr(publisher, "http", None):
                    publisher.http.close()

        result = journal.submit(key, chapter, send, local) if journal else normalize(send())
        results.append(result)
        if progress:
            mark = {"ok": "✓", "partial": "待核实"}.get(result.status, "✗")
            progress(key, f"{mark} {SINGLE_LABELS.get(key, key)}：{result.message or result.status}")
    return results
