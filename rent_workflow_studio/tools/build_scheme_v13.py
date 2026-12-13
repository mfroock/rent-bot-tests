"""Build VERSION 13 «Коды только на месте» from version 12 (with stages). The source is not changed.
Usage (from rent_workflow_studio):
    python tools/build_scheme_v13.py schemes/zaselenie.json schemes/zaselenie_v13.json

Changes:
  13.1 routing: a 1-night booking also waits for «я на месте» (v12 sent the codes right after the passport and receipt).
       Now every way into an instruction with {codes} needs the fact arrival_confirmed.
  13.2 live data checkin, wifi, codes get "private_until": "arrival_confirmed": the AI is not told them earlier.
  13.3 guest texts and the AI's instructions no longer promise the code before the guest is on site.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workflow_builder.store import save_scheme  # noqa: E402

src, dst = sys.argv[1], sys.argv[2]
s = json.load(open(src, encoding="utf-8"))
S = {x["id"]: x for x in s["states"]}
T = {x["id"]: x for x in s["transitions"]}
assert "версия 12" in s["name"], "the source must be version 12"

# ---------- 13.1 routing ----------
gate = T["v9_gate_stay_one_night"]
assert gate["to"] == "new_state_17"
gate["to"] = "v11_wait_onsite_paid"
for tid in ("v11_onsite", "v11_paid_onsite"):
    T[tid]["set_facts"]["arrival_not_confirmed"] = False
S["v9_gate"]["description"] = "v13: коды — только когда гость написал «я на месте», при любом числе суток."

# ---------- 13.2 private live data ----------
for v in s["variables"]:
    if v["id"] in ("checkin", "wifi", "codes"):
        v["private_until"] = "arrival_confirmed"

# ---------- 13.3 texts ----------
SAY = {
    "intsruction_without_details": "Отправляем общую инструкцию по заселению. Код от двери пришлём, когда вы будете на месте; "
                                   "паспорт проверим заранее.",
    "quest_is_waiting": "Спасибо! Чтобы сразу прислать вам код от двери, когда вы будете на месте, нам заранее нужен паспорт.",
    "waiting_for_passprot": "Пришлите, пожалуйста, фото паспорта — по закону мы обязаны зарегистрировать гостя.\n"
                            "{address_line} Код от ключницы пришлём, когда проверим паспорт и вы будете на месте.",
    "new_state_5": "Бронь на 1 сутки: пришлите, пожалуйста, фото паспорта (по закону мы обязаны зарегистрировать гостя) и "
                   "чек об оплате остатка стоимости (не предоплаты на Авито).\n"
                   "{address_line} Код от ключницы пришлём, когда проверим паспорт и оплату и вы будете на месте.",
}
for sid, text in SAY.items():
    assert "код" in S[sid]["say"].lower(), sid
    S[sid]["say"] = text


def swap(old, new):
    assert s["ai_instructions"].count(old) == 1, "the AI instruction text changed: " + old[:60]
    s["ai_instructions"] = s["ai_instructions"].replace(old, new)


swap("Код от двери: при брони на 2 суток и больше — полная инструкция",
     "Код от двери — при любом числе суток только когда гость на месте. При брони на 2 суток и больше — полная инструкция")
swap("При брони на 1 сутки — после паспорта и чека об оплате.",
     "При брони на 1 сутки — сначала паспорт и чек об оплате, потом гость пишет, что он на месте, и только тогда коды.")
swap("Код от ключницы — только после проверки паспорта (бронь на 1 ночь — после паспорта и оплаты).",
     "Код от ключницы, инструкция и пароль Wi-Fi — только после проверки паспорта И когда гость написал, что он на месте "
     "(бронь на 1 ночь — ещё и после оплаты).")

s["name"] = "Заселение в апартаменты — версия 13 «Коды только на месте»"
s["description"] = ("ВЕРСИЯ 13 (13.12.2026), на основе версии 12: коды, инструкция и Wi-Fi — только когда гость написал "
                    "«я на месте», при любом числе суток. ") + s["description"]
save_scheme(s, dst)
print(f"saved {dst}: {len(s['states'])} states, {len(s['transitions'])} transitions")
