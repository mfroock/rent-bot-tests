"""Build VERSION 10 «Паспорт → инструкция → оплата и чек → можно заселяться» from version 9. The source is not changed.
Usage (from rent_workflow_studio):
    python tools/build_scheme_v10.py schemes/zaselenie_v9.json schemes/zaselenie_v10.json
    python tools/build_scheme_v10.py schemes/zaselenie_v9.json schemes/zaselenie.json      (the scheme the bot uses)

Owner's order (29.11.2026) for stays of 2 nights and more (and unknown nights):
  10.1 Passport confirmed (by the passport checker or by the owner in the Review window) -> at once the FULL
       instruction «Инструкция по заселению» ({checkin}, {codes}, {wifi}); no more «напишите "я на месте"» first.
  10.2 Then the payment: «оплатите остаток и пришлите чек» (new_state_6, 7 minutes, then [ADMIN] as before).
  10.3 The receipt photo -> «Оплата на проверке» (new_state_51), a RECEIPT CHECK step: the receipt checker reads it
       (amount vs the debt), a clean one is approved by itself, else the owner decides in the Review window.
  10.4 Approved -> «Оплата получена» -> «Всё готово — можно заселяться» -> «Остались ли у вас вопросы?».
       Not approved -> «пришлите чек ещё раз» -> a 2nd check -> not approved again -> the administrator.
  10.5 No debt in RealtyCalendar -> instruction -> «остатка нет, администратор подтвердит» -> approved -> ready.
  10.6 The check steps are written INTO the graph: a state's "review" = {kind, pass, fail} (the inbox reads it; the
       editor shows it as a badge and in the state's description). 1 night keeps its order (passport + receipt,
       then the instruction).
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
assert "v10_good_to_go" not in S, "the source is already version 10"


def insert_before(tid, tr):
    """The bot takes the FIRST auto arrow whose guard holds, so the order of the list matters."""
    T[tr["id"]] = tr
    s["transitions"].insert(s["transitions"].index(T[tid]), tr)


def add(tr):
    T[tr["id"]] = tr
    s["transitions"].append(tr)


def add_state(sid, name, say, near, dx=0, dy=0, description=""):
    st = {"id": sid, "name": name, "description": description, "on_enter": []}
    if say:
        st["say"] = say
    s["states"].append(st)
    S[sid] = st
    base = L.get(near) or {"x": 0, "y": 0}
    L[sid] = {"x": base["x"] + dx, "y": base["y"] + dy}


def add_event(eid, name, source, description=""):
    if eid not in E:
        ev = {"id": eid, "name": name, "description": description, "source": source}
        s["events"].append(ev)
        E[eid] = ev


def copy_loops(frm, to, prefix, skip=(), staff=False):
    """The guest's questions (debt, cancel terms, discount, «я на месте», problem, decline) answered in `to` as in
    `frm`: self-loops stay self-loops, the other arrows keep their target. staff: also the owner's/manager's buttons
    (cancel, extend, ...), so a new step is never a trap with one exit."""
    sources = {"customer", "staff", "system"} if staff else {"customer"}
    have = {t["event"] for t in s["transitions"] if t["from"] == to}
    for t in [t for t in s["transitions"] if t["from"] == frm and not t.get("auto") and t["event"] not in skip]:
        if E.get(t["event"], {}).get("source") not in sources or t["event"] in have and t["to"] != frm:
            continue
        c = json.loads(json.dumps(t))
        c["id"] = prefix + t["id"]
        c["from"] = to
        if t["to"] == frm:
            c["to"] = to
        if c["id"] not in T:
            add(c)


INSTRUCTION_SENT = {"instruction_sent": True}

# ---------- 10.1 passport accepted -> the instruction at once ----------
for tid in ("t16", "t16_v5_unknown", "t16_v5_paid"):
    T[tid]["to"] = "v9_instruction"
    T[tid]["set_facts"] = {**(T[tid].get("set_facts") or {}), **INSTRUCTION_SENT}
S["v9_instruction"]["name"] = "Инструкция по заселению (сразу после паспорта)"
S["v9_instruction"]["description"] = ("v10: паспорт подтверждён (автопроверкой или владельцем) — полная инструкция "
                                      "с кодами сразу, потом оплата остатка и чек.")
# the admin's routes (payment resolved, passport approved after the receipt): no more waiting for «я на месте»
T["v9_gate_stay_two_plus"]["to"] = "new_state_17"

# ---------- 10.5 no debt: no bill, the administrator confirms ----------
add_state("v10_no_rest", "Остатка нет — подтверждает администратор",
          "По нашим данным остатка к оплате нет — администратор это подтвердит. Если остались вопросы — пишите.",
          "new_state_8", dx=300, dy=-120)
add_event("v10_no_rest_check", "Остатка нет", "system")
insert_before("t50", {"id": "v10_no_rest_gate", "from": "new_state_8", "event": "v10_no_rest_check",
                      "to": "v10_no_rest", "auto": True, "guard": "no_debt", "actions": []})
add({"id": "v10_no_rest_confirmed", "from": "v10_no_rest", "event": "payment_confirmed", "to": "v10_good_to_go",
     "actions": []})
copy_loops("v5_check_no_rest", "v10_no_rest", "v10nr_", skip=("guest_on_site", "payment_confirmed"), staff=True)
add({"id": "v10_no_rest_door", "from": "v10_no_rest", "event": "guest_on_site", "to": "v10_no_rest", "actions": [],
     "set_facts": {"arrival_confirmed": True},
     "say": "Отлично! Инструкция по заселению выше. Администратор подтвердит, что остатка нет, — можно заселяться."})
S["new_state_8"]["description"] = "v10: есть остаток (или не известно) — счёт и 7 минут; остатка нет — администратор."

# ---------- 10.3 receipt check steps ----------
add_event("v10_receipt_bad", "Чек не прошёл проверку", "staff",
          "Автопроверка чека или владелец: сумма меньше долга, не чек, старый чек, не прочитался.")
add_event("v10_receipt_bad_again", "Чек снова не прошёл проверку", "staff")
S["new_state_51"]["name"] = "Оплата на проверке (автопроверка чека)"
S["new_state_51"]["say"] = "Спасибо! Проверяем оплату. Если ещё не прислали фото чека — пришлите его сюда."
S["new_state_51"]["description"] = ("v10: чек проверяет receipt_analyzer (сумма не меньше долга). Прошёл — "
                                    "«Оплата получена» и «можно заселяться»; не прошёл — просим чек ещё раз.")
add_state("v10_receipt_retry", "Чек не прошёл — прислать ещё раз",
          "Не получилось подтвердить оплату по этому чеку. Проверьте, пожалуйста, сумму и пришлите чек ещё раз.",
          "new_state_51", dx=0, dy=170)
add({"id": "v10_receipt_bad_1", "from": "new_state_51", "event": "v10_receipt_bad", "to": "v10_receipt_retry",
     "actions": []})
add_state("v10_receipt_check2", "Повторная проверка чека", "Спасибо, проверяем чек ещё раз.",
          "v10_receipt_retry", dx=300, dy=0,
          description="v10: второй чек. Прошёл — «можно заселяться»; не прошёл — администратор.")
add({"id": "v10_receipt_again", "from": "v10_receipt_retry", "event": "payment_reported", "to": "v10_receipt_check2",
     "actions": []})
add({"id": "v10_receipt_ok_2", "from": "v10_receipt_check2", "event": "payment_confirmed", "to": "new_state_10",
     "actions": []})
add({"id": "v10_receipt_bad_2", "from": "v10_receipt_check2", "event": "v10_receipt_bad_again", "to": "new_state_9",
     "actions": [], "say": "[ADMIN: чек об оплате дважды не прошёл проверку] Передали ваш чек администратору, "
                          "он проверит оплату и ответит."})
copy_loops("new_state_6", "v10_receipt_retry", "v10rr_", skip=("payment_reported", "payment_deadline"), staff=True)
copy_loops("new_state_51", "v10_receipt_check2", "v10rc_", skip=("payment_confirmed", "v10_receipt_bad"), staff=True)
# 30 minutes without a 2nd receipt: the administrator (not new_state_13: that would start the checks again)
add_event("v10_receipt_retry_timeout", "Второй чек не пришёл за 30 минут", "timer")
s["timers"].append({"id": "v10_receipt_retry_timer", "in_state": "v10_receipt_retry", "after_seconds": 1800,
                    "event": "v10_receipt_retry_timeout"})
add({"id": "v10_receipt_retry_late", "from": "v10_receipt_retry", "event": "v10_receipt_retry_timeout",
     "to": "new_state_9", "actions": [],
     "say": "[ADMIN: чек не прошёл проверку, новый чек не пришёл за 30 минут] Передали вопрос об оплате администратору, "
            "он скоро ответит."})

# ---------- 10.4 paid -> ready ----------
add_state("v10_good_to_go", "Всё готово — можно заселяться",
          "Всё готово — можно заселяться. Хорошего отдыха!", "new_state_10", dx=300, dy=0,
          description="v10: паспорт и оплата подтверждены, инструкция уже у гостя.")
add_event("v10_ready", "Гость может заселяться", "system")
T["v9_paid_had_instruction"]["to"] = "v10_good_to_go"
add({"id": "v10_ready_questions", "from": "v10_good_to_go", "event": "v10_ready", "to": "new_state_18",
     "auto": True, "actions": []})

# ---------- never the instruction twice (the admin's routes after it was sent) ----------
add_event("v10_had_instruction", "Инструкция уже отправлена", "system")
insert_before("v9_gate_arrival_confirmed", {"id": "v10_gate_had_instruction", "from": "v9_gate",
              "event": "v10_had_instruction", "to": "v10_good_to_go", "auto": True, "guard": "instruction_sent",
              "actions": []})
insert_before("v9_one_night_receipt", {"id": "v10_36_had_instruction", "from": "new_state_36",
              "event": "v10_had_instruction", "to": "new_state_8", "auto": True, "guard": "instruction_sent",
              "actions": []})

# ---------- «перевёл остаток», «скинул доплату»: a payment too ----------
E["payment_reported"]["match"].append(
    "re:(?<!\\w)(внес\\w*|отправил\\w*|перев[её]л\\w*|скинул\\w*|кинул\\w*|перечислил\\w*|оплатил\\w*)"
    "(\\s+\\S+){0,2}\\s+(остат\\w*|доплат\\w*)")

# ---------- 10.6 the check steps of the graph ----------
REVIEWS = {
    # passport
    "new_state_43": ("passport", "passport_reader_passed", "passport_reader_failed_blurry"),
    "new_state_57": ("passport", "passport_reader_second_passed", "passport_reader_second_failed"),
    "new_state_2": ("passport", "passport_reader_passed_2", "passport_checker_failed"),
    "new_state_55": ("passport", "passport_reader_passed_2", "passport_reader_failed_blurry_2"),
    "new_state_67": ("passport", "passport_reader_second_passed_2", "passport_reader_second_failed_2"),
    "new_state_50": ("passport", "passport_reader_second_passed_3", "passport_checker_failed"),
    # receipt (чек)
    "new_state_20": ("receipt", "check_approved", "check_not_approved"),
    "new_state_53": ("receipt", "check_reader_passed", "check_reading_is_failed"),
    "new_state_69": ("receipt", "new_event_77", "passpart_checker_second_failed"),
    "new_state_72": ("receipt", "check_reader_passed", "check_reader_second_failed"),
    "new_state_51": ("receipt", "payment_confirmed", "v10_receipt_bad"),
    "v10_receipt_check2": ("receipt", "payment_confirmed", "v10_receipt_bad_again"),
}
WHO = {"passport": "паспорт → passport_analyzer", "receipt": "чек → receipt_analyzer"}
for sid, (kind, ok, bad) in REVIEWS.items():
    assert any(t["from"] == sid and t["event"] == ok for t in s["transitions"]), (sid, ok)
    assert any(t["from"] == sid and t["event"] == bad for t in s["transitions"]), (sid, bad)
    S[sid]["review"] = {"kind": kind, "pass": ok, "fail": bad}
    note = f"Автопроверка: {WHO[kind]}; прошла — «{ok}», не прошла — «{bad}» (или решает владелец в окне Review)."
    d = S[sid].get("description") or ""
    S[sid]["description"] = (d + "\n" if d else "") + note

# a receipt check that passes in new_state_72 also means the receipt is there (as in the other receipt checks)
T["t_fix_72_pass"]["set_facts"] = {**(T["t_fix_72_pass"].get("set_facts") or {}), "receipt_present": True}

# ---------- the old «write "я на месте" first» waits are no longer reached: remove them ----------
GONE = {"v5_wait_arrival_pay", "v9_wait_onsite", "v5_check_no_rest"}
assert not [t for t in s["transitions"] if t["to"] in GONE and t["from"] not in GONE], "still reached"
s["states"] = [x for x in s["states"] if x["id"] not in GONE]
s["transitions"] = [t for t in s["transitions"] if t["from"] not in GONE]
s["timers"] = [x for x in s["timers"] if x.get("in_state") not in GONE]
for sid in GONE:
    L.pop(sid, None)
used = {t["event"] for t in s["transitions"]} | {x["event"] for x in s["timers"]}
s["events"] = [e for e in s["events"] if e["id"] in used]

# ---------- the AI's instructions ----------
old = ("Код от двери: при брони на 2 суток и больше — полная инструкция и коды, когда гость написал, что он на месте "
       "(паспорт уже проверен); только после инструкции — оплата остатка: 7 минут и чек. Не присылай коды гостю на "
       "2+ суток, пока он не на месте, и не говори об оплате раньше инструкции.")
new = ("Код от двери: при брони на 2 суток и больше — полная инструкция и коды сразу после проверки паспорта; потом "
       "оплата остатка: 7 минут и фото чека; чек проверяется, после подтверждения оплаты гость может заселяться. "
       "Не присылай коды, пока паспорт не проверен, и не говори об оплате раньше инструкции.")
assert old in s["ai_instructions"], "the AI instruction text changed: update build_scheme_v10.py"
s["ai_instructions"] = s["ai_instructions"].replace(old, new)

s["name"] = "Заселение в апартаменты — версия 10 «Паспорт → инструкция → чек → можно заселяться»"
save_scheme(s, dst)
print(f"saved {dst}: {len(s['states'])} states, {len(s['transitions'])} transitions")
