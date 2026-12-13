"""Messenger connectors. Each one turns incoming messages into Engine.incoming(...) and sends replies back.

telegram   a Telegram bot (token from @BotFather), read by long polling: no public address needed
whatsapp   WhatsApp Cloud API (Meta): webhook /webhook/whatsapp, needs a public https address (for example a tunnel)
others     Avito, Booking, Airbnb, Instagram, VK, website...: your integration (n8n, Make, a script) posts to
           /webhook/<channel>; replies go to webhook.outbound_url
test       messages typed in the page's "Test message" window; replies are only shown here
"""
from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.request

from .photos import MAX_FILE

CHANNELS = {
    "telegram": "Telegram", "whatsapp": "WhatsApp", "avito": "Avito", "booking": "Booking.com", "airbnb": "Airbnb",
    "instagram": "Instagram", "vk": "VK", "ostrovok": "Ostrovok", "sutochno": "Sutochno", "website": "Website",
}


class SendError(Exception):
    pass


def _json_request(url: str, body: dict | None = None, headers: dict | None = None, timeout: float = 30) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    try:
        req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                     headers={"Content-Type": "application/json", **(headers or {})})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise SendError(f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:     # ValueError: an address without http(s)://
        raise SendError(str(exc)) from exc
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {}


def _download(url: str, headers: dict | None = None) -> bytes:
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


PICTURES = ("image/jpeg", "image/png", "image/webp", "image/gif")
TELEGRAM_FILES = {"document": "", "video": ".mp4", "voice": ".ogg", "audio": ".mp3", "video_note": ".mp4"}
WHATSAPP_FILES = {"document": "", "video": ".mp4", "audio": ".ogg"}


def data_url(raw: bytes, mime: str = "image/jpeg") -> str:
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


def send(cfg: dict, channel: str, external_id: str, text: str) -> None:
    """Deliver a text to the guest. Raises SendError when it fails."""
    if channel == "test":
        return
    if channel == "telegram":
        token = cfg["telegram"]["token"]
        if not token:
            raise SendError("Telegram bot token is not set (Settings)")
        res = _json_request(f"https://api.telegram.org/bot{token}/sendMessage", {"chat_id": external_id, "text": text})
        if res and not res.get("ok", True):
            raise SendError(str(res.get("description") or res))
        return
    if channel == "whatsapp":
        wa = cfg["whatsapp"]
        if not (wa["token"] and wa["phone_number_id"]):
            raise SendError("WhatsApp token and phone number id are not set (Settings)")
        _json_request(f"https://graph.facebook.com/v20.0/{wa['phone_number_id']}/messages",
                      {"messaging_product": "whatsapp", "to": external_id, "type": "text", "text": {"body": text}},
                      headers={"Authorization": f"Bearer {wa['token']}"})
        return
    url = cfg["webhook"]["outbound_url"]
    if not url:
        raise SendError(f"no outbound webhook address for {CHANNELS.get(channel, channel)} (Settings)")
    headers = {"X-Inbox-Secret": cfg["webhook"]["secret"]} if cfg["webhook"]["secret"] else {}
    _json_request(url, {"channel": channel, "chat_id": external_id, "text": text}, headers=headers)


# ---------- Telegram (long polling) ----------
class TelegramPoller(threading.Thread):
    def __init__(self, config, engine):
        super().__init__(daemon=True, name="telegram-poller")
        self.config, self.engine = config, engine
        self.offset = 0
        self.token = ""
        self.status = "off"
        self.stopped = threading.Event()

    def run(self) -> None:
        while not self.stopped.is_set():
            tg = self.config.get()["telegram"]
            if not (tg["enabled"] and tg["token"]):
                self.status = "off"
                self.stopped.wait(2)
                continue
            if tg["token"] != self.token:
                self.token, self.offset = tg["token"], 0
            try:
                res = _json_request(f"https://api.telegram.org/bot{self.token}/getUpdates",
                                    {"timeout": 25, "offset": self.offset, "allowed_updates": ["message"]}, timeout=35)
                self.status = "connected"
                for upd in res.get("result", []):
                    self.offset = max(self.offset, upd["update_id"] + 1)
                    self._handle(upd.get("message") or {})
            except SendError as exc:
                self.status = f"error: {exc}"[:200]
                self.stopped.wait(5)
            except Exception as exc:  # keep polling whatever one bad update does
                self.status = f"error: {exc}"[:200]
                self.stopped.wait(2)

    def _handle(self, msg: dict) -> None:
        chat = msg.get("chat") or {}
        if not chat or chat.get("type") != "private":
            return
        user = msg.get("from") or {}
        title = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or str(chat["id"])
        text = msg.get("text") or msg.get("caption") or ""
        image = file = None
        if msg.get("photo"):
            try:
                file_id = msg["photo"][-1]["file_id"]
                info = _json_request(f"https://api.telegram.org/bot{self.token}/getFile", {"file_id": file_id})
                path = info["result"]["file_path"]
                image = data_url(_download(f"https://api.telegram.org/file/bot{self.token}/{path}"))
            except (SendError, KeyError, OSError, urllib.error.URLError):
                text = (text + " [photo could not be downloaded]").strip()
                file = {"name": "photo", "data": None}
        kind = next((k for k in TELEGRAM_FILES if msg.get(k)), None)
        if kind and not image:
            info = msg[kind]
            file = {"name": info.get("file_name") or kind + TELEGRAM_FILES[kind], "data": None}
            try:
                if (info.get("file_size") or 0) > MAX_FILE:
                    raise SendError("too big")
                got = _json_request(f"https://api.telegram.org/bot{self.token}/getFile", {"file_id": info["file_id"]})
                file["data"] = _download(f"https://api.telegram.org/file/bot{self.token}/{got['result']['file_path']}")
            except (SendError, KeyError, OSError, urllib.error.URLError):
                pass                                     # the Review window says that it could not be downloaded
            if file["data"] and info.get("mime_type") in PICTURES:      # a photo sent "as a file"
                image, file = data_url(file["data"], info["mime_type"]), None
        if not text and not image and not file:
            text = "[unsupported message: sticker, contact or place]"
        self.engine.incoming("telegram", str(chat["id"]), title, text, image, username=user.get("username") or "", file=file)


# ---------- WhatsApp Cloud API (webhook) ----------
def whatsapp_verify(cfg: dict, query: dict) -> str | None:
    """GET /webhook/whatsapp: returns the challenge when the verify token matches."""
    token = cfg["whatsapp"]["verify_token"]
    if token and query.get("hub.mode") == "subscribe" and query.get("hub.verify_token") == token:
        return query.get("hub.challenge", "")
    return None


def whatsapp_incoming(cfg: dict, body: dict, engine) -> int:
    """POST /webhook/whatsapp: pass every text or image message to the engine. Returns how many."""
    count = 0
    wa_token = cfg["whatsapp"]["token"]
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value") or {}
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name", "") for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                sender = m.get("from")
                if not sender:
                    continue
                text, image, file = "", None, None
                if m.get("type") == "text":
                    text = (m.get("text") or {}).get("body", "")
                elif m.get("type") == "image":
                    text = (m.get("image") or {}).get("caption", "")
                    try:
                        meta = _json_request(f"https://graph.facebook.com/v20.0/{m['image']['id']}",
                                             headers={"Authorization": f"Bearer {wa_token}"})
                        raw = _download(meta["url"], headers={"Authorization": f"Bearer {wa_token}"})
                        image = data_url(raw, meta.get("mime_type") or "image/jpeg")
                    except (SendError, KeyError, OSError, urllib.error.URLError):
                        text = (text + " [photo could not be downloaded]").strip()
                        file = {"name": "photo", "data": None}
                elif m.get("type") in WHATSAPP_FILES:
                    info = m.get(m["type"]) or {}
                    mime = str(info.get("mime_type") or "").split(";")[0]
                    text = info.get("caption", "")
                    file = {"name": info.get("filename") or m["type"] + WHATSAPP_FILES[m["type"]], "data": None}
                    try:
                        meta = _json_request(f"https://graph.facebook.com/v20.0/{info['id']}",
                                             headers={"Authorization": f"Bearer {wa_token}"})
                        if (meta.get("file_size") or 0) > MAX_FILE:
                            raise SendError("too big")
                        file["data"] = _download(meta["url"], headers={"Authorization": f"Bearer {wa_token}"})
                    except (SendError, KeyError, OSError, urllib.error.URLError):
                        pass
                    if file["data"] and mime in PICTURES:
                        image, file = data_url(file["data"], mime), None
                else:
                    text = f"[unsupported message: {m.get('type')}]"
                engine.incoming("whatsapp", sender, names.get(sender) or sender, text, image, username="+" + sender, file=file)
                count += 1
    return count
