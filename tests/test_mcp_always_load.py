"""A few retrieval tools ask the client to keep them loaded instead of deferring them.

The request is the ``anthropic/alwaysLoad`` key in a tool's ``_meta`` as the
server announces it. It is advice for the client: a client that does not know
the key ignores it, and the person who configures the server can override it.
"""

from __future__ import annotations

import asyncio

import pytest

from piia_engram.tool_annotations import (
    ALWAYS_LOAD_META_KEY,
    ALWAYS_LOAD_TOOLS,
    TOOL_ANNOTATIONS,
    apply_always_load,
)
from piia_engram.tool_surface import TIER1_TOOLS

#: Characters of a description Claude Code keeps for a tool that loads upfront.
UPFRONT_DESCRIPTION_LIMIT = 4096


def _announced() -> dict[str, dict]:
    import piia_engram.mcp_server as server

    tools = asyncio.run(server.mcp.list_tools())
    return {tool.name: tool.model_dump(by_alias=True, exclude_none=True) for tool in tools}


def test_the_marked_tools_are_default_read_only_retrieval_tools():
    assert ALWAYS_LOAD_META_KEY == "anthropic/alwaysLoad"
    assert ALWAYS_LOAD_TOOLS == {"search_knowledge", "get_relevant_knowledge", "get_resume_brief"}
    assert ALWAYS_LOAD_TOOLS <= TIER1_TOOLS
    assert all(TOOL_ANNOTATIONS[name].read_only for name in ALWAYS_LOAD_TOOLS)


def test_announced_tools_carry_the_key_and_no_other_tool_does():
    announced = _announced()

    assert ALWAYS_LOAD_TOOLS <= set(announced)
    marked = {name for name, tool in announced.items() if ALWAYS_LOAD_META_KEY in (tool.get("_meta") or {})}
    assert marked == ALWAYS_LOAD_TOOLS
    for name in ALWAYS_LOAD_TOOLS:
        assert announced[name]["_meta"][ALWAYS_LOAD_META_KEY] is True


def test_marked_tools_fit_the_description_limit_of_a_tool_loaded_upfront():
    announced = _announced()

    for name in ALWAYS_LOAD_TOOLS:
        assert len(announced[name]["description"]) <= UPFRONT_DESCRIPTION_LIMIT, name


class _Tool:
    model_fields = {"name": None, "meta": None}

    def __init__(self, meta=None):
        self.meta = meta


class _OldTool:
    model_fields = {"name": None}


class _Server:
    def __init__(self, tools):
        self._tool_manager = type("Manager", (), {"_tools": tools})()


def test_existing_meta_is_kept_and_unmarked_tools_are_untouched():
    tools = {
        "search_knowledge": _Tool({"vendor/other": 1}),
        "get_relevant_knowledge": _Tool(),
        "add_lesson": _Tool(),
    }

    assert apply_always_load(_Server(tools)) == 2

    assert tools["search_knowledge"].meta == {"vendor/other": 1, ALWAYS_LOAD_META_KEY: True}
    assert tools["get_relevant_knowledge"].meta == {ALWAYS_LOAD_META_KEY: True}
    assert tools["add_lesson"].meta is None


@pytest.mark.parametrize("server", [
    object(),
    _Server(None),
    _Server({"search_knowledge": _OldTool()}),
])
def test_an_mcp_package_without_tool_meta_is_skipped_silently(server):
    assert apply_always_load(server) == 0
