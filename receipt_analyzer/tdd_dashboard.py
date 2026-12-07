"""TDD-контроллер парсера чеков.

Запуск дашборда:   uvicorn tdd_dashboard:dashboard_app --port 8001   (или: python tdd_dashboard.py)
Разовая проверка:  python tdd_dashboard.py --check                   (код выхода 0, если порог пройден)

Как работает цикл:
  1. Прогоняем api.py по test_receipts и сравниваем с ground_truth.json (итерация 0 = исходный код).
  2. Пока точность ниже порога — вызываем ИИ-агента (например, локальный Qwen Code), он правит api.py.
  3. Новый api.py принимается, только если точность не упала и в нём нет захардкоженных
     сумм/имён файлов из эталона. Иначе файл автоматически откатывается к лучшей версии.
  4. Каждая версия api.py сохраняется в tdd_runs/<время>/iter_NN.py — её можно открыть в дашборде.

Результаты PaddleOCR кэшируются в ocr_cache.json (по хэшу картинки), поэтому OCR выполняется
один раз, а все последующие прогоны занимают доли секунды.
"""
import argparse
import copy
import hashlib
import math
import importlib.util
import io
import itertools
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import tokenize
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
RECEIPT_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}

QWEN_PRESET = (
    'qwen --yolo -p "Прочитай tdd_report.json. Исправь логику парсинга в api.py '
    "(normalize_ocr_digits, parse_amount, detect_bank, build_receipt_response), чтобы упавшие чеки "
    "проходили, а уже прошедшие не сломались. Смотри поле raw_lines - это реальный текст OCR. "
    "После правки проверь себя командой: python tdd_dashboard.py --check . "
    "Строго запрещено хардкодить суммы, имена файлов, телефоны и имена людей из тестов - "
    "нужны общие правила, которые сработают на новых чеках. Не трогай ground_truth.json, "
    'tdd_dashboard.py и папку tests."'
)

# Файлы, которые агент не имеет права менять (иначе правка откатывается)
PROTECTED_FILES = ("ground_truth.json", "tdd_dashboard.py", "tests/test_tdd_dashboard.py")
# Имена, появление которых в коде api.py означает подглядывание в ответы
FORBIDDEN_NAMES = ("ground_truth", "tdd_report", "ocr_cache", "test_receipts")

dashboard_app = FastAPI(title="Receipt OCR TDD Dashboard")
# Только локальные Host-заголовки: защита от DNS-rebinding (API умеет запускать команды)
dashboard_app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

state: Dict[str, Any] = {
    "is_running": False,
    "stop_requested": False,
    "current_iteration": 0,
    "max_iterations": 6,
    "target_accuracy": 80.0,
    "last_accuracy": 0.0,
    "passed": 0,
    "total": 0,
    "target_reached": False,
    "status_message": "Ожидание запуска",
    "logs": [],
    "results": [],
    "history": [],
    "run_dir": "",
    "final_code": "",
    "config": {},
}


class RunConfig(BaseModel):
    target_file: str = "api.py"
    receipts_dir: str = "test_receipts"
    ground_truth_file: str = "ground_truth.json"
    target_accuracy: float = 80.0
    max_iterations: int = 6
    agent_command: str = ""
    agent_timeout_sec: int = 900
    eval_timeout_sec: int = 300


class GroundTruthPayload(BaseModel):
    ground_truth_file: str = "ground_truth.json"
    content: str


class InitGroundTruthPayload(RunConfig):
    overwrite: bool = False


class SaveReleasePayload(BaseModel):
    output_filename: str = "api_release.py"
    code: str


def add_log(msg: str):
    ts = time.strftime("%H:%M:%S")
    state["logs"].append(f"[{ts}] {msg}")
    if len(state["logs"]) > 400:
        del state["logs"][:-400]


def resolve_path(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else BASE_DIR / path


# ---------------------------------------------------------------------------
# Кэш OCR: прокси, который подменяет api.ocr_engine
# ---------------------------------------------------------------------------

def _default_engine_factory():
    from paddleocr import PaddleOCR  # тяжёлый импорт — только когда реально нужен OCR

    return PaddleOCR(use_angle_cls=True, lang="ru", show_log=False, enable_mkldnn=False)


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=lambda o: o.tolist() if hasattr(o, "tolist") else str(o)))


class CachedOCREngine:
    """Ведёт себя как PaddleOCR, но запоминает результат .ocr() по хэшу файла и аргументам.

    Модель Paddle загружается лениво — только при первом промахе кэша.
    Если агент начнёт передавать в .ocr() numpy-массивы (предобработка), они идут напрямую в Paddle.
    """

    def __init__(self, cache_file: Path, engine_factory: Callable[[], Any] = _default_engine_factory):
        self.cache_file = Path(cache_file)
        self._engine_factory = engine_factory
        self._engine = None
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.cache: Dict[str, Any] = self._read_disk()

    def _read_disk(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.cache_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def reload(self):
        """Подхватывает записи, добавленные другими процессами (например, `--check` агента)."""
        with self._lock:
            self.cache.update(self._read_disk())

    def _get_engine(self):
        if self._engine is None:
            add_log("Загрузка моделей PaddleOCR в память (только для новых картинок)...")
            self._engine = self._engine_factory()
            add_log("Модель PaddleOCR готова.")
        return self._engine

    @staticmethod
    def make_key(img_path: str, args: tuple, kwargs: dict) -> str:
        digest = hashlib.sha1(Path(img_path).read_bytes()).hexdigest()
        params = json.dumps({"args": list(args), "kwargs": kwargs}, sort_keys=True, default=str)
        return f"{digest}|{params}"

    def ocr(self, img, *args, **kwargs):
        if not isinstance(img, (str, os.PathLike)) or not Path(img).is_file():
            return self._get_engine().ocr(img, *args, **kwargs)
        key = self.make_key(str(img), args, kwargs)
        with self._lock:
            if key in self.cache:
                self.hits += 1
                return copy.deepcopy(self.cache[key])  # api.py может менять результат на месте
            self.misses += 1
            result = _jsonable(self._get_engine().ocr(str(img), *args, **kwargs))
            self.cache[key] = result
            self._save()
            return copy.deepcopy(result)

    def _save(self):
        # Сливаем с диском (там могут быть записи другого процесса) и пишем через уникальный tmp
        merged = self._read_disk()
        merged.update(self.cache)
        self.cache = merged
        tmp = self.cache_file.with_name(f"{self.cache_file.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
            for attempt in range(5):  # на Windows файл может быть кратко занят читателем
                try:
                    os.replace(tmp, self.cache_file)
                    return
                except PermissionError:
                    time.sleep(0.2 * (attempt + 1))
            add_log("Не удалось сохранить кэш OCR: файл занят другим процессом")
        except OSError as e:
            add_log(f"Не удалось сохранить кэш OCR: {e}")
        finally:
            tmp.unlink(missing_ok=True)

    def __getattr__(self, name):
        # Любые другие атрибуты PaddleOCR — из настоящего движка
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._get_engine(), name)


_ocr_engines: Dict[Path, CachedOCREngine] = {}


def get_ocr_engine(cache_file: Path) -> CachedOCREngine:
    cache_file = Path(cache_file).resolve()
    if cache_file not in _ocr_engines:
        _ocr_engines[cache_file] = CachedOCREngine(cache_file)
    return _ocr_engines[cache_file]


# ---------------------------------------------------------------------------
# Загрузка тестируемого файла и оценка
# ---------------------------------------------------------------------------

_module_counter = itertools.count()
_last_module_name: Optional[str] = None


def load_target_module(target_path: Path):
    """Импортирует target_path заново (свежая копия модуля на каждый прогон)."""
    global _last_module_name
    if _last_module_name:
        sys.modules.pop(_last_module_name, None)
    name = f"_tdd_target_{next(_module_counter)}"
    if str(target_path.parent) not in sys.path:
        sys.path.insert(0, str(target_path.parent))
    # Компилируем прямо из исходника: __pycache__ мог остаться от откаченной версии
    source = target_path.read_bytes().decode("utf-8")  # не-UTF-8 файл от агента = ошибка импорта
    code = compile(source, str(target_path), "exec", dont_inherit=True)
    spec = importlib.util.spec_from_file_location(name, target_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    _last_module_name = name
    exec(code, module.__dict__)
    return module


def compare_result(expected: dict, resp: dict) -> tuple:
    """Сравнивает ответ build_receipt_response с эталоном. Возвращает (passed, reason)."""
    actual_status = resp.get("status")
    actual_data = resp.get("data") or {}
    actual_amount = actual_data.get("amount")

    exp_status = expected.get("expected_status", "success")
    exp_amount = expected.get("expected_amount")
    exp_bank = expected.get("expected_bank")

    if actual_status != exp_status:
        return False, f"Статус: ждали '{exp_status}', получили '{actual_status}' ({resp.get('error_code')})"
    if exp_status == "success":
        if exp_amount is not None and (
            actual_amount is None
            or not math.isfinite(float(actual_amount))
            or abs(float(actual_amount) - float(exp_amount)) > 0.01
        ):
            return False, f"Сумма: ждали {exp_amount}, получили {actual_amount}"
        if exp_bank and actual_data.get("bank_name") != exp_bank:
            return False, f"Банк: ждали '{exp_bank}', получили '{actual_data.get('bank_name')}'"
    return True, "OK"


def evaluate(target_path: Path, receipts_dir: Path, ground_truth: dict, ocr_engine) -> dict:
    """Прогоняет все файлы эталона через target_path. Никогда не бросает исключений."""
    total = len(ground_truth)
    out = {"accuracy": 0.0, "passed": 0, "total": total, "results": [], "error": None}
    if total == 0:
        out["error"] = "Эталон пуст"
        return out

    try:
        module = load_target_module(target_path)
        module.ocr_engine = ocr_engine
    except (Exception, SystemExit) as e:  # синтаксическая ошибка, sys.exit() при импорте и т.п.
        out["error"] = f"Не удалось импортировать {target_path.name}: {type(e).__name__}: {e}"
        out["results"] = [
            {"file": f, "passed": False, "reason": out["error"], "actual": {}, "expected": exp, "raw_lines": []}
            for f, exp in ground_truth.items()
        ]
        return out

    passed = 0
    for filename, expected in ground_truth.items():
        file_path = receipts_dir / filename
        lines: List[str] = []
        actual: dict = {}
        if not file_path.exists():
            ok, reason = False, "Файл не найден в папке"
        else:
            try:
                if file_path.suffix.lower() == ".pdf":
                    lines = module.extract_text_from_pdf(str(file_path))
                else:
                    lines = module.extract_text_from_image(str(file_path))
                resp = module.build_receipt_response(lines, time_sec=0.0).model_dump()
                actual = resp.get("data") or {}
                ok, reason = compare_result(expected, resp)
            except (Exception, SystemExit) as e:
                ok, reason = False, f"Исключение в коде: {type(e).__name__}: {e}"
        passed += ok
        out["results"].append({
            "file": filename,
            "passed": ok,
            "reason": reason,
            "actual": actual,
            "expected": expected,
            "raw_lines": list(lines or []),
        })

    out["passed"] = passed
    out["accuracy"] = round(passed / total * 100, 2)
    return out


def evaluate_isolated(target_path: Path, receipts_dir: Path, gt_file: Path, timeout_sec: int) -> dict:
    """Та же оценка, но в отдельном процессе с таймаутом.

    Код от агента может зависнуть (катастрофический regex) или убить процесс —
    дашборд при этом должен выжить и откатить файл.
    """
    ground_truth = json.loads(gt_file.read_text(encoding="utf-8"))
    out_file = target_path.parent / f".tdd_eval_{os.getpid()}.json"
    out_file.unlink(missing_ok=True)
    cmd = [sys.executable, str(Path(__file__).resolve()), "--eval-json", str(out_file),
           "--target", str(target_path), "--receipts", str(receipts_dir), "--gt", str(gt_file)]
    error = None
    try:
        proc = subprocess.run(cmd, cwd=str(target_path.parent), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout_sec,
                              env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        if out_file.exists():
            return json.loads(out_file.read_text(encoding="utf-8"))
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        error = f"Процесс оценки завершился с кодом {proc.returncode}: {' / '.join(tail)}"
    except subprocess.TimeoutExpired:
        error = f"Оценка не уложилась в {timeout_sec} с (зависание в коде парсера?)"
    finally:
        out_file.unlink(missing_ok=True)
    return {
        "accuracy": 0.0, "passed": 0, "total": len(ground_truth), "error": error,
        "results": [{"file": f, "passed": False, "reason": error, "actual": {}, "expected": e, "raw_lines": []}
                    for f, e in ground_truth.items()],
    }


def write_report(report_path: Path, result: dict, target_accuracy: float, target_name: str,
                 last_attempt: Optional[dict] = None):
    failures = [
        {
            "file": r["file"],
            "reason": r["reason"],
            "expected": r["expected"],
            "actual_data": r["actual"],
            "raw_lines": r["raw_lines"],
        }
        for r in result["results"] if not r["passed"]
    ]
    payload = {
        "accuracy_percent": result["accuracy"],
        "target_accuracy": target_accuracy,
        "passed": result["passed"],
        "total": result["total"],
        "target_file": target_name,
        "passing_files": [r["file"] for r in result["results"] if r["passed"]],
        "failures": failures[:15],
        "import_error": result.get("error"),
        "rules": [
            f"Правь только {target_name}.",
            "Нельзя хардкодить суммы, имена файлов, телефоны и имена из тестов - иначе правка будет откачена.",
            "Если точность упадёт, правка будет автоматически откачена.",
            "Проверка: python tdd_dashboard.py --check",
        ],
    }
    if last_attempt:
        payload["previous_attempt"] = last_attempt
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Защита от хардкода
# ---------------------------------------------------------------------------

_TOKEN_SEP = "\x00"  # разделитель литералов: не совпадает с [ _\u00a0], поэтому "1, 250" != 1250


def _amount_pattern(amount: Optional[float]) -> Optional[str]:
    """Regex для суммы из эталона. Мелкие и круглые (кратные 1000) суммы не проверяем:
    100, 1000, 5000 — обычные константы в легитимных правилах (лимиты, пороги)."""
    if amount is None:
        return None
    value = float(amount)
    if value < 100 or (value.is_integer() and value % 1000 == 0):
        return None
    whole = int(value)
    groups = f"{whole:,}".split(",")
    int_part = r"[ _\u00a0]?".join(groups)
    frac = int(round((value - whole) * 100))
    if frac == 0:
        frac_part = r"(?:[.,]0+)?"
    elif frac % 10 == 0:
        frac_part = rf"[.,]{frac // 10}0?"
    else:
        frac_part = rf"[.,]{frac:02d}"
    return rf"(?<![\d.,]){int_part}{frac_part}(?![\d])"


def _code_literals(code: str) -> str:
    """Только строковые/числовые литералы и идентификаторы, без комментариев."""
    try:
        kinds = {tokenize.STRING, tokenize.NUMBER, tokenize.NAME}
        if hasattr(tokenize, "FSTRING_MIDDLE"):  # Python 3.12+: текст внутри f-строк
            kinds.add(tokenize.FSTRING_MIDDLE)
        toks = tokenize.generate_tokens(io.StringIO(code).readline)
        return _TOKEN_SEP.join(t.string for t in toks if t.type in kinds)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return code


def find_hardcoded_values(old_code: str, new_code: str, ground_truth: dict) -> List[str]:
    """Ищет суммы и имена файлов из эталона (и обращения к файлам с ответами),
    которые агент ДОБАВИЛ в код."""
    old_lit, new_lit = _code_literals(old_code), _code_literals(new_code)

    def count(token: str, text: str) -> int:
        return len(re.findall(rf"(?<!\w){re.escape(token)}(?!\w)", text))

    found = []
    for name in FORBIDDEN_NAMES:
        if new_lit.count(name) > old_lit.count(name):
            found.append(name)
    for filename, exp in ground_truth.items():
        stem = Path(filename).stem
        tokens = {filename}
        if len(stem) >= 4 and not stem.isdigit():  # "1", "2" и т.п. — слишком общие
            tokens.add(stem)
        for token in tokens:
            if count(token, new_lit) > count(token, old_lit):
                found.append(token)
        pattern = _amount_pattern(exp.get("expected_amount"))
        if pattern and len(re.findall(pattern, new_lit)) > len(re.findall(pattern, old_lit)):
            found.append(str(exp.get("expected_amount")))
    return sorted(set(found))


# ---------------------------------------------------------------------------
# Запуск ИИ-агента
# ---------------------------------------------------------------------------

def _kill_tree(proc: subprocess.Popen):
    try:
        if os.name == "nt":
            r = subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
            if r.returncode != 0 and proc.poll() is None:
                proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        proc.kill()


def build_agent_command(template: str, target_path: Path, report_path: Path) -> str:
    return (
        template.replace("{python}", f'"{sys.executable}"')
        .replace("{target}", str(target_path))
        .replace("{report}", str(report_path))
    )


def run_agent(command: str, cwd: Path, timeout_sec: int, target_accuracy: float = 80.0) -> Optional[int]:
    """Запускает агента, стримит его вывод в лог. Возвращает код выхода или None (таймаут/стоп)."""
    popen_kwargs = {}
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True
    # TDD_TARGET_ACCURACY — порог по умолчанию для `--check`, который агент запускает сам
    env = dict(os.environ, PYTHONIOENCODING="utf-8", TDD_TARGET_ACCURACY=str(target_accuracy))
    proc = subprocess.Popen(
        command,
        shell=True,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        **popen_kwargs,
    )

    def pump():
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                add_log(f"агент> {line[:400]}")

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    started = time.time()
    while proc.poll() is None:
        if state["stop_requested"]:
            add_log("Остановка: завершаю процесс агента...")
            _kill_tree(proc)
            reader.join(timeout=5)
            return None
        if time.time() - started > timeout_sec:
            add_log(f"Агент не уложился в {timeout_sec} с — процесс остановлен.")
            _kill_tree(proc)
            reader.join(timeout=5)
            return None
        time.sleep(0.5)
    reader.join(timeout=5)
    return proc.returncode


# ---------------------------------------------------------------------------
# TDD-цикл
# ---------------------------------------------------------------------------

def _publish(result: dict):
    state["last_accuracy"] = result["accuracy"]
    state["passed"] = result["passed"]
    state["total"] = result["total"]
    state["results"] = result["results"]


def _record(iteration: int, accuracy: Optional[float], passed: Optional[int], total: int,
            action: str, snapshot: str = ""):
    state["history"].append({
        "iteration": iteration,
        "accuracy": accuracy,
        "passed": passed,
        "total": total,
        "action": action,
        "snapshot": snapshot,
    })


def _snapshot(run_dir: Path, iteration: int, code: str, suffix: str = "") -> str:
    name = f"iter_{iteration:02d}{suffix}.py"
    (run_dir / name).write_text(code, encoding="utf-8")
    return name


def _read_protected() -> Dict[str, Optional[bytes]]:
    out = {}
    for rel in PROTECTED_FILES:
        p = BASE_DIR / rel
        out[rel] = p.read_bytes() if p.exists() else None
    return out


def _restore_protected(saved: Dict[str, Optional[bytes]]) -> List[str]:
    changed = []
    for rel, data in saved.items():
        p = BASE_DIR / rel
        current = p.read_bytes() if p.exists() else None
        if current != data:
            changed.append(rel)
            if data is None:
                p.unlink(missing_ok=True)
            else:
                p.write_bytes(data)
    return changed


def _agent_iteration(cfg: RunConfig, iteration: int, target_path: Path, receipts_dir: Path, gt_file: Path,
                     report_path: Path, ground_truth: dict, run_dir: Path, best: dict,
                     best_bytes: bytes) -> Optional[dict]:
    """Один вызов агента. Возвращает новый лучший результат, `best` (без изменений) или None (стоп).

    Гарантия: если правка не принята — по любой причине, включая исключения, —
    target_path возвращается к best_bytes, а защищённые файлы — к исходному виду.
    """
    report_name = target_path.name
    before_bytes = target_path.read_bytes()
    protected = _read_protected()
    accepted = False
    note: Optional[dict] = None
    try:
        command = build_agent_command(cfg.agent_command, target_path, report_path)
        try:
            rc = run_agent(command, target_path.parent, cfg.agent_timeout_sec, cfg.target_accuracy)
        except Exception as e:
            add_log(f"Ошибка запуска агента: {e}")
            state["status_message"] = "Ошибка запуска агента"
            return None
        add_log(f"Агент завершил работу (код {rc}).")

        if state["stop_requested"]:
            add_log("Цикл остановлен пользователем.")
            return None

        touched = _restore_protected(protected)
        if touched:
            msg = f"откат: агент изменил защищённые файлы ({', '.join(touched)})"
            add_log(f"Правка отклонена — {msg}.")
            _record(iteration, None, None, best["total"], msg)
            note = {"iteration": iteration, "outcome": f"правка откачена: {msg}"}
            return best

        after_bytes = target_path.read_bytes()
        if after_bytes.replace(b"\r\n", b"\n") == before_bytes.replace(b"\r\n", b"\n"):
            add_log("Агент не изменил файл.")
            _record(iteration, None, None, best["total"], "агент не изменил файл")
            note = {"iteration": iteration, "outcome": "файл не изменён — внеси правку в код"}
            return best

        try:
            after = after_bytes.decode("utf-8")
        except UnicodeDecodeError:
            msg = "откат: файл сохранён не в UTF-8"
            add_log(f"Правка отклонена — {msg}.")
            _record(iteration, None, None, best["total"], msg)
            note = {"iteration": iteration, "outcome": f"правка откачена: {msg}"}
            return best

        snap = _snapshot(run_dir, iteration, after)
        cheats = find_hardcoded_values(before_bytes.decode("utf-8", errors="replace"), after, ground_truth)
        if cheats:
            msg = f"откат: хардкод значений из эталона ({', '.join(cheats)})"
            add_log(f"Правка отклонена — {msg}.")
            _record(iteration, None, None, best["total"], msg, snap)
            note = {"iteration": iteration, "outcome": f"правка откачена: {msg}"}
            return best

        state["status_message"] = f"Итерация {iteration}: прогон тестов..."
        result = evaluate_isolated(target_path, receipts_dir, gt_file, cfg.eval_timeout_sec)
        add_log(f"Точность после правки: {result['accuracy']}% ({result['passed']}/{result['total']}), "
                f"лучшая была {best['accuracy']}%.")

        was_passing = {r["file"] for r in best["results"] if r["passed"]}
        now_passing = {r["file"] for r in result["results"] if r["passed"]}
        broken = sorted(was_passing - now_passing)
        if result["error"]:
            why = result["error"]
        elif result["accuracy"] < best["accuracy"]:
            why = f"точность упала {best['accuracy']}% → {result['accuracy']}%"
        elif broken:
            why = f"сломаны ранее проходившие файлы: {', '.join(broken)}"
        else:
            why = None

        if why:
            add_log(f"Правка откачена: {why}")
            _record(iteration, result["accuracy"], result["passed"], result["total"], f"откат: {why}", snap)
            note = {"iteration": iteration, "outcome": f"правка откачена: {why}"}
            return best

        accepted = True
        _publish(result)
        _record(iteration, result["accuracy"], result["passed"], result["total"], "принято", snap)
        write_report(report_path, result, cfg.target_accuracy, report_name,
                     {"iteration": iteration, "outcome": "правка принята"})
        return result
    finally:
        if not accepted:
            if target_path.read_bytes() != best_bytes:
                target_path.write_bytes(best_bytes)
                add_log(f"{report_name} возвращён к лучшей версии.")
            _restore_protected(protected)
            write_report(report_path, best, cfg.target_accuracy, report_name, note)


def tdd_worker(cfg: RunConfig):
    state.update({
        "is_running": True,
        "target_accuracy": cfg.target_accuracy,
        "max_iterations": cfg.max_iterations,
        "current_iteration": 0,
        "target_reached": False,
        "final_code": "",
        "logs": [],
        "results": [],
        "history": [],
        "config": cfg.model_dump(),
    })
    try:
        _tdd_loop(cfg)
    except Exception as e:
        add_log(f"Критическая ошибка цикла: {type(e).__name__}: {e}")
        state["status_message"] = "Ошибка (см. лог)"
    finally:
        state["is_running"] = False


def _tdd_loop(cfg: RunConfig):
    receipts_dir = resolve_path(cfg.receipts_dir)
    gt_file = resolve_path(cfg.ground_truth_file)
    target_path = resolve_path(cfg.target_file)
    report_path = target_path.parent / "tdd_report.json"

    if not gt_file.exists():
        add_log(f"Ошибка: файл эталона '{gt_file}' не найден.")
        state["status_message"] = "Ошибка: нет файла эталона"
        return
    if not target_path.exists():
        add_log(f"Ошибка: целевой файл '{target_path}' не найден.")
        state["status_message"] = "Ошибка: нет целевого файла"
        return

    ground_truth = json.loads(gt_file.read_text(encoding="utf-8"))
    ocr = get_ocr_engine(gt_file.parent / "ocr_cache.json")
    run_dir = BASE_DIR / "tdd_runs" / time.strftime("%Y%m%d_%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    state["run_dir"] = str(run_dir)

    # Итерация 0 — исходный код
    state["status_message"] = "Итерация 0: прогон исходного кода..."
    add_log(f"--- Итерация 0: исходный {target_path.name} ---")
    best_code = target_path.read_text(encoding="utf-8")
    best_bytes = target_path.read_bytes()  # точная копия (с CRLF) для отката
    best = evaluate(target_path, receipts_dir, ground_truth, ocr)
    if best["error"]:
        add_log(best["error"])
    add_log(f"Точность: {best['accuracy']}% ({best['passed']}/{best['total']}), "
            f"цель {cfg.target_accuracy}%. Кэш OCR: {ocr.hits} попаданий, {ocr.misses} новых.")
    _publish(best)
    write_report(report_path, best, cfg.target_accuracy, target_path.name)
    _record(0, best["accuracy"], best["passed"], best["total"], "исходный код",
            _snapshot(run_dir, 0, best_code, "_baseline"))

    for iteration in range(1, cfg.max_iterations + 1):
        if best["accuracy"] >= cfg.target_accuracy:
            break
        if state["stop_requested"]:
            add_log("Цикл остановлен пользователем.")
            break
        if not cfg.agent_command.strip():
            add_log("Команда ИИ-агента не задана — выполнен одиночный прогон. "
                    "Отдайте tdd_report.json агенту вручную и запустите снова.")
            break

        state["current_iteration"] = iteration
        state["status_message"] = f"Итерация {iteration}/{cfg.max_iterations}: агент правит {target_path.name}..."
        add_log(f"--- Итерация {iteration} из {cfg.max_iterations}: вызов агента ---")

        outcome = _agent_iteration(cfg, iteration, target_path, receipts_dir, gt_file, report_path,
                                   ground_truth, run_dir, best, best_bytes)
        if outcome is None:
            break
        if outcome is not best:
            best, best_bytes = outcome, target_path.read_bytes()
            best_code = target_path.read_text(encoding="utf-8")
        ocr.reload()

    state["final_code"] = best_code
    state["target_reached"] = best["accuracy"] >= cfg.target_accuracy
    _publish(best)
    summary = f"{best['accuracy']}% — покрыто {best['passed']} из {best['total']} файлов"
    if state["target_reached"]:
        add_log(f"УСПЕХ! Порог {cfg.target_accuracy}% достигнут: {summary}. Лучшая версия — в {target_path.name}.")
        state["status_message"] = f"Порог достигнут: {summary}"
    else:
        add_log(f"Цикл завершён без достижения порога: {summary}.")
        state["status_message"] = f"Порог не достигнут: {summary}"


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------

@dashboard_app.get("/api/state")
async def get_state():
    return state


@dashboard_app.post("/api/start")
async def start_tdd(cfg: RunConfig, background_tasks: BackgroundTasks):
    if state["is_running"]:
        raise HTTPException(status_code=400, detail="Тестирование уже запущено")
    state["is_running"] = True
    state["stop_requested"] = False
    background_tasks.add_task(tdd_worker, cfg)
    return {"status": "started"}


@dashboard_app.post("/api/stop")
async def stop_tdd():
    state["stop_requested"] = True
    return {"status": "stopping"}


@dashboard_app.get("/api/snapshot")
async def get_snapshot(name: str):
    if not state["run_dir"] or not re.fullmatch(r"iter_\d{2}(_baseline)?\.py", name):
        raise HTTPException(status_code=404, detail="Снимок не найден")
    p = Path(state["run_dir"]) / name
    if not p.exists():
        raise HTTPException(status_code=404, detail="Снимок не найден")
    return {"name": name, "code": p.read_text(encoding="utf-8")}


@dashboard_app.post("/api/save-release")
async def save_release_file(payload: SaveReleasePayload):
    if not payload.code.strip():
        raise HTTPException(status_code=400, detail="Код пуст, нечего сохранять")
    name = Path(payload.output_filename.strip() or "api_release.py").name
    if not name.endswith(".py"):
        raise HTTPException(status_code=400, detail="Имя файла должно оканчиваться на .py")
    if name in {"tdd_dashboard.py"}:
        raise HTTPException(status_code=400, detail="Этот файл перезаписывать нельзя")
    out_path = BASE_DIR / name
    out_path.write_text(payload.code, encoding="utf-8")
    add_log(f"Финальный код сохранен в файл '{out_path.name}'.")
    return {"status": "saved", "file": str(out_path)}


@dashboard_app.post("/api/init-ground-truth")
def init_ground_truth(cfg: InitGroundTruthPayload):
    if state["is_running"]:
        raise HTTPException(status_code=400, detail="Идёт TDD-цикл — дождитесь окончания")
    receipts_dir = resolve_path(cfg.receipts_dir)
    gt_file = resolve_path(cfg.ground_truth_file)
    if gt_file.exists() and not cfg.overwrite:
        raise HTTPException(status_code=409, detail=f"'{gt_file.name}' уже существует")
    receipts_dir.mkdir(exist_ok=True)

    files = sorted(f for f in receipts_dir.iterdir() if f.suffix.lower() in RECEIPT_SUFFIXES)
    if not files:
        raise HTTPException(status_code=400, detail=f"Папка '{receipts_dir}' пуста")

    module = load_target_module(resolve_path(cfg.target_file))
    module.ocr_engine = get_ocr_engine(gt_file.parent / "ocr_cache.json")
    template = {}
    for f in files:
        lines = (module.extract_text_from_pdf(str(f)) if f.suffix.lower() == ".pdf"
                 else module.extract_text_from_image(str(f)))
        data = module.build_receipt_response(lines, time_sec=0.0).model_dump().get("data") or {}
        template[f.name] = {
            "expected_status": "success",
            "expected_amount": data.get("amount"),
            "expected_bank": data.get("bank_name"),
        }

    gt_file.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "created", "count": len(files)}


@dashboard_app.get("/api/ground-truth")
async def read_ground_truth(file: str = "ground_truth.json"):
    p = resolve_path(Path(file).name)
    if not p.exists():
        return {"content": "{}"}
    return {"content": p.read_text(encoding="utf-8")}


@dashboard_app.post("/api/ground-truth")
async def save_ground_truth(payload: GroundTruthPayload):
    try:
        parsed = json.loads(payload.content)
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=400, detail=f"Некорректный JSON: {e}")
    resolve_path(Path(payload.ground_truth_file).name).write_text(
        json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"status": "saved"}


@dashboard_app.get("/api/presets")
async def presets():
    return {"qwen": QWEN_PRESET}


@dashboard_app.get("/", response_class=HTMLResponse)
async def index():
    return INDEX_HTML


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <title>Receipt OCR — TDD Панель управления</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 20px; }
    .container { max-width: 1200px; margin: 0 auto; }
    h1 { font-size: 22px; margin-bottom: 16px; color: #38bdf8; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 16px; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 16px; margin-bottom: 16px; }
    .card.success-box { border: 2px solid #22c55e; background: #052e16; }
    label { display: block; font-size: 12px; color: #94a3b8; margin-top: 10px; }
    .hint { font-size: 12px; color: #94a3b8; margin-top: 6px; }
    input, textarea { width: 100%; box-sizing: border-box; background: #0f172a; border: 1px solid #334155; color: #f8fafc; padding: 8px; border-radius: 6px; margin-top: 4px; font-family: monospace; }
    .row { display: flex; gap: 10px; align-items: flex-end; }
    .row > div { flex: 1; }
    button { background: #0284c7; color: white; border: none; padding: 10px 14px; border-radius: 6px; cursor: pointer; font-weight: 600; margin-top: 12px; }
    button:hover { background: #0369a1; }
    button.success { background: #16a34a; }
    button.success:hover { background: #15803d; }
    button.danger { background: #dc2626; }
    button.secondary { background: #475569; }
    button.small { padding: 4px 8px; margin-top: 0; font-size: 12px; }
    .badge { display: inline-block; padding: 3px 8px; border-radius: 999px; font-size: 12px; font-weight: bold; }
    .ok { background: #14532d; color: #4ade80; }
    .fail { background: #7f1d1d; color: #fca5a5; }
    .muted { background: #334155; color: #cbd5e1; }
    .coverage { font-size: 28px; font-weight: 700; margin: 6px 0; }
    .bar { height: 10px; background: #0f172a; border-radius: 999px; overflow: hidden; border: 1px solid #334155; }
    .bar > div { height: 100%; background: #22c55e; width: 0; transition: width .4s; }
    .logs { background: #020617; padding: 10px; border-radius: 6px; height: 220px; overflow-y: auto; font-family: monospace; font-size: 12px; color: #a5f3fc; white-space: pre-wrap; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 10px; }
    th, td { border-bottom: 1px solid #334155; padding: 8px; text-align: left; vertical-align: top; }
    th { color: #94a3b8; }
    .raw { font-size: 11px; color: #94a3b8; max-width: 320px; white-space: pre-wrap; }
    @media (max-width: 800px) { .grid { grid-template-columns: 1fr; } .row { flex-direction: column; align-items: stretch; } }
  </style>
</head>
<body>
<div class="container">
  <h1>TDD-контроллер парсера чеков (Receipt OCR)</h1>

  <div class="grid">
    <div class="card" style="margin-bottom:0;">
      <strong>1. Настройки запуска и пороги</strong>
      <div class="row">
        <div><label>Целевой файл кода</label><input id="target_file" value="api.py" /></div>
        <div><label>Папка с тестовыми чеками</label><input id="receipts_dir" value="test_receipts" /></div>
      </div>
      <div class="row">
        <div><label>Порог точности (%)</label><input id="target_accuracy" type="number" step="0.5" value="80" /></div>
        <div><label>Макс. вызовов агента</label><input id="max_iterations" type="number" value="6" /></div>
        <div><label>Таймаут агента (сек)</label><input id="agent_timeout_sec" type="number" value="900" /></div>
      </div>
      <label>Файл ожидаемых результатов (JSON)</label>
      <input id="ground_truth_file" value="ground_truth.json" />
      <label>CLI-команда ИИ-агента (пусто = один прогон; подстановки: {python} {target} {report})</label>
      <input id="agent_command" placeholder="нажмите «Qwen» для готовой команды" />
      <div>
        <button onclick="startRun()">Запустить TDD-цикл</button>
        <button class="danger" onclick="stopRun()">Стоп</button>
        <button class="secondary" onclick="fillQwen()">Qwen</button>
        <button class="secondary" onclick="initGT()">Сгенерировать эталон из папки</button>
      </div>
      <div class="hint">Правка агента принимается, только если точность не упала и нет хардкода значений из эталона — иначе api.py откатывается автоматически.</div>
    </div>

    <div class="card" style="margin-bottom:0;">
      <strong>2. Ожидаемые результаты (ground_truth.json)</strong>
      <textarea id="gt_editor" rows="15"></textarea>
      <button class="secondary" onclick="saveGT()">Сохранить эталон JSON</button>
    </div>
  </div>

  <div class="card">
    <div class="row" style="align-items:center;">
      <div>
        <div class="coverage"><span id="cov_text">—</span></div>
        <div class="bar"><div id="cov_bar"></div></div>
      </div>
      <div>
        <strong>Статус:</strong> <span id="status_text">Ожидание</span><br/>
        <strong>Итерация:</strong> <span id="iter_text">0</span> |
        <strong>Точность:</strong> <span id="acc_text" class="badge muted">0%</span>
      </div>
    </div>
    <div class="logs" id="logs_box" style="margin-top:10px;"></div>
  </div>

  <div class="card">
    <strong>3. История версий api.py</strong>
    <table>
      <thead><tr><th>#</th><th>Точность</th><th>Файлов</th><th>Решение</th><th>Код</th></tr></thead>
      <tbody id="history_body"></tbody>
    </table>
    <div id="snapshot_wrap" style="display:none;">
      <label id="snapshot_title">Код версии</label>
      <textarea id="snapshot_box" rows="16" readonly></textarea>
    </div>
  </div>

  <div class="card" id="release_card" style="display:none;">
    <strong id="release_title" style="font-size:16px;">Лучшая версия после прогона</strong>
    <div class="row" style="margin-top:8px;">
      <div><label>Имя файла для сохранения на диск</label><input id="release_filename" value="api_release.py" /></div>
      <div>
        <button class="success" onclick="saveRelease()">Сохранить файл в папку проекта</button>
        <button class="secondary" onclick="downloadRelease()">Скачать .py файл</button>
      </div>
    </div>
    <label>Итоговый код файла:</label>
    <textarea id="final_code_box" rows="14"></textarea>
  </div>

  <div class="card">
    <strong>4. Результаты по файлам (текущая лучшая версия)</strong>
    <table>
      <thead><tr><th>Файл</th><th>Статус</th><th>Ожидалось</th><th>Получено</th><th>Причина / Сырые строки OCR</th></tr></thead>
      <tbody id="results_body"></tbody>
    </table>
  </div>
</div>

<script>
let lastLoadedCode = "";

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function getCfg() {
  return {
    target_file: document.getElementById('target_file').value,
    receipts_dir: document.getElementById('receipts_dir').value,
    ground_truth_file: document.getElementById('ground_truth_file').value,
    target_accuracy: parseFloat(document.getElementById('target_accuracy').value),
    max_iterations: parseInt(document.getElementById('max_iterations').value),
    agent_timeout_sec: parseInt(document.getElementById('agent_timeout_sec').value),
    agent_command: document.getElementById('agent_command').value
  };
}

async function fillQwen() {
  const res = await fetch('/api/presets');
  document.getElementById('agent_command').value = (await res.json()).qwen;
}

async function loadGT() {
  const file = document.getElementById('ground_truth_file').value;
  const res = await fetch('/api/ground-truth?file=' + encodeURIComponent(file));
  document.getElementById('gt_editor').value = (await res.json()).content;
}

async function saveGT() {
  const cfg = getCfg();
  const res = await fetch('/api/ground-truth', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ ground_truth_file: cfg.ground_truth_file, content: document.getElementById('gt_editor').value })
  });
  if (res.ok) alert('Эталон сохранен!');
  else alert('Ошибка JSON: ' + (await res.json()).detail);
}

async function initGT() {
  if (!confirm('Создать эталон по текущему парсеру? Суммы нужно будет проверить вручную.')) return;
  const post = (overwrite) => fetch('/api/init-ground-truth', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({...getCfg(), overwrite})
  });
  let res = await post(false);
  if (res.status === 409) {
    if (!confirm('ground_truth.json уже есть. Перезаписать его?')) return;
    res = await post(true);
  }
  const data = await res.json();
  if (res.ok) { alert('Создан эталон для ' + data.count + ' файлов. Проверьте суммы и сохраните.'); loadGT(); }
  else alert('Ошибка: ' + data.detail);
}

async function startRun() {
  lastLoadedCode = "";
  document.getElementById('release_card').style.display = 'none';
  document.getElementById('snapshot_wrap').style.display = 'none';
  const res = await fetch('/api/start', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(getCfg())
  });
  if (!res.ok) alert((await res.json()).detail);
}

async function stopRun() { await fetch('/api/stop', { method: 'POST' }); }

async function showSnapshot(name) {
  const res = await fetch('/api/snapshot?name=' + encodeURIComponent(name));
  if (!res.ok) { alert('Снимок не найден'); return; }
  const data = await res.json();
  document.getElementById('snapshot_wrap').style.display = 'block';
  document.getElementById('snapshot_title').innerText = 'Код версии ' + data.name;
  document.getElementById('snapshot_box').value = data.code;
}

async function saveRelease() {
  const outName = document.getElementById('release_filename').value;
  const code = document.getElementById('final_code_box').value;
  const res = await fetch('/api/save-release', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ output_filename: outName, code: code })
  });
  if (res.ok) alert('Готово! Файл сохранен как ' + outName);
  else alert('Ошибка: ' + (await res.json()).detail);
}

function downloadRelease() {
  const outName = document.getElementById('release_filename').value || 'api_release.py';
  const blob = new Blob([document.getElementById('final_code_box').value], { type: 'text/x-python;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = outName;
  a.click();
}

function fmtAcc(v) { return v === null || v === undefined ? '—' : v + '%'; }

async function pollState() {
  try {
    const st = await (await fetch('/api/state')).json();
    document.getElementById('status_text').innerText = st.status_message;
    document.getElementById('iter_text').innerText = st.current_iteration + ' / ' + st.max_iterations;
    const accEl = document.getElementById('acc_text');
    accEl.innerText = st.last_accuracy + '%';
    accEl.className = 'badge ' + (st.total ? (st.last_accuracy >= st.target_accuracy ? 'ok' : 'fail') : 'muted');
    document.getElementById('cov_text').innerText = st.total
      ? ('Покрыто ' + st.passed + ' из ' + st.total + ' файлов (' + st.last_accuracy + '%, цель ' + st.target_accuracy + '%)')
      : 'Нет прогона';
    document.getElementById('cov_bar').style.width = (st.total ? st.last_accuracy : 0) + '%';

    const logsBox = document.getElementById('logs_box');
    const atBottom = logsBox.scrollTop + logsBox.clientHeight >= logsBox.scrollHeight - 20;
    logsBox.innerText = st.logs.join('\n');
    if (atBottom) logsBox.scrollTop = logsBox.scrollHeight;

    document.getElementById('history_body').innerHTML = st.history.map(h => {
      const cls = h.action === 'принято' ? 'ok' : (h.action.startsWith('откат') ? 'fail' : 'muted');
      return `<tr>
        <td>${h.iteration}</td>
        <td>${fmtAcc(h.accuracy)}</td>
        <td>${h.passed === null ? '—' : h.passed + ' / ' + h.total}</td>
        <td><span class="badge ${cls}">${esc(h.action)}</span></td>
        <td>${h.snapshot ? `<button class="small secondary" onclick="showSnapshot('${esc(h.snapshot)}')">${esc(h.snapshot)}</button>` : ''}</td>
      </tr>`;
    }).join('');

    if (st.final_code && st.final_code !== lastLoadedCode) {
      lastLoadedCode = st.final_code;
      const relCard = document.getElementById('release_card');
      relCard.style.display = 'block';
      document.getElementById('final_code_box').value = st.final_code;
      relCard.className = st.target_reached ? 'card success-box' : 'card';
      document.getElementById('release_title').innerText = st.target_reached
        ? 'Планка пробита (' + st.last_accuracy + '%, ' + st.passed + '/' + st.total + ')! Лучшая версия — нажмите «Сохранить»:'
        : 'Лучшая версия после прогона (' + st.last_accuracy + '%, ' + st.passed + '/' + st.total + '):';
    }

    document.getElementById('results_body').innerHTML = st.results.map(r => `
      <tr>
        <td><b>${esc(r.file)}</b></td>
        <td><span class="badge ${r.passed ? 'ok' : 'fail'}">${r.passed ? 'PASS' : 'FAIL'}</span></td>
        <td>${esc(JSON.stringify(r.expected))}</td>
        <td>${esc(JSON.stringify(r.actual))}</td>
        <td><div>${esc(r.reason)}</div><div class="raw">${esc((r.raw_lines || []).join(' | '))}</div></td>
      </tr>`).join('');
  } catch (e) {}
}
loadGT();
pollState();
setInterval(pollState, 1500);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# CLI: python tdd_dashboard.py --check
# ---------------------------------------------------------------------------

def cli_check(target: str, receipts: str, gt: str, min_accuracy: float, write: bool) -> int:
    target_path, receipts_dir, gt_file = resolve_path(target), resolve_path(receipts), resolve_path(gt)
    ground_truth = json.loads(gt_file.read_text(encoding="utf-8"))
    ocr = get_ocr_engine(gt_file.parent / "ocr_cache.json")
    result = evaluate(target_path, receipts_dir, ground_truth, ocr)
    if result["error"]:
        print(result["error"])
    for r in result["results"]:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"[{mark}] {r['file']}: {r['reason']}")
        if not r["passed"] and r["raw_lines"]:
            print("       OCR: " + " | ".join(r["raw_lines"])[:600])
    print(f"\nТочность: {result['accuracy']}% ({result['passed']}/{result['total']}), цель {min_accuracy}%")
    if write:  # по умолчанию отчёт не трогаем — его ведёт дашборд (там история попыток)
        write_report(target_path.parent / "tdd_report.json", result, min_accuracy, target_path.name)
    return 0 if result["accuracy"] >= min_accuracy and not result["error"] else 1


def cli_eval_json(target: str, receipts: str, gt: str, out_file: str) -> int:
    """Внутренний режим для evaluate_isolated: оценка в отдельном процессе, результат — в JSON."""
    target_path, receipts_dir, gt_file = resolve_path(target), resolve_path(receipts), resolve_path(gt)
    ground_truth = json.loads(gt_file.read_text(encoding="utf-8"))
    result = evaluate(target_path, receipts_dir, ground_truth, get_ocr_engine(gt_file.parent / "ocr_cache.json"))
    Path(out_file).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(description="TDD-контроллер парсера чеков")
    parser.add_argument("--check", action="store_true", help="разовый прогон тестов в консоли")
    parser.add_argument("--target", default="api.py")
    parser.add_argument("--receipts", default="test_receipts")
    parser.add_argument("--gt", default="ground_truth.json")
    parser.add_argument("--min", type=float, default=float(os.environ.get("TDD_TARGET_ACCURACY", 80)),
                        help="порог точности, %%")
    parser.add_argument("--write-report", action="store_true", help="записать tdd_report.json")
    parser.add_argument("--eval-json", help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args(argv)
    if args.eval_json:
        return cli_eval_json(args.target, args.receipts, args.gt, args.eval_json)
    if args.check:
        return cli_check(args.target, args.receipts, args.gt, args.min, args.write_report)
    import uvicorn

    uvicorn.run(dashboard_app, host="127.0.0.1", port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
