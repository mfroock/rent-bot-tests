"""The brain of the inbox: guest message -> scheme bot + Qwen -> reply, or a call for the manager.

Each chat is in one of two modes:
  ai        the scheme's bot answers, with Qwen helping as in the editor's chat (settings: ai_mode).
            Settings "ai_trigger": manual (default) = it answers only when the operator presses "AI reply"
            (invoke_ai), taking every guest message it has not seen yet; auto = it answers each message by itself.
  manager   the AI is silent; the manager writes. "Return to AI" gives the chat back; the scenario continues
            from where it was, and the AI sees what the manager wrote.

The AI asks for the manager (toast + bell, the chat is marked "needs manager") when:
  - Qwen starts its reply with [ADMIN: reason]  (it is told to, in the owner's instructions)
  - the bot did not understand and sent nothing, or only its fallback message
  - Qwen's answer was not usable, or Qwen/Ollama is not reachable
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import re
import sys
import threading
import time
import uuid
from pathlib import Path

from . import apartments as apt_mod
from . import owner_facts
from . import stay as stay_mod
from . import arrival as arrival_mod
from . import avito as av
from . import realty as rc
from . import backup as backup_mod
from . import photos as photos_mod
from . import doc_check as doc_check_mod
from . import reviews as reviews_mod
from .connectors import CHANNELS, SendError, data_url, send

STUDIO = Path(__file__).resolve().parents[2] / "rent_workflow_studio"
if str(STUDIO) not in sys.path:
    sys.path.insert(0, str(STUDIO))

from workflow_builder import chat as wf_chat           # noqa: E402
from workflow_builder import live as wf_live           # noqa: E402
from workflow_builder.llm import LLMError              # noqa: E402
from workflow_builder.runtime import WorkflowError     # noqa: E402
from workflow_builder.store import SchemeError, load_scheme  # noqa: E402
from workflow_builder.stages import is_valid_stage, stage_info  # noqa: E402

ADMIN_INSTRUCTION = (
    "Call the manager when you cannot answer properly: the question is outside the scenario, the guest is upset or "
    "complains, something looks wrong, or a person must decide. Then start your message with [ADMIN: short reason "
    "for the manager] and after it write a short polite message to the guest that the manager will answer soon. "
    "The guest never sees the [ADMIN: ...] part."
)
ADMIN_RE = re.compile(r"\[\s*ADMIN\s*:?\s*([^\]]*)\]", re.IGNORECASE)
ARRIVED = "arrival_confirmed"              # the scheme's fact: the guest wrote «я на месте»


def _document(msg: dict) -> str | None:
    """The name of a downloaded PDF of this message: the bot treats it like a photo (a receipt, a scan)."""
    return msg["file_name"] if (msg.get("file") or "").endswith(".pdf") else None


def _unreadable(msg: dict) -> str | None:
    """What the bot is told about any other file sent without words."""
    return f"[file: {msg['file_name']}]" if msg.get("file_name") and not _document(msg) else None


def has_arrival(scheme: dict) -> bool:
    return any(g.get("id") == ARRIVED for g in scheme.get("guards") or [])


IMAGE_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


def split_admin(text: str) -> tuple[str, str | None]:
    """'[ADMIN: refund question] A manager will answer.' -> ('A manager will answer.', 'refund question')"""
    m = ADMIN_RE.search(text or "")
    if not m:
        return text, None
    reason = m.group(1).strip() or "the AI asks for help"
    return (text[:m.start()] + text[m.end():]).strip(), reason


MAX_MESSAGE = 1000                         # Avito cuts a longer text


def join_messages(messages: list[str], limit: int = MAX_MESSAGE) -> list[str]:
    """The texts of one turn as ONE message for the guest; a new message starts only when the limit is passed."""
    out: list[str] = []
    for m in messages:
        if out:
            joined = out[-1] + ("\n\n" if "\n" in out[-1] or "\n" in m else " ") + m
            if len(joined) <= limit:
                out[-1] = joined
                continue
        out.append(m)
    return out


def live_data(scheme: dict, now: dt.datetime | None = None) -> dict:
    """Defaults of the scheme's variables, with the clock-based ones (hour, weekday, ...) set to now."""
    now = now or dt.datetime.now()
    auto = {"hour": now.hour, "minute": now.minute, "day": now.day, "month": now.month,
            "weekday": wf_live.WEEKDAYS[now.weekday()]}
    data = wf_live.default_data(scheme)
    for v in wf_live.variables(scheme):
        if v.get("auto") in auto:
            data[v["id"]] = auto[v["auto"]]
    return data


class Engine:
    def __init__(self, store, bus, config, media_dir: Path, client=None, vision_client=None, sender=send, avito=None,
                 realty_factory=None, apartments=None):
        self.store, self.bus, self.config = store, bus, config
        # the owner's apartments and instructions (Owner page); by default next to the photos' folder (data/)
        self.apartments = apartments if apartments is not None else apt_mod.Apartments(Path(media_dir).parent)
        # makes the RealtyCalendar client from the settings; tests give a fake one
        self.realty_factory = realty_factory or (lambda cfg: rc.RealtyClient(cfg.get("url"), cfg.get("token")))
        self.realty_auto_timeout = 30      # before an AI answer, wait at most this long for the debt
        self._ctx_lock = threading.RLock()  # the context is read, changed and written by Avito and the debt lookup
        self.media_dir = Path(media_dir)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.client, self.vision_client = client, vision_client
        self.sender = sender
        self.avito = avito                 # AvitoClient when .env has the Avito keys
        self._queues: dict[int, list] = {}
        self._qlock = threading.Lock()
        self._index_cache = None           # (scheme file, mtime) -> state names, stages, timers: see _scheme_index
        self.typing: set[int] = set()
        self.reviews = reviews_mod.OwnerReviews(self)     # passport / receipt photos the owner approves or declines
        self.photos = photos_mod.GuestPhotos(self)         # guest photos are deleted after a few days
        self.doc_check = doc_check_mod.DocChecker(self)   # passport / receipt photos -> their checker services
        self.backups = backup_mod.Backups(self, self.media_dir.parent)   # daily copy of the data folder
        self.arrival = arrival_mod.ArrivalStart(self)      # a booking for a later day: starts the check-in on that day
        self.stay = stay_mod.StayMessages(self)            # "have you left?" and the review request on check-out day

    # ---------- helpers ----------
    def scheme(self, context: dict | None = None, passport: bool = False, public: bool = False) -> dict:
        """The scheme with the owner's instructions, the call-the-manager rule and this chat's booking details.
        passport: the passport is accepted AND the guest is on site (secrets_allowed): the apartment's "after passport"
        instructions (check-in, Wi-Fi, codes) are told to the AI only then."""
        cfg = self.config.get()
        path = self.config.scheme_dir() / (cfg["scheme"] + ".json")
        scheme = load_scheme(path)
        if has_arrival(scheme):                # older schemes do not mark them: never in the AI's "known data" too early
            for v in scheme.get("variables") or []:
                if v.get("id") in apt_mod.AFTER_FIELDS:
                    v.setdefault("private_until", ARRIVED)
        extra = [ADMIN_INSTRUCTION, self.my_rules_text(), av.context_text(context), rc.context_text(context),
                 self.apartment_text(context, passport, public)]
        text = "\n".join(x for x in [(scheme.get("ai_instructions") or "").strip(), *extra] if x)
        scheme["ai_instructions"] = owner_facts.fill(text, owner_facts.values(cfg, context, av.scheme_data(context)))
        return scheme

    def my_rules_text(self) -> str:
        """Settings -> My rules: the owner's rules for all apartments, for the AI."""
        text = str((self.config.get().get("my_rules") or {}).get("text") or "").strip()
        return ("=== ПРАВИЛА ВЛАДЕЛЬЦА ДЛЯ ВСЕХ КВАРТИР (отвечай гостям строго по ним; чего здесь нет — не обещай, "
                "а позови администратора) ===\n" + text + "\n=== КОНЕЦ ПРАВИЛ ВЛАДЕЛЬЦА. Сценарий важнее: коды, адрес и "
                "инструкции — только когда сценарий разрешает, скидок нет. ===") if text else ""

    def housekeeping(self, now: float | None = None) -> None:
        """Called by the timer thread: delete old guest photos, make the daily backup. Errors never stop it."""
        for name, job in (("photos", lambda: self.photos.cleanup(now)), ("backup", lambda: self.backups.daily(now)),
                          ("stay messages", lambda: self.stay.run(now)),
                          ("arrival day", lambda: self.arrival.run(now))):
            try:
                job()
            except Exception as exc:  # noqa: BLE001
                print(f"{name}: {exc!r}", file=sys.stderr)

    def load_base_scheme(self) -> dict:
        """The scheme file as it is (no instructions added)."""
        return load_scheme(self.config.scheme_dir() / (self.config.get()["scheme"] + ".json"))

    def _main_values(self, context: dict | None) -> dict:
        """What the ready answers before the arrival day may tell (never codes)."""
        cfg = self.config.get()
        facts = owner_facts.values(cfg, context, av.scheme_data(context))
        return {"check_in_time": cfg["avito"].get("check_in_time"), "check_out_time": cfg["avito"].get("check_out_time"),
                "address": str((self.apartment_of(context) or {}).get("address") or "").rstrip(" ."),
                "deposit_line": owner_facts.deposit_line(cfg, owner_facts.nights_of(context, av.scheme_data(context))),
                "payment_line": owner_facts.payment_line(facts["payment_method"])}

    def turn_data(self, scheme: dict, context: dict | None, passport: bool = False, public: bool = False) -> dict:
        """Live data for this turn: clock values, then what the booking tells (nights, arrival weekday, guests),
        and the chat's apartment (check-in, Wi-Fi, codes only once the passport is accepted)."""
        data = live_data(scheme)
        ids = {v["id"] for v in wf_live.variables(scheme)}
        avito_data, realty_data = av.scheme_data(context), rc.scheme_data(context)
        known = {**avito_data, **realty_data}
        if "free_cancel" in avito_data and "free_cancel" in realty_data:     # both know: the stricter one counts
            known["free_cancel"] = min(avito_data["free_cancel"], realty_data["free_cancel"])
        known.update(owner_facts.values(self.config.get(), context, avito_data))
        known["deposit_line"] = owner_facts.deposit_line(self.config.get(), owner_facts.nights_of(context, avito_data))
        known["address_line"] = ""                      # no apartment: empty, so the owner is told (_empty_fields)
        known["payment_line"] = owner_facts.payment_line(known["payment_method"])
        apt = self.apartment_of(context)
        known.update(apt_mod.live_values(arrival_mod.public_apartment(apt) if public else apt, passport))
        if public:
            known.update({k: "" for k in arrival_mod.PRIVATE})
        data.update({k: v for k, v in known.items() if k in ids})
        # a test chat's own settings (Test message window) win over the clock and the booking
        data.update({k: v for k, v in (((context or {}).get("test") or {}).get("data") or {}).items() if k in ids})
        return data

    # ---------- the owner's apartments ----------
    def apartment_of(self, context: dict | None) -> dict | None:
        try:
            return self.apartments.match(context)[0]
        except Exception as exc:  # noqa: BLE001 - a broken apartments file never stops the chat
            print(f"apartments: {exc!r}", file=sys.stderr)
            return None

    def passport_accepted(self, session: dict | None, event: str | None = None) -> bool:
        """True when the chat's session has the fact passport_present, or the step taken now (event) sets it, so the
        bot's texts of that step can already say {wifi} or {codes}."""
        return self._fact(session, event, "passport_present")

    def secrets_allowed(self, session: dict | None, event: str | None = None) -> bool:
        """The AI may know the codes, Wi-Fi and check-in instructions: the passport is accepted and the guest is on
        site (a scheme without the fact arrival_confirmed: the passport is enough)."""
        if not self.passport_accepted(session, event):
            return False
        try:
            if not has_arrival(self.load_base_scheme()):
                return True
        except (SchemeError, OSError, ValueError):
            return False
        return self._fact(session, event, ARRIVED)

    def _fact(self, session: dict | None, event: str | None, fact: str) -> bool:
        """The session has the fact, or the step taken now (event) sets it."""
        if ((session or {}).get("facts") or {}).get(fact) is True:
            return True
        if not event:
            return False
        try:
            scheme = load_scheme(self.config.scheme_dir() / (self.config.get()["scheme"] + ".json"))
        except (SchemeError, OSError, ValueError):
            return False
        state = (session or {}).get("state") or scheme.get("initial_state")
        facts = (session or {}).get("facts") or dict(scheme.get("initial_facts") or {})
        return any(t.get("from") == state and t.get("event") == event
                   and (not t.get("guard") or facts.get(t["guard"]) is True)     # only an arrow that can be taken now
                   and (t.get("set_facts") or {}).get(fact) is True for t in scheme.get("transitions") or [])

    def apartment_text(self, context: dict | None, passport: bool = False, public: bool = False) -> str:
        """The owner's general instructions and this chat's apartment, for Qwen (never the private notes).
        public: before the arrival day, without codes, intercom, flat number and Wi-Fi."""
        try:
            apt = self.apartment_of(context)
            return apt_mod.prompt_text(arrival_mod.public_apartment(apt) if public else apt, self.apartments.general(),
                                       self.apartments.general_after(), passport)
        except Exception as exc:  # noqa: BLE001
            print(f"apartments: {exc!r}", file=sys.stderr)
            return ""

    def set_apartment(self, chat_id: int, apartment_id: str | None) -> dict:
        """The operator chooses the chat's apartment; None = found automatically again (by the listing)."""
        if apartment_id is not None:
            if not isinstance(apartment_id, str) or not self.apartments.find(apartment_id):
                raise ValueError("no such apartment")
        with self._ctx_lock:
            chat = self.store.chat(chat_id)
            if not chat:
                raise KeyError(chat_id)
            context = dict(chat.get("context") or {})
            if apartment_id is None:
                context.pop("apartment_id", None)
            else:
                context["apartment_id"] = apartment_id
            self.store.set_context(chat_id, context or None)
        view = self.chat_view(chat_id)
        self.bus.publish("chat", {"chat": view})
        return view

    def set_payment_method(self, chat_id: int, method: str | None) -> dict:
        """The operator sets this chat's payment method in advance (text); None or "" = the default of the settings."""
        if method is not None and not isinstance(method, str):
            raise ValueError("the payment method must be text")
        method = (method or "").strip()
        if len(method) > 500:
            raise ValueError("the payment method must be at most 500 characters")
        with self._ctx_lock:
            chat = self.store.chat(chat_id)
            if not chat:
                raise KeyError(chat_id)
            context = dict(chat.get("context") or {})
            if method:
                context["payment_method"] = method
            else:
                context.pop("payment_method", None)
            self.store.set_context(chat_id, context or None)
        view = self.chat_view(chat_id)
        self.bus.publish("chat", {"chat": view})
        return view

    def chats_per_apartment(self) -> dict:
        """{apartment id: {"chats": n, "test": n, "last_at": time of the newest message}} for the owner's list."""
        out: dict = {}
        for c in self.store.chats():
            apt = self.apartment_of(c.get("context"))
            if not apt:
                continue
            row = out.setdefault(apt["id"], {"chats": 0, "test": 0, "last_at": 0})
            row["test" if c.get("username") == "test chat" else "chats"] += 1
            row["last_at"] = max(row["last_at"], c.get("last_at") or 0)
        return out

    # ---------- test chats: booking, apartment, time and other live data chosen by hand ----------
    def test_options(self) -> dict:
        """What the Test message window can set: the apartments and every live data field of the scheme."""
        try:
            scheme = load_scheme(self.config.scheme_dir() / (self.config.get()["scheme"] + ".json"))
        except (SchemeError, OSError, ValueError) as exc:
            return {"variables": [], "apartments": [], "error": f"the scheme cannot be loaded: {exc}"}
        try:
            apts = [{"id": a["id"], "name": a["name"], "address": a.get("address") or "", "active": a["active"]}
                    for a in self.apartments.all()]
        except Exception as exc:  # noqa: BLE001 - a broken apartments file still lets you test
            apts = []
            print(f"apartments: {exc!r}", file=sys.stderr)
        variables = []
        for v in wf_live.variables(scheme):
            variables.append({"id": v["id"], "name": v.get("name") or v["id"], "type": v.get("type") or "text",
                              "auto": v.get("auto") or "", "description": v.get("description") or "",
                              "min": v.get("min"), "max": v.get("max"), "default": wf_live.default_value(v),
                              "options": [{"value": o, "label": wf_live.option_label(v, o)} for o in wf_live.option_values(v)]})
        return {"variables": variables, "apartments": apts}

    def set_test_settings(self, chat_id: int, settings: dict) -> dict:
        """Save a test chat's settings (see check_test_settings). Returns them as saved."""
        s = self.check_test_settings(settings)
        apt, check_in, nights, guests = s["apartment_id"], s["check_in"], s["nights"], s["guests"]
        with self._ctx_lock:
            chat = self.store.chat(chat_id)
            if not chat:
                raise KeyError(chat_id)
            context = dict(chat.get("context") or {})
            if apt:
                context["apartment_id"] = apt
            else:
                context.pop("apartment_id", None)
            if check_in or nights or guests:
                booking = {"status_text": "тестовая бронь"}
                if check_in:
                    booking["check_in"] = check_in
                    if nights:
                        booking["check_out"] = (dt.date.fromisoformat(check_in) + dt.timedelta(days=nights)).isoformat()
                if nights:
                    booking["nights"] = nights
                if guests:
                    booking["guests"] = guests
                context["booking"] = booking               # the AI hears it like an Avito booking
            else:
                context.pop("booking", None)
            context["test"] = s
            self.store.set_context(chat_id, context)
        self.bus.publish("chat", {"chat": self.chat_view(chat_id)})
        return s

    def check_test_settings(self, settings: dict) -> dict:
        """Check a test chat's settings: {"apartment_id"?, "check_in"? (YYYY-MM-DD), "nights"?, "guests"?,
        "data"?: {variable id: value}}. An empty value means "the real one" (clock, booking, automatic apartment).
        Raises ValueError with a message for the operator."""
        if not isinstance(settings, dict):
            raise ValueError("'settings' must be an object")
        opts = {v["id"]: v for v in self.test_options()["variables"]}
        apt = settings.get("apartment_id") or None
        if apt is not None and (not isinstance(apt, str) or not self.apartments.find(apt)):
            raise ValueError("no such apartment")

        def number(key, lo, hi):
            val = settings.get(key)
            if val in (None, ""):
                return None
            try:
                n = int(val)
            except (TypeError, ValueError):
                raise ValueError(f"'{key}' must be a whole number") from None
            if not lo <= n <= hi:
                raise ValueError(f"'{key}' must be from {lo} to {hi}")
            return n
        nights, guests = number("nights", 1, 365), number("guests", 1, 50)
        check_in = settings.get("check_in") or None
        if check_in is not None:
            try:
                check_in = dt.date.fromisoformat(str(check_in)).isoformat()
            except ValueError:
                raise ValueError("'check_in' must be a date like 2026-11-30") from None
        data = {}
        for key, val in (settings.get("data") or {}).items():
            v = opts.get(key)
            if v is None or val in (None, ""):
                continue                                   # unknown to the scheme, or "the real value"
            if v["type"] == "number":
                try:
                    val = float(val)
                except (TypeError, ValueError):
                    raise ValueError(f"'{v['name']}' must be a number") from None
                val = int(val) if val.is_integer() else val
                if (v["min"] is not None and val < v["min"]) or (v["max"] is not None and val > v["max"]):
                    raise ValueError(f"'{v['name']}' must be from {v['min']} to {v['max']}")
            elif v["type"] == "bool":
                val = val is True or str(val).lower() in ("1", "true", "yes", "да")
            elif v["options"]:
                if val not in [o["value"] for o in v["options"]]:
                    raise ValueError(f"'{v['name']}': choose one of the options")
            else:
                val = str(val)[:500]
            data[key] = val
        return {"apartment_id": apt, "check_in": check_in, "nights": nights, "guests": guests, "data": data}

    def set_context(self, chat_id: int, context: dict | None) -> None:
        with self._ctx_lock:
            old = (self.store.chat(chat_id) or {}).get("context") or {}
            if old.get("realty") and context is not None and "realty" not in context:
                context = {**context, "realty": old["realty"]}      # an Avito refresh keeps the RealtyCalendar debt
            if old.get("apartment_id") and (context is None or "apartment_id" not in context):
                context = {**(context or {}), "apartment_id": old["apartment_id"]}   # and the operator's apartment
            if old.get("payment_method") and (context is None or "payment_method" not in context):
                context = {**(context or {}), "payment_method": old["payment_method"]}   # and the payment method
            self.store.set_context(chat_id, context)
        self.bus.publish("chat", {"chat": self.chat_view(chat_id)})

    def set_context_for(self, channel: str, external_id: str, title: str, context: dict | None) -> dict:
        chat = self.store.upsert_chat(channel, external_id, title)
        self.set_context(chat["id"], context)
        return self.store.chat(chat["id"])

    def save_image(self, image: str | None) -> str:
        if not image or not image.startswith("data:image/"):
            return ""
        head, _, b64 = image.partition(",")
        mime = head[5:].split(";")[0]
        name = uuid.uuid4().hex + IMAGE_EXT.get(mime, ".jpg")
        (self.media_dir / name).write_bytes(base64.b64decode(b64, validate=True))   # bad base64: ValueError
        return "/media/" + name

    def save_file(self, file: dict | None) -> tuple[str, str]:
        """{"name", "data": bytes or None} -> (/media/<file> or '', the name to show). Too big or not downloaded: only
        the name is kept, so the owner still sees that something was sent."""
        if not file:
            return "", ""
        name = re.sub(r"[\x00-\x1f\x7f/\\\\]+", "_", str(file.get("name") or "file")).strip()[-120:] or "file"
        raw = file.get("data")
        if not raw or len(raw) > photos_mod.MAX_FILE:
            return "", name
        ext = Path(name).suffix.lower().lstrip(".")
        stored = uuid.uuid4().hex + "." + (ext if ext in photos_mod.FILE_EXT else "bin")
        (self.media_dir / stored).write_bytes(raw)
        return "/media/" + stored, name

    def _publish_message(self, msg: dict) -> None:
        self.bus.publish("message", {"message": msg, "chat": self.chat_view(msg["chat_id"])})

    def chat_view(self, chat_id: int) -> dict | None:
        chat = self.store.chat(chat_id)
        if chat:
            chat["channel_name"] = CHANNELS.get(chat["channel"], "Test" if chat["channel"] == "test" else chat["channel"])
            chat["typing"] = chat_id in self.typing
            chat["pending"] = len(self.pending(chat_id)) if chat["mode"] == "ai" else 0
            chat["context"] = av.apply_rules(chat.get("context"), self.avito_times())
            chat["apartment"] = apt_mod.brief(self.apartment_of(chat["context"]))
            chat["apartment_manual"] = bool((chat["context"] or {}).get("apartment_id"))
            chat["payment_method"] = (chat["context"] or {}).get("payment_method") or ""
            pay = self.config.get().get("payment") or {}
            chat["payment_methods"] = list(pay.get("methods") or [])
            day = arrival_mod.early(self.config.get(), chat["context"])
            chat["waits_until"] = day.isoformat() if day and arrival_mod.not_started(self.store.session(chat["id"])) else ""
            chat["payment_default"] = ((self.config.get().get("payment") or {}).get("default_method")) or ""
            chat.update(self.stage_view(chat_id, chat["mode"]))
        return chat

    # ---------- the guest's stage: the badge in the chat list ----------
    def _scheme_index(self) -> dict | None:
        """State names, stages and timers of the scheme file. Read again only when the file changes: chat_view runs
        for every chat of the list. None when the scheme cannot be read."""
        path = self.config.scheme_dir() / (self.config.get()["scheme"] + ".json")
        try:
            key = (str(path), path.stat().st_mtime_ns)
        except OSError:
            return None
        cached = self._index_cache
        if cached and cached[0] == key:
            return cached[1]
        try:
            scheme = load_scheme(path)
        except (SchemeError, OSError, ValueError):
            return None
        events = {e["id"]: e for e in scheme.get("events") or []}
        timers: dict[str, list] = {}
        for tm in scheme.get("timers") or []:
            timers.setdefault(tm["in_state"], []).append(
                {"name": (events.get(tm["event"]) or {}).get("name") or tm["event"], "after_seconds": tm["after_seconds"]})
        index = {"states": {s["id"]: {"name": s.get("name") or s["id"], "stage": s.get("stage")} for s in scheme["states"]},
                 "timers": timers}
        self._index_cache = (key, index)
        return index

    def stage_view(self, chat_id: int, mode: str = "ai") -> dict:
        """{"stage": {"n", "name", "kept"} | None, "phase": {"id", "name"} | None, "since": ts | None,
        "timer": {"name", "due_at"} | None}. A phase without a stage of its own (the administrator hand-off) keeps the
        stage the guest had before ("kept": true). "since" is unknown (None) for chats from before it was counted;
        the timer is shown only while the bot leads the chat (a manager's chat has no running timers)."""
        none = {"stage": None, "phase": None, "since": None, "timer": None}
        state = (self.store.session(chat_id) or {}).get("state")
        index = self._scheme_index() if state else None
        if index is None:
            return none
        info = index["states"].get(state) or {"name": state, "stage": None}
        stage = stage_info(info["stage"])
        if stage:
            stage["kept"] = False
        else:
            try:
                stage = stage_info(int(self.store.meta(f"stage:{chat_id}") or 0))
            except ValueError:
                stage = None
            if stage:
                stage["kept"] = True
        since = self._state_since(chat_id, state)
        timers = index["timers"].get(state) or []
        timer = None
        if timers and since and mode == "ai":
            first = min(timers, key=lambda t: t["after_seconds"])
            timer = {"name": first["name"], "due_at": since + first["after_seconds"]}
        return {"stage": stage, "phase": {"id": state, "name": info["name"]}, "since": since, "timer": timer}

    # ---------- guest messages the AI has not seen yet (manual trigger) ----------
    def _seen_key(self, chat_id: int) -> str:
        return f"ai_seen:{chat_id}"

    def pending(self, chat_id: int) -> list[dict]:
        seen = self.store.meta(self._seen_key(chat_id))
        return self.store.pending_client(chat_id, int(seen) if seen else None)

    def _consume(self, chat_id: int, message_id: int) -> None:
        """Guest messages up to message_id are handled: answered by the AI or seen by the manager."""
        self.store.set_meta(self._seen_key(chat_id), str(message_id))

    def avito_times(self) -> dict:
        cfg = self.config.get().get("avito", {})
        return {"check_in_time": cfg.get("check_in_time", ""), "check_out_time": cfg.get("check_out_time", ""),
                "cancellation": cfg.get("cancellation") or {}}

    def manual(self) -> bool:
        return self.config.get().get("ai_trigger", "manual") != "auto"

    def note(self, chat_id: int, text: str) -> dict:
        msg = self.store.add_message(chat_id, "note", text, status="local")
        self._publish_message(msg)
        return msg

    def notify(self, chat_id: int | None, kind: str, text: str, mark_chat: bool = True) -> dict:
        n = self.store.add_notification(chat_id, kind, text)
        if chat_id and mark_chat and kind in ("help", "error"):
            self.store.update_chat(chat_id, needs_admin=1, admin_reason=text[:300])
        chat = self.chat_view(chat_id) if chat_id else None
        self.bus.publish("notification", {"notification": n, "chat": chat})
        return n

    def _set_typing(self, chat_id: int, on: bool) -> None:
        (self.typing.add if on else self.typing.discard)(chat_id)
        self.bus.publish("typing", {"chat_id": chat_id, "on": on})

    def deliver(self, chat: dict, sender: str, text: str) -> dict:
        """Store an outgoing message and send it to the guest's messenger."""
        msg = self.store.add_message(chat["id"], sender, text, status="sending")
        is_test = chat["external_id"].startswith("test:")      # chats made with "Test message" never leave this app
        try:
            if is_test:
                pass
            elif chat["channel"] == "avito" and (client := self.avito) is not None:   # Reload Avito may swap it
                client.send(chat["external_id"], text)
            else:
                self.sender(self.config.get(), chat["channel"], chat["external_id"], text)
            msg = self.store.set_message_status(msg["id"], "local" if is_test else "sent")
        except SendError as exc:
            msg = self.store.set_message_status(msg["id"], "failed", str(exc)[:300])
            self.notify(chat["id"], "error", f"Message not delivered to {CHANNELS.get(chat['channel'], chat['channel'])}: {exc}",
                        mark_chat=False)
        self._publish_message(msg)
        return msg

    # ---------- incoming ----------
    def incoming(self, channel: str, external_id: str, title: str, text: str = "", image: str | None = None,
                 username: str = "", file: dict | None = None) -> dict:
        """file: something that is not a picture, {"name", "data": bytes or None (it could not be downloaded)}."""
        path = self.save_image(image)                  # first: a broken image must not leave an empty chat
        file_path, file_name = self.save_file(file)
        chat = self.store.upsert_chat(channel, str(external_id), title, username)
        msg = self.store.add_message(chat["id"], "client", text or "", path, file=file_path, file_name=file_name)
        if path or file_name:
            self.reviews.file_arrived(chat["id"], msg["id"])      # every photo and file goes to the Review window
        self._publish_message(msg)
        chat = self.store.chat(chat["id"])
        if chat["mode"] == "manager":
            self._consume(chat["id"], msg["id"])
            self.notify(chat["id"], "client", f"{chat['title']}: {(text or file_name or 'Photo')[:120]}", mark_chat=False)
            self._remember(chat["id"], "user", (text or "") + (" [photo attached]" if image else "")
                           + (f" [file attached: {file_name}]" if file_name else ""))
            self.reviews.files_ready(chat["id"], notify=False)
            return msg
        if self.manual():                      # the operator decides when the AI answers ("AI reply")
            self.notify(chat["id"], "client", f"{chat['title']}: {(text or file_name or 'Photo')[:120]}", mark_chat=False)
            self.reviews.files_ready(chat["id"], notify=False)
            return msg
        self._consume(chat["id"], msg["id"])
        self._enqueue(chat["id"], {"message": text or _unreadable(msg), "image": image, "msg_id": msg["id"],
                                   "attachment": _document(msg)})
        return msg

    def invoke_ai(self, chat_id: int) -> dict:
        """The operator pressed "AI reply": the AI answers every guest message it has not seen yet, as one turn."""
        chat = self.store.chat(chat_id)
        if not chat:
            raise KeyError(chat_id)
        if chat["mode"] == "manager":
            raise ValueError("you are talking in this chat: press \"Return to AI\" first")
        new = self.pending(chat_id)
        if not new:
            raise ValueError("there are no new guest messages for the AI to answer")
        self._consume(chat_id, new[-1]["id"])
        docs = [m for m in new if _document(m)]
        text = "\n".join(m["text"] or _unreadable(m) or "" for m in new if m["text"].strip() or _unreadable(m))
        photos = [m["image"] for m in new if m["image"]]
        image = self.load_image(photos[-1]) if photos else None
        if len(photos) > 1:
            text = (text + f"\n[{len(photos)} photos sent, the last one is attached]").strip()
        self._enqueue(chat_id, {"message": text or None, "image": image, "msg_id": new[0]["id"],
                                "attachment": _document(docs[-1]) if docs else None})
        view = self.chat_view(chat_id)
        self.bus.publish("chat", {"chat": view})
        return view

    def load_image(self, path: str) -> str | None:
        """'/media/<file>' -> data URL, for giving a saved guest photo to the AI."""
        f = self.media_dir / Path(path).name
        if not path.startswith("/media/") or not f.is_file():
            return None
        mime = {v: k for k, v in IMAGE_EXT.items()}.get(f.suffix, "image/jpeg")
        return data_url(f.read_bytes(), mime)

    def _enqueue(self, chat_id: int, job: dict) -> None:
        """One worker per chat, so a chat's messages are answered in order and chats do not wait for each other."""
        with self._qlock:
            q = self._queues.get(chat_id)
            if q is not None:
                q.append(job)
                return
            self._queues[chat_id] = [job]
        threading.Thread(target=self._work, args=(chat_id,), daemon=True, name=f"chat-{chat_id}").start()

    def _work(self, chat_id: int) -> None:
        while True:
            with self._qlock:
                q = self._queues.get(chat_id)
                job = q.pop(0) if q else None
                if job is None:
                    self._queues.pop(chat_id, None)
            if job is None:
                self.reviews.files_ready(chat_id)           # photos and files no review step of the scheme has taken
                return
            try:
                by = job.get("by")
                if by == "timer" and (self.store.chat(chat_id) or {}).get("mode") == "manager":
                    continue                    # the manager took over after the timer fired: the guest gets nothing
                self.answer(chat_id, job.get("message"), job.get("image"), job.get("event"), msg_id=job.get("msg_id"),
                            attachment=job.get("attachment"))
                self.doc_check.after_turn(chat_id)          # a passport/receipt review with an unchecked photo: read it
            except Exception as exc:  # never let one bad turn kill the worker
                self.notify(chat_id, "error", f"The assistant failed on this message: {exc}")
                if job.get("by") == "owner":                 # the owner's review step failed: show the review again
                    try:
                        self.reviews.reopen(chat_id, (self.store.session(chat_id) or {}).get("state"))
                    except Exception:  # noqa: BLE001
                        pass

    def wait_idle(self, timeout: float = 10) -> None:
        """For tests: wait until every chat worker has finished."""
        import time
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._qlock:
                if not self._queues:
                    return
            time.sleep(0.02)

    # ---------- one AI turn ----------
    def answer(self, chat_id: int, message: str | None, image: str | None, event: str | None = None,
               msg_id: int | None = None, attachment: str | None = None) -> None:
        """One turn: a guest message (message/image), or a step of the scheme the operator or a timer takes (event)."""
        cfg = self.config.get()
        ai = None if cfg["ai_mode"] == "off" else cfg["ai_mode"]
        self._auto_debt(chat_id)
        context = av.apply_rules((self.store.chat(chat_id) or {}).get("context"), self.avito_times())
        passport = self.passport_accepted(self.store.session(chat_id), event)   # "after passport" instructions
        early = None if event else arrival_mod.early(cfg, context)              # the arrival day is still ahead
        waiting = bool(early) and arrival_mod.not_started(self.store.session(chat_id))
        if early:
            passport = False
        try:
            scheme = self.scheme(context, not early and self.secrets_allowed(self.store.session(chat_id), event), waiting)
            if early:
                scheme = arrival_mod.limit(scheme, early, started=not waiting,
                                           answer=arrival_mod.main_answer(message, self._main_values(context)))
        except (SchemeError, OSError, ValueError) as exc:
            self.notify(chat_id, "error", f"The scheme '{cfg['scheme']}' cannot be loaded, nobody answers this guest: {exc}")
            return
        self._set_typing(chat_id, True)
        ai_down = ""
        session = None
        try:
            session = self.store.session(chat_id)
            before = (session or {}).get("state")
            data = self.turn_data(scheme, context, passport, waiting)
            if session:
                session["data"] = {**(session.get("data") or {}), **data}
            try:
                out = wf_chat.run_turn(scheme, session, message=message, image=image, event=event, ai=ai,
                                       client=self.client, vision_client=self.vision_client, data=data, attachment=attachment)
            except WorkflowError as exc:
                if event:
                    self.notify(chat_id, "error", f"The step '{event}' could not be taken: {exc}")
                    return
                # the scheme changed under this chat: start its scenario again
                out = wf_chat.run_turn(scheme, None, message=message, image=image, ai=ai, client=self.client,
                                       vision_client=self.vision_client, data=data, attachment=attachment)
                before = None
                self.note(chat_id, "The scenario was restarted because the scheme changed")
        except LLMError as exc:
            # Qwen is not reachable: the scheme's bot answers alone, so the guest still gets the fixed texts
            try:
                out = wf_chat.run_turn(scheme, session, message=message, image=image, event=event, ai=None, data=data,
                                       attachment=attachment)
            except WorkflowError:
                self.notify(chat_id, "error", f"Qwen is not answering, the guest got no reply: {exc}")
                return
            ai_down = (f"Qwen is not reachable ({exc}), the bot answered alone. Start Ollama, or connect your PC's "
                       "Ollama (ssh -R 11434:127.0.0.1:11434 ...), or turn Qwen off in Settings.")
        finally:
            self._set_typing(chat_id, False)

        chat = self.store.chat(chat_id)
        trace = out.get("trace") or {}
        if not event:
            self._log_turn(chat_id, msg_id, message, image or attachment, scheme, session if before else None, data, out)
        reasons, messages = [], []
        for m in out.get("messages") or []:
            clean, reason = split_admin(m)
            if reason:
                reasons.append(reason)
            if clean:
                messages.append(clean)
        if messages:
            reasons += self._empty_fields(scheme, data, trace)
            if self._codes_too_early(scheme, out.get("session"), data, messages) \
                    or (waiting and arrival_mod.leaks(self.apartment_of(context), messages)):
                messages = []                                  # the last check, whoever wrote the text
                reasons.append("a reply with the door codes was NOT sent: the guest has not written that they are on "
                               "site. Check the scheme, or answer the guest yourself")
        if chat["mode"] == "manager" and not event:            # the manager took over while Qwen was thinking:
            if messages:                                       # keep the phase and the manager's lines as they are
                self.note(chat_id, "AI draft, not sent because the manager took over:\n" + "\n\n".join(messages))
            if message or image or attachment:                 # the AI still learns what the guest wrote
                self._remember(chat_id, "user", (message or "") + (" [photo attached]" if image else "")
                               + (f" [file attached: {attachment}]" if attachment else ""))
            return
        if out.get("session"):
            for h in out["session"].get("history", []):       # the guest never saw [ADMIN: ...]
                if h.get("role") == "assistant":
                    h["content"] = split_admin(h.get("content", ""))[0]
        self.store.save_session(chat_id, out["session"])
        if out["session"] and out["session"].get("state") != before:       # timers count from here
            self.store.set_meta(f"state_since:{chat_id}", json.dumps([out["session"]["state"], time.time()]))
            entered = ((self._scheme_index() or {}).get("states") or {}).get(out["session"]["state"]) or {}
            if is_valid_stage(entered.get("stage")):          # kept for phases without a stage (administrator)
                self.store.set_meta(f"stage:{chat_id}", str(entered["stage"]))
            # a new phase entry (msg_id: the guest message of this turn); a review phase opens a review for the owner
            self.reviews.entered(chat_id, out["session"]["state"], msg_id)
        if event and trace.get("refused"):
            self.note(chat_id, f"Step not taken: {trace['refused']}")
            if out["session"] and out["session"].get("state") == before:   # e.g. the owner's review step: ask again
                self.reviews.reopen(chat_id, before)
            self.bus.publish("chat", {"chat": self.chat_view(chat_id)})
            return

        by = "ai" if trace.get("reply_by") == "ai" else "bot"
        fallback = bool(messages) and not event and not trace.get("says") and not trace.get("to") and by == "bot"
        if fallback and (image or attachment) and self.doc_check.will_check(chat_id):
            # a passport/receipt photo: the checker answers in a few seconds, not "sorry, I did not understand"
            self.note(chat_id, "Photo sent to the automatic check (the bot's 'did not understand' reply was not sent)")
            messages, fallback = [], False
        for m in join_messages(messages):
            self.deliver(chat, by, m)

        if ai_down:
            reasons.append(ai_down)
        ai_info = trace.get("ai") or {}
        if ai_info.get("verdict") == "error":
            reasons.append("Qwen's answer was not usable: " + ai_info.get("reason", ""))
        if event:
            pass                                                 # a step the operator took is not "not understood"
        elif trace.get("silent") and not messages:
            reasons.append("the bot did not understand and the guest got no answer")
        elif fallback:
            reasons.append("the bot did not understand the guest and sent its fallback message")
        if not ai and trace.get("rule_ambiguous") and not event:
            reasons.append("the message fits several steps: " + ", ".join(trace["rule_ambiguous"]))
        if reasons:
            self.notify(chat_id, "help", "; ".join(dict.fromkeys(reasons)))
        self.bus.publish("chat", {"chat": self.chat_view(chat_id)})

    @staticmethod
    def _codes_too_early(scheme: dict, session: dict | None, data: dict, messages: list[str]) -> bool:
        """A reply contains the apartment's codes although the guest is not on site yet."""
        if not has_arrival(scheme) or ((session or {}).get("facts") or {}).get(ARRIVED) is True:
            return False
        codes = " ".join(str(data.get("codes") or "").split()).lower()
        return len(codes) >= 3 and any(codes in " ".join(m.split()).lower() for m in messages)

    @staticmethod
    def _empty_fields(scheme: dict, data: dict, trace: dict) -> list[str]:
        """A bot text of this turn used {codes}, {checkin}, ... but the apartment has nothing there: tell the owner."""
        says = {st.get("id"): st.get("say") or "" for st in scheme.get("states") or []}
        arrows = {tr.get("id"): tr.get("say") or "" for tr in scheme.get("transitions") or []}
        said = " ".join(arrows.get(step.get("transition"), "") + " " + (says.get(step.get("to"), "")
                        if step.get("from") != step.get("to") else "")  # a same-phase arrow does not repeat the state text
                        for step in trace.get("steps") or [])
        empty = [v["id"] for v in wf_live.variables(scheme) if v.get("type") == "text" and v.get("optional") is not True
                 and "{" + v["id"] + "}" in said and not str(data.get(v["id"]) or "").strip()]
        return [f"the apartment has no {', '.join(empty)} (fill it on the Owner page or check the chat's apartment): "
                "the guest got the text without it"] if empty else []

    def _log_turn(self, chat_id: int, msg_id: int | None, message: str | None, image: str | None, scheme: dict,
                  session: dict | None, data: dict, out: dict) -> None:
        """Write down what the bot did with this guest message, for "python -m inbox learn". Never stops the reply."""
        try:
            start = session or wf_chat.new_session(scheme, data=data)
            trace = out.get("trace") or {}
            ai = trace.get("ai") or {}
            verdict = ai.get("verdict")
            if verdict == "corrected":
                outcome = "ai_corrected"
            elif verdict == "took_over" or (trace.get("reply_by") == "ai" and not trace.get("to")):
                outcome = "ai_took_over"
            elif trace.get("to"):
                outcome = "understood" if out.get("messages") or trace.get("quiet") else "silent"
            elif trace.get("rule_ambiguous"):
                outcome = "ambiguous"
            else:
                outcome = "not_understood"
            self.store.add_turn(chat_id, msg_id, message or "", bool(image), start.get("state") or "",
                                start.get("facts") or {}, start.get("data") or data, trace.get("rule") or "",
                                trace.get("event") or "", ai.get("event") or "", outcome,
                                (out.get("session") or {}).get("state") or "")
        except Exception as exc:                       # logging must never break answering the guest
            print(f"[inbox] could not log the turn of chat {chat_id}: {exc}", file=sys.stderr)

    # ---------- manager actions ----------
    def set_mode(self, chat_id: int, mode: str) -> dict:
        chat = self.store.chat(chat_id)
        if not chat:
            raise KeyError(chat_id)
        if mode not in ("ai", "manager"):
            raise ValueError("mode must be ai or manager")
        if chat["mode"] != mode:
            fields = {"mode": mode}
            if mode == "manager":
                fields.update(needs_admin=0, admin_reason="")
            self.store.update_chat(chat_id, **fields)
            self.store.mark_notifications_read(chat_id)
            if mode == "ai":                                   # timers count again from the hand-back
                session = self.store.session(chat_id)
                if session:
                    self.store.set_meta(f"state_since:{chat_id}", json.dumps([session.get("state"), time.time()]))
            self.note(chat_id, "You took over the chat. The AI is silent." if mode == "manager"
                      else "The AI assistant answers this chat again.")
        view = self.chat_view(chat_id)
        self.bus.publish("chat", {"chat": view})
        return view

    def manager_send(self, chat_id: int, text: str) -> dict:
        chat = self.store.chat(chat_id)
        if not chat:
            raise KeyError(chat_id)
        if chat["mode"] != "manager":
            self.set_mode(chat_id, "manager")
            chat = self.store.chat(chat_id)
        msg = self.deliver(chat, "manager", text)
        self._remember(chat_id, "assistant", text, by="manager")
        return msg

    def _remember(self, chat_id: int, role: str, content: str, by: str | None = None) -> None:
        """Keep the scenario's history complete, so the AI knows what happened while the manager talked."""
        session = self.store.session(chat_id)
        if not session or not content:
            return
        item = {"role": role, "content": content}
        if by:
            item["by"] = by
        session.setdefault("history", []).append(item)
        session["history"] = session["history"][-wf_chat.MAX_HISTORY:]
        self.store.save_session(chat_id, session)

    def resolve(self, chat_id: int) -> dict:
        self.store.update_chat(chat_id, needs_admin=0, admin_reason="")
        self.store.mark_notifications_read(chat_id)
        view = self.chat_view(chat_id)
        self.bus.publish("chat", {"chat": view})
        return view

    def restart_scenario(self, chat_id: int) -> dict:
        self.store.save_session(chat_id, None)
        self.store.set_meta(f"stage:{chat_id}", "")
        self.note(chat_id, "The scenario starts again from the first step with the next guest message.")
        view = self.chat_view(chat_id)
        self.bus.publish("chat", {"chat": view})          # the stage badge goes away in every open inbox
        return view

    # ---------- RealtyCalendar debt ----------
    def realty_settings(self) -> dict:
        return self.config.get().get("realty") or {}

    def check_debt(self, chat_id: int, address: str | None = None, date: str | None = None) -> dict:
        """Ask the RealtyCalendar service for this chat's debt and keep the answer in the chat's context.
        With address and date: the operator's own query (kept for the next checks of this chat).
        Without: the Avito listing's address and the booking's check-in date, or the last query of this chat."""
        chat = self.store.chat(chat_id)
        if not chat:
            raise KeyError(chat_id)
        settings = self.realty_settings()
        if not settings.get("enabled", True):
            raise ValueError("RealtyCalendar is off: Settings → RealtyCalendar")
        context = chat.get("context") or {}
        if address or date:
            if not (address and str(address).strip() and date and str(date).strip()):
                raise ValueError("write both the address and the date")
            query = {"address": str(address).strip(), "date": str(date).strip(), "manual": True}
        else:
            query = rc.query_from(context)
            if not query:
                raise ValueError("this chat has no address and check-in date: type them in the Debt window")
        block = self._lookup_debt(query, settings)
        self._save_debt(chat_id, block)
        res = block.get("result")
        if res:
            self.note(chat_id, f"RealtyCalendar: задолженность {res.get('debt_text')} "
                               f"({res.get('address')}, {res.get('check_in')} – {res.get('check_out')})")
        else:
            self.note(chat_id, f"RealtyCalendar: {block.get('error')}")
        return self.chat_view(chat_id)

    def _lookup_debt(self, query: dict, settings: dict, timeout: float | None = None) -> dict:
        try:
            client = self.realty_factory(settings)
            if timeout:
                client.timeout = timeout
            answer = client.debt(query["address"], query["date"])
            return rc.record(query, answer)
        except rc.RealtyError as exc:
            return rc.record(query, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - the debt is extra: it never stops the chat
            return rc.record(query, error=f"RealtyCalendar lookup failed: {exc}")

    def _save_debt(self, chat_id: int, block: dict) -> None:
        with self._ctx_lock:
            context = dict((self.store.chat(chat_id) or {}).get("context") or {})   # re-read: Avito may have refreshed it
            context["realty"] = block
            self.set_context(chat_id, context)

    def _auto_debt(self, chat_id: int) -> None:
        """Before the AI answers: look the debt up if the chat has an address and a date and the last answer is old.
        A failure is kept in the context (the Debt window shows it) and does not stop the AI."""
        try:
            settings = self.realty_settings()
            if not (settings.get("enabled", True) and settings.get("auto", True)):
                return
            context = (self.store.chat(chat_id) or {}).get("context") or {}
            query = rc.query_from(context)
            if not query or rc.fresh(context, query, float(settings.get("max_age_minutes") or 0)):
                return
            self._save_debt(chat_id, self._lookup_debt(query, settings, timeout=self.realty_auto_timeout))
        except Exception as exc:  # noqa: BLE001 - the AI answers whatever happens here
            print(f"RealtyCalendar auto check failed for chat {chat_id}: {exc!r}", file=sys.stderr)

    def realty_status(self) -> dict:
        settings = self.realty_settings()
        if not settings.get("enabled", True):
            return {"ok": False, "enabled": False, "status": "off (Settings)"}
        client = self.realty_factory(settings)
        client.timeout = 5
        try:
            client.health()
            return {"ok": True, "enabled": True, "status": f"connected to {client.url}"}
        except rc.RealtyError as exc:
            return {"ok": False, "enabled": True, "status": str(exc)}

    def realty_login_check(self) -> dict:
        """Settings -> RealtyCalendar login -> "Test login": the service logs in to realtycalendar.ru now."""
        settings = self.realty_settings()
        client = self.realty_factory(settings)
        client.timeout = 150                     # the browser may have to start and log in
        try:
            answer = client.login_check()
        except rc.RealtyError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": bool(answer.get("ok")), "message": str(answer.get("message") or answer.get("error") or "")[:300]}

    # ---------- steps the guest does not do: staff, system checks, timers ----------
    def steps(self, chat_id: int) -> dict:
        """The chat's phase and the steps of the scheme that the operator (or a timer) can take from it now."""
        chat = self.store.chat(chat_id)
        if not chat:
            raise KeyError(chat_id)
        try:
            scheme = self.load_base_scheme()
        except (SchemeError, OSError, ValueError) as exc:
            return {"phase": None, "steps": [], "timers": [], "error": str(exc)}
        states = {x["id"]: x for x in scheme["states"]}
        events = {x["id"]: x for x in scheme["events"]}
        session = self.store.session(chat_id)
        state = (session or {}).get("state") or scheme["initial_state"]
        if state not in states:
            return {"phase": {"id": state, "name": state, "started": bool(session)}, "steps": [], "timers": [],
                    "error": "this phase is not in the scheme any more: restart the scenario"}
        # the live conditions (prepaid_yes, nights, ...) as the next turn will see them, also before the first message
        context = av.apply_rules(chat.get("context"), self.avito_times())
        now_session = {"facts": dict((session or {}).get("facts") or scheme.get("initial_facts") or {}),
                       "data": {**((session or {}).get("data") or {}), **self.turn_data(scheme, context)}}
        wf_live.apply(scheme, now_session)
        facts = now_session["facts"]
        seen, steps = set(), []
        for t in scheme["transitions"]:
            ev = events.get(t["event"]) or {}
            if t["from"] != state or ev.get("source") == "customer" or t.get("auto") or t["event"] in seen:
                continue
            if t.get("guard") and facts.get(t["guard"]) is not True:
                continue
            seen.add(t["event"])
            steps.append({"event": t["event"], "name": ev.get("name") or t["event"], "source": ev.get("source", ""),
                          "to": states[t["to"]].get("name") or t["to"]})
        since = self._state_since(chat_id, state)
        timers = [{"event": tm["event"], "name": (events.get(tm["event"]) or {}).get("name") or tm["event"],
                   "after_seconds": tm["after_seconds"], "due_at": since + tm["after_seconds"] if since else None}
                  for tm in scheme.get("timers") or [] if tm["in_state"] == state]
        return {"phase": {"id": state, "name": states[state].get("name") or state, "started": bool(session)},
                "steps": steps, "timers": timers, "review": self.reviews.for_chat(chat_id)}

    def _state_since(self, chat_id: int, state: str) -> float | None:
        try:
            st, ts = json.loads(self.store.meta(f"state_since:{chat_id}") or "null") or (None, None)
        except (TypeError, ValueError):
            return None
        return ts if st == state else None

    def fire_event(self, chat_id: int, event: str, by: str = "operator", extra: dict | None = None) -> dict:
        """Take a staff/system/timer step of the scheme for this chat, like the editor's Simulate buttons."""
        now = self.steps(chat_id)
        allowed = {s["event"]: s for s in now["steps"]}
        allowed.update({t["event"]: t for t in now["timers"]})
        if event not in allowed:
            raise ValueError(f"the step '{event}' cannot be taken in this phase")
        self.note(chat_id, f"{'Timer' if by == 'timer' else 'Step'}: {allowed[event]['name']}")
        self._enqueue(chat_id, {**(extra or {}), "event": event, "by": by})
        return self.chat_view(chat_id)

    def check_timers(self, now: float | None = None) -> int:
        """Called every few seconds: takes the timer steps that are due (Settings → Timers on), or tells the operator
        once that one is due (off). Returns how many timers were due."""
        now = now or time.time()
        auto = bool((self.config.get().get("timers") or {}).get("enabled"))
        due = 0
        try:                                # once per pass: steps() reads the whole scheme for each chat
            timer_states = {tm.get("in_state") for tm in self.load_base_scheme().get("timers") or []}
        except Exception:  # noqa: BLE001 - steps() below reports a broken scheme per chat, as before
            timer_states = None
        for chat in self.store.chats():
            if chat["mode"] != "ai":
                continue
            session = self.store.session(chat["id"])
            if not session or (timer_states is not None and session.get("state") not in timer_states):
                continue
            try:
                info = self.steps(chat["id"])
                if info["timers"] and info["timers"][0]["due_at"] is None:
                    # a chat from before timers were counted, or after a scheme change: count from now
                    self.store.set_meta(f"state_since:{chat['id']}", json.dumps([session.get("state"), now]))
                    continue
                for tm in info["timers"]:
                    if now < tm["due_at"]:
                        continue
                    key = f"timer_done:{chat['id']}:{tm['event']}:{tm['due_at']}"
                    if self.store.meta(key):
                        continue
                    due += 1
                    late = now - tm["due_at"] > TIMER_LATE_SECONDS
                    if auto and not late:
                        self.fire_event(chat["id"], tm["event"], by="timer")
                    else:
                        why = ("it ran out long ago (the chat was with a manager or the inbox was off), so it was "
                               "not taken by itself" if late and auto else
                               "take the step in the chat (Settings → Timers can take them by themselves)")
                        self.notify(chat["id"], "help", f"Timer '{tm['name']}' is due: {why}")
                    self.store.set_meta(key, "1")
            except Exception as exc:  # noqa: BLE001 - one chat must not stop the timers of the others
                print(f"timers: chat {chat['id']}: {exc!r}", file=sys.stderr)
        return due


TIMER_LATE_SECONDS = 600      # a timer more than 10 minutes overdue is not taken by itself (the operator is told)


class TimerRunner(threading.Thread):
    def __init__(self, engine, interval: float = 15):
        super().__init__(daemon=True, name="timers")
        self.engine, self.interval = engine, interval
        self.stopped = threading.Event()

    def run(self) -> None:
        while not self.stopped.wait(self.interval):
            try:
                self.engine.check_timers()
            except Exception as exc:  # noqa: BLE001 - keep checking
                print(f"timers: {exc!r}", file=sys.stderr)
            self.engine.housekeeping()
