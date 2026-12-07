"""Build the two v4 schemes from schemes/zaselenie_v3.json. Every change is listed below; the source is not changed.
In the final version, schemes/zaselenie.json IS version 4A (the one the bot uses); 4B is schemes/zaselenie_v4b.json.
Usage (from rent_workflow_studio):
    python tools/build_scheme_v4.py schemes/zaselenie_v3.json schemes/zaselenie.json a
    python tools/build_scheme_v4.py schemes/zaselenie_v3.json schemes/zaselenie_v4b.json b

  a = "доплата": the 7-minute payment after the passport check stays, but it is a surcharge (доплата), and the
      check-in instruction is sent only after it is paid.
  b = "без второй оплаты": the second payment is removed; the instruction is sent right after the passport check.

Both versions get the same other fixes (numbers = the review items):
  2  the weekday split (Fri–Sun / Mon–Thu) did nothing: removed, nights are checked directly
  3  questions after the instruction: the guest can ask right away, and is never stuck in "Ответить"
  4  after an answer while waiting the bot does not ask the arrival time again if the guest already gave it
  5  timeouts: 1 night "Паспорт и предоплата" has the same 30 + 15 minutes as 2+ nights; every "please resend"
     phase calls the admin after 30 minutes; a second "не скину" calls the admin instead of restarting the timer
  6  "younger than 18" no longer cancels by itself: the admin decides
  7  "Проверка не пройдена" (29, 58): no silent phases waiting for steps that were meant to be automatic
  8  before payment a complex question goes to the admin; after payment the guest's cancel goes to the admin and
     the manager can cancel from every waiting phase
  9  the debt question is answered in more phases
  10 names: "Оплата после дедлайна получена" -> "Оплата на проверке"
  11 traps: "я ещё не оплатил", "паспорт позже", "а отменить можно?" are not the step (event "exclude")
  12 free cancellation comes from the booking (Avito rules, booking site tariff), the guest does not choose it
The receipt reader phases (new_state_20, 53, 69, 72) and their events are kept: the inbox uses them by name."""
import json
import sys

src, dst, variant = sys.argv[1], sys.argv[2], sys.argv[3]
assert variant in ("a", "b"), "variant must be a or b"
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
    assert tid not in T, tid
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


def has(frm, ev):
    return any(t["from"] == frm and t["event"] == ev for t in s["transitions"])


def guard(gid, description):
    if gid not in G:
        g = {"id": gid, "description": description}
        s["guards"].append(g)
        G[gid] = g


def drop_transitions(pred):
    for t in [t for t in s["transitions"] if pred(t)]:
        s["transitions"].remove(t)
        T.pop(t["id"], None)


def drop_states(ids):
    ids = set(ids)
    drop_transitions(lambda t: t["from"] in ids or t["to"] in ids)
    s["timers"] = [tm for tm in s["timers"] if tm["in_state"] not in ids]
    s["states"] = [x for x in s["states"] if x["id"] not in ids]
    for sid in ids:
        S.pop(sid, None)
        layout.pop(sid, None)


def timer(tid, in_state, seconds, ev):
    s["timers"].append({"id": tid, "in_state": in_state, "after_seconds": seconds, "event": ev})


# ---------- 1. The second payment ----------
if variant == "a":
    S["new_state_8"]["name"] = "Запрос доплаты"
    S["new_state_8"]["say"] = ("Паспорт проверен. Осталось внести доплату по брони — "
                               "инструкцию по заселению пришлём сразу после неё.")
    S["new_state_6"]["name"] = "Ожидание доплаты 7 минут"
    S["new_state_6"]["say"] = "У вас 7 минут, чтобы внести доплату."
    S["new_state_13"]["name"] = "Доплата не поступила"
    S["new_state_13"]["say"] = "Время на доплату истекло, оплата не поступила."
    S["new_state_10"]["name"] = "Доплата получена"
    S["new_state_10"]["say"] = "Доплата получена, спасибо!"
    T["t78"]["to"] = "new_state_17"          # paid -> instruction -> questions (was: paid -> questions, no instruction)
    T["t78"]["event"] = "send_full_instruction"
    S["new_state_51"]["name"] = "Оплата на проверке"            # 10
else:
    T["t16"]["to"] = "new_state_17"          # passport passed -> instruction -> questions
    T["t16"]["event"] = "auto_send_full_instruction_2"
    drop_states(["new_state_8", "new_state_6", "new_state_10", "new_state_13", "new_state_51", "new_state_15"])

# ---------- 2. Weekday split did nothing ----------
drop_states(["new_state_3", "new_state_4"])
arrow("v4_stay_2plus", "little_points", "stay_2plus_days", "new_state_12", guard="stay_two_plus", auto=True)
arrow("v4_stay_1", "little_points", "stay_1_day", "new_state_14", guard="stay_one_night", auto=True)

# ---------- 3. Questions after the instruction ----------
arrow("v4_q18_basic", "new_state_18", "basic", "new_state_21")
arrow("v4_q18_complex", "new_state_18", "non_basic", "new_state_22")
arrow("v4_q19_done", "new_state_19", "no_more_questions", "new_state_26")
arrow("v4_q24_done", "new_state_24", "no_more_questions", "new_state_26")
arrow("v4_q24_basic", "new_state_24", "basic", "new_state_21")
arrow("v4_q24_complex", "new_state_24", "non_basic", "new_state_22")
arrow("v4_q24_more", "new_state_24", "yes_more", "new_state_27")

# ---------- 4. Do not ask the arrival time again ----------
guard("arrival_time_given", "Гость уже написал, во сколько приедет.")
guard("arrival_time_missing", "Гость ещё не написал, во сколько приедет.")
s["initial_facts"]["arrival_time_missing"] = True
GIVEN = {"arrival_time_given": True, "arrival_time_missing": False}
for tid in ("t20", "v2_wq_time"):
    T[tid]["set_facts"] = dict(GIVEN)
for tid, frm in (("t24", "based_quesitons_while_waiting"), ("t26", "new_state_34")):
    T[tid]["guard"] = "arrival_time_missing"
    arrow(f"v4_{tid}_known", frm, T[tid]["event"], "quest_is_waiting", guard="arrival_time_given")

# ---------- 5. Timeouts ----------
event("docs_timeout", "Таймаут: паспорт и предоплата", "timer", description="30 минут без паспорта и чека (1 сутки).")
event("docs_timeout_cancel", "Таймаут: отмена (1 сутки)", "timer", description="Ещё 15 минут без документов.")
state("v4_docs_timeout", "Таймаут: паспорт и предоплата",
      "Мы не получили паспорт и чек вовремя. Если пришлёте их в течение 15 минут, мы продолжим заселение, "
      "иначе бронь будет отменена.", near="new_state_5", dx=260, dy=0)
for frm in ("new_state_5", "v2_photo_unclear"):
    arrow(f"v4_{frm}_timeout", frm, "docs_timeout", "v4_docs_timeout")
    timer(f"v4_{frm}_timer", frm, 1800, "docs_timeout")
arrow("v4_dt_pass", "v4_docs_timeout", "only_passport_sent", "new_state_7")
arrow("v4_dt_receipt", "v4_docs_timeout", "prepay_receipt_sent", "new_state_16",
      set_facts={"receipt_present": True, "receipt_missing": False})
arrow("v4_dt_both", "v4_docs_timeout", "both_sent", "new_state_7",
      set_facts={"receipt_present": True, "receipt_missing": False})
arrow("v4_dt_photo", "v4_docs_timeout", "unlabeled_photo", "v4_docs_timeout",
      say=T["v2_photo_again"].get("say"))          # stays here: an unlabeled photo does not restart the 15 minutes
arrow("v4_dt_cancel", "v4_docs_timeout", "docs_timeout_cancel", "cancelled")
timer("v4_docs_cancel_timer", "v4_docs_timeout", 900, "docs_timeout_cancel")

event("resend_timeout", "Таймаут: документ не прислан", "timer",
      description="30 минут после просьбы прислать документ ещё раз.")
for frm in ("new_state_39", "new_state_40", "new_state_45", "new_state_49", "new_state_63", "new_state_65",
            "new_state_68"):
    arrow(f"v4_{frm}_timeout", frm, "resend_timeout", "new_state_9", say="Мы пока не получили документ.")
    timer(f"v4_{frm}_timer", frm, 1800, "resend_timeout")
S["new_state_9"]["say"] = "Передали ваш чат администратору, он скоро ответит."

guard("passport_refused", "Гость уже один раз отказался присылать паспорт.")
guard("passport_not_refused", "Гость ещё не отказывался присылать паспорт.")
s["initial_facts"]["passport_not_refused"] = True
T["t39"]["guard"] = "passport_not_refused"
T["t39"]["set_facts"] = {"passport_refused": True, "passport_not_refused": False}
for phrase in ("не хочу присылать", "не хочу отправлять", "не буду присылать",
               r"re:(?<!\w)не\s+(хочу|буду|стану|могу)\s+(присылать|прислать|отправлять|отправить|скидывать|скинуть)"):
    if phrase not in E["passport_not_sent"]["match"]:
        E["passport_not_sent"]["match"].append(phrase)
arrow("v4_refused_again", "waiting_for_passprot", "passport_not_sent", "new_state_9", guard="passport_refused")

# ---------- 6. Younger than 18: the admin decides ----------
S["new_state_42"]["name"] = "Возраст под вопросом (нет 18?)"
S["new_state_42"]["say"] = "Нам нужно дополнительно проверить паспорт."
T["t76"]["to"] = "new_state_9"
E["minor_refused"]["name"] = "Проверка возраста администратором"

# ---------- 7. Silent "Проверка не пройдена" phases ----------
drop_transitions(lambda t: t["id"] == "t57")       # under_18 from 29: the reader's "minor" step already goes to 42
T["t67"]["auto"] = True                              # passport not recognised -> ask again at once
T["t92"]["event"] = "rules_violation"                # receipt failed (58): same two steps as 31
T["t90"]["event"] = "check_reader_failed_blurry"

# ---------- 8. Complex questions before payment, cancels after payment ----------
state("v4_free_admin", "Вопрос администратору (до оплаты)",
      "Этот вопрос передали администратору, он скоро ответит.", near="new_state_37", dx=260, dy=0)
arrow("v4_free_basic", "free_time", "basic", "based_questions")
for frm in ("free_time", "new_state_37", "based_questions"):
    arrow(f"v4_{frm}_complex", frm, "non_basic", "v4_free_admin")
arrow("v4_fa_answered", "v4_free_admin", "admin_answered", "based_questions")
arrow("v4_fa_paid", "v4_free_admin", "immediate_payment", "rent_is_paid")
arrow("v4_fa_decline", "v4_free_admin", "guest_declined", "cancelled")
arrow("v4_fa_cancel", "v4_free_admin", "manager_cancels", "cancelled")

AFTER_PAYMENT = ["new_state", "quest_is_waiting", "based_quesitons_while_waiting", "waiting_for_passprot",
                 "new_state_46", "new_state_5", "v2_photo_unclear", "v4_docs_timeout", "new_state_39", "new_state_40",
                 "new_state_45", "new_state_49", "new_state_63", "new_state_65", "new_state_68", "new_state_18"]
if variant == "a":
    AFTER_PAYMENT += ["new_state_6", "new_state_13"]
for frm in AFTER_PAYMENT:
    if not has(frm, "guest_declined"):
        arrow(f"v4_{frm}_decline", frm, "guest_declined", "new_state_9",
              say="Передаём вашу отмену администратору: он проверит условия возврата.")
    if not has(frm, "manager_cancels"):
        arrow(f"v4_{frm}_mcancel", frm, "manager_cancels", "cancelled")

# ---------- 9. Debt question in more phases ----------
yes = T["v2_debt_new_state_yes"].get("say")
no = T["v2_debt_new_state_no"].get("say")
for frm in ["free_time", "new_state_37", "based_questions", "new_state_38", "new_state_54", "v4_free_admin",
            "based_quesitons_while_waiting", "new_state_19", "new_state_21", "new_state_24", "new_state_27",
            "new_state_46", "v2_photo_unclear", "v4_docs_timeout", "new_state_45", "new_state_49", "new_state_63",
            "new_state_65", "new_state_68"]:
    if has(frm, "debt_question"):
        continue
    arrow(f"v4_debt_{frm}_yes", frm, "debt_question", frm, guard="has_debt", say=yes)
    arrow(f"v4_debt_{frm}_no", frm, "debt_question", frm, guard="no_debt", say=no)
    arrow(f"v4_debt_{frm}_unknown", frm, "debt_question", frm, guard="debt_unknown")   # no text: the AI calls the admin

# ---------- 11. Traps and real guest wording (AI tester, 28.11.2026) ----------
# "exclude" = rules that stop an event from matching (chat.py: excluded). Negations, promises and questions are
# not the step itself: "я ещё не оплатил", "паспорт скину позже", "а отменить можно?" ...
NEG = r"re:(?<!\w)(не|ни)\s+(\S+\s+){0,2}"


def add(eid, key, rules):
    if eid in E:
        lst = E[eid].setdefault(key, [])
        lst += [r for r in rules if r not in lst]


PAY_EVENTS = ["immediate_payment", "asked_and_paid", "no_questions_after_payment", "payment_reported",
              "late_payment", "prepay_receipt_sent"]
for eid in PAY_EVENTS:
    add(eid, "exclude", [
        NEG + r"(оплат|перев|внес|скин|кин|отправ|перечисл|заплат|прош|получ)",
        r"re:(?<!\w)(оплачу|переведу|заплачу|внесу|перечислю|оплатим|переведем)(?!\w)",
        r"re:(?<!\w)(отправлю|скину|кину)\s+(\S+\s+)?(деньг|оплат|сумм|предоплат|доплат)\w*",
        r"re:(?<!\w)(не прошл|не проход|не работает|отклон|ошибк)",
        r"re:(?<!\w)(подожд|погод)\w*"])
    add(eid, "match", ["paid", "i paid", "payment done", "money sent", "sent the money", "transferred"])

add("guest_on_site", "exclude", [
    NEG + r"(на месте|приех|подъех|доех|добрал|у подъезда|у двери|у входа|тут|здесь|подош|пришл)",
    r"re:(?<!\w)(в дороге|в пути|в пробке|задержива\w*|в метро|на вокзале|в аэропорту|в поезде|в самолете|"
    r"еду|едем|выезжа\w*|скоро буд\w*|будем через|буду через|через \d+\s*мин\w*|подъезжа\w*)"])
add("guest_on_site", "match", ["у квартиры", "возле квартиры", "возле входа", "у входа", "возле подъезда",
                               "около подъезда", "уже на месте", "we are here", "i am here", "i'm here", "arrived",
                               r"re:(?<!\w)(стою|стоим|ждем|жду)\s+(у|возле|около|под)\s"])

for eid in ("only_passport_sent", "both_sent"):
    add(eid, "exclude", [
        "[no photo] " + NEG + r"(отправ|скин|кин|прислал|присыл|могу|найд|наш|получ|сфот|фот|сдела)",
        r"[no photo] re:(?<!\w)(позже|попозже|потом|завтра|утром|вечером|когда приеду|как приеду|по приезд\w*|"
        r"пришлю|скину|отправлю|кину|сфоткаю|сфотографирую|ищу|не получилось)(?!\w)"])
add("only_passport_sent", "match", ["pasport", "passport", "пасспорт"])
add("both_sent", "match", [r"re:(?<!\w)паспорт\w*\s+(\S+\s+){0,3}(и|плюс|\+)\s+(\S+\s+){0,2}чек",
                           "passport and receipt", "both documents"])

add("guest_declined", "exclude", [
    "[question]",
    r"re:(?<!\w)(отмен|отказ)\w*\s+не\s+(хочу|буду|собираюсь|надо|нужно)",
    r"re:вопрос\w*\s+(про|по|насчет|об?)\s+отмен",
    r"re:(?<!\w)не\s+(хочу|буду|собираюсь|надо|нужно|стану)\s+(\S+\s+)?(отмен|отказ)",
    r"re:(?<!\w)(не отменя\w*|не отказыва\w*|просто спрашива\w*|условия отмен\w*|срок\w* (бесплатной )?отмен\w*|"
    r"если отмен\w*|думаю об отмене|пока не решил\w*|интересно)"])
add("guest_declined", "match", ["cancel", "cancel please", "we are not coming", "i want to cancel"])

for eid in ("no_questions", "no_more_questions"):
    add(eid, "exclude", [
        "[question]",
        r"re:(вопрос\w* есть|есть (еще )?(один )?вопрос|еще (есть|один|вопрос)|(^|\s)но (про|а|как|где|что|когда)|"
        r"^нет,? (вопросы|есть|подожд)|есть еще(?!\w)|(?<!\w)ой,? нет)"])
    add(eid, "match", ["больше ничего", "ничего больше", "no more", "no questions", "all clear",
                       "вопросов не осталось", "вопросов нету", "нету вопросов", "вопросов пока нет",
                       "вопросов пока нету", "ничего не надо", "ничего не нужно",
                       r"re:^(ага|ок|оки|норм|да|ну|хорошо)?[ ,]*(все|всё)[ ,.!)]*(спс|спасибо|понятно|ясно)?[ .!)]*$"])

add("booking_ready", "match", [r"re:(?<!\w)(бронь|бронирование)\s+(\S+\s+)?(сделал\w*|оформил\w*)",
                               "booked", "i booked", "забронил"])
for eid in ("has_questions", "guest_has_questions"):
    add(eid, "match", ["i have a question", "have a question", "question about", "уточнить кое-что", "вопрос есть",
                       "вопрос у меня", "возник вопрос", "спросить хочу", "хочу кое-что спросить"])
for eid in ("basic", "basic_question_while_waiting"):
    add(eid, "match", ["заправка", "мусор", "ключ", "ключи", "машину поставить", "где поставить машину",
                       "магазин", "аптека"])
for eid in ("non_basic", "non_basic_question_while_waiting"):
    add(eid, "match", ["раскладушк", "раскладушку", "детская кроватка", "кроватку", "выселение", "позднее выселение",
                       "с котом", "с питомцем", "extend", "one more night", "late check-out", "early check-in"])
add("passport_not_sent", "match", ["паспорта с собой нет", "паспорта нет", "will not send", "won't send"])
add("yes_more", "match", ["one more question", "yes, one more", "another question"])

# ---------- 12. Free cancellation comes from the booking, not from the guest ----------
# The inbox fills "free_cancel": Avito = the cancellation rules of Settings and the check-in date (again at every
# message); RealtyCalendar = the booking site's tariff ("Невозвратный") and cancellation text. 1 / 0 / -1 unknown.
s["variables"].append({"id": "free_cancel", "name": "Бесплатная отмена (1 = есть, 0 = нет, -1 = неизвестно)",
                       "type": "number", "default": -1, "values": [1, 0, -1],
                       "description": "Из брони, гость это не выбирает: правила отмены Авито (Настройки → Авито) и "
                                      "дата заезда, тариф и условия отмены с сайта бронирования (RealtyCalendar)."})
for gid, when, desc in (("free_cancel_on", "free_cancel == 1", "Сейчас действует бесплатная отмена (по данным брони)."),
                        ("free_cancel_off", "free_cancel == 0", "Бесплатной отмены нет: невозвратный тариф или срок прошёл."),
                        ("free_cancel_unknown", "free_cancel < 0", "Условия отмены по брони неизвестны.")):
    s["guards"].append({"id": gid, "description": desc, "when": when})
    G[gid] = s["guards"][-1]

ft = S["free_time"]
ft["name"] = "Бронь подтверждена (до оплаты)"
ft["description"] = "Гость ещё не оплатил. Есть ли бесплатная отмена, бот знает из данных брони."
greeting = ft.pop("say")
T["t1"]["guard"] = "free_cancel_on"
T["t1"]["say"] = greeting.replace("сейчас действует время бесплатной отмены", "сейчас действует бесплатная отмена")
arrow("v5_t1_off", "created", "booking_ready", "free_time", guard="free_cancel_off",
      say="Здравствуйте! Ваша бронь на {nights} сут. подтверждена. По условиям вашей брони бесплатной отмены нет. "
          "У вас есть вопросы по бронированию?")
arrow("v5_t1_unknown", "created", "booking_ready", "free_time", guard="free_cancel_unknown",
      say="Здравствуйте! Ваша бронь на {nights} сут. подтверждена. У вас есть вопросы по бронированию?")

BEFORE_PAYMENT = ["free_time", "new_state_37", "new_state_38", "new_state_54", "based_questions", "v4_free_admin"]
for frm in BEFORE_PAYMENT:
    for t in [t for t in s["transitions"] if t["from"] == frm and t["event"] == "guest_declined"]:
        t["guard"] = "free_cancel_on"                     # a free cancel: the bot cancels by itself
    for g in ("off", "unknown"):
        arrow(f"v5_{frm}_decline_{g}", frm, "guest_declined", "new_state_9", guard=f"free_cancel_{g}",
              say="Передаём отмену администратору: он проверит условия возврата по вашей брони.")

event("cancel_terms_question", "Гость спрашивает об условиях отмены", "customer",
      ["условия отмены", "условия отмены брони", "бесплатная отмена", "бесплатно отменить", "до какого можно отменить",
       "до скольки можно отменить", "можно ли отменить", "как работает отмена", "правила отмены", "если отменю",
       "деньги вернутся", "вернете деньги если", "cancellation policy", "free cancellation",
       r"re:(?<!\w)(как|когда|до како\w+|до скольки|можно ли|а можно|можно)\s+(\S+\s+){0,2}отмен\w*",
       r"re:(?<!\w)(условия|правила|срок\w*)\s+(\S+\s+){0,2}отмен\w*",
       r"re:вопрос\w*\s+(про|по|насчет|об?)\s+отмен\w*"],
      "Гость спрашивает, можно ли отменить бесплатно и до какого срока, но не отменяет.")
for eid in ("guest_has_questions", "has_questions"):      # a question about cancelling gets the terms answer
    add(eid, "exclude", [r"re:(?<!\w)(отмен\w*|отказ\w*|cancel\w*)"])
TERMS = {"on": "По условиям вашей брони сейчас действует бесплатная отмена. Если решите отменить, просто напишите об этом.",
         "off": "По условиям вашей брони бесплатной отмены нет. Если всё же нужно отменить, напишите — администратор "
                "проверит условия возврата.",
         "unknown": "Условия отмены по вашей брони уточнит администратор. Если хотите отменить, напишите об этом."}
CAN_CANCEL = sorted({t["from"] for t in s["transitions"] if t["event"] == "guest_declined"})   # wherever a cancel is possible
for frm in CAN_CANCEL:
    for g, text in TERMS.items():
        arrow(f"v5_terms_{frm}_{g}", frm, "cancel_terms_question", frm, guard=f"free_cancel_{g}", say=text)

s["ai_instructions"] = (s.get("ai_instructions") or "").rstrip() + (
    "\nБесплатная отмена: смотри данные брони (правила отмены Авито, тариф и условия с сайта бронирования). "
    "Гость не выбирает, есть ли у него бесплатная отмена. Не обещай бесплатную отмену и возврат денег, если по "
    "данным брони её нет или условия неизвестны — тогда скажи, что условия проверит администратор.")

# ---------- clean up what is no longer used ----------
used_e = {t["event"] for t in s["transitions"]} | {tm["event"] for tm in s["timers"]}
s["events"] = [e for e in s["events"] if e["id"] in used_e]
used_g = {t.get("guard") for t in s["transitions"]} | set(s["initial_facts"]) | \
         {g for t in s["transitions"] for g in (t.get("set_facts") or {})}
s["guards"] = [g for g in s["guards"] if g["id"] in used_g]

s["description"] = ("Версия 4" + ("A (доплата)" if variant == "a" else "B (без второй оплаты)") + " (28.11.2026): "
                    "на основе версии 3. " + ("Оплата после паспорта — это доплата, инструкция только после неё. "
                    if variant == "a" else "Второй оплаты нет: инструкция сразу после проверки паспорта. ") +
                    "Без лишнего деления по дням недели; вопросы можно задавать сразу; время приезда не спрашивается "
                    "повторно; таймауты в 1 сутки и при повторной отправке; «нет 18» решает администратор; отмена "
                    "после оплаты и сложные вопросы до оплаты — администратору; вопрос о доплате в большем числе фаз.")
json.dump(s, open(dst, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("written", dst, "-", len(s["states"]), "states,", len(s["transitions"]), "transitions")
