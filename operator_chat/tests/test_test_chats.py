"""Run from the operator_chat folder:  python -m unittest tests.test_test_chats
Test chats with a chosen apartment, booking, time and other live data; the owner's list of apartments."""
import datetime as dt
import json
import threading
import urllib.error
import urllib.request

from inbox.server import serve
from tests.test_apartments import FULL
from tests.test_inbox import Base


class TestChatSettingsTests(Base):
    def setUp(self):
        super().setUp()
        self.apt = self.engine.apartments.create(dict(FULL))
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, path, body=None):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                                     method="POST" if body is not None else "GET", headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def send(self, text, settings=None, restart=False, name="Tester"):
        body = {"channel": "telegram", "name": name, "text": text}
        if settings is not None:
            body["settings"] = settings
        if restart:
            body["restart"] = True
        status, d = self.call("/api/test-message", body)
        self.engine.wait_idle()
        return status, d

    def session(self, chat_id):
        return self.store.session(chat_id)

    def test_options_list_apartments_and_every_live_field(self):
        status, o = self.call("/api/test-options")
        self.assertEqual(status, 200)
        self.assertEqual([a["id"] for a in o["apartments"]], [self.apt["id"]])
        ids = {v["id"]: v for v in o["variables"]}
        self.assertEqual(set(ids) >= {"nights", "weekday", "hour", "debt"}, True)
        self.assertEqual(ids["hour"]["auto"], "hour")
        self.assertIn({"value": "fri", "label": "пятница"}, ids["weekday"]["options"])

    def test_chosen_settings_reach_the_bot(self):
        friday = dt.date(2026, 12, 4)                      # a Friday
        status, d = self.send("Здравствуйте, бронь готова", {"apartment_id": self.apt["id"], "check_in": friday.isoformat(),
                                                              "nights": 1, "guests": 3, "data": {"hour": 23, "debt": 1500}})
        self.assertEqual(status, 200, d)
        chat_id = d["message"]["chat_id"]
        data = self.session(chat_id)["data"]
        self.assertEqual((data["nights"], data["weekday"], data["hour"], data["debt"]), (1, "fri", 23, 1500))
        facts = self.session(chat_id)["facts"]
        self.assertTrue(facts["stay_one_night"] and facts["has_debt"])   # live facts from nights and debt
        view = self.engine.chat_view(chat_id)
        self.assertEqual(view["apartment"]["id"], self.apt["id"])
        self.assertTrue(view["apartment_manual"])
        b = view["context"]["booking"]
        self.assertEqual((b["check_in"], b["check_out"], b["nights"], b["guests"]), ("2026-12-04", "2026-12-05", 1, 3))
        # the AI hears the booking and the apartment
        text = self.engine.scheme(view["context"])["ai_instructions"]
        self.assertIn("ночей: 1", text)
        self.assertIn(FULL["name"], text)

    def test_changing_settings_and_restart(self):
        _, d = self.send("бронь готова", {"nights": 1})
        chat_id = d["message"]["chat_id"]
        self.assertTrue(self.session(chat_id)["facts"]["stay_one_night"])
        _, d = self.send("бронь готова", {"nights": 3, "data": {}}, restart=True)
        self.assertEqual(d["message"]["chat_id"], chat_id)                       # the same test chat
        s = self.session(chat_id)
        self.assertEqual((s["data"]["nights"], s["facts"]["stay_two_plus"]), (3, True))
        self.assertEqual(s["path"][0], "created")                                # started again
        # empty settings: back to the real values (no apartment, no booking)
        _, d = self.send("привет", {})
        view = self.engine.chat_view(chat_id)
        self.assertIsNone(view["apartment"])
        self.assertNotIn("booking", view["context"])

    def test_bad_settings_are_refused(self):
        for bad in ({"apartment_id": "nope"}, {"nights": 0}, {"check_in": "30.11"}, {"data": {"hour": 30}},
                    {"data": {"weekday": "someday"}}, {"data": {"debt": "много"}}):
            status, d = self.send("бронь готова", bad)
            self.assertEqual(status, 400, bad)
        self.assertEqual(self.store.chats(), [])                                 # no empty test chat is left behind

    def test_real_chats_ignore_test_settings(self):
        chat = self.guest("бронь готова", ext="real")
        self.assertNotIn("test", self.engine.chat_view(chat["id"])["context"] or {})

    def test_owner_list_counts_chats_per_apartment(self):
        self.send("бронь готова", {"apartment_id": self.apt["id"]})
        self.send("бронь готова", {"apartment_id": self.apt["id"]}, name="Second")
        status, d = self.call("/api/apartments")
        self.assertEqual(status, 200)
        self.assertEqual(d["chats"][self.apt["id"]]["test"], 2)
        self.assertEqual(d["chats"][self.apt["id"]]["chats"], 0)
        self.assertGreater(d["chats"][self.apt["id"]]["last_at"], 0)
