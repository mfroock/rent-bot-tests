"""Records the Ostrovok registration form for the developer, while YOU fill it in by hand.

    record_form.bat        (or: venv\\Scripts\\python record_form.py)

A normal browser window opens on the Ostrovok registration page. Go through the registration yourself, step by
step, as usual. Each time the page changes (a new step, a new field, a popup), this program saves into the folder
form_steps\\:
    step_01.png    a screenshot of the whole page
    step_01.json   every field: its label, name, type, the choices of a list, required or not, placeholder
It NEVER saves what you type (no values, passwords, phone numbers, ИНН, card numbers) and never clicks or
submits anything itself. Passwords fields are listed only as "password".

When you are done (or want to stop), close the browser window. Then zip the form_steps folder and send it.
Before sending, look at the screenshots: if one shows something private, delete that .png (the .json is enough).
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

URL = "https://extranet.ostrovok.ru/v3/registration?kind=apartment"
OUT = Path(__file__).resolve().parent / "form_steps"
CHECK_EVERY = 1.5          # seconds between looks at the page

# Runs in the page: the structure of every visible form control, without its value.
FIELDS_JS = r"""
() => {
  const vis = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const text = (el) => (el && (el.innerText || el.textContent) || '').replace(/\s+/g, ' ').trim().slice(0, 200);
  const labelOf = (el) => {
    if (el.id) { const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]'); if (l) return text(l); }
    const wrap = el.closest('label'); if (wrap) return text(wrap);
    const aria = el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') &&
      text(document.getElementById(el.getAttribute('aria-labelledby'))); if (aria) return aria;
    let p = el.parentElement;
    for (let i = 0; p && i < 4; i++, p = p.parentElement) { const t = text(p); if (t && t.length < 120) return t; }
    return '';
  };
  const out = [];
  document.querySelectorAll('input, select, textarea, [role=combobox], [role=checkbox], [role=radio], [role=switch], [contenteditable=true]')
    .forEach((el) => {
      if (!vis(el) && el.type !== 'file') return;
      const f = { tag: el.tagName.toLowerCase(), type: el.type || el.getAttribute('role') || '', name: el.name || '',
        id: el.id || '', label: labelOf(el), placeholder: el.placeholder || '',
        required: !!(el.required || el.getAttribute('aria-required') === 'true'),
        test_id: el.getAttribute('data-testid') || el.getAttribute('data-test') || el.getAttribute('data-qa') || '' };
      if (el.tagName === 'SELECT') f.choices = Array.from(el.options).map((o) => o.text.trim()).slice(0, 300);
      if (el.type === 'checkbox' || el.type === 'radio') f.option = labelOf(el);
      if (el.type === 'file') { f.accept = el.accept || ''; f.multiple = el.multiple; }
      out.push(f);
    });
  const buttons = Array.from(document.querySelectorAll('button, [role=button], a[href]')).filter(vis)
    .map((b) => text(b)).filter((t) => t && t.length < 60);
  const lists = Array.from(document.querySelectorAll('[role=listbox] [role=option], [role=menu] [role=menuitem]')).filter(vis)
    .map((o) => text(o)).slice(0, 300);
  const headings = Array.from(document.querySelectorAll('h1, h2, h3, h4')).filter(vis).map(text).filter(Boolean);
  const errors = Array.from(document.querySelectorAll('[role=alert], [class*=error], [class*=Error]')).filter(vis)
    .map(text).filter((t) => t && t.length < 200);
  return { url: location.href.split('?')[0] + (location.search ? '?' + location.search.slice(1).split('&')
    .filter((p) => /^(kind|step|tab)=/.test(p)).join('&') : ''), title: document.title,
    headings, fields: out, buttons: Array.from(new Set(buttons)), open_list: lists, errors };
}
"""


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright, Error as PwError
    except ImportError:
        print("Playwright is missing. Run once:  python -m venv venv  then  venv\\Scripts\\pip install playwright"
              "  then  venv\\Scripts\\playwright install chromium")
        return 1
    OUT.mkdir(exist_ok=True)
    seen, n = set(), len(list(OUT.glob("step_*.json")))
    print(f"Saving the form's steps to {OUT}")
    print("Fill in the registration by hand in the browser window. Close the window when you are done.")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_context(locale="ru-RU", viewport={"width": 1280, "height": 900}).new_page()
        page.goto(URL, wait_until="domcontentloaded", timeout=60_000)
        while True:
            try:
                if page.is_closed() or not browser.is_connected():
                    break
                page.wait_for_timeout(int(CHECK_EVERY * 1000))
                info = page.evaluate(FIELDS_JS)
            except PwError:
                break                                     # the window was closed
            shape = json.dumps([info["url"], info["headings"], [(f["tag"], f["type"], f["name"], f["label"])
                                                                for f in info["fields"]], info["open_list"]],
                               ensure_ascii=False, sort_keys=True)
            key = hashlib.sha1(shape.encode("utf-8")).hexdigest()
            if key in seen or not (info["fields"] or info["open_list"]):
                continue
            seen.add(key)
            n += 1
            info["saved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            (OUT / f"step_{n:02d}.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                page.screenshot(path=str(OUT / f"step_{n:02d}.png"), full_page=True)
            except PwError:
                pass
            print(f"  saved step {n}: {(info['headings'] or [info['title']])[0][:70]}  ({len(info['fields'])} fields)")
        try:
            browser.close()
        except Exception:
            pass
    print(f"Done: {n} step(s) in {OUT}. Zip this folder and send it (check the screenshots for private data first).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
