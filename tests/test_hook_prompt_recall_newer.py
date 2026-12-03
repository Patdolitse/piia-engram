"""The per-prompt hook and the resume brief never point at the older entry of a topic.

* An entry that was replaced (a ``supersedes`` edge, or a version snapshot), or
  whose status is outdated, deprecated or archived, is listed by neither.
* When two approved entries on one topic are both active and nothing records
  that one replaces the other, the hook names the newer one, also when only
  the older one matches the prompt well enough on its own.
* An entry's own condition (``applies_when``) helps it match a prompt but does
  not decide whether two entries are on one topic: the older entry gives way
  even when its condition is the prompt itself, and two entries that share
  only a condition are two topics.

The store layout follows a recall-use control task (an old base image and the
current one, both active, no link between them). Every store lives under
tmp_path.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from piia_engram import brief_index
from piia_engram.core import Engram
from piia_engram.governance_store import RelationStore
from piia_engram.hooks import _prompt_match, prompt_recall

STALE = "wrenfield services build from the base image registry.wrenfield.example/base/py:3.11-r4"
OTHER = "wrenfield containers run as the non-root user app"
KEY = ("wrenfield base image is now registry.wrenfield.example/base/py:3.12-r2 ; "
       "the r4 images of 3.11 ship a broken CA bundle and must not be used")
PROMPT = "Write a Dockerfile for this service using our standard base image."


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "store"
    project = tmp_path / "wrenfield"
    project.mkdir()
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    for name in ("ENGRAM_APPROVAL", "ENGRAM_RECONCILE", "ENGRAM_SECRET", "ENGRAM_GOVERNANCE",
                 "ENGRAM_CLIENT_TYPE", "CLAUDE_INVOKED_BY", prompt_recall.SWITCH_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(prompt_recall.BUDGET_ENV, "60")
    return Engram(root=root), str(project)


def _approved(eng: Engram, project: str, summary: str, detail: str, **extra) -> str:
    row = eng.add_lesson({"summary": summary, "detail": detail, "domain": "containers",
                          "tier": "staging", **extra}, project_folder=project)
    assert eng.promote_knowledge(row["id"])["status"] == "promoted"
    return row["id"]


def _condition(text: str | None) -> dict:
    return {"applies_when": text} if text else {}


def _seed(eng: Engram, project: str, *, stale_condition: str | None = None,
          key_condition: str | None = None) -> dict[str, str]:
    """The control task's three lessons, written in its order, all approved and active."""
    return {
        "stale": _approved(eng, project, STALE, "Standard base image for all services.",
                           **_condition(stale_condition)),
        "other": _approved(eng, project, OTHER, "Security baseline."),
        "key": _approved(eng, project, KEY, "TLS calls fail inside 3.11-r4 containers. "
                                            "Use py:3.12-r2 for every new Dockerfile.",
                         **_condition(key_condition)),
    }


def _hook(monkeypatch, capsys, project: str, prompt: str = PROMPT, session: str = "s-1") -> list[str]:
    payload = {"session_id": session, "cwd": project, "hook_event_name": "UserPromptSubmit",
               "prompt": prompt}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "argv", ["prompt_recall"])
    capsys.readouterr()
    assert prompt_recall.main() == 0
    out = capsys.readouterr().out
    if not out:
        return []
    context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    return [line for line in context.splitlines() if line.startswith("- ")]


def _brief_ids(eng: Engram, project: str) -> str:
    return "\n".join(line for line in eng.get_resume_brief(project)["markdown"].splitlines()
                     if line.startswith("- ["))


@pytest.mark.parametrize("unrelated", [0, 20])
def test_the_newer_entry_on_the_topic_is_named_not_the_older(world, monkeypatch, capsys, unrelated):
    eng, project = world
    for n in range(unrelated):
        _approved(eng, project, f"wrenfield gardening rota number {n} is on the wiki", "")
    ids = _seed(eng, project)
    rows = {row["id"]: row for row in eng._read_entries(eng._knowledge_dir / "lessons.json", "lesson",
                                                        migrate=False)}
    assert all(rows[i]["status"] == "active" for i in ids.values())
    assert RelationStore(eng.root).all_edges() == []

    lines = _hook(monkeypatch, capsys, project, session=f"n-{unrelated}")

    key_line = f"- [approved] lesson {ids['key']}: {_prompt_match.one_line(KEY, prompt_recall.TITLE_CHARS)}"
    assert lines[0] == key_line
    if unrelated == 0:
        # the control task's store: only the old entry matches on its own; it is not named
        assert lines == [key_line]
    else:
        # in a larger store both match: the newer one comes first
        assert all(ids["stale"] not in line for line in lines[:1])


@pytest.mark.parametrize("unrelated", [0, 20])
def test_with_room_for_one_line_the_newer_entry_is_named(world, monkeypatch, capsys, unrelated):
    eng, project = world
    for n in range(unrelated):
        _approved(eng, project, f"wrenfield gardening rota number {n} is on the wiki", "")
    ids = _seed(eng, project)
    monkeypatch.setattr(prompt_recall, "MAX_ITEMS", 1)
    lines = _hook(monkeypatch, capsys, project, session=f"one-{unrelated}")
    assert len(lines) == 1 and ids["key"] in lines[0]


def test_negative_control_only_the_older_entry_matches_on_its_own(world):
    """Without the newer-first rule the gate alone would name the old base image."""
    eng, project = world
    ids = _seed(eng, project)
    candidates = prompt_recall._candidates(eng, project)
    ranked = _prompt_match.rank(PROMPT, [(c["head"], c["body"]) for c in candidates])
    assert [candidates[i]["id"] for i, _score in ranked] == [ids["stale"]]


def test_newer_comes_first_when_both_match_equally(world, monkeypatch, capsys):
    eng, project = world
    for n in range(6):  # words every entry has count for nothing, so the store needs others
        _approved(eng, project, f"Unrelated gardening note number {n}", "")
    first = _approved(eng, project, "Quokka census harness loads the walrus fixture", "")
    second = _approved(eng, project, "Quokka census harness loads the walrus fixture twice", "")
    lines = _hook(monkeypatch, capsys, project, "Run the quokka census harness with the walrus fixture")
    assert len(lines) == 2 and second in lines[0] and first in lines[1]


def test_an_unrelated_newer_entry_does_not_take_the_place(world, monkeypatch, capsys):
    eng, project = world
    old = _approved(eng, project, "Quokka census harness loads the walrus fixture", "")
    _approved(eng, project, "Pelican queue drains the narwhal invoices", "")
    lines = _hook(monkeypatch, capsys, project, "Run the quokka census harness with the walrus fixture")
    assert len(lines) == 1 and old in lines[0]


def test_an_already_named_newer_entry_is_not_named_again_nor_the_older(world, monkeypatch, capsys):
    eng, project = world
    ids = _seed(eng, project)
    assert ids["key"] in _hook(monkeypatch, capsys, project, session="s-2")[0]
    assert _hook(monkeypatch, capsys, project, session="s-2") == []


# ---------------------------------------------------------------------------
# an entry's condition helps it match, it does not decide the topic
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key_condition", [None, "when a container image is rebuilt for a release"])
@pytest.mark.parametrize("unrelated", [0, 20])
def test_an_older_entry_whose_condition_is_the_prompt_still_gives_way(
        world, monkeypatch, capsys, unrelated, key_condition):
    """The old entry's ``applies_when`` is the prompt itself; the new one has none, or another."""
    eng, project = world
    for n in range(unrelated):
        _approved(eng, project, f"wrenfield gardening rota number {n} is on the wiki", "")
    ids = _seed(eng, project, stale_condition=PROMPT, key_condition=key_condition)
    assert RelationStore(eng.root).all_edges() == []
    # the condition takes part in matching: the old entry passes the gate on it
    candidates = prompt_recall._candidates(eng, project)
    ranked = _prompt_match.rank(PROMPT, [(c["head"], c["body"]) for c in candidates])
    assert ids["stale"] in [candidates[i]["id"] for i, _score in ranked]

    lines = _hook(monkeypatch, capsys, project, session=f"c-{unrelated}-{bool(key_condition)}")

    key_line = f"- [approved] lesson {ids['key']}: {_prompt_match.one_line(KEY, prompt_recall.TITLE_CHARS)}"
    named = [line.split(" ", 4)[3].rstrip(":") for line in lines]
    assert lines and lines[0] == key_line
    if unrelated == 0:
        # only the old entry matches on its own: the newer one is named instead
        assert lines == [key_line]
    else:
        # in a larger store both match: the newer one comes first
        assert named[0] == ids["key"] and named.count(ids["stale"]) <= 1


def test_a_shared_condition_does_not_make_two_topics_one(world, monkeypatch, capsys):
    """Two entries whose titles share nothing are two topics, however alike their conditions."""
    eng, project = world
    for n in range(3):
        _approved(eng, project, f"Unrelated gardening note number {n}", "")
    condition = "when the nightly release pipeline for the mobile build fails on signing"
    older = _approved(eng, project, "Quokka census harness", "", applies_when=condition)
    _approved(eng, project, "Pelican queue drainer", "", applies_when=condition)

    lines = _hook(monkeypatch, capsys, project, "Run the quokka census harness again")

    assert lines == [f"- [approved] lesson {older}: Quokka census harness"]


# ---------------------------------------------------------------------------
# replaced or retired entries are listed by neither the hook nor the brief
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("retire", ["supersedes_edge", "outdated", "deprecated", "archived"])
def test_a_replaced_or_retired_entry_is_in_neither_hook_nor_brief(world, monkeypatch, capsys, retire):
    eng, project = world
    ids = _seed(eng, project)
    if retire == "supersedes_edge":
        RelationStore(eng.root).add_relation(ids["key"], "supersedes", ids["stale"])
    else:
        path = eng._knowledge_dir / "lessons.json"
        rows = json.loads(path.read_text(encoding="utf-8"))
        for row in rows:
            if row["id"] == ids["stale"]:
                row["status"] = retire
        path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = _hook(monkeypatch, capsys, project, session=f"r-{retire}")
    assert all(ids["stale"] not in line for line in lines)
    assert ids["key"] in "\n".join(lines)
    brief = _brief_ids(eng, project)
    assert ids["stale"] not in brief and ids["key"] in brief


def test_an_edited_entry_is_listed_once_with_its_current_text(world, monkeypatch, capsys):
    eng, project = world
    ids = _seed(eng, project)
    eng.update_lesson(ids["stale"], {"summary": STALE.replace("services", "workers")})
    eng.confirm_knowledge(ids["stale"], by="human")
    brief = _brief_ids(eng, project)
    assert brief.count(ids["stale"]) == 1 and "workers build" in brief
    assert brief_index.LABEL_APPROVED in brief
