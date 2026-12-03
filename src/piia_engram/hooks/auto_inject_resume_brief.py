"""Claude Code SessionStart: synchronously return a read-only resume brief within a fixed application deadline, or continue with no additional context.

When a brief is returned, the answer also carries ``systemMessage``: one line
for the user (``_presence.brief_line``; not given to the model, off with
``ENGRAM_PRESENCE=off``), and the delivery is written to the local activity
record. Neither can change the brief or keep the hook past its host timeout.
"""

from __future__ import annotations

import json
import os
import sys
import time

from ._log import log_failure

HOOK = "auto_inject_resume_brief"


def _apply_argv_env(argv: list[str]) -> None:
    """Promote ``--env KEY=VAL`` argv pairs into ``os.environ``."""
    i = 0
    while i < len(argv):
        if argv[i] == "--env" and i + 1 < len(argv):
            pair = argv[i + 1]
            if "=" in pair:
                key, _, value = pair.partition("=")
                key = key.strip()
                if key:
                    os.environ.setdefault(key, value)
            i += 2
            continue
        i += 1


def main(client: str = "claude_code") -> int:
    """``client``: who started the hook, for the activity record (Codex's entry passes its own)."""
    started = time.monotonic()
    try:
        # A session Engram itself started still gets the brief, but it is not
        # one of the user's sessions: no line for the user, no activity record.
        # Only the environment the hook was started in says so: the registered
        # command carries the same variable as ``--env`` for every session.
        own_session = os.environ.get("CLAUDE_INVOKED_BY", "").startswith("engram_")
        _apply_argv_env(sys.argv[1:])
        if os.environ.get("CLAUDE_INVOKED_BY") == "engram_recursive":
            print(json.dumps({"continue": True}))
            return 0
        if os.environ.get("CLAUDE_INVOKED_BY", "").startswith("engram_"):
            os.environ["CLAUDE_INVOKED_BY"] = "engram_recursive"
        from ._budget import HOOK_TIMEOUT_SECONDS, HOST_MARGIN_SECONDS, read_with_budget

        delivered: dict = {}  # what the brief lists, for the user's line and the record

        def read():
            from ._producer import _read_input
            from piia_engram.core import Engram
            hook_input = _read_input()
            cwd = hook_input.get("cwd", "")
            brief = Engram(read_only=True).get_resume_brief(
                project_folder=cwd if isinstance(cwd, str) else "", token_budget=1500)
            markdown = str(brief.get("markdown", "") or "")
            try:
                from . import _presence
                facts = _presence.brief_facts(markdown, brief.get("sections_included"))
                facts.update(session_id=hook_input.get("session_id"),
                             project=_presence.project_name(cwd), lang=_presence.language())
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
        output = {"continue": True}
        if markdown:
            output["hookSpecificOutput"] = {"hookEventName": "SessionStart",
                                             "additionalContext": markdown}
            line = "" if own_session else _user_line(delivered)
            if line:
                output["systemMessage"] = line
        print(json.dumps(output, ensure_ascii=True))
        if markdown and not own_session:
            _record(delivered, client, started + HOOK_TIMEOUT_SECONDS[HOOK] - HOST_MARGIN_SECONDS)
    except Exception as exc:
        log_failure(HOOK, "hook failed (" + type(exc).__name__ + ")")
        print(json.dumps({"continue": True}))
    return 0


def _user_line(delivered: dict) -> str:
    """The line shown to the user for a delivered brief; '' when switched off or on any error."""
    try:
        from . import _presence
        if not _presence.enabled():
            return ""
        return _presence.brief_line(delivered.get("counts"),
                                    delivered.get("lang") or _presence.language())
    except Exception:
        return ""


def _record(delivered: dict, client: str, give_up_at: float) -> None:
    """Write the delivered brief to the activity record, inside the time left before ``give_up_at``."""
    try:
        sys.stdout.flush()  # the answer is out before anything else is waited for
        from . import _presence
        _presence.record(
            _presence.EVENT_BRIEF, client=client, session_id=delivered.get("session_id") or "",
            project=delivered.get("project") or "", counts=delivered.get("counts"),
            items=delivered.get("items") or (),
            wait=_presence.wait_seconds(_presence.SESSION_RECORD_WAIT_SECONDS,
                                        give_up_at - time.monotonic()))
    except Exception:
        pass


if __name__ == "__main__":
    main()
