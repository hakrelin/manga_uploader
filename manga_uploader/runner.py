"""发布调度：检查、计划、执行、汇总。"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

from .history import Journal, inspect_chapters, previous, recent
from .comic import load_chapters
from .config import AppConfig
from .models import Chapter, CheckResult, PublishResult
from .publishers.base import BasePublisher, PublisherError
from .publishers.bilibili import BilibiliPublisher
from .publishers.ehentai import EhentaiPublisher
from .publishers.tieba import TiebaPublisher
from .publishers.xiaoheihe import XiaoheihePublisher
from .publishers.zaimanhua import ZaimanhuaPublisher
from .util import get_logger, human_size

PLATFORM_CLASSES: dict[str, type[BasePublisher]] = {
    "bilibili": BilibiliPublisher,
    "tieba": TiebaPublisher,
    "ehentai": EhentaiPublisher,
    "xiaoheihe": XiaoheihePublisher,
    "zaimanhua": ZaimanhuaPublisher,
}


class Runner:
    def __init__(self, app: AppConfig):
        self.app = app
        self.log = get_logger("runner")
        self.routes = {}

    def output_dir(self) -> Path:
        path = Path(self.app.common.output_dir)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _progress_overall(self, done: int, total: int, message: str) -> None:
        """总体进度事件（用于前端“总体 x/y 个发布任务”）。"""
        self.log.info(
            "进度 总体：%s",
            message,
            extra={"progress": {
                "platform": "",
                "label": "",
                "chapter": "",
                "stage": "overall",
                "done": max(0, int(done)),
                "total": max(0, int(total)),
                "message": message,
            }},
        )

    def cleanup_prepared_all(self) -> None:
        """整批发布结束后统一删除共享的图片预处理结果。

        多个平台共用同一批 prepared 文件（按规格共享），不能由单个
        平台在发布完成时删除；所有平台上传完毕后这里一次性清理。
        """
        from .util import clear_prepare_cache

        clear_prepare_cache()
        root = Path(self.app.common.output_dir) / "prepared"
        if root.is_dir():
            try:
                import shutil

                shutil.rmtree(root, ignore_errors=True)
            except OSError:  # pragma: no cover
                pass

    def make_publisher(self, name: str) -> BasePublisher:
        if name not in PLATFORM_CLASSES:
            raise PublisherError(f"未知平台：{name}，支持：{', '.join(PLATFORM_CLASSES)}")
        cfg = self.app.platforms.get(name)
        if cfg is None:
            raise PublisherError(f"配置里没有平台 {name}，请检查 config.yaml")
        return PLATFORM_CLASSES[name](cfg, self.app.common, output_dir=self.output_dir())

    def resolve_platforms(self, names: Optional[list[str]] = None) -> list[tuple[str, bool]]:
        """返回 (平台名, 是否启用)。空 names 时返回所有已启用平台。"""
        if names:
            result = []
            for name in names:
                name = name.strip().lower()
                if name not in PLATFORM_CLASSES:
                    raise PublisherError(f"未知平台：{name}，支持：{', '.join(PLATFORM_CLASSES)}")
                cfg = self.app.platforms.get(name)
                result.append((name, bool(cfg and cfg.enabled)))
            return list(dict.fromkeys(result))
        return [
            (name, bool(cfg and cfg.enabled))
            for name, cfg in self.app.platforms.items()
            if name in PLATFORM_CLASSES and cfg.enabled
        ]

    # ---------- 检查 ----------

    def check(self, names: Optional[list[str]] = None) -> list[CheckResult]:
        results = []
        for name, enabled in self.resolve_platforms(names):
            if not enabled:
                results.append(CheckResult(name, False, "未在 config.yaml 中启用"))
                continue
            publisher = None
            try:
                publisher = self.make_publisher(name)
                results.append(publisher.check())
                if getattr(publisher, "http", None):
                    self.routes[name] = "代理" if publisher.http.active_proxy else "直连"
            except Exception as exc:
                results.append(CheckResult(name, False, f"检查过程出错：{exc}"))
            finally:
                if getattr(publisher, "http", None):
                    publisher.http.close()
        return results

    def preflight(self, names: list[str], *, summary=None, single=False) -> list[CheckResult]:
        """只检查本次目标，所有平台检查完后再决定是否开始上传。"""
        if not names:
            raise PublisherError("请至少选择一个平台")
        checks = {r.platform: r for r in self.check(names)}
        failures = []
        for key in names:
            result = checks.get(key) or CheckResult(key, False, "未收到登录检查结果，请重试")
            if single and result.ok:
                from .single import platform_ready
                ready, reason = platform_ready(self.app, key)
                if not ready:
                    result = CheckResult(key, False, reason)
            if summary is not None:
                summary.append(dict(platform=key, ok=result.ok, message=result.message,
                                    route=self.routes.get(key, "")))
            if not result.ok:
                failures.append(result)
        return failures

    def require_ready(self, names: list[str]) -> None:
        failures = self.preflight(names)
        if failures:
            raise PublisherError("发布前检查未通过，未发布任何内容。请检查平台账号或网络。\n" +
                                 "\n".join(f"{r.platform}：{r.message}" for r in failures))

    def accounts(self, names: Optional[list[str]] = None) -> dict[str, str]:
        """探测各平台当前登录账号（best-effort，失败跳过）。

        发布前 / 创建定时任务时把它写进日志与任务记录，事后能确认
        “这一帖到底是哪个账号发的”。
        """
        resolved: dict[str, str] = {}
        for name, enabled in self.resolve_platforms(names):
            if not enabled:
                continue
            publisher = None
            try:
                publisher = self.make_publisher(name)
                text = publisher.identity()
            except Exception as exc:
                self.log.warning("探测 %s 登录账号失败：%s", name, exc)
                continue
            finally:
                if getattr(publisher, "http", None):
                    publisher.http.close()
            if text:
                resolved[name] = text
        return resolved

    # ---------- 发布 ----------

    def validate_targets(self, chapters, names, pairs=None):
        for name in names:
            publisher = self.make_publisher(name)
            try:
                for chapter in chapters:
                    if pairs is not None and (name, chapter.key) not in pairs:
                        continue
                    if not chapter.title.strip():
                        raise ValueError(f"{chapter.key} 缺少标题")
                    if name == "zaimanhua":
                        publisher._cate(chapter)
                        limit = max(1, int(publisher.cfg.get("max_pages_per_upload", 500)))
                        if len(chapter.pages) > limit:
                            raise ValueError(f"再漫画 {chapter.key} 超过 {limit} 页，请先拆分章节")
                    if name == "tieba":
                        publisher._forums(chapter)
                    if name == "bilibili" and publisher._mode(chapter) == "article":
                        for key in ("category", "tid"):
                            try:
                                if int(publisher._setting(chapter, key, 0) or 0) < 0:
                                    raise ValueError
                            except (TypeError, ValueError):
                                raise ValueError(f"B站 {chapter.key} 的 {key} 必须是非负整数")
            finally:
                if getattr(publisher, "http", None):
                    publisher.http.close()

    def load_chapters(self, comic_dir: str, only_chapters: Optional[list[str]] = None) -> list[Chapter]:
        return load_chapters(comic_dir, only_chapters=only_chapters)

    def build_plan(
        self, comic_dir: str, names: Optional[list[str]] = None, only_chapters: Optional[list[str]] = None
    ) -> list[tuple[Chapter, list[tuple[str, list[str]]]]]:
        """不联网的计划：每个章节每个平台的步骤说明。"""
        chapters = self.load_chapters(comic_dir, only_chapters=only_chapters)
        plan = []
        for chapter in chapters:
            steps = []
            for name, enabled in self.resolve_platforms(names):
                if not enabled:
                    continue
                try:
                    publisher = self.make_publisher(name)
                    steps.append((name, publisher.plan(chapter)))
                except PublisherError as exc:
                    steps.append((name, [f"配置不完整：{exc}"]))
            plan.append((chapter, steps))
        return plan

    def build_full_preview(
        self, comic_dir: str, names: Optional[list[str]] = None, only_chapters: Optional[list[str]] = None
    ) -> list[tuple[Chapter, list[tuple[str, list[str]]]]]:
        """不联网的全文预览：真实跑图片预处理并输出各平台将提交的内容。"""
        chapters = self.load_chapters(comic_dir, only_chapters=only_chapters)
        preview = []
        for chapter in chapters:
            rows = []
            for name, enabled in self.resolve_platforms(names):
                if not enabled:
                    continue
                try:
                    publisher = self.make_publisher(name)
                    rows.append((name, publisher.full_preview(chapter)))
                except PublisherError as exc:
                    rows.append((name, [f"配置不完整：{exc}"]))
            preview.append((chapter, rows))
        return preview

    def run_publish(
        self,
        comic_dir: str,
        *,
        names: Optional[list[str]] = None,
        only_chapters: Optional[list[str]] = None,
        dry_run: bool = False,
        confirm: bool = True,
        prechecked: bool = False,
        pairs=None,
        checkpoint=None,
        signatures=None,
        resume_comments=None,
    ) -> list[PublishResult]:
        chapters = self.load_chapters(comic_dir, only_chapters=only_chapters)
        platforms = self.resolve_platforms(names)
        enabled = [(n, e) for n, e in platforms if e]
        if not enabled:
            raise PublisherError("没有启用的平台，请在 config.yaml 中启用或指定 --platform")

        # dry-run：只打印计划
        if dry_run or self.app.common.dry_run:
            plan = []
            for chapter in chapters:
                rows = []
                for name, _ in enabled:
                    try:
                        publisher = self.make_publisher(name)
                        rows.append((name, publisher.plan(chapter)))
                    except PublisherError as exc:
                        rows.append((name, [f"配置不完整：{exc}"]))
                plan.append((chapter, rows))
            print(_format_plan(plan, dry_run=True))
            return []

        targets = [name for name, _ in enabled]
        if pairs is not None:
            actual = {(n, ch.key) for ch in chapters for n in targets if (n, ch.key) in pairs}
            if not actual or actual != pairs:
                raise PublisherError("重试的章节或平台已改变，请重新加载")
        if signatures is None:
            self.validate_targets(chapters, targets, pairs)
            signatures = inspect_chapters(chapters)
        # 确认
        if confirm:
            plan = []
            for chapter in chapters:
                rows = []
                for name, _ in enabled:
                    try:
                        publisher = self.make_publisher(name)
                        rows.append((name, publisher.plan(chapter)))
                    except PublisherError as exc:
                        rows.append((name, [f"配置不完整：{exc}"]))
                plan.append((chapter, rows))
            print(_format_plan(plan, dry_run=False))
            duplicates = previous(recent(self.output_dir()), chapters, targets, signatures)
            if duplicates:
                print("已有相同图片的投稿或待核实记录，请勿重复发布：" + "、".join(duplicates))
            if not _ask_yes_no(f"确认发布以上内容到 {len(enabled)} 个平台？"):
                print("已取消，未发布任何内容。")
                return []

        if not prechecked:
            self.require_ready([name for name, _ in enabled])
        journal = Journal(self.output_dir(), comic_dir, chapters, targets, signatures,
                          pairs=pairs, checkpoint=checkpoint)
        def submit(name, chapter):
            if resume_comments:
                return journal.submit(name, chapter, lambda: self._publish_one(name, chapter, resume_comments))
            cfg = self.app.platforms[name] if name in {"bilibili", "tieba", "zaimanhua", "xiaoheihe"} else None
            return journal.submit(name, chapter, lambda: self._publish_one(name, chapter), cfg)

        results: list[PublishResult] = []
        try:
            parallel = self.app.common.parallel
            if parallel and len(chapters) > 1:
                results = self._run_parallel(chapters, enabled, submit, pairs)
            else:
                unit_total = len(pairs) if pairs else max(1, len(chapters) * len(enabled))
                unit_done = 0
                for chapter in chapters:
                    for name, _ in enabled:
                        if pairs is not None and (name, chapter.key) not in pairs:
                            continue
                        self._progress_overall(
                            unit_done,
                            unit_total,
                            f"正在发布到 {name}（{chapter.title or chapter.key}），"
                            f"第 {unit_done + 1}/{unit_total} 项",
                        )
                        results.append(submit(name, chapter))
                        unit_done += 1
                        self._progress_overall(
                            unit_done,
                            unit_total,
                            f"{name} 完成 {unit_done}/{unit_total} 项",
                        )
        finally:
            self.cleanup_prepared_all()
        self._write_report(results)
        _print_summary(results)
        return results

    def _publish_one(self, name: str, chapter: Chapter, resume_comments=None) -> PublishResult:
        publisher = None
        try:
            publisher = self.make_publisher(name)
            started = time.time()
            account = ""
            try:
                account = publisher.identity()
            except Exception:
                account = ""
            if account:
                self.log.info("[%s] %s 使用账号：%s", chapter.key, name, account)
            if resume_comments:
                result = publisher.resume_comments(chapter, resume_comments)
            else:
                result = publisher.publish(chapter)
            if account and isinstance(result.details, dict):
                result.details.setdefault("account", account)
            if result.status == "ok":
                self.log.info("[%s] %s %s：%s（%.1fs）", chapter.key, name,
                              result.message or "操作成功", result.url, time.time() - started)
            elif result.status == "partial":
                self.log.warning("[%s] %s 需核实：%s", chapter.key, name, result.message)
            else:
                self.log.error("[%s] %s 发布失败：%s", chapter.key, name, result.message)
            return result
        except Exception as exc:
            self.log.exception("[%s] %s 未捕获异常", chapter.key, name)
            return PublishResult.failed(name, chapter, str(exc))
        finally:
            if getattr(publisher, "http", None):
                publisher.http.close()

    def _run_parallel(self, chapters: list[Chapter], enabled: list[tuple[str, bool]], submit, pairs) -> list[PublishResult]:
        results: list[PublishResult] = []
        unit_total = len(pairs) if pairs else max(1, len(chapters) * len(enabled))

        def task(chapter: Chapter) -> list[PublishResult]:
            return [submit(name, chapter) for name, _ in enabled
                    if pairs is None or (name, chapter.key) in pairs]

        with ThreadPoolExecutor(max_workers=min(4, len(chapters))) as pool:
            futures = {pool.submit(task, chapter): chapter for chapter in chapters}
            for future in as_completed(futures):
                try:
                    results.extend(future.result())
                except Exception as exc:  # pragma: no cover
                    chapter = futures[future]
                    results.append(PublishResult.failed("unknown", chapter, str(exc)))
                self._progress_overall(
                    len(results),
                    unit_total,
                    f"已完成 {len(results)}/{unit_total} 个发布任务",
                )
        return results

    def _write_report(self, results: list[PublishResult]) -> Path:
        payload = [
            {
                "platform": r.platform,
                "chapter": r.chapter,
                "title": r.title,
                "status": r.status,
                "url": r.url,
                "message": r.message,
                "details": r.details,
            }
            for r in results
        ]
        path = self.output_dir() / f"report-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns()}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path


def _ask_yes_no(prompt: str) -> bool:
    try:
        answer = input(f"{prompt} [y/N] ").strip().lower()
    except EOFError:  # pragma: no cover
        return False
    return answer in ("y", "yes", "是")


def _format_plan(plan: list[tuple[Chapter, list[tuple[str, list[str]]]]], *, dry_run: bool) -> str:
    lines = []
    lines.append("=" * 70)
    lines.append("【发布计划】" + ("（干跑模式，不会真正发布）" if dry_run else ""))
    lines.append("=" * 70)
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


def _print_summary(results: list[PublishResult]) -> None:
    print("\n" + "=" * 70)
    print("【发布结果】")
    print("=" * 70)
    status_icon = {"ok": "✓", "partial": "◐", "failed": "✗", "skipped": "–"}
    for result in results:
        icon = status_icon.get(result.status, "?")
        url = f"  {result.url}" if result.url else ""
        print(f"  {icon} [{result.platform}] {result.title}: {result.message}{url}")
    ok_count = sum(1 for r in results if r.status == "ok")
    partial_count = sum(1 for r in results if r.status == "partial")
    failed_count = sum(1 for r in results if r.status == "failed")
    print(f"\n成功 {ok_count}，部分成功 {partial_count}，失败 {failed_count}，"
          f"跳过 {sum(1 for r in results if r.status == 'skipped')}")
