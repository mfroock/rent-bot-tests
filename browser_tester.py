"""BROWSER TESTER: watch a robot guest use your app in Microsoft Edge.   browser_tester.bat
(start the app first with start.bat)

It opens Edge (its own window and profile, your Edge stays untouched) on the inbox and, like a person:
  - writes as a NEW test guest through «Test message» (types letter by letter, attaches photos),
  - presses «AI reply» when the AI trigger is manual, presses Approve / Decline in the Review window,
  - switches the AI off / on in Settings (and puts your setting back at the end).
Every step is checked (the chat's step, the bot's texts, the automatic checks); a mistake gets a screenshot.
Report: tester_reports\\<date>\\report.txt + report.json + screenshots, saved after every check. It stops by itself after 60 minutes (--minutes N, 0 = no
limit); Ctrl+C stops it at once — the report is written in both cases.   Test chats never send anything to Avito/Telegram/WhatsApp.

Scenarios (asked at start, or --scenarios happy,problems,traps,random --guests 10 --ai both):
  happy     one guest from «Здравствуйте» to «можно заселяться»
  problems  blurry passport, wrong page, not a receipt, receipt below the debt (twice -> administrator),
            pays before arriving, 1-night guest
  traps     discount, cancel terms, «ещё не оплатил», «будем через час», typos — the bot must not take a wrong step
  random    N guests with random phrases (and typos) from the 500-guest set, score at the end
Photos: your first test passport (passport_analyzer\\test_passports) and receipt (receipt_analyzer\\test_receipts);
the bad ones (blurred, cropped, not a document) are made from them on this PC, in tester_photos\\.
"""
from __future__ import annotations

import argparse
import base64
import copy
import datetime as dt
import json
import os
import random
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "operator_chat"), str(HERE / "rent_workflow_studio"),
                str(HERE / "rent_workflow_studio" / "tools")]
import selftest as st  # noqa: E402  (HTTP client, report, photo helpers)

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sys.exit("Playwright is missing. Run setup.bat once (it installs it for rc-bot), or: pip install playwright")

PASS, FAIL, WARN, SKIP = st.PASS, st.FAIL, st.WARN, st.SKIP
CODES = "Коды:"


# ================================================================ photos
def make_photos(page, passport: Path, receipt: Path, folder: Path) -> dict:
    """Good and bad photos, drawn in the browser (no extra Python packages)."""
    folder.mkdir(exist_ok=True)

    def draw(src: Path | None, how: str) -> Path:
        out = folder / f"{how}.jpg"
        url = st.data_url(src) if src else ""
        data = page.evaluate("""async ([url, how]) => {
            const c = document.createElement('canvas'), g = c.getContext('2d');
            if (!url) {                          // a picture that is no document: a "view from the window"
                c.width = 1200; c.height = 800;
                const sky = g.createLinearGradient(0, 0, 0, 800); sky.addColorStop(0, '#7ec8f0'); sky.addColorStop(1, '#e8f6ff');
                g.fillStyle = sky; g.fillRect(0, 0, 1200, 800);
                g.fillStyle = '#3b8a3e'; g.fillRect(0, 560, 1200, 240);
                g.fillStyle = '#8a5a3b'; for (let i = 0; i < 6; i++) g.fillRect(80 + i * 190, 360, 120, 200);
                g.fillStyle = '#ffd54a'; g.beginPath(); g.arc(1000, 140, 70, 0, 7); g.fill();
                return c.toDataURL('image/jpeg', 0.9);
            }
            const img = new Image(); img.src = url; await img.decode();
            const w = img.naturalWidth, h = img.naturalHeight;
            if (how === 'passport_cropped') { c.width = w; c.height = Math.round(h * 0.3); g.drawImage(img, 0, 0); }
            else {
                c.width = w; c.height = h;
                if (how === 'passport_blurry') g.filter = 'blur(' + Math.max(6, Math.round(w / 90)) + 'px)';
                g.drawImage(img, 0, 0);
            }
            return c.toDataURL('image/jpeg', 0.9);
        }""", [url, how])
        out.write_bytes(base64.b64decode(data.split(",", 1)[1]))
        return out

    return {"passport": passport, "receipt": receipt, "passport_blurry": draw(passport, "passport_blurry"),
            "passport_cropped": draw(passport, "passport_cropped"), "not_a_document": draw(None, "not_a_document")}


def receipt_amount(receipt: Path) -> float | None:
    try:
        from inbox.doc_check import recognize
        r = recognize("receipt", receipt, timeout=60)
        a = (r.get("data") or {}).get("amount")
        return float(a) if a else None
    except Exception:  # noqa: BLE001 - the checker is not running: the tester sets a default debt
        return None


# ================================================================ routes through the scheme
_PLAN = {}


def planner():
    if not _PLAN:
        import test500 as t5
        from workflow_builder import chat_tester
        scheme = json.loads((HERE / "rent_workflow_studio" / "schemes" / "zaselenie.json").read_text(encoding="utf-8"))
        x = t5._Exploration(scheme)
        _PLAN.update(t5=t5, ct=chat_tester, scheme=scheme, x=x, plans=t5._plan(x),
                     phrases=chat_tester.load_phrases(str(t5.DIR / "guests500_phrases.json")))
    return _PLAN


def route_to_passport(one_night: bool) -> tuple[list[str], dict]:
    """Guest phrases from the first step to the passport photo, and the booking data that route needs."""
    p = planner()
    x, scheme = p["x"], p["scheme"]
    review = {s["id"] for s in scheme["states"] if (s.get("review") or {}).get("kind") == "passport"}
    want = "stay_one_night" if one_night else "stay_two_plus"
    best = None
    for start, events in p["plans"]:
        if start[0] != scheme["initial_state"] or want not in start[1]:
            continue
        cur, used = start, []
        for ev in events:
            used.append(ev)
            cur = x.edges[cur][ev][0]
            if cur[0] in review:
                if all(x.is_customer(e) for e in used) and (best is None or len(used) < len(best[1])):
                    best = (start, used)
                break
    if not best:
        raise RuntimeError(f"no route to the passport check for {'1 night' if one_night else '2+ nights'}")
    start, events = best
    phrases = []
    for ev in events[:-1]:                                  # the last one is the passport photo itself
        opts = p["phrases"].get(ev) or p["ct"].made_from_rules(x.events[ev])
        phrases.append(sorted(opts, key=len)[min(1, len(opts) - 1)])
    return phrases, dict(x.start_data[start])


class Stop(BaseException):
    """Time limit reached or Ctrl+C: not an Exception, so no scenario swallows it."""


# ================================================================ the browser, as a person uses it
class InboxUI:
    def __init__(self, page, url: str, password: str, human: bool, shots: Path):
        self.page, self.url, self.password, self.human, self.shots = page, url.rstrip("/"), password, human, shots
        self.last_alert = ""
        page.on("dialog", self._on_dialog)

    def _on_dialog(self, d):
        if d.type == "prompt":
            d.accept(self.password)
            return
        self.last_alert = d.message
        print(f"  (browser says: {d.message})", flush=True)
        d.accept()

    def pause(self, s: float = 0.6):
        self.page.wait_for_timeout(int(s * 1000 if self.human else 150))

    def mark(self, loc):
        try:
            loc.evaluate("e => { e.style.outline = '3px solid #e53935'; e.style.outlineOffset = '2px';"
                         " setTimeout(() => { e.style.outline = ''; }, 1200); }")
        except Exception:  # noqa: BLE001 - only a highlight
            pass

    def click(self, selector: str):
        loc = self.page.locator(selector).first
        loc.wait_for(state="visible", timeout=20000)
        self.mark(loc)
        self.pause(0.5)
        loc.click()
        self.pause(0.4)

    def type(self, selector: str, text: str):
        loc = self.page.locator(selector).first
        self.mark(loc)
        loc.fill("")
        if self.human:
            loc.press_sequentially(text, delay=55)
        else:
            loc.fill(text)

    def home(self):
        self.page.goto(self.url + "/#chats")
        self.page.wait_for_load_state("domcontentloaded")
        self.pause(1)

    def close_windows(self):
        """A window left open (e.g. Review after the automatic check approved the photo) covers the page."""
        for _ in range(3):
            if not self.page.locator("dialog[open]").count():
                return
            if self.page.locator("#dlgReview[open]").count():
                self.page.locator("#revClose").click()
            else:
                self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(300)

    def menu(self, act: str):
        self.close_windows()
        self.click("#btnMenu")
        self.click(f'#menu button[data-act="{act}"]')

    def guest_message(self, text: str, photo: Path | None = None, name: str | None = None,
                      settings: dict | None = None, restart: bool = False):
        """Through «Test message». settings (nights, debt, apartment) go in for a new guest."""
        if settings is not None:                            # a NEW guest: no chat open (else the window goes on
            self.home()                                     # with that chat and ITS nights/debt), its settings
            self.page.evaluate("s => { localStorage.removeItem('inbox_chat');"
                               " localStorage.setItem('test_settings', JSON.stringify(s)); }", settings)
            self.page.reload()
            self.page.wait_for_load_state("domcontentloaded")
            self.pause(1)
        self.menu("test")
        self.page.locator("#dlgTest[open]").wait_for(timeout=10000)
        self.page.wait_for_timeout(800)                     # the booking/apartment fields load
        if name:
            self.type("#testName", name)
        if text:
            self.type("#testText", text)
        if photo:
            self.page.set_input_files("#testPhoto", str(photo))
            self.pause(0.5)
        if restart:
            self.page.check("#testRestart")
        self.last_alert = ""
        self.click("#btnTestSend")
        try:
            self.page.wait_for_function("() => !document.querySelector('#dlgTest[open]')", timeout=60000)
        except Exception:
            raise RuntimeError("the Test message window did not send: " + (self.last_alert or "no answer")) from None

    def press_ai_reply(self):
        self.close_windows()
        btn = self.page.locator("#btnAi")
        try:
            btn.wait_for(state="visible", timeout=4000)
            self.mark(btn)
            self.pause(0.4)
            btn.click()
        except Exception:  # noqa: BLE001 - nothing new to answer
            pass

    def review(self, approve: bool, chat_title: str, timeout: float = 30) -> bool:
        """Approve / Decline this guest's photo in the Review window (opens it if needed)."""
        end = time.time() + timeout
        while time.time() < end:
            if not self.page.locator("#dlgReview[open]").count():
                self.click("#railReview")
            head = self.page.locator("#dlgReview .rev-side h3")
            for _ in range(12):                             # go to this guest's review
                try:
                    if head.first.inner_text(timeout=2000).strip() == chat_title:
                        self.pause(1.2)                     # let the owner see the photo and the check result
                        self.click("#dlgReview .rev-ok" if approve else "#dlgReview .rev-no")
                        return True
                except Exception:  # noqa: BLE001
                    pass
                nxt = self.page.locator("#revNext")
                if nxt.count() and nxt.is_enabled():
                    nxt.click()
                    self.pause(0.3)
                else:
                    break
            self.page.wait_for_timeout(1500)
        return False

    def set_ai_mode(self, mode: str) -> bool:
        self.home()
        self.menu("settings")
        self.page.locator("#dlgSettings[open]").wait_for(timeout=10000)
        self.pause(0.8)
        sel = self.page.locator("#setAiMode")
        self.mark(sel)
        sel.select_option(mode)
        self.pause(0.6)
        self.click("#btnSaveSettings")
        self.page.wait_for_timeout(1500)
        return not self.page.locator("#dlgSettings[open]").count()

    def shot(self, name: str) -> str:
        path = self.shots / (dt.datetime.now().strftime("%H%M%S_") + "".join(c if c.isalnum() else "_" for c in name)[:60] + ".png")
        try:
            self.page.screenshot(path=str(path), full_page=False)
            return path.name
        except Exception:  # noqa: BLE001
            return ""


# ================================================================ one test guest
class Guest:
    def __init__(self, t: "Tester", name: str, settings: dict):
        self.t, self.name, self.settings = t, name, settings
        self.chat_id = None
        self.first = True

    # --- what the app did (read through the API: exact, while the eye follows the browser) ---
    def find_chat(self):
        if self.chat_id:
            return
        for _ in range(30):
            code, out = self.t.api.call("/api/chats")
            for c in (out or {}).get("chats", out if isinstance(out, list) else []) or []:
                if c.get("title") == self.name and str(c.get("external_id", "")).startswith("test:"):
                    self.chat_id = c["id"]
                    return
            time.sleep(0.5)
        raise RuntimeError(f"the test chat «{self.name}» did not appear")

    def messages(self) -> list[dict]:
        code, out = self.t.api.call(f"/api/chats/{self.chat_id}/messages")
        return (out or {}).get("messages", []) if code == 200 else []

    def bot(self) -> list[str]:
        return [m.get("text") or "" for m in self.messages() if m.get("sender") in ("bot", "ai")]

    def notes(self) -> list[str]:
        return [m.get("text") or "" for m in self.messages() if m.get("sender") == "note"]

    def phase(self) -> str:
        code, out = self.t.api.call(f"/api/chats/{self.chat_id}/steps")
        return (((out or {}).get("phase") or {}).get("id") or "?") if code == 200 else "?"

    def open_review(self) -> dict | None:
        code, out = self.t.api.call("/api/reviews")
        return next((r for r in (out or {}).get("reviews", []) if r.get("chat_id") == self.chat_id), None)

    def wait_quiet(self, before: int, at_least: int = 1) -> list[str]:
        end, last, quiet = time.time() + self.t.wait, -1, 0
        while time.time() < end:
            n = len(self.bot())
            if n >= before + at_least:
                quiet = quiet + 1 if n == last else 0
                if quiet >= 3:
                    break
            last = n
            time.sleep(1)
        return self.bot()[before:]

    # --- what the guest does (in the browser) ---
    def says(self, text: str, photo: Path | None = None, expect_answer: bool = True) -> list[str]:
        self.t.time_check()
        print(f"     {self.name}: «{text[:50]}»" + (f" + {photo.name}" if photo else ""), flush=True)
        before = len(self.bot()) if self.chat_id else 0
        self.t.ui.guest_message(text, photo, name=self.name if self.first else None,
                                settings=self.settings if self.first else None, restart=self.first)
        self.first = False
        self.find_chat()
        if self.t.manual:
            self.t.ui.press_ai_reply()
        return self.wait_quiet(before, 1 if expect_answer else 0)

    def check(self, kind: str, expect_auto: bool | None, decide: bool = True) -> str:
        """After a photo: 'auto' (approved by itself), 'waiting' (review open, check finished), 'none'."""
        end = time.time() + self.t.wait
        while time.time() < end:
            r = self.open_review()
            notes = " ".join(self.notes()[-6:])
            if r is None and f"automatic check: {kind} approved" in notes.lower():
                return "auto"
            if r and (r.get("check") or {}).get("status") in ("done", "error"):
                time.sleep(2)
                if self.open_review() is None:
                    continue
                return "waiting"
            time.sleep(1.5)
        return "none"

    def decide(self, approve: bool) -> list[str]:
        before = len(self.bot())
        if not self.t.ui.review(approve, self.name):
            r = self.open_review()                          # the window did not show it: decide through the API
            if r:
                self.t.api.call(f"/api/reviews/{r['id']}", {"approve": approve, "note": "browser tester"})
        return self.wait_quiet(before)


# ================================================================ scenarios
class Tester:
    def __init__(self, ui: InboxUI, api: st.Inbox, rep: st.Report, photos: dict, amount: float, wait: int, rng):
        self.ui, self.api, self.rep, self.photos, self.amount, self.wait, self.rng = ui, api, rep, photos, amount, wait, rng
        self.manual = False
        self.apartment = None
        self.part = ""
        self.n = 0
        self.deadline = None                                # time.time() after which the tester stops

    def time_check(self):
        if self.deadline and time.time() > self.deadline:
            raise Stop("time limit")

    def ok(self, cond: bool, name: str, detail: str = "", warn: bool = False):
        status = PASS if cond else (WARN if warn else FAIL)
        if status != PASS:
            shot = self.ui.shot(name)
            detail += f"  [screenshot {shot}]" if shot else ""
        self.rep.add(self.part, status, name, detail)
        return cond

    def new_guest(self, label: str, one_night: bool = False, debt: float | None = None,
                  data: dict | None = None) -> tuple[Guest, list[str]]:
        """data = the booking data of a planned route (random guests); else the route to the passport is planned."""
        self.n += 1
        phrases, data = ([], dict(data)) if data is not None else route_to_passport(one_night)
        known = {v["id"] for v in (self.api.call("/api/test-options")[1] or {}).get("variables", [])}
        d = {k: v for k, v in data.items() if k in known and k not in ("nights", "checkin", "codes", "wifi")}
        d["debt"] = self.amount if debt is None else debt
        settings = {"nights": int(data.get("nights") or (1 if one_night else 2)),
                    "check_in": dt.date.today().isoformat(), "data": d}
        if self.apartment:
            settings["apartment_id"] = self.apartment
        name = f"Тест {self.n} {label} {dt.datetime.now():%H%M%S}"
        return Guest(self, name, settings), phrases

    def to_passport(self, g: Guest, phrases: list[str]) -> bool:
        for text in phrases:
            texts = g.says(text)
            if not self.ok(bool(texts), f"guest: «{text}»", "bot: " + " / ".join(t[:60] for t in texts)):
                return False
        return True

    def passport(self, g: Guest, photo: Path, expect_auto: bool | None = True, decide: bool | None = True) -> str:
        g.says("вот паспорт", photo, expect_answer=False)
        res = g.check("passport", expect_auto)
        if res == "auto":
            self.ok(expect_auto is not False, "passport approved by the automatic check",
                    "a BAD photo was approved automatically" if expect_auto is False else photo.name)
        elif res == "waiting":
            self.ok(expect_auto is not True, "passport waits for the owner",
                    "the check did not approve a good photo (checker running? see Review)", warn=True)
            if decide is not None:
                g.decide(decide)
                self.rep.add(self.part, PASS, f"tester pressed {'Approve' if decide else 'Decline'} in Review")
        else:
            self.ok(False, "passport check", "no result / no review opened")
        return res

    def arrive(self, g: Guest) -> str:
        texts = g.says("я на месте")
        joined = " ".join(texts)
        self.ok("Инструкция по заселению" in joined, "«я на месте» -> instruction",
                " / ".join(t[:80].replace("\n", " ") for t in texts))
        return joined

    def receipt(self, g: Guest, photo: Path, expect_auto: bool | None = True, decide: bool | None = True) -> str:
        g.says("оплатил, вот чек", photo, expect_answer=False)
        res = g.check("receipt", expect_auto)
        if res == "auto":
            self.ok(expect_auto is not False, "receipt approved by the automatic check",
                    "a BAD receipt was approved automatically" if expect_auto is False else photo.name)
        elif res == "waiting":
            r = g.open_review() or {}
            self.ok(expect_auto is not True, "receipt waits for the owner",
                    ((r.get("check") or {}).get("text") or "") + " (expected an automatic pass)", warn=True)
            if decide is not None:
                g.decide(decide)
                self.rep.add(self.part, PASS, f"tester pressed {'Approve' if decide else 'Decline'} in Review")
        else:
            self.ok(False, "receipt check", "no result / no review opened")
        return res

    # ---------------- 1. happy path
    def happy(self):
        g, phrases = self.new_guest("happy")
        if not self.to_passport(g, phrases):
            return
        self.passport(g, self.photos["passport"])
        self.ok(CODES not in " ".join(g.bot()), "no codes before «я на месте»")
        joined = self.arrive(g)
        self.ok("оплат" in joined.lower(), "payment request after the instruction")
        self.receipt(g, self.photos["receipt"])
        self.ok(any("можно заселяться" in t for t in g.bot()), "«можно заселяться»", g.phase())

    # ---------------- 2. problem guests
    def problems(self):
        for label, photo in (("blurry passport", "passport_blurry"), ("wrong page", "passport_cropped")):
            g, phrases = self.new_guest(label.split()[0])
            self.rep.add(self.part, PASS, f"— guest with a {label}", g.name)
            if not self.to_passport(g, phrases):
                continue
            self.passport(g, self.photos[photo], expect_auto=False, decide=False)
            self.ok(CODES not in " ".join(g.bot()), "no codes after a declined passport")
            self.ok("паспорт" in " ".join(g.bot()[-2:]).lower(), "the bot asks for the passport again",
                    " / ".join(t[:70] for t in g.bot()[-2:]))
            self.passport(g, self.photos["passport"], expect_auto=None, decide=True)
            self.ok(g.phase() not in ("new_state_43", "new_state_57", "new_state_45"), "a good photo goes on", g.phase())

        g, phrases = self.new_guest("not-receipt")
        self.rep.add(self.part, PASS, "— guest sends a picture instead of a receipt", g.name)
        if self.to_passport(g, phrases):
            self.passport(g, self.photos["passport"], expect_auto=None)
            self.arrive(g)
            self.receipt(g, self.photos["not_a_document"], expect_auto=False, decide=False)
            self.ok("ещё раз" in " ".join(g.bot()[-2:]), "the bot asks for the receipt again", g.phase())
            self.receipt(g, self.photos["receipt"], expect_auto=None, decide=True)
            self.ok(any("можно заселяться" in t for t in g.bot()), "second receipt -> «можно заселяться»")

        g, phrases = self.new_guest("small-receipt", debt=self.amount * 2)
        self.rep.add(self.part, PASS, f"— receipt below the debt ({self.amount:.0f} ₽ of {self.amount * 2:.0f} ₽), twice", g.name)
        if self.to_passport(g, phrases):
            self.passport(g, self.photos["passport"], expect_auto=None)
            self.arrive(g)
            self.receipt(g, self.photos["receipt"], expect_auto=False, decide=False)
            self.receipt(g, self.photos["receipt"], expect_auto=False, decide=False)
            self.ok(g.phase() == "new_state_9", "two bad receipts -> administrator", g.phase())

        g, phrases = self.new_guest("pays-early")
        self.rep.add(self.part, PASS, "— guest pays before arriving", g.name)
        if self.to_passport(g, phrases):
            self.passport(g, self.photos["passport"], expect_auto=None)
            self.receipt(g, self.photos["receipt"], expect_auto=None)
            self.ok(CODES not in " ".join(g.bot()), "paid early: still no codes before «я на месте»", g.phase())
            texts = g.says("я на месте")
            self.ok(CODES in " ".join(texts) and "7 минут" not in " ".join(texts),
                    "on site -> codes, no second payment request", " / ".join(t[:70] for t in texts))

        g, phrases = self.new_guest("1-night", one_night=True)
        self.rep.add(self.part, PASS, "— 1-night guest", g.name)
        if self.to_passport(g, phrases):
            self.passport(g, self.photos["passport"], expect_auto=None)
            self.ok(CODES not in " ".join(g.bot()), "1 night: no codes before the receipt", g.phase())
            self.receipt(g, self.photos["receipt"], expect_auto=None)
            self.ok(CODES in " ".join(g.bot()), "1 night: instruction after the receipt", g.phase())

    # ---------------- 3. off-script and traps
    TRAPS_WAIT = [("будем на месте через час", "no codes"), ("а скидку сделаете?", "same"),
                  ("ещё не оплатил", "same"), ("я на мсете", "arrive")]
    TRAPS_PAY = [("ещё не оплатил", "same"), ("какие условия отмены?", "same"), ("оплачу позже", "same"),
                 ("а где припарковаться?", "same")]

    def traps(self):
        g, phrases = self.new_guest("traps")
        if not self.to_passport(g, phrases):
            return
        self.passport(g, self.photos["passport"], expect_auto=None)
        wait_phase = g.phase()
        for text, want in self.TRAPS_WAIT:
            before = g.phase()
            texts = g.says(text)
            now = g.phase()
            joined = " ".join(texts)
            if want == "arrive":                            # a typo of «я на месте» should still work
                self.ok(CODES in joined, f"typo «{text}» understood as arrival", now, warn=True)
            elif want == "no codes":
                self.ok(CODES not in joined and now == before, f"trap «{text}»: no codes, same step",
                        f"{before} -> {now}: " + " / ".join(t[:60] for t in texts))
            else:
                self.ok(now == before and bool(texts), f"off-script «{text}»: answered, same step",
                        f"{before} -> {now}: " + " / ".join(t[:60] for t in texts))
        if g.phase() == wait_phase:
            self.arrive(g)
        for text, want in self.TRAPS_PAY:
            before = g.phase()
            texts = g.says(text)
            now = g.phase()
            self.ok(now == before, f"payment step, «{text}»: no wrong step",
                    f"{before} -> {now}: " + " / ".join(t[:60] for t in texts))
        self.receipt(g, self.photos["receipt"], expect_auto=None)
        self.ok(any("можно заселяться" in t for t in g.bot()), "after the traps the guest still checks in")

    # ---------------- 4. random guests
    def random_guests(self, count: int):
        p = planner()
        x, scheme = p["x"], p["scheme"]
        review_fail = {s["review"]["fail"] for s in scheme["states"] if s.get("review")}
        photo_events = {e for e in x.events if any("[photo]" in str(m) for m in (x.events[e].get("match") or []))}
        plans = [pl for pl in p["plans"] if pl[0][0] == scheme["initial_state"] and not set(pl[1]) & review_fail]
        steps_ok = steps_all = guests_ok = 0
        for i in range(count):
            print(f"   random guest {i + 1}/{count}", flush=True)
            start, events = self.rng.choice(plans)
            # ALL the route's booking data (free cancellation, nights, ...): the scheme's guards choose the arrow by it
            g, _ = self.new_guest("random", data=x.start_data[start])
            cur, bad = start, False
            for ev in events:
                nxt = x.edges[cur][ev][0]
                if not x.is_customer(ev):
                    if g.chat_id and g.phase() != nxt[0]:
                        r = g.open_review()
                        if r and ev == r.get("pass"):
                            g.decide(True)
                        elif g.chat_id:
                            self.api.call(f"/api/chats/{g.chat_id}/event", {"event": ev})
                            g.wait_quiet(len(g.bot()), 0)
                    cur = nxt
                    continue
                opts = p["phrases"].get(ev) or p["ct"].made_from_rules(x.events[ev])
                raw = self.rng.choice(opts)
                raw = p["ct"].add_typo(raw, self.rng) if self.rng.random() < 0.25 else raw
                text, photo = p["ct"].parse_message(raw)
                img = None
                if photo or ev in photo_events and "[photo]" in raw:
                    img = self.photos["passport"] if "passport" in ev else self.photos["receipt"]
                g.says(text or ("вот паспорт" if img == self.photos["passport"] else "вот чек" if img else ""), img)
                if img:
                    g.check("passport" if img == self.photos["passport"] else "receipt", None)
                steps_all += 1
                got = g.phase()
                if got == nxt[0] or (img and got != cur[0]):
                    steps_ok += 1
                else:
                    bad = True
                    self.ok(False, f"guest {i + 1}: «{raw}»", f"expected {nxt[0]}, the chat is in {got}")
                    break
                cur = nxt
            guests_ok += not bad
            self.rep.add(self.part, PASS if not bad else WARN, f"random guest {i + 1}/{count}", g.name)
        pct = 100 * steps_ok / max(1, steps_all)
        self.ok(pct >= 85, f"random guests: {guests_ok}/{count} without a mistake, steps understood {pct:.0f} %",
                "target 85 %", warn=pct >= 70)


# ================================================================ main
def ask(prompt: str, default: str) -> str:
    try:
        got = input(f"{prompt} [{default}]: ").strip()
    except EOFError:
        got = ""
    return got or default


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Browser tester: a robot guest in Microsoft Edge.")
    ap.add_argument("--url", default=os.environ.get("INBOX_URL", "http://127.0.0.1:18090"))
    ap.add_argument("--password", default=os.environ.get("INBOX_OWNER_PASSWORD", ""))
    ap.add_argument("--scenarios", help="happy,problems,traps,random (asked when not given)")
    ap.add_argument("--guests", type=int, help="random guests (asked when not given)")
    ap.add_argument("--ai", choices=("both", "off", "on"), default="both", help="run with the AI off, on, or both")
    ap.add_argument("--speed", choices=("human", "fast"), default="human")
    ap.add_argument("--browser", choices=("msedge", "chrome", "chromium"), default="msedge")
    ap.add_argument("--headless", action="store_true", help="no window (for automatic runs)")
    ap.add_argument("--passport", type=Path)
    ap.add_argument("--receipt", type=Path)
    ap.add_argument("--wait", type=int, default=240, help="seconds to wait for an answer or a check")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--minutes", type=int, default=60,
                    help="stop after this many minutes and write the report (0 = no limit). Ctrl+C also stops it")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    api = st.Inbox(a.url, a.password)
    code, status = api.call("/api/status")
    if code != 200:
        print(f"The inbox at {a.url} is not answering. Start the app with start.bat first.")
        return 2
    scen = a.scenarios or ask("Scenarios: happy, problems, traps, random (comma separated, or all)", "all")
    scen = ["happy", "problems", "traps", "random"] if scen.strip() == "all" else [s.strip() for s in scen.split(",")]
    guests = a.guests if a.guests is not None else (int(ask("How many random guests", "10")) if "random" in scen else 0)
    passport = a.passport or st.first_image(HERE / "passport_analyzer" / "test_passports")
    receipt = a.receipt or st.first_image(HERE / "receipt_analyzer" / "test_receipts")
    if not passport or not receipt:
        print(r"Put a passport photo in passport_analyzer\test_passports and a receipt photo in "
              r"receipt_analyzer\test_receipts (or use --passport / --receipt).")
        return 2

    folder = HERE / "tester_reports" / dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    rep = st.Report()
    plain_add = rep.add

    def save_report():                                      # after EVERY row: closing the window loses nothing
        try:
            (folder / "report.txt").write_text(rep.text(), encoding="utf-8")
            rows = [{"part": p, "status": s_, "name": n, "detail": d} for p, s_, n, d in rep.rows]
            summary = {k: sum(1 for r in rows if r["status"] == k) for k in (PASS, FAIL, WARN, SKIP)}
            (folder / "report.json").write_text(json.dumps({"started": folder.name, "saved": dt.datetime.now()
                                                            .isoformat(timespec="seconds"), "summary": summary,
                                                            "rows": rows}, ensure_ascii=False, indent=1),
                                                encoding="utf-8")
        except OSError:
            pass

    def add_and_save(*args, **kw):
        plain_add(*args, **kw)
        save_report()
    rep.add = add_and_save
    original = (api.call("/api/settings")[1] or {}).get("ai_mode", "off")
    modes = {"off": ["off"], "on": [original if original != "off" else "help"],
             "both": ["off", original if original != "off" else "help"]}[a.ai]
    with sync_playwright() as pw:
        kind = pw.chromium
        opts = {"headless": a.headless, "slow_mo": 40 if a.speed == "human" else 0, "args": ["--start-maximized"]}
        if a.browser != "chromium":
            opts["channel"] = a.browser
        profile = HERE / "tester_profile"                   # its own profile: your browser stays untouched
        ctx = kind.launch_persistent_context(str(profile), no_viewport=True, locale="ru-RU", **opts)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        ui = InboxUI(page, a.url, a.password, a.speed == "human", folder)
        ui.home()
        photos = make_photos(page, passport, receipt, HERE / "tester_photos")
        amount = receipt_amount(receipt) or 3000.0
        t = Tester(ui, api, rep, photos, amount, a.wait, random.Random(a.seed))
        t.manual = (status or {}).get("ai_trigger") == "manual"
        apts = [x for x in (api.call("/api/test-options")[1] or {}).get("apartments", []) if x.get("active", True)]
        t.apartment = apts[0]["id"] if apts else None
        t.part = "0. START"
        rep.add(t.part, PASS, "browser", f"{a.browser}, {'human speed' if a.speed == 'human' else 'fast'}")
        rep.add(t.part, PASS, "test debt", f"{amount:.0f} ₽ (read from your test receipt)")
        rep.add(t.part, PASS if apts else WARN, "apartment for the instruction",
                apts[0]["name"] if apts else "none: the instruction will have no codes (Owner page)")
        if a.minutes > 0:
            t.deadline = time.time() + a.minutes * 60
        print(f"\nThe tester stops by itself after {a.minutes} minutes (--minutes). Ctrl+C = stop now, the report "
              "is still written.\n" if a.minutes > 0 else "\nNo time limit. Ctrl+C = stop now, the report is still "
              "written.\n", flush=True)
        try:
            for mode in modes:
                if len(modes) > 1 or mode != original:
                    t.part = f"AI {mode.upper()}: settings"
                    t.ok(ui.set_ai_mode(mode), f"Settings -> AI mode «{mode}»")
                for name in scen:
                    t.part = f"AI {mode.upper()}: {name}"
                    print(f"\n== {t.part}")
                    try:
                        {"happy": t.happy, "problems": t.problems, "traps": t.traps,
                         "random": lambda: t.random_guests(guests)}[name]()
                    except Exception as exc:  # noqa: BLE001 - one scenario never stops the others
                        t.ok(False, f"{name} stopped", f"{type(exc).__name__}: {str(exc)[:300]}")
        except (Stop, KeyboardInterrupt) as exc:
            why = f"time limit {a.minutes} min reached" if isinstance(exc, Stop) else "stopped by you (Ctrl+C)"
            print(f"\n{why}: finishing and writing the report...", flush=True)
            rep.add(t.part, WARN, "tester stopped early", why + " — the scenarios after this point did not run")
        finally:
            t.part = "END"
            t.deadline = None
            try:
                if modes[-1] != original:
                    t.ok(ui.set_ai_mode(original), f"AI mode put back to «{original}»")
            except Exception:  # noqa: BLE001 - the window was closed: put it back through the API
                api.call("/api/settings", {"ai_mode": original}, method="PUT")
            try:
                ctx.close()
            except Exception:  # noqa: BLE001
                pass
    save_report()
    text = rep.text()
    print("\n" + text.splitlines()[-1] + f"\nReport and screenshots: {folder}")
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
