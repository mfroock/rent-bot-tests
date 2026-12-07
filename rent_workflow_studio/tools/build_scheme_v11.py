"""Build VERSION 11 «Инструкция только когда гость на месте» from version 10. The source is not changed.
Usage (from rent_workflow_studio):
    python tools/build_scheme_v11.py schemes/zaselenie_v10.json schemes/zaselenie_v11.json
    python tools/build_scheme_v11.py schemes/zaselenie_v10.json schemes/zaselenie.json      (the scheme the bot uses)

Owner (29.11.2026): the instruction (codes) ONLY when the guest has arrived. 2+ nights / unknown nights:
  11.1 Passport confirmed -> v11_wait_onsite «напишите «я на месте», когда приедете» (no codes, no payment talk).
  11.2 «я на месте» (or the guest already said it during the checks: fact arrival_confirmed) -> the full instruction
       -> payment 7 min -> receipt check (v10) -> «можно заселяться».
  11.3 Paid before arriving (receipt in v11_wait_onsite, or the admin's routes) -> receipt check -> v9_gate ->
       not on site yet -> v11_wait_onsite_paid «оплата получена, напишите «я на месте»» -> on site -> instruction.
  1 night keeps its order (passport + receipt, then the instruction).
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from workflow_builder.store import save_scheme  # noqa: E402

src, dst = sys.argv[1], sys.argv[2]
s = json.load(open(src, encoding="utf-8"))
S = {x["id"]: x for x in s["states"]}
T = {x["id"]: x for x in s["transitions"]}
E = {x["id"]: x for x in s["events"]}
L = s["layout"]
assert "v10_good_to_go" in S and "v11_wait_onsite" not in S, "the source must be version 10"


def insert_before(tid, tr):
    T[tr["id"]] = tr
    s["transitions"].insert(s["transitions"].index(T[tid]), tr)


def add(tr):
    T[tr["id"]] = tr
    s["transitions"].append(tr)


def add_state(sid, name, say, near, dx, dy, description):
    st = {"id": sid, "name": name, "description": description, "on_enter": [], "say": say}
    s["states"].append(st)
    S[sid] = st
    base = L.get(near) or {"x": 0, "y": 0}
    L[sid] = {"x": base["x"] + dx, "y": base["y"] + dy}


def copy_loops(frm, to, prefix, skip):
    """Questions, discount, cancel terms, problem, decline, the manager's cancel: as in `frm`."""
    have = {t["event"] for t in s["transitions"] if t["from"] == to}
    for t in [t for t in s["transitions"] if t["from"] == frm and not t.get("auto")]:
        if t["event"] in skip or t["event"] in have or E.get(t["event"], {}).get("source") == "timer":
            continue
        c = json.loads(json.dumps(t))
        c["id"], c["from"] = prefix + t["id"], to
        if t["to"] == frm:
            c["to"] = to
        add(c)


ON_SITE = {"arrival_confirmed": True, "instruction_sent": True}
PAY_SKIP = ("payment_reported", "payment_confirmed", "payment_deadline", "guest_on_site", "admin_resolved_extend")

# ---------- 11.1 passport confirmed -> wait for «я на месте» ----------
add_state("v11_wait_onsite", "Паспорт принят — ждём «я на месте»",
          "Когда будете на месте, напишите «я на месте» — сразу пришлём инструкцию по заселению с кодами.",
          "v9_instruction", -300, 170,
          "v11: коды только когда гость на месте. «я на месте» — инструкция, потом оплата и чек.")
add({"id": "v11_onsite", "from": "v11_wait_onsite", "event": "guest_on_site", "to": "v9_instruction",
     "set_facts": dict(ON_SITE), "actions": []})
add({"id": "v11_paid_early", "from": "v11_wait_onsite", "event": "payment_reported", "to": "new_state_51",
     "actions": []})
copy_loops("new_state_6", "v11_wait_onsite", "v11w_", PAY_SKIP)

for tid in ("t16", "t16_v5_unknown", "t16_v5_paid"):
    T[tid]["to"] = "v11_wait_onsite"
    T[tid].get("set_facts", {}).pop("instruction_sent", None)
    if not T[tid].get("set_facts"):
        T[tid].pop("set_facts", None)
# the guest already wrote «я на месте» while the passport was checked: the instruction at once
add_event = E.setdefault("v11_already_onsite", {"id": "v11_already_onsite", "name": "Гость уже на месте",
                                                 "description": "", "source": "system"})
if add_event not in s["events"]:
    s["events"].append(add_event)
insert_before("t16", {"id": "v11_36_onsite", "from": "new_state_36", "event": "v11_already_onsite",
                      "to": "v9_instruction", "auto": True, "guard": "arrival_confirmed",
                      "set_facts": {"instruction_sent": True}, "actions": []})
S["v9_instruction"]["name"] = "Инструкция по заселению (гость на месте)"
S["v9_instruction"]["description"] = "v11: только когда гость написал «я на месте»; потом оплата остатка и чек."

# ---------- 11.3 paid before arriving: still no codes until «я на месте» ----------
add_state("v11_wait_onsite_paid", "Оплачено — ждём «я на месте»",
          "Когда будете на месте, напишите «я на месте» — сразу пришлём инструкцию по заселению с кодами.",
          "v11_wait_onsite", 0, 170, "v11: оплачено заранее; коды только когда гость на месте.")
add({"id": "v11_paid_onsite", "from": "v11_wait_onsite_paid", "event": "guest_on_site", "to": "new_state_17",
     "set_facts": dict(ON_SITE), "actions": []})
copy_loops("new_state_6", "v11_wait_onsite_paid", "v11p_", PAY_SKIP)
add({"id": "v11_paid_again", "from": "v11_wait_onsite_paid", "event": "payment_reported", "to": "v11_wait_onsite_paid",
     "actions": [], "say": "Оплата уже подтверждена, спасибо! Когда будете на месте, напишите «я на месте»."})
T["v9_gate_stay_two_plus"]["to"] = "v11_wait_onsite_paid"

# nothing else may reach the instruction before the guest is on site
for t in s["transitions"]:
    if t["to"] == "v9_instruction":
        assert t["from"] == "v11_wait_onsite" or t["id"] == "v11_36_onsite", t["id"]

# ---------- the AI's instructions ----------
old = ("Код от двери: при брони на 2 суток и больше — полная инструкция и коды сразу после проверки паспорта; потом "
       "оплата остатка: 7 минут и фото чека; чек проверяется, после подтверждения оплаты гость может заселяться. "
       "Не присылай коды, пока паспорт не проверен, и не говори об оплате раньше инструкции.")
new = ("Код от двери: при брони на 2 суток и больше — полная инструкция и коды только когда гость написал, что он на "
       "месте (паспорт уже проверен); потом оплата остатка: 7 минут и фото чека; после подтверждения оплаты гость "
       "может заселяться. Не присылай коды, пока гость не на месте, и не говори об оплате раньше инструкции.")
assert old in s["ai_instructions"], "the AI instruction text changed: update build_scheme_v11.py"
s["ai_instructions"] = s["ai_instructions"].replace(old, new)

s["name"] = "Заселение в апартаменты — версия 11 «Инструкция только когда гость на месте»"
save_scheme(s, dst)
print(f"saved {dst}: {len(s['states'])} states, {len(s['transitions'])} transitions")
