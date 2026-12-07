"""Build VERSION 9 «Инструкция, когда гость на месте, потом оплата (2+ суток)» from version 7. The source is not changed.
Usage (from rent_workflow_studio):
    python tools/build_scheme_v9.py schemes/zaselenie_v7.json schemes/zaselenie_v9.json
    python tools/build_scheme_v9.py schemes/zaselenie_v7.json schemes/zaselenie.json      (the scheme the bot uses)

Owner's order for stays of 2 nights and more (29.11.2026, final):
  9.1 Passport accepted -> "write «я на месте» when you are there, we will send the instruction" (no payment talk).
  9.2 The guest is on site -> block «Инструкция по заселению (гость на месте)»: the FULL instruction of the guest's
      apartment ({checkin}, {codes}, {wifi} from the Owner page, filled only after the passport).
  9.3 Only after it the payment: pay the rest and send the receipt, 7 minutes (timer payment_timer in new_state_6).
  9.4 7 minutes and no receipt -> the guest is asked for the receipt and the owner gets a notification ([ADMIN: ...]).
  9.5 No codes before the guest is on site on any other way (early payment, the admin's decisions): v9_gate sends a
      2+ night guest who is not on site to v9_wait_onsite (questions answered as before) until «я на месте».
  9.6 After the payment no second instruction; 1 night keeps its order (passport + receipt, then the instruction);
      a 1-night guest whose passport the admin approved before the receipt is asked for the receipt.
"""
import json
import sys

src, dst = sys.argv[1], sys.argv[2]
s = json.load(open(src, encoding="utf-8"))
S = {x["id"]: x for x in s["states"]}
T = {x["id"]: x for x in s["transitions"]}
E = {x["id"]: x for x in s["events"]}
L = s["layout"]


def insert_before(tid, tr):
    """The bot takes the FIRST auto arrow whose guard holds, so the order of the list matters."""
    T[tr["id"]] = tr
    s["transitions"].insert(s["transitions"].index(T[tid]), tr)


def add_state(sid, name, say, x, y):
    st = {"id": sid, "name": name, "on_enter": []}
    if say:
        st["say"] = say
    s["states"].append(st)
    S[sid] = st
    L[sid] = {"x": x, "y": y}


# the apartment's own texts, filled by the inbox after the passport (Owner page fields)
s["variables"] += [
    {"id": "checkin", "name": "Как заселиться (страница владельца)", "type": "text", "default": "",
     "description": "Поле «Заселение» квартиры гостя. Заполняет гостевой inbox после проверки паспорта."},
    {"id": "codes", "name": "Коды (страница владельца)", "type": "text", "default": "",
     "description": "Поле «Коды» квартиры гостя: код от двери, сейфа. Только после проверки паспорта."},
    {"id": "wifi", "name": "Wi-Fi (страница владельца)", "type": "text", "default": "",
     "description": "Поле «Wi-Fi» квартиры гостя. Только после проверки паспорта."},
]
INSTRUCTION = "Инструкция по заселению:\n{checkin}\nКоды: {codes}\nWi-Fi: {wifi}"
s["guards"].append({"id": "instruction_sent", "description": "Гостю уже отправлена инструкция по заселению с кодами."})
s["events"] += [
    {"id": "v9_to_payment", "name": "После инструкции — оплата", "source": "system"},
    {"id": "v9_instruction_already_sent", "name": "Инструкция уже отправлена", "source": "system"},
]

# make room on the map right of «Паспорт принят» for the instruction block
for k, pos in L.items():
    if pos.get("x", 0) >= L["new_state_8"]["x"]:
        pos["x"] += 300

# 9.1 passport accepted: only "write «я на месте»" (new_state_36 already said "passport OK")
S["v5_wait_arrival_pay"]["name"] = "Паспорт принят, ждём гостя на месте"
S["v5_wait_arrival_pay"]["say"] = ("Когда будете на месте, напишите «я на месте» — пришлём полную инструкцию "
                                   "по заселению.")
S["v5_check_no_rest"]["say"] = ("По нашим данным остатка к оплате нет — администратор это подтвердит. Когда будете "
                                "на месте, напишите «я на месте» — пришлём полную инструкцию по заселению.")

# 9.2 on site -> the instruction block, 9.3 then the payment
add_state("v9_instruction", "Инструкция по заселению (гость на месте)", INSTRUCTION,
          L["v5_wait_arrival_pay"]["x"] + 260, L["v5_wait_arrival_pay"]["y"])
for tid in ("v5_pay_now", "v5_pay_onsite"):
    T[tid]["to"] = "v9_instruction"
    T[tid]["set_facts"] = {**(T[tid].get("set_facts") or {}), "instruction_sent": True}
s["transitions"].append({"id": "v9_instruction_to_payment", "from": "v9_instruction", "event": "v9_to_payment",
                         "to": "new_state_8", "auto": True, "actions": []})
S["new_state_8"].pop("say", None)
S["new_state_6"]["say"] = "Теперь оплата: оплатите, пожалуйста, остаток стоимости проживания и пришлите сюда чек — на оплату 7 минут."
# no rest to pay: on site the instruction only
T["v5_door_v5_check_no_rest"]["say"] = (INSTRUCTION + "\n\nОстатка к оплате нет — администратор это подтвердит.")
T["v5_door_v5_check_no_rest"]["set_facts"] = {**(T["v5_door_v5_check_no_rest"].get("set_facts") or {}),
                                              "instruction_sent": True}

# 9.4 no receipt in 7 minutes: the owner is told (the guest never sees the [ADMIN: ...] part)
S["new_state_13"]["say"] = ("[ADMIN: гость не прислал чек об оплате остатка за 7 минут] "
                            "Время на оплату истекло, а чек пока не пришёл. Пришлите, пожалуйста, чек — "
                            "администратор уже в курсе.")
E["late_payment"]["match"] += ["чек", "квитанция", "скрин оплаты", "[photo]"]

# 9.6 after the payment: no second instruction
insert_before("t78", {"id": "v9_paid_had_instruction", "from": "new_state_10", "event": "v9_instruction_already_sent",
                      "to": "new_state_18", "auto": True, "guard": "instruction_sent", "actions": []})
S["new_state_17"]["say"] = INSTRUCTION      # was the placeholder "[файл: инструкция по заселению]"
insert_before("t16", {"id": "v9_one_night_receipt", "from": "new_state_36", "event": "auto_check_requsted",
                      "to": "new_state_39", "auto": True, "guard": "stay_one_night", "actions": []})

# 9.5 every other way to the instruction: 2+ nights get it only on site
add_state("v9_gate", "Инструкция: сейчас или когда гость на месте", "", L["new_state_17"]["x"] - 260,
          L["new_state_17"]["y"] + 140)
add_state("v9_wait_onsite", "Ждём гостя на месте (инструкция)",
          "Когда будете на месте, напишите «я на месте» — пришлём полную инструкцию по заселению.",
          L["new_state_17"]["x"], L["new_state_17"]["y"] + 140)
for tid in ("t65", "t_new_h", "t78", "t102", "t103"):
    T[tid]["to"] = "v9_gate"
for guard in ("arrival_confirmed", "stay_one_night", "stay_two_plus"):     # the first one that holds wins
    s["transitions"].append({"id": f"v9_gate_{guard}", "from": "v9_gate", "event": "send_full_instruction",
                             "to": "v9_wait_onsite" if guard == "stay_two_plus" else "new_state_17", "auto": True,
                             "guard": guard, "actions": []})
for tr in [t for t in s["transitions"] if t["from"] == "v5_wait_arrival_pay"
           and t["id"] not in ("v5_pay_early", "v5_pay_now")]:     # paid or settled already; on-site never waits
    copy = json.loads(json.dumps(tr))
    copy["id"], copy["from"] = "v9w_" + tr["id"], "v9_wait_onsite"
    copy["to"] = {"v5_wait_arrival_pay": "v9_wait_onsite", "v9_instruction": "new_state_17"}.get(tr["to"], tr["to"])
    s["transitions"].append(copy)

# texts that promised the code after the payment
T["v5_door_new_state_6"]["say"] = "Вы на месте — отлично! Оплатите, пожалуйста, остаток и пришлите сюда чек."
T["v5_door_new_state_13"]["say"] = "Вы на месте — отлично! Оплатите, пожалуйста, остаток и пришлите сюда чек."
T["v5_door_new_state_51"]["say"] = "Вы на месте — отлично! Оплату проверяем, это пара минут."
old_ai = "Код от двери — только после проверки паспорта (и оплаты остатка, если он есть)."
assert old_ai in s["ai_instructions"]
s["ai_instructions"] = s["ai_instructions"].replace(old_ai, (
    "Код от двери: при брони на 2 суток и больше — полная инструкция и коды, когда гость написал, что он на месте "
    "(паспорт уже проверен); только после инструкции — оплата остатка: 7 минут и чек. Не присылай коды гостю на 2+ "
    "суток, пока он не на месте, и не говори об оплате раньше инструкции. При брони на 1 сутки — после паспорта и "
    "чека об оплате."))

s["name"] = "Заселение в апартаменты — версия 9 «Инструкция, когда гость на месте, потом оплата (2+ суток)»"
s["description"] = ("ВЕРСИЯ 9 (29.11.2026), на основе версии 7: 2+ суток — после паспорта просим написать «я на "
                    "месте»; когда гость на месте — полная инструкция по заселению (коды и Wi-Fi со страницы "
                    "владельца), только потом оплата остатка: 7 минут, без чека — уведомление администратору. "
                    + (s.get("description") or ""))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from workflow_builder.store import save_scheme  # noqa: E402  (atomic: the inbox may read the file meanwhile)
save_scheme(s, dst)
print("written", dst, "-", len(s["states"]), "states,", len(s["transitions"]), "transitions")
