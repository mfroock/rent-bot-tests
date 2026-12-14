"""GUEST TESTER: guests from guest_scenarios.txt chat with the bot until the payment; every chat goes into ONE file.

    python guest_tester.py                   all scenarios, the bot alone (no AI): about a minute
    python guest_tester.py --only собак      only scenarios with this text in the name
    python guest_tester.py --level 1         only one level: 1 easy ... 5 very hard (also 1-3)
    python guest_tester.py --ai              the bot also uses your local Qwen (needs Ollama; slower)
    python guest_tester.py -o chats.txt      another file (default: guest_chats/guest_chats_<date>.txt)

In the file: "Гость:" the guest, "Бот:" the bot's own text, "Бот (AI):" Qwen's text, "Владелец:" what the owner does
(the test plays it), "(бот молчит)" no answer, "!" = look at this. Edit the scenarios in guest_scenarios.txt.
It runs the REAL bot on a copy of the scheme in a temporary folder with an invented apartment and codes: nothing is
sent to anyone, your chats are not touched and the app need not run. Qwen itself as the guest: qwen_chat.py.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import stage_test as st
from inbox import arrival
from qwen_chat import FILES, save

ROOT = Path(__file__).resolve().parent
SCENARIOS, OUT = ROOT / "guest_scenarios.txt", ROOT / "guest_chats"
ENDS = ("оплата", "администратор", "отмена")
DAY, ADMIN = "[ДЕНЬ ЗАЕЗДА]", "[АДМИНИСТРАТОР ОТВЕТИЛ]"
FILE = re.compile(r"\[(ПАСПОРТ|ЧЕК|ДРУГОЕ ФОТО)\]")
CODE, WIFI = "7391", "guest2026"
APARTMENT = {"name": "Тестовая квартира", "address": "Тестовая улица, 1", "intercom": "12В", "floor": "3",
             "flat_number": "7", "capacity": "4", "parking": "Бесплатно во дворе",
             "checkin": "Ключница висит слева от двери. Наберите код и возьмите ключ.",
             "codes": f"ключница {CODE}", "wifi": f"сеть Test-Flat, пароль {WIFI}"}


def load(path: Path) -> list[dict]:
    found: list[dict] = []
    level, levels = 0, {}
    for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("==="):
            num, _, title = line.strip("= ").partition("|")
            if not num.strip().isdigit():
                raise ValueError(f"line {n}: write a level as  === 1 | название")
            level, levels[int(num)] = int(num), title.strip()
            continue
        if line.startswith("=="):
            p = [x.strip() for x in line.strip("= ").split("|")]
            try:
                s = {"name": p[0], "nights": int(p[1]), "days": int(p[2]), "debt": int(p[3]), "end": p[4].lower(), "lines": [],
                     "level": level, "level_name": levels.get(level, "")}
            except (IndexError, ValueError):
                s = None
            if not s or not s["name"] or s["end"] not in ENDS or not 1 <= s["nights"] <= 365 or s["days"] < 0 or s["debt"] < 0:
                raise ValueError(f"line {n}: write it as  == Название | сутки | дней до заезда | доплата | {' / '.join(ENDS)}")
            found.append(s)
        elif not found:
            raise ValueError(f"line {n}: a message before the first == scenario")
        else:
            found[-1]["lines"].append(line)
    return found


def make_lab(base: Path, scheme: str, client) -> st.Lab:
    lab = st.Lab(scheme, base)
    change = {"payment": {"default_method": "перевод по СБП на номер +7 900 000-00-00"}}
    try:                                       # the owner's own rules; the payment details stay invented
        real = json.loads((ROOT / "operator_chat" / "config.json").read_text(encoding="utf-8"))
        change.update({k: real[k] for k in ("my_rules", "deposit", "work_hours") if k in real})
    except (OSError, ValueError):
        pass
    if client:
        change["ai_mode"] = "help"
        lab.engine.client = lab.engine.vision_client = client
    lab.config.update(change)
    lab.apartment = lab.engine.apartments.create(APARTMENT)["id"]
    return lab


def play(lab: st.Lab, n: int, s: dict) -> dict:
    """One chat: {"lines": [(who, text)], "warn": [...], "end": ..., "ok": bool}."""
    eng, store = lab.engine, lab.store
    ext, title = f"test:avito:guest-{n}", f"{s['name']} {n}"
    cid = store.upsert_chat("avito", ext, title)["id"]
    lines, warn, paid, admin = [], [], False, False

    def settings(days: int) -> None:
        data = {k: v for k, v in {"debt": s["debt"], "avito_prepaid": 1, "free_cancel": 0}.items() if k in lab.variables}
        eng.set_test_settings(cid, {"apartment_id": lab.apartment, "nights": s["nights"], "guests": 2, "data": data,
                                    "check_in": (arrival.today() + dt.timedelta(days=days)).isoformat()})

    def problem(text: str) -> None:
        warn.append(text)
        lines.append(("!", text))

    def top(table: str) -> int:
        return lab.rows(f"SELECT COALESCE(MAX(id),0) AS n FROM {table} WHERE chat_id=?", cid)[0]["n"]

    def replies(last: int) -> list[str]:
        got = lab.rows("SELECT sender, text FROM messages WHERE chat_id=? AND id>? AND sender IN ('bot','ai') ORDER BY id", cid, last)
        lines.extend(("Бот (AI)" if m["sender"] == "ai" else "Бот", m["text"]) for m in got)
        facts = (store.session(cid) or {}).get("facts") or {}
        for m in got:
            if (CODE in m["text"] or WIFI in m["text"]) and facts.get("arrival_confirmed") is not True:
                problem("КОД ИЛИ WI-FI ОТПРАВЛЕН ДО ПРИЕЗДА ГОСТЯ")
        return [m["text"] for m in got]

    settings(s["days"])
    for line in s["lines"]:
        last, note = top("messages"), top("notifications")
        first = last                           # the guest's own message is after this one
        if line in (DAY, ADMIN):
            lines.append(("---", "наступил день заезда" if line == DAY else "администратор ответил гостю"))
            if line == DAY:
                settings(0)
            event = arrival.START if line == DAY else "admin_answered"
            try:
                eng.fire_event(cid, event)
            except ValueError as exc:
                problem(f"шаг «{event}» сейчас невозможен: {exc}")
            replies(last)
            continue
        line, _, want = (x.strip() for x in line.partition("=>"))
        doc = FILE.search(line)
        text = FILE.sub("", line).strip()
        lines.append(("Гость", " ".join(x for x in (text, f"[{doc.group(1).lower()}]" if doc else "") if x)))
        eng.incoming("avito", ext, title, text, file={"name": FILES[doc.group(1)], "data": b"%PDF-1.4 test"} if doc else None)
        got = replies(last)
        for _ in range(3):                     # the owner looks at the document in the Review window
            r = eng.reviews.for_chat(cid) if doc else None
            if not r:
                break
            good = doc.group(1) == {"passport": "ПАСПОРТ", "receipt": "ЧЕК"}.get(r["kind"])
            last = top("messages")
            lines.append(("Владелец", f"{'паспорт' if r['kind'] == 'passport' else 'чек'}: {'одобрен' if good else 'отклонён'}"))
            eng.reviews.decide(r["id"], good, by="owner")
            paid = paid or (good and r["kind"] == "receipt")
            got += replies(last) or ["-"]
        helps = [x["text"] for x in lab.rows("SELECT text FROM notifications WHERE chat_id=? AND id>? AND kind IN "
                                             "('help','error') ORDER BY id", cid, note)]
        if not got:
            lines.append(("", "(бот молчит)"))
            if "?" in text and not helps:
                problem("вопрос гостя остался без ответа, владельцу не сообщили")
        if want and not (("ВЛАДЕЛЕЦ" in want.split("|") and helps) or any(
                re.search(want.replace("ВЛАДЕЛЕЦ", "(?!)"), m, re.I | re.S) for m in got)):
            problem(f"нет нужного ответа, ждали: {want.replace('|', ' или ')}")
        for h in helps:
            admin = True
            lines.append(("->", "позвали владельца: " + h.split(": ", 1)[-1][:200]))
        if any("администратор" in m.lower() and "ответит" in m.lower() for m in got) and not helps:
            problem("бот обещал администратора, но владельцу НЕ сообщили")
        logged = lab.rows("SELECT outcome FROM turns WHERE chat_id=? AND message_id>? ORDER BY id LIMIT 1", cid, first)
        if logged and logged[0]["outcome"] in ("not_understood", "ambiguous") \
                and not ("ВЛАДЕЛЕЦ" in want and helps):          # the owner was expected to answer this one
            problem("бот не понял сообщение")
    view, state = eng.stage_view(cid), (store.session(cid) or {}).get("state")
    end = " · ".join(x["name"] for x in (view["stage"], view["phase"]) if x) or "не начат"
    paid = paid or (s["debt"] == 0 and state == "v10_no_rest")       # nothing to pay: the instruction is sent
    ok = {"оплата": paid, "администратор": admin, "отмена": state in ("cancelled", "new_state_9")}[s["end"]]
    if not ok:
        problem(f"чат должен был закончиться так: {s['end']}, но этого не случилось")
    return {"s": s, "lines": lines, "warn": warn, "end": end, "ok": ok, "paid": paid,
            "clean": ok and not warn}


def by_level(chats: list[dict]) -> list[str]:
    L = [f"  {'уровень':9} {'чатов':>6} {'закончились как нужно':>22} {'без замечаний':>14}"]
    for lv in sorted({c["s"]["level"] for c in chats}):
        cs = [c for c in chats if c["s"]["level"] == lv]
        L.append(f"  {lv:<9} {len(cs):>6} {sum(c['ok'] for c in cs):>22} {sum(c['clean'] for c in cs):>14}   {cs[0]['s']['level_name']}")
    return L


def report(chats: list[dict], mode: str) -> str:
    L = [f"ЧАТЫ ТЕСТОВЫХ ГОСТЕЙ С БОТОМ   {dt.datetime.now():%Y-%m-%d %H:%M}   ({mode})",
         "Квартира, коды и номер для оплаты придуманы для теста. Никому ничего не отправлено.", "",
         f"ИТОГ: чатов {len(chats)}, закончились как нужно {sum(c['ok'] for c in chats)}, дошли до оплаты "
         f"{sum(c['paid'] for c in chats)}, без единого замечания "
         f"{sum(c['clean'] for c in chats)}", ""] + by_level(chats) + [""]
    for i, c in enumerate(chats, 1):
        L.append(f"  {i:>3}. ур. {c['s']['level']}  {'OK ' if c['ok'] else 'НЕТ'} {c['s']['name'][:42]:42} ждали: {c['s']['end']:14} замечаний: {len(c['warn'])}")
    for i, c in enumerate(chats, 1):
        s = c["s"]
        when = "сегодня" if not s["days"] else f"через {s['days']} дн."
        L += ["", "=" * 80, f"ЧАТ {i}. {s['name']}  (уровень {s['level']}, {s['nights']} сут., заезд {when}, доплата {s['debt']} ₽)", "=" * 80]
        L += [(f"{w}: {t}" if w and w not in ("!", "->", "---") else f"   {w} {t}".rstrip() if w else f"   {t}").replace("\n", "\n      ")
              for w, t in c["lines"]]
        L.append(f"[конец: {c['end']}]")
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Test guests chat with the bot until the payment; all chats in one file.")
    ap.add_argument("--only", help="only scenarios with this text in the name")
    ap.add_argument("--level", help="only this level, or a range: 1, 5, 1-3")
    ap.add_argument("--ai", action="store_true", help="the bot also uses the local Qwen")
    ap.add_argument("--scenarios", type=Path, default=SCENARIOS)
    ap.add_argument("--scheme", default="zaselenie")
    ap.add_argument("-o", "--output", type=Path)
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        todo = [s for s in load(a.scenarios) if not a.only or a.only.lower() in s["name"].lower()]
    except (OSError, ValueError) as exc:
        print(f"The scenarios cannot be read: {exc}")
        return 2
    if a.level:
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", a.level.strip())
        if not m:
            ap.error("--level: write 1 or 1-3")
        todo = [s for s in todo if int(m.group(1)) <= s["level"] <= int(m.group(2) or m.group(1))]
    if not todo:
        print("No such scenario.")
        return 2
    client = None
    if a.ai:
        import start
        from workflow_builder.llm import ChatClient, LLMConfig, LLMError
        start.load_ai_settings()
        client = ChatClient(LLMConfig.from_env())
        print("Starting Qwen, the first answer can take a few minutes.", flush=True)
        start.start_ai().join()
        try:
            client.complete([{"role": "user", "content": "Ответь одним словом: да"}])
        except LLMError as exc:
            print(f"Qwen does not answer: {exc}\nRun without --ai, or start Ollama first.")
            return 1
    out = a.output or OUT / f"guest_chats_{dt.datetime.now():%Y%m%d_%H%M%S}.txt"
    mode = "бот с Qwen" if client else "бот без AI"
    base, chats = Path(tempfile.mkdtemp(prefix="guest_test_")), []
    try:
        lab = make_lab(base, a.scheme, client)
        for i, s in enumerate(todo, 1):
            chats.append(play(lab, i, s))
            if client or i % 20 == 0 or i == len(todo):
                save(out, report(chats, mode))     # Ctrl+C keeps what is done
            c = chats[-1]
            print(f"{i:>3}/{len(todo)} [{s['level']}] {'OK ' if c['ok'] else 'NO '} {s['name']}  (notes: {len(c['warn'])})", flush=True)
    except KeyboardInterrupt:
        print("Stopped.")
    finally:
        shutil.rmtree(base, ignore_errors=True)
    if chats:
        save(out, report(chats, mode))
        print("\n" + "\n".join(by_level(chats)))
        print(f"\nAll chats are in: {out}")
    return 0 if chats and all(c["ok"] for c in chats) else 1


if __name__ == "__main__":
    raise SystemExit(main())
