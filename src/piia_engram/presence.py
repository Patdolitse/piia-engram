"""What every place that shows Engram to the user has in common.

The name the hook line and the Claude Code status line start with, the switch
that turns both off, and the language they, the activity views and the review
window title are written in. One definition, so the same store reads the same
everywhere.

Standard library only and cheap to import: the status line loads this module
without the rest of the package.
"""

from __future__ import annotations

import os

BRAND = "◆ Engram"
SEPARATOR = " · "
#: Switch for the hook line and the status line: any of ``OFF_VALUES`` turns them off.
ENV_SWITCH = "ENGRAM_PRESENCE"
OFF_VALUES = frozenset({"off", "0", "false", "no"})


def enabled(environ=None) -> bool:
    """False when ``ENGRAM_PRESENCE`` is ``off`` / ``0`` / ``false`` / ``no``.

    Case and surrounding blanks do not matter; anything else, or nothing, is on.
    """
    env = os.environ if environ is None else environ
    return str(env.get(ENV_SWITCH, "") or "").strip().lower() not in OFF_VALUES


def language_of(value) -> str:
    """``"en"`` or ``"zh"`` for a stored language preference.

    The rule of ``i18n.get_lang``, which the ``engram`` command itself follows:
    English when the preference names it, Chinese otherwise (nothing set
    included).
    """
    return "en" if "en" in str(value or "").lower() else "zh"


def language(data_dir=None) -> str:
    """The Owner's language, read from the store without opening it.

    The preference is ``language`` in ``identity/profile.json`` (what setup and
    ``engram dock-set-lang`` write). ``data_dir`` defaults to ``ENGRAM_DIR``,
    else ``~/.engram``. A missing or unreadable profile reads as nothing set.
    Never raises, never writes.
    """
    try:
        import json
        from pathlib import Path

        if data_dir is None:
            named = os.environ.get("ENGRAM_DIR", "").strip()
            root = Path(named).expanduser() if named else Path.home() / ".engram"
        else:
            root = Path(data_dir)
        path = root / "identity" / "profile.json"
        if path.is_file():
            data = json.loads(path.read_bytes().decode("utf-8-sig"))
            if isinstance(data, dict):
                return language_of(data.get("language"))
    except Exception:
        pass
    return "zh"
