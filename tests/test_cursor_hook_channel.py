"""Setup and doctor register, check and repair Engram's Cursor sessionStart hook.

Cursor reads ``~/.cursor/hooks.json``: ``{"version": 1, "hooks": {"<event>":
[{"command": ..., "timeout": ...}]}}``. Engram adds ``sessionStart`` (resume
brief through ``additional_context``). Cursor's ``beforeSubmitPrompt`` has no
output that reaches the agent's context, so there is no per-prompt hook.
On Windows Cursor runs a hook command through PowerShell.

Every file here is synthetic: the home directory points into ``tmp_path``. The
platform, the 8.3 short path lookup and the account-wide ``ENGRAM_DIR`` are
fixed per test.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from piia_engram import setup_wizard as W  # noqa: F401  (import order: avoids a cycle)
from piia_engram import client_hooks, doctor, persistent_env
from piia_engram.hooks import _budget

PY = "/usr/bin/python3"
MODULE = "piia_engram.hooks.cursor_inject_resume_brief"


@pytest.fixture(autouse=True)
def fixed_machine(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(client_hooks, "_is_windows", lambda: False)
    monkeypatch.setattr(W, "_windows_short_path", lambda path: None)
    monkeypatch.setattr(persistent_env, "read", lambda name: None)
    monkeypatch.setenv("ENGRAM_DIR", str(home / ".engram"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "no-codex"))
    return home


@pytest.fixture
def home(fixed_machine) -> Path:
    return fixed_machine


@pytest.fixture
def backups(tmp_path) -> Path:
    root = tmp_path / "engram-data"
    root.mkdir()
    return root


def _path(home: Path) -> Path:
    return home / ".cursor" / "hooks.json"


def _read(home: Path) -> dict:
    return json.loads(_path(home).read_text(encoding="utf-8"))


def _write(home: Path, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data, indent=2)
    _path(home).write_text(text, encoding="utf-8")


def _register(**kwargs):
    kwargs.setdefault("authorized_external_write", True)
    return client_hooks.register("cursor", kwargs.pop("python", PY), **kwargs)


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------


def test_new_install_writes_the_session_start_hook_in_cursor_shape(home):
    result = _register()

    assert result.status == "written" and result.path == _path(home)
    assert result.added == ["sessionStart"]
    assert _read(home) == {"version": 1, "hooks": {"sessionStart": [
        {"command": f"{PY} -m {MODULE}", "timeout": 15}]}}


def test_no_prompt_hook_is_registered_for_cursor(home):
    _register()

    assert [spec.event for spec in client_hooks.SPECS["cursor"]] == ["sessionStart"]
    assert "beforeSubmitPrompt" not in _read(home)["hooks"]


def test_registered_timeout_is_the_one_the_hook_budgets_against():
    (spec,) = client_hooks.SPECS["cursor"]

    assert spec.timeout == _budget.HOOK_TIMEOUT_SECONDS["cursor_inject_resume_brief"]


def test_second_registration_changes_nothing(home, backups):
    assert _register(file_safety_root=backups).status == "written"
    before = _path(home).read_bytes()

    assert _register(file_safety_root=backups).status == "unchanged"
    assert _path(home).read_bytes() == before


def test_hooks_of_the_owner_are_kept_exactly(home, backups):
    own = {"command": "./hooks/session-banner.sh", "timeout": 3}
    edit = {"command": "./hooks/format.sh", "matcher": "\\.py$"}
    _write(home, {"version": 1, "hooks": {"sessionStart": [dict(own)], "afterFileEdit": [dict(edit)]}})

    assert _register(file_safety_root=backups).status == "written"

    data = _read(home)
    assert data["version"] == 1
    assert data["hooks"]["afterFileEdit"] == [edit]
    assert data["hooks"]["sessionStart"] == [own, {"command": f"{PY} -m {MODULE}", "timeout": 15}]
    copies = list((backups / "backups" / "file_safety" / "external").iterdir())
    assert len(copies) == 1  # the owner's file was backed up before the write


def test_duplicates_are_reduced_to_one(home, backups):
    current = {"command": f"{PY} -m {MODULE}", "timeout": 15}
    older = {"command": f"/old/python -m {MODULE} --env CURSOR_X=1"}
    own = {"command": "./hooks/banner.sh"}
    _write(home, {"version": 1, "hooks": {"sessionStart": [dict(older), dict(own), dict(current)]}})

    result = _register(file_safety_root=backups)

    assert result.removed == 1
    assert _read(home)["hooks"]["sessionStart"] == [own, current]


def test_windows_command_runs_under_powershell(home):
    assert _register(python=r"C:\Python314\python.exe", windows=True).status == "written"

    (hook,) = _read(home)["hooks"]["sessionStart"]
    assert hook["command"] == f"C:/Python314/python.exe -m {MODULE}"


def test_windows_quoted_interpreter_gets_the_call_operator(home, tmp_path):
    custom = tmp_path / "My Store"
    custom.mkdir()

    assert _register(python=r"C:\Program Files\Python314\python.exe", windows=True,
                     data_dir=custom).status == "written"

    (hook,) = _read(home)["hooks"]["sessionStart"]
    # PowerShell reads a quoted first word as a string; "&" runs it as a program.
    assert hook["command"] == (f'& "C:/Program Files/Python314/python.exe" -m {MODULE} '
                               f'--env "ENGRAM_DIR={custom.resolve().as_posix()}"')


def test_windows_quoted_interpreter_without_call_operator_is_repaired(home, backups, monkeypatch):
    monkeypatch.setattr(client_hooks, "_is_windows", lambda: True)
    broken = {"command": f'"C:/Program Files/Python314/python.exe" -m {MODULE}', "timeout": 15}
    _write(home, {"version": 1, "hooks": {"sessionStart": [dict(broken)]}})

    result = _register(python=r"C:\Program Files\Python314\python.exe", file_safety_root=backups)

    assert result.repaired == ["sessionStart"]
    (hook,) = _read(home)["hooks"]["sessionStart"]
    assert hook == {"command": f'& "C:/Program Files/Python314/python.exe" -m {MODULE}', "timeout": 15}


def test_custom_data_dir_travels_with_the_hook(home, tmp_path):
    custom = tmp_path / "store"
    custom.mkdir()

    _register(data_dir=custom)

    (hook,) = _read(home)["hooks"]["sessionStart"]
    assert shlex.split(hook["command"])[1:] == [
        "-m", MODULE, "--env", f"ENGRAM_DIR={custom.resolve().as_posix()}"]


def test_hook_without_the_data_dir_is_repaired_in_place(home, tmp_path, backups):
    custom = tmp_path / "store"
    custom.mkdir()
    _write(home, {"version": 1, "hooks": {"sessionStart": [{"command": f"{PY} -m {MODULE}", "timeout": 9}]}})

    result = _register(data_dir=custom, file_safety_root=backups)

    assert result.repaired == ["sessionStart"]
    (hook,) = _read(home)["hooks"]["sessionStart"]
    assert hook == {"command": f"{PY} -m {MODULE} --env ENGRAM_DIR={custom.resolve().as_posix()}",
                    "timeout": 9}


@pytest.mark.parametrize("content, reason", [
    ('{"version": 1, "hooks": {', "line 1, column"),
    ("[]", "not a JSON object"),
    ('{"hooks": {}}', "'version' is not 1"),
    ('{"version": 2, "hooks": {}}', "'version' is not 1"),
    ('{"version": true, "hooks": {}}', "'version' is not 1"),
    ('{"version": 1, "hooks": []}', "'hooks' is not an object"),
    ('{"version": 1, "hooks": {"sessionStart": {"command": "x"}}}', "sessionStart"),
    ('{"version": 1, "hooks": {"sessionStart": ["x"]}}', "sessionStart"),
])
def test_unusable_file_is_reported_and_left_byte_for_byte(home, backups, content, reason):
    _write(home, content)
    before = _path(home).read_bytes()

    result = _register(file_safety_root=backups)

    assert result.status == "unusable" and reason in result.reason
    assert _path(home).read_bytes() == before
    assert sorted(p.name for p in (home / ".cursor").iterdir()) == ["hooks.json"]
    assert not (backups / "backups").exists()


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


@pytest.fixture
def run_doctor(home, capsys, monkeypatch):
    monkeypatch.setenv("ENGRAM_TEST", "1")
    monkeypatch.setattr(W, "_find_python", lambda: PY)

    def run(*, fix: bool) -> str:
        capsys.readouterr()
        doctor._run_functional_checks(fix=fix)
        out = capsys.readouterr().out
        # up to the line of the next section (its "[..] Search mode" line cut off whole)
        return out.split("-- Codex / Cursor Hooks --")[1].split("Search mode")[0].rsplit("\n", 1)[0]

    return run


def _configure_engram(home: Path) -> None:
    """Cursor's MCP config has an Engram entry: Engram is set up for Cursor."""
    (home / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {"engram": {
        "command": PY, "args": ["-m", "piia_engram.mcp_server"]}}}), encoding="utf-8")


def test_doctor_reports_a_missing_hook_and_fix_registers_it(run_doctor, home):
    _configure_engram(home)

    out = run_doctor(fix=False)
    assert "[--] Cursor sessionStart (resume brief) hook is not registered" in out
    assert not _path(home).exists()
    assert "Codex" not in out  # no Codex on this machine

    assert "[fixed]" in run_doctor(fix=True)
    assert len(_read(home)["hooks"]["sessionStart"]) == 1
    assert "[ok] Cursor sessionStart (resume brief) hook registered" in run_doctor(fix=False)


@pytest.mark.parametrize("own_hooks", [False, True])
@pytest.mark.parametrize("fix", [False, True])
def test_doctor_leaves_a_cursor_without_engram_alone(run_doctor, home, fix, own_hooks):
    """Cursor is installed, Engram was never set up for it: one line, no hook, no file."""
    if own_hooks:
        _write(home, {"version": 1, "hooks": {"sessionStart": [{"command": "echo mine"}]}})
    before = _path(home).read_bytes() if own_hooks else None

    out = run_doctor(fix=fix)

    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 1 and "Cursor" in lines[0] and "engram setup" in lines[0]
    assert "[fixed]" not in out and "not registered" not in out
    assert (_path(home).read_bytes() if _path(home).exists() else None) == before
    assert not list((home / ".cursor").glob("hooks.json.*"))  # no temporary or backup copy either


def test_doctor_reports_duplicates_and_fix_keeps_one(run_doctor, home):
    hook = {"command": f"{PY} -m {MODULE}", "timeout": 15}
    _write(home, {"version": 1, "hooks": {"sessionStart": [dict(hook), dict(hook)]}})

    assert "[!!] Cursor sessionStart (resume brief) hook registered 2 times" in run_doctor(fix=False)

    run_doctor(fix=True)
    assert _read(home)["hooks"]["sessionStart"] == [hook]


def test_doctor_reports_a_windows_hook_powershell_cannot_start(run_doctor, home, monkeypatch):
    monkeypatch.setattr(client_hooks, "_is_windows", lambda: True)
    _write(home, {"version": 1, "hooks": {"sessionStart": [
        {"command": f'"C:/Program Files/Python314/python.exe" -m {MODULE}'}]}})

    assert "[!!] Cursor sessionStart (resume brief) hook cannot start under PowerShell" in \
        run_doctor(fix=False)


@pytest.mark.parametrize("fix", [False, True])
def test_doctor_reports_an_unusable_file_and_never_writes_it(run_doctor, home, fix):
    _configure_engram(home)
    _write(home, '{"version": 3, "hooks": {}}')
    before = _path(home).read_bytes()

    out = run_doctor(fix=fix)

    assert out.count("[!!] Cursor hooks file cannot be used") == 1
    assert "'version' is not 1" in out and "[fixed]" not in out
    assert _path(home).read_bytes() == before


# ---------------------------------------------------------------------------
# setup
# ---------------------------------------------------------------------------


def test_setup_registers_the_cursor_hook(home, tmp_path, monkeypatch):
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    tool = {"id": "cursor", "name": "Cursor", "config_path": home / ".cursor" / "mcp.json",
            "format": "json", "server_key": "mcpServers"}
    monkeypatch.setattr(W, "_write_tool_mcp_config", lambda *args, **kwargs: None)

    W._apply_external_configs([tool], PY, "", str(chosen))

    (hook,) = _read(home)["hooks"]["sessionStart"]
    assert hook["command"] == f"{PY} -m {MODULE} --env ENGRAM_DIR={chosen.resolve().as_posix()}"


def test_setup_leaves_an_unusable_cursor_file_alone(home, tmp_path, monkeypatch, capsys):
    _write(home, "{ not json")
    tool = {"id": "cursor", "name": "Cursor", "config_path": home / ".cursor" / "mcp.json",
            "format": "json", "server_key": "mcpServers"}
    monkeypatch.setattr(W, "_write_tool_mcp_config", lambda *args, **kwargs: None)

    W._apply_external_configs([tool], PY, "", str(tmp_path / "chosen"))

    assert _path(home).read_text(encoding="utf-8") == "{ not json"
    assert str(_path(home)) in capsys.readouterr().out
