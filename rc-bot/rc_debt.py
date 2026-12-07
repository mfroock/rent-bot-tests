"""
RealtyCalendar debt lookup.

Given an apartment address and a date, finds the booking in the chessmate,
opens its edit card ("Редактировать") and returns the amount after
"Задолженность:". It only reads; it never changes anything on the site.

Usage:
  CLI:    python rc_debt.py "Балтийская 15" 30.11.2026
  Server: python rc_debt.py --serve [--host 127.0.0.1] [--port 8765]
          GET  http://127.0.0.1:8765/debt?address=Балтийская%2015&date=30.11.2026
          POST http://127.0.0.1:8765/debt  {"address": "...", "date": "..."}
          POST http://127.0.0.1:8765/login_check  -> {"ok": true, "message": "Вход выполнен: ..."} (log in now)
          GET  http://127.0.0.1:8765/health

.env next to this file:
  RC_LOGIN=...         RealtyCalendar login
  RC_PASSWORD=...      RealtyCalendar password
  RC_API_TOKEN=...     optional: when set, every request must send the header "X-Token: <value>".
                       Set it whenever the service listens on anything other than 127.0.0.1.

The server keeps one browser open (closed after 10 idle minutes) and remembers the site's API token,
so after the first lookup each one only loads the booking card.
"""
import argparse
import hmac
import json
import os
import queue
import re
import signal
import sys
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

BASE = "https://realtycalendar.ru"
HERE = os.path.dirname(os.path.abspath(__file__))
SESSION = os.path.join(HERE, "session.json")
ENV_FILE = os.path.join(HERE, ".env")
IDLE_CLOSE = 600          # close the browser after this many idle seconds
APARTMENTS_TTL = 600      # re-read the list of apartments after this many seconds
LOOKUP_TIMEOUT = 120      # the caller gives up after this many seconds (the inbox waits 150 s for the answer)
MAX_BODY = 65536
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class LookupError_(Exception):
    """Error with a message that is safe to show to the bot user."""


class _AuthExpired(Exception):
    """The site's API token stopped working: open the chessmate (log in) again."""


def env_value(raw: str) -> str:
    """The value of a KEY=value line: "quoted" or 'quoted' as written, else up to a " #" comment
    (.env.example writes comments on the same line: AVITO_POLL_SECONDS=10   # seconds)."""
    v = raw.strip()
    if len(v) >= 2 and v[0] in "\"'" and v[0] in v[1:]:
        return v[1:v.index(v[0], 1)]
    return re.split(r"\s#", v, maxsplit=1)[0].strip()


def load_env():
    env = {}
    with open(ENV_FILE, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = env_value(v)
    return env


def parse_date(s):
    s = str(s).strip()
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})", s)  # "30.11" -> nearest year
    if m:
        today = date.today()
        try:
            d = date(today.year, int(m.group(2)), int(m.group(1)))
        except ValueError:
            raise LookupError_(f"Не понял дату: {s!r}. Пример: 30.11.2026") from None
        if (today - d).days > 180:
            d = d.replace(year=today.year + 1)
        return d
    raise LookupError_(f"Не понял дату: {s!r}. Пример: 30.11.2026")


def norm(s):
    s = s.lower().replace("ё", "е")
    s = re.sub(r"[^\w]+", " ", s)
    # split glued tokens like "проезд5" -> "проезд 5"
    s = re.sub(r"(?<=[^\W\d])(?=\d)|(?<=\d)(?=[^\W\d])", " ", s)
    return s.split()


STOP = {"ул", "улица", "д", "дом", "кв", "квартира", "к", "корп", "корпус", "г", "город"}


def match_score(query, title):
    q = [t for t in norm(query) if t not in STOP]
    t = norm(title)
    if not q:
        return 0
    hits = 0
    for tok in q:
        if tok in t or (not tok.isdigit() and any(x.startswith(tok) or tok.startswith(x) for x in t if len(x) > 2)):
            hits += 1
    if hits < len(q):
        return 0
    return hits / max(len(t), 1) + hits


def pick_apartment(apts, address):
    scored = sorted(((match_score(address, a["title"]), a) for a in apts), key=lambda x: -x[0])
    scored = [x for x in scored if x[0] > 0]
    if not scored:
        raise LookupError_(f"Адрес не найден: {address!r}")
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        names = ", ".join(a["title"].strip() for _, a in scored[:5])
        raise LookupError_(f"Под адрес {address!r} подходят несколько объектов: {names}. Уточните.")
    return scored[0][1]


def pick_event(events, day):
    d = day.isoformat()
    # prefer the booking that starts that day, then one that covers it, then one ending that day
    cand = ([e for e in events if e["begin_date"] == d]
            or [e for e in events if e["begin_date"] <= d < e["end_date"]]
            or [e for e in events if e["end_date"] == d])
    return cand[0] if cand else None


def parse_amount(text):
    m = re.search(r"Задолженность:\s*(-?[\d\s  .,]*\d)", text or "")
    if not m:
        return None
    raw = re.sub(r"[\s  ]", "", m.group(1))
    if "," in raw or re.fullmatch(r"-?\d{1,3}(\.\d{3})+", raw):   # "1.500,00", "1.500", "1.500.000": dots group
        raw = raw.replace(".", "")
    raw = raw.replace(",", ".")
    try:
        return float(raw)
    except ValueError:                  # e.g. "1.2.3": not an amount
        return None


def money_text(amount):
    s = f"{amount:,.0f}" if float(amount).is_integer() else f"{amount:,.2f}"
    return s.replace(",", " ") + " ₽"


LOGIN_CHECK_EVERY = 30         # seconds between two real "Test login" checks


class RC:
    """All browser work happens in one worker thread (Playwright objects belong to the thread that made them).
    lookup() can be called from any thread; calls are answered one at a time."""

    def __init__(self, headless=True):
        self.env = load_env()
        missing = [k for k in ("RC_LOGIN", "RC_PASSWORD") if not self.env.get(k)]
        if missing:
            raise SystemExit(f"{', '.join(missing)} missing in {ENV_FILE}")
        self.headless = headless
        self.jobs = queue.Queue()
        self._thread = None
        self._start_lock = threading.Lock()
        # owned by the worker thread
        self._pw = self._browser = self._ctx = self._page = None
        self._headers = {}
        self._apts, self._apts_at = None, 0.0

    # ---------- public ----------
    def lookup(self, address, when, timeout=LOOKUP_TIMEOUT):
        address = str(address or "").strip()
        if not address:
            raise LookupError_("Нужен адрес")
        day = when if isinstance(when, date) else parse_date(when)
        self._ensure_thread()
        fut = Future()
        self.jobs.put((address, day, fut, time.monotonic() + timeout))
        try:
            return fut.result(timeout)
        except FutureTimeout:
            fut.cancel()            # still waiting in the queue: the worker skips it
            raise LookupError_("RealtyCalendar долго не отвечает, попробуйте позже") from None

    def check_login(self, timeout=120):
        """Log in to RealtyCalendar now (or check that the saved session still works): {"ok", "message"}.
        For the inbox's "Test login" button. Runs in the browser worker like lookups. At most one real check per
        LOGIN_CHECK_EVERY seconds (repeated logins could lock the account): a quicker press gets the last answer."""
        with self._start_lock:
            last = getattr(self, "_last_check", None)
            if last and time.monotonic() - last[0] < LOGIN_CHECK_EVERY:
                return {**last[1], "message": last[1]["message"] + " (проверено только что)"}
        answer = self._check_login_now(timeout)
        with self._start_lock:
            self._last_check = (time.monotonic(), answer)
        return answer

    def _check_login_now(self, timeout):
        self._ensure_thread()
        fut = Future()
        self.jobs.put((None, None, fut, time.monotonic() + timeout))
        try:
            return fut.result(timeout)
        except FutureTimeout:
            fut.cancel()
            return {"ok": False, "message": "RealtyCalendar долго не отвечает, попробуйте позже"}
        except LookupError_ as exc:
            return {"ok": False, "message": str(exc)}

    def _check_login(self):
        old, self._headers = self._headers, {}   # open the site again: an old token says nothing about the login
        try:
            self._auth_headers()
        except LookupError_:
            self._headers = self._headers or old     # a failed check does not throw a working session away
            raise
        except Exception as exc:  # noqa: BLE001 - site or browser trouble, in words for the owner
            self._reset()
            first = (str(exc).splitlines() or [""])[0][:200]
            raise LookupError_(f"Не удалось открыть RealtyCalendar: {type(exc).__name__}: {first}") from None
        return {"ok": True, "message": f"Вход выполнен: {self.env.get('RC_LOGIN')}"}

    def close(self):
        if self._thread:
            self.jobs.put(None)
            self._thread.join(30)

    # ---------- worker ----------
    def _ensure_thread(self):
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="rc-browser", daemon=True)
                self._thread.start()

    def _loop(self):
        try:
            self._pw = sync_playwright().start()
        except Exception as exc:  # noqa: BLE001 - Playwright or its browser is not installed
            print(f"rc_debt: cannot start the browser: {exc!r}", file=sys.stderr)
            self._fail_pending("Браузер для RealtyCalendar не запускается (playwright install chromium)")
            return
        last = time.monotonic()
        try:
            while True:
                try:
                    job = self.jobs.get(timeout=30)
                except queue.Empty:
                    if self._browser and time.monotonic() - last > IDLE_CLOSE:
                        self._reset()
                    continue
                if job is None:
                    return
                address, day, fut, deadline = job
                if time.monotonic() > deadline:
                    fut.cancel()
                if fut.set_running_or_notify_cancel():
                    try:
                        fut.set_result(self._check_login() if address is None
                                       else self._lookup_retry(address, day, deadline))
                    except BaseException as exc:  # noqa: BLE001 - handed to the caller's thread
                        fut.set_exception(exc)
                last = time.monotonic()
        finally:
            self._reset()
            try:
                self._pw.stop()
            except Exception:  # noqa: BLE001, S110 - shutting down anyway
                pass
            self._fail_pending("Сервис RealtyCalendar остановлен")

    def _fail_pending(self, message):
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            if job and job[2].set_running_or_notify_cancel():
                job[2].set_exception(LookupError_(message))

    def _lookup_retry(self, address, day, deadline):
        """One retry on a fresh browser: a stale page or expired login should not reach the bot."""
        for attempt in (1, 2):
            try:
                return self._lookup(address, day)
            except LookupError_:
                raise
            except Exception as exc:  # noqa: BLE001 - browser, site or driver trouble: start clean
                first = (str(exc).splitlines() or [""])[0][:200]       # no "Call log" with the site's token
                print(f"rc_debt: attempt {attempt} failed: {type(exc).__name__}: {first}", file=sys.stderr)
                self._reset()
                if attempt == 2 or time.monotonic() > deadline - 30:
                    raise LookupError_("Не удалось получить данные из RealtyCalendar, попробуйте позже") from None
        raise AssertionError("unreachable")

    def _reset(self):
        try:
            for obj in (self._ctx, self._browser):
                try:
                    if obj:
                        obj.close()
                except Exception:  # noqa: BLE001, S110 - a crashed browser cannot be closed; it is dropped
                    pass
        finally:
            self._browser = self._ctx = self._page = None
            self._headers = {}
            self._apts = None

    def _context(self):
        if self._ctx is None:
            self._browser = self._pw.chromium.launch(headless=self.headless)
            self._ctx = self._browser.new_context(
                viewport={"width": 1600, "height": 1000}, locale="ru-RU",
                storage_state=SESSION if os.path.exists(SESSION) else None)
            self._page = self._ctx.new_page()
        return self._ctx

    def _login(self):
        pg = self._context().new_page()
        try:
            pg.goto(f"{BASE}/auth/sign-in", wait_until="networkidle", timeout=60000)
            pg.locator("input[type=text]").fill(self.env["RC_LOGIN"])
            pg.locator("input[type=password]").fill(self.env["RC_PASSWORD"])
            pg.get_by_role("button", name="Войти").click()
            try:
                pg.wait_for_url(re.compile(r".*/chessmate.*"), timeout=30000)
            except PlaywrightTimeout:
                raise LookupError_("Не удалось войти в RealtyCalendar (проверьте логин/пароль в .env)") from None
            if os.name == "posix" and not os.path.exists(SESSION):
                os.close(os.open(SESSION, os.O_CREAT | os.O_WRONLY, 0o600))   # private from the first byte
            self._ctx.storage_state(path=SESSION)
            try:
                os.chmod(SESSION, 0o600)
            except OSError:
                pass            # Windows
        finally:
            pg.close()

    def _auth_headers(self):
        """The headers the site's own app sends to its API (x-user-token). Opens the chessmate once, logging in
        if the saved session has expired."""
        if self._headers:
            return self._headers
        self._context()
        pg = self._page
        found = {}

        def onreq(r):
            if "/v2/" in r.url and "x-user-token" in r.headers and not found:
                found.update({k: v for k, v in r.headers.items() if k in ("x-user-token", "x-locale")})

        def open_chessmate():
            try:
                pg.goto(f"{BASE}/chessmate/", wait_until="networkidle", timeout=60000)
            except PlaywrightTimeout:
                if not found and "sign-in" not in pg.url:
                    raise                   # the site keeps loading forever but already sent its token: fine

        pg.on("request", onreq)
        try:
            open_chessmate()
            if "sign-in" in pg.url:
                self._login()
                found.clear()
                open_chessmate()
            if not found:
                pg.wait_for_timeout(3000)
        finally:
            pg.remove_listener("request", onreq)
        if not found:
            raise LookupError_("Сайт не отдал данные шахматки (возможно, сменился интерфейс)")
        self._headers = found
        return found

    def _api(self, path):
        r = self._ctx.request.get(f"{BASE}{path}", headers=self._auth_headers(), timeout=30000)
        if r.status in (401, 403):
            raise _AuthExpired(r.status)
        if not r.ok:
            raise LookupError_(f"Ошибка сайта {r.status} при запросе данных")
        return r.json()

    def _apartments(self):
        if self._apts is not None and time.monotonic() - self._apts_at < APARTMENTS_TTL:
            return self._apts
        result, page = [], 1
        while True:
            d = self._api(f"/v2/apartments?can_see=me&with_archive=0&page={page}")
            result += d.get("apartments", [])
            pag = d.get("pagination") or {}
            total = pag.get("total_pages") or pag.get("pages") or 1
            if page >= total or not d.get("apartments"):
                break
            page += 1
        self._apts, self._apts_at = result, time.monotonic()
        return result

    def _lookup(self, address, day):
        self._auth_headers()

        # 1. the apartment row by address
        apt = pick_apartment(self._apartments(), address)

        # 2. the booking on that date
        b0, b1 = (day - timedelta(days=1)).isoformat(), (day + timedelta(days=1)).isoformat()
        ev = self._api(f"/v2/event_calendars/?begin_date={b0}&end_date={b1}"
                       f"&statuses[]=booked&apartment_ids={apt['id']}")
        events = [e for it in ev.get("items", []) if it.get("apartment_id") == apt["id"]
                  for e in it.get("events", []) if not e.get("is_delete")]
        event = pick_event(events, day)
        if not event:
            raise LookupError_(f"На {day:%d.%m.%Y} по адресу «{apt['title'].strip()}» брони нет")

        # 3. the edit card (same as click on the booking -> "Редактировать")
        pg = self._page
        pg.goto(f"{BASE}/chessmate/event/{event['id']}", wait_until="domcontentloaded", timeout=60000)
        if "sign-in" in pg.url:
            raise _AuthExpired("card")
        pg.get_by_text("Сумма за", exact=False).first.wait_for(timeout=30000)
        amount = None
        loc = pg.get_by_text(re.compile(r"Задолженность:")).first
        try:
            # the card's payment lines arrive with its last API answers; without them there is no debt line
            pg.wait_for_load_state("networkidle", timeout=15000)
        except PlaywrightTimeout:
            pass                            # the site never goes quiet: look for the line anyway
        try:
            loc.wait_for(timeout=1500)
            amount = parse_amount(loc.inner_text())
        except PlaywrightTimeout:
            pass
        if amount is not None:
            source = "card"
        elif event.get("debt") is not None:
            # the card shows no "Задолженность:" line (e.g. zero price, no payments): the site's own value
            amount = float(event["debt"])
            source = "api"
        else:
            raise LookupError_(f"В карточке брони «{apt['title'].strip()}» нет строки «Задолженность», "
                               "проверьте вручную")
        # 4. the booking site's tariff and cancellation terms (the card's API answer); never fails the debt
        try:
            terms = cancel_terms(self._api(f"/v2/event_calendars/{event['id']}"), event["begin_date"],
                                 apt.get("check_in_time_start"))
        except _AuthExpired:
            raise
        except Exception as exc:  # noqa: BLE001 - the debt is still right without the terms
            print(f"rc_debt: cancellation terms not read: {type(exc).__name__}", file=sys.stderr)
            terms = {"rate": "", "cancel_text": "", "booking_date": "", "refundable": None, "free_cancel_until": None}
        return {
            **terms,
            "ok": True,
            "address": apt["title"].strip(),
            "date": day.isoformat(),
            "booking_id": event["id"],
            "check_in": event["begin_date"],
            "check_out": event["end_date"],
            "guest": (event.get("client") or {}).get("fio"),
            "debt": int(amount) if float(amount).is_integer() else amount,
            "debt_text": money_text(amount),
            "source": source,
            "checked_at": datetime.now().isoformat(timespec="seconds"),
        }


# ---------- cancellation terms from the booking site (the card's "external" fields) ----------
RATE_TITLE = re.compile(r"(?<![a-zа-яё])(тариф|rate)(?![a-zа-яё])", re.I)
CANCEL_TITLE = re.compile(r"(?<![a-zа-яё])(отмен\w*|cancel\w*)", re.I)
NOT_CANCEL_TITLE = re.compile(r"депозит|залог|deposit", re.I)
NON_REFUNDABLE = re.compile(r"невозвратн\w*|non[-\s]?refundable", re.I)
FREE_CUE = re.compile(r"бесплатн\w*|без\s+штраф\w*|без\s+удержан\w*|free", re.I)
PENALTY = re.compile(r"штраф|удерж|менее\s+чем|позже\s+чем|(?<!не\s)позднее|после|(?<![a-zа-яё])с\s+\d", re.I)
DATE_TIME = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\D{1,4}(\d{1,2})[:.](\d{2}))?")
BEFORE = re.compile(r"за\s+(\d{1,3})\s*(сут|дн|день|дня|дней|час|ч\b)", re.I)


def _check_in_at(begin_date, check_in_time):
    """Check-in moment; without a known check-in time 00:00 of that day, as the inbox's Avito rules do
    (the earlier deadline is the safe one)."""
    hh, mm = 0, 0
    m = re.match(r"\s*(\d{1,2})[:.](\d{2})", str(check_in_time or ""))
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
    return datetime.fromisoformat(str(begin_date)[:10]).replace(hour=hh, minute=mm)


def _free_deadline(clause, begin_date, check_in_time):
    """The free cancellation deadline in one clause, only when the clause is about FREE cancellation
    ("бесплатная отмена до 05.12.2026", "за 3 дня") and not about a penalty ("штраф при отмене менее чем за 3 дня")."""
    m, b = DATE_TIME.search(clause), BEFORE.search(clause)
    if m:
        d, mo, y, hh, mm = m.groups()
        return datetime(int(y), int(mo), int(d), int(hh or 23), int(mm or 59))
    if b and begin_date:
        n, unit = int(b.group(1)), b.group(2).lower()
        return _check_in_at(begin_date, check_in_time) - (timedelta(hours=n) if unit.startswith("ч") else timedelta(days=n))
    return None


def cancel_terms(card, begin_date, check_in_time=None):
    """What the booking site says about cancelling: the tariff, the cancellation text, refundable (True/False/None)
    and the free cancellation deadline (ISO "YYYY-MM-DDTHH:MM", or None when the text does not give one).
    Only the tariff, the cancellation fields and the booking date are read, never the guest's personal data.
    When the text is unclear the answer is "unknown" (refundable None): the bot then asks the admin."""
    ext = (card or {}).get("external") or {}
    fields = ext.get("fields") if isinstance(ext, dict) else ext
    rate, cancel, booked = "", "", ""
    for f in fields if isinstance(fields, list) else []:
        if not isinstance(f, dict):
            continue
        title, value = str(f.get("title") or "").strip(), str(f.get("value") or "").strip()
        if not value:
            continue
        if RATE_TITLE.search(title) and not rate:
            rate = value
        elif CANCEL_TITLE.search(title) and not NOT_CANCEL_TITLE.search(title):
            cancel = (cancel + "; " if cancel else "") + value
        elif title.lower() == "дата бронирования":
            booked = value
    refundable, until = None, None
    clauses = [c for c in re.split(r"[;\n]|\.\s+(?=[А-ЯЁA-Z])", cancel) if not NOT_CANCEL_TITLE.search(c)]
    if NON_REFUNDABLE.search(rate) or any(NON_REFUNDABLE.search(c) for c in clauses):
        refundable = False
    else:
        for clause in clauses:
            if not FREE_CUE.search(clause):
                continue
            plain = re.sub(r"без\s+(штраф|удержан)\w*", " ", clause, flags=re.I)
            if PENALTY.search(plain):
                continue
            refundable = True
            try:
                until = _free_deadline(clause, begin_date, check_in_time)
            except ValueError:
                until = None
            if until:
                break
    return {"rate": rate, "cancel_text": cancel, "booking_date": booked, "refundable": refundable,
            "free_cancel_until": until.strftime("%Y-%m-%dT%H:%M") if until else None}


def make_handler(rc, token=""):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self):
            if not token:
                return True
            given = self.headers.get("X-Token") or ""
            return hmac.compare_digest(given.encode(), token.encode())

        def _refused(self):
            """Wrong token, or (on 127.0.0.1) a host name of another website pointed at this computer."""
            if self.server.server_address[0] in LOOPBACK:
                host = (self.headers.get("Host") or "").lower()
                name = host[1:host.index("]")] if host.startswith("[") and "]" in host else host.rsplit(":", 1)[0]
                if name not in LOOPBACK:
                    self._send(421, {"ok": False, "error": "unknown host name"})
                    return True
            if not self._authorized():
                self._send(401, {"ok": False, "error": "wrong or missing X-Token"})
                return True
            return False

        def _handle(self, params):
            path = urlparse(self.path).path
            if path == "/health":
                return self._send(200, {"ok": True})
            if path == "/login_check":            # logs in: POST only (not a link, not a page preload)
                if self.command != "POST":
                    return self._send(405, {"ok": False, "error": "use POST"})
                return self._send(200, rc.check_login())
            if path != "/debt":
                return self._send(404, {"ok": False, "error": "not found"})
            address, when = params.get("address"), params.get("date")
            if not address or not when:
                return self._send(400, {"ok": False, "error": "Нужны address и date"})
            try:
                self._send(200, rc.lookup(address, when))
            except LookupError_ as e:
                self._send(200, {"ok": False, "error": str(e)})
            except Exception as e:  # noqa: BLE001 - unexpected: log, don't leak details
                print("ERROR:", repr(e), file=sys.stderr)
                self._send(500, {"ok": False, "error": "Внутренняя ошибка, попробуйте позже"})

        def do_GET(self):  # noqa: N802
            if self._refused():
                return
            # http.server decodes the request line as latin-1; un-encoded Cyrillic in the URL must be re-read as UTF-8
            try:
                self.path = self.path.encode("latin-1").decode("utf-8")
            except UnicodeError:
                pass
            q = parse_qs(urlparse(self.path).query)
            self._handle({k: v[0] for k, v in q.items()})

        def do_POST(self):  # noqa: N802
            if self._refused():
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                return self._send(413, {"ok": False, "error": "body too large"})
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, {"ok": False, "error": "bad json"})
            if not isinstance(data, dict):
                return self._send(400, {"ok": False, "error": "body must be a JSON object"})
            self._handle(data)

        def log_message(self, fmt, *args):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    return H


def run_server(host, port):
    rc = RC()
    token = rc.env.get("RC_API_TOKEN", "")
    if host not in LOOPBACK and len(token) < 16:
        sys.exit("Refusing to listen on %s without RC_API_TOKEN (16+ characters) in .env: "
                 "anyone on the network could read debts." % host)
    srv = ThreadingHTTPServer((host, port), make_handler(rc, token))
    srv.daemon_threads = True
    if os.name == "nt" and hasattr(signal, "SIGBREAK"):   # start.py stops it with Ctrl+Break: close Chromium too
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    print(f"Listening on http://{host}:{port}/debt" + (" (X-Token required)" if token else ""), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        rc.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="RealtyCalendar debt lookup")
    ap.add_argument("--serve", action="store_true", help="run the HTTP service")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("address", nargs="?")
    ap.add_argument("date", nargs="?")
    args = ap.parse_args(argv)
    if args.serve:
        run_server(args.host, args.port)
        return 0
    if not (args.address and args.date):
        print(__doc__)
        return 2
    rc = RC()
    try:
        print(json.dumps(rc.lookup(args.address, args.date), ensure_ascii=False, indent=2))
        return 0
    except LookupError_ as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1
    finally:
        rc.close()


if __name__ == "__main__":
    sys.exit(main())
