"""ai_send "approve": the bot's replies wait as a draft.  Run: python3 -m unittest tests.test_drafts -v"""
import json
import unittest

from tests.test_audit_fixes import ServerBase

HELLO = "Здравствуйте, хочу снять квартиру"


class DraftBase(ServerBase):
    def approve_chat(self, text=HELLO):
        self.config.update({"ai_send": "approve"})
        chat = self.guest(text)
        return chat["id"]

    def history(self, cid):
        return json.dumps((self.store.session(cid) or {}).get("history", []), ensure_ascii=False)

    def senders(self, cid):
        return [m["sender"] for m in self.store.messages(cid)]

    def post(self, cid, body):
        status, raw = self.call(f"/api/chats/{cid}/draft", body)
        return status, json.loads(raw)


class DraftEngineTests(DraftBase):
    def test_direct_mode_is_unchanged(self):
        self.assertEqual(self.config.get()["ai_send"], "direct")
        chat = self.guest(HELLO)
        self.assertTrue(self.sent)                                   # delivered at once
        self.assertIn("bot", self.senders(chat["id"]))
        self.assertEqual(self.engine.draft(chat["id"]), [])
        self.assertNotIn("draft", self.kinds())

    def test_approve_mode_holds_the_reply(self):
        cid = self.approve_chat()
        self.assertEqual(self.sent, [])                              # nothing reached the guest
        self.assertNotIn("bot", self.senders(cid))
        draft = self.engine.draft(cid)
        self.assertTrue(draft)
        self.assertTrue(all(d["text"].strip() and d["by"] in ("bot", "ai") for d in draft))
        self.assertIn("draft", self.kinds())
        self.assertEqual(self.engine.chat_view(cid)["draft"], draft)

    def test_history_does_not_contain_the_unsent_draft(self):
        cid = self.approve_chat()
        history = self.history(cid)
        for d in self.engine.draft(cid):
            self.assertNotIn(d["text"], history)
        self.assertIn("хочу снять", history)                         # the guest's line is still there

    def test_send_as_is(self):
        cid = self.approve_chat()
        draft = self.engine.draft(cid)
        view = self.engine.send_draft(cid)
        self.assertEqual([s[2] for s in self.sent], [d["text"] for d in draft])
        self.assertEqual(self.engine.draft(cid), [])
        self.assertEqual(view["draft"], [])
        msgs = [m for m in self.store.messages(cid) if m["sender"] != "client"]
        self.assertEqual([m["sender"] for m in msgs], [d["by"] for d in draft])    # the original author is kept
        history = self.history(cid)
        for d in draft:
            self.assertIn(d["text"], history)                        # now the AI has said it

    def test_send_edited_goes_as_manager(self):
        cid = self.approve_chat()
        n = len(self.engine.draft(cid))
        edited = ["Мой текст %d" % i for i in range(n)]
        self.engine.send_draft(cid, edited)
        self.assertEqual([s[2] for s in self.sent], edited)
        out = [m for m in self.store.messages(cid) if m["sender"] != "client"]
        self.assertEqual([m["sender"] for m in out], ["manager"] * n)
        self.assertIn(edited[0], self.history(cid))

    def test_edited_mixed_keeps_author_of_unchanged(self):
        cid = self.approve_chat()
        draft = self.engine.draft(cid)
        texts = [d["text"] for d in draft]
        texts[0] = "Только это изменено"
        self.engine.send_draft(cid, texts)
        out = [m for m in self.store.messages(cid) if m["sender"] != "client"]
        self.assertEqual(out[0]["sender"], "manager")
        for m, d in zip(out[1:], draft[1:]):
            self.assertEqual(m["sender"], d["by"])

    def test_empty_edited_text_is_skipped(self):
        cid = self.approve_chat()
        n = len(self.engine.draft(cid))
        texts = ["   "] + ["Вот так"] * (n - 1)
        self.engine.send_draft(cid, texts)
        self.assertEqual(len(self.sent), n - 1)
        self.assertEqual(self.engine.draft(cid), [])

    def test_length_mismatch_keeps_the_draft(self):
        cid = self.approve_chat()
        draft = self.engine.draft(cid)
        with self.assertRaises(ValueError):
            self.engine.send_draft(cid, ["a"] * (len(draft) + 1))
        self.assertEqual(self.engine.draft(cid), draft)
        self.assertEqual(self.sent, [])

    def test_send_without_a_draft_is_an_error(self):
        chat = self.guest(HELLO)                                     # direct mode: no draft
        with self.assertRaises(ValueError):
            self.engine.send_draft(chat["id"])

    def test_discard_adds_a_note_and_sends_nothing(self):
        cid = self.approve_chat()
        draft = self.engine.draft(cid)
        out = self.engine.discard_draft(cid)
        self.assertEqual(out["texts"], [d["text"] for d in draft])
        self.assertEqual(self.engine.draft(cid), [])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.store.chat(cid)["mode"], "ai")
        notes = [m for m in self.store.messages(cid) if m["sender"] == "note"]
        self.assertTrue(any(draft[0]["text"] in m["text"] for m in notes))

    def test_takeover_sets_manager_and_returns_texts(self):
        cid = self.approve_chat()
        draft = self.engine.draft(cid)
        out = self.engine.discard_draft(cid, take_over=True)
        self.assertEqual(out["texts"], [d["text"] for d in draft])
        self.assertEqual(self.store.chat(cid)["mode"], "manager")
        self.assertEqual(self.engine.draft(cid), [])
        self.assertEqual(self.sent, [])

    def test_plain_take_over_drops_the_draft_with_a_note(self):
        cid = self.approve_chat()
        text = self.engine.draft(cid)[0]["text"]
        self.engine.set_mode(cid, "manager")
        self.assertEqual(self.engine.draft(cid), [])
        notes = [m["text"] for m in self.store.messages(cid) if m["sender"] == "note"]
        self.assertTrue(any(text in n for n in notes))
        self.assertEqual(self.sent, [])

    def test_draft_after_takeover_becomes_a_note(self):
        cid = self.approve_chat()
        self.engine.set_mode(cid, "manager")
        self.engine.add_draft(self.store.chat(cid), "bot", ["late reply"])
        self.assertEqual(self.engine.draft(cid), [])
        self.assertTrue(any("late reply" in m["text"] for m in self.store.messages(cid) if m["sender"] == "note"))

    def test_restart_scenario_clears_the_draft(self):
        cid = self.approve_chat()
        self.assertTrue(self.engine.draft(cid))
        self.engine.restart_scenario(cid)
        self.assertEqual(self.engine.draft(cid), [])

    def test_add_draft_directly_stores_meta_and_notifies(self):
        chat = self.guest(HELLO)                                     # direct mode, no draft yet
        self.engine.add_draft(chat, "bot", ["один", "  ", "два"])
        self.assertEqual(json.loads(self.store.meta(f"draft:{chat['id']}")),
                         [{"text": "один", "by": "bot"}, {"text": "два", "by": "bot"}])
        self.assertEqual(self.kinds().count("draft"), 1)


class DraftConfigAndHttpTests(DraftBase):
    def test_config_validation(self):
        with self.assertRaises(ValueError):
            self.config.update({"ai_send": "sometimes"})
        self.assertEqual(self.config.get()["ai_send"], "direct")
        self.config.update({"ai_send": "approve"})
        self.assertEqual(self.config.get()["ai_send"], "approve")

    def test_http_send_edit_discard_takeover(self):
        cid = self.approve_chat()
        n = len(self.engine.draft(cid))
        view = self.engine.chat_view(cid)
        self.assertEqual(len(view["draft"]), n)
        status, body = self.post(cid, {"action": "send", "texts": ["bad"] * (n + 1)})
        self.assertEqual(status, 409, body)
        self.assertEqual(len(self.engine.draft(cid)), n)             # kept
        status, body = self.post(cid, {"action": "send", "texts": ["Правка"] * n})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["chat"]["draft"], [])
        self.assertEqual([s[2] for s in self.sent], ["Правка"] * n)
        status, _ = self.post(cid, {"action": "send"})               # nothing left
        self.assertEqual(status, 409)

    def test_http_discard_and_takeover(self):
        cid = self.approve_chat()
        status, body = self.post(cid, {"action": "discard"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["texts"])
        self.assertEqual(body["chat"]["draft"], [])
        self.assertEqual(body["chat"]["mode"], "ai")
        cid2 = self.guest("хочу снять квартиру", ext="200")["id"]
        self.assertTrue(self.engine.draft(cid2))
        status, body = self.post(cid2, {"action": "takeover"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["chat"]["mode"], "manager")
        self.assertTrue(body["texts"])

    def test_http_bad_action(self):
        cid = self.approve_chat()
        self.assertEqual(self.post(cid, {"action": "explode"})[0], 400)
        self.assertEqual(self.post(cid, {})[0], 400)
        self.assertTrue(self.engine.draft(cid))


if __name__ == "__main__":
    unittest.main()
