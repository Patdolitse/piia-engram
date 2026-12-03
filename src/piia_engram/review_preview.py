"""What approving one pending lesson or decision would change: a preview for the Owner.

``engram review show <id>`` and ``engram review interactive`` show it next to a
pending lesson or decision. Three questions, answered for the entry as the
Owner's approval would leave it:

* the resume brief: is the entry listed in the lesson / decision index of its
  project's brief, does it push a listed entry out, and if it is not listed,
  why not;
* the prompt hook: for two or three prompts made from the entry's own words
  (its title, its ``applies_when``, the title's most distinctive words), does
  the hook name it, and if not, why (too little overlap, a newer entry on the
  same topic named instead, better matches taking the places). For a prompt
  on which the hook also matches the project's open items (a short prompt, or
  one that picks up earlier work), those items are matched too, as the hook
  does; where the project's folder is not known they are not, and the result
  says so;
* related entries: very similar ones (the measure the write-time duplicate
  check uses), a decision with the same question and another choice, the
  entry it would replace, and the decision it would be kept alongside.

How: the approval is applied to an in-memory copy of the row (the change
``promote_knowledge`` writes, from the same function), and the resume brief and
the prompt hook run their own selection with that copy in place of the stored
row. Read-only and deterministic: the store is opened read-only, nothing is
written, no model and no network is used. It is computed for one entry at a
time, never for a list. It describes; it does not score the entry and does not
suggest approving or rejecting it.

Not over MCP: the preview tells how a proposal would have to be worded to be
shown more often or to stay clear of the duplicate check. That helps the Owner
decide and gives an agent, which cannot decide, only a way to tune proposals;
``preview`` returns None under an MCP call.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Mapping

from . import applies_when as _applies_when
from . import brief_index as _brief_index
from . import recall_policy as _recall_policy
from . import review_boundary as _review_boundary
from . import write_provenance as _write_provenance
from .dedup_review import safe_id
from .i18n import t

KINDS = ("lesson", "decision")
#: What the session-start hooks read the brief with.
BRIEF_TOKEN_BUDGET = 1500
MAX_PROMPTS = 3
KEYWORDS = 3
MAX_RELATED = 3
#: Project snapshots looked at to find an entry's project folder by an older id.
MAX_PROJECT_SCAN = 200
TITLE_CHARS = 120
PROMPT_CHARS = 160

_WORD = re.compile(r"[A-Za-z0-9]+|[一-鿿]+")
# The same wording as the review card's "keep both" note (review_interactive).
_KEEP_BOTH_ZH = "判断为适用范围不同：建议并存（批准则两条并存，否决则丢弃本条）"


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def preview(eng, kind: str, row: Any) -> dict | None:
    """The impact preview of one pending lesson or decision, or None.

    None for anything else (an approved entry, an identity proposal, a
    playbook) and under an MCP call.
    """
    if kind not in KINDS or not isinstance(row, dict) or row.get("tier") != "staging":
        return None
    if not safe_id(row.get("id")):
        return None
    if _review_boundary.mcp_origin():
        return None
    from .storage import non_quarantining_reads, project_identity_memo

    reader = _reader(eng)
    with non_quarantining_reads(), project_identity_memo():
        approved = reader._apply_owner_approval(copy.deepcopy(row), kind)
        scope = _scope(reader, row)
        stored = {name: reader._read_entries(reader._knowledge_dir / f"{name}s.json", name, migrate=False)
                  for name in KINDS}
        gone = _replaced_on_approval(reader, row)
        result = {
            "brief": _brief(reader, kind, row, approved, scope, gone),
            "prompts": _prompts(reader, kind, row, approved, scope, stored, gone),
            "related": _related(reader, kind, row, stored[kind]),
        }
    result["summary"] = summary(result)
    return result


def safe_preview(eng, kind: str, row: Any) -> dict | None:
    """:func:`preview`, but a failure is reported in the result instead of raised.

    The review goes on without the preview; only the exception's type name is kept.
    """
    try:
        return preview(eng, kind, row)
    except Exception as exc:  # a preview never stops a review
        return {"error": "preview_unavailable", "detail": type(exc).__name__}


def card_lines(eng, kind: str, row: Any) -> list[str]:
    """The preview as review-card lines ([] when there is none)."""
    return lines(safe_preview(eng, kind, row))


def _reader(eng):
    """A read-only handle on the same store (the one given, when it is one)."""
    if getattr(eng, "_read_only", False):
        return eng
    from .core import Engram

    return Engram(root=eng.root, read_only=True)


# ---------------------------------------------------------------------------
# shared bits
# ---------------------------------------------------------------------------


def _clean(value: Any, limit: int = TITLE_CHARS) -> str:
    return _write_provenance.clean_client_text(value, limit)


def _title(kind: str, row: Mapping[str, Any]) -> str:
    """The entry on one line: a lesson's summary, a decision's ``question -> choice``."""
    if kind == "decision":
        question = row.get("question") or row.get("title") or ""
        choice = row.get("choice") or ""
        return _clean(f"{question} -> {choice}" if choice else question)
    return _clean(row.get("summary") or row.get("title") or "")


def _ref(kind: str, row: Mapping[str, Any]) -> dict:
    return {"id": safe_id(row.get("id")), "title": _title(kind, row)}


def _replaced_on_approval(eng, row: dict) -> frozenset:
    """The entry approving ``row`` would replace (its proposed target, when the
    link would be written), as a set; empty otherwise. A replaced entry leaves
    the brief and the prompt hook."""
    from . import review_cli

    target = review_cli._proposed_target(row)
    if target and not review_cli.supersede_problem(eng, row["id"], target):
        return frozenset({target})
    return frozenset()


def _scope(eng, row: dict) -> dict:
    """Which project's brief and prompts the entry belongs to."""
    pid = eng._entry_project_id(row)
    label = eng._entry_project_label(row)
    if not pid and not label:
        return {"kind": "global", "folder": "", "project": "", "pid": "", "label": ""}
    name = _clean(label or pid, 60)
    if not pid:
        return {"kind": "label_only", "folder": None, "project": name, "pid": "", "label": label}
    return {"kind": "project", "folder": _project_folder(eng, row, pid), "project": name,
            "pid": pid, "label": label}


def _project_folder(eng, row: dict, pid: str) -> str | None:
    """The folder the entry's project brief is read for; None when it is not known.

    The row's own folder when it was stored with one, else the folder of the
    project snapshot that resolves to the row's project id.
    """
    from .project_snapshots import read_snapshot
    from .storage import _project_id_aliases

    for key in ("project_folder", "source_project_folder", "source_project"):
        raw = row.get(key)
        if isinstance(raw, str) and raw.strip() and eng._looks_like_project_path(raw):
            return raw.strip()
    directory = eng._projects_dir

    def folder_of(path) -> str:
        try:
            snap = read_snapshot(path) if path.is_file() else {}
        except Exception:
            return ""
        folder = snap.get("project_folder") if isinstance(snap, dict) else ""
        folder = folder.strip() if isinstance(folder, str) else ""
        return folder if folder and pid in _project_id_aliases(folder) else ""

    found = folder_of(directory / f"{pid}.json")
    if found:
        return found
    try:
        others = sorted(path for path in directory.glob("*.json") if path.stem != pid)
    except OSError:
        others = []
    for path in others[:MAX_PROJECT_SCAN]:
        found = folder_of(path)
        if found:
            return found
    return None


# ---------------------------------------------------------------------------
# 1. the resume brief
# ---------------------------------------------------------------------------


def _brief(eng, kind: str, row: dict, approved: dict, scope: dict, gone: frozenset = frozenset()) -> dict:
    from . import contexts

    out: dict[str, Any] = {"project": scope["project"]}
    if scope["kind"] == "global":
        return {**out, "outcome": "absent", "reason": "global_entry"}
    if scope["kind"] == "label_only":
        return {**out, "outcome": "absent", "reason": "no_project_id"}
    if scope["folder"] is None:
        return {**out, "outcome": "unknown", "reason": "no_project_folder"}
    section = "lessons" if kind == "lesson" else "decisions"
    try:
        with contexts.resume_index_probe({row["id"]: approved}) as probe:
            brief = eng.get_resume_brief(scope["folder"], token_budget=BRIEF_TOKEN_BUDGET)
    except Exception:
        return {**out, "outcome": "unknown", "reason": "brief_unavailable"}
    if "cue" not in probe:
        return {**out, "outcome": "unknown", "reason": "brief_unavailable"}
    cue = probe["cue"]
    rows = list((probe.get("candidates") or {}).get(section) or [])
    if row["id"] not in {r.get("id") for r in rows}:
        return {**out, "outcome": "absent", "reason": "not_eligible"}
    if gone:  # the entry it replaces is listed before approval only
        after = contexts.resume_index_pick([r for r in rows if r.get("id") not in gone], cue)
        before = contexts.resume_index_pick([r for r in rows if r.get("id") != row["id"]], cue)
    else:
        # One more than the index lists: without the approved copy the others
        # keep their order, so the listing before approval is this one without it.
        ranked = contexts.resume_index_pick(rows, cue, limit=_brief_index.MAX_PER_SECTION + 1)
        after = ranked[:_brief_index.MAX_PER_SECTION]
        before = [r for r in ranked if r.get("id") != row["id"]][:_brief_index.MAX_PER_SECTION]
    after_ids = [r.get("id") for r in after]
    if row["id"] not in after_ids:
        ahead = [{**_ref(kind, r), "why": _why_ahead(r, approved, cue)} for r in after]
        return {**out, "outcome": "absent", "reason": "limit", "ahead": ahead}
    omitted = brief.get("omitted") if isinstance(brief, dict) else None
    if isinstance(omitted, dict) and row["id"] in (omitted.get("ids") or []):
        return {**out, "outcome": "absent", "reason": "size_limit"}
    out["position"] = after_ids.index(row["id"]) + 1
    replaced = [r for r in before if r.get("id") in gone]
    if replaced:
        out["takes_place_of"] = _ref(kind, replaced[0])
    dropped = [r for r in before if r.get("id") not in after_ids and r.get("id") not in gone]
    if dropped:
        return {**out, "outcome": "displaces", "displaced": _ref(kind, dropped[0])}
    return {**out, "outcome": "appears"}


def _why_ahead(other: Mapping[str, Any], approved: Mapping[str, Any], cue: frozenset) -> str:
    """Why a listed entry ranks ahead of the approved copy (the index's own order)."""
    from . import contexts

    if _recall_policy.is_pinned(other) and not _recall_policy.is_pinned(approved):
        return "pinned"
    if contexts.resume_index_relevance(other, cue) > contexts.resume_index_relevance(approved, cue):
        return "more_related"
    return "newer"


# ---------------------------------------------------------------------------
# 2. the prompt hook
# ---------------------------------------------------------------------------


def _headline(kind: str, row: Mapping[str, Any]) -> str:
    """The words a user would most likely type about the entry: its title."""
    if kind == "decision":
        text = row.get("question") or row.get("title") or ""
    else:
        text = row.get("summary") or row.get("title") or ""
    return " ".join(str(text).split()) if isinstance(text, str) else ""


def _keywords(headline: str, entries, position: int) -> str:
    """The headline's most distinctive words among the hook's entries, in title order.

    Distinctive: a word few entries mention (the rarity the hook's gate uses).
    '' when the headline has fewer than two such words.
    """
    import math

    from .hooks import _prompt_match

    heads, bodies = entries.tokenized()
    count = len(heads)
    scale = math.log(count + 1) if count else 1.0
    rarity: dict[str, float] = {}
    for token in heads[position]:
        seen = sum(1 for head, body in zip(heads, bodies) if token in head or token in body)
        rarity[token] = math.log((count + 1) / max(1, seen)) / scale
    scored: list[tuple[float, int, str]] = []
    taken: set[str] = set()
    for index, word in enumerate(_WORD.findall(headline)):
        found = [rarity[token] for token in _prompt_match.tokens(word) if token in rarity]
        if not found or word.lower() in taken:
            continue
        taken.add(word.lower())
        scored.append((max(found), index, word))
    best = sorted(scored, key=lambda item: (-item[0], item[1]))[:KEYWORDS]
    words = [word for _rarity, _index, word in sorted(best, key=lambda item: item[1])]
    return " ".join(words) if len(words) >= 2 else ""


def representative_prompts(kind: str, row: Mapping[str, Any], entries, position: int) -> list[tuple[str, str]]:
    """Up to three ``(source, prompt)`` pairs made from the entry's own words.

    ``title``: the headline; ``applies_when``: the situation the entry names;
    ``keywords``: the headline's most distinctive words. Fixed rules, no model.
    """
    headline = _headline(kind, row)
    found: list[tuple[str, str]] = []
    if headline:
        found.append(("title", headline))
    condition = _applies_when.text_of(row)
    if condition:
        found.append(("applies_when", condition))
    if headline:
        words = _keywords(headline, entries, position)
        if words:
            found.append(("keywords", words))
    unique: list[tuple[str, str]] = []
    seen: set[str] = set()
    for source, text in found:
        key = " ".join(text.lower().split())
        if key and key not in seen:
            seen.add(key)
            unique.append((source, text))
    return unique[:MAX_PROMPTS]


def _visible_by_id(eng, scope: dict):
    """The hook's project rule when the project's folder is not known: by stored id."""
    pid, label = scope["pid"], scope["label"]

    def visible(entry: dict) -> bool:
        entry_id = eng._entry_project_id(entry)
        if entry_id:
            return bool(pid) and entry_id == pid
        entry_label = eng._entry_project_label(entry)
        if entry_label:
            return bool(label) and entry_label == label
        return True

    return visible


def _hook_ref(item: Mapping[str, Any]) -> dict:
    return {"id": safe_id(item.get("id")), "kind": str(item.get("kind") or ""),
            "title": _clean(item.get("title"))}


def _prompts(eng, kind: str, row: dict, approved: dict, scope: dict, stored: dict,
             gone: frozenset = frozenset()) -> dict:
    from .hooks import _prompt_match, prompt_recall

    folder = scope["folder"] if scope["folder"] is not None else ""
    visible = None
    compared_with = "project"
    if scope["kind"] == "global":
        compared_with = "global_entries"  # in a project, that project's entries compete too
    elif scope["folder"] is None:
        visible = _visible_by_id(eng, scope)
        compared_with = "project_by_id"
    candidates = prompt_recall._candidates(eng, folder, visible=visible, replace={row["id"]: approved},
                                           rows=stored)
    candidates = [item for item in candidates if item["id"] not in gone]
    position = next((i for i, item in enumerate(candidates) if item["id"] == row["id"]), None)
    out: dict[str, Any] = {"compared_with": compared_with, "items": []}
    if position is None:
        out["reason"] = "not_eligible"
        return out
    entries = prompt_recall.entries_of(candidates)  # the hook's own matching and same-topic check
    topics = entries.same_topic()
    open_items: list[str] | None = None  # read once, for the first prompt that needs them
    for source, text in representative_prompts(kind, row, entries, position):
        ranked, order = prompt_recall._order(text, candidates, entries=entries, topics=topics)
        chosen = prompt_recall._choose(eng, candidates, order, folder, [])
        item: dict[str, Any] = {"prompt": _clean(text, PROMPT_CHARS), "from": source}
        room = min(prompt_recall.MAX_OPEN_ITEM_ENTRIES, prompt_recall.MAX_ITEMS - len(chosen))
        if room > 0 and prompt_recall.reads_open_items(text, folder):
            # the hook's second cue for a short prompt: the project's open items
            if open_items is None:
                open_items = prompt_recall.open_item_texts(eng, folder)
            chosen = chosen + prompt_recall._from_open_items(
                eng, folder, candidates, entries, {c["id"] for c in chosen}, room, texts=open_items)
        elif room > 0 and not folder and _prompt_match.wants_open_items(text):
            # in a project the hook would match that project's open items too: not known here
            item["open_items"] = "not_checked"
        chosen_ids = [c["id"] for c in chosen]
        if row["id"] in chosen_ids:
            at = chosen_ids.index(row["id"])
            item.update(listed=True, position=at + 1, ahead=[_hook_ref(c) for c in chosen[:at]])
            item.pop("open_items", None)
            if chosen[at].get("open_item"):
                item["open_item"] = _clean(chosen[at]["open_item"], PROMPT_CHARS)
        elif position in order:
            item.update(listed=False, reason="outranked", instead=[_hook_ref(c) for c in chosen])
        elif position in {index for index, _score in ranked}:
            newer = prompt_recall._newer_on_topic(candidates, topics, position)
            instead = [_hook_ref(candidates[newer])] if newer is not None else []
            item.update(listed=False, reason="newer_same_topic", instead=instead)
        else:
            item.update(listed=False, reason="weak_overlap")
        out["items"].append(item)
    return out


# ---------------------------------------------------------------------------
# 3. related entries
# ---------------------------------------------------------------------------


def _state(row: Mapping[str, Any], index) -> str:
    verdict = _recall_policy.classify(row, index).state
    if verdict == _recall_policy.TRUSTED:
        return "approved" if _recall_policy.is_owner_reviewed(row) else "unreviewed"
    return verdict


def _choice(row: Mapping[str, Any]) -> str:
    return str(row.get("choice") or "").strip().lower()


def _related(eng, kind: str, row: dict, stored: list) -> dict:
    """Entries the approval relates to: replaced, kept alongside, same question, similar.

    Similarity is the write-time duplicate check's measure on the same text (a
    lesson's summary, a decision's title or question), among active entries of
    the same kind in the same project scope. Each entry is listed once, under
    the first of: replaced, kept alongside, same question, similar.
    """
    from . import review_cli
    from .storage import SIMILARITY_DUPLICATE_THRESHOLD, SIMILARITY_THRESHOLD

    replaces = review_cli.supersede_target_info(eng, row)
    alongside = review_cli.kept_alongside_info(eng, row) if replaces is None else None
    taken = {info["id"] for info in (replaces, alongside) if info and info.get("id")}
    own = eng._entry_identity_text(row, kind)
    index = eng._recall_supersede_index()
    similar: list[dict] = []
    same_question: list[dict] = []
    for other in stored:
        if not isinstance(other, dict) or (other.get("status") or "active") != "active":
            continue
        other_id = other.get("id")
        if not safe_id(other_id) or other_id == row["id"] or other_id in taken:
            continue
        if not eng._entries_share_project_scope(row, other):
            continue
        similarity = eng._bigram_similarity(own, eng._entry_identity_text(other, kind))
        if similarity < SIMILARITY_THRESHOLD:
            continue
        ref = {**_ref(kind, other), "similarity": round(similarity, 2), "state": _state(other, index)}
        if (kind == "decision" and similarity >= SIMILARITY_DUPLICATE_THRESHOLD
                and _choice(row) and _choice(other) and _choice(row) != _choice(other)
                and eng._same_decision_question(row, other)):
            ref["scope_differs"] = bool(eng._scopes_clearly_differ(row, other))
            same_question.append(ref)
        else:
            ref["level"] = "duplicate" if similarity >= SIMILARITY_DUPLICATE_THRESHOLD else "related"
            similar.append(ref)

    def top(found: list[dict]) -> list[dict]:
        return sorted(found, key=lambda ref: (-ref["similarity"], ref["id"]))[:MAX_RELATED]

    return {"replaces": replaces, "keeps_alongside": alongside,
            "same_question": top(same_question), "similar": top(similar)}


# ---------------------------------------------------------------------------
# text
# ---------------------------------------------------------------------------


def _where(project: str) -> tuple[str, str]:
    return (f" {project} 项目的", f"the {project} project's ") if project else ("", "the ")


def _brief_reason(brief: Mapping[str, Any]) -> str:
    reason = brief.get("reason")
    if reason == "limit":
        return t("已有排在它前面的已批准条目占满名额", "approved entries ranked ahead of it fill the places")
    if reason == "size_limit":
        return t("简报篇幅不够，索引被裁掉", "the brief's size limit cuts the index")
    if reason == "not_eligible":
        return t("不符合简报的收录条件", "it does not qualify for the brief")
    if reason == "global_entry":
        return t("全局条目；项目简报只列本项目的条目", "a global entry; a project's brief lists that project's entries only")
    if reason == "no_project_id":
        return t("只有项目名、没有项目标识，简报不收", "it has a project name but no project id, and the brief lists neither")
    if reason == "no_project_folder":
        return t("找不到该项目的目录（没有项目快照），未模拟", "the project's folder is not known (no project snapshot); not simulated")
    return t("简报读取失败，未模拟", "the brief could not be read; not simulated")


def _brief_phrase(brief: Mapping[str, Any]) -> str:
    zh_where, en_where = _where(str(brief.get("project") or ""))
    outcome = brief.get("outcome")
    if outcome == "appears":
        took = (brief.get("takes_place_of") or {}).get("id")
        return t(f"会出现在{zh_where}简报里（第 {brief.get('position')} 条）"
                 + (f"，替下它取代的 {took}" if took else ""),
                 f"listed in {en_where}brief (line {brief.get('position')})"
                 + (f", in place of {took}, which it replaces" if took else ""))
    if outcome == "displaces":
        gone = brief.get("displaced") or {}
        return t(f"会出现在{zh_where}简报里（第 {brief.get('position')} 条），挤掉 {gone.get('id')}",
                 f"listed in {en_where}brief (line {brief.get('position')}), pushing out {gone.get('id')}")
    if outcome == "absent":
        return t(f"不会出现在{zh_where}简报里（{_brief_reason(brief)}）",
                 f"not listed in {en_where}brief ({_brief_reason(brief)})")
    return t(f"无法判断是否进入简报（{_brief_reason(brief)}）",
             f"cannot tell whether the brief lists it ({_brief_reason(brief)})")


_WHY = {"pinned": ("置顶", "pinned"), "more_related": ("与当前任务更相关", "more related to the current task"),
        "newer": ("更新", "newer")}
_FROM = {"title": ("标题", "title"), "applies_when": ("适用条件", "applies when"),
         "keywords": ("标题关键词", "title keywords")}


def _prompt_result(item: Mapping[str, Any]) -> str:
    if item.get("listed"):
        through = item.get("open_item")
        if through:
            return t(f"会列出（第 {item.get('position')} 条，经由本项目进行中的事项“{through}”）",
                     f"named (line {item.get('position')}), through the item in progress \"{through}\"")
        return t(f"会列出（第 {item.get('position')} 条）", f"named (line {item.get('position')})")
    reason = item.get("reason")
    if reason == "outranked":
        text = t("不会列出：更相关的已批准条目占满名额", "not named: better-matching approved entries take the places")
    elif reason == "newer_same_topic":
        text = t("不会列出：改为列出同主题较新的条目", "not named: a newer entry on the same topic is named instead")
    else:
        text = t("不会列出：重合太弱（共有的词太少，或这些词别的条目也有）",
                 "not named: the overlap is too weak (too few shared words, or words other entries have too)")
    if item.get("open_items") == "not_checked":
        text += t("；在项目里，hook 还会对照该项目进行中的事项，这里未核对",
                  "; in a project, the hook also matches that project's items in progress, not checked here")
    return text


def summary(result: Mapping[str, Any]) -> str:
    """One descriptive sentence: where the entry would show up and what it relates to."""
    if result.get("error"):
        return t("影响预览不可用", "impact preview unavailable")
    parts = [t("批准后", "Once approved: ") + _brief_phrase(result.get("brief") or {})]
    prompts = (result.get("prompts") or {}).get("items") or []
    listed = sorted((item for item in prompts if item.get("listed")), key=lambda item: bool(item.get("open_item")))
    if listed:
        said = _clean(listed[0].get("prompt"), 60)
        if listed[0].get("open_item"):
            parts.append(t(f"提到“{said}”时会经由本项目进行中的事项被提问 hook 列出",
                           f"the prompt hook names it for a prompt like \"{said}\", through an item in progress"))
        else:
            parts.append(t(f"提到“{said}”时会被提问 hook 列出",
                           f"the prompt hook names it for a prompt like \"{said}\""))
    elif prompts:
        parts.append(t("代表性提问都不会让提问 hook 列出它", "none of the sample prompts makes the prompt hook name it"))
    related = result.get("related") or {}
    if related.get("replaces"):
        parts.append(t(f"会取代 {related['replaces'].get('id')}", f"it would replace {related['replaces'].get('id')}"))
    if related.get("keeps_alongside"):
        other = related["keeps_alongside"].get("id")
        parts.append(t(f"与 {other} 问题相同、建议并存", f"same question as {other}, kept alongside"))
    for ref in related.get("same_question") or []:
        parts.append(t(f"与 {ref['id']} 问题相同、选择不同", f"same question as {ref['id']} with another choice"))
    if related.get("similar"):
        ids = ", ".join(ref["id"] for ref in related["similar"])
        parts.append(t(f"与 {ids} 相似", f"similar to {ids}"))
    return t("；".join(parts) + "。", "; ".join(parts) + ".")


def lines(result: Mapping[str, Any] | None) -> list[str]:
    """The preview as display lines ([] for None). Text is already one cleaned line each."""
    if not result:
        return []
    head = t("影响预览（假设批准；只读模拟，未写入任何内容）：",
             "impact preview (if approved; a read-only simulation, nothing is written):")
    if result.get("error"):
        return [head, "  " + t(f"不可用（{result.get('detail') or '?'}）",
                               f"unavailable ({result.get('detail') or '?'})")]
    out = [head]
    brief = result.get("brief") or {}
    out.append("  " + t("简报：", "brief: ") + _brief_phrase(brief))
    if brief.get("outcome") == "displaces":
        gone = brief.get("displaced") or {}
        out.append("    " + t("被挤掉：", "pushed out: ") + f"{gone.get('id')} {gone.get('title')}")
    for ref in brief.get("ahead") or []:
        why = _WHY.get(ref.get("why"), (ref.get("why"), ref.get("why")))
        out.append("    " + t(f"排在前面（{why[0]}）：", f"ranked ahead ({why[1]}): ") + f"{ref['id']} {ref['title']}")
    prompts = result.get("prompts") or {}
    out.append("  " + t("提问 hook：", "prompt hook:"))
    if prompts.get("reason") == "not_eligible":
        out.append("    " + t("不会列出：不符合提问 hook 的收录条件", "not named: it does not qualify for the hook"))
    for item in prompts.get("items") or []:
        source = _FROM.get(item.get("from"), (item.get("from"), item.get("from")))
        out.append(f"    \"{item.get('prompt')}\"" + t(f"（{source[0]}）", f" ({source[1]})")
                   + " -> " + _prompt_result(item))
        for ref in item.get("ahead") or []:
            out.append("      " + t("排在前面：", "listed ahead: ") + f"{ref['kind']} {ref['id']} {ref['title']}")
        for ref in item.get("instead") or []:
            out.append("      " + t("列出的是：", "named instead: ") + f"{ref['kind']} {ref['id']} {ref['title']}")
    if prompts.get("compared_with") == "global_entries":
        out.append("    " + t("（全局条目：这里只与其他全局条目比较；在某个项目里，该项目的条目也参与比较）",
                              "(a global entry: compared with other global entries; in a project, that project's "
                              "entries take part too)"))
    related = result.get("related") or {}
    replaces = related.get("replaces")
    if replaces:
        out.append("  " + t("会取代：", "would replace: ") + f"{replaces.get('id')} {replaces.get('claim') or ''}".rstrip())
    alongside = related.get("keeps_alongside")
    if alongside:
        out.append("  " + t(f"与 {alongside.get('id')} 问题相同、选择不同，{_KEEP_BOTH_ZH}",
                            f"same question as {alongside.get('id')}, another choice: {alongside.get('judged')}; "
                            f"suggested: {alongside.get('suggestion')}"))
    for ref in related.get("same_question") or []:
        line = t(f"问题相同、选择不同：{ref['id']} {ref['title']}（{_state_text(ref['state'])[0]}）",
                 f"same question, another choice: {ref['id']} {ref['title']} ({_state_text(ref['state'])[1]})")
        out.append("  " + line)
        if ref.get("scope_differs"):
            from . import review_cli

            out.append("    " + t(_KEEP_BOTH_ZH, f"judged: {review_cli._KEPT_ALONGSIDE_JUDGED}; "
                                                 f"suggested: {review_cli._KEPT_ALONGSIDE_SUGGESTION}"))
        else:
            out.append("    " + t("批准后两条并存，没有记录哪条取代哪条",
                                  "approving keeps both; nothing records that one replaces the other"))
    for ref in related.get("similar") or []:
        level = (("高度相似", "very similar") if ref.get("level") == "duplicate" else ("相关", "related"))
        state = _state_text(ref["state"])
        out.append("  " + t(f"{level[0]}（{ref['similarity']:.0%}，{state[0]}）：",
                            f"{level[1]} ({ref['similarity']:.0%}, {state[1]}): ") + f"{ref['id']} {ref['title']}")
    out.append("  " + t("结论：", "in short: ") + str(result.get("summary") or ""))
    return out


def _state_text(state: str) -> tuple[str, str]:
    return {
        "approved": ("已批准", "approved"),
        "unreviewed": ("未审核", "unreviewed"),
        "pending": ("待审", "pending"),
        "superseded": ("已被取代", "replaced"),
    }.get(state, (state, state))
