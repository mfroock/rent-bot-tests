"""Build VERSION 7 «500 гостей и ловушки» from version 6. Every change is listed below; the source is not changed.
Usage (from rent_workflow_studio):
    python tools/build_scheme_v7.py schemes/zaselenie_v6.json schemes/zaselenie.json

Checked with tools/test500.py (500 complete guest chats, 200 of them with traps) and the old test sets.
  7.1 Cancel: "не передумали", "всё в силе", "хотели отменить, но решили остаться", "рейс / встречу / электричку
      отменили", "друг отменил свою бронь" are NOT a cancellation. "Отказываюсь присылать паспорт" is a refusal to send
      the passport, not a cancellation of the booking.
  7.2 Payment: "оплатил бы, но...", "думал что оплатил, а деньги вернулись", "перевод завис", "деньги не ушли" are NOT
      a payment. "Оплата сделана", "платёж выполнен" are.
  7.3 Arrival time: a number of nights, people, beds, minutes, floors, a house number ("на 2 ночи", "2 кровати",
      "10 минут", "дом 12, корпус 3") is not an arrival time. "Можно заехать в 11?" is a request for the owner.
  7.4 On site: "буду у подъезда минут через 20", "будем на месте через час", "на месте работы" are not "on site".
  7.5 Booking: "ещё не забронировал", "можно забронировать ещё и на ...?" are not "booking ready".
  7.6 Receipt / passport: a question about the receipt ("а чек обязательно?", "чек не сохранился") is not a receipt;
      a photo whose caption says it is something else (view, map, entrance) is not a passport or a receipt;
      "паспорт забыл, есть права" is not a passport.
  7.7 "Нет, не всё понятно" is not "no questions".
  7.10 Found by the separate check set: "закинул деньги", "часов в пять дня", "забронировались", "какой номер
      квартиры", "не можем открыть дверь", a hamster / parrot (owner), "сколько доплачивать".
  7.9 Engine (workflow_builder/chat.py): a typo in a word that starts like a shorter rule word is corrected again
      ("отказзаться" -> "отказаться").
  7.8 More wording: "хотел бы спросить", "вопросы есть", "можно кое-что уточнить"; simple questions about the kettle,
      the entrance, parking the car, the barrier, the boiler; owner requests "оставить багаж / вещи", "ещё одного
      гостя"; "отменить бесплатно можно?" is a question about the cancellation terms (not for the owner);
      "сколько ещё перевести?", "сумма остатка" is the debt question; "за 3000 вместо 3500" is bargaining;
      "батареи не греют", "код не подходит", "холодно" are problems in the flat.
"""
import json
import sys

src, dst = sys.argv[1], sys.argv[2]
s = json.load(open(src, encoding="utf-8"))
E = {x["id"]: x for x in s["events"]}


def add(eid, *rules):
    E[eid]["match"] = E[eid]["match"] + list(rules)


def exclude(eids, *rules):
    for eid in eids:
        E[eid].setdefault("exclude", []).extend(rules)


PAY = ["immediate_payment", "asked_and_paid", "no_questions_after_payment", "payment_reported", "late_payment",
       "prepay_receipt_sent"]
RECEIPT = ["only_receipt_sent", "both_sent", "prepay_receipt_sent", "payment_reported"]
PASSPORT = ["passport_sent", "only_passport_sent", "both_sent"]
ANY_PHOTO = PASSPORT + ["only_receipt_sent", "prepay_receipt_sent", "payment_reported", "unlabeled_photo"]
QUESTIONS = ["guest_has_questions", "has_questions"]
SIMPLE = ["basic", "basic_question_while_waiting"]
OWNER = ["non_basic", "non_basic_question_while_waiting"]

# ---------- 7.1 cancel ----------
exclude(["guest_declined"],
        r"re:(?<!\w)не\s+(передумал\w*|отменя\w*|отказыва\w*)",
        r"re:(?<!\w)(в силе|остаемся|остаёмся|все равно приедем|все равно едем|все равно приеду)",
        r"re:(?<!\w)(хотел\w*|думал\w*|собирал\w*)\s+(было\s+)?(\S+\s+)?(отмен|отказ)\w*,?\s+(но|однако|а потом)",
        # something else was cancelled: a flight, a train, a meeting ...
        r"re:(?<!\w)(рейс\w*|поезд\w*|электричк\w*|самолет\w*|вылет\w*|встреч\w*|концерт\w*|совещани\w*|"
        r"заняти\w*|пар[ыау]|урок\w*|работ[ауы]|экскурси\w*|автобус\w*)\s+(\S+\s+)?отмен\w*",
        r"re:(?<!\w)отмен\w*\s+(\S+\s+)?(рейс\w*|поезд\w*|электричк\w*|самолет\w*|вылет\w*|встреч\w*|концерт\w*|"
        r"совещани\w*|заняти\w*|пар[ыау]|урок\w*|работ[ауы]|экскурси\w*|автобус\w*)",
        r"re:(?<!\w)(друг|подруг|знаком|сосед|коллег|брат|сестр|муж|жена)\w*\s+(\S+\s+){0,2}отмен\w*\s+(\S+\s+)?"
        r"(сво|в другом)",
        r"re:(?<!\w)в\s+другом\s+(месте|отеле|хостеле|квартир\w*)",
        # "отказываюсь присылать паспорт" is the passport step, not a cancellation
        r"re:(?<!\w)(отказыва\w*|откаж\w*)\s+(\S+\s+)?(присыл|присла|отправ|скид|скину|дава|дать|показ)\w*",
        r"re:(?<!\w)(отказ\w*|откаж\w*)[^.!?]{0,30}паспорт|паспорт\w*[^.!?]{0,30}(отказ\w*|откаж\w*)")
add("passport_not_sent",
    r"re:(?<!\w)(отказыва\w*|откаж\w*)\s+(\S+\s+)?(присыл|присла|отправ|скид|скину|дава|дать|показ)\w*",
    r"re:(?<!\w)паспорт\w*\s+(\S+\s+)?(отправлять|присылать|скидывать|давать|показывать)\s+не\s+(стану|буду|хочу)",
    r"re:(?<!\w)паспорт\w*\s+(\S+\s+)?не\s+(дам|пришлю|отправлю|скину|покажу)")
exclude(["passport_not_sent"],
        r"re:(?<!\w)(позже|попозже|потом|вечером|завтра|сейчас (сделаю|пришлю|скину)|не вопрос|без проблем)(?!\w)")

# ---------- 7.2 payment ----------
NOT_PAID = [r"re:(?<!\w)(оплатил\w*|перевел\w*|заплатил\w*|скинул\w*|отправил\w*)\s+бы(?!\w)",
            r"re:(?<!\w)думал\w*,?\s+(что\s+)?(\S+\s+)?(оплат|перев|заплат|скин)",
            r"re:(?<!\w)(вернул\w*|завис\w*|в обработке|на проверке у банка)",
            r"re:(?<!\w)(не|ни)\s+(\S+\s+){0,2}(ушл|ушел|дошл|дошел|пришл|поступ)"]
exclude(PAY, *NOT_PAID)
DONE = [r"re:(?<!\w)(оплат\w*|перевод|платеж|платёж)\s+(\S+\s+)?(сделан\w*|выполнен\w*|проведен\w*|готов)",
        r"re:(?<!\w)(сделал\w*|выполнил\w*|провел\w*)\s+(\S+\s+)?(оплат\w*|перевод|платеж|платёж)"]
for eid in ("immediate_payment", "payment_reported", "prepay_receipt_sent"):
    add(eid, *DONE)

# ---------- 7.3 arrival time ----------
UNITS = (r"(ноч|сут|дн|дня|дней|человек|чел(?!\w)|гост|взросл|дет|реб|кроват|комнат|этаж|корпус|подъезд|"
         r"кв(?!\w)|квартир|минут|мин(?!\w)|км|метр|руб|р(?!\w)|₽|тыс|звезд|раз(?!\w)|шт|кг|%|спальн)")
HOUR = r"(\d{1,2}[:.]\d{2}|(?<!\w)(в|к|около|после|часам|часов в|часа в)\s+\d{1,2}(?![\d,]|\s*" + UNITS + r")|" \
       r"(?<!\w)(в|к|около|после)\s+\d{1,2}\s*ночи|\d{1,2}\s*(час|утра|вечера|дня))"
exclude(["arrival_time_received"],
        # only counts / addresses, no hour
        rf"re:^(?!.*{HOUR}).*(\d+\s*{UNITS}|(дом|корпус|кв|квартира|этаж|подъезд|номер|код)\s*№?\s*\d)",
        # "можно заехать в 11?" is a request for the owner
        r"re:(?<!\w)можно\s+(\S+\s+)?(заехать|заселиться|въехать)\s+(\S+\s+)?(в|к|до|с)\s+\d{1,2}[^?]*\?")
for eid in OWNER:
    add(eid, r"re:(?<!\w)можно\s+(\S+\s+)?(заехать|заселиться|въехать)\s+(\S+\s+)?(в|к|до|с)\s+\d{1,2}[^?]*\?")

# ---------- 7.4 on site ----------
exclude(["guest_on_site"],
        r"re:(?<!\w)через\s+(\S+\s+)?(час\w*|полчас\w*|минут\w*|\d+|пару|пять|десять|двадцать|тридцать)",
        r"re:(?<!\w)(буду|будем)\s+(\S+\s+){0,3}(на месте|у подъезда|у дома|у двери|тут|там|возле)",
        r"re:(?<!\w)на месте\s+(работы|учебы|встречи)")

# ---------- 7.5 booking ----------
exclude(["booking_ready"], r"re:(?<!\w)(не|ни)\s+(\S+\s+){0,2}(заброн|брон|оформ)",
        r"re:(?<!\w)можно\s+(\S+\s+)?(забронир|брониров)\w*")

# ---------- 7.6 receipt / passport ----------
PAID_WORDS = r"(оплатил|оплачен|перевел|заплатил|скинул|отправил|внес|ушл|прошл|сделан)"
exclude(RECEIPT,
        # a question with no word of a payment done: "а чек обязательно?"
        rf"[no photo] re:^(?!.*{PAID_WORDS}).*\?",
        rf"[no photo] re:^(?!.*{PAID_WORDS}).*(?<!\w)чек\w*\s+(\S+\s+)?(не\s+)?(сохранил\w*|пропал\w*|потерял\w*|"
        r"удалил\w*|нет|не\s+дали|не\s+приш\w*)")
exclude(["only_receipt_sent", "both_sent"], r"[no photo] re:(?<!\w)(пришлю|скину|отправлю|кину)(?!\w)")
NOT_A_DOC = (r"re:^(?!.*(паспорт|чек|документ|оплат|скрин|квитанц|перевод|разворот|прописк|деньг))"
             r"(?=.*(вид\b|из окна|схем\w*|карт[ау](?!\w)|маршрут|подъезд\w*|(?<!\w)дом(?!\w)|двер\w*|ручк\w*|"
             r"сломан\w*|грязн\w*|пятн\w*|кровать|ванн\w*|кухн\w*|селфи|красив\w*|котик|собак\w*|окн\w*))")
exclude(ANY_PHOTO, NOT_A_DOC)
exclude(["only_passport_sent", "passport_sent"],
        r"[no photo] re:(?<!\w)(забыл\w*|оставил\w*|потерял\w*|нет с собой|не взял\w*|права|водительск\w*)")

# ---------- 7.7 no questions ----------
exclude(["no_questions", "no_more_questions", "no_questions_after_payment"],
        r"re:(?<!\w)(не\s+(все|всё|совсем|очень)\s+(понятн|ясн)\w*|непонятн\w*|неясн\w*)")

# ---------- 7.8 wording ----------
for eid in QUESTIONS:
    add(eid, r"re:(?<!\w)(хотел\w*|хочу|хотела бы|можно)\s+(бы\s+)?(\S+\s+)?(спросить|уточнить|узнать)",
        r"re:(?<!\w)вопрос\w*\s+(\S+\s+)?есть", r"re:(?<!\w)(кое[- ]что|пару моментов|один момент)\s+(уточнить|спросить)")
for eid in SIMPLE:
    add(eid, "чайник", "подъезд", "какой подъезд", "шлагбаум", "бойлер", "водонагреватель", "микроволновка",
        r"re:(?<!\w)(припарков|запарков|парков)\w*", r"re:(?<!\w)(чайник|бойлер|шлагбаум|водонагревател|микроволнов"
        r"|телевизор|плит[аыу]|холодильник|посудомо|сушилк|гладильн|тапочк|шампун|мыло)\w*")
    exclude([eid], r"re:(?<!\w)(не\s+(греют|топят|подходит|подходят|горит|горят|сливается|открыть)|холодно|"
                   r"код\w*\s+(\S+\s+)?не\s+(подход|работ|открыв))")
for eid in OWNER:
    add(eid, r"re:(?<!\w)(оставить|оставлю|оставим|хранить|забрать позже)\s+(\S+\s+)?(вещи|багаж|чемодан\w*|сумк\w*)",
        r"re:(?<!\w)(ещ[её]|одного|друга|подругу|человека|гостя|родственник\w*)\s+(\S+\s+)?(заселить|подселить|"
        r"гост\w*|челов\w*|переночевать|ночевать)",
        r"re:(?<!\w)(заселить|подселить)\s+(\S+\s+)?(ещ[её]|одного|друга|подругу|человека|гостя)",
        r"re:(?<!\w)(остался|остаться|осталась)\s+(\S+\s+)?ночевать")
    exclude([eid], r"re:(?<!\w)(отмен\w*\s+(\S+\s+)?(бесплатн\w*|без\s+штраф\w*)|бесплатн\w*\s+отмен\w*|"
                   r"услови\w*\s+отмен\w*)")
# "отменить" one typo away from "отметить" (celebrate): a word about cancelling is never an owner request
exclude(OWNER, r"re:(?<!\w)(отмен|отмeн)\w*")
add("cancel_terms_question", r"re:(?<!\w)отмен\w*\s+(\S+\s+)?(бесплатн\w*|без\s+штраф\w*)",
    r"re:(?<!\w)бесплатн\w*\s+(\S+\s+)?отмен\w*")
DEBT = [r"re:(?<!\w)сколько\s+(\S+\s+){0,2}(перевести|переводить|доплатить|заплатить|оплатить|осталось|должен|должна)",
        r"re:(?<!\w)сумм\w*\s+(\S+\s+)?(остат\w*|доплат\w*)", r"re:(?<!\w)остат\w*\s+(к\s+)?оплат\w*"]
add("debt_question", *DEBT)
exclude(["ask_based_question", "guest_has_questions", "has_questions"] + SIMPLE, *DEBT)
exclude(["ask_based_question"], r"re:(?<!\w)отмен\w*\s+(\S+\s+)?(бесплатн\w*|без\s+штраф\w*)",
        r"re:(?<!\w)бесплатн\w*\s+(\S+\s+)?отмен\w*", r"re:(?<!\w)вместо\s+\d+")
add("v6_discount", r"re:(?<!\w)за\s+\d+\s*(\S+\s+)?вместо\s+\d+", r"re:(?<!\w)вместо\s+\d+\s*(руб|р|₽)?\s*(\S+\s+)?за\s+\d+")
PROBLEM = [r"re:(?<!\w)\S+\s+не\s+(греют|греет|топят|подходит|подходят|горит|горят)",
           r"re:(?<!\w)код\w*\s+(\S+\s+){0,3}не\s+(подход|работ|открыв)\w*",
           r"re:(?<!\w)(холодно|очень холодно|замерзаем|дует из окна)"]
add("problem_reported", *PROBLEM)
# "не работает интернет" fits both the problem and the owner's question: in the flat it is a problem
exclude(OWNER, r"re:(?<!\w)не\s+(работает|работают)\s+(\S+\s+)?(интернет|wi-?fi|вайфай|свет|вода|душ|плита|"
               r"холодильник|телевизор|замок|кондиционер|отопление)")

# ---------- 7.10 gaps found by the separate check set (check_phrases.json) ----------
for eid in ("immediate_payment", "payment_reported", "prepay_receipt_sent"):
    add(eid, r"re:(?<!\w)(за|на|пере)кинул\w*\s+(\S+\s+)?(деньг\w*|оплат\w*|сумм\w*|предоплат\w*)")
NUM_WORDS = r"(один|два|три|четыре|пять|шесть|семь|восемь|девять|десять|одиннадцать|двенадцать)"
add("arrival_time_received", rf"re:(?<!\w)(в|к|около|часов в|часам к|часа в)\s+{NUM_WORDS}(?!\w)",
    rf"re:(?<!\w){NUM_WORDS}\s+(утра|дня|вечера|ночи)")
add("booking_ready", r"re:(?<!\w)(за)?брониров(ал|ались|алась|ался|али)(?!\w)")
for eid in SIMPLE:
    add(eid, "номер квартиры", r"re:(?<!\w)(номер|какая)\s+квартир\w*")
add("problem_reported", r"re:(?<!\w)не\s+(могу|можем|получается|получилось|выходит)\s+(\S+\s+)?(открыть|войти|зайти|попасть)")
PETS = r"re:(?<!\w)(хомяк\w*|попуга\w*|черепах\w*|кролик\w*|крыс\w*|шиншилл\w*|хорек\w*|хорьк\w*|птиц\w*|ящериц\w*)"
for eid in OWNER:
    add(eid, PETS)
for eid in QUESTIONS + ["ask_based_question"] + SIMPLE:
    exclude([eid], PETS)
add("debt_question", r"re:(?<!\w)доплач\w*", r"re:(?<!\w)какой\s+(у меня\s+)?остаток")
exclude(["ask_based_question"], r"re:(?<!\w)доплач\w*", r"re:(?<!\w)какой\s+(у меня\s+)?остаток")
exclude(["claims_filed"], r"re:(?<!\w)если\s+(\S+\s+)?отмен\w*")

s["name"] = "Заселение в апартаменты — версия 7 «500 гостей и ловушки»"
s["description"] = ("ВЕРСИЯ 7 (28.11.2026), на основе версии 6: проверено на 500 гостях, из них 200 с ловушками — "
                    "«не передумали», «ещё не оплатил», «на 2 ночи», «буду через 20 минут» больше не принимаются за шаг. "
                    + (s.get("description") or ""))
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from workflow_builder.store import save_scheme  # noqa: E402  (atomic: the inbox may read the file meanwhile)
save_scheme(s, dst)
print("written", dst, "-", len(s["states"]), "states,", len(s["transitions"]), "transitions")
