"""HTTP server of the inbox.

GET  /                            the chat page
GET  /ui/<file>                   page scripts and styles
GET  /media/<file>                photos from guests
GET  /api/events                  live updates (Server-Sent Events): message, chat, typing, notification
GET  /api/chats                   all chats, newest first
GET  /api/chats/<id>/messages
POST /api/chats/<id>/read         mark the chat read
POST /api/chats/<id>/mode         {"mode": "manager" | "ai"}   take over / give back to the AI
POST /api/chats/<id>/send         {"text": "..."}               the manager writes (takes over if needed)
POST /api/chats/<id>/resolve      clear "needs manager"
POST /api/chats/<id>/restart      start the scenario again
POST /api/chats/<id>/ai           "AI reply": the AI answers the guest messages it has not seen yet (manual trigger)
POST /api/chats/<id>/context      reload the listing and booking (Avito)
GET  /api/chats/<id>/steps        the chat's phase and the staff/system/timer steps the operator can take now
POST /api/chats/<id>/event        {"event": id}  take one of those steps (like the editor's Simulate buttons)
POST /api/chats/<id>/debt         {"address"?, "date"?}  RealtyCalendar debt of this chat's booking (rc_debt service)
GET  /api/realty/status           is the RealtyCalendar service reachable
GET|PUT|POST /editor/...          the blueprint editor (http://127.0.0.1:8080), passed through so it opens in this window
GET|PUT|POST /receipts/...        the receipt checker (receipt_analyzer/service.py, http://127.0.0.1:8000), the same way
GET|PUT|POST /passports/...       the passport checker (passport_analyzer/service.py, http://127.0.0.1:8002), the same way
GET  /api/chats/<id>/avito-raw    ask Avito again and show the raw answers (to check the API)
GET  /booking?q=...                the booking page: details as text, and every Avito request as JSON (like Postman)
GET  /str/order/seller/<number>   the same page for an order, so an Avito order link works with this app's address
GET  /api/avito/order?q=...       the data of that page: chat id or link, or order link or number
GET  /api/notifications
POST /api/notifications/read      {"chat_id"?: id}
POST /api/test-message            {"channel", "name", "text", "image"?, "settings"?, "restart"?}   a fake guest message
                                  settings: {"apartment_id", "check_in", "nights", "guests", "data": {live data id: value}}
                                  (empty = the real value); restart: start the scenario of this test chat again
GET  /api/test-options            {"variables": [...], "apartments": [...]}   what the Test message window can set
GET  /api/settings | PUT /api/settings
GET  /api/keys | PUT /api/keys    Avito keys and RealtyCalendar login in the .env files (values never sent back;
                                  PUT {"avito"?: {KEY: value}, "realty"?: {...}} needs X-Owner-Password if set)
POST /api/keys/reload             {"what": "avito" | "realty"}  use the new keys now (X-Owner-Password if set)
POST /api/keys/test               {"what": "realty"}  log in to RealtyCalendar now with the saved login (owner)
GET  /api/schemes                 schemes of the blueprint editor
GET  /api/status                  Telegram connection, AI mode, scheme
GET  /api/avito/whoami            check Avito now: token, who am I, chats (for Settings)
GET  /api/avito/booking?chat=...  raw booking details of any Avito chat, by id or link (for Settings)
GET  /api/avito/booking/<chat id>             booking details of an Avito chat as JSON, e.g. .../u2i-mksF_O96GppIYshxreJ0WA
GET  /profile/messenger/channel/<chat id>     the same, so an Avito chat link works with this app's address
GET  /owner                        the owner page: apartments and instructions for the AI
GET  /api/apartments              {"general", "apartments": [...]}          (X-Owner-Password if one is set)
POST /api/apartments              {"name", "address", ...}  add an apartment (X-Owner-Password if one is set)
PUT  /api/apartments/<id>         change one; DELETE /api/apartments/<id> removes it (X-Owner-Password if set)
PUT  /api/apartments/general      {"general"?, "general_after"?}  instructions for all apartments, before/after passport
GET  /api/apartments/<id>/preview the exact texts the AI gets for that apartment, before and after the passport
                                  (all /api/apartments calls but /names: X-Owner-Password if set; 5 wrong -> 429)
GET  /api/apartments/names        [{"id", "name", "active"}]  for the chat's apartment picker (open to operators)
POST /api/chats/<id>/apartment    {"apartment_id": id | null}  the chat's apartment; null = found by the listing
POST /api/chats/<id>/payment      {"payment_method": text | ""}  this chat's payment method; "" = the default of Settings
GET  /api-docs                     the API keys tab: Avito keys and the RealtyCalendar login (api.html, api.js)
GET  /api/openapi.json             the OpenAPI description (openapi.py)
POST /api/assistant/apartments     {"prompt"}  Qwen changes the apartments (all or nothing, rollback copy kept);
                                   deletes are NOT done: they come back in "pending" for the owner to confirm
POST /api/assistant/ops            {"ops": [...], "label"?}  the same operations without Qwen (the MCP server uses it)
GET  /api/assistant/pending        deletes waiting for the owner; POST /api/assistant/pending/<id> {"approve": bool}
GET  /api/assistant/history        rollback points; POST /api/assistant/rollback {"snapshot": id}
POST /api/assistant/ask-api        {"question"}  Qwen explains this API, with examples
                                   (all /api/assistant calls but ask-api: X-Owner-Password if set)
GET  /webhook/whatsapp            Meta's verification
POST /webhook/whatsapp            WhatsApp Cloud API messages
GET  /api/photos                  guests with photos and when each is deleted (X-Owner-Password if set)
GET  /api/photos/<chat_id>.zip    one guest's photos as a .zip;  POST /api/photos/cleanup  delete old ones now
GET  /api/backups                 the daily backups;  POST /api/backups  make one now (X-Owner-Password if set)
GET  /api/reviews                 open owner reviews: passport / receipt photos (X-Owner-Password if set)
POST /api/reviews/<id>            {"approve": true|false, "note"?}  takes the phase's pass or fail step
POST /api/reviews/<id>/check      read the passport / receipt photo again with its checker (result comes live)
GET  /api/engineer               {"configured", "unlocked"}  engineer mode (inbox/engineer.py)
POST /api/engineer/unlock        {"password"}  unlock the engineer tools in this browser (HttpOnly cookie, 12 h)
POST /api/engineer/lock          lock them again
     Engineer only (403 while locked, when an engineer password is set; scripts send X-Engineer-Password):
     /editor/..., /api/test-message, /api/test-options, /api/schemes, changing "scheme" or "scheme_dir" in
     PUT /api/settings; test chats are left out of GET /api/chats while locked.
POST /webhook/<channel>           any other site: {"chat_id", "name", "text", "image"?}; header X-Inbox-Secret if set

No login: keep it on 127.0.0.1, or put it behind a password if you open it to the internet for webhooks.
"""
from __future__ import annotations

import binascii
import hmac
import json
import mimetypes
import os
import queue
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import connectors, keys
from .config import MASK
from .engineer import EngineerGate
from .photos import NAME_RE as MEDIA_NAME_RE
from .connectors import CHANNELS

UI_DIR = Path(__file__).parent / "ui"
UI_FILES = {"index.html": "text/html; charset=utf-8", "app.js": "text/javascript; charset=utf-8",
            "style.css": "text/css; charset=utf-8", "booking.html": "text/html; charset=utf-8",
            "booking.js": "text/javascript; charset=utf-8"}
UI_FILES["shell.js"] = "text/javascript; charset=utf-8"
UI_FILES["engineer.js"] = "text/javascript; charset=utf-8"    # engineer mode: Ctrl+Shift+E       # the left rail: Chats, Editor, Owner
PAGE_RE = re.compile(r"^/(?:booking(?:/.*)?|str/order/seller/\d+/?)$")
MAX_BODY = 15_000_000
CHAT_RE = re.compile(r"^/api/chats/(\d+)/(messages|read|mode|send|resolve|restart|context|avito-raw|ai|debt|steps|event)$")
MEDIA_RE = MEDIA_NAME_RE                                         # photos and files from guests (photos.py)
BOOKING_RE = re.compile(r"^/(?:api/avito/booking|profile/messenger/channel)/(.+)$")
CHANNEL_RE = re.compile(r"^/webhook/([a-z0-9_]{2,32})$")
# ---------- owner page: apartments and instructions ----------
UI_FILES.update({"owner.html": "text/html; charset=utf-8", "owner.js": "text/javascript; charset=utf-8"})
UI_FILES.update({"api.html": "text/html; charset=utf-8", "api.js": "text/javascript; charset=utf-8",
                 "qwen.js": "text/javascript; charset=utf-8", "review.js": "text/javascript; charset=utf-8",
                 "docs.js": "text/javascript; charset=utf-8"})
REVIEW_RE = re.compile(r"^/api/reviews(?:/([0-9a-f]{12})(/check)?)?$")
PHOTOS_RE = re.compile(r"^/api/photos(?:/(\d+)\.zip)?$")
ASSIST_RE = re.compile(r"^/api/assistant/(apartments|ops|pending|history|rollback|ask-api)(?:/([0-9a-f]{12}))?$")
APT_RE = re.compile(r"^/api/apartments(?:/([a-z0-9][a-z0-9_-]{0,63})(/preview)?)?$")
CHAT_APT_RE = re.compile(r"^/api/chats/(\d+)/apartment$")
CHAT_PAY_RE = re.compile(r"^/api/chats/(\d+)/payment$")
# settings only the owner changes when an owner password is set (they decide money, guest data and what the AI says)
OWNER_SETTINGS = ("photos", "backup", "my_rules", "admin_phone", "work_hours", "payment", "deposit", "stay_messages")
OWNER_MAX_FAILS = 5           # wrong owner passwords in a row before every further wrong one locks the API ...
OWNER_LOCK_SECONDS = 60       # ... for this long (answer 429)


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def foreign_host(headers, bound_host: str) -> bool:
    """True when a server that listens only on this computer gets a request for another host name: a website that
    points its own name at 127.0.0.1 (DNS rebinding) would otherwise read and change everything here.
    Extra names (a tunnel, a reverse proxy) go in the INBOX_ALLOWED_HOSTS environment variable, comma separated."""
    if bound_host not in LOOPBACK:
        return False                                    # opened to the network on purpose (--host 0.0.0.0)
    host = (headers.get("Host") or "").strip().lower()
    name = host[1:host.index("]")] if host.startswith("[") and "]" in host else host.rsplit(":", 1)[0]
    extra = {h.strip().lower() for h in os.environ.get("INBOX_ALLOWED_HOSTS", "").split(",") if h.strip()}
    return name not in LOOPBACK | extra


def cross_site(headers) -> bool:
    """True for a request a browser sent from another website (CSRF): a page the operator has open elsewhere must
    not be able to send messages, change settings or restart things here. Requests without an Origin header (curl,
    webhooks from n8n, Meta, Telegram) are not from a browser page and are allowed."""
    if (headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
        return True
    origin = headers.get("Origin")
    if origin is None:
        return False
    return urlparse(origin).netloc.lower() != (headers.get("Host") or "").lower()


# ---------- the blueprint editor in this window: /editor/... is passed to the editor's own server ----------
EDITOR_URL = os.environ.get("INBOX_EDITOR_URL", "http://127.0.0.1:8080")
EDITOR_TIMEOUT = 600          # the editor's AI calls (generate, modify, chat) can take minutes
EDITOR_RE = re.compile(r"^/editor(?:/|$|\?)")
EDITOR_DOWN = ("The blueprint editor is not running at {url} ({reason}). Start everything with start.bat "
               "(or start.py), or run rent_workflow_studio\\run.bat.")


SECURITY_HEADERS = {"X-Frame-Options": "SAMEORIGIN", "Content-Security-Policy": "frame-ancestors 'self'",
                    "X-Content-Type-Options": "nosniff"}
EDITOR_PASS_BACK = ("Location", "Content-Disposition", "Cache-Control")    # the editor's headers that matter


def proxy_editor(handler, method: str) -> None:
    """Pass one request under /editor/ to the editor's server (with /editor taken off the path) and send back its
    status, Content-Type, body and EDITOR_PASS_BACK headers. Only Accept, Content-Type and the body go along:
    no Origin, Sec-Fetch-Site or Cookie."""
    proxy_to(handler, method, "/editor", EDITOR_URL, EDITOR_TIMEOUT, editor_down)


# ---------- the receipt checker (receipt_analyzer/service.py) in this window: /receipts/... ----------
RECEIPTS_URL = os.environ.get("INBOX_RECEIPTS_URL", "http://127.0.0.1:8000")
RECEIPTS_TIMEOUT = 600        # an accuracy run over many test receipts can take minutes
RECEIPTS_RE = re.compile(r"^/receipts(?:/|$|\?)")
RECEIPTS_DOWN = ("The receipt checker is not running at {url} ({reason}). Start everything with start.bat "
                 "(or start.py); it needs receipt_analyzer\\venv, see README_FIRST.txt.")


def proxy_receipts(handler, method: str) -> None:
    """/receipts/... to the receipt checker, like the editor. It is told its prefix (X-Forwarded-Prefix) so its
    Swagger sends Try-it-out requests back through here."""
    proxy_to(handler, method, "/receipts", RECEIPTS_URL, RECEIPTS_TIMEOUT, receipts_down,
             {"X-Forwarded-Prefix": "/receipts"}, keep_prefix_in_redirects=True)


def local_location(location: str, prefix: str, base_url: str) -> str:
    """A redirect of the service (http://127.0.0.1:8000/eval or /eval) as a path under prefix in this window."""
    up = urlparse(base_url)
    loc = urlparse(location)
    if loc.netloc and loc.netloc != up.netloc:
        return location                          # somewhere else entirely: leave it
    path = loc.path or "/"
    if not path.startswith("/"):
        return location                          # relative to the current page: already under the prefix
    return prefix + path + (("?" + loc.query) if loc.query else "")


# ---------- the passport checker (passport_analyzer/service.py): /passports/... ----------
PASSPORTS_URL = os.environ.get("INBOX_PASSPORTS_URL", "http://127.0.0.1:8002")
PASSPORTS_TIMEOUT = 900       # loading the models and an accuracy run over many passports take a while
PASSPORTS_RE = re.compile(r"^/passports(?:/|$|\?)")
PASSPORTS_DOWN = ("The passport checker is not running at {url} ({reason}). Start everything with start.bat "
                  "(or start.py); it needs passport_analyzer\\venv with RussianDocsOCR, see README_FIRST.txt.")


PASSPORTS_OPEN = {"/", "/docs", "/openapi.json", "/status", "/health"}   # no passport data in these


def passports_need_owner(path: str) -> bool:
    """Passport data (test results, recognition) needs the owner password when one is set; the page itself not."""
    rest = urlparse(path).path[len("/passports"):] or "/"
    return rest not in PASSPORTS_OPEN


def proxy_passports(handler, method: str) -> None:
    proxy_to(handler, method, "/passports", PASSPORTS_URL, PASSPORTS_TIMEOUT, passports_down,
             {"X-Forwarded-Prefix": "/passports"}, keep_prefix_in_redirects=True)


def passports_down(handler, status: int, reason: str) -> None:
    service_down(handler, status, PASSPORTS_DOWN.format(url=PASSPORTS_URL, reason=reason),
                 "The passport checker is not running", "Passports are off")


def receipts_down(handler, status: int, reason: str) -> None:
    service_down(handler, status, RECEIPTS_DOWN.format(url=RECEIPTS_URL, reason=reason),
                 "The receipt checker is not running", "Receipts are off")


def proxy_to(handler, method: str, prefix: str, base_url: str, timeout: int, down, extra: dict | None = None,
             keep_prefix_in_redirects: bool = False) -> None:
    """Pass one request under prefix/ to base_url with the prefix taken off; see proxy_editor."""
    import http.client
    import socket
    path = handler.path[len(prefix):]
    if not path.startswith("/"):                 # /editor or /editor?x: relative links need the slash
        return handler._raw(301, b"", "text/plain; charset=utf-8", headers={"Location": prefix + "/" + path})
    body = None
    if method in ("POST", "PUT"):
        try:
            length = int(handler.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            # the body is not read: the connection cannot be used again
            return handler._raw(413, b'{"error": "body too large"}', "application/json; charset=utf-8",
                                headers={"Connection": "close"})
        body = handler.rfile.read(length)
    up = urlparse(base_url)
    headers = {"Host": up.netloc, **(extra or {})}
    if handler.headers.get("Accept"):
        headers["Accept"] = handler.headers["Accept"]
    if body is not None:
        headers["Content-Type"] = handler.headers.get("Content-Type") or "application/json"
        headers["Content-Length"] = str(len(body))
    conn = http.client.HTTPConnection(up.hostname or "127.0.0.1", up.port or 80, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers)
        r = conn.getresponse()
        status, ctype, data = r.status, r.getheader("Content-Type") or "application/octet-stream", r.read()
        back = {k: r.getheader(k) for k in EDITOR_PASS_BACK if r.getheader(k)}
        if keep_prefix_in_redirects and back.get("Location"):
            back["Location"] = local_location(back["Location"], prefix, base_url)
    except (socket.timeout, TimeoutError):
        return down(handler, 504, f"no answer in {timeout} s")
    except (OSError, http.client.HTTPException) as exc:
        return down(handler, 502, getattr(exc, "strerror", None) or str(exc) or type(exc).__name__)
    finally:
        conn.close()
    handler._raw(status, data, ctype, headers=back)


def editor_down(handler, status: int, reason: str) -> None:
    service_down(handler, status, EDITOR_DOWN.format(url=EDITOR_URL, reason=reason), "The editor is not running",
                 "Editor is off")


def service_down(handler, status: int, text: str, heading: str, title: str) -> None:
    if "text/html" in (handler.headers.get("Accept") or ""):          # the view's frame: a readable page
        import html
        page = ("<!doctype html><meta charset='utf-8'><meta name='color-scheme' content='light dark'><title>" + title +
                "</title><body style=\"font:15px/1.4 "
                "-apple-system,'Segoe UI',Roboto,Arial,sans-serif;padding:40px;color:#707579\"><h2 style='color:#e53935'>"
                + heading + "</h2><p>" + html.escape(text) + "</p><p>Then reload this page.</p></body>")
        return handler._raw(status, page.encode("utf-8"), "text/html; charset=utf-8")
    handler._send(status, {"error": text})


def make_handler(engine, poller=None, avito_poller=None):
    store, bus, config = engine.store, engine.bus, engine.config
    from .assistant import Assistant, AssistantError, NeedsConfirm
    from . import openapi
    assistant = Assistant(engine.apartments, engine.client, engine.media_dir.parent)
    api_spec = openapi.spec()
    import threading
    owner_guard = {"lock": threading.Lock(), "fails": 0, "until": 0.0}     # wrong owner passwords (in memory)
    gate = EngineerGate(config)                                            # engineer mode: editor, scheme, test chats
    reload_lock = threading.Lock()

    def reload_avito() -> tuple:
        """Stop the Avito reading and start it again with the keys now in .env (Settings -> Keys)."""
        nonlocal avito_poller
        from .avito import AvitoClient, AvitoPoller
        if not reload_lock.acquire(timeout=1):
            return 409, {"error": "Avito is already being reloaded"}
        try:
            old = avito_poller
            if old is not None:
                old.stopped.set()
                old.join(60)
                if old.is_alive():
                    return 409, {"error": "the old Avito reading is still busy; press Reload again in a minute"}
            client = AvitoClient.from_env()
            engine.avito = client
            if client is None:
                avito_poller = None
                return 200, {"ok": False, "status": "Avito is off: AVITO_CLIENT_ID or AVITO_CLIENT_SECRET is empty"}
            from .avito import poll_seconds
            every = poll_seconds()
            try:
                client.token(force=True)
                note = "Avito accepted the keys; reading chats every %g s" % every
                ok = True
            except Exception as exc:  # noqa: BLE001 - shown to the owner; the reader keeps trying
                note, ok = f"keys saved, but Avito refused them: {exc}"[:300], False
            avito_poller = AvitoPoller(client, engine, every)
            avito_poller.start()
            return 200, {"ok": ok, "status": note}
        finally:
            reload_lock.release()

    def keys_view() -> dict:
        data = keys.status()
        data["avito"]["status"] = avito_poller.status if avito_poller else "off (no keys)"
        return data

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _raw(self, status: int, data: bytes, ctype: str, cache: bool = False, headers: dict | None = None) -> None:
            headers = dict(headers or {})
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", headers.pop("Cache-Control", None) or ("max-age=86400" if cache else "no-store"))
            for k, v in list(SECURITY_HEADERS.items()) + list(headers.items()):   # no other website may frame this app
                self.send_header(k, v)
            if headers.get("Connection") == "close":
                self.close_connection = True
            self.end_headers()
            self.wfile.write(data)

        def _send(self, status: int, payload) -> None:
            self._raw(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _body(self) -> dict | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._send(413, {"error": "body too large"})
                return None
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send(400, {"error": "body must be JSON"})
                return None
            if not isinstance(body, dict):
                self._send(400, {"error": "body must be a JSON object"})
                return None
            return body

        # ---------- GET ----------
        def do_GET(self) -> None:  # noqa: N802
            ap = avito_poller            # one look: Reload Avito may swap it meanwhile
            if foreign_host(self.headers, self.server.server_address[0]) and not self.path.startswith("/webhook/"):
                return self._send(421, {"error": "unknown host name; open this app at 127.0.0.1 or localhost"})
            if EDITOR_RE.match(self.path):
                return self._editor("GET")
            if RECEIPTS_RE.match(self.path):
                return proxy_receipts(self, "GET")
            if PASSPORTS_RE.match(self.path):
                if passports_need_owner(self.path):
                    refused = self._owner_auth()
                    if refused:
                        return self._send(*refused)
                return proxy_passports(self, "GET")
            url = urlparse(self.path)
            path = url.path
            if path in ("/", "/index.html"):
                path = "/ui/index.html"
            elif PAGE_RE.match(path):
                path = "/ui/booking.html"
            if path in ("/owner", "/owner/"):
                path = "/ui/owner.html"
            if path in ("/api-docs", "/api-docs/"):
                path = "/ui/api.html"
            if path == "/api/openapi.json":
                return self._send(200, api_spec)
            if REVIEW_RE.match(path):
                return self._reviews("GET", path, {})
            if PHOTOS_RE.match(path) or path == "/api/backups":
                return self._documents("GET", path, {})
            if ASSIST_RE.match(path):
                return self._assistant("GET", path, {})
            if path.startswith("/ui/") and path[4:] in UI_FILES:
                return self._raw(200, (UI_DIR / path[4:]).read_bytes(), UI_FILES[path[4:]])
            m = MEDIA_RE.match(path)
            if m:
                f = engine.media_dir / m.group(1)
                if not f.is_file():
                    return self._send(404, {"error": "not found"})
                if f.suffix not in (".jpg", ".png", ".webp", ".gif"):    # a guest's file is only downloaded, never opened here
                    return self._raw(200, f.read_bytes(), "application/octet-stream",
                                     headers={"Content-Disposition": f'attachment; filename="{f.name}"'})
                return self._raw(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "image/jpeg", cache=True)
            if path == "/api/events":
                return self._events()
            if path == "/api/chats":
                hide_tests = not gate.unlocked(self.headers) if gate.configured() else False
                return self._send(200, {"chats": [engine.chat_view(c["id"]) for c in store.chats()
                                                  if not (hide_tests and c["external_id"].startswith("test:"))]})
            if path == "/api/engineer":
                return self._send(200, gate.status(self.headers))
            if path in ("/api/test-options", "/api/schemes"):
                refused = self._engineer_refused()
                if refused:
                    return self._send(*refused)
            if path == "/api/test-options":
                return self._send(200, engine.test_options())
            if APT_RE.match(path):
                return self._apartments("GET", path, {})
            m = CHAT_RE.match(path)
            if m and m.group(2) == "avito-raw":
                if not store.chat(int(m.group(1))):
                    return self._send(404, {"error": "chat not found"})
                if ap is None:
                    return self._send(400, {"error": "Avito is not connected: add the keys in Settings -> Keys and press Reload Avito"})
                return self._send(200, ap.debug(int(m.group(1))))
            if m and m.group(2) == "steps":
                if not store.chat(int(m.group(1))):
                    return self._send(404, {"error": "chat not found"})
                return self._send(200, engine.steps(int(m.group(1))))
            if m and m.group(2) == "messages":
                chat_id = int(m.group(1))
                if not store.chat(chat_id):
                    return self._send(404, {"error": "chat not found"})
                return self._send(200, {"chat": engine.chat_view(chat_id), "messages": store.messages(chat_id)})
            if path == "/api/notifications":
                return self._send(200, {"notifications": store.notifications()})
            if path == "/api/settings":
                return self._send(200, {"settings": config.public(), "channels": CHANNELS})
            if path == "/api/keys":                      # only "set" and a short hint, never the values
                return self._send(200, keys_view())
            if path == "/api/schemes":
                d = config.scheme_dir()
                names = sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []
                return self._send(200, {"schemes": names, "folder": str(d)})
            if path == "/api/avito/booking":
                if ap is None:
                    return self._send(400, {"error": "Avito is not connected: add the keys in Settings -> Keys and press Reload Avito", "steps": []})
                text = (parse_qs(url.query).get("chat") or [""])[0]
                return self._send(200, ap.debug_by_avito_id(text))
            if path == "/api/avito/order":
                q = (parse_qs(url.query).get("q") or [""])[0]
                if ap is None:
                    return self._send(400, {"input": q, "requests": [], "details": None,
                                            "error": "Avito is not connected: add the keys in Settings -> Keys and press Reload Avito"})
                return self._send(200, ap.order_page(q))
            m = BOOKING_RE.match(path)
            if m:
                if ap is None:
                    return self._send(400, {"error": "Avito is not connected: add the keys in Settings -> Keys and press Reload Avito"})
                status, data = ap.booking_by_chat(unquote(m.group(1)))
                return self._send(status, data)
            if path == "/api/avito/whoami":
                if ap is None:
                    from .avito import keys_info
                    from .config import ROOT
                    return self._send(200, {"ok": False, "keys": keys_info(), "steps": [], "env_file": str(ROOT / ".env"),
                                            "error": "Avito is off: AVITO_CLIENT_ID and AVITO_CLIENT_SECRET are not in .env. "
                                                     "Add them in Settings -> Keys and press Reload Avito."})
                return self._send(200, ap.whoami())
            if path == "/api/realty/status":
                return self._send(200, engine.realty_status())
            if path == "/api/status":
                cfg = config.get()
                avito = ap.status if ap else "off (no keys: Settings -> Keys)"
                return self._send(200, {"telegram": poller.status if poller else "off", "avito": avito, "ai_mode": cfg["ai_mode"],
                                        "ai_trigger": cfg["ai_trigger"],
                                        "scheme": cfg["scheme"], "model": getattr(getattr(engine.client, "config", None), "model", "")})
            if path == "/webhook/whatsapp":
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                challenge = connectors.whatsapp_verify(config.get(), q)
                if challenge is None:
                    return self._send(403, {"error": "verify token does not match"})
                return self._raw(200, challenge.encode("utf-8"), "text/plain; charset=utf-8")
            self._send(404, {"error": "not found"})

        def _events(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = bus.subscribe()
            try:
                self.wfile.write(b"event: hello\ndata: {}\n\n")
                self.wfile.flush()
                while True:
                    try:
                        kind, data = q.get(timeout=15)
                        chunk = f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                    except queue.Empty:
                        chunk = ": ping\n\n"
                    self.wfile.write(chunk.encode("utf-8"))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                bus.unsubscribe(q)
                self.close_connection = True

        # ---------- POST / PUT ----------
        def do_PUT(self) -> None:  # noqa: N802
            if foreign_host(self.headers, self.server.server_address[0]) and not self.path.startswith("/webhook/"):
                return self._send(421, {"error": "unknown host name; open this app at 127.0.0.1 or localhost"})
            if cross_site(self.headers):
                return self._send(403, {"error": "request from another website refused"})
            if EDITOR_RE.match(self.path):
                return self._editor("PUT")
            if RECEIPTS_RE.match(self.path):
                return proxy_receipts(self, "PUT")
            if PASSPORTS_RE.match(self.path):
                if passports_need_owner(self.path):
                    refused = self._owner_auth()
                    if refused:
                        return self._send(*refused)
                return proxy_passports(self, "PUT")
            if APT_RE.match(urlparse(self.path).path):
                body = self._body()
                return None if body is None else self._apartments("PUT", urlparse(self.path).path, body)
            if urlparse(self.path).path == "/api/keys":
                refused = self._owner_auth()
                if refused:
                    return self._send(*refused)
                body = self._body()
                if body is None:
                    return
                try:
                    result = keys.save(body)
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
                if "RC_API_TOKEN" in result["changed"].get("realty", []):          # the inbox sends the same X-Token
                    token = keys.read_env(keys.env_file("realty")).get("RC_API_TOKEN", "")
                    try:
                        config.update({"realty": {"token": token}})
                    except ValueError as exc:
                        result["warning"] = f"login saved, but the inbox's token was not changed: {exc}"
                return self._send(200, {**result, **keys_view()})
            if self.path != "/api/settings":
                return self._send(404, {"error": "not found"})
            body = self._body()
            if body is None:
                return
            if "engineer" in body:
                return self._send(403, {"error": "the engineer password is set in settings.bat (INBOX_ENGINEER_PASSWORD) "
                                                 "or config.json, not here"})
            now = config.get()
            if any(k in body and body[k] != now[k] for k in ("scheme", "scheme_dir")):
                refused = self._engineer_refused()
                if refused:
                    return self._send(*refused)
            owner = body.get("owner")
            # passports are deleted, backups and the owner's rules: with an owner password, only the owner changes them
            if any(k in body for k in OWNER_SETTINGS) and self._changes_owner_settings(body):
                refused = self._owner_auth()
                if refused:
                    return self._send(*refused)
            if isinstance(owner, dict) and "password" in owner and owner["password"] != MASK:
                refused = self._owner_auth()
                if refused:
                    return self._send(*refused)
            try:
                config.update(body)
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            except OSError as exc:                      # e.g. antivirus holds config.json: nothing was changed
                return self._send(500, {"error": f"settings not saved: {exc}"})
            self._send(200, {"settings": config.public()})

        def do_DELETE(self) -> None:  # noqa: N802
            if foreign_host(self.headers, self.server.server_address[0]):
                return self._send(421, {"error": "unknown host name; open this app at 127.0.0.1 or localhost"})
            if cross_site(self.headers):
                return self._send(403, {"error": "request from another website refused"})
            path = urlparse(self.path).path
            if not APT_RE.match(path):
                return self._send(404, {"error": "not found"})
            body = self._body()
            if body is not None:
                self._apartments("DELETE", path, body)

        def do_POST(self) -> None:  # noqa: N802
            if foreign_host(self.headers, self.server.server_address[0]) and not self.path.startswith("/webhook/"):
                return self._send(421, {"error": "unknown host name; open this app at 127.0.0.1 or localhost"})
            if cross_site(self.headers):
                return self._send(403, {"error": "request from another website refused"})
            if EDITOR_RE.match(self.path):
                return self._editor("POST")
            if RECEIPTS_RE.match(self.path):
                return proxy_receipts(self, "POST")
            if PASSPORTS_RE.match(self.path):
                if passports_need_owner(self.path):
                    refused = self._owner_auth()
                    if refused:
                        return self._send(*refused)
                return proxy_passports(self, "POST")
            path = urlparse(self.path).path
            body = self._body()
            if body is None:
                return
            if APT_RE.match(path):
                return self._apartments("POST", path, body)
            if path == "/api/keys/reload":
                refused = self._owner_auth()
                if refused:
                    return self._send(*refused)
                what = body.get("what")
                if what == "avito":
                    return self._send(*reload_avito())
                if what == "realty":
                    ok, note = keys.restart_realty()
                    return self._send(200 if ok else 409, {"ok": ok, "status": note} if ok else {"error": note})
                return self._send(400, {"error": "what must be avito or realty"})
            if path == "/api/keys/test":
                refused = self._owner_auth()
                if refused:
                    return self._send(*refused)
                if body.get("what") != "realty":
                    return self._send(400, {"error": "what must be realty (Avito: Reload Avito checks the keys)"})
                return self._send(200, engine.realty_login_check())
            if REVIEW_RE.match(path):
                return self._reviews("POST", path, body)
            if path in ("/api/backups", "/api/photos/cleanup"):
                return self._documents("POST", path, body)
            if ASSIST_RE.match(path):
                return self._assistant("POST", path, body)
            m = CHAT_APT_RE.match(path)
            if m:
                return self._chat_apartment(int(m.group(1)), body)
            m = CHAT_PAY_RE.match(path)
            if m:
                return self._chat_payment(int(m.group(1)), body)
            m = CHAT_RE.match(path)
            if m:
                return self._chat_action(int(m.group(1)), m.group(2), body)
            if path == "/api/notifications/read":
                cid = body.get("chat_id")
                store.mark_notifications_read(int(cid) if isinstance(cid, int) else None)
                bus.publish("notifications_read", {"chat_id": cid})
                return self._send(200, {"ok": True})
            if path == "/api/engineer/unlock":
                status, answer, extra = gate.unlock(body.get("password"))
                return self._raw(status, json.dumps(answer).encode("utf-8"), "application/json; charset=utf-8",
                                 headers=extra)
            if path == "/api/engineer/lock":
                status, answer, extra = gate.lock(self.headers)
                return self._raw(status, json.dumps(answer).encode("utf-8"), "application/json; charset=utf-8",
                                 headers=extra)
            if path == "/api/test-message":
                refused = self._engineer_refused()
                if refused:
                    return self._send(*refused)
                channel = body.get("channel") or "test"
                if channel not in CHANNELS and channel != "test":
                    return self._send(400, {"error": "unknown channel"})
                name = str(body.get("name") or "").strip() or "Test guest"
                text, image = str(body.get("text") or ""), body.get("image")
                if not text.strip() and not image:
                    return self._send(400, {"error": "write a text or attach a photo"})
                if image and not (isinstance(image, str) and image.startswith("data:image/")):
                    return self._send(400, {"error": "image must be a data:image/... URL"})
                # test chats never send anywhere: they live in the "test" connector, labelled with the chosen channel
                ext = "test:" + channel + ":" + name.lower()
                settings = body.get("settings")
                if settings is not None:
                    try:
                        engine.check_test_settings(settings)          # before the chat exists: a refusal leaves nothing
                    except ValueError as exc:
                        return self._send(400, {"error": str(exc)})
                if settings is not None or body.get("restart"):
                    chat = store.upsert_chat(channel, ext, name)
                    if settings is not None:
                        engine.set_test_settings(chat["id"], settings)
                    if body.get("restart"):
                        engine.restart_scenario(chat["id"])
                msg = engine.incoming(channel, ext, name, text, image)
                store.update_chat(msg["chat_id"], username="test chat")
                return self._send(200, {"message": msg})
            if path == "/webhook/whatsapp":
                if not config.get()["whatsapp"]["enabled"]:
                    return self._send(403, {"error": "WhatsApp is off in Settings"})
                # shortcut: Meta's X-Hub-Signature-256 is not checked (needs the app secret); add it before WhatsApp
                # is opened to the internet through a tunnel
                n = connectors.whatsapp_incoming(config.get(), body, engine)
                return self._send(200, {"received": n})
            m = CHANNEL_RE.match(path)
            if m:
                secret = config.get()["webhook"]["secret"]
                if not secret and foreign_host(self.headers, self.server.server_address[0]):
                    return self._send(403, {"error": "set a webhook secret in Settings before opening this to the internet"})
                if secret and not hmac.compare_digest((self.headers.get("X-Inbox-Secret") or "").encode(), secret.encode()):
                    return self._send(403, {"error": "wrong X-Inbox-Secret"})
                chat_id, text, image = body.get("chat_id"), str(body.get("text") or ""), body.get("image")
                if not chat_id or (not text.strip() and not image):
                    return self._send(400, {"error": "need chat_id and text or image"})
                try:
                    msg = engine.incoming(m.group(1), str(chat_id), str(body.get("name") or chat_id), text,
                                          image if isinstance(image, str) else None,
                                          username=str(body.get("username") or ""))
                except binascii.Error:          # bad base64 in the image
                    return self._send(400, {"error": "image must be a data:image/...;base64, URL"})
                return self._send(200, {"message_id": msg["id"]})
            self._send(404, {"error": "not found"})

        def _chat_action(self, chat_id: int, action: str, body: dict) -> None:
            ap = avito_poller            # one look: Reload Avito may swap it meanwhile
            if not store.chat(chat_id):
                return self._send(404, {"error": "chat not found"})
            if action == "read":
                store.update_chat(chat_id, unread=0)
                view = engine.chat_view(chat_id)
                bus.publish("chat", {"chat": view})
                return self._send(200, {"chat": view})
            if action == "mode":
                try:
                    return self._send(200, {"chat": engine.set_mode(chat_id, body.get("mode"))})
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
            if action == "send":
                text = str(body.get("text") or "").strip()
                if not text:
                    return self._send(400, {"error": "empty message"})
                return self._send(200, {"message": engine.manager_send(chat_id, text)})
            if action == "resolve":
                return self._send(200, {"chat": engine.resolve(chat_id)})
            if action == "ai":
                try:
                    return self._send(200, {"chat": engine.invoke_ai(chat_id)})
                except ValueError as exc:
                    return self._send(409, {"error": str(exc)})
            if action == "restart":
                return self._send(200, {"chat": engine.restart_scenario(chat_id)})
            if action == "event":
                try:
                    return self._send(200, {"chat": engine.fire_event(chat_id, str(body.get("event") or ""))})
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
            if action == "debt":
                try:
                    return self._send(200, {"chat": engine.check_debt(chat_id, body.get("address"), body.get("date"))})
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
            if action == "context":
                if ap is None:
                    return self._send(400, {"error": "Avito is not connected: add the keys in Settings -> Keys and press Reload Avito"})
                ap.refresh(chat_id)
                return self._send(200, {"chat": engine.chat_view(chat_id)})
            self._send(404, {"error": "not found"})

        # ---------- owner page: apartments and instructions ----------
        def _owner_auth(self):
            """None when allowed (no owner password set, or X-Owner-Password has it, URL-encoded is fine), else
            (status, answer). After OWNER_MAX_FAILS wrong passwords each further wrong one locks for a minute."""
            password = str((config.get().get("owner") or {}).get("password") or "")
            if not password:
                return None
            import time
            given = self.headers.get("X-Owner-Password")
            with owner_guard["lock"]:
                wait = owner_guard["until"] - time.monotonic()
                if wait > 0:
                    return 429, {"error": f"too many wrong owner passwords: try again in {int(wait) + 1} s"}
                if not given:
                    return 401, {"error": "owner password needed", "owner_password": True}
                if hmac.compare_digest(unquote(given).encode("utf-8"), password.encode("utf-8")):
                    owner_guard["fails"] = 0
                    return None
                owner_guard["fails"] += 1
                if owner_guard["fails"] >= OWNER_MAX_FAILS:
                    owner_guard["until"] = time.monotonic() + OWNER_LOCK_SECONDS
                    return 429, {"error": f"too many wrong owner passwords: try again in {OWNER_LOCK_SECONDS} s"}
            return 401, {"error": "wrong owner password", "owner_password": True}

        def _changes_owner_settings(self, body: dict) -> bool:
            now = config.get()
            for k in OWNER_SETTINGS:
                if k not in body:
                    continue
                if isinstance(now[k], dict):
                    if isinstance(body[k], dict) and any(body[k].get(x) != now[k].get(x) for x in body[k]):
                        return True
                elif body[k] != now[k]:
                    return True
            return False

        def _owner_ok(self) -> bool:
            return self._owner_auth() is None

        def _engineer_refused(self):
            """None when this request may use the engineer tools, else (status, answer)."""
            return gate.refused(self.headers)

        def _editor(self, method: str) -> None:
            refused = self._engineer_refused()
            if refused:
                return service_down(self, refused[0], refused[1]["error"], "Engineer mode is locked", "Locked")
            return proxy_editor(self, method)

        def _apartments(self, method: str, path: str, body: dict) -> None:
            apts = engine.apartments
            m = APT_RE.match(path)
            apt_id, preview = m.group(1), m.group(2)
            if method == "GET" and apt_id == "names" and not preview:      # the chat picker: names only
                return self._send(200, {"apartments": [{"id": a["id"], "name": a["name"], "active": a["active"]}
                                                       for a in apts.all()]})
            refused = self._owner_auth()
            if refused:
                return self._send(*refused)
            try:
                if method == "GET" and not apt_id:
                    data = apts.get()
                    return self._send(200, {**data, "error": apts.error or None, "chats": engine.chats_per_apartment(),
                                            "owner_password": bool((config.get().get("owner") or {}).get("password"))})
                if method == "GET" and preview:
                    from .apartments import prompt_text
                    apt = apts.find(apt_id)
                    if not apt:
                        return self._send(404, {"error": "apartment not found"})
                    general, after = apts.general(), apts.general_after()
                    return self._send(200, {"text_before": prompt_text(apt, general, after, passport=False),
                                            "text_after": prompt_text(apt, general, after, passport=True),
                                            "active": apt["active"]})
                if method == "POST" and not apt_id:
                    return self._send(200, {"apartment": apts.create(body)})
                if method == "PUT" and apt_id == "general" and not preview:
                    if "general" not in body and "general_after" not in body:
                        return self._send(400, {"error": "send general and/or general_after"})
                    return self._send(200, apts.set_settings(body.get("general"), body.get("general_after")))
                if method == "PUT" and apt_id and not preview:
                    return self._send(200, {"apartment": apts.update(apt_id, body)})
                if method == "DELETE" and apt_id and not preview:
                    apts.delete(apt_id)
                    return self._send(200, {"ok": True})
            except KeyError:
                return self._send(404, {"error": "apartment not found"})
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            except OSError as exc:                 # SaveError: the file is held by another program
                return self._send(500, {"error": str(exc)})
            self._send(404, {"error": "not found"})

        # ---------- Qwen: apartments by prompt, rollback, confirm deletes, questions about the API ----------
        def _assistant(self, method: str, path: str, body: dict) -> None:
            m = ASSIST_RE.match(path)
            what, item = m.group(1), m.group(2)
            if not (method == "POST" and what == "ask-api" and not item):
                refused = self._owner_auth()
                if refused:
                    return self._send(*refused)
            try:
                if method == "GET" and what == "pending" and not item:
                    return self._send(200, {"pending": assistant.pending()})
                if method == "GET" and what == "history" and not item:
                    return self._send(200, {"history": assistant.history.list()})
                if method != "POST":
                    return self._send(404, {"error": "not found"})
                if what == "apartments" and not item:
                    out = assistant.plan(body.get("prompt"))
                elif what == "ops" and not item:
                    label = body.get("label")
                    out = assistant.run_ops(body.get("ops"), label if isinstance(label, str) else "",
                                            "mcp" if body.get("source") == "mcp" else "api")
                elif what == "pending" and item:
                    if not isinstance(body.get("approve"), bool):
                        return self._send(400, {"error": "send approve: true or false"})
                    out = assistant.decide(item, body["approve"])
                elif what == "rollback" and not item:
                    out = assistant.rollback(body.get("snapshot"), body.get("confirm_removes") is True)
                elif what == "ask-api" and not item:
                    out = assistant.ask_api(body.get("question"), api_spec)
                else:
                    return self._send(404, {"error": "not found"})
            except NeedsConfirm as exc:
                return self._send(409, {"error": str(exc), "removes": exc.removes})
            except AssistantError as exc:
                return self._send(400, {"error": str(exc)})
            except ValueError as exc:              # the apartments file is damaged
                return self._send(400, {"error": str(exc)})
            except OSError as exc:                 # SaveError: the file is held by another program
                return self._send(500, {"error": str(exc)})
            if what in ("apartments", "ops", "pending", "rollback"):
                bus.publish("apartments", {"by": what})
            return self._send(200, out)

        # ---------- guest documents (photos deleted after N days) and backups: owner only ----------
        def _documents(self, method: str, path: str, body: dict) -> None:
            refused = self._owner_auth()
            if refused:
                return self._send(*refused)
            if method == "GET" and path == "/api/photos":
                return self._send(200, engine.photos.list())
            m = PHOTOS_RE.match(path)
            if method == "GET" and m and m.group(1):
                data, n = engine.photos.zip_for(int(m.group(1)))
                if not n:
                    return self._send(404, {"error": "this guest has no photos (any more)"})
                return self._raw(200, data, "application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="guest-{m.group(1)}-photos.zip"'})
            if method == "POST" and path == "/api/photos/cleanup":
                return self._send(200, {"deleted": engine.photos.cleanup(force=True)})
            if method == "GET" and path == "/api/backups":
                return self._send(200, {"settings": engine.backups.settings(), "folder": str(engine.backups.folder()),
                                        "backups": engine.backups.list()})
            if method == "POST" and path == "/api/backups":
                f = engine.backups.make()
                return self._send(200, {"made": f.name, "backups": engine.backups.list()})
            return self._send(404, {"error": "not found"})

        # ---------- owner review: passport / receipt photos to approve or decline ----------
        def _reviews(self, method: str, path: str, body: dict) -> None:
            refused = self._owner_auth()
            if refused:
                return self._send(*refused)
            item, check = REVIEW_RE.match(path).groups()
            if method == "POST" and check:
                r = next((x for x in engine.reviews.list() if x["id"] == item), None)
                if not r:
                    return self._send(404, {"error": "this review is not open any more"})
                if r["kind"] == "file":
                    return self._send(400, {"error": "only passports and receipts are checked"})
                started = engine.doc_check.after_turn(r["chat_id"], force=True)
                return self._send(200 if started else 409, {"started": started} if started else
                                  {"error": "no photo to check, or a check is already running"})
            if method == "GET" and not item:
                return self._send(200, {"reviews": engine.reviews.list()})
            if method == "POST" and item:
                if not isinstance(body.get("approve"), bool):
                    return self._send(400, {"error": "send approve: true or false"})
                note = body.get("note")
                if note is not None and not isinstance(note, str):
                    return self._send(400, {"error": "note must be text"})
                try:
                    out = engine.reviews.decide(item, body["approve"], note or "")
                except KeyError:
                    return self._send(404, {"error": "this review is not open any more"})
                except ValueError as exc:
                    return self._send(409, {"error": str(exc)})
                bus.publish("chat", {"chat": engine.chat_view(out["chat_id"])})
                return self._send(200, out)
            return self._send(404, {"error": "not found"})

        def _chat_apartment(self, chat_id: int, body: dict) -> None:
            if not store.chat(chat_id):
                return self._send(404, {"error": "chat not found"})
            apt_id = body.get("apartment_id")
            try:
                view = engine.set_apartment(chat_id, apt_id if apt_id not in ("", None) else None)
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            return self._send(200, {"chat": view, "apartment": view.get("apartment")})

        def _chat_payment(self, chat_id: int, body: dict) -> None:
            try:
                view = engine.set_payment_method(chat_id, body.get("payment_method"))
            except KeyError:
                return self._send(404, {"error": "chat not found"})
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            return self._send(200, {"chat": view, "payment_method": view.get("payment_method")})

        def log_message(self, fmt: str, *args) -> None:
            if "/api/events" not in (args[0] if args else ""):
                sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    return Handler


def serve(engine, host: str, port: int, poller=None, avito_poller=None) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(engine, poller, avito_poller))
    server.daemon_threads = True
    return server
