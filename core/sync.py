"""Uploading sessions to the storage, and the storage's shared files.

Storage layout (same for every backend):
  storage.json            format, passphrase salt (not secret)
  keycheck.enc            proves a passphrase is the right one
  devices.json            device name -> last seen
  sessions.enc               encrypted list of synced sessions
  sessions/<id>/meta.json    keyed fingerprints + sizes of each piece, last writer
  sessions/<id>/<piece>.enc  transcript/000.enc …, side.enc, sidebar.enc, checkpoints.enc
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
from pathlib import Path

import bundle

FORMAT = 1


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- local files

def sync_home() -> Path:
    return Path(os.environ.get("SESSION_SYNC_HOME") or Path.home() / ".claude-sync")


def claude_dir() -> Path:
    """~/.claude, overridable so tests never touch the real one."""
    return Path(os.environ.get("SESSION_SYNC_CLAUDE_DIR") or Path.home() / ".claude")


def encode_folder(path: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in path)


def load_state() -> dict:
    return _read_json(sync_home() / "state.json", {})


def save_state(state: dict) -> None:
    _write_json(sync_home() / "state.json", state)


def _read_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


class Busy(Exception):
    """Another session-sync run on this PC holds the lock."""


class sync_lock:
    """One sync at a time on this PC: every run that touches the storage clone, state.json or
    config.json holds this. It's an OS file lock, so a crashed run never leaves it stuck.
    Waits up to `wait` seconds, then raises Busy."""

    def __init__(self, wait: float = 0.0):
        self.wait, self.f = wait, None

    def _try(self) -> bool:
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def __enter__(self):
        import time
        p = sync_home() / "sync.lock"
        p.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(p, "a+b")
        deadline = time.monotonic() + self.wait
        while not self._try():
            if time.monotonic() >= deadline:
                self.f.close()
                self.f = None
                raise Busy("another session-sync run is busy on this PC")
            time.sleep(0.2)
        return self

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self.f.close()
        self.f = None
        return False


def load_config() -> dict:
    return _read_json(sync_home() / "config.json", {})


def save_config(cfg: dict) -> None:
    _write_json(sync_home() / "config.json", cfg)


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Windows DPAPI: only this Windows user on this PC can unlock the result."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src, out = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):  # 0x1: no UI
        raise OSError("Windows couldn't lock/unlock the sync key")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def load_key() -> bytes | None:
    try:
        raw = (sync_home() / "key").read_text().strip()
        if raw.startswith("dpapi:"):
            return _dpapi(base64.b64decode(raw[6:]), protect=False)
        return bytes.fromhex(raw)
    except (OSError, ValueError):
        return None


def save_key(key: bytes) -> None:
    p = sync_home() / "key"
    p.parent.mkdir(parents=True, exist_ok=True)
    text = "dpapi:" + base64.b64encode(_dpapi(key, protect=True)).decode() if os.name == "nt" else key.hex()
    p.write_text(text)


# ---------------------------------------------------------------- storage setup

class SetupError(Exception):
    pass


def storage_exists(store) -> bool:
    return store.read("storage.json") is not None


def create_storage(store, passphrase: str, device: str) -> bytes:
    """First device: make the salt and key check. Returns the key."""
    if storage_exists(store):
        raise SetupError("storage already set up; join it instead")
    salt = bundle.new_salt()
    key = bundle.derive_key(passphrase, salt)
    store.write("storage.json", json.dumps(
        {"format": FORMAT, "salt": base64.b64encode(salt).decode(), "created": now(), "by": device},
        indent=2).encode())
    store.write("keycheck.enc", bundle.make_keycheck(key))
    store.write("README.md", b"# Encrypted data for the session-sync Claude Code plugin\n\n"
                             b"Everything here except the small JSON bookkeeping is encrypted with your "
                             b"passphrase. Do not edit by hand.\n")
    _touch_device(store, device)
    write_manifest(store, key, {})
    store.publish(f"setup: storage created by {device}")
    return key


def join_storage(store, passphrase: str, device: str) -> bytes:
    """Later devices: check the passphrase against the storage. Returns the key."""
    info = json.loads(store.read("storage.json") or b"{}")
    if info.get("format") != FORMAT:
        raise SetupError("no session-sync storage found here")
    key = bundle.derive_key(passphrase, base64.b64decode(info["salt"]))
    if not bundle.check_key(key, store.read("keycheck.enc") or b""):
        raise SetupError("passphrase doesn't match your other devices")
    _touch_device(store, device)
    store.publish(f"setup: {device} joined")
    return key


def _touch_device(store, device: str) -> None:
    devices = json.loads(store.read("devices.json") or b"{}")
    devices.setdefault(device, {})["last_seen"] = now()
    store.write("devices.json", json.dumps(devices, indent=2, sort_keys=True).encode())


# ---------------------------------------------------------------- manifest

def read_manifest(store, key: bytes) -> dict:
    blob = store.read("chats.enc")
    return json.loads(bundle.decrypt(key, blob, "manifest")) if blob else {}


def write_manifest(store, key: bytes, manifest: dict) -> None:
    store.write("chats.enc", bundle.encrypt(key, json.dumps(manifest, sort_keys=True).encode(), "manifest"))


# ---------------------------------------------------------------- push one chat

def project_name(cwd: str) -> str:
    return Path(cwd).name or "project"


def push_chat(store, key: bytes, device: str, chat: dict) -> dict:
    """Upload what changed in one session. Returns a short summary."""
    cid = chat["cli_id"]
    transcript: Path = chat["transcript"]
    side = transcript.with_suffix("")  # <project>/<id>/ folder
    checkpoints = claude_dir() / "file-history" / cid
    pieces = bundle.pack_chat(transcript, side, checkpoints, chat.get("entry"))

    base = f"chats/{cid}"
    meta = json.loads(store.read(f"{base}/meta.json") or b"{}")
    old = meta.get("pieces", {})
    if not pieces["sidebar"] and "sidebar" in old:  # no left-panel entry here: keep the stored one
        del pieces["sidebar"]
    sent = 0
    sent_bytes = 0
    new_meta = {}
    for name, data in pieces.items():
        fp = bundle.fingerprint(key, data)
        new_meta[name] = {"fp": fp, "size": len(data)}
        if old.get(name, {}).get("fp") != fp:
            blob = bundle.encrypt(key, data, f"{cid}/{name}")
            store.write(f"{base}/{name}.enc", blob)
            sent += 1
            sent_bytes += len(blob)
    if "sidebar" not in pieces and "sidebar" in old:
        new_meta["sidebar"] = old["sidebar"]
    gone = set(old) - set(pieces) - {"sidebar"}
    for name in gone:  # pieces that no longer exist
        store.remove(f"{base}/{name}.enc")

    manifest = read_manifest(store, key)
    known = manifest.get(cid, {})
    if not sent and not gone and known.get("title") == chat["title"] and device in known.get("followers", []):
        _remember(cid, new_meta, len(transcript_bytes_complete(transcript)))  # the storage has exactly this
        return {"pieces": len(pieces), "sent": 0, "bytes": 0, "published": False}

    store.write(f"{base}/meta.json", json.dumps(
        {"pieces": new_meta, "writer": device, "updated": now()}, indent=2, sort_keys=True).encode())

    entry = manifest.setdefault(cid, {"followers": []})
    entry.update(title=chat["title"], project=project_name(chat["cwd"]), writer=device, updated=now())
    if device not in entry["followers"]:
        entry["followers"].append(device)
    write_manifest(store, key, manifest)
    _touch_device(store, device)

    entry["folder"] = chat["cwd"]  # the writer's folder, for path rewriting elsewhere
    write_manifest(store, key, manifest)
    published = store.publish(f"sync: {cid[:8]} from {device} ({sent} piece{'s' * (sent != 1)})")
    _remember(cid, new_meta, len(transcript_bytes_complete(transcript)))
    return {"pieces": len(pieces), "sent": sent, "bytes": sent_bytes, "published": published}


def transcript_bytes_complete(transcript: Path) -> bytes:
    data = transcript.read_bytes()
    return data[: data.rfind(b"\n") + 1]


def _remember(cid: str, pieces_meta: dict, length: int) -> None:
    """What this PC last sent or received for a session (to spot changes later)."""
    state = load_state()
    state[cid] = {"pieces": {n: m["fp"] for n, m in pieces_meta.items()}, "length": length, "at": now()}
    save_state(state)


# ---------------------------------------------------------------- pull one chat

from marks import MARK, marked_title, plain_title  # noqa: E402,F401


def available_chats(store, key: bytes, device: str, have: set[str]) -> list[dict]:
    """Synced sessions this PC doesn't have yet, newest first."""
    out = []
    for cid, m in read_manifest(store, key).items():
        if cid in have or m.get("stopped"):
            continue
        out.append({"id": cid, **m})
    return sorted(out, key=lambda m: m.get("updated", ""), reverse=True)


def _rewrite_folder(data: bytes, old: str, new: str) -> bytes:
    """Swap the writer's project folder for this PC's, raw and JSON-escaped."""
    if not old or old == new:
        return data
    pairs = [(old, new), (json.dumps(old)[1:-1], json.dumps(new)[1:-1])]
    for a, b in pairs:
        data = data.replace(a.encode("utf-8"), b.encode("utf-8"))
    return data


def _sidebar_for_here(raw: bytes, cwd: str) -> dict:
    d = json.loads(raw)
    for k in ("cwd", "originCwd", "gitAnchorsFolderRealpath"):
        if k in d:
            d[k] = cwd
    if isinstance(d.get("folderPlace"), dict):
        d["folderPlace"] = {**d["folderPlace"], "cwd": cwd, "realPath": cwd}
    d.pop("bridgeSessionIds", None)          # the other PC's Remote Control link
    d["remoteMcpServersConfig"] = []        # the other account's connectors
    d["isArchived"] = False
    title = d.get("title") or "Synced session"
    d["title"] = marked_title(title)
    d["titleSource"] = "user"
    return d


def pull_chat(store, key: bytes, device: str, cid: str, cwd: str, account_dir: Path,
              update_only: bool = False) -> dict:
    """Bring a synced session into this PC: history, side folder, undo history, left panel."""
    base = f"chats/{cid}"
    meta = json.loads(store.read(f"{base}/meta.json") or b"{}").get("pieces", {})
    if not meta:
        raise SetupError("that session isn't in the storage")

    def piece(name: str) -> bytes:
        data = bundle.decrypt(key, store.read(f"{base}/{name}.enc") or b"", f"{cid}/{name}")
        if bundle.fingerprint(key, data) != meta[name]["fp"]:
            raise SetupError(f"piece {name} doesn't match its fingerprint; sync again")
        return data

    manifest = read_manifest(store, key)
    writer_folder = manifest.get(cid, {}).get("folder", "")
    names = sorted(n for n in meta if n.startswith("transcript/"))
    history = _rewrite_folder(b"".join(piece(n) for n in names), writer_folder, cwd)

    project_dir = claude_dir() / "projects" / encode_folder(cwd)
    target = project_dir / f"{cid}.jsonl"
    if not update_only and target.exists() and len(transcript_bytes_complete(target)) > len(history):
        raise SetupError("this PC has a longer copy of that session; not overwriting it")
    project_dir.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".jsonl.sync-tmp")
    tmp.write_bytes(history)
    tmp.replace(target)

    if meta.get("side", {}).get("size"):
        bundle.unpack_dir(piece("side"), project_dir / cid)
    if meta.get("checkpoints", {}).get("size"):
        bundle.unpack_dir(piece("checkpoints"), claude_dir() / "file-history" / cid)

    entry_written = None
    if update_only:  # the app owns its left-panel entry once the chat is here
        _remember(cid, meta, len(history))
        return {"title": manifest.get(cid, {}).get("title", "?"), "transcript": target, "entry": None,
                "bytes": len(history)}
    if meta.get("sidebar", {}).get("size"):
        d = _sidebar_for_here(piece("sidebar"), cwd)
        entry = account_dir / f"{d.get('sessionId') or 'local_' + cid}.json"
        if entry.exists():  # keep a copy of what we replace
            backup = sync_home() / "backups" / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            backup.mkdir(parents=True, exist_ok=True)
            (backup / entry.name).write_bytes(entry.read_bytes())
        entry.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
        entry_written = entry

    m = manifest.setdefault(cid, {"followers": []})
    if device not in m.setdefault("followers", []):
        m["followers"].append(device)
    write_manifest(store, key, manifest)
    _touch_device(store, device)
    store.publish(f"follow: {device} picked up {cid[:8]}")
    _remember(cid, meta, len(history))
    return {"title": manifest[cid].get("title", "?"), "transcript": target, "entry": entry_written,
            "bytes": len(history)}


# ---------------------------------------------------------------- keeping chats in step

# Lines the app adds just by opening a chat. They never count as new work.
HOUSEKEEPING = {"custom-title", "ai-title", "mode", "atis-latch", "tools-used", "derived-from",
                "cost-state", "last-prompt", "queue-operation", "summary", "file-history-snapshot"}


def only_housekeeping(extra: bytes) -> bool:
    for line in extra.splitlines():
        if not line.strip():
            continue
        try:
            if json.loads(line).get("type") not in HOUSEKEEPING:
                return False
        except ValueError:
            return False
    return True


def remote_pieces(store, cid: str) -> dict:
    meta = json.loads(store.read(f"chats/{cid}/meta.json") or b"{}").get("pieces", {})
    return {n: m["fp"] for n, m in meta.items()}


def remote_writer(store, cid: str) -> str:
    """The device that uploaded the stored copy of one session."""
    return json.loads(store.read(f"chats/{cid}/meta.json") or b"{}").get("writer", "")


def _remote_history(store, key: bytes, cid: str, cwd: str) -> bytes:
    meta = json.loads(store.read(f"chats/{cid}/meta.json") or b"{}")
    names = sorted(n for n in meta.get("pieces", {}) if n.startswith("transcript/"))
    raw = b"".join(bundle.decrypt(key, store.read(f"chats/{cid}/{n}.enc") or b"", f"{cid}/{n}") for n in names)
    writer_folder = read_manifest(store, key).get(cid, {}).get("folder", "")
    return _rewrite_folder(raw, writer_folder, cwd)


def save_fork(history: bytes, cid: str, cwd: str, account_dir: Path | None, title: str, source: str) -> str:
    """Keep a copy of one side of a clash as its own session on this PC (not synced)."""
    import uuid
    new_cid = str(uuid.uuid4())
    project_dir = claude_dir() / "projects" / encode_folder(cwd)
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / f"{new_cid}.jsonl").write_bytes(history.replace(cid.encode(), new_cid.encode()))
    if account_dir and account_dir.is_dir():
        olds = [p for p in account_dir.glob("local_*.json")
                if json.loads(p.read_text(encoding="utf-8")).get("cliSessionId") == cid]
        if olds:
            d = json.loads(olds[0].read_text(encoding="utf-8"))
            new_local = f"local_{uuid.uuid4()}"
            base_title = plain_title(title or d.get("title") or "chat")
            d.update(sessionId=new_local, cliSessionId=new_cid, lastAssistantCliSessionId=new_cid,
                     title=f"{base_title} (fork, {source})", titleSource="user", isArchived=False)
            d.pop("bridgeSessionIds", None)
            (account_dir / f"{new_local}.json").write_text(json.dumps(d, indent=2, ensure_ascii=False),
                                                         encoding="utf-8")
    return new_cid


def add_pending(cid: str, title: str, source: str) -> None:
    if source == (load_config().get("device") or ""):
        return  # this PC's own upload is never news
    p = sync_home() / "pending.json"
    pending = _read_json(p, {})
    pending[cid] = {"title": title, "from": source, "at": now()}
    _write_json(p, pending)


def sync_chat(store, key: bytes, device: str, chat: dict, account_dir: Path | None) -> str:
    """Bring one followed session in step. Returns what happened:
    same | sent | received | fork-kept-theirs | fork-kept-mine | missing."""
    cid, cwd = chat["cli_id"], chat["folder"]
    target = claude_dir() / "projects" / encode_folder(cwd) / f"{cid}.jsonl"
    if not target.exists():
        return "missing"
    seen = load_state().get(cid, {})
    local = transcript_bytes_complete(target)
    base_len = seen.get("length", 0)
    grew = len(local) != base_len
    soft = grew and len(local) > base_len and only_housekeeping(local[base_len:])
    mine_changed = grew and not soft
    theirs = remote_pieces(store, cid)
    theirs_changed = theirs != seen.get("pieces", {})
    manifest = read_manifest(store, key).get(cid, {})
    source = manifest.get("writer", "another device")

    if not theirs_changed and not grew:
        return "same"
    if theirs_changed and remote_writer(store, cid) == device:
        # The stored copy is this PC's own upload (e.g. state.json missed it). If this PC's history
        # still contains it, nothing arrived: just upload whatever is newer here.
        if local.startswith(_remote_history(store, key, cid, cwd)):
            r = push_chat(store, key, device, {**chat, "cwd": cwd, "transcript": target})
            return "sent" if r["published"] else "same"
    if not theirs_changed:  # only this PC moved on (or just housekeeping)
        push_chat(store, key, device, {**chat, "cwd": cwd, "transcript": target})
        return "sent"
    if not mine_changed:  # only the other PC moved on
        remote = _remote_history(store, key, cid, cwd)
        diverged = not remote.startswith(local[:base_len])  # replaced, not just extended
        if diverged:
            save_fork(local, cid, cwd, account_dir, chat["title"], "this PC")
        pull_chat(store, key, device, cid, cwd, account_dir or Path("."), update_only=True)
        add_pending(cid, chat["title"], source)
        return "fork-kept-theirs" if diverged else "received"

    # Both moved on: the longer history stays the chat, the other is kept as a fork.
    remote = _remote_history(store, key, cid, cwd)
    if len(remote) >= len(local):
        save_fork(local, cid, cwd, account_dir, chat["title"], "this PC")
        pull_chat(store, key, device, cid, cwd, account_dir or Path("."), update_only=True)
        add_pending(cid, chat["title"], source)
        return "fork-kept-theirs"
    save_fork(remote, cid, cwd, account_dir, chat["title"], source)
    push_chat(store, key, device, {**chat, "cwd": cwd, "transcript": target})
    return "fork-kept-mine"


# ---------------------------------------------------------------- memory and CLAUDE.md

import re
import shutil
import subprocess

DEVICE_BLOCK = re.compile(r"<!--\s*device:\s*[\w.-]+\s*-->.*?<!--\s*/device\s*-->\s*", re.S)
DEVICE_HEADER = re.compile(r"\A---\s*\n(?:.*\n)*?\s*device:\s*\S+.*\n(?:.*\n)*?---", re.M)


def strip_device_only(text: str) -> str:
    """Drop CLAUDE.md blocks tagged for one device."""
    return DEVICE_BLOCK.sub("", text)


def is_device_only_note(text: str) -> bool:
    """A memory note whose header says `device: <name>` stays on that device."""
    return bool(DEVICE_HEADER.match(text))


def git_tracked(folder: str, name: str) -> bool:
    r = subprocess.run(["git", "-C", folder, "ls-files", "--error-unmatch", name], capture_output=True)
    return r.returncode == 0


def _put_if_changed(store, key: bytes, rel: str, data: bytes, seen: dict) -> bool:
    fp = bundle.fingerprint(key, data)
    if seen.get(rel) == fp and store.read(rel) is not None:
        return False
    store.write(rel, bundle.encrypt(key, data, rel))
    seen[rel] = fp
    return True


def push_extras(store, key: bytes, device: str, projects: dict[str, str], options: dict) -> int:
    """Upload this PC's own instructions and memory, labelled with its name. Returns pieces sent."""
    state = load_state()
    seen = state.setdefault("_extras", {})
    sent = 0
    base = f"devices/{device}"
    if options.get("global_claude_md"):
        g = claude_dir() / "CLAUDE.md"
        if g.exists():
            sent += _put_if_changed(store, key, f"{base}/CLAUDE.global.enc",
                                    strip_device_only(g.read_text(encoding="utf-8")).encode("utf-8"), seen)
    for name, folder in projects.items():
        if options.get("memory", True):
            mem = claude_dir() / "projects" / encode_folder(folder) / "memory"
            files = {}
            if mem.is_dir():
                for f in mem.rglob("*.md"):
                    text = f.read_text(encoding="utf-8", errors="replace")
                    if not is_device_only_note(text):
                        files[f.relative_to(mem).as_posix()] = text.encode("utf-8")
            if files:
                sent += _put_if_changed(store, key, f"{base}/projects/{name}/memory.enc",
                                        bundle.pack_files(files), seen)
        if options.get("project_claude_md", True):
            files = {}
            for md in ("CLAUDE.md", "CLAUDE.local.md"):
                p = Path(folder) / md
                if p.exists() and not git_tracked(folder, md):  # git-first: tracked files travel by git
                    files[md] = strip_device_only(p.read_text(encoding="utf-8")).encode("utf-8")
            if files:
                sent += _put_if_changed(store, key, f"{base}/projects/{name}/CLAUDE.enc",
                                        bundle.pack_files(files), seen)
    if sent:
        store.publish(f"extras: {device} instructions/memory ({sent})")
        save_state(state)  # only once it's really in the storage
    return sent


def pull_extras(store, key: bytes, device: str, projects: dict[str, str], options: dict) -> int:
    """Lay other devices' instructions and memory beside this PC's, read-only, labelled."""
    got = 0
    others = sorted({p.split("/")[1] for p in store.list("devices") if p.count("/") >= 2} - {device})
    for dev in others:
        out = claude_dir() / "sync" / dev
        g = store.read(f"devices/{dev}/CLAUDE.global.enc")
        if g and options.get("global_claude_md"):
            out.mkdir(parents=True, exist_ok=True)
            (out / f"CLAUDE.global.{dev}.md").write_bytes(bundle.decrypt(key, g, f"devices/{dev}/CLAUDE.global.enc"))
            got += 1
        for name in projects:
            rel = f"devices/{dev}/projects/{name}"
            mem = store.read(f"{rel}/memory.enc")
            if mem and options.get("memory", True):
                dest = out / name / f"memory.{dev}"
                shutil.rmtree(dest, ignore_errors=True)  # an exact mirror: deletions carry over
                bundle.unpack_dir(bundle.decrypt(key, mem, f"{rel}/memory.enc"), dest)
                got += 1
            cl = store.read(f"{rel}/CLAUDE.enc")
            if cl and options.get("project_claude_md", True):
                dest = out / name
                dest.mkdir(parents=True, exist_ok=True)
                tmp = dest / ".claude-md-tmp"
                shutil.rmtree(tmp, ignore_errors=True)
                for f in bundle.unpack_dir(bundle.decrypt(key, cl, f"{rel}/CLAUDE.enc"), tmp):
                    stem = f.stem  # CLAUDE or CLAUDE.local
                    f.replace(dest / f"{stem}.{dev}.md")
                shutil.rmtree(tmp, ignore_errors=True)
                got += 1
    return got


# Kept short: it's added to the session only when the PC changes, and stays in its history.
RULES = """session-sync: this session is synced across PCs (this PC: {device}; it last came from {last}).
- Files, folders, servers and terminals the session mentions may be on the other PC: check before using them, and check git status before trusting earlier code.
- Other PCs' memory and CLAUDE.md are read-only copies under {sync_dir}; read them only when the session refers to something you don't know. Save memories only to this PC's memory, without PC-specific paths or secrets (tag a note `device: {device}` if it only applies here).
- Start your next reply by saying which PC the session last came from."""

NOTED = re.compile(r"this PC: ([\w.-]+)[;)]")


def rules_text(device: str, project: str, last_writer: str) -> str:
    """The note for Claude. Other PCs' memory indexes stay in their files (read when needed)."""
    return RULES.format(device=device, sync_dir=claude_dir() / "sync", last=last_writer)


def last_noted_device(transcript: Path) -> str | None:
    """The PC named in the newest session-sync note in a session's history, if any."""
    try:
        lines = transcript.read_bytes().splitlines()
    except OSError:
        return None
    for raw in reversed(lines):
        if b"plugin_note" not in raw or b"session-sync" not in raw:
            continue
        try:
            att = json.loads(raw).get("attachment") or {}
        except ValueError:
            continue
        if att.get("type") != "plugin_note" or att.get("plugin") != "session-sync":
            continue
        found = NOTED.findall(json.dumps(att, ensure_ascii=False))
        if found:
            return found[-1]
    return None
