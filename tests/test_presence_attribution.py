"""Answers say when a memory from Engram shaped them.

* every default instruction snippet (4 clients, default and strict mode, zh / en)
  and both texts the MCP server serves ask for a short source note when a memory
  from Engram changed what the AI did, nothing when none was used, and no
  invented source;
* a default snippet installed by 4.31.0 or earlier is refreshed by setup and
  doctor --fix, and doctor calls it an older default;
* a block the Owner edited is left byte-for-byte alone.

Every test points HOME, USERPROFILE, APPDATA, LOCALAPPDATA and ENGRAM_DIR at
tmp_path; nothing here reads or writes a real home or store.
"""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from piia_engram import setup_wizard as W  # noqa: F401  (import order: avoids a cycle)
from piia_engram import doctor, mcp_server
from piia_engram.core import Engram
from piia_engram.setup_wizard import (
    _INSTRUCTION_MARKER,
    _INSTRUCTION_MARKER_END,
    _INSTRUCTION_SNIPPETS,
    _KNOWN_DEFAULT_SNIPPET_FINGERPRINTS,
    _KNOWN_STRICT_SNIPPET_FINGERPRINTS,
    _inject_instruction_snippet,
    _instruction_snippet_state,
    _instruction_snippet_text,
    _snippet_fingerprint,
    _snippet_inner,
)

_TOOLS = ("claude_code", "codex", "windsurf", "cursor")

_EXAMPLE_EN = "(per Engram: exports use `;`)"
_EXAMPLE_ZH = "（据 Engram：导出用 `;`）"

# Fingerprints of the snippets as shipped in 4.31.0 (marked block, Cursor .mdc).
_DEFAULTS_4310 = {
    "5cdebd39c95c60f85e2aa00252506a901c17a08783fe234d38b924727982803c",  # marked block zh
    "e35517a60ee524d5581ddf8c3f8b6d73e4df06c5e9cba641b88026873731a49e",  # marked block en
    "0c61d1e444858e7356c456e33acce8e484923c6ddee606c2babcb81b4c001357",  # cursor zh
    "46e7a11593fe4e0c6ca3d0e4f14cb7250a7202bc0a420dfcf8dc6adfdcb1cbcc",  # cursor en
}
_STRICT_4310 = {
    "35f7569c77af6322e3c1240d455c3ee09157c6371782e24fe3db18b1edda3fb5",  # marked block zh
    "1bddc6e45c2e89afa18cd4b5d84f397532c7ecce849de6414f159c9369971e06",  # marked block en
    "567344b29329781ce2ce493ef881e0cefb098a8d8120aeb346f0254356b7a82b",  # cursor zh
    "accc1b0e967e9e2a4aa2dfbb1b49fa6f0849ada789e0edab5b8685c4413da3b2",  # cursor en
}

# The default English marked block as shipped in 4.31.0.
_DEFAULT_EN_4310 = (
    f"\n{_INSTRUCTION_MARKER}\n"
    "## Engram Memory Layer\n\n"
    "Piia Engram (MCP memory layer) is installed on this machine.\n\n"
    "- **Read**: when resuming earlier work, call `get_resume_brief`; when past preferences, "
    "lessons or decisions matter, call `get_user_context` or `search_knowledge`; when the user "
    "asks about past conversations (\"what did I just ask\", \"where did we leave off\"), call "
    "`get_recent_context`. New tasks, explicit instructions and plain technical questions need "
    "none of these.\n"
    "- **Write**: only when something worth keeping comes up: a reusable lesson goes to "
    "`add_lesson`, a decision with its reasoning to `add_decision`. Otherwise write nothing.\n"
    "- **Save progress**: when the user asks, or when work pauses and will be resumed later, "
    "call `wrap_up_session`; it is not needed at the end of every session.\n"
    "- Keep only what stays useful later; skip today's progress, to-dos and temporary state\n"
    "- Relative dates (\"yesterday\", \"next week\"): write the actual date when you can tell when "
    "it was said; otherwise keep the words and add \"(date unknown)\"\n"
    "- If something contradicts an existing entry: find the old one with `search_knowledge`, "
    "then submit a revision with `supersedes=<old id>` instead of an unrelated new entry\n"
    f"{_INSTRUCTION_MARKER_END}\n"
)

# The strict English marked block as shipped in 4.31.0.
_STRICT_EN_4310 = (
    f"\n{_INSTRUCTION_MARKER}\n"
    "## Engram Memory Layer (strict mode: read + propose)\n\n"
    "Piia Engram is installed and runs in strict mode: anything an AI writes is only a "
    "proposal, and it takes effect after the Owner approves it with the local "
    "`engram review` command.\n\n"
    "- Session start: when resuming earlier work, call `get_resume_brief`; for past "
    "preferences or cross-session continuity, call `get_user_context` or `search_knowledge`. "
    "New tasks, explicit instructions and plain technical questions need neither.\n"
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
    f"{_INSTRUCTION_MARKER_END}\n"
)

# The 4.31.0 default block with one line added by the Owner.
_OWNER_EDITED_4310 = _DEFAULT_EN_4310.replace(
    f"{_INSTRUCTION_MARKER_END}\n", f"- My own rule: answer in British English\n{_INSTRUCTION_MARKER_END}\n"
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(h))
    monkeypatch.setenv("APPDATA", str(h / "AppData" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(h / "AppData" / "Local"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(h / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(h / ".codex"))
    monkeypatch.setenv("ENGRAM_DIR", str(tmp_path / "store"))
    monkeypatch.setenv("ENGRAM_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("ENGRAM_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("ENGRAM_NO_AUTO_BACKUP", "1")
    for var in ("ENGRAM_APPROVAL", "ENGRAM_RECONCILE", "ENGRAM_GOVERNANCE", "ENGRAM_CLIENT_TYPE"):
        monkeypatch.delenv(var, raising=False)
    return h


def _point(monkeypatch, tool_id: str, path: Path) -> Path:
    monkeypatch.setitem(_INSTRUCTION_SNIPPETS[tool_id], "path_fn", lambda _home: path)
    return path


def _latch_strict(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "approval_mode.json").write_text(
        '{"strict_first_seen_at": "2026-09-26T00:00:00Z"}', encoding="utf-8")


def _fp(tool_id: str, lang: str, strict: bool) -> str:
    return _snippet_fingerprint(_snippet_inner(tool_id, _instruction_snippet_text(tool_id, lang, strict=strict)))


def _source_line(text: str, example: str) -> str:
    lines = [line for line in text.splitlines() if example in line]
    assert len(lines) == 1, lines
    return lines[0]


# ---------------------------------------------------------------------------
# 1. wording
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool_id", _TOOLS)
@pytest.mark.parametrize("strict", [False, True], ids=["default", "strict"])
def test_english_snippet_asks_for_a_source_note(tool_id, strict):
    line = _source_line(_instruction_snippet_text(tool_id, "en", strict=strict), _EXAMPLE_EN)
    assert line.startswith("- ")
    assert "memory from Engram changes what you do" in line
    assert "half a sentence" in line
    assert "Say nothing when you used none" in line
    assert "never invent a source" in line


@pytest.mark.parametrize("tool_id", _TOOLS)
@pytest.mark.parametrize("strict", [False, True], ids=["default", "strict"])
def test_chinese_snippet_asks_for_a_source_note(tool_id, strict):
    line = _source_line(_instruction_snippet_text(tool_id, "zh", strict=strict), _EXAMPLE_ZH)
    assert line.startswith("- ")
    assert "从 Engram 取到的记忆改变了你的做法" in line
    assert "半句话" in line
    assert "没有用到就不提" in line
    assert "不要编造出处" in line


@pytest.mark.parametrize("tool_id", _TOOLS)
@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("strict", [False, True], ids=["default", "strict"])
def test_source_note_survives_snippet_formatting(tool_id, lang, strict):
    # The default snippets go through str.format: no stray braces, markers intact.
    text = _instruction_snippet_text(tool_id, lang, strict=strict)
    assert "{" not in text and "}" not in text
    assert "Engram:" in text or "Engram：" in text
    if tool_id != "cursor":
        assert text.count(_INSTRUCTION_MARKER) == 1 and text.count(_INSTRUCTION_MARKER_END) == 1


@pytest.mark.parametrize("name", ["_DEFAULT_SERVER_INSTRUCTIONS", "_STRICT_SERVER_INSTRUCTIONS"])
def test_served_instructions_ask_for_a_source_note(name):
    text = getattr(mcp_server, name)
    flat = " ".join(text.split())
    assert _EXAMPLE_EN in flat
    assert "memory from Engram changes what you do" in flat
    assert "half a sentence" in flat
    assert "Say nothing when you used none" in flat
    assert "never invent a source" in flat


def test_server_instructions_function_serves_the_source_note(home, monkeypatch):
    monkeypatch.setattr(mcp_server, "_engram", None)
    assert _EXAMPLE_EN in " ".join(mcp_server.server_instructions().split())
    monkeypatch.setenv("ENGRAM_APPROVAL", "strict")
    strict = mcp_server.server_instructions()
    assert strict == mcp_server._STRICT_SERVER_INSTRUCTIONS
    assert _EXAMPLE_EN in " ".join(strict.split())


# ---------------------------------------------------------------------------
# 2. refresh of installed snippets
# ---------------------------------------------------------------------------


def test_marker_version_is_unchanged():
    assert _INSTRUCTION_MARKER == "<!-- piia-engram:auto-injected v=2 -->"


def test_4310_defaults_are_known_older_defaults():
    assert _DEFAULTS_4310 | _STRICT_4310 <= _KNOWN_DEFAULT_SNIPPET_FINGERPRINTS
    assert _STRICT_4310 <= _KNOWN_STRICT_SNIPPET_FINGERPRINTS
    assert not (_DEFAULTS_4310 & _KNOWN_STRICT_SNIPPET_FINGERPRINTS)
    assert _snippet_fingerprint(_snippet_inner("codex", _DEFAULT_EN_4310)) in _DEFAULTS_4310
    assert _snippet_fingerprint(_snippet_inner("codex", _STRICT_EN_4310)) in _STRICT_4310
    for tool_id in _TOOLS:
        for lang in ("zh", "en"):
            for strict in (False, True):
                assert _fp(tool_id, lang, strict) not in _KNOWN_DEFAULT_SNIPPET_FINGERPRINTS


@pytest.mark.parametrize("tool_id", ["claude_code", "codex", "windsurf"])
def test_setup_refreshes_a_4310_default_block(home, monkeypatch, tool_id):
    target = _point(monkeypatch, tool_id, home / "rules.md")
    target.write_text("# my rules\n" + _DEFAULT_EN_4310, encoding="utf-8")
    assert _instruction_snippet_state(tool_id, target.read_text(encoding="utf-8")) == "stale_default"

    assert _inject_instruction_snippet(tool_id, lang="en") is not None

    text = target.read_text(encoding="utf-8")
    assert text.startswith("# my rules\n") and text.count(_INSTRUCTION_MARKER) == 1
    assert _EXAMPLE_EN in text
    assert _instruction_snippet_state(tool_id, text) == "current"


@pytest.mark.parametrize("strict", [False, True], ids=["default", "strict"])
def test_setup_refreshes_a_4310_cursor_rule(home, tmp_path, monkeypatch, strict):
    if strict:
        _latch_strict(tmp_path / "store")
    target = _point(monkeypatch, "cursor", home / "engram.mdc")
    # The 4.31.0 rule file is today's text without the source-note line.
    current = _instruction_snippet_text("cursor", "en", strict=strict)
    old = "\n".join(line for line in current.split("\n") if _EXAMPLE_EN not in line)
    assert old != current
    assert _snippet_fingerprint(old) in (_STRICT_4310 if strict else _DEFAULTS_4310)
    target.write_text(old, encoding="utf-8")
    assert _instruction_snippet_state("cursor", old, strict=strict) == "stale_default"

    assert _inject_instruction_snippet("cursor", lang="en") is not None

    text = target.read_text(encoding="utf-8")
    assert _EXAMPLE_EN in text
    assert _instruction_snippet_state("cursor", text, strict=strict) == "current"


def test_setup_refreshes_a_4310_strict_block(home, tmp_path, monkeypatch):
    _latch_strict(tmp_path / "store")
    target = _point(monkeypatch, "claude_code", home / "CLAUDE.md")
    target.write_text("# my rules\n" + _STRICT_EN_4310, encoding="utf-8")
    assert _instruction_snippet_state(
        "claude_code", target.read_text(encoding="utf-8"), strict=True) == "stale_default"

    assert _inject_instruction_snippet("claude_code", lang="en") is not None

    text = target.read_text(encoding="utf-8")
    assert text.startswith("# my rules\n") and text.count(_INSTRUCTION_MARKER) == 1
    assert "strict mode" in text and _EXAMPLE_EN in text
    assert _instruction_snippet_state("claude_code", text, strict=True) == "current"


def test_setup_refreshes_a_pre_431_default_block(home, monkeypatch):
    # 4.30.0 wording: still recognised as a default Engram shipped.
    old = (
        f"\n{_INSTRUCTION_MARKER}\n"
        "## Engram Memory Layer\n\n"
        "Piia Engram (MCP memory layer) is installed.\n\n"
        "- Session start: call `get_resume_brief` to resume the previous session (cross-tool continuity)\n"
        "- First time / new project: call `get_user_context` to learn user identity and preferences\n"
        "- Lessons learned: call `add_lesson`\n"
        "- Decisions made: call `add_decision`\n"
        "- Task end: call `wrap_up_session` to save context\n"
        "- User asks about past conversations (\"what did I just ask\", \"where did we leave off\"): "
        "call `get_recent_context`\n"
        "- Keep only what stays useful later; skip today's progress, to-dos and temporary state\n"
        "- Relative dates (\"yesterday\", \"next week\"): write the actual date when you can tell when "
        "it was said; otherwise keep the words and add \"(date unknown)\"\n"
        "- If something contradicts an existing entry: find the old one with `search_knowledge`, "
        "then submit a revision with `supersedes=<old id>` instead of an unrelated new entry\n"
        f"{_INSTRUCTION_MARKER_END}\n"
    )
    target = _point(monkeypatch, "codex", home / "AGENTS.md")
    target.write_text(old, encoding="utf-8")
    assert _instruction_snippet_state("codex", old) == "stale_default"

    assert _inject_instruction_snippet("codex", lang="en") is not None

    text = target.read_text(encoding="utf-8")
    assert "Task end: call" not in text and _EXAMPLE_EN in text
    assert _instruction_snippet_state("codex", text) == "current"


@pytest.mark.parametrize("tool_id", ["claude_code", "codex", "windsurf"])
def test_setup_leaves_an_edited_4310_block_alone(home, monkeypatch, tool_id):
    target = _point(monkeypatch, tool_id, home / "rules.md")
    target.write_text("# my rules\n" + _OWNER_EDITED_4310, encoding="utf-8")
    before = target.read_bytes()
    assert _instruction_snippet_state(tool_id, target.read_text(encoding="utf-8")) == "custom"

    assert _inject_instruction_snippet(tool_id, lang="en") is None

    assert target.read_bytes() == before


def test_setup_leaves_an_edited_cursor_rule_alone(home, monkeypatch):
    target = _point(monkeypatch, "cursor", home / "engram.mdc")
    current = _instruction_snippet_text("cursor", "en")
    old = "\n".join(line for line in current.split("\n") if _EXAMPLE_EN not in line)
    target.write_text(old + "- My own rule\n", encoding="utf-8")
    before = target.read_bytes()

    assert _inject_instruction_snippet("cursor", lang="en") is None

    assert target.read_bytes() == before


def test_doctor_reports_and_fixes_a_4310_default_and_leaves_an_owner_block(home, tmp_path):
    Engram(root=tmp_path / "store")
    codex = home / ".codex" / "AGENTS.md"
    codex.parent.mkdir(parents=True)
    codex.write_text("# codex rules\n" + _DEFAULT_EN_4310, encoding="utf-8")
    claude = home / ".claude" / "CLAUDE.md"
    claude.parent.mkdir(parents=True)
    claude.write_text("# rules\n" + _OWNER_EDITED_4310, encoding="utf-8")
    owner_before = claude.read_bytes()
    codex_before = codex.read_bytes()

    buf = io.StringIO()
    with redirect_stdout(buf):
        doctor._run_functional_checks(fix=False)
    assert "[stale] codex: an older default snippet" in buf.getvalue()
    assert codex.read_bytes() == codex_before  # reporting writes nothing

    buf = io.StringIO()
    with redirect_stdout(buf):
        doctor._run_functional_checks(fix=True)
    out = buf.getvalue()

    text = codex.read_text(encoding="utf-8")
    assert "[refreshed] codex" in out
    assert text.startswith("# codex rules\n") and text.count(_INSTRUCTION_MARKER) == 1
    assert _EXAMPLE_EN in text or _EXAMPLE_ZH in text  # doctor picks the language from the locale
    assert _instruction_snippet_state("codex", text) == "current"
    assert claude.read_bytes() == owner_before
    assert "your own Engram block" in out

    buf = io.StringIO()
    with redirect_stdout(buf):
        doctor._run_functional_checks(fix=False)
    assert "[ok] codex: snippet up to date" in buf.getvalue()


def test_doctor_calls_a_4310_strict_block_an_older_default(home, tmp_path):
    store = tmp_path / "store"
    Engram(root=store)
    _latch_strict(store)
    claude = home / ".claude" / "CLAUDE.md"
    claude.parent.mkdir(parents=True)
    claude.write_text("# rules\n" + _STRICT_EN_4310, encoding="utf-8")

    buf = io.StringIO()
    with redirect_stdout(buf):
        doctor._run_functional_checks(fix=False)
    assert "[stale] claude_code: an older default snippet" in buf.getvalue()

    buf = io.StringIO()
    with redirect_stdout(buf):
        doctor._run_functional_checks(fix=True)
    assert "[refreshed] claude_code" in buf.getvalue()
    text = claude.read_text(encoding="utf-8")
    # doctor picks the language from the locale
    assert ("strict mode" in text and _EXAMPLE_EN in text) or ("严格模式" in text and _EXAMPLE_ZH in text)
    assert _instruction_snippet_state("claude_code", text, strict=True) == "current"
