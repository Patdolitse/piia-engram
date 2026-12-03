"""Calls of the MCP tools that return memory content are written to the local activity record.

One ``tool_read`` event per call: the tool's name and the client, never the
query or anything returned. Writes, review tools and tools that return no
memory content are not recorded. The record can never change a tool's answer
and never writes to stdout (the MCP transport).

Every store lives under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from piia_engram import activity, mcp_server
from piia_engram.core import Engram

#: The tools recorded as reads: the ones whose answer carries stored memory.
READ_TOOLS = {
    "explore_knowledge", "get_daily_log", "get_decisions", "get_identity_facets",
    "get_knowledge_history", "get_knowledge_inheritance", "get_knowledge_overview", "get_lessons",
    "get_playbooks", "get_project_context", "get_recall", "get_recent_context",
    "get_relevant_knowledge", "get_resume_brief", "get_stale_knowledge", "get_user_context",
    "search_knowledge",
}
SECRET_QUERY = "zebra-crossing-unique-query"


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Engram:
    """The server's store replaced by a fresh one under tmp_path (as test_mcp_tools does)."""
    old_session = mcp_server._session
    old_session._stop_event.set()
    if old_session._heartbeat_thread is not None:
        old_session._heartbeat_thread.join(timeout=2.0)
    for name in ("ENGRAM_ACTIVITY_LOG", "ENGRAM_GOVERNANCE", "ENGRAM_CLIENT_TYPE", "ENGRAM_APPROVAL",
                 "ENGRAM_SECRET", "ENGRAM_TOOLS"):
        monkeypatch.delenv(name, raising=False)
    # The record must follow the server's store, not the environment's.
    monkeypatch.setenv("ENGRAM_DIR", str(tmp_path / "not-the-store"))
    engram = Engram(root=tmp_path / "store")
    monkeypatch.setattr(mcp_server, "_engram", engram)
    monkeypatch.setenv("ENGRAM_HEARTBEAT_INTERVAL", "0")
    monkeypatch.setattr(mcp_server, "_session", mcp_server._SessionTracker())
    (engram.root / ".bootstrap_done").write_text("1", encoding="utf-8")
    engram.add_lesson({"summary": "Exports use a semicolon as separator", "detail": "Kept.",
                       "domain": "testing"})
    return engram


def _run(coro):
    return asyncio.run(coro)


def _events(engram: Engram) -> list[dict]:
    return activity.read_events(data_dir=engram.root)


def test_the_recorded_tools_are_the_documented_read_tools():
    assert set(mcp_server.ACTIVITY_READ_TOOLS) == READ_TOOLS
    for name in mcp_server.ACTIVITY_READ_TOOLS:
        assert mcp_server.TOOL_GOVERNANCE_CLASS[name] == "read"


def test_each_read_call_is_one_event_with_the_tool_name_only(store, capsys):
    capsys.readouterr()
    _run(mcp_server.search_knowledge(query=SECRET_QUERY))
    _run(mcp_server.search_knowledge(query="semicolon separator"))
    _run(mcp_server.get_relevant_knowledge(project_folder=""))
    _run(mcp_server.get_resume_brief())
    _run(mcp_server.get_recent_context())
    _run(mcp_server.get_lessons())
    captured = capsys.readouterr()

    events = _events(store)
    assert [event["counts"] for event in events] == [
        {"search_knowledge": 1}, {"search_knowledge": 1}, {"get_relevant_knowledge": 1},
        {"get_resume_brief": 1}, {"get_recent_context": 1}, {"get_lessons": 1}]
    for event in events:
        assert (event["event"], event["client"], event["session"], event["items"]) == \
            ("tool_read", "mcp", "", [])
    assert captured.out == ""  # nothing on the MCP transport
    recorded = "".join(path.read_text(encoding="utf-8")
                       for path in activity.activity_dir(store.root).iterdir())
    assert SECRET_QUERY not in recorded and "semicolon" not in recorded
    assert not (Path(str(store.root)).parent / "not-the-store").exists()


def test_the_project_of_a_call_is_its_folder_name(store, tmp_path):
    project = tmp_path / "alpha-project"
    project.mkdir()

    _run(mcp_server.get_project_context(project_folder=str(project)))
    _run(mcp_server.search_knowledge(query="separator"))

    assert [(event["counts"], event["project"]) for event in _events(store)] == [
        ({"get_project_context": 1}, "alpha-project"), ({"search_knowledge": 1}, "")]


def test_writes_reviews_and_other_tools_are_not_recorded(store):
    _run(mcp_server.add_lesson(summary="Retries need a jitter", detail="Kept for later.",
                               domain="testing"))
    _run(mcp_server.review_staging())
    _run(mcp_server.list_projects())
    _run(mcp_server.get_permission_profile())

    assert _events(store) == []


@pytest.mark.parametrize("name, expected", [("claude-code", "claude_code"), ("codex-mcp-client", "codex"),
                                            ("Cursor", "cursor"), ("some-other-client", "mcp"),
                                            ("", "mcp")])
def test_the_client_is_named_when_it_is_a_known_one(store, monkeypatch, name, expected):
    monkeypatch.setattr(mcp_server, "_current_client_info", lambda: (name, "1.0"))

    _run(mcp_server.get_lessons())

    assert [event["client"] for event in _events(store)] == [expected]


def test_activity_switch_stops_the_record(store, monkeypatch):
    monkeypatch.setenv("ENGRAM_ACTIVITY_LOG", "off")

    _run(mcp_server.search_knowledge(query="separator"))

    assert _events(store) == []
    assert not activity.activity_dir(store.root).exists()


def test_a_failing_record_leaves_the_answer_unchanged(store, monkeypatch, capsys):
    expected = _run(mcp_server.get_identity_facets(facet="profile"))

    def broken(*_args, **_kwargs):
        raise RuntimeError("record unavailable")

    monkeypatch.setattr(activity, "record", broken)
    capsys.readouterr()

    assert _run(mcp_server.get_identity_facets(facet="profile")) == expected
    assert capsys.readouterr().out == ""
    assert len(_events(store)) == 1  # the first call only


def test_an_unwritable_record_leaves_the_answer_unchanged(store):
    expected = _run(mcp_server.get_identity_facets(facet="profile"))
    directory = activity.activity_dir(store.root)
    for day_file in directory.iterdir():
        day_file.unlink()
    directory.rmdir()
    directory.write_text("not a directory", encoding="utf-8")

    assert _run(mcp_server.get_identity_facets(facet="profile")) == expected
    assert directory.read_text(encoding="utf-8") == "not a directory"


def test_a_caller_that_is_not_the_owner_leaves_no_record(store, monkeypatch):
    """Reads by other callers stay free of disk side effects."""
    monkeypatch.setattr(mcp_server._gov_rt, "caller_is_owner", lambda *_args, **_kwargs: False)

    _run(mcp_server.get_lessons())

    assert _events(store) == []
    assert not activity.activity_dir(store.root).exists()


def test_a_read_only_server_leaves_no_record(store, monkeypatch):
    monkeypatch.setattr(mcp_server, "_engram", Engram(root=store.root, read_only=True))

    answer = _run(mcp_server.get_lessons())

    assert "semicolon" in answer
    assert _events(store) == []


def test_a_call_that_raises_is_not_recorded(store):
    async def get_lessons():
        raise RuntimeError("unreadable")

    with pytest.raises(RuntimeError):
        _run(mcp_server._recording_read(get_lessons)())

    assert _events(store) == []


def test_recorded_tools_keep_their_schema(store):
    """The wrapper keeps each tool's parameters as the client sees them."""
    tools = {tool.name: tool for tool in _run(mcp_server.mcp.list_tools())}
    properties = tools["search_knowledge"].inputSchema["properties"]
    assert {"query", "scope", "limit"} <= set(properties)
    assert json.dumps(tools["get_resume_brief"].inputSchema)  # serializable as before
