"""The Engram line a hook shows the user, and the hook side of the local activity record.

When a hook really adds context, the user sees one neutral line that starts
with ``◆ Engram · `` (``systemMessage`` of the hook answer, which Claude Code
and Codex show to the user and do not give to the model). The same delivery is
written to the local activity record (:mod:`piia_engram.activity`): counts and
entry ids, never text.

``ENGRAM_PRESENCE=off`` (also ``0`` / ``false`` / ``no``) removes the line and
nothing else; the record has its own switch (``ENGRAM_ACTIVITY_LOG``).

Nothing here may change what a hook answers: the callers build the line and
write the record after their own work is done, a failure costs the line or the
record only, and the record gets a short bounded wait.

Stdlib only at import time; no store access, no network.
"""

from __future__ import annotations

import json
import os
import re
import threading
import unicodedata
from pathlib import Path, PureWindowsPath
from typing import Any, Iterable

from piia_engram.brief_index import DECISIONS_HEADING, LESSONS_HEADING

PREFIX = "◆ Engram · "
#: Switch: any of ``_OFF_VALUES`` (case-insensitive) removes the line.
SWITCH_ENV = "ENGRAM_PRESENCE"
_OFF_VALUES = frozenset({"off", "0", "false", "no"})
MAX_LINE_CHARS = 120
#: Titles named on the per-prompt line.
MAX_TITLES = 2
#: Longest wait for the record, each further limited to the time the hook has left.
SESSION_RECORD_WAIT_SECONDS = 1.0
PROMPT_RECORD_WAIT_SECONDS = 0.5

CLIENT_CLAUDE_CODE = "claude_code"
CLIENT_CODEX = "codex"
CLIENT_CURSOR = "cursor"
EVENT_BRIEF = "brief"
EVENT_PROMPT_HINT = "prompt_hint"

_HANDOFF_HEADING = "## 30-second handoff"
_OPEN_ITEM_FIELDS = ("- **next_action**: ", "- **blocked_on**: ")
_INDEX_LINE = re.compile(r"- \[[^\]]+\](?: \[HEAD\])? ([^\s:]+): ")
_CHINESE_MARKS = ("中文", "zh", "chinese", "汉语", "漢語", "简体", "繁體", "繁体")
_ELLIPSIS = "…"
_DOT = " · "


def enabled() -> bool:
    """Whether the line is shown (``ENGRAM_PRESENCE`` is not one of the off values)."""
    return os.environ.get(SWITCH_ENV, "").strip().lower() not in _OFF_VALUES


def language() -> str:
    """``"zh"`` when the stored language preference says Chinese, else ``"en"``.

    The preference is the ``language`` of ``identity/profile.json`` (what
    ``engram dock-set-lang`` and setup write). Not set or not readable: ``"en"``.
    """
    try:
        base = os.environ.get("ENGRAM_DIR", "").strip() or "~/.engram"
        path = Path(base).expanduser() / "identity" / "profile.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        value = str(data.get("language") or "").strip().lower() if isinstance(data, dict) else ""
    except Exception:
        return "en"
    return "zh" if any(mark in value for mark in _CHINESE_MARKS) else "en"


def project_name(folder: Any) -> str:
    """The folder's own name (either separator), '' when there is none."""
    text = folder.strip().rstrip("/\\") if isinstance(folder, str) else ""
    return PureWindowsPath(text).name if text else ""


def text_of(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


# ---------------------------------------------------------------------------
# what a brief lists
# ---------------------------------------------------------------------------


def _section(lines: list[str], heading: str, *, last: bool) -> list[str]:
    """The lines under ``heading`` up to the next blank line."""
    positions = [i for i, line in enumerate(lines) if line == heading]
    if not positions:
        return []
    found: list[str] = []
    for line in lines[(positions[-1] if last else positions[0]) + 1:]:
        if not line.strip():
            break
        found.append(line)
    return found


def brief_facts(markdown: Any, sections: Iterable[str] | None = None) -> dict:
    """``{"counts": {lessons, decisions, open_items}, "items": [ids]}`` of a rendered brief.

    Read from the text that is delivered, so a line cut for size is not
    counted. Lessons and decisions are the index lines; open items are the
    next steps and blockers of the handoff. ``sections``: the brief's own list
    of included sections, when known; a section not in it counts as empty.
    """
    lines = markdown.splitlines() if isinstance(markdown, str) else []
    included = None if sections is None else set(sections)
    counts = {"lessons": 0, "decisions": 0, "open_items": 0}
    items: list[str] = []
    for kind, heading in (("lessons", LESSONS_HEADING), ("decisions", DECISIONS_HEADING)):
        if included is not None and kind not in included:
            continue
        # The index comes after any quoted log or session text: the last heading is its own.
        for line in _section(lines, heading, last=True):
            match = _INDEX_LINE.match(line)
            if match:
                counts[kind] += 1
                items.append(match.group(1))
    if included is None or "handoff" in included:
        for line in _section(lines, _HANDOFF_HEADING, last=False):
            for field in _OPEN_ITEM_FIELDS:
                if line.startswith(field) and line[len(field):].strip() not in ("", "unknown"):
                    counts["open_items"] += 1
    return {"counts": counts, "items": items}


# ---------------------------------------------------------------------------
# the line
# ---------------------------------------------------------------------------


def _count(counts: Any, name: str) -> int:
    value = counts.get(name) if isinstance(counts, dict) else 0
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def brief_line(counts: Any, lang: str = "en") -> str:
    """Session start: the brief was loaded, and how many of each kind it lists."""
    lessons, decisions, open_items = (_count(counts, name) for name in ("lessons", "decisions", "open_items"))
    if lang == "zh":
        parts = [f"{label} {number}" for label, number in
                 (("经验", lessons), ("决策", decisions), ("未完成事项", open_items)) if number]
        return PREFIX + "已载入续接简报" + ("：" + _DOT.join(parts) if parts else "")
    parts = [f"{number} {one if number == 1 else many}" for number, one, many in
             ((lessons, "lesson", "lessons"), (decisions, "decision", "decisions"),
              (open_items, "open item", "open items")) if number]
    return PREFIX + "resume brief loaded" + (": " + _DOT.join(parts) if parts else "")


def _plain(text: Any) -> str:
    """One line of printable text: control and format characters become spaces."""
    value = text if isinstance(text, str) else ""
    kept = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in value)
    return " ".join(kept.split())


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:max(limit - 1, 0)].rstrip() + _ELLIPSIS


def _fit(titles: list[str], room: int) -> list[str]:
    """``titles`` cut so that together they take at most ``room`` characters."""
    if sum(len(title) for title in titles) <= room:
        return titles
    each = max(room // len(titles), 1)
    long = [title for title in titles if len(title) > each]
    limit = max((room - sum(len(title) for title in titles if len(title) <= each)) // len(long), 1)
    return [_cut(title, limit) if len(title) > each else title for title in titles]


def hint_line(titles: Iterable[Any], total: int, lang: str = "en") -> str:
    """Per prompt: how many approved entries were named, and the first titles, cut short."""
    shown = [title for title in (_plain(title) for title in titles) if title][:MAX_TITLES]
    total = max(int(total), len(shown))
    if lang == "zh":
        head, colon, sep = f"提示了 {total} 条已批准条目", "：", "；"
    else:
        head = f"{total} approved {'entry' if total == 1 else 'entries'} suggested"
        colon, sep = ": ", "; "
    line = PREFIX + head
    if not shown:
        return line
    tail = sep + _ELLIPSIS if total > len(shown) else ""
    room = MAX_LINE_CHARS - len(line) - len(colon) - len(sep) * (len(shown) - 1) - len(tail)
    return line + colon + sep.join(_fit(shown, max(room, len(shown)))) + tail


# ---------------------------------------------------------------------------
# the record
# ---------------------------------------------------------------------------


def wait_seconds(cap: float, left: float) -> float:
    """The wait a record gets: ``cap``, inside the ``left`` seconds the hook still has."""
    return max(0.0, min(cap, left))


def record(event: str, *, client: str, session_id: str = "", project: str = "",
           counts: dict | None = None, items: Iterable[str] = (), wait: float) -> None:
    """Write one delivery to the local activity record. Never raises, never waits past ``wait``.

    The write runs on a daemon thread, so a store that does not answer costs
    the hook ``wait`` seconds at most and the process still exits. With no
    wait left nothing is written.
    """
    try:
        if not wait > 0:
            return
        item_ids = [item for item in items if isinstance(item, str)]

        def work():
            try:
                from piia_engram import activity

                activity.record(event, client=client, session_id=text_of(session_id),
                                project=text_of(project), counts=counts or {}, items=item_ids)
            except Exception:
                pass

        thread = threading.Thread(target=work, name="engram-activity-record", daemon=True)
        thread.start()
        thread.join(wait)
    except Exception:
        pass
