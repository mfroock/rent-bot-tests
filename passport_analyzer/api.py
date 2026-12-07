"""Passport OCR API: the main spread of a Russian internal passport -> name, dates, series/number, code.

    python -m uvicorn api:app --host 127.0.0.1 --port 8002      (service.py adds the demo page and the test)

RussianDocsOCR (document_processing) is imported lazily in the lifespan, so build_response can be tested without it.
"""
import os
import re
import sys
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, List, Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

ocr_pipeline: Optional[Any] = None
load_error: Optional[str] = None          # why the models did not load (the service keeps running and says so)
# RussianDocsOCR's Pipeline is NOT thread-safe (process_img rebinds its results): one image at a time.
_pipeline_lock = threading.Lock()

OCR_MODE = os.environ.get("PASSPORT_OCR_MODE", "accurate")      # accurate | fast
MAX_UPLOAD = 15_000_000
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
MIN_DOC_CONF = 0.5                                              # below: the type guess is shaky -> warning


class PassportData(BaseModel):
    full_name: Optional[str] = Field(None, examples=["Иванов Иван Иванович"])
    last_name: Optional[str] = Field(None, examples=["Иванов"])
    first_name: Optional[str] = Field(None, examples=["Иван"])
    middle_name: Optional[str] = Field(None, examples=["Иванович"])
    birth_date: Optional[str] = Field(None, examples=["01.01.1990"])
    birth_place: Optional[str] = Field(None, examples=["ГОР. МОСКВА"])
    gender: Optional[str] = Field(None, examples=["М"])
    series: Optional[str] = Field(None, examples=["4510"])
    number: Optional[str] = Field(None, examples=["123456"])
    issue_date: Optional[str] = Field(None, examples=["15.02.2010"])
    issued_by: Optional[str] = Field(None, examples=["ОТДЕЛОМ УФМС РОССИИ ПО ГОР. МОСКВЕ"])
    department_code: Optional[str] = Field(None, examples=["770-001"])


class PassportRecognitionResponse(BaseModel):
    status: str = Field(..., description="success или failed")
    error_code: Optional[str] = Field(
        None, description="not_main_passport (другая страница или другой документ), incomplete_fields, "
                          "unreadable_image (фото не прочиталось: причины в warnings quality_reject:...)")
    document_type: str = Field(..., description="passport_main, passport_registration, foreign_passport, other, unknown")
    detected_type: Optional[str] = Field(None, description="Тип документа по модели, например INTPASSPORT_2011")
    confidence: float = Field(..., description="Уверенность в типе документа (0.0 - 1.0)")
    warnings: List[str] = Field(
        default_factory=list,
        description="glare_detected, blur_detected, screen_photo_suspected (фото с экрана), printed_copy_suspected "
                    "(распечатка), low_confidence, field_mismatch:<поле> (поле не сходится с проверкой, например MRZ), "
                    "quality_reject:<код> / quality_warn:<код> (например doc_too_small)")
    missing_fields: List[str] = Field(default_factory=list, description="Ключевые поля, которые не прочитались")
    data: Optional[PassportData] = Field(None, description="Есть и при incomplete_fields: то, что удалось прочитать")
    processing_time_sec: float = Field(..., description="Время обработки в секундах")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # The models load in the background: the page and /health answer at once ("loading"), recognition says 503 until ready.
    threading.Thread(target=load_models, daemon=True, name="passport-models").start()
    yield
    with _pipeline_lock:                  # never pull the pipeline from under a running recognition
        globals()["ocr_pipeline"] = None


def load_models() -> None:
    global ocr_pipeline, load_error
    print(f"Загрузка моделей RussianDocsOCR ({OCR_MODE}) в память...", flush=True)
    try:
        from document_processing import Pipeline

        pipeline = Pipeline(device=None, ocr=OCR_MODE)
    except Exception as exc:  # noqa: BLE001 - no RussianDocsOCR, no memory, ...: keep serving, explain on /health
        load_error = f"{type(exc).__name__}: {exc} (Python: {sys.executable})"
        if isinstance(exc, ImportError):
            load_error += (" - в этом Python нет RussianDocsOCR. Запустите сервис из папки, где он установлен "
                           "(start.py --passports-dir C:\\services\\passport_analyzer), или установите: "
                           "venv\\Scripts\\pip install git+https://github.com/protei300/RussianDocsOCR.git")
        print(f"Модели не загрузились: {load_error}", flush=True)
        return
    load_error = None
    ocr_pipeline = pipeline
    print("Модели паспорта загружены.", flush=True)


app = FastAPI(
    title="Passport OCR API",
    description="Распознавание главного разворота паспорта РФ (RussianDocsOCR).",
    version="1.1.0",
    lifespan=lifespan,
)


def document_kind(doctype: Optional[str]) -> str:
    """INTPASSPORT_2011 -> passport_main. The registration page is INTPASSPORTADDR (it also contains 'INTPASSPORT'),
    the foreign passport EXTPASSPORT*: neither is the main spread."""
    dt = (doctype or "").upper()
    if dt.startswith("INTPASSPORTADDR"):
        return "passport_registration"
    if dt.startswith("INTPASSPORT"):
        return "passport_main"
    if dt.startswith("EXTPASSPORT"):
        return "foreign_passport"
    if not dt or dt == "NONE":
        return "unknown"
    return "other"


def extract_series_and_number(fields: dict) -> tuple:
    digits = re.sub(r"\D", "", fields.get("Licence_number") or "")
    if len(digits) == 10:
        return digits[:4], digits[4:]
    series = re.sub(r"\D", "", fields.get("Series") or "")
    number = re.sub(r"\D", "", fields.get("Number") or "")
    return series, number


def name_case(value: Optional[str]) -> str:
    """ИВАНОВА-ПЕТРОВА -> Иванова-Петрова, АЛИ ОГЛЫ -> Али Оглы (str.capitalize would give Иванова-петрова)."""
    value = re.sub(r"\s+", " ", (value or "").strip())
    return re.sub(r"[^\s\-]+", lambda m: m.group(0)[:1].upper() + m.group(0)[1:].lower(), value)


def collect_warnings(quality: dict, doc_conf: float, checks: dict, gate: Optional[dict] = None) -> List[str]:
    warnings = []
    if isinstance(gate, dict) and gate.get("status") in ("reject", "warn"):
        for reason in gate.get("reasons") or []:
            if isinstance(reason, dict) and reason.get("severity") in ("reject", "warn") and reason.get("code"):
                warnings.append(f"quality_{reason['severity']}:{reason['code']}")
    if quality.get("Glare") == "bad":
        warnings.append("glare_detected")
    if quality.get("Blur") == "bad":
        warnings.append("blur_detected")
    if quality.get("LCDSpoofing") == "FAKE":
        warnings.append("screen_photo_suspected")
    if quality.get("PrintSpoofing") == "FAKE":
        warnings.append("printed_copy_suspected")
    if doc_conf < MIN_DOC_CONF:
        warnings.append("low_confidence")
    for name, verdict in sorted((checks or {}).items()):
        if isinstance(verdict, dict) and verdict.get("status") == "mismatch":
            warnings.append(f"field_mismatch:{name}")
    return warnings


def build_response(raw_result, time_sec: Optional[float] = None) -> PassportRecognitionResponse:
    fields = raw_result.ocr or {}
    normalized = getattr(raw_result, "ocr_normalized", None) or {}     # dd.mm.yyyy even for worded dates
    quality = raw_result.quality or {}
    checks = getattr(raw_result, "field_checks", None) or {}
    doctype = raw_result.doctype
    if time_sec is None:
        time_sec = (raw_result.timings or {}).get("total", 0)
    time_sec = round(float(time_sec), 2)
    try:
        doc_conf = round(float(quality.get("DocConf") or 0), 2)
    except (TypeError, ValueError):
        doc_conf = 0.0
    gate = getattr(raw_result, "quality_gate", None)
    warnings = collect_warnings(quality, doc_conf, checks, gate)
    kind = document_kind(doctype)
    common = dict(document_type=kind, detected_type=doctype, confidence=doc_conf, warnings=warnings,
                  processing_time_sec=time_sec)

    if kind != "passport_main":
        return PassportRecognitionResponse(status="failed", error_code="not_main_passport", **common)
    if not fields or (isinstance(gate, dict) and gate.get("stopped")):
        # the pipeline stopped before reading (too small, too dark, ...): say so, not "fields missing"
        return PassportRecognitionResponse(status="failed", error_code="unreadable_image", **common)

    def text(*keys: str) -> Optional[str]:
        for k in keys:
            v = (fields.get(k) or "").strip()
            if v:
                return v
        return None

    def date(key: str) -> Optional[str]:
        return normalized.get(key) or text(key)

    last_name = name_case(fields.get("Last_name_ru"))
    first_name = name_case(fields.get("First_name_ru"))
    middle_name = name_case(fields.get("Middle_name_ru"))
    series, number = extract_series_and_number(fields)
    data = PassportData(
        full_name=" ".join(filter(None, [last_name, first_name, middle_name])) or None,
        last_name=last_name or None,
        first_name=first_name or None,
        middle_name=middle_name or None,
        birth_date=date("Birth_date"),
        birth_place=text("Birth_place_ru", "Birth_place"),
        gender=text("Sex_ru", "Gender"),
        series=series or None,
        number=number or None,
        issue_date=date("Issue_date"),
        # the library's field is Issue_organization_ru (with a z)
        issued_by=text("Issue_organization_ru", "Issue_organisation_ru", "Issued_by"),
        department_code=text("Issue_organisation_code", "Issue_organization_code", "Issue_code"),
    )

    missing = [name for name, ok in (("last_name", last_name), ("first_name", first_name),
                                     ("series", len(series) == 4), ("number", len(number) == 6),
                                     ("birth_date", data.birth_date)) if not ok]
    if missing:
        return PassportRecognitionResponse(status="failed", error_code="incomplete_fields", missing_fields=missing,
                                           data=data, **common)
    return PassportRecognitionResponse(status="success", data=data, **common)


def recognize_file(path: str) -> PassportRecognitionResponse:
    """One image through the pipeline (serialised: the pipeline is not thread-safe)."""
    started = time.perf_counter()
    with _pipeline_lock:
        raw_result = ocr_pipeline.process_img(path)
    return build_response(raw_result, time.perf_counter() - started)


@app.get("/health", tags=["System"])
async def health_check():
    return {"status": "ok", "model_loaded": ocr_pipeline is not None, "ocr_mode": OCR_MODE, "load_error": load_error}


@app.post(
    "/api/v1/passport/recognize",
    response_model=PassportRecognitionResponse,
    tags=["OCR"],
    summary="Распознать главный разворот паспорта РФ",
)
async def recognize_passport(file: UploadFile = File(..., description="Фото или скан разворота с фотографией")):
    if ocr_pipeline is None:
        raise HTTPException(status_code=503, detail=f"Модель не загрузилась: {load_error}" if load_error
                            else "Модель еще загружается.")

    suffix = Path(file.filename or "").suffix.lower()
    ctype = (file.content_type or "").lower()
    if not (ctype.startswith("image/") or suffix in IMAGE_SUFFIXES):
        raise HTTPException(status_code=400, detail="Нужно изображение (JPG, PNG, WEBP).")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Пустой файл.")
    if len(content) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="Файл больше 15 МБ.")

    fd, tmp_path = tempfile.mkstemp(suffix=suffix if suffix in IMAGE_SUFFIXES else ".jpg")
    try:
        with open(fd, "wb", closefd=True) as tmp:
            tmp.write(content)
        started = time.perf_counter()
        try:
            return await run_in_threadpool(recognize_file, tmp_path)
        except Exception as exc:  # noqa: BLE001 - a file OpenCV cannot read, a model error: a clear answer
            return PassportRecognitionResponse(
                status="failed", error_code="unreadable_image", document_type="unknown", confidence=0.0,
                warnings=[f"error:{type(exc).__name__}"], processing_time_sec=round(time.perf_counter() - started, 2))
    finally:
        remove_quietly(tmp_path)


def remove_quietly(path: str) -> None:
    """Windows: the file may still be open in the worker thread (client gone): retry later instead of failing."""
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError:
        threading.Timer(30, lambda: os.path.exists(path) and os.remove(path)).start()
