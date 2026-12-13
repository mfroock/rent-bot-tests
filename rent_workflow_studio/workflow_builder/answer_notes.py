"""Notes about the bot's and the AI's answers, written while chatting in the editor: "I would say it like this".

They are kept in one JSON file (<schemes>/notes/answer_notes.json). A note changes nothing in the scheme by itself.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path

LIMITS = {"better": 4000, "comment": 4000, "answer": 8000, "guest": 4000, "scheme": 200, "state": 200, "state_name": 300}
MAX_NOTES = 5000
_lock = threading.Lock()


class NoteError(ValueError):
    pass


def load(path: Path) -> list[dict]:
    """All notes, oldest first. A damaged file raises NoteError, so that it is never overwritten."""
    if not Path(path).is_file():
        return []
    try:
        notes = json.loads(Path(path).read_text(encoding="utf-8"))["notes"]
        if not isinstance(notes, list):
            raise TypeError
        return notes
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError):
        raise NoteError(f"the notes file is damaged: {path}") from None


def _write(path: Path, notes: list[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"notes": notes}, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _text(body: dict, key: str) -> str:
    value = body.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise NoteError(f"'{key}' must be text")
    if len(value) > LIMITS[key]:
        raise NoteError(f"'{key}' is too long (at most {LIMITS[key]} characters)")
    return value.strip()


def save(path: Path, body: dict) -> dict:
    """Add a note, or with "id" change its two texts. Returns the note."""
    better, comment = _text(body, "better"), _text(body, "comment")
    if not better and not comment:
        raise NoteError("write what you would say, or a comment")
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    with _lock:
        notes = load(path)
        if body.get("id"):
            note = next((n for n in notes if n.get("id") == body["id"]), None)
            if note is None:
                raise NoteError("this note was deleted")
            note.update(better=better, comment=comment, changed=now)
        else:
            answer = _text(body, "answer")
            if not answer:
                raise NoteError("'answer' is empty")
            if len(notes) >= MAX_NOTES:
                raise NoteError(f"there are already {MAX_NOTES} notes; download them and delete old ones")
            note = {"id": uuid.uuid4().hex, "created": now, "by": "ai" if body.get("by") == "ai" else "bot",
                    "answer": answer, "better": better, "comment": comment}
            note.update({k: _text(body, k) for k in ("guest", "scheme", "state", "state_name")})
            notes.append(note)
        _write(path, notes)
    return note


def delete(path: Path, note_id) -> None:
    with _lock:
        notes = load(path)
        left = [n for n in notes if n.get("id") != note_id]
        if len(left) == len(notes):
            raise NoteError("this note was already deleted")
        _write(path, left)
