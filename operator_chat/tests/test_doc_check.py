"""Passport / receipt check in the chat (inbox/doc_check.py): passport photo of an open review -> passport checker ->
result on the review, a note in the chat, auto-approve on a clean pass. The checker is faked (no models here); one
test runs recognize() over real HTTP against a small fake checker that parses the multipart upload."""
from __future__ import annotations

import base64
import cgi
import io
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

from inbox import doc_check as pc
from inbox.server import serve

from tests.test_reviews import PASSPORT, RECEIPT, OTHER, ReviewBase

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")

GOOD = {"status": "success", "error_code": None, "document_type": "passport_main", "detected_type": "INTPASSPORT_2011",
        "confidence": 1.0, "warnings": ["quality_warn:blur", "blur_detected"], "missing_fields": [],
        "data": {"full_name": "Иванов Иван Иванович", "last_name": "Иванов", "first_name": "Иван",
                 "middle_name": "Иванович", "birth_date": "01.01.1990", "series": "4510", "number": "123456",
                 "issue_date": "15.02.2010", "department_code": "770-001"},
        "processing_time_sec": 5.0}
NOT_MAIN = {"status": "failed", "error_code": "not_main_passport", "document_type": "passport_registration",
            "confidence": 0.9, "warnings": [], "missing_fields": [], "data": None, "processing_time_sec": 2.0}
INCOMPLETE = {**GOOD, "status": "failed", "error_code": "incomplete_fields", "missing_fields": ["series", "number"]}
SCREEN = {**GOOD, "warnings": ["screen_photo_suspected"]}


def receipt(amount, date=None, status="success", error=None, op="executed"):
    return {"status": status, "error_code": error, "processing_time_sec": 1.0,
            "data": None if status != "success" else {"amount": amount, "currency": "RUB", "bank_name": "Т-Банк",
                                                      "operation_date": date, "operation_status": op}}


class ReceiptVerdictTests(unittest.TestCase):
    NOW = __import__("datetime").datetime(2026, 11, 29, 12, 0)

    def test_cases(self):
        v = lambda r, due: pc.receipt_verdict(r, due, self.NOW)
        self.assertTrue(v(receipt(3000), 3000)[0])
        self.assertTrue(v(receipt(2999.5), 3000)[0])                      # rounding
        self.assertTrue(v(receipt(3000, "28.11.2026 18:05"), 2500)[0])
        self.assertFalse(v(receipt(2000), 3000)[0])
        self.assertFalse(v(receipt(3000), None)[0])                       # debt unknown: the owner
        self.assertIn("old receipt", v(receipt(3000, "01.11.2026 10:00"), 3000)[1])
        self.assertIn("future", v(receipt(3000, "05.12.2026"), 3000)[1])
        self.assertIn("not a payment receipt", v(receipt(0, status="failed", error="not_a_receipt"), 3000)[1])
        self.assertIn("rejected", v(receipt(3000, op="rejected"), 3000)[1])
        self.assertFalse(v({"status": "success", "data": {"amount": None}}, 3000)[0])


class FakeChecker:
    def __init__(self, *answers, error=None):
        self.answers, self.error, self.calls, self.kinds = list(answers), error, [], []

    def __call__(self, kind, path):
        self.calls.append(path)
        self.kinds.append(kind)
        if self.error:
            raise pc.CheckError(self.error)
        return self.answers[min(len(self.calls), len(self.answers)) - 1]


class CheckBase(ReviewBase):
    def setUp(self):
        super().setUp()
        self.config.update({"reviews": {"passport_check": True, "receipt_check": True, "auto_approve": True}})

    def tearDown(self):
        for t in list(self.engine.doc_check.threads):       # no check or step may outlive the temp folder
            t.join(10)
        self.engine.wait_idle()
        super().tearDown()

    def fake(self, *answers, error=None):
        f = FakeChecker(*answers, error=error)
        self.engine.doc_check.recognize = f
        return f

    def guest_photo(self, cid):
        """A real photo file in the media folder, as an incoming guest message would leave it."""
        url = self.engine.save_image("data:image/png;base64," + base64.b64encode(PNG).decode())
        return self.store.add_message(cid, "client", "", url)["id"], url

    def run_check(self, cid, force=False):
        started = self.engine.doc_check.after_turn(cid, force=force)
        for t in list(self.engine.doc_check.threads):
            t.join(10)
        self.engine.wait_idle()
        return started

    def notes(self, cid):
        return [m["text"] for m in self.store.messages(cid) if m["sender"] == "note"]


class VerdictTests(unittest.TestCase):
    def test_clean_pass(self):
        ok, text = pc.verdict(GOOD)
        self.assertTrue(ok)
        self.assertIn("passed", text)
        self.assertIn("blurry", text)              # shown, but blur alone does not stop it (all fields were read)

    def test_risky_warning_is_not_clean(self):
        for w in ("screen_photo_suspected", "printed_copy_suspected", "low_confidence", "field_mismatch:mrz",
                  "quality_reject:dark"):
            self.assertFalse(pc.verdict({**GOOD, "warnings": [w]})[0], w)

    def test_failures_in_words(self):
        self.assertIn("not the main page", pc.verdict(NOT_MAIN)[1])
        text = pc.verdict(INCOMPLETE)[1]
        self.assertIn("not passed", text)
        self.assertIn("series, number", text)
        self.assertFalse(pc.verdict({})[0])


class ChatCheckTests(CheckBase):
    def test_clean_passport_is_approved_by_itself(self):
        cid, item = self.open_review(PASSPORT)
        self.guest_photo(cid)
        f = self.fake(GOOD)
        self.assertTrue(self.run_check(cid))
        self.assertEqual(len(f.calls), 1)
        self.assertTrue(f.calls[0].is_file())
        self.assertNotEqual(self.state(cid), PASSPORT)              # the pass step was taken
        self.assertEqual(self.engine.reviews.list(), [])
        notes = "\n".join(self.notes(cid))
        self.assertIn("Passport check passed", notes)
        self.assertIn("Automatic check: passport approved", notes)
        self.assertNotIn("4510", notes)                             # no passport numbers in the chat

    def test_failed_check_waits_for_the_owner_with_the_result(self):
        cid, item = self.open_review(PASSPORT)
        self.guest_photo(cid)
        self.fake(INCOMPLETE)
        self.run_check(cid)
        self.assertEqual(self.state(cid), PASSPORT)
        [r] = self.engine.reviews.list()
        self.assertEqual(r["check"]["status"], "done")
        self.assertFalse(r["check"]["ok"])
        self.assertIn("series, number", r["check"]["text"])
        self.assertEqual(r["check"]["data"]["last_name"], "Иванов")   # the owner sees what was read
        self.assertIn("Waiting for your decision", self.notes(cid)[-1])
        out = self.engine.reviews.decide(r["id"], False)             # the owner still decides
        self.assertFalse(out["approved"])

    def test_screen_photo_is_not_approved(self):
        cid, _ = self.open_review(PASSPORT)
        self.guest_photo(cid)
        self.fake(SCREEN)
        self.run_check(cid)
        self.assertEqual(self.state(cid), PASSPORT)
        self.assertIn("photo of a screen", self.engine.reviews.list()[0]["check"]["text"])

    def test_auto_approve_off_shows_the_result_only(self):
        self.config.update({"reviews": {"auto_approve": False}})
        cid, _ = self.open_review(PASSPORT)
        self.guest_photo(cid)
        self.fake(GOOD)
        self.run_check(cid)
        self.assertEqual(self.state(cid), PASSPORT)
        [r] = self.engine.reviews.list()
        self.assertTrue(r["check"]["ok"])

    def test_check_off_calls_nothing(self):
        self.config.update({"reviews": {"passport_check": False}})
        cid, _ = self.open_review(PASSPORT)
        self.guest_photo(cid)
        f = self.fake(GOOD)
        self.assertFalse(self.run_check(cid))
        self.assertEqual(f.calls, [])

    def test_other_phases_are_not_checked(self):
        cid2 = self.chat_in(OTHER, ext="200")
        self.guest_photo(cid2)
        f = self.fake(GOOD)
        self.assertFalse(self.run_check(cid2))
        self.assertEqual(f.calls, [])

    def debt(self, cid, amount):
        self.engine._save_debt(cid, {"checked": "2026-11-29T10:00:00", "query": {"address": "x", "date": "y"},
                                     "result": {"ok": True, "debt": amount, "debt_text": f"{amount} ₽"}})

    def test_receipt_paying_the_debt_is_approved_by_itself(self):
        cid, _ = self.open_review(RECEIPT)
        self.debt(cid, 3000)
        self.guest_photo(cid)
        f = self.fake(receipt(3000))
        self.assertTrue(self.run_check(cid))
        self.assertEqual(f.kinds, ["receipt"])
        self.assertNotEqual(self.state(cid), RECEIPT)
        self.assertIn("Receipt check passed: 3 000 ₽", "\n".join(self.notes(cid)))

    def test_receipt_less_than_the_debt_waits_for_the_owner(self):
        cid, _ = self.open_review(RECEIPT)
        self.debt(cid, 5000)
        self.guest_photo(cid)
        self.fake(receipt(3000))
        self.run_check(cid)
        self.assertEqual(self.state(cid), RECEIPT)
        [r] = self.engine.reviews.list()
        self.assertIn("less than the debt 5 000", r["check"]["text"])
        self.assertEqual(r["check"]["data"]["amount"], 3000)

    def test_test_chat_debt_is_used_for_the_receipt(self):
        for debt, approved in ((3000, True), (5000, False)):
            cid = self.chat_in(RECEIPT, ext=f"test:telegram:d{debt}")
            self.engine.reviews.entered(cid, RECEIPT)
            self.assertEqual(self.engine.set_test_settings(cid, {"data": {"debt": debt}})["data"], {"debt": debt})
            self.guest_photo(cid)
            self.fake(receipt(3000))
            self.run_check(cid)
            self.assertEqual(self.state(cid) != RECEIPT, approved)
        self.assertIn("less than the debt 5 000", self.engine.reviews.list()[0]["check"]["text"])

    def test_real_chat_ignores_test_debt(self):
        cid, _ = self.open_review(RECEIPT)
        self.engine.set_context(cid, {"data": {"debt": 3000}})
        self.guest_photo(cid)
        self.fake(receipt(3000))
        self.run_check(cid)
        self.assertEqual(self.state(cid), RECEIPT)
        self.assertIn("debt is not known", self.engine.reviews.list()[0]["check"]["text"])

    def test_receipt_with_unknown_debt_waits_for_the_owner(self):
        cid, _ = self.open_review(RECEIPT)
        self.guest_photo(cid)
        self.fake(receipt(3000))
        self.run_check(cid)
        self.assertEqual(self.state(cid), RECEIPT)
        self.assertIn("debt is not known", self.engine.reviews.list()[0]["check"]["text"])

    def test_receipt_check_off(self):
        self.config.update({"reviews": {"receipt_check": False}})
        cid, _ = self.open_review(RECEIPT)
        self.guest_photo(cid)
        f = self.fake(receipt(3000))
        self.assertFalse(self.run_check(cid))
        self.assertEqual(f.calls, [])

    def test_no_photo_no_check_and_same_photo_once(self):
        cid, _ = self.open_review(PASSPORT)
        f = self.fake(INCOMPLETE)
        self.assertFalse(self.run_check(cid))                      # nothing sent yet
        self.guest_photo(cid)
        self.assertTrue(self.run_check(cid))
        self.assertFalse(self.run_check(cid))                      # the same photo is not read twice
        self.guest_photo(cid)                                      # a new photo: read again
        self.assertTrue(self.run_check(cid))
        self.assertEqual(len(f.calls), 2)

    def test_checker_down_leaves_it_to_the_owner_and_retries(self):
        cid, _ = self.open_review(PASSPORT)
        self.guest_photo(cid)
        self.fake(error="not answering")
        self.run_check(cid)
        [r] = self.engine.reviews.list()
        self.assertEqual(r["check"]["status"], "error")
        self.assertIn("Passport check not done", self.notes(cid)[-1])
        self.fake(GOOD)
        self.assertFalse(self.run_check(cid))                      # no retry on every guest message (no note spam)
        self.assertTrue(self.run_check(cid, force=True))           # the owner's "Check again"
        self.assertNotEqual(self.state(cid), PASSPORT)

    def test_owner_decided_meanwhile_result_is_dropped(self):
        cid, item = self.open_review(PASSPORT)
        self.guest_photo(cid)
        gate = threading.Event()

        def slow(kind, path):
            gate.wait(5)
            return GOOD
        self.engine.doc_check.recognize = slow
        self.assertTrue(self.engine.doc_check.after_turn(cid))
        self.engine.reviews.decide(item["id"], False)              # the owner was faster
        self.engine.wait_idle()
        gate.set()
        for t in self.engine.doc_check.threads:
            t.join(10)
        self.engine.wait_idle()
        self.assertFalse(any("Passport check passed" in n for n in self.notes(cid)))

    def test_older_photo_result_never_approves_over_a_newer_photo(self):
        cid, item = self.open_review(PASSPORT)
        self.guest_photo(cid)
        gate = threading.Event()
        answers = iter([GOOD, NOT_MAIN])

        def slow(kind, path):
            a = next(answers)
            if a is GOOD:
                gate.wait(5)                                       # photo A (clean) finishes last
            return a
        self.engine.doc_check.recognize = slow
        self.assertTrue(self.engine.doc_check.after_turn(cid))     # A
        self.guest_photo(cid)
        self.assertTrue(self.engine.doc_check.after_turn(cid))     # B (not a passport)
        self.engine.doc_check.threads[-1].join(10)
        gate.set()
        for t in list(self.engine.doc_check.threads):
            t.join(10)
        self.engine.wait_idle()
        self.assertEqual(self.state(cid), PASSPORT)                # A's pass did not approve
        self.assertIn("not the main page", self.engine.reviews.list()[0]["check"]["text"])

    def test_running_left_by_a_restart_is_checked_again(self):
        cid, item = self.open_review(PASSPORT)
        _, url = self.guest_photo(cid)
        self.engine.reviews.set_check(item["id"], {"photo": url, "status": "running", "at": 0})
        self.fake(INCOMPLETE)
        self.assertTrue(self.run_check(cid))
        self.assertEqual(self.engine.reviews.list()[0]["check"]["status"], "done")

    def test_guest_photo_through_the_engine_starts_the_check(self):
        """The real path: the chat enters the passport phase, the guest sends a photo, the worker checks it."""
        cid = self.chat_in(OTHER)
        self.engine.answer(cid, None, None, event="run_passport_reader")
        self.assertEqual(self.state(cid), PASSPORT)
        f = self.fake(INCOMPLETE)
        chat = self.store.chat(cid)
        self.engine.incoming(chat["channel"], chat["external_id"], "Anna", "",
                             "data:image/png;base64," + base64.b64encode(PNG).decode())
        self.engine.wait_idle()
        for t in list(self.engine.doc_check.threads):
            t.join(10)
        self.engine.wait_idle()
        self.assertEqual(self.state(cid), PASSPORT)                # the bot keeps the chat in the passport phase
        self.assertEqual(len(f.calls), 1)
        self.assertEqual(self.engine.reviews.list()[0]["check"]["status"], "done")
        self.assertIn("some fields could not be read", self.notes(cid)[-1])
        after_photo = self.store.messages(cid)[-3:]
        self.assertFalse([m for m in after_photo if m["sender"] in ("bot", "ai")])   # no "sorry, I did not understand"
        self.assertTrue(any("sent to the automatic check" in n for n in self.notes(cid)))

    def test_photo_outside_a_passport_review_still_gets_the_fallback(self):
        self.config.update({"reviews": {"passport_check": False}})
        cid = self.chat_in(OTHER)
        self.engine.answer(cid, None, None, event="run_passport_reader")
        chat = self.store.chat(cid)
        self.engine.incoming(chat["channel"], chat["external_id"], "Anna", "",
                             "data:image/png;base64," + base64.b64encode(PNG).decode())
        self.engine.wait_idle()
        self.assertEqual(self.store.messages(cid)[-1]["sender"], "bot")


class ConfigTests(CheckBase):
    def test_defaults_and_validation(self):
        r = self.config.get()["reviews"]
        self.assertIs(r["passport_check"], True)
        self.assertIs(r["auto_approve"], True)
        with self.assertRaises(ValueError):
            self.config.update({"reviews": {"auto_approve": "yes"}})


class HttpTests(CheckBase):
    def setUp(self):
        super().setUp()
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def post(self, path, body=None):
        req = urllib.request.Request(self.url + path, data=json.dumps(body or {}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_check_again_and_result_in_list(self):
        self.config.update({"reviews": {"auto_approve": False}})
        cid, item = self.open_review(PASSPORT)
        self.guest_photo(cid)
        self.fake(GOOD)
        status, out = self.post(f"/api/reviews/{item['id']}/check")
        self.assertEqual((status, out), (200, {"started": True}))
        for t in list(self.engine.doc_check.threads):
            t.join(10)
        with urllib.request.urlopen(self.url + "/api/reviews", timeout=10) as r:
            [rev] = json.loads(r.read())["reviews"]
        self.assertEqual(rev["check"]["status"], "done")
        self.assertEqual(rev["check"]["data"]["series"], "4510")

    def test_check_again_unknown_review(self):
        self.assertEqual(self.post("/api/reviews/0123456789ab/check")[0], 404)


class FakeService(BaseHTTPRequestHandler):
    """The checker's recognize endpoint: parses the multipart upload like FastAPI would."""
    got = []

    def do_POST(self):
        ctype, pdict = cgi.parse_header(self.headers["Content-Type"])
        pdict["boundary"] = pdict["boundary"].encode()
        pdict["CONTENT-LENGTH"] = int(self.headers["Content-Length"])
        form = cgi.parse_multipart(io.BytesIO(self.rfile.read(pdict["CONTENT-LENGTH"])), pdict)
        FakeService.got.append((self.path, ctype, form["file"][0]))
        if form["file"][0] != PNG:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"detail": "bad upload"}')
            return
        body = json.dumps(GOOD).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class RecognizeHttpTests(CheckBase):
    def test_multipart_upload_and_errors(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeService)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            path = self.engine.photos._file(self.engine.save_image("data:image/png;base64," + base64.b64encode(PNG).decode()))
            pc.SERVICES["passport"]["url"] = f"http://127.0.0.1:{srv.server_address[1]}"
            out = pc.recognize("passport", path, timeout=10)
            self.assertEqual(out["status"], "success")
            self.assertEqual(FakeService.got[-1][:2], ("/api/v1/passport/recognize", "multipart/form-data"))
        finally:
            srv.shutdown()
            srv.server_close()
        with self.assertRaises(pc.CheckError) as cm:              # nothing listens there now
            pc.recognize("passport", path, timeout=3)
        self.assertIn("not answering", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
