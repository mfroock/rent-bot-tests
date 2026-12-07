"""Qwen as the owner's helper: change the apartments with a prompt, roll back, and ask about this app's API.

Changes come as a list of operations (from Qwen in the Owner page, or from any AI through the MCP server, see mcp.py):
  {"op": "create", "fields": {...}}
  {"op": "update", "id": "<id>", "fields": {...}, "append": {"<text field>": "text added at the end"}}
  {"op": "update_all", "fields": {...}, "append": {...}, "ids": [...] (optional: only these), "only_active": bool}
  {"op": "set_general", "general": "...", "general_after": "..."}
  {"op": "delete", "id": "<id>"}
Fields: see apartments.FIELDS (no other field exists; an unknown one is an error, so nothing is invented).

Safety:
  - all or nothing: one wrong operation = nothing changes, the error says which one;
  - before every change the whole list is copied to <data>/apartment_history/ (the last HISTORY_KEEP copies):
    "Roll back" puts any copy back, and that itself is copied first, so a rollback can be undone too;
  - a delete is NEVER done by the AI: it becomes a pending request that the owner confirms or denies in the
    Owner page window ("After your prompt this will delete ..."). Pending requests expire after PENDING_TTL.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from .apartments import FIELDS, TEXT_FIELDS, MAX_TEXT

HISTORY_KEEP = 100
PENDING_TTL = 1800
MAX_OPS = 1000
MAX_PROMPT = 4000
CONTEXT_LIMIT = 60_000          # characters of apartment data put in Qwen's prompt; above it long texts are cut
CUT_TEXT = 300
CUT_MARK = " …[cut]"
EDITABLE = tuple(f for f in FIELDS if f != "id")
OPS = ("create", "update", "update_all", "set_general", "delete")
SNAP_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9]{6}[0-9a-f]{2}$")     # sorts by time


class AssistantError(ValueError):
    """A plan or request that cannot be done; nothing was changed."""


class NeedsConfirm(AssistantError):
    """A rollback would remove apartments: the owner must confirm with their names in front of them."""
    def __init__(self, removes: list[dict]):
        self.removes = removes
        super().__init__("this rollback removes apartments added later: " + ", ".join(a["name"] for a in removes)
                         + ". Confirm to go on.")


# ---------- rollback copies ----------
class History:
    def __init__(self, folder: Path | str):
        self.folder = Path(folder)
        self._lock = threading.Lock()

    def save(self, data: dict, label: str, source: str) -> str:
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            now = dt.datetime.now()
            snap_id = now.strftime("%Y%m%d-%H%M%S-%f") + uuid.uuid4().hex[:2]
            entry = {"id": snap_id, "time": now.isoformat(timespec="seconds"), "label": label[:300],
                     "source": source, "count": len(data.get("apartments") or []), "data": data}
            tmp = self.folder / (snap_id + ".tmp")
            tmp.write_text(json.dumps(entry, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.folder / (snap_id + ".json"))
            for old in sorted(self.folder.glob("*.json"))[:-HISTORY_KEEP]:
                try:
                    old.unlink()
                except OSError:
                    pass
            return snap_id

    def list(self) -> list[dict]:
        out = []
        for f in sorted(self.folder.glob("*.json"), reverse=True) if self.folder.is_dir() else []:
            try:
                e = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(e, dict) and isinstance(e.get("data"), dict):
                out.append({k: e.get(k) for k in ("id", "time", "label", "source", "count")})
        return out

    def load(self, snap_id: str) -> dict:
        if not isinstance(snap_id, str) or not SNAP_RE.match(snap_id):
            raise AssistantError("unknown rollback point")
        f = self.folder / (snap_id + ".json")
        try:
            entry = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise AssistantError("this rollback point is gone (only the last %d are kept)" % HISTORY_KEEP) from None
        if not isinstance(entry, dict) or not isinstance(entry.get("data"), dict) \
                or not isinstance(entry["data"].get("apartments", []), list):
            raise AssistantError("this rollback point is damaged and cannot be used")
        return entry


# ---------- operations ----------
def _fields(op: dict, n: int, key: str = "fields") -> dict:
    value = op.get(key) or {}
    if not isinstance(value, dict):
        raise AssistantError(f"operation {n}: '{key}' must be an object")
    allowed = TEXT_FIELDS if key == "append" else EDITABLE
    for k in value:
        if k not in allowed:
            raise AssistantError(f"operation {n}: unknown field '{k}'. Apartments only have: {', '.join(allowed)}")
    return value


def _apply_fields(apt: dict, fields: dict, append: dict) -> None:
    for k, v in fields.items():
        apt[k] = v
    for k, v in append.items():
        if not isinstance(v, str):
            raise AssistantError(f"append.{k} must be text")
        old = (apt.get(k) or "").rstrip()
        apt[k] = (old + "\n" + v.strip()) if old else v.strip()


def _diff(old: dict | None, new: dict | None) -> dict:
    keys = [k for k in EDITABLE if (old or {}).get(k) != (new or {}).get(k)]
    return {k: {"old": (old or {}).get(k), "new": (new or {}).get(k)} for k in keys}


def check_ops(ops) -> list[dict]:
    if not isinstance(ops, list):
        raise AssistantError("operations must be a list")
    if len(ops) > MAX_OPS:
        raise AssistantError(f"at most {MAX_OPS} operations at once")
    for n, op in enumerate(ops, 1):
        if not isinstance(op, dict) or op.get("op") not in OPS:
            raise AssistantError(f"operation {n}: 'op' must be one of {', '.join(OPS)}")
        if op["op"] in ("update", "delete") and not isinstance(op.get("id"), str):
            raise AssistantError(f"operation {n}: 'id' must be an apartment id (text)")
        ids = op.get("ids")
        if op["op"] == "update_all" and ids is not None and not (isinstance(ids, list) and all(isinstance(i, str) for i in ids)):
            raise AssistantError(f"operation {n}: 'ids' must be a list of apartment ids")
    return ops


class Assistant:
    def __init__(self, apartments, client, data_dir: Path | str):
        self.apartments, self.client = apartments, client
        self.history = History(Path(data_dir) / "apartment_history")
        self._pending: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ----- run a list of operations (Qwen's plan, or an MCP call) -----
    def run_ops(self, ops, label: str = "", source: str = "qwen") -> dict:
        """Creates/updates/set_general are applied together (or none); deletes become one pending request."""
        check_ops(ops)
        deletes = [op for op in ops if op["op"] == "delete"]
        changes = [op for op in ops if op["op"] != "delete"]
        snap = {}

        def change(data: dict) -> list[dict]:
            done = []
            by_id = {a["id"]: a for a in data["apartments"]}
            for n, op in enumerate(ops, 1):
                kind = op["op"]
                if kind == "delete":
                    if op.get("id") not in by_id:
                        raise AssistantError(f"operation {n}: no apartment with id {op.get('id')!r} to delete")
                    continue
                if kind == "set_general":
                    for key in ("general", "general_after"):
                        if key in op:
                            if not isinstance(op[key], str) or len(op[key]) > MAX_TEXT:
                                raise AssistantError(f"operation {n}: {key} must be text of at most {MAX_TEXT} characters")
                            done.append({"op": kind, "name": "instructions for all apartments",
                                         "changes": {key: {"old": data[key], "new": op[key].strip()}}})
                            data[key] = op[key]
                    continue
                fields, append = _fields(op, n), _fields(op, n, "append")
                if kind == "create":
                    apt = {"id": uuid.uuid4().hex[:12], "name": "", "address": "", "aliases": [], "avito_item_ids": [],
                           **{k: "" for k in TEXT_FIELDS}, "active": True}
                    _apply_fields(apt, fields, append)
                    data["apartments"].append(apt)
                    by_id[apt["id"]] = apt
                    done.append({"op": kind, "id": apt["id"], "new": apt})
                    continue
                if kind == "update":
                    if op.get("id") not in by_id:
                        raise AssistantError(f"operation {n}: no apartment with id {op.get('id')!r}")
                    targets = [by_id[op["id"]]]
                else:                                                       # update_all
                    ids = op.get("ids")
                    if ids is not None and (not isinstance(ids, list) or any(i not in by_id for i in ids)):
                        raise AssistantError(f"operation {n}: 'ids' must list existing apartment ids")
                    targets = [a for a in data["apartments"] if (ids is None or a["id"] in ids)
                               and (not op.get("only_active") or a.get("active", True))]
                    if "name" in fields or "avito_item_ids" in fields:
                        raise AssistantError(f"operation {n}: name and Avito item ids differ per apartment: "
                                             "change them with 'update', one apartment at a time")
                for apt in targets:
                    before = copy.deepcopy(apt)
                    _apply_fields(apt, fields, append)
                    done.append({"op": "update", "id": apt["id"], "old": before, "new": apt})
            return done

        def keep(old: dict) -> None:
            snap["id"] = self.history.save(old, label or "Qwen change", source)

        applied = []
        if changes:
            try:
                _, new, done = self.apartments.change_all(change, before_save=keep)
            except AssistantError:
                raise
            except ValueError as exc:                     # clean_apartment / Avito item checks
                raise AssistantError(str(exc)) from None
            final = {a["id"]: a for a in new["apartments"]}
            for d in done:
                if "id" in d:
                    after = final.get(d["id"])
                    item = {"op": d["op"], "id": d["id"], "name": (after or d["new"])["name"],
                            "changes": _diff(d.get("old") if d["op"] == "update" else None, after)}
                    if d["op"] == "create" or item["changes"]:
                        applied.append(item)
                else:
                    applied.append(d)
        else:
            current = {a["id"] for a in self.apartments.all()}
            for n, op in enumerate(deletes, 1):
                if op.get("id") not in current:
                    raise AssistantError(f"delete {n}: no apartment with id {op.get('id')!r}")
        pending = self._add_pending(deletes, label, source) if deletes else None
        warnings = [f"{c.get('name')}: {k} is now empty" for c in applied for k, v in (c.get("changes") or {}).items()
                    if v.get("old") and v.get("new") in ("", [], None)]
        return {"applied": applied, "snapshot": snap.get("id"), "pending": pending, "warnings": warnings}

    # ----- deletes wait for the owner -----
    def _add_pending(self, deletes: list[dict], label: str, source: str) -> dict:
        names = {a["id"]: a["name"] for a in self.apartments.all()}
        ids = list(dict.fromkeys(op["id"] for op in deletes))
        item = {"id": uuid.uuid4().hex[:12], "created": time.time(), "label": label[:300], "source": source,
                "apartments": [{"id": i, "name": names.get(i, i)} for i in ids]}
        with self._lock:
            self._expire()
            self._pending[item["id"]] = item
        return self._public(item)

    def _expire(self) -> None:
        now = time.time()
        for k in [k for k, v in self._pending.items() if now - v["created"] > PENDING_TTL]:
            del self._pending[k]

    @staticmethod
    def _public(item: dict) -> dict:
        return {"id": item["id"], "label": item["label"], "source": item["source"], "apartments": item["apartments"],
                "expires_in": max(0, int(PENDING_TTL - (time.time() - item["created"])))}

    def pending(self) -> list[dict]:
        names = {a["id"]: a["name"] for a in self.apartments.all()}       # today's names, not those of the request
        with self._lock:
            self._expire()
            items = list(self._pending.values())
        out = []
        for v in items:
            p = self._public(v)
            p["apartments"] = [{"id": a["id"], "name": names[a["id"]]} for a in v["apartments"] if a["id"] in names]
            if p["apartments"]:
                out.append(p)
        return out

    def decide(self, pending_id: str, approve: bool) -> dict:
        with self._lock:
            self._expire()
            item = self._pending.get(str(pending_id or ""))
            if item is None:
                raise AssistantError("this delete request is gone (already decided or expired)")
            if item.get("busy"):
                raise AssistantError("this delete request is being decided right now")
            item["busy"] = True
        try:
            out = self._decide(item, approve)
        except BaseException:
            item["busy"] = False                       # save failed: the request stays, the owner can try again
            raise
        with self._lock:
            self._pending.pop(item["id"], None)
        return out

    def _decide(self, item: dict, approve: bool) -> dict:
        if not approve:
            return {"deleted": [], "snapshot": None}
        ids = {a["id"] for a in item["apartments"]}
        snap = {}

        def change(data: dict):
            gone = [a for a in data["apartments"] if a["id"] in ids]
            data["apartments"] = [a for a in data["apartments"] if a["id"] not in ids]
            return [{"id": a["id"], "name": a["name"]} for a in gone]

        def keep(old: dict) -> None:
            snap["id"] = self.history.save(old, "before delete: " + ", ".join(a["name"] for a in item["apartments"]),
                                           item["source"])

        try:
            _, _, gone = self.apartments.change_all(change, before_save=keep)
        except AssistantError:
            raise
        except ValueError as exc:
            raise AssistantError(str(exc)) from None
        return {"deleted": gone, "snapshot": snap.get("id")}

    # ----- rollback -----
    def rollback(self, snap_id: str, confirm_removes: bool = False) -> dict:
        """Apartments that exist now but not in the copy would disappear: then nothing happens unless
        confirm_removes is true (the owner saw their names), like any delete."""
        entry = self.history.load(snap_id)
        target = entry["data"]
        keep_ids = {a.get("id") for a in target.get("apartments", []) if isinstance(a, dict)}
        removes = [{"id": a["id"], "name": a["name"]} for a in self.apartments.all() if a["id"] not in keep_ids]
        if removes and not confirm_removes:
            raise NeedsConfirm(removes)
        snap = {}

        def change(data: dict) -> None:
            data.clear()
            data.update(copy.deepcopy({"general": target.get("general", ""), "general_after": target.get("general_after", ""),
                                       "apartments": target.get("apartments", [])}))

        def keep(old: dict) -> None:
            snap["id"] = self.history.save(old, f"before rollback to {entry.get('time')}", "rollback")

        try:
            self.apartments.change_all(change, before_save=keep)
        except ValueError as exc:
            raise AssistantError(f"this copy cannot be put back: {exc}") from None
        return {"restored": entry.get("id"), "time": entry.get("time"), "count": entry.get("count"), "snapshot": snap.get("id")}

    # ----- Qwen -----
    def _ask(self, system: str, user: str) -> str:
        if self.client is None:
            raise AssistantError("Qwen is not set up (no AI client)")
        from workflow_builder.llm import LLMError
        try:
            return self.client.complete([{"role": "system", "content": system}, {"role": "user", "content": user}])
        except LLMError as exc:
            raise AssistantError(f"Qwen did not answer: {exc}. Is Ollama running?") from None

    def plan(self, prompt: str) -> dict:
        """The owner's prompt -> Qwen's plan -> applied (one retry when the plan is not valid)."""
        prompt = _prompt(prompt)
        system = apartments_system(self.apartments.get())
        raw = self._ask(system, prompt)
        try:
            plan = parse_json(raw)
            ops = check_ops(plan.get("operations") or [])
            result = self.run_ops(ops, label=prompt, source="qwen")
        except AssistantError as exc:
            raw = self._ask(system, f"{prompt}\n\nYour previous answer could not be used: {exc}\n"
                                    f"Previous answer:\n{raw[:3000]}\n\nAnswer again with valid JSON only.")
            plan = parse_json(raw)
            ops = check_ops(plan.get("operations") or [])
            result = self.run_ops(ops, label=prompt, source="qwen")
        answer = plan.get("answer")
        return {"answer": answer if isinstance(answer, str) else "", "operations": ops, **result}

    def ask_api(self, question: str, spec: dict) -> dict:
        question = _prompt(question)
        return {"answer": self._ask(api_system(spec), question)}


def _prompt(text) -> str:
    if not isinstance(text, str) or not text.strip():
        raise AssistantError("write a prompt")
    if len(text) > MAX_PROMPT:
        raise AssistantError(f"the prompt is too long: at most {MAX_PROMPT} characters")
    return text.strip()


def parse_json(raw: str) -> dict:
    """Qwen's answer -> the JSON object in it (thinking, ```json fences and text around it are dropped)."""
    text = re.split(r"</think>", raw or "", flags=re.I)[-1]          # same as workflow_builder.generator.strip_think
    text = re.sub(r"<think>.*", "", text, flags=re.S | re.I).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise AssistantError("Qwen's answer has no JSON object")
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise AssistantError(f"Qwen's answer is not valid JSON ({exc.msg})") from None
    if not isinstance(data, dict):
        raise AssistantError("Qwen's answer must be a JSON object")
    return data


def _compact(data: dict) -> tuple[str, bool]:
    view = {"general": data.get("general", ""), "general_after": data.get("general_after", ""),
            "apartments": data.get("apartments", [])}
    text = json.dumps(view, ensure_ascii=False)
    if len(text) <= CONTEXT_LIMIT:
        return text, False
    short = copy.deepcopy(view)
    for a in short["apartments"]:
        for k in TEXT_FIELDS:
            if len(a.get(k) or "") > CUT_TEXT:
                a[k] = a[k][:CUT_TEXT] + CUT_MARK
    return json.dumps(short, ensure_ascii=False)[:CONTEXT_LIMIT * 2], True


APARTMENTS_SYSTEM = """You help an apartment owner (short-term rentals on Avito) edit the list of apartments that their guest chat bot uses.
Answer with ONE JSON object and nothing else:
{"answer": "short text for the owner in the owner's language: what you did, or the answer to the question",
 "operations": [ ... ]}

Operations:
  {"op": "create", "fields": {"name": "...", "address": "...", ...}}
  {"op": "update", "id": "<existing id>", "fields": {...}, "append": {"<text field>": "text to add at the end"}}
  {"op": "update_all", "fields": {...}, "append": {...}, "ids": ["<id>", ...] (leave out = every apartment), "only_active": true|false}
  {"op": "set_general", "general": "...", "general_after": "..."}   (instructions for ALL apartments, before/after passport)
  {"op": "delete", "id": "<existing id>"}   (the app asks the owner to confirm; you cannot delete by yourself)

Fields of an apartment (no other fields exist, never invent one such as price):
  name, address (text); aliases (list of other names / spellings of the address); avito_item_ids (list of Avito listing numbers);
  BEFORE the passport, may be told to any guest: intercom (door code), floor, flat_number, capacity (max guests), amenities, directions, parking, rules, before_notes;
  AFTER the passport is accepted: checkin, wifi, codes, after_notes;
  private_notes (owner's own notes, never told to guests); active (true/false).
Rules:
  - use only ids from the data below; for a new apartment leave out the id;
  - "fields" REPLACES a value; to add a line and keep the old text use "append";
  - change only what the owner asked; if they only ask a question, "operations" is [];
  - when something is unclear, do not guess: operations [] and ask in "answer";
  - door codes and Wi-Fi passwords go to "codes" / "wifi", never to the BEFORE fields.
"""


def apartments_system(data: dict) -> str:
    text, cut = _compact(data)
    note = (f"\nLong texts are shortened and end with '{CUT_MARK.strip()}': never copy such a text back in 'fields', "
            "use 'append' to add to it.") if cut else ""
    return APARTMENTS_SYSTEM + note + "\nCurrent data:\n" + text


API_SYSTEM = """You explain the HTTP API of the owner's rental inbox app (it runs at http://127.0.0.1:18090).
Below is every method of the app (OpenAPI, shortened). Answer in the owner's language.
When asked whether a method exists: say yes or no plainly, name the method and path, what it does, the body,
the headers it needs, and give a short curl example and a JavaScript fetch example. If no method does it, say so
and name the closest one. Never invent methods that are not in the list.
Endpoints marked [owner] need the header X-Owner-Password when an owner password is set.
"""


def api_system(spec: dict) -> str:
    lines = []
    for path, methods in (spec.get("paths") or {}).items():
        for method, op in methods.items():
            if method == "parameters":
                continue
            owner = " [owner]" if op.get("security") else ""
            line = f"{method.upper()} {path}{owner} - {op.get('summary', '')}"
            desc = op.get("description")
            if desc:
                line += f" ({desc})"
            body = (((op.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("example")
            if body is not None:
                line += " body: " + json.dumps(body, ensure_ascii=False)
            lines.append(line)
    return API_SYSTEM + "\n" + "\n".join(lines)
