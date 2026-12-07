"""Off-script test: guests who do not follow the scenario.

    python tools/offscript_test.py                      dev set (used to improve the bot)
    python tools/offscript_test.py --holdout            hidden set (never tune the scheme on it)
    python tools/offscript_test.py --scheme schemes/zaselenie.json --typos

Two parts, one score:
  1. Steps: every chat of the graph is played with messy guest messages (chat_tester), the bot must go the right way.
  2. Off-script: in EVERY phase where the bot waits for the guest, each off-script message (small talk, questions
     about the flat or about another step, "as I wrote above", "can I get a discount", ...) is sent. The bot must
     NOT take it as a step. Allowed: no step (the owner is notified), or a question step where the phase has one.
     Also allowed: a step that keeps the guest in the same phase (e.g. "the guest writes while the owner has the chat").
     A discount / extra-guest / pets request may only go to the owner (a "non basic" question) or nowhere.
Goal: each part at least 85 % on the hidden set (they are not mixed into one number).
"""
from __future__ import annotations

import argparse
import copy
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from workflow_builder import chat, chat_tester, live  # noqa: E402
from workflow_builder.scenarios import _Exploration, _session  # noqa: E402

SETS = ROOT / "chat_test_reports"
OFF_DIR = SETS / "offscript_20261128"
STEP_FILES = {"dev": SETS / "ai_test_20261128" / "messy_guest_messages.json",
              "holdout": SETS / "ai_test_20261128" / "new_guest_messages.json"}
QUESTION = {"guest_has_questions", "ask_based_question", "basic_question_while_waiting", "has_questions", "basic",
            "yes_more", "debt_question", "cancel_terms_question", "non_basic", "non_basic_question_while_waiting"}
OWNER = {"non_basic", "non_basic_question_while_waiting"}           # questions the owner answers
DISCOUNT_STEP = "v6_discount"
DISCOUNT_WORDS = re.compile(r"скидк|скидоч|дешев|торгу|торгов(ат|ать)|цен\w*.{0,30}(ниже|меньше|снизи)", re.I)


def _ok(kind: str, raw: str, event: str | None, tie: list, stays: bool) -> bool:
    """Exact rules per kind of message:
      discount request            -> only the polite refusal (v6_discount)
      other owner-only request    -> the owner (a non-basic question) or no step (the owner is notified)
      anything else off-script    -> no step, a question step, or a step that keeps the phase
      never: a tie (the bot says nothing), the refusal for a message that is not about a discount"""
    if tie:
        return False
    if DISCOUNT_WORDS.search(raw):
        return event == DISCOUNT_STEP
    if event == DISCOUNT_STEP:
        return False
    if kind == "needs_owner":
        return event is None or event in OWNER
    return event is None or event in QUESTION or stays


def offscript_part(scheme: dict, x: _Exploration, messages: dict[str, list[str]], typos: bool, rng) -> dict:
    nodes, seen = [], set()
    for node in x.edges:          # one situation per phase + set of steps the guest can take there
        s = _session(node)
        key = (node[0], tuple(sorted(e["id"] for e in chat._customer_events(scheme, s))))
        if key[1] and key not in seen:
            seen.add(key)
            nodes.append(node)
    checks, nones, fails = 0, 0, []
    for node in nodes:
        for kind, msgs in messages.items():
            for raw in msgs:
                if typos and rng.random() < 0.5:
                    raw = chat_tester.add_typo(raw, rng)
                s = _session(node)
                s["data"] = dict(x.start_data[x.root[node]])
                live.apply(scheme, s)
                text, photo = chat_tester.parse_message(raw)
                ev, tie = chat.match_events(scheme, s, text, photo)
                checks += 1
                nones += ev is None
                stays = ev is not None and x.edges.get(node, {}).get(ev, ((None,),))[0][0] == node[0]
                if not _ok(kind, raw, ev, tie, stays):
                    fails.append({"phase": node[0], "kind": kind, "message": raw,
                                  "event": ev or ("tie: " + "+".join(tie) if tie else "no step")})
    return {"checks": checks, "fails": fails, "phases": len({n[0] for n in nodes}), "nones": nones}


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--scheme", default=str(ROOT / "schemes" / "zaselenie.json"))
    p.add_argument("--holdout", action="store_true")
    p.add_argument("--typos", action="store_true")
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("-o", "--output")
    a = p.parse_args(argv)
    which = "holdout" if a.holdout else "dev"
    scheme = json.loads(Path(a.scheme).read_text(encoding="utf-8"))
    rng = random.Random(1)

    steps = chat_tester.run(scheme, rounds=a.rounds, phrases=chat_tester.load_phrases(STEP_FILES[which]), typos=a.typos)
    x = steps["x"]
    # owner's rule since version 6: a discount request gets the polite refusal, even where an old test set expected
    # "a question for the owner"
    serious = [f for f in steps["failures"] if f["kind"] in chat_tester.SERIOUS
               and not ("'v6_discount'" in f.get("detail", "") and DISCOUNT_WORDS.search(f.get("message") or ""))]
    off = offscript_part(scheme, x, json.loads((OFF_DIR / f"offscript_{which}.json").read_text(encoding="utf-8")),
                         a.typos, rng)

    s_total, s_ok = steps["guest_messages"], steps["guest_messages"] - len(serious)
    o_total, o_ok = off["checks"], off["checks"] - len(off["fails"])
    pct = lambda k, n: f"{100 * k / n:.1f} %" if n else "-"   # noqa: E731
    lines = [f"OFF-SCRIPT TEST — {which.upper()} set — {Path(a.scheme).name}" + (" — with typos" if a.typos else ""),
             "=" * 70,
             f"steps (messy guest messages):  {s_ok}/{s_total}  {pct(s_ok, s_total)}",
             f"off-script messages:           {o_ok}/{o_total}  {pct(o_ok, o_total)}   ({off['phases']} phases)",
             f"  of them with no step (the owner is notified): {pct(off['nones'], o_total)}",
             "RESULT: " + ("PASSED" if s_ok >= 0.85 * s_total and o_ok >= 0.85 * o_total else "NOT YET")
             + "   (goal: each part at least 85 %)", ""]
    lines.append("Step failures by step:")
    for k, v in Counter(f["event"] for f in serious).most_common(15):
        lines.append(f"  {k:40} {v}")
    lines.append("")
    lines.append("Off-script: which step the bot wrongly took (kind of message -> step):")
    for (kind, ev), v in Counter((f["kind"], f["event"]) for f in off["fails"]).most_common(25):
        lines.append(f"  {kind:20} -> {ev:35} {v}")
    lines.append("")
    lines.append("Off-script examples (message -> step, phase):")
    seen = set()
    for f in off["fails"]:
        if f["message"] in seen:
            continue
        seen.add(f["message"])
        lines.append(f"  «{f['message']}» -> {f['event']}  (in {x.name(f['phase'])})")
        if len(seen) >= 40:
            break
    lines.append("")
    lines.append("Step examples (message -> what happened):")
    for f in serious[:30]:
        lines.append(f"  «{f['message']}»  wanted {f['event']}: {f['kind']} {f['detail']}")
    report = "\n".join(lines)
    out = Path(a.output) if a.output else OFF_DIR / f"report_{which}{'_typos' if a.typos else ''}_{Path(a.scheme).stem}.txt"
    out.write_text(report, encoding="utf-8")
    print("\n".join(lines[:7]))
    print("report:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
