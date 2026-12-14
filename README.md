# session-sync

**Sync Claude Code sessions between your PCs: start on one computer, continue on another.**

session-sync is a Claude Code plugin that keeps chosen Claude Code sessions in sync across your devices. Type `/sync-session` in a session on one PC and continue it on another: its history, title and place in the desktop app's left panel follow you, in both directions, until you stop it.

- **No tokens used.** Every command and every sync is answered by the plugin and a small Python script, never by the model. It works even when your usage limit is reached.
- **Encrypted.** Sessions are split into pieces, compressed and encrypted on your PC (AES-256-GCM, key from your passphrase via scrypt) before upload. The storage only ever sees scrambled files.
- **Your storage.** A private GitHub repository of your own. (Google Drive is planned.)
- **Only what you pick.** Nothing syncs until you run `/sync-session` in a session.

## Install

At the prompt of a Claude Code session:

```
/plugin install session-sync --marketplace tohidmalik002/claude-sync-session
```

In the Claude desktop app: open **Plugins**, click **Add → Add marketplace**, enter `tohidmalik002/claude-sync-session`, then add **session-sync**.

Requirements: a recent Claude Code (tested on 2.1.330; 2.1.207 is too old to load the plugin, so run `claude update` or update the desktop app), Windows, Python 3 (the plugin installs its one package, `cryptography`, when no Python on the PC has it), git, and the GitHub CLI signed in (`gh auth login`).

## Set up (once per PC)

```
/sync-session setup
```

A small window opens (your passphrase is typed there, never in a session):

1. **Device name**, e.g. `office-pc`. A short code is added so names never clash: `office-pc-7f3a`.
2. **Private repo** for your sessions (suggested: `<you>/claude-sync-session-data`). The first PC creates it; later PCs find it and join.
3. **Passphrase**: the same on every PC. Write it down: without it, synced sessions can't be read elsewhere.
4. **Also sync**: project CLAUDE.md (only when it isn't in git), memory, and optionally your global CLAUDE.md. Other PCs get these as labelled, read-only copies; nothing of yours is ever overwritten.

## Use

| Command | What it does |
|---|---|
| `/sync-session` | Start syncing this session (its title gets 🔃 at the front) |
| `/sync-session continue` | On another PC, or in another Claude profile on the same PC, in the same project folder: pick a synced session to continue here |
| `/sync-session sync` | Bring every synced session up to date now |
| `/sync-session stop` | Stop syncing this session; each PC keeps its copy |
| `/sync-session list` / `recent` / `info` | Synced sessions / your latest sessions with IDs / one session's details |
| `/sync-session status` / `settings` | This PC's name, storage and plugin version / change them |
| `/sync-session restart` | Quit and reopen Claude to show synced changes |
| `/sync-session update` | Update this plugin to its latest version (then offers the restart that loads it) |
| `/sync-session uninstall` | Remove this PC's settings before removing the plugin |

Syncing happens inside Claude, with nothing running in the background: a session syncs after every reply and when it opens, and `/sync-session sync` brings every synced session up to date. So a PC picks up the other PC's new messages the next time one of those happens. (Versions before 0.1.6 had an optional background sync every 2 minutes; updating removes its scheduled task.)

The desktop app only shows sessions and messages that arrived from another PC **after it is fully restarted** (quit from the tray icon and reopen), so the plugin offers to do that for you, and always asks first.

If both PCs added messages before syncing, the longer history stays the session and the other is kept as a separate "(fork, …)" session. Nothing is lost.

**Several Claude windows on one PC** (e.g. [Multi Claude Desktop](https://github.com/tohidmalik002/multi-claude-desktop) profiles): each has its own left panel, so run `/sync-session continue` in the other window to add a synced session there. Both windows use the same history file, so use the session in one window at a time, and restart a window before going back to it.

## Good habits

- Commit and push your code before switching PCs; `git pull` on the other one. The plugin syncs sessions, not code.
- Continue a session on one PC at a time.

## FAQ

**How do I continue a Claude Code session on another computer?** Install and set up session-sync on both PCs with the same passphrase. Run `/sync-session` in the session, then run `/sync-session continue` in the same project on the other PC.

**Does it use Claude tokens?** No. The plugin does the syncing, not the model.

**Does it sync my code?** No, only sessions and the notes you choose in setup. Use git for your code.

**Does it work on macOS or Linux?** Not yet. It needs Windows.

## Also by me

- [**session-path**](https://github.com/tohidmalik002/session-path), to find the current session's ID and transcript file.
- [**Multi Claude Desktop**](https://github.com/tohidmalik002/multi-claude-desktop), to run several Claude accounts side by side on Windows.

## Tests

```
python -m unittest discover -s tests
```

To release a change, raise `version` in `.claude-plugin/plugin.json`: Claude Code only updates installed copies when the version changes.

## License

MIT
