"""Avito: messenger chats with guests and the booking of each chat's listing.

Keys come from .env: AVITO_CLIENT_ID, AVITO_CLIENT_SECRET (Avito Pro -> Integrations / API access).
Optional: AVITO_USER_ID (otherwise read from /core/v1/accounts/self), AVITO_POLL_SECONDS (default 10).

How it works:
  - every few seconds it lists the account's chats; a chat whose last message is new and from the guest is read,
    and every new guest message goes to the inbox like any other messenger (Engine.incoming);
  - the chat's listing (title, link, price, address) comes from the chat itself; its booking comes from
    GET /realty/v1/accounts/{user_id}/items/{item_id}/bookings (30 days back to a year ahead, unpaid included),
    matched to the guest by the booking number, phone or dates in Avito's system messages of the chat, then by name,
    and failing that the listing's only active/upcoming booking;
  - replies go back with POST /messenger/v1/accounts/{user_id}/chats/{chat_id}/messages.
Messages that were already in Avito before the inbox was first connected are not answered.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .connectors import SendError, data_url

API = "https://api.avito.ru"
log = logging.getLogger("inbox.avito")
BOOKING_STATUS = {"active": "активна", "confirmed": "подтверждена", "pending": "ожидает подтверждения",
                  "canceled": "отменена", "cancelled": "отменена", "paid": "оплачена", "unpaid": "не оплачена",
                  "finished": "завершена", "completed": "завершена"}
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def env_value(raw: str) -> str:
    """The value of a KEY=value line: "quoted" or 'quoted' as written, else up to a " #" comment
    (.env.example writes comments on the same line: AVITO_POLL_SECONDS=10   # seconds)."""
    v = raw.strip()
    if len(v) >= 2 and v[0] in "\"'" and v[0] in v[1:]:
        return v[1:v.index(v[0], 1)]
    return re.split(r"\s#", v, maxsplit=1)[0].strip()


def load_env(path: Path) -> None:
    """Read KEY=VALUE lines from .env into os.environ (values already set in the environment win)."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = env_value(value)
        if key.strip() and value:
            os.environ.setdefault(key.strip(), value)


def parse_chat_id(text: str) -> str:
    """'https://www.avito.ru/profile/messenger/channel/u2i-abc?x=1' or 'u2i-abc' -> 'u2i-abc'."""
    text = (text or "").strip()
    m = re.search(r"\b(u2[iu]-[A-Za-z0-9_~-]+)", text)
    if m:
        return m.group(1)
    tail = text.split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1]
    return tail if re.fullmatch(r"[A-Za-z0-9_~-]{2,100}", tail) else ""


def parse_order_id(text: str) -> str:
    """'https://www.avito.ru/str/order/seller/2787286890751365056' or a bare long number -> '2787286890751365056'."""
    text = (text or "").strip()
    m = re.search(r"/order/(?:seller/)?(\d{3,25})", text)
    if m:
        return m.group(1)
    return text if re.fullmatch(r"\d{6,25}", text) else ""


def keys_info() -> dict:
    """Which keys were read from .env, without showing them."""
    cid, secret = os.environ.get("AVITO_CLIENT_ID", "").strip(), os.environ.get("AVITO_CLIENT_SECRET", "").strip()
    return {"AVITO_CLIENT_ID": (cid[:4] + "..." + cid[-2:]) if len(cid) > 8 else ("set" if cid else "missing"),
            "AVITO_CLIENT_SECRET": f"set ({len(secret)} characters)" if secret else "missing",
            "AVITO_USER_ID": os.environ.get("AVITO_USER_ID", "").strip() or "not set (found automatically)"}


def poll_seconds(value=None) -> float:
    """AVITO_POLL_SECONDS (Settings -> Avito keys): 3..600 s; a bad or missing value = 10 (a hand-edited .env must
    neither stop the start nor make the reader hit Avito in a tight loop)."""
    import math
    raw = os.environ.get("AVITO_POLL_SECONDS", "") if value is None else value
    try:
        seconds = float(str(raw).strip() or 10)
    except ValueError:
        return 10.0
    return min(600.0, max(3.0, seconds)) if math.isfinite(seconds) else 10.0


class AvitoClient:
    def __init__(self, client_id: str, client_secret: str, user_id: str = "", base_url: str = API):
        self.client_id, self.client_secret = client_id, client_secret
        self.base = base_url.rstrip("/")
        self.user_id = str(user_id or "")
        self.account_name = ""
        self._token, self._token_until = "", 0.0
        self.days_back = self.DAYS_BACK       # becomes 0 if Avito refuses a start date in the past
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> "AvitoClient | None":
        cid, secret = os.environ.get("AVITO_CLIENT_ID", "").strip(), os.environ.get("AVITO_CLIENT_SECRET", "").strip()
        if not (cid and secret):
            return None
        return cls(cid, secret, os.environ.get("AVITO_USER_ID", "").strip(), os.environ.get("AVITO_API_URL", API))

    # ---------- HTTP ----------
    def token(self, force: bool = False) -> str:
        with self._lock:
            if self._token and not force and time.time() < self._token_until - 60:
                return self._token
            body = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": self.client_id,
                                           "client_secret": self.client_secret}).encode()
            req = urllib.request.Request(self.base + "/token", data=body, method="POST",
                                         headers={"Content-Type": "application/x-www-form-urlencoded"})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    data = json.loads(resp.read().decode("utf-8") or "{}")
            except urllib.error.HTTPError as exc:
                raise SendError(f"Avito did not accept the client id / secret (HTTP {exc.code}): "
                                f"{exc.read().decode('utf-8', 'replace')[:200]}") from exc
            except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
                raise SendError(f"cannot reach Avito: {exc}") from exc
            data = data.get("result", data)
            if not data.get("access_token"):
                raise SendError(f"Avito gave no token: {str(data)[:200]}")
            self._token = data["access_token"]
            self._token_until = time.time() + float(data.get("expires_in") or 3600)
            return self._token

    def call(self, method: str, path: str, body: dict | None = None, query: dict | None = None):
        url = self.base + path + (("?" + urllib.parse.urlencode(query, doseq=True)) if query else "")
        for attempt in (1, 2):
            data = json.dumps(body).encode("utf-8") if body is not None else None
            req = urllib.request.Request(url, data=data, method=method, headers={
                "Authorization": "Bearer " + self.token(force=attempt == 2), "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read().decode("utf-8")
                if path.startswith("/realty/") and path.endswith("/bookings"):
                    # raw answer of the bookings API, for debugging (holds guests' phones/emails: DEBUG level only)
                    log.debug("Avito %s %s -> %s", method, url, raw)
                return json.loads(raw) if raw.strip() else {}
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403) and attempt == 1:
                    continue                          # token expired: get a new one and retry once
                raise SendError(f"Avito {method} {path}: HTTP {exc.code} {exc.read().decode('utf-8', 'replace')[:300]}") from exc
            except (urllib.error.URLError, OSError) as exc:
                raise SendError(f"cannot reach Avito: {exc}") from exc
            except json.JSONDecodeError:
                return {}
        return {}

    def ensure_user(self) -> str:
        if not self.user_id or not self.account_name:
            me = self.call("GET", "/core/v1/accounts/self")
            self.user_id = self.user_id or str(me.get("id") or "")
            self.account_name = me.get("name") or self.user_id
            if not self.user_id:
                raise SendError("Avito did not tell the account id; put AVITO_USER_ID in .env")
        return self.user_id

    # ---------- messenger ----------
    def chats(self, limit: int = 50) -> list[dict]:
        uid = self.ensure_user()
        data = self.call("GET", f"/messenger/v2/accounts/{uid}/chats", query={"limit": limit, "chat_types": "u2i,u2u"})
        return data.get("chats", []) if isinstance(data, dict) else []

    def chat(self, chat_id: str) -> dict:
        return self.call("GET", f"/messenger/v2/accounts/{self.ensure_user()}/chats/{chat_id}")

    def messages(self, chat_id: str, limit: int = 50) -> list[dict]:
        data = self.call("GET", f"/messenger/v3/accounts/{self.ensure_user()}/chats/{chat_id}/messages/", query={"limit": limit})
        items = data.get("messages", []) if isinstance(data, dict) else data
        return sorted((m for m in items or [] if isinstance(m, dict)), key=lambda m: (m.get("created") or 0, str(m.get("id"))))

    def send(self, chat_id: str, text: str) -> None:
        self.call("POST", f"/messenger/v1/accounts/{self.ensure_user()}/chats/{chat_id}/messages",
                  {"message": {"text": text[:1000]}, "type": "text"})

    def mark_read(self, chat_id: str) -> None:
        try:
            self.call("POST", f"/messenger/v1/accounts/{self.ensure_user()}/chats/{chat_id}/read", {})
        except SendError:
            pass

    # ---------- bookings ----------
    DAYS_BACK, DAYS_AHEAD = 30, 365

    def booking_query(self, days_ahead: int | None = None, skip_error: bool = False, days_back: int | None = None) -> dict:
        """A wide window, from 30 days back to a year ahead, so a stay that has started or is far ahead is not cut off.
        with_unpaid=true also returns bookings that are not paid yet (status pending).
        If Avito once refused dates in the past ("не в прошлом", HTTP 400), the window starts today from then on."""
        today = dt.date.today()
        back = self.days_back if days_back is None else days_back
        ahead = self.DAYS_AHEAD if days_ahead is None else days_ahead
        q = {"date_start": (today - dt.timedelta(days=back)).isoformat(),
             "date_end": (today + dt.timedelta(days=ahead)).isoformat(), "with_unpaid": "true"}
        if skip_error:
            q["skip_error"] = "true"
        return q

    def past_dates_refused(self, error: str) -> bool:
        """After a failed bookings request: True when it was Avito refusing a start date in the past, and it is worth
        asking again from today (later requests start today right away)."""
        if self.days_back and "HTTP 400" in str(error):
            self.days_back = 0
            return True
        return False

    def bookings_path(self, item_id) -> str:
        return f"/realty/v1/accounts/{self.ensure_user()}/items/{item_id}/bookings"

    def bookings(self, item_id, days_ahead: int | None = None) -> list[dict]:
        try:
            data = self.call("GET", self.bookings_path(item_id), query=self.booking_query(days_ahead))
        except SendError as exc:
            if not self.past_dates_refused(str(exc)):
                raise
            data = self.call("GET", self.bookings_path(item_id), query=self.booking_query(days_ahead))
        return data.get("bookings", []) if isinstance(data, dict) else []


# ---------- turning Avito data into chat context ----------
def guest_of(chat: dict, own_id: str) -> dict:
    for u in chat.get("users") or []:
        if str(u.get("id")) != str(own_id):
            return u
    return {}


def listing_of(chat: dict) -> dict:
    ctx = chat.get("context") or {}
    value = ctx.get("value") or {}
    if ctx.get("type") not in (None, "item") or not value.get("id"):
        return {}
    loc = value.get("location") or {}
    return {"item_id": value.get("id"), "title": value.get("title") or "", "url": value.get("url") or "",
            "price": value.get("price_string") or "", "address": loc.get("title") or loc.get("address") or ""}


def _norm(name: str) -> list[str]:
    return [w for w in (name or "").lower().replace("ё", "е").split() if len(w) > 1]


def _digits(text) -> str:
    return re.sub(r"\D", "", str(text or ""))


MONTHS = {"янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5, "июн": 6, "июл": 7, "авг": 8, "сен": 9,
          "окт": 10, "ноя": 11, "дек": 12}
_MONTH_RE = r"(янв|фев|мар|апр|ма[яй]|июн|июл|авг|сен|окт|ноя|дек)[а-я]*\.?"


def _day(year, month, day, today: dt.date) -> str:
    """ISO date; a date written without a year is the one nearest to today (a stay 3 months ago at most)."""
    try:
        if year:
            year = int(year) + (2000 if int(year) < 100 else 0)
            return dt.date(year, int(month), int(day)).isoformat()
        d = dt.date(today.year, int(month), int(day))
        if d < today - dt.timedelta(days=90):
            d = dt.date(today.year + 1, int(month), int(day))
        return d.isoformat()
    except ValueError:
        return ""


def booking_hints(messages: list[dict] | None, today: dt.date | None = None) -> dict:
    """What Avito's system messages of the chat ("Бронирование подтверждено", "Новая бронь с 12 по 15 декабря", ...)
    tell about the guest's booking: booking numbers, phone numbers and dates."""
    today = today or dt.date.today()
    ids, phones, dates = set(), set(), set()
    for m in messages or []:
        if not isinstance(m, dict) or m.get("type") != "system":
            continue
        c = m.get("content") or {}
        text = " ".join(str(x) for x in (c.get("text"), (c.get("link") or {}).get("url") if isinstance(c.get("link"), dict) else c.get("link")) if x)
        low = text.lower().replace("ё", "е")
        ids.update(re.findall(r"(?<!\d)\d{6,25}(?!\d)", text))
        for ph in re.findall(r"(?<!\d)(?:\+7|8|7)?[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)", text):
            if len(_digits(ph)) >= 10:
                phones.add(_digits(ph)[-10:])
        for y, mo, d in re.findall(r"\b(\d{4})-(\d{2})-(\d{2})\b", text):
            dates.add(_day(y, mo, d, today))
        for d, mo, y in re.findall(r"\b(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?\b", text):
            dates.add(_day(y, mo, d, today))
        for d1, d2, mon, y in re.findall(r"\b(\d{1,2})(?:\s*(?:[-–—]|по|до)\s*(\d{1,2}))?\s+" + _MONTH_RE + r"(?:\s+(\d{4}))?", low):
            month = MONTHS[mon[:3] if mon[:3] in MONTHS else mon]
            for d in (d1, d2):
                if d:
                    dates.add(_day(y, month, d, today))
    dates.discard("")
    return {"booking_ids": sorted(ids), "phones": sorted(phones), "dates": sorted(dates)}


def _is_open(b: dict, today: str) -> bool:
    return (str(b.get("check_out") or "")[:10] >= today
            and str(b.get("status") or "").lower() not in ("canceled", "cancelled"))


def match_booking(bookings: list[dict], guest_name: str, hints: dict | None = None) -> tuple[dict | None, list[dict], str]:
    """The booking of this guest. hints = booking_hints(messages of the chat). In order of trust:
    the booking number in a system message, the guest's phone, the stay dates in a system message, a word of the
    guest's chat name in booking.contact.name; failing all that, the only active/upcoming booking of the listing.
    Returns (booking or None, other bookings of the listing that are not finished or cancelled, how it was matched)."""
    hints = hints or {}
    today = dt.date.today().isoformat()
    open_ = [b for b in bookings if _is_open(b, today)]
    words = set(_norm(guest_name))
    ids, phones, dates = set(hints.get("booking_ids") or []), set(hints.get("phones") or []), set(hints.get("dates") or [])
    reasons = [("booking number in Avito's system message", 100, lambda b: str(b.get("avito_booking_id")) in ids),
               ("guest's phone in Avito's system message", 50,
                lambda b: len(_digits((b.get("contact") or {}).get("phone"))) >= 10
                and _digits((b.get("contact") or {}).get("phone"))[-10:] in phones),
               ("check-in date in Avito's system message", 20, lambda b: str(b.get("check_in") or "")[:10] in dates),
               ("check-out date in Avito's system message", 10, lambda b: str(b.get("check_out") or "")[:10] in dates),
               ("a word of the guest's chat name in booking.contact.name", 5,
                lambda b: bool(words & set(_norm((b.get("contact") or {}).get("name", "")))))]
    scored = []
    for b in bookings:
        hit = [(name, pts) for name, pts, test in reasons if test(b)]
        if hit:
            scored.append((sum(p for _, p in hit), b, ", ".join(n for n, _ in hit)))
    if scored:
        # best score; equal scores: a booking that is not over nor cancelled, then the nearest check-in
        scored.sort(key=lambda s: (-s[0], not _is_open(s[1], today), str(s[1].get("check_in"))))
        _, booking, how = scored[0]
    elif len(open_) == 1:
        booking, how = open_[0], "the only active/upcoming booking of the listing"
    else:
        booking, how = None, (f"nothing matches, and the listing has {len(open_)} active/upcoming bookings" if open_
                              else "the listing has no active/upcoming bookings")
    return booking, [b for b in open_ if b is not booking], how


def _money(v) -> int | float:
    """An amount from Avito: a number, a numeric string or {"total_amount"/"amount"/"value": n}; missing -> 0."""
    if isinstance(v, dict):
        v = next((v[k] for k in ("total_amount", "amount", "value") if v.get(k) is not None), 0)
    try:
        n = float(v) if v not in (None, "", True, False) else 0.0
    except (TypeError, ValueError):
        return 0
    return int(n) if n.is_integer() else round(n, 2)


def payment_of(b: dict) -> dict:
    """The money of one booking.
    base_price: the stay; prepayment: paid online through Avito; safe_deposit: refundable security deposit.
    In Avito's realty API safe_deposit is an object {total_amount, owner_amount, tax} that describes the online
    prepayment; so when the booking has no separate "prepayment" field, that object is the prepayment and there is
    no security deposit. A plain number in safe_deposit (or next to a "prepayment" field) is the security deposit."""
    sd = b.get("safe_deposit")
    if b.get("prepayment") is not None:
        prepayment, deposit = _money(b["prepayment"]), _money(sd)
    elif isinstance(sd, dict):
        prepayment, deposit = _money(sd), 0
    else:
        prepayment, deposit = 0, _money(sd)
    price = _money(b.get("base_price"))
    remaining = price - prepayment
    return {"base_price": price, "prepayment": prepayment, "safe_deposit": deposit,
            "remaining_amount": remaining,                       # base_price - prepayment: the stay, due at check-in
            "total_to_pay_on_checkin": remaining + deposit}      # + the security deposit: all the guest pays on site


def booking_details(chat_id: str, item_id, guest_name: str, b: dict | None) -> dict:
    """The booking of one chat with its money, flat:
    total_price = base_price, prepayment = paid online through Avito (Avito's share, taken at booking),
    payout_remainder = total_price - prepayment ("Получите / Оплата при заселении": the guest pays it on site).
    Avito's API has no payout field: it is always worked out here. No booking -> the booking fields are None."""
    out = {"chat_id": chat_id, "item_id": item_id, "avito_booking_id": None, "guest_name": guest_name or "",
           "check_in": None, "check_out": None, "total_price": None, "prepayment": None, "payout_remainder": None,
           "status": None}
    if not b:
        return out
    pay = payment_of(b)
    has_price = b.get("base_price") is not None
    out.update(avito_booking_id=b.get("avito_booking_id"),
               check_in=str(b.get("check_in") or "")[:10] or None, check_out=str(b.get("check_out") or "")[:10] or None,
               total_price=pay["base_price"] if has_price else None, prepayment=pay["prepayment"],
               payout_remainder=pay["remaining_amount"] if has_price else None,
               status=str(b.get("status") or "") or None)
    return out


PENALTIES = {
    "": "",                                    # not set in Settings
    "none": "без удержания",
    "first_night": "удерживается стоимость первой ночи",
    "percent": "удерживается {percent}% стоимости проживания",
    "prepayment": "предоплата не возвращается",
    "full": "удерживается полная стоимость проживания",
}


def rules_set(c: dict | None) -> bool:
    c = c or {}
    return c.get("free_days") not in (None, "") or bool(c.get("penalty"))


def rules_text(c: dict | None) -> str:
    """The cancellation rules of Settings in words (Russian, as guests read them)."""
    c = c or {}
    if not rules_set(c):
        return ""
    parts = []
    days = c.get("free_days")
    penalty = PENALTIES.get(c.get("penalty") or "", "").format(percent=c.get("percent") or 0)
    if days not in (None, ""):
        parts.append("бесплатная отмена в день заезда до времени заезда" if int(days) == 0
                     else f"бесплатная отмена не позднее чем за {int(days)} сут. до заезда")
        if penalty:
            parts.append("при более поздней отмене " + penalty)
    elif penalty:
        parts.append("при отмене " + penalty)
    if c.get("text"):
        parts.append(str(c["text"]).strip())
    text = "; ".join(parts)
    return text[:1].upper() + text[1:]


def stay_rules(times: dict | None) -> dict:
    """The listing's rules from Settings: Avito's API gives neither check-in/out times nor cancellation rules."""
    times = times or {}
    c = times.get("cancellation") or {}
    return {"check_in_time": times.get("check_in_time") or "", "check_out_time": times.get("check_out_time") or "",
            "cancellation": {"set": rules_set(c), "rules": rules_text(c) or "not set: Settings → Avito → Cancellation rules",
                             "free_days": c.get("free_days"), "penalty": c.get("penalty") or "",
                             "percent": c.get("percent") or 0, "notes": c.get("text") or ""},
            "source": "Settings → Avito (Avito's API does not give these)"}


def cancellation_for(b: dict, view: dict, c: dict | None, now: dt.datetime | None = None) -> dict:
    """What cancelling this booking costs the guest, by the rules of Settings."""
    c = c or {}
    out: dict = {"set": rules_set(c), "rules": rules_text(c)}
    from_avito = {k: v for k, v in b.items() if "cancel" in k.lower() or "refund" in k.lower()}
    if from_avito:
        out["from_avito"] = from_avito                    # in case Avito ever sends something about it
    if not out["set"]:
        out["rules"] = "not set: Settings → Avito → Cancellation rules"
        return out
    now = now or dt.datetime.now()
    price, nights, prepaid = view.get("price"), view.get("nights"), view.get("prepaid")
    kind = c.get("penalty") or ""
    penalty = None
    if isinstance(price, (int, float)):
        penalty = {"": 0, "none": 0, "percent": round(price * float(c.get("percent") or 0) / 100),
                   "first_night": round(price / nights) if nights else None,
                   "prepayment": prepaid if isinstance(prepaid, (int, float)) else 0,
                   "full": price}.get(kind)
    free_now = None
    days = c.get("free_days")
    if days not in (None, ""):
        try:
            hh, mm = (view.get("check_in_time") or "00:00").split(":")[:2]
            start = dt.datetime.fromisoformat(view["check_in"]).replace(hour=int(hh), minute=int(mm))
            free_until = start - dt.timedelta(days=int(days))
            out["free_until"] = free_until.strftime("%Y-%m-%d %H:%M")
            free_now = now < free_until
        except (KeyError, ValueError, TypeError):
            pass
    else:
        free_now = False                                  # no free period: the penalty applies at any time
    cost = 0 if free_now else penalty
    out.update(free_now=free_now, penalty_after_free_period=penalty, cost_if_cancelled_now=cost,
               refund_if_cancelled_now=max(0, prepaid - cost) if isinstance(prepaid, (int, float)) and cost is not None else None,
               as_of=now.strftime("%Y-%m-%d %H:%M"))
    return out


def booking_view(b: dict, times: dict | None = None) -> dict:
    """One booking the way Avito's order page shows it. times = {"check_in_time", "check_out_time", "cancellation"}
    from Settings, because Avito's API gives only the dates."""
    contact = b.get("contact") or {}
    dep = b.get("safe_deposit") or {}
    status = str(b.get("status") or "")
    times = times or {}
    pay = payment_of(b)
    price, prepaid = b.get("base_price"), pay["prepayment"]
    on_arrival = pay["remaining_amount"] if price is not None else None
    if not isinstance(dep, dict):
        dep = {}
    view = {"id": b.get("avito_booking_id"), "status": status, "status_text": BOOKING_STATUS.get(status.lower(), status),
            "check_in": str(b.get("check_in") or "")[:10], "check_out": str(b.get("check_out") or "")[:10],
            "check_in_time": times.get("check_in_time") or "", "check_out_time": times.get("check_out_time") or "",
            "nights": b.get("nights"), "guests": b.get("guest_count"),
            "price": price,                                   # base_price: stay for the whole booking
            "total_for_buyer": b.get("total_for_buyer"),      # what the guest pays in total (with Avito discounts)
            "prepaid": prepaid,                               # prepayment actually paid online (see payment_of)
            "commission": dep.get("tax"),                     # safe_deposit.tax: Avito commission
            "owner_amount": dep.get("owner_amount"),          # safe_deposit.owner_amount: you get from the prepayment
            "on_arrival": on_arrival,                         # base_price - prepayment: the guest pays at check-in
            **pay,                                            # base_price, prepayment, safe_deposit, remaining_amount,
                                                              # total_to_pay_on_checkin
            "name": contact.get("name") or "", "phone": contact.get("phone") or "", "email": contact.get("email") or ""}
    for key in ("check_in", "check_out"):              # date and time together: "2026-11-27 14:00"
        t = view[key + "_time"]
        view[key + "_at"] = (view[key] + (" " + t if t else "")) if view[key] else ""
    view["cancellation"] = cancellation_for(b, view, times.get("cancellation"))
    return view


def apply_rules(ctx: dict | None, times: dict) -> dict | None:
    """Put today's Settings rules (times, cancellation) into a saved chat context, so they are never stale."""
    if not ctx or ctx.get("source") != "avito":
        return ctx
    ctx = {**ctx, "rules": stay_rules(times)}
    views = [ctx.get("booking")] + list(ctx.get("other_bookings") or [])
    for v in (x for x in views if x):
        if "total_to_pay_on_checkin" not in v and v.get("price") is not None:   # saved before these fields existed
            v.update(payment_of({"base_price": v["price"], "prepayment": v.get("prepaid") or 0}))
        v["check_in_time"], v["check_out_time"] = times.get("check_in_time") or "", times.get("check_out_time") or ""
        for key in ("check_in", "check_out"):
            t = v[key + "_time"]
            v[key + "_at"] = (v[key] + (" " + t if t else "")) if v.get(key) else ""
        v["cancellation"] = cancellation_for({}, v, times.get("cancellation"))
    return ctx


def context_text(ctx: dict | None) -> str:
    """The booking and listing in words, for Qwen."""
    if not ctx:
        return ""
    lines = []
    item = ctx.get("listing") or {}
    if item:
        lines.append("Объявление на Авито: " + ", ".join(x for x in (item.get("title"), item.get("address"), item.get("price")) if x))
    b = ctx.get("booking")
    if b and guessed(ctx):          # never tell this guest another guest's dates and money
        lines.append("Бронь этого гостя на Авито не подтверждена (у объявления есть одна бронь, но, возможно, "
                     "другого гостя): не называй её даты и суммы, уточни даты у гостя.")
        b = None
    elif b:
        cin = (b.get("check_in") or "") + (f" с {b['check_in_time']}" if b.get("check_in_time") else "")
        cout = (b.get("check_out") or "") + (f" до {b['check_out_time']}" if b.get("check_out_time") else "")
        parts = [f"бронь №{b['id']}" if b.get("id") else "бронь", f"статус: {b['status_text']}" if b.get("status_text") else "",
                 f"заезд {cin}" if b.get("check_in") else "", f"выезд {cout}" if b.get("check_out") else "",
                 f"ночей: {b['nights']}" if b.get("nights") else "", f"гостей: {b['guests']}" if b.get("guests") else "",
                 f"стоимость проживания: {b['price']} ₽" if b.get("price") else "",
                 f"итого для гостя: {b['total_for_buyer']} ₽" if b.get("total_for_buyer") else "",
                 f"предоплата внесена: {b['prepaid']} ₽" if b.get("prepaid") else "",
                 f"доплата при заселении: {b['on_arrival']} ₽" if b.get("on_arrival") else "",
                 f"залог: {b['safe_deposit']} ₽" if b.get("safe_deposit") else "",
                 f"итого к оплате при заселении (с залогом): {b['total_to_pay_on_checkin']} ₽"
                 if b.get("safe_deposit") and b.get("total_to_pay_on_checkin") is not None else ""]
        lines.append("Бронь гостя на Авито: " + ", ".join(p for p in parts if p))
    elif item:
        lines.append("Бронь этого гостя на Авито не найдена.")
    rules = ctx.get("rules") or {}
    times = [f"заезд с {rules['check_in_time']}" if rules.get("check_in_time") else "",
             f"выезд до {rules['check_out_time']}" if rules.get("check_out_time") else ""]
    if any(times):
        lines.append("Правила объявления: " + ", ".join(t for t in times if t))
    cancel = (b or {}).get("cancellation") or {}
    if (rules.get("cancellation") or {}).get("set"):
        line = "Условия отмены: " + rules["cancellation"]["rules"]
        if cancel.get("free_until"):
            line += f". Для этой брони бесплатная отмена до {cancel['free_until']}"
        if cancel.get("cost_if_cancelled_now") is not None:
            line += f". Если отменить сейчас: удержание {cancel['cost_if_cancelled_now']} ₽"
            if cancel.get("refund_if_cancelled_now") is not None:
                line += f", возврат предоплаты {cancel['refund_if_cancelled_now']} ₽"
        lines.append(line)
    if not lines:
        return ""
    return "Данные с Авито (знаешь их без вопросов, не спрашивай их у гостя; не называй телефон и email гостя):\n" + "\n".join(lines)


def free_cancel(b: dict | None, now: dt.datetime | None = None) -> int | None:
    """From the booking and the cancellation rules of Settings: 1 = free cancellation now, 0 = not, None = unknown.
    Computed again at every message, so the deadline passing in the middle of a chat counts."""
    c = (b or {}).get("cancellation") or {}
    if not c.get("set"):
        return None
    if c.get("free_until"):
        try:
            return 1 if (now or dt.datetime.now()) < dt.datetime.fromisoformat(c["free_until"]) else 0
        except ValueError:
            return None
    return 0 if c.get("free_now") is False else None


LIVE_STATUSES = ("confirmed", "active", "paid")
STRONG_MATCH = ("booking number", "phone", "check-in date in avito's system message")


def guessed(ctx: dict | None) -> bool:
    """The booking was taken only because it is the listing's one active booking: it may be another guest's."""
    return str((ctx or {}).get("matched_by") or "").startswith("the only active/upcoming booking")


def strong_match(how: str | None) -> bool:
    """True when the chat's booking was matched by its number, the guest's phone or the check-in date in this chat's
    own Avito message — not only by a name or as the listing's only booking."""
    how = str(how or "").lower()
    return any(k in how for k in STRONG_MATCH)


def prepaid_state(b: dict | None) -> int | None:
    """The prepayment through Avito (Avito holds it until check-in): 1 = paid, 0 = not yet, None = unknown.
    Not yet: the booking waits for confirmation or payment, or it is confirmed with a price but nothing paid."""
    b = b or {}
    status = str(b.get("status") or "").lower()
    if status in ("canceled", "cancelled", "finished", "completed") or not b:
        return None
    if status in ("pending", "unpaid"):
        return 0
    prepaid = b.get("prepaid")
    if status == "paid" or (isinstance(prepaid, (int, float)) and not isinstance(prepaid, bool) and prepaid > 0):
        return 1
    if status in ("confirmed", "active") and b.get("price") is not None:
        return 0
    return None


def scheme_data(ctx: dict | None, now: dt.datetime | None = None) -> dict:
    """Values for the scheme's live data from the booking: nights, arrival weekday, guests, free_cancel,
    avito_prepaid (the prepayment through Avito) and debt = what the guest pays the owner at check-in (on_arrival;
    RealtyCalendar's "Задолженность", when known, wins in the engine)."""
    b = {} if guessed(ctx) else (ctx or {}).get("booking") or {}
    data = {}
    # money and cancel terms only from THIS guest's booking: a match by name or "the only booking of the listing"
    # may be another guest's, so then they stay unknown and the bot asks/checks as without Avito
    if strong_match((ctx or {}).get("matched_by")):
        fc = free_cancel(b, now)
        if fc is not None:
            data["free_cancel"] = fc
        pp = prepaid_state(b)
        if pp is not None:
            data["avito_prepaid"] = pp
        rest, prepaid = b.get("on_arrival"), b.get("prepaid")
        live = str(b.get("status") or "").lower() in LIVE_STATUSES
        known_prepaid = isinstance(prepaid, (int, float)) and not isinstance(prepaid, bool) and prepaid > 0
        if live and known_prepaid and isinstance(rest, (int, float)) and not isinstance(rest, bool):
            data["debt"] = max(0, rest)          # without a known prepayment the rest would be the full price
    if b.get("nights"):
        data["nights"] = b["nights"]
    if b.get("guests"):
        data["guests"] = data["guest_count"] = b["guests"]
    try:
        data["weekday"] = WEEKDAYS[dt.date.fromisoformat(b["check_in"]).weekday()]
    except (KeyError, ValueError, TypeError):
        pass
    return data


# ---------- polling ----------
class AvitoPoller(threading.Thread):
    def __init__(self, client: AvitoClient, engine, interval: float = 10.0):
        super().__init__(daemon=True, name="avito-poller")
        self.client, self.engine, self.interval = client, engine, interval
        self.status = "starting"
        self.stopped = threading.Event()
        self.last_ok_at = 0.0           # time of the last successful check of Avito chats
        self.last_error, self.last_error_at = "", 0.0
        self.last_chats = 0             # how many chats Avito returned last time
        self.handled = 0                # guest messages taken from Avito since the app started

    def enabled(self) -> bool:
        return bool(self.engine.config.get().get("avito", {}).get("enabled", True))

    def run(self) -> None:
        while not self.stopped.is_set():
            if not self.enabled():
                self.status = "off (Settings)"
                self.stopped.wait(3)
                continue
            try:
                self.handled += self.poll_once()
                self.status = f"connected as {self.client.account_name or self.client.user_id}"
                self.last_ok_at = time.time()
            except Exception as exc:        # SendError or anything else: keep polling whatever one bad chat does
                self.status = f"error: {exc}"[:240]
                self.last_error, self.last_error_at = str(exc)[:500], time.time()
            self.stopped.wait(self.interval)

    def poll_once(self) -> int:
        store = self.engine.store
        since = store.meta("avito_since")
        if since is None:                   # first connection: older messages are history, not to be answered
            since = str(int(time.time()))
            store.set_meta("avito_since", since)
        uid = self.client.ensure_user()
        handled = 0
        chats = self.client.chats()
        self.last_chats = len(chats)
        for chat in chats:
            last = chat.get("last_message") or {}
            key = "avito_last:" + str(chat.get("id"))
            if not last or str(last.get("id")) == store.meta(key):
                continue
            handled += self.read_chat(chat, uid, int(since))
            store.set_meta(key, str(last.get("id")))
        return handled

    def read_chat(self, chat: dict, uid: str, since: int) -> int:
        store = self.engine.store
        chat_id = str(chat["id"])
        seen_key = "avito_seen:" + chat_id
        seen = int(store.meta(seen_key, str(since)) or since)
        # ids already taken in the second `seen`: a 2nd photo sent in the same second must not be skipped
        seen_ids = set(json.loads(store.meta(seen_key + ":ids", "[]") or "[]"))
        guest = guest_of(chat, uid)
        recent = self.client.messages(chat_id, limit=100)
        new = [m for m in recent
               if ((m.get("created") or 0) > seen or ((m.get("created") or 0) == seen and str(m.get("id")) not in seen_ids))
               and m.get("direction") == "in" and str(m.get("author_id")) != uid]
        if not new:
            return 0
        title = guest.get("name") or "Avito guest"
        listing = listing_of(chat)
        existing = store.chat_by_external("avito", chat_id)
        if not existing or not existing.get("context") or existing["context"].get("listing", {}).get("item_id") != listing.get("item_id"):
            self.engine.set_context_for("avito", chat_id, title, self.build_context(listing, title, chat_id, recent))
        count = 0
        for m in new:
            text, image = self.content(m)
            if m.get("type") == "system":
                local = store.chat_by_external("avito", chat_id)
                if local and text:
                    self.engine.note(local["id"], "Avito: " + text)
                    self.refresh(local["id"])      # a system message is usually about the booking: reload it
            elif text or image:
                self.engine.incoming("avito", chat_id, title, text, image, username=listing.get("title", "")[:60],
                                     file=self.missing_file(m, text, image))
                count += 1
            created = m.get("created") or seen
            seen_ids = (seen_ids if created == seen else set()) | {str(m.get("id"))}
            seen = created
            store.set_meta(seen_key, str(seen))
            store.set_meta(seen_key + ":ids", json.dumps(sorted(seen_ids)))
        self.client.mark_read(chat_id)
        return count

    @staticmethod
    def missing_file(m: dict, text: str, image: str | None) -> dict | None:
        """Avito gives the bot pictures only. For anything else (and a picture that failed) the Review window says that
        the guest sent something to be opened in Avito."""
        kind = str(m.get("type") or "")
        if image:
            return None
        if kind in ("file", "document", "voice", "video", "audio"):
            return {"name": kind, "data": None}
        return {"name": "photo", "data": None} if kind == "image" or "[photo could not be downloaded]" in text else None

    def content(self, m: dict) -> tuple[str, str | None]:
        c = m.get("content") or {}
        text = c.get("text") or ""
        image = None
        sizes = (c.get("image") or {}).get("sizes") or {}
        if sizes:
            def area(k):
                try:
                    w, h = k.split("x")
                    return int(w) * int(h)
                except ValueError:
                    return 0
            url = sizes[max(sizes, key=area)]
            try:
                with urllib.request.urlopen(url, timeout=60) as resp:
                    image = data_url(resp.read(), resp.headers.get_content_type() or "image/jpeg")
            except (urllib.error.URLError, OSError):
                text = (text + " [photo could not be downloaded]").strip()
        if not text and not image:
            kind = m.get("type") or "message"
            if c.get("link"):
                text = str((c["link"] or {}).get("url") or c["link"])
            elif kind not in ("deleted",):
                text = f"[{kind}]"
        return text, image

    def times(self) -> dict:
        return self.engine.avito_times()

    def chat_hints(self, chat_id: str, messages: list[dict] | None = None) -> dict:
        """booking_hints of the chat's recent messages; read from Avito when not given. Never fails the lookup."""
        if messages is None and chat_id:
            try:
                messages = self.client.messages(chat_id, limit=100)
            except SendError:
                messages = []
        return booking_hints(messages)

    def build_context(self, listing: dict, guest_name: str, chat_id: str = "", messages: list[dict] | None = None) -> dict:
        ctx = {"source": "avito", "listing": listing, "booking": None, "other_bookings": [], "updated": int(time.time()),
               "rules": stay_rules(self.times())}
        if listing.get("item_id"):
            try:
                bookings = self.client.bookings(listing["item_id"])
                booking, others, how = match_booking(bookings, guest_name, self.chat_hints(chat_id, messages))
                times = self.times()
                ctx["booking"] = booking_view(booking, times) if booking else None
                ctx["matched_by"] = how
                ctx["other_bookings"] = [booking_view(b, times) for b in others][:10]
                ctx["booking_details"] = booking_details(chat_id, listing["item_id"], guest_name, booking)
            except SendError as exc:
                ctx["error"] = str(exc)[:300]
        return ctx

    def whoami(self) -> dict:
        """Check the connection now: get a token, ask Avito who we are, read the chat list.
        Shows each step as it went, with Avito's own answers, for the Settings window."""
        c = self.client
        out: dict = {"api": c.base, "keys": keys_info(), "reading_enabled": self.enabled(), "steps": []}

        def step(name, fn):
            started = time.monotonic()
            rec = {"step": name}
            try:
                rec["result"], rec["ok"] = fn(), True
            except SendError as exc:
                rec["ok"], rec["error"] = False, str(exc)
            rec["ms"] = int((time.monotonic() - started) * 1000)
            out["steps"].append(rec)
            return rec["ok"]

        def token():
            c.token(force=True)
            return {"received": True, "valid_until": dt.datetime.fromtimestamp(c._token_until).isoformat(timespec="seconds")}

        def me():
            raw = c.call("GET", "/core/v1/accounts/self")
            if isinstance(raw, dict) and raw.get("id"):
                c.user_id = c.user_id or str(raw["id"])
                c.account_name = raw.get("name") or c.account_name
            return raw

        def chats():
            items = c.chats(limit=5)
            return {"chats_returned": len(items), "latest": [
                {"chat_id": ch.get("id"), "guest": guest_of(ch, c.user_id).get("name"),
                 "listing": listing_of(ch).get("title"),
                 "last_message": ((ch.get("last_message") or {}).get("content") or {}).get("text", "")[:80]} for ch in items]}

        if step("1. sign in with client id and secret (POST /token)", token):
            if step("2. who am I (GET /core/v1/accounts/self)", me):
                step("3. read chats (GET /messenger/v2/accounts/{id}/chats)", chats)
        out["account"] = {"user_id": c.user_id or None, "name": c.account_name or None,
                          "user_id_from_env": bool(os.environ.get("AVITO_USER_ID", "").strip())}
        out["ok"] = all(s["ok"] for s in out["steps"]) and len(out["steps"]) == 3
        stamp = lambda t: dt.datetime.fromtimestamp(t).isoformat(timespec="seconds") if t else None  # noqa: E731
        out["background_reading"] = {
            "status": self.status, "every_seconds": self.interval, "last_success": stamp(self.last_ok_at),
            "chats_seen_last_time": self.last_chats, "guest_messages_taken_since_start": self.handled,
            "last_error": self.last_error or None, "last_error_at": stamp(self.last_error_at),
            "answering_messages_newer_than": stamp(int(self.engine.store.meta("avito_since", "0") or 0))}
        return out

    def debug_by_avito_id(self, text: str) -> dict:
        """Settings -> "Booking details": any Avito chat, by its id or a link to it
        (for example https://www.avito.ru/profile/messenger/channel/u2i-mksF_O96GppIYshxreJ0WA),
        or an order, by its link (https://www.avito.ru/str/order/seller/2787286890751365056) or number."""
        order = parse_order_id(text)
        if order:
            out = self.find_booking(order)
            out["input"] = text
            return out
        avito_id = parse_chat_id(text)
        if not avito_id:
            return {"error": "write an Avito chat id (u2i-...) or paste the chat link", "steps": [], "input": text}
        local = self.engine.store.chat_by_external("avito", avito_id)
        out = self.debug(local["id"]) if local else self._debug(avito_id, None)
        out["input"] = text
        return out

    def booking_by_chat(self, text: str) -> tuple[int, dict]:
        """Booking details of an Avito chat as plain JSON, by its id or link:
        'u2i-mksF_O96GppIYshxreJ0WA' or 'https://www.avito.ru/profile/messenger/channel/u2i-mksF_O96GppIYshxreJ0WA'.
        Returns (HTTP status, JSON). Asks Avito now; does not create a chat in the inbox or answer anybody."""
        avito_id = parse_chat_id(text)
        if not avito_id:
            return 400, {"error": "give an Avito chat id (u2i-...) or the chat link", "input": text}
        out: dict = {"chat_id": avito_id, "found": False, "stay_rules": stay_rules(self.times())}
        local = self.engine.store.chat_by_external("avito", avito_id)
        out["inbox_chat_id"] = local["id"] if local else None
        try:
            uid = self.client.ensure_user()
            raw_chat = self.client.chat(avito_id)
        except SendError as exc:
            status = 404 if "HTTP 404" in str(exc) else 502
            return status, {**out, "error": str(exc)}
        if not isinstance(raw_chat, dict) or not raw_chat.get("id"):
            return 404, {**out, "error": "Avito did not return this chat: check the id, and that it belongs to this account"}
        guest = guest_of(raw_chat, uid)
        listing = listing_of(raw_chat)
        out["guest"] = {"id": guest.get("id"), "name": guest.get("name") or ""}
        out["listing"] = listing or None
        if not listing.get("item_id"):
            return 200, {**out, "booking": None, "error": "the chat is not about a listing, so it has no booking"}
        try:
            bookings = self.client.bookings(listing["item_id"])
        except SendError as exc:
            return 502, {**out, "error": str(exc)}
        hints = self.chat_hints(avito_id)
        booking, others, how = match_booking(bookings, guest.get("name") or (local or {}).get("title") or "", hints)
        times = self.times()
        view = booking_view(booking, times) if booking else None
        out.update(found=booking is not None,
                   booking_details=booking_details(avito_id, listing["item_id"], guest.get("name") or "", booking),
                   booking=view,
                   booking_raw=booking,
                   payment={k: view[k] for k in ("base_price", "prepayment", "safe_deposit", "remaining_amount",
                                                 "total_to_pay_on_checkin")} if view else None,
                   other_bookings=[booking_view(b, times) for b in others],
                   bookings_received=len(bookings), hints_from_messages=hints, matched_by=how)
        if not booking:
            out["error"] = f"no booking found: {how}"
        return 200, out

    def order_page(self, text: str) -> dict:
        """Everything Avito's API tells about one booking, for the /booking page. text: a chat id or link
        (u2i-..., .../profile/messenger/channel/u2i-...) or an order link or number (.../str/order/seller/<n>).
        "requests": every call made to Avito, as made (method, URL, status, time, response), like Postman.
        "details": the same put together the way Avito's order page shows it."""
        out: dict = {"input": text, "requests": [], "details": None}
        c = self.client

        def req(name: str, path: str, query: dict | None = None):
            rec = {"name": name, "method": "GET",
                   "url": c.base + path + (("?" + urllib.parse.urlencode(query)) if query else "")}
            started = time.monotonic()
            try:
                rec["response"], rec["ok"], rec["status"] = c.call("GET", path, query=query), True, 200
            except SendError as exc:
                code = re.search(r"HTTP (\d{3})", str(exc))
                rec.update(ok=False, error=str(exc), status=int(code.group(1)) if code else None)
            rec["ms"] = int((time.monotonic() - started) * 1000)
            out["requests"].append(rec)
            return rec.get("response") if rec["ok"] else None

        order_id = parse_order_id(text)
        chat_id = "" if order_id else parse_chat_id(text)
        if not (order_id or chat_id):
            out["error"] = "give an Avito chat id or link (u2i-...), or an order link or number (/str/order/seller/...)"
            return out
        me = req("Account (who am I)", "/core/v1/accounts/self")
        try:
            uid = c.ensure_user()
        except SendError as exc:
            out["error"] = f"cannot sign in to Avito: {exc}"
            return out
        raw_chat, listing, booking, bookings, item_id, msgs, how = None, {}, None, [], None, None, ""

        if chat_id:
            raw_chat = req("Chat", f"/messenger/v2/accounts/{uid}/chats/{chat_id}")
            if not isinstance(raw_chat, dict) or not raw_chat.get("id"):
                out["error"] = "Avito did not return this chat: check the id, and that it belongs to this account"
                return out
            listing = listing_of(raw_chat)
            item_id = listing.get("item_id")
            if item_id:
                data = req("Bookings of the listing", c.bookings_path(item_id), c.booking_query())
                if data is None and c.past_dates_refused(out["requests"][-1].get("error", "")):
                    data = req("Bookings of the listing (again, from today)", c.bookings_path(item_id), c.booking_query())
                bookings = (data or {}).get("bookings") or [] if isinstance(data, dict) else []
                msgs = req("Last messages of the chat", f"/messenger/v3/accounts/{uid}/chats/{chat_id}/messages/", {"limit": 100})
                hints = booking_hints((msgs or {}).get("messages") if isinstance(msgs, dict) else [])
                booking, _, how = match_booking(bookings, guest_of(raw_chat, uid).get("name") or "", hints)
        else:
            items, page = [], 1
            while page <= 5:
                data = req(f"Your listings, page {page}", "/core/v1/items", {"per_page": 100, "page": page})
                found = (data.get("resources") or []) if isinstance(data, dict) else []
                items += found
                if len(found) < 100:
                    break
                page += 1
            for it in items:
                if not it.get("id"):
                    continue
                data = req(f"Bookings of listing {it['id']}", c.bookings_path(it["id"]), c.booking_query(skip_error=True))
                if data is None and c.past_dates_refused(out["requests"][-1].get("error", "")):
                    data = req(f"Bookings of listing {it['id']} (again, from today)", c.bookings_path(it["id"]),
                               c.booking_query(skip_error=True))
                got = (data.get("bookings") or []) if isinstance(data, dict) else []
                hit = next((b for b in got if str(b.get("avito_booking_id")) == order_id), None)
                if hit:
                    booking, bookings, item_id, how = hit, got, it["id"], "order number = avito_booking_id"
                    listing = {"item_id": it["id"], "title": it.get("title") or "", "url": it.get("url") or "",
                               "price": str(it.get("price") or ""), "address": it.get("address") or ""}
                    break
            if booking is None:
                out["error"] = (f"order {order_id} was not found among the bookings of your listings "
                                f"(asked from {c.booking_query()['date_start']} to {c.booking_query()['date_end']}).")
                return out
            # the guest's chat about this listing: the one whose guest name matches the booking's contact
            data = req("Chats about this listing", f"/messenger/v2/accounts/{uid}/chats",
                       {"item_ids": item_id, "chat_types": "u2i", "limit": 100})
            words = set(_norm((booking.get("contact") or {}).get("name", "")))
            for ch in (data.get("chats") or []) if isinstance(data, dict) else []:
                if listing_of(ch).get("item_id") in (None, item_id) and words & set(_norm(guest_of(ch, uid).get("name", ""))):
                    raw_chat, chat_id = ch, str(ch.get("id"))
                    break

        item = req("Listing details", f"/core/v1/accounts/{uid}/items/{item_id}/") if item_id else None
        if msgs is None and chat_id:
            msgs = req("Last messages of the chat", f"/messenger/v3/accounts/{uid}/chats/{chat_id}/messages/", {"limit": 30})
        times = self.times()
        view = booking_view(booking, times) if booking else None
        guest = guest_of(raw_chat, uid) if raw_chat else {}
        if isinstance(item, dict):
            listing = {**listing, "status": item.get("status") or "", "url": listing.get("url") or item.get("url") or ""}
        messages = []
        for m in sorted(((msgs or {}).get("messages") or []) if isinstance(msgs, dict) else [], key=lambda m: m.get("created") or 0):
            who = "system" if m.get("type") == "system" else "guest" if m.get("direction") == "in" else "you"
            content = m.get("content") or {}
            messages.append({"at": dt.datetime.fromtimestamp(m.get("created") or 0).strftime("%Y-%m-%d %H:%M"), "from": who,
                             "text": content.get("text") or ("[photo]" if content.get("image") else f"[{m.get('type') or 'message'}]")})
        local = self.engine.store.chat_by_external("avito", chat_id) if chat_id else None
        oid = (view or {}).get("id") or order_id
        out["details"] = {
            "order_id": oid, "order_url": f"https://www.avito.ru/str/order/seller/{oid}" if oid else "",
            "chat_id": chat_id or None, "chat_url": f"https://www.avito.ru/profile/messenger/channel/{chat_id}" if chat_id else "",
            "inbox_chat_id": local["id"] if local else None,
            "account": {"id": uid, "name": (me or {}).get("name") if isinstance(me, dict) else c.account_name},
            "guest": {"name": (view or {}).get("name") or guest.get("name") or "", "phone": (view or {}).get("phone") or "",
                      "email": (view or {}).get("email") or "", "avito_user_id": guest.get("id"),
                      "name_in_chat": guest.get("name") or ""},
            "listing": listing or None, "booking": view, "matched_by": how or None, "stay_rules": stay_rules(times),
            "other_bookings": [booking_view(b, times) for b in bookings if b is not booking][:20],
            "messages": messages[-30:],
            "not_in_avito_api": ["check-in and check-out times", "cancellation rules"],
        }
        if chat_id and not booking:
            out["error"] = f"no booking of this guest was found for the listing: {how}"
        return out

    def find_booking(self, booking_id: str) -> dict:
        """Look for a booking by its number in every listing of the account (bookings from 30 days back to a year ahead)."""
        out: dict = {"order_id": booking_id, "steps": [],
                     "how": "lists your listings (GET /core/v1/items), asks each one for bookings from 30 days back to a year ahead, "
                            "and looks for avito_booking_id equal to the order number"}
        try:
            uid = self.client.ensure_user()
            out["account"] = {"user_id": uid, "name": self.client.account_name}
        except SendError as exc:
            out["account"] = {"error": str(exc)}
            return out
        items, page = [], 1
        while page <= 10:
            started = time.monotonic()
            query = {"per_page": 100, "page": page}
            rec = {"step": f"listings, page {page}", "request": f"GET {self.client.base}/core/v1/items?" + urllib.parse.urlencode(query)}
            try:
                data = self.client.call("GET", "/core/v1/items", query=query)
                rec["ok"] = True
                found = (data.get("resources") or []) if isinstance(data, dict) else []
                rec["response"] = {"listings": [{"id": r.get("id"), "title": r.get("title"), "status": r.get("status"),
                                                 "category": (r.get("category") or {}).get("name")} for r in found]}
            except SendError as exc:
                rec["ok"], rec["error"], found = False, str(exc), []
            rec["ms"] = int((time.monotonic() - started) * 1000)
            out["steps"].append(rec)
            items += found
            if len(found) < 100:
                break
            page += 1
        out["listings_checked"] = 0
        for item in items:
            if not item.get("id"):
                continue
            started = time.monotonic()
            path = self.client.bookings_path(item["id"])
            rec = {"step": f"bookings of listing {item['id']} ({item.get('title') or ''})"}
            try:
                try:
                    query = self.client.booking_query(skip_error=True)
                    data = self.client.call("GET", path, query=query)
                except SendError as exc:
                    if not self.client.past_dates_refused(str(exc)):
                        raise
                    rec["retried_from_today"] = str(exc)          # Avito refused dates in the past: asked again
                    query = self.client.booking_query(skip_error=True)
                    data = self.client.call("GET", path, query=query)
                rec["ok"] = True
                bookings = (data.get("bookings") or []) if isinstance(data, dict) else []
                rec["bookings_received"] = len(bookings)
            except SendError as exc:
                rec["ok"], rec["error"], bookings = False, str(exc), []
            rec["request"] = f"GET {self.client.base}{path}?" + urllib.parse.urlencode(query)
            rec["ms"] = int((time.monotonic() - started) * 1000)
            out["listings_checked"] += 1
            hit = next((b for b in bookings if str(b.get("avito_booking_id")) == str(booking_id)), None)
            if hit:
                rec["response"] = {"bookings": bookings}
                out["steps"].append(rec)
                out["match"] = {"matched_booking": hit, "matched_view": booking_view(hit, self.times()),
                                "bookings_received": len(bookings),
                                "listing": {"item_id": item["id"], "title": item.get("title"), "url": item.get("url"),
                                            "address": item.get("address")}}
                return out
            out["steps"].append(rec)
        q = self.client.booking_query()
        out["error"] = (f"booking {booking_id} was not found in {out['listings_checked']} listings (bookings from "
                        f"{q['date_start']} to {q['date_end']}); or the order number is not the same as avito_booking_id.")
        return out

    def debug(self, local_chat_id: int) -> dict:
        """Ask Avito again for this chat and its listing's bookings and return everything as it came back,
        step by step, so the manager can see whether the API answers and what it answers."""
        chat = self.engine.store.chat(local_chat_id)
        if not chat or chat["channel"] != "avito":
            return {"inbox_chat": {"id": local_chat_id}, "steps": [], "error": "this is not an Avito chat"}
        if chat["external_id"].startswith("test:"):
            return {"inbox_chat": {"id": local_chat_id, "title": chat["title"]}, "steps": [],
                    "error": "this is a test chat made with 'Test message'; it does not exist in Avito"}
        return self._debug(chat["external_id"], chat)

    def _debug(self, avito_chat_id: str, chat: dict | None) -> dict:
        out: dict = {"avito_chat_id": avito_chat_id,
                     "inbox_chat": {"id": chat["id"], "title": chat["title"]} if chat else "not in the inbox yet",
                     "steps": [], "saved_context": chat.get("context") if chat else None,
                     "stay_rules": stay_rules(self.times())}

        def step(name, method, path, query=None):
            url = self.client.base + path + (("?" + urllib.parse.urlencode(query)) if query else "")
            rec = {"step": name, "request": f"{method} {url}"}
            started = time.monotonic()
            try:
                rec["response"] = self.client.call(method, path, query=query)
                rec["ok"] = True
            except SendError as exc:
                rec["ok"], rec["error"] = False, str(exc)
            rec["ms"] = int((time.monotonic() - started) * 1000)
            out["steps"].append(rec)
            return rec.get("response") if rec["ok"] else None

        try:
            uid = self.client.ensure_user()
            out["account"] = {"user_id": uid, "name": self.client.account_name, "token": "ok"}
        except SendError as exc:
            out["account"] = {"error": str(exc)}
            return out
        raw_chat = step("1. chat (listing and guest)", "GET", f"/messenger/v2/accounts/{uid}/chats/{avito_chat_id}")
        if raw_chat is None and chat is None:
            out["error"] = "Avito did not return this chat: check the id, and that the chat belongs to this account"
            return out
        listing = listing_of(raw_chat) if isinstance(raw_chat, dict) else ((chat or {}).get("context") or {}).get("listing") or {}
        guest = guest_of(raw_chat, uid) if isinstance(raw_chat, dict) else {}
        out["listing_found"] = listing or None
        if not listing.get("item_id"):
            out["error"] = "the chat has no listing (context.value.id), so bookings cannot be asked for"
            return out
        path = self.client.bookings_path(listing["item_id"])
        raw = step("2. bookings of the listing", "GET", path, self.client.booking_query())
        if raw is None and self.client.past_dates_refused(out["steps"][-1].get("error", "")):
            raw = step("2. bookings of the listing (again, from today)", "GET", path, self.client.booking_query())
        msgs = step("3. last messages (Avito's system messages about the booking)", "GET",
                    f"/messenger/v3/accounts/{uid}/chats/{avito_chat_id}/messages/", {"limit": 100})
        if isinstance(raw, dict):
            bookings = raw.get("bookings", []) or []
            name = guest.get("name") or (chat or {}).get("title") or ""
            hints = booking_hints((msgs or {}).get("messages") if isinstance(msgs, dict) else [])
            booking, others, how = match_booking(bookings, name, hints)
            out["match"] = {"guest_name_in_chat": name, "bookings_received": len(bookings), "hints_from_messages": hints,
                            "matched_booking": booking, "matched_view": booking_view(booking, self.times()) if booking else None,
                            "how": how, "other_open_bookings": [b.get("avito_booking_id") for b in others]}
        return out

    def refresh(self, local_chat_id: int) -> dict | None:
        """Reload the listing and booking of one chat (the page's Refresh button)."""
        chat = self.engine.store.chat(local_chat_id)
        if not chat or chat["channel"] != "avito" or chat["external_id"].startswith("test:"):
            return chat.get("context") if chat else None
        try:
            listing = listing_of(self.client.chat(chat["external_id"]))
        except SendError:
            listing = (chat.get("context") or {}).get("listing") or {}
        ctx = self.build_context(listing, chat["title"], chat["external_id"])
        self.engine.set_context(local_chat_id, ctx)
        return ctx
