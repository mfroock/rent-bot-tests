from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import tempfile
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Optional, List, Any
from fastapi import FastAPI, UploadFile, File, HTTPException
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from pypdf import PdfReader

# PaddleOCR импортируется лениво (в lifespan), чтобы парсер можно было тестировать без Paddle.
ocr_engine: Optional[Any] = None

# Движок OCR для картинок: RECEIPT_OCR=auto (по умолчанию) | tesseract | paddle.
# auto = Tesseract, если он установлен с русским языком, иначе PaddleOCR.
# Причина: модель PaddleOCR "ru" на мелком тексте скриншотов теряет буквы
# ("Статс", "еревод", "S OOO" вместо "3 000 ₽"), а Tesseract читает такие экраны почти без ошибок.
TESSERACT_WINDOWS_PATHS = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
)
_tesseract_cache: dict = {}


def find_tesseract() -> Optional[str]:
    """Путь к tesseract с языком rus или None. Результат кэшируется."""
    if "cmd" in _tesseract_cache:
        return _tesseract_cache["cmd"]
    candidates = [os.environ.get("TESSERACT_CMD"), shutil.which("tesseract"), *TESSERACT_WINDOWS_PATHS]
    found = None
    for cmd in candidates:
        if not cmd or not os.path.isfile(cmd):
            continue
        try:
            out = subprocess.run([cmd, "--list-langs"], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if "rus" in (out.stdout + out.stderr).split():
            found = cmd
            break
    _tesseract_cache["cmd"] = found
    return found


def ocr_backend() -> str:
    mode = os.environ.get("RECEIPT_OCR", "auto").strip().lower()
    if mode == "paddle":
        return "paddle"
    if mode == "tesseract" or find_tesseract():
        return "tesseract"
    return "paddle"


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
    if ocr_backend() == "tesseract":
        cmd = find_tesseract()
        if not cmd:
            raise RuntimeError("RECEIPT_OCR=tesseract, но tesseract с языком rus не найден")
        print(f"OCR: Tesseract ({cmd})")
        ocr_engine = "tesseract"
    else:
        from paddleocr import PaddleOCR

        print("OCR: Tesseract не найден, загрузка моделей PaddleOCR (ru) в память...")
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
    if ocr_backend() == "tesseract":
        return extract_text_tesseract(file_path)
    return extract_text_paddle(file_path)


def extract_text_tesseract(file_path: str) -> List[str]:
    """Tesseract по увеличенной в 3 раза серой картинке (скриншоты телефона мелкие: ~430 px в ширину)."""
    from PIL import Image, ImageOps

    cmd = find_tesseract()
    if not cmd:
        raise RuntimeError("tesseract с языком rus не найден (установите его или задайте TESSERACT_CMD)")

    with Image.open(file_path) as src:
        img = ImageOps.exif_transpose(src).convert("L")
    if img.width < 1500:
        k = min(3.0, 1500 / img.width)
        img = img.resize((int(img.width * k), int(img.height * k)), Image.LANCZOS)

    fd, png_path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        img.save(png_path)
        try:
            proc = subprocess.run(
                [cmd, png_path, "stdout", "-l", "rus+eng", "--psm", "4"],
                capture_output=True, timeout=120,
            )
        except subprocess.TimeoutExpired as e:  # run() уже убил процесс tesseract
            raise RuntimeError("tesseract не уложился в 120 с") from e
    finally:
        os.remove(png_path)
    if proc.returncode != 0:
        raise RuntimeError(f"tesseract завершился с кодом {proc.returncode}: {proc.stderr.decode('utf-8', 'replace')[-300:]}")
    text = proc.stdout.decode("utf-8", "replace")
    return [re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip()]


def extract_text_paddle(file_path: str) -> List[str]:
    """PaddleOCR: склеивает слова, стоящие на одной горизонтальной линии (по Y-координате)."""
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

# Строки с реквизитами банка ПОЛУЧАТЕЛЯ: по ним нельзя определять банк отправителя
# (в PDF Озон Банка написано «Банк-получатель ПАО Сбербанк»).
RECIPIENT_BANK_LINE = re.compile(r"банк[\s-]*получател|\bбик\b|корр\w*\.?\s*сч|\bк/с\b|\bинн\b")

BANKS = [
    ("Озон Банк", ["озон банк", "ozon банк", "ozon bank"]),
    ("Т-Банк", ["т-банк", "тинькофф", "t-bank", "tinkoff", "тбанк", "tbank"]),
    ("Сбербанк", ["сбербанк", "сбер банк", "сбер", "sberbank", "sber"]),
    ("Альфа-Банк", ["альфа-банк", "альфабанк", "alfa-bank"]),
    ("ВТБ", ["втб", "vtb"]),
    ("Райффайзенбанк", ["райффайзен", "raiffeisen"]),
    ("Яндекс Пэй", ["яндекс пэй", "yandex pay"]),
    ("СБП", ["система быстрых платежей", "сбп"]),
]
# Слабые признаки — только если ни одно название банка не найдено
WEAK_BANK_HINTS = [("Т-Банк", ["rub.", "квитанция"])]


def detect_bank(full_text_lower: str) -> Optional[str]:
    text = "\n".join(
        line for line in full_text_lower.splitlines() if not RECIPIENT_BANK_LINE.search(line)
    )
    for bank_title, keywords in BANKS + WEAK_BANK_HINTS:
        if any(kw in text for kw in keywords):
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
        r"(?<![А-Яа-яЁёA-Za-z])([оoОO]+)(?=\s*\d)",  # не трогаем «о» в конце слова: «Итого 1 500»
        lambda m: "0" * len(m.group(1)),
        fixed,
    )
    return fixed


# Голое число после такой подписи — не сумма (код авторизации, номер документа и т.п.)
# Проверяется только по началу предыдущей строки-подписи («Код авторизации», «Номер документа»),
# чтобы «Перевод по номеру телефона» не отбрасывал сумму под ним.
NOT_AMOUNT_LABEL = re.compile(r"^\s*(код|номер|№|документ|телефон|бик|инн)\b")
BARE_AMOUNT_LINE = re.compile(r"^\s*[-−]?\s*[\d\s]+(?:[.,]\d{1,2})?\s*(?:₽|руб\.?|[рpr$])?\s*$", re.IGNORECASE)
AMOUNT_LABEL = re.compile(r"сумма|итого|списан|к оплате")


def parse_amount(lines: List[str]) -> Optional[float]:
    candidates = []

    for idx, raw_line in enumerate(lines):
        line = normalize_ocr_digits(raw_line)
        lower = line.lower()
        prev_lower = lines[idx - 1].lower() if idx > 0 else ""
        # Подпись «Сумма» на строке выше считается, только если сама строка — одна сумма
        # (иначе «Сумма» + «Комиссия 50 ₽» дало бы комиссии такой же приоритет).
        labelled = bool(AMOUNT_LABEL.search(lower)) or (
            bool(AMOUNT_LABEL.search(prev_lower)) and bool(BARE_AMOUNT_LINE.match(line))
        )

        if "остаток" in lower or "баланс" in lower or "+7" in line or "→" in line:
            continue

        matches = re.findall(
            r"(?:[-−]\s*)?(?<!\d)((?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,]\d{1,2})?)\s*(?:₽|руб\.?|rub\b\.?|[рpr]\b)",
            line,
            re.IGNORECASE,
        )
        for m in matches:
            clean_num = re.sub(r"\s", "", m).replace(",", ".")
            try:
                val = float(clean_num)
                if 10.0 <= val <= 1_000_000.0:
                    priority = 3 if ("перевод" in lower or line.strip().startswith(("-", "−"))) else 2
                    if labelled:
                        priority += 2
                    candidates.append((priority, val))
            except ValueError:
                continue

        standalone_match = re.match(r"^\s*[-−]?\s*(\d[\d\s]{1,9}(?:[.,]\d{1,2})?)\s*$", line)
        if standalone_match:
            clean_num = re.sub(r"\s", "", standalone_match.group(1)).replace(",", ".")
            try:
                val = float(clean_num)
                if 10.0 <= val <= 1_000_000.0 and (labelled or not NOT_AMOUNT_LABEL.search(prev_lower)):
                    candidates.append((3 if labelled else 1, val))
            except ValueError:
                continue

    if not candidates:
        return None

    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1]


# «Получатель Ольга К.», «ФИО получателя» + имя на следующей строке. Не «Банк-получатель», не «Телефон получателя».
RECIPIENT_LABEL = re.compile(r"^\s*(?:фио\s+)?получател[ьяю]\b[:\s]*(.*)$", re.IGNORECASE)
NAME_LINE = re.compile(r"^[А-ЯЁA-Z][А-ЯЁа-яёA-Za-z.\-]*(?:\s+[А-ЯЁA-Z][А-ЯЁа-яёA-Za-z.\-]*){0,3}$")
# Номер телефона отдельным числом: не кусок счёта / БИК / корр. счёта, не телефон поддержки банка
PHONE_RE = re.compile(r"(?<![\d+])(\+7|8)[\s\-]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}(?!\d)")
NOT_PHONE_LINE = re.compile(r"\bсч[её]т(?:а|у|ом|е)?\b|\bбик\b|\bкорр|\bинн\b|поддержк|документ|авторизац|квитанц",
                            re.IGNORECASE)
# Подписи на чеке, которые выглядят как имя («Перевод», «Сумма») — не получатель
NOT_A_NAME = {"получатель", "получателя", "отправитель", "перевод", "сумма", "итого", "комиссия", "телефон", "статус",
              "операция", "карта", "счёт", "счет", "банк", "квитанция", "чек", "дата", "описание", "подробности"}


def _name(text: str) -> Optional[str]:
    """«Ольга К.», «Ольга Константиновна К.»: 2-4 слова, ни одно не подпись чека."""
    text = re.sub(r"\bI\.", "Г.", text.strip())
    words = text.split()
    if not NAME_LINE.match(text) or len(words) < 2 or any(w.lower().strip(".:") in NOT_A_NAME for w in words):
        return None
    return text


def parse_recipient(lines: List[str]) -> tuple[Optional[str], Optional[str]]:
    phone = None
    recipient = None
    name_before_phone = None

    for i, line in enumerate(lines):
        if not phone and not NOT_PHONE_LINE.search(line):
            full_phone_match = PHONE_RE.search(line)
            # Учитываем возможную подмену цифры '4' на '+' в коротком формате (например, '304-3+-63')
            normalized_phone_line = re.sub(r"(?<=\d)\+(?=\d|-)", "4", line)
            short_phone_match = re.search(r"(?<![\d*])(\d{3})-(\d{2})-(\d{2})(?!\d)", normalized_phone_line)
            if full_phone_match:
                digits = re.sub(r"\D", "", full_phone_match.group(0))
                if len(digits) == 11:
                    phone = "+7" + digits[1:]
            elif short_phone_match:
                phone = f"{short_phone_match.group(1)}-{short_phone_match.group(2)}-{short_phone_match.group(3)}"
            if phone and i > 0:                      # имя строкой выше телефона (Т-Банк: «Ксения Г.» / «304-34-63»)
                name_before_phone = _name(lines[i - 1])

        label = RECIPIENT_LABEL.match(line)
        if label and not recipient:
            rest = label.group(1).strip()
            if rest:
                recipient = rest
            elif i + 1 < len(lines):
                recipient = _name(lines[i + 1])

    return recipient or name_before_phone, phone


RU_MONTHS = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6, "июля": 7, "августа": 8,
             "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12}


def parse_date(full_text: str) -> Optional[str]:
    dt_match = re.search(r"\b(\d{2}\.\d{2}\.\d{4}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)\b", full_text)
    if dt_match:
        return dt_match.group(1)
    m = re.search(r"\b(\d{1,2})\s+(" + "|".join(RU_MONTHS) + r")\s+(\d{4})(?!\d)(?:\s*[,в]?\s*(\d{1,2}:\d{2}(?::\d{2})?))?",
                  full_text, re.IGNORECASE)
    if not m:
        return None
    out = f"{int(m.group(1)):02d}.{RU_MONTHS[m.group(2).lower()]:02d}.{m.group(3)}"
    return out + (" " + m.group(4) if m.group(4) else "")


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
    if any(kw in full_text_lower.replace("ё", "е") for kw in rejected_keywords):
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
        try:
            if is_pdf:
                lines = await run_in_threadpool(extract_text_from_pdf, tmp_path)
            else:
                lines = await run_in_threadpool(extract_text_from_image, tmp_path)
        except Exception:  # noqa: BLE001 - битый PDF / не картинка: ответ «не чек», а не HTTP 500
            lines = []

        elapsed = round(time.perf_counter() - start_time, 2)
        return build_receipt_response(lines, time_sec=elapsed)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
