"""STAGE CHAT TEST: test guests write 10 messages each to the bot WITHOUT the AI, on Avito; mistakes by stage.

    python stage_test.py                    30 chats (10 good, 10 neutral, 10 bad guests), report in stage_test_reports\\
    python stage_test.py --chats 5          5 chats of each kind
    python stage_test.py --seed 7           other random wording (the same seed gives the same chats)
    python stage_test.py --workers 1        one chat after another (default: side by side on every core)

Fast: the chats run side by side (one worker per processor core), the scheme is read once, the chat database is in
memory and each guest message is answered at once, without the app's worker threads.

It runs the REAL inbox engine (operator_chat/inbox) with the AI off, on a copy of the scheme in a temporary folder:
nothing is sent to Avito or anyone, the app does not need to run, your chats and settings are not touched.
Every chat is an Avito test chat with a booking (1 night or 2+ nights, check-in today, a remaining debt).

Three kinds of guest, each writes 10 messages; each message fits the guest's CURRENT stage (the stage badge):
  good      polite, does what the bot asks (booking ok, arrival time, passport photo, «я на месте», receipt photo)
  neutral   short answers and everyday questions (parking, Wi-Fi, check-in time, "ok") between the right steps
  bad       rude, typos, discounts, codes "right now", a wrong photo, refuses the passport, pays "later"
The test also plays the owner: a passport / receipt review is approved (a bad guest's FIRST one is declined).

What counts as a mistake (each one is counted in the stage where the guest wrote the message)
  not understood   the bot sent its "sorry, I did not understand" message: without the AI the guest is stuck
  silent           the bot sent nothing and did not move on
  ambiguous        the message fits several steps, the bot could not choose
  admin            the bot called the administrator ("Needs you") for this message
  went back        the stage went back (e.g. from 6 «Оплата / чек» to 3 «Паспорт»)
  stuck            a GOOD guest stayed 3 messages in a row in the same stage
  no stage         the guest is in a phase that has no stage
A chat "cannot run without the AI" when it has a not understood, silent or ambiguous message: its whole chat is
written into the report.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import shutil
import sys
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "operator_chat"))

from inbox import engine as engine_mod  # noqa: E402
from inbox.config import Config  # noqa: E402
from inbox.engine import Engine  # noqa: E402
from inbox.store import Bus, Store  # noqa: E402
from workflow_builder.stages import BY_NUMBER  # noqa: E402

# ---- speed: the scheme file is read and checked ONCE, not 3-4 times per guest message ----
_real_load_scheme = engine_mod.load_scheme
_scheme_text: dict = {}


def _fast_load_scheme(path):
    """The engine's load_scheme, checked once per file version; later a fresh copy from the cached text."""
    key = (str(path), os.stat(path).st_mtime_ns)
    if key not in _scheme_text:
        _scheme_text[key] = json.dumps(_real_load_scheme(path), ensure_ascii=False)   # raises like the real one
    return json.loads(_scheme_text[key])


engine_mod.load_scheme = _fast_load_scheme

SCHEMES = ROOT / "rent_workflow_studio" / "schemes"
REPORTS = ROOT / "stage_test_reports"
PHOTO = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
         "hKmMIQAAAABJRU5ErkJggg==")
STEPS = 10
NEEDS_AI = ("not understood", "silent", "ambiguous")
KINDS = ("not understood", "silent", "ambiguous", "admin", "went back", "stuck", "no stage")

# what each kind of guest writes in each stage: the n-th message in the same stage takes the n-th line (the last repeats)
# a tuple = a message with a photo
GOOD = {
    1: ["Здравствуйте! Забронировал у вас квартиру на Авито", "Вопросов нет, всё в силе", "Да, всё подтверждаю"],
    2: ["Приеду сегодня около 15:00", "Буду в 15:00, как договаривались", "Уже подъезжаю"],
    3: [("Вот мой паспорт",), ("Отправляю паспорт ещё раз",), "Паспорт отправил выше"],
    4: ["Я на месте", "Я на месте, стою у подъезда"],
    5: ["Спасибо, инструкцию получил, всё понятно", "Всё понятно, спасибо"],
    6: [("Оплатил остаток, вот чек",), ("Вот чек ещё раз",), "Чек отправил выше"],
    7: ["Спасибо, заселился, вопросов нет", "Вопросов нет", "Всё хорошо, спасибо"],
    8: ["Спасибо!"],
}
NEUTRAL = {
    1: ["Здравствуйте", "А парковка есть?", "Во сколько можно заехать?", "ок"],
    2: ["Хорошо", "А где ключи забирать?", "Пока не знаю точно, ближе к вечеру"],
    3: ["А зачем паспорт?", "Сейчас скину", "ок"],
    4: ["Скоро буду", "Минут через 20 подъеду"],
    5: ["А вайфай какой?", "Понял"],
    6: ["Как оплатить?", "Сейчас оплачу", "Сколько надо доплатить?"],
    7: ["А полотенца есть?", "Ок"],
    8: ["Ок"],
}
BAD = {
    1: ["Слышь, а скидку дадите?", "Почему так дорого???", "алло где вы"],
    2: ["Скиньте сразу код от двери", "Мне ничего не надо, просто дайте адрес и код"],
    3: ["Паспорт не дам, это незаконно", ("вот вид из окна",), "у меня нет паспорта с собой"],
    4: ["Не могу найти дом, вы где вообще", "Тут грязно у подъезда, это нормально?"],
    5: ["Ничего не понятно, нормально объясните", "Код не подходит!!!"],
    6: ["Оплачу потом", "Не буду я платить остаток", ("вот скрин",)],
    7: ["Тут грязно, верните деньги", "Хочу выехать на день позже бесплатно"],
    8: ["Плохой отзыв оставлю"],
}


def typo(text: str, rng: random.Random) -> str:
    """One swapped pair of letters in one longer word (not its first letter): «оплатил» -> «оплтаил»."""
    words = text.split(" ")
    long = [i for i, w in enumerate(words) if len(w) >= 5 and w.isalpha()]
    if not long:
        return text
    i = rng.choice(long)
    w = words[i]
    j = rng.randrange(1, len(w) - 2)
    words[i] = w[:j] + w[j + 1] + w[j] + w[j + 2:]
    return " ".join(words)


def guest_message(version: str, stage: int, k: int, rng: random.Random):
    """(text, photo?) the guest writes now: stage = the chat's stage (0 = not started), k = messages in this stage."""
    stage = stage or 1
    pick = lambda table: table[stage][min(k, len(table[stage]) - 1)]          # noqa: E731
    if version == "good":
        msg = pick(GOOD)
    elif version == "neutral":                 # half everyday talk, half the right step
        msg = rng.choice(NEUTRAL[stage]) if rng.random() < 0.5 else pick(GOOD)
    else:                                      # 60 % bad behaviour, 40 % the right step with a typo
        if rng.random() < 0.6:
            msg = rng.choice(BAD[stage])
        else:
            msg = pick(GOOD)
            msg = (typo(msg[0], rng),) if isinstance(msg, tuple) else typo(msg, rng)
    return (msg[0], True) if isinstance(msg, tuple) else (msg, False)


class Lab:
    """The inbox engine in a temporary folder: AI off, the real services off, nothing sent.
    Fast: the chat database is in memory, and every guest message is answered right away in this thread
    (the app uses one worker thread per chat; the test waits for it anyway)."""

    def __init__(self, scheme: str, base: Path):
        self.tmp = Path(tempfile.mkdtemp(prefix="lab_", dir=base))
        (self.tmp / "schemes").mkdir()
        shutil.copy(SCHEMES / (scheme + ".json"), self.tmp / "schemes" / (scheme + ".json"))
        self.config = Config(self.tmp / "config.json")
        self.config.update({"scheme_dir": str(self.tmp / "schemes"), "scheme": scheme, "ai_mode": "off",
                            "ai_trigger": "auto", "realty": {"enabled": False},
                            "reviews": {"enabled": True, "passport_check": False, "receipt_check": False}})
        self.store = Store(Path(":memory:"))
        self.sent = []
        self.engine = Engine(self.store, Bus(), self.config, self.tmp / "media", None, None,
                             sender=lambda cfg, ch, ext, text: self.sent.append((ch, ext, text)))
        eng = self.engine

        def inline(chat_id: int, job: dict) -> None:          # the engine's _enqueue without a thread
            with eng._qlock:
                q = eng._queues.get(chat_id)
                if q is not None:                              # a step taken during a turn: the loop below runs it
                    q.append(job)
                    return
                eng._queues[chat_id] = [job]
            eng._work(chat_id)
        eng._enqueue = inline
        self.variables = {v["id"] for v in self.engine.test_options().get("variables", [])}

    def rows(self, sql: str, *args) -> list[dict]:
        with self.store.lock:
            return [dict(r) for r in self.store.db.execute(sql, args).fetchall()]

    def new_chat(self, name: str, nights: int) -> dict:
        ext = "test:avito:" + name.lower()                    # an Avito test chat: never sent anywhere
        chat = self.store.upsert_chat("avito", ext, name)
        data = {k: v for k, v in {"debt": 3000}.items() if k in self.variables}
        self.engine.set_test_settings(chat["id"], self.engine.check_test_settings(
            {"nights": nights, "check_in": dt.date.today().isoformat(), "guests": 2, "data": data}))
        return chat


def play(lab: Lab, n: int, version: str, nights: int, rng: random.Random) -> dict:
    """One chat of STEPS guest messages. Returns its turns and mistakes."""
    name = f"{version.capitalize()} {n:02d}"
    chat = lab.new_chat(name, nights)
    cid, eng, store = chat["id"], lab.engine, lab.store
    turns, declined, in_stage, last_stage = [], False, Counter(), 0
    for step in range(1, STEPS + 1):
        view = eng.stage_view(cid)
        stage_before = (view["stage"] or {}).get("n") or 0
        phase_before = (view["phase"] or {}).get("name") or "не начат"
        text, photo = guest_message(version, stage_before, in_stage[stage_before], rng)
        in_stage[stage_before] += 1
        last_msg = lab.rows("SELECT COALESCE(MAX(id), 0) AS n FROM messages WHERE chat_id=?", cid)[0]["n"]
        last_note = lab.rows("SELECT COALESCE(MAX(id), 0) AS n FROM notifications WHERE chat_id=?", cid)[0]["n"]
        admin_before = bool(store.chat(cid)["needs_admin"])
        eng.incoming("avito", chat["external_id"], name, text, PHOTO if photo else None)
        eng.wait_idle(30)                       # answered already (no thread); kept in case a step queued another
        owner = []
        for _ in range(3):                       # the owner's review of a passport / receipt photo
            review = eng.reviews.for_chat(cid)
            if not review:
                break
            approve = not (version == "bad" and not declined)
            declined = declined or not approve
            try:
                eng.reviews.decide(review["id"], approve, by="owner")
            except (KeyError, ValueError) as exc:
                owner.append(f"review could not be decided: {exc}")
                break
            eng.wait_idle(30)
            owner.append(f"owner {'approved' if approve else 'declined'} the {review['kind_name'].lower()}")
        new = lab.rows("SELECT sender, text FROM messages WHERE chat_id=? AND id>? ORDER BY id", cid, last_msg)
        bot = [m["text"] for m in new if m["sender"] in ("bot", "ai")]
        notes = [m["text"] for m in new if m["sender"] == "note"]
        logged = lab.rows("SELECT outcome FROM turns WHERE chat_id=? AND message_id>? ORDER BY id LIMIT 1", cid, last_msg)
        outcome = logged[0]["outcome"] if logged else ""
        helps = [x["text"] for x in lab.rows("SELECT text FROM notifications WHERE chat_id=? AND id>? AND kind='help' "
                                              "ORDER BY id", cid, last_note)]
        after = eng.stage_view(cid)
        stage_after = (after["stage"] or {}).get("n") or 0
        problems = []
        if outcome == "not_understood" and bot:
            problems.append("not understood")
        elif outcome in ("not_understood", "silent") and not bot and not owner:
            problems.append("silent")
        if outcome == "ambiguous":
            problems.append("ambiguous")
        if store.chat(cid)["needs_admin"] and not admin_before:
            problems.append("admin")
        if stage_after and last_stage and stage_after < last_stage and stage_after != 8:
            problems.append("went back")
        if after["phase"] and not after["stage"]:
            problems.append("no stage")
        if version == "good" and stage_after and in_stage[stage_after] >= 3 and stage_after == stage_before \
                and stage_after not in (7, 8):
            problems.append("stuck")
        last_stage = stage_after or last_stage
        turns.append({"step": step, "stage": stage_before, "phase": phase_before, "text": text, "photo": photo,
                      "bot": bot, "notes": notes + owner, "help": helps, "outcome": outcome or "-",
                      "stage_after": stage_after, "phase_after": (after["phase"] or {}).get("name") or "",
                      "problems": problems})
    return {"name": name, "version": version, "nights": nights, "turns": turns,
            "final_stage": turns[-1]["stage_after"], "needs_ai": any(p in NEEDS_AI for t in turns for p in t["problems"])}


def stage_label(n: int) -> str:
    return f"{n} {BY_NUMBER[n]['name']}" if n in BY_NUMBER else "0 не начат"


def report(chats: list[dict], seed: int, took: float) -> str:
    L = []
    when = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    L += [f"STAGE CHAT TEST {when}   scheme zaselenie, AI OFF, channel Avito (test chats: nothing sent), seed {seed}",
          f"{len(chats)} chats x {STEPS} guest messages = {len(chats) * STEPS} messages, {took:.0f} s", ""]
    L += ["1. RESULT BY GUEST VERSION",
          f"  {'version':8} {'chats':>5} {'ran without AI':>15} {'needed AI':>10} {'got to 7+':>10} {'admin called':>13}"]
    for v in ("good", "neutral", "bad"):
        cs = [c for c in chats if c["version"] == v]
        if not cs:
            continue
        L.append(f"  {v:8} {len(cs):>5} {sum(not c['needs_ai'] for c in cs):>15} {sum(c['needs_ai'] for c in cs):>10} "
                 f"{sum(c['final_stage'] >= 7 for c in cs):>10} "
                 f"{sum(any('admin' in t['problems'] for t in c['turns']) for c in cs):>13}")
    allc = Counter(p for c in chats for t in c["turns"] for p in t["problems"])
    L += ["", f"  mistakes in all: {sum(allc.values())}  (" + ", ".join(f"{k} {allc[k]}" for k in KINDS if allc[k]) + ")"]

    L += ["", "2. MISTAKES BY STAGE (the stage the guest was in when writing)",
          "  " + f"{'stage':24}" + "".join(f"{k:>15}" for k in KINDS) + f"{'messages':>10}"]
    per = defaultdict(Counter)
    sent = Counter()
    for c in chats:
        for t in c["turns"]:
            sent[t["stage"]] += 1
            for p in t["problems"]:
                per[t["stage"]][p] += 1
    for n in sorted(sent):
        L.append("  " + f"{stage_label(n)[:24]:24}" + "".join(f"{per[n][k] or '':>15}" for k in KINDS) + f"{sent[n]:>10}")
    L += ["", "  by version:"]
    for v in ("good", "neutral", "bad"):
        row = Counter(p for c in chats if c["version"] == v for t in c["turns"] for p in t["problems"])
        L.append(f"    {v:8} " + ", ".join(f"{k} {row[k]}" for k in KINDS if row[k]) if row else f"    {v:8} no mistakes")

    L += ["", "3. GUEST MESSAGES THE BOT COULD NOT HANDLE WITHOUT THE AI (by stage, most frequent first)"]
    miss = defaultdict(Counter)
    for c in chats:
        for t in c["turns"]:
            if any(p in NEEDS_AI for p in t["problems"]):
                miss[t["stage"]][("[фото] " if t["photo"] else "") + t["text"]] += 1
    if not miss:
        L.append("  none")
    for n in sorted(miss):
        L.append(f"  {stage_label(n)}:")
        for text, k in miss[n].most_common():
            L.append(f"    {k:>3} x  «{text}»")

    L += ["", "4. WHY THE ADMINISTRATOR WAS CALLED (by stage)"]
    why = defaultdict(Counter)
    for c in chats:
        for t in c["turns"]:
            if "admin" in t["problems"]:
                for h in t["help"] or ["(no reason given)"]:
                    why[t["stage"]][h[:150]] += 1
    if not why:
        L.append("  never")
    for n in sorted(why):
        L.append(f"  {stage_label(n)}:")
        for text, k in why[n].most_common(5):
            L.append(f"    {k:>3} x  {text}")

    L += ["", "5. WHERE EVERY CHAT ENDED (stage after 10 messages)"]
    end = Counter((c["version"], c["final_stage"]) for c in chats)
    for v in ("good", "neutral", "bad"):
        L.append(f"  {v:8} " + ", ".join(f"{stage_label(n)}: {end[(v, n)]}" for n in range(0, 9) if end[(v, n)]))

    bad_chats = [c for c in chats if c["needs_ai"]]
    L += ["", f"6. CHATS THAT CANNOT RUN WITHOUT THE AI: {len(bad_chats)} of {len(chats)} (whole chats)"]
    for c in bad_chats:
        L += ["", f"=== {c['name']} · {c['version']} guest · {c['nights']} night(s) · ended in {stage_label(c['final_stage'])} ==="]
        for t in c["turns"]:
            flag = ("  <<< " + ", ".join(t["problems"]).upper()) if t["problems"] else ""
            L.append(f" {t['step']:>2}. [{stage_label(t['stage'])} · {t['phase']}]")
            L.append(f"     Гость: {'[фото] ' if t['photo'] else ''}{t['text']}{flag}")
            for b in t["bot"]:
                L.append("     Бот:   " + b.replace("\n", "\n            ")[:600])
            if not t["bot"]:
                L.append("     Бот:   (ничего)")
            for x in t["notes"]:
                L.append("     ·      " + x[:200])
            for h in t["help"]:
                L.append("     ! " + h[:200])
            L.append(f"     -> {stage_label(t['stage_after'])} · {t['phase_after']}   (outcome: {t['outcome']})")
    return "\n".join(L) + "\n"


# ---- speed: chats are independent, so they run side by side, one lab per worker process ----
_LAB: Lab | None = None


def _start_worker(scheme: str, base: str) -> None:
    global _LAB
    _LAB = Lab(scheme, Path(base))


def _run_chat(job: tuple) -> dict:
    """One chat in this worker. Its own random generator (seed + chat number): the same chats with any worker count."""
    index, version, n, seed = job
    rng = random.Random(seed * 100003 + index)
    nights = 1 if n % 2 else rng.choice((2, 3, 5))          # half 1 night, half 2+ nights
    return play(_LAB, index, version, nights, rng)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Stage chat test: good / neutral / bad guests, AI off, Avito.")
    ap.add_argument("--chats", type=int, default=10, help="chats of each guest version (default 10)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--scheme", default="zaselenie")
    ap.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 1),
                    help="chats run side by side (default: the processor cores, at most 8; 1 = one after another)")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    start = time.time()
    jobs = [(i + 1, v, n, a.seed) for i, (v, n) in
            enumerate((v, n) for v in ("good", "neutral", "bad") for n in range(1, a.chats + 1))]
    base = Path(tempfile.mkdtemp(prefix="stage_test_"))       # every lab lives in here; removed at the end
    chats = []

    def show(c: dict) -> None:
        print(f"  {c['name']:12} {c['version']:8} {c['nights']} night(s): ended in {stage_label(c['final_stage'])}"
              + ("   NEEDS AI" if c["needs_ai"] else ""))
    try:
        if a.workers <= 1:
            _start_worker(a.scheme, str(base))
            for job in jobs:
                chats.append(_run_chat(job))
                show(chats[-1])
        else:
            with ProcessPoolExecutor(max_workers=a.workers, initializer=_start_worker,
                                     initargs=(a.scheme, str(base))) as pool:
                for c in pool.map(_run_chat, jobs, chunksize=max(1, len(jobs) // (a.workers * 4))):
                    chats.append(c)
                    show(c)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    text = report(chats, a.seed, time.time() - start)
    REPORTS.mkdir(exist_ok=True)
    out = REPORTS / f"stage_test_{dt.datetime.now():%Y%m%d_%H%M%S}.txt"
    out.write_text(text, encoding="utf-8")
    print("\n" + text.split("\n6. ")[0])
    print(f"Full report with the chats: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
