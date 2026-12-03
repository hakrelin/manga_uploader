"""小黑盒（xiaoheihe.cn）发布（图文 / 文章自动选择）。

小黑盒没有公开的发帖接口，网页“创作中心”走带签名的 api.xiaoheihe.cn。
本实现按网页端行为复刻（2026-09 实测）：

1. 签名：每个请求带 hkey/_time/nonce + 平台参数。hkey 由路径、时间戳、
   nonce 经站点字符映射/MD5 混淆生成，纯 Python 实现（无 Node 依赖）。
2. 传图：POST /bbs/app/api/qcloud/cos/upload/info/v2 预占位拿
   bucket/key → POST token/v2 拿 COS 临时密钥 → 用腾讯 COS SDK 直传
   → POST callback/v2 确认并拿到 CDN 地址。
3. 发文：POST /bbs/app/api/link/post，正文结构与网页编辑器一致：
   - 图文（link_tag=27）：text=[{"type":"text","text":"<p>…</p>"},
     {"type":"img","url":…,"width":…,"height":…}]；
   - 文章（link_tag=11）：text=[{"type":"html","text":"<p>…</p><p><img …/></p>"},
     {"type":"img","url":…}]。文章渲染只认第一个 html 块里的 HTML
     （网页端 renderArticle 直接取 content[0].text），所以正文图片必须写进
     html 里；只给 img 块会出现“发布成功但文章里没有图”。
   draft=1 只存草稿（创作中心草稿箱可见），不传即正式发布。

发布形式按页数自动选择：≤30 页发图文，>30 页发文章（文章单帖上限
100 张图，超出继续自动拆帖）。标题/正文组合与 B站一致
（【汉化组】中文标题 + 作者/社团/简介正文）。关联社区默认
东方夜雀食堂 + 东方冰之勇者记；内容声明默认“转载 / 已授权 / 站外
bilibili”（有授权转载场景，可按需在 config 覆盖）。

Cookie 说明：直接粘贴访问 xiaoheihe.cn 时的整段 Cookie 即可
（含 pkey/user_pkey/heybox_id/session_token 等）。配置键为
platforms.xiaoheihe.cookies.cookie（整段文本），heybox_id 也直接
从这段文本中解析，无需单独填写。
"""

from __future__ import annotations

import base64
import hashlib
import html
import hmac
import json
import math
import mimetypes
import os
import random
import re
import time
from urllib.parse import urlencode

from ..models import Chapter, CheckResult, PublishResult
from .. import composer
from ..util import chunk_list, human_size, mask_secret
from .base import BasePublisher, PublisherError

API = "https://api.xiaoheihe.cn"
WEB = "https://www.xiaoheihe.cn"
EDITOR_URL = f"{WEB}/creator/editor/draft/image_text"

INFO_URL = "/bbs/app/api/qcloud/cos/upload/info/v2"
TOKEN_URL = "/bbs/app/api/qcloud/cos/upload/token/v2"
CALLBACK_URL = "/bbs/app/api/qcloud/cos/upload/callback/v2"
POST_URL = "/bbs/app/api/link/post"
COMMENT_CREATE_URL = "/bbs/app/comment/create"
DELETE_URL = "/bbs/app/link/delete"
EDIT_INFO_URL = "/bbs/app/link/edit/info"
TOPIC_SELECT_URL = "/bbs/app/api/post_editor/topic_selection/index"
DRAFTS_URL = "/bbs/app/link/drafts"
DRAFT_BOX_REFERER = f"{WEB}/creator/draft"

_CHARSET = "AB45STUVWZEFGJ6CH01D237IXYPQRKLMN89"
_DEFAULT_DEVICE_ID = "2c2fef8385ccef915e3b3caf94e3aa06"

# 图文单帖上限（网页实测 pic_link_limit.pic_limit = 30）
# 图文单帖上限（站点硬上限 30）；文章单帖上限 100
DEFAULT_IMAGE_TEXT_MAX_PAGES = 30
DEFAULT_ARTICLE_MAX_PAGES = 100
# 默认关联社区：东方夜雀食堂、东方冰之勇者记（2026-09 实测 topic_id）
DEFAULT_TOPIC_IDS = "431327,477625"
# 服务端正文上限（/bbs/app/profile/post/limits 实测 30000 字）
MAX_DESC_CHARS = 30000
# 单帖达到图片上限后，剩下的图片怎么处理：
#   comment（默认）= 发到首帖的评论区（同一帖里看完，不刷屏）
#   post          = 再发一帖（旧行为）
DEFAULT_OVERFLOW_MODE = "comment"
# 每条评论最多带几张图（站点没公开上限，实测按 9 张一组最稳）
DEFAULT_COMMENT_MAX_PAGES = 9


# ---------------------------------------------------------------- 签名

def _f3(e: int) -> int:
    return ((e << 1) ^ 27) & 255 if e & 128 else (e << 1) & 255


def _pc(e: int) -> int:
    return _f3(e) ^ e


def _sf(e: int) -> int:
    return _pc(_f3(e))


def _lh(e: int) -> int:
    return _sf(_pc(_f3(e)))


def _ig(e: int) -> int:
    return _lh(e) ^ _sf(e) ^ _pc(e)


def _km(arr: list[int]) -> list[int]:
    t = [
        _ig(arr[0]) ^ _lh(arr[1]) ^ _sf(arr[2]) ^ _pc(arr[3]),
        _pc(arr[0]) ^ _ig(arr[1]) ^ _lh(arr[2]) ^ _sf(arr[3]),
        _sf(arr[0]) ^ _pc(arr[1]) ^ _ig(arr[2]) ^ _lh(arr[3]),
        _lh(arr[0]) ^ _sf(arr[1]) ^ _pc(arr[2]) ^ _ig(arr[3]),
    ]
    # 与站点实现一致：只替换前 4 位，返回完整数组（后 2 位参与求和）
    arr[0], arr[1], arr[2], arr[3] = t
    return arr


def _map_char(text: str, charset: str, end: int) -> str:
    head = charset[:end]
    return "".join(head[ord(ch) % len(head)] for ch in text)


def _map_str(text: str, charset: str) -> str:
    return "".join(charset[ord(ch) % len(charset)] for ch in text)


def _interleave(parts: list[str]) -> str:
    out: list[str] = []
    for i in range(max(len(p) for p in parts)):
        for part in parts:
            if i < len(part):
                out.append(part[i])
    return "".join(out)


def _hkey(path: str, timestamp: int, nonce: str) -> str:
    """小黑盒 hkey：字符映射 + 交错 + MD5 + 字节混淆校验和。"""
    path = "/" + "/".join(p for p in path.split("/") if p) + "/"
    comp1 = _map_char(str(timestamp), _CHARSET, -2)
    comp2 = _map_str(path, _CHARSET)
    comp3 = _map_str(nonce, _CHARSET)
    inter = _interleave([comp1, comp2, comp3])[:20]
    digest = hashlib.md5(inter.encode("utf-8")).hexdigest()
    checksum = sum(_km([ord(c) for c in digest[-6:]])) % 100
    prefix = _map_char(digest[:5], _CHARSET, -4)
    return prefix + str(checksum).zfill(2)


def _nonce() -> str:
    return hashlib.md5(
        f"{time.time()}{random.random()}{os.urandom(8).hex()}".encode()
    ).hexdigest().upper()


# 网页端请求签名用的固定盐（前端源码里的 FM 常量）：评论等接口要求 `_rnd` 参数
_RND_SALT = "Z7mFG4tQp9Ws2LxB8H"

# rnd=16（发帖等接口）用的固定 AES-256-GCM 密钥与 AAD，抄自网页端 aSe()：
#   plaintext = JSON.stringify([_time, nonce, pathname])，pathname 以 "/" 结尾
#   输出 = "16:" + base64url(iv(12) || ciphertext || tag(16))
_RND16_KEY = base64.b64decode("HFFSTsqmvG3uGxPNXDQW+1VARfqgG4nT6LS1PX7F8NQ=")
_RND16_AAD = b"heybox-rnd:v16"


def _rnd16(path: str, timestamp: int, nonce: str) -> str:
    """发帖等接口的 `_rnd=16:…`（网页端 rnd=16 分支，2026-11 实测）。

    少了它，`/bbs/app/api/link/post` 会直接回「缺失参数」——这正是 11-12 小黑盒
    一直发不出去的原因（body 字段早就对齐了，差的只是这个签名参数）。
    """
    from Crypto.Cipher import AES
    from Crypto.Random import get_random_bytes

    normalized = "/" + "/".join(p for p in path.split("/") if p) + "/"
    plaintext = json.dumps([str(timestamp), nonce, normalized], separators=(",", ":"))
    iv = get_random_bytes(12)
    cipher = AES.new(_RND16_KEY, AES.MODE_GCM, nonce=iv, mac_len=16)
    cipher.update(_RND16_AAD)
    body, tag = cipher.encrypt_and_digest(plaintext.encode("utf-8"))
    return "16:" + base64.urlsafe_b64encode(iv + body + tag).rstrip(b"=").decode()


def _rnd(nonce: str, timestamp: int) -> str:
    """评论接口的 `_rnd` 参数（网页端 vEe 拦截器，2026-09 版实测一致）。

    网页端实现：
        FM = "Z7mFG4tQp9Ws2LxB8H"
        msg = FM + nonce + f"{_time}:{nonce}"
        _rnd = "15:" + HMAC_SHA256(key=FM, msg=msg) 的十六进制
    少了它，/bbs/app/comment/create 会回「帖子id错误 / 缺失参数」。
    """
    message = f"{_RND_SALT}{nonce}{timestamp}:{nonce}".encode("utf-8")
    digest = hmac.new(_RND_SALT.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return f"15:{digest}"


def _signed_url(
    path: str,
    *,
    user_id: str = "",
    device_id: str = "",
    extra: dict | None = None,
) -> str:
    """给相对路径加上完整签名查询参数。"""
    ts = int(time.time())
    nonce = _nonce()
    params: dict[str, object] = {
        "os_type": "web",
        "app": "heybox",
        "client_type": "web",
        "version": "999.0.4",
        "web_version": "3.0",
        "x_client_type": "web",
        "x_app": "heybox_website",
        "heybox_id": user_id,
        "x_os_type": "Windows",
        "device_info": "Chrome",
        "device_id": device_id or _DEFAULT_DEVICE_ID,
        "hkey": _hkey(path, ts, nonce),
        "_time": ts,
        "nonce": nonce,
    }
    if extra:
        for key, value in extra.items():
            if value is not None:
                params[key] = value
    # 某些接口要求 _rnd：评论用 rnd=15（HMAC），发帖用 rnd=16（AES-GCM）
    rnd = str(params.pop("rnd", "") or "")
    if rnd == "15":
        params["_rnd"] = _rnd(nonce, ts)
    elif rnd == "16":
        params["_rnd"] = _rnd16(path, ts, nonce)
    return f"{API}{path}?{urlencode(params)}"


def _api_error(payload: dict) -> str:
    msg = str(payload.get("msg") or "")
    return msg or json.dumps(payload, ensure_ascii=False)[:300]


def _text_html(plain: str) -> str:
    """正文纯文本 → 网页编辑器的 text 块内容（每行一个 <p>）。"""
    if not plain.strip():
        return "<p></p>"
    lines = []
    for line in plain.splitlines() or [plain]:
        line = line.strip()
        if not line:
            continue
        escaped = (
            line.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )
        lines.append(f"<p>{escaped}</p>")
    return "".join(lines)


def _img_html(page) -> str:
    """文章正文里的图片 HTML：与网页端一致（src + data-original + 宽高）。"""
    url = html.escape(str(getattr(page, "url", "") or ""), quote=True)
    width = getattr(page, "width", 0) or 0
    height = getattr(page, "height", 0) or 0
    return (
        f'<img src="{url}" data-original="{url}" '
        f'data-width="{width}" data-height="{height}" alt="">'
    )


def _content_blocks(description: str, pages: list, *, article: bool) -> list[dict]:
    """按发布形式组装正文块（图文 text+img / 文章 html(含图)+img）。

    标题与正文组合和 B站一致（见 composer.xiaoheihe_title/body）。

    注意文章与图文的区别：网页端渲染文章时只用第一个 html 块里的 HTML
    （`if (content[0].type === "html") html = content[0].text`），**不会**把后面的
    img 块拼进正文——所以文章的图片必须写进 html 里（和网页编辑器导出的
    `<p><img data-original=…></p>` 一样），否则会出现“发布成功但文章里没有图”。
    后面的 img 块按网页端行为保留（用于图片列表/计数）。
    """
    blocks: list[dict] = []
    text_html = _text_html(description) if description.strip() else ""
    if article:
        body = text_html + "".join(f"<p>{_img_html(page)}</p>" for page in pages)
        blocks.append({"type": "html", "text": body or "<p></p>"})
    elif description.strip():
        # 图文（image_text）的 text 块要**纯文本**：塞 HTML 的话服务端 strip 标签后
        # 所有行会挤成一段（link/tree 里能看到 `<p>` 被吃掉、\n 也没了）。
        blocks.append({"type": "text", "text": description})
    for page in pages:
        blocks.append(
            {
                "type": "img",
                "url": page.url,
                "width": page.width or 0,
                "height": page.height or 0,
            }
        )
    return blocks


def _content_json(description: str, pages: list, *, article: bool = False) -> str:
    return json.dumps(_content_blocks(description, pages, article=article), ensure_ascii=False)

# ---------------------------------------------------------------- 发布器


class XiaoheihePublisher(BasePublisher):
    key = "xiaoheihe"
    display_name = "小黑盒"

    def __init__(self, cfg, common, output_dir=None):
        super().__init__(cfg, common, output_dir=output_dir)
        # 小黑盒需要把用户粘贴的整段 Cookie 原样作为请求头
        cookie_text = str(cfg.cookies.get("cookie") or "").strip()
        if cookie_text:
            self.http.session.headers["Cookie"] = cookie_text
            # 草稿箱/草稿详情等接口要求 x-xhh-token-id 头（值来自 Cookie 的
            # x_xhh_tokenid）；不带会返回“非法的请求”，看起来像内容被删。
            token_id = self._cookie_value(cookie_text, "x_xhh_tokenid")
            if token_id:
                self.http.session.headers["x-xhh-token-id"] = token_id
            self.log.info(
                "已加载小黑盒 Cookie（长度 %s，前段 %s%s）",
                len(cookie_text),
                mask_secret(cookie_text[:32]),
                "，已带上 x-xhh-token-id" if token_id else "，未找到 x_xhh_tokenid",
            )
            # 整段 Cookie 由上面的手动请求头携带；从 cookie jar 里清掉
            # 名为 "cookie" 的伪条目（值里含 ';' '='，作为 cookie 非法），
            # 避免 jar 与 header 双数据源分叉。
            for cookie in list(self.http.session.cookies):
                if cookie.name == "cookie":
                    self.http.session.cookies.clear(
                        cookie.domain or "", cookie.path or "", cookie.name
                    )

    def _ref(self, path: str) -> str:
        """按接口类型给正确 Referer：草稿相关必须指草稿箱页。"""
        if path in (DRAFTS_URL, EDIT_INFO_URL) or path.startswith("/bbs/app/link/change/status"):
            return DRAFT_BOX_REFERER
        return EDITOR_URL

    @staticmethod
    def _cookie_value(cookie_text: str, name: str) -> str:
        for part in cookie_text.split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value.strip()
        return ""

    @staticmethod
    def _is_expired(msg: str) -> bool:
        """判断接口错误消息是否为登录失效。

        只认明确的登录失效信号，避免把权限类提示（如“该社区需要
        先登录后才能发言”）误判成登录失效，让用户白重贴 Cookie。
        """
        return (
            msg in ("请登录后使用该功能", "登录已失效", "非法的请求")
            or msg.startswith("请登录")
            or "登录已" in msg
            or "重新登录" in msg
        )

    @property
    def image_text_max_pages(self) -> int:
        return max(1, int(self.cfg.get("image_text_max_pages", DEFAULT_IMAGE_TEXT_MAX_PAGES)))

    @property
    def article_max_pages(self) -> int:
        return max(1, int(self.cfg.get("article_max_pages", DEFAULT_ARTICLE_MAX_PAGES)))

    def mode_for(self, page_count: int) -> str:
        """发布形式：publish_mode=auto 时按页数自动选；否则强制指定。"""
        mode = str(self.cfg.get("publish_mode") or "auto").strip().lower()
        if mode in ("image_text", "article"):
            return mode
        # auto：≤image_text_max_pages 页 → 图文；更多 → 文章
        return "image_text" if page_count <= self.image_text_max_pages else "article"

    def mode_limit(self, mode: str) -> int:
        return self.article_max_pages if mode == "article" else self.image_text_max_pages

    def overflow_mode(self) -> str:
        """单帖装不下时：comment=发到评论区（默认），post=再发一帖（旧行为）。"""
        mode = str(self.cfg.get("overflow_mode") or DEFAULT_OVERFLOW_MODE).strip().lower()
        return mode if mode in ("comment", "post") else DEFAULT_OVERFLOW_MODE

    def comment_max_pages(self) -> int:
        """每条评论最多几张图（配置写错就回退默认，不会让发布挂掉）。"""
        try:
            value = int(self.cfg.get("comment_max_pages", DEFAULT_COMMENT_MAX_PAGES))
        except (TypeError, ValueError):
            value = DEFAULT_COMMENT_MAX_PAGES
        return max(1, value)

    @property
    def view_limit(self) -> int:
        """可见性：1=所有人可见（默认）、2=仅粉丝、3=仅自己可见。"""
        try:
            value = int(self.cfg.get("view_limit", 1) or 1)
        except (TypeError, ValueError):
            value = 1
        return value if value in (1, 2, 3) else 1

    @property
    def user_id(self) -> str:
        return str(self.cfg.cookies.get("heybox_id") or "").strip()

    @property
    def cookie_text(self) -> str:
        return str(self.cfg.cookies.get("cookie") or "").strip()

    @property
    def nickname(self) -> str:
        return str(self.cfg.cookies.get("nickname") or "").strip()

    def _user_id_from_cookie(self) -> str:
        """从整段 Cookie 中解析 heybox_id（未单独填时用）。"""
        if self.user_id:
            return self.user_id
        for part in self.cookie_text.split(";"):
            key, _, value = part.strip().partition("=")
            if key.strip() == "heybox_id":
                return value.strip()
        return ""

    def _device_id(self) -> str:
        return str(self.cfg.get("device_id") or "").strip() or _DEFAULT_DEVICE_ID

    def _title(self, chapter: Chapter) -> str:
        """小黑盒标题：与 B站一致的组合（【汉化组】中文标题），≤30 字。"""
        return composer.platform_title(chapter, self.key)[:30]

    def _description(self, chapter: Chapter) -> str:
        """小黑盒正文：与 B站一致的作者/社团/简介组合，按服务端上限截断。"""
        text = composer.platform_body(chapter, self.key)
        if len(text) > MAX_DESC_CHARS:
            self.log.warning("正文超过服务端上限 %d 字，已截断", MAX_DESC_CHARS)
            return text[:MAX_DESC_CHARS]
        return text

    # 发帖接口的“最小字段集”：站点报「缺失参数」时用它重试一次，
    # 用来排除选填项（hashtags/声明/来源）本身被站点判成非法的情况。
    _MINIMAL_POST_KEYS = (
        "text", "title", "desc", "words_count",
        "post_card_ids", "link_tag", "view_limit", "topic_ids",
    )

    def _post_link(self, body: dict) -> dict:
        """POST /bbs/app/api/link/post；被拒「缺失参数」时自动用精简字段重试一次。

        11-12 的现场：图片全传完、body 与 9 月成功时一致，却回「缺失参数」。
        与其让用户盯着日志猜，不如先用完整字段发、失败再试最小字段集——
        两次都失败就抛错，并把每次的请求体落到 output/debug 方便对照。
        """
        minimal = {k: body[k] for k in self._MINIMAL_POST_KEYS if k in body}
        attempts = [("full", body)]
        if minimal != body:
            attempts.append(("minimal", minimal))
        last_msg = ""
        for name, payload_body in attempts:
            resp = self.http.post(
                # 发帖必须带 rnd=16 签名参数，否则服务端回「缺失参数」
                self._signed(POST_URL, {"rnd": "16"}),
                data=payload_body,
                headers={"Referer": EDITOR_URL},
            )
            try:
                payload = resp.json()
            except ValueError as exc:
                raise PublisherError(
                    f"小黑盒 发布接口未返回 JSON：{resp.text[:200]}"
                ) from exc
            if payload.get("status") == "ok":
                if name != "full":
                    self.log.warning(
                        "原请求被拒（%s），去掉声明/话题等选填字段后发布成功；"
                        "发送字段：%s", last_msg, ",".join(sorted(payload_body)),
                    )
                return payload
            last_msg = _api_error(payload)
            self._dump_post_debug(f"post-failed-{name}", payload_body, payload)
            self.log.warning(
                "小黑盒 发帖被拒（%s）：%s｜发送字段：%s%s",
                name, last_msg, ",".join(sorted(payload_body)),
                "｜draft=" + str(payload_body.get("draft")) if "draft" in payload_body else "｜无 draft 字段",
            )
            if name == "full" and attempts[1:]:
                if "缺失参数" in last_msg or "参数错误" in last_msg:
                    continue  # 换精简字段重试
            break
        if "10006" in last_msg:
            last_msg = (
                f"{last_msg}（发帖频率过快，请间隔几分钟再试；"
                "可在 config 里调大 common.interval_seconds）"
            )
        raise PublisherError(f"小黑盒 发布失败：{last_msg}")

    def _draft_ids(self) -> set[str]:
        """草稿箱里的 link_id 集合（只读一次，用来核对“到底发没发出去”）。

        站点在没有显式 draft 参数时会按“存草稿”处理，而接口照样回 status=ok，
        只看返回值会误报“发布成功”。这里拿草稿箱对一遍：内容在草稿箱里就是没发出去。
        """
        cached = getattr(self, "_draft_ids_cache", None)
        if cached is not None:
            return cached
        ids: set[str] = set()
        try:
            payload = self.http.get_json(
                self._signed(DRAFTS_URL, {"offset": 0, "limit": 40, "no_more": "false"}),
                headers={"Referer": DRAFT_BOX_REFERER},
            )
            if payload.get("status") == "ok":
                ids = {
                    str(l.get("linkid") or l.get("link_id") or "")
                    for l in ((payload.get("result") or {}).get("links") or [])
                }
            ids.discard("")
        except Exception as exc:  # noqa: BLE001 - 只是核对，读不到不影响发布
            self.log.debug("读取草稿箱失败（跳过草稿核对）：%s", exc)
            ids = set()
            self._draft_ids_cache = set()  # 别再重复请求
            return ids
        self._draft_ids_cache = ids
        return ids

    def _link_hidden(self, link_id: str) -> bool:
        """公开发布后回查帖子：查不到、或只是“仅自己可见”，就当作没真正公开。

        返回 False 表示查不到结论（接口抖动/审核中不判死）。
        """
        try:
            data = self.http.get_json(
                self._signed("/bbs/app/link/tree", {"link_id": str(link_id)}),
                headers={"Referer": f"{WEB}/app/bbs/link/{link_id}"},
                retry=False,
                timeout=15.0,
            )
        except Exception as exc:  # noqa: BLE001 - 只是核对
            self.log.debug("回查帖子 %s 失败：%s", link_id, exc)
            return False
        if data.get("status") != "ok":
            return False
        link = (data.get("result") or {}).get("link")
        if not link:
            return True  # 帖子不存在（被吞/被删）
        return bool(link.get("is_only_me_view", False))

    def _publish_draft(self) -> bool:
        """草稿开关：默认 true（只存草稿），兼容 config 里 true/false（bool 或字符串）。"""
        value = self.cfg.get("publish_draft", True)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on")

    def _topic_ids(self) -> str:
        """关联社区 topic_ids（逗号分隔 id 或名称均可；默认东方夜雀食堂）。"""
        value = str(self.cfg.get("topic_ids") or "").strip()
        if not value:
            value = DEFAULT_TOPIC_IDS
        return value

    def _note_unknown_topics(self, topic_ids: str) -> None:
        """只在日志里提示“这个社区不在编辑器的推荐列表”，**绝不擅自替换/丢弃**。

        topic_selection 接口返回的只是“常用/推荐社区”，不是站点全部社区
        （例如 477625 东方冰之勇者记 能发、但不在这个列表里）。所以这里只做提示，
        发送时始终按用户配置的 id 原样提交。
        """
        try:
            payload = self.http.get_json(
                self._signed(TOPIC_SELECT_URL),
                headers={"Referer": EDITOR_URL},
            )
        except Exception:  # noqa: BLE001 - 只是提示，失败就算了
            return
        if payload.get("status") != "ok":
            return
        topics = (payload.get("result") or {}).get("topic_list") or []
        listed = {
            str(t.get("topic_id") or t.get("id") or "")
            for t in topics
        }
        missing = [t.strip() for t in re.split(r"[,，]", topic_ids) if t.strip() and t.strip() not in listed]
        if missing:
            self.log.info(
                "社区 %s 不在编辑器推荐列表里（不影响发布，仍按配置提交）",
                ",".join(missing),
            )

    def _dump_post_debug(self, tag: str, body: dict, payload: dict) -> None:
        """把发帖请求/响应写到 output/debug，供“没发出去”时排查（不含 Cookie）。"""
        dump_dir = self.http.dump_dir
        if not dump_dir:
            return
        try:
            dump_dir.mkdir(parents=True, exist_ok=True)
            stamps = time.strftime("%Y%m%d-%H%M%S")
            path = dump_dir / f"xiaoheihe-{tag}-{stamps}-{hash(str(payload)) % 10000:04d}.json"
            data = {
                "request": {k: (v if k != "text" else str(v)[:500]) for k, v in body.items()},
                "response_status": payload.get("status"),
                "response_msg": payload.get("msg"),
                "response_result": payload.get("result"),
            }
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self.log.info("小黑盒发帖诊断已保存：%s", path)
        except OSError:  # pragma: no cover - 诊断不影响发布
            pass

    def _hashtags(self) -> str:
        value = str(self.cfg.get("hashtags") or "").strip()
        if not value:
            return ""
        names = [p.strip() for p in re.split(r"[,，]", value) if p.strip()]
        return json.dumps(names, ensure_ascii=False) if names else ""

    def _declaration(self) -> dict:
        """内容声明：original 转载/原创；转载带授权与站外来源。"""
        original = int(self.cfg.get("original", 0) or 0)
        trans_in_site = bool(self.cfg.get("trans_in_site", False))
        params: dict = {
            "original": 1 if original else 0,
        }
        if not original:
            # 转载：默认“已授权 + 站外 bilibili”
            params["declaration"] = int(self.cfg.get("declaration", 1) or 1)
            source = str(self.cfg.get("source") or "bilibili").strip()
            if trans_in_site:
                params["intrasite_source_link_id"] = source
            else:
                params["source"] = source
        return params

    def _signed(self, path: str, extra: dict | None = None) -> str:
        user_id = self._user_id_from_cookie()
        return _signed_url(
            path,
            user_id=user_id,
            device_id=self._device_id(),
            extra=extra,
        )

    # ---------- 接口 ----------

    def check(self) -> CheckResult:
        missing = self.missing_cookies()
        if missing:
            return CheckResult(
                self.key,
                False,
                f"缺少 Cookie：{', '.join(missing)}（请粘贴访问 xiaoheihe.cn 时的整段 Cookie）",
            )
        try:
            # topic_selection 是编辑器“选社区/话题”接口：登录态可用即视为检查通过
            payload = self.http.get_json(
                self._signed(TOPIC_SELECT_URL),
                headers={"Referer": EDITOR_URL},
            )
        except Exception as exc:
            return CheckResult(self.key, False, f"网络请求失败：{exc}")
        if payload.get("status") != "ok":
            msg = _api_error(payload)
            if self._is_expired(msg):
                return CheckResult(self.key, False, f"登录失效：{msg}")
            return CheckResult(self.key, False, f"接口返回异常：{msg}")
        result = payload.get("result") or {}
        topics = result.get("topic_list") or []
        if topics:
            name = self.nickname or self._user_id_from_cookie() or "未知用户"
            uid = self._user_id_from_cookie() or "未知"
            max_pic = self.image_text_max_pages
            return CheckResult(
                self.key,
                True,
                f"已登录：{name}（uid {uid}），"
                f"图文单帖上限 {max_pic} 张",
            )
        return CheckResult(self.key, False, "登录态可用但未取到可发布社区（可能是新号/风控）")

    def plan(self, chapter: Chapter) -> list[str]:
        pages = len(chapter.pages)
        mode = self.mode_for(pages)
        limit = self.mode_limit(mode)
        posts = max(1, math.ceil(pages / limit)) if pages else 0
        mode_label = "图文" if mode == "image_text" else "文章"
        overflow = self.overflow_mode()
        if overflow == "comment" and posts > 1 and self._publish_draft():
            overflow_note = (
                f"草稿不能评论（站点限制）：本篇超上限，将按「仅自己可见」发布，"
                f"超出的 {pages - limit} 页进评论区；核对后再到创作中心改公开"
            )
        elif overflow == "comment" and posts > 1:
            overflow_note = (
                f"超出 {limit} 张的部分发到首帖评论区"
                f"（每条最多 {self.comment_max_pages()} 张，共 {posts - 1} 条）"
            )
        elif posts > 1:
            overflow_note = f"超出的部分再发一帖（共 {posts} 帖）"
        else:
            overflow_note = "一帖装得下，不需要拆"
        decl = self._declaration()
        decl_text = (
            f"转载/已授权/站外 {decl.get('source')}"
            if decl.get("original") == 0
            else "原创"
        )
        rows = [
            f"发布方式：小黑盒{mode_label}（{pages} 页{' ≤ ' + str(self.image_text_max_pages) + ' 页' if mode == 'image_text' else ' > ' + str(self.image_text_max_pages) + ' 页，按文章发'}，"
            f"每帖最多 {limit} 张）",
            f"标题：{self._title(chapter)}",
            f"关联社区：{self._topic_ids()}",
            f"内容声明：{decl_text}",
            f"共 {pages} 张图，预计拆成 {posts} 条{mode_label}",
            f"超额处理：{overflow_note}",
            f"正文：{(self._description(chapter)[:80] + '…') if len(self._description(chapter)) > 80 else self._description(chapter)}",
        ]
        if self._publish_draft():
            rows.append("默认存草稿：发布后在创作中心草稿箱核对，再手动公开发布")
        else:
            rows.append("发布后为公开内容（可在小黑盒删除）；如需先存草稿请设置 publish_draft=true")
        return rows

    def full_preview(self, chapter: Chapter) -> list[str]:
        """发布前全文预览：展示真正提交的正文 JSON 与图片顺序。"""
        from ..comic import page_sequence_warnings

        description = self._description(chapter)
        pages = chapter.pages
        mode = self.mode_for(len(pages))
        limit = self.mode_limit(mode)
        overflow = self.overflow_mode()
        comment_groups = []
        # 超上限时用评论区（草稿不能评论，所以这种帖子会按“仅自己可见”发布）
        comments_used = overflow == "comment"
        if comments_used and len(pages) > limit:
            groups = [list(pages[:limit])]
            comment_groups = chunk_list(list(pages[limit:]), self.comment_max_pages())
        else:
            groups = chunk_list(pages, limit)
        mode_label = "图文 image_text" if mode == "image_text" else "文章 article"
        decl = self._declaration()
        lines = [
            f"发布平台：小黑盒（{mode_label}，link_tag={27 if mode == 'image_text' else 11}）",
            f"标题：{self._title(chapter)}",
            f"正文：{(description[:80] + '…') if len(description) > 80 else description}",
            f"关联社区：{self._topic_ids()}",
            f"内容声明：{json.dumps(decl, ensure_ascii=False)}",
            f"正文结构示例：{_content_json(description, [], article=(mode == 'article'))[:180] + '…'}",
            f"共 {len(pages)} 张图，发 {len(groups)} 帖（每帖最多 {limit} 张）"
            + (
                f" + 评论区 {len(comment_groups)} 条（每条最多 {self.comment_max_pages()} 张）："
                if comment_groups
                else "："
            ),
        ]
        if mode == "article":
            lines.insert(
                -1,
                "图片位置：文章把每张图写成 <p><img data-original=…></p> 放进正文 HTML "
                "（网页端只渲染第一个 html 块；单独 img 块不会进文章正文）",
            )
        if comment_groups and self._publish_draft():
            lines.insert(
                -1,
                "⚠ 草稿不能评论（站点限制）：本篇超上限，将按「仅自己可见」发布（view_limit=3）"
                "并把余图放进评论区，核对后到创作中心改公开即可",
            )
        for index, group in enumerate(groups, 1):
            lines.append(f"  ── 第 {index} 帖（{len(group)} 张）──")
            for page_index, page in enumerate(group, 1):
                lines.append(
                    f"    [{page_index:>3}] {page.name}（{human_size(page.stat().st_size)}）"
                )
        if comment_groups:
            offset = limit
            for index, group in enumerate(comment_groups, 1):
                start = offset + 1
                end = offset + len(group)
                lines.append(f"  ── 评论区第 {index} 条（第 {start}–{end} 页，{len(group)} 张）──")
                for page_index, page in enumerate(group, start):
                    lines.append(
                        f"    [{page_index:>3}] {page.name}（{human_size(page.stat().st_size)}）"
                    )
                offset = end
        warnings = page_sequence_warnings(pages)
        if warnings:
            lines.append("⚠ 检查发现：")
            for warning in warnings:
                lines.append("  - " + warning)
        else:
            lines.append("✓ 页面顺序连续，未发现重复或明显漏号")
        return lines

    def publish(self, chapter: Chapter) -> PublishResult:
        self.require_cookies()
        if not chapter.pages:
            return PublishResult.skipped(self.key, chapter, "没有图片")

        # 先确认哪条网络路径能通（挂了梯子/代理时，直连可能被掐断，
        # 这里会自己换到能用的那条，用户不用去改设置）。探测失败也继续，交给请求层再试。
        self.http.ensure_route(API + "/")
        pages = self.prepare_pages(chapter)
        try:
            published: list[str] = []
            errors: list[str] = []
            mode = self.mode_for(len(pages))
            limit = self.mode_limit(mode)
            article = mode == "article"
            link_tag = 11 if article else 27
            mode_label = "文章" if article else "图文"
            groups = chunk_list(pages, limit)
            # 超出单帖上限的图片：默认不再另发一帖，改成发到首帖评论区。
            # 站点限制：只有“已发布”的内容能评论——草稿会回「该内容已被删除」，
            # 而“仅自己可见”的帖子可以正常评论（已实测）。
            # 所以「先存草稿」+ 需要评论时，这一帖改成按「仅自己可见」发布。
            overflow_pages: list = []
            overflow_note = ""
            view_limit = self.view_limit
            if len(pages) > limit and self.overflow_mode() == "comment":
                if self._publish_draft():
                    overflow_note = (
                        f"⚠ 草稿不能评论（站点限制）：本篇图数超过单帖上限 {limit} 张，"
                        "已改为按「仅自己可见」发布，超出的图进评论区；"
                        "确认没问题后到创作中心把可见性改成公开即可"
                    )
                    self.log.warning(overflow_note)
                    view_limit = 3  # 3 = 仅自己可见（可评论，且对外不可见）
                overflow_pages = list(pages[limit:])
                groups = [list(pages[:limit])]
            description = self._description(chapter)
            title = self._title(chapter)
            topic_ids = self._topic_ids()
            self._note_unknown_topics(topic_ids)
            hashtags = self._hashtags()
            decl = self._declaration()
            total = len(groups)
            page_done = 0
            head_link_id = ""
            head_as_draft = False
            silent_draft: list[str] = []  # 选了直接发布、站点却仍存成草稿的帖子
            hidden: list[str] = []        # 创建成功但对外不可见（审核中/仅自己可见）
            self.log.info(
                "发布方式：%s（发帖时%s draft 字段）",
                "先存草稿" if self._publish_draft() else "直接发布",
                "带" if self._publish_draft() else "不带",
            )
            for index, group in enumerate(groups, 1):
                try:
                    self.log.info(
                        "小黑盒[%s] 上传第 %d/%d 帖图片（%d 张）",
                        mode_label,
                        index,
                        total,
                        len(group),
                    )
                    uploaded = []
                    for page_index, page in enumerate(group, 1):
                        self.progress(
                            "upload",
                            page_done,
                            len(pages),
                            f"正在上传图片 {page_done + 1}/{len(pages)}"
                            f"（第 {index}/{total} 帖）",
                            chapter_key=chapter.key,
                        )
                        item = self._upload_page(page)
                        uploaded.append(item)
                        page_done += 1
                        self.progress(
                            "upload",
                            page_done,
                            len(pages),
                            f"已上传图片 {page_done}/{len(pages)}",
                            chapter_key=chapter.key,
                        )
                        self.log.info(
                            "小黑盒[%s] 第 %d/%d 帖图片 %d/%d 上传完成：%s",
                            mode_label,
                            index,
                            total,
                            page_index,
                            len(group),
                            item.url,
                        )
                        if self.common.interval_seconds:
                            time.sleep(float(self.common.interval_seconds))

                    post_title = title
                    post_desc = description
                    if total > 1:
                        post_desc = f"{description}\n（第 {index}/{total} 部分）".strip()
                    if len(post_desc) > MAX_DESC_CHARS:
                        post_desc = post_desc[:MAX_DESC_CHARS]
                    text = _content_json(post_desc, uploaded, article=article)
                    body = {
                        "text": text,
                        "title": post_title,
                        "desc": "",
                        "words_count": len(description),
                        "post_card_ids": "",
                        "link_tag": link_tag,
                        "view_limit": view_limit,
                        "topic_ids": topic_ids,
                        "original_info": json.dumps(
                            {"original": decl.get("original", 0)}, ensure_ascii=False
                        ),
                    }
                    if decl.get("source"):
                        body["source"] = decl["source"]
                    if "intrasite_source_link_id" in decl:
                        body["intrasite_source_link_id"] = decl["intrasite_source_link_id"]
                    if decl.get("declaration") is not None:
                        body["declaration"] = decl["declaration"]
                    if hashtags:
                        body["hashtags"] = hashtags
                    # 需要评论区续图时不存草稿：草稿没法评论，按「仅自己可见」正式发布
                    as_draft = self._publish_draft() and not overflow_pages
                    # 正式发布时**不要带 draft 字段**：站点把 draft=0 当参数异常，直接回
                    # 「缺失参数」（2026-11-12 实测，report + xiaoheihe-post-*.json 佐证）；
                    # 不传 draft 才是正常的公开投稿，只有草稿模式才显式带 draft=1。
                    if as_draft:
                        body["draft"] = 1
                    else:
                        body.pop("draft", None)
                    if index == 1:
                        head_as_draft = as_draft
                    payload = self._post_link(body)
                    link_id = str(payload.get("link_id") or "").strip()
                    if not link_id:
                        self._dump_post_debug("post-no-id", body, payload)
                        raise PublisherError(
                            f"小黑盒 发布响应缺少 link_id：{payload}"
                        )
                    if self.common.verbose:
                        self._dump_post_debug("post-ok", body, payload)
                    if index == 1:
                        head_link_id = link_id
                    if not as_draft and link_id in self._draft_ids():
                        # 接口回 ok，但内容躺在草稿箱里 —— 就是“选了直接发布还是草稿”
                        self.log.warning(
                            "小黑盒 %s 明明选了直接发布，站点却建成了草稿", link_id
                        )
                        silent_draft.append(link_id)
                    if not as_draft and self._link_hidden(link_id):
                        # 接口回 ok、link_id 也有，但帖子查不到/仅自己可见
                        self.log.warning("小黑盒 %s 已创建但对外不可见（可能在审核或仅自己可见）", link_id)
                        hidden.append(link_id)
                    if as_draft:
                        # 草稿只存在于创作中心“草稿箱”，公开帖子链接打不开。
                        # 主动读一次草稿箱确认草稿真的在（而不是“建完即消失”）。
                        try:
                            draft_payload = self.http.get_json(
                                self._signed(
                                    DRAFTS_URL,
                                    {"offset": 0, "limit": 40, "no_more": "false"},
                                ),
                                headers={"Referer": DRAFT_BOX_REFERER},
                            )
                            draft_ids = [
                                str(l.get("linkid") or l.get("link_id") or "")
                                for l in ((draft_payload.get("result") or {}).get("links") or [])
                            ]
                            if draft_payload.get("status") == "ok" and link_id in draft_ids:
                                self.log.info(
                                    "已在草稿箱确认草稿 %s 存在", link_id
                                )
                            else:
                                self.log.warning(
                                    "创建返回 %s 但草稿箱未立即列出（平台异步，稍后可在草稿箱查看）",
                                    link_id,
                                )
                        except Exception as exc:  # 仅影响提示，不阻塞发布结果
                            self.log.debug("读取草稿箱确认失败：%s", exc)
                        url = f"{WEB}/creator/draft"
                    else:
                        url = f"{WEB}/app/bbs/link/{link_id}"
                    published.append(url)
                    self.log.info(
                        "小黑盒[%s] %s：%s",
                        mode_label,
                        "已保存草稿" if as_draft else (
                            "已发布（仅自己可见）" if view_limit == 3 else "发布成功"
                        ),
                        url,
                    )
                    self.progress(
                        "post",
                        index,
                        total,
                        f"第 {index}/{total} 帖"
                        + ("已保存草稿" if as_draft else (
                            "已发布（仅自己可见）" if view_limit == 3 else "已发布"
                        )),
                        chapter_key=chapter.key,
                    )
                except PublisherError as exc:
                    errors.append(f"第 {index} 帖失败：{exc}")
                    self.log.error("小黑盒 第 %d 帖失败：%s", index, exc)
                    continue
                except Exception as exc:  # 未捕获异常也计入该帖失败，保留已发布帖子的 URL
                    self.log.exception("小黑盒 第 %d 帖未捕获异常", index)
                    errors.append(f"第 {index} 帖失败：{exc}")
                    continue

            # 首帖发好以后，把超出的图片按“每条最多 comment_max_pages 张”发到评论区
            comments_posted = 0
            if overflow_pages and head_link_id:
                self.log.info(
                    "超出单帖上限的 %d 页改发首帖评论区（每条最多 %d 张）",
                    len(overflow_pages),
                    self.comment_max_pages(),
                )
                comments_posted = self._post_overflow_comments(
                    head_link_id,
                    overflow_pages,
                    offset=len(pages) - len(overflow_pages),
                    chapter=chapter,
                    errors=errors,
                )

            if errors:
                prefix = f"{overflow_note}；" if overflow_note else ""
                return PublishResult.partial(
                    self.key,
                    chapter,
                    url=published[0] if published else "",
                    message=f"{prefix}部分失败：{'; '.join(errors)}",
                    urls=published,
                    mode=mode,
                    pages=len(pages),
                    draft=self._publish_draft(),
                    comments=comments_posted,
                )
            if hidden and not self._publish_draft():
                return PublishResult.partial(
                    self.key,
                    chapter,
                    url=published[0] if published else "",
                    message=(
                        "⚠ 内容已创建，但公开页面查不到或只是「仅自己可见」"
                        f"（link_id={', '.join(hidden)}）："
                        "多半在审核中，过几分钟看创作中心；若一直是仅自己可见，"
                        "去创作中心把可见性改成公开。"
                    ),
                    urls=published,
                    mode=mode,
                    pages=len(pages),
                    draft=False,
                    comments=comments_posted,
                )
            if silent_draft and not self._publish_draft():
                return PublishResult.partial(
                    self.key,
                    chapter,
                    url=published[0] if published else "",
                    message=(
                        "⚠ 选了直接发布，但站点仍把内容建成了草稿"
                        f"（link_id={', '.join(silent_draft)}）："
                        f"去草稿箱点发布即可，或在小黑盒设置里确认 publish_draft=false。"
                        f"草稿箱：{WEB}/creator/draft"
                    ),
                    urls=published,
                    mode=mode,
                    pages=len(pages),
                    draft=True,
                    comments=comments_posted,
                )
            note = (
                f"已存入小黑盒草稿箱 {len(published)} 条"
                if head_as_draft
                else (
                    f"已拆成 {len(published)} 条{mode_label}"
                    if len(published) > 1
                    else (
                        f"已发布{mode_label}（仅自己可见）"
                        if view_limit == 3
                        else f"已发布{mode_label}"
                    )
                )
            )
            if comments_posted:
                note += f"，剩余 {len(overflow_pages)} 页已补到评论区（{comments_posted} 条）"
            if overflow_note:
                note = f"{overflow_note}。{note}"
            return PublishResult.ok(
                self.key,
                chapter,
                url=published[0],
                message=f"{note}，共 {len(pages)} 页",
                urls=published,
                mode=mode,
                pages=len(pages),
                comments=comments_posted,
            )
        finally:
            self.cleanup_prepared(chapter)

    # ---------- 评论区续图 ----------

    def _create_comment(self, link_id: str, text: str, urls: list[str]) -> str:
        """在帖子下发一条（可带图）评论，返回评论 id（拿不到就返回空串）。

        参数与网页端一致：link_id / reply_id / root_id（顶层都是 "-1"）、
        text 正文，imgs 用分号连接的图片地址（图片同样走站内 COS 图床）。
        """
        data = {
            "is_cy": "0",
            "link_id": str(link_id),
            "reply_id": "-1",
            "root_id": "-1",
            "text": text,
        }
        if urls:
            data["imgs"] = ";".join(urls)
        resp = self.http.post(
            # rnd=15 → _signed_url 会按网页端算法补上 _rnd 签名参数
            self._signed(COMMENT_CREATE_URL, {"rnd": "15"}),
            data=data,
            headers={
                "Referer": f"{WEB}/app/bbs/link/{link_id}",
                "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            },
        )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise PublisherError(
                f"小黑盒 评论接口未返回 JSON：{resp.text[:200]}"
            ) from exc
        if payload.get("status") != "ok":
            raise PublisherError(f"小黑盒 发表评论失败：{_api_error(payload)}")
        raw = (payload.get("result") or {}).get("comment")
        items = raw if isinstance(raw, list) else (
            raw.get("comment") if isinstance(raw, dict) else None
        )
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return str(items[0].get("commentid") or "")
        return ""

    def _post_overflow_comments(
        self,
        link_id: str,
        pages: list,
        *,
        offset: int,
        chapter: Chapter,
        errors: list[str],
    ) -> int:
        """把超出的页面按每条评论一组发到首帖评论区，返回成功的评论条数。"""
        chunks = chunk_list(pages, self.comment_max_pages())
        done = 0
        posted = 0
        for index, group in enumerate(chunks, 1):
            start = offset + done + 1
            end = offset + done + len(group)
            try:
                urls: list[str] = []
                for _page in group:
                    self.progress(
                        "upload",
                        done,
                        len(pages),
                        f"正在上传评论区图片 {done + 1}/{len(pages)}"
                        f"（第 {index}/{len(chunks)} 条评论）",
                        chapter_key=chapter.key,
                    )
                    urls.append(self._upload_page(_page).url)
                    done += 1
                text = f"（续 {index}/{len(chunks)}）第 {start}–{end} 页"
                comment_id = self._create_comment(link_id, text, urls)
                posted += 1
                self.log.info(
                    "小黑盒 评论区续图 %d/%d：第 %d–%d 页（%d 张，评论 id=%s）",
                    index,
                    len(chunks),
                    start,
                    end,
                    len(group),
                    comment_id or "?",
                )
                self.progress(
                    "comment",
                    index,
                    len(chunks),
                    f"评论区已补第 {start}–{end} 页",
                    chapter_key=chapter.key,
                )
            except Exception as exc:
                errors.append(f"评论区第 {index} 条（第 {start}–{end} 页）失败：{exc}")
                self.log.error(
                    "小黑盒 评论区续图失败（第 %d–%d 页）：%s", start, end, exc
                )
            if self.common.interval_seconds:
                time.sleep(float(self.common.interval_seconds))
        return posted

    # ---------- 图片上传 ----------

    def _upload_page(self, page):
        """单张图片：预占位 → COS 直传 → 回调，返回带 url/宽高的记录。"""
        mime = mimetypes.guess_type(page.path.name)[0] or "image/jpeg"
        file_info = {
            "name": page.path.name,
            "mimetype": mime,
            "fsize": page.size_bytes,
            "width": page.width,
            "height": page.height,
            "duration": 0,
        }
        # 1) 预占位：拿 bucket/key/region
        resp = self.http.post(
            self._signed(INFO_URL),
            data={
                "scope": "any",
                "need_cache": "0",
                "file_infos": json.dumps([file_info], ensure_ascii=False),
            },
            headers={"Referer": EDITOR_URL},
        )
        payload = resp.json()
        if payload.get("status") != "ok":
            msg = _api_error(payload)
            hint = ""
            if "验证参数" in msg or "签名" in msg or "非法" in msg:
                hint = (
                    "（签名校验没过：多为 Cookie 不完整或设备号不匹配——"
                    "点「粘贴整段 Cookie」重新贴一次完整头（要含 x_xhh_tokenid），"
                    "device_id 留空，并确认系统时间是自动同步的）"
                )
            raise PublisherError(f"小黑盒 获取上传信息失败：{msg}{hint}")
        result = payload.get("result") or {}
        key = (result.get("keys") or [""])[0]
        bucket = str(result.get("bucket") or "")
        region = str(result.get("region") or "")
        if not key or not bucket or not region:
            raise PublisherError(f"小黑盒 上传信息不完整：{payload}")

        # 2) COS 临时密钥
        resp = self.http.post(
            self._signed(TOKEN_URL),
            data={
                "bucket": bucket,
                "keys": json.dumps([key]),
                "mimetypes": json.dumps([mime]),
                "is_multipart_upload": 0,
            },
            headers={"Referer": EDITOR_URL},
        )
        payload = resp.json()
        if payload.get("status") != "ok":
            raise PublisherError(
                f"小黑盒 获取上传凭证失败：{_api_error(payload)}"
            )
        cred = (payload.get("result") or {}).get("credentials") or {}
        secret_id = str(cred.get("tmpSecretId") or "")
        secret_key = str(cred.get("tmpSecretKey") or "")
        session_token = str(cred.get("sessionToken") or "")
        if not all((secret_id, secret_key, session_token)):
            raise PublisherError(f"小黑盒 上传凭证不完整：{payload}")

        # 3) COS 直传（必须真实落盘，回调不校验文件是否存在）
        #    小黑盒图床是国内腾讯云：如果这条连接走了代理节点，常见
        #    “SSLError: UNEXPECTED_EOF_WHILE_READING”，帖子最后就没东西发出去。
        #    所以先探一次这条域名走哪条路径能通，再用**当前生效的路径**上传；
        #    失败会自动换路径 + 重试，仍不行才报错并提示改用直连。
        import logging as _logging

        from qcloud_cos import CosConfig, CosS3Client
        from qcloud_cos.cos_exception import CosServiceError

        # SDK 默认按 INFO 打每条 put_object，62 页就是 120 多行噪音，压掉
        _logging.getLogger("qcloud_cos").setLevel(_logging.WARNING)

        cos_host = f"{bucket}.cos.{region}.myqcloud.com"
        self.http.ensure_route(f"https://{cos_host}/")
        attempts = max(1, int(self.cfg.get("upload_attempts", 3) or 3))
        for attempt in range(1, attempts + 1):
            proxy = self.http.active_proxy
            cos_client = CosS3Client(
                CosConfig(
                    Region=region,
                    SecretId=secret_id,
                    SecretKey=secret_key,
                    Token=session_token,
                    Scheme="https",
                    Proxies={"http": proxy, "https": proxy} if proxy else None,
                )
            )
            try:
                with open(page.path, "rb") as fh:
                    cos_client.put_object(
                        Bucket=bucket,
                        Key=key.lstrip("/"),
                        Body=fh,
                        ContentType=mime,
                    )
                break
            except CosServiceError as exc:
                message = str(getattr(exc, "get_message", None) or exc)
                if attempt < attempts:
                    self.log.warning("小黑盒 COS 上传失败（第 %d/%d 次）：%s", attempt, attempts, message)
                    time.sleep(2 * attempt)
                    continue
                raise PublisherError(f"小黑盒 COS 上传失败：{message}") from exc
            except Exception as exc:  # noqa: BLE001 - 网络/TLS 层错误统一给可操作提示
                if attempt < attempts:
                    self.log.warning(
                        "小黑盒图片上传被中断（第 %d/%d 次，%s，路径=%s）：%s",
                        attempt, attempts, cos_host, self.http.active_proxy_label, exc,
                    )
                    # 下次换一条网络路径（例如代理→直连）再传
                    self.http._switch_route(exc)
                    time.sleep(2 * attempt)
                    continue
                raise PublisherError(
                    "小黑盒图片上传到 CDN 失败（网络被中断）："
                    f"{exc}\n"
                    f"上传域名：{cos_host}\n"
                    "已经自动换过网络路径（直连/系统代理）还是传不上去："
                    "请检查代理软件的规则是否把 *.myqcloud.com 也走了节点，"
                    "或在「平台账号 → 小黑盒」里把代理设为直连后重试；"
                    "也可以把 settings.upload_attempts 调大。"
                ) from exc

        # 4) 回调：确认上传，拿 CDN 地址
        resp = self.http.post(
            self._signed(CALLBACK_URL),
            data={"is_finished": "true", "keys": json.dumps([key])},
            headers={"Referer": EDITOR_URL},
        )
        payload = resp.json()
        if payload.get("status") != "ok":
            raise PublisherError(f"小黑盒 上传确认失败：{_api_error(payload)}")
        result = payload.get("result") or {}
        urls = result.get("preview_urls") or []
        url = str(urls[0]) if urls else ""
        if not url:
            raise PublisherError(f"小黑盒 上传确认缺少图片地址：{payload}")
        return _UploadedPage(url, page.width, page.height)


class _UploadedPage:
    """上传成功后的页面记录（发布正文用）。"""

    def __init__(self, url: str, width: int, height: int) -> None:
        self.url = url
        self.width = width
        self.height = height


# 兼容 plan 里对 pages 的引用（仅类型提示）
