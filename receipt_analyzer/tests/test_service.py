"""service.py: the demo page, Swagger behind the inbox's /receipts/ prefix, the accuracy run and its history.
Runs on the synthetic OCR of test_tdd_dashboard (no Paddle, no Tesseract)."""
import json
import shutil

import pytest
from fastapi.testclient import TestClient

import service
import tdd_dashboard as td
from test_tdd_dashboard import PROJECT, project  # noqa: F401  (pytest fixture)


@pytest.fixture
def client(project, monkeypatch):  # noqa: F811
    shutil.copy(PROJECT / "api.py", project / "api.py")          # the real parser, not the frozen baseline
    monkeypatch.setattr(service, "HERE", project)
    monkeypatch.setattr(service, "RECEIPTS_DIR", project / "test_receipts")
    monkeypatch.setattr(service, "GT_FILE", project / "ground_truth.json")
    monkeypatch.setattr(service, "HISTORY_FILE", project / "eval_history.json")
    monkeypatch.setattr(service, "_last", {"result": None})
    return TestClient(service.app, base_url="http://127.0.0.1:8000")   # no `with`: the OCR model is not loaded


def test_page_and_docs_use_relative_urls(client):
    page = client.get("/").text
    for part in ("Receipt checker", "getJson('eval/run'", "'api/v1/receipt/recognize'", "url: 'openapi.json'"):
        assert part in page
    assert "url: 'openapi.json'" in client.get("/docs").text


def test_openapi_server_follows_the_inbox_prefix(client):
    assert client.get("/openapi.json").json()["servers"] == [{"url": "/"}]
    spec = client.get("/openapi.json", headers={"X-Forwarded-Prefix": "/receipts"}).json()
    assert spec["servers"] == [{"url": "/receipts"}]
    assert {"/api/v1/receipt/recognize", "/health", "/eval/run", "/status"} <= set(spec["paths"])
    bad = client.get("/openapi.json", headers={"X-Forwarded-Prefix": "javascript:alert(1)"}).json()
    assert bad["servers"] == [{"url": "/"}]


def test_status(client):
    s = client.get("/status").json()
    assert (s["engine"], s["test_files"], s["target"]) == ("PaddleOCR", 6, service.TARGET)


def test_eval_run_scores_and_keeps_history(client, project):  # noqa: F811
    assert client.get("/eval").json() == {"last": None, "history": [], "running": False}
    res = client.post("/eval/run").json()
    assert (res["passed"], res["total"], res["accuracy"], res["met"]) == (6, 6, 100.0, True)
    assert res["engine"] == "PaddleOCR" and len(res["results"]) == 6
    client.post("/eval/run")
    d = client.get("/eval").json()
    assert d["last"]["accuracy"] == 100.0
    assert [h["passed"] for h in d["history"]] == [6, 6]
    assert json.loads((project / "eval_history.json").read_text(encoding="utf-8"))[0]["failed"] == []


def test_eval_reports_failures_and_missing_goal(client, project):  # noqa: F811
    shutil.copy(PROJECT / "tests" / "fixtures" / "api_baseline.py", project / "api.py")   # the old 4/6 parser
    res = client.post("/eval/run").json()
    assert (res["passed"], res["met"]) == (4, False)
    assert client.get("/eval").json()["history"][-1]["failed"] == ["receipt_2.webp", "receipt_3.pdf"]


def test_eval_one_at_a_time(client, monkeypatch):
    assert service._eval_lock.acquire(blocking=False)
    try:
        assert client.post("/eval/run").status_code == 409
    finally:
        service._eval_lock.release()


def test_engine_failure_is_reported_not_busy(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("tesseract не найден")
    monkeypatch.setattr(service.td, "evaluate", boom)
    r = client.post("/eval/run")
    assert r.status_code == 200
    assert "tesseract" in r.json()["error"] and r.json()["met"] is False


def test_history_is_capped(client, monkeypatch):
    monkeypatch.setattr(service, "HISTORY_KEEP", 3)
    for i in range(5):
        service.add_history({"n": i})
    assert [h["n"] for h in service.read_history()] == [2, 3, 4]


def test_only_listed_test_files_are_served(client):
    r = client.get("/eval/file/receipt_1.webp")
    assert (r.status_code, r.headers["content-type"]) == (200, "image/webp")
    assert client.get("/eval/file/receipt_3.pdf").headers["content-type"] == "application/pdf"
    for bad in ("api.py", "..%2Fapi.py", "ground_truth.json", "nope.webp"):
        assert client.get("/eval/file/" + bad).status_code == 404, bad


def test_local_only_and_no_cross_site_posts(client):
    assert client.get("/eval", headers={"Host": "evil.example:8000"}).status_code == 421
    assert client.post("/eval/run", headers={"Origin": "https://evil.example"}).status_code == 403


def test_recognize_route_is_the_real_api(client):
    # without the lifespan no OCR engine is loaded: the real endpoint of api.py answers 503
    r = client.post("/api/v1/receipt/recognize", files={"file": ("r.webp", b"x", "image/webp")})
    assert r.status_code == 503


def test_unreadable_upload_is_failed_not_500(client, monkeypatch):
    monkeypatch.setattr(service.api, "ocr_engine", "tesseract")
    monkeypatch.setenv("RECEIPT_OCR", "tesseract")                  # PIL opens the image: no OCR engine is run
    for name, ctype in (("r.png", "image/png"), ("r.pdf", "application/pdf")):
        r = client.post("/api/v1/receipt/recognize", files={"file": (name, b"not a file", ctype)})
        assert r.status_code == 200
        assert (r.json()["status"], r.json()["error_code"]) == ("failed", "not_a_receipt")
