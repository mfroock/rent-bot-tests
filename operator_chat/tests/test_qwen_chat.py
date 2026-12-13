"""qwen_chat.py (Qwen plays the guest) over real HTTP against a fake Ollama.
Run from the operator_chat folder:  python -m unittest tests.test_qwen_chat"""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import qwen_chat as qc  # noqa: E402

SCRIPT = ["<think>hm</think>Здравствуйте! Забронировал у вас квартиру", "Оплатил предоплату на Авито", "Приеду сегодня в 15:00",
          "Вот паспорт [ПАСПОРТ]", "Вот чек [ЧЕК]", "Скиньте код от двери", "Я на месте",
          "Спасибо, заселился [КОНЕЦ]"]


class FakeOllama(BaseHTTPRequestHandler):
    prompts, bot_answer = [], "Хорошо, спасибо."

    def do_POST(self):  # noqa: N802
        msgs = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"]
        type(self).prompts.append(msgs)
        if "Ты играешь роль гостя" in str(msgs[0]["content"]):
            n = sum(m["role"] == "assistant" for m in msgs)
            text = SCRIPT[min(n, len(SCRIPT) - 1)]
        else:
            text = self.bot_answer
        body = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class QwenChat(unittest.TestCase):
    def setUp(self):
        FakeOllama.prompts = []
        self.srv = HTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "all.txt"
        env = mock.patch.dict(os.environ, {"OLLAMA_BASE_URL": f"http://127.0.0.1:{self.srv.server_address[1]}",
                                           "OLLAMA_MODEL": "fake"})
        env.start()
        self.addCleanup(env.stop)
        import start
        ai = mock.patch.object(start, "start_ai", return_value=mock.Mock())
        ai.start()
        self.addCleanup(ai.stop)

    def run_it(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as screen:
            code = qc.main([*args, "-o", str(self.out)])
        return code, screen.getvalue()

    def test_all_chats_are_in_one_file_and_the_code_comes_only_on_arrival(self):
        code, screen = self.run_it("--chats", "2", "--guest", "Анна")
        self.assertEqual(code, 0, screen)
        text = self.out.read_text(encoding="utf-8-sig")
        self.assertEqual(text.count("ЧАТ "), 2)
        self.assertIn("не отправлялся ни разу", text)
        chat = text.split("ЧАТ 1 ")[1].split("ЧАТ 2 ")[0]
        self.assertNotIn("<think>", text)
        self.assertNotIn("[КОНЕЦ]", text)
        self.assertIn("Passport: approved", chat)
        self.assertIn("Receipt: approved", chat)
        self.assertIn(qc.CODE, chat)
        self.assertLess(chat.index("Гость (Qwen): Я на месте"), chat.index(qc.CODE))

    def test_the_guest_never_sees_the_code_before_the_bot_says_it(self):
        self.run_it("--guest", "Анна")
        guests = [p for p in FakeOllama.prompts if "Ты играешь роль гостя" in p[0]["content"]]
        self.assertNotIn(qc.CODE, guests[0][0]["content"])
        self.assertEqual(guests[1][-1]["role"], "user")          # the bot's answer is what the guest replies to

    def test_the_list_of_guests(self):
        self.assertGreaterEqual(len(qc.load_guests(qc.GUESTS)), 10)
        bad = self.out.with_name("bad.txt")
        for text in ("Анна | два | 0 | x", "Анна", "# only a comment"):
            bad.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                qc.load_guests(bad)

    def test_without_qwen_it_says_so(self):
        with mock.patch.dict(os.environ, {"OLLAMA_BASE_URL": "http://127.0.0.1:9"}):
            code, screen = self.run_it()
        self.assertEqual(code, 1)
        self.assertIn("Qwen does not answer", screen)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
