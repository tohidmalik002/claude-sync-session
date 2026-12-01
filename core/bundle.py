"""Packing a session for upload: split, compress, encrypt. And the reverse.

Rules this module keeps:
- Encryption is AES-256-GCM with a key derived from the passphrase by scrypt.
  Each blob is bound to its place (session id + piece name) as associated data,
  so a blob can't be swapped into another session or slot unnoticed.
- The transcript is split at line ends into ~5 MB pieces. Pieces depend only
  on the bytes before them, so as a session grows only the last piece changes.
- A trailing line without its newline (the app mid-write) is left for the
  next round, never uploaded half-written.
- Fingerprints are keyed (HMAC), so the storage can't confirm guesses about
  the content from them.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import zlib
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"SSY1"
CHUNK_BYTES = 5 * 1024 * 1024
KEYCHECK_PLAIN = b"session-sync key check v1"
SCRYPT = dict(n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)


class WrongKey(Exception):
    """The passphrase doesn't match, or the blob was altered or moved."""


# ---------------------------------------------------------------- keys

def new_salt() -> bytes:
    return os.urandom(16)


def derive_key(passphrase: str, salt: bytes) -> bytes:
    if not passphrase:
        raise ValueError("empty passphrase")
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, **SCRYPT)


def make_keycheck(key: bytes) -> bytes:
    return encrypt(key, KEYCHECK_PLAIN, "keycheck")


def check_key(key: bytes, keycheck: bytes) -> bool:
    try:
        return decrypt(key, keycheck, "keycheck") == KEYCHECK_PLAIN
    except WrongKey:
        return False


def fingerprint(key: bytes, data: bytes) -> str:
    return hmac.new(key, data, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- blobs

def encrypt(key: bytes, data: bytes, place: str) -> bytes:
    nonce = os.urandom(12)
    sealed = AESGCM(key).encrypt(nonce, zlib.compress(data, 6), place.encode("utf-8"))
    return MAGIC + nonce + sealed


def decrypt(key: bytes, blob: bytes, place: str) -> bytes:
    if blob[:4] != MAGIC or len(blob) < 4 + 12 + 16:
        raise WrongKey("not a session-sync blob")
    try:
        packed = AESGCM(key).decrypt(blob[4:16], blob[16:], place.encode("utf-8"))
    except InvalidTag as err:
        raise WrongKey("wrong passphrase, or the piece was altered") from err
    return zlib.decompress(packed)


# ---------------------------------------------------------------- transcript

def split_transcript(data: bytes, limit: int = CHUNK_BYTES) -> list[bytes]:
    """Complete lines only, cut into pieces of at least `limit` bytes (last smaller)."""
    end = data.rfind(b"\n") + 1  # drop a half-written last line
    pieces: list[bytes] = []
    start = pos = 0
    while pos < end:
        nl = data.index(b"\n", pos) + 1
        pos = nl
        if pos - start >= limit:
            pieces.append(data[start:pos])
            start = pos
    if start < end:
        pieces.append(data[start:end])
    return pieces


def join_transcript(pieces: list[bytes]) -> bytes:
    return b"".join(pieces)


# ---------------------------------------------------------------- folders

def pack_files(files: dict[str, bytes]) -> bytes:
    """{relative path: content} as one deterministic byte string."""
    out = bytearray()
    for rel_s in sorted(files):
        rel, body = rel_s.encode("utf-8"), files[rel_s]
        out += len(rel).to_bytes(4, "big") + rel + len(body).to_bytes(8, "big") + body
    return bytes(out)


def pack_dir(folder: Path | None) -> bytes:
    """A folder as one deterministic byte string (same files -> same bytes)."""
    if not (folder and folder.is_dir()):
        return b""
    return pack_files({f.relative_to(folder).as_posix(): f.read_bytes()
                       for f in folder.rglob("*") if f.is_file()})


def unpack_dir(blob: bytes, dest: Path) -> list[Path]:
    written: list[Path] = []
    i = 0
    root = dest.resolve()
    while i < len(blob):
        n = int.from_bytes(blob[i:i + 4], "big"); i += 4
        rel = blob[i:i + n].decode("utf-8"); i += n
        m = int.from_bytes(blob[i:i + 8], "big"); i += 8
        target = (dest / rel).resolve()
        if root not in target.parents:
            raise ValueError(f"refusing path outside {dest}: {rel}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob[i:i + m]); i += m
        written.append(target)
    return written


# ---------------------------------------------------------------- whole chat

def pack_chat(transcript: Path, side_dir: Path | None, checkpoints_dir: Path | None,
              sidebar_entry: Path | None) -> dict[str, bytes]:
    """Plain pieces of one session, named as they're stored: transcript/000, side, ..."""
    pieces = {f"transcript/{i:03d}": p for i, p in enumerate(split_transcript(transcript.read_bytes()))}
    pieces["side"] = pack_dir(side_dir)
    pieces["checkpoints"] = pack_dir(checkpoints_dir)
    pieces["sidebar"] = sidebar_entry.read_bytes() if sidebar_entry and sidebar_entry.exists() else b""
    return pieces


def seal_pieces(key: bytes, chat_id: str, pieces: dict[str, bytes]) -> dict[str, dict]:
    """Encrypt each piece; returns {name: {"blob", "fp", "size"}}."""
    return {
        name: {"blob": encrypt(key, data, f"{chat_id}/{name}"),
               "fp": fingerprint(key, data), "size": len(data)}
        for name, data in pieces.items()
    }


def open_piece(key: bytes, chat_id: str, name: str, blob: bytes) -> bytes:
    return decrypt(key, blob, f"{chat_id}/{name}")
