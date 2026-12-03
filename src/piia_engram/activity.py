"""Local activity record: when Engram delivered something to an AI client.

One small line per event, kept only on this machine under
``<data dir>/logs/activity/<UTC day>.jsonl``: when a session-start brief was
delivered, when a prompt-time hint was delivered, and when an agent called one
of Engram's read tools. A line holds the time, the client, the event type,
counts, entry ids, the session id and the project name -- never prompt text or
entry content -- and nothing here is ever sent anywhere.

``ENGRAM_ACTIVITY_LOG=off`` (also ``0`` / ``false`` / ``no``) stops recording;
what is already on disk stays readable. Day files older than
``RETENTION_DAYS`` are removed when a new day's file is started.

Writers call :func:`record`; readers call :func:`read_events`,
:func:`session_summary` and :func:`period_summary`. Callers depend on these
functions and their return shapes, not on the file layout.

Contract for every public function: it never raises, never writes to stdout or
stderr (hook stdout and MCP stdio are protocol channels), and the readers never
create or change anything on disk.

Line format, version 1::

    {"v": 1, "ts": "2026-12-03T15:00:00Z", "client": "claude_code",
     "event": "prompt_hint", "session": "<id or empty>", "project": "<name or empty>",
     "counts": {"<name>": <non-negative int>}, "items": ["<entry id>", ...]}
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 1

#: Event types written today. Other names are recorded and returned unchanged.
EVENT_BRIEF = "brief"              # a session-start brief was delivered
EVENT_PROMPT_HINT = "prompt_hint"  # a prompt-time hint was delivered
EVENT_TOOL_READ = "tool_read"      # an agent called an Engram read tool

#: Client names written today. Other names are recorded and returned unchanged.
CLIENT_CLAUDE_CODE = "claude_code"
CLIENT_CODEX = "codex"
CLIENT_CURSOR = "cursor"
CLIENT_MCP = "mcp"
CLIENT_OTHER = "other"

ENV_SWITCH = "ENGRAM_ACTIVITY_LOG"
RETENTION_DAYS = 90
MAX_LINE_BYTES = 4096   # one event, including its newline
MAX_ITEMS = 50          # entry ids kept per event
MAX_COUNTS = 40         # named counts kept per event
MAX_COUNT_VALUE = 10 ** 9
MAX_TEXT_CHARS = 128    # session id, project name
MAX_NAME_CHARS = 32     # event, client
MAX_ID_CHARS = 80       # one entry id, one count name

_OFF_VALUES = frozenset({"off", "0", "false", "no"})
_DIR_PARTS = ("logs", "activity")
_DAY_FILE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})\.jsonl")
_UNSAFE_RE = re.compile("[\x00-\x1f\x7f-\x9f" + chr(0x2028) + chr(0x2029) + "\ud800-\udfff]")
_PRUNE_LIMIT = 200      # day files removed in one pass
_STAT_KEYS = ("events", "brief_sessions", "briefs", "prompt_hints", "hinted_items", "tool_reads")


# --- location and switch -------------------------------------------------------------


def enabled() -> bool:
    """False when ``ENGRAM_ACTIVITY_LOG`` is off / 0 / false / no (any case)."""
    try:
        return os.environ.get(ENV_SWITCH, "").strip().lower() not in _OFF_VALUES
    except Exception:
        return True


def activity_dir(data_dir: str | os.PathLike | None = None) -> Path:
    """Directory of the day files: ``<data dir>/logs/activity``.

    ``data_dir`` is the Engram data directory. When omitted it is resolved the
    way the hooks resolve it: ``ENGRAM_DIR``, else ``~/.engram``.
    """
    if data_dir is None:
        base = Path(os.environ.get("ENGRAM_DIR", "").strip() or "~/.engram").expanduser()
    else:
        base = Path(data_dir)
    return base.joinpath(*_DIR_PARTS)


# --- small helpers ---------------------------------------------------------------------


def _utc(value: Any) -> datetime:
    """A datetime or ISO-8601 text as an aware UTC datetime, whole seconds.

    Aware values are converted; naive values are taken as UTC. Raises on anything else.
    """
    if isinstance(value, str):
        text = value.strip()
        if text[-1:] in ("Z", "z"):
            text = text[:-1] + "+00:00"
        value = datetime.fromisoformat(text)
    if not isinstance(value, datetime):
        raise TypeError("not a time")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.replace(microsecond=0)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any, limit: int) -> str:
    """Text without line breaks or control characters, trimmed and length-limited."""
    if not isinstance(value, str):
        return ""
    return _UNSAFE_RE.sub("", value).strip()[:limit].strip()


def _clean_counts(counts: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    if not isinstance(counts, dict):
        return out
    for key, value in counts.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            continue
        name = _clean(key, MAX_ID_CHARS)
        if not name or name in out:
            continue
        out[name] = min(value, MAX_COUNT_VALUE)
        if len(out) >= MAX_COUNTS:
            break
    return out


def _clean_items(items: Any) -> list[str]:
    if isinstance(items, str):
        items = (items,)
    out: list[str] = []
    seen: set[str] = set()
    try:
        for value in items:
            item = _clean(value, MAX_ID_CHARS)
            if not item or item in seen:
                continue
            seen.add(item)
            out.append(item)
            if len(out) >= MAX_ITEMS:
                break
    except TypeError:
        pass
    return out


def _encode(row: dict[str, Any]) -> bytes | None:
    """The row as one line within ``MAX_LINE_BYTES``; entry ids are dropped first."""
    def dump() -> bytes:
        return json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"

    data = dump()
    while len(data) > MAX_LINE_BYTES and row["items"]:
        row["items"].pop()
        data = dump()
    while len(data) > MAX_LINE_BYTES and row["counts"]:
        row["counts"].popitem()
        data = dump()
    return data if len(data) <= MAX_LINE_BYTES else None


# FILE_APPEND_DATA; share read/write/delete; OPEN_ALWAYS; FILE_ATTRIBUTE_NORMAL
_WIN_APPEND_ONLY = 0x0004
_WIN_SHARE_ALL = 0x0007
_WIN_OPEN_ALWAYS = 4
_WIN_ATTRIBUTE_NORMAL = 0x0080


def _narrow_create_file() -> bool:
    """Whether ``_winapi.CreateFile`` takes the path in the system code page
    (before Python 3.11), where a path outside it cannot be opened."""
    return sys.version_info < (3, 11)


def _create_file_wide(path: str) -> int:
    """The same append-only handle, opened by the path's full Unicode name."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    handle = create(path, _WIN_APPEND_ONLY, _WIN_SHARE_ALL, None, _WIN_OPEN_ALWAYS,
                    _WIN_ATTRIBUTE_NORMAL, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def _open_append_windows(path: str) -> int:
    import _winapi

    if _narrow_create_file():
        return _create_file_wide(path)
    try:
        return _winapi.CreateFile(path, _WIN_APPEND_ONLY, _WIN_SHARE_ALL, 0, _WIN_OPEN_ALWAYS,
                                  _WIN_ATTRIBUTE_NORMAL, 0)
    except OSError:
        if path.isascii():
            raise
        return _create_file_wide(path)  # nothing was opened, so nothing is written twice


def _append_windows(path: Path, data: bytes) -> None:
    """Append through a handle that may only append, so the system places every
    write at the end of the file even when several processes write at once."""
    import _winapi

    handle = _open_append_windows(str(path))
    try:
        written, _error = _winapi.WriteFile(handle, data)
        if written != len(data):
            raise OSError("short write")
    finally:
        _winapi.CloseHandle(handle)


def _append(path: Path, data: bytes) -> None:
    """Append ``data`` as one write. Raises when it cannot."""
    if os.name == "nt":
        try:
            import _winapi  # noqa: F401
        except ImportError:
            pass
        else:
            _append_windows(path, data)
            return
    _append_generic(path, data)


def _append_generic(path: Path, data: bytes) -> None:
    """Append with the system's append mode: one write call per line."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        if os.write(fd, data) != len(data):
            raise OSError("short write")
    finally:
        os.close(fd)


def _day_of(name: str) -> date | None:
    match = _DAY_FILE_RE.fullmatch(name)
    if match is None:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _prune(directory: Path, today: date) -> int:
    """Remove day files older than the retention period. Returns how many."""
    cutoff = today - timedelta(days=RETENTION_DAYS)
    removed = 0
    with os.scandir(directory) as entries:
        for entry in entries:
            day = _day_of(entry.name)
            if day is None or day >= cutoff:
                continue
            try:
                if entry.is_file(follow_symlinks=False):
                    os.unlink(entry.path)
                    removed += 1
            except OSError:
                continue
            if removed >= _PRUNE_LIMIT:
                break
    return removed


# --- writing -----------------------------------------------------------------------------


def record(event: str, *, client: str, session_id: str = "", project: str = "",
           counts: dict[str, int] | None = None, items: Iterable[str] = (),
           data_dir: str | os.PathLike | None = None, now: datetime | None = None) -> bool:
    """Append one event. Best effort: returns True when the line was written,
    False otherwise (switched off, unusable arguments, or the write failed).

    - ``event``: event type, e.g. ``"brief"``, ``"prompt_hint"``, ``"tool_read"``.
      Any non-empty name is accepted.
    - ``client``: ``"claude_code"``, ``"codex"``, ``"cursor"``, ``"mcp"`` or any
      other name; empty becomes ``"other"``.
    - ``session_id`` / ``project``: optional; stored as ``session`` / ``project``.
    - ``counts``: ``{name: non-negative int}``. For ``tool_read`` use
      ``{tool name: calls}``. Other values are left out.
    - ``items``: entry ids. Duplicates are removed and the list is cut to
      ``MAX_ITEMS`` (and further if the line would exceed ``MAX_LINE_BYTES``);
      ``counts`` is not changed by that, so put totals in ``counts``.
    - ``data_dir``: Engram data directory; default ``ENGRAM_DIR`` or ``~/.engram``.
    - ``now``: time of the event (aware, or naive meaning UTC); default the current time.

    Text fields lose line breaks and control characters and are cut to a fixed
    length. Never pass prompt text or entry content. The line is written with a
    single append, so several processes can record at the same time.
    """
    try:
        if not enabled():
            return False
        name = _clean(event, MAX_NAME_CHARS)
        if not name:
            return False
        moment = datetime.now(timezone.utc).replace(microsecond=0) if now is None else _utc(now)
        data = _encode({
            "v": SCHEMA_VERSION,
            "ts": _stamp(moment),
            "client": _clean(client, MAX_NAME_CHARS) or CLIENT_OTHER,
            "event": name,
            "session": _clean(session_id, MAX_TEXT_CHARS),
            "project": _clean(project, MAX_TEXT_CHARS),
            "counts": _clean_counts(counts),
            "items": _clean_items(items),
        })
        if data is None:
            return False
        directory = activity_dir(data_dir)
        path = directory / (moment.strftime("%Y-%m-%d") + ".jsonl")
        fresh = not path.exists()
        if fresh:
            directory.mkdir(parents=True, exist_ok=True)
        _append(path, data)
        if fresh:  # first event of a UTC day: the one moment old days are dropped
            try:
                _prune(directory, moment.date())
            except Exception:
                pass
        return True
    except Exception:
        return False


# --- reading -----------------------------------------------------------------------------


def _normalise(row: Any) -> tuple[datetime, dict[str, Any]] | None:
    """A stored line as ``(time, event)`` with every v1 key present, or None."""
    if not isinstance(row, dict):
        return None
    event = row.get("event")
    if not isinstance(event, str) or not event:
        return None
    try:
        moment = _utc(row.get("ts"))
    except Exception:
        return None
    version = row.get("v")
    out = dict(row)  # keys this version does not know are passed through
    out["v"] = version if isinstance(version, int) and not isinstance(version, bool) else SCHEMA_VERSION
    out["ts"] = _stamp(moment)
    out["event"] = event
    for key in ("client", "session", "project"):
        value = row.get(key)
        out[key] = value if isinstance(value, str) else ""
    counts = row.get("counts")
    out["counts"] = {
        key: value for key, value in counts.items()
        if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool) and value >= 0
    } if isinstance(counts, dict) else {}
    items = row.get("items")
    out["items"] = list(dict.fromkeys(
        value for value in items if isinstance(value, str) and value
    )) if isinstance(items, list) else []
    return moment, out


def _read_day(path: Path, since: datetime | None = None, until: datetime | None = None,
              needles: tuple[bytes, ...] = ()) -> list[tuple[datetime, dict[str, Any]]]:
    """Usable events of one day file in file order; unreadable lines are skipped.

    With ``needles`` only lines containing one of them are parsed.
    """
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return []
    out: list[tuple[datetime, dict[str, Any]]] = []
    for line in raw.split(b"\n"):
        if not line or (needles and not any(needle in line for needle in needles)):
            continue
        try:
            found = _normalise(json.loads(line))
        except Exception:
            continue
        if found is None:
            continue
        if (since is not None and found[0] < since) or (until is not None and found[0] > until):
            continue
        out.append(found)
    return out


def _events_between(since: datetime | None, until: datetime | None,
                    data_dir: str | os.PathLike | None) -> list[dict[str, Any]]:
    directory = activity_dir(data_dir)
    first = since.date() if since is not None else None
    last = until.date() if until is not None else None
    days: list[tuple[date, str]] = []
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                day = _day_of(entry.name)
                if day is None or (first is not None and day < first) or (last is not None and day > last):
                    continue
                days.append((day, entry.path))
    except OSError:
        return []
    found: list[tuple[datetime, dict[str, Any]]] = []
    for _day, path in sorted(days):
        found.extend(_read_day(Path(path), since, until))
    found.sort(key=lambda pair: pair[0])  # stable: file order within one second
    return [event for _moment, event in found]


def read_events(*, since: datetime | str | None = None, until: datetime | str | None = None,
                data_dir: str | os.PathLike | None = None) -> list[dict[str, Any]]:
    """Recorded events, oldest first.

    ``since`` / ``until`` are inclusive bounds (datetime, or ISO-8601 text;
    naive means UTC); ``None`` leaves that side open. Only day files that can
    hold events inside the bounds are opened. A bound that cannot be read as a
    time yields ``[]``.

    Every returned event is a dict with at least these keys::

        {"v": int, "ts": "YYYY-MM-DDTHH:MM:SSZ", "client": str, "event": str,
         "session": str, "project": str, "counts": {str: int}, "items": [str]}

    Missing text fields come back as ``""``, missing ``counts`` / ``items`` as
    empty; unknown event types, client names and extra keys are returned as
    stored. Lines without a usable ``ts`` and ``event`` are skipped. Returns
    ``[]`` when nothing has been recorded.
    """
    try:
        lower = _utc(since) if since is not None else None
        upper = _utc(until) if until is not None else None
        return _events_between(lower, upper, data_dir)
    except Exception:
        return []


def _new_tally() -> dict[str, Any]:
    return {"events": 0, "briefs": 0, "prompt_hints": 0, "tool_reads": 0,
            "_sessions": set(), "_items": set()}


def _add(tally: dict[str, Any], event: dict[str, Any], anonymous: int) -> None:
    tally["events"] += 1
    kind = event["event"]
    if kind == EVENT_BRIEF:
        tally["briefs"] += 1
        session = event["session"]
        # a brief without a session id counts as a session of its own
        tally["_sessions"].add((event["client"], session) if session else ("", anonymous))
    elif kind == EVENT_PROMPT_HINT:
        tally["prompt_hints"] += 1
        tally["_items"].update(event["items"])
    elif kind == EVENT_TOOL_READ:
        tally["tool_reads"] += sum(event["counts"].values()) if event["counts"] else 1


def _stats(tally: dict[str, Any]) -> dict[str, int]:
    values = dict(tally, brief_sessions=len(tally["_sessions"]), hinted_items=len(tally["_items"]))
    return {key: values[key] for key in _STAT_KEYS}


def _add_tools(tools: dict[str, int], event: dict[str, Any]) -> None:
    if event["event"] == EVENT_TOOL_READ:
        for name, value in event["counts"].items():
            tools[name] = tools.get(name, 0) + value


def session_summary(session_id: str, *, data_dir: str | os.PathLike | None = None,
                    now: datetime | None = None) -> dict[str, Any]:
    """What was recorded for one session, from today's and yesterday's (UTC) files.

    Returns::

        {"session": str,        # the id that was looked up
         "events": int,         # all events of the session
         "briefs": int,         # "brief" events
         "prompt_hints": int,   # "prompt_hint" events
         "hinted_items": int,   # different entry ids across its prompt hints
         "tool_reads": int,     # read-tool calls (sum of counts; 1 for an event without counts)
         "tools": {name: int},  # read-tool calls by tool name, sorted by name
         "first_ts": str,       # time of its first / last event, "" when there is none
         "last_ts": str}

    An empty or unknown id gives all zeros. Cheap enough to call on every
    status-line refresh.
    """
    session = _clean(session_id, MAX_TEXT_CHARS)
    out: dict[str, Any] = {"session": session, "events": 0, "briefs": 0, "prompt_hints": 0,
                           "hinted_items": 0, "tool_reads": 0, "tools": {}, "first_ts": "", "last_ts": ""}
    try:
        if not session:
            return out
        moment = datetime.now(timezone.utc) if now is None else _utc(now)
        directory = activity_dir(data_dir)
        needles = tuple({json.dumps(session, ensure_ascii=flag).encode("utf-8") for flag in (False, True)})
        found: list[tuple[datetime, dict[str, Any]]] = []
        for day in (moment.date() - timedelta(days=1), moment.date()):
            found.extend(_read_day(directory / (day.isoformat() + ".jsonl"), None, None, needles))
        found.sort(key=lambda pair: pair[0])
        tally = _new_tally()
        tools: dict[str, int] = {}
        stamps: list[str] = []
        for index, (_moment, event) in enumerate(found):
            if event["session"] != session:
                continue
            _add(tally, event, index)
            _add_tools(tools, event)
            stamps.append(event["ts"])
        stats = _stats(tally)
        out.update({key: stats[key] for key in ("events", "briefs", "prompt_hints",
                                                "hinted_items", "tool_reads")})
        out["tools"] = dict(sorted(tools.items()))
        if stamps:
            out["first_ts"], out["last_ts"] = stamps[0], stamps[-1]
        return out
    except Exception:
        return out


def period_summary(*, days: int = 7, data_dir: str | os.PathLike | None = None,
                   now: datetime | None = None) -> dict[str, Any]:
    """What was recorded in the ``days`` x 24 hours up to ``now``.

    Returns::

        {"days": int, "since": str, "until": str,   # the window, both ends included
         "events": int,           # all events in the window
         "brief_sessions": int,   # sessions that got a brief (a brief without a
                                  # session id counts as one session)
         "briefs": int,           # "brief" events
         "prompt_hints": int,     # "prompt_hint" events
         "hinted_items": int,     # different entry ids across prompt hints
         "tool_reads": int,       # read-tool calls
         "tools": {name: int},    # read-tool calls by tool name, sorted by name
         "by_client": {client: {...}},    # per client name
         "by_project": {project: {...}}}  # per project name; "" = no project

    Each ``by_client`` / ``by_project`` value has the six integer keys
    ``events``, ``brief_sessions``, ``briefs``, ``prompt_hints``,
    ``hinted_items`` and ``tool_reads``, counted within that group. ``days``
    that is not a positive integer falls back to 7 (minimum 1). The numbers
    describe what was delivered; they do not claim it was used.
    """
    try:
        span = int(days)
    except Exception:
        span = 7
    span = max(1, min(span, 3660))
    out: dict[str, Any] = {"days": span, "since": "", "until": "", "events": 0, "brief_sessions": 0,
                           "briefs": 0, "prompt_hints": 0, "hinted_items": 0, "tool_reads": 0,
                           "tools": {}, "by_client": {}, "by_project": {}}
    try:
        upper = datetime.now(timezone.utc).replace(microsecond=0) if now is None else _utc(now)
        lower = upper - timedelta(days=span)
        out["since"], out["until"] = _stamp(lower), _stamp(upper)
        total = _new_tally()
        clients: dict[str, dict[str, Any]] = {}
        projects: dict[str, dict[str, Any]] = {}
        tools: dict[str, int] = {}
        for index, event in enumerate(_events_between(lower, upper, data_dir)):
            _add(total, event, index)
            _add(clients.setdefault(event["client"], _new_tally()), event, index)
            _add(projects.setdefault(event["project"], _new_tally()), event, index)
            _add_tools(tools, event)
        out.update(_stats(total))
        out["tools"] = dict(sorted(tools.items()))
        out["by_client"] = {name: _stats(tally) for name, tally in clients.items()}
        out["by_project"] = {name: _stats(tally) for name, tally in projects.items()}
        return out
    except Exception:
        return out
