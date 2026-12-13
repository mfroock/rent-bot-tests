"""Document check: the guest's passport or payment receipt photo goes to its checker service.

  passport -> passport_analyzer (RussianDocsOCR), POST <INBOX_PASSPORTS_URL>/api/v1/passport/recognize  (port 8002)
  receipt  -> receipt_analyzer (Tesseract OCR),   POST <INBOX_RECEIPTS_URL>/api/v1/receipt/recognize   (port 8000)

When a chat has an open owner review (reviews.py) and a guest photo that was not checked yet, the newest photo is
sent to the checker in a background thread (the OCR takes seconds; the chat goes on):

  - the result is kept on the review: the Review window shows it (what was read, why it failed);
  - a short note goes into the chat (no passport numbers in it);
  - with reviews.auto_approve on, a clean pass approves the review by itself (the phase's "passed" arrow of the
    scheme, the same as the owner's Approve); anything else waits for the owner. The checker down = the owner decides.

Clean passport: main page, all key fields read, no screen/print/fake signs.
Clean receipt: a payment that went through, amount read and at least the guest's debt (RealtyCalendar), and not an
old receipt (date, when read, at most RECEIPT_MAX_AGE_DAYS back). Debt unknown = the owner checks the amount.

Settings: reviews.passport_check, reviews.receipt_check (on/off), reviews.auto_approve.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import realty as rc

SERVICES = {
    "passport": {"url": os.environ.get("INBOX_PASSPORTS_URL", "http://127.0.0.1:8002"),
                 "path": "/api/v1/passport/recognize", "name": "passport checker"},
    "receipt": {"url": os.environ.get("INBOX_RECEIPTS_URL", "http://127.0.0.1:8000"),
                "path": "/api/v1/receipt/recognize", "name": "receipt checker"},
}
TIMEOUT = 180                   # first call after start may wait for the models
RECEIPT_MAX_AGE_DAYS = 3
AMOUNT_SLACK = 1.0              # roubles: rounding on the receipt

# warnings that mean "maybe not a real passport in the guest's hands": never approved by the machine
RISKY = ("screen_photo_suspected", "printed_copy_suspected", "low_confidence", "field_mismatch:", "quality_reject:")
ERRORS = {"not_main_passport": "this is not the main page of a Russian passport (another page or another document)",
          "incomplete_fields": "some fields could not be read",
          "unreadable_image": "the photo could not be read",
          "not_a_receipt": "this is not a payment receipt",
          "operation_rejected": "the payment was rejected",
          "amount_not_found": "the amount could not be read"}
WARNINGS = {"glare_detected": "glare", "blur_detected": "blurry", "screen_photo_suspected": "photo of a screen",
            "printed_copy_suspected": "printed copy", "low_confidence": "not sure it is a passport"}
FIELDS = {"last_name": "surname", "first_name": "name", "series": "series", "number": "number",
          "birth_date": "birth date"}
SETTING = {"passport": "passport_check", "receipt": "receipt_check"}


class CheckError(Exception):
    """The checker could not be asked (not started, models not loaded, timeout)."""


def _mime(path: Path) -> str:
    ext = path.suffix.lstrip(".").lower()
    return "application/pdf" if ext == "pdf" else f"image/{ext.replace('jpg', 'jpeg') or 'jpeg'}"


def recognize(kind: str, path: Path, timeout: float = TIMEOUT) -> dict:
    """One photo -> the checker's JSON answer. CheckError when the checker cannot answer."""
    svc = SERVICES[kind]
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{path.name}\"\r\n"
            f"Content-Type: {_mime(path)}\r\n\r\n").encode() \
        + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(svc["url"].rstrip("/") + svc["path"], data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("detail")
        except Exception:  # noqa: BLE001
            detail = None
        raise CheckError(f"the {svc['name']} answered {exc.code}: {detail or exc.reason}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise CheckError(f"the {svc['name']} at {svc['url']} is not answering ({exc}); start it with start.py") from exc


def passport_verdict(result: dict) -> tuple[bool, str]:
    """(clean pass, words for the owner). A pass with risky warnings is not clean."""
    warnings = [w for w in result.get("warnings") or [] if isinstance(w, str)]
    shown = [WARNINGS.get(w, w) for w in warnings if not w.startswith(("quality_warn:", "quality_reject:"))]
    risky = [w for w in warnings if w.startswith(RISKY)]
    if result.get("status") == "success":
        text = "passed: main page, all key fields read"
        if shown:
            text += " (" + ", ".join(dict.fromkeys(shown)) + ")"
        return not risky, text
    why = ERRORS.get(result.get("error_code"), result.get("error_code") or "unknown error")
    missing = [FIELDS.get(f, f) for f in result.get("missing_fields") or []]
    if missing:
        why += ": " + ", ".join(missing)
    if shown:
        why += " (" + ", ".join(dict.fromkeys(shown)) + ")"
    return False, "not passed: " + why


verdict = passport_verdict          # the name of v9.1


def _receipt_date(text) -> dt.datetime | None:
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", str(text or ""))
    try:
        return dt.datetime(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else None
    except ValueError:
        return None


def _rub(value: float) -> str:
    return f"{value:,.0f} ₽".replace(",", " ")


def receipt_verdict(result: dict, due: float | None, now: dt.datetime | None = None) -> tuple[bool, str]:
    """(clean pass, words for the owner). due = the guest's debt in roubles, None = not known."""
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    if result.get("status") != "success":
        return False, "not passed: " + ERRORS.get(result.get("error_code"), result.get("error_code") or "unknown error")
    if data.get("operation_status") == "rejected":
        return False, "not passed: " + ERRORS["operation_rejected"]
    amount = data.get("amount")
    if not isinstance(amount, (int, float)) or amount <= 0:
        return False, "not passed: " + ERRORS["amount_not_found"]
    words = _rub(amount) + (f", {data['bank_name']}" if data.get("bank_name") else "")
    when = _receipt_date(data.get("operation_date"))
    now = now or dt.datetime.now()
    if when and (now - when).days > RECEIPT_MAX_AGE_DAYS:
        return False, f"not passed: an old receipt ({data.get('operation_date')}), {words}"
    if when and when.date() > now.date() + dt.timedelta(days=1):
        return False, f"not passed: the receipt date is in the future ({data.get('operation_date')}), {words}"
    if due is None:
        return False, f"read: {words}; the debt is not known, check the amount yourself"
    if amount + AMOUNT_SLACK < due:
        return False, f"not passed: {words} is less than the debt {_rub(due)}"
    return True, f"passed: {words} (debt {_rub(due)})"


def guest_debt(context) -> float | None:
    """The guest's RealtyCalendar debt for this chat's own booking, in roubles, or None."""
    try:
        res = rc.for_guest(context if isinstance(context, dict) else None) or {}
    except Exception:  # noqa: BLE001
        return None
    debt = res.get("debt")
    if not isinstance(debt, (int, float)) or isinstance(debt, bool):
        # a test chat (Test message window) may carry its own debt; only engine.set_test_settings writes context["test"]
        test = (context or {}).get("test") if isinstance(context, dict) else None
        debt = ((test or {}).get("data") or {}).get("debt") if isinstance(test, dict) else None
        if not isinstance(debt, (int, float)) or isinstance(debt, bool) or debt < 0:
            return None
    return float(debt)


class DocChecker:
    def __init__(self, engine, recognize=recognize):
        self.engine = engine
        self.recognize = recognize          # (kind, path) -> checker answer; tests put a fake here
        self._running: set[str] = set()
        self._lock = threading.Lock()
        self.threads: list[threading.Thread] = []          # for tests: join them

    def settings(self) -> dict:
        r = self.engine.config.get().get("reviews") or {}
        return {"passport": r.get("passport_check", True) is not False,
                "receipt": r.get("receipt_check", True) is not False,
                "auto": r.get("auto_approve", True) is not False}

    def _open(self, chat_id: int) -> dict | None:
        """The chat's open review of a kind that is checked, or None."""
        s, reviews = self.settings(), self.engine.reviews
        return next((r for r in reviews._load() if r["chat_id"] == chat_id and s.get(r["kind"])
                     and reviews._current(r)), None)

    def will_check(self, chat_id: int) -> bool:
        """The chat has an open passport/receipt review and its check is on: a guest photo now goes to the checker."""
        return self._open(chat_id) is not None

    def after_turn(self, chat_id: int, force: bool = False) -> bool:
        """Start a check when the chat's open review has a newer photo than the last check. True = started."""
        reviews = self.engine.reviews
        item = self._open(chat_id)
        if force and not item:
            item = next((r for r in reviews._load() if r["chat_id"] == chat_id and r["kind"] in SERVICES
                         and reviews._current(r)), None)
        if not item:
            return False
        photos = reviews._photos(item)
        if not photos:
            return False
        photo = photos[0]                                   # newest
        done = item.get("check") or {}
        key = item["id"] + photo["url"]
        stale = done.get("status") == "running" and key not in self._running     # the inbox restarted mid-check
        if done.get("photo") == photo["url"] and not force and not stale:   # checked (or failed to): "Check again"
            return False
        with self._lock:
            if key in self._running:
                return False
            self._running.add(key)
        reviews.set_check(item["id"], {"photo": photo["url"], "status": "running", "at": time.time()})
        t = threading.Thread(target=self._run, args=(item["id"], item["kind"], chat_id, photo, key), daemon=True,
                             name=f"{item['kind']}-check-{chat_id}")
        self.threads.append(t)
        self.threads[:] = [x for x in self.threads if x.is_alive() or x is t]
        t.start()
        return True

    def _judge(self, kind: str, chat_id: int, result: dict) -> tuple[bool, str]:
        if kind == "receipt":
            return receipt_verdict(result, guest_debt((self.engine.store.chat(chat_id) or {}).get("context")))
        return passport_verdict(result)

    def _run(self, review_id: str, kind: str, chat_id: int, photo: dict, key: str) -> None:
        word = kind.capitalize()
        try:
            path = self.engine.photos._file(photo["url"])
            if not path or not path.is_file():
                raise CheckError("the photo file is gone (deleted from the disk)")
            result = self.recognize(kind, path)
            ok, text = self._judge(kind, chat_id, result)
            check = {"photo": photo["url"], "status": "done", "ok": ok, "text": text, "result": result,
                     "at": time.time()}
        except CheckError as exc:
            ok, check = False, {"photo": photo["url"], "status": "error", "text": str(exc), "at": time.time()}
        except Exception as exc:  # noqa: BLE001 - a check never stops the chat: the owner decides
            print(f"{kind} check: {exc!r}", file=sys.stderr)
            ok, check = False, {"photo": photo["url"], "status": "error", "text": f"check failed: {exc}",
                                "at": time.time()}
        finally:
            with self._lock:
                self._running.discard(key)
        reviews = self.engine.reviews
        with reviews._lock:          # the photo is still the newest one, and nobody decides between this and decide()
            item = next((r for r in reviews._load() if r["id"] == review_id), None)
            photos = reviews._photos(item) if item and reviews._current(item) else []
            if not photos or photos[0]["url"] != photo["url"]:
                return                                      # decided meanwhile, chat moved on, or a newer photo came
            reviews.set_check(review_id, check)
            if check["status"] == "error":
                self.engine.note(chat_id, f"{word} check not done: {check['text']}. Decide in the Review window.")
                return
            auto = ok and self.settings()["auto"] and not photo.get("earlier")
            self.engine.note(chat_id, f"{word} check {check['text']}."
                             + ("" if auto else " Waiting for your decision in the Review window."))
            if auto:
                try:
                    reviews.decide(review_id, True, f"automatic {kind} check passed", by="auto_check")
                except (KeyError, ValueError) as exc:
                    self.engine.note(chat_id, f"{word} check passed but the step was not taken: {exc}")
