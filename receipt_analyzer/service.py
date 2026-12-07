"""Receipt checker as a service: the OCR API of api.py plus a demo page, Swagger and the accuracy test.

    python -m uvicorn service:app --host 127.0.0.1 --port 8000

    GET  /                          the demo page: try a receipt, run the accuracy test, history, Swagger
    GET  /docs                      Swagger UI only
    GET  /openapi.json              the API description (server URL = X-Forwarded-Prefix, so it works behind the inbox)
    POST /api/v1/receipt/recognize  recognise one receipt (from api.py)
    GET  /health                    from api.py
    GET  /status                    OCR engine, number of test files, target
    GET  /eval                      the last accuracy run and the history
    POST /eval/run                  run every file of test_receipts/ against ground_truth.json now
    GET  /eval/file/<name>          one test file (only names listed in ground_truth.json)

start.py (rent-bot-final) starts it and the inbox shows it in the "Receipts" view at /receipts/.
api.py stays the only file the TDD dashboard changes: this file only imports it, so the evaluation here
is the same one as `python tdd_dashboard.py --check`.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.routing import APIRoute

import api
import tdd_dashboard as td

HERE = Path(__file__).resolve().parent
RECEIPTS_DIR = HERE / "test_receipts"
GT_FILE = HERE / "ground_truth.json"
HISTORY_FILE = HERE / "eval_history.json"
HISTORY_KEEP = 200
TARGET = float(os.environ.get("RECEIPT_TARGET", "80"))
PREFIX_HEADER = "x-forwarded-prefix"
MEDIA_TYPES = {".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".pdf": "application/pdf"}

ALLOWED_HOSTS = {h.strip().lower() for h in os.environ.get("RECEIPT_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
                 if h.strip()}

app = FastAPI(title="Receipt checker", version="1.0.0", lifespan=api.lifespan,
              description="Распознавание чеков и скриншотов переводов (api.py) + тест точности на test_receipts/.",
              docs_url=None, redoc_url=None, openapi_url=None)
for route in api.app.router.routes:            # the real API: same functions, same models
    if isinstance(route, APIRoute):
        app.router.routes.append(route)

_eval_lock = threading.Lock()


class Busy(Exception):
    """Another accuracy run is going."""
_last: dict = {"result": None}


@app.middleware("http")
async def local_only(request: Request, call_next):
    """Receipts carry names and phones: only this computer's names (DNS rebinding), no posts from other websites."""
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


def _prefix(request: Request) -> str:
    """'/receipts' when the inbox passes the request on, '' when opened directly. Only a plain path is accepted."""
    p = (request.headers.get(PREFIX_HEADER) or "").strip().rstrip("/")
    return p if p.startswith("/") and all(c.isalnum() or c in "/_-" for c in p) else ""


def engine_name() -> str:
    if api.ocr_backend() == "tesseract":
        return "Tesseract" if api.find_tesseract() else "Tesseract (not found)"
    return "PaddleOCR"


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


def _ocr_engine():
    """The cached OCR proxy of the dashboard. With Paddle it reuses the model api.py already loaded (no second copy)."""
    cache = GT_FILE.parent / "ocr_cache.json"
    loaded = api.ocr_engine
    if loaded is not None and not isinstance(loaded, str) and cache.resolve() not in td._ocr_engines:
        td._ocr_engines[cache.resolve()] = td.CachedOCREngine(cache, engine_factory=lambda: loaded)
    return td.get_ocr_engine(cache)


def run_eval() -> dict:
    """One accuracy run (one at a time). Never raises: errors come back in 'error'."""
    if not _eval_lock.acquire(blocking=False):
        raise Busy()
    try:
        started = time.time()
        try:
            gt = json.loads(GT_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            gt, res = {}, {"accuracy": 0.0, "passed": 0, "total": 0, "results": [], "error": f"ground_truth.json: {exc}"}
        else:
            try:
                res = td.evaluate(HERE / "api.py", RECEIPTS_DIR, gt, _ocr_engine())
            except Exception as exc:  # noqa: BLE001 - e.g. the OCR engine cannot load: show it, do not crash
                res = {"accuracy": 0.0, "passed": 0, "total": len(gt), "results": [],
                       "error": f"{type(exc).__name__}: {exc}"}
        res.update({"target": TARGET, "engine": engine_name(), "seconds": round(time.time() - started, 1),
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"), "met": res["accuracy"] >= TARGET and not res.get("error")})
        try:
            add_history({**{k: res[k] for k in ("time", "accuracy", "passed", "total", "engine", "target", "seconds")},
                         "failed": [r["file"] for r in res["results"] if not r["passed"]]})
        except OSError as exc:
            res["error"] = (res.get("error") or "") + f" (history not saved: {exc})"
        _last["result"] = res
        return res
    finally:
        _eval_lock.release()


@app.get("/openapi.json", include_in_schema=False)
async def openapi(request: Request):
    spec = dict(app.openapi())
    spec["servers"] = [{"url": _prefix(request) or "/"}]
    return JSONResponse(spec)


@app.get("/status", tags=["Accuracy test"], summary="OCR engine, number of test files, target")
async def status():
    try:
        files = len(json.loads(GT_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        files = 0
    return {"engine": engine_name(), "tesseract": api.find_tesseract(), "model_loaded": api.ocr_engine is not None,
            "test_files": files, "target": TARGET}


@app.get("/eval", tags=["Accuracy test"], summary="The last accuracy run and the history of runs")
async def last_eval():
    return {"last": _last["result"], "history": read_history(), "running": _eval_lock.locked()}


@app.post("/eval/run", tags=["Accuracy test"], summary="Run the accuracy test on test_receipts/ now",
          description="Every file listed in ground_truth.json goes through api.py; same result as "
                      "`python tdd_dashboard.py --check`. Adds a line to eval_history.json.")
async def eval_run():
    try:
        return await run_in_threadpool(run_eval)
    except Busy:
        raise HTTPException(409, "an accuracy run is already going; wait for it")


@app.get("/eval/file/{name}", include_in_schema=False)
async def eval_file(name: str):
    try:
        gt = json.loads(GT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        gt = {}
    path = RECEIPTS_DIR / name
    if name not in gt or Path(name).name != name or not path.is_file():   # only the listed test files
        raise HTTPException(404, "not a test file")
    return FileResponse(path, media_type=MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream"))


@app.get("/docs", include_in_schema=False)
async def docs():
    return HTMLResponse(DOCS_HTML)


@app.get("/", include_in_schema=False)
async def index():
    return HTMLResponse(PAGE_HTML)


SWAGGER = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.17.14"

DOCS_HTML = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Receipt API · Swagger</title>
<link rel="stylesheet" href="{SWAGGER}/swagger-ui.css"></head><body style="margin:0;background:#fff">
<div id="swagger"></div><script src="{SWAGGER}/swagger-ui-bundle.js"></script>
<script>SwaggerUIBundle({{url: 'openapi.json', dom_id: '#swagger', docExpansion: 'list'}});</script></body></html>"""

PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Receipt checker</title>
<link rel="stylesheet" href="__SWAGGER__/swagger-ui.css">
<style>
  :root { --accent:#3390ec; --text:#000; --muted:#707579; --line:#e6e6e6; --side:#fff; --card:#fff; --hover:#f4f4f5;
          --ok:#2e9a2d; --bad:#e53935; --input:#fff; }
  @media (prefers-color-scheme: dark) {
    :root { --accent:#8774e1; --text:#fff; --muted:#aaa; --line:#2c2c2c; --side:#212121; --card:#2a2a2a; --hover:#333;
            --ok:#5cc45b; --bad:#ff6b66; --input:#212121; }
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
  button, .btn { border: 0; border-radius: 10px; padding: 8px 14px; background: var(--accent); color: #fff; font: inherit;
                 cursor: pointer; text-decoration: none; display: inline-block; }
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
  th, td { text-align: left; padding: 7px 8px; border-top: 1px solid var(--line); vertical-align: top; }
  th { color: var(--muted); font-weight: 500; font-size: 13px; }
  td.num { font-variant-numeric: tabular-nums; white-space: nowrap; }
  .pass { color: var(--ok); font-weight: 600; } .fail { color: var(--bad); font-weight: 600; }
  details summary { cursor: pointer; color: var(--muted); font-size: 13px; }
  details pre, .json { white-space: pre-wrap; overflow-wrap: anywhere; font: 12.5px/1.45 ui-monospace, Menlo, Consolas, monospace;
                       background: var(--hover); border-radius: 8px; padding: 8px 10px; margin: 6px 0 0; }
  .thumb { width: 44px; height: 64px; object-fit: cover; object-position: top; border-radius: 6px; border: 1px solid var(--line); }
  .try { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .facts { display: grid; grid-template-columns: max-content 1fr; gap: 4px 14px; margin-top: 10px; }
  .facts dt { color: var(--muted); } .facts dd { margin: 0; overflow-wrap: anywhere; }
  .spark { display: flex; align-items: flex-end; gap: 3px; height: 60px; margin: 6px 0 10px; }
  .spark span { flex: 1; max-width: 18px; border-radius: 3px 3px 0 0; background: var(--ok); min-height: 2px; }
  .spark span.low { background: var(--bad); }
  .api-docs { background: #fff; color: #3b4151; border-radius: 14px; overflow: hidden; }
  @media (max-width: 600px) { .big { font-size: 32px; } }
</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <h1>Receipt checker</h1>
    <span class="chip" id="engine">OCR: …</span>
    <span class="chip" id="files">… test files</span>
    <a class="muted" href="docs" target="_blank" rel="noopener">Swagger in a new tab</a>
  </div>

  <section class="card" aria-labelledby="accTitle">
    <h2 id="accTitle">Accuracy test</h2>
    <div class="score">
      <div><div class="big" id="acc">—</div><div class="muted" id="accSub">not run yet</div></div>
      <div class="bar" id="bar" aria-hidden="true"><i id="barFill" style="width:0"></i><b id="barTarget"></b></div>
      <button id="run">Run the test</button>
    </div>
    <div class="muted" id="runNote">Every file in test_receipts/ goes through api.py and is compared with ground_truth.json
      (the same check as <code>python tdd_dashboard.py --check</code>).</div>
    <div class="tablebox"><table id="results" hidden>
      <thead><tr><th></th><th>File</th><th>Result</th><th>Expected</th><th>Got</th></tr></thead><tbody></tbody>
    </table></div>
  </section>

  <section class="card" aria-labelledby="histTitle">
    <h2 id="histTitle">History</h2>
    <div class="muted" id="histEmpty">No runs yet.</div>
    <div class="spark" id="spark" title="Accuracy of each run, oldest left"></div>
    <div class="tablebox"><table id="hist" hidden>
      <thead><tr><th>When</th><th>Files</th><th>Passed</th><th>Accuracy</th><th>OCR</th><th>Failed</th></tr></thead><tbody></tbody>
    </table></div>
  </section>

  <section class="card" aria-labelledby="tryTitle">
    <h2 id="tryTitle">Try a receipt</h2>
    <div class="try">
      <input type="file" id="file" accept=".jpg,.jpeg,.png,.webp,.pdf,image/*,application/pdf">
      <button id="send" disabled>Recognise</button>
      <span class="muted" id="tryNote">Screenshot of a transfer or a PDF receipt.</span>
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
  const money = (v) => v == null ? '—' : Number(v).toLocaleString('ru-RU') + ' ₽';
  let target = 80;

  async function getJson(url, opts) {
    const r = await fetch(url, Object.assign({ cache: 'no-store' }, opts || {}));
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || d.error || ('HTTP ' + r.status));
    return d;
  }

  async function status() {
    try {
      const s = await getJson('status');
      target = s.target;
      $('engine').textContent = 'OCR: ' + s.engine;
      $('files').textContent = s.test_files + ' test files · target ' + s.target + '%';
      $('barTarget').style.left = s.target + '%';
    } catch (e) { $('engine').textContent = 'OCR: ? (' + e.message + ')'; }
  }

  function showResult(res) {
    if (!res) return;
    const ok = res.met;
    $('acc').textContent = res.accuracy + '%';
    $('acc').className = 'big ' + (ok ? 'good' : 'bad');
    $('accSub').textContent = res.passed + ' of ' + res.total + ' passed · target ' + res.target + '% · ' + (ok ? 'goal met' : 'below goal') +
      ' · ' + res.engine + ' · ' + res.seconds + ' s · ' + res.time;
    $('barFill').style.width = Math.min(100, res.accuracy) + '%';
    $('barFill').className = ok ? '' : 'low';
    if (res.error) $('runNote').textContent = 'Error: ' + res.error;
    const tb = $('results').tBodies[0];
    tb.replaceChildren();
    res.results.forEach((r) => {
      const tr = el('tr');
      const t = el('td');
      const href = 'eval/file/' + encodeURIComponent(r.file);
      const a = el('a'); a.href = href; a.target = '_blank'; a.rel = 'noopener';
      if (/\\.(jpe?g|png|webp)$/i.test(r.file)) { const img = el('img', 'thumb'); img.src = href; img.alt = ''; img.loading = 'lazy'; a.append(img); }
      else a.textContent = 'PDF';
      t.append(a);
      const res2 = el('td', r.passed ? 'pass' : 'fail', r.passed ? 'PASS' : 'FAIL');
      const exp = r.expected || {}, got = r.actual || {};
      const reason = el('td');
      if (!r.passed) reason.append(el('div', 'muted', r.reason));
      const name = el('td'); name.append(el('div', '', r.file));
      if (r.raw_lines && r.raw_lines.length) {
        const d = el('details'); d.append(el('summary', '', 'OCR text')); d.append(el('pre', '', r.raw_lines.join('\\n'))); name.append(d);
      }
      const e = el('td', 'num', money(exp.expected_amount) + (exp.expected_bank ? ' · ' + exp.expected_bank : ''));
      const g = el('td', 'num', money(got.amount) + (got.bank_name ? ' · ' + got.bank_name : ''));
      if (!r.passed) g.append(el('div', 'muted', r.reason));
      tr.append(t, name, res2, e, g);
      tb.append(tr);
    });
    $('results').hidden = false;
  }

  function showHistory(hist) {
    const tb = $('hist').tBodies[0];
    tb.replaceChildren();
    $('spark').replaceChildren();
    $('histEmpty').hidden = hist.length > 0;
    $('hist').hidden = hist.length === 0;
    hist.slice(-40).forEach((h) => {
      const s = el('span', h.accuracy >= h.target ? '' : 'low');
      s.style.height = Math.max(2, h.accuracy) + '%';
      s.title = h.time + ': ' + h.accuracy + '% (' + h.passed + '/' + h.total + ')';
      $('spark').append(s);
    });
    hist.slice().reverse().slice(0, 30).forEach((h) => {
      const tr = el('tr');
      tr.append(el('td', 'num', h.time), el('td', 'num', String(h.total)), el('td', 'num', String(h.passed)),
        el('td', 'num ' + (h.accuracy >= h.target ? 'pass' : 'fail'), h.accuracy + '%'), el('td', '', h.engine),
        el('td', 'muted', (h.failed || []).join(', ') || '—'));
      tb.append(tr);
    });
  }

  async function load() {
    try { const d = await getJson('eval'); showResult(d.last); showHistory(d.history || []); } catch (e) { /* shown on run */ }
  }

  $('run').addEventListener('click', async () => {
    $('run').disabled = true;
    $('run').textContent = 'Running…';
    try {
      showResult(await getJson('eval/run', { method: 'POST' }));
      const d = await getJson('eval'); showHistory(d.history || []);
    } catch (e) { $('runNote').textContent = 'Error: ' + e.message; }
    finally { $('run').disabled = false; $('run').textContent = 'Run the test'; }
  });

  $('file').addEventListener('change', () => { $('send').disabled = !$('file').files.length; });
  $('send').addEventListener('click', async () => {
    const f = $('file').files[0];
    if (!f) return;
    const fd = new FormData(); fd.append('file', f);
    $('send').disabled = true; $('tryNote').textContent = 'Recognising…';
    try {
      const d = await getJson('api/v1/receipt/recognize', { method: 'POST', body: fd });
      const data = d.data || {};
      const facts = $('facts'); facts.replaceChildren();
      [['Status', d.status + (d.error_code ? ' (' + d.error_code + ')' : '')], ['Amount', money(data.amount)],
       ['Bank', data.bank_name], ['Recipient', data.recipient_name], ['Phone', data.recipient_phone],
       ['Date', data.operation_date], ['Time', d.processing_time_sec + ' s']].forEach(([k, v]) => {
        facts.append(el('dt', '', k), el('dd', k === 'Status' ? (d.status === 'success' ? 'pass' : 'fail') : '', v || '—'));
      });
      facts.hidden = false;
      $('raw').textContent = JSON.stringify(d, null, 2); $('rawBox').hidden = false;
      $('tryNote').textContent = f.name;
    } catch (e) { $('tryNote').textContent = 'Error: ' + e.message; }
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
