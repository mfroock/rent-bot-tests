"""RealtyCalendar debt: the amount after "Задолженность:" on a booking's card, from the rc_debt service.

The service (rc-bot/rc_debt.py --serve) logs in to realtycalendar.ru, finds the booking by address and date and
reads its edit card. This module calls it over HTTP and turns the answer into chat context:

  context["realty"] = {"query": {"address", "date"},       what was asked (from Avito, or typed by the operator)
                       "result": {...service answer...},   ok, address, guest, check_in, check_out, debt, debt_text
                       "error": "...",                     the service's message when there is no result
                       "checked": "2026-11-26T18:30:00"}   when it was asked

The AI is told the debt (context_text), and the scheme's live data "debt" is filled from it (scheme_data), so the
bot's texts can say {debt} and arrows can have guards such as "debt > 0".
"""
from __future__ import annotations

import datetime as dt
import http.client
import json
import socket
import urllib.error
import urllib.request

from .avito import guessed   # a guessed booking may be another guest's: no debt lookup by it

DEFAULT_URL = "http://127.0.0.1:8765"
ERROR_TTL_MINUTES = 2      # a failed lookup is tried again after this long, not after max_age_minutes


class RealtyError(Exception):
    """The service could not be reached or answered with an error."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None                 # a redirect would carry X-Token to another address


_OPENER = urllib.request.build_opener(_NoRedirect)


class RealtyClient:
    def __init__(self, url: str = DEFAULT_URL, token: str = "", timeout: float = 150):
        self.url = (url or DEFAULT_URL).rstrip("/")
        self.token, self.timeout = token or "", timeout

    def _request(self, path: str, body: dict | None = None) -> dict:
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.token:
            headers["X-Token"] = self.token
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, headers=headers, method="POST" if data else "GET")
        try:
            with _OPENER.open(req, timeout=self.timeout) as r:  # noqa: S310 - the owner's own service URL
                answer = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                answer = json.loads(exc.read().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                answer = {}
            raise RealtyError((answer.get("error") if isinstance(answer, dict) else "") or f"HTTP {exc.code}") from None
        except (socket.timeout, TimeoutError):
            raise RealtyError(f"the RealtyCalendar service at {self.url} did not answer in {self.timeout:g} s") from None
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
            reason = getattr(exc, "reason", exc)
            raise RealtyError(f"the RealtyCalendar service at {self.url} is not reachable ({reason}). "
                              "Start it: rc_debt.py --serve") from None
        if not isinstance(answer, dict):
            raise RealtyError("the RealtyCalendar service gave an answer that is not a JSON object")
        return answer

    def health(self) -> bool:
        return bool(self._request("/health").get("ok"))

    def login_check(self) -> dict:
        """The service logs in to RealtyCalendar now: {"ok", "message"}."""
        return self._request("/login_check", {})

    def debt(self, address: str, date: str) -> dict:
        """The service's answer: {"ok": true, "debt", "debt_text", ...} or {"ok": false, "error"}."""
        return self._request("/debt", {"address": address, "date": date})


# ---------- what to ask ----------
def query_from(context: dict | None) -> dict | None:
    """Address and date for the lookup: the operator's own query if there is one, else the Avito listing's address
    and the booking's check-in date."""
    ctx = context or {}
    avito = avito_query(ctx)
    if avito:                       # the chat's own booking: an operator's lookup of another booking never replaces it
        return avito
    q = (ctx.get("realty") or {}).get("query") or {}
    if q.get("address") and q.get("date"):
        return {"address": q["address"], "date": q["date"], "manual": bool(q.get("manual"))}
    return None


def avito_query(context: dict | None) -> dict | None:
    ctx = context or {}
    address = (ctx.get("listing") or {}).get("address") or ""
    date = "" if guessed(ctx) else (ctx.get("booking") or {}).get("check_in") or ""
    return {"address": address, "date": date} if address and date else None


def for_guest(context: dict | None) -> dict | None:
    """The result the AI and the scheme may use: only the answer for this chat's own booking. When the chat has an
    Avito booking, an answer the operator got for another address or date is shown to the operator only."""
    r = (context or {}).get("realty") or {}
    res = r.get("result")
    if not res:
        return None
    avito = avito_query(context)
    q = r.get("query") or {}
    if avito and (q.get("address") != avito["address"] or q.get("date") != avito["date"]):
        return None
    return res


def fresh(context: dict | None, query: dict, max_age_minutes: float, now: dt.datetime | None = None) -> bool:
    """True when the context already has an answer for this query that is younger than max_age_minutes."""
    r = (context or {}).get("realty") or {}
    q = r.get("query") or {}
    if not r.get("checked") or q.get("address") != query.get("address") or q.get("date") != query.get("date"):
        return False
    if not r.get("result"):
        max_age_minutes = min(max_age_minutes, ERROR_TTL_MINUTES)
    try:
        age = ((now or dt.datetime.now()) - dt.datetime.fromisoformat(r["checked"])).total_seconds()
    except (TypeError, ValueError):
        return False
    return 0 <= age < max_age_minutes * 60


def record(query: dict, answer: dict | None = None, error: str = "", now: dt.datetime | None = None) -> dict:
    """The context["realty"] block for one lookup."""
    out = {"query": query, "checked": (now or dt.datetime.now()).isoformat(timespec="seconds")}
    if answer and answer.get("ok"):
        out["result"] = answer
    else:
        out["error"] = error or (answer or {}).get("error") or "no answer"
    return out


# ---------- what the AI and the scheme get ----------
def context_text(context: dict | None) -> str:
    """The debt in words, for Qwen."""
    r = (context or {}).get("realty") or {}
    res = for_guest(context)
    if not res:
        return ""
    when = f"заезд {res.get('check_in')}, выезд {res.get('check_out')}" if res.get("check_in") else ""
    return ("Данные из RealtyCalendar (проверено " + str(r.get("checked", "")).replace("T", " ")[:16] + "): "
            f"объект «{res.get('address')}», " + (when + ", " if when else "")
            + f"задолженность гостя: {res.get('debt_text')}. "
            "Это сумма, которую гость ещё должен заплатить. Называй её, если гость спрашивает про оплату или доплату."
            + terms_text(res))


def terms_text(res: dict) -> str:
    """The booking site's tariff and cancellation terms in words, for Qwen."""
    parts = []
    if res.get("rate"):
        parts.append(f"тариф на сайте бронирования: «{res['rate']}»")
    if res.get("cancel_text"):
        parts.append(f"условия отмены на сайте: «{res['cancel_text']}»")
    if res.get("refundable") is False:
        parts.append("бесплатной отмены нет (невозвратный тариф)")
    elif res.get("free_cancel_until"):
        parts.append("бесплатная отмена до " + str(res["free_cancel_until"]).replace("T", " "))
    return (" " + "; ".join(parts)[:1].upper() + "; ".join(parts)[1:] + ".") if parts else ""


def free_cancel(res: dict | None, now: dt.datetime | None = None) -> int | None:
    """From the booking site's terms (rc_debt: refundable, free_cancel_until): 1 = free cancellation now,
    0 = not (non-refundable tariff, or the deadline has passed), None = the site does not say."""
    res = res or {}
    if res.get("refundable") is False:
        return 0
    until = res.get("free_cancel_until")
    if until:
        try:
            return 1 if (now or dt.datetime.now()) < dt.datetime.fromisoformat(str(until)) else 0
        except ValueError:
            return None
    return None


def scheme_data(context: dict | None, now: dt.datetime | None = None) -> dict:
    """Live data for the scheme: debt (a number, in rubles) and free_cancel (1/0), when they are known."""
    res = for_guest(context) or {}
    out = {}
    debt = res.get("debt")
    if isinstance(debt, (int, float)) and not isinstance(debt, bool):
        out["debt"] = debt
    fc = free_cancel(res, now)
    if fc is not None:
        out["free_cancel"] = fc
    return out
