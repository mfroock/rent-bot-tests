"""Build VERSION 5 «Авито: безопасная сделка» from version 4A. Every change is listed below; the source is not changed.
Usage (from rent_workflow_studio):
    python tools/build_scheme_v5.py schemes/zaselenie_v4a.json schemes/zaselenie.json

How a stay on Avito goes, and what the graph does now:
  1  Prepayment (about 10 %) is paid THROUGH AVITO, Avito holds it until check-in.
     -> "оплатил" counts only when Avito shows the prepayment (avito_prepaid = 1). Not yet (0): the bot says it does
        not see it yet. Chats not from Avito (-1): as before.
  2  The rest is paid to the owner AT CHECK-IN ("Оплата при заселении", Avito's on_arrival, or the RealtyCalendar debt).
     -> texts say "остаток", not "предоплата"/"доплата"; when nothing is left to pay (debt = 0) the payment step is
        skipped: passport -> instruction.
  3  Contactless check-in: instructions and the door code come a few hours BEFORE arrival; the passport is required by
     law (registration).
     -> the passport is asked as soon as the guest says when they arrive, not when they stand at the door; the code
        comes after the passport check. No passport in time: a reminder, then the admin (not an automatic cancel).
  4  After moving in the guest checks the apartment (cleanliness, hot water, stove, fridge, air conditioner, plumbing);
     problems and disputes: the owner, then Avito support.
     -> "Гость заселился" is not the end of the chat: the bot reminds to check the apartment, a problem goes to the
        admin, "я на месте" after the instruction gets a welcome; the manager closes the stay with "Гость выехал".
  Free cancellation (version 4, section 12) already comes from the booking: Avito's rules and the site's tariff.
"""
import json
import sys

src, dst = sys.argv[1], sys.argv[2]
s = json.load(open(src, encoding="utf-8"))
S = {x["id"]: x for x in s["states"]}
E = {x["id"]: x for x in s["events"]}
T = {x["id"]: x for x in s["transitions"]}
G = {x["id"]: x for x in s["guards"]}
layout = s.setdefault("layout", {})


def event(eid, name, source, match=None, description="", exclude=None):
    e = {"id": eid, "name": name, "source": source, "description": description}
    if match:
        e["match"] = match
    if exclude:
        e["exclude"] = exclude
    s["events"].append(e)
    E[eid] = e
    return e


def state(sid, name, say=None, near=None, dx=0, dy=120, terminal=False):
    st = {"id": sid, "name": name, "description": "", "terminal": terminal, "on_enter": []}
    if say:
        st["say"] = say
    s["states"].append(st)
    S[sid] = st
    if near and near in layout:
        layout[sid] = {"x": layout[near]["x"] + dx, "y": layout[near]["y"] + dy}
    return st


def arrow(tid, frm, ev, to, guard=None, say=None, auto=False, set_facts=None):
    assert frm in S and to in S and ev in E and tid not in T, (tid, frm, ev, to)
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


def live_guard(gid, when, desc):
    g = {"id": gid, "description": desc, "when": when}
    s["guards"].append(g)
    G[gid] = g


def has(frm, ev):
    return any(t["from"] == frm and t["event"] == ev for t in s["transitions"])


# ---------- 1. Prepayment through Avito ----------
s["variables"].append({"id": "avito_prepaid", "name": "Предоплата через Авито (1 = есть, 0 = нет, -1 = не Авито)",
                       "type": "number", "default": -1, "values": [1, 0, -1],
                       "description": "Из брони Авито: статус и сумма предоплаты. Гость это не вводит."})
live_guard("prepaid_yes", "avito_prepaid == 1", "Авито показывает предоплату.")
live_guard("prepaid_no", "avito_prepaid == 0", "Бронь на Авито есть, предоплаты пока нет.")
live_guard("prepaid_unknown", "avito_prepaid < 0", "Не Авито или Авито не сообщает: как раньше, по словам гостя.")
NOT_YET = ("Пока не видим предоплату на Авито. Обычно она появляется в течение нескольких минут — "
           "напишите нам, когда оплата пройдёт.")
for tid in ("t3", "t6", "t11", "t12", "v2_pay_54", "v4_fa_paid"):
    t = T[tid]
    t["guard"] = "prepaid_yes"
    arrow(f"{tid}_v5_unknown", t["from"], t["event"], "rent_is_paid", guard="prepaid_unknown")
    arrow(f"{tid}_v5_not_yet", t["from"], t["event"], t["from"], guard="prepaid_no", say=NOT_YET)
S["rent_is_paid"]["name"] = "Предоплата получена (Авито)"
S["rent_is_paid"]["say"] = "Предоплата получена, спасибо! Авито передаст её нам после вашего заселения."

# ---------- 2. The rest is paid to the owner at check-in ----------
S["new_state_5"]["name"] = "Паспорт и чек остатка (1 сутки)"
S["new_state_5"]["say"] = ("Бронь на 1 сутки: пришлите, пожалуйста, фото паспорта (по закону мы обязаны "
                           "зарегистрировать гостя) и чек об оплате остатка стоимости. После проверки пришлём код от двери.")
S["v4_docs_timeout"]["name"] = "Таймаут: паспорт и чек остатка"
S["v4_docs_timeout"]["say"] = ("Напоминаем: пришлите, пожалуйста, фото паспорта и чек об оплате остатка — без них мы "
                               "не сможем прислать код от двери.")
S["new_state_8"]["name"] = "Оплата остатка при заселении"
S["new_state_8"]["say"] = ("Паспорт проверен. Осталось оплатить остаток стоимости проживания — код от двери пришлём "
                           "сразу после оплаты.")
S["new_state_6"]["name"] = "Ожидание оплаты остатка 7 минут"
S["new_state_6"]["say"] = "У вас 7 минут, чтобы оплатить остаток."
S["new_state_13"]["name"] = "Остаток не поступил"
S["new_state_13"]["say"] = "Время на оплату истекло, оплата остатка не поступила."
S["new_state_10"]["name"] = "Остаток получен"
S["new_state_10"]["say"] = "Оплата получена, спасибо!"
# nothing left to pay (debt = 0): a cached debt can be a stale 0, so the code is never sent on it alone.
# 1 night keeps passport + receipt (the receipt reader looks the debt up again); 2+ nights: the admin confirms.
state("v5_check_no_rest", "Остатка нет — подтверждает администратор",
      "Паспорт проверен, спасибо! По нашим данным остатка к оплате нет — администратор подтвердит это и пришлёт код "
      "от двери.", near="new_state_36", dx=260, dy=140)
T["t16"]["guard"] = "has_debt"
arrow("t16_v5_unknown", "new_state_36", T["t16"]["event"], "new_state_8", guard="debt_unknown", auto=True)
arrow("t16_v5_paid", "new_state_36", T["t16"]["event"], "v5_check_no_rest", guard="no_debt", auto=True)
arrow("v5_no_rest_ok", "v5_check_no_rest", "payment_confirmed", "new_state_10")      # admin: nothing to pay
arrow("v5_no_rest_pay", "v5_check_no_rest", "admin_resolved_extend", "new_state_6")  # admin: there is a rest to pay
arrow("v5_no_rest_mcancel", "v5_check_no_rest", "manager_cancels", "cancelled")

# ---------- 3. Passport and door code before arrival ----------
S["intsruction_without_details"]["say"] = ("Отправляем общую инструкцию по заселению. Код от двери пришлём заранее, "
                                           "после проверки паспорта.")
qw = S["quest_is_waiting"]
qw["name"] = "Время приезда известно"
qw["say"] = "Спасибо! Чтобы заранее прислать вам код от двери, нам нужен паспорт."
event("v5_ask_passport_early", "Запросить паспорт заранее", "system",
      description="Сразу после времени приезда: паспорт и код от двери до приезда, а не у двери.")
arrow("v5_passport_early", "quest_is_waiting", "v5_ask_passport_early", "little_points", auto=True)
S["waiting_for_passprot"]["say"] = ("Пришлите, пожалуйста, фото паспорта — по закону мы обязаны зарегистрировать гостя. "
                                    "После проверки пришлём код от двери.")
S["new_state_46"]["name"] = "Напоминание о паспорте"
S["new_state_46"]["say"] = ("Напоминаем: пришлите, пожалуйста, фото паспорта — без него мы не сможем прислать код "
                            "от двери.")
T["t46"]["to"] = "new_state_9"                       # no passport in time: the admin, not an automatic cancel
T["v4_dt_cancel"]["to"] = "new_state_9"

# ---------- 4. After moving in ----------
sc = S["stay_completed"]
sc["name"] = "Гость заселился"
sc["terminal"] = False
sc["say"] = ("Приятного отдыха! Сразу после заселения проверьте, пожалуйста, чистоту, горячую воду и технику: плиту, "
             "холодильник, кондиционер, сантехнику. Если что-то не так — сразу напишите нам.")
state("v5_checked_out", "Гость выехал", "Спасибо, что выбрали нас! Будем рады видеть вас снова.",
      near="stay_completed", dy=140, terminal=True)
event("guest_checked_out", "Гость выехал", "staff", description="Менеджер отмечает, что проживание закончилось.")
arrow("v5_checkout", "stay_completed", "guest_checked_out", "v5_checked_out")

event("problem_reported", "Гость сообщает о проблеме в квартире", "customer",
      ["не работает", "сломан", "сломался", "сломалась", "грязно", "грязная", "грязный", "грязь", "не убрано",
       "плохо убрано", "нет горячей воды", "нет воды", "нет света", "не включается", "не греет", "протекает", "течет",
       "пахнет", "запах", "тараканы", "клопы", "не соответствует", "не как на фото", "не похоже на фото",
       "не открывается", "не могу открыть", "не могу войти", "не могу зайти", "код не подходит", "код не работает",
       "замок не", "problem", "not working", "broken", "dirty", "no hot water",
       r"re:(?<!\w)\S+\s+не\s+(работает|работают|включается|греет|открывается|закрывается|сливается)",
       r"re:(?<!\w)(нет|не\s+идет)\s+(горячей\s+)?(воды|вода|света|интернета|wi-?fi|вайфая)"],
      "Что-то не так с квартирой или с доступом: грязно, нет воды, сломана техника, код не подходит.",
      exclude=[r"re:(?<!\w)(все|всё)\s+(работает|ок|хорошо|отлично|чисто|в порядке)",
               r"re:ничего\s+не\s+(сломан\w*|течет|пахнет)"])
PROBLEM_WORDS = (r"re:(?<!\w)(не\s+(работает|работают|включается|греет|открывается|закрывается)|сломал\w*|"
                 r"нет\s+(горячей\s+)?воды|протекает|грязн\w*|not working|broken)")
for eid in ("basic", "non_basic", "basic_question_while_waiting", "non_basic_question_while_waiting"):  # a problem, not a question
    E[eid].setdefault("exclude", []).append(PROBLEM_WORDS)
state("v5_problem", "Проблема в квартире",
      "Очень жаль! Уже передали администратору, он свяжется с вами в ближайшее время. Если вопрос не решится, "
      "можно также обратиться в поддержку Авито.", near="stay_completed", dx=280, dy=0)
arrow("v5_problem_answered", "v5_problem", "admin_answered", "new_state_24")
event("v5_problem_more", "Гость пишет ещё о проблеме", "customer", ["[any]"],
      "Пока администратор не ответил, гость дописывает подробности.")
arrow("v5_problem_more", "v5_problem", "v5_problem_more", "v5_problem")   # no text: the AI or the admin answers

WELCOME = ("Добро пожаловать! Осмотрите, пожалуйста, квартиру: чистота, горячая вода, плита, холодильник, "
           "кондиционер, сантехника. Если что-то не так — сразу напишите нам.")
AFTER_INSTRUCTION = ["new_state_18", "new_state_19", "new_state_21", "new_state_24", "new_state_25", "new_state_27",
                     "stay_completed"]
for frm in AFTER_INSTRUCTION:
    arrow(f"v5_problem_{frm}", frm, "problem_reported", "v5_problem")
    if not has(frm, "guest_on_site"):
        arrow(f"v5_onsite_{frm}", frm, "guest_on_site", frm, say=WELCOME)
for ev, to in (("has_questions", "new_state_19"), ("basic", "new_state_21"), ("non_basic", "new_state_22")):
    arrow(f"v5_stay_{ev}", "stay_completed", ev, to)
yes = T["v2_debt_new_state_yes"]["say"]
no = T["v2_debt_new_state_no"]["say"]
for frm in ("stay_completed", "v5_problem"):
    arrow(f"v5_debt_{frm}_yes", frm, "debt_question", frm, guard="has_debt", say=yes)
    arrow(f"v5_debt_{frm}_no", frm, "debt_question", frm, guard="no_debt", say=no)
    arrow(f"v5_debt_{frm}_unknown", frm, "debt_question", frm, guard="debt_unknown")
# the passport timer now starts hours before arrival: the guest may ask questions meanwhile (the AI answers)
for frm in ("waiting_for_passprot", "new_state_5"):
    arrow(f"v5_wait_q_{frm}", frm, "basic_question_while_waiting", frm)
    arrow(f"v5_wait_complex_{frm}", frm, "non_basic_question_while_waiting", "new_state_33")

# ---------- 5. Review fixes (logic reviewer, 28.11.2026) ----------
# 5.1 The rest is paid AT CHECK-IN: after an early passport check the bot waits for the guest's arrival, and only
#     then starts the 7-minute payment. A guest who already wrote "я на месте" goes straight on.
state("v5_wait_arrival_pay", "Паспорт принят, остаток при заселении",
      "Паспорт проверен, спасибо! Остаток стоимости оплачивается при заселении: когда будете на месте, напишите "
      "«я на месте». Сразу после оплаты пришлём код от двери.", near="new_state_36", dx=260, dy=0)
for tid in ("t16", "t16_v5_unknown"):
    T[tid]["to"] = "v5_wait_arrival_pay"
event("v5_arrived_already", "Гость уже на месте", "system", description="Гость уже написал «я на месте».")
arrow("v5_pay_now", "v5_wait_arrival_pay", "v5_arrived_already", "new_state_8", guard="arrival_confirmed", auto=True)
ON_SITE = {"arrival_confirmed": True, "arrival_not_confirmed": False}
arrow("v5_pay_onsite", "v5_wait_arrival_pay", "guest_on_site", "new_state_8", set_facts=dict(ON_SITE))
arrow("v5_pay_early", "v5_wait_arrival_pay", "payment_reported", "new_state_51")       # paid before arrival
arrow("v5_pay_wait_q", "v5_wait_arrival_pay", "basic_question_while_waiting", "v5_wait_arrival_pay")
arrow("v5_pay_wait_complex", "v5_wait_arrival_pay", "non_basic_question_while_waiting", "new_state_9")
arrow("v5_pay_wait_mcancel", "v5_wait_arrival_pay", "manager_cancels", "cancelled")

# 5.2 Timers fit a passport asked hours before arrival: reminder after 1 h, the admin after 2 more hours.
for tm in s["timers"]:
    if tm["id"] == "passport_timer":
        tm["after_seconds"] = 3600
    if tm["id"] == "passport_cancel_timer":
        tm["after_seconds"] = 7200

# 5.3 "Я у двери" while documents or the payment are not done yet: the bot says what is missing (and remembers the
#     guest is on site, so the payment starts at once later).
WAIT_DOCS = ["waiting_for_passprot", "new_state_46", "new_state_5", "v4_docs_timeout", "v2_photo_unclear",
             "new_state_39", "new_state_40", "new_state_45", "new_state_49", "new_state_63", "new_state_65",
             "new_state_68"]
CHECKING = ["new_state_43", "new_state_57", "new_state_2", "new_state_20",
            "new_state_31", "new_state_50", "new_state_53", "new_state_55", "new_state_58", "new_state_67",
            "new_state_69", "new_state_72", "new_state_51"]
PAYING = ["new_state_6", "new_state_13", "v5_check_no_rest"]
AT_DOOR = {"docs": "Вы на месте — отлично! Код от двери пришлём сразу после проверки документов: пришлите, "
                   "пожалуйста, то, что мы просили выше.",
           "check": "Вы на месте — отлично! Документы ещё проверяем, это пара минут. Код пришлём сразу после проверки.",
           "pay": "Вы на месте — отлично! Код от двери пришлём сразу после оплаты остатка."}
for group, ids in (("docs", WAIT_DOCS), ("check", CHECKING), ("pay", PAYING)):
    for frm in ids:
        if not has(frm, "guest_on_site"):
            arrow(f"v5_door_{frm}", frm, "guest_on_site", frm, say=AT_DOOR[group], set_facts=dict(ON_SITE))

# 5.4 Problems BEFORE the instruction (the code does not work, the apartment is not like the photos): to the admin,
#     who resolves it with his usual buttons; the guest is told about Avito support and the prepayment refund.
S["v5_problem"]["say"] += " Если квартира не соответствует описанию, Авито вернёт предоплату через поддержку."
BEFORE_SAY = ("Очень жаль! Уже передали администратору. Если квартира не соответствует описанию, можно обратиться "
              "в поддержку Авито — предоплата будет возвращена.")
for frm in ["new_state", "based_quesitons_while_waiting", "v5_wait_arrival_pay"] + WAIT_DOCS + CHECKING + PAYING:
    if not has(frm, "problem_reported"):
        arrow(f"v5_problem_before_{frm}", frm, "problem_reported", "new_state_9", say=BEFORE_SAY)

# 5.5 A booking REQUEST is not a confirmed booking: questions and a cancel already work before the guest says
#     "бронь готова"; withdrawing a request costs nothing.
for ev, to in (("guest_has_questions", "new_state_37"), ("basic", "based_questions"), ("non_basic", "v4_free_admin"),
               ("guest_declined", "cancelled")):
    if not has("created", ev):
        arrow(f"v5_request_{ev}", "created", ev, to)
for g, text in (("on", "Бесплатная отмена будет действовать по правилам вашей брони на Авито."),
                ("off", "По условиям этой брони бесплатной отмены нет."),
                ("unknown", "Условия отмены будут указаны в брони на Авито.")):
    arrow(f"v5_request_terms_{g}", "created", "cancel_terms_question", "created", guard=f"free_cancel_{g}", say=text)

# 5.6 Remainder receipt is not the Avito prepayment; cancels after the prepayment mention Avito's rules.
S["new_state_5"]["say"] = S["new_state_5"]["say"].replace("чек об оплате остатка стоимости",
                                                          "чек об оплате остатка стоимости (не предоплаты на Авито)")
for t in s["transitions"]:
    if t["event"] == "guest_declined" and t["to"] == "new_state_9" and t.get("say"):
        t["say"] = ("Передаём вашу отмену администратору: он проверит условия возврата по вашей брони. "
                    "Предоплата через Авито возвращается по правилам Авито.")
arrow("v5_pay_wait_decline", "v5_wait_arrival_pay", "guest_declined", "new_state_9",
      say="Передаём вашу отмену администратору: он проверит условия возврата по вашей брони. "
          "Предоплата через Авито возвращается по правилам Авито.")

# 5.7 While the admin handles the chat the guest is answered, not told "не понял".
event("v5_waiting_admin", "Гость пишет, пока чат у администратора", "customer", ["[any]"],
      "Любое сообщение, пока вопрос у администратора.")
arrow("v5_admin_busy", "new_state_9", "v5_waiting_admin", "new_state_9",
      say="Администратор уже занимается вашим вопросом и скоро ответит.")

s["ai_instructions"] += ("\nЗалог (если он есть): сумма и условия возврата — в договоре; не придумывай сумму, позови "
                         "администратора. Предоплата через Авито не входит в остаток, который гость платит при заселении.")

# 5.9 Traps from the Avito test set: almost there is not on site; a promise or a question is not a document sent.
E["guest_on_site"].setdefault("exclude", []).append(r"re:(?<!\w)(почти|ищем парковку|ищу парковку|паркуемся)")
for eid in ("prepay_receipt_sent", "payment_reported", "only_receipt_sent"):
    E[eid].setdefault("exclude", []).append(
        r"[no photo] re:(?<!\w)(потом|позже|попозже|найду|поищу|сейчас не могу|не могу найти)(?!\w)")
for eid in ("only_passport_sent", "both_sent"):
    E[eid].setdefault("exclude", []).append("[no photo] [question]")

# 5.8 "Время приезда известно" is now passed through at once (passport asked early): its old exits, and the "time
#     already given" returns to it, can never be taken any more — removed (the scenario tester listed them).
s["transitions"] = [t for t in s["transitions"]
                    if not (t["from"] == "quest_is_waiting" and t["id"] != "v5_passport_early")
                    and t["id"] not in ("v4_t24_known", "v4_t26_known")]
for tid in ("t24", "t26"):
    T[tid].pop("guard", None)
used = {t["event"] for t in s["transitions"]} | {tm["event"] for tm in s["timers"]}
s["events"] = [e for e in s["events"] if e["id"] in used]

s["name"] = "Заселение в апартаменты — версия 5 «Авито»"
s["description"] = ("ВЕРСИЯ 5 «Авито: безопасная сделка» (28.11.2026), на основе версии 4A. Предоплата — через Авито "
                    "(бот проверяет её по данным Авито); остаток — владельцу при заселении (нет остатка — шаг оплаты "
                    "пропускается); паспорт и код от двери — заранее, после времени приезда; без паспорта — "
                    "напоминание и администратор, а не отмена; после заселения — проверка квартиры, проблемы — "
                    "администратору и в поддержку Авито; «Гость выехал» закрывает проживание. Бесплатная отмена — "
                    "по данным брони.")
s["ai_instructions"] = (s.get("ai_instructions") or "").rstrip() + (
    "\nАвито: предоплату (обычно 10 %) гость платит через Авито, Авито держит её до заселения. Остаток гость платит "
    "владельцу при заселении. Паспорт нужен по закону для регистрации. Код от двери — только после проверки паспорта "
    "(и оплаты остатка, если он есть). Если с квартирой что-то не так, скажи, что передал администратору, и что "
    "можно обратиться в поддержку Авито.")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from workflow_builder.store import save_scheme  # noqa: E402  (atomic: the inbox may read the file meanwhile)
save_scheme(s, dst)
print("written", dst, "-", len(s["states"]), "states,", len(s["transitions"]), "transitions")
