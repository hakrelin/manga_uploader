"""B站新版图文编辑器的结构化专栏内容。"""
from __future__ import annotations


def word(value):
    return {"node_type": 1, "word": {"words": value, "font_size": 17, "font_level": "regular",
                                    "color": "", "dark_color": "", "style": {}}}


def paragraph(nodes):
    return {"para_type": 1, "format": {"align": 0}, "text": {"nodes": nodes}}


def build_opus(data, body, credits, pages, urls):
    paragraphs = [paragraph([word(line.strip())]) for line in body.splitlines() if line.strip()]
    if paragraphs:
        paragraphs.append({"para_type": 3, "line": {"line_type": 1}})
    for role, name, url, account, _ in credits:
        prefix = role + "：" if role else ""
        if not url:
            paragraphs.append(paragraph([word(prefix + name)]))
            continue
        if account and account != name:
            prefix += name + " "
        nodes = [word(prefix)] if prefix else []
        # userInline 的序列化格式。13 是 @ 提及，44 才是行内用户卡。
        link = {"link": url, "link_type": 44 if account else 16,
                "show_text": account + "的空间" if account else name,
                "icon": "", "icon_suffix": "", "pics": [],
                "style": {"bold": False, "italic": False, "strikethrough": False,
                          "underline": False, "font_size": 0, "font_level": "regular"},
                "content_card": {"card_style": 0, "card_info": {}}}
        if account:
            link["biz_id"] = url.rsplit("/", 1)[1]
        nodes.append({"node_type": 4, "link": link})
        paragraphs.append(paragraph(nodes))
    for page, url in zip(pages, urls):
        pic = {"url": url, "width": page.width, "height": page.height, "size": page.size_bytes / 1024}
        paragraphs.append({"para_type": 2, "pic": {"pics": [pic], "style": 0}})
    return {"opus_source": 2, "title": data["title"], "content": {"paragraphs": paragraphs},
            "pub_info": {"editor_version": "eva3-4.0.0"}}


def card_ids(opus):
    ids = []
    for para in opus["content"]["paragraphs"]:
        if para.get("para_type") != 1:
            continue
        for node in para["text"]["nodes"]:
            link = node.get("link") or {}
            if node.get("node_type") == 4 and link.get("link_type") == 44:
                ids.append(str(link["biz_id"]))
    return ids
