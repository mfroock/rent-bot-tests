"""Notes about the answers. From rent_workflow_studio:  python -m unittest workflow_builder.tests.test_answer_notes"""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from workflow_builder import answer_notes
from workflow_builder.server import serve


class Notes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.file = self.dir / "notes" / "answer_notes.json"
        srv = serve("127.0.0.1", 0, self.dir, None, 1, use_langgraph=False)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(self, path, body=None, headers=None):
        req = urllib.request.Request(self.url + path, data=None if body is None else json.dumps(body).encode(),
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def test_add_change_delete(self):
        self.assertEqual(self.call("/notes"), (200, {"notes": []}))
        status, out = self.call("/notes", {"answer": "Не понял", "better": "Здравствуйте! Чем помочь?", "by": "ai", "guest": "Привет"})
        self.assertEqual((status, out["note"]["by"]), (200, "ai"))
        nid = out["note"]["id"]
        self.call("/notes", {"id": nid, "better": "Добрый день!", "comment": "короче", "answer": "ignored"})
        note = self.call("/notes")[1]["notes"][0]
        self.assertEqual((note["better"], note["comment"], note["answer"]), ("Добрый день!", "короче", "Не понял"))
        self.assertEqual(self.call("/schemes")[1], {"schemes": []})          # the notes file is not a scheme
        self.assertEqual(self.call("/notes/delete", {"id": nid})[0], 200)
        self.assertEqual(self.call("/notes")[1]["notes"], [])
        self.assertEqual(self.call("/notes/delete", {"id": nid})[0], 400)

    def test_refused(self):
        for body in ({"answer": "x"}, {"better": "x"}, {"answer": "x", "better": 5}, {"answer": "x", "better": "a" * 4001},
                     {"id": "no", "better": "x"}):
            self.assertEqual(self.call("/notes", body)[0], 400, body)
        self.assertEqual(self.call("/notes", {"answer": "x", "better": "y"}, {"Origin": "http://evil.example"})[0], 403)
        self.assertFalse(self.file.exists())

    def test_damaged_file_is_kept(self):
        self.file.parent.mkdir()
        self.file.write_text("{broken", encoding="utf-8")
        self.assertEqual(self.call("/notes", {"answer": "x", "better": "y"})[0], 400)
        self.assertEqual(self.file.read_text(encoding="utf-8"), "{broken")
        with self.assertRaises(answer_notes.NoteError):
            answer_notes.load(self.file)


if __name__ == "__main__":
    unittest.main()
