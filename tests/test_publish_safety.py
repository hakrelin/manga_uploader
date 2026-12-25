import io
import json
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch, Mock

import requests
from PIL import Image

from manga_uploader import remote_client as client, remote_scheduler as scheduler
from manga_uploader.history import Journal, diagnostics, inspect_chapters, previous, recent
from manga_uploader.http_client import HttpClient, HttpError
from manga_uploader.models import PublishResult
from manga_uploader.runner import Runner
from manga_uploader.webui import build_app
from manga_uploader.single import SinglePost, publish_single


class PublishSafety(unittest.TestCase):
    def test_scheduler_only_accepts_bearer_header(self):
        state = Mock(token="test-key")
        request = Mock(path="/api/jobs?token=test-key", headers={})
        self.assertFalse(scheduler.auth_ok(request, state))
        request.headers["Authorization"] = "Bearer wrong"
        self.assertFalse(scheduler.auth_ok(request, state))
        request.headers["Authorization"] = "Bearer test-key"
        self.assertTrue(scheduler.auth_ok(request, state))

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.src = self.root / "book"
        self.out = self.root / "out"
        for k in ("a", "b"):
            ch = self.src / k
            ch.mkdir(parents=True)
            Image.new("RGB", (10, 12), "red" if k == "a" else "blue").save(ch / "1.png")
            (ch / "manga.json").write_text(json.dumps(dict(title=k, description="desc")))
        self.config = dict(common=dict(output_dir=str(self.out), ai_api_key="private"),
                           platforms={n:dict(enabled=True, cookies=dict(cookie=n)) for n in ("bilibili","xiaoheihe")})
        self.runner = Runner(build_app(self.config))
        self.chapters = self.runner.load_chapters(str(self.src))

    def test_corrupt_replacement_does_not_change_other_chapters(self):
        from manga_uploader.web import _materialize_edits
        original = (self.src / "a" / "1.png").read_bytes()
        edits = {k: {"pages": [{"set":"1.png","upload":k}]} for k in ("a","b")}
        with self.assertRaisesRegex(ValueError, "原图未修改"):
            _materialize_edits(str(self.src), edits, {"a":(self.src/"b"/"1.png").read_bytes(), "b":b"broken"})
        self.assertEqual((self.src/"a"/"1.png").read_bytes(), original)

    def test_cancel_before_tick_not_executed(self):
        store = scheduler.JobStore(self.root)
        job = store.create(dict(platforms=["bilibili"], publish_at=time.time()-1))
        state = scheduler.SchedulerState.__new__(scheduler.SchedulerState)
        state.store = store
        stale = store.list()
        store.cancel(job["id"])
        with patch.object(store, "list", return_value=stale), patch.object(scheduler, "execute_job") as execute:
            state._tick()
            execute.assert_not_called()

    def test_ehentai_published_with_draft_id_is_not_draft(self):
        from manga_uploader.history import receipt
        r = PublishResult.ok("ehentai", self.chapters[0], "url", draft_ulgid="123")
        self.assertFalse(receipt(r)["draft"])

    def test_resume_before_submission_and_clear_after_submit(self):
        from manga_uploader.publishers.zaimanhua import ZaimanhuaPublisher
        app = build_app(dict(common=dict(output_dir=str(self.out)), platforms=dict(
            zaimanhua=dict(enabled=True,cookies=dict(token="test-token")))))
        Image.new("RGB",(12,15)).save(self.src / "a" / "2.png")
        def run():
            return Runner(app).run_publish(str(self.src), names=["zaimanhua"], only_chapters=["a"],
                                           prechecked=True, confirm=False)[0]
        with patch.object(ZaimanhuaPublisher,"_upload_page",side_effect=[
                "https://example.org/first",RuntimeError("中断"),"https://example.org/second",
                "https://example.org/new1","https://example.org/new2"]) as upload, \
                patch.object(ZaimanhuaPublisher,"_submit_chapter") as send:
            with self.assertLogs("manga_uploader.runner", level="ERROR"):
                self.assertEqual(run().status, "failed")
            send.assert_not_called()
            self.assertEqual(run().status, "ok")
            self.assertEqual(upload.call_count,3)
            self.assertEqual(send.call_args.args[0]["pageUrls"],["https://example.org/first","https://example.org/second"])
            self.assertEqual(recent(self.out)[0]["rows"][0]["reused"],1)
            self.assertEqual(run().status,"ok")
            self.assertEqual(upload.call_count,5)

    def test_resume_never_crosses_accounts_or_keeps_signed_urls(self):
        from manga_uploader.upload_progress import track, cached_upload
        from manga_uploader.models import PreparedPage
        ch = self.chapters[0]
        page = PreparedPage(ch.pages[0],ch.pages[0])
        cfg = self.runner.app.platforms["bilibili"]
        def run(url):
            with track(self.out,self.src,"bilibili",cfg,ch,"same",lambda *args:None):
                return cached_upload(page,"article",lambda:url)
        run("https://example.org/signed?token=secret")
        self.assertEqual(run("https://example.org/public"),"https://example.org/public")
        cfg.cookies["cookie"]="different"
        self.assertEqual(run("https://example.org/other"),"https://example.org/other")
        self.assertFalse(any("secret" in f.read_text() or "different" in f.read_text()
                             for f in (self.out/".upload-progress").glob("*.json")))

    def test_unknown_post_receipt_is_never_image_failure(self):
        from manga_uploader.upload_progress import before_submit, cached_upload
        from manga_uploader.models import PreparedPage
        ch = self.chapters[0]
        page = PreparedPage(ch.pages[0], ch.pages[0])
        j = Journal(self.out,self.src,[ch],["bilibili"],inspect_chapters([ch]))
        def lost():
            cached_upload(page, "article", lambda:"https://example.org/image")
            before_submit()
            return PublishResult.failed("bilibili",ch,"提交结果待核实")
        result = j.submit("bilibili",ch,lost,self.runner.app.platforms["bilibili"])
        self.assertEqual(result.status,"partial")
        row = recent(self.out)[0]["rows"][0]
        self.assertTrue(row["unconfirmed"])
        self.assertEqual(row["uploaded"],1)
        self.assertFalse(list((self.out/".upload-progress").glob("*.json")))

    def test_no_post_replay(self):
        for option in ({}, {"retry": False}):
            http = HttpClient(proxy_candidates=[("", "direct"),("http://localhost:7890", "proxy")])
            self.addCleanup(http.close)
            http.session.request = Mock(side_effect=requests.ReadTimeout())
            with self.assertRaisesRegex(HttpError, "待核实"):
                http.post("https://example.invalid", **option)
            self.assertEqual(http.session.request.call_count, 1)

    def test_schedule_client_upload(self):
        (self.src / "a" / "config.yaml").write_text("private")
        seen = []
        def upload(server, token, url, path):
            seen.append(path)
            with zipfile.ZipFile(path) as z:
                self.assertEqual(set(z.namelist()), {"manga/a/1.png","manga/a/manga.json"})
        with patch.object(client, "_json_request", return_value=dict(job=dict(id="id"), upload_url="x")) as req, \
                patch.object(client, "upload_file_raw", side_effect=upload):
            client.schedule_job(server="mock", token="", comic_dir=str(self.src),
                                config_payload=self.config, platforms=["bilibili"], chapters=["a"], publish_at=1)
        cfg = req.call_args_list[0].args[4]["config"]
        self.assertEqual(list(cfg["platforms"]), ["bilibili"])
        self.assertNotIn("private", json.dumps(cfg))
        self.assertFalse(seen[0].exists())

    def test_temp_cleanup_on_error(self):
        with patch.object(client,"_json_request",return_value=dict(job=dict(id="id"),upload_url="x")), \
                patch.object(client,"upload_file_raw",side_effect=RuntimeError) as upload:
            with self.assertRaises(RuntimeError):
                client.schedule_job(server="mock",token="",comic_dir=str(self.src),config_payload=self.config,
                                    platforms=["bilibili"],publish_at=1)
        self.assertFalse(upload.call_args.args[3].exists())

    def test_old_scheduler_cannot_replay_entire_job(self):
        with patch.object(client, "_json_request", return_value={"jobs":[]}) as request:
            with self.assertRaisesRegex(ValueError, "旧版"):
                client.retry_job("mock", "", "job")
            request.assert_called_once_with("mock", "", "GET", "/api/jobs", timeout=30)

    def test_scheduler_filters_and_recovers(self):
        store = scheduler.JobStore(self.root)
        job = store.create(dict(platforms=["bilibili"], config=self.config, publish_at=time.time()+60))
        jid = job["id"]
        self.assertNotIn("xiaoheihe", (store.job_dir(jid)/"config.json").read_text())
        store._mutate(jid,status="running",comic_dir=str(self.src))
        reopened = scheduler.JobStore(self.root)
        self.assertEqual(reopened.get(jid)["status"], "error")
        with self.assertRaises(ValueError):
            reopened.retry(jid)

    def test_only_failed_pairs(self):
        store = scheduler.JobStore(self.root)
        job = store.create(dict(platforms=["bilibili","xiaoheihe"],config=self.config,publish_at=time.time()+60))
        jid = job["id"]
        rows = [dict(platform=n,chapter=c,status=s) for n,c,s in [
            ("bilibili","a","ok"), ("bilibili","b","failed"), ("xiaoheihe","a","failed"), ("xiaoheihe","b","partial")]]
        store._mutate(jid,status="failed",comic_dir=str(self.src),result=scheduler.summarize_rows(rows))
        store.retry(jid)
        store._mutate(jid,status="running")
        def success(name, chapter):
            return PublishResult.ok(name,chapter,"https://example.org")
        with patch.object(scheduler,"_make_runner",return_value=self.runner), \
                patch.object(scheduler.logging,"getLogger",return_value=Mock(handlers=[])), \
                patch.object(scheduler.util,"setup_logging"), patch.object(self.runner,"accounts",return_value={}), \
                patch.object(self.runner,"require_ready"), patch.object(self.runner,"_publish_one",side_effect=success) as publish:
            scheduler.execute_job(store,jid)
        self.assertEqual({(c.args[0], c.args[1].key) for c in publish.call_args_list},
                         {("bilibili","b"),("xiaoheihe","a")})
        self.assertEqual(store.get(jid)["result"]["counts"]["ok"],3)
        self.assertEqual(store.get(jid)["result"]["counts"]["partial"],1)

    def test_parallel_history_and_duplicate(self):
        self.runner.app.common.parallel=True
        with patch.object(self.runner,"_publish_one",side_effect=lambda n,c: PublishResult.ok(n,c,"url")):
            self.runner.run_publish(str(self.src), names=["bilibili"], prechecked=True, confirm=False)
        jobs = recent(self.out)
        self.assertEqual(len(jobs[0]["rows"]),2)
        self.assertEqual(len(previous(jobs,self.chapters,["bilibili"],inspect_chapters(self.chapters))),2)

    def test_interruption_is_not_failure(self):
        j=Journal(self.out,self.src,self.chapters,["bilibili"],inspect_chapters(self.chapters))
        j.update("bilibili",self.chapters[0])
        self.assertEqual([r["status"] for r in recent(self.out)[0]["rows"]],["partial","pending"])
        j.update("bilibili",self.chapters[0],PublishResult.failed("bilibili",self.chapters[0],"提交结果待核实"))
        self.assertEqual(recent(self.out)[0]["rows"][0]["status"],"partial")

    def test_bad_image_blocks_all(self):
        (self.src/"b"/"1.png").write_bytes(b"x")
        with patch.object(self.runner,"_publish_one") as pub, self.assertRaises(ValueError):
            self.runner.run_publish(str(self.src),names=["bilibili"],confirm=False,prechecked=True)
        pub.assert_not_called()

    def test_single_record(self):
        with patch("manga_uploader.single.PLATFORM_CLASSES", {"xiaoheihe":Mock()}) as classes:
            pub=classes["xiaoheihe"].return_value
            pub.publish.return_value=PublishResult.ok("xiaoheihe", self.chapters[0], "url",draft=True)
            pub.publish.return_value.chapter="single"
            post=SinglePost(image=self.chapters[0].pages[0],title="t")
            publish_single(self.runner.app,post,["xiaoheihe"],workdir=self.root,record=True)
            self.assertTrue(recent(self.out)[0]["rows"][0]["draft"])
            with self.assertRaises(FileExistsError):
                publish_single(self.runner.app,post,["xiaoheihe"],workdir=self.root,record=True)
            pub.publish.assert_called_once()

    def test_safe_diagnostics(self):
        data=diagnostics("test",[dict(level="ERROR",msg="Cookie private")],
                         [dict(rows=[dict(status="failed",platform="tieba",message="private")])],["tieba"])
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(z.namelist(),["diagnostics.json"])
            self.assertNotIn(b"private",z.read("diagnostics.json"))
