import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
import bundle  # noqa: E402


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.salt = bundle.new_salt()
        self.key = bundle.derive_key("correct horse", self.salt)

    def test_roundtrip(self):
        blob = bundle.encrypt(self.key, b"hello\n" * 1000, "chat/transcript/000")
        self.assertNotIn(b"hello", blob)
        self.assertEqual(bundle.decrypt(self.key, blob, "chat/transcript/000"), b"hello\n" * 1000)

    def test_wrong_passphrase_fails(self):
        blob = bundle.encrypt(self.key, b"secret", "x")
        other = bundle.derive_key("wrong", self.salt)
        with self.assertRaises(bundle.WrongKey):
            bundle.decrypt(other, blob, "x")

    def test_blob_cannot_move_to_another_slot(self):
        blob = bundle.encrypt(self.key, b"secret", "chatA/side")
        with self.assertRaises(bundle.WrongKey):
            bundle.decrypt(self.key, blob, "chatB/side")

    def test_tampered_blob_fails(self):
        blob = bytearray(bundle.encrypt(self.key, b"secret", "x"))
        blob[-1] ^= 1
        with self.assertRaises(bundle.WrongKey):
            bundle.decrypt(self.key, bytes(blob), "x")

    def test_keycheck(self):
        kc = bundle.make_keycheck(self.key)
        self.assertTrue(bundle.check_key(self.key, kc))
        self.assertFalse(bundle.check_key(bundle.derive_key("nope", self.salt), kc))

    def test_split_only_last_piece_changes_as_chat_grows(self):
        line = b'{"type":"user","text":"' + b"x" * 90 + b'"}\n'
        before = line * 500
        after = before + line * 37
        p1 = bundle.split_transcript(before, limit=10_000)
        p2 = bundle.split_transcript(after, limit=10_000)
        self.assertGreater(len(p1), 3)
        self.assertEqual(p1[:-1], p2[: len(p1) - 1])
        self.assertEqual(bundle.join_transcript(p2), after)

    def test_half_written_line_is_held_back(self):
        data = b"a\nb\nhalf-writ"
        self.assertEqual(bundle.join_transcript(bundle.split_transcript(data, limit=2)), b"a\nb\n")

    def test_pack_dir_deterministic_and_unpack(self):
        with tempfile.TemporaryDirectory() as t:
            src = Path(t, "src")
            (src / "tool-results").mkdir(parents=True)
            (src / "custom-title.json").write_text('{"t":"x"}')
            (src / "tool-results" / "r1.txt").write_bytes(b"\x00\x01data")
            a, b = bundle.pack_dir(src), bundle.pack_dir(src)
            self.assertEqual(a, b)
            dest = Path(t, "dest")
            bundle.unpack_dir(a, dest)
            self.assertEqual((dest / "tool-results" / "r1.txt").read_bytes(), b"\x00\x01data")
            self.assertEqual(bundle.pack_dir(None), b"")

    def test_unpack_refuses_escape(self):
        rel = b"../evil.txt"
        blob = len(rel).to_bytes(4, "big") + rel + (1).to_bytes(8, "big") + b"x"
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(ValueError):
                bundle.unpack_dir(blob, Path(t, "dest"))

    def test_fingerprint_is_keyed(self):
        other = bundle.derive_key("other", self.salt)
        self.assertNotEqual(bundle.fingerprint(self.key, b"x"), bundle.fingerprint(other, b"x"))


if __name__ == "__main__":
    unittest.main()
