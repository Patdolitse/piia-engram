"""The resume brief resolves a project's identity once per read, not once per row.

Scoping a knowledge row to a project compares project ids. Resolving a folder
to its id walks the file system (git markers, path resolution), so doing it per
row made one brief read cost (rows x file-system walks) and pushed a large
project past the session-start read budget. Within one brief read the answer
for a folder is now resolved once and reused; outside a read nothing is kept.

Assertions count file-system resolutions, never wall-clock time.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from piia_engram import storage
from piia_engram.core import Engram

SIZES = (12, 600)
# What a local Owner review leaves on a row (engram review approval).
OWNER_REVIEWED = {"confirmation_source": "human", "confirmation_origin": "cli", "owner_reviewed_version": 1}


def _rows(kind: str, count: int, project: Path, *, path_keyed: bool) -> list[dict]:
    """Rows scoped to ``project``: by stored project id, or by folder path only."""
    scope = ({"project_folder": str(project)} if path_keyed
             else {"project_id": storage._project_id(str(project))})
    rows = []
    for i in range(count):
        row = {"id": f"{kind[0]}{i:05d}", "domain": "testing", "status": "active",
               "tier": "staging" if i % 50 == 7 else "verified",
               "timestamp": "2026-10-01T00:00:00", **scope}
        if i % 3 == 0:
            row["provenance"] = dict(OWNER_REVIEWED)
        if kind == "lessons":
            row.update(summary=f"Lesson {i} about module {i % 97} and webhook {i % 13}",
                       detail="detail text " * 5)
        else:
            row.update(question=f"Question {i} about retry {i % 31}", choice="yes")
        rows.append(row)
    return rows


def _store(tmp_path: Path, count: int, *, path_keyed: bool = False) -> tuple[Engram, str]:
    project = tmp_path / f"project-{count}-{int(path_keyed)}"
    project.mkdir()
    root = tmp_path / f"store-{count}-{int(path_keyed)}"
    Engram(root=root)
    (root / "knowledge").mkdir(parents=True, exist_ok=True)
    for kind in ("lessons", "decisions"):
        (root / "knowledge" / f"{kind}.json").write_text(
            json.dumps(_rows(kind, count, project, path_keyed=path_keyed)), encoding="utf-8")
    eng = Engram(root=root)
    eng.save_project_snapshot(str(project), {"title": "Sample", "current_state": {
        "current_focus": "Fix the webhook retry in module 42"}})
    return Engram(root=root, read_only=True), str(project)


def _count_resolutions(monkeypatch) -> list:
    calls = []
    original = storage._git_common_dir_for_folder

    def counting(folder):
        calls.append(folder)
        return original(folder)

    monkeypatch.setattr(storage, "_git_common_dir_for_folder", counting)
    return calls


def _index_lines(markdown: str) -> list[str]:
    return [line for line in markdown.splitlines() if re.match(r"- \[[^\]]+\] [a-z0-9]+: ", line)]


@pytest.mark.parametrize("path_keyed", [False, True])
def test_identity_resolutions_do_not_grow_with_the_store(tmp_path, monkeypatch, path_keyed):
    counts = {}
    for size in SIZES:
        reader, project = _store(tmp_path, size, path_keyed=path_keyed)
        reader.get_resume_brief(project, token_budget=1500)  # warm any lazy state
        calls = _count_resolutions(monkeypatch)
        brief = reader.get_resume_brief(project, token_budget=1500)
        monkeypatch.undo()
        assert len(_index_lines(brief["markdown"])) == 6
        assert "pending_review" in brief["markdown"]
        counts[size] = len(calls)

    assert counts[SIZES[1]] == counts[SIZES[0]], counts
    assert counts[SIZES[1]] <= 12, counts  # a handful per read, whatever the store holds


def test_nothing_is_kept_between_reads(tmp_path, monkeypatch):
    reader, project = _store(tmp_path, SIZES[0])
    reader.get_resume_brief(project)
    calls = _count_resolutions(monkeypatch)

    first = storage._project_id(project)
    second = storage._project_id_aliases(project)
    after_one = len(calls)
    reader.get_resume_brief(project)

    assert first == second[0]
    assert after_one >= 2  # outside a read every call resolves again
    assert len(calls) > after_one  # and a later read resolves for itself
    assert storage._PROJECT_IDENTITY_MEMO.get() is None


def test_a_failing_read_still_ends_its_scope(tmp_path, monkeypatch):
    reader, project = _store(tmp_path, SIZES[0])

    def failing(self):
        raise RuntimeError("profile unavailable")

    monkeypatch.setattr(Engram, "get_profile", failing)
    brief = reader.get_resume_brief(project)  # the brief tolerates a failing section

    assert "handoff" in brief["sections_included"]
    assert storage._PROJECT_IDENTITY_MEMO.get() is None
    with pytest.raises(RuntimeError):
        with storage.project_identity_memo():
            raise RuntimeError("inside")
    assert storage._PROJECT_IDENTITY_MEMO.get() is None


@pytest.mark.parametrize("path_keyed", [False, True])
@pytest.mark.parametrize("budget", [512, 1500])
def test_the_brief_is_the_same_with_and_without_the_per_read_memo(tmp_path, monkeypatch,
                                                                 path_keyed, budget):
    reader, project = _store(tmp_path, 60, path_keyed=path_keyed)
    # a second project's rows in the same store must stay out either way
    other = tmp_path / "other"
    other.mkdir()
    path = reader.root / "knowledge" / "lessons.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows.extend({**row, "id": "x" + row["id"], "summary": "Other project webhook retry module"}
                for row in _rows("lessons", 5, other, path_keyed=path_keyed))
    path.write_text(json.dumps(rows), encoding="utf-8")
    reader = Engram(root=reader.root, read_only=True)

    with_memo = reader.get_resume_brief(project, token_budget=budget)

    from contextlib import nullcontext
    monkeypatch.setattr(storage, "project_identity_memo", nullcontext)
    without_memo = reader.get_resume_brief(project, token_budget=budget)

    assert _index_lines(with_memo["markdown"]) == _index_lines(without_memo["markdown"])
    assert with_memo["markdown"] == without_memo["markdown"]
    assert with_memo["sections_included"] == without_memo["sections_included"]
    assert "Other project" not in with_memo["markdown"]


@pytest.mark.parametrize("path_keyed", [False, True])
def test_prompt_hook_identity_resolutions_do_not_grow_with_the_store(tmp_path, monkeypatch, path_keyed):
    """The per-prompt hook reads with the same once-per-read project identity."""
    from piia_engram.hooks import prompt_recall

    prompt = "Fix the webhook retry in module 42 before the release"
    counts = {}
    for size in SIZES:
        reader, project = _store(tmp_path, size, path_keyed=path_keyed)
        prompt_recall.select(reader, prompt, project, [])  # warm any lazy state
        calls = _count_resolutions(monkeypatch)
        prompt_recall.select(reader, prompt, project, [])
        monkeypatch.undo()
        counts[size] = len(calls)

    assert counts[SIZES[1]] == counts[SIZES[0]], counts
    assert counts[SIZES[1]] <= 12, counts
    assert storage._PROJECT_IDENTITY_MEMO.get() is None
