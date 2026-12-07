from __future__ import annotations  # Python 3.8: tuple[...] hints
import os
import re
import time
import tempfile
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Optional, List, Any
from fastapi import FastAPI, UploadFile, File, HTTPException
from pydantic import BaseModel, Field
from pypdf import PdfReader

# PaddleOCR импортируется лениво (в lifespan), чтобы парсер можно было тестировать без Paddle.
ocr_engine: Optional[Any] = None


class ReceiptData(BaseModel):
    amount: Optional[float] = Field(None, example=3000.0, description="Сумма платежа")
    currency: str = Field("RUB", example="RUB", description="Валюта платежа")
    bank_name: Optional[str] = Field(None, example="Т-Банк", description="Банк отправителя или система (СБП)")
    recipient_name: Optional[str] = Field(None, example="Ксения Г.", description="Имя получателя")
    recipient_phone: Optional[str] = Field(None, example="+79653043463", description="Телефон получателя (если указан)")
    operation_date: Optional[str] = Field(None, example="28.11.2026 18:05", description="Дата и время операции (если есть на чеке)")
    operation_status: str = Field("executed", example="executed", description="Статус транзакции: executed или rejected")


class ReceiptRecognitionResponse(BaseModel):
    status: str = Field(..., description="Статус распознавания: success или failed")
    error_code: Optional[str] = Field(None, description="Причина неудачи: not_a_receipt, operation_rejected, amount_not_found")
    data: Optional[ReceiptData] = None
    raw_lines: Optional[List[str]] = Field(None, description="Сырые распознанные строки OCR для отладки")
    processing_time_sec: float = Field(..., description="Время обработки в секундах")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global ocr_engine
    from paddleocr import PaddleOCR

    print("Загрузка моделей PaddleOCR (ru) в память...")
    ocr_engine = PaddleOCR(use_angle_cls=True, lang="ru", show_log=False, enable_mkldnn=False)
    print("Сервер чеков запущен! Swagger: http://127.0.0")
    yield
    ocr_engine = None


app = FastAPI(
    title="Receipt & Payment OCR API",
    description="Stateless REST API для распознавания чеков, скриншотов переводов и PDF-квитанций",
    version="1.0.0",
    lifespan=lifespan,
)

def extract_text_from_pdf(file_path: str) -> List[str]:
    reader = PdfReader(file_path)
    lines = []
    for page in reader.pages:
        text = page.extract_text() or ""
        lines.extend([line.strip() for line in text.splitlines() if line.strip()])
    return lines


def extract_text_from_image(file_path: str) -> List[str]:
    """Извлекает текст и склеивает слова, стоящие на одной горизонтальной линии (по Y-координате)."""
    result = ocr_engine.ocr(file_path, cls=True)
    if not result or not result[0]:
        return []

    boxes_with_text = []
    for item in result[0]:
        if len(item) >= 2 and isinstance(item[1], (list, tuple)) and len(item[1]) >= 1:
            box = item[0]
            text = str(item[1][0]).strip()
            if text:
                y_center = sum(pt[1] for pt in box) / 4.0
                x_left = min(pt[0] for pt in box)
                boxes_with_text.append((y_center, x_left, text))

    boxes_with_text.sort(key=lambda b: b[0])

    grouped_lines: List[List[tuple]] = []
    for y, x, text in boxes_with_text:
        if not grouped_lines or abs(y - grouped_lines[-1][0][0]) > 15:
            grouped_lines.append([(y, x, text)])
        else:
            grouped_lines[-1].append((y, x, text))

    clean_lines = []
    for line_items in grouped_lines:
        line_items.sort(key=lambda b: b[1])
        clean_lines.append(" ".join(b[2] for b in line_items))

    return clean_lines

def detect_bank(full_text_lower: str) -> Optional[str]:
    banks = [
        ("Т-Банк", ["т-банк", "тинькофф", "t-bank", "tinkoff", "rub.", "квитанция"]),
        ("Сбербанк", ["сбербанк", "сбер", "sberbank", "sber"]),
        ("Альфа-Банк", ["альфа-банк", "альфабанк", "alfa-bank"]),
        ("ВТБ", ["втб", "vtb"]),
        ("Райффайзенбанк", ["райффайзен", "raiffeisen"]),
        ("Озон Банк", ["озон банк", "ozon банк", "ozon bank"]),
        ("Яндекс Пэй", ["яндекс пэй", "yandex pay"]),
        ("СБП", ["система быстрых платежей", "сбп"]),
    ]
    for bank_title, keywords in banks:
        if any(kw in full_text_lower for kw in keywords):
            return bank_title
    return None


def normalize_ocr_digits(text: str) -> str:
    """Исправляет частые OCR-подмены букв вместо цифр в суммах (например, '3 ооо Р' -> '3 000 Р')."""
    # Заменяем все подряд идущие 'о'/'o' после цифры и возможного пробела на нули
    fixed = re.sub(
        r"(\d\s*)([оoОO]+)",
        lambda m: m.group(1) + "0" * len(m.group(2)),
        text,
    )
    # Заменяем ведущие 'о'/'o', если сразу за ними идут цифры
    fixed = re.sub(
        r"([оoОO]+)(?=\s*\d)",
        lambda m: "0" * len(m.group(1)),
        fixed,
    )
    return fixed


def parse_amount(lines: List[str]) -> Optional[float]:
    candidates = []

    for raw_line in lines:
        line = normalize_ocr_digits(raw_line)
        lower = line.lower()

        if "остаток" in lower or "баланс" in lower or "+7" in line or "→" in line:
            continue

        matches = re.findall(
            r"(?:[-−]\s*)?(\d[\d\s]{0,10}(?:[.,]\d{1,2})?)\s*(?:₽|руб\.?|[рpr]\b)",
            line,
            re.IGNORECASE,
        )
        for m in matches:
            clean_num = m.replace(" ", "").replace(",", ".")
            try:
                val = float(clean_num)
                if 10.0 <= val <= 1_000_000.0:
                    priority = 3 if ("перевод" in lower or line.strip().startswith(("-", "−"))) else 2
                    candidates.append((priority, val))
            except ValueError:
                continue

        standalone_match = re.match(r"^\s*[-−]?\s*(\d[\d\s]{1,9}(?:[.,]\d{1,2})?)\s*$", line)
        if standalone_match:
            clean_num = standalone_match.group(1).replace(" ", "").replace(",", ".")
            try:
                val = float(clean_num)
                if 10.0 <= val <= 1_000_000.0:
                    candidates.append((2, val))
            except ValueError:
                continue

    if not candidates:
        return None

    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


def parse_recipient(lines: List[str]) -> tuple[Optional[str], Optional[str]]:
    phone = None
    recipient = None

    for i, line in enumerate(lines):
        full_phone_match = re.search(r"(\+7|8)[\s\-()]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}", line)
        # Учитываем возможную подмену цифры '4' на '+' в коротком формате (например, '304-3+-63')
        normalized_phone_line = re.sub(r"(?<=\d)\+(?=\d|-)", "4", line)
        short_phone_match = re.search(r"\b(\d{3})[\-\s]?(\d{2})[\-\s]?(\d{2})\b", normalized_phone_line)

        if full_phone_match and not phone:
            digits = re.sub(r"\D", "", full_phone_match.group(0))
            if len(digits) == 11:
                phone = "+7" + digits[1:]
        elif short_phone_match and not phone:
            phone = f"{short_phone_match.group(1)}-{short_phone_match.group(2)}-{short_phone_match.group(3)}"

        if phone and not recipient and i > 0:
            prev_line = lines[i - 1].strip()
            prev_line_clean = re.sub(r"\bI\.", "Г.", prev_line)
            if re.match(r"^[А-ЯЁ][а-яё]+(?:\s+[А-ЯЁ]\.?)?$", prev_line_clean):
                recipient = prev_line_clean

        rec_match = re.search(r"получатель[:\s]+([А-ЯЁа-яё\s.]+)", line, re.IGNORECASE)
        if rec_match and not recipient:
            recipient = rec_match.group(1).strip()

    return recipient, phone


def parse_date(full_text: str) -> Optional[str]:
    dt_match = re.search(r"\b(\d{2}\.\d{2}\.\d{4}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)\b", full_text)
    return dt_match.group(1) if dt_match else None

def build_receipt_response(lines: List[str], time_sec: float) -> ReceiptRecognitionResponse:
    if not lines:
        return ReceiptRecognitionResponse(
            status="failed",
            error_code="not_a_receipt",
            processing_time_sec=time_sec,
        )

    full_text = "\n".join(lines)
    full_text_lower = full_text.lower()

    rejected_keywords = ["отклонен", "ошибка перевода", "не выполнен", "отменен"]
    if any(kw in full_text_lower for kw in rejected_keywords):
        return ReceiptRecognitionResponse(
            status="failed",
            error_code="operation_rejected",
            data=ReceiptData(
                amount=parse_amount(lines),
                bank_name=detect_bank(full_text_lower),
                operation_status="rejected",
            ),
            processing_time_sec=time_sec,
        )

    payment_keywords = ["перевод", "еревод", "квитанция", "чек", "оплата", "сбп", "получатель", "итого", "сумма", "выполнено", "доставлен"]
    amount = parse_amount(lines)

    if not any(kw in full_text_lower for kw in payment_keywords) and amount is None:
        return ReceiptRecognitionResponse(
            status="failed",
            error_code="not_a_receipt",
            processing_time_sec=time_sec,
        )

    if amount is None:
        return ReceiptRecognitionResponse(
            status="failed",
            error_code="amount_not_found",
            raw_lines=lines,
            processing_time_sec=time_sec,
        )

    recipient_name, recipient_phone = parse_recipient(lines)

    return ReceiptRecognitionResponse(
        status="success",
        error_code=None,
        data=ReceiptData(
            amount=amount,
            currency="RUB",
            bank_name=detect_bank(full_text_lower),
            recipient_name=recipient_name,
            recipient_phone=recipient_phone,
            operation_date=parse_date(full_text),
            operation_status="executed",
        ),
        processing_time_sec=time_sec,
    )


@app.get("/health", tags=["System"])
async def health_check():
    return {"status": "ok", "model_loaded": ocr_engine is not None}


@app.post(
    "/api/v1/receipt/recognize",
    response_model=ReceiptRecognitionResponse,
    tags=["OCR"],
    summary="Распознать чек или скриншот перевода",
)
async def recognize_receipt(file: UploadFile = File(..., description="Скриншот перевода (JPG, PNG) или PDF-квитанция")):
    start_time = time.perf_counter()

    if ocr_engine is None:
        raise HTTPException(status_code=503, detail="Модель еще загружается.")

    suffix = Path(file.filename or "receipt.jpg").suffix.lower()
    is_pdf = file.content_type == "application/pdf" or suffix == ".pdf"
    is_image = (file.content_type or "").startswith("image/") or suffix in {".jpg", ".jpeg", ".png", ".webp"}

    if not is_pdf and not is_image:
        raise HTTPException(status_code=400, detail="Поддерживаются только изображения (JPG, PNG, WEBP) и PDF.")

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix or ".jpg") as tmp:
        tmp.write(await file.read())
        tmp_path = tmp.name

    try:
        if is_pdf:
            lines = extract_text_from_pdf(tmp_path)
        else:
            lines = extract_text_from_image(tmp_path)

        elapsed = round(time.perf_counter() - start_time, 2)
        return build_receipt_response(lines, time_sec=elapsed)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
