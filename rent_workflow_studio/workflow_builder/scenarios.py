"""Scenario tester: walks through every situation the bot can get into, then plays test chats as the customer.

Part 1, every situation. A situation is (phase, facts that are true). The tester starts once for every variation of
the live conditions (every combination of the live data that gives different conditions), fires every event that
has an arrow from the current phase exactly as the chat engine would (guards, set_facts, auto steps), and continues
until it has seen every reachable situation. Nothing is sent to a model.

Errors (the scenario breaks):
  stuck          a situation where no event can move the chat on
  no_finish      a situation from which no final phase can be reached
  guard_gap      an event that has arrows from the phase, but in some situation every guard is false
  never_taken    an arrow that no scenario ever takes (its guard is never true, or another arrow always wins)
  unreached      a phase that no scenario ever reaches
  auto_loop      auto steps that would run in a circle
  chat_mismatch  in a test chat, the customer's message was understood as a different event than intended
Warnings (the bot needs help there):
  no_rules       a customer event without "Guest says" rules: the bot cannot recognise it without AI or Simulate
  rule_conflict  one message matches two events in the same phase equally: the bot cannot choose
  silent         the guest writes, the bot moves, but no text is sent

Part 2, test chats. A small set of complete chats that together take every arrow at least once. The tester plays the
customer: it writes a real message for each customer event (from the event's rules, or attaches a photo), presses
the event for everything the customer does not do, and checks after every step that the bot is in the expected phase.
Every chat lists the live conditions it ran with.
"""
from __future__ import annotations

from collections import deque

from . import chat, live
from .schema import validate

MAX_SITUATIONS = 50000
MAX_CHATS = 400
PHOTO_DATA = "data:image/png;base64,iVBORw0KGgo="


def _session(node: tuple, data: dict | None = None) -> dict:
    state, facts = node
    return {"state": state, "facts": {f: True for f in facts}, "history": [], "path": [state], "data": dict(data or {})}


def _node(session: dict) -> tuple:
    return session["state"], frozenset(k for k, v in session["facts"].items() if v is True)


def _facts_text(facts) -> str:
    return ", ".join(sorted(facts)) or "no facts are true"


class _Exploration:
    def __init__(self, scheme: dict):
        self.scheme = scheme
        self.states = {s["id"]: s for s in scheme["states"]}
        self.events = {e["id"]: e for e in scheme["events"]}
        self.transitions = {t["id"]: t for t in scheme["transitions"]}
        self.live_ids = {g["id"] for g in live.computed_guards(scheme)}

        # start variants: every combination of live data (and start options) that gives different facts
        option_combos: list[list[str]] = [[]]
        for opt in chat.start_options(scheme):
            option_combos = [c + [f] for c in option_combos for f in opt["facts"]]
        self.starts: list[tuple] = []
        self.start_data: dict[tuple, dict] = {}
        self.start_count: dict[tuple, int] = {}
        for data in live.combinations(scheme):
            for combo in option_combos:
                n = _node(chat.new_session(scheme, combo, data))
                if n not in self.start_data:
                    self.starts.append(n)
                    self.start_data[n] = data
                self.start_count[n] = self.start_count.get(n, 0) + 1

        self.parent: dict[tuple, tuple | None] = {n: None for n in self.starts}
        self.root: dict[tuple, tuple] = {n: n for n in self.starts}
        self.edges: dict[tuple, dict[str, tuple]] = {n: {} for n in self.starts}   # node -> event -> (next, [arrow ids])
        self.taken: set[str] = set()
        self.passed: set[str] = {n[0] for n in self.starts}
        self.gaps: dict[tuple, tuple] = {}
        self.loops: dict[str, tuple] = {}
        self.silent: dict[str, tuple] = {}
        self.truncated = False
        self._explore()

    def name(self, sid: str) -> str:
        return self.states[sid].get("name") or sid

    def ename(self, eid: str) -> str:
        return self.events[eid].get("name") or eid

    def is_customer(self, eid: str) -> bool:
        return (self.events[eid].get("source") or "customer") == "customer"

    def _explore(self) -> None:
        scheme = self.scheme
        queue = deque(self.starts)
        while queue:
            node = queue.popleft()
            for event in chat._machine(scheme, _session(node)).available_events():
                arrows = [t for t in scheme["transitions"] if t["from"] == node[0] and t["event"] == event]
                if all(t.get("auto") is True for t in arrows):
                    continue        # the bot takes auto steps by itself when their guard allows; nobody fires them
                turn = {"session": _session(node), "event": event, "message": None, "image": None, "ai": None,
                        "trace": {}, "reply": None, "messages": []}
                chat.transition_step(turn, scheme)
                trace = turn["trace"]
                if trace.get("refused"):
                    self.gaps.setdefault((node[0], event), node)
                    continue
                ids = []
                for step in trace["steps"]:
                    ids.append(step["transition"])
                    self.passed.add(step["to"])
                self.taken.update(ids)
                if trace.get("auto_stopped"):
                    self.loops.setdefault(turn["session"]["state"], node)
                if self.is_customer(event) and not trace.get("says"):
                    self.silent.setdefault(ids[0], node)
                nxt = _node(turn["session"])
                if nxt not in self.parent and len(self.parent) >= MAX_SITUATIONS:
                    self.truncated = True          # no edge to a situation that is never registered
                    continue
                self.edges[node][event] = (nxt, ids)
                if nxt not in self.parent:
                    self.parent[nxt] = (node, event)
                    self.root[nxt] = self.root[node]
                    self.edges[nxt] = {}
                    queue.append(nxt)

    def scenario(self, node: tuple) -> list[str]:
        out = []
        while self.parent.get(node):
            node, event = self.parent[node]
            out.append(event)
        return out[::-1]

    def live_text(self, node: tuple) -> str:
        data = self.start_data.get(self.root.get(node, node))
        return live.describe(self.scheme, data) if data and live.variables(self.scheme) else ""

    def how(self, node: tuple) -> str:
        path = self.scenario(node)
        text = "Scenario: " + (" → ".join(self.ename(e) for e in path) if path else "(the start of the chat)")
        lv = self.live_text(node)
        return text + (f" [live conditions: {lv}]" if lv else "")


def _clash(a: dict, b: dict) -> str | None:
    """A message that the rules of both events match equally well, or None. (A longer phrase beats a shorter one,
    a phrase beats [photo], [photo] beats [any], so only equal rules clash.)"""
    def kinds(e):
        photo = anyone = False
        phrases = set()
        for rule in e.get("match") or []:
            r = rule.strip()
            if r.lower() == chat.PHOTO:
                photo = True
            elif r.lower() == chat.ANY:
                anyone = True
            elif not r.startswith("re:"):
                phrases.add(chat.normalize_text(r))
        return photo, anyone, phrases
    pa, aa, fa = kinds(a)
    pb, ab, fb = kinds(b)
    # a phrase that one event's "exclude" rules stop is no clash: only the other event takes it
    same = [p for p in sorted(fa & fb) if not chat.excluded(a, p, False) and not chat.excluded(b, p, False)]
    if same:
        return same[0]
    if pa and pb:
        return "a photo without text"
    if aa and ab and not (fa or fb or pa or pb):
        return "any message"
    return None


def _findings(x: _Exploration) -> tuple[list, list]:
    errors, warnings = [], []
    scheme, states, name = x.scheme, x.states, x.name
    succ = {n: {nxt for nxt, _ in outs.values()} for n, outs in x.edges.items()}
    reverse: dict[tuple, set] = {n: set() for n in x.parent}
    for n, outs in succ.items():
        for m in outs:
            reverse[m].add(n)
    can_finish = {n for n in x.parent if states[n[0]].get("terminal")}
    todo = deque(can_finish)
    while todo:
        cur = todo.popleft()
        for prev in reverse[cur]:
            if prev not in can_finish:
                can_finish.add(prev)
                todo.append(prev)
    x.can_finish = can_finish

    seen: set[str] = set()
    for n in x.parent:
        if states[n[0]].get("terminal") or n[0] in seen or succ[n]:
            continue
        seen.add(n[0])
        errors.append({"kind": "stuck", "state": n[0],
                       "message": f"The chat gets stuck in phase '{n[0]}' ({name(n[0])}) when {_facts_text(n[1])}: "
                                  f"no event can move it on. {x.how(n)}"})
    for n in x.parent:
        if n in can_finish or n[0] in seen or not succ[n]:
            continue
        seen.add(n[0])
        errors.append({"kind": "no_finish", "state": n[0],
                       "message": f"From phase '{n[0]}' ({name(n[0])}) the chat can never reach a final phase. {x.how(n)}"})
    for (sid, event), n in x.gaps.items():
        errors.append({"kind": "guard_gap", "state": sid,
                       "message": f"In phase '{sid}' ({name(sid)}) event '{event}' is refused when {_facts_text(n[1])}: "
                                  f"none of its guards is true. {x.how(n)}"})
    for tid, t in x.transitions.items():
        if tid in x.taken or t["from"] not in x.passed:
            continue
        why = f"its guard '{t['guard']}' is never true there" if t.get("guard") else "another arrow is always taken first"
        errors.append({"kind": "never_taken", "transition": tid, "state": t["from"],
                       "message": f"Arrow '{tid}' ({name(t['from'])} → {name(t['to'])} on '{t['event']}') is never taken: {why}."})
    for sid in states:
        if sid not in x.passed:
            errors.append({"kind": "unreached", "state": sid,
                           "message": f"Phase '{sid}' ({name(sid)}) is never reached in any scenario."})
    for sid, n in x.loops.items():
        errors.append({"kind": "auto_loop", "state": sid,
                       "message": f"Auto steps run in a circle and were stopped in phase '{sid}' ({name(sid)}). {x.how(n)}"})

    for sid in states:
        if sid not in x.passed:
            continue
        cust: list[dict] = []
        for t in scheme["transitions"]:
            e = x.events[t["event"]]
            if t["from"] == sid and x.is_customer(e["id"]) and not t.get("auto") and e not in cust:
                cust.append(e)
        for e in cust:
            if not e.get("match"):
                warnings.append({"kind": "no_rules", "state": sid,
                                 "message": f"In phase '{sid}' ({name(sid)}) the customer event '{e['id']}' ({x.ename(e['id'])}) "
                                            f"has no \"Guest says\" rules: the bot cannot recognise it by itself."})
        for i, a in enumerate(cust):
            for b in cust[i + 1:]:
                clash = _clash(a, b)
                if clash:
                    warnings.append({"kind": "rule_conflict", "state": sid,
                                     "message": f"In phase '{sid}' ({name(sid)}) the message \"{clash}\" matches both "
                                                f"'{a['id']}' and '{b['id']}': the bot cannot choose."})
    for tid in x.silent:
        t = x.transitions[tid]
        warnings.append({"kind": "silent", "transition": tid, "state": t["to"],
                         "message": f"After the guest's message, arrow '{tid}' ({name(t['from'])} → {name(t['to'])}) "
                                    f"sends no bot text."})
    return errors, warnings


# ---------- test chats ----------

def _plan(x: _Exploration) -> list[tuple]:
    """Event lists that together take every taken arrow at least once. Each: (start node, [events])."""
    # distance to the nearest final phase, to finish every chat properly
    dist: dict[tuple, int] = {n: 0 for n in x.parent if x.states[n[0]].get("terminal")}
    reverse: dict[tuple, list] = {n: [] for n in x.parent}
    for n, outs in x.edges.items():
        for nxt, _ in outs.values():
            reverse[nxt].append(n)
    todo = deque(dist)
    while todo:
        cur = todo.popleft()
        for prev in reverse[cur]:
            if prev not in dist:
                dist[prev] = dist[cur] + 1
                todo.append(prev)

    uncovered = set(x.taken)
    plans = []
    for node in x.parent:                                   # BFS order: short chats first
        for event, (nxt, ids) in x.edges[node].items():
            if not uncovered & set(ids) or len(plans) >= MAX_CHATS:
                continue
            events = x.scenario(node) + [event]
            cur = x.root[node]
            for e in events:                                # everything on the way counts as covered
                nx, tids = x.edges[cur][e]
                uncovered -= set(tids)
                cur = nx
            for _ in range(200):                            # go on, preferring arrows not yet covered, then finish
                if x.states[cur[0]].get("terminal"):
                    break
                options = list(x.edges[cur].items())
                fresh = [(e, v) for e, v in options if uncovered & set(v[1]) and v[0] in dist]
                if fresh:
                    e, (nx, tids) = fresh[0]
                else:
                    closer = [(e, v) for e, v in options if v[0] in dist and dist[v[0]] < dist.get(cur, 10 ** 9)]
                    if not closer:
                        break
                    e, (nx, tids) = closer[0]
                events.append(e)
                uncovered -= set(tids)
                cur = nx
            plans.append((x.root[node], events))
    return plans


def _message_for(x: _Exploration, session: dict, event_id: str) -> tuple[str | None, bool] | None:
    """A customer message (text, with_photo) that the bot's rules recognise as this event in this situation."""
    rules = [r.strip() for r in x.events[event_id].get("match") or [] if isinstance(r, str)]
    tries: list[tuple[str | None, bool]] = []
    for r in rules:
        if not r.startswith("re:") and r.lower() not in (chat.PHOTO, chat.ANY):
            tries.append((r, False))
    has_photo = any(r.lower() == chat.PHOTO for r in rules)
    if has_photo:
        tries.append((None, True))
        tries += [(t, True) for t, _ in tries[:-1]][:2]
    if any(r.lower() == chat.ANY for r in rules):
        tries.append(("?", False))
    for text, photo in tries:
        if chat.match_events(x.scheme, session, text, photo)[0] == event_id:
            return text, photo
    return None


def _play(x: _Exploration, start: tuple, events: list[str]) -> dict:
    scheme = x.scheme
    data = x.start_data[start]
    session = chat.new_session(scheme, data=data)
    session["facts"] = {f: True for f in start[1]}
    live.apply(scheme, session)
    cur = start
    steps, problems = [], []
    for event in events:
        expected, _ = x.edges[cur][event]
        step = {"event": event, "event_name": x.ename(event)}
        if x.is_customer(event):
            msg = _message_for(x, session, event)
            if msg is None:
                step["who"] = "by_hand"
                step["note"] = "the bot has no rule that recognises this; with AI off it needs the Simulate button"
                out = chat.run_turn(scheme, session, event=event)
            else:
                text, photo = msg
                step["who"] = "guest"
                step["text"] = ("[photo] " if photo else "") + (text or "")
                out = chat.run_turn(scheme, session, message=text, image=PHOTO_DATA if photo else None)
        else:
            step["who"] = x.events[event].get("source") or "system"
            out = chat.run_turn(scheme, session, event=event)
        session = out["session"]
        got = _node(session)
        step["bot"] = out["messages"]
        step["phase"] = x.name(session["state"])
        if got != expected:
            problems.append(f"after '{step.get('text') or event}' the bot is in '{x.name(got[0])}' with {_facts_text(got[1])}, "
                            f"expected '{x.name(expected[0])}' with {_facts_text(expected[1])}")
            steps.append(step)
            break
        steps.append(step)
        cur = got
    return {"live": live.describe(scheme, data) if live.variables(scheme) else "",
            "conditions": sorted(start[1]), "steps": steps, "end": x.name(session["state"]),
            "finished": bool(x.states[session["state"]].get("terminal")), "ok": not problems, "problems": problems}


def run(scheme: dict, with_chats: bool = True) -> dict:
    res = validate(scheme)
    if not res.ok:
        return {"ok": False, "errors": [{"kind": "invalid", "message": e} for e in res.errors], "warnings": [],
                "summary": {}, "chats": []}
    x = _Exploration(scheme)
    errors, warnings = _findings(x)

    chats = []
    if with_chats:
        for start, events in _plan(x):
            c = _play(x, start, events)
            chats.append(c)
            for p in c["problems"]:
                errors.append({"kind": "chat_mismatch", "message": f"Test chat {len(chats)}: {p}."})

    finals = {}
    for n in x.parent:
        if x.states[n[0]].get("terminal") and n[0] not in finals:
            finals[n[0]] = [x.ename(e) for e in x.scenario(n)]
    variants = [{"live": live.describe(scheme, x.start_data[n]) if live.variables(scheme) else "",
                 "conditions": sorted(n[1]), "same_as": x.start_count[n]} for n in x.starts]
    summary = {
        "situations": len(x.parent), "truncated": x.truncated, "starts": len(x.starts), "variants": variants,
        "data_combinations": sum(x.start_count.values()),
        "phases_reached": len(x.passed), "phases_total": len(x.states),
        "arrows_taken": len(x.taken), "arrows_total": len(x.transitions),
        "finals": [{"state": s, "name": x.name(s), "shortest_scenario": path} for s, path in finals.items()],
        "chats": len(chats), "chats_ok": sum(1 for c in chats if c["ok"]),
        "by_hand_steps": sum(1 for c in chats for s in c["steps"] if s["who"] == "by_hand"),
    }
    return {"ok": not errors, "errors": errors, "warnings": warnings, "summary": summary, "chats": chats}


def format_report(report: dict, chats: bool = True) -> str:
    lines = []
    s = report.get("summary") or {}
    if s:
        lines.append("PART 1. EVERY SITUATION")
        lines.append(f"Situations checked: {s['situations']}" + (" (stopped at the limit)" if s.get("truncated") else ""))
        lines.append(f"Phases reached: {s['phases_reached']} of {s['phases_total']}.  Arrows taken: {s['arrows_taken']} of {s['arrows_total']}.")
        lines.append(f"Variations of the live conditions: {s['starts']} (from {s['data_combinations']} combinations of the live data)")
        for i, v in enumerate(s["variants"], 1):
            lines.append(f"  {i}. {v['live'] or '(no live data)'}  ->  true: {', '.join(v['conditions']) or 'nothing'}")
        for f in s["finals"]:
            lines.append(f"Shortest way to '{f['name']}': " + (" → ".join(f["shortest_scenario"]) or "(start)"))
    for e in report["errors"]:
        lines.append(f"ERROR [{e['kind']}] {e['message']}")
    for w in report["warnings"]:
        lines.append(f"warning [{w['kind']}] {w['message']}")
    if chats and report.get("chats"):
        lines.append("")
        lines.append(f"PART 2. TEST CHATS: {s['chats_ok']} of {s['chats']} ended as expected. Together they take every arrow.")
        lines.append("GUEST = a message written as the customer. [staff]/[system]/[timer] = an event the customer does not do.")
        lines.append("[by hand] = a customer step the bot has no rule for (it needs the AI or the Simulate button).")
        for i, c in enumerate(report["chats"], 1):
            lines.append("")
            lines.append(f"--- Chat {i}. Live conditions: {c['live'] or '(none)'}")
            lines.append(f"    True at the start: {', '.join(c['conditions']) or 'nothing'}")
            for st in c["steps"]:
                if st["who"] == "guest":
                    lines.append(f"GUEST: {st['text']}")
                elif st["who"] == "by_hand":
                    lines.append(f"[by hand] {st['event_name']}")
                else:
                    lines.append(f"[{st['who']}] {st['event_name']}")
                for m in st["bot"]:
                    lines.append("    BOT: " + m.replace("\n", " "))
                lines.append(f"    (phase: {st['phase']})")
            lines.append("RESULT: " + ("OK" if c["ok"] else "FAILED: " + "; ".join(c["problems"]))
                         + f", ended in '{c['end']}'" + ("" if c["finished"] else " (not a final phase)"))
    lines.append("")
    lines.append("RESULT: " + ("all scenarios work" if report["ok"] else f"{len(report['errors'])} error(s)")
                 + (f", {len(report['warnings'])} warning(s)" if report["warnings"] else ""))
    return "\n".join(lines)
