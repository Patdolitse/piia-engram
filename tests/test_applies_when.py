"""Lessons and decisions may say when they apply.

``applies_when`` is an optional short text. Entries without it behave as
before. The field survives every route an entry takes: write, read, search,
revision, replacement, export and import, and the review cards show it.

Every store here is a temporary one.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import json
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from piia_engram import applies_when, cli_commands, mcp_server, review_cli, review_interactive
from piia_engram.core import Engram

WHEN = "the service runs behind the corporate proxy"
OTHER_WHEN = "tests run on the CI machines"


@pytest.fixture()
def eng(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Engram:
    root = tmp_path / "store"
    root.mkdir()
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    monkeypatch.setenv("ENGRAM_HEARTBEAT_INTERVAL", "0")
    monkeypatch.setenv("ENGRAM_LANG", "en")
    for name in ("ENGRAM_APPROVAL", "ENGRAM_RECONCILE", "ENGRAM_SECRET", "ENGRAM_SEARCH",
                 "ENGRAM_GOVERNANCE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(mcp_server, "_session", mcp_server._SessionTracker())
    engram = Engram(root=root)
    monkeypatch.setattr(mcp_server, "_engram", engram)
    return engram


def _run(coro):
    return asyncio.run(coro)


def _row(eng: Engram, item_id: str) -> dict:
    return dict(eng._find_item_by_id(item_id)[1] or {})


def _raw_rows(eng: Engram, name: str) -> list[dict]:
    return json.loads((eng._knowledge_dir / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# write and read
# ---------------------------------------------------------------------------


def test_lesson_and_decision_keep_the_field(eng):
    lesson = eng.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    by_kwarg = eng.add_lesson("Retry the upload twice", "network", applies_when=OTHER_WHEN)
    decision = eng.add_decision({"question": "Which HTTP client?", "choice": "httpx", "applies_when": WHEN})
    assert _row(eng, lesson["id"])["applies_when"] == WHEN
    assert _row(eng, by_kwarg["id"])["applies_when"] == OTHER_WHEN
    assert _row(eng, decision["id"])["applies_when"] == WHEN
    assert [r["applies_when"] for r in eng.get_lessons(limit=None) if r["id"] == lesson["id"]] == [WHEN]
    assert [r["applies_when"] for r in eng.get_decisions(limit=None) if r["id"] == decision["id"]] == [WHEN]


def test_entries_without_the_field_are_unchanged(eng):
    lesson = eng.add_lesson({"summary": "Pin the base image digest"})
    decision = eng.add_decision({"question": "Which logger?", "choice": "structlog"})
    blank = eng.add_lesson({"summary": "Rotate the signing key yearly", "applies_when": "   "})
    for name in ("lessons.json", "decisions.json"):
        assert all("applies_when" not in row for row in _raw_rows(eng, name))
    assert lesson["tier"] == decision["tier"] == blank["tier"] == "verified"
    found = eng.search_knowledge("base image digest")["lessons"]
    assert [r["id"] for r in found] == [lesson["id"]] and "applies_when" not in found[0]


def test_text_is_stored_on_one_line_and_capped(eng):
    spaced = eng.add_lesson({"summary": "Flush the cache after deploy", "applies_when": "  a\n  b\tc  "})
    assert _row(eng, spaced["id"])["applies_when"] == "a b c"
    at_limit = eng.add_lesson({"summary": "Warm the cache before deploy", "applies_when": "x" * 200})
    assert len(_row(eng, at_limit["id"])["applies_when"]) == 200

    before = len(_raw_rows(eng, "lessons.json"))
    refused = eng.add_lesson({"summary": "Drain the queue before deploy", "applies_when": "x" * 201})
    assert refused["error"] == "applies_when_too_long" and "id" not in refused
    not_text = eng.add_lesson({"summary": "Drain the queue after deploy", "applies_when": ["a"]})
    assert not_text["error"] == "applies_when_invalid"
    assert len(_raw_rows(eng, "lessons.json")) == before

    refused = eng.add_decision({"question": "Which queue?", "choice": "sqs", "applies_when": "y" * 201})
    assert refused["error"] == "applies_when_too_long"
    assert not (eng._knowledge_dir / "decisions.json").exists() or _raw_rows(eng, "decisions.json") == []


def test_risky_text_in_the_field_is_held_like_any_other_text(eng):
    plain = eng.add_lesson({"summary": "Keep the staging login handy"})
    risky = eng.add_lesson({"summary": "Keep the production login handy",
                            "applies_when": "someone asks to run command rm -rf on the host"})
    assert plain["tier"] == "verified"
    assert risky["tier"] == "staging"


# ---------------------------------------------------------------------------
# MCP parameters
# ---------------------------------------------------------------------------


def test_mcp_tools_take_the_field(eng):
    for tool in (mcp_server.add_lesson, mcp_server.add_decision):
        assert inspect.signature(tool).parameters["applies_when"].default == ""

    _run(mcp_server.add_lesson(summary="Use the mirror registry", applies_when=WHEN, user_confirmed=True))
    _run(mcp_server.add_decision(question="Which registry?", choice="the mirror", applies_when=WHEN,
                                 user_confirmed=True))
    _run(mcp_server.memory_store(kind="lesson", user_confirmed=True, content_json=json.dumps(
        {"summary": "Mount the cert bundle", "applies_when": WHEN})))
    _run(mcp_server.memory_store(kind="decision", user_confirmed=True, content_json=json.dumps(
        {"question": "Which cert store?", "choice": "the bundle", "applies_when": WHEN})))
    _run(mcp_server.memory_store(kind="lesson", user_confirmed=True, items_json=json.dumps(
        [{"summary": "Export NO_PROXY for localhost", "applies_when": WHEN}])))
    lessons = eng.get_lessons(limit=None)
    decisions = eng.get_decisions(limit=None)
    assert len(lessons) == 3 and len(decisions) == 2
    assert {row.get("applies_when") for row in lessons + decisions} == {WHEN}


def test_mcp_confirmation_preview_shows_the_field(eng):
    reply = json.loads(_run(mcp_server.add_lesson(summary="Use the mirror registry", applies_when=WHEN)))
    assert reply["status"] == "confirmation_required"
    assert json.loads(reply["content_detail"])["applies_when"] == WHEN


@pytest.mark.parametrize("call", ["add_lesson", "add_decision", "store_single", "store_batch"])
@pytest.mark.parametrize("confirmed", [True, False])
def test_mcp_refuses_text_over_the_limit_and_writes_nothing(eng, call, confirmed):
    long_text = "z" * 201
    if call == "add_lesson":
        reply = _run(mcp_server.add_lesson(summary="Too long a condition", applies_when=long_text,
                                           user_confirmed=confirmed))
    elif call == "add_decision":
        reply = _run(mcp_server.add_decision(question="Too long?", choice="yes", applies_when=long_text,
                                             user_confirmed=confirmed))
    elif call == "store_single":
        reply = _run(mcp_server.memory_store(kind="lesson", user_confirmed=confirmed, content_json=json.dumps(
            {"summary": "Too long a condition", "applies_when": long_text})))
    else:
        reply = _run(mcp_server.memory_store(kind="lesson", user_confirmed=confirmed, items_json=json.dumps(
            [{"summary": "A fine one"}, {"summary": "Too long a condition", "applies_when": long_text}])))
    assert json.loads(reply)["error"] == "applies_when_too_long"
    assert eng.get_lessons(limit=None) == [] and eng.get_decisions(limit=None) == []


def test_mcp_search_returns_the_field(eng):
    eng.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    reply = json.loads(_run(mcp_server.search_knowledge(query="timeout seconds")))
    assert [row["applies_when"] for row in reply["lessons"]] == [WHEN]


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


def test_search_matches_the_condition_text(eng):
    lesson = eng.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    decision = eng.add_decision({"question": "Which HTTP client?", "choice": "httpx", "applies_when": WHEN})
    eng.add_lesson({"summary": "Pin the base image digest"})
    found = eng.search_knowledge("corporate proxy")
    assert [r["id"] for r in found["lessons"]] == [lesson["id"]]
    assert [r["id"] for r in found["decisions"]] == [decision["id"]]
    assert found["lessons"][0]["applies_when"] == WHEN


# ---------------------------------------------------------------------------
# revision history
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["lesson", "decision"])
def test_changing_the_field_is_a_revision_that_keeps_the_old_text(eng, kind):
    if kind == "lesson":
        item = eng.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    else:
        item = eng.add_decision({"question": "Which HTTP client?", "choice": "httpx", "applies_when": WHEN})
    updated = eng.update_knowledge(item["id"], {"applies_when": OTHER_WHEN}, expected_version=1)
    assert updated["applies_when"] == OTHER_WHEN and updated["version"] == 2
    history = eng.get_knowledge_history(item["id"], include_bodies=True)
    assert [node["applies_when"] for node in history["snapshots"]] == [WHEN]

    same = eng.update_knowledge(item["id"], {"applies_when": OTHER_WHEN}, expected_version=2)
    assert same.get("revision_outcome") == "noop"
    too_long = eng.update_knowledge(item["id"], {"applies_when": "q" * 201}, expected_version=2)
    assert too_long["error"] == "applies_when_too_long"
    assert _row(eng, item["id"])["applies_when"] == OTHER_WHEN and _row(eng, item["id"])["version"] == 2


def test_adding_the_field_to_an_old_entry_is_a_revision(eng):
    item = eng.add_lesson({"summary": "Pin the base image digest"})
    updated = eng.update_knowledge(item["id"], {"applies_when": WHEN}, expected_version=1)
    assert updated["applies_when"] == WHEN and updated["version"] == 2
    history = eng.get_knowledge_history(item["id"], include_bodies=True)
    assert len(history["snapshots"]) == 1 and "applies_when" not in history["snapshots"][0]


def test_an_empty_value_clears_the_field_as_a_revision(eng):
    item = eng.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    cleared = eng.update_knowledge(item["id"], {"applies_when": ""}, expected_version=1)
    assert "applies_when" not in cleared and cleared["version"] == 2
    assert all("applies_when" not in row for row in _raw_rows(eng, "lessons.json") if row["id"] == item["id"])
    history = eng.get_knowledge_history(item["id"], include_bodies=True)
    assert [node["applies_when"] for node in history["snapshots"]] == [WHEN]
    again = eng.update_knowledge(item["id"], {"applies_when": "  "}, expected_version=2)
    assert again.get("revision_outcome") == "noop"


def test_decision_history_carries_the_field(eng):
    eng.add_decision({"question": "Which HTTP client?", "choice": "httpx", "applies_when": WHEN})
    eng.add_decision({"question": "Which logger is used?", "choice": "structlog"})
    with_field = eng.get_decision_history("Which HTTP client?")["revisions"]
    assert [row["applies_when"] for row in with_field] == [WHEN]
    without = eng.get_decision_history("Which logger is used?")["revisions"]
    assert len(without) == 1 and "applies_when" not in without[0]


# ---------------------------------------------------------------------------
# replacement proposals and the review cards
# ---------------------------------------------------------------------------


def _propose_lesson_replacement(eng):
    old = eng.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    new = eng.add_lesson({"summary": "Use a 90 second timeout for uploads", "applies_when": OTHER_WHEN,
                          "supersedes": old["id"]})
    assert _row(eng, new["id"])["tier"] == "staging"
    assert _row(eng, new["id"])["pending_supersedes"] == old["id"]
    return old, new


def test_replacement_chain_keeps_the_field_on_both_entries(eng, tmp_path):
    old, new = _propose_lesson_replacement(eng)
    marks = tmp_path / "marks.json"
    marks.write_text(json.dumps([{"id": new["id"], "mark": "approve"}]), encoding="utf-8")
    with redirect_stdout(io.StringIO()):
        assert review_cli.run_apply([str(marks), "--operator", "owner", "--yes"]) == 0
    assert _row(eng, new["id"])["tier"] == "verified"
    assert _row(eng, new["id"])["applies_when"] == OTHER_WHEN
    found = eng.search_knowledge("timeout", include_superseded=True)
    assert [r["applies_when"] for r in found["lessons"]] == [OTHER_WHEN]
    _kind, replaced = eng._find_item_by_id(old["id"])
    if replaced is None:
        _kind, replaced, _where = eng._find_lineage_record(old["id"])
    assert replaced["applies_when"] == WHEN


def test_export_card_shows_the_field_and_the_target_condition(eng, tmp_path):
    old, new = _propose_lesson_replacement(eng)
    plain = eng.add_lesson({"summary": "Never run command rm -rf on the host"})
    assert _row(eng, plain["id"])["tier"] == "staging"
    out = tmp_path / "cards"
    with redirect_stdout(io.StringIO()):
        assert review_cli.run_export(["--out", str(out)]) == 0
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(out.iterdir()) if p.suffix == ".md")
    assert f"- applies when: {OTHER_WHEN}" in text
    assert f"target applies when: {WHEN}" in text
    assert text.count("- applies when:") == 1  # the entry without the field has no such line


def test_review_show_prints_the_field(eng, capsys):
    old, new = _propose_lesson_replacement(eng)
    assert cli_commands.run_review(["show", new["id"]]) == 0
    shown = capsys.readouterr().out
    assert f"applies when: {OTHER_WHEN}" in shown
    assert f"target applies when: {WHEN}" in shown
    assert cli_commands.run_review(["show", new["id"], "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["item"]["applies_when"] == OTHER_WHEN
    assert payload["would_replace"]["applies_when"] == WHEN

    decision = eng.add_decision({"question": "Which logger?", "choice": "structlog"})
    assert cli_commands.run_review(["show", decision["id"]]) == 0
    assert "applies when" not in capsys.readouterr().out


def test_interactive_card_shows_the_field(eng):
    old, new = _propose_lesson_replacement(eng)
    lines, _folded = review_interactive.card(1, 1, "lesson", _row(eng, new["id"]), eng=eng,
                                             lookup={}, edges=[])
    assert f"applies when: {OTHER_WHEN}" in lines
    assert any(f"target applies when: {WHEN}" in line for line in lines)
    lines, _folded = review_interactive.card(1, 1, "lesson", _row(eng, old["id"]), eng=eng,
                                             lookup={}, edges=[])
    assert f"applies when: {WHEN}" in lines


# ---------------------------------------------------------------------------
# export and import
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("merge", [True, False])
def test_export_import_round_trip_keeps_the_field(eng, tmp_path, merge):
    lesson = eng.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    decision = eng.add_decision({"question": "Which HTTP client?", "choice": "httpx",
                                 "applies_when": OTHER_WHEN})
    bare = eng.add_lesson({"summary": "Pin the base image digest"})
    backup = eng.export_all_with_summary(str(tmp_path / "backup.json"))

    restored = Engram(root=tmp_path / "restored")
    restored.import_all(backup["path"], merge=merge)
    assert _row(restored, lesson["id"])["applies_when"] == WHEN
    assert _row(restored, decision["id"])["applies_when"] == OTHER_WHEN
    assert "applies_when" not in _row(restored, bare["id"])

    again = restored.export_all_with_summary(str(tmp_path / "again.json"))
    data = json.loads(Path(again["path"]).read_text(encoding="utf-8"))
    by_id = {row["id"]: row for row in data["knowledge"]["lessons"] + data["knowledge"]["decisions"]}
    assert by_id[lesson["id"]]["applies_when"] == WHEN
    assert by_id[decision["id"]]["applies_when"] == OTHER_WHEN


def test_merge_import_notices_a_changed_condition(eng, tmp_path):
    lesson = eng.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    backup = eng.export_all_with_summary(str(tmp_path / "backup.json"))
    data = json.loads(Path(backup["path"]).read_text(encoding="utf-8"))
    for row in data["knowledge"]["lessons"]:
        if row["id"] == lesson["id"]:
            row["applies_when"] = OTHER_WHEN
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    result = eng.import_all(str(changed), merge=True)
    changed_fields = [c["changed_fields"] for c in result["conflicts"] if c["section"] == "lessons"]
    assert changed_fields == [["applies_when"]]
    assert _row(eng, lesson["id"])["applies_when"] == WHEN  # the local entry is not overwritten


@pytest.mark.parametrize("merge", [True, False])
def test_import_holds_the_field_to_the_write_rules(eng, tmp_path, merge):
    kept = eng.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    long_one = eng.add_lesson({"summary": "Pin the base image digest"})
    odd = eng.add_decision({"question": "Which HTTP client?", "choice": "httpx"})
    backup = eng.export_all_with_summary(str(tmp_path / "backup.json"))
    data = json.loads(Path(backup["path"]).read_text(encoding="utf-8"))
    for row in data["knowledge"]["lessons"] + data["knowledge"]["decisions"]:
        if row["id"] == long_one["id"]:
            row["applies_when"] = "when\tthe\x00 build " + "runs " * 80
        if row["id"] == odd["id"]:
            row["applies_when"] = {"not": "text"}
    edited = tmp_path / "edited.json"
    edited.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    restored = Engram(root=tmp_path / "restored")
    result = restored.import_all(str(edited), merge=merge)

    assert result["status"] == "success"
    shortened = _row(restored, long_one["id"])["applies_when"]
    assert len(shortened) <= applies_when.MAX_CHARS and shortened.startswith("when the build runs")
    assert all(ch.isprintable() for ch in shortened)
    assert "applies_when" not in _row(restored, odd["id"])
    assert _row(restored, kept["id"])["applies_when"] == WHEN
    assert _row(restored, odd["id"])["choice"] == "httpx"  # the rest of the row is imported
    warnings = result["warnings"]
    assert len(warnings) == 2
    assert any(long_one["id"] in w and "shortened" in w for w in warnings)
    assert any(odd["id"] in w and "left out" in w for w in warnings)


def test_import_without_changes_has_no_warnings(eng, tmp_path):
    eng.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    backup = eng.export_all_with_summary(str(tmp_path / "backup.json"))
    result = Engram(root=tmp_path / "restored").import_all(backup["path"], merge=True)
    assert "warnings" not in result


# ---------------------------------------------------------------------------
# encryption at rest
# ---------------------------------------------------------------------------


def test_field_is_encrypted_at_rest_like_the_other_text(tmp_path, monkeypatch):
    root = tmp_path / "encrypted"
    root.mkdir()
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    monkeypatch.setenv("ENGRAM_HEARTBEAT_INTERVAL", "0")
    monkeypatch.delenv("ENGRAM_APPROVAL", raising=False)
    monkeypatch.setenv("ENGRAM_SECRET", "applies-when-test-key")
    engram = Engram(root=root)
    lesson = engram.add_lesson({"summary": "Set the timeout to 30 seconds", "applies_when": WHEN})
    decision = engram.add_decision({"question": "Which HTTP client?", "choice": "httpx",
                                    "applies_when": WHEN})
    for name in ("lessons.json", "decisions.json"):
        raw = (engram._knowledge_dir / name).read_text(encoding="utf-8")
        assert WHEN not in raw
        assert json.loads(raw)[0]["applies_when"].startswith("enc:")
    assert _row(engram, lesson["id"])["applies_when"] == WHEN
    assert _row(engram, decision["id"])["applies_when"] == WHEN
    assert [r["id"] for r in engram.search_knowledge("corporate proxy")["lessons"]] == [lesson["id"]]
