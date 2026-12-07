# RealtyCalendar debt lookup

Finds a booking on realtycalendar.ru by apartment address and date, opens its edit card and returns the amount
after "Задолженность:". It only reads; it never changes anything on the site.

## Setup (once)

    python -m venv venv
    venv/bin/pip install playwright          (Windows: venv\Scripts\pip install playwright)
    venv/bin/playwright install chromium

`.env` next to `rc_debt.py`:

    RC_LOGIN=your RealtyCalendar login
    RC_PASSWORD=your password
    RC_API_TOKEN=            optional; required (16+ characters) when the service listens on the network (--host 0.0.0.0)

## Use

    venv/bin/python rc_debt.py "Ленина 17" 30.11.2026      one lookup, prints JSON
    venv/bin/python rc_debt.py --serve                      service on http://127.0.0.1:8765

    POST /debt {"address": "Ленина 17", "date": "30.11.2026"}  ->  {"ok": true, "debt": 104400, "debt_text": "104 400 ₽", ...}
    POST /login_check  ->  {"ok": true|false, "message": "..."}   logs in now (the inbox's "Test login" button)
    GET  /debt?address=...&date=...
    GET  /health

Errors come back as `{"ok": false, "error": "..."}` in Russian, ready to show. The date may be `30.11.2026`, `30.11`
or `2026-11-30`; the address may be partial.

The service keeps one browser open (closed after 10 idle minutes) and remembers the login, so a lookup takes
5–9 s after the first one (the first is ~15–20 s). The guest inbox (`operator_chat`) uses it: see
"RealtyCalendar debt" in its README.

## Old versions

This folder is a git repository. `git log` lists the versions; `git checkout original -- rc_debt.py` brings back the
first version, `git checkout master -- rc_debt.py` the newest again.
