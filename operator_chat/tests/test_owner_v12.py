"""Owner rules v12: settings, placeholders, deposit tiers, apartment fields, payment per chat, stay messages."""
from __future__ import annotations

import datetime as dt
import json
import threading
import urllib.error
import urllib.request

from inbox import owner_facts
from inbox.apartments import Apartments, live_values, prompt_text
from inbox.server import serve
from inbox.stay import MOSCOW
from tests.test_apartments import FULL
from tests.test_inbox import Base

TIERS = [{"max_nights": 1, "amount": 5000}, {"max_nights": 2, "amount": 3000}]
DEFAULT_TIERS = [{"max_nights": 2, "amount": 3000}]           # fewer than 3 days: 3000 ₽
PLACEHOLDER_TEXT = "ТЕЛ {admin_phone} | ОПЛАТА {payment_method} | ЗАЛОГ {deposit} | ЧАСЫ {work_hours}"


def ctx(nights=None, check_out=None, status="confirmed", **extra):
    b = {"status": status}
    if nights:
        b["nights"] = nights
    if check_out:
        b["check_out"] = check_out
    return {"source": "avito", "booking": b, "matched_by": "booking number", **extra}


class ConfigTests(Base):
    def test_defaults(self):
        c = self.config.get()
        self.assertEqual(c["admin_phone"], "")
        self.assertEqual(c["work_hours"], {"from": "08:00", "to": "24:00"})
        self.assertEqual(c["payment"], {"default_method": "", "methods": ["Перевод по СБП", "Перевод на карту"]})
        self.assertEqual(c["arrival"], {"wait": True, "start_time": "10:00"})
        self.assertEqual(c["deposit"]["tiers"], DEFAULT_TIERS)
        self.assertEqual((c["avito"]["check_in_time"], c["avito"]["check_out_time"]), ("14:00", "11:00"))
        self.assertTrue(c["stay_messages"]["enabled"])
        self.assertEqual(c["stay_messages"]["review_after_hours"], 3)

    def test_valid_changes_are_saved_and_tiers_replace(self):
        self.config.update({"admin_phone": " +7 900 111 ", "work_hours": {"to": "23:30"},
                            "payment": {"default_method": "СБП на +7 900"}, "deposit": {"tiers": [{"max_nights": 3, "amount": 0}]}})
        c = self.config.get()
        self.assertEqual((c["admin_phone"], c["work_hours"]["to"], c["work_hours"]["from"]), ("+7 900 111", "23:30", "08:00"))
        self.assertEqual(c["deposit"]["tiers"], [{"max_nights": 3, "amount": 0}])        # replaced, not merged
        self.config.update({"deposit": {"tiers": []}})
        self.assertEqual(self.config.get()["deposit"]["tiers"], [])
        from inbox.config import Config
        self.assertEqual(Config(self.config.path).get()["deposit"]["tiers"], [])         # and kept on disk

    def test_validation(self):
        bad = [{"admin_phone": 5}, {"admin_phone": "1" * 51}, {"work_hours": {"from": "8am"}}, {"work_hours": {"to": "25:00"}},
               {"work_hours": "08:00"}, {"payment": {"default_method": 1}}, {"payment": {"default_method": "x" * 501}},
               {"deposit": {"tiers": "5000"}}, {"deposit": {"tiers": [{"max_nights": 1.5, "amount": 5}]}},
               {"deposit": {"tiers": [{"max_nights": 2, "amount": 1}, {"max_nights": 1, "amount": 2}]}},
               {"deposit": {"tiers": [{"max_nights": 1, "amount": 1}, {"max_nights": 1, "amount": 2}]}},
               {"deposit": {"tiers": [{"max_nights": 0, "amount": 1}]}}, {"deposit": {"tiers": [{"max_nights": 1, "amount": -1}]}},
               {"deposit": {"tiers": [{"max_nights": True, "amount": 1}]}},
               {"deposit": {"tiers": [{"max_nights": n, "amount": 1} for n in range(1, 22)]}},
               {"stay_messages": {"enabled": "yes"}}, {"stay_messages": {"review_after_hours": -1}},
               {"stay_messages": {"check_out_text": " "}}]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.config.update(change)
        self.assertEqual(self.config.get()["deposit"]["tiers"], DEFAULT_TIERS)            # nothing half-saved
        self.config.update({"deposit": {"tiers": [{"max_nights": n, "amount": 1} for n in range(1, 21)]}})   # 20 is fine


class FactsTests(Base):
    def set_instructions(self, text=PLACEHOLDER_TEXT):
        path = self.tmp / "schemes" / "zaselenie.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["ai_instructions"] = text
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_deposit_tiers(self):
        self.assertEqual(owner_facts.deposit_for(TIERS, 1), "5000 ₽")
        self.assertEqual(owner_facts.deposit_for(TIERS, 2), "3000 ₽")
        self.assertEqual(owner_facts.deposit_for(TIERS, 3), "не нужен")
        self.assertEqual(owner_facts.deposit_for(TIERS, 30), "не нужен")
        self.assertIsNone(owner_facts.deposit_for(TIERS, None))
        text = owner_facts.deposit_text(TIERS, None)                                      # unknown nights: all the tiers
        for part in ("на 1 ночь — 5000 ₽", "до 2 ночей — 3000 ₽", "от 3 ночей залог не нужен"):
            self.assertIn(part, text)
        self.assertEqual(owner_facts.deposit_text([], None), "не нужен")

    def test_placeholders_filled_in_instructions(self):
        self.set_instructions()
        self.config.update({"admin_phone": "+7 900 111-22-33", "payment": {"default_method": "СБП на +7 900"}})
        text = self.engine.scheme(ctx(nights=1))["ai_instructions"]
        self.assertIn("ТЕЛ +7 900 111-22-33 | ОПЛАТА СБП на +7 900 | ЗАЛОГ 3000 ₽ | ЧАСЫ с 08:00 до 24:00", text)
        self.assertNotIn("{deposit}", text)
        self.assertIn("ЗАЛОГ 3000 ₽", self.engine.scheme(ctx(nights=2))["ai_instructions"])
        self.assertIn("ЗАЛОГ не нужен", self.engine.scheme(ctx(nights=4))["ai_instructions"])
        self.assertIn("до 2 ночей — 3000 ₽", self.engine.scheme(None)["ai_instructions"])   # nights unknown

    def test_empty_phone_and_payment_and_chat_override(self):
        self.set_instructions()
        text = self.engine.scheme(None)["ai_instructions"]
        self.assertIn("ТЕЛ уточнит администратор | ОПЛАТА уточнит администратор", text)
        self.config.update({"payment": {"default_method": "СБП"}, "work_hours": {"from": "09:00", "to": "22:00"}})
        text = self.engine.scheme(ctx(payment_method="перевод на карту"))["ai_instructions"]
        self.assertIn("ОПЛАТА перевод на карту", text)
        self.assertIn("ЧАСЫ с 09:00 до 22:00", text)
        self.assertIn("ОПЛАТА СБП", self.engine.scheme(ctx())["ai_instructions"])

    def test_live_data_ids(self):
        scheme = self.engine.load_base_scheme()
        scheme["variables"] = scheme.get("variables", []) + [
            {"id": i, "name": i, "type": "text", "default": ""} for i in ("admin_phone", "payment_method", "deposit", "work_hours")]
        self.config.update({"admin_phone": "+7 1"})
        data = self.engine.turn_data(scheme, ctx(nights=2))
        self.assertEqual((data["admin_phone"], data["deposit"], data["work_hours"]), ("+7 1", "3000 ₽", "с 08:00 до 24:00"))
        self.assertEqual(data["payment_method"], "уточнит администратор")


class RobustnessTests(Base):
    def test_bad_hand_edited_config_never_breaks_the_instructions(self):
        data = self.config.get()
        data["deposit"] = {"tiers": [{"max_nights": "x"}, 5]}
        data["work_hours"] = "08-24"
        data["payment"] = None
        data["admin_phone"] = None
        self.config.get = lambda: data
        vals = owner_facts.values(data, ctx(nights=1))
        self.assertEqual(vals, {k: "уточнит администратор" for k in vals})
        self.engine.scheme(ctx(nights=1))                                                   # does not raise
        data["deposit"] = None
        self.assertEqual(owner_facts.values(data, None)["deposit"], "не нужен")


class DepositLineTests(Base):
    """The deposit in the payment texts: 3000 ₽ for fewer than 3 days, nothing for longer or unknown stays."""

    def say(self, state, nights):
        from workflow_builder import live
        scheme = self.engine.load_base_scheme()
        data = self.engine.turn_data(scheme, ctx(nights=nights) if nights else None)
        text = next(s["say"] for s in scheme["states"] if s["id"] == state)
        warned = self.engine._empty_fields(scheme, data, {"steps": [{"from": "a", "to": state}]})
        return live.fill(text, scheme, data), [w for w in warned if "deposit_line" in w]

    def test_by_nights(self):
        for state in ("new_state_5", "new_state_6", "v10_no_rest"):
            for nights in (1, 2):
                self.assertIn("Залог: 3000 ₽.", self.say(state, nights)[0], (state, nights))
            for nights in (3, 10, None):
                text, warned = self.say(state, nights)
                self.assertNotIn("алог", text, (state, nights))
                self.assertEqual(warned, [])
                self.assertNotIn("{", text)
                self.assertNotIn("  ", text)
                self.assertNotIn(" \n", text)
                self.assertEqual(text, text.rstrip())

    def test_broken_settings_say_nothing(self):
        self.assertEqual(owner_facts.deposit_line({"deposit": {"tiers": [5]}}, 1), "")


class AddressLineTests(Base):
    def test_built_from_non_empty_parts(self):
        from inbox.apartments import address_line
        full = {"address": "Москва, Ленина 17", "intercom": "15В", "floor": "5", "flat_number": "57"}
        self.assertEqual(address_line(full), "Адрес: Москва, Ленина 17, код домофона 15В, этаж 5, квартира 57.")
        self.assertEqual(address_line({"address": "Ленина 1", "floor": "3"}), "Адрес: Ленина 1, этаж 3.")
        self.assertEqual(address_line({"intercom": "9"}), "Код домофона 9.")
        self.assertEqual(address_line({"address": " "}), "")
        self.assertEqual(address_line(None), "")
        self.assertEqual(live_values({"name": "n", **full})["address_line"], address_line(full))

    def test_no_apartment_is_empty_and_the_owner_is_told(self):
        scheme = self.engine.load_base_scheme()
        scheme["variables"] = scheme.get("variables", []) + [{"id": "address_line", "name": "a", "type": "text", "default": ""}]
        self.assertEqual(self.engine.turn_data(scheme, ctx(nights=1))["address_line"], "")
        data = self.engine.turn_data(scheme, ctx(nights=1))
        scheme["states"] = [{"id": "s", "say": "Вот: {address_line}"}]
        scheme["transitions"] = []
        reasons = self.engine._empty_fields(scheme, data, {"steps": [{"from": "a", "to": "s"}]})
        self.assertEqual(len(reasons), 1)
        self.assertIn("address_line", reasons[0])
        apt = self.engine.apartments.create({**FULL, "intercom": "7"})
        data = self.engine.turn_data(scheme, {**ctx(nights=1), "apartment_id": apt["id"]})
        self.assertTrue(data["address_line"].startswith("Адрес: Москва"))
        self.assertIn("код домофона 7", data["address_line"])


class ApartmentFieldTests(Base):
    def test_round_trip_and_prompt_before_passport(self):
        a = self.engine.apartments.create({**FULL, "intercom": "К1234", "floor": "5", "flat_number": "57", "capacity": "4",
                                           "amenities": "Wi-Fi, утюг, фен"})
        got = self.engine.apartments.find(a["id"])
        self.assertEqual([got[k] for k in ("intercom", "floor", "flat_number", "capacity", "amenities")],
                         ["К1234", "5", "57", "4", "Wi-Fi, утюг, фен"])
        before = prompt_text(got)                                                         # no passport yet
        for part in ("Код домофона: К1234", "Этаж: 5", "Номер квартиры: 57", "Сколько гостей можно (максимум): 4",
                     "Удобства в квартире: Wi-Fi, утюг, фен"):
            self.assertIn(part, before)
        self.assertNotIn("AFTER-CODE", before)
        self.assertEqual(live_values(got)["intercom"], "К1234")
        self.assertEqual(live_values(got)["capacity"], "4")
        self.assertNotIn("codes", live_values(got))                                       # the key box stays after passport
        self.assertIn("Коды доступа: AFTER-CODE", prompt_text(got, passport=True))
        self.assertLess(prompt_text(got, passport=True).index("Код домофона"), prompt_text(got, passport=True).index("Коды доступа"))
        self.assertEqual(self.engine.apartments.update(a["id"], {"floor": "6"})["intercom"], "К1234")   # others kept

    def test_old_file_loads_without_loss(self):
        old = {"general": "G", "apartments": [{"id": "old1", "name": "Старая", "address": "Москва, Ленина 1",
                                                "ai_notes": "N", "codes": "C1", "private_notes": "P", "active": True}]}
        (self.tmp / "apartments.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        apts = Apartments(self.tmp)
        a = apts.find("old1")
        self.assertEqual((a["before_notes"], a["codes"], a["private_notes"], a["intercom"], a["amenities"]), ("N", "C1", "P", "", ""))
        apts.update("old1", {"intercom": "77"})
        self.assertEqual(Apartments(self.tmp).find("old1")["intercom"], "77")
        self.assertEqual(Apartments(self.tmp).find("old1")["codes"], "C1")


class PaymentRouteTests(Base):
    def setUp(self):
        super().setUp()
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def post(self, path, body):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_per_chat_payment_method(self):
        self.config.update({"payment": {"default_method": "СБП"}})
        chat = self.guest("Здравствуйте")
        status, d = self.post(f"/api/chats/{chat['id']}/payment", {"payment_method": " на карту Сбера "})
        self.assertEqual((status, d["payment_method"]), (200, "на карту Сбера"))
        self.assertEqual(self.store.chat(chat["id"])["context"]["payment_method"], "на карту Сбера")
        self.assertEqual(d["chat"]["payment_default"], "СБП")
        self.assertIn("на карту Сбера", owner_facts.values(self.config.get(), self.store.chat(chat["id"])["context"])["payment_method"])
        self.engine.set_context(chat["id"], {"source": "avito", "booking": None})           # an Avito refresh keeps it
        self.assertEqual(self.store.chat(chat["id"])["context"]["payment_method"], "на карту Сбера")
        status, d = self.post(f"/api/chats/{chat['id']}/payment", {"payment_method": ""})
        self.assertEqual(status, 200)
        self.assertNotIn("payment_method", self.store.chat(chat["id"])["context"] or {})
        self.assertEqual(self.post(f"/api/chats/{chat['id']}/payment", {"payment_method": 5})[0], 400)
        self.assertEqual(self.post("/api/chats/9999/payment", {"payment_method": "x"})[0], 404)

    def test_settings_need_the_owner_password(self):
        self.config.update({"owner": {"password": "pw"}})
        status, d = self.put({"admin_phone": "+7 5"})
        self.assertEqual(status, 401)
        self.assertEqual(self.config.get()["admin_phone"], "")
        self.assertEqual(self.put({"admin_phone": ""})[0], 200)                              # unchanged: no password needed

    def put(self, body):
        req = urllib.request.Request(self.url + "/api/settings", data=json.dumps(body).encode(), method="PUT",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())


class StayTests(Base):
    DAY = dt.date(2026, 12, 7)

    def setUp(self):
        super().setUp()
        self.config.update({"ai_mode": "help", "ai_trigger": "auto"})      # the bot answers by itself

    def test_housekeeping_runs_it(self):
        self.config.update({"backup": {"enabled": False}})                                 # never write the real backup folder
        cid = self.chat()
        self.engine.housekeeping(self.at(11, 5))
        self.assertEqual(len(self.bot_texts(cid)), 1)

    def at(self, hour, minute=0, day=None):
        return dt.datetime.combine(day or self.DAY, dt.time(hour, minute), tzinfo=MOSCOW).timestamp()

    def chat(self, check_out="2026-12-07", ext="stay1", **extra):
        c = self.store.upsert_chat("avito", ext, "Anna")
        self.engine.set_context(c["id"], {**ctx(check_out=check_out), **extra})
        return c["id"]

    def bot_texts(self, chat_id):
        return [m["text"] for m in self.store.messages(chat_id) if m["sender"] == "bot"]

    def test_sent_once_at_checkout_time_plus_five_then_review(self):
        cid = self.chat()
        self.engine.stay.run(self.at(11, 4))
        self.assertEqual(self.bot_texts(cid), [])                                          # 11:00 + 5 min not yet
        self.engine.stay.run(self.at(11, 5))
        self.assertEqual(self.bot_texts(cid), ["Подскажите, пожалуйста, вы уже выехали из квартиры?"])
        self.assertEqual(self.sent[-1][1], "stay1")                                        # through the engine's sender
        self.engine.stay.run(self.at(11, 6))
        self.engine.stay.run(self.at(13, 0))
        self.assertEqual(len(self.bot_texts(cid)), 1)                                      # review not yet (3 hours)
        self.engine.stay.run(self.at(14, 5))
        self.engine.stay.run(self.at(14, 6))
        self.engine.stay.run(self.at(18, 0))
        self.assertEqual(self.bot_texts(cid)[1], "Спасибо, что выбрали нас! Будем благодарны за отзыв на Авито.")
        self.assertEqual(len(self.bot_texts(cid)), 2)                                      # each once only

    def test_uses_the_settings_time_and_texts_not_the_stored_booking_time(self):
        self.config.update({"stay_messages": {"check_out_text": "Вы выехали?", "check_out_after_minutes": 10},
                            "avito": {"check_out_time": "12:00"}})
        c = self.store.upsert_chat("avito", "t2", "Anna")
        b = ctx(check_out="2026-12-07")
        b["booking"]["check_out_time"] = "09:00"                                           # a stale stored time
        self.engine.set_context(c["id"], b)
        self.engine.stay.run(self.at(9, 20))
        self.engine.stay.run(self.at(12, 5))
        self.assertEqual(self.bot_texts(c["id"]), [])
        self.engine.stay.run(self.at(12, 10))
        self.assertEqual(self.bot_texts(c["id"]), ["Вы выехали?"])

    def test_moscow_time_whatever_the_server_zone(self):
        cid = self.chat()
        utc = dt.datetime(2026, 12, 7, 8, 5, tzinfo=dt.timezone.utc).timestamp()           # 11:05 in Moscow
        self.engine.stay.run(utc - 120)
        self.assertEqual(self.bot_texts(cid), [])
        self.engine.stay.run(utc)
        self.assertEqual(len(self.bot_texts(cid)), 1)

    def test_late_windows_two_hours_and_a_day(self):
        a = self.chat(ext="late1")
        self.engine.stay.run(self.at(13, 6))                                               # 2 h 1 min after 11:05
        self.assertEqual(self.bot_texts(a), [])
        b = self.chat(ext="late2")
        self.engine.stay.run(self.at(12, 59))                                              # still within 2 h
        self.assertEqual(len(self.bot_texts(b)), 1)
        self.engine.stay.run(self.at(16, 0))                                                # 3 h after the first one
        self.assertEqual(len(self.bot_texts(b)), 2)                                        # review sent
        c = self.chat(ext="late3")
        self.store.set_meta(f"stay:{c}:2026-12-07:checkout", str(self.at(11, 5)))          # first one was handled
        self.engine.stay.run(self.at(14, 6, self.DAY + dt.timedelta(days=1)))              # review 24 h + late
        self.assertEqual(self.bot_texts(c), [])

    def test_a_later_booking_in_the_same_chat_gets_its_messages_again(self):
        cid = self.chat()
        self.engine.stay.run(self.at(11, 5))
        self.assertEqual(len(self.bot_texts(cid)), 1)
        self.engine.set_context(cid, ctx(check_out="2026-12-20"))
        day2 = dt.date(2026, 12, 20)
        self.engine.stay.run(self.at(11, 5, day2))
        self.assertEqual(len(self.bot_texts(cid)), 2)
        self.engine.stay.run(self.at(11, 6, day2))
        self.assertEqual(len(self.bot_texts(cid)), 2)

    def test_unsure_bookings_are_ignored_and_never_fall_back_to_realty(self):
        rc = {"query": {"address": "x", "date": "2026-12-05"}, "result": {"ok": True, "check_in": "2026-12-05", "check_out": "2026-12-07"}}
        weak = self.store.upsert_chat("avito", "weak", "W")
        self.engine.set_context(weak["id"], ctx(check_out="2026-12-07", matched_by="guest name", realty=rc))
        canceled = self.store.upsert_chat("avito", "can", "C")
        self.engine.set_context(canceled["id"], ctx(check_out="2026-12-07", status="canceled", realty=rc))
        self.engine.stay.run(self.at(11, 30))
        for c in (weak, canceled):
            self.assertEqual(self.bot_texts(c["id"]), [])
        # no Avito booking and a realty result for another date than its own query: not sure, skipped
        odd = self.store.upsert_chat("avito", "odd", "O")
        self.engine.set_context(odd["id"], {"source": "avito", "booking": None, "realty": {
            "query": {"address": "x", "date": "2026-12-01"}, "result": {"check_in": "2026-12-05", "check_out": "2026-12-07"}}})
        self.engine.stay.run(self.at(11, 30))
        self.assertEqual(self.bot_texts(odd["id"]), [])

    def test_nothing_without_a_date_for_test_chats_cancelled_or_disabled(self):
        no_date = self.store.upsert_chat("avito", "nd", "A")
        self.engine.set_context(no_date["id"], {"source": "avito", "booking": None})
        test = self.store.upsert_chat("telegram", "test:1", "T")
        self.engine.set_context(test["id"], ctx(check_out="2026-12-07"))
        cancelled = self.store.upsert_chat("avito", "cx", "C")
        self.engine.set_context(cancelled["id"], ctx(check_out="2026-12-07", status="canceled"))
        guessed = self.store.upsert_chat("avito", "gs", "G")
        self.engine.set_context(guessed["id"], ctx(check_out="2026-12-07", matched_by="the only active/upcoming booking"))
        self.engine.stay.run(self.at(12, 0))
        for c in (no_date, test, cancelled, guessed):
            self.assertEqual(self.bot_texts(c["id"]), [])
        self.assertEqual(self.store.notifications(), [])
        off = self.chat(ext="off")
        self.config.update({"stay_messages": {"enabled": False}})
        self.engine.stay.run(self.at(12, 0))
        self.assertEqual(self.bot_texts(off), [])

    def test_old_checkout_is_not_sent_late(self):
        cid = self.chat()
        self.engine.stay.run(self.at(12, 0, self.DAY + dt.timedelta(days=3)))
        self.assertEqual(self.bot_texts(cid), [])

    def test_manual_mode_notifies_once_instead(self):
        self.config.update({"ai_trigger": "manual", "ai_mode": "help"})
        cid = self.chat()
        self.engine.stay.run(self.at(11, 5))
        self.engine.stay.run(self.at(11, 6))
        self.assertEqual(self.bot_texts(cid), [])
        self.assertEqual(self.sent, [])
        notes = [n for n in self.store.notifications() if n["chat_id"] == cid]
        self.assertEqual(len(notes), 1)
        self.assertIn("выехали", notes[0]["text"])
        self.engine.stay.run(self.at(14, 6))
        self.assertEqual(len([n for n in self.store.notifications() if n["chat_id"] == cid]), 2)   # review: once too
        self.engine.stay.run(self.at(15, 0))
        self.assertEqual(len([n for n in self.store.notifications() if n["chat_id"] == cid]), 2)

    def test_ai_off_notifies_and_manager_mode_notifies(self):
        self.config.update({"ai_mode": "off", "ai_trigger": "auto"})
        a = self.chat(ext="a")
        self.engine.stay.run(self.at(11, 5))
        self.assertEqual(self.bot_texts(a), [])
        self.assertEqual(len([n for n in self.store.notifications() if n["chat_id"] == a]), 1)
        self.config.update({"ai_mode": "help"})
        m = self.chat(ext="m")
        self.engine.set_mode(m, "manager")
        self.engine.stay.run(self.at(11, 5))
        self.assertEqual(self.bot_texts(m), [])

    def test_realtycalendar_date_is_used_without_a_booking(self):
        c = self.store.upsert_chat("avito", "rc", "R")
        context = {"source": "avito", "booking": None,
                   "realty": {"query": {"address": "x", "date": "2026-12-05"},
                              "result": {"ok": True, "check_in": "2026-12-05", "check_out": "2026-12-07"}}}
        self.engine.set_context(c["id"], context)
        self.engine.stay.run(self.at(11, 5))
        self.assertEqual(len(self.bot_texts(c["id"])), 1)
