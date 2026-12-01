"""The session-sync setup window. Opened by /sync-session setup (and settings).

The passphrase is typed here, never in a session, so it is never saved in a
transcript. Nothing is created until Finish is pressed.
"""
from __future__ import annotations

import re
import secrets
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desktop  # noqa: E402
import sync  # noqa: E402
from store_git import GitStore  # noqa: E402

REPO_NAME = "claude-sync-session-data"


def gh_login() -> str:
    try:
        r = subprocess.run(["gh", "api", "user", "-q", ".login"], capture_output=True, text=True, timeout=20,
                           creationflags=desktop.NO_WINDOW)
        return r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def clean_name(text: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9-]", "-", text.strip().lower())).strip("-")[:24]


class SetupWindow:
    def __init__(self, plugin_root: str):
        self.plugin_root = plugin_root
        self.cfg = sync.load_config()
        self.configured = bool(self.cfg.get("device") and sync.load_key())

        self.root = tk.Tk()
        self.root.title("session-sync setup")
        self.root.resizable(False, False)
        f = ttk.Frame(self.root, padding=16)
        f.grid()
        row = 0

        def label(text, r, **kw):
            ttk.Label(f, text=text, **kw).grid(row=r, column=0, sticky="w", pady=4, padx=(0, 12))

        label("Device name", row)
        if self.configured:
            ttk.Label(f, text=self.cfg["device"]).grid(row=row, column=1, sticky="w")
            self.name = None
        else:
            self.name = ttk.Entry(f, width=30)
            self.name.grid(row=row, column=1, sticky="w")
            self.name_hint = ttk.Label(f, text="e.g. office-pc → office-pc-7f3a", foreground="gray")
            self.name_hint.grid(row=row + 1, column=1, sticky="w")
            row += 1
        row += 1

        label("Storage", row)
        self.kind = tk.StringVar(value="github")
        sf = ttk.Frame(f)
        sf.grid(row=row, column=1, sticky="w")
        ttk.Radiobutton(sf, text="GitHub", variable=self.kind, value="github").pack(side="left")
        ttk.Radiobutton(sf, text="Google Drive (coming soon)", variable=self.kind, value="gdrive",
                        state="disabled").pack(side="left", padx=8)
        row += 1

        label("Private repo", row)
        self.repo = ttk.Entry(f, width=40)
        self.repo.grid(row=row, column=1, sticky="w")
        remote = (self.cfg.get("backend") or {}).get("remote", "")
        self.repo.insert(0, remote.removeprefix("https://github.com/").removesuffix(".git") if remote else "…")
        self.who = ttk.Label(f, text="Checking GitHub sign-in…", foreground="gray")
        self.who.grid(row=row + 1, column=1, sticky="w")
        row += 2
        if self.configured:
            self.repo.configure(state="disabled")

        if not self.configured:
            label("Passphrase", row)
            self.pw = ttk.Entry(f, width=30, show="•")
            self.pw.grid(row=row, column=1, sticky="w")
            row += 1
            label("Again", row)
            self.pw2 = ttk.Entry(f, width=30, show="•")
            self.pw2.grid(row=row, column=1, sticky="w")
            ttk.Label(f, text="Same passphrase on every device. Only needed twice on the first one.\n"
                              "Write it down: without it, synced sessions can't be read elsewhere.",
                      foreground="gray").grid(row=row + 1, column=1, sticky="w")
            row += 2

        opts = self.cfg.get("options") or {}
        label("Also sync", row)
        self.v_global = tk.BooleanVar(value=opts.get("global_claude_md", False))
        self.v_project = tk.BooleanVar(value=opts.get("project_claude_md", True))
        self.v_memory = tk.BooleanVar(value=opts.get("memory", True))
        ttk.Checkbutton(f, text="Global CLAUDE.md", variable=self.v_global).grid(row=row, column=1, sticky="w")
        ttk.Checkbutton(f, text="Project CLAUDE.md (when not in git)", variable=self.v_project).grid(
            row=row + 1, column=1, sticky="w")
        ttk.Checkbutton(f, text="Memory", variable=self.v_memory).grid(row=row + 2, column=1, sticky="w")
        row += 3
        label("Background", row)
        self.v_bg = tk.BooleanVar(value=opts.get("background", True))
        ttk.Checkbutton(f, text="Sync at login + every 2 minutes", variable=self.v_bg).grid(
            row=row, column=1, sticky="w")
        row += 1

        self.status = ttk.Label(f, text="", wraplength=380)
        self.status.grid(row=row, column=0, columnspan=2, sticky="w", pady=(12, 4))
        row += 1
        bf = ttk.Frame(f)
        bf.grid(row=row, column=1, sticky="e")
        self.cancel = ttk.Button(bf, text="Cancel", command=self.root.destroy)
        self.cancel.pack(side="left", padx=4)
        self.finish = ttk.Button(bf, text="Save" if self.configured else "Finish", command=self.on_finish)
        self.finish.pack(side="left")

        threading.Thread(target=self.load_login, daemon=True).start()

    # ---------------------------------------------------------------- events
    def load_login(self):
        login = gh_login()

        def show():
            if login:
                self.who.configure(text=f"✓ Signed in to GitHub as {login}", foreground="green")
                if self.repo.get() == "…":
                    self.repo.delete(0, "end")
                    self.repo.insert(0, f"{login}/{REPO_NAME}")
            else:
                self.who.configure(text="Not signed in. Run: gh auth login   (then reopen this window)",
                                   foreground="red")
        self.root.after(0, show)

    def say(self, text: str, color: str = "black"):
        self.root.after(0, lambda: self.status.configure(text=text, foreground=color))

    def on_finish(self):
        self.finish.configure(state="disabled")
        threading.Thread(target=self.work, daemon=True).start()

    def work(self):
        try:
            with sync.sync_lock(wait=30):  # one sync at a time on this PC
                done = self.save()
            self.say(done)
            self.root.after(0, lambda: (self.cancel.configure(text="Close"), self.finish.pack_forget()))
        except Exception as err:
            self.say(f"✗ {err}", "red")
            self.root.after(0, lambda: self.finish.configure(state="normal"))

    def save(self) -> str:
        options = {"global_claude_md": self.v_global.get(), "project_claude_md": self.v_project.get(),
                   "memory": self.v_memory.get(), "background": self.v_bg.get()}
        cfg = self.cfg = sync.load_config()  # the latest, so sessions synced meanwhile aren't lost
        if not self.configured:
            base = clean_name(self.name.get() if self.name else "")
            if not base:
                raise ValueError("Give this device a name, e.g. office-pc.")
            repo = self.repo.get().strip().removeprefix("https://github.com/").removesuffix(".git")
            if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
                raise ValueError("Repo should look like owner/name.")
            pw = self.pw.get()
            remote = f"https://github.com/{repo}.git"
            device = f"{base}-{secrets.token_hex(2)}"
            self.say("Connecting to the storage repo…")
            store = GitStore(remote, sync.sync_home() / "cache" / "github").open()
            if sync.storage_exists(store):
                self.say("Found your storage. Checking the passphrase…")
                key = sync.join_storage(store, pw, device)
                how = "Joined your existing storage"
            else:
                if len(pw) < 8:
                    raise ValueError("Use a passphrase of at least 8 characters.")
                if pw != self.pw2.get():
                    raise ValueError("The two passphrases don't match.")
                self.say("Creating your storage…")
                key = sync.create_storage(store, pw, device)
                how = "Created your storage"
            sync.save_key(key)
            cfg.update(device=device, backend={"kind": "github", "remote": remote}, setup_at=sync.now())
        cfg["options"] = options
        cfg["plugin_root"] = self.plugin_root
        sync.save_config(cfg)
        bg = desktop.install_task(sync.sync_home()) if options["background"] else (desktop.remove_task() or
                                                                                   "Background sync off.")
        if self.configured:
            return f"✓ Settings saved. {bg}"
        return (f"✓ {how}. This device is {cfg['device']}.\n{bg}\n"
                f"Run /sync-session in a session to sync it, or /sync-session continue to pick one from another PC.")

    def run(self):
        # Opened from a background process, Windows would leave it behind the Claude app.
        self.root.attributes("-topmost", True)
        self.root.lift()
        self.root.focus_force()
        self.root.after(1500, lambda: self.root.attributes("-topmost", False))
        self.root.mainloop()


if __name__ == "__main__":
    SetupWindow(sys.argv[1] if len(sys.argv) > 1 else "").run()
