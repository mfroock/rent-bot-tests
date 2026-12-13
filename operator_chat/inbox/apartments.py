"""The owner's apartments and instructions, kept in <data>/apartments.json (next to inbox.db).

  {"general": "instructions for all apartments, before the passport is checked",
   "general_after": "instructions for all apartments, after the passport is accepted",
   "apartments": [{"id", "name", "address", "aliases": [...], "avito_item_ids": ["123456789"],
                   "intercom", "floor", "flat_number", "capacity", "amenities",
                   "directions", "parking", "rules", "before_notes",    BEFORE passport: may be told to anyone
                   "checkin", "wifi", "codes", "after_notes",           AFTER passport: only when the chat's session
                                                                        fact passport_present is true
                   "private_notes",                                     the owner's own notes: never told to anyone
                   "active": true}]}
Older files are read without loss: "ai_notes" becomes "before_notes", "codes_phases" is ignored; the new form is
written with the next save.

Which apartment a chat is about (match):
  1. the operator chose it in the chat (context["apartment_id"]);
  2. the Avito listing's item id is in the apartment's avito_item_ids;
  3. the Avito listing's address (or, only when the chat has no listing address, the address of its RealtyCalendar
     lookup) has the apartment's street words and exactly its house number (17, 17а, 17k2, 17s1, 17-1 differ).
     Two apartments fitting equally well = no match.
Only active apartments match.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

INFO_FIELDS = ("intercom", "floor", "flat_number", "capacity", "amenities")      # how to find it, who fits, what is in it
BEFORE_FIELDS = INFO_FIELDS + ("directions", "parking", "rules", "before_notes")
AFTER_FIELDS = ("checkin", "wifi", "codes", "after_notes")
TEXT_FIELDS = BEFORE_FIELDS + AFTER_FIELDS + ("private_notes",)
FIELDS = ("id", "name", "address", "aliases", "avito_item_ids", *TEXT_FIELDS, "active")
MAX_TEXT = 8000
MAX_NAME = 200
MAX_ADDRESS = 500
MAX_ALIASES = 50
MAX_ALIAS = 200
MAX_ITEM_IDS = 100
MAX_APARTMENTS = 500
MAX_PHASES = 200
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
RESERVED_IDS = {"general", "names", "settings", "phases"}
LIVE_IDS = ("apartment", "apartment_address", "address_line", *BEFORE_FIELDS, *AFTER_FIELDS)
REPLACE_TRIES = 5


class SaveError(OSError):
    """apartments.json could not be written (another program holds it, disk full, no rights)."""


# ---------- addresses ----------
# words of an address that say nothing about which building it is
_STOP = {"ул", "улица", "г", "город", "гор", "пр", "пр-т", "пр-кт", "просп", "проспект", "пер", "переулок", "наб",
         "набережная", "ш", "шоссе", "б-р", "бульвар", "пл", "площадь", "мкр", "мкрн", "микрорайон", "обл", "область",
         "р-н", "район", "россия", "рф", "лит", "литера", "пос", "поселок", "п", "тупик", "туп", "проезд", "пр-д",
         "аллея", "дом", "д", "кв", "квартира"}
_FLAT_RE = re.compile(r"(?<![а-яa-z])(?:кв|квартира|апартаменты|апарт|офис|оф)\.?\s*№?\s*\d+[а-я]?(?![а-я\d])")
_HOUSE_WORD_RE = re.compile(r"(?<![а-яa-z])(?:дом|д)\.?\s*№?\s*(?=\d)")
_KORPUS_RE = re.compile(r"(\d+[а-я]?)\s*,?\s*(?:корпус|корп|кор|к)\.?\s*(\d+)(?!\d)")
_STROENIE_RE = re.compile(r"(\d+[а-я]?(?:k\d+)?)\s*,?\s*(?:строение|стр|с)\.?\s*(\d+)(?!\d)")
_SLASH_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
_LETTER_RE = re.compile(r"(?<![\d-])(\d+)\s*([а-я])(?![а-яa-z\d])")
_HOUSE_RE = re.compile(r"^\d+[а-я]?(?:k\d+)?(?:s\d+)?(?:-\d+)?$")


def parse_address(text) -> tuple[frozenset, str]:
    """'г. Москва, ул. Ленина, д. 17 корп. 2, кв. 5' -> ({'москва', 'ленина'}, '17k2'): street words and the house.
    The flat number is dropped; корпус -> k, строение -> s, 17/1 -> 17-1, 17 а -> 17а."""
    s = str(text or "").lower().replace("ё", "е")
    s = _FLAT_RE.sub(" ", s)
    s = _HOUSE_WORD_RE.sub(" ", s)
    s = _KORPUS_RE.sub(r"\1k\2", s)
    s = _STROENIE_RE.sub(r"\1s\2", s)
    s = _SLASH_RE.sub(r"\1-\2", s)
    s = _LETTER_RE.sub(r"\1\2", s)
    words, house = [], ""
    for w in re.split(r"[^\w-]+", s):
        w = w.strip("-_")
        if not w or w in _STOP:
            continue
        if _HOUSE_RE.match(w):
            if len(w) >= 5 and w.isdigit():        # a postcode
                continue
            if house:
                words.append(house)                 # the last number is the house; "8 Марта" keeps its 8
            house = w
        else:
            words.append(w)
    return frozenset(words), house


def normalize(text) -> str:
    """The parsed address as one line, e.g. 'ленина москва 17k2' (for showing and tests)."""
    words, house = parse_address(text)
    return " ".join(sorted(words) + ([house] if house else []))


def _score(phrase: tuple, target: tuple) -> int:
    """How well an apartment's address or alias fits a listing address; 0 = not at all."""
    pw, ph = phrase
    tw, th = target
    if ph:
        if ph != th:
            return 0
        common = pw & tw
        small = pw if len(pw) <= len(tw) else tw
        if not small or not small <= (tw if small is pw else pw):
            return 0
        return 100 + len(common)
    if pw and pw <= tw and sum(len(w) for w in pw) >= 3:
        return len(pw)
    return 0


# ---------- one apartment ----------
def _item_id(value) -> str:
    """An Avito item id from a number, '123456789' or a listing link (the number at its end)."""
    if isinstance(value, bool):
        raise ValueError("an Avito item id must be a number")
    if isinstance(value, int):
        return str(value)
    text = str(value or "").strip()
    runs = re.findall(r"\d+", text.split("?")[0])
    if not runs:
        raise ValueError(f"'{text[:60]}' is not an Avito item id: it is the number at the end of the listing link")
    return runs[-1].lstrip("0") or "0"


def _list(value, what: str) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [x for x in (p.strip() for p in value.split(",")) if x]
    if isinstance(value, (list, tuple)):
        return list(value)
    raise ValueError(f"{what} must be a list or comma-separated text")


def clean_apartment(data: dict, old: dict | None = None) -> dict:
    """A checked copy of one apartment; fields not given keep their old value."""
    if not isinstance(data, dict):
        raise ValueError("an apartment must be a JSON object")
    if "ai_notes" in data and "before_notes" not in data:          # older files and clients
        data = {**data, "before_notes": data["ai_notes"]}
    base = copy.deepcopy(old) if old else {"id": "", "name": "", "address": "", "aliases": [], "avito_item_ids": [],
                                           **{k: "" for k in TEXT_FIELDS}, "active": True}
    out = {**{k: "" for k in TEXT_FIELDS}, **base}
    for key, limit in (("name", MAX_NAME), ("address", MAX_ADDRESS)) + tuple((k, MAX_TEXT) for k in TEXT_FIELDS):
        if key in data:
            v = data[key]
            if v is None:
                v = ""
            if not isinstance(v, str):
                raise ValueError(f"{key} must be text")
            v = v.strip()
            if len(v) > limit:
                raise ValueError(f"{key} is too long: at most {limit} characters (now {len(v)})")
            out[key] = v
    if not out["name"]:
        raise ValueError("the apartment needs a name")
    if "aliases" in data:
        aliases = []
        for a in _list(data["aliases"], "aliases"):
            if not isinstance(a, str):
                raise ValueError("each alias must be text")
            a = a.strip()
            if len(a) > MAX_ALIAS:
                raise ValueError(f"an alias is too long: at most {MAX_ALIAS} characters")
            if a and a not in aliases:
                aliases.append(a)
        if len(aliases) > MAX_ALIASES:
            raise ValueError(f"at most {MAX_ALIASES} aliases per apartment")
        out["aliases"] = aliases
    if "avito_item_ids" in data:
        ids = []
        for v in _list(data["avito_item_ids"], "Avito item ids"):
            i = _item_id(v)
            if i not in ids:
                ids.append(i)
        if len(ids) > MAX_ITEM_IDS:
            raise ValueError(f"at most {MAX_ITEM_IDS} Avito item ids per apartment")
        out["avito_item_ids"] = ids
    if "active" in data:
        if not isinstance(data["active"], bool):
            raise ValueError("active must be true or false")
        out["active"] = data["active"]
    return {k: out[k] for k in FIELDS}


def brief(apartment: dict | None) -> dict | None:
    return {"id": apartment["id"], "name": apartment["name"]} if apartment else None


BEFORE_PASSPORT = ("Инструкции по заселению, Wi-Fi и коды доступа гость получит, когда паспорт проверен и гость написал, "
                   "что он на месте; сейчас их не сообщай и не придумывай. Если гость просит, объясни это (нет паспорта — "
                   "сначала паспорт; паспорт проверен — написать «я на месте», когда приедет). Менеджера "
                   "зови ([ADMIN: ...]), только если гость настаивает или что-то не так.")
_LABELS = {"intercom": "Код домофона", "floor": "Этаж", "flat_number": "Номер квартиры",
           "capacity": "Сколько гостей можно (максимум)", "amenities": "Удобства в квартире",
           "directions": "Как добраться", "parking": "Парковка", "rules": "Правила дома", "before_notes": "Заметки для ИИ",
           "checkin": "Инструкция по заселению", "wifi": "Wi-Fi", "codes": "Коды доступа",
           "after_notes": "Заметки для ИИ после проверки паспорта"}


def prompt_text(apartment: dict | None, general: str = "", general_after: str = "", passport: bool = False) -> str:
    """What the AI is told: the owner's general instructions and the guest's apartment. Before the passport is
    accepted and the guest is on site only the "before" fields; then (passport=True) everything. Never the private notes."""
    parts = []
    general, general_after = (general or "").strip(), (general_after or "").strip()
    if general:
        parts.append("Общие инструкции владельца (для всех квартир):\n" + general)
    if passport and general_after:
        parts.append("Общие инструкции владельца после проверки паспорта (для всех квартир):\n" + general_after)
    if apartment:
        head = "Квартира гостя: " + ", ".join(x for x in (apartment.get("name"), apartment.get("address")) if x) + "."
        lines = [head]
        for key in BEFORE_FIELDS:
            v = (apartment.get(key) or "").strip()
            if v:
                lines.append(f"{_LABELS[key]}: {v}")
        if passport:
            after = [f"{_LABELS[k]}: {(apartment.get(k) or '').strip()}" for k in AFTER_FIELDS
                     if (apartment.get(k) or "").strip()]
            if after:
                lines.append("Паспорт гостя проверен и гость на месте, теперь можно сообщать и это:")
                lines.extend(after)
        else:
            lines.append(BEFORE_PASSPORT)
        lines.append("Используй эти сведения о квартире, когда гость о них спрашивает. Не придумывай того, чего здесь "
                     "нет (коды, адреса, пароли, правила): если нужного нет, скажи, что уточнишь, и позови менеджера.")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def address_line(apartment: dict | None) -> str:
    """'Адрес: ул. Ленина 17, код домофона 15В, этаж 5, квартира 57.' from the non-empty parts only; '' if none."""
    a = apartment or {}
    parts = [("Адрес: " if k == "address" else label + " ") + str(a.get(k)).strip()
             for k, label in (("address", ""), ("intercom", "код домофона"), ("floor", "этаж"), ("flat_number", "квартира"))
             if str(a.get(k) or "").strip()]
    if not parts:
        return ""
    if not (a.get("address") or "").strip():
        parts[0] = parts[0][0].upper() + parts[0][1:]
    return ", ".join(parts) + "."


def live_values(apartment: dict | None, passport: bool = False) -> dict:
    """Values for the scheme's live data (only the ids the scheme declares are used): the "before" fields always, the
    "after" ones (checkin, wifi, codes, after_notes) only once the passport is accepted."""
    if not apartment:
        return {}
    out = {"apartment": apartment.get("name") or "", "apartment_address": apartment.get("address") or "",
           "address_line": address_line(apartment)}
    for key in BEFORE_FIELDS + (AFTER_FIELDS if passport else ()):
        out[key] = apartment.get(key) or ""
    return out


def _empty() -> dict:
    return {"general": "", "general_after": "", "apartments": []}


class Apartments:
    """Thread-safe store of the owner's apartments. The file is re-read when someone changed it by hand."""

    def __init__(self, folder: Path | str):
        self.path = Path(folder) / "apartments.json"
        self._lock = threading.RLock()
        self._stamp = None
        self.error = ""                 # the file exists but cannot be read: nothing is saved over it
        self._set(_empty(), [], [])

    # ---------- file ----------
    def _set(self, data: dict, bad: list, warnings: list) -> None:
        self._data, self._bad, self.warnings = data, bad, warnings
        index, items = [], {}
        for a in data["apartments"]:
            if not a.get("active", True):
                continue
            phrases = [parse_address(p) for p in [a.get("address")] + list(a.get("aliases") or []) if p]
            index.append((a, phrases))
            for i in a["avito_item_ids"]:
                items.setdefault(i, []).append(a)
        self._index, self._items = index, items

    def _reload(self) -> None:
        try:
            st = self.path.stat()
        except OSError:
            if self._stamp is not None or self.error:
                self._stamp, self.error = None, ""
                self._set(_empty(), [], [])
            return
        stamp = (st.st_mtime_ns, st.st_size)
        if stamp == self._stamp:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8") or "{}")
            if not isinstance(raw, dict):
                raise ValueError("it is not a JSON object")
            general = raw.get("general") or ""
            general_after = raw.get("general_after") or ""
            if not isinstance(general, str) or not isinstance(general_after, str):
                raise ValueError("general and general_after must be text")
            entries = raw.get("apartments") or []
            if not isinstance(entries, list):
                raise ValueError("apartments must be a list")
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            self._set(_empty(), [], [])
            self.error = f"{self.path} cannot be read ({exc}); fix the file or remove it"
            self._stamp = stamp
            return
        apts, bad, warnings, seen = [], [], [], set()
        for n, entry in enumerate(entries, 1):
            try:
                apt = clean_apartment(entry)
            except ValueError as exc:
                name = entry.get("name") if isinstance(entry, dict) else ""
                warnings.append(f"apartment #{n} {name!r} is skipped: {exc}. Fix it in {self.path.name}.")
                bad.append(entry)
                continue
            raw_id = str(entry.get("id") or "")
            if not ID_RE.match(raw_id) or raw_id in RESERVED_IDS or raw_id in seen:
                # a stable id from the entry itself, so it does not change on every reload; saved with the next change
                digest = hashlib.sha1(json.dumps([n, entry], ensure_ascii=False, sort_keys=True).encode("utf-8"))
                new_id = "a" + digest.hexdigest()[:11]
                warnings.append(f"apartment '{apt['name']}' had a missing, reserved or repeated id {raw_id!r}: "
                                f"it is now {new_id}")
                raw_id = new_id
            seen.add(raw_id)
            apt["id"] = raw_id
            apts.append(apt)
        for w in warnings:
            print("apartments: " + w, file=sys.stderr)
        self.error = ""
        self._set({"general": general, "general_after": general_after, "apartments": apts}, bad, warnings)
        self._stamp = stamp

    def _save(self, data: dict) -> None:
        if self.error:
            raise ValueError(self.error)
        out = {**data, "apartments": data["apartments"] + self._bad}     # broken entries are kept for the owner to fix
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".apartments-", suffix=".tmp", dir=str(self.path.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            for attempt in range(REPLACE_TRIES):
                try:
                    os.replace(tmp, self.path)
                    tmp = None
                    break
                except OSError:                # Windows: antivirus or OneDrive holds the file for a moment
                    if attempt == REPLACE_TRIES - 1:
                        raise
                    time.sleep(0.1 * (attempt + 1))
        except OSError as exc:
            raise SaveError(f"the apartments could not be saved to {self.path} ({exc.strerror or exc}). Another "
                            "program (antivirus, OneDrive) may be holding the file: try again in a moment.") from None
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        self._set(data, self._bad, self.warnings)
        st = self.path.stat()
        self._stamp = (st.st_mtime_ns, st.st_size)

    # ---------- reading ----------
    def get(self) -> dict:
        with self._lock:
            self._reload()
            return {**copy.deepcopy(self._data), "warnings": list(self.warnings)}

    def all(self) -> list[dict]:
        with self._lock:
            self._reload()
            return copy.deepcopy(self._data["apartments"])

    def general(self) -> str:
        with self._lock:
            self._reload()
            return self._data["general"]

    def general_after(self) -> str:
        with self._lock:
            self._reload()
            return self._data["general_after"]

    def find(self, apartment_id) -> dict | None:
        with self._lock:
            self._reload()
            for a in self._data["apartments"]:
                if a["id"] == apartment_id:
                    return copy.deepcopy(a)
        return None

    # ---------- changing ----------
    def _working(self) -> dict:
        self._reload()
        return copy.deepcopy(self._data)

    def _check_item_ids(self, apts: list[dict], apt: dict) -> None:
        mine = set(apt["avito_item_ids"])
        for other in apts:
            if other["id"] != apt["id"]:
                both = mine & set(other["avito_item_ids"])
                if both:
                    raise ValueError(f"Avito item {sorted(both)[0]} is already on the apartment '{other['name']}'")

    def create(self, fields: dict) -> dict:
        with self._lock:
            data = self._working()
            if len(data["apartments"]) >= MAX_APARTMENTS:
                raise ValueError(f"at most {MAX_APARTMENTS} apartments")
            apt = clean_apartment(fields)
            apt["id"] = uuid.uuid4().hex[:12]
            self._check_item_ids(data["apartments"], apt)
            data["apartments"].append(apt)
            self._save(data)
            return copy.deepcopy(apt)

    def update(self, apartment_id: str, fields: dict) -> dict:
        with self._lock:
            data = self._working()
            for i, old in enumerate(data["apartments"]):
                if old["id"] == apartment_id:
                    apt = clean_apartment(fields, old)
                    apt["id"] = old["id"]
                    self._check_item_ids(data["apartments"], apt)
                    data["apartments"][i] = apt
                    self._save(data)
                    return copy.deepcopy(apt)
        raise KeyError(apartment_id)

    def delete(self, apartment_id: str) -> None:
        with self._lock:
            data = self._working()
            left = [a for a in data["apartments"] if a["id"] != apartment_id]
            if len(left) == len(data["apartments"]):
                raise KeyError(apartment_id)
            data["apartments"] = left
            self._save(data)

    def set_settings(self, general=None, general_after=None) -> dict:
        """The general instructions before and/or after the passport (None = unchanged)."""
        texts = {"general": general, "general_after": general_after}
        for key, text in texts.items():
            if text is None:
                continue
            if not isinstance(text, str):
                raise ValueError("general instructions must be text")
            texts[key] = text = text.strip()
            if len(text) > MAX_TEXT:
                raise ValueError(f"general instructions are too long: at most {MAX_TEXT} characters (now {len(text)})")
        with self._lock:
            data = self._working()
            for key, text in texts.items():
                if text is not None:
                    data[key] = text
            self._save(data)
            return {"general": data["general"], "general_after": data["general_after"]}

    def set_general(self, text) -> str:
        return self.set_settings(general="" if text is None else text)["general"]

    def change_all(self, change, before_save=None):
        """All or nothing: change(data) edits a copy of the whole list ({"general", "general_after", "apartments"})
        and returns anything. Every apartment is checked again (fields, unique ids, Avito items on one apartment
        only); one error raises ValueError and nothing is saved. before_save(old_data) runs just before the save
        (the assistant keeps its rollback copy there). Returns (old_data, new_data, result)."""
        with self._lock:
            data = self._working()
            old = copy.deepcopy(data)
            result = change(data)
            for key in ("general", "general_after"):
                text = data.get(key) or ""
                if not isinstance(text, str):
                    raise ValueError(f"{key} must be text")
                if len(text.strip()) > MAX_TEXT:
                    raise ValueError(f"{key} is too long: at most {MAX_TEXT} characters")
                data[key] = text.strip()
            apts, seen = [], set()
            if not isinstance(data.get("apartments"), list):
                raise ValueError("apartments must be a list")
            if len(data["apartments"]) > MAX_APARTMENTS:
                raise ValueError(f"at most {MAX_APARTMENTS} apartments")
            for entry in data["apartments"]:
                apt = clean_apartment(entry)
                apt_id = str(entry.get("id") or "")
                if not ID_RE.match(apt_id) or apt_id in RESERVED_IDS or apt_id in seen:
                    raise ValueError(f"apartment '{apt['name']}' has a missing, reserved or repeated id {apt_id!r}")
                seen.add(apt_id)
                apt["id"] = apt_id
                apts.append(apt)
            for apt in apts:
                self._check_item_ids(apts, apt)
            new = {"general": data["general"], "general_after": data["general_after"], "apartments": apts}
            if before_save:
                before_save(old)
            self._save(new)
            return old, copy.deepcopy(new), result

    # ---------- which apartment a chat is about ----------
    def match(self, context: dict | None) -> tuple[dict | None, str]:
        """(apartment, how): how is 'manual', 'avito_item', 'address' or '' (no match)."""
        ctx = context or {}
        with self._lock:
            self._reload()
            index, items = self._index, self._items
        manual = ctx.get("apartment_id")
        if manual:
            for a, _ in index:
                if a["id"] == manual:
                    return copy.deepcopy(a), "manual"
        listing = ctx.get("listing") or {}
        item = listing.get("item_id")
        if item not in (None, ""):
            try:
                hits = items.get(_item_id(item)) or []
            except ValueError:
                hits = []
            if len(hits) == 1:
                return copy.deepcopy(hits[0]), "avito_item"
        address = listing.get("address") or ""
        if not address:
            # only without the chat's own listing: the operator's Debt lookup may be about another booking
            address = (((ctx.get("realty") or {}).get("query") or {}).get("address")) or ""
        target = parse_address(address)
        if not (target[0] or target[1]):
            return None, ""
        best, best_score = [], 0
        for a, phrases in index:
            score = max([_score(p, target) for p in phrases] or [0])
            if score > best_score:
                best, best_score = [a], score
            elif score and score == best_score:
                best.append(a)
        if len(best) == 1:
            return copy.deepcopy(best[0]), "address"
        return None, ""
