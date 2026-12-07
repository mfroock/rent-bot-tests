"""Learn from real chats: which guest messages the bot did not understand by itself, and turn them into rules.

    python -m inbox learn                      report on all logged messages -> data/learn_<date>.txt
    python -m inbox learn --days 14            only the last 14 days
    python -m inbox learn --to-phrases         also add the messages to the chat tester (guest_phrases.json)
    python -m inbox learn --add-rules          also add short messages as "Guest says" rules (asks first, saves a copy)

Since this version the inbox writes down every guest message with the phase it came in and what the bot did
(table "turns"). This command reads that and checks every message the bot did not handle alone AGAIN with the
scheme as it is now, so after you add rules the fixed ones show as fixed.

What the guest meant is known when the AI (Qwen) chose the step: those messages can become rules and tester phrases.
When the AI only wrote a reply itself, or was off, the meaning is not known: they are listed for you to look at.
Guest messages answered by a manager are listed too (also from chats before this version, without a phase).
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

from .config import ROOT, Config
from .engine import wf_chat                    # also puts rent_workflow_studio on sys.path
from .store import Store

from workflow_builder.store import load_scheme, save_scheme   # noqa: E402

OUTCOME_TEXT = {
    "ai_corrected": "the bot's rules missed it, the AI chose the step",
    "ai_took_over": "nothing fit, the AI answered by itself",
    "not_understood": "the bot did not understand (fallback text)",
    "ambiguous": "it fit two steps, the bot could not choose",
    "silent": "the bot moved on but sent nothing",
    "manager": "a manager answered",
}
MAX_RULE_WORDS = 6
PHRASES = ROOT.parent / "rent_workflow_studio" / "guest_phrases.json"


def clean(text: str) -> str:
    """A message as a rule: small letters, ё = е, no punctuation at the ends, single spaces."""
    t = wf_chat.normalize_text(text)
    t = re.sub(r"[^\w\s-]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def check_now(scheme: dict, turn: dict) -> str | None:
    """The event the bot's rules choose for this message in its phase, with the scheme as it is now."""
    states = {s["id"] for s in scheme["states"]}
    if turn["state"] not in states:
        return None
    session = {"state": turn["state"], "facts": turn["facts"], "data": turn["data"], "history": []}
    return wf_chat.match_events(scheme, session, turn["text"], bool(turn["image"]))[0]


def collect(store: Store, scheme: dict, since: float = 0) -> dict:
    states = {s["id"]: s.get("name") or s["id"] for s in scheme["states"]}
    events = {e["id"]: e.get("name") or e["id"] for e in scheme["events"]}
    turns = store.turns(since)
    misses = []
    for t in turns:
        if t["outcome"] == "understood":
            continue
        meant = t["ai_event"] or ""
        now = check_now(scheme, t)
        if t["state"] not in states:
            status = "phase not in the scheme any more"
        elif meant and now == meant:
            status = "FIXED: the rules understand it now"
        elif now and not meant:
            status = f"the rules now choose '{now}' (check that this is right)"
        elif now and meant and now != meant:
            status = f"STILL WRONG: the rules now choose '{now}'"
        elif t["outcome"] == "silent":
            status = "the step has no bot text"
        else:
            status = "STILL MISSED"
        misses.append({**t, "meant": meant, "now": now or "", "status": status})

    # guest messages that a manager answered (also in chats from before the log): the last guest message before it
    by_message = {t["message_id"]: t for t in turns if t["message_id"]}
    manager = []
    last_client = None
    last_chat = None
    for m in store.all_messages(since):
        if m["chat_id"] != last_chat:
            last_client, last_chat = None, m["chat_id"]
        if m["sender"] == "client":
            last_client = m
        elif m["sender"] in ("bot", "ai"):
            last_client = None
        elif m["sender"] == "manager" and last_client:
            t = by_message.get(last_client["id"])
            if not t or t["outcome"] == "understood":     # the others are already in the list above
                manager.append({"chat_id": m["chat_id"], "text": last_client["text"], "image": bool(last_client["image"]),
                                "state": t["state"] if t else "", "answer": m["text"]})
            last_client = None
    return {"turns": len(turns), "understood": sum(1 for t in turns if t["outcome"] == "understood"),
            "misses": misses, "manager": manager, "states": states, "events": events}


def _bar(counter: Counter, width: int = 30) -> list[str]:
    if not counter:
        return ["  (none)"]
    top, pad = max(counter.values()), min(max(len(k) for k in counter), 44)
    return [f"  {k[:pad].ljust(pad)} │{'█' * max(1, round(v * width / top))} {v}" for k, v in counter.most_common()]


def format_report(r: dict, scheme_path: Path, since: float) -> str:
    st, ev = r["states"], r["events"]
    name = lambda s: st.get(s, s or "(phase unknown)")       # noqa: E731
    L = [f"LEARN FROM REAL CHATS — scheme {scheme_path.name}",
         f"Made: {time.strftime('%Y-%m-%d %H:%M')}.  Messages since: "
         + (time.strftime('%Y-%m-%d', time.localtime(since)) if since else "the start of the log")]
    if not r["turns"] and not r["manager"]:
        L.append("")
        L.append("Nothing logged yet. The inbox writes down guest messages from this version on: let it run with real "
                 "guests, then run this again.")
        return "\n".join(L)
    misses = r["misses"]
    still = [m for m in misses if not m["status"].startswith("FIXED")]
    L.append(f"Guest messages logged: {r['turns']}.  The bot handled alone: {r['understood']}"
             + (f" ({round(100 * r['understood'] / r['turns'])}%)" if r["turns"] else "")
             + f".  Not alone: {len(misses)}, fixed since: {len(misses) - len(still)}, still to do: {len(still)}."
             + f"  Answered by a manager: {len(r['manager'])}.")
    L.append("")
    L.append("GRAPH 1. WHERE THE BOT STILL NEEDS HELP (messages per phase)")
    L += _bar(Counter(name(m["state"]) for m in still) + Counter(name(m["state"]) for m in r["manager"]))
    L.append("")
    L.append("GRAPH 2. WHAT THE GUESTS MEANT (when the AI chose the step)")
    L += _bar(Counter(f"{ev.get(m['meant'], m['meant'])}" for m in still if m["meant"]))
    L.append("")
    L.append("GRAPH 3. WHAT HAPPENED")
    L += _bar(Counter(OUTCOME_TEXT.get(m["outcome"], m["outcome"]) for m in misses)
              + Counter(OUTCOME_TEXT["manager"] for _ in r["manager"]))

    groups: dict[tuple, list] = {}
    for m in misses:
        groups.setdefault((m["state"], clean(m["text"]) + (" [photo]" if m["image"] else "")), []).append(m)
    by_phase: dict[str, list] = {}
    for (state, _), items in groups.items():
        by_phase.setdefault(state, []).append(items)
    for state, lists in sorted(by_phase.items(), key=lambda kv: -sum(len(i) for i in kv[1])):
        L.append("")
        L.append("=" * 100)
        L.append(f"PHASE: {name(state)} ({state})")
        L.append("=" * 100)
        for items in sorted(lists, key=lambda i: (i[0]["status"].startswith("FIXED"), -len(i))):
            m = items[0]
            text = (m["text"] or "") + ("  [photo]" if m["image"] else "")
            L.append(f"  GUEST: \"{text}\"" + (f"   — {len(items)} times" if len(items) > 1 else ""))
            L.append(f"     what happened: {OUTCOME_TEXT.get(m['outcome'], m['outcome'])}"
                     + (f"; the rules chose '{m['rule']}'" if m["rule"] else ""))
            if m["meant"]:
                L.append(f"     guest meant:   {ev.get(m['meant'], m['meant'])} ({m['meant']})  (the AI's choice)")
            L.append(f"     now:           {m['status']}")
            L.append(f"     chats:         {', '.join(sorted({str(i['chat_id']) for i in items}))}")
    if r["manager"]:
        L.append("")
        L.append("=" * 100)
        L.append("ANSWERED BY A MANAGER (the bot's step is not known: look and add rules by hand)")
        L.append("=" * 100)
        for m in r["manager"]:
            L.append(f"  chat {m['chat_id']}, phase {name(m['state'])}:")
            L.append(f"     GUEST:   \"{m['text']}\"" + ("  [photo]" if m["image"] else ""))
            L.append(f"     MANAGER: \"{m['answer'][:200]}\"")
    return "\n".join(L)


# ---------- turning messages into rules and tester phrases ----------

def rule_candidates(r: dict, scheme: dict) -> list[dict]:
    """Short messages with a known meaning that the rules still miss. Each would be checked before it is added."""
    seen, out = set(), []
    for m in r["misses"]:
        if not m["meant"] or m["status"].startswith("FIXED") or not m["text"]:
            continue
        rule = clean(m["text"])
        if not rule or len(rule.split()) > MAX_RULE_WORDS or (m["meant"], rule) in seen:
            continue
        seen.add((m["meant"], rule))
        out.append({"event": m["meant"], "rule": rule, "turn": m})
    return out


def add_rules(scheme_path: Path, candidates: list[dict], all_turns: list[dict]) -> tuple[list, list]:
    """Adds each rule only if, with it, its own message is understood right AND no message that the bot understood
    before is now understood differently. Returns (added, skipped with the reason)."""
    scheme = load_scheme(scheme_path)
    events = {e["id"]: e for e in scheme["events"]}
    good = [t for t in all_turns if t["outcome"] == "understood"]
    before = {t["id"]: check_now(scheme, t) for t in good}
    added, skipped = [], []
    for c in candidates:
        ev = events.get(c["event"])
        if not ev:
            skipped.append((c, "the event is not in the scheme"))
            continue
        rules = ev.setdefault("match", [])
        if c["rule"] in rules:
            skipped.append((c, "the rule is already there"))
            continue
        rules.append(c["rule"])
        if check_now(scheme, c["turn"]) != c["event"]:
            rules.remove(c["rule"])
            skipped.append((c, "with it the message is still not understood right (another rule wins or ties)"))
            continue
        broken = [t for t in good if check_now(scheme, t) != before[t["id"]]]
        if broken:
            rules.remove(c["rule"])
            skipped.append((c, f"it would change {len(broken)} message(s) the bot understood before, "
                               f"e.g. \"{broken[0]['text']}\""))
            continue
        added.append(c)
    if added:
        backup = scheme_path.with_name(f"{scheme_path.stem}_before_learn_{time.strftime('%Y%m%d-%H%M%S')}.json")
        shutil.copyfile(scheme_path, backup)
        save_scheme(scheme, scheme_path)
        print(f"Saved {scheme_path} (copy before: {backup.name})")
    return added, skipped


def add_phrases(path: Path, r: dict) -> int:
    """Real messages with a known meaning go into the chat tester's phrase file, so it tests them from now on."""
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    n = 0
    for m in r["misses"]:
        if not m["meant"] or not (m["text"] or m["image"]):
            continue
        phrase = ("[photo] " if m["image"] else "") + (m["text"] or "").strip()
        phrase = phrase.strip()
        lst = data.setdefault(m["meant"], [])
        if phrase not in lst:
            lst.append(phrase)
            n += 1
    if n:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="inbox learn", description="Learn from real chats what the bot does not understand")
    ap.add_argument("--data", default=str(ROOT / "data"), help="folder with inbox.db")
    ap.add_argument("--scheme", help="scheme file (default: the one the inbox uses, from config.json)")
    ap.add_argument("--days", type=float, help="only messages of the last N days")
    ap.add_argument("-o", "--output", help="report file (default: data/learn_<date>.txt)")
    ap.add_argument("--to-phrases", nargs="?", const=str(PHRASES), metavar="FILE",
                    help="add the messages with a known meaning to the chat tester's guest_phrases.json")
    ap.add_argument("--add-rules", action="store_true", help="add short messages as rules to the scheme (asks first)")
    ap.add_argument("--yes", action="store_true", help="with --add-rules: do not ask")
    args = ap.parse_args(argv)

    db = Path(args.data) / "inbox.db"
    if not db.is_file():
        print(f"No database at {db}. Run this in the operator_chat folder of the inbox you use.", file=sys.stderr)
        return 1
    config = Config()
    scheme_path = Path(args.scheme) if args.scheme else config.scheme_dir() / (config.get()["scheme"] + ".json")
    scheme = load_scheme(scheme_path)
    store = Store(db)
    since = time.time() - args.days * 86400 if args.days else 0
    r = collect(store, scheme, since)
    out = Path(args.output) if args.output else Path(args.data) / f"learn_{time.strftime('%Y%m%d-%H%M%S')}.txt"
    text = format_report(r, scheme_path, since)
    out.write_text(text + "\n", encoding="utf-8")
    print("\n".join(text.split("\n=====")[0].splitlines()[:30]))
    print(f"\nFull report: {out}")

    if args.to_phrases:
        n = add_phrases(Path(args.to_phrases), r)
        print(f"Chat tester: {n} real message(s) added to {args.to_phrases}")

    if args.add_rules:
        cands = rule_candidates(r, scheme)
        if not cands:
            print("Rules: nothing to add (only short messages whose meaning the AI chose can become rules).")
            return 0
        print(f"\nRules that would be added to {scheme_path.name}:")
        for c in cands:
            print(f"  {c['event']}  +=  \"{c['rule']}\"")
        if not args.yes and input("Add them? Each is checked first. [y/N] ").strip().lower() not in ("y", "yes", "д", "да"):
            print("Nothing added.")
            return 0
        added, skipped = add_rules(scheme_path, cands, store.turns(since))
        for c in added:
            print(f"  added:   {c['event']} += \"{c['rule']}\"")
        for c, why in skipped:
            print(f"  skipped: {c['event']} += \"{c['rule']}\": {why}")
        if added:
            print("Run the chat tester (chat_test.bat) to check the whole scheme.")
    return 0
