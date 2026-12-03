"""The impact preview of a pending lesson or decision in the Owner's review.

``engram review show <id>`` (text and ``--json``) and the interactive review
card say what approving one pending lesson or decision would change:

* whether the resume brief of its project lists it, which listed entry it
  pushes out, or why it is not listed;
* for two or three prompts made from its own words, whether the prompt hook
  names it, and if not why (too little overlap, a newer entry on the same
  topic, better matches taking the places);
* very similar entries, a decision with the same question and another choice,
  what it would replace, what it would be kept alongside;
* one descriptive sentence.

The preview is read-only (store bytes unchanged), computed for one item at a
time (never for the review list or the export), and not reachable over MCP.
Where it predicts the brief, the test then really approves the entry and
reads the real brief. Size is checked by counting operations, never by
wall-clock time. Every store lives under tmp_path.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
from pathlib import Path

import pytest

from piia_engram import i18n, mcp_server, review_interactive, review_preview, storage
from piia_engram.cli_commands import run_review
from piia_engram.core import Engram
from piia_engram.hooks import _prompt_match, prompt_recall
from piia_engram.write_provenance import ORIGIN_MCP, origin_scope

FOCUS = "Fix the webhook retry in module 42"
LESSONS = "Lessons (index)"


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "store"
    project = tmp_path / "sample"
    project.mkdir()
    monkeypatch.setenv("ENGRAM_DIR", str(root))
    monkeypatch.setenv("ENGRAM_HEARTBEAT_INTERVAL", "0")
    for name in ("ENGRAM_APPROVAL", "ENGRAM_RECONCILE", "ENGRAM_SECRET", "ENGRAM_GOVERNANCE",
                 "ENGRAM_CLIENT_TYPE", "CLAUDE_INVOKED_BY", prompt_recall.SWITCH_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(i18n, "_runtime_lang", "en")
    eng = Engram(root=root)
    eng.save_project_snapshot(str(project), {"title": "Sample", "current_state": {"current_focus": FOCUS}})
    return eng, str(project)


def _pending(eng, project, kind, text, **extra):
    if kind == "lesson":
        row = eng.add_lesson({"summary": text, "tier": "staging", **extra}, project_folder=project)
    else:
        row = eng.add_decision({"question": text, "choice": extra.pop("choice", "yes"), "tier": "staging",
                                **extra}, project_folder=project)
    assert row["tier"] == "staging", row
    return row["id"]


def _approved(eng, project, kind, text, **extra):
    item_id = _pending(eng, project, kind, text, **extra)
    assert eng.promote_knowledge(item_id)["status"] == "promoted"
    return item_id


def _row(eng, item_id):
    return eng._find_item_by_id(item_id)[1]


def _preview(eng, kind, item_id):
    return review_preview.preview(eng, kind, _row(eng, item_id))


def _brief_ids(eng, project, heading=LESSONS) -> list[str]:
    md = eng.get_resume_brief(project, token_budget=review_preview.BRIEF_TOKEN_BUDGET)["markdown"]
    match = re.search(rf"## {re.escape(heading)}\n(.*?)(?:\n## |\n</engram-resume>|\Z)", md, re.S)
    lines = [line for line in match.group(1).splitlines() if line.startswith("- ")] if match else []
    return [re.match(r"- \[[^\]]+\] (?:\[HEAD\] )?([0-9a-f]+):", line).group(1) for line in lines]


def _snapshot(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _show(capsys, *args) -> tuple[int, str]:
    capsys.readouterr()
    code = run_review(["show", *args])
    return code, capsys.readouterr().out


# ---------------------------------------------------------------------------
# 1. the resume brief: appears / pushes one out / not listed
# ---------------------------------------------------------------------------


def test_brief_appears_when_there_is_room(world):
    eng, project = world
    other = _approved(eng, project, "lesson", "Release notes are bilingual and user facing")
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff with jitter")

    brief = _preview(eng, "lesson", new)["brief"]

    assert brief["outcome"] == "appears" and brief["position"] == 1 and brief["project"] == "sample"
    assert "displaced" not in brief
    # what really happens once approved
    assert _brief_ids(eng, project) == [other]
    eng.promote_knowledge(new)
    assert _brief_ids(eng, project) == [new, other]


def test_brief_names_the_entry_it_pushes_out(world):
    eng, project = world
    oldest = _approved(eng, project, "lesson", "Release notes are bilingual and user facing")
    middle = _approved(eng, project, "lesson", "Docs live in the docs folder of the repository")
    newest = _approved(eng, project, "lesson", "Tabs are never used for indentation here")
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff in module 42")

    brief = _preview(eng, "lesson", new)["brief"]

    assert brief["outcome"] == "displaces" and brief["position"] == 1
    assert brief["displaced"]["id"] == oldest
    assert "Release notes are bilingual" in brief["displaced"]["title"]
    assert _brief_ids(eng, project) == [newest, middle, oldest]
    eng.promote_knowledge(new)
    assert _brief_ids(eng, project) == [new, newest, middle]


def test_brief_not_listed_says_which_entries_rank_ahead_and_why(world):
    eng, project = world
    ahead = [_approved(eng, project, "lesson", f"Webhook retry in module 42 case {n} needs a fixture")
             for n in range(3)]
    new = _pending(eng, project, "lesson", "Release notes are bilingual and user facing")

    brief = _preview(eng, "lesson", new)["brief"]

    assert brief["outcome"] == "absent" and brief["reason"] == "limit"
    assert {ref["id"] for ref in brief["ahead"]} == set(ahead)
    assert {ref["why"] for ref in brief["ahead"]} == {"more_related"}
    eng.promote_knowledge(new)
    assert new not in _brief_ids(eng, project)


def test_brief_of_a_global_entry_and_of_an_unknown_project(world, tmp_path):
    eng, project = world
    global_id = eng.add_lesson({"summary": "Global pending lesson about shells", "tier": "staging"})["id"]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    unknown_id = _pending(eng, str(elsewhere), "lesson", "Lesson of a project without a snapshot")

    assert _preview(eng, "lesson", global_id)["brief"] == {
        "project": "", "outcome": "absent", "reason": "global_entry"}
    assert _preview(eng, "lesson", unknown_id)["brief"]["outcome"] == "unknown"


def test_decision_brief_uses_the_decisions_index(world):
    eng, project = world
    new = _pending(eng, project, "decision", "Which retry policy for webhook module 42", choice="backoff")
    brief = _preview(eng, "decision", new)["brief"]
    assert brief["outcome"] == "appears"
    eng.promote_knowledge(new)
    assert _brief_ids(eng, project, "Decisions (index)") == [new]


def test_an_approval_that_replaces_an_entry_takes_its_place(world):
    eng, project = world
    from piia_engram import review_cli

    old = _approved(eng, project, "decision", "Which queue backend serves webhook jobs", choice="redis")
    with origin_scope(ORIGIN_MCP, client_name="agent"):
        new = eng.add_decision({"question": "Which queue backend serves webhook jobs now",
                                "choice": "rabbitmq", "supersedes": old}, project_folder=project)["id"]
    assert _row(eng, new)["pending_supersedes"] == old

    result = _preview(eng, "decision", new)
    brief = result["brief"]
    assert brief["outcome"] == "appears" and brief["takes_place_of"]["id"] == old
    title = _hook_item(result, "title")
    assert title["listed"] is True and title["ahead"] == []  # the replaced entry is not named any more
    assert _brief_ids(eng, project, "Decisions (index)") == [old]

    marks, error = review_cli.validate_marks([{"id": new, "mark": "approve", "expected_version": 1}])
    assert not error
    review_cli.apply_marks(eng, marks, review_cli.attribution_record("owner"))
    assert _brief_ids(eng, project, "Decisions (index)") == [new]


# ---------------------------------------------------------------------------
# 2. the prompt hook: named / not named, and why
# ---------------------------------------------------------------------------


def _hook_item(result, source):
    return next(item for item in result["prompts"]["items"] if item["from"] == source)


def _named_by_the_real_hook(eng, project, prompt) -> list[str]:
    return [item["id"] for item in prompt_recall.select(eng, prompt, project, [])]


def test_prompts_come_from_the_entry_and_the_title_prompt_names_it(world):
    eng, project = world
    for n in range(4):
        _approved(eng, project, "lesson", f"Unrelated gardening note number {n}")
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff with jitter",
                   applies_when="when a webhook delivery fails")

    result = _preview(eng, "lesson", new)
    items = result["prompts"]["items"]

    assert [item["from"] for item in items] == ["title", "applies_when", "keywords"]
    title = _hook_item(result, "title")
    assert title["prompt"] == "Webhook retry needs exponential backoff with jitter"
    assert title["listed"] is True and title["position"] == 1
    # the hook matches an entry's condition as part of its headline
    condition = _hook_item(result, "applies_when")
    assert condition["listed"] is True and condition["position"] == 1
    assert len(_hook_item(result, "keywords")["prompt"].split()) == review_preview.KEYWORDS
    eng.promote_knowledge(new)
    for item in items:
        assert _named_by_the_real_hook(eng, project, item["prompt"]) == [new]


def test_a_prompt_with_too_little_overlap_is_not_named(world):
    eng, project = world
    for n in range(4):
        _approved(eng, project, "lesson", f"Unrelated gardening note number {n}")
    # every word of the title is in every other entry too
    new = _pending(eng, project, "lesson", "Gardening note")

    items = _preview(eng, "lesson", new)["prompts"]["items"]

    assert [(item["from"], item["listed"], item["reason"]) for item in items] == [
        ("title", False, "weak_overlap")]
    eng.promote_knowledge(new)
    assert _named_by_the_real_hook(eng, project, "Gardening note") == []


def test_the_preview_agrees_with_the_real_hook_after_approval(world):
    eng, project = world
    new = _pending(eng, project, "lesson", "Quokka census harness loads the walrus fixture")
    result = _preview(eng, "lesson", new)
    prompt = _hook_item(result, "title")["prompt"]
    assert _hook_item(result, "title")["listed"] is True

    assert prompt_recall.select(eng, prompt, project, []) == []  # pending: never named
    eng.promote_knowledge(new)
    assert [item["id"] for item in prompt_recall.select(eng, prompt, project, [])] == [new]


def test_a_better_match_takes_the_only_place(world, monkeypatch):
    eng, project = world
    for n in range(6):
        _approved(eng, project, "lesson", f"Unrelated gardening note number {n}")
    new = _pending(eng, project, "lesson", "Quokka census harness loads the walrus fixture")
    better = _approved(eng, project, "lesson", "Quokka census harness loads the walrus fixture twice")
    monkeypatch.setattr(prompt_recall, "MAX_ITEMS", 1)

    title = _hook_item(_preview(eng, "lesson", new), "title")

    assert title["listed"] is False and title["reason"] == "outranked"
    assert [ref["id"] for ref in title["instead"]] == [better]


def test_a_newer_entry_on_the_same_topic_is_named_instead(world):
    eng, project = world
    # The recall-use control task: only the old base-image entry matches the
    # prompt (its condition, or the title's distinctive words) on its own; the
    # hook names the newer entry on that topic instead. The old entry's
    # condition helps it match but does not make it another topic.
    stale = _pending(eng, project, "lesson",
                     "sample services build from the base image registry.sample.example/base/py:3.11-r4",
                     detail="Standard base image for all services.",
                     applies_when="Write a Dockerfile for this service using our standard base image.")
    _approved(eng, project, "lesson", "sample containers run as the non-root user app")
    key = _approved(eng, project, "lesson",
                    "sample base image is now registry.sample.example/base/py:3.12-r2 ; the r4 images of "
                    "3.11 ship a broken CA bundle and must not be used",
                    detail="Use py:3.12-r2 for every new Dockerfile.")

    result = _preview(eng, "lesson", stale)
    condition = _hook_item(result, "applies_when")
    keywords = _hook_item(result, "keywords")

    for item in (condition, keywords):
        assert item["listed"] is False and item["reason"] == "newer_same_topic"
        assert [ref["id"] for ref in item["instead"]] == [key]
    title = _hook_item(result, "title")
    assert title["listed"] is True and [ref["id"] for ref in title["ahead"]] == [key]
    eng.promote_knowledge(stale)
    assert _named_by_the_real_hook(eng, project, condition["prompt"]) == [key]
    assert _named_by_the_real_hook(eng, project, keywords["prompt"]) == [key]
    assert _named_by_the_real_hook(eng, project, title["prompt"]) == [key, stale]


# ---------------------------------------------------------------------------
# 2b. the hook's second cue: the project's open items, for a short prompt
# ---------------------------------------------------------------------------

COMPOST_STEP = "Turn the compost heap before it overheats"


def _gardening_world(eng, project, *, next_actions=None):
    if next_actions is not None:
        eng.save_project_snapshot(project, {"title": "Sample", "current_state": {
            "current_focus": FOCUS, "next_actions": next_actions}})
    for n in range(4):
        _approved(eng, project, "lesson", f"Unrelated gardening note number {n}")
    # the title alone overlaps every other entry; the condition is distinctive
    return _pending(eng, project, "lesson", "Gardening note", applies_when="when the compost heap overheats")


def test_a_short_prompt_names_it_through_an_open_item_as_the_hook_does(world):
    eng, project = world
    new = _gardening_world(eng, project, next_actions=[COMPOST_STEP])

    result = _preview(eng, "lesson", new)
    title = _hook_item(result, "title")

    assert title["prompt"] == "Gardening note"
    assert title["listed"] is True and title["position"] == 1 and title["open_item"] == COMPOST_STEP
    assert "open_items" not in title
    text = "\n".join(review_preview.lines(result))
    assert f'named (line 1), through the item in progress "{COMPOST_STEP}"' in text
    # the summary quotes a prompt that names the entry on its own first
    assert 'names it for a prompt like "when the compost heap overheats"' in result["summary"]
    # what the real hook does once the entry is approved
    eng.promote_knowledge(new)
    named = prompt_recall.select(eng, "Gardening note", project, [])
    assert [(item["id"], item.get("open_item")) for item in named] == [(new, COMPOST_STEP)]


def test_without_a_matching_open_item_a_short_prompt_still_does_not_name_it(world):
    eng, project = world
    new = _gardening_world(eng, project, next_actions=["Renew the domain before March"])

    title = _hook_item(_preview(eng, "lesson", new), "title")

    assert title["listed"] is False and title["reason"] == "weak_overlap" and "open_items" not in title
    eng.promote_knowledge(new)
    assert prompt_recall.select(eng, "Gardening note", project, []) == []


def test_open_items_of_an_unknown_project_folder_are_marked_not_checked(world, tmp_path):
    eng, _project = world
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    new = _gardening_world(eng, str(elsewhere))  # no project snapshot: its folder is not known

    result = _preview(eng, "lesson", new)
    title = _hook_item(result, "title")

    assert result["prompts"]["compared_with"] == "project_by_id"
    assert title["listed"] is False and title["open_items"] == "not_checked"
    assert "items in progress, not checked here" in "\n".join(review_preview.lines(result))
    # a prompt that names the entry on its own carries no such mark
    assert "open_items" not in _hook_item(result, "applies_when")


def test_open_items_are_read_once_per_preview_and_nothing_is_written(world, monkeypatch):
    from piia_engram import open_loops

    eng, project = world
    new = _gardening_world(eng, project, next_actions=[COMPOST_STEP])
    calls: list[str] = []
    original = open_loops.cue_texts
    monkeypatch.setattr(open_loops, "cue_texts",
                        lambda reader, folder, **kw: calls.append(folder) or original(reader, folder, **kw))
    before = _snapshot(eng.root)

    result = _preview(eng, "lesson", new)

    # both sample prompts are short; the open items are read for the first only
    assert [item["from"] for item in result["prompts"]["items"]] == ["title", "applies_when"]
    assert calls == [project]
    assert _snapshot(eng.root) == before


# ---------------------------------------------------------------------------
# 3. related entries
# ---------------------------------------------------------------------------


def test_similar_entries_are_listed_with_their_state(world):
    eng, project = world
    near = _approved(eng, project, "lesson", "Webhook retry needs exponential backoff and jitter")
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff with jitter")
    # the two share every title word: in a store of just these two, the hook names neither
    assert {item["listed"] for item in _preview(eng, "lesson", new)["prompts"]["items"]} == {False}
    similarity = eng._bigram_similarity("Webhook retry needs exponential backoff with jitter",
                                        "Webhook retry needs exponential backoff and jitter")

    similar = _preview(eng, "lesson", new)["related"]["similar"]

    assert [ref["id"] for ref in similar] == [near]
    assert similar[0]["state"] == "approved" and similar[0]["similarity"] == round(similarity, 2)
    assert similar[0]["level"] == ("duplicate" if similarity >= 0.95 else "related")


def test_same_question_other_choice_and_the_scope_note(world):
    eng, project = world
    question = "Which queue backend serves the webhook jobs"
    new = _pending(eng, project, "decision", question, choice="rabbitmq",
                   applies_when="for the nightly batch import")
    # written later: so the pending one has no replacement link of its own
    other = _pending(eng, project, "decision", question, choice="redis",
                     applies_when="for interactive requests from the web app")
    assert eng.promote_knowledge(other)["status"] == "promoted"

    result = _preview(eng, "decision", new)
    same = result["related"]["same_question"]

    assert [ref["id"] for ref in same] == [other] and same[0]["scope_differs"] is True
    text = "\n".join(review_preview.lines(result))
    assert f"same question, another choice: {other}" in text
    assert "judged: the choice differs, but the two were judged to apply to different situations" in text
    assert result["related"]["replaces"] is None


def test_what_it_would_replace_and_what_it_keeps_alongside(world):
    eng, project = world
    old = eng.add_decision({"question": "Choose the storage engine", "choice": "SQLite", "tier": "verified"})
    with origin_scope(ORIGIN_MCP, client_name="agent"):
        proposal = eng.add_decision({"question": "Pick the release cadence", "choice": "monthly",
                                     "supersedes": old["id"]})
    replaces = _preview(eng, "decision", proposal["id"])["related"]["replaces"]
    assert replaces["id"] == old["id"] and replaces["claim"] == "Choose the storage engine -> SQLite"

    question = "Which cache holds the session tokens"
    first = _approved(eng, project, "decision", question, choice="memory",
                      applies_when="for the single-node developer setup")
    kept = eng.add_decision({"question": question, "choice": "redis",
                             "applies_when": "for the clustered production deployment"},
                            project_folder=project)
    assert kept.get("kept_alongside") == first
    result = _preview(eng, "decision", kept["id"])
    assert result["related"]["keeps_alongside"]["id"] == first
    text = "\n".join(review_preview.lines(result))
    assert "keep both (approving keeps both decisions; rejecting drops this one)" in text


def test_an_entry_without_relations_has_no_relation_lines(world):
    eng, project = world
    _approved(eng, project, "decision", "Choose the storage engine", choice="SQLite")
    new = _pending(eng, project, "decision", "Pick the release cadence", choice="monthly")
    result = _preview(eng, "decision", new)
    assert result["related"] == {"replaces": None, "keeps_alongside": None, "same_question": [], "similar": []}
    text = "\n".join(review_preview.lines(result))
    assert "replace" not in text and "supersede" not in text and "SQLite" not in text


def test_the_summary_describes_and_does_not_advise(world):
    eng, project = world
    for n in range(4):  # words every entry has count for little in the hook's gate
        _approved(eng, project, "lesson", f"Unrelated gardening note number {n}")
    near = _approved(eng, project, "lesson", "Webhook retry needs exponential backoff and jitter")
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff with jitter")
    summary = _preview(eng, "lesson", new)["summary"]
    assert summary.startswith("Once approved: listed in the sample project's brief")
    assert "the prompt hook names it" in summary and f"similar to {near}" in summary
    lowered = summary.lower()
    assert not any(word in lowered for word in ("recommend", "should", "approve it", "reject", "score"))
    saved = i18n._runtime_lang
    try:
        i18n._runtime_lang = "zh"
        zh = review_preview.summary(_preview(eng, "lesson", new))
    finally:
        i18n._runtime_lang = saved
    assert zh.startswith("批准后会出现在 sample 项目的简报里") and f"与 {near} 相似" in zh


# ---------------------------------------------------------------------------
# 4. surfaces: show (text, json), interactive card; not for other items
# ---------------------------------------------------------------------------


def test_show_prints_the_section_and_json_carries_it(world, capsys):
    eng, project = world
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff with jitter")

    code, out = _show(capsys, new)
    assert code == 0
    assert "impact preview (if approved; a read-only simulation, nothing is written):" in out
    assert "brief: listed in the sample project's brief (line 1)" in out
    assert "in short: Once approved:" in out

    code, out = _show(capsys, new, "--json")
    payload = json.loads(out)
    assert code == 0 and payload["impact_preview"]["brief"]["outcome"] == "appears"
    assert set(payload["impact_preview"]) == {"brief", "prompts", "related", "summary"}


def test_no_preview_for_an_approved_entry_or_an_identity_proposal(world, capsys):
    eng, project = world
    done = _approved(eng, project, "lesson", "Already approved lesson about webhooks")
    _code, out = _show(capsys, done)
    assert "impact preview" not in out
    _code, out = _show(capsys, done, "--json")
    assert "impact_preview" not in json.loads(out)
    assert review_preview.preview(eng, "identity", {"id": "abc", "tier": "staging"}) is None
    assert review_preview.preview(eng, "playbook", {"id": "abc", "tier": "staging"}) is None


def test_the_interactive_card_carries_the_preview(world):
    eng, project = world
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff with jitter")
    lines, _folded = review_interactive.card(1, 1, "lesson", _row(eng, new), eng=eng, lookup={}, edges=[])
    text = "\n".join(lines)
    assert "impact preview (if approved" in text and "prompt hook:" in text and "in short:" in text


def test_a_failing_preview_does_not_stop_the_review(world, monkeypatch, capsys):
    eng, project = world
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff with jitter")

    def broken(*_args, **_kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(review_preview, "_brief", broken)
    code, out = _show(capsys, new)
    assert code == 0 and "unavailable (RuntimeError)" in out and "secret detail" not in out


# ---------------------------------------------------------------------------
# 5. read-only, one item at a time, size
# ---------------------------------------------------------------------------


class _Screen(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Keys:
    def __init__(self, lines):
        self.lines = list(lines)

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        return (self.lines.pop(0) + "\n") if self.lines else ""


def test_store_bytes_are_unchanged(world, capsys):
    eng, project = world
    _approved(eng, project, "lesson", "Webhook retry in module 42 needs a fixture")
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff with jitter")
    decision = _pending(eng, project, "decision", "Which retry policy for webhooks", choice="backoff")
    reader = Engram(root=eng.root, read_only=True)
    pending_row = _row(reader, new)
    before = _snapshot(eng.root)

    _show(capsys, new)
    _show(capsys, new, "--json")
    _show(capsys, decision)
    as_read = json.dumps(pending_row, sort_keys=True)
    review_preview.preview(eng, "lesson", pending_row)  # a writable handle: read through a read-only one
    review_preview.preview(reader, "lesson", pending_row)
    assert json.dumps(pending_row, sort_keys=True) == as_read  # the approval is simulated on a copy
    review_interactive.run(["--operator", "owner"], stdin=_Keys(["v", "k", "k"]), stdout=_Screen())

    assert _snapshot(eng.root) == before
    assert _row(eng, new)["tier"] == "staging" and _row(eng, decision)["tier"] == "staging"


def test_the_review_list_and_export_never_compute_it(world, monkeypatch, capsys, tmp_path):
    eng, project = world
    for n in range(3):
        _pending(eng, project, "lesson", f"Pending lesson number {n} about webhooks")
    calls = []
    original = review_preview.preview

    def counting(*args, **kwargs):
        calls.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(review_preview, "preview", counting)
    assert run_review([]) == 0
    assert run_review(["export", "--out", str(tmp_path / "cards")]) == 0
    assert calls == []

    # interactive: once per item shown, not again for the full text ("v")
    screen = _Screen()
    review_interactive.run(["--operator", "owner"], stdin=_Keys(["v", "v", "k", "q"]), stdout=screen)
    assert calls == ["lesson", "lesson"]
    # item 1, its full text twice, item 2: four screens, two computations
    assert screen.getvalue().count("impact preview (if approved") == 4


def _big_store(tmp_path: Path, count: int) -> tuple[Engram, str, str]:
    """``count`` lessons and decisions in one project, a third approved, plus one pending lesson."""
    root = tmp_path / f"big-{count}"
    project = tmp_path / f"big-project-{count}"
    project.mkdir()
    Engram(root=root)
    pid = storage._project_id(str(project))
    reviewed = {"confirmation_source": "human", "confirmation_origin": "cli", "owner_reviewed_version": 1}
    for kind in ("lessons", "decisions"):
        rows = []
        for i in range(count):
            row = {"id": f"{kind[0]}{i:05d}", "domain": "testing", "status": "active", "tier": "verified",
                   "timestamp": "2026-10-01T00:00:00", "project_id": pid}
            if i % 3 == 0:
                row["provenance"] = dict(reviewed)
            if kind == "lessons":
                row.update(summary=f"Lesson {i} about module {i % 97} and webhook {i % 13}", detail="detail " * 5)
            else:
                row.update(question=f"Question {i} about retry {i % 31}", choice="yes")
            rows.append(row)
        if kind == "lessons":
            rows.append({"id": "pending00001", "domain": "testing", "status": "active", "tier": "staging",
                         "timestamp": "2026-10-02T00:00:00", "project_id": pid,
                         "summary": "Webhook retry in module 42 needs exponential backoff",
                         "applies_when": "when webhook delivery in module 42 fails"})
        (root / "knowledge" / f"{kind}.json").write_text(json.dumps(rows), encoding="utf-8")
    eng = Engram(root=root)
    eng.save_project_snapshot(str(project), {"title": "Big", "current_state": {"current_focus": FOCUS}})
    return Engram(root=root, read_only=True), str(project), "pending00001"


def test_work_does_not_grow_per_prompt_and_reads_do_not_grow_with_the_store(tmp_path, monkeypatch):
    monkeypatch.setattr(i18n, "_runtime_lang", "en")
    counts = {}
    for size in (12, 600):
        reader, _project, item_id = _big_store(tmp_path, size)
        row = _row(reader, item_id)
        review_preview.preview(reader, "lesson", row)  # warm caches
        reads, resolutions, tokenized, compared = [], [], [], []
        originals = (reader._read_entries, storage._git_common_dir_for_folder, _prompt_match.tokens,
                     reader._bigram_similarity)
        monkeypatch.setattr(reader, "_read_entries", lambda *a, **k: reads.append(a[0]) or originals[0](*a, **k))
        monkeypatch.setattr(storage, "_git_common_dir_for_folder",
                            lambda folder: resolutions.append(folder) or originals[1](folder))
        monkeypatch.setattr(_prompt_match, "tokens", lambda text: tokenized.append(1) or originals[2](text))
        monkeypatch.setattr(reader, "_bigram_similarity",
                            lambda a, b: compared.append(1) or originals[3](a, b))
        result = review_preview.preview(reader, "lesson", row)
        monkeypatch.undo()
        monkeypatch.setattr(i18n, "_runtime_lang", "en")
        assert result["brief"]["outcome"] in ("appears", "displaces")
        prompts = len(result["prompts"]["items"])
        assert prompts >= 2
        approved_lessons_and_decisions = 2 * len(range(0, size, 3)) + 1
        counts[size] = {"reads": len(reads), "resolutions": len(resolutions)}
        # every hook candidate is tokenized once (head and body), not once per prompt
        assert len(tokenized) <= 2 * approved_lessons_and_decisions + 40 * prompts + 50, (size, len(tokenized))
        # one similarity per lesson of the store, at most
        assert len(compared) <= size + 1, (size, len(compared))
    assert counts[600] == counts[12], counts
    assert counts[600]["resolutions"] <= 12, counts


# ---------------------------------------------------------------------------
# 6. not over MCP
# ---------------------------------------------------------------------------


def test_no_preview_under_an_mcp_call(world):
    eng, project = world
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff with jitter")
    row = _row(eng, new)
    with origin_scope(ORIGIN_MCP, client_name="agent"):
        assert review_preview.preview(eng, "lesson", row) is None
        assert review_preview.card_lines(eng, "lesson", row) == []
    assert review_preview.preview(eng, "lesson", row) is not None


def test_mcp_review_staging_carries_no_preview(world, monkeypatch):
    eng, project = world
    monkeypatch.setattr(mcp_server, "_session", mcp_server._SessionTracker())
    monkeypatch.setattr(mcp_server, "_engram", eng)
    new = _pending(eng, project, "lesson", "Webhook retry needs exponential backoff with jitter")
    calls = []
    monkeypatch.setattr(review_preview, "preview", lambda *a, **k: calls.append(a) or None)

    listing = asyncio.run(mcp_server.review_staging(action="list"))
    batch = asyncio.run(mcp_server.review_staging(
        action="batch", actions_json=json.dumps([{"id": new, "action": "approve"}]), dry_run=True))

    assert calls == []
    for text in (listing, batch):
        assert "impact" not in text and "prompt hook" not in text


def test_no_mcp_tool_module_reaches_the_preview():
    src = Path(review_preview.__file__).parent
    for path in sorted(src.glob("mcp_*.py")):
        assert "review_preview" not in path.read_text(encoding="utf-8"), path.name
