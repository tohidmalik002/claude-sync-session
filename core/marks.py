"""The marker at the front of a synced session's title in the left panel."""
from __future__ import annotations

MARK = "\U0001f503"  # 🔃 (titles can't be coloured, so a coloured emoji)
OLD_MARKS = ("⇅", "⇄")  # ⇅ ⇄, used before


def plain_title(title: str) -> str:
    """The title without any sync marker, old or new (however many there are)."""
    t = (title or "").strip()
    while t.startswith((MARK, *OLD_MARKS)):
        t = t[1:].lstrip().lstrip("️").lstrip()  # also an emoji variation selector
    return t


def marked_title(title: str) -> str:
    """The title with exactly one current marker at the front, then one space."""
    return f"{MARK} {plain_title(title)}"
