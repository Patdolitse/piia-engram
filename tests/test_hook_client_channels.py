"""The hooks Engram registers for Codex and Cursor answer in each client's protocol.

Codex (hooks guide, ``SessionStart`` / ``UserPromptSubmit``): JSON on stdout,
``hookSpecificOutput.additionalContext`` plus the shared fields ``continue``,
``stopReason``, ``suppressOutput`` and ``systemMessage``; exit 0 with no output
is a plain success. Cursor (hooks page, ``sessionStart``): JSON on stdout,
``additional_context`` adds text to the conversation's initial context.

The context is the same text Claude Code's hooks give for the same input. Each
client has its own off switch; a failure or a timeout lets the session go on
without any output that is not the protocol.

Every store is synthetic, under ``tmp_path``.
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

from piia_engram.hooks import auto_inject_resume_brief, prompt_recall
from piia_engram.hooks import cursor_inject_resume_brief

CODEX_SESSION = "piia_engram.hooks.codex_session_start"
CODEX_PROMPT = "piia_engram.hooks.codex_prompt_recall"
CURSOR_SESSION = "piia_engram.hooks.cursor_inject_resume_brief"
CLAUDE_SESSION = "piia_engram.hooks.auto_inject_resume_brief"
CLAUDE_PROMPT = "piia_engram.hooks.prompt_recall"

CODEX_SWITCH = "ENGRAM_CODEX_HOOKS"
CURSOR_SWITCH = "ENGRAM_CURSOR_HOOKS"

#: Codex's shared output fields (hooks guide, "Common output fields").
CODEX_UNIVERSAL = {"continue", "stopReason", "suppressOutput", "systemMessage"}

PORT_TITLE = "Dev server must listen on port 4317 because the proxy owns 3000"
PORT_PROMPT = "Which port should the dev server listen on behind the proxy?"
OWNER_REVIEW_STAMP = {"confirmation_source": "human", "confirmation_origin": "cli",
                      "owner_reviewed_version": 1}

#: Variables of the developer's machine that would change what a hook does.
_HOOK_ENV = (CODEX_SWITCH, CURSOR_SWITCH, prompt_recall.SWITCH_ENV, prompt_recall.BUDGET_ENV,
             "ENGRAM_RESUME_HOOK_BUDGET_S", "CLAUDE_INVOKED_BY", "ENGRAM_CURSOR_INJECT_ACTIVE",
             "ENGRAM_SECRET", "ENGRAM_APPROVAL", "ENGRAM_DIR", "CURSOR_PROJECT_DIR",
             "CURSOR_TRANSCRIPT_PATH")


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.fixture
def project(tmp_path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


@pytest.fixture
def store(tmp_path, project) -> Path:
    """One lesson the Owner approved, in the project."""
    root = tmp_path / "store"
    _write_json(root / "knowledge" / "lessons.json", [{
        "id": "l-port", "summary": PORT_TITLE, "detail": "BODYMARK", "domain": "testing",
        "status": "active", "tier": "verified", "timestamp": "2026-10-01T00:00:00",
        "project_folder": str(project), "provenance": dict(OWNER_REVIEW_STAMP)}])
    _write_json(root / "knowledge" / "decisions.json", [])
    return root


@pytest.fixture(autouse=True)
def hook_environment(monkeypatch):
    for name in _HOOK_ENV:
        monkeypatch.delenv(name, raising=False)


def _process(module: str, store: Path, payload, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    """The hook as the client starts it: a separate process, JSON on stdin."""
    env = {key: value for key, value in os.environ.items() if key not in _HOOK_ENV}
    # A loaded test machine gets the largest budgets; the defaults stay below the host timeouts.
    env[prompt_recall.BUDGET_ENV] = "4"
    env["ENGRAM_RESUME_HOOK_BUDGET_S"] = "14"
    env.update(extra_env or {})
    data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return subprocess.run(
        [sys.executable, "-m", module, "--env", f"ENGRAM_DIR={store.as_posix()}"],
        input=data, capture_output=True, env=env, timeout=120,
    )


def _one_json_line(stdout: bytes) -> dict:
    """stdout is exactly one JSON object (ASCII), nothing else."""
    text = stdout.decode("ascii").replace("\r\n", "\n")
    assert text.endswith("\n") and text.count("\n") == 1, text
    answer = json.loads(text)
    assert isinstance(answer, dict)
    return answer


def _codex_context(stdout: bytes, event: str) -> str:
    answer = _one_json_line(stdout)
    assert set(answer) <= CODEX_UNIVERSAL | {"hookSpecificOutput"}
    assert answer.get("continue", True) is True
    specific = answer["hookSpecificOutput"]
    assert set(specific) == {"hookEventName", "additionalContext"}
    assert specific["hookEventName"] == event
    assert isinstance(specific["additionalContext"], str) and specific["additionalContext"].strip()
    return specific["additionalContext"]


def _codex_session_payload(project: Path, session: str = "codex-s1") -> dict:
    # The fields of the hooks guide's SessionStart input.
    return {"session_id": session, "transcript_path": None, "cwd": str(project),
            "hook_event_name": "SessionStart", "model": "gpt-test", "permission_mode": "default",
            "source": "startup"}


def _codex_prompt_payload(project: Path, prompt: str, session: str = "codex-p1") -> dict:
    return {"session_id": session, "turn_id": "turn-1", "transcript_path": None, "cwd": str(project),
            "hook_event_name": "UserPromptSubmit", "model": "gpt-test", "permission_mode": "default",
            "prompt": prompt}


# ---------------------------------------------------------------------------
# Codex SessionStart: the resume brief
# ---------------------------------------------------------------------------


def test_codex_session_start_answers_with_codex_protocol_and_claude_brief(store, project):
    done = _process(CODEX_SESSION, store, _codex_session_payload(project))
    assert (done.returncode, done.stderr) == (0, b"")
    context = _codex_context(done.stdout, "SessionStart")

    claude = _process(CLAUDE_SESSION, store, {"session_id": "claude-s1", "cwd": str(project),
                                              "hook_event_name": "SessionStart", "source": "startup"})
    assert claude.returncode == 0
    assert context == _one_json_line(claude.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "l-port" in context  # the approved lesson is in the brief's index


@pytest.mark.parametrize("raw", [b"", b"not json", b"[1, 2]", b"\xff\xfe"])
def test_codex_session_start_with_unusable_input_still_answers_the_protocol(store, raw):
    done = _process(CODEX_SESSION, store, raw)

    assert (done.returncode, done.stderr) == (0, b"")
    answer = _one_json_line(done.stdout) if done.stdout else {}
    assert set(answer) <= CODEX_UNIVERSAL | {"hookSpecificOutput"}
    assert answer.get("continue", True) is True


# ---------------------------------------------------------------------------
# Codex UserPromptSubmit: titles of related approved memories
# ---------------------------------------------------------------------------


def test_codex_prompt_hook_answers_with_codex_protocol_and_claude_titles(store, project):
    done = _process(CODEX_PROMPT, store, _codex_prompt_payload(project, PORT_PROMPT))
    assert (done.returncode, done.stderr) == (0, b"")
    context = _codex_context(done.stdout, "UserPromptSubmit")
    # The context, and the one line shown to the user only (a shared Codex output field).
    assert set(_one_json_line(done.stdout)) == {"hookSpecificOutput", "systemMessage"}

    claude = _process(CLAUDE_PROMPT, store, {"session_id": "claude-p1", "cwd": str(project),
                                             "hook_event_name": "UserPromptSubmit", "prompt": PORT_PROMPT})
    assert claude.returncode == 0
    assert context == _one_json_line(claude.stdout)["hookSpecificOutput"]["additionalContext"]
    assert f"- [approved] lesson l-port: {PORT_TITLE}" in context.splitlines()


def test_codex_prompt_hook_says_nothing_for_an_unrelated_prompt(store, project):
    done = _process(CODEX_PROMPT, store, _codex_prompt_payload(
        project, "paginate() in utils.py returns one item too many per page."))

    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


def test_codex_prompt_hook_names_an_entry_once_per_session(store, project):
    first = _process(CODEX_PROMPT, store, _codex_prompt_payload(project, PORT_PROMPT, "codex-once"))
    again = _process(CODEX_PROMPT, store, _codex_prompt_payload(project, PORT_PROMPT, "codex-once"))

    assert first.stdout and (again.returncode, again.stdout, again.stderr) == (0, b"", b"")


# ---------------------------------------------------------------------------
# Cursor sessionStart: the resume brief in additional_context
# ---------------------------------------------------------------------------


def test_cursor_session_start_puts_the_claude_brief_in_additional_context(store, project):
    done = _process(CURSOR_SESSION, store, {
        "conversation_id": "c-1", "generation_id": "g-1", "hook_event_name": "sessionStart",
        "session_id": "c-1", "is_background_agent": False, "composer_mode": "agent",
        "workspace_roots": [str(project)]})
    assert (done.returncode, done.stderr) == (0, b"")
    answer = _one_json_line(done.stdout)
    assert isinstance(answer["additional_context"], str)

    claude = _process(CLAUDE_SESSION, store, {"session_id": "claude-s2", "cwd": str(project)})
    assert answer["additional_context"] == \
        _one_json_line(claude.stdout)["hookSpecificOutput"]["additionalContext"]


# ---------------------------------------------------------------------------
# off switches
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["off", "0", "false", "No", " DISABLED "])
@pytest.mark.parametrize("module", [CODEX_SESSION, CODEX_PROMPT])
def test_codex_switch_turns_both_codex_hooks_into_silent_no_ops(store, project, module, value):
    payload = (_codex_session_payload(project) if module == CODEX_SESSION
               else _codex_prompt_payload(project, PORT_PROMPT))

    done = _process(module, store, payload, {CODEX_SWITCH: value})

    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
    assert not (store / "logs").exists()  # nothing read, nothing remembered


def test_prompt_switch_also_silences_the_codex_prompt_hook(store, project):
    done = _process(CODEX_PROMPT, store, _codex_prompt_payload(project, PORT_PROMPT),
                    {prompt_recall.SWITCH_ENV: "off"})

    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


def test_codex_switch_leaves_claude_code_hooks_alone(store, project):
    done = _process(CLAUDE_PROMPT, store, {"session_id": "claude-on", "cwd": str(project),
                                           "prompt": PORT_PROMPT}, {CODEX_SWITCH: "off"})

    assert done.returncode == 0 and b"l-port" in done.stdout


def test_cursor_switch_answers_continue_without_opening_the_store(monkeypatch, capsys):
    monkeypatch.setenv(CURSOR_SWITCH, "off")
    monkeypatch.setattr(sys, "argv", ["cursor_inject_resume_brief"])
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"workspace_roots": ["/nowhere"]}'))

    opened = []
    monkeypatch.setattr("piia_engram.core.Engram", lambda *args, **kwargs: opened.append(args))

    assert cursor_inject_resume_brief.main() == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"continue": True} and captured.err == ""
    assert opened == []  # switched off: the store is never opened
    assert sys.stdin.read() == '{"workspace_roots": ["/nowhere"]}'  # nor the input read


def test_cursor_switch_in_a_process(store, project):
    done = _process(CURSOR_SESSION, store, {"workspace_roots": [str(project)]}, {CURSOR_SWITCH: "off"})

    assert done.returncode == 0 and done.stderr == b""
    assert _one_json_line(done.stdout) == {"continue": True}
    assert not (store / "logs").exists()


# ---------------------------------------------------------------------------
# failures and timeouts let the session go on
# ---------------------------------------------------------------------------


def _codex_main(module_name: str):
    import importlib

    return importlib.import_module(module_name).main


@pytest.mark.parametrize("module, delegate", [
    (CODEX_SESSION, (auto_inject_resume_brief, "main")),
    (CODEX_PROMPT, (prompt_recall, "main")),
])
def test_codex_hook_failure_is_silent(monkeypatch, capsys, module, delegate):
    owner, name = delegate

    def boom(*_args, **_kwargs):
        raise RuntimeError("broken install")

    monkeypatch.setattr(owner, name, boom)
    monkeypatch.setattr(sys, "argv", [module])

    assert _codex_main(module)() == 0
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


def test_codex_session_start_timeout_answers_continue_only(store, project, monkeypatch, capsys):
    from piia_engram.core import Engram

    monkeypatch.setenv("ENGRAM_DIR", str(store))
    monkeypatch.setenv("ENGRAM_RESUME_HOOK_BUDGET_S", "1")
    monkeypatch.setattr(Engram, "get_resume_brief", lambda self, **_kw: time.sleep(5) or {"markdown": "late"})
    monkeypatch.setattr(sys, "argv", [CODEX_SESSION])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_codex_session_payload(project))))

    assert _codex_main(CODEX_SESSION)() == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"continue": True} and captured.err == ""
    assert "budget exceeded" in (store / "logs" / "hooks.log").read_text(encoding="utf-8")


def test_codex_prompt_hook_timeout_writes_nothing(store, project, monkeypatch, capsys):
    monkeypatch.setenv("ENGRAM_DIR", str(store))
    monkeypatch.setenv(prompt_recall.BUDGET_ENV, "0.1")
    monkeypatch.setattr(prompt_recall, "_read", lambda deadline: time.sleep(2))
    monkeypatch.setattr(sys, "argv", [CODEX_PROMPT])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_codex_prompt_payload(project, PORT_PROMPT))))

    assert _codex_main(CODEX_PROMPT)() == 0
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")
    assert "budget exceeded" in (store / "logs" / "hooks.log").read_text(encoding="utf-8")
