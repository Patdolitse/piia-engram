"""The session-start hooks, started with the command setup registers.

Setup writes the hook command into Claude Code's ``settings.json`` and Codex's
``hooks.json``. Claude Code's session-start command carries
``--env CLAUDE_INVOKED_BY=...`` for every session, so that value says nothing
about who started the session; only a value the hook process inherits does.
Each test registers the hook the way setup does, takes the arguments from the
file setup wrote, and starts the hook as its own process with them.

Every file is synthetic: the home directory, ``CLAUDE_CONFIG_DIR``,
``CODEX_HOME`` and the store live under ``tmp_path``. No client is started and
the platform choices of the registration are fixed, so nothing on PATH is asked.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from piia_engram import setup_wizard as W  # noqa: F401  (import order: avoids a cycle)
from piia_engram import activity, client_hooks, persistent_env
from piia_engram.core import Engram

PREFIX = "◆ Engram · "
PY = "/usr/bin/python3"
TITLE = "Dev server must listen on port 4317 because the proxy owns 3000"

#: Variables of the developer's machine that would change what a hook does.
_ENV = ("ENGRAM_PRESENCE", "ENGRAM_ACTIVITY_LOG", "ENGRAM_CODEX_HOOKS", "ENGRAM_CURSOR_HOOKS",
        "ENGRAM_PROMPT_HOOK", "CLAUDE_INVOKED_BY", "ENGRAM_SECRET", "ENGRAM_APPROVAL",
        "ENGRAM_GOVERNANCE", "ENGRAM_CLIENT_TYPE", "ENGRAM_RECONCILE", "ENGRAM_DIR",
        "CLAUDE_CONFIG_DIR", "CODEX_HOME")


class Install:
    def __init__(self, home: Path, store: Path, project: Path):
        self.home, self.store, self.project = home, store, project
        self.claude = home / "claude-config"
        self.codex = home / "codex-home"
        self.lesson = ""

    def events(self) -> list[dict]:
        return activity.read_events(data_dir=self.store)


@pytest.fixture
def install(tmp_path, monkeypatch) -> Install:
    """A machine with a store outside the default place and one approved lesson."""
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    project = tmp_path / "project"
    for folder in (home, project):
        folder.mkdir()
    made = Install(home, tmp_path / "engram-data", project)
    made.claude.mkdir()
    made.codex.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(client_hooks, "_is_windows", lambda: False)
    monkeypatch.setattr(W, "_windows_short_path", lambda path: None)
    monkeypatch.setattr(persistent_env, "read", lambda name: None)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(made.claude))
    monkeypatch.setenv("CODEX_HOME", str(made.codex))
    eng = Engram(root=made.store)
    eng.update_profile({"language": "English"})  # the line below is compared in English
    lesson = eng.add_lesson({"summary": TITLE, "detail": "BODYMARK", "domain": "testing",
                             "tier": "staging"}, project_folder=str(project))
    assert eng.promote_knowledge(lesson["id"])["status"] == "promoted"
    made.lesson = lesson["id"]
    return made


def _only_hook(path: Path, event: str) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    (hook,) = [hook for group in data["hooks"][event] for hook in group["hooks"]]
    return hook


def _claude_code_argv(install: Install, exec_form: bool) -> list[str]:
    """The arguments of the SessionStart hook in the ``settings.json`` setup wrote."""
    assert W._inject_claude_code_sessionstart_hook(
        PY, file_safety_root=install.store, authorized_external_write=True)
    hook = _only_hook(install.claude / "settings.json", "SessionStart")
    if exec_form:
        assert hook["command"] == PY
        return list(hook["args"])
    return shlex.split(hook["command"])[1:]


def _codex_argv(install: Install, exec_form: bool) -> list[str]:
    """The arguments of the SessionStart hook in the ``hooks.json`` setup wrote."""
    result = client_hooks.register("codex", PY, data_dir=install.store,
                                   file_safety_root=install.store,
                                   authorized_external_write=True, windows=False)
    assert result.status == "written"
    return shlex.split(_only_hook(install.codex / "hooks.json", "SessionStart")["command"])[1:]


@pytest.fixture
def registered(install, monkeypatch, request):
    """``(argv, client)`` of one registration; Claude Code's in both forms setup writes."""
    build, exec_form, client = request.param
    # Fixed here, so the registration never asks a ``claude`` on PATH which form it reads.
    monkeypatch.setattr(W, "_claude_code_exec_hooks", lambda windows=None: exec_form)
    return build(install, exec_form), client


def _start(install: Install, argv: list[str], inherited: dict | None = None) -> dict:
    """Start the hook as the client does, in an environment that names no store."""
    assert argv[0] == "-m" and argv[1].startswith("piia_engram.hooks.")
    # The command itself names the store; without that the process would look elsewhere.
    assert f"ENGRAM_DIR={install.store.resolve().as_posix()}" in argv
    env = {key: value for key, value in os.environ.items() if key not in _ENV}
    env.update(HOME=str(install.home), USERPROFILE=str(install.home),
               ENGRAM_RESUME_HOOK_BUDGET_S="14")
    env.update(inherited or {})
    payload = {"session_id": "s-1", "cwd": str(install.project),
               "hook_event_name": "SessionStart", "source": "startup"}
    done = subprocess.run([sys.executable, *argv], input=json.dumps(payload).encode("utf-8"),
                          capture_output=True, env=env, timeout=120)
    assert (done.returncode, done.stderr) == (0, b"")
    out = done.stdout.decode("ascii").replace("\r\n", "\n")
    assert out.endswith("\n") and out.count("\n") == 1, out
    return json.loads(out)


def _params():
    return [pytest.param((build, exec_form, client), id=name) for build, exec_form, client, name in (
        (_claude_code_argv, False, "claude_code", "claude-code-command"),
        (_claude_code_argv, True, "claude_code", "claude-code-args"),
        (_codex_argv, False, "codex", "codex"))]


@pytest.mark.parametrize("registered", _params(), indirect=True)
def test_registered_session_start_shows_the_line_and_records_the_brief(install, registered):
    argv, client = registered

    answer = _start(install, argv)

    assert answer["systemMessage"] == PREFIX + "resume brief loaded: 1 lesson"
    assert install.lesson in answer["hookSpecificOutput"]["additionalContext"]
    (event,) = install.events()
    assert (event["event"], event["client"], event["session"]) == ("brief", client, "s-1")
    assert event["items"] == [install.lesson]


@pytest.mark.parametrize("registered", _params(), indirect=True)
def test_registered_session_start_in_a_session_engram_started_adds_no_line_and_no_record(
        install, registered):
    """The value the process inherits is the one that names Engram's own session."""
    argv, _client = registered

    answer = _start(install, argv, {"CLAUDE_INVOKED_BY": "engram_precompact"})

    assert set(answer) == {"continue", "hookSpecificOutput"}
    assert install.lesson in answer["hookSpecificOutput"]["additionalContext"]
    assert install.events() == []


@pytest.mark.parametrize("registered", _params(), indirect=True)
def test_registered_session_start_keeps_the_recursion_guard(install, registered):
    argv, _client = registered

    answer = _start(install, argv, {"CLAUDE_INVOKED_BY": "engram_recursive"})

    assert answer == {"continue": True}
    assert install.events() == []


@pytest.mark.parametrize("registered", _params()[:2], indirect=True)
def test_claude_code_registration_carries_the_guard_variable(registered):
    """What makes the argument unusable as a sign of who started the session."""
    argv, _client = registered

    assert "CLAUDE_INVOKED_BY=engram_session_start" in argv
