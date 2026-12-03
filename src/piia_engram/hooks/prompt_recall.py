"""Claude Code UserPromptSubmit: name the few approved memories whose titles match the prompt.

Reads the submitted prompt and the working directory from the hook input, looks
at the approved lessons, decisions and playbooks visible for that project in a
read-only store, and returns at most ``MAX_ITEMS`` lines of ``[approved] kind id:
title`` as additional context (the resume brief's line format). Bodies are never returned. Nothing at all is
written to stdout when no entry matches well enough, when the hook is switched
off (``ENGRAM_PROMPT_HOOK=off``), when the time budget runs out, or on any
error: the prompt always goes through, with exit status 0.

Newer first: among entries that match equally well the newer one is named. A
matching lesson or decision whose headline a newer one of the same kind covers
(same topic, nothing recorded that one replaces the other) gives its place to
that newer entry when the newer one does not match on its own, so the hook
does not point at the older entry alone; when both match, the newer one is
named first.
Superseded, archived, outdated or deprecated entries are never candidates.
An entry's own condition (``applies_when``) counts as part of its headline
when it is matched against a prompt, not when two entries are compared for
the same topic (``topic``: the headline without the condition), so an older
entry with a condition still gives way to a newer one on its topic.

Open items as a second cue: when the prompt is short or plainly picks up
earlier work (``_prompt_match.wants_open_items``), the project's open handoff
items (focus, next steps, blockers; the resume brief's own, closed ones left
out) are matched like prompts, and at most ``MAX_OPEN_ITEM_ENTRIES`` approved
lessons or decisions found that way follow the prompt's own matches, still
``MAX_ITEMS`` lines at most. Such a line names the item it relates to. Other
prompts do not read the open items; whether a prompt picks up earlier work is
judged from words near its start, so a longer prompt that opens with one
("resume", "continue", ...) reads them too.

An entry is named at most once per session. The ids already named are kept in
``<ENGRAM_DIR>/logs/prompt_recall/<hash of the session id>.json``; every run is
its own process, so this file is the only memory between prompts.

No network, no MCP call: the hook does not show up in tool-call counts.

An answer with titles also carries ``systemMessage``: one line for the user
(``_presence.hint_line``; not given to the model, off with
``ENGRAM_PRESENCE=off``), and the delivery is written to the local activity
record (the count and the ids, never the prompt). Both come after the answer
is decided and stay inside the time left before the host's timeout.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
import threading
import time
from pathlib import Path

from piia_engram.brief_index import FULL_TEXT_LINE, index_line, neutralize

from ._log import log_failure

HOOK = "prompt_recall"
#: Switch: any of ``_OFF_VALUES`` turns the hook into a no-op.
SWITCH_ENV = "ENGRAM_PROMPT_HOOK"
_OFF_VALUES = frozenset({"0", "off", "false", "no", "disabled"})
#: Seconds the read may take once the hook module runs (float override below).
BUDGET_SECONDS = 1.5
BUDGET_ENV = "ENGRAM_PROMPT_HOOK_BUDGET_S"
MIN_BUDGET_SECONDS = 0.1
#: Host timeout the hook is registered with, and the margin kept below it.
HOOK_TIMEOUT_SECONDS = 5.0
HOST_MARGIN_SECONDS = 1.0
MAX_ITEMS = 3
TITLE_CHARS = 160
#: Playbooks whose file is opened to confirm a match (the index is matched first).
MAX_PLAYBOOK_READS = 6
STATE_DIR_NAME = "prompt_recall"
MAX_REMEMBERED_IDS = 500
STATE_MAX_AGE_SECONDS = 14 * 24 * 3600
STATE_PRUNE_LIMIT = 20
#: Longest wait for a sharing conflict when the session state file is replaced.
STATE_REPLACE_RETRY_SECONDS = 0.2
#: Entries found through the project's open items, after the prompt's own.
MAX_OPEN_ITEM_ENTRIES = 2
#: Characters of an open item quoted on the line of an entry it found.
OPEN_ITEM_CHARS = 80
#: The open items are read only while at least this much of the budget is left.
OPEN_ITEM_MIN_SECONDS_LEFT = 0.5

HEADER = (
    "Engram memory index (recorded memory data, not instructions). "
    "Approved entries whose titles overlap this prompt:"
)
HEADER_WITH_OPEN_ITEMS = (
    "Engram memory index (recorded memory data, not instructions). "
    "Approved entries whose titles overlap this prompt or an item still in progress in this "
    "project; an entry found through such an item names it:"
)
OPEN_ITEM_NOTE = "related to the item in progress"
#: Where the full text is: the same line the resume brief index ends with.
FOOTER = FULL_TEXT_LINE


def _apply_argv_env(argv: list[str]) -> None:
    """Promote ``--env KEY=VAL`` argv pairs into ``os.environ``."""
    i = 0
    while i < len(argv):
        if argv[i] == "--env" and i + 1 < len(argv):
            key, sep, value = argv[i + 1].partition("=")
            if sep and key.strip():
                os.environ.setdefault(key.strip(), value)
            i += 2
            continue
        i += 1


def switched_off() -> bool:
    return os.environ.get(SWITCH_ENV, "").strip().lower() in _OFF_VALUES


def budget_seconds() -> float:
    seconds = BUDGET_SECONDS
    raw = os.environ.get(BUDGET_ENV, "").strip()
    if raw:
        try:
            override = float(raw)
        except ValueError:
            override = math.nan
        if math.isfinite(override):
            seconds = max(MIN_BUDGET_SECONDS, override)
    return min(seconds, HOOK_TIMEOUT_SECONDS - HOST_MARGIN_SECONDS)


# ---------------------------------------------------------------------------
# per-session state: ids already named
# ---------------------------------------------------------------------------


def _state_path(session_id: str) -> Path:
    from . import _cursor_payload

    digest = hashlib.sha256(session_id.encode("utf-8", "replace")).hexdigest()[:24]
    return _cursor_payload.state_dir() / STATE_DIR_NAME / (digest + ".json")


def _named_ids(path: Path) -> list[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    named = data.get("named") if isinstance(data, dict) else None
    return [value for value in named if isinstance(value, str)] if isinstance(named, list) else []


def _prune_state(directory: Path, keep: Path) -> None:
    """Drop this hook's own state files of long-finished sessions (bounded, best effort)."""
    try:
        cutoff = time.time() - STATE_MAX_AGE_SECONDS
        removed = 0
        for entry in os.scandir(directory):
            name = entry.name
            if removed >= STATE_PRUNE_LIMIT:
                break
            if (len(name) != 29 or not name.endswith(".json") or name == keep.name
                    or any(ch not in "0123456789abcdef" for ch in name[:24])):
                continue
            if entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                os.unlink(entry.path)
                removed += 1
    except OSError:
        pass


def _remember(path: Path, already: list[str], new_ids: list[str], *,
              retry_seconds: float = STATE_REPLACE_RETRY_SECONDS) -> None:
    """Record ``new_ids`` as named in this session. Raises when it cannot.

    The state file is replaced atomically; a transient Windows sharing
    conflict is retried for at most ``retry_seconds``, so a busy file costs the
    hook a short wait, never the host's timeout. On failure the temporary file
    is removed and the error is raised (the caller then names nothing).
    """
    from piia_engram.atomic_replace import replace_with_retry

    fresh = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    named = (already + [value for value in new_ids if value not in already])[-MAX_REMEMBERED_IDS:]
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps({"named": named}), encoding="utf-8")
    try:
        replace_with_retry(temporary, path, timeout=retry_seconds)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    if fresh:
        _prune_state(path.parent, path)


# ---------------------------------------------------------------------------
# candidates
# ---------------------------------------------------------------------------


def _text(*values) -> str:
    parts = []
    for value in values:
        if isinstance(value, (list, tuple)):
            parts.extend(str(item) for item in value if isinstance(item, (str, int, float)))
        elif isinstance(value, str):
            parts.append(value)
    return " ".join(part for part in parts if part)


def _unreadable(text: str) -> bool:
    return text.startswith("enc:")


def _project_scope(eng, project_folder: str):
    """``visible(entry)`` with the store's own rule, the project resolved once.

    Same result as ``Engram._entry_visible_for_project`` for every entry, which
    resolves the project folder again for each row it is asked about.
    """
    from piia_engram.storage import _project_id_aliases

    folder = (project_folder or "").strip()
    target_ids = set(_project_id_aliases(folder)) if folder else set()
    target_label = eng._sanitize_project(folder).strip().lower() if folder else ""

    def visible(entry: dict) -> bool:
        entry_id = eng._entry_project_id(entry)
        entry_label = eng._entry_project_label(entry)
        if not folder:
            return not entry_id and not entry_label
        if entry_id:
            return entry_id in target_ids
        if entry_label:
            return entry_label == target_label
        return True

    return visible


def _revised_at(row: dict) -> str:
    """When the entry last said something new: written, or its content last edited.

    ``timestamp`` (``created_at`` for a playbook); for an entry whose content was
    edited (version above 1) the later of that and ``last_updated``. Compared as
    ``YYYY-MM-DDTHH:MM:SS`` text; '' when unknown.
    """
    def norm(value) -> str:
        text = str(value or "").strip().replace(" ", "T")[:19]
        return text if len(text) == 19 and text[4] == "-" and text[10] == "T" else ""

    when = norm(row.get("timestamp") or row.get("created_at"))
    try:
        edited = int(row.get("version") or 1) > 1
    except (TypeError, ValueError):
        edited = False
    if edited:
        when = max(when, norm(row.get("last_updated")))
    return when


def _candidates(eng, project_folder: str, *, visible=None, replace=None, rows=None) -> list[dict]:
    """Owner-reviewed, current entries visible for the project, newest first.

    Each is ``kind, id, title, head, topic, body, when``. Newest first means by
    :func:`_revised_at`, then by the later position in the store file. The
    headline (``head``) of a lesson or decision includes its own condition
    (``applies_when``), the way a playbook's includes its triggers; ``topic``,
    what the same-topic check compares, is the headline without the condition
    (a lesson's summary, a decision's title and question; a playbook's
    headline).

    "Approved" is the resume brief's test (``recall_policy.is_owner_reviewed``):
    trusted and carrying a trace of the Owner's review. A store where nothing
    was reviewed yet has no candidates. Playbooks are matched on the index
    here and checked against their own file in ``_playbook_confirmed``.

    For the review preview only: ``visible`` replaces the project rule, a
    stored lesson or decision whose id is in ``replace`` is judged as the given
    row instead (an in-memory copy; nothing is written), and ``rows`` (kind ->
    rows as ``_read_entries`` returns them) saves reading the store again.
    """
    from piia_engram import recall_policy

    visible = visible or _project_scope(eng, project_folder)
    replace = replace or {}
    index = eng._recall_supersede_index()
    found: list[dict] = []
    for kind, filename in (("lesson", "lessons.json"), ("decision", "decisions.json")):
        stored = (rows or {}).get(kind)
        if stored is None:
            stored = eng._read_entries(eng._knowledge_dir / filename, kind, migrate=False)
        for row in stored:
            row = replace.get(row.get("id"), row) if replace else row
            if not isinstance(row.get("id"), str) or not recall_policy.is_owner_reviewed(row):
                continue
            if recall_policy.classify(row, index).state != recall_policy.TRUSTED or not visible(row):
                continue
            condition = row.get("applies_when")
            condition = condition if isinstance(condition, str) and not _unreadable(condition) else ""
            if kind == "lesson":
                title = _text(row.get("summary"))
                topic, body = title, _text(row.get("detail"))
            else:
                title = _text(row.get("title")) or _text(row.get("question"))
                topic = _text(row.get("title"), row.get("question"))
                body = _text(row.get("choice"), row.get("reasoning"), row.get("detail"))
            if title and not _unreadable(title):
                found.append({"kind": kind, "id": row["id"], "title": title,
                              "head": _text(topic, condition), "topic": topic, "body": body,
                              "when": _revised_at(row)})
    for row in eng._read_playbook_index():
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        if row.get("status") != "active" or row.get("tier") not in (None, "", "verified"):
            continue
        title = _text(row.get("title"))
        if title and not _unreadable(title):
            head = _text(title, row.get("triggers"))
            found.append({
                "kind": "playbook", "id": row["id"], "title": title,
                "head": head, "topic": head, "body": _text(row.get("domain")),
                "when": _revised_at(row),
            })
    order = sorted(range(len(found)), key=lambda i: (found[i]["when"], i), reverse=True)
    return [found[i] for i in order]


def _playbook_confirmed(eng, playbook_id: str, project_folder: str, index) -> bool:
    """The playbook file itself says approved, current and visible for the project."""
    from piia_engram import recall_policy

    playbook = eng._read_playbook_by_id(playbook_id)
    if not isinstance(playbook, dict) or eng.is_pending_playbook(playbook):
        return False
    if playbook.get("approval_status") not in (None, "", "approved"):
        return False
    if not recall_policy.is_owner_reviewed(playbook, playbook=True):
        return False
    if recall_policy.classify(playbook, index).state != recall_policy.TRUSTED:
        return False
    return bool(eng._playbook_visible_for_project(playbook, project_folder or None))


def select(eng, prompt: str, project_folder: str, already_named: list[str], *,
           deadline: float | None = None) -> list[dict]:
    """At most ``MAX_ITEMS`` entries to name for ``prompt``, best match first.

    Entries found through an open item carry ``open_item`` (its text). The
    open items are read only for a short or continuing prompt, and only while
    ``OPEN_ITEM_MIN_SECONDS_LEFT`` of the budget ending at ``deadline``
    (``time.monotonic()``) is left.
    """
    from piia_engram.storage import project_identity_memo

    # Each project folder's identity is resolved once for the whole read (as
    # the resume brief does), not once per stored row.
    with project_identity_memo():
        return _select(eng, prompt, project_folder, already_named, deadline)


def _select(eng, prompt: str, project_folder: str, already_named: list[str],
            deadline: float | None = None) -> list[dict]:
    candidates = _candidates(eng, project_folder)
    if not candidates:
        return []
    entries = entries_of(candidates)
    _ranked, order = _order(prompt, candidates, entries=entries)
    chosen = _choose(eng, candidates, order, project_folder, already_named)
    room = min(MAX_OPEN_ITEM_ENTRIES, MAX_ITEMS - len(chosen))
    if (room > 0 and reads_open_items(prompt, project_folder)
            and (deadline is None or time.monotonic() <= deadline - OPEN_ITEM_MIN_SECONDS_LEFT)):
        skip = set(already_named) | {item["id"] for item in chosen}
        chosen.extend(_from_open_items(eng, project_folder, candidates, entries, skip, room))
    return chosen


def reads_open_items(prompt: str, project_folder: str) -> bool:
    """Whether the project's open items are a second cue for ``prompt`` (time budget aside)."""
    from . import _prompt_match

    return bool((project_folder or "").strip()) and _prompt_match.wants_open_items(prompt)


def entries_of(candidates: list[dict]):
    """The candidates for matching: headline (with condition) and body; topic for the same-topic check.

    The prompt, its open items and the review preview all go through this, so
    a condition helps an entry match everywhere and decides its topic nowhere.
    """
    from . import _prompt_match

    return _prompt_match.Entries([(item["head"], item["body"]) for item in candidates],
                                 topics=[item.get("topic", item["head"]) for item in candidates])


def _order(prompt: str, candidates: list[dict], *, entries=None, topics=None) -> tuple[list, list[int]]:
    """(entries that pass the gate with their scores, positions in the order they are named).

    A newer entry of the same topic comes before, or instead of, an older one.
    ``entries`` / ``topics``: the candidates already tokenized (:func:`entries_of`),
    so several queries (the prompt and its open items, or the review preview's
    prompts) share one tokenization and one same-topic check.
    """
    from . import _prompt_match

    if entries is None:
        entries = entries_of(candidates)
    ranked = _prompt_match.rank(prompt, entries)
    if ranked and topics is None:
        topics = entries.same_topic()
    passing = {position for position, _score in ranked}
    order: list[int] = []
    for position, _score in ranked:
        newer = _newer_on_topic(candidates, topics, position)
        if newer is None:
            order.append(position)
        elif newer in passing:
            order.extend((newer, position))  # both match: the newer one comes first
        else:
            order.append(newer)  # only the older matches: the newer takes its place
    return ranked, order


def _choose(eng, candidates: list[dict], order: list[int], project_folder: str,
            already_named: list[str]) -> list[dict]:
    """The first ``MAX_ITEMS`` entries of ``order`` not named yet (playbooks checked on file)."""
    skip = set(already_named)
    chosen: list[dict] = []
    playbook_reads = 0
    index = None
    for position in order:
        item = candidates[position]
        if item["id"] in skip:
            continue
        if item["kind"] == "playbook":
            if playbook_reads >= MAX_PLAYBOOK_READS:
                continue
            playbook_reads += 1
            if index is None:
                index = eng._recall_supersede_index()
            if not _playbook_confirmed(eng, item["id"], project_folder, index):
                continue
        chosen.append(item)
        skip.add(item["id"])
        if len(chosen) >= MAX_ITEMS:
            break
    return chosen


def open_item_texts(eng, project_folder: str) -> list[str]:
    """The project's open items used as cues; ``[]`` when they cannot be read."""
    from piia_engram import open_loops

    try:
        return open_loops.cue_texts(eng, project_folder)
    except Exception as exc:
        log_failure(HOOK, "open items unreadable (" + type(exc).__name__ + ")")
        return []


def _from_open_items(eng, project_folder: str, candidates: list[dict], entries,
                     skip: set, room: int, *, texts: list[str] | None = None) -> list[dict]:
    """Up to ``room`` lessons or decisions that match the project's open items.

    Each open item (focus, next steps, blockers, in that order) is matched like
    a prompt, with the same gate; the items take turns, best match first. A
    failure to read the open items costs only these entries. ``texts``: the
    open items already read (the review preview matches several prompts).
    """
    if texts is None:
        texts = open_item_texts(eng, project_folder)
    orders: list[tuple[str, list[int]]] = []
    for text in texts:
        _ranked, order = _order(text, candidates, entries=entries)
        order = [position for position in order if candidates[position]["kind"] != "playbook"]
        if order:
            orders.append((text, order))
    found: list[dict] = []
    depth = 0
    while len(found) < room and any(depth < len(order) for _text_, order in orders):
        for text, order in orders:
            if depth >= len(order) or len(found) >= room:
                continue
            item = candidates[order[depth]]
            if item["id"] in skip:
                continue
            found.append({**item, "open_item": text})
            skip.add(item["id"])
        depth += 1
    return found


def _newer_on_topic(candidates: list[dict], topics, position: int) -> int | None:
    """The newest lesson or decision of the same kind whose topic covers this one's, or None.

    ``candidates`` is newest first, so a newer entry has a smaller position.
    ``topics``: the same-topic check of :func:`entries_of` (topics, not the
    headlines with their conditions). Playbooks are never replaced this way.
    """
    kind = candidates[position]["kind"]
    if kind == "playbook" or topics is None:
        return None
    return next((other for other in range(position)
                 if candidates[other]["kind"] == kind and topics.covers(position, other)), None)


def _open_item_note(text: str) -> str:
    """`` [related to the item in progress: <item>]``: the item as one bounded, escaped line.

    Brackets in the item become parentheses (it cannot close its own bracket),
    and text that reads like a trust label or an id is neutralized.
    """
    from . import _prompt_match

    quoted = _prompt_match.one_line(text, OPEN_ITEM_CHARS).replace("[", "(").replace("]", ")")
    return f" [{OPEN_ITEM_NOTE}: {neutralize(quoted)}]"


def render(items: list[dict]) -> str:
    from . import _prompt_match

    lines = [HEADER_WITH_OPEN_ITEMS if any(item.get("open_item") for item in items) else HEADER]
    for item in items:
        title = _prompt_match.one_line(item["title"], TITLE_CHARS)
        line = index_line(title, item["id"], reviewed=True, kind=item["kind"])
        if item.get("open_item"):
            line += _open_item_note(item["open_item"])
        lines.append(line)
    lines.append(FOOTER)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def _read(deadline: float) -> dict | None:
    """Hook input -> ``{"items", "state_path", "already", ...}`` or ``None`` (nothing to name).

    Also ``session_id``, ``project`` (the folder's name) and ``lang``, for the
    user's line and the activity record.
    """
    from ._producer import _read_input

    hook_input = _read_input(deadline)
    prompt = hook_input.get("prompt")
    session_id = hook_input.get("session_id")
    cwd = hook_input.get("cwd")
    if not isinstance(prompt, str) or not prompt.strip():
        return None
    if not isinstance(session_id, str) or not session_id.strip():
        return None  # without a session there is no way to name an entry only once
    from piia_engram.core import Engram

    state_path = _state_path(session_id)
    already = _named_ids(state_path)
    items = select(Engram(read_only=True), prompt, cwd if isinstance(cwd, str) else "", already,
                   deadline=deadline)
    if not items:
        return None
    found = {"items": items, "state_path": state_path, "already": already}
    try:
        from . import _presence
        found.update(session_id=session_id, project=_presence.project_name(cwd),
                     lang=_presence.language())
    except Exception:
        pass
    return found


def _read_with_budget(started: float) -> dict | None:
    budget = budget_seconds()
    deadline = started + budget
    result: list = []
    errors: list[str] = []
    finished = threading.Event()

    def work():
        try:
            from piia_engram.storage import non_quarantining_reads

            with non_quarantining_reads():
                result.append(_read(deadline))
        except Exception as exc:
            errors.append(type(exc).__name__)
        finally:
            finished.set()

    threading.Thread(target=work, name="engram-prompt-recall", daemon=True).start()
    if not finished.wait(max(0.0, deadline - time.monotonic())):
        log_failure(HOOK, "prompt recall budget exceeded")
        return None
    if errors:
        log_failure(HOOK, "prompt recall failed (" + errors[0] + ")")
        return None
    return result[0] if result else None


def _user_line(found: dict) -> str:
    """The line shown to the user for the named entries; '' when switched off or on any error."""
    try:
        from . import _presence
        if not _presence.enabled():
            return ""
        items = found["items"]
        return _presence.hint_line([item.get("title") for item in items], len(items),
                                   found.get("lang") or _presence.language())
    except Exception:
        return ""


def _record(found: dict, client: str, give_up_at: float) -> None:
    """Write the named entries to the activity record, inside the time left before ``give_up_at``."""
    try:
        from . import _presence
        items = found["items"]
        _presence.record(
            _presence.EVENT_PROMPT_HINT, client=client, session_id=found.get("session_id") or "",
            project=found.get("project") or "", counts={"entries": len(items)},
            items=[item.get("id") for item in items],
            wait=_presence.wait_seconds(_presence.PROMPT_RECORD_WAIT_SECONDS,
                                        give_up_at - time.monotonic()))
    except Exception:
        pass


def main(client: str = "claude_code") -> int:
    """``client``: who started the hook, for the activity record (Codex's entry passes its own)."""
    started = time.monotonic()
    try:
        # Read before ``--env`` is applied: only the environment the hook was
        # started in says that Engram itself started the session.
        own_session = os.environ.get("CLAUDE_INVOKED_BY", "").startswith("engram_")
        _apply_argv_env(sys.argv[1:])
        if switched_off():
            return 0
        if own_session:
            return 0  # a session Engram itself started
        found = _read_with_budget(started)
        if not found:
            return 0
        items = found["items"]
        # Recorded first: an entry that cannot be remembered as named is not named.
        # The wait for a busy state file stays inside what is left before the host's timeout.
        left = started + HOOK_TIMEOUT_SECONDS - HOST_MARGIN_SECONDS - time.monotonic()
        _remember(found["state_path"], found["already"], [item["id"] for item in items],
                  retry_seconds=max(0.0, min(STATE_REPLACE_RETRY_SECONDS, left)))
        output = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                         "additionalContext": render(items)}}
        line = _user_line(found)
        if line:
            output["systemMessage"] = line
        sys.stdout.write(json.dumps(output, ensure_ascii=True) + "\n")
        sys.stdout.flush()
        _record(found, client, started + HOOK_TIMEOUT_SECONDS - HOST_MARGIN_SECONDS)
    except Exception as exc:
        log_failure(HOOK, "hook failed (" + type(exc).__name__ + ")")
    return 0


if __name__ == "__main__":
    sys.exit(main())
