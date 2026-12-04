"""Claude Code's ``statusLine`` setting: install, check, repair and remove Engram's.

Claude Code has one status line command. Engram writes its own only where
there is none, never replaces a command of the owner's, and takes out only a
command it wrote itself. The line that command prints is
:mod:`piia_engram.statusline`.

The setting lives in Claude Code's user ``settings.json`` (the file the hooks
are registered in) and is written the way the hooks are: backed up first,
replaced atomically, every other key kept.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from . import claude_code_mcp
from . import setup_wizard as W
from . import statusline

MODULE_MARKER = "piia_engram.statusline"
SCRIPT_MARKER = "piia_engram/statusline.py"
SEGMENT_FLAG = "--segment"
INSTALL_COMMAND = "engram statusline --install"
REMOVE_COMMAND = "engram statusline --remove"
SEGMENT_COMMAND = "engram statusline --segment"

#: ``absent``: no status line at all. ``engram``: Engram's command, working.
#: ``broken``: Engram's command, but it cannot start or reads another store.
#: ``segment``: the owner's status line, with Engram's segment in it.
#: ``custom``: the owner's status line, without Engram.
#: ``unusable``: the settings file cannot be read as a JSON object.
ABSENT, ENGRAM, BROKEN, SEGMENT, CUSTOM, UNUSABLE = (
    "absent", "engram", "broken", "segment", "custom", "unusable")

_INTERPRETER_FLAGS = frozenset({"-I", "-S", "-E", "-s", "-P", "-B", "-u"})
_CONSOLE_NAMES = frozenset({"engram", "engram.exe", "piia-engram", "piia-engram.exe"})
_ENGRAM_CALL = re.compile(
    r"""(?:^|[\s/"'`(;|&=])(?:piia-)?engram(?:\.exe)?["']?\s+statusline\b""")
#: A status line script of the owner's is small; a larger file is not read.
_MAX_SCRIPT_BYTES = 512 * 1024
_MAX_SCRIPT_TOKENS = 8


@dataclass
class State:
    status: str
    path: Path
    command: str = ""
    reason: str = ""


@dataclass
class Result:
    #: ``installed`` / ``repaired`` / ``removed`` (the file was written);
    #: ``unchanged`` (Engram's, nothing to do); ``absent``; ``custom`` (the
    #: owner's status line, left alone); ``unusable``; ``failed``.
    status: str
    path: Path
    reason: str = ""


# --- reading ---------------------------------------------------------------------------


def _tokens(command: str) -> list[str]:
    try:
        return shlex.split(command.replace("\\", "/"), posix=True)
    except ValueError:
        return []


def _mentions_engram(text: str) -> bool:
    text = text.replace("\\", "/")
    return (MODULE_MARKER in text or SCRIPT_MARKER in text
            or _ENGRAM_CALL.search(text) is not None)


def _owned(command: str) -> tuple[str, str] | None:
    """``(interpreter, script or "")`` when the whole command is Engram's line.

    Only a command of the shape setup writes (or a bare ``engram statusline``)
    counts: a script, a pipeline or a ``--segment`` call is the owner's, even
    when Engram appears in it.
    """
    tokens = _tokens(command)
    if len(tokens) < 2:
        return None
    head, rest = tokens[0], tokens[1:]
    kept: list[str] = []
    index = 0
    while index < len(rest):
        if (rest[index] == "--env" and index + 1 < len(rest)
                and rest[index + 1].startswith("ENGRAM_")):
            index += 2
            continue
        kept.append(rest[index])
        index += 1
    if head.rsplit("/", 1)[-1].lower() in _CONSOLE_NAMES:
        return (head, "") if kept == ["statusline"] else None
    target = [token for token in kept if token not in _INTERPRETER_FLAGS]
    if target == ["-m", MODULE_MARKER]:
        return head, ""
    if len(target) == 1 and target[0].endswith("/" + SCRIPT_MARKER):
        return head, target[0]
    return None


def _bare_backslash(command: str) -> bool:
    quoted = False
    for char in command:
        if char == '"':
            quoted = not quoted
        elif char == "\\" and not quoted:
            return True
    return False


def _is_file(text: str) -> bool:
    try:
        return Path(text).expanduser().is_file()
    except Exception:
        return False


def _problem(command: str, owned: tuple[str, str], data_env: str | None, windows: bool) -> str:
    """Why Engram's command cannot do its job as written, or ``""``."""
    interpreter, script = owned
    if windows and _bare_backslash(command):
        return "its path has a backslash the shell drops"
    if "/" in interpreter and not _is_file(interpreter):
        return "its interpreter is not there any more"
    if script and not _is_file(script):
        return "the file it runs is not there any more"
    if data_env:
        named = re.escape(f"ENGRAM_DIR={data_env}") + r"""(?=$|[\s"'])"""
        if re.search(named, command) is None:
            return "it does not name the data directory"
    return ""


def _script_mentions_engram(command: str) -> bool:
    """Whether a script the command runs calls Engram's segment."""
    for token in (_tokens(command) or command.split())[:_MAX_SCRIPT_TOKENS]:
        try:
            path = Path(token).expanduser()
            if not path.is_file() or path.stat().st_size > _MAX_SCRIPT_BYTES:
                continue
            if _mentions_engram(path.read_bytes().decode("utf-8", "ignore")):
                return True
        except Exception:
            continue
    return False


def _load(path: Path) -> tuple[dict | None, str]:
    """``(settings, "")``, ``({}, "")`` for no file, ``(None, why)`` when unusable."""
    if not path.is_file():
        return {}, ""
    try:
        if path.stat().st_size > W._HOOK_CHECK_MAX_BYTES:
            return None, "the file is too large"
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return None, f"line {exc.lineno}, column {exc.colno}: {exc.msg}"
    except Exception as exc:  # unreadable or not UTF-8; no content shown
        return None, type(exc).__name__
    if not isinstance(data, dict):
        return None, "the content is not a JSON object"
    return data, ""


def _classify(settings: dict, path: Path, *, data_dir, windows: bool | None) -> State:
    entry = settings.get("statusLine")
    if entry is None:
        return State(ABSENT, path)
    command = entry.get("command") if isinstance(entry, dict) else None
    if not isinstance(command, str) or not command.strip():
        return State(CUSTOM, path)
    owned = _owned(command) if entry.get("type", "command") == "command" else None
    if owned is not None:
        if windows is None:
            windows = W._hook_shell_is_git_bash()
        reason = _problem(command, owned, W._hook_data_dir(data_dir), windows)
        return State(BROKEN if reason else ENGRAM, path, command, reason)
    if _mentions_engram(command) or _script_mentions_engram(command):
        return State(SEGMENT, path, command)
    return State(CUSTOM, path, command)


def inspect(*, data_dir: str | Path | None = None, windows: bool | None = None) -> State:
    """What Claude Code's status line setting is, without changing anything."""
    path = claude_code_mcp.settings_path()
    try:
        settings, why = _load(path)
        if settings is None:
            return State(UNUSABLE, path, reason=why)
        return _classify(settings, path, data_dir=data_dir, windows=windows)
    except Exception as exc:
        return State(UNUSABLE, path, reason=type(exc).__name__)


# --- writing ---------------------------------------------------------------------------


def build_command(
    python_path: str,
    *,
    data_dir: str | Path | None = None,
    windows: bool | None = None,
    script_path: str | Path | None = None,
    segment: bool = False,
) -> str:
    """The ``statusLine`` command: the fastest form this install can run.

    The line's own file, started isolated and without site packages; the
    ``-m`` form when that file is not a plain file on disk. The store is named
    the way the hook commands name it, and only when it is not the default.
    """
    if windows is None:
        windows = W._hook_shell_is_git_bash()
    parts = [W._quote_hook_interpreter(python_path, windows=windows)]
    if script_path is not None:
        # A Windows command keeps forward slashes on every platform.
        script = (PureWindowsPath(script_path) if windows else Path(script_path)).as_posix()
    else:
        found = Path(statusline.__file__)
        script = found.resolve().as_posix() if found.is_file() else ""
    if script:
        parts += ["-I", "-S", W._quote_for_shell(script)]
    else:
        parts += ["-m", MODULE_MARKER]
    data_env = W._hook_data_dir(data_dir)
    if data_env:
        parts += ["--env", W._quote_for_shell(f"ENGRAM_DIR={data_env}")]
    if segment:
        parts.append(SEGMENT_FLAG)
    return " ".join(parts)


def _write(path: Path, settings: dict, *, file_safety_root, authorized: bool) -> None:
    W._write_config_text_with_backup(
        path,
        json.dumps(settings, ensure_ascii=False, indent=2) + "\n",
        backup_root=file_safety_root,
        authorized_external_write=authorized,
    )


def install(
    python_path: str,
    *,
    data_dir: str | Path | None = None,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    repair_only: bool = False,
    windows: bool | None = None,
) -> Result:
    """Write Engram's status line where there is none; repair Engram's own.

    A status line of the owner's is never touched (``custom``). With
    ``repair_only`` nothing is installed: only a broken Engram command is
    rewritten in place, its other keys kept.
    """
    path = claude_code_mcp.settings_path()
    try:
        settings, why = _load(path)
        if settings is None:
            return Result(UNUSABLE, path, why)
        state = _classify(settings, path, data_dir=data_dir, windows=windows)
        if state.status in (CUSTOM, SEGMENT):
            return Result(CUSTOM, path)
        if state.status == ENGRAM:
            return Result("unchanged", path)
        if state.status == ABSENT and repair_only:
            return Result(ABSENT, path)
        command = build_command(python_path, data_dir=data_dir, windows=windows)
        if state.status == BROKEN:
            settings["statusLine"]["type"] = "command"
            settings["statusLine"]["command"] = command
            outcome = "repaired"
        else:
            settings["statusLine"] = {"type": "command", "command": command}
            outcome = "installed"
        _write(path, settings, file_safety_root=file_safety_root,
               authorized=authorized_external_write)
        return Result(outcome, path, state.reason)
    except Exception as exc:
        return Result("failed", path, type(exc).__name__)


def remove(
    *,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    windows: bool | None = None,
) -> Result:
    """Take Engram's own status line out; anything else stays as it is."""
    path = claude_code_mcp.settings_path()
    try:
        settings, why = _load(path)
        if settings is None:
            return Result(UNUSABLE, path, why)
        state = _classify(settings, path, data_dir=None, windows=windows)
        if state.status == ABSENT:
            return Result(ABSENT, path)
        if state.status not in (ENGRAM, BROKEN):
            return Result(CUSTOM, path)
        del settings["statusLine"]
        _write(path, settings, file_safety_root=file_safety_root,
               authorized=authorized_external_write)
        return Result("removed", path)
    except Exception as exc:
        return Result("failed", path, type(exc).__name__)


# --- engram setup ------------------------------------------------------------------------


def _segment_hint(python_path: str, data_dir) -> None:
    W._safe_print(W._t(
        "  ℹ️  Claude Code 已有你自己的状态栏，Engram 没有改动它。想在其中显示 Engram，"
        "在你的状态栏脚本里输出这条命令的结果（把脚本收到的输入原样传给它）：",
        "  ℹ️  Claude Code already has a status line of your own; Engram left it as it is. "
        "To show Engram in it, print the output of this command from your status line "
        "script (pass the script's input on to it):"))
    try:
        W._safe_print(f"      {build_command(python_path, data_dir=data_dir, segment=True)}")
    except Exception:
        W._safe_print(f"      {SEGMENT_COMMAND}")


def offer_during_setup(python_path: str, data_dir: str | Path | None, *, interactive: bool) -> None:
    """The status line step of ``engram setup`` for Claude Code. Never raises.

    No status line yet: asked in an interactive run (default yes); a run
    without questions installs nothing and names the command that does. A
    status line of the owner's is kept, with one hint on adding the segment.
    """
    try:
        state = inspect(data_dir=data_dir)
        if state.status == BROKEN:
            result = install(python_path, data_dir=data_dir, file_safety_root=data_dir,
                             authorized_external_write=True, repair_only=True)
            if result.status == "repaired":
                W._safe_print(W._t(f"  🔗 已更新 Claude Code 状态栏命令：{result.path}",
                                   f"  🔗 Updated the Claude Code status line command: {result.path}"))
            return
        if state.status == CUSTOM:
            _segment_hint(python_path, data_dir)
            return
        if state.status != ABSENT or not statusline.presence_enabled():
            return
        if not interactive:
            W._safe_print(W._t(
                f"  ℹ️  可选：运行 {INSTALL_COMMAND}，在 Claude Code 状态栏显示 Engram。",
                f"  ℹ️  Optional: run {INSTALL_COMMAND} to show Engram in the Claude Code status line."))
            return
        answer = W._prompt(W._t(
            "  在 Claude Code 状态栏显示 Engram（本会话的简报与提示次数、待审数）？ 1=安装（推荐）  2=不装",
            "  Show Engram in the Claude Code status line (this session's brief and hints, "
            "proposals to review)? 1=Install (recommended)  2=No",
        ), "1")
        if answer.strip() == "2":
            W._safe_print(W._t(f"  ℹ️  未安装状态栏。以后可运行 {INSTALL_COMMAND}。",
                               f"  ℹ️  Status line not installed. Run {INSTALL_COMMAND} later if you want it."))
            return
        result = install(python_path, data_dir=data_dir, file_safety_root=data_dir,
                         authorized_external_write=True)
        if result.status == "installed":
            W._safe_print(W._t(f"  🔗 已安装 Claude Code 状态栏（◆ Engram）：{result.path}",
                               f"  🔗 Installed the Claude Code status line (◆ Engram): {result.path}"))
        elif result.status in ("failed", UNUSABLE):
            W._safe_print(W._t("  ⚠️  状态栏未安装（Claude Code 设置文件无法写入）",
                               "  ⚠️  Status line not installed (Claude Code settings could not be written)"))
    except SystemExit:
        raise
    except Exception:
        return


# --- engram doctor -----------------------------------------------------------------------


def doctor_section(*, fix: bool, data_dir: str | Path | None,
                   file_safety_root: str | Path | None) -> None:
    """Report the status line; with ``fix`` repair Engram's own broken command.

    Optional feature: a missing status line is reported, never installed here.
    """
    state = inspect(data_dir=data_dir)
    if state.status == UNUSABLE:
        return  # the hooks section has said that the file cannot be parsed
    print()
    W._safe_print("  -- Claude Code status line --\n")
    if state.status == ENGRAM:
        W._safe_print("    [ok] Engram status line installed")
    elif state.status == ABSENT:
        W._safe_print("    [--] Engram status line not installed (optional)")
        print(f"           Run '{INSTALL_COMMAND}' to show Engram in the Claude Code status line.")
    elif state.status == SEGMENT:
        W._safe_print("    [ok] Your own status line includes the Engram segment")
    elif state.status == CUSTOM:
        W._safe_print("    [--] Your own status line is in use; Engram is not in it (optional)")
        print(f"           To add it, print the output of '{SEGMENT_COMMAND}' from your "
              "status line script.")
    elif state.status == BROKEN:
        W._safe_print(f"    [!!] Engram status line cannot work as written: {state.reason}")
        if not fix:
            print("           Run 'engram doctor --fix' to rewrite it in place.")
            return
        python_path = W._find_python() or ""
        if not python_path:
            W._safe_print("    [info] Cannot fix: Python not found")
            return
        result = install(python_path, data_dir=data_dir, file_safety_root=file_safety_root,
                         authorized_external_write=True, repair_only=True)
        if result.status == "repaired":
            W._safe_print(f"    [fixed] Engram status line rewritten in place: {result.path}")
        else:
            W._safe_print("    [info] Engram status line was not rewritten")


# --- engram statusline --install / --remove ----------------------------------------------


_USAGE = """Usage:
  engram statusline              Print the Engram line for the Claude Code status line
  engram statusline --segment    The same single piece, for a status line script of your own
  engram statusline --install    Add it to Claude Code (only when no status line is set)
  engram statusline --remove     Take Engram's status line out again (yours is never touched)

  Claude Code passes the session as JSON on stdin; pass it on when you call
  --segment from your own script. ENGRAM_PRESENCE=off prints an empty line,
  NO_COLOR removes the colours.
"""


def _run_root() -> Path:
    named = os.environ.get("ENGRAM_DIR", "").strip()
    return Path(named).expanduser() if named else Path.home() / ".engram"


def _store_root(run_root: Path) -> Path:
    """The store Claude Code's Engram entry uses, else this run's."""
    try:
        entry_dir = claude_code_mcp.engram_entry_data_dir()
        if entry_dir:
            return Path(entry_dir).expanduser()
    except Exception:
        pass
    return run_root


def run_cli(args: list[str]) -> int:
    """``engram statusline --install | --remove | --help``."""
    if "-h" in args or "--help" in args:
        print(_USAGE, end="")
        return 0
    run_root = _run_root()
    safety_root = run_root if run_root.is_dir() else None
    if "--remove" in args or "--uninstall" in args:
        result = remove(file_safety_root=safety_root, authorized_external_write=True)
        if result.status == "removed":
            W._safe_print(f"Removed Engram's status line from {result.path} (backed up first).")
            return 0
        if result.status == ABSENT:
            W._safe_print("Claude Code has no status line set; nothing to remove.")
            return 0
        if result.status == CUSTOM:
            W._safe_print("The status line in Claude Code's settings is your own; Engram left it as it is.")
            print(f"If your script calls '{SEGMENT_COMMAND}', take that call out there.")
            return 0
        W._safe_print(f"Could not change {result.path} ({result.reason or result.status}); "
                      "nothing was written.")
        return 1
    python_path = W._find_python() or ""
    if not python_path:
        W._safe_print("Cannot install: Python not found.")
        return 1
    data_dir = _store_root(run_root)
    result = install(python_path, data_dir=data_dir, file_safety_root=safety_root,
                     authorized_external_write=True)
    if result.status == "installed":
        W._safe_print(f"Installed the Engram status line in {result.path} (backed up first).")
        print("It appears after the next update in Claude Code. To take it out: "
              f"{REMOVE_COMMAND}")
        return 0
    if result.status == "repaired":
        W._safe_print(f"Rewrote the Engram status line command in {result.path}.")
        return 0
    if result.status == "unchanged":
        W._safe_print("The Engram status line is already installed.")
        return 0
    if result.status == CUSTOM:
        W._safe_print("Claude Code already has a status line of your own; Engram did not replace it.")
        print("To show Engram in it, print the output of this command from your status "
              "line script\n(pass the script's input on to it):")
        W._safe_print(f"  {build_command(python_path, data_dir=data_dir, segment=True)}")
        return 1
    W._safe_print(f"Could not change {result.path} ({result.reason or result.status}); "
                  "nothing was written.")
    return 1
