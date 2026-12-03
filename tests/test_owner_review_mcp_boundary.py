"""Only the Owner's local review makes an entry "approved", in every approval mode.

The resume brief index and the per-prompt hook label an entry ``approved`` when
the Owner reviewed it. These tests go through the MCP tool functions (the
boundary an agent uses) in the default approval mode: an agent that saves an
entry and then confirms it over MCP, or edits an approved entry over MCP, must
not end up with an ``approved`` label in either place. An entry approved with
the local review stays approved until its content changes.

Every store here lives under tmp_path.
"""

from __future__ import annotations

import asyncio
import io
import json
import sys
from pathlib import Path

import pytest

from piia_engram import mcp_server, recall_policy
from piia_engram.core import Engram
from piia_engram.hooks import prompt_recall

LESSON_TITLE = "Quokka census harness needs the walrus fixture loaded first"
LESSON_PROMPT = "Run the quokka census harness with the walrus fixture"
DECISION_QUESTION = "Which pelican queue drains the narwhal invoices"
DECISION_PROMPT = "Wire the narwhal invoices into the pelican queue"


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "store"
    root.mkdir()
    project = tmp_path / "sample"
    project.mkdir()
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    monkeypatch.setenv("ENGRAM_HEARTBEAT_INTERVAL", "0")
    for name in ("ENGRAM_APPROVAL", "ENGRAM_RECONCILE", "ENGRAM_SECRET", "ENGRAM_SEARCH",
                 "ENGRAM_GOVERNANCE", "ENGRAM_CLIENT_TYPE", "CLAUDE_INVOKED_BY",
                 prompt_recall.SWITCH_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(prompt_recall.BUDGET_ENV, "60")
    monkeypatch.setattr(mcp_server, "_session", mcp_server._SessionTracker())
    eng = Engram(root=root)
    monkeypatch.setattr(mcp_server, "_engram", eng)
    return eng, str(project)


def _call(coro) -> dict:
    out = asyncio.run(coro)
    return json.loads(out) if isinstance(out, str) else out


def _run(coro) -> str:
    return asyncio.run(coro)


def _id_of(eng: Engram, kind: str, text: str) -> str:
    filename = "lessons.json" if kind == "lesson" else "decisions.json"
    rows = eng._read_entries(eng._knowledge_dir / filename, kind, migrate=False)
    key = "summary" if kind == "lesson" else "question"
    ids = [r["id"] for r in rows if r.get(key) == text and not r.get("snapshot_of")]
    assert len(ids) == 1, rows
    return ids[0]


def _row(eng: Engram, item_id: str) -> dict:
    return dict(eng._find_item_by_id(item_id)[1] or {})


def _brief_line(eng: Engram, project: str, item_id: str) -> str:
    markdown = eng.get_resume_brief(project)["markdown"]
    lines = [line for line in markdown.splitlines() if f"{item_id}:" in line or f"id: {item_id}" in line]
    assert len(lines) == 1, markdown
    return lines[0]


def _approved(line: str) -> bool:
    return "[approved]" in line or "; approved)" in line


def _hook(monkeypatch, capsys, project: str, prompt: str, session: str) -> str:
    payload = {"session_id": session, "cwd": project, "hook_event_name": "UserPromptSubmit",
               "prompt": prompt}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "argv", ["prompt_recall"])
    capsys.readouterr()
    assert prompt_recall.main() == 0
    return capsys.readouterr().out


def _mcp_lesson(eng: Engram, project: str) -> str:
    _run(mcp_server.add_lesson(summary=LESSON_TITLE, detail="Load the fixture before the run.",
                                       domain="type:lesson", project_folder=project,
                               user_confirmed=True))
    return _id_of(eng, "lesson", LESSON_TITLE)


def _mcp_decision(eng: Engram, project: str) -> str:
    _run(mcp_server.add_decision(question=DECISION_QUESTION, choice="the blue queue",
                                         reasoning="It already batches invoices.",
                                         domain="type:decision", project_folder=project,
                                 user_confirmed=True))
    return _id_of(eng, "decision", DECISION_QUESTION)


def _locally_approved(eng: Engram, project: str, kind: str) -> str:
    """Proposed, then approved with the local review (the Owner's path)."""
    if kind == "lesson":
        row = eng.add_lesson({"summary": LESSON_TITLE, "tier": "staging"}, project_folder=project)
    else:
        row = eng.add_decision({"question": DECISION_QUESTION, "choice": "the blue queue",
                                "tier": "staging"}, project_folder=project)
    assert eng.promote_knowledge(row["id"])["status"] == "promoted"
    return row["id"]


# ---------------------------------------------------------------------------
# an agent's own confirmation over MCP
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["lesson", "decision"])
@pytest.mark.parametrize("by", ["human", "test"])
def test_mcp_confirmation_does_not_make_an_entry_approved(world, monkeypatch, capsys, kind, by):
    eng, project = world
    item_id = _mcp_lesson(eng, project) if kind == "lesson" else _mcp_decision(eng, project)
    assert _row(eng, item_id)["tier"] == "verified"

    confirmed = _call(mcp_server.confirm_knowledge(item_id=item_id, by=by))
    assert confirmed.get("id") == item_id, confirmed

    row = _row(eng, item_id)
    assert row["provenance"]["confirmation_origin"] == "mcp"
    assert "owner_reviewed_version" not in row["provenance"]
    assert recall_policy.is_owner_reviewed(row) is False
    line = _brief_line(eng, project, item_id)
    assert not _approved(line) and "unreviewed" in line
    prompt = LESSON_PROMPT if kind == "lesson" else DECISION_PROMPT
    assert _hook(monkeypatch, capsys, project, prompt, f"s-{kind}-{by}") == ""


def test_mcp_confirmation_cannot_complete_the_pre_stamp_review_pattern(world):
    """A promotion field carried in on write plus an MCP confirmation is not a review."""
    eng, project = world
    saved = eng.add_lesson({"summary": LESSON_TITLE, "promotion_reason": "user_confirmed",
                            "promoted_at": "2026-11-01T00:00:00"}, project_folder=project)
    with mcp_server_origin():
        eng.confirm_knowledge(saved["id"], by="human")
    row = _row(eng, saved["id"])
    assert row["provenance"]["confirmation_source"] == "human"
    assert recall_policy.is_owner_reviewed(row) is False


def mcp_server_origin():
    from piia_engram import write_provenance

    return write_provenance.origin_scope(write_provenance.ORIGIN_MCP, client_name="claude-code")


# ---------------------------------------------------------------------------
# an approved entry edited over MCP
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind,updates", [
    ("lesson", {"summary": LESSON_TITLE + " and the otter seed"}),
    ("lesson", {"detail": "Load it twice."}),
    ("lesson", {"applies_when": "the census runs on the nightly host"}),
    ("decision", {"choice": "the red queue"}),
    ("decision", {"reasoning": "Cheaper."}),
    ("decision", {"applies_when": "invoices come from the EU shop"}),
])
def test_editing_an_approved_entry_over_mcp_drops_the_approved_label(world, monkeypatch, capsys,
                                                                    kind, updates):
    eng, project = world
    item_id = _locally_approved(eng, project, kind)
    assert recall_policy.is_owner_reviewed(_row(eng, item_id)) is True
    assert _approved(_brief_line(eng, project, item_id))

    version = int(_row(eng, item_id).get("version") or 1)
    edited = _call(mcp_server.update_knowledge(item_id=item_id, updates_json=json.dumps(updates),
                                               expected_version=version))
    assert "error" not in edited, edited

    row = _row(eng, item_id)
    assert int(row["version"]) == version + 1
    assert recall_policy.is_owner_reviewed(row) is False
    line = _brief_line(eng, project, item_id)
    assert not _approved(line) and "unreviewed" in line
    prompt = LESSON_PROMPT if kind == "lesson" else DECISION_PROMPT
    assert _hook(monkeypatch, capsys, project, prompt, f"edit-{kind}-{sorted(updates)[0]}") == ""


def test_a_new_local_review_after_the_edit_makes_it_approved_again(world):
    eng, project = world
    item_id = _locally_approved(eng, project, "lesson")
    _call(mcp_server.update_knowledge(item_id=item_id, updates_json=json.dumps({"detail": "Twice."}),
                                      expected_version=1))
    assert recall_policy.is_owner_reviewed(_row(eng, item_id)) is False
    eng.confirm_knowledge(item_id, by="human")  # the local confirm command's path
    assert recall_policy.is_owner_reviewed(_row(eng, item_id)) is True


def test_only_a_content_change_drops_the_approved_label(world):
    eng, project = world
    item_id = _locally_approved(eng, project, "lesson")
    eng.update_lesson(item_id, {"domain": "type:lesson"})  # domain is content for lessons
    assert recall_policy.is_owner_reviewed(_row(eng, item_id)) is False
    other = _locally_approved(eng, project, "decision")
    eng.update_decision(other, {"domain": "infra"})  # domain is metadata for decisions
    assert recall_policy.is_owner_reviewed(_row(eng, other)) is True


# ---------------------------------------------------------------------------
# the Owner's path keeps working
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["lesson", "decision"])
def test_local_review_approval_is_approved_in_brief_and_hook(world, monkeypatch, capsys, kind):
    eng, project = world
    item_id = _locally_approved(eng, project, kind)
    row = _row(eng, item_id)
    assert row["provenance"]["owner_reviewed_version"] == 1
    assert row["provenance"]["confirmation_origin"] != "mcp"
    assert _approved(_brief_line(eng, project, item_id))
    prompt = LESSON_PROMPT if kind == "lesson" else DECISION_PROMPT
    out = _hook(monkeypatch, capsys, project, prompt, f"ok-{kind}")
    assert item_id in out and "approved" in out


def test_mcp_confirmation_of_an_approved_entry_keeps_it_approved(world):
    eng, project = world
    item_id = _locally_approved(eng, project, "lesson")
    _call(mcp_server.confirm_knowledge(item_id=item_id, by="human"))
    row = _row(eng, item_id)
    assert row["provenance"]["confirmation_origin"] == "mcp"
    assert recall_policy.is_owner_reviewed(row) is True


def test_the_stamp_cannot_be_written_in(world):
    eng, project = world
    stamp = {"confirmation_source": "human", "confirmation_origin": "cli", "owner_reviewed_version": 1}
    _run(mcp_server.add_lesson(summary=LESSON_TITLE, project_folder=project,
                               source_agent="owner", user_confirmed=True))
    item_id = _id_of(eng, "lesson", LESSON_TITLE)
    refused = _call(mcp_server.update_knowledge(
        item_id=item_id, updates_json=json.dumps({"provenance": stamp}), expected_version=1))
    assert refused.get("error") == "provenance_immutable"
    local = eng.add_lesson({"summary": "Otter seed is regenerated weekly", "provenance": stamp},
                           project_folder=project)
    assert recall_policy.is_owner_reviewed(_row(eng, local["id"])) is False


# ---------------------------------------------------------------------------
# entries reviewed before the stamp existed
# ---------------------------------------------------------------------------


_LEGACY = {"id": "legacy00001", "summary": "Legacy reviewed entry", "status": "active",
           "tier": "verified", "promotion_reason": "user_confirmed",
           "promoted_at": "2026-05-01T00:00:00", "provenance": {"confirmation_source": "human"}}


@pytest.mark.parametrize("change,approved", [
    ({}, True),
    ({"version": 2}, False),                                  # edited after the review
    ({"provenance": {"confirmation_source": "human", "confirmation_origin": "mcp"}}, False),
    ({"promotion_reason": None}, False),                      # a bare confirmation stamp
    ({"provenance": {"confirmation_source": "anchor"}}, False),
])
def test_entries_reviewed_before_the_stamp(change, approved):
    row = {**_LEGACY, **change}
    row = {k: v for k, v in row.items() if v is not None}
    assert recall_policy.is_owner_reviewed(row) is approved
