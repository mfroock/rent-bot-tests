import copy
import json
import random
import urllib.error
import tempfile
import unittest
from pathlib import Path

from workflow_builder import chat_tester
from workflow_builder.cli import main

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
SCHEME = json.loads((TEMPLATES / "apartment_checkin_ru.json").read_text("utf-8"))


def first_customer_event(scheme):
    ids = {e["id"] for e in scheme["events"] if (e.get("source") or "customer") == "customer" and e.get("match")}
    return next(t["event"] for t in scheme["transitions"] if t["from"] == scheme["initial_state"] and t["event"] in ids)


class ChatTesterTests(unittest.TestCase):
    def test_parse_message(self):
        self.assertEqual(chat_tester.parse_message("[photo] вот паспорт"), ("вот паспорт", True))
        self.assertEqual(chat_tester.parse_message("[photo]"), (None, True))
        self.assertEqual(chat_tester.parse_message("Привет"), ("Привет", False))

    def test_rule_messages_pass(self):
        report = chat_tester.run(SCHEME, rounds=1, phrases={})
        serious = [f for f in report["failures"] if f["kind"] in chat_tester.SERIOUS]
        self.assertEqual(serious, [])
        self.assertGreater(report["guest_messages"], 0)

    def test_failure_is_noted_with_graph_and_chat(self):
        event = first_customer_event(SCHEME)
        report = chat_tester.run(SCHEME, rounds=1, phrases={event: ["абракадабра непонятная"]})
        fails = [f for f in report["failures"] if f["event"] == event]
        self.assertTrue(fails)
        self.assertEqual(fails[0]["kind"], "not_understood")
        text = chat_tester.format_report(report)
        self.assertIn("GRAPH 1. WHERE THE BOT FAILS", text)
        self.assertIn("✗  FAILED HERE", text)
        self.assertIn("GUEST: абракадабра непонятная", text)
        self.assertIn("Tester moves on by hand", text)
        # the chat goes on after the failure, so later steps are still tested
        chat = next(c for c in report["chats"] if c["failures"])
        self.assertGreater(len(chat["steps"]), fails[0]["step"] + 1)

    def test_wrong_event(self):
        s = copy.deepcopy(SCHEME)
        event = first_customer_event(s)
        other = next(e for e in s["events"] if e["id"] != event and (e.get("source") or "customer") == "customer")
        other["match"] = ["зелёный слон"]
        allowed_from_start = {t["event"] for t in s["transitions"] if t["from"] == s["initial_state"]}
        if other["id"] not in allowed_from_start:     # make the other event possible in the first phase
            s["transitions"].append({"id": "t_test", "from": s["initial_state"], "to": s["initial_state"],
                                     "event": other["id"]})
        report = chat_tester.run(s, rounds=1, phrases={event: ["зелёный слон"]}, max_chats=3)
        kinds = {f["kind"] for f in report["failures"] if f["event"] == event}
        self.assertIn("wrong_event", kinds)

    def test_cli_writes_txt(self):
        with tempfile.TemporaryDirectory() as d:
            scheme = Path(d) / "s.json"
            scheme.write_text(json.dumps(SCHEME, ensure_ascii=False), "utf-8")
            out = Path(d) / "report.txt"
            code = main(["chattest", str(scheme), "--rounds", "1", "-o", str(out)])
            self.assertIn(code, (0, 1))
            self.assertIn("CHAT TEST REPORT", out.read_text("utf-8"))


class TyposAndEditorTests(unittest.TestCase):
    def test_add_typo_keeps_first_and_last_letters(self):
        rng = random.Random(3)
        for _ in range(50):
            out = chat_tester.add_typo("Здравствуйте, оплатила", rng)
            self.assertNotEqual(out, "Здравствуйте, оплатила")
            changed = [w for w, o in zip(out.split(), "Здравствуйте, оплатила".split()) if w != o][0]
            self.assertTrue(changed[0] in "Зо" and changed[-2:] in ("е,", "ла"))
        self.assertEqual(chat_tester.add_typo("да", rng), "да")                 # nothing long enough to change
        self.assertTrue(chat_tester.add_typo("[photo] паспорт вот", rng).startswith("[photo]"))

    def test_typos_run_and_json_for_the_editor(self):
        report = chat_tester.run(SCHEME, rounds=1, typos=True, phrases={first_customer_event(SCHEME): ["абракадабра"]})
        self.assertTrue(report["typos"])
        data = chat_tester.to_json(report)
        self.assertEqual(set(data), {"summary", "by_phase", "silent_by_phase", "failures", "report_text"})
        self.assertEqual(data["by_phase"], {SCHEME["initial_state"]: data["summary"]["failures"]})
        f = data["failures"][0]
        self.assertIn("✗  FAILED HERE", f["path"])
        self.assertIn("GUEST: абракадабра", f["chat"])
        json.dumps(data)                                                        # the editor gets it as JSON

    def test_editor_endpoint(self):
        import urllib.request
        from threading import Thread
        from workflow_builder.server import serve
        with tempfile.TemporaryDirectory() as d:
            srv = serve("127.0.0.1", 0, Path(d), None, 1, None, use_langgraph=False)
            Thread(target=srv.serve_forever, daemon=True).start()
            try:
                def post(body):
                    req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/chattest",
                                                 data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
                    try:
                        with urllib.request.urlopen(req) as r:
                            return r.status, json.loads(r.read())
                    except urllib.error.HTTPError as e:
                        return e.code, json.loads(e.read())
                st, data = post({"scheme": SCHEME, "rounds": 1})
                self.assertEqual(st, 200)
                # guest_phrases.json is written for zaselenie; this template shares some event ids, so failures may show
                self.assertEqual(sum(data["by_phase"].values()), data["summary"]["failures"])
                self.assertEqual(data["summary"]["guest_messages"] - data["summary"]["failures"], data["summary"]["understood"])
                self.assertEqual(post({"scheme": dict(SCHEME, initial_state="nope")})[0], 422)
                self.assertEqual(post({"scheme": "x"})[0], 400)
            finally:
                srv.shutdown()


if __name__ == "__main__":
    unittest.main()
