"""A changed answer to the same question is not a replacement when the two
decisions plainly apply to different situations, but it is still the Owner's
call.

Same question, different choice normally makes the new decision a proposal
to replace the reviewed one. When both say when they apply and the
conditions differ (or the project scopes differ), no replacement is proposed:
the new decision waits for review without ``pending_supersedes``, linked to
the other one as related, and its review card says which decision it shares
the question with, that the two were judged to apply to different situations
and that keeping both is suggested. Approving it keeps both; rejecting it
drops it. Topic labels never decide it. When the situations cannot be told
apart the replacement proposal is made as before. Naming the target in
``supersedes`` is unchanged.

Every store here is a temporary one.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from piia_engram import mcp_server
from piia_engram.core import Engram
from piia_engram.governance_store import RelationStore

QUESTION = "Which formatter does the repo use?"
ON_CI = "code is formatted on the CI machines"
ON_LAPTOP = "code is formatted on a developer laptop"


@pytest.fixture()
def eng(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Engram:
    root = tmp_path / "store"
    root.mkdir()
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    monkeypatch.setenv("ENGRAM_HEARTBEAT_INTERVAL", "0")
    for name in ("ENGRAM_APPROVAL", "ENGRAM_RECONCILE", "ENGRAM_SECRET", "ENGRAM_SEARCH",
                 "ENGRAM_GOVERNANCE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(mcp_server, "_session", mcp_server._SessionTracker())
    engram = Engram(root=root)
    monkeypatch.setattr(mcp_server, "_engram", engram)
    return engram


def _run(coro):
    return asyncio.run(coro)


def _row(eng: Engram, item_id: str) -> dict:
    return dict(eng._find_item_by_id(item_id)[1] or {})


def _edges(eng: Engram) -> list[dict]:
    return [e for e in RelationStore(eng.root).all_edges() if e["rel"] == "supersedes"]


def _verified_ids(eng: Engram) -> set[str]:
    return {r["id"] for r in eng.get_decisions(limit=None, _update_access=False) if r["tier"] == "verified"}


def _pair(eng: Engram, old_extra: dict, new_extra: dict) -> tuple[dict, dict]:
    old = eng.add_decision({"question": QUESTION, "choice": "black", **old_extra})
    assert _row(eng, old["id"])["tier"] == "verified"
    new = eng.add_decision({"question": QUESTION, "choice": "ruff format", **new_extra})
    return _row(eng, old["id"]), _row(eng, new["id"])


def _assert_held_to_keep_both(eng: Engram, old: dict, new: dict) -> None:
    assert new["tier"] == "staging" and new["approval_reason"] == "scope_differs", new
    assert "pending_supersedes" not in new
    assert new["kept_alongside"] == old["id"]
    assert old["tier"] == "verified" and old["status"] == "active"
    assert old["id"] in new["related_ids"]
    assert _edges(eng) == []
    assert _verified_ids(eng) == {old["id"]}


def _assert_proposal(eng: Engram, old: dict, new: dict) -> None:
    assert new["tier"] == "staging" and new["approval_reason"] == "inferred_supersede", new
    assert new["pending_supersedes"] == old["id"]
    assert old["tier"] == "verified" and old["status"] == "active"
    assert _edges(eng) == []
    assert _verified_ids(eng) == {old["id"]}


# ---------------------------------------------------------------------------
# different situations: held for review, no replacement proposal
# ---------------------------------------------------------------------------


def test_different_conditions_are_held_to_keep_both(eng):
    old, new = _pair(eng, {"applies_when": ON_CI}, {"applies_when": ON_LAPTOP})
    _assert_held_to_keep_both(eng, old, new)


def test_review_card_says_same_question_different_situation_keep_both(eng):
    from piia_engram import review_cli

    old, new = _pair(eng, {"applies_when": ON_CI}, {"applies_when": ON_LAPTOP})
    card = "\n".join(review_cli._card(1, "decision", new, eng))
    assert f"KEEP ALONGSIDE {old['id']}" in card
    assert f"same question as: {QUESTION} -> black" in card
    assert f"that decision applies when: {ON_CI}" in card
    assert "judged to apply to different situations" in card
    assert "suggested: keep both" in card
    assert "SUPERSEDES" not in card and "would replace" not in card
    info = review_cli.kept_alongside_info(eng, new)
    assert info["id"] == old["id"] and info["found"] is True


def test_approving_keeps_both_and_rejecting_drops_the_new_one(eng):
    old, new = _pair(eng, {"applies_when": ON_CI}, {"applies_when": ON_LAPTOP})
    assert eng.promote_knowledge(new["id"])["status"] == "promoted"
    assert _verified_ids(eng) == {old["id"], new["id"]}
    assert _edges(eng) == []
    assert _row(eng, old["id"])["status"] == "active"

    other = eng.add_decision({"question": QUESTION, "choice": "yapf",
                              "applies_when": "code is formatted in the browser editor"})
    assert _row(eng, other["id"])["tier"] == "staging"
    eng.archive_knowledge(other["id"])
    assert _verified_ids(eng) == {old["id"], new["id"]}
    assert _edges(eng) == []


def test_topic_labels_with_nothing_in_common_do_not_decide_it(eng):
    old, new = _pair(eng, {"domain": "type:decision,backend"}, {"domain": "type:decision, Frontend"})
    _assert_proposal(eng, old, new)
    assert "kept_alongside" not in new


def test_same_question_as_a_pinned_decision_is_held_even_when_scopes_differ(eng):
    from piia_engram import pinning

    old = eng.add_decision({"question": QUESTION, "choice": "black", "applies_when": ON_CI})
    result = pinning.pin(eng, old["id"])
    assert not result.get("error"), result
    assert _row(eng, old["id"])["pinned"] is True
    new = eng.add_decision({"question": QUESTION, "choice": "ruff format", "applies_when": ON_LAPTOP})
    _assert_held_to_keep_both(eng, _row(eng, old["id"]), _row(eng, new["id"]))
    assert _row(eng, old["id"])["pinned"] is True


def test_a_caller_cannot_write_the_keep_both_note_in(eng):
    old = eng.add_decision({"question": "Which shell do the scripts target?", "choice": "bash"})
    new = eng.add_decision({"question": QUESTION, "choice": "ruff format", "kept_alongside": old["id"]})
    row = _row(eng, new["id"])
    assert "kept_alongside" not in row and row["tier"] == "verified"


# ---------------------------------------------------------------------------
# negative controls: cannot tell, so the proposal is made as before
# ---------------------------------------------------------------------------


def test_no_scope_fields_is_a_proposal(eng):
    old, new = _pair(eng, {}, {})
    _assert_proposal(eng, old, new)


@pytest.mark.parametrize("new_when", [ON_CI, "  Code is formatted on the CI machines.  "])
def test_same_condition_is_a_proposal(eng, new_when):
    old, new = _pair(eng, {"applies_when": ON_CI}, {"applies_when": new_when})
    _assert_proposal(eng, old, new)


def test_same_condition_in_other_word_order_is_a_proposal(eng):
    base = "the nightly formatting job runs on the shared continuous integration machines in the main office"
    reworded = "in the main office, the nightly formatting job runs on the shared continuous integration machines"
    old, new = _pair(eng, {"applies_when": base}, {"applies_when": reworded})
    _assert_proposal(eng, old, new)


@pytest.mark.parametrize("old_extra,new_extra", [
    ({"applies_when": ON_CI}, {}),
    ({}, {"applies_when": ON_LAPTOP}),
])
def test_condition_on_one_side_only_is_a_proposal(eng, old_extra, new_extra):
    old, new = _pair(eng, old_extra, new_extra)
    _assert_proposal(eng, old, new)


@pytest.mark.parametrize("old_domain,new_domain", [
    ("backend,tooling", "tooling,frontend"),   # one label in common
    ("backend", ""),                           # a label on one side only
    ("type:decision", "type:rule"),            # type labels are not topics
    ("backend", "frontend"),                   # nothing in common: still cannot tell
])
def test_topic_labels_that_do_not_settle_it_are_a_proposal(eng, old_domain, new_domain):
    old_extra = {"domain": old_domain} if old_domain else {}
    new_extra = {"domain": new_domain} if new_domain else {}
    old, new = _pair(eng, old_extra, new_extra)
    _assert_proposal(eng, old, new)


def test_same_condition_decides_even_when_topic_labels_differ(eng):
    old, new = _pair(eng, {"applies_when": ON_CI, "domain": "backend"},
                     {"applies_when": ON_CI, "domain": "frontend"})
    _assert_proposal(eng, old, new)


# ---------------------------------------------------------------------------
# a named target is unchanged
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["default", "strict"])
def test_named_target_over_mcp_is_still_a_proposal(eng, monkeypatch, mode):
    old = eng.add_decision({"question": QUESTION, "choice": "black", "applies_when": ON_CI})
    if mode == "strict":
        monkeypatch.setenv("ENGRAM_APPROVAL", "strict")
    _run(mcp_server.add_decision(question=QUESTION, choice="ruff format", applies_when=ON_LAPTOP,
                                 supersedes=old["id"], supersedes_expected_version=1, user_confirmed=True))
    rows = [r for r in eng.get_decisions(limit=None, _update_access=False) if r.get("choice") == "ruff format"]
    assert len(rows) == 1
    assert rows[0]["tier"] == "staging" and rows[0]["pending_supersedes"] == old["id"]
    assert _edges(eng) == [] and _verified_ids(eng) == {old["id"]}


def test_named_target_in_a_local_write_keeps_its_edge(eng):
    old = eng.add_decision({"question": QUESTION, "choice": "black", "applies_when": ON_CI})
    new = eng.add_decision({"question": QUESTION, "choice": "ruff format", "applies_when": ON_LAPTOP,
                            "supersedes": old["id"]})
    assert {(e["src"], e["dst"]) for e in _edges(eng)} == {(new["id"], old["id"])}


# ---------------------------------------------------------------------------
# over MCP, in both approval modes
# ---------------------------------------------------------------------------


def test_mcp_default_mode_different_conditions_are_held_to_keep_both(eng):
    old = eng.add_decision({"question": QUESTION, "choice": "black", "applies_when": ON_CI})
    _run(mcp_server.add_decision(question=QUESTION, choice="ruff format", applies_when=ON_LAPTOP,
                                 user_confirmed=True))
    rows = [r for r in eng.get_decisions(limit=None, _update_access=False) if r.get("choice") == "ruff format"]
    assert len(rows) == 1
    _assert_held_to_keep_both(eng, _row(eng, old["id"]), rows[0])


def test_mcp_default_mode_same_condition_is_a_proposal(eng):
    old = eng.add_decision({"question": QUESTION, "choice": "black", "applies_when": ON_CI})
    _run(mcp_server.add_decision(question=QUESTION, choice="ruff format", applies_when=ON_CI,
                                 user_confirmed=True))
    rows = [r for r in eng.get_decisions(limit=None, _update_access=False) if r.get("choice") == "ruff format"]
    assert len(rows) == 1
    _assert_proposal(eng, _row(eng, old["id"]), rows[0])


@pytest.mark.parametrize("new_when", [ON_LAPTOP, ON_CI])
def test_strict_mode_keeps_every_mcp_write_a_proposal(eng, monkeypatch, new_when):
    old = eng.add_decision({"question": QUESTION, "choice": "black", "applies_when": ON_CI})
    before = _verified_ids(eng)
    monkeypatch.setenv("ENGRAM_APPROVAL", "strict")
    _run(mcp_server.add_decision(question=QUESTION, choice="ruff format", applies_when=new_when,
                                 domain="type:decision", user_confirmed=True))
    rows = [r for r in eng.get_decisions(limit=None, _update_access=False) if r.get("choice") == "ruff format"]
    assert len(rows) == 1 and rows[0]["tier"] == "staging"
    assert _verified_ids(eng) == before == {old["id"]}
    assert _edges(eng) == []
    if new_when == ON_LAPTOP:
        assert "pending_supersedes" not in rows[0]
        assert rows[0]["kept_alongside"] == old["id"]
    else:
        assert rows[0]["pending_supersedes"] == old["id"]
        assert "kept_alongside" not in rows[0]
