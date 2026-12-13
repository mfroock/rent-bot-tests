"""VERSION 13 (schemes/zaselenie.json): the codes only after «я на месте», for any number of nights; the AI too.
From rent_workflow_studio:  python -m unittest workflow_builder.tests.test_scheme_v13"""
import itertools
import json
import unittest
from pathlib import Path

from workflow_builder import answers_file, live
from workflow_builder.chat import _live_text, new_session, run_turn
from workflow_builder.schema import validate

SCHEME = json.loads(Path(__file__).resolve().parents[2].joinpath("schemes", "zaselenie.json").read_text(encoding="utf-8"))
DATA = {"nights": 1, "debt": 3000, "checkin": "Ключи в сейфе", "codes": "дверь 4821", "wifi": "w / 1"}


class CodesOnlyOnSite(unittest.TestCase):
    def test_validates(self):
        self.assertTrue(validate(SCHEME).ok)

    def test_every_arrow_into_a_code_text_needs_the_arrival(self):
        secret = {s["id"] for s in SCHEME["states"] if "{codes}" in (s.get("say") or "")}
        self.assertEqual(secret, {"new_state_17", "v9_instruction"})
        self.assertFalse([t["id"] for t in SCHEME["transitions"] if "{codes}" in (t.get("say") or "")])
        for t in SCHEME["transitions"]:
            if t["to"] in secret and t["from"] != t["to"]:
                self.assertTrue(t.get("guard") == "arrival_confirmed" or (t.get("set_facts") or {}).get("arrival_confirmed"), t["id"])

    def test_no_step_from_any_phase_sends_codes_before_arrival(self):
        """Every phase x every step x nights x debt x documents: the codes never come out without the arrival."""
        events = {s["id"]: {t["event"] for t in SCHEME["transitions"] if t["from"] == s["id"]} for s in SCHEME["states"]}
        n = 0
        for nights, debt, docs in itertools.product((1, 3), (0, 3000, -1), (False, True)):
            data = {**DATA, "nights": nights, "debt": debt}
            for state, evs in events.items():
                for ev in evs - {"guest_on_site"}:
                    session = new_session(SCHEME, data=data)
                    session["state"] = state
                    if docs:
                        session["facts"].update(passport_present=True, passport_missing=False, receipt_present=True, receipt_missing=False)
                    out = run_turn(SCHEME, session, event=ev)
                    n += 1
                    if not out["session"]["facts"].get("arrival_confirmed"):
                        self.assertNotIn("4821", " ".join(out["messages"]), (state, ev, nights, debt))
        self.assertGreater(n, 3000)

    def test_one_night_waits_for_arrival_then_gets_codes(self):
        session = new_session(SCHEME, data=DATA)
        session["state"] = "new_state_60"
        session["facts"].update(passport_present=True, receipt_present=True)
        out = run_turn(SCHEME, session, event="auto_send_full_instruction_2")
        self.assertEqual(out["session"]["state"], "v11_wait_onsite_paid")
        self.assertNotIn("4821", " ".join(out["messages"]))
        out = run_turn(SCHEME, out["session"], message="буду через 20 минут")
        self.assertNotIn("4821", " ".join(out["messages"]))
        out = run_turn(SCHEME, out["session"], message="я на месте")
        self.assertIn("4821", " ".join(out["messages"]))

    def test_the_ai_prompt_has_no_codes_before_arrival(self):
        session = new_session(SCHEME, data=DATA)
        session["facts"]["passport_present"] = True
        self.assertNotIn("4821", _live_text(SCHEME, session))
        self.assertNotIn("w / 1", _live_text(SCHEME, session))
        session["facts"]["arrival_confirmed"] = True
        self.assertIn("4821", _live_text(SCHEME, session))
        self.assertIn("4821", live.describe(SCHEME, DATA))


class AnswersFile(unittest.TestCase):
    def test_round_trip_changes_nothing(self):
        for crlf in (False, True):
            text = answers_file.export(SCHEME)
            out, report = answers_file.apply(SCHEME, "﻿" + (text.replace("\n", "\r\n") if crlf else text))
            self.assertEqual((out, report), (SCHEME, {"changed": [], "problems": []}))

    def test_an_edit_changes_every_place(self):
        old = "По вашей брони задолженности нет."
        text = answers_file.export(SCHEME)
        self.assertEqual(text.count(old), 1)
        out, report = answers_file.apply(SCHEME, text.replace(old, "Доплаты нет.\n\nВсё оплачено."))
        self.assertEqual(report["problems"], [])
        says = [t.get("say") for t in out["transitions"]]
        self.assertNotIn(old, says)
        self.assertEqual(says.count("Доплаты нет.\n\nВсё оплачено."), [t.get("say") for t in SCHEME["transitions"]].count(old))
        self.assertTrue(validate(out).ok)

    def test_bad_edits_are_refused(self):
        old = "По вашей брони задолженности нет."
        text = answers_file.export(SCHEME)
        for new in ("", "Код {codes}", "Долг {nope}"):
            out, report = answers_file.apply(SCHEME, text.replace(old, new))
            self.assertEqual(out, SCHEME, new)
            self.assertEqual(len(report["problems"]), 1, new)
        for bad in ("hello", "�"):
            with self.assertRaises(ValueError):
                answers_file.apply(SCHEME, bad)


if __name__ == "__main__":
    unittest.main()
