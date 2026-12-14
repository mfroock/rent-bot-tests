"""Start everything in one window:  python start.py  [--port 18090] [--no-debt] [--no-ai] [--no-browser]

  - the blueprint editor's server on http://127.0.0.1:8080 (in this process; if an editor already runs there, it is used)
  - the RealtyCalendar debt service (rc-bot/rc_debt.py --serve, with rc-bot's own venv), its lines start with [debt]
  - the receipt checker (receipt_analyzer/service.py with its own venv) on http://127.0.0.1:8000, lines start with [receipts]
  - the passport checker (passport_analyzer/service.py with its own venv) on http://127.0.0.1:8002, lines [passports]
  - the local AI: Ollama is started when it is off and the text model is loaded, lines start with [ai]
  - the guest inbox on http://127.0.0.1:18090/ with Chats, Review, Docs, Owner, API keys, Editor and Settings on the left

Ctrl+C (or closing the window) stops all of them. The old way (each folder's run.bat) still works.
"""
from __future__ import annotations

import argparse
import atexit
import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
INBOX_DIR = HERE / "operator_chat"
STUDIO_DIR = HERE / "rent_workflow_studio"
RC_DIR = HERE / "rc-bot"
RECEIPTS_DIR = HERE / "receipt_analyzer"
EDITOR_PORT = 8080
DEBT_PORT = 8765
RECEIPTS_PORT = 8000
RECEIPTS_MODULES = ("fastapi", "uvicorn", "pypdf", "PIL", "multipart")
PASSPORTS_DIR = HERE / "passport_analyzer"
PASSPORTS_PORT = 8002
PASSPORTS_MODULES = ("fastapi", "uvicorn", "multipart", "document_processing")

for _p in (INBOX_DIR, STUDIO_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


# ---------- small helpers (tested in operator_chat/tests/test_unified.py) ----------
def venv_python(rc_dir: Path, windows: bool | None = None) -> Path:
    """Where rc-bot's venv keeps its python."""
    if windows is None:
        windows = os.name == "nt"
    return Path(rc_dir) / "venv" / ("Scripts/python.exe" if windows else "bin/python")


def has_playwright() -> bool:
    return importlib.util.find_spec("playwright") is not None


def pick_debt_python(rc_dir: Path, windows: bool | None = None, current: str | None = None,
                     exists=None, playwright_here=None) -> tuple[str | None, str]:
    """(python to run rc_debt.py with, or None; the reason in one line).
    rc-bot's venv first; this python only when playwright is installed in it."""
    exists = exists or (lambda p: Path(p).is_file())
    playwright_here = playwright_here or has_playwright
    rc_dir = Path(rc_dir)
    if not exists(rc_dir / "rc_debt.py"):
        return None, f"{rc_dir / 'rc_debt.py'} not found"
    venv = venv_python(rc_dir, windows)
    if exists(venv):
        return str(venv), f"using {venv}"
    if playwright_here():
        return current or sys.executable, "no rc-bot venv; using this Python (it has playwright)"
    return None, (f"no {venv} and no playwright in this Python. Make the venv once (README_FIRST.txt, "
                  "Start, step 1)")


def pick_service_python(folder: Path, modules: tuple, windows: bool | None = None, current: str | None = None,
                        exists=None, has_modules=None) -> tuple[str | None, str]:
    """(python to run folder/service.py with, or None; the reason in one line).
    The folder's own venv first; this python only when it has every module the service needs."""
    exists = exists or (lambda p: Path(p).is_file())
    has_modules = has_modules or (lambda: all(importlib.util.find_spec(m) is not None for m in modules))
    folder = Path(folder)
    if not exists(folder / "service.py"):
        return None, f"{folder / 'service.py'} not found"
    venv = venv_python(folder, windows)
    if exists(venv):
        return str(venv), f"using {venv}"
    if has_modules():
        return current or sys.executable, f"no {folder.name} venv; using this Python (it has {', '.join(modules)})"
    return None, (f"no {venv}. Make it once: cd {folder} && python -m venv venv && "
                  "venv\\Scripts\\pip install -r requirements.txt  (README_FIRST.txt)")


def pick_receipts_python(receipts_dir: Path, windows: bool | None = None, current: str | None = None,
                         exists=None, has_modules=None) -> tuple[str | None, str]:
    return pick_service_python(receipts_dir, RECEIPTS_MODULES, windows, current, exists, has_modules)


def pick_passports_python(passports_dir: Path, windows: bool | None = None, current: str | None = None,
                          exists=None, has_modules=None) -> tuple[str | None, str]:
    return pick_service_python(passports_dir, PASSPORTS_MODULES, windows, current, exists, has_modules)


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def editor_folder(port: int) -> str:
    """The schemes folder of the editor already running on this port ("" when it does not say: an old version)."""
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", "/health")
        return str(json.loads(conn.getresponse().read().decode("utf-8")).get("schemes") or "")
    except Exception:  # noqa: BLE001
        return ""
    finally:
        conn.close()


def is_editor(port: int) -> bool:
    """True when the program on this port answers like the blueprint editor (GET /health).
    http.client, not urllib: urllib would send it through HTTP_PROXY / the Windows proxy settings."""
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", "/health")
        return "chat_engine" in json.loads(conn.getresponse().read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - anything else on that port is "not the editor"
        return False
    finally:
        conn.close()


def say(text: str) -> None:
    """print() that never fails: a console that cannot show a letter gets "?" instead of an error."""
    try:
        print(text, flush=True)
    except Exception:  # noqa: BLE001
        try:
            enc = getattr(sys.stdout, "encoding", None) or "ascii"
            sys.stdout.write(text.encode(enc, "replace").decode(enc, "replace") + "\n")
            sys.stdout.flush()
        except Exception:  # noqa: BLE001 - lose the line, keep running
            pass


# ---------- the local AI ----------
AI_KEYS = ("OLLAMA_BASE_URL", "OLLAMA_MODEL", "VISION_MODEL", "OLLAMA_API_KEY", "OLLAMA_TIMEOUT")


def load_ai_settings(path: Path = INBOX_DIR / ".env") -> None:
    """The AI lines of operator_chat/.env into the environment, before the editor makes its AI clients (the inbox reads
    the whole file later). Values already set in the environment win."""
    from inbox.avito import env_value
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, eq, value = line.strip().partition("=")
        if eq and key.strip() in AI_KEYS and env_value(value):
            os.environ.setdefault(key.strip(), env_value(value))


def start_ai() -> threading.Thread:
    """Start Ollama and load the text model in the background: the app opens at once, the AI joins when it is ready."""
    def run() -> None:
        try:
            from workflow_builder.ai_restart import ensure_ai
            from workflow_builder.llm import LLMConfig
            text, vision = LLMConfig.from_env(), LLMConfig.from_env(vision=True)
            ensure_ai(text.base_url, [text.model, vision.model], say=lambda t: say(f"[ai] {t}"))
        except Exception as exc:  # noqa: BLE001 - the bot works without the AI
            say(f"[ai] not started: {exc}. The bot answers without AI.")
    thread = threading.Thread(target=run, daemon=True, name="ai-start")
    thread.start()
    return thread


# ---------- the three parts ----------
def start_editor() -> None:
    if port_open(EDITOR_PORT):
        if is_editor(EDITOR_PORT):
            folder = editor_folder(EDITOR_PORT)
            if Path(folder or "?").resolve() != (STUDIO_DIR / "schemes").resolve():
                print("!" * 78)
                print(f"Editor: an OLD editor already runs on port {EDITOR_PORT} (schemes: {folder or 'an older version'}).")
                print("It shows the OLD schemes. Close every old black window of the bot and start start.bat again.")
                print("!" * 78)
            else:
                print(f"Editor: already running on http://127.0.0.1:{EDITOR_PORT}/, using it")
        else:
            print(f"Editor: port {EDITOR_PORT} is used by another program; the Editor view will not work")
        return
    try:
        from workflow_builder.llm import ChatClient, LLMConfig
        from workflow_builder.server import serve
        server = serve("127.0.0.1", EDITOR_PORT, STUDIO_DIR / "schemes", ChatClient(), 3,
                       ChatClient(LLMConfig.from_env(vision=True)))
    except Exception as exc:  # noqa: BLE001 - the inbox still runs without the editor
        print(f"Editor: could not start ({exc}); the Editor view will not work")
        return
    threading.Thread(target=server.serve_forever, daemon=True, name="editor").start()
    print(f"Editor on http://127.0.0.1:{EDITOR_PORT}/ (schemes in {STUDIO_DIR / 'schemes'})")


def start_debt() -> subprocess.Popen | None:
    if not (RC_DIR / "rc_debt.py").is_file():
        return None
    if port_open(DEBT_PORT):
        print(f"[debt] something already runs on port {DEBT_PORT}; using it")
        return None
    python, why = pick_debt_python(RC_DIR)
    if python is None:
        print(f"[debt] not started: {why}. The Debt view will say the service is off.")
        return None
    if not (RC_DIR / ".env").is_file():
        print("[debt] note: rc-bot/.env is missing (RC_LOGIN, RC_PASSWORD); lookups will fail until you add it")
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    # Windows: its own process group, so that stop_debt can send it Ctrl+Break and kill its Chromium with taskkill /T
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.Popen([python, "rc_debt.py", "--serve", "--port", str(DEBT_PORT)], cwd=str(RC_DIR), env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                creationflags=flags)
    except OSError as exc:
        print(f"[debt] not started: {exc}. The Debt view will say the service is off.")
        return None
    print(f"[debt] starting ({why})")
    threading.Thread(target=pump, args=(proc,), daemon=True, name="debt-output").start()
    return proc


def missing_modules(python: str, modules: tuple) -> list[str]:
    """The modules `python` cannot find (a quick find_spec, nothing heavy is imported). [] when the check fails."""
    code = ("import importlib.util, sys; "
            f"print(','.join(m for m in {list(modules)!r} if importlib.util.find_spec(m) is None))")
    try:
        out = subprocess.run([python, "-c", code], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    return [m for m in (out.stdout or "").strip().split(",") if m] if out.returncode == 0 else []


def start_service(tag: str, view: str, folder: Path, port: int, pick, modules: tuple = ()) -> subprocess.Popen | None:
    """python -m uvicorn service:app in `folder`, with that folder's venv; its lines start with [tag]."""
    folder = Path(folder)
    if not (folder / "service.py").is_file():
        print(f"[{tag}] not started: {folder / 'service.py'} not found. The {view} view will say it is off.")
        return None
    if port_open(port):
        print(f"[{tag}] something already runs on port {port}; using it")
        return None
    python, why = pick(folder)
    if python is None:
        print(f"[{tag}] not started: {why}. The {view} view will say it is off.")
        return None
    missing = missing_modules(python, modules) if modules else []
    if missing:
        print(f"[{tag}] WARNING: {python} has no {', '.join(missing)}. Install them in that venv "
              f"(cd {folder} && venv\\Scripts\\pip install -r requirements.txt) or start with --{tag}-dir "
              "pointing to the folder where they are installed.")
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.Popen([python, "-m", "uvicorn", "service:app", "--host", "127.0.0.1", "--port", str(port)],
                                cwd=str(folder), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
    except OSError as exc:
        print(f"[{tag}] not started: {exc}. The {view} view will say it is off.")
        return None
    print(f"[{tag}] starting ({why}) on http://127.0.0.1:{port}/")
    threading.Thread(target=pump, args=(proc, tag, view), daemon=True, name=f"{tag}-output").start()
    return proc


def start_receipts(receipts_dir: Path = RECEIPTS_DIR) -> subprocess.Popen | None:
    """The receipt checker (receipt_analyzer)."""
    return start_service("receipts", "Receipts", receipts_dir, RECEIPTS_PORT, pick_receipts_python, RECEIPTS_MODULES)


def start_passports(passports_dir: Path = PASSPORTS_DIR) -> subprocess.Popen | None:
    """The passport checker (passport_analyzer). Its models take ~1 GB of memory and some seconds to load."""
    return start_service("passports", "Passports", passports_dir, PASSPORTS_PORT, pick_passports_python,
                         PASSPORTS_MODULES)


def pump(proc: subprocess.Popen, tag: str = "debt", view: str = "Debt") -> None:
    """Show the service's lines with [debt] (or [tag]) in front; keeps reading the pipe whatever happens (a full pipe
    would stop the service)."""
    while True:
        try:
            raw = proc.stdout.readline()
        except Exception:  # noqa: BLE001 - the pipe is broken: nothing more to read
            break
        if not raw:
            break
        try:
            say(f"[{tag}] " + raw.decode("utf-8", "replace").rstrip())
        except Exception:  # noqa: BLE001
            pass
    try:
        code = proc.wait()
        if code not in (0, None) and not stopping.is_set() and not getattr(proc, "stopped_on_purpose", False):
            say(f"[{tag}] stopped (exit code {code}); the {view} view will say the service is off")
    except Exception:  # noqa: BLE001
        pass


stopping = threading.Event()
_stop_lock = threading.Lock()


def stop_debt(proc: subprocess.Popen | None) -> None:
    """Stop the service and everything it started (its browser). Safe to call twice (finally + atexit)."""
    with _stop_lock:
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.stopped_on_purpose = True              # its pump says nothing about this stop (Reload restarts)
        except AttributeError:
            pass
        if os.name == "nt":
            try:
                proc.send_signal(signal.CTRL_BREAK_EVENT)    # its own group: Ctrl+C of this window does not reach it
                proc.wait(5)
                return
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
            try:                                        # last resort: the whole tree, Chromium included
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=15)
                proc.wait(5)
                return
            except (OSError, subprocess.SubprocessError):
                pass
        else:
            try:
                proc.wait(2)                            # Ctrl+C in this window reaches it too: it may be closing already
                return
            except subprocess.TimeoutExpired:
                pass
            try:
                proc.send_signal(signal.SIGINT)         # lets it close its browser
                proc.wait(5)
                return
            except (OSError, subprocess.TimeoutExpired):
                pass
        try:
            proc.kill()
            proc.wait(5)
        except (OSError, subprocess.SubprocessError):
            pass


_restart_lock = threading.Lock()


def restart_debt(holder: dict, starter=None, wait_port: float = 10.0) -> str:
    """Settings -> Keys -> "Reload RealtyCalendar": stop the debt service started by this window and start it again,
    so that it reads the new rc-bot/.env. holder["proc"] is the running one (or None)."""
    starter = starter or start_debt
    with _restart_lock:
        old = holder.get("proc")
        if old is not None:
            stop_debt(old)
            holder["proc"] = None
        end = time.monotonic() + wait_port
        while port_open(DEBT_PORT):
            if time.monotonic() > end:
                raise RuntimeError(f"port {DEBT_PORT} is used by a program this window did not start; close it first")
            time.sleep(0.25)
        proc = starter()
        if proc is None:
            raise RuntimeError("the service did not start: see the [debt] lines in the black window")
        holder["proc"] = proc
        time.sleep(1.5)
        if proc.poll() is not None:
            raise RuntimeError("the service stopped at once (is the login filled in?): see the [debt] lines")
        return "RealtyCalendar service restarted; it logs in with the new login on the next lookup"


def open_browser_when_up(url: str, port: int) -> None:
    def run() -> None:
        for _ in range(120):
            if port_open(port):
                webbrowser.open(url)
                return
            time.sleep(0.25)
    threading.Thread(target=run, daemon=True, name="browser").start()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="start.py", description="Guest inbox, blueprint editor and debt service in one window")
    ap.add_argument("--port", type=int, default=18090, help="the inbox's port (default 18090)")
    ap.add_argument("--no-debt", action="store_true", help="do not start the RealtyCalendar debt service")
    ap.add_argument("--no-ai", action="store_true", help="do not start Ollama (the local AI)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--no-receipts", action="store_true", help="do not start the receipt checker")
    ap.add_argument("--receipts-dir", default=os.environ.get("RECEIPTS_DIR") or str(RECEIPTS_DIR),
                    help="the receipt checker's folder (default: receipt_analyzer next to this file)")
    ap.add_argument("--no-passports", action="store_true", help="do not start the passport checker")
    ap.add_argument("--passports-dir", default=os.environ.get("PASSPORTS_DIR") or str(PASSPORTS_DIR),
                    help="the passport checker's folder (default: passport_analyzer next to this file)")
    args = ap.parse_args(argv)

    receipts = passports = None
    debt = {"proc": None}
    atexit.register(lambda: stop_debt(debt["proc"]))
    try:                                                # Ctrl+C at any moment still stops the services
        from inbox import keys                         # Settings -> Keys can restart the debt service
        keys.register_restart("realty", lambda: restart_debt(debt))
        load_ai_settings()
        start_editor()
        if not args.no_ai:
            start_ai()
        if not args.no_debt:
            debt["proc"] = start_debt()
        if not args.no_receipts:
            receipts = start_receipts(Path(args.receipts_dir))
            if receipts is not None:
                atexit.register(stop_debt, receipts)
        if not args.no_passports:
            passports = start_passports(Path(args.passports_dir))
            if passports is not None:
                atexit.register(stop_debt, passports)
        url = f"http://127.0.0.1:{args.port}/"
        if port_open(args.port):
            print(f"Inbox: port {args.port} is already used: an OLD copy of the bot is probably still running. Close every "
                  "old black window of the bot and start start.bat again (or use --port)")
            return 1
        if not args.no_browser:
            open_browser_when_up(url, args.port)
        from inbox.__main__ import main as inbox_main
        return inbox_main(["--host", "127.0.0.1", "--port", str(args.port)])
    except KeyboardInterrupt:
        return 0
    finally:
        stopping.set()
        stop_debt(debt["proc"])
        stop_debt(receipts)
        stop_debt(passports)
        print("Stopped.")

if __name__ == "__main__":
    sys.exit(main())
