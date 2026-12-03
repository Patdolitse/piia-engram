"""Codex UserPromptSubmit: titles of related approved memories, as Claude Code's prompt hook names them.

Codex sends the same input fields (``session_id``, ``cwd``, ``prompt``) and
reads the same answer (``hookSpecificOutput.additionalContext``), so this entry
only puts Codex's off switch (``ENGRAM_CODEX_HOOKS=off``) in front of
:mod:`piia_engram.hooks.prompt_recall`; ``ENGRAM_PROMPT_HOOK=off`` works here
too. Nothing is written to stdout when nothing matches, when switched off, on a
timeout or on any error: the prompt always goes through, with exit status 0.
An answer with titles comes with ``systemMessage`` (one line for the user, one
of Codex's shared output fields) and is recorded as delivered to Codex.
"""

from __future__ import annotations

import sys

from ._client_switch import CODEX_SWITCH_ENV, switched_off
from ._cursor_payload import apply_argv_env
from ._log import log_failure

HOOK = "codex_prompt_recall"


def main() -> int:
    try:
        apply_argv_env(sys.argv[1:])  # ENGRAM_DIR first, so a failure is logged in that store
        if switched_off(CODEX_SWITCH_ENV):
            return 0
        from . import prompt_recall

        prompt_recall.main(client="codex")
    except Exception as exc:
        log_failure(HOOK, "hook failed (" + type(exc).__name__ + ")")
    return 0


if __name__ == "__main__":
    sys.exit(main())
