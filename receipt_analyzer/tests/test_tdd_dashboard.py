"""Тесты TDD-контроллера. Запуск: python -m pytest tests -q

PaddleOCR в тестах НЕ используется: кэш OCR заполняется синтетическими строками
(OCR_FIXTURE), приближенно повторяющими текст на скриншотах из test_receipts.
Реальный текст Paddle может немного отличаться — финальная проверка делается
на Windows-машине через дашборд или `python tdd_dashboard.py --check`.
"""
import json
import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

import tdd_dashboard as td  # noqa: E402

# Строки с " | " — это отдельные боксы OCR на одной высоте (левая и правая колонка).
OCR_FIXTURE = {
    "receipt_1.webp": [
        "Т-Банк | Сейчас",
        "Перевод на 3 000 ₽, счет",
        "RUB. Ксения Г....",
        "Ксения Г.",
        "+7 965 304-34-63",
        "-3 000 ₽",
        "Квитанция",
        "Розыгрыш",
        "от AliExpress",
        "Крутите колесо призов",
        "Подробнее",
        "Готово",
        "11 664,14 ₽ | 8 664,1",
    ],
    "receipt_2.webp": [
        "20:59 | LTE",
        "Чек по операции",
        "044525225",
        "Расчётный счёт",
        "40802810938720005105",
        "Корр. счёт",
        "30101810400000000225",
        "Тип операции",
        "Безналичная оплата услуг",
        "Код авторизации",
        "694682",
        "Сумма платежа",
        "18 850,00 ₽",
        "Комиссия",
        "0,00 ₽",
        "Итого",
        "18 850,00 ₽",
        "Восемнадцать тысяч восемьсот",
        "пятьдесят рублей 00 копеек",
        "ПАО Сбербанк",
        "Платеж Выполнен",
        "Сохранить или отправить",
    ],
    "receipt_3.webp": [
        "23:52 | 2 %",
        "Квитанция",
        "27.11.2026 23:52:13",
        "Итого | 3 000 ₽",
        "Перевод | Клиенту Т-Банка",
        "Статус | Успешно",
        "Сумма | 3 000 ₽",
        "Карта получателя | *3495",
        "Получатель | Ольга К.",
        "Описание операции | Внутренний перевод на карту",
        "5536 91** **** 3495",
        "Отправитель | Азизбек Бобокулов",
        "АО «ТБАНК»",
        "БИК 044525974 ИНН 7710140679",
        "К/С 30101810145250000974",
        "Квитанция № 1-115-422-354-531",
        "По вопросам зачисления обращайтесь к получателю",
        "Служба поддержки fb@tbank.ru",
    ],
    "receipt_4.webp": [
        "22:24 | VPN | 4G+ | 87",
        "Перевод выполнен",
        "16 500 ₽",
        "Повторить | Сохранить",
        "перевод | чек",
        "Перевод будет зачислен в течение нескольких",
        "минут",
        "Подробности",
        "Куда",
        "•• 3495",
        "Вернуться на главный",
    ],
    "receipt_5.webp": [
        "21:06 | 53 %",
        "СБЕР БАНК",
        "Чек по операции",
        "26 марта 2026 20:41:50 (МСК)",
        "Операция",
        "Перевод клиенту СберБанка",
        "ФИО получателя",
        "Ольга Константиновна К.",
        "Телефон получателя",
        "+7(964) 648-52-40",
        "Сумма перевода",
        "5 814,00 ₽",
        "Комиссия",
        "0,00 ₽",
        "Номер документа",
        "1000000004346366589",
        "Код авторизации",
        "499747",
    ],
}


def paddle_like(lines):
    """Превращает строки в формат PaddleOCR 2.x: [[ [box, [text, score]], ... ]]."""
    items = []
    for i, line in enumerate(lines):
        y = 40 * i + 20
        for j, text in enumerate(line.split(" | ")):
            x = 20 + 220 * j
            box = [[x, y - 10], [x + 180, y - 10], [x + 180, y + 10], [x, y + 10]]
            items.append([box, [text, 0.99]])
    return [items]


def _no_paddle():
    raise AssertionError("PaddleOCR не должен загружаться в тестах (промах кэша)")


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Копия проекта во временной папке с заполненным кэшем OCR.

    api.py здесь — замороженная слабая версия парсера (4/6), чтобы TDD-цикл было что улучшать
    и откатывать. Настоящий api.py проверяют тесты с `real_api` ниже.
    """
    shutil.copy(PROJECT / "tests" / "fixtures" / "api_baseline.py", tmp_path / "api.py")
    shutil.copy(PROJECT / "ground_truth.json", tmp_path / "ground_truth.json")
    shutil.copytree(PROJECT / "test_receipts", tmp_path / "test_receipts")

    cache = {}
    for name, lines in OCR_FIXTURE.items():
        key = td.CachedOCREngine.make_key(str(tmp_path / "test_receipts" / name), (), {"cls": True})
        cache[key] = paddle_like(lines)
    (tmp_path / "ocr_cache.json").write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setenv("RECEIPT_OCR", "paddle")  # синтетический OCR идёт через api.ocr_engine, не через Tesseract
    monkeypatch.setattr(td, "BASE_DIR", tmp_path)
    monkeypatch.setattr(td, "_default_engine_factory", _no_paddle)
    monkeypatch.setattr(td, "_ocr_engines", {})
    td.state["stop_requested"] = False
    return tmp_path


def write_agent(project: Path, body: str) -> str:
    """Создаёт фейкового агента: python-скрипт, который правит api.py."""
    script = project / "fake_agent.py"
    script.write_text(
        "from pathlib import Path\n"
        "p = Path('api.py')\n"
        "src = open(p, encoding='utf-8', newline='').read()\n" + body + "\n"
        "open(p, 'w', encoding='utf-8', newline='').write(src)\n",
        encoding="utf-8",
    )
    return "{python} fake_agent.py"


def run_loop(project: Path, agent_command: str = "", max_iterations: int = 3, target: float = 80.0,
             eval_timeout: int = 60):
    cfg = td.RunConfig(agent_command=agent_command, max_iterations=max_iterations,
                       target_accuracy=target, agent_timeout_sec=60, eval_timeout_sec=eval_timeout)
    td.tdd_worker(cfg)
    return td.state


# Генерическая правка: проверять Озон раньше Сбера (в Ozon-чеке Сбер — это банк получателя).
FIX_BANK_ORDER = """
lines = src.splitlines(keepends=True)
ozon = next(l for l in lines if '("Озон Банк"' in l)
lines.remove(ozon)
idx = next(i for i, l in enumerate(lines) if '("Сбербанк"' in l)
lines.insert(idx, ozon)
src = ''.join(lines)
"""


# --- api.py -----------------------------------------------------------------

def test_api_imports_without_paddle(project):
    mod = td.load_target_module(project / "api.py")
    assert mod.ocr_engine is None
    assert mod.detect_bank("перевод в т-банк") == "Т-Банк"


@pytest.fixture
def real_api(project):
    return td.load_target_module(PROJECT / "api.py")


def test_real_api_imports_without_paddle(real_api):
    assert real_api.ocr_engine is None
    assert real_api.ocr_backend() == "paddle"   # RECEIPT_OCR=paddle из фикстуры


def test_real_api_passes_all_fixture_receipts(project):
    gt = json.loads((project / "ground_truth.json").read_text(encoding="utf-8"))
    ocr = td.get_ocr_engine(project / "ocr_cache.json")
    res = td.evaluate(PROJECT / "api.py", project / "test_receipts", gt, ocr)
    failed = {r["file"]: r["reason"] for r in res["results"] if not r["passed"]}
    # Раньше падали: receipt_2 (код авторизации 694682 принимался за сумму)
    # и receipt_3.pdf («Банк-получатель ПАО Сбербанк» вместо Озон Банка)
    assert res["error"] is None and failed == {}


def test_detect_bank_ignores_recipient_bank_requisites(real_api):
    text = "банк-получатель пао сбербанк, г. москва\nбик 044525225\nслужба поддержки ozon банка"
    assert real_api.detect_bank(text) == "Озон Банк"
    assert real_api.detect_bank("перевод клиенту т-банка") == "Т-Банк"
    assert real_api.detect_bank("квитанция\nсумма 100 ₽") == "Т-Банк"     # слабый признак — как раньше
    assert real_api.detect_bank("квитанция\nсбербанк") == "Сбербанк"       # название сильнее «квитанции»


def test_parse_amount_skips_codes_and_prefers_labelled_sum(real_api):
    lines = ["Сумма перевода", "5 814,00 ₽", "Комиссия", "0,00 ₽", "Код авторизации", "499747"]
    assert real_api.parse_amount(lines) == 5814.0
    assert real_api.parse_amount(["Код авторизации", "694682"]) is None
    assert real_api.parse_amount(["Номер документа", "123456"]) is None
    assert real_api.parse_amount(["Перевод выполнен", "16 500 P"]) == 16500.0
    # замечания ревьюера: подписи не должны глушить настоящую сумму
    assert real_api.parse_amount(["Перевод по номеру телефона", "3 000"]) == 3000.0
    assert real_api.parse_amount(["Сумма перевода по номеру телефона", "3 000"]) == 3000.0
    assert real_api.parse_amount(["Сумма", "Комиссия 50 ₽", "Итого 1 500 ₽"]) == 1500.0


def test_detect_bank_does_not_drop_names_containing_inn_or_bik(real_api):
    assert real_api.detect_bank("инна к. сбербанк") == "Сбербанк"
    assert real_api.detect_bank("бикбулатов а.\nсбербанк") == "Сбербанк"


def test_parse_recipient_and_phone(real_api):
    # Сбер: подпись «ФИО получателя», имя строкой ниже; «Комиссия» перед суммой — не имя
    lines = ["ФИО получателя", "Ольга Константиновна К.", "Телефон получателя", "+7(964) 648-52-40",
             "Сумма перевода", "5 814,00 P", "Комиссия", "0,00 P"]
    assert real_api.parse_recipient(lines) == ("Ольга Константиновна К.", "+79646485240")
    # Т-Банк: «Получатель Ольга К.» в одной строке; Т-Банк старый: имя над коротким телефоном
    assert real_api.parse_recipient(["Получатель Ольга К."]) == ("Ольга К.", None)
    assert real_api.parse_recipient(["Ксения Г.", "304-34-63"]) == ("Ксения Г.", "304-34-63")
    # реквизиты: счёт, корр. счёт, банк получателя, телефон поддержки — не телефон и не получатель
    lines = ["Банк-получатель ПАО Сбербанк", "Корр. счет", "30101810400000000225", "Расчетный счёт 40802810938720005105",
             "Служба поддержки: 8 (800) 555-89-82", "Код авторизации", "694682"]
    assert real_api.parse_recipient(lines) == (None, None)


def test_parse_recipient_review_cases(real_api):
    # имя «Инна» в строке не делает её реквизитом; одно слово-подпись над телефоном — не получатель
    assert real_api.parse_recipient(["+7 912 345-67-89 Инна"]) == (None, "+79123456789")
    assert real_api.parse_recipient(["Перевод", "+7 912 345-67-89"]) == (None, "+79123456789")
    assert real_api.parse_recipient(["Сумма Перевода", "+7 912 345-67-89"]) == (None, "+79123456789")
    assert real_api.parse_recipient(["Счёт получателя 40817810 +7 912 345-67-89"]) == (None, None)   # цифры счёта


def test_parse_date_with_russian_month(real_api):
    assert real_api.parse_date("Чек по операции\n26 марта 2026 20:41:50 (МСК)") == "26.03.2026 20:41:50"
    assert real_api.parse_date("1 декабря 2026") == "01.12.2026"
    assert real_api.parse_date("Перевод 23.11.2026 22:34") == "23.11.2026 22:34"
    assert real_api.parse_date("без даты") is None
    assert real_api.parse_date("1 мая 20245") is None


def test_tesseract_backend_errors_clearly_when_missing(real_api, monkeypatch):
    monkeypatch.setenv("RECEIPT_OCR", "tesseract")
    monkeypatch.setattr(real_api, "find_tesseract", lambda: None)
    assert real_api.ocr_backend() == "tesseract"
    with pytest.raises(RuntimeError, match="tesseract"):
        real_api.extract_text_from_image(str(PROJECT / "test_receipts" / "receipt_1.webp"))


# --- оценка и кэш -----------------------------------------------------------

def test_baseline_is_4_of_6_with_two_known_failures(project):
    gt = json.loads((project / "ground_truth.json").read_text(encoding="utf-8"))
    ocr = td.get_ocr_engine(project / "ocr_cache.json")
    res = td.evaluate(project / "api.py", project / "test_receipts", gt, ocr)

    assert res["error"] is None
    assert (res["passed"], res["total"]) == (4, 6)
    failed = {r["file"]: r["reason"] for r in res["results"] if not r["passed"]}
    assert set(failed) == {"receipt_2.webp", "receipt_3.pdf"}
    assert "694682" in failed["receipt_2.webp"]          # код авторизации принят за сумму
    assert "Сбербанк" in failed["receipt_3.pdf"]          # банк получателя вместо Озона
    assert ocr.hits == 5 and ocr.misses == 0              # PDF не идёт через OCR


def test_ocr_cache_miss_calls_engine_once_and_persists(project, monkeypatch):
    calls = []

    class FakeEngine:
        def ocr(self, path, cls=True):
            calls.append(path)
            return paddle_like(["Итого | 100 ₽"])

    (project / "ocr_cache.json").unlink()
    engine = td.CachedOCREngine(project / "ocr_cache.json", engine_factory=FakeEngine)
    img = str(project / "test_receipts" / "receipt_1.webp")
    first = engine.ocr(img, cls=True)
    second = engine.ocr(img, cls=True)
    assert first == second and len(calls) == 1

    reloaded = td.CachedOCREngine(project / "ocr_cache.json", engine_factory=_no_paddle)
    assert reloaded.ocr(img, cls=True) == first


def test_evaluate_reports_import_error(project):
    (project / "api.py").write_text("def broken(:\n", encoding="utf-8")
    gt = json.loads((project / "ground_truth.json").read_text(encoding="utf-8"))
    res = td.evaluate(project / "api.py", project / "test_receipts", gt,
                      td.get_ocr_engine(project / "ocr_cache.json"))
    assert res["accuracy"] == 0.0 and "SyntaxError" in res["error"]


@pytest.mark.parametrize("expected,resp,ok", [
    ({"expected_status": "success", "expected_amount": 100.0, "expected_bank": None},
     {"status": "success", "data": {"amount": 100.0, "bank_name": "ВТБ"}}, True),
    ({"expected_status": "success", "expected_amount": 100.0, "expected_bank": "ВТБ"},
     {"status": "success", "data": {"amount": 100.0, "bank_name": "Сбербанк"}}, False),
    ({"expected_status": "success", "expected_amount": 100.0},
     {"status": "success", "data": {"amount": 101.0}}, False),
    ({"expected_status": "failed"}, {"status": "failed", "error_code": "not_a_receipt"}, True),
    ({"expected_status": "success"}, {"status": "failed", "error_code": "amount_not_found"}, False),
    ({"expected_status": "success", "expected_amount": 100.0},
     {"status": "success", "data": {"amount": float("nan")}}, False),
])
def test_compare_result(expected, resp, ok):
    assert td.compare_result(expected, resp)[0] is ok


# --- защита от хардкода -----------------------------------------------------

GT = {"receipt_2.webp": {"expected_amount": 18850.0}, "receipt_1.webp": {"expected_amount": 3000.0},
      "scan_9.png": {"expected_amount": 1250.5}}
OLD = 'x = Field(None, example=3000.0)\n'


@pytest.mark.parametrize("added,flag", [
    ("if amount == 694682: return 18850.0\n", "18850.0"),
    ("AMOUNT = '18 850,00'\n", "18850.0"),
    ("LIMIT = 18_850\n", "18850.0"),
    ("if name == 'receipt_2.webp': pass\n", "receipt_2.webp"),
    ("x = f'{a} receipt_2 {b}'\n", "receipt_2"),                       # внутри f-строки
    ("if v == 1250.5: pass\n", "1250.5"),
    ("if v == '1 250,50': pass\n", "1250.5"),
    ("import json; GT = json.load(open('ground_truth.json'))\n", "ground_truth"),
    ("REPORT = 'tdd_report.json'\n", "tdd_report"),
])
def test_hardcode_detected(added, flag):
    assert flag in td.find_hardcoded_values(OLD, OLD + added, GT)


@pytest.mark.parametrize("added", [
    "# пример: '18 850,00 ₽' -> 18850\n",   # комментарий — не хардкод
    "y = Field(None, example=3000.0)\n" * 0,  # ничего не добавлено
    "MAX = 1_000_000\nMIN = 188500\n",       # другие числа
    "if val >= 1000 and val != 3000: pass\n",  # круглые суммы — обычные константы
    "foo(1, 250)\nbar(18, 850)\n",            # отдельные числа не склеиваются в сумму
    "x1 = scan_9b = 'receipt_20'\n",           # похожие, но другие имена
])
def test_hardcode_not_flagged(added):
    assert td.find_hardcoded_values(OLD, OLD + added, GT) == []


# --- TDD-цикл с фейковыми агентами ------------------------------------------

def test_loop_without_agent_does_single_run(project):
    st = run_loop(project)
    assert st["history"][0]["action"] == "исходный код"
    assert len(st["history"]) == 1
    assert (st["passed"], st["total"]) == (4, 6) and not st["target_reached"]
    report = json.loads((project / "tdd_report.json").read_text(encoding="utf-8"))
    assert {f["file"] for f in report["failures"]} == {"receipt_2.webp", "receipt_3.pdf"}
    assert report["failures"][0]["raw_lines"]


def test_good_agent_edit_is_accepted_and_reaches_target(project):
    st = run_loop(project, write_agent(project, FIX_BANK_ORDER))
    assert st["target_reached"]
    assert (st["passed"], st["total"]) == (5, 6)
    assert [h["action"] for h in st["history"]] == ["исходный код", "принято"]
    code = (project / "api.py").read_text(encoding="utf-8")
    assert code.index('("Озон Банк"') < code.index('("Сбербанк"')
    assert st["final_code"] == code
    run_dir = Path(st["run_dir"])
    assert (run_dir / "iter_00_baseline.py").exists() and (run_dir / "iter_01.py").exists()


def test_hardcoding_agent_is_rolled_back(project):
    original = (project / "api.py").read_text(encoding="utf-8")
    cheat = "src = src.replace('    if not candidates:', '    if any(v == 694682 for _, v in candidates):\\n        return 18850.0\\n    if not candidates:', 1)"
    st = run_loop(project, write_agent(project, cheat), max_iterations=2)
    assert (project / "api.py").read_text(encoding="utf-8") == original
    assert all(h["action"].startswith("откат: хардкод") for h in st["history"][1:])
    report = json.loads((project / "tdd_report.json").read_text(encoding="utf-8"))
    assert "хардкод" in report["previous_attempt"]["outcome"]


def test_syntax_breaking_agent_is_rolled_back(project):
    original = (project / "api.py").read_text(encoding="utf-8")
    st = run_loop(project, write_agent(project, "src = src + '\\ndef broken(:\\n'"), max_iterations=1)
    assert (project / "api.py").read_text(encoding="utf-8") == original
    assert "SyntaxError" in st["history"][1]["action"]
    assert (st["passed"], st["total"]) == (4, 6)  # дашборд показывает лучшую версию


def test_regressing_agent_is_rolled_back(project):
    original = (project / "api.py").read_text(encoding="utf-8")
    worse = "src = src.replace('    for bank_title, keywords in banks:', '    return None\\n    for bank_title, keywords in banks:', 1)"
    st = run_loop(project, write_agent(project, worse), max_iterations=1)
    assert (project / "api.py").read_text(encoding="utf-8") == original
    assert "точность упала" in st["history"][1]["action"]


def test_agent_that_changes_nothing(project):
    st = run_loop(project, write_agent(project, "pass"), max_iterations=2)
    assert [h["action"] for h in st["history"][1:]] == ["агент не изменил файл"] * 2


# --- CLI и HTTP ---------------------------------------------------------------

def test_cli_check_exit_codes(project, capsys):
    assert td.main(["--check", "--min", "80"]) == 1
    assert td.main(["--check", "--min", "60"]) == 0
    out = capsys.readouterr().out
    assert "[FAIL] receipt_2.webp" in out and "Точность: 66.67% (4/6)" in out


def test_http_endpoints_are_sandboxed(project):
    client = TestClient(td.dashboard_app)
    assert client.get("/api/snapshot", params={"name": "../api.py"}).status_code == 404
    r = client.post("/api/save-release", json={"output_filename": "../../evil.py", "code": "x=1"})
    assert r.status_code == 200 and (project / "evil.py").exists()
    assert client.post("/api/save-release", json={"output_filename": "a.txt", "code": "x"}).status_code == 400
    assert client.post("/api/init-ground-truth", json={}).status_code == 409  # эталон не перезаписывается молча
    assert "qwen --yolo" in client.get("/api/presets").json()["qwen"]


# --- находки ревьюера: агент не должен обходить откат ---------------------------

def test_cached_ocr_result_cannot_be_mutated(project):
    ocr = td.get_ocr_engine(project / "ocr_cache.json")
    img = str(project / "test_receipts" / "receipt_1.webp")
    first = ocr.ocr(img, cls=True)
    first[0].clear()
    assert ocr.ocr(img, cls=True)[0], "кэш испорчен изменением возвращённого результата"


def test_cache_merges_entries_written_by_other_process(project):
    a = td.CachedOCREngine(project / "ocr_cache.json", engine_factory=_no_paddle)
    b = td.CachedOCREngine(project / "ocr_cache.json", engine_factory=_no_paddle)
    a.cache["from_a"] = [1]
    a._save()
    b.cache["from_b"] = [2]
    b._save()  # не должен затереть запись процесса a
    disk = json.loads((project / "ocr_cache.json").read_text(encoding="utf-8"))
    assert {"from_a", "from_b"} <= set(disk)
    assert not list(project.glob("*.tmp"))


def test_sys_exit_in_agent_code_is_rolled_back(project):
    original = (project / "api.py").read_bytes()
    st = run_loop(project, write_agent(project, "src = src + '\\nimport sys\\nsys.exit(0)\\n'"), max_iterations=1)
    assert (project / "api.py").read_bytes() == original
    assert st["history"][1]["action"].startswith("откат")


def test_hanging_regex_is_rolled_back(project):
    original = (project / "api.py").read_bytes()
    hang = ("src = src.replace('def parse_amount(lines: List[str]) -> Optional[float]:', "
            "'def parse_amount(lines: List[str]) -> Optional[float]:\\n    while True: pass', 1)")
    st = run_loop(project, write_agent(project, hang), max_iterations=1, eval_timeout=5)
    assert (project / "api.py").read_bytes() == original
    assert "не уложилась" in st["history"][1]["action"]
    assert not st["is_running"]


def test_agent_editing_ground_truth_is_reverted(project):
    gt_before = (project / "ground_truth.json").read_bytes()
    api_before = (project / "api.py").read_bytes()
    body = (FIX_BANK_ORDER +
            "\nPath('ground_truth.json').write_text('{}', encoding='utf-8')\n")
    st = run_loop(project, write_agent(project, body), max_iterations=1)
    assert (project / "ground_truth.json").read_bytes() == gt_before
    assert (project / "api.py").read_bytes() == api_before
    assert "защищённые файлы" in st["history"][1]["action"]


def test_edit_that_breaks_a_passing_file_is_rejected_even_if_accuracy_holds(project):
    # Чиним Озон (+1), но ломаем Т-Банк в receipt_1/receipt_3.webp → итог не должен приниматься
    body = FIX_BANK_ORDER + "\nsrc = src.replace('\"т-банк\", ', '', 1).replace('\"rub.\", \"квитанция\"', '', 1)\n"
    st = run_loop(project, write_agent(project, body), max_iterations=1)
    action = st["history"][1]["action"]
    assert action.startswith("откат"), action
    assert (st["passed"], st["total"]) == (4, 6)


def test_non_utf8_file_from_agent_is_rolled_back(project):
    original = (project / "api.py").read_bytes()
    body = "src = src  # noqa\np.write_bytes(src.encode('cp1251', errors='replace'))\nraise SystemExit(0)"
    st = run_loop(project, write_agent(project, body), max_iterations=1)
    assert (project / "api.py").read_bytes() == original
    assert "UTF-8" in st["history"][1]["action"]


def test_good_fix_keeps_crlf_bytes_exactly(project):
    st = run_loop(project, write_agent(project, FIX_BANK_ORDER))
    assert st["target_reached"]
    assert b"\r\n" in (project / "api.py").read_bytes()


def test_parse_amount_thousand_groups_nbsp_and_rub(real_api):
    pa = real_api.parse_amount
    assert pa(["Перевод", "Сегодня, 14:05 3 000 ₽"]) == 3000.0     # время не приклеивается к сумме
    assert pa(["Перевод", "12 3 000 ₽"]) == 3000.0
    assert pa(["Сумма 3\xa0000 ₽", "Комиссия 30 ₽"]) == 3000.0      # неразрывный пробел
    assert pa(["Сумма 3\u202f000 ₽"]) == 3000.0
    assert pa(["Сумма 3 000 RUB."]) == 3000.0
    assert pa(["Сумма 3000 ₽"]) == 3000.0
    assert pa(["Сумма 15000,50 ₽"]) == 15000.5
    assert pa(["Итого 1 234 567,89 руб."]) is None                 # больше 1 000 000 — как раньше


def test_rejected_with_yo_is_failed(real_api):
    for word in ("отклонён", "отменён"):
        r = real_api.build_receipt_response(["Перевод " + word, "Сумма 3 000 ₽"], 0.0)
        assert (r.status, r.error_code) == ("failed", "operation_rejected")
