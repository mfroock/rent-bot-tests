"""Owner reviews: passport / receipt photos the owner approves or declines (inbox/reviews.py, engine, config, HTTP).
No network, Qwen is off (ai_mode "off")."""
from __future__ import annotations

import json
import unittest
import threading
import urllib.error
import urllib.request

from inbox import reviews
from inbox.server import serve

from tests.test_inbox import Base

PASSPORT, RECEIPT, OTHER = "new_state_43", "new_state_20", "new_state_44"


class ReviewBase(Base):
    def chat_in(self, state, ext="100"):
        """A chat whose session is put into `state` (no review opened yet)."""
        chat = self.guest("hi", ext=ext)
        session = self.store.session(chat["id"])
        session["state"] = state
        self.store.save_session(chat["id"], session)
        return chat["id"]

    def photo(self, chat_id, url="/media/a.jpg", text=""):
        return self.store.add_message(chat_id, "client", text, url)["id"]

    def open_review(self, state=PASSPORT, ext="100"):
        cid = self.chat_in(state, ext)
        item = self.engine.reviews.entered(cid, state)
        return cid, item

    def state(self, cid):
        return self.store.session(cid)["state"]


class ReviewTests(ReviewBase):
    def test_entering_a_review_phase_opens_one_review_and_notifies(self):
        cid = self.chat_in(PASSPORT)
        item = self.engine.reviews.entered(cid, PASSPORT)
        self.assertEqual((item["kind"], item["pass"], item["fail"]),
                         ("passport", "passport_reader_passed", "passport_reader_failed_blurry"))
        self.assertEqual(len(self.engine.reviews.list()), 1)
        self.assertEqual(self.kinds().count("review"), 1)
        self.assertEqual(self.engine.reviews.for_chat(cid)["id"], item["id"])

    def test_engine_answer_calls_entered_on_phase_change(self):
        cid = self.chat_in(OTHER)
        self.engine.answer(cid, None, None, event="run_passport_reader")      # auto step into new_state_43
        self.assertEqual(self.state(cid), PASSPORT)
        listed = self.engine.reviews.list()
        self.assertEqual([r["chat_id"] for r in listed], [cid])
        self.assertEqual(listed[0]["phase"], PASSPORT)

    def test_steps_review_is_set_while_open(self):
        cid = self.chat_in(PASSPORT)
        self.assertIsNone(self.engine.steps(cid)["review"])
        item = self.engine.reviews.entered(cid, PASSPORT)
        self.assertEqual(self.engine.steps(cid)["review"]["id"], item["id"])
        self.engine.reviews.entered(cid, "new_state_36")
        self.assertIsNone(self.engine.steps(cid)["review"])

    def test_entering_another_phase_drops_the_chats_review(self):
        cid, _ = self.open_review(PASSPORT)
        self.assertIsNone(self.engine.reviews.entered(cid, "new_state_36"))
        self.assertEqual(self.engine.reviews.list(), [])
        item = self.engine.reviews.entered(cid, RECEIPT)          # a new phase replaces, never adds
        self.assertEqual(item["kind"], "receipt")
        self.assertEqual(len(self.engine.reviews._load()), 1)

    def test_list_drops_stale_reviews(self):
        cid, _ = self.open_review(PASSPORT, "1")
        gone, _ = self.open_review(RECEIPT, "2")
        self.assertEqual(len(self.engine.reviews.list()), 2)
        session = self.store.session(cid)
        session["state"] = "new_state_36"                          # the chat left the phase
        self.store.save_session(cid, session)
        self.store.db.execute("DELETE FROM chats WHERE id=?", (gone,))     # chat deleted
        self.store.db.commit()
        self.assertEqual(self.engine.reviews.list(), [])
        self.assertEqual(self.engine.reviews._load(), [])          # and removed from the meta table

    def test_photos_since_entry_newest_first(self):
        cid = self.chat_in(PASSPORT)
        self.photo(cid, "/media/old.jpg")
        first = self.photo(cid, "/media/p1.jpg")
        self.engine.reviews.entered(cid, PASSPORT, first)
        self.photo(cid, "/media/p2.jpg")
        photos = self.engine.reviews.list()[0]["photos"]
        self.assertEqual([p["url"] for p in photos], ["/media/p2.jpg", "/media/p1.jpg"])
        self.assertFalse(any(p["earlier"] for p in photos))

    def test_earlier_photos_when_none_since_entry(self):
        cid = self.chat_in(PASSPORT)
        self.photo(cid, "/media/a.jpg")
        self.photo(cid, "/media/b.jpg")
        last = self.store.add_message(cid, "client", "no photo here")["id"]
        self.engine.reviews.entered(cid, PASSPORT, last)
        photos = self.engine.reviews.list()[0]["photos"]
        self.assertEqual([p["url"] for p in photos], ["/media/b.jpg", "/media/a.jpg"])
        self.assertTrue(all(p["earlier"] for p in photos))

    def test_approve_fires_pass_event_and_writes_a_note(self):
        cid, item = self.open_review(PASSPORT)
        out = self.engine.reviews.decide(item["id"], True, "  looks fine  ")
        self.engine.wait_idle()
        self.assertEqual((out["ok"], out["event"], out["approved"]), (True, "passport_reader_passed", True))
        self.assertEqual(self.state(cid), "v11_wait_onsite")   # v11: no codes until the guest writes «я на месте»
        notes = [m["text"] for m in self.store.messages(cid) if "Owner review" in m["text"]]
        self.assertEqual(notes, ["Owner review: passport approved — looks fine"])
        self.assertEqual(self.engine.reviews.list(), [])

    def test_decline_fires_fail_event(self):
        cid, item = self.open_review(RECEIPT)
        out = self.engine.reviews.decide(item["id"], False)
        self.engine.wait_idle()
        self.assertEqual(out["event"], "check_not_approved")
        self.assertEqual(self.state(cid), "new_state_31")
        notes = [m["text"] for m in self.store.messages(cid) if "Owner review" in m["text"]]
        self.assertEqual(notes, ["Owner review: receipt declined"])

    def test_decide_unknown_and_stale(self):
        with self.assertRaises(KeyError):
            self.engine.reviews.decide("0" * 12, True)
        cid, item = self.open_review(PASSPORT)
        session = self.store.session(cid)
        session["state"] = "new_state_36"
        self.store.save_session(cid, session)
        with self.assertRaises(ValueError):
            self.engine.reviews.decide(item["id"], True)
        self.assertEqual(self.engine.reviews._load(), [])
        with self.assertRaises(KeyError):                           # it was removed
            self.engine.reviews.decide(item["id"], True)

    def test_disabled_opens_nothing(self):
        self.config.update({"reviews": {"enabled": False}})
        cid = self.chat_in(PASSPORT)
        self.assertIsNone(self.engine.reviews.entered(cid, PASSPORT))
        self.assertEqual(self.engine.reviews.list(), [])
        self.assertNotIn("review", self.kinds())


class ReviewConfigTests(Base):
    def test_validation_errors(self):
        bad = [{"enabled": "yes"},
               {"phases": {"s": {"kind": "selfie", "pass": "a", "fail": "b"}}},
               {"phases": {"s": {"kind": "receipt", "fail": "b"}}},
               {"phases": {"s": {"kind": "receipt", "pass": "a"}}},
               {"phases": {"s": "nope"}}]
        for r in bad:
            with self.subTest(r=r), self.assertRaises(ValueError):
                self.config.update({"reviews": r})
        self.assertTrue(self.config.get()["reviews"]["enabled"])

    def test_given_phases_replace_defaults(self):
        self.config.update({"reviews": {"phases": {"only_one": {"pass": "a", "fail": "b"}}}})
        phases = self.config.get()["reviews"]["phases"]
        self.assertEqual(list(phases), ["only_one"])
        self.assertEqual(phases["only_one"]["kind"], "passport")       # default kind filled in
        self.assertNotIn(PASSPORT, phases)
        merged = self.engine.reviews.settings()["phases"]
        self.assertEqual(merged["only_one"], phases["only_one"])
        graph = self.engine.reviews.graph_phases()                      # check steps written in the scheme (v10)
        self.assertIn("new_state_51", graph)
        self.assertEqual(set(merged), {"only_one"} | set(graph))
        self.config.update({"ai_mode": "off"})                          # other updates keep the owner's list
        self.assertEqual(list(self.config.get()["reviews"]["phases"]), ["only_one"])

    def test_defaults_are_the_default_phases(self):
        fresh = type(self.config)(self.tmp / "other.json").get()["reviews"]
        self.assertEqual(fresh["phases"], reviews.DEFAULT_PHASES)


class ReviewHttpTests(ReviewBase):
    def setUp(self):
        super().setUp()
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method="POST" if data is not None else "GET",
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode() or "null")

    def test_list_and_decide(self):
        cid, item = self.open_review(PASSPORT)
        status, out = self.call("/api/reviews")
        self.assertEqual(status, 200)
        self.assertEqual([r["id"] for r in out["reviews"]], [item["id"]])
        status, out = self.call(f"/api/reviews/{item['id']}", {"approve": True, "note": "ok"})
        self.assertEqual((status, out["event"]), (200, "passport_reader_passed"))
        self.engine.wait_idle()
        self.assertEqual(self.state(cid), "v11_wait_onsite")   # v11: no codes until the guest writes «я на месте»
        self.assertEqual(self.call("/api/reviews")[1]["reviews"], [])

    def test_bad_requests(self):
        _, item = self.open_review(PASSPORT)
        path = f"/api/reviews/{item['id']}"
        self.assertEqual(self.call(path, {"approve": "yes"})[0], 400)
        self.assertEqual(self.call(path, {})[0], 400)
        self.assertEqual(self.call(path, {"approve": True, "note": 5})[0], 400)
        self.assertEqual(self.call("/api/reviews/" + "a" * 12, {"approve": True})[0], 404)
        self.assertEqual(len(self.engine.reviews.list()), 1)            # nothing was decided

    def test_stale_is_409(self):
        cid, item = self.open_review(PASSPORT)
        session = self.store.session(cid)
        session["state"] = "new_state_36"
        self.store.save_session(cid, session)
        self.assertEqual(self.call(f"/api/reviews/{item['id']}", {"approve": False})[0], 409)

    def test_owner_password(self):
        _, item = self.open_review(PASSPORT)
        self.config.update({"owner": {"password": "s3cret"}})
        self.assertEqual(self.call("/api/reviews")[0], 401)
        self.assertEqual(self.call(f"/api/reviews/{item['id']}", {"approve": True})[0], 401)
        self.assertEqual(len(self.engine.reviews.list()), 1)
        status, out = self.call("/api/reviews", headers={"X-Owner-Password": "s3cret"})
        self.assertEqual((status, len(out["reviews"])), (200, 1))
        self.assertEqual(self.call("/api/reviews", headers={"X-Owner-Password": "wrong"})[0], 401)


class ReopenTest(unittest.TestCase):
    """A refused or failed owner step: the review comes back (reviewer finding)."""

    def test_reopen_only_when_missing(self):
        from unittest import mock
        from inbox.reviews import OwnerReviews
        engine = mock.Mock()
        r = OwnerReviews(engine)
        r._load = mock.Mock(return_value=[{"id": "a" * 12, "chat_id": 1}])
        r.entered = mock.Mock()
        r.reopen(1, "new_state_43")
        r.entered.assert_not_called()
        r._load.return_value = []
        r.reopen(1, "new_state_43")
        r.entered.assert_called_once_with(1, "new_state_43")
        r.reopen(1, None)
        self.assertEqual(r.entered.call_count, 1)
