"""Engram's hooks in Codex and Cursor: register, check and repair them.

Codex reads ``hooks.json`` in its home directory (``$CODEX_HOME``, else
``~/.codex``); Cursor reads ``~/.cursor/hooks.json``. Engram registers:

* Codex ``SessionStart``: the resume brief (``hooks.codex_session_start``);
* Codex ``UserPromptSubmit``: titles of related approved memories
  (``hooks.codex_prompt_recall``);
* Cursor ``sessionStart``: the resume brief (``hooks.cursor_inject_resume_brief``).

Cursor's ``beforeSubmitPrompt`` has no output that reaches the agent's context,
so Cursor gets no per-prompt hook.

The rules are those of Claude Code's ``settings.json`` registration:

* hooks of the owner are never changed, reordered or removed;
* an Engram hook registered more than once is reduced to one in Cursor; in
  Codex it is only reported (``Registration.duplicates``) and every entry
  stays where it is: Codex keeps the owner's trust in a hook by the hook's
  place in the file, so removing one entry would move the hooks after it, the
  owner's own included, and Codex would skip them until they are trusted
  again. When an entry already has the current command, nothing is written;
* an Engram hook that would open another store than the chosen one gets the
  data directory (``--env ENGRAM_DIR=...``), and one its client cannot start
  is rewritten; an Engram hook that works is left exactly as it is (Codex asks
  the owner to trust every new or changed hook);
* a file that cannot be parsed, or is not in the shape the client documents,
  is reported and never written;
* every write goes through the backup-protected config writer.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

CODEX = "codex"
CURSOR = "cursor"
CLIENTS = (CODEX, CURSOR)
CLIENT_NAMES = {CODEX: "Codex", CURSOR: "Cursor"}
#: A hooks file is small; past this size Engram does not parse it.
MAX_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True)
class HookSpec:
    client: str
    event: str
    module: str
    #: Seconds the client waits for the hook; the hook's own budget stays below it.
    timeout: int
    label: str
    #: Other modules whose registration under ``event`` counts as this hook
    #: (Claude Code's own modules give the same answer in Codex).
    also: tuple[str, ...] = ()
    status_message: str = ""

    @property
    def markers(self) -> tuple[str, ...]:
        return (self.module,) + self.also


SPECS: dict[str, tuple[HookSpec, ...]] = {
    CODEX: (
        HookSpec(CODEX, "SessionStart", "piia_engram.hooks.codex_session_start", 15,
                 "SessionStart (resume brief)",
                 also=("piia_engram.hooks.auto_inject_resume_brief",),
                 status_message="Engram 接续简报注入..."),
        HookSpec(CODEX, "UserPromptSubmit", "piia_engram.hooks.codex_prompt_recall", 5,
                 "UserPromptSubmit (related memory titles)",
                 also=("piia_engram.hooks.prompt_recall",),
                 status_message="Engram 相关记忆标题..."),
    ),
    CURSOR: (
        HookSpec(CURSOR, "sessionStart", "piia_engram.hooks.cursor_inject_resume_brief", 15,
                 "sessionStart (resume brief)"),
    ),
}


def _is_windows() -> bool:
    return os.name == "nt"


def client_dir(client: str) -> Path:
    """The directory whose ``hooks.json`` the client reads for the user."""
    if client == CODEX:
        codex_home = os.environ.get("CODEX_HOME", "").strip()
        return Path(codex_home).expanduser() if codex_home else Path.home() / ".codex"
    return Path.home() / ".cursor"


def hooks_path(client: str) -> Path:
    return client_dir(client) / "hooks.json"


def client_present(client: str) -> bool:
    """Whether the client's directory exists on this machine."""
    try:
        return client_dir(client).is_dir()
    except OSError:
        return False


class UnusableHooksFile(ValueError):
    """The hooks file cannot be parsed, or is not in the shape its client documents."""


def _shape_problem(client: str, data) -> str:
    if not isinstance(data, dict):
        return "the content is not a JSON object"
    if client == CODEX:
        if set(data) - {"description", "hooks"}:
            return "a top-level key other than 'description' and 'hooks'"
    else:
        version = data.get("version")
        if version != 1 or isinstance(version, bool):
            return "'version' is not 1"
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        return "'hooks' is not an object"
    for event, entries in hooks.items():
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            return f"'hooks.{event}' is not a list of objects"
        if client == CODEX:
            for group in entries:
                handlers = group.get("hooks", [])
                if not isinstance(handlers, list) or not all(isinstance(h, dict) for h in handlers):
                    return f"a '{event}' group's 'hooks' is not a list of objects"
    return ""


def load(client: str, path: Path | None = None) -> dict:
    """The client's hooks file as data; an empty one when there is no file.

    Raises :class:`UnusableHooksFile` with the reason (no file content) when
    the file cannot be read or parsed, or is not in the client's shape.
    """
    path = hooks_path(client) if path is None else path
    if not path.is_file():
        return {"version": 1, "hooks": {}} if client == CURSOR else {"hooks": {}}
    try:
        if path.stat().st_size > MAX_BYTES:
            raise UnusableHooksFile("larger than Engram reads")
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise UnusableHooksFile("not UTF-8 text") from None
    except OSError as exc:
        raise UnusableHooksFile(type(exc).__name__) from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise UnusableHooksFile(f"line {exc.lineno}, column {exc.colno}: {exc.msg}") from None
    problem = _shape_problem(client, data)
    if problem:
        raise UnusableHooksFile(problem)
    data.setdefault("hooks", {})
    return data


def _matches(client: str, data: dict, spec: HookSpec) -> list[tuple[list, dict]]:
    """``(holder, hook)`` for every Engram hook of ``spec``; ``holder`` is the list it sits in."""
    found: list[tuple[list, dict]] = []
    for entry in data.get("hooks", {}).get(spec.event, []):
        if client == CODEX:
            holder = entry.get("hooks", [])
            candidates = [(holder, hook) for hook in holder]
        else:
            candidates = [(data["hooks"][spec.event], entry)]
        for holder, hook in candidates:
            command = hook.get("command")
            if isinstance(command, str) and any(marker in command for marker in spec.markers):
                found.append((holder, hook))
    return found


def _remove(client: str, data: dict, event: str, holder: list, hook: dict) -> None:
    for index, candidate in enumerate(holder):
        if candidate is hook:
            del holder[index]
            break
    if client == CODEX and not holder:
        groups = data["hooks"][event]
        for index, group in enumerate(groups):
            if group.get("hooks") is holder:
                del groups[index]
                break


def build_command(client: str, python_path: str, module: str, data_env: str | None, *,
                  windows: bool) -> str:
    """The ``command`` string of an Engram hook.

    Both clients take one command string. On Windows the interpreter path is
    written with forward slashes and, when it has a space, as its 8.3 short
    path when the volume has one: that form starts under cmd.exe, PowerShell
    and Git Bash alike. Cursor runs hooks through PowerShell there, where a
    quoted program path needs the call operator, so a path that stays quoted
    is written as ``& "..."``. The data directory travels as
    ``--env ENGRAM_DIR=...``, which the hook module reads from its arguments.
    """
    from . import setup_wizard as W

    head = W._quote_hook_interpreter(python_path, windows=windows)
    if windows and client == CURSOR and head[:1] == '"':
        head = "& " + head
    parts = [head, "-m", module]
    if data_env:
        parts += ["--env", W._quote_for_shell(f"ENGRAM_DIR={data_env}")]
    return " ".join(parts)


def _cannot_start(client: str, hook: dict, windows: bool) -> bool:
    """Cursor on Windows: PowerShell reads a quoted first word as a string, not a program."""
    command = str(hook.get("command") or "").lstrip()
    return windows and client == CURSOR and command[:1] in ('"', "'")


def _codex_config(client_root: Path) -> dict:
    """Codex's ``config.toml`` next to its ``hooks.json``, parsed; ``{}`` when unreadable."""
    path = client_root / "config.toml"
    if not path.is_file():
        return {}
    try:
        from .setup_wizard import _parse_toml

        parsed = _parse_toml(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def codex_inline_hooks(config: dict) -> bool:
    """Whether Codex's ``config.toml`` declares hooks itself (``[hooks]`` beyond trust state).

    Codex then loads both files of that layer and warns at every start, so
    Engram does not add a ``hooks.json`` next to it.
    """
    hooks = config.get("hooks")
    return isinstance(hooks, dict) and any(key != "state" for key in hooks)


def codex_hooks_disabled(config: dict) -> bool:
    """Whether ``[features] hooks = false`` (or the older ``codex_hooks``) switches hooks off."""
    features = config.get("features")
    if not isinstance(features, dict):
        return False
    value = features.get("hooks", features.get("codex_hooks"))
    return value is False


def _engram_entry(client: str) -> dict | None:
    """The Engram MCP entry in the config the client reads next to its hooks, or None.

    Codex: ``config.toml`` in its home directory (``$CODEX_HOME``, else
    ``~/.codex``); Cursor: ``~/.cursor/mcp.json``. ``{}`` for an entry that is
    not a table; None when there is none or the config cannot be read.
    """
    from . import setup_wizard as W
    from .claude_code_mcp import engram_entry_name

    try:
        if client == CODEX:
            config = _codex_config(client_dir(CODEX))
            servers = config.get("mcp_servers")
        else:
            config = W._read_mcp_config(Path.home() / ".cursor" / "mcp.json", "json")
            servers = config.get("mcpServers") if isinstance(config, dict) else None
        if not isinstance(servers, dict):
            return None
        name = engram_entry_name(servers)
        if not name:
            return None
        entry = servers.get(name)
        return entry if isinstance(entry, dict) else {}
    except Exception:
        return None


def engram_configured(client: str) -> bool:
    """Whether the client's own MCP config (see :func:`_engram_entry`) has an Engram entry."""
    return _engram_entry(client) is not None


def has_engram_hooks(client: str) -> bool:
    """Whether the client's ``hooks.json`` already holds an Engram hook. False when it cannot be read."""
    try:
        data = load(client)
    except Exception:  # UnusableHooksFile included
        return False
    return any(_matches(client, data, spec) for spec in SPECS[client])


def entry_data_dir(client: str) -> str | None:
    """``ENGRAM_DIR`` of the client's Engram MCP entry, when it sets one."""
    entry = _engram_entry(client)
    env = entry.get("env") if isinstance(entry, dict) else None
    value = env.get("ENGRAM_DIR") if isinstance(env, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


@dataclass
class Registration:
    client: str
    path: Path
    #: ``written``, ``unchanged``, ``unusable`` (file left alone, see ``reason``)
    #: or ``inline`` (Codex declares hooks in config.toml; nothing written).
    status: str
    reason: str = ""
    added: list[str] = field(default_factory=list)
    repaired: list[str] = field(default_factory=list)
    removed: int = 0
    #: Codex: event -> how many Engram entries it has, for an event registered
    #: more than once. They are left where they are (see the module docstring).
    duplicates: dict[str, int] = field(default_factory=dict)


def register(
    client: str,
    python_path: str,
    *,
    data_dir: str | Path | None = None,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    windows: bool | None = None,
) -> Registration:
    """Register and repair Engram's hooks of ``client``; one write at most.

    A hook registered more than once is reduced to one in Cursor and only
    reported in Codex (``duplicates``; no entry is removed or moved there).
    ``data_dir`` is the store the hooks have to open (``setup_wizard._hook_data_dir``
    decides whether it has to be named). ``file_safety_root`` receives the
    backup of an existing file. ``windows`` overrides the platform (tests).
    """
    from . import setup_wizard as W

    windows = _is_windows() if windows is None else windows
    path = hooks_path(client)
    if client == CODEX and codex_inline_hooks(_codex_config(path.parent)):
        return Registration(client, path, "inline",
                            reason="config.toml in the same directory declares hooks")
    try:
        data = load(client, path)
    except UnusableHooksFile as exc:
        return Registration(client, path, "unusable", reason=str(exc))

    data_env = W._hook_data_dir(data_dir)
    result = Registration(client, path, "unchanged")
    for spec in SPECS[client]:
        command = build_command(client, python_path, spec.module, data_env, windows=windows)
        matches = _matches(client, data, spec)
        if not matches:
            handler: dict = {"command": command, "timeout": spec.timeout}
            if client == CODEX:
                handler = {"type": "command", **handler, "statusMessage": spec.status_message}
                data["hooks"].setdefault(spec.event, []).append({"hooks": [handler]})
            else:
                data["hooks"].setdefault(spec.event, []).append(handler)
            result.added.append(spec.event)
            continue
        kept = next((hook for _, hook in matches if hook.get("command") == command), matches[0][1])
        if client == CODEX:
            # trust follows the place in the file: report, never remove or move
            if len(matches) > 1:
                result.duplicates[spec.event] = len(matches)
        else:
            for holder, hook in matches:
                if hook is not kept:
                    _remove(client, data, spec.event, holder, hook)
                    result.removed += 1
        if W._hook_lacks_data_dir(kept, data_env) or _cannot_start(client, kept, windows):
            kept["command"] = command
            result.repaired.append(spec.event)

    if not (result.added or result.repaired or result.removed):
        return result
    W._write_config_text_with_backup(
        path,
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        backup_root=file_safety_root,
        authorized_external_write=authorized_external_write,
    )
    result.status = "written"
    return result


@dataclass
class HookState:
    spec: HookSpec
    count: int = 0
    lacks_data_dir: bool = False
    cannot_start: bool = False


@dataclass
class ClientCheck:
    client: str
    path: Path
    unusable: str = ""
    inline: bool = False
    disabled: bool = False
    hooks: list[HookState] = field(default_factory=list)


def check(client: str, *, data_dir: str | Path | None = None, windows: bool | None = None) -> ClientCheck:
    """Read-only: how Engram's hooks of ``client`` stand. Never writes, never raises on content."""
    from . import setup_wizard as W

    windows = _is_windows() if windows is None else windows
    path = hooks_path(client)
    state = ClientCheck(client, path)
    if client == CODEX:
        config = _codex_config(path.parent)
        state.inline = codex_inline_hooks(config)
        state.disabled = codex_hooks_disabled(config)
        if state.inline:
            return state
    try:
        data = load(client, path)
    except UnusableHooksFile as exc:
        state.unusable = str(exc)
        return state
    data_env = W._hook_data_dir(data_dir)
    for spec in SPECS[client]:
        matches = [hook for _, hook in _matches(client, data, spec)]
        state.hooks.append(HookState(
            spec,
            count=len(matches),
            lacks_data_dir=any(W._hook_lacks_data_dir(hook, data_env) for hook in matches),
            cannot_start=any(_cannot_start(client, hook, windows) for hook in matches),
        ))
    return state


def manual_commands(client: str, python_path: str, *, data_dir: str | Path | None = None,
                    windows: bool | None = None) -> list[tuple[str, str]]:
    """``(event, command)`` of each Engram hook, for an owner who adds them by hand."""
    from . import setup_wizard as W

    windows = _is_windows() if windows is None else windows
    data_env = W._hook_data_dir(data_dir)
    return [(spec.event, build_command(client, python_path, spec.module, data_env, windows=windows))
            for spec in SPECS[client]]
