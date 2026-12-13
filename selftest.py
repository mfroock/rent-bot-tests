"""SELF-TEST of the whole app on this computer:  selftest.bat   (or: python selftest.py [options])

  1. SERVICES   the inbox, the editor, the RealtyCalendar service, the receipt and passport checkers: running? models
                loaded? Avito connected? (optional --rc-login: log in to RealtyCalendar now)
  2. UNIT TESTS every part's own tests, each with its own Python (venv) as start.bat uses     (--no-unit: skip)
  3. GUEST      a NEW test chat "Selftest HH:MM:SS" on the RUNNING inbox, like a real guest from «Здравствуйте»:
                booking messages -> passport photo -> automatic passport check -> «я на месте» -> instruction with
                codes -> payment -> receipt photo -> automatic receipt check -> «можно заселяться»   (--no-guest: skip)
                Test chats never send anything to Avito/Telegram/WhatsApp. A check that waits for the owner is
                approved by this test (it says so in the report). Photos: the first image in
                passport_analyzer\\test_passports and receipt_analyzer\\test_receipts, or --passport / --receipt.

Start the app first (start.bat), then run selftest.bat. The report is printed and saved in selftest_reports\\.
Owner password (if you set one): --password ... or INBOX_OWNER_PASSWORD in settings.bat.
Engineer password (if you set one; the guest test uses test chats): --engineer-password ... or INBOX_ENGINEER_PASSWORD.
Exit code 0 = everything passed.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import random
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import start  # noqa: E402  (ports and the venv pickers start.bat uses)

STUDIO = HERE / "rent_workflow_studio"
IMAGES = (".jpg", ".jpeg", ".png", ".webp")
PASS, FAIL, WARN, SKIP = "PASS", "FAIL", "WARN", "SKIP"


class Report:
    def __init__(self):
        self.rows: list[tuple[str, str, str, str]] = []

    def add(self, part: str, status: str, name: str, detail: str = "") -> None:
        self.rows.append((part, status, name, detail))
        mark = {"PASS": "✓", "FAIL": "✗", "WARN": "!", "SKIP": "-"}[status]
        print(f"  {mark} {status:4} {name}" + (f" — {detail}" if detail else ""), flush=True)

    @property
    def failed(self) -> int:
        return sum(1 for r in self.rows if r[1] == FAIL)

    def text(self) -> str:
        out = [f"SELF-TEST {dt.datetime.now():%Y-%m-%d %H:%M}", ""]
        part = None
        for p, status, name, detail in self.rows:
            if p != part:
                out += ["", p]
                part = p
            out.append(f"  {status:4}  {name}" + (f" — {detail}" if detail else ""))
        n = lambda s: sum(1 for r in self.rows if r[1] == s)  # noqa: E731
        out += ["", f"RESULT: {n(PASS)} passed, {n(FAIL)} failed, {n(WARN)} warnings, {n(SKIP)} skipped"]
        return "\n".join(out)


# ---------------------------------------------------------------- HTTP
class Inbox:
    def __init__(self, url: str, password: str = "", engineer_password: str = ""):
        self.url, self.password, self.engineer_password = url.rstrip("/"), password, engineer_password

    def call(self, path: str, body=None, method: str | None = None, timeout: float = 30):
        headers = {"Content-Type": "application/json"}
        if self.password:
            headers["X-Owner-Password"] = urllib.parse.quote(self.password)
        if self.engineer_password:                       # test chats are engineer mode (operator_chat/inbox/engineer.py)
            headers["X-Engineer-Password"] = urllib.parse.quote(self.engineer_password)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, headers=headers,
                                     method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read().decode("utf-8") or "null")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "null")
            except ValueError:
                return exc.code, None
        except (urllib.error.URLError, OSError):         # not running / refused / timed out: callers see "not 200"
            return 0, None


def get_json(url: str, timeout: float = 5):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "null")
    except Exception as exc:  # noqa: BLE001 - reported
        return {"_error": str(exc)}


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


# ---------------------------------------------------------------- 1. services
def check_services(rep: Report, inbox: Inbox, rc_login: bool) -> bool:
    part = "1. SERVICES"
    code, st = inbox.call("/api/status")
    if code != 200:
        rep.add(part, FAIL, "inbox", f"{inbox.url} is not answering — start start.bat first")
        return False
    rep.add(part, PASS, "inbox", f"{inbox.url}, scheme «{st.get('scheme')}», AI {st.get('ai_mode')}, "
                                 f"trigger {st.get('ai_trigger')}")
    avito = str(st.get("avito") or "")
    rep.add(part, WARN if avito.startswith("off") or "error" in avito.lower() else PASS, "Avito", avito or "?")
    rep.add(part, PASS if port_open(start.EDITOR_PORT) else WARN, "editor", f"port {start.EDITOR_PORT}")
    code, rc = inbox.call("/api/realty/status")
    rep.add(part, PASS if code == 200 and rc.get("ok") else WARN, "RealtyCalendar service",
            (rc or {}).get("status", f"HTTP {code}"))
    if rc_login:
        code, lg = inbox.call("/api/keys/test", {"what": "realty"}, timeout=170)
        rep.add(part, PASS if code == 200 and lg.get("ok") else FAIL, "RealtyCalendar login",
                (lg or {}).get("message") or (lg or {}).get("error") or f"HTTP {code}")
    for name, port in (("receipt checker", start.RECEIPTS_PORT), ("passport checker", start.PASSPORTS_PORT)):
        h = get_json(f"http://127.0.0.1:{port}/health")
        if "_error" in h:
            rep.add(part, WARN, name, f"port {port} not answering: the guest test will wait for the owner instead")
        elif not h.get("model_loaded"):
            rep.add(part, WARN, name, "running, models not loaded" + (f": {h.get('load_error')}" if h.get("load_error") else ""))
        else:
            rep.add(part, PASS, name, f"port {port}, models loaded")
    code, s = inbox.call("/api/settings")
    r = ((s or {}).get("reviews") or {}) if code == 200 else {}
    rep.add(part, PASS, "automatic checks", f"passport {'on' if r.get('passport_check', True) else 'OFF'}, receipt "
                                            f"{'on' if r.get('receipt_check', True) else 'OFF'}, approve by itself "
                                            f"{'on' if r.get('auto_approve', True) else 'OFF'}")
    return True


# ---------------------------------------------------------------- 2. unit tests
def unit_tests(rep: Report, timeout: int) -> None:
    part = "2. UNIT TESTS"
    win = os.name == "nt"
    rc_py = start.venv_python(HERE / "rc-bot", win)
    suites = [
        ("inbox (operator_chat)", HERE / "operator_chat", sys.executable,
         ["-m", "unittest", "discover", "-s", "tests", "-t", "."]),
        ("scheme editor (rent_workflow_studio)", STUDIO, sys.executable,
         ["-m", "unittest", "discover", "-s", "workflow_builder/tests", "-t", "."]),
        ("RealtyCalendar service (rc-bot)", HERE / "rc-bot", str(rc_py) if Path(rc_py).is_file() else sys.executable,
         ["-m", "unittest", "test_debt_parsing", "test_cancel_terms", "test_login_check"]),
        ("receipt checker", HERE / "receipt_analyzer", start.pick_receipts_python(HERE / "receipt_analyzer"),
         ["-m", "pytest", "-q", "tests"]),
        ("passport checker", HERE / "passport_analyzer", start.pick_passports_python(HERE / "passport_analyzer"),
         ["-m", "pytest", "-q", "tests"]),
    ]
    for name, folder, python, args in suites:
        if not folder.is_dir():
            rep.add(part, SKIP, name, f"no folder {folder.name}")
            continue
        if isinstance(python, tuple):                      # start.py's pickers: (python or None, why)
            python, why = python[0], python[1] if len(python) > 1 else ""
            if not python:
                rep.add(part, SKIP, name, str(why)[:200])
                continue
        print(f"  … {name}", flush=True)
        t0 = time.time()
        try:
            p = subprocess.run([str(python or sys.executable), *args], cwd=folder, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            rep.add(part, FAIL, name, f"still running after {timeout} s")
            continue
        out = (p.stdout or "") + (p.stderr or "")
        last = [ln for ln in out.splitlines() if ln.strip()]
        summary = next((ln for ln in reversed(last) if ln.startswith(("Ran ", "OK", "FAILED")) or " passed" in ln
                        or " failed" in ln), last[-1] if last else "")
        ran = next((ln for ln in last if ln.startswith("Ran ")), "")
        detail = f"{(ran + ' · ') if ran else ''}{summary} ({time.time() - t0:.0f} s)"
        if p.returncode == 0:
            rep.add(part, PASS, name, detail)
        elif "No module named pytest" in out or "No module named" in out and "pytest" in out:
            rep.add(part, SKIP, name, "pytest is not installed in its venv")
        else:
            bad = [ln for ln in last if ln.startswith(("FAIL:", "ERROR:", "FAILED "))][:5]
            rep.add(part, FAIL, name, detail + ("\n        " + "\n        ".join(bad) if bad else ""))


# ---------------------------------------------------------------- 3. a guest from the first message
def route_to_passport() -> tuple[list[tuple[str, str]], dict]:
    """[(kind, text-or-event)] from the scheme's first step to its passport check, and the test chat's booking
    (nights, ...), planned from the scheme itself (the same planner as tools/test500.py)."""
    sys.path[:0] = [str(STUDIO), str(STUDIO / "tools")]
    import test500 as t5  # noqa: E402
    from workflow_builder import chat_tester  # noqa: E402
    scheme = json.loads((STUDIO / "schemes" / "zaselenie.json").read_text(encoding="utf-8"))
    review = {s["id"] for s in scheme["states"] if (s.get("review") or {}).get("kind") == "passport"}
    x = t5._Exploration(scheme)
    phrases = chat_tester.load_phrases(str(t5.DIR / "guests500_phrases.json"))
    rng = random.Random(7)
    best = None
    for start_, events in t5._plan(x):
        if start_[0] != scheme["initial_state"] or "stay_two_plus" not in start_[1]:
            continue
        cur, steps = start_, []
        for ev in events:
            steps.append(ev)
            cur = x.edges[cur][ev][0]
            if cur[0] in review:
                if best is None or len(steps) < len(best[1]):
                    best = (start_, list(steps))
                break
    if not best:
        raise RuntimeError("the scheme has no way from the first step to a passport check for 2+ nights")
    start_, events = best
    out = []
    for ev in events:
        if x.is_customer(ev):
            opts = phrases.get(ev) or chat_tester.made_from_rules(x.events[ev])
            out.append(("guest", sorted(opts, key=len)[min(1, len(opts) - 1)] if ev != "passport_sent" else "[photo]"))
        else:
            out.append(("step", ev))
    data = x.start_data[start_]
    return out, {"nights": int(data.get("nights") or 2)}


def first_image(folder: Path) -> Path | None:
    files = sorted(p for p in folder.glob("*") if p.suffix.lower() in IMAGES) if folder.is_dir() else []
    return files[0] if files else None


def data_url(path: Path) -> str:
    kind = {".jpg": "jpeg", ".jpeg": "jpeg"}.get(path.suffix.lower(), path.suffix.lower().lstrip("."))
    return f"data:image/{kind};base64," + base64.b64encode(path.read_bytes()).decode()


class Guest:
    def __init__(self, inbox: Inbox, rep: Report, name: str, wait: int):
        self.inbox, self.rep, self.name, self.wait = inbox, rep, name, wait
        self.chat_id = None
        self.manual = False

    def say(self, text: str, image: Path | None = None, settings: dict | None = None, restart: bool = False):
        body = {"channel": "test", "name": self.name, "text": text}
        if image:
            body["image"] = data_url(image)
        if settings is not None:
            body["settings"] = settings
        if restart:
            body["restart"] = True
        before = self.count_bot()
        code, out = self.inbox.call("/api/test-message", body, timeout=60)
        if code != 200:
            raise RuntimeError(f"test message refused: HTTP {code} {out}")
        self.chat_id = out["message"]["chat_id"]
        if self.manual:
            self.inbox.call(f"/api/chats/{self.chat_id}/ai", {})
        return self.wait_bot(before)

    def messages(self) -> list[dict]:
        if not self.chat_id:
            return []
        code, out = self.inbox.call(f"/api/chats/{self.chat_id}/messages")
        return (out or {}).get("messages", out) if code == 200 and isinstance(out, (dict, list)) else []

    def count_bot(self) -> int:
        return sum(1 for m in self.messages() if m.get("sender") in ("bot", "ai"))

    def wait_bot(self, before: int, at_least: int = 1) -> list[str]:
        """The bot's new texts, once it has answered and gone quiet for a moment."""
        end, last, quiet = time.time() + self.wait, None, 0
        while time.time() < end:
            msgs = [m for m in self.messages() if m.get("sender") in ("bot", "ai")]
            if len(msgs) >= before + at_least:
                if last == len(msgs):
                    quiet += 1
                    if quiet >= 3:
                        return [m.get("text") or "" for m in msgs[before:]]
                else:
                    quiet = 0
                last = len(msgs)
            time.sleep(1)
        return [m.get("text") or "" for m in [m for m in self.messages() if m.get("sender") in ("bot", "ai")][before:]]

    def phase(self) -> str:
        code, out = self.inbox.call(f"/api/chats/{self.chat_id}/steps")
        return (((out or {}).get("phase") or {}).get("id") or "?") if code == 200 else "?"

    def notes(self) -> list[str]:
        return [m.get("text") or "" for m in self.messages() if m.get("sender") == "note"]

    def review(self) -> dict | None:
        code, out = self.inbox.call("/api/reviews")
        return next((r for r in (out or {}).get("reviews", []) if r.get("chat_id") == self.chat_id), None) \
            if code == 200 else None

    def through_check(self, kind: str, part: str) -> bool:
        """Wait for the automatic check of the photo just sent. Approved by itself = PASS; waiting for the owner =
        WARN and approved here (so the test goes on). True when the chat went on."""
        end = time.time() + self.wait
        before_bot = self.count_bot()
        while time.time() < end:
            r = self.review()
            if r is None:                                   # no open review: approved by itself (or never opened)
                note = next((n for n in reversed(self.notes()) if n.startswith(("Automatic check:", "Owner review:"))), "")
                if kind in note.lower():
                    text = next((n for n in reversed(self.notes()) if n.startswith(kind.capitalize() + " check")), "")
                    self.rep.add(part, PASS, f"{kind} checked and approved automatically", text)
                    self.wait_bot(before_bot)
                    return True
            else:
                c = r.get("check") or {}
                if c.get("status") in ("done", "error"):
                    time.sleep(2)
                    if self.review() is None:
                        continue                            # approved itself meanwhile
                    status = WARN
                    self.rep.add(part, status, f"{kind} check did not approve by itself",
                                 (c.get("text") or "no result") + " — approved by the self-test so the test goes on")
                    code, out = self.inbox.call(f"/api/reviews/{r['id']}", {"approve": True, "note": "self-test"})
                    if code != 200:
                        self.rep.add(part, FAIL, f"approve the {kind}", f"HTTP {code} {out}")
                        return False
                    self.wait_bot(before_bot)
                    return True
            time.sleep(2)
        r = self.review()
        self.rep.add(part, FAIL, f"{kind} check", "no result in time" + (
            "" if r else " and no review opened (is the chat in a check step? see the chat)"))
        return False


def guest_test(rep: Report, inbox: Inbox, passport: Path | None, receipt: Path | None, wait: int) -> None:
    part = "3. GUEST (test chat)"
    if not passport:
        rep.add(part, SKIP, "guest test", r"no passport photo: put one in passport_analyzer\test_passports or use --passport")
        return
    if not receipt:
        rep.add(part, SKIP, "guest test", r"no receipt photo: put one in receipt_analyzer\test_receipts or use --receipt")
        return
    try:
        route, booking = route_to_passport()
    except Exception as exc:  # noqa: BLE001 - reported
        rep.add(part, FAIL, "route to the passport check", str(exc))
        return
    code, st = inbox.call("/api/status")
    g = Guest(inbox, rep, f"Selftest {dt.datetime.now():%H:%M:%S}", wait)
    g.manual = (st or {}).get("ai_trigger") == "manual"
    code, opts = inbox.call("/api/test-options")
    apts = [a for a in (opts or {}).get("apartments", []) if a.get("active", True)]
    settings = {"nights": booking["nights"], "check_in": dt.date.today().isoformat()}
    if apts:
        settings["apartment_id"] = apts[0]["id"]
    rep.add(part, PASS, "new test chat", f"«{g.name}», {booking['nights']} nights, apartment "
                                        f"«{apts[0].get('name') if apts else 'none (instruction without codes)'}»"
                                        + (", trigger manual: the test presses «AI reply»" if g.manual else ""))
    try:
        first = True
        for kind, value in route:
            if kind == "step":
                inbox.call(f"/api/chats/{g.chat_id}/event", {"event": value})
                g.wait_bot(g.count_bot(), at_least=0)
                continue
            if value == "[photo]":
                break
            texts = g.say(value, settings=settings if first else None, restart=first)
            first = False
            rep.add(part, PASS if texts else FAIL, f"guest: «{value}»",
                    ("bot: " + " / ".join(t[:70] for t in texts)) if texts else "the bot did not answer")
        before = g.count_bot()
        g.say("вот паспорт", image=passport, settings=settings if first else None, restart=first)
        rep.add(part, PASS, "guest sends the passport photo", passport.name)
        if not g.through_check("passport", part):
            return
        texts = [m.get("text") or "" for m in g.messages() if m.get("sender") in ("bot", "ai")][before:]
        joined = " ".join(texts)
        rep.add(part, FAIL if "Коды:" in joined else PASS, "no codes before «я на месте»",
                "bot: " + " / ".join(t[:70] for t in texts[-2:]))
        texts = g.say("я на месте")
        joined = " ".join(texts)
        rep.add(part, PASS if "Инструкция по заселению" in joined else FAIL, "«я на месте» -> instruction",
                " / ".join(t[:90].replace("\n", " ") for t in texts))
        if "Инструкция по заселению" in joined and ("Коды: \n" in joined or joined.rstrip().endswith("Коды:")):
            rep.add(part, WARN, "codes in the instruction", "empty: fill the apartment on the Owner page")
        if "остатка к оплате нет" in joined.lower():
            rep.add(part, SKIP, "payment and receipt", "no debt for this booking: the administrator confirms")
            return
        rep.add(part, PASS if "оплат" in joined.lower() else FAIL, "payment request after the instruction")
        before = g.count_bot()
        g.say("оплатил, вот чек", image=receipt)
        rep.add(part, PASS, "guest sends the receipt photo", receipt.name)
        if not g.through_check("receipt", part):
            return
        texts = [m.get("text") or "" for m in g.messages() if m.get("sender") in ("bot", "ai")][before:]
        joined = " ".join(texts)
        rep.add(part, PASS if "можно заселяться" in joined else FAIL, "«можно заселяться»",
                " / ".join(t[:70] for t in texts[-3:]))
    except Exception as exc:  # noqa: BLE001 - reported with where it stopped
        rep.add(part, FAIL, "guest test stopped", f"{type(exc).__name__}: {exc}")
    finally:
        if g.chat_id:
            rep.add(part, PASS, "test chat left in the inbox for you to look at", f"«{g.name}» (chat {g.chat_id})")


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Self-test of the rent bot on this computer.")
    ap.add_argument("--url", default=os.environ.get("INBOX_URL", "http://127.0.0.1:18090"))
    ap.add_argument("--password", default=os.environ.get("INBOX_OWNER_PASSWORD", ""))
    ap.add_argument("--engineer-password", default=os.environ.get("INBOX_ENGINEER_PASSWORD", ""))
    ap.add_argument("--passport", type=Path, help="a passport photo (main spread)")
    ap.add_argument("--receipt", type=Path, help="a payment receipt photo")
    ap.add_argument("--no-unit", action="store_true", help="skip the unit tests")
    ap.add_argument("--no-guest", action="store_true", help="skip the guest test")
    ap.add_argument("--rc-login", action="store_true", help="also log in to RealtyCalendar now")
    ap.add_argument("--wait", type=int, default=240, help="seconds to wait for each bot answer / check")
    ap.add_argument("--unit-timeout", type=int, default=900)
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    rep = Report()
    inbox = Inbox(a.url, a.password, a.engineer_password)
    print("1. SERVICES")
    up = check_services(rep, inbox, a.rc_login)
    if not a.no_unit:
        print("2. UNIT TESTS (a few minutes)")
        unit_tests(rep, a.unit_timeout)
    if not a.no_guest:
        print("3. GUEST")
        if up:
            guest_test(rep, inbox, a.passport or first_image(HERE / "passport_analyzer" / "test_passports"),
                       a.receipt or first_image(HERE / "receipt_analyzer" / "test_receipts"), a.wait)
        else:
            rep.add("3. GUEST (test chat)", SKIP, "guest test", "the inbox is not running")
    text = rep.text()
    folder = HERE / "selftest_reports"
    folder.mkdir(exist_ok=True)
    path = folder / f"selftest_{dt.datetime.now():%Y%m%d_%H%M%S}.txt"
    path.write_text(text, encoding="utf-8")
    print("\n" + text.splitlines()[-1] + f"\nReport: {path}")
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
