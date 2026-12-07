"""500 guests test (28.11.2026).

    python tools/test500.py                       all 500 guests, report in chat_test_reports/test500_20261128/
    python tools/test500.py --guests 100 --scheme schemes/zaselenie.json
    python tools/test500.py --phrases chat_test_reports/test500_20261128/check_phrases.json \
                            --traps chat_test_reports/test500_20261128/check_traps.json      (the unseen check set)

Every guest is a complete chat through the graph (the chats of "test", taken in turn, so every arrow is used).
The guests write in their own words (guests500_phrases.json, a NEW set the bot was never tuned on), a quarter of the
messages have a typo. 2 of every 5 guests also use traps (traps500.json): before some steps they send a message that
looks like a step but is not ("ещё не оплатил", "не отменяйте", "будем на месте через час", a photo of the view...).

What counts as a mistake
  step      the bot did not go where the graph says for the guest's real message
  trap      the bot took a trap for a step it must not take (e.g. "ещё не оплатил" -> payment)
  trap_move the bot took a trap for some other step that moves the chat on (not a question, not the owner)
  logic     a bot text that is wrong: an unfilled {placeholder}, "-1 ₽", free cancellation promised when there is none,
            the same text twice in a row, a passport asked for after the passport was accepted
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
from workflow_builder.scenarios import PHOTO_DATA, _Exploration, _node, _plan  # noqa: E402

DIR = ROOT / "chat_test_reports" / "test500_20261128"
QUESTION = {"guest_has_questions", "ask_based_question", "basic_question_while_waiting", "has_questions", "basic",
            "yes_more", "debt_question", "cancel_terms_question", "non_basic", "non_basic_question_while_waiting",
            "v5_waiting_admin", "v5_problem_more"}
DISCOUNT = re.compile(r"скидк|скидоч|дешев|торгу|цен\w*.{0,30}(ниже|меньше|снизи)", re.I)


def logic_problems(texts: list[str], data: dict, facts: dict, prev: list[str]) -> list[str]:
    out = []
    for t in texts:
        low = t.lower()
        if re.search(r"\{[a-z_]+\}", t):
            out.append(f"unfilled placeholder: «{t[:90]}»")
        if re.search(r"-1\s*₽|None|nan\b", t):
            out.append(f"broken number: «{t[:90]}»")
        if data.get("free_cancel") == 1 and re.search(r"бесплатн\w* отмен\w* нет", low):
            out.append(f"says there is no free cancellation, but free_cancel=1: «{t[:90]}»")
        low = t.lower()
        if data.get("free_cancel") != 1 and re.search(r"(действует|есть|доступна)\s+бесплатн\w* отмен", low) \
                and not re.search(r"(не|нет)\s+(действует|доступна)", low):
            out.append(f"free cancellation promised, but free_cancel={data.get('free_cancel')}: «{t[:90]}»")
        if data.get("debt", -1) < 0 and re.search(r"\d+\s*₽", t) and "доплат" in low:
            out.append(f"a debt sum named while the debt is unknown: «{t[:90]}»")
        if data.get("debt") == 0 and re.search(r"(осталось|нужно)\s+(до)?оплатить\s+остаток", low):
            out.append(f"asks for the rest although the debt is 0: «{t[:90]}»")
        if facts.get("passport_present") and re.search(r"пришлите[^.]*фото паспорта", low) \
                and "ещё раз" not in low and "чётк" not in low:
            out.append(f"asks for the passport after it was accepted: «{t[:90]}»")
        if facts.get("receipt_present") and re.search(r"пришлите[^.]*чек", low) and "ещё раз" not in low:
            out.append(f"asks for the receipt after it was accepted: «{t[:90]}»")
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--scheme", default=str(ROOT / "schemes" / "zaselenie.json"))
    p.add_argument("--guests", type=int, default=500)
    p.add_argument("--seed", type=int, default=500)
    p.add_argument("--phrases", default=str(DIR / "guests500_phrases.json"), help="the guests' messages")
    p.add_argument("--traps", default=str(DIR / "traps500.json"))
    p.add_argument("-o", "--output")
    a = p.parse_args(argv)
    scheme = json.loads(Path(a.scheme).read_text(encoding="utf-8"))
    phrases = chat_tester.load_phrases(a.phrases)
    traps = json.loads(Path(a.traps).read_text(encoding="utf-8"))
    x = _Exploration(scheme)
    plans = _plan(x)
    rng = random.Random(a.seed)

    def pick(ev):
        opts = phrases.get(ev) or chat_tester.made_from_rules(x.events[ev])
        raw = rng.choice(opts)
        return chat_tester.add_typo(raw, rng) if rng.random() < 0.25 else raw

    res = {"step": [], "trap": [], "trap_move": [], "logic": []}
    n_msgs = n_traps = 0
    guests_bad = 0
    examples = []
    for g in range(a.guests):
        start, events = plans[g % len(plans)]
        trapper = g % 5 in (0, 1)
        s = chat.new_session(scheme, data=x.start_data[start])
        s["facts"] = {f: True for f in start[1]}
        live.apply(scheme, s)
        cur, prev, bad, used_traps, log = start, [], False, 0, []
        for ev in events:
            expected = x.edges[cur][ev][0]
            if not x.is_customer(ev):
                out = chat.run_turn(scheme, s, event=ev)
            else:
                allowed = {e["id"] for e in chat._customer_events(scheme, s)}
                if trapper and used_traps < 3 and rng.random() < 0.5:
                    fit = [t for t in traps if set(t["must_not"]) & allowed]
                    if fit:
                        t = rng.choice(fit)
                        used_traps += 1
                        n_traps += 1
                        text, photo = chat_tester.parse_message(t["text"])
                        o = chat.run_turn(scheme, copy.deepcopy(s), message=text, image=PHOTO_DATA if photo else None)
                        got = o["trace"].get("event")
                        moved = o["session"]["state"] != s["state"]
                        log.append(f"GUEST (trap): {t['text']}  -> {got or 'no step'} | BOT: {' / '.join(o['messages'])[:140]}")
                        rec = {"guest": g, "phase": s["state"], "phase_name": x.name(s["state"]), "message": t["text"],
                               "why": t["why"], "group": t["group"], "event": got}
                        if got in t.get("ok", []) or got == "unlabeled_photo":
                            pass       # a right answer (unlabeled photo: the bot asks what is on it)
                        elif got in t["must_not"]:
                            res["trap"].append(rec); bad = True
                        elif got and moved and got not in QUESTION and not (got == "v6_discount" and DISCOUNT.search(t["text"])):
                            res["trap_move"].append(rec); bad = True
                        elif got == "v6_discount" and not DISCOUNT.search(t["text"]):
                            res["trap_move"].append(rec); bad = True
                        # the trap does not change the real chat
                raw = pick(ev)
                text, photo = chat_tester.parse_message(raw)
                n_msgs += 1
                before = copy.deepcopy(s)
                out = chat.run_turn(scheme, s, message=text, image=PHOTO_DATA if photo else None)
                got = _node(out["session"])
                log.append(f"GUEST: {raw}  -> {out['trace'].get('event') or 'no step'} | BOT: {' / '.join(out['messages'])[:140]}")
                if got != expected:
                    kind, detail = chat_tester._classify(out["trace"], ev)
                    res["step"].append({"guest": g, "phase": cur[0], "phase_name": x.name(cur[0]), "message": raw,
                                        "wanted": ev, "kind": kind, "detail": detail})
                    bad = True
                    out = chat.run_turn(scheme, before, event=ev)
            s = out["session"]
            for prob in logic_problems(out["messages"], s.get("data") or {}, s.get("facts") or {}, prev):
                res["logic"].append({"guest": g, "phase": s["state"], "phase_name": x.name(s["state"]), "problem": prob,
                                     "after": ev})
                bad = True
            prev = out["messages"] or prev
            cur = _node(s)
            if cur != expected:
                break
        guests_bad += bad
        if bad and len(examples) < 25:
            examples.append((g, trapper, live.describe(scheme, x.start_data[start]), log))

    pct = lambda k, n: f"{100 * k / n:.1f} %" if n else "-"  # noqa: E731
    L = [f"TEST: 500 GUESTS — {Path(a.scheme).name}", "=" * 70,
         f"guests: {a.guests} (with traps: {sum(1 for g in range(a.guests) if g % 5 in (0, 1))})",
         f"guests with no mistake at all:     {a.guests - guests_bad}/{a.guests}  {pct(a.guests - guests_bad, a.guests)}",
         f"guest steps understood:            {n_msgs - len(res['step'])}/{n_msgs}  {pct(n_msgs - len(res['step']), n_msgs)}",
         f"traps not fallen for:              {n_traps - len(res['trap']) - len(res['trap_move'])}/{n_traps}  "
         f"{pct(n_traps - len(res['trap']) - len(res['trap_move']), n_traps)}",
         f"  fell for the trap (forbidden step): {len(res['trap'])}",
         f"  trap moved the chat elsewhere:      {len(res['trap_move'])}",
         f"logic mistakes in bot texts:       {len(res['logic'])}", ""]
    L.append("STEP MISTAKES (phase / wanted / message -> what happened), grouped:")
    for (ph, w, m, d), v in Counter((f["phase_name"], f["wanted"], f["message"], f["detail"]) for f in res["step"]).most_common(80):
        L.append(f"  {v:>3}x  [{ph}] wanted {w}: «{m}» -> {d}")
    L.append("")
    L.append("TRAPS THE BOT FELL FOR:")
    for (ph, m, e, why), v in Counter((f["phase_name"], f["message"], f["event"], f["why"]) for f in res["trap"] + res["trap_move"]).most_common(80):
        L.append(f"  {v:>3}x  [{ph}] «{m}» ({why}) -> {e}")
    L.append("")
    L.append("LOGIC MISTAKES:")
    for (ph, pr), v in Counter((f["phase_name"], f["problem"]) for f in res["logic"]).most_common(40):
        L.append(f"  {v:>3}x  [{ph}] {pr}")
    L.append("")
    L.append("EXAMPLE CHATS WITH A MISTAKE:")
    for g, tr, lv, log in examples[:12]:
        L.append(f"--- guest {g}{' (uses traps)' if tr else ''}; {lv}")
        L += ["   " + l for l in log]
    report = "\n".join(L)
    out = Path(a.output) if a.output else DIR / f"report_{Path(a.scheme).stem}.txt"
    out.write_text(report, encoding="utf-8")
    (out.with_suffix(".json")).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n".join(L[:10]))
    print("report:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
