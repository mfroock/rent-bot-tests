"""Install and check everything the rent bot needs (run by setup.bat; safe to run again any time).

    setup.bat                      everything, asks before anything big
    setup.bat --yes                no questions (answers yes)
    setup.bat --from C:\\old\\bot    first copy your settings, chats and test files from an older version
    setup.bat --only receipts      one part: settings, tesseract, debt, receipts, passports, checks
    setup.bat --dry-run            only say what would be done

Steps (each is skipped when it is already done):
  1. settings.bat from settings.example.bat (your paths and options; new versions never overwrite it)
  2. Tesseract OCR with Russian (receipts)            - winget, rus.traineddata
  3. rc-bot\\venv with playwright + Chromium (debt)
  4. receipt_analyzer\\venv (receipts)
  5. passport venv + RussianDocsOCR + its models (~1.5 GB with the models; needs git)
  6. checks: the receipt test, the passport test (loads the models), Ollama reachable
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
RECEIPTS_DIR = HERE / "receipt_analyzer"
PASSPORTS_DIR = HERE / "passport_analyzer"
RC_DIR = HERE / "rc-bot"
TESSERACT_PATHS = (r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe")
GIT_PATHS = (r"C:\Program Files\Git\cmd\git.exe", r"C:\Program Files (x86)\Git\cmd\git.exe")
RUS_URL = "https://github.com/tesseract-ocr/tessdata/raw/main/rus.traineddata"
RDOCS_GIT = "git+https://github.com/protei300/RussianDocsOCR.git"
PARTS = ("settings", "tesseract", "debt", "receipts", "passports", "checks")

# what --from copies from an older version: (path, is a folder)
CARRY = [("operator_chat/.env", False), ("operator_chat/config.json", False), ("operator_chat/data", True),
         ("rent_workflow_studio/schemes/notes", True),
         ("rc-bot/.env", False), ("settings.bat", False),
         ("receipt_analyzer/test_receipts", True), ("receipt_analyzer/ground_truth.json", False),
         ("receipt_analyzer/eval_history.json", False),
         ("passport_analyzer/test_passports", True), ("passport_analyzer/ground_truth.json", False),
         ("passport_analyzer/eval_history.json", False)]

results: list[tuple[str, str, str]] = []          # (part, OK | FIXED | SKIPPED | FAILED, note)


def say(text: str = "") -> None:
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "ascii"
        print(text.encode(enc, "replace").decode(enc), flush=True)


def report(part: str, status: str, note: str = "") -> None:
    results.append((part, status, note))
    say(f"  -> {status}{': ' + note if note else ''}")


class Runner:
    def __init__(self, yes: bool, dry: bool):
        self.yes, self.dry = yes, dry

    def ask(self, question: str) -> bool:
        if self.yes or self.dry:
            return True
        try:
            return input(f"  {question} [Y/n] ").strip().lower() in ("", "y", "yes", "д", "да")
        except EOFError:
            return False

    def run(self, cmd: list, cwd: Path | None = None, env: dict | None = None) -> bool:
        say("  $ " + " ".join(str(c) for c in cmd))
        if self.dry:
            return True
        try:
            return subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None, env=env).returncode == 0
        except OSError as exc:
            say(f"  ! {exc}")
            return False


def venv_python(folder: Path) -> Path:
    return folder / "venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def has_modules(python: Path, modules: list[str]) -> list[str]:
    """The modules `python` cannot find; all of them when python does not run."""
    code = f"import importlib.util; print(','.join(m for m in {modules!r} if importlib.util.find_spec(m) is None))"
    try:
        out = subprocess.run([str(python), "-c", code], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return list(modules)
    if out.returncode != 0:
        return list(modules)
    return [m for m in out.stdout.strip().split(",") if m]


def make_venv(r: Runner, folder: Path, requirements: list[list[str]], modules: list[str], name: str) -> Path | None:
    """folder/venv with the requirements; reused when it already has `modules`."""
    py = venv_python(folder)
    if py.is_file() and not has_modules(py, modules):
        say(f"  {name}: venv already has {', '.join(modules)}")
        return py
    if not py.is_file():
        if not r.run([sys.executable, "-m", "venv", folder / "venv"]):
            return None
    r.run([py, "-m", "pip", "install", "--upgrade", "pip"])
    for req in requirements:
        if not r.run([py, "-m", "pip", "install", *req], cwd=folder):
            return None
    return py


# ---------- 0. carry over from an older version ----------
def carry_over(r: Runner, old: Path) -> None:
    say(f"\n== Copy your settings, chats and test files from {old}")
    if not (old / "operator_chat").is_dir():
        return report("carry", "FAILED", f"{old} has no operator_chat folder - is it the bot folder?")
    copied = []
    for rel, is_dir in CARRY:
        src, dst = old / rel, HERE / rel
        if not src.exists() or src.resolve() == dst.resolve():
            continue
        say(f"  copy {rel}")
        if r.dry:
            copied.append(rel)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if is_dir:
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)
        copied.append(rel)
    report("carry", "OK", f"{len(copied)} copied")


# ---------- 1. settings.bat ----------
def settings(r: Runner) -> None:
    say("\n== 1. settings.bat")
    target, example = HERE / "settings.bat", HERE / "settings.example.bat"
    if target.is_file():
        return report("settings", "OK", "settings.bat exists (yours, not changed)")
    if not example.is_file():
        return report("settings", "FAILED", "settings.example.bat is missing")
    if not r.dry:
        shutil.copy2(example, target)
    report("settings", "FIXED", "made settings.bat - open it in Notepad to change paths and options")


# ---------- 2. Tesseract ----------
def find_tesseract() -> str | None:
    for cmd in (os.environ.get("TESSERACT_CMD"), shutil.which("tesseract"), *TESSERACT_PATHS):
        if cmd and os.path.isfile(cmd):
            return cmd
    return None


def tesseract_langs(cmd: str) -> list[str]:
    try:
        out = subprocess.run([cmd, "--list-langs"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    return (out.stdout + out.stderr).split()


def tesseract(r: Runner) -> None:
    say("\n== 2. Tesseract OCR with Russian (receipts)")
    cmd = find_tesseract()
    if not cmd:
        if WINDOWS and shutil.which("winget") and r.ask("Tesseract is not installed. Install it with winget now?"):
            r.run(["winget", "install", "-e", "--id", "UB-Mannheim.TesseractOCR",
                   "--accept-package-agreements", "--accept-source-agreements"])
            cmd = find_tesseract()
        if not cmd:
            return report("tesseract", "FAILED", "install it from https://github.com/UB-Mannheim/tesseract/wiki "
                                                  "(tick Russian), then run setup.bat again")
    if "rus" in tesseract_langs(cmd):
        return report("tesseract", "OK", f"{cmd} with rus")
    tessdata = Path(cmd).parent / "tessdata"
    if not r.ask(f"Tesseract has no Russian. Download rus.traineddata into {tessdata}?"):
        return report("tesseract", "FAILED", "no Russian language: receipts fall back to PaddleOCR")
    if r.dry:
        return report("tesseract", "FIXED", "would download rus.traineddata")
    tmp = Path(tempfile.gettempdir()) / "rus.traineddata"
    try:
        say(f"  downloading {RUS_URL}")
        urllib.request.urlretrieve(RUS_URL, tmp)
        try:
            shutil.copy2(tmp, tessdata / "rus.traineddata")
        except PermissionError:          # Program Files: copy as administrator (Windows asks once)
            say("  Program Files needs administrator rights: Windows will ask you to allow it")
            r.run(["powershell", "-NoProfile", "-Command",
                   f"Start-Process powershell -Verb RunAs -Wait -ArgumentList "
                   f"'-NoProfile -Command Copy-Item -Force \"{tmp}\" \"{tessdata}\"'"])
    except OSError as exc:
        return report("tesseract", "FAILED", f"download/copy failed: {exc}")
    if "rus" in tesseract_langs(cmd):
        return report("tesseract", "FIXED", "Russian added")
    report("tesseract", "FAILED", f"copy {tmp} into {tessdata} by hand")


# ---------- 3. debt service (rc-bot) ----------
def debt(r: Runner) -> None:
    say("\n== 3. rc-bot venv: playwright + Chromium (RealtyCalendar debt)")
    if not (RC_DIR / "rc_debt.py").is_file():
        return report("debt", "SKIPPED", "no rc-bot folder")
    py = make_venv(r, RC_DIR, [["playwright"]], ["playwright"], "rc-bot")
    if py is None:
        return report("debt", "FAILED", "pip install playwright failed (see above)")
    if not r.run([py, "-m", "playwright", "install", "chromium"]):
        return report("debt", "FAILED", "playwright install chromium failed")
    note = "" if (RC_DIR / ".env").is_file() else " - fill rc-bot\\.env (RC_LOGIN, RC_PASSWORD)"
    report("debt", "OK", "venv ready" + note)


# ---------- 4. receipts ----------
def receipts(r: Runner) -> None:
    folder = Path(os.environ.get("RECEIPTS_DIR") or RECEIPTS_DIR)
    say(f"\n== 4. Receipt checker venv ({folder})")
    if not (folder / "requirements.txt").is_file():
        return report("receipts", "FAILED", f"{folder} has no requirements.txt")
    py = make_venv(r, folder, [["-r", "requirements.txt"]], ["fastapi", "uvicorn", "pypdf", "PIL", "multipart"],
                   "receipts")
    if py is None:
        return report("receipts", "FAILED", "pip install -r requirements.txt failed (see above)")
    report("receipts", "OK", str(py))


# ---------- 5. passports ----------
def find_git() -> str | None:
    found = shutil.which("git")
    if found:
        return found
    return next((g for g in GIT_PATHS if os.path.isfile(g)), None)


def passports(r: Runner) -> None:
    folder = Path(os.environ.get("PASSPORTS_DIR") or PASSPORTS_DIR)
    say(f"\n== 5. Passport checker ({folder}): venv, RussianDocsOCR, models")
    if folder.resolve() != PASSPORTS_DIR.resolve() and not (folder / "service.py").is_file():
        if not r.ask(f"{folder} has no service.py. Copy api.py, service.py, app.py, tests from this version into it?"):
            return report("passports", "FAILED", f"{folder} has no service.py")
        for name in ("api.py", "service.py", "app.py", "pytest.ini", "requirements.txt", "ground_truth.example.json"):
            if (PASSPORTS_DIR / name).is_file() and not r.dry:
                shutil.copy2(PASSPORTS_DIR / name, folder / name)
        if not r.dry:
            shutil.copytree(PASSPORTS_DIR / "tests", folder / "tests", dirs_exist_ok=True)
            (folder / "test_passports").mkdir(exist_ok=True)
    py = venv_python(folder)
    if py.is_file() and not has_modules(py, ["fastapi", "uvicorn", "multipart", "document_processing"]):
        say("  venv already has RussianDocsOCR")
    else:
        if not r.ask("Install RussianDocsOCR (about 1.5 GB with its models, takes a while)?"):
            return report("passports", "SKIPPED", "not installed: the Passports view will say so")
        env = dict(os.environ)
        git = find_git()
        if not git and WINDOWS and shutil.which("winget") and r.ask("git is needed. Install Git for Windows with winget?"):
            r.run(["winget", "install", "-e", "--id", "Git.Git", "--accept-package-agreements",
                   "--accept-source-agreements"])
            git = find_git()
        if not git:
            return report("passports", "FAILED", "git is missing: https://git-scm.com/download/win, then setup.bat again")
        env["PATH"] = str(Path(git).parent) + os.pathsep + env.get("PATH", "")   # a fresh install is not on PATH yet
        if not py.is_file() and not r.run([sys.executable, "-m", "venv", folder / "venv"]):
            return report("passports", "FAILED", "could not make the venv")
        r.run([py, "-m", "pip", "install", "--upgrade", "pip"], env=env)
        if not r.run([py, "-m", "pip", "install", "-r", "requirements.txt"], cwd=folder, env=env):
            return report("passports", "FAILED", "pip install -r requirements.txt failed (see above)")
    # the weights are not in the pip package: fetch them (only missing or changed files are downloaded)
    say("  models (only missing or changed ones are downloaded)")
    if not r.run([py, "-m", "document_processing.fetch_models"], cwd=folder):
        return report("passports", "FAILED", "model download failed: run setup.bat again (it resumes)")
    report("passports", "OK", str(py))


# ---------- 6. checks ----------
def checks(r: Runner) -> None:
    say("\n== 6. Checks")
    rfolder = Path(os.environ.get("RECEIPTS_DIR") or RECEIPTS_DIR)
    rpy = venv_python(rfolder)
    if rpy.is_file() and (rfolder / "tdd_dashboard.py").is_file():
        ok = r.run([rpy, "tdd_dashboard.py", "--check"], cwd=rfolder)
        report("check receipts", "OK" if ok else "FAILED", "" if ok else "accuracy below the target (see above)")
    pfolder = Path(os.environ.get("PASSPORTS_DIR") or PASSPORTS_DIR)
    ppy = venv_python(pfolder)
    if ppy.is_file() and (pfolder / "ground_truth.json").is_file():
        if r.ask("Run the passport test now (loads the models, ~1 GB RAM, a minute)?"):
            ok = r.run([ppy, "service.py", "--check"], cwd=pfolder)
            report("check passports", "OK" if ok else "FAILED", "" if ok else "below the target or not loaded (see above)")
    elif ppy.is_file():
        report("check passports", "SKIPPED", "no ground_truth.json yet (copy ground_truth.example.json and fill it)")
    try:
        url = os.environ.get("OLLAMA_BASE_URL") or env_value(HERE / "operator_chat" / ".env", "OLLAMA_BASE_URL") \
            or "http://localhost:11434"
        with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=3):
            report("ollama", "OK", url)
    except OSError:
        report("ollama", "SKIPPED", "Ollama is not running: the bot answers without Qwen until you start it")


def env_value(path: Path, key: str) -> str:
    """KEY=value from a .env file ('' when missing); a trailing '# comment' is dropped."""
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith(key + "="):
                return line.split("=", 1)[1].split(" #", 1)[0].strip().strip('"')
    except OSError:
        pass
    return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="setup.bat", description="Install and check everything the rent bot needs")
    ap.add_argument("--yes", action="store_true", help="answer yes to every question")
    ap.add_argument("--dry-run", action="store_true", help="only say what would be done")
    ap.add_argument("--from", dest="old", help="older bot folder: copy settings, chats and test files from it")
    ap.add_argument("--only", choices=PARTS, action="append", help="run only this part (can repeat)")
    args = ap.parse_args(argv)
    r = Runner(args.yes, args.dry_run)
    if sys.version_info < (3, 10):
        say(f"Python {sys.version.split()[0]} is too old: install Python 3.12 from python.org (tick 'Add to PATH').")
        return 1
    say(f"Rent bot setup in {HERE} (Python {sys.version.split()[0]})" + ("  [dry run]" if args.dry_run else ""))
    if args.old:
        carry_over(r, Path(args.old))
    steps = {"settings": settings, "tesseract": tesseract, "debt": debt, "receipts": receipts,
             "passports": passports, "checks": checks}
    for part in args.only or PARTS:
        try:
            steps[part](r)
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001 - one broken part must not stop the others
            report(part, "FAILED", f"{type(exc).__name__}: {exc}")
    say("\n== Summary")
    for part, status, note in results:
        say(f"  {status:8} {part:16} {note}")
    failed = [p for p, s, _ in results if s == "FAILED"]
    say("\nAll set. Start the bot with start.bat." if not failed else
        f"\n{len(failed)} part(s) need attention (above). Fix them and run setup.bat again: finished parts are skipped.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
