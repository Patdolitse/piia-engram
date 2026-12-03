"""Cursor sessionStart: read-only resume injection with a fixed application deadline. Failure or timeout returns the compatible continue response.

The brief goes in ``additional_context``, the field Cursor adds to the
conversation's initial context. ``ENGRAM_CURSOR_HOOKS=off`` in Cursor's
environment answers the continue response before the input is read or the
store opened; ``engram setup`` / ``engram doctor --fix`` register the hook.

A delivered brief is written to the local activity record. Cursor has no
output field that is shown to the user only, so no line is added for the user.
"""

from __future__ import annotations

import json
import os
import sys
import time

from . import _cursor_payload as payload
from ._client_switch import CURSOR_SWITCH_ENV, switched_off
from ._log import log_failure

HOOK = "cursor_inject_resume_brief"
_ACTIVE_ENV = "ENGRAM_CURSOR_INJECT_ACTIVE"
_TOKEN_BUDGET = 1500


def _passthrough() -> int:
    print(json.dumps({"continue": True}))
    return 0


def main() -> int:
    if os.environ.get(_ACTIVE_ENV) == "1" or switched_off(CURSOR_SWITCH_ENV):
        return _passthrough()
    started = time.monotonic()
    os.environ[_ACTIVE_ENV] = "1"
    try:
        payload.apply_argv_env(sys.argv[1:])
        payload.reconfigure_stdin_utf8()
        from ._budget import HOOK_TIMEOUT_SECONDS, HOST_MARGIN_SECONDS, read_with_budget

        delivered: dict = {}  # what the brief lists, for the activity record

        def read():
            from piia_engram.core import Engram
            from ._producer import _read_input
            hook_input = _read_input()
            project = payload.extract_project_folder(hook_input)
            brief = Engram(read_only=True).get_resume_brief(
                project_folder=project, token_budget=_TOKEN_BUDGET)
            markdown = str(brief.get("markdown", "") or "")
            try:
                from . import _presence
                facts = _presence.brief_facts(markdown, brief.get("sections_included"))
                facts.update(session_id=payload.extract_session_id(hook_input),
                             project=_presence.project_name(project))
                delivered.update(facts)
            except Exception:
                pass
            try:  # upgrade reminder: cached answer only, never a network call
                from piia_engram.update_check import append_update_notice
                markdown = append_update_notice(markdown)
            except Exception:
                pass
            return markdown

        markdown = read_with_budget(read, HOOK)
        if not markdown.strip():
            return _passthrough()
        print(json.dumps({"continue": True, "additional_context": markdown,
                          "hookSpecificOutput": {"hookEventName": "SessionStart",
                                                 "additionalContext": markdown}}, ensure_ascii=True))
        _record(delivered, started + HOOK_TIMEOUT_SECONDS[HOOK] - HOST_MARGIN_SECONDS)
        return 0
    except Exception as exc:
        log_failure(HOOK, "hook failed (" + type(exc).__name__ + ")")
        return _passthrough()
    finally:
        os.environ.pop(_ACTIVE_ENV, None)


def _record(delivered: dict, give_up_at: float) -> None:
    """Write the delivered brief to the activity record, inside the time left before ``give_up_at``."""
    try:
        sys.stdout.flush()  # the answer is out before anything else is waited for
        from . import _presence
        _presence.record(
            _presence.EVENT_BRIEF, client=_presence.CLIENT_CURSOR,
            session_id=delivered.get("session_id") or "", project=delivered.get("project") or "",
            counts=delivered.get("counts"), items=delivered.get("items") or (),
            wait=_presence.wait_seconds(_presence.SESSION_RECORD_WAIT_SECONDS,
                                        give_up_at - time.monotonic()))
    except Exception:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
