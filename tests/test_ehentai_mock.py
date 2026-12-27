import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from PIL import Image

from manga_uploader.config import CommonConfig, PlatformConfig
from manga_uploader.http_client import HttpError
from manga_uploader.models import Chapter
from manga_uploader.publishers import ehentai as eh_mod
from manga_uploader.publishers.base import PublisherError
from manga_uploader.publishers.ehentai import EhentaiPublisher

UPLOAD_HTML = """<!DOCTYPE html><html><body>
<script type="text/javascript">
var base_url = "http://127.0.0.1/"; var apiuid = 9431265; var apikey = "a0913654b07c9295ffeb";
</script>
<form id="uploadform" method="post" enctype="multipart/form-data" action="/upload">
  <input type="hidden" name="MAX_FILE_SIZE" value="1258291200">
  <input type="hidden" name="PHP_SESSION_UPLOAD_PROGRESS" value="sesstoken123">
  <input type="hidden" name="do_save" value="1">
  <input type="text" id="gname_en" name="gname_en" maxlength="500">
  <input type="text" id="gname_jp" name="gname_jp" maxlength="500">
  <select name="category">
    <option value="2" selected>Doujinshi</option>
    <option value="3">Manga</option>
    <option value="9">Non-H</option>
  </select>
  <select name="langtag">
    <option value="0" selected>Japanese / No Text</option>
    <option value="3437">Chinese</option>
    <option value="1058">English</option>
  </select>
  <input type="radio" name="langtype" value="0" checked>
  <input type="radio" name="langtype" value="1">
  <input type="radio" name="langtype" value="2">
  <input type="checkbox" name="langctl">
  <select name="folderid">
    <option value="1">个人文件夹</option>
    <option value="0" selected>Unsorted</option>
  </select>
  <textarea name="ulcomment"></textarea>
  <input type="text" name="some_unknown_field" value="do_not_copy_me">
  <input type="checkbox" name="tos">
  <input type="file" id="uploadfiles" name="files[]" multiple>
</form>
</body></html>"""

SUCCESS_HTML = """<html><body><a href="https://e-hentai.org/g/abcdef0123456789/1/">view gallery</a></body></html>"""
HOME_HTML = """<html><body><h1>E-Hentai Galleries</h1>
<p>Found 1,609,366 results.</p></body></html>"""
DRAFT_HTML = """<html><body>
<form id="uploadform" action="/upload?ulgid=99999" method="post" enctype="multipart/form-data">
<input type="hidden" name="do_save" value="1">
<h2>测试漫画 第01话</h2>
<td class="v">11</td>
<td class="v">No (Unpublished)</td>
<input id="pagesel_1" name="pagesel_1" type="text" value="1">
<input id="pagesel_2" name="pagesel_2" type="text" value="2">
<input id="pagesel_3" name="pagesel_3" type="text" value="3">
<input id="pagesel_4" name="pagesel_4" type="text" value="4">
<input id="pagesel_5" name="pagesel_5" type="text" value="5">
</form>
<div id="progress_readout"><p>Added <strong>5</strong> new images to the gallery.</p></div>
</body></html>"""


class _Handler(BaseHTTPRequestHandler):
    posts: list = []
    gets: list = []
    page_html = UPLOAD_HTML
    redirect_url = ""
    progress_calls = 0
    progress_cookies: list = []
    upload_delay = 0.0

    def log_message(self, *args):
        pass

    def do_GET(self):
        cls = self.__class__
        cls.gets.append(self.path)
        if "act=publish" in self.path:
            body = SUCCESS_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/upload") and cls.redirect_url:
            self.send_response(302)
            self.send_header("Location", cls.redirect_url)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.startswith("/home"):
            body = HOME_HTML.encode("utf-8")
        else:
            body = cls.page_html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # 真实站点会下发 PHPSESSID；上传进度就是按这个会话记的
        self.send_header("Set-Cookie", "PHPSESSID=mock-session; path=/")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        if self.path.startswith("/api"):
            # 站点自带的上传进度接口：模拟返回 42% 与 done
            payload = {"progress": "<p>Uploading 42%</p>"}
            self.__class__.progress_calls += 1
            self.__class__.progress_cookies.append(self.headers.get("Cookie", ""))
            if self.__class__.progress_calls > 1:
                payload["done"] = 1
            out = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        self.__class__.posts.append(
            {"path": self.path, "body": body, "headers": dict(self.headers)}
        )
        if self.__class__.upload_delay:
            time.sleep(self.__class__.upload_delay)
        out = DRAFT_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


def _make_chapter(tmp: Path) -> Chapter:
    folder = tmp / "ch01"
    folder.mkdir(parents=True)
    pages = []
    for i in range(1, 6):
        page = folder / f"{i:03d}.png"
        Image.new("RGB", (800, 1200), (60 + i * 10, 80, 100)).save(page)
        pages.append(page)
    return Chapter(
        key="ch01",
        title="测试漫画 第01话",
        description="EH 简介",
        tags=["原创", "parody:original"],
        pages=pages,
        source_dir=folder,
        raw={"platforms": {"ehentai": {"category": "Manga", "extra_tags": ["artist:someone"]}}},
    )


# 复刻朋友 2026-09-16 日志里的报错文本（国内直连 upload.e-hentai.org 超时）
_CONNECT_BOOM = (
    "GET https://upload.e-hentai.org/managegallery?act=new 多次重试后仍然失败："
    "HTTPSConnectionPool(host='upload.e-hentai.org', port=443): Max retries exceeded with "
    "url: /managegallery?act=new (Caused by ConnectTimeoutError(..., 'Connection to "
    "upload.e-hentai.org timed out. (connect timeout=30.0)'))"
)


class TestEhentaiConnectErrors(unittest.TestCase):
    """连不上境外站时，报错要直接告诉用户「去配代理」，而不是丢一串 requests 堆栈。"""

    def setUp(self):
        # 模拟站点测试不访问外部 IP 服务，地区判定另有独立测试。
        lookup = mock.patch("manga_uploader.http_client.lookup_exit_ip", return_value=("192.0.2.1", "US"))
        lookup.start()
        self.addCleanup(lookup.stop)
        self.tmp = tempfile.TemporaryDirectory()
        # 这些用例断言的是“没有代理时的提示”，别让跑测试的机器上的系统代理影响结果
        patcher = mock.patch(
            "manga_uploader.http_client.detect_system_proxy", return_value=""
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={},
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _publisher(self):
        pub = EhentaiPublisher(
            self.cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        # 这些用例只关心报错文案，不要真的去探测 upload.e-hentai.org（会等超时）
        pub.http.ensure_route = lambda *a, **k: ""  # type: ignore[assignment]
        return pub

    def test_check_reports_proxy_hint_on_connect_timeout(self):
        publisher = self._publisher()
        with mock.patch.object(publisher.http, "get", side_effect=HttpError(_CONNECT_BOOM)):
            result = publisher.check()
        self.assertFalse(result.ok)
        self.assertIn("upload.e-hentai.org", result.message)
        self.assertIn("代理", result.message)
        self.assertIn("系统代理", result.message)

    def test_publish_reports_proxy_hint_on_connect_timeout(self):
        publisher = self._publisher()
        with mock.patch.object(publisher.http, "get", side_effect=HttpError(_CONNECT_BOOM)):
            with self.assertRaises(PublisherError) as ctx:
                publisher.publish(_make_chapter(Path(self.tmp.name)))
        text = str(ctx.exception)
        self.assertIn("代理", text)
        self.assertIn("系统代理", text)

    def test_connect_error_detector_ignores_business_errors(self):
        """业务报错（服务端 200 但提示未登录/无资格）不能被当成网络不通。"""
        self.assertTrue(eh_mod._is_connect_error(HttpError(_CONNECT_BOOM)))
        self.assertFalse(eh_mod._is_connect_error(PublisherError("Cookie 无效或未登录")))

    def test_tls_eof_with_proxy_reports_actual_route(self):
        """代理是全自动的：报错里要写清这次实际走的是哪条，并说明会自动换路。"""
        self.cfg.settings.update(proxy_url="http://127.0.0.1:7890")
        with mock.patch(
            "manga_uploader.http_client.detect_system_proxy",
            return_value="http://127.0.0.1:7890",
        ):
            publisher = self._publisher()
        error = HttpError("SSLError: [SSL: UNEXPECTED_EOF_WHILE_READING]")
        with mock.patch.object(publisher.http, "get", side_effect=error):
            result = publisher.check()
        self.assertFalse(result.ok)
        self.assertIn("当前请求走的是代理：http://127.0.0.1:7890", result.message)
        self.assertIn("自动换直连重试", result.message)
        self.assertIn("TLS 连接被中途关闭", result.message)
        self.assertIn("不能据此判断 Cookie 失效", result.message)
        self.assertNotIn("手填代理 URL 优先", result.message)
        publisher.http.close()

    def test_tls_eof_without_proxy_reports_route(self):
        publisher = self._publisher()
        hint = eh_mod._connect_hint(publisher.http, HttpError("SSLEOFError"))
        self.assertIn("直连", hint)
        self.assertIn("TLS 连接被中途关闭", hint)
        publisher.http.close()

    def test_cloudflare_block_gives_node_hint_for_check_and_upload(self):
        from requests import Response
        publisher = self._publisher()
        response = Response()
        response.status_code = 403
        response._content = b'<title>Cloudflare</title><h1>Sorry, you have been blocked</h1>'
        publisher.http.last_request = response
        with mock.patch.object(publisher.http, "get", side_effect=HttpError("403")):
            result = publisher.check()
            self.assertFalse(result.ok)
            self.assertIn("请使用欧美节点", result.message)
            with self.assertRaisesRegex(PublisherError, "请使用欧美节点"):
                publisher.publish(_make_chapter(Path(self.tmp.name)))
        response._content = b'Permission denied'
        self.assertEqual(eh_mod._cloudflare_block_hint(publisher.http), "")
        response.status_code = 200
        response._content = b'Cloudflare: Sorry, you have been blocked'
        self.assertEqual(eh_mod._cloudflare_block_hint(publisher.http), "")
        publisher.http.close()

    def test_proxy_diagnostic_does_not_expose_proxy_credentials(self):
        publisher = self._publisher()
        publisher.http.session.proxies["https"] = "http://user:secret@[::1]:7890/?token=private"
        hint = eh_mod._connect_hint(publisher.http, HttpError(_CONNECT_BOOM))
        self.assertIn("http://[::1]:7890", hint)
        for value in ("user", "secret", "private"):
            self.assertNotIn(value, hint)
        publisher.http.close()


class TestEhentaiPublisherMock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls._orig = eh_mod.UPLOAD_PAGE_URL
        cls._orig_api = eh_mod.UPLOAD_API_URL
        eh_mod.UPLOAD_PAGE_URL = f"http://127.0.0.1:{cls.port}/upload"
        eh_mod.UPLOAD_API_URL = f"http://127.0.0.1:{cls.port}/api"

    @classmethod
    def tearDownClass(cls):
        eh_mod.UPLOAD_PAGE_URL = cls._orig
        eh_mod.UPLOAD_API_URL = cls._orig_api
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _Handler.posts = []
        _Handler.gets = []
        _Handler.page_html = UPLOAD_HTML
        _Handler.redirect_url = ""
        _Handler.progress_calls = 0
        _Handler.progress_cookies = []
        _Handler.upload_delay = 0.0
        # 模拟站点测试不访问外部 IP 服务，地区判定另有独立测试。
        lookup = mock.patch("manga_uploader.http_client.lookup_exit_ip", return_value=("192.0.2.1", "US"))
        lookup.start()
        self.addCleanup(lookup.stop)
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_official_language_type_zero(self):
        cfg = PlatformConfig(name="ehentai", cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
                             settings={"langtype": 0, "upload_mode": "files"})
        publisher = EhentaiPublisher(cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out")))
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "ok", result.message)
        body = _Handler.posts[0]["body"]
        self.assertIn(b'name="langtype"\r\n\r\n0\r\n', body)
        self.assertNotIn(b'name="langctl"', body)

    def test_publish(self):
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={
                "category_label": "Manga",
                "language_label": "Chinese",
                "upload_mode": "files",  # 逐张上传路径的回归测试
            },
        )
        publisher = EhentaiPublisher(cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out")))
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(result.url, "https://e-hentai.org/g/abcdef0123456789/1")

        self.assertEqual(len(_Handler.posts), 1)
        body = _Handler.posts[0]["body"]
        self.assertIn(b'name="gname_en"', body)
        self.assertIn("测试漫画 第01话".encode("utf-8"), body)
        self.assertIn(b'name="ulcomment"', body)
        self.assertIn("EH 简介".encode("utf-8"), body)
        self.assertIn(b'name="files[]"', body)
        self.assertEqual(body.count(b'name="files[]"'), 5)
        # 真实字段：分类 Manga value=3；语言保留页面默认 Japanese/No Text；勾选 TOS
        self.assertIn(b'name="category"\r\n\r\n3\r\n', body)
        self.assertIn(b'name="langtag"\r\n\r\n3437\r\n', body)
        # 汉化默认：langtype=1(Translated)，并勾选专业翻译者 langctl
        self.assertIn(b'name="langtype"\r\n\r\n1\r\n', body)
        self.assertIn(b'name="langctl"\r\n\r\non\r\n', body)
        self.assertIn(b'name="tos"\r\n\r\non\r\n', body)
        # 隐藏字段照常回传（会话进度、文件大小限制）
        self.assertIn(b"sesstoken123", body)
        self.assertIn(b"1258291200", body)
        self.assertIn(b"do_save", body)
        # 未映射的未知文本框不自动填默认值
        self.assertNotIn(b'name="some_unknown_field"', body)
        self.assertNotIn(b"do_not_copy_me", body)

    def test_publish_default_zip_single_archive(self):
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={"category_label": "Manga", "language_label": "Chinese"},
        )
        publisher = EhentaiPublisher(cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out")))
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(len(_Handler.posts), 1)
        body = _Handler.posts[0]["body"]
        # zip 模式：只发一个 files[] 归档（application/zip），内含 5 张页面
        self.assertEqual(body.count(b'name="files[]"'), 1)
        self.assertIn(b"application/zip", body)
        self.assertIn(b'filename="gallery.zip"', body)
        # 归档内按页序固定三位命名（001.png … 005.png），字典序与自然序一致
        self.assertIn(b"001.png", body)
        self.assertIn(b"005.png", body)

    def _zip_from_last_post(self) -> bytes:
        """从 mock 收到的 multipart body 里取出 zip 原始字节。"""
        return self._zip_from_post(_Handler.posts[-1])

    def _zip_from_post(self, post: dict) -> bytes:
        """从 mock 收到的某条 multipart body 里取出 zip 原始字节。"""
        import io
        import zipfile

        body = post["body"]
        boundary = post["headers"]["Content-Type"].split("boundary=")[1].strip()
        marker = b"\r\n--" + boundary.encode()
        start = body.index(b"PK\x03\x04")
        end = body.rindex(marker)
        return body[start:end]

    def test_zip_upload_sends_originals_without_compression(self):
        """E 站归档不限单图大小：zip 模式必须直接打包原始文件，不做压缩/缩放。"""
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={"category_label": "Manga", "language_label": "Chinese"},
        )
        # 故意把压缩参数调成“会明显改图”：真压缩了就不可能和原文件逐字节相同
        common = CommonConfig(
            output_dir=str(Path(self.tmp.name) / "out"),
            max_bytes_mb=0.001,
            max_width=64,
            quality=20,
        )
        publisher = EhentaiPublisher(cfg, common)
        chapter = _make_chapter(Path(self.tmp.name))
        result = publisher.publish(chapter)
        self.assertEqual(result.status, "ok", result.message)

        import io
        import zipfile

        blob = self._zip_from_last_post()
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            self.assertEqual(
                zf.namelist(),
                ["001.png", "002.png", "003.png", "004.png", "005.png"],
            )
            for index, source in enumerate(chapter.pages, 1):
                self.assertEqual(
                    zf.read(f"{index:03d}.png"),
                    Path(source).read_bytes(),
                    f"{index:03d}.png 应与源文件完全一致（说明没被压缩）",
                )

    def test_zip_splits_into_volumes_when_over_limit(self):
        """归档超过单次上传上限时自动分卷：每卷一次普通整包上传，追加到同一画廊。"""
        import io
        import zipfile

        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            # 每卷上限 1KB：5 张图必然被切成多卷
            settings={"category_label": "Manga", "zip_max_mb": 0.001},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "ok", result.message)
        uploads = [p for p in _Handler.posts if p["path"].startswith("/upload")]
        self.assertGreaterEqual(len(uploads), 2, "没有分卷上传")
        # 各卷合起来正好是 001…005，且顺序不乱（站点按文件名排页）
        names: list[str] = []
        for post in uploads:
            with zipfile.ZipFile(io.BytesIO(self._zip_from_post(post))) as zf:
                names += zf.namelist()
        self.assertEqual(names, ["001.png", "002.png", "003.png", "004.png", "005.png"])

    def test_zip_split_can_be_disabled(self):
        """zip_split_uploads=false 时保持单包（超限就交给站点报 413）。"""
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={"category_label": "Manga", "zip_max_mb": 0.001, "zip_split_uploads": False},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "ok", result.message)
        uploads = [p for p in _Handler.posts if p["path"].startswith("/upload")]
        self.assertEqual(len(uploads), 1)

    def test_zip_upload_multipart_is_wellformed(self):
        """回归（用户 09-18 遇到）：流式上传必须发“长度已知的类文件对象”。

        之前用生成器当 body，requests 会加 `Transfer-Encoding: chunked`，
        urllib3 却按原始字节发送 → 请求体与头不一致，Cloudflare/e-hentai 直接 400。
        """
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={"category_label": "Manga", "language_label": "Chinese"},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "ok", result.message)
        post = _Handler.posts[-1]
        self.assertNotIn("Transfer-Encoding", post["headers"])
        self.assertEqual(int(post["headers"]["Content-Length"]), len(post["body"]))
        self.assertTrue(post["body"].startswith(b"--"))
        self.assertTrue(post["body"].rstrip().endswith(b"--"))

    def test_zip_upload_reports_byte_progress(self):
        """上传时要轮询站点自己的进度接口（/api method=uploadprogress）并转成进度事件。"""
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={"category_label": "Manga", "language_label": "Chinese"},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        calls: list[dict] = []

        def fake_progress(stage, done, total, message="", *, chapter_key="", unit=""):
            calls.append(
                {"stage": stage, "done": done, "total": total, "message": message, "unit": unit}
            )

        # 让上传请求慢一点，进度轮询才有机会跑
        _Handler.upload_delay = 1.5
        with mock.patch.object(publisher, "progress", side_effect=fake_progress):
            result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "ok", result.message)
        self.assertGreaterEqual(_Handler.progress_calls, 1, "没有轮询站点进度接口")
        # 轮询必须带上上传页下发的会话 Cookie（真实站点靠它区分“这个上传”的进度）
        self.assertTrue(
            any("PHPSESSID=mock-session" in c for c in _Handler.progress_cookies),
            f"进度轮询没带会话 Cookie：{_Handler.progress_cookies}",
        )
        site = [c for c in calls if "站点上传进度" in c["message"]]
        self.assertTrue(site, f"没有把站点进度转成事件：{calls}")
        self.assertEqual(site[-1]["done"], 42)
        self.assertEqual(site[-1]["total"], 100)

    def test_progress_numbers_parsing(self):
        """站点进度文案解析：百分比 / 「12.3 MB / 45.6 MB」都要认。"""
        self.assertEqual(EhentaiPublisher._progress_numbers("Uploading 42%"), (42, 100, ""))
        done, total, unit = EhentaiPublisher._progress_numbers("12.5 MB / 50 MB")
        self.assertEqual(unit, "bytes")
        self.assertEqual(total, 50 * 1024 ** 2)
        self.assertEqual(done, int(12.5 * 1024 ** 2))
        self.assertEqual(EhentaiPublisher._progress_numbers("正在处理，请稍候"), (0, 0, ""))
        self.assertEqual(eh_mod.strip_tags("<p>Uploading <b>42%</b></p>"), "Uploading 42%")

    def test_archive_pages_never_compress_even_over_limit(self):
        """体积超上限也不自动压图（掉画质的活交给用户自己决定）。"""
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={"category_label": "Manga", "zip_max_mb": 0.001},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        chapter = _make_chapter(Path(self.tmp.name))
        pages = publisher._archive_pages(chapter)
        # 返回的就是原始文件（不是 PreparedPage），逐字节一致
        self.assertEqual([Path(p) for p in pages], [Path(p) for p in chapter.pages])
    def test_archive_pages_keep_originals_within_limit(self):
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={"category_label": "Manga", "zip_max_mb": 100},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        chapter = _make_chapter(Path(self.tmp.name))
        self.assertEqual(publisher._archive_pages(chapter), list(chapter.pages))

    def test_archive_pages_keep_originals_but_convert_webp(self):
        """常见格式直接用原图；站点不吃的 webp 才回退到转换管线。"""
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={"category_label": "Manga"},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        chapter = _make_chapter(Path(self.tmp.name))
        self.assertEqual(publisher._archive_pages(chapter), chapter.pages)

        webp = Path(self.tmp.name) / "webp"
        webp.mkdir()
        bad = webp / "001.webp"
        Image.new("RGB", (100, 100), (10, 20, 30)).save(bad, format="WEBP")
        chapter2 = Chapter(
            key="webp",
            title="webp 测试",
            description="",
            tags=[],
            pages=[bad],
            source_dir=webp,
            raw={},
        )
        converted = publisher._archive_pages(chapter2)
        self.assertTrue(converted, "webp 应走转换管线")
        self.assertTrue(all(Path(p.path).suffix.lower() in (".jpg", ".jpeg", ".png") for p in converted))

    def test_preview_names_match_upload_names(self):
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={"category_label": "Manga", "language_label": "Chinese"},
        )
        publisher = EhentaiPublisher(cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out")))
        chapter = _make_chapter(Path(self.tmp.name))
        lines = publisher.full_preview(chapter)
        # 预览应展示 zip 打包后的文件名（001.png …），并标注源文件名
        self.assertIn("[  1] 001.png（源文件 001.png", "\n".join(lines))
        self.assertIn("[  5] 005.png（源文件 005.png", "\n".join(lines))
        # 预览文件名与实际打包名完全一致
        upload_names = publisher._upload_names(chapter.pages)
        self.assertEqual(len(upload_names), 5)
        self.assertEqual(upload_names[0], "001.png")
        self.assertEqual(upload_names[-1], "005.png")
        # 超过 99 页时统一三位及以上，字典序与自然序一致
        fake_pages = [Path(f"{i:03d}.png") for i in range(1, 151)]
        wide = publisher._upload_names(fake_pages)
        self.assertEqual(wide[0], "001.png")
        self.assertEqual(wide[-1], "150.png")
        self.assertEqual(sorted(wide), wide)

    def test_publish_platform_override_second_title(self):
        chapter = _make_chapter(Path(self.tmp.name))
        chapter.raw["platforms"] = {
            "ehentai": {
                "title_jpn": "エロマンガ第01話",
                "gname_jp": "エロマンガ第01話",
                "category": "Manga",
            }
        }
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={
                "category_label": "Manga",
            },
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        result = publisher.publish(chapter)
        self.assertEqual(result.status, "ok", result.message)
        body = _Handler.posts[0]["body"]
        self.assertIn(b'name="gname_en"', body)
        self.assertIn(b'name="gname_jp"', body)
        self.assertIn("エロマンガ第01話".encode("utf-8"), body)
        # 平台覆盖的整段 gname_jp 原样提交（不再二次拼接）
        self.assertNotIn("[中国翻訳]".encode("utf-8"), body)
        self.assertIn(b'name="tos"\r\n\r\non\r\n', body)
        # 未映射的未知文本框不再被自动填入默认值
        self.assertNotIn(b'name="some_unknown_field"', body)
        self.assertNotIn(b"do_not_copy_me", body)

    def test_publish_draft_only_when_disabled(self):
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={
                "category_label": "Manga",
                "language_label": "Chinese",
                "publish_after_upload": False,
            },
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "ok", result.message)
        self.assertIn("ulgid=99999", result.url)
        self.assertIn("草稿", result.message)
        self.assertFalse(any("act=publish" in path for path in _Handler.gets))

    def test_publish_auto_publishes_draft(self):
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={"category_label": "Manga", "language_label": "Chinese"},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(result.url, "https://e-hentai.org/g/abcdef0123456789/1")
        self.assertTrue(any("act=publish" in path for path in _Handler.gets))

    def test_check_dumps_mismatched_page(self):
        _Handler.page_html = "<html><body>这是一个新版页面，没有上传表单</body></html>"
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        result = publisher.check()
        self.assertFalse(result.ok)
        self.assertIn("ehentai-check-page", result.message)
        dumps = list((Path(self.tmp.name) / "out" / "debug").glob("ehentai-check-page*"))
        self.assertEqual(len(dumps), 1)
        self.assertIn("新版页面", dumps[0].read_text(encoding="utf-8"))

    def test_publish_dumps_mismatched_page(self):
        _Handler.page_html = "<html><body>没有表单的响应</body></html>"
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        with self.assertRaisesRegex(Exception, "ehentai-upload-page"):
            publisher.publish(_make_chapter(Path(self.tmp.name)))
        dumps = list((Path(self.tmp.name) / "out" / "debug").glob("ehentai-upload-page*"))
        self.assertEqual(len(dumps), 1)
        self.assertIn("没有表单", dumps[0].read_text(encoding="utf-8"))

    def test_check_detects_redirect_to_main_site(self):
        _Handler.redirect_url = "http://127.0.0.1:%d/home" % TestEhentaiPublisherMock.port
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        result = publisher.check()
        self.assertFalse(result.ok)
        self.assertIn("跳转", result.message)
        self.assertIn("/home", result.message)
        dumps = list((Path(self.tmp.name) / "out" / "debug").glob("ehentai-check-page*"))
        self.assertEqual(len(dumps), 1)

    def test_publish_detects_redirect_to_main_site(self):
        _Handler.redirect_url = "http://127.0.0.1:%d/home" % TestEhentaiPublisherMock.port
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
        )
        publisher = EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"))
        )
        with self.assertRaisesRegex(Exception, "跳转"):
            publisher.publish(_make_chapter(Path(self.tmp.name)))
        dumps = list((Path(self.tmp.name) / "out" / "debug").glob("ehentai-upload-page*"))
        self.assertEqual(len(dumps), 1)


class _UnpublishedHandler(_Handler):
    """复刻真实站点：act=publish 先回“仍是草稿”的管理页（异步入库没就绪），
    之后才真的发布。用来钉住“选了直接发布，结果还是草稿”这个回归。"""

    publish_calls = 0
    unpublished_rounds = 1
    publish_body = ""

    def do_GET(self):  # noqa: N802
        if "act=publish" not in self.path:
            super().do_GET()
            return
        cls = self.__class__
        cls.gets.append(self.path)
        cls.publish_calls += 1
        if cls.publish_body:
            body = cls.publish_body
        elif cls.publish_calls <= cls.unpublished_rounds:
            body = DRAFT_HTML  # 还是草稿：里面有 No (Unpublished)
        else:
            body = SUCCESS_HTML
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class TestEhentaiPublishReallyHappens(unittest.TestCase):
    """`publish_after_upload=true` 时必须真的把画廊发布出去，不能只是“请求发出去了”。"""

    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _UnpublishedHandler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls._orig = eh_mod.UPLOAD_PAGE_URL
        cls._orig_api = eh_mod.UPLOAD_API_URL
        eh_mod.UPLOAD_PAGE_URL = f"http://127.0.0.1:{cls.port}/upload"
        eh_mod.UPLOAD_API_URL = f"http://127.0.0.1:{cls.port}/api"

    @classmethod
    def tearDownClass(cls):
        eh_mod.UPLOAD_PAGE_URL = cls._orig
        eh_mod.UPLOAD_API_URL = cls._orig_api
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _UnpublishedHandler.posts = []
        _UnpublishedHandler.gets = []
        _UnpublishedHandler.publish_calls = 0
        _UnpublishedHandler.publish_body = ""
        _UnpublishedHandler.unpublished_rounds = 1
        _UnpublishedHandler.page_html = UPLOAD_HTML
        _UnpublishedHandler.redirect_url = ""
        # 模拟站点测试不访问外部 IP 服务，地区判定另有独立测试。
        lookup = mock.patch("manga_uploader.http_client.lookup_exit_ip", return_value=("192.0.2.1", "US"))
        lookup.start()
        self.addCleanup(lookup.stop)
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _publisher(self, **settings):
        cfg = PlatformConfig(
            name="ehentai",
            cookies={"ipb_member_id": "1", "ipb_pass_hash": "h"},
            settings={
                "category_label": "Manga",
                "language_label": "Chinese",
                "publish_after_upload": True,
                "publish_retry_wait": 0,
                **settings,
            },
        )
        return EhentaiPublisher(
            cfg, CommonConfig(output_dir=str(Path(self.tmp.name) / "out"), retries=0)
        )

    def test_unpublished_marker_is_not_treated_as_published(self):
        """回归：`Unpublished` 里含 `published`，旧判断把草稿当成了发布成功。"""
        self.assertFalse(eh_mod._gallery_is_published(DRAFT_HTML))
        self.assertFalse(eh_mod._gallery_is_published("<td>Not published yet</td>"))
        self.assertTrue(
            eh_mod._gallery_is_published(
                "<p>This gallery has been published, and images can therefore no longer be added</p>"
            )
        )

    def test_retry_until_site_really_publishes(self):
        publisher = self._publisher()
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "ok", result.message)
        self.assertEqual(_UnpublishedHandler.publish_calls, 2)  # 第一次仍是草稿 → 重试成功
        self.assertEqual(result.url, "https://e-hentai.org/g/abcdef0123456789/1")

    def test_fails_loudly_when_site_keeps_draft(self):
        _UnpublishedHandler.unpublished_rounds = 99
        publisher = self._publisher(publish_attempts=2)
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "failed", result.message)
        self.assertIn("没有把画廊转为已发布", result.message)
        self.assertIn("ulgid=99999", result.message)
        self.assertEqual(_UnpublishedHandler.publish_calls, 2)

    def test_uses_publish_link_from_manage_page(self):
        """管理页里给了站点自己的 Publish 地址时照抄，不自己拼参数。"""
        page = DRAFT_HTML.replace(
            "</body>",
            "<input id=\"publishbutton\" type=\"submit\" value=\"Publish Gallery\" "
            "onclick=\"document.location='http://127.0.0.1:%d/upload?ulgid=99999&amp;act=publish&amp;from=gallery'; return false\" />"
            "</body>" % self.port,
        )
        self.assertEqual(
            eh_mod._publish_url_from_page(page),
            f"http://127.0.0.1:{self.port}/upload?ulgid=99999&act=publish&from=gallery",
        )
        self.assertEqual(eh_mod._publish_url_from_page(DRAFT_HTML), "")

        _UnpublishedHandler.page_html = UPLOAD_HTML
        _UnpublishedHandler.publish_body = page.replace(
            "onclick", "onclick"  # 保持原样：仍回未发布页
        )
        publisher = self._publisher(publish_attempts=1)
        result = publisher.publish(_make_chapter(Path(self.tmp.name)))
        self.assertEqual(result.status, "failed", result.message)
        self.assertTrue(any("act=publish" in path for path in _UnpublishedHandler.gets))


if __name__ == "__main__":
    unittest.main()
