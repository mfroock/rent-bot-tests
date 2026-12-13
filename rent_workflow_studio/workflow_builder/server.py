"""HTTP service: the blueprint editor (static files) plus a small JSON API.

GET  /                     editor page
GET  /ui/<file>            editor scripts
GET  /health
GET  /templates            built-in ready-made schemes (read-only)
GET  /templates/<name>     {"scheme": ...}
GET  /schemes              list saved scheme files
GET  /schemes/<name>       {"scheme": ...}
PUT  /schemes/<name>       body {"scheme": ..., "allow_invalid": false}
POST /validate             body {"scheme": ...}
POST /generate             body {"prompt": "...", "save_as": "optional"}
POST /modify               body {"scheme": ..., "instruction": "..."}
POST /scenarios            body {"scheme": ...}   walk through every scenario, report what is broken
POST /chattest             body {"scheme": ..., "rounds"?: 1-10, "typos"?: bool, "seed"?: int}
                           real-sounding guests chat with the bot (guest_phrases.json); failures per phase and the chats
POST /chat                 body {"scheme": ..., "session"?, "message"?, "image"?, "event"?, "ai"?}   one chat turn
GET  /notes                 {"notes": [...]}   the owner's notes about the bot's answers (answer_notes.py)
POST /notes                 {"answer", "better"?, "comment"?, ...} adds one; with "id" it changes that note's texts
POST /notes/delete          {"id"}
POST /answers/export        {"scheme"} -> {"text"}   the bot's texts as a file to edit by hand (answers_file.py)
POST /answers/import        {"scheme", "text"} -> {"scheme", "changed", "problems"}   nothing is saved
POST /ai/restart           unload the models, restart Ollama, load OLLAMA_MODEL and VISION_MODEL again

There is no authentication. Run it on localhost or a trusted network.
"""
from __future__ import annotations

import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import answer_notes, answers_file, chat
from .generator import Completer, GenerationError, generate, modify
from .langgraph_adapter import build_graph, langgraph_available, send
from .llm import LLMConfig, LLMError
from .runtime import WorkflowError
from .schema import validate
from .store import SchemeError, save_scheme

MAX_BODY_BYTES = 12_000_000
UI_DIR = Path(__file__).parent / "ui"
TEMPLATES_DIR = Path(__file__).parent / "templates"
UI_FILES = {"index.html": "text/html; charset=utf-8", "app.js": "text/javascript; charset=utf-8",
            "model.js": "text/javascript; charset=utf-8", "chat.js": "text/javascript; charset=utf-8",
            "notes.js": "text/javascript; charset=utf-8"}
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def safe_filename(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_-]", "_", Path(str(name)).stem)[:64].strip("_") or "scheme"
    return stem + ".json"


def _title(path: Path) -> str:
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("name") or path.stem
    except (json.JSONDecodeError, UnicodeDecodeError):
        return path.stem


def ai_unreachable_text(exc: Exception) -> str:
    """A plain message for "Connection refused" and friends: what is wrong and how to fix it."""
    cfg = LLMConfig.from_env()
    return (f"The AI (Qwen) is not reachable at {cfg.base_url} ({exc}). The bot answered alone. "
            "Start Ollama on the computer this program runs on, or connect the Ollama of your PC "
            "(ssh -R 11434:127.0.0.1:11434 ...), or set OLLAMA_BASE_URL. Model: " + cfg.model)


def chat_turn(body: dict, client: Completer, vision_client: Completer | None, use_langgraph: bool) -> tuple[int, dict]:
    """One emulator turn. Without message and event it only starts (or shows) a session."""
    scheme = body.get("scheme")
    res = validate(scheme)
    if not res.ok:
        return 422, {"error": "fix the scheme errors before chatting", "errors": res.errors}
    session, message, image, event = body.get("session"), body.get("message"), body.get("image"), body.get("event")
    for key, val in (("message", message), ("image", image), ("event", event)):
        if val is not None and not isinstance(val, str):
            return 400, {"error": f"'{key}' must be a string"}
    if session is not None and not isinstance(session, dict):
        return 400, {"error": "'session' must be an object"}
    if image and not image.startswith("data:image/"):
        return 400, {"error": "'image' must be a data:image/... URL"}
    engine = "langgraph" if use_langgraph else "builtin"
    ai = chat.ai_mode(body.get("ai"))
    try:
        if not (message and message.strip()) and not image and not event:
            turn = chat.prepare_turn(scheme, session, None, None, None, data=body.get("data") if isinstance(body.get("data"), dict) else None)
            out = {"session": turn["session"], "reply": None, "messages": [], "trace": {}}
        elif use_langgraph:
            out = send(build_graph(scheme, client, vision_client), message=message, image=image, event=event, ai=ai,
                       session=session or chat.new_session(scheme))
        else:
            out = chat.run_turn(scheme, session, message=message, image=image, event=event, ai=ai,
                                client=client, vision_client=vision_client)
    except LLMError as exc:
        # Qwen is not reachable: the bot answers alone, and the page says why the AI did not help
        try:
            out = chat.run_turn(scheme, session, message=message, image=image, event=event, ai=None)
        except WorkflowError as exc2:
            return 400, {"error": str(exc2)}
        out["ai_error"] = ai_unreachable_text(exc)
    except WorkflowError as exc:
        return 400, {"error": str(exc)}
    try:
        out["position"] = chat.describe_position(scheme, out["session"])
    except WorkflowError as exc:
        return 400, {"error": str(exc)}
    out["engine"] = engine
    return 200, out


def restart_models(client: Completer, vision_client: Completer | None) -> tuple[int, dict]:
    """Restart Ollama and reload the models of the text and vision clients."""
    from .ai_restart import restart_ai
    configs = [c.config for c in (client, vision_client) if isinstance(getattr(c, "config", None), LLMConfig)]
    if not configs:
        return 400, {"error": "the assistant is not an Ollama client; nothing to restart"}
    result = restart_ai(configs[0].base_url, [c.model for c in configs])
    return (200 if result["ok"] else 502), result


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def foreign_host(headers, bound_host: str) -> bool:
    """True when a server that listens only on this computer gets a request for another host name: a website that
    points its own name at 127.0.0.1 (DNS rebinding) would otherwise read and change everything here.
    Extra names (a tunnel, a reverse proxy) go in the WORKFLOW_ALLOWED_HOSTS environment variable, comma separated."""
    if bound_host not in LOOPBACK:
        return False                                    # opened to the network on purpose (--host 0.0.0.0)
    host = (headers.get("Host") or "").strip().lower()
    name = host[1:host.index("]")] if host.startswith("[") and "]" in host else host.rsplit(":", 1)[0]
    extra = {h.strip().lower() for h in os.environ.get("WORKFLOW_ALLOWED_HOSTS", "").split(",") if h.strip()}
    return name not in LOOPBACK | extra


def cross_site(headers) -> bool:
    """True for a request a browser sent from another website (CSRF): a page the operator has open elsewhere must
    not be able to send messages, change settings or restart things here. Requests without an Origin header (curl,
    webhooks from n8n, Meta, Telegram) are not from a browser page and are allowed."""
    if (headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
        return True
    origin = headers.get("Origin")
    if origin is None:
        return False
    return urlparse(origin).netloc.lower() != (headers.get("Host") or "").lower()


def make_handler(client: Completer, out_dir: Path, max_repairs: int, vision_client: Completer | None = None,
                 use_langgraph: bool | None = None):
    out_dir = Path(out_dir)
    notes_file = out_dir / "notes" / "answer_notes.json"
    if use_langgraph is None:
        use_langgraph = langgraph_available()

    class Handler(BaseHTTPRequestHandler):
        def _raw(self, status: int, data: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _send(self, status: int, payload: dict) -> None:
            self._raw(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                      "application/json; charset=utf-8")

        def _body(self) -> dict | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY_BYTES:
                self._send(413, {"error": "request body too large or missing Content-Length"})
                return None
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send(400, {"error": "request body must be a JSON object"})
                return None
            if not isinstance(body, dict):
                self._send(400, {"error": "request body must be a JSON object"})
                return None
            return body

        def _scheme_path(self, name: str) -> Path | None:
            if not NAME_RE.match(name):
                self._send(400, {"error": "name may contain only letters, digits, - and _ (max 64)"})
                return None
            return out_dir / (name + ".json")

        def do_GET(self) -> None:  # noqa: N802
            if foreign_host(self.headers, self.server.server_address[0]):
                return self._send(421, {"error": "unknown host name; open this app at 127.0.0.1 or localhost"})
            path = self.path.split("?", 1)[0]
            if path == "/health":
                return self._send(200, {"status": "ok", "chat_engine": "langgraph" if use_langgraph else "builtin",
                                        "schemes": str(Path(out_dir).resolve())})    # which folder this editor serves
            if path in ("/", "/index.html"):
                path = "/ui/index.html"
            if path.startswith("/ui/") and path[4:] in UI_FILES:
                f = UI_DIR / path[4:]
                return self._raw(200, f.read_bytes(), UI_FILES[path[4:]])
            if path == "/notes":
                try:
                    return self._send(200, {"notes": answer_notes.load(notes_file)})
                except (answer_notes.NoteError, OSError) as exc:
                    return self._send(500, {"error": str(exc)})
            if path == "/templates":
                items = [{"name": p.stem, "title": _title(p)} for p in sorted(TEMPLATES_DIR.glob("*.json"))]
                return self._send(200, {"templates": items})
            if path.startswith("/templates/"):
                name = path[len("/templates/"):]
                f = TEMPLATES_DIR / (name + ".json")
                if not NAME_RE.match(name) or not f.is_file():
                    return self._send(404, {"error": "template not found"})
                return self._send(200, {"scheme": json.loads(f.read_text(encoding="utf-8"))})
            if path == "/schemes":
                items = []
                if out_dir.is_dir():
                    items = [{"name": p.stem} for p in sorted(out_dir.glob("*.json")) if NAME_RE.match(p.stem)]
                return self._send(200, {"schemes": items})
            if path.startswith("/schemes/"):
                target = self._scheme_path(path[len("/schemes/"):])
                if target is None:
                    return
                if not target.is_file():
                    return self._send(404, {"error": "scheme not found"})
                try:
                    return self._send(200, {"scheme": json.loads(target.read_text(encoding="utf-8"))})
                except (json.JSONDecodeError, UnicodeDecodeError):
                    return self._send(422, {"error": "file is not valid JSON"})
            self._send(404, {"error": "not found"})

        def do_PUT(self) -> None:  # noqa: N802
            if foreign_host(self.headers, self.server.server_address[0]):
                return self._send(421, {"error": "unknown host name; open this app at 127.0.0.1 or localhost"})
            if cross_site(self.headers):
                return self._send(403, {"error": "request from another website refused"})
            if not self.path.startswith("/schemes/"):
                return self._send(404, {"error": "not found"})
            target = self._scheme_path(self.path[len("/schemes/"):])
            if target is None:
                return
            body = self._body()
            if body is None:
                return
            try:
                save_scheme(body.get("scheme"), target, allow_invalid=bool(body.get("allow_invalid")))
            except SchemeError as exc:
                return self._send(422, {"error": str(exc)})
            except OSError as exc:                      # e.g. Windows: the file is open in another program
                return self._send(500, {"error": f"could not write the scheme: {exc}"})
            self._send(200, {"saved": target.stem})

        def do_POST(self) -> None:  # noqa: N802
            if foreign_host(self.headers, self.server.server_address[0]):
                return self._send(421, {"error": "unknown host name; open this app at 127.0.0.1 or localhost"})
            if cross_site(self.headers):
                return self._send(403, {"error": "request from another website refused"})
            if self.path not in ("/generate", "/modify", "/validate", "/chat", "/scenarios", "/chattest", "/ai/restart",
                                 "/notes", "/notes/delete", "/answers/export", "/answers/import"):
                return self._send(404, {"error": "not found"})
            if self.path == "/ai/restart":
                return self._send(*restart_models(client, vision_client))
            body = self._body()
            if body is None:
                return
            if self.path in ("/notes", "/notes/delete"):
                try:
                    if self.path == "/notes":
                        return self._send(200, {"note": answer_notes.save(notes_file, body)})
                    answer_notes.delete(notes_file, body.get("id"))
                    return self._send(200, {"deleted": True})
                except answer_notes.NoteError as exc:
                    return self._send(400, {"error": str(exc)})
                except OSError as exc:
                    return self._send(500, {"error": f"could not write the notes: {exc}"})
            if self.path in ("/answers/export", "/answers/import"):
                scheme, text = body.get("scheme"), body.get("text")
                if not isinstance(scheme, dict) or not validate(scheme).ok:
                    return self._send(422, {"error": "fix the scheme errors first"})
                if self.path == "/answers/export":
                    return self._send(200, {"text": answers_file.export(scheme)})
                if not isinstance(text, str):
                    return self._send(400, {"error": "'text' must be the text of the answers file"})
                try:
                    scheme, report = answers_file.apply(scheme, text)
                except ValueError as exc:
                    return self._send(400, {"error": str(exc)})
                return self._send(200, {"scheme": scheme, **report})
            if self.path == "/validate":
                res = validate(body.get("scheme"))
                return self._send(200, {"ok": res.ok, "errors": res.errors, "warnings": res.warnings})
            if self.path == "/scenarios":
                from .scenarios import format_report, run as run_scenarios
                report = run_scenarios(body.get("scheme"))
                report["report_text"] = format_report(report)
                report.pop("chats", None)             # the text has them; keep the answer small
                return self._send(200, report)
            if self.path == "/chattest":
                return self._send(*chat_test(body))
            if self.path == "/chat":
                try:
                    return self._send(*chat_turn(body, client, vision_client, use_langgraph))
                except LLMError as exc:
                    return self._send(502, {"error": str(exc)})
            try:
                if self.path == "/generate":
                    prompt = body.get("prompt")
                    if not isinstance(prompt, str) or not prompt.strip():
                        return self._send(400, {"error": "'prompt' must be a non-empty string"})
                    result = generate(prompt, client, max_repairs=max_repairs)
                else:
                    instruction, scheme = body.get("instruction"), body.get("scheme")
                    if not isinstance(instruction, str) or not instruction.strip():
                        return self._send(400, {"error": "'instruction' must be a non-empty string"})
                    if not isinstance(scheme, dict):
                        return self._send(400, {"error": "'scheme' must be an object"})
                    result = modify(scheme, instruction, client, max_repairs=max_repairs)
            except GenerationError as exc:
                return self._send(422, {"error": str(exc), "errors": exc.errors})
            except LLMError as exc:
                return self._send(502, {"error": ai_unreachable_text(exc).replace(" The bot answered alone.", "")})
            payload = {"scheme": result.scheme, "warnings": result.warnings, "attempts": result.attempts}
            if self.path == "/generate" and body.get("save_as"):
                saved = save_scheme(result.scheme, out_dir / safe_filename(body["save_as"]))
                payload["saved_to"] = str(saved)
            self._send(200, payload)

        def log_message(self, fmt: str, *args) -> None:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    return Handler


def chat_test(body: dict) -> tuple[int, dict]:
    """The chat tester for the editor: bot only (no AI), the guest messages from guest_phrases.json."""
    from . import chat_tester
    scheme = body.get("scheme")
    if not isinstance(scheme, dict):
        return 400, {"error": "'scheme' must be an object"}
    try:
        rounds = min(10, max(1, int(body.get("rounds") or 3)))
        seed = int(body.get("seed") or 1)
    except (TypeError, ValueError):
        return 400, {"error": "'rounds' and 'seed' must be numbers"}
    try:
        report = chat_tester.run(scheme, rounds=rounds, seed=seed, typos=bool(body.get("typos")))
    except ValueError as exc:                      # the scheme is not valid
        return 422, {"error": str(exc)}
    return 200, chat_tester.to_json(report)


def serve(host: str, port: int, out_dir: Path, client: Completer, max_repairs: int,
          vision_client: Completer | None = None, use_langgraph: bool | None = None) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(client, out_dir, max_repairs, vision_client, use_langgraph))
