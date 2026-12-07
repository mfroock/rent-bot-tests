"""Build VERSION 6 «Гости не по сценарию» from version 5. Every change is listed below; the source is not changed.
Usage (from rent_workflow_studio):
    python tools/build_scheme_v6.py schemes/zaselenie_v5.json schemes/zaselenie.json

Checked with tools/offscript_test.py (guests who write about other things in every phase).
  6.1 Discount / bargaining ("а скидку можно?", "дешевле никак?"): in EVERY phase where the bot waits for the guest
      the bot politely says there are no discounts and stays in the phase. It never promises a discount.
  6.2 Pets, more guests, a party, a birthday: never answered by the bot as a "simple question" - they go to the owner.
  6.3 "Отметить" (celebrate) is no longer read as "отменить" (cancel) with a typo.
  6.4 Arrival time: "до вечера", "ночью", "утром" inside a QUESTION about the flat ("а вещи можно оставить до
      вечера?", "тихо ли ночью?") is not an arrival time. Messages with a number or "будем / приедем" still are.
  6.5 A story about the guest's day ("сломался телефон", "на работе ...") is not a problem in the apartment.
  6.7 More ways to say the steps (from a new practice set, not from the hidden set): "вроде всё, спасибо",
      "заявку отправил", "не смогу приехать", "заехать пораньше", "уже у дома", "[photo] паспорт и скрин оплаты".
  6.6 New wording: "в пол седьмого" is an arrival time; "сломалось", "течёт", "не включается" are problems.
"""
import json
import sys

src, dst = sys.argv[1], sys.argv[2]
s = json.load(open(src, encoding="utf-8"))
S = {x["id"]: x for x in s["states"]}
E = {x["id"]: x for x in s["events"]}
T = {x["id"]: x for x in s["transitions"]}

# ---------- 6.1 discount ----------
DISCOUNT = [r"re:(?<!\w)(скидк|скидоч|подешевл|дешевл)\w*",
            r"re:(?<!\w)(поторгу\w*|торгу(емся|ется|етесь)|торговаться|торг\s+(уместен|возможен|есть))(?!\w)",
            r"re:(?<!\w)(уступ|сбав|скин)\w*\s+(\w+\s+)?(цен|стоимост|сумм|немного|чуть|тысяч|рубл)\w*",
            r"re:(?<!\w)цен\w*.{0,30}(ниже|пониже|меньше|снизи\w*)",
            r"re:(?<!\w)(снизить|снизите)\s+(цен|стоимост|сумм|немного|чуть)\w*",
            "скидку", "скидка", "дешевле", "подешевле"]
s["events"].append({"id": "v6_discount", "name": "Гость просит скидку или торгуется", "source": "customer",
                    "description": "Скидок нет: бот вежливо отказывает и остаётся в этой фазе.", "match": DISCOUNT})
E["v6_discount"] = s["events"][-1]
NO_DISCOUNT = ("К сожалению, скидок мы не делаем: цена в объявлении окончательная. "
               "Если появятся другие вопросы — пишите, с радостью ответим.")
waiting = sorted({t["from"] for t in s["transitions"]
                  if (E.get(t["event"], {}).get("source") or "customer") == "customer"} - {"v6"})
for sid in waiting:
    if S[sid].get("terminal"):
        continue
    s["transitions"].append({"id": f"v6_discount_{sid}", "from": sid, "event": "v6_discount", "to": sid,
                             "actions": [], "say": NO_DISCOUNT})

# ---------- 6.2 owner-only requests are never "simple questions" ----------
OWNER_ONLY = (r"re:(?<!\w)(животн\w*|питом\w*|кошк\w*|кот|кота|коту|котом|котик\w*|кошеч\w*|собак\w*|собач\w*|"
              r"пес|пса|псом|щенк\w*|щенок|вечеринк\w*|тусить|тусовк\w*|тусим|праздн\w*|день рожд\w*|днюх\w*|"
              r"отметить|отметим|гостей\s+(звать|позвать|пригла\w*)|нас\s+будет|доп\w*\s+(гост|челов|мест)\w*|"
              r"(\d+|двое|трое|четверо|пятеро|шестеро|семеро|шест\w*|сем\w*|восем\w*|десят\w*)\s+человек\w*)(?!\w)")
for e in s["events"]:
    if e["id"] in ("guest_has_questions", "ask_based_question", "basic_question_while_waiting", "has_questions", "basic"):
        e.setdefault("exclude", []).extend([OWNER_ONLY] + DISCOUNT)
    if e["id"] in ("non_basic_question_while_waiting", "non_basic"):
        e["match"] = [r for r in e["match"] if r not in ("скидка", "скидку", "скидочку", "скидки")] + [OWNER_ONLY]
        e.setdefault("exclude", []).extend(DISCOUNT)     # a discount gets the refusal, not a tie with this step

# ---------- 6.3 celebrate is not cancel ----------
E["guest_declined"].setdefault("exclude", []).append(r"re:(?<!\w)отмет\w*")

# ---------- 6.4 arrival time inside a question ----------
NOT_ARRIVAL_IF = (r"будем|буду|приед|подъед|прибуд|заед|доед|прилет|поезд|самол|\d|(?<!\w)пол(?!\w)|ближе|"
                  r"час|один|два|две|три|четыр|пят|шест|седьм|восьм|девят|десят|одиннадц|двенадц")
E["arrival_time_received"].setdefault("exclude", []).append(
    # a question about something else that only mentions a part of the day: at least 4 words, no arrival words
    rf"re:^(?!.*({NOT_ARRIVAL_IF}))(?=(\S+\s+){{3}}\S).*(\?|можно|(?<!\w)ли(?!\w)|как\s+(там|здесь|тут)|интересно|подскаж)")

# ---------- 6.5 a story is not a problem in the flat ----------
E["problem_reported"].setdefault("exclude", []).append(
    r"re:^(?!.*(квартир|ванн|кухн|душ|свет|вод|туалет|унитаз|плит|кондиц|холодильн|кран|замок|двер|телевиз|wi-?fi|"
    r"вайфа|интернет|розетк|отоплен|батаре|стирал|чайник|кровать|диван)).*"
    r"(мой\s+телефон|у меня\s+(\w+\s+)?(телефон|ноутбук|машин)|на работе|машин[аы]\s+сломал)")

# ---------- 6.6 wording that was missing ----------
E["arrival_time_received"]["match"].append(
    r"re:(?<!\w)пол\s*(перв|втор|трет|четв|пят|шест|седьм|восьм|девят|десят|одиннадц|двенадц)\w*")
E["problem_reported"]["match"] += ["сломалось", "сломались", "сломано", "не включается", "течет", "протекает"]

# ---------- 6.7 more ways guests say the steps (new practice set steps_dev2.json, NOT the hidden set) ----------
def add(eid, *rules):
    if eid in E:
        E[eid]["match"] = E[eid]["match"] + list(rules)


ALL_DONE = [r"re:(?<!\w)(все|вроде все|ну все|ну вот и все|ладно,? все|норм,? на этом все|на этом все|это все)"
            r"[ ,.!)]*(у меня)?[ ,.!)]*(спс|спасибо|благодарю|спасибо (вам|большое|за ответы))?[ ,.!)]*$",
            r"re:(спс|спасибо|благодарю)\w*[ ,.!]*(вам)?[ ,.!]*(на этом )?(все|всё)( у меня)?[ ,.!)]*$",
            r"re:(больше|еще)\s+(вопросов\s+)?(не\s+(имею|спрошу)|нету?)",
            r"re:вопрос\w*\s+(больше\s+)?(ноль|никаких|не имею|нету|не будет)",
            r"re:(?<!\w)(ни одного вопроса|без вопросов|спрашивать не буду|спасибо за ответы)",
            "that's all", "thats all", "no more questions"]
for eid in ("no_questions", "no_more_questions", "no_questions_after_payment"):
    add(eid, *ALL_DONE)
    # the guest changes their mind inside the message: "...хотя стоп, один есть", "ладно, нет, спрошу про парковку"
    E[eid].setdefault("exclude", []).extend(
        ["[question]", r"re:(?<!\w)(стоп|хотя|один есть|есть один|можно (еще|ещё)|но можно|ладно,? нет)(?!\w)",
         r"re:(?<!не )(?<!\w)спрошу"])
add("guest_has_questions",
    r"re:(?<!\w)(у меня|есть)\s+(тут\s+)?(\w+\s+)?вопрос\w*", r"re:(?<!\w)вопрос\s+такой",
    r"re:(?<!\w)(хочу|хотел\w*|мне бы|нужно)\s+(у|у)?точнить", r"re:интересует\s+(один\s+)?момент",
    r"re:(?<!\w)(щас|сейчас)\s+спрошу", r"re:можно\s+(задать\s+)?(вопрос|спросить|уточнить)")
add("guest_declined",
    r"re:(?<!\w)не\s+(смогу|сможем|получится)\s+(\w+\s+)?(приехать|заселиться|заехать|приехать)",
    r"re:(?<!\w)(не\s+будем|не\s+буду)\s+(заезжать|заселяться|приезжать)",
    r"re:(?<!\w)(отказ\s+от\s+брон\w*|придется\s+отказаться|отказаться\s+от\s+брон\w*|отменяйте|отменяй)")
add("booking_ready",
    r"re:(?<!\w)(заявк\w*|запрос\w*)\s+(на\s+(брон\w*)\s+)?(отправ\w*|ушл\w*|ушел|кинул\w*|поставил\w*)",
    r"re:(?<!\w)(отправил\w*|кинул\w*|поставил\w*|оформил\w*)\s+(\w+\s+)?(заявк\w*|запрос\w*|брон\w*)",
    r"re:(?<!\w)(бронь|заявку)\s+(\w+\s+)?(поставил\w*|оформил\w*|сделал\w*)",
    r"re:(?<!\w)(оформил\w*|записал\w*)\s+(на\s+)?(квартир\w*|выходные|\d+\s+(дн|ноч|сут)\w*|эти числа)",
    r"re:^(кароче|короче|ну)?[ ,]*(оформил\w*|забронировал\w*|бронирую)")
add("immediate_payment",
    r"re:(?<!\w)(уже\s+)?(заплатил\w*|оплатил\w*)\s+(\w+\s+){0,2}(на\s+)?(авито|avito)",
    r"re:(?<!\w)(сразу|тут же)\s+(\w+\s+)?(оплатил\w*|заплатил\w*)(\s+\S+){0,3}",
    r"re:(?<!\w)предоплат\w*\s+(кинул\w*|скинул\w*|внес\w*|отправил\w*)")
for eid in ("non_basic", "non_basic_question_while_waiting"):
    add(eid,
        r"re:(?<!\w)(заехать|заселиться|приехать|выехать|выезд|уехать)\w*\s+(\w+\s+){0,2}(пораньше|раньше|позже|попозже|"
        r"на вечер|до \d+)",
        r"re:(?<!\w)(ранн\w*|поздн\w*)\s+(заезд|заселени|выезд)\w*", r"re:(early|late)\s+check",
        r"re:(?<!\w)(остаться|продлить|продлим|продлеваем)\s+(\w+\s+){0,2}(сутки|ночь|день|дня|дней|ещ)\w*",
        r"re:(?<!\w)(верните|вернуть|возврат\w*)\s+(\w+\s+)?(деньг|залог|предоплат|оплат|сумм)\w*",
        r"re:(?<!\w)(справк\w*|документ\w*|подтверждени\w*)\s+(\w+\s+){0,2}(о\s+)?(проживани|бухгалтер|отчет|работ)\w*",
        r"re:регистрац\w*\s+по\s+месту")
add("arrival_time_received", r"re:(?<!\w)в\s+(обед|первой половине дня|второй половине дня)",
    r"re:(?<!\w)(во|в)\s+(первой|второй)\s+половин\w*")
add("guest_on_site",
    r"re:(?<!\w)(уже\s+)?(у|под|возле|около)\s+(вашего\s+)?(дома|домом|подъезда|подъездом)(?!\s+через)",
    r"re:(?<!\w)(дошли|дошел|дошла|добрались|добрался)\s+(\w+\s+)?(до\s+)?(дома|подъезда|адреса|квартиры)")
# "не дошли до квартиры" is not "on site"
E["guest_on_site"].setdefault("exclude", []).append(r"re:(?<!\w)(не|ни)\s+(\S+\s+){0,2}(дош|дойд|добра)")
add("both_sent",
    r"re:(?<!\w)(паспорт\w*|документ\w*)\W+(\w+\W+){0,2}(чек\w*|оплат\w*|квитанц\w*|скрин\w*|платеж\w*|платёж\w*)",
    r"re:(?<!\w)(скинул\w*|отправил\w*|вот)\s+оба")

s["name"] = "Заселение в апартаменты — версия 6 «Гости не по сценарию»"
s["description"] = ("ВЕРСИЯ 6 (28.11.2026), на основе версии 5 «Авито»: скидок нет — вежливый отказ в любой фазе; "
                    "животные, лишние гости, праздники — к владельцу; вопросы не по сценарию не принимаются за шаги. "
                    + (s.get("description") or ""))
s["ai_instructions"] = (s.get("ai_instructions") or "").rstrip() + (
    "\nСкидок нет никогда: не обещай и не обсуждай скидку, вежливо скажи, что цена окончательная. "
    "Тон: вежливо, спокойно и коротко, без лишних эмоций. Если гость пишет не по теме, ответь коротко и верни "
    "разговор к тому, чего сейчас ждёт сценарий.")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from workflow_builder.store import save_scheme  # noqa: E402  (atomic: the inbox may read the file meanwhile)
save_scheme(s, dst)
print("written", dst, "-", len(s["states"]), "states,", len(s["transitions"]), "transitions,",
      len([t for t in s["transitions"] if t["event"] == "v6_discount"]), "discount arrows")
