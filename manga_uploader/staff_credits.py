"""Staff 图片只绘制职位和名字，第三列仅用于 B 站专栏署名。"""
import html
import re

from .http_client import HttpClient


def avatar_url(value):
    url = re.sub(r"^(?:http:)?//", "https://", str(value or ""))
    return url if re.fullmatch(r"https://i[0-9]+\.hdslb\.com/bfs/face/[\w./@-]+", url) else ""


def search_users(keyword, cookies=None, routes=None):
    keyword = str(keyword or "").strip().lstrip("@＠").strip()
    if not 1 <= len(keyword) <= 50:
        raise ValueError("请输入 1 到 50 个字符的 B 站昵称")
    http = HttpClient(timeout=6, retries=0, cookies=cookies, proxy_candidates=routes)
    try:
        data = http.get_json("https://api.bilibili.com/x/web-interface/search/type",
                             params={"search_type": "bili_user", "keyword": keyword},
                             headers={"Referer": "https://www.bilibili.com/"}, allow_redirects=False)
    finally:
        http.session.close()
    if data.get("code") != 0:
        raise RuntimeError("B 站暂时无法搜索，请稍后再试或填写 UID")
    users = []
    for item in (data.get("data") or {}).get("result") or []:
        uid = str(item.get("mid", ""))
        name = html.unescape(re.sub(r"<[^>]*>", "", str(item.get("uname") or ""))).strip()
        if name and re.fullmatch(r"[1-9][0-9]{0,19}", uid):
            users.append(dict(uid=uid, name=name, face=avatar_url(item.get("upic"))))
    return users[:8]


def space_url(value):
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.fullmatch(
        r"(?:(?:https?://)?space\.bilibili\.com/|UID\s*[:：]?\s*)?"
        r"([1-9][0-9]{0,19})(?:/[^?#\s]*)?(?:[?#]\S*)?", text, re.I)
    if not match:
        raise ValueError("请填写 B 站个人空间网址或数字 UID")
    return "https://space.bilibili.com/" + match[1]


def clean_rows(rows, *, strict=False):
    result = []
    for i, row in enumerate(rows or [], 1):
        if not isinstance(row, (list, tuple)) or not 2 <= len(row) <= 5:
            continue
        role, name = (str(v or "").strip() for v in row[:2])
        try:
            url = space_url(row[2]) if len(row) >= 3 else ""
            if url and not name:
                raise ValueError("填写空间链接后还需填写名字")
        except ValueError as exc:
            if strict:
                raise ValueError(f"Staff 第 {i} 行：{exc}") from exc
            url = ""
        if role or name:
            account = str(row[3] or "").strip() if len(row) >= 4 else ""
            if url and account:
                result.append([role, name, url, account, avatar_url(row[4]) if len(row) > 4 else ""])
            else:
                result.append([role, name, url] if url else [role, name])
    return result


def article_credits(raw):
    staff = raw.get("staff")
    rows = clean_rows(staff.get("rows")) if isinstance(staff, dict) else []
    return [row + [""] * (5 - len(row)) for row in rows if row[1]]
