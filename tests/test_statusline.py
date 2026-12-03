"""The Claude Code status line segment: what it prints and when it stays quiet.

Every store here is a tmp dir (``ENGRAM_DIR`` and the home directory point
into it); colour, language and the presence switch are fixed per test, so the
result is the same on every machine.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from piia_engram import activity, i18n, statusline

CYAN = "\x1b[36m"
YELLOW = "\x1b[33m"
RESET = "\x1b[0m"
SESSION = "session-under-test"


@pytest.fixture(autouse=True)
def fixed_machine(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("ENGRAM_DIR", str(tmp_path / "store"))
    for name in ("NO_COLOR", "ENGRAM_PRESENCE", "ENGRAM_ACTIVITY_LOG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(i18n, "_runtime_lang", None)


@pytest.fixture
def store(tmp_path) -> Path:
    root = tmp_path / "store"
    root.mkdir()
    return root


def _english(store: Path) -> None:
    (store / "identity").mkdir(exist_ok=True)
    (store / "identity" / "profile.json").write_text(
        json.dumps({"language": "English"}), encoding="utf-8")


def _hints(store: Path, *, briefs: int = 0, prompts: int = 0, session: str = SESSION) -> None:
    for _ in range(briefs):
        assert activity.record(activity.EVENT_BRIEF, client=activity.CLIENT_CLAUDE_CODE,
                               session_id=session, counts={"lessons": 2}, data_dir=store)
    for _ in range(prompts):
        assert activity.record(activity.EVENT_PROMPT_HINT, client=activity.CLIENT_CLAUDE_CODE,
                               session_id=session, counts={"entries": 1}, items=["l-1"],
                               data_dir=store)


def _pending_lessons(store: Path, count: int) -> None:
    (store / "knowledge").mkdir(exist_ok=True)
    rows = [{"id": f"p-{n}", "summary": "proposal", "status": "active", "tier": "staging"}
            for n in range(count)]
    rows.append({"id": "kept", "summary": "approved", "status": "active", "tier": "verified"})
    rows.append({"id": "gone", "summary": "retired", "status": "archived", "tier": "staging"})
    (store / "knowledge" / "lessons.json").write_text(json.dumps(rows), encoding="utf-8")


def _payload(session: str | None = SESSION) -> bytes:
    data = {"model": {"display_name": "Model"}, "workspace": {"current_dir": "/work"}}
    if session is not None:
        data["session_id"] = session
    return json.dumps(data).encode("utf-8")


def _run(argv=(), stdin: bytes | None = None) -> tuple[int, str]:
    out = io.BytesIO()
    code = statusline.main(list(argv), stdin=io.BytesIO(_payload() if stdin is None else stdin),
                           stdout=out)
    return code, out.getvalue().decode("utf-8")


def _plain(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


# --- what it shows ---------------------------------------------------------------------


def test_hints_and_pending_in_chinese(store):
    _hints(store, prompts=3)
    _pending_lessons(store, 5)
    code, text = _run()
    assert code == 0
    assert _plain(text) == "◆ Engram · 提示 3 次 · 待审 5\n"


def test_hints_and_pending_in_english(store):
    _english(store)
    _hints(store, prompts=3)
    _pending_lessons(store, 5)
    code, text = _run()
    assert code == 0
    assert _plain(text) == "◆ Engram · 3 hints · 5 to review\n"


def test_one_hint_is_singular_in_english(store):
    _english(store)
    _hints(store, prompts=1)
    assert _plain(_run()[1]) == "◆ Engram · 1 hint\n"


def test_the_brief_is_shown_apart_from_the_hints(store):
    _hints(store, briefs=1, prompts=2)
    assert _plain(_run()[1]) == "◆ Engram · 简报已载入 · 提示 2 次\n"
    _english(store)
    _pending_lessons(store, 5)
    assert _plain(_run()[1]) == "◆ Engram · brief loaded · 2 hints · 5 to review\n"


def test_a_brief_alone(store):
    _hints(store, briefs=1)
    assert _plain(_run()[1]) == "◆ Engram · 简报已载入\n"
    _english(store)
    assert _plain(_run()[1]) == "◆ Engram · brief loaded\n"


def test_a_second_brief_in_the_session_changes_nothing(store):
    _hints(store, briefs=2, prompts=1)
    assert _plain(_run()[1]) == "◆ Engram · 简报已载入 · 提示 1 次\n"


def test_reads_made_by_the_ai_are_not_hints(store):
    assert activity.record(activity.EVENT_TOOL_READ, client=activity.CLIENT_CLAUDE_CODE,
                           session_id=SESSION, counts={"search_knowledge": 1}, data_dir=store)
    assert _plain(_run()[1]) == "◆ Engram\n"


def test_a_hint_naming_several_entries_is_one_hint(store):
    assert activity.record(activity.EVENT_PROMPT_HINT, client=activity.CLIENT_CLAUDE_CODE,
                           session_id=SESSION, counts={"entries": 3}, items=["a", "b", "c"],
                           data_dir=store)
    assert _plain(_run()[1]) == "◆ Engram · 提示 1 次\n"


def test_other_sessions_are_not_counted(store):
    _hints(store, prompts=4, session="another-session")
    _hints(store, prompts=1)
    assert _plain(_run()[1]) == "◆ Engram · 提示 1 次\n"


def test_nothing_to_report_shows_the_name_only(store):
    assert _plain(_run()[1]) == "◆ Engram\n"


def test_pending_only(store):
    _pending_lessons(store, 2)
    assert _plain(_run()[1]) == "◆ Engram · 待审 2\n"


def test_hints_only_leaves_the_pending_part_out(store):
    _hints(store, prompts=2)
    _pending_lessons(store, 0)
    assert _plain(_run()[1]) == "◆ Engram · 提示 2 次\n"


def test_missing_store_shows_the_name_only():
    assert _plain(_run()[1]) == "◆ Engram\n"


# --- stdin ------------------------------------------------------------------------------


@pytest.mark.parametrize("stdin", [
    b"",
    b"   \n",
    b"{not json",
    b"[1, 2, 3]",
    b'"text"',
    b"\xff\xfe\x00broken bytes",
    json.dumps({"session_id": 42}).encode(),
    json.dumps({"session_id": None}).encode(),
    json.dumps({"session_id": ""}).encode(),
    _payload(session=None),
], ids=["empty", "blank", "bad-json", "list", "string", "bad-bytes", "id-number", "id-null",
        "id-empty", "no-id"])
def test_unusable_stdin_still_prints_what_needs_no_session(store, stdin):
    _hints(store, prompts=3)
    _pending_lessons(store, 4)
    code, text = _run(stdin=stdin)
    assert code == 0
    assert _plain(text) == "◆ Engram · 待审 4\n"


def test_stdin_that_cannot_be_read(store):
    class Broken:
        def read(self, *args):
            raise OSError("closed")

    _pending_lessons(store, 1)
    out = io.BytesIO()
    assert statusline.main([], stdin=Broken(), stdout=out) == 0
    assert _plain(out.getvalue().decode("utf-8")) == "◆ Engram · 待审 1\n"


def test_a_terminal_on_stdin_is_not_waited_for(store):
    class Terminal:
        def isatty(self):
            return True

        def read(self, *args):
            raise AssertionError("a terminal must not be read")

    out = io.BytesIO()
    assert statusline.main([], stdin=Terminal(), stdout=out) == 0
    assert _plain(out.getvalue().decode("utf-8")) == "◆ Engram\n"


# --- colour ------------------------------------------------------------------------------


def test_colours(store):
    _hints(store, prompts=3)
    _pending_lessons(store, 5)
    assert _run()[1] == (
        f"{CYAN}◆ Engram{RESET} · 提示 3 次 · {YELLOW}待审 5{RESET}\n")


def test_name_only_is_coloured_too(store):
    assert _run()[1] == f"{CYAN}◆ Engram{RESET}\n"


def test_no_color_is_honoured(store, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    _hints(store, prompts=3)
    _pending_lessons(store, 5)
    assert _run()[1] == "◆ Engram · 提示 3 次 · 待审 5\n"


def test_an_empty_no_color_changes_nothing(store, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "")
    assert _run()[1] == f"{CYAN}◆ Engram{RESET}\n"


def test_output_is_utf8_bytes_whatever_the_console_encoding(store):
    _pending_lessons(store, 1)
    out = io.BytesIO()
    statusline.main([], stdin=io.BytesIO(_payload()), stdout=out)
    assert "待审 1".encode("utf-8") in out.getvalue()
    assert "◆".encode("utf-8") in out.getvalue()


# --- the switch ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["off", "OFF", "0", "false", "no", " Off "])
def test_presence_off_prints_an_empty_line(store, monkeypatch, value):
    monkeypatch.setenv("ENGRAM_PRESENCE", value)
    _hints(store, prompts=3)
    _pending_lessons(store, 5)
    assert _run() == (0, "\n")
    assert _run(["--segment"]) == (0, "\n")


@pytest.mark.parametrize("value", ["on", "1", "", "yes"])
def test_presence_other_values_keep_it_on(store, monkeypatch, value):
    monkeypatch.setenv("ENGRAM_PRESENCE", value)
    assert _plain(_run()[1]) == "◆ Engram\n"


# --- --segment ----------------------------------------------------------------------------


def test_segment_is_one_line_with_the_same_content(store):
    _hints(store, prompts=3)
    _pending_lessons(store, 5)
    code, text = _run(["--segment"])
    assert code == 0
    assert text.count("\n") == 1 and text.endswith("\n")
    assert _plain(text) == "◆ Engram · 提示 3 次 · 待审 5\n"
    assert "\x1b]8;" not in text  # never a link inside someone else's line


def test_env_argument_names_the_store(tmp_path, monkeypatch):
    other = tmp_path / "other-store"
    other.mkdir()
    _pending_lessons(other, 7)
    monkeypatch.delenv("ENGRAM_DIR")
    assert _plain(_run(["--env", f"ENGRAM_DIR={other}"])[1]) == "◆ Engram · 待审 7\n"


# --- degraded output ----------------------------------------------------------------------


def test_a_failing_activity_read_degrades_to_the_name(store, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("synthetic failure")

    _pending_lessons(store, 5)
    monkeypatch.setattr(activity, "session_summary", boom)
    monkeypatch.setattr(statusline, "pending_count", boom)
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    code, text = _run()
    assert code == 0
    assert _plain(text) == "◆ Engram\n"
    assert err.getvalue() == ""


def test_a_failing_pending_read_keeps_the_hints(store, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("synthetic failure")

    _hints(store, prompts=2)
    monkeypatch.setattr(statusline, "pending_count", boom)
    assert _plain(_run()[1]) == "◆ Engram · 提示 2 次\n"


def test_a_failing_render_still_exits_zero_with_the_name(store, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(statusline, "render", boom)
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    code, text = _run()
    assert (code, text) == (0, "◆ Engram\n")
    assert err.getvalue() == ""


def test_a_closed_stdout_does_not_raise(store):
    class Closed:
        def write(self, data):
            raise BrokenPipeError()

        def flush(self):
            raise BrokenPipeError()

    assert statusline.main([], stdin=io.BytesIO(_payload()), stdout=Closed()) == 0


def test_unknown_arguments_are_ignored(store):
    _pending_lessons(store, 1)
    assert _plain(_run(["--future-option", "x"])[1]) == "◆ Engram · 待审 1\n"


# --- pending proposals --------------------------------------------------------------------


def test_pending_counts_every_kind(store):
    _pending_lessons(store, 2)
    (store / "knowledge" / "decisions.json").write_text(json.dumps([
        {"id": "d-1", "tier": "staging"},                      # no status: active
        {"id": "d-2", "tier": "verified", "status": "active"},
    ]), encoding="utf-8")
    (store / "identity").mkdir()
    (store / "identity" / "proposals.json").write_text(json.dumps([
        {"id": "identity-1", "status": "pending"},
        {"id": "identity-2", "status": "applying"},
        {"id": "identity-3", "status": "approved"},
    ]), encoding="utf-8")
    (store / "playbooks").mkdir()
    (store / "playbooks" / "_index.json").write_text(json.dumps([
        {"id": "pb-1", "status": "active", "tier": "staging"},
        {"id": "pb-2", "status": "active", "tier": "verified"},
        {"id": "pb-3", "status": "superseded", "tier": "staging"},
    ]), encoding="utf-8")
    assert statusline.pending_count(store) == 2 + 1 + 2 + 1


def test_pending_is_unknown_when_a_file_cannot_be_parsed(store):
    _pending_lessons(store, 2)
    (store / "knowledge" / "decisions.json").write_text("{broken", encoding="utf-8")
    assert statusline.pending_count(store) is None
    assert _plain(_run()[1]) == "◆ Engram\n"


def test_pending_is_zero_for_an_empty_store(store):
    assert statusline.pending_count(store) == 0


def test_reading_changes_nothing_on_disk(store):
    _hints(store, prompts=1)
    _pending_lessons(store, 1)

    def snapshot():
        return {str(p.relative_to(store)): (p.stat().st_size, p.read_bytes())
                for p in store.rglob("*") if p.is_file()}

    before = snapshot()
    _run()
    _run(["--segment"])
    assert snapshot() == before


def test_pending_matches_the_owner_review_queue(tmp_path, monkeypatch):
    """The count is the number of rows the local review would show."""
    from piia_engram import review_cli
    from piia_engram.core import Engram

    root = tmp_path / "real-store"
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    monkeypatch.setenv("ENGRAM_APPROVAL", "strict")
    monkeypatch.setenv("ENGRAM_HEARTBEAT_INTERVAL", "0")
    eng = Engram(root=root)
    assert statusline.pending_count(root) == len(review_cli._pending(eng)) == 0
    eng.add_lesson({"summary": "Synthetic proposal one", "detail": "why it is kept",
                    "domain": "type:lesson"})
    eng.add_lesson({"summary": "A different synthetic note", "detail": "another reason",
                    "domain": "type:lesson"})
    eng.add_decision({"question": "Synthetic selection", "choice": "Local tool",
                      "reasoning": "Owner can review", "domain": "type:decision"})
    eng.add_playbook({"title": "Synthetic procedure", "description": "Full procedure",
                      "steps": [{"action": "first step"}, {"action": "last step"}],
                      "domain": "type:lesson"})
    eng.propose_identity("profile", {"role": "synthetic new role"})
    expected = len(review_cli._pending(eng))
    assert expected >= 4
    assert statusline.pending_count(root) == expected


# --- started the way Claude Code starts it ---------------------------------------------------


def _child_env(store: Path) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in ("NO_COLOR", "ENGRAM_PRESENCE", "PYTHONPATH", "PYTHONHOME")}
    env["ENGRAM_DIR"] = str(store)
    return env


def test_runs_as_a_file_without_loading_the_package(store):
    """The form setup writes: the file itself, isolated, no site packages."""
    _hints(store, prompts=2)
    _pending_lessons(store, 3)
    probe = (
        "import runpy, sys\n"
        "sys.argv = [sys.argv[1]]\n"
        "code = 0\n"
        "try:\n"
        "    runpy.run_path(sys.argv[0], run_name='__main__')\n"
        "except SystemExit as exc:\n"
        "    code = exc.code or 0\n"
        "sys.stdout.flush()\n"
        "heavy = [m for m in ('piia_engram.core', 'piia_engram.setup_wizard') if m in sys.modules]\n"
        "sys.stderr.write('heavy=' + repr(heavy) + ' code=' + repr(code))\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-c", probe, statusline.__file__],
        input=_payload(), capture_output=True, env=_child_env(store), timeout=60,
    )
    assert done.returncode == 0
    assert _plain(done.stdout.decode("utf-8")) == "◆ Engram · 提示 2 次 · 待审 3\n"
    assert done.stderr.decode("utf-8") == "heavy=[] code=0"


def test_file_form_end_to_end(store):
    _pending_lessons(store, 3)
    done = subprocess.run(
        [sys.executable, "-I", "-S", statusline.__file__, "--segment"],
        input=b"", capture_output=True, env=_child_env(store), timeout=60,
    )
    assert (done.returncode, done.stderr) == (0, b"")
    assert _plain(done.stdout.decode("utf-8")) == "◆ Engram · 待审 3\n"


def test_module_form_end_to_end(store):
    _pending_lessons(store, 1)
    env = _child_env(store)
    env["PYTHONPATH"] = str(Path(statusline.__file__).resolve().parents[1])
    done = subprocess.run(
        [sys.executable, "-m", "piia_engram.statusline"],
        input=_payload(), capture_output=True, env=env, timeout=120,
    )
    assert done.returncode == 0
    assert _plain(done.stdout.decode("utf-8")) == "◆ Engram · 待审 1\n"


def test_engram_cli_dispatches_statusline(store, monkeypatch, capsysbinary):
    from piia_engram import setup_wizard as W

    _pending_lessons(store, 2)
    monkeypatch.setattr(sys, "argv", ["engram", "statusline", "--segment"])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(_payload()), encoding="utf-8"))
    with pytest.raises(SystemExit) as stop:
        W.main()
    assert stop.value.code == 0
    out = capsysbinary.readouterr().out
    assert _plain(out.decode("utf-8")) == "◆ Engram · 待审 2\n"


@pytest.mark.parametrize("profile", [
    None, {"language": "English"}, {"language": "中文"}, {"language": "en-US"}, {},
    {"language": None}, "{broken",
], ids=["no-profile", "english", "chinese", "en-us", "no-language", "null", "bad-json"])
def test_language_is_the_one_the_rest_of_engram_uses(store, profile):
    if profile is not None:
        (store / "identity").mkdir()
        text = profile if isinstance(profile, str) else json.dumps(profile, ensure_ascii=False)
        (store / "identity" / "profile.json").write_text(text, encoding="utf-8")
    assert statusline._lang(store) == i18n.get_lang()


def test_name_and_switch_are_the_shared_ones(monkeypatch):
    from piia_engram import presence

    assert (statusline.BRAND, statusline.SEPARATOR) == (presence.BRAND, presence.SEPARATOR)
    monkeypatch.setenv(presence.ENV_SWITCH, " OFF ")
    assert statusline.presence_enabled() is False
    assert statusline.presence_enabled({}) is True
