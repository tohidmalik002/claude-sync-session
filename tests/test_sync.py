"""Two simulated PCs sharing one local bare git repo. No real chats are used."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import sync  # noqa: E402
from store_git import GitStore  # noqa: E402

CID = "11111111-2222-3333-4444-555555555555"
A_DIR = r"C:\work\demo"
B_DIR = r"D:\code\demo"


class TwoPCs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.remote = t / "remote.git"
        subprocess.run(["git", "init", "--quiet", "--bare", "--initial-branch=main", str(self.remote)], check=True)
        self.t = t

    def tearDown(self):
        for k in ("SESSION_SYNC_HOME", "SESSION_SYNC_CLAUDE_DIR"):
            os.environ.pop(k, None)
        self.tmp.cleanup()

    def as_pc(self, name):
        os.environ["SESSION_SYNC_HOME"] = str(self.t / name / "sync-home")
        os.environ["SESSION_SYNC_CLAUDE_DIR"] = str(self.t / name / "claude")
        return GitStore(str(self.remote), self.t / name / "cache").open()

    def make_chat(self):
        proj = self.t / "a" / "claude" / "projects" / sync.encode_folder(A_DIR)
        proj.mkdir(parents=True)
        lines = [{"type": "user", "cwd": A_DIR, "sessionId": CID, "message": {"content": f"open {A_DIR}\\notes.md"}},
                 {"type": "assistant", "cwd": A_DIR, "sessionId": CID, "message": {"content": "done"}}]
        transcript = proj / f"{CID}.jsonl"
        transcript.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
        (proj / CID).mkdir()
        (proj / CID / "custom-title.json").write_text('{"title": "Demo"}')
        entry = self.t / "a" / "panel" / "local_abc.json"
        entry.parent.mkdir(parents=True)
        entry.write_text(json.dumps({"sessionId": "local_abc", "cliSessionId": CID, "title": "Demo chat",
                                     "cwd": A_DIR, "bridgeSessionIds": ["x"],
                                     "remoteMcpServersConfig": [{"name": "Indeed"}]}), encoding="utf-8")
        return {"cli_id": CID, "transcript": transcript, "entry": entry, "title": "Demo chat", "cwd": A_DIR}

    def test_office_to_home_different_folder(self):
        store_a = self.as_pc("a")
        key = sync.create_storage(store_a, "pass phrase", "office-pc-7f3a")
        chat = self.make_chat()
        r = sync.push_chat(store_a, key, "office-pc-7f3a", chat)
        self.assertEqual(r["sent"], 4)
        self.assertEqual(sync.push_chat(store_a, key, "office-pc-7f3a", chat)["published"], False)

        store_b = self.as_pc("b")
        with self.assertRaises(sync.SetupError):
            sync.join_storage(store_b, "wrong", "home-pc-b21e")
        key_b = sync.join_storage(store_b, "pass phrase", "home-pc-b21e")
        offer = sync.available_chats(store_b, key_b, "home-pc-b21e", set())
        self.assertEqual([m["id"] for m in offer], [CID])

        panel_b = self.t / "b" / "panel"
        panel_b.mkdir(parents=True)
        got = sync.pull_chat(store_b, key_b, "home-pc-b21e", CID, B_DIR, panel_b)

        history = got["transcript"].read_text(encoding="utf-8")
        self.assertIn(sync.encode_folder(B_DIR), str(got["transcript"]))
        self.assertNotIn("work\\\\demo", history)
        self.assertIn(json.dumps(B_DIR)[1:-1], history)
        self.assertTrue((got["transcript"].parent / CID / "custom-title.json").exists())

        entry = json.loads(got["entry"].read_text(encoding="utf-8"))
        self.assertEqual(entry["title"], "\U0001f503 Demo chat")
        self.assertEqual(entry["cwd"], B_DIR)
        self.assertEqual(entry["remoteMcpServersConfig"], [])
        self.assertNotIn("bridgeSessionIds", entry)

        manifest = sync.read_manifest(store_b, key_b)
        self.assertEqual(manifest[CID]["followers"], ["office-pc-7f3a", "home-pc-b21e"])

    def test_longer_local_copy_is_not_overwritten(self):
        store_a = self.as_pc("a")
        key = sync.create_storage(store_a, "pw", "office-pc-7f3a")
        sync.push_chat(store_a, key, "office-pc-7f3a", self.make_chat())
        store_b = self.as_pc("b")
        key_b = sync.join_storage(store_b, "pw", "home-pc-b21e")
        local = self.t / "b" / "claude" / "projects" / sync.encode_folder(B_DIR) / f"{CID}.jsonl"
        local.parent.mkdir(parents=True)
        local.write_text("x\n" * 10000)
        with self.assertRaises(sync.SetupError):
            sync.pull_chat(store_b, key_b, "home-pc-b21e", CID, B_DIR, self.t / "b")


if __name__ == "__main__":
    unittest.main()


class TwoWay(TwoPCs):
    def _pair(self):
        store_a = self.as_pc("a")
        key = sync.create_storage(store_a, "pw", "office-pc-7f3a")
        chat_a = self.make_chat()
        sync.push_chat(store_a, key, "office-pc-7f3a", chat_a)
        store_b = self.as_pc("b")
        sync.join_storage(store_b, "pw", "home-pc-b21e")
        (self.t / "b" / "panel").mkdir(parents=True)
        got = sync.pull_chat(store_b, key, "home-pc-b21e", CID, B_DIR, self.t / "b" / "panel")
        a = {**chat_a, "folder": A_DIR}
        b = {"cli_id": CID, "folder": B_DIR, "cwd": B_DIR, "title": "Demo chat", "entry": got["entry"]}
        return key, a, b, got["transcript"]

    def run_as(self, pc, fn):
        os.environ["SESSION_SYNC_HOME"] = str(self.t / pc / "sync-home")
        os.environ["SESSION_SYNC_CLAUDE_DIR"] = str(self.t / pc / "claude")
        store = GitStore(str(self.remote), self.t / pc / "cache").open()
        return fn(store)

    def add_turn(self, path, text, kind="user"):
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": kind, "cwd": "x", "sessionId": CID, "message": {"content": text}}) + "\n")

    def test_updates_flow_both_ways(self):
        key, a, b, b_file = self._pair()
        self.assertEqual(self.run_as("a", lambda s: sync.sync_chat(s, key, "office-pc-7f3a", a, None)), "same")
        self.add_turn(a["transcript"], "more from office")
        self.assertEqual(self.run_as("a", lambda s: sync.sync_chat(s, key, "office-pc-7f3a", a, None)), "sent")
        self.assertEqual(self.run_as("b", lambda s: sync.sync_chat(s, key, "home-pc-b21e", b, None)), "received")
        self.assertIn("more from office", b_file.read_text(encoding="utf-8"))
        self.add_turn(b_file, "reply from home")
        self.assertEqual(self.run_as("b", lambda s: sync.sync_chat(s, key, "home-pc-b21e", b, None)), "sent")
        self.assertEqual(self.run_as("a", lambda s: sync.sync_chat(s, key, "office-pc-7f3a", a, None)), "received")
        text_a = a["transcript"].read_text(encoding="utf-8")
        self.assertIn("reply from home", text_a)
        self.assertNotIn("code\\demo", text_a)  # home's folder rewritten back to office's

    def test_just_opening_is_not_a_clash(self):
        key, a, b, b_file = self._pair()
        self.add_turn(b_file, "", kind="custom-title")  # the app touching the chat on open
        self.add_turn(a["transcript"], "real work on office")
        self.run_as("a", lambda s: sync.sync_chat(s, key, "office-pc-7f3a", a, None))
        self.assertEqual(self.run_as("b", lambda s: sync.sync_chat(s, key, "home-pc-b21e", b, None)), "received")

    def test_clash_keeps_longer_and_saves_fork(self):
        key, a, b, b_file = self._pair()
        self.add_turn(a["transcript"], "office only")
        self.run_as("a", lambda s: sync.sync_chat(s, key, "office-pc-7f3a", a, None))
        for i in range(5):
            self.add_turn(b_file, f"home only {i}")
        r = self.run_as("b", lambda s: sync.sync_chat(s, key, "home-pc-b21e", b, self.t / "b" / "panel"))
        self.assertEqual(r, "fork-kept-mine")
        forks = [p for p in b_file.parent.glob("*.jsonl") if p != b_file]
        self.assertEqual(len(forks), 1)
        self.assertIn("office only", forks[0].read_text(encoding="utf-8"))
        titles = [json.loads(p.read_text(encoding="utf-8"))["title"] for p in (self.t / "b" / "panel").glob("*.json")]
        self.assertTrue(any("(fork" in t for t in titles))
        self.assertEqual(self.run_as("a", lambda s: sync.sync_chat(s, key, "office-pc-7f3a", a, None)),
                         "fork-kept-theirs")

    def test_memory_and_instructions_travel_labelled(self):
        key, a, b, _ = self._pair()
        mem = self.t / "a" / "claude" / "projects" / sync.encode_folder(A_DIR) / "memory"
        mem.mkdir(parents=True)
        (mem / "MEMORY.md").write_text("- [style](style.md) prefers tabs\n", encoding="utf-8")
        (mem / "style.md").write_text("---\nname: style\n---\nprefers tabs\n", encoding="utf-8")
        (mem / "toolkit.md").write_text("---\nname: toolkit\ndevice: office-pc-7f3a\n---\nC:/tools\n", encoding="utf-8")
        proj = Path(A_DIR)
        os.environ["SESSION_SYNC_CLAUDE_DIR"] = str(self.t / "a" / "claude")
        opts = {"memory": True, "project_claude_md": False, "global_claude_md": False}
        sent = self.run_as("a", lambda s: sync.push_extras(s, key, "office-pc-7f3a", {"demo": A_DIR}, opts))
        self.assertEqual(sent, 1)
        self.assertEqual(self.run_as("a", lambda s: sync.push_extras(s, key, "office-pc-7f3a", {"demo": A_DIR}, opts)), 0)
        self.run_as("b", lambda s: sync.pull_extras(s, key, "home-pc-b21e", {"demo": B_DIR}, opts))
        copy = self.t / "b" / "claude" / "sync" / "office-pc-7f3a" / "demo" / "memory.office-pc-7f3a"
        self.assertTrue((copy / "style.md").exists())
        self.assertFalse((copy / "toolkit.md").exists())  # device-only note stays home
        rules = sync.rules_text("home-pc-b21e", "demo", "office-pc-7f3a")
        self.assertIn(str(self.t / "b" / "claude" / "sync"), rules)  # where to find them
        self.assertNotIn("prefers tabs", rules)  # not pasted into the session
        self.assertLess(len(rules), 1000)

    def test_device_blocks_stripped(self):
        text = "shared\n<!-- device: office-pc-7f3a -->\nC:/tools\n<!-- /device -->\nmore\n"
        self.assertEqual(sync.strip_device_only(text), "shared\nmore\n")
