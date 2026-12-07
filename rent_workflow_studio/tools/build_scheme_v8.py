"""Build VERSION 8 «Инструкция сразу после паспорта (2+ суток)» from version 7. The source is not changed.
Usage (from rent_workflow_studio):
    python tools/build_scheme_v8.py schemes/zaselenie_v7.json schemes/zaselenie.json

Owner's order for stays of 2 nights and more (29.11.2026):
  8.1 Passport accepted -> at once the FULL entry instruction of the guest's apartment ({checkin}, {codes}, {wifi} from
      the Owner page; the inbox fills them only after the passport), then "the rest is paid on arrival, 7 minutes".
  8.2 The bot waits for the payment. The guest writes "я на месте" -> the bill: pay the rest and send the receipt,
      7 minutes (timer payment_timer in new_state_6).
  8.3 7 minutes and no receipt -> the guest is asked for the receipt and the owner gets a notification ([ADMIN: ...]).
  8.4 After the payment the instruction is not sent again (fact instruction_sent); otherwise it is sent as before.
  8.5 A 1-night guest whose passport the admin approved before the receipt is asked for the receipt (no codes yet).
  8.6 Texts and AI instructions that promised "the code after payment" now match the new order; in "time is up"
      a receipt (photo, "вот чек") is understood.
"""
import json
import sys

src, dst = sys.argv[1], sys.argv[2]
s = json.load(open(src, encoding="utf-8"))
S = {x["id"]: x for x in s["states"]}
T = {x["id"]: x for x in s["transitions"]}
E = {x["id"]: x for x in s["events"]}


def insert_before(tid, tr):
    """The bot takes the FIRST auto arrow whose guard holds, so the order of the list matters."""
    s["transitions"].insert(s["transitions"].index(T[tid]), tr)


# 8.1 the apartment's own texts, filled by the inbox after the passport (Owner page fields)
s["variables"] += [
    {"id": "checkin", "name": "Как заселиться (страница владельца)", "type": "text", "default": "",
     "description": "Поле «Заселение» квартиры гостя. Заполняет гостевой inbox после проверки паспорта."},
    {"id": "codes", "name": "Коды (страница владельца)", "type": "text", "default": "",
     "description": "Поле «Коды» квартиры гостя: код от двери, сейфа. Только после проверки паспорта."},
    {"id": "wifi", "name": "Wi-Fi (страница владельца)", "type": "text", "default": "",
     "description": "Поле «Wi-Fi» квартиры гостя. Только после проверки паспорта."},
]
INSTRUCTION = "Инструкция по заселению:\n{checkin}\nКоды: {codes}\nWi-Fi: {wifi}"
# two messages: first the instruction (on the arrow), only then the payment (the state's text)
S["v5_wait_arrival_pay"]["say"] = ("Оплата: остаток стоимости проживания оплачивается полностью при заселении. Когда "
                                   "будете на месте, напишите «я на месте» — на оплату будет 7 минут, затем пришлите чек.")
S["v5_check_no_rest"]["say"] = "По нашим данным остатка к оплате нет — администратор это подтвердит."
S["new_state_17"]["say"] = INSTRUCTION      # was the placeholder "[файл: инструкция по заселению]" (1 night, after paying)
s["guards"].append({"id": "instruction_sent", "description": "Гостю уже отправлена инструкция по заселению с кодами."})
# a block of its own on the map: passport OK (2+) -> «Инструкция по заселению (2+ суток)» -> payment (by the debt)
s["states"].append({"id": "v8_instruction", "name": "Инструкция по заселению (2+ суток)", "on_enter": [],
                    "description": "Сразу после проверки паспорта: полная инструкция с кодами, потом — про оплату.",
                    "say": INSTRUCTION})
for tid in ("t16", "t16_v5_unknown", "t16_v5_paid"):   # the payment arrows now start at the instruction block
    T[tid]["from"] = "v8_instruction"
T["v8_to_instruction"] = {"id": "v8_to_instruction", "from": "new_state_36", "event": "send_full_instruction",
                          "to": "v8_instruction", "auto": True, "actions": [], "set_facts": {"instruction_sent": True}}
insert_before("t16", T["v8_to_instruction"])
for k, pos in s["layout"].items():                     # make room on the map right of «Прошёл проверку (2+ суток)»
    if pos.get("x", 0) >= s["layout"]["v5_wait_arrival_pay"]["x"] and k != "v8_instruction":
        pos["x"] += 260
s["layout"]["v8_instruction"] = {"x": s["layout"]["new_state_36"]["x"] + 260, "y": s["layout"]["new_state_36"]["y"]}

# 8.2 on site: the bill and the 7 minutes. The whole bill is in new_state_6: the admin's "extend" arrows go there directly
S["new_state_8"].pop("say", None)
S["new_state_6"]["say"] = "Пожалуйста, оплатите остаток стоимости проживания и пришлите сюда чек — на оплату 7 минут."

# 8.3 no receipt in 7 minutes: the owner is told (the guest never sees the [ADMIN: ...] part)
S["new_state_13"]["say"] = ("[ADMIN: гость не прислал чек об оплате остатка за 7 минут] "
                            "Время на оплату истекло, а чек пока не пришёл. Пришлите, пожалуйста, чек — "
                            "администратор уже в курсе.")

# 8.4 after the payment: no second instruction when it was sent (t78 stays for everybody else, e.g. old chats)
s["events"].append({"id": "v8_instruction_already_sent", "name": "Инструкция уже отправлена", "source": "system",
                    "description": "После оплаты: инструкция с кодами уже была отправлена после паспорта."})
insert_before("t78", {"id": "v8_paid_had_instruction", "from": "new_state_10", "event": "v8_instruction_already_sent",
                      "to": "new_state_18", "auto": True, "guard": "instruction_sent", "actions": []})

# 8.5 1 night, passport approved by the admin before the receipt: ask for the receipt, no codes
insert_before("v8_to_instruction", {"id": "v8_one_night_receipt", "from": "new_state_36", "event": "auto_check_requsted",
                      "to": "new_state_39", "auto": True, "guard": "stay_one_night", "actions": []})

# 8.6 texts that promised the code after the payment; a receipt in "time is up"
T["v5_door_new_state_6"]["say"] = "Вы на месте — отлично! Оплатите, пожалуйста, остаток и пришлите сюда чек."
T["v5_door_new_state_13"]["say"] = "Вы на месте — отлично! Оплатите, пожалуйста, остаток и пришлите сюда чек."
T["v5_door_v5_check_no_rest"]["say"] = ("Вы на месте — отлично! Инструкция — в сообщении выше; администратор "
                                         "подтвердит, что остатка к оплате нет.")
T["v5_door_new_state_51"]["say"] = "Вы на месте — отлично! Оплату проверяем, это пара минут."
E["late_payment"]["match"] += ["чек", "квитанция", "скрин оплаты", "[photo]"]
old_ai = "Код от двери — только после проверки паспорта (и оплаты остатка, если он есть)."
assert old_ai in s["ai_instructions"]
s["ai_instructions"] = s["ai_instructions"].replace(old_ai, (
    "Код от двери: при брони на 2 суток и больше — полная инструкция и коды сразу после проверки паспорта, потом ждём "
    "оплату остатка: когда гость на месте, у него 7 минут на оплату и чек; при брони на 1 сутки — после паспорта и "
    "чека об оплате."))

s["name"] = "Заселение в апартаменты — версия 8 «Инструкция сразу после паспорта (2+ суток)»"
s["description"] = ("ВЕРСИЯ 8 (29.11.2026), на основе версии 7: 2+ суток — после паспорта сразу полная инструкция по "
                    "заселению (коды и Wi-Fi со страницы владельца), затем ждём оплату: когда гость на месте — 7 минут "
                    "на оплату остатка, без чека — уведомление администратору. " + (s.get("description") or ""))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from workflow_builder.store import save_scheme  # noqa: E402  (atomic: the inbox may read the file meanwhile)
save_scheme(s, dst)
print("written", dst, "-", len(s["states"]), "states,", len(s["transitions"]), "transitions")
