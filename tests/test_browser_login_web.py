"""Web 端「浏览器登录」接口测试（把抓 Cookie 的那步替换成假函数，不真开浏览器）。"""

import json
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from pathlib import Path

from manga_uploader import browser_login, web
from manga_uploader.models import CheckResult


class TestBrowserLoginApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "config.yaml"
        self.cfg.write_text(
            "common:\n"
            "  output_dir: output\n"
            "platforms:\n"
            "  zaimanhua:\n"
            "    enabled: true\n"
            "    cookies:\n"
            "      token: old-expired-token\n"
            "    settings: {}\n",
            encoding="utf-8",
        )
        self.original = browser_login.grab_cookies
        self.state = web.ServerState(config_path=str(self.cfg))
        self.server = web.MangaServer(("127.0.0.1", 0), self.state)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        browser_login.grab_cookies = self.original  # type: ignore[assignment]
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    # -- 工具 --

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(self.base + path, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": self.server.csrf_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _wait_status(self, want: tuple[str, ...], timeout: float = 8.0) -> dict:
        deadline = time.time() + timeout
        state = {}
        while time.time() < deadline:
            state = self._get("/api/browser-login/status")["state"]
            if state.get("status") in want:
                return state
            time.sleep(0.1)
        self.fail(f"等不到状态 {want}，最后是 {state}")

    # -- 用例 --

    def test_review_before_confirm_and_changed_page(self):
        from PIL import Image
        root = Path(self.tmp.name)
        book = root / "book"
        book.mkdir()
        page = book / "1.jpg"
        Image.new("RGB",(30,40)).save(page)
        body = dict(dir=str(book),platforms=["bilibili"],config=dict(
            common=dict(output_dir=str(root/"out"),max_width=20),
            platforms=dict(bilibili=dict(enabled=True))))
        with mock.patch.object(web.Runner,"check",return_value=[CheckResult("bilibili",True,"登录通过")]), \
                mock.patch.object(web.Runner,"accounts",return_value={"bilibili":"tester"}), \
                mock.patch.object(web.Runner,"run_publish") as publish:
            report = self._post("/api/preflight",body)
            self.assertEqual(report["stats"]["pages"],1)
            self.assertEqual(report["stats"]["resize"],1)
            self.assertEqual(report["stats"]["longest"],40)
            self.assertEqual(report["stats"]["formats"],["JPEG"])
            self.assertEqual(report["accounts"]["bilibili"],"tester")
            self.assertTrue(report["issues"])
            Image.new("RGB",(30,40),"blue").save(page)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._post("/api/publish",dict(body,marker=report["marker"]))
            with ctx.exception as response:
                self.assertIn("变化",json.load(response)["error"])
            publish.assert_not_called()
            self.assertFalse(self.state.running)

    def test_local_retry_and_duplicate_guard(self):
        from PIL import Image
        from manga_uploader.models import PublishResult
        from manga_uploader.history import recent
        root = Path(self.tmp.name)
        output = root / "results"
        book = root / "book"
        book.mkdir()
        Image.new("RGB", (10,10)).save(book / "1.png")
        (book / "manga.json").write_text('{"title":"T","description":"D"}')
        body = {"dir": str(book), "config": {"common":{"output_dir":str(output)},
                "platforms": {"bilibili":{"enabled":True}}}}
        def wait_done():
            deadline = time.monotonic() + 5
            while self.state.running and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertFalse(self.state.running)

        with mock.patch.object(web.Runner, "check", return_value=[CheckResult("bilibili",True,"ok")]), \
                mock.patch.object(web.Runner, "_publish_one", side_effect=[
                    PublishResult("bilibili","root","T","failed"),
                    PublishResult("bilibili","root","T","ok","https://example.org")
                ]) as publish:
            self._post("/api/publish", body)
            wait_done()
            retry = dict(body, retry_id=recent(output)[0]["id"], chapters=["root"])
            self._post("/api/publish", retry)
            wait_done()
            for request in (body, retry):
                with self.assertRaises(urllib.error.HTTPError) as error:
                    self._post("/api/publish", request)
                self.assertEqual(error.exception.code,409)
                with error.exception as response:
                    result = json.load(response)
                self.assertEqual(result["duplicate"], request is body)
                self.assertFalse(self.state.running)
            self.assertEqual(publish.call_count,2)

    def test_preflight_blocks_whole_batch_before_edits(self):
        config = {"platforms": {
            "tieba": {"enabled": True, "cookies": {"BDUSS": "test"}},
            "xiaoheihe": {"enabled": True, "cookies": {}},
            "bilibili": {"enabled": False},
        }}
        with mock.patch.object(web.Runner, "check", return_value=[
            CheckResult("tieba", True, "正常"), CheckResult("xiaoheihe", False, "缺少 Cookie")
        ]) as check, mock.patch.object(web, "_materialize_edits") as edit, \
                mock.patch.object(web.Runner, "run_publish") as publish:
            with self.assertRaises(urllib.error.HTTPError) as error:
                self._post("/api/publish", {"dir": self.tmp.name, "config": config})
            self.assertEqual(error.exception.code, 409)
            self.assertEqual(json.load(error.exception)["preflight"],
                             [{"platform": "xiaoheihe", "message": "缺少 Cookie"}])
            check.assert_called_once_with(["tieba", "xiaoheihe"])
            edit.assert_not_called()
            publish.assert_not_called()
            self.assertFalse(self.state.running)

    def test_schedule_blocks_before_upload(self):
        with mock.patch.object(web, "validate_schedule_content", return_value=[]), \
                mock.patch.object(web.Runner, "check", return_value=[
                    CheckResult("xiaoheihe", False, "请重新登录")
                ]) as check, mock.patch.object(web, "schedule_job") as schedule:
            with self.assertRaises(urllib.error.HTTPError) as error:
                self._post("/api/remote-schedule", {
                    "server": "https://example.org", "token": "test", "dir": self.tmp.name,
                    "config": {"platforms": {"xiaoheihe": {"enabled": False}}},
                    "platforms": ["xiaoheihe"], "publish_at": time.time() + 3600,
                })
            self.assertEqual(error.exception.code, 409)
            check.assert_called_once_with(["xiaoheihe"])
            schedule.assert_not_called()

    def test_single_heybox_cookie_override_is_request_local(self):
        import requests
        from manga_uploader.publishers.xiaoheihe import XiaoheihePublisher

        original = "platforms:\n  xiaoheihe:\n    cookies:\n      cookie: 'heybox_id=11; pkey=old'\n      heybox_id: '99'\n"
        self.cfg.write_text(original, encoding="utf-8")
        with requests.Session() as session, mock.patch(
            "manga_uploader.single.publish_single", return_value=[]
        ) as publish, mock.patch.object(XiaoheihePublisher, "check", autospec=True,
                                      return_value=CheckResult("xiaoheihe", True, "ok")) as check:
            session.trust_env = False
            for cookie, uid in [("heybox_id=22; pkey=new", "22"), ("", "11")]:
                response = session.post(
                    self.base + "/api/single",
                    headers={"X-CSRF-Token": self.server.csrf_token},
                    data={"payload": json.dumps({"platforms": ["xiaoheihe"], "heybox_cookie": cookie})},
                    files={"image": ("sample.jpg", b"test")}, timeout=5,
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(check.call_args.args[0]._user_id_from_cookie(), uid)
                app = publish.call_args.args[0]
                pub = XiaoheihePublisher(app.platforms["xiaoheihe"], app.common)
                self.addCleanup(pub.http.close)
                self.assertEqual(pub._user_id_from_cookie(), uid)
                self.assertEqual(pub.http.session.headers["Cookie"], cookie or "heybox_id=11; pkey=old")
                self.assertNotIn("pkey", response.text)
            check.return_value = CheckResult("xiaoheihe", False, "请重新登录")
            response = session.post(
                self.base + "/api/single", headers={"X-CSRF-Token": self.server.csrf_token},
                data={"payload": json.dumps({"platforms": ["xiaoheihe"]})},
                files={"image": ("sample.jpg", b"test")}, timeout=5,
            )
            self.assertEqual(response.status_code, 409)
            self.assertEqual(publish.call_count, 2)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), original)

    def test_cards_flag_browser_login(self):
        cards = {c["key"]: c for c in self._get("/api/state")["cards"]}
        for key in ("bilibili", "tieba", "ehentai", "zaimanhua", "xiaoheihe"):
            self.assertTrue(cards[key].get("browser_login"), key)
            self.assertTrue(cards[key].get("browser_login_url"), key)

    def test_start_saves_cookies_into_config(self):
        def fake(platform, **_kwargs):
            self.assertEqual(platform, "zaimanhua")
            return {"token": "fresh-token", "clientId": "c-1"}

        browser_login.grab_cookies = fake  # type: ignore[assignment]
        started = self._post("/api/browser-login/start", {"platform": "zaimanhua"})
        self.assertTrue(started["ok"])
        self.assertIn("zaimanhua", started["url"])
        state = self._wait_status(("ok",))
        self.assertTrue(state["saved"])
        self.assertEqual(state["cookies"]["token"], "fresh-token")
        text = self.cfg.read_text(encoding="utf-8")
        self.assertIn("fresh-token", text)
        self.assertNotIn("old-expired-token", text)
        # 其它平台不会被动到
        self.assertIn("platforms:", text)

    def test_start_rejects_unsupported_platform(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("/api/browser-login/start", {"platform": "nope"})
        self.assertEqual(ctx.exception.code, 400)

    def test_worker_error_is_exposed(self):
        def boom(platform, **_kwargs):
            raise browser_login.BrowserLoginError("没找到 Chrome / Edge 浏览器")

        browser_login.grab_cookies = boom  # type: ignore[assignment]
        self._post("/api/browser-login/start", {"platform": "zaimanhua"})
        state = self._wait_status(("error",))
        self.assertIn("没找到", state["message"])

    def test_stop_cancels_waiting(self):
        def wait_forever(platform, *, should_stop=None, **_kwargs):
            for _ in range(200):
                if should_stop and should_stop():
                    raise browser_login.BrowserLoginCancelled("已取消浏览器登录")
                time.sleep(0.05)
            raise AssertionError("没有被取消")

        browser_login.grab_cookies = wait_forever  # type: ignore[assignment]
        self._post("/api/browser-login/start", {"platform": "tieba"})
        self._wait_status(("waiting", "starting"))
        self.assertTrue(self._post("/api/browser-login/stop", {})["ok"])
        state = self._wait_status(("cancelled",))
        self.assertIn("取消", state["message"])

    def test_second_start_is_rejected_while_running(self):
        def slow(platform, *, on_status=None, **_kwargs):
            if on_status:
                on_status("等待登录…")
            time.sleep(1.0)
            return {"BDUSS": "x"}

        browser_login.grab_cookies = slow  # type: ignore[assignment]
        self._post("/api/browser-login/start", {"platform": "tieba"})
        second = self._post("/api/browser-login/start", {"platform": "zaimanhua"})
        self.assertFalse(second["ok"])
        self.assertIn("已经有一个", second["error"])


if __name__ == "__main__":
    unittest.main()
