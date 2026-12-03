"""Setup, doctor and removal of the Claude Code status line setting.

Every ``settings.json`` here is synthetic: ``CLAUDE_CONFIG_DIR`` and the home
directory point into a tmp dir. The platform, the ``claude`` command and the
account-wide ``ENGRAM_DIR`` are fixed per test, so the result is the same on
every machine.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from piia_engram import setup_wizard as W  # noqa: F401  (import order: avoids a cycle)
from piia_engram import claude_code_mcp, doctor, i18n, persistent_env, statusline
from piia_engram import statusline_setup as S

#: A real interpreter, written the way a command names it on every platform.
PY = Path(sys.executable).as_posix()
SCRIPT = Path(statusline.__file__).resolve().as_posix()
WIN_PY = r"C:\Program Files\Python314\python.exe"
OWN_LINE = {"type": "command", "command": "~/.claude/my-statusline.sh", "padding": 2}


@pytest.fixture(autouse=True)
def fixed_machine(tmp_path, monkeypatch):
    """A POSIX shell, no ``claude`` on PATH, no account-wide ENGRAM_DIR, English text."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(W, "_hook_shell_is_git_bash", lambda: False)
    monkeypatch.setattr(persistent_env, "read", lambda name: None)
    monkeypatch.setattr(claude_code_mcp, "_VERSION_CACHE", {})
    monkeypatch.setattr(claude_code_mcp, "cli_path", lambda: None)
    monkeypatch.setattr(claude_code_mcp, "engram_entry_data_dir", lambda: None)
    monkeypatch.setattr(i18n, "_runtime_lang", "en")
    monkeypatch.setenv("ENGRAM_DIR", str(home / ".engram"))
    monkeypatch.delenv("ENGRAM_PRESENCE", raising=False)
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


def _path(config: Path) -> Path:
    return config / "settings.json"


def _read(config: Path) -> dict:
    return json.loads(_path(config).read_text(encoding="utf-8"))


def _write(config: Path, settings: dict) -> bytes:
    _path(config).write_text(json.dumps(settings, indent=2), encoding="utf-8")
    return _path(config).read_bytes()


def _install(**kwargs):
    return S.install(PY, authorized_external_write=True, **kwargs)


# --- the command ---------------------------------------------------------------------------


def test_command_runs_the_file_isolated(home):
    command = S.build_command(PY)
    assert shlex.split(command) == [PY, "-I", "-S", SCRIPT]


def test_command_names_a_store_outside_the_default_place(home, tmp_path):
    store = tmp_path / "elsewhere"
    store.mkdir()
    command = S.build_command(PY, data_dir=store)
    assert shlex.split(command) == [
        PY, "-I", "-S", SCRIPT, "--env", f"ENGRAM_DIR={store.resolve().as_posix()}"]


def test_default_store_adds_nothing(home):
    (home / ".engram").mkdir()
    assert "--env" not in S.build_command(PY, data_dir=home / ".engram")


def test_segment_command_ends_with_the_flag(home):
    assert shlex.split(S.build_command(PY, segment=True))[-1] == "--segment"


def test_windows_command_has_no_backslash(home, monkeypatch):
    monkeypatch.setattr(W, "_windows_short_path", lambda path: None)
    command = S.build_command(
        WIN_PY, windows=True,
        script_path=r"C:\Users\Some One\site-packages\piia_engram\statusline.py")
    assert "\\" not in command
    assert shlex.split(command) == [
        "C:/Program Files/Python314/python.exe", "-I", "-S",
        "C:/Users/Some One/site-packages/piia_engram/statusline.py"]


def test_module_form_when_the_file_is_not_on_disk(home, monkeypatch, tmp_path):
    monkeypatch.setattr(statusline, "__file__", str(tmp_path / "archive.zip" / "statusline.py"))
    assert shlex.split(S.build_command(PY)) == [PY, "-m", "piia_engram.statusline"]


# --- install ---------------------------------------------------------------------------------


def test_install_without_a_settings_file(home, claude_config):
    result = _install()
    assert result.status == "installed"
    assert _read(claude_config) == {
        "statusLine": {"type": "command", "command": S.build_command(PY)}}
    assert S.inspect().status == S.ENGRAM


def test_install_keeps_every_other_setting(home, claude_config, tmp_path):
    before = {"model": "some-model", "hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "echo mine"}]}]}, "中文键": "值"}
    original = _write(claude_config, before)
    store = tmp_path / "store"
    store.mkdir()

    result = _install(data_dir=store, file_safety_root=store)

    assert result.status == "installed"
    after = _read(claude_config)
    line = after.pop("statusLine")
    assert after == before
    assert list(_read(claude_config))[-1] == "statusLine"  # appended, order kept
    assert shlex.split(line["command"])[:4] == [PY, "-I", "-S", SCRIPT]
    backups = [p for p in store.rglob("*") if p.is_file() and p.read_bytes() == original]
    assert backups, "the settings file is backed up before it is changed"


def test_install_never_replaces_the_owners_status_line(home, claude_config):
    original = _write(claude_config, {"statusLine": dict(OWN_LINE), "model": "m"})
    result = _install()
    assert result.status == "custom"
    assert _path(claude_config).read_bytes() == original


@pytest.mark.parametrize("line", [
    {"type": "command", "command": "bash -c 'echo x; engram statusline --segment'"},
    {"type": "command", "command": f"{PY} -I -S {SCRIPT} --segment"},
    {"type": "command", "command": f"{PY} -I -S {SCRIPT} | cat"},
    {"type": "command", "command": ""},
    {"type": "other", "command": f"{PY} -I -S {SCRIPT}"},
    "a string",
    {},
], ids=["segment-in-shell", "segment-direct", "pipeline", "empty-command", "other-type",
        "not-an-object", "empty-object"])
def test_anything_that_is_not_exactly_engrams_command_is_left_alone(home, claude_config, line):
    original = _write(claude_config, {"statusLine": line})
    assert _install().status == "custom"
    assert S.remove(authorized_external_write=True).status == "custom"
    assert _path(claude_config).read_bytes() == original


def test_second_install_changes_nothing(home, claude_config):
    _install()
    first = _path(claude_config).read_bytes()
    assert _install().status == "unchanged"
    assert _path(claude_config).read_bytes() == first


@pytest.mark.parametrize("content", ["{broken", "[1, 2]", "\"text\""],
                         ids=["bad-json", "list", "string"])
def test_unusable_settings_are_left_exactly_as_they_are(home, claude_config, content):
    _path(claude_config).write_text(content, encoding="utf-8")
    assert S.inspect().status == S.UNUSABLE
    assert _install().status == S.UNUSABLE
    assert S.remove(authorized_external_write=True).status == S.UNUSABLE
    assert _path(claude_config).read_text(encoding="utf-8") == content


def test_writing_needs_authorisation_when_a_store_keeps_the_backup(home, claude_config, tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    original = _write(claude_config, {"model": "m"})
    result = S.install(PY, file_safety_root=store, authorized_external_write=False)
    assert result.status == "failed"
    assert _path(claude_config).read_bytes() == original


# --- inspect -----------------------------------------------------------------------------------


def test_inspect_absent(home, claude_config):
    assert S.inspect().status == S.ABSENT
    _write(claude_config, {"model": "m"})
    assert S.inspect().status == S.ABSENT
    _write(claude_config, {"statusLine": None})
    assert S.inspect().status == S.ABSENT


def test_inspect_custom_and_segment(home, claude_config, tmp_path):
    script = tmp_path / "my-statusline.sh"
    script.write_text("#!/bin/sh\ncat >/dev/null\necho mine\n", encoding="utf-8")
    _write(claude_config, {"statusLine": {"type": "command", "command": script.as_posix()}})
    assert S.inspect().status == S.CUSTOM

    script.write_text(
        "#!/bin/sh\ninput=$(cat)\n"
        "echo \"mine | $(echo \"$input\" | engram statusline --segment)\"\n", encoding="utf-8")
    assert S.inspect().status == S.SEGMENT

    script.write_text(f"#!/bin/sh\n{PY} -I -S {SCRIPT} --segment\n", encoding="utf-8")
    assert S.inspect().status == S.SEGMENT

    _write(claude_config, {"statusLine": {
        "type": "command", "command": f"bash {script.as_posix()} --wide"}})
    assert S.inspect().status == S.SEGMENT


@pytest.mark.parametrize("command", [
    "engram statusline",
    f"{PY} -m piia_engram.statusline",
    f"{PY} -I -S {SCRIPT}",
    f"{PY} -I -S {SCRIPT} --env ENGRAM_DIR=/some/where",
], ids=["console", "module", "file", "file-with-store"])
def test_inspect_recognises_engrams_own_forms(home, claude_config, command):
    _write(claude_config, {"statusLine": {"type": "command", "command": command}})
    assert S.inspect().status == S.ENGRAM


# --- broken, and repair --------------------------------------------------------------------


def test_missing_interpreter_is_broken_then_repaired_in_place(home, claude_config, tmp_path):
    gone = (tmp_path / "old-venv" / "bin" / "python").as_posix()
    _write(claude_config, {"statusLine": {
        "type": "command", "command": f"{gone} -I -S {SCRIPT}", "padding": 1}, "model": "m"})
    state = S.inspect()
    assert state.status == S.BROKEN and "interpreter" in state.reason

    result = _install(repair_only=True)

    assert result.status == "repaired"
    assert _read(claude_config) == {
        "statusLine": {"type": "command", "command": S.build_command(PY), "padding": 1},
        "model": "m"}
    assert S.inspect().status == S.ENGRAM


def test_missing_file_is_broken(home, claude_config, tmp_path):
    gone = (tmp_path / "old-site-packages" / "piia_engram" / "statusline.py").as_posix()
    _write(claude_config, {"statusLine": {"type": "command", "command": f"{PY} -I -S {gone}"}})
    state = S.inspect()
    assert state.status == S.BROKEN and "file" in state.reason


def test_command_that_does_not_name_the_store_is_broken(home, claude_config, tmp_path):
    store = tmp_path / "elsewhere"
    store.mkdir()
    _write(claude_config, {"statusLine": {"type": "command", "command": f"{PY} -I -S {SCRIPT}"}})
    assert S.inspect().status == S.ENGRAM  # judged against the default store
    state = S.inspect(data_dir=store)
    assert state.status == S.BROKEN and "data directory" in state.reason

    assert _install(data_dir=store, repair_only=True).status == "repaired"
    assert S.inspect(data_dir=store).status == S.ENGRAM
    assert f"ENGRAM_DIR={store.resolve().as_posix()}" in _read(claude_config)["statusLine"]["command"]


def test_bare_backslash_path_is_broken_on_windows(home, claude_config):
    _write(claude_config, {"statusLine": {
        "type": "command",
        "command": r"C:\Python314\python.exe -I -S C:\lib\piia_engram\statusline.py"}})
    state = S.inspect(windows=True)
    assert state.status == S.BROKEN and "backslash" in state.reason


def test_repair_only_never_installs(home, claude_config):
    original = _write(claude_config, {"model": "m"})
    assert _install(repair_only=True).status == S.ABSENT
    assert _path(claude_config).read_bytes() == original


# --- remove ------------------------------------------------------------------------------------


def test_remove_takes_out_engrams_line_only(home, claude_config):
    before = {"model": "m", "hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "echo mine"}]}]}}
    _write(claude_config, before)
    _install()
    assert "statusLine" in _read(claude_config)

    assert S.remove(authorized_external_write=True).status == "removed"
    assert _read(claude_config) == before


def test_remove_takes_out_a_broken_engram_line_too(home, claude_config, tmp_path):
    gone = (tmp_path / "old" / "python").as_posix()
    _write(claude_config, {"statusLine": {"type": "command", "command": f"{gone} -I -S {SCRIPT}"}})
    assert S.remove(authorized_external_write=True).status == "removed"
    assert _read(claude_config) == {}


def test_remove_leaves_the_owners_line(home, claude_config):
    original = _write(claude_config, {"statusLine": dict(OWN_LINE), "model": "m"})
    assert S.remove(authorized_external_write=True).status == "custom"
    assert _path(claude_config).read_bytes() == original


def test_remove_without_a_status_line(home, claude_config):
    assert S.remove(authorized_external_write=True).status == S.ABSENT
    assert not _path(claude_config).exists()
    original = _write(claude_config, {"model": "m"})
    assert S.remove(authorized_external_write=True).status == S.ABSENT
    assert _path(claude_config).read_bytes() == original


# --- engram setup --------------------------------------------------------------------------------


def _no_question(*_args, **_kwargs):
    raise AssertionError("setup must not ask here")


def test_setup_asks_and_installs_by_default(home, claude_config, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(W, "_prompt", lambda message, default="": asked.append(default) or default)
    S.offer_during_setup(PY, None, interactive=True)
    assert asked == ["1"]
    assert S.inspect().status == S.ENGRAM
    assert "Installed the Claude Code status line" in capsys.readouterr().out


def test_setup_respects_a_no(home, claude_config, monkeypatch, capsys):
    monkeypatch.setattr(W, "_prompt", lambda message, default="": "2")
    S.offer_during_setup(PY, None, interactive=True)
    assert not _path(claude_config).exists()
    assert "engram statusline --install" in capsys.readouterr().out


def test_setup_without_questions_installs_nothing_and_names_the_command(
        home, claude_config, monkeypatch, capsys):
    monkeypatch.setattr(W, "_prompt", _no_question)
    original = _write(claude_config, {"model": "m"})
    S.offer_during_setup(PY, None, interactive=False)
    assert _path(claude_config).read_bytes() == original
    assert "engram statusline --install" in capsys.readouterr().out


@pytest.mark.parametrize("interactive", [True, False])
def test_setup_keeps_the_owners_status_line_and_explains_the_segment(
        home, claude_config, monkeypatch, capsys, interactive):
    monkeypatch.setattr(W, "_prompt", _no_question)
    original = _write(claude_config, {"statusLine": dict(OWN_LINE)})
    S.offer_during_setup(PY, None, interactive=interactive)
    assert _path(claude_config).read_bytes() == original
    out = capsys.readouterr().out
    assert "left it as it is" in out
    assert S.build_command(PY, segment=True) in out


def test_setup_says_nothing_when_engram_is_already_there(home, claude_config, monkeypatch, capsys):
    monkeypatch.setattr(W, "_prompt", _no_question)
    _install()
    first = _path(claude_config).read_bytes()
    S.offer_during_setup(PY, None, interactive=True)
    assert _path(claude_config).read_bytes() == first
    assert capsys.readouterr().out == ""


def test_setup_repairs_engrams_broken_command_without_asking(
        home, claude_config, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(W, "_prompt", _no_question)
    gone = (tmp_path / "old" / "python").as_posix()
    _write(claude_config, {"statusLine": {"type": "command", "command": f"{gone} -I -S {SCRIPT}"}})
    S.offer_during_setup(PY, None, interactive=False)
    assert S.inspect().status == S.ENGRAM
    assert "Updated the Claude Code status line command" in capsys.readouterr().out


def test_setup_does_not_offer_when_presence_is_off(home, claude_config, monkeypatch, capsys):
    monkeypatch.setattr(W, "_prompt", _no_question)
    monkeypatch.setenv("ENGRAM_PRESENCE", "off")
    S.offer_during_setup(PY, None, interactive=True)
    assert not _path(claude_config).exists()
    assert capsys.readouterr().out == ""


def test_setup_survives_unusable_settings(home, claude_config, monkeypatch, capsys):
    monkeypatch.setattr(W, "_prompt", _no_question)
    _path(claude_config).write_text("{broken", encoding="utf-8")
    S.offer_during_setup(PY, None, interactive=True)
    assert _path(claude_config).read_text(encoding="utf-8") == "{broken"


def _apply(monkeypatch, tmp_path, *, interactive: bool):
    monkeypatch.setattr(W, "_register_claude_code", lambda *_a, **_k: SimpleNamespace(
        registered=True, status="registered", detail=""))
    monkeypatch.setattr(W, "_offer_claude_legacy_cleanup", lambda *_a, **_k: None)
    monkeypatch.setattr(W, "_inject_instruction_snippet", lambda *_a, **_k: "snippet")
    store = tmp_path / "store"
    store.mkdir()
    tool = {"id": "claude_code", "name": "Claude Code", "register_via": "claude_cli"}
    result = W._apply_external_configs(
        [tool], PY, "piia_engram.mcp_server", str(store), interactive=interactive)
    return store, result


def test_engram_setup_offers_the_status_line_after_the_hooks(
        home, claude_config, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(W, "_prompt", lambda message, default="": default)
    store, (success, failed, manual) = _apply(monkeypatch, tmp_path, interactive=True)
    assert (success, failed, manual) == (["Claude Code"], [], [])
    settings = _read(claude_config)
    assert len(settings["hooks"]) == 5
    assert shlex.split(settings["statusLine"]["command"]) == [
        PY, "-I", "-S", SCRIPT, "--env", f"ENGRAM_DIR={store.resolve().as_posix()}"]


def test_engram_setup_without_questions_leaves_the_status_line_out(
        home, claude_config, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(W, "_prompt", _no_question)
    _apply(monkeypatch, tmp_path, interactive=False)
    settings = _read(claude_config)
    assert len(settings["hooks"]) == 5
    assert "statusLine" not in settings
    assert "engram statusline --install" in capsys.readouterr().out


def test_engram_setup_keeps_the_owners_status_line(home, claude_config, tmp_path, monkeypatch):
    monkeypatch.setattr(W, "_prompt", _no_question)
    _write(claude_config, {"statusLine": dict(OWN_LINE)})
    _apply(monkeypatch, tmp_path, interactive=True)
    settings = _read(claude_config)
    assert settings["statusLine"] == OWN_LINE
    assert len(settings["hooks"]) == 5


# --- engram doctor -------------------------------------------------------------------------------


class TestDoctor:
    @pytest.fixture
    def run_doctor(self, home, claude_config, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("ENGRAM_TEST", "1")
        monkeypatch.setattr(W, "_find_python", lambda: PY)
        (home / ".engram").mkdir()

        def run(*, fix: bool) -> str:
            capsys.readouterr()
            doctor._run_functional_checks(fix=fix)
            out = capsys.readouterr().out
            assert "-- Claude Code status line --" in out
            return out.split("-- Claude Code status line --", 1)[1].split("\n  -- ", 1)[0]

        return run

    def test_not_installed_is_reported_and_never_installed_by_fix(self, run_doctor, claude_config):
        out = run_doctor(fix=False)
        assert "[--] Engram status line not installed (optional)" in out
        assert "engram statusline --install" in out

        out = run_doctor(fix=True)
        assert "[--] Engram status line not installed (optional)" in out
        assert "statusLine" not in _read(claude_config)

    def test_installed_is_reported(self, run_doctor, claude_config):
        _install()
        assert "[ok] Engram status line installed" in run_doctor(fix=False)

    def test_segment_in_the_owners_script_is_reported(self, run_doctor, claude_config, tmp_path):
        script = tmp_path / "mine.sh"
        script.write_text("engram statusline --segment\n", encoding="utf-8")
        original = _write(claude_config, {"statusLine": {
            "type": "command", "command": script.as_posix()}})
        assert "[ok] Your own status line includes the Engram segment" in run_doctor(fix=False)
        run_doctor(fix=True)
        assert _read(claude_config)["statusLine"] == json.loads(original)["statusLine"]

    def test_owners_line_without_engram_is_reported_and_kept(self, run_doctor, claude_config):
        _write(claude_config, {"statusLine": dict(OWN_LINE)})
        out = run_doctor(fix=False)
        assert "[--] Your own status line is in use; Engram is not in it (optional)" in out
        assert "engram statusline --segment" in out
        run_doctor(fix=True)
        assert _read(claude_config)["statusLine"] == OWN_LINE

    def test_broken_command_is_flagged_then_fixed(self, run_doctor, claude_config, tmp_path):
        gone = (tmp_path / "old" / "python").as_posix()
        _write(claude_config, {"statusLine": {
            "type": "command", "command": f"{gone} -I -S {SCRIPT}"}})

        out = run_doctor(fix=False)
        assert "[!!] Engram status line cannot work as written" in out
        assert "engram doctor --fix" in out
        assert gone in _read(claude_config)["statusLine"]["command"]

        out = run_doctor(fix=True)
        assert "[fixed] Engram status line rewritten in place" in out
        assert shlex.split(_read(claude_config)["statusLine"]["command"]) == [
            PY, "-I", "-S", SCRIPT]

        assert "[ok] Engram status line installed" in run_doctor(fix=False)

    def test_unparsable_settings_get_no_status_line_section(
            self, home, claude_config, monkeypatch, capsys):
        monkeypatch.setenv("ENGRAM_TEST", "1")
        (home / ".engram").mkdir()
        _path(claude_config).write_text("{broken", encoding="utf-8")
        doctor._run_functional_checks(fix=True)
        assert "-- Claude Code status line --" not in capsys.readouterr().out
        assert _path(claude_config).read_text(encoding="utf-8") == "{broken"


# --- engram statusline --install / --remove ----------------------------------------------------


class TestCli:
    @pytest.fixture(autouse=True)
    def python_found(self, monkeypatch):
        monkeypatch.setattr(W, "_find_python", lambda: PY)

    def test_install_then_remove(self, home, claude_config, capsys):
        _write(claude_config, {"model": "m"})
        assert statusline.main(["--install"]) == 0
        assert S.inspect().status == S.ENGRAM
        assert "Installed the Engram status line" in capsys.readouterr().out

        assert statusline.main(["--install"]) == 0
        assert "already installed" in capsys.readouterr().out

        assert statusline.main(["--remove"]) == 0
        assert _read(claude_config) == {"model": "m"}
        assert "Removed Engram's status line" in capsys.readouterr().out

        assert statusline.main(["--remove"]) == 0
        assert "nothing to remove" in capsys.readouterr().out

    def test_install_refuses_to_replace_the_owners_line(self, home, claude_config, capsys):
        original = _write(claude_config, {"statusLine": dict(OWN_LINE)})
        assert statusline.main(["--install"]) == 1
        assert _path(claude_config).read_bytes() == original
        out = capsys.readouterr().out
        assert "did not replace it" in out
        assert S.build_command(PY, segment=True) in out

    def test_remove_leaves_the_owners_line(self, home, claude_config, capsys):
        original = _write(claude_config, {"statusLine": dict(OWN_LINE)})
        assert statusline.main(["--uninstall"]) == 0
        assert _path(claude_config).read_bytes() == original
        assert "your own" in capsys.readouterr().out

    def test_install_follows_the_store_of_claude_codes_engram_entry(
            self, home, claude_config, tmp_path, monkeypatch):
        entry_store = tmp_path / "entry-store"
        entry_store.mkdir()
        monkeypatch.setattr(claude_code_mcp, "engram_entry_data_dir", lambda: str(entry_store))
        assert statusline.main(["--install"]) == 0
        assert shlex.split(_read(claude_config)["statusLine"]["command"])[-2:] == [
            "--env", f"ENGRAM_DIR={entry_store.resolve().as_posix()}"]

    def test_unusable_settings_exit_one_and_stay(self, home, claude_config, capsys):
        _path(claude_config).write_text("{broken", encoding="utf-8")
        assert statusline.main(["--install"]) == 1
        assert statusline.main(["--remove"]) == 1
        assert _path(claude_config).read_text(encoding="utf-8") == "{broken"

    def test_help(self, capsys):
        assert statusline.main(["--help"]) == 0
        out = capsys.readouterr().out
        assert "--segment" in out and "--install" in out and "--remove" in out
