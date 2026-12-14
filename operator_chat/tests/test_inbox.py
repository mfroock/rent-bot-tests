"""Run from the operator_chat folder:  python -m unittest discover tests"""
import json
import shutil
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from inbox.config import Config
from inbox.engine import Engine, split_admin
from inbox.server import serve
from inbox.store import Bus, Store
from workflow_builder.llm import LLMError

STUDIO_SCHEMES = Path(__file__).resolve().parents[2] / "rent_workflow_studio" / "schemes"


class ScriptedQwen:
    """Answers in order; the last answer repeats."""

    def __init__(self, *answers, error=None):
        self.answers, self.error, self.calls = list(answers), error, []

    def complete(self, messages):
        self.calls.append(messages)
        if self.error:
            raise LLMError(self.error)
        return self.answers[min(len(self.calls), len(self.answers)) - 1]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "schemes").mkdir()
        shutil.copy(STUDIO_SCHEMES / "zaselenie.json", self.tmp / "schemes" / "zaselenie.json")
        self.config = Config(self.tmp / "config.json")
        self.config.update({"scheme_dir": str(self.tmp / "schemes"), "scheme": "zaselenie", "ai_mode": "off",
                            "ai_trigger": "auto", "realty": {"enabled": False},   # never the real services
                            "reviews": {"passport_check": False, "receipt_check": False}})
        self.sent = []
        self.store, self.bus = Store(self.tmp / "inbox.db"), Bus()
        self.events = self.bus.subscribe()
        self.engine = self.make_engine(None)

    def make_engine(self, client):
        return Engine(self.store, self.bus, self.config, self.tmp / "media", client, client,
                      sender=lambda cfg, ch, ext, text: self.sent.append((ch, ext, text)))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def guest(self, text, channel="telegram", ext="100", image=None):
        msg = self.engine.incoming(channel, ext, "Anna", text, image)
        self.engine.wait_idle()
        return self.store.chat(msg["chat_id"])

    def kinds(self):
        return [n["kind"] for n in self.store.notifications()]


class EngineTests(Base):
    def test_manual_trigger_waits_for_the_operator(self):
        self.config.update({"ai_trigger": "manual"})
        chat = self.guest("Здравствуйте")
        self.guest("а скидку сделаете?")
        msgs = self.store.messages(chat["id"])
        self.assertEqual([m["sender"] for m in msgs], ["client", "client"])     # nobody answered
        self.assertEqual(self.sent, [])
        self.assertEqual(self.engine.chat_view(chat["id"])["pending"], 2)
        self.assertEqual(self.kinds(), ["client", "client"])                  # the operator is told
        self.engine.invoke_ai(chat["id"])
        self.engine.wait_idle()
        self.assertTrue(any(m["sender"] == "bot" for m in self.store.messages(chat["id"])))
        self.assertTrue(self.sent)
        self.assertEqual(self.engine.chat_view(chat["id"])["pending"], 0)
        with self.assertRaises(ValueError):                                   # nothing new to answer
            self.engine.invoke_ai(chat["id"])

    def test_manual_trigger_not_in_manager_mode(self):
        self.config.update({"ai_trigger": "manual"})
        chat = self.guest("Здравствуйте")
        self.engine.set_mode(chat["id"], "manager")
        self.guest("ещё вопрос")
        self.assertEqual(self.engine.chat_view(chat["id"])["pending"], 0)
        with self.assertRaises(ValueError):
            self.engine.invoke_ai(chat["id"])
        self.engine.set_mode(chat["id"], "ai")                                # seen by the manager: not pending
        self.assertEqual(self.engine.chat_view(chat["id"])["pending"], 0)

    def test_split_admin(self):
        self.assertEqual(split_admin("[ADMIN: refund] A manager will answer."), ("A manager will answer.", "refund"))
        self.assertEqual(split_admin("Hello"), ("Hello", None))

    def test_bot_answers_by_the_scheme(self):
        chat = self.guest("Здравствуйте, хочу снять квартиру")
        self.assertEqual((self.sent, self.kinds()), ([], []))                 # booked: the bot waits for a question
        self.guest("а скидку сделаете?")
        msgs = self.store.messages(chat["id"])
        self.assertEqual(msgs[0]["sender"], "client")
        self.assertTrue(any(m["sender"] == "bot" for m in msgs[1:]), msgs)
        self.assertTrue(self.sent and self.sent[0][:2] == ("telegram", "100"))
        self.assertNotEqual(self.store.session(chat["id"])["state"], "created")
        self.assertEqual(self.kinds(), [])

    def test_bot_not_understanding_calls_the_manager(self):
        chat = self.guest("абракадабра")
        self.assertEqual(chat["needs_admin"], 1)
        self.assertEqual(self.kinds(), ["help"])

    def test_qwen_admin_marker(self):
        self.config.update({"ai_mode": "help"})
        qwen = ScriptedQwen('{"event": null, "reason": "not in the scenario"}',
                            "[ADMIN: guest asks about parking] Менеджер скоро ответит.")
        self.engine = self.make_engine(qwen)
        chat = self.guest("а соседи шумные?")              # nothing in the scenario fits: the AI is asked
        self.assertIn("Call the manager", json.dumps(qwen.calls[0], ensure_ascii=False))
        self.assertEqual(self.sent[-1][2], "Менеджер скоро ответит.")
        self.assertEqual(chat["needs_admin"], 1)
        self.assertIn("parking", chat["admin_reason"])
        history = json.dumps(self.store.session(chat["id"])["history"], ensure_ascii=False)
        self.assertNotIn("[ADMIN", history)
        ai_msgs = [m for m in self.store.messages(chat["id"]) if m["sender"] == "ai"]
        self.assertEqual(len(ai_msgs), 1)

    def test_qwen_down(self):
        self.config.update({"ai_mode": "check"})
        self.engine = self.make_engine(ScriptedQwen(error="cannot reach the assistant"))
        chat = self.guest("а скидку сделаете?")
        self.assertEqual(chat["needs_admin"], 1)                       # the operator is told Qwen is down
        self.assertIn("not reachable", self.store.notifications()[0]["text"])
        self.assertTrue(self.sent)                                     # but the bot still answered with its text
        self.assertIn("скидок", self.sent[0][2].lower())

    def test_manager_takes_over_and_gives_back(self):
        chat = self.guest("хочу снять")
        n_sent = len(self.sent)
        self.engine.set_mode(chat["id"], "manager")
        self.guest("а можно с собакой?")
        self.assertEqual(len(self.sent), n_sent)               # the AI is silent
        self.assertEqual(self.kinds(), ["client"])
        self.engine.manager_send(chat["id"], "Да, можно с собакой")
        self.assertEqual(self.sent[-1][2], "Да, можно с собакой")
        history = self.store.session(chat["id"])["history"]
        self.assertEqual(history[-1], {"role": "assistant", "content": "Да, можно с собакой", "by": "manager"})
        self.assertEqual(history[-2]["content"], "а можно с собакой?")
        self.engine.set_mode(chat["id"], "ai")
        self.assertEqual(self.store.chat(chat["id"])["mode"], "ai")
        notes = [m["text"] for m in self.store.messages(chat["id"]) if m["sender"] == "note"]
        self.assertEqual(len(notes), 2)

    def test_manager_send_takes_over(self):
        chat = self.guest("хочу снять")
        self.engine.manager_send(chat["id"], "Здравствуйте, это администратор")
        self.assertEqual(self.store.chat(chat["id"])["mode"], "manager")

    def test_test_chat_sends_nothing(self):
        chat = self.guest("хочу снять", channel="avito", ext="test:avito:anna")
        self.assertEqual(self.sent, [])
        self.assertTrue(all(m["status"] == "local" for m in self.store.messages(chat["id"]) if m["sender"] == "bot"))

    def test_photo_is_saved(self):
        png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        chat = self.guest("", image=png)
        path = self.store.messages(chat["id"])[0]["image"]
        self.assertTrue((self.tmp / "media" / path.split("/")[-1]).is_file())

    def test_delivery_failure_is_reported(self):
        from inbox.connectors import SendError

        def fail(*a):
            raise SendError("bot was blocked by the user")
        self.engine.sender = fail
        chat = self.guest("а скидку сделаете?")
        failed = [m for m in self.store.messages(chat["id"]) if m["status"] == "failed"]
        self.assertTrue(failed and "blocked" in failed[0]["error"])
        self.assertIn("error", self.kinds())


class HttpTests(Base):
    def setUp(self):
        super().setUp()
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, path, body=None, method=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def test_page_and_api(self):
        self.assertEqual(self.call("/")[0], 200)
        self.assertEqual(self.call("/ui/app.js")[0], 200)
        status, body = self.call("/api/test-message", {"channel": "booking", "name": "Ivan", "text": "хочу снять"})
        self.assertEqual(status, 200, body)
        self.engine.wait_idle()
        chats = json.loads(self.call("/api/chats")[1])["chats"]
        self.assertEqual(chats[0]["channel_name"], "Booking.com")
        cid = chats[0]["id"]
        self.assertEqual(json.loads(self.call(f"/api/chats/{cid}/mode", {"mode": "manager"})[1])["chat"]["mode"], "manager")
        status, body = self.call(f"/api/chats/{cid}/send", {"text": "Добрый день"})
        self.assertEqual(status, 200, body)
        msgs = json.loads(self.call(f"/api/chats/{cid}/messages")[1])["messages"]
        self.assertEqual(msgs[-1]["sender"], "manager")
        self.assertEqual(self.call(f"/api/chats/{cid}/mode", {"mode": "boss"})[0], 400)
        self.assertEqual(self.call("/api/chats/999/messages")[0], 404)

    def test_ai_reply_endpoint(self):
        self.config.update({"ai_trigger": "manual"})
        cid = self.guest("Здравствуйте, а скидку сделаете?")["id"]
        status, body = self.call(f"/api/chats/{cid}/ai", {})
        self.assertEqual(status, 200, body)
        self.engine.wait_idle()
        self.assertTrue(self.sent)
        self.assertEqual(self.call(f"/api/chats/{cid}/ai", {})[0], 409)
        self.assertEqual(json.loads(self.call("/api/status")[1])["ai_trigger"], "manual")
        self.assertEqual(self.call("/api/settings", {"ai_trigger": "sometimes"}, "PUT")[0], 400)

    def test_settings_hide_secrets(self):
        self.call("/api/settings", {"telegram": {"token": "123:abc"}}, method="PUT")
        s = json.loads(self.call("/api/settings")[1])["settings"]
        self.assertEqual(s["telegram"]["token"], "********")
        self.call("/api/settings", {"telegram": {"token": "********", "enabled": True}}, method="PUT")
        self.assertEqual(self.config.get()["telegram"]["token"], "123:abc")
        schemes = json.loads(self.call("/api/schemes")[1])["schemes"]
        self.assertEqual(schemes, ["zaselenie"])

    def test_generic_webhook_with_secret(self):
        self.config.update({"webhook": {"secret": "s3"}})
        body = {"chat_id": "a-77", "name": "Olga", "text": "хочу снять"}
        self.assertEqual(self.call("/webhook/avito", body)[0], 403)
        self.assertEqual(self.call("/webhook/avito", body, headers={"X-Inbox-Secret": "s3"})[0], 200)
        self.engine.wait_idle()
        chat = self.store.chat_by_external("avito", "a-77")
        self.assertEqual(chat["title"], "Olga")

    def test_generic_webhook_needs_a_secret_from_outside(self):
        body = {"chat_id": "b-1", "name": "Ira", "text": "здравствуйте"}
        self.assertEqual(self.call("/webhook/booking", body, headers={"Host": "my-tunnel.example.com"})[0], 403)
        self.assertEqual(self.call("/webhook/booking", body)[0], 200)          # from this computer: as before

    def test_whatsapp_webhook(self):
        self.config.update({"whatsapp": {"verify_token": "word"}})
        self.assertEqual(self.call("/webhook/whatsapp", {"entry": []})[0], 403)      # WhatsApp is off
        self.config.update({"whatsapp": {"enabled": True}})
        self.assertEqual(self.call("/webhook/whatsapp?hub.mode=subscribe&hub.verify_token=word&hub.challenge=42"), (200, "42"))
        self.assertEqual(self.call("/webhook/whatsapp?hub.mode=subscribe&hub.verify_token=no&hub.challenge=42")[0], 403)
        payload = {"entry": [{"changes": [{"value": {
            "contacts": [{"wa_id": "79001234567", "profile": {"name": "Pavel"}}],
            "messages": [{"from": "79001234567", "type": "text", "text": {"body": "а скидку сделаете?"}}]}}]}]}
        self.assertEqual(json.loads(self.call("/webhook/whatsapp", payload)[1]), {"received": 1})
        self.engine.wait_idle()
        self.assertEqual(self.store.chat_by_external("whatsapp", "79001234567")["title"], "Pavel")
        self.assertEqual(self.sent[0][:2], ("whatsapp", "79001234567"))

    def test_live_events(self):
        req = urllib.request.urlopen(self.url + "/api/events", timeout=10)
        self.assertIn(b"event: hello", req.readline() + req.readline())
        self.call("/api/test-message", {"channel": "vk", "name": "Ira", "text": "хочу снять"})
        seen = b""
        while b"event: message" not in seen:
            seen += req.readline()
        req.close()


if __name__ == "__main__":
    unittest.main()
