"""Several Claude windows (profiles) on one PC. Temp folders only; no real sessions are used."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import claude_sync as cs  # noqa: E402
import desktop  # noqa: E402

CID = "11111111-2222-3333-4444-555555555555"
NEW = "99999999-2222-3333-4444-555555555555"
CWD = r"C:\work\demo"
CFG = {"device": "pc-1", "chats": {CID: {"project": "demo", "folder": CWD}}}


class Profiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        projects = self.home / ".claude" / "projects"
        folder = projects / cs.encode_folder(CWD)
        folder.mkdir(parents=True)
        for cid in (CID, NEW):
            (folder / f"{cid}.jsonl").write_text("{}\n")
        # The same account signed in both in the main app and in a profile.
        self.main = self.home / "local" / "Claude-Data" / "claude_x" / "claude-code-sessions" / "acct" / "org"
        self.work = self.home / "claude-accounts" / "claude-work" / "claude-code-sessions" / "acct" / "org"
        self.entry(self.main, "local_a", CID, "Demo chat", 10)
        self.entry(self.work, "local_b", NEW, "New session", 5)
        env = {"LOCALAPPDATA": str(self.home / "local"), "CLAUDE_CODE_HOST_SESSION_ID": "local_b"}
        for p in (mock.patch.object(cs, "HOME", self.home), mock.patch.object(cs, "PROJECTS_DIR", projects),
                  mock.patch.object(cs, "load_config", lambda: CFG), mock.patch("sync.load_key", lambda: b"k"),
                  mock.patch.object(cs, "open_store", lambda cfg: None),
                  mock.patch("sync.available_chats", lambda *a: []), mock.patch.dict(os.environ, env)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("SESSION_SYNC_ACCOUNT_DIR", None)

    def entry(self, panel, local, cid, title, last):
        panel.mkdir(parents=True, exist_ok=True)
        (panel / f"{local}.json").write_text(json.dumps({
            "sessionId": local, "cliSessionId": cid, "title": title, "cwd": CWD, "lastActivityAt": last,
            "remoteMcpServersConfig": [{"name": "x"}], "bridgeSessionIds": ["y"]}), encoding="utf-8")

    def go(self, id=None, as_json=False, cid=NEW):
        args = SimpleNamespace(id=id, json=as_json, transcript=f"{cid}.jsonl")
        return cs.cmd_continue(args, cs.load_chats())

    def test_offers_and_adds_the_other_windows_session(self):
        offer = json.loads(self.go(as_json=True))
        self.assertEqual([(o["id"], o["writer"], o["here"]) for o in offer], [(CID, "main Claude app", True)])
        # The hook offers the restart on this wording.
        self.assertRegex(self.go(CID), r" is ready in this profile \(")
        added = [json.loads(p.read_text(encoding="utf-8")) for p in self.work.glob("*.json") if p.stem != "local_b"]
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["cliSessionId"], CID)
        self.assertNotIn(added[0]["sessionId"], ("local_a", "local_b"))
        self.assertEqual(added[0]["remoteMcpServersConfig"], [])
        self.assertNotIn("bridgeSessionIds", added[0])
        self.assertEqual(json.loads(self.go(as_json=True)), [])  # now here: not offered twice
        self.assertEqual(len(list(self.main.glob("*.json"))), 1)  # the first window is untouched

    def test_not_offered_in_its_own_window(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_HOST_SESSION_ID": "local_a"}):
            self.assertEqual(json.loads(self.go(as_json=True, cid=CID)), [])

    def test_this_window_wins_when_both_have_the_session(self):
        self.entry(self.work, "local_c", CID, "Demo chat", 1)  # older than the main app's entry
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_HOST_SESSION_ID": "local_c"}):
            chats = cs.load_chats()
            self.assertEqual(cs.current_chat(chats, f"{CID}.jsonl")["local_id"], "local_c")
            self.assertEqual(cs.followed(CFG, chats)[0]["local_id"], "local_c")

    def test_brand_new_session_finds_its_window(self):
        for exe, panel in ((self.work.parents[2] / "claude-code" / "claude.exe", self.work),
                           (self.home / "elsewhere" / "claude.exe", self.main)):
            with mock.patch.dict(os.environ, {
                    "CLAUDE_CODE_HOST_SESSION_ID": "local_unsaved", "CLAUDE_CODE_EXECPATH": str(exe),
                    "CLAUDE_CODE_ACCOUNT_UUID": "acct", "CLAUDE_CODE_ORGANIZATION_UUID": "org"}):
                self.assertEqual(cs.this_panel(cs.load_chats()), panel)

    def test_restart_targets_one_window(self):
        args = SimpleNamespace(transcript=None)
        profile = cs.this_profile(args, cs.load_chats())
        self.assertEqual(profile, self.home / "claude-accounts" / "claude-work")
        self.assertIn(f"--user-data-dir={profile}", desktop.restart_script(profile))
        self.assertIn("AppsFolder", desktop.restart_script(None))
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_HOST_SESSION_ID": "local_a"}):
            self.assertIsNone(cs.this_profile(args, cs.load_chats()))


if __name__ == "__main__":
    unittest.main()
