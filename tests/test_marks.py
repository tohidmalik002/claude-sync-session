"""The 🔃 marker on synced session titles, and switching from the older ⇅ / ⇄ markers."""
import argparse
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import claude_sync  # noqa: E402
import sync  # noqa: E402
from marks import MARK, marked_title, plain_title  # noqa: E402

NEW = "\U0001f503"


class Marks(unittest.TestCase):
    def test_marker_is_the_emoji(self):
        self.assertEqual(MARK, NEW)

    def test_one_marker_whatever_was_there(self):
        for old in ("Demo", "⇅ Demo", "⇄ Demo", f"{NEW} Demo", f"{NEW}️ Demo",
                    f"{NEW} ⇅ Demo", "⇅⇅  Demo", f"  {NEW}Demo"):
            self.assertEqual(marked_title(old), f"{NEW} Demo", old)
            self.assertEqual(plain_title(old), "Demo", old)

    def test_other_pc_gets_the_new_marker(self):
        d = sync._sidebar_for_here(json.dumps({"title": "⇅ Demo", "cwd": "x"}).encode(), "y")
        self.assertEqual(d["title"], f"{NEW} Demo")

    def test_sync_renames_old_marker_titles(self):
        old = {"cli_id": "c1", "local_id": "local_1", "title": "⇅ Old one", "entry": None}
        done = {"cli_id": "c2", "local_id": "local_2", "title": f"{NEW} New one", "entry": None}
        args = argparse.Namespace(quiet=True, transcript=None)
        with mock.patch.object(claude_sync, "_sync", return_value=([(old, "same"), (done, "sent")], 0, 0)):
            out = claude_sync.cmd_sync_all(args, [])
        self.assertEqual(out.splitlines(), [f"New one{' ' * 33}  uploaded", f"@@title\tlocal_1\t{NEW} Old one"])

    def test_start_switches_marker_and_stop_removes_it(self):
        chat = {"local_id": "local_1", "title": "⇅ Demo"}
        self.assertEqual(claude_sync.retitle(chat, marked_title(chat["title"])), f"\n@@title\tlocal_1\t{NEW} Demo")
        self.assertEqual(claude_sync.retitle(chat, plain_title(chat["title"])), "\n@@title\tlocal_1\tDemo")
        self.assertEqual(claude_sync.retitle({"local_id": "l", "title": f"{NEW} Demo"}, f"{NEW} Demo"), "")


if __name__ == "__main__":
    unittest.main()
