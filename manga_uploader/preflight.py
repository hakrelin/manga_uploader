"""各入口共用的投稿前检查。只读页面和账号，不创建帖子。"""
from __future__ import annotations

import copy
import hashlib
import json
from io import BytesIO

from PIL import Image



def proposed_pages(chapters, edits, uploads):
    """将待保存的修改映射为磁盘路径或内存数据，不改源目录。"""
    result = {}
    for chapter in chapters:
        edit = (edits or {}).get(chapter.key)
        if edit is None:
            continue
        original = {p.name: p for p in chapter.pages}
        pages = []
        for item in edit.get("pages", []):
            if "set" in item:
                name = item["set"]
                source = uploads.get(item.get("upload"))
            else:
                name = item.get("keep") or item.get("rename")
                source = original.get(item.get("keep") or item.get("from"))
            if not source or not name:
                raise ValueError(f"{chapter.key} 页面引用已失效，请重新加载")
            pages.append((name, source))
        result[chapter.key] = pages
        chapter.pages = [chapter.source_dir / name for name, _ in pages]
    return result


def inspect_chapters(chapters, overrides=None, stats=None, common=None):
    if not chapters:
        raise ValueError("没有可发布的章节，请重新加载漫画")
    signatures = {}
    formats = set()
    count = total = largest = max_side = resize = compress = 0
    for ch in chapters:
        if not ch.pages:
            raise ValueError(f"{ch.key} 没有图片")
        digest = hashlib.sha256()
        pages = (overrides or {}).get(ch.key, [(p.name, p) for p in ch.pages])
        for name, source in pages:
            try:
                memory = isinstance(source, bytes)
                with Image.open(BytesIO(source) if memory else source) as im:
                    width, height = im.size
                    if min(width, height) < 1:
                        raise ValueError("图片尺寸异常")
                    formats.add(im.format or "未知")
                    im.load()
                part = hashlib.sha256()
                size = 0
                with (BytesIO(source) if memory else source.open("rb")) as f:
                    for block in iter(lambda: f.read(1024 * 1024), b""):
                        part.update(block)
                        size += len(block)
                digest.update(part.digest())
                count += 1
                total += size
                largest = max(largest, size)
                max_side = max(max_side, width, height)
                if common:
                    resize += int(0 < common.max_width < width or 0 < common.max_height < height)
                    compress += int(0 < common.max_bytes_mb * 1048576 < size)
            except Exception as exc:
                raise ValueError(f"{ch.key} 的 {name} 无法读取，请检查格式、尺寸或替换图片。{exc}") from exc
        signatures[ch.key] = digest.hexdigest()
    if stats is not None:
        stats.update(pages=count, bytes=total, largest=largest, longest=max_side,
                     formats=sorted(formats), resize=resize, compress=compress)
    return signatures


def review(app, names, chapters, checks, *, edits=None, uploads=None, single=False):
    from .runner import Runner
    from .history import previous, recent
    chapters = [copy.copy(c) for c in chapters]
    overrides = proposed_pages(chapters, edits, uploads or {})
    if not single:
        Runner(app).validate_targets(chapters, names)
    stats = {}
    signatures = inspect_chapters(chapters, overrides, stats, app.common)
    duplicates = previous(recent(app.common.output_dir), chapters, names, signatures)
    # 仅用于比较两次检查间的内容变化，绝不作为登录凭证或跳过验证的依据。
    material = [(ch.key, ch.title, ch.description, [p.name for p in ch.pages], signatures[ch.key]) for ch in chapters]
    marker = hashlib.sha256(json.dumps(material, sort_keys=True, default=str).encode()).hexdigest()
    return dict(stats=stats, checks=checks, duplicates=duplicates, marker=marker,
                titles=[c.title for c in chapters], signatures=signatures)
