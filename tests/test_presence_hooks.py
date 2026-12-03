"""The Engram line shown to the user when a hook adds context, and the local activity record.

When a session-start or per-prompt hook really adds context, Claude Code and
Codex get one extra field, ``systemMessage``: a single neutral line for the
user that starts with ``◆ Engram · ``. It is never part of the context the
model receives. Each delivery is also written to the local activity record
(``piia_engram.activity``): counts and entry ids only. Cursor has no field
that is shown to the user only, so its hook records and adds no line.

Every store lives under ``tmp_path``; nothing here touches a real store, a
real client configuration or the network.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from piia_engram import activity
from piia_engram.core import Engram
from piia_engram.hooks import (_presence, auto_inject_resume_brief, codex_prompt_recall,
                               codex_session_start, cursor_inject_resume_brief, prompt_recall)

PREFIX = "\u25c6 Engram \u00b7 "
PORT_TITLE = "Dev server must listen on port 4317 because the proxy owns 3000"
PORT_PROMPT = "Which port should the dev server listen on behind the proxy?"
UNRELATED_PROMPT = "paginate() in utils.py returns one item too many per page."
BRIEF_EN = PREFIX + "resume brief loaded: 1 lesson \u00b7 1 decision \u00b7 3 open items"
BRIEF_ZH = PREFIX + "已载入续接简报：经验 1 \u00b7 决策 1 \u00b7 未完成事项 3"
HINT_EN = PREFIX + "1 approved entry suggested: " + PORT_TITLE
HINT_ZH = PREFIX + "提示了 1 条已批准条目：" + PORT_TITLE

#: Variables of the developer's machine that would change what a hook does.
_ENV = ("ENGRAM_PRESENCE", "ENGRAM_ACTIVITY_LOG", "ENGRAM_CODEX_HOOKS", "ENGRAM_CURSOR_HOOKS",
        "ENGRAM_PROMPT_HOOK", "CLAUDE_INVOKED_BY", "ENGRAM_CURSOR_INJECT_ACTIVE", "ENGRAM_SECRET",
        "ENGRAM_APPROVAL", "ENGRAM_GOVERNANCE", "ENGRAM_CLIENT_TYPE", "ENGRAM_RECONCILE",
        "CURSOR_PROJECT_DIR", "CURSOR_TRANSCRIPT_PATH", "ENGRAM_DIR")


class World:
    def __init__(self, root: Path, project: Path, lesson: str, decision: str):
        self.root, self.project, self.lesson, self.decision = root, project, lesson, decision

    def events(self) -> list[dict]:
        return activity.read_events(data_dir=self.root)


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    """A project with one approved lesson, one approved decision and three open items."""
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "store"
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    # A loaded test machine gets the largest budgets.
    monkeypatch.setenv("ENGRAM_RESUME_HOOK_BUDGET_S", "14")
    monkeypatch.setenv(prompt_recall.BUDGET_ENV, "60")
    eng = Engram(root=root)
    eng.update_profile({"language": "English"})  # the lines below are compared in English
    lesson = eng.add_lesson({"summary": PORT_TITLE, "detail": "BODYMARK", "domain": "testing",
                             "tier": "staging"}, project_folder=str(project))
    assert eng.promote_knowledge(lesson["id"])["status"] == "promoted"
    decision = eng.add_decision({"question": "Which queue carries the billing events?",
                                 "choice": "The shared message bus", "reasoning": "Agreed.",
                                 "tier": "staging"}, project_folder=str(project))
    assert eng.promote_knowledge(decision["id"])["status"] == "promoted"
    eng.save_project_snapshot(str(project), {"current_state": {
        "current_focus": "Ship the importer",
        "next_actions": ["Write the importer tests", "Update the changelog"],
        "blocked_on": ["Waiting for the staging credentials"]}})
    return World(root, project, lesson["id"], decision["id"])


@pytest.fixture
def run(monkeypatch, capsys):
    """Run a hook entry in this process; returns its stdout."""
    def call(module, payload, name="hook") -> str:
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        monkeypatch.setattr(sys, "stdin", io.StringIO(text))
        monkeypatch.setattr(sys, "argv", [name])
        capsys.readouterr()
        assert module.main() in (0, None)
        captured = capsys.readouterr()
        assert captured.err == ""
        return captured.out

    return call


def _answer(out: str) -> dict:
    """stdout is exactly one ASCII JSON object on one line."""
    assert out.isascii() and out.endswith("\n") and out.count("\n") == 1, out
    answer = json.loads(out)
    assert isinstance(answer, dict)
    return answer


def _session_payload(world: World, session: str = "s-1") -> dict:
    return {"session_id": session, "cwd": str(world.project), "hook_event_name": "SessionStart",
            "source": "startup"}


def _prompt_payload(world: World, prompt: str = PORT_PROMPT, session: str = "p-1") -> dict:
    return {"session_id": session, "cwd": str(world.project), "hook_event_name": "UserPromptSubmit",
            "prompt": prompt}


def _cursor_payload(world: World) -> dict:
    return {"conversation_id": "c-1", "generation_id": "g-1", "hook_event_name": "sessionStart",
            "is_background_agent": False, "composer_mode": "agent",
            "workspace_roots": [str(world.project)]}


def _set_language(world: World, value: str) -> None:
    Engram(root=world.root).update_profile({"language": value})


def _model_text(answer: dict) -> str:
    """Everything of a hook answer that reaches the model."""
    specific = answer.get("hookSpecificOutput") or {}
    return str(specific.get("additionalContext", "")) + str(answer.get("additional_context", ""))


# ---------------------------------------------------------------------------
# session start: the brief
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("module, client", [(auto_inject_resume_brief, "claude_code"),
                                            (codex_session_start, "codex")])
def test_session_start_shows_the_line_and_records_the_brief(world, run, module, client):
    answer = _answer(run(module, _session_payload(world)))

    assert set(answer) == {"continue", "hookSpecificOutput", "systemMessage"}
    assert answer["continue"] is True
    assert set(answer["hookSpecificOutput"]) == {"hookEventName", "additionalContext"}
    assert answer["systemMessage"] == BRIEF_EN
    context = answer["hookSpecificOutput"]["additionalContext"]
    assert world.lesson in context and world.decision in context
    assert answer["systemMessage"] not in context and "\u25c6" not in context

    (event,) = world.events()
    assert (event["event"], event["client"]) == ("brief", client)
    assert (event["session"], event["project"]) == ("s-1", "project")
    assert event["counts"] == {"lessons": 1, "decisions": 1, "open_items": 3}
    assert event["items"] == [world.lesson, world.decision]


def test_cursor_session_start_records_the_brief_and_adds_no_line(world, run):
    answer = _answer(run(cursor_inject_resume_brief, _cursor_payload(world)))

    assert set(answer) == {"continue", "additional_context", "hookSpecificOutput"}
    assert set(answer["hookSpecificOutput"]) == {"hookEventName", "additionalContext"}
    assert "\u25c6" not in json.dumps(answer, ensure_ascii=False)

    (event,) = world.events()
    assert (event["event"], event["client"]) == ("brief", "cursor")
    assert (event["session"], event["project"]) == ("c-1", "project")
    assert event["counts"] == {"lessons": 1, "decisions": 1, "open_items": 3}
    assert event["items"] == [world.lesson, world.decision]


def test_session_start_counts_only_what_the_brief_lists(tmp_path, monkeypatch, run):
    """A store with nothing approved and no open item: the line names the brief alone."""
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "empty-store"
    project = tmp_path / "bare"
    project.mkdir()
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    monkeypatch.setenv("ENGRAM_RESUME_HOOK_BUDGET_S", "14")
    Engram(root=root)

    answer = _answer(run(auto_inject_resume_brief, {"session_id": "s-0", "cwd": str(project)}))

    assert answer["systemMessage"] == PREFIX + "已载入续接简报"  # no language set
    (event,) = activity.read_events(data_dir=root)
    assert event["counts"] == {"lessons": 0, "decisions": 0, "open_items": 0}
    assert event["items"] == []


@pytest.mark.parametrize("module", [auto_inject_resume_brief, codex_session_start,
                                    cursor_inject_resume_brief])
def test_no_line_and_no_record_when_the_brief_times_out(world, run, monkeypatch, module):
    monkeypatch.setenv("ENGRAM_RESUME_HOOK_BUDGET_S", "1")
    monkeypatch.setattr(Engram, "get_resume_brief",
                        lambda self, **_kw: time.sleep(3) or {"markdown": "late"})
    payload = _cursor_payload(world) if module is cursor_inject_resume_brief else _session_payload(world)

    assert _answer(run(module, payload)) == {"continue": True}
    time.sleep(2.5)  # the late read ends; it must not record either
    assert world.events() == []


@pytest.mark.parametrize("module", [auto_inject_resume_brief, codex_session_start,
                                    cursor_inject_resume_brief])
def test_no_line_and_no_record_when_the_brief_is_empty_or_fails(world, run, monkeypatch, module):
    payload = _cursor_payload(world) if module is cursor_inject_resume_brief else _session_payload(world)

    monkeypatch.setattr(Engram, "get_resume_brief", lambda self, **_kw: {"markdown": ""})
    assert _answer(run(module, payload)) == {"continue": True}

    def broken(self, **_kw):
        raise RuntimeError("unreadable store")

    monkeypatch.setattr(Engram, "get_resume_brief", broken)
    assert _answer(run(module, payload)) == {"continue": True}
    assert world.events() == []


def test_no_line_and_no_record_when_switched_off_or_started_by_engram(world, run, monkeypatch):
    monkeypatch.setenv("ENGRAM_CODEX_HOOKS", "off")
    assert run(codex_session_start, _session_payload(world)) == ""
    assert run(codex_prompt_recall, _prompt_payload(world)) == ""
    monkeypatch.delenv("ENGRAM_CODEX_HOOKS")

    monkeypatch.setenv("ENGRAM_CURSOR_HOOKS", "off")
    assert _answer(run(cursor_inject_resume_brief, _cursor_payload(world))) == {"continue": True}
    monkeypatch.delenv("ENGRAM_CURSOR_HOOKS")

    monkeypatch.setenv("ENGRAM_PROMPT_HOOK", "off")
    assert run(prompt_recall, _prompt_payload(world)) == ""
    monkeypatch.delenv("ENGRAM_PROMPT_HOOK")

    monkeypatch.setenv("CLAUDE_INVOKED_BY", "engram_recursive")
    assert _answer(run(auto_inject_resume_brief, _session_payload(world))) == {"continue": True}
    assert run(prompt_recall, _prompt_payload(world)) == ""

    assert world.events() == []


def test_a_session_engram_started_itself_gets_the_brief_without_line_or_record(world, run, monkeypatch):
    """Engram's own background sessions are not the user's sessions."""
    monkeypatch.setenv("CLAUDE_INVOKED_BY", "engram_extract")

    answer = _answer(run(auto_inject_resume_brief, _session_payload(world)))

    assert set(answer) == {"continue", "hookSpecificOutput"}
    assert world.lesson in answer["hookSpecificOutput"]["additionalContext"]
    assert world.events() == []


# ---------------------------------------------------------------------------
# per prompt: titles of related approved entries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("module, client", [(prompt_recall, "claude_code"),
                                            (codex_prompt_recall, "codex")])
def test_prompt_hook_shows_the_line_and_records_the_hint(world, run, module, client):
    answer = _answer(run(module, _prompt_payload(world)))

    assert set(answer) == {"hookSpecificOutput", "systemMessage"}
    assert set(answer["hookSpecificOutput"]) == {"hookEventName", "additionalContext"}
    assert answer["systemMessage"] == HINT_EN
    context = answer["hookSpecificOutput"]["additionalContext"]
    assert f"- [approved] lesson {world.lesson}: {PORT_TITLE}" in context.splitlines()
    assert answer["systemMessage"] not in context and "\u25c6" not in context

    (event,) = world.events()
    assert (event["event"], event["client"]) == ("prompt_hint", client)
    assert (event["session"], event["project"]) == ("p-1", "project")
    assert event["counts"] == {"entries": 1}
    assert event["items"] == [world.lesson]


@pytest.mark.parametrize("module", [prompt_recall, codex_prompt_recall])
def test_prompt_hook_without_a_match_shows_and_records_nothing(world, run, module):
    assert run(module, _prompt_payload(world, UNRELATED_PROMPT)) == ""
    assert world.events() == []


def test_prompt_hook_records_once_for_an_entry_named_once(world, run):
    assert run(prompt_recall, _prompt_payload(world)) != ""
    assert run(prompt_recall, _prompt_payload(world)) == ""  # already named in this session

    assert [event["event"] for event in world.events()] == ["prompt_hint"]


def test_prompt_hook_records_nothing_when_the_entry_cannot_be_remembered(world, run, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise OSError("state file busy")

    monkeypatch.setattr(prompt_recall, "_remember", refuse)

    assert run(prompt_recall, _prompt_payload(world)) == ""
    assert world.events() == []


# ---------------------------------------------------------------------------
# language
# ---------------------------------------------------------------------------


def test_lines_follow_the_language_preference(world, run):
    _set_language(world, "中文")
    assert _answer(run(auto_inject_resume_brief, _session_payload(world)))["systemMessage"] == BRIEF_ZH
    assert _answer(run(codex_prompt_recall, _prompt_payload(world)))["systemMessage"] == HINT_ZH

    _set_language(world, "English")
    assert _answer(run(codex_session_start, _session_payload(world, "s-2")))["systemMessage"] == BRIEF_EN
    assert _answer(run(prompt_recall, _prompt_payload(world, session="p-2")))["systemMessage"] == HINT_EN


def test_a_line_built_without_a_language_follows_the_preference(world):
    """Nothing handed over reads the stored preference; nothing stored is Chinese."""
    counts = {"lessons": 1, "decisions": 1, "open_items": 3}
    found = {"items": [{"title": PORT_TITLE}]}
    assert auto_inject_resume_brief._user_line({"counts": counts}) == BRIEF_EN
    assert prompt_recall._user_line(found) == HINT_EN

    (world.root / "identity" / "profile.json").unlink()

    assert auto_inject_resume_brief._user_line({"counts": counts}) == BRIEF_ZH
    assert prompt_recall._user_line(found) == HINT_ZH


@pytest.mark.parametrize("value, expected", [("中文", "zh"), ("zh", "zh"), ("zh-CN", "zh"),
                                             ("Chinese", "zh"), ("简体中文", "zh"),
                                             ("English", "en"), ("en", "en"), ("en-US", "en"),
                                             ("Deutsch", "zh")])
def test_language_values(world, value, expected):
    _set_language(world, value)
    assert _presence.language() == expected


def test_language_without_a_readable_preference_is_the_default_of_the_command_line(world):
    from piia_engram import i18n

    assert i18n._runtime_lang is None
    profile = world.root / "identity" / "profile.json"
    Engram(root=world.root).update_profile({"language": ""})
    assert _presence.language() == i18n.get_lang() == "zh"  # nothing set
    profile.unlink()
    assert _presence.language() == i18n.get_lang() == "zh"  # no profile
    profile.write_text("{ not json", encoding="utf-8")
    assert _presence.language() == i18n.get_lang() == "zh"


# ---------------------------------------------------------------------------
# switches
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["off", "0", "false", "No", " OFF "])
def test_presence_switch_removes_the_line_and_keeps_the_record(world, run, monkeypatch, value):
    shown = _answer(run(auto_inject_resume_brief, _session_payload(world)))
    hinted = _answer(run(prompt_recall, _prompt_payload(world)))
    monkeypatch.setenv("ENGRAM_PRESENCE", value)

    brief = _answer(run(codex_session_start, _session_payload(world, "s-2")))
    hint = _answer(run(codex_prompt_recall, _prompt_payload(world, session="p-2")))

    assert set(brief) == {"continue", "hookSpecificOutput"}
    assert set(hint) == {"hookSpecificOutput"}
    assert brief["hookSpecificOutput"] == shown["hookSpecificOutput"]  # the context is the same
    assert hint["hookSpecificOutput"] == hinted["hookSpecificOutput"]
    assert [(event["event"], event["client"]) for event in world.events()] == [
        ("brief", "claude_code"), ("prompt_hint", "claude_code"),
        ("brief", "codex"), ("prompt_hint", "codex")]


@pytest.mark.parametrize("value", ["on", "1", "", "yes"])
def test_presence_is_on_for_other_values(world, run, monkeypatch, value):
    monkeypatch.setenv("ENGRAM_PRESENCE", value)
    assert _answer(run(prompt_recall, _prompt_payload(world)))["systemMessage"] == HINT_EN


def test_activity_switch_stops_the_record_and_keeps_the_line(world, run, monkeypatch):
    monkeypatch.setenv("ENGRAM_ACTIVITY_LOG", "off")

    assert _answer(run(auto_inject_resume_brief, _session_payload(world)))["systemMessage"] == BRIEF_EN
    assert _answer(run(prompt_recall, _prompt_payload(world)))["systemMessage"] == HINT_EN
    _answer(run(cursor_inject_resume_brief, _cursor_payload(world)))

    assert world.events() == []
    assert not activity.activity_dir(world.root).exists()


# ---------------------------------------------------------------------------
# a record that cannot be written changes nothing
# ---------------------------------------------------------------------------


def _all_answers(world: World, run, suffix: str) -> list[dict]:
    return [
        _answer(run(auto_inject_resume_brief, _session_payload(world, "s" + suffix))),
        _answer(run(codex_session_start, _session_payload(world, "cs" + suffix))),
        _answer(run(cursor_inject_resume_brief, _cursor_payload(world))),
        _answer(run(prompt_recall, _prompt_payload(world, session="p" + suffix))),
        _answer(run(codex_prompt_recall, _prompt_payload(world, session="cp" + suffix))),
    ]


def test_unwritable_record_leaves_every_answer_unchanged(world, run):
    expected = _all_answers(world, run, "-a")
    assert len(world.events()) == 5

    # The record's directory is now a plain file: nothing can be written there.
    directory = activity.activity_dir(world.root)
    for day_file in directory.iterdir():
        day_file.unlink()
    directory.rmdir()
    directory.write_text("not a directory", encoding="utf-8")

    assert _all_answers(world, run, "-b") == expected
    assert world.events() == []
    assert directory.read_text(encoding="utf-8") == "not a directory"


def test_failing_record_leaves_every_answer_unchanged(world, run, monkeypatch):
    expected = _all_answers(world, run, "-a")

    def broken(*_args, **_kwargs):
        raise RuntimeError("record unavailable")

    monkeypatch.setattr(activity, "record", broken)

    assert _all_answers(world, run, "-b") == expected


def test_failing_line_leaves_the_context_and_the_record(world, run, monkeypatch):
    expected = _all_answers(world, run, "-a")

    def broken(*_args, **_kwargs):
        raise RuntimeError("no line")

    monkeypatch.setattr(_presence, "brief_line", broken)
    monkeypatch.setattr(_presence, "hint_line", broken)
    answers = _all_answers(world, run, "-b")

    assert [_model_text(answer) for answer in answers] == [_model_text(answer) for answer in expected]
    assert all("systemMessage" not in answer for answer in answers)
    assert len(world.events()) == 10


def test_slow_record_does_not_hold_the_hooks(world, run, monkeypatch):
    """The record gets a short bounded wait, inside what is left before the host's timeout."""
    monkeypatch.setattr(activity, "record", lambda *_args, **_kwargs: time.sleep(30))

    started = time.monotonic()
    brief = _answer(run(auto_inject_resume_brief, _session_payload(world)))
    hint = _answer(run(prompt_recall, _prompt_payload(world)))

    assert brief["systemMessage"] == BRIEF_EN and hint["systemMessage"] == HINT_EN
    assert _presence.PROMPT_RECORD_WAIT_SECONDS <= 0.5 and _presence.SESSION_RECORD_WAIT_SECONDS <= 1.0
    assert time.monotonic() - started < 25  # far below the 60 s two records would take


def test_prompt_record_is_skipped_when_the_time_before_the_host_timeout_is_used_up(world, run, monkeypatch):
    waits = []

    def stand_in(*_args, **kwargs):
        waits.append(kwargs["wait"])

    remember = prompt_recall._remember

    def remember_then_run_out_of_time(*args, **kwargs):
        remember(*args, **kwargs)
        # From here on the hook is past the point where it gives up for the host.
        monkeypatch.setattr(prompt_recall, "HOOK_TIMEOUT_SECONDS", prompt_recall.HOST_MARGIN_SECONDS)

    monkeypatch.setattr(_presence, "record", stand_in)
    monkeypatch.setattr(prompt_recall, "_remember", remember_then_run_out_of_time)

    answer = _answer(run(prompt_recall, _prompt_payload(world)))

    assert answer["systemMessage"] == HINT_EN
    assert waits and all(wait <= 0 for wait in waits)


def test_record_wait_is_bounded_by_the_time_left(world):
    assert _presence.wait_seconds(0.5, 10.0) == 0.5
    assert _presence.wait_seconds(0.5, 0.2) == pytest.approx(0.2)
    assert _presence.wait_seconds(0.5, -3.0) == 0.0
    # No wait left: nothing is started, nothing is written.
    _presence.record("brief", client="claude_code", wait=0.0)
    assert world.events() == []


# ---------------------------------------------------------------------------
# the line itself
# ---------------------------------------------------------------------------


def test_brief_line_names_only_what_was_listed():
    line = _presence.brief_line
    assert line({"lessons": 3, "decisions": 2, "open_items": 4}, "en") == \
        PREFIX + "resume brief loaded: 3 lessons \u00b7 2 decisions \u00b7 4 open items"
    assert line({"lessons": 3, "decisions": 2, "open_items": 4}, "zh") == \
        PREFIX + "已载入续接简报：经验 3 \u00b7 决策 2 \u00b7 未完成事项 4"
    assert line({"lessons": 0, "decisions": 1, "open_items": 1}, "en") == \
        PREFIX + "resume brief loaded: 1 decision \u00b7 1 open item"
    assert line({"lessons": 0, "decisions": 0, "open_items": 0}, "zh") == PREFIX + "已载入续接简报"
    assert line({}, "en") == PREFIX + "resume brief loaded"


def test_hint_line_lists_two_titles_and_stays_short():
    long = "A very long title about the deployment pipeline and its many stages " * 4
    for lang in ("en", "zh"):
        line = _presence.hint_line([long, long + "second", "third title"], 3, lang)
        assert line.startswith(PREFIX) and len(line) <= _presence.MAX_LINE_CHARS == 120
        assert "third title" not in line and "\n" not in line
        assert line.count("\u2026") >= 2  # both listed titles are cut short
    assert _presence.hint_line(["alpha", "beta", "gamma"], 3, "en") == \
        PREFIX + "3 approved entries suggested: alpha; beta; \u2026"
    assert _presence.hint_line(["alpha", "beta"], 2, "zh") == PREFIX + "提示了 2 条已批准条目：alpha；beta"
    assert _presence.hint_line(["alpha"], 1, "en") == PREFIX + "1 approved entry suggested: alpha"


def test_hint_line_keeps_titles_on_one_plain_line():
    line = _presence.hint_line(["first\nsecond line", "tab\there \x1b[31mred\x1b[0m \u202eflip"], 2, "en")
    assert line == PREFIX + "2 approved entries suggested: first second line; tab here [31mred [0m flip"
    assert all(ch.isprintable() for ch in line)


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_lines_are_neutral(lang):
    lines = [_presence.brief_line({"lessons": 2, "decisions": 2, "open_items": 2}, lang),
             _presence.hint_line(["alpha", "beta", "gamma"], 3, lang)]
    for line in lines:
        lowered = line.lower()
        assert line.startswith(PREFIX) and "\x1b" not in line
        assert not any(word in lowered for word in ("warning", "\u26a0", "!", "\uff01", "error", "警告",
                                                    "?", "\uff1f"))


def test_brief_facts_reads_the_listed_lines_only():
    markdown = "\n".join([
        "<engram-resume priority=\"high\">",
        "## 30-second handoff",
        "- **current_focus**: Ship it",
        "- **next_action**: First step",
        "- **next_action**: Second step",
        "- **blocked_on**: unknown",
        "- **constraints**: unknown",
        "",
        "## Today's daily log (2026-12-01)",
        "",
        "- **next_action**: text from a log, not an open item",
        "## Lessons (index)",
        "- [approved] not-listed: a heading quoted inside a log",
        "",
        "## Lessons (index)",
        "- [approved] l-1: First lesson",
        "- [auto-extracted, unreviewed; a lead to check, not an established fact] l-2: Second",
        "- [approved] [HEAD] l-3: Third: with a colon [applies when: on Windows]",
        "",
        "## Decisions (index)",
        "- [approved] d-1: **q** -> c",
        "",
        "Only titles are listed.",
        "</engram-resume>",
    ])

    facts = _presence.brief_facts(markdown)

    assert facts["counts"] == {"lessons": 3, "decisions": 1, "open_items": 2}
    assert facts["items"] == ["l-1", "l-2", "l-3", "d-1"]
    # A section the brief itself reports as left out is not read from quoted text.
    partial = _presence.brief_facts(markdown, ["handoff", "daily_log", "decisions"])
    assert partial == {"counts": {"lessons": 0, "decisions": 1, "open_items": 2}, "items": ["d-1"]}
    assert _presence.brief_facts("")["counts"] == {"lessons": 0, "decisions": 0, "open_items": 0}
    assert _presence.brief_facts(None)["items"] == []


def test_project_name_is_the_folder_name():
    assert _presence.project_name("C:\\work\\alpha\\") == "alpha"
    assert _presence.project_name("/srv/work/beta") == "beta"
    assert _presence.project_name("") == "" and _presence.project_name(None) == ""


# ---------------------------------------------------------------------------
# as the clients start them: separate processes
# ---------------------------------------------------------------------------


def _process(module: str, world: World, payload: dict, extra_env: dict | None = None):
    env = {key: value for key, value in os.environ.items() if key not in _ENV}
    env[prompt_recall.BUDGET_ENV] = "4"
    env["ENGRAM_RESUME_HOOK_BUDGET_S"] = "14"
    env.update(extra_env or {})
    return subprocess.run(
        [sys.executable, "-m", module, "--env", f"ENGRAM_DIR={world.root.as_posix()}"],
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        capture_output=True, env=env, timeout=120)


def _process_answer(done) -> dict:
    assert (done.returncode, done.stderr) == (0, b"")
    return _answer(done.stdout.decode("ascii").replace("\r\n", "\n"))


def test_hooks_in_a_process_answer_one_ascii_line_and_record(world):
    _set_language(world, "中文")
    brief = _process("piia_engram.hooks.codex_session_start", world, _session_payload(world, "cs-1"))
    hint = _process("piia_engram.hooks.prompt_recall", world, _prompt_payload(world, session="p-9"))

    assert _process_answer(brief)["systemMessage"] == BRIEF_ZH
    assert _process_answer(hint)["systemMessage"] == HINT_ZH
    assert [(event["event"], event["client"], event["session"]) for event in world.events()] == [
        ("brief", "codex", "cs-1"), ("prompt_hint", "claude_code", "p-9")]


def test_presence_switch_in_a_process(world):
    done = _process("piia_engram.hooks.auto_inject_resume_brief", world, _session_payload(world),
                    {"ENGRAM_PRESENCE": "off"})

    assert set(_process_answer(done)) == {"continue", "hookSpecificOutput"}
    assert [event["event"] for event in world.events()] == ["brief"]
