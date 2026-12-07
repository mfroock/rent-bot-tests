"""Run from the operator_chat folder:  python -m unittest tests.test_learn"""
import json
import shutil
import unittest

from inbox import learn
from tests.test_inbox import Base, ScriptedQwen
from workflow_builder.store import load_scheme

PAID_BY_AI = json.dumps({"event": "immediate_payment", "reason": "the guest paid"})


class LearnTests(Base):
    def scheme_path(self):
        return self.tmp / "schemes" / "zaselenie.json"

    def test_every_guest_message_is_logged_with_its_phase(self):
        self.guest("Здравствуйте, бронь готова")
        self.guest("абракадабра")
        turns = self.store.turns()
        self.assertEqual([t["outcome"] for t in turns], ["understood", "not_understood"])
        self.assertEqual(turns[0]["state"], "created")
        self.assertEqual(turns[0]["event"], "booking_ready")
        self.assertEqual(turns[1]["state"], turns[0]["state_after"])
        self.assertTrue(turns[1]["message_id"])
        self.assertIn("stay_two_plus", turns[0]["facts"])      # facts are kept, to check the message again later

    def test_ai_choice_becomes_a_checked_rule_and_a_tester_phrase(self):
        self.config.update({"ai_mode": "help"})
        self.engine = self.make_engine(ScriptedQwen(PAID_BY_AI))
        self.guest("Здравствуйте, бронь готова", ext="1")
        self.guest("бабки скинул!", ext="2")                       # the rules miss it, the AI chose the step
        scheme = load_scheme(self.scheme_path())
        r = learn.collect(self.store, scheme)
        miss = r["misses"][0]
        self.assertEqual((miss["outcome"], miss["meant"], miss["status"]), ("ai_corrected", "immediate_payment", "STILL MISSED"))
        text = learn.format_report(r, self.scheme_path(), 0)
        self.assertIn("GRAPH 1. WHERE THE BOT STILL NEEDS HELP", text)
        self.assertIn('GUEST: "бабки скинул!"', text)

        cands = learn.rule_candidates(r, scheme)
        self.assertEqual([(c["event"], c["rule"]) for c in cands], [("immediate_payment", "бабки скинул")])
        added, skipped = learn.add_rules(self.scheme_path(), cands, self.store.turns())
        self.assertEqual((len(added), skipped), (1, []))
        self.assertIn("бабки скинул", {e["id"]: e for e in load_scheme(self.scheme_path())["events"]}["immediate_payment"]["match"])
        self.assertTrue(list((self.tmp / "schemes").glob("zaselenie_before_learn_*.json")))          # a copy was kept
        again = learn.collect(self.store, load_scheme(self.scheme_path()))
        self.assertTrue(again["misses"][0]["status"].startswith("FIXED"))

        phrases = self.tmp / "phrases.json"
        self.assertEqual(learn.add_phrases(phrases, r), 1)
        self.assertEqual(learn.add_phrases(phrases, r), 0)                                         # no duplicates
        self.assertEqual(json.loads(phrases.read_text("utf-8"))["immediate_payment"], ["бабки скинул!"])

    def test_a_rule_that_would_change_understood_messages_is_skipped(self):
        self.guest("бронь готова оплатил")                        # understood by the rules as booking_ready
        understood = self.store.turns()[0]
        self.assertEqual(understood["event"], "booking_ready")
        # a (bad) rule that would make its own message "paying" but also steal the message understood above
        cands = [{"event": "immediate_payment", "rule": "бронь готова оплатил", "turn": dict(understood)}]
        added, skipped = learn.add_rules(self.scheme_path(), cands, self.store.turns())
        self.assertEqual(added, [])
        self.assertIn("would change 1 message", skipped[0][1])
        self.assertNotIn("бронь готова оплатил",
                         {e["id"]: e for e in load_scheme(self.scheme_path())["events"]}["immediate_payment"]["match"])

    def test_manager_answers_are_listed(self):
        chat = self.guest("бронь готова")
        self.engine.set_mode(chat["id"], "manager")
        self.guest("а можно с собакой?")
        self.engine.manager_send(chat["id"], "Да, можно")
        r = learn.collect(self.store, load_scheme(self.scheme_path()))
        self.assertEqual([(m["text"], m["answer"]) for m in r["manager"]], [("а можно с собакой?", "Да, можно")])

    def test_command_writes_report(self):
        self.guest("абракадабра")
        out = self.tmp / "learn.txt"
        code = learn.main(["--data", str(self.tmp), "--scheme", str(self.scheme_path()), "-o", str(out)])
        self.assertEqual(code, 0)
        self.assertIn("LEARN FROM REAL CHATS", out.read_text("utf-8"))

    def test_empty_log(self):
        text = learn.format_report(learn.collect(self.store, load_scheme(self.scheme_path())), self.scheme_path(), 0)
        self.assertIn("Nothing logged yet", text)


if __name__ == "__main__":
    unittest.main()
