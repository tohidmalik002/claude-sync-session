"""session-sync core: the plain-Python side of the /sync-session command.

Step 2 (local only): find sessions, list recent ones, show one session's details.
No network, no writes. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HOME = Path.home()
CLAUDE_DIR = HOME / ".claude"
PROJECTS_DIR = CLAUDE_DIR / "projects"
SYNC_HOME = HOME / ".claude-sync"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from marks import MARK, marked_title, plain_title  # noqa: E402


# ---------------------------------------------------------------- discovery

def encode_folder(path: str) -> str:
    """Claude Code's project-folder name: every non-alphanumeric char -> '-'."""
    return "".join(c if c.isalnum() else "-" for c in path)


def account_roots() -> list[tuple[str, Path]]:
    """Every left-panel store on this PC: (profile name, claude-code-sessions dir)."""
    roots: list[tuple[str, Path]] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for d in sorted(Path(local).glob("Claude-Data/claude_*/claude-code-sessions")):
            roots.append(("main", d))
    for d in sorted((HOME / "claude-accounts").glob("*/claude-code-sessions")):
        roots.append((d.parent.name, d))
    return roots


def load_chats() -> list[dict]:
    """Every live (not deleted) left-panel entry across all profiles."""
    chats = []
    for profile, root in account_roots():
        for f in root.glob("*/*/local_*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            cli = d.get("cliSessionId") or ""
            cwd = d.get("cwd") or ""
            transcript = PROJECTS_DIR / encode_folder(cwd) / f"{cli}.jsonl" if cli and cwd else None
            chats.append({
                "profile": profile,
                "entry": f,
                "local_id": d.get("sessionId") or f.stem,
                "cli_id": cli,
                "title": d.get("title") or "(untitled)",
                "cwd": cwd,
                "archived": bool(d.get("isArchived")),
                "last": int(d.get("lastActivityAt") or 0),
                "transcript": transcript if transcript and transcript.exists() else None,
            })
    return chats


def resolve(chats: list[dict], ident: str) -> list[dict]:
    """Match a session by either ID, in full or by prefix (with or without 'local_')."""
    ident = ident.strip().lower()
    bare = ident[6:] if ident.startswith("local_") else ident
    out = []
    for c in chats:
        lid = c["local_id"].lower()
        lid_bare = lid[6:] if lid.startswith("local_") else lid
        if c["cli_id"].lower().startswith(bare) or lid_bare.startswith(bare):
            out.append(c)
    return out


def same_path(a, b) -> bool:
    norm = lambda p: os.path.normcase(os.path.normpath(str(p)))
    return bool(a and b) and norm(a) == norm(b)


def this_panel(chats: list[dict]) -> Path | None:
    """The folder behind this window's left panel. One PC can run several Claude windows
    (profiles), each with its own panel; Claude's own variables say which one called us."""
    host = os.environ.get("CLAUDE_CODE_HOST_SESSION_ID")
    for c in chats:
        if host and c["local_id"] == host:
            return c["entry"].parent
    # A session too new to be in the panel yet: work it out from the profile and account.
    exe = os.environ.get("CLAUDE_CODE_EXECPATH")
    account = os.environ.get("CLAUDE_CODE_ACCOUNT_UUID")
    org = os.environ.get("CLAUDE_CODE_ORGANIZATION_UUID")
    if not (host and exe and account and org):
        return None
    parents = [os.path.normcase(str(p)) for p in Path(exe).parents]
    roots = account_roots()
    root = next((d for name, d in roots if name != "main" and os.path.normcase(str(d.parent)) in parents), None)
    root = root or next((d for name, d in roots if name == "main"), None)
    panel = root / account / org if root else None
    return panel if panel and panel.is_dir() else None


def this_profile(args, chats) -> Path | None:
    """This window's profile folder, or None for the Claude app opened directly."""
    here = current_chat(chats, args.transcript)
    panel = this_panel(chats) or (here["entry"].parent if here else None)
    for name, root in account_roots():
        if name != "main" and panel and same_path(panel.parent.parent, root):
            return root.parent
    return None


def current_chat(chats: list[dict], transcript: str | None) -> dict | None:
    if not transcript:
        return None
    cli = Path(transcript).stem.lower()
    matches = [c for c in chats if c["cli_id"].lower() == cli]
    panel = this_panel(chats)  # the same session can be in several profiles' panels
    return max(matches, key=lambda c: (same_path(c["entry"].parent, panel), c["last"])) if matches else None


def folder_session(chats: list[dict], cwd: str) -> dict | None:
    """For a session too new to be matched by its history: the newest left-panel entry
    in this folder (or, failing that, the newest at all), which says where to put the new one.
    The folder itself is where Claude runs this script: the session's own."""
    if not cwd or not account_roots():
        return None
    norm = lambda p: os.path.normcase(os.path.normpath(p)) if p else ""
    entries = [c for c in chats if c["entry"].exists()]
    same = [c for c in entries if norm(c["cwd"]) == norm(cwd)]
    pool = same or entries
    if not pool:
        return None
    newest = max(pool, key=lambda c: c["entry"].stat().st_mtime)
    return {**newest, "cwd": cwd}


def load_config() -> dict:
    import sync
    return sync.load_config()


def open_store(cfg: dict):
    import sync
    from store_git import GitStore
    backend = cfg.get("backend") or {}
    if backend.get("kind") != "github":
        raise RuntimeError("only GitHub storage is built so far")
    return GitStore(backend["remote"], sync.sync_home() / "cache" / "github").open()


def retrying(store, fn):
    """Run fn(). If its upload clashed with a newer storage copy, take that copy and work it
    out again once (nothing was pushed, and every step recomputes from the storage)."""
    from store_git import StoreConflict
    try:
        return fn()
    except StoreConflict:
        store.refresh()
        return fn()


# ---------------------------------------------------------------- formatting

def ago(ms: int) -> str:
    if not ms:
        return "?"
    s = max(0, time.time() - ms / 1000)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= size:
            return f"{int(s // size)}{unit} ago"
    return "just now"


def folder_name(cwd: str) -> str:
    return Path(cwd).name if cwd else "?"


def cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def size(p: Path | None) -> str:
    if not p:
        return "missing"
    b = p.stat().st_size
    for unit in ("B", "KB", "MB", "GB"):
        if b < 1024 or unit == "GB":
            return f"{b:.0f} {unit}" if unit == "B" else f"{b:.1f} {unit}"
        b /= 1024
    return "?"


# ---------------------------------------------------------------- commands

def cmd_recent(args, chats):
    here = current_chat(chats, args.transcript)
    profile = here["profile"] if here else "main"
    rows = [c for c in chats if c["profile"] == profile and not c["archived"]]
    rows.sort(key=lambda c: c["last"], reverse=True)
    rows = rows[: args.limit]
    if not rows:
        return "No sessions found."
    lines = [f"Recent sessions ({profile} account). Use the ID with /sync-session <id>:", ""]
    for c in rows:
        mark = "  ← this session" if here and c["local_id"] == here["local_id"] else ""
        lines.append(f"  {c['cli_id'][:8]}  {cut(c['title'], 42):<42}  {cut(folder_name(c['cwd']), 18):<18}  {ago(c['last'])}{mark}")
    return "\n".join(lines)


def cmd_info(args, chats):
    if args.id:
        found = resolve(chats, args.id)
        if not found:
            return f"No session matches '{args.id}'. Try /sync-session recent."
        ids = {c["cli_id"] for c in found}
        if len(ids) > 1:
            return f"'{args.id}' matches {len(ids)} sessions; type more of the ID."
        c = max(found, key=lambda c: c["last"])
    else:
        c = current_chat(chats, args.transcript)
        if not c:
            return "Couldn't find this session's left-panel entry."
    synced = c["cli_id"] in (load_config().get("chats") or {})
    return "\n".join([
        f"Title      : {c['title']}",
        f"Session ID : {c['cli_id']}",
        f"Panel ID   : {c['local_id']}",
        f"Folder     : {c['cwd']}",
        f"Account    : {c['profile']}",
        f"History    : {c['transcript'] or 'not on this PC'} ({size(c['transcript'])})",
        f"Synced     : {'yes ' + MARK if synced else 'no'}",
    ])


def cmd_list(args, chats):
    synced = load_config().get("chats") or {}
    if not synced:
        return "No sessions are synced yet. Run /sync-session in a session to start."
    by_id = {c["cli_id"]: c for c in chats}
    lines = ["Synced sessions:", ""]
    for cli, meta in synced.items():
        c = by_id.get(cli)
        title = c["title"] if c else meta.get("title", "?")
        lines.append(f"  {cli[:8]}  {cut(title, 42):<42}  {meta.get('project', '?')}")
    return "\n".join(lines)


def _pick(args, chats):
    if args.id:
        found = resolve(chats, args.id)
        ids = {c["cli_id"] for c in found}
        if len(ids) != 1:
            return None, (f"No session matches '{args.id}'." if not ids else
                          f"'{args.id}' matches {len(ids)} sessions; type more of the ID.")
        return max(found, key=lambda c: c["last"]), None
    c = current_chat(chats, args.transcript)
    return c, (None if c else "Couldn't find this session's left-panel entry.")


def cmd_start(args, chats):
    import sync
    cfg = load_config()
    key = sync.load_key()
    if not cfg.get("device") or not key:
        return "This PC isn't set up yet. Run /sync-session setup first."
    chat, err = _pick(args, chats)
    if err:
        return err
    if not chat["transcript"]:
        return "This session's history file isn't on this PC."
    store = open_store(cfg)
    result = retrying(store, lambda: sync.push_chat(store, key, cfg["device"], chat))
    extras = retrying(store, lambda: sync.push_extras(store, key, cfg["device"],
                                                      {sync.project_name(chat["cwd"]): chat["cwd"]},
                                                      cfg.get("options") or {}))
    first = chat["cli_id"] not in (cfg.get("chats") or {})
    cfg.setdefault("chats", {})[chat["cli_id"]] = {
        "project": sync.project_name(chat["cwd"]), "folder": chat["cwd"],
        "since": cfg.get("chats", {}).get(chat["cli_id"], {}).get("since") or sync.now()}
    sync.save_config(cfg)
    mb = result["bytes"] / 2**20
    sent = (f"Uploaded {result['sent']} of {result['pieces']} pieces ({mb:.1f} MB, encrypted)."
            if result["sent"] else "Nothing new to upload.")
    if extras:
        sent += f" Instructions/memory: {extras} uploaded."
    plain = plain_title(chat["title"])
    head = f"{MARK} Syncing \"{plain}\"." if first else f"{MARK} \"{plain}\" is synced."
    rename = retitle(chat, marked_title(chat["title"]))
    return (f"{head}\n{sent}\n"
            f"On your other PC: open the {sync.project_name(chat['cwd'])} folder and run /sync-session continue."
            + rename)


def other_profiles(cfg: dict, chats: list[dict], cwd: str, panel: Path) -> list[dict]:
    """Synced sessions of this folder that are on this PC, but only in another profile's panel."""
    out = []
    for cid in (cfg.get("chats") or {}):
        mine = [c for c in chats if c["cli_id"] == cid and c["transcript"] and same_path(c["cwd"], cwd)]
        if mine and not any(same_path(c["entry"].parent, panel) for c in mine):
            out.append(max(mine, key=lambda c: c["last"]))
    return sorted(out, key=lambda c: c["last"], reverse=True)


def profile_label(chat: dict) -> str:
    return "main Claude app" if chat["profile"] == "main" else chat["profile"]


def add_to_panel(chat: dict, panel: Path) -> str:
    """Show another profile's session in this one's left panel. Both use the same history file."""
    import sync
    import uuid
    d = sync._sidebar_for_here(chat["entry"].read_bytes(), chat["cwd"])
    d["sessionId"] = f"local_{uuid.uuid4()}"  # its own panel ID, so the two entries never mix
    (panel / f"{d['sessionId']}.json").write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
    return (f"{MARK} \"{plain_title(chat['title'])}\" is ready in this profile (from {profile_label(chat)}).\n"
            f"Quit this Claude window from its tray icon and reopen it to see it in the left panel.\n"
            f"Use it in one window at a time: before going back to {profile_label(chat)}, restart that window too, "
            f"or it won't know the new messages.")


def cmd_continue(args, chats):
    import sync
    cfg = load_config()
    key = sync.load_key()
    if not cfg.get("device") or not key:
        return "This PC isn't set up yet. Run /sync-session setup first."
    here = current_chat(chats, args.transcript) or folder_session(chats, os.getcwd())
    if not here:
        return ("Run this inside a Claude desktop app session, opened in the project folder you want to "
                "continue in.")
    account_dir = Path(os.environ.get("SESSION_SYNC_ACCOUNT_DIR") or this_panel(chats) or here["entry"].parent)
    local = other_profiles(cfg, chats, here["cwd"], account_dir)
    if args.id:
        picked = [c for c in local if c["cli_id"].lower().startswith(args.id.lower())]
        if len(picked) == 1:
            return add_to_panel(picked[0], account_dir)
    store = open_store(cfg)
    have = set((cfg.get("chats") or {}).keys())
    offer = sync.available_chats(store, key, cfg["device"], have)
    folder = folder_name(here["cwd"])

    if not args.id:
        if args.json:
            return json.dumps([{"id": c["cli_id"], "title": c["title"], "project": folder,
                                "writer": profile_label(c), "updated": "", "here": True} for c in local]
                              + [{"id": m["id"], "title": m.get("title", "?"), "project": m.get("project", "?"),
                                  "writer": m.get("writer", "?"), "updated": m.get("updated", ""),
                                  "here": m.get("project") == folder} for m in offer])
        if not offer and not local:
            return "No synced sessions from your other devices or profiles are waiting."
        lines = ["Synced sessions from your other devices and profiles:", ""]
        for c in local:
            lines.append(f"  {c['cli_id'][:8]}  {cut(c['title'], 40):<40}  {profile_label(c)}")
        for m in offer:
            where = "" if m.get("project") == folder else f"   (open the {m.get('project')} folder first)"
            lines.append(f"  {m['id'][:8]}  {cut(m.get('title', '?'), 40):<40}  {m.get('writer', '?')}{where}")
        lines += ["", "Continue one here with /sync-session continue <id>."]
        return "\n".join(lines)

    want = [m for m in offer if m["id"].lower().startswith(args.id.lower())]
    if len(want) != 1:
        return (f"No waiting session matches '{args.id}'." if not want
                else f"'{args.id}' matches {len(want)} sessions; type more of the ID.")
    m = want[0]
    if m.get("project") != folder:
        return (f"\"{m.get('title')}\" belongs to the {m.get('project')} project. "
                f"Open that folder in Claude and run /sync-session continue there.")
    got = retrying(store, lambda: sync.pull_chat(store, key, cfg["device"], m["id"], here["cwd"], account_dir))
    cfg.setdefault("chats", {})[m["id"]] = {"project": m.get("project"), "folder": here["cwd"], "since": sync.now()}
    sync.save_config(cfg)
    # Other devices' memory and CLAUDE.md for this project, straight away.
    extras = sync.pull_extras(store, key, cfg["device"], {m.get("project"): here["cwd"]}, cfg.get("options") or {})
    also = f" Instructions/memory from your other devices: {extras} received." if extras else ""
    return (f"{MARK} \"{plain_title(got['title'])}\" is ready on this PC ({got['bytes'] / 2**20:.1f} MB).{also}\n"
            f"Quit Claude from the tray icon and reopen it to see it in the left panel.")


def followed(cfg: dict, chats: list[dict]) -> list[dict]:
    """The sessions this PC follows, with what the sync needs to know about each."""
    out = []
    panel = this_panel(chats)
    for cid, meta in (cfg.get("chats") or {}).items():
        mine = [c for c in chats if c["cli_id"] == cid]
        here = [c for c in mine if c["cwd"] == meta.get("folder")] or mine
        c = max(here, key=lambda c: (same_path(c["entry"].parent, panel), c["last"])) if here else None
        out.append({"cli_id": cid, "folder": meta.get("folder", ""), "cwd": meta.get("folder", ""),
                    "project": meta.get("project", "?"), "title": c["title"] if c else meta.get("project", "?"),
                    "entry": c["entry"] if c else None, "local_id": c["local_id"] if c else None})
    return out


def retitle(chat: dict, title: str) -> str:
    """A rename request for the hook (a line "@@title<TAB>local_id<TAB>title"), when needed."""
    if not chat.get("local_id") or chat.get("title") == title:
        return ""
    return f"\n@@title\t{chat['local_id']}\t{title}"


def _sync(args, chats, only_current: bool) -> tuple[list[tuple[dict, str]], int, int]:
    import sync
    cfg = load_config()
    key = sync.load_key()
    if not cfg.get("device") or not key:
        return [], 0, 0
    todo = followed(cfg, chats)
    if only_current:
        here = current_chat(chats, args.transcript)
        todo = [f for f in todo if here and f["cli_id"] == here["cli_id"]]
    if not todo:
        return [], 0, 0
    store = open_store(cfg)
    results = []
    for f in todo:
        account_dir = Path(os.environ.get("SESSION_SYNC_ACCOUNT_DIR") or (f["entry"].parent if f["entry"] else "."))
        try:
            results.append((f, retrying(store, lambda: sync.sync_chat(store, key, cfg["device"], f, account_dir))))
        except Exception as err:  # one chat failing doesn't stop the rest
            results.append((f, f"error: {err}"))
    projects = {f["project"]: f["folder"] for f in todo}
    options = cfg.get("options") or {}
    sent = retrying(store, lambda: sync.push_extras(store, key, cfg["device"], projects, options))
    got = 0 if only_current else sync.pull_extras(store, key, cfg["device"], projects, options)
    return results, sent, got


SAYS = {
    "sent": "uploaded",
    "received": "new messages arrived (quit Claude from the tray and reopen to see them)",
    "fork-kept-theirs": "both PCs added messages: kept the other PC's version, yours saved as a fork",
    "fork-kept-mine": "both PCs added messages: kept yours, the other PC's saved as a fork",
    "missing": "history file not on this PC",
}


def cmd_sync_all(args, chats, only_current=False):
    results, sent, got = _sync(args, chats, only_current)
    shown = [(f, plain_title(f["title"])) for f, _ in results]
    lines = [f"  {cut(t, 40):<40}  {SAYS.get(r, r)}" for (f, t), (_, r) in zip(shown, results) if r != "same"]
    # Synced titles carry the current marker (older ones had ⇅ or ⇄).
    renames = "".join(retitle(f, marked_title(f["title"])) for f, _ in results)
    if args.quiet:
        return ("\n".join(l.strip() for l in lines) + renames).strip("\n")
    if not results:
        return "No sessions are synced on this PC yet."
    extras = f"\nInstructions/memory: {sent} sent, {got} received." if (sent or got) else ""
    return ("Synced sessions:\n" + "\n".join(lines) if lines else "All synced sessions are up to date.") + extras + renames


def cmd_opened(args, chats):
    """Called when a session opens: sync it, then tell Claude the rules (only for synced sessions)."""
    import sync
    cfg = load_config()
    here = current_chat(chats, args.transcript)
    if not here or here["cli_id"] not in (cfg.get("chats") or {}) or not sync.load_key():
        return ""
    project = cfg["chats"][here["cli_id"]].get("project", "?")
    device = cfg["device"]
    noted = sync.last_noted_device(Path(args.transcript)) if args.transcript else None
    try:
        # Runs in the background of a new window, so it can wait for another run to finish.
        with sync.sync_lock(wait=30):
            remove_old_background()
            _sync(args, chats, only_current=True)
            warn = _pending_warning(cfg, here["cli_id"], this_profile(args, chats))
            store = open_store(cfg)
            last = sync.read_manifest(store, sync.load_key()).get(here["cli_id"], {}).get("writer", "?")
    except sync.Busy:  # still brief Claude; the other run does the syncing
        warn, last = None, "?"
    # The note stays in the session's history, so add it only when the PC changed: the last note
    # named another PC, or the newest upload came from one.
    changed = noted != device or last not in (device, "?")
    rules = sync.rules_text(device, project, last if last != "?" else (noted or "?")) if changed else None
    return json.dumps({"rules": rules, "warning": warn})


def _pending_warning(cfg: dict, cid: str, profile: Path | None = None) -> str | None:
    import sync
    path = sync.sync_home() / "pending.json"
    pending = sync._read_json(path, {})
    p = pending.get(cid)
    if not p:
        return None
    if p.get("from") == cfg.get("device"):  # this PC's own upload is never news
        pending.pop(cid)
        sync._write_json(path, pending)
        return None
    started = claude_app_started(profile)
    if started and started > p["at"]:
        pending.pop(cid)  # the app was restarted since: the view is fresh
        sync._write_json(path, pending)
        return None
    return (f"{MARK} This session has newer messages from {p['from']} than this window shows. "
            f"Quit Claude from the tray and reopen before continuing, or the two copies will fork.")


def claude_app_started(profile: Path | None = None) -> str | None:
    """When this profile's Claude window last started (UTC ISO), to know if its view is fresh."""
    import subprocess
    import desktop
    ps = (desktop.find_window(profile) + "$p = Find-Window | Sort-Object CreationDate | Select-Object -First 1; "
          "if ($p) { $p.CreationDate.ToUniversalTime().ToString('s') + '+00:00' }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=15)
        return r.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def cmd_stop(args, chats):
    import sync
    cfg = load_config()
    key = sync.load_key()
    chat, err = _pick(args, chats)
    if err:
        return err
    if chat["cli_id"] not in (cfg.get("chats") or {}):
        return f"\"{chat['title']}\" isn't synced."
    cfg["chats"].pop(chat["cli_id"])
    sync.save_config(cfg)
    store = open_store(cfg)

    def leave():
        manifest = sync.read_manifest(store, key)
        m = manifest.get(chat["cli_id"])
        if m:
            m["followers"] = [d for d in m.get("followers", []) if d != cfg["device"]]
            if not m["followers"]:
                m["stopped"] = True
            sync.write_manifest(store, key, manifest)
            store.publish(f"stop: {cfg['device']} stopped {chat['cli_id'][:8]}")
    retrying(store, leave)
    plain = plain_title(chat["title"])
    rename = retitle(chat, plain)
    return f"Stopped syncing \"{plain}\". This PC keeps its copy." + rename


PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def setup_missing() -> list[str]:
    """What this PC lacks for setup, as fix-it lines. Installs the one Python package itself."""
    import importlib.util
    import shutil
    import subprocess
    missing = []
    if importlib.util.find_spec("tkinter") is None:
        missing.append("Python's tkinter is missing: reinstall Python from python.org with "
                       "\"tcl/tk and IDLE\" ticked.")
    if importlib.util.find_spec("cryptography") is None:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--user", "--quiet", "cryptography"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            missing.append("Couldn't install the Python package cryptography. Run:  "
                           f"\"{sys.executable}\" -m pip install cryptography")
    if not shutil.which("git"):
        missing.append("git isn't installed. Run:  winget install Git.Git")
    if not shutil.which("gh"):
        missing.append("GitHub CLI isn't installed. Run:  winget install GitHub.cli   then:  gh auth login")
    return missing


def cmd_setup(args, chats):
    """Open the setup window as its own process; the session only gets this note."""
    import subprocess
    missing = setup_missing()
    if missing:
        return ("session-sync can't open setup yet. This PC needs:\n- " + "\n- ".join(missing) +
                "\nThen restart Claude (so it sees the new programs) and run /sync-session setup again.")
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pythonw if pythonw.exists() else sys.executable)
    argv = [exe, str(PLUGIN_ROOT / "core" / "setup_window.py"), str(PLUGIN_ROOT)]
    logs = SYNC_HOME / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / "setup.log"
    flags = 0x00000008 | 0x00000200  # detached, own process group
    with open(log_path, "w", encoding="utf-8") as log:
        kw = dict(stdout=log, stderr=log, stdin=subprocess.DEVNULL, close_fds=True)
        try:
            proc = subprocess.Popen(argv, creationflags=flags | 0x01000000, **kw)  # + break away from Claude's job
        except OSError:
            proc = subprocess.Popen(argv, creationflags=flags, **kw)
    try:
        code = proc.wait(timeout=4)  # a healthy window is still open after 4 s
    except subprocess.TimeoutExpired:
        return ("The session-sync setup window is open. Look for \"session-sync setup\" on the taskbar.\n"
                "Type your passphrase there, never in a session.")
    tail = log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-8:]
    return (f"The setup window closed straight away (exit code {code}). What it said:\n" +
            ("\n".join(tail) or "(nothing)") + f"\nFull log: {log_path}")


def cmd_background(args, chats):
    """Versions before 0.1.6 ran this every 2 minutes from a scheduled task. The task is gone
    now: if an old one still calls in, `locked` has just removed it."""
    return f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] background sync was removed in 0.1.6; its task is off this PC"


def cmd_status(args, chats):
    cfg = load_config()
    if not cfg.get("device"):
        return "This PC isn't set up yet. Run /sync-session setup."
    opts = cfg.get("options") or {}
    on = [n for n, k in (("global CLAUDE.md", "global_claude_md"), ("project CLAUDE.md", "project_claude_md"),
                         ("memory", "memory")) if opts.get(k)]
    return "\n".join([
        f"This device : {cfg['device']}",
        f"Plugin      : session-sync {plugin_version()} (/sync-session update to update)",
        f"Storage     : {(cfg.get('backend') or {}).get('remote', '?')}",
        f"Synced sessions: {len(cfg.get('chats') or {})}",
        f"Also syncing: {', '.join(on) or 'sessions only'}",
    ])


def cmd_restart(args, chats):
    import desktop
    return desktop.restart_claude(this_profile(args, chats))


def claude_cli() -> list[str] | None:
    """The Claude Code command line: on PATH, or the copy the desktop app ships (newest first)."""
    import shutil
    found = shutil.which("claude")
    if found:
        return [found]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        exes = sorted(Path(local).glob("Claude-Data/*/claude-code/*/*/claude.exe"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        if exes:
            return [str(exes[0])]
    return None


def installed_plugin(plugin_id: str) -> dict:
    """What Claude Code has installed for `plugin@marketplace`: {installPath, version, …}."""
    import sync
    data = sync._read_json(HOME / ".claude" / "plugins" / "installed_plugins.json", {})
    rows = (data.get("plugins", data) or {}).get(plugin_id) or [{}]
    return rows[0] if isinstance(rows, list) else rows


def plugin_version() -> str:
    import sync
    return sync._read_json(PLUGIN_ROOT / ".claude-plugin" / "plugin.json", {}).get("version", "?")


def cmd_update(args, chats):
    """Update this plugin from its marketplace."""
    import subprocess
    cache = (HOME / ".claude" / "plugins" / "cache").resolve()
    if cache not in PLUGIN_ROOT.parents:
        return f"session-sync is running from a development copy ({PLUGIN_ROOT}). Update it with git pull."
    plugin, marketplace = PLUGIN_ROOT.parent.name, PLUGIN_ROOT.parent.parent.name
    plugin_id = f"{plugin}@{marketplace}"
    cli = claude_cli()
    if not cli:
        return ("Couldn't find the Claude Code command line. In a terminal, run:\n"
                f"  claude plugin marketplace update {marketplace}\n  claude plugin update {plugin_id}")
    before = installed_plugin(plugin_id).get("version", "?")
    said = []
    for step in (["plugin", "marketplace", "update", marketplace], ["plugin", "update", plugin_id]):
        r = subprocess.run(cli + step, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=300, creationflags=0x08000000 if os.name == "nt" else 0)
        said.append((r.stdout + r.stderr).strip())
        if r.returncode != 0:
            return f"Updating session-sync failed at `claude {' '.join(step)}`:\n{said[-1][-800:]}"
    now = installed_plugin(plugin_id)
    after = now.get("version", "?")
    if after == before:
        return f"session-sync is already up to date (version {after})."
    return (f"session-sync updated from {before} to {after}. "
            "Restart Claude (quit from the tray icon and reopen) to finish.")


def cmd_uninstall(args, chats):
    import shutil
    import desktop
    import sync
    desktop.remove_task()  # an old version's background task, if any
    shutil.rmtree(sync.sync_home(), ignore_errors=True)
    return ("Removed this PC's session-sync settings and key.\n"
            "Your sessions stay where they are. You can now remove the plugin.")


def cmd_dev_setup(args, chats):
    """Test-only setup without the window: passphrase from SESSION_SYNC_PASSPHRASE."""
    import sync
    from store_git import GitStore
    if not (args.remote and args.device and os.environ.get("SESSION_SYNC_PASSPHRASE")):
        return "dev-setup needs --remote, --device and SESSION_SYNC_PASSPHRASE."
    store = GitStore(args.remote, sync.sync_home() / "cache" / "github").open()
    pw = os.environ["SESSION_SYNC_PASSPHRASE"]
    joined = sync.storage_exists(store)
    key = sync.join_storage(store, pw, args.device) if joined else sync.create_storage(store, pw, args.device)
    cfg = load_config()
    cfg.update(device=args.device, backend={"kind": "github", "remote": args.remote})
    cfg.setdefault("options", {"global_claude_md": False, "project_claude_md": True, "memory": True})
    sync.save_config(cfg)
    sync.save_key(key)
    return f"{'Joined' if joined else 'Created'} storage as {args.device}."


HELP = """/sync-session: keep chosen sessions in sync across your devices (no tokens used).

  /sync-session              start syncing this session (or update it)
  /sync-session <id>         start syncing a session by ID
  /sync-session recent       your latest sessions with their IDs
  /sync-session info [id]    details of this session (or one by ID)
  /sync-session list         sessions that are synced
  /sync-session continue     pick a synced session from another PC or profile to continue here
  /sync-session sync         bring every synced session up to date now
  /sync-session stop [id]    stop syncing this session (this PC keeps its copy)
  /sync-session setup        open the setup window (settings: same window)
  /sync-session status       this PC's name, storage and plugin version
  /sync-session restart      quit and reopen Claude to show synced changes
  /sync-session update       update this plugin to its latest version
  /sync-session uninstall    remove this PC's session-sync settings"""


# Commands that touch the storage clone, state.json or config.json run one at a time on a PC.
# ("opened" takes the lock itself, so it can still brief Claude when busy. "background" is only
# called by an older version's scheduled task, which the lock's cleanup then removes.)
LOCKED = {"start", "continue", "stop", "sync", "sync-this", "background", "dev-setup", "update"}


def remove_old_background() -> None:
    """Background sync was removed in 0.1.6. Take an older version's scheduled task, its
    launcher and its settings off this PC (once: afterwards there's nothing left to find)."""
    import desktop
    import sync
    home = sync.sync_home()
    cfg = sync.load_config()
    launcher = home / "run.py"
    if not (launcher.exists() or "plugin_root" in cfg or "background" in (cfg.get("options") or {})):
        return
    desktop.remove_task()
    launcher.unlink(missing_ok=True)
    cfg.pop("plugin_root", None)
    (cfg.get("options") or {}).pop("background", None)
    sync.save_config(cfg)


def locked(cmd: str, handler, args, chats) -> str:
    import sync
    automatic = cmd == "sync-this" and args.quiet
    try:
        # Automatic runs skip when busy: the run holding the lock covers them.
        with sync.sync_lock(wait=0 if automatic else 30):
            remove_old_background()
            return handler(args, chats)
    except sync.Busy:
        if automatic:
            return ""
        return "Another sync is running on this PC right now. Try again in a minute."


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="sync-session", add_help=False)
    p.add_argument("command", nargs="?", default="start")
    p.add_argument("id", nargs="?")
    p.add_argument("--transcript")
    p.add_argument("--limit", type=int, default=15)
    p.add_argument("--remote")
    p.add_argument("--device")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    args, _ = p.parse_known_args(argv)

    chats = load_chats()
    handlers = {"start": cmd_start, "recent": cmd_recent, "info": cmd_info, "list": cmd_list,
                "continue": cmd_continue, "stop": cmd_stop, "sync": cmd_sync_all,
                "sync-this": lambda a, c: cmd_sync_all(a, c, only_current=True),
                "opened": cmd_opened, "setup": cmd_setup, "settings": cmd_setup, "status": cmd_status,
                "background": cmd_background, "restart": cmd_restart, "uninstall": cmd_uninstall,
                "update": cmd_update,
                "dev-setup": cmd_dev_setup}
    cmd = args.command.lower()
    if cmd not in handlers and cmd not in ("help", "-h", "--help") and resolve(chats, cmd):
        args.id, cmd = args.command, "start"  # /sync-session <id>
    try:
        if cmd in ("help", "-h", "--help"):
            out = HELP
        elif cmd in LOCKED:
            out = locked(cmd, handlers[cmd], args, chats)
        elif cmd in handlers:
            out = handlers[cmd](args, chats)
        else:
            out = f"'{args.command}' isn't built yet.\n\n{HELP}"
    except Exception as err:  # shown to the person, never a raw traceback
        out = f"session-sync: {err}"
    sys.stdout.write(out + "\n")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main(sys.argv[1:]))
