"""The optional ``applies_when`` field of lessons and decisions.

One short line saying in which situation an entry applies. Entries without
it behave exactly as before; nothing is backfilled.
"""
from __future__ import annotations

import unicodedata
from typing import Any, Callable, Mapping

FIELD = "applies_when"
MAX_CHARS = 200
# Entry kinds that carry the field.
KINDS = ("lesson", "decision")


def clean(value: Any) -> str:
    """The text on one line: control characters dropped, whitespace collapsed."""
    if not isinstance(value, str):
        return ""
    kept = [" " if unicodedata.category(ch).startswith("C") else ch for ch in value]
    return " ".join("".join(kept).split())


def prepare(entry: dict, *, item_id: str = "") -> dict | None:
    """Normalize ``entry[applies_when]`` in place; a refusal dict when it cannot be stored.

    Absent, ``None`` or blank: the key is removed (the entry has no condition).
    Not a string, or longer than the limit after cleaning: refused, nothing changed.
    """
    if FIELD not in entry:
        return None
    value = entry[FIELD]
    if value is None:
        entry.pop(FIELD)
        return None
    if not isinstance(value, str):
        return _refusal("applies_when_invalid", "applies_when must be a short text", item_id)
    text = clean(value)
    if not text:
        entry.pop(FIELD)
        return None
    if len(text) > MAX_CHARS:
        return _refusal(
            "applies_when_too_long",
            f"applies_when is limited to {MAX_CHARS} characters; shorten it and resend",
            item_id,
            length=len(text),
        )
    entry[FIELD] = text
    return None


def prepare_update(updates: dict, *, item_id: str = "") -> dict | None:
    """Like :func:`prepare` for an update: a blank value stays, as '' (it clears the field)."""
    if FIELD not in updates:
        return None
    value = updates[FIELD]
    if value is None or (isinstance(value, str) and not clean(value)):
        updates[FIELD] = ""
        return None
    return prepare(updates, item_id=item_id)


def _refusal(code: str, message: str, item_id: str, **extra: Any) -> dict:
    out = {"error": code, "changed": False, "max_chars": MAX_CHARS, "message": message, **extra}
    if item_id:
        out["item_id"] = item_id
    return out


def text_of(row: Mapping[str, Any] | None) -> str:
    """The stored condition on one line, '' when the row has none."""
    if not isinstance(row, Mapping):
        return ""
    return clean(row.get(FIELD))


def _compare_key(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    kept = [ch for ch in folded if not unicodedata.category(ch).startswith(("P", "Z"))]
    return "".join(kept)


def topic_tags(row: Mapping[str, Any]) -> frozenset[str]:
    """The entry's topical ``domain`` labels (the ``type:`` labels are not topics)."""
    raw = row.get("domain")
    if not isinstance(raw, str):
        return frozenset()
    tags = (part.strip().casefold() for part in raw.split(","))
    return frozenset(tag for tag in tags if tag and not tag.startswith("type:"))


def scopes_clearly_differ(
    new: Mapping[str, Any],
    old: Mapping[str, Any],
    *,
    same_project: Callable[[Mapping[str, Any], Mapping[str, Any]], bool],
    similarity: Callable[[str, str], float],
    same_text_at: float,
) -> bool:
    """Whether two entries plainly apply to different situations (structured fields only).

    Checked in this order; the first rule that can decide, decides:

    1. different project scope -> differ;
    2. both state ``applies_when`` -> differ only when the two texts are not
       the same (after folding case, width, punctuation and spacing) and are
       less alike than ``same_text_at``; otherwise they do not differ, whatever
       the domains say;
    3. both carry topical domain labels with none in common -> differ.

    Anything else (a field missing on either side, overlapping labels) is
    "cannot tell" and returns False, so the caller keeps its existing behaviour.
    """
    if not same_project(new, old):
        return True
    new_when, old_when = text_of(new), text_of(old)
    if new_when and old_when:
        left, right = _compare_key(new_when), _compare_key(old_when)
        if not left or not right or left == right:
            return False
        return similarity(new_when, old_when) < same_text_at
    new_tags, old_tags = topic_tags(new), topic_tags(old)
    if new_tags and old_tags and not (new_tags & old_tags):
        return True
    return False
