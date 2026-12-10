"""Give every phase of a scheme its guest stage (1..8, workflow_builder/stages.py) for the inbox stage badge.

    python tools/assign_stages.py                       show the table for schemes/zaselenie.json, change nothing
    python tools/assign_stages.py --write               save it (a copy of the scheme is kept first)
    python tools/assign_stages.py other.json --force    also replace stages already set (by default they are kept)

How a phase gets its stage, in this order:
  set      the scheme already has one (kept unless --force)
  list     EXPLICIT below: chosen by name for the phases of «zaselenie»
  end      a terminal phase -> 8 «Завершено»
  review   a phase with an automatic check: passport -> 3, receipt -> 6
  shared   SHARED below (the administrator hand-off): no stage; the inbox keeps showing the previous one
  before   the stage of the phase(s) that lead into it (generic phases such as «Проверка пройдена», «Вопросы»)
Read the table, the «before» rows first, and fix a wrong one in EXPLICIT or later in the editor (phase -> Stage).
Exit code 1 when a phase is still left without a stage.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workflow_builder.stages import BY_NUMBER, is_valid_stage  # noqa: E402
from workflow_builder.store import save_scheme  # noqa: E402

_LIST = {
    1: "created free_time new_state_54 rent_is_paid new_state_37 new_state_38 v4_free_admin based_questions",
    2: "new_state quest_is_waiting based_quesitons_while_waiting little_points new_state_12 new_state_14 "
       "new_state_33 new_state_34 intsruction_without_details",
    3: "waiting_for_passprot new_state_44 new_state_46 new_state_32 new_state_42 new_state_43 new_state_36 new_state_35 "
       "new_state_45 new_state_47 new_state_57 new_state_11 new_state_2 new_state_50 new_state_55 new_state_56 "
       "new_state_67 new_state_65 new_state_40 new_state_48 new_state_49 v2_photo_unclear new_state_5 new_state_16 "
       "v4_docs_timeout",
    4: "v11_wait_onsite v11_wait_onsite_paid v9_gate",
    5: "v9_instruction new_state_17",
    6: "new_state_8 new_state_6 new_state_10 new_state_13 new_state_51 new_state_20 new_state_53 new_state_63 "
       "new_state_68 new_state_69 new_state_72 new_state_7 new_state_39 v10_receipt_retry v10_receipt_check2 v10_no_rest",
    7: "v10_good_to_go stay_completed v5_problem",
    8: "cancelled v5_checked_out",
}
EXPLICIT = {sid: n for n, ids in _LIST.items() for sid in ids.split()}
# shared phases reached from every stage (the administrator hand-off): no stage of their own, the inbox keeps showing
# the stage the guest had before
SHARED = {"new_state_9"}


def assign(scheme: dict, force: bool = False) -> list[dict]:
    """[{id, name, stage, how}] for every state, in the scheme's order. Does not change the scheme."""
    states = scheme["states"]
    out = {}
    for st in states:
        sid = st["id"]
        if sid in SHARED and not is_valid_stage(st.get("stage")):
            out[sid] = (None, "shared")
        elif not force and is_valid_stage(st.get("stage")):
            out[sid] = (st["stage"], "set")
        elif sid in EXPLICIT:
            out[sid] = (EXPLICIT[sid], "list")
        elif st.get("terminal"):
            out[sid] = (8, "end")
        elif (st.get("review") or {}).get("kind") in ("passport", "receipt"):
            out[sid] = (3 if st["review"]["kind"] == "passport" else 6, "review")
    incoming: dict[str, list[str]] = {}
    for t in scheme.get("transitions") or []:
        if t.get("from") != t.get("to"):
            incoming.setdefault(t["to"], []).append(t["from"])
    changed = True
    while changed:              # fill generic phases from the phases before them, until nothing changes
        changed = False
        for st in states:
            if st["id"] in out:
                continue
            before = Counter(out[f][0] for f in incoming.get(st["id"], []) if out.get(f, (None,))[0] is not None)
            if before:
                n = max(before.items(), key=lambda kv: (kv[1], -kv[0]))[0]     # most common; a tie: the earlier stage
                out[st["id"]] = (n, "before")
                changed = True
    return [{"id": st["id"], "name": st.get("name") or "", "stage": out.get(st["id"], (None, ""))[0],
             "how": out.get(st["id"], (None, "NONE"))[1]} for st in states]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("scheme", nargs="?", default=str(ROOT / "schemes" / "zaselenie.json"))
    ap.add_argument("--write", action="store_true", help="save the stages into the scheme")
    ap.add_argument("--force", action="store_true", help="replace stages the scheme already has")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    path = Path(a.scheme)
    scheme = json.loads(path.read_text(encoding="utf-8"))
    rows = assign(scheme, a.force)
    for n in sorted(BY_NUMBER):
        mine = [r for r in rows if r["stage"] == n]
        print(f"\n{n}. {BY_NUMBER[n]['name']}  ({len(mine)})")
        for r in sorted(mine, key=lambda r: r["how"] != "before"):
            print(f"   {r['how']:6}  {r['id']:32} {r['name']}")
    for r in rows:
        if r["how"] == "shared":
            print(f"\n   shared  {r['id']:32} {r['name']}  (no stage: the badge keeps the guest's previous stage)")
    missing = [r for r in rows if r["stage"] is None and r["how"] != "shared"]
    for r in missing:
        print(f"\n   NO STAGE  {r['id']:32} {r['name']}  (no phase leads into it: add it to EXPLICIT)")
    print(f"\n{len(rows)} phases: " + ", ".join(f"{k} {v}" for k, v in Counter(r['how'] for r in rows).items()))
    if a.write:
        for st in scheme["states"]:
            stage = next(r["stage"] for r in rows if r["id"] == st["id"])
            if stage is not None:
                st["stage"] = stage
        copy = path.with_name(f"{path.stem}_before_stages_{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}")
        shutil.copy2(path, copy)
        save_scheme(scheme, path)
        print(f"Saved {path} (copy before: {copy.name})")
    else:
        print("Nothing saved: add --write to save these stages.")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
