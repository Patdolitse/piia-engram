"""Local activity summary: `engram activity`, the `engram weekly` line and the
review-window title. Everything here reads the activity record through the
public functions of ``piia_engram.activity`` and never writes to the store.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from piia_engram import activity
from piia_engram.core import Engram

UTC = timezone.utc
NOW = datetime(2026, 12, 3, 15, 0, 0, tzinfo=UTC)
PLUS8 = timezone(timedelta(hours=8))


def _snap(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


@pytest.fixture()
def eng(tmp_path: Path, monkeypatch) -> Engram:
    root = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    monkeypatch.delenv("ENGRAM_ACTIVITY_LOG", raising=False)
    monkeypatch.delenv("ENGRAM_APPROVAL", raising=False)
    monkeypatch.setenv("ENGRAM_HEARTBEAT_INTERVAL", "0")
    return Engram(root=root)


def _lesson_id(eng: Engram, summary: str) -> str:
    row = eng.add_lesson({"summary": summary})
    return row["id"]


def _record(eng: Engram, event: str, **kwargs) -> None:
    assert activity.record(event, data_dir=eng.root, **kwargs)


def _seed(eng: Engram, *, now: datetime = NOW) -> dict:
    """Two clients, two projects, one known and one unknown entry id."""
    known = _lesson_id(eng, "Export uses semicolons")
    _record(eng, "brief", client="claude_code", session_id="s1", project="alpha",
            counts={"lessons": 3, "decisions": 2}, now=now - timedelta(hours=5))
    _record(eng, "prompt_hint", client="claude_code", session_id="s1", project="alpha",
            counts={"items": 2}, items=[known, "gone-entry-id"], now=now - timedelta(hours=4))
    _record(eng, "prompt_hint", client="codex", session_id="s2", project="beta",
            counts={"items": 1}, items=[known], now=now - timedelta(hours=3))
    _record(eng, "tool_read", client="mcp", session_id="", project="",
            counts={"search_knowledge": 2}, now=now - timedelta(hours=2))
    _record(eng, "brief", client="codex", session_id="s2", project="beta",
            counts={"lessons": 1}, now=now - timedelta(days=9))
    return {"known": known}


# --- report -----------------------------------------------------------------------------


def test_report_summary_and_events_newest_first(eng):
    from piia_engram.activity_report import build_activity_report

    ids = _seed(eng)
    report = build_activity_report(Engram(root=eng.root, read_only=True), days=7, now=NOW)
    summary = report["summary"]
    assert (summary["brief_sessions"], summary["prompt_hints"],
            summary["hinted_items"], summary["tool_reads"]) == (1, 2, 2, 2)
    assert set(summary["by_client"]) == {"claude_code", "codex", "mcp"}
    assert set(summary["by_project"]) == {"alpha", "beta", ""}
    events = report["events"]
    assert [e["event"] for e in events] == ["tool_read", "prompt_hint", "prompt_hint", "brief"]
    assert events[0]["count"] == 2 and events[3]["count"] == 5
    first_hint = events[2]
    assert first_hint["count"] == 2
    assert first_hint["items"] == [
        {"id": ids["known"], "title": "Export uses semicolons", "kind": "lesson"},
        {"id": "gone-entry-id", "title": "", "kind": ""},
    ]
    assert all("session" not in e for e in events)
    assert report["events_total"] == 4


def test_report_window_and_limit(eng):
    from piia_engram.activity_report import build_activity_report

    _seed(eng)
    ro = Engram(root=eng.root, read_only=True)
    month = build_activity_report(ro, days=30, now=NOW)
    assert month["events_total"] == 5
    assert month["summary"]["brief_sessions"] == 2
    limited = build_activity_report(ro, days=30, limit=2, now=NOW)
    assert [e["event"] for e in limited["events"]] == ["tool_read", "prompt_hint"]
    assert limited["events_total"] == 5


def test_report_is_empty_without_records_and_never_writes(eng):
    from piia_engram.activity_report import build_activity_report

    _lesson_id(eng, "Only an entry, no activity")
    before = _snap(eng.root)
    report = build_activity_report(Engram(root=eng.root, read_only=True), now=NOW)
    assert report["events"] == [] and report["events_total"] == 0
    assert report["summary"]["prompt_hints"] == 0
    assert report["pending"] == 0
    assert _snap(eng.root) == before


def test_report_counts_pending_proposals(eng, monkeypatch):
    from piia_engram.activity_report import build_activity_report

    monkeypatch.setenv("ENGRAM_APPROVAL", "strict")
    strict = Engram(root=eng.root)
    strict.add_lesson({"summary": "Waiting for the owner", "domain": "type:lesson"})
    strict.add_decision({"question": "Pick?", "choice": "A", "domain": "type:decision"})
    assert build_activity_report(Engram(root=eng.root, read_only=True), now=NOW)["pending"] == 2


def test_report_titles_are_single_line(eng):
    from piia_engram.activity_report import build_activity_report

    lid = _lesson_id(eng, "line one\nline two\x07 end")
    _record(eng, "prompt_hint", client="cursor", counts={"items": 1}, items=[lid], now=NOW)
    report = build_activity_report(Engram(root=eng.root, read_only=True), now=NOW)
    assert report["events"][0]["items"][0]["title"] == "line one line two end"


# --- text rendering ---------------------------------------------------------------------


def test_text_has_summary_then_recent_events_in_local_time(eng):
    from piia_engram.activity_report import build_activity_report, render_activity_text

    ids = _seed(eng)
    report = build_activity_report(Engram(root=eng.root, read_only=True), now=NOW)
    text = render_activity_text(report, lang="en", tz=PLUS8)
    lines = text.splitlines()
    assert lines[0] == "Engram activity · past 7 days"
    assert ("Sessions with a brief: 1 · prompt hints: 2 (2 different entries) · "
            "reads by the AI: 2") in lines
    assert any(l.startswith("By client: ") and "claude_code" in l and "codex" in l for l in lines)
    assert any(l.startswith("By project: ") and "alpha" in l and "(no project)" in l for l in lines)
    # 11:00 and 12:00 UTC are 19:00 and 20:00 at UTC+8; the newest event comes first.
    hint_rows = [l for l in lines if "prompt hint" in l and l.startswith("12-03")]
    assert hint_rows[0].startswith("12-03 20:00") and "codex" in hint_rows[0]
    assert hint_rows[1].startswith("12-03 19:00")
    assert "Export uses semicolons" in hint_rows[1]
    assert "gone-entry-id" in hint_rows[1]          # unknown id is shown as the id
    assert ids["known"] not in hint_rows[1]         # known id is shown as its title
    assert lines.index(hint_rows[0]) > lines.index("Recent events:")


def test_text_in_chinese(eng):
    from piia_engram.activity_report import build_activity_report, render_activity_text

    _seed(eng)
    text = render_activity_text(
        build_activity_report(Engram(root=eng.root, read_only=True), now=NOW), lang="zh", tz=PLUS8)
    assert text.splitlines()[0] == "Engram 活动 · 过去 7 天"
    assert "有简报的会话 1 个 · 提问提示 2 次（涉及 2 个不同条目）· AI 主动读取 2 次" in text
    assert "最近的事件：" in text


def test_chinese_events_count_reads_in_calls_and_hints_in_entries(eng):
    from piia_engram.activity_report import build_activity_report, render_activity_text

    _seed(eng)
    text = render_activity_text(
        build_activity_report(Engram(root=eng.root, read_only=True), now=NOW), lang="zh", tz=PLUS8)
    read_lines = [line for line in text.splitlines() if "AI 读取" in line]
    hint_lines = [line for line in text.splitlines() if "  提问提示  " in line]
    assert read_lines and all("2 次" in line and " 条" not in line for line in read_lines)
    assert hint_lines and all(" 条" in line for line in hint_lines)


def test_text_without_records_says_so(eng):
    from piia_engram.activity_report import build_activity_report, render_activity_text

    report = build_activity_report(Engram(root=eng.root, read_only=True), now=NOW)
    assert "No activity recorded in the past 7 days." in render_activity_text(report, lang="en", tz=UTC)
    assert "过去 7 天没有活动记录。" in render_activity_text(report, lang="zh", tz=UTC)


def test_text_makes_no_claim_about_effect(eng):
    from piia_engram.activity_report import build_activity_report, render_activity_text

    _seed(eng)
    report = build_activity_report(Engram(root=eng.root, read_only=True), now=NOW)
    for lang in ("en", "zh"):
        text = render_activity_text(report, lang=lang, tz=UTC).lower()
        for word in ("avoid", "saved", "prevented", "避免", "节省", "帮你"):
            assert word not in text


# --- CLI --------------------------------------------------------------------------------


def test_cli_text_and_json(eng, capsys):
    from piia_engram.cli_commands import _run_activity

    lid = _lesson_id(eng, "Pin the toolchain")
    _record(eng, "prompt_hint", client="claude_code", session_id="s9",
            project="alpha", counts={"items": 2}, items=[lid, "missing-id"])
    _record(eng, "brief", client="codex", session_id="s2", counts={"lessons": 1},
            now=datetime.now(UTC) - timedelta(days=10))
    before = _snap(eng.root)

    assert _run_activity([]) == 0
    out = capsys.readouterr().out
    assert "Pin the toolchain" in out and "missing-id" in out and "claude_code" in out

    assert _run_activity(["--json"]) == 0
    week = json.loads(capsys.readouterr().out)
    assert week["days"] == 7 and week["events_total"] == 1
    assert week["summary"]["prompt_hints"] == 1 and week["summary"]["brief_sessions"] == 0
    assert week["events"][0]["items"][0] == {"id": lid, "title": "Pin the toolchain", "kind": "lesson"}

    assert _run_activity(["--days", "30", "--json"]) == 0
    month = json.loads(capsys.readouterr().out)
    assert month["days"] == 30 and month["events_total"] == 2
    assert month["summary"]["brief_sessions"] == 1
    assert _snap(eng.root) == before


def test_cli_without_any_record(eng, capsys):
    from piia_engram.cli_commands import _run_activity

    before = _snap(eng.root)
    assert _run_activity(["--json"]) == 0
    empty = json.loads(capsys.readouterr().out)
    assert empty["events"] == [] and empty["summary"]["events"] == 0
    assert _run_activity([]) == 0
    assert capsys.readouterr().out.strip()
    assert _snap(eng.root) == before
    assert not activity.activity_dir(eng.root).exists()


def test_cli_rejects_bad_days(eng, capsys):
    from piia_engram.cli_commands import _run_activity

    assert _run_activity(["--days", "soon"]) == 2
    assert _run_activity(["--days"]) == 2
    assert _run_activity(["--days", "0"]) == 2


def test_cli_is_dispatched_quietly(eng, monkeypatch, capsys):
    import piia_engram.setup_wizard as W

    assert "activity" in W._QUIET_COMMANDS
    monkeypatch.setattr(sys, "argv", ["engram", "activity", "--json"])
    with pytest.raises(SystemExit) as stop:
        W.main()
    assert stop.value.code == 0
    assert json.loads(capsys.readouterr().out)["days"] == 7


# --- weekly -----------------------------------------------------------------------------


def test_weekly_shows_one_activity_line(eng, capsys):
    from piia_engram.cli_commands import _run_weekly

    lid = _lesson_id(eng, "Weekly entry")
    _record(eng, "brief", client="claude_code", session_id="w1", counts={"lessons": 1})
    _record(eng, "prompt_hint", client="claude_code", session_id="w1",
            counts={"items": 1}, items=[lid])
    _record(eng, "tool_read", client="mcp", counts={"search_knowledge": 3})
    before = _snap(eng.root)

    assert _run_weekly([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("[Engram] Week of")
    assert lines[1] == ("Activity: briefs in 1 session · 1 prompt hint (1 entry) · "
                        "3 reads by the AI — run 'engram activity'")

    assert _run_weekly(["--json"]) == 0
    recap = json.loads(capsys.readouterr().out)
    assert recap["activity"] == {"brief_sessions": 1, "prompt_hints": 1,
                                 "hinted_items": 1, "tool_reads": 3}
    assert _snap(eng.root) == before


def test_weekly_without_activity_keeps_its_old_shape(eng, capsys):
    from piia_engram.cli_commands import _run_weekly

    _lesson_id(eng, "No activity this week")
    assert _run_weekly([]) == 0
    assert "Activity:" not in capsys.readouterr().out


def test_session_start_weekly_hint_is_unchanged(eng, tmp_path):
    from piia_engram.hooks._weekly_hint import maybe_append_weekly_hint

    lid = _lesson_id(eng, "Hint entry")
    _record(eng, "prompt_hint", client="claude_code", counts={"items": 1}, items=[lid])
    out = maybe_append_weekly_hint("BRIEF", project_folder=str(tmp_path), engram=eng,
                                   state_path=tmp_path / "weekly_state.json")
    assert out == "BRIEF\n\n[Engram Weekly] +1 this week, 0 need review — run 'engram weekly'"


# --- review-window title ----------------------------------------------------------------


def test_hints_today_uses_the_local_date(eng):
    from piia_engram.activity_report import hints_today

    # 16:30 UTC on Dec 2 is already Dec 3 at UTC+8; 15:30 UTC is still Dec 2 there.
    for stamp, client in ((datetime(2026, 12, 2, 15, 30, tzinfo=UTC), "codex"),
                          (datetime(2026, 12, 2, 16, 30, tzinfo=UTC), "codex"),
                          (datetime(2026, 12, 3, 1, 0, tzinfo=UTC), "claude_code")):
        _record(eng, "prompt_hint", client=client, counts={"items": 1}, now=stamp)
    _record(eng, "brief", client="codex", now=datetime(2026, 12, 3, 2, 0, tzinfo=UTC))
    assert hints_today(eng.root, now=datetime(2026, 12, 3, 12, 0, tzinfo=PLUS8)) == 2
    assert hints_today(eng.root, now=datetime(2026, 12, 3, 4, 0, tzinfo=UTC)) == 1


def test_window_title_text():
    from piia_engram.review_ui import window_title

    assert window_title(3, 5, "zh") == "Engram · 今天提示 3 次 · 待审 5"
    assert window_title(3, 5, "en") == "Engram · 3 hints today · 5 to review"
    assert window_title(1, 0, "en") == "Engram · 1 hint today · 0 to review"


def test_presence_title_reads_the_store(eng):
    from piia_engram.review_ui import presence_title

    _record(eng, "prompt_hint", client="codex", counts={"items": 1},
            now=datetime(2026, 12, 3, 1, 0, tzinfo=UTC))
    before = _snap(eng.root)
    now = datetime(2026, 12, 3, 12, 0, tzinfo=PLUS8)
    assert presence_title(eng.root, 4, now=now, lang="zh") == "Engram · 今天提示 1 次 · 待审 4"
    assert presence_title(eng.root, 4, now=now, lang="en") == "Engram · 1 hint today · 4 to review"
    assert _snap(eng.root) == before


def test_presence_title_follows_the_stored_language(eng):
    from piia_engram.review_ui import presence_title

    now = datetime(2026, 12, 3, 12, 0, tzinfo=PLUS8)
    assert presence_title(eng.root, 0, now=now) == "Engram · 今天提示 0 次 · 待审 0"
    eng.update_profile({"language": "English"}, source_tool="test")
    assert presence_title(eng.root, 0, now=now) == "Engram · 0 hints today · 0 to review"


def test_presence_title_gives_up_quietly(eng, monkeypatch):
    from piia_engram import activity_report, review_ui

    def boom(*_a, **_k):
        raise OSError("unreadable")

    monkeypatch.setattr(activity_report, "hints_today", boom)
    assert review_ui.presence_title(eng.root, 2, lang="en") is None
    assert review_ui.title_for(eng.root, 2, lang="en") == "Engram — 2 条待审 / pending"


def test_hints_today_reports_failure_instead_of_zero(eng, monkeypatch):
    from piia_engram import activity_report

    def boom(**_k):
        raise OSError("unreadable")

    monkeypatch.setattr(activity, "read_events", boom)
    with pytest.raises(OSError):
        activity_report.hints_today(eng.root, now=NOW)


def test_window_shows_the_presence_title(eng):
    tkinter = pytest.importorskip("tkinter")
    from piia_engram import review_ui

    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        pytest.skip("native display unavailable")
    root.withdraw()
    try:
        _record(eng, "prompt_hint", client="codex", counts={"items": 1})
        review_ui.ReviewWindow(root, review_ui.ReviewController(eng.root), notify=False)
        expected = review_ui.title_for(eng.root, 0)
        assert root.title() == expected
        assert expected.startswith("Engram · ")
    finally:
        root.destroy()
