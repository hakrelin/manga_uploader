import tempfile
import unittest
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import requests

from manga_uploader.config import CommonConfig, load_config
from manga_uploader.http_client import HttpClient, HttpError, resolve_proxy_candidates
from manga_uploader.remote_client import selected_config
from manga_uploader.runner import Runner
from manga_uploader.webui import build_app, save_config


class NetworkModeTests(unittest.TestCase):
    def test_only_proxy_receives_query_and_submission(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append((self.command, self.path))
                self.send_response(200)
                self.end_headers()

            do_POST = do_GET

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as proxy:
            thread = threading.Thread(target=proxy.serve_forever, daemon=True)
            thread.start()
            cfg = {"network_mode": "proxy", "proxy_url": f"127.0.0.1:{proxy.server_port}"}
            http = HttpClient(proxy_candidates=resolve_proxy_candidates(cfg), timeout=2, retries=0)
            try:
                url = "http://platform.invalid/upload"
                http.get(url)
                http.post(url)
                self.assertEqual(received, [("GET", url), ("POST", url)])
            finally:
                http.close()
                proxy.shutdown()
                thread.join()

    def test_proxy_only_all_platforms(self):
        app = build_app({"common": {"network_mode": "proxy", "proxy_url": "127.0.0.1:1234"}})
        for key in ("bilibili", "tieba", "xiaoheihe", "zaimanhua", "ehentai"):
            pub = Runner(app).make_publisher(key)
            self.addCleanup(pub.http.close)
            self.assertEqual(pub.http.active_proxy, "http://127.0.0.1:1234")
            self.assertFalse(pub.http._switch_route(OSError()))

    def test_no_direct_retry(self):
        with patch("manga_uploader.http_client.detect_system_proxy", return_value="http://localhost:7890"):
            routes = resolve_proxy_candidates({"network_mode": "proxy"})
        http = HttpClient(proxy_candidates=routes, retries=0)
        self.addCleanup(http.close)
        with patch.object(http.session, "request", side_effect=requests.ConnectionError()) as req:
            with self.assertRaises(HttpError):
                http.get("https://example.invalid/")
            self.assertEqual(req.call_count, 1)
            self.assertEqual(http.session.proxies["https"], "http://localhost:7890")

    def test_missing_proxy(self):
        with patch("manga_uploader.http_client.detect_system_proxy", return_value=""):
            with self.assertRaisesRegex(ValueError, "未找到代理"):
                resolve_proxy_candidates({"network_mode": "proxy"})
            self.assertEqual(resolve_proxy_candidates({"network_mode": "prefer_proxy"})[0][0], "")
            with self.assertRaises(ValueError):
                resolve_proxy_candidates({"network_mode": "proxy", "proxy_url": "127.0.0.1:bad"})

    def test_platform_override(self):
        common = CommonConfig(network_mode="proxy", proxy_url="localhost:1234")
        settings = {"proxy_url": "localhost:4321"}
        self.assertEqual(resolve_proxy_candidates(settings, common)[0][0], "http://localhost:1234")
        settings["network_mode"] = "prefer_proxy"
        self.assertEqual([p for p, _ in resolve_proxy_candidates(settings, common)],
                         ["http://localhost:4321", ""])
        settings["network_mode"] = "tun"
        with patch("manga_uploader.http_client.detect_system_proxy", side_effect=AssertionError):
            self.assertEqual(resolve_proxy_candidates(settings, common), [("", "系统路由（TUN）")])

    def test_local_only(self):
        data = {"common": {"network_mode": "proxy", "proxy_url": "localhost:1234"},
                "platforms": {"tieba": {"settings": {"network_mode": "tun", "forum": "test",
                                                     "proxy_url": "localhost:2222"}}}}
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "config.yaml"
            save_config(path, data)
            cfg = load_config(path)
            self.assertEqual(cfg.common.network_mode, "proxy")
            self.assertEqual(cfg.platforms["tieba"].settings["network_mode"], "tun")
        remote = selected_config(data, ["tieba"])
        self.assertEqual(remote["platforms"]["tieba"]["settings"], {"forum": "test"})
        self.assertNotIn("network_mode", remote["common"])
        self.assertIn("proxy_url", data["platforms"]["tieba"]["settings"])
