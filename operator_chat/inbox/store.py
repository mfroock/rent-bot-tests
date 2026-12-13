"""SQLite storage for chats, messages and notifications, plus a small event bus for live updates (SSE)."""
from __future__ import annotations

import json
import queue
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'ai',          -- 'ai' or 'manager'
    session TEXT,                             -- scheme session (JSON)
    needs_admin INTEGER NOT NULL DEFAULT 0,
    admin_reason TEXT NOT NULL DEFAULT '',
    unread INTEGER NOT NULL DEFAULT 0,
    last_text TEXT NOT NULL DEFAULT '',
    last_at REAL NOT NULL DEFAULT 0,
    UNIQUE(channel, external_id)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL REFERENCES chats(id),
    sender TEXT NOT NULL,                     -- client, bot, ai, manager, note
    text TEXT NOT NULL DEFAULT '',
    image TEXT NOT NULL DEFAULT '',           -- /media/<file> or ''
    at REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'sent',      -- sent, failed, local
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER REFERENCES chats(id),
    kind TEXT NOT NULL,                       -- help (AI asks the manager), error (AI not working), client (message in a manager chat)
    text TEXT NOT NULL,
    at REAL NOT NULL,
    read INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS turns (            -- what the bot did with every guest message (for "python -m inbox learn")
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL REFERENCES chats(id),
    message_id INTEGER,                       -- the guest message (messages.id)
    at REAL NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    image INTEGER NOT NULL DEFAULT 0,         -- 1 = a photo came with it
    state TEXT NOT NULL DEFAULT '',           -- the phase when the message came
    facts TEXT NOT NULL DEFAULT '{}',         -- facts and live data then (JSON), to check the message again later
    data TEXT NOT NULL DEFAULT '{}',
    rule TEXT NOT NULL DEFAULT '',            -- the event the bot's rules chose ('' = none)
    event TEXT NOT NULL DEFAULT '',           -- the event taken in the end (rules or AI)
    ai_event TEXT NOT NULL DEFAULT '',        -- the event the AI chose, when it was asked
    outcome TEXT NOT NULL,                    -- understood, ai_corrected, ai_took_over, not_understood, ambiguous, silent
    state_after TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS turns_at ON turns(at);
"""

CHAT_FIELDS = "id, channel, external_id, title, username, mode, needs_admin, admin_reason, unread, last_text, last_at, context"
MIGRATIONS = ["ALTER TABLE chats ADD COLUMN context TEXT",   # listing and booking details (JSON), e.g. from Avito
              # a file from the guest that is not a picture: /media/<file> ('' = could not be downloaded) and its name
              "ALTER TABLE messages ADD COLUMN file TEXT NOT NULL DEFAULT ''",
              "ALTER TABLE messages ADD COLUMN file_name TEXT NOT NULL DEFAULT ''"]


class Bus:
    """Fan-out of live events to every open browser tab."""

    def __init__(self):
        self._subs: list[queue.Queue] = []
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def publish(self, kind: str, data: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait((kind, data))
            except queue.Full:
                pass


class Store:
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript(SCHEMA)
            for sql in MIGRATIONS:
                try:
                    self.db.execute(sql)
                except sqlite3.OperationalError:
                    pass                      # already there
            self.db.commit()

    @staticmethod
    def _chat(row) -> dict | None:
        if not row:
            return None
        chat = dict(row)
        chat["context"] = json.loads(chat["context"]) if chat.get("context") else None
        return chat

    # ---------- small key/value settings kept with the data ----------
    def meta(self, key: str, default: str | None = None) -> str | None:
        with self.lock:
            row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, value))
            self.db.commit()

    def set_context(self, chat_id: int, context: dict | None) -> None:
        with self.lock:
            self.db.execute("UPDATE chats SET context=? WHERE id=?",
                            (json.dumps(context, ensure_ascii=False) if context else None, chat_id))
            self.db.commit()

    # ---------- chats ----------
    def chat_by_external(self, channel: str, external_id: str) -> dict | None:
        with self.lock:
            row = self.db.execute(f"SELECT {CHAT_FIELDS} FROM chats WHERE channel=? AND external_id=?",
                                  (channel, external_id)).fetchone()
        return self._chat(row)

    def upsert_chat(self, channel: str, external_id: str, title: str = "", username: str = "") -> dict:
        with self.lock:
            self.db.execute("INSERT OR IGNORE INTO chats(channel, external_id, title, username) VALUES (?,?,?,?)",
                            (channel, external_id, title or external_id, username or ""))
            if title:
                self.db.execute("UPDATE chats SET title=? WHERE channel=? AND external_id=?", (title, channel, external_id))
            if username:
                self.db.execute("UPDATE chats SET username=? WHERE channel=? AND external_id=?", (username, channel, external_id))
            self.db.commit()
        return self.chat_by_external(channel, external_id)

    def chat(self, chat_id: int) -> dict | None:
        with self.lock:
            row = self.db.execute(f"SELECT {CHAT_FIELDS} FROM chats WHERE id=?", (chat_id,)).fetchone()
        return self._chat(row)

    def chats(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute(f"SELECT {CHAT_FIELDS} FROM chats ORDER BY last_at DESC, id DESC").fetchall()
        return [self._chat(r) for r in rows]

    def update_chat(self, chat_id: int, **fields) -> dict:
        if fields:
            cols = ", ".join(f"{k}=?" for k in fields)
            with self.lock:
                self.db.execute(f"UPDATE chats SET {cols} WHERE id=?", (*fields.values(), chat_id))
                self.db.commit()
        return self.chat(chat_id)

    def session(self, chat_id: int) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT session FROM chats WHERE id=?", (chat_id,)).fetchone()
        return json.loads(row["session"]) if row and row["session"] else None

    def save_session(self, chat_id: int, session: dict | None) -> None:
        with self.lock:
            self.db.execute("UPDATE chats SET session=? WHERE id=?",
                            (json.dumps(session, ensure_ascii=False) if session else None, chat_id))
            self.db.commit()

    # ---------- messages ----------
    def add_message(self, chat_id: int, sender: str, text: str = "", image: str = "", status: str = "sent",
                    error: str = "", file: str = "", file_name: str = "") -> dict:
        now = time.time()
        with self.lock:
            cur = self.db.execute("INSERT INTO messages(chat_id, sender, text, image, at, status, error, file, file_name) "
                                  "VALUES (?,?,?,?,?,?,?,?,?)",
                                  (chat_id, sender, text, image, now, status, error, file, file_name))
            preview = text or ("Photo" if image else file_name)
            if sender != "note":
                extra = ", unread=unread+1" if sender == "client" else ""
                self.db.execute(f"UPDATE chats SET last_text=?, last_at=?{extra} WHERE id=?", (preview[:200], now, chat_id))
            self.db.commit()
            row = self.db.execute("SELECT * FROM messages WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def set_message_status(self, message_id: int, status: str, error: str = "") -> dict:
        with self.lock:
            self.db.execute("UPDATE messages SET status=?, error=? WHERE id=?", (status, error, message_id))
            self.db.commit()
            return dict(self.db.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone())

    def messages(self, chat_id: int, limit: int = 500) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM (SELECT * FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT ?) ORDER BY id",
                                   (chat_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def pending_client(self, chat_id: int, after_id: int | None = None) -> list[dict]:
        """Guest messages newer than after_id. Without after_id: the guest messages after the last reply
        (bot, AI or manager), so chats from before the manual mode are counted sensibly."""
        with self.lock:
            if after_id is None:
                row = self.db.execute("SELECT MAX(id) AS m FROM messages WHERE chat_id=? AND sender IN ('bot','ai','manager')",
                                      (chat_id,)).fetchone()
                after_id = row["m"] or 0
            rows = self.db.execute("SELECT * FROM messages WHERE chat_id=? AND sender='client' AND id>? ORDER BY id",
                                   (chat_id, after_id)).fetchall()
        return [dict(r) for r in rows]

    # ---------- what the bot did with each guest message ----------
    def add_turn(self, chat_id: int, message_id: int | None, text: str, image: bool, state: str, facts: dict,
                 data: dict, rule: str, event: str, ai_event: str, outcome: str, state_after: str) -> None:
        with self.lock:
            self.db.execute("INSERT INTO turns(chat_id, message_id, at, text, image, state, facts, data, rule, event, "
                            "ai_event, outcome, state_after) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (chat_id, message_id, time.time(), text or "", 1 if image else 0, state or "",
                             json.dumps(facts or {}, ensure_ascii=False), json.dumps(data or {}, ensure_ascii=False, default=str),
                             rule or "", event or "", ai_event or "", outcome, state_after or ""))
            self.db.commit()

    def turns(self, since: float = 0) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM turns WHERE at>=? ORDER BY id", (since,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["facts"], d["data"] = json.loads(d["facts"] or "{}"), json.loads(d["data"] or "{}")
            out.append(d)
        return out

    def all_messages(self, since: float = 0) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM messages WHERE at>=? ORDER BY chat_id, id", (since,)).fetchall()
        return [dict(r) for r in rows]

    # ---------- notifications ----------
    def add_notification(self, chat_id: int | None, kind: str, text: str) -> dict:
        with self.lock:
            cur = self.db.execute("INSERT INTO notifications(chat_id, kind, text, at) VALUES (?,?,?,?)",
                                  (chat_id, kind, text, time.time()))
            self.db.commit()
            row = self.db.execute("SELECT * FROM notifications WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def notifications(self, limit: int = 100) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def mark_notifications_read(self, chat_id: int | None = None) -> None:
        with self.lock:
            if chat_id is None:
                self.db.execute("UPDATE notifications SET read=1")
            else:
                self.db.execute("UPDATE notifications SET read=1 WHERE chat_id=?", (chat_id,))
            self.db.commit()
