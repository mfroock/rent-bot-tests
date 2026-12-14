"""Avito integration against a fake Avito API.  Run: python -m unittest discover tests"""
import datetime as dt
import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from inbox import avito as av
from tests.test_inbox import Base, ScriptedQwen

TODAY = dt.date.today()
CHECK_IN = TODAY + dt.timedelta(days=3)


class FakeAvito:
    def __init__(self):
        self.now = int(time.time())
        self.tokens_issued = 0
        self.expire_next_token = False
        self.refuse_past = False          # True: like an Avito that answers "не в прошлом" to a start date in the past
        self.sent, self.read, self.requests, self.booking_queries = [], [], [], []
        self.messages = {"c1": []}
        self.chat = {
            "id": "c1",
            "context": {"type": "item", "value": {"id": 555, "title": "2-к квартира, 54 м²", "url": "https://avito.ru/555",
                                                  "price_string": "4 500 ₽ за сутки", "location": {"title": "Казань, ул. Баумана 1"}}},
            "users": [{"id": 1, "name": "Хозяин"}, {"id": 42, "name": "Мария"}],
        }
        self.bookings = [
            {"avito_booking_id": 2787286890751365056, "nights": 4, "guest_count": 2, "base_price": 18000, "status": "active",
             "total_for_buyer": 17500,
             "check_in": CHECK_IN.isoformat(), "check_out": (CHECK_IN + dt.timedelta(days=4)).isoformat(),
             "contact": {"name": "Мария Иванова", "phone": "9001112233", "email": "m@example.com"},
             "safe_deposit": {"total_amount": 4500, "owner_amount": 4000, "tax": 500}},
            {"avito_booking_id": 9002, "nights": 2, "guest_count": 1, "base_price": 9000, "status": "pending",
             "check_in": (TODAY + dt.timedelta(days=20)).isoformat(), "check_out": (TODAY + dt.timedelta(days=22)).isoformat(),
             "contact": {"name": "Олег", "email": "o@example.com"}},
        ]
        outer = self

        class H(BaseHTTPRequestHandler):
            def _j(self, code, data):
                b = json.dumps(data, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _auth(self):
                tok = self.headers.get("Authorization", "")
                return tok == f"Bearer tok{outer.tokens_issued}"

            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.requests.append(("POST", self.path))
                if self.path == "/token":
                    form = dict(urllib.parse.parse_qsl(raw.decode()))
                    if form.get("client_secret") != "secret":
                        return self._j(400, {"error": "invalid_client"})
                    outer.tokens_issued += 1
                    return self._j(200, {"access_token": f"tok{outer.tokens_issued}", "expires_in": 86400, "token_type": "Bearer"})
                if not self._auth():
                    return self._j(403, {"error": "token expired"})
                if self.path.endswith("/messages"):
                    outer.sent.append((self.path.split("/")[-2], json.loads(raw)["message"]["text"]))
                    return self._j(200, {"id": "out1"})
                if self.path.endswith("/read"):
                    outer.read.append(self.path.split("/")[-2])
                    return self._j(200, {"ok": True})
                self._j(404, {})

            def do_GET(self):  # noqa: N802
                url = urllib.parse.urlparse(self.path)
                outer.requests.append(("GET", url.path))
                if outer.expire_next_token:
                    outer.expire_next_token = False
                    return self._j(403, {"error": "token expired"})
                if not self._auth():
                    return self._j(403, {"error": "bad token"})
                if url.path == "/core/v1/items":
                    return self._j(200, {"meta": {"page": 1, "per_page": 100}, "resources": [
                        {"id": 777, "title": "Студия", "status": "active", "category": {"name": "Квартиры"}},
                        {"id": 555, "title": "2-к квартира, 54 м²", "status": "active", "url": "https://avito.ru/555",
                         "category": {"name": "Квартиры"}}]})
                if url.path == "/realty/v1/accounts/1/items/777/bookings":
                    return self._j(200, {"bookings": []})
                if url.path == "/core/v1/accounts/self":
                    return self._j(200, {"id": 1, "name": "Квартиры Казань"})
                if url.path == "/messenger/v2/accounts/1/chats":
                    msgs = outer.messages["c1"]
                    chat = dict(outer.chat, last_message=msgs[-1] if msgs else None)
                    return self._j(200, {"chats": [chat]})
                if url.path == "/messenger/v2/accounts/1/chats/c1":
                    return self._j(200, outer.chat)
                if url.path == "/messenger/v3/accounts/1/chats/c1/messages/":
                    return self._j(200, {"messages": list(reversed(outer.messages["c1"]))})
                if url.path == "/realty/v1/accounts/1/items/555/bookings":
                    q = dict(urllib.parse.parse_qsl(url.query))
                    outer.booking_queries.append(q)
                    if outer.refuse_past and q.get("date_start", "") < TODAY.isoformat():      # "не в прошлом"
                        return self._j(400, {"error": {"code": 400, "message": "date_start must not be in the past"}})
                    if outer.bookings is None:
                        return self._j(500, {"error": "internal"})
                    return self._j(200, {"bookings": outer.bookings})
                self._j(404, {"error": url.path})

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def guest_says(self, text, created=None, mtype="text", direction="in", author=42):
        msgs = self.messages["c1"]
        msgs.append({"id": f"m{len(msgs) + 1}", "author_id": author, "direction": direction, "type": mtype,
                     "created": created or int(time.time()) + len(msgs) + 1, "content": {"text": text}})

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class AvitoTests(Base):
    def setUp(self):
        super().setUp()
        self.fake = FakeAvito()
        self.client = av.AvitoClient("id", "secret", base_url=self.fake.url)
        self.engine = self.make_engine(None)
        self.engine.avito = self.client
        self.poller = av.AvitoPoller(self.client, self.engine)

    def tearDown(self):
        self.fake.close()
        super().tearDown()

    def poll(self):
        n = self.poller.poll_once()
        self.engine.wait_idle()
        return n

    def test_old_messages_are_not_answered(self):
        self.fake.guest_says("старое сообщение", created=int(time.time()) - 3600)
        self.assertEqual(self.poll(), 0)
        self.assertEqual(self.store.chats(), [])
        self.fake.guest_says("Здравствуйте, хочу снять")
        self.assertEqual(self.poll(), 1)
        self.assertEqual(self.poll(), 0)                    # nothing new: nothing happens twice

    def test_guest_message_booking_and_reply(self):
        self.poll()                                          # first connection
        self.fake.guest_says("Здравствуйте, а скидку сделаете?")
        self.fake.guest_says("свой ответ", direction="out", author=1)
        self.assertEqual(self.poll(), 1)
        chat = self.store.chat_by_external("avito", "c1")
        self.assertEqual(chat["title"], "Мария")
        ctx = chat["context"]
        self.assertEqual(ctx["listing"]["title"], "2-к квартира, 54 м²")
        self.assertEqual(ctx["booking"]["id"], 2787286890751365056)
        self.assertEqual(ctx["booking"]["status_text"], "активна")
        self.assertEqual(ctx["booking"]["prepaid"], 4500)
        self.assertEqual([b["id"] for b in ctx["other_bookings"]], [9002])
        self.assertTrue(self.fake.sent, "the bot's answer goes back to Avito")
        self.assertEqual(self.fake.sent[0][0], "c1")
        self.assertIn("c1", self.fake.read)
        self.assertEqual(self.sent, [])                      # not through the generic webhook

    def test_booking_reaches_qwen_and_the_scheme(self):
        self.config.update({"ai_mode": "check"})
        qwen = ScriptedQwen('{"event": null, "reason": "question"}', "Ваш заезд через 3 дня.")
        self.engine.client = self.engine.vision_client = qwen
        self.poll()
        self.fake.guest_says("когда у меня заезд?")
        self.poll()
        prompt = json.dumps(qwen.calls[0], ensure_ascii=False)
        self.assertIn("бронь №2787286890751365056", prompt)
        self.assertIn(f"заезд {CHECK_IN.isoformat()}", prompt)
        self.assertNotIn("9001112233", prompt.split("Данные с Авито")[0])
        chat = self.store.chat_by_external("avito", "c1")
        data = self.store.session(chat["id"])["data"]
        self.assertEqual(data["nights"], 4)
        self.assertEqual(data["weekday"], av.WEEKDAYS[CHECK_IN.weekday()])
        self.assertEqual(self.fake.sent[-1], ("c1", "Ваш заезд через 3 дня."))

    def test_no_booking_for_this_guest(self):
        self.fake.chat["users"][1]["name"] = "Пётр"
        self.poll()
        self.fake.guest_says("добрый день")
        self.poll()
        ctx = self.store.chat_by_external("avito", "c1")["context"]
        self.assertIsNone(ctx["booking"])
        self.assertEqual(len(ctx["other_bookings"]), 2)
        self.assertIn("не найдена", av.context_text(ctx))

    def test_manager_reply_goes_to_avito_and_refresh(self):
        self.poll()
        self.fake.guest_says("хочу снять")
        self.poll()
        chat = self.store.chat_by_external("avito", "c1")
        self.engine.manager_send(chat["id"], "Добрый день, это администратор")
        self.assertEqual(self.fake.sent[-1], ("c1", "Добрый день, это администратор"))
        self.fake.bookings[0]["status"] = "canceled"
        ctx = self.poller.refresh(chat["id"])
        self.assertEqual(ctx["booking"]["status_text"], "отменена")

    def test_expired_token_is_renewed(self):
        self.poll()
        self.fake.expire_next_token = True
        self.fake.guest_says("хочу снять")
        self.assertEqual(self.poll(), 1)
        self.assertGreaterEqual(self.fake.tokens_issued, 2)

    def test_raw_json_for_the_chat(self):
        self.poll()
        self.fake.guest_says("хочу снять")
        self.poll()
        chat = self.store.chat_by_external("avito", "c1")
        out = self.poller.debug(chat["id"])
        self.assertEqual(out["account"]["name"], "Квартиры Казань")
        self.assertEqual([s["ok"] for s in out["steps"]], [True, True, True])      # chat, bookings, messages
        self.assertIn("/messenger/v2/accounts/1/chats/c1", out["steps"][0]["request"])
        self.assertIn("date_start=", out["steps"][1]["request"])
        self.assertEqual(out["steps"][1]["response"]["bookings"][0]["avito_booking_id"], 2787286890751365056)   # exactly as Avito sent it
        self.assertEqual(out["match"]["matched_booking"]["avito_booking_id"], 2787286890751365056)
        self.assertEqual(out["saved_context"]["booking"]["id"], 2787286890751365056)
        self.assertNotRegex(json.dumps(out), r"tok\d")                                        # the access token is never shown

    def test_raw_json_shows_api_errors(self):
        self.poll()
        self.fake.guest_says("хочу снять")
        self.poll()
        chat = self.store.chat_by_external("avito", "c1")
        self.fake.bookings = None                       # the fake now breaks on bookings
        out = self.poller.debug(chat["id"])
        self.assertTrue(out["steps"][0]["ok"])
        self.assertEqual(out["steps"][1]["ok"], False)
        self.assertIn("HTTP 500", out["steps"][1]["error"])
        test_chat = self.guest("хочу снять", channel="avito", ext="test:avito:x")
        self.assertIn("test chat", self.poller.debug(test_chat["id"])["error"])

    def test_whoami(self):
        self.fake.guest_says("хочу снять")
        out = self.poller.whoami()
        self.assertTrue(out["ok"], out)
        self.assertEqual([x["ok"] for x in out["steps"]], [True, True, True])
        self.assertEqual(out["account"], {"user_id": "1", "name": "Квартиры Казань", "user_id_from_env": False})
        self.assertEqual(out["steps"][1]["result"]["name"], "Квартиры Казань")          # Avito's own answer
        self.assertEqual(out["steps"][2]["result"]["latest"][0]["guest"], "Мария")
        self.assertNotRegex(json.dumps(out), r"tok\d")                       # the access token is never shown

    def test_whoami_wrong_secret(self):
        poller = av.AvitoPoller(av.AvitoClient("id", "nope", base_url=self.fake.url), self.engine)
        out = poller.whoami()
        self.assertFalse(out["ok"])
        self.assertEqual(len(out["steps"]), 1)
        self.assertIn("did not accept", out["steps"][0]["error"])

    def test_parse_chat_id(self):
        self.assertEqual(av.parse_chat_id("https://www.avito.ru/profile/messenger/channel/u2i-mksF_O96GppIYshxreJ0WA"),
                         "u2i-mksF_O96GppIYshxreJ0WA")
        self.assertEqual(av.parse_chat_id("  u2i-mksF_O96GppIYshxreJ0WA "), "u2i-mksF_O96GppIYshxreJ0WA")
        self.assertEqual(av.parse_chat_id("profile/messenger/channel/u2u-AbC~1?utm=x"), "u2u-AbC~1")
        self.assertEqual(av.parse_chat_id("https://avito.ru/messenger/channel/c1/"), "c1")
        self.assertEqual(av.parse_chat_id(""), "")
        self.assertEqual(av.parse_chat_id("что это?"), "")

    def test_booking_lookup_by_id_for_a_chat_not_in_the_inbox(self):
        out = self.poller.debug_by_avito_id("https://www.avito.ru/profile/messenger/channel/c1")
        self.assertEqual(out["avito_chat_id"], "c1")
        self.assertEqual(out["inbox_chat"], "not in the inbox yet")
        self.assertEqual([x["ok"] for x in out["steps"]], [True, True, True])
        self.assertEqual(out["match"]["matched_booking"]["avito_booking_id"], 2787286890751365056)
        self.assertEqual(self.store.chats(), [])          # looking does not create a chat or answer anybody
        self.assertEqual(self.fake.sent, [])

    def test_booking_json_by_chat_id(self):
        status, out = self.poller.booking_by_chat("https://www.avito.ru/profile/messenger/channel/c1")
        self.assertEqual(status, 200, out)
        self.assertTrue(out["found"])
        self.assertEqual(out["chat_id"], "c1")
        self.assertEqual(out["guest"]["name"], "Мария")
        self.assertEqual(out["listing"]["item_id"], 555)
        self.assertEqual(out["booking"]["id"], 2787286890751365056)
        self.assertEqual(out["booking"]["on_arrival"], 18000 - 4500)
        self.assertEqual(out["booking_raw"]["avito_booking_id"], 2787286890751365056)
        self.assertEqual([b["id"] for b in out["other_bookings"]], [9002])
        self.assertEqual(self.store.chats(), [])
        self.assertEqual(self.poller.booking_by_chat("u2i-doesNotExist")[0], 404)
        self.assertEqual(self.poller.booking_by_chat("  ")[0], 400)

    def test_booking_json_over_http(self):
        from inbox.server import serve
        server = serve(self.engine, "127.0.0.1", 0, avito_poller=self.poller)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            for path in ("/api/avito/booking/c1", "/profile/messenger/channel/c1"):
                with urllib.request.urlopen(base + path, timeout=10) as r:
                    data = json.loads(r.read().decode())
                self.assertEqual(data["booking"]["id"], 2787286890751365056, path)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(base + "/api/avito/booking/u2i-nope", timeout=10)
            self.assertEqual(ctx.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()

    def test_times_and_cancellation_in_booking_json(self):
        status, out = self.poller.booking_by_chat("c1")
        b = out["booking"]
        self.assertEqual((b["check_in_at"], b["check_out_at"]),
                         (CHECK_IN.isoformat() + " 14:00", (CHECK_IN + dt.timedelta(days=4)).isoformat() + " 11:00"))
        self.assertEqual(out["stay_rules"]["check_in_time"], "14:00")
        self.assertFalse(b["cancellation"]["set"])                       # not in Settings yet: said so
        self.assertIn("not set", out["stay_rules"]["cancellation"]["rules"])

        self.config.update({"avito": {"cancellation": {"free_days": 1, "penalty": "first_night"}}})
        c = self.poller.booking_by_chat("c1")[1]["booking"]["cancellation"]
        self.assertEqual(c["free_until"], (CHECK_IN - dt.timedelta(days=1)).isoformat() + " 14:00")
        self.assertTrue(c["free_now"])
        self.assertEqual((c["penalty_after_free_period"], c["cost_if_cancelled_now"], c["refund_if_cancelled_now"]),
                         (4500, 0, 4500))                                  # 18000 / 4 nights; prepaid 4500
        self.assertIn("первой ночи", c["rules"])

        self.config.update({"avito": {"cancellation": {"free_days": 7, "penalty": "percent", "percent": 50}}})
        c = self.poller.booking_by_chat("c1")[1]["booking"]["cancellation"]
        self.assertFalse(c["free_now"])
        self.assertEqual((c["cost_if_cancelled_now"], c["refund_if_cancelled_now"]), (9000, 0))
        with self.assertRaises(ValueError):
            self.config.update({"avito": {"cancellation": {"penalty": "everything"}}})

    def test_rules_reach_qwen_and_saved_chats(self):
        self.poll()
        self.fake.guest_says("хочу снять")
        self.poll()
        chat = self.store.chat_by_external("avito", "c1")
        self.config.update({"avito": {"cancellation": {"free_days": 1, "penalty": "prepayment"}}})
        view = self.engine.chat_view(chat["id"])["context"]                # new rules show without Refresh
        self.assertEqual(view["booking"]["cancellation"]["penalty_after_free_period"], 4500)
        text = av.context_text(view)
        self.assertIn("заезд с 14:00", text)
        self.assertIn("Условия отмены", text)
        self.assertIn("бесплатная отмена до", text)

    def test_order_page_by_chat(self):
        self.fake.guest_says("Здравствуйте")
        out = self.poller.order_page("https://www.avito.ru/profile/messenger/channel/c1")
        d = out["details"]
        self.assertNotIn("error", out)
        self.assertEqual(d["booking"]["id"], 2787286890751365056)
        self.assertEqual(d["order_url"], "https://www.avito.ru/str/order/seller/2787286890751365056")
        self.assertEqual(d["chat_url"], "https://www.avito.ru/profile/messenger/channel/c1")
        self.assertEqual(d["guest"]["phone"], "9001112233")
        self.assertEqual(d["listing"]["title"], "2-к квартира, 54 м²")
        self.assertEqual([m["from"] for m in d["messages"]], ["guest"])
        self.assertEqual([b["id"] for b in d["other_bookings"]], [9002])
        names = [r["name"] for r in out["requests"]]
        self.assertEqual(names[:4], ["Account (who am I)", "Chat", "Bookings of the listing", "Last messages of the chat"])
        failed = [r for r in out["requests"] if not r["ok"]]               # listing details: the fake has none
        self.assertEqual([(r["name"], r["status"]) for r in failed], [("Listing details", 404)])
        self.assertTrue(all("url" in r and "ms" in r for r in out["requests"]))
        self.assertEqual(self.fake.sent, [])

    def test_order_page_by_order_link(self):
        out = self.poller.order_page("https://www.avito.ru/str/order/seller/2787286890751365056")
        d = out["details"]
        self.assertEqual(d["booking"]["id"], 2787286890751365056)
        self.assertEqual(d["listing"]["item_id"], 555)
        self.assertEqual(d["chat_id"], "c1")                                # the guest's chat is found by name
        self.assertIn("error", self.poller.order_page("/str/order/seller/1234567"))
        self.assertIn("error", self.poller.order_page("???"))

    def test_booking_page_is_served(self):
        from inbox.server import serve
        server = serve(self.engine, "127.0.0.1", 0, avito_poller=self.poller)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            for path in ("/booking", "/booking?q=c1", "/str/order/seller/2787286890751365056", "/ui/booking.js"):
                with urllib.request.urlopen(base + path, timeout=10) as r:
                    self.assertEqual(r.status, 200, path)
            with urllib.request.urlopen(base + "/api/avito/order?q=c1", timeout=10) as r:
                self.assertEqual(json.loads(r.read().decode())["details"]["chat_id"], "c1")
        finally:
            server.shutdown()
            server.server_close()

    def test_booking_lookup_unknown_chat(self):
        out = self.poller.debug_by_avito_id("u2i-doesNotExist")
        self.assertFalse(out["steps"][0]["ok"])
        self.assertIn("did not return this chat", out["error"])
        self.assertIn("write an Avito chat id", self.poller.debug_by_avito_id("   ")["error"])

    def test_booking_query_is_wide_and_with_unpaid(self):
        self.poll()
        self.fake.guest_says("хочу снять")
        self.poll()
        q = self.fake.booking_queries[-1]
        self.assertEqual(q["date_start"], (TODAY - dt.timedelta(days=30)).isoformat())
        self.assertEqual(q["date_end"], (TODAY + dt.timedelta(days=365)).isoformat())
        self.assertEqual(q["with_unpaid"], "true")
        self.assertIsNone(self.store.chat_by_external("avito", "c1")["context"].get("error"))

    def test_past_dates_refused_asks_again_from_today(self):
        self.fake.refuse_past = True
        status, out = self.poller.booking_by_chat("c1")
        self.assertEqual(status, 200, out)
        self.assertTrue(out["found"])
        self.assertEqual([q["date_start"] for q in self.fake.booking_queries],
                         [(TODAY - dt.timedelta(days=30)).isoformat(), TODAY.isoformat()])
        self.poller.booking_by_chat("c1")                                   # remembered: no refused request again
        self.assertEqual(self.fake.booking_queries[-1]["date_start"], TODAY.isoformat())
        self.assertEqual(len(self.fake.booking_queries), 3)

    def test_booking_found_by_system_message_when_names_differ(self):
        self.fake.chat["users"][1]["name"] = "Пётр"                        # chat name differs from both contacts
        self.fake.bookings[1]["avito_booking_id"] = 2787286890751399999
        self.fake.guest_says("Бронирование №2787286890751399999 подтверждено", mtype="system", author=0)
        status, out = self.poller.booking_by_chat("c1")
        self.assertEqual(out["booking"]["id"], 2787286890751399999, out)
        self.assertIn("booking number", out["matched_by"])
        self.assertEqual([b["id"] for b in out["other_bookings"]], [2787286890751365056])

    def test_booking_found_by_dates_in_system_message(self):
        self.fake.chat["users"][1]["name"] = "Пётр"
        months = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
                  "ноября", "декабря"]
        out_day = CHECK_IN + dt.timedelta(days=4)
        self.fake.guest_says(f"Новое бронирование: с {CHECK_IN.day} {months[CHECK_IN.month - 1]} "
                             f"по {out_day.day} {months[out_day.month - 1]}", mtype="system", author=0)
        out = self.poller.booking_by_chat("c1")[1]
        self.assertEqual(out["booking"]["id"], 2787286890751365056, out)
        self.assertIn("check-in date", out["matched_by"])

    def test_only_upcoming_booking_is_linked_and_several_are_not_guessed(self):
        self.fake.chat["users"][1]["name"] = "Пётр"
        out = self.poller.booking_by_chat("c1")[1]                          # two upcoming bookings, nothing matches
        self.assertFalse(out["found"])
        self.assertIn("no booking found", out["error"])
        self.fake.bookings.pop()
        out = self.poller.booking_by_chat("c1")[1]
        self.assertEqual(out["booking"]["id"], 2787286890751365056)
        self.assertEqual(out["matched_by"], "the only active/upcoming booking of the listing")

    def test_payment_breakdown(self):
        out = self.poller.booking_by_chat("c1")[1]
        self.assertEqual(out["payment"], {"base_price": 18000, "prepayment": 4500, "safe_deposit": 0,
                                          "remaining_amount": 13500, "total_to_pay_on_checkin": 13500})
        self.assertEqual(out["booking"]["total_to_pay_on_checkin"], 13500)
        self.assertEqual(av.payment_of({"base_price": 20000, "prepayment": 5000, "safe_deposit": 3000}),
                         {"base_price": 20000, "prepayment": 5000, "safe_deposit": 3000,
                          "remaining_amount": 15000, "total_to_pay_on_checkin": 18000})
        self.assertEqual(av.payment_of({"base_price": None, "prepayment": None}),
                         {"base_price": 0, "prepayment": 0, "safe_deposit": 0, "remaining_amount": 0,
                          "total_to_pay_on_checkin": 0})
        v = av.booking_view({"base_price": 9000, "prepayment": 2000, "safe_deposit": 5000})
        self.assertEqual((v["on_arrival"], v["total_to_pay_on_checkin"]), (7000, 12000))
        self.assertIn("итого к оплате при заселении (с залогом): 12000 ₽", av.context_text({"booking": v}))

    def test_booking_details(self):
        self.fake.bookings[0].update(base_price=26180, prepayment=5236)
        out = self.poller.booking_by_chat("https://www.avito.ru/profile/messenger/channel/c1")[1]
        self.assertEqual(out["booking_details"], {
            "chat_id": "c1", "item_id": 555, "avito_booking_id": 2787286890751365056, "guest_name": "Мария",
            "check_in": CHECK_IN.isoformat(), "check_out": (CHECK_IN + dt.timedelta(days=4)).isoformat(),
            "total_price": 26180, "prepayment": 5236, "payout_remainder": 20944, "status": "active"})
        self.assertEqual(av.booking_details("c9", 1, "Олег", None)["payout_remainder"], None)
        self.fake.guest_says("Здравствуйте")
        self.poll()
        ctx = self.store.chat_by_external("avito", "c1")["context"]
        self.assertEqual(ctx["booking_details"]["payout_remainder"], 20944)

    def test_raw_bookings_json_is_logged(self):
        with self.assertLogs("inbox.avito", level="DEBUG") as logs:
            self.client.bookings(555)
        self.assertTrue(any("/items/555/bookings" in line and "2787286890751365056" in line for line in logs.output))

    def test_booking_hints(self):
        today = dt.date(2026, 11, 25)
        msgs = [{"type": "system", "content": {"text": "Бронь 2787286890751365056: заезд 12.12.2026, выезд 15.12, "
                                                        "телефон +7 (900) 111-22-33"}},
                {"type": "system", "content": {"text": "Даты: 3–5 января"}},
                {"type": "text", "content": {"text": "мой номер 1234567, 01.01.2027"}}]          # not a system message
        h = av.booking_hints(msgs, today)
        self.assertEqual(h["booking_ids"], ["2787286890751365056"])
        self.assertEqual(h["phones"], ["9001112233"])
        self.assertEqual(h["dates"], ["2026-12-12", "2026-12-15", "2027-01-03", "2027-01-05"])

    def test_order_page_details(self):
        self.config.update({"avito": {"check_in_time": "15:00", "check_out_time": "11:00"}})
        self.poll()
        self.fake.guest_says("хочу снять")
        self.poll()
        b = self.store.chat_by_external("avito", "c1")["context"]["booking"]
        self.assertEqual((b["check_in"], b["check_in_time"], b["check_out_time"]), (CHECK_IN.isoformat(), "15:00", "11:00"))
        self.assertEqual((b["price"], b["total_for_buyer"], b["prepaid"], b["commission"], b["owner_amount"], b["on_arrival"]),
                         (18000, 17500, 4500, 500, 4000, 13500))
        text = av.context_text(self.store.chat_by_external("avito", "c1")["context"])
        self.assertIn(f"заезд {CHECK_IN.isoformat()} с 15:00", text)
        self.assertIn("доплата при заселении: 13500 ₽", text)

    def test_lookup_by_order_link(self):
        self.assertEqual(av.parse_order_id("https://www.avito.ru/str/order/seller/2787286890751365056"), "2787286890751365056")
        self.assertEqual(av.parse_order_id("/str/order/seller/2787286890751365056?x=1"), "2787286890751365056")
        self.assertEqual(av.parse_order_id("2787286890751365056"), "2787286890751365056")
        self.assertEqual(av.parse_order_id("u2i-abc"), "")
        out = self.poller.debug_by_avito_id("/str/order/seller/2787286890751365056")
        self.assertEqual(out["match"]["matched_booking"]["avito_booking_id"], 2787286890751365056)
        self.assertEqual(out["match"]["listing"]["item_id"], 555)
        self.assertEqual(out["match"]["matched_view"]["on_arrival"], 13500)
        self.assertEqual(out["listings_checked"], 2)
        self.assertTrue(all(x["ok"] for x in out["steps"]))
        missing = self.poller.debug_by_avito_id("/str/order/seller/111111111")
        self.assertIn("was not found in 2 listings", missing["error"])

    def test_wrong_secret(self):
        bad = av.AvitoClient("id", "nope", base_url=self.fake.url)
        with self.assertRaises(av.SendError):
            bad.chats()

    def test_load_env(self):
        path = self.tmp / ".env"
        path.write_text("# comment\nAVITO_CLIENT_ID=abc\nAVITO_CLIENT_SECRET=\"s e c\"\nEMPTY=\n", encoding="utf-8")
        for k in ("AVITO_CLIENT_ID", "AVITO_CLIENT_SECRET"):
            os.environ.pop(k, None)
        try:
            av.load_env(path)
            self.assertEqual(os.environ["AVITO_CLIENT_SECRET"], "s e c")
            self.assertIsNotNone(av.AvitoClient.from_env())
        finally:
            for k in ("AVITO_CLIENT_ID", "AVITO_CLIENT_SECRET"):
                os.environ.pop(k, None)


if __name__ == "__main__":
    unittest.main()
