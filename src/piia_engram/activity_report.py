"""Read-only views over the local activity record.

Shared by ``engram activity``, the ``engram weekly`` line, the Dock activity
page and the review-window title. All data comes from the public functions of
:mod:`piia_engram.activity`; entry titles come from a read-only store handle.
Nothing here writes, prints, or opens a network connection. The numbers say
what was delivered (briefs, hints, reads) and make no claim about its effect.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any

from . import activity, presence

DEFAULT_DAYS = 7
MAX_DAYS = activity.RETENTION_DAYS
TEXT_EVENT_LIMIT = 20       # rows listed by `engram activity`
DATA_EVENT_LIMIT = 200      # rows returned as data (JSON output, Dock page)
_TITLE_CHARS = 120
_UNSAFE_RE = re.compile("[\x00-\x1f\x7f-\x9f" + chr(0x2028) + chr(0x2029) + "]+")
_SUMMARY_KEYS = ("events", "brief_sessions", "briefs", "prompt_hints", "hinted_items", "tool_reads")
_WEEKLY_KEYS = ("brief_sessions", "prompt_hints", "hinted_items", "tool_reads")


def clamp_days(value: Any, default: int = DEFAULT_DAYS) -> int:
    """A whole number of days within the range the record is kept for."""
    try:
        days = int(value)
    except Exception:
        return default
    return max(1, min(days, MAX_DAYS))


def _one_line(value: Any) -> str:
    text = _UNSAFE_RE.sub(" ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()[:_TITLE_CHARS]


def _entry_title(kind: str, row: dict) -> str:
    if kind == "decision":
        question = _one_line(row.get("question") or row.get("title"))
        choice = _one_line(row.get("choice"))
        return _one_line(f"{question} → {choice}") if question and choice else (question or choice)
    if kind == "playbook":
        return _one_line(row.get("title"))
    return _one_line(row.get("summary"))


def _title_index(eng: Any, wanted: set[str]) -> dict[str, tuple[str, str]]:
    """``{entry id: (kind, title)}`` for the ids in ``wanted`` that the store has."""
    found: dict[str, tuple[str, str]] = {}
    if not wanted:
        return found
    for kind, fname in (("lesson", "lessons.json"), ("decision", "decisions.json")):
        try:
            rows = eng._read_entries(eng._knowledge_dir / fname, kind)
        except Exception:
            continue
        for row in rows:
            item_id = row.get("id") if isinstance(row, dict) else None
            if item_id in wanted and item_id not in found:
                found[item_id] = (kind, _entry_title(kind, row))
    if wanted - set(found):
        try:
            playbooks = eng.get_playbooks(limit=None, _update_access=False) or []
        except Exception:
            playbooks = []
        for row in playbooks:
            item_id = row.get("id") if isinstance(row, dict) else None
            if item_id in wanted and item_id not in found:
                found[item_id] = ("playbook", _entry_title("playbook", row))
    return found


def pending_count(eng: Any) -> int | None:
    """Proposals waiting for the owner, counted the way the review window does."""
    try:
        from . import review_cli

        return len(review_cli._pending(eng))
    except Exception:
        return None


def store_language(eng: Any) -> str:
    """``"en"`` or ``"zh"`` from the owner's stored language preference."""
    try:
        raw = (eng.get_profile() or {}).get("language", "")
    except Exception:
        raw = ""
    return presence.language_of(raw)


def _aware(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now().astimezone()
    return now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)


def hints_today(data_dir: str | Path, *, now: datetime | None = None) -> int:
    """Prompt hints delivered since local midnight. ``now`` carries the local
    timezone (default: this machine's); a naive ``now`` is read as UTC. Raises
    when the record cannot be read, so callers can tell "none" from "unknown"."""
    moment = _aware(now)
    start = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    events = activity.read_events(since=start, until=moment, data_dir=data_dir)
    return sum(1 for event in events if event.get("event") == activity.EVENT_PROMPT_HINT)


def _event_count(event: dict) -> int:
    counts = event.get("counts") or {}
    if counts:
        return sum(int(n) for n in counts.values())
    return len(event.get("items") or [])


def build_activity_report(eng: Any, *, days: Any = DEFAULT_DAYS, limit: int = DATA_EVENT_LIMIT,
                          now: datetime | None = None) -> dict[str, Any]:
    """Summary and newest-first events for the last ``days`` days.

    ``eng`` is an already-opened read-only ``Engram``; its root is the data
    directory the record is read from. Events carry entry titles looked up by
    id (``title`` is ``""`` when the store no longer has the entry) and never
    the session id.
    """
    span = clamp_days(days)
    root = eng.root
    period = activity.period_summary(days=span, data_dir=root, now=now)
    summary: dict[str, Any] = {key: int(period.get(key, 0) or 0) for key in _SUMMARY_KEYS}
    for group in ("by_client", "by_project", "tools"):
        value = period.get(group)
        summary[group] = value if isinstance(value, dict) else {}

    since, until = period.get("since") or "", period.get("until") or ""
    events = activity.read_events(since=since, until=until, data_dir=root) if since and until else []
    total = len(events)
    recent = list(reversed(events))[: max(0, int(limit))]
    wanted = {item for event in recent for item in event.get("items") or []}
    titles = _title_index(eng, wanted)

    rows = []
    for event in recent:
        rows.append({
            "ts": event.get("ts", ""),
            "client": event.get("client", "") or activity.CLIENT_OTHER,
            "event": event.get("event", ""),
            "project": event.get("project", ""),
            "count": _event_count(event),
            "counts": dict(event.get("counts") or {}),
            "items": [
                {"id": item, "title": titles.get(item, ("", ""))[1], "kind": titles.get(item, ("", ""))[0]}
                for item in event.get("items") or []
            ],
        })
    return {
        "days": span,
        "since": since,
        "until": until,
        "summary": summary,
        "pending": pending_count(eng),
        "recording": activity.enabled(),
        "events_total": total,
        "events": rows,
    }


def weekly_activity(data_dir: str | Path, *, now: datetime | None = None) -> dict[str, int] | None:
    """The four delivery counts for the last 7 days, or ``None`` when nothing
    was recorded (so the weekly recap keeps its old shape)."""
    period = activity.period_summary(days=7, data_dir=data_dir, now=now)
    if not int(period.get("events", 0) or 0):
        return None
    return {key: int(period.get(key, 0) or 0) for key in _WEEKLY_KEYS}


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def render_weekly_line(counts: dict[str, Any]) -> str:
    """One line for ``engram weekly`` (that command's text is English)."""
    sessions = int(counts.get("brief_sessions", 0) or 0)
    hints = int(counts.get("prompt_hints", 0) or 0)
    items = int(counts.get("hinted_items", 0) or 0)
    reads = int(counts.get("tool_reads", 0) or 0)
    return (f"Activity: briefs in {_plural(sessions, 'session')} · {_plural(hints, 'prompt hint')} "
            f"({_plural(items, 'entry', 'entries')}) · {_plural(reads, 'read')} by the AI "
            "— run 'engram activity'")


_EVENT_LABELS = {
    activity.EVENT_BRIEF: ("简报", "brief"),
    activity.EVENT_PROMPT_HINT: ("提问提示", "prompt hint"),
    activity.EVENT_TOOL_READ: ("AI 读取", "read by the AI"),
}


def _group_line(groups: dict[str, Any], zh: bool, empty_name: str) -> str:
    parts = []
    for name in sorted(groups):
        stats = groups[name] if isinstance(groups[name], dict) else {}
        sessions, hints, reads = (int(stats.get(k, 0) or 0)
                                  for k in ("brief_sessions", "prompt_hints", "tool_reads"))
        label = _one_line(name) or empty_name
        if zh:
            parts.append(f"{label}（会话 {sessions} · 提示 {hints} · 读取 {reads}）")
        else:
            parts.append(f"{label} (sessions {sessions} · hints {hints} · reads {reads})")
    return ("；" if zh else "; ").join(parts)


def render_activity_text(report: dict[str, Any], *, lang: str = "zh", tz: tzinfo | None = None) -> str:
    """Summary first, then the most recent events with times in ``tz`` (the
    machine's local timezone when omitted)."""
    zh = lang != "en"
    days = int(report.get("days", DEFAULT_DAYS) or DEFAULT_DAYS)
    summary = report.get("summary") or {}
    n = {key: int(summary.get(key, 0) or 0) for key in _SUMMARY_KEYS}
    lines = [f"Engram 活动 · 过去 {days} 天" if zh else f"Engram activity · past {_plural(days, 'day')}"]

    if not n["events"]:
        lines.append(f"过去 {days} 天没有活动记录。" if zh
                     else f"No activity recorded in the past {_plural(days, 'day')}.")
        if report.get("recording") is False:
            lines.append("活动记录已关闭（ENGRAM_ACTIVITY_LOG）。" if zh
                         else "Activity recording is turned off (ENGRAM_ACTIVITY_LOG).")
        return "\n".join(lines)

    if zh:
        lines.append(f"有简报的会话 {n['brief_sessions']} 个 · 提问提示 {n['prompt_hints']} 次"
                     f"（涉及 {n['hinted_items']} 个不同条目）· AI 主动读取 {n['tool_reads']} 次")
    else:
        lines.append(f"Sessions with a brief: {n['brief_sessions']} · prompt hints: {n['prompt_hints']} "
                     f"({_plural(n['hinted_items'], 'different entry', 'different entries')}) · "
                     f"reads by the AI: {n['tool_reads']}")
    by_client = summary.get("by_client") or {}
    if by_client:
        lines.append(("按客户端：" if zh else "By client: ")
                     + _group_line(by_client, zh, "other"))
    by_project = summary.get("by_project") or {}
    if by_project:
        lines.append(("按项目：" if zh else "By project: ")
                     + _group_line(by_project, zh, "（无项目）" if zh else "(no project)"))
    pending = report.get("pending")
    if isinstance(pending, int) and pending > 0:
        lines.append(f"待审提案 {pending} 条（engram review，或打开 piia-engram-review 窗口）" if zh
                     else f"Proposals to review: {pending} (engram review, or the piia-engram-review window)")

    events = (report.get("events") or [])[:TEXT_EVENT_LIMIT]
    lines.append("")
    lines.append("最近的事件：" if zh else "Recent events:")
    for event in events:
        try:
            stamp = datetime.fromisoformat(str(event.get("ts", "")).replace("Z", "+00:00"))
            when = stamp.astimezone(tz).strftime("%m-%d %H:%M")
        except Exception:
            when = _one_line(event.get("ts"))
        name = str(event.get("event", ""))
        label = _EVENT_LABELS.get(name)
        kind = (label[0] if zh else label[1]) if label else _one_line(name)
        count = int(event.get("count", 0) or 0)
        unit = "次" if name == "tool_read" else "条"
        amount = f"{count} {unit}" if zh else str(count)
        items = event.get("items") or []
        if items:
            detail = ("；" if zh else "; ").join(
                _one_line(item.get("title")) or _one_line(item.get("id")) for item in items)
        else:
            counts = event.get("counts") or {}
            detail = " · ".join(f"{_one_line(key)} {counts[key]}" for key in sorted(counts))
        client = _one_line(event.get("client")) or "other"
        lines.append("  ".join(part for part in (when, client, kind, amount, detail) if part))
    total = int(report.get("events_total", 0) or 0)
    if total > len(events):
        lines.append(f"（共 {total} 个事件，显示最近 {len(events)} 个；--json 可看更多）" if zh
                     else f"({total} events in total, newest {len(events)} shown; --json lists more)")
    return "\n".join(lines)
