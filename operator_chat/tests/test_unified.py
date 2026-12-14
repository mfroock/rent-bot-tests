"""One window: the /editor/ pass-through, the rail, and start.py's helpers.
Run from the operator_chat folder:  python -m unittest discover tests"""
import importlib.util
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from inbox import server as inbox_server
from tests.test_realty import RealtyBase

ROOT = Path(__file__).resolve().parents[2]


class FakeEditor(BaseHTTPRequestHandler):
    """Records what it got and answers with it."""
    seen = []

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        FakeEditor.seen.append({"method": self.command, "path": self.path, "body": body,
                                "headers": {k.lower(): v for k, v in self.headers.items()}})
        extra = {}
        if self.path.startswith("/download"):
            extra = {"Content-Disposition": "attachment; filename=a.json", "Cache-Control": "max-age=60"}
        if self.path.startswith("/moved"):
            extra = {"Location": "/schemes"}
        if self.path.startswith("/missing"):
            data, status, ctype = b'{"error": "not found"}', 404, "application/json"
        elif self.path.startswith("/ui/app.js"):
            data, status, ctype = b"console.log(1)", 200, "text/javascript; charset=utf-8"
        else:
            data, status, ctype = json.dumps({"path": self.path, "got": body.decode()}).encode(), 201, "application/json"
            if extra.get("Location"):
                status = 302
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = _answer

    def log_message(self, *args):
        pass


class Http(RealtyBase):
    def setUp(self):
        super().setUp()
        self.server = inbox_server.serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, path, body=None, headers=None, method=None, raw=False):
        data = (body if isinstance(body, bytes) else json.dumps(body).encode()) if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                status, ctype, out = r.status, r.headers.get("Content-Type"), r.read()
                self.last_headers = r.headers
        except urllib.error.HTTPError as exc:
            status, ctype, out = exc.code, exc.headers.get("Content-Type"), exc.read()
            self.last_headers = exc.headers
        return (status, ctype, out) if raw else (status, json.loads(out.decode()))


class EditorProxyTests(Http):
    def setUp(self):
        super().setUp()
        FakeEditor.seen = []
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), FakeEditor)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.old = inbox_server.EDITOR_URL
        inbox_server.EDITOR_URL = f"http://127.0.0.1:{self.up.server_address[1]}"

    def tearDown(self):
        inbox_server.EDITOR_URL = self.old
        self.up.shutdown()
        self.up.server_close()
        super().tearDown()

    def test_get_put_post_are_passed_with_editor_taken_off(self):
        status, ctype, out = self.call("/editor/ui/app.js", raw=True)
        self.assertEqual((status, out), (200, b"console.log(1)"))
        self.assertEqual(ctype, "text/javascript; charset=utf-8")
        status, data = self.call("/editor/schemes?x=1")
        self.assertEqual((status, data["path"]), (201, "/schemes?x=1"))
        status, data = self.call("/editor/schemes/a", {"scheme": {}}, method="PUT")
        self.assertEqual((status, data["path"], json.loads(data["got"])), (201, "/schemes/a", {"scheme": {}}))
        status, data = self.call("/editor/chat", b"hello", headers={"Content-Type": "text/plain", "Cookie": "a=b",
                                                                     "Origin": self.url, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual((status, data["got"]), (201, "hello"))
        last = FakeEditor.seen[-1]
        self.assertEqual((last["method"], last["path"]), ("POST", "/chat"))
        self.assertEqual(last["headers"]["content-type"], "text/plain")
        self.assertEqual(last["headers"]["host"], inbox_server.EDITOR_URL.split("//", 1)[1])
        for h in ("origin", "sec-fetch-site", "cookie"):
            self.assertNotIn(h, last["headers"])
        self.assertEqual(self.call("/editor/missing")[0], 404)          # the editor's own status comes back

    def test_root_and_redirect(self):
        status, data = self.call("/editor/")
        self.assertEqual(data["path"], "/")
        req = urllib.request.Request(self.url + "/editor")

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.build_opener(NoRedirect).open(req, timeout=10)
        self.assertEqual((cm.exception.code, cm.exception.headers["Location"]), (301, "/editor/"))

    def test_checks_stay_in_front(self):
        self.assertEqual(self.call("/editor/chat", {}, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call("/editor/schemes/a", {}, {"Sec-Fetch-Site": "cross-site"}, method="PUT")[0], 403)
        self.assertEqual(self.call("/editor/", headers={"Host": "evil.example:18090"})[0], 421)
        self.assertEqual(FakeEditor.seen, [])

    def test_editor_not_running(self):
        inbox_server.EDITOR_URL = "http://127.0.0.1:1"
        status, data = self.call("/editor/schemes")
        self.assertEqual(status, 502)
        self.assertIn("editor is not running", data["error"])
        status, ctype, out = self.call("/editor/", headers={"Accept": "text/html,*/*"}, raw=True)
        self.assertEqual(status, 502)
        self.assertTrue(ctype.startswith("text/html"))
        self.assertIn(b"start.bat", out)

    def test_headers(self):
        self.call("/editor/download", headers={"Accept": "application/json"})
        h = self.last_headers
        self.assertEqual(h["Content-Disposition"], "attachment; filename=a.json")
        self.assertEqual(h["Cache-Control"], "max-age=60")
        self.assertEqual(FakeEditor.seen[-1]["headers"]["accept"], "application/json")
        for page in ("/editor/ui/app.js", "/", "/api/chats"):             # nobody else may put this app in a frame
            self.call(page, raw=True)
            self.assertEqual(self.last_headers["X-Frame-Options"], "SAMEORIGIN")
            self.assertEqual(self.last_headers["Content-Security-Policy"], "frame-ancestors 'self'")
            self.assertEqual(self.last_headers["X-Content-Type-Options"], "nosniff")

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.build_opener(NoRedirect).open(self.url + "/editor/moved", timeout=10)
        self.assertEqual(cm.exception.headers["Location"], "/schemes")

    def test_too_big_body_closes_the_connection(self):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            conn.putrequest("POST", "/editor/chat")
            conn.putheader("Content-Length", str(inbox_server.MAX_BODY + 1))
            conn.putheader("Content-Type", "application/json")
            conn.endheaders()
            r = conn.getresponse()
            self.assertEqual(r.status, 413)
            self.assertEqual(r.getheader("Connection"), "close")
            r.read()
        finally:
            conn.close()
        self.assertEqual(FakeEditor.seen, [])

    def test_not_an_editor_path(self):
        self.assertEqual(self.call("/editorial")[0], 404)
        self.assertEqual(FakeEditor.seen, [])


class ReceiptsProxyTests(Http):
    """/receipts/... goes to the receipt checker like /editor/... goes to the editor, with its prefix told."""
    def setUp(self):
        super().setUp()
        FakeEditor.seen = []
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), FakeEditor)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.old = inbox_server.RECEIPTS_URL
        inbox_server.RECEIPTS_URL = f"http://127.0.0.1:{self.up.server_address[1]}"

    def tearDown(self):
        inbox_server.RECEIPTS_URL = self.old
        self.up.shutdown()
        self.up.server_close()
        super().tearDown()

    def test_get_and_upload_are_passed_with_prefix_taken_off(self):
        status, data = self.call("/receipts/status")
        self.assertEqual((status, data["path"]), (201, "/status"))
        self.assertEqual(FakeEditor.seen[-1]["headers"]["x-forwarded-prefix"], "/receipts")
        form = (b"--XyZ\r\nContent-Disposition: form-data; name=\"file\"; filename=\"r.webp\"\r\n"
                b"Content-Type: image/webp\r\n\r\nRIFF\x00\x01\r\n--XyZ--\r\n")
        status, data = self.call("/receipts/api/v1/receipt/recognize", form,
                                 headers={"Content-Type": "multipart/form-data; boundary=XyZ", "Origin": self.url})
        self.assertEqual(status, 201)
        last = FakeEditor.seen[-1]
        self.assertEqual((last["method"], last["path"], last["body"]), ("POST", "/api/v1/receipt/recognize", form))
        self.assertEqual(last["headers"]["content-type"], "multipart/form-data; boundary=XyZ")
        self.assertNotIn("origin", last["headers"])

    def test_redirect_and_checks(self):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.build_opener(NoRedirect).open(urllib.request.Request(self.url + "/receipts"), timeout=10)
        self.assertEqual((cm.exception.code, cm.exception.headers["Location"]), (301, "/receipts/"))
        self.assertEqual(self.call("/receipts/eval/run", {}, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call("/receipts/", headers={"Host": "evil.example:18090"})[0], 421)
        self.assertEqual(FakeEditor.seen, [])

    def test_redirects_stay_in_this_window(self):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.build_opener(NoRedirect).open(self.url + "/receipts/moved", timeout=10)
        self.assertEqual(cm.exception.headers["Location"], "/receipts/schemes")
        up = inbox_server.RECEIPTS_URL
        loc = inbox_server.local_location
        self.assertEqual(loc(up + "/eval?x=1", "/receipts", up), "/receipts/eval?x=1")
        self.assertEqual(loc("https://other.example/a", "/receipts", up), "https://other.example/a")
        self.assertEqual(loc("eval", "/receipts", up), "eval")

    def test_not_running(self):
        inbox_server.RECEIPTS_URL = "http://127.0.0.1:1"
        status, data = self.call("/receipts/status")
        self.assertEqual(status, 502)
        self.assertIn("receipt checker is not running", data["error"])
        status, ctype, out = self.call("/receipts/", headers={"Accept": "text/html,*/*"}, raw=True)
        self.assertEqual(status, 502)
        self.assertTrue(ctype.startswith("text/html"))
        self.assertIn(b"receipt_analyzer", out)


class PassportsProxyTests(Http):
    """/passports/... goes to the passport checker the same way."""
    def setUp(self):
        super().setUp()
        FakeEditor.seen = []
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), FakeEditor)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.old = inbox_server.PASSPORTS_URL
        inbox_server.PASSPORTS_URL = f"http://127.0.0.1:{self.up.server_address[1]}"

    def tearDown(self):
        inbox_server.PASSPORTS_URL = self.old
        self.up.shutdown()
        self.up.server_close()
        super().tearDown()

    def test_passed_with_prefix_and_redirects_kept_inside(self):
        status, data = self.call("/passports/status")
        self.assertEqual((status, data["path"]), (201, "/status"))
        self.assertEqual(FakeEditor.seen[-1]["headers"]["x-forwarded-prefix"], "/passports")
        status, data = self.call("/passports/eval/run", {}, headers={"Origin": self.url})
        self.assertEqual((status, FakeEditor.seen[-1]["method"], FakeEditor.seen[-1]["path"]), (201, "POST", "/eval/run"))

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.build_opener(NoRedirect).open(self.url + "/passports/moved", timeout=10)
        self.assertEqual(cm.exception.headers["Location"], "/passports/schemes")
        self.assertEqual(self.call("/passports/eval/run", {}, {"Origin": "https://evil.example"})[0], 403)

    def test_owner_password_guards_passport_data(self):
        self.config.update({"owner": {"password": "s3cret"}})
        for path in ("/passports/eval", "/passports/api/v1/passport/recognize"):
            status, data = self.call(path, {} if "recognize" in path else None, headers={"Origin": self.url})
            self.assertEqual((status, data.get("owner_password")), (401, True), path)
        self.assertEqual(FakeEditor.seen, [])                              # nothing reached the checker
        for path in ("/passports/", "/passports/docs", "/passports/openapi.json", "/passports/status"):
            self.assertEqual(self.call(path)[0], 201, path)                 # the page itself is open
        status, data = self.call("/passports/eval", headers={"X-Owner-Password": "s3cret"})
        self.assertEqual((status, data["path"]), (201, "/eval"))
        self.assertNotIn("x-owner-password", FakeEditor.seen[-1]["headers"])   # the password stays here

    def test_not_running(self):
        inbox_server.PASSPORTS_URL = "http://127.0.0.1:1"
        status, data = self.call("/passports/status")
        self.assertEqual(status, 502)
        self.assertIn("passport checker is not running", data["error"])
        status, ctype, out = self.call("/passports/", headers={"Accept": "text/html,*/*"}, raw=True)
        self.assertTrue(ctype.startswith("text/html"))
        self.assertIn(b"passport_analyzer", out)


class OneLiveStreamTests(unittest.TestCase):
    """A browser keeps 6 connections per site: the main page must hold only ONE /api/events stream."""
    def test_review_uses_the_stream_of_app_js(self):
        ui = ROOT / "operator_chat" / "inbox" / "ui"
        app, review = (ui / "app.js").read_text(encoding="utf-8"), (ui / "review.js").read_text(encoding="utf-8")
        self.assertEqual(app.count("new EventSource("), 1)
        self.assertIn("window.inboxLive = true", app)
        self.assertIn("'inbox:' + type", app)
        self.assertIn("if (!window.inboxLive)", review)                  # its own stream only without app.js
        self.assertIn("inbox:reviews", review)


class ShellTests(Http):
    def test_shell_script_is_served(self):
        status, ctype, out = self.call("/ui/shell.js", raw=True)
        self.assertEqual(status, 200)
        self.assertIn(b"inbox_view", out)
        page = self.call("/", raw=True)[2].decode()
        for part in ('id="rail"', '/ui/shell.js', 'data-view="editor"', 'data-view="owner"', 'data-open="settings"',
                     'data-tab="passports"', 'data-tab="receipts"', 'data-tab="files"', 'data-tab="backups"'):
            self.assertIn(part, page)
        self.assertNotIn('data-view="receipts"', page)                     # the checkers are tabs of the Docs window
        self.assertNotIn('data-view="passports"', page)
        self.assertIn(b"DOCS_TABS", out)                                   # old #receipts / #passports links open them
        docs = self.call("/ui/docs.js", raw=True)[2]
        self.assertIn(b"'/receipts/'", docs)
        self.assertIn(b"'/passports/'", docs)
        self.assertNotIn('data-view="debt"', page)                         # the Debt view was taken out


def load_start():
    spec = importlib.util.spec_from_file_location("start_launcher", ROOT / "start.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class LauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.start = load_start()

    def test_venv_python_path(self):
        rc = Path("rc-bot")
        self.assertEqual(self.start.venv_python(rc, windows=True), rc / "venv" / "Scripts" / "python.exe")
        self.assertEqual(self.start.venv_python(rc, windows=False), rc / "venv" / "bin" / "python")

    def test_pick_debt_python(self):
        rc = Path("rc-bot")
        pick = self.start.pick_debt_python
        everything = lambda p: True                                         # noqa: E731
        self.assertEqual(pick(rc, windows=True, exists=everything)[0], str(rc / "venv" / "Scripts" / "python.exe"))
        no_venv = lambda p: Path(p).name == "rc_debt.py"                    # noqa: E731
        self.assertEqual(pick(rc, windows=False, current="/usr/bin/python3", exists=no_venv,
                              playwright_here=lambda: True)[0], "/usr/bin/python3")
        python, why = pick(rc, windows=False, exists=no_venv, playwright_here=lambda: False)
        self.assertIsNone(python)
        self.assertIn("playwright", why)
        python, why = pick(rc, exists=lambda p: False)
        self.assertIsNone(python)
        self.assertIn("rc_debt.py", why)

    def test_pick_receipts_python(self):
        rd = Path("receipt_analyzer")
        pick = self.start.pick_receipts_python
        self.assertEqual(pick(rd, windows=True, exists=lambda p: True)[0], str(rd / "venv" / "Scripts" / "python.exe"))
        no_venv = lambda p: Path(p).name == "service.py"                    # noqa: E731
        self.assertEqual(pick(rd, windows=False, current="/usr/bin/python3", exists=no_venv,
                              has_modules=lambda: True)[0], "/usr/bin/python3")
        python, why = pick(rd, windows=True, exists=no_venv, has_modules=lambda: False)
        self.assertIsNone(python)
        self.assertIn("requirements.txt", why)
        python, why = pick(rd, exists=lambda p: False)
        self.assertIsNone(python)
        self.assertIn("service.py", why)

    def test_pick_passports_python(self):
        pd = Path("passport_analyzer")
        pick = self.start.pick_passports_python
        self.assertEqual(pick(pd, windows=True, exists=lambda p: True)[0], str(pd / "venv" / "Scripts" / "python.exe"))
        no_venv = lambda p: Path(p).name == "service.py"                    # noqa: E731
        python, why = pick(pd, windows=True, exists=no_venv, has_modules=lambda: False)
        self.assertIsNone(python)
        self.assertIn("passport_analyzer", why)
        self.assertIn("document_processing", self.start.PASSPORTS_MODULES)

    def test_missing_modules(self):
        import sys
        self.assertEqual(self.start.missing_modules(sys.executable, ("json", "no_such_module_xyz")), ["no_such_module_xyz"])
        self.assertEqual(self.start.missing_modules("/nonexistent/python", ("json",)), [])

    def test_start_service_without_folder_says_why(self):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertIsNone(self.start.start_passports(Path("/nonexistent/passport_analyzer")))
        self.assertIn("[passports] not started", out.getvalue())

    def test_is_editor_ignores_proxies(self):
        import os
        from unittest import mock

        class Health(BaseHTTPRequestHandler):
            def do_GET(self):
                data = b'{"status": "ok", "chat_engine": "builtin"}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Health)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "http_proxy": "http://127.0.0.1:1",
                                              "NO_PROXY": "", "no_proxy": ""}):
                self.assertTrue(self.start.is_editor(srv.server_address[1]))
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertFalse(self.start.is_editor(1))

    def test_pump_survives_a_console_that_cannot_print(self):
        import io
        import subprocess
        import sys
        from unittest import mock
        script = "import sys\nfor i in range(3000): sys.stdout.write('строка %d\\n' % i)\n"
        proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")
        with mock.patch.object(sys, "stdout", out):
            self.start.pump(proc)                       # the Cyrillic lines cannot be printed in ASCII
        self.assertEqual(proc.wait(5), 0)               # but the pipe was drained to the end
        proc.stdout.close()
        out.flush()
        text = out.buffer.getvalue().decode("ascii")
        self.assertIn("[debt] ?????? 2999", text)

    def test_port_open(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeEditor)
        try:
            self.assertTrue(self.start.port_open(srv.server_address[1]))
        finally:
            srv.server_close()
        self.assertFalse(self.start.port_open(1))


if __name__ == "__main__":
    unittest.main()
