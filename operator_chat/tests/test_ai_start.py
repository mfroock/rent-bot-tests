"""start.py starts the local AI (Ollama). A fake Ollama is used: nothing is installed or downloaded.
Run from the operator_chat folder:  python -m unittest tests.test_ai_start"""
import importlib.util
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("start_ai_test", ROOT / "start.py")
start = importlib.util.module_from_spec(spec)
spec.loader.exec_module(start)

from workflow_builder import ai_restart  # noqa: E402 - start.py put the studio folder on sys.path


class FakeOllama(BaseHTTPRequestHandler):
    def _send(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._send({"models": [{"name": "qwen:1b"}, {"name": "tiny:latest"}]} if self.path == "/api/tags" else {})

    def do_POST(self):
        self.server.loaded.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["model"])
        self._send({})

    def log_message(self, *args):
        pass


class EnsureAI(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        self.srv.loaded = []
        self.addCleanup(self.srv.server_close)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        self.said = []

    def serve(self):
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)

    def test_running_loads_the_text_model_only(self):
        self.serve()
        ok = ai_restart.ensure_ai(self.url, ["qwen:1b", "tiny"], self.said.append, starter=lambda: self.fail("already runs"))
        self.assertTrue(ok)
        self.assertEqual(self.srv.loaded, ["qwen:1b"])

    def test_starts_it_when_off(self):
        with mock.patch.object(ai_restart, "_alive", side_effect=[False, True]):
            def starter():
                self.serve()
                return "started"
            self.assertTrue(ai_restart.ensure_ai(self.url, ["qwen:1b"], self.said.append, starter=starter))
        self.assertIn("started", self.said)

    def test_missing_model_is_reported_not_downloaded(self):
        self.serve()
        self.assertFalse(ai_restart.ensure_ai(self.url, ["big:27b"], self.said.append))
        self.assertIn("ollama pull big:27b", " ".join(self.said))
        self.assertEqual(self.srv.loaded, [])

    def test_not_installed(self):
        def starter():
            raise RuntimeError("Ollama is not installed")
        with mock.patch.object(ai_restart, "_alive", return_value=False):
            self.assertFalse(ai_restart.ensure_ai(self.url, ["qwen:1b"], self.said.append, starter=starter))
        self.assertIn("not installed", " ".join(self.said))

    def test_another_computer_is_never_started_here(self):
        with mock.patch.object(ai_restart, "_alive", return_value=False):
            self.assertFalse(ai_restart.ensure_ai("http://10.0.0.5:11434/v1", ["qwen:1b"], self.said.append,
                                                  starter=lambda: self.fail("remote")))


class Settings(unittest.TestCase):
    def test_only_ai_lines_and_environment_wins(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text("OLLAMA_MODEL=qwen:1b  # mine\nVISION_MODEL=from-file\nAVITO_CLIENT_ID=x\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"VISION_MODEL": "from-env"}, clear=True):
                start.load_ai_settings(env)
                self.assertEqual(dict(os.environ), {"OLLAMA_MODEL": "qwen:1b", "VISION_MODEL": "from-env"})


if __name__ == "__main__":
    unittest.main()
