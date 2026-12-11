"""Run from the operator_chat folder:  python -m unittest tests.test_engineer
Engineer mode: the editor, the scheme choice and test chats are hidden from everyday users (inbox/engineer.py)."""
import json
import os
import threading
import urllib.error
import urllib.request
from unittest import mock

from inbox.server import serve
from tests.test_inbox import Base

PASSWORD = "eng-secret-1"


class EngineerModeTests(Base):
    def setUp(self):
        super().setUp()
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        env = mock.patch.dict(os.environ, {"INBOX_ENGINEER_PASSWORD": ""})
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, path, body=None, method=None, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                                     method=method or ("POST" if body is not None else "GET"), headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read()), r.headers
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw), exc.headers
            except ValueError:
                return exc.code, raw.decode("utf-8", "replace"), exc.headers

    def protect(self):
        self.config.update({"engineer": {"password": PASSWORD}})

    def unlock(self):
        status, d, headers = self.call("/api/engineer/unlock", {"password": PASSWORD})
        self.assertEqual(status, 200, d)
        return {"Cookie": headers["Set-Cookie"].split(";")[0]}

    def test_no_password_keeps_everything_open(self):
        status, d, _ = self.call("/api/engineer")
        self.assertEqual((status, d), (200, {"configured": False, "unlocked": False}))
        self.assertEqual(self.call("/api/test-options")[0], 200)
        self.assertEqual(self.call("/api/schemes")[0], 200)
        self.assertEqual(self.call("/api/test-message", {"channel": "telegram", "name": "T", "text": "привет"})[0], 200)

    def test_locked_refuses_engineer_calls(self):
        self.protect()
        for path in ("/api/test-options", "/api/schemes"):
            status, d, _ = self.call(path)
            self.assertEqual(status, 403, path)
            self.assertTrue(d["engineer"])
        status, _, _ = self.call("/api/test-message", {"channel": "telegram", "name": "T", "text": "привет"})
        self.assertEqual(status, 403)
        self.assertEqual(self.store.chats(), [])                         # nothing was made
        status, _, _ = self.call("/editor/", headers={"Accept": "text/html"})
        self.assertEqual(status, 403)

    def test_locked_scheme_cannot_change_but_other_settings_can(self):
        self.protect()
        status, _, _ = self.call("/api/settings", {"scheme": "other"}, method="PUT")
        self.assertEqual(status, 403)
        status, _, _ = self.call("/api/settings", {"scheme_dir": "/tmp"}, method="PUT")
        self.assertEqual(status, 403)
        # the page sends the current scheme back with every save: unchanged is fine
        status, d, _ = self.call("/api/settings", {"scheme": "zaselenie", "ai_mode": "help"}, method="PUT")
        self.assertEqual(status, 200, d)
        self.assertEqual(self.config.get()["ai_mode"], "help")

    def test_password_is_never_set_or_shown_by_the_page(self):
        status, _, _ = self.call("/api/settings", {"engineer": {"password": "mine"}}, method="PUT")
        self.assertEqual(status, 403)
        self.assertEqual(self.config.get()["engineer"]["password"], "")
        self.protect()
        _, d, _ = self.call("/api/settings")
        self.assertNotIn(PASSWORD, json.dumps(d))

    def test_unlock_with_cookie_then_lock(self):
        self.protect()
        status, d, _ = self.call("/api/engineer/unlock", {"password": "wrong"})
        self.assertEqual(status, 401)
        cookie = self.unlock()
        self.assertIn("HttpOnly", self.call("/api/engineer/unlock", {"password": PASSWORD})[2]["Set-Cookie"])
        self.assertEqual(self.call("/api/engineer", headers=cookie)[1], {"configured": True, "unlocked": True})
        self.assertEqual(self.call("/api/test-options", headers=cookie)[0], 200)
        self.assertEqual(self.call("/api/settings", {"scheme": "zaselenie"}, method="PUT", headers=cookie)[0], 200)
        self.call("/api/engineer/lock", {}, headers=cookie)
        self.assertEqual(self.call("/api/test-options", headers=cookie)[0], 403)

    def test_header_for_scripts(self):
        self.protect()
        h = {"X-Engineer-Password": PASSWORD}
        self.assertEqual(self.call("/api/test-message", {"channel": "telegram", "name": "T", "text": "привет"}, headers=h)[0], 200)
        self.assertEqual(self.call("/api/test-options", headers={"X-Engineer-Password": "nope"})[0], 401)

    def test_env_password_wins(self):
        with mock.patch.dict(os.environ, {"INBOX_ENGINEER_PASSWORD": "from-env"}):
            self.assertEqual(self.call("/api/engineer")[1]["configured"], True)
            self.assertEqual(self.call("/api/test-options", headers={"X-Engineer-Password": "from-env"})[0], 200)

    def test_test_chats_hidden_from_the_list_while_locked(self):
        self.call("/api/test-message", {"channel": "telegram", "name": "T", "text": "привет"})
        self.engine.wait_idle()
        self.guest("Здравствуйте")                                         # a real guest
        self.protect()
        _, d, _ = self.call("/api/chats")
        self.assertEqual([c["external_id"].startswith("test:") for c in d["chats"]], [False])
        _, d, _ = self.call("/api/chats", headers=self.unlock())
        self.assertEqual(sorted(c["external_id"].startswith("test:") for c in d["chats"]), [False, True])

    def test_too_many_wrong_passwords_wait(self):
        self.protect()
        codes = [self.call("/api/engineer/unlock", {"password": "x"})[0] for _ in range(6)]
        self.assertEqual(codes[-1], 429)
        self.assertEqual(self.call("/api/engineer/unlock", {"password": PASSWORD})[0], 429)   # even the right one waits


if __name__ == "__main__":
    import unittest
    unittest.main()
