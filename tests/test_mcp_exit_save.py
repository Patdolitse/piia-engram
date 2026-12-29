"""Exit checkpoints must survive transport shutdown without reopening the write gate."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def _read_twice(proc, project):
    def rpc(method, params, seq=None):
        obj = dict(jsonrpc="2.0", method=method, params=params)
        if seq is not None:
            obj["id"] = seq
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()
        if seq is None:
            return
        for line in proc.stdout:
            response = json.loads(line)
            if response.get("id") == seq:
                assert "result" in response and not response["result"].get("isError")
                return
        pytest.fail("MCP exited before sending a response")

    rpc("initialize", dict(protocolVersion="2024-11-05", capabilities={},
                           clientInfo=dict(name="codex", version="test")), 1)
    rpc("notifications/initialized", {})
    rpc("tools/call", dict(name="get_resume_brief", arguments=dict(project_folder=str(project))), 2)
    rpc("tools/call", dict(name="search_knowledge", arguments=dict(
        project_folder=str(project), query="fixture-query-must-not-be-persisted")), 3)
    proc.stdin.close()


def test_real_stdio_eof_persists_one_scoped_activity_log(tmp_path):
    from piia_engram import Engram

    root = tmp_path / "store"
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n', encoding="utf8")
    env = dict(os.environ, ENGRAM_DIR=str(root), ENGRAM_APPROVAL="strict", ENGRAM_EPHEMERAL="1",
               ENGRAM_NO_UPDATE_CHECK="1", ENGRAM_HEARTBEAT_INTERVAL="0", DO_NOT_TRACK="1", PYTHONUTF8="1")
    with (tmp_path / "stderr").open("w", encoding="utf8") as log:
        with subprocess.Popen([sys.executable, "-m", "piia_engram.mcp_server"], env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                              encoding="utf8", cwd=project) as proc, ThreadPoolExecutor(1) as executor:
            try:
                executor.submit(_read_twice, proc, project).result(timeout=40)
                assert proc.wait(timeout=15) == 0
            finally:
                if proc.poll() is None:
                    proc.kill()
    err = (tmp_path / "stderr").read_text(encoding="utf8", errors="replace")
    assert "session auto-save failed" not in err, err
    assert (root / "approval_mode.json").exists()
    assert not list((root / "projects").glob("*.json"))
    files = list((root / "contexts" / "codex").glob("auto-*.md"))
    assert len(files) == 1
    body = files[0].read_text(encoding="utf8")
    assert body.count("[MCP 自动记录]") == 1 and "工具调用次数: 2" in body
    assert "get_resume_brief" in body and "search_knowledge" in body
    assert "fixture-query-must-not-be-persisted" not in body
    reader = Engram(root=root, read_only=True)
    assert reader.get_recent_context(tool="codex", project_folder=str(project))[0]["session_id"] == files[0].stem
    assert reader.get_recent_context(tool="codex", project_folder=str(tmp_path / "other")) == []


@pytest.fixture
def closing(monkeypatch):
    from piia_engram import mcp_server as server

    monkeypatch.setenv("ENGRAM_HEARTBEAT_INTERVAL", "0")
    store = SimpleNamespace(_read_only=False, save_agent_context=Mock(), save_project_snapshot=Mock())
    monkeypatch.setattr(server, "_engram", store)
    monkeypatch.setattr(server, "_shutting_down", True)
    tracker = server._SessionTracker()
    tracker.record("get_resume_brief")
    tracker.record("search_knowledge")
    return server, tracker, store


def test_only_internal_exit_write_allowed(closing):
    from piia_engram.transport_errors import TransportUnavailable

    server, tracker, store = closing
    probe = Mock()

    def write(**kwargs):
        assert server._shutting_down
        assert server._write_provenance.current()["origin"] == "mcp"
        with pytest.raises(TransportUnavailable):
            server._locked_engram_call(probe)

    store.save_agent_context.side_effect = write
    with ThreadPoolExecutor(4) as executor:
        list(executor.map(lambda _: tracker.auto_save(), range(8)))
    assert tracker.saved
    store.save_agent_context.assert_called_once()
    probe.assert_not_called()
    assert server._shutting_down


def test_failure_never_claims_success_or_duplicates_partial_write(closing, caplog):
    _, tracker, store = closing
    store.save_agent_context.side_effect = OSError("private path")
    tracker.auto_save()
    tracker.auto_save()
    assert not tracker.saved
    store.save_agent_context.assert_called_once()
    assert "session auto-save failed" in caplog.text and "private path" not in caplog.text


def test_missing_and_readonly_stores_do_not_write(closing, monkeypatch):
    server, tracker, store = closing
    store._read_only = True
    tracker.auto_save()
    assert not tracker.saved
    monkeypatch.setattr(server, "_engram", None)
    tracker.auto_save()
    assert not tracker.saved
    store.save_agent_context.assert_not_called()


def test_same_second_processes_do_not_share_context_ids(closing, monkeypatch):
    server, _, _ = closing
    now = server._dt.now()
    monkeypatch.setattr(server, "_dt", SimpleNamespace(now=lambda: now, min=server._dt.min))
    assert server._SessionTracker().session_id != server._SessionTracker().session_id


def test_cold_start_does_not_reach_minimum(closing):
    server, _, store = closing
    tracker = server._SessionTracker()
    tracker.record("get_user_context")
    tracker.record("get_identity_card")
    tracker.record("get_resume_brief")
    tracker.auto_save()
    assert not tracker.saved
    store.save_agent_context.assert_not_called()



@pytest.mark.parametrize("lock_name", ["tracker", "store"])
def test_shutdown_waits_have_a_limit(closing, monkeypatch, caplog, lock_name):
    server, tracker, store = closing
    monkeypatch.setattr(tracker, "_FINAL_LOCK_TIMEOUT", 0.03)
    lock = tracker._lock if lock_name == "tracker" else server._write_operation_lock
    with ThreadPoolExecutor(1) as executor:
        with lock:
            executor.submit(tracker.auto_save).result(timeout=2)
    assert not tracker.saved
    assert f"{lock_name} lock timeout" in caplog.text
    store.save_agent_context.assert_not_called()


def test_brief_only_scope_does_not_change_default_query_scope(closing, monkeypatch, tmp_path):
    from piia_engram import Engram

    server, _, _ = closing
    store = Engram(root=tmp_path / "data")
    monkeypatch.setattr(server, "_engram", store)
    tracker = server._SessionTracker()
    for _ in range(2):
        tracker.record("get_resume_brief", resume_project=str(tmp_path / "alpha"))
    assert tracker.project_folder == ""
    tracker.auto_save()
    assert tracker.saved
    assert store.get_recent_context(project_folder=str(tmp_path / "alpha"))
    assert not store.get_recent_context(project_folder=str(tmp_path / "beta"))
    assert not store.get_recent_context()


def test_resume_keeps_handoff_across_multiple_clean_exits(closing, monkeypatch, tmp_path):
    from piia_engram import Engram

    server, _, _ = closing
    store = Engram(root=tmp_path / "store")
    monkeypatch.setattr(server, "_engram", store)
    project = str(tmp_path / "work")
    path = store.root / "contexts" / "cursor" / "handoff.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# Session: cursor @ 2026-01-01 12:00\n## Project: {project}\n\n"
                    "### 12:00\nCONTINUITY_FIXTURE_47\n", encoding="utf8")
    os.utime(path, (1000000000, 1000000000))
    for _ in range(3):
        tracker = server._SessionTracker()
        tracker.detect_project(project)
        tracker.detect_client_info("codex", "test")
        tracker.record("get_resume_brief")
        tracker.record("search_knowledge")
        tracker.auto_save()
        assert tracker.saved
    latest = store.get_recent_context(project_folder=project, limit=2)
    assert len(latest) == 2 and all("[MCP 自动记录]" in row["content"] for row in latest)
    assert "CONTINUITY_FIXTURE_47" in store.get_resume_brief(project_folder=project)["markdown"]
    assert "CONTINUITY_FIXTURE_47" not in store.get_resume_brief(
        project_folder=str(tmp_path / "elsewhere"))["markdown"]


def test_brief_only_heartbeat_and_final_share_scope(closing, monkeypatch, tmp_path):
    from piia_engram import Engram

    server, _, _ = closing
    store = Engram(root=tmp_path / "store")
    monkeypatch.setattr(server, "_engram", store)
    monkeypatch.setattr(server, "_shutting_down", False)
    tracker = server._SessionTracker()
    tracker.detect_client_info("codex", "example\nunsafe")
    folder = str(tmp_path / "project")
    for _ in range(2):
        tracker.record("get_resume_brief", resume_project=folder)
    assert tracker._heartbeat_tick()
    monkeypatch.setattr(server, "_shutting_down", True)
    tracker.auto_save()
    rows = store.get_recent_context(project_folder=folder, limit=5)
    assert {row["session_id"] for row in rows} == {tracker.session_id, tracker.session_id + "-cp1"}
    assert all("example\nunsafe" not in row["content"] for row in rows)
    assert not store.get_recent_context()


@pytest.mark.parametrize("platform,client,interval,expected", [
    ("win32", "codex", 300, 1),
    ("win32", "codex", 0, 0),
    ("win32", "cursor", 300, 0),
    ("linux", "codex", 300, 0),
])
def test_short_session_checkpoint_only_when_needed(closing, monkeypatch, platform, client, interval, expected):
    server, _, store = closing
    monkeypatch.setattr(server, "_shutting_down", False)
    tracker = server._SessionTracker()
    tracker._heartbeat_interval = interval  # test synchronously without a timer
    tracker.detect_client_info(client, "test")
    monkeypatch.setattr(server, "sys", SimpleNamespace(platform=platform))
    tracker.record("get_user_context")
    tracker.record("get_resume_brief", resume_project="work")
    store.save_agent_context.assert_not_called()
    tracker.record("search_knowledge")
    assert store.save_agent_context.call_count == expected
    # The checkpoint already exists if the host never calls cleanup.
    if expected:
        interim = store.save_agent_context.call_args.kwargs
        assert interim["session_id"].endswith("-cp1")
        assert interim["project_folder"] == "work"
    tracker.record("get_recent_context")
    monkeypatch.setattr(server, "_shutting_down", True)
    tracker.auto_save()
    tracker.auto_save()
    assert store.save_agent_context.call_count == expected + 1
    final = store.save_agent_context.call_args.kwargs
    assert final["session_id"] == tracker.session_id
    assert final["actions"][-1]["tool_called"] == "get_recent_context"


def test_killed_host_fallback_visible_only_until_its_own_final(closing, monkeypatch, tmp_path):
    from piia_engram import Engram

    server, _, _ = closing
    store = Engram(root=tmp_path / "store")
    monkeypatch.setattr(server, "_engram", store)
    monkeypatch.setattr(server, "_shutting_down", False)
    folder = str(tmp_path / "work")
    trackers = []
    for _ in range(2):
        t = server._SessionTracker()
        t.detect_client_info("codex", "test")
        t.detect_project(folder)
        t.record("get_resume_brief")
        t.record("search_knowledge")
        with t._lock:
            t._interim_save_locked(reason="early")
        trackers.append(t)
    clean, killed = trackers

    def visible():
        return {s["session_id"] for s in store.get_recent_context(project_folder=folder, limit=8)}

    assert visible() == {clean.session_id + "-cp1", killed.session_id + "-cp1"}
    monkeypatch.setattr(server, "_shutting_down", True)
    clean.auto_save()
    assert visible() == {clean.session_id, killed.session_id + "-cp1"}
    assert len(list((store.root / "contexts" / "codex").glob("*.md"))) == 3
