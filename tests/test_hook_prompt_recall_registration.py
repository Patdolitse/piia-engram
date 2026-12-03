"""Setup and doctor register, check and repair the per-prompt hook like the other four.

Every ``settings.json`` here is synthetic: ``CLAUDE_CONFIG_DIR`` and the home
directory point into a tmp dir. The platform, the ``claude`` version and the
account-wide ``ENGRAM_DIR`` are fixed per test, so the result is the same on
every machine.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from piia_engram import setup_wizard as W  # noqa: F401  (import order: avoids a cycle)
from piia_engram import claude_code_mcp, doctor, persistent_env, storage
from piia_engram.hooks import prompt_recall

EVENT = "UserPromptSubmit"
MODULE = "piia_engram.hooks.prompt_recall"
LABEL = "UserPromptSubmit (related memory titles)"
PY = "/usr/bin/python3"
WIN_PY = r"C:\Program Files\Python314\python.exe"
FAKE_CLI = "/usr/local/bin/claude"


@pytest.fixture(autouse=True)
def fixed_machine(tmp_path, monkeypatch):
    """A POSIX shell, no ``claude`` on PATH, no account-wide ENGRAM_DIR."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(W, "_hook_shell_is_git_bash", lambda: False)
    monkeypatch.setattr(persistent_env, "read", lambda name: None)
    monkeypatch.setattr(claude_code_mcp, "_VERSION_CACHE", {})
    monkeypatch.setattr(claude_code_mcp, "cli_path", lambda: None)
    monkeypatch.setenv("ENGRAM_DIR", str(home / ".engram"))
    return home


@pytest.fixture
def home(fixed_machine) -> Path:
    return fixed_machine


@pytest.fixture
def claude_config(tmp_path, monkeypatch) -> Path:
    config = tmp_path / "claude-config"
    config.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    return config


@pytest.fixture
def windows_with_args(monkeypatch):
    """Windows with a Claude Code new enough to start a hook from command + args."""
    monkeypatch.setattr(W, "_hook_shell_is_git_bash", lambda: True)
    monkeypatch.setattr(claude_code_mcp, "cli_path", lambda: FAKE_CLI)
    monkeypatch.setattr(
        claude_code_mcp, "run_cli",
        lambda argv, timeout=None: subprocess.CompletedProcess(argv, 0, stdout="2.1.302 (Claude Code)", stderr=""),
    )


def _read(config: Path) -> dict:
    return json.loads((config / "settings.json").read_text(encoding="utf-8"))


def _write(config: Path, settings: dict) -> None:
    (config / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")


def _hooks(settings: dict, event: str = EVENT) -> list[dict]:
    return [hook for group in settings.get("hooks", {}).get(event, [])
            for hook in group.get("hooks", [])]


def _inject(**kwargs):
    kwargs.setdefault("authorized_external_write", True)
    return W._inject_claude_code_userpromptsubmit_hook(kwargs.pop("python", PY), **kwargs)


def _argv(hook: dict) -> list[str]:
    if isinstance(hook.get("args"), list):
        return list(hook["args"])
    return shlex.split(hook["command"])[1:]


def _root_in_hook_process(hook: dict, monkeypatch) -> Path:
    """The store a hook process opens when Claude Code has no ENGRAM_DIR of its own."""
    monkeypatch.setenv("ENGRAM_DIR", "recorded-for-restore")
    monkeypatch.delenv("ENGRAM_DIR")
    prompt_recall._apply_argv_env(_argv(hook))
    return storage._engram_root()


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------


def test_new_install_registers_one_synchronous_hook(home, claude_config):
    assert _inject() == str(claude_config / "settings.json")

    (hook,) = _hooks(_read(claude_config))
    assert hook["type"] == "command"
    assert hook["command"] == f"{PY} -m {MODULE}"
    assert "args" not in hook
    assert "async" not in hook  # the prompt waits for the answer
    assert hook["timeout"] == prompt_recall.HOOK_TIMEOUT_SECONDS == 5
    assert hook["statusMessage"]


def test_windows_registers_command_and_args(home, claude_config, windows_with_args):
    assert _inject(python=WIN_PY)

    (hook,) = _hooks(_read(claude_config))
    assert hook["command"] == WIN_PY
    assert hook["args"] == ["-m", MODULE]


def test_windows_without_a_known_claude_version_keeps_one_command_string(home, claude_config, monkeypatch):
    monkeypatch.setattr(W, "_hook_shell_is_git_bash", lambda: True)

    assert _inject(python=r"C:\Python314\python.exe")

    (hook,) = _hooks(_read(claude_config))
    assert "args" not in hook
    assert hook["command"] == f"C:/Python314/python.exe -m {MODULE}"


def test_second_registration_changes_nothing(home, claude_config):
    assert _inject()
    before = (claude_config / "settings.json").read_bytes()

    assert _inject() is None
    assert _inject(force_rewrite=True) is None

    assert (claude_config / "settings.json").read_bytes() == before


def test_other_hooks_of_the_owner_are_kept(home, claude_config):
    own = {"type": "command", "command": "my-prompt-logger.sh"}
    stop = {"type": "command", "command": "notify-send done"}
    _write(claude_config, {"model": "opus", "hooks": {
        EVENT: [{"hooks": [dict(own)]}], "Stop": [{"hooks": [dict(stop)]}]}})

    assert _inject()

    settings = _read(claude_config)
    assert settings["model"] == "opus"
    assert _hooks(settings, "Stop") == [stop]
    assert _hooks(settings) == [own, {
        "type": "command", "command": f"{PY} -m {MODULE}", "timeout": 5,
        "statusMessage": _hooks(settings)[1]["statusMessage"]}]


def test_the_other_four_hooks_do_not_count_as_this_one(home, claude_config):
    for injector in (W._inject_claude_code_hook, W._inject_claude_code_precompact_hook,
                     W._inject_claude_code_sessionstart_hook, W._inject_claude_code_postcompact_hook):
        assert injector(PY, authorized_external_write=True)
    assert _hooks(_read(claude_config)) == []

    assert _inject()

    settings = _read(claude_config)
    assert sorted(settings["hooks"]) == sorted(
        ["Stop", "PreCompact", "SessionStart", "PostCompact", EVENT])
    assert all(len(_hooks(settings, event)) == 1 for event in settings["hooks"])


def test_stale_hook_is_rewritten_in_place_on_request(home, claude_config):
    stale = {"type": "command", "command": f"/old/venv/bin/python -m {MODULE}", "timeout": 30,
             "statusMessage": "old"}
    _write(claude_config, {"hooks": {EVENT: [{"hooks": [stale]}]}})

    assert _inject() is None  # setup leaves a hook that can run
    assert _hooks(_read(claude_config)) == [stale]

    assert _inject(force_rewrite=True)
    (hook,) = _hooks(_read(claude_config))
    assert hook["command"] == f"{PY} -m {MODULE}"
    assert hook["timeout"] == 5 and hook["statusMessage"] != "old"


def test_bare_backslash_hook_is_repaired_even_without_force(home, claude_config, monkeypatch):
    monkeypatch.setattr(W, "_hook_shell_is_git_bash", lambda: True)
    broken = {"type": "command", "command": rf"C:\Python314\python.exe -m {MODULE}"}
    _write(claude_config, {"hooks": {EVENT: [{"hooks": [broken]}]}})

    assert _inject(python=r"C:\Python314\python.exe")

    (hook,) = _hooks(_read(claude_config))
    assert hook["command"] == f"C:/Python314/python.exe -m {MODULE}"


def test_duplicates_are_reduced_to_one(home, claude_config):
    current = {"type": "command", "command": f"{PY} -m {MODULE}", "timeout": 5}
    other = {"type": "command", "command": f"/other/python -m {MODULE}"}
    own = {"type": "command", "command": "my-prompt-logger.sh"}
    _write(claude_config, {"hooks": {EVENT: [
        {"hooks": [dict(other), dict(own)]}, {"hooks": [dict(current)]}]}})

    assert _inject(force_rewrite=True)

    assert _hooks(_read(claude_config)) == [own, current]


# ---------------------------------------------------------------------------
# data directory
# ---------------------------------------------------------------------------


def test_custom_data_dir_travels_with_the_hook(home, claude_config, tmp_path, monkeypatch):
    custom = tmp_path / "My Data" / "engram"
    custom.mkdir(parents=True)

    assert _inject(file_safety_root=custom)

    (hook,) = _hooks(_read(claude_config))
    assert _argv(hook) == ["-m", MODULE, "--env", f"ENGRAM_DIR={custom.resolve().as_posix()}"]
    assert _root_in_hook_process(hook, monkeypatch) == custom.resolve()


def test_custom_data_dir_in_args_form(home, claude_config, tmp_path, windows_with_args):
    custom = tmp_path / "store"
    custom.mkdir()

    assert _inject(python=WIN_PY, data_dir=custom)

    (hook,) = _hooks(_read(claude_config))
    assert hook["args"] == ["-m", MODULE, "--env", f"ENGRAM_DIR={custom.resolve().as_posix()}"]


def test_default_data_dir_adds_nothing(home, claude_config):
    default = home / ".engram"
    default.mkdir()

    assert _inject(file_safety_root=default)

    (hook,) = _hooks(_read(claude_config))
    assert hook["command"] == f"{PY} -m {MODULE}"


def test_hook_without_the_data_dir_is_repaired_by_setup(home, claude_config, tmp_path):
    custom = tmp_path / "store"
    custom.mkdir()
    _write(claude_config, {"hooks": {EVENT: [{"hooks": [
        {"type": "command", "command": f"{PY} -m {MODULE}"}]}]}})

    assert _inject(file_safety_root=custom)

    (hook,) = _hooks(_read(claude_config))
    assert hook["command"].endswith(f"--env ENGRAM_DIR={custom.resolve().as_posix()}")


# ---------------------------------------------------------------------------
# setup, doctor, server start
# ---------------------------------------------------------------------------


def test_setup_registers_all_five_hooks(home, claude_config, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(W, "_register_claude_code", lambda *_a, **_k: SimpleNamespace(
        registered=True, status="registered", detail=""))
    monkeypatch.setattr(W, "_offer_claude_legacy_cleanup", lambda *_a, **_k: None)
    monkeypatch.setattr(W, "_inject_instruction_snippet", lambda *_a, **_k: "snippet")
    store = tmp_path / "store"
    store.mkdir()
    tool = {"id": "claude_code", "name": "Claude Code", "register_via": "claude_cli"}

    success, failed, manual = W._apply_external_configs([tool], PY, "piia_engram.mcp_server", str(store))

    assert (success, failed, manual) == (["Claude Code"], [], [])
    settings = _read(claude_config)
    assert sorted(settings["hooks"]) == sorted(
        ["Stop", "PreCompact", "SessionStart", "PostCompact", EVENT])
    (hook,) = _hooks(settings)
    assert _argv(hook) == ["-m", MODULE, "--env", f"ENGRAM_DIR={store.resolve().as_posix()}"]
    assert EVENT in capsys.readouterr().out


class TestDoctor:
    @pytest.fixture
    def run_doctor(self, home, claude_config, tmp_path, monkeypatch, capsys):
        custom = tmp_path / "engram-root"
        monkeypatch.setenv("ENGRAM_TEST", "1")
        monkeypatch.setattr(W, "_find_python", lambda: PY)

        def run(*, fix: bool) -> str:
            monkeypatch.setenv("ENGRAM_DIR", str(custom))
            capsys.readouterr()
            doctor._run_functional_checks(fix=fix)
            return capsys.readouterr().out

        run.custom = custom
        return run

    def test_missing_hook_is_reported_then_registered(self, run_doctor, claude_config, monkeypatch):
        out = run_doctor(fix=False)
        assert f"[--] No Engram {LABEL} hook in Claude Code settings" in out
        assert f"to register the {LABEL} hook" in out
        assert not (claude_config / "settings.json").exists()

        out = run_doctor(fix=True)
        assert f"[fixed] {LABEL} hook registered" in out
        (hook,) = _hooks(_read(claude_config))
        assert _root_in_hook_process(hook, monkeypatch) == run_doctor.custom.resolve()

        out = run_doctor(fix=False)
        assert f"[ok] {LABEL} hook registered" in out

    def test_hook_without_the_data_dir_is_flagged_then_fixed(self, run_doctor, claude_config, monkeypatch):
        _write(claude_config, {"hooks": {EVENT: [{"hooks": [
            {"type": "command", "command": f"{PY} -m {MODULE}"}]}]}})

        out = run_doctor(fix=False)
        assert f"[!!] {LABEL} hook does not name the data directory" in out
        assert f"[ok] {LABEL} hook registered" not in out

        out = run_doctor(fix=True)
        assert f"[fixed] {LABEL} hook rewritten in place" in out
        (hook,) = _hooks(_read(claude_config))
        assert _root_in_hook_process(hook, monkeypatch) == run_doctor.custom.resolve()

    def test_duplicates_are_flagged_then_reduced(self, run_doctor, claude_config):
        named = f"{PY} -m {MODULE} --env ENGRAM_DIR={run_doctor.custom.resolve().as_posix()}"
        _write(claude_config, {"hooks": {EVENT: [
            {"hooks": [{"type": "command", "command": named}]},
            {"hooks": [{"type": "command", "command": named}]}]}})

        out = run_doctor(fix=False)
        assert f"[!!] {LABEL} hook registered 2 times" in out

        out = run_doctor(fix=True)
        assert f"[fixed] {LABEL} hook: one registration kept, 1 duplicate registration(s) removed" in out
        assert len(_hooks(_read(claude_config))) == 1


def test_config_report_lists_the_hook(home, claude_config):
    rows = {row["event"]: row for row in doctor._claude_hook_rows(home)}
    assert rows[EVENT]["label"] == LABEL and rows[EVENT]["registered"] is False

    assert _inject()

    rows = {row["event"]: row for row in doctor._claude_hook_rows(home)}
    assert rows[EVENT]["registered"] is True


def test_server_start_check_covers_the_hook(home, claude_config, tmp_path):
    custom = tmp_path / "store"
    custom.mkdir()
    assert _inject()
    assert W.claude_hook_problems(data_dir=home / ".engram") == []

    assert W.claude_hook_problems(data_dir=custom) == [EVENT]
