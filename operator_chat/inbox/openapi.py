"""OpenAPI 3 description of the inbox's HTTP API: GET /api/openapi.json, shown in the "API" tab (Swagger UI).
Keep ROUTES in step with server.py (tests/test_assistant.py checks every route here is answered by the server)."""
from __future__ import annotations

from .apartments import BEFORE_FIELDS, AFTER_FIELDS

OWNER = [{"OwnerPassword": []}]
ID = {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}, "description": "chat id"}
APT_ID = {"name": "apt_id", "in": "path", "required": True, "schema": {"type": "string"}, "description": "apartment id"}

# (method, path, tag, summary, description, request body example or None, needs owner password, path params)
ROUTES = [
    ("get", "/api/status", "App", "Status: Telegram, Avito, AI mode, scheme, model", "", None, False, []),
    ("get", "/api/settings", "App", "Read the settings (secrets masked)", "", None, False, []),
    ("put", "/api/settings", "App", "Change settings", "Only the given keys change. Changing owner.password needs the old one.",
     {"ai_mode": "auto"}, False, []),
    ("get", "/api/keys", "App", "Avito keys and RealtyCalendar login: saved or not", "Values are never sent, only a hint.",
     None, False, []),
    ("put", "/api/keys", "App", "Save Avito keys / RealtyCalendar login to the .env files",
     "A key left out stays; empty = removed. Press reload afterwards.",
     {"avito": {"AVITO_CLIENT_ID": "...", "AVITO_CLIENT_SECRET": "..."}, "realty": {"RC_LOGIN": "...", "RC_PASSWORD": "..."}},
     True, []),
    ("post", "/api/keys/reload", "App", "Use the new keys now", "avito: new Avito client in the app; realty: restart rc_debt.",
     {"what": "avito"}, True, []),
    ("get", "/api/schemes", "App", "Schemes of the blueprint editor", "", None, False, []),
    ("get", "/api/events", "App", "Live updates (Server-Sent Events)", "Events: message, chat, typing, notification.", None, False, []),
    ("get", "/api/openapi.json", "App", "This API description", "", None, False, []),

    ("get", "/api/chats", "Chats", "All chats, newest first", "", None, False, []),
    ("get", "/api/chats/{id}/messages", "Chats", "Messages of a chat", "", None, False, [ID]),
    ("post", "/api/chats/{id}/read", "Chats", "Mark the chat read", "", {}, False, [ID]),
    ("post", "/api/chats/{id}/mode", "Chats", "Take over / give back to the AI", "", {"mode": "manager"}, False, [ID]),
    ("post", "/api/chats/{id}/send", "Chats", "The manager writes to the guest", "Takes the chat over if needed.",
     {"text": "Здравствуйте!"}, False, [ID]),
    ("post", "/api/chats/{id}/resolve", "Chats", "Clear 'needs manager'", "", {}, False, [ID]),
    ("post", "/api/chats/{id}/restart", "Chats", "Start the scenario again", "", {}, False, [ID]),
    ("post", "/api/chats/{id}/ai", "Chats", "AI reply now", "The AI answers the guest messages it has not seen yet.", {}, False, [ID]),
    ("post", "/api/chats/{id}/context", "Chats", "Reload the Avito listing and booking", "", {}, False, [ID]),
    ("get", "/api/chats/{id}/steps", "Chats", "The chat's phase and the steps the operator can take", "", None, False, [ID]),
    ("post", "/api/chats/{id}/event", "Chats", "Take one step of the scenario", "", {"event": "payment_confirmed"}, False, [ID]),
    ("post", "/api/chats/{id}/debt", "Chats", "RealtyCalendar debt of the chat's booking", "",
     {"address": "Ленина 17", "date": "2026-12-01"}, False, [ID]),
    ("post", "/api/chats/{id}/apartment", "Chats", "Set the chat's apartment", "null = found by the listing.",
     {"apartment_id": "a1b2c3d4e5f6"}, False, [ID]),
    ("get", "/api/chats/{id}/avito-raw", "Avito", "Ask Avito again, raw answers", "", None, False, [ID]),

    ("get", "/api/notifications", "Notifications", "All notifications", "", None, False, []),
    ("post", "/api/notifications/read", "Notifications", "Mark notifications read", "chat_id optional.", {"chat_id": 1}, False, []),

    ("post", "/api/test-message", "Testing", "Send a fake guest message", "Test chats never send anything out.",
     {"channel": "avito", "name": "Тест", "text": "Здравствуйте, я на месте", "restart": False}, False, []),
    ("get", "/api/test-options", "Testing", "What the Test message window can set", "", None, False, []),
    ("get", "/api/engineer", "Engineer", "Is engineer mode set up and unlocked", "Engineer mode hides the editor, "
     "the scheme choice and test chats from everyday users. Engineer-only calls answer 403 while it is locked.", None, False, []),
    ("post", "/api/engineer/unlock", "Engineer", "Unlock engineer mode in this browser", "Sets an HttpOnly cookie for 12 h. "
     "Scripts can send the header X-Engineer-Password instead.", {"password": "..."}, False, []),
    ("post", "/api/engineer/lock", "Engineer", "Lock engineer mode again", "", {}, False, []),

    ("get", "/api/avito/whoami", "Avito", "Check the Avito connection", "", None, False, []),
    ("get", "/api/avito/booking", "Avito", "Raw booking of an Avito chat (?chat=id or link)", "", None, False, []),
    ("get", "/api/avito/order", "Avito", "Order page data (?q=order link or number)", "", None, False, []),
    ("get", "/api/realty/status", "RealtyCalendar", "Is the RealtyCalendar service reachable", "", None, False, []),

    ("get", "/api/apartments", "Apartments", "All apartments and the general instructions", "", None, True, []),
    ("post", "/api/apartments", "Apartments", "Add an apartment", "",
     {"name": "Ленина 17, кв 5", "address": "ул. Ленина, 17", "aliases": ["Ленина 17"], "avito_item_ids": ["123456789"],
      "rules": "Не курить", "wifi": "Сеть Home, пароль 12345678", "active": True}, True, []),
    ("get", "/api/apartments/names", "Apartments", "Names only (for the chat's picker)", "", None, False, []),
    ("put", "/api/apartments/general", "Apartments", "Instructions for all apartments", "",
     {"general": "Заезд с 14:00", "general_after": "Код от сейфа пришлём в день заезда"}, True, []),
    ("put", "/api/apartments/{apt_id}", "Apartments", "Change an apartment", "Fields not given keep their value.",
     {"parking": "Бесплатная парковка во дворе"}, True, [APT_ID]),
    ("delete", "/api/apartments/{apt_id}", "Apartments", "Delete an apartment (by hand)",
     "The AI can never call this; its deletes wait for the owner's confirmation.", None, True, [APT_ID]),
    ("get", "/api/apartments/{apt_id}/preview", "Apartments", "The exact text the AI gets for this apartment", "", None, True, [APT_ID]),

    ("post", "/api/assistant/apartments", "Qwen assistant", "Change the apartments with a prompt",
     "Qwen plans, the app applies all or nothing and keeps a rollback copy. Deletes come back in 'pending' and "
     "wait for the owner.", {"prompt": "Во всех квартирах добавь в правила: тишина после 23:00"}, True, []),
    ("post", "/api/assistant/ops", "Qwen assistant", "Apply operations (used by the MCP server)",
     "ops: create / update / update_all / set_general / delete. Deletes become a pending request.",
     {"ops": [{"op": "update_all", "append": {"rules": "Тишина после 23:00"}}], "label": "quiet hours"}, True, []),
    ("get", "/api/assistant/pending", "Qwen assistant", "Deletes waiting for the owner's confirmation", "", None, True, []),
    ("post", "/api/assistant/pending/{pending_id}", "Qwen assistant", "Confirm or deny a pending delete", "",
     {"approve": False}, True, [{"name": "pending_id", "in": "path", "required": True, "schema": {"type": "string"}}]),
    ("get", "/api/assistant/history", "Qwen assistant", "Rollback points (newest first)", "", None, True, []),
    ("post", "/api/assistant/rollback", "Qwen assistant", "Put the apartments back as they were",
     "The state before the rollback is kept too, so it can be undone. If apartments added later would disappear, "
     "the answer is 409 with their names in 'removes'; send confirm_removes: true after the owner agreed.",
     {"snapshot": "20261128-153000-123456ab", "confirm_removes": False}, True, []),
    ("post", "/api/assistant/ask-api", "Qwen assistant", "Ask Qwen about this API",
     "Qwen answers whether a method exists, with curl and fetch examples.", {"question": "Как отправить сообщение гостю?"}, False, []),

    ("get", "/api/reviews", "Owner review", "Passport / receipt photos waiting for the owner",
     "Opened when a chat enters a review phase (Settings reviews.phases). Each has the guest's photos, newest first.",
     None, True, []),
    ("post", "/api/reviews/{review_id}", "Owner review", "Approve or decline a passport / receipt",
     "Approve takes the phase's pass step, Decline its fail step. 409 when the chat has left the phase.",
     {"approve": True, "note": "Фото чёткое"}, True,
     [{"name": "review_id", "in": "path", "required": True, "schema": {"type": "string"}}]),
    ("post", "/api/reviews/{review_id}/check", "Owner review", "Read the passport / receipt photo again",
     "Sends the newest photo of the review to its checker (passport 8002, receipt 8000). The result appears on the "
     "review (field check) a few seconds later. 409 when there is no photo or a check is running.", None, True,
     [{"name": "review_id", "in": "path", "required": True, "schema": {"type": "string"}}]),

    ("post", "/webhook/{channel}", "Webhooks", "A message from any other site", "Header X-Inbox-Secret if set.",
     {"chat_id": "42", "name": "Иван", "text": "Здравствуйте"}, False,
     [{"name": "channel", "in": "path", "required": True, "schema": {"type": "string"}}]),
    ("get", "/webhook/whatsapp", "Webhooks", "Meta's verification", "", None, False, []),
    ("post", "/webhook/whatsapp", "Webhooks", "WhatsApp Cloud API messages", "", {}, False, []),
]

APARTMENT = {"type": "object", "properties": {
    "id": {"type": "string", "readOnly": True},
    "name": {"type": "string"}, "address": {"type": "string"},
    "aliases": {"type": "array", "items": {"type": "string"}},
    "avito_item_ids": {"type": "array", "items": {"type": "string"}},
    **{f: {"type": "string", "description": "before the passport: may be told to any guest"} for f in BEFORE_FIELDS},
    **{f: {"type": "string", "description": "after the passport is accepted"} for f in AFTER_FIELDS},
    "private_notes": {"type": "string", "description": "never told to guests"},
    "active": {"type": "boolean"}}}


def spec() -> dict:
    paths: dict = {}
    for method, path, tag, summary, desc, body, owner, params in ROUTES:
        op = {"tags": [tag], "summary": summary, "responses": {"200": {"description": "OK"},
                                                               "400": {"description": "wrong request (error text)"}}}
        if desc:
            op["description"] = desc
        if params:
            op["parameters"] = params
        if body is not None:
            content = {"example": body, "schema": {"type": "object"}}
            if path in ("/api/apartments", "/api/apartments/{apt_id}") and method in ("post", "put"):
                content["schema"] = {"$ref": "#/components/schemas/Apartment"}
            op["requestBody"] = {"content": {"application/json": content}}
        if owner:
            op["security"] = OWNER
            op["responses"]["401"] = {"description": "owner password needed or wrong"}
        paths.setdefault(path, {})[method] = op
    return {"openapi": "3.0.3",
            "info": {"title": "Rent bot inbox API", "version": "5",
                     "description": "Everything the inbox app can do. Use **Try it out** to call a method. Methods with a "
                                    "lock need the owner password (button **Authorize**) when one is set."},
            "servers": [{"url": "/"}],
            "paths": paths,
            "components": {"schemas": {"Apartment": APARTMENT},
                           "securitySchemes": {"OwnerPassword": {"type": "apiKey", "in": "header", "name": "X-Owner-Password"}}}}
