"""A booking for a later day: only answers until the arrival day, then the check-in starts; the payment list."""
from __future__ import annotations

import datetime as dt

from inbox import arrival, owner_facts
from inbox.stay import MOSCOW
from tests.test_apartments import FULL
from tests.test_inbox import Base, ScriptedQwen


def day(n):
    return (arrival.today() + dt.timedelta(days=n)).isoformat()


def booked(n, **b):
    return {"source": "avito", "matched_by": "booking number",
            "booking": {"status": "active", "check_in": day(n), "nights": 2, **b}}


class ArrivalTests(Base):
    def setUp(self):
        super().setUp()
        self.config.update({"ai_mode": "off", "ai_trigger": "auto", "scheme": "zaselenie", "backup": {"enabled": False}})

    def chat(self, context, ext="a1"):
        c = self.store.upsert_chat("avito", ext, "Anna")
        self.engine.set_context(c["id"], context)
        return c["id"]

    def say(self, cid, text):
        before = len(self.texts(cid))
        self.engine.answer(cid, text, None)
        return self.texts(cid)[before:]

    def texts(self, cid):
        return [m["text"] for m in self.store.messages(cid) if m["sender"] == "bot"]

    def state(self, cid):
        return (self.store.session(cid) or {}).get("state", "created")

    def at(self, hour, n=0):
        return dt.datetime.combine(arrival.today() + dt.timedelta(days=n), dt.time(hour), tzinfo=MOSCOW).timestamp()

    def test_future_booking_only_answers(self):
        cid = self.chat(booked(3))
        for text in ("Здравствуйте, я забронировал", "Приеду в 15:00", "Вопросов нет", "Я оплатил", "Я на месте"):
            said = " ".join(self.say(cid, text)).lower()
            for word in ("паспорт", "чек", "код", "во сколько", "оплат"):
                self.assertNotIn(word, said, text)
            self.assertIn(self.state(cid), arrival.BEFORE, text)
        self.assertEqual(self.say(cid, "а скидку сделаете?"), ["К сожалению, скидок нет: цена в объявлении окончательная."])
        self.assertEqual(self.engine.chat_view(cid)["waits_until"], day(3))

    def test_main_questions_have_ready_answers(self):
        cid = self.chat(booked(3))
        for text, want in (("какой код от двери?", "Коды, пароль Wi-Fi и инструкцию пришлём в день заезда."),
                           ("Во сколько заезд?", "Заезд с 14:00."), ("во сколько заезд", "Заезд с 14:00."), ("до скольки выезд", "Выезд до 11:00."),
                           ("можно с собакой?", "С животными, к сожалению, нельзя."),
                           ("мы с ребёнком, можно?", "С детьми можно."), ("какой залог?", "Залог: 3000 ₽."),
                           ("можно заехать пораньше?", "Ранний заезд возможен, если квартира свободна: это уточнит администратор."),
                           ("Во сколько заезд и можно ли курить?", "Заезд с 14:00. Курить в квартире нельзя.")):
            self.assertEqual(self.say(cid, text), [want], text)
        self.assertEqual(self.say(cid, "какой адрес?"), [])             # unknown: the owner is told instead
        self.assertTrue(self.store.chat(cid)["needs_admin"])
        self.assertEqual(arrival.main_answer("хочу отменить, мы с собакой", {}), "")
        for text in ("Договор заключаете?", "Когда вернёте залог?"):     # not the keys, not the amount
            self.assertEqual(arrival.main_answer(text, {"deposit_line": "Залог: 3000 ₽."}), "", text)
        self.assertEqual(arrival.main_answer("спасибо, до встречи", {}), "")

    def test_cancellation_still_works_before_the_day(self):
        cid = self.chat(booked(3))
        self.say(cid, "Здравствуйте, я забронировал")
        self.say(cid, "хочу отменить бронь")
        self.assertIn(self.state(cid), ("cancelled", "new_state_9"))

    def test_today_unknown_or_switched_off_goes_on(self):
        for i, (context, wait) in enumerate(((booked(0), True), ({"source": "avito"}, True), (booked(3), False))):
            self.config.update({"arrival": {"wait": wait}})
            cid = self.chat(context, f"t{i}")
            self.say(cid, "Здравствуйте, я забронировал")
            self.say(cid, "Приеду в 15:00")
            self.assertNotIn(self.state(cid), arrival.BEFORE)
            self.assertEqual(self.engine.chat_view(cid)["waits_until"], "")

    def test_started_early_on_site_gets_no_codes(self):
        cid = self.chat(booked(2))
        self.engine.answer(cid, None, None, "immediate_payment")
        self.assertEqual(self.state(cid), "new_state")
        self.say(cid, "Я на месте")
        self.assertEqual(self.state(cid), "new_state")

    def test_the_ai_gets_no_secrets_before_the_day(self):
        apt = self.engine.apartments.create({**FULL, "intercom": "15В-77"})
        context = {**booked(3), "apartment_id": apt["id"]}
        full = self.engine.apartments.find(apt["id"])
        prompt = self.engine.scheme(context, False, True)["ai_instructions"]
        data = self.engine.turn_data(self.engine.load_base_scheme(), context, True, True)
        for k in ("intercom", "codes", "wifi", "checkin"):
            if full.get(k):
                self.assertNotIn(full[k], prompt)
                self.assertNotIn(full[k], str(data))
        self.assertTrue(arrival.leaks(full, [f"Домофон {full['intercom']}, проходите"]))
        self.assertFalse(arrival.leaks(full, ["Заезд с 14:00"]))

    def test_arrival_day_starts_once(self):
        self.config.update({"ai_mode": "help"})
        self.engine = self.make_engine(ScriptedQwen(error="cannot reach the assistant"))     # as on a server without Qwen
        cid = self.chat(booked(0))
        self.engine.arrival.run(self.at(9))
        self.assertEqual(self.texts(cid), [])                          # before start_time
        self.engine.arrival.run(self.at(10))
        self.engine.wait_idle()
        self.engine.arrival.run(self.at(11))
        self.engine.wait_idle()
        self.assertEqual(len(self.texts(cid)), 1)
        self.assertIn("день вашего заезда", self.texts(cid)[0])
        self.assertIn("во сколько", self.texts(cid)[0])
        self.assertEqual(self.state(cid), "new_state")

    def test_not_started_for_others(self):
        self.config.update({"ai_mode": "help"})
        ids = [self.chat(booked(0, status="canceled"), "c"), self.chat(booked(0, status="pending"), "p"),
               self.chat(booked(1), "f"), self.chat({**booked(0), "matched_by": "guest name"}, "g")]
        taken = self.chat(booked(0), "m")
        self.engine.set_mode(taken, "manager")
        self.assertEqual(self.engine.arrival.run(self.at(12)), 0)
        for cid in ids + [taken]:
            self.assertEqual(self.texts(cid), [])

    def test_manual_mode_tells_the_operator_once(self):
        self.config.update({"ai_mode": "help", "ai_trigger": "manual"})
        cid = self.chat(booked(0))
        self.assertEqual(self.engine.arrival.run(self.at(12)), 1)
        self.assertEqual(self.engine.arrival.run(self.at(13)), 0)
        self.assertEqual(self.texts(cid), [])


class PaymentListTests(Base):
    def test_list_and_line(self):
        self.config.update({"payment": {"methods": [" СБП ", "", "Наличные", "СБП"]}})
        cid = self.store.upsert_chat("avito", "p", "Anna")["id"]
        self.assertEqual(self.engine.chat_view(cid)["payment_methods"], ["СБП", "Наличные"])
        self.assertEqual(owner_facts.payment_line("СБП"), "Способ оплаты: СБП.")
        self.assertEqual(owner_facts.payment_line(owner_facts.UNKNOWN), "")
        for bad in ({"payment": {"methods": "x"}}, {"payment": {"methods": [1]}}, {"arrival": {"wait": 1}}, {"arrival": {"start_time": "9"}}):
            with self.assertRaises(ValueError):
                self.config.update(bad)
