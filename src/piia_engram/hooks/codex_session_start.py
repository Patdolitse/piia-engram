"""Codex SessionStart: the resume brief, exactly as Claude Code's SessionStart hook gives it.

Codex reads the same answer (``hookSpecificOutput.additionalContext`` next to
``continue``) and sends the same input fields (``cwd``), so this entry only puts
Codex's off switch (``ENGRAM_CODEX_HOOKS=off``) in front of
:mod:`piia_engram.hooks.auto_inject_resume_brief`. Switched off it writes
nothing and exits 0, which Codex takes as a plain success. Any failure is
logged to ``hooks.log`` and the session starts without the brief. A returned
brief comes with ``systemMessage`` (one line for the user, one of Codex's
shared output fields) and is recorded as delivered to Codex.
"""

from __future__ import annotations

import sys

from ._client_switch import CODEX_SWITCH_ENV, switched_off
from ._cursor_payload import apply_argv_env
from ._log import log_failure

HOOK = "codex_session_start"


def main() -> int:
    try:
        apply_argv_env(sys.argv[1:])  # ENGRAM_DIR first, so a failure is logged in that store
        if switched_off(CODEX_SWITCH_ENV):
            return 0
        from . import auto_inject_resume_brief

        auto_inject_resume_brief.main(client="codex")
    except Exception as exc:
        log_failure(HOOK, "hook failed (" + type(exc).__name__ + ")")
    return 0


if __name__ == "__main__":
    sys.exit(main())
