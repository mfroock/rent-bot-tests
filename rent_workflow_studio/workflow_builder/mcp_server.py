"""MCP server (stdio, standard library only) that exposes a scheme file as tools for an AI.

The AI reads the guest's message, decides which event happened and calls `fire_event`.
The state machine decides whether that event is allowed. Case states are kept in a JSON file.
Guards: the AI passes facts such as {"passport_received": true}; a guard passes when its id is true in the facts.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from .runtime import StateMachine, WorkflowError
from .store import load_scheme

PROTOCOL_VERSION = "2025-06-18"
_ID = {"type": "string", "description": "Case id, for example a booking id or chat id"}

TOOLS = [
    {"name": "describe_workflow",
     "description": "Describe the whole workflow: states, events (with descriptions), guards, actions and timers. Call this first to learn which events exist.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "start_case",
     "description": "Create a new case in the initial state. Returns the state, the allowed events, the actions to run on entering it and the timers to schedule.",
     "inputSchema": {"type": "object", "properties": {"case_id": _ID}, "required": ["case_id"]}},
    {"name": "get_state",
     "description": "Get the current state of a case, the events allowed right now, and the timers that should be running.",
     "inputSchema": {"type": "object", "properties": {"case_id": _ID}, "required": ["case_id"]}},
    {"name": "fire_event",
     "description": "Report that an event happened for a case. The workflow refuses events that are not allowed in the current state; then nothing changes. "
                    "'facts' sets the yes/no conditions (guards) that are true, e.g. {\"passport_received\": true}. Unlisted guards count as false. "
                    "Returns the new state and the action ids your app must now perform.",
     "inputSchema": {"type": "object", "properties": {
         "case_id": _ID,
         "event_id": {"type": "string", "description": "An event id from describe_workflow"},
         "facts": {"type": "object", "description": "guard id -> true/false", "additionalProperties": {"type": "boolean"}}},
         "required": ["case_id", "event_id"]}},
    {"name": "list_cases",
     "description": "List all cases with their current state.",
     "inputSchema": {"type": "object", "properties": {}}},
]


class CaseStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.Lock()

    def load(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, cases: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cases, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)


class WorkflowTools:
    def __init__(self, scheme: dict, store: CaseStore):
        self.scheme = scheme
        self.store = store

    def _machine(self, cases: dict, case_id: str, facts: dict | None = None) -> StateMachine:
        if case_id not in cases:
            raise WorkflowError(f"unknown case '{case_id}'. Call start_case first.")
        f = facts or {}
        guards = {g["id"]: (lambda ctx, gid=g["id"]: f.get(gid) is True) for g in self.scheme.get("guards", [])}
        return StateMachine(self.scheme, guards=guards, state=cases[case_id])

    @staticmethod
    def _req(args: dict, key: str) -> str:
        v = args.get(key)
        if not isinstance(v, str) or not v.strip():
            raise WorkflowError(f"'{key}' must be a non-empty string")
        return v.strip()

    def call(self, name: str, args: dict) -> Any:
        s = self.scheme
        if name == "describe_workflow":
            return {"name": s["name"], "description": s.get("description", ""), "initial_state": s["initial_state"],
                    "states": [{k: st.get(k) for k in ("id", "name", "description", "terminal")} for st in s["states"]],
                    "events": [{k: e.get(k) for k in ("id", "name", "description", "source")} for e in s["events"]],
                    "guards": s.get("guards", []), "actions": s.get("actions", []), "timers": s.get("timers", []),
                    "transitions": [{k: t.get(k) for k in ("from", "event", "to", "guard")} for t in s["transitions"]]}
        with self.store.lock:
            cases = self.store.load()
            if name == "list_cases":
                return {"cases": cases}
            case_id = self._req(args, "case_id")
            if name == "start_case":
                if case_id in cases:
                    raise WorkflowError(f"case '{case_id}' already exists in state '{cases[case_id]}'")
                cases[case_id] = s["initial_state"]
                self.store.save(cases)
                m = self._machine(cases, case_id)
                return {"case_id": case_id, "state": m.state, "allowed_events": m.available_events(),
                        "run_actions": m.enter_actions(), "timers": m.timers()}
            if name == "get_state":
                m = self._machine(cases, case_id)
                return {"case_id": case_id, "state": m.state, "terminal": m.is_terminal,
                        "allowed_events": m.available_events(), "timers": m.timers()}
            if name == "fire_event":
                event_id = self._req(args, "event_id")
                facts = args.get("facts")
                if facts is not None and not isinstance(facts, dict):
                    raise WorkflowError("'facts' must be an object")
                m = self._machine(cases, case_id, facts)
                r = m.fire(event_id)
                cases[case_id] = m.state
                self.store.save(cases)
                return {"case_id": case_id, "from": r.from_state, "to": r.to_state, "run_actions": r.actions,
                        "terminal": m.is_terminal, "allowed_events": m.available_events(), "timers": m.timers()}
        raise KeyError(name)


def _result(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle(msg: dict, tools: WorkflowTools) -> dict | None:
    """One JSON-RPC message in, response out (None for notifications)."""
    method, req_id = msg.get("method"), msg.get("id")
    if req_id is None:
        return None  # notification, e.g. notifications/initialized
    if method == "initialize":
        return _result(req_id, {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                                "serverInfo": {"name": "workflow", "version": "1.0"},
                                "instructions": "Call describe_workflow first. Use start_case, then fire_event when something "
                                                "happens. The workflow refuses events that are not allowed."})
    if method == "ping":
        return _result(req_id, {})
    if method == "tools/list":
        return _result(req_id, {"tools": TOOLS})
    if method == "tools/call":
        params = msg.get("params") or {}
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in {t["name"] for t in TOOLS}:
            return _error(req_id, -32602, f"unknown tool '{name}'")
        try:
            out = tools.call(name, args)
            return _result(req_id, {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}]})
        except WorkflowError as exc:
            return _result(req_id, {"isError": True, "content": [{"type": "text", "text": str(exc)}]})
    return _error(req_id, -32601, f"method not found: {method}")


def run_stdio(scheme_path: str, store_path: str) -> None:
    tools = WorkflowTools(load_scheme(scheme_path), CaseStore(Path(store_path)))
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            resp = handle(msg, tools) if isinstance(msg, dict) else _error(None, -32600, "invalid request")
        except json.JSONDecodeError:
            resp = _error(None, -32700, "parse error")
        except Exception as exc:  # keep the server alive
            resp = _error(msg.get("id") if isinstance(msg, dict) else None, -32603, f"internal error: {exc}")
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
