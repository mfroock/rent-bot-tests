"""Before the arrival day the bot only answers questions; on that day it starts the check-in (Settings -> arrival).

waiting(): the chat's booking starts on a later day (Moscow time) and the check-in has not been started. Then the turn
runs on limit()ed copy of the scheme: questions are answered, nothing moves towards passport, payment or codes, and the
AI gets the apartment without codes, intercom, flat number and Wi-Fi. A chat the operator started early goes on as
usual, but «я на месте» before the day goes to the administrator, never to the codes.

run(): on the arrival day from arrival.start_time on, takes the scheme's step START once per chat and date when the bot
answers by itself (ai_mode not off, ai_trigger auto); otherwise the operator is told once. Real chats only. No sure
arrival date = nothing here happens and the chat works as before.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

from . import avito as av
from .stay import MOSCOW, NOT_BOOKED, _clock, _date

START = "arrival_day"
ANSWERS = Path(__file__).with_name("main_answers.json")
OPTIONAL = ("payment_line",)           # may be empty without dropping the answer
# the scheme's phases before the check-in starts
BEFORE = ("created", "free_time", "new_state_37", "based_questions", "new_state_38", "new_state_54", "v4_free_admin")
# guest steps that still work while the bot waits: the booking itself, a cancellation, questions for the administrator
KEEP = ("booking_ready", "guest_declined", "non_basic")
QUESTIONS = ("basic", "ask_based_question")
PRIVATE = ("intercom", "flat_number", "checkin", "wifi", "codes", "after_notes")


def today(now: float | None = None) -> dt.date:
    return dt.datetime.fromtimestamp(time.time() if now is None else now, MOSCOW).date()


def check_in_of(context: dict | None) -> dt.date | None:
    """The arrival date of this chat's own booking, None when it is unknown, not sure or the booking is canceled."""
    ctx = context or {}
    b = ctx.get("booking")
    if b:
        if str(b.get("status") or "").lower() in ("canceled", "cancelled"):
            return None
        if not ctx.get("test") and (av.guessed(ctx) or not av.strong_match(ctx.get("matched_by"))):
            return None
        return _date(b.get("check_in"))
    r = ctx.get("realty") or {}                     # no Avito booking: the operator's own lookup for this chat
    q, res = r.get("query") or {}, r.get("result") or {}
    day = _date(res.get("check_in"))
    return day if q.get("address") and day and _date(q.get("date")) == day else None


def early(cfg: dict, context: dict | None, now: float | None = None) -> dt.date | None:
    """The arrival date when it is still ahead (and Settings -> arrival.wait is on), else None."""
    day = check_in_of(context) if (cfg.get("arrival") or {}).get("wait") else None
    return day if day and day > today(now) else None


def not_started(session: dict | None) -> bool:
    return (session or {}).get("state", BEFORE[0]) in BEFORE


def main_answer(message: str | None, values: dict) -> str:
    """The ready answer(s) of main_answers.json to the guest's question, '' when none fits or a value is unknown."""
    text = " ".join((message or "").split())
    if not text:
        return ""
    try:
        data = json.loads(ANSWERS.read_text(encoding="utf-8"))
        if re.search(data["not_for"], text, re.I):
            return ""                               # a cancellation or a complaint: the scheme handles it
        found = [a for a in data["answers"] if re.search(a["match"], text, re.I)]
        said, reasons = [], []
        for a in found:
            need = [k for k in re.findall(r"\{(\w+)\}", a["say"]) if k not in OPTIONAL]
            if any(not str(values.get(k) or "").strip() for k in need):
                return ""                           # a part is unknown: the owner answers, not half of it
            said.append(re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1)) or ""), a["say"]).strip())
            if a.get("admin"):
                reasons.append(a["admin"])
    except (OSError, ValueError, KeyError, TypeError, re.error) as exc:
        print(f"main answers: {exc!r}", file=sys.stderr)
        return ""
    return (f"[ADMIN: {', '.join(reasons)}] " if reasons else "") + " ".join(said)


def limit(scheme: dict, day: dt.date, started: bool, answer: str = "") -> dict:
    """A copy of the scheme for a turn before the arrival day. answer: the ready answer to this very message."""
    scheme = copy.copy(scheme)
    when = day.strftime("%d.%m")
    customer = {e["id"] for e in scheme.get("events") or [] if (e.get("source") or "customer") == "customer"}
    out, held = [], []                  # held: the real arrows wait under system events, which a guest cannot cause
    for t in scheme.get("transitions") or []:
        real = t
        if t["event"] not in customer:
            pass                                                        # steps of the operator, the bot and timers
        elif (t.get("set_facts") or {}).get("arrival_confirmed") is True:
            t = {"id": t["id"], "from": t["from"], "event": t["event"], "to": t["from"], "guard": t.get("guard"),
                 "say": f"[ADMIN: гость пишет, что он на месте, но заезд {when}] Передали ваше сообщение администратору, "
                        "он скоро ответит."}
        elif not started and t["from"] in BEFORE and t["to"] != t["from"] and t["event"] not in KEEP:
            t = {"id": t["id"], "from": t["from"], "event": t["event"], "to": t["from"], "guard": t.get("guard"),
                 "quiet": t["event"] not in QUESTIONS}                  # a question is answered, the rest just waits
        if t is not real:
            if not t["guard"]:
                del t["guard"]
            held.append({**real, "id": f"held_{real['id']}", "event": f"held_{real['id']}"})
        out.append(t)
    scheme["transitions"] = out + held
    scheme["events"] = (scheme.get("events") or []) + [{"id": t["event"], "name": t["event"], "source": "system"} for t in held]
    if answer and not started:                      # only this step can match the message now
        scheme["events"] = [{k: v for k, v in e.items() if k != "match"} for e in scheme["events"]] + [{"id": "main_answer", "name": "Ответ на вопрос до дня заезда",
                                                "source": "customer", "match": ["re:(?s)^.+$"]}]
        scheme["transitions"] = scheme["transitions"] + [
            {"id": f"main_answer_{s}", "from": s, "event": "main_answer", "to": s, "say": answer}
            for s in BEFORE if any(x["id"] == s for x in scheme["states"])]
    if not started:
        scheme["fallback_message"] = ""                                 # not understood: the owner is told instead
        scheme["ai_instructions"] = (scheme.get("ai_instructions") or "") + (
            f"\n\n=== ГЛАВНОЕ СЕЙЧАС: заезд гостя {when}, этот день ещё не наступил ===\n"
            "Только отвечай на вопросы гостя о квартире и проживании, коротко. Не начинай заселение: не проси паспорт, "
            "оплату, чек и время приезда. Не сообщай код от двери и ключницы, код домофона, номер квартиры, пароль "
            "Wi-Fi и инструкцию по заселению; если гость о них спросит, скажи, что пришлёшь их в день заезда. "
            "Это важнее всех правил выше.")
    return scheme


def public_apartment(apartment: dict | None) -> dict | None:
    """The apartment without anything that opens a door."""
    return {**apartment, **{k: "" for k in PRIVATE}} if apartment else apartment


def leaks(apartment: dict | None, messages: list[str]) -> bool:
    """A reply contains the apartment's codes, intercom or Wi-Fi."""
    said = [" ".join(m.split()).lower() for m in messages]
    for k in ("codes", "wifi", "intercom", "checkin"):
        secret = " ".join(str((apartment or {}).get(k) or "").split()).lower()
        if len(secret) >= 3 and any(secret in m for m in said):
            return True
    return False


class ArrivalStart:
    def __init__(self, engine):
        self.engine = engine

    def run(self, now: float | None = None) -> int:
        eng, cfg = self.engine, self.engine.config.get()
        now = time.time() if now is None else now
        if not cfg["arrival"]["wait"]:
            return 0
        moment = dt.datetime.combine(today(now), _clock(cfg["arrival"]["start_time"], "10:00"), tzinfo=MOSCOW)
        if now < moment.timestamp():
            return 0
        done = 0
        for chat in eng.store.chats():
            if chat["external_id"].startswith("test:") or chat["mode"] != "ai" or not chat.get("context"):
                continue
            try:
                done += self._chat(chat, cfg, today(now), now)
            except Exception as exc:  # noqa: BLE001 - one chat must not stop the others
                print(f"arrival day: chat {chat['id']}: {exc!r}", file=sys.stderr)
        return done

    def _chat(self, chat: dict, cfg: dict, day: dt.date, now: float) -> int:
        eng = self.engine
        status = str(((chat["context"] or {}).get("booking") or {}).get("status") or "").lower()
        if check_in_of(chat["context"]) != day or status in NOT_BOOKED or not not_started(eng.store.session(chat["id"])):
            return 0
        key = f"arrival:{chat['id']}:{day.isoformat()}"
        if eng.store.meta(key):
            return 0
        eng.store.set_meta(key, str(now))            # first: a failure below must never repeat the message
        if cfg["ai_trigger"] == "auto" and cfg["ai_mode"] != "off" and any(
                s["event"] == START for s in eng.steps(chat["id"])["steps"]):
            eng.fire_event(chat["id"], START, by="timer")
        else:
            eng.notify(chat["id"], "help", f"{chat['title']}: arrival day today. Start the check-in with the step "
                                           "«Начать заселение» in the chat, or write to the guest yourself")
        return 1
