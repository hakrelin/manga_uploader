"""单图速发（贴吧 / B站动态 / 小黑盒）的纯逻辑测试，不联网。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from manga_uploader import single
from manga_uploader.config import AppConfig, CommonConfig, PlatformConfig
from manga_uploader.models import PublishResult


def _png(tmp: Path) -> Path:
    path = tmp / "one.png"
    Image.new("RGB", (40, 60), (200, 80, 60)).save(path)
    return path


class CaptionTest(unittest.TestCase):
    def test_share_params_are_stripped(self):
        url = "https://x.com/oisiiidoo/status/2128165126734070000?a=cswiehhtZhl7ikzKoS8&s=19"
        got = single.clean_share_url(url)
        self.assertEqual(
            got, "https://x.com/oisiiidoo/status/2128165126734070000"
        )

    def test_clean_keeps_unrelated_query(self):
        url = "https://example.com/p?id=42&s=19"
        self.assertEqual(single.clean_share_url(url), "https://example.com/p?id=42")

    def test_caption_matches_expected_layout(self):
        post = single.SinglePost(
            image=Path("x.png"),
            url="https://x.com/a/status/1?s=19",
            author="𓆝",
            translator="Nonothird",
            typesetter="hakre",
        )
        self.assertEqual(
            post.build_caption(),
            "https://x.com/a/status/1\n\n作者：𓆝\n翻译：Nonothird\n嵌字：hakre",
        )

    def test_empty_fields_are_skipped(self):
        post = single.SinglePost(image=Path("x.png"), author="某人")
        self.assertEqual(post.build_caption(), "作者：某人")

    def test_note_and_proofreader(self):
        post = single.SinglePost(
            image=Path("x.png"),
            url="https://e.com/1",
            note="转载注明出处",
            author="A",
            proofreader="B",
        )
        self.assertEqual(
            post.build_caption(),
            "https://e.com/1\n\n转载注明出处\n\n作者：A\n校对：B",
        )

    def test_custom_caption_wins(self):
        post = single.SinglePost(image=Path("x.png"), url="https://e.com/1", caption="整段自定义")
        self.assertEqual(post.build_caption(), "整段自定义")

    def test_default_title(self):
        self.assertEqual(single.SinglePost(image=Path("x.png")).build_title(), "汉化单图")
        self.assertEqual(
            single.SinglePost(image=Path("x.png"), title="  投降了吗  ").build_title(),
            "投降了吗",
        )


class MultiImageTest(unittest.TestCase):
    """多图：1–9 张，顺序即发布顺序。"""

    def _post(self, tmp: Path, count: int) -> single.SinglePost:
        imgs = []
        for i in range(count):
            path = tmp / f"p{i}.png"
            Image.new("RGB", (40, 60), (10 * i, 60, 90)).save(path)
            imgs.append(path)
        return single.SinglePost(image=imgs[0], images=imgs, url="https://x.com/a/status/1")

    def test_chapter_keeps_image_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            post = self._post(Path(tmp), 3)
            chapter = single.build_chapter(post, ["tieba", "bilibili"], workdir=Path(tmp))
            self.assertEqual([p.name for p in chapter.pages], ["p0.png", "p1.png", "p2.png"])

    def test_images_fall_back_to_single_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            img = _png(Path(tmp))
            post = single.SinglePost(image=img)
            self.assertEqual(post.images_or_default(), [img])

    def test_too_many_images_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            post = self._post(Path(tmp), 10)
            with self.assertRaises(ValueError) as ctx:
                single.build_chapter(post, ["tieba"], workdir=Path(tmp))
            self.assertIn("最多 9 张", str(ctx.exception))

    def test_missing_image_in_list_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            post = self._post(Path(tmp), 2)
            post.images.append(Path(tmp) / "nope.png")
            with self.assertRaises(ValueError) as ctx:
                single.build_chapter(post, ["tieba"], workdir=Path(tmp))
            self.assertIn("图片不存在", str(ctx.exception))

    def test_no_images_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            post = single.SinglePost(image=None)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                single.build_chapter(post, ["tieba"], workdir=Path(tmp))


class ChapterTest(unittest.TestCase):
    def test_chapter_carries_caption_for_every_platform(self):
        with tempfile.TemporaryDirectory() as tmp:
            img = _png(Path(tmp))
            post = single.SinglePost(
                image=img, url="https://x.com/a/status/1", author="A", translator="B", typesetter="C"
            )
            keys = ["tieba", "bilibili", "xiaoheihe"]
            chapter = single.build_chapter(post, keys, workdir=Path(tmp))
            self.assertEqual(len(chapter.pages), 1)
            for key in keys:
                meta = chapter.raw["platforms"][key]
                self.assertIn("作者：A", meta["description"])
            # B站动态没有标题字段（标题会变成正文首行），贴吧/小黑盒必须有标题
            self.assertEqual(chapter.raw["platforms"]["bilibili"]["title"], "")
            self.assertTrue(chapter.raw["platforms"]["tieba"]["title"])
            self.assertTrue(chapter.raw["platforms"]["xiaoheihe"]["title"])
            # 小黑盒标题上限 30
            self.assertLessEqual(len(chapter.raw["platforms"]["xiaoheihe"]["title"]), 30)
            # 贴吧标题上限 80
            self.assertLessEqual(len(chapter.raw["platforms"]["tieba"]["title"]), 80)

    def test_missing_image_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            post = single.SinglePost(image=Path(tmp) / "nope.png")
            with self.assertRaises(ValueError):
                single.build_chapter(post, ["tieba"], workdir=Path(tmp))


class ReadyTest(unittest.TestCase):
    def _app(self, **cookies_by_platform):
        platforms = {}
        for key in single.SINGLE_PLATFORMS:
            platforms[key] = PlatformConfig(
                name=key, cookies=cookies_by_platform.get(key, {}), settings={}
            )
        return AppConfig(common=CommonConfig(), platforms=platforms)

    def test_missing_cookie(self):
        app = self._app()
        ok, reason = single.platform_ready(app, "bilibili")
        self.assertFalse(ok)
        self.assertIn("SESSDATA", reason)

    def test_tieba_needs_forum(self):
        app = self._app(tieba={"BDUSS": "x"})
        ok, reason = single.platform_ready(app, "tieba")
        self.assertFalse(ok)
        self.assertIn("吧名", reason)

    def test_ready_when_configured(self):
        app = self._app(bilibili={"SESSDATA": "s", "bili_jct": "c"})
        self.assertEqual(single.platform_ready(app, "bilibili"), (True, ""))


class TiebaPartialMessageTest(unittest.TestCase):
    """多吧发布：一个成功一个失败时，结果里要写清哪些吧成功了。"""

    def test_partial_lists_successful_forums(self):
        from manga_uploader.config import PlatformConfig
        from manga_uploader.models import Chapter
        from manga_uploader.publishers.base import PublisherError
        from manga_uploader.publishers.tieba import TiebaPublisher

        cfg = PlatformConfig(
            name="tieba",
            cookies={"BDUSS": "x"},
            settings={"forum": "东方吧，主角组吧", "forum_interval": 0},
        )
        pub = TiebaPublisher(cfg, CommonConfig())
        chapter = Chapter(
            key="one",
            title="t",
            description="d",
            pages=[Path("one.png")],
            raw={"platforms": {"tieba": {"forum": "东方吧，主角组吧"}}},
        )
        ok = (["https://tieba.baidu.com/p/1"], 2, [], False)
        bad = PublisherError("第 1 楼：贴吧发帖失败：该吧已被关闭或不存在，无法发帖")
        with mock.patch.object(pub, "prepare_pages", return_value=[SimpleNamespace(path=Path("one.png"), width=1, height=1, size_bytes=1)]), \
             mock.patch.object(pub, "_publish_one_forum", side_effect=[ok, bad]):
            result = pub.publish(chapter)
        self.assertEqual(result.status, "partial")
        self.assertIn("已成功：东方", result.message)
        self.assertIn("主角组", result.message)


class TiebaFloorModeTest(unittest.TestCase):
    """速发时所有图放同一楼（不再首楼 1 张 + 续楼）。"""

    def _publisher(self):
        from manga_uploader.config import PlatformConfig
        from manga_uploader.publishers.tieba import TiebaPublisher

        cfg = PlatformConfig(name="tieba", cookies={"BDUSS": "x"},
                             settings={"forum": "东方", "floor_mode": "single",
                                       "max_pages_per_post": 9})
        return TiebaPublisher(cfg, CommonConfig())

    def test_all_pages_go_to_first_floor(self):
        pages = [SimpleNamespace(name=f"p{i}.png") for i in range(3)]
        cover, rest = self._publisher()._floor_plan(pages)
        self.assertEqual([p.name for p in cover], ["p0.png", "p1.png", "p2.png"])
        self.assertEqual(rest, [])

    def test_default_mode_still_reserves_cover(self):
        from manga_uploader.config import PlatformConfig
        from manga_uploader.publishers.tieba import TiebaPublisher

        cfg = PlatformConfig(name="tieba", cookies={"BDUSS": "x"},
                             settings={"forum": "东方", "max_pages_per_post": 9})
        pub = TiebaPublisher(cfg, CommonConfig())
        pages = [SimpleNamespace(name=f"p{i}.png") for i in range(3)]
        cover, rest = pub._floor_plan(pages)
        self.assertEqual([p.name for p in cover], ["p0.png"])
        self.assertEqual([[p.name for p in g] for g in rest], [["p1.png", "p2.png"]])

    def test_speed_publish_forces_single_floor(self):
        settings = single._publisher_settings("tieba", SimpleNamespace(settings={"forum": "东方"}))
        self.assertEqual(settings.get("floor_mode"), "single")
        self.assertEqual(settings.get("max_pages_per_post"), single.MAX_IMAGES)


class Bilibili4100001Test(unittest.TestCase):
    """4100001（参数错误）要自动转 JPEG 重试一次。"""

    def _publisher(self):
        from manga_uploader.config import PlatformConfig
        from manga_uploader.publishers import bilibili as B

        cfg = PlatformConfig(name="bilibili", cookies={"SESSDATA": "s", "bili_jct": "J"},
                             settings={})
        return B.BilibiliPublisher(cfg, CommonConfig())

    def test_retry_converts_to_jpeg(self):
        pub = self._publisher()
        calls = []

        def fake_send(url, headers, path, category):
            calls.append(str(path))
            if len(calls) == 1:
                return {"code": 4100001, "message": "参数错误"}
            return {"code": 0, "data": {"image_url": "https://i0/x.jpg",
                                        "image_width": 40, "image_height": 60, "img_size": 1.0}}

        with tempfile.TemporaryDirectory() as tmp:
            img = _png(Path(tmp))
            page = SimpleNamespace(path=img, size_bytes=img.stat().st_size,
                                   width=40, height=60, size_kb=1.0)
            with mock.patch.object(pub, "_send_dynamic_file", side_effect=fake_send):
                info = pub._upload_dynamic_image(page, "draw")

        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].endswith(".jpg"))   # 第二次发的是转换后的 JPEG
        self.assertEqual(info["img_src"], "https://i0/x.jpg")


class BilibiliDynamicUploadTest(unittest.TestCase):
    """动态图床上传要把 csrf 放 query（只放表单会回 -111「CSRF 校验失败」）。"""

    def test_csrf_in_query_and_not_in_form(self):
        from manga_uploader.config import PlatformConfig
        from manga_uploader.publishers import bilibili as B

        cfg = PlatformConfig(
            name="bilibili",
            cookies={"SESSDATA": "s", "bili_jct": "JCT123"},
            settings={},
        )
        pub = B.BilibiliPublisher(cfg, CommonConfig())
        with tempfile.TemporaryDirectory() as tmp:
            img = _png(Path(tmp))
            page = SimpleNamespace(
                path=img, size_bytes=img.stat().st_size, width=40, height=60, size_kb=1.0
            )
            captured = {}

            def fake_post(url, **kwargs):
                captured["url"] = url
                captured["files"] = kwargs.get("files") or {}
                captured["headers"] = kwargs.get("headers") or {}
                resp = mock.Mock()
                resp.json.return_value = {
                    "code": 0,
                    "data": {"image_url": "https://i0/x.png", "image_width": 40,
                             "image_height": 60, "img_size": 1.0},
                }
                return resp

            with mock.patch.object(pub.http, "post", side_effect=fake_post):
                info = pub._upload_dynamic_image(page, "draw")

        self.assertIn("?csrf=JCT123", captured["url"])
        self.assertNotIn("csrf", captured["files"])
        self.assertEqual(captured["headers"].get("Origin"), "https://t.bilibili.com")
        self.assertEqual(info["img_src"], "https://i0/x.png")

    def test_error_message_carries_code_and_hint(self):
        from manga_uploader.config import PlatformConfig
        from manga_uploader.publishers import bilibili as B
        from manga_uploader.publishers.base import PublisherError

        cfg = PlatformConfig(
            name="bilibili",
            cookies={"SESSDATA": "s", "bili_jct": "JCT123"},
            settings={},
        )
        pub = B.BilibiliPublisher(cfg, CommonConfig())
        with tempfile.TemporaryDirectory() as tmp:
            img = _png(Path(tmp))
            page = SimpleNamespace(
                path=img, size_bytes=img.stat().st_size, width=40, height=60, size_kb=1.0
            )
            resp = mock.Mock()
            resp.json.return_value = {"code": -111, "message": "CSRF 校验失败"}
            with mock.patch.object(pub.http, "post", return_value=resp), \
                 mock.patch.object(pub.http, "_dump"):
                with self.assertRaises(PublisherError) as ctx:
                    pub._upload_dynamic_image(page, "draw")
        text = str(ctx.exception)
        self.assertIn("code=-111", text)
        self.assertIn("bili_jct", text)


class PublishSingleTest(unittest.TestCase):
    """用假 publisher 检查：发布方式覆盖、失败隔离、结果顺序。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.img = _png(self.root)
        self.calls: list[tuple[str, dict]] = []
        self._orig = dict(single.PLATFORM_CLASSES)

        outer = self

        class FakePublisher:
            def __init__(self, cfg, common, output_dir=None):
                self.cfg = cfg
                self.key = cfg.name
                self.mode = dict(cfg.settings)

            def publish(self, chapter):
                outer.calls.append((self.key, self.mode))
                if self.key == "xiaoheihe":
                    raise single.PublisherError("模拟失败")
                return PublishResult.ok(self.key, chapter, url=f"https://e/{self.key}")

        single.PLATFORM_CLASSES = {
            "tieba": FakePublisher,
            "bilibili": FakePublisher,
            "xiaoheihe": FakePublisher,
        }

    def tearDown(self):
        single.PLATFORM_CLASSES = self._orig
        self.tmp.cleanup()

    def _app(self):
        platforms = {
            "tieba": PlatformConfig(name="tieba", cookies={"BDUSS": "b"}, settings={"forum": "东方吧"}),
            "bilibili": PlatformConfig(
                name="bilibili", cookies={"SESSDATA": "s", "bili_jct": "c"}, settings={}
            ),
            "xiaoheihe": PlatformConfig(name="xiaoheihe", cookies={"cookie": "pkey=1"}, settings={}),
        }
        return AppConfig(common=CommonConfig(), platforms=platforms)

    def test_publish_uses_forced_modes_and_isolates_failures(self):
        post = single.SinglePost(image=self.img, url="https://x.com/a/status/1", author="A")
        results = single.publish_single(
            self._app(), post, ["tieba", "bilibili", "xiaoheihe"], workdir=self.root
        )
        modes = {key: mode for key, mode in self.calls}
        self.assertEqual(modes["bilibili"].get("publish_mode"), "dynamic")
        self.assertEqual(modes["xiaoheihe"].get("publish_mode"), "image_text")
        self.assertEqual([r.platform for r in results], ["tieba", "bilibili", "xiaoheihe"])
        self.assertEqual([r.status for r in results], ["ok", "ok", "failed"])
        self.assertIn("模拟失败", results[-1].message)

    def test_unready_platform_is_skipped_with_reason(self):
        app = self._app()
        app.platforms["bilibili"].cookies = {}
        results = single.publish_single(app, single.SinglePost(image=self.img), ["bilibili"], workdir=self.root)
        self.assertEqual(results[0].status, "failed")
        self.assertIn("Cookie", results[0].message)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
