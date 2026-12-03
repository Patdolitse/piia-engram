"""Write-path MCP tools (memory store, playbooks, tool registry)."""
from __future__ import annotations

import json
import re

try:
    from . import mcp_server as S
    from . import version_guard as _version_guard
except ImportError:  # plain-script mode (no package context)
    import mcp_server as S  # type: ignore[no-redef]
    import version_guard as _version_guard  # type: ignore[no-redef]


def _confirmation_detail(content) -> str:
    return json.dumps(content, ensure_ascii=False, indent=2, sort_keys=True)


def _confirmation_required(kind: str, title: str, content) -> str:
    return S._json({
        "status": "confirmation_required",
        "requires_confirmation": True,
        "changed": False,
        "dry_run": True,
        "kind": kind,
        "content_title": title,
        "content_detail": _confirmation_detail(content),
        "instruction": (
            "Show content_title and content_detail to the user. Only call the "
            "write tool again with user_confirmed=true after the user confirms."
        ),
    })


# Insert outcomes that add no row. They are returned to the agent as they are
# (status, rejection_id / existing_id, where, reason), never as "recorded".
_REFUSED_INSERT_STATUSES = frozenset({"rejected_before", "duplicate_retired", "queue_full"})


def _insert_refused(result) -> bool:
    return isinstance(result, dict) and (
        result.get("status") in _REFUSED_INSERT_STATUSES or bool(result.get("error"))
    )


def _is_user_confirmed(value) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


def _pop_supersede_version(content) -> object:
    """Remove ``supersedes_expected_version`` from a payload (never stored); returns it."""
    if isinstance(content, dict):
        return content.pop("supersedes_expected_version", None)
    return None


def _supersede_refusal(kind: str, content, expected) -> dict | None:
    """A proposal that supersedes an existing entry must name that entry's version.

    Returns ``version_required`` / ``version_conflict`` /
    ``supersedes_target_not_found`` (nothing written), or None.
    """
    if not isinstance(content, dict):
        return None
    target = content.get("supersedes")
    if target in (None, ""):
        return None
    if not isinstance(target, str):
        return {"error": "supersedes must be an entry id (string)", "changed": False}
    return S._get_engram().mcp_supersede_guard(
        target, expected, kind=kind,
        example={"supersedes": target, "supersedes_expected_version": None},
        content=content,
    )


def _applies_when_refusal(content) -> dict | None:
    """Refuse a payload whose ``applies_when`` cannot be stored (nothing written), else None."""
    if not isinstance(content, dict):
        return None
    from piia_engram import applies_when as _applies_when

    return _applies_when.prepare(content)


def _guarded_add(kind: str, content: dict, expected, add, *args, **kwargs):
    """Validate and persist a replacement under the shared knowledge lock."""
    def _call():
        from .storage import hold_directory_lock
        with hold_directory_lock(S._get_engram()._knowledge_dir, timeout=30):
            refusal = _supersede_refusal(kind, content, expected)
            if refusal is not None:
                return refusal
            return add(*args, **kwargs)

    return S._locked_engram_call(_call)


def _lesson_confirmation_title(lesson: dict) -> str:
    return f"Lesson: {str(lesson.get('summary', '')).strip()}"


def _decision_confirmation_title(decision: dict) -> str:
    question = str(decision.get("question") or decision.get("title") or "").strip()
    return f"Decision: {question}"


def _playbook_confirmation_title(playbook: dict) -> str:
    return f"Playbook: {str(playbook.get('title', '')).strip()}"


def _overflow_note(result: object) -> str:
    """Suffix for a write reply when the capacity rules moved rows to the overflow archive."""
    if not isinstance(result, dict):
        return ""
    ids = list(result.get("overflow_archived_ids") or [])
    if not ids:
        return ""
    notes = []
    if result.get("placement") == "archived":
        notes.append(" · 待审队列已满：本条已直接放入溢出归档（未删除，可恢复）")
        ids = [archived_id for archived_id in ids if archived_id != result.get("id")]
    placed = {
        item.get("id") for item in result.get("results") or []
        if isinstance(item, dict) and item.get("status") == "archived"
    }
    if placed:
        notes.append(f" · 待审队列已满：{len(placed)} 条新条目已直接放入溢出归档（未删除，可恢复）")
        ids = [archived_id for archived_id in ids if archived_id not in placed]
    if ids:
        notes.append(f" · 容量已满：{len(ids)} 条较早的条目已移入溢出归档（未删除）")
    return "".join(notes)


def _candidate_note(result: object) -> str:
    """Suffix for a write reply when the row was queued as a duplicate candidate."""
    if not isinstance(result, dict) or not isinstance(result.get("duplicate_candidate"), dict):
        return ""
    from piia_engram.dedup_review import candidate_message

    message = candidate_message(result["duplicate_candidate"])
    return " · " + message if message else ""


def _may_echo_stored_titles() -> bool:
    """Whether a reply may quote a stored entry's title to this caller.

    Always when governance is off; with it on, only for the owner tier, like
    every other write reply that echoes stored content.
    """
    try:
        return bool(S._gov_rt.caller_is_owner(S._get_engram().root))
    except Exception:
        return False


def _proposal_note(result: object, kind: str) -> str:
    """Suffix for a write reply when the new row is a proposal to replace an entry.

    Tells the AI what ``tier=staging`` alone does not: the row waits for the
    Owner, which entry it would replace, and that the old one stays in effect
    until then. Text only; the write is already done.
    """
    if not isinstance(result, dict) or result.get("tier") != "staging":
        return ""
    target = result.get("pending_supersedes")
    if not isinstance(target, str) or not target:
        return ""
    from piia_engram.dedup_review import safe_id
    from piia_engram.write_provenance import clean_client_text

    target_id = safe_id(target) or "?"
    title = ""
    if _may_echo_stored_titles():
        try:
            _kind, row = S._get_engram()._find_item_by_id(target)
            if isinstance(row, dict):
                title = clean_client_text(
                    row.get("question") or row.get("title") or row.get("summary") or "", 80)
        except Exception:
            title = ""
    zh_kind, en_kind = ("决策", "decision") if kind == "decision" else ("教训", "lesson")
    zh_title = f"「{title}」" if title else ""
    en_title = f' "{title}"' if title else ""
    return (
        f" · 这是待主人批准的取代提案：批准后它将取代{zh_kind} {target_id}{zh_title}；"
        f"批准前旧{zh_kind}保持有效，请继续按旧{zh_kind}行事。"
        f" / This is a proposal awaiting the Owner's approval: once approved it replaces "
        f"{en_kind} {target_id}{en_title}; until then the old {en_kind} stays in effect."
    )


@S.mcp.tool()
async def memory_store(
    kind: str,
    content_json: str = "",
    source_tool: str = "",
    items_json: str = "",
    project_folder: str = "",
    allow_similar_new: bool = False,
    user_confirmed: bool = False,
) -> str:
    """统一知识写入入口 — 根据 kind 自动路由到 add_lesson / add_decision / add_playbook。
    Unified knowledge write endpoint — routes to add_lesson / add_decision / add_playbook based on kind.

    **Lifecycle: writeback** — 对话中产生值得长期保留的知识时调用。
    Lifecycle: writeback — call when the conversation produces knowledge worth persisting.

    这是 Provider 兼容的统一写入接口。如果你已经明确知道要写 lesson/decision/playbook，
    也可以直接调用对应的专用工具。本工具的优势在于：调用方不需要知道 Engram 内部的分类体系。
    This is a provider-compatible unified write interface. You may also call the specialized
    tools directly. The advantage here: callers don't need to know Engram's internal taxonomy.

    Args:
        kind: 知识类型 — 'lesson' | 'decision' | 'playbook'。批量模式下作为各条目的类型（playbook 不支持批量）。 / Knowledge type; in batch mode, the item type for every item (playbook not supported in batch).
        content_json: 知识内容 JSON 字符串（单条模式必填）。格式因 kind 而异：
            - lesson: {"summary": "...", "detail": "...", "domain": "..."}
            - decision: {"question": "...", "choice": "...", "reasoning": "..."}
            - playbook: {"title": "...", "triggers": "...", "steps_json": "[...]"}
            lesson / decision 可加 "applies_when"：一句话说明这条在什么情况下适用（可选，最多 200 字符）。
            Content JSON string (required in single mode). Schema varies by kind (see above).
            A lesson or decision may add "applies_when": one short sentence saying in which situation it applies (optional, at most 200 characters).
        source_tool: 调用来源工具（可选），如 'claude_code', 'cursor'。 / Source tool (optional).
        items_json: 条目 JSON 数组；给了就走批量写入（一次导入多条 lesson/decision）。 / JSON array of items; when provided, batch-writes multiple lessons/decisions in one call.
        allow_similar_new: 单条 lesson/playbook：内容相似但不相同、确属新条目时设为 true（可选，默认 false）；不能绕过完全相同内容的拒绝。 / Single lesson/playbook: set true when similar but not identical content is genuinely new (optional, default false); it cannot bypass the refusal of identical content.

    取代提案：内容（或批量中的某一条）带 supersedes=<已有条目 ID> 时，必须同时带 supersedes_expected_version=<该条目当前版本>；缺失 → version_required，不匹配 → version_conflict，整次调用零写入。
    Supersede proposals: content (or a batch item) carrying supersedes=<existing id> must also carry supersedes_expected_version=<that entry's current version>; missing -> version_required, mismatch -> version_conflict, and the whole call writes nothing.
    """
    # a4: write-path governance gate
    refusal = S._gov_rt.maybe_refuse_write(S._get_engram().root, tool="memory_store")
    if refusal is not None:
        S._track("memory_store", success=False)
        return refusal

    if not isinstance(kind, str):
        S._track("memory_store", success=False)
        return "kind 必须是字符串。可用: lesson, decision, playbook"
    kind = kind.strip().lower()

    if items_json:
        # Batch path (absorbs the former bulk_add_knowledge tool).
        if kind == "playbook":
            return "批量模式仅支持 lesson / decision，playbook 请逐条写入"
        try:
            items = json.loads(items_json)
        except json.JSONDecodeError:
            return S._json({"error": "items_json must be a valid JSON array"})
        if not isinstance(items, list):
            return S._json({"error": "items_json must be a JSON array"})
        # An agent cannot self-certify trust: strip any tier/approval fields
        # each item smuggled through items_json so the risk-based write gate
        # stays the sole authority over tier (high-risk items -> staging).
        effective_project = project_folder
        for _item in items:
            S.strip_untrusted_trust_fields(_item)
            if effective_project and isinstance(_item, dict):
                _item.setdefault("project_folder", effective_project)
        expected_versions = [_pop_supersede_version(_item) for _item in items]

        def _batch_refusal():
            for index, (_item, expected) in enumerate(zip(items, expected_versions)):
                refusal = _applies_when_refusal(_item) or _supersede_refusal(kind or "lesson", _item, expected)
                if refusal is not None:
                    return {**refusal, "item_index": index}
            return None

        early = _batch_refusal()
        if early is not None:
            return S._json(early)
        if not _is_user_confirmed(user_confirmed):
            return _confirmation_required(
                kind or "lesson",
                f"Batch {kind or 'lesson'} memory write: {len(items)} items",
                items,
            )

        def _batch_write():
            from .storage import hold_directory_lock
            with hold_directory_lock(S._get_engram()._knowledge_dir, timeout=30):
                refusal = _batch_refusal()
                if refusal is not None:
                    return refusal
                return S._get_engram().bulk_add_knowledge(
                    items, item_type=kind or "lesson", source_tool=source_tool,
                )

        result = S._locked_engram_call(_batch_write)
        if isinstance(result, dict) and result.get("error") in (
            "version_required", "version_conflict", "version_invalid",
            "supersedes_target_not_found", "supersedes_target_not_applicable",
        ):
            return S._json(result)
        S._track("memory_store", success=True)
        return S._json(S._gov_rt.maybe_govern_write_ack(
            S._get_engram().root, result, tool="memory_store",
        ))

    try:
        content = json.loads(content_json)
    except (json.JSONDecodeError, TypeError):
        return "content_json 格式错误，应为 JSON 字符串"

    if not isinstance(content, dict):
        return "content_json 应为 JSON 对象（{}），不能是数组或标量"

    # An agent cannot self-certify trust: strip any tier/approval fields it
    # smuggled through content_json so the risk-based write gate is the sole
    # authority over tier (high-risk content -> staging, not verified).
    S.strip_untrusted_trust_fields(content)
    supersede_version = _pop_supersede_version(content)

    if source_tool:
        content["source_tool"] = source_tool
    effective_project = project_folder
    if effective_project:
        S._session.detect_project(effective_project)
        content.setdefault("project_folder", effective_project)

    # Schema validation per kind
    def _str_field(d: dict, key: str) -> str:
        v = d.get(key, "")
        if not isinstance(v, str):
            return ""
        return v.strip()

    if kind == "lesson":
        if not isinstance(content.get("summary"), str):
            return "lesson 的 summary 字段必须是字符串"
        if not _str_field(content, "summary"):
            return "lesson 必须包含非空的 summary 字段"
    elif kind == "decision":
        q = content.get("question") or content.get("title")
        if q is not None and not isinstance(q, str):
            return "decision 的 question/title 字段必须是字符串"
        choice = content.get("choice")
        if choice is not None and not isinstance(choice, str):
            return "decision 的 choice 字段必须是字符串"
        if not _str_field(content, "question") and not _str_field(content, "title"):
            return "decision 必须包含非空的 question（或 title）和 choice 字段"
        if not _str_field(content, "choice"):
            return "decision 必须包含非空的 question（或 title）和 choice 字段"
    elif kind == "playbook":
        if not isinstance(content.get("title"), str):
            return "playbook 的 title 字段必须是字符串"
        if not _str_field(content, "title"):
            return "playbook 必须包含非空的 title 字段"
    elif kind:
        S._track("memory_store", success=False)
        return f"不支持的 kind: {kind}。可用: lesson, decision, playbook"
    else:
        S._track("memory_store", success=False)
        return "kind 不能为空。可用: lesson, decision, playbook"

    early = (_applies_when_refusal(content) if kind in ("lesson", "decision") else None) \
        or _supersede_refusal(kind, content, supersede_version)
    if early is not None:
        return S._json(early)
    if not _is_user_confirmed(user_confirmed):
        if kind == "lesson":
            title = _lesson_confirmation_title(content)
        elif kind == "decision":
            title = _decision_confirmation_title(content)
        else:
            title = _playbook_confirmation_title(content)
        return _confirmation_required(kind, title, content)

    try:
        if kind == "lesson":
            result = _guarded_add(
                kind, content, supersede_version,
                S._get_engram().add_lesson, content, allow_similar_new=allow_similar_new,
            )
            label = content.get("summary", "")[:60]
            S._track("memory_store", success=True)
            if _insert_refused(result):
                return S._json(result)
            if result.get("status") == "duplicate":
                # Dedup-reject echoes the matched stored item — gate it (see add_lesson).
                return S._json(S._gov_rt.maybe_govern_write_ack(S._get_engram().root, result, tool="memory_store"))
            tier = result.get("tier", "staging")
            return (f"[Engram] 教训已记录 · tier={tier} · 可召回: {label}{_overflow_note(result)}"
                    f"{_candidate_note(result)}{_proposal_note(result, 'lesson')}")
        elif kind == "decision":
            result = _guarded_add(kind, content, supersede_version, S._get_engram().add_decision, content)
            label = f"{content.get('question', '')} → {content.get('choice', '')}"[:60]
            S._track("memory_store", success=True)
            if _insert_refused(result):
                return S._json(result)
            if result.get("status") == "duplicate":
                # Dedup-reject echoes the matched stored item — gate it (see add_lesson).
                return S._json(S._gov_rt.maybe_govern_write_ack(S._get_engram().root, result, tool="memory_store"))
            tier = result.get("tier", "staging")
            return (f"[Engram] 决策已记录 · tier={tier} · 可召回: {label}{_overflow_note(result)}"
                    f"{_candidate_note(result)}{_proposal_note(result, 'decision')}")
        else:  # playbook
            result = _guarded_add(
                kind, content, supersede_version,
                S._get_engram().add_playbook, content, allow_similar_new=allow_similar_new,
            )
            label = content.get("title", "")[:60]
            S._track("memory_store", success=True)
            if _insert_refused(result):
                return S._json(result)
            if result.get("status") == "duplicate":
                # v4.19.1: surface the revision/new-entry guidance payload
                # (gated like every write-echo) instead of swallowing it.
                return S._json(S._gov_rt.maybe_govern_write_ack(S._get_engram().root, result, tool="memory_store"))
            tier = result.get("tier", "staging")
            if tier == "staging":
                return (f"[Engram] Playbook 已进待审 · 主人用 engram review 批准后才会使用 / "
                        f"Playbook proposal waits for the Owner's review (engram review): {label}")
            return f"[Engram] Playbook 已记录 · tier={tier} · 可召回: {label}"
    except Exception as exc:
        S._track("memory_store", success=False)
        return S._tool_error(exc, "memory_store 失败")


@S.mcp.tool()
async def add_lesson(
    summary: str,
    detail: str = "",
    domain: str = "",
    source_tool: str = "",
    source_url: str = "",
    project_folder: str = "",
    source_agent: str = "",
    run_id: str = "",
    last_validated_at: str = "",
    allow_similar_new: bool = False,
    user_confirmed: bool = False,
    supersedes: str = "",
    supersedes_expected_version: int | None = None,
    applies_when: str = "",
) -> str:
    """记录单条经验教训（你已经知道要记什么）。 / Record one lesson learned when you already know what to save.

    **Lifecycle: writeback** — 对话中学到可复用的经验时调用。
    Lifecycle: writeback — call when reusable experience is learned during conversation.

    用途：用户明确说出一条踩坑经验或技术发现时调用。
    Purpose: Call when the user explicitly states a lesson, pitfall, or technical finding.

    注意：如果用户给了一段会话摘要让你自动提取，请用 extract_session_insights 而不是本工具。
    Note: If the user gives a session summary for automatic extraction, use extract_session_insights instead.

    Args:
        summary: 教训的一行摘要。 / One-line lesson summary.
        detail: 详细说明（可选）。 / Detailed explanation (optional).
        domain: 技术领域（可选），可填多个，逗号分隔，如 'python,testing'。 / Technical domain (optional); may contain multiple comma-separated labels such as 'python,testing'.
        source_tool: 记录来源工具，如 'claude_code', 'codex'（可选，建议填写）。 / Source tool, such as 'claude_code' or 'codex' (optional but recommended).
        source_url: 如果教训来自外部内容，填写来源 URL（可选）。 / Source URL when the lesson comes from external content (optional).
        source_agent: 产生/校验此条目的 agent 身份（可选，如 'claude_code'，比 source_tool 更细）。 / Agent identity that produced or validated this entry (optional; finer-grained than source_tool).
        run_id: 产生此条目的工作流/会话运行 ID（可选）。 / Workflow/session id that produced this entry (optional).
        last_validated_at: 人/agent 最近确认此条目仍然成立的 ISO-8601 时间（可选）。 / ISO-8601 time this entry was last confirmed to still hold (optional).
        allow_similar_new: 摘要相似但不相同、确属新条目时设为 true：按相关条目写入并互链，而不是作为重复候选进入待审（可选，默认 false）。不能绕过完全相同（规范化后）内容的拒绝；该拒绝会指向已有条目并给出修订方式。 / Set true when a similar but not identical summary is genuinely a NEW fact: it is stored linked as related instead of queued for review as a duplicate candidate (optional, default false). It cannot bypass the refusal of identical content (after normalization); that refusal names the existing entry and how to revise it.
        supersedes: 本条修订的已有 lesson ID（可选）。修订提案总是进入待审，主人批准后旧条目才被取代；被主人钉住的条目只能这样修订。 / ID of the existing lesson this one revises (optional). A revision is always a proposal that waits for the Owner; the old lesson is superseded only on approval. An Owner-pinned lesson can only be revised this way.
        supersedes_expected_version: 填写 supersedes 时必填：旧条目的当前版本号。缺失 → version_required，不匹配 → version_conflict，均零写入。 / Required with supersedes: the old lesson's current version. Missing -> version_required; mismatch -> version_conflict; both write nothing.
        applies_when: 这条经验在什么情况下适用，一句话（可选，最多 200 字符）；只在特定情况下成立的经验请填写。 / In which situation this lesson applies, one short sentence (optional, at most 200 characters); fill it in when the lesson only holds in a particular situation.
    """
    # a4: write-path governance gate
    refusal = S._gov_rt.maybe_refuse_write(S._get_engram().root, tool="add_lesson")
    if refusal is not None:
        S._track("add_lesson", success=False)
        return refusal

    lesson = {"summary": summary}
    if detail:
        lesson["detail"] = detail
    if domain:
        lesson["domain"] = domain
    if source_tool:
        lesson["source_tool"] = source_tool
    if source_url:
        lesson["source_url"] = source_url
    effective_project = project_folder
    if effective_project:
        S._session.detect_project(effective_project)
        lesson["project_folder"] = effective_project
    if supersedes:
        lesson["supersedes"] = supersedes
    if applies_when:
        lesson["applies_when"] = applies_when
    S._attach_provenance(
        lesson, source_agent=source_agent, run_id=run_id,
        last_validated_at=last_validated_at,
    )
    early = _applies_when_refusal(lesson) or _supersede_refusal("lesson", lesson, supersedes_expected_version)
    if early is not None:
        S._track("add_lesson", success=False)
        return S._json(early)
    if not _is_user_confirmed(user_confirmed):
        return _confirmation_required("lesson", _lesson_confirmation_title(lesson), lesson)
    try:
        result = _guarded_add(
            "lesson", lesson, supersedes_expected_version,
            S._get_engram().add_lesson, lesson, allow_similar_new=allow_similar_new,
        )
        S._track("add_lesson", success=True)
        S._beta("knowledge_created", kind="lesson",
              domain=domain[:80] if domain else "",
              source_tool=source_tool[:40] if source_tool else "",
              tier=result.get("tier", "staging") if isinstance(result, dict) else "staging")
    except Exception as exc:
        S._track("add_lesson", success=False)
        return S._tool_error(exc, "添加教训失败")
    if _insert_refused(result):
        return S._json(result)
    if result.get("status") == "duplicate":
        # The dedup-reject payload echoes the MATCHED stored item's
        # ``existing_summary`` (content the caller never supplied) — a low-trust
        # agent could submit a near-duplicate to read back a work/secret lesson.
        # Gate it like any write-echo: owner sees it, lower tiers get a
        # title/body-free confirmation.
        return S._json(S._gov_rt.maybe_govern_write_ack(S._get_engram().root, result, tool="add_lesson"))
    tier = result.get("tier", "staging")
    return (f"[Engram] 教训已记录 · tier={tier} · 可召回: {summary}{_overflow_note(result)}"
            f"{_candidate_note(result)}{_proposal_note(result, 'lesson')}")


@S.mcp.tool()
async def add_decision(
    question: str,
    choice: str,
    reasoning: str = "",
    source_tool: str = "",
    project: str = "",
    project_folder: str = "",
    domain: str = "",
    supersedes: str = "",
    source_agent: str = "",
    run_id: str = "",
    last_validated_at: str = "",
    user_confirmed: bool = False,
    supersedes_expected_version: int | None = None,
    applies_when: str = "",
) -> str:
    """记录单条关键决策（用户明确选了某个方案）。 / Record one key decision when the user explicitly chose an option.

    **Lifecycle: writeback** — 对话中做出明确决策时调用。
    Lifecycle: writeback — call when an explicit decision is made during conversation.

    用途：用户说"我们决定用 X"或"以后都用 Y"时调用。
    Purpose: Call when the user says they decided to use X or will use Y going forward.

    注意：如果用户给了一段会话摘要让你自动提取，请用 extract_session_insights 而不是本工具。
    Note: If the user gives a session summary for automatic extraction, use extract_session_insights instead.

    决策链（Decision Thread）：同一问题改选方案时，新决策是取代旧决策的提案
    （pending_supersedes），在任何审批模式下都等主人用 engram review 批准，批准前旧决策照常使用。
    也可显式传 supersedes 参数指定被取代的旧决策 ID；这同样是提案，主人批准前旧决策照常使用。
    Decision thread: when the same question gets a different choice than a reviewed
    decision, the new one is a proposal to replace it (pending_supersedes) that waits for
    the Owner's engram review in every approval mode; the old one stays in use until then.
    You may also explicitly pass supersedes with the old ID; that is a proposal too, and
    the old decision stays in use until the Owner approves it.

    Args:
        question: 决策的问题，如"数据库选型"。 / Decision question, such as 'database choice'.
        choice: 做出的选择，如"PostgreSQL"。 / Chosen option, such as 'PostgreSQL'.
        reasoning: 选择的理由（可选）。 / Reasoning for the choice (optional).
        source_tool: 记录来源工具，如 'claude_code', 'codex'（可选，建议填写）。 / Source tool, such as 'claude_code' or 'codex' (optional but recommended).
        project: 关联项目（可选）。 / Related project (optional).
        domain: 技术领域（可选），可填多个，逗号分隔，如 'architecture,database'。 / Technical domain (optional); may contain multiple comma-separated labels such as 'architecture,database'.
        supersedes: 本决策提议取代的旧决策 ID（可选）。取代提案总是进入待审，主人批准后旧决策才被取代；只填确实被本决策取代的那一条。 / ID of the old decision this one proposes to replace (optional). A replacement is always a proposal that waits for the Owner; the old decision is superseded only on approval. Name only the decision this one really replaces.
        supersedes_expected_version: 填写 supersedes 时必填：旧决策的当前版本号（读取结果中的 version）。缺失 → version_required，不匹配 → version_conflict，均零写入。 / Required with supersedes: the old decision's current version (version in a read result). Missing -> version_required; mismatch -> version_conflict; both write nothing.
        source_agent: 产生/校验此决策的 agent 身份（可选）。 / Agent identity that produced or validated this decision (optional).
        run_id: 产生此决策的工作流/会话运行 ID（可选）。 / Workflow/session run id that produced this decision (optional).
        last_validated_at: 最近确认此决策仍然成立的 ISO-8601 时间（可选）。 / ISO-8601 time this decision was last confirmed to still hold (optional).
        applies_when: 这条决策在什么情况下适用，一句话（可选，最多 200 字符）；只针对特定情况的决策请填写。 / In which situation this decision applies, one short sentence (optional, at most 200 characters); fill it in when the decision only covers a particular situation.
    """
    # a4: write-path governance gate
    refusal = S._gov_rt.maybe_refuse_write(S._get_engram().root, tool="add_decision")
    if refusal is not None:
        S._track("add_decision", success=False)
        return refusal

    decision = {"question": question, "choice": choice}
    if reasoning:
        decision["reasoning"] = reasoning
    if source_tool:
        decision["source_tool"] = source_tool
    if project:
        decision["project"] = project
    effective_project = project_folder
    if effective_project:
        S._session.detect_project(effective_project)
        decision["project_folder"] = effective_project
    if domain:
        decision["domain"] = domain
    if supersedes:
        decision["supersedes"] = supersedes
    if applies_when:
        decision["applies_when"] = applies_when
    S._attach_provenance(
        decision, source_agent=source_agent, run_id=run_id,
        last_validated_at=last_validated_at,
    )
    early = _applies_when_refusal(decision) or _supersede_refusal("decision", decision, supersedes_expected_version)
    if early is not None:
        S._track("add_decision", success=False)
        return S._json(early)
    if not _is_user_confirmed(user_confirmed):
        return _confirmation_required("decision", _decision_confirmation_title(decision), decision)
    try:
        result = _guarded_add("decision", decision, supersedes_expected_version,
                              S._get_engram().add_decision, decision)
        S._track("add_decision", success=True)
        S._beta("knowledge_created", kind="decision",
              domain=domain[:80] if domain else "",
              source_tool=source_tool[:40] if source_tool else "",
              tier=result.get("tier", "staging") if isinstance(result, dict) else "staging")
    except Exception as exc:
        S._track("add_decision", success=False)
        return S._tool_error(exc, "添加决策失败")
    if _insert_refused(result):
        return S._json(result)
    if result.get("status") == "duplicate":
        # Dedup-reject echoes the matched stored decision's ``existing_title`` —
        # gate it like any write-echo (see add_lesson).
        return S._json(S._gov_rt.maybe_govern_write_ack(S._get_engram().root, result, tool="add_decision"))
    tier = result.get("tier", "staging")
    return (f"[Engram] 决策已记录 · tier={tier} · 可召回: {question} → {choice}{_overflow_note(result)}"
            f"{_candidate_note(result)}{_proposal_note(result, 'decision')}")


@S.mcp.tool()
async def add_playbook(
    title: str,
    triggers: str,
    steps_json: str = "[]",
    required_tools_json: str = "[]",
    tool_refs: str = "",
    description: str = "",
    domain: str = "",
    preconditions: str = "",
    pitfalls: str = "",
    outcome: str = "",
    source_tool: str = "",
    scope_type: str = "global",
    project_folder: str = "",
    source_agent: str = "",
    run_id: str = "",
    last_validated_at: str = "",
    allow_similar_new: bool = False,
    user_confirmed: bool = False,
    supersedes: str = "",
    supersedes_expected_version: int | None = None,
) -> str:
    """记录操作手册（Playbook）— 结构化的多步骤流程。 / Record an operational playbook — a structured multi-step procedure.

    用途：完成一个多步骤操作流程后（如发布到 Registry、上架应用等），将步骤和经验记录为 Playbook，
    方便日后调取复用，避免重复摸索。
    Purpose: After completing a multi-step operational process (publishing to a registry, app deployment, etc.),
    record the steps as a Playbook for future retrieval.

    每条 Playbook 独立存储为单个文件，通过 triggers（记忆点关键词）快速调取。
    Each Playbook is stored as an individual file, quickly retrievable via trigger keywords.

    经 MCP 写入的 Playbook 一律进入待审（任何审批模式），主人用 engram review 批准后才会被使用。
    A playbook written over MCP always waits in the review queue (every approval mode); it is used
    only after the Owner approves it with engram review.

    Args:
        title: 流程名称，如 'MCP Registry 发布流程'。 / Playbook name, e.g., 'MCP Registry publish workflow'.
        triggers: 记忆点关键词，逗号分隔，如 '发布,registry,上架'。 / Trigger keywords (comma-separated) for quick retrieval.
        steps_json: 步骤 JSON 数组，每个元素含 order/action/detail。 / Steps as a JSON array, each with order/action/detail.
        required_tools_json: 工具依赖 JSON 数组（可选），只声明工具名/用途，不写本机路径。 / Tool dependencies JSON array (optional); declares names/purposes, not local paths.
        tool_refs: 简写工具名，逗号分隔（可选）。 / Shorthand tool names, comma-separated (optional).
        description: 流程概述（可选）。 / Brief description (optional).
        domain: 技术领域，逗号分隔（可选）。 / Domain labels, comma-separated (optional).
        preconditions: 前提条件，逗号分隔（可选）。 / Preconditions, comma-separated (optional).
        pitfalls: 常见陷阱，逗号分隔（可选）。 / Common pitfalls, comma-separated (optional).
        outcome: 预期结果（可选）。 / Expected outcome (optional).
        source_tool: 来源工具（可选）。 / Source tool (optional).
        allow_similar_new: 标题相似但不相同、确属另一份手册时设为 true，写入新条目（可选，默认 false）。不能绕过标题完全相同的拒绝；该拒绝会指向已有手册并给出修订方式。 / Set true when a similar but not identical title is genuinely a DIFFERENT playbook, to store it as a new entry (optional, default false). It cannot bypass the refusal of an identical title; that refusal names the existing playbook and how to revise it.
        supersedes: 本手册修订的已有 playbook ID（可选）。修订提案总是进入待审，主人批准后旧手册才归档；被主人钉住的手册只能这样修订。 / ID of the existing playbook this one revises (optional). A revision is always a proposal that waits for the Owner; the old playbook is retired only on approval. An Owner-pinned playbook can only be revised this way.
        supersedes_expected_version: 填写 supersedes 时必填：旧手册的当前版本号。缺失 → version_required，不匹配 → version_conflict，均零写入。 / Required with supersedes: the old playbook's current version. Missing -> version_required; mismatch -> version_conflict; both write nothing.
    """
    # a4: write-path governance gate
    refusal = S._gov_rt.maybe_refuse_write(S._get_engram().root, tool="add_playbook")
    if refusal is not None:
        S._track("add_playbook", success=False)
        return refusal

    playbook: dict = {"title": title}
    playbook["triggers"] = [t.strip() for t in triggers.split(",") if t.strip()]
    try:
        steps = json.loads(steps_json)
        if isinstance(steps, list):
            playbook["steps"] = steps
    except json.JSONDecodeError:
        return "steps_json 格式错误，需要有效的 JSON 数组"
    if required_tools_json and required_tools_json != "[]":
        try:
            required_tools = json.loads(required_tools_json)
            if not isinstance(required_tools, list):
                return "required_tools_json 格式错误，需要有效的 JSON 数组"
            playbook["required_tools"] = required_tools
        except json.JSONDecodeError:
            return "required_tools_json 格式错误，需要有效的 JSON 数组"
    if tool_refs:
        playbook["tool_refs"] = [t.strip() for t in re.split(r"[\n,;，、；]+", tool_refs) if t.strip()]
    if description:
        playbook["description"] = description
    if domain:
        playbook["domain"] = domain
    if preconditions:
        playbook["preconditions"] = [p.strip() for p in preconditions.split(",") if p.strip()]
    if pitfalls:
        playbook["pitfalls"] = [p.strip() for p in pitfalls.split(",") if p.strip()]
    if outcome:
        playbook["outcome"] = outcome
    if source_tool:
        playbook["source_tool"] = source_tool
    if project_folder:
        S._session.detect_project(project_folder)
    effective_project = project_folder or S._session.project_folder
    scope_type = (scope_type or "global").strip().lower()
    if scope_type == "project" or project_folder:
        if not effective_project:
            return "project scope requires project_folder"
        playbook["scope_type"] = "project"
        playbook["project_folder"] = effective_project
    else:
        playbook["scope_type"] = "global"
    if supersedes:
        playbook["supersedes"] = supersedes
    S._attach_provenance(
        playbook, source_agent=source_agent, run_id=run_id,
        last_validated_at=last_validated_at,
    )
    early = _supersede_refusal("playbook", playbook, supersedes_expected_version)
    if early is not None:
        S._track("add_playbook", success=False)
        return S._json(early)
    if not _is_user_confirmed(user_confirmed):
        return _confirmation_required("playbook", _playbook_confirmation_title(playbook), playbook)
    try:
        result = _guarded_add(
            "playbook", playbook, supersedes_expected_version,
            S._get_engram().add_playbook, playbook, allow_similar_new=allow_similar_new,
        )
        S._track("add_playbook", success=True)
    except Exception as exc:
        S._track("add_playbook", success=False)
        return S._tool_error(exc, "添加 Playbook 失败")
    if _insert_refused(result):
        return S._json(result)
    if result.get("status") == "duplicate":
        # Dedup-reject echoes the matched stored playbook's ``existing_title`` —
        # gate it like any write-echo (see add_lesson).
        return S._json(S._gov_rt.maybe_govern_write_ack(S._get_engram().root, result, tool="add_playbook"))
    if result.get("error") or result.get("status") in ("rejected_before", "duplicate_retired", "queue_full"):
        return S._json(result)
    if result.get("tier") == "staging":
        payload = {
            "status": "pending", "id": result.get("id"), "tier": "staging",
            "message": "Playbook proposal saved in the review queue; it is used only after the Owner "
                       "approves it with engram review.",
        }
        if result.get("pending_supersedes"):
            payload["pending_supersedes"] = result.get("pending_supersedes")
        return S._json(payload)
    tier = result.get("tier", "staging")
    return f"[Engram] Playbook 已记录 · tier={tier} · 可召回: {title} (triggers: {triggers})"


# ---------------------------------------------------------------------------
# Playbook usage-policy header (task #16: passive-reference semantic)
#
# Every playbook returned by an MCP tool carries a ``usage_policy`` field
# instructing any consuming AI to treat it as a passive reference, NOT an
# execution command.  This embeds the user's "decision ∈ user / execution ∈
# AI" operating model into the data format so it travels with the playbook
# across tools.  The field is injected in the MCP layer (not the core) so
# the stored data stays clean.
# ---------------------------------------------------------------------------

_PLAYBOOK_USAGE_POLICY = (
    "本 playbook 是被动参考资料——取用后须先与用户确认方案再逐步执行，"
    "不得自动驱动决策或一键跑完全部步骤。\n"
    "This playbook is a passive reference — after retrieval, confirm the "
    "plan with the user before proceeding step by step. Do not auto-drive "
    "decisions or execute all steps at once."
)

_EXECUTION_USAGE_POLICY = (
    "本执行计划需要逐步确认——每完成一步，须与用户核实结果再执行下一步，"
    "不得跳步或一键全部执行。\n"
    "This execution plan requires step-by-step confirmation. After each "
    "step, verify the result with the user before proceeding. Do not skip "
    "steps or execute all at once."
)


def _playbook_update_proposal(playbook_id: str, updates: dict) -> str:
    """An update of an approved playbook is a new pending row holding the full
    merged content (a fresh server-side id); the approved row is untouched."""
    eng = S._get_engram()
    result = S._locked_engram_call(eng.propose_playbook_update, playbook_id, updates)
    S._track("manage_playbook", success=not result.get("error"))
    return S._json(result)


def _mark_pending_playbook(item):
    """A pending playbook in a listing carries the same marks as search's pending group."""
    from piia_engram import recall_policy as _recall_policy

    if (
        isinstance(item, dict)
        and not item.get("governance_withheld")
        and _recall_policy.classify(item).state == _recall_policy.PENDING
    ):
        item.update(_recall_policy.mark_pending(item))
        item["note"] = "pending review: not executable until the Owner approves it (engram review)"
    return item


def _inject_usage_policy(item, policy=_PLAYBOOK_USAGE_POLICY):
    """Add ``usage_policy`` to a playbook / execution-plan dict.

    Skips governance-withheld stubs (``governance_withheld: True``) and
    non-dict values so callers can apply it unconditionally.
    """
    if isinstance(item, dict) and not item.get("governance_withheld"):
        item["usage_policy"] = policy
    return item


@S.mcp.tool()
async def get_playbooks(
    domain: str = "",
    limit: int = 20,
    project_folder: str = "",
    mode: str = "list",
    playbook_id: str = "",
    confirm_cross_project: bool = False,
    status: str = "all",
    scope_type: str = "all",
    include_content: bool = False,
) -> str:
    """Playbook 统一读取入口：列表 / 单条 / 最近使用 / 管理视图。 / Unified Playbook reader: list, single item, recently used, or management view.

    用途：浏览已记录的操作流程；按 ID 调取单条手册详细步骤；冷启动时浮现最近用过的流程；
    或查看含归档/删除元数据的管理视图。
    Purpose: Browse recorded procedures; fetch one playbook's full steps by ID; surface
    recently used playbooks at session start; or inspect the management view with
    archived/deleted metadata.

    Args:
        domain: 按领域筛选（mode=list，可选）。 / Filter by domain (mode=list, optional).
        limit: 返回条数上限（默认 20；mode=recent 建议传 5，mode=management 建议传 100）。 / Max items (default 20; suggest 5 for recent, 100 for management).
        project_folder: 项目目录（可选）。 / Project folder (optional).
        mode: list（列表，默认）| get（单条）| recent（最近使用）| management（管理视图）。 / list (default) | get | recent | management.
        playbook_id: Playbook ID（mode=get 必填；默认 mode 下传入则自动按 get 处理）。 / Playbook ID (required for mode=get; implies get when passed with default mode).
        confirm_cross_project: 跨项目读取确认（mode=get）。 / Cross-project read confirmation (mode=get).
        status: 状态筛选 all/active/archived/deleted（mode=management）。 / Status filter (mode=management).
        scope_type: 范围筛选 all/global/project（mode=management）。 / Scope filter (mode=management).
        include_content: 管理视图是否含正文（mode=management）。 / Include full content in management view.
    """
    # 隐式升级：默认 mode 下给了 playbook_id 就按单条读取处理。
    if playbook_id and mode == "list":
        mode = "get"
    if mode not in ("list", "get", "recent", "management"):
        return (
            f"未知 mode: {mode}。可用: list / get / recent / management。 "
            f"/ Unknown mode: {mode}. Available: list / get / recent / management."
        )
    if mode == "get":
        if not playbook_id:
            return "mode=get 需要提供 playbook_id。 / mode=get requires playbook_id."
        try:
            if project_folder:
                S._session.detect_project(project_folder)
            effective_project = project_folder or S._session.project_folder or None
            result = S._get_engram().get_playbook(
                playbook_id,
                _update_access=S._gov_rt.caller_is_owner(S._get_engram().root),
                project_folder=effective_project,
                confirm_cross_project=confirm_cross_project,
            )
            result = S._gov_rt.maybe_govern_one(S._get_engram().root, result, tool="get_playbooks")
            S._track("get_playbooks", success=True)
        except Exception as exc:
            S._track("get_playbooks", success=False)
            return S._tool_error(exc, "获取 Playbook 失败")
        if result.get("error"):
            return S._json(result)
        _inject_usage_policy(result)
        _mark_pending_playbook(result)
        return S._json(result)
    if mode == "recent":
        try:
            if project_folder:
                S._session.detect_project(project_folder)
            effective_project = project_folder or S._session.project_folder or None
            result = S._get_engram().get_recent_playbooks(limit=limit, project_folder=effective_project)
            result = S._gov_rt.maybe_govern_list(
                S._get_engram().root, result, tool="get_playbooks"
            )
            S._track("get_playbooks", success=True)
        except Exception as exc:
            S._track("get_playbooks", success=False)
            return S._tool_error(exc, "获取近期 Playbook 失败")
        if not result:
            return "尚无最近使用的 Playbook。 / No recently used Playbooks."
        for item in result:
            _inject_usage_policy(item)
        return S._json(result)
    if mode == "management":
        try:
            result = S._get_engram().list_playbooks_for_management(
                status=status,
                project_folder=project_folder or None,
                scope_type=scope_type,
                include_content=include_content,
                limit=limit,
            )
            S._track("get_playbooks", success=True)
        except Exception as exc:
            S._track("get_playbooks", success=False)
            return S._tool_error(exc, "List Playbooks for management failed")
        result = S._gov_rt.maybe_govern_owner_only(
            S._get_engram().root, result, tool="get_playbooks"
        )
        if isinstance(result, dict) and isinstance(result.get("items"), list):
            for item in result["items"]:
                _mark_pending_playbook(item)
        return S._json(result)
    try:
        if project_folder:
            S._session.detect_project(project_folder)
        effective_project = project_folder or S._session.project_folder or None
        result = S._get_engram().get_playbooks(
            domain=domain or None, limit=limit,
            project_folder=effective_project,
            _update_access=S._gov_rt.caller_is_owner(S._get_engram().root),
        )
        result = S._gov_rt.maybe_govern_list(S._get_engram().root, result, tool="get_playbooks")
        S._track("get_playbooks", success=True)
    except Exception as exc:
        S._track("get_playbooks", success=False)
        return S._tool_error(exc, "获取 Playbooks 失败")
    if not result:
        return "尚无已保存的 Playbook。"
    for item in result:
        _inject_usage_policy(item)
        _mark_pending_playbook(item)
    return S._json(result)


@S.mcp.tool()
async def manage_playbook(
    action: str,
    playbook_id: str,
    title: str = "",
    triggers: str = "",
    steps_json: str = "",
    required_tools_json: str = "",
    tool_refs: str = "",
    description: str = "",
    domain: str = "",
    preconditions: str = "",
    pitfalls: str = "",
    outcome: str = "",
    status: str = "",
    reason: str = "",
    dry_run: bool = True,
    confirm: bool = False,
    expected_version: int | None = None,
) -> str:
    """Playbook 统一管理入口：更新 / 归档 / 删除 / 恢复。 / Unified Playbook management: update, archive, delete, restore.

    用途：修正补充手册内容（update）、标记过时（archive）、确认后软删除（delete）、
    恢复归档或已删手册（restore）。
    Purpose: Correct or enrich a playbook (update), mark outdated (archive),
    soft-delete after confirmation (delete), or restore (restore).

    update 只传需要更新的字段，未传字段保持不变，版本号自动递增。
    delete/restore 默认 dry_run=True 预览，需 confirm=True 才真正执行。
    For update, pass only the fields to change; version auto-increments.
    delete/restore default to dry_run=True preview and require confirm=True.

    被主人钉住的条目经 MCP 只读：返回 pinned_entry（零写入）并给出用 supersedes 提交修订提案的方式。
    An Owner-pinned entry is read-only over MCP: the reply is pinned_entry (nothing written) with how to submit a supersedes revision proposal instead.

    待审（pending）playbook 的 archive / delete / restore 由主人在本地 engram review 决定：返回 local_review_only，零写入。
    Archiving, deleting or restoring a pending playbook is the Owner's local engram review: the reply is local_review_only (nothing written).

    Args:
        action: update | archive | delete | restore。
        playbook_id: 目标 Playbook ID。 / Target Playbook ID.
        title: 新标题（update，可选）。 / New title (update, optional).
        triggers: 新触发词，逗号分隔（update，可选）。 / New trigger keywords, comma-separated (update, optional).
        steps_json: 新步骤 JSON 数组（update，可选）。 / New steps as a JSON array (update, optional).
        required_tools_json: 新工具依赖 JSON 数组（update，可选），只声明工具名/用途。 / New tool dependencies JSON array (update, optional).
        tool_refs: 新简写工具名，逗号分隔（update，可选）。 / New shorthand tool names, comma-separated (update, optional).
        description: 新描述（update，可选）。 / New description (update, optional).
        domain: 新领域（update，可选）。 / New domain (update, optional).
        preconditions: 新前提条件，逗号分隔（update，可选）。 / New preconditions, comma-separated (update, optional).
        pitfalls: 新陷阱，逗号分隔（update，可选）。 / New pitfalls, comma-separated (update, optional).
        outcome: 新预期结果（update，可选）。 / New expected outcome (update, optional).
        status: 新状态，如 active/outdated/staging（update，可选）。 / New status (update, optional).
        reason: 删除原因（delete，可选）。 / Deletion reason (delete, optional).
        dry_run: 预览不落盘（delete/restore，默认 True）。 / Preview without writing (delete/restore, default True).
        confirm: 确认执行（delete/restore，必须显式 True）。 / Explicit confirmation (delete/restore).
        expected_version: update / archive 以及真正执行的 delete / restore 必填：读取结果中的当前版本号。缺失 → version_required，不匹配 → version_conflict，均零改动；预览不需要。 / Required for update, archive and an executing delete / restore: the current version from a read result. Missing -> version_required; mismatch -> version_conflict; both change nothing. Previews need none.
    """
    # a4: write-path governance gate — must run unconditionally BEFORE action
    # validation so a low-trust caller gets a governance refusal, never an
    # "unknown action" hint (writer-spy matrix).
    refusal = S._gov_rt.maybe_refuse_write(S._get_engram().root, tool="manage_playbook")
    if refusal is not None:
        S._track("manage_playbook", success=False)
        return refusal

    action = action.strip().lower()
    _strict = S._gov_rt._strict_mode
    if _strict.approval_strict(S._get_engram().root):
        if action in ("archive", "delete", "restore"):
            return _strict.refuse(S._get_engram().root, tool="manage_playbook", detail=f"action={action}")
        if action == "update" and status:
            return _strict.refuse(S._get_engram().root, tool="manage_playbook", detail="field: status")

    def _version_refusal(*, proposal: bool = False) -> dict | None:
        writes = action in ("update", "archive") or (
            action in ("delete", "restore") and not dry_run and confirm
        )
        if not writes:
            return None
        example = {"action": action, "playbook_id": playbook_id, "expected_version": None}
        if action in ("delete", "restore"):
            example.update(dry_run=False, confirm=True)
        # A strict update is a proposal (a new pending row): allowed for a
        # pinned playbook too. Every direct change of a pinned one is refused.
        return S._get_engram().mcp_existing_write_guard(
            playbook_id, expected_version, example=example, allow_pinned=proposal,
        )

    version_value = _version_guard.normalized(expected_version)

    def _guarded(call, *args, **kwargs):
        def _run():
            refusal = _version_refusal()
            if refusal is not None:
                return refusal
            return call(*args, **kwargs)

        return S._locked_engram_call(_run)
    if action == "update":
        updates: dict = {}
        if title:
            updates["title"] = title
        if triggers:
            updates["triggers"] = [t.strip() for t in triggers.split(",") if t.strip()]
        if steps_json:
            try:
                steps = json.loads(steps_json)
                if isinstance(steps, list):
                    updates["steps"] = steps
            except json.JSONDecodeError:
                return "steps_json 格式错误，需要有效的 JSON 数组"
        if required_tools_json:
            try:
                required_tools = json.loads(required_tools_json)
                if not isinstance(required_tools, list):
                    return "required_tools_json 格式错误，需要有效的 JSON 数组"
                updates["required_tools"] = required_tools
            except json.JSONDecodeError:
                return "required_tools_json 格式错误，需要有效的 JSON 数组"
        if tool_refs:
            updates["tool_refs"] = [t.strip() for t in re.split(r"[\n,;，、；]+", tool_refs) if t.strip()]
        if description:
            updates["description"] = description
        if domain:
            updates["domain"] = domain
        if preconditions:
            updates["preconditions"] = [p.strip() for p in preconditions.split(",") if p.strip()]
        if pitfalls:
            updates["pitfalls"] = [p.strip() for p in pitfalls.split(",") if p.strip()]
        if outcome:
            updates["outcome"] = outcome
        if status:
            updates["status"] = status
        if not updates:
            return "未提供任何更新字段。 / No update fields provided."
        if _strict.approval_strict(S._get_engram().root):
            refusal = S._locked_engram_call(lambda: _version_refusal(proposal=True))
            if refusal is not None:
                return S._json(refusal)
            return _playbook_update_proposal(playbook_id, updates)
        # Outside strict too, an AI's rewrite of an approved playbook's content
        # is a pending proposal; the approved version stays in use until the
        # Owner approves the new one. A status change stays a direct edit.
        from piia_engram.playbooks import _PLAYBOOK_CONTENT_FIELDS

        content_keys = set(updates) & _PLAYBOOK_CONTENT_FIELDS
        current = S._get_engram()._read_playbook_by_id(playbook_id)
        if content_keys and current is not None and not S._get_engram().is_pending_playbook(current):
            if "status" in updates:
                return S._json({
                    "error": "mixed_update",
                    "changed": False,
                    "message": "A content change of an approved playbook is a proposal and a status change "
                               "is a direct edit; send them as two calls.",
                })
            refusal = S._locked_engram_call(lambda: _version_refusal(proposal=True))
            if refusal is not None:
                return S._json(refusal)
            return _playbook_update_proposal(playbook_id, updates)
        try:
            result = _guarded(S._get_engram().update_playbook, playbook_id, updates,
                              expected_version=version_value)
            S._track("manage_playbook", success=True)
        except Exception as exc:
            S._track("manage_playbook", success=False)
            return S._tool_error(exc, "更新 Playbook 失败")
        if result.get("error"):
            return S._json(result)
        # The ack echoes the stored title when the caller omitted the title arg —
        # gate so a low-trust caller can't read a secret title back (round-16).
        ack = f"Playbook 已更新: {result.get('title', playbook_id)} (v{result.get('version', '?')})"
        return S._gov_rt.maybe_govern_write_ack(S._get_engram().root, ack, tool="manage_playbook")
    if action == "archive":
        try:
            result = _guarded(S._get_engram().archive_playbook, playbook_id, expected_version=version_value)
            S._track("manage_playbook", success=True)
        except Exception as exc:
            S._track("manage_playbook", success=False)
            return S._tool_error(exc, "归档 Playbook 失败")
        if result.get("error"):
            return S._json(result)
        ack = f"Playbook archived: {playbook_id}"
        return S._gov_rt.maybe_govern_write_ack(S._get_engram().root, ack, tool="manage_playbook")
    if action == "delete":
        try:
            result = _guarded(
                S._get_engram().delete_playbook,
                playbook_id=playbook_id,
                reason=reason,
                dry_run=dry_run,
                confirm=confirm,
                expected_version=version_value if (not dry_run and confirm) else None,
            )
            S._track("manage_playbook", success=True)
        except Exception as exc:
            S._track("manage_playbook", success=False)
            return S._tool_error(exc, "Delete Playbook failed")
        if result.get("error"):
            return S._json(result)
        result = S._gov_rt.maybe_govern_write_ack(
            S._get_engram().root, result, tool="manage_playbook"
        )
        return S._json(result)
    if action == "restore":
        try:
            result = _guarded(
                S._get_engram().restore_playbook,
                playbook_id=playbook_id,
                dry_run=dry_run,
                confirm=confirm,
                expected_version=version_value if (not dry_run and confirm) else None,
            )
            S._track("manage_playbook", success=True)
        except Exception as exc:
            S._track("manage_playbook", success=False)
            return S._tool_error(exc, "Restore Playbook failed")
        if result.get("error"):
            return S._json(result)
        result = S._gov_rt.maybe_govern_write_ack(
            S._get_engram().root, result, tool="manage_playbook"
        )
        return S._json(result)
    return (
        f"未知 action: {action}。可用: update / archive / delete / restore。 "
        f"/ Unknown action: {action}. Available: update / archive / delete / restore."
    )


@S.mcp.tool()
async def playbook_execution(
    action: str,
    playbook_id: str,
    params_json: str = "{}",
    project_folder: str = "",
    confirm_cross_project: bool = False,
    step_order: int = 0,
    step_status: str = "",
    notes: str = "",
) -> str:
    """Playbook 执行统一入口：准备计划 / 更新步骤 / 查看状态。 / Unified Playbook execution: prepare a plan, update a step, or check status.

    用途："按上次流程来" — prepare 调取 Playbook 替换参数生成被动参考计划；
    update_step 逐步标记完成情况；status 查看步骤状态与结果汇总。
    AI 逐步确认执行，不自动运行。
    Purpose: "Use the previous procedure" — prepare fetches a Playbook, substitutes
    parameters, and returns a passive step plan; update_step tracks per-step progress;
    status returns the step rollup. AI confirms each step; no auto-execution.

    Owner/export surface: prepare writes an execution-plan file and is refused for
    non-owner callers when governance is enabled.

    Args:
        action: prepare | update_step | status。
        playbook_id: Playbook ID。 / The Playbook ID.
        params_json: 参数 JSON 对象，替换步骤中的 ${variable}（prepare，可选）。 / Parameters JSON object for ${variable} substitution (prepare, optional).
        project_folder: 项目目录（prepare，可选）。 / Project folder (prepare, optional).
        confirm_cross_project: 跨项目确认（prepare）。 / Cross-project confirmation (prepare).
        step_order: 步骤序号（update_step）。 / Step order number (update_step).
        step_status: "completed" | "skipped" | "failed"（update_step）。
        notes: 可选备注，如失败原因（update_step）。 / Optional note, e.g. failure reason (update_step).
    """
    # a4: write-path governance gate — must run unconditionally BEFORE action
    # validation so a low-trust caller gets a governance refusal, never an
    # "unknown action" hint (writer-spy matrix).
    refusal = S._gov_rt.maybe_refuse_write(S._get_engram().root, tool="playbook_execution")
    if refusal is not None:
        S._track("playbook_execution", success=False)
        return refusal

    action = action.strip().lower()
    if action == "prepare":
        params = {}
        if params_json and params_json != "{}":
            try:
                parsed = json.loads(params_json)
                if isinstance(parsed, dict):
                    params = parsed
            except json.JSONDecodeError:
                return "params_json 格式错误，需要有效的 JSON 对象"
        # prepare is NOT a pure read: core.save_execution_plan PERSISTS the
        # (parameter-substituted) step bodies to
        # <root>/playbooks/executions/<id>.json BEFORE we could govern the
        # return (Codex round-18 P1). Governing only the return left a
        # secret-bearing file on disk for a non-owner — same two-step exfil as
        # the export tools. Gate BEFORE the writer runs: a non-owner gets a
        # refusal and no execution-plan file is created. Owner proceeds and
        # gets the full plan.
        refusal = S._gov_rt.maybe_refuse_export(S._get_engram().root, tool="playbook_execution")
        if refusal is not None:
            S._track("playbook_execution", success=False)
            return refusal
        try:
            if project_folder:
                S._session.detect_project(project_folder)
            effective_project = project_folder or S._session.project_folder or None
            result = S._locked_engram_call(
                S._get_engram().prepare_playbook_execution,
                playbook_id,
                params=params,
                project_folder=effective_project,
                confirm_cross_project=confirm_cross_project,
            )
            S._track("playbook_execution", success=True)
        except Exception as exc:
            S._track("playbook_execution", success=False)
            return S._tool_error(exc, "准备执行计划失败")
        _inject_usage_policy(result, _EXECUTION_USAGE_POLICY)
        return S._json(result)
    if action == "update_step":
        if step_status not in ("completed", "skipped", "failed"):
            return (
                "step_status 需为 completed / skipped / failed。 "
                "/ step_status must be completed / skipped / failed."
            )
        try:
            result = S._locked_engram_call(
                S._get_engram().update_execution_step,
                playbook_id,
                step_order,
                step_status,
                notes,
            )
            S._track("playbook_execution", success=True)
        except Exception as exc:
            S._track("playbook_execution", success=False)
            return S._tool_error(exc, "更新步骤状态失败")
        return S._json(result)
    if action == "status":
        try:
            result = S._get_engram().get_execution_status(playbook_id)
            S._track_read_safe("playbook_execution", success=True)
        except Exception as exc:
            S._track_read_safe("playbook_execution", success=False)
            return S._tool_error(exc, "查询执行状态失败")
        # Read sibling of prepare: returns the stored playbook title +
        # (substituted) step bodies. Gate owner-only to match, or it re-opens
        # the same bypass (Codex round-16).
        result = S._gov_rt.maybe_govern_owner_only(
            S._get_engram().root, result, tool="playbook_execution"
        )
        _inject_usage_policy(result, _EXECUTION_USAGE_POLICY)
        return S._json(result)
    return (
        f"未知 action: {action}。可用: prepare / update_step / status。 "
        f"/ Unknown action: {action}. Available: prepare / update_step / status."
    )


@S.mcp.tool()
async def register_tool(
    name: str,
    path: str = "",
    category: str = "other",
    version: str = "",
    purpose: str = "",
    install_method: str = "",
    notes: str = "",
    source_tool: str = "",
) -> str:
    """注册本地工具/程序到环境图谱（已存在则更新）。 / Register a local tool or program in the environment registry; updates if it already exists.

    用途：安装、发现或确认某个工具/程序/运行时的位置和版本后调用，让所有 AI 工具都能快速查到。
    Purpose: Call after installing, discovering, or confirming a tool's location and version, so all AI tools can find it.

    写入时机 / When to call:
    - 安装新工具后（pip install, npm install -g, 手动下载等）
    - 发现系统上已有工具的准确路径后
    - 工具版本升级后
    - 发现某些路径不能用时（如 Windows Store stub）更新 notes 警告

    Args:
        name: 工具名称（如 'Python', 'gh', 'wrangler'）。 / Tool name, e.g., 'Python', 'gh', 'wrangler'.
        path: 可执行文件或配置文件的完整路径。 / Full path to executable or config file.
        category: 分类：runtime, cli, library, credential, config, service, other。 / Category.
        version: 版本号。 / Version string.
        purpose: 用途简述。 / Brief description of what this tool is for.
        install_method: 安装方式（pip, npm, manual, system 等）。 / How it was installed.
        notes: 备注（注意事项、陷阱、替代方案等）。 / Notes, caveats, alternatives.
        source_tool: 哪个 AI 工具登记的（如 'claude_code', 'codex'）。 / Which AI tool registered this.
    """
    # a4: write-path governance gate
    refusal = S._gov_rt.maybe_refuse_write(S._get_engram().root, tool="register_tool")
    if refusal is not None:
        return refusal

    tool_entry: dict = {"name": name}
    if path:
        tool_entry["path"] = path
    if category:
        tool_entry["category"] = category
    if version:
        tool_entry["version"] = version
    if purpose:
        tool_entry["purpose"] = purpose
    if install_method:
        tool_entry["install_method"] = install_method
    if notes:
        tool_entry["notes"] = notes
    try:
        result = S._locked_engram_call(
            S._get_engram().register_tool,
            tool_entry,
            registered_by=source_tool,
        )
        S._track("register_tool", success=True)
    except Exception as exc:
        S._track("register_tool", success=False)
        return S._tool_error(exc, "注册工具失败")
    action = result.pop("_action", "registered")
    action_zh = "已更新" if action == "updated" else "已注册"
    return f"工具{action_zh}: {name}" + (f" ({path})" if path else "")


@S.mcp.tool()
async def find_tool(query: str) -> str:
    """搜索已注册的本地工具/程序。 / Search for registered local tools and programs.

    用途：需要查找某个工具的路径、版本或安装方式时调用。避免重复搜索或重新安装已有工具。
    Purpose: Call when you need a tool's path, version, or install method. Prevents re-searching or re-installing.

    Args:
        query: 搜索关键词（名称、分类、用途均可匹配）。 / Search keywords matching name, category, purpose, or path.
    """
    try:
        results = S._get_engram().find_tool(query)
        S._track("find_tool", success=True)
    except Exception as exc:
        S._track("find_tool", success=False)
        return S._tool_error(exc, "搜索工具失败")
    if not results:
        return f"未找到匹配 '{query}' 的工具。"
    return S._json(results)


@S.mcp.tool()
async def list_tools(category: str = "") -> str:
    """列出所有已注册的本地工具/程序。 / List all registered local tools and programs.

    用途：查看当前环境中所有已知的工具、运行时和程序。
    Purpose: View all known tools, runtimes, and programs in the current environment.

    Args:
        category: 按分类筛选（runtime, cli, library, credential, config, service, other），留空列出全部。 / Filter by category; empty lists all.
    """
    try:
        results = S._get_engram().list_tools(category=category or None)
        S._track("list_tools", success=True)
    except Exception as exc:
        S._track("list_tools", success=False)
        return S._tool_error(exc, "列出工具失败")
    if not results:
        return "尚无已注册的工具。"
    return S._json(results)

