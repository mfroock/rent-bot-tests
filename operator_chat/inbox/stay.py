"""Messages around the check-out (Settings -> stay_messages), run by Engine.housekeeping every few seconds:

  1. on the check-out day at check_out_time + check_out_after_minutes: "have you left the apartment?";
  2. review_after_hours later: one polite request for a review on Avito.

The check-out date is the chat's own Avito booking (context["booking"]["check_out"], only a strongly matched one that
is not canceled/pending/unpaid). Only a chat with no Avito booking at all may use RealtyCalendar's answer, and only
the operator's own lookup for this chat. No date = nothing happens. The time is the Settings check-out time, Moscow
time. Each message is sent at most once per chat and check-out date (store meta "stay:<chat>:<date>:<kind>"). Only real chats. The bot sends it only when it
answers by itself (ai_mode not off, ai_trigger auto, the chat not taken over); otherwise the operator is notified once.
A check-out message more than 2 hours late and a review request more than 24 hours late are dropped, not sent.
"""
from __future__ import annotations

import datetime as dt
import sys
import time
from datetime import timedelta, timezone

from . import avito as av
from . import realty as rc

KINDS = ("checkout", "review")
MOSCOW = timezone(timedelta(hours=3))
TOO_LATE_SECONDS = {"checkout": 2 * 3600, "review": 24 * 3600}
NOT_BOOKED = ("canceled", "cancelled", "pending", "unpaid")


def _date(value) -> dt.date | None:
    text = str(value or "").strip()[:10]
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def check_out_of(context: dict | None) -> dt.date | None:
    """The check-out date of this chat's booking, None when it is unknown or not sure."""
    ctx = context or {}
    b = ctx.get("booking")
    if b:                                  # an Avito booking decides: no other source is tried
        if av.guessed(ctx) or not av.strong_match(ctx.get("matched_by")) \
                or str(b.get("status") or "").lower() in NOT_BOOKED:
            return None
        return _date(b.get("check_out"))
    r = ctx.get("realty") or {}            # no Avito booking: the operator's own lookup for this chat
    q, res = r.get("query") or {}, r.get("result") or {}
    if not (q.get("address") and q.get("date") and _date(q["date"]) and _date(q["date"]) == _date(res.get("check_in"))):
        return None
    return _date(res.get("check_out"))


def _clock(text: str, default: str) -> dt.time:
    for t in (text, default):
        try:
            h, m = str(t).split(":")
            return dt.time(int(h) % 24, int(m))
        except (ValueError, TypeError):
            pass
    return dt.time(11, 0)


class StayMessages:
    def __init__(self, engine):
        self.engine = engine

    def _key(self, chat_id: int, day: dt.date, kind: str) -> str:
        return f"stay:{chat_id}:{day.isoformat()}:{kind}"

    def due_times(self, chat: dict, cfg: dict) -> tuple | None:
        """(check-out date, {"checkout": epoch, "review": epoch}) for this chat, None without a check-out date."""
        day = check_out_of(chat.get("context"))
        if not day:
            return None
        s = cfg["stay_messages"]
        moment = dt.datetime.combine(day, _clock(cfg["avito"].get("check_out_time"), "11:00"), tzinfo=MOSCOW)
        first = moment.timestamp() + s["check_out_after_minutes"] * 60
        return day, {"checkout": first, "review": first + s["review_after_hours"] * 3600}

    def run(self, now: float | None = None) -> int:
        """Send or announce what is due. Returns how many messages were handled."""
        eng = self.engine
        cfg = eng.config.get()
        if not cfg["stay_messages"]["enabled"]:
            return 0
        now = time.time() if now is None else now
        done = 0
        for chat in eng.store.chats():
            if chat["external_id"].startswith("test:") or not chat.get("context"):
                continue
            try:
                done += self._chat(chat, cfg, now)
            except Exception as exc:  # noqa: BLE001 - one chat must not stop the others
                print(f"stay messages: chat {chat['id']}: {exc!r}", file=sys.stderr)
        return done

    def _chat(self, chat: dict, cfg: dict, now: float) -> int:
        eng, store = self.engine, self.engine.store
        found = self.due_times(chat, cfg)
        if not found:
            return 0
        day, due = found
        sent_at = store.meta(self._key(chat["id"], day, "checkout"))
        for kind in KINDS:
            key = self._key(chat["id"], day, kind)
            if store.meta(key) or now < due[kind]:
                continue
            if kind == "review":                      # only after the first message was handled, and later than it
                if not sent_at:
                    return 0
                try:
                    if now < float(sent_at) + cfg["stay_messages"]["review_after_hours"] * 3600:
                        return 0
                except ValueError:
                    pass
            text = cfg["stay_messages"]["check_out_text" if kind == "checkout" else "review_text"]
            if now - due[kind] > TOO_LATE_SECONDS[kind]:
                store.set_meta(key, str(now))         # too late (the inbox was off): skipped for good
                continue
            store.set_meta(key, str(now))             # first: a failure below must never repeat the message
            if cfg["ai_trigger"] == "auto" and cfg["ai_mode"] != "off" and chat["mode"] == "ai":
                fresh = store.chat(chat["id"])
                if eng.approve():                     # "show me first": it waits as a draft
                    eng.add_draft(fresh, "bot", [text])
                else:
                    eng.deliver(fresh, "bot", text)
                    eng._remember(chat["id"], "assistant", text)
            else:
                what = "the guest has probably left: ask them" if kind == "checkout" else "ask the guest for a review"
                eng.notify(chat["id"], "help", f"{chat['title']}: check-out day, {what}: \"{text}\"")
            return 1                                  # one message per chat per pass
        return 0
