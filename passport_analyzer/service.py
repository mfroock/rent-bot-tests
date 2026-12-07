"""Passport checker as a service: the API of api.py plus a demo page, Swagger and the accuracy test.

    python -m uvicorn service:app --host 127.0.0.1 --port 8002
    python service.py --check          the accuracy test in the console (values masked), exit 1 below the target

    GET  /                           demo page: try a passport, run the test, history, Swagger (values masked by default)
    GET  /docs, /openapi.json        Swagger (server URL = X-Forwarded-Prefix, so it works behind the inbox)
    POST /api/v1/passport/recognize  from api.py
    GET  /status, GET /eval, POST /eval/run
    Only 127.0.0.1/localhost (PASSPORT_ALLOWED_HOSTS); the inbox asks for the owner password in front of it.

Accuracy: every file of test_passports/ listed in ground_truth.json goes through the pipeline. A field counts when it
equals the expected value (case, ё/е, spaces and punctuation ignored); null = not checked. A file passes when the
status and every checked field are right. The target (PASSPORT_TARGET, default 90) is for the FIELD accuracy.
Passport photos are personal data: test_passports/ and ground_truth.json stay on this computer (never in a zip).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.routing import APIRoute

import api

HERE = Path(__file__).resolve().parent
TEST_DIR = HERE / "test_passports"
GT_FILE = HERE / "ground_truth.json"
HISTORY_FILE = HERE / "eval_history.json"
HISTORY_KEEP = 200
TARGET = float(os.environ.get("PASSPORT_TARGET", "90"))

ALLOWED_HOSTS = {h.strip().lower() for h in os.environ.get("PASSPORT_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
                 if h.strip()}

app = FastAPI(title="Passport checker", version="1.1.0", lifespan=api.lifespan,
              description="Распознавание главного разворота паспорта РФ (api.py) + тест точности на test_passports/.",
              docs_url=None, redoc_url=None, openapi_url=None)
for route in api.app.router.routes:
    if isinstance(route, APIRoute):
        app.router.routes.append(route)

_eval_lock = threading.Lock()
_last: dict = {"result": None}
# the run going now (the page polls GET /eval): {"file", "index", "total", "started"}
_progress: dict = {}


@app.middleware("http")
async def local_only(request: Request, call_next):
    """Passport data: only this computer's names (DNS rebinding) and no posts from other websites (CSRF).
    The inbox calls with Host 127.0.0.1:8002 and checks its own owner password before that."""
    host = (request.headers.get("host") or "").lower()
    name = host[1:host.index("]")] if host.startswith("[") and "]" in host else host.rsplit(":", 1)[0]
    if name not in ALLOWED_HOSTS | {"::1"}:
        return JSONResponse({"detail": "unknown host name; open this at 127.0.0.1"}, status_code=421)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if (request.headers.get("sec-fetch-site") or "").lower() == "cross-site" or (
                origin and origin.split("://", 1)[-1].lower() != host):
            return JSONResponse({"detail": "request from another website refused"}, status_code=403)
    return await call_next(request)


class Busy(Exception):
    """Another accuracy run is going."""


def _prefix(request: Request) -> str:
    p = (request.headers.get("x-forwarded-prefix") or "").strip().rstrip("/")
    return p if p.startswith("/") and all(c.isalnum() or c in "/_-" for c in p) else ""


def norm(value) -> str:
    """Compare as people read it: case, ё/е, spaces and punctuation do not matter."""
    s = str(value or "").upper().replace("Ё", "Е")
    return re.sub(r"[\s.,\-–—_/\\\"'«»()]+", "", s)


def mask(value) -> str:
    """For the page and the console: Асатиани -> А•••••••, 441575 -> ••••75, 18.04.2007 -> ••.••.2007."""
    s = str(value or "")
    if not s:
        return ""
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", s):
        return "••.••." + s[-4:]
    if s.replace("-", "").isdigit():
        return "•" * max(0, len(s) - 2) + s[-2:]
    return s[0] + "•" * (len(s) - 1)


def load_gt() -> dict:
    try:
        data = json.loads(GT_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def compare(expected: dict, resp: dict) -> dict:
    data = resp.get("data") or {}
    fields = []
    for name, want in (expected.get("fields") or {}).items():
        if want is None:
            continue
        got = data.get(name)
        fields.append({"field": name, "ok": norm(got) == norm(want), "expected": want, "got": got})
    status_ok = resp.get("status") == expected.get("expected_status", "success")
    reasons = [] if status_ok else [f"status {resp.get('status')} ({resp.get('error_code')})"]
    reasons += [f["field"] for f in fields if not f["ok"]]
    return {"passed": status_ok and all(f["ok"] for f in fields), "fields": fields, "reason": ", ".join(reasons) or "OK",
            "status": resp.get("status"), "error_code": resp.get("error_code"), "warnings": resp.get("warnings") or [],
            "document_type": resp.get("document_type")}


def evaluate(recognize=None) -> dict:
    """Every listed test file through `recognize` (default: the loaded pipeline). Never raises."""
    recognize = recognize or (lambda p: api.recognize_file(str(p)).model_dump())
    gt = load_gt()
    out = {"results": [], "error": None}
    if not gt:
        out["error"] = f"{GT_FILE.name} is empty or missing"
    for index, (name, expected) in enumerate(gt.items(), 1):
        _progress.update(file=name, index=index, total=len(gt))
        path = TEST_DIR / name
        if not path.is_file():
            out["results"].append({"file": name, "passed": False, "fields": [], "reason": "file not found",
                                   "warnings": []})
            continue
        try:
            resp = recognize(path)
        except Exception as exc:  # noqa: BLE001
            out["results"].append({"file": name, "passed": False, "fields": [], "warnings": [],
                                   "reason": f"error: {type(exc).__name__}: {exc}"})
            continue
        out["results"].append({"file": name, **compare(expected, resp)})
    all_fields = [f for r in out["results"] for f in r["fields"]]
    out["total"] = len(out["results"])
    out["passed"] = sum(r["passed"] for r in out["results"])
    out["fields_total"] = len(all_fields)
    out["fields_ok"] = sum(f["ok"] for f in all_fields)
    out["accuracy"] = round(out["fields_ok"] / len(all_fields) * 100, 2) if all_fields else 0.0
    out["doc_accuracy"] = round(out["passed"] / out["total"] * 100, 2) if out["total"] else 0.0
    return out


def read_history() -> list:
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def add_history(entry: dict) -> list:
    hist = (read_history() + [entry])[-HISTORY_KEEP:]
    tmp = HISTORY_FILE.with_name(HISTORY_FILE.name + ".tmp")
    tmp.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, HISTORY_FILE)
    return hist


def run_eval(recognize=None) -> dict:
    if not _eval_lock.acquire(blocking=False):
        raise Busy()
    try:
        started = time.time()
        _progress.clear()
        _progress.update(started=started, file=None, index=0, total=len(load_gt()))
        if recognize is None and api.ocr_pipeline is None:
            res = {"results": [], "error": f"the passport model did not load: {api.load_error}" if api.load_error
                   else "the passport model is not loaded yet", "total": 0, "passed": 0,
                   "fields_total": 0, "fields_ok": 0, "accuracy": 0.0, "doc_accuracy": 0.0}
        else:
            res = evaluate(recognize)
        res.update({"target": TARGET, "mode": api.OCR_MODE, "seconds": round(time.time() - started, 1),
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"), "met": res["accuracy"] >= TARGET and not res["error"]})
        try:   # the history keeps numbers and file names only, never passport values
            add_history({**{k: res[k] for k in ("time", "accuracy", "doc_accuracy", "passed", "total", "fields_ok",
                                                "fields_total", "target", "mode", "seconds")},
                         "failed": [r["file"] for r in res["results"] if not r["passed"]]})
        except OSError as exc:
            res["error"] = (res["error"] or "") + f" (history not saved: {exc})"
        _last["result"] = res
        return res
    finally:
        _progress.clear()
        _eval_lock.release()


@app.get("/openapi.json", include_in_schema=False)
async def openapi(request: Request):
    spec = dict(app.openapi())
    spec["servers"] = [{"url": _prefix(request) or "/"}]
    return JSONResponse(spec)


@app.get("/status", tags=["Accuracy test"], summary="Model, number of test files, target")
async def status():
    return {"model_loaded": api.ocr_pipeline is not None, "load_error": api.load_error, "mode": api.OCR_MODE,
            "test_files": len(load_gt()), "target": TARGET}


def progress() -> dict | None:
    if not _eval_lock.locked() or not _progress:
        return None
    return {"file": _progress.get("file"), "index": _progress.get("index", 0), "total": _progress.get("total", 0),
            "seconds": round(time.time() - _progress.get("started", time.time()), 1)}


@app.get("/eval", tags=["Accuracy test"], summary="The last accuracy run, the run going now and the history")
async def last_eval():
    return {"last": _last["result"], "history": read_history(), "running": _eval_lock.locked(),
            "progress": progress()}


def _run_in_background() -> None:
    try:
        run_eval()
    except Busy:
        pass


@app.post("/eval/run", tags=["Accuracy test"], summary="Start the accuracy test on test_passports/",
          description="Starts the run in the background and answers at once (202); GET /eval shows the progress "
                      "and then the result. ?wait=true waits and answers with the result (scripts).")
async def eval_run(wait: bool = False):
    if wait:
        try:
            return await run_in_threadpool(run_eval)
        except Busy:
            raise HTTPException(409, "an accuracy run is already going; wait for it")
    if _eval_lock.locked():
        return JSONResponse({"started": False, "running": True, "progress": progress()}, status_code=202)
    threading.Thread(target=_run_in_background, daemon=True, name="passport-eval").start()
    for _ in range(50):                      # until the thread holds the lock, so a quick GET /eval sees it running
        if _eval_lock.locked():
            break
        await asyncio.sleep(0.01)
    return JSONResponse({"started": True, "running": True, "progress": progress()}, status_code=202)


@app.get("/docs", include_in_schema=False)
async def docs():
    return HTMLResponse(DOCS_HTML)


@app.get("/", include_in_schema=False)
async def index():
    return HTMLResponse(PAGE_HTML)


def cli_check() -> int:
    """python service.py --check: load the model, run the test, print masked results."""
    from document_processing import Pipeline

    try:
        sys.stdout.reconfigure(errors="replace")      # a Windows console that cannot show "•" prints "?"
    except (AttributeError, ValueError):
        pass
    print(f"Loading RussianDocsOCR ({api.OCR_MODE})...", flush=True)
    api.ocr_pipeline = Pipeline(device=None, ocr=api.OCR_MODE)
    res = run_eval()
    for r in res["results"]:
        print(f"[{'PASS' if r['passed'] else 'FAIL'}] {r['file']}: {r['reason']}"
              + (f"  warnings: {', '.join(r['warnings'])}" if r.get("warnings") else ""))
        for f in r["fields"]:
            if not f["ok"]:
                print(f"       {f['field']}: expected {mask(f['expected'])!r}, got {mask(f['got'])!r}")
    if res["error"]:
        print("Error:", res["error"])
    print(f"\nFields: {res['accuracy']}% ({res['fields_ok']}/{res['fields_total']}), "
          f"files fully right: {res['passed']}/{res['total']}, target {res['target']}%")
    return 0 if res["met"] else 1


SWAGGER = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14"

DOCS_HTML = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Passport API · Swagger</title>
<link rel="stylesheet" href="{SWAGGER}/swagger-ui.css"></head><body style="margin:0;background:#fff">
<div id="swagger"></div><script src="{SWAGGER}/swagger-ui-bundle.js"></script>
<script>SwaggerUIBundle({{url: 'openapi.json', dom_id: '#swagger', docExpansion: 'list'}});</script></body></html>"""

PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Passport checker</title>
<link rel="stylesheet" href="__SWAGGER__/swagger-ui.css">
<style>
  :root { --accent:#3390ec; --text:#000; --muted:#707579; --line:#e6e6e6; --side:#fff; --card:#fff; --hover:#f4f4f5;
          --ok:#2e9a2d; --bad:#e53935; --warn:#b26a00; }
  @media (prefers-color-scheme: dark) {
    :root { --accent:#8774e1; --text:#fff; --muted:#aaa; --line:#2c2c2c; --side:#212121; --card:#2a2a2a; --hover:#333;
            --ok:#5cc45b; --bad:#ff6b66; --warn:#f0b44c; }
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; background: var(--side); color: var(--text);
               font: 15px/1.4 -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; }
  .wrap { max-width: 1100px; margin: 0 auto; padding: 14px 16px 40px; display: flex; flex-direction: column; gap: 14px; }
  .card { border: 1px solid var(--line); border-radius: 14px; padding: 14px 16px; background: var(--card); min-width: 0; }
  h1 { font-size: 20px; margin: 0; } h2 { font-size: 16px; margin: 0 0 10px; }
  .muted { color: var(--muted); font-size: 13px; }
  .head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; }
  .chip { border: 1px solid var(--line); border-radius: 999px; padding: 3px 10px; font-size: 13px; }
  label.chip { cursor: pointer; display: inline-flex; gap: 6px; align-items: center; }
  button { border: 0; border-radius: 10px; padding: 8px 14px; background: var(--accent); color: #fff; font: inherit; cursor: pointer; }
  button:disabled { opacity: .55; cursor: default; }
  .score { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 22px; margin-bottom: 10px; }
  .big { font-size: 40px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .good { color: var(--ok); } .bad { color: var(--bad); }
  .bar { position: relative; height: 10px; border-radius: 5px; background: var(--hover); flex: 1; min-width: 160px; }
  .bar i { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 5px; background: var(--ok); }
  .bar i.low { background: var(--bad); }
  .bar b { position: absolute; top: -4px; bottom: -4px; width: 2px; background: var(--text); }
  .tablebox { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  th, td { text-align: left; padding: 6px 8px; border-top: 1px solid var(--line); vertical-align: top; }
  th { color: var(--muted); font-weight: 500; font-size: 13px; }
  td.num { font-variant-numeric: tabular-nums; white-space: nowrap; }
  .pass { color: var(--ok); font-weight: 600; } .fail { color: var(--bad); font-weight: 600; }
  .warn { color: var(--warn); font-size: 13px; }
  .file { margin-top: 12px; }
  .file h3 { font-size: 15px; margin: 0 0 4px; display: flex; gap: 10px; align-items: baseline; flex-wrap: wrap; }
  .try { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .facts { display: grid; grid-template-columns: max-content 1fr; gap: 4px 14px; margin-top: 10px; }
  .facts dt { color: var(--muted); } .facts dd { margin: 0; overflow-wrap: anywhere; }
  .spark { display: flex; align-items: flex-end; gap: 3px; height: 60px; margin: 6px 0 10px; }
  .spark span { flex: 1; max-width: 18px; border-radius: 3px 3px 0 0; background: var(--ok); min-height: 2px; }
  .spark span.low { background: var(--bad); }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; font: 12.5px/1.45 ui-monospace, Menlo, Consolas, monospace;
        background: var(--hover); border-radius: 8px; padding: 8px 10px; margin: 6px 0 0; }
  details summary { cursor: pointer; color: var(--muted); font-size: 13px; }
  .api-docs { background: #fff; color: #3b4151; border-radius: 14px; overflow: hidden; }
  @media (max-width: 600px) { .big { font-size: 32px; } }
</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <h1>Passport checker</h1>
    <span class="chip" id="model">Model: …</span>
    <span class="chip" id="files">… test files</span>
    <label class="chip"><input type="checkbox" id="show"> Show values</label>
    <a class="muted" href="docs" target="_blank" rel="noopener">Swagger in a new tab</a>
  </div>
  <div class="muted">Passports are personal data: values are hidden (А•••••, ••••75) until you tick "Show values".</div>

  <section class="card" aria-labelledby="accTitle">
    <h2 id="accTitle">Accuracy test</h2>
    <div class="score">
      <div><div class="big" id="acc">—</div><div class="muted" id="accSub">not run yet</div></div>
      <div class="bar" aria-hidden="true"><i id="barFill" style="width:0"></i><b id="barTarget"></b></div>
      <button id="run">Run the test</button>
    </div>
    <div class="muted" id="runNote">Every passport in test_passports/ is read and each field is compared with
      ground_truth.json. The big number is the share of fields read right.</div>
    <div id="results"></div>
  </section>

  <section class="card" aria-labelledby="histTitle">
    <h2 id="histTitle">History</h2>
    <div class="muted" id="histEmpty">No runs yet.</div>
    <div class="spark" id="spark" title="Field accuracy of each run, oldest left"></div>
    <div class="tablebox"><table id="hist" hidden>
      <thead><tr><th>When</th><th>Files right</th><th>Fields right</th><th>Accuracy</th><th>Mode</th><th>Failed</th></tr></thead><tbody></tbody>
    </table></div>
  </section>

  <section class="card" aria-labelledby="tryTitle">
    <h2 id="tryTitle">Try a passport</h2>
    <div class="try">
      <input type="file" id="file" accept="image/*">
      <button id="send" disabled>Recognise</button>
      <span class="muted" id="tryNote">A photo of the main spread (the page with the photo). Nothing is stored.</span>
    </div>
    <dl class="facts" id="facts" hidden></dl>
    <details id="rawBox" hidden><summary>Full answer (JSON)</summary><pre id="raw"></pre></details>
  </section>

  <section class="card api-docs" aria-label="Swagger"><div id="swagger"></div></section>
</div>
<script src="__SWAGGER__/swagger-ui-bundle.js"></script>
<script>
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const WARN = { glare_detected: 'glare', blur_detected: 'blurred', screen_photo_suspected: 'photo of a screen?',
    printed_copy_suspected: 'printed copy?', low_confidence: 'unsure it is a passport' };
  const warnText = (w) => w.startsWith('field_mismatch:') ? 'check failed: ' + w.slice(15) : (WARN[w] || w);
  let lastRes = null, lastTry = null;

  function mask(v) {
    if (v == null || v === '') return '—';
    const s = String(v);
    if ($('show').checked) return s;
    if (/^\\d{2}\\.\\d{2}\\.\\d{4}$/.test(s)) return '••.••.' + s.slice(-4);
    if (/^[\\d-]+$/.test(s)) return '•'.repeat(Math.max(0, s.length - 2)) + s.slice(-2);
    return s[0] + '•'.repeat(s.length - 1);
  }

  // Inside the rent app the owner password guards passport data (same key as the Owner page).
  const PW_KEY = 'owner_pw';
  const getPw = () => { try { return sessionStorage.getItem(PW_KEY) || ''; } catch (e) { return ''; } };
  async function getJson(url, opts, retried) {
    const o = Object.assign({ cache: 'no-store' }, opts || {});
    const pw = getPw();
    o.headers = Object.assign({}, o.headers || {}, pw ? { 'X-Owner-Password': encodeURIComponent(pw) } : {});
    const r = await fetch(url, o);
    const d = await r.json().catch(() => ({}));
    if (r.status === 401 && d.owner_password && !retried) {
      const typed = window.prompt(d.error === 'wrong owner password' ? 'Wrong password. Owner password:' : 'Owner password (passports are personal data):');
      if (typed) { try { sessionStorage.setItem(PW_KEY, typed); } catch (e) { /* storage off */ } return getJson(url, opts, true); }
    }
    if (!r.ok) throw new Error(d.detail || d.error || ('HTTP ' + r.status));
    return d;
  }

  async function status() {
    try {
      const s = await getJson('status');
      $('model').textContent = 'Model: ' + (s.model_loaded ? 'RussianDocsOCR (' + s.mode + ')' : s.load_error ? 'did not load: ' + s.load_error : 'loading…');
      $('files').textContent = s.test_files + ' test passports · target ' + s.target + '% of fields';
      $('barTarget').style.left = s.target + '%';
      if (!s.model_loaded && !s.load_error) setTimeout(status, 3000);
    } catch (e) { $('model').textContent = 'Model: ? (' + e.message + ')'; }
  }

  function showResult(res) {
    if (!res) return;
    lastRes = res;
    $('acc').textContent = res.accuracy + '%';
    $('acc').className = 'big ' + (res.met ? 'good' : 'bad');
    $('accSub').textContent = res.fields_ok + ' of ' + res.fields_total + ' fields · ' + res.passed + ' of ' + res.total +
      ' passports fully right · target ' + res.target + '% · ' + (res.met ? 'goal met' : 'below goal') + ' · ' + res.seconds + ' s · ' + res.time;
    $('barFill').style.width = Math.min(100, res.accuracy) + '%';
    $('barFill').className = res.met ? '' : 'low';
    if (res.error) $('runNote').textContent = 'Error: ' + res.error;
    const box = $('results');
    box.replaceChildren();
    res.results.forEach((r) => {
      const d = el('div', 'file');
      const h = el('h3');
      h.append(el('span', '', r.file), el('span', r.passed ? 'pass' : 'fail', r.passed ? 'PASS' : 'FAIL'));
      if (!r.passed) h.append(el('span', 'muted', r.reason));
      d.append(h);
      if (r.warnings && r.warnings.length) d.append(el('div', 'warn', '⚠ ' + r.warnings.map(warnText).join(' · ')));
      if (r.fields && r.fields.length) {
        const t = el('table'); const tb = el('tbody');
        t.append(el('thead')); t.tHead.append(el('tr')); ['Field', '', 'Expected', 'Got'].forEach((x) => t.tHead.rows[0].append(el('th', '', x)));
        r.fields.forEach((f) => {
          const tr = el('tr');
          tr.append(el('td', '', f.field), el('td', f.ok ? 'pass' : 'fail', f.ok ? '✓' : '✗'), el('td', 'num', mask(f.expected)), el('td', 'num', mask(f.got)));
          tb.append(tr);
        });
        t.append(tb);
        const wrap = el('div', 'tablebox'); wrap.append(t); d.append(wrap);
      }
      box.append(d);
    });
  }

  function showHistory(hist) {
    const tb = $('hist').tBodies[0];
    tb.replaceChildren(); $('spark').replaceChildren();
    $('histEmpty').hidden = hist.length > 0; $('hist').hidden = hist.length === 0;
    hist.slice(-40).forEach((h) => {
      const s = el('span', h.accuracy >= h.target ? '' : 'low');
      s.style.height = Math.max(2, h.accuracy) + '%';
      s.title = h.time + ': ' + h.accuracy + '% of fields';
      $('spark').append(s);
    });
    hist.slice().reverse().slice(0, 30).forEach((h) => {
      const tr = el('tr');
      tr.append(el('td', 'num', h.time), el('td', 'num', h.passed + '/' + h.total), el('td', 'num', h.fields_ok + '/' + h.fields_total),
        el('td', 'num ' + (h.accuracy >= h.target ? 'pass' : 'fail'), h.accuracy + '%'), el('td', '', h.mode),
        el('td', 'muted', (h.failed || []).join(', ') || '—'));
      tb.append(tr);
    });
  }

  function showTry(d) {
    lastTry = d;
    const data = d.data || {};
    const facts = $('facts'); facts.replaceChildren();
    const rows = [['Status', d.status + (d.error_code ? ' (' + d.error_code + ')' : '')], ['Document', d.document_type + (d.detected_type ? ' · ' + d.detected_type : '')],
      ['Last name', mask(data.last_name)], ['First name', mask(data.first_name)], ['Middle name', mask(data.middle_name)],
      ['Birth date', mask(data.birth_date)], ['Series / number', mask(data.series) + ' ' + mask(data.number)],
      ['Issue date', mask(data.issue_date)], ['Code', mask(data.department_code)], ['Issued by', mask(data.issued_by)],
      ['Warnings', (d.warnings || []).map(warnText).join(' · ') || '—'], ['Missing', (d.missing_fields || []).join(', ') || '—'],
      ['Time', d.processing_time_sec + ' s']];
    rows.forEach(([k, v]) => facts.append(el('dt', '', k), el('dd', k === 'Status' ? (d.status === 'success' ? 'pass' : 'fail') : '', v)));
    facts.hidden = false;
    $('rawBox').hidden = !$('show').checked;
    $('raw').textContent = $('show').checked ? JSON.stringify(d, null, 2) : '';
  }

  async function load() {
    try {
      const d = await getJson('eval'); showResult(d.last); showHistory(d.history || []);
      if (d.running) running(d.progress);                     // a run started before the page was opened
    } catch (e) { /* shown on run */ }
  }

  $('show').addEventListener('change', () => { showResult(lastRes); if (lastTry) showTry(lastTry); });
  // The run goes on in the service; the page only asks every 2 s (no request stays open while passports are read).
  let polling = null;
  function running(p) {
    $('run').disabled = true;
    $('run').textContent = 'Running… ' + (p ? (p.total ? p.index + '/' + p.total + ' · ' : '') + Math.round(p.seconds) + ' s' : '');
    if (!polling) polling = setInterval(watch, 2000);
  }
  function stopped() {
    if (polling) { clearInterval(polling); polling = null; }
    $('run').disabled = false; $('run').textContent = 'Run the test';
  }
  async function watch() {
    try {
      const d = await getJson('eval');
      if (d.running) return running(d.progress);
      stopped(); showResult(d.last); showHistory(d.history || []);
    } catch (e) { stopped(); $('runNote').textContent = 'Error: ' + e.message; }
  }
  $('run').addEventListener('click', async () => {
    try { const d = await getJson('eval/run', { method: 'POST' }); running(d.progress); }
    catch (e) { $('runNote').textContent = 'Error: ' + e.message; }
  });
  $('file').addEventListener('change', () => { $('send').disabled = !$('file').files.length; });
  $('send').addEventListener('click', async () => {
    const f = $('file').files[0];
    if (!f) return;
    const fd = new FormData(); fd.append('file', f);
    $('send').disabled = true; $('tryNote').textContent = 'Recognising… (a passport takes a few seconds)';
    try { showTry(await getJson('api/v1/passport/recognize', { method: 'POST', body: fd })); $('tryNote').textContent = f.name; }
    catch (e) { $('tryNote').textContent = 'Error: ' + e.message; }
    finally { $('send').disabled = false; }
  });

  if (window.SwaggerUIBundle) {
    window.SwaggerUIBundle({ url: 'openapi.json', dom_id: '#swagger', docExpansion: 'list', displayRequestDuration: true });
  } else {
    $('swagger').textContent = 'Swagger UI could not load (no internet?). The description is at openapi.json.';
    $('swagger').style.padding = '14px';
  }
  status(); load();
})();
</script>
</body>
</html>""".replace("__SWAGGER__", SWAGGER)


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        sys.exit(cli_check())
    print(__doc__)
