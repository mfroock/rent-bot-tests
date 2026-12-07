"""MCP server (stdio) for Qwen or any AI client: read and change the owner's apartments, and look up the app's API.

    python -m inbox mcp                (the inbox app must be running: start.bat)

It talks to the running inbox over HTTP (INBOX_URL, default http://127.0.0.1:18090), with the owner password from
INBOX_OWNER_PASSWORD when one is set. So every change is checked, all or nothing, and copied for rollback first.
Deletes are never done by the AI: delete_apartments only asks, and the owner confirms or denies it in the Owner page.
Rollback is not a tool either (it can remove apartments added later): the owner does it in Owner -> ✦ Qwen.

Client config (Qwen Code ~/.qwen/settings.json, LM Studio mcp.json, Claude Desktop, ...):
  {"mcpServers": {"rent-apartments": {"command": "python", "args": ["-m", "inbox", "mcp"],
                                      "cwd": "C:\\\\path\\\\to\\\\operator_chat",
                                      "env": {"INBOX_OWNER_PASSWORD": "..."}}}}
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

PROTOCOL_VERSION = "2025-06-18"
FIELDS_HELP = ("Fields: name, address, aliases (list), avito_item_ids (list), intercom, floor, flat_number, capacity (max guests), amenities, directions, parking, rules, before_notes "
               "(may be told to any guest), checkin, wifi, codes, after_notes (only after the passport), private_notes "
               "(never told), active (bool). No other fields exist.")
_OBJ = {"type": "object"}

TOOLS = [
    {"name": "list_apartments", "description": "All apartments (id, name, address, active) and how many there are.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_apartment", "description": "Every field of one apartment.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
    {"name": "get_general", "description": "The instructions for all apartments (before and after the passport).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "change_apartments",
     "description": "Add or change apartments, all or nothing (one error = nothing changes). A rollback copy is kept. "
                    "ops: {op:'create', fields}, {op:'update', id, fields, append}, "
                    "{op:'update_all', fields, append, ids?, only_active?}, {op:'set_general', general?, general_after?}. "
                    "'fields' replaces values, 'append' adds a line to a text field. " + FIELDS_HELP,
     "inputSchema": {"type": "object", "properties": {
         "ops": {"type": "array", "items": _OBJ},
         "label": {"type": "string", "description": "what the owner asked, shown in the rollback list"}},
         "required": ["ops"]}},
    {"name": "delete_apartments",
     "description": "ASK to delete apartments. Nothing is deleted now: the owner sees a window in the Owner page and "
                    "confirms or denies. Tell the owner to look there.",
     "inputSchema": {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": "string"}},
                                                       "reason": {"type": "string"}}, "required": ["ids"]}},
    {"name": "list_rollback_points", "description": "Copies kept before each change (newest first).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "api_methods",
     "description": "Every HTTP method of the inbox app (OpenAPI). Use it to answer 'does my app have a method ...?' "
                    "with the path, body and an example. 'search' filters by words.",
     "inputSchema": {"type": "object", "properties": {"search": {"type": "string"}}}},
]


class InboxError(Exception):
    pass


class Inbox:
    def __init__(self, url: str | None = None, password: str | None = None):
        self.url = (url or os.environ.get("INBOX_URL") or "http://127.0.0.1:18090").rstrip("/")
        self.password = os.environ.get("INBOX_OWNER_PASSWORD", "") if password is None else password

    def call(self, method: str, path: str, body=None):
        headers = {"Content-Type": "application/json"}
        if self.password:
            headers["X-Owner-Password"] = urllib.parse.quote(self.password)
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                msg = json.loads(exc.read().decode("utf-8")).get("error")
            except (ValueError, AttributeError):
                msg = None
            raise InboxError(msg or f"HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise InboxError(f"the inbox app is not running at {self.url} ({exc}). Start it with start.bat.") from None


def call_tool(inbox: Inbox, name: str, args: dict):
    if name == "list_apartments":
        d = inbox.call("GET", "/api/apartments")
        return {"count": len(d["apartments"]),
                "apartments": [{k: a.get(k) for k in ("id", "name", "address", "active")} for a in d["apartments"]]}
    if name == "get_apartment":
        d = inbox.call("GET", "/api/apartments")
        for a in d["apartments"]:
            if a["id"] == args.get("id"):
                return a
        raise InboxError(f"no apartment with id {args.get('id')!r}")
    if name == "get_general":
        d = inbox.call("GET", "/api/apartments")
        return {"general": d.get("general", ""), "general_after": d.get("general_after", "")}
    if name == "change_apartments":
        ops = args.get("ops")
        if isinstance(ops, list) and any(isinstance(o, dict) and o.get("op") == "delete" for o in ops):
            raise InboxError("deletes are not done here: use delete_apartments (the owner confirms them)")
        return inbox.call("POST", "/api/assistant/ops", {"ops": ops, "label": str(args.get("label") or "MCP change"),
                                                         "source": "mcp"})
    if name == "delete_apartments":
        ids = args.get("ids")
        if not isinstance(ids, list) or not ids:
            raise InboxError("ids must be a non-empty list")
        d = inbox.call("POST", "/api/assistant/ops", {"ops": [{"op": "delete", "id": i} for i in ids],
                                                      "label": str(args.get("reason") or "MCP delete"), "source": "mcp"})
        return {"deleted": [], "waiting_for_owner": d.get("pending"),
                "note": "Nothing is deleted yet. The owner must press Delete or Deny in the Owner page."}
    if name == "list_rollback_points":
        return inbox.call("GET", "/api/assistant/history")
    if name == "api_methods":
        spec = inbox.call("GET", "/api/openapi.json")
        words = [w for w in str(args.get("search") or "").lower().split() if w]
        out = []
        for path, methods in spec["paths"].items():
            for m, op in methods.items():
                item = {"method": m.upper(), "path": path, "summary": op.get("summary"), "description": op.get("description"),
                        "owner_password": bool(op.get("security")),
                        "body_example": (((op.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("example")}
                text = json.dumps(item, ensure_ascii=False).lower()
                if all(w in text for w in words):
                    out.append(item)
        return {"base_url": inbox.url, "methods": out}
    raise InboxError(f"unknown tool '{name}'")


def handle(msg: dict, inbox: Inbox) -> dict | None:
    method, req_id = msg.get("method"), msg.get("id")
    if req_id is None:
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": req_id, "result": {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
            "serverInfo": {"name": "rent-apartments", "version": "1.0"},
            "instructions": "Call list_apartments first and use only ids from it. Change with change_apartments "
                            "(all or nothing, rollback kept). You cannot delete: delete_apartments asks the owner."}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        name, args = params.get("name"), params.get("arguments") or {}
        try:
            out = call_tool(inbox, name, args if isinstance(args, dict) else {})
            return {"jsonrpc": "2.0", "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=1)}]}}
        except InboxError as exc:
            return {"jsonrpc": "2.0", "id": req_id, "result": {"isError": True, "content": [{"type": "text", "text": str(exc)}]}}
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"method not found: {method}"}}


def main() -> int:
    inbox = Inbox()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            resp = handle(msg, inbox) if isinstance(msg, dict) else \
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        except Exception as exc:  # keep the server alive
            resp = {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None,
                    "error": {"code": -32603, "message": f"internal error: {exc}"}}
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
