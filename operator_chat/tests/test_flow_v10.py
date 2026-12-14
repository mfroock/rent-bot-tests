"""Scheme version 10 through the inbox Engine, with fake checkers (no models, no real photos: a 1x1 PNG):
passport photo -> auto-approved -> instruction + payment text -> receipt photo -> new_state_51 -> receipt check ->
"Оплата получена", then it waits for questions; a receipt below the debt waits for the owner (approve -> ready, decline -> retry)."""
from __future__ import annotations

import base64

from tests.test_doc_check import GOOD, PNG, CheckBase, FakeChecker, receipt
from tests.test_reviews import OTHER, PASSPORT

PHOTO = "data:image/png;base64," + base64.b64encode(PNG).decode()
PAY, CHECK = "new_state_6", "new_state_51"


class FlowV10Tests(CheckBase):
    def settle(self):
        for t in list(self.engine.doc_check.threads):
            t.join(10)
        self.engine.wait_idle()

    def photo_in(self, cid):
        chat = self.store.chat(cid)
        self.engine.incoming(chat["channel"], chat["external_id"], "Anna", "", PHOTO)
        self.engine.wait_idle()
        self.settle()

    def debt(self, cid, amount):
        self.engine._save_debt(cid, {"checked": "2026-11-29T10:00:00", "query": {"address": "x", "date": "y"},
                                     "result": {"ok": True, "debt": amount, "debt_text": f"{amount} ₽"}})

    def bot_texts(self, cid):
        return [m["text"] for m in self.store.messages(cid) if m["sender"] in ("bot", "ai")]

    def to_receipt_step(self, debt=3000):
        """Passport photo -> fake GOOD -> auto-approved; then the guest's receipt photo -> new_state_51."""
        cid = self.chat_in(OTHER)
        self.engine.answer(cid, None, None, event="run_passport_reader")
        self.assertEqual(self.state(cid), PASSPORT)
        self.fake(GOOD)
        self.photo_in(cid)
        self.assertEqual(self.state(cid), "v11_wait_onsite")         # v11: no codes before «я на месте»
        self.assertFalse([t for t in self.bot_texts(cid) if "Инструкция по заселению" in t])
        chat = self.store.chat(cid)
        self.engine.incoming(chat["channel"], chat["external_id"], "Anna", "я на месте")
        self.engine.wait_idle()
        self.settle()
        self.assertEqual(self.state(cid), PAY)                       # instruction, then the payment step
        texts = self.bot_texts(cid)
        instr = [i for i, t in enumerate(texts) if "Инструкция по заселению" in t]
        pay = [i for i, t in enumerate(texts) if "7 минут" in t]
        self.assertTrue(instr and pay, texts)
        self.assertEqual(instr[0], pay[0])                           # one message: the instruction, then the payment
        self.assertLess(texts[pay[0]].index("Инструкция по заселению"), texts[pay[0]].index("7 минут"))
        self.debt(cid, debt)
        return cid

    def test_texts_of_one_turn_are_one_message(self):
        from inbox.engine import join_messages
        self.assertEqual(join_messages([]), [])
        self.assertEqual(join_messages(["a", "b", "c"]), ["a b c"])
        self.assertEqual(join_messages(["a\nb", "c"]), ["a\nb\n\nc"])
        self.assertEqual(join_messages(["x" * 990, "y" * 20]), ["x" * 990, "y" * 20])     # Avito cuts after 1000

    def test_full_flow_clean_receipt_is_ready_to_check_in(self):
        cid = self.to_receipt_step()
        before = len(self.bot_texts(cid))
        f = self.fake(receipt(3000))
        self.photo_in(cid)
        self.assertEqual(f.kinds, ["receipt"])
        [r] = self.engine.reviews.list()                             # approved by itself: only left to look at
        self.assertEqual((r["kind"], len(r["photos"])), ("file", 2))
        new = "\n".join(self.bot_texts(cid)[before:])
        self.assertIn("Оплата получена", new)
        self.assertNotIn("заселяться", new)                          # then the bot just waits for questions
        self.assertNotIn("вопрос", new)
        self.assertNotIn("Инструкция по заселению", new)             # no second instruction
        self.assertEqual(self.state(cid), "new_state_18")

    def test_receipt_below_debt_waits_then_owner_approves(self):
        cid = self.to_receipt_step(debt=5000)
        before = len(self.bot_texts(cid))
        self.fake(receipt(3000))
        self.photo_in(cid)
        self.assertEqual(self.state(cid), CHECK)
        [r] = [x for x in self.engine.reviews.list() if x["kind"] != "file"]
        self.assertEqual(r["kind"], "receipt")
        self.assertIn("less than the debt", r["check"]["text"])
        self.assertNotIn("Оплата получена", "\n".join(self.bot_texts(cid)[before:]))
        out = self.engine.reviews.decide(r["id"], True)
        self.assertTrue(out["approved"])
        self.engine.wait_idle()
        self.assertIn("Оплата получена", "\n".join(self.bot_texts(cid)[before:]))
        self.assertEqual(self.state(cid), "new_state_18")

    def test_receipt_below_debt_owner_declines_guest_is_asked_again(self):
        cid = self.to_receipt_step(debt=5000)
        before = len(self.bot_texts(cid))
        self.fake(receipt(3000))
        self.photo_in(cid)
        [r] = [x for x in self.engine.reviews.list() if x["kind"] != "file"]
        out = self.engine.reviews.decide(r["id"], False)
        self.assertFalse(out["approved"])
        self.engine.wait_idle()
        self.assertEqual(self.state(cid), "v10_receipt_retry")
        new = "\n".join(self.bot_texts(cid)[before:])
        self.assertIn("пришлите чек ещё раз", new)
        self.assertNotIn("Оплата получена", new)
