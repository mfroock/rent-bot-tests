"""Build VERSION 12 «Правила владельца (анкета 06.12.2026)» from version 11. The source is not changed.
Usage (from rent_workflow_studio):
    python tools/build_scheme_v12.py schemes/zaselenie_v11.json schemes/zaselenie_v12.json
    python tools/build_scheme_v12.py schemes/zaselenie_v11.json schemes/zaselenie.json      (the scheme the bot uses)

Changes (no state / transition / routing changes):
  12.1 ai_instructions: the owner rules (docs/owner_rules_v12.txt) are added; old lines that contradict them are rewritten.
  12.2 guest texts: no emoji, no greeting except the very first one, check-out 11:00.
  12.3 passport request (2+ nights and 1 night): one line {address_line} (address, intercom, floor, flat built by the inbox from non-empty parts);
       the key box code comes after the passport check (1 night: after passport and payment).
       New live text variable: address_line.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workflow_builder.store import save_scheme  # noqa: E402

src, dst = sys.argv[1], sys.argv[2]
s = json.load(open(src, encoding="utf-8"))
S = {x["id"]: x for x in s["states"]}
assert "v11_wait_onsite" in S and "address_line" not in {v["id"] for v in s["variables"]}, "the source must be version 11"

# ---------- 12.3 live variables ----------
s["variables"].append({"id": "address_line", "name": "Строка с адресом", "type": "text", "default": "",
                       "description": "Адрес, код домофона, этаж и квартира одной строкой из непустых частей "
                                      "(например «Адрес: ул. Тверская, 1, код домофона K1234, этаж 5, квартира 17.»). "
                                      "Собирает гостевой inbox; пустые части пропускаются."})

ADDR = "{address_line}"
P2 = ADDR + " Код от ключницы пришлём после проверки паспорта."
P1 = ADDR + " Код от ключницы пришлём после проверки паспорта и оплаты."
for sid, line in (("waiting_for_passprot", P2), ("new_state_5", P1)):
    assert ADDR not in S[sid]["say"]
    S[sid]["say"] = S[sid]["say"].rstrip() + "\n" + line

# ---------- 12.2 guest texts ----------
EMOJI = re.compile("[☀-➿⬀-⯿\U0001F000-\U0001FFFF️‍]")
GREET = re.compile(r"^\s*(Здравствуйте|Добрый (день|вечер)|Доброе утро|Привет)\b[!,.]?\s*", re.I)
CHECKOUT = re.compile(r"((выезд|выселени\w*|освободить|check-?out)[^.!?\n]{0,30}?)\b12[:.]00", re.I)
FIRST = {"t1", "v5_t1_off", "v5_t1_unknown"}   # the very first greeting message


def clean(text, keep_greeting):
    text = EMOJI.sub("", text)
    if not keep_greeting:
        text = GREET.sub("", text)
        text = text[:1].upper() + text[1:]
    return CHECKOUT.sub(lambda m: m.group(1) + "11:00", text)


for st in s["states"]:
    if isinstance(st.get("say"), str):
        st["say"] = clean(st["say"], False)
for t in s["transitions"]:
    if isinstance(t.get("say"), str):
        t["say"] = clean(t["say"], t["id"] in FIRST)
s["fallback_message"] = clean(s["fallback_message"], False)

# ---------- 12.1 the AI's instructions ----------
rules = (ROOT.parents[0] / "docs" / "owner_rules_v12.txt").read_text(encoding="utf-8").strip()
ai = s["ai_instructions"]


def swap(old, new):
    global ai
    assert old in ai, "the AI instruction text changed: update build_scheme_v12.py: " + old[:50]
    ai = ai.replace(old, new)


swap("не отправляй инструкцию по заселению, коды и адрес раньше, чем это разрешает сценарий",
     "не отправляй инструкцию по заселению и коды раньше, чем это разрешает сценарий (адрес, домофон, этаж и номер квартиры можно сообщить сразу)")
swap("Простые вопросы (парковка, Wi-Fi, адрес, полотенца, время заезда) отвечай сам коротко; сложные (скидки, возвраты, ранний заезд, продление, животные, жалобы) передавай администратору.",
     "Простые вопросы (парковка, Wi-Fi, адрес, полотенца, время заезда и выезда) отвечай сам коротко; сложные (возвраты, продление, жалобы, всё, чего нет в правилах) передавай администратору. Ранний заезд возможен, если квартира свободна, но подтверждает администратор.")
swap("Бесплатная отмена: смотри данные брони (правила отмены Авито, тариф и условия с сайта бронирования). Гость не выбирает, есть ли у него бесплатная отмена. Не обещай бесплатную отмену и возврат денег, если по данным брони её нет или условия неизвестны — тогда скажи, что условия проверит администратор.",
     "Условия отмены гостю не рассказывай и не обещай возврат денег: вопросы об отмене передай администратору.")
swap("Залог (если он есть): сумма и условия возврата — в договоре; не придумывай сумму, позови администратора. Предоплата",
     "Залог: {deposit}. Предоплата")
swap(" Тон: вежливо, спокойно и коротко, без лишних эмоций.", "")
s["ai_instructions"] = ai.rstrip() + "\n\n" + rules + "\n"

s["name"] = "Заселение в апартаменты — версия 12 «Правила владельца»"
save_scheme(s, dst)
print(f"saved {dst}: {len(s['states'])} states, {len(s['transitions'])} transitions")
