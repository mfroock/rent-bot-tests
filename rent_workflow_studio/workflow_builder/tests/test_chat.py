import copy
import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from threading import Thread

from workflow_builder import ChatClient, LLMConfig, run_turn, validate
from workflow_builder.chat import describe_position, match_events, new_session, rule_hit
from workflow_builder.langgraph_adapter import build_graph, send
from workflow_builder.runtime import WorkflowError
from workflow_builder.server import serve
from workflow_builder.tests import fake_langgraph
from workflow_builder.tests.fake_llm import FakeLLM

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
SCHEME = json.loads((TEMPLATES / "apartment_checkin.json").read_text("utf-8"))
PNG = "data:image/png;base64,iVBORw0KGgo="
SAY = {(t["from"], t["event"], t.get("guard")): t.get("say") for t in SCHEME["transitions"]}


class RuleTests(unittest.TestCase):
    def test_rule_hit(self):
        self.assertEqual(rule_hit("да", "да, конечно", False), "specific")
        self.assertIsNone(rule_hit("да", "когда заезд", False))                 # whole words only
        self.assertEqual(rule_hit("всё понятно", "мне все понятно", False), "specific")   # ё = е (rule is normalized)
        self.assertEqual(rule_hit(r"re:\d{1,2}:\d{2}", "буду в 14:30", False), "specific")
        self.assertIsNone(rule_hit("re:(", "x", False))                          # broken regex never matches
        self.assertEqual(rule_hit("[photo]", "", True), "specific")
        self.assertIsNone(rule_hit("[photo]", "photo", False))
        self.assertEqual(rule_hit("[any]", "hello", False), "any")

    def test_word_forms_and_typos(self):
        from workflow_builder.chat import word_close
        for rule, word in [("оплатил", "оплотил"), ("оплатил", "оплатили"), ("паспорт", "паспорта"), ("жалоба", "жалобу"),
                           ("приехал", "приехаль"), ("приехал", "преехал"), ("забронировал", "забранировал")]:
            self.assertTrue(word_close(rule, word), (rule, word))
        # endings carry the meaning: will pay / to pay are not "paid"; a bare word is not its longer form
        for rule, word in [("оплатил", "оплатит"), ("оплатил", "оплатить"), ("вечером", "вечер"), ("приехал", "приеду"),
                           ("перевел", "переведу"), ("чек", "чеки"), ("оплатил", "заплатил")]:
            self.assertFalse(word_close(rule, word), (rule, word))
        self.assertEqual(rule_hit("оплатил", "я оплотил", False), "specific")
        self.assertIsNone(rule_hit("оплатил", "муж оплатит", False))
        self.assertEqual(rule_hit(r"re:(?<!\w)(скинул\w*)\s+(деньг\w*)", "синул днеьги", False), "specific")   # typos inside re: words
        self.assertIsNone(rule_hit(r"re:(?<!\w)(скинул\w*)\s+(деньг\w*)", "кинуть деньги", False))

    def test_exact_beats_fuzzy_and_switch_off(self):
        s = copy.deepcopy(SCHEME)
        ev = {e["id"]: e for e in s["events"]}
        session = new_session(s)
        ev["booking_ready"]["match"] = ["бронирую"]
        self.assertEqual(match_events(s, session, "бронирую", False), ("booking_ready", []))
        self.assertEqual(match_events(s, session, "бранирую", False), ("booking_ready", []))           # one typo
        s["fuzzy_rules"] = False
        self.assertEqual(match_events(s, session, "бранирую", False), (None, []))
        self.assertTrue(validate(s).ok)
        s["fuzzy_rules"] = "yes"
        self.assertFalse(validate(s).ok)

    def test_match_priority_and_ambiguity(self):
        s = copy.deepcopy(SCHEME)
        ev = {e["id"]: e for e in s["events"]}
        session = dict(new_session(s), state="awaiting_arrival_and_passport")
        ev["passport_received"]["match"] = ["[any]"]
        self.assertEqual(match_events(s, session, "I am at the door", False), ("guest_arrived", []))   # phrase beats [any]
        self.assertEqual(match_events(s, session, "hello", False), ("passport_received", []))
        ev["passport_received"]["match"] = ["door"]
        self.assertEqual(match_events(s, session, "I am at the door", False), ("guest_arrived", []))   # longest phrase wins
        ev["passport_received"]["match"] = ["at the door"]
        self.assertEqual(match_events(s, session, "I am at the door", False), (None, ["passport_received", "guest_arrived"]))
        ev["passport_received"]["match"] = ["[photo]", "passport"]; ev["guest_arrived"]["match"] = ["[photo]"]
        self.assertEqual(match_events(s, session, "", True), (None, ["passport_received", "guest_arrived"]))   # a bare photo ties
        self.assertEqual(match_events(s, session, "my passport", True), ("passport_received", []))

    def test_schema_checks_new_fields(self):
        for mutate, text in (
            (lambda s: s["events"][0].update(match="hello"), "'match' must be a list"),
            (lambda s: s["events"][0].update(match=["re:("]), "bad regular expression"),
            (lambda s: s["transitions"][0].update(say=5), "'say' must be text"),
            (lambda s: s["transitions"][0].update(set_facts={"nope": True}), "is not defined in 'guards'"),
            (lambda s: s.update(initial_facts={"passport_missing": "yes"}), "must be true or false"),
        ):
            s = copy.deepcopy(SCHEME); mutate(s)
            self.assertTrue(any(text in e for e in validate(s).errors), text)
        for name in ("apartment_checkin.json", "apartment_checkin_ru.json"):
            self.assertTrue(validate(json.loads((TEMPLATES / name).read_text("utf-8"))).ok)


BOT_ONLY = [({"message": "Hi! The booking is ready"}, "awaiting_arrival_time"),
            ({"message": "around 12 o'clock"}, "awaiting_arrival_and_passport"),
            ({"message": "Is there parking?"}, "awaiting_arrival_and_passport"),
            ({"message": "I am at the location"}, "awaiting_arrival_and_passport"),
            ({"image": PNG}, "awaiting_payment"),
            ({"message": "paid!"}, "awaiting_payment"),
            ({"event": "payment_confirmed"}, "paid"),
            ({"event": "manager_cancels"}, "paid")]

AI_SCRIPT = [
    '{"event": "booking_ready", "reason": "says the booking is done"}',                 # corrected: rule missed it
    '<think>ok</think>{"event": "arrival_time_received", "reason": "gives a time"}',    # agreed
    '{"event": null, "reason": "a question"}', "There is parking nearby.",              # took over
    '{"event": null, "reason": "says NOT arrived"}', "No problem, write when you are there.",   # rule false positive
    '```json\n{"event": "passport_received", "reason": "passport photo"}\n```',         # agreed (vision model)
    "not json at all",                                                                   # AI unusable: bot's choice kept
    "Please wait, the manager will confirm your payment.",                               # no customer events: AI speaks
]
AI_TURNS = [({"message": "hello, booking done"}, "awaiting_arrival_time"),
            ({"message": "we come at 12"}, "awaiting_arrival_and_passport"),
            ({"message": "Is there parking?"}, "awaiting_arrival_and_passport"),
            ({"message": "I have not arrived yet"}, "awaiting_arrival_and_passport"),
            ({"message": "here", "image": PNG}, "awaiting_arrival_and_passport"),
            ({"message": "I am at the property"}, "awaiting_payment"),
            ({"message": "paid!"}, "awaiting_payment"),
            ({"event": "payment_deadline"}, "payment_expired")]


def play(step, turns):
    log, s = [], None
    for kw, expected in turns:
        out = step(s, **kw)
        s = out["session"]
        log.append((s["state"], out["reply"], out["trace"], expected))
    return log, s


class Checks:
    def check_bot_only(self, log, s):
        self.assertEqual([x[0] for x in log], [x[3] for x in log])
        self.assertEqual(log[0][1], SAY[("created", "booking_ready", None)])
        self.assertEqual(log[2][1], SCHEME["fallback_message"]); self.assertIsNone(log[2][2]["rule"])
        self.assertEqual(log[3][1], SAY[("awaiting_arrival_and_passport", "guest_arrived", "passport_missing")])
        self.assertEqual(log[4][1], SAY[("awaiting_arrival_and_passport", "passport_received", "arrival_confirmed")])
        self.assertEqual(log[5][1], SCHEME["fallback_message"])
        self.assertEqual(log[6][2]["reply_by"], "bot")
        self.assertIn("refused", log[7][2]); self.assertIsNone(log[7][1])
        self.assertTrue(all("ai" not in x[2] for x in log))
        pos = describe_position(SCHEME, s)
        self.assertTrue(pos["terminal"])
        self.assertEqual([p["id"] for p in pos["path"]], ["created", "awaiting_arrival_time", "awaiting_arrival_and_passport",
                                                         "awaiting_arrival_and_passport", "awaiting_payment", "paid"])

    def check_ai(self, log, s, llm):
        self.assertEqual([x[0] for x in log], [x[3] for x in log])
        verdicts = [x[2].get("ai", {}).get("verdict") for x in log]
        self.assertEqual(verdicts, ["corrected", "agreed", "took_over", "took_over", "agreed", "error", "took_over", None])
        by = [x[2].get("reply_by") for x in log]
        self.assertEqual(by, ["bot", "bot", "ai", "ai", "bot", "bot", "ai", "bot"])
        self.assertEqual(log[3][2]["rule"], "guest_arrived")                 # the rule fired, the AI stopped it
        self.assertNotIn("to", log[3][2]); self.assertFalse(s["facts"].get("nope"))
        self.assertEqual(log[3][1], "No problem, write when you are there.")
        self.assertEqual(log[5][1], SAY[("awaiting_arrival_and_passport", "guest_arrived", "passport_present")])
        self.assertEqual(len(llm.requests), len(AI_SCRIPT))
        vision = llm.requests[6]["body"]
        self.assertEqual(vision["model"], "vision-model")
        self.assertEqual(vision["messages"][1]["content"][1]["image_url"]["url"], PNG)
        self.assertIn("Do not confirm a payment yourself", llm.requests[3]["body"]["messages"][1]["content"])   # owner's logic
        self.assertEqual(s["history"][-1], {"role": "assistant", "by": "bot",
                                            "content": SAY[("awaiting_payment", "payment_deadline", None)]})


class EngineTests(Checks, unittest.TestCase):
    def test_bot_only_needs_no_model(self):
        log, s = play(lambda s, **kw: run_turn(SCHEME, s, **kw), BOT_ONLY)
        self.check_bot_only(log, s)

    def test_ai_supervisor(self):
        with FakeLLM(AI_SCRIPT) as llm:
            c, v = ChatClient(LLMConfig(base_url=llm.base_url, model="m")), ChatClient(LLMConfig(base_url=llm.base_url, model="vision-model"))
            log, s = play(lambda s, **kw: run_turn(SCHEME, s, ai="event" not in kw, client=c, vision_client=v, **kw), AI_TURNS)
            self.check_ai(log, s, llm)

    def test_langgraph_wiring(self):
        fake_langgraph.install()
        try:
            graph = build_graph(SCHEME, None)
            log, s = play(lambda s, **kw: send(graph, session=s, **kw), BOT_ONLY)
            self.check_bot_only(log, s)
            with FakeLLM(AI_SCRIPT) as llm:
                c, v = ChatClient(LLMConfig(base_url=llm.base_url, model="m")), ChatClient(LLMConfig(base_url=llm.base_url, model="vision-model"))
                graph = build_graph(SCHEME, c, v)
                log, s = play(lambda s, **kw: send(graph, session=s, ai="event" not in kw, **kw), AI_TURNS)
                self.check_ai(log, s, llm)
        finally:
            fake_langgraph.uninstall()

    def test_errors(self):
        with self.assertRaises(WorkflowError):
            run_turn(SCHEME, {"state": "gone"}, message="hi")
        with self.assertRaises(WorkflowError):
            run_turn(SCHEME, None, message="hi", ai=True)

    def test_help_mode_calls_ai_only_when_stuck(self):
        script = ['{"event": null, "reason": "question"}', "We have parking.",          # stuck: no rule matched
                  '{"event": "arrival_time_received", "reason": "gives a time in words"}']   # stuck: AI finds the event
        with FakeLLM(script) as llm:
            c = ChatClient(LLMConfig(base_url=llm.base_url))
            out = run_turn(SCHEME, None, message="booking is ready", ai="help", client=c)
            self.assertEqual((len(llm.requests), out["trace"]["reply_by"]), (0, "bot"))   # the bot coped: no AI call
            self.assertNotIn("ai", out["trace"])
            out = run_turn(SCHEME, out["session"], message="is there parking?", ai="help", client=c)
            self.assertEqual((out["reply"], out["trace"]["ai"]["verdict"], len(llm.requests)), ("We have parking.", "took_over", 2))
            out = run_turn(SCHEME, out["session"], message="a bit after lunch", ai="help", client=c)
            self.assertEqual((out["trace"]["ai"]["verdict"], out["trace"]["reply_by"]), ("corrected", "bot"))
            self.assertEqual(out["session"]["state"], "awaiting_arrival_and_passport")
            out = run_turn(SCHEME, out["session"], message="I have not arrived yet", ai="help", client=c)
            self.assertEqual(len(llm.requests), 3)        # help mode trusts a matched rule, even a wrong one

    def test_phase_text_and_auto_steps(self):
        s = {"schema_version": "1.0", "name": "auto", "initial_state": "a",
             "states": [{"id": "a"}, {"id": "b", "say": "entered b"}, {"id": "c", "say": "entered c"},
                        {"id": "d"}, {"id": "e", "terminal": True, "say": "bye"}],
             "events": [{"id": "go", "source": "customer", "match": ["go"]}, {"id": "step", "source": "system"},
                        {"id": "back", "source": "system"}, {"id": "end", "source": "staff"}],
             "guards": [{"id": "ready"}],
             "transitions": [{"id": "t1", "from": "a", "event": "go", "to": "b", "say": "going"},
                             {"id": "t2", "from": "b", "event": "step", "to": "c", "auto": True, "set_facts": {"ready": True}},
                             {"id": "t3", "from": "c", "event": "step", "to": "d", "auto": True, "guard": "ready", "say": "to d"},
                             {"id": "t4", "from": "d", "event": "back", "to": "b", "auto": True},
                             {"id": "t5", "from": "d", "event": "end", "to": "e"}]}
        self.assertTrue(validate(s).ok, validate(s).errors)
        out = run_turn(s, None, message="go")
        self.assertEqual(out["messages"], ["going", "entered b", "entered c", "to d"])
        self.assertEqual(out["session"]["state"], "d")                       # stopped before looping back to b
        self.assertEqual(out["trace"]["auto_stopped"], "the auto steps form a loop")
        self.assertEqual([x["auto"] for x in out["trace"]["steps"]], [False, True, True])
        self.assertEqual(out["session"]["path"], ["a", "b", "c", "d"])
        self.assertEqual([h["content"] for h in out["session"]["history"]][1:], out["messages"])
        out = run_turn(s, out["session"], event="end")
        self.assertEqual((out["reply"], out["session"]["state"]), ("bye", "e"))
        s["transitions"][1]["auto"] = "yes"
        self.assertTrue(any("'auto' must be true or false" in e for e in validate(s).errors))

    def test_silent_when_no_text(self):
        s = copy.deepcopy(SCHEME); s.pop("fallback_message")
        for t in s["transitions"]:
            t.pop("say", None)
        out = run_turn(s, None, message="what?")
        self.assertIsNone(out["reply"]); self.assertIn("did not understand", out["trace"]["silent"])
        out = run_turn(s, None, message="booking is ready")
        self.assertEqual(out["session"]["state"], "awaiting_arrival_time"); self.assertIn("no bot text", out["trace"]["silent"])


class ServerChatTests(unittest.TestCase):
    def call(self, body):
        req = urllib.request.Request(self.base + "/chat", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_chat_endpoint(self):
        with tempfile.TemporaryDirectory() as d, FakeLLM(['{"event": null, "reason": "question"}', "AI answer"]) as llm:
            c = ChatClient(LLMConfig(base_url=llm.base_url))
            srv = serve("127.0.0.1", 0, Path(d), c, 1, c, use_langgraph=False)
            Thread(target=srv.serve_forever, daemon=True).start()
            self.base = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                st, out = self.call({"scheme": SCHEME})
                self.assertEqual((st, out["position"]["state"], out["engine"]), (200, "created", "builtin"))
                self.assertEqual(out["session"]["facts"], SCHEME["initial_facts"])
                st, out = self.call({"scheme": SCHEME, "session": out["session"], "message": "booking is ready"})
                self.assertEqual(out["reply"], SAY[("created", "booking_ready", None)])
                self.assertEqual([e["id"] for e in out["position"]["allowed_events"]], ["arrival_time_received", "manager_cancels"])
                self.assertEqual(len(llm.requests), 0)                       # AI off: the model is never called
                st, out = self.call({"scheme": SCHEME, "session": out["session"], "message": "do you have wifi", "ai": True})
                self.assertEqual((out["reply"], out["trace"]["reply_by"], out["trace"]["ai"]["verdict"]), ("AI answer", "ai", "took_over"))
                bad = dict(SCHEME, initial_state="x")
                self.assertEqual(self.call({"scheme": bad})[0], 422)
                self.assertEqual(self.call({"scheme": SCHEME, "session": {"state": "zzz"}, "message": "hi"})[0], 400)
                self.assertEqual(self.call({"scheme": SCHEME, "message": "x", "image": "http://evil"})[0], 400)
            finally:
                srv.shutdown(); srv.server_close()


if __name__ == "__main__":
    unittest.main()


class SchemeV2Tests(unittest.TestCase):
    """The owner's scheme v2 (schemes/zaselenie.json): debt answers and the photo question."""

    def setUp(self):
        from workflow_builder.store import load_scheme
        path = Path(__file__).resolve().parents[2] / "schemes" / "zaselenie.json"
        if not path.is_file():
            self.skipTest("no schemes/zaselenie.json")
        self.scheme = load_scheme(path)
        if not any(v["id"] == "debt" for v in self.scheme.get("variables", [])):
            self.skipTest("the scheme has no debt variable")

    def waiting(self, debt):
        out = run_turn(self.scheme, None, message="бронь готова", data={"nights": 1, "weekday": "mon", "debt": debt})
        for text in ("нет вопросов", "оплатил"):
            out = run_turn(self.scheme, out["session"], message=text)
        self.assertEqual(out["session"]["state"], "new_state")          # "Ждём гостя"
        return out["session"]

    def test_debt_answer_stays_in_phase_without_repeating_it(self):
        out = run_turn(self.scheme, self.waiting(3484), message="сколько доплатить?")
        self.assertEqual(out["messages"], ["Ваша доплата по брони: 3484 ₽."])
        self.assertEqual(out["session"]["state"], "new_state")
        out = run_turn(self.scheme, self.waiting(0), message="сколько доплатить?")
        self.assertEqual(out["messages"], ["По вашей брони задолженности нет."])

    def test_unknown_debt_is_left_to_the_ai(self):
        out = run_turn(self.scheme, self.waiting(-1), message="сколько доплатить?")
        self.assertEqual(out["messages"], [])                            # no made-up number; with AI on, Qwen answers
        self.assertEqual(out["session"]["state"], "new_state")

    def test_photo_without_caption_is_asked_about(self):
        session = self.waiting(-1)
        out = run_turn(self.scheme, session, message="я на месте")
        self.assertEqual(out["session"]["state"], "new_state_5")        # 1 night: passport and prepayment
        out = run_turn(self.scheme, out["session"], image="data:image/png;base64,AAAA")
        self.assertEqual(out["session"]["state"], "v2_photo_unclear")
        again = run_turn(self.scheme, out["session"], image="data:image/png;base64,AAAA")
        self.assertIn("паспорт", again["messages"][0])                    # a second photo without caption is answered
        out = run_turn(self.scheme, out["session"], message="паспорт", image="data:image/png;base64,AAAA")
        self.assertEqual(out["session"]["state"], "new_state_2")        # passport check

    def test_guest_can_cancel_in_free_time(self):
        # free cancellation comes from the booking (free_cancel), not from the guest
        for free, after in ((1, "cancelled"), (0, "new_state_9"), (-1, "new_state_9")):
            data = {"nights": 2, "weekday": "mon", "debt": -1, "free_cancel": free}
            out = run_turn(self.scheme, None, message="бронь готова", data=data)
            out = run_turn(self.scheme, out["session"], message="хочу отменить", data=data)
            self.assertEqual(out["session"]["state"], after, free)


class SilentFreeTimeTests(unittest.TestCase):
    """Between the booking and the passport the bot writes nothing by itself: it only answers questions."""

    class Ai:
        def __init__(self):
            self.calls = 0

        def complete(self, messages):
            self.calls += 1
            return "Да, парковка есть."

    def setUp(self):
        from workflow_builder.store import load_scheme
        self.scheme = load_scheme(Path(__file__).resolve().parents[2] / "schemes" / "zaselenie.json")

    def test_silent_until_a_question(self):
        for free in (1, 0, -1):
            data, ai = {"nights": 2, "free_cancel": free, "avito_prepaid": 1}, self.Ai()
            out = run_turn(self.scheme, None, message="забронировал", data=data, ai="help", client=ai)
            for text in ("ок", "спасибо"):
                out = run_turn(self.scheme, out["session"], message=text, data=data, ai="help", client=ai)
            self.assertEqual((out["messages"], out["session"]["state"], ai.calls), ([], "free_time", 0))
            out = run_turn(self.scheme, out["session"], message="парковка есть?", data=data, ai="help", client=ai)
            self.assertEqual(out["messages"], ["Да, парковка есть."])
            out = run_turn(self.scheme, out["session"], message="приеду в 15:00", data=data, ai="help", client=ai)
            self.assertEqual(out["session"]["state"], "waiting_for_passprot")

    def test_a_question_inside_the_booking_message_is_not_lost(self):
        data = {"nights": 2, "free_cancel": 1, "avito_prepaid": 1}
        out = run_turn(self.scheme, None, message="забронировал, а парковка у вас есть?", data=data, ai="help", client=self.Ai())
        self.assertEqual(out["messages"], ["Да, парковка есть."])
        out = run_turn(self.scheme, None, message="забронировал, а парковка у вас есть?", data=data)
        self.assertTrue(out["messages"] or out["trace"].get("silent"))         # without the AI the owner is told


class AiDownTests(unittest.TestCase):
    def test_chat_works_when_qwen_is_unreachable(self):
        from workflow_builder.server import chat_turn
        from workflow_builder.store import load_scheme
        scheme = load_scheme(Path(__file__).resolve().parents[2] / "schemes" / "zaselenie.json")
        dead = ChatClient(LLMConfig(base_url="http://127.0.0.1:1/v1", timeout=2))
        status, out = chat_turn({"scheme": scheme, "message": "а скидку сделаете?", "ai": "check"}, dead, dead, False)
        self.assertEqual(status, 200)
        self.assertIn("not reachable", out["ai_error"])
        self.assertTrue(out["messages"])                               # the bot answered alone


class ExcludeRulesTest(unittest.TestCase):
    """event["exclude"]: "я ещё не оплатил" is not "оплатил"; questions and promises are not the step."""

    def scheme(self):
        return {"schema_version": "1.0", "name": "x", "initial_state": "a",
                "states": [{"id": "a"}, {"id": "b", "terminal": True}],
                "events": [{"id": "paid", "source": "customer", "match": ["оплатил"],
                            "exclude": [r"re:(?<!\w)не\s+(\S+\s+){0,2}оплат", "[question]"]},
                           {"id": "passport", "source": "customer", "match": ["паспорт"],
                            "exclude": [r"[no photo] re:(?<!\w)(позже|завтра)(?!\w)"]}],
                "transitions": [{"id": "t1", "from": "a", "event": "paid", "to": "b"},
                                {"id": "t2", "from": "a", "event": "passport", "to": "b"}]}

    def test_exclude(self):
        s = self.scheme()
        self.assertTrue(validate(s).ok)
        se = new_session(s)
        self.assertEqual(match_events(s, se, "я оплатил", False)[0], "paid")
        self.assertIsNone(match_events(s, se, "я ещё не оплатил", False)[0])
        self.assertIsNone(match_events(s, se, "оплатил?", False)[0])
        self.assertIsNone(match_events(s, se, "паспорт пришлю завтра", False)[0])
        self.assertEqual(match_events(s, se, "паспорт, чек завтра", True)[0], "passport")   # with a photo: sent

    def test_bad_exclude_is_an_error(self):
        s = self.scheme()
        s["events"][0]["exclude"] = ["re:("]
        self.assertFalse(validate(s).ok)


class V7SchemeTest(unittest.TestCase):
    """Version 7: the typo fix in the engine and the traps of the 500-guest test (tools/test500.py)."""

    SCHEME = Path(__file__).resolve().parents[2] / "schemes" / "zaselenie.json"

    def test_typo_in_word_that_starts_like_a_shorter_rule_word(self):
        from workflow_builder.chat import _correct_toward
        self.assertEqual(_correct_toward(r"(отказ\s+от|отказаться\s+от\s+брон)", "хочу отказзаться от брони"),
                         "хочу отказаться от брони")
        self.assertEqual(_correct_toward(r"(отказ\s+от|отказаться)", "отказываюсь"), "отказываюсь")

    def test_traps_are_not_steps(self):
        if not self.SCHEME.is_file():
            self.skipTest("no scheme")
        s = json.loads(self.SCHEME.read_text(encoding="utf-8"))
        cases = [("created", "не передумали, всё в силе", "guest_declined"),
                 ("created", "хотели отменить, но решили остаться", "guest_declined"),
                 ("created", "оплатил бы, но карта не та", "immediate_payment"),
                 ("created", "ещё не забронировал, думаю", "booking_ready"),
                 ("new_state", "забронировал на 2 ночи", "arrival_time_received"),
                 ("new_state", "у подъезда буду минут через 20", "guest_on_site"),
                 ("new_state", "отмена встречи, так что приеду раньше", "guest_declined"),
                 ("waiting_for_passprot", "отказываюсь присылать паспорт", "guest_declined")]
        for state, text, wrong in cases:
            se = new_session(s)
            se["state"] = state
            self.assertNotEqual(match_events(s, se, text, False)[0], wrong, text)
        se = new_session(s)
        se["state"] = "new_state"
        self.assertEqual(match_events(s, se, "приедем в 2 ночи", False)[0], "arrival_time_received")
        se["state"] = "waiting_for_passprot"
        self.assertEqual(match_events(s, se, "отказываюсь присылать паспорт", False)[0], "passport_not_sent")


class AuditFixTests(unittest.TestCase):
    """Bad model output and odd guest text must not crash a turn (audit 2026-11-29)."""

    def test_strip_think_drops_unpaired_thinking(self):
        from workflow_builder.chat import strip_think
        self.assertEqual(strip_think("<think>a</think>Здравствуйте!"), "Здравствуйте!")
        self.assertEqual(strip_think("the guest wants…</think>Здравствуйте!"), "Здравствуйте!")
        self.assertEqual(strip_think("<think>cut off by the timeout"), "")
        self.assertEqual(strip_think("Здравствуйте!"), "Здравствуйте!")

    def test_soft_signs_only_word(self):
        from workflow_builder.chat import word_close
        self.assertFalse(word_close("оплатил", "ьььь"))

    def test_validate_reports_wrong_shapes(self):
        scheme = json.loads(Path(__file__).resolve().parents[2].joinpath("schemes", "zaselenie.json")
                            .read_text(encoding="utf-8"))
        for change in ({"guards": ["paid"]}, {"transitions": [{"id": "t", "from": ["a"], "event": "e", "to": "b"}]}):
            res = validate({**scheme, **change})
            self.assertFalse(res.ok)

    def test_scenarios_stop_at_the_limit(self):
        from unittest import mock
        from workflow_builder import scenarios
        scheme = json.loads(Path(__file__).resolve().parents[2].joinpath("schemes", "zaselenie.json")
                            .read_text(encoding="utf-8"))
        with mock.patch.object(scenarios, "MAX_SITUATIONS", 3):
            scenarios.run(scheme, with_chats=False)          # used to raise KeyError


class SchemeV9Tests(unittest.TestCase):
    """VERSION 9 rules, checked on the current schemes/zaselenie.json: passport -> "write «я на месте»"; on site -> the full
    instruction, only then the payment (7 minutes); no receipt -> the owner is told; no codes before the guest is on site."""

    def setUp(self):
        self.scheme = json.loads(Path(__file__).resolve().parents[2].joinpath("schemes", "zaselenie.json")
                                 .read_text(encoding="utf-8"))
        self.data = {"nights": 2, "debt": 3000, "checkin": "Ключи в сейфе", "codes": "дверь 4821", "wifi": "w / 1"}

    def turn(self, session, **kw):
        return run_turn(self.scheme, session, data=self.data, **kw)

    def after_passport(self):
        session = new_session(self.scheme, data=self.data)
        session["state"] = "new_state_43"
        return self.turn(session, event="passport_reader_passed")

    def test_on_site_instruction_then_payment(self):
        out = self.after_passport()
        text = " ".join(out["messages"])
        self.assertNotIn("дверь 4821", text)                               # no codes before the guest is there
        self.assertNotIn("оплат", text.lower())                            # no payment talk yet
        out = self.turn(out["session"], message="я на месте")
        self.assertIn("дверь 4821", out["messages"][0])                    # first the full instruction ...
        self.assertIn("7 минут", out["messages"][1])                       # ... only then the payment
        self.assertEqual(out["session"]["state"], "new_state_6")
        late = self.turn(out["session"], event="payment_deadline")
        self.assertIn("[ADMIN:", late["messages"][0])
        paid = self.turn(out["session"], event="payment_confirmed")
        self.assertNotIn("дверь 4821", " ".join(paid["messages"]))

    def test_early_payment_codes_only_on_site(self):
        out = self.after_passport()
        out = self.turn(out["session"], message="оплатил остаток")
        out = self.turn(out["session"], event="payment_confirmed")
        self.assertNotIn("дверь 4821", " ".join(out["messages"]))
        out = self.turn(out["session"], message="я на месте")
        self.assertIn("дверь 4821", out["messages"][0])

    def test_text_variable_type(self):
        from workflow_builder import live
        self.assertTrue(validate(self.scheme).ok)
        bad = {**self.scheme, "variables": self.scheme["variables"] + [{"id": "x", "type": "text", "default": 5}]}
        self.assertFalse(validate(bad).ok)
        self.assertEqual(live.fill("Код: {codes}", self.scheme, {"codes": "4821"}), "Код: 4821")


class SchemeV10Tests(unittest.TestCase):
    """VERSION 10 rules, checked on the current schemes/zaselenie.json: passport -> «я на месте» (v11) -> full instruction
    -> payment (7 minutes) -> receipt check -> "Оплата получена" -> the bot waits for questions."""

    PAID = ["скинула чек", "оплатил, вот чек", "Оплатила", "я оплатил", "отправил чек об оплате",
            "всё оплачено, чек выше", "перевела деньги, держите чек", "готово, оплатил", "оплата прошла",
            "чек отправила", "вот чек", "перевёл остаток", "скинул доплату"]
    NOT_PAID = ["а сколько платить?", "оплачу позже", "как оплатить?", "куда переводить?", "когда заезд?",
                "ещё не перевёл остаток", "переведу остаток вечером"]
    # known gap: phrases a guest could plausibly send that the rules do not catch (keep, do not weaken the asserts)
    KNOWN_GAP = []                  # «перевёл остаток» was one: fixed in build_scheme_v10.py

    def setUp(self):
        self.scheme = json.loads(Path(__file__).resolve().parents[2].joinpath("schemes", "zaselenie.json")
                                 .read_text(encoding="utf-8"))
        self.data = {"nights": 2, "debt": 3000, "checkin": "Ключи в сейфе", "codes": "дверь 4821", "wifi": "w / 1"}

    def turn(self, session, data=None, **kw):
        return run_turn(self.scheme, session, data=self.data if data is None else data, **kw)

    def after_passport(self, data=None):
        data = self.data if data is None else data
        session = new_session(self.scheme, data=data)
        session["state"] = "new_state_43"
        out = self.turn(session, data=data, event="passport_reader_passed")
        self.assertNotIn("дверь 4821", " ".join(out["messages"]))                   # codes only on site
        return self.turn(out["session"], data=data, message="я на месте")

    def at_pay(self):
        out = self.after_passport()
        self.assertEqual(out["session"]["state"], "new_state_6")
        return out

    def at_retry(self):
        out = self.turn(self.at_pay()["session"], message="оплатил, вот чек")
        out = self.turn(out["session"], event="v10_receipt_bad")
        self.assertEqual(out["session"]["state"], "v10_receipt_retry")
        return out

    def assert_codes_before_payment(self, msgs):
        codes = [i for i, m in enumerate(msgs) if "дверь 4821" in m]
        pay = [i for i, m in enumerate(msgs) if "7 минут" in m]
        self.assertTrue(codes and pay, msgs)
        self.assertLess(codes[0], pay[0])
        self.assertFalse([m for m in msgs[:codes[0]] if "оплат" in m.lower()], msgs)   # no payment talk before

    def test_validates(self):
        self.assertTrue(validate(self.scheme).ok)

    def test_instruction_before_payment(self):
        out = self.after_passport()
        self.assert_codes_before_payment(out["messages"])
        self.assertEqual(out["session"]["state"], "new_state_6")

    def test_receipt_confirmed_good_to_go_then_questions(self):
        out = self.turn(self.at_pay()["session"], message="оплатил, вот чек")
        self.assertEqual(out["session"]["state"], "new_state_51")
        out = self.turn(out["session"], event="payment_confirmed")
        text = " ".join(out["messages"])
        self.assertIn("Оплата получена", text)
        self.assertNotIn("заселяться", text)                                  # then the bot just waits
        self.assertNotIn("вопрос", text)
        self.assertEqual(out["session"]["state"], "new_state_18")
        self.assertNotIn("дверь 4821", text)                                  # no second instruction
        self.assertNotIn("Инструкция по заселению", text)

    def test_receipt_fail_retry_then_admin(self):
        out = self.at_retry()
        self.assertIn("ещё раз", out["messages"][-1])
        out = self.turn(out["session"], message="вот новый чек")
        self.assertEqual(out["session"]["state"], "v10_receipt_check2")
        out = self.turn(out["session"], event="v10_receipt_bad_again")
        self.assertEqual(out["session"]["state"], "new_state_9")
        self.assertIn("[ADMIN:", " ".join(out["messages"]))

    def test_retry_second_receipt_passes(self):
        out = self.turn(self.at_retry()["session"], message="вот новый чек")
        out = self.turn(out["session"], event="payment_confirmed")
        self.assertEqual(out["messages"], ["Оплата получена, спасибо!"])
        self.assertEqual(out["session"]["state"], "new_state_18")

    def test_waits_quietly_until_a_question(self):
        out = self.turn(self.at_pay()["session"], message="оплатил, вот чек")
        out = self.turn(out["session"], event="payment_confirmed")
        for text in ("спасибо", "ок", "Хорошо, спасибо!", "понял", "👍"):
            res = self.turn(out["session"], message=text)
            self.assertEqual((res["messages"], res["session"]["state"]), ([], "new_state_18"), text)
            self.assertNotIn("silent", res["trace"])                          # the owner is not called for it
        res = self.turn(out["session"], message="есть вопрос")
        self.assertEqual(res["session"]["state"], "new_state_19")
        self.assertTrue(res["messages"])

    def test_timers_go_to_admin_state(self):
        self.assertEqual(self.turn(self.at_pay()["session"], event="payment_deadline")["session"]["state"],
                         "new_state_13")
        late = self.turn(self.at_retry()["session"], event="v10_receipt_retry_timeout")    # not new_state_13: the
        self.assertEqual(late["session"]["state"], "new_state_9")       # checks would start again (no retry limit)
        self.assertIn("[ADMIN:", late["messages"][0])
        timers = {t["in_state"]: t for t in self.scheme["timers"]}
        self.assertEqual(timers["v10_receipt_retry"]["after_seconds"], 1800)
        self.assertEqual(timers["v10_receipt_retry"]["event"], "v10_receipt_retry_timeout")
        self.assertIn("new_state_6", timers)

    def test_no_debt_path(self):
        data = {**self.data, "debt": 0}
        out = self.after_passport(data)
        self.assertIn("дверь 4821", " ".join(out["messages"]))
        self.assertEqual(out["session"]["state"], "v10_no_rest")
        self.assertNotIn("7 минут", " ".join(out["messages"]))
        out = self.turn(out["session"], data=data, event="payment_confirmed")
        self.assertEqual(out["messages"], [])
        self.assertEqual(out["session"]["state"], "new_state_18")

    def test_debt_unknown_goes_to_payment(self):
        data = {k: v for k, v in self.data.items() if k != "debt"}
        out = self.after_passport(data)
        self.assert_codes_before_payment(out["messages"])
        self.assertEqual(out["session"]["state"], "new_state_6")

    def test_one_night_asks_receipt_first(self):
        data = {**self.data, "nights": 1}
        session = new_session(self.scheme, data=data)
        session["state"] = "new_state_43"
        out = self.turn(session, data=data, event="passport_reader_passed")
        self.assertEqual(out["session"]["state"], "new_state_39")
        self.assertNotIn("дверь 4821", " ".join(out["messages"]))

    def test_review_states_have_both_arrows(self):
        reviews = [s for s in self.scheme["states"] if "review" in s]
        self.assertGreaterEqual(len(reviews), 12)
        for st in reviews:
            for key in ("pass", "fail"):
                self.assertTrue(any(t["from"] == st["id"] and t["event"] == st["review"][key]
                                    for t in self.scheme["transitions"]), (st["id"], key))

    def phrase_moves(self, state, phrase, image=None):
        out = self.at_pay() if state == "new_state_6" else self.at_retry()
        out = self.turn(out["session"], message=phrase, image=image)
        return out["session"]["state"]

    def test_payment_phrases_in_pay_and_retry(self):
        for phrase in self.PAID:
            with self.subTest(phrase=phrase):
                self.assertEqual(self.phrase_moves("new_state_6", phrase), "new_state_51", phrase)
                self.assertEqual(self.phrase_moves("v10_receipt_retry", phrase), "v10_receipt_check2", phrase)

    def test_photo_counts_as_payment(self):
        self.assertEqual(self.phrase_moves("new_state_6", "", PNG), "new_state_51")
        self.assertEqual(self.phrase_moves("v10_receipt_retry", "", PNG), "v10_receipt_check2")

    def test_not_payment_phrases(self):
        for phrase in self.NOT_PAID:
            self.assertNotIn(self.phrase_moves("new_state_6", phrase), ("new_state_51", "new_state_10"), phrase)
            self.assertNotIn(self.phrase_moves("v10_receipt_retry", phrase), ("v10_receipt_check2", "new_state_10"),
                             phrase)

    def test_admin_routes_never_send_the_instruction_twice(self):
        out = self.at_retry()
        out = self.turn(out["session"], message="вот чек", image=PNG)
        out = self.turn(out["session"], event="v10_receipt_bad_again")              # -> administrator
        self.assertEqual(out["session"]["state"], "new_state_9")
        steps = [t["event"] for t in self.scheme["transitions"] if t["from"] == "new_state_9"]
        for ev in [e for e in ("admin_resolved_payment", "admin_approved_passport") if e in steps]:
            res = self.turn(out["session"], event=ev)
            self.assertNotIn("дверь 4821", " ".join(res["messages"]), ev)

    def test_no_rest_has_the_owners_buttons(self):
        evs = {t["event"] for t in self.scheme["transitions"] if t["from"] == "v10_no_rest"}
        self.assertTrue({"payment_confirmed", "admin_resolved_extend", "manager_cancels", "guest_on_site"} <= evs)
        out = self.after_passport({**self.data, "debt": 0})
        out = self.turn(out["session"], event="payment_confirmed", data={**self.data, "debt": 0})
        text = " ".join(out["messages"])
        self.assertNotIn("Оплата получена", text)
        self.assertEqual(text, "")

    def test_known_gap_phrases_documented(self):
        # a plausible guest phrase the rules miss today; when it starts to pass, move it to PAID
        for phrase in self.KNOWN_GAP:
            self.assertEqual(self.phrase_moves("new_state_6", phrase), "new_state_6", phrase)



class SchemeV11Tests(unittest.TestCase):
    """VERSION 11 rules, checked on the current schemes/zaselenie.json: codes ONLY after the guest writes «я на месте» (2+ nights)."""

    def setUp(self):
        self.scheme = json.loads(Path(__file__).resolve().parents[2].joinpath("schemes", "zaselenie.json")
                                 .read_text(encoding="utf-8"))
        self.data = {"nights": 2, "debt": 3000, "checkin": "Ключи в сейфе", "codes": "дверь 4821", "wifi": "w / 1"}

    def turn(self, session, data=None, **kw):
        return run_turn(self.scheme, session, data=self.data if data is None else data, **kw)

    def after_passport(self, data=None, state="new_state_43", facts=None):
        data = self.data if data is None else data
        session = new_session(self.scheme, data=data)
        session["state"] = state
        if facts:
            session.setdefault("facts", {}).update(facts)
        return self.turn(session, data=data, event="passport_reader_passed")

    def text(self, out):
        return " ".join(out["messages"])

    def test_validates(self):
        self.assertTrue(validate(self.scheme).ok)

    def test_no_codes_after_passport_then_on_site(self):
        out = self.after_passport()
        self.assertNotIn("дверь 4821", self.text(out))
        self.assertNotIn("7 минут", self.text(out))
        self.assertEqual(out["session"]["state"], "v11_wait_onsite")
        out = self.turn(out["session"], message="я на месте")
        self.assertIn("дверь 4821", out["messages"][0])
        self.assertIn("7 минут", out["messages"][1])
        self.assertEqual(out["session"]["state"], "new_state_6")

    def test_on_site_during_passport_check(self):
        session = new_session(self.scheme, data=self.data)
        session["state"] = "new_state_43"
        out = self.turn(session, message="я на месте")
        self.assertEqual(out["session"]["state"], "new_state_43")
        self.assertNotIn("дверь 4821", self.text(out))
        self.assertTrue(out["session"]["facts"].get("arrival_confirmed"))
        out = self.turn(out["session"], event="passport_reader_passed")
        self.assertIn("дверь 4821", self.text(out))

    def test_early_receipt_then_on_site(self):
        out = self.after_passport()
        out = self.turn(out["session"], message="оплатил, вот чек")
        self.assertEqual(out["session"]["state"], "new_state_51")
        out = self.turn(out["session"], event="payment_confirmed")
        self.assertNotIn("дверь 4821", self.text(out))
        self.assertEqual(out["session"]["state"], "v11_wait_onsite_paid")
        out = self.turn(out["session"], message="я на месте")
        text = self.text(out)
        self.assertIn("дверь 4821", text)
        self.assertNotIn("7 минут", text)
        self.assertNotIn("Оплата получена", text)

    def test_admin_resolved_payment_no_codes_without_arrival(self):
        session = new_session(self.scheme, data=self.data)
        session["state"] = "new_state_9"
        out = self.turn(session, event="admin_resolved_payment")
        self.assertNotIn("дверь 4821", self.text(out))

    def test_one_night_after_passport(self):
        data = {**self.data, "nights": 1}
        out = self.after_passport(data)
        self.assertEqual(out["session"]["state"], "new_state_39")
        self.assertNotIn("дверь 4821", self.text(out))

    def test_no_debt_waits_for_arrival(self):
        data = {**self.data, "debt": 0}
        out = self.after_passport(data)
        self.assertNotIn("дверь 4821", self.text(out))
        out = self.turn(out["session"], data=data, message="я на месте")
        self.assertIn("дверь 4821", self.text(out))
        self.assertEqual(out["session"]["state"], "v10_no_rest")

    def test_instruction_only_entered_from_wait_onsite(self):
        for t in self.scheme["transitions"]:
            if t["to"] == "v9_instruction":
                self.assertTrue(t["from"] == "v11_wait_onsite" or t["id"] == "v11_36_onsite", t["id"])


class SchemeV12Tests(unittest.TestCase):
    """VERSION 12 rules, checked on the current schemes/zaselenie.json: the owner's rules, no emoji, address line."""

    SCHEMES = Path(__file__).resolve().parents[2] / "schemes"

    def setUp(self):
        self.scheme = json.loads(self.SCHEMES.joinpath("zaselenie.json").read_text(encoding="utf-8"))

    def guest_texts(self):
        for st in self.scheme["states"]:
            if st.get("say"):
                yield st["id"], st["say"]
        for t in self.scheme["transitions"]:
            if t.get("say"):
                yield t["id"], t["say"]
        yield "fallback", self.scheme["fallback_message"]

    def test_validates(self):
        self.assertTrue(validate(self.scheme).ok)

    def test_owner_rules_in_ai_instructions(self):
        ai = self.scheme["ai_instructions"]
        for part in ("=== ПРАВИЛА ВЛАДЕЛЬЦА", "выезд до 11:00", "{admin_phone}", "{payment_method}", "{deposit}",
                     "{work_hours}", "[ADMIN: ранний заезд]", "Условия отмены гостю не рассказывай"):
            self.assertIn(part, ai)
        for old in ("Залог (если он есть)", "не придумывай сумму, позови администратора. Предоплата",
                    "Бесплатная отмена: смотри данные брони"):
            self.assertNotIn(old, ai)

    def test_no_emoji_no_midchat_greeting_no_noon_checkout(self):
        import re
        emoji = re.compile("[\u2600-\u27bf\u2b00-\u2bff\U0001F000-\U0001FFFF\ufe0f]")
        first = {"t1", "v5_t1_off", "v5_t1_unknown"}
        for tid, text in self.guest_texts():
            self.assertIsNone(emoji.search(text), tid)
            self.assertNotIn("12:00", text, tid)
            if tid not in first:
                self.assertIsNone(re.search("здравствуйте|добрый (день|вечер)|доброе утро|привет", text, re.I), tid)

    def test_address_line_and_variables(self):
        ids = {v["id"]: v for v in self.scheme["variables"]}
        self.assertEqual(ids["address_line"]["type"], "text")
        self.assertEqual(ids["address_line"]["default"], "")
        states = {s["id"]: s for s in self.scheme["states"]}
        for sid, tail in (("waiting_for_passprot", "когда проверим паспорт и вы будете на месте."),
                          ("new_state_5", "когда проверим паспорт и оплату и вы будете на месте.")):
            say = states[sid]["say"]
            self.assertIn("{address_line} Код от ключницы пришлём", say)
            self.assertTrue(say.rstrip().endswith("Код от ключницы пришлём, " + tail), sid)
        data = {"nights": 2, "address_line": "Адрес: ул. Тверская, 1, этаж 5."}
        session = new_session(self.scheme, data=data)
        session["state"] = "new_state_12"
        out = run_turn(self.scheme, session, data=data, event="passport_requested")
        text = " ".join(out["messages"])
        self.assertIn("Адрес: ул. Тверская, 1, этаж 5.", text)
        self.assertNotIn("{", text)
