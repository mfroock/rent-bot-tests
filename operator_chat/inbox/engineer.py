"""Engineer mode: the tools for software engineers, hidden from everyday users of the same app.

Hidden while locked: the blueprint editor (/editor/...), choosing the scheme the bot follows (Settings), test chats
(Test message, /api/test-message, /api/test-options, /api/schemes) and the test chats in the chat list.

The engineer password comes from INBOX_ENGINEER_PASSWORD (settings.bat) or "engineer": {"password": ...} in config.json.
It is never set or shown through the app's API, so an everyday user cannot set it from the page.
  - No engineer password: the tools are only hidden in the page; Ctrl+Shift+E shows them and the API stays open
    (as before this mode existed, so scripts and tests keep working).
  - With a password: Ctrl+Shift+E asks for it; the server refuses the engineer calls without it (403). An unlocked
    browser keeps an HttpOnly cookie for SESSION_HOURS or until "Lock"; scripts send X-Engineer-Password instead.
"""
from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from http.cookies import CookieError, SimpleCookie
from urllib.parse import unquote

COOKIE = "inbox_engineer"
SESSION_HOURS = 12
MAX_FAILS = 5            # wrong engineer passwords in a row before every further wrong one locks for LOCK_SECONDS
LOCK_SECONDS = 60
MAX_SESSIONS = 50
LOCKED = (403, {"error": "engineer mode is locked: press Ctrl+Shift+E and enter the engineer password", "engineer": True})


class EngineerGate:
    def __init__(self, config):
        self.config = config
        self._lock = threading.Lock()
        self._sessions: dict[str, float] = {}      # token -> expiry (time.monotonic); in memory, a restart locks again
        self._fails = 0
        self._until = 0.0

    def password(self) -> str:
        env = os.environ.get("INBOX_ENGINEER_PASSWORD", "")
        if env:
            return env
        return str((self.config.get().get("engineer") or {}).get("password") or "")

    def configured(self) -> bool:
        return bool(self.password())

    @staticmethod
    def _cookie(headers) -> str:
        raw = headers.get("Cookie") or ""
        try:
            jar = SimpleCookie(raw)
        except CookieError:
            return ""
        return jar[COOKIE].value if COOKIE in jar else ""

    def _session_ok(self, token: str) -> bool:
        if not token:
            return False
        now = time.monotonic()
        with self._lock:
            exp = self._sessions.get(token)
            if exp is None:
                return False
            if exp < now:
                self._sessions.pop(token, None)
                return False
            return True

    def _password_ok(self, given: str) -> tuple | None:
        """None when `given` is the password, else (status, answer); counts wrong guesses."""
        password = self.password()
        with self._lock:
            wait = self._until - time.monotonic()
            if wait > 0:
                return 429, {"error": f"too many wrong engineer passwords: try again in {int(wait) + 1} s", "engineer": True}
            if given and hmac.compare_digest(given.encode("utf-8"), password.encode("utf-8")):
                self._fails = 0
                return None
            self._fails += 1
            if self._fails >= MAX_FAILS:
                self._until = time.monotonic() + LOCK_SECONDS
                return 429, {"error": f"too many wrong engineer passwords: try again in {LOCK_SECONDS} s", "engineer": True}
        return 401, {"error": "wrong engineer password", "engineer": True}

    def refused(self, headers) -> tuple | None:
        """None when this request may use the engineer tools, else (status, answer)."""
        if not self.configured():
            return None
        if self._session_ok(self._cookie(headers)):
            return None
        given = headers.get("X-Engineer-Password")
        if given:
            return self._password_ok(unquote(given))
        return LOCKED

    def unlocked(self, headers) -> bool:
        return self.refused(headers) is None

    def status(self, headers) -> dict:
        return {"configured": self.configured(), "unlocked": self.configured() and self._session_ok(self._cookie(headers))}

    def unlock(self, given) -> tuple:
        """(status, answer, extra headers). With no password set there is nothing to unlock on the server."""
        if not self.configured():
            return 200, {"configured": False, "unlocked": False}, {}
        refused = self._password_ok(given if isinstance(given, str) else "")
        if refused:
            return (*refused, {})
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._sessions = {t: e for t, e in self._sessions.items() if e > now}
            if len(self._sessions) >= MAX_SESSIONS:                 # the oldest goes
                self._sessions.pop(min(self._sessions, key=self._sessions.get))
            self._sessions[token] = now + SESSION_HOURS * 3600
        cookie = f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_HOURS * 3600}"
        return 200, {"configured": True, "unlocked": True}, {"Set-Cookie": cookie}

    def lock(self, headers) -> tuple:
        token = self._cookie(headers)
        with self._lock:
            self._sessions.pop(token, None)
        return 200, {"configured": self.configured(), "unlocked": False}, {
            "Set-Cookie": f"{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"}
