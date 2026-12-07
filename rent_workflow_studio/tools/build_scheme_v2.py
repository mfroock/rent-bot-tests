"""Build schemes/zaselenie.json (v2) from schemes/zaselenie_fixed.json. Every change is listed below.
Usage (from rent_workflow_studio): python tools/build_scheme_v2.py schemes/zaselenie_fixed.json schemes/zaselenie.json"""
import copy
import json
import sys

src, dst = sys.argv[1], sys.argv[2]
s = json.load(open(src, encoding="utf-8"))
S = {x["id"]: x for x in s["states"]}
E = {x["id"]: x for x in s["events"]}
T = {x["id"]: x for x in s["transitions"]}
G = {x["id"]: x for x in s["guards"]}
layout = s.setdefault("layout", {})


def event(eid, name, source, match=None, description=""):
    if eid in E:
        return E[eid]
    e = {"id": eid, "name": name, "source": source, "description": description}
    if match:
        e["match"] = match
    s["events"].append(e)
    E[eid] = e
    return e


def state(sid, name, say=None, near=None, dx=0, dy=120, description=""):
    st = {"id": sid, "name": name, "description": description, "terminal": False, "on_enter": []}
    if say:
        st["say"] = say
    s["states"].append(st)
    S[sid] = st
    if near and near in layout:
        layout[sid] = {"x": layout[near]["x"] + dx, "y": layout[near]["y"] + dy}
    return st


def arrow(tid, frm, ev, to, guard=None, say=None, auto=False, set_facts=None):
    assert frm in S and to in S and ev in E, (tid, frm, ev, to)
    t = {"id": tid, "from": frm, "event": ev, "to": to, "actions": []}
    if guard:
        t["guard"] = guard
    if say:
        t["say"] = say
    if auto:
        t["auto"] = True
    if set_facts:
        t["set_facts"] = set_facts
    s["transitions"].append(t)
    T[tid] = t
    return t


def guard(gid, description, when=None):
    if gid not in G:
        g = {"id": gid, "description": description}
        if when:
            g["when"] = when
        s["guards"].append(g)
        G[gid] = g


DECLINE = E["guest_declined"]["match"]
PAID = E["immediate_payment"]["match"]

# ---------- 1. The guest can cancel during the free cancellation period ----------
for i, st in enumerate(["free_time", "new_state_37", "new_state_38", "new_state_54", "based_questions"]):
    if not any(t["from"] == st and t["event"] == "guest_declined" for t in s["transitions"]):
        arrow(f"v2_decline_{i}", st, "guest_declined", "cancelled")

# ---------- 2. "Оплатил" works where the guest is asked to pay ----------
arrow("v2_pay_54", "new_state_54", "immediate_payment", "rent_is_paid")
event("payment_reported", "Гость сообщил об оплате", "customer", PAID + ["чек", "квитанция", "скрин оплаты", "[photo]"],
      "Гость пишет, что оплатил, или присылает чек во время ожидания оплаты.")
arrow("v2_pay_reported", "new_state_6", "payment_reported", "new_state_51")

# ---------- 3. Questions: the bot recognises simple and complex questions, and the guest is never stuck after one ----------
BASIC = ["парковка", "парковку", "припарковаться", "wifi", "wi-fi", "вайфай", "вай-фай", "пароль от", "адрес",
         "как добраться", "как доехать", "как пройти", "этаж", "домофон", "полотенца", "постельное", "фен", "утюг",
         "стиральная", "посуда", "кондиционер", "отопление", "во сколько заезд", "во сколько выезд",
         "время заезда", "время выезда", "магазин", "метро", "лифт"]
NON_BASIC = ["скидка", "скидку", "возврат", "вернуть деньги", "жалоба", "претензия", "ранний заезд", "раньше заехать",
             "поздний выезд", "позже выехать", "продлить", "продление", "с животным", "с собакой", "с кошкой",
             "животные", "вечеринка", "праздник", "документы для работы", "отчетные документы", "командировка",
             "другую квартиру", "поменять квартиру", "сломалось", "не работает"]
for eid in ("basic_question_while_waiting", "basic"):
    E[eid]["match"] = list(BASIC)
for eid in ("non_basic_question_while_waiting", "non_basic"):
    E[eid]["match"] = list(NON_BASIC)
# after a simple question (the AI answers it: these phases have no fixed text), the guest goes on as before
arrow("v2_wq_time", "based_quesitons_while_waiting", "arrival_time_received", "quest_is_waiting")
arrow("v2_wq_onsite", "based_quesitons_while_waiting", "guest_on_site", "little_points",
      set_facts={"arrival_confirmed": True, "arrival_not_confirmed": False})
arrow("v2_wq_more", "based_quesitons_while_waiting", "basic_question_while_waiting", "based_quesitons_while_waiting")
arrow("v2_wq_complex", "based_quesitons_while_waiting", "non_basic_question_while_waiting", "new_state_33")
arrow("v2_q_more", "new_state_21", "basic", "new_state_21")
arrow("v2_q_complex", "new_state_21", "non_basic", "new_state_22")
arrow("v2_q_done", "new_state_21", "no_more_questions", "new_state_26")
arrow("v2_fq_more", "based_questions", "ask_based_question", "based_questions")
arrow("v2_fq_done", "based_questions", "no_more_questions", "new_state_38")
# "Ответить" and "Да (есть ещё)" waited for staff steps nobody takes: the guest can just write
arrow("v2_ans_more", "new_state_27", "basic", "new_state_21")
arrow("v2_ans_complex", "new_state_27", "non_basic", "new_state_22")
arrow("v2_ans_done", "new_state_27", "no_more_questions", "new_state_26")
# questions while waiting for arrival ("Я на месте")
arrow("v2_arr_q", "quest_is_waiting", "basic_question_while_waiting", "based_quesitons_while_waiting")
arrow("v2_arr_complex", "quest_is_waiting", "non_basic_question_while_waiting", "new_state_33")

# ---------- 4. A photo without a caption in "Паспорт и предоплата" ----------
event("prepay_receipt_sent", "Гость прислал чек (1 сутки)", "customer",
      ["чек", "квитанция", "квитанцию", "скрин оплаты", "оплатил", "оплатила"], "Чек предоплаты, подписан словом «чек».")
event("unlabeled_photo", "Фото без подписи", "customer", ["[photo]"], "Фото без подписи: паспорт это или чек?")
E["only_passport_sent"]["match"] = ["паспорт"]
T["t45"]["event"] = "prepay_receipt_sent"
state("v2_photo_unclear", "Что на фото?", near="new_state_5", dy=-160,
      say="Подскажите, пожалуйста, что на фото: паспорт или чек? Пришлите его ещё раз с подписью «паспорт» или «чек».")
arrow("v2_photo_unclear", "new_state_5", "unlabeled_photo", "v2_photo_unclear")
arrow("v2_photo_pass", "v2_photo_unclear", "only_passport_sent", "new_state_7")
arrow("v2_photo_receipt", "v2_photo_unclear", "prepay_receipt_sent", "new_state_16",
      set_facts={"receipt_present": True, "receipt_missing": False})
arrow("v2_photo_both", "v2_photo_unclear", "both_sent", "new_state_7",
      set_facts={"receipt_present": True, "receipt_missing": False})
arrow("v2_photo_again", "v2_photo_unclear", "unlabeled_photo", "v2_photo_unclear",
      say="Не вижу подписи. Пришлите фото ещё раз и напишите к нему «паспорт» или «чек».")
arrow("v2_photo_cancel", "v2_photo_unclear", "manager_cancels", "cancelled")

# ---------- 5. Debt from RealtyCalendar (filled by the guest inbox) ----------
s.setdefault("variables", []).append({
    "id": "debt", "name": "Задолженность гостя, ₽ (-1 = неизвестно)", "type": "number", "default": -1,
    "description": "Сумма «Задолженность» из карточки брони в RealtyCalendar. Заполняет гостевой inbox; -1 = не удалось узнать."})
guard("has_debt", "У гостя есть задолженность по брони.", "debt > 0")
guard("no_debt", "Задолженности по брони нет.", "debt == 0")
guard("debt_unknown", "Задолженность не удалось узнать.", "debt < 0")
event("debt_question", "Гость спрашивает, сколько доплатить", "customer",
      ["сколько доплатить", "сколько нужно доплатить", "сколько доплата", "какая доплата", "доплатить", "доплата",
       "сколько я должен", "сколько я должна", "сколько должен", "сколько должна", "задолженность", "долг",
       "сколько осталось оплатить", "сколько еще платить", "сколько платить"],
      "Вопрос о сумме доплаты. Бот отвечает суммой из RealtyCalendar и остаётся в той же фазе.")
DEBT_STATES = ["new_state", "quest_is_waiting", "waiting_for_passprot", "new_state_5", "new_state_39", "new_state_40",
               "new_state_18", "new_state_25", "new_state_6", "new_state_13"]
for st in DEBT_STATES:
    arrow(f"v2_debt_{st}_yes", st, "debt_question", st, guard="has_debt", say="Ваша доплата по брони: {debt} ₽.")
    arrow(f"v2_debt_{st}_no", st, "debt_question", st, guard="no_debt", say="По вашей брони задолженности нет.")
    # unknown: no fixed text, so the AI answers (and calls the manager if it does not know either)
    arrow(f"v2_debt_{st}_unknown", st, "debt_question", st, guard="debt_unknown")

# ---------- 6. Clean-up: events, actions and guards nothing uses ----------
used_e = {t["event"] for t in s["transitions"]} | {tm["event"] for tm in s.get("timers", [])}
used_g = {t.get("guard") for t in s["transitions"]}
used_a = {a for t in s["transitions"] for a in t.get("actions") or []} | {a for x in s["states"] for a in x.get("on_enter") or []}
removed = [e["id"] for e in s["events"] if e["id"] not in used_e]
s["events"] = [e for e in s["events"] if e["id"] in used_e]
s["actions"] = [a for a in s.get("actions", []) if a["id"] in used_a]
keep_g = used_g | {g for g in (s.get("initial_facts") or {})} | {f for t in s["transitions"] for f in (t.get("set_facts") or {})}
s["guards"] = [g for g in s["guards"] if g["id"] in keep_g or g.get("when")]
for f in list(s.get("initial_facts") or {}):
    if f not in {g["id"] for g in s["guards"]}:
        del s["initial_facts"][f]

# ---------- 7. AI instructions ----------
extra = ("\nЕсли гость спрашивает про доплату или задолженность: называй сумму из RealtyCalendar, если она известна; "
         "если неизвестна, не придумывай сумму, а позови администратора ([ADMIN: уточнить задолженность]).\n"
         "Простые вопросы (парковка, Wi-Fi, адрес, полотенца, время заезда) отвечай сам коротко; "
         "сложные (скидки, возвраты, ранний заезд, продление, животные, жалобы) передавай администратору.")
if "доплату или задолженность" not in (s.get("ai_instructions") or ""):
    s["ai_instructions"] = (s.get("ai_instructions") or "").rstrip() + extra
s["description"] = ("Версия 2 (26.11.2026): на основе zaselenie_fixed. Гость может отменить бронь в период бесплатной "
                    "отмены; «оплатил» понимается при ожидании оплаты; после вопроса гость не застревает; фото без "
                    "подписи в «Паспорт и предоплата» — бот уточняет; ответ о доплате из RealtyCalendar ({debt}); "
                    "убраны неиспользуемые события.")

json.dump(s, open(dst, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("removed unused events:", len(removed))
print("states", len(s["states"]), "arrows", len(s["transitions"]), "events", len(s["events"]), "guards", len(s["guards"]))
