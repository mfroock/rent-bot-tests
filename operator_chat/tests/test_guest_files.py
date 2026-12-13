"""Every photo and file of a guest goes to the Review window; the codes only when the guest is on site.
Run from the operator_chat folder:  python -m unittest tests.test_guest_files"""
import threading
import time
import unittest
import urllib.request
from unittest import mock

from inbox import connectors
from inbox.avito import AvitoPoller
from inbox.connectors import TelegramPoller, data_url
from inbox.server import serve

from tests.test_reviews import PASSPORT, ReviewBase

PNG = data_url(b"\x89PNG\r\n\x1a\n" + b"0" * 20, "image/png")
PDF = {"name": "чек.pdf", "data": b"%PDF-1.4 test"}


class FileReviews(ReviewBase):
    def send(self, cid=None, text="", image=None, file=None, ext="100"):
        m = self.engine.incoming("telegram", ext, "Anna", text, image, file=file)
        self.engine.wait_idle()
        return m

    def files(self):
        return [r for r in self.engine.reviews.list() if r["kind"] == "file"]

    def test_a_photo_outside_review_phases_is_listed_until_done(self):
        self.chat_in("free_time")
        self.send(text="вид из окна", image=PNG)
        r, = self.files()
        self.assertEqual((len(r["photos"]), r["photos"][0]["name"]), (1, ""))
        for _ in range(100):                       # written by the chat's thread just after the last message is answered
            if "review" in self.kinds():
                break
            time.sleep(0.02)
        self.assertIn("review", self.kinds())
        before = self.state(r["chat_id"])
        self.engine.reviews.decide(r["id"], True)
        self.assertEqual(self.files(), [])
        self.assertEqual(self.state(r["chat_id"]), before)                 # the scenario does not move

    def test_files_of_one_chat_are_together_and_a_new_one_makes_old_done_invalid(self):
        self.chat_in("free_time")
        self.send(file={"name": "a.docx", "data": b"x"})
        old = self.files()[0]["id"]
        self.send(file={"name": "voice.ogg", "data": None})
        r, = self.files()
        self.assertEqual([p["name"] for p in r["photos"]], ["voice.ogg", "a.docx"])
        self.assertEqual(r["photos"][0]["url"], "")                        # could not be downloaded, still shown
        with self.assertRaises(KeyError):
            self.engine.reviews.decide(old, True)

    def test_manager_and_manual_chats_too(self):
        cid = self.chat_in("free_time")
        self.store.update_chat(cid, mode="manager")
        self.send(image=PNG)
        self.assertEqual(len(self.files()), 1)

    def test_a_passport_photo_is_shown_once_and_auto_approval_leaves_it_to_look_at(self):
        cid = self.chat_in(PASSPORT)
        self.engine.doc_check.recognize = mock.Mock(side_effect=RuntimeError("off"))
        m = self.send(image=PNG)
        self.engine.reviews.entered(cid, PASSPORT, m["id"])
        listed = self.engine.reviews.list()
        self.assertEqual([r["kind"] for r in listed], ["passport"])
        self.engine.reviews.decide(listed[0]["id"], True, by="auto_check")
        self.engine.wait_idle()
        r, = self.files()
        self.assertIn("automatic check", r["info"])

    def test_the_owners_decision_is_enough(self):
        cid = self.chat_in(PASSPORT)
        self.engine.doc_check.recognize = mock.Mock(side_effect=RuntimeError("off"))
        m = self.send(image=PNG)
        item = self.engine.reviews.entered(cid, PASSPORT, m["id"])
        self.engine.reviews.decide(item["id"], True)
        self.engine.wait_idle()
        self.assertEqual(self.files(), [])

    def test_a_pdf_receipt_works_like_a_photo(self):
        self.config.update({"reviews": {"receipt_check": True}})
        cid = self.chat_in("new_state_6")
        asked = []
        self.engine.doc_check.recognize = lambda kind, path: asked.append((kind, path.suffix)) or {"status": "error"}
        self.send(file=PDF)
        self.assertEqual(self.state(cid), "new_state_51")
        for t in self.engine.doc_check.threads:
            t.join(5)
        self.assertEqual(asked, [("receipt", ".pdf")])
        r, = self.engine.reviews.list()
        self.assertEqual((r["kind"], r["photos"][0]["name"]), ("receipt", "чек.pdf"))

    def test_files_are_only_downloaded_and_are_deleted_with_the_photos(self):
        self.chat_in("free_time")
        m = self.send(file={"name": "../../evil.html", "data": b"<script>1</script>"})
        self.assertRegex(m["file"], r"^/media/[0-9a-f]{32}\.bin$")
        srv = serve(self.engine, "127.0.0.1", 0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}{m['file']}") as res:
            self.assertEqual(res.headers["Content-Type"], "application/octet-stream")
            self.assertTrue(res.headers["Content-Disposition"].startswith("attachment"))
        self.assertEqual(self.engine.photos.list()["guests"][0]["photos"][0]["url"], m["file"])
        self.assertEqual(self.engine.photos.cleanup(m["at"] + 30 * 86400, force=True), 1)
        self.assertFalse((self.engine.media_dir / m["file"][7:]).exists())
        self.assertEqual(self.engine.reviews.list(), [])

    def test_telegram_documents(self):
        got = []
        poller = TelegramPoller(self.config, mock.Mock(incoming=lambda *a, **k: got.append((a, k))))
        poller.token = "t"
        with mock.patch.object(connectors, "_json_request", return_value={"result": {"file_path": "x"}}), \
                mock.patch.object(connectors, "_download", return_value=b"raw"):
            for doc in ({"file_id": "1", "file_name": "чек.pdf", "mime_type": "application/pdf"},
                        {"file_id": "1", "file_name": "p.jpg", "mime_type": "image/jpeg"},
                        {"file_id": "1", "file_name": "big.zip", "file_size": 10 ** 9}):
                poller._handle({"chat": {"id": 5, "type": "private"}, "from": {"first_name": "A"}, "document": doc})
        self.assertEqual(got[0][1]["file"], {"name": "чек.pdf", "data": b"raw"})
        self.assertTrue(got[1][0][4].startswith("data:image/jpeg"))
        self.assertIsNone(got[1][1]["file"])
        self.assertEqual(got[2][1]["file"], {"name": "big.zip", "data": None})

    def test_avito_files_are_named(self):
        self.assertEqual(AvitoPoller.missing_file({"type": "voice"}, "[voice]", None), {"name": "voice", "data": None})
        self.assertIsNone(AvitoPoller.missing_file({"type": "text"}, "hi", None))
        self.assertIsNone(AvitoPoller.missing_file({"type": "image"}, "", PNG))


class CodesForTheAI(ReviewBase):
    def test_secrets_need_passport_and_arrival(self):
        allowed = self.engine.secrets_allowed
        self.assertFalse(allowed({"state": "v11_wait_onsite", "facts": {"passport_present": True}}))
        self.assertFalse(allowed({"state": "new_state_5", "facts": {"arrival_confirmed": True}}))
        self.assertTrue(allowed({"state": "new_state_18", "facts": {"passport_present": True, "arrival_confirmed": True}}))
        self.assertTrue(allowed({"state": "v11_wait_onsite", "facts": {"passport_present": True}}, "guest_on_site"))

    def test_a_reply_with_codes_is_stopped(self):
        scheme = self.engine.load_base_scheme()
        stop = self.engine._codes_too_early
        data = {"codes": "Ключница  4821"}
        self.assertTrue(stop(scheme, {"facts": {}}, data, ["Вот: ключница 4821"]))
        self.assertFalse(stop(scheme, {"facts": {"arrival_confirmed": True}}, data, ["Вот: ключница 4821"]))
        self.assertFalse(stop(scheme, {"facts": {}}, data, ["Пришлите паспорт"]))
        self.assertFalse(stop(scheme, {"facts": {}}, {"codes": ""}, ["Пришлите паспорт"]))


if __name__ == "__main__":
    unittest.main()
