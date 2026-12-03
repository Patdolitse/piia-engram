"""Lesson proposals from a session's own record of a correction or a failure.

Off unless ``ENGRAM_LESSONS_FROM_FAILURES=1``. Fixed text rules only: no
model call, no network. Every proposal waits in the review queue for the
Owner, in every approval mode, and carries an ``applies_when`` line.

Pure functions here; the store reads and writes stay with the callers.
"""
from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Mapping

from . import applies_when as _applies_when

OPT_IN = "ENGRAM_LESSONS_FROM_FAILURES"
#: ``extraction.method`` of every proposal made here (how a later pass finds them).
METHOD = "session_signal"
REASON_CHECKPOINT = "failure_checkpoint"
REASON_CORRECTION = "user_correction"
REASON_FIXED = "failure_then_fix"
#: Proposals of this kind per session.
MAX_PER_SESSION = 1
CONFIDENCE = 0.6

_CORRECTION_RE = re.compile(
    r"\b(?:the\s+)?user\s+(?:corrected|pointed\s+out)\b"
    r"|\bcorrected\s+by\s+the\s+user\b"
    r"|\bafter\s+(?:the\s+)?user(?:'s|’s)?\s+correction\b"
    r"|用户纠正|用户更正|用户指出|被用户纠正",
    re.IGNORECASE,
)
_FAILED_RE = re.compile(
    r"\b(?:failed|failure|failing|errored|crashed|broke)\b|失败|报错|出错|崩溃",
    re.IGNORECASE,
)
_FIXED_RE = re.compile(
    r"\b(?:fixed|the\s+fix\s+was|resolved|solved|worked\s+after|passed\s+after)\b|修复|修好|解决了|改后通过",
    re.IGNORECASE,
)
# The condition a sentence states about itself: "when ...," / "if ...," / "在…时".
_WHEN_EN_RE = re.compile(r"\b(?:when|whenever|if|while)\s+([^,;:.!?，；。]{6,160})", re.IGNORECASE)
_WHEN_ZH_RE = re.compile(r"(?:当|在|如果|若)([^，,；;。！!？?]{2,80}?)(?:时候|的时候|的情况下|时)")


def enabled() -> bool:
    """On only for the literal value ``1``."""
    return os.environ.get(OPT_IN) == "1"


def session_key(*parts: Any) -> str:
    """A stable, content-free key for one session (first non-empty part)."""
    for part in parts:
        text = str(part or "").strip()
        if text:
            return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return ""


def _capped(text: str) -> str:
    text = _applies_when.clean(text)
    if len(text) > _applies_when.MAX_CHARS:
        text = text[: _applies_when.MAX_CHARS - 3].rstrip() + "..."
    return text


def from_task_checkpoint(task: Mapping[str, Any] | None) -> dict | None:
    """A proposal from a task checkpoint that records why the last attempt failed.

    Needs the recorded failure reason and the recorded goal (the goal becomes
    the condition). Anything else: None.
    """
    if not isinstance(task, Mapping):
        return None
    reason = task.get("last_failure_reason")
    goal = task.get("goal")
    if not isinstance(reason, str) or not reason.strip() or not isinstance(goal, str) or not goal.strip():
        return None
    parts = ["Proposed automatically from a session checkpoint: the session recorded this as the "
             "reason its last attempt failed."]
    for label, key in (("Next step recorded", "next_action"), ("Open risk recorded", "blocker"),
                       ("Constraint recorded", "constraint")):
        value = task.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(f"{label}: {value.strip()}.")
    return {
        "summary": reason.strip(),
        "applies_when": _capped(goal),
        "detail": " ".join(parts),
        "reason": REASON_CHECKPOINT,
    }


def condition_in(sentence: str) -> str:
    """The condition the sentence itself states, '' when it states none."""
    text = " ".join(str(sentence or "").split())
    match = _WHEN_EN_RE.search(text)
    if match:
        return _capped(match.group(1))
    match = _WHEN_ZH_RE.search(text)
    if match:
        return _capped(match.group(1))
    return ""


def from_sentence(sentence: str) -> dict | None:
    """A proposal from one summary sentence that reports a correction or a fixed failure.

    The sentence must also state its own condition; otherwise None (the
    sentence is then handled as any other sentence).
    """
    text = " ".join(str(sentence or "").split())
    if not text:
        return None
    if _CORRECTION_RE.search(text):
        reason = REASON_CORRECTION
    elif _FAILED_RE.search(text) and _FIXED_RE.search(text):
        reason = REASON_FIXED
    else:
        return None
    condition = condition_in(text)
    if not condition:
        return None
    what = "a correction by the user" if reason == REASON_CORRECTION else "a failure that was then fixed"
    return {
        "summary": text,
        "applies_when": condition,
        "detail": f"Proposed automatically from a session summary: this sentence reports {what}.",
        "reason": reason,
    }


def made_here(row: Mapping[str, Any]) -> bool:
    extraction = row.get("extraction") if isinstance(row, Mapping) else None
    return isinstance(extraction, Mapping) and extraction.get("method") == METHOD


def session_of(row: Mapping[str, Any]) -> str:
    extraction = row.get("extraction") if isinstance(row, Mapping) else None
    return str(extraction.get("session_key") or "") if isinstance(extraction, Mapping) else ""
