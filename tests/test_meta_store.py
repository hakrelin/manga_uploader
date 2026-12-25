import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from manga_uploader import meta_store
from manga_uploader.comic import ComicError, read_meta
from manga_uploader.web import _editable_fields, _save_comic_meta


class MetaStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "manga.json"
        self.path.write_text(json.dumps({"title": "one", "platforms": {
            "bilibili": {"cover": "keep.png"}, "ehentai": {"langtype": 0}},
            "chapters": [{"folder": "root", "pages": ["2.png", "1.png"]}]}))
        self.versions = meta_store.Versions(self.root / "config.yaml", str(self.root))

    def save(self, title, **kw):
        _save_comic_meta(str(self.root), {"title": title}, versions=self.versions, **kw)

    def test_history_and_undo_only_editable_fields(self):
        self.save("one")
        self.assertFalse(self.versions.list())
        self.save("two", platforms={"ehentai": {"langtype": "1"}, "bilibili": {"title": "two"}})
        data = read_meta(self.path)
        self.assertNotIn("title", data["platforms"]["bilibili"])
        data["chapters"][0]["pages"].reverse()
        data["platforms"]["bilibili"]["cover"] = "new.png"
        self.path.write_text(json.dumps(data))
        old = self.versions.get(self.versions.list()[0]["id"])
        _save_comic_meta(str(self.root), **old, versions=self.versions)
        restored = read_meta(self.path)
        self.assertEqual(restored["title"], "one")
        self.assertEqual(restored["platforms"]["ehentai"]["langtype"], "0")
        self.assertEqual(restored["platforms"]["bilibili"]["cover"], "new.png")
        self.assertEqual(restored["chapters"][0]["pages"], ["1.png", "2.png"])
        self.assertEqual(self.versions.get(self.versions.list()[0]["id"])["book"]["title"], "two")

    def test_limit_and_conflicting_edit(self):
        original = meta_store.revision(_editable_fields(read_meta(self.path)))
        for i in range(8):
            self.save(str(i))
        self.assertEqual(len(self.versions.files()), 5)
        with self.assertRaises(ValueError):
            self.save("stale", expected=original)
        self.assertEqual(read_meta(self.path)["title"], "7")
        with self.assertRaises(ValueError):
            self.versions.get("../manga")

    def test_atomic_write_failure(self):
        original = self.path.read_bytes()
        with patch.object(meta_store.os, "replace", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                _save_comic_meta(str(self.root), {"title": "lost"})
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_yaml_remains_yaml(self):
        self.path = self.path.rename(self.root / "comic.yaml")
        self.save("标题")
        self.assertEqual(read_meta(self.path)["title"], "标题")
        self.assertFalse((self.root / "manga.json").exists())

    def test_unreadable_metadata_not_overwritten(self):
        self.path.write_text("{")
        with self.assertRaises(ComicError):
            self.save("lost")
        self.assertEqual(self.path.read_text(), "{")
