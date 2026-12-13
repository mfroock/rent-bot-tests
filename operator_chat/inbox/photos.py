"""Guest photos (passports, receipts): kept for a few days, then deleted from the disk.

  - Settings -> "photos": {"delete_after_days": 3}  (0 = never delete)
  - the "Documents" window lists every guest with photos, when each one will be deleted, and downloads them (.zip)
  - a photo of a chat whose owner review is still open is kept until the review is decided
  - the message stays in the chat; only the picture is removed (the chat shows "photo deleted")
Called from the timer thread (engine.TimerRunner) at most once an hour.
"""
from __future__ import annotations

import io
import re
import sys
import threading
import time
import zipfile
from pathlib import Path

DAY = 86400
CHECK_EVERY = 3600
DELETED = "[фото удалено]"
MAX_FILE = 25_000_000                 # bytes; messengers give bots at most about 20 MB
FILE_EXT = ("pdf", "heic", "heif", "doc", "docx", "xls", "xlsx", "txt", "rtf", "odt", "zip", "mp4", "mov", "webm", "ogg",
            "oga", "opus", "mp3", "m4a", "bin")
NAME_RE = re.compile(r"^/media/([0-9a-f]{32}\.(?:jpg|png|webp|gif|" + "|".join(FILE_EXT) + r"))$")


class GuestPhotos:
    def __init__(self, engine):
        self.engine = engine
        self._lock = threading.Lock()
        self._last = 0.0

    def days(self) -> int:
        d = (self.engine.config.get().get("photos") or {}).get("delete_after_days", 3)
        return d if isinstance(d, int) and not isinstance(d, bool) and d >= 0 else 3

    def _rows(self, chat_id: int | None = None) -> list[dict]:
        store = self.engine.store
        """Every stored photo and file: "image" is its address, "col" the column it is in."""
        sql = ("SELECT * FROM (SELECT id, chat_id, text, image, at, 'image' AS col, '' AS name FROM messages "
               "WHERE sender = 'client' AND image != '' UNION ALL SELECT id, chat_id, text, file, at, 'file', file_name "
               "FROM messages WHERE sender = 'client' AND file != '') WHERE 1")
        args: tuple = ()
        if chat_id is not None:
            sql += " AND chat_id = ?"
            args = (chat_id,)
        with store.lock:
            rows = store.db.execute(sql + " ORDER BY at", args).fetchall()
        return [{"id": r[0], "chat_id": r[1], "text": r[2], "image": r[3], "at": r[4], "col": r[5],
                 "name": r[6]} for r in rows]

    def _file(self, image: str) -> Path | None:
        m = NAME_RE.match(image or "")
        return self.engine.media_dir / m.group(1) if m else None

    def _held(self) -> set[int]:
        """Chats with an open owner review: their photos are kept until it is decided."""
        try:
            return {r["chat_id"] for r in self.engine.reviews._load() if r.get("kind") != "file"}
        except Exception:  # noqa: BLE001
            return set()

    def list(self) -> dict:
        days = self.days()
        held = self._held()
        chats: dict[int, dict] = {}
        for r in self._rows():
            f = self._file(r["image"])
            if not f or not f.is_file():
                continue
            c = chats.get(r["chat_id"])
            if c is None:
                chat = self.engine.store.chat(r["chat_id"]) or {}
                c = chats[r["chat_id"]] = {"chat_id": r["chat_id"], "title": chat.get("title") or f"Chat {r['chat_id']}",
                                           "channel": chat.get("channel", ""), "held": r["chat_id"] in held, "photos": []}
            c["photos"].append({"message_id": r["id"], "url": r["image"], "at": r["at"], "text": (r["text"] or "")[:200],
                                "name": r["name"],
                                "delete_at": r["at"] + days * DAY if days else None})
        out = sorted(chats.values(), key=lambda c: -max(p["at"] for p in c["photos"]))
        return {"delete_after_days": days, "guests": out}

    def zip_for(self, chat_id: int) -> tuple[bytes, int]:
        buf = io.BytesIO()
        n = 0
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for i, r in enumerate(self._rows(chat_id), 1):
                f = self._file(r["image"])
                if f and f.is_file():
                    stamp = time.strftime("%Y-%m-%d_%H-%M", time.localtime(r["at"]))
                    zf.write(f, f"{i:02d}_{stamp}{f.suffix}")
                    n += 1
        return buf.getvalue(), n

    def cleanup(self, now: float | None = None, force: bool = False) -> int:
        """Delete photos older than the setting. Returns how many were deleted. One pass at a time."""
        now = now or time.time()
        with self._lock:
            if not force and now - self._last < CHECK_EVERY:
                return 0
            days = self.days()
            if not days:
                self._last = now
                return 0
            cutoff = now - days * DAY
            deleted = 0
            store = self.engine.store
            referenced: set[str] = set()
            for r in self._rows():
                f = self._file(r["image"])
                if f:
                    referenced.add(f.name)
                if r["at"] >= cutoff or r["chat_id"] in self._held():      # checked again for every photo
                    continue
                try:
                    if f and f.is_file():
                        f.unlink()
                except OSError as exc:
                    print(f"photos: could not delete {f}: {exc!r}", file=sys.stderr)
                    continue
                gone = f"[файл удалён: {r['name']}]" if r["col"] == "file" else DELETED
                with store.lock:
                    col = "file" if r["col"] == "file" else "image"
                    store.db.execute(f"UPDATE messages SET {col} = '', file_name = '', text = CASE WHEN text = '' THEN ? "
                                     f"ELSE text || ' ' || ? END WHERE id = ? AND {col} = ?",
                                     (gone, gone, r["id"], r["image"]))
                    store.db.commit()
                deleted += 1
            deleted += self._orphans(cutoff, referenced)
            self._last = now
        if deleted:
            try:
                self.engine.bus.publish("photos", {"deleted": deleted})
            except Exception:  # noqa: BLE001
                pass
        return deleted

    def _orphans(self, cutoff: float, referenced: set[str]) -> int:
        """Old photo files that no message points to any more (a chat removed, a failed save): deleted too."""
        n = 0
        d = self.engine.media_dir
        if not d.is_dir():
            return 0
        held = {Path(p["url"]).name for c in self._held_photos() for p in c}
        for f in d.iterdir():
            if not NAME_RE.match("/media/" + f.name) or f.name in referenced or f.name in held:
                continue
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
                    n += 1
            except OSError as exc:
                print(f"photos: could not delete {f}: {exc!r}", file=sys.stderr)
        return n

    def _held_photos(self) -> list[list[dict]]:
        try:
            return [self.engine.reviews._photos(r) for r in self.engine.reviews._load() if r.get("kind") != "file"]
        except Exception:  # noqa: BLE001
            return []
