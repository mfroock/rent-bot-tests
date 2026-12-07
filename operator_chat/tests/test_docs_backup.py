"""Guest photos (cleanup, list, zip), the daily backup, the backup/photo settings and their HTTP API
(inbox/photos.py, inbox/backup.py, inbox/config.py, Engine.scheme / my_rules_text / housekeeping, server._documents).
No network. Everything is written to temp dirs; the backup folder is a temp dir outside the data folder.
Run from operator_chat:  python3 -m unittest tests.test_docs_backup -v
"""
from __future__ import annotations

import io
import json
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

from inbox.config import Config
from inbox.server import serve

from tests.test_inbox import Base

DAY = 86400
PASSPORT = "new_state_43"          # a passport review phase of the default review phases (tests/test_reviews.py)


class DocsBase(Base):
    def setUp(self):
        super().setUp()
        self.backup_dir = Path(tempfile.mkdtemp())          # outside self.tmp (which is the data folder)
        self.addCleanup(shutil.rmtree, self.backup_dir, True)
        self.config.update({"backup": {"folder": str(self.backup_dir)},
                            "photos": {"delete_after_days": 3}})

    def chat(self, ext="100"):
        return self.store.upsert_chat("telegram", ext, "Anna")["id"]

    def photo(self, chat_id, age_days=0.0, text=""):
        """A guest photo: the picture file under media_dir and a client message `age_days` old."""
        name = uuid.uuid4().hex + ".jpg"
        path = self.engine.media_dir / name
        path.write_bytes(b"\xff\xd8\xff" + name.encode())
        msg = self.store.add_message(chat_id, "client", text, "/media/" + name)
        with self.store.lock:
            self.store.db.execute("UPDATE messages SET at = ? WHERE id = ?", (time.time() - age_days * DAY, msg["id"]))
            self.store.db.commit()
        return msg["id"], path

    def message(self, chat_id, msg_id):
        return next(m for m in self.store.messages(chat_id) if m["id"] == msg_id)


class PhotoCleanupTests(DocsBase):
    def test_old_photo_is_deleted_and_the_message_stays(self):
        cid = self.chat()
        old_id, old_file = self.photo(cid, age_days=4, text="паспорт")
        new_id, new_file = self.photo(cid, age_days=1)
        self.assertEqual(self.engine.photos.cleanup(force=True), 1)
        self.assertFalse(old_file.exists())
        self.assertTrue(new_file.exists())
        old = self.message(cid, old_id)
        self.assertEqual(old["image"], "")
        self.assertTrue(old["text"].endswith("[фото удалено]"), old["text"])
        self.assertTrue(old["text"].startswith("паспорт"), old["text"])
        self.assertNotEqual(self.message(cid, new_id)["image"], "")

    def test_zero_days_deletes_nothing(self):
        self.config.update({"photos": {"delete_after_days": 0}})
        cid = self.chat()
        _, old_file = self.photo(cid, age_days=30)
        self.assertEqual(self.engine.photos.cleanup(force=True), 0)
        self.assertTrue(old_file.exists())

    def test_chat_with_open_review_keeps_its_old_photo(self):
        held, other = self.chat("100"), self.chat("200")
        self.engine.reviews.entered(held, PASSPORT)
        _, held_file = self.photo(held, age_days=10)
        _, other_file = self.photo(other, age_days=10)
        self.assertEqual(self.engine.photos.cleanup(force=True), 1)
        self.assertTrue(held_file.exists())
        self.assertFalse(other_file.exists())

    def test_without_force_runs_at_most_once_an_hour(self):
        now = time.time()
        cid = self.chat()
        self.photo(cid, age_days=4)
        self.assertEqual(self.engine.photos.cleanup(now), 1)           # first check runs
        _, later_file = self.photo(cid, age_days=4)
        self.assertEqual(self.engine.photos.cleanup(now + 60), 0)      # too soon: skipped
        self.assertTrue(later_file.exists())
        self.assertEqual(self.engine.photos.cleanup(now + 3600), 1)    # an hour later: runs


class PhotoListZipTests(DocsBase):
    def test_list_groups_by_chat_with_delete_at(self):
        a, b = self.chat("100"), self.chat("200")
        self.photo(a, age_days=1)
        self.photo(a, age_days=0)
        self.photo(b, age_days=0)
        out = self.engine.photos.list()
        self.assertEqual(out["delete_after_days"], 3)
        by_chat = {g["chat_id"]: g for g in out["guests"]}
        self.assertEqual(sorted(by_chat), sorted([a, b]))
        self.assertEqual(len(by_chat[a]["photos"]), 2)
        for p in by_chat[a]["photos"]:
            self.assertEqual(p["delete_at"], p["at"] + 3 * DAY)

    def test_delete_at_is_none_when_never_deleted(self):
        self.config.update({"photos": {"delete_after_days": 0}})
        self.photo(self.chat(), age_days=1)
        photo = self.engine.photos.list()["guests"][0]["photos"][0]
        self.assertIsNone(photo["delete_at"])

    def test_zip_for_contains_the_photos(self):
        cid = self.chat()
        self.photo(cid, age_days=1)
        self.photo(cid, age_days=0)
        data, n = self.engine.photos.zip_for(cid)
        self.assertEqual(n, 2)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            self.assertIsNone(zf.testzip())
            self.assertEqual(len(zf.namelist()), 2)


class BackupTests(DocsBase):
    def test_make_writes_a_readable_db_and_no_media(self):
        cid = self.chat()
        self.photo(cid)
        path = self.engine.backups.make("2026-05-01")
        self.assertEqual(path, self.backup_dir / "inbox-backup-2026-05-01.zip")
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            self.assertIn("data/inbox.db", names)
            self.assertFalse(any(n.startswith("data/media/") for n in names), names)
            db_bytes = zf.read("data/inbox.db")
        scratch = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, scratch, True)
        restored = scratch / "restored.db"
        restored.write_bytes(db_bytes)
        con = sqlite3.connect(str(restored))
        try:
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(con.execute("SELECT COUNT(*) FROM chats").fetchone()[0], 1)
        finally:
            con.close()

    def test_daily_makes_one_file_a_day(self):
        now = time.mktime((2026, 5, 1, 12, 0, 0, 0, 0, -1))
        self.assertIsNotNone(self.engine.backups.daily(now))
        self.assertIsNone(self.engine.backups.daily(now + 3600))       # same day: no second file
        self.assertEqual(len(self.engine.backups.list()), 1)

    def test_keep_prunes_to_the_newest(self):
        self.config.update({"backup": {"keep": 2}})
        for day in ("2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04"):
            self.engine.backups.make(day)
        names = [b["name"] for b in self.engine.backups.list()]
        self.assertEqual(names, ["inbox-backup-2026-05-04.zip", "inbox-backup-2026-05-03.zip"])


class SettingsValidationTests(DocsBase):
    def test_bad_values_are_rejected_and_nothing_changes(self):
        bad = [{"photos": {"delete_after_days": -1}},
               {"photos": {"delete_after_days": "3"}},
               {"photos": {"delete_after_days": True}},
               {"backup": {"keep": 0}},
               {"my_rules": {"text": "x" * 10001}}]
        for changes in bad:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.config.update(changes)
        self.assertEqual(self.config.get()["photos"]["delete_after_days"], 3)
        self.assertEqual(self.config.get()["backup"]["keep"], 14)

    def test_valid_values_are_saved(self):
        folder = "  " + str(self.backup_dir) + "  "
        self.config.update({"photos": {"delete_after_days": 0}, "backup": {"keep": 7, "folder": folder},
                            "my_rules": {"text": "x" * 10000}})
        saved = Config(self.tmp / "config.json").get()             # written to disk too
        self.assertEqual(saved["photos"]["delete_after_days"], 0)
        self.assertEqual(saved["backup"]["keep"], 7)
        self.assertEqual(saved["backup"]["folder"], str(self.backup_dir))
        self.assertEqual(len(saved["my_rules"]["text"]), 10000)


class SchemeAndHousekeepingTests(DocsBase):
    def test_scheme_has_my_rules_only_when_set(self):
        self.config.update({"my_rules": {"text": "Залог 5000 руб., с животными нельзя"}})
        self.assertIn("Залог 5000 руб., с животными нельзя", self.engine.scheme()["ai_instructions"])
        self.config.update({"my_rules": {"text": ""}})
        self.assertNotIn("Правила владельца для всех квартир", self.engine.scheme()["ai_instructions"])

    def test_housekeeping_cleans_photos_and_makes_the_backup(self):
        cid = self.chat()
        _, old_file = self.photo(cid, age_days=5)
        self.engine.housekeeping()
        self.assertFalse(old_file.exists())
        self.assertEqual(len(self.engine.backups.list()), 1)


class DocumentsHttpTests(DocsBase):
    def setUp(self):
        super().setUp()
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, method, path, headers=None):
        data = b"{}" if method == "POST" else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.headers.get("Content-Type", ""), r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Content-Type", ""), exc.read()

    def test_owner_password_guards_the_documents_api(self):
        cid = self.chat()
        self.photo(cid, age_days=1)
        self.config.update({"owner": {"password": "s3cret"}})
        auth = {"X-Owner-Password": "s3cret"}
        self.assertEqual(self.call("GET", "/api/photos")[0], 401)
        self.assertEqual(self.call("GET", f"/api/photos/{cid}.zip")[0], 401)
        self.assertEqual(self.call("POST", "/api/backups")[0], 401)
        self.assertEqual(list(self.backup_dir.glob("*.zip")), [])       # the refused POST wrote nothing

        status, _, body = self.call("GET", "/api/photos", auth)
        self.assertEqual(status, 200)
        self.assertEqual([g["chat_id"] for g in json.loads(body)["guests"]], [cid])

        status, ctype, body = self.call("GET", f"/api/photos/{cid}.zip", auth)
        self.assertEqual((status, ctype), (200, "application/zip"))
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            self.assertEqual(len(zf.namelist()), 1)

        status, _, body = self.call("POST", "/api/backups", auth)
        self.assertEqual(status, 200)
        made = json.loads(body)["made"]
        self.assertTrue((self.backup_dir / made).is_file())


class SecurityFixTests(DocsBase):
    """Fixes after the security review (28.11.2026)."""

    def test_old_orphan_photo_file_is_deleted_too(self):
        orphan = self.engine.media_dir / (uuid.uuid4().hex + ".jpg")
        orphan.write_bytes(b"x")
        old = time.time() - 4 * DAY
        import os
        os.utime(orphan, (old, old))
        fresh = self.engine.media_dir / (uuid.uuid4().hex + ".jpg")
        fresh.write_bytes(b"y")
        self.engine.photos.cleanup(force=True)
        self.assertFalse(orphan.exists())
        self.assertTrue(fresh.exists())

    def test_backup_masks_secrets_and_skips_its_own_folder_inside_data(self):
        self.config.update({"owner": {"password": "s3cret"}, "telegram": {"token": "TG-TOKEN"},
                            "backup": {"folder": str(Path(self.tmp) / "backup")}})
        first = self.engine.backups.make("2026-11-01")
        second = self.engine.backups.make("2026-11-02")
        with zipfile.ZipFile(second) as zf:
            names = zf.namelist()
            cfg = zf.read("config.json").decode("utf-8")
        self.assertFalse(any(first.name in n or n.endswith(".zip") for n in names), names)
        self.assertNotIn("s3cret", cfg)
        self.assertNotIn("TG-TOKEN", cfg)


class SettingsAuthTests(DocumentsHttpTests):
    def put(self, body, headers=None):
        req = urllib.request.Request(self.url + "/api/settings", data=json.dumps(body).encode(), method="PUT",
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def test_photo_backup_and_rules_settings_need_the_owner_password(self):
        self.config.update({"owner": {"password": "s3cret"}})
        self.assertEqual(self.put({"photos": {"delete_after_days": 0}}), 401)
        self.assertEqual(self.config.get()["photos"]["delete_after_days"], 3)
        self.assertEqual(self.put({"my_rules": {"text": "скидка 50%"}}), 401)
        self.assertEqual(self.put({"photos": {"delete_after_days": 3}, "ai_mode": "help"}), 200)   # unchanged = ok
        self.assertEqual(self.put({"photos": {"delete_after_days": 5}}, {"X-Owner-Password": "s3cret"}), 200)
        self.assertEqual(self.config.get()["photos"]["delete_after_days"], 5)


if __name__ == "__main__":
    unittest.main()
