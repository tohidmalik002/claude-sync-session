"""Getting the plugin onto a Python that has `cryptography`, its one package from outside.

A PC can have several Pythons, and the first one on PATH changes when another is installed.
Standard library only: this runs when the rest of the plugin can't be imported.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parent
RERUN = "SESSION_SYNC_RERUN"  # set for the second run, so it can never start a third
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def rerun(argv: list[str], automatic: bool) -> int:
    """Run the command again on a Python that has the package, installing it if none does.

    argv: the command's own arguments. automatic: True when no person typed the command.
    Returns the exit code for this process.
    """
    if automatic and not _is_set_up():
        return 0  # never install anything on a PC that doesn't use the plugin yet

    second_run = RERUN in os.environ
    python = None if second_run else other_python()
    if python is None and not second_run and install_cryptography():
        python = sys.executable
    if python is None:
        sys.stdout.write("session-sync: the Python package cryptography is missing and couldn't be "
                         f"installed. Run:  {install_command()}\n")
        return 0

    # The child writes straight to this process's output, so nothing is buffered or re-encoded.
    return subprocess.run([python, str(CORE / "claude_sync.py"), *argv], stdin=subprocess.DEVNULL,
                          stdout=sys.stdout, stderr=sys.stderr, env={**os.environ, RERUN: "1"},
                          creationflags=NO_WINDOW).returncode


def other_python() -> str | None:
    """The first other installed Python that can run the plugin, or None."""
    return next((python for python in installed_pythons() if _can_run_plugin(python)), None)


def installed_pythons() -> list[str]:
    """Every other Python on this PC: the `py` launcher's list first, then those on PATH."""
    listed = _run(["py", "-0p"], timeout=15)
    # A line looks like:  -V:3.13 *        C:\Python313\python.exe
    found = re.findall(r"([A-Za-z]:\\.*?\.exe)\s*$", listed.stdout, re.MULTILINE) if listed else []
    folders = [Path(folder) for folder in os.environ.get("PATH", "").split(os.pathsep)]
    found += [str(folder / "python.exe") for folder in folders if folder.is_absolute()]

    others = {}
    for python in found:
        if Path(python).exists():
            others.setdefault(os.path.normcase(python), python)
    others.pop(os.path.normcase(sys.executable), None)
    return list(others.values())


def install_cryptography() -> bool:
    """Install the package for this user, on the Python running now. Returns True when it worked."""
    done = _run([sys.executable, "-m", "pip", "install", "--user", "--quiet", "--retries", "1",
                 "--disable-pip-version-check", "cryptography"], timeout=300)
    return done is not None and done.returncode == 0


def install_command() -> str:
    """The same install as a line to paste in PowerShell, which needs & before a quoted path."""
    python = f'& "{sys.executable}"' if " " in sys.executable else sys.executable
    return f"{python} -m pip install cryptography"


def _can_run_plugin(python: str) -> bool:
    """Whether this Python loads bundle.py, the file that needs the package."""
    done = _run([python, str(CORE / "bundle.py")], timeout=20)
    return done is not None and done.returncode == 0


def _is_set_up() -> bool:
    """Whether setup was done on this PC. (sync.sync_home() can't be imported here.)"""
    home = Path(os.environ.get("SESSION_SYNC_HOME") or Path.home() / ".claude-sync")
    return (home / "config.json").exists()


def _run(command: list[str], timeout: int) -> subprocess.CompletedProcess | None:
    """Run a command out of sight. Returns None when it couldn't start or took too long."""
    try:
        # Not in the session's folder: `python -m` would import that project's files first.
        return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL, cwd=CORE, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
