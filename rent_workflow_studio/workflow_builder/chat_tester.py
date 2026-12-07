"""Chat tester: real-sounding guests chat with the bot; every place where the bot fails is written down in a .txt file.

    python -m workflow_builder chattest schemes/zaselenie.json
    python -m workflow_builder chattest schemes/zaselenie.json --rounds 5 --ai-guest --ai help
    python -m workflow_builder chattest schemes/zaselenie.json --typos      (half of the messages get a typo)

How it works
  The chats are the same complete chats as in "test" (together they take every arrow of the graph). But the guest
  does not copy the bot's rules: it writes the way real people write, from guest_phrases.json (edit it, add messages
  from real chats), or with --ai-guest the AI (Qwen) writes as the guest. Every round uses other messages.
  After every guest message the tester checks that the bot went where the graph says. When it did not, that is a
  failure: it is written down, and the tester moves the chat on by hand (as the Simulate button does) so the rest of
  the chat is still tested.

What counts as a failure
  not_understood  no rule matched the message; the bot answered with the fallback text or stayed silent
  ambiguous       the message matched two events equally; the bot could not choose
  wrong_event     the bot understood the message as another event and went the wrong way
  refused         the bot understood the right event but the graph refused it here
  wrong_phase     the bot understood the right event but ended in another phase than expected
  silent          the bot went the right way but sent no text
  crash           the bot raised an error

The report (.txt) has: a summary, a bar graph of failures per phase and per guest step, then for every different
failure a graph of the chat's path through the phases with the place where it failed, and the chat between the guest
and the bot.
"""
from __future__ import annotations

import copy
import json
import random
import time
import traceback
from collections import Counter
from pathlib import Path

from . import chat, live
from .scenarios import PHOTO_DATA, _Exploration, _node, _plan
from .schema import validate

PHRASES_FILE = Path(__file__).resolve().parent.parent / "guest_phrases.json"
REPORTS_DIR = Path(__file__).resolve().parent.parent / "chat_test_reports"
GREETINGS = ["Здравствуйте! ", "Добрый день, ", "", "Привет, "]
KIND_TEXT = {
    "not_understood": "the bot did not understand the message",
    "ambiguous": "the message fits two events, the bot could not choose",
    "wrong_event": "the bot understood the message as something else",
    "refused": "the right event was refused here",
    "wrong_phase": "the bot went to another phase",
    "silent": "the bot went the right way but said nothing",
    "crash": "the bot raised an error",
}
SERIOUS = ("crash", "wrong_event", "not_understood", "ambiguous", "refused", "wrong_phase")


# ---------- what the guest writes ----------

def load_phrases(path: str | Path | None = None) -> dict[str, list[str]]:
    p = Path(path) if path else PHRASES_FILE
    if not p.is_file():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    return {k: [m for m in v if isinstance(m, str)] for k, v in data.items() if isinstance(v, list)}


def parse_message(raw: str) -> tuple[str | None, bool]:
    """'[photo] вот паспорт' -> ('вот паспорт', True); '[photo]' -> (None, True)."""
    raw = raw.strip()
    if raw.lower().startswith(chat.PHOTO):
        return raw[len(chat.PHOTO):].strip() or None, True
    return raw or None, False


def add_typo(raw: str, rng: random.Random) -> str:
    """One typo the way people make them on a phone: in the middle of a long word (not its first letter, not its
    last two), a letter swapped with its neighbour, doubled, dropped, or replaced by the next key."""
    photo = raw.lower().startswith(chat.PHOTO)
    body = raw[len(chat.PHOTO):] if photo else raw
    words = [m for m in chat.WORD.finditer(body) if len(m.group(0)) >= 6 and m.group(0).isalpha()]
    if not words:
        return raw
    m = rng.choice(words)
    w = m.group(0)
    i = rng.randrange(1, len(w) - 3)
    kind = rng.choice(["swap", "double", "drop", "near"])
    if kind == "swap":
        w2 = w[:i] + w[i + 1] + w[i] + w[i + 2:]
    elif kind == "double":
        w2 = w[:i] + w[i] + w[i:]
    elif kind == "drop":
        w2 = w[:i] + w[i + 1:]
    else:
        w2 = w[:i] + NEAR.get(w[i].lower(), w[i]) + w[i + 1:]
    body = body[:m.start()] + w2 + body[m.end():]
    return (chat.PHOTO + body) if photo else body


NEAR = dict(zip("йцукенгшщзхфывапролджэячсмитьбю", "цукенгшщзхъывапролджэёчсмитьбюж"))


def made_from_rules(event: dict) -> list[str]:
    """Messages for an event that guest_phrases.json does not list: its rules, written like a person would."""
    out = []
    for i, rule in enumerate(r.strip() for r in event.get("match") or [] if isinstance(r, str)):
        low = rule.lower()
        if low == chat.PHOTO:
            out.append("[photo]")
        elif low == chat.ANY:
            out.append("Подскажите, пожалуйста, один момент")
        elif not rule.startswith("re:"):
            out.append(GREETINGS[i % len(GREETINGS)] + rule[:1].upper() + rule[1:] + ("!" if i % 2 else ""))
    return out


class AIGuest:
    """The AI (Qwen) writes the guest's next message. Falls back to the phrase list when the AI cannot be reached."""
    SYSTEM = ("Ты гость, который снял квартиру посуточно и переписывается с ботом в мессенджере. Пиши одно короткое "
              "сообщение, как пишет обычный человек: по-русски, естественно, иногда с ошибками или без знаков "
              "препинания. Не повторяй слова бота. Выведи только текст сообщения.")

    def __init__(self, client):
        self.client = client
        self.broken: str | None = None

    def write(self, meaning: str, history: list[dict]) -> str | None:
        if self.broken:
            return None
        talk = "\n".join(("Гость: " if h["role"] == "user" else "Бот: ") + h["content"]
                         for h in history[-8:] if h.get("role") in ("user", "assistant")) or "(пока ничего)"
        prompt = f"Переписка:\n{talk}\n\nНапиши следующее сообщение гостя. Смысл сообщения: {meaning}"
        try:
            text = chat.strip_think(self.client.complete([{"role": "system", "content": self.SYSTEM},
                                                          {"role": "user", "content": prompt}]))
        except Exception as exc:          # unreachable model: use the phrase list for the rest of the run
            self.broken = str(exc)
            return None
        return text.strip().strip('"«»').strip() or None


# ---------- one chat ----------

def _classify(trace: dict, intended: str) -> tuple[str, str]:
    if trace.get("rule_ambiguous") and not trace.get("event"):
        return "ambiguous", "it matched " + " and ".join(f"'{e}'" for e in trace["rule_ambiguous"])
    got = trace.get("event")
    if not got:
        ai = trace.get("ai") or {}
        return "not_understood", ("the AI took over: " + ai.get("reason", "")) if ai else "no rule matched"
    if got != intended:
        by = " (chosen by the AI)" if (trace.get("ai") or {}).get("verdict") == "corrected" else ""
        return "wrong_event", f"understood as '{got}'{by}"
    if trace.get("refused"):
        return "refused", trace["refused"]
    return "wrong_phase", "the right event, but the graph took another arrow"


def play_chat(x: _Exploration, start: tuple, events: list[str], pick, *, ai=None, client=None,
              vision_client=None, ai_guest: AIGuest | None = None) -> dict:
    """pick(event_id) -> raw guest message. Returns the chat with its steps and failures."""
    scheme = x.scheme
    session = chat.new_session(scheme, data=x.start_data[start])
    session["facts"] = {f: True for f in start[1]}
    live.apply(scheme, session)
    cur = start
    steps: list[dict] = []
    failures: list[dict] = []
    for event in events:
        expected = x.edges[cur][event][0]
        step = {"event": event, "event_name": x.ename(event), "from": cur[0], "expected": expected[0]}
        if not x.is_customer(event):
            step["who"] = x.events[event].get("source") or "system"
            out = chat.run_turn(scheme, session, event=event)
        else:
            raw = None
            if ai_guest:
                ev = x.events[event]
                raw = ai_guest.write(ev.get("description") or ev.get("name") or event, session.get("history") or [])
                step["by_ai"] = raw is not None
            if raw is None:
                raw = pick(event)
            text, photo = parse_message(raw) if raw is not None else (None, False)
            step["who"] = "guest"
            step["text"] = ("[photo] " if photo else "") + (text or "")
            before = copy.deepcopy(session)
            failure = None
            try:
                if raw is None:
                    raise LookupError("there is no guest message for this event (no rules and no phrases)")
                out = chat.run_turn(scheme, session, message=text, image=PHOTO_DATA if photo else None,
                                    ai=ai, client=client, vision_client=vision_client)
                got = _node(out["session"])
                if got != expected:
                    kind, detail = _classify(out["trace"], event)
                    failure = {"kind": kind, "detail": detail, "landed": got[0], "bot": out["messages"]}
                elif not out["messages"]:
                    failure = {"kind": "silent", "detail": "no text after this step", "landed": got[0], "bot": []}
                ai_note = out["trace"].get("ai")
                if ai_note and not failure:
                    step["ai"] = f"AI {ai_note.get('verdict')}: {ai_note.get('reason', '')}"
            except Exception as exc:
                out = None
                failure = {"kind": "crash", "detail": f"{type(exc).__name__}: {exc}", "landed": cur[0], "bot": [],
                           "traceback": traceback.format_exc(limit=4)}
            if failure:
                failure.update({"step": len(steps), "phase": cur[0], "event": event, "message": step["text"],
                                "expected": expected[0], "allowed": _allowed(x, before)})
                failures.append(failure)
                step["failure"] = failure
                if failure["kind"] != "silent":
                    step["bot_failed"] = out["messages"] if out else []
                    out = chat.run_turn(scheme, before, event=event)        # move on by hand, like Simulate
                    step["by_hand"] = True
        session = out["session"]
        step["bot"] = out["messages"]
        step["phase"] = session["state"]
        steps.append(step)
        cur = _node(session)
        if cur != expected:           # the graph itself went elsewhere: stop this chat
            break
    return {"live": live.describe(scheme, x.start_data[start]) if live.variables(scheme) else "",
            "conditions": sorted(start[1]), "steps": steps, "failures": failures, "end": session["state"]}


def _allowed(x: _Exploration, session: dict) -> list[str]:
    out = []
    for e in chat._customer_events(x.scheme, session):
        rules = [r for r in e.get("match") or [] if isinstance(r, str)]
        out.append(f"{e['id']}: " + (", ".join(rules[:8]) + (" ..." if len(rules) > 8 else "") if rules else "(no rules)"))
    return out


# ---------- whole run ----------

def run(scheme: dict, *, rounds: int = 3, seed: int = 1, phrases: dict | None = None, ai=None, client=None,
        vision_client=None, guest_client=None, max_chats: int | None = None, typos: bool = False) -> dict:
    res = validate(scheme)
    if not res.ok:
        raise ValueError("the scheme is not valid: " + "; ".join(res.errors[:5]))
    phrases = load_phrases() if phrases is None else phrases
    x = _Exploration(scheme)
    plans = _plan(x)[:max_chats] if max_chats else _plan(x)
    rng = random.Random(seed)
    used: dict[str, int] = {}
    ai_guest = AIGuest(guest_client) if guest_client else None

    def pick(event_id: str) -> str | None:
        options = phrases.get(event_id) or made_from_rules(x.events[event_id])
        if not options:
            return None
        i = used.get(event_id, rng.randrange(len(options)))      # go through all phrases, from a random start
        used[event_id] = i + 1
        raw = options[i % len(options)]
        return add_typo(raw, rng) if typos and rng.random() < 0.5 else raw

    chats = []
    started = time.time()
    for r in range(1, rounds + 1):
        for n, (start, events) in enumerate(plans, 1):
            c = play_chat(x, start, events, pick, ai=ai, client=client, vision_client=vision_client, ai_guest=ai_guest)
            c["round"], c["number"] = r, n
            chats.append(c)
    messages = sum(1 for c in chats for s in c["steps"] if s["who"] == "guest")
    failed = [f for c in chats for f in c["failures"]]
    return {"scheme_name": scheme.get("name") or "", "x": x, "chats": chats, "rounds": rounds, "seed": seed, "typos": typos,
            "guest_messages": messages, "failures": failed, "seconds": round(time.time() - started, 1),
            "ai": ai or "off", "ai_guest": ("on" if ai_guest and not ai_guest.broken else
                                           f"off (the AI could not be reached: {ai_guest.broken})" if ai_guest else "off")}


# ---------- the report ----------

def _percent(part: int, whole: int) -> str:
    """100% only when it is all; otherwise one decimal (99.5%), never rounded up to 100%."""
    if part == whole:
        return "100%"
    return f"{min(99.9, int(1000 * part / whole) / 10):g}%"


def _bar(counter: Counter, label, width: int = 30) -> list[str]:
    if not counter:
        return ["  (none)"]
    top = max(counter.values())
    names = {k: label(k) for k in counter}
    pad = min(max(len(v) for v in names.values()), 48)
    return [f"  {names[k][:pad].ljust(pad)} │{'█' * max(1, round(v * width / top))} {v}"
            for k, v in counter.most_common()]


def _path_graph(x: _Exploration, c: dict, fail_step: int) -> list[str]:
    """The chat's path through the phases, as a vertical graph, with the failure marked."""
    out = [f"  ● {x.name(c['steps'][0]['from'])}   (start)" if c["steps"] else "  ● (start)"]
    for i, s in enumerate(c["steps"]):
        who = "GUEST" if s["who"] == "guest" else f"[{s['who']}]"
        what = s.get("text") if s["who"] == "guest" else s["event_name"]
        f = s.get("failure")
        if i == fail_step and f:
            out.append("  │")
            out.append(f"  │  {who}: {what}")
            out.append(f"  ✗  FAILED HERE: {KIND_TEXT[f['kind']]} ({f['detail']})")
            out.append(f"  ┆     wanted: '{s['event']}' → {x.name(f['expected'])}")
            out.append(f"  ┆     bot:    {'stayed in' if f['landed'] == s['from'] else 'went to'} {x.name(f['landed'])}"
                       + (f", answered \"{_short(' / '.join(f['bot']))}\"" if f["bot"] else ", answered nothing"))
            out.append("  ┆")
            out.append(f"  ○ {x.name(f['expected'])}   (where the bot should be)")
            return out
        mark = "  ⚠ " if f else "  │  "
        out.append("  │")
        out.append(f"{mark}{who}: {what}" + ("   (moved on by hand)" if s.get("by_hand") else ""))
        out.append("  ▼")
        out.append(f"  ● {x.name(s['phase'])}")
    return out


def _short(text: str, n: int = 110) -> str:
    text = text.replace("\n", " ")
    return text if len(text) <= n else text[:n - 1] + "…"


def _transcript(x: _Exploration, c: dict, fail_step: int) -> list[str]:
    out = []
    for i, s in enumerate(c["steps"]):
        if s["who"] == "guest":
            out.append(f"  GUEST: {s['text']}" + ("   (written by the AI guest)" if s.get("by_ai") else ""))
        else:
            out.append(f"  [{s['who']}] {s['event_name']}")
        f = s.get("failure")
        if f and s.get("by_hand"):
            for m in s.get("bot_failed") or []:
                out.append("    BOT: " + m.replace("\n", " "))
            if not s.get("bot_failed"):
                out.append("    BOT: (nothing)")
            out.append(f"    {'✗' if i == fail_step else '⚠'} {KIND_TEXT[f['kind']]}: {f['detail']}. "
                       f"Tester moves on by hand: '{s['event']}'")
        for m in s["bot"]:
            out.append("    BOT: " + m.replace("\n", " "))
        if f and not s.get("by_hand"):
            out.append(f"    {'✗' if i == fail_step else '⚠'} {KIND_TEXT[f['kind']]}")
        if s.get("ai"):
            out.append(f"    ({s['ai']})")
        out.append(f"    (phase: {x.name(s['phase'])})")
    return out


def format_report(report: dict) -> str:
    x: _Exploration = report["x"]
    chats, failures = report["chats"], report["failures"]
    serious = [f for f in failures if f["kind"] in SERIOUS]
    L = []
    L.append(f"CHAT TEST REPORT — {report['scheme_name']}")
    L.append(f"Made: {time.strftime('%Y-%m-%d %H:%M')}.  Rounds: {report['rounds']} (seed {report['seed']}"
             f"{', with typos' if report.get('typos') else ''}).  "
             f"AI helping the bot: {report['ai']}.  AI writing as the guest: {report['ai_guest']}.")
    L.append(f"Chats: {len(chats)}.  Guest messages: {report['guest_messages']}.  "
             f"Failures: {len(serious)} (+{len(failures) - len(serious)} silent).  "
             f"Chats with a failure: {sum(1 for c in chats if c['failures'])} of {len(chats)}.  Time: {report['seconds']} s")
    if report["guest_messages"]:
        ok = report["guest_messages"] - len(serious)
        L.append(f"The bot understood {ok} of {report['guest_messages']} guest messages "
                 f"({_percent(ok, report['guest_messages'])}).")
    L.append("")
    if not failures:
        L.append("NO FAILURES: the bot understood every guest message and always went where the graph says.")
        return "\n".join(L)

    L.append("GRAPH 1. WHERE THE BOT FAILS (failures per phase, silent steps not counted)")
    L += _bar(Counter(f["phase"] for f in serious), x.name)
    L.append("")
    L.append("GRAPH 2. WHAT THE GUEST WANTED (failures per guest step, silent steps not counted)")
    L += _bar(Counter(f["event"] for f in serious), lambda e: f"{x.ename(e)} ({e})" if x.ename(e) != e else e)
    L.append("")
    L.append("GRAPH 3. KIND OF FAILURE (silent included)")
    L += _bar(Counter(f["kind"] for f in failures), lambda k: f"{k} — {KIND_TEXT[k]}")
    L.append("")

    order = _groups(chats)
    L.append(f"NOTES: {len(order)} different failure(s)")
    L.append("")
    L.append("SHORT LIST")
    for i, ((phase, event, msg, kind), items) in enumerate(order, 1):
        L.append(f"  {i:>3}. [{kind}] in '{x.name(phase)}': \"{msg}\" (meant '{event}')"
                 + (f" — {len(items)} times" if len(items) > 1 else ""))
    for i, ((phase, event, msg, kind), items) in enumerate(order, 1):
        c, f = items[0]
        L.append("")
        L.append("=" * 100)
        L.append(f"FAILURE {i}. [{kind}] {KIND_TEXT[kind]}")
        L.append("=" * 100)
        L.append(f"Phase:          {x.name(phase)} ({phase})")
        L.append(f"Guest wrote:    \"{msg}\"")
        L.append(f"Guest meant:    {x.ename(event)} ({event}) → should go to {x.name(f['expected'])}")
        L.append(f"What happened:  {f['detail']}")
        L.append(f"Seen:           {len(items)} time(s); first in round {c['round']}, chat {c['number']}")
        if c["live"]:
            L.append(f"Live conditions: {c['live']}")
        if f.get("traceback"):
            L.append("Error:")
            L += ["  " + line for line in f["traceback"].rstrip().splitlines()]
        L.append("What the bot can understand in this phase (rules):")
        L += [f"  - {a}" for a in f["allowed"]] or ["  (nothing)"]
        L.append("Fix: " + _hint(kind, event, msg))
        L.append("")
        L.append("Path through the graph:")
        L += _path_graph(x, c, f["step"])
        L.append("")
        L.append("Chat between the guest and the bot:")
        L += _transcript(x, c, f["step"])
    return "\n".join(L)


def _groups(chats: list[dict]) -> list[tuple]:
    """Every different failure once (the same message in the same phase meaning the same thing), worst first."""
    groups: dict[tuple, list] = {}
    for c in chats:
        for f in c["failures"]:
            groups.setdefault((f["phase"], f["event"], f["message"], f["kind"]), []).append((c, f))
    return sorted(groups.items(), key=lambda kv: (SERIOUS.index(kv[0][3]) if kv[0][3] in SERIOUS else 99, -len(kv[1])))


def to_json(report: dict) -> dict:
    """What the editor needs: counts per phase for the marks on the graph, and every different failure with its
    path and chat. Plus the full text report to save."""
    x: _Exploration = report["x"]
    failures = report["failures"]
    serious = [f for f in failures if f["kind"] in SERIOUS]
    items = []
    for (phase, event, msg, kind), group in _groups(report["chats"]):
        c, f = group[0]
        items.append({"kind": kind, "kind_text": KIND_TEXT[kind], "phase": phase, "phase_name": x.name(phase),
                      "event": event, "event_name": x.ename(event), "message": msg, "detail": f["detail"],
                      "expected": f["expected"], "expected_name": x.name(f["expected"]), "times": len(group),
                      "allowed": f["allowed"], "hint": _hint(kind, event, msg), "live": c["live"],
                      "path": "\n".join(_path_graph(x, c, f["step"])), "chat": "\n".join(_transcript(x, c, f["step"]))})
    return {
        "summary": {"chats": len(report["chats"]), "guest_messages": report["guest_messages"], "failures": len(serious),
                    "silent": len(failures) - len(serious), "understood": report["guest_messages"] - len(serious),
                    "rounds": report["rounds"], "typos": report.get("typos", False), "seconds": report["seconds"]},
        "by_phase": dict(Counter(f["phase"] for f in serious)),
        "silent_by_phase": dict(Counter(f["phase"] for f in failures if f["kind"] == "silent")),
        "failures": items,
        "report_text": format_report(report),
    }


def _hint(kind: str, event: str, msg: str) -> str:
    words = msg.replace("[photo]", "").strip()
    if kind == "not_understood":
        return f"add a rule to '{event}' (\"Guest says\") that matches \"{words}\", or switch on AI help."
    if kind == "ambiguous":
        return "make one of the two rules longer (more specific), or remove the shared word from one event."
    if kind == "wrong_event":
        return f"a rule of another event matched first; add a longer rule to '{event}' or narrow the other event's rule."
    if kind == "silent":
        return "give the arrow or the phase it enters a bot text (say)."
    if kind == "crash":
        return "see the error above."
    return "check the guards of this event's arrows in this phase."


def save_report(report: dict, path: str | Path | None = None) -> Path:
    p = Path(path) if path else REPORTS_DIR / f"chat_test_{time.strftime('%Y%m%d-%H%M%S')}.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(format_report(report) + "\n", encoding="utf-8")
    return p
