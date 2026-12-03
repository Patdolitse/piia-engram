"""The places that show Engram agree with each other.

The hooks write the local activity record; the Claude Code status line,
``engram activity``, the Dock activity data and the review-window title read
it. These tests produce the record with the hooks themselves and check that
every reader reports the same numbers, in the same language, under the same
name.

Every store lives under ``tmp_path``; nothing here touches a real store, a
real client configuration or the network, and no window is opened.
"""

from __future__ import annotations

import io
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from piia_engram import activity, activity_report, i18n, presence, review_ui, statusline
from piia_engram.core import Engram
from piia_engram.hooks import _presence, auto_inject_resume_brief, prompt_recall

PORT_TITLE = "Dev server must listen on port 4317 because the proxy owns 3000"
PORT_PROMPT = "Which port should the dev server listen on behind the proxy?"

#: Variables of the developer's machine that would change what is shown.
_ENV = ("ENGRAM_PRESENCE", "ENGRAM_ACTIVITY_LOG", "ENGRAM_CODEX_HOOKS", "ENGRAM_CURSOR_HOOKS",
        "ENGRAM_PROMPT_HOOK", "CLAUDE_INVOKED_BY", "ENGRAM_CURSOR_INJECT_ACTIVE", "ENGRAM_SECRET",
        "ENGRAM_APPROVAL", "ENGRAM_GOVERNANCE", "ENGRAM_CLIENT_TYPE", "ENGRAM_RECONCILE",
        "NO_COLOR", "ENGRAM_DIR")


@pytest.fixture
def store(tmp_path, monkeypatch) -> Path:
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(i18n, "_runtime_lang", None)
    root = tmp_path / "store"
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    # A loaded test machine gets the largest budgets.
    monkeypatch.setenv("ENGRAM_RESUME_HOOK_BUDGET_S", "14")
    monkeypatch.setenv(prompt_recall.BUDGET_ENV, "60")
    Engram(root=root)
    return root


@pytest.fixture
def project(tmp_path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


@pytest.fixture
def run(monkeypatch, capsys):
    """Run a hook entry in this process; returns its stdout."""
    def call(module, payload) -> str:
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        monkeypatch.setattr(sys, "argv", ["hook"])
        capsys.readouterr()
        assert module.main() in (0, None)
        return capsys.readouterr().out

    return call


def _status_line(session: str) -> str:
    out = io.BytesIO()
    stdin = io.BytesIO(json.dumps({"session_id": session}).encode("utf-8"))
    assert statusline.main([], stdin=stdin, stdout=out) == 0
    return re.sub("\x1b\\[[0-9;]*m", "", out.getvalue().decode("utf-8")).rstrip("\n")


def _midday(root: Path) -> datetime:
    """A "now" just after the last event, in a timezone where the events are around noon.

    The review window counts "today" by local date; this keeps the events of
    one test inside one local day whatever the real time is.
    """
    stamps = [datetime.fromisoformat(event["ts"].replace("Z", "+00:00"))
              for event in activity.read_events(data_dir=root)]
    zone = timezone(timedelta(hours=12 - min(stamps).hour))
    return (max(stamps) + timedelta(seconds=1)).astimezone(zone)


def _report(root: Path, now: datetime) -> dict:
    return activity_report.build_activity_report(Engram(root=root, read_only=True), now=now)


# ---------------------------------------------------------------------------
# counts
# ---------------------------------------------------------------------------


def test_what_the_hooks_record_reads_the_same_everywhere(store, project, run):
    eng = Engram(root=store)
    eng.update_profile({"language": "English"})
    lesson = eng.add_lesson({"summary": PORT_TITLE, "detail": "body", "domain": "testing",
                             "tier": "staging"}, project_folder=str(project))
    assert eng.promote_knowledge(lesson["id"])["status"] == "promoted"
    eng.add_lesson({"summary": "A proposal that still waits for review", "detail": "body",
                    "domain": "testing", "tier": "staging"}, project_folder=str(project))

    # Session one gets the brief and one hint; session two gets one hint and no brief.
    assert run(auto_inject_resume_brief, {"session_id": "one", "cwd": str(project),
                                          "hook_event_name": "SessionStart", "source": "startup"})
    for session in ("one", "two"):
        assert run(prompt_recall, {"session_id": session, "cwd": str(project),
                                   "hook_event_name": "UserPromptSubmit", "prompt": PORT_PROMPT})
    assert run(prompt_recall, {"session_id": "one", "cwd": str(project),
                               "hook_event_name": "UserPromptSubmit", "prompt": PORT_PROMPT}) == ""

    events = activity.read_events(data_dir=store)
    assert [event["event"] for event in events] == ["brief", "prompt_hint", "prompt_hint"]
    hints = [event for event in events if event["event"] == activity.EVENT_PROMPT_HINT]
    assert all(event["counts"] == {"entries": 1} and event["items"] == [lesson["id"]]
               for event in hints)

    # Status line: the brief and the hints of that session, apart from each other.
    assert _status_line("one") == "◆ Engram · brief loaded · 1 hint · 1 to review"
    assert _status_line("two") == "◆ Engram · 1 hint · 1 to review"
    assert _status_line("three") == "◆ Engram · 1 to review"
    per_session = sum(activity.session_summary(session, data_dir=store)["prompt_hints"]
                      for session in ("one", "two", "three"))

    # engram activity / Dock data: the same hints, each counted once.
    now = _midday(store)
    report = _report(store, now)
    summary = report["summary"]
    assert summary["prompt_hints"] == per_session == len(hints) == 2
    assert (summary["briefs"], summary["brief_sessions"], summary["hinted_items"]) == (1, 1, 1)
    assert [row["count"] for row in report["events"] if row["event"] == "prompt_hint"] == [1, 1]
    assert report["pending"] == statusline.pending_count(store) == 1
    assert activity_report.weekly_activity(store, now=now)["prompt_hints"] == 2
    text = activity_report.render_activity_text(report, lang="en", tz=now.tzinfo)
    assert "prompt hints: 2 (1 different entry)" in text

    # Review window title: today's hints and the same pending count.
    assert activity_report.hints_today(store, now=now) == 2
    assert review_ui.presence_title(store, report["pending"], now=now) == (
        "Engram · 2 hints today · 1 to review")


def test_a_hint_that_names_three_entries_is_one_hint_of_three(store):
    """``{"entries": N}`` is the one count of a prompt hint: N entries, never N plus the ids."""
    ids = ["l-1", "l-2", "l-3"]
    for _ in range(2):
        _presence.record(_presence.EVENT_PROMPT_HINT, client=_presence.CLIENT_CLAUDE_CODE,
                         session_id="one", project="project", counts={"entries": len(ids)},
                         items=ids, wait=30)

    now = _midday(store)
    report = _report(store, now)
    assert [row["count"] for row in report["events"]] == [3, 3]
    assert (report["summary"]["prompt_hints"], report["summary"]["hinted_items"]) == (2, 3)
    assert activity_report.hints_today(store, now=now) == 2
    assert _status_line("one") == "◆ Engram · 提示 2 次"
    assert review_ui.presence_title(store, 0, now=now) == "Engram · 今天提示 2 次 · 待审 0"


def test_a_brief_is_not_a_hint_anywhere(store):
    _presence.record(_presence.EVENT_BRIEF, client=_presence.CLIENT_CODEX, session_id="one",
                     counts={"lessons": 2, "decisions": 1, "open_items": 0},
                     items=["l-1", "l-2", "d-1"], wait=30)

    now = _midday(store)
    report = _report(store, now)
    assert (report["summary"]["briefs"], report["summary"]["prompt_hints"]) == (1, 0)
    assert activity_report.hints_today(store, now=now) == 0
    assert _status_line("one") == "◆ Engram · 简报已载入"
    assert review_ui.presence_title(store, 0, now=now) == "Engram · 今天提示 0 次 · 待审 0"


# ---------------------------------------------------------------------------
# language and name
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value, expected", [
    (None, "zh"), ("", "zh"), ("中文", "zh"), ("zh-CN", "zh"), ("English", "en"),
    ("en-US", "en"), ("日本语", "zh"),
], ids=["not-set", "empty", "chinese", "zh-cn", "english", "en-us", "another-language"])
def test_one_language_for_every_view(store, value, expected):
    if value is not None:
        Engram(root=store).update_profile({"language": value})
    reader = Engram(root=store, read_only=True)

    assert presence.language(store) == expected
    assert presence.language() == expected               # from ENGRAM_DIR
    assert _presence.language() == expected              # hook line
    assert statusline._lang(store) == expected           # status line
    assert activity_report.store_language(reader) == expected   # Dock page, review window
    assert i18n.get_lang() == expected                   # engram activity


def test_language_of_a_store_that_cannot_be_read(store):
    profile = store / "identity" / "profile.json"
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text("{ not json", encoding="utf-8")
    assert presence.language(store) == _presence.language() == statusline._lang(store) == "zh"
    assert presence.language(store / "missing") == "zh"


def test_one_name_and_one_switch(monkeypatch):
    assert presence.BRAND == statusline.BRAND == "◆ Engram"
    assert presence.SEPARATOR == statusline.SEPARATOR == " · "
    assert _presence.PREFIX == presence.BRAND + presence.SEPARATOR
    assert _presence.SWITCH_ENV == presence.ENV_SWITCH == "ENGRAM_PRESENCE"

    for value, shown in (("off", False), (" OFF ", False), ("0", False), ("false", False),
                         ("No", False), ("", True), ("on", True), ("1", True)):
        monkeypatch.setenv("ENGRAM_PRESENCE", value)
        assert presence.enabled() is _presence.enabled() is statusline.presence_enabled() is shown
    monkeypatch.delenv("ENGRAM_PRESENCE")
    assert presence.enabled() and _presence.enabled() and statusline.presence_enabled()


def test_the_shared_module_needs_the_standard_library_only():
    """The status line loads it without the rest of the package."""
    source = Path(presence.__file__).read_text(encoding="utf-8")
    imported = set(re.findall(r"^\s*(?:from|import)\s+([\w.]+)", source, flags=re.M))
    assert imported <= {"__future__", "os", "json", "pathlib"}
