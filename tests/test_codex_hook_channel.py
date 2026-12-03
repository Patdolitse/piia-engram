"""Setup and doctor register, check and repair Engram's two Codex hooks.

Codex reads ``hooks.json`` in its home directory (``$CODEX_HOME``, else
``~/.codex``): ``{"hooks": {"<Event>": [{"matcher": ..., "hooks": [{"type":
"command", "command": ..., "timeout": ..., "statusMessage": ...}]}]}}``.
Engram adds ``SessionStart`` (resume brief) and ``UserPromptSubmit`` (titles of
related approved memories).

Every file here is synthetic: the home directory and ``CODEX_HOME`` point into
``tmp_path``. The platform, the 8.3 short path lookup and the account-wide
``ENGRAM_DIR`` are fixed per test, so the result is the same on every machine.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from piia_engram import setup_wizard as W  # noqa: F401  (import order: avoids a cycle)
from piia_engram import client_hooks, doctor, persistent_env, storage
from piia_engram.hooks import _budget, prompt_recall

PY = "/usr/bin/python3"
SESSION = "piia_engram.hooks.codex_session_start"
PROMPT = "piia_engram.hooks.codex_prompt_recall"


@pytest.fixture(autouse=True)
def fixed_machine(tmp_path, monkeypatch):
    """A POSIX machine, no account-wide ENGRAM_DIR, Codex home under tmp."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(client_hooks, "_is_windows", lambda: False)
    monkeypatch.setattr(W, "_windows_short_path", lambda path: None)
    monkeypatch.setattr(persistent_env, "read", lambda name: None)
    monkeypatch.setenv("ENGRAM_DIR", str(home / ".engram"))
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    return home


@pytest.fixture
def home(fixed_machine) -> Path:
    return fixed_machine


@pytest.fixture
def codex_home(tmp_path) -> Path:
    return tmp_path / "codex-home"


@pytest.fixture
def backups(tmp_path) -> Path:
    root = tmp_path / "engram-data"
    root.mkdir()
    return root


def _path(codex_home: Path) -> Path:
    return codex_home / "hooks.json"


def _read(codex_home: Path) -> dict:
    return json.loads(_path(codex_home).read_text(encoding="utf-8"))


def _write(codex_home: Path, data) -> None:
    text = data if isinstance(data, str) else json.dumps(data, indent=2)
    _path(codex_home).write_text(text, encoding="utf-8")


def _handlers(data: dict, event: str) -> list[dict]:
    return [hook for group in data.get("hooks", {}).get(event, []) for hook in group.get("hooks", [])]


def _register(**kwargs):
    kwargs.setdefault("authorized_external_write", True)
    return client_hooks.register("codex", kwargs.pop("python", PY), **kwargs)


def _argv(hook: dict) -> list[str]:
    return shlex.split(hook["command"])[1:]


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------


def test_new_install_writes_both_hooks_in_codex_shape(home, codex_home):
    result = _register()

    assert result.status == "written" and result.path == _path(codex_home)
    assert sorted(result.added) == ["SessionStart", "UserPromptSubmit"]
    data = _read(codex_home)
    assert set(data) == {"hooks"}
    assert sorted(data["hooks"]) == ["SessionStart", "UserPromptSubmit"]
    for event, module, timeout in (("SessionStart", SESSION, 15), ("UserPromptSubmit", PROMPT, 5)):
        (group,) = data["hooks"][event]
        assert set(group) == {"hooks"}  # no matcher: every session source / every prompt
        (hook,) = group["hooks"]
        assert hook == {"type": "command", "command": f"{PY} -m {module}", "timeout": timeout,
                        "statusMessage": hook["statusMessage"]}
        assert hook["statusMessage"]


def test_registered_timeouts_are_the_ones_the_hooks_budget_against():
    timeouts = {spec.event: spec.timeout for spec in client_hooks.SPECS["codex"]}

    assert timeouts["SessionStart"] == _budget.HOOK_TIMEOUT_SECONDS["auto_inject_resume_brief"]
    assert timeouts["UserPromptSubmit"] == prompt_recall.HOOK_TIMEOUT_SECONDS


def test_without_codex_home_the_file_is_in_the_home_directory(home, monkeypatch):
    monkeypatch.delenv("CODEX_HOME")

    result = _register()

    assert result.path == home / ".codex" / "hooks.json"
    assert len(_handlers(json.loads(result.path.read_text(encoding="utf-8")), "SessionStart")) == 1


def test_second_registration_changes_nothing(home, codex_home, backups):
    assert _register(file_safety_root=backups).status == "written"
    before = _path(codex_home).read_bytes()

    again = _register(file_safety_root=backups)

    assert again.status == "unchanged" and not (again.added or again.repaired or again.removed)
    assert _path(codex_home).read_bytes() == before


def test_hooks_of_the_owner_are_kept_exactly(home, codex_home, backups):
    own_start = {"matcher": "startup", "hooks": [
        {"type": "command", "command": "python3 ~/.codex/hooks/session_start.py",
         "statusMessage": "Loading notes"}]}
    own_tool = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/bin/audit-bash"}]}
    _write(codex_home, {"description": "my hooks", "hooks": {
        "SessionStart": [own_start], "PreToolUse": [own_tool]}})

    assert _register(file_safety_root=backups).status == "written"

    data = _read(codex_home)
    assert data["description"] == "my hooks"
    assert data["hooks"]["PreToolUse"] == [own_tool]
    groups = data["hooks"]["SessionStart"]
    assert groups[0] == own_start  # untouched, still first
    assert groups[1] == {"hooks": [{"type": "command", "command": f"{PY} -m {SESSION}",
                                    "timeout": 15, "statusMessage": groups[1]["hooks"][0]["statusMessage"]}]}


def test_writing_backs_up_the_owners_file_first(home, codex_home, backups):
    _write(codex_home, {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify"}]}]}})
    original = _path(codex_home).read_bytes()

    assert _register(file_safety_root=backups).status == "written"

    copies = list((backups / "backups" / "file_safety" / "external").iterdir())
    assert [copy.read_bytes() for copy in copies] == [original]


# Codex keeps the owner's trust per hook by its place in the file: removing an
# entry would move every hook after it, the owner's own included, and Codex
# would skip them until they are trusted again. Duplicates are only reported.


def test_duplicates_are_reported_and_nothing_is_written(home, codex_home, backups):
    current = {"type": "command", "command": f"{PY} -m {SESSION}", "timeout": 15}
    older = {"type": "command", "command": f"/old/venv/bin/python -m {SESSION}"}
    own = {"type": "command", "command": "echo hello"}
    prompt = {"type": "command", "command": f"{PY} -m {PROMPT}", "timeout": 5}
    _write(codex_home, {"hooks": {
        "SessionStart": [
            {"matcher": "startup", "hooks": [dict(older), dict(own)]},
            {"hooks": [dict(older)]},
            {"hooks": [dict(current)]},
            {"hooks": [dict(own)]},
        ],
        "UserPromptSubmit": [{"hooks": [dict(prompt)]}],
    }})
    before = _path(codex_home).read_bytes()

    result = _register(file_safety_root=backups)

    assert result.status == "unchanged" and result.removed == 0
    assert result.duplicates == {"SessionStart": 3}
    assert _path(codex_home).read_bytes() == before
    assert not (backups / "backups").exists()


def test_with_duplicates_a_missing_hook_is_added_and_nothing_moves(home, codex_home, backups):
    older = {"type": "command", "command": f"/old/venv/bin/python -m {SESSION}"}
    other = {"type": "command", "command": f"/opt/venv/bin/python -m {SESSION}"}
    own = {"type": "command", "command": "echo hello"}
    groups = [{"hooks": [dict(older), dict(own)]}, {"hooks": [dict(other)]}, {"hooks": [dict(own)]}]
    _write(codex_home, {"hooks": {"SessionStart": groups}})

    result = _register(file_safety_root=backups)

    assert result.status == "written" and result.added == ["UserPromptSubmit"]
    assert result.removed == 0 and result.repaired == [] and result.duplicates == {"SessionStart": 2}
    data = _read(codex_home)
    assert data["hooks"]["SessionStart"] == groups  # every entry where it was
    assert len(_handlers(data, "UserPromptSubmit")) == 1


def test_with_duplicates_a_hook_without_the_data_dir_is_repaired_in_place(home, codex_home, tmp_path):
    custom = tmp_path / "store"
    custom.mkdir()
    first = {"type": "command", "command": f"{PY} -m {SESSION}", "timeout": 15}
    second = {"type": "command", "command": f"/old/venv/bin/python -m {SESSION}"}
    own = {"type": "command", "command": "echo hello"}
    _write(codex_home, {"hooks": {"SessionStart": [
        {"hooks": [dict(first), dict(own)]}, {"hooks": [dict(second)]}, {"hooks": [dict(own)]}]}})

    result = _register(data_dir=custom, file_safety_root=custom)

    assert result.repaired == ["SessionStart"] and result.removed == 0
    assert result.duplicates == {"SessionStart": 2}
    groups = _read(codex_home)["hooks"]["SessionStart"]
    assert [group["hooks"][1:] for group in groups] == [[own], [], []]
    assert groups[0]["hooks"][0]["command"] == \
        f"{PY} -m {SESSION} --env ENGRAM_DIR={custom.resolve().as_posix()}"
    assert groups[1:] == [{"hooks": [second]}, {"hooks": [own]}]


def test_a_working_hook_of_another_interpreter_is_left_alone(home, codex_home, backups):
    """Codex asks the owner to trust every changed hook again: a hook that runs stays as it is."""
    other = {"type": "command", "command": f"/opt/venv/bin/python -m {SESSION}", "timeout": 30}
    _write(codex_home, {"hooks": {"SessionStart": [{"hooks": [dict(other)]}]}})

    result = _register(file_safety_root=backups)

    assert "SessionStart" not in result.added + result.repaired
    assert _handlers(_read(codex_home), "SessionStart") == [other]


def test_claude_code_modules_registered_by_hand_count_as_engrams(home, codex_home, backups):
    by_hand = {"type": "command", "command": f"{PY} -m piia_engram.hooks.auto_inject_resume_brief"}
    prompt = {"type": "command", "command": f"{PY} -m piia_engram.hooks.prompt_recall"}
    _write(codex_home, {"hooks": {"SessionStart": [{"hooks": [dict(by_hand)]}],
                                  "UserPromptSubmit": [{"hooks": [dict(prompt)]}]}})

    result = _register(file_safety_root=backups)

    assert result.status == "unchanged"  # no second brief, no second list of titles


def test_windows_command_runs_in_cmd_powershell_and_bash(home, codex_home):
    result = _register(python=r"C:\Python314\python.exe", windows=True)

    assert result.status == "written"
    (hook,) = _handlers(_read(codex_home), "SessionStart")
    assert hook["command"] == f"C:/Python314/python.exe -m {SESSION}"
    assert "args" not in hook  # Codex documents a command string only


def test_windows_interpreter_with_a_space_uses_the_short_path(home, codex_home, monkeypatch):
    monkeypatch.setattr(client_hooks, "_is_windows", lambda: True)
    monkeypatch.setattr(W, "_windows_short_path", lambda path: r"C:\PROGRA~1\Python314\python.exe")

    assert _register(python=r"C:\Program Files\Python314\python.exe").status == "written"

    (hook,) = _handlers(_read(codex_home), "UserPromptSubmit")
    assert hook["command"] == f"C:/PROGRA~1/Python314/python.exe -m {PROMPT}"


# ---------------------------------------------------------------------------
# data directory
# ---------------------------------------------------------------------------


def test_custom_data_dir_travels_with_each_hook(home, codex_home, tmp_path, monkeypatch):
    custom = tmp_path / "My Data" / "engram"
    custom.mkdir(parents=True)

    assert _register(data_dir=custom, file_safety_root=custom).status == "written"

    data = _read(codex_home)
    for event, module in (("SessionStart", SESSION), ("UserPromptSubmit", PROMPT)):
        (hook,) = _handlers(data, event)
        assert _argv(hook) == ["-m", module, "--env", f"ENGRAM_DIR={custom.resolve().as_posix()}"]
        # The store a hook process opens when Codex has no ENGRAM_DIR of its own.
        monkeypatch.setenv("ENGRAM_DIR", "recorded-for-restore")
        monkeypatch.delenv("ENGRAM_DIR")
        prompt_recall._apply_argv_env(_argv(hook))
        assert storage._engram_root() == custom.resolve()


def test_default_data_dir_adds_nothing(home, codex_home):
    default = home / ".engram"
    default.mkdir()

    assert _register(data_dir=default, file_safety_root=default).status == "written"

    assert _handlers(_read(codex_home), "SessionStart")[0]["command"] == f"{PY} -m {SESSION}"


def test_hook_without_the_data_dir_is_repaired_in_place(home, codex_home, tmp_path):
    custom = tmp_path / "store"
    custom.mkdir()
    stale = {"type": "command", "command": f"{PY} -m {SESSION}", "timeout": 15, "statusMessage": "mine"}
    _write(codex_home, {"hooks": {"SessionStart": [{"matcher": "startup|resume", "hooks": [dict(stale)]}]}})

    result = _register(data_dir=custom, file_safety_root=custom)

    assert result.repaired == ["SessionStart"]
    (group,) = _read(codex_home)["hooks"]["SessionStart"]
    assert group["matcher"] == "startup|resume"
    (hook,) = group["hooks"]
    assert hook["command"] == f"{PY} -m {SESSION} --env ENGRAM_DIR={custom.resolve().as_posix()}"
    assert hook["statusMessage"] == "mine" and hook["timeout"] == 15


# ---------------------------------------------------------------------------
# a file Engram cannot read is reported and never written
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("content, reason", [
    ('{"hooks": {"SessionStart": [', "line 1, column"),
    ('{\n  "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "C:\\Users\\x"}]}]}\n}\n',
     "line 2, column"),
    ("[]", "not a JSON object"),
    ('{"hooks": [], "version": 1}', "top-level key"),
    ('{"hooks": []}', "'hooks' is not an object"),
    ('{"hooks": {"SessionStart": {"hooks": []}}}', "SessionStart"),
    ('{"hooks": {"SessionStart": [{"hooks": "echo"}]}}', "SessionStart"),
])
def test_unusable_file_is_reported_and_left_byte_for_byte(home, codex_home, backups, content, reason):
    _write(codex_home, content)
    before = _path(codex_home).read_bytes()

    result = _register(file_safety_root=backups)

    assert result.status == "unusable" and reason in result.reason
    assert _path(codex_home).read_bytes() == before
    assert sorted(p.name for p in codex_home.iterdir()) == ["hooks.json"]
    assert not (backups / "backups").exists()


def test_inline_hooks_in_config_toml_are_reported_not_doubled(home, codex_home):
    (codex_home / "config.toml").write_text(
        '[[hooks.SessionStart]]\n[[hooks.SessionStart.hooks]]\ntype = "command"\ncommand = "echo hi"\n',
        encoding="utf-8")

    result = _register()

    assert result.status == "inline"
    assert not _path(codex_home).exists()


def test_trust_state_in_config_toml_is_not_inline_hooks(home, codex_home):
    (codex_home / "config.toml").write_text(
        '[hooks.state."x"]\ntrusted_hash = "abc"\n', encoding="utf-8")

    assert _register().status == "written"


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


@pytest.fixture
def run_doctor(home, capsys, monkeypatch):
    monkeypatch.setenv("ENGRAM_TEST", "1")
    monkeypatch.setattr(W, "_find_python", lambda: PY)
    # Only Codex here: doctor --fix writes Cursor's rules folder in an earlier section.
    monkeypatch.setattr(client_hooks, "CLIENTS", ("codex",))

    def run(*, fix: bool) -> str:
        capsys.readouterr()
        doctor._run_functional_checks(fix=fix)
        out = capsys.readouterr().out
        # up to the line of the next section (its "[..] Search mode" line cut off whole)
        return out.split("-- Codex / Cursor Hooks --")[1].split("Search mode")[0].rsplit("\n", 1)[0]

    return run


#: Codex's MCP config with an Engram entry: Engram is set up for Codex.
ENGRAM_ENTRY = '[mcp_servers.engram]\ncommand = "python"\nargs = ["-m", "piia_engram.mcp_server"]\n'


def _configure_engram(directory: Path, extra: str = "") -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.toml").write_text(extra + ENGRAM_ENTRY, encoding="utf-8")


@pytest.mark.parametrize("configured_in", ["codex_home", "home"])
def test_doctor_reports_missing_hooks_and_fix_registers_them(run_doctor, home, codex_home, configured_in):
    # setup writes the Engram entry to ~/.codex/config.toml; Codex reads $CODEX_HOME's
    _configure_engram(codex_home if configured_in == "codex_home" else home / ".codex")

    out = run_doctor(fix=False)
    assert "[--] Codex SessionStart (resume brief) hook is not registered" in out
    assert "[--] Codex UserPromptSubmit (related memory titles) hook is not registered" in out
    assert "engram doctor --fix" in out
    assert not _path(codex_home).exists()

    fixed = run_doctor(fix=True)
    assert "[fixed]" in fixed and "/hooks" in fixed  # Codex asks the owner to trust them
    assert len(_handlers(_read(codex_home), "SessionStart")) == 1

    assert "[ok] Codex SessionStart (resume brief) hook registered" in run_doctor(fix=False)


@pytest.mark.parametrize("config", ["", '[mcp_servers.other]\ncommand = "other-server"\n'])
@pytest.mark.parametrize("fix", [False, True])
def test_doctor_leaves_a_codex_without_engram_alone(run_doctor, codex_home, fix, config):
    """Codex is installed, Engram was never set up for it: one line, no hook, no file."""
    if config:
        (codex_home / "config.toml").write_text(config, encoding="utf-8")
    before = sorted((p.name, p.read_bytes()) for p in codex_home.iterdir())

    out = run_doctor(fix=fix)

    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 1 and "Codex" in lines[0] and "engram setup" in lines[0]
    assert "[fixed]" not in out and "not registered" not in out
    assert sorted((p.name, p.read_bytes()) for p in codex_home.iterdir()) == before


def test_doctor_reports_duplicates_and_fix_leaves_them_in_place(run_doctor, codex_home):
    hook = {"type": "command", "command": f"{PY} -m {SESSION}", "timeout": 15}
    own = {"type": "command", "command": "echo mine"}
    prompt = {"type": "command", "command": f"{PY} -m {PROMPT}", "timeout": 5}
    _write(codex_home, {"hooks": {
        "SessionStart": [{"hooks": [dict(hook)]}, {"hooks": [dict(hook)]}, {"hooks": [dict(own)]}],
        "UserPromptSubmit": [{"hooks": [dict(prompt)]}]}})
    before = _path(codex_home).read_bytes()

    assert "[!!] Codex SessionStart (resume brief) hook registered 2 times" in run_doctor(fix=False)

    fixed = run_doctor(fix=True)

    assert "[!!] Codex SessionStart (resume brief) hook registered 2 times" in fixed
    assert "[fixed]" not in fixed and str(_path(codex_home)) in fixed  # where to remove them by hand
    assert _path(codex_home).read_bytes() == before


def test_doctor_reports_a_hook_that_opens_another_store(run_doctor, codex_home, tmp_path, monkeypatch):
    custom = tmp_path / "custom-store"
    custom.mkdir()
    monkeypatch.setenv("ENGRAM_DIR", str(custom))
    _write(codex_home, {"hooks": {"SessionStart": [{"hooks": [
        {"type": "command", "command": f"{PY} -m {SESSION}"}]}]}})

    assert "[!!] Codex SessionStart (resume brief) hook does not name the data directory" in \
        run_doctor(fix=False)

    run_doctor(fix=True)
    (hook,) = _handlers(_read(codex_home), "SessionStart")
    assert hook["command"].endswith(f"--env ENGRAM_DIR={custom.resolve().as_posix()}")


def test_doctor_follows_the_data_dir_of_codex_engram_entry(run_doctor, codex_home, tmp_path):
    entry_dir = tmp_path / "entry-store"
    entry_dir.mkdir()
    (codex_home / "config.toml").write_text(
        '[mcp_servers.engram]\ncommand = "python"\nargs = ["-m", "piia_engram.mcp_server"]\n'
        f'[mcp_servers.engram.env]\nENGRAM_DIR = "{entry_dir.as_posix()}"\n', encoding="utf-8")

    run_doctor(fix=True)

    (hook,) = _handlers(_read(codex_home), "UserPromptSubmit")
    assert hook["command"].endswith(f"--env ENGRAM_DIR={entry_dir.resolve().as_posix()}")


@pytest.mark.parametrize("fix", [False, True])
def test_doctor_reports_an_unusable_file_and_never_writes_it(run_doctor, codex_home, fix):
    _configure_engram(codex_home)
    _write(codex_home, '{"hooks": ')
    before = _path(codex_home).read_bytes()

    out = run_doctor(fix=fix)

    assert out.count("[!!] Codex hooks file cannot be used") == 1
    assert str(_path(codex_home)) in out and "line 1, column" in out
    assert "[fixed]" not in out and "not registered" not in out
    assert _path(codex_home).read_bytes() == before


def test_doctor_reports_hooks_switched_off_in_codex_config(run_doctor, codex_home):
    _configure_engram(codex_home, "[features]\nhooks = false\n")

    assert "[!!] Codex hooks are switched off" in run_doctor(fix=False)


def test_doctor_reports_inline_hooks(run_doctor, codex_home):
    _configure_engram(
        codex_home, '[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ntype = "command"\ncommand = "echo bye"\n')

    out = run_doctor(fix=True)

    assert "config.toml" in out and "[fixed]" not in out
    assert not _path(codex_home).exists()


def test_doctor_without_codex_or_cursor_says_so(run_doctor, codex_home, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(codex_home / "missing"))

    out = run_doctor(fix=True)

    assert "[info]" in out and "[fixed]" not in out
    assert not (codex_home / "missing").exists()


# ---------------------------------------------------------------------------
# setup
# ---------------------------------------------------------------------------


def test_setup_registers_codex_hooks_with_the_chosen_data_dir(home, codex_home, tmp_path, monkeypatch, capsys):
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    tool = {"id": "codex", "name": "Codex", "config_path": codex_home / "config.toml",
            "format": "toml", "server_key": "mcp_servers"}
    monkeypatch.setattr(W, "_write_tool_mcp_config", lambda *args, **kwargs: None)

    W._apply_external_configs([tool], PY, "", str(chosen))

    data = _read(codex_home)
    for event in ("SessionStart", "UserPromptSubmit"):
        (hook,) = _handlers(data, event)
        assert hook["command"].endswith(f"--env ENGRAM_DIR={chosen.resolve().as_posix()}")
    out = capsys.readouterr().out
    assert "/hooks" in out  # the owner is told Codex wants the new hooks trusted


def test_setup_without_codex_writes_no_codex_hooks(home, codex_home, tmp_path, monkeypatch):
    tool = {"id": "cursor", "name": "Cursor", "config_path": home / ".cursor" / "mcp.json",
            "format": "json", "server_key": "mcpServers"}
    monkeypatch.setattr(W, "_write_tool_mcp_config", lambda *args, **kwargs: None)

    W._apply_external_configs([tool], PY, "", str(tmp_path / "chosen"))

    assert not _path(codex_home).exists()


def test_setup_reports_codex_duplicates_and_leaves_them(home, codex_home, monkeypatch, capsys):
    hook = {"type": "command", "command": f"{PY} -m {SESSION}", "timeout": 15}
    prompt = {"type": "command", "command": f"{PY} -m {PROMPT}", "timeout": 5}
    _write(codex_home, {"hooks": {"SessionStart": [{"hooks": [dict(hook)]}, {"hooks": [dict(hook)]}],
                                  "UserPromptSubmit": [{"hooks": [dict(prompt)]}]}})
    before = _path(codex_home).read_bytes()
    tool = {"id": "codex", "name": "Codex", "config_path": codex_home / "config.toml",
            "format": "toml", "server_key": "mcp_servers"}
    monkeypatch.setattr(W, "_write_tool_mcp_config", lambda *args, **kwargs: None)
    capsys.readouterr()

    W._apply_external_configs([tool], PY, "", str(home / ".engram"))

    out = capsys.readouterr().out
    assert "SessionStart" in out and str(_path(codex_home)) in out
    assert _path(codex_home).read_bytes() == before


def test_setup_with_inline_hooks_prints_the_commands_instead(home, codex_home, tmp_path, monkeypatch, capsys):
    (codex_home / "config.toml").write_text(
        '[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ntype = "command"\ncommand = "echo bye"\n', encoding="utf-8")
    before = (codex_home / "config.toml").read_bytes()
    tool = {"id": "codex", "name": "Codex", "config_path": codex_home / "config.toml",
            "format": "toml", "server_key": "mcp_servers"}
    monkeypatch.setattr(W, "_write_tool_mcp_config", lambda *args, **kwargs: None)

    W._apply_external_configs([tool], PY, "", str(tmp_path / "chosen"))

    out = capsys.readouterr().out
    assert f"SessionStart: {PY} -m {SESSION}" in out
    assert f"UserPromptSubmit: {PY} -m {PROMPT}" in out
    assert not _path(codex_home).exists()
    assert (codex_home / "config.toml").read_bytes() == before
