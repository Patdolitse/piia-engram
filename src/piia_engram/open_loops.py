"""Open handoff items and how they close.

The handoff part of the resume brief repeats what an earlier record left open:
the focus, the next steps, the blockers, the constraints and the last failure
reason. An item stops being shown in one of two ways:

* The Owner closes it with the local ``engram loops close <id>`` command, as
  done, cancelled or obsolete. Closing over MCP is refused and no MCP tool
  exists for it.
* A later session record of the same project lists it as completed.

When a later record says nothing about an item, the item stays and the brief
notes that it comes from an earlier record. A closed item that a later record
states again is open again.

Closures are appended to one side file; session records and project
checkpoints are never rewritten. Every field here is optional for readers: a
store without the file, or with lines this version does not understand, reads
exactly as before. Reading never writes and never calls a model.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import write_provenance as _write_provenance
from .continuity_digest import sanitize_digest_value
from .storage import _append_jsonl_lines, _project_id, _read_jsonl_rows

SCHEMA = "open_loop_closure.v1"
FILE = "open_loop_closures.jsonl"
STATUSES: tuple[str, ...] = ("done", "cancelled", "obsolete")
REOPENED = "open"
KINDS: tuple[str, ...] = (
    "current_focus", "next_action", "blocked_on", "constraint", "last_failure_reason")
#: Kinds a later record's completed list can close.
_COMPLETABLE = frozenset({"current_focus", "next_action"})
#: Later session records looked at, besides the newest one.
EVIDENCE_DIGESTS = 5
#: Session records read while looking for them (other projects' count too), so
#: a busy store adds a small fixed cost to a brief, not one per session.
EVIDENCE_SCAN = 20
ERROR_LOCAL_ONLY = "local_owner_only"
CARRIED_OVER_NOTE = (
    "from an earlier checkpoint; newer session records neither repeat nor close "
    "these items, so check them before acting"
)
_MAX_TEXT = 240
_TRAILING = " .。!！;；,，:："


def closures_path(root: Path) -> Path:
    return Path(root) / "contexts" / FILE


def normalize(text: Any) -> str:
    """The comparison form of an item: case, spacing and final punctuation do not count."""
    value = unicodedata.normalize("NFKC", str(text or ""))
    return " ".join(value.casefold().split()).rstrip(_TRAILING)


def item_id(project_id: str, kind: str, text: Any) -> str:
    raw = "\x00".join((str(project_id or ""), kind, normalize(text)))
    return "ol-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _timestamp(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).timestamp()


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_closures(root: Path) -> dict[str, dict]:
    """The last valid record per item id; anything unreadable is skipped."""
    try:
        rows, _skipped = _read_jsonl_rows(closures_path(root))
    except OSError:
        return {}
    latest: dict[str, dict] = {}
    for row in rows:
        if row.get("schema") != SCHEMA or not isinstance(row.get("id"), str):
            continue
        if row.get("status") not in STATUSES and row.get("status") != REOPENED:
            continue
        if _timestamp(row.get("closed_at")) is None:
            continue
        latest[row["id"]] = row
    return latest


def evidence_window(snapshot: Any) -> dict[str, Any]:
    """Extra arguments for the digest walk: session records newer than the checkpoint.

    Empty when the checkpoint leaves nothing a later record could complete, so
    the walk then stops at the newest record as it always did.
    """
    if not isinstance(snapshot, dict):
        return {}
    state = snapshot.get("current_state")
    checkpoint = snapshot.get("checkpoint")
    if not isinstance(state, dict) or not isinstance(checkpoint, dict):
        return {}
    steps = state.get("next_actions")
    has_steps = isinstance(steps, list) and any(str(step or "").strip() for step in steps)
    focus = str(state.get("current_focus") or "").strip()
    if not has_steps and focus in ("", "unknown"):
        return {}
    since = _timestamp(checkpoint.get("generated_at"))
    if since is None:
        return {}
    return {"also_newer_than": since, "also_limit": EVIDENCE_DIGESTS, "also_scan": EVIDENCE_SCAN}


class HandoffFilter:
    """Drops closed items from the selected handoff fields and records why."""

    def __init__(self, *, project_id: str, closures: dict[str, dict], authority: str,
                 source_generated_at: str, completed_later: set[str], newer_records: int):
        self.project_id = project_id
        self.closures = closures
        self.authority = authority
        self.source_generated_at = source_generated_at
        self.source_time = _timestamp(source_generated_at)
        self.completed_later = completed_later
        self.newer_records = newer_records
        self.items: list[dict[str, Any]] = []

    def _decide(self, kind: str, value: Any) -> dict[str, Any]:
        text = str(sanitize_digest_value(str(value)) or "").strip()
        entry: dict[str, Any] = {
            "id": item_id(self.project_id, kind, value), "kind": kind, "text": text, "state": "open"}
        record = self.closures.get(entry["id"])
        if record and record.get("status") in STATUSES:
            closed_at = _timestamp(record.get("closed_at"))
            # A record made after the closure states the item again: open again.
            if self.source_time is None or (closed_at is not None and closed_at >= self.source_time):
                entry.update(state="closed", status=record["status"], closed_by="owner",
                             closed_at=str(record.get("closed_at") or ""))
        if (entry["state"] == "open" and kind in _COMPLETABLE
                and normalize(value) in self.completed_later):
            entry.update(state="closed", status="done", closed_by="later_record")
        self.items.append(entry)
        return entry

    def __call__(self, handoff: dict, constraints: list) -> tuple[dict, list]:
        self.items = []
        closed_steps: set[str] = set()
        for key, kind in (("next_actions", "next_action"), ("blocked_on", "blocked_on")):
            values = handoff.get(key)
            if not isinstance(values, list):
                continue
            kept = []
            for value in values:
                if not str(value or "").strip():
                    continue
                entry = self._decide(kind, value)
                if entry["state"] == "open":
                    kept.append(value)
                elif kind == "next_action":
                    closed_steps.add(normalize(value))
            handoff[key] = kept
        kept_constraints = []
        for value in constraints:
            if str(value or "").strip() and self._decide("constraint", value)["state"] == "open":
                kept_constraints.append(value)
        focus = str(handoff.get("current_focus") or "").strip()
        if focus and focus != "unknown":
            entry = self._decide("current_focus", focus)
            if entry["state"] == "open" and normalize(focus) in closed_steps:
                # The focus was only a copy of a step that is now closed.
                step = next(i for i in self.items
                            if i["kind"] == "next_action" and normalize(i["text"]) == normalize(focus)
                            and i["state"] == "closed")
                entry.update(state="closed", status=step["status"], closed_by=step["closed_by"])
            if entry["state"] == "closed":
                remaining = handoff.get("next_actions") or []
                handoff["current_focus"] = str(remaining[0]) if remaining else "unknown"
        failure = str(handoff.get("last_failure_reason") or "").strip()
        if failure and failure != "unknown":
            if self._decide("last_failure_reason", failure)["state"] == "closed":
                handoff["last_failure_reason"] = "unknown"
        return handoff, kept_constraints

    @property
    def carried_over(self) -> bool:
        """Open checkpoint items that newer session records say nothing about."""
        return (self.authority == "project_checkpoint" and self.newer_records > 0
                and any(i["state"] == "open" and i["kind"] != "last_failure_reason" for i in self.items))

    def report(self) -> dict[str, Any]:
        """What the brief exposes; empty when nothing was closed or marked."""
        closed = [{"id": i["id"], "kind": i["kind"], "status": i["status"], "closed_by": i["closed_by"]}
                  for i in self.items if i["state"] == "closed"]
        if not closed and not self.carried_over:
            return {}
        return {"closed": closed, "carried_over": self.carried_over,
                "source_generated_at": self.source_generated_at}


def build_filter(root: Path, project_folder: str, freshness: Any, snapshot: Any,
                 digests: Any) -> HandoffFilter:
    """The filter for one handoff: Owner closures plus later completed lists."""
    authority = str((freshness or {}).get("authoritative_source") or "unknown")
    digests = [d for d in (digests or []) if isinstance(d, dict)]
    source_generated_at = ""
    if authority == "project_checkpoint":
        checkpoint = snapshot.get("checkpoint") if isinstance(snapshot, dict) else None
        if isinstance(checkpoint, dict):
            source_generated_at = str(checkpoint.get("generated_at") or "")
    elif authority == "session_digest" and digests:
        source_generated_at = str(digests[0].get("generated_at") or "")
    completed_later: set[str] = set()
    newer_records = 0
    source_time = _timestamp(source_generated_at)
    if authority == "project_checkpoint" and source_time is not None:
        for digest in digests:
            stamp = _timestamp(digest.get("generated_at"))
            # Same-second or undated records are not known to be later.
            if stamp is None or stamp <= source_time:
                continue
            newer_records += 1
            done = digest.get("completed")
            for value in done if isinstance(done, list) else []:
                key = normalize(value)
                if key:
                    completed_later.add(key)
    return HandoffFilter(
        project_id=_project_id(project_folder) if project_folder else "",
        closures=read_closures(root), authority=authority,
        source_generated_at=source_generated_at,
        completed_later=completed_later, newer_records=newer_records)


def collect(eng, project_folder: str = "") -> dict[str, Any]:
    """The handoff items of one project (``""``: sessions without a project), read-only."""
    from .resume_selection import select_resume_fields

    project_folder = str(project_folder or "")
    snapshot = eng.get_project_snapshot(project_folder) if project_folder else {}
    if not isinstance(snapshot, dict):
        snapshot = {}
    digests = eng._recent_session_digests(
        project_folder=project_folder, limit=1, **evidence_window(snapshot))
    state = eng._project_handoff_from_sources(
        project_folder=project_folder, snapshot=snapshot, digests=digests)
    chosen = build_filter(eng.root, project_folder, state["freshness"], snapshot, digests)
    select_resume_fields(state["handoff"], state["freshness"], snapshot, digests, 2000,
                         open_loops=chosen)
    return {
        "project_folder": project_folder,
        "project_id": chosen.project_id,
        "source": {
            "authority": chosen.authority,
            "generated_at": chosen.source_generated_at,
            "session": dict(state["handoff"].get("source_session") or {}),
        },
        "carried_over": chosen.carried_over,
        "items": list(chosen.items),
    }


#: Kinds whose open items say what is being worked on, in the order they are used as cues.
CUE_KINDS: tuple[str, ...] = ("current_focus", "next_action", "blocked_on")
#: Open items used as cues at most.
MAX_CUES = 5
# The focus the handoff derives from completed work when nothing is open
# (``_project_handoff_from_sources``): it names finished work, not an open item.
_DERIVED_FOCUS_PREFIX = "Continue after: "


def cue_texts(eng, project_folder: str, *, limit: int = MAX_CUES) -> list[str]:
    """The open focus, next steps and blockers of a project, in that order, each once.

    The same items, with the same closures, as the resume brief's handoff
    (:func:`collect`). Closed items, constraints, the last failure reason and
    a focus derived from completed work are left out. Read-only; ``[]``
    without a project folder.
    """
    folder = str(project_folder or "").strip()
    if not folder or limit <= 0:
        return []
    from .core import one_guarded_read

    # The digest walk makes one guarded read per session record; checked as one
    # read, the store mode is read once, not once per record.
    with one_guarded_read(eng):
        items = collect(eng, folder)["items"]
    texts: list[str] = []
    seen: set[str] = set()
    for kind in CUE_KINDS:
        for item in items:
            if item.get("kind") != kind or item.get("state") != "open":
                continue
            text = str(item.get("text") or "").strip()
            if not text or text == "unknown" or text.startswith(_DERIVED_FOCUS_PREFIX):
                continue
            key = normalize(text)
            if not key or key in seen:
                continue
            seen.add(key)
            texts.append(text)
            if len(texts) >= limit:
                return texts
    return texts


def known_projects(eng, project_folder: str | None = None) -> list[str]:
    """Folders to look at: the given one, else every project with a snapshot plus no-project."""
    if project_folder is not None:
        return [str(project_folder)]
    folders = [""]
    for row in eng.list_projects() or []:
        folder = str(row.get("folder") or "")
        if folder and folder not in folders:
            folders.append(folder)
    return folders


def list_items(eng, project_folder: str | None = None) -> list[dict[str, Any]]:
    groups = []
    for folder in known_projects(eng, project_folder):
        try:
            groups.append(collect(eng, folder))
        except Exception:
            continue
    return groups


def _refusal(action: str) -> dict[str, Any]:
    return {
        "error": ERROR_LOCAL_ONLY, "action": action, "changed": False,
        "message": "Closing or reopening an open item is the Owner's decision in the local "
                   "`engram loops` command; nothing was written.",
    }


def _find(eng, item_ref: str, project_folder: str | None) -> tuple[dict | None, dict | None, str]:
    """(group, item, error): an exact id, or a prefix that names exactly one item."""
    ref = str(item_ref or "").strip()
    if not ref:
        return None, None, "not_found"
    matches = [(group, item) for group in list_items(eng, project_folder)
               for item in group["items"] if item["id"] == ref]
    if not matches and len(ref) >= 6:
        matches = [(group, item) for group in list_items(eng, project_folder)
                   for item in group["items"] if item["id"].startswith(ref)]
        if len({item["id"] for _group, item in matches}) > 1:
            return None, None, "ambiguous_id"
    if not matches:
        return None, None, "not_found"
    return matches[0][0], matches[0][1], ""


def _public_item(group: dict, item: dict) -> dict[str, Any]:
    return {**item, "project_folder": group["project_folder"], "source": group["source"]}


def _append(eng, group: dict, item: dict, *, status: str, note: str, now: str) -> dict[str, Any]:
    record = {
        "schema": SCHEMA,
        "id": item["id"],
        "project_id": group["project_id"],
        "kind": item["kind"],
        "status": status,
        "text": item["text"][:_MAX_TEXT],
        "closed_at": now or _now_iso(),
        "closed_by": "owner_cli",
        "source": {
            "authority": group["source"]["authority"],
            "generated_at": group["source"]["generated_at"],
            **{key: str(value)[:120] for key, value in (group["source"]["session"] or {}).items()},
        },
    }
    if note:
        record["note"] = str(sanitize_digest_value(str(note)) or "")[:_MAX_TEXT]
    _append_jsonl_lines(closures_path(eng.root), [json.dumps(record, ensure_ascii=False)])
    verb = "reopen" if status == REOPENED else "close"
    eng._audit.log(
        "owner_cli", f"open_loop/{verb}", detail=f"{item['kind']} {item['id']} {status}",
        source_tool="cli",
        extra={"id": item["id"], "kind": item["kind"], "status": status,
               "project_id": group["project_id"]},
    )
    return record


def _owner_only(eng, action: str) -> dict[str, Any] | None:
    if _write_provenance.current().get("origin") == _write_provenance.ORIGIN_MCP:
        return _refusal(action)
    if getattr(eng, "_read_only", False):
        return {"error": "read_only", "action": action, "changed": False}
    return None


def close(eng, item_ref: str, *, status: str = "done", project_folder: str | None = None,
          note: str = "", confirm: bool = False, now: str = "") -> dict[str, Any]:
    """Close one open item. A preview unless ``confirm``; only the local Owner command writes."""
    if _write_provenance.current().get("origin") == _write_provenance.ORIGIN_MCP:
        return _refusal("close")
    if status not in STATUSES:
        return {"error": "invalid_status", "changed": False,
                "message": "status is one of: " + ", ".join(STATUSES)}
    group, item, error = _find(eng, item_ref, project_folder)
    if error or group is None or item is None:
        return {"error": error or "not_found", "id": str(item_ref or ""), "changed": False,
                "message": "No handoff item has this id; `engram loops` lists the current ones."}
    if item["state"] == "closed":
        return {"status": "already_closed", "changed": False, "item": _public_item(group, item)}
    if not confirm:
        return {"status": "preview", "changed": False, "would_set": status,
                "item": _public_item(group, item),
                "hint": "run again with --yes to close it; nothing was written"}
    refused = _owner_only(eng, "close")
    if refused:
        return refused
    record = _append(eng, group, item, status=status, note=note, now=now)
    return {"status": "closed", "changed": True, "closed_as": status,
            "closed_at": record["closed_at"], "item": _public_item(group, item)}


def reopen(eng, item_ref: str, *, project_folder: str | None = None,
           confirm: bool = False, now: str = "") -> dict[str, Any]:
    """Undo an Owner closure. A preview unless ``confirm``."""
    if _write_provenance.current().get("origin") == _write_provenance.ORIGIN_MCP:
        return _refusal("reopen")
    group, item, error = _find(eng, item_ref, project_folder)
    if error or group is None or item is None:
        return {"error": error or "not_found", "id": str(item_ref or ""), "changed": False,
                "message": "No handoff item has this id; `engram loops --all` lists closed ones too."}
    if item["state"] != "closed":
        return {"status": "already_open", "changed": False, "item": _public_item(group, item)}
    if item.get("closed_by") != "owner":
        return {"error": "closed_by_later_record", "changed": False, "item": _public_item(group, item),
                "message": "A later session record lists this item as completed; it was not closed "
                           "by a command, so there is nothing to undo."}
    if not confirm:
        return {"status": "preview", "changed": False, "would_set": REOPENED,
                "item": _public_item(group, item),
                "hint": "run again with --yes to reopen it; nothing was written"}
    refused = _owner_only(eng, "reopen")
    if refused:
        return refused
    _append(eng, group, item, status=REOPENED, note="", now=now)
    return {"status": "reopened", "changed": True, "item": _public_item(group, item)}
