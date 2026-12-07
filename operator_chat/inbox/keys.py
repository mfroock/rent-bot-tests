"""Avito keys and the RealtyCalendar login, typed in the page (Settings -> Keys) instead of editing .env by hand.

  operator_chat/.env : AVITO_CLIENT_ID, AVITO_CLIENT_SECRET, AVITO_USER_ID, AVITO_POLL_SECONDS (read chats every N s)
  rc-bot/.env        : RC_LOGIN, RC_PASSWORD, RC_API_TOKEN

Saving rewrites only those lines (comments and other lines stay). The values are never sent back to the page:
only "set" and a short hint. "Reload Avito" builds a new Avito client from the saved keys inside this app;
"Reload RealtyCalendar" restarts the rc_debt service through the restarter that start.py registers here
(when the inbox runs alone, run rc-bot by hand).
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

from .avito import env_value
from .config import ROOT

INBOX_ENV = ROOT / ".env"
RC_DIR = Path(os.environ.get("RC_BOT_DIR") or (ROOT.parent / "rc-bot"))
RC_ENV = RC_DIR / ".env"
RC_SESSION = RC_DIR / "session.json"

# group -> (file, [(key, secret?)])
FIELDS = {
    "avito": [("AVITO_CLIENT_ID", False), ("AVITO_CLIENT_SECRET", True), ("AVITO_USER_ID", False),
              ("AVITO_POLL_SECONDS", False)],
    "realty": [("RC_LOGIN", False), ("RC_PASSWORD", True), ("RC_API_TOKEN", True)],
}
MAX_LEN = 500
_lock = threading.Lock()
_restarters: dict = {}            # "realty" -> callable() -> str, registered by start.py


def env_file(group: str) -> Path:
    return INBOX_ENV if group == "avito" else RC_ENV


def read_env(path: Path) -> dict:
    out = {}
    if not Path(path).is_file():
        return out
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = env_value(v)
    return out


def write_env(path: Path, values: dict) -> None:
    """Set KEY=value lines (value None = remove the line); every other line is kept as it was."""
    path = Path(path)
    lines = path.read_text(encoding="utf-8-sig").split("\n") if path.is_file() else []
    lines = [x.rstrip("\r") for x in lines]
    while lines and not lines[-1].strip():
        lines.pop()
    left = dict(values)
    out = []
    for line in lines:
        s = line.strip()
        key = s.partition("=")[0].strip() if s and not s.startswith("#") and "=" in s else None
        if key in values:                  # every copy of the key goes; the new value is written once
            v = left.pop(key, None)
            if v is not None:
                out.append(f"{key}={v}")
            continue
        out.append(line)
    out += [f"{k}={v}" for k, v in left.items() if v is not None]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    if os.name == "posix":
        os.chmod(path, 0o600)


def hint(value: str, secret: bool) -> str:
    if not value:
        return ""
    if secret:
        return f"{len(value)} characters"
    return value if len(value) <= 8 else value[:4] + "…" + value[-2:]


def status() -> dict:
    """What is saved, without the secret values."""
    out = {}
    for group, fields in FIELDS.items():
        saved = read_env(env_file(group))
        out[group] = {"file": str(env_file(group)),
                      "keys": {k: {"set": bool(saved.get(k)), "hint": hint(saved.get(k, ""), secret)}
                               for k, secret in fields}}
    out["realty"]["can_restart"] = "realty" in _restarters
    return out


def clean(key: str, value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    value = value.strip()
    if not value:
        return None
    if len(value) > MAX_LEN or value.splitlines() != [value] or any(ord(c) < 32 for c in value):
        raise ValueError(f"{key}: one line of at most {MAX_LEN} characters")
    if value[0] in "\"'#" or value[-1] in "\"'":
        raise ValueError(f"{key} must not start with a quote or #, nor end with a quote")
    if env_value(value) != value:
        raise ValueError(f"{key} must not contain a space followed by # (the .env file reads that as a comment)")
    if key == "AVITO_POLL_SECONDS":
        try:
            seconds = float(value)
        except ValueError:
            seconds = -1
        if not 3 <= seconds <= 600:
            raise ValueError("Avito: read chats every 3 to 600 seconds")
        value = f"{seconds:g}"
    return value


def save(changes: dict) -> dict:
    """changes: {"avito": {"AVITO_CLIENT_ID": "...", ...}, "realty": {...}}. A key left out = unchanged,
    "" or null = removed. Returns {"changed": {group: [keys]}}."""
    if not isinstance(changes, dict):
        raise ValueError("keys must be an object")
    todo = {}
    for group, given in changes.items():
        if group not in FIELDS:
            raise ValueError(f"unknown group {group}: avito or realty")
        if not isinstance(given, dict):
            raise ValueError(f"{group} must be an object")
        allowed = {k for k, _ in FIELDS[group]}
        for k in given:
            if k not in allowed:
                raise ValueError(f"{group}: unknown key {k}")
        todo[group] = {k: clean(k, v) for k, v in given.items()}
    changed = {}
    with _lock:
        for group, values in todo.items():
            path = env_file(group)
            before = read_env(path)
            diff = {k: v for k, v in values.items() if (before.get(k) or None) != v}
            if not diff:
                continue
            write_env(path, diff)
            changed[group] = sorted(diff)
            if group == "avito":                       # this process reads these from os.environ
                for k, v in diff.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
            if group == "realty" and "RC_LOGIN" in diff and RC_SESSION.is_file():
                try:
                    RC_SESSION.unlink()                # the saved browser login belongs to the old account
                except OSError:
                    pass
    return {"changed": changed}


def register_restart(name: str, fn) -> None:
    _restarters[name] = fn


def restart_realty() -> tuple[bool, str]:
    fn = _restarters.get("realty")
    if fn is None:
        return False, ("this inbox was not started by start.bat, so it cannot restart the RealtyCalendar service: "
                       "close rc-bot's window and start it again (python rc_debt.py --serve)")
    try:
        return True, str(fn() or "restarted")
    except Exception as exc:  # noqa: BLE001 - shown to the owner
        return False, f"could not restart: {exc}"
