"""Open handoff items can be closed.

The handoff part of the resume brief repeats the next step, blocker and
constraints of an earlier session record. These tests cover how such an item
stops being shown: the Owner closes it with the local ``engram loops``
command, or a later record of the same project marks it completed. When a
later record says nothing about an item, the item stays and the brief says it
comes from an earlier record.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from piia_engram import write_provenance
from piia_engram.core import Engram
from piia_engram.storage import _project_id

T0 = "2026-03-01T10:00:00Z"
T1 = "2026-03-02T10:00:00Z"
T2 = "2026-03-03T10:00:00Z"
T3 = "2026-03-04T10:00:00Z"
OLD = "2026-02-01T10:00:00Z"

STALE = "Write the exporter tests"
OPEN = "Publish the changelog entry"
BLOCKER = "Waiting for the staging database"
CARRIED = "from an earlier checkpoint"


def _epoch(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_AUDIT", "1")
    monkeypatch.delenv("ENGRAM_APPROVAL", raising=False)
    project = tmp_path / "project"
    project.mkdir()
    root = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    return Engram(root=root), project


def _checkpoint(eng, project, at, **state):
    """Save the project checkpoint and give it a fixed time."""
    eng.save_project_snapshot(str(project), {"current_state": state})
    path = eng._projects_dir / f"{_project_id(str(project))}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["checkpoint"]["generated_at"] = at
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _session(eng, project, session_id, text, at, tool="claude_code"):
    """Save a session record and give its digest and file a fixed time."""
    saved = eng.save_agent_context(tool, text, session_id=session_id, project_folder=str(project))
    sidecar = Path(saved["file"]).with_name(f"{session_id}.digest.json")
    digest = json.loads(sidecar.read_text(encoding="utf-8"))
    digest["generated_at"] = at
    sidecar.write_text(json.dumps(digest, ensure_ascii=False), encoding="utf-8")
    os.utime(saved["file"], (_epoch(at), _epoch(at)))
    return saved


def _handoff(eng, project, budget=1500) -> str:
    markdown = eng.get_resume_brief(project_folder=str(project), token_budget=budget)["markdown"]
    section = markdown.split("## 30-second handoff", 1)[1]
    return section.split("\n## ", 1)[0]


def _tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*")) if p.is_file() and p.name != ".engram-write.lock"
    }


def _audit(root: Path) -> list[dict]:
    path = root / "audit.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _items(eng, project) -> list[dict]:
    from piia_engram import open_loops
    return open_loops.collect(eng, str(project))["items"]


def _id_of(eng, project, text) -> str:
    return next(item["id"] for item in _items(eng, project) if item["text"] == text)


# --- a later record closes an item ------------------------------------------

def test_next_action_a_later_session_completed_is_no_longer_shown(world):
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter",
                next_actions=[STALE, OPEN], blocked_on=[BLOCKER])
    _session(eng, project, "later", f"Completed: {STALE}.\n", T1)

    handoff = _handoff(eng, project)

    assert STALE not in handoff
    assert f"- **next_action**: {OPEN}" in handoff
    assert f"- **blocked_on**: {BLOCKER}" in handoff


def test_completion_match_ignores_case_spacing_and_final_punctuation(world):
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE, OPEN])
    _session(eng, project, "later", "Done: write the  exporter TESTS。\n", T1)

    assert STALE not in _handoff(eng, project)


def test_focus_falls_back_when_its_next_action_was_completed(world):
    eng, project = world
    _checkpoint(eng, project, T0, next_actions=[STALE, OPEN])
    _session(eng, project, "later", f"Completed: {STALE}\n", T1)

    brief = eng.get_resume_brief(project_folder=str(project), token_budget=1500)

    assert brief["handoff_meta"]["current_focus"] == OPEN
    assert brief["handoff_meta"]["next_actions"] == [OPEN]
    closed = brief["handoff_meta"]["open_loops"]["closed"]
    assert {(c["kind"], c["status"], c["closed_by"]) for c in closed} == {
        ("next_action", "done", "later_record"), ("current_focus", "done", "later_record")}


def test_a_completion_recorded_before_the_checkpoint_closes_nothing(world):
    eng, project = world
    _session(eng, project, "before", f"Completed: {STALE}\n", OLD)
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])

    handoff = _handoff(eng, project)

    assert f"- **next_action**: {STALE}" in handoff
    assert CARRIED not in handoff


def test_a_similar_but_different_completion_closes_nothing(world):
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    _session(eng, project, "later", "Completed: Write the exporter tests for CSV only\n", T1)

    assert f"- **next_action**: {STALE}" in _handoff(eng, project)


def test_another_projects_completion_closes_nothing(world):
    eng, project = world
    other = project.parent / "other"
    other.mkdir()
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    _session(eng, other, "elsewhere", f"Completed: {STALE}\n", T1)

    handoff = _handoff(eng, project)

    assert f"- **next_action**: {STALE}" in handoff
    assert CARRIED not in handoff


# --- unsure: keep the item and say where it comes from ----------------------

def test_item_a_later_session_says_nothing_about_stays_and_is_marked(world):
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter",
                next_actions=[STALE], blocked_on=[BLOCKER])
    _session(eng, project, "later", "Completed: Tidied the build scripts\n", T1)

    brief = eng.get_resume_brief(project_folder=str(project), token_budget=1500)
    handoff = _handoff(eng, project)

    assert f"- **next_action**: {STALE}" in handoff
    assert f"- **blocked_on**: {BLOCKER}" in handoff
    assert CARRIED in handoff
    assert brief["handoff_meta"]["open_loops"]["carried_over"] is True


def test_the_mark_is_also_given_in_a_small_brief(world):
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    _session(eng, project, "later", "Completed: Tidied the build scripts\n", T1)

    assert CARRIED in _handoff(eng, project, budget=200)


def test_no_mark_without_a_later_session(world):
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])

    brief = eng.get_resume_brief(project_folder=str(project), token_budget=1500)

    assert CARRIED not in brief["markdown"]
    assert "open_loops" not in brief["handoff_meta"]


# --- a newer record replaces the older one (existing behaviour) -------------

def test_a_newer_session_record_replaces_the_older_one(world):
    eng, project = world
    _session(eng, project, "first", f"Goal: ship.\nNext: {STALE}\n", T0)
    assert STALE in _handoff(eng, project)

    _session(eng, project, "second", f"Completed: tidy up.\nNext: {OPEN}\n", T1)
    handoff = _handoff(eng, project)

    assert STALE not in handoff
    assert f"- **next_action**: {OPEN}" in handoff


def test_a_newer_checkpoint_replaces_the_older_one(world):
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    _checkpoint(eng, project, T1, current_focus="Ship the exporter", next_actions=[OPEN])

    handoff = _handoff(eng, project)

    assert STALE not in handoff
    assert f"- **next_action**: {OPEN}" in handoff


# --- the Owner closes an item ------------------------------------------------

def test_list_shows_open_items_and_the_session_they_come_from(world, capsys):
    from piia_engram.cli_commands import run_loops
    eng, project = world
    _session(eng, project, "first", f"Goal: ship.\nNext: {STALE}\nRisk: blocked by {BLOCKER}\n", T0)

    assert run_loops(["--project", str(project), "--json"]) == 0
    listing = json.loads(capsys.readouterr().out)

    group = next(g for g in listing["projects"] if g["items"])
    assert group["source"]["authority"] == "session_digest"
    assert group["source"]["session"] == {"tool": "claude_code", "session_ref": "first"}
    by_kind = {(item["kind"], item["text"]) for item in group["items"]}
    assert ("next_action", STALE) in by_kind
    assert all(item["state"] == "open" and item["id"] for item in group["items"])

    assert run_loops(["--project", str(project)]) == 0
    text = capsys.readouterr().out
    assert STALE in text and "first" in text


def test_close_previews_by_default_and_writes_nothing(world, capsys):
    from piia_engram.cli_commands import run_loops
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE, OPEN])
    item_id = _id_of(eng, project, STALE)
    before = _tree(eng.root)

    assert run_loops(["close", item_id, "--project", str(project), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)

    assert result["status"] == "preview" and result["changed"] is False
    assert result["item"]["text"] == STALE
    assert _tree(eng.root) == before
    assert f"- **next_action**: {STALE}" in _handoff(eng, project)


def test_confirmed_close_hides_the_item_and_leaves_the_records_alone(world, capsys):
    from piia_engram import open_loops
    from piia_engram.cli_commands import run_loops
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE, OPEN])
    _session(eng, project, "later", "Completed: Tidied the build scripts\n", T1)
    item_id = _id_of(eng, project, STALE)
    before = _tree(eng.root)

    assert run_loops(["close", item_id, "--status", "cancelled", "--project", str(project),
                      "--yes", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)

    assert result["status"] == "closed" and result["changed"] is True
    handoff = _handoff(eng, project)
    assert STALE not in handoff
    assert f"- **next_action**: {OPEN}" in handoff
    after = _tree(eng.root)
    changed = {name for name in set(before) | set(after) if before.get(name) != after.get(name)}
    # Opening a writable handle does its usual housekeeping at the store root;
    # the session records, checkpoints and knowledge are what must stay as is.
    records = {name for name in changed
               if Path(name).parts[0] in ("contexts", "projects", "knowledge", "playbooks", "identity")}
    assert records == {str(Path("contexts") / open_loops.FILE)}
    assert "audit.log" in changed
    rows = [json.loads(line) for line in
            open_loops.closures_path(eng.root).read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["id"] == item_id and rows[0]["status"] == "cancelled"
    assert rows[0]["kind"] == "next_action" and rows[0]["closed_by"] == "owner_cli"
    entries = [e for e in _audit(eng.root) if e.get("resource") == "open_loop/close"]
    assert len(entries) == 1 and entries[0]["action"] == "owner_cli" and entries[0]["id"] == item_id
    meta = eng.get_resume_brief(project_folder=str(project))["handoff_meta"]["open_loops"]
    assert {"id": item_id, "kind": "next_action", "status": "cancelled", "closed_by": "owner"} in meta["closed"]


@pytest.mark.parametrize("status", ["done", "cancelled", "obsolete"])
def test_each_close_status_is_accepted(world, status):
    from piia_engram import open_loops
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    result = open_loops.close(eng, _id_of(eng, project, STALE), status=status,
                              project_folder=str(project), confirm=True)
    assert result["status"] == "closed"
    closed = [i for i in _items(eng, project) if i["state"] == "closed"]
    assert {i["status"] for i in closed} == {status}


def test_blocker_constraint_and_focus_can_be_closed(world):
    from piia_engram import open_loops
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[OPEN],
                blocked_on=[BLOCKER], constraints=["Keep the old export format readable"])
    for text in (BLOCKER, "Keep the old export format readable", "Ship the exporter"):
        result = open_loops.close(eng, _id_of(eng, project, text), status="obsolete",
                                  project_folder=str(project), confirm=True)
        assert result["status"] == "closed"

    brief = eng.get_resume_brief(project_folder=str(project), token_budget=1500)
    handoff = _handoff(eng, project)

    assert BLOCKER not in handoff and "Keep the old export format" not in handoff
    assert "Ship the exporter" not in handoff
    assert "- **blocked_on**: unknown" in handoff and "- **constraints**: unknown" in handoff
    assert brief["handoff_meta"]["current_focus"] == OPEN


def test_closing_over_mcp_is_refused_and_writes_nothing(world):
    from piia_engram import open_loops
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    item_id = _id_of(eng, project, STALE)
    before = _tree(eng.root)

    with write_provenance.origin_scope(write_provenance.ORIGIN_MCP, client_name="sample-client"):
        closed = open_loops.close(eng, item_id, status="done", project_folder=str(project), confirm=True)
        reopened = open_loops.reopen(eng, item_id, project_folder=str(project), confirm=True)

    assert closed["error"] == "local_owner_only" and closed["changed"] is False
    assert reopened["error"] == "local_owner_only"
    assert _tree(eng.root) == before
    assert f"- **next_action**: {STALE}" in _handoff(eng, project)


def test_no_mcp_tool_closes_open_items():
    from piia_engram import mcp_server
    manager = getattr(mcp_server.mcp, "_tool_manager", None)
    names = set(getattr(manager, "_tools", {}) or {})
    assert "get_resume_brief" in names, "the registered tool names could not be listed"
    assert not [name for name in names if "loop" in name.lower()]


def test_unknown_id_status_and_usage_errors(world, capsys):
    from piia_engram import open_loops
    from piia_engram.cli_commands import run_loops
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    item_id = _id_of(eng, project, STALE)

    assert open_loops.close(eng, "ol-000000000000", status="done",
                            project_folder=str(project), confirm=True)["error"] == "not_found"
    assert open_loops.close(eng, item_id, status="finished",
                            project_folder=str(project), confirm=True)["error"] == "invalid_status"
    assert run_loops(["close"]) == 2
    assert run_loops(["close", item_id, "--status", "finished", "--project", str(project)]) == 2
    assert run_loops(["frobnicate"]) == 2
    assert run_loops(["--help"]) == 0
    capsys.readouterr()
    assert not open_loops.closures_path(eng.root).exists()


def test_an_item_restated_after_it_was_closed_is_open_again(world):
    from piia_engram import open_loops
    eng, project = world
    _session(eng, project, "first", f"Goal: ship.\nNext: {STALE}\n", T0)
    item_id = _id_of(eng, project, STALE)
    assert open_loops.close(eng, item_id, status="done", project_folder=str(project),
                            confirm=True, now=T1)["status"] == "closed"
    assert STALE not in _handoff(eng, project)

    _session(eng, project, "second", f"Goal: ship.\nNext: {STALE}\n", T2)

    assert f"- **next_action**: {STALE}" in _handoff(eng, project)


def test_reopen_brings_a_closed_item_back(world, capsys):
    from piia_engram.cli_commands import run_loops
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    item_id = _id_of(eng, project, STALE)
    assert run_loops(["close", item_id, "--project", str(project), "--yes"]) == 0
    assert STALE not in _handoff(eng, project)

    assert run_loops(["reopen", item_id, "--project", str(project)]) == 0  # preview
    assert STALE not in _handoff(eng, project)
    assert run_loops(["reopen", item_id, "--project", str(project), "--yes"]) == 0
    capsys.readouterr()

    assert f"- **next_action**: {STALE}" in _handoff(eng, project)
    assert [e["resource"] for e in _audit(eng.root) if str(e.get("resource", "")).startswith("open_loop/")] == [
        "open_loop/close", "open_loop/reopen"]


# --- stored format -----------------------------------------------------------

def test_store_without_a_closure_file_reads_as_before(world):
    from piia_engram import open_loops
    eng, project = world
    _session(eng, project, "first", f"Goal: ship.\nNext: {STALE}\nRisk: blocked by {BLOCKER}\n", T0)

    brief = eng.get_resume_brief(project_folder=str(project), token_budget=1500)

    assert not open_loops.closures_path(eng.root).exists()
    assert brief["handoff_meta"]["next_actions"] == [STALE]
    assert "open_loops" not in brief["handoff_meta"]
    assert f"- **next_action**: {STALE}" in brief["markdown"]


def test_damaged_and_unknown_closure_lines_are_ignored(world):
    from piia_engram import open_loops
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE, OPEN])
    stale_id, open_id = _id_of(eng, project, STALE), _id_of(eng, project, OPEN)
    path = open_loops.closures_path(eng.root)
    path.parent.mkdir(parents=True, exist_ok=True)
    good = {"schema": open_loops.SCHEMA, "id": stale_id, "status": "done", "closed_at": T1,
            "a_field_from_a_newer_version": {"kept": True}}
    lines = [
        "{not json",
        json.dumps(["a", "list"]),
        json.dumps({"schema": "something_else.v9", "id": open_id, "status": "done", "closed_at": T1}),
        json.dumps({"schema": open_loops.SCHEMA, "id": open_id, "status": "paused", "closed_at": T1}),
        json.dumps({"schema": open_loops.SCHEMA, "id": open_id, "status": "done", "closed_at": "soon"}),
        json.dumps(good),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    handoff = _handoff(eng, project)

    assert STALE not in handoff
    assert f"- **next_action**: {OPEN}" in handoff


def test_reading_the_brief_never_writes(world):
    from piia_engram import open_loops
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE, OPEN])
    _session(eng, project, "later", f"Completed: {STALE}\n", T1)
    open_loops.close(eng, _id_of(eng, project, OPEN), status="done",
                     project_folder=str(project), confirm=True)
    before = _tree(eng.root)

    reader = Engram(root=eng.root, read_only=True)
    reader.get_resume_brief(project_folder=str(project), token_budget=1500)
    open_loops.collect(reader, str(project))

    assert _tree(eng.root) == before


# --- cost --------------------------------------------------------------------

def _walk(eng, project, monkeypatch) -> tuple[list, list]:
    """(session ids read, session ids returned) for the handoff's digest walk."""
    from piia_engram import open_loops
    reads = []
    original = Engram.get_session_digest

    def counting(self, tool, session_id):
        reads.append(session_id)
        return original(self, tool, session_id)

    monkeypatch.setattr(Engram, "get_session_digest", counting)
    found = eng._recent_session_digests(
        project_folder=str(project), limit=1,
        **open_loops.evidence_window(eng.get_project_snapshot(str(project))))
    return reads, [d["source"]["session_ref"] for d in found]


def test_only_sessions_after_the_checkpoint_are_read_for_completions(world, monkeypatch):
    eng, project = world
    for index in range(8):
        _session(eng, project, f"old-{index}", f"Completed: step {index}\n", OLD)
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    _session(eng, project, "later-1", "Completed: tidy up\n", T1)
    _session(eng, project, "later-2", f"Completed: {STALE}\n", T2)
    _session(eng, project, "later-3", "Completed: more\n", T3)

    assert STALE not in _handoff(eng, project)
    reads, found = _walk(eng, project, monkeypatch)

    assert found == ["later-3", "later-2", "later-1"]
    assert sorted(reads) == ["later-1", "later-2", "later-3"]


def test_the_number_of_later_sessions_read_is_bounded(world, monkeypatch):
    from piia_engram import open_loops
    eng, project = world
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    for index in range(open_loops.EVIDENCE_DIGESTS + 6):
        _session(eng, project, f"later-{index:02d}", f"Completed: step {index}\n", T1)

    reads, found = _walk(eng, project, monkeypatch)

    assert len(reads) == len(found) == 1 + open_loops.EVIDENCE_DIGESTS


def test_other_projects_sessions_do_not_make_the_walk_grow(world, monkeypatch):
    from piia_engram import open_loops
    eng, project = world
    other = project.parent / "other"
    other.mkdir()
    _checkpoint(eng, project, T0, current_focus="Ship the exporter", next_actions=[STALE])
    _session(eng, project, "mine-early", f"Completed: {STALE}\n", T1)
    for index in range(open_loops.EVIDENCE_SCAN + 15):
        _session(eng, other, f"other-{index:02d}", f"Completed: step {index}\n", T2)
    _session(eng, project, "mine-latest", "Completed: tidy up\n", T3)

    reads, found = _walk(eng, project, monkeypatch)

    assert found == ["mine-latest"]
    assert len(reads) == 1 + open_loops.EVIDENCE_SCAN
    # Not reached within the bound: the step stays, marked as carried over.
    handoff = _handoff(eng, project)
    assert f"- **next_action**: {STALE}" in handoff and CARRIED in handoff


def test_a_checkpoint_without_open_steps_reads_one_session(world, monkeypatch):
    eng, project = world
    _checkpoint(eng, project, T0, last_completed=["Shipped the exporter"])
    for index in range(4):
        _session(eng, project, f"later-{index}", f"Completed: step {index}\n", T1)

    reads, found = _walk(eng, project, monkeypatch)

    assert len(reads) == len(found) == 1


def test_a_project_without_a_checkpoint_reads_one_session(world, monkeypatch):
    eng, project = world
    for index in range(4):
        _session(eng, project, f"s-{index}", f"Next: step {index}\n", T1)

    reads, found = _walk(eng, project, monkeypatch)

    assert len(reads) == len(found) == 1
