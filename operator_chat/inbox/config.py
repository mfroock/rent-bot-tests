"""Settings in config.json next to run.bat. The page's Settings window edits them."""
from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path

from .reviews import DEFAULT_PHASES as DEFAULT_REVIEW_PHASES, KINDS as REVIEW_KINDS

ROOT = Path(__file__).resolve().parent.parent
DEFAULTS = {
    "scheme_dir": "../rent_workflow_studio/schemes",   # folder of the blueprint editor's schemes
    "scheme": "zaselenie",                              # scheme the AI assistant follows
    "ai_mode": "help",                                   # off | help | check (same as the editor's chat)
    "ai_trigger": "manual",                              # manual: the AI answers only when the operator presses
                                                         # "AI reply"; auto: it answers every guest message by itself
    "telegram": {"enabled": False, "token": ""},
    "whatsapp": {"enabled": False, "token": "", "phone_number_id": "", "verify_token": ""},
    "webhook": {"secret": "", "outbound_url": ""},      # other sites (Booking, Airbnb, ...) through your integration
    # Avito keys are in .env, not here. Check-in/out times are not in Avito's API: they are the listing's rules.
    "avito": {"enabled": True, "check_in_time": "14:00", "check_out_time": "11:00",
              # cancellation rules are not in Avito's API either. free_days: free cancellation until N days before
              # check-in (null = no free period); penalty after it: none | first_night | percent | prepayment | full
              "cancellation": {"free_days": None, "penalty": "", "percent": 0, "text": ""}},
    # RealtyCalendar debt ("Задолженность:" on the booking card), from the rc_debt service (rc-bot/rc_debt.py --serve).
    # auto: before the AI answers, look the debt up by the Avito listing's address and the check-in date
    # (or the address and date typed in the chat's "Debt" window), at most once per max_age_minutes.
    # timers of the scheme (e.g. 7 minutes to pay): enabled = the inbox takes them by itself; off = it tells you
    "timers": {"enabled": False},
    "realty": {"enabled": True, "url": "http://127.0.0.1:8765", "token": "", "auto": True, "max_age_minutes": 30},
    # Owner review: in these phases the guest's passport or receipt photo waits in the "Review" window; the owner's
    # Approve takes the phase's pass step, Decline its fail step. enabled false = you press the steps in the chat.
    # passport_check / receipt_check: the photos are also read by passport_analyzer (port 8002) / receipt_analyzer
    # (port 8000), the result is shown in the Review window; auto_approve: a clean pass approves by itself.
    # The scheme's own check steps (a state's "review" in the graph) are added to these phases.
    "reviews": {"enabled": True, "phases": copy.deepcopy(DEFAULT_REVIEW_PHASES),
                "passport_check": True, "receipt_check": True, "auto_approve": True},
    # Owner page (apartments and instructions): with a password, it and its API need the header X-Owner-Password
    "owner": {"password": ""},
    # Engineer mode (inbox/engineer.py): the editor, the scheme choice and test chats. The password is set here or in
    # INBOX_ENGINEER_PASSWORD (settings.bat), never through the page.
    "engineer": {"password": ""},
    # The owner's own rules for ALL apartments (deposit, early check-in, pets, ...): told to the AI with every answer
    "my_rules": {"text": ""},
    # Owner's facts told to the AI (they fill {admin_phone} {payment_method} {deposit} {work_hours} in the scheme's
    # instructions and the live data of the same names). payment.default_method: one method for all bookings (a chat can
    # have its own). deposit.tiers: the deposit by nights, sorted; a stay longer than the last tier needs none.
    "admin_phone": "",
    "work_hours": {"from": "08:00", "to": "24:00"},
    "payment": {"default_method": "", "methods": ["Перевод по СБП", "Перевод на карту"]},   # methods: the list in the chat
    # A booking for a later day: until then the bot only answers questions (no passport, payment or codes); on the
    # arrival day at start_time (Moscow) it starts the check-in (ai_trigger auto) or tells the operator
    "arrival": {"wait": True, "start_time": "10:00"},
    "deposit": {"tiers": [{"max_nights": 2, "amount": 3000}]},
    # Messages to the guest on the check-out day: "have you left?" at check_out_time + check_out_after_minutes, then one
    # review request review_after_hours later. Only real chats, only when the AI answers by itself (ai_trigger auto);
    # otherwise the operator is told once.
    "stay_messages": {"enabled": True, "check_out_after_minutes": 5, "review_after_hours": 3,
                      "check_out_text": "Подскажите, пожалуйста, вы уже выехали из квартиры?",
                      "review_text": "Спасибо, что выбрали нас! Будем благодарны за отзыв на Авито."},
    # Guest photos (passports, receipts) are deleted from the disk after this many days (0 = never)
    "photos": {"delete_after_days": 3},
    # Daily copy of the data folder (without photos) into this folder, newest `keep` files are kept
    "backup": {"enabled": True, "folder": "backup", "keep": 14},
}
SECRET_KEYS = {("telegram", "token"), ("whatsapp", "token"), ("webhook", "secret"), ("realty", "token"),
               ("owner", "password"), ("engineer", "password")}
MASK = "********"


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(out.get(k), dict) and isinstance(v, dict):
            out[k] = _merge(out[k], v)
        elif k in out:
            out[k] = v
    return out


def _check_sections(base: dict, changes: dict, where: str = "") -> None:
    """A section of the settings (telegram, owner, avito.cancellation, ...) must be given as an object."""
    for k, v in (changes or {}).items():
        if isinstance(base.get(k), dict):
            if not isinstance(v, dict):
                raise ValueError(f"settings: {where}{k} must be an object")
            _check_sections(base[k], v, f"{where}{k}.")


def _own_phases(new: dict, given: dict) -> None:
    """reviews.phases is the owner's own list (phase id -> steps): given phases replace the defaults, not merge."""
    phases = ((given or {}).get("reviews") or {}).get("phases") if isinstance((given or {}).get("reviews"), dict) else None
    if isinstance(phases, dict):
        new["reviews"]["phases"] = copy.deepcopy(phases)


def _check_reviews(r: dict) -> None:
    if not all(isinstance(r[k], bool) for k in ("enabled", "passport_check", "receipt_check", "auto_approve")):
        raise ValueError("owner review: enabled, passport_check, receipt_check and auto_approve must be true or false")
    if not isinstance(r["phases"], dict) or len(r["phases"]) > 200:
        raise ValueError("owner review: phases must be an object of at most 200 phases")
    for state, steps in r["phases"].items():
        if not (isinstance(state, str) and state and isinstance(steps, dict)
                and all(isinstance(steps.get(k), str) and steps.get(k) for k in ("pass", "fail"))):
            raise ValueError(f"owner review: phase '{state}' needs a pass step and a fail step")
        if steps.get("kind", "passport") not in REVIEW_KINDS:
            raise ValueError(f"owner review: phase '{state}': kind must be passport or receipt")
        steps.setdefault("kind", "passport")


def _hhmm(value, what: str) -> str:
    if not (isinstance(value, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d|24:00", value.strip())):
        raise ValueError(f"{what} must be a time like 08:00 (24:00 = midnight)")
    return value.strip()


def _check_owner_facts(new: dict) -> None:
    """admin_phone, work_hours, payment, deposit tiers and stay_messages."""
    if not isinstance(new["admin_phone"], str) or len(new["admin_phone"]) > 50:
        raise ValueError("the administrator's phone must be text of at most 50 characters")
    new["admin_phone"] = new["admin_phone"].strip()
    w = new["work_hours"]
    w["from"], w["to"] = _hhmm(w["from"], "work hours: from"), _hhmm(w["to"], "work hours: to")
    m = new["payment"]["default_method"]
    if not isinstance(m, str) or len(m) > 500:
        raise ValueError("the payment method must be text of at most 500 characters")
    new["payment"]["default_method"] = m.strip()
    ms = new["payment"]["methods"]
    if not isinstance(ms, list) or len(ms) > 20 or not all(isinstance(x, str) and len(x) <= 500 for x in ms):
        raise ValueError("payment types must be a list of at most 20 texts, each at most 500 characters")
    new["payment"]["methods"] = list(dict.fromkeys(x.strip() for x in ms if x.strip()))
    if not isinstance(new["arrival"]["wait"], bool):
        raise ValueError("arrival: wait must be true or false")
    new["arrival"]["start_time"] = _hhmm(new["arrival"]["start_time"], "arrival: start time")
    tiers = new["deposit"]["tiers"]
    if not isinstance(tiers, list) or len(tiers) > 20:
        raise ValueError("deposit: tiers must be a list of at most 20 tiers")
    last = 0
    for t in tiers:
        if not (isinstance(t, dict) and all(isinstance(t.get(k), int) and not isinstance(t.get(k), bool)
                                            for k in ("max_nights", "amount"))):
            raise ValueError("deposit: each tier needs whole numbers max_nights and amount")
        if not 1 <= t["max_nights"] <= 365 or not 0 <= t["amount"] <= 10 ** 7:
            raise ValueError("deposit: max_nights must be from 1 to 365 and amount from 0 to 10000000")
        if t["max_nights"] <= last:
            raise ValueError("deposit: tiers must go by growing max_nights, without repeats")
        last = t["max_nights"]
    new["deposit"]["tiers"] = [{"max_nights": t["max_nights"], "amount": t["amount"]} for t in tiers]
    s = new["stay_messages"]
    if not isinstance(s["enabled"], bool):
        raise ValueError("stay messages: enabled must be true or false")
    for k, hi in (("check_out_after_minutes", 1440), ("review_after_hours", 72)):
        if not (isinstance(s[k], (int, float)) and not isinstance(s[k], bool) and 0 <= s[k] <= hi):
            raise ValueError(f"stay messages: {k} must be from 0 to {hi}")
    for k in ("check_out_text", "review_text"):
        if not isinstance(s[k], str) or not s[k].strip() or len(s[k]) > 1000:
            raise ValueError(f"stay messages: {k} must be text of 1 to 1000 characters")
        s[k] = s[k].strip()


def _own_tiers(new: dict, given: dict) -> None:
    """deposit.tiers is the owner's own list: a given list replaces the default, it is not merged."""
    tiers = (given.get("deposit") or {}).get("tiers") if isinstance((given or {}).get("deposit"), dict) else None
    if isinstance(tiers, list):
        new["deposit"]["tiers"] = copy.deepcopy(tiers)


class Config:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else ROOT / "config.json"
        self._lock = threading.Lock()
        data = {}
        if self.path.is_file():
            data = json.loads(self.path.read_text(encoding="utf-8") or "{}")
        self._data = _merge(DEFAULTS, data)
        _own_phases(self._data, data)
        _own_tiers(self._data, data)

    def get(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def scheme_dir(self) -> Path:
        d = Path(self.get()["scheme_dir"])
        return d if d.is_absolute() else (ROOT / d).resolve()

    def public(self) -> dict:
        """Settings for the page: secrets are masked."""
        data = self.get()
        for section, key in SECRET_KEYS:
            if data[section][key]:
                data[section][key] = MASK
        return data

    def update(self, changes: dict) -> dict:
        if not isinstance(changes, dict):
            raise ValueError("settings must be an object")
        with self._lock:
            _check_sections(self._data, changes)
            new = _merge(self._data, changes)
            _own_phases(new, changes)
            _own_tiers(new, changes)
            for section, key in SECRET_KEYS:       # a masked secret means "unchanged"
                if new[section][key] == MASK:
                    new[section][key] = self._data[section][key]
            if new["realty"]["url"] != self._data["realty"]["url"] and (changes.get("realty") or {}).get("token") in (None, MASK):
                new["realty"]["token"] = ""         # the saved token is never sent to a new address unless typed again
            if new["ai_mode"] not in ("off", "help", "check"):
                raise ValueError("ai_mode must be off, help or check")
            if new["ai_trigger"] not in ("manual", "auto"):
                raise ValueError("ai_trigger must be manual or auto")
            c = new["avito"]["cancellation"]
            if c["penalty"] not in ("", "none", "first_night", "percent", "prepayment", "full"):
                raise ValueError("cancellation penalty must be none, first_night, percent, prepayment or full")
            if c["free_days"] in ("", None):
                c["free_days"] = None
            elif not (isinstance(c["free_days"], int) and 0 <= c["free_days"] <= 365):
                raise ValueError("free cancellation days must be a whole number from 0 to 365")
            if not (isinstance(c["percent"], (int, float)) and 0 <= c["percent"] <= 100):
                raise ValueError("cancellation percent must be from 0 to 100")
            if not isinstance(new["timers"]["enabled"], bool):
                raise ValueError("timers: enabled must be true or false")
            r = new["realty"]
            r["url"] = str(r["url"] or "").strip()
            if not (isinstance(r["enabled"], bool) and isinstance(r["auto"], bool)):
                raise ValueError("RealtyCalendar: enabled and auto must be true or false")
            if not isinstance(r["token"], str):
                raise ValueError("RealtyCalendar: the token must be text")
            if not r["url"].startswith(("http://", "https://")):
                raise ValueError("the RealtyCalendar service address must start with http:// or https://")
            if not (isinstance(r["max_age_minutes"], (int, float)) and not isinstance(r["max_age_minutes"], bool)
                    and 0 <= r["max_age_minutes"] <= 1440):
                raise ValueError("RealtyCalendar: minutes between checks must be from 0 to 1440")
            if not isinstance(new["owner"]["password"], str) or len(new["owner"]["password"]) > 200:
                raise ValueError("the owner password must be text of at most 200 characters")
            if not isinstance(new["engineer"]["password"], str) or len(new["engineer"]["password"]) > 200:
                raise ValueError("the engineer password must be text of at most 200 characters")
            _check_reviews(new["reviews"])
            _check_owner_facts(new)
            if not isinstance(new["my_rules"]["text"], str) or len(new["my_rules"]["text"]) > 10000:
                raise ValueError("my rules must be text of at most 10000 characters")
            d = new["photos"]["delete_after_days"]
            if not (isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 365):
                raise ValueError("photos: days before deleting must be a whole number from 0 to 365")
            b = new["backup"]
            if not isinstance(b["enabled"], bool):
                raise ValueError("backup: enabled must be true or false")
            if not (isinstance(b["keep"], int) and not isinstance(b["keep"], bool) and 1 <= b["keep"] <= 365):
                raise ValueError("backup: how many copies to keep must be from 1 to 365")
            if not (isinstance(b["folder"], str) and b["folder"].strip() and len(b["folder"]) <= 300):
                raise ValueError("backup: the folder must be a path")
            b["folder"] = b["folder"].strip()
            tmp = self.path.with_name(self.path.name + ".tmp")     # a crash mid-write must not leave a broken file
            tmp.write_text(json.dumps(new, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
            self._data = new                                       # only what is on the disk counts
            return copy.deepcopy(new)
