"""Free cancellation comes from the booking (Avito rules of Settings, the booking site's tariff via RealtyCalendar),
never from the guest. Run from the operator_chat folder:  python -m unittest discover tests"""
import datetime as dt
import unittest

from inbox import avito as av
from inbox import realty as rc

NOW = dt.datetime(2026, 12, 1, 12, 0)
PHONE = "guest's phone in booking.contact.phone"


def rc_context(answer):
    return {"realty": {"query": {"address": "x", "date": "2026-12-05"}, "checked": "2026-12-01T11:00:00",
                       "result": {"ok": True, "debt": 0, **answer}}}


class FreeCancelTests(unittest.TestCase):
    def test_avito_rules_of_settings(self):
        rules = {"free_days": 2, "penalty": "first_night"}
        view = {"check_in": "2026-12-05", "check_in_time": "14:00", "price": 6000, "nights": 2, "prepaid": 0}
        b = {"cancellation": av.cancellation_for({}, view, rules, now=NOW)}
        self.assertEqual(av.free_cancel(b, NOW), 1)                                  # until 03.12 14:00
        self.assertEqual(av.free_cancel(b, dt.datetime(2026, 12, 3, 15, 0)), 0)       # the deadline passed mid-chat
        self.assertEqual(av.scheme_data({"booking": b, "matched_by": PHONE}, NOW)["free_cancel"], 1)
        no_free = {"cancellation": av.cancellation_for({}, view, {"penalty": "full"}, now=NOW)}
        self.assertEqual(av.free_cancel(no_free, NOW), 0)
        self.assertIsNone(av.free_cancel({"cancellation": av.cancellation_for({}, view, {}, now=NOW)}, NOW))
        self.assertNotIn("free_cancel", av.scheme_data({"booking": {}, "matched_by": PHONE}, NOW))        # unknown: the scheme keeps -1

    def test_booking_site_terms(self):
        self.assertEqual(rc.scheme_data(rc_context({"refundable": False}), NOW)["free_cancel"], 0)
        self.assertEqual(rc.scheme_data(rc_context({"refundable": True, "free_cancel_until": "2026-12-03T14:00"}),
                                        NOW)["free_cancel"], 1)
        self.assertEqual(rc.scheme_data(rc_context({"refundable": True, "free_cancel_until": "2026-11-30T14:00"}),
                                        NOW)["free_cancel"], 0)
        self.assertNotIn("free_cancel", rc.scheme_data(rc_context({"refundable": None}), NOW))
        self.assertIn("Невозвратный", rc.context_text(rc_context({"rate": "Невозвратный", "refundable": False,
                                                                  "debt_text": "0 ₽"})))


class AvitoPaymentTests(unittest.TestCase):
    """Avito: the prepayment is paid through Avito, the rest (on_arrival) to the owner at check-in."""

    def test_prepaid_state(self):
        self.assertEqual(av.prepaid_state({"status": "paid", "prepaid": 500, "price": 5000}), 1)
        self.assertEqual(av.prepaid_state({"status": "active", "prepaid": 500, "price": 5000}), 1)
        self.assertEqual(av.prepaid_state({"status": "pending", "prepaid": 0, "price": 5000}), 0)
        self.assertEqual(av.prepaid_state({"status": "confirmed", "prepaid": 0, "price": 5000}), 0)
        self.assertIsNone(av.prepaid_state({"status": "canceled", "prepaid": 500}))
        self.assertIsNone(av.prepaid_state({}))

    def test_scheme_data_rest_and_prepaid(self):
        view = av.booking_view({"status": "paid", "base_price": 6000, "prepayment": 600, "check_in": "2026-12-05"})
        data = av.scheme_data({"booking": view, "matched_by": PHONE}, NOW)
        self.assertEqual((data["avito_prepaid"], data["debt"]), (1, 5400))
        self.assertNotIn("avito_prepaid", av.scheme_data({"booking": None, "matched_by": PHONE}, NOW))

    def test_review_cases(self):
        paid = av.booking_view({"status": "paid", "base_price": 6000, "prepayment": 600, "check_in": "2026-12-05"})
        weak = av.scheme_data({"booking": paid, "matched_by": "the only active/upcoming booking of the listing"}, NOW)
        self.assertFalse({"avito_prepaid", "debt", "free_cancel"} & set(weak))  # maybe another guest's booking
        cancelled = av.booking_view({"status": "cancelled", "base_price": 10000, "check_in": "2026-12-05"})
        self.assertNotIn("debt", av.scheme_data({"booking": cancelled, "matched_by": PHONE}, NOW))
        no_prepay_data = av.booking_view({"status": "paid", "base_price": 10000, "check_in": "2026-12-05"})
        data = av.scheme_data({"booking": no_prepay_data, "matched_by": PHONE}, NOW)
        self.assertEqual(data.get("avito_prepaid"), 1)
        self.assertNotIn("debt", data)                                        # not the full price
