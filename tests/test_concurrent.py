"""One PC running two syncs at the same moment (the after-reply hook and /sync-session sync),
against a local bare repo. Neither may fail, and neither may report this PC's own upload as news."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

CORE = Path(__file__).resolve().parents[1] / "core"
sys.path.insert(0, str(CORE))
import claude_sync  # noqa: E402
import sync  # noqa: E402
from store_git import GitStore, StoreConflict  # noqa: E402

CID = "11111111-2222-3333-4444-555555555555"
DEVICE = "home-pc-test"


def turn(text: str, kind: str = "user") -> str:
    return json.dumps({"type": kind, "sessionId": CID, "message": {"content": text}}) + "\n"


class OnePC(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.t = Path(self.tmp.name)
        self.remote = t / "remote.git"
        subprocess.run(["git", "init", "--quiet", "--bare", "--initial-branch=main", str(self.remote)], check=True)
        self.cwd = t / "work" / "demo"
        self.cwd.mkdir(parents=True)
        self.env = {**os.environ, "PYTHONIOENCODING": "utf-8",
                    "SESSION_SYNC_HOME": str(t / "sync-home"),
                    "SESSION_SYNC_CLAUDE_DIR": str(t / "claude"),
                    "SESSION_SYNC_ACCOUNT_DIR": str(t / "panel"),
                    "LOCALAPPDATA": str(t / "local"),  # this test's own left panel, not the real one
                    "SESSION_SYNC_PASSPHRASE": "pass phrase for tests"}
        self.saved = {k: os.environ.get(k) for k in ("SESSION_SYNC_HOME", "SESSION_SYNC_CLAUDE_DIR")}
        os.environ.update({k: self.env[k] for k in self.saved})

        self.transcript = t / "claude" / "projects" / sync.encode_folder(str(self.cwd)) / f"{CID}.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_text(turn("hello") + turn("hi", "assistant"), encoding="utf-8")
        entry = t / "local" / "Claude-Data" / "claude_x" / "claude-code-sessions" / "a" / "b" / "local_abc.json"
        entry.parent.mkdir(parents=True)
        entry.write_text(json.dumps({"sessionId": "local_abc", "cliSessionId": CID, "title": "Demo",
                                     "cwd": str(self.cwd)}), encoding="utf-8")
        (t / "panel").mkdir()

        out = self.cli("dev-setup", "--remote", str(self.remote), "--device", DEVICE)
        self.assertIn("Created storage", out)
        cfg = sync.load_config()
        cfg["chats"] = {CID: {"project": "demo", "folder": str(self.cwd), "since": sync.now()}}
        sync.save_config(cfg)
        self.assertIn("uploaded", self.cli("sync"))

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def argv(self, *args):
        return [sys.executable, str(CORE / "claude_sync.py"), *args]

    def cli(self, *args) -> str:
        r = subprocess.run(self.argv(*args), env=self.env, capture_output=True, text=True, encoding="utf-8",
                           timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_two_syncs_at_once(self):
        for i in range(4):
            with open(self.transcript, "a", encoding="utf-8") as f:
                f.write(turn(f"question {i}") + turn(f"answer {i}", "assistant"))
            runs = [subprocess.Popen(self.argv("sync"), env=self.env, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, encoding="utf-8"),
                    subprocess.Popen(self.argv("sync-this", "--quiet", "--transcript", str(self.transcript)),
                                     env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                     encoding="utf-8")]
            outs = [p.communicate(timeout=120) for p in runs]
            for p, (out, err) in zip(runs, outs):
                self.assertEqual(p.returncode, 0, err)
                self.assertEqual(err.strip(), "")
                self.assertNotIn("error", out)
                self.assertNotIn("arrived", out)
                self.assertNotIn("both PCs", out)
            # Whoever ran, the new turn reached the storage; a later sync finds nothing new.
            self.assertEqual(self.cli("sync").splitlines()[0], "All synced sessions are up to date.")

        self.assertFalse((Path(self.env["SESSION_SYNC_HOME"]) / "pending.json").exists())
        clone = Path(self.env["SESSION_SYNC_HOME"]) / "cache" / "github"
        status = subprocess.run(["git", "-C", str(clone), "status", "-sb"], capture_output=True, text=True).stdout
        self.assertNotIn("ahead", status)
        self.assertNotIn("behind", status)
        store = GitStore(str(self.remote), self.t / "check").open()
        key = sync.load_key()
        stored = b"".join(sync.bundle.decrypt(key, store.read(f"chats/{CID}/{n}.enc"), f"{CID}/{n}")
                          for n in sorted(sync.remote_pieces(store, CID)) if n.startswith("transcript/"))
        self.assertIn(b"answer 3", stored)

    def note(self, device: str) -> None:
        """What the app writes to the history when the hook adds a session-sync note."""
        att = {"type": "plugin_note", "plugin": "session-sync",
               "heldContent": [sync.rules_text(device, "demo", device)]}
        with open(self.transcript, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "attachment", "attachment": att}) + "\n")

    def opened(self) -> dict:
        return json.loads(self.cli("opened", "--transcript", str(self.transcript)))

    def test_note_only_when_the_pc_changed(self):
        first = self.opened()["rules"]
        self.assertIn(f"this PC: {DEVICE}", first)  # never noted yet
        self.note(DEVICE)
        self.assertIsNone(self.opened()["rules"])  # reopened on the same PC: nothing new to say
        self.note("office-pc-test")  # the other PC opened it since
        self.assertIn(f"this PC: {DEVICE}", self.opened()["rules"])
        self.assertEqual(sync.last_noted_device(self.transcript), "office-pc-test")

    def test_busy_lock_skips_automatic_runs(self):
        with sync.sync_lock():
            with self.assertRaises(sync.Busy):
                sync.sync_lock().__enter__()
            self.assertEqual(self.cli("sync-this", "--quiet", "--transcript", str(self.transcript)), "")
        self.assertIn("up to date", self.cli("sync"))  # free again once released

    def test_old_background_task_is_removed(self):
        """A PC that had the background sync (before 0.1.6) loses its task, launcher and settings."""
        home = Path(self.env["SESSION_SYNC_HOME"])
        (home / "run.py").write_text("old launcher")
        cfg = sync.load_config()
        cfg["plugin_root"] = "C:/old/plugin"
        cfg["options"]["background"] = True
        sync.save_config(cfg)
        import desktop
        with mock.patch.object(desktop, "remove_task") as remove:
            claude_sync.remove_old_background()
            claude_sync.remove_old_background()  # nothing left the second time
        self.assertEqual(remove.call_count, 1)
        self.assertFalse((home / "run.py").exists())
        cfg = sync.load_config()
        self.assertNotIn("plugin_root", cfg)
        self.assertNotIn("background", cfg["options"])
        self.assertEqual(cfg["device"], DEVICE)  # everything else kept

    def test_own_upload_missed_by_state_is_not_news(self):
        """state.json misses this PC's last upload (as when two runs raced): not 'received', not a fork."""
        key = sync.load_key()
        state_before = sync.load_state()
        with open(self.transcript, "a", encoding="utf-8") as f:
            f.write(turn("more") + turn("sure", "assistant"))
        self.assertIn("uploaded", self.cli("sync"))
        sync.save_state(state_before)  # forget that upload
        store = GitStore(str(self.remote), Path(self.env["SESSION_SYNC_HOME"]) / "cache" / "github").open()
        chat = {"cli_id": CID, "folder": str(self.cwd), "cwd": str(self.cwd), "title": "Demo", "entry": None}
        self.assertEqual(sync.sync_chat(store, key, DEVICE, chat, None), "same")
        self.assertFalse((Path(self.env["SESSION_SYNC_HOME"]) / "pending.json").exists())
        self.assertEqual(len(list(self.transcript.parent.glob("*.jsonl"))), 1)  # no fork saved

    def test_clashing_publish_is_worked_out_again(self):
        """Two clones of the storage push the same session: the second rebuilds on the newer copy."""
        key = sync.load_key()
        home = Path(self.env["SESSION_SYNC_HOME"])
        first, second, third = (GitStore(str(self.remote), home / n).open() for n in ("c1", "c2", "c3"))
        chat = {"cli_id": CID, "transcript": self.transcript, "entry": None, "title": "Demo", "cwd": str(self.cwd)}
        with open(self.transcript, "a", encoding="utf-8") as f:
            f.write(turn("one"))
        sync.push_chat(first, key, DEVICE, chat)
        with open(self.transcript, "a", encoding="utf-8") as f:
            f.write(turn("two"))
        with self.assertRaises(StoreConflict) as err:  # second and third still hold the older copy
            sync.push_chat(second, key, DEVICE, chat)
        self.assertNotIn("another device", str(err.exception))
        r = claude_sync.retrying(third, lambda: sync.push_chat(third, key, DEVICE, chat))
        self.assertTrue(r["published"])
        check = GitStore(str(self.remote), home / "c4").open()
        self.assertEqual(sync.remote_pieces(check, CID), sync.load_state()[CID]["pieces"])


if __name__ == "__main__":
    unittest.main()
