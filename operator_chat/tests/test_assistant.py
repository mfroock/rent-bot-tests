"""Qwen as the owner's helper: prompt -> changes (all or nothing), rollback, deletes only after the owner says yes,
the API description (Swagger tab) and the MCP server. Qwen is a fake here: no Ollama needed."""
from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request

from inbox import mcp, openapi
from inbox.assistant import Assistant, AssistantError, NeedsConfirm, parse_json
from inbox.server import serve

from tests.test_inbox import Base


class FakeQwen:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def complete(self, messages):
        self.asked.append(messages)
        a = self.answers.pop(0)
        return a if isinstance(a, str) else json.dumps(a, ensure_ascii=False)


class AssistantTests(Base):
    def setUp(self):
        super().setUp()
        self.apts = self.engine.apartments
        self.a = self.apts.create({"name": "Ленина 17", "address": "ул. Ленина, 17", "rules": "Не курить",
                                   "avito_item_ids": ["111"]})
        self.b = self.apts.create({"name": "Мира 5", "address": "пр. Мира, 5"})

    def helper(self, *answers):
        return Assistant(self.apts, FakeQwen(*answers), self.tmp)

    def test_prompt_adds_and_changes_and_keeps_a_rollback_copy(self):
        q = self.helper({"answer": "Готово", "operations": [
            {"op": "create", "fields": {"name": "Садовая 3", "wifi": "Home / 12345678"}},
            {"op": "update_all", "append": {"rules": "Тишина после 23:00"}}]})
        out = q.plan("Добавь Садовая 3 и тишину после 23 во все")
        self.assertEqual(out["answer"], "Готово")
        self.assertIsNone(out["pending"])
        names = [a["name"] for a in self.apts.all()]
        self.assertEqual(names, ["Ленина 17", "Мира 5", "Садовая 3"])
        rules = {a["name"]: a["rules"] for a in self.apts.all()}
        self.assertEqual(rules["Ленина 17"], "Не курить\nТишина после 23:00")
        self.assertEqual(rules["Мира 5"], "Тишина после 23:00")
        # rollback brings the two apartments back exactly, and the rollback itself can be undone
        hist = q.history.list()
        self.assertEqual(len(hist), 1)
        with self.assertRaises(NeedsConfirm) as ctx:            # Садовая 3 would disappear: the owner must say yes
            q.rollback(hist[0]["id"])
        self.assertEqual([a["name"] for a in ctx.exception.removes], ["Садовая 3"])
        self.assertEqual(len(self.apts.all()), 3)
        q.rollback(hist[0]["id"], confirm_removes=True)
        self.assertEqual([a["name"] for a in self.apts.all()], ["Ленина 17", "Мира 5"])
        self.assertEqual(self.apts.find(self.a["id"])["rules"], "Не курить")
        undo = q.history.list()[0]
        self.assertEqual(undo["source"], "rollback")
        q.rollback(undo["id"])
        self.assertEqual(len(self.apts.all()), 3)

    def test_one_bad_operation_changes_nothing(self):
        bad_plans = [
            [{"op": "update", "id": self.a["id"], "fields": {"rules": "x"}}, {"op": "update", "id": "nope", "fields": {}}],
            [{"op": "update", "id": self.a["id"], "fields": {"price": 5000}}],                    # invented field
            [{"op": "create", "fields": {"name": "X", "avito_item_ids": ["111"]}}],             # item on another apt
            [{"op": "update_all", "fields": {"name": "Same"}}],
            [{"op": "explode"}],
            [{"op": "delete", "id": [1]}], [{"op": "update", "id": {}}], [{"op": "update_all", "ids": [[1]]}],
        ]
        before = self.apts.get()
        for ops in bad_plans:
            with self.subTest(ops=ops):
                with self.assertRaises(AssistantError):
                    self.helper().run_ops(ops)
                self.assertEqual(self.apts.get(), before)
        self.assertEqual(self.helper().history.list(), [])

    def test_delete_never_happens_without_the_owner(self):
        q = self.helper({"answer": "Удалю Мира 5", "operations": [{"op": "delete", "id": self.b["id"]},
                                                                  {"op": "update", "id": self.a["id"], "fields": {"parking": "Двор"}}]})
        out = q.plan("Удали Мира 5 и поставь парковку")
        self.assertEqual(len(self.apts.all()), 2, "nothing deleted by the prompt")
        self.assertEqual(self.apts.find(self.a["id"])["parking"], "Двор")
        pending = out["pending"]
        self.assertEqual(pending["apartments"], [{"id": self.b["id"], "name": "Мира 5"}])
        self.assertEqual(q.pending()[0]["id"], pending["id"])
        q.decide(pending["id"], approve=False)                       # Deny
        self.assertEqual(len(self.apts.all()), 2)
        self.assertEqual(q.pending(), [])
        with self.assertRaises(AssistantError):
            q.decide(pending["id"], approve=True)                    # already decided
        p2 = q.run_ops([{"op": "delete", "id": self.b["id"]}], "удали", "mcp")["pending"]
        res = q.decide(p2["id"], approve=True)                       # Confirm
        self.assertEqual(res["deleted"], [{"id": self.b["id"], "name": "Мира 5"}])
        self.assertEqual([a["name"] for a in self.apts.all()], ["Ленина 17"])
        q.rollback(res["snapshot"])                                  # and a confirmed delete can be rolled back
        self.assertEqual(len(self.apts.all()), 2)

    def test_failed_save_keeps_the_delete_request(self):
        q = self.helper()
        p = q.run_ops([{"op": "delete", "id": self.b["id"]}])["pending"]
        self.apts.update(self.b["id"], {"name": "Мира 5 (новое имя)"})
        self.assertEqual(q.pending()[0]["apartments"][0]["name"], "Мира 5 (новое имя)", "today's name is shown")
        from unittest import mock
        with mock.patch.object(self.apts, "_save", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                q.decide(p["id"], approve=True)
        self.assertEqual(len(q.pending()), 1, "still waiting for the owner")
        q.decide(p["id"], approve=True)
        self.assertEqual(len(self.apts.all()), 1)

    def test_damaged_rollback_file(self):
        q = self.helper()
        q.run_ops([{"op": "update", "id": self.a["id"], "fields": {"parking": "x"}}])
        snap = q.history.list()[0]["id"]
        (q.history.folder / (snap + ".json")).write_text("[1, 2]", encoding="utf-8")
        self.assertEqual(q.history.list(), [])
        with self.assertRaises(AssistantError):
            q.rollback(snap)
        with self.assertRaises(AssistantError):
            q.rollback("../../etc/passwd")

    def test_emptying_a_filled_field_is_warned(self):
        out = self.helper().run_ops([{"op": "update", "id": self.a["id"], "fields": {"rules": ""}}])
        self.assertEqual(out["warnings"], ["Ленина 17: rules is now empty"])

    def test_bad_json_is_retried_once_then_refused(self):
        q = self.helper("Sure! I will do it.", "<think>hmm</think>```json\n{\"answer\": \"ok\", \"operations\": []}\n```")
        self.assertEqual(q.plan("что у меня есть?")["answer"], "ok")
        self.assertIn("could not be used", q.client.asked[1][1]["content"])
        with self.assertRaises(AssistantError):
            self.helper("no json", "still none").plan("x")

    def test_prompt_shows_qwen_the_data_and_the_rules(self):
        q = self.helper({"answer": "", "operations": []})
        q.plan("привет")
        system = q.client.asked[0][0]["content"]
        self.assertIn(self.a["id"], system)
        self.assertIn("never invent", system)
        self.assertIn("cannot delete", system)

    def test_parse_json(self):
        self.assertEqual(parse_json('text {"a": 1} text'), {"a": 1})
        for bad in ("", "[1]", "{bad}"):
            with self.assertRaises(AssistantError):
                parse_json(bad)


class AssistantHttpTests(Base):
    def setUp(self):
        super().setUp()
        self.engine.client = FakeQwen("Да: POST /api/chats/{id}/send")
        self.server = serve(self.engine, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def call(self, path, body=None, method=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read().decode()
                return r.status, json.loads(raw) if "json" in r.headers.get("Content-Type", "") else raw
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode() or "null")

    def test_api_tab_and_spec(self):
        for path in ("/api-docs", "/ui/api.js", "/ui/qwen.js"):
            self.assertEqual(self.call(path)[0], 200, path)
        status, spec = self.call("/api/openapi.json")
        self.assertEqual(status, 200)
        self.assertEqual(spec["openapi"], "3.0.3")
        self.assertIn("/api/assistant/apartments", spec["paths"])
        self.assertIn("X-Owner-Password", json.dumps(spec["components"]))

    def test_every_documented_route_exists(self):
        """No method in Swagger that the server does not answer (404 'not found' = missing route)."""
        for method, path, *_ in openapi.ROUTES:
            if path.startswith("/api/events") or path.startswith("/webhook/whatsapp"):
                continue
            real = re.sub(r"\{(id|apt_id|pending_id|review_id|channel)\}", lambda m: {"id": "999", "apt_id": "nope",
                          "pending_id": "0123456789ab", "review_id": "0123456789ab", "channel": "site"}[m.group(1)], path)
            body = {} if method in ("post", "put", "delete") else None
            status, d = self.call(real, body, method.upper())
            with self.subTest(route=f"{method} {path}"):
                self.assertFalse(status == 404 and d == {"error": "not found"}, (status, d))

    def test_ask_api_and_prompt_over_http(self):
        status, d = self.call("/api/assistant/ask-api", {"question": "Можно ли написать гостю?"})
        self.assertEqual((status, d["answer"]), (200, "Да: POST /api/chats/{id}/send"))
        system = self.engine.client.asked[0][0]["content"]
        self.assertIn("POST /api/chats/{id}/send", system)
        self.engine.client.answers.append({"answer": "ok", "operations": [{"op": "create", "fields": {"name": "Новая"}}]})
        status, d = self.call("/api/assistant/apartments", {"prompt": "Добавь Новая"})
        self.assertEqual(status, 200, d)
        self.assertEqual(d["applied"][0]["name"], "Новая")
        status, h = self.call("/api/assistant/history")
        self.assertEqual(len(h["history"]), 1)
        status, d = self.call("/api/assistant/rollback", {"snapshot": h["history"][0]["id"]})
        self.assertEqual((status, [a["name"] for a in d["removes"]]), (409, ["Новая"]))
        status, d = self.call("/api/assistant/rollback", {"snapshot": h["history"][0]["id"], "confirm_removes": True})
        self.assertEqual(status, 200, d)
        self.assertEqual(self.engine.apartments.all(), [])
        self.assertEqual(self.call("/api/assistant/ops", {"ops": [{"op": "delete", "id": [1]}]})[0], 400)

    def test_owner_password_protects_changes_but_not_questions(self):
        self.config.update({"owner": {"password": "pw"}})
        self.assertEqual(self.call("/api/assistant/history")[0], 401)
        self.assertEqual(self.call("/api/assistant/ops", {"ops": []})[0], 401)
        self.assertEqual(self.call("/api/assistant/history", headers={"X-Owner-Password": "pw"})[0], 200)
        self.assertEqual(self.call("/api/assistant/ask-api", {"question": "?"})[0], 200)

    def test_mcp_tools_through_the_running_app(self):
        inbox = mcp.Inbox(self.url, "")
        tools = {t["name"] for t in mcp.handle({"id": 1, "method": "tools/list"}, inbox)["result"]["tools"]}
        self.assertIn("delete_apartments", tools)
        self.assertNotIn("rollback", tools, "rollback can remove apartments: only the owner, in the Owner page")
        r = mcp.call_tool(inbox, "change_apartments", {"ops": [{"op": "create", "fields": {"name": "MCP 1"}}]})
        apt_id = r["applied"][0]["id"]
        self.assertEqual(mcp.call_tool(inbox, "list_apartments", {})["count"], 1)
        with self.assertRaises(mcp.InboxError):
            mcp.call_tool(inbox, "change_apartments", {"ops": [{"op": "delete", "id": apt_id}]})
        r = mcp.call_tool(inbox, "delete_apartments", {"ids": [apt_id]})
        self.assertEqual(r["deleted"], [])
        self.assertEqual(mcp.call_tool(inbox, "list_apartments", {})["count"], 1, "waits for the owner")
        status, p = self.call("/api/assistant/pending")
        self.assertEqual(p["pending"][0]["source"], "mcp")
        self.assertEqual(self.call(f"/api/assistant/pending/{p['pending'][0]['id']}", {"approve": True})[0], 200)
        self.assertEqual(mcp.call_tool(inbox, "list_apartments", {})["count"], 0)
        found = mcp.call_tool(inbox, "api_methods", {"search": "send"})["methods"]
        self.assertTrue(any(m["path"] == "/api/chats/{id}/send" for m in found))
        err = mcp.handle({"id": 2, "method": "tools/call", "params": {"name": "get_apartment", "arguments": {"id": "x"}}}, inbox)
        self.assertTrue(err["result"]["isError"])
