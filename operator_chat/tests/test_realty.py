"""RealtyCalendar debt in the inbox. Run from the operator_chat folder:  python -m unittest discover tests"""
import datetime as dt
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from inbox import realty as rc
from inbox.server import cross_site, foreign_host
from tests.test_inbox import Base, ScriptedQwen

AVITO_CONTEXT = {"listing": {"title": "2-к квартира", "address": "Осенний бульвар 2"},
                 "booking": {"check_in": "2026-11-26", "check_out": "2026-11-27", "nights": 1}}
ANSWER = {"ok": True, "address": "Осенний бульвар 2", "date": "2026-11-26", "booking_id": 1, "check_in": "2026-11-26",
          "check_out": "2026-11-27", "guest": "Евгения", "debt": 3484, "debt_text": "3 484 ₽", "source": "card"}


class FakeRealty:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer or ANSWER, error, []
        self.url, self.timeout = "http://fake", 150

    def debt(self, address, date):
        self.calls.append((address, date))
        if self.error:
            raise rc.RealtyError(self.error)
        return self.answer

    def health(self):
        if self.error:
            raise rc.RealtyError(self.error)
        return True


class RealtyBase(Base):
    def setUp(self):
        super().setUp()
        self.config.update({"realty": {"enabled": True}})
        self.fake = FakeRealty()
        self.engine = self.make_engine(None)

    def make_engine(self, client):
        engine = super().make_engine(client)
        engine.realty_factory = lambda cfg: self.fake
        return engine

    def avito_chat(self, context=AVITO_CONTEXT):
        return self.engine.set_context_for("telegram", "100", "Anna", dict(context))


class HelperTests(unittest.TestCase):
    def test_query_from_avito_and_manual(self):
        self.assertEqual(rc.query_from(AVITO_CONTEXT), {"address": "Осенний бульвар 2", "date": "2026-11-26"})
        self.assertIsNone(rc.query_from(None))
        self.assertIsNone(rc.query_from({"listing": {"address": "x"}}))         # no date
        manual = {**AVITO_CONTEXT, "realty": {"query": {"address": "Ленина 17", "date": "30.11.2026", "manual": True}}}
        self.assertEqual(rc.query_from(manual)["address"], "Осенний бульвар 2")  # the chat's own booking wins
        only = {"realty": {"query": {"address": "Ленина 17", "date": "30.11.2026", "manual": True}}}
        self.assertEqual(rc.query_from(only)["date"], "30.11.2026")

    def test_fresh(self):
        now = dt.datetime(2026, 11, 26, 12, 0)
        q = {"address": "a", "date": "d"}
        ctx = {"realty": rc.record(q, ANSWER, now=now - dt.timedelta(minutes=10))}
        self.assertTrue(rc.fresh(ctx, q, 30, now))
        self.assertFalse(rc.fresh(ctx, q, 5, now))
        self.assertFalse(rc.fresh(ctx, {"address": "b", "date": "d"}, 30, now))   # another booking
        self.assertFalse(rc.fresh({}, q, 30, now))

    def test_errors_are_retried_sooner(self):
        now = dt.datetime(2026, 11, 26, 12, 0)
        q = {"address": "a", "date": "d"}
        ctx = {"realty": rc.record(q, error="down", now=now - dt.timedelta(minutes=5))}
        self.assertFalse(rc.fresh(ctx, q, 30, now))

    def test_other_booking_is_not_told_to_the_ai(self):
        other = rc.record({"address": "Ленина 17", "date": "30.11.2026", "manual": True}, ANSWER)
        ctx = {**AVITO_CONTEXT, "realty": other}
        self.assertEqual(rc.context_text(ctx), "")
        self.assertEqual(rc.scheme_data(ctx), {})
        only_manual = {"realty": other}                                         # a chat without Avito: it is its booking
        self.assertEqual(rc.scheme_data(only_manual), {"debt": 3484})

    def test_record_text_and_data(self):
        ok = {"realty": rc.record({"address": "a", "date": "d"}, ANSWER)}
        self.assertIn("3 484 ₽", rc.context_text(ok))
        self.assertEqual(rc.scheme_data(ok), {"debt": 3484})
        bad = {"realty": rc.record({"address": "a", "date": "d"}, {"ok": False, "error": "брони нет"})}
        self.assertEqual(bad["realty"]["error"], "брони нет")
        self.assertEqual(rc.context_text(bad), "")
        self.assertEqual(rc.scheme_data(bad), {})


class EngineDebtTests(RealtyBase):
    def test_check_debt_from_avito_context(self):
        chat = self.avito_chat()
        view = self.engine.check_debt(chat["id"])
        self.assertEqual(self.fake.calls, [("Осенний бульвар 2", "2026-11-26")])
        self.assertEqual(view["context"]["realty"]["result"]["debt"], 3484)
        self.assertEqual(view["context"]["listing"]["address"], "Осенний бульвар 2")   # the Avito part is kept
        self.assertIn("3 484 ₽", self.store.messages(chat["id"])[-1]["text"])          # a note for the operator

    def test_check_debt_manual_query_is_remembered(self):
        chat = self.engine.set_context_for("test", "test:1", "Guest", None)
        with self.assertRaises(ValueError):
            self.engine.check_debt(chat["id"])                                  # nothing to ask yet
        with self.assertRaises(ValueError):
            self.engine.check_debt(chat["id"], "Ленина 17", "")                 # both are needed
        self.engine.check_debt(chat["id"], "Ленина 17", "30.11.2026")
        self.engine.check_debt(chat["id"])
        self.assertEqual(self.fake.calls, [("Ленина 17", "30.11.2026")] * 2)

    def test_service_error_is_shown_not_raised(self):
        self.fake.error = "service down"
        chat = self.avito_chat()
        view = self.engine.check_debt(chat["id"])
        self.assertEqual(view["context"]["realty"]["error"], "service down")
        self.assertIn("service down", self.store.messages(chat["id"])[-1]["text"])

    def test_off_in_settings(self):
        self.config.update({"realty": {"enabled": False}})
        chat = self.avito_chat()
        with self.assertRaises(ValueError):
            self.engine.check_debt(chat["id"])

    def test_avito_refresh_keeps_the_debt(self):
        chat = self.avito_chat()
        self.engine.check_debt(chat["id"])
        self.engine.set_context(chat["id"], dict(AVITO_CONTEXT))               # what an Avito refresh does
        self.assertEqual(self.store.chat(chat["id"])["context"]["realty"]["result"]["debt"], 3484)

    def test_ai_is_told_the_debt_and_checks_once(self):
        self.config.update({"ai_mode": "check"})
        qwen = ScriptedQwen('{"verdict": "took_over", "event": null, "reply": "Доплата 3 484 ₽"}')
        self.engine = self.make_engine(qwen)
        self.avito_chat()
        self.guest("сколько мне доплатить?")
        self.guest("а точно?")
        self.assertEqual(len(self.fake.calls), 1)                               # fresh answer is reused
        prompts = json.dumps(qwen.calls, ensure_ascii=False)
        self.assertIn("задолженность гостя: 3 484 ₽", prompts)

    def test_auto_check_off(self):
        self.config.update({"realty": {"auto": False}})
        self.avito_chat()
        self.guest("здравствуйте")
        self.assertEqual(self.fake.calls, [])

    def test_auto_check_failure_does_not_stop_the_bot(self):
        self.fake.error = "service down"
        self.avito_chat()
        chat = self.guest("Здравствуйте")
        self.assertTrue(any(m["sender"] in ("bot", "ai") for m in self.store.messages(chat["id"])))
        self.assertEqual(self.store.chat(chat["id"])["context"]["realty"]["error"], "service down")

    def test_scheme_live_data_debt(self):
        scheme = self.engine.scheme(None)
        scheme.setdefault("variables", []).append({"id": "debt", "name": "Задолженность", "type": "number", "default": 0})
        ctx = {"realty": rc.record({"address": "a", "date": "d"}, ANSWER)}
        self.assertEqual(self.engine.turn_data(scheme, ctx)["debt"], 3484)

    def test_scheme_live_data_free_cancel_stricter_wins(self):
        scheme = self.engine.scheme(None)
        scheme.setdefault("variables", []).append({"id": "free_cancel", "name": "Бесплатная отмена", "type": "number",
                                                   "default": -1})
        far = (dt.datetime.now() + dt.timedelta(days=30)).strftime("%Y-%m-%d %H:%M")
        ctx = {"booking": {"cancellation": {"set": True, "free_until": far, "free_now": True}},
               "matched_by": "booking number in Avito's system message"}
        self.assertEqual(self.engine.turn_data(scheme, ctx)["free_cancel"], 1)          # Avito rules: free
        ctx["realty"] = rc.record({"address": "a", "date": "d"}, {**ANSWER, "refundable": False, "rate": "Невозвратный"})
        self.assertEqual(self.engine.turn_data(scheme, ctx)["free_cancel"], 0)          # the site's tariff: not free

    def test_auto_check_crash_does_not_stop_the_bot(self):
        def broken(cfg):
            raise RuntimeError("boom")
        self.engine.realty_factory = broken
        self.avito_chat()
        chat = self.guest("Здравствуйте")
        self.assertTrue(any(m["sender"] in ("bot", "ai") for m in self.store.messages(chat["id"])))
        self.assertIn("boom", self.store.chat(chat["id"])["context"]["realty"]["error"])

    def test_manual_lookup_in_avito_chat_stays_with_the_operator(self):
        self.config.update({"ai_mode": "check"})
        qwen = ScriptedQwen('{"verdict": "took_over", "event": null, "reply": "ok"}')
        self.engine = self.make_engine(qwen)
        chat = self.avito_chat()
        self.fake.answer = {**ANSWER, "debt": 999, "debt_text": "999 ₽"}
        self.engine.check_debt(chat["id"], "Ленина 17", "30.11.2026")          # someone else's booking
        self.fake.answer = ANSWER
        self.guest("сколько доплатить?")
        prompts = json.dumps(qwen.calls, ensure_ascii=False)
        self.assertNotIn("999 ₽", prompts)
        self.assertIn("3 484 ₽", prompts)                                       # its own booking was asked again

    def test_new_address_drops_the_saved_token(self):
        self.config.update({"realty": {"token": "s3cret"}})
        self.config.update({"realty": {"url": "http://other:1", "token": "********"}})
        self.assertEqual(self.config.get()["realty"]["token"], "")
        self.config.update({"realty": {"url": "http://other:2", "token": "new"}})
        self.assertEqual(self.config.get()["realty"]["token"], "new")
        with self.assertRaises(ValueError):
            self.config.update({"realty": {"enabled": "false"}})

    def test_settings_validation_and_secret(self):
        with self.assertRaises(ValueError):
            self.config.update({"realty": {"url": "ftp://x"}})
        with self.assertRaises(ValueError):
            self.config.update({"realty": {"max_age_minutes": -1}})
        self.config.update({"realty": {"token": "s3cret"}})
        self.assertEqual(self.config.public()["realty"]["token"], "********")
        self.config.update({"realty": {"token": "********"}})                   # masked = unchanged
        self.assertEqual(self.config.get()["realty"]["token"], "s3cret")


class FakeService(BaseHTTPRequestHandler):
    """The rc_debt HTTP service, as RealtyClient sees it."""
    token = "t0k"
    reply = None

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        self._send(200, {"ok": True}) if self.headers.get("X-Token") == self.token else self._send(401, {"ok": False, "error": "wrong or missing X-Token"})

    def do_POST(self):  # noqa: N802
        if self.headers.get("X-Token") != self.token:
            return self._send(401, {"ok": False, "error": "wrong or missing X-Token"})
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self._send(200, self.reply if self.reply is not None else {**ANSWER, "address": body["address"]})

    def log_message(self, *a):
        pass


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeService)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_client_with_token(self):
        c = rc.RealtyClient(self.url, "t0k", timeout=5)
        self.assertTrue(c.health())
        self.assertEqual(c.debt("Ленина 17", "30.11.2026")["address"], "Ленина 17")

    def test_client_not_an_object(self):
        FakeService.reply = [1, 2]
        try:
            with self.assertRaisesRegex(rc.RealtyError, "not a JSON object"):
                rc.RealtyClient(self.url, "t0k", timeout=5).debt("a", "b")
        finally:
            FakeService.reply = None

    def test_client_wrong_token_and_down(self):
        with self.assertRaisesRegex(rc.RealtyError, "X-Token"):
            rc.RealtyClient(self.url, "bad", timeout=5).debt("a", "b")
        with self.assertRaisesRegex(rc.RealtyError, "not reachable"):
            rc.RealtyClient("http://127.0.0.1:1", timeout=2).debt("a", "b")


class HttpDebtTests(RealtyBase):
    def setUp(self):
        super().setUp()
        from inbox.server import serve
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method="POST" if data else "GET",
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def test_debt_endpoint(self):
        chat = self.avito_chat()
        status, data = self.call(f"/api/chats/{chat['id']}/debt", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["chat"]["context"]["realty"]["result"]["debt_text"], "3 484 ₽")
        status, data = self.call(f"/api/chats/{chat['id']}/debt", {"address": "x", "date": ""})
        self.assertEqual(status, 400)
        self.assertEqual(self.call("/api/realty/status")[1]["ok"], True)

    def test_other_websites_are_refused(self):
        chat = self.avito_chat()
        evil = {"Origin": "https://evil.example"}
        self.assertEqual(self.call(f"/api/chats/{chat['id']}/send", {"text": "hi"}, evil)[0], 403)
        self.assertEqual(self.call("/api/test-message", {"text": "hi"}, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.call("/api/chats", headers={"Host": "evil.example:18090"})[0], 421)
        status, _ = self.call("/webhook/booking", {"chat_id": "1", "text": "hi"}, {"Host": "tunnel.example"})
        self.assertEqual(status, 403)                                            # from a tunnel: only with a secret
        self.engine.config.update({"webhook": {"secret": "s3"}})
        status, _ = self.call("/webhook/booking", {"chat_id": "1", "text": "hi"},
                              {"Host": "tunnel.example", "X-Inbox-Secret": "s3"})
        self.assertEqual(status, 200)                                            # webhooks come through tunnels
        own = {"Origin": self.url}                                               # the inbox page itself
        self.assertEqual(self.call(f"/api/chats/{chat['id']}/send", {"text": "hi"}, own)[0], 200)


class ForeignHostTests(unittest.TestCase):
    def test_foreign_host(self):
        self.assertFalse(foreign_host({"Host": "127.0.0.1:18090"}, "127.0.0.1"))
        self.assertFalse(foreign_host({"Host": "localhost:18090"}, "127.0.0.1"))
        self.assertFalse(foreign_host({"Host": "[::1]:18090"}, "127.0.0.1"))
        self.assertTrue(foreign_host({"Host": "evil.example:18090"}, "127.0.0.1"))   # DNS rebinding
        self.assertTrue(foreign_host({}, "127.0.0.1"))
        self.assertFalse(foreign_host({"Host": "192.168.1.5:18090"}, "0.0.0.0"))     # opened to the network
        import os
        os.environ["INBOX_ALLOWED_HOSTS"] = "my-tunnel.example"
        try:
            self.assertFalse(foreign_host({"Host": "my-tunnel.example"}, "127.0.0.1"))
        finally:
            del os.environ["INBOX_ALLOWED_HOSTS"]


class CrossSiteTests(unittest.TestCase):
    def test_cross_site(self):
        self.assertFalse(cross_site({}))                                           # curl, webhooks
        self.assertFalse(cross_site({"Origin": "http://127.0.0.1:18090", "Host": "127.0.0.1:18090"}))
        self.assertTrue(cross_site({"Origin": "https://evil.example", "Host": "127.0.0.1:18090"}))
        self.assertTrue(cross_site({"Origin": "null", "Host": "127.0.0.1:18090"}))
        self.assertTrue(cross_site({"Sec-Fetch-Site": "cross-site", "Host": "127.0.0.1:18090"}))


if __name__ == "__main__":
    unittest.main()


class StepsTests(Base):
    """Staff/system/timer steps of the scheme taken from the inbox."""

    def to_passport_check(self):
        self.engine.set_context_for("telegram", "100", "Anna", {"booking": {"nights": 1, "check_in": "2026-11-30"}})
        chat = None
        for text in ("бронь готова", "нет вопросов", "оплатил", "я на месте", "паспорт"):
            chat = self.guest(text)
        return chat

    def test_phase_and_steps(self):
        chat = self.guest("бронь готова")
        st = self.engine.steps(chat["id"])
        self.assertEqual(st["phase"]["name"], "Бронь подтверждена (до оплаты)")
        self.assertIn("manager_cancels", [s["event"] for s in st["steps"]])
        self.assertNotIn("guest_has_questions", [s["event"] for s in st["steps"]])   # the guest's own steps are not here

    def test_operator_takes_a_system_step(self):
        chat = self.to_passport_check()
        self.assertEqual(self.engine.steps(chat["id"])["phase"]["id"], "new_state_2")      # "Проверка паспорта"
        events = [s["event"] for s in self.engine.steps(chat["id"])["steps"]]
        self.assertIn("passport_reader_passed_2", events)
        self.engine.fire_event(chat["id"], "passport_reader_passed_2")
        self.engine.wait_idle()
        self.assertEqual(self.store.session(chat["id"])["state"], "new_state_39")          # now the receipt is asked
        self.assertIn("чек", self.sent[-1][2])
        with self.assertRaises(ValueError):
            self.engine.fire_event(chat["id"], "passport_reader_passed_2")                # not from this phase

    def test_timer_tells_or_takes(self):
        chat = self.guest("бронь готова")
        for text in ("нет вопросов", "оплатил"):
            self.guest(text)
        # 2+ nights (the default): the passport is asked and its timer starts
        self.guest("я на месте")
        st = self.engine.steps(chat["id"])
        if st["phase"]["id"] != "waiting_for_passprot":
            self.skipTest("this scheme asks the passport and prepayment together for these dates")
        due = st["timers"][0]["due_at"]
        self.assertEqual(self.engine.check_timers(now=due - 1), 0)
        self.assertEqual(self.engine.check_timers(now=due + 1), 1)                           # off: the operator is told
        self.assertEqual(self.kinds()[0], "help")
        self.assertEqual(self.engine.check_timers(now=due + 2), 0)                           # only once
        self.config.update({"timers": {"enabled": True}})
        secs = next(t["after_seconds"] for t in self.engine.scheme(None)["timers"] if t["in_state"] == "waiting_for_passprot")
        self.engine.store.set_meta(f"state_since:{chat['id']}", json.dumps(["waiting_for_passprot", due - secs + 10]))
        self.assertEqual(self.engine.check_timers(now=due + 20), 1)
        self.engine.wait_idle()
        self.assertEqual(self.store.session(chat["id"])["state"], "new_state_46")          # timeout warning

    def test_old_chat_and_late_timer(self):
        self.config.update({"timers": {"enabled": True}})
        chat = self.guest("бронь готова")
        for text in ("нет вопросов", "оплатил", "я на месте"):
            self.guest(text)
        if self.engine.steps(chat["id"])["phase"]["id"] != "waiting_for_passprot":
            self.skipTest("this scheme asks the passport and prepayment together for these dates")
        self.store.set_meta(f"state_since:{chat['id']}", "")                     # a chat from before the update
        t0, secs = 1_000_000.0, next(t["after_seconds"] for t in self.engine.scheme(None)["timers"] if t["in_state"] == "waiting_for_passprot")      # the scheme's passport timer
        self.assertEqual(self.engine.check_timers(now=t0), 0)                    # starts counting now
        self.assertEqual(self.engine.steps(chat["id"])["timers"][0]["due_at"], t0 + secs)
        self.assertEqual(self.engine.check_timers(now=t0 + secs + 3600), 1)      # an hour late: only told
        self.engine.wait_idle()
        self.assertEqual(self.store.session(chat["id"])["state"], "waiting_for_passprot")
        self.assertIn("ran out long ago", self.store.notifications()[0]["text"])

    def test_timer_dropped_after_manager_takes_over(self):
        chat = self.guest("бронь готова")
        self.engine.set_mode(chat["id"], "manager")
        self.engine._enqueue(chat["id"], {"event": "manager_cancels", "by": "timer"})
        self.engine.wait_idle()
        self.assertEqual(self.store.session(chat["id"])["state"], "free_time")    # nothing happened

    def test_steps_http(self):
        from inbox.server import serve
        chat = self.guest("бронь готова")
        server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with urllib.request.urlopen(f"{url}/api/chats/{chat['id']}/steps", timeout=10) as r:
                self.assertEqual(json.loads(r.read())["phase"]["id"], "free_time")
            req = urllib.request.Request(f"{url}/api/chats/{chat['id']}/event", data=b'{"event": "manager_cancels"}',
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=10) as r:
                self.assertEqual(r.status, 200)
            self.engine.wait_idle()
            self.assertEqual(self.store.session(chat["id"])["state"], "cancelled")
        finally:
            server.shutdown()
            server.server_close()
