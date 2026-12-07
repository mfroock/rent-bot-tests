"""Add guest wording that the chat tester found missing (27.11.2026). Only adds rules, never removes; safe to run twice.
Usage (from rent_workflow_studio): python tools/add_wording_v3.py schemes/zaselenie.json
A copy of the file before the change is saved as schemes/zaselenie_before_v3.json (only the first time).

Rules starting with re: are regular expressions on the message in small letters with ё written as е.
(?<!\\w) at the start means "the word starts here", so "отмен" does not match inside another word.
"""
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from workflow_builder.store import save_scheme  # noqa: E402  (checks the scheme before writing it)

W = r"(?<!\w)"
PAID = [
    # "скинул оплату", "отправила вам деньги", "перевели предоплату", "внесла оплату"
    W + r"(внес|внесла|внесли|отправил\w*|перевел\w*|скинул\w*|кинул\w*|перечислил\w*)(\s+\S+){0,2}\s+(оплат\w*|деньг\w*|денежк\w*|сумм\w*|предоплат\w*)",
    # "оплату внесла", "деньги ушли", "деньги отправил"
    W + r"(оплат\w*|деньг\w*|денежк\w*|сумм\w*|предоплат\w*)(\s+\S+){0,2}\s+(внес|внесла|внесли|отправил\w*|перевел\w*|скинул\w*|перечислил\w*|ушл[иа]|ушел|пришл[иа]|поступил\w*)",
    "оплатила только что", "оплатил только что", "все оплатил", "все оплатила", "оплачиваю",
]
CANCEL = [W + r"(отмен(ите|ить|яю|яем|им|ю|а)\w*|передумал\w*|отказыва\w*|откажусь|откажемся)",
          "не приедем", "не приеду", "не поедем", "планы поменялись", "планы изменились"]
ON_SITE = [W + r"(подъехал\w*|приехал\w*|добрал\w*|подошл[иа]|подошел)", "уже тут", "уже здесь", "уже на месте",
           "мы на месте", "у дома", "у входа", "возле дома", "возле подъезда", "стою у", "внизу"]
BOOKED = [W + r"(сделал\w*|оформил\w*)\s+(бронь|бронирование)", "бронь оформлена", "бронирование оформлено",
          "хотим снять", "хотим забронировать", "хочу снять квартиру", "забронировано"]
QUESTION = ["можно уточнить", "хочу уточнить", "хотела уточнить", "хотел уточнить", "хотим уточнить",
            "можно спросить", "хотела спросить", "хотел спросить", "пара вопросов", "несколько вопросов", "вопросик",
            r"re:^(подскажите|скажите|уточните)([ ,]+пожалуйста)?[ ,.!?]*$"]
# a question about cancelling ("можно ли отменить бесплатно?") is a question, not a cancellation: longer match wins
CANCEL_QUESTION = [W + r"(можно|могу|получится|реально)( ли)?( \S+){0,2} (отмен\w*|вернуть)",
                   W + r"(как|когда|до скольки|до какого)( \S+){0,2} (отмен\w*)"]
NO = [r"re:^нет[ ,.!]*(спасибо)?[ .!)]*$", "нет спасибо", "больше вопросов нет", "вопросов больше нет",
      "пока все ясно", "пока все понятно", "все понятно спасибо"]
MORE = ["еще кое-что", "кое-что еще", "еще вопросик", "да еще", "ага", "еще спрошу", "есть еще вопрос"]
BASIC = [W + r"этаж\w*", "интернет", "wi fi", "вай фай", "пароль от интернета", "куда парковаться", "где парковка"]
BROKEN = [W + r"\w+ (не работает|не работают|не включается|сломал\w*)", "сломался", "сломалась", "не включается"]
ARRIVAL = [
    "к ночи", "к вечеру", "к утру", "к полудню", "после обеда", "до обеда", "ближе к вечеру", "ближе к ночи",
    W + r"(после|около|до|к|часов в|часа в|в)\s+(\d{1,2}|часу|одного|двух|трех|четырех|пяти|шести|семи|восьми|девяти|десяти|одиннадцати|двенадцати|полуночи|полудня)",
    W + r"(\d{1,2}|час\w*|одного|двух|трех|четырех|пяти|шести|семи|восьми|девяти|десяти|одиннадцати|двенадцати)\s+(утра|дня|вечера|ночи)",
]
PASSPORT = [W + r"паспорт\w*"]
CLAIM = [W + r"(жалоб\w*|претензи\w*)", "верните", "вернуть деньги"]
DEBT = ["остаток", "внести остаток", W + r"сколько\s+(\S+\s+){0,2}(доплат\w*|внест\w*|платить|должн\w*|должен)"]

ADD = {
    "immediate_payment": PAID, "asked_and_paid": PAID, "late_payment": PAID, "no_questions_after_payment": PAID,
    "payment_reported": PAID, "prepay_receipt_sent": PAID,
    "guest_declined": CANCEL,
    "guest_on_site": ON_SITE,
    "booking_ready": BOOKED,
    "guest_has_questions": QUESTION + CANCEL_QUESTION, "has_questions": QUESTION,
    "no_questions": NO, "no_more_questions": NO,
    "yes_more": MORE,
    "basic": BASIC, "basic_question_while_waiting": BASIC,
    "non_basic": BROKEN, "non_basic_question_while_waiting": BROKEN,
    "arrival_time_received": ARRIVAL,
    "only_passport_sent": PASSPORT,
    "claims_filed": CLAIM,
    "debt_question": DEBT,
}


def rule(r: str) -> str:
    return r if r.startswith("re:") or not r.startswith(W) else "re:" + r


def main(path: str) -> None:
    p = Path(path)
    backup = p.with_name(p.stem + "_before_v3.json")
    if not backup.exists():
        shutil.copyfile(p, backup)
    s = json.loads(p.read_text(encoding="utf-8"))
    events = {e["id"]: e for e in s["events"]}
    added = 0
    for eid, rules in ADD.items():
        if eid not in events:
            print(f"skip: no event '{eid}'")
            continue
        have = events[eid].setdefault("match", [])
        for r in map(rule, rules):
            if r not in have:
                have.append(r)
                added += 1
    save_scheme(s, p)
    print(f"{added} rule(s) added to {p} (copy before the change: {backup})")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "schemes/zaselenie.json")
