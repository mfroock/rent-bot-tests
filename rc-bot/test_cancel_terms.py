"""Cancellation terms from the booking site (no browser needed). Run in rc-bot:  python -m unittest test_cancel_terms"""
import sys
import types
import unittest

if "playwright" not in sys.modules:                      # the parser does not need the browser
    pw, api = types.ModuleType("playwright"), types.ModuleType("playwright.sync_api")
    api.TimeoutError, api.sync_playwright = Exception, None
    sys.modules.update({"playwright": pw, "playwright.sync_api": api})

import rc_debt  # noqa: E402


def card(*fields):
    return {"external": {"fields": [{"title": t, "value": v} for t, v in fields]}}


class CancelTermsTest(unittest.TestCase):
    def test_non_refundable_tariff(self):
        t = rc_debt.cancel_terms(card(("Rate(Тариф)", "Невозвратный"), ("Дата бронирования", "25 ноября 2026 года"),
                                      ("Сумма", "5000"), ("Примечания", "личное")), "2026-12-01")
        self.assertEqual((t["refundable"], t["rate"], t["free_cancel_until"]), (False, "Невозвратный", None))
        self.assertNotIn("личное", str(t))                     # only the terms, never other fields

    def test_deadlines(self):
        f = rc_debt.cancel_terms
        self.assertEqual(f(card(("Условия отмены", "Бесплатная отмена за 3 дня до заезда")), "2026-12-10", "15:00")
                         ["free_cancel_until"], "2026-12-07T15:00")
        self.assertEqual(f(card(("Правила отмены", "Бесплатная отмена до 05.12.2026 12:00")), "2026-12-10")
                         ["free_cancel_until"], "2026-12-05T12:00")
        self.assertEqual(f(card(("Отмена", "Бесплатная отмена за 24 часа")), "2026-12-10", "14:00")
                         ["free_cancel_until"], "2026-12-09T14:00")

    def test_penalty_and_deposit_texts_are_not_free(self):
        f = lambda *fs: rc_debt.cancel_terms(card(*fs), "2026-12-10", "14:00")
        self.assertIsNone(f(("Условия отмены", "Штраф 100% при отмене менее чем за 3 дня до заезда"))["refundable"])
        self.assertIsNone(f(("Условия отмены", "Штраф с 05.12.2026"))["refundable"])
        self.assertIsNone(f(("Дата отмены", "05.12.2026"))["refundable"])
        self.assertIsNone(f(("Возврат депозита", "не возвращается при порче"))["refundable"])
        self.assertEqual(f(("Условия отмены", "Бесплатная отмена за 24 часа; невозвратный депозит"))
                         ["free_cancel_until"], "2026-12-09T14:00")
        self.assertEqual(f(("Corporate", "Иванов"))["rate"], "")                   # not a tariff field
        t = f(("Условия отмены", "Бесплатная отмена не позднее чем за 2 дня. Позже — штраф 50%"))
        self.assertEqual((t["refundable"], t["free_cancel_until"]), (True, "2026-12-08T14:00"))

    def test_unknown(self):
        t = rc_debt.cancel_terms(card(("Rate(Тариф)", "Стандартный")), "2026-12-10")
        self.assertIsNone(t["refundable"])
        self.assertEqual(rc_debt.cancel_terms({}, "2026-12-10")["refundable"], None)


if __name__ == "__main__":
    unittest.main()
