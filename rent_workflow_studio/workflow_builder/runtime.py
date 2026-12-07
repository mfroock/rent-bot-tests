"""Run a scheme inside a business app.

    from workflow_builder import load_scheme, StateMachine

    scheme = load_scheme("scheme.json")
    machine = StateMachine(scheme, guards={"payment_in_time": lambda ctx: ctx["paid"]},
                           actions={"send_guide": send_guide})
    result = machine.fire("payment_confirmed", context={"paid": True})
    save_somewhere(machine.state)          # keep the state string in your own database
    machine = StateMachine(scheme, guards=..., state=saved_state)   # restore later
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable

from .schema import validate


class WorkflowError(Exception):
    pass


class InvalidTransition(WorkflowError):
    """The event is not allowed in the current state."""


class MissingHandler(WorkflowError):
    """A guard needed to choose a transition has no registered function."""


@dataclass(frozen=True)
class FireResult:
    from_state: str
    to_state: str
    transition_id: str
    actions: list[str]  # action ids to perform: transition actions first, then on_enter of the new state


_VALID: dict[int, tuple] = {}     # id(scheme) -> (scheme, shape): schemes already checked as valid
_VALID_LOCK = threading.Lock()
_PARTS = ("states", "events", "transitions", "guards", "actions", "timers", "variables")


def _shape(scheme: dict) -> tuple:
    return (scheme.get("initial_state"),) + tuple((id(scheme.get(k)), len(scheme.get(k) or ())) for k in _PARTS)


def forget_valid(scheme: dict | None = None) -> None:
    """Code that edits a scheme IN PLACE (same object, same list sizes) calls this so it is checked again.
    The editor and the inbox load a new object for every saved scheme, so they do not need it."""
    with _VALID_LOCK:
        if scheme is None:
            _VALID.clear()
        else:
            _VALID.pop(id(scheme), None)


def _check_valid(scheme: dict) -> None:
    """validate() is slow on big schemes (4 ms) and the bot makes a machine for every step: remember a valid scheme
    (the same object with the same lists and sizes) and check it again when it changed. A full content fingerprint
    was measured: it is almost as slow as validate(), so it is not used."""
    shape = _shape(scheme)
    with _VALID_LOCK:
        hit = _VALID.get(id(scheme))
    if hit and hit[0] is scheme and hit[1] == shape:
        return
    result = validate(scheme)
    if not result.ok:
        raise WorkflowError("invalid scheme:\n- " + "\n- ".join(result.errors))
    with _VALID_LOCK:
        if len(_VALID) > 64:
            _VALID.clear()
        _VALID[id(scheme)] = (scheme, shape)


class StateMachine:
    def __init__(self, scheme: dict, *, guards: dict[str, Callable[[Any], bool]] | None = None,
                 actions: dict[str, Callable[[Any], None]] | None = None, state: str | None = None):
        _check_valid(scheme)
        self.scheme = scheme
        self._guards = guards or {}
        self._actions = actions or {}
        self._states = {s["id"]: s for s in scheme["states"]}
        if state is not None and state not in self._states:
            raise WorkflowError(f"unknown state {state!r}")
        self.state: str = state if state is not None else scheme["initial_state"]

    @property
    def is_terminal(self) -> bool:
        return bool(self._states[self.state].get("terminal", False))

    def _outgoing(self) -> list[dict]:
        return [t for t in self.scheme["transitions"] if t["from"] == self.state]

    def available_events(self) -> list[str]:
        seen: list[str] = []
        for t in self._outgoing():
            if t["event"] not in seen:
                seen.append(t["event"])
        return seen

    def timers(self) -> list[dict]:
        """Timers the app must schedule when it enters the current state (cancel them when it leaves)."""
        return [t for t in self.scheme.get("timers", []) if t["in_state"] == self.state]

    def enter_actions(self) -> list[str]:
        """on_enter actions of the current state (use right after creating a machine in its initial state)."""
        return list(self._states[self.state].get("on_enter") or [])

    def fire(self, event_id: str, context: Any = None) -> FireResult:
        candidates = [t for t in self._outgoing() if t["event"] == event_id]
        if not candidates:
            raise InvalidTransition(f"event '{event_id}' is not allowed in state '{self.state}'")
        chosen = None
        for t in candidates:
            guard = t.get("guard")
            if guard is None:
                chosen = t
                break
            fn = self._guards.get(guard)
            if fn is None:
                raise MissingHandler(f"no function registered for guard '{guard}'")
            if fn(context):
                chosen = t
                break
        if chosen is None:
            raise InvalidTransition(f"no transition for event '{event_id}' in state '{self.state}' passed its guard")

        old = self.state
        new = chosen["to"]
        to_run = list(chosen.get("actions") or []) + list(self._states[new].get("on_enter") or [])
        self.state = new
        for action_id in to_run:
            handler = self._actions.get(action_id)
            if handler is not None:
                handler(context)
        return FireResult(old, new, chosen["id"], to_run)
