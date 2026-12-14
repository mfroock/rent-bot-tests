import copy
import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from threading import Thread

from workflow_builder import (ChatClient, GenerationError, InvalidTransition, LLMConfig, SchemeError, StateMachine,
                              generate, load_scheme, modify, save_scheme, to_mermaid, validate)
from workflow_builder.generator import extract_json
from workflow_builder.server import serve
from workflow_builder.tests.fake_llm import FakeLLM

EXAMPLE = Path(__file__).resolve().parent.parent / "templates" / "apartment_checkin.json"


def good():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


class SchemaTests(unittest.TestCase):
    def test_example_valid(self):
        r = validate(good())
        self.assertTrue(r.ok, r.errors)

    def test_errors(self):
        s = good(); s["transitions"][0]["to"] = "nope"
        self.assertFalse(validate(s).ok)
        s = good(); s["initial_state"] = "nope"
        self.assertFalse(validate(s).ok)
        s = good(); s["states"].append({"id": "orphan", "name": "O", "terminal": True})
        self.assertTrue(any("unreachable" in e for e in validate(s).errors))
        s = good(); s["states"][0]["id"] = "Bad Id"
        self.assertFalse(validate(s).ok)
        self.assertFalse(validate([]).ok)

    def test_layout_only_warns(self):
        s = good(); s["layout"] = {"ghost": {"x": 1, "y": 2}, "created": {"x": "a"}}
        r = validate(s)
        self.assertTrue(r.ok)
        self.assertEqual(sum("layout" in w for w in r.warnings), 2)


class StoreRuntimeTests(unittest.TestCase):
    def test_roundtrip_and_refuse_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.json"
            save_scheme(good(), p)
            self.assertEqual(load_scheme(p)["name"], good()["name"])
            bad = good(); bad["initial_state"] = "x"
            with self.assertRaises(SchemeError):
                save_scheme(bad, Path(d) / "b.json")
            save_scheme(bad, Path(d) / "b.json", allow_invalid=True)
            with self.assertRaises(SchemeError):
                load_scheme(Path(d) / "b.json")

    def test_runtime(self):
        sm = StateMachine(good(), guards={g["id"]: (lambda ctx: True) for g in good()["guards"]})
        self.assertEqual(sm.state, "created")
        r = sm.fire("booking_ready")
        self.assertEqual(sm.state, r.to_state)
        with self.assertRaises(InvalidTransition):
            sm.fire("payment_confirmed")

    def test_mermaid(self):
        self.assertIn("stateDiagram-v2", to_mermaid(good()))


class ScenarioTests(unittest.TestCase):
    def test_templates_have_no_errors(self):
        from workflow_builder.scenarios import run
        for p in sorted((EXAMPLE.parent.parent / "templates").glob("*.json")):
            report = run(json.loads(p.read_text(encoding="utf-8")))
            self.assertTrue(report["ok"], (p.name, report["errors"]))
            self.assertEqual(report["summary"]["phases_reached"], report["summary"]["phases_total"])

    def test_finds_broken_logic(self):
        from workflow_builder.scenarios import format_report, run
        s = {"schema_version": "1.0", "name": "x", "initial_state": "a",
             "states": [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "loop1"}, {"id": "loop2"}, {"id": "end", "terminal": True}],
             "events": [{"id": "go", "match": ["go"]}, {"id": "pay", "match": ["go"]}, {"id": "spin", "source": "system"}],
             "guards": [{"id": "paid"}, {"id": "weekend"}, {"id": "weekday"}],
             "start_options": [{"name": "Day", "facts": ["weekday", "weekend"]}],
             "transitions": [{"id": "t1", "from": "a", "event": "go", "to": "b"},
                             {"id": "t2", "from": "b", "event": "pay", "to": "end", "guard": "paid"},     # 'paid' is never set
                             {"id": "t3", "from": "a", "event": "pay", "to": "c", "guard": "weekend"},
                             {"id": "t4", "from": "c", "event": "go", "to": "loop1"},
                             {"id": "t5", "from": "loop1", "event": "spin", "to": "loop2", "auto": True},
                             {"id": "t6", "from": "loop2", "event": "spin", "to": "loop1", "auto": True}]}
        self.assertTrue(validate(s).ok, validate(s).errors)
        report = run(s)
        kinds = {e["kind"] for e in report["errors"]}
        self.assertEqual(kinds, {"stuck", "no_finish", "guard_gap", "never_taken", "unreached", "auto_loop"})
        self.assertEqual(report["summary"]["starts"], 2)                      # weekday and weekend variants
        self.assertTrue(any(e["kind"] == "never_taken" and e["transition"] == "t2" for e in report["errors"]))
        self.assertTrue(any(w["kind"] == "rule_conflict" for w in report["warnings"]))
        self.assertIn("RESULT: ", format_report(report))
        self.assertFalse(run({"name": "broken"})["ok"])


class LiveConditionTests(unittest.TestCase):
    def scheme(self):
        return {"schema_version": "1.0", "name": "live", "initial_state": "a",
                "variables": [{"id": "nights", "name": "Nights", "type": "number", "default": 2, "min": 1},
                              {"id": "weekday", "name": "Day", "type": "choice", "auto": "weekday",
                               "options": [{"value": d, "label": d.upper()} for d in ("mon", "fri", "sat")]},
                              {"id": "hour", "name": "Hour", "type": "number", "default": 12, "min": 0, "max": 23}],
                "guards": [{"id": "one_night", "when": "nights == 1"}, {"id": "longer", "when": "nights >= 2"},
                           {"id": "night", "when": "hour >= 23 or hour < 8"},
                           {"id": "day", "when": "not (hour >= 23 or hour < 8)"}],
                "states": [{"id": "a"}, {"id": "short", "say": "Booked for {nights} night, {weekday}."},
                           {"id": "long", "say": "Booked for {nights} nights."}, {"id": "late", "terminal": True, "say": "It is late ({hour}h)."},
                           {"id": "end", "terminal": True}],
                "events": [{"id": "hi", "match": ["hi"]}, {"id": "next", "source": "system"}, {"id": "bye", "match": ["bye"]}],
                "transitions": [{"id": "t1", "from": "a", "event": "hi", "to": "short", "guard": "one_night"},
                                {"id": "t2", "from": "a", "event": "hi", "to": "long", "guard": "longer"},
                                {"id": "t3", "from": "short", "event": "next", "to": "late", "guard": "night", "auto": True},
                                {"id": "t4", "from": "short", "event": "bye", "to": "end", "guard": "day"},
                                {"id": "t5", "from": "long", "event": "bye", "to": "end"}]}

    def test_expressions(self):
        from workflow_builder import live
        self.assertTrue(live.evaluate("nights == 1 and weekday in ['fri', 'sat']", {"nights": 1, "weekday": "fri"}))
        self.assertTrue(live.evaluate("8 <= hour < 23", {"hour": 8}))
        self.assertFalse(live.evaluate("hour > 'x'", {"hour": 8}))                 # cannot be computed: false
        for bad in ("__import__('os')", "nights + 1 == 2", "f(1)", "nights ==", "a.b == 1", "True"):
            with self.assertRaises(live.ExpressionError, msg=bad):
                live.parse(bad)
        self.assertEqual(live.test_values(self.scheme())["nights"], [1, 2, 3])     # around the compared values
        self.assertEqual(live.test_values(self.scheme())["hour"], [7, 8, 9, 12, 22, 23])

    def test_validation(self):
        s = self.scheme()
        self.assertTrue(validate(s).ok, validate(s).errors)
        s["guards"][0]["when"] = "days == 1"
        self.assertTrue(any("not in the live data" in e for e in validate(s).errors))
        s["guards"][0]["when"] = "import os"
        self.assertTrue(any("cannot read the expression" in e for e in validate(s).errors))

    def test_chat_follows_live_data(self):
        from workflow_builder import run_turn
        s = self.scheme()
        out = run_turn(s, None, message="hi", data={"nights": 1, "weekday": "sat", "hour": 14})
        self.assertEqual((out["session"]["state"], out["reply"]), ("short", "Booked for 1 night, SAT."))
        out = run_turn(s, None, message="hi", data={"nights": 1, "hour": 23})       # the bot goes on by itself at night
        self.assertEqual((out["session"]["state"], out["messages"][-1]), ("late", "It is late (23h)."))
        out = run_turn(s, None, message="hi", data={"nights": 5})
        self.assertEqual(out["reply"], "Booked for 5 nights.")
        sess = out["session"]; sess["facts"]["one_night"] = True                    # a live condition cannot be set by hand
        self.assertFalse(run_turn(s, sess, message="x")["session"]["facts"]["one_night"])

    def test_ai_prompt_gets_live_data(self):
        from workflow_builder import run_turn
        with FakeLLM(['{"event": null, "reason": "question"}', "answer"]) as llm:
            run_turn(self.scheme(), None, message="do you have wifi?", ai="help", data={"nights": 3, "weekday": "fri"},
                     client=ChatClient(LLMConfig(base_url=llm.base_url)))
            for req in llm.requests:
                text = req["body"]["messages"][1]["content"]
                self.assertIn("Nights = 3; Day = FRI; Hour = 12", text)

    def test_tester_tries_every_variation(self):
        from workflow_builder.scenarios import format_report, run
        report = run(self.scheme())
        s = report["summary"]
        self.assertEqual(s["starts"], 4)                           # 1 night or longer  x  night or day
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual((s["arrows_taken"], s["chats_ok"]), (5, s["chats"]))
        text = format_report(report)
        self.assertIn("Live conditions: Nights = 1", text)
        self.assertIn("GUEST: hi", text)


class GeneratorTests(unittest.TestCase):
    def test_extract(self):
        self.assertEqual(extract_json('<think>x {}</think>```json\n{"a": 1}\n```'), {"a": 1})

    def test_generate_with_repair(self):
        broken = good(); broken["initial_state"] = "zzz"
        with FakeLLM(["not json at all", json.dumps(broken), "```json\n" + json.dumps(good()) + "\n```"]) as llm:
            client = ChatClient(LLMConfig(base_url=llm.base_url))
            res = generate("apartments", client)
            self.assertEqual(res.attempts, 3)
            self.assertTrue(validate(res.scheme).ok)
            self.assertIn("initial_state", json.dumps(llm.requests[2]["body"]["messages"]))

    def test_generate_gives_up(self):
        with FakeLLM(["nope"]) as llm:
            with self.assertRaises(GenerationError):
                generate("x", ChatClient(LLMConfig(base_url=llm.base_url)), max_repairs=1)
            self.assertEqual(len(llm.requests), 2)

    def test_modify_keeps_layout(self):
        s = good(); s["layout"] = {"created": {"x": 5, "y": 6}, "gone": {"x": 1, "y": 1}}
        new = good(); new["name"] = "Changed"
        with FakeLLM([json.dumps(new)]) as llm:
            res = modify(s, "rename it", ChatClient(LLMConfig(base_url=llm.base_url)))
        self.assertEqual(res.scheme["name"], "Changed")
        self.assertEqual(res.scheme["layout"], {"created": {"x": 5, "y": 6}})
        sent = llm.requests[0]["body"]["messages"][1]["content"]
        self.assertNotIn('"layout"', sent)
        self.assertIn("rename it", sent)


class ServerTests(unittest.TestCase):
    def call(self, method, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_api(self):
        new = good(); new["name"] = "From AI"
        with tempfile.TemporaryDirectory() as d, FakeLLM([json.dumps(new)]) as llm:
            srv = serve("127.0.0.1", 0, Path(d), ChatClient(LLMConfig(base_url=llm.base_url)), 1)
            Thread(target=srv.serve_forever, daemon=True).start()
            self.base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                st, b = self.call("GET", "/"); self.assertEqual(st, 200); self.assertIn(b"WORKFLOW BLUEPRINT", b)
                for f in ("model.js", "app.js"):
                    self.assertEqual(self.call("GET", "/ui/" + f)[0], 200)
                self.assertEqual(self.call("GET", "/ui/../server.py")[0], 404)
                self.assertEqual(self.call("GET", "/schemes")[1], b'{"schemes": []}')
                st, b = self.call("GET", "/templates"); self.assertEqual(json.loads(b)["templates"][0]["name"], "apartment_checkin")
                st, b = self.call("GET", "/templates/apartment_checkin"); self.assertTrue(validate(json.loads(b)["scheme"]).ok)
                self.assertEqual(self.call("GET", "/templates/nope")[0], 404)
                self.assertEqual(self.call("PUT", "/schemes/demo", {"scheme": good()})[0], 200)
                self.assertEqual(self.call("PUT", "/schemes/..%2Fx", {"scheme": good()})[0], 400)
                bad = good(); bad["initial_state"] = "x"
                self.assertEqual(self.call("PUT", "/schemes/bad", {"scheme": bad})[0], 422)
                self.assertEqual(self.call("PUT", "/schemes/bad", {"scheme": bad, "allow_invalid": True})[0], 200)
                st, b = self.call("GET", "/schemes")
                self.assertEqual([x["name"] for x in json.loads(b)["schemes"]], ["bad", "demo"])
                st, b = self.call("GET", "/schemes/demo"); self.assertEqual(json.loads(b)["scheme"]["name"], good()["name"])
                self.assertEqual(self.call("GET", "/schemes/missing")[0], 404)
                st, b = self.call("POST", "/validate", {"scheme": bad}); self.assertFalse(json.loads(b)["ok"])
                st, b = self.call("POST", "/modify", {"scheme": good(), "instruction": "rename"})
                self.assertEqual((st, json.loads(b)["scheme"]["name"]), (200, "From AI"))
                self.assertEqual(self.call("POST", "/modify", {"scheme": good()})[0], 400)
                self.assertEqual(self.call("POST", "/generate", {"prompt": " "})[0], 400)
                st, b = self.call("POST", "/scenarios", {"scheme": good()}); self.assertTrue(json.loads(b)["ok"])
            finally:
                srv.shutdown(); srv.server_close()



class CrossSiteTests(unittest.TestCase):
    call = ServerTests.call
    def test_other_websites_cannot_change_schemes(self):
        with tempfile.TemporaryDirectory() as d:
            srv = serve("127.0.0.1", 0, Path(d), ChatClient(LLMConfig(base_url="http://127.0.0.1:1")), 1)
            Thread(target=srv.serve_forever, daemon=True).start()
            self.base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                evil = {"Origin": "https://evil.example"}
                self.assertEqual(self.call("PUT", "/schemes/x", {"scheme": good()}, evil)[0], 403)
                self.assertEqual(self.call("POST", "/ai/restart", {}, evil)[0], 403)
                self.assertFalse((Path(d) / "x.json").exists())
                self.assertEqual(self.call("GET", "/schemes", headers={"Host": "evil.example:8080"})[0], 421)
                own = {"Origin": self.base}
                self.assertEqual(self.call("PUT", "/schemes/x", {"scheme": good()}, own)[0], 200)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
