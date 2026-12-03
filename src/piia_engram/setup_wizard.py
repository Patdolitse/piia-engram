"""Engram 安装向导 — engram setup / engram doctor 命令入口。"""

from __future__ import annotations
from piia_engram.storage import NOT_ADDED_STATUSES as _NOT_ADDED
from piia_engram import claude_code_mcp as _claude_code_mcp

import importlib.util
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import locale
import logging
import math
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

logger = logging.getLogger(__name__)

if __name__ == "__main__":
    # `python -m piia_engram.setup_wizard`: this file runs as __main__, while
    # doctor imports piia_engram.setup_wizard, a second copy whose re-exports
    # would import the half-initialised doctor. Run the package module instead.
    from piia_engram.setup_wizard import main as _package_main

    _package_main()
    sys.exit(0)

# 旧版 MCP server 名称，迁移时需要清理
LEGACY_SERVER_NAMES = ["piia-pkc", "piia_pkc", "piia-pkc-mcp"]


from .setup_support import _module_src_dir  # backward-compatible re-export

# ---------------------------------------------------------------------------
# i18n — 双语支持（中文/English）
# ---------------------------------------------------------------------------

from piia_engram.i18n import set_lang as _set_lang, get_lang as _get_lang, t as _t
from piia_engram.tool_surface import (
    capability_mode_tool_count,
    mcp_surface_counts,
)

# Backward compat: _lang is still readable but writes go through i18n module.
_lang = "zh"  # 默认中文，setup 开始时由用户选择


from .setup_support import _safe_print  # backward-compatible re-export


def _is_utf8_encoding(encoding: str | None) -> bool:
    name = (encoding or "").strip().lower().replace("_", "-")
    return name in {"utf-8", "utf8", "utf-8-sig", "cp65001"} or name.startswith("utf-8")


def _run_terminal_encoding_check(
    *,
    stdout_encoding: str | None = None,
    stderr_encoding: str | None = None,
    preferred_encoding: str | None = None,
    filesystem_encoding: str | None = None,
    pythonioencoding: str | None = None,
) -> int:
    """Report terminal/display encoding without treating it as data corruption."""
    stdout_encoding = stdout_encoding if stdout_encoding is not None else sys.stdout.encoding
    stderr_encoding = stderr_encoding if stderr_encoding is not None else sys.stderr.encoding
    preferred_encoding = (
        preferred_encoding
        if preferred_encoding is not None
        else locale.getpreferredencoding(False)
    )
    filesystem_encoding = (
        filesystem_encoding
        if filesystem_encoding is not None
        else sys.getfilesystemencoding()
    )
    pythonioencoding = (
        pythonioencoding
        if pythonioencoding is not None
        else os.environ.get("PYTHONIOENCODING")
    )

    print()
    _safe_print("  -- Terminal encoding --\n")
    stdout_label = stdout_encoding or "unknown"
    stderr_label = stderr_encoding or "unknown"
    stdio_is_utf8 = _is_utf8_encoding(stdout_encoding) and _is_utf8_encoding(stderr_encoding)
    if stdio_is_utf8:
        print(f"    [ok] stdout/stderr: {stdout_label} / {stderr_label}")
    else:
        print(f"    [--] stdout/stderr: {stdout_label} / {stderr_label}")
        print("         Terminal may display UTF-8 text as mojibake.")
        print("         This does not mean Engram files are corrupted.")

    if pythonioencoding and _is_utf8_encoding(pythonioencoding):
        print(f"    [ok] PYTHONIOENCODING={pythonioencoding}")
    elif pythonioencoding:
        print(f"    [--] PYTHONIOENCODING={pythonioencoding}")
        print("         Set PYTHONIOENCODING=utf-8 for subprocess-heavy workflows.")
    elif stdio_is_utf8:
        print("    [ok] PYTHONIOENCODING not set (stdout/stderr already UTF-8)")
    else:
        print("    [--] PYTHONIOENCODING not set")
        print("         Set PYTHONIOENCODING=utf-8 for subprocess-heavy workflows.")

    runtime_status = (
        "[ok]"
        if _is_utf8_encoding(preferred_encoding)
        and _is_utf8_encoding(filesystem_encoding)
        else "[--]"
    )
    print(
        f"    {runtime_status} Runtime encodings: "
        f"preferred={preferred_encoding or 'unknown'}, "
        f"filesystem={filesystem_encoding or 'unknown'}"
    )
    return 0

# ---------------------------------------------------------------------------
# 智能扫描 + 分流导入
# ---------------------------------------------------------------------------

# 用户身份类关键词
_USER_KEYWORDS = re.compile(
    r"(语言|language|中文|english|角色|role|我是|i am|偏好|prefer|always|never"
    r"|禁止|必须|风格|style|tone|沟通|communicate|所有沟通|技术水平|technical.?level"
    r"|工作方式|work.?style|习惯|habit)",
    re.IGNORECASE,
)

# 项目规则类关键词
_PROJECT_KEYWORDS = re.compile(
    r"(这个.?repo|this.?repo|测试|test|build|deploy|ci/cd|ci |cd "
    r"|pre.?commit|hook|lint|tailwind|webpack|vite|docker|makefile"
    r"|\.env|package\.json|tsconfig|eslint|prettier|migration"
    r"|数据库|database|schema|endpoint|路由|route|api)",
    re.IGNORECASE,
)

# 单个规则文件最多读取的行数。够覆盖绝大多数 CLAUDE.md / AGENTS.md 全文，
# 同时给超大文件设一个安全上限，避免把巨型文档整体灌进来。
# 可用环境变量 ENGRAM_MAX_RULE_LINES 覆盖（极少数超大规则仓库场景）。
_MAX_RULE_LINES = 1500


def _max_rule_lines() -> int:
    """规则文件读取行数上限，支持 ENGRAM_MAX_RULE_LINES 覆盖，回退默认值。"""
    raw = os.environ.get("ENGRAM_MAX_RULE_LINES", "")
    if raw:
        try:
            v = int(raw)
            if v > 0:
                return v
        except (TypeError, ValueError):
            pass
    return _MAX_RULE_LINES


def _scan_rule_files(cwd: Path | None = None) -> list[dict]:
    """扫描全局和项目级规则文件，返回 [{path, scope, lines}]。

    scope: "global" (全局文件，倾向用户身份) / "project" (项目文件，倾向项目规则)
    """
    home = Path.home()
    current_dir = cwd or Path.cwd()
    found: list[dict] = []

    # 全局文件
    global_candidates = [
        home / ".claude" / "CLAUDE.md",
    ]
    # Cursor 全局规则目录
    cursor_rules_dir = home / ".cursor" / "rules"
    if cursor_rules_dir.is_dir():
        global_candidates.extend(sorted(cursor_rules_dir.glob("*.mdc"))[:5])

    # Claude Code 项目级指令（全局目录下的各项目）
    claude_projects = home / ".claude" / "projects"
    if claude_projects.is_dir():
        for proj_claude in sorted(claude_projects.glob("*/CLAUDE.md"))[:10]:
            global_candidates.append(proj_claude)

    for path in global_candidates:
        entry = _read_rule_file(path, "global")
        if entry:
            found.append(entry)

    # 项目文件（CWD）
    project_candidates = [
        current_dir / "CLAUDE.md",
        current_dir / ".cursorrules",
        current_dir / "AGENTS.md",
        current_dir / ".github" / "copilot-instructions.md",
    ]
    for path in project_candidates:
        entry = _read_rule_file(path, "project")
        if entry:
            found.append(entry)

    return found


def _read_rule_file(path: Path, scope: str) -> dict | None:
    """读取单个规则文件，返回 {path, scope, lines} 或 None。"""
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except (OSError, PermissionError):
        return None

    lines = text.splitlines()[:_max_rule_lines()]  # 读全文，超大文件设安全上限
    content_lines = [l for l in lines if l.strip() and not l.strip().startswith("#")]
    if len(content_lines) < 2:
        return None  # 太少，跳过

    return {"path": path, "scope": scope, "lines": lines}


def _classify_line(line: str, scope: str) -> str:
    """将一行内容分类为 "user" / "project" / "skip"。

    Args:
        line: 文本行
        scope: "global" (全局文件) / "project" (项目文件)
    """
    stripped = line.strip()

    # 跳过：空行、纯标记、过短
    if not stripped or stripped.startswith("#") or stripped.startswith("---"):
        return "skip"
    # CJK characters carry more information per char than ASCII
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in stripped)
    min_len = 4 if has_cjk else 8
    if len(stripped) < min_len:
        return "skip"
    # 跳过 frontmatter / code fences
    if stripped.startswith("```") or stripped.startswith("<!--"):
        return "skip"

    has_user = bool(_USER_KEYWORDS.search(stripped))
    has_project = bool(_PROJECT_KEYWORDS.search(stripped))

    if has_user and not has_project:
        return "user"
    if has_project and not has_user:
        return "project"
    if has_user and has_project:
        # 歧义：看文件来源
        return "user" if scope == "global" else "project"

    # 无关键词命中：看来源文件默认倾向
    return "user" if scope == "global" else "project"


# ---------------------------------------------------------------------------
# 工具检测配置
# ---------------------------------------------------------------------------

def _tool_configs() -> dict:
    """返回各工具的 MCP 配置路径（运行时构建，确保 Path.home() 正确）。

    每个条目包含:
    - name: 工具显示名
    - config_paths: 配置文件路径列表
    - format: "json" | "toml"（默认 json）
    - verified: True = evidence-tracked setup path, False = expected/community setup path
    - server_key: MCP servers 在配置中的顶层 key（默认 "mcpServers"）
    """
    home = Path.home()
    is_mac = platform.system() == "Darwin"
    is_win = platform.system() == "Windows"
    appdata = Path(os.environ.get("APPDATA", "")) if is_win else None
    vscode_storage = (appdata / "Code" / "User") if appdata else (
        home / "Library" / "Application Support" / "Code" / "User" if is_mac
        else home / ".config" / "Code" / "User"
    )

    configs: dict = {
        # ── 已验证（团队实测） ─────────────────────────────
        # Claude Code keeps user-scope MCP servers in ~/.claude.json (or
        # $CLAUDE_CONFIG_DIR/.claude.json). setup never writes that file: it
        # registers through `claude mcp add --scope user` (claude_code_mcp).
        "claude_code": {
            "name": "Claude Code",
            "config_paths": [_claude_code_mcp.user_config_path()],
            "register_via": "claude_cli",
            "verified": True,
        },
        "cursor": {
            "name": "Cursor",
            "config_paths": [home / ".cursor" / "mcp.json"],
            "verified": True,
        },
        "claude_desktop": {
            "name": "Claude Desktop",
            "config_paths": (
                [home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"]
                if is_mac
                else [appdata / "Claude" / "claude_desktop_config.json"]
                if appdata
                else []
            ),
            "verified": True,
        },
        "codex": {
            "name": "Codex",
            "config_paths": [home / ".codex" / "config.toml"],
            "format": "toml",
            "server_key": "mcp_servers",
            "verified": True,
        },

        # ── 社区级支持（路径来自官方文档，未实测） ──────────
        "windsurf": {
            "name": "Windsurf",
            "config_paths": [home / ".codeium" / "windsurf" / "mcp_config.json"],
            "verified": False,
        },
        "trae": {
            "name": "Trae",
            # Trae stores its global MCP servers in ~/.trae/mcp.json
            # (standard "mcpServers" JSON, same on Windows/macOS/Linux).
            "config_paths": [home / ".trae" / "mcp.json"],
            "verified": False,
        },
        "codebuddy": {
            "name": "CodeBuddy",
            # Tencent CodeBuddy stores user-scope MCP servers in
            # ~/.codebuddy/mcp.json (standard "mcpServers" JSON).
            "config_paths": [home / ".codebuddy" / "mcp.json"],
            "verified": False,
        },
        "copilot_vscode": {
            "name": "GitHub Copilot (VS Code)",
            "config_paths": [vscode_storage / "mcp.json"] if vscode_storage else [],
            "server_key": "servers",
            "verified": False,
        },
        "cline": {
            "name": "Cline",
            "config_paths": [
                vscode_storage / "globalStorage" / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json",
            ] if vscode_storage else [],
            "verified": False,
        },
        "roo_code": {
            "name": "Roo Code",
            "config_paths": [
                vscode_storage / "globalStorage" / "rooveterinaryinc.roo-cline" / "settings" / "cline_mcp_settings.json",
            ] if vscode_storage else [],
            "verified": False,
        },
        "amazon_q": {
            "name": "Amazon Q Developer",
            "config_paths": [home / ".aws" / "amazonq" / "mcp.json"],
            "verified": False,
        },
        "augment": {
            "name": "Augment Code",
            "config_paths": [home / ".augment" / "settings.json"],
            "verified": False,
        },
        "zed": {
            "name": "Zed",
            "config_paths": (
                [home / ".config" / "zed" / "settings.json"] if not is_win
                else [appdata / "Zed" / "settings.json"] if appdata
                else []
            ),
            "server_key": "context_servers",
            "verified": False,
        },
    }
    return configs


# ---------------------------------------------------------------------------
# Client instruction snippets — injected into each tool's native instruction
# file so the AI knows to call Engram proactively without relying solely on
# MCP server instructions (which not all clients read reliably).
# ---------------------------------------------------------------------------

_INSTRUCTION_MARKER = "<!-- piia-engram:auto-injected v=2 -->"
_INSTRUCTION_MARKER_END = "<!-- /piia-engram -->"

# v3.31 P0: every cross-tool snippet names `get_resume_brief` as the way to
# resume earlier work. This is the marker doctor uses to detect stale (v=1)
# snippets that lack it.
#
# The marker version (v=2) names the block format, not the wording: a wording
# change keeps v=2 and adds the previous defaults' fingerprints to
# _KNOWN_DEFAULT_SNIPPET_FINGERPRINTS, which is what makes setup and
# doctor --fix refresh an installed default and leave an edited block alone.
_SNIPPET_FRESHNESS_MARKER = "get_resume_brief"

# What to keep when distilling a memory (default snippets; the strict body says
# the same in its own words). No braces: the snippets go through str.format.
_DISTILL_RULES_ZH = (
    "- 只记长期有用的内容；当天进度、待办和临时状态不记\n"
    "- “昨天”“下周”这类相对日期：能确定当时日期就写成具体日期，否则保留原文并注明“日期未定”\n"
    "- 如果与已有条目矛盾：先用 `search_knowledge` 找到旧条目，再提交带 `supersedes=<旧 id>` 的修订，"
    "不要另起一条无关联的新条目\n"
)
_DISTILL_RULES_EN = (
    "- Keep only what stays useful later; skip today's progress, to-dos and temporary state\n"
    "- Relative dates (\"yesterday\", \"next week\"): write the actual date when you can tell when "
    "it was said; otherwise keep the words and add \"(date unknown)\"\n"
    "- If something contradicts an existing entry: find the old one with `search_knowledge`, "
    "then submit a revision with `supersedes=<old id>` instead of an unrelated new entry\n"
)

# Source note: when a memory from Engram shaped the answer, the AI says so in a
# few words; it says nothing when none was used. The same sentence goes into the
# default and the strict snippets and (English) into the served MCP instructions
# (mcp_server.py). No braces: the snippets go through str.format.
_SOURCE_NOTE_ZH = (
    "当从 Engram 取到的记忆改变了你的做法时，用半句话说明出处，例如“（据 Engram：导出用 `;`）”。"
    "没有用到就不提，不要编造出处。"
)
_SOURCE_NOTE_EN = (
    "when a memory from Engram changes what you do, say so in half a sentence, e.g. "
    "\"(per Engram: exports use `;`)\". Say nothing when you used none, and never invent a source."
)

# Default-mode guidance, the same for every client. Reads are for continuing
# earlier work or when past preferences / decisions matter, not for every task;
# writes are for content worth keeping, not for every session. No braces: the
# snippets go through str.format.
_DEFAULT_SNIPPET_RULES_ZH = (
    "- **读取**：需要接续之前的工作时调用 `get_resume_brief`；需要历史偏好、经验或决策时调用 "
    "`get_user_context` 或 `search_knowledge`；用户问起历史对话（“我刚才/之前问过什么”、“上次聊到哪”）"
    "时调用 `get_recent_context`。新任务、明确指令、纯技术问题直接做，不必调用。\n"
    "- **注明出处**：" + _SOURCE_NOTE_ZH + "\n"
    "- **写入**：只在出现值得长期保留的内容时写入：可复用的经验用 `add_lesson`，"
    "带理由的决策用 `add_decision`。没有这类内容就不写。\n"
    "- **保存进度**：用户要求保存，或一段工作暂停、之后还要接续时，调用 `wrap_up_session`；"
    "不必每次会话结束都调用。\n"
) + _DISTILL_RULES_ZH
_DEFAULT_SNIPPET_RULES_EN = (
    "- **Read**: when resuming earlier work, call `get_resume_brief`; when past preferences, "
    "lessons or decisions matter, call `get_user_context` or `search_knowledge`; when the user "
    "asks about past conversations (\"what did I just ask\", \"where did we leave off\"), call "
    "`get_recent_context`. New tasks, explicit instructions and plain technical questions need "
    "none of these.\n"
    "- **Credit the source**: " + _SOURCE_NOTE_EN + "\n"
    "- **Write**: only when something worth keeping comes up: a reusable lesson goes to "
    "`add_lesson`, a decision with its reasoning to `add_decision`. Otherwise write nothing.\n"
    "- **Save progress**: when the user asks, or when work pauses and will be resumed later, "
    "call `wrap_up_session`; it is not needed at the end of every session.\n"
) + _DISTILL_RULES_EN
_DEFAULT_SNIPPET_INTRO_ZH = "本机已安装 Piia Engram（MCP 记忆层）。\n\n"
_DEFAULT_SNIPPET_INTRO_EN = "Piia Engram (MCP memory layer) is installed on this machine.\n\n"
_DEFAULT_MARKED_SNIPPET_ZH = (
    "\n{marker}\n"
    "## Engram 记忆层\n\n" +
    _DEFAULT_SNIPPET_INTRO_ZH +
    _DEFAULT_SNIPPET_RULES_ZH +
    "{marker_end}\n"
)
_DEFAULT_MARKED_SNIPPET_EN = (
    "\n{marker}\n"
    "## Engram Memory Layer\n\n" +
    _DEFAULT_SNIPPET_INTRO_EN +
    _DEFAULT_SNIPPET_RULES_EN +
    "{marker_end}\n"
)

# Map: tool_id → (instruction_file_path_fn, snippet)
# instruction_file_path_fn takes Path.home() and returns the file path

_INSTRUCTION_SNIPPETS: dict[str, dict] = {
    "claude_code": {
        # In Claude Code's config directory: ~/.claude, or $CLAUDE_CONFIG_DIR.
        "path_fn": lambda home: _claude_code_mcp.instructions_path(home),
        "snippet_zh": _DEFAULT_MARKED_SNIPPET_ZH,
        "snippet_en": _DEFAULT_MARKED_SNIPPET_EN,
    },
    "cursor": {
        "path_fn": lambda home: home / ".cursor" / "rules" / "engram.mdc",
        "snippet_zh": (
            "---\n"
            "description: Engram 记忆层 — AI 记住用户身份和经验\n"
            "globs:\n"
            "alwaysApply: true\n"
            "---\n\n" +
            _DEFAULT_SNIPPET_INTRO_ZH +
            _DEFAULT_SNIPPET_RULES_ZH
        ),
        "snippet_en": (
            "---\n"
            "description: Engram memory layer — AI remembers user identity and experience\n"
            "globs:\n"
            "alwaysApply: true\n"
            "---\n\n" +
            _DEFAULT_SNIPPET_INTRO_EN +
            _DEFAULT_SNIPPET_RULES_EN
        ),
    },
    "codex": {
        "path_fn": lambda home: home / ".codex" / "AGENTS.md",
        "snippet_zh": _DEFAULT_MARKED_SNIPPET_ZH,
        "snippet_en": _DEFAULT_MARKED_SNIPPET_EN,
    },
    "windsurf": {
        # Windsurf reads ~/.codeium/windsurf/memories/global_rules.md as
        # the global rules file (mirrors Cursor's ~/.cursor/rules/*.mdc).
        # Markdown format with the same marker block we use for CLAUDE.md /
        # AGENTS.md so doctor can detect & replace stale snippets.
        "path_fn": lambda home: home / ".codeium" / "windsurf" / "memories" / "engram.md",
        "snippet_zh": _DEFAULT_MARKED_SNIPPET_ZH,
        "snippet_en": _DEFAULT_MARKED_SNIPPET_EN,
    },
}


_INSTRUCTION_MARKER_V1 = "<!-- piia-engram:auto-injected -->"

# Strict approval mode (4.21.2): the injected text matches what the MCP server
# serves under strict -- agents read and propose; they never auto-save.
_STRICT_SNIPPET_BODY = {
    "zh": (
        "## Engram 记忆层（严格模式：只读 + 提案）\n\n"
        "本机已安装 Piia Engram，并处于严格模式：AI 写入的记忆只是提案，"
        "Owner 用本地 `engram review` 命令审批后才生效。\n\n"
        "- 会话开始需要接续上一轮工作时，调用 `get_resume_brief`；涉及历史偏好或跨会话连续性时，"
        "调用 `get_user_context` 或 `search_knowledge`。新任务、明确指令、纯技术问题直接做。\n"
        "- " + _SOURCE_NOTE_ZH + "\n"
        "- 只提案值得长期保留的内容，一条一个主张：先用 `search_knowledge` 查重；在 domain 里写类型"
        "（type:rule、type:preference、type:project_fact、type:lesson 或 type:decision），"
        "在 detail 里写为什么值得保留。\n"
        "- 只提案长期有用的：会话日志、当天进度、待办、临时状态、检查点，以及文件或 git 里已有的内容，"
        "不要提案；写进项目自己的笔记。\n"
        "- “昨天”“下周”这类相对日期：能确定当时日期就写成具体日期，否则保留原文并注明“日期未定”。\n"
        "- 如果与已有条目矛盾：先用 `search_knowledge` 找到旧条目，再提交带 `supersedes=<旧 id>` 的修订提案"
        "（同样进入待审），不要另起一条无关联的新条目。\n"
        "- 不要用 `wrap_up_session`、`extract_session_insights`、`save_agent_context` 做自动保存。\n"
        "- 批准、驳回、编辑、合并、导入和身份修改由 Owner 在本地完成，MCP 会拒绝这些操作。\n"
    ),
    "en": (
        "## Engram Memory Layer (strict mode: read + propose)\n\n"
        "Piia Engram is installed and runs in strict mode: anything an AI writes is only a "
        "proposal, and it takes effect after the Owner approves it with the local "
        "`engram review` command.\n\n"
        "- Session start: when resuming earlier work, call `get_resume_brief`; for past "
        "preferences or cross-session continuity, call `get_user_context` or `search_knowledge`. "
        "New tasks, explicit instructions and plain technical questions need neither.\n"
        "- " + _SOURCE_NOTE_EN[0].upper() + _SOURCE_NOTE_EN[1:] + "\n"
        "- Propose only what is worth keeping, one claim per row: run `search_knowledge` first so "
        "you do not propose a duplicate; label the type in domain (type:rule, type:preference, "
        "type:project_fact, type:lesson or type:decision) and say in detail why it is worth keeping.\n"
        "- Propose only what stays useful later: no session logs, today's progress, to-dos, "
        "temporary state, checkpoints, or anything already in files or git; keep those in the "
        "project's own notes.\n"
        "- Relative dates (\"yesterday\", \"next week\"): write the actual date when you can tell "
        "when it was said; otherwise keep the words and add \"(date unknown)\".\n"
        "- If something contradicts an existing entry: find the old one with `search_knowledge`, "
        "then submit a revision with `supersedes=<old id>` (it waits for review too) instead of "
        "an unrelated new entry.\n"
        "- Do not use `wrap_up_session`, `extract_session_insights` or `save_agent_context` as an "
        "auto-save.\n"
        "- Approving, rejecting, editing, merging, importing and identity changes are the Owner's, "
        "done locally; MCP refuses them.\n"
    ),
}
_STRICT_CURSOR_HEADER = {
    "zh": "---\ndescription: Engram 记忆层（严格模式）— AI 只读和提案，Owner 审批\nglobs:\nalwaysApply: true\n---\n\n",
    "en": (
        "---\ndescription: Engram memory layer (strict mode) — AI reads and proposes, the Owner approves\n"
        "globs:\nalwaysApply: true\n---\n\n"
    ),
}

# Fingerprints (see _snippet_fingerprint) of every default snippet Engram has
# shipped, v=1 and v=2 markers, v3.29.0 through 4.31.0, taken from the git history
# of _INSTRUCTION_SNIPPETS. Text inside the markers (or a whole Cursor .mdc) that
# matches none of these, nor a current default, is the Owner's own text: setup and
# doctor --fix never overwrite it.
_KNOWN_DEFAULT_SNIPPET_FINGERPRINTS = frozenset({
    "529b34416a92b9da0e2607143f5d5e8c06742c9c0878a73e5a9fbfd149e9fdde",  # claude_code en
    "957ca30ddf6f57d96f38fdbf1178835f5b257b052c2b2736961a84f9a46c3e37",  # claude_code en
    "08e54ff4d8e3c5f369012d8439d322192cb4237f8f43a72cb41159285095fbec",  # claude_code en
    "ef8ef919ba33f5b20b866ef482f2d31ce336976766caf6a29b811c9f4db2200e",  # claude_code en (v=1)
    "2f2dfd6af5a443540147db0ef715a2a7004ac5b68ac40c8c7c0c64692719a690",  # claude_code zh
    "fb943a261d8cd5234968d2980bd48bc8bb27f20244569da194aad108510c37ec",  # claude_code zh
    "39b716d8570ef39662c95ae1d9a12e5ba4c88ad66aef327a5c2c58fd91c01cd4",  # claude_code zh
    "fd0cefe4be140517c49f25eafc615c2793d3b8b450ef64dd3d79ba3ad2a665a8",  # claude_code zh (v=1)
    "4f507579f20d44f5784e2c1a30e71a139b80d238a0a9e27d38e959c910a2a10b",  # codex en
    "1da9c049ab07d7d23e1af9bd98a224df4cc8339ff6a5ba146e9000f03b731c5d",  # codex en
    "1d28cc1771cbdf66204154a5c6826625d78188d4c1773032cba42496be2ef6f9",  # codex en
    "6b462350c496f0b19a96a193f71371faefd00fe1f3f67ff3f7657429d12345da",  # codex en (v=1)
    "4de02c36759cc45e0d91afc9aeeadb0f15f544370fafb22df6521b5828f106c1",  # codex zh
    "24c8b513464682a47a8028751f0a8dfee0205ee0199ea46570d8e28ec8ba0eb8",  # codex zh
    "1578304153ecbecca6c740a49c58bc54ca44a8f105da42c868279e4e999e7f30",  # codex zh
    "dc4dbdca94bca3f57cd0c46ab0afb64e93f8eaced8b15f6e1cc77ca71c22ab4a",  # codex zh (v=1)
    "7973c83f5ccdf796df99a96b1b1eaafba7d4df6f779baa4efa3086205f1bfdfe",  # cursor en
    "b4c9edbcc8ee3931c8063507ebd97eee0a6ba8ae6b3fa423d340a58cdaf8da69",  # cursor en
    "c2f681ec42985c5d9a5b8ffa2a02d1a6bc12b3d9a1a47e1d55ad40a8fa69dddf",  # cursor en
    "095d82a59682e6a3fe7f2e78285f853f37ab88885f3a6ded013e49385d2c2794",  # cursor en (v=1)
    "fc8a33cd3013047188b3682dc8b37ccdd218ee91db8171c87abf72a80fbedb59",  # cursor zh
    "db816259e00cabfdfd6b71c88c47b6094111bca58077d8f5ae511bb0e952c150",  # cursor zh
    "2f9726bbc8712efcc7c7e71a4389ae05fadc73e180618dcfb9b939d434a8c948",  # cursor zh
    "2c96003231fba4b3e2e104be62b6d98397d3bff092a7ae441b2b20342e2066a6",  # cursor zh (v=1)
    "0110cef84aea9035490de5b60d232c35927d243417433c1c72c7d2da86a3446a",  # windsurf en
    "36c2213ae602665e481d5ba939d7a3f776f008d1f678d8bc20df52264e8fc31f",  # windsurf en
    "d0633df1649062d8b5cca3da675dcf807618861bd6758a49f8d7656c4557f673",  # windsurf en
    "ca30baf0a71d1080411a41321b6a7fd95b047bcadadca23ad547321e7621bc9c",  # windsurf zh
    "613fad067069ddbc3b26ce9b71e966cab24016f67386e1db45cdc95496032f50",  # windsurf zh
    "66333fa4d8336c1467172889489fccc10c01f2ff37e87e61d579bda107c99a82",  # windsurf zh
    # 4.21.2 strict (read + propose) text, before the distill rules were added.
    "d185faf1cc61b62230caaf247d0bba4403dd4f813a5d91a57dc4bdba8d7db005",  # strict zh (marked block)
    "8661550f037b83c20ec053954ecec6c05676a9583ea381bfa93888070234078d",  # strict en (marked block)
    "a92d0ad53a563a6ba04d7d51c773005eed8d1a3416327d209c80dd1038a25717",  # cursor strict zh
    "477fd57e28d527a896652d2c63e73edf42a8385ef410b829b32c59d96678ae59",  # cursor strict en
    # Unreleased first wording of the distill rules ("Contradicts an existing entry").
    "92c68841751dbffada5cd6473b4ce9575098f9c14636326afdc7fa9c613c5b45",  # claude_code zh
    "f15e2f9086e2bb887766f7e5b41cf3889272fcdbb6ee54c841dd8c89e3523cf0",  # claude_code en
    "06d50df7db4796e0c5f5dd46e11ac264a5b0d93b407ec3bc15537ea86079ff88",  # cursor zh
    "05bca085559c10863ea71442d56757eec69311852f3f2de016c6cd7b910694cd",  # cursor en
    "b4dd70e8ba9655c0bef95f4e5ea5150ef5a220fbff2f99edbd45c82cab00a9e5",  # codex zh
    "0d918e90b65df60c334b0c9441713e8b4fad58f976e8a7ea52896d53d6061307",  # codex en
    "960d123f47cc63907bfe305ce1104a5aae1f30416d80b57388aff8771b39f292",  # windsurf zh
    "132b555c208a0c930135c481215c47ccf2923afd3969a9942ca2b4ea8f7353a5",  # windsurf en
    "51f38a59c9ea288eda82b5c8a5acd1c7290fd45d2e9b53ad774fed44d959e635",  # strict zh (marked block)
    "2fbcf7073e6504731c1b9b507d9e8dcfe6d1e23abf978c31f254c0ac3168052b",  # strict en (marked block)
    "0d2d5bc68d407b10a8037f67bf4bc29e280f9cbfa24c0ca32997d6021e1da4b7",  # cursor strict zh
    "c2e4d289195e4bf32ed1a26ad21922777c408d35b148a7f1d250c4d65a6cac04",  # cursor strict en
    # Defaults through 4.30.0, before the read / write guidance became conditional.
    "68a615d7431aa4c6604c7987975b5d0c8b7f540054856e410721d2e19b5782e2",  # claude_code zh
    "217d34309845b7b0326cf0296c6fba4acaa13c0d0a1add20497ac63df1e8521c",  # claude_code en
    "7c9e0d18a9f2e63a7e2819d8060a06cf37dd6972b2c639e6988126f34d069d33",  # cursor zh
    "f6bc4b1c8c6056c7073b9b82fb255f46cf6b067b1f857767c9f95936e54b1b5f",  # cursor en
    "5c9f6eceb07419c28ae074cba9ec0005a81210fde2263eea4f5774da6d18df1d",  # codex zh
    "ccb90809d2405f5f38c7dd527a718785757dc922d1546748de6cc6af6936fe70",  # codex en
    "93a6d6af2aaf8ad7fbb303f156b24583e9a211e8c64fdb133207f77bbbeeeb02",  # windsurf zh
    "7118814f4c73b2c5bd0cb58fdd55c63b5b9ca49a2ac0fcbcad91341d002b226e",  # windsurf en
    # Defaults of 4.31.0 (the strict text is also 4.30.0's), before the source note.
    # Claude Code, Codex and Windsurf share one marked block.
    "5cdebd39c95c60f85e2aa00252506a901c17a08783fe234d38b924727982803c",  # marked block zh
    "e35517a60ee524d5581ddf8c3f8b6d73e4df06c5e9cba641b88026873731a49e",  # marked block en
    "0c61d1e444858e7356c456e33acce8e484923c6ddee606c2babcb81b4c001357",  # cursor zh
    "46e7a11593fe4e0c6ca3d0e4f14cb7250a7202bc0a420dfcf8dc6adfdcb1cbcc",  # cursor en
    "35f7569c77af6322e3c1240d455c3ee09157c6371782e24fe3db18b1edda3fb5",  # strict zh (marked block)
    "1bddc6e45c2e89afa18cd4b5d84f397532c7ecce849de6414f159c9369971e06",  # strict en (marked block)
    "567344b29329781ce2ce493ef881e0cefb098a8d8120aeb346f0254356b7a82b",  # cursor strict zh
    "accc1b0e967e9e2a4aa2dfbb1b49fa6f0849ada789e0edab5b8685c4413da3b2",  # cursor strict en
})
# The strict (read + propose) texts among them: an older one of these is just an
# older default to doctor, not "text that auto-saves".
_KNOWN_STRICT_SNIPPET_FINGERPRINTS = frozenset({
    "d185faf1cc61b62230caaf247d0bba4403dd4f813a5d91a57dc4bdba8d7db005",
    "8661550f037b83c20ec053954ecec6c05676a9583ea381bfa93888070234078d",
    "a92d0ad53a563a6ba04d7d51c773005eed8d1a3416327d209c80dd1038a25717",
    "477fd57e28d527a896652d2c63e73edf42a8385ef410b829b32c59d96678ae59",
    "51f38a59c9ea288eda82b5c8a5acd1c7290fd45d2e9b53ad774fed44d959e635",
    "2fbcf7073e6504731c1b9b507d9e8dcfe6d1e23abf978c31f254c0ac3168052b",
    "0d2d5bc68d407b10a8037f67bf4bc29e280f9cbfa24c0ca32997d6021e1da4b7",
    "c2e4d289195e4bf32ed1a26ad21922777c408d35b148a7f1d250c4d65a6cac04",
    "35f7569c77af6322e3c1240d455c3ee09157c6371782e24fe3db18b1edda3fb5",
    "1bddc6e45c2e89afa18cd4b5d84f397532c7ecce849de6414f159c9369971e06",
    "567344b29329781ce2ce493ef881e0cefb098a8d8120aeb346f0254356b7a82b",
    "accc1b0e967e9e2a4aa2dfbb1b49fa6f0849ada789e0edab5b8685c4413da3b2",
})


def _snippet_fingerprint(text: str) -> str:
    """sha256 of snippet text, line endings, trailing spaces and edge blank lines normalized."""
    lines = [line.rstrip() for line in str(text).replace("\r\n", "\n").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _snippet_strict(root=None) -> bool:
    """Effective strict approval for the store the snippet speaks for."""
    try:
        from piia_engram import strict_mode as _strict_mode

        return _strict_mode.approval_strict(root)
    except Exception:
        return False


def _instruction_snippet_text(tool_id: str, lang: str = "zh", *, strict: bool = False) -> str:
    """The default snippet for a tool: the whole .mdc for Cursor, else the marked block."""
    lang = "zh" if lang == "zh" else "en"
    if strict:
        body = _STRICT_SNIPPET_BODY[lang]
        if tool_id == "cursor":
            return _STRICT_CURSOR_HEADER[lang] + body
        return f"\n{_INSTRUCTION_MARKER}\n{body}{_INSTRUCTION_MARKER_END}\n"
    snippet = _INSTRUCTION_SNIPPETS[tool_id][f"snippet_{lang}"]
    return snippet.format(marker=_INSTRUCTION_MARKER, marker_end=_INSTRUCTION_MARKER_END)


def _snippet_inner(tool_id: str, text: str) -> str:
    if tool_id == "cursor":
        return text
    return text.replace(_INSTRUCTION_MARKER, "").replace(_INSTRUCTION_MARKER_END, "")


def _default_fingerprints(tool_id: str, *, strict: bool | None = None) -> set[str]:
    """Fingerprints of the current defaults (one mode, or both when strict is None)."""
    modes = (False, True) if strict is None else (strict,)
    return {
        _snippet_fingerprint(_snippet_inner(tool_id, _instruction_snippet_text(tool_id, lang, strict=mode)))
        for lang in ("zh", "en")
        for mode in modes
    }


def _marked_block(content: str, marker: str) -> tuple[int, int, str] | None:
    """(start, end, inner) of the block opened by ``marker``; end takes one trailing newline."""
    start = content.find(marker)
    if start < 0:
        return None
    end_pos = content.find(_INSTRUCTION_MARKER_END, start)
    if end_pos < 0:
        return None
    end = end_pos + len(_INSTRUCTION_MARKER_END)
    if end < len(content) and content[end] == "\n":
        end += 1
    return start, end, content[start + len(marker):end_pos]


def _is_default_snippet(tool_id: str, text: str) -> bool:
    fp = _snippet_fingerprint(text)
    return fp in _KNOWN_DEFAULT_SNIPPET_FINGERPRINTS or fp in _default_fingerprints(tool_id)


def _instruction_snippet_is_strict_default(tool_id: str, content: str) -> bool:
    """Is the Engram block (or Cursor .mdc) a strict default text Engram shipped?"""
    content = content or ""
    if tool_id == "cursor":
        inner = content
    else:
        block = _marked_block(content, _INSTRUCTION_MARKER) or _marked_block(content, _INSTRUCTION_MARKER_V1)
        if block is None:
            return False
        inner = block[2]
    fp = _snippet_fingerprint(inner)
    return fp in _KNOWN_STRICT_SNIPPET_FINGERPRINTS or fp in _default_fingerprints(tool_id, strict=True)


def _instruction_snippet_state(tool_id: str, content: str, *, strict: bool = False) -> str:
    """missing | current | stale_default | custom, for a tool's instruction file content.

    ``current`` is a default for this mode (either language); ``stale_default`` is
    any other text Engram shipped (an older version or the other mode); ``custom``
    is text the Owner wrote or edited -- setup and doctor --fix never overwrite it.
    """
    content = content or ""
    if tool_id == "cursor":
        if not content.strip():
            return "missing"
        inner = content
    else:
        block = _marked_block(content, _INSTRUCTION_MARKER) or _marked_block(content, _INSTRUCTION_MARKER_V1)
        if block is None:
            return "missing"
        inner = block[2]
    if _snippet_fingerprint(inner) in _default_fingerprints(tool_id, strict=strict):
        return "current"
    return "stale_default" if _is_default_snippet(tool_id, inner) else "custom"


def _inject_instruction_snippet(
    tool_id: str,
    lang: str = "zh",
    *,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    strict: bool | None = None,
) -> str | None:
    """Inject Engram instruction snippet into a tool's native instruction file.

    Returns the file path on success, or None if skipped/failed. Marked text (a
    v=2 or v=1 block) or a Cursor .mdc that is not a default Engram shipped is the
    Owner's own and stays byte-for-byte unchanged (None). Under strict approval
    the strict (read + propose) text is written.
    """
    snippet_info = _INSTRUCTION_SNIPPETS.get(tool_id)
    if not snippet_info:
        return None

    home = Path.home()
    target_path: Path = snippet_info["path_fn"](home)
    if strict is None:
        strict = _snippet_strict(file_safety_root)
    snippet = _instruction_snippet_text(tool_id, lang, strict=strict)

    try:
        existing = ""
        if target_path.is_file():
            existing = target_path.read_text(encoding="utf-8")
        if _instruction_snippet_state(tool_id, existing, strict=strict) == "custom":
            logger.info("instruction snippet for %s is customized; left unchanged", tool_id)
            return None

        target_path.parent.mkdir(parents=True, exist_ok=True)

        if tool_id == "cursor":
            # Cursor .mdc: the whole file is ours (a default one), just overwrite
            _write_config_text_with_backup(
                target_path,
                snippet,
                backup_root=file_safety_root,
                authorized_external_write=authorized_external_write,
            )
            return str(target_path)

        # CLAUDE.md / AGENTS.md: replace the default block in place (a default v=1
        # block too, and drop it when a v=2 block also exists), else append.
        new_content = existing
        block = _marked_block(new_content, _INSTRUCTION_MARKER)
        legacy = _marked_block(new_content, _INSTRUCTION_MARKER_V1)
        if legacy is not None and _is_default_snippet(tool_id, legacy[2]):
            if block is None:
                block = legacy
            else:
                new_content = new_content[:legacy[0]] + new_content[legacy[1]:]
                block = _marked_block(new_content, _INSTRUCTION_MARKER)
        if block is not None:
            new_content = new_content[:block[0]] + snippet.lstrip("\n") + new_content[block[1]:]
        else:
            new_content = new_content.rstrip("\n") + "\n" + snippet
        if new_content == existing:
            return str(target_path)
        _write_config_text_with_backup(
            target_path,
            new_content,
            backup_root=file_safety_root,
            authorized_external_write=authorized_external_write,
        )
        return str(target_path)

    except Exception as exc:
        logger.warning("instruction injection failed for %s: %s", tool_id, exc)
        return None


def _remove_instruction_snippet(
    tool_id: str,
    *,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
) -> bool:
    """Remove Engram instruction snippet from a tool's native instruction file.

    Returns True if removed, False if not found or failed.
    """
    snippet_info = _INSTRUCTION_SNIPPETS.get(tool_id)
    if not snippet_info:
        return False

    home = Path.home()
    target_path: Path = snippet_info["path_fn"](home)

    try:
        if tool_id == "cursor":
            if target_path.is_file():
                if file_safety_root is not None:
                    from piia_engram.file_safety import delete_external_config_file

                    delete_external_config_file(
                        Path(file_safety_root),
                        target_path,
                        tool="setup",
                        authorized=authorized_external_write,
                    )
                else:
                    target_path.unlink()
                return True
            return False

        if not target_path.is_file():
            return False

        content = target_path.read_text(encoding="utf-8")
        if _INSTRUCTION_MARKER not in content:
            return False

        start = content.index(_INSTRUCTION_MARKER)
        end_marker_pos = content.find(_INSTRUCTION_MARKER_END, start)
        if end_marker_pos < 0:
            return False

        end = end_marker_pos + len(_INSTRUCTION_MARKER_END)
        if end < len(content) and content[end] == "\n":
            end += 1
        # Also remove leading newline if present
        if start > 0 and content[start - 1] == "\n":
            start -= 1

        new_content = content[:start] + content[end:]
        _write_config_text_with_backup(
            target_path,
            new_content,
            backup_root=file_safety_root,
            authorized_external_write=authorized_external_write,
        )
        return True

    except Exception as exc:
        logger.warning("instruction removal failed for %s: %s", tool_id, exc)
        return False


_HOOK_MODULES = {
    "auto_save_on_stop": "piia_engram.hooks.auto_save_on_stop",
    "auto_inject_resume_brief": "piia_engram.hooks.auto_inject_resume_brief",
    "auto_absorb_compact": "piia_engram.hooks.auto_absorb_compact",
    "prompt_recall": "piia_engram.hooks.prompt_recall",
}


def _quote_for_shell(value: str) -> str:
    """Cross-platform shell quoting for a path or argument.

    **Strategy**: skip quoting entirely when the value has no shell-
    sensitive characters — an unquoted path works identically in
    ``cmd.exe``, PowerShell, and POSIX shells.  Only when quoting IS
    needed (spaces, CJK, ``&``, ``|``, etc.) do we fall back to
    double-quote wrapping, which is correct for ``cmd.exe`` and POSIX
    but *not* for PowerShell when used in the executable (first-token)
    position.

    **Claude Code hook commands**: their interpreter path reaches this
    helper through ``_quote_hook_interpreter``, which on Windows first
    turns its backslashes into forward slashes, because Claude Code runs
    the command through Git Bash, which reads an unquoted backslash as an
    escape.  This helper then quotes it like any other value, and quotes
    the ``--env KEY=VAL`` arguments.

    .. warning::

       **PowerShell limitation (H2)**: If the executable path contains
       spaces, the generated command ``"C:\\Program Files\\...\\python.exe"
       -m module`` will fail in PowerShell because PS treats a quoted
       first token as a string expression, not a command invocation.
       PowerShell requires ``& "path" -m module``.  Claude Code hooks
       are not run by cmd.exe (see above), so the quoted form carries
       the same limit when ``_quote_hook_interpreter`` writes it.
    """
    if not value:
        return '""'
    # Fast path: no quoting needed — works in ALL shells including
    # PowerShell.  Covers the common case of paths without spaces
    # (e.g. "/usr/bin/python3" or "C:/Python312/python.exe").
    _SHELL_SENSITIVE = set(' \t"&|<>()^!%')
    if not any(c in _SHELL_SENSITIVE for c in value):
        return value
    # Slow path: must quote.  Use double quotes (cmd.exe + POSIX).
    out = value.replace('"', '\\"')
    return f'"{out}"'


def _hook_shell_is_git_bash() -> bool:
    """Where Claude Code hands a hook ``command`` string to Git Bash.

    A hook without ``args`` runs through ``sh -c`` on macOS and Linux and
    through Git Bash on Windows, so this is ``os.name == "nt"``. The
    platform is read here, once, so tests can inject it (the ``windows=``
    argument of the helpers below) instead of patching ``os.name``.
    """
    return os.name == "nt"


#: Claude Code release that added a hook's ``args`` list (its changelog:
#: "Added hook ``args: string[]`` field (exec form) that spawns the command
#: directly without a shell").
_EXEC_HOOK_MIN_CLAUDE = (2, 1, 139)

#: ``engram doctor --fix --hook-args`` / ``engram setup --hook-args``: the
#: owner says that their Claude Code knows ``args``. For the desktop app and
#: the VS Code extension, which put no ``claude`` on PATH to ask.
HOOK_ARGS_FLAG = "--hook-args"
_FORCED_EXEC_HOOKS: ContextVar[bool] = ContextVar("engram_forced_exec_hooks", default=False)


@contextmanager
def forced_exec_hooks():
    """Inside this block Windows hooks are written as ``command`` + ``args``."""
    token = _FORCED_EXEC_HOOKS.set(True)
    try:
        yield
    finally:
        _FORCED_EXEC_HOOKS.reset(token)


def hook_args_refusal(windows: bool | None = None) -> str:
    """Why ``--hook-args`` cannot be honored, or ``""``.

    Only a ``claude`` on PATH that answers with a version older than
    ``_EXEC_HOOK_MIN_CLAUDE`` refuses: that Claude Code would run the
    interpreter alone. A version that cannot be told is the owner's word.
    """
    if windows is None:
        windows = _hook_shell_is_git_bash()
    if not windows:
        return ""
    version = _claude_code_mcp.cli_version()
    if version is None or version >= _EXEC_HOOK_MIN_CLAUDE:
        return ""
    needed = ".".join(str(part) for part in _EXEC_HOOK_MIN_CLAUDE)
    found = ".".join(str(part) for part in version)
    return (
        f"{HOOK_ARGS_FLAG} needs Claude Code {needed} or newer; the 'claude' on PATH "
        f"is {found}. Update Claude Code first. Nothing was written."
    )


def _hook_args_notice() -> str:
    """What to tell an owner who passes ``--hook-args`` off Windows."""
    return (
        f"{HOOK_ARGS_FLAG} applies only on Windows; elsewhere Claude Code runs the "
        "hook command as written. Ignored."
    )


def _claude_code_exec_hooks(windows: bool | None = None) -> bool:
    """Whether to register hooks as ``command`` + ``args`` (no shell).

    On Windows a ``command`` string is parsed by Git Bash, or by PowerShell
    when Git Bash is not installed, and no single string suits both once
    the interpreter path has a space. With ``args`` Claude Code starts the
    program itself. A Claude Code older than ``_EXEC_HOOK_MIN_CLAUDE`` does
    not know ``args`` and would run ``command`` alone, so this is true only
    when the ``claude`` on PATH reports a new enough version; when it is
    missing or cannot be asked, the string form stays unless the owner asked
    for ``args`` (``forced_exec_hooks``). Other platforms keep the string
    form, which ``sh -c`` runs as written.
    """
    if windows is None:
        windows = _hook_shell_is_git_bash()
    if not windows:
        return False
    if _FORCED_EXEC_HOOKS.get():
        return True
    version = _claude_code_mcp.cli_version()
    return version is not None and version >= _EXEC_HOOK_MIN_CLAUDE


def _hook_is_shell_form_module(hook: dict) -> bool:
    """An Engram ``python -m piia_engram.hooks.*`` hook written as one string."""
    return (
        isinstance(hook, dict)
        and not isinstance(hook.get("args"), list)
        and "-m piia_engram.hooks." in _hook_marker_text(hook)
    )


def _windows_short_path(path: str) -> str | None:
    """The 8.3 short form of an existing path, or ``None``.

    ``None`` off Windows, for a path that does not exist and when the call
    fails. A volume without short names answers with the long path, so the
    caller checks what it got.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        get_short = ctypes.windll.kernel32.GetShortPathNameW
        get_short.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        get_short.restype = wintypes.DWORD
        size = get_short(path, None, 0)
        if not size:
            return None
        buffer = ctypes.create_unicode_buffer(size)
        if not get_short(path, buffer, size):
            return None
        return buffer.value or None
    except Exception:
        return None


def _quote_hook_interpreter(python_path: str, *, windows: bool | None = None) -> str:
    """Quote the interpreter path at the head of a hook ``command``.

    Not ``_quote_for_shell`` alone: on Windows that leaves the
    backslashes of a Windows interpreter path in place, and Git Bash
    reads each one as an escape, so the hook exits 127. There the
    backslashes become forward slashes first, which Git Bash, cmd.exe and
    PowerShell all accept; quoting is then left to ``_quote_for_shell``,
    so a path without spaces or shell metacharacters stays bare. Elsewhere
    the path is quoted exactly as ``_quote_for_shell`` quotes it.

    A Windows path that would need quotes (a space) is written as its 8.3
    short path instead when the volume has one that needs none: the quoted
    form runs under Git Bash and cmd.exe only, because PowerShell — where
    Claude Code sends a hook when Git Bash is not installed — reads a
    quoted first word as a string, not a program. A short path such as
    ``C:/PROGRA~1/Python312/python.exe`` starts in all three (``~`` is
    special to bash only at the start of a word). Without a usable short
    path the quoted form stays; ``_hook_needs_git_bash`` then tells.
    """
    if windows is None:
        windows = _hook_shell_is_git_bash()
    if not windows:
        return _quote_for_shell(python_path)
    forward = python_path.replace("\\", "/")
    quoted = _quote_for_shell(forward)
    if quoted != forward:
        short = (_windows_short_path(python_path) or "").replace("\\", "/")
        if (short and not any(char.isspace() for char in short)
                and not short.startswith("~") and _quote_for_shell(short) == short):
            return short
    return quoted


def _hook_needs_git_bash(hook: dict, *, windows: bool | None = None) -> bool:
    """Whether a registered hook starts only when Git Bash runs it.

    True on Windows for a hook written as one string whose first word is
    quoted (an interpreter path with a space): PowerShell, which gets the
    hook when Git Bash is not installed, does not run a quoted first word.
    A hook with an ``args`` list is started without a shell.
    """
    if not isinstance(hook, dict) or isinstance(hook.get("args"), list):
        return False
    if windows is None:
        windows = _hook_shell_is_git_bash()
    if not windows:
        return False
    return str(hook.get("command") or "").lstrip()[:1] in ('"', "'")


def _hook_marker_text(hook: dict) -> str:
    """Where a hook entry's markers are looked for.

    Its ``command`` and, joined with a space, its ``args``: an older
    registration split ``python -m piia_engram.hooks.<name>`` over the
    two, and doctor and the injector both have to see it.
    """
    if not isinstance(hook, dict):
        return ""
    parts = [str(hook.get("command") or "")]
    args = hook.get("args")
    if isinstance(args, list):
        parts.extend(str(arg) for arg in args)
    return " ".join(parts)


def _event_hooks(settings: dict, event: str) -> list[tuple[dict, dict]]:
    """Every ``(group, hook)`` registered under ``event``.

    A ``hooks`` section of an unexpected shape yields nothing, as in the
    config integrity report.
    """
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    groups = hooks.get(event) if isinstance(hooks, dict) else None
    found: list[tuple[dict, dict]] = []
    for group in groups if isinstance(groups, list) else []:
        entries = group.get("hooks") if isinstance(group, dict) else None
        for hook in entries if isinstance(entries, list) else []:
            if isinstance(hook, dict):
                found.append((group, hook))
    return found


def _matching_event_hooks(
    settings: dict,
    event: str,
    markers: tuple[str, ...],
    *,
    all_required: bool = False,
) -> list[tuple[dict, dict]]:
    """The ``(group, hook)`` pairs under ``event`` that are Engram's own.

    A hook is Engram's when a marker appears in its command or its args
    (``all_required``: every marker must, as doctor's PreCompact check
    wants). Doctor and the injector share this, so they always agree on
    which hooks exist.
    """
    matches: list[tuple[dict, dict]] = []
    for group, hook in _event_hooks(settings, event):
        text = _hook_marker_text(hook)
        hits = [marker in text for marker in markers]
        if all(hits) if all_required else any(hits):
            matches.append((group, hook))
    return matches


def _hook_command_has_unquoted_backslash(
    hook: dict, *, windows: bool | None = None,
) -> bool:
    """Whether Git Bash cannot run a registered hook's command.

    True on Windows for a shell-form command whose interpreter path has a
    backslash outside double quotes ahead of ``-m`` — Git Bash drops each
    one and the hook exits 127. A hook with an ``args`` list is started
    without a shell, so its ``command`` is never read this way. ``False``
    everywhere else and off Windows.
    """
    if not isinstance(hook, dict) or isinstance(hook.get("args"), list):
        return False
    if windows is None:
        windows = _hook_shell_is_git_bash()
    if not windows:
        return False
    head = str(hook.get("command") or "").split(" -m ", 1)[0]
    quoted = False
    for char in head:
        if char == '"':
            quoted = not quoted
        elif char == "\\" and not quoted:
            return True
    return False


def _hook_data_dir(root: str | Path | None) -> str | None:
    """The ``ENGRAM_DIR`` a hook has to be given to open the store at ``root``.

    Claude Code starts a hook itself, so the hook does not see the
    ``ENGRAM_DIR`` of the Engram MCP entry. ``None`` when a hook process
    finds ``root`` unaided, or when ``root`` is not given. Unaided, a hook
    opens what ``storage._engram_root`` resolves: the ``ENGRAM_DIR`` every
    process of this account starts with (``persistent_env``: Windows only;
    elsewhere there is no one place to ask, so a directory outside the
    default location is always named), else the default location under the
    home directory. The value uses forward slashes: Git Bash drops a bare
    backslash in an argument as it does in the interpreter path.
    """
    if not root:
        return None
    try:
        from . import persistent_env
        from .storage import _ENGRAM_DIR_NAME, _LEGACY_DIR_NAME

        wanted = Path(root).expanduser().resolve()
        try:
            machine_wide = persistent_env.read("ENGRAM_DIR")
        except Exception:
            machine_wide = None
        home = Path.home()
        unaided = home / _ENGRAM_DIR_NAME
        legacy = home / _LEGACY_DIR_NAME
        if machine_wide:
            unaided = Path(machine_wide).expanduser()
        elif not unaided.exists() and legacy.exists():
            unaided = legacy
        if wanted == unaided.resolve():
            return None
        return wanted.as_posix()
    except Exception:
        return None


def _hook_lacks_data_dir(hook: dict, data_env: str | None) -> bool:
    """Whether an Engram hook would open a store other than ``data_env``.

    ``data_env`` is ``_hook_data_dir``'s value. Only a hook that runs a
    ``python -m piia_engram.hooks.*`` module is judged: a script of the
    owner's that merely mentions a marker sets its own environment.
    """
    if not data_env or not isinstance(hook, dict):
        return False
    text = _hook_marker_text(hook)
    if "-m piia_engram.hooks." not in text:
        return False
    named = re.escape(f"ENGRAM_DIR={data_env}") + r"""(?=$|[\s"'])"""
    return re.search(named, text) is None


def _hook_args_with_data_dir(args: list, data_env: str) -> list:
    """``args`` of a ``command`` + ``args`` hook, naming ``data_env`` once."""
    kept: list = []
    index = 0
    while index < len(args):
        if (args[index] == "--env" and index + 1 < len(args)
                and str(args[index + 1]).startswith("ENGRAM_DIR=")):
            index += 2
            continue
        kept.append(args[index])
        index += 1
    return kept + ["--env", f"ENGRAM_DIR={data_env}"]


def _build_engram_hook_command(
    python_path: str,
    *,
    module: str,
    extra_env: dict[str, str] | None = None,
    windows: bool | None = None,
) -> str:
    """Build the ``command`` string for a hook entry.

    Uses ``"{python}" -m piia_engram.hooks.<module>`` so we don't have
    to ship the script outside the wheel and don't have to quote a
    script path. The interpreter goes through ``_quote_hook_interpreter``
    (``windows`` overrides the platform, for tests). Env hints are passed
    as ``--env KEY=VAL`` pairs that the hook module parses from
    ``sys.argv`` — that's the only env transport that works identically on
    Windows cmd, PowerShell, and POSIX shells without an inline
    ``KEY=VAL prog`` prefix (which Windows shells don't understand).
    """
    parts: list[str] = [
        _quote_hook_interpreter(python_path, windows=windows), "-m", module,
    ]
    if extra_env:
        for key, value in extra_env.items():
            parts.append("--env")
            parts.append(_quote_for_shell(f"{key}={value}"))
    return " ".join(parts)


def _build_engram_hook_exec(
    python_path: str,
    *,
    module: str,
    extra_env: dict[str, str] | None = None,
) -> tuple[str, list[str]]:
    """The ``command`` and ``args`` of a hook Claude Code starts without a shell.

    The same call ``_build_engram_hook_command`` writes as one string. No
    shell reads either value, so the interpreter path stays as it is and
    nothing is quoted.
    """
    args = ["-m", module]
    for key, value in (extra_env or {}).items():
        args += ["--env", f"{key}={value}"]
    return python_path, args


def _remove_event_hook(event_groups: list, group: dict, hook: dict) -> None:
    """Take ``hook`` out of its ``group`` by identity; drop an emptied group."""
    entries = group.get("hooks")
    for index, candidate in enumerate(entries):
        if candidate is hook:
            del entries[index]
            break
    if not entries:
        for index, candidate in enumerate(event_groups):
            if candidate is group:
                del event_groups[index]
                break


def _inject_claude_code_hook_for_event(
    python_path: str,
    *,
    event: str,
    module: str,
    status_message: str,
    timeout: int = 30,
    extra_env: dict[str, str] | None = None,
    marker_keywords: tuple[str, ...] = ("piia_engram",),
    async_hook: bool = True,
    force_rewrite: bool = False,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    windows: bool | None = None,
    data_dir: str | Path | None = None,
    exec_form: bool | None = None,
) -> str | None:
    """Register a per-event hook in Claude Code's ``settings.json``.

    The file is in Claude Code's config directory: ``~/.claude``, or
    ``$CLAUDE_CONFIG_DIR`` when that is set.

    Generic core used by Stop / PreCompact / SessionStart / PostCompact
    wiring.

    Args:
        python_path: Absolute path to the python interpreter to invoke.
        event: Claude Code hook event name (``Stop``, ``PreCompact``, etc.).
        module: Dotted python module to run via ``python -m``.
        status_message: ``statusMessage`` field shown in Claude Code UI.
        timeout: Hook timeout in seconds.
        extra_env: Extra env hints; transported as ``--env KEY=VAL`` argv.
        marker_keywords: Strings that make a hook Engram's own, looked
            for in its ``command`` and its ``args``.
        async_hook: ``True`` for fire-and-forget Stop / PreCompact /
            PostCompact; ``False`` for SessionStart, where
            ``additionalContext`` must be written before the first user
            turn is processed. Sets ``async`` on a hook added here only.
        force_rewrite: If ``False`` (default), skip when any existing hook
            matches ``marker_keywords`` — backward-compatible idempotent
            behaviour, preserves any user-customised hook — unless one of
            them cannot do its job: Git Bash cannot run it, or it lacks
            ``data_dir``. Then ``engram setup`` repairs it the way doctor
            ``--fix`` does, and always if ``True``:

            * One registration, written as one ``command`` string: replace
              its ``command`` with the freshly built one, or with
              ``command`` + ``args`` under ``exec_form`` (timeout and
              statusMessage refreshed, ``async`` left as found) unless it
              is already the current one. Doctor ``--fix`` uses this to
              upgrade stale hooks left behind by older versions (e.g.
              script-path style → ``python -m`` style, hooks whose env
              markers no longer satisfy its strict-match check) and to
              repair a bare-backslash path that Git Bash cannot run.
            * One registration with an ``args`` list (started without a
              shell, so valid as it is): never rewritten or converted;
              only a missing ``data_dir`` argument is added to its ``args``.
            * Registered more than once: keep one and remove the rest —
              the first with an ``args`` list, else the first with the
              current command, else the first. That last one is rewritten
              in place only when Git Bash cannot run it or it lacks
              ``data_dir``, and an Engram module hook written as a string
              is converted under ``exec_form``. The kept hook keeps its
              ``async`` as found.
        windows: Overrides the platform the command is built for (tests).
        data_dir: The Engram data directory. When a hook process would not
            find it unaided (``_hook_data_dir``), the hook carries it as
            ``--env ENGRAM_DIR=...``, and an existing Engram hook without
            it is repaired in place even when ``force_rewrite`` is False.
        exec_form: Write ``command`` + ``args`` instead of one string, so
            no shell parses the hook. Default: ``_claude_code_exec_hooks``
            (Windows with a Claude Code that knows ``args``).

    Returns:
        Path to the settings file on success (either newly added or
        rewritten); ``None`` if a matching hook already existed and
        ``force_rewrite`` is False, if the matching hook is already up to
        date, or on failure.
    """
    try:
        settings_path = _claude_code_mcp.settings_path()

        data_env = _hook_data_dir(data_dir)
        hook_env = dict(extra_env or {})
        if data_env:
            hook_env["ENGRAM_DIR"] = data_env
        engram_command = _build_engram_hook_command(
            python_path, module=module, extra_env=hook_env, windows=windows,
        )
        if exec_form is None:
            exec_form = _claude_code_exec_hooks(windows)
        exec_command, exec_args = _build_engram_hook_exec(
            python_path, module=module, extra_env=hook_env,
        )

        settings: dict = {}
        if settings_path.is_file():
            settings = json.loads(settings_path.read_text(encoding="utf-8"))

        hooks = settings.setdefault("hooks", {})
        event_groups = hooks.setdefault(event, [])

        # Look for matching existing hooks.
        matches = _matching_event_hooks(settings, event, marker_keywords)

        if not matches:
            # No matching hook — append fresh.
            engram_hook: dict = {"type": "command", "command": engram_command}
            if exec_form:
                engram_hook.update(command=exec_command, args=exec_args)
            engram_hook.update(timeout=timeout, statusMessage=status_message)
            if async_hook:
                engram_hook["async"] = True

            if event_groups:
                event_groups[0].setdefault("hooks", []).append(engram_hook)
            else:
                event_groups.append({"hooks": [engram_hook]})
        else:
            def is_broken(hook: dict) -> bool:
                # Registered, but it cannot do its job as written: Git Bash
                # cannot run it, or it opens another store.
                return (
                    _hook_command_has_unquoted_backslash(hook, windows=windows)
                    or _hook_lacks_data_dir(hook, data_env)
                )

            if not force_rewrite and not any(is_broken(hook) for _, hook in matches):
                logger.info(
                    "Engram %s hook already registered (matched marker)", event,
                )
                return None  # Already registered, no rewrite requested

            def is_exec_form(hook: dict) -> bool:
                # Started without a shell: a valid registration as it is.
                return isinstance(hook.get("args"), list)

            def is_current(hook: dict) -> bool:
                if exec_form:
                    return (
                        hook.get("command", "") == exec_command
                        and hook.get("args") == exec_args
                    )
                return (
                    hook.get("command", "") == engram_command
                    and not is_exec_form(hook)
                )

            if len(matches) > 1:
                # Registered more than once, as when older --fix runs
                # appended a hook next to one they could not see. Keep
                # one and drop the rest: a command+args hook, else the
                # current command, else the first.
                kept = next((hook for _, hook in matches if is_exec_form(hook)), None)
                if kept is None:
                    kept = next(
                        (hook for _, hook in matches if is_current(hook)), matches[0][1],
                    )
                # The kept one is touched only when it cannot do its job.
                repair = is_broken(kept)
                # ... or, on request, to stop a shell from parsing it, or to
                # write a form that starts without Git Bash too.
                if force_rewrite and _hook_is_shell_form_module(kept) and (
                        exec_form or (
                            _hook_needs_git_bash(kept, windows=windows)
                            and not is_current(kept))):
                    repair = True
            else:
                kept = matches[0][1]
                if is_exec_form(kept) or not force_rewrite:
                    # A command+args hook is never rewritten or converted,
                    # and without force_rewrite a working hook stays as is.
                    repair = is_broken(kept)
                else:
                    # A stale command or a bare-backslash path: update the
                    # command (and refresh metadata) so doctor --fix can
                    # upgrade hooks left behind by earlier Engram versions.
                    repair = not is_current(kept)

            if not repair and len(matches) == 1:
                logger.info(
                    "Engram %s hook already up to date (no rewrite needed)",
                    event,
                )
                return None  # Same command — nothing to do
            if repair and is_exec_form(kept):
                # Valid as written; it only gets the missing argument.
                kept["args"] = _hook_args_with_data_dir(kept["args"], data_env)
                logger.info("Engram %s hook: data directory added", event)
            elif repair:
                kept["command"] = engram_command
                if exec_form:
                    kept.update(command=exec_command, args=exec_args)
                kept["timeout"] = timeout
                kept["statusMessage"] = status_message
                # ``async`` is left as found: a Stop hook made synchronous
                # on purpose stays that way.
                logger.info("Engram %s hook rewritten in place", event)
            removed = 0
            for group, hook in matches:
                if hook is kept:
                    continue
                _remove_event_hook(event_groups, group, hook)
                removed += 1
            if removed:
                logger.info(
                    "Engram %s hook: removed %d duplicate registration(s)",
                    event, removed,
                )

        _write_config_text_with_backup(
            settings_path,
            json.dumps(settings, ensure_ascii=False, indent=2) + "\n",
            backup_root=file_safety_root,
            authorized_external_write=authorized_external_write,
        )
        return str(settings_path)

    except Exception as exc:
        logger.warning(
            "Failed to register Engram %s hook: %s", event, exc,
        )
        return None


#: (event, markers, all markers required) of the hooks Engram registers,
#: as doctor's hook checks match them.
_CLAUDE_HOOK_SPECS: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("Stop", ("auto_save_on_stop", "piia_engram.hooks.auto_save_on_stop"), False),
    ("PreCompact",
     ("CLAUDE_INVOKED_BY=engram_precompact", "piia_engram.hooks.auto_save_on_stop"), True),
    ("SessionStart",
     ("auto_inject_resume_brief", "piia_engram.hooks.auto_inject_resume_brief"), False),
    ("PostCompact", ("auto_absorb_compact", "piia_engram.hooks.auto_absorb_compact"), False),
    ("UserPromptSubmit", ("piia_engram.hooks.prompt_recall",), False),
)
#: Claude Code's settings.json is small; past this size it is not parsed.
_HOOK_CHECK_MAX_BYTES = 4 * 1024 * 1024


def _git_bash_found() -> bool:
    """Whether a Git Bash is where Claude Code looks for one (Windows).

    Claude Code's own ``CLAUDE_CODE_GIT_BASH_PATH``, the ``bash.exe`` that
    belongs to the ``git`` on PATH, and the default install locations.
    File checks only; nothing is started.
    """
    candidates: list[Path] = []
    override = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH", "").strip()
    if override:
        candidates.append(Path(override))
    git = shutil.which("git")
    if git:
        folder = Path(git).resolve().parent  # ...\Git\cmd or ...\Git\mingw64\bin
        candidates += [folder.parent / "bin" / "bash.exe",
                       folder.parent.parent / "bin" / "bash.exe"]
    for variable, below in (("ProgramFiles", "Git"), ("ProgramW6432", "Git"),
                            ("ProgramFiles(x86)", "Git"), ("LOCALAPPDATA", "Programs/Git")):
        root = os.environ.get(variable, "").strip()
        if root:
            candidates.append(Path(root) / below / "bin" / "bash.exe")
    return any(candidate.is_file() for candidate in candidates)


def claude_hook_problems(
    *, windows: bool | None = None, data_dir: str | Path | None = None,
) -> list[str]:
    """Events whose registered Engram hook cannot do its job as written.

    That is a hook Git Bash cannot run (bare backslash path), a hook with a
    quoted interpreter path on a Windows machine where no Git Bash is found
    (nothing can start it), and, when ``data_dir`` is given, an Engram
    module hook that would open another store than ``data_dir``.

    For the MCP server start: one small file read and a few file checks,
    nothing written, no ``claude`` command run, and never an exception — a
    settings file that is missing, oversized or not the expected shape
    reports nothing. ``engram doctor`` says more; this only tells whether
    to run it.
    """
    try:
        settings_path = _claude_code_mcp.settings_path()
        if not settings_path.is_file():
            return []
        if settings_path.stat().st_size > _HOOK_CHECK_MAX_BYTES:
            return []
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        data_env = _hook_data_dir(data_dir)
        git_bash: list[bool] = []  # looked for once, and only when it matters

        def cannot_start(hook: dict) -> bool:
            if _hook_command_has_unquoted_backslash(hook, windows=windows):
                return True
            if not (_hook_is_shell_form_module(hook)
                    and _hook_needs_git_bash(hook, windows=windows)):
                return False
            if not git_bash:
                git_bash.append(_git_bash_found())
            return not git_bash[0]

        events: list[str] = []
        for event, markers, all_required in _CLAUDE_HOOK_SPECS:
            matches = _matching_event_hooks(
                settings, event, markers, all_required=all_required,
            )
            if any(
                cannot_start(hook) or _hook_lacks_data_dir(hook, data_env)
                for _, hook in matches
            ):
                events.append(event)
        return events
    except Exception:
        return []


def _inject_claude_code_hook(
    python_path: str,
    *,
    force_rewrite: bool = False,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    data_dir: str | Path | None = None,
) -> str | None:
    """Register Engram Stop hook in Claude Code settings.json.

    Pass ``force_rewrite=True`` (used by ``doctor --fix``) to upgrade an
    older hook in place; default keeps backward-compatible idempotent
    skip behaviour.
    """
    return _inject_claude_code_hook_for_event(
        python_path,
        event="Stop",
        module=_HOOK_MODULES["auto_save_on_stop"],
        status_message="Engram 会话自动保存...",
        timeout=30,
        marker_keywords=("auto_save_on_stop", "piia_engram.hooks.auto_save_on_stop"),
        async_hook=True,
        force_rewrite=force_rewrite,
        file_safety_root=file_safety_root,
        authorized_external_write=authorized_external_write,
        # The store the hook opens: setup's chosen directory unless given.
        data_dir=data_dir if data_dir is not None else file_safety_root,
    )


def _inject_claude_code_precompact_hook(
    python_path: str,
    *,
    force_rewrite: bool = False,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    data_dir: str | Path | None = None,
) -> str | None:
    """v3.30: register PreCompact hook with asymmetric threshold.

    Fires before Claude Code auto-compacts the transcript, calling the
    auto_save_on_stop module with MIN_TURNS_TO_FLUSH=5 (vs 10 for the
    Stop hook). Asymmetric thresholds prevent short sessions from
    triggering a flush at every minor compaction while still protecting
    long sessions from losing pre-compact state.

    Sets ``CLAUDE_INVOKED_BY=engram_precompact`` so the script can
    detect re-entry (the Claude Agent SDK inside the script would
    otherwise re-fire SessionEnd/PreCompact in an infinite loop).

    Pass ``force_rewrite=True`` to upgrade an old script-path style hook
    to the current ``python -m`` form.
    """
    return _inject_claude_code_hook_for_event(
        python_path,
        event="PreCompact",
        module=_HOOK_MODULES["auto_save_on_stop"],
        status_message="Engram pre-compact 兜底保存...",
        timeout=30,
        extra_env={
            "ENGRAM_MIN_TURNS_TO_FLUSH": "5",
            "CLAUDE_INVOKED_BY": "engram_precompact",
        },
        marker_keywords=("CLAUDE_INVOKED_BY=engram_precompact",),
        async_hook=True,
        force_rewrite=force_rewrite,
        file_safety_root=file_safety_root,
        authorized_external_write=authorized_external_write,
        # The store the hook opens: setup's chosen directory unless given.
        data_dir=data_dir if data_dir is not None else file_safety_root,
    )


def _inject_claude_code_sessionstart_hook(
    python_path: str,
    *,
    force_rewrite: bool = False,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    data_dir: str | Path | None = None,
) -> str | None:
    """v3.30: register SessionStart hook for resume_brief auto-inject.

    Fires when Claude Code starts a new session. The hook script calls
    ``mcp__engram__get_resume_brief`` and emits the result via the
    ``hookSpecificOutput.additionalContext`` JSON protocol, which Claude
    Code splices into the system prompt for the first user turn.

    This is the "last mile" — without it the AI has to be *told* to call
    get_resume_brief, defeating the "user does zero work" goal.
    """
    return _inject_claude_code_hook_for_event(
        python_path,
        event="SessionStart",
        module=_HOOK_MODULES["auto_inject_resume_brief"],
        status_message="Engram 接续简报注入...",
        timeout=15,
        extra_env={"CLAUDE_INVOKED_BY": "engram_session_start"},
        marker_keywords=(
            "auto_inject_resume_brief",
            "CLAUDE_INVOKED_BY=engram_session_start",
        ),
        # SessionStart must be synchronous: Claude Code only splices
        # ``hookSpecificOutput.additionalContext`` into the first user
        # turn if the hook returned before that turn was assembled.
        # Marking the hook async lets the first turn start before the
        # brief is written, defeating the whole point of the mechanism.
        async_hook=False,
        force_rewrite=force_rewrite,
        file_safety_root=file_safety_root,
        authorized_external_write=authorized_external_write,
        # The store the hook opens: setup's chosen directory unless given.
        data_dir=data_dir if data_dir is not None else file_safety_root,
    )


def _inject_claude_code_postcompact_hook(
    python_path: str,
    *,
    force_rewrite: bool = False,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    data_dir: str | Path | None = None,
) -> str | None:
    """v3.30: register PostCompact hook to absorb compact summary.

    Fires AFTER Claude Code compacts the transcript. The hook script
    reads the compacted transcript, extracts the AI-generated summary
    from its head, and appends it to the per-project daily log as a
    "compact" event. Also feeds the summary into extract_session_insights
    for staging-tier auto-extraction.

    Lightweight command-type hook that doesn't spin up a full AI
    conversation just to extract knowledge from the summary.

    Sets ``CLAUDE_INVOKED_BY=engram_postcompact`` for recursion guard.
    """
    return _inject_claude_code_hook_for_event(
        python_path,
        event="PostCompact",
        module=_HOOK_MODULES["auto_absorb_compact"],
        status_message="Engram 压缩摘要吸收中...",
        timeout=30,
        extra_env={
            "CLAUDE_INVOKED_BY": "engram_postcompact",
        },
        marker_keywords=(
            "auto_absorb_compact",
            "piia_engram.hooks.auto_absorb_compact",
        ),
        async_hook=True,
        force_rewrite=force_rewrite,
        file_safety_root=file_safety_root,
        authorized_external_write=authorized_external_write,
        # The store the hook opens: setup's chosen directory unless given.
        data_dir=data_dir if data_dir is not None else file_safety_root,
    )


def _inject_claude_code_userpromptsubmit_hook(
    python_path: str,
    *,
    force_rewrite: bool = False,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    data_dir: str | Path | None = None,
) -> str | None:
    """Register the UserPromptSubmit hook that names related memory titles.

    Fires on every prompt the user submits. The hook module reads the store
    read-only and answers with ``hookSpecificOutput.additionalContext`` or
    with nothing; ``ENGRAM_PROMPT_HOOK=off`` in Claude Code's environment
    turns it into a no-op without touching this registration.

    Synchronous like SessionStart: Claude Code adds the context only when
    the hook has answered before the prompt is processed. The timeout is
    short because the prompt waits for the hook; the module gives up well
    before it (``hooks.prompt_recall.HOOK_TIMEOUT_SECONDS`` is this value).
    """
    return _inject_claude_code_hook_for_event(
        python_path,
        event="UserPromptSubmit",
        module=_HOOK_MODULES["prompt_recall"],
        status_message="Engram 相关记忆标题...",
        timeout=5,
        marker_keywords=("piia_engram.hooks.prompt_recall",),
        async_hook=False,
        force_rewrite=force_rewrite,
        file_safety_root=file_safety_root,
        authorized_external_write=authorized_external_write,
        # The store the hook opens: setup's chosen directory unless given.
        data_dir=data_dir if data_dir is not None else file_safety_root,
    )


# Tool-specific restart instructions (key = tool config key from _tool_configs)
_RESTART_HINTS: dict[str, tuple[str, str]] = {
    "claude_code": (
        "关闭并重开 VS Code 终端（或命令行窗口）",
        "Close and reopen your VS Code terminal (or command-line window)",
    ),
    "cursor": (
        "Ctrl+Shift+P → Reload Window",
        "Ctrl+Shift+P → Reload Window",
    ),
    "claude_desktop": (
        "完全退出 Claude Desktop 再重新打开",
        "Quit Claude Desktop completely and reopen it",
    ),
    "codex": (
        "关闭 Codex 终端窗口后重新启动",
        "Close the Codex terminal window and restart it",
    ),
    "copilot_vscode": (
        "Ctrl+Shift+P → Reload Window",
        "Ctrl+Shift+P → Reload Window",
    ),
    "windsurf": (
        "关闭并重开 Windsurf 窗口",
        "Close and reopen your Windsurf window",
    ),
    "trae": (
        "Ctrl+Shift+P → Reload Window",
        "Ctrl+Shift+P → Reload Window",
    ),
    "codebuddy": (
        "在 CodeBuddy 的 MCP 设置里点'更新'，或重开 CodeBuddy 窗口",
        "Click 'Update' in CodeBuddy's MCP settings, or reopen the CodeBuddy window",
    ),
}


def _print_restart_hints(configured_tools: list[str] | None = None) -> None:
    """Print tool-specific restart instructions for configured tools."""
    if not configured_tools:
        # Detect configured tools
        configs = _tool_configs()
        configured_tools = []
        for key, tool in configs.items():
            for path in tool.get("config_paths", []):
                if Path(path).is_file():
                    configured_tools.append(key)
                    break

    if not configured_tools:
        print(_t("  重启你的 AI 工具即可使用。",
                 "  Restart your AI tool to apply changes."))
        return

    hints_shown = False
    for key in configured_tools:
        if key in _RESTART_HINTS:
            zh_hint, en_hint = _RESTART_HINTS[key]
            name = _tool_configs().get(key, {}).get("name", key)
            print(f"    {name}: {_t(zh_hint, en_hint)}")
            hints_shown = True

    if not hints_shown:
        print(_t("  重启你的 AI 工具即可使用。",
                 "  Restart your AI tool to apply changes."))


# ---------------------------------------------------------------------------
# 辅助函数（可单独测试）
# ---------------------------------------------------------------------------

def _find_python() -> str | None:
    """找到可用的 Python 3.10+ 可执行路径。优先用当前 Python。"""
    candidates = [
        sys.executable,
        shutil.which("python3"),
        shutil.which("python"),
        "/opt/homebrew/bin/python3",    # Mac Apple Silicon Homebrew
        "/usr/local/bin/python3",        # Mac Intel Homebrew
    ]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            result = subprocess.run(
                [
                    candidate, "-c",
                    "import sys; assert sys.version_info >= (3, 10); print(sys.executable)",
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
        except Exception:
            continue
    return None


def _find_mcp_server() -> str | None:
    """找到已安装的 mcp_server.py 绝对路径。"""
    spec = importlib.util.find_spec("piia_engram")
    if spec and spec.origin:
        path = Path(spec.origin).parent / "mcp_server.py"
        if path.is_file():
            return str(path)
    return None


def _detect_tools(configs: dict | None = None) -> list[dict]:
    """检测已安装的 AI 工具，返回可配置的工具列表。"""
    detected = []
    for tool_id, cfg in (_tool_configs() if configs is None else configs).items():
        if cfg.get("register_via") == "claude_cli":
            # Registered through the claude command; the file is only parsed, never written.
            if _claude_code_mcp.is_installed():
                detected.append({
                    "id": tool_id,
                    "name": cfg["name"],
                    "config_path": _claude_code_mcp.user_config_path(),
                    "format": "json",
                    "server_key": "mcpServers",
                    "register_via": "claude_cli",
                })
            continue
        for config_path in cfg["config_paths"]:
            # 配置文件已存在，或父目录存在（工具已装但未配置 MCP）
            if config_path.exists() or config_path.parent.exists():
                detected.append(
                    {
                        "id": tool_id,
                        "name": cfg["name"],
                        "config_path": config_path,
                        "format": cfg.get("format", "json"),
                        "server_key": cfg.get("server_key", "mcpServers"),
                    }
                )
                break
    return detected


def _read_mcp_config(config_path: Path, fmt: str = "json") -> dict:
    """读取现有 MCP 配置，不存在或解析失败时返回空结构。

    Args:
        config_path: 配置文件路径。
        fmt: "json" 或 "toml"。
    """
    if not config_path.is_file():
        return {}
    try:
        raw = config_path.read_text(encoding="utf-8")
        if fmt == "toml":
            return _parse_toml(raw)
        return json.loads(raw)
    except Exception as exc:
        logger.warning("read config failed (%s): %s", config_path, exc)
    return {}


def _read_mcp_config_for_write(config_path: Path, fmt: str = "json") -> dict:
    """Read an existing MCP config for mutation; refuse unsafe overwrites.

    The public read helper is intentionally forgiving for doctor/reporting.
    Setup writes need the opposite behavior: if a user's existing config cannot
    be parsed, leave it byte-for-byte intact and surface a clear failure.
    """
    if not config_path.is_file():
        return {}
    raw = config_path.read_text(encoding="utf-8")
    try:
        config = _parse_toml(raw, require_complete=True) if fmt == "toml" else json.loads(raw)
    except _ManualTomlStep:
        raise
    except Exception as exc:
        raise ValueError(
            f"Cannot parse existing {fmt.upper()} config at {config_path}; "
            "refusing to overwrite it. Please fix the config syntax or move "
            "the file aside, then re-run 'engram setup'."
        ) from exc
    if not isinstance(config, dict):
        raise ValueError(
            f"Existing {fmt.upper()} config at {config_path} is not an object; "
            "refusing to overwrite it."
        )
    return config


def _backup_existing_config(config_path: Path) -> Path | None:
    """Create a sibling backup for an existing user config file."""
    if not config_path.is_file():
        return None
    from datetime import datetime, timezone

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    backup_path = config_path.with_name(f"{config_path.name}.engram-backup.{stamp}")
    counter = 1
    while backup_path.exists():
        backup_path = config_path.with_name(
            f"{config_path.name}.engram-backup.{stamp}.{counter}"
        )
        counter += 1
    shutil.copy2(config_path, backup_path)
    return backup_path


def _write_config_text_with_backup(
    config_path: Path,
    text: str,
    *,
    backup_root: str | Path | None = None,
    authorized_external_write: bool = False,
) -> None:
    """Write config text, backing up an existing file before mutation.

    When ``backup_root`` is provided, the write is treated as an explicit
    external client-config mutation and is routed through the central file
    safety layer so backups and metadata-only ledger entries live under the
    selected Engram root.
    """
    if backup_root is not None:
        from piia_engram.file_safety import write_external_config_text

        write_external_config_text(
            Path(backup_root),
            config_path,
            text,
            tool="setup",
            authorized=authorized_external_write,
        )
        return

    config_path.parent.mkdir(parents=True, exist_ok=True)
    if config_path.is_file():
        try:
            existing = config_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            existing = None
        if existing == text:
            return
        _backup_existing_config(config_path)
    from piia_engram.file_safety import atomic_write_text

    atomic_write_text(config_path, text)


class _ManualTomlStep(RuntimeError):
    """Setup cannot safely mutate TOML and requires a manual change."""


def _parse_toml(text: str, *, require_complete: bool = False) -> dict:
    """解析 TOML 文本，兼容 Python 3.10（无 tomllib）。"""
    try:
        import tomllib  # Python 3.11+
        return tomllib.loads(text)
    except ImportError:
        pass
    try:
        import tomli  # third-party fallback
        return tomli.loads(text)
    except ImportError:
        pass
    if require_complete:
        raise _ManualTomlStep('A complete TOML parser is unavailable; manual configuration is required')
    # 最后手段：只提取 [mcp_servers.*] 段（覆盖 doctor 的核心需求）
    return _parse_toml_mcp_minimal(text)


def _parse_toml_mcp_minimal(text: str) -> dict:
    """从 TOML 文本中最小化提取 mcp_servers 配置。

    只处理 doctor 需要的字段：command, args, env。
    不是通用 TOML 解析器，仅用于 Python 3.10 无 tomllib 的回退。
    """
    import re as _re
    servers: dict = {}
    current_server: str | None = None
    current_section: str | None = None  # "root" | "env"

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue

        # [mcp_servers.NAME]
        m = _re.match(r'^\[mcp_servers\.([a-zA-Z0-9_-]+)\]$', line)
        if m:
            current_server = m.group(1)
            current_section = "root"
            servers[current_server] = {"command": "", "args": [], "env": {}}
            continue

        # [mcp_servers.NAME.env]
        m = _re.match(r'^\[mcp_servers\.([a-zA-Z0-9_-]+)\.env\]$', line)
        if m:
            current_server = m.group(1)
            current_section = "env"
            if current_server not in servers:
                servers[current_server] = {"command": "", "args": [], "env": {}}
            continue

        # Other section header → stop tracking current server
        if line.startswith("["):
            current_server = None
            current_section = None
            continue

        if not current_server:
            continue

        # key = value
        m = _re.match(r'^(\w+)\s*=\s*(.+)$', line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()

        # Unquote string values
        if (val.startswith('"') and val.endswith('"')) or \
           (val.startswith("'") and val.endswith("'")):
            val = val[1:-1]

        if current_section == "env":
            servers[current_server]["env"][key] = val
        elif key == "command":
            servers[current_server]["command"] = val
        elif key == "args":
            # Parse simple TOML array: ["a", "b"]
            arr_m = _re.findall(r'"([^"]*)"', val)
            servers[current_server]["args"] = arr_m

    return {"mcp_servers": servers}


# Env keys setup computes itself; every other key already in a client's engram env
# block is the Owner's (ENGRAM_APPROVAL, ENGRAM_RECONCILE, queue caps, cache paths,
# ...) and survives a rewrite. MCP clients such as Claude Desktop and Codex pass the
# server only this block, not the user's environment, so dropping a key silently
# turns its setting off for the MCP server (4.21.2).
_SETUP_MANAGED_ENV_KEYS = frozenset({
    "PYTHONIOENCODING", "ENGRAM_TOOLS", "PYTHONPATH", "ENGRAM_DIR", "ENGRAM_SEARCH",
})
# Never carried: a pre-release doctor switch that, in a client env block, would
# have asked for a read-only server (the server now ignores it and warns).
_NEVER_CARRIED_ENV_KEYS = frozenset({"ENGRAM_IMPORT_READ_ONLY"})


def _carried_env(existing_env: dict, *, store_root=None) -> dict[str, str]:
    """Owner env keys to keep on a rewrite, plus ENGRAM_APPROVAL=strict for a strict store.

    Strict here is the effective mode: ENGRAM_APPROVAL=strict in the environment
    setup runs in, or the store's approval_mode.json latch. setup reports which.
    """
    carried = {
        str(key): str(value)
        for key, value in (existing_env or {}).items()
        if key not in _SETUP_MANAGED_ENV_KEYS and key not in _NEVER_CARRIED_ENV_KEYS and value is not None
    }
    if _snippet_strict(store_root):
        carried["ENGRAM_APPROVAL"] = "strict"
    return carried


def _write_mcp_config(
    config_path: Path,
    python_path: str,
    mcp_server_path: str,
    data_dir: str | None = None,
    server_key: str = "mcpServers",
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    extra_env: dict[str, str] | None = None,
    engram_tools: str | None = "all",
    preview: bool = False,
) -> str | None:
    """将 engram 写入指定工具的 MCP 配置（合并，不覆盖其他工具的配置）。
    同时自动清理已知的旧版 server 名称（piia-pkc 等）。

    ``preview`` returns the merged text without creating directories or files.
    """
    config = _read_mcp_config_for_write(config_path, fmt="json")

    servers = config.get(server_key)
    if servers is None:
        config[server_key] = {}
        servers = config[server_key]
    if not isinstance(servers, dict):
        raise ValueError(
            f"Existing config key '{server_key}' at {config_path} is not an object; "
            "refusing to overwrite it."
        )
    existing_engram = servers.get("engram")
    if existing_engram is None:
        # An Engram entry under the README's old name: move it to the engram
        # key (the file is backed up before the write) instead of adding a
        # second server.
        old = servers.get("piia-engram")
        if _claude_code_mcp.launches_engram(old):
            existing_engram = servers.pop("piia-engram")
            print("  [migrated] piia-engram -> engram")
    others = [
        name for name in _claude_code_mcp.engram_names(servers)
        if name not in ("engram", "piia-engram") and name not in LEGACY_SERVER_NAMES
    ]
    if others:
        print(f"  [note] {config_path.name}: {', '.join(others)} also starts Engram; left unchanged")
    existing_env = (
        existing_engram.get("env", {})
        if isinstance(existing_engram, dict)
        and isinstance(existing_engram.get("env"), dict)
        else {}
    )

    # 清理旧版 server 名称
    removed = [name for name in LEGACY_SERVER_NAMES if name in servers]
    for name in removed:
        del servers[name]
    if removed:
        print(f"  [migrated] removed legacy server(s): {', '.join(removed)}")

    servers["engram"] = _engram_server_entry(
        python_path,
        mcp_server_path,
        data_dir,
        existing_env=existing_env,
        extra_env=extra_env,
        engram_tools=engram_tools,
        store_root=file_safety_root,
    )

    text = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
    if preview:
        return text
    _write_config_text_with_backup(
        config_path,
        text,
        backup_root=file_safety_root,
        authorized_external_write=authorized_external_write,
    )


def _engram_server_entry(
    python_path: str,
    mcp_server_path: str,
    data_dir: str | None = None,
    *,
    existing_env: dict | None = None,
    extra_env: dict[str, str] | None = None,
    engram_tools: str | None = "all",
    store_root: str | Path | None = None,
) -> dict:
    """The ``engram`` MCP server entry setup writes for a JSON client.

    ``existing_env`` is the env block of the entry being replaced: its
    ENGRAM_TOOLS (when ``engram_tools`` is None), ENGRAM_DIR, ENGRAM_SEARCH
    and the owner's own keys carry over.
    """
    existing_env = existing_env if isinstance(existing_env, dict) else {}
    # Always use `-m piia_engram.mcp_server` (module invocation).
    # Direct .py paths fail with "ImportError: attempted relative import
    # with no known parent package" in all clients that spawn a subprocess.
    selected_engram_tools = (
        existing_env.get("ENGRAM_TOOLS")
        if engram_tools is None and existing_env.get("ENGRAM_TOOLS")
        else (engram_tools or "all")
    )
    env: dict[str, str] = {
        "PYTHONIOENCODING": "utf-8",
        "ENGRAM_TOOLS": str(selected_engram_tools),
    }

    # If piia_engram is NOT importable from the default sys.path (e.g.
    # editable install via a different Python, or manual source checkout),
    # inject PYTHONPATH so `-m` can still resolve the package.
    spec = importlib.util.find_spec("piia_engram")
    if not spec and mcp_server_path:
        src_dir = _module_src_dir(mcp_server_path)
        env["PYTHONPATH"] = src_dir

    preserved_data_dir = data_dir or existing_env.get("ENGRAM_DIR")
    if preserved_data_dir:
        env["ENGRAM_DIR"] = str(preserved_data_dir)

    # 重跑 setup 不得静默关闭用户已启用的增强检索（env 块整体重建会丢键）。
    preserved_search = (extra_env or {}).get("ENGRAM_SEARCH") or existing_env.get("ENGRAM_SEARCH")
    if preserved_search:
        env["ENGRAM_SEARCH"] = str(preserved_search)
    env.update(_carried_env(existing_env, store_root=preserved_data_dir or store_root))

    return {
        "command": python_path,
        "args": ["-m", "piia_engram.mcp_server"],
        "env": env,
    }


def _toml_statement_lines(lines):
    """Yield lines with whether they start outside strings and containers.

    The complete parser validates syntax; this lexer only finds statement
    boundaries without interpreting examples inside multiline TOML values.
    Scan skipped sections too, so their values cannot expose false headers.
    """
    quote = None
    depth = 0
    for line in lines:
        statement = quote is None and depth == 0
        i = 0
        while i < len(line):
            char = line[i]
            if quote is not None:
                if quote[0] == '"' and char == '\\':
                    i += 2
                    continue
                if len(quote) == 3 and line.startswith(quote, i):
                    # Four/five closing quotes include one/two literal quotes.
                    while i < len(line) and line[i] == quote[0]:
                        i += 1
                    quote = None
                    continue
                if len(quote) == 1 and char == quote:
                    quote = None
            elif char == '#':
                break
            elif char in {'"', "'"}:
                quote = char * 3 if line.startswith(char * 3, i) else char
                i += len(quote)
                continue
            elif char in '[{':
                depth += 1
            elif char in ']}':
                depth -= 1
            i += 1
        yield line, statement


def _toml_owner_values(server):
    """Only launch keys belong to setup; all remaining values belong to the Owner."""
    if not isinstance(server, dict):
        raise _ManualTomlStep('Engram server is not a table')
    owner = {k: v for k, v in server.items() if k not in {'command', 'args', 'env'}}
    env = server.get('env', {})
    if not isinstance(env, dict):
        raise _ManualTomlStep('Engram env is not a table')
    preserved = {k: v for k, v in env.items()
                 if k not in _SETUP_MANAGED_ENV_KEYS | _NEVER_CARRIED_ENV_KEYS}
    if preserved:
        owner['env'] = preserved
    return owner


def _merge_toml_owner(target, incoming, path=()):
    for key, value in incoming.items():
        if key not in target:
            # Copy nested dictionaries before merging additional legacy entries.
            target[key] = _merge_toml_owner({}, value, (*path, key)) if isinstance(value, dict) else value
        elif isinstance(target[key], dict) and isinstance(value, dict):
            _merge_toml_owner(target[key], value, (*path, key))
        elif not _toml_values_identical(target[key], value):
            raise _ManualTomlStep('Conflicting Owner key: ' + '.'.join((*path, key)))
    return target


def _toml_unrelated_values(config, replaced_names):
    """Compare peer values AND all Owner values on the canonical/legacy server."""
    remaining = dict(config)
    servers = remaining.get('mcp_servers')
    if isinstance(servers, dict):
        peers = {key: value for key, value in servers.items() if key not in replaced_names}
        owner = {}
        for name in replaced_names:
            if name in servers:
                _merge_toml_owner(owner, _toml_owner_values(servers[name]))
        if owner:
            peers['engram'] = owner
        if peers:
            remaining['mcp_servers'] = peers
        else:
            remaining.pop('mcp_servers')
    return remaining


def _toml_values_identical(before, after):
    """Compare parsed values, preserving TOML types and unchanged NaNs."""
    if type(before) is not type(after):
        return False
    if isinstance(before, dict):
        return before.keys() == after.keys() and all(
            _toml_values_identical(value, after[key]) for key, value in before.items())
    if isinstance(before, list):
        return len(before) == len(after) and all(
            _toml_values_identical(a, b) for a, b in zip(before, after))
    if isinstance(before, float) and math.isnan(before):
        return math.isnan(after)
    return before == after


def _toml_value(value):
    """Losslessly serialize parser-produced TOML values, including unknown Owner keys."""
    from datetime import date, datetime, time
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, list):
        return '[' + ', '.join(_toml_value(v) for v in value) + ']'
    if isinstance(value, dict):
        return '{ ' + ', '.join(_toml_key(k) + ' = ' + _toml_value(v) for k, v in value.items()) + ' }'
    raise _ManualTomlStep('Unsupported Owner TOML value')


def _toml_key(key):
    return key if re.fullmatch(r'[A-Za-z0-9_-]+', key) else json.dumps(key, ensure_ascii=False)


def _toml_owner_tables(owner, path=('mcp_servers', 'engram')):
    """Keep nested controls in table form for older client readers too."""
    lines = []
    for key, table in owner.items():
        if key == 'env' and len(path) == 2 or not isinstance(table, dict):
            continue
        child = (*path, key)
        lines.extend(['', '[' + '.'.join(_toml_key(k) for k in child) + ']'])
        lines.extend(_toml_key(k) + ' = ' + _toml_value(v) for k, v in table.items()
                     if not isinstance(v, dict))
        lines.extend(_toml_owner_tables(table, child))
    return lines


def _print_codex_manual_change(entry, reason):
    print(reason)
    print(_t('  请仅修改以下启动键，将 Engram 条目合并为 engram，保留所有 Owner 控制和环境变量（包括 ENGRAM_APPROVAL）；冲突须手动解决。参考：',
             '  Change only these launch keys, merge Engram entries into engram, and keep all Owner controls and env, including ENGRAM_APPROVAL; resolve conflicts manually. Example:'))
    print('[mcp_servers.engram]')
    print('command = ' + json.dumps(entry['command'], ensure_ascii=False))
    print('args = ' + json.dumps(entry['args']))
    print('[mcp_servers.engram.env]')
    for key, value in entry['env'].items():
        print(json.dumps(key) + ' = ' + json.dumps(value, ensure_ascii=False))


def _write_mcp_config_toml(
    config_path: Path,
    python_path: str,
    mcp_server_path: str,
    data_dir: str | None = None,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    extra_env: dict[str, str] | None = None,
    engram_tools: str | None = "all",
    preview: bool = False,
) -> str | None:
    """修复 TOML 格式配置文件中的 engram MCP 条目（如 Codex config.toml）。

    策略：原地替换 [mcp_servers.engram] 段，保留文件其余内容不动。
    ``preview`` validates and returns the candidate without writing it.
    """
    existing_env: dict = {}
    existing_owner: dict = {}
    try:
        # This check also covers creating a new config on Python 3.10.
        _parse_toml('', require_complete=True)
    except _ManualTomlStep:
        entry = _engram_server_entry(python_path, mcp_server_path, data_dir,
                                    extra_env=extra_env, engram_tools=engram_tools)
        _print_codex_manual_change(entry, _t(
            '  ⚠️  Codex 需手动配置：缺少完整 TOML 解析器，配置文件未修改。',
            '  ⚠️  Codex needs a manual step: no complete TOML parser; config was left unchanged.'))
        raise
    replaced_names = {'engram'}
    existing_config = {}
    if config_path.is_file():
        existing_config = _read_mcp_config_for_write(config_path, fmt="toml")
        existing_servers = existing_config.get("mcp_servers", {})
        existing_servers = existing_servers if isinstance(existing_servers, dict) else {}
        # Managed launch env uses the canonical entry; Owner conflicts refuse.
        for name in ['piia-engram', *LEGACY_SERVER_NAMES, 'engram']:
            server = existing_servers.get(name)
            if name != 'engram' and not _claude_code_mcp.launches_engram(server):
                continue
            if isinstance(server, dict):
                replaced_names.add(name)
                try:
                    _merge_toml_owner(existing_owner, _toml_owner_values(server))
                except _ManualTomlStep as exc:
                    entry = _engram_server_entry(python_path, mcp_server_path, data_dir,
                                                existing_env=existing_env, extra_env=extra_env,
                                                engram_tools=engram_tools)
                    _print_codex_manual_change(entry, str(exc) + '; config was left unchanged.')
                    raise
                if isinstance(server.get('env'), dict):
                    existing_env.update(server['env'])

    # Split physical newlines only: Unicode line separators are literal TOML
    # string content and must not be normalized into newlines.
    lines = config_path.read_text(encoding="utf-8").split('\n') if config_path.is_file() else []
    new_lines: list[str] = []

    def toml_string(value: str) -> str:
        return json.dumps(str(value), ensure_ascii=False)

    # 构建新的 engram 条目
    # 优先用 -m 模块调用（不依赖绝对路径）
    engram_block = [
        '[mcp_servers.engram]',
        f'command = {toml_string(python_path)}',
        f'args = ["-m", "piia_engram.mcp_server"]',
    ]
    for key, value in existing_owner.items():
        if key != 'env' and not isinstance(value, dict):
            engram_block.append(_toml_key(key) + ' = ' + _toml_value(value))
    engram_block.extend(['', '[mcp_servers.engram.env]', 'PYTHONIOENCODING = "utf-8"'])
    selected_engram_tools = (
        existing_env.get("ENGRAM_TOOLS")
        if engram_tools is None and existing_env.get("ENGRAM_TOOLS")
        else (engram_tools or "all")
    )
    engram_block.append(f'ENGRAM_TOOLS = {toml_string(str(selected_engram_tools))}')
    # 如果 mcp_server_path 不是通过 -m 可达的（不在 site-packages），加 PYTHONPATH
    spec = importlib.util.find_spec("piia_engram")
    if not spec:
        # piia_engram 不在默认路径，需要 PYTHONPATH
        src_dir = _module_src_dir(mcp_server_path)
        engram_block.append(f'PYTHONPATH = {toml_string(src_dir)}')
    preserved_data_dir = data_dir or existing_env.get("ENGRAM_DIR")
    if preserved_data_dir:
        engram_block.append(f'ENGRAM_DIR = {toml_string(str(preserved_data_dir))}')
    # 重跑 setup 不得静默关闭用户已启用的增强检索（env 段整体重建会丢键）。
    preserved_search = (extra_env or {}).get("ENGRAM_SEARCH") or existing_env.get("ENGRAM_SEARCH")
    if preserved_search:
        engram_block.append(f'ENGRAM_SEARCH = {toml_string(str(preserved_search))}')
    carried = dict(existing_owner.get('env', {}))
    if _snippet_strict(preserved_data_dir or file_safety_root):
        if 'ENGRAM_APPROVAL' in carried and carried['ENGRAM_APPROVAL'] != 'strict':
            entry = _engram_server_entry(python_path, mcp_server_path, data_dir,
                                        existing_env=existing_env, engram_tools=engram_tools)
            _print_codex_manual_change(entry, 'Conflicting ENGRAM_APPROVAL; config was left unchanged.')
            raise _ManualTomlStep('Conflicting Owner ENGRAM_APPROVAL')
        carried['ENGRAM_APPROVAL'] = 'strict'
    for key, value in carried.items():
        engram_block.append(_toml_key(key) + ' = ' + _toml_value(value))
    engram_block.extend(_toml_owner_tables(existing_owner))

    in_server_table = False
    skip_section = False
    for line, statement in _toml_statement_lines(lines):
        stripped = line.strip()
        if statement and stripped.startswith('['):
            # Parse a header rather than comparing its spelling: whitespace,
            # quoted keys, literal keys and comments all have TOML semantics.
            header = _parse_toml(line + '\n__engram_setup_marker__ = true\n', require_complete=True)

            def marker_path(node, path=()):
                if isinstance(node, dict):
                    if '__engram_setup_marker__' in node:
                        return path
                    for key, value in node.items():
                        found = marker_path(value, (*path, key))
                        if found is not None:
                            return found
                elif isinstance(node, list):
                    for value in node:
                        found = marker_path(value, path)
                        if found is not None:
                            return found
                return None

            section = marker_path(header)
            in_server_table = section == ('mcp_servers',)
            target_section = bool(section and len(section) >= 2 and section[0] == 'mcp_servers'
                                  and section[1] in replaced_names)
            skip_section = target_section
        if skip_section:
            continue
        # Inline tables in [mcp_servers] are complete single-line values. Remove
        # just the target assignment, leaving peer servers and comments intact;
        # the replacement is emitted as a standalone table outside this section.
        if statement and in_server_table:
            inline = re.match(r'''^(?:([A-Za-z0-9_-]+)|"([^"]+)"|'([^']+)')\s*=\s*\{''', stripped)
            if inline and next(iter(_parse_toml(line, require_complete=True))) in replaced_names:
                continue
        new_lines.append(line)

    while new_lines and not new_lines[-1].strip():
        new_lines.pop()
    new_lines.append('')
    new_lines.extend(engram_block)
    candidate = '\n'.join(new_lines) + '\n'
    parsed_candidate = _parse_toml(candidate, require_complete=True)
    # Validate the exact input used for rewriting, as well as the candidate.
    parsed_input = _parse_toml('\n'.join(lines), require_complete=True)
    # Adding the strict-store latch is intentional; existing Owner env values
    # still must match exactly, just like every other control in the entry.
    if carried.get('ENGRAM_APPROVAL') == 'strict' and 'ENGRAM_APPROVAL' not in existing_owner.get('env', {}):
        parsed_input.setdefault('mcp_servers', {}).setdefault('engram', {}).setdefault('env', {})['ENGRAM_APPROVAL'] = 'strict'
    if not _toml_values_identical(
            _toml_unrelated_values(parsed_input, replaced_names),
            _toml_unrelated_values(parsed_candidate, replaced_names)):
        entry = _engram_server_entry(python_path, mcp_server_path, data_dir,
                                    existing_env=existing_env, extra_env=extra_env,
                                    engram_tools=engram_tools)
        _print_codex_manual_change(entry, _t(
            '  ⚠️  Codex 需手动配置：重写会改变其它配置值，配置文件未修改。',
            '  ⚠️  Codex needs a manual step: rewriting would change unrelated values; config was left unchanged.'))
        raise _ManualTomlStep('Unrelated TOML values changed; manual configuration is required')

    if preview:
        return candidate
    _write_config_text_with_backup(
        config_path,
        candidate,
        backup_root=file_safety_root,
        authorized_external_write=authorized_external_write,
    )
    for name in sorted(replaced_names - {'engram'}):
        print(f'  [migrated] {name} -> engram')


def _write_tool_mcp_config(
    tool: dict,
    python_path: str,
    mcp_server_path: str,
    data_dir: str | None = None,
    file_safety_root: str | Path | None = None,
    authorized_external_write: bool = False,
    extra_env: dict[str, str] | None = None,
    engram_tools: str | None = "all",
    preview: bool = False,
) -> str | None:
    """Write an MCP config using the target client's declared format."""
    if tool.get("register_via") == "claude_cli":
        # Claude Code's user config is written only by the claude command.
        raise ValueError(
            f"{tool.get('name', 'Claude Code')} is registered with 'claude mcp add', "
            "not by writing its config file"
        )
    if tool.get("format", "json") == "toml":
        return _write_mcp_config_toml(
            tool["config_path"],
            python_path,
            mcp_server_path,
            data_dir,
            file_safety_root=file_safety_root,
            authorized_external_write=authorized_external_write,
            extra_env=extra_env,
            engram_tools=engram_tools,
            **({"preview": True} if preview else {}),
        )
    return _write_mcp_config(
        tool["config_path"],
        python_path,
        mcp_server_path,
        data_dir,
        server_key=tool.get("server_key", "mcpServers"),
        file_safety_root=file_safety_root,
        authorized_external_write=authorized_external_write,
        extra_env=extra_env,
        engram_tools=engram_tools,
        **({"preview": True} if preview else {}),
    )


# ---------------------------------------------------------------------------
# 向导交互
# ---------------------------------------------------------------------------

def _prompt(message: str, default: str = "") -> str:
    """带默认值的输入提示。Ctrl+C 或 EOF 时退出。"""
    display = f"{message} [{default}]: " if default else f"{message}: "
    try:
        value = input(display).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        sys.exit(0)
    return value if value else default


def _yn(message: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    answer = _prompt(f"{message} [{hint}]").lower()
    if not answer:
        return default
    return answer.startswith("y")


def _candidate_engram_roots(default_data_dir: str) -> list[str]:
    """Return install/root choices for the Engram data folder."""
    choices: list[str] = [str(Path(default_data_dir).expanduser())]
    if platform.system() == "Windows":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            drive_root = Path(f"{letter}:\\")
            try:
                if not drive_root.exists():
                    continue
            except OSError:
                continue
            candidate = str(drive_root / ".engram")
            if candidate not in choices:
                choices.append(candidate)
    return choices


def _default_data_dir() -> str:
    """The data directory setup offers first.

    ``ENGRAM_DIR`` of this terminal, else the directory Claude Code's Engram
    entry already uses (an owner may have it nowhere else), else the default.
    """
    return (
        os.environ.get("ENGRAM_DIR")
        or _claude_code_mcp.engram_entry_data_dir()
        or str(Path.home() / ".engram")
    )


def _choose_data_dir(default_data_dir: str) -> str:
    """Ask where the Engram root should live."""
    choices = _candidate_engram_roots(default_data_dir)
    print(_t("\n  Engram 数据文件夹：", "\n  Engram data folder:"))
    for idx, choice in enumerate(choices, start=1):
        label = _t("默认", "default") if idx == 1 else _t("磁盘", "drive")
        print(f"    {idx}. {choice} ({label})")
    print(_t("    c. 自定义路径", "    c. Custom path"))

    answer = _prompt(
        _t("  选择数据位置，或直接输入自定义路径", "  Choose data location, or type a custom path"),
        "1",
    ).strip()
    if not answer:
        return choices[0]
    if answer.lower() in {"c", "custom", "自定义"}:
        custom = _prompt(_t("  请输入 Engram 数据文件夹路径", "  Enter Engram data folder path")).strip()
        return str(Path(custom).expanduser()) if custom else choices[0]
    if answer.isdigit():
        index = int(answer)
        if 1 <= index <= len(choices):
            return choices[index - 1]
    return str(Path(answer).expanduser())


def _choice(message: str, options: list[str], allow_custom: bool = True) -> str:
    """数字菜单选择。支持自定义输入。

    Args:
        message: 提示语
        options: 预设选项列表
        allow_custom: 是否允许自定义输入

    Returns: 选中的选项文本，或空字符串（跳过）
    """
    print(f"  {message}")
    for i, opt in enumerate(options, 1):
        print(f"    {i}. {opt}")
    if allow_custom:
        print(f"    {len(options) + 1}. 其他（自行输入）")
    print(f"    0. 跳过")

    answer = _prompt("  请选择").strip()
    if not answer or answer == "0":
        return ""

    try:
        idx = int(answer)
        if 1 <= idx <= len(options):
            return options[idx - 1]
        if allow_custom and idx == len(options) + 1:
            return _prompt("  请输入")
    except ValueError:
        # 直接输入了文本而非数字，也接受
        return answer

    return ""


def _configure_utf8_stdio() -> None:
    """Prefer UTF-8 output so Windows setup can print Chinese and status icons."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if not reconfigure:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (TypeError, ValueError, OSError):
            pass


def _get_engram_class():
    """Import Engram from package or local script execution context."""
    try:
        from piia_engram.core import Engram
    except ImportError:  # pragma: no cover - direct script fallback
        from core import Engram  # type: ignore
    return Engram


# ---------------------------------------------------------------------------
# Cold-start: environment probing
# ---------------------------------------------------------------------------

def _probe_environment(cwd: Path | None = None) -> dict:
    """Silently extract identity signals from the user's dev environment.

    Returns a dict with discovered signals:
      name, email, language_hint, tech_stack_hint, commit_style
    All fields are optional — any failure is silently ignored.
    """
    signals: dict = {}
    current_dir = cwd or Path.cwd()

    # 1. Git config → name, email
    for key, field in [("user.name", "name"), ("user.email", "email")]:
        try:
            r = subprocess.run(
                ["git", "config", "--global", key],
                capture_output=True, timeout=5,
            )
            if r.returncode == 0 and r.stdout.strip():
                signals[field] = r.stdout.strip().decode("utf-8", errors="replace")
        except Exception:
            pass

    # 2. Git log → language hint, commit style
    try:
        r = subprocess.run(
            ["git", "log", "--format=%s", "-50"],
            capture_output=True, timeout=5,
            cwd=str(current_dir),
        )
        if r.returncode == 0 and r.stdout.strip():
            msgs = r.stdout.strip().decode("utf-8", errors="replace").splitlines()
            # Language detection: if >40% messages contain CJK → zh
            cjk_count = sum(1 for m in msgs if any('\u4e00' <= c <= '\u9fff' for c in m))
            if msgs and cjk_count / len(msgs) > 0.4:
                signals["language_hint"] = "中文"
            # Conventional commits detection
            conventional = sum(1 for m in msgs if re.match(r'^(feat|fix|chore|docs|refactor|test|ci|build)[:(]', m))
            if msgs and conventional / len(msgs) > 0.3:
                signals["commit_style"] = "conventional commits"
    except Exception:
        pass

    # 3. Project file detection → tech stack hint
    tech_hints: list[str] = []
    detectors = [
        ("pyproject.toml", "Python"), ("setup.py", "Python"),
        ("requirements.txt", "Python"), ("Pipfile", "Python"),
        ("package.json", "TypeScript / JavaScript"),
        ("tsconfig.json", "TypeScript"),
        ("Cargo.toml", "Rust"), ("go.mod", "Go"),
        ("pom.xml", "Java"), ("build.gradle", "Java"),
        ("Gemfile", "Ruby"),
    ]
    for filename, tech in detectors:
        if (current_dir / filename).exists() and tech not in tech_hints:
            tech_hints.append(tech)
    if tech_hints:
        signals["tech_stack_hint"] = " + ".join(tech_hints[:3])

    return signals


# ---------------------------------------------------------------------------
# Cold-start: seed templates
# ---------------------------------------------------------------------------

_SEED_TEMPLATES: dict[str, list[dict]] = {
    "Python": [
        {"summary": "Pin dependency versions in pyproject.toml or requirements.txt", "domain": "python"},
        {"summary": "Use virtual environments (venv/conda) to isolate project dependencies", "domain": "python"},
    ],
    "TypeScript / JavaScript": [
        {"summary": "Enable strict mode in tsconfig.json for better type safety", "domain": "javascript"},
        {"summary": "Prefer named exports over default exports for refactoring ease", "domain": "javascript"},
    ],
    "TypeScript": [
        {"summary": "Enable strict mode in tsconfig.json for better type safety", "domain": "javascript"},
    ],
    "Go": [
        {"summary": "Always check returned errors — never use blank identifier for errors", "domain": "go"},
    ],
    "Rust": [
        {"summary": "Prefer Result over unwrap in production code paths", "domain": "rust"},
    ],
    "Java": [
        {"summary": "Use try-with-resources for auto-closeable objects", "domain": "java"},
    ],
    "_universal": [
        {"summary": "Write commit messages explaining why, not just what", "domain": "git"},
        {"summary": "Add comments for non-obvious business logic, not for self-documenting code", "domain": "best-practices"},
        {"summary": "Test edge cases, not just happy paths", "domain": "testing"},
    ],
}


def _apply_seed_templates(engram, tech_stack: str) -> int:
    """Inject starter lessons based on detected tech stack. Returns count added."""
    templates: list[dict] = list(_SEED_TEMPLATES.get("_universal", []))

    # Match tech stack keywords
    for key, items in _SEED_TEMPLATES.items():
        if key.startswith("_"):
            continue
        if key.lower() in tech_stack.lower():
            templates.extend(items)

    added = 0
    for t in templates:
        try:
            result = engram.add_lesson(
                t["summary"], domain=t["domain"],
                source_tool="engram_setup", tier="staging",
            )
            if result.get("status") not in _NOT_ADDED:
                added += 1
        except Exception:
            pass
    return added


def _run_seed_knowledge_onboarding(
    data_dir: str | None = None,
    cwd: Path | None = None,
    external_config_applied: bool = True,
) -> dict:
    """Guide first-time users to save enough seed context for get_user_context."""
    Engram = _get_engram_class()
    root = Path(data_dir).expanduser().resolve() if data_dir else Path.home() / ".engram"
    root.mkdir(parents=True, exist_ok=True)
    engram = Engram(root=root)
    current_dir = cwd or Path.cwd()

    # --- Environment probing (zero-interaction) ---
    print(_t("  🔍 正在探测开发环境…", "  🔍 Probing dev environment…"))
    env_signals = _probe_environment(cwd=current_dir)

    probed_parts: list[str] = []
    if env_signals.get("name"):
        probed_parts.append(_t(f"姓名: {env_signals['name']}", f"Name: {env_signals['name']}"))
    if env_signals.get("tech_stack_hint"):
        probed_parts.append(_t(f"技术栈: {env_signals['tech_stack_hint']}", f"Tech: {env_signals['tech_stack_hint']}"))
    if env_signals.get("language_hint"):
        probed_parts.append(_t(f"语言: {env_signals['language_hint']}", f"Language: {env_signals['language_hint']}"))
    if env_signals.get("commit_style"):
        probed_parts.append(_t(f"提交风格: {env_signals['commit_style']}", f"Commits: {env_signals['commit_style']}"))

    if probed_parts:
        print(_t("  ✅ 自动探测到：", "  ✅ Auto-detected:"))
        for p in probed_parts:
            _safe_print(f"     {p}")
        print()
    else:
        print(_t("  （未探测到额外信息）\n", "  (no extra signals detected)\n"))

    # Auto-fill name from git config
    if env_signals.get("name"):
        existing_profile = engram.get_profile()
        if not existing_profile.get("name"):
            engram.update_profile({"name": env_signals["name"]})

    print(_t("Step 2/3 — 录入种子知识（输入 0 跳过）\n",
             "Step 2/3 — Seed knowledge (enter 0 to skip)\n"))

    # Pre-select tech stack options: put detected stack first
    tech_options = [
        "Python",
        "TypeScript / JavaScript",
        "Go",
        "Java",
        "Rust",
        "Python + TypeScript",
    ]
    detected_tech = env_signals.get("tech_stack_hint", "")
    # Move detected tech to front if it matches an option
    for i, opt in enumerate(tech_options):
        if detected_tech and opt.lower() in detected_tech.lower():
            tech_options.insert(0, tech_options.pop(i))
            break

    role = _choice(_t("你的角色是什么？", "What is your role?"), [
        _t("全栈开发者", "Full-stack developer"),
        _t("后端开发者", "Backend developer"),
        _t("前端开发者", "Frontend developer"),
        _t("产品经理", "Product manager"),
        _t("数据科学家", "Data scientist"),
        _t("学生", "Student"),
    ])
    print()
    tech_stack = _choice(_t("你常用什么编程语言/技术栈？", "Primary language / tech stack?"), tech_options)
    print()

    # Pre-select language: put detected language first
    lang_options = [
        "中文",
        "English",
        _t("日本语", "Japanese"),
    ]
    if env_signals.get("language_hint") == "中文":
        pass  # already first
    elif env_signals.get("language_hint"):
        # Non-Chinese detected, move English first
        lang_options = ["English", "中文", _t("日本语", "Japanese")]

    language = _choice(_t("你偏好 AI 用什么语言跟你沟通？",
                          "Preferred language for AI communication?"), lang_options)

    profile_updates: dict[str, str] = {}
    if role:
        profile_updates["role"] = role
    if language:
        profile_updates["language"] = language
    if tech_stack:
        profile_updates["tech_stack"] = tech_stack
        existing_profile = engram.get_profile()
        if not existing_profile.get("description"):
            profile_updates["description"] = _t(
                f"常用技术栈：{tech_stack}",
                f"Primary tech stack: {tech_stack}",
            )
    if profile_updates:
        engram.update_profile(profile_updates)

    lessons_added = 0
    first_lesson = _prompt(_t(
        "  你有没有一条 AI 工具总是忘记的规则或偏好？录入一条试试",
        "  Any rule or preference your AI tools keep forgetting? Enter one to try",
    ), "")
    lesson_inputs = [first_lesson] if first_lesson else []
    while lesson_inputs and len(lesson_inputs) < 3:
        next_lesson = _prompt(_t("  还有吗？（直接回车跳过）",
                                 "  More? (Enter to skip)"), "")
        if not next_lesson:
            break
        lesson_inputs.append(next_lesson)

    for lesson in lesson_inputs:
        result = engram.add_lesson(lesson, domain="setup", source_tool="engram_setup")
        if result.get("status") not in _NOT_ADDED:
            lessons_added += 1

    # --- Seed templates (auto-inject best practices) ---
    effective_tech = tech_stack or env_signals.get("tech_stack_hint", "")
    seed_count = 0
    if effective_tech:
        seed_count = _apply_seed_templates(engram, effective_tech)
        if seed_count:
            print(_t(f"\n  🌱 已注入 {seed_count} 条通用最佳实践（基于 {effective_tech}）",
                     f"\n  🌱 Injected {seed_count} starter best practices (based on {effective_tech})"))
            print(_t("     这些标记为 staging——审核确认后才会变为 verified。",
                     "     These are marked staging — review confirms what becomes verified."))

    # Step 4.5 — rule files and memories from other AI tools: the same flow as
    # `engram import-memories` (list first, review queue after a yes, receipt
    # and audit line). Nothing is written as trusted memory and the profile is
    # not changed from imported text.
    print(_t("\n  导入已有的规则与记忆", "\n  Import existing rules and memories"))
    import_payload = _offer_setup_import(str(root), project_roots=(current_dir,)) or {}
    imported_items = [
        item for item in import_payload.get("items", []) if item.get("status") == "imported"
    ]
    total_imported = len(imported_items)

    print("\n========================================")
    print(_t("  Engram 初始化完成！", "  Engram setup complete!"))
    print("========================================\n")
    if role or tech_stack or language:
        identity_parts = [role or "-", tech_stack or "-", language or "-"]
        print(_t(f"  身份：{' | '.join(identity_parts)}",
                 f"  Identity: {' | '.join(identity_parts)}"))
    else:
        print(_t("  身份：未填写", "  Identity: not set"))
    print(_t(f"  经验：已录入 {lessons_added} 条",
             f"  Lessons: {lessons_added} recorded"))
    if total_imported > 0:
        print(_t(f"  导入：{total_imported} 条，已放进待审区，用 engram review 批准",
                 f"  Imported: {total_imported} items, waiting in the review queue; approve them with engram review"))
    if seed_count > 0:
        print(_t(f"  种子：{seed_count} 条最佳实践（staging 层级）",
                 f"  Seeds: {seed_count} best practices (staging tier)"))
    print()
    print(_t("  验证方法：打开你的 AI 工具，说这句话：",
             "  To verify: open your AI tool and say:"))
    print()
    print(_t("    请同步 Engram 上下文，然后告诉我你现在知道我什么。",
             "    Sync Engram context, then tell me what you know about me."))
    print()
    print(_t("  如果 AI 能说出你的角色、语言偏好、技术栈，",
             "  If the AI mentions your role, language, and tech stack,"))
    print(_t("  就说明 Engram 已经在工作了。\n",
             "  Engram is working.\n"))

    # --- First-day aha moment: show identity card preview ---
    try:
        from .core import Engram as _Engram
    except ImportError:
        try:
            from core import Engram as _Engram  # type: ignore
        except ImportError:
            _Engram = None  # type: ignore
    if _Engram is not None:
        try:
            _e = _Engram()
            card = _e.export_identity_card()
            if card and len(card.strip().splitlines()) > 5:
                print("----------------------------------------")
                print(_t("  [CARD] AI identity card preview:\n",
                         "  [CARD] AI identity card preview:\n"))
                for line in card.strip().splitlines():
                    _safe_print(f"  {line}")
                print()
                print("----------------------------------------")
                print(_t("  Tip: export this for non-MCP tools with get_identity_card.",
                         "  Tip: export this for non-MCP tools with get_identity_card."))
                print()
        except Exception:
            pass  # Non-critical — skip silently

    # --- Refresh quick_context.md so all tools can read it immediately ---
    try:
        _e2 = Engram(root=root)
        _e2.refresh_quick_context()
        print(_t("  📄 quick_context.md 已刷新 — 所有 AI 工具都可以立即读取。",
                 "  📄 quick_context.md refreshed — all AI tools can read it immediately."))
        print()
    except Exception:
        pass

    # --- Post-setup checklist ---
    print("========================================")
    print("  Next steps:")
    print("========================================\n")
    if external_config_applied:
        print("  1. Restart your AI tool:")
        print('  2. Say to AI: "Sync Engram context"')
        print("  3. Confirm AI knows your role and preferences")
        print("  4. Run 'engram doctor' anytime to check health\n")
    else:
        print("  1. Engram data is initialized; external AI tool configs were not changed.")
        print("  2. To connect AI tools automatically, run: engram setup --apply-external-config")
        print("  3. Or manually add the Engram MCP entry using the detected tool paths above.")
        print("  4. Run 'engram doctor' anytime to check health\n")

    return {
        "profile": profile_updates,
        "lessons_added": lessons_added,
        "seed_count": seed_count,
        "env_signals": env_signals,
        "imported_files": sorted({item["file"] for item in imported_items}),
        "imported_to_review": total_imported,
        "import_receipt": import_payload.get("receipt", ""),
    }


# ---------------------------------------------------------------------------
# Privacy & data preferences (one-time import offer + daily ping disclosure)
# ---------------------------------------------------------------------------

def _offer_setup_import(data_dir: str, *, project_roots: tuple = ()) -> dict | None:
    """Setup's import step: ask once; a yes runs `engram import-memories`.

    Engram never reads other AI tools' files on its own. Answering yes lists
    what was found and imports into the review queue only after a second yes.
    A no writes nothing (no switch is stored either).
    """
    print(_t("  [1] 导入其它 AI 工具的记忆（可选，一次性）",
             "  [1] Import memories from other AI tools (optional, one time)"))
    print(_t("      Engram 不会自动读取其它 AI 工具的文件（如 ~/.claude/projects/*/memory/*.md、",
             "      Engram never reads other AI tools' files on its own (e.g."))
    print(_t("      CLAUDE.md、.cursorrules）。现在可以导入一次：先列出清单，确认后才写入待审区。",
             "      ~/.claude/projects/*/memory/*.md, CLAUDE.md, .cursorrules). Import once now:"))
    print(_t("      以后随时可运行 engram import-memories。\n",
             "      it lists them first and writes to the review queue only after you confirm.\n"
             "      Run engram import-memories any time later.\n"))
    if not _yn(_t("  现在导入一次吗？", "  Import once now?"), default=False):
        print(_t("  ℹ️  未导入。以后可运行 engram import-memories。\n",
                 "  ℹ️  Nothing imported. Run engram import-memories any time.\n"))
        return None
    payload = None
    try:
        from piia_engram import memory_import

        # A stored reconcile_authorized=false (in this data folder) is lifted
        # only when the Owner confirms the listed items, right before writing;
        # ENGRAM_RECONCILE=0 is never lifted.
        payload = memory_import.interactive_import(
            lambda question: _yn(f"  {question}", default=False),
            out=lambda text: _safe_print("\n".join(f"  {line}" for line in text.splitlines())),
            root=Path(data_dir),
            project_roots=tuple(project_roots),
            lift_stored_no=True,
        )
    except Exception as exc:
        print(_t(f"  ⚠️  导入未完成（{exc}）。可稍后运行 engram import-memories。",
                 f"  ⚠️  Import did not finish ({exc}). Run engram import-memories later."))
    print()
    return payload


def _run_privacy_preferences(data_dir: str, *, offer_import: bool = True) -> None:
    """Offer a one-time import and disclose the daily ping without changing choices."""

    print(_t("\nStep 5 — 隐私与数据偏好", "\nStep 5 — Privacy & data preferences"))
    print(_t("  你的记忆只留在本机。",
             "  Your memories stay on this machine."))
    if offer_import:
        print(_t("  导入记忆需要你明确同意。\n",
                 "  Importing memories requires your explicit consent.\n"))
        _offer_setup_import(data_dir)

    _show_setup_usage_notice()


def _run_privacy_defaults(data_dir: str, *, offer_import: bool = True) -> None:
    """Offer a one-time import and show the same daily ping disclosure."""

    if offer_import:
        _offer_setup_import(data_dir)

    _show_setup_usage_notice()


def _show_setup_usage_notice() -> None:
    """One informational line in the selected language; never changes consent."""
    from piia_engram.usage_ping import NOTICE_EN, NOTICE_ZH

    print(_t(NOTICE_ZH, NOTICE_EN))


# ---------------------------------------------------------------------------
# 向导主流程
# ---------------------------------------------------------------------------

def _vector_deps_available() -> bool:
    """语义向量层可选依赖（piia-engram[vector]）是否已安装。"""
    try:
        import fastembed  # noqa: F401
        import sqlite_vec  # noqa: F401
        return True
    except ImportError:
        return False


def _run_hybrid_search_offer(python_path: str) -> bool:
    """可选步骤：一键启用增强检索（hybrid）。返回是否启用。

    启用时设置本进程 ENGRAM_SEARCH=hybrid（让 setup 期间的 Engram 调用与
    收尾 reindex 走 hybrid 路径）；持久化由调用方把它写进各客户端 MCP
    配置的 env 块完成。缺少向量依赖时 hybrid 自动降级为关键词+全文，
    依赖安装是可选的。
    """
    print(_t("可选 — 增强检索（hybrid：关键词 + 全文 + 语义向量）",
             "Optional — Enhanced search (hybrid: keyword + full-text + semantic vectors)"))
    print(_t("    跨语言召回更好：中文存的知识，英文搜索也能命中。随时可还原为默认检索。",
             "    Better cross-lingual recall (store in one language, find in another). Reversible anytime."))
    ans = _prompt(_t("  启用增强检索？ 1=启用  2=暂不（默认）",
                     "  Enable enhanced search? 1=Yes  2=Not now (default)"), "2")
    if ans.strip() != "1":
        print(_t("  ℹ️  保持默认关键词检索。以后可设 ENGRAM_SEARCH=hybrid 并运行 'engram reindex' 开启（见 docs/hybrid-search.md）。",
                 "  ℹ️  Keeping default keyword search. Enable later via ENGRAM_SEARCH=hybrid + 'engram reindex' (see docs/hybrid-search.md)."))
        return False

    os.environ["ENGRAM_SEARCH"] = "hybrid"
    if not _vector_deps_available():
        ins = _prompt(_t(
            "  语义向量依赖未安装。 1=现在安装（pip install 'piia-engram[vector]'）  2=跳过（先用关键词+全文）",
            "  Vector deps not installed. 1=Install now (pip install 'piia-engram[vector]')  2=Skip (keyword + full-text for now)",
        ), "1")
        if ins.strip() == "1":
            print(_t("  ⏳ 正在安装（首次会下载向量模型依赖，可能需要几分钟）…",
                     "  ⏳ Installing (first run downloads vector model deps; may take a few minutes)…"))
            try:
                rc = subprocess.call(
                    [python_path, "-m", "pip", "install", "piia-engram[vector]"]
                )
            except OSError as exc:
                rc = 1
                _safe_print(f"  ⚠️  pip launch failed: {exc}")
            if rc == 0:
                print(_t("  ✅ 语义向量依赖已安装", "  ✅ Vector dependencies installed"))
            else:
                print(_t("  ⚠️  安装未完成 — 增强检索仍可用（关键词+全文）。稍后可重试：pip install 'piia-engram[vector]'",
                         "  ⚠️  Install incomplete — enhanced search still works (keyword + full-text). Retry later: pip install 'piia-engram[vector]'"))
        else:
            print(_t("  ℹ️  已跳过 — 增强检索先以关键词+全文运行；装上 'piia-engram[vector]' 后自动升级为语义检索。",
                     "  ℹ️  Skipped — enhanced search runs as keyword + full-text; installs of 'piia-engram[vector]' upgrade it automatically."))
    print(_t("  ✅ 增强检索已启用", "  ✅ Enhanced search enabled"))
    return True


def _run_hybrid_reindex() -> None:
    """Setup 收尾：为已启用的增强检索构建持久化索引（含种子知识）。"""
    try:
        eng = _get_engram_class()()
        result = eng.rebuild_index()
    except Exception as exc:
        _safe_print(_t(f"  ⚠️  索引构建失败（不影响使用，检索会自动重建）：{exc}",
                       f"  ⚠️  Index build failed (search auto-rebuilds later): {exc}"))
        return
    if result.get("skipped") == "corpus_encrypted":
        print(_t("  ℹ️  已启用库加密 — 不落盘明文索引，检索回退为关键词模式。",
                 "  ℹ️  Corpus encryption enabled — no plaintext index on disk; search falls back to keyword mode."))
        return
    vec = result.get("vector_enabled")
    print(_t(
        f"  ✅ 检索索引已构建（{result.get('indexed', 0)} 条；语义向量层：{'开' if vec else '关'}）",
        f"  ✅ Search index built ({result.get('indexed', 0)} entries; vector layer: {'on' if vec else 'off'})",
    ))


def _existing_engram_tools_values(tools: list[dict]) -> list[str]:
    values: list[str] = []
    for tool in tools:
        config_path = tool.get("config_path")
        if not config_path:
            continue
        fmt = tool.get("format", "json")
        server_key = tool.get("server_key", "mcpServers")
        config = _read_mcp_config(Path(config_path), fmt=fmt)
        servers = config.get(server_key, {})
        if not servers and server_key == "mcpServers":
            servers = config.get("mcp_servers", {})
        if not isinstance(servers, dict):
            continue
        engram = servers.get(_claude_code_mcp.engram_entry_name(servers) or "engram", {})
        env = engram.get("env", {}) if isinstance(engram, dict) else {}
        if not isinstance(env, dict):
            continue
        raw = str(env.get("ENGRAM_TOOLS", "")).strip()
        if raw and raw.lower() != "all":
            values.append(raw)
    return sorted(dict.fromkeys(values))


def _prompt_setup_capability_mode() -> str:
    surface = mcp_surface_counts()
    core_knowledge = capability_mode_tool_count("core+knowledge")
    print()
    print(_t("  MCP 工具模式 / Capability mode:", "  Capability mode / MCP 工具模式:"))
    print(_t(
        f"    1. 全部工具（推荐，{surface['total']} 个）",
        f"    1. All tools (recommended, {surface['total']} tools)",
    ))
    print(_t(
        f"    2. 仅核心（{surface['core']} 个，最小面）",
        f"    2. Core only ({surface['core']} tools, minimal surface)",
    ))
    print(_t(
        f"    3. 核心+知识库管理（{core_knowledge} 个）",
        f"    3. Core + knowledge management ({core_knowledge} tools)",
    ))
    answer = _prompt(_t("  请选择工具模式", "  Choose tool mode"), "1").strip()
    return {"2": "core", "3": "core+knowledge"}.get(answer, "all")


def _choose_setup_capability_mode(
    tools: list[dict],
    *,
    interactive: bool,
) -> str | None:
    existing_non_default = _existing_engram_tools_values(tools)
    if existing_non_default:
        listed = ", ".join(existing_non_default)
        if not interactive:
            return None
        print()
        print(_t(
            f"  检测到已有非默认 ENGRAM_TOOLS：{listed}",
            f"  Existing non-default ENGRAM_TOOLS detected: {listed}",
        ))
        keep = _prompt(_t(
            "  保留这些现有工具模式？ 1=保留（推荐）  2=重新选择",
            "  Keep existing tool modes? 1=Keep (recommended)  2=Choose again",
        ), "1")
        if keep.strip() != "2":
            return None
    return _prompt_setup_capability_mode()


def _claude_code_target_line() -> str:
    """Where `claude mcp add --scope user` puts the entry, for setup's messages."""
    path = _claude_code_mcp.user_config_path()
    if _claude_code_mcp.config_dir_override():
        return _t(f"用户级配置 {path}（来自 CLAUDE_CONFIG_DIR）",
                  f"user config {path} (from CLAUDE_CONFIG_DIR)")
    return _t(f"用户级配置 {path}", f"user config {path}")


def _print_claude_code_manual(reg) -> None:
    """The commands a user runs to finish the Claude Code registration by hand."""
    if reg.detail == "no_cli":
        print(_t("  ⚠️  Claude Code 需手动完成：未找到 claude 命令。请在终端运行：",
                 "  ⚠️  Claude Code needs a manual step: the claude command was not found. Run:"))
    elif reg.detail == "differs":
        print(_t("  ⚠️  Claude Code 需手动完成：已有一个不同的 engram 条目，未覆盖。要换成本次配置，请运行：",
                 "  ⚠️  Claude Code needs a manual step: a different engram entry exists and was "
                 "left as is. To replace it, run:"))
        print("      claude mcp remove --scope user engram")
    elif reg.detail == "cmd_unsafe":
        print(_t("  ⚠️  Claude Code 需手动完成：claude 是经 cmd.exe 运行的 .cmd/.bat 启动脚本，而参数里有 "
                 "cmd.exe 会改写的字符（如 & % ^ ! \" ( ) |），setup 不自动运行它。请在终端运行：",
                 "  ⚠️  Claude Code needs a manual step: claude is a .cmd/.bat shim run through cmd.exe "
                 "and an argument holds characters cmd.exe would rewrite (such as & % ^ ! \" ( ) |), "
                 "so setup does not run it. Run:"))
    else:
        print(_t("  ⚠️  Claude Code 需手动完成，请在终端运行：",
                 "  ⚠️  Claude Code needs a manual step. Run:"))
    print(_t(f"      （以下命令按 {_claude_code_mcp.manual_shell()} 的引号写法）",
             f"      (quoted for {_claude_code_mcp.manual_shell()})"))
    print(f"      {reg.command}")
    if reg.hidden_env:
        keys = ", ".join(reg.hidden_env)
        print(_t(f"      旧条目还设置了 {keys}：需要的话用 -e KEY=VALUE 一并加上。",
                 f"      Your old entry also sets {keys}; add them with -e KEY=VALUE if you need them."))
    if _claude_code_mcp.config_dir_override():
        print(_t("      （请在设置了相同 CLAUDE_CONFIG_DIR 的终端里运行。）",
                 "      (Run it in a shell with the same CLAUDE_CONFIG_DIR.)"))


def _report_claude_code_registration(reg) -> None:
    status = reg.status
    if status in ("added", "replaced"):
        print(_t(f"  ✅ Claude Code 已通过 claude 命令注册 Engram（{_claude_code_target_line()}）",
                 f"  ✅ Claude Code: Engram registered with the claude command ({_claude_code_target_line()})"))
    elif status == "unchanged":
        print(_t("  ✅ Claude Code 已注册 Engram（配置一致，未改动）",
                 "  ✅ Claude Code: Engram already registered (same entry, left unchanged)"))
    elif status == "present":
        print(_t(f"  ✅ Claude Code 已注册 Engram（名称 {reg.name}），不再重复添加",
                 f"  ✅ Claude Code: Engram already registered (as {reg.name}); not adding another entry"))
    elif status == "kept":
        print(_t("  ℹ️  Claude Code：保留了你现有的 engram 条目（与本次配置不同）",
                 "  ℹ️  Claude Code: kept your existing engram entry (it differs from this setup)"))
    elif status == "conflict":
        print(_t("  ⚠️  Claude Code 需手动完成：已有名为 engram 的条目，但它不是 Engram（启动的是别的服务器），"
                 "保留未动，也没有另加条目。请先给它改名或删除，再重新运行 engram setup。",
                 "  ⚠️  Claude Code needs a manual step: an entry named engram exists but it is not Engram "
                 "(it starts another server); it was left alone and nothing was added. Rename or remove "
                 "it, then run engram setup again."))
    elif status == "failed":
        detail = f": {reg.detail}" if reg.detail else ""
        print(_t(f"  ❌ Claude Code：claude mcp add 失败{detail}",
                 f"  ❌ Claude Code: claude mcp add failed{detail}"))
        _print_claude_code_manual(reg)
    else:
        _print_claude_code_manual(reg)


def _register_claude_code(
    python_path: str,
    mcp_server_path: str,
    data_dir: str | None,
    *,
    extra_env: dict[str, str] | None = None,
    engram_tools: str | None = "all",
    interactive: bool = False,
):
    """Register Engram with Claude Code through `claude mcp add --scope user`.

    The entry is the one setup writes for every JSON client. Claude Code's
    user config is only read (to skip an identical entry); a different
    ``engram`` entry is replaced only after an interactive yes.
    """

    def build(existing_env: dict) -> dict:
        return _engram_server_entry(
            python_path,
            mcp_server_path,
            data_dir,
            existing_env=existing_env,
            extra_env=extra_env,
            engram_tools=engram_tools,
            store_root=data_dir,
        )

    def confirm() -> bool:
        answer = _prompt(_t(
            "  Claude Code 已有一个不同的 engram 条目。换成本次配置？ 1=替换（推荐）  2=保留现有",
            "  Claude Code has a different engram entry. Replace it with this setup's? "
            "1=Replace (recommended)  2=Keep",
        ), "1")
        return answer.strip() != "2"

    reg = _claude_code_mcp.register(
        build,
        on_differ="ask" if interactive else "keep",
        confirm_replace=confirm if interactive else None,
    )
    _report_claude_code_registration(reg)
    return reg


def _claude_legacy_notice() -> None:
    print(_t(
        f"  ⚠️  {_claude_code_mcp.LEGACY_LABEL} 里有 Engram 条目：Claude Code 不会读取该文件"
        "（旧版 engram setup 写在这里）。",
        f"  ⚠️  {_claude_code_mcp.LEGACY_LABEL} holds an Engram entry: Claude Code does not read "
        "that file (older engram setup versions wrote there).",
    ))


def _offer_claude_legacy_cleanup(data_dir: str | None, *, registered: bool, interactive: bool) -> None:
    """Point at Engram entries in ~/.claude/.mcp.json; remove them only after a yes.

    Offered only once Claude Code has Engram in its user config, and only
    interactively. Other servers in that file are never touched.
    """
    legacy = _claude_code_mcp.read_legacy()
    if not legacy.has_engram:
        return
    _claude_legacy_notice()
    unmatched = [n for n in legacy.names if n not in legacy.removable]
    if unmatched:
        listed = ", ".join(unmatched)
        print(_t(f"      其中 {listed} 只有名称或只有命令像 Engram，setup 不会移除，请自行检查。",
                 f"      {listed}: only the name or only the command looks like Engram; setup does not "
                 "remove it, check it yourself."))
    if not legacy.removable:
        return
    if not registered:
        print(_t("      完成上面的注册后，可重新运行 engram setup 清理旧条目。",
                 "      After finishing the registration above, re-run engram setup to remove it."))
        return
    if not interactive:
        print(_t("      旧条目保留未动；交互运行 engram setup 可选择移除它（其它服务器条目不受影响）。",
                 "      The old entry was left in place; run engram setup interactively to remove it "
                 "(other servers in that file are kept)."))
        return
    names = ", ".join(legacy.removable)
    answer = _prompt(_t(
        f"  从 {_claude_code_mcp.LEGACY_LABEL} 移除旧的 Engram 条目（{names}）？其它条目保留。 "
        "1=移除（推荐）  2=保留",
        f"  Remove the old Engram entry ({names}) from {_claude_code_mcp.LEGACY_LABEL}? "
        "Other entries stay. 1=Remove (recommended)  2=Keep",
    ), "1")
    if answer.strip() == "2":
        print(_t("      已保留旧条目。", "      Kept the old entry."))
        return

    def write(path: Path, text: str) -> None:
        _write_config_text_with_backup(
            path, text, backup_root=data_dir, authorized_external_write=True,
        )

    try:
        removed = _claude_code_mcp.remove_legacy_entries(write_text=write)
    except Exception as exc:
        print(_t(f"  ❌ 移除旧条目失败（{type(exc).__name__}）",
                 f"  ❌ Could not remove the old entry ({type(exc).__name__})"))
        return
    if removed:
        print(_t(f"  ✅ 已移除旧条目：{', '.join(removed)}（写前已备份）",
                 f"  ✅ Removed the old entry: {', '.join(removed)} (backed up first)"))


def _apply_external_configs(
    tools: list[dict],
    python_path: str,
    mcp_server_path: str,
    selected_data_dir: str,
    extra_env: dict[str, str] | None = None,
    engram_tools: str | None = "all",
    *,
    interactive: bool = False,
) -> tuple[list[str], list[str], list[str]]:
    """Write MCP config + inject instruction snippets/hooks for each detected
    tool. Returns ``(success_names, failed_names, manual_names)``.

    Claude Code is registered through the claude command instead of a file
    write; when that command is missing (or a different entry is kept in a
    non-interactive run) it lands in ``manual_names`` with the command printed.
    ``interactive`` allows the questions about replacing a different Claude
    Code entry and removing the old ~/.claude/.mcp.json entry.

    The caller owns the user-consent decision (interactive confirm or the
    ``--apply-external-config`` flag); this function assumes the write is
    authorized and always passes ``authorized_external_write=True``. Every
    write goes through the backup-protected ``_write_*`` helpers.
    """
    success: list[str] = []
    failed: list[str] = []
    manual: list[str] = []
    configured_tool_ids: list[str] = []
    claude_reg = None
    for tool in tools:
        if tool.get("register_via") == "claude_cli":
            continue  # registered after the file writes below
        try:
            _write_tool_mcp_config(
                tool,
                python_path,
                mcp_server_path,
                selected_data_dir,
                file_safety_root=selected_data_dir,
                authorized_external_write=True,
                extra_env=extra_env,
                engram_tools=engram_tools,
            )
            success.append(tool["name"])
            configured_tool_ids.append(tool["id"])
        except _ManualTomlStep:
            manual.append(tool['name'])
        except Exception as exc:
            failed.append(f"{tool['name']} ({exc})")
    for name in success:
        print(_t(f"  ✅ {name} 已配置", f"  ✅ {name} configured"))
    for name in failed:
        print(_t(f"  ❌ {name} 配置失败", f"  ❌ {name} failed"))

    for tool in tools:
        if tool.get("register_via") != "claude_cli":
            continue
        try:
            claude_reg = _register_claude_code(
                python_path,
                mcp_server_path,
                selected_data_dir,
                extra_env=extra_env,
                engram_tools=engram_tools,
                interactive=interactive,
            )
        except Exception as exc:
            print(_t(f"  ❌ {tool['name']} 配置失败", f"  ❌ {tool['name']} failed"))
            failed.append(f"{tool['name']} ({type(exc).__name__})")
            continue
        if claude_reg.registered:
            success.append(tool["name"])
        elif claude_reg.status in ("manual", "conflict"):
            manual.append(tool["name"])
        else:
            failed.append(f"{tool['name']} (claude mcp add: {claude_reg.detail or 'error'})")
        if claude_reg.status != "failed":
            # The snippet and hooks belong to Claude Code either way; with a
            # manual step pending they take effect once it is done.
            configured_tool_ids.append(tool["id"])
        _offer_claude_legacy_cleanup(
            selected_data_dir, registered=claude_reg.registered, interactive=interactive,
        )

    # Inject instruction snippets into each tool's native instruction file
    # so AI proactively calls Engram (not relying solely on MCP instructions)
    injected = []
    kept_custom = []
    for tool_id in configured_tool_ids:
        result = _inject_instruction_snippet(
            tool_id,
            _lang,
            file_safety_root=selected_data_dir,
            authorized_external_write=True,
        )
        if result:
            injected.append(result)
        elif tool_id in _INSTRUCTION_SNIPPETS:
            target = _INSTRUCTION_SNIPPETS[tool_id]["path_fn"](Path.home())
            try:
                text = target.read_text(encoding="utf-8") if target.is_file() else ""
            except OSError:
                text = ""
            if _instruction_snippet_state(tool_id, text) == "custom":
                kept_custom.append(str(target))
    if kept_custom:
        print()
        print(_t("  📝 保留了你自己改过的 Engram 指令段（未覆盖）：",
                 "  📝 Kept your own Engram instruction block (not overwritten):"))
        for path in kept_custom:
            print(f"    {path}")
        print(_t("    Engram 的默认指令段可能有更新（例如关于记什么的规则）；需要的话请手动合并。",
                 "    Engram's default block may be newer (for example the rules on what to keep); "
                 "merge it by hand if you want it."))
    if injected:
        print()
        print(_t("  📝 已注入 AI 指令（确保 AI 主动调用 Engram）：",
                 "  📝 Injected AI instructions (ensures AI calls Engram proactively):"))
        for path in injected:
            print(f"    {path}")

    # Register Claude Code Stop hook for session auto-save
    if "claude_code" in configured_tool_ids:
        hook_result = _inject_claude_code_hook(
            python_path,
            file_safety_root=selected_data_dir,
            authorized_external_write=True,
        )
        if hook_result:
            print(_t(f"  🔗 已注册 Claude Code 会话结束 Hook：{hook_result}",
                     f"  🔗 Registered Claude Code Stop hook: {hook_result}"))
        # v3.30 mechanism (4): PreCompact hook with MIN_TURNS=5 — fires
        # before Claude Code auto-compacts the transcript, so long
        # sessions don't lose pre-compact state.
        pre_result = _inject_claude_code_precompact_hook(
            python_path,
            file_safety_root=selected_data_dir,
            authorized_external_write=True,
        )
        if pre_result:
            print(_t(f"  🔗 已注册 PreCompact 兜底 Hook（v3.30）",
                     f"  🔗 Registered PreCompact safety-net hook (v3.30)"))
        # v3.30 mechanism (6): SessionStart auto-inject resume brief.
        ss_result = _inject_claude_code_sessionstart_hook(
            python_path,
            file_safety_root=selected_data_dir,
            authorized_external_write=True,
        )
        if ss_result:
            print(_t(f"  🔗 已注册 SessionStart 接续简报 Hook（v3.30）",
                     f"  🔗 Registered SessionStart resume-brief hook (v3.30)"))
        # v3.30 R4: PostCompact hook — absorb compact summary into daily log.
        pc_result = _inject_claude_code_postcompact_hook(
            python_path,
            file_safety_root=selected_data_dir,
            authorized_external_write=True,
        )
        if pc_result:
            print(_t(f"  🔗 已注册 PostCompact 摘要吸收 Hook（v3.30）",
                     f"  🔗 Registered PostCompact summary-absorb hook (v3.30)"))
        # Per-prompt titles of related approved memories (read-only).
        up_result = _inject_claude_code_userpromptsubmit_hook(
            python_path,
            file_safety_root=selected_data_dir,
            authorized_external_write=True,
        )
        if up_result:
            print(_t("  🔗 已注册 UserPromptSubmit 相关记忆标题 Hook",
                     "  🔗 Registered UserPromptSubmit related-memory-titles hook"))
        # Optional status line: offered only where Claude Code has none; a
        # status line of the owner's is never replaced. Asked only once
        # Claude Code has Engram registered, like the other questions here.
        from . import statusline_setup

        statusline_setup.offer_during_setup(
            python_path, selected_data_dir,
            interactive=interactive and (claude_reg is None or claude_reg.registered),
        )

    # Codex and Cursor: the resume brief at session start (and, in Codex, the
    # titles of related approved memories on each prompt) through their own
    # hooks files.
    for client in ("codex", "cursor"):
        if client in configured_tool_ids:
            _register_client_hooks(client, python_path, selected_data_dir)

    return success, failed, manual


def _register_client_hooks(client: str, python_path: str, data_dir: str) -> None:
    """Register Engram's Codex or Cursor hooks and say what happened.

    A hooks file Engram cannot read is left exactly as it is; so is Codex's
    when its ``config.toml`` declares hooks itself (the commands to add are
    printed instead).
    """
    from . import client_hooks

    name = client_hooks.CLIENT_NAMES[client]
    try:
        result = client_hooks.register(
            client, python_path, data_dir=data_dir, file_safety_root=data_dir,
            authorized_external_write=True,
        )
    except Exception as exc:
        _safe_print(_t(f"  ⚠️  {name} 的记忆注入 Hook 未注册（{type(exc).__name__}）",
                       f"  ⚠️  {name} memory hooks not registered ({type(exc).__name__})"))
        return
    if result.status == "written":
        _safe_print(_t(f"  🔗 已注册 {name} 记忆注入 Hook：{result.path}",
                       f"  🔗 Registered {name} memory hooks: {result.path}"))
        if client == client_hooks.CODEX:
            _safe_print(_t("     Codex 只运行信任过的 hook：在 Codex 里打开 /hooks，信任 Engram 的条目后生效。",
                           "     Codex runs a new or changed hook only after you trust it: "
                           "open /hooks in Codex and trust the Engram entries."))
    elif result.status == "unusable":
        _safe_print(_t(
            f"  ⚠️  未改动 {result.path}（{result.reason}）。改好这个文件后运行 'engram doctor --fix'。",
            f"  ⚠️  Left {result.path} unchanged ({result.reason}). "
            "Correct the file, then run 'engram doctor --fix'."))
    elif result.status == "inline":
        _safe_print(_t(
            f"  ⚠️  {result.path.parent / 'config.toml'} 自己声明了 hook，Engram 没有在旁边新建 hooks.json。"
            "需要的话请手动加入：",
            f"  ⚠️  {result.path.parent / 'config.toml'} declares hooks itself, so Engram did not add "
            "hooks.json next to it. To add Engram's by hand:"))
        for event, command in client_hooks.manual_commands(client, python_path, data_dir=data_dir):
            _safe_print(f"     {event}: {command}")
    for event, count in result.duplicates.items():
        # Codex trusts a hook by its place in the file: Engram reports, the owner removes
        _safe_print(_t(
            f"  ⚠️  {result.path} 里 Engram 的 {event} hook 注册了 {count} 次。Engram 不删除"
            "（删掉一条会让后面的 hook 需要在 Codex 里重新信任），请自己删掉多余的 Engram 条目。",
            f"  ⚠️  Engram's {event} hook is registered {count} times in {result.path}. Engram does "
            "not remove any (Codex would then skip the hooks after it until you trust them again); "
            "remove the extra Engram entries yourself."))


def run_setup(advanced: bool = False, apply_external_config: bool = False) -> None:
    """交互式安装向导主流程。

    Streamlined flow: auto-detect tools and initialize Engram. When AI clients
    are detected, setup lists the exact config files it will touch and asks for
    a one-keystroke confirm before writing (every write is backup-protected).
    Choosing "No" keeps all external config files unchanged. Passing
    ``apply_external_config=True`` (CLI flag ``--apply-external-config``) skips
    the prompt and writes directly — useful for non-interactive/CI runs.

    Args:
        advanced: If True, show full interactive privacy preferences.
        apply_external_config: If True, skip the consent prompt and mutate
            detected AI client configs directly (still backup-protected). If
            False, ask the user first; on "No" nothing external is changed.
    """
    global _lang
    _configure_utf8_stdio()

    # 语言选择（最先，决定后续所有文案）
    print("\n  Language / 语言选择:")
    print("    1. 中文")
    print("    2. English")
    lang_answer = _prompt("  Choose / 请选择", "1").strip()
    _lang = "en" if lang_answer == "2" else "zh"
    _set_lang(_lang)
    print()

    print("========================================")
    print(_t("  Piia Engram 安装向导", "  Piia Engram Setup Wizard"))
    print("========================================\n")

    # Step 1 — 自动检测环境
    print(_t("Step 1/3 — 检测环境", "Step 1/3 — Detecting environment"))
    python_path = _find_python()
    if not python_path:
        print(_t("❌ 未找到可用的 Python 3.10+。", "❌ Python 3.10+ not found."))
        print(_t("   请安装 Python 后重新运行：https://python.org/downloads/",
                 "   Please install Python and re-run: https://python.org/downloads/"))
        sys.exit(1)
    print(f"  ✅ Python: {python_path}")

    mcp_server_path = _find_mcp_server()
    if not mcp_server_path:
        print(_t("❌ 未找到 mcp_server.py，请确认已正确安装（pip install piia-engram）。",
                 "❌ mcp_server.py not found. Please ensure piia-engram is installed."))
        sys.exit(1)

    # 数据目录 — 优先读 ENGRAM_DIR 环境变量
    default_data_dir = _default_data_dir()
    selected_data_dir = _choose_data_dir(default_data_dir)
    # Keep setup-time Engram() calls aligned with the folder the user selected.
    os.environ["ENGRAM_DIR"] = selected_data_dir
    print(_t(f"  ✅ 数据目录: {selected_data_dir}",
             f"  ✅ Data dir: {selected_data_dir}"))

    # 可选 — 增强检索（一键开 hybrid；选择需在写客户端配置前定下来）
    print()
    hybrid_enabled = _run_hybrid_search_offer(python_path)
    extra_env = {"ENGRAM_SEARCH": "hybrid"} if hybrid_enabled else None
    print()

    # 工具检测 — 默认交互确认后写入；--apply-external-config 跳过确认直写。
    tools = _detect_tools()
    success: list[str] = []
    failed: list[str] = []
    manual: list[str] = []
    external_config_written = False
    if not tools:
        print(_t("  ⚠️  未检测到 AI 工具（Claude Code / Cursor / Claude Desktop）",
                 "  ⚠️  No AI tools detected (Claude Code / Cursor / Claude Desktop)"))
        print(_t("  安装后重新运行 'engram setup' 即可。\n",
                 "  Re-run 'engram setup' after installing.\n"))
    else:
        detected_names = ", ".join(tool["name"] for tool in tools)
        should_write = apply_external_config
        if not apply_external_config:
            # 默认路径：列出工具与将写入的文件，征得同意后写入（写前自动备份）。
            print(_t(
                f"  🔎 已检测到 AI 工具：{detected_names}",
                f"  🔎 Detected AI tools: {detected_names}",
            ))
            print(_t(
                "  即将把 Engram 写入以下客户端的 MCP 配置（写入前自动备份）：",
                "  Engram will be added to these clients' MCP config (auto-backed-up first):",
            ))
            for tool in tools:
                if tool.get("register_via") == "claude_cli":
                    print(_t(
                        f"      - Claude Code：通过 claude mcp add --scope user engram 注册（{_claude_code_target_line()}）",
                        f"      - Claude Code: registered with claude mcp add --scope user engram "
                        f"({_claude_code_target_line()})",
                    ))
                    continue
                print(f"      - {tool['config_path']}")
            ans = _prompt(_t(
                "  自动写入以上配置？ 1=是，自动配置（推荐）  2=否，仅只读检查",
                "  Write these configs now? 1=Yes, auto-configure (recommended)  2=No, read-only",
            ), "1")
            should_write = ans.strip() != "2"
        if should_write:
            engram_tools = _choose_setup_capability_mode(
                tools,
                interactive=not apply_external_config,
            )
            if _snippet_strict(selected_data_dir):
                from_env = os.environ.get("ENGRAM_APPROVAL", "").strip().lower() == "strict"
                source = "ENGRAM_APPROVAL=strict" if from_env else "approval_mode.json"
                print(_t(
                    f"  🔒 严格模式（来自 {source}）：客户端配置写入 ENGRAM_APPROVAL=strict，"
                    "指令段使用\"只读 + 提案\"写法",
                    f"  🔒 Strict mode (from {source}): client configs get ENGRAM_APPROVAL=strict "
                    "and the read + propose instructions",
                ))
            success, failed, manual = _apply_external_configs(
                tools, python_path, mcp_server_path, selected_data_dir,
                extra_env=extra_env,
                engram_tools=engram_tools,
                interactive=not apply_external_config,
            )
            external_config_written = True
            if manual:
                print(_t(
                    f"  ℹ️  需手动完成：{', '.join(manual)}（命令见上）",
                    f"  ℹ️  Manual step needed: {', '.join(manual)} (command above)",
                ))
            if failed:
                print(_t(
                    "  ℹ️  部分客户端写入失败，可稍后重试或手动添加 MCP 配置。",
                    "  ℹ️  Some clients failed; retry later or add the MCP config manually.",
                ))
        else:
            print(_t(
                "  ℹ️  已跳过写入，未更改任何外部配置文件。",
                "  ℹ️  Skipped — no external config files were changed.",
            ))
            print(_t(
                "      之后想自动配置可运行：engram setup --apply-external-config",
                "      To auto-configure later, run: engram setup --apply-external-config",
            ))
    print()

    # Step 2 — 录入身份信息
    _run_seed_knowledge_onboarding(
        selected_data_dir,
        external_config_applied=external_config_written,
    )

    # Step 3 — 隐私偏好
    # The import offer was made in Step 2 (seed knowledge); not asked twice.
    if advanced:
        _run_privacy_preferences(selected_data_dir, offer_import=False)
    else:
        _run_privacy_defaults(selected_data_dir, offer_import=False)

    # 增强检索收尾：等种子知识录入后再建索引，索引才包含初始知识
    if hybrid_enabled:
        _run_hybrid_reindex()
        if not external_config_written:
            print(_t(
                "  ⚠️  本次未写入客户端配置 — 要让 AI 工具用上增强检索，请在各工具 MCP 配置的 env 里加 ENGRAM_SEARCH=hybrid，"
                "或运行 engram setup --apply-external-config",
                "  ⚠️  Client configs were not written — to use enhanced search in your AI tools, add ENGRAM_SEARCH=hybrid "
                "to each tool's MCP config env, or run: engram setup --apply-external-config",
            ))
        print()

    # 完成
    print(_t("  重启你的 AI 工具即可使用：",
             "  Setup next step:"))
    if external_config_written:
        _print_restart_hints()
    else:
        print("  External AI tool configs are unchanged.")
        print("  To connect tools automatically, run: engram setup --apply-external-config")
    print()
    print(_t("  ✓ 重启后，下一次会话，你的 AI 工具就会认识你。验证：engram doctor",
             "  ✓ After restart, your AI tool will remember you in the next session. Verify: engram doctor"))
    print()
    print(_t("  觉得有用？来聊聊你怎么用的：",
             "  Find Engram useful? Share how you use it:"))
    print("  https://github.com/Patdolitse/piia-engram/discussions\n")
    print(_t("  遇到问题？",
             "  Issues?"))
    print("  https://github.com/Patdolitse/piia-engram/issues\n")

    # Save setup report for activation funnel tracking (local only)
    _save_setup_report(
        selected_data_dir,
        tools,
        success,
        failed,
        external_config_mode="apply" if external_config_written else "read_only",
        manual=manual,
    )


def _save_setup_report(
    data_dir: str,
    detected_tools: list[dict],
    success: list[str],
    failed: list[str],
    external_config_mode: str = "apply",
    manual: list[str] | None = None,
) -> None:
    """Save a local setup report for activation funnel tracking.

    Appends to ~/.engram/setup_report.jsonl (one JSON line per setup run).
    No network calls — purely local for later analysis.
    """
    try:
        from datetime import datetime, timezone

        try:
            from importlib.metadata import version as _pkg_version
            ver = _pkg_version("piia-engram")
        except Exception:
            ver = "unknown"

        report = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "version": ver,
            "os": platform.system(),
            "python": platform.python_version(),
            "tools_detected": [t.get("name", t.get("id", "?")) for t in detected_tools],
            "tools_configured": success,
            "tools_failed": failed,
            "tools_manual": list(manual or []),
            "external_config_mode": external_config_mode,
            "language": _lang,
            "status": "success" if not failed and not manual else "partial",
        }

        report_path = Path(data_dir) / "setup_report.jsonl"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        with open(report_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(report, ensure_ascii=False) + "\n")
    except Exception:
        pass  # Non-critical — never fail setup over reporting


def auto_migrate() -> None:
    """升级后首次启动时检查旧配置，每个版本只运行一次。

    由 mcp_server.py 在 stdio 模式启动前调用。
    不向 stdout 输出任何内容（避免破坏 MCP 协议）。
    迁移日志写入 ~/.engram/migration.log。

    Config only and idempotent: it writes the ``.migrated_version`` marker, a
    ``migration.log`` notice when legacy client entries are found, and one
    ``config/auto_migrate`` audit line per version. It never reads or writes
    memory content and never changes files outside the store.
    """
    try:
        import os as _os
        from datetime import datetime, timezone

        # 确定数据目录和哨兵文件
        data_dir = Path(_os.environ.get("ENGRAM_DIR", "") or Path.home() / ".engram")
        sentinel = data_dir / ".migrated_version"

        # 读取当前版本
        try:
            from piia_engram import __version__ as _ver  # type: ignore[import]
        except Exception:
            return

        # 已迁移过则跳过
        if sentinel.is_file() and sentinel.read_text(encoding="utf-8").strip() == _ver:
            return

        # 扫描所有工具配置，清理旧版名称
        # Do not mutate external client files from MCP startup. External
        # config writes are explicit setup/doctor actions.
        log_lines: list[str] = []
        for _tool_id, cfg in _tool_configs().items():
            if cfg.get("register_via") == "claude_cli":
                # Claude Code: the shared detection; its user config is
                # parsed only to find Engram; nothing from it is logged.
                if _claude_code_mcp.detection_status() == "legacy_only":
                    log_lines.append(
                        f"  {_claude_code_mcp.LEGACY_LABEL}: holds an Engram entry, but "
                        f"{cfg['name']} does not read that file; external config left unchanged"
                    )
                continue
            fmt = cfg.get("format", "json")
            server_key = cfg.get("server_key", "mcpServers")
            for config_path in cfg["config_paths"]:
                if not config_path.is_file():
                    continue
                config = _read_mcp_config(config_path, fmt=fmt)
                servers = config.get(server_key, {})
                stale = [n for n in LEGACY_SERVER_NAMES if n in servers]
                if not stale:
                    continue
                log_lines.append(
                    f"  {config_path}: detected legacy server(s) {stale}; "
                    "external config left unchanged"
                )

        # 写哨兵（无论是否有迁移，都标记当前版本已处理过）
        data_dir.mkdir(parents=True, exist_ok=True)
        previous = sentinel.read_text(encoding="utf-8").strip() if sentinel.is_file() else ""
        sentinel.write_text(_ver, encoding="utf-8")

        # Audit the run: once per installed version, config only. This step
        # never reads or writes memory content (lessons, decisions, identity).
        from piia_engram.audit import AuditLogger, audit_enabled_by_env

        AuditLogger(data_dir / "audit.log", enabled=audit_enabled_by_env()).log(
            "write",
            "config/auto_migrate",
            detail=(
                f"from={previous or 'none'} to={_ver} "
                f"legacy_client_entries={len(log_lines)} memory_content=untouched"
            ),
            source_tool="mcp_startup",
        )

        # 写迁移日志（仅在有实际变更时）
        if log_lines:
            log_file = data_dir / "migration.log"
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(f"\n[{datetime.now().isoformat()}] engram v{_ver} migration:\n")
                for line in log_lines:
                    f.write(line + "\n")
                f.write(
                    "  Run 'engram setup --apply-external-config' or "
                    "'engram doctor --fix' to update external client configs.\n"
                )

        # Migration never changes a telemetry choice: the local log stays off
        # until `engram telemetry on`, and earlier opt-outs keep the daily ping
        # and the daily usage counts off.

    except Exception as exc:
        logger.warning("migration failed: %s", exc)



# ---------------------------------------------------------------------------
# Split command modules — re-exported so piia_engram.setup_wizard keeps its
# historical surface (tests and mcp_server import/patch these names here).
# ---------------------------------------------------------------------------
from .doctor import (  # noqa: E402,F401 — re-exports
    _detect_installed_tools,
    _file_sha256_12,
    _servers_from_config,
    _shared_instruction_candidates,
    _claude_hook_rows,
    _build_config_integrity_report,
    _print_config_integrity_report,
    _entry_args,
    _classify_engram_entry,
    _probe_mcp_entry,
    _validate_engram_entry,
    run_doctor,
    _run_functional_checks,
)
from .cli_commands import (  # noqa: E402,F401 — re-exports
    _format_session_size,
    _parse_sessions_limit,
    _SESSION_SCAN_LIMIT,
    _run_continuity_checks,
    _print_sessions_usage,
    run_sessions,
    _print_review_usage,
    _review_title,
    _review_quality_summary,
    _review_quality_score,
    _clean_review_inline,
    _truncate_review_text,
    _print_review_quality_detail,
    _review_items,
    _print_review_list,
    _print_review_item,
    _require_yes,
    _print_playbook_usage,
    _arg_value,
    run_playbook,
    run_review,
    run_confirm,
    run_anchors,
    run_pin,
    run_unpin,
    run_loops,
    run_onboard,
    run_onboard_accept,
    _run_telemetry_cli,
    _run_privacy_report,
    _build_feedback_report,
    run_feedback,
    _run_reindex,
    _run_repair_encoding,
    _run_recover_json,
    _run_backup_plan,
    _render_import_result_text,
    _run_import_backup,
    _run_retention,
    _run_export_agents_md,
    _run_recall,
    _run_dock_resume,
    _run_dock_quality,
    _run_dock_governance,
    _run_dock_review_queue,
    _run_dock_quality_action,
    _run_dock_search,
    _run_dock_export,
    _run_dock_portrait,
    _run_dock_archive,
    _run_dock_restore,
    _run_dock_archived,
    _run_dock_onboard_scan,
    _run_dock_onboard_commit,
    _run_dock_update,
    _run_dock_list,
    _run_dock_playbooks,
    _run_dock_set_lang,
    _run_dock_get_lang,
    _run_dock_status,
    _run_serve,
    _run_portrait,
    _run_weekly,
    _run_activity,
    _run_telemetry_validate,
    _run_release_check,
    _run_dashboard,
    _run_integrity,
    _run_lifecycle,
    _run_lifecycle_apply,
    _run_lifecycle_restore,
    _run_merge,
    _parse_merge_opts,
    _run_merge_apply,
    run_conflicts,
    _run_reconcile,
    _governance_root,
    run_grants,
    run_trust,
    run_revoke,
    run_audit,
    run_verify_ledger,
    _print_status_usage,
    run_status,
    _print_preview_usage,
    run_preview,
    _print_continuity_usage,
    run_continuity,
    _print_management_usage,
    _run_management_action_cli,
    run_management,
)


def _run_capabilities_cli(args: list[str]) -> int:
    """Print the content-free runtime capability manifest and handshake."""
    from piia_engram.runtime_capabilities import (
        check_runtime_compatibility,
        get_runtime_capabilities,
    )

    required_codes: list[str] = []
    required_contracts: dict[str, str] = {}
    index = 0
    while index < len(args):
        token = args[index]
        if token in {"--require", "--contract"}:
            if index + 1 >= len(args):
                print(f"usage error: {token} requires a value", file=sys.stderr)
                return 2
            value = args[index + 1].strip()
            if token == "--require":
                required_codes.extend(
                    item.strip() for item in value.split(",") if item.strip()
                )
            else:
                if "=" not in value:
                    print(
                        "usage error: --contract requires NAME=VERSION",
                        file=sys.stderr,
                    )
                    return 2
                name, expected = value.split("=", 1)
                required_contracts[name.strip()] = expected.strip()
            index += 2
            continue
        if token != "--json":
            print(f"usage error: unknown capabilities option: {token}", file=sys.stderr)
            return 2
        index += 1

    manifest = get_runtime_capabilities()
    compatibility = None
    if required_codes or required_contracts:
        compatibility = check_runtime_compatibility(
            required_codes=required_codes,
            required_contracts=required_contracts,
        )
        manifest["compatibility"] = compatibility

    if "--json" in args:
        print(json.dumps(manifest, ensure_ascii=False, sort_keys=True))
    else:
        print(f"Engram runtime {manifest['runtime_version']}")
        print(f"Capability fingerprint: {manifest['fingerprint']}")
        print("Capability codes:")
        for code in manifest["capability_codes"]:
            print(f"  - {code}")
        if compatibility is not None:
            print(
                "Compatibility: "
                + ("compatible" if compatibility["compatible"] else "incompatible")
            )
    return 0 if compatibility is None or compatibility["compatible"] else 1


# Read-only, preview and machine-facing commands: no startup notice/cache/ping.
# `doctor` prints its own richer version line, so the generic reminder would
# double-print. The Dock contract commands are read-only or dry-run-by-default
# JSON surfaces — the reminder would write .update_check.json into the store
# (`dock-quality-action` only writes after an explicit --yes, never on its
# default dry-run).
_QUIET_COMMANDS = (
    "doctor", "capabilities", "continuity", "dock-status", "dock-resume", "dock-quality",
    "dock-governance", "dock-review-queue", "dock-quality-action", "dock-search",
    "dock-portrait", "dock-archived", "dock-list", "dock-playbooks", "dock-get-lang",
    "dock-onboard-scan", "weekly", "activity",
    "migrate-project", "preview", "status", "sessions", "anchors", "management",
    "privacy", "backup-plan", "recall", "conflicts", "lineage", "integrity", "dashboard",
    "release-check", "telemetry-validate", "grants", "audit", "verify-ledger", "stats",
    "review", "confirm", "playbook", "onboard", "onboard-accept", "repair-encoding",
    "recover-json", "import", "retention", "lifecycle", "merge", "reconcile",
    "import-memories", "portrait", "export-agents-md",
)
# No usage ping for these either (the update reminder still runs): `telemetry`
# manages the ping itself; `watcher` is run by autostart / schedulers, which is
# not use.
_PING_SKIP_EXTRA = ("telemetry", "watcher")
# Help and version requests are not use either; every dock-* command is a
# machine-facing surface, including ones added after this list was written.
_PING_SKIP_ARGS = ("-h", "--help", "help", "--version", "-V", "version")


def _skips_usage_ping(command: str) -> bool:
    return (command in _QUIET_COMMANDS or command in _PING_SKIP_EXTRA
            or command in _PING_SKIP_ARGS or command.startswith("dock-"))


def _skips_startup_effects(args: list[str]) -> bool:
    return bool(args and (args[0] in _QUIET_COMMANDS or args[0].startswith('dock-')
                         or any(arg in _PING_SKIP_ARGS or arg == '--dry-run' for arg in args)))


def _start_usage_ping_cli() -> None:
    """Daily anonymous usage ping for CLI runs; waits at most 1.5 s at exit."""
    try:
        import atexit

        from piia_engram import usage_ping as _usage_ping

        thread = _usage_ping.maybe_send("cli")
        if thread is not None:
            def _join() -> None:
                try:
                    thread.join(1.5)
                except BaseException:
                    pass

            atexit.register(_join)
    except Exception:
        pass


def _show_usage_notice(stream) -> None:
    try:
        from piia_engram import usage_ping as _usage_ping

        _usage_ping.maybe_show_notice(stream)
    except Exception:
        pass


def _in_cli_origin(func):
    """Rows written while ``func`` runs are stamped ``provenance.origin = "cli"``."""
    import functools

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        from piia_engram.write_provenance import ORIGIN_CLI, origin_scope

        with origin_scope(ORIGIN_CLI):
            return func(*args, **kwargs)

    return wrapper


def _run_doctor_cli(args: list[str]) -> int:
    """engram doctor [--fix [--hook-args]] [--days N] [--json]; 2 on a usage error."""
    fix = "--fix" in args
    as_json = "--json" in args
    hook_args = HOOK_ARGS_FLAG in args
    days = None
    raw = None
    for index, arg in enumerate(args):
        if arg == "--days":
            raw = args[index + 1] if index + 1 < len(args) else ""
        elif arg.startswith("--days="):
            raw = arg[len("--days="):]
    if raw is not None:
        from piia_engram.connection_report import MAX_DAYS

        raw = raw.strip()
        days = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 6 else 0
        if not 1 <= days <= MAX_DAYS:
            print(f"engram doctor: --days needs a whole number from 1 to {MAX_DAYS}", file=sys.stderr)
            return 2
    if as_json and fix:
        print("engram doctor: --json only reports; run --fix separately", file=sys.stderr)
        return 2
    if hook_args and not fix:
        print(f"engram doctor: {HOOK_ARGS_FLAG} changes hooks; use it with --fix", file=sys.stderr)
        return 2
    if as_json:
        from piia_engram.doctor import run_doctor_json

        return run_doctor_json(days=days)
    if hook_args:
        refusal = hook_args_refusal()
        if refusal:
            print(f"engram doctor: {refusal}", file=sys.stderr)
            return 2
        if not _hook_shell_is_git_bash():
            print(f"engram doctor: {_hook_args_notice()}", file=sys.stderr)
        with forced_exec_hooks():
            return run_doctor(fix=fix, days=days)
    return run_doctor(fix=fix, days=days)


def _with_setup_hook_args(func):
    """``engram setup --hook-args``: take the flag out, write hooks as command + args.

    Both setup routes then see only the arguments they know. ``sys.argv`` is
    put back when the command returns.
    """
    import functools

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        argv = sys.argv[1:]
        if not (argv and argv[0] == "setup" and HOOK_ARGS_FLAG in argv):
            return func(*args, **kwargs)
        refusal = hook_args_refusal()
        if refusal:
            print(f"engram setup: {refusal}", file=sys.stderr)
            sys.exit(2)
        if not _hook_shell_is_git_bash():
            print(f"engram setup: {_hook_args_notice()}", file=sys.stderr)
        original = sys.argv
        sys.argv = [original[0]] + [arg for arg in argv if arg != HOOK_ARGS_FLAG]
        try:
            with forced_exec_hooks():
                return func(*args, **kwargs)
        finally:
            sys.argv = original

    return wrapper


@_with_setup_hook_args
@_in_cli_origin
def main() -> None:
    """CLI entry: setup / doctor / repair-encoding / telemetry / governance."""
    _configure_utf8_stdio()
    args = sys.argv[1:]
    if args and args[0] == "repair":
        from piia_engram.replay_row_repair import run_cli

        sys.exit(run_cli(args[1:]))
    # Scriptable setup must dispatch before notices, cache writes or pings.
    agent_options = {"--non-interactive", "--apply", "--clients", "--lang", "--json", "--help", "-h"}
    if args and args[0] == "setup" and any(
        arg.split("=", 1)[0] in agent_options for arg in args[1:]
    ):
        from piia_engram.agent_setup import run_agent_setup

        sys.exit(run_agent_setup(args[1:]))
    if args and args[0] == "hooks":
        from piia_engram.hooks.spool import run_cli

        sys.exit(run_cli(args[1:]))
    if args and args[0] == "statusline":
        # Claude Code runs this after every update: no notices, no pings.
        from piia_engram.statusline import main as statusline_main

        sys.exit(statusline_main(args[1:]))
    # Non-intrusive update reminder (stderr only, opt-out, 24h-cached, fail-silent).
    # Skipped for _QUIET_COMMANDS. Not reached by the MCP entry.
    quiet = _skips_startup_effects(args)
    if not quiet:
        try:
            from piia_engram.update_check import maybe_print_update_notice

            maybe_print_update_notice()
        except Exception:
            pass
    is_setup = not args or args[0] == "setup"
    # Daily usage ping: never for the commands _skips_usage_ping names; for setup
    # only after setup completes, honoring all existing opt-outs.
    if not is_setup and not quiet and not _skips_usage_ping(args[0]):
        _show_usage_notice(sys.stderr)
        _start_usage_ping_cli()
    if is_setup:
        run_setup(
            advanced="--advanced" in args,
            apply_external_config="--apply-external-config" in args,
        )
        _start_usage_ping_cli()
    elif args[0] == "doctor":
        sys.exit(_run_doctor_cli(args[1:]))
    elif args[0] == "capabilities":
        sys.exit(_run_capabilities_cli(args[1:]))
    elif args[0] == "sessions":
        sys.exit(run_sessions(args[1:]))
    elif args[0] == "review":
        sys.exit(run_review(args[1:]))
    elif args[0] == "confirm":
        sys.exit(run_confirm(args[1:]))
    elif args[0] == "anchors":
        sys.exit(run_anchors(args[1:]))
    elif args[0] == "pin":
        sys.exit(run_pin(args[1:]))
    elif args[0] == "unpin":
        sys.exit(run_unpin(args[1:]))
    elif args[0] == "loops":
        sys.exit(run_loops(args[1:]))
    elif args[0] == "onboard":
        sys.exit(run_onboard(args[1:]))
    elif args[0] == "onboard-accept":
        sys.exit(run_onboard_accept(args[1:]))
    elif args[0] == "playbook":
        sys.exit(run_playbook(args[1:]))
    elif args[0] == "status":
        sys.exit(run_status(args[1:]))
    elif args[0] == "preview":
        sys.exit(run_preview(args[1:]))
    elif args[0] == "continuity":
        sys.exit(run_continuity(args[1:]))
    elif args[0] == "management":
        sys.exit(run_management(args[1:]))
    elif args[0] == "stats":
        from piia_engram.stats import main as stats_main
        stats_main(args[1:])
    elif args[0] == "telemetry":
        _run_telemetry_cli(args[1:])
    elif args[0] == "privacy":
        _run_privacy_report()
    elif args[0] == "feedback":
        run_feedback(dry_run="--dry-run" in args)
    elif args[0] == "reindex":
        _run_reindex()
    elif args[0] == "repair-encoding":
        sys.exit(_run_repair_encoding(args[1:]))
    elif args[0] == "recover-json":
        sys.exit(_run_recover_json(args[1:]))
    elif args[0] == "backup-plan":
        sys.exit(_run_backup_plan(args[1:]))
    elif args[0] == "import":
        sys.exit(_run_import_backup(args[1:]))
    elif args[0] == "retention":
        sys.exit(_run_retention(args[1:]))
    elif args[0] == "export-agents-md":
        sys.exit(_run_export_agents_md(args[1:]))
    elif args[0] == "recall":
        sys.exit(_run_recall(args[1:]))
    elif args[0] == "dock-resume":
        sys.exit(_run_dock_resume(args[1:]))
    elif args[0] == "dock-quality":
        sys.exit(_run_dock_quality(args[1:]))
    elif args[0] == "dock-governance":
        sys.exit(_run_dock_governance(args[1:]))
    elif args[0] == "dock-review-queue":
        sys.exit(_run_dock_review_queue(args[1:]))
    elif args[0] == "dock-quality-action":
        sys.exit(_run_dock_quality_action(args[1:]))
    elif args[0] == "dock-search":
        sys.exit(_run_dock_search(args[1:]))
    elif args[0] == "dock-export":
        sys.exit(_run_dock_export(args[1:]))
    elif args[0] == "dock-portrait":
        sys.exit(_run_dock_portrait(args[1:]))
    elif args[0] == "dock-archive":
        sys.exit(_run_dock_archive(args[1:]))
    elif args[0] == "dock-restore":
        sys.exit(_run_dock_restore(args[1:]))
    elif args[0] == "dock-archived":
        sys.exit(_run_dock_archived(args[1:]))
    elif args[0] == "dock-onboard-scan":
        sys.exit(_run_dock_onboard_scan(args[1:]))
    elif args[0] == "dock-onboard-commit":
        sys.exit(_run_dock_onboard_commit(args[1:]))
    elif args[0] == "dock-update":
        sys.exit(_run_dock_update(args[1:]))
    elif args[0] == "dock-list":
        sys.exit(_run_dock_list(args[1:]))
    elif args[0] == "dock-playbooks":
        sys.exit(_run_dock_playbooks(args[1:]))
    elif args[0] == "dock-set-lang":
        sys.exit(_run_dock_set_lang(args[1:]))
    elif args[0] == "dock-get-lang":
        sys.exit(_run_dock_get_lang(args[1:]))
    elif args[0] == "dock-status":
        sys.exit(_run_dock_status(args[1:]))
    elif args[0] == "serve":
        sys.exit(_run_serve(args[1:]))
    elif args[0] == "portrait":
        sys.exit(_run_portrait(args[1:]))
    elif args[0] == "weekly":
        sys.exit(_run_weekly(args[1:]))
    elif args[0] == "activity":
        sys.exit(_run_activity(args[1:]))
    elif args[0] == "lifecycle":
        sys.exit(_run_lifecycle(args[1:]))
    elif args[0] == "merge":
        sys.exit(_run_merge(args[1:]))
    elif args[0] == "conflicts":
        sys.exit(run_conflicts(args[1:]))
    elif args[0] == "lineage":
        from piia_engram.cli_commands import run_lineage

        sys.exit(run_lineage(args[1:]))
    elif args[0] == "reconcile":
        sys.exit(_run_reconcile(args[1:]))
    elif args[0] == "import-memories":
        from piia_engram.memory_import import run_cli as _run_import_memories

        sys.exit(_run_import_memories(args[1:]))
    elif args[0] == "integrity":
        sys.exit(_run_integrity(args[1:]))
    elif args[0] == "dashboard":
        sys.exit(_run_dashboard(args[1:]))
    elif args[0] == "release-check":
        sys.exit(_run_release_check(args[1:]))
    elif args[0] == "telemetry-validate":
        sys.exit(_run_telemetry_validate(args[1:]))
    elif args[0] == "grants":
        sys.exit(run_grants(_governance_root()))
    elif args[0] == "trust":
        if len(args) < 3:
            print("usage: engram trust <agent_id> <trusted-local|read-only-external|private-self>")
            sys.exit(2)
        sys.exit(run_trust(_governance_root(), args[1], args[2]))
    elif args[0] == "revoke":
        if len(args) < 2:
            print("usage: engram revoke <agent_id>")
            sys.exit(2)
        sys.exit(run_revoke(_governance_root(), args[1]))
    elif args[0] == "audit":
        sys.exit(run_audit(_governance_root()))
    elif args[0] == "verify-ledger":
        sys.exit(run_verify_ledger(_governance_root()))
    elif args[0] == "migrate-project":
        import argparse
        from piia_engram.core import Engram
        parser = argparse.ArgumentParser(prog="engram migrate-project")
        parser.add_argument("project")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--yes", action="store_true")
        parser.add_argument("--prefer", choices=["nested", "top-level"], default="")
        options = parser.parse_args(args[1:])
        if options.apply and not options.yes:
            parser.error("--apply requires --yes after reviewing the preview")
        eng = Engram(read_only=not options.apply)
        from piia_engram.project_snapshots import migrate
        from piia_engram.storage import _project_id_aliases
        paths = [eng._projects_dir / f"{pid}.json" for pid in _project_id_aliases(options.project)]
        path = next((p for p in paths if p.is_file()), paths[0])
        result = migrate(eng.root, path, apply=options.apply, prefer=options.prefer)
        print(json.dumps(result, ensure_ascii=False))
        sys.exit(1 if result.get("error") else 0)
    elif args[0] == "watcher":
        from piia_engram.watcher.install import run_watcher_cli

        sys.exit(run_watcher_cli(args[1:]))
    else:
        print(
            "Engram CLI\n\n"
            "Usage:\n"
            "  engram setup            Interactive setup (read-only for external client configs)\n"
            "  engram setup --apply-external-config  Auto-configure AI clients with backups\n"
            "  engram setup --advanced Full interactive setup with privacy prompts\n"
            "  engram setup --non-interactive [--apply] [--json] [--clients IDS] [--lang zh|en]\n"
            "                          Plan mode writes nothing to the Engram store, home directory\n"
            "                          or client configs. Python itself may use the system\n"
            "                          temporary directory.\n"
            "  engram doctor           Check config health (all AI tools; no writes to the memory\n"
            "                          store; the version check may go online and write its cache)\n"
            "  engram doctor --fix     Auto-repair any issues found\n"
            "  engram doctor --fix --hook-args  Windows: write Claude Code hooks as command + args\n"
            "                          (needs Claude Code 2.1.139+; 'engram setup --hook-args' too)\n"
            "  engram doctor --days N  Look back N days (1-3650, default 14) for client calls\n"
            "  engram doctor --json    Connections + hook backlog, as JSON (read-only)\n"
            "  engram migrate-project <project> [--apply --yes] [--prefer nested|top-level]\n"
            "  engram hooks drain [--dry-run] [--json]  Process local hook queue into staging\n"
            "  engram capabilities     Content-free runtime capability fingerprint (--json/--require)\n"
            "  engram status           Show a redacted install + memory health summary\n"
            "  engram status --html    Write a local redacted status page\n"
            "  engram preview          Show what a simulated AI caller would receive (--as/--level/--html)\n"
            "  engram continuity       Prove cross-tool handoff readiness (metadata only)\n"
            "  engram management       Show a metadata-only review/playbook management view\n"
            "  engram sessions         List saved cross-tool agent sessions\n"
            "  engram sessions show <id>  Print one saved session\n"
            "  engram review           List staging knowledge awaiting review\n"
            "  engram review interactive  Decide pending proposals one at a time (a/r/s/k/v/q)\n"
            "  engram review show <id> Inspect one review item\n"
            "  engram review approve <id> --yes  Promote staging item\n"
            "  engram review archive <id> --yes  Archive review item\n"
            "  engram confirm <id> --by human|test|anchor  Owner-confirm freshness provenance\n"
            "  engram anchors check   Owner-run anchor revalidation for the current repo\n"
            "  engram pin <id>         Pin a trusted entry: kept and shown first (--list, --kind)\n"
            "  engram unpin <id>       Remove a pin\n"
            "  engram loops            List open handoff items; close <id> / reopen <id> (--yes)\n"
            "  engram onboard [--root PATH]  Scan repo anchors -> staging candidate repo-facts\n"
            "  engram onboard-accept --all [--yes]  Verify & accept repo-fact candidate(s) (single: <id>)\n"
            "  engram playbook install <builtin-name> [--yes]\n"
            "  engram feedback         Generate anonymous beta feedback report\n"
            "  engram feedback --dry-run  Preview payload without sending\n"
            "  engram reindex          Rebuild the hybrid search index from JSON\n"
            "  engram repair-encoding  Dry-run mojibake scan (use --apply to fix)\n"
            "  engram repair replay-rows [--dry-run | --apply]  Back up and quarantine pasted replay rows locally\n"
            "  engram recover-json <dataset>  Dry-run metadata scan for corrupt JSON backups\n"
            "  engram backup-plan      Metadata-only local backup plan (--json for raw)\n"
            "  engram import <backup.json>  Metadata-only import preview (--apply --yes to write)\n"
            "  engram import-memories  Import other AI tools' memories into the review queue\n"
            "                          (lists them first; --dry-run / --yes / --source)\n"
            "  engram retention plan   What the capacity rules would move next (read-only; restore <id>)\n"
            "  engram export-agents-md Export verified, non-sensitive knowledge as an AGENTS.md block\n"
            "  engram recall           Single-call owner recall digest (--project/--query/--json)\n"
            "  engram dock-status      Zero-write owner-console status for a desktop client (--json)\n"
            "  engram dock-resume      Zero-write resume brief for a desktop client (--project/--budget/--json)\n"
            "  engram dock-search      Zero-write keyword search for a desktop client (--query/--scope/--limit/--json)\n"
            "  engram dock-export      One-click full JSON backup for a desktop client (--output/--json)\n"
            "  engram dock-portrait    Zero-write user portrait for a desktop client (--json)\n"
            "  engram dock-archive     Owner-confirmed reversible archive by id (--id/--json)\n"
            "  engram dock-restore     Restore an archived entry by id (--id/--json)\n"
            "  engram dock-archived    Zero-write list of archived entries (--json)\n"
            "  engram dock-onboard-scan   Zero-write onboarding scan → candidate preview (--text/--text-file/--folder/--json)\n"
            "  engram dock-onboard-commit Write owner-confirmed onboarding candidates (--candidates-file/--json)\n"
            "  engram dock-update      Edit a lesson/decision's content by id (--id/--updates-file/--json)\n"
            "  engram dock-list        Zero-write list of all active lessons/decisions for a desktop client (--limit/--json)\n"
            "  engram dock-set-lang    Set the owner's language in profile.json (--lang zh|en/--json)\n"
            "  engram dock-get-lang    Zero-write read of the owner's language for a desktop client (--json)\n"
            "  engram statusline       Engram line for the Claude Code status line (--segment/--install/--remove)\n"
            "  engram portrait         Lean user portrait snapshot + growth since last (--list/--no-save/--json)\n"
            "  engram weekly           Past-7-days recap: counts, top domains, growth, 1 resurfaced memory (--json)\n"
            "  engram activity         What Engram delivered lately: briefs, prompt hints, reads by the AI (--days N/--json)\n"
            "  engram lifecycle        Metadata-only decay/archive proposal (never deletes)\n"
            "  engram conflicts        决策冲突 list/resolve / decision conflicts list/resolve\n"
            "  engram lineage unlink <new-id> <old-id>  撤销错误的决策取代关系 / undo a wrong decision\n"
            "                          replacement (preview; --commit --yes applies)\n"
            "  engram integrity        Read-only integrity scan + self-heal proposals\n"
            "  engram dashboard        Non-technical owner control view (--html/--json)\n"
            "  engram release-check    Read-only release readiness report (no publish)\n"
            "  engram telemetry-validate  Static payload/schema/migration consistency check\n"
            "  engram grants           List agent trust grants + revocations\n"
            "  engram trust <a> <lvl>  Grant an agent a trust level\n"
            "  engram revoke <agent>   Revoke an agent (future disclosure only)\n"
            "  engram audit            Show recent disclosure receipts + ledger check\n"
            "  engram verify-ledger    Verify the governance ledger hash chain\n"
            "  engram watcher install  Auto-capture sessions from hook-less AI tools (per-user autostart)\n"
            "  engram watcher status   Show watcher install + last-scan status\n"
            "  engram stats            Show project growth metrics\n"
            "  engram stats --log      Append stats snapshot to local log\n"
            "  engram stats --online   Fetch growth metrics even when DO_NOT_TRACK=1 / ENGRAM_TELEMETRY=0\n"
            "  engram telemetry        Manage anonymous usage statistics\n"
            "  engram privacy          Show what data Engram stores\n\n"
            "Export & identity (run these as MCP tools in your AI client):\n"
            "  get_identity_card       Owner-gated Markdown identity card export\n"
            "  export_knowledge_report Readable Markdown report of active knowledge\n"
            "  export_engram           Full local JSON backup (treat as sensitive)\n\n"
            "Tool tiers:\n"
            "  Default: 19 核心工具 / core MCP tools.\n"
            "  Set ENGRAM_TOOLS=all to unlock all 59 tools.\n"
        )
        sys.exit(0)


_command_main = main

@wraps(_command_main)
def main() -> None:
    try:
        _command_main()
    except Exception as exc:
        from piia_engram.transport_errors import transport_failure
        failure = transport_failure(exc)
        if failure:
            print(json.dumps(failure), file=sys.stderr)
            raise SystemExit(1)
        raise

if __name__ == "__main__":
    main()
