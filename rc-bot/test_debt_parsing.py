"""Pure parsers of rc_debt (no browser needed). Run in rc-bot:  python -m unittest test_debt_parsing"""
import sys
import types
import unittest
from datetime import date

if "playwright" not in sys.modules:                      # the parsers do not need the browser
    pw, api = types.ModuleType("playwright"), types.ModuleType("playwright.sync_api")
    api.TimeoutError, api.sync_playwright = Exception, None
    sys.modules.update({"playwright": pw, "playwright.sync_api": api})

import rc_debt  # noqa: E402


class DebtParsingTest(unittest.TestCase):
    def test_parse_date(self):
        for s, want in (("30.11.2026", date(2026, 11, 30)), ("30.11.26", date(2026, 11, 30)),
                        ("2026-11-30", date(2026, 11, 30)), ("30/11/2026", date(2026, 11, 30)),
                        ("30-11-2026", date(2026, 11, 30)), (" 01.02.2027 ", date(2027, 2, 1))):
            self.assertEqual(rc_debt.parse_date(s), want, s)
        short = rc_debt.parse_date("15.06")                 # no year: the nearest one, never > 180 days back
        self.assertEqual((short.month, short.day), (6, 15))
        self.assertLessEqual((date.today() - short).days, 180)
        for bad in ("завтра", "31.02", "32.13.2026", ""):
            with self.assertRaises(rc_debt.LookupError_, msg=bad):
                rc_debt.parse_date(bad)

    def test_match_score(self):
        f = rc_debt.match_score
        self.assertGreater(f("Ленина 5", "ул. Ленина, д. 5, кв. 12"), 0)
        self.assertGreater(f("ленина5", "Ленина 5"), 0)                    # glued tokens are split
        self.assertGreater(f("Алёшина 3", "Алешина 3"), 0)                  # ё == е
        self.assertGreater(f("Лен 5", "Ленина 5"), 0)                       # word prefix
        self.assertEqual(f("Ленина 6", "Ленина 5"), 0)                      # numbers match exactly
        self.assertEqual(f("Пушкина 5", "Ленина 5"), 0)
        self.assertEqual(f("ул. д.", "Ленина 5"), 0)                        # only stop words
        self.assertGreater(f("Ленина 5", "Ленина 5"), f("Ленина 5", "Ленина 5 кв 7"))  # shorter title wins

    def test_pick_apartment(self):
        apts = [{"title": "Ленина 5"}, {"title": "Ленина 5 кв 7"}, {"title": "Пушкина 10"}]
        self.assertEqual(rc_debt.pick_apartment(apts, "Пушкина 10")["title"], "Пушкина 10")
        self.assertEqual(rc_debt.pick_apartment(apts, "Ленина 5")["title"], "Ленина 5")
        with self.assertRaises(rc_debt.LookupError_):
            rc_debt.pick_apartment(apts, "Тверская 1")
        with self.assertRaises(rc_debt.LookupError_):                     # a tie: ask to clarify
            rc_debt.pick_apartment([{"title": "Ленина 5 кв 1"}, {"title": "Ленина 5 кв 2"}], "Ленина 5")

    def test_pick_event(self):
        ev = [{"id": 1, "begin_date": "2026-11-20", "end_date": "2026-11-25"},
              {"id": 2, "begin_date": "2026-11-25", "end_date": "2026-11-28"}]
        for day, want in ((date(2026, 11, 25), 2), (date(2026, 11, 22), 1), (date(2026, 11, 20), 1),
                          (date(2026, 11, 28), 2), (date(2026, 11, 29), None)):
            got = rc_debt.pick_event(ev, day)
            self.assertEqual(got and got["id"], want, day)

    def test_parse_amount(self):
        for text, want in (("Задолженность: 1 500,00 ₽", 1500.0), ("Задолженность: 1500", 1500.0),
                           ("Задолженность: 1 500 ₽", 1500.0), ("Задолженность: 0 ₽", 0.0),
                           ("Задолженность: 1 500 ₽", 1500.0), ("Задолженность: 1 500,50", 1500.5),
                           ("Задолженность: 1.500,00 ₽", 1500.0), ("Задолженность: 12.345.678,9", 12345678.9),
                           ("Задолженность: -200 ₽", -200.0), ("Долг 100", None), ("", None), (None, None)):
            self.assertEqual(rc_debt.parse_amount(text), want, text)


if __name__ == "__main__":
    unittest.main()
