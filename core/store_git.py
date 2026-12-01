"""GitHub (any git remote) storage: a local clone that mirrors the repo.

Reads and writes go to the clone; `publish` commits and pushes, and when
another device pushed first it pulls (rebase) and tries again. Uses the git
and gh logins already on the PC; no tokens are kept by this plugin.
"""
from __future__ import annotations

import subprocess
from pathlib import Path


class StoreError(Exception):
    pass


class StoreConflict(StoreError):
    """Our commit couldn't be replayed on the newer storage. Nothing was pushed; the caller can
    refresh() (dropping the commit) and work it out again from the newer copy."""


class GitStore:
    def __init__(self, remote: str, cache: Path, branch: str = "main"):
        self.remote, self.dir, self.branch = remote, cache, branch

    # -------------------------------------------------------------- git
    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        r = subprocess.run(["git", "-C", str(self.dir), *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if check and r.returncode != 0:
            raise StoreError(f"git {' '.join(args)} failed: {(r.stderr or r.stdout).strip()}")
        return r

    def open(self) -> "GitStore":
        """Clone on first use, then bring the clone up to date."""
        if not (self.dir / ".git").exists():
            self.dir.parent.mkdir(parents=True, exist_ok=True)
            r = subprocess.run(["git", "clone", "--quiet", self.remote, str(self.dir)],
                               capture_output=True, text=True)
            if r.returncode != 0:
                raise StoreError(f"couldn't reach the storage repo: {r.stderr.strip()}")
            self._git("config", "core.autocrlf", "false")
            self._git("config", "user.name", "session-sync")
            self._git("config", "user.email", "session-sync@localhost")
        self.refresh()
        return self

    def _has_remote_branch(self) -> bool:
        return bool(self._git("ls-remote", "--heads", "origin", self.branch).stdout.strip())

    def refresh(self) -> None:
        """Take the latest from the repo. Local, unpushed edits are discarded."""
        if not self._has_remote_branch():
            return  # brand-new empty repo
        self._git("fetch", "--quiet", "origin", self.branch)
        self._git("checkout", "--quiet", "-B", self.branch, f"origin/{self.branch}")
        self._git("reset", "--quiet", "--hard", f"origin/{self.branch}")
        self._git("clean", "--quiet", "-fd")

    # -------------------------------------------------------------- files
    def read(self, rel: str) -> bytes | None:
        p = self.dir / rel
        return p.read_bytes() if p.is_file() else None

    def write(self, rel: str, data: bytes) -> None:
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def remove(self, rel: str) -> None:
        p = self.dir / rel
        if p.is_file():
            p.unlink()

    def list(self, prefix: str) -> list[str]:
        base = self.dir / prefix
        if not base.is_dir():
            return []
        return sorted(f.relative_to(self.dir).as_posix() for f in base.rglob("*") if f.is_file())

    # -------------------------------------------------------------- publish
    def publish(self, message: str, retries: int = 4) -> bool:
        """Commit everything changed and push. False when there was nothing to send."""
        self._git("add", "-A")
        if not self._git("diff", "--cached", "--quiet", check=False).returncode:
            return False
        self._git("commit", "--quiet", "-m", message)
        for _ in range(retries):
            if self._git("push", "--quiet", "origin", f"HEAD:{self.branch}", check=False).returncode == 0:
                return True
            # Someone else pushed first: replay our commit on top of theirs.
            self._git("fetch", "--quiet", "origin", self.branch)
            if self._git("rebase", "--quiet", f"origin/{self.branch}", check=False).returncode != 0:
                self._git("rebase", "--abort", check=False)
                raise StoreConflict("the storage changed while this upload was being sent; sync again")
        raise StoreError("couldn't push to the storage repo after several tries")
