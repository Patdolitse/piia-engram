"""Default-mode instruction snippets: read when it helps, write when it is worth it.

* the default snippets (4 clients, zh / en) ask for a read when resuming
  earlier work or when past preferences / decisions matter, and say that new
  tasks and plain technical questions need none;
* they keep the write guidance but no longer say "at the end of every session";
* the strict snippets are unchanged (apart from the later source-note line);
* a default snippet installed by 4.30.0 is refreshed by setup and doctor --fix,
  and a block the Owner edited is left byte-for-byte alone.

Every test points HOME, USERPROFILE, APPDATA, LOCALAPPDATA and ENGRAM_DIR at
tmp_path; nothing here reads or writes a real home or store.
"""

from __future__ import annotations

import io
import re
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from piia_engram import setup_wizard as W  # noqa: F401  (import order: avoids a cycle)
from piia_engram import doctor
from piia_engram.core import Engram
from piia_engram.setup_wizard import (
    _INSTRUCTION_MARKER,
    _INSTRUCTION_MARKER_END,
    _INSTRUCTION_SNIPPETS,
    _KNOWN_DEFAULT_SNIPPET_FINGERPRINTS,
    _inject_instruction_snippet,
    _instruction_snippet_state,
    _instruction_snippet_text,
    _snippet_fingerprint,
    _snippet_inner,
)
from piia_engram.tool_surface import TIER1_TOOLS

_TOOLS = ("claude_code", "codex", "windsurf", "cursor")

# Fingerprints of the default (non-strict) snippets as shipped in 4.30.0.
_DEFAULTS_4300 = {
    "68a615d7431aa4c6604c7987975b5d0c8b7f540054856e410721d2e19b5782e2",  # claude_code zh
    "217d34309845b7b0326cf0296c6fba4acaa13c0d0a1add20497ac63df1e8521c",  # claude_code en
    "7c9e0d18a9f2e63a7e2819d8060a06cf37dd6972b2c639e6988126f34d069d33",  # cursor zh
    "f6bc4b1c8c6056c7073b9b82fb255f46cf6b067b1f857767c9f95936e54b1b5f",  # cursor en
    "5c9f6eceb07419c28ae074cba9ec0005a81210fde2263eea4f5774da6d18df1d",  # codex zh
    "ccb90809d2405f5f38c7dd527a718785757dc922d1546748de6cc6af6936fe70",  # codex en
    "93a6d6af2aaf8ad7fbb303f156b24583e9a211e8c64fdb133207f77bbbeeeb02",  # windsurf zh
    "7118814f4c73b2c5bd0cb58fdd55c63b5b9ca49a2ac0fcbcad91341d002b226e",  # windsurf en
}
# Fingerprints of the strict snippets as shipped in 4.30.0 (marked block, Cursor .mdc).
_STRICT_4300 = {
    ("claude_code", "zh"): "35f7569c77af6322e3c1240d455c3ee09157c6371782e24fe3db18b1edda3fb5",
    ("claude_code", "en"): "1bddc6e45c2e89afa18cd4b5d84f397532c7ecce849de6414f159c9369971e06",
    ("codex", "zh"): "35f7569c77af6322e3c1240d455c3ee09157c6371782e24fe3db18b1edda3fb5",
    ("codex", "en"): "1bddc6e45c2e89afa18cd4b5d84f397532c7ecce849de6414f159c9369971e06",
    ("windsurf", "zh"): "35f7569c77af6322e3c1240d455c3ee09157c6371782e24fe3db18b1edda3fb5",
    ("windsurf", "en"): "1bddc6e45c2e89afa18cd4b5d84f397532c7ecce849de6414f159c9369971e06",
    ("cursor", "zh"): "567344b29329781ce2ce493ef881e0cefb098a8d8120aeb346f0254356b7a82b",
    ("cursor", "en"): "accc1b0e967e9e2a4aa2dfbb1b49fa6f0849ada789e0edab5b8685c4413da3b2",
}

# The default Codex English block as shipped in 4.30.0.
_CODEX_EN_4300 = (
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

# An Owner-written block inside the Engram markers.
_OWNER_BLOCK = (
    f"{_INSTRUCTION_MARKER}\n"
    "## Engram (my own rules)\n\n"
    "Read: call `get_resume_brief` when resuming earlier work.\n"
    "Write: at most three entries per session.\n"
    f"{_INSTRUCTION_MARKER_END}\n"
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


def _fp(tool_id: str, lang: str, strict: bool) -> str:
    return _snippet_fingerprint(_snippet_inner(tool_id, _instruction_snippet_text(tool_id, lang, strict=strict)))


# ---------------------------------------------------------------------------
# 1. wording
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool_id", _TOOLS)
def test_default_snippet_reads_only_when_it_helps(tool_id):
    en = _instruction_snippet_text(tool_id, "en")
    zh = _instruction_snippet_text(tool_id, "zh")

    read_en = next(line for line in en.splitlines() if "`get_resume_brief`" in line)
    assert "when resuming earlier work" in read_en
    assert "past preferences" in read_en and "decisions" in read_en
    assert "New tasks" in read_en and "plain technical questions" in read_en
    assert "need none" in read_en
    read_zh = next(line for line in zh.splitlines() if "`get_resume_brief`" in line)
    assert "需要接续之前的工作时" in read_zh
    assert "历史偏好" in read_zh and "决策" in read_zh
    assert "新任务" in read_zh and "纯技术问题" in read_zh and "不必调用" in read_zh

    # no unconditional "at session / conversation start, call ..." line is left
    for text in (en, zh):
        assert not re.search(r"(?im)^-\s*\**(session start|conversation start|first time|first conversation)", text)
        assert not re.search(r"(?m)^-\s*\**(会话开始|对话开头|首次)", text)


@pytest.mark.parametrize("tool_id", _TOOLS)
def test_default_snippet_keeps_conditional_write_guidance(tool_id):
    en = _instruction_snippet_text(tool_id, "en")
    zh = _instruction_snippet_text(tool_id, "zh")

    for text in (en, zh):
        assert "`add_lesson`" in text and "`add_decision`" in text and "`wrap_up_session`" in text
    assert "only when something worth keeping comes up" in en
    assert "not needed at the end of every session" in en
    assert "只在出现值得长期保留的内容时写入" in zh
    assert "不必每次会话结束都调用" in zh
    # the old unconditional end-of-session lines are gone
    for old in ("End of conversation: call", "**End of conversation**: call", "Task end: call"):
        assert old not in en
    for old in ("对话结束：调用", "对话结束调用", "任务结束：调用"):
        assert old not in zh


@pytest.mark.parametrize("tool_id", _TOOLS)
@pytest.mark.parametrize("lang", ["zh", "en"])
def test_default_snippet_names_only_default_surface_tools(tool_id, lang):
    text = _instruction_snippet_text(tool_id, lang)
    named = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", text))
    assert {"get_resume_brief", "search_knowledge", "add_lesson", "add_decision"} <= named
    assert named <= TIER1_TOOLS, named - TIER1_TOOLS


@pytest.mark.parametrize("tool_id", _TOOLS)
@pytest.mark.parametrize("lang", ["zh", "en"])
def test_strict_snippets_are_unchanged(tool_id, lang):
    # Apart from the source-note line added later, the strict text is 4.30.0's.
    text = _snippet_inner(tool_id, _instruction_snippet_text(tool_id, lang, strict=True))
    note = [line for line in text.split("\n") if "per Engram:" in line or "据 Engram：" in line]
    assert len(note) == 1
    without_note = "\n".join(line for line in text.split("\n") if line != note[0])
    assert _snippet_fingerprint(without_note) == _STRICT_4300[(tool_id, lang)]


# ---------------------------------------------------------------------------
# 2. refresh of installed snippets
# ---------------------------------------------------------------------------


def test_marker_version_is_unchanged():
    # Refresh is decided by the block's text, not by the marker version; a new
    # marker would leave every installed v=2 block unrecognised.
    assert _INSTRUCTION_MARKER == "<!-- piia-engram:auto-injected v=2 -->"


def test_4300_defaults_are_known_older_defaults():
    assert _DEFAULTS_4300 <= _KNOWN_DEFAULT_SNIPPET_FINGERPRINTS
    assert _snippet_fingerprint(_snippet_inner("codex", _CODEX_EN_4300)) in _DEFAULTS_4300
    for tool_id in _TOOLS:
        for lang in ("zh", "en"):
            assert _fp(tool_id, lang, False) not in _KNOWN_DEFAULT_SNIPPET_FINGERPRINTS


def test_setup_refreshes_a_4300_default_block(home, monkeypatch):
    target = _point(monkeypatch, "codex", home / "AGENTS.md")
    target.write_text("# codex rules\n" + _CODEX_EN_4300, encoding="utf-8")
    assert _instruction_snippet_state("codex", target.read_text(encoding="utf-8")) == "stale_default"

    assert _inject_instruction_snippet("codex", lang="en") is not None

    text = target.read_text(encoding="utf-8")
    assert text.startswith("# codex rules\n") and text.count(_INSTRUCTION_MARKER) == 1
    assert "Task end: call" not in text and "when resuming earlier work" in text
    assert _instruction_snippet_state("codex", text) == "current"


def test_doctor_fix_refreshes_a_4300_default_and_leaves_an_owner_block(home, tmp_path):
    Engram(root=tmp_path / "store")
    codex = home / ".codex" / "AGENTS.md"
    codex.parent.mkdir(parents=True)
    codex.write_text("# codex rules\n" + _CODEX_EN_4300, encoding="utf-8")
    claude = home / ".claude" / "CLAUDE.md"
    claude.parent.mkdir(parents=True)
    claude.write_text("# rules\n\n" + _OWNER_BLOCK, encoding="utf-8")
    owner_before = claude.read_bytes()

    buf = io.StringIO()
    with redirect_stdout(buf):
        doctor._run_functional_checks(fix=False)
    assert "[stale] codex" in buf.getvalue()
    assert "Task end: call" in codex.read_text(encoding="utf-8")  # reporting writes nothing

    buf = io.StringIO()
    with redirect_stdout(buf):
        doctor._run_functional_checks(fix=True)
    out = buf.getvalue()

    text = codex.read_text(encoding="utf-8")
    assert "[refreshed] codex" in out
    assert text.startswith("# codex rules\n") and text.count(_INSTRUCTION_MARKER) == 1
    assert "Task end: call" not in text and "`get_resume_brief`" in text
    assert _instruction_snippet_state("codex", text) == "current"
    assert claude.read_bytes() == owner_before
    assert "your own Engram block" in out
