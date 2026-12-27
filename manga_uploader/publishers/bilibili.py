"""B站（哔哩哔哩）发布。

默认发布“专栏文章”（publish_mode=article）：
1. 逐张上传正文图片（接口与字段各版本略有差异，程序按候选顺序尝试）：
   - POST https://api.bilibili.com/x/article/creative/article/upcover
   multipart 字段 binary（实测字段 file 返回 code=-400）+ csrf，
   成功返回 {code:0, data:{url}}。
2. 先保存草稿：POST /x/article/creative/draft/addupdate（不传 aid），
   拿回 data.aid；
3. 再正式提交：POST /x/article/creative/article/submit（带 aid）。

专栏支持“标签”（tags，最多 10 个）与“文集”（list_id，把同一系列的专栏归到一起）：
- 标签：POST 时带 tags=标签1,标签2（草稿/提交同一个 payload）；
- 文集：draft/submit 里带 list_id；只填了文集名时，程序会自动在
  GET /x/article/creative/list/all 里找同名文集，没有就 POST
  /x/article/creative/list/add 新建一个（可在设置里改）。

单张正文图片限制 jpg/png、≤5MB；单篇专栏图片数默认上限
max_article_pages=100，超出自动拆成多篇专栏。

旧版“图文动态”（publish_mode=dynamic）逻辑保留：
- 图片上传：POST /x/dynamic/feed/draw/upload_bfs
- 图文动态：POST /x/dynamic/feed/create/dyn，单条最多 9 张，超限拆条。
"""

from __future__ import annotations

from ..http_client import HttpError
from ..upload_progress import before_submit, cached_upload

import html
import json
import math
import mimetypes
import random
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from ..models import Chapter, CheckResult, PublishResult
from .. import composer
from ..staff_credits import article_credits
from .bilibili_opus import build_opus, card_ids
from ..util import chunk_list
from .base import BasePublisher, CaptchaRequiredError, PublisherError

# 数值型设置的安全范围（防止手改配置填成 9999 把发布拖成几小时）
IMAGE_DELAY_MAX = 60.0        # image_delay：每张图上传后最多随机等多少秒
RETRY_WAIT_MAX = 600.0        # submit_retry_wait：退避基准最大 600 秒
RETRY_WAIT_CAP = 120.0        # 单次退避最多等 120 秒
ATTEMPTS_MAX = 10             # upload_attempts / submit_attempts 上限


def _float_setting(value, default, *, lo=0.0, hi=None) -> float:
    """安全解析数值设置：非法值回退默认，并按 lo/hi 夹住。

    配置可能被手改（image_delay: abc）或填得很大（image_delay: 9999），
    直接 float() 会抛异常，照单全收又会把发布拖成几小时。
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(default)
    if math.isnan(number) or math.isinf(number):
        return float(default)
    number = max(number, lo)
    if hi is not None:
        number = min(number, hi)
    return number


def _int_setting(value, default, *, lo=1, hi=ATTEMPTS_MAX) -> int:
    """整数设置：非法值回退默认，并夹在 lo~hi 之间。"""
    return int(_float_setting(value, default, lo=lo, hi=hi))


def _int_or_zero(value) -> int:
    """宽松转 int：转不了就当 0（配置里填错不该让发布挂掉）。"""
    try:
        return int(str(value).strip() or 0)
    except (TypeError, ValueError):
        return 0


NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
# 设备指纹接口（无需登录）：返回 b_3/b_4，对应 Cookie buvid3/buvid4。
# B站 web 风控会参考这两个值，只有 SESSDATA/bili_jct 的裸请求容易被 -352 拦下。
FINGER_SPI_URL = "https://api.bilibili.com/x/frontend/finger/spi"

# 图文动态（旧）
DYNAMIC_UPLOAD_IMAGE_URL = "https://api.bilibili.com/x/dynamic/feed/draw/upload_bfs"
CREATE_DYN_URL = "https://api.bilibili.com/x/dynamic/feed/create/dyn"

# 专栏文章
OPUS_API = "https://api.bilibili.com/x/dynamic/feed"
ARTICLE_UPCOVER_URL = "https://api.bilibili.com/x/article/creative/article/upcover"
ARTICLE_DRAFT_URL = "https://api.bilibili.com/x/article/creative/draft/addupdate"
ARTICLE_SUBMIT_URL = "https://api.bilibili.com/x/article/creative/article/submit"
# 专栏文集（创作端，登录后可用）：列出我的文集 / 新建文集
CREATIVE_LIST_ALL_URL = "https://api.bilibili.com/x/article/creative/list/all"
CREATIVE_LIST_ADD_URL = "https://api.bilibili.com/x/article/creative/list/add"

ARTICLE_REFERER = "https://member.bilibili.com/platform/upload/text"
ARTICLE_EDIT_REFERER = "https://member.bilibili.com/platform/upload/text/edit"
MEMBER_ORIGIN = "https://member.bilibili.com"
WEB_ORIGIN = "https://www.bilibili.com"
# 风控类错误码：-352 风控校验失败 / -412 请求被拦截 / -509 限流
RISK_CONTROL_CODES = (-352, -412, -509)
# 发布时会自动补全的风控相关 Cookie
DEVICE_COOKIES = ("buvid3", "buvid4", "b_nut", "DedeUserID")
# 单张正文图片限制 5MB，允许 jpg/png
ARTICLE_MAX_BYTES = 5 * 1024 * 1024
ARTICLE_ALLOWED_EXTS = {".jpg", ".jpeg", ".png"}
# 专栏标签上限：B站限制 10 个 / 单个 20 字（超出截断，避免整个提交被拒）
TAG_LIMIT = 10
TAG_MAX_CHARS = 20


class BilibiliRiskControlError(PublisherError):
    """B站风控拦截（-352 等）。此时草稿通常已建好，可引导用户手动发布。"""

    def __init__(self, message: str, *, code: int | None = None, aid: str = ""):
        super().__init__(message)
        self.code = code
        self.aid = str(aid or "")


def _to_upload_jpeg(path, *, max_side: int = 3000, quality: int = 90):
    """把图片规范化成 ≤max_side 的 JPEG，用于图床 4100001 重试；失败返回 None。"""
    try:
        from PIL import Image, ImageOps
    except Exception:  # pragma: no cover - PIL 是硬依赖，这里只是兜底
        return None
    try:
        with Image.open(path) as im:
            fixed = ImageOps.exif_transpose(im).convert("RGB")
            if max(fixed.size) > max_side:
                fixed.thumbnail((max_side, max_side), Image.LANCZOS)
            out = Path(tempfile.mkdtemp()) / (Path(path).stem + "-fix.jpg")
            fixed.save(out, "JPEG", quality=quality, optimize=True)
            return out
    except Exception:
        return None


class BilibiliPublisher(BasePublisher):
    key = "bilibili"
    display_name = "B站"

    def __init__(self, cfg, common, output_dir=None):
        super().__init__(cfg, common, output_dir)
        # 文集名 → id（0 表示查过但没拿到，避免每篇专栏重复请求）
        self._list_cache: dict[str, int] = {}

    @property
    def max_pages_per_post(self) -> int:
        # 图文动态单条上限（仅 publish_mode=dynamic 使用）
        return max(1, int(self.cfg.get("max_pages_per_post", 9)))

    @property
    def article_max_pages(self) -> int:
        # 单篇专栏图片数上限
        return max(1, int(self.cfg.get("max_article_pages", 100)))

    @property
    def csrf(self) -> str:
        token = self.cfg.cookies.get("bili_jct", "")
        if not token:
            raise PublisherError("缺少 Cookie：bili_jct")
        return token

    def _mode(self, chapter: Chapter) -> str:
        meta = self._meta(chapter)
        return str(
            meta.get("publish_mode") or self.cfg.get("publish_mode") or "article"
        ).strip().lower()

    def _setting(self, chapter: Chapter, key: str, default=None):
        """平台设置：manga.json platforms.bilibili.<key> 优先，其次 config.yaml。"""
        meta = self._meta(chapter)
        if meta.get(key) is not None:
            return meta.get(key)
        return self.cfg.get(key, default)

    def _title(self, chapter: Chapter) -> str:
        """B站标题：【汉化组】中文标题（平台 meta.title 覆盖优先）。"""
        return composer.platform_title(chapter, self.key)

    def _body_text(self, chapter: Chapter) -> str:
        """B站正文：作者/社团/简介 组合（平台 meta.description 为整段覆盖）。"""
        return composer.platform_body(chapter, self.key)

    # ---------- 专栏标签 / 文集 ----------

    @staticmethod
    def split_tags(value) -> list[str]:
        """把标签设置规整成B站能用的标签列表。

        - 支持列表，或「逗号 / 顿号 / 分号 / 空白」分隔的字符串（可带 # 话题写法）；
        - 去重（保持顺序）、丢掉空项；
        - 单个标签截断到 TAG_MAX_CHARS 字，最多 TAG_LIMIT 个（B站专栏的限制）。
        """
        if value is None:
            return []
        if isinstance(value, (list, tuple, set)):
            items = [str(v) for v in value]
        else:
            items = re.split(r"[,，、;；\s]+", str(value))
        out: list[str] = []
        for item in items:
            tag = str(item).strip().lstrip("#＃").strip()
            if not tag:
                continue
            if len(tag) > TAG_MAX_CHARS:
                tag = tag[:TAG_MAX_CHARS]
            if tag not in out:
                out.append(tag)
            if len(out) >= TAG_LIMIT:
                break
        return out

    def _article_tags(self, chapter: Chapter) -> list[str]:
        """专栏标签：manga.json platforms.bilibili.tags 优先，其次 config.yaml；
        两处都没填时退回漫画顶层标签（漫画信息里的“标签”）。"""
        meta = self._meta(chapter)
        if meta.get("tags") is not None:
            return self.split_tags(meta.get("tags"))
        configured = self.cfg.get("tags")
        if configured:
            return self.split_tags(configured)
        return self.split_tags(getattr(chapter, "tags", None))

    def _my_lists(self) -> list[dict]:
        """当前登录账号的专栏文集（创作端接口，含未公开的）。"""
        try:
            resp = self.http.get(
                CREATIVE_LIST_ALL_URL, headers=self._api_headers(ARTICLE_EDIT_REFERER)
            )
        except Exception as exc:
            raise PublisherError(
                f"连不上B站（网络/代理问题）：{exc}。可先用浏览器打开 bilibili.com 确认网络"
            )
        try:
            payload = resp.json()
        except ValueError:
            raise PublisherError(f"B站 文集列表接口未返回 JSON：{resp.text[:200]}")
        if payload.get("code") != 0:
            raise PublisherError(
                f"B站 读取文集列表失败：code={payload.get('code')} {payload.get('message')}"
            )
        data = payload.get("data")
        lists = data.get("lists") if isinstance(data, dict) else None
        return [item for item in (lists or []) if isinstance(item, dict)]

    def _create_list(self, name: str) -> int:
        """新建专栏文集并返回 id（同名查重在调用方做）。"""
        try:
            resp = self.http.post(
                CREATIVE_LIST_ADD_URL,
                data={"name": name, "summary": "", "csrf": self.csrf},
                headers=self._api_headers(ARTICLE_EDIT_REFERER),
            )
        except Exception as exc:
            raise PublisherError(
                f"连不上B站（网络/代理问题）：{exc}。可先用浏览器打开 bilibili.com 确认网络"
            )
        try:
            payload = resp.json()
        except ValueError:
            raise PublisherError(f"B站 新建文集接口未返回 JSON：{resp.text[:200]}")
        if payload.get("code") != 0:
            raise PublisherError(
                f"B站 新建文集“{name}”失败：code={payload.get('code')} {payload.get('message')}"
            )
        data = payload.get("data")
        raw = data.get("id") if isinstance(data, dict) else data
        try:
            return int(raw or 0)
        except (TypeError, ValueError):
            return 0

    def _resolve_list_id(self, chapter: Chapter) -> int:
        """把「文集 id」或「文集名」解析成 list_id；只填了名字时自动查找 / 新建。

        文集属于锦上添花：接口失败（网络 / 风控）只记日志并返回 0（不加入文集），
        不阻断整篇专栏的发布。
        """
        meta = self._meta(chapter)
        explicit = _int_or_zero(meta.get("list_id"))
        if explicit > 0:
            return explicit
        name = str(meta.get("list_name") or "").strip()
        if not name:
            # 漫画里没写就用 config.yaml 里的全局设置
            explicit = _int_or_zero(self.cfg.get("list_id"))
            if explicit > 0:
                return explicit
            name = str(self.cfg.get("list_name") or "").strip()
        if not name:
            return 0
        cached = self._list_cache.get(name)
        if cached is not None:
            return cached
        try:
            for item in self._my_lists():
                if str(item.get("name") or "").strip() == name:
                    list_id = int(item.get("id") or 0)
                    if list_id:
                        self._list_cache[name] = list_id
                        self.log.info("B站 文集命中已有文集：%s（id=%s）", name, list_id)
                        return list_id
            list_id = self._create_list(name)
            if list_id:
                self._list_cache[name] = list_id
                self.log.info("B站 已新建文集：%s（id=%s）", name, list_id)
                return list_id
            self.log.warning("B站 新建文集“%s”没有返回 id，本次不加入文集", name)
        except PublisherError as exc:
            self.log.warning("B站 文集处理失败（本次不加入文集）：%s", exc)
        except Exception as exc:  # pragma: no cover - 文集失败不影响发布
            self.log.warning("B站 文集处理异常（本次不加入文集）：%s", exc)
        self._list_cache[name] = 0
        return 0

    # ---------- 公共 ----------

    # ---------- 会话 / 风控 ----------

    @staticmethod
    def _api_headers(
        referer: str = ARTICLE_REFERER, origin: str = MEMBER_ORIGIN
    ) -> dict[str, str]:
        """接口请求头：补齐 Referer / Origin / Accept，模仿会员中心网页的 XHR。

        只有 User-Agent 的裸请求（缺 Referer/Origin）更容易被判成脚本行为，
        触发 -352 风控校验失败。
        """
        return {
            "Referer": referer,
            "Origin": origin,
            "Accept": "application/json, text/plain, */*",
            "Sec-Fetch-Site": "same-site",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }

    def cookie_audit(self) -> list[str]:
        """返回缺失的风控相关 Cookie 名（自检提示用）。"""
        jar = self.http.session.cookies
        return [name for name in DEVICE_COOKIES if not jar.get(name)]

    def ensure_session(self) -> dict[str, str]:
        """补全 B站风控依赖的会话 Cookie，返回本次补上的键值。

        - buvid3 / buvid4：设备指纹，来自 /x/frontend/finger/spi（无需登录）
        - b_nut：首次访问时间戳
        - DedeUserID：登录 UID，Cookie 里没有时从 nav 接口取

        只作用于本次发布的会话，不写回配置文件。缺失这些值时，只有
        SESSDATA/bili_jct 的请求很容易被 -352 风控拦下。
        """
        added: dict[str, str] = {}
        jar = self.http.session.cookies
        if not jar.get("buvid3") or not jar.get("buvid4"):
            try:
                payload = self.http.get_json(
                    FINGER_SPI_URL,
                    headers=self._api_headers(WEB_ORIGIN + "/", WEB_ORIGIN),
                    retry=False,
                )
                data = payload.get("data") or {}
                for key, name in (("b_3", "buvid3"), ("b_4", "buvid4")):
                    value = str(data.get(key) or "").strip()
                    if value and not jar.get(name):
                        jar.set(name, value, domain=".bilibili.com")
                        added[name] = value
            except Exception as exc:
                self.log.warning("B站 获取设备指纹失败（继续发布）：%s", exc)
        if not jar.get("b_nut"):
            value = str(int(time.time()))
            jar.set("b_nut", value, domain=".bilibili.com")
            added["b_nut"] = value
        if not jar.get("DedeUserID") and not self.missing_cookies():
            try:
                payload = self.http.get_json(
                    NAV_URL,
                    headers=self._api_headers(WEB_ORIGIN + "/", WEB_ORIGIN),
                    retry=False,
                )
                mid = str((payload.get("data") or {}).get("mid") or "").strip()
                if payload.get("code") == 0 and mid and mid != "0":
                    jar.set("DedeUserID", mid, domain=".bilibili.com")
                    added["DedeUserID"] = mid
            except Exception as exc:
                self.log.warning("B站 获取 DedeUserID 失败（继续发布）：%s", exc)
        if added:
            self.log.info("B站 已自动补全会话 Cookie：%s", "、".join(sorted(added)))
        return added

    @staticmethod
    def _draft_link(aid: str) -> str:
        """草稿的手动发布入口（被风控拦下时引导去创作中心手动发）。"""
        aid = str(aid or "").strip()
        if not aid:
            return ""
        return f"https://member.bilibili.com/platform/upload/text/edit?aid={aid}"

    def check(self) -> CheckResult:
        missing = self.missing_cookies()
        if missing:
            return CheckResult(self.key, False, f"缺少 Cookie：{', '.join(missing)}")
        try:
            data = self.http.get_json(NAV_URL)
        except Exception as exc:
            return CheckResult(self.key, False, f"网络请求失败：{exc}")
        info = data.get("data") or {}
        if data.get("code") == 0 and info.get("isLogin"):
            uname = info.get("uname", "")
            mid = info.get("mid", "")
            level = (info.get("level_info") or {}).get("current_level")
            extra = []
            if level is not None:
                extra.append(f"Lv{level}")
            if info.get("mobile_verified") in (0, False):
                extra.append("手机未绑定")
            text = f"已登录：{uname} (UID {mid})"
            if extra:
                text += "（" + "，".join(extra) + "）"
            if info.get("mobile_verified") in (0, False):
                # 未绑定手机的账号发专栏基本都会被风控拦（code=-352）
                text += "。B站要求绑定手机后才能投稿，否则专栏/动态容易被 -352 拦下"
            audit = self.cookie_audit()
            if audit:
                text += (
                    "。Cookie 里缺少 "
                    + "/".join(audit)
                    + "（发布时会自动补全；把这些一起填进 config.yaml 更稳）"
                )
            return CheckResult(self.key, True, text)
        message = data.get("message") or "未登录"
        return CheckResult(self.key, False, f"登录失败：{message}")

    def identity(self) -> str:
        """当前 Cookie 对应的 B 站账号（昵称 + UID），失败返回空串。"""
        if self.missing_cookies():
            return ""
        try:
            data = self.http.get_json(NAV_URL)
        except Exception:
            return ""
        info = data.get("data") or {}
        if data.get("code") != 0 or not info.get("isLogin"):
            return ""
        name = str(info.get("uname") or "").strip()
        mid = info.get("mid") or ""
        if mid:
            return f"{name}（UID {mid}）"
        return name

    def plan(self, chapter: Chapter) -> list[str]:
        if self._mode(chapter) == "article":
            return self._plan_article(chapter)
        return self._plan_dynamic(chapter)

    def publish(self, chapter: Chapter) -> PublishResult:
        self.require_cookies()
        # 上传/提交前补全设备指纹与会话 Cookie，降低 -352 概率
        self.ensure_session()
        if not chapter.pages:
            return PublishResult.skipped(self.key, chapter, "没有图片")
        if self._mode(chapter) == "article":
            return self._publish_article(chapter)
        return self._publish_dynamic(chapter)

    def full_preview(self, chapter: Chapter) -> list[str]:
        """B站发布前全文预览：展示真实将提交的正文/HTML 结构与图片顺序。"""
        from ..comic import page_sequence_warnings
        from ..util import human_size

        mode = self._mode(chapter)
        lines = [
            "发布平台：B站（" + ("专栏文章" if mode == "article" else "图文动态") + "）",
            f"标题：{self._title(chapter)}",
        ]
        if mode == "article":
            original = int(self._setting(chapter, "original", 1))
            reprint = int(self._setting(chapter, "reprint", 0) or 0)
            tid = int(self._setting(chapter, "tid", 4) or 4)
            category = int(self._setting(chapter, "category", 0) or 0)
            credits = article_credits(chapter.raw)
            use_cards = any(row[3] for row in credits)
            target = (f"新版图文 · 草稿核对用户卡片 category={category or 15}" if use_cards
                      else f"tid={tid}（封面模板） category={category}")
            lines.append(f"提交参数：{target} original={original} reprint={reprint}")
            tags = self._article_tags(chapter)
            if use_cards and tags:
                lines.append("注意：新版图文不提交旧专栏标签：" + "、".join(tags))
            elif not use_cards:
                lines.append("标签：" + ("、".join(tags) if tags else "（无，可在“各平台发布内容”里填）"))
            lines.append(f"文集：{self._list_text(chapter)}")
            pages = len(chapter.pages)
            posts = max(1, -(-pages // self.article_max_pages))
            if posts > 1:
                lines.append(
                    f"⚠ 超过单篇上限 {self.article_max_pages} 张，将拆成 {posts} 篇专栏"
                )
            body = self._body_text(chapter)
            if body:
                lines.append("正文文本：")
                for part in body.splitlines() or [body]:
                    lines.append("  " + part)
            elif not credits:
                lines.append("（无简介文本，正文只有插图）")
            for role, name, url, account, _ in credits:
                alias = name + " " if account and name != account else ""
                target = f"【用户卡片 · {account}】" if account else name
                lines.append((role + "：" if role else "") + alias +
                             target + (" " + url if url else ""))
            # 预览只列索引与原文件信息，不真实跑图片压缩（发布时才处理，慢且改图）
            pages = chapter.pages
            lines.append(
                f"正文插图共 {len(pages)} 张（每张 1 个 figure，按此顺序插入）："
            )
            for index, page in enumerate(pages, 1):
                lines.append(
                    f"  [{index:>3}] {page.name}（{human_size(page.stat().st_size)}，"
                    "上传时自动压缩至 5MB 内）"
                )
            if pages:
                lines.append("HTML 结构示例（每页相同，仅 src 换成上传后地址）：")
                lines.append("  " + self._figure_html("…上传后返回的图片地址…"))
        else:
            lines.append("动态文案（单条正文，含话题）：")
            for part in str(self._caption(chapter)).splitlines() or [""]:
                lines.append("  " + part)
            groups = max(1, -(-len(chapter.pages) // self.max_pages_per_post))
            lines.append(f"共 {len(chapter.pages)} 张，按 {self.max_pages_per_post} 张/条拆为 {groups} 条")
            self._append_page_preview(lines, chapter)
            return lines

        warnings = page_sequence_warnings(chapter.pages)
        if warnings:
            lines.append("⚠ 源文件检查：")
            for warning in warnings:
                lines.append("  - " + warning)
        return lines

    # ---------- 专栏文章 ----------

    def _plan_article(self, chapter: Chapter) -> list[str]:
        pages = len(chapter.pages)
        posts = max(1, -(-pages // self.article_max_pages))
        rows = [
            f"发布方式：B站专栏文章（{pages} 张正文图片）",
            f"标题：{self._title(chapter)}",
        ]
        if posts > 1:
            rows.append(f"单篇上限 {self.article_max_pages} 张，将拆成 {posts} 篇专栏")
        tags = self._article_tags(chapter)
        rows.append("标签：" + ("、".join(tags) if tags else "（无）"))
        rows.append(f"文集：{self._list_text(chapter)}")
        rows.append(
            f"正文：先存草稿再正式发布；每张图压缩至 5MB 内（允许 jpg/png）"
        )
        body = self._body_text(chapter)
        if body:
            desc = body[:80]
            desc = desc + "…" if len(body) > 80 else desc
            rows.append(f"简介：{desc}")
        reprint = int(self._setting(chapter, "reprint", 0) or 0)
        original = int(self._setting(chapter, "original", 1))
        attr = "原创" if original and not reprint else ("转载" if reprint else "非原创")
        rows.append(f"作品属性：{attr}（original={original}，reprint={reprint}）")
        return rows

    def _list_text(self, chapter: Chapter) -> str:
        """文集说明文案（用于计划 / 预览，不触发查重与新建的写操作）。"""
        meta = self._meta(chapter)
        list_id = _int_or_zero(meta.get("list_id"))
        name = str(meta.get("list_name") or "").strip()
        if not name and list_id <= 0:
            list_id = _int_or_zero(self.cfg.get("list_id"))
            name = str(self.cfg.get("list_name") or "").strip()
        if name:
            return f"{name}（不存在时自动新建）"
        return f"id={list_id}" if list_id > 0 else "（不加入文集）"

    def _upload_article_image(self, page) -> str:
        mime = mimetypes.guess_type(page.path.name)[0] or "image/jpeg"
        # 实测（2026-09）：upcover 只接受字段 binary；file 会稳定返回
        # code=-400（请求错误）。保留 file 作为未来接口变更时的备用，
        # 但放在 binary 之后，避免每次上传先报一次错。
        candidates = (
            (ARTICLE_UPCOVER_URL, "binary"),
            (ARTICLE_UPCOVER_URL, "file"),
        )
        # B站偶发的单图失败：整轮接口都失败后整体重试（次数可配，默认 3）
        attempts = _int_setting(self.cfg.get("upload_attempts", 3), 3)
        last_error = "未知错误"
        for attempt in range(1, attempts + 1):
            for endpoint, field in candidates:
                try:
                    with open(page.path, "rb") as fh:
                        resp = self.http.post(
                            endpoint,
                            files={field: (page.path.name, fh, mime)},
                            data={"csrf": self.csrf},
                            headers=self._api_headers(),
                        )
                    payload = resp.json()
                except Exception as exc:  # 网络层/非 JSON 失败，换下一候选
                    last_error = str(exc)
                    self.log.warning(
                        "B站 图片 %s 上传候选失败（%s，字段 %s，第 %d/%d 轮）：%s",
                        page.path.name,
                        endpoint,
                        field,
                        attempt,
                        attempts,
                        exc,
                    )
                    continue
                code = payload.get("code")
                if code != 0:
                    last_error = str(payload.get("message") or payload)
                    # 账号/CSRF 问题重试也没用，直接失败
                    if code in (-101, -111):
                        raise PublisherError(
                            f"B站 图片上传失败（code={code}）：{last_error}（请检查 Cookie）"
                        )
                    if endpoint == candidates[-1][0] and field == candidates[-1][1]:
                        # 该轮最后一个候选也被拒，才值得提示
                        self.log.warning(
                            "B站 图片 %s 第 %d/%d 轮候选全部被拒（%s，字段 %s）：%s",
                            page.path.name,
                            attempt,
                            attempts,
                            endpoint,
                            field,
                            last_error,
                        )
                    else:
                        # 中间候选被拒是换组合的正常流程，调试日志即可
                        self.log.debug(
                            "B站 图片 %s 候选被拒（%s，字段 %s，第 %d/%d 轮）：%s",
                            page.path.name,
                            endpoint,
                            field,
                            attempt,
                            attempts,
                            last_error,
                        )
                    continue
                url = str(((payload.get("data") or {}).get("url") or "")).strip()
                if not url:
                    last_error = f"响应缺少 url：{payload}"
                    continue
                if url.startswith("//"):
                    url = "https:" + url
                elif url.startswith("http://"):
                    url = "https://" + url[len("http://"):]
                self.log.debug(
                    "B站 图片 %s 上传成功（%s，字段 %s）：%s",
                    page.path.name,
                    endpoint,
                    field,
                    url,
                )
                return url
            if attempt < attempts:
                wait = min(1.0 * attempt, 5.0)
                self.log.info(
                    "B站 图片 %s 第 %d/%d 轮全部上传候选失败，%s 秒后自动重试",
                    page.path.name,
                    attempt,
                    attempts,
                    wait,
                )
                time.sleep(wait)
        raise PublisherError(
            f"B站 图片 {page.path.name} 上传失败（已自动重试 {attempts} 轮）：{last_error}"
        )

    @staticmethod
    def _figure_html(url: str) -> str:
        return (
            '<figure contenteditable="false" class="img-box">'
            f'<img src="{url}"/>'
            '<figcaption class="caption" contenteditable=""></figcaption>'
            "</figure>"
        )

    def _article_content(self, chapter: Chapter, urls: list[str]) -> str:
        parts: list[str] = []
        body = self._body_text(chapter)
        for line in body.splitlines():
            line = line.strip()
            if not line:
                continue
            parts.append(f"<p>{html.escape(line)}</p>")
        credits = article_credits(chapter.raw)
        if parts and credits:
            parts.append("<hr/>")
        for role, name, url, account, _ in credits:
            if account:
                raise PublisherError("用户卡片需要新版图文接口，已阻止降级为普通链接")
            prefix = html.escape(role) + "：" if role else ""
            label = html.escape(name)
            if url:
                label = f'<a href="{url}">{label}</a>'
            parts.append(f"<p>{prefix}{label}</p>")
        if not parts:
            parts.append("<p><br/></p>")
        for url in urls:
            parts.append(self._figure_html(url))
        return "".join(parts)

    def _article_post_data(
        self, chapter: Chapter, content: str, cover_url: str = "", aid: int = 0
    ) -> dict:
        original = int(self._setting(chapter, "original", 1))
        reprint = int(self._setting(chapter, "reprint", 0) or 0)
        category = int(self._setting(chapter, "category", 0) or 0)
        tid = int(self._setting(chapter, "tid", 4) or 4)
        tags = self._article_tags(chapter)
        list_id = self._resolve_list_id(chapter)
        data = {
            "title": self._title(chapter)[:64],
            "content": content,
            "category": str(category),
            # 文集 id（0 = 不加入文集）
            "list_id": str(max(0, list_id)),
            "tid": str(tid),
            "reprint": str(reprint),
            "original": str(original),
            "media_id": 0,
            "spoiler": 0,
            "csrf": self.csrf,
        }
        if tags:
            # 标签：逗号分隔（实测 draft/submit 都认这个写法，最多 10 个）
            data["tags"] = ",".join(tags)
        if cover_url:
            # 封面缩略图用正文第一张图（origin_image_urls 与 image_urls 需同时给出）
            data["origin_image_urls"] = cover_url
            data["image_urls"] = cover_url
        if aid:
            data["aid"] = str(aid)
        return data

    @staticmethod
    def _needs_captcha(payload: dict) -> bool:
        """响应里带 v_voucher / gaia_vtoken：要求人机验证，重试没用。"""
        data = payload.get("data")
        if not isinstance(data, dict):
            return False
        return bool(data.get("v_voucher") or data.get("gaia_vtoken"))

    def _raise_api_error(self, tag: str, payload: dict, aid: str = "") -> None:
        code = payload.get("code")
        data = payload.get("data")
        if not isinstance(data, dict):
            data = {}
        tips = {
            -101: "账号未登录，Cookie 可能过期",
            -111: "CSRF 校验失败，请刷新 bili_jct",
            -400: "请求参数被平台拒绝（可能是标题/正文/分类格式问题）",
            -403: "账号权限不足（多为未绑定手机/未实名/新号等级过低）",
            -404: "草稿不存在，可能已被删除",
            -352: (
                "被B站风控拦截（服务端判定，不是程序 bug）。常见原因：账号未绑定手机/未实名、"
                "等级过低、短时间提交太多，或当前网络出口（机房 IP、代理/VPN）被B站标记。"
                "程序已自动补全设备指纹 Cookie 并按指数退避重试过；仍失败请按顺序处理："
                "① 直接去B站创作中心手动发布这篇草稿；"
                "② 把 image_delay 调到 1~2 秒（0~60 秒），隔几十分钟再发；"
                "③ 关代理/VPN 或换网络（手机热点）后重试；"
                "④ 用该账号在网页端手动发一篇专栏，确认账号本身有投稿权限"
            ),
            -412: "请求被B站拦截（风控/频率限制），请降低频率或换网络后重试",
            -509: "请求过于频繁，B站已限流，请等待一段时间再发",
        }
        message = payload.get("message") or payload
        text = f"B站 专栏{tag}失败（code={code}）：{message}"
        if code in tips:
            text += f"。{tips[code]}"
        if self._needs_captcha(payload):
            error = CaptchaRequiredError(
                text
                + "。B站下发了人机验证（v_voucher）：请先用浏览器登录会员中心完成验证，"
                "再回来重新发布"
            )
            error.aid = str(aid or "")  # 草稿可能已存在，交给上层保留草稿
            raise error
        if code in RISK_CONTROL_CODES:
            raise BilibiliRiskControlError(text, code=code, aid=aid)
        raise PublisherError(text)

    def _opus_request(self, path, body=None, aid=""):
        headers = self._api_headers(MEMBER_ORIGIN + "/york/read-editor")
        url = OPUS_API + path
        if body is None:
            resp = self.http.get(url, params={"article_id": aid}, headers=headers)
        else:
            params = {"csrf": self.csrf}
            if aid:
                params["gaia_source"] = "main_web"
            resp = self.http.post(url, params=params, json=body, headers=headers,
                                  allow_redirects=False, retry=False)
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict) or "code" not in payload:
            raise PublisherError("提交结果待核实，B站图文接口响应异常")
        if payload["code"] != 0:
            self._raise_api_error("图文名片", payload, aid)
        info = payload.get("data")
        return info if isinstance(info, dict) else {}

    def _draft_opus(self, data, opus, body):
        arg = {"type": 4, "template_id": 1, "category_id": int(data["category"]) or 15,
               "title": data["title"], "private_pub": 2, "reprint": int(data["reprint"]),
               "original": int(data["original"]), "list_id": int(data["list_id"]),
               "image_urls": [data["image_urls"]], "summary": body[:250], "opus": opus}
        info = self._opus_request("/article/draft/add", {"arg": arg})
        aid = str(info.get("article_id") or "")
        if not aid.isdecimal() or int(aid) == 0:
            raise PublisherError("提交结果待核实，B站图文草稿缺少 article_id")
        return aid

    def _submit_opus(self, aid, data, opus):
        info = self._opus_request("/article/draft/view", aid=aid)
        try:
            draft = info["draft"]
            expected = card_ids(opus)
            verified = (expected and str(draft["article_id"]) == aid
                        and card_ids(draft["opus"]) == expected)
        except (KeyError, TypeError, AttributeError):
            verified = False
        if not verified:
            raise PublisherError("B站草稿未能核实全部 Staff 用户卡片，已停止发布，请在创作中心检查草稿")
        article = {"category_id": int(data["category"]) or 15, "list_id": int(data["list_id"]),
                   "originality": int(data["original"]), "reproduced": int(data["reprint"]),
                   "cover": [{"url": data["image_urls"]}]}
        mid = self.cfg.cookies.get("DedeUserID") or "0"
        req = {"upload_id": f"{mid}_{int(time.time())}_{random.randrange(10000)}",
               "opus": {**opus, "article": article}, "scene": 12,
               "meta": {"app_meta": {"from": "create.creative.h5", "mobi_app": "web"}},
               "option": {"private_pub": 2, "close_comment": 0, "up_choose_comment": 0}}
        info = self._opus_request("/create/opus", {"raw_content": "", "draft_id_str": aid,
                                                   "opus_req": req}, aid)
        dyn_id = str(info.get("dyn_id_str") or info.get("dyn_id") or "")
        if not dyn_id.isdecimal() or int(dyn_id) == 0:
            raise PublisherError("提交结果待核实，B站未返回图文 ID，请先检查投稿管理，勿重复提交")
        return f"https://www.bilibili.com/opus/{dyn_id}"

    def _draft_article(self, data: dict) -> str:
        resp = self.http.post(
            ARTICLE_DRAFT_URL, data=data, headers=self._api_headers(ARTICLE_EDIT_REFERER)
        )
        try:
            payload = resp.json()
        except ValueError:
            raise PublisherError(f"提交结果待核实，B站 草稿接口未返回 JSON：{resp.text[:200]}")
        if payload.get("code") != 0:
            self.http._dump(resp, tag="bilibili-article-draft")
            self._raise_api_error("草稿保存", payload)
        aid = str(((payload.get("data") or {}).get("aid") or "")).strip()
        if not aid:
            self.http._dump(resp, tag="bilibili-article-draft")
            raise PublisherError(f"提交结果待核实，B站 草稿响应缺少 aid：{payload}")
        return aid

    def _final_article_id(self, payload: dict, aid: str) -> str:
        """提交响应里的正式文章 id；找不到时退回草稿 aid（旧逻辑）。"""
        info = payload.get("data")
        if not isinstance(info, dict):
            info = {}
        candidates = ("cvid", "cv_id", "article_id", "art_id", "id", "aid")
        for key in candidates:
            value = info.get(key)
            if value not in (None, "", 0, "0"):
                self.log.info("B站 发布成功：草稿 aid=%s → 正式 id=%s", aid, value)
                return str(value)
        self.log.warning(
            "B站 提交接口响应未带正式文章 id，退回草稿 aid；data=%s", str(info)[:300]
        )
        return aid

    def _submit_article(self, aid: str, data: dict) -> str:
        """正式提交专栏。

        被风控拦（-352/-412/-509）不是参数问题，等一会儿往往就能过：
        按 submit_retry_wait × 2^(n-1) + 随机抖动退避重试（单次最多等 120 秒），
        重试前刷新设备指纹。
        """
        data = dict(data)
        data["aid"] = aid
        attempts = _int_setting(self.cfg.get("submit_attempts", 3), 3)
        base_wait = _float_setting(
            self.cfg.get("submit_retry_wait", 5), 5, lo=0.0, hi=RETRY_WAIT_MAX
        )
        for attempt in range(1, attempts + 1):
            resp = self.http.post(
                ARTICLE_SUBMIT_URL, data=data, headers=self._api_headers(ARTICLE_EDIT_REFERER)
            )
            try:
                payload = resp.json()
            except ValueError:
                raise PublisherError(f"提交结果待核实，B站 提交接口未返回 JSON：{resp.text[:200]}")
            if payload.get("code") == 0:
                return self._final_article_id(payload, aid)
            self.http._dump(resp, tag="bilibili-article-submit")
            code = payload.get("code")
            if (
                attempt < attempts
                and code in RISK_CONTROL_CODES
                and not self._needs_captcha(payload)
            ):
                wait = min(
                    base_wait * (2 ** (attempt - 1)) + random.uniform(0.0, 1.5),
                    RETRY_WAIT_CAP,
                )
                self.log.warning(
                    "B站 提交被风控拦截（code=%s，第 %d/%d 次），%.1f 秒后重试",
                    code,
                    attempt,
                    attempts,
                    wait,
                )
                if wait > 0:
                    time.sleep(wait)
                self.ensure_session()
                continue
            self._raise_api_error("发布", payload, aid=aid)
        raise BilibiliRiskControlError(  # pragma: no cover - 循环内必然 return/raise
            f"B站 专栏发布失败：重试 {attempts} 次仍被风控拦截", aid=aid
        )

    def _publish_article(self, chapter: Chapter) -> PublishResult:
        pages = self.prepare_pages(
            chapter, allowed_exts=ARTICLE_ALLOWED_EXTS, max_bytes=ARTICLE_MAX_BYTES
        )
        try:
            cover_url = self._cover_from_settings(chapter, pages)
            groups = chunk_list(pages, self.article_max_pages)
            published: list[str] = []
            errors: list[str] = []
            drafts: list[str] = []
            page_done = 0
            for index, group in enumerate(groups, 1):
                aid = ""
                try:
                    urls: list[str] = []
                    for page_index, page in enumerate(group, 1):
                        self.progress(
                            "upload",
                            page_done,
                            len(pages),
                            f"正在上传图片 {page_done + 1}/{len(pages)}"
                            f"（第 {index}/{len(groups)} 篇专栏）",
                            chapter_key=chapter.key,
                        )
                        self.log.info(
                            "上传专栏图片 %d/%d（第 %d/%d 篇）：%s",
                            page_index,
                            len(group),
                            index,
                            len(groups),
                            page.path.name,
                        )
                        urls.append(cached_upload(page, "article", lambda: self._upload_article_image(page)))
                        page_done += 1
                        self.progress(
                            "upload",
                            page_done,
                            len(pages),
                            f"已上传图片 {page_done}/{len(pages)}",
                            chapter_key=chapter.key,
                        )
                        # 固定间隔（common.interval_seconds）+ 随机抖动（image_delay），
                        # 让请求节奏更像人工操作；被 -352 拦过就把 image_delay 调到 1~2
                        # （image_delay 上限 60 秒，见 IMAGE_DELAY_MAX）
                        wait = _float_setting(
                            self.common.interval_seconds, 0.0, lo=0.0, hi=RETRY_WAIT_MAX
                        )
                        jitter = _float_setting(
                            self.cfg.get("image_delay", 0),
                            0.0,
                            lo=0.0,
                            hi=IMAGE_DELAY_MAX,
                        )
                        if jitter:
                            wait += random.uniform(0.0, jitter)
                        if wait:
                            time.sleep(wait)

                    credits = article_credits(chapter.raw)
                    use_cards = any(row[3] for row in credits)
                    content = "" if use_cards else self._article_content(chapter, urls)
                    data = self._article_post_data(
                        chapter, content, cover_url=cover_url or urls[0]
                    )
                    if use_cards and data.pop("tags", None):
                        self.log.warning("新版图文用户卡片模式不提交旧专栏标签")
                    self.log.info(
                        "专栏参数：标签=%s 文集=%s",
                        data.get("tags") or "（无）",
                        data.get("list_id") or "0",
                    )
                    self.log.info(
                        "保存专栏草稿 %d/%d：%s", index, len(groups), data["title"]
                    )
                    if use_cards:
                        body = self._body_text(chapter)
                        opus = build_opus(data, body, credits, group, urls)
                        before_submit()
                        aid = self._draft_opus(data, opus, body)
                        url = self._submit_opus(aid, data, opus)
                    else:
                        before_submit()
                        aid = self._draft_article(data)
                        final_id = self._submit_article(aid, data)
                        url = f"https://www.bilibili.com/read/cv{final_id}"
                    published.append(url)
                    self.log.info("专栏发布成功：草稿 aid=%s → %s", aid, url)
                    self.progress(
                        "article",
                        index,
                        len(groups),
                        f"第 {index}/{len(groups)} 篇专栏已发布",
                        chapter_key=chapter.key,
                    )
                except (BilibiliRiskControlError, CaptchaRequiredError) as exc:
                    # 风控拦截/要求人机验证时草稿已经建好：留草稿并给出手动
                    # 发布入口，避免用户白传一遍图还得自己重做
                    draft_aid = str(getattr(exc, "aid", "") or "")
                    errors.append(f"第 {index} 篇专栏失败：{exc}")
                    link = self._draft_link(draft_aid)
                    if link:
                        drafts.append(link)
                    self.log.error("第 %d 篇专栏被风控拦截：%s", index, exc)
                    if link:
                        self.log.warning(
                            "第 %d 篇已保存为草稿（aid=%s），可在B站创作中心一键手动发布：%s",
                            index,
                            draft_aid,
                            link,
                        )
                    continue
                except (PublisherError, HttpError) as exc:
                    if aid:
                        drafts.append(self._draft_link(str(aid)))
                    errors.append(f"第 {index} 篇专栏失败：{exc}")
                    self.log.error("第 %d 篇专栏失败：%s", index, exc)
                    continue

            if errors:
                note = ""
                if drafts:
                    note = (
                        "。已保留草稿（B站创作中心 → 投稿管理 → 专栏草稿），"
                        "可在这里手动发布：" + "，".join(drafts)
                    )
                return PublishResult.partial(
                    self.key,
                    chapter,
                    url=published[0] if published else (drafts[0] if drafts else ""),
                    message=f"部分失败：{'; '.join(errors)}{note}",
                    urls=published,
                    drafts=drafts,
                    mode="article",
                )
            note = f"已拆成 {len(published)} 篇专栏" if len(published) > 1 else "已发布为专栏文章"
            return PublishResult.ok(
                self.key,
                chapter,
                url=published[0],
                message=f"{note}，共 {len(pages)} 页",
                urls=published,
                mode="article",
                pages=len(pages),
            )
        finally:
            self.cleanup_prepared(chapter)

    def _cover_from_settings(self, chapter: Chapter, pages) -> str | None:
        """按 manga.json 的 bilibili.cover 设置生成/上传封面。

        默认返回 None（用正文第一张图当封面）；可手动选择第一页的截取范围，
        或使用自定义上传的封面文件。
        """
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace

        from PIL import Image

        meta = self._meta(chapter)
        cover = meta.get("cover") if isinstance(meta.get("cover"), dict) else {}
        mode = str(cover.get("mode") or "first")
        src = None
        crop = None
        if mode == "custom":
            custom = chapter.source_dir / "_cover_custom.bin"
            if custom.is_file():
                src = custom
        else:
            raw_crop = cover.get("crop")
            if (
                isinstance(raw_crop, (list, tuple))
                and len(raw_crop) == 4
                and pages
            ):
                x, y, w, h = [float(v) for v in raw_crop]
                if not (x <= 0.001 and y <= 0.001 and w >= 0.999 and h >= 0.999):
                    crop = (x, y, w, h)
                    src = pages[0].path
        if src is None:
            return None
        fd, tmp_path = tempfile.mkstemp(suffix=".jpg", prefix="bcover_")
        import os

        os.close(fd)
        tmp = Path(tmp_path)
        try:
            with Image.open(src) as img:
                image = img.convert("RGB")
                if crop is not None:
                    iw, ih = image.size
                    x, y, w, h = crop
                    box = (
                        max(0, int(x * iw)),
                        max(0, int(y * ih)),
                        min(iw, int((x + w) * iw)),
                        min(ih, int((y + h) * ih)),
                    )
                    if box[2] > box[0] and box[3] > box[1]:
                        image = image.crop(box)
                image.save(tmp, "JPEG", quality=92)
            page = SimpleNamespace(path=tmp, name=tmp.name)
            return self._upload_article_image(page)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    # ---------- 图文动态（旧，可选） ----------

    def _plan_dynamic(self, chapter: Chapter) -> list[str]:
        pages = len(chapter.pages)
        posts = max(1, -(-pages // self.max_pages_per_post))
        body = self._body_text(chapter)
        return [
            f"发布方式：B站图文动态（publish_mode=dynamic）",
            f"上传 {pages} 张图片（jpg/png/gif，单条最多 {self.max_pages_per_post} 张）",
            f"预计发布 {posts} 条图文动态",
            f"标题：{self._title(chapter)}",
            f"正文：{(body[:80] + '…') if len(body) > 80 else body}",
        ]

    def _topics_text(self, chapter: Chapter) -> str:
        meta = self._meta(chapter)
        topics = meta.get("topics") or self.cfg.get("topics", ["#原创漫画#"])
        if isinstance(topics, str):
            topics = [topics]
        result = []
        for topic in topics:
            topic = str(topic).strip()
            if topic and not topic.startswith("#"):
                topic = f"#{topic}#"
            result.append(topic)
        return "\n".join(result)

    def _caption(self, chapter: Chapter) -> str:
        meta = self._meta(chapter)
        lines = [self._title(chapter)]
        body = str(meta.get("caption") or self._body_text(chapter)).strip()
        if body:
            lines.append("")
            lines.append(body)
        topics = self._topics_text(chapter)
        if topics:
            lines.append("")
            lines.append(topics)
        text = "\n".join(lines).strip()
        if len(text) > 900:
            text = text[:897] + "…"
        return text

    def _send_dynamic_file(self, url: str, headers: dict, path, category: str) -> dict:
        with open(path, "rb") as fh:
            data = {
                "file_up": (getattr(path, "name", "image"), fh, "application/octet-stream"),
                "category": category,
                "biz": "new_dyn",
            }
            resp = self.http.post(url, files=data, headers=headers)
        try:
            payload = resp.json()
        except ValueError as exc:
            raise PublisherError(
                f"B站 图片上传接口未返回 JSON：{resp.text[:200]}"
            ) from exc
        if payload.get("code") != 0:
            self.http._dump(resp, tag="bilibili-upload")
        return payload

    def _upload_dynamic_image(self, page, category: str) -> dict:
        # 动态图床上传要**在 query 里**带 csrf：只放 multipart 表单里会回
        # code=-111「CSRF 校验失败」（2026-12 实测；专栏/文集那类表单接口仍用表单 csrf）
        url = f"{DYNAMIC_UPLOAD_IMAGE_URL}?csrf={quote(self.csrf)}"
        headers = {"Referer": "https://t.bilibili.com/", "Origin": "https://t.bilibili.com"}
        payload = self._send_dynamic_file(url, headers, page.path, category)
        if payload.get("code") == 4100001:
            # 4100001「参数错误」：图床对格式/尺寸挑剔（EXIF 旋转图、超大长图、gif 等），
            # 把图规范化成 ≤3000px 的 JPEG 再传一次，能覆盖绝大多数情况。
            self.log.warning(
                "B站 图片上传回 4100001（参数错误），转成 JPEG 后重试：%s", page.path.name
            )
            fixed = _to_upload_jpeg(page.path)
            if fixed is not None:
                payload = self._send_dynamic_file(url, headers, fixed, category)
                if payload.get("code") == 0:
                    self.log.info("转 JPEG 后上传成功：%s", page.path.name)
        if payload.get("code") != 0:
            code = payload.get("code")
            hint = {
                -101: "账号未登录，Cookie 可能过期",
                -111: "CSRF 校验失败，请刷新 bili_jct（或换用整段 Cookie 重新粘贴）",
                -352: "风控校验失败，稍后重试或先手动发一条动态",
                4100001: "图片格式/尺寸不被接受（已自动转 JPEG 重试仍失败，可先把这张图另存为普通 JPG 再发）",
            }.get(code, "")
            raise PublisherError(
                f"B站 图片上传失败（code={code}）：{payload.get('message') or payload}"
                + ("。" + hint if hint else "")
            )
        info = payload.get("data") or {}
        if not info.get("image_url"):
            raise PublisherError(f"B站 上传响应缺少 image_url：{payload}")
        return {
            "img_src": info["image_url"],
            "img_width": int(info.get("image_width", page.width) or page.width),
            "img_height": int(info.get("image_height", page.height) or page.height),
            "img_size": float(info.get("img_size") or page.size_kb),
        }

    def _create_dynamic(self, caption: str, pics: list[dict]) -> str:
        upload_id = f"0_{int(time.time())}_{random.randint(1000, 9999)}"
        body = {
            "dyn_req": {
                "content": {"contents": [{"raw_text": caption, "type": 1, "biz_id": ""}]},
                "pics": pics,
                "scene": 2,
                "upload_id": upload_id,
            }
        }
        resp = self.http.post(
            f"{CREATE_DYN_URL}?csrf={quote(self.csrf)}",
            data=json.dumps(body),
            headers={"Content-Type": "application/json"},
        )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise PublisherError("提交结果待核实，动态接口没有返回有效回执") from exc
        if payload.get("code") != 0:
            self.http._dump(resp, tag="bilibili-dyn")
            code = payload.get("code")
            tips = {
                -101: "账号未登录，Cookie 可能过期",
                -111: "CSRF 校验失败，请刷新 bili_jct",
                4126021: "账号未绑定手机，无法发布动态",
            }
            raise PublisherError(
                f"B站 动态发布失败（code={code}）：{payload.get('message') or payload}"
                + ("。" + tips[code] if code in tips else "")
            )
        dyn_id = (payload.get("data") or {}).get("dyn_id_str") or ""
        if not dyn_id:
            raise PublisherError(f"提交结果待核实，B站响应缺少 dyn_id_str：{payload}")
        return dyn_id

    def _publish_dynamic(self, chapter: Chapter) -> PublishResult:
        meta = self._meta(chapter)
        category = str(meta.get("image_category") or self.cfg.get("image_category", "draw"))
        allowed = {".jpg", ".jpeg", ".png", ".gif"}
        pages = self.prepare_pages(chapter, allowed_exts=allowed)
        try:
            caption = self._caption(chapter)
            groups = chunk_list(pages, self.max_pages_per_post)
            published: list[str] = []
            errors: list[str] = []
            page_done = 0
            for index, group in enumerate(groups, 1):
                try:
                    pics = []
                    for page in group:
                        self.progress(
                            "upload",
                            page_done,
                            len(pages),
                            f"正在上传图片 {page_done + 1}/{len(pages)}"
                            f"（第 {index}/{len(groups)} 条动态）",
                            chapter_key=chapter.key,
                        )
                        self.log.info("上传图片 %s（第 %d/%d 组）", page.path.name, index, len(groups))
                        pics.append(cached_upload(page, category, lambda: self._upload_dynamic_image(page, category)))
                        page_done += 1
                        self.progress(
                            "upload",
                            page_done,
                            len(pages),
                            f"已上传图片 {page_done}/{len(pages)}",
                            chapter_key=chapter.key,
                        )
                    part_caption = caption
                    if len(groups) > 1:
                        part_caption = f"{caption}\n（第 {index}/{len(groups)} 部分）"
                    before_submit()
                    dyn_id = self._create_dynamic(part_caption, pics)
                    url = f"https://t.bilibili.com/{dyn_id}"
                    published.append(url)
                    self.log.info("动态发布成功：%s", url)
                    self.progress(
                        "dynamic",
                        index,
                        len(groups),
                        f"第 {index}/{len(groups)} 条动态已发布",
                        chapter_key=chapter.key,
                    )
                except (PublisherError, HttpError) as exc:
                    errors.append(f"第 {index} 条动态失败：{exc}")
                    self.log.error("第 %d 条动态失败：%s", index, exc)
                    continue

            if errors:
                return PublishResult.partial(
                    self.key,
                    chapter,
                    url=published[0] if published else "",
                    message=f"部分失败：{'; '.join(errors)}",
                    urls=published,
                    mode="dynamic",
                )
            note = "已拆分为多条动态" if len(published) > 1 else ""
            return PublishResult.ok(
                self.key,
                chapter,
                url=published[0],
                message=note or f"共 {len(pages)} 页",
                urls=published,
                mode="dynamic",
                pages=len(pages),
            )
        finally:
            self.cleanup_prepared(chapter)
