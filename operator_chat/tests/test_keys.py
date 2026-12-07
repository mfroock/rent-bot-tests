"""Keys page: .env files, /api/keys, reload.  Run: python3 -m unittest tests.test_keys -v"""
from __future__ import annotations

import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from inbox import keys
from inbox.avito import AvitoClient
from inbox.server import serve
from tests.test_inbox import Base

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import start  # noqa: E402

AVITO_VARS = ("AVITO_CLIENT_ID", "AVITO_CLIENT_SECRET", "AVITO_USER_ID", "AVITO_API_URL", "AVITO_POLL_SECONDS")


class KeysBase(Base):
    """Temp .env files; os.environ AVITO_* restored afterwards."""

    def setUp(self):
        super().setUp()
        self._env = {k: os.environ.get(k) for k in AVITO_VARS}
        for k in AVITO_VARS:
            os.environ.pop(k, None)
        self.inbox_env = self.tmp / "inbox.env"
        self.rc_dir = self.tmp / "rc"
        self.rc_dir.mkdir()
        self.rc_env = self.rc_dir / ".env"
        self.rc_session = self.rc_dir / "session.json"
        for name, path in (("INBOX_ENV", self.inbox_env), ("RC_ENV", self.rc_env), ("RC_SESSION", self.rc_session)):
            p = mock.patch.object(keys, name, path)
            p.start()
            self.addCleanup(p.stop)
        saved = dict(keys._restarters)
        self.addCleanup(lambda: (keys._restarters.clear(), keys._restarters.update(saved)))
        keys._restarters.clear()
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class EnvFileTests(KeysBase):
    def test_write_keeps_comments_and_other_lines(self):
        self.rc_env.write_text("# my note\nOTHER=1\nRC_LOGIN=old\n\nTAIL=x\n", encoding="utf-8")
        keys.write_env(self.rc_env, {"RC_LOGIN": "new", "RC_PASSWORD": "pw"})
        self.assertEqual(self.rc_env.read_text(encoding="utf-8"), "# my note\nOTHER=1\nRC_LOGIN=new\n\nTAIL=x\nRC_PASSWORD=pw\n")
        self.assertEqual(keys.read_env(self.rc_env)["RC_LOGIN"], "new")

    def test_none_removes_line_and_missing_file_is_created(self):
        keys.write_env(self.rc_env, {"A": "1", "B": "2"})
        keys.write_env(self.rc_env, {"A": None, "C": None})
        self.assertEqual(keys.read_env(self.rc_env), {"B": "2"})
        self.assertEqual(keys.read_env(self.tmp / "nope.env"), {})

    def test_read_env_strips_quotes_and_skips_comments(self):
        self.rc_env.write_text('# X=1\nA="q"\nB=\'s\'\nC = spaced \n', encoding="utf-8")
        self.assertEqual(keys.read_env(self.rc_env), {"A": "q", "B": "s", "C": "spaced"})

    def test_env_file_is_private(self):
        keys.write_env(self.rc_env, {"A": "1"})
        if os.name == "posix":
            self.assertEqual(self.rc_env.stat().st_mode & 0o777, 0o600)


class SaveTests(KeysBase):
    def test_status_never_returns_values(self):
        keys.save({"avito": {"AVITO_CLIENT_ID": "client-id-123456", "AVITO_CLIENT_SECRET": "supersecretvalue"},
                   "realty": {"RC_LOGIN": "me@x.ru", "RC_PASSWORD": "pa55word"}})
        st = keys.status()
        text = json.dumps(st)
        for secret in ("supersecretvalue", "pa55word", "client-id-123456"):
            self.assertNotIn(secret, text)
        self.assertTrue(st["avito"]["keys"]["AVITO_CLIENT_SECRET"]["set"])
        self.assertEqual(st["avito"]["keys"]["AVITO_CLIENT_SECRET"]["hint"], "16 characters")
        self.assertEqual(st["realty"]["keys"]["RC_LOGIN"]["hint"], "me@x.ru")
        self.assertFalse(st["avito"]["keys"]["AVITO_USER_ID"]["set"])
        self.assertFalse(st["realty"]["can_restart"])
        self.assertEqual(st["avito"]["file"], str(self.inbox_env))

    def test_unknown_group_or_key_rejected_and_nothing_written(self):
        for bad in ({"nope": {}}, {"avito": {"RC_LOGIN": "x"}}, {"avito": {"AVITO_USER_ID": "1"}, "realty": {"X": "1"}},
                    {"avito": "text"}, ["x"]):
            with self.assertRaises(ValueError):
                keys.save(bad)
        self.assertFalse(self.inbox_env.exists())

    def test_bad_values_rejected(self):
        for bad in ("a\nb", "a\rb", "a\x00b", "a\x07b", '"quoted', "'q", "#comment", "x" * 501, 12):
            with self.assertRaises(ValueError, msg=repr(bad)):
                keys.save({"avito": {"AVITO_USER_ID": bad}})
        self.assertFalse(self.inbox_env.exists())

    def test_avito_save_sets_and_pops_environ(self):
        res = keys.save({"avito": {"AVITO_CLIENT_ID": "cid", "AVITO_CLIENT_SECRET": "sec"}})
        self.assertEqual(res, {"changed": {"avito": ["AVITO_CLIENT_ID", "AVITO_CLIENT_SECRET"]}})
        self.assertEqual(os.environ["AVITO_CLIENT_ID"], "cid")
        self.assertEqual(keys.save({"avito": {"AVITO_CLIENT_ID": "cid"}}), {"changed": {}})     # same value: no change
        keys.save({"avito": {"AVITO_CLIENT_ID": None}, "realty": {}})
        self.assertNotIn("AVITO_CLIENT_ID", os.environ)
        self.assertNotIn("AVITO_CLIENT_ID", keys.read_env(self.inbox_env))
        keys.save({"avito": {"AVITO_CLIENT_SECRET": None}})
        self.assertNotIn("AVITO_CLIENT_SECRET", os.environ)

    def test_empty_string_removes_key(self):
        keys.save({"avito": {"AVITO_USER_ID": "5"}})
        keys.save({"avito": {"AVITO_USER_ID": "  "}})
        self.assertNotIn("AVITO_USER_ID", keys.read_env(self.inbox_env))
        self.assertNotIn("AVITO_USER_ID", os.environ)

    def test_realty_save_does_not_touch_environ(self):
        keys.save({"realty": {"RC_LOGIN": "l", "RC_API_TOKEN": "t"}})
        self.assertNotIn("RC_LOGIN", os.environ)
        self.assertEqual(keys.read_env(self.rc_env), {"RC_LOGIN": "l", "RC_API_TOKEN": "t"})

    def test_login_change_deletes_session_only_on_change(self):
        keys.save({"realty": {"RC_LOGIN": "a"}})
        self.rc_session.write_text("{}")
        keys.save({"realty": {"RC_LOGIN": "a", "RC_PASSWORD": "p"}})        # login unchanged
        self.assertTrue(self.rc_session.exists())
        keys.save({"realty": {"RC_LOGIN": "b"}})
        self.assertFalse(self.rc_session.exists())

    def test_restarter(self):
        ok, note = keys.restart_realty()
        self.assertFalse(ok)
        keys.register_restart("realty", lambda: "done")
        self.assertTrue(keys.status()["realty"]["can_restart"])
        self.assertEqual(keys.restart_realty(), (True, "done"))
        keys.register_restart("realty", mock.Mock(side_effect=RuntimeError("boom")))
        ok, note = keys.restart_realty()
        self.assertFalse(ok)
        self.assertIn("boom", note)


class FakeAvitoToken:
    """Only /token: 200 for secret 'good', 400 otherwise."""

    def __init__(self):
        self.tokens = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def _j(self, code, data):
                b = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                if self.path == "/token" and "client_secret=good" in body:
                    outer.tokens += 1
                    return self._j(200, {"access_token": "t", "expires_in": 3600})
                self._j(400, {"error": "invalid_client"})

            def do_GET(self):  # noqa: N802
                self._j(404, {})

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class KeysHttpTests(KeysBase):
    def setUp(self):
        super().setUp()
        self.fake = FakeAvitoToken()
        self.addCleanup(self.fake.close)
        os.environ["AVITO_API_URL"] = self.fake.url
        os.environ["AVITO_POLL_SECONDS"] = "3600"
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        for t in threading.enumerate():
            if t.name == "avito-poller":
                t.stopped.set()
                t.join(5)

    def call(self, path, body=None, method=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode() or "null")

    def test_get_is_open_and_has_no_values(self):
        self.config.update({"owner": {"password": "own"}})
        keys.save({"avito": {"AVITO_CLIENT_SECRET": "topsecret"}})
        status, data = self.call("/api/keys")
        self.assertEqual(status, 200)
        self.assertNotIn("topsecret", json.dumps(data))
        self.assertTrue(data["avito"]["keys"]["AVITO_CLIENT_SECRET"]["set"])
        self.assertEqual(data["avito"]["status"], "off (no keys)")

    def test_put_saves_and_returns_view(self):
        status, data = self.call("/api/keys", {"realty": {"RC_LOGIN": "me"}}, "PUT")
        self.assertEqual(status, 200)
        self.assertEqual(data["changed"], {"realty": ["RC_LOGIN"]})
        self.assertTrue(data["realty"]["keys"]["RC_LOGIN"]["set"])
        self.assertEqual(keys.read_env(self.rc_env)["RC_LOGIN"], "me")

    def test_put_bad_input_is_400(self):
        status, data = self.call("/api/keys", {"avito": {"AVITO_USER_ID": "a\nb"}}, "PUT")
        self.assertEqual(status, 400)
        self.assertIn("error", data)
        self.assertEqual(self.call("/api/keys", {"zzz": {}}, "PUT")[0], 400)

    def test_put_and_reload_need_owner_password(self):
        self.config.update({"owner": {"password": "own"}})
        self.assertEqual(self.call("/api/keys", {"realty": {"RC_LOGIN": "x"}}, "PUT")[0], 401)
        self.assertEqual(self.call("/api/keys", {"realty": {"RC_LOGIN": "x"}}, "PUT", {"X-Owner-Password": "bad"})[0], 401)
        self.assertEqual(self.call("/api/keys/reload", {"what": "avito"})[0], 401)
        self.assertFalse(self.rc_env.exists())
        status, _ = self.call("/api/keys", {"realty": {"RC_LOGIN": "x"}}, "PUT", {"X-Owner-Password": "own"})
        self.assertEqual(status, 200)

    def test_rc_api_token_change_updates_config(self):
        self.assertEqual(self.config.get()["realty"]["token"], "")
        self.call("/api/keys", {"realty": {"RC_API_TOKEN": "  tok1 "}}, "PUT")
        self.assertEqual(self.config.get()["realty"]["token"], "tok1")
        self.call("/api/keys", {"realty": {"RC_API_TOKEN": None}}, "PUT")
        self.assertEqual(self.config.get()["realty"]["token"], "")
        self.config.update({"realty": {"token": "keep"}})
        self.call("/api/keys", {"realty": {"RC_LOGIN": "other2"}}, "PUT")
        self.assertEqual(self.config.get()["realty"]["token"], "keep")

    def test_reload_bad_what(self):
        self.assertEqual(self.call("/api/keys/reload", {"what": "x"})[0], 400)

    def test_reload_avito_without_keys_turns_it_off(self):
        status, data = self.call("/api/keys/reload", {"what": "avito"})
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIsNone(self.engine.avito)

    def test_reload_avito_with_good_keys_then_replaces_poller(self):
        self.call("/api/keys", {"avito": {"AVITO_CLIENT_ID": "id", "AVITO_CLIENT_SECRET": "good"}}, "PUT")
        status, data = self.call("/api/keys/reload", {"what": "avito"})
        self.assertEqual((status, data["ok"]), (200, True))
        self.assertIsInstance(self.engine.avito, AvitoClient)
        first_client = self.engine.avito
        self.assertEqual(self.fake.tokens, 1)
        pollers = [t for t in threading.enumerate() if t.name == "avito-poller"]
        self.assertEqual(len(pollers), 1)
        status, data = self.call("/api/keys/reload", {"what": "avito"})        # again: old one stopped, new one built
        self.assertTrue(data["ok"])
        self.assertIsNot(self.engine.avito, first_client)
        self.assertFalse(pollers[0].is_alive())
        self.assertEqual(len([t for t in threading.enumerate() if t.name == "avito-poller"]), 1)

    def test_reload_avito_with_refused_keys_reports_it(self):
        self.call("/api/keys", {"avito": {"AVITO_CLIENT_ID": "id", "AVITO_CLIENT_SECRET": "wrong"}}, "PUT")
        status, data = self.call("/api/keys/reload", {"what": "avito"})
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("refused", data["status"])
        self.assertIsNotNone(self.engine.avito)          # still installed: the reader keeps trying

    def test_reload_realty_without_restarter_is_409(self):
        status, data = self.call("/api/keys/reload", {"what": "realty"})
        self.assertEqual(status, 409)
        self.assertIn("error", data)

    def test_reload_realty_with_restarter(self):
        keys.register_restart("realty", lambda: "restarted ok")
        status, data = self.call("/api/keys/reload", {"what": "realty"})
        self.assertEqual((status, data), (200, {"ok": True, "status": "restarted ok"}))
        keys.register_restart("realty", mock.Mock(side_effect=RuntimeError("x")))
        self.assertEqual(self.call("/api/keys/reload", {"what": "realty"})[0], 409)


class FakeProc:
    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


class RestartDebtTests(unittest.TestCase):
    def setUp(self):
        for name, val in (("stop_debt", mock.DEFAULT), ("port_open", mock.DEFAULT)):
            p = mock.patch.object(start, name, val)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)
        p = mock.patch.object(start.time, "sleep")
        self.sleep = p.start()
        self.addCleanup(p.stop)
        self.port_open.return_value = False

    def test_stops_old_and_starts_new(self):
        old, new = FakeProc(), FakeProc()
        holder = {"proc": old}
        msg = start.restart_debt(holder, starter=lambda: new, wait_port=1)
        self.stop_debt.assert_called_once_with(old)
        self.assertIs(holder["proc"], new)
        self.assertIn("restarted", msg)
        self.assertFalse(start.stopping.is_set())

    def test_no_old_process(self):
        holder = {}
        start.restart_debt(holder, starter=lambda: FakeProc(), wait_port=1)
        self.stop_debt.assert_not_called()
        self.assertIsNotNone(holder["proc"])

    def test_port_stays_busy(self):
        self.port_open.return_value = True
        with mock.patch.object(start.time, "monotonic", side_effect=[0, 0, 100, 100]):
            with self.assertRaises(RuntimeError) as cm:
                start.restart_debt({}, starter=lambda: FakeProc(), wait_port=1)
        self.assertIn(str(start.DEBT_PORT), str(cm.exception))

    def test_starter_returns_none(self):
        with self.assertRaises(RuntimeError):
            start.restart_debt({}, starter=lambda: None, wait_port=1)

    def test_process_dies_at_once(self):
        with self.assertRaises(RuntimeError):
            start.restart_debt({}, starter=lambda: FakeProc(1), wait_port=1)


if __name__ == "__main__":
    unittest.main()


class ReviewFixTests(unittest.TestCase):
    """Fixes after the review: duplicate keys, quotes at the end, other line separators."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.dir = Path(tempfile.mkdtemp())

    def test_duplicate_lines_replaced_once(self):
        from inbox import keys
        p = self.dir / ".env"
        p.write_text("# c\r\nRC_LOGIN=old\r\nX=1\r\nRC_LOGIN=older\r\n", encoding="utf-8")
        keys.write_env(p, {"RC_LOGIN": "new"})
        text = p.read_text(encoding="utf-8")
        self.assertEqual(text.count("RC_LOGIN="), 1)
        self.assertIn("RC_LOGIN=new", text)
        self.assertIn("# c", text)
        self.assertIn("X=1", text)
        self.assertNotIn("\r", text)

    def test_bad_values(self):
        from inbox import keys
        for bad in ('abc"', "abc'", "a b", "a\x85b", "#x"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                keys.clean("K", bad)
        self.assertIsNone(keys.clean("K", "   "))
        self.assertEqual(keys.clean("K", " ok-value "), "ok-value")


class PollSecondsReadTests(unittest.TestCase):
    def test_bad_values_from_a_hand_edited_env_never_stop_the_start(self):
        from inbox.avito import poll_seconds
        for raw, want in (("15", 15), ("", 10), ("abc", 10), ("10s", 10), ("0", 3), ("-5", 3), ("1e9", 600),
                          ("nan", 10), ("inf", 10)):
            self.assertEqual(poll_seconds(raw), want, raw)


class PollSecondsTests(KeysBase):
    """Avito: «Read chats every N seconds» is typed in the page (AVITO_POLL_SECONDS in operator_chat/.env)."""

    def test_saved_and_used_by_this_process(self):
        keys.save({"avito": {"AVITO_POLL_SECONDS": " 15 "}})
        self.assertEqual(keys.read_env(self.inbox_env)["AVITO_POLL_SECONDS"], "15")
        self.assertEqual(os.environ["AVITO_POLL_SECONDS"], "15")
        self.assertEqual(keys.status()["avito"]["keys"]["AVITO_POLL_SECONDS"], {"set": True, "hint": "15"})

    def test_out_of_range_or_not_a_number(self):
        for bad in ("1", "2.5", "601", "abc", "1e9", "-5"):
            with self.assertRaises(ValueError, msg=bad):
                keys.save({"avito": {"AVITO_POLL_SECONDS": bad}})
        self.assertFalse(self.inbox_env.exists())


class FakeRcService:
    """rc_debt's /login_check, answering what the test says."""

    def __init__(self, answer):
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.paths.append(self.path)
                body = json.dumps(outer.answer, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.answer, self.paths = answer, []
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class RealtyLoginTestTests(KeysBase):
    """Settings -> RealtyCalendar login -> "Test login" (POST /api/keys/test)."""

    def setUp(self):
        super().setUp()
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close()))

    call = KeysHttpTests.call

    def rc(self, answer):
        svc = FakeRcService(answer)
        self.addCleanup(svc.close)
        self.config.update({"realty": {"enabled": True, "url": svc.url}})
        return svc

    def test_login_ok(self):
        svc = self.rc({"ok": True, "message": "Вход выполнен: owner@example.com"})
        status, out = self.call("/api/keys/test", {"what": "realty"})
        self.assertEqual((status, out), (200, {"ok": True, "message": "Вход выполнен: owner@example.com"}))
        self.assertEqual(svc.paths, ["/login_check"])

    def test_login_refused_is_told(self):
        self.rc({"ok": False, "message": "Не удалось войти в RealtyCalendar (проверьте логин/пароль в .env)"})
        status, out = self.call("/api/keys/test", {"what": "realty"})
        self.assertEqual(status, 200)
        self.assertFalse(out["ok"])
        self.assertIn("логин/пароль", out["message"])

    def test_service_down_is_told(self):
        self.config.update({"realty": {"enabled": True, "url": "http://127.0.0.1:9"}})
        status, out = self.call("/api/keys/test", {"what": "realty"})
        self.assertEqual(status, 200)
        self.assertFalse(out["ok"])
        self.assertIn("not reachable", out["message"])

    def test_needs_owner_password_and_a_known_what(self):
        self.assertEqual(self.call("/api/keys/test", {"what": "avito"})[0], 400)
        self.config.update({"owner": {"password": "own"}})
        self.assertEqual(self.call("/api/keys/test", {"what": "realty"})[0], 401)


class InlineCommentTests(KeysBase):
    """.env.example writes comments on the same line; a copied line must not put the comment into the value."""

    def test_read_env_and_load_env_cut_the_comment(self):
        from inbox.avito import load_env
        self.inbox_env.write_text("AVITO_USER_ID=123456789                 # optional\n"
                                  "AVITO_POLL_SECONDS=15   # seconds\nAVITO_CLIENT_SECRET=\"se #cret\"  # quoted\n",
                                  encoding="utf-8")
        self.assertEqual(keys.read_env(self.inbox_env),
                         {"AVITO_USER_ID": "123456789", "AVITO_POLL_SECONDS": "15", "AVITO_CLIENT_SECRET": "se #cret"})
        load_env(self.inbox_env)
        self.assertEqual(os.environ["AVITO_USER_ID"], "123456789")

    def test_a_value_that_would_read_back_cut_is_refused(self):
        with self.assertRaises(ValueError):
            keys.save({"realty": {"RC_PASSWORD": "abc #def"}})
        keys.save({"realty": {"RC_PASSWORD": "abc#def"}})                 # no space before #: kept as typed
        self.assertEqual(keys.read_env(self.rc_env)["RC_PASSWORD"], "abc#def")
