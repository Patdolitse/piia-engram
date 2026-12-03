"""One line for the Claude Code status line: Engram, and what it did this session.

Claude Code runs the configured ``statusLine`` command after each update,
hands it the session as JSON on stdin and shows the line the command prints::

    ◆ Engram · 3 hints this session · 5 to review

The parts after the name appear only when there is something to say: how many
times Engram delivered memory to this session (the session-start brief and
the per-prompt hints, read through :mod:`piia_engram.activity`), and how many
proposals wait for the Owner's review. Nothing is written, nothing is sent
anywhere, and the line never reaches the model.

Three ways to start it, same output:

* ``python -I -S <this file>`` -- what ``engram setup`` writes. Run as a file,
  it loads only the few standard-library-only modules it needs and skips the
  package's own imports, because Claude Code cancels a status line command
  that is still running when the next update arrives.
* ``python -m piia_engram.statusline``
* ``engram statusline``

``--segment`` prints the same single piece for use inside a status line script
of your own. ``ENGRAM_PRESENCE=off`` (also ``0`` / ``false`` / ``no``) prints
an empty line. ``NO_COLOR`` removes the colours. Whatever goes wrong, the
command prints the bare name, exits 0 and stays silent on stderr.
"""

from __future__ import annotations

import os
import sys

#: Started as a file (not ``-m``, not imported): the package was not loaded.
_FILE_MODE = __name__ == "__main__" and not __package__
_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))

if _FILE_MODE and sys.path and sys.path[0]:
    # Without -I the interpreter puts this directory first on the path, where
    # the package's modules would be found under their bare names.
    try:
        if os.path.abspath(sys.path[0]) == _PACKAGE_DIR:
            del sys.path[0]
    except Exception:
        pass

BRAND = "◆ Engram"
SEPARATOR = " · "
ENV_SWITCH = "ENGRAM_PRESENCE"
_OFF_VALUES = frozenset({"off", "0", "false", "no"})

_BRAND_COLOUR = "\x1b[36m"    # cyan
_REVIEW_COLOUR = "\x1b[33m"   # yellow
_RESET = "\x1b[0m"

#: Claude Code's session JSON is a few KB; more than this is not read.
_MAX_STDIN_BYTES = 1024 * 1024
#: The files counted for "to review" are not parsed past this total size;
#: the part is then left out rather than making every refresh slow.
_MAX_PENDING_BYTES = 16 * 1024 * 1024

_MANAGE_OPTIONS = frozenset({"--install", "--remove", "--uninstall", "-h", "--help"})


def _submodule(name: str):
    """``piia_engram.<name>`` without the package's own imports when run as a file.

    ``import piia_engram`` loads the whole memory layer, far too slow for a
    command that runs after every update. Run as a file, an empty stand-in for
    the package is registered first, so only the named module (which must need
    nothing but the standard library) is loaded.
    """
    import importlib

    if _FILE_MODE and "piia_engram" not in sys.modules:
        import types

        package = types.ModuleType("piia_engram")
        package.__path__ = [_PACKAGE_DIR]  # type: ignore[attr-defined]
        sys.modules["piia_engram"] = package
    return importlib.import_module("piia_engram." + name)


def presence_enabled(environ=None) -> bool:
    """False when ``ENGRAM_PRESENCE`` is ``off`` / ``0`` / ``false`` / ``no``."""
    env = os.environ if environ is None else environ
    return str(env.get(ENV_SWITCH, "")).strip().lower() not in _OFF_VALUES


def _data_dir():
    from pathlib import Path

    named = os.environ.get("ENGRAM_DIR", "").strip()
    return Path(named).expanduser() if named else Path.home() / ".engram"


def _rows(path, budget: list) -> list:
    """The list stored in ``path``; ``[]`` when the file is not there.

    Raises when the file cannot be parsed or the size budget is used up, so
    the caller reports "unknown" instead of a number that is too small.
    """
    import json

    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return []
    budget[0] -= size
    if budget[0] < 0:
        raise ValueError("too large to count on every refresh")
    data = json.loads(path.read_bytes().decode("utf-8-sig"))
    return data if isinstance(data, list) else []


def _pending_playbook(root, entry: dict, budget: list) -> bool:
    """Whether an index entry marked as a pending proposal still is one."""
    import json
    import re

    playbook_id = entry.get("id")
    if not isinstance(playbook_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", playbook_id):
        return True
    try:
        path = root / "playbooks" / (playbook_id + ".json")
        budget[0] -= path.stat().st_size
        if budget[0] < 0:
            return True
        body = json.loads(path.read_bytes().decode("utf-8-sig"))
    except Exception:
        return True  # the index is all there is to go by
    if not isinstance(body, dict):
        return True
    return body.get("tier") == "staging" and (body.get("status") or "active") == "active"


def pending_count(data_dir) -> int | None:
    """How many proposals wait for the Owner's review; ``None`` when unknown.

    The rows the local review lists: pending lessons, decisions and playbooks,
    and identity changes not yet decided. Read-only, standard library only.
    """
    try:
        from pathlib import Path

        root = Path(data_dir)
        budget = [_MAX_PENDING_BYTES]
        total = 0
        for name in ("lessons.json", "decisions.json"):
            for row in _rows(root / "knowledge" / name, budget):
                if (isinstance(row, dict) and row.get("tier") == "staging"
                        and (row.get("status") or "active") == "active"):
                    total += 1
        for row in _rows(root / "identity" / "proposals.json", budget):
            if isinstance(row, dict) and row.get("status") in ("pending", "applying"):
                total += 1
        for row in _rows(root / "playbooks" / "_index.json", budget):
            if (isinstance(row, dict) and row.get("tier") == "staging"
                    and (row.get("status") or "active") == "active"
                    and _pending_playbook(root, row, budget)):
                total += 1
        return total
    except Exception:
        return None


def render(*, hints: int = 0, pending: int | None = None, lang: str = "zh",
           colour: bool = True) -> str:
    """The line, without a newline."""
    english = lang == "en"
    parts = [f"{_BRAND_COLOUR}{BRAND}{_RESET}" if colour else BRAND]
    if hints > 0:
        if english:
            parts.append(f"{hints} hint{'' if hints == 1 else 's'} this session")
        else:
            parts.append(f"本会话提示 {hints} 次")
    if pending is not None and pending > 0:
        text = f"{pending} to review" if english else f"待审 {pending}"
        parts.append(f"{_REVIEW_COLOUR}{text}{_RESET}" if colour else text)
    return SEPARATOR.join(parts)


def _apply_env_arguments(args: list) -> None:
    """``--env ENGRAM_DIR=<dir>``: the store, as the hook commands name it."""
    index = 0
    while index < len(args):
        if args[index] == "--env" and index + 1 < len(args):
            key, found, value = str(args[index + 1]).partition("=")
            key = key.strip()
            if found and key.startswith("ENGRAM_"):
                os.environ.setdefault(key, value)
            index += 2
            continue
        index += 1


def _read_stdin(stream) -> bytes:
    try:
        if stream is None:
            stream = sys.stdin
        if stream is None:
            return b""
        isatty = getattr(stream, "isatty", None)
        if callable(isatty) and isatty():
            return b""  # started by hand: nothing is piped in
        data = getattr(stream, "buffer", stream).read(_MAX_STDIN_BYTES)
        if isinstance(data, str):
            return data.encode("utf-8", "replace")
        return bytes(data or b"")
    except Exception:
        return b""


def _session_id(raw: bytes) -> str:
    try:
        import json

        data = json.loads(raw.decode("utf-8-sig", "replace"))
        value = data.get("session_id") if isinstance(data, dict) else None
        return value if isinstance(value, str) else ""
    except Exception:
        return ""


def _hints(session_id: str, data_dir) -> int:
    """Deliveries to this session: the session-start brief and per-prompt hints."""
    if not session_id:
        return 0
    try:
        summary = _submodule("activity").session_summary(session_id, data_dir=data_dir)
        return int(summary.get("briefs", 0)) + int(summary.get("prompt_hints", 0))
    except Exception:
        return 0


def _lang(data_dir) -> str:
    """The Owner's interface language: ``zh`` unless the profile says English.

    The preference ``engram dock-set-lang`` stores and ``i18n.get_lang`` reads
    (``language`` in ``identity/profile.json``), read here directly: that
    module needs imports this command has no time for.
    """
    try:
        import json

        path = data_dir / "identity" / "profile.json"
        if path.is_file():
            data = json.loads(path.read_bytes().decode("utf-8"))
            if "en" in str(data.get("language") or "").lower():
                return "en"
    except Exception:
        pass
    return "zh"


def _line(args: list, stdin) -> str:
    _apply_env_arguments(args)
    if not presence_enabled():
        return ""
    session_id = _session_id(_read_stdin(stdin))
    data_dir = _data_dir()
    hints = _hints(session_id, data_dir)
    try:
        pending = pending_count(data_dir)
    except Exception:
        pending = None
    return render(hints=hints, pending=pending, lang=_lang(data_dir),
                  colour=not os.environ.get("NO_COLOR"))


def _emit(text: str, stream) -> None:
    try:
        data = text.encode("utf-8")
        target = stream if stream is not None else getattr(sys.stdout, "buffer", None)
        if target is not None:
            target.write(data)
            target.flush()
        elif sys.stdout is not None:
            sys.stdout.write(text)
            sys.stdout.flush()
    except Exception:
        pass


def _manage(args: list) -> int:
    """``--install`` / ``--remove`` / ``--help``: the settings side, not the line."""
    if _FILE_MODE:
        parent = os.path.dirname(_PACKAGE_DIR)
        if parent not in sys.path:
            sys.path.append(parent)
    from piia_engram import statusline_setup

    return statusline_setup.run_cli(args)


def main(argv=None, *, stdin=None, stdout=None) -> int:
    """Print the line. Always returns 0 for the line itself."""
    try:
        args = [str(arg) for arg in (sys.argv[1:] if argv is None else argv)]
    except Exception:
        args = []
    if any(arg in _MANAGE_OPTIONS for arg in args):
        try:
            return int(_manage(args) or 0)
        except Exception:
            _emit("Engram status line: this option needs the 'engram' command "
                  "(engram statusline --help).\n", stdout)
            return 1
    try:
        text = _line(args, stdin)
    except Exception:
        text = BRAND
    _emit(text + "\n", stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
