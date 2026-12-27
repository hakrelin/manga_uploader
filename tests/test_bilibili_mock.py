import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs

from PIL import Image

from manga_uploader.config import CommonConfig, PlatformConfig
from manga_uploader.models import Chapter
from manga_uploader.publishers import bilibili as bili_mod
from manga_uploader.publishers.bilibili import BilibiliPublisher


class _Handler(BaseHTTPRequestHandler):
    requests_log: list = []
    gets: list = []
    draft_counter = 100
    article_counter = 850000
    article_image_calls = 0
    article_image_failures = 0
    # 模拟 -352 风控：前 N 次提交返回风控错误
    submit_failures = 0
    # 风控响应里带 v_voucher（要求人机验证）
    submit_voucher = False
    # 模拟专栏文集：已有文集列表 / 新建文集的下一个 id / 接口是否直接失败
    my_lists: list = []
    new_list_id = 900
    list_error = False

    def log_message(self, *args):  # 静默
        pass

    def _send_json(self, payload: dict, status: int = 200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.__class__.gets.append(self.path)
        if self.path.startswith("/article/draft/view?article_id=101"):
            draft = {"article_id": 101, "opus": self.opus}
            if self.mode == "plain":
                draft["opus"] = {"content": {"paragraphs": []}}
            elif self.mode == "wrong":
                import copy
                draft = copy.deepcopy(draft)
                for para in draft["opus"]["content"]["paragraphs"]:
                    for node in para.get("text", {}).get("nodes", []):
                        if "link" in node:
                            node["link"]["biz_id"] = "456"
            self._send_json({"code": 0, "data": {"draft": draft}})
        elif self.path.startswith("/nav"):
            self._send_json(
                {"code": 0, "message": "0", "data": {"isLogin": True, "uname": "测试", "mid": 1}}
            )
        elif self.path.startswith("/spi"):
            # 设备指纹接口：真实接口返回 b_3/b_4（对应 buvid3/buvid4）
            self._send_json(
                {
                    "code": 0,
                    "message": "0",
                    "data": {"b_3": "MOCK-BUVID3-INFOC", "b_4": "MOCK-BUVID4"},
                }
            )
        elif self.path.startswith("/list-all"):
            if self.__class__.list_error:
                self._send_json({"code": -352, "message": "风控", "ttl": 1})
                return
            self._send_json(
                {"code": 0, "message": "0", "data": {"lists": self.__class__.my_lists}}
            )
        else:
            self._send_json({"code": -404, "message": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        self.__class__.requests_log.append(
            {"path": self.path, "body": body, "headers": dict(self.headers)}
        )
        if self.path.startswith("/article/draft/add"):
            self.__class__.opus = json.loads(body)["arg"]["opus"]
            self._send_json({"code": 0, "data": {"article_id": 101}})
        elif self.path.startswith("/create/opus"):
            self._send_json({"code": 0, "data": {} if self.mode == "unknown" else {"dyn_id_str": "999"}})
        elif self.path.startswith("/upload-dyn"):
            self._send_json(
                {
                    "code": 0,
                    "message": "0",
                    "ttl": 1,
                    "data": {
                        "image_url": "http://mock.hdslb.com/x.png",
                        "image_width": 100,
                        "image_height": 100,
                        "img_size": 3.2,
                    },
                }
            )
        elif self.path.startswith("/dyn"):
            self._send_json(
                {
                    "code": 0,
                    "message": "0",
                    "ttl": 1,
                    "data": {"dyn_id": 123, "dyn_id_str": "987654321", "dyn_type": 2},
                }
            )
        elif self.path.startswith("/upcover"):
            self.__class__.article_image_calls += 1
            if self.__class__.article_image_failures > 0:
                self.__class__.article_image_failures -= 1
                self._send_json({"code": -400, "message": "mock transient fail", "ttl": 1})
                return
            self._send_json(
                {
                    "code": 0,
                    "message": "0",
                    "ttl": 1,
                    "data": {"url": "https://mock.hdslb.com/bfs/article/xx.jpg", "size": 1024},
                }
            )
        elif self.path.startswith("/draft"):
            self.__class__.draft_counter += 1
            self._send_json(
                {
                    "code": 0,
                    "message": "0",
                    "ttl": 1,
                    "data": {"aid": self.__class__.draft_counter},
                }
            )
        elif self.path.startswith("/submit"):
            if self.__class__.submit_failures > 0:
                self.__class__.submit_failures -= 1
                payload = {"code": -352, "message": "-352", "ttl": 1}
                if self.__class__.submit_voucher:
                    payload["data"] = {"v_voucher": "mock-voucher"}
                self._send_json(payload)
                return
            self.__class__.article_counter += 1
            self._send_json(
                {
                    "code": 0,
                    "message": "0",
                    "ttl": 1,
                    # 真实提交响应带正式文章 id（cvid），与草稿 aid 不同
                    "data": {"cvid": self.__class__.article_counter},
                }
            )
        elif self.path.startswith("/list-add"):
            if self.__class__.list_error:
                self._send_json({"code": -352, "message": "风控", "ttl": 1})
                return
            name = parse_qs(body.decode("utf-8")).get("name", [""])[0]
            self.__class__.new_list_id += 1
            self._send_json(
                {
                    "code": 0,
                    "message": "0",
                    "ttl": 1,
                    "data": {"id": self.__class__.new_list_id, "name": name},
                }
            )
        else:
            self._send_json({"code": -400, "message": "bad"}, 400)


def _make_chapter(
    tmp: Path, bili_meta: dict | None = None, tags: list | None = None
) -> Chapter:
    folder = tmp / "ch01"
    folder.mkdir(parents=True)
    pages = []
    for i in range(1, 11):  # 10 页
        page = folder / f"{i:03d}.png"
        Image.new("RGB", (200, 300), (i * 20 % 255, 90, 120)).save(page)
        pages.append(page)
    return Chapter(
        key="ch01",
        title="测试漫画 第01话",
        description="简介",
        tags=["原创"] if tags is None else tags,
        pages=pages,
        source_dir=folder,
        raw={
            "platforms": {
                "bilibili": {"topics": ["测试话题"]}
                if bili_meta is None
                else bili_meta
            }
        },
    )


class TestBilibiliPublisherMock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        base = f"http://127.0.0.1:{cls.port}"
        cls._orig = {
            "upload": bili_mod.DYNAMIC_UPLOAD_IMAGE_URL,
            "dyn": bili_mod.CREATE_DYN_URL,
            "nav": bili_mod.NAV_URL,
            "upcover": bili_mod.ARTICLE_UPCOVER_URL,
            "draft": bili_mod.ARTICLE_DRAFT_URL,
            "submit": bili_mod.ARTICLE_SUBMIT_URL,
            "spi": bili_mod.FINGER_SPI_URL,
            "list_all": bili_mod.CREATIVE_LIST_ALL_URL,
            "list_add": bili_mod.CREATIVE_LIST_ADD_URL,
        }
        bili_mod.DYNAMIC_UPLOAD_IMAGE_URL = base + "/upload-dyn"
        bili_mod.CREATE_DYN_URL = base + "/dyn"
        bili_mod.NAV_URL = base + "/nav"
        bili_mod.ARTICLE_UPCOVER_URL = base + "/upcover"
        bili_mod.ARTICLE_DRAFT_URL = base + "/draft"
        bili_mod.ARTICLE_SUBMIT_URL = base + "/submit"
        bili_mod.FINGER_SPI_URL = base + "/spi"
        bili_mod.CREATIVE_LIST_ALL_URL = base + "/list-all"
        bili_mod.CREATIVE_LIST_ADD_URL = base + "/list-add"

    @classmethod
    def tearDownClass(cls):
        for key, value in cls._orig.items():
            setattr(
                bili_mod,
                {
                    "upload": "DYNAMIC_UPLOAD_IMAGE_URL",
                    "dyn": "CREATE_DYN_URL",
                    "nav": "NAV_URL",
                    "upcover": "ARTICLE_UPCOVER_URL",
                    "draft": "ARTICLE_DRAFT_URL",
                    "submit": "ARTICLE_SUBMIT_URL",
                    "spi": "FINGER_SPI_URL",
                    "list_all": "CREATIVE_LIST_ALL_URL",
                    "list_add": "CREATIVE_LIST_ADD_URL",
                }[key],
                value,
            )
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _Handler.requests_log = []
        _Handler.gets = []
        _Handler.draft_counter = 100
        _Handler.article_counter = 850000
        _Handler.article_image_calls = 0
        _Handler.article_image_failures = 0
        _Handler.submit_failures = 0
        _Handler.submit_voucher = False
        _Handler.my_lists = []
        _Handler.new_list_id = 900
        _Handler.list_error = False
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _publisher(self, settings: dict | None = None):
        cfg = PlatformConfig(
            name="bilibili",
            cookies={"SESSDATA": "s", "bili_jct": "csrf", "buvid3": "b"},
            settings=settings
            or {"topics": ["原创漫画"], "image_category": "draw", "publish_mode": "dynamic"},
        )
        common = CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        return BilibiliPublisher(cfg, common)

    def _last_posts(self, path_prefix: str):
        return [r for r in _Handler.requests_log if r["path"].startswith(path_prefix)]

    def test_check(self):
        result = self._publisher().check()
        self.assertTrue(result.ok)
        self.assertIn("测试", result.message)

    def test_dynamic_publish_splits_at_nine(self):
        chapter = _make_chapter(Path(self.tmp.name))
        result = self._publisher().publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(len(result.details["urls"]), 2)  # 10 页拆 2 条
        self.assertIn("987654321", result.url)
        dyn_posts = self._last_posts("/dyn")
        upload_posts = self._last_posts("/upload-dyn")
        self.assertEqual(len(upload_posts), 10)
        self.assertEqual(len(dyn_posts), 2)
        first = json.loads(dyn_posts[0]["body"])
        self.assertEqual(len(first["dyn_req"]["pics"]), 9)
        self.assertEqual(first["dyn_req"]["pics"][0]["img_src"], "http://mock.hdslb.com/x.png")
        self.assertEqual(first["dyn_req"]["scene"], 2)

    def test_article_publish_single_column(self):
        chapter = _make_chapter(Path(self.tmp.name))
        result = self._publisher(
            {"publish_mode": "article", "topics": [], "image_category": "draw"}
        ).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(result.details["mode"], "article")
        # 链接必须用提交接口返回的正式文章 id，而不是草稿 aid
        self.assertIn("cv850001", result.url)
        self.assertNotIn("cv101", result.url)

        uploads = self._last_posts("/upcover")
        drafts = self._last_posts("/draft")
        submits = self._last_posts("/submit")
        self.assertEqual(len(uploads), 10)
        # 实测 upcover 只接受字段 binary；必须先走 binary，避免每次上传
        # 都因 file 被拒而刷“请求错误”
        self.assertIn(b'name="binary"', uploads[0]["body"])
        self.assertNotIn(b'name="file"', uploads[0]["body"])
        self.assertEqual(len(drafts), 1)
        self.assertEqual(len(submits), 1)
        # 顺序：全部图片 → 草稿 → 提交
        paths = [r["path"] for r in _Handler.requests_log]
        self.assertTrue(all(p.startswith("/upcover") for p in paths[:10]))
        self.assertTrue(paths[-2].startswith("/draft") and paths[-1].startswith("/submit"))

        data = parse_qs(drafts[0]["body"].decode("utf-8"))
        self.assertEqual(data["title"][0], "测试漫画 第01话")
        self.assertEqual(data["csrf"][0], "csrf")
        self.assertEqual(data["reprint"][0], "0")
        self.assertEqual(data["original"][0], "1")
        self.assertEqual(data["image_urls"][0], "https://mock.hdslb.com/bfs/article/xx.jpg")
        self.assertEqual(data["content"][0].count("<figure"), 10)
        submit_data = parse_qs(submits[0]["body"].decode("utf-8"))
        self.assertEqual(submit_data["aid"][0], "101")

    def test_article_links_staff_before_images(self):
        chapter = _make_chapter(Path(self.tmp.name), {"description": "自定义简介"})
        chapter.raw["staff"] = {"rows": [
            ["图源", "甲 & 乙", "https://space.bilibili.com/123?spm_id_from=test"],
            ["翻译", "小明"], ["嵌字", ""], ["校对", "<乙>", "456"],
        ]}
        publisher = self._publisher({"publish_mode": "article"})
        preview = "\n".join(publisher.full_preview(chapter))
        self.assertIn("图源：甲 & 乙 https://space.bilibili.com/123", preview)
        result = publisher.publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        for endpoint in ("/draft", "/submit"):
            content = parse_qs(self._last_posts(endpoint)[0]["body"].decode())["content"][0]
            self.assertTrue(content.startswith(
                '<p>自定义简介</p><hr/><p>图源：<a href="https://space.bilibili.com/123">甲 &amp; 乙</a></p>'
                '<p>翻译：小明</p><p>校对：<a href="https://space.bilibili.com/456">&lt;乙&gt;</a></p><figure'
            ))
        self.assertNotIn("小明", publisher._body_text(chapter))

    def test_staff_search_card_separate_from_alias(self):
        from manga_uploader.staff_credits import search_users
        from unittest.mock import patch
        face = "https://i0.hdslb.com/bfs/face/test.jpg"
        with patch("manga_uploader.staff_credits.HttpClient") as client:
            client.return_value.get_json.return_value = {"code": 0, "data": {"result": [
                {"mid": 123, "uname": "<em>User</em>", "upic": face},
                {"mid": 456, "uname": "Another", "upic": "https://example.org/untrusted"},
            ]}}
            users = search_users("@User")
            self.assertEqual(users[0], {"uid": "123", "name": "User", "face": face})
            self.assertEqual(users[1]["face"], "")
        chapter = _make_chapter(Path(self.tmp.name))
        chapter.raw["staff"] = {"rows": [["修图", "署名", "123", "User & Co", face]]}
        from manga_uploader.publishers.bilibili_opus import build_opus
        from manga_uploader.staff_credits import article_credits
        opus = build_opus({"title": "test"}, "", article_credits(chapter.raw), [], [])
        nodes = opus["content"]["paragraphs"][0]["text"]["nodes"]
        self.assertEqual(nodes[0]["word"]["words"], "修图：署名 ")
        self.assertEqual(nodes[1]["link"]["show_text"], "User & Co的空间")
        self.assertNotIn(face, json.dumps(opus))

    def test_staff_native_card_round_trip(self):
        chapter = _make_chapter(Path(self.tmp.name))
        chapter.raw["staff"] = {"rows": [["校对", "非非", "123", "非非", ""]]}
        for mode in ("ok", "plain", "wrong", "unknown"):
            with self.subTest(mode=mode), mock.patch.object(bili_mod, "OPUS_API", f"http://127.0.0.1:{self.port}"):
                _Handler.requests_log = []
                _Handler.mode = mode
                publisher = self._publisher({"publish_mode": "article"})
                result = publisher.publish(chapter)
                self.assertFalse(self._last_posts("/submit"))
                self.assertFalse(self._last_posts("/draft"))
                posts = [r for r in _Handler.requests_log if r["path"].startswith("/create/opus")]
                if mode in ("plain", "wrong"):
                    self.assertFalse(posts)
                    self.assertIn("未能核实", result.message)
                    self.assertTrue(result.details["drafts"])
                    continue
                self.assertEqual(len(posts), 1)
                payload = json.loads(posts[0]["body"])
                self.assertEqual(payload["draft_id_str"], "101")
                paras = payload["opus_req"]["opus"]["content"]["paragraphs"]
                self.assertEqual(paras, _Handler.opus["content"]["paragraphs"])
                self.assertEqual(sum(p["para_type"] == 2 for p in paras), len(chapter.pages))
                nodes = [p["text"]["nodes"] for p in paras if p["para_type"] == 1][-1]
                self.assertEqual(nodes[0]["word"]["words"], "校对：")
                self.assertEqual(nodes[1]["node_type"], 4)
                self.assertEqual(nodes[1]["link"]["link_type"], 44)
                self.assertEqual(nodes[1]["link"]["biz_id"], "123")
                if mode == "unknown":
                    self.assertIn("待核实", result.message)
                else:
                    self.assertEqual(result.url, "https://www.bilibili.com/opus/999")

    def test_staff_invalid_manual_link_is_plain_text(self):
        chapter = _make_chapter(Path(self.tmp.name))
        chapter.raw["staff"] = {"rows": [["翻译", "名字", "javascript:alert(1)"]]}
        publisher = self._publisher({"publish_mode": "article"})
        self.assertIn("<p>翻译：名字</p>", publisher._article_content(chapter, []))
        chapter.raw["staff"]["rows"] = [["图源", ""]]
        self.assertNotIn("<hr", publisher._article_content(chapter, []))

    def test_article_splits_when_over_max(self):
        chapter = _make_chapter(Path(self.tmp.name))
        result = self._publisher(
            {"publish_mode": "article", "max_article_pages": 6}
        ).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(len(result.details["urls"]), 2)
        self.assertIn("cv850001", result.details["urls"][0])
        self.assertIn("cv850002", result.details["urls"][1])
        self.assertEqual(len(self._last_posts("/draft")), 2)
        self.assertEqual(len(self._last_posts("/submit")), 2)
        drafts = self._last_posts("/draft")
        first_content = parse_qs(drafts[0]["body"].decode("utf-8"))["content"][0]
        second_content = parse_qs(drafts[1]["body"].decode("utf-8"))["content"][0]
        self.assertEqual(first_content.count("<figure"), 6)
        self.assertEqual(second_content.count("<figure"), 4)

    def test_article_retries_transient_image_failure(self):
        """B站偶发抽风：第一轮 4 个上传接口组合全失败，自动重试后成功。"""
        _Handler.article_image_failures = 4
        chapter = _make_chapter(Path(self.tmp.name))
        result = self._publisher({"publish_mode": "article"}).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        # 10 张图 + 第一张图的 4 次失败尝试
        self.assertGreaterEqual(_Handler.article_image_calls, 14)
        drafts = self._last_posts("/draft")
        self.assertEqual(len(drafts), 1)
        data = parse_qs(drafts[0]["body"].decode("utf-8"))
        self.assertEqual(data["content"][0].count("<figure"), 10)

    def test_full_preview_article_lists_all_pages_and_html(self):
        chapter = _make_chapter(Path(self.tmp.name))
        lines = self._publisher({"publish_mode": "article"}).full_preview(chapter)
        text = "\n".join(lines)
        self.assertIn("HTML 结构示例", text)
        self.assertIn("<figure", text)
        for i in range(1, 11):
            self.assertIn(f"{i:03d}.png", text)
        self.assertNotIn("源文件检查", text)  # 连续编号无警告

    def test_article_uses_5mb_pipeline(self):
        cfg = PlatformConfig(
            name="bilibili",
            cookies={"SESSDATA": "s", "bili_jct": "csrf"},
            settings={"publish_mode": "article"},
        )
        common = CommonConfig(
            output_dir=str(Path(self.tmp.name) / "out"), max_bytes_mb=10.0
        )
        publisher = BilibiliPublisher(cfg, common)
        # 允许格式与大小：仅 jpg/png，5MB 内（article 模式通过 prepare_pages 参数落实）
        self.assertEqual(bili_mod.ARTICLE_ALLOWED_EXTS, {".jpg", ".jpeg", ".png"})
        self.assertEqual(bili_mod.ARTICLE_MAX_BYTES, 5 * 1024 * 1024)
        self.assertIsNotNone(publisher)

    def test_ensure_session_fills_device_cookies(self):
        """发布前自动补全 buvid3/buvid4/b_nut/DedeUserID（-352 风控依赖）。"""
        publisher = self._publisher({"publish_mode": "article"})
        added = publisher.ensure_session()
        self.assertIn("buvid4", added)
        self.assertIn("b_nut", added)
        self.assertEqual(added.get("DedeUserID"), "1")
        jar = publisher.http.session.cookies
        self.assertEqual(jar.get("buvid4"), "MOCK-BUVID4")
        self.assertEqual(jar.get("buvid3"), "b")  # 已有值不覆盖
        self.assertTrue(any(path.startswith("/spi") for path in _Handler.gets))
        self.assertTrue(any(path.startswith("/nav") for path in _Handler.gets))

    def test_image_delay_is_clamped_and_safe(self):
        """image_delay：非法值回退 0，过大夹到 60 秒（不会把发布拖成几小时）。"""
        chapter = _make_chapter(Path(self.tmp.name))
        with mock.patch("time.sleep") as sleeper:
            result = self._publisher(
                {"publish_mode": "article", "image_delay": 9999}
            ).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(sleeper.call_count, 10)
        for call in sleeper.call_args_list:
            self.assertLessEqual(call.args[0], 60.0)

        # 手改配置写成非数字：回退成 0（不延时），而不是崩在 float() 上
        second = Path(self.tmp.name) / "second"
        second.mkdir(parents=True, exist_ok=True)
        chapter = _make_chapter(second)
        with mock.patch("time.sleep") as sleeper:
            result = self._publisher(
                {"publish_mode": "article", "image_delay": "abc"}
            ).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(sleeper.call_count, 0)

    def test_retry_settings_are_clamped(self):
        """重试次数/退避基准同样夹住：填 100 次不会真的等差重试 100 轮。"""
        _Handler.submit_failures = 99
        chapter = _make_chapter(Path(self.tmp.name))
        with mock.patch("time.sleep") as sleeper:
            result = self._publisher(
                {"publish_mode": "article", "submit_attempts": 100, "submit_retry_wait": 9999}
            ).publish(chapter)
        self.assertEqual(result.status, "partial")
        # 次数夹到上限 10
        self.assertEqual(len(self._last_posts("/submit")), 10)
        # 单次退避最多 120 秒
        for call in sleeper.call_args_list:
            self.assertLessEqual(call.args[0], 120.0)

    def test_ensure_session_keeps_user_filled_cookies(self):
        """配置里填好的设备 Cookie 原样使用，不覆盖、也不再多打网络请求。"""
        cfg = PlatformConfig(
            name="bilibili",
            cookies={
                "SESSDATA": "s",
                "bili_jct": "csrf",
                "buvid3": "my-buvid3",
                "buvid4": "my-buvid4",
                "b_nut": "1700000000",
                "DedeUserID": "12345",
            },
            settings={"publish_mode": "article"},
        )
        publisher = BilibiliPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        self.assertEqual(publisher.ensure_session(), {})
        jar = publisher.http.session.cookies
        self.assertEqual(jar.get("buvid4"), "my-buvid4")
        self.assertEqual(jar.get("b_nut"), "1700000000")
        self.assertEqual(jar.get("DedeUserID"), "12345")
        self.assertEqual(_Handler.gets, [])  # 不需要再请求 spi / nav

    def test_article_requests_carry_browser_headers(self):
        """接口请求必须带 Referer/Origin（裸请求容易被风控判成脚本）。"""
        chapter = _make_chapter(Path(self.tmp.name))
        result = self._publisher({"publish_mode": "article"}).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        for record in self._last_posts("/draft") + self._last_posts("/submit"):
            self.assertEqual(
                record["headers"].get("Referer"), bili_mod.ARTICLE_EDIT_REFERER
            )
            self.assertEqual(record["headers"].get("Origin"), bili_mod.MEMBER_ORIGIN)
        upload = self._last_posts("/upcover")[0]
        self.assertEqual(upload["headers"].get("Referer"), bili_mod.ARTICLE_REFERER)
        self.assertEqual(upload["headers"].get("Origin"), bili_mod.MEMBER_ORIGIN)

    def test_352_retries_with_backoff_then_succeeds(self):
        """-352 是风控，不是参数错：退避重试后应当能发出去。"""
        _Handler.submit_failures = 2
        chapter = _make_chapter(Path(self.tmp.name))
        with mock.patch("time.sleep", lambda *a, **k: None):
            result = self._publisher(
                {"publish_mode": "article", "submit_retry_wait": 0}
            ).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(len(self._last_posts("/submit")), 3)
        self.assertIn("cv850001", result.url)

    def test_352_keeps_draft_for_manual_publish(self):
        """一直 -352 时保留草稿，并给出创作中心手动发布入口。"""
        _Handler.submit_failures = 99
        chapter = _make_chapter(Path(self.tmp.name))
        with mock.patch("time.sleep", lambda *a, **k: None):
            result = self._publisher(
                {"publish_mode": "article", "submit_retry_wait": 0}
            ).publish(chapter)
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(self._last_posts("/submit")), 3)  # 默认重试 3 次
        drafts = result.details["drafts"]
        self.assertEqual(len(drafts), 1)
        self.assertIn("aid=101", drafts[0])
        self.assertEqual(result.url, drafts[0])
        self.assertIn("已保留草稿", result.message)
        self.assertIn("-352", result.message)

    def test_voucher_requires_manual_verification(self):
        """响应带 v_voucher：提示人工验证，且不做无意义的重试。"""
        _Handler.submit_failures = 99
        _Handler.submit_voucher = True
        chapter = _make_chapter(Path(self.tmp.name))
        with mock.patch("time.sleep", lambda *a, **k: None):
            result = self._publisher(
                {"publish_mode": "article", "submit_retry_wait": 0}
            ).publish(chapter)
        self.assertEqual(result.status, "partial")
        self.assertEqual(len(self._last_posts("/submit")), 1)
        self.assertIn("人机验证", result.message)
        self.assertEqual(len(result.details["drafts"]), 1)

    def test_image_delay_adds_random_pause(self):
        """image_delay：每张图上传后插入 0~image_delay 秒随机延时。"""
        chapter = _make_chapter(Path(self.tmp.name))
        with mock.patch("time.sleep") as sleeper:
            result = self._publisher(
                {"publish_mode": "article", "image_delay": 1.0}
            ).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(sleeper.call_count, 10)
        for call in sleeper.call_args_list:
            self.assertGreaterEqual(call.args[0], 0.0)
            self.assertLessEqual(call.args[0], 1.0)

    def test_publish_missing_cookie(self):
        cfg = PlatformConfig(name="bilibili", cookies={})
        publisher = BilibiliPublisher(cfg, CommonConfig())
        chapter = _make_chapter(Path(self.tmp.name))
        with self.assertRaises(Exception):
            publisher.publish(chapter)

    # ---------- 专栏标签 / 文集 ----------

    def test_split_tags_normalizes(self):
        """标签：混用分隔符、去 # 前缀、去重、单条 20 字、最多 10 个。"""
        self.assertEqual(
            BilibiliPublisher.split_tags("东方, 东方 、#汉化；漫画 漫画\n  例大祭"),
            ["东方", "汉化", "漫画", "例大祭"],
        )
        self.assertEqual(BilibiliPublisher.split_tags(None), [])
        self.assertEqual(BilibiliPublisher.split_tags(" ,,、 "), [])
        many = BilibiliPublisher.split_tags([f"标签{i}" for i in range(15)])
        self.assertEqual(len(many), bili_mod.TAG_LIMIT)
        long_tag = BilibiliPublisher.split_tags(["x" * 40])[0]
        self.assertEqual(len(long_tag), bili_mod.TAG_MAX_CHARS)

    def test_article_tags_platform_then_comic(self):
        """标签来源：manga.json platforms.bilibili.tags → config.yaml → 漫画顶层标签。"""
        chapter = _make_chapter(
            Path(self.tmp.name), bili_meta={"tags": "汉化, 东方"}
        )
        self.assertEqual(
            self._publisher({"publish_mode": "article"})._article_tags(chapter),
            ["汉化", "东方"],
        )
        from_config = _make_chapter(Path(self.tmp.name) / "b", bili_meta={})
        self.assertEqual(
            self._publisher(
                {"publish_mode": "article", "tags": "配置标签"}
            )._article_tags(from_config),
            ["配置标签"],
        )
        comic_tags = _make_chapter(
            Path(self.tmp.name) / "c", bili_meta={}, tags=["顶层标签"]
        )
        self.assertEqual(
            self._publisher({"publish_mode": "article"})._article_tags(comic_tags),
            ["顶层标签"],
        )

    def test_article_post_data_carries_tags_and_list_id(self):
        """草稿/提交 payload：带 tags（逗号分隔）与 list_id。"""
        chapter = _make_chapter(Path(self.tmp.name))
        publisher = self._publisher(
            {"publish_mode": "article", "tags": "汉化,东方", "list_id": 123}
        )
        data = publisher._article_post_data(chapter, "<p>x</p>")
        self.assertEqual(data["tags"], "汉化,东方")
        self.assertEqual(data["list_id"], "123")
        # 没填标签时不要塞空 tags（避免把草稿标签清空）
        bare = self._publisher({"publish_mode": "article"})
        chapter.raw = {"platforms": {"bilibili": {"tags": ""}}}
        chapter.tags = []
        self.assertNotIn("tags", bare._article_post_data(chapter, "<p>x</p>"))

    def test_reuses_existing_list_id_by_name(self):
        """文集名命中已有文集：直接用它的 id，不再新建。"""
        _Handler.my_lists = [
            {"id": 777, "name": "东方", "articles_count": 3},
            {"id": 778, "name": "主角组", "articles_count": 1},
        ]
        chapter = _make_chapter(Path(self.tmp.name))
        result = self._publisher(
            {"publish_mode": "article", "list_name": "主角组"}
        ).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        drafts = self._last_posts("/draft")
        data = parse_qs(drafts[0]["body"].decode("utf-8"))
        self.assertEqual(data["list_id"][0], "778")
        self.assertEqual(self._last_posts("/list-add"), [])

    def test_creates_list_when_name_missing(self):
        """文集名没找到：自动新建，并把新 id 写进草稿。"""
        _Handler.my_lists = [{"id": 777, "name": "东方"}]
        chapter = _make_chapter(Path(self.tmp.name))
        result = self._publisher(
            {"publish_mode": "article", "list_name": "东方新刊"}
        ).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        created = self._last_posts("/list-add")
        self.assertEqual(len(created), 1)
        self.assertEqual(
            parse_qs(created[0]["body"].decode("utf-8"))["name"][0], "东方新刊"
        )
        data = parse_qs(self._last_posts("/draft")[0]["body"].decode("utf-8"))
        self.assertEqual(data["list_id"][0], str(_Handler.new_list_id))

    def test_list_api_failure_does_not_block_publish(self):
        """文集接口被风控/网络失败：只记日志，专栏照发（list_id=0）。"""
        _Handler.list_error = True
        chapter = _make_chapter(Path(self.tmp.name))
        result = self._publisher(
            {"publish_mode": "article", "list_name": "东方"}
        ).publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        data = parse_qs(self._last_posts("/draft")[0]["body"].decode("utf-8"))
        self.assertEqual(data["list_id"][0], "0")

    def test_preview_and_plan_show_tags_and_list(self):
        chapter = _make_chapter(Path(self.tmp.name), bili_meta={})
        publisher = self._publisher(
            {"publish_mode": "article", "tags": "汉化,东方", "list_name": "东方"}
        )
        plan = "\n".join(publisher.plan(chapter))
        self.assertIn("标签：汉化、东方", plan)
        self.assertIn("文集：东方（不存在时自动新建）", plan)
        preview = "\n".join(publisher.full_preview(chapter))
        self.assertIn("标签：汉化、东方", preview)
        self.assertIn("文集：东方（不存在时自动新建）", preview)
        # 不加入文集时文案明确
        bare = self._publisher({"publish_mode": "article"})
        self.assertIn("（不加入文集）", "\n".join(bare.plan(chapter)))


if __name__ == "__main__":
    unittest.main()
