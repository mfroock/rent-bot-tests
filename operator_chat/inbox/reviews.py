"""Owner review: the owner looks at the guest's passport or payment receipt photo and approves or declines it.

Passport and receipt photos are also read by their checker services (doc_check.py): the result is kept on the review
("check") and a clean pass can approve by itself (reviews.auto_approve). The review phases come from Settings and from
the scheme itself (a state's "review" in the graph). When a chat
enters one of the review phases of the scheme (Settings "reviews.phases": phase -> kind, pass step, fail step), a
review is opened for the owner:

  - the inbox shows the "Review" window with the guest's photo(s) sent since the chat entered the phase (or the last
    photos before it, marked "earlier", when the phase was entered without a photo);
  - Approve takes the phase's pass step, Decline its fail step (the same steps the operator could press by hand);
  - a review that no longer fits (the chat left the phase, was restarted or deleted) disappears by itself.

Every other photo or file a guest sends (and one the automatic check approved by itself) is listed too, as a review of
kind "file", one per chat: it has no step of the scheme, the owner looks and presses Done.

Reviews are kept in the store's meta table, so they survive a restart of the inbox.
"""
from __future__ import annotations

import json
import sys
import threading
import time
import uuid

from . import realty as rc

META_KEY = "owner_reviews"
KINDS = {"passport": "Passport", "receipt": "Receipt"}          # kinds with a step of the scheme
FILE = "file"
KIND_NAMES = {**KINDS, FILE: "Photo / file"}
FILES_MAX = 30                  # shown in one "file" review
NOTE_MAX = 500
PHOTOS_MAX = 6

DEFAULT_PHASES = {
    # passport phases of the zaselenie scheme
    "new_state_43": {"kind": "passport", "pass": "passport_reader_passed", "fail": "passport_reader_failed_blurry"},
    "new_state_57": {"kind": "passport", "pass": "passport_reader_second_passed", "fail": "passport_reader_second_failed"},
    "new_state_2": {"kind": "passport", "pass": "passport_reader_passed_2", "fail": "passport_checker_failed"},
    "new_state_55": {"kind": "passport", "pass": "passport_reader_passed_2", "fail": "passport_reader_failed_blurry_2"},
    "new_state_67": {"kind": "passport", "pass": "passport_reader_second_passed_2", "fail": "passport_reader_second_failed_2"},
    "new_state_50": {"kind": "passport", "pass": "passport_reader_second_passed_3", "fail": "passport_checker_failed"},
    # receipt (чек) phases
    "new_state_20": {"kind": "receipt", "pass": "check_approved", "fail": "check_not_approved"},
    "new_state_53": {"kind": "receipt", "pass": "check_reader_passed", "fail": "check_reading_is_failed"},
    "new_state_69": {"kind": "receipt", "pass": "new_event_77", "fail": "passpart_checker_second_failed"},
    "new_state_72": {"kind": "receipt", "pass": "check_reader_passed", "fail": "check_reader_second_failed"},
}


class OwnerReviews:
    def __init__(self, engine):
        self.engine = engine
        self._lock = threading.RLock()
        self._graph: tuple = (None, {})          # (scheme file, mtime) -> review phases written in the scheme

    # ---------- settings and storage ----------
    def settings(self) -> dict:
        """Review phases = Settings "reviews.phases" plus the check steps written in the scheme (a state's "review":
        {kind, pass, fail}); the scheme wins for a state it marks, so the graph in the editor is the truth."""
        r = self.engine.config.get().get("reviews") or {}
        phases = r.get("phases") if isinstance(r.get("phases"), dict) else DEFAULT_PHASES
        return {"enabled": r.get("enabled", True) is not False, "phases": {**phases, **self.graph_phases()}}

    def graph_phases(self) -> dict:
        try:
            path = self.engine.config.scheme_dir() / (self.engine.config.get()["scheme"] + ".json")
            key = (str(path), path.stat().st_mtime_ns)
        except (OSError, KeyError):
            return {}
        if self._graph[0] != key:
            out = {}
            try:
                scheme = self.engine.load_base_scheme()
            except Exception:  # noqa: BLE001 - a broken scheme is reported elsewhere
                scheme = {}
            for st in scheme.get("states") or []:
                rv = st.get("review")
                if isinstance(rv, dict) and rv.get("kind") in KINDS and rv.get("pass") and rv.get("fail"):
                    out[st["id"]] = {"kind": rv["kind"], "pass": rv["pass"], "fail": rv["fail"]}
            self._graph = (key, out)
        return dict(self._graph[1])

    def _load(self) -> list[dict]:
        try:
            items = json.loads(self.engine.store.meta(META_KEY) or "[]")
        except (TypeError, ValueError):
            return []
        return [r for r in items if isinstance(r, dict) and isinstance(r.get("id"), str) and isinstance(r.get("chat_id"), int)] \
            if isinstance(items, list) else []

    def _save(self, items: list[dict]) -> None:
        self.engine.store.set_meta(META_KEY, json.dumps(items, ensure_ascii=False))

    def _publish(self) -> None:
        try:
            self.engine.bus.publish("reviews", {"count": len(self._load())})
        except Exception as exc:  # noqa: BLE001 - a live update never stops the chat
            print(f"reviews: {exc!r}", file=sys.stderr)

    # ---------- a chat changed its phase ----------
    def entered(self, chat_id: int, state: str, msg_id: int | None = None) -> dict | None:
        """Called on every phase change of a chat: the chat's old review is gone, and a review phase opens a new one."""
        s = self.settings()
        phase = s["phases"].get(state) if s["enabled"] else None
        with self._lock:
            items = [r for r in self._load() if r["chat_id"] != chat_id or r.get("kind") == FILE]
            item = None
            if isinstance(phase, dict) and phase.get("pass") and phase.get("fail"):
                kind = phase.get("kind") if phase.get("kind") in KINDS else "passport"
                item = {"id": uuid.uuid4().hex[:12], "chat_id": chat_id, "phase": state, "kind": kind,
                        "pass": phase["pass"], "fail": phase["fail"], "msg_id": msg_id, "at": time.time()}
                items.append(item)
            self._save(items)
        if item:
            chat = self.engine.store.chat(chat_id) or {}
            self.engine.notify(chat_id, "review", f"{KINDS[item['kind']]} of {chat.get('title') or 'a guest'} "
                                                  "is waiting for your review", mark_chat=False)
        self._publish()
        return item

    def reopen(self, chat_id: int, state: str | None) -> None:
        """A step was refused and the chat stayed in its phase: if that is a review phase with no open review (the
        owner's decision was not taken), open it again."""
        if state and not any(r["chat_id"] == chat_id and r.get("kind") != FILE for r in self._load()):
            self.entered(chat_id, state)

    # ---------- every other photo and file ----------
    def file_arrived(self, chat_id: int, msg_id: int) -> None:
        """A guest's message has a photo or a file: remember it at once (the owner is told by files_ready). A new id
        each time, so that "Done" pressed on the older list never hides a file the owner has not seen."""
        if not self.settings()["enabled"]:
            return
        with self._lock:
            items = self._load()
            old = next((r for r in items if r["chat_id"] == chat_id and r.get("kind") == FILE), None)
            items = [r for r in items if r is not old]
            items.append({"id": uuid.uuid4().hex[:12], "chat_id": chat_id, "kind": FILE,
                          "msg_ids": [*(old or {}).get("msg_ids", []), msg_id], "at": (old or {}).get("at") or time.time(),
                          "info": (old or {}).get("info") or "", "told": False})
            self._save(items)

    def files_ready(self, chat_id: int, notify: bool = True) -> None:
        """The bot has finished with the chat's messages: show the photos and files no passport/receipt review has."""
        try:
            with self._lock:
                items = self._load()
                item = next((r for r in items if r["chat_id"] == chat_id and r.get("kind") == FILE), None)
                if not item or item.get("told") or not self._files(item, items):
                    return
                item["told"] = True
                self._save(items)
            if notify:
                chat = self.engine.store.chat(chat_id) or {}
                self.engine.notify(chat_id, "review", f"{chat.get('title') or 'A guest'} sent a photo or a file: "
                                                      "look at it in the Review window", mark_chat=False)
            self._publish()
        except Exception as exc:  # noqa: BLE001 - never stops the chat
            print(f"reviews: {exc!r}", file=sys.stderr)

    def _files(self, item: dict, items: list[dict]) -> list[dict]:
        """The photos and files of a "file" review, newest first, without those the chat's open passport/receipt review
        shows. Deleted ones are gone."""
        covered = {p["msg"] for r in items if r["chat_id"] == item["chat_id"] and r.get("kind") != FILE and self._current(r)
                   for p in self._photos(r)}
        ids = set(item.get("msg_ids") or []) - covered
        out = [_shown(m) for m in self.engine.store.messages(item["chat_id"], limit=5000)
               if m["id"] in ids and (m["image"] or m.get("file_name"))]
        return list(reversed(out))[:FILES_MAX]

    def _busy(self, chat_id: int) -> bool:
        with self.engine._qlock:
            return chat_id in self.engine._queues

    # ---------- what the owner sees ----------
    def _current(self, item: dict) -> bool:
        """The review still fits: the chat exists, and is in the phase the review was opened for."""
        if not self.engine.store.chat(item["chat_id"]):
            return False
        if item.get("kind") == FILE:
            return True
        session = self.engine.store.session(item["chat_id"]) or {}
        return session.get("state") == item["phase"]

    def _photos(self, item: dict) -> list[dict]:
        guest = [m for m in self.engine.store.messages(item["chat_id"]) if m["sender"] == "client"]
        if item.get("msg_id"):
            since = [m for m in guest if m["id"] >= item["msg_id"]]
        else:
            since = [m for m in guest if m["at"] >= item["at"]]
        photos = [_shown(m) for m in since if _readable(m)]
        if not photos:          # entered without a photo: the last ones before, so the owner can still decide
            photos = [{**_shown(m), "earlier": True} for m in guest if _readable(m)][-3:]
        return list(reversed(photos))[:PHOTOS_MAX]          # newest first

    def _texts(self, item: dict) -> list[str]:
        guest = [m for m in self.engine.store.messages(item["chat_id"]) if m["sender"] == "client" and m["text"].strip()]
        return [m["text"][:300] for m in guest[-3:]]

    def _names(self) -> tuple[dict, dict]:
        try:
            scheme = self.engine.load_base_scheme()
        except Exception:  # noqa: BLE001 - names are only for showing
            return {}, {}
        return ({x["id"]: x.get("name") or x["id"] for x in scheme.get("states") or []},
                {x["id"]: x.get("name") or x["id"] for x in scheme.get("events") or []})

    def list(self) -> list[dict]:
        """Open reviews, oldest first; reviews that no longer fit are dropped."""
        with self._lock:
            items = self._load()
            keep = [r for r in items if self._current(r)]
            if len(keep) != len(items):
                self._save(keep)
        states, events = self._names()
        out = []
        gone = []
        for r in keep:
            if r.get("kind") == FILE:
                view = self._file_view(r, keep)
                if view:
                    out.append(view)
                elif view is None:
                    gone.append(r["id"])
                continue
            chat = self.engine.chat_view(r["chat_id"]) or {}
            out.append({"id": r["id"], "chat_id": r["chat_id"], "chat_title": chat.get("title") or "",
                        "channel": chat.get("channel_name") or chat.get("channel") or "", "mode": chat.get("mode"),
                        "kind": r["kind"], "kind_name": KINDS[r["kind"]], "at": r["at"],
                        "phase": r["phase"], "phase_name": states.get(r["phase"], r["phase"]),
                        "pass": r["pass"], "pass_name": events.get(r["pass"], r["pass"]),
                        "fail": r["fail"], "fail_name": events.get(r["fail"], r["fail"]),
                        "photos": self._photos(r), "texts": self._texts(r), "debt": _debt(chat.get("context")),
                        "check": _shown_check(r.get("check"))})
        if gone:                                    # all their files were deleted from the disk
            with self._lock:
                self._save([r for r in self._load() if r["id"] not in gone])
        return out

    def _file_view(self, r: dict, items: list[dict]) -> dict | None:
        """The "file" review for the window; {} = nothing to show now, None = its files are gone for good."""
        if self._busy(r["chat_id"]):                # the bot is still deciding: it may open a passport/receipt review
            return {}
        files = self._files(r, items)
        if not files:
            return {} if any(x["chat_id"] == r["chat_id"] and x.get("kind") != FILE for x in items) else None
        chat = self.engine.chat_view(r["chat_id"]) or {}
        return {"id": r["id"], "chat_id": r["chat_id"], "chat_title": chat.get("title") or "",
                "channel": chat.get("channel_name") or chat.get("channel") or "", "mode": chat.get("mode"),
                "kind": FILE, "kind_name": KIND_NAMES[FILE], "at": r["at"], "phase": "", "phase_name": "",
                "pass": "", "pass_name": "", "fail": "", "fail_name": "", "photos": files, "texts": self._texts(r),
                "debt": None, "check": None, "info": r.get("info") or ""}

    def set_check(self, review_id: str, check: dict) -> bool:
        """Keep the passport checker's result on the review. False: the review is gone (decided, chat moved on)."""
        with self._lock:
            items = self._load()
            item = next((r for r in items if r["id"] == review_id), None)
            if not item:
                return False
            item["check"] = check
            self._save(items)
        self._publish()
        return True

    def for_chat(self, chat_id: int) -> dict | None:
        for r in self._load():
            if r["chat_id"] == chat_id and r.get("kind") != FILE and self._current(r):
                return {"id": r["id"], "kind": r["kind"], "kind_name": KINDS[r["kind"]]}
        return None

    # ---------- the owner's answer ----------
    def decide(self, review_id: str, approve: bool, note: str = "", by: str = "owner") -> dict:
        """Approve = the phase's pass step, Decline = its fail step. KeyError: no such review; ValueError: it no
        longer fits or the step cannot be taken."""
        note = (note or "").strip()[:NOTE_MAX]
        with self._lock:
            items = self._load()
            item = next((r for r in items if r["id"] == review_id), None)
            if not item:
                raise KeyError(review_id)
            if not self._current(item):
                self._save([r for r in items if r["id"] != review_id])
                self._publish()
                raise ValueError("this review is out of date: the chat has left that phase")
            if item.get("kind") == FILE:                 # nothing to decide: the owner has seen it
                self._save([r for r in items if r["id"] != review_id])
                if note:
                    self.engine.note(item["chat_id"], f"Owner review: photo / file seen — {note}")
                self._publish()
                return {"ok": True, "event": None, "approved": True, "chat_id": item["chat_id"]}
            event = item["pass"] if approve else item["fail"]
            seen = {p["msg"] for p in self._photos(item)}
            word = "approved" if approve else "declined"
            self.engine.fire_event(item["chat_id"], event, by="owner")      # ValueError: not allowed now
            who = "Automatic check" if by == "auto_check" else "Owner review"
            self.engine.note(item["chat_id"], f"{who}: {KINDS[item['kind']].lower()} {word}"
                                              + (f" — {note}" if note else ""))
            left = []
            for r in self._load():                   # read again: fire_event may have changed the list
                if r["id"] == review_id:
                    continue
                if r.get("kind") == FILE and r["chat_id"] == item["chat_id"]:
                    if by == "auto_check":           # nobody has looked at it yet: it stays in the list, with the result
                        r["info"] = f"{KINDS[item['kind']]}: approved by the automatic check"
                    else:
                        r["msg_ids"] = [i for i in r.get("msg_ids") or [] if i not in seen]
                        if not r["msg_ids"]:
                            continue
                left.append(r)
            self._save(left)
        self._publish()
        return {"ok": True, "event": event, "approved": approve, "chat_id": item["chat_id"]}


def _readable(m: dict) -> bool:
    """A photo, or a document (PDF) that may be a scan or a receipt."""
    return bool(m["image"]) or (m.get("file") or "").endswith(".pdf")


def _shown(m: dict) -> dict:
    """A guest's photo or file for the Review window. url '' = it could not be downloaded."""
    return {"msg": m["id"], "url": m["image"] or m.get("file") or "", "at": m["at"], "text": m["text"][:300],
            "earlier": False, "name": "" if m["image"] else (m.get("file_name") or "file")}


def _shown_check(check) -> dict | None:
    """The passport check for the Review window: status, words, and the fields read (the owner compares them)."""
    if not isinstance(check, dict):
        return None
    result = check.get("result") if isinstance(check.get("result"), dict) else {}
    return {"status": check.get("status"), "ok": bool(check.get("ok")), "text": check.get("text") or "",
            "photo": check.get("photo"), "data": result.get("data") if isinstance(result.get("data"), dict) else None,
            "warnings": result.get("warnings") or [], "seconds": result.get("processing_time_sec")}


def _debt(context) -> str | None:
    """The RealtyCalendar debt of the chat's own booking, in words (shown next to a receipt), or None."""
    try:
        res = rc.for_guest(context if isinstance(context, dict) else None)
    except Exception:  # noqa: BLE001 - only for showing
        return None
    text = (res or {}).get("debt_text")
    return str(text) if text not in (None, "") else None
