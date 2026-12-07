"""api.build_response and service.py with a fake RussianDocsOCR result (no models needed)."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import api
import service

PROJECT = Path(__file__).resolve().parents[1]

GOOD_OCR = {"Last_name_ru": "ИВАНОВА-ПЕТРОВА", "First_name_ru": "МАРИЯ", "Middle_name_ru": "ИВАНОВНА",
            "Birth_date": "01.02.1990", "Birth_place_ru": "ГОР. МОСКВА", "Sex_ru": "Ж",
            "Licence_number": "45 10 123456", "Issue_date": "ПЯТНАДЦАТОЕ ФЕВРАЛЯ 2010",
            "Issue_organization_ru": "ОТДЕЛОМ УФМС РОССИИ ПО ГОР. МОСКВЕ", "Issue_organisation_code": "770-001"}


def fake(doctype="INTPASSPORT_2011", ocr=None, quality=None, normalized=None, checks=None):
    return SimpleNamespace(
        doctype=doctype, ocr=dict(GOOD_OCR if ocr is None else ocr),
        ocr_normalized=normalized if normalized is not None else {"Issue_date": "15.02.2010", "Birth_date": "01.02.1990"},
        quality=quality if quality is not None else {"DocConf": 0.93, "Glare": "good", "Blur": "good",
                                                     "LCDSpoofing": "REAL", "PrintSpoofing": "REAL"},
        field_checks=checks or {}, timings={"total": 1.5})


# --- api.build_response ---------------------------------------------------------------

def test_main_spread_is_read():
    r = api.build_response(fake())
    assert (r.status, r.error_code, r.document_type, r.warnings) == ("success", None, "passport_main", [])
    d = r.data
    assert (d.last_name, d.full_name) == ("Иванова-Петрова", "Иванова-Петрова Мария Ивановна")
    assert (d.series, d.number, d.department_code) == ("4510", "123456", "770-001")
    assert d.issued_by == "ОТДЕЛОМ УФМС РОССИИ ПО ГОР. МОСКВЕ"           # Issue_organization_ru (with z)
    assert d.issue_date == "15.02.2010"                                  # normalized, not the worded reading
    assert r.confidence == 0.93


def test_registration_page_and_foreign_passport_are_not_the_main_spread():
    for doctype, kind in (("INTPASSPORTADDR", "passport_registration"), ("EXTPASSPORTBIO", "foreign_passport"),
                          ("DL", "other"), ("NONE", "unknown"), (None, "unknown")):
        r = api.build_response(fake(doctype=doctype))
        assert (r.status, r.error_code, r.document_type) == ("failed", "not_main_passport", kind), doctype


def test_incomplete_fields_lists_them_and_keeps_partial_data():
    ocr = dict(GOOD_OCR, Licence_number="45 10 1234", First_name_ru="")
    r = api.build_response(fake(ocr=ocr, normalized={}))
    assert (r.status, r.error_code) == ("failed", "incomplete_fields")
    assert r.missing_fields == ["first_name", "series", "number"]   # 8 digits: series and number cannot be split
    assert r.data.last_name == "Иванова-Петрова"


def test_fraud_and_quality_warnings():
    q = {"DocConf": 0.3, "Glare": "bad", "Blur": "bad", "LCDSpoofing": "FAKE", "PrintSpoofing": "FAKE"}
    checks = {"Licence_number": {"status": "mismatch"}, "Birth_date": {"status": "verified"}}
    r = api.build_response(fake(quality=q, checks=checks))
    assert r.warnings == ["glare_detected", "blur_detected", "screen_photo_suspected", "printed_copy_suspected",
                          "low_confidence", "field_mismatch:Licence_number"]


def test_name_case():
    assert api.name_case("АЛИ  ОГЛЫ") == "Али Оглы"
    assert api.name_case("") == ""


# --- the endpoint (fake pipeline) ----------------------------------------------------

class FakePipeline:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def process_img(self, path):
        self.calls.append(path)
        if self.error:
            raise self.error
        return self.result


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(api, "ocr_pipeline", FakePipeline(fake()))
    return TestClient(service.app, base_url="http://127.0.0.1:8002")   # no `with`: the models are not loaded


def test_recognize_endpoint(client):
    r = client.post("/api/v1/passport/recognize", files={"file": ("p.webp", b"img", "application/octet-stream")})
    assert r.status_code == 200 and r.json()["data"]["series"] == "4510"
    assert client.post("/api/v1/passport/recognize", files={"file": ("p.txt", b"x", "text/plain")}).status_code == 400
    assert client.post("/api/v1/passport/recognize", files={"file": ("p.jpg", b"", "image/jpeg")}).status_code == 400


def test_unreadable_image_is_an_answer_not_a_crash(client, monkeypatch):
    monkeypatch.setattr(api, "ocr_pipeline", FakePipeline(error=ValueError("cv2 could not read")))
    d = client.post("/api/v1/passport/recognize", files={"file": ("p.jpg", b"x", "image/jpeg")}).json()
    assert (d["status"], d["error_code"]) == ("failed", "unreadable_image")


def test_model_not_loaded(client, monkeypatch):
    monkeypatch.setattr(api, "ocr_pipeline", None)
    assert client.post("/api/v1/passport/recognize", files={"file": ("p.jpg", b"x", "image/jpeg")}).status_code == 503


# --- service: accuracy test ---------------------------------------------------------

@pytest.fixture
def project(tmp_path, monkeypatch, client):
    (tmp_path / "test_passports").mkdir()
    (tmp_path / "test_passports" / "a.webp").write_bytes(b"RIFF-not-a-real-photo")   # the fake pipeline never reads it
    gt = {"a.webp": {"expected_status": "success", "fields": {
        "last_name": "Иванова-Петрова", "first_name": "Мария", "middle_name": None, "series": "4510",
        "number": "123456", "issue_date": "15.02.2010", "birth_place": "гор москва", "gender": "Ж"}},
          "missing.webp": {"expected_status": "success", "fields": {"series": "1111"}}}
    (tmp_path / "ground_truth.json").write_text(json.dumps(gt, ensure_ascii=False), encoding="utf-8")
    for name, value in (("TEST_DIR", tmp_path / "test_passports"), ("GT_FILE", tmp_path / "ground_truth.json"),
                        ("HISTORY_FILE", tmp_path / "eval_history.json"), ("_last", {"result": None})):
        monkeypatch.setattr(service, name, value)
    return tmp_path


def test_eval_counts_fields_and_files(client, project):
    res = client.post("/eval/run?wait=true").json()
    a, missing = res["results"]
    assert a["passed"] and len(a["fields"]) == 7                       # middle_name: null = not checked
    assert (missing["passed"], missing["reason"]) == (False, "file not found")
    assert (res["fields_ok"], res["fields_total"], res["passed"], res["total"]) == (7, 7, 1, 2)
    assert res["accuracy"] == 100.0 and res["doc_accuracy"] == 50.0
    hist = json.loads((project / "eval_history.json").read_text(encoding="utf-8"))
    assert hist[0]["failed"] == ["missing.webp"]
    assert "Иванова" not in json.dumps(hist, ensure_ascii=False)       # the history never keeps passport values


def test_eval_wrong_field(client, project, monkeypatch):
    monkeypatch.setattr(api, "ocr_pipeline", FakePipeline(fake(ocr=dict(GOOD_OCR, Licence_number="45 10 999999"))))
    a = client.post("/eval/run?wait=true").json()["results"][0]
    assert (a["passed"], a["reason"]) == (False, "number")


def test_eval_without_model(client, project, monkeypatch):
    monkeypatch.setattr(api, "ocr_pipeline", None)
    res = client.post("/eval/run?wait=true").json()
    assert "not loaded" in res["error"] and res["met"] is False


def test_eval_busy(client, project):
    assert service._eval_lock.acquire(blocking=False)
    try:
        assert client.post("/eval/run?wait=true").status_code == 409
        r = client.post("/eval/run")                                     # background start: "already running"
        assert (r.status_code, r.json()["started"]) == (202, False)
    finally:
        service._eval_lock.release()


def test_openapi_prefix_and_pages(client):
    assert client.get("/openapi.json", headers={"X-Forwarded-Prefix": "/passports"}).json()["servers"] == [{"url": "/passports"}]
    assert client.get("/openapi.json", headers={"X-Forwarded-Prefix": "x\"><script>"}).json()["servers"] == [{"url": "/"}]
    page = client.get("/").text
    assert "Passport checker" in page and "'api/v1/passport/recognize'" in page and "Show values" in page
    assert "openapi.json" in client.get("/docs").text


def test_local_only_and_no_cross_site_posts(client, project):
    assert client.get("/eval", headers={"Host": "evil.example:8002"}).status_code == 421     # DNS rebinding
    assert client.post("/eval/run", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/eval/run", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post("/eval/run?wait=true", headers={"Origin": "http://127.0.0.1:8002"}).status_code == 200
    assert client.get("/eval/file/a.webp").status_code == 404                               # photos are never served


def test_rejected_photo_is_unreadable_not_incomplete():
    r = api.build_response(SimpleNamespace(
        doctype="INTPASSPORT_2011", ocr=None, ocr_normalized={}, quality={"DocConf": 0.9}, field_checks={},
        timings={}, quality_gate={"status": "reject", "stopped": True,
                                  "reasons": [{"code": "doc_too_small", "severity": "reject"}]}))
    assert (r.status, r.error_code, r.warnings) == ("failed", "unreadable_image", ["quality_reject:doc_too_small"])


def test_mask_and_norm():
    assert service.mask("Асатиани") == "А•••••••"
    assert service.mask("441575") == "••••75"
    assert service.mask("18.04.2007") == "••.••.2007"
    assert service.norm("Гор. Москва") == service.norm("ГОР МОСКВА")
    assert service.norm("Семёнов") == service.norm("СЕМЕНОВ")


def test_service_keeps_running_when_the_model_cannot_load(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_library(name, *a, **k):
        if name == "document_processing":
            raise ImportError("No module named 'document_processing'")
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_library)
    monkeypatch.setattr(api, "ocr_pipeline", None)
    with TestClient(service.app, base_url="http://127.0.0.1") as c:      # runs the lifespan: loads in a thread
        import time
        for _ in range(100):
            s = c.get("/status").json()
            if s["load_error"]:
                break
            time.sleep(0.05)
        assert s["model_loaded"] is False and "document_processing" in s["load_error"]
        r = c.post("/api/v1/passport/recognize", files={"file": ("p.jpg", b"x", "image/jpeg")})
        assert r.status_code == 503 and "не загрузилась" in r.json()["detail"]
    monkeypatch.setattr(api, "load_error", None)


def test_background_run_and_progress(client, project, monkeypatch):
    import threading
    import time
    gate = threading.Event()

    class SlowPipeline(FakePipeline):
        def process_img(self, path):
            gate.wait(5)
            return fake()
    monkeypatch.setattr(api, "ocr_pipeline", SlowPipeline())
    r = client.post("/eval/run")
    assert (r.status_code, r.json()["started"]) == (202, True)            # answers at once
    d = client.get("/eval").json()
    assert d["running"] and d["progress"]["total"] == 2 and d["progress"]["file"] == "a.webp"
    gate.set()
    for _ in range(100):
        d = client.get("/eval").json()
        if not d["running"]:
            break
        time.sleep(0.02)
    assert not d["running"] and d["progress"] is None and d["last"]["fields_ok"] == 7
