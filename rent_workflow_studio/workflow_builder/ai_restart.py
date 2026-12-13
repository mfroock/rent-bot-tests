"""Restart the local AI: Ollama and the models the editor uses.

Steps, each reported back to the editor:
1. unload every model Ollama has in memory (POST /api/generate with keep_alive 0);
2. if Ollama runs on this computer, stop the Ollama process and start it again
   (Windows: the Ollama tray app, or `ollama serve`; Linux: the systemd service, or `ollama serve`);
3. wait until Ollama answers again;
4. load the configured models again (OLLAMA_MODEL and VISION_MODEL), so the next request is fast.

Works only with Ollama. With another OpenAI-compatible server (vLLM, LM Studio) it reports that it cannot restart it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", ""}


def ollama_root(base_url: str) -> str:
    """http://localhost:11434/v1 -> http://localhost:11434"""
    root = base_url.rstrip("/")
    return root[:-3] if root.endswith("/v1") else root


def _call(url: str, body: dict | None = None, timeout: float = 10.0) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8") or "{}"
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def _alive(root: str) -> bool:
    try:
        _call(root + "/api/version", timeout=3)
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _loaded_models(root: str) -> list[str]:
    data = _call(root + "/api/ps", timeout=5)
    return [m.get("name") or m.get("model") for m in data.get("models", []) if m.get("name") or m.get("model")]


def _detached_popen(cmd: list[str]) -> None:
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def restart_process() -> str:
    """Stop and start the local Ollama process. Returns what was done; raises RuntimeError if it cannot."""
    if sys.platform == "win32":
        for image in ("ollama app.exe", "ollama.exe"):
            subprocess.run(["taskkill", "/F", "/IM", image], capture_output=True)
        time.sleep(1.5)
        app = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama app.exe")
        if os.path.isfile(app):
            _detached_popen([app])
            return "stopped Ollama and started the Ollama app again"
        exe = shutil.which("ollama")
        if not exe:
            raise RuntimeError("Ollama was stopped, but 'ollama' was not found to start it again; start Ollama by hand")
        _detached_popen([exe, "serve"])
        return "stopped Ollama and started 'ollama serve' again"

    systemctl = shutil.which("systemctl")
    if systemctl and subprocess.run([systemctl, "is-active", "--quiet", "ollama"]).returncode == 0:
        res = subprocess.run([systemctl, "restart", "ollama"], capture_output=True, text=True)
        if res.returncode == 0:
            return "restarted the ollama service"
        res = subprocess.run(["sudo", "-n", systemctl, "restart", "ollama"], capture_output=True, text=True)
        if res.returncode == 0:
            return "restarted the ollama service"
        raise RuntimeError("could not restart the ollama service (no permission): " + (res.stderr or "").strip()[:200])
    if sys.platform == "darwin" and os.path.isdir("/Applications/Ollama.app"):
        subprocess.run(["pkill", "-x", "Ollama"], capture_output=True)
        subprocess.run(["pkill", "-f", "ollama serve"], capture_output=True)
        time.sleep(1.5)
        subprocess.run(["open", "-a", "Ollama"], capture_output=True)
        return "stopped Ollama and started the Ollama app again"
    exe = shutil.which("ollama")
    if not exe:
        raise RuntimeError("'ollama' was not found on this computer")
    subprocess.run(["pkill", "-f", "ollama serve"], capture_output=True)
    time.sleep(1.5)
    _detached_popen([exe, "serve"])
    return "stopped Ollama and started 'ollama serve' again"


def start_process() -> str:
    """Start the local Ollama when it is not running. Returns what was done; raises RuntimeError if it cannot."""
    if sys.platform == "win32":
        app = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama app.exe")
        if os.path.isfile(app):
            _detached_popen([app])
            return "started the Ollama app"
    elif sys.platform == "darwin" and os.path.isdir("/Applications/Ollama.app"):
        subprocess.run(["open", "-a", "Ollama"], capture_output=True)
        return "started the Ollama app"
    else:
        systemctl = shutil.which("systemctl")
        if systemctl and subprocess.run([systemctl, "--no-ask-password", "start", "ollama"],
                                        capture_output=True).returncode == 0:
            return "started the ollama service"
    exe = shutil.which("ollama")
    if not exe:
        raise RuntimeError("Ollama is not installed on this computer (https://ollama.com/download)")
    _detached_popen([exe, "serve"])
    return "started 'ollama serve'"


def has_model(name: str, installed: list[str]) -> bool:
    """Ollama calls a model without a tag name:latest."""
    return (name if ":" in name else name + ":latest") in installed


def ensure_ai(base_url: str, models: list[str], say=print, *, wait_seconds: float = 60.0, load_timeout: float = 600.0,
              starter=start_process) -> bool:
    """Start Ollama if it is off, then load models[0] (the text model) so that the first answer is fast.
    Nothing is downloaded: a missing model is only reported. True when the text model is ready."""
    root = ollama_root(base_url)
    models = list(dict.fromkeys(m for m in models if m))
    if _alive(root):
        say(f"Ollama already runs at {root}")
    else:
        host = (urlparse(root).hostname or "").lower()
        if host not in LOCAL_HOSTS:
            say(f"Ollama does not answer at {root}; it is on another computer, start it there")
            return False
        try:
            say(starter())
        except (RuntimeError, OSError) as exc:
            say(f"not started: {exc}. The bot answers without AI.")
            return False
        deadline = time.monotonic() + wait_seconds
        while not _alive(root):
            if time.monotonic() > deadline:
                say(f"Ollama did not answer at {root} within {int(wait_seconds)} s. The bot answers without AI.")
                return False
            time.sleep(1)
    try:
        installed = [m.get("name") or m.get("model") or "" for m in _call(root + "/api/tags").get("models") or []]
    except (urllib.error.URLError, OSError, ValueError) as exc:
        say(f"could not read the list of models: {exc}")
        return False
    for name in models:
        if not has_model(name, installed):
            say(f"model {name} is not downloaded. Run once: ollama pull {name}   (or set another model in operator_chat/.env)")
    if not models or not has_model(models[0], installed):
        return False
    say(f"loading {models[0]} (a big model can take a few minutes)")
    try:
        _call(root + "/api/generate", {"model": models[0], "keep_alive": "10m"}, timeout=load_timeout)
    except urllib.error.HTTPError as exc:
        say(f"could not load {models[0]}: HTTP {exc.code} {exc.read().decode('utf-8', 'replace')[:200]}")
        return False
    except (urllib.error.URLError, OSError, ValueError) as exc:
        say(f"could not load {models[0]}: {exc}")
        return False
    say(f"{models[0]} is ready")
    return True


def restart_ai(base_url: str, models: list[str], *, restart: bool = True, wait_seconds: float = 40.0,
               load_timeout: float = 300.0, process_restarter=restart_process) -> dict:
    """Run all steps. Returns {"ok": bool, "steps": [str], "error"?: str}."""
    root = ollama_root(base_url)
    host = (urlparse(root).hostname or "").lower()
    steps: list[str] = []
    models = list(dict.fromkeys(m for m in models if m))

    # 1. unload what is in memory
    try:
        loaded = _loaded_models(root)
    except urllib.error.HTTPError as exc:
        return {"ok": False, "steps": steps,
                "error": f"{root} is not an Ollama server (HTTP {exc.code} on /api/ps); restart that server by hand"}
    except (urllib.error.URLError, OSError, ValueError):
        loaded = None
        steps.append(f"Ollama does not answer at {root}")
    if loaded:
        for name in loaded:
            try:
                _call(root + "/api/generate", {"model": name, "keep_alive": 0}, timeout=30)
                steps.append(f"unloaded {name}")
            except (urllib.error.URLError, OSError, ValueError) as exc:
                steps.append(f"could not unload {name}: {exc}")
    elif loaded is not None:
        steps.append("no models were loaded")

    # 2. restart the process when it runs here
    if restart and host in LOCAL_HOSTS:
        try:
            steps.append(process_restarter())
        except (RuntimeError, OSError) as exc:
            steps.append(f"process not restarted: {exc}")
    elif restart:
        steps.append(f"Ollama runs on another computer ({host}); only its models were reloaded")

    # 3. wait for it
    deadline = time.monotonic() + wait_seconds
    while not _alive(root):
        if time.monotonic() > deadline:
            return {"ok": False, "steps": steps, "error": f"Ollama did not come back at {root} within {int(wait_seconds)} s"}
        time.sleep(1)
    steps.append("Ollama is running")

    # 4. load the configured models again
    ok = True
    for name in models:
        try:
            _call(root + "/api/generate", {"model": name, "keep_alive": "10m"}, timeout=load_timeout)
            steps.append(f"loaded {name}")
        except urllib.error.HTTPError as exc:
            ok = False
            detail = exc.read().decode("utf-8", "replace")[:200]
            steps.append(f"could not load {name}: HTTP {exc.code} {detail}")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            ok = False
            steps.append(f"could not load {name}: {exc}")
    out = {"ok": ok, "steps": steps}
    if not ok:
        out["error"] = "some models did not load; check that they are pulled (ollama pull <model>)"
    return out
