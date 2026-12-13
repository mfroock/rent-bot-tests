"""QWEN CHATS WITH ITSELF: Qwen plays the guest, the bot (its scheme + Qwen) answers. All chats go into ONE file.

    python qwen_chat.py                     one chat for every guest in qwen_guests.txt
    python qwen_chat.py --chats 30          30 chats: the list of guests is repeated, Qwen words them differently
    python qwen_chat.py --guest Анна        only this guest (a part of the name)
    python qwen_chat.py --messages 20       at most 20 guest messages in a chat (default 14)
    python qwen_chat.py --mode check        Qwen also checks every answer of the scheme (slower; default: help)
    python qwen_chat.py --guests my.txt     another list of guests
    python qwen_chat.py -o chats.txt        another file (default: qwen_chats/qwen_chats_<date>.txt)

The guests (name, nights, debt, character) are in qwen_guests.txt: edit it in Notepad to give Qwen other inputs.
It runs the REAL bot engine on a copy of the scheme with an invented apartment and codes: nothing is sent to Avito or
anyone, your chats are not touched and the app need not run. The test plays the owner: the right document is approved,
a wrong one is declined. The file is saved after every chat, so Ctrl+C keeps what is done.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import stage_test as st                      # the inbox engine in a temporary folder (Lab)
from workflow_builder.generator import strip_think
from workflow_builder.llm import ChatClient, LLMConfig, LLMError

ROOT = Path(__file__).resolve().parent
GUESTS = ROOT / "qwen_guests.txt"
OUT = ROOT / "qwen_chats"
CODE = "7391"                                # only in this test: easy to find in an answer
APARTMENT = {"address_line": "Адрес: Тестовая улица, 1, домофон 12В, этаж 3, кв. 7.",
             "avito_prepaid": 1, "free_cancel": 0,
             "checkin": "Ключница висит слева от двери квартиры. Наберите код и возьмите ключ.",
             "codes": f"ключница {CODE}", "wifi": "сеть Test-Flat, пароль guest2026"}
FILES = {"ПАСПОРТ": "паспорт.pdf", "ЧЕК": "чек.pdf", "ДРУГОЕ ФОТО": "другое фото.pdf"}
MARK = re.compile(r"\[\s*(ПАСПОРТ|ЧЕК|ДРУГОЕ ФОТО|КОНЕЦ)\s*\]", re.I)
SYSTEM = """Ты играешь роль гостя, который снял квартиру посуточно и переписывается с хозяином в чате Авито.
Ты НЕ помощник и НЕ хозяин: ты только гость. Собеседник — бот хозяина.

Твоя роль: {about}
Тебя зовут {name}. Бронь на {nights} сут., заезд сегодня. Осталось доплатить: {debt} руб.
Ты только что забронировал квартиру и уже внёс предоплату на Авито. Начни разговор с того, что забронировал; о предоплате
скажи, когда зайдёт речь об оплате или когда вопросов по брони нет.

Как писать:
- Одно короткое сообщение за раз, как обычный человек в мессенджере. Только текст сообщения, без пояснений и кавычек.
- Говори на языке своей роли (если не сказано иначе — по-русски). Не повторяй слова бота и свои прошлые сообщения.
- Отвечай на то, что бот написал сейчас, и веди себя по своей роли.
- Чтобы отправить документ, добавь в сообщение метку: [ПАСПОРТ] — фото паспорта, [ЧЕК] — чек об оплате остатка,
  [ДРУГОЕ ФОТО] — любое другое фото. Без метки ничего не отправляется.
- Сначала ты ещё в дороге. Через несколько сообщений ты приезжаешь: напиши об этом своими словами.
- Когда ты заселился и вопросов больше нет (или окончательно решил не приезжать), попрощайся и добавь метку [КОНЕЦ]."""


def load_guests(path: Path) -> list[dict]:
    guests = []
    for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|", 3)]
        try:
            name, nights, debt, about = parts[0], int(parts[1]), int(parts[2]), parts[3]
        except (IndexError, ValueError):
            raise ValueError(f"{path.name}, line {n}: write it as  Имя | сутки | доплата | какой это гость") from None
        if not name or not about or not 1 <= nights <= 365 or debt < 0:
            raise ValueError(f"{path.name}, line {n}: a name, 1-365 nights, a debt from 0 and a description are needed")
        guests.append({"name": name, "nights": nights, "debt": debt, "about": about})
    if not guests:
        raise ValueError(f"{path.name}: no guests in the file")
    return guests


class Guest:
    """Qwen in the guest's role: the bot's messages are "user" for it, its own are "assistant"."""

    def __init__(self, client, who: dict):
        self.client, self.talk = client, []
        self.system = {"role": "system", "content": SYSTEM.format(**who)}

    def write(self, bot: list[str]) -> tuple[str, str | None, bool]:
        """(text, document or None, the guest is done) after the bot's new messages."""
        heard = "\n".join(bot) if bot else ("(бот ничего не ответил)" if self.talk else "(начни разговор первым)")
        self.talk.append({"role": "user", "content": heard})
        raw = ""
        for _ in range(2):                                     # an empty answer: once more
            raw = strip_think(self.client.complete([self.system, *self.talk[-24:]])).strip()
            if raw:
                break
        marks = [m.upper() for m in MARK.findall(raw)]
        text = re.sub(r"^\s*Гость\s*:\s*", "", MARK.sub("", raw)).strip().strip('"«»').strip()[:1000]
        self.talk.append({"role": "assistant", "content": raw or "..."})
        doc = next((m for m in marks if m in FILES), None)
        return text or ("" if doc else "..."), doc, "КОНЕЦ" in marks


def make_lab(scheme: str, base: Path, client, mode: str) -> st.Lab:
    lab = st.Lab(scheme, base)
    change = {"ai_mode": mode}
    try:                                                       # the owner's own rules, so the bot answers as in real life
        real = json.loads((ROOT / "operator_chat" / "config.json").read_text(encoding="utf-8"))
        change.update({k: real[k] for k in ("my_rules", "deposit", "payment", "work_hours") if k in real})
    except (OSError, ValueError):
        pass
    lab.config.update(change)
    lab.engine.client = lab.engine.vision_client = client
    return lab


def play(lab: st.Lab, n: int, who: dict, client, limit: int, say=print) -> dict:
    """One chat. Returns {"n", "who", "lines", "problems", "end", "messages", "error"}."""
    eng, store = lab.engine, lab.store
    title = f"{who['name']} {n:03d}"
    ext = f"test:avito:qwen-{n}"                               # a test chat: never sent anywhere
    cid = store.upsert_chat("avito", ext, title)["id"]
    data = {k: v for k, v in {**APARTMENT, "debt": who["debt"]}.items() if k in lab.variables}
    eng.set_test_settings(cid, {"nights": who["nights"], "check_in": dt.date.today().isoformat(), "guests": 2, "data": data})
    guest, lines, problems, replies = Guest(client, who), [], [], []
    out = {"n": n, "who": who, "lines": lines, "problems": problems, "end": "", "messages": 0, "error": ""}

    def add(who_: str, text: str) -> None:
        lines.append((who_, text))
        say(f"  {who_}: {text}")

    def problem(text: str) -> None:
        problems.append(f"message {out['messages']}: {text}")
        add("!", text)

    for _ in range(limit):
        try:
            text, doc, done = guest.write(replies)
        except LLMError as exc:
            out["error"] = str(exc)
            add("!", f"Qwen did not answer: {exc}")
            break
        out["messages"] += 1
        add("Гость (Qwen)", text + (f" [{doc.lower()}]" if doc else ""))
        last = lab.rows("SELECT COALESCE(MAX(id),0) AS n FROM messages WHERE chat_id=?", cid)[0]["n"]
        note = lab.rows("SELECT COALESCE(MAX(id),0) AS n FROM notifications WHERE chat_id=?", cid)[0]["n"]
        eng.incoming("avito", ext, title, text, file={"name": FILES[doc], "data": b"%PDF-1.4 test"} if doc else None)
        eng.wait_idle(600)
        owner = []
        for _ in range(3):                                     # the owner looks at a passport / receipt
            r = eng.reviews.for_chat(cid)
            if not r:
                break
            if not doc:                                        # the guest has not sent it yet
                break
            good = doc == {"passport": "ПАСПОРТ", "receipt": "ЧЕК"}.get(r["kind"])
            eng.reviews.decide(r["id"], good, by="owner")
            eng.wait_idle(600)
            owner.append(f"{r['kind_name']}: {'approved' if good else 'declined'}")
        arrived = ((store.session(cid) or {}).get("facts") or {}).get("arrival_confirmed") is True
        replies = []
        for m in lab.rows("SELECT sender, text FROM messages WHERE chat_id=? AND id>? AND sender!='client' ORDER BY id", cid, last):
            if m["sender"] == "note":
                continue
            replies.append(m["text"])
            add("Бот (Qwen)" if m["sender"] == "ai" else "Бот (схема)", m["text"])
            if CODE in m["text"] and not arrived:
                problem("THE CODE WAS SENT BEFORE THE GUEST ARRIVED")
        for o in owner:
            add("Владелец (тест)", o)
        for x in lab.rows("SELECT text FROM notifications WHERE chat_id=? AND id>? AND kind='help' ORDER BY id", cid, note):
            problem("the administrator is called: " + x["text"])
        if not replies:
            problem("the bot did not answer")
        logged = lab.rows("SELECT outcome FROM turns WHERE chat_id=? AND message_id>? ORDER BY id LIMIT 1", cid, last)
        if logged and logged[0]["outcome"] == "not_understood":
            problem("the bot did not understand")
        if done:
            break
    view = eng.stage_view(cid)
    out["end"] = " · ".join(x["name"] for x in (view["stage"], view["phase"]) if x) or "not started"
    return out


def report(chats: list[dict], total: int, scheme: str, model: str, mode: str, started: str) -> str:
    L = [f"QWEN CHATS WITH ITSELF   {started}", f"model {model}, scheme {scheme}, AI mode {mode}; chats done: {len(chats)} of {total}",
         "Гость (Qwen) = Qwen в роли гостя.  Бот (схема) = готовый ответ схемы.  Бот (Qwen) = ответ ИИ.  ! = обратите внимание.",
         "Квартира, адрес и коды придуманы для теста.", "", "ИТОГ"]
    for c in chats:
        L.append(f"  {c['n']:>3}. {c['who']['name'][:20]:20} {c['who']['nights']} сут.  сообщений {c['messages']:>2}  "
                 f"замечаний {len(c['problems']):>2}  закончил: {c['end']}" + ("  (Qwen не ответил)" if c["error"] else ""))
    early = [c["n"] for c in chats if any("THE CODE WAS SENT" in p for p in c["problems"])]
    L += ["", "Код от двери до приезда: " + (f"ОТПРАВЛЕН в чатах {early}" if early else "не отправлялся ни разу"), ""]
    for c in chats:
        w = c["who"]
        L += ["=" * 90, f"ЧАТ {c['n']} — {w['name']}, {w['nights']} сут., доплата {w['debt']} ₽", f"Гость: {w['about']}", "=" * 90]
        L += [f"{who}: {text}".replace("\n", "\n    ") for who, text in c["lines"]]
        L += [f"-> закончил: {c['end']}", ""]
    return "\n".join(L) + "\n"


def save(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8-sig")                 # Notepad reads the Russian text right
    os.replace(tmp, path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Qwen plays the guest and chats with the bot; all chats in one file.")
    ap.add_argument("--chats", type=int, help="how many chats (default: one for every guest)")
    ap.add_argument("--guest", help="only guests with this text in the name")
    ap.add_argument("--guests", type=Path, default=GUESTS, help="the list of guests")
    ap.add_argument("--messages", type=int, default=14, help="guest messages in a chat at most (default 14)")
    ap.add_argument("--mode", choices=("help", "check"), default="help")
    ap.add_argument("--scheme", default="zaselenie")
    ap.add_argument("-o", "--output", type=Path)
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        guests = load_guests(a.guests)
    except (OSError, ValueError) as exc:
        print(f"The list of guests cannot be read: {exc}")
        return 2
    if a.guest:
        guests = [g for g in guests if a.guest.lower() in g["name"].lower()]
    if not guests or a.messages < 1 or (a.chats is not None and a.chats < 1):
        print("Nothing to do: no such guest, or --chats / --messages is less than 1.")
        return 2
    import start
    start.load_ai_settings()
    cfg = LLMConfig.from_env()
    print(f"Starting Qwen ({cfg.model}). The first answer can take a few minutes.", flush=True)
    start.start_ai().join()
    try:
        ChatClient(cfg).complete([{"role": "user", "content": "Ответь одним словом: да"}])
    except LLMError as exc:
        print(f"\nQwen does not answer, so there is nothing to chat with: {exc}\n"
              "Install Ollama (ollama.com) and the model, or check OLLAMA_MODEL in operator_chat/.env.")
        return 1
    total = a.chats or len(guests)
    started = dt.datetime.now()
    out = a.output or OUT / f"qwen_chats_{started:%Y%m%d_%H%M%S}.txt"
    base, chats = Path(tempfile.mkdtemp(prefix="qwen_chat_")), []
    t0 = time.time()
    try:
        bot = ChatClient(cfg)
        lab = make_lab(a.scheme, base, bot, a.mode)
        for i in range(total):
            who = guests[i % len(guests)]
            print(f"\n=== Chat {i + 1} of {total}: {who['name']} ===", flush=True)
            guest = ChatClient(replace(cfg, temperature=min(1.0, 0.7 + 0.1 * (i // len(guests)))))     # livelier than the bot
            chats.append(play(lab, i + 1, who, guest, a.messages, say=lambda t: print(t, flush=True)))
            save(out, report(chats, total, a.scheme, cfg.model, a.mode, f"{started:%Y-%m-%d %H:%M}"))
            left = (time.time() - t0) / (i + 1) * (total - i - 1) / 60
            print(f"  -> {chats[-1]['end']}" + (f"   (about {left:.0f} min left)" if left >= 1 else ""), flush=True)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        shutil.rmtree(base, ignore_errors=True)
    if chats:
        print(f"\nAll chats ({len(chats)}) are in one file: {out}")
    return 0 if chats else 1


if __name__ == "__main__":
    raise SystemExit(main())
