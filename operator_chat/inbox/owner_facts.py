"""The owner's facts told to the AI and to the scheme's live data: administrator's phone, payment method, deposit
by nights, work hours. They fill {admin_phone} {payment_method} {deposit} {work_hours} in the scheme's instructions."""
from __future__ import annotations

import datetime as dt

PLACEHOLDERS = ("admin_phone", "payment_method", "deposit", "work_hours")
UNKNOWN = "уточнит администратор"
NO_DEPOSIT = "не нужен"


def _nights_gen(n: int) -> str:
    """'1 ночи', '2 ночей', '21 ночи' (after "до" and "от")."""
    return f"{n} ночи" if n % 10 == 1 and n % 100 != 11 else f"{n} ночей"


def _money(amount: int) -> str:
    return f"{amount} ₽"


def deposit_for(tiers: list, nights) -> str | None:
    """The deposit text for a stay of `nights` ('5000 ₽' or 'не нужен'); None when the nights are not known."""
    if not isinstance(nights, int) or isinstance(nights, bool) or nights < 1:
        return None
    for t in tiers or []:
        if nights <= t["max_nights"]:
            return _money(t["amount"]) if t["amount"] > 0 else NO_DEPOSIT
    return NO_DEPOSIT


def deposit_tiers_text(tiers: list) -> str:
    """All tiers in words, for a chat whose nights are not known yet."""
    if not tiers:
        return NO_DEPOSIT
    parts, prev = [], 0
    for t in tiers:
        n = t["max_nights"]
        span = "на 1 ночь" if n == 1 else f"до {_nights_gen(n)}"
        parts.append(f"{span} — {_money(t['amount']) if t['amount'] > 0 else NO_DEPOSIT}")
        prev = n
    parts.append(f"от {_nights_gen(prev + 1)} залог не нужен")
    return "зависит от срока: " + "; ".join(parts)


def deposit_text(tiers: list, nights) -> str:
    return deposit_for(tiers, nights) or deposit_tiers_text(tiers)


def deposit_line(cfg: dict, nights) -> str:
    """'Залог: 3000 ₽.' for the payment texts; '' when no deposit is needed or the nights are not known."""
    try:
        text = deposit_for(_tiers(cfg), nights)
    except Exception:  # noqa: BLE001 - a hand-edited config.json: say nothing to the guest
        return ""
    return f"Залог: {text}." if text and text != NO_DEPOSIT else ""


def payment_line(method: str) -> str:
    """'Способ оплаты: перевод по СБП.' for the payment texts; '' when no method is chosen."""
    m = str(method or "").strip()
    if not m or m == UNKNOWN:
        return ""
    return f"Способ оплаты: {m}" + ("" if m[-1] in ".!?" or "://" in m.split()[-1] else ".")


def work_hours_text(hours: dict) -> str:
    return f"с {hours['from']} до {hours['to']}"


def nights_of(context: dict | None, avito_data: dict | None = None) -> int | None:
    """Nights of this chat's booking: the test chat's own value, Avito's booking, or RealtyCalendar's dates."""
    from . import realty as rc
    ctx = context or {}
    for n in (((ctx.get("test") or {}).get("data") or {}).get("nights"), (avito_data or {}).get("nights")):
        if isinstance(n, int) and not isinstance(n, bool) and n > 0:
            return n
    res = rc.for_guest(ctx) or {}
    try:
        n = (dt.date.fromisoformat(str(res["check_out"])[:10]) - dt.date.fromisoformat(str(res["check_in"])[:10])).days
    except (KeyError, ValueError, TypeError):
        return None
    return n if n > 0 else None


def _safe(make) -> str:
    """A hand-edited config.json may hold anything: a bad value never stops the AI, it becomes "уточнит администратор"."""
    try:
        value = make()
        return str(value).strip() if value is not None and str(value).strip() else UNKNOWN
    except Exception:  # noqa: BLE001
        return UNKNOWN


def _tiers(cfg: dict) -> list:
    tiers = (cfg.get("deposit") or {}).get("tiers") or []
    out = [(t["max_nights"], t["amount"]) for t in tiers]       # TypeError/KeyError: bad file
    if not all(isinstance(n, int) and isinstance(a, int) and not isinstance(n, bool) and not isinstance(a, bool)
               for n, a in out):
        raise ValueError("bad deposit tiers")
    return [{"max_nights": n, "amount": a} for n, a in sorted(out)]


def values(cfg: dict, context: dict | None, avito_data: dict | None = None) -> dict:
    """{admin_phone, payment_method, deposit, work_hours} as text for this chat."""
    cfg = cfg if isinstance(cfg, dict) else {}
    method = str((context or {}).get("payment_method") or "").strip() or _safe(lambda: cfg["payment"]["default_method"])
    return {"admin_phone": _safe(lambda: cfg["admin_phone"]),
            "payment_method": method,
            "deposit": _safe(lambda: deposit_text(_tiers(cfg), nights_of(context, avito_data))),
            "work_hours": _safe(lambda: work_hours_text(cfg["work_hours"]))}


def fill(text: str, vals: dict) -> str:
    for k in PLACEHOLDERS:
        text = text.replace("{" + k + "}", str(vals[k]))
    return text
