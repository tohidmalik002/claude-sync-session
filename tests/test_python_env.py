"""Commands on a PC whose first Python has no `cryptography`."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from unittest import mock

CORE = Path(__file__).resolve().parents[1] / "core"
sys.path.insert(0, str(CORE))
import python_env  # noqa: E402


class BarePython(unittest.TestCase):
    """The real commands, run by a Python that has no packages at all (not even pip)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.home = Path(cls.tmp.name).resolve()
        venv.create(cls.home / "bare", with_pip=False)
        cls.bare = cls.home / "bare" / "Scripts" / "python.exe"

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_core(self, *args, **extra_env):
        env = {**os.environ, "SESSION_SYNC_HOME": str(self.home / "sync-home"), "PYTHONIOENCODING": "utf-8",
               "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"], **extra_env}
        return subprocess.run([str(self.bare), str(CORE / "claude_sync.py"), *args], capture_output=True,
                              text=True, encoding="utf-8", env=env, timeout=120)

    def test_command_moves_to_a_python_that_has_the_package(self):
        done = self.run_core("list")
        self.assertEqual(done.stdout.strip(), "No sessions are synced yet. Run /sync-session in a session to start.")
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_second_run_never_starts_a_third(self):
        done = self.run_core("list", **{python_env.RERUN: "1"})
        self.assertIn("-m pip install cryptography", done.stdout)

    def test_automatic_runs_are_silent_before_setup(self):
        for args in (["opened"], ["sync-this", "--quiet"]):
            self.assertEqual(self.run_core(*args).stdout, "")


class Rerun(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.ran = mock.Mock(return_value=mock.Mock(returncode=0))
        self.install = mock.Mock(return_value=True)
        for patch in (mock.patch.dict("os.environ", {"SESSION_SYNC_HOME": tmp.name}),
                      mock.patch.object(python_env, "other_python", lambda: None),
                      mock.patch.object(python_env, "install_cryptography", self.install),
                      mock.patch.object(python_env.subprocess, "run", self.ran)):
            patch.start()
            self.addCleanup(patch.stop)

    def rerun(self, automatic=False):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            python_env.rerun(["sync"], automatic)
        return out.getvalue()

    def test_installs_when_no_python_has_the_package(self):
        self.assertEqual(self.rerun(), "")
        self.install.assert_called_once_with()
        self.assertEqual(self.ran.call_args.args[0][0], sys.executable)

    def test_failed_install_shows_the_command(self):
        self.install.return_value = False
        self.assertIn(python_env.install_command(), self.rerun())
        self.ran.assert_not_called()

    def test_automatic_run_installs_only_after_setup(self):
        self.rerun(automatic=True)
        self.install.assert_not_called()
        (self.home / "config.json").write_text(json.dumps({"device": "pc-1"}))
        self.rerun(automatic=True)
        self.install.assert_called_once_with()


class InstalledPythons(unittest.TestCase):
    def test_lists_each_other_python_once_launcher_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            pythons = [Path(tmp) / name / "python.exe" for name in ("first dir", "second")]
            for python in pythons:
                python.parent.mkdir()
                python.touch()
            listed = f" -V:3.13 *        {pythons[0]}\n -V:3.9           {tmp}\\gone\\python.exe\n"
            path = os.pathsep.join(["", ".", str(pythons[1].parent), str(pythons[0].parent),
                                    str(Path(sys.executable).parent)])
            with mock.patch.object(python_env, "_run", lambda *a, **k: mock.Mock(stdout=listed)), \
                    mock.patch.dict("os.environ", {"PATH": path}):
                self.assertEqual(python_env.installed_pythons(), [str(p) for p in pythons])

    def test_install_command_works_in_powershell(self):
        with mock.patch.object(sys, "executable", r"C:\Program Files\Python\python.exe"):
            self.assertTrue(python_env.install_command().startswith('& "C:\\Program Files\\Python\\python.exe" -m'))


if __name__ == "__main__":
    unittest.main()
