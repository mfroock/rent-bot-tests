"""Scheme format v1 and its validator.

A scheme is a JSON object describing a business process as a state machine:

{
  "schema_version": "1.0",
  "name": "...", "description": "...",
  "initial_state": "state_id",
  "states":      [{"id", "name", "description", "terminal": false, "on_enter": ["action_id"]}],
  "events":      [{"id", "name", "description", "source": "customer|staff|system|timer"}],
  "transitions": [{"id", "from", "event", "to", "guard": "guard_id", "actions": ["action_id"]}],
  "timers":      [{"id", "in_state", "after_seconds", "event"}],
  "actions":     [{"id", "description"}],
  "guards":      [{"id", "description"}],
  "layout":      {"state_id": {"x": 80, "y": 120}}      <- optional, only for the visual editor; a business app ignores it
}

Optional fields for the rule-based chat bot (chat.py):
  event["match"]            ["phrase", "re:regex", "[photo]", "[any]"]  rules that recognise the event in a customer message
  event["exclude"]          ["phrase", "re:regex", "[question]", "[no photo] rule"]  rules that stop the event from
                            matching: "я ещё не оплатил" is not "оплатил"; "[question]" = the message has a "?";
                            "[no photo] ..." counts only without a photo
  transition["say"]         exact text the bot sends when this transition happens
  state["say"]              exact text the bot sends when it enters this state
  state["stage"]            1..8: the guest's stage in this phase (stages.py), shown as a badge in the inbox chat list
  transition["auto"]        true = the bot takes this step by itself as soon as it is in the "from" state (guard permitting)
  transition["set_facts"]   {"guard_id": true}  facts (guard values) to set when this transition happens
  "initial_facts"           {"guard_id": true}  facts at the start of a conversation
  "start_options"           [{"name": "Day of arrival", "facts": ["arrival_weekday", "arrival_weekend"]}]
                            data known before the chat starts: exactly one fact of each group is true. The chat shows
                            a selector for each group, and the scenario tester tries every combination.
  "variables"               live data known without asking the customer (hour, day of week, nights); see live.py
                            "private_until": a guard id; until that fact is true the AI is not told the value
  guard["when"]             expression over the variables, e.g. "nights == 1": the guard becomes a live condition
  "fallback_message"        what the bot says when no rule matches and the AI supervisor is off
  "ai_instructions"         the owner's instructions for the AI supervisor
  "fuzzy_rules"             false = "Guest says" rules match only exactly; default: they also match other word forms
                            and small typos (оплатили, паспорта, оплотил)
"""
from __future__ import annotations

import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from .stages import STAGES, is_valid_stage

SCHEMA_VERSION = "1.0"
ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
EVENT_SOURCES = {"customer", "staff", "system", "timer"}


@dataclass
class ValidationResult:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _items(scheme: dict, key: str, required: bool, res: ValidationResult) -> list[dict]:
    value = scheme.get(key)
    if value is None:
        if required:
            res.errors.append(f"'{key}' is required")
        return []
    if not isinstance(value, list):
        res.errors.append(f"'{key}' must be a list")
        return []
    if required and not value:
        res.errors.append(f"'{key}' must not be empty")
    out = []
    for i, item in enumerate(value):
        if isinstance(item, dict):
            out.append(item)
        else:
            res.errors.append(f"{key}[{i}] must be an object")
    return out


def _collect_ids(items: list[dict], kind: str, res: ValidationResult) -> set[str]:
    seen: set[str] = set()
    for item in items:
        item_id = item.get("id")
        if not isinstance(item_id, str) or not ID_RE.match(item_id):
            res.errors.append(f"{kind} id {item_id!r} must be lowercase snake_case (a-z, 0-9, _), starting with a letter")
            continue
        if item_id in seen:
            res.errors.append(f"duplicate {kind} id '{item_id}'")
        seen.add(item_id)
    return seen


def validate(scheme: Any) -> ValidationResult:
    try:
        return _validate(scheme)
    except (TypeError, AttributeError, KeyError) as exc:     # e.g. Qwen wrote "guards": ["paid"] or "from": ["a"]
        res = ValidationResult()
        res.errors.append(f"the scheme has a wrong shape somewhere ({type(exc).__name__}: {exc})")
        return res


def _validate(scheme: Any) -> ValidationResult:
    res = ValidationResult()
    if not isinstance(scheme, dict):
        res.errors.append("scheme must be a JSON object")
        return res

    if scheme.get("schema_version") != SCHEMA_VERSION:
        res.errors.append(f"'schema_version' must be '{SCHEMA_VERSION}'")
    if not isinstance(scheme.get("name"), str) or not scheme["name"].strip():
        res.errors.append("'name' must be a non-empty string")

    states = _items(scheme, "states", True, res)
    events = _items(scheme, "events", True, res)
    transitions = _items(scheme, "transitions", True, res)
    timers = _items(scheme, "timers", False, res)
    actions = _items(scheme, "actions", False, res)
    guards = _items(scheme, "guards", False, res)

    state_ids = _collect_ids(states, "state", res)
    event_ids = _collect_ids(events, "event", res)
    action_ids = _collect_ids(actions, "action", res)
    guard_ids = _collect_ids(guards, "guard", res)
    _collect_ids(transitions, "transition", res)
    _collect_ids(timers, "timer", res)

    for ev in events:
        src = ev.get("source")
        if src is not None and src not in EVENT_SOURCES:
            res.errors.append(f"event '{ev.get('id')}' has invalid source {src!r}; allowed: {sorted(EVENT_SOURCES)}")

    def check_facts(value: Any, where: str) -> None:
        if value is None:
            return
        if not isinstance(value, dict):
            res.errors.append(f"{where} must be an object like {{\"guard_id\": true}}")
            return
        for gid, val in value.items():
            if gid not in guard_ids:
                res.errors.append(f"{where}: '{gid}' is not defined in 'guards'")
            elif not isinstance(val, bool):
                res.errors.append(f"{where}: value of '{gid}' must be true or false")

    for ev in events:
        rules = ev.get("exclude")
        if rules is None:
            continue
        if not isinstance(rules, list) or not all(isinstance(r, str) and r.strip() for r in rules):
            res.errors.append(f"event '{ev.get('id')}': 'exclude' must be a list of non-empty strings")
            continue
        for r in rules:
            body = r.strip()
            if body.lower().startswith("[no photo]"):
                body = body[len("[no photo]"):].strip()
            if body.startswith("re:"):
                try:
                    re.compile(body[3:])
                except re.error as exc:
                    res.errors.append(f"event '{ev.get('id')}': bad regular expression in 'exclude' {r!r}: {exc}")
    for ev in events:
        rules = ev.get("match")
        if rules is None:
            continue
        if not isinstance(rules, list) or not all(isinstance(r, str) and r.strip() for r in rules):
            res.errors.append(f"event '{ev.get('id')}': 'match' must be a list of non-empty strings")
            continue
        for r in rules:
            if r.strip().startswith("re:"):
                try:
                    re.compile(r.strip()[3:])
                except re.error as exc:
                    res.errors.append(f"event '{ev.get('id')}': bad regular expression {r!r}: {exc}")
    for tr in transitions:
        if tr.get("say") is not None and not isinstance(tr["say"], str):
            res.errors.append(f"transition '{tr.get('id')}': 'say' must be text")
        check_facts(tr.get("set_facts"), f"transition '{tr.get('id')}' set_facts")
        if tr.get("auto") is not None and not isinstance(tr["auto"], bool):
            res.errors.append(f"transition '{tr.get('id')}': 'auto' must be true or false")
    for st in states:
        if st.get("say") is not None and not isinstance(st["say"], str):
            res.errors.append(f"state '{st.get('id')}': 'say' must be text")
    autos: dict[str, int] = defaultdict(int)
    for tr in transitions:
        if tr.get("auto") is True and tr.get("guard") is None:
            autos[tr.get("from")] += 1
    for sid, n in autos.items():
        if n > 1:
            res.warnings.append(f"state '{sid}' has {n} auto transitions without guards; the bot always takes the first")
    check_facts(scheme.get("initial_facts"), "'initial_facts'")
    options = scheme.get("start_options")
    if options is not None:
        if not isinstance(options, list):
            res.errors.append("'start_options' must be a list")
        else:
            for i, opt in enumerate(options):
                facts = opt.get("facts") if isinstance(opt, dict) else None
                if not isinstance(facts, list) or len(facts) < 2 or not all(isinstance(f, str) for f in facts):
                    res.errors.append(f"start_options[{i}] needs 'facts': a list of at least two guard ids")
                    continue
                for f in facts:
                    if f not in guard_ids:
                        res.errors.append(f"start_options[{i}]: '{f}' is not defined in 'guards'")
    from . import live
    live.validate(scheme, guard_ids, res.errors, res.warnings)
    if scheme.get("fuzzy_rules") is not None and not isinstance(scheme["fuzzy_rules"], bool):
        res.errors.append("'fuzzy_rules' must be true or false")
    for key in ("fallback_message", "ai_instructions"):
        if scheme.get(key) is not None and not isinstance(scheme[key], str):
            res.errors.append(f"'{key}' must be text")

    layout = scheme.get("layout")
    if layout is not None:
        if not isinstance(layout, dict):
            res.warnings.append("'layout' should be an object that maps state ids to {x, y}")
        else:
            for sid, pos in layout.items():
                good = isinstance(pos, dict) and all(
                    isinstance(pos.get(k), (int, float)) and not isinstance(pos.get(k), bool) for k in ("x", "y"))
                if sid not in state_ids:
                    res.warnings.append(f"layout has a position for unknown state '{sid}'")
                elif not good:
                    res.warnings.append(f"layout position of state '{sid}' must be {{x, y}} numbers")

    initial = scheme.get("initial_state")
    if initial not in state_ids:
        res.errors.append(f"'initial_state' {initial!r} is not a known state id")

    terminal_ids: set[str] = set()
    for st in states:
        terminal = st.get("terminal", False)
        if not isinstance(terminal, bool):
            res.errors.append(f"state '{st.get('id')}': 'terminal' must be true or false")
        elif terminal and isinstance(st.get("id"), str):
            terminal_ids.add(st["id"])
        for a in st.get("on_enter", []) or []:
            if a not in action_ids:
                res.errors.append(f"state '{st.get('id')}': on_enter action '{a}' is not defined in 'actions'")
        if "stage" in st and not is_valid_stage(st["stage"]):
            res.errors.append(f"state '{st.get('id')}': 'stage' must be a whole number from 1 to {len(STAGES)}")
    unstaged = [st.get("id") for st in states if "stage" not in st] if any("stage" in x for x in states) else []
    if unstaged:          # only once the scheme uses stages: an old scheme without any stays quiet
        res.warnings.append(f"{len(unstaged)} state(s) have no stage: while a guest is in one, the inbox badge keeps the guest's previous stage: "
                            + ", ".join(map(str, unstaged[:10])) + (" ..." if len(unstaged) > 10 else ""))
    if state_ids and not terminal_ids:
        res.errors.append("at least one state must be terminal")

    outgoing: dict[str, list[dict]] = defaultdict(list)
    for tr in transitions:
        tid = tr.get("id")
        frm, ev, to = tr.get("from"), tr.get("event"), tr.get("to")
        ok = True
        if frm not in state_ids:
            res.errors.append(f"transition '{tid}': 'from' {frm!r} is not a known state id"); ok = False
        if to not in state_ids:
            res.errors.append(f"transition '{tid}': 'to' {to!r} is not a known state id"); ok = False
        if ev not in event_ids:
            res.errors.append(f"transition '{tid}': 'event' {ev!r} is not a known event id"); ok = False
        guard = tr.get("guard")
        if guard is not None and guard not in guard_ids:
            res.errors.append(f"transition '{tid}': guard {guard!r} is not defined in 'guards'")
        for a in tr.get("actions", []) or []:
            if a not in action_ids:
                res.errors.append(f"transition '{tid}': action '{a}' is not defined in 'actions'")
        if ok:
            outgoing[frm].append(tr)

    timer_by_state: dict[str, list[dict]] = defaultdict(list)
    for tm in timers:
        tid = tm.get("id")
        st, ev, secs = tm.get("in_state"), tm.get("event"), tm.get("after_seconds")
        if st not in state_ids:
            res.errors.append(f"timer '{tid}': 'in_state' {st!r} is not a known state id"); continue
        if ev not in event_ids:
            res.errors.append(f"timer '{tid}': 'event' {ev!r} is not a known event id"); continue
        if isinstance(secs, bool) or not isinstance(secs, int) or secs <= 0:
            res.errors.append(f"timer '{tid}': 'after_seconds' must be a positive integer")
        if st in terminal_ids:
            res.errors.append(f"timer '{tid}': a terminal state cannot have timers")
        if not any(t.get("event") == ev for t in outgoing.get(st, [])):
            res.errors.append(f"timer '{tid}': event '{ev}' has no transition from state '{st}'")
        timer_by_state[st].append(tm)

    for sid in state_ids:
        outs = outgoing.get(sid, [])
        if sid in terminal_ids and outs:
            res.errors.append(f"terminal state '{sid}' must not have outgoing transitions")
        if sid not in terminal_ids and not outs:
            res.errors.append(f"state '{sid}' is a dead end: not terminal and has no outgoing transitions")

    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for sid, outs in outgoing.items():
        for tr in outs:
            groups[(sid, tr["event"])].append(tr)
    for (sid, ev), group in groups.items():
        if len(group) > 1 and any(t.get("guard") is None for t in group):
            res.errors.append(
                f"ambiguous: state '{sid}' has {len(group)} transitions on event '{ev}', and every one of them needs a guard")

    if initial in state_ids:
        seen = {initial}
        queue = deque([initial])
        while queue:
            cur = queue.popleft()
            for tr in outgoing.get(cur, []):
                if tr["to"] not in seen:
                    seen.add(tr["to"])
                    queue.append(tr["to"])
        for sid in sorted(state_ids - seen):
            res.errors.append(f"state '{sid}' is unreachable from the initial state")

        reverse: dict[str, set[str]] = defaultdict(set)
        for sid, outs in outgoing.items():
            for tr in outs:
                reverse[tr["to"]].add(sid)
        can_finish = set(terminal_ids)
        queue = deque(terminal_ids)
        while queue:
            cur = queue.popleft()
            for prev in reverse.get(cur, ()):
                if prev not in can_finish:
                    can_finish.add(prev)
                    queue.append(prev)
        for sid in sorted(seen - can_finish):
            res.warnings.append(f"state '{sid}' cannot reach any terminal state")

    used_events = {t.get("event") for t in transitions} | {t.get("event") for t in timers}
    for eid in sorted(event_ids - used_events):
        res.warnings.append(f"event '{eid}' is never used")
    used_actions = {a for t in transitions for a in (t.get("actions") or [])} | \
                   {a for s in states for a in (s.get("on_enter") or [])}
    for aid in sorted(action_ids - used_actions):
        res.warnings.append(f"action '{aid}' is never used")
    used_guards = {t.get("guard") for t in transitions if t.get("guard")}
    for opt in scheme.get("start_options") or []:
        if isinstance(opt, dict) and isinstance(opt.get("facts"), list):
            used_guards |= {f for f in opt["facts"] if isinstance(f, str)}
    for holder in [scheme.get("initial_facts")] + [t.get("set_facts") for t in transitions]:
        if isinstance(holder, dict):
            used_guards |= set(holder)
    for gid in sorted(guard_ids - used_guards):
        res.warnings.append(f"guard '{gid}' is never used")

    return res
