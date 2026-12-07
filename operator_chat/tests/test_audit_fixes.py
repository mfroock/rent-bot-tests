"""Regression tests for the audit fixes.  Run: python -m unittest tests.test_audit_fixes -v"""
import json
import threading
import time
import unittest
from unittest import mock

from inbox import avito as av
from inbox import realty
from inbox.connectors import SendError, _json_request
from tests.test_avito import FakeAvito
from inbox.server import serve
from tests.test_inbox import Base, ScriptedQwen


class ServerBase(Base):
    """Base plus a running server and call(), without re-running HttpTests' own tests."""
    call = __import__("tests.test_inbox", fromlist=["x"]).HttpTests.call

    def setUp(self):
        super().setUp()
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()


# 1. a guessed booking is not this guest's
class GuessedBookingTests(unittest.TestCase):
    def ctx(self, matched_by):
        return {"listing": {"title": "Flat", "address": "Kazan, Baumana 1"}, "matched_by": matched_by,
                "booking": {"id": 1, "check_in": "2031-05-10", "check_out": "2031-05-14", "nights": 4, "guests": 2,
                            "price": 18000, "status_text": "активна"}}

    def test_guessed_booking_is_hidden(self):
        ctx = self.ctx("the only active/upcoming booking of the listing")
        self.assertTrue(av.guessed(ctx))
        text = av.context_text(ctx)
        for secret in ("2031-05-10", "18000", "бронь №1"):
            self.assertNotIn(secret, text)
        self.assertIn("не подтверждена", text)
        data = av.scheme_data(ctx)
        for key in ("nights", "guests", "weekday"):
            self.assertNotIn(key, data)
        self.assertIsNone(realty.avito_query(ctx))

    def test_strong_match_keeps_the_booking(self):
        ctx = self.ctx("booking number in Avito's system message")
        self.assertFalse(av.guessed(ctx))
        self.assertIn("2031-05-10", av.context_text(ctx))
        self.assertEqual(av.scheme_data(ctx)["nights"], 4)
        self.assertEqual(realty.avito_query(ctx), {"address": "Kazan, Baumana 1", "date": "2031-05-10"})


# 2. two messages in the same second, in two polls
class SameSecondTests(Base):
    def test_second_message_of_the_same_second_is_imported_once(self):
        fake = FakeAvito()
        self.addCleanup(fake.close)
        client = av.AvitoClient("id", "secret", base_url=fake.url)
        self.engine.avito = client
        poller = av.AvitoPoller(client, self.engine)
        poller.poll_once()                                   # first connection
        created = int(time.time()) + 5
        fake.guest_says("первое", created=created)
        poller.poll_once()
        self.engine.wait_idle()
        fake.guest_says("второе", created=created)
        poller.poll_once()
        poller.poll_once()
        self.engine.wait_idle()
        chat = self.store.chat_by_external("avito", "c1")
        texts = [m["text"] for m in self.store.messages(chat["id"]) if m["sender"] == "client"]
        self.assertEqual(texts, ["первое", "второе"])
        self.assertEqual(self.store.meta("avito_seen:c1"), str(created))
        self.assertEqual(len(json.loads(self.store.meta("avito_seen:c1:ids"))), 2)


# 3. the manager takes over while Qwen is thinking
class TakeoverTests(Base):
    def test_ai_draft_is_not_sent_when_the_manager_took_over(self):
        chat = self.guest("Здравствуйте, хочу снять квартиру")
        cid = chat["id"]
        state = self.store.session(cid)["state"]
        sent_before = len(self.sent)
        store = self.store

        class Flipping(ScriptedQwen):
            def complete(self, messages):
                store.update_chat(cid, mode="manager")
                return super().complete(messages)

        self.config.update({"ai_mode": "help"})
        qwen = Flipping('{"event": null, "reason": "question"}', "Черновик ответа ИИ")
        self.engine = self.make_engine(qwen)
        self.guest("а соседи шумные?")
        self.assertTrue(qwen.calls, "Qwen must have been asked")
        self.assertEqual(self.store.session(cid)["state"], state)
        self.assertEqual(len(self.sent), sent_before)
        notes = [m["text"] for m in self.store.messages(cid) if "AI draft, not sent" in (m["text"] or "")]
        self.assertEqual(len(notes), 1)


# 4. generic webhook with bad base64
class WebhookImageTests(ServerBase):
    def test_bad_base64_image_is_400_and_creates_no_chat(self):
        body = {"chat_id": "x1", "name": "A", "text": "hi", "image": "data:image/png;base64,abc!!"}
        self.assertEqual(self.call("/webhook/booking", body)[0], 400)
        self.engine.wait_idle()
        self.assertEqual(self.store.chats(), [])


# 5. connectors
class ConnectorTests(unittest.TestCase):
    def test_address_without_scheme_is_a_send_error(self):
        with self.assertRaises(SendError):
            _json_request("example.com/hook", {"a": 1})


# 6. atomic settings save
class ConfigWriteTests(ServerBase):
    def test_update_leaves_no_tmp_file(self):
        self.config.update({"ai_trigger": "manual"})
        self.assertEqual(list(self.tmp.glob("*.tmp")), [])
        self.assertTrue((self.tmp / "config.json").is_file())

    def test_failed_write_keeps_settings_and_propagates(self):
        with mock.patch("inbox.config.os.replace", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                self.config.update({"ai_trigger": "manual"})
            self.assertEqual(self.config.get()["ai_trigger"], "auto")
            status, body = self.call("/api/settings", {"ai_trigger": "manual"}, method="PUT")
        self.assertEqual(status, 500)
        self.assertIn("error", json.loads(body))
        self.assertEqual(self.config.get()["ai_trigger"], "auto")


# 7. timers only for states that have one
class TimerTests(Base):
    def test_state_without_a_timer_does_not_call_steps(self):
        chat = self.guest("Здравствуйте, хочу снять квартиру")
        self.assertTrue(self.engine.load_base_scheme().get("timers"))
        session = self.store.session(chat["id"])
        session["state"] = "state_without_timer"
        self.store.save_session(chat["id"], session)
        with mock.patch.object(self.engine, "steps") as steps:
            self.assertEqual(self.engine.check_timers(), 0)
        steps.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class EmptyApartmentFieldTests(unittest.TestCase):
    """Scheme v8: a bot text with {codes} but the apartment has no codes -> the owner is told."""

    def test_empty_codes_are_reported(self):
        from inbox.engine import Engine
        scheme = {"states": [{"id": "a", "say": "Коды: {codes}"}],
                  "variables": [{"id": "codes", "type": "text", "default": ""}, {"id": "n", "type": "number"}]}
        trace = {"steps": [{"from": "b", "to": "a"}]}
        self.assertIn("codes", Engine._empty_fields(scheme, {"codes": ""}, trace)[0])
        self.assertEqual(Engine._empty_fields(scheme, {"codes": "4821"}, trace), [])
        self.assertEqual(Engine._empty_fields(scheme, {"codes": ""}, {"steps": []}), [])      # not said this turn
        self.assertEqual(Engine._empty_fields(scheme, {"codes": ""}, {"steps": [{"from": "a", "to": "a"}]}), [])
