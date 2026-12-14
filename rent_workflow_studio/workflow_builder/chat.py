"""Chat engine: a rule-based bot that follows the state machine, with an optional AI supervisor.

The bot is deterministic:
  - it recognises the customer's message with the rules of the allowed events (event["match"]),
  - the state machine accepts or refuses the event (guards read the facts),
  - it sends the fixed texts: the transition's text (transition["say"]) and the text of the phase it enters (state["say"]),
  - it then takes every step marked auto (transition["auto"]) by itself, sending those texts too, until it must wait.

The AI is extra help, in one of two modes:
  ai="help"   the AI is called only when the bot is stuck: no rule matched, the event was refused, or there is no text
  ai="check"  (or True) the AI also reads every customer message together with the bot's decision
Verdicts:
  agreed     the bot chose the right event; the bot's fixed text is sent
  corrected  the bot chose wrongly or missed an event; the AI names the right one and the scenario continues
  took over  nothing in the scenario fits the message; the AI writes the reply itself, following the scenario
             and the owner's instructions (scheme["ai_instructions"]), and the state does not change
The AI also writes the reply when a step has no fixed text. It never changes the state or the facts by itself.

One turn = decide -> transition -> respond. The steps are plain functions over a "turn" dict, so they run without
extra libraries (run_turn) and as LangGraph nodes (langgraph_adapter.build_graph).

Session (what you store per customer):
  {"state": str, "facts": {guard_id: bool}, "data": {variable_id: value}, "history": [...], "path": [state ids visited]}
session["data"] is the live data (hour, day of week, nights, ...). Your app fills it; the customer never types it.
"""
from __future__ import annotations

import copy
import functools
import json
import re
from typing import Any

from . import live
from .generator import Completer, extract_json, strip_think
from .runtime import InvalidTransition, StateMachine, WorkflowError, scheme_index

MAX_AUTO_STEPS = 25
HISTORY_IN_PROMPT = 16
MAX_HISTORY = 200
PHOTO, ANY = "[photo]", "[any]"


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip()


def start_options(scheme: dict) -> list[dict]:
    """Groups of facts known before the chat starts; exactly one fact of each group is true."""
    return [{"name": o.get("name") or "", "facts": list(o["facts"])} for o in scheme.get("start_options") or []
            if isinstance(o, dict) and isinstance(o.get("facts"), list) and len(o["facts"]) >= 2]


def new_session(scheme: dict, choices: list[str] | None = None, data: dict | None = None) -> dict:
    """data: the live data (hour, weekday, nights, ...); missing values take their defaults.
    choices: for each start option, the fact that is true (default: the one given in initial_facts, else the first)."""
    facts = {k: v for k, v in (scheme.get("initial_facts") or {}).items() if isinstance(v, bool)}
    for opt in start_options(scheme):
        chosen = next((f for f in opt["facts"] if f in (choices or [])), None) \
            or next((f for f in opt["facts"] if facts.get(f) is True), opt["facts"][0])
        for f in opt["facts"]:
            facts[f] = f == chosen
    session = {"state": scheme["initial_state"], "facts": facts, "history": [], "path": [scheme["initial_state"]],
               "data": dict(data or {})}
    live.apply(scheme, session)
    return session


def _by_id(items: list[dict]) -> dict[str, dict]:
    return {i["id"]: i for i in items or []}


def _machine(scheme: dict, session: dict) -> StateMachine:
    facts = session.get("facts") or {}
    guards = {g["id"]: (lambda ctx, gid=g["id"]: facts.get(gid) is True) for g in scheme.get("guards", [])}
    return StateMachine(scheme, guards=guards, state=session["state"])


def describe_position(scheme: dict, session: dict) -> dict:
    """What a chat window needs to show: the current phase, the path so far, allowed events, timers."""
    m = _machine(scheme, session)
    events = _by_id(scheme["events"])
    states = _by_id(scheme["states"])
    st = states[m.state]
    return {
        "state": m.state, "state_name": st.get("name") or m.state, "state_description": st.get("description") or "",
        "terminal": m.is_terminal,
        "path": [{"id": s, "name": states[s].get("name") or s} for s in session.get("path") or [] if s in states],
        "allowed_events": [{"id": e, "name": events[e].get("name") or e, "source": events[e].get("source") or "customer",
                            "has_rules": bool(events[e].get("match"))} for e in m.available_events()],
        "timers": m.timers(),
        "guards": [g["id"] for g in scheme.get("guards", [])],
        "live_guards": [g["id"] for g in live.computed_guards(scheme)],
        "variables": [{"id": v["id"], "name": v.get("name") or v["id"], "type": v.get("type"), "auto": v.get("auto"),
                       "options": [{"value": o, "label": live.option_label(v, o)} for o in live.option_values(v)],
                       "value": (session.get("data") or {}).get(v["id"], live.default_value(v))}
                      for v in live.variables(scheme)],
        "start_options": [{"name": o["name"], "facts": [{"id": f, "label": _by_id(scheme.get("guards", []))[f].get("description") or f}
                                                       for f in o["facts"]]} for o in start_options(scheme)],
    }


def _history_text(session: dict) -> str:
    lines = []
    for h in (session.get("history") or [])[-HISTORY_IN_PROMPT:]:
        who = {"user": "Customer", "assistant": "Assistant"}.get(h.get("role"), "System event")
        lines.append(f"{who}: {h.get('content', '')}")
    return "\n".join(lines) or "(no messages yet)"


def _customer_events(scheme: dict, session: dict) -> list[dict]:
    events = scheme_index(scheme).events
    return [events[e] for e in _machine(scheme, session).available_events()
            if (events[e].get("source") or "customer") == "customer"]


def _live_text(scheme: dict, session: dict) -> str:
    """Live conditions for the AI prompts: the booking data and the conditions that are true now."""
    out = ""
    if live.variables(scheme):
        out += f"Known data about this booking (the customer did not write it): {live.describe(scheme, session.get('data') or {}, session.get('facts') or {})}\n"
    true_now = [g.get("description") or g["id"] for g in scheme.get("guards", []) if (session.get("facts") or {}).get(g["id"]) is True]
    if true_now:
        out += "Conditions that are true now: " + "; ".join(true_now) + "\n"
    return out


# ---------- rules ----------

WORD = re.compile(r"\w+(?:-\w+)*")
FUZZY_MIN_LETTERS = 5           # shorter words (да, нет, чек) must be written exactly
# Russian case endings of nouns and adjectives, and the plural/feminine of past-tense verbs (оплатил → оплатила,
# оплатили). Present/future and infinitive endings (-ит, -ть, -ешь) are NOT here on purpose: "оплатит" (will pay)
# and "оплатить" (to pay) must not count as "оплатил" (paid).
ENDINGS = sorted(["ами", "ями", "ого", "его", "ому", "ему", "ыми", "ими", "ах", "ях", "ам", "ям", "ов", "ев", "ой",
                  "ей", "ом", "ем", "ую", "юю", "ая", "яя", "ое", "ее", "ые", "ие", "ый", "ий", "а", "я", "у", "ю",
                  "ы", "и", "е", "о"], key=len, reverse=True)


@functools.lru_cache(maxsize=8192)
def _split_ending(word: str) -> tuple[str, str]:
    for e in ENDINGS:
        if word.endswith(e) and len(word) - len(e) >= 4:
            return word[:-len(e)], e
    return word, ""


def _one_edit(a: str, b: str) -> bool:
    """True when b is a with one letter changed, added, removed, or two neighbours swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return a == b
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
                                  and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    i = next((k for k in range(len(short)) if short[k] != long_[k]), len(short))
    return short[i:] == long_[i + 1:]


def word_close(rule_word: str, word: str) -> bool:
    """The guest's word means the rule's word: the same, another case form (паспорт → паспорта, жалоба → жалобу,
    оплатил → оплатили), or one typo (оплотил, преехал, приехаль). Words under 5 letters must be exact."""
    if rule_word == word:
        return True
    if len(rule_word) < FUZZY_MIN_LETTERS or len(word) < FUZZY_MIN_LETTERS - 1 or not rule_word.isalpha() \
            or not word.isalpha():
        return False
    a, b = rule_word.rstrip("ь"), word.rstrip("ь")
    if a == b:
        return True
    if not a or not b:                     # a word of soft signs only ("ьььь")
        return False
    (base_a, end_a), (base_b, end_b) = _split_ending(a), _split_ending(b)
    # another form; but a bare word does not stand for a longer form ("вечер" is not "вечером")
    if base_a == base_b and not (end_a and not end_b):
        return True
    # one typo, not at the start and not in the last two letters (the ending keeps the meaning)
    return a[0] == b[0] and a[-2:] == b[-2:] and _one_edit(a, b)


@functools.lru_cache(maxsize=2048)
def _literals(pattern: str) -> tuple[str, ...]:
    """The plain words (5+ letters) written in a regular expression, e.g. скинул, деньг, подъехал."""
    return tuple(dict.fromkeys(re.findall(r"[^\W\d_]{5,}", pattern.replace("\\w", " ").replace("\\s", " ")
                                                                    .replace("\\S", " "))))


def _correct_toward(pattern: str, text: str) -> str:
    """Fix one typo in the guest's words toward the words of this regular expression ("днеьги" -> "деньги",
    "синул" -> "скинул"), with the same limits as word_close: same first letter, same last two letters of the word."""
    lits = _literals(pattern)
    if not lits:
        return text

    def fix(m: re.Match) -> str:
        w = m.group(0)
        if len(w) < FUZZY_MIN_LETTERS - 1 or not w.isalpha():
            return w
        # a word that already starts with a literal is left alone, unless it is one typo away from a LONGER
        # literal: "отказзаться" starts with "отказ" but means "отказаться" (v7)
        prefix = max((len(lit) for lit in lits if w.startswith(lit)), default=0)
        for lit in sorted(lits, key=len, reverse=True):
            if len(lit) <= prefix:
                break
            for k in (len(lit), len(lit) - 1, len(lit) + 1):
                p = w[:k]
                if len(p) == k and p[0] == lit[0] and p[-2:] == lit[-2:] and _one_edit(lit, p):
                    return lit + w[k:]
        return w
    return WORD.sub(fix, text)


def fuzzy_phrase(phrase: str, text: str) -> bool:
    words, msg = WORD.findall(phrase), WORD.findall(text)
    if not words or not any(len(w) >= FUZZY_MIN_LETTERS for w in words):
        return False
    n = len(words)
    return any(all(word_close(words[j], msg[i + j]) for j in range(n)) for i in range(len(msg) - n + 1))


def rule_weight(rule: str, text: str, has_image: bool, fuzzy: bool = True) -> float | None:
    """None when the rule does not match the (normalized) text. Otherwise how specific the match is:
    -1 for [any], 0 for [photo], and the length of the matched text for a phrase or a regular expression.
    fuzzy: a phrase also matches with other word forms and small typos, weighted a little below the exact match."""
    r = rule.strip()
    if r.lower() == PHOTO:
        return 0 if has_image else None
    if r.lower() == ANY:
        return -1 if (text or has_image) else None
    if r.startswith("re:"):
        try:
            m = re.search(r[3:], text, re.IGNORECASE)
            if not m and fuzzy:
                fixed = _correct_toward(r[3:], text)
                if fixed != text:
                    m = re.search(r[3:], fixed, re.IGNORECASE)
                    return max(1, len(m.group(0))) - 0.5 if m else None
        except re.error:
            return None
        return max(1, len(m.group(0))) if m else None
    phrase = normalize_text(r)
    if not phrase:
        return None
    if re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text):
        return len(phrase)
    return len(phrase) - 0.5 if fuzzy and fuzzy_phrase(phrase, text) else None


def fuzzy_on(scheme: dict) -> bool:
    """Word forms and typos are understood unless the scheme says "fuzzy_rules": false."""
    return scheme.get("fuzzy_rules") is not False


def rule_hit(rule: str, text: str, has_image: bool) -> str | None:
    """Returns "specific" or "any" when the rule matches the (normalized) text, else None."""
    w = rule_weight(rule, text, has_image)
    return None if w is None else ("any" if w < 0 else "specific")


QUESTION, NO_PHOTO = "[question]", "[no photo]"


def excluded(event: dict, text: str, has_image: bool) -> bool:
    """event["exclude"]: rules that stop the event from matching, e.g. "я ещё не оплатил" is not "оплатил".
    A phrase or "re:" rule (exact, no typo matching), "[question]" = the message has a "?", and a rule that starts
    with "[no photo]" counts only when there is no photo ("[no photo] re:позже": "паспорт пришлю позже")."""
    for rule in event.get("exclude") or []:
        if not isinstance(rule, str):
            continue
        r = rule.strip()
        if r.lower().startswith(NO_PHOTO):
            if has_image:
                continue
            r = r[len(NO_PHOTO):].strip()
            if not r:
                return True
        if r.lower() == QUESTION:
            if "?" in text:
                return True
        elif r and rule_weight(r, text, False, fuzzy=False) is not None:
            return True
    return False


def match_events(scheme: dict, session: dict, message: str | None, has_image: bool) -> tuple[str | None, list[str]]:
    """Deterministic recognition. Returns (event id or None, ids that tie when the choice is ambiguous).
    The most specific match wins: the longest phrase, then [photo], then [any]. Two different events with an
    equally specific match = ambiguous = no event."""
    text = normalize_text(message or "")
    fuzzy = fuzzy_on(scheme)
    best: dict[str, float] = {}
    for ev in _customer_events(scheme, session):
        if excluded(ev, text, has_image):
            continue
        weights = [w for w in (rule_weight(r, text, has_image, fuzzy) for r in ev.get("match") or [] if isinstance(r, str))
                   if w is not None]
        if weights:
            best[ev["id"]] = max(weights)
    if not best:
        return None, []
    top = max(best.values())
    winners = [e for e, w in best.items() if w == top]
    return (winners[0], []) if len(winners) == 1 else (None, winners)


# ---------- AI supervisor ----------

REVIEW_SYSTEM = """You supervise a rule-based chat bot of a business. The bot follows a fixed scenario and picks an event for each customer message with simple keyword rules, so it can be wrong.
Read the customer's new message and decide which ONE of the allowed events it really means, or null when it means none of them (a question, small talk, something outside the scenario, unclear).
- If the bot's choice is right, return the same event. Agree with the bot unless it is clearly wrong.
- Never invent event ids. Use only the listed ids or null.
Answer with one JSON object only: {"event": "<allowed event id or null>", "reason": "<a few words>"}"""


def _review(turn: dict, scheme: dict, bot_event: str | None, allowed: list[dict],
            client: Completer, vision_client: Completer | None) -> tuple[str | None, str]:
    session = turn["session"]
    state = _by_id(scheme["states"])[session["state"]]
    lines = []
    for e in allowed:
        rules = ", ".join(e.get("match") or [])
        lines.append(f"- {e['id']}: {e.get('name', '')}. {e.get('description', '')}" + (f" (bot rules: {rules})" if rules else ""))
    text = (
        f"Scenario: {scheme.get('name', '')}. {scheme.get('description', '')}\n"
        + (f"Owner's instructions: {scheme['ai_instructions']}\n" if scheme.get("ai_instructions") else "")
        + _live_text(scheme, session)
        + f"Current step: {state.get('name') or state['id']}. {state.get('description', '')}\n\n"
        "Allowed events:\n" + "\n".join(lines) + "\n\n"
        f"Conversation so far:\n{_history_text({'history': session['history'][:-1]})}\n\n"
        f"New customer message:\n{turn.get('message') or '(no text)'}\n\n"
        f"The bot's choice: {bot_event if bot_event else 'null (no rule matched)'}"
    )
    image = turn.get("image")
    if turn.get("attachment"):
        text += f"\n\nThe customer attached a document you cannot open: {turn['attachment']}"
    if image:
        text += "\n\nThe customer attached the image below. Look at it when you decide (for example: is it a passport or a payment receipt?)."
        content: Any = [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": image}}]
    else:
        content = text
    llm = (vision_client or client) if image else client
    data = extract_json(llm.complete([{"role": "system", "content": REVIEW_SYSTEM}, {"role": "user", "content": content}]))
    if not isinstance(data, dict):
        raise ValueError("not an object")
    event = data.get("event")
    if isinstance(event, str) and event.strip().lower() in ("", "null", "none"):
        event = None
    if event is not None and not isinstance(event, str):
        raise ValueError("the event is not text")
    if event is not None and event not in {e["id"] for e in allowed}:
        raise ValueError(f"'{event}' is not an allowed event here")
    return event, str(data.get("reason") or "")[:200]


def decide_step(turn: dict, scheme: dict, client: Completer | None = None, vision_client: Completer | None = None) -> dict:
    """Customer message -> turn["event"]. Rules first; with ai=True the supervisor checks the result."""
    session, trace = turn["session"], turn["trace"]
    bot_event, ambiguous = match_events(scheme, session, turn.get("message"), bool(turn.get("image") or turn.get("attachment")))
    trace["rule"] = bot_event
    if ambiguous:
        trace["rule_ambiguous"] = ambiguous
    turn["event"] = bot_event
    if not turn.get("ai") or (turn["ai"] == "help" and bot_event):
        return turn          # AI off, or "help" mode and the bot knows what to do
    allowed = _customer_events(scheme, session)
    if not allowed:
        trace["ai"] = {"verdict": "took_over", "reason": "the scenario accepts no customer message at this step"}
        return turn
    try:
        ai_event, reason = _review(turn, scheme, bot_event, allowed, client, vision_client)
    except (ValueError, json.JSONDecodeError) as exc:
        trace["ai"] = {"verdict": "error", "reason": f"the AI answer was not usable ({exc}); the bot's choice was kept"}
        return turn
    if ai_event == bot_event:
        verdict = "agreed" if bot_event else "took_over"
    else:
        verdict = "corrected" if ai_event else "took_over"
    trace["ai"] = {"verdict": verdict, "event": ai_event, "reason": reason}
    turn["event"] = ai_event
    return turn


# ---------- state machine ----------

def _guard_ok(tr: dict, facts: dict) -> bool:
    return tr.get("guard") is None or facts.get(tr["guard"]) is True


def _apply(turn: dict, scheme: dict, tr: dict, auto: bool) -> None:
    """Move the session along one transition and collect its facts, actions and fixed texts."""
    session, trace = turn["session"], turn["trace"]
    states = scheme_index(scheme).states
    session["state"] = tr["to"]
    trace["quiet"] = tr.get("quiet") is True        # "thanks", "ok": understood, and no answer is wanted
    session.setdefault("path", []).append(tr["to"])
    session["path"] = session["path"][-MAX_HISTORY:]
    for gid, val in (tr.get("set_facts") or {}).items():
        if isinstance(val, bool):
            session["facts"][gid] = val
    trace.setdefault("steps", []).append({"event": tr["event"], "from": tr["from"], "to": tr["to"],
                                          "transition": tr["id"], "auto": auto})
    trace.setdefault("actions", []).extend(list(tr.get("actions") or []) + list(states[tr["to"]].get("on_enter") or []))
    # an arrow back to the same phase (a question answered on the spot) does not repeat the phase's own text
    texts = (tr.get("say"),) if tr["from"] == tr["to"] else (tr.get("say"), states[tr["to"]].get("say"))
    for text in texts:
        if isinstance(text, str) and text.strip():
            trace.setdefault("says", []).append(live.fill(text.strip(), scheme, session.get("data") or {}))


def transition_step(turn: dict, scheme: dict) -> dict:
    """Fire turn["event"], then take every auto step the bot can take. A refused event changes nothing."""
    session, trace = turn["session"], turn["trace"]
    event = turn.get("event")
    if not event:
        return turn
    trace["event"] = event
    try:
        r = _machine(scheme, session).fire(event)
    except InvalidTransition as exc:
        trace["refused"] = str(exc)
        return turn
    trace["from"] = r.from_state
    index = scheme_index(scheme)
    _apply(turn, scheme, index.transitions[r.transition_id], False)
    seen = {session["state"]}      # phases entered in this turn; coming back to one of them would loop forever
    for _ in range(MAX_AUTO_STEPS):
        nxt = next((t for t in index.outgoing.get(session["state"], []) if t.get("auto") is True
                    and _guard_ok(t, session["facts"])), None)
        if nxt is None:
            break
        if nxt["to"] in seen:
            trace["auto_stopped"] = "the auto steps form a loop"
            break
        seen.add(nxt["to"])
        _apply(turn, scheme, nxt, True)
    trace["to"] = session["state"]
    trace["facts"] = dict(session["facts"])
    return turn


# ---------- reply ----------

RESPOND_SYSTEM = """You are the AI assistant of a business. A scripted bot normally talks to the customer; you step in because it has no fixed text for this moment. Write ONE short messenger message to the customer.
Rules:
- Write in the customer's language (the language of their last message; if there is none, the language of the scenario).
- Follow the owner's instructions and the scenario. Never promise or confirm anything that the scenario does not say.
- If there are "Actions to carry out now", your message must do exactly them, in order. Keep numbers, times and amounts exact.
- If an action sends a file, write it as [file: short name] inside the message.
- Otherwise answer the customer's message briefly, then lead them back to what the scenario is waiting for.
- If you cannot help within the scenario, say that a manager will answer.
- Do not mention bots, states, events or scenarios. Output only the message text."""


def _ai_reply(turn: dict, scheme: dict, client: Completer) -> str:
    session, trace = turn["session"], turn["trace"]
    state = _by_id(scheme["states"])[session["state"]]
    actions = _by_id(scheme.get("actions", []))
    events = _by_id(scheme["events"])
    todo = [f"- {actions[a].get('description') or a}" for a in trace.get("actions") or [] if a in actions]
    waiting = [f"- {e.get('name') or e['id']}: {e.get('description', '')}" for e in _customer_events(scheme, session)]
    if trace.get("to"):
        happened = f"Event \"{events[trace['event']].get('name') or trace['event']}\" was accepted; the scenario moved on."
    elif trace.get("refused"):
        happened = "The customer's message could not be accepted at this step."
    else:
        happened = "The customer's message does not fit the scenario at this step; nothing changed."
    text = (
        f"Scenario: {scheme.get('name', '')}. {scheme.get('description', '')}\n"
        + (f"Owner's instructions: {scheme['ai_instructions']}\n" if scheme.get("ai_instructions") else "")
        + _live_text(scheme, session)
        + f"What just happened: {happened}\n"
        f"Current step: {state.get('name') or state['id']}. {state.get('description', '')}"
        + (" This is the end of the process." if state.get("terminal") else "") + "\n\n"
        "Actions to carry out now:\n" + ("\n".join(todo) or "(none)") + "\n\n"
        "What the scenario is waiting for from the customer next:\n" + ("\n".join(waiting) or "(nothing from the customer right now)") + "\n\n"
        f"Conversation so far:\n{_history_text(session)}"
    )
    return strip_think(client.complete([{"role": "system", "content": RESPOND_SYSTEM}, {"role": "user", "content": text}]))


def respond_step(turn: dict, scheme: dict, client: Completer | None = None) -> dict:
    """Fixed texts when the steps have them; otherwise the AI (if on); otherwise the fallback message or silence.
    turn["messages"] holds the separate messages; turn["reply"] is all of them joined."""
    session, trace = turn["session"], turn["trace"]
    from_customer = bool(turn.get("message") or turn.get("image"))
    moved = bool(trace.get("to"))
    messages, by = [], None
    if trace.get("says"):
        messages, by = list(trace["says"]), "bot"
    elif trace.get("quiet") and "?" not in (turn.get("message") or ""):
        pass                                        # the bot waits: neither the AI nor the fallback writes
    elif turn.get("ai") and (from_customer or (moved and trace.get("actions"))):
        messages, by = [_ai_reply(turn, scheme, client)], "ai"
        if not trace.get("ai"):
            trace["ai"] = {"verdict": "took_over",
                           "reason": "this step has no bot text" if moved else "the bot could not continue"}
    elif from_customer and not moved and (scheme.get("fallback_message") or "").strip():
        messages, by = [live.fill(scheme["fallback_message"].strip(), scheme, session.get("data") or {})], "bot"
    elif from_customer:
        trace["silent"] = "this step has no bot text" if moved else "the bot did not understand and has no fallback message"
    messages = [m for m in messages if m]
    if messages:
        turn["messages"] = messages
        turn["reply"] = "\n\n".join(messages)
        trace["reply_by"] = by
        for m in messages:
            session["history"].append({"role": "assistant", "content": m, "by": by})
    return turn


# ---------- one turn ----------

def ai_mode(ai: Any) -> str | None:
    """None = AI off, "help" = only when the bot is stuck, "check" = also checks every customer message."""
    if ai is True or ai == "check":
        return "check"
    return "help" if ai == "help" else None



def prepare_turn(scheme: dict, session: dict | None, message: str | None, image: str | None, event: str | None,
                 ai: bool | str = False, data: dict | None = None, attachment: str | None = None) -> dict:
    """Build the turn dict and record the incoming message or event in the history.
    attachment: the name of a document (PDF) sent instead of a photo; the [photo] rules accept it too.
    data: live data for a NEW session (an existing session keeps its own session["data"])."""
    session = copy.deepcopy(session) if session else new_session(scheme, data=data)
    session.setdefault("facts", {})
    session.setdefault("history", [])
    states = _by_id(scheme["states"])
    if session.get("state") not in states:
        raise WorkflowError(f"the session is in state {session.get('state')!r}, which is not in the scheme. Restart the session.")
    if not session.get("path"):
        session["path"] = [session["state"]]
    live.apply(scheme, session)          # live conditions follow the data, every turn
    message = (message or "").strip() or None
    if event:
        if event not in _by_id(scheme["events"]):
            raise WorkflowError(f"unknown event '{event}'")
        name = _by_id(scheme["events"])[event].get("name") or event
        session["history"].append({"role": "event", "content": name})
        message = image = attachment = None
    elif message or image or attachment:
        session["history"].append({"role": "user", "content": ((message or "") + (" [photo attached]" if image else "")
                                                               + (f" [file attached: {attachment}]" if attachment else "")).strip()})
    session["history"] = session["history"][-MAX_HISTORY:]
    return {"session": session, "message": message, "image": image, "event": event or None, "ai": ai_mode(ai),
            "attachment": attachment, "trace": {}, "reply": None, "messages": []}


def run_turn(scheme: dict, session: dict | None = None, *, message: str | None = None, image: str | None = None,
             event: str | None = None, ai: bool | str = False, client: Completer | None = None,
             vision_client: Completer | None = None, data: dict | None = None, attachment: str | None = None) -> dict:
    """One turn without LangGraph. Give a customer `message` (and optional `image` data URL), or an `event` id for
    something that is not a customer message (staff, system, timer). ai="help" calls the AI only when the bot is
    stuck, ai="check" (or True) also lets it check every message; both need `client`.
    Returns {"session", "reply", "messages", "trace"}."""
    if ai_mode(ai) and client is None:
        raise WorkflowError("the AI supervisor is on but no model client was given")
    turn = prepare_turn(scheme, session, message, image, event, ai, data, attachment)
    if not turn["event"] and (turn["message"] or turn["image"] or turn["attachment"]):
        decide_step(turn, scheme, client, vision_client)
    transition_step(turn, scheme)
    respond_step(turn, scheme, client)
    return {"session": turn["session"], "reply": turn["reply"], "messages": turn["messages"], "trace": turn["trace"]}
