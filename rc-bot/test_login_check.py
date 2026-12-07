"""rc_debt "Test login" (GET /login_check), without a browser. Run in rc-bot:  python -m unittest test_login_check"""
import json
import sys
import threading
import types
import unittest
import urllib.error
import urllib.request
from concurrent.futures import Future
from http.server import ThreadingHTTPServer

if "playwright" not in sys.modules:                      # no browser needed: the browser parts are faked
    pw, api = types.ModuleType("playwright"), types.ModuleType("playwright.sync_api")
    api.TimeoutError, api.sync_playwright = Exception, None
    sys.modules.update({"playwright": pw, "playwright.sync_api": api})

import rc_debt  # noqa: E402


def bare_rc(env=None):
    rc = rc_debt.RC.__new__(rc_debt.RC)                   # no .env needed
    rc.env = env or {"RC_LOGIN": "owner@example.com", "RC_PASSWORD": "x"}
    rc._headers, rc._browser, rc._ctx, rc._page = {"old": "token"}, None, None, None
    rc._start_lock = threading.Lock()
    return rc


class CheckLoginTest(unittest.TestCase):
    def test_ok_opens_the_site_again(self):
        rc = bare_rc()
        seen = []
        rc._auth_headers = lambda: seen.append(dict(rc._headers)) or {"x-user-token": "t"}
        self.assertEqual(rc._check_login(), {"ok": True, "message": "Вход выполнен: owner@example.com"})
        self.assertEqual(seen, [{}])                       # the old token was dropped first

    def test_wrong_password_is_told(self):
        rc = bare_rc()

        def refuse():
            raise rc_debt.LookupError_("Не удалось войти в RealtyCalendar (проверьте логин/пароль в .env)")
        rc._auth_headers = refuse
        with self.assertRaises(rc_debt.LookupError_):
            rc._check_login()
        self.assertEqual(rc._headers, {"old": "token"})     # a failed check keeps the working session

    def test_only_one_real_check_per_30_seconds(self):
        rc = bare_rc()
        calls = []
        rc._check_login_now = lambda timeout: calls.append(1) or {"ok": True, "message": "Вход выполнен: x"}
        self.assertEqual(rc.check_login()["message"], "Вход выполнен: x")
        self.assertIn("проверено только что", rc.check_login()["message"])
        self.assertEqual(len(calls), 1)
        rc._last_check = (rc._last_check[0] - rc_debt.LOGIN_CHECK_EVERY - 1, rc._last_check[1])
        rc.check_login()
        self.assertEqual(len(calls), 2)

    def test_site_trouble_becomes_words_and_resets_the_browser(self):
        rc = bare_rc()
        resets = []
        rc._reset = lambda: resets.append(1)

        def boom():
            raise RuntimeError("net::ERR_NAME_NOT_RESOLVED\nCall log: secret token")
        rc._auth_headers = boom
        with self.assertRaises(rc_debt.LookupError_) as cm:
            rc._check_login()
        self.assertIn("ERR_NAME_NOT_RESOLVED", str(cm.exception))
        self.assertNotIn("secret", str(cm.exception))       # only the first line of the error
        self.assertEqual(resets, [1])

    def test_check_login_answers_through_the_worker_queue(self):
        rc = bare_rc()
        rc.jobs = __import__("queue").Queue()
        rc._ensure_thread = lambda: None

        def worker():                                      # what _loop does for a login job
            address, day, fut, deadline = rc.jobs.get()
            self.assertIsNone(address)
            fut.set_running_or_notify_cancel()
            fut.set_exception(rc_debt.LookupError_("Не удалось войти"))
        threading.Thread(target=worker, daemon=True).start()
        self.assertEqual(rc.check_login(timeout=5), {"ok": False, "message": "Не удалось войти"})


class LoginCheckHttpTest(unittest.TestCase):
    def test_endpoint(self):
        class FakeRC:
            def check_login(self):
                return {"ok": True, "message": "Вход выполнен: owner@example.com"}
        srv = ThreadingHTTPServer(("127.0.0.1", 0), rc_debt.make_handler(FakeRC(), ""))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}/login_check"
            req = urllib.request.Request(url, data=b"{}", method="POST", headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual(json.loads(r.read()), {"ok": True, "message": "Вход выполнен: owner@example.com"})
            with self.assertRaises(urllib.error.HTTPError) as cm:      # a link / preload never logs in
                urllib.request.urlopen(url, timeout=5)
            self.assertEqual(cm.exception.code, 405)
        finally:
            srv.shutdown()
            srv.server_close()



class EnvValueTest(unittest.TestCase):
    def test_inline_comment(self):
        self.assertEqual(rc_debt.env_value("owner@example.com              # RealtyCalendar login"), "owner@example.com")
        self.assertEqual(rc_debt.env_value('"pass #1"  # quoted'), "pass #1")
        self.assertEqual(rc_debt.env_value("pa#ss"), "pa#ss")


if __name__ == "__main__":
    unittest.main()
