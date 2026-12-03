"""Off switches of the hooks Engram registers for Codex and Cursor.

One variable per client, read from the environment the client gives its hooks:
``ENGRAM_CODEX_HOOKS`` (both Codex hooks) and ``ENGRAM_CURSOR_HOOKS`` (Cursor's
session-start hook). Any of ``OFF_VALUES`` turns them into no-ops before they
read their input or open the store; the registration stays. A variable per
client because a hook only sees its client's environment, and a shared one set
in a shell profile would also switch off the other clients started from it.
``ENGRAM_PROMPT_HOOK=off`` still switches off the per-prompt titles everywhere.
The switch sits in front of the Codex entry modules only: an entry in Codex's
``hooks.json`` that runs a Claude Code hook module directly (which
``client_hooks`` counts as Engram's and leaves in place) does not read it.
"""

from __future__ import annotations

import os

CODEX_SWITCH_ENV = "ENGRAM_CODEX_HOOKS"
CURSOR_SWITCH_ENV = "ENGRAM_CURSOR_HOOKS"
#: The values ``ENGRAM_PROMPT_HOOK`` takes for "off", compared case-insensitively.
OFF_VALUES = frozenset({"0", "off", "false", "no", "disabled"})


def switched_off(name: str) -> bool:
    """Whether the switch variable ``name`` says off."""
    return os.environ.get(name, "").strip().lower() in OFF_VALUES
