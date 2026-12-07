"""Daily backup of operator_chat\\data (chats database, apartments, settings) into operator_chat\\backup.

  - Settings -> "backup": {"enabled": true, "folder": "backup", "keep": 14}
  - one file a day: backup\\inbox-backup-YYYY-MM-DD.zip; only the newest `keep` files are kept
  - guest photos (data\\media) are NOT copied: passports must disappear after a few days (see photos.py)
  - config.json is copied with its tokens and the owner password masked
  - the database is copied with SQLite's own backup, so a chat that is being written is not broken
Called from the timer thread (engine.TimerRunner).
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PREFIX = "inbox-backup-"


class Backups:
    def __init__(self, engine, data_dir: Path):
        self.engine = engine
        self.data_dir = Path(data_dir)
        self._lock = threading.RLock()

    def settings(self) -> dict:
        b = self.engine.config.get().get("backup") or {}
        keep = b.get("keep", 14)
        return {"enabled": b.get("enabled", True) is not False, "folder": str(b.get("folder") or "backup"),
                "keep": keep if isinstance(keep, int) and not isinstance(keep, bool) and keep >= 1 else 14}

    def folder(self) -> Path:
        f = Path(self.settings()["folder"])
        return f if f.is_absolute() else (ROOT / f)

    def list(self) -> list[dict]:
        d = self.folder()
        if not d.is_dir():
            return []
        return [{"name": p.name, "size": p.stat().st_size, "at": p.stat().st_mtime}
                for p in sorted(d.glob(PREFIX + "*.zip"), reverse=True)]

    def daily(self, now: float | None = None) -> Path | None:
        """Make today's backup if there is none yet."""
        if not self.settings()["enabled"]:
            return None
        day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
        with self._lock:
            if (self.folder() / f"{PREFIX}{day}.zip").is_file():
                return None
            return self.make(day)

    def make(self, day: str | None = None) -> Path:
        with self._lock:
            day = day or time.strftime("%Y-%m-%d")
            out_dir = self.folder()
            out_dir.mkdir(parents=True, exist_ok=True)
            target = out_dir / f"{PREFIX}{day}.zip"
            tmp = target.with_suffix(".zip.part")
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                media = Path(self.engine.media_dir).resolve()
                own = out_dir.resolve()
                for path in sorted(self.data_dir.rglob("*")):
                    rel = path.relative_to(self.data_dir)
                    real = path.resolve()
                    if (not path.is_file() or "__pycache__" in rel.parts or media in real.parents
                            or own == real.parent or own in real.parents):
                        continue                         # no guest photos, no earlier backups
                    if path.suffix == ".db":
                        self._add_db(zf, path, "data/" + rel.as_posix())
                    elif path.name.endswith(("-wal", "-shm", "-journal")):
                        continue
                    else:
                        zf.write(path, "data/" + rel.as_posix())
                cfg = self.engine.config.public()          # tokens and the owner password are masked
                zf.writestr("config.json", json.dumps(cfg, ensure_ascii=False, indent=2))
            os.replace(tmp, target)
            self._prune()
            return target

    def _add_db(self, zf: zipfile.ZipFile, path: Path, name: str) -> None:
        fd, tmp = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            src, dst = sqlite3.connect(str(path)), sqlite3.connect(tmp)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            zf.write(tmp, name)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def _prune(self) -> None:
        keep = self.settings()["keep"]
        for old in sorted(self.folder().glob(PREFIX + "*.zip"), reverse=True)[keep:]:
            try:
                old.unlink()
            except OSError as exc:
                print(f"backup: could not delete {old}: {exc!r}", file=sys.stderr)
