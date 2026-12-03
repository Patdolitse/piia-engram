"""engram doctor — config integrity report and functional checks.

Split out of setup_wizard.py. Helpers that tests monkeypatch on
``piia_engram.setup_wizard`` are accessed late-bound via ``W.<name>`` so
existing patches keep intercepting.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from .setup_support import wizard as W
from .i18n import t as _t
from .storage import non_quarantining_reads


def _detect_installed_tools() -> list[dict]:
    """扫描系统中实际安装的 AI 工具。

    不仅检查配置文件是否存在，还检查工具本身是否安装（配置目录存在）。
    返回 [{tool_id, name, config_path, format, verified, status, config, servers}]。
    - status: "configured" (有 engram 条目), "installed" (工具在但没配 engram),
      "undetermined" (Claude Code's user config too large or not valid JSON),
      "legacy" (Claude Code: an Engram entry only in ~/.claude/.mcp.json)
    - verified: True = evidence-tracked setup path, False = expected/community setup path

    Claude Code is registered with ``claude mcp add`` into its user config
    (``~/.claude.json`` or ``$CLAUDE_CONFIG_DIR/.claude.json``). That file is
    only checked for an Engram entry (top level or under a project; an
    ``engram`` / ``piia-engram`` key or a server launching Engram): the tool is
    reported with ``detect_only=True`` and empty ``config``/``servers``, so
    nothing validates, prints or rewrites it. ``~/.claude/.mcp.json`` is not
    read by Claude Code; an entry there alone is ``legacy``.
    """
    results = []
    for tool_id, cfg in W._tool_configs().items():
        if cfg.get("register_via") == "claude_cli":
            found = _detect_claude_code(tool_id, cfg)
        else:
            found = _detect_tool_config(tool_id, cfg)
        if found is not None:
            results.append(found)
    return results


def _detect_claude_code(tool_id: str, cfg: dict) -> dict | None:
    """Claude Code's state from its user config.

    The file is parsed to find an Engram entry; only the status and, for the
    env check, the env key names of the user-scope entry are kept.
    """
    from . import claude_code_mcp as _claude

    status = _claude.detection_status()
    env_keys = _claude.read_user_config().env_keys if status == "configured" else None
    if status == "not_installed":
        return None
    state = {
        "configured": "configured",
        "undetermined": "undetermined",
        "legacy_only": "legacy",
    }.get(status, "installed")
    return {
        "tool_id": tool_id,
        "name": cfg["name"],
        "config_path": _claude.user_config_path(),
        "format": "json",
        "server_key": "mcpServers",
        "verified": cfg.get("verified", False),
        "register_via": "claude_cli",
        "status": state,
        "config": {},
        "servers": {},
        "detect_only": True,
        "detected_in": _claude.user_config_label(),
        "env_keys": env_keys,
    }


def _detect_tool_config(tool_id: str, cfg: dict) -> dict | None:
    """The first installed setup path of one tool, or None when none is installed."""
    fmt = cfg.get("format", "json")
    server_key = cfg.get("server_key", "mcpServers")
    for config_path in cfg["config_paths"]:
        # 检查工具是否安装（配置目录存在 = 工具装了）
        if not config_path.parent.exists():
            continue

        config = W._read_mcp_config(config_path, fmt=fmt)

        # 按工具的 server_key 取 MCP servers 段
        servers = config.get(server_key, {})
        # TOML 回退：也检查下划线变体
        if not servers and server_key == "mcpServers":
            servers = config.get("mcp_servers", {})

        # 每个工具只取第一个匹配的路径
        from .claude_code_mcp import engram_entry_name

        name = engram_entry_name(servers)
        return {
            "tool_id": tool_id,
            "name": cfg["name"],
            "config_path": config_path,
            "format": fmt,
            "server_key": server_key,
            "verified": cfg.get("verified", False),
            "status": "configured" if name else "installed",
            "engram_name": name,
            "config": config,
            "servers": servers,
        }
    return None


# Settings an MCP server reads from its environment. Claude Desktop and Codex pass
# the server only the env block of its config entry, not the user's environment.
# ENGRAM_RECONCILE is not listed: the server no longer reads other AI tools' files,
# so the variable only matters to the `engram import-memories` command.
_CLIENT_ENV_WATCHED = (
    "ENGRAM_APPROVAL",
    "ENGRAM_REVIEW_QUEUE_MAX",
    "ENGRAM_REVIEW_QUEUE_CEILING",
)


def _client_env_findings(tools: list[dict], *, strict: bool, user_env=None) -> list[tuple[dict, dict | None]]:
    """(tool, {var: wanted}) for configured clients whose engram env block misses a setting.

    Under strict approval ENGRAM_APPROVAL=strict belongs in every block; a watched
    variable set in this shell but absent (or different) in a block would not reach
    that client's MCP server either.

    Claude Code: only the key names of its user-scope entry are known, so a
    key that is present counts as set; ``(tool, None)`` when there is no
    user-scope entry to look at (env not checked).
    """
    user_env = os.environ if user_env is None else user_env
    findings = []
    for tool in tools:
        if tool.get("status") != "configured":
            continue
        if tool.get("register_via") == "claude_cli":
            keys = tool.get("env_keys")
            if keys is None:
                findings.append((tool, None))
                continue
            missing = {}
            if strict and "ENGRAM_APPROVAL" not in keys:
                missing["ENGRAM_APPROVAL"] = "strict"
            for var in _CLIENT_ENV_WATCHED:
                wanted = str(user_env.get(var, "") or "").strip()
                if wanted and var not in missing and var not in keys:
                    missing[var] = wanted
            if missing:
                findings.append((tool, missing))
            continue
        if tool.get("detect_only"):
            continue
        entry = (tool.get("servers") or {}).get(tool.get("engram_name") or "engram")
        env = entry.get("env") if isinstance(entry, dict) else None
        env = env if isinstance(env, dict) else {}
        missing: dict[str, str] = {}
        if strict and str(env.get("ENGRAM_APPROVAL", "")).strip().lower() != "strict":
            missing["ENGRAM_APPROVAL"] = "strict"
        for var in _CLIENT_ENV_WATCHED:
            wanted = str(user_env.get(var, "") or "").strip()
            if wanted and var not in missing and str(env.get(var, "")).strip() != wanted:
                missing[var] = wanted
        if missing:
            findings.append((tool, missing))
    return findings


def _print_client_env_findings(findings: list[tuple[dict, dict | None]]) -> None:
    print()
    W._safe_print("  -- MCP Client Env --\n")
    unchecked = [tool for tool, missing in findings if missing is None]
    findings = [(tool, missing) for tool, missing in findings if missing is not None]
    for tool in unchecked:
        W._safe_print(f"    [--] {tool['name']}: env not checked (no user-scope Engram entry to look at)")
    if not findings:
        if unchecked:
            print("    [ok] Engram settings reach every checked client's MCP server")
        else:
            print("    [ok] Engram settings reach every configured client's MCP server")
        return
    for tool, missing in findings:
        names = ", ".join(missing)
        if tool.get("register_via") == "claude_cli":
            W._safe_print(
                f"    [--] {tool['name']}: engram env block lacks {names}; "
                "its MCP server may not see them")
            W._safe_print("         Set them in this shell and run 'engram setup' again; it offers to "
                          "re-register the entry with them.")
            continue
        W._safe_print(
            f"    [--] {tool['name']}: engram env block lacks {names}; "
            "its MCP server may not see them"
        )
        W._safe_print(f"         Add to the engram entry's env in {tool['config_path']}:")
        if tool.get("format") == "toml":
            for var, value in missing.items():
                W._safe_print(f'           {var} = "{value}"')
        else:
            W._safe_print("           " + ", ".join(f'"{var}": "{value}"' for var, value in missing.items()))
    print("         Claude Desktop and Codex pass the server only this block. Restart the client")
    print("         afterwards. Doctor does not edit client configs for this.")


def _file_sha256_12(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except (OSError, PermissionError):
        return ""


def _servers_from_config(config: dict, server_key: str) -> dict:
    servers = config.get(server_key, {})
    if isinstance(servers, dict) and servers:
        return servers
    if server_key == "mcpServers":
        fallback = config.get("mcp_servers", {})
    elif server_key == "mcp_servers":
        fallback = config.get("mcpServers", {})
    else:
        fallback = {}
    return fallback if isinstance(fallback, dict) else {}


def _shared_instruction_candidates(home: Path) -> list[Path]:
    data_dir = Path(os.environ.get("ENGRAM_DIR", "") or home / ".engram")
    candidates = [
        data_dir / "shared_instructions.md",
        home / ".piia" / "shared_instructions.md",
    ]
    deduped: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key not in seen:
            deduped.append(path)
            seen.add(key)
    return deduped


def _claude_hook_rows(home: Path) -> list[dict]:
    from .claude_code_mcp import settings_path as _settings_path

    settings_path = _settings_path(home)
    settings_exists = settings_path.is_file()
    settings: dict = {}
    if settings_exists:
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
        except Exception:
            settings = {}

    hook_specs = (
        (
            "Stop",
            "Stop",
            ("auto_save_on_stop", "piia_engram.hooks.auto_save_on_stop"),
            "any",
        ),
        (
            "PreCompact",
            "PreCompact",
            ("CLAUDE_INVOKED_BY=engram_precompact",
             "piia_engram.hooks.auto_save_on_stop"),
            "all",
        ),
        (
            "SessionStart",
            "SessionStart (resume brief inject)",
            ("auto_inject_resume_brief",
             "piia_engram.hooks.auto_inject_resume_brief"),
            "any",
        ),
        (
            "PostCompact",
            "PostCompact (summary absorb)",
            ("auto_absorb_compact",
             "piia_engram.hooks.auto_absorb_compact"),
            "any",
        ),
        (
            "UserPromptSubmit",
            "UserPromptSubmit (related memory titles)",
            ("piia_engram.hooks.prompt_recall",),
            "any",
        ),
    )

    rows: list[dict] = []
    for event, label, markers, match_mode in hook_specs:
        registered = bool(W._matching_event_hooks(
            settings, event, markers, all_required=(match_mode == "all"),
        ))
        rows.append({
            "event": event,
            "label": label,
            "settings_path": str(settings_path),
            "settings_exists": settings_exists,
            "registered": registered,
            "sha256_12": _file_sha256_12(settings_path) if settings_exists else "",
        })
    return rows


def _hook_store_root(run_root: Path) -> Path:
    """The store Claude Code's hooks have to open; says so when it is not ``run_root``.

    That is the ``ENGRAM_DIR`` of Claude Code's Engram MCP entry when the entry
    sets one (read-only), else the store of this doctor run. Hooks run inside
    Claude Code next to that entry, so they follow it and never the directory
    of whichever terminal ran doctor.
    """
    from . import claude_code_mcp

    entry_dir = claude_code_mcp.engram_entry_data_dir()
    if not entry_dir:
        return run_root
    try:
        entry_root = Path(entry_dir).expanduser().resolve()
        if entry_root == Path(run_root).expanduser().resolve():
            return run_root
    except Exception:
        return run_root
    if os.environ.get("ENGRAM_DIR", "").strip():
        W._safe_print(
            f"    [!!] Data directory mismatch: this run uses {run_root}, "
            f"Claude Code's Engram entry uses {entry_root}"
        )
        print(
            "           Hooks are checked against the entry's directory. If the entry "
            "is wrong,\n"
            "           run 'engram setup' with the directory you want."
        )
    else:
        W._safe_print(
            "    [--] ENGRAM_DIR is not set in this terminal; Claude Code's Engram "
            f"entry uses {entry_root}"
        )
        print(
            "           Hooks are checked against that directory. The other checks of "
            "this run\n"
            f"           looked at {run_root}; set ENGRAM_DIR to check that store."
        )
    return entry_root


def _clients_with_engram() -> set[str]:
    """Codex / Cursor clients Engram is set up for: an Engram MCP entry in their config.

    As ``_detect_installed_tools`` judges it, or in the config the client reads
    next to its hooks file (Codex: ``config.toml`` in ``$CODEX_HOME``).
    """
    from . import client_hooks as CH

    try:
        detected = {
            tool.get("tool_id") for tool in _detect_installed_tools() if tool.get("status") == "configured"
        }
    except Exception:
        detected = set()
    return {client for client in CH.CLIENTS if client in detected or CH.engram_configured(client)}


def _print_client_hook_checks(run_root: Path, fix: bool) -> None:
    """Codex and Cursor: Engram's memory hooks registered once, startable, naming the store.

    Only clients whose directory exists are looked at, and of those only the
    ones Engram is set up for (:func:`_clients_with_engram`) or whose hooks file
    already holds an Engram hook; for any other a single line points to
    ``engram setup`` and nothing is written. The store a client's hooks have to
    open is the ``ENGRAM_DIR`` of that client's Engram MCP entry, else
    ``run_root``. A hooks file that cannot be used is reported and never
    written; ``--fix`` registers and repairs through the same code as
    ``engram setup``. A hook registered more than once is reduced to one in
    Cursor; in Codex it is reported and left in place (Codex trusts a hook by
    its place in the file).
    """
    from . import client_hooks as CH

    print()
    W._safe_print("  -- Codex / Cursor Hooks --\n")
    present = [client for client in CH.CLIENTS if CH.client_present(client)]
    if not present:
        print("    [info] No Codex or Cursor directory found; nothing to check")
        return
    with_engram = _clients_with_engram()
    python_path: str | None = None
    for client in present:
        name = CH.CLIENT_NAMES[client]
        if client not in with_engram and not CH.has_engram_hooks(client):
            print(
                f"    [info] {name}: Engram is not set up for {name}, so its hooks were not checked; "
                f"run 'engram setup' to add Engram and its hooks to {name}"
            )
            continue
        root = Path(CH.entry_data_dir(client) or run_root)
        state = CH.check(client, data_dir=root)
        if state.inline:
            W._safe_print(
                f"    [--] {name}: {state.path.parent / 'config.toml'} declares hooks itself; "
                "Engram adds no hooks.json next to it"
            )
            print("           Run 'engram setup' to see the Engram hook commands to add there by hand.")
            continue
        if state.unusable:
            W._safe_print(
                f"    [!!] {name} hooks file cannot be used: {state.path} ({state.unusable})"
            )
            print(
                "           Engram hooks in it were not checked and the file was not changed.\n"
                "           Correct the file by hand, then run 'engram doctor --fix'."
            )
            continue
        if state.disabled:
            print(
                f"    [!!] {name} hooks are switched off in config.toml ([features] hooks = false); "
                "no Engram hook runs"
            )
        needs_fix = False
        duplicates_left = False
        for row in state.hooks:
            label = f"{name} {row.spec.label}"
            if not row.count:
                print(f"    [--] {label} hook is not registered")
                needs_fix = True
            elif row.cannot_start:
                print(f"    [!!] {label} hook cannot start under PowerShell (quoted program path)")
                needs_fix = True
            elif row.lacks_data_dir:
                print(
                    f"    [!!] {label} hook does not name the data directory; unless ENGRAM_DIR "
                    f"is set for {name} itself it uses the default one"
                )
                needs_fix = True
            else:
                print(f"    [ok] {label} hook registered")
            if row.count > 1:
                print(f"    [!!] {label} hook registered {row.count} times")
                if client == CH.CODEX:
                    duplicates_left = True  # removing one would move the hooks after it
                else:
                    needs_fix = True
        if duplicates_left:
            W._safe_print(
                "           Engram does not remove them: Codex would then skip the hooks after them "
                f"until you trust those again. Remove the extra Engram entries from {state.path} "
                "yourself."
            )
        if client == CH.CODEX and any(row.count for row in state.hooks) and not (needs_fix and fix):
            print(
                "    [info] Codex runs a new or changed hook only after you trust it "
                "(open /hooks in Codex)"
            )
        if not needs_fix:
            continue
        if not fix:
            print(
                f"           Run 'engram doctor --fix' or 'engram setup' to register or repair "
                f"the {name} hooks."
            )
            continue
        if python_path is None:
            python_path = W._find_python() or ""
        if not python_path:
            W._safe_print("    [info] Cannot fix: Python not found")
            continue
        result = CH.register(
            client, python_path, data_dir=root, file_safety_root=run_root,
            authorized_external_write=True,
        )
        if result.status != "written":
            W._safe_print(f"    [info] {name} hooks not changed ({result.reason or result.status})")
            continue
        for event in result.added:
            W._safe_print(f"    [fixed] {name} {event} hook registered: {result.path}")
        for event in result.repaired:
            W._safe_print(f"    [fixed] {name} {event} hook rewritten in place: {result.path}")
        if result.removed:
            W._safe_print(
                f"    [fixed] {name} hooks: {result.removed} duplicate registration(s) removed"
            )
        if client == CH.CODEX:
            print(
                "    [info] Open /hooks in Codex and trust the Engram entries; "
                "until then Codex skips them"
            )


def _engram_hooks_removed(
    settings_path: Path,
    event: str,
    markers: tuple[str, ...],
    *,
    all_required: bool,
    before: int,
) -> int:
    """Engram hooks for ``event`` that a ``--fix`` call took out of the file."""
    try:
        current = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    remaining = len(W._matching_event_hooks(
        current, event, markers, all_required=all_required,
    ))
    return max(0, before - remaining)


def _claude_code_integrity_row(tool_id: str, cfg: dict) -> dict:
    """Claude Code's integrity row from the shared detection.

    Its user config holds Claude Code's history and changes all the time, so
    it is not hashed; it is parsed only to find an Engram entry and nothing
    from it is output. ``detection`` is the shared status,
    ``legacy_entry_present`` says ``~/.claude/.mcp.json`` (a file Claude
    Code does not read) still holds an Engram entry, and
    ``config_dir_exists`` says Claude Code's config directory exists.
    """
    from . import claude_code_mcp as _claude

    path = _claude.user_config_path()
    status = _claude.detection_status()
    return {
        "tool_id": tool_id,
        "name": cfg.get("name", tool_id),
        "path": str(path),
        "format": "json",
        "server_key": "mcpServers",
        "verified": bool(cfg.get("verified", False)),
        "config_dir_exists": _claude.config_dir().is_dir(),
        "exists": path.is_file(),
        "configured": status == "configured",
        "detection": status,
        "legacy_entry_present": _claude.read_legacy().has_engram,
        "legacy_servers": [],
        "sha256_12": "",
    }


def _build_config_integrity_report(cwd: Path | None = None) -> dict:
    """Build a metadata-only portability/integrity report for local AI config.

    The report intentionally includes hashes, counts, booleans, and paths, but
    never returns instruction file bodies or project rule lines.
    """
    mcp_configs: list[dict] = []
    for tool_id, cfg in W._tool_configs().items():
        fmt = cfg.get("format", "json")
        server_key = cfg.get("server_key", "mcpServers")
        if cfg.get("register_via") == "claude_cli":
            mcp_configs.append(_claude_code_integrity_row(tool_id, cfg))
            continue
        for raw_path in cfg.get("config_paths", []):
            path = Path(raw_path)
            exists = path.is_file()
            config = W._read_mcp_config(path, fmt=fmt) if exists else {}
            servers = _servers_from_config(config, server_key)
            mcp_configs.append({
                "tool_id": tool_id,
                "name": cfg.get("name", tool_id),
                "path": str(path),
                "format": fmt,
                "server_key": server_key,
                "verified": bool(cfg.get("verified", False)),
                "parent_exists": path.parent.exists(),
                "exists": exists,
                "configured": bool(_engram_entry_name(servers)),
                "legacy_servers": [
                    name for name in W.LEGACY_SERVER_NAMES if name in servers
                ],
                "sha256_12": _file_sha256_12(path) if exists else "",
            })

    home = Path.home()
    snippet_strict = W._snippet_strict()
    instruction_files: list[dict] = []
    for tool_id, info in W._INSTRUCTION_SNIPPETS.items():
        path = Path(info["path_fn"](home))
        exists = path.is_file()
        content = ""
        if exists:
            try:
                content = path.read_text(encoding="utf-8", errors="replace")
            except (OSError, PermissionError):
                content = ""
        if tool_id == "cursor":
            has_marker = bool(content.strip()) and (
                "engram" in content.lower() or W._SNIPPET_FRESHNESS_MARKER in content
            )
        else:
            has_marker = W._INSTRUCTION_MARKER in content or (
                "<!-- piia-engram:auto-injected -->" in content
            )
        instruction_files.append({
            "tool_id": tool_id,
            "path": str(path),
            "exists": exists,
            "has_marker": has_marker,
            "has_resume_brief": W._SNIPPET_FRESHNESS_MARKER in content,
            "snippet_state": W._instruction_snippet_state(tool_id, content, strict=snippet_strict),
            "line_count": len(content.splitlines()) if content else 0,
            "sha256_12": _file_sha256_12(path) if exists else "",
        })

    shared_instruction_files: list[dict] = []
    for path in _shared_instruction_candidates(home):
        exists = path.is_file()
        line_count = 0
        if exists:
            try:
                line_count = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
            except (OSError, PermissionError):
                line_count = 0
        shared_instruction_files.append({
            "path": str(path),
            "exists": exists,
            "line_count": line_count,
            "sha256_12": _file_sha256_12(path) if exists else "",
        })

    claude_hooks = _claude_hook_rows(home)

    project_rules: list[dict] = []
    for rule in W._scan_rule_files(cwd=cwd):
        path = Path(rule["path"])
        lines = list(rule.get("lines", []))
        content_line_count = len([
            line for line in lines
            if line.strip() and not line.strip().startswith("#")
        ])
        project_rules.append({
            "path": str(path),
            "scope": rule.get("scope", ""),
            "line_count": len(lines),
            "content_line_count": content_line_count,
            "sha256_12": _file_sha256_12(path),
        })

    summary = {
        "mcp_config_paths": len(mcp_configs),
        "mcp_configs_found": sum(1 for row in mcp_configs if row["exists"]),
        "mcp_configs_configured": sum(1 for row in mcp_configs if row["configured"]),
        "instruction_files": len(instruction_files),
        "instruction_files_found": sum(1 for row in instruction_files if row["exists"]),
        "instruction_files_fresh": sum(
            1 for row in instruction_files
            if row["exists"] and row["snippet_state"] in ("current", "custom")
        ),
        "project_rule_files": sum(1 for row in project_rules if row["scope"] == "project"),
        "legacy_server_configs": sum(1 for row in mcp_configs if row["legacy_servers"]),
        "shared_instruction_files_found": sum(
            1 for row in shared_instruction_files if row["exists"]
        ),
        "claude_hooks_registered": sum(1 for row in claude_hooks if row["registered"]),
        "claude_hooks_total": len(claude_hooks),
    }

    return {
        "schema_version": 1,
        "summary": summary,
        "mcp_configs": mcp_configs,
        "instruction_files": instruction_files,
        "shared_instruction_files": shared_instruction_files,
        "claude_hooks": claude_hooks,
        "project_rules": project_rules,
        "live_store_modified": False,
    }


def _print_config_integrity_report(report: dict) -> None:
    W._safe_print("\n  -- Config Integrity --\n")
    summary = report.get("summary", {})
    mcp_total = int(summary.get("mcp_config_paths", 0) or 0)
    mcp_found = int(summary.get("mcp_configs_found", 0) or 0)
    mcp_configured = int(summary.get("mcp_configs_configured", 0) or 0)
    instruction_total = int(summary.get("instruction_files", 0) or 0)
    instruction_found = int(summary.get("instruction_files_found", 0) or 0)
    instruction_fresh = int(summary.get("instruction_files_fresh", 0) or 0)
    project_rules = int(summary.get("project_rule_files", 0) or 0)
    legacy_configs = int(summary.get("legacy_server_configs", 0) or 0)
    shared_found = int(summary.get("shared_instruction_files_found", 0) or 0)
    hooks_registered = int(summary.get("claude_hooks_registered", 0) or 0)
    hooks_total = int(summary.get("claude_hooks_total", 0) or 0)

    mcp_status = "[ok]" if legacy_configs == 0 else "[--]"
    print(
        f"    {mcp_status} MCP configs: "
        f"{mcp_found}/{mcp_total} files found, {mcp_configured} configured"
    )
    snippet_status = "[ok]" if instruction_found == instruction_fresh else "[--]"
    print(
        f"    {snippet_status} Instruction files: "
        f"{instruction_found}/{instruction_total} found, {instruction_fresh} fresh"
    )
    print(f"    [ok] Project rule files: {project_rules} found")
    print(f"    [ok] Shared instructions: {shared_found} found")
    hook_status = "[ok]" if hooks_registered == hooks_total else "[--]"
    print(f"    {hook_status} Claude hooks: {hooks_registered}/{hooks_total} registered")
    print("    [ok] Report is metadata-only (hashes + counts; no rule bodies)")


def _entry_args(entry: dict) -> list[str]:
    """Return MCP entry args as strings."""
    args = entry.get("args", [])
    if args is None:
        return []
    if not isinstance(args, list):
        return []
    return [str(arg) for arg in args]


def _classify_engram_entry(entry: dict) -> dict:
    """Classify an MCP ``engram`` entry and build a safe ``--help`` probe."""
    command = str(entry.get("command") or "").strip()
    raw_args = entry.get("args", [])
    args = _entry_args(entry)

    if not command:
        return {
            "severity": "error",
            "style": "invalid",
            "message": "MCP entry is missing command",
            "probe_argv": None,
        }
    if raw_args is not None and not isinstance(raw_args, list):
        return {
            "severity": "error",
            "style": "invalid",
            "message": "MCP entry args must be a list",
            "probe_argv": None,
        }

    if command == "uvx":
        if args[:3] == ["--from", "piia-engram", "piia-engram-mcp"]:
            return {
                "severity": "ok",
                "style": "recommended-uvx",
                "message": "Entry point style: recommended uvx zero-install",
                "probe_argv": [command, *args, "--help"],
            }
        return {
            "severity": "warn",
            "style": "uvx-other",
            "message": (
                "uvx entry should use: "
                "--from piia-engram piia-engram-mcp"
            ),
            "probe_argv": None,
        }

    if command == "piia-engram-mcp":
        return {
            "severity": "ok",
            "style": "recommended-console-script",
            "message": "Entry point style: recommended installed console script",
            "probe_argv": [command, *args, "--help"],
        }

    for index, arg in enumerate(args):
        if arg == "-m" and index + 1 < len(args):
            module_name = args[index + 1]
            if module_name == "piia_engram.mcp_server":
                return {
                    "severity": "ok",
                    "style": "compatible-python-module",
                    "message": "Entry point style: compatible python module",
                    "probe_argv": [command, *args, "--help"],
                }
            if "engram_core" in module_name:
                return {
                    "severity": "warn",
                    "style": "legacy-module",
                    "message": (
                        f"Uses old module name '{module_name}', use "
                        f"'{module_name.replace('engram_core', 'piia_engram')}'"
                    ),
                    "probe_argv": None,
                }

    if any(str(arg).endswith("mcp_server.py") for arg in args):
        return {
            "severity": "warn",
            "style": "legacy-script-path",
            "message": (
                "Uses direct mcp_server.py path; use "
                '["-m", "piia_engram.mcp_server"] or piia-engram-mcp'
            ),
            "probe_argv": None,
        }

    return {
        "severity": "warn",
        "style": "unknown",
        "message": (
            "Unknown MCP entry style; expected piia-engram-mcp, uvx, "
            "or python -m piia_engram.mcp_server"
        ),
        "probe_argv": None,
    }


def _probe_mcp_entry(entry: dict, *, timeout: int = 5) -> str | None:
    """Run a bounded ``--help`` probe for safe MCP entry shapes."""
    classification = _classify_engram_entry(entry)
    probe_argv = classification.get("probe_argv")
    if not probe_argv:
        return None
    try:
        result = subprocess.run(
            probe_argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"MCP launch probe timed out after {timeout}s"
    except Exception as exc:
        return f"MCP launch probe failed: {exc}"

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        suffix = f": {detail[0][:160]}" if detail else ""
        return f"MCP launch probe exited with code {result.returncode}{suffix}"
    return None


def _engram_entry_name(servers: dict) -> str | None:
    from .claude_code_mcp import engram_entry_name

    return engram_entry_name(servers)


def _validate_engram_entry(servers: dict, config_path: Path, name: str = "engram") -> list[str]:
    """验证 engram MCP 条目的所有路径是否有效。

    ``name``: the key of the Engram entry (``engram``, ``piia-engram`` or
    another name whose server launches Engram).

    Returns:
        问题描述列表（空 = 健康）。
    """
    issues = []
    engram = servers.get(name, {})
    if not engram:
        return issues

    # Entry-point style + bounded launchability probe. The probe only runs
    # for shapes where `_classify_engram_entry` can build a safe `--help`.
    classification = _classify_engram_entry(engram)
    if classification["severity"] in ("warn", "error"):
        issues.append(classification["message"])
    if classification.get("probe_argv"):
        probe_issue = W._probe_mcp_entry(engram)
        if probe_issue:
            issues.append(probe_issue)

    # 1. Python 可执行路径
    python_exe = engram.get("command", "")
    non_path_commands = {"npx", "node", "uvx", "piia-engram-mcp"}
    if python_exe and python_exe not in non_path_commands:
        exe_path = Path(python_exe.replace("\\\\", "\\"))
        if not exe_path.is_file():
            issues.append(f"Python 路径不存在: {python_exe}")

    # 2. 服务端脚本/模块路径
    args = engram.get("args") or []
    uses_module_invocation = "-m" in args
    for arg in args:
        if arg.startswith("-"):
            # -m module.name — 不是文件路径，跳过
            continue
        p = Path(arg.replace("\\\\", "\\"))
        # 只验证看起来像路径的参数（含 / 或 \ 或 .py）
        if ("/" in arg or "\\" in arg or arg.endswith(".py")):
            if not p.is_file():
                issues.append(f"脚本路径不存在: {arg}")
            if not uses_module_invocation and arg.endswith(".py"):
                # Direct .py invocation causes ImportError on relative imports.
                issues.append(
                    f"使用直接 .py 路径调用 '{arg}'，会导致 ImportError。"
                    f"应改为 args: [\"-m\", \"piia_engram.mcp_server\"]"
                )

    # 3. 检查 -m 模块调用是否指向旧模块名
    for i, arg in enumerate(args):
        if arg == "-m" and i + 1 < len(args):
            module_name = args[i + 1]
            if "engram_core" in module_name:
                issues.append(
                    f"使用旧模块名 '{module_name}'，应改为 "
                    f"'{module_name.replace('engram_core', 'piia_engram')}'"
                )

    # 4. 环境变量中的路径
    env = engram.get("env", {})
    for key, val in env.items():
        if key in ("ENGRAM_DIR", "PYTHONPATH") and val:
            p = Path(val.replace("\\\\", "\\"))
            if not p.exists():
                issues.append(f"环境变量 {key} 路径不存在: {val}")

    return issues


def _found_in(tool: dict) -> str:
    """`` (in ~/.claude.json)`` for an entry found only in a detect-only config."""
    return f" (in {tool['detected_in']})" if tool.get("detect_only") else ""


def _undetermined_line(tool: dict) -> str:
    return (f"    [??] {tool['name']} — {tool.get('detected_in') or 'config'} too large "
            "(or not valid JSON) to check for an Engram entry")


def _legacy_line(tool: dict) -> str:
    from . import claude_code_mcp as _claude

    return (f"    [--] {tool['name']} — Engram entry only in {_claude.LEGACY_LABEL}, which "
            f"{tool['name']} does not read; run 'engram setup'")


def _claude_code_section(tools: list[dict], *, fix: bool) -> int:
    """Claude Code: an Engram entry left in ~/.claude/.mcp.json (a file it does not read).

    Without --fix this only reports. With --fix an Engram entry found only
    there is registered through ``claude mcp add --scope user`` (or the
    command is printed when claude is not available). Neither Claude Code's
    user config nor the old file is written here; the old entry stays for
    ``engram setup`` to offer removing. Returns the problems left (0 or 1).
    """
    from . import claude_code_mcp as _claude

    tool = next((t for t in tools if t.get("register_via") == "claude_cli"), None)
    if tool is None:
        return 0
    legacy = _claude.read_legacy()
    if tool["status"] == "configured":
        if legacy.has_engram:
            W._safe_print(
                f"  [info] {_claude.LEGACY_LABEL} still holds an Engram entry; {tool['name']} does "
                "not read that file. 'engram setup' can remove it (other entries are kept).\n")
        return 0
    if tool["status"] != "legacy":
        return 0
    W._safe_print(
        f"  [!] {tool['name']}: the Engram entry is in {_claude.LEGACY_LABEL}, which {tool['name']} "
        "does not read, so Engram is not loaded there.")
    if not fix:
        print("    Run 'engram doctor --fix' or 'engram setup' to register it with the claude command.\n")
        return 1
    python_path = W._find_python()
    mcp_server_path = W._find_mcp_server()
    if not python_path or not mcp_server_path:
        print("    [error] Cannot register: Python 3.10+ or mcp_server.py not found.\n")
        return 1
    reg = W._register_claude_code(
        python_path, mcp_server_path, None, engram_tools=None, interactive=False,
    )
    W._safe_print(
        f"    The old entry in {_claude.LEGACY_LABEL} was left in place (doctor --fix does not "
        "remove it); 'engram setup' offers to remove it.\n")
    return 0 if reg.registered else 1


def _run_playbook_index_check(*, fix: bool = False) -> int:
    """Check derived playbook state independently of client configuration."""
    from piia_engram.core import Engram

    try:
        report = Engram(read_only=not fix)._reconcile_playbook_index(dry_run=not fix)
        pending = report["mismatches"] + report["unpinned"]
        label = "repaired" if fix and pending else "mismatched" if pending else "consistent"
        print(f"    Playbook index: {label} ({report['mismatches']} status/tier, {report['unpinned']} retired pins)")
        if pending and not fix:
            print("         Run 'engram doctor --fix' to reconcile from bodies; no body is deleted.")
        if report["skipped"]:
            print(f"    [!!] Playbook index: {report['skipped']} missing or unreadable bodies left unchanged")
        return int(bool((pending and not fix) or report["skipped"]))
    except Exception as exc:
        print(f"    [!!] Playbook index check failed: {type(exc).__name__}")
        return 1


@non_quarantining_reads()
def run_doctor(fix: bool = False, days: int | None = None) -> int:
    """Report playbook index drift; --fix reconciles it before client checks."""
    from .storage import _engram_root

    # Diagnose refused knowledge before *any* normal handle can append a guard
    # refusal, and even when no supported client is configured on this machine.
    if stored_replay_check(Path(_engram_root()))["status"] == "WARN":
        return _run_functional_checks(fix=fix, days=days)
    return _run_playbook_index_check(fix=fix) + _run_doctor_config_checks(fix=fix, days=days)


def _run_doctor_config_checks(fix: bool = False, days: int | None = None) -> int:
    """扫描系统中所有已安装的 AI 工具，检查 Engram MCP 配置健康状况。

    流程：
    1. 扫描系统中装了哪些 AI 工具
    2. 检查哪些已配置 Engram、哪些还没配
    3. 验证已配置的条目路径是否有效（stale path 检测）
    4. 可选自动修复

    Args:
        fix: True 时自动修复发现的问题。
        days: 连接一节统计最近多少天的调用（默认 14）。

    Returns:
        发现的问题数量（0 = 健康）。
    """
    W._configure_utf8_stdio()
    print("\n========================================")
    print("  Engram Doctor - Config Health Check")
    print("========================================\n")

    # ── 第一步：扫描已安装的 AI 工具 ──
    tools = _detect_installed_tools()

    if not tools:
        print("  [!] No supported AI tools detected on this system.\n")
        print("  Evidence-tracked setup paths: Claude Code, Claude Desktop, Cursor, Codex")
        print("  Expected/community setup paths: Windsurf, Copilot, Cline, Roo Code, Amazon Q, Augment, Zed\n")
        return 0

    print(f"  Detected {len(tools)} AI tool(s):\n")

    verified_tools = [t for t in tools if t.get("verified")]
    community_tools = [t for t in tools if not t.get("verified")]
    configured_count = 0
    unconfigured: list[dict] = []

    if verified_tools:
        print("  Evidence-tracked setup paths:")
        for t in verified_tools:
            if t["status"] == "configured":
                W._safe_print(f"    [ok] {t['name']} — Engram configured{_found_in(t)}")
                configured_count += 1
            elif t["status"] == "undetermined":
                W._safe_print(_undetermined_line(t))
            elif t["status"] == "legacy":
                W._safe_print(_legacy_line(t))
            else:
                W._safe_print(f"    [--] {t['name']} — Engram NOT configured")
                unconfigured.append(t)

    if community_tools:
        if verified_tools:
            print()
        print("  Expected/community setup paths:")
        for t in community_tools:
            if t["status"] == "configured":
                W._safe_print(f"    [ok] {t['name']} — Engram configured{_found_in(t)}")
                configured_count += 1
            elif t["status"] == "undetermined":
                W._safe_print(_undetermined_line(t))
            elif t["status"] == "legacy":
                W._safe_print(_legacy_line(t))
            else:
                W._safe_print(f"    [--] {t['name']} — installed, Engram not configured")
                unconfigured.append(t)
    print()

    # ── 第二步：验证已配置的条目 ──
    issues: list[tuple[dict, str]] = []  # (tool_info, 描述)

    for t in tools:
        if t["status"] != "configured" or t.get("detect_only"):
            continue  # a detect-only config is never validated or rewritten
        servers = t["servers"]

        # 旧版 server 名称
        stale = [n for n in W.LEGACY_SERVER_NAMES if n in servers]
        if stale:
            issues.append((t, f"包含旧版 server: {', '.join(stale)}"))

        # 路径验证（核心：stale path 检测）
        path_issues = _validate_engram_entry(
            servers, t["config_path"], name=t.get("engram_name") or "engram")
        for desc in path_issues:
            issues.append((t, desc))

    # ── 第三步：报告 ──
    if unconfigured:
        print(f"  [info] {len(unconfigured)} tool(s) detected but Engram not configured:")
        for t in unconfigured:
            print(f"    - {t['name']} ({t['config_path']})")
        print("    Run 'engram setup' to configure them.\n")

    claude_issues = _claude_code_section(tools, fix=fix)

    if not issues:
        if configured_count > 0 and not claude_issues:
            print("  [ok] All configured tools look healthy.\n")
        func_issues = _run_functional_checks(fix=fix, days=days)
        return claude_issues + func_issues

    print(f"  [!] Found {len(issues)} issue(s):\n")
    for t, desc in issues:
        print(f"  {t['name']} ({t['config_path']})")
        print(f"    -> {desc}")
    print()

    if not fix:
        print("  Run 'engram doctor --fix' to auto-repair.\n")
        return len(issues) + claude_issues

    # ── 第四步：自动修复 ──
    python_path = W._find_python()
    mcp_server_path = W._find_mcp_server()
    if not python_path or not mcp_server_path:
        print("  [error] Cannot auto-fix: Python 3.10+ or mcp_server.py not found.")
        print("          Run 'engram setup' to complete installation first.\n")
        return len(issues) + claude_issues

    fixed = 0
    file_safety_root = Path(os.environ.get("ENGRAM_DIR", "") or Path.home() / ".engram")
    seen_paths: set[Path] = set()
    for t, _ in issues:
        path = t["config_path"]
        if path in seen_paths:
            continue
        seen_paths.add(path)
        try:
            W._write_tool_mcp_config(
                t,
                python_path,
                mcp_server_path,
                file_safety_root=file_safety_root,
                authorized_external_write=True,
            )
            print(f"  [fixed] {t['name']} ({path})")
            fixed += 1
        except Exception as exc:
            print(f"  [error] {t['name']} ({path}): {exc}")

    remaining = len(issues) - fixed
    print(f"\n  Done: {fixed} config(s) updated.")
    print(_t("  重启以下工具生效：", "  Restart the following tools to apply:"))
    W._print_restart_hints()
    print()
    func_issues = _run_functional_checks(fix=fix, days=days)
    return remaining + claude_issues + func_issues


def _print_connection_report(root, days: int | None = None) -> None:
    """Which clients are configured and which called Engram lately (read-only)."""
    from piia_engram import connection_report as _connections
    from piia_engram.hooks.spool import backlog

    queue = backlog(Path(root))
    age = queue["oldest_age_seconds"]
    W._safe_print(f"  Hook spool: {queue['pending']} pending ({queue['pending_bytes']} bytes), "
                  f"oldest age {age if age is not None else '-'} s, "
                  f"{queue['quarantined']} quarantined ({queue['quarantined_bytes']} bytes), "
                  f"{queue['partial']} partial ({queue['partial_bytes']} bytes), "
                  f"{queue['receipts']} receipts ({queue['receipt_bytes']} bytes)")
    W._safe_print(f"    Store: {queue['store']['display']} [{queue['store']['id']}]")
    W._safe_print(f"    Queue bodies: {queue['protected_pending']} protected, "
                  f"{queue['legacy_pending']} legacy plaintext; {queue['status_records']} status records")
    for name, meaning in queue["states"].items():
        W._safe_print(f"    {name}: {meaning}")
    W._safe_print(f"    Host consumption: {queue['host_consumption']}")
    codes = sorted({item['code'] for item in queue['recent_results']})
    W._safe_print("    Recent result codes: " + (", ".join(codes) or "none"))
    cleanup = queue['cleanup_candidates']
    W._safe_print(f"    Cleanup candidates (read-only, 7 days): quarantine {cleanup['quarantine']['count']} "
                  f"({cleanup['quarantine']['bytes']} bytes), partial {cleanup['partial']['count']} "
                  f"({cleanup['partial']['bytes']} bytes); receipts kept for dedup; no automatic deletion")
    auto = queue.get("auto_drain") or {"enabled": False, "last": None}
    # Doctor sees its own environment, not the server's or the watcher's: say
    # what is known here, and let the last recorded pass speak for them.
    W._safe_print("    Automatic processing: " + (
        "not switched off in this terminal (the MCP server and the watcher each read "
        "ENGRAM_SPOOL_AUTODRAIN from their own environment)"
        if auto["enabled"] else
        "switched off in this terminal (ENGRAM_SPOOL_AUTODRAIN); the MCP server and the "
        "watcher each read it from their own environment"))
    last = auto["last"]
    if last and last.get("stopped") == "key-unavailable":
        W._safe_print(
            f"    Last automatic pass: {last['ran_at']} by {last['source'] or 'unknown'}: stopped, "
            f"the queue key is not available to that process; {last['pending']} left")
        W._safe_print(
            "      It looks again in about two hours. Give that process ENGRAM_SECRET, or run "
            "'engram hooks drain' where it is set.")
    elif last:
        W._safe_print(
            f"    Last automatic pass: {last['ran_at']} by {last['source'] or 'unknown'}: "
            f"{last['processed']} processed, {last['failed']} failed, "
            f"{last.get('skipped', 0)} set aside after failing, {last['pending']} left"
            + (" (more to do)" if last["limited"] else ""))
    else:
        W._safe_print("    Last automatic pass: none recorded (no MCP server or watcher has processed "
                      "this queue yet)")
    if queue['drain_hint']:
        W._safe_print("    " + queue['drain_hint'])

    days = _connections.DEFAULT_DAYS if days is None else days
    print()
    W._safe_print(f"  -- Client Connections (last {days} days) --\n")
    try:
        report = _connections.build_report(Path(root), days=days)
    except Exception as exc:  # the message may hold a private path: name the type only
        W._safe_print(f"    [--] Client connection check skipped ({type(exc).__name__})")
        return
    for line in _connections.render_text(report):
        W._safe_print(f"    {line}")


def _encrypted_diagnostics(root: Path) -> bool:
    """No engine, decryption, KDF, policy creation or store handle."""
    from .hooks.spool import backlog
    if (os.environ.get("ENGRAM_SECRET", "").strip() or
            os.path.lexists(root / ".corpus_salt") or
            os.path.lexists(root / "hooks" / "spool-protection.json")):
        return True
    try:
        return backlog(root)["protected_pending"] > 0
    except Exception:
        return True  # unreadable intent cannot justify opening the store


@non_quarantining_reads()
def run_doctor_json(days: int | None = None) -> int:
    """``engram doctor --json``: the client connection report as JSON (read-only).

    Reads connection evidence, hook backlog and decision consistency. The
    consistency check uses a read-only Engram handle; no version check runs.
    """
    from piia_engram import connection_report as _connections
    from piia_engram.storage import _engram_root

    days = _connections.DEFAULT_DAYS if days is None else days
    from piia_engram.hooks.spool import backlog
    root = Path(_engram_root())
    report = {"hook_spool": backlog(root), "read_only": True}
    try:
        report.update(_connections.build_report(root, days=days))
    except Exception as exc:
        report["error"] = type(exc).__name__
    try:
        from piia_engram.core import Engram
        stored = stored_replay_check(Path(_engram_root()))
        report["stored_replay"] = stored
        if stored["unreadable"] or stored["files"] or stored["repair_pending"]:
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 1
        # Queue diagnosis never needs a decryption key or PBKDF2, even when
        # another encrypted-store check cannot be performed in this process.
        if _encrypted_diagnostics(root):
            report["decision_consistency"] = {
                "name": "decision_consistency", "status": "SKIP", "reason": "encrypted-store",
                "detail": "Encrypted-store check skipped; queue metadata needs no key.",
                "hint": "", "read_only": True}
        else:
            report["decision_consistency"] = decision_consistency_check(Engram(root=root, read_only=True))
    except Exception as exc:  # the message may hold a private path: name the type only
        report["error"] = type(exc).__name__
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if "error" in report else 0


def _run_governance_visibility_check(eng) -> int:
    try:
        from piia_engram import governance_runtime as gov_rt

        perms = gov_rt.describe_caller_permissions(eng.root)
    except Exception as exc:
        print(f"    [!!] Agent governance check failed: {exc}")
        return 1

    if not perms.get("governance_enabled"):
        print("    [--] Agent governance: off (unrestricted caller policy)")
        print(
            "         Set ENGRAM_GOVERNANCE=1 in each MCP client env for "
            "per-caller gates; recommended for multi-tool use."
        )
        print("         Add one of these snippets to each client's Engram env block:")
        print('           JSON: "ENGRAM_GOVERNANCE": "1", "ENGRAM_CLIENT_TYPE": "<client_type>"')
        print('           TOML: ENGRAM_GOVERNANCE = "1"')
        print('                 ENGRAM_CLIENT_TYPE = "<client_type>"')
        print(
            "         Common client_type values: claude_code, codex, cursor, "
            "windsurf. This is guidance only; configs are not written automatically."
        )
        return 0

    client_type = os.environ.get("ENGRAM_CLIENT_TYPE", "") or "(unset)"
    print(
        "    [ok] Agent governance: on "
        f"(client={client_type}, trust={perms.get('trust_level')}, "
        f"max={perms.get('max_sensitivity')}, write={perms.get('write_policy')})"
    )
    if perms.get("revoked"):
        print("         Current caller is revoked; future disclosures should be refused.")
    return 0


def _run_identity_recovery_check(eng, *, fix: bool = False) -> int:
    """Report interrupted local identity approvals, or finish their saved intent."""
    pending = [r for r in eng.get_identity_proposals() if r.get('status') == 'applying']
    if not pending:
        return 0
    if fix:
        results = eng.recover_identity_proposals()
        failed = sum(r['status'] not in {'applied', 'already_applied'} for r in results)
        print(f"    [fixed] Identity approvals recovered: {len(results) - failed}; unresolved: {failed}")
        return failed
    print(f"    [!!] Interrupted identity approvals: {len(pending)}; run 'engram doctor --fix' or retry approval")
    return len(pending)


@non_quarantining_reads()
def _run_functional_checks(*, fix: bool = False, days: int | None = None) -> int:
    """运行功能性验证：MCP server 能否启动、知识库能否读写、quick_context 是否可用。

    Args:
        fix: If True, attempt to auto-repair issues (e.g. refresh stale quick_context.md).

    Returns:
        发现的问题数量（0 = 健康）。
    """
    W._safe_print("  -- Functional Checks --\n")
    problems = 0

    # 1. 核心库导入
    try:
        from piia_engram.core import Engram  # noqa: F811

        print("    [ok] piia_engram.core importable")
    except Exception as exc:
        print(f"    [!!] piia_engram.core import failed: {exc}")
        problems += 1
        return problems  # 后续检查都依赖 core

    from .storage import _engram_root
    root = Path(_engram_root())
    if not fix and _encrypted_diagnostics(root):
        print("    [--] Encrypted-store functional checks skipped; metadata diagnosis needs no key.")
        _print_connection_report(root, days)
        _print_resume_budget_check(root)
        return problems
    stored = stored_replay_check(Path(_engram_root()))
    if stored["status"] == "WARN":
        print(f"    [!!] Stored replay rows (normal use refused): {sum(stored['files'].values())}")
        for resource, count in stored["files"].items():
            print(f"         {resource}: {count} replay-marked rows")
        for issue in stored["unreadable"]:
            print(f"    [!!] Knowledge file unreadable: {issue['file']} ({issue['error']})")
        print("         Local repair: " + stored["hint"])
        problems += 1
        if stored["files"] or stored["repair_pending"]:
            return problems  # No normal handle or refusal-audit write in doctor.
        # Malformed JSON still permits a read-only handle. Keep the rest
        # of doctor's diagnostics (capacity, activation, etc.) available;
        # non_quarantining_reads prevents corruption backups on these reads.
        # Byte/I/O failures cannot pass the root guard, and --fix must not
        # construct a writable handle over unreadable knowledge.
        if stored["unreadable"] and (
            fix or any(issue["error"] not in {"JSONDecodeError", "ValueError"}
                       for issue in stored["unreadable"])
        ):
            return problems

    # 2. Engram 实例化（读取 ~/.engram/）。Without --fix doctor only looks: a
    # read-only open stamps no session state and appends no audit receipts, so
    # the store directory is byte-for-byte unchanged (4.21.2).
    try:
        eng = Engram(read_only=not fix)
        print(f"    [ok] Engram initialized ({eng.root})")
    except Exception as exc:
        print(f"    [!!] Engram init failed: {exc}")
        problems += 1
        return problems

    try:
        problems += _run_identity_recovery_check(eng, fix=fix)
    except Exception as exc:
        print(f"    [!!] Identity approval recovery failed: {exc}")
        problems += 1

    finding = decision_consistency_check(eng)
    _print_decision_consistency(finding)
    if finding["hint"]:
        problems += 1

    # 2.5 v4.21 capacity: pools, archive, interrupted imports (read-only)
    try:
        from piia_engram import capacity as _capacity

        cap_status = eng.capacity_status()
        finding = _capacity.doctor_finding(cap_status)
        mark = "[ok]" if finding["status"] == "PASS" else "[--]"
        print(f"    {mark} Capacity: {finding['detail']}")
        if cap_status.get("import_pending"):
            print("    [!!] An import was interrupted; run the same `engram import` again to finish it")
            problems += 1
        if any(info.get("next_moves") for info in cap_status["kinds"].values()):
            print("         Run 'engram retention plan' to see which entries the next write moves.")
    except Exception as exc:
        print(f"    [!!] Capacity check failed: {exc}")
        problems += 1

    # 2.55 rejection tombstones whose status write did not land (a crash window)
    try:
        unfinished = eng.tombstoned_but_pending()
        if unfinished:
            ids = ", ".join(item["id"] for item in unfinished[:10])
            print(f"    [!!] Rejected but still active: {len(unfinished)} row(s) ({ids})")
            print("         Finish them: engram review apply <marks.json> --operator <name> --yes"
                  " with a reject mark per id")
            problems += 1
    except Exception as exc:
        print(f"    [!!] Tombstone check failed: {exc}")
        problems += 1

    # 2.57 tombstones from another hash version protect nothing until migrated
    try:
        from piia_engram import tombstones as _tombstones

        stale = _tombstones.stale_version_ids(eng.root)
        if stale:
            print(f"    [!!] Rejection records from an older hash version: {len(stale)}"
                  f" (hv not in {_tombstones.MATCHED_HASH_VERSIONS}); they refuse nothing until re-written"
                  " with engram review tombstone --ids-file")
            problems += 1
    except Exception as exc:
        print(f"    [!!] Tombstone version check failed: {exc}")
        problems += 1

    # 2.58 strict latch: a latched store with ENGRAM_APPROVAL unset stays strict
    try:
        from piia_engram import strict_mode as _strict_mode

        latch = _strict_mode.latch_note(eng.root)
        if latch:
            print(f"    [!] Strict mode: {latch}")
    except Exception as exc:
        print(f"    [!!] Strict latch check failed: {exc}")
        problems += 1

    # 2.6 other AI tools' memories: never imported automatically. A read-only
    # count of what `engram import-memories` would add, plus what the old
    # switches mean now.
    try:
        from piia_engram import memory_import
        from piia_engram.reconcile import reconcile_env_conflict_note

        summary = memory_import.importable_summary(eng.root)
        mark = "--" if summary.get("count") or not summary.get("enabled") else "ok"
        W._safe_print(f"    [{mark}] Other AI tools' memories: {memory_import.importable_text(summary)}")
        if summary.get("enabled"):
            W._safe_print(f"    [--] Import {memory_import.LIMITS_NOTE}")
        for line in memory_import.legacy_switch_notes(root=eng.root):
            W._safe_print(f"    [--] {line}")
        note = reconcile_env_conflict_note(eng.root)
        if note:
            print(f"    [!] Reconcile: {note}")
    except Exception as exc:
        print(f"    [!!] Other AI tools' memory check failed: {exc}")
        problems += 1

    # 3. 身份数据读取
    try:
        profile = eng.get_profile()
        role = profile.get("role", "")
        if role:
            print(f"    [ok] Identity loaded (role: {role})")
        else:
            print("    [--] Identity empty — run 'engram setup' to create your profile")
    except Exception as exc:
        print(f"    [!!] Profile read failed: {exc}")
        problems += 1

    # 3.5 setup 导入的规则可见性（让用户知道安装时导入了多少、去哪复核）
    try:
        # _update_access/_migrate_fields=False：doctor 读取知识库时一律只读，
        # 不计访问、不回写迁移旧知识文件（与 fix/非 fix 模式无关——这是统计读，
        # 不该有任何写副作用）。
        imported = eng.get_lessons(
            source_tool="engram_setup",
            limit=None,
            _update_access=False,
            _migrate_fields=False,
        )
        if imported:
            user_n = sum(
                1 for l in imported
                if "user_preference" in {
                    d.strip() for d in (l.get("domain") or "").split(",") if d.strip()
                }
            )
            project_n = sum(
                1 for l in imported
                if "project_rules" in {
                    d.strip() for d in (l.get("domain") or "").split(",") if d.strip()
                }
            )
            print(
                f"    [ok] {len(imported)} rule import(s) from setup "
                f"({user_n} user / {project_n} project) — run 'engram review' to refine"
            )
        else:
            print("    [--] No setup rule imports found — run 'engram setup' to ingest CLAUDE.md / AGENTS.md")
    except Exception as exc:
        print(f"    [!!] Imported-rules check failed: {exc}")
        problems += 1

    # 4. quick_context.md 可用性 + 过期检测
    qc = eng.root / "quick_context.md"
    if qc.exists() and qc.stat().st_size > 0:
        # Check staleness: compare mtime with identity/knowledge files
        qc_mtime = qc.stat().st_mtime
        stale = False
        source_dirs = [eng.root / "identity", eng.root / "knowledge"]
        for src_dir in source_dirs:
            if not src_dir.is_dir():
                continue
            for src_file in src_dir.iterdir():
                if src_file.is_file() and src_file.stat().st_mtime > qc_mtime:
                    stale = True
                    break
            if stale:
                break
        if stale:
            if fix:
                try:
                    eng.refresh_quick_context()
                    print(f"    [fixed] quick_context.md refreshed ({qc.stat().st_size} bytes)")
                except Exception as exc:
                    print(f"    [!!] quick_context.md refresh failed: {exc}")
                    problems += 1
            else:
                print("    [--] quick_context.md is stale (identity/knowledge updated since last generation)")
                print("         Run 'engram doctor --fix' to regenerate.")
        else:
            print(f"    [ok] quick_context.md ready ({qc.stat().st_size} bytes)")
    else:
        if fix:
            try:
                eng.refresh_quick_context()
                print(f"    [fixed] quick_context.md generated ({qc.stat().st_size} bytes)")
            except Exception as exc:
                print(f"    [!!] quick_context.md generation failed: {exc}")
                problems += 1
        else:
            print("    [--] quick_context.md missing or empty — cold-start will be slower")

    # 5. MCP server 工具注册
    try:
        import piia_engram as _pkg

        # Without --fix the import opens the store read-only (see
        # mcp_server._init_engram). The module then keeps that read-only handle
        # for the rest of this doctor process, which only reads from it.
        _pkg._MCP_IMPORT_READ_ONLY = not fix
        try:
            from piia_engram import mcp_server  # noqa: F811
        finally:
            _pkg._MCP_IMPORT_READ_ONLY = False

        tool_count = len(mcp_server.mcp._tool_manager._tools)
        print(f"    [ok] MCP server: {tool_count} tools registered")
        details = mcp_server._resolve_capability_mode_details(
            os.environ.get("ENGRAM_TOOLS", "")
        )
        raw_tools = str(details["raw"]) or "<unset>"
        modes = ", ".join(sorted(details["modes"]))  # type: ignore[arg-type]
        unknown = ", ".join(details["unknown_tokens"])  # type: ignore[arg-type]
        if unknown:
            print(
                "    [--] ENGRAM_TOOLS capability modes: "
                f"raw={raw_tools!r}, modes={modes}, "
                f"tools={len(details['tools'])}, ignored_unknown={unknown}"
            )
        else:
            print(
                "    [ok] ENGRAM_TOOLS capability modes: "
                f"raw={raw_tools!r}, modes={modes}, "
                f"tools={len(details['tools'])}, ignored_unknown=none"
            )
    except Exception as exc:
        print(f"    [!!] MCP server import failed: {exc}")
        problems += 1

    problems += _run_governance_visibility_check(eng)

    problems += W._run_terminal_encoding_check()

    try:
        _print_config_integrity_report(_build_config_integrity_report(cwd=Path.cwd()))
    except Exception as exc:
        print(f"    [!!] Config integrity check failed: {exc}")
        problems += 1

    problems += W._run_continuity_checks(eng)

    # 6. AI instruction snippet injection status
    # v3.31 P0: presence AND freshness. 4.21.2: a block counts by what it holds --
    # the current default for this mode is up to date; any other default Engram
    # shipped (older, pre-v3.31, or the non-strict text under strict approval) is
    # stale and doctor --fix replaces it; text the Owner wrote is never touched.
    print()
    W._safe_print("  -- AI Instruction Snippets --\n")
    home = Path.home()
    strict = W._snippet_strict(eng.root)
    snippet_found = False
    missing_snippets: list[str] = []  # path missing OR file lacks snippet
    stale_snippets: list[str] = []    # a default Engram shipped, not the current one
    for tool_id, info in W._INSTRUCTION_SNIPPETS.items():
        target_path = info["path_fn"](home)
        if not target_path.is_file():
            W._safe_print(f"    [--] {tool_id}: no instruction file")
            missing_snippets.append(tool_id)
            continue
        try:
            content = target_path.read_text(encoding="utf-8")
        except Exception:
            W._safe_print(f"    [--] {tool_id}: file exists but unreadable")
            continue

        state = W._instruction_snippet_state(tool_id, content, strict=strict)
        if state == "missing":
            W._safe_print(f"    [--] {tool_id}: file exists but no Engram snippet")
            missing_snippets.append(tool_id)
        elif state == "stale_default":
            if strict and W._instruction_snippet_is_strict_default(tool_id, content):
                why = "an older default snippet"
            elif strict:
                why = "default text that auto-saves; strict approval wants read + propose"
                if W._SNIPPET_FRESHNESS_MARKER not in content:
                    why = f"missing '{W._SNIPPET_FRESHNESS_MARKER}' directive (pre-v3.31)"
            elif W._SNIPPET_FRESHNESS_MARKER not in content:
                why = f"missing '{W._SNIPPET_FRESHNESS_MARKER}' directive (pre-v3.31)"
            else:
                why = "an older default snippet"
            W._safe_print(f"    [stale] {tool_id}: {why}")
            stale_snippets.append(tool_id)
        elif state == "custom":
            W._safe_print(f"    [ok] {tool_id}: your own Engram block in {target_path} (left as is)")
            W._safe_print(
                "         Engram's default text may be newer than your block (for example the rules "
                "on what to keep); merge it by hand if you want it. Your block is never overwritten."
            )
            if W._SNIPPET_FRESHNESS_MARKER not in content:
                W._safe_print(
                    f"         It does not mention '{W._SNIPPET_FRESHNESS_MARKER}'; "
                    "AI may not resume across tools."
                )
            snippet_found = True
        else:
            W._safe_print(f"    [ok] {tool_id}: snippet up to date in {target_path}")
            snippet_found = True

    refresh_targets = missing_snippets + stale_snippets

    if refresh_targets and fix:
        # Detect language from existing identity
        lang = "zh"
        try:
            profile = eng.get_profile()
            pref_lang = profile.get("language", "")
            if pref_lang and "en" in pref_lang.lower():
                lang = "en"
        except Exception:
            pass
        fixed_snippets = []
        for tool_id in refresh_targets:
            result = W._inject_instruction_snippet(
                tool_id,
                lang=lang,
                file_safety_root=eng.root,
                authorized_external_write=True,
                strict=strict,
            )
            if result:
                action = "refreshed" if tool_id in stale_snippets else "fixed"
                fixed_snippets.append(f"[{action}] {tool_id}: {result}")
        if fixed_snippets:
            print()
            for s in fixed_snippets:
                W._safe_print(f"    {s}")
    elif refresh_targets and not fix:
        print()
        if stale_snippets:
            print(
                "    [info] Stale snippets detected — an older or non-strict "
                "default text."
            )
        else:
            print("    [info] Missing AI instruction snippets.")
        print("           Run 'engram doctor --fix' to update them.")
        print("           Without the latest snippet, AI may not auto-resume across tools.")
    elif not snippet_found:
        print()
        print("    [info] No AI instruction snippets found.")
        print("           Run 'engram setup' to inject them.")

    # 6.5 4.21.2: settings the MCP clients never pass to the server
    try:
        _print_client_env_findings(
            _client_env_findings(_detect_installed_tools(), strict=strict)
        )
    except Exception as exc:
        W._safe_print(f"    [--] Client env check skipped: {exc}")

    # 6.6 Client connections: configured? called lately? (read-only, informational)
    _print_connection_report(eng.root, days)

    # ── Claude Code Hooks (Stop / PreCompact / SessionStart) ──
    # v3.30 M7: doctor must check all three events the setup wizard
    # registers, not only Stop. Otherwise users who upgrade from
    # v3.29.x and run ``engram doctor --fix`` end up missing PreCompact
    # (mechanism 4) and SessionStart (mechanism 6) silently.
    print()
    W._safe_print("  -- Claude Code Hooks --\n")
    from .claude_code_mcp import settings_path as _settings_path

    settings_path = _settings_path()
    settings: dict = {}
    # Why the file cannot be used, when it cannot. Nothing is then said about
    # the hooks in it, and --fix leaves the owner's file exactly as it is.
    settings_unusable = ""
    if settings_path.is_file():
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            if not isinstance(settings, dict):
                settings_unusable = "the content is not a JSON object"
        except json.JSONDecodeError as exc:
            settings_unusable = f"line {exc.lineno}, column {exc.colno}: {exc.msg}"
        except Exception as exc:  # unreadable or not UTF-8; no path or content shown
            settings_unusable = type(exc).__name__
    if settings_unusable:
        settings = {}
        W._safe_print(
            f"    [!!] Claude Code settings cannot be parsed: {settings_path} "
            f"({settings_unusable})"
        )
        print(
            "           Engram hooks in it were not checked and the file was not "
            "changed.\n"
            "           Correct the file by hand, then run 'engram doctor --fix'."
        )

    hook_specs = (
        # (event, human label, markers, match_mode, injector)
        # match_mode: "any" = any marker hit → ok (Stop, SessionStart)
        #             "all" = ALL markers must hit → ok (PreCompact)
        (
            "Stop",
            "Stop",
            ("auto_save_on_stop", "piia_engram.hooks.auto_save_on_stop"),
            "any",
            W._inject_claude_code_hook,
        ),
        (
            "PreCompact",
            "PreCompact",
            # M3 fix: require BOTH the module AND the env marker.
            # A hook with just the module name (no CLAUDE_INVOKED_BY=
            # engram_precompact) is a misconfigured Stop-style hook that
            # would use the wrong flush threshold.
            ("CLAUDE_INVOKED_BY=engram_precompact",
             "piia_engram.hooks.auto_save_on_stop"),
            "all",
            W._inject_claude_code_precompact_hook,
        ),
        (
            "SessionStart",
            "SessionStart (resume brief inject)",
            ("auto_inject_resume_brief",
             "piia_engram.hooks.auto_inject_resume_brief"),
            "any",
            W._inject_claude_code_sessionstart_hook,
        ),
        (
            "PostCompact",
            "PostCompact (summary absorb)",
            ("auto_absorb_compact",
             "piia_engram.hooks.auto_absorb_compact"),
            "any",
            W._inject_claude_code_postcompact_hook,
        ),
        (
            "UserPromptSubmit",
            "UserPromptSubmit (related memory titles)",
            ("piia_engram.hooks.prompt_recall",),
            "any",
            W._inject_claude_code_userpromptsubmit_hook,
        ),
    )

    python_path_for_fix: str | None = None
    # Claude Code starts a hook itself: a store outside the default location
    # reaches the hook only when its command names it. The store that counts
    # is the one Claude Code starts Engram with: the directory in its Engram
    # MCP entry, which this terminal may not have in ENGRAM_DIR.
    hook_root = Path(eng.root)
    if not settings_unusable:
        hook_root = _hook_store_root(hook_root)
    hook_data_dir = W._hook_data_dir(hook_root)
    for event, label, markers, match_mode, injector in (
            () if settings_unusable else hook_specs):
        all_required = match_mode == "all"
        matches = W._matching_event_hooks(
            settings, event, markers, all_required=all_required,
        )
        # Registered is not the same as runnable: on Windows Git Bash drops
        # the backslashes of a bare interpreter path. Doctor used to report
        # such a hook as healthy. A hook with an ``args`` list is started
        # without a shell and is fine as it is.
        unsafe = [
            hook for _, hook in matches
            if W._hook_command_has_unquoted_backslash(hook)
        ]
        unpinned = [
            hook for _, hook in matches
            if W._hook_lacks_data_dir(hook, hook_data_dir)
        ]
        # Runnable, but parsed by whichever shell Claude Code finds. On
        # Windows a new enough Claude Code can start a hook without one;
        # ``claude --version`` is asked only when such a hook exists.
        shell_form = [
            hook for _, hook in matches if W._hook_is_shell_form_module(hook)
        ]
        if shell_form and not W._claude_code_exec_hooks():
            shell_form = []
        # Written as one string with a quoted interpreter path: Git Bash runs
        # it, PowerShell (Claude Code's fallback without Git Bash) does not.
        # When command + args is not available, the 8.3 short path is the way
        # out; where the volume has none, only the owner can change that.
        bash_only = [] if shell_form else [
            hook for _, hook in matches
            if W._hook_is_shell_form_module(hook) and W._hook_needs_git_bash(hook)
        ]
        bash_only_fixable = False
        if bash_only:
            if python_path_for_fix is None:
                python_path_for_fix = W._find_python() or ""
            bash_only_fixable = bool(python_path_for_fix) and not (
                W._quote_hook_interpreter(python_path_for_fix).startswith('"'))
        bash_only_stuck = bool(bash_only) and not bash_only_fixable
        # Older --fix runs could not see a command+args hook and appended
        # a second registration next to it.
        duplicated = len(matches) > 1

        if matches:
            if unsafe:
                W._safe_print(
                    f"    [!!] {label} hook uses a legacy or shell-unsafe command"
                )
            elif unpinned:
                W._safe_print(
                    f"    [!!] {label} hook does not name the data directory; unless "
                    "ENGRAM_DIR is set for Claude Code itself it uses the default one"
                )
            else:
                W._safe_print(f"    [ok] {label} hook registered")
        else:
            W._safe_print(f"    [--] No Engram {label} hook in Claude Code settings")
        if duplicated:
            W._safe_print(
                f"    [!!] {label} hook registered {len(matches)} times"
            )

        if shell_form and not unsafe and not unpinned:
            W._safe_print(
                f"    [--] {label} hook is one shell command; Claude Code can "
                "start it without a shell (command + args)"
            )

        if bash_only and not unsafe and not unpinned:
            if bash_only_fixable:
                W._safe_print(
                    f"    [--] {label} hook starts only through Git Bash (quoted "
                    "interpreter path); the short path starts in any shell"
                )
            else:
                W._safe_print(
                    f"    [!!] {label} hook cannot start when Git Bash is not "
                    "installed: its interpreter path has a space"
                )
                print(
                    "           Any one of these makes it start:\n"
                    "           - install Git for Windows;\n"
                    "           - with Claude Code 2.1.139 or newer, run "
                    "'engram doctor --fix --hook-args'\n"
                    "             (the desktop app and the VS Code extension show "
                    "their version on their\n"
                    "             About page; with 'claude' on PATH a plain "
                    "'engram doctor --fix' is enough);\n"
                    "           - install Python in a path without a space, then run "
                    "'engram doctor --fix'."
                )

        if matches and not (unsafe or unpinned or duplicated or shell_form or bash_only):
            continue
        if bash_only_stuck and not (unsafe or unpinned or duplicated):
            continue  # nothing --fix can write would start without Git Bash

        if not fix:
            if unsafe or unpinned or shell_form or bash_only_fixable:
                print(
                    f"           Run 'engram doctor --fix' to rewrite the "
                    f"{label} hook in place."
                )
            elif not matches:
                print(
                    f"           Run 'engram doctor --fix' or 'engram setup' "
                    f"to register the {label} hook."
                )
            if duplicated:
                print(
                    f"           Run 'engram doctor --fix' to keep one "
                    f"{label} hook."
                )
            continue

        if python_path_for_fix is None:
            python_path_for_fix = W._find_python() or ""
        if not python_path_for_fix:
            W._safe_print("    [info] Cannot fix: Python not found")
            continue
        # v3.30.1: pass force_rewrite=True so doctor --fix can
        # upgrade stale hooks (e.g. script-path style → -m form,
        # or hooks whose env markers no longer satisfy doctor's
        # strict-match check). Without force_rewrite, idempotent
        # skip would let "PreCompact present but stale" survive.
        result = injector(
            python_path_for_fix,
            force_rewrite=True,
            file_safety_root=eng.root,
            authorized_external_write=True,
            data_dir=hook_root,
        )
        if not result:
            W._safe_print(f"    [info] {label} hook already up to date")
        elif not matches:
            W._safe_print(f"    [fixed] {label} hook registered: {result}")
        elif not duplicated:
            W._safe_print(f"    [fixed] {label} hook rewritten in place: {result}")
        else:
            # The injector kept one registration and took out the rest;
            # say how many went, since the file loses entries.
            removed = _engram_hooks_removed(
                settings_path, event, markers, all_required=all_required,
                before=len(matches),
            )
            W._safe_print(
                f"    [fixed] {label} hook: one registration kept, "
                f"{removed} duplicate registration(s) removed: {result}"
            )

    # The optional status line: reported, and Engram's own command repaired
    # under --fix; never installed from here.
    if not settings_unusable:
        try:
            from . import statusline_setup

            statusline_setup.doctor_section(
                fix=fix, data_dir=hook_root, file_safety_root=eng.root,
            )
        except Exception as exc:
            W._safe_print(f"    [--] Status line check skipped: {type(exc).__name__}")

    # A registered SessionStart hook answers the host with exit 0 even when its
    # read timed out, so "registered" above does not mean the brief arrived.
    _print_resume_budget_check(eng.root)

    print()
    W._safe_print("  -- Encoding health --\n")
    try:
        from piia_engram.encoding_repair import repair_engram_root, scan_engram_root

        if fix:
            repair_report = repair_engram_root(eng.root, apply=True)
            if repair_report.repairable_count:
                W._safe_print(
                    "    [fixed] Encoding health: repaired "
                    f"{repair_report.repairable_count} text field(s) in "
                    f"{len(repair_report.changed_files)} file(s)"
                )
                if repair_report.backup_dir is not None:
                    W._safe_print(f"           Backup: {repair_report.backup_dir}")
            if repair_report.suspect_count:
                W._safe_print(
                    "    [!!] Encoding health: "
                    f"{repair_report.suspect_count} suspect mojibake field(s) "
                    "need manual review"
                )
                problems += 1
            elif not repair_report.repairable_count:
                print("    [ok] Encoding health: no mojibake detected")
        else:
            scan_report = scan_engram_root(eng.root)
            if scan_report.repairable_count or scan_report.suspect_count:
                W._safe_print(
                    "    [!!] Encoding health: found "
                    f"{scan_report.repairable_count} repairable mojibake field(s) "
                    f"and {scan_report.suspect_count} suspect mojibake field(s)"
                )
                for finding in scan_report.findings[:3]:
                    W._safe_print(f"         - {finding.relative_path}:{finding.json_path}")
                print("           Run 'engram doctor --fix' or 'engram repair-encoding --apply'.")
                problems += 1
            else:
                print("    [ok] Encoding health: no mojibake detected")
    except Exception as exc:
        print(f"    [!!] Encoding health check failed: {exc}")
        problems += 1

    # Codex and Cursor get the resume brief (and Codex the per-prompt titles)
    # through their own hooks files.
    try:
        _print_client_hook_checks(Path(eng.root), fix)
    except Exception as exc:
        W._safe_print(f"    [--] Codex / Cursor hook check skipped ({type(exc).__name__})")

    # ── Search mode (informational; never affects exit code) ──────────────
    try:
        print()
        mode = os.environ.get("ENGRAM_SEARCH", "keyword").strip().lower()
        if mode == "hybrid":
            try:
                import fastembed  # noqa: F401
                import sqlite_vec  # noqa: F401

                W._safe_print(
                    "    [ok] Search mode: hybrid (keyword + FTS + semantic vector)"
                )
            except ImportError:
                W._safe_print(
                    "    [!] Search mode: hybrid requested but vector deps missing "
                    "— falls back to keyword+FTS only. "
                    "Install: pip install 'piia-engram[vector]'"
                )
        else:
            W._safe_print(
                "    [--] Search mode: keyword (default stays keyword; hybrid is "
                "opt-in). Better cross-lingual recall available: set "
                "ENGRAM_SEARCH=hybrid and run 'engram reindex'. The vector layer "
                "is optional via pip install 'piia-engram[vector]' "
                "(see docs/hybrid-search.md)"
            )
    except Exception as exc:
        W._safe_print(f"    [--] Search mode check skipped: {exc}")

    # ── Version freshness (read-only PyPI check; never affects exit code) ──
    try:
        from piia_engram import __version__
        from piia_engram.update_check import check_for_update, is_disabled

        print()
        if is_disabled():
            W._safe_print(
                f"    [--] Version: {__version__} (update check disabled)"
            )
        else:
            latest = check_for_update(__version__, force=True)
            if latest:
                W._safe_print(
                    f"    [!] Version: {__version__} — newer release {latest} "
                    "available; upgrade: pip install -U piia-engram"
                )
            else:
                W._safe_print(f"    [ok] Version: {__version__} (up to date)")
    except Exception as exc:
        W._safe_print(f"    [--] Version check skipped: {exc}")

    # 8. Store footprint (warn-only: never counts as a problem, --fix maintains)
    try:
        from piia_engram.store_health import apply_store_maintenance, store_footprint

        footprint = store_footprint(eng.root)
        mb = 1024 * 1024
        print()
        W._safe_print(
            f"    [ok] Store footprint: total {footprint['total_bytes'] // mb}MB "
            f"(backups {footprint['backups_bytes'] // mb}MB, "
            f"logs {(footprint['ledger_bytes'] + footprint['audit_bytes']) // mb}MB)"
        )
        for warning in footprint["warnings"]:
            W._safe_print(f"    [--] {warning}")
        if fix:
            # maintenance is idempotent (rotate-oversized + prune-to-cap);
            # running it regardless of warnings keeps prune/rotation from
            # being gated on footprint thresholds
            for action in apply_store_maintenance(eng.root):
                W._safe_print(f"    [fixed] {action}")
    except Exception as exc:
        W._safe_print(f"    [--] Store footprint check skipped: {exc}")

    # 9. Activation status (warn-only, derived from existing markers)
    try:
        from piia_engram.store_health import activation_status

        act = activation_status(eng.root)
        if act["has_memory"]:
            W._safe_print("    [ok] Activation: memory present; next session will recall it")
        else:
            W._safe_print(
                "    [--] Activation: no durable memory yet — save one lesson to activate"
            )
    except Exception as exc:
        W._safe_print(f"    [--] Activation check skipped: {exc}")

    print()
    return problems


def stored_replay_check(root: Path) -> dict:
    from .isolated_store import stored_replay_findings
    return stored_replay_findings(root)


_RESUME_BUDGET_MESSAGE = "resume read budget exceeded"
_RESUME_BUDGET_WINDOW_DAYS = 7


def resume_budget_check(root: Path, *, now: datetime | None = None) -> dict:
    """Read-only count of recent resume-hook budget timeouts in hooks.log.

    Both resume hooks (Claude Code and Cursor) write the same entry. Only the
    count is reported: no log body, hook argument or path.
    """
    now = datetime.now() if now is None else now
    since = now - timedelta(days=_RESUME_BUDGET_WINDOW_DAYS)
    try:
        lines = (Path(root) / "logs" / "hooks.log").read_text(
            encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        lines = []
    except OSError as exc:
        return {"name": "resume_hook_budget", "status": "WARN", "count": 0,
                "window_days": _RESUME_BUDGET_WINDOW_DAYS, "read_only": True,
                "unreadable": type(exc).__name__, "hint": ""}
    count = 0
    for line in lines:
        if _RESUME_BUDGET_MESSAGE not in line:
            continue
        try:  # "<local ISO timestamp> [<hook>] <message>"
            recent = datetime.fromisoformat(line.split(" ", 1)[0]) >= since
        except (TypeError, ValueError):
            continue
        count += int(recent)
    return {"name": "resume_hook_budget", "status": "WARN" if count else "PASS",
            "count": count, "window_days": _RESUME_BUDGET_WINDOW_DAYS,
            "read_only": True, "unreadable": "", "hint": _resume_budget_hint()}


def _resume_budget_hint() -> str:
    from .hooks._budget import BUDGET_ENV, READ_BUDGET_SECONDS

    return (f"Raise it with {BUDGET_ENV} (seconds, default {READ_BUDGET_SECONDS:g}; "
            "capped below the hook's registered timeout).")


def _print_resume_budget_check(root: Path) -> None:
    try:
        finding = resume_budget_check(root)
    except Exception as exc:  # the message may hold a private path: name the type only
        W._safe_print(f"    [--] Resume budget check skipped ({type(exc).__name__})")
        return
    if finding["unreadable"]:
        W._safe_print(f"    [--] Resume hook budget check skipped ({finding['unreadable']})")
    elif finding["count"]:
        W._safe_print(
            f"    [--] Resume brief hook: {finding['count']} budget timeout(s) in the last "
            f"{finding['window_days']} days; the brief was not injected on those session starts. "
            + finding["hint"]
        )


def _print_decision_consistency(finding: dict) -> None:
    """The decision consistency finding as doctor prints it: commands only preview."""
    from piia_engram import setup_wizard as W

    print(f"    [{finding['status']}] Decision consistency: {finding['detail']}")
    pairs = finding.get("pairs") or []
    if not pairs:
        if finding["hint"]:
            W._safe_print("         " + finding["hint"])
        return
    for pair in pairs:
        W._safe_print(
            f"         \"{pair['predecessor_title']}\" [{pair['predecessor']}] is hidden from recall:")
        W._safe_print(
            f"         \"{pair['successor_title']}\" [{pair['successor']}] is recorded as replacing it.")
        if pair.get("direct_successor") and pair["direct_successor"] != pair["successor"]:
            W._safe_print(
                f"         (through \"{pair['direct_successor_title']}\" [{pair['direct_successor']}])")
        W._safe_print("         If the two are unrelated, do not apply the replacement.")
        for command in pair["preview_commands"]:
            W._safe_print("         Preview (writes nothing): " + command)


def _decision_title(row: dict | None) -> str:
    """A decision's title as one short printable line."""
    from .write_provenance import clean_client_text

    row = row or {}
    return clean_client_text(row.get("title") or row.get("question") or "", 80)


def decision_consistency_check(eng) -> dict:
    """Read-only diagnostic for historical active predecessors; never repairs.

    Each pair names both decisions and gives commands that only preview: the
    ``supersedes`` edge behind a pair may be wrong, so nothing here can be
    pasted to retire a decision.
    """
    from . import recall_policy, version_chain
    from .governance_store import validate_edges

    def read_list(name):
        path = eng._knowledge_dir / name
        data = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else []
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            raise ValueError("invalid diagnostic input")
        return data

    try:
        # Ordinary store readers may quarantine corruption. Diagnostics must
        # report it without creating a backup, audit entry or migrated record.
        raw_rows = read_list("decisions.json")
        rows = [eng._ensure_fields(dict(row), "decision") for row in raw_rows]
        edges = validate_edges(read_list("relations.json"))
        lineage_rows = eng._lineage_authority_rows("decision")
    except (ValueError, UnicodeError, OSError):
        return {"name": "decision_consistency", "status": "WARN", "predecessors": [],
                "read_only": True, "pairs": [],
                "detail": "Decision consistency inputs cannot be decoded",
                "hint": "Check local decision/relation backups before repairing; no files were changed."}
    reviewed = {str(row["id"]) for row in lineage_rows if row.get("id") and recall_policy.is_reviewed_lineage_source(row)}
    index = recall_policy.build_supersede_index(version_chain.honored_edges(edges, reviewed))
    predecessors = sorted(str(r["id"]) for r in rows if r.get("status") in {"active", "current"} and index.successor(r.get("id")))
    def current_successor(old):
        seen = {old}
        successor = index.successor(old)
        while index.successor(successor) and successor not in seen:
            seen.add(successor)
            successor = index.successor(successor)
        return successor
    by_id = {str(row["id"]): row for row in lineage_rows if row.get("id")}
    by_id.update({str(row["id"]): row for row in rows if row.get("id")})
    pairs = []
    for old in predecessors:
        new = current_successor(old)
        # The relation that hides ``old`` runs from its direct successor, which
        # in a longer chain is not the current head: unlink names that one.
        direct = str(index.successor(old))
        pairs.append({
            "predecessor": old, "predecessor_title": _decision_title(by_id.get(old)),
            "successor": new, "successor_title": _decision_title(by_id.get(new)),
            "direct_successor": direct, "direct_successor_title": _decision_title(by_id.get(direct)),
            "preview_commands": _decision_pair_previews(new, old, direct),
        })
    hints = [
        f"\"{pair['predecessor_title']}\" [{pair['predecessor']}] is hidden from recall because "
        f"\"{pair['successor_title']}\" [{pair['successor']}] is recorded as replacing it. "
        "If the two are unrelated, do not apply the replacement. Preview (writes nothing): "
        + " | ".join(pair["preview_commands"])
        for pair in pairs
    ]
    return {"name": "decision_consistency", "status": "WARN" if predecessors else "PASS",
            "predecessors": predecessors, "read_only": True, "pairs": pairs,
            "detail": f"{len(predecessors)} active predecessor(s) with reviewed successors",
            "hint": "; ".join(hints)}


def _decision_pair_previews(successor: str, predecessor: str, direct: str = "") -> list[str]:
    """Commands for one pair. Without ``--commit --yes`` each only previews.

    Replacing keeps the current head of the chain; unlinking names the direct
    successor, the source of the relation that hides the predecessor.
    """
    return [
        f"engram conflicts resolve {successor} {predecessor} --action supersede --keep {successor}",
        f"engram lineage unlink {direct or successor} {predecessor}",
    ]


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Read-only Engram diagnostics")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    raise SystemExit(run_doctor_json() if args.json else run_doctor())
