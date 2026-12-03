"""Lesson proposals from a session's record of a correction or a failure.

Off by default. With ``ENGRAM_LESSONS_FROM_FAILURES=1`` a session that
recorded why its last attempt failed, or a session summary that reports a
user correction or a fixed failure, yields at most one lesson proposal. The
proposal waits in the review queue in every approval mode, says when it
applies, and is marked as extracted automatically.

All transcripts, stores and profiles are synthetic.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from task_checkpoint_harness import install_capture_success

from piia_engram import lesson_signals
from piia_engram.core import Engram
from piia_engram.hooks import _processor, _producer, spool

LABELS = ("Goal", "Constraint", "Risk", "Last failure reason", "Next")
GOAL = "Make the upload retry test stable"
FAILURE = "The retry test timed out because the fake server never closed the socket"
VALUES = (GOAL, "Keep the public upload API unchanged", "unknown", FAILURE, "Close the socket in the fake server")
NO_FAILURE = (GOAL, "Keep the public upload API unchanged", "unknown", "unknown", "Close the socket in the fake server")
CORRECTION = ("The user corrected the install step: use pnpm instead of npm "
              "when installing dependencies in the web workspace")
FIXED = "The build failed and was fixed by clearing the cache when the lockfile changes"
PLAIN = "We looked at the dashboard layout for a while"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("ENGRAM_APPROVAL", "ENGRAM_RECONCILE", "ENGRAM_SECRET", "ENGRAM_SEARCH",
                 "ENGRAM_GOVERNANCE", "ENGRAM_LESSONS_FROM_FAILURES",
                 "ENGRAM_HOOK_TASK_CHECKPOINT_V1", "ENGRAM_HOOK_TRANSCRIPT_ROOTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENGRAM_HEARTBEAT_INTERVAL", "0")
    monkeypatch.setenv("ENGRAM_SPOOL_AUTODRAIN", "0")


@pytest.fixture()
def eng(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Engram:
    root = tmp_path / "store"
    root.mkdir()
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    return Engram(root=root)


def _switch(monkeypatch, mode: str, on: bool = True) -> None:
    if on:
        monkeypatch.setenv("ENGRAM_LESSONS_FROM_FAILURES", "1")
    if mode == "strict":
        monkeypatch.setenv("ENGRAM_APPROVAL", "strict")


def _lessons(eng: Engram) -> list[dict]:
    path = eng._knowledge_dir / "lessons.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _proposals(eng: Engram) -> list[dict]:
    return [row for row in _lessons(eng) if lesson_signals.made_here(row)]


def _verified(eng: Engram) -> list[str]:
    return sorted(row["id"] for row in _lessons(eng) if row.get("tier") == "verified")


# -- a Stop event that carries a task checkpoint -----------------------------


def _block(values) -> str:
    return "\n".join(f"{label}: {value}" for label, value in zip(LABELS, values))


def _queue_stop(monkeypatch, tmp_path: Path, values, name: str = "transcript.jsonl") -> Path:
    monkeypatch.setenv("ENGRAM_HOOK_TASK_CHECKPOINT_V1", "1")
    monkeypatch.setenv("ENGRAM_HOOK_TRANSCRIPT_ROOTS", json.dumps([str(tmp_path)]))
    install_capture_success(monkeypatch)
    transcript = tmp_path / name
    entry = {"type": "assistant", "message": {"role": "assistant",
                                              "content": [{"type": "text", "text": _block(values)}]}}
    transcript.write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    monkeypatch.setattr(_producer.sys, "stdin", io.StringIO(json.dumps({
        "cwd": str(project), "transcript_path": str(transcript), "hook_event_name": "Stop"})))
    assert _producer.claude_event("claude_stop") == 0
    return project


def _drain(eng: Engram, expected: int = 1) -> None:
    report = spool.drain(eng.root, engram=eng)
    assert report["processed"] == expected and report["failed"] == 0, report


@pytest.mark.parametrize("mode", ["default", "strict"])
def test_recorded_failure_becomes_one_pending_proposal(eng, monkeypatch, tmp_path, mode):
    seeded = eng.add_lesson({"summary": "Pin the base image digest"})
    before = _verified(eng)
    assert before == [seeded["id"]]
    _switch(monkeypatch, mode)
    _queue_stop(monkeypatch, tmp_path, VALUES)
    _drain(eng)

    proposals = _proposals(eng)
    assert len(proposals) == 1
    row = proposals[0]
    assert row["summary"] == FAILURE and row["applies_when"] == GOAL
    assert row["detail"].startswith("Proposed automatically from a session checkpoint")
    assert row["tier"] == "staging" and row["approval_status"] == "pending"
    assert row["extraction"]["method"] == "session_signal"
    assert row["extraction"]["trigger_reason"] == "failure_checkpoint"
    assert row["source_tool"] == "claude_code"
    assert "type:lesson" in row["domain"]
    assert _verified(eng) == before
    # the proposal is not handed out as reviewed knowledge
    assert [r["id"] for r in eng.search_knowledge("retry test timed out")["lessons"]] == []


@pytest.mark.parametrize("mode", ["default", "strict"])
def test_no_recorded_failure_no_proposal(eng, monkeypatch, tmp_path, mode):
    _switch(monkeypatch, mode)
    _queue_stop(monkeypatch, tmp_path, NO_FAILURE)
    _drain(eng)
    assert _lessons(eng) == []


@pytest.mark.parametrize("switch", [None, "0", "true", "yes", " 1", "2"])
def test_switch_off_changes_nothing(eng, monkeypatch, tmp_path, switch):
    if switch is not None:
        monkeypatch.setenv("ENGRAM_LESSONS_FROM_FAILURES", switch)
    monkeypatch.setattr(lesson_signals, "from_task_checkpoint",
                        lambda *a, **kw: pytest.fail("signal rule ran with the switch off"))
    monkeypatch.setattr(lesson_signals, "from_sentence",
                        lambda *a, **kw: pytest.fail("signal rule ran with the switch off"))
    _queue_stop(monkeypatch, tmp_path, VALUES)
    _drain(eng)
    assert _lessons(eng) == []
    result = eng.extract_session_insights(CORRECTION + ". " + FIXED + ".", source_tool="claude_code")
    assert all(not lesson_signals.made_here(row) for row in _lessons(eng))
    assert all("applies_when" not in row for row in _lessons(eng))
    assert "signal_proposals" not in result


def test_one_proposal_per_session_across_stop_events(eng, monkeypatch, tmp_path):
    _switch(monkeypatch, "default")
    _queue_stop(monkeypatch, tmp_path, VALUES)
    _drain(eng)
    later = (GOAL, VALUES[1], "unknown", "The linter rejected the unused import in the retry helper", VALUES[4])
    _queue_stop(monkeypatch, tmp_path, later)           # same transcript: the same session
    _drain(eng)
    assert [row["summary"] for row in _proposals(eng)] == [FAILURE]

    _queue_stop(monkeypatch, tmp_path, later, name="another-session.jsonl")
    _drain(eng)
    assert len(_proposals(eng)) == 2


def test_replayed_event_writes_no_second_proposal(eng, monkeypatch, tmp_path):
    _switch(monkeypatch, "default")
    _queue_stop(monkeypatch, tmp_path, VALUES)
    queued = next(iter(spool.spool_dir(eng.root).glob("*.jsonl")))
    event = spool._read_event(queued)
    event["prepared"] = _processor.prepare(event, eng.root, eng)
    _processor.freeze_checkpoint_provenance(event, eng.root, eng)
    _processor.process(event, eng.root, eng)
    _processor.process(event, eng.root, eng)
    assert len(_proposals(eng)) == 1


def test_very_similar_existing_lesson_means_no_proposal(eng, monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    existing = eng.add_lesson({"summary": FAILURE + " again", "project_folder": str(project)})
    _switch(monkeypatch, "default")
    _queue_stop(monkeypatch, tmp_path, VALUES)
    _drain(eng)
    assert [row["id"] for row in _lessons(eng)] == [existing["id"]]


def test_unrelated_existing_lesson_does_not_block_the_proposal(eng, monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    eng.add_lesson({"summary": "Pin the base image digest", "project_folder": str(project)})
    _switch(monkeypatch, "default")
    _queue_stop(monkeypatch, tmp_path, VALUES)
    _drain(eng)
    assert len(_proposals(eng)) == 1


def test_secret_shaped_text_is_never_proposed(eng, monkeypatch):
    _switch(monkeypatch, "default")
    task = {"goal": GOAL, "last_failure_reason": "login failed with token=abcd1234efgh5678ijkl"}
    event = {"event_id": "e" * 32, "client": "claude_code", "payload": {"transcript_path": "t"}}
    assert _processor._propose_failure_lesson(eng, event, task, "") is None
    assert _lessons(eng) == []


def test_a_failing_proposal_write_does_not_fail_the_event(eng, monkeypatch, tmp_path):
    _switch(monkeypatch, "default")
    _queue_stop(monkeypatch, tmp_path, VALUES)

    def boom(*args, **kwargs):
        raise RuntimeError("write failed")

    monkeypatch.setattr(_processor._EventWriter, "add_lesson", boom)
    _drain(eng)
    assert _lessons(eng) == []
    assert list((eng.root / "contexts" / "claude_code").glob("*.digest.json"))


# -- a session summary --------------------------------------------------------


@pytest.mark.parametrize("mode", ["default", "strict"])
@pytest.mark.parametrize("sentence,reason,condition", [
    (CORRECTION, "user_correction", "installing dependencies in the web workspace"),
    (FIXED, "failure_then_fix", "the lockfile changes"),
    ("用户纠正了发布步骤，在发布新版本时必须先运行完整测试", "user_correction", "发布新版本"),
])
def test_summary_signal_becomes_one_pending_proposal(eng, monkeypatch, mode, sentence, reason, condition):
    seeded = eng.add_lesson({"summary": "Pin the base image digest"})
    before = _verified(eng)
    _switch(monkeypatch, mode)
    result = eng.extract_session_insights(PLAIN + ". " + sentence + ".", source_tool="claude_code",
                                          source_ref="session-1")
    proposals = _proposals(eng)
    assert len(proposals) == 1, result
    row = proposals[0]
    assert row["summary"] == sentence
    assert row["applies_when"] == condition
    assert row["detail"].startswith("Proposed automatically from a session summary")
    assert row["tier"] == "staging" and row["approval_status"] == "pending"
    assert row["extraction"]["method"] == "session_signal" and "type:lesson" in row["domain"]
    assert row["extraction"]["trigger_reason"] == reason
    assert result["signal_proposals"] == 1
    assert _verified(eng) == before == [seeded["id"]]


def test_summary_without_a_signal_gets_no_proposal(eng, monkeypatch):
    _switch(monkeypatch, "default")
    result = eng.extract_session_insights(
        PLAIN + ". The deploy finished and the team reviewed the layout when the build was green.",
        source_tool="claude_code", source_ref="session-1")
    assert _proposals(eng) == []
    assert result["signal_proposals"] == 0


def test_signal_without_a_stated_condition_gets_no_proposal(eng, monkeypatch):
    _switch(monkeypatch, "default")
    eng.extract_session_insights("The user corrected the install step: use pnpm instead of npm.",
                                 source_tool="claude_code", source_ref="session-1")
    assert _proposals(eng) == []


def test_summary_yields_at_most_one_proposal_per_session(eng, monkeypatch):
    _switch(monkeypatch, "default")
    eng.extract_session_insights(CORRECTION + ". " + FIXED + ".", source_tool="claude_code",
                                 source_ref="session-1")
    assert [row["summary"] for row in _proposals(eng)] == [CORRECTION]
    eng.extract_session_insights(FIXED + ".", source_tool="claude_code", source_ref="session-1")
    assert len(_proposals(eng)) == 1
    eng.extract_session_insights(FIXED + ".", source_tool="claude_code", source_ref="session-2")
    assert len(_proposals(eng)) == 2


# -- the rules themselves -----------------------------------------------------


def test_rules_are_plain_text_rules():
    assert lesson_signals.from_task_checkpoint({"goal": GOAL, "last_failure_reason": None}) is None
    assert lesson_signals.from_task_checkpoint({"goal": None, "last_failure_reason": FAILURE}) is None
    long_goal = "g" * 240
    made = lesson_signals.from_task_checkpoint({"goal": long_goal, "last_failure_reason": FAILURE})
    assert len(made["applies_when"]) == 200
    assert lesson_signals.from_sentence(PLAIN) is None
    assert lesson_signals.from_sentence("The build failed when the lockfile changed") is None  # not fixed
    assert lesson_signals.session_key("", "b") == lesson_signals.session_key("b")
    assert lesson_signals.session_key("", None) == ""


# -- a Stop event whose summary carries the assistant text digest ------------------


def _assistant(text: str) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def _queue_long_stop(monkeypatch, tmp_path: Path, texts: list[str]) -> None:
    transcript = tmp_path / "long.jsonl"
    entries = [_assistant(text) for text in texts]
    transcript.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries), encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    monkeypatch.setattr(_producer.sys, "stdin", io.StringIO(json.dumps({
        "cwd": str(project), "transcript_path": str(transcript), "hook_event_name": "Stop"})))
    assert _producer.claude_event("claude_stop") == 0


@pytest.mark.parametrize("on", [True, False])
def test_digest_summary_signal_through_the_hook_queue(eng, monkeypatch, tmp_path, on):
    _switch(monkeypatch, "default", on=on)
    monkeypatch.setattr(eng, "get_preferences", lambda: {"hook_content_digest_v2": True})
    _queue_long_stop(monkeypatch, tmp_path, [PLAIN + "."] * 11 + [FIXED + "."])
    _drain(eng)
    proposals = _proposals(eng)
    if not on:
        assert proposals == [] and all("applies_when" not in row for row in _lessons(eng))
        return
    assert len(proposals) == 1
    assert proposals[0]["applies_when"] == "the lockfile changes" and proposals[0]["tier"] == "staging"
    assert all(row["tier"] == "staging" for row in _lessons(eng))


def test_checkpoint_and_digest_of_one_session_share_the_single_proposal(eng, monkeypatch, tmp_path):
    _switch(monkeypatch, "default")
    monkeypatch.setattr(eng, "get_preferences", lambda: {"hook_content_digest_v2": True})
    monkeypatch.setenv("ENGRAM_HOOK_TASK_CHECKPOINT_V1", "1")
    monkeypatch.setenv("ENGRAM_HOOK_TRANSCRIPT_ROOTS", json.dumps([str(tmp_path)]))
    install_capture_success(monkeypatch)
    _queue_long_stop(monkeypatch, tmp_path, [FIXED + "."] * 11 + [_block(VALUES)])
    _drain(eng)
    assert [row["summary"] for row in _proposals(eng)] == [FAILURE]


def test_digest_signal_is_used_when_the_checkpoint_records_no_failure(eng, monkeypatch, tmp_path):
    _switch(monkeypatch, "default")
    monkeypatch.setattr(eng, "get_preferences", lambda: {"hook_content_digest_v2": True})
    monkeypatch.setenv("ENGRAM_HOOK_TASK_CHECKPOINT_V1", "1")
    monkeypatch.setenv("ENGRAM_HOOK_TRANSCRIPT_ROOTS", json.dumps([str(tmp_path)]))
    install_capture_success(monkeypatch)
    _queue_long_stop(monkeypatch, tmp_path, [FIXED + "."] * 11 + [_block(NO_FAILURE)])
    _drain(eng)
    assert [row["summary"] for row in _proposals(eng)] == [FIXED]
