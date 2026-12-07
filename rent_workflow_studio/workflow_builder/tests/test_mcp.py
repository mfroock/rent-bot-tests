import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEME = ROOT / "workflow_builder" / "templates" / "apartment_checkin.json"


class McpTests(unittest.TestCase):
    def test_session(self):
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.Popen([sys.executable, "-m", "workflow_builder", "mcp", str(SCHEME), "--store", str(Path(d) / "c.json")],
                                 cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
            n = [0]

            def rpc(method, params=None, notify=False):
                msg = {"jsonrpc": "2.0", "method": method}
                if params is not None:
                    msg["params"] = params
                if not notify:
                    n[0] += 1; msg["id"] = n[0]
                p.stdin.write(json.dumps(msg) + "\n"); p.stdin.flush()
                return None if notify else json.loads(p.stdout.readline())

            def tool(name, **args):
                r = rpc("tools/call", {"name": name, "arguments": args})["result"]
                return r.get("isError", False), json.loads(r["content"][0]["text"]) if not r.get("isError") else r["content"][0]["text"]

            try:
                self.assertEqual(rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})["result"]["serverInfo"]["name"], "workflow")
                rpc("notifications/initialized", notify=True)
                names = [t["name"] for t in rpc("tools/list")["result"]["tools"]]
                self.assertIn("fire_event", names)
                err, desc = tool("describe_workflow"); self.assertFalse(err); self.assertTrue(desc["events"])
                err, st = tool("start_case", case_id="b1"); self.assertFalse(err); self.assertEqual(st["state"], "created")
                err, msg = tool("fire_event", case_id="b1", event_id="payment_confirmed"); self.assertTrue(err); self.assertIn("not allowed", msg)
                err, r = tool("fire_event", case_id="b1", event_id="booking_ready"); self.assertFalse(err)
                self.assertEqual(tool("get_state", case_id="b1")[1]["state"], r["to"])
                err, msg = tool("fire_event", case_id="nope", event_id="x"); self.assertTrue(err)
                self.assertEqual(tool("start_case", case_id="b1")[0], True)
                self.assertEqual(tool("list_cases")[1]["cases"]["b1"], r["to"])
            finally:
                p.stdin.close(); p.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
