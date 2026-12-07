"""setup_all.py (setup.bat): carrying files over from an older version, settings.bat, .env reading, a dry run."""
import importlib.util
import io
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]


def load_setup():
    spec = importlib.util.spec_from_file_location("setup_all_under_test", ROOT / "setup_all.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.s = load_setup()
        self.tmp = Path(tempfile.mkdtemp())
        self.new = self.tmp / "new"
        self.new.mkdir()
        shutil.copy(ROOT / "settings.example.bat", self.new / "settings.example.bat")
        self.s.HERE = self.new
        self.s.results.clear()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def quiet(self, fn, *a):
        with redirect_stdout(io.StringIO()) as out:
            fn(*a)
        return out.getvalue()

    def test_settings_bat_is_made_once_and_never_overwritten(self):
        r = self.s.Runner(yes=True, dry=False)
        self.quiet(self.s.settings, r)
        target = self.new / "settings.bat"
        self.assertTrue(target.is_file())
        target.write_text("set PASSPORTS_DIR=C:\\mine\n", encoding="utf-8")
        self.quiet(self.s.settings, r)
        self.assertEqual(target.read_text(encoding="utf-8"), "set PASSPORTS_DIR=C:\\mine\n")
        self.assertEqual([x[1] for x in self.s.results], ["FIXED", "OK"])

    def test_settings_example_has_no_active_lines_and_no_pipes(self):
        text = (ROOT / "settings.example.bat").read_text(encoding="utf-8")
        active = [ln for ln in text.splitlines() if ln.strip() and not ln.lower().startswith(("rem", "@echo"))]
        self.assertEqual(active, [])                    # every option is commented out: defaults until you change it
        self.assertNotIn("|", text)                     # cmd may read | even in a rem line

    def test_carry_over_copies_settings_chats_and_tests(self):
        old = self.tmp / "old"
        for rel, content in (("operator_chat/.env", "AVITO_CLIENT_ID=abc"), ("operator_chat/config.json", "{}"),
                             ("operator_chat/data/inbox.db", "db"), ("rc-bot/.env", "RC_LOGIN=me"),
                             ("settings.bat", "set X=1"), ("passport_analyzer/test_passports/p.jpg", "img"),
                             ("passport_analyzer/ground_truth.json", "{}"), ("operator_chat/inbox/server.py", "old code")):
            (old / rel).parent.mkdir(parents=True, exist_ok=True)
            (old / rel).write_text(content, encoding="utf-8")
        self.quiet(self.s.carry_over, self.s.Runner(yes=True, dry=False), old)
        self.assertEqual((self.new / "operator_chat/.env").read_text(encoding="utf-8"), "AVITO_CLIENT_ID=abc")
        self.assertTrue((self.new / "operator_chat/data/inbox.db").is_file())
        self.assertTrue((self.new / "passport_analyzer/test_passports/p.jpg").is_file())
        self.assertFalse((self.new / "operator_chat/inbox/server.py").exists())      # code is never carried over
        self.assertEqual(self.s.results[-1][:2], ("carry", "OK"))

    def test_carry_over_refuses_a_folder_that_is_not_the_bot(self):
        self.quiet(self.s.carry_over, self.s.Runner(yes=True, dry=False), self.tmp / "nothing")
        self.assertEqual(self.s.results[-1][:2], ("carry", "FAILED"))

    def test_env_value(self):
        env = self.tmp / ".env"
        env.write_text("# c\nOLLAMA_BASE_URL=http://10.0.0.5:11434  # where Ollama runs\nX=\n", encoding="utf-8")
        self.assertEqual(self.s.env_value(env, "OLLAMA_BASE_URL"), "http://10.0.0.5:11434")
        self.assertEqual(self.s.env_value(env, "X"), "")
        self.assertEqual(self.s.env_value(self.tmp / "missing", "X"), "")

    def test_dry_run_changes_nothing(self):
        with mock.patch.object(self.s.sys, "version_info", (3, 12, 0)), \
                mock.patch.object(self.s.urllib.request, "urlopen", side_effect=OSError("no ollama")):
            out = io.StringIO()
            with redirect_stdout(out):
                self.s.main(["--dry-run", "--only", "settings", "--only", "receipts", "--only", "checks"])
        self.assertIn("== Summary", out.getvalue())
        self.assertFalse((self.new / "settings.bat").exists())
        self.assertFalse((self.new / "receipt_analyzer").exists())

    def test_old_python_is_refused(self):
        with mock.patch.object(self.s.sys, "version_info", (3, 9, 0)):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(self.s.main([]), 1)
        self.assertIn("python.org", out.getvalue())

    def test_has_modules(self):
        import sys
        self.assertEqual(self.s.has_modules(Path(sys.executable), ["json", "no_such_mod_xyz"]), ["no_such_mod_xyz"])
        self.assertEqual(self.s.has_modules(Path("/nonexistent/python"), ["json"]), ["json"])


if __name__ == "__main__":
    unittest.main()
