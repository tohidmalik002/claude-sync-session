"""/sync-session update, with a stand-in for the Claude Code command line."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import claude_sync  # noqa: E402

FAKE_CLI = '''import json, pathlib, sys
home = pathlib.Path(sys.argv[1])
log = home / "calls.txt"
with open(log, "a") as f:
    f.write(" ".join(sys.argv[2:]) + chr(10))
if sys.argv[2:4] == ["plugin", "update"]:
    new = home / ".claude/plugins/cache/mkt/session-sync/0.2.0"
    (new / "core").mkdir(parents=True)
    (new / "core/claude_sync.py").write_text("")
    (home / ".claude/plugins/installed_plugins.json").write_text(json.dumps(
        {"version": 2, "plugins": {"session-sync@mkt": [{"installPath": str(new), "version": "0.2.0"}]}}))
    print("updated from 0.1.0 to 0.2.0")
'''


class Update(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        self.old = self.home / ".claude/plugins/cache/mkt/session-sync/0.1.0"
        self.old.mkdir(parents=True)
        (self.home / ".claude/plugins/installed_plugins.json").write_text(json.dumps(
            {"version": 2, "plugins": {"session-sync@mkt": [{"installPath": str(self.old), "version": "0.1.0"}]}}))
        fake = self.home / "fake_claude.py"
        fake.write_text(FAKE_CLI)
        sync_home = self.home / "sync-home"
        sync_home.mkdir()
        (sync_home / "config.json").write_text(json.dumps({"device": "pc-1", "plugin_root": str(self.old)}))
        self.patches = [mock.patch.object(claude_sync, "HOME", self.home),
                        mock.patch.object(claude_sync, "PLUGIN_ROOT", self.old),
                        mock.patch.object(claude_sync, "claude_cli", lambda: [sys.executable, str(fake), str(self.home)]),
                        mock.patch.dict("os.environ", {"SESSION_SYNC_HOME": str(sync_home)})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_updates_and_moves_background_task(self):
        out = claude_sync.cmd_update(None, [])
        self.assertIn("updated from 0.1.0 to 0.2.0", out)
        calls = (self.home / "calls.txt").read_text().splitlines()
        self.assertEqual(calls, ["plugin marketplace update mkt", "plugin update session-sync@mkt"])
        cfg = json.loads((self.home / "sync-home" / "config.json").read_text())
        self.assertTrue(cfg["plugin_root"].endswith("0.2.0"))

    def test_development_copy_is_left_to_git(self):
        with mock.patch.object(claude_sync, "PLUGIN_ROOT", self.home / "dev"):
            self.assertIn("git pull", claude_sync.cmd_update(None, []))


if __name__ == "__main__":
    unittest.main()
