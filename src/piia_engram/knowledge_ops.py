"""Cross-type knowledge operations: update/archive/lifecycle/merge/link (KnowledgeOpsMixin)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from . import capacity as _capacity
from . import freshness_anchors as _freshness_anchors
from . import pinning as _pinning
from . import provenance as _provenance
from . import recall_policy as _recall_policy
from . import review_boundary as _review_boundary
from . import version_guard as _version_guard
from . import write_provenance as _write_provenance
from .storage import _now_iso, _read_json, SkipWrite, overflow_batch

_ONBOARD_ACCEPT_HINT = "run `engram onboard-accept <id>` locally"


class KnowledgeOpsMixin:
    """Operations that span lessons, decisions, and playbooks."""

    # ------------------------------------------------------------------
    # Knowledge update / archive / lifecycle / merge / linking
    # ------------------------------------------------------------------

    # v4.19.1: version-lineage fields are generated ONLY by the revision
    # primitive. Callers sending them in an update payload get an explicit
    # rejection (never a silent drop — silence looks like success).
    _LINEAGE_FIELDS: frozenset = frozenset({
        "version", "snapshot_of", "superseded_by", "superseded_at",
        "snapshot_version", "supersedes",
    })

    _REVISION_PRIMITIVE_LINEAGE_ERROR = "lineage_fields_rejected"

    @staticmethod
    def _is_snapshot_record(item: dict) -> bool:
        """True for a superseded history snapshot (immutable by contract)."""
        return item.get("status") == "superseded" or "snapshot_of" in item

    def _reject_update_payload(self, item: dict, updates: dict) -> dict | None:
        """Contract gate for every update entry point: snapshots are not
        targets and caller lineage fields are rejected outright."""
        if self._is_snapshot_record(item):
            return {
                "error": "snapshot_immutable",
                "item_id": item.get("id", ""),
                "message": "history snapshots are immutable; revise the HEAD via update_knowledge or read history via get_knowledge_history",
            }
        smuggled = sorted(self._LINEAGE_FIELDS.intersection(updates))
        if smuggled:
            return {
                "error": self._REVISION_PRIMITIVE_LINEAGE_ERROR,
                "item_id": item.get("id", ""),
                "fields": smuggled,
                "message": "version-lineage fields are generated internally by the revision primitive; resend the update without them",
            }
        return _write_provenance.update_refusal(str(item.get("id", "")), updates)

    def _archived_update_error(self, item_id: str) -> dict | None:
        """The error for an update whose target is only in the overflow archive, else None."""
        _kind, row, where = self._find_lineage_record(item_id)
        if where != "archive" or row is None:
            return None
        if self._is_snapshot_record(row):
            return {
                "error": "snapshot_immutable",
                "item_id": item_id,
                "message": "history snapshots are immutable; revise the HEAD via update_knowledge or read history via get_knowledge_history",
            }
        return {
            "error": "archived",
            "item_id": item_id,
            "hint": "retention restore",
            "message": "this entry is in the overflow archive; restore it before editing",
        }

    def update_knowledge(
        self, item_id: str, updates: dict, expected_version: int | None = None
    ) -> dict:
        """Update a lesson, decision, or playbook by ID (auto-detects type).

        ``expected_version`` is the v4.19 CAS guard: when given, it must equal
        the target's current numeric version or the update fails closed with
        zero semantic writes (``{"error": "version_conflict", ...}``).
        v4.19.1: updating a history snapshot fails with ``snapshot_immutable``;
        lineage fields in ``updates`` fail with ``lineage_fields_rejected``.
        """
        item_type, item = self._find_item_by_id(item_id)
        if item_type is None:
            return self._archived_update_error(item_id) or {"error": f"Item not found: {item_id}"}
        refusal = self._reject_update_payload(item or {}, updates)
        if refusal is not None:
            return refusal
        if item_type == "lesson":
            return self.update_lesson(item_id, updates, expected_version=expected_version)
        if item_type == "playbook":
            return self.update_playbook(item_id, updates, expected_version=expected_version)
        return self.update_decision(item_id, updates, expected_version=expected_version)

    def _commit_version_edge(self, head_id: str, snapshot_id: str) -> bool:
        """Write the ``head supersedes snapshot`` version edge, cycle-safe.

        The star topology (every edge originates at the stable HEAD pointing
        at a strictly older immutable snapshot) makes cycles impossible by
        construction; the DFS here is defense-in-depth against store
        corruption or legacy/anomalous data. Refuses self-edges and any edge
        that would let the snapshot reach the head through existing edges.
        """
        if not head_id or not snapshot_id or head_id == snapshot_id:
            return False
        from .governance_store import RelationStore

        store = RelationStore(self.root)
        adjacency: dict[str, list[str]] = {}
        for edge in store.all_edges():
            adjacency.setdefault(edge["src"], []).append(edge["dst"])
        stack = [snapshot_id]
        seen: set[str] = set()
        while stack:
            node = stack.pop()
            if node == head_id:
                return False
            if node in seen:
                continue
            seen.add(node)
            stack.extend(adjacency.get(node, []))
        added = store.add_relation(head_id, "supersedes", snapshot_id)
        try:
            self._retire_superseded_decision(snapshot_id, head_id)
        except Exception:
            if not (added and self._roll_back_unretired_edge(head_id, snapshot_id)):
                raise
            return False
        if added and self._roll_back_unretired_edge(head_id, snapshot_id):
            return False
        return added

    def _roll_back_unretired_edge(self, head_id: str, old_id: str) -> bool:
        """Take back a just-written edge whose predecessor was not retired.

        A reviewed successor's edge hides its predecessor from recall. When
        the predecessor is still an active decision after the retirement step
        (the step failed), the edge would leave a hidden active decision, so
        the edge goes and the predecessor stays in use. Revision snapshots and
        an unreviewed successor are left alone: nothing is hidden there.
        """
        from .governance_store import RelationStore

        try:
            stored = _read_json(self._knowledge_dir / "decisions.json")
        except Exception:
            return False
        rows = {row.get("id"): row for row in (stored if isinstance(stored, list) else [])
                if isinstance(row, dict)}
        old, new = rows.get(old_id), rows.get(head_id)
        if (old is None or old.get("snapshot_of") or old.get("status") not in {"active", "current"}
                or new is None or not _recall_policy.is_trusted(new)):
            return False
        if not RelationStore(self.root).remove_relation(head_id, "supersedes", old_id):
            return False
        self._audit.log(
            "write", "knowledge/relations",
            detail=f"{head_id} supersedes {old_id} rolled back (predecessor not retired)",
        )
        return True

    def _retire_superseded_decision(self, old_id: str, new_id: str) -> None:
        """Synchronize an active decision after its reviewed successor's edge lands."""
        def retire(rows):
            # _update_entries holds the directory lock here. Read the persisted
            # review labels too: normalization may backfill derived labels.
            stored = _read_json(self._knowledge_dir / "decisions.json")
            successor = next((r for r in stored if r.get("id") == new_id), None)
            if successor is None or not _recall_policy.is_trusted(successor):
                raise SkipWrite()
            predecessor = next((r for r in stored if r.get("id") == old_id), None)
            if _review_boundary.mcp_origin() and not _recall_policy.is_trusted(predecessor):
                raise SkipWrite()
            for row in rows:
                if row.get("id") == old_id and row.get("status") in {"active", "current"} and not row.get("snapshot_of"):
                    # Recheck the predecessor inside the locked mutation. An
                    # MCP replacement never decides an untrusted proposal.
                    row.update(status="superseded", superseded_by=new_id, superseded_at=_now_iso())
            return rows
        self._update_entries(self._knowledge_dir / "decisions.json", "decision", retire)

    # -- owner repair: undo a wrong ``supersedes`` edge between two decisions --

    def _lineage_unlink_plan(self, successor_id: str, predecessor_id: str) -> dict:
        """What ``unlink_decision_lineage`` would do; reads only."""
        from .governance_store import RelationStore, ResolutionStore, conflict_pair_key

        def title(row: dict | None) -> str:
            row = row or {}
            return _write_provenance.clean_client_text(row.get("title") or row.get("question") or "", 80)

        def choice(row: dict | None) -> str:
            return _write_provenance.clean_client_text((row or {}).get("choice") or "", 80)

        plan: dict[str, Any] = {
            "schema": 1, "action": "lineage_unlink",
            "successor": successor_id, "predecessor": predecessor_id, "changed": False,
        }
        edges = RelationStore(self.root).all_edges()
        edge = {"src": successor_id, "rel": "supersedes", "dst": predecessor_id}
        if not successor_id or not predecessor_id or edge not in edges:
            return {**plan, "error": "edge_not_found",
                    "message": "No 'supersedes' relation runs from the first id to the second."}
        raw = _read_json(self._knowledge_dir / "decisions.json")
        rows = {str(row.get("id")): row for row in (raw if isinstance(raw, list) else [])
                if isinstance(row, dict) and row.get("id")}
        old, new = rows.get(predecessor_id), rows.get(successor_id)
        archived = None if old is not None else self._archived_only_rows("decision").get(predecessor_id)
        if any((row or {}).get("snapshot_of") for row in (old, new, archived)):
            return {**plan, "error": "version_snapshot",
                    "message": "This relation is the revision history of one decision and stays."}
        from_archive = False
        if old is None:
            # Retention moved the replaced decision out of the active file. When
            # this relation is what retired it, it comes back from the archive.
            if (archived is not None and archived.get("status") == "superseded"
                    and str(archived.get("superseded_by") or "") == successor_id):
                old, from_archive = archived, True
            else:
                return {**plan, "error": "predecessor_archived",
                        "message": ("The replaced decision is in the archive, not in the active file; "
                                    "nothing was changed. Bring it back first with "
                                    f"'engram retention restore {predecessor_id}', then run "
                                    f"'engram lineage unlink {successor_id} {predecessor_id}' again.")}
        status = str(old.get("status") or "active")
        record = ResolutionStore(self.root).all_records().get(
            conflict_pair_key(successor_id, predecessor_id)) or {}
        restore, reason = False, ""
        if status == "superseded":
            restore = str(old.get("superseded_by") or "") == successor_id
            reason = "" if restore else "superseded_by_another"
        elif status == "outdated":
            restore = record.get("action") == "supersede" and record.get("keep") == successor_id
            reason = "" if restore else "outdated_by_owner"
        elif status not in {"active", "current"}:
            reason = "status_kept"
        # Other decisions recorded as replacing the same one: it stays hidden
        # from recall until those relations are dealt with too.
        others = sorted({str(e["src"]) for e in edges
                         if e["rel"] == "supersedes" and e["dst"] == predecessor_id
                         and e["src"] != successor_id})
        plan.update(
            edge=True, predecessor_status=status, restore=restore, reason=reason,
            from_archive=from_archive, other_successors=others,
            predecessor_title=title(old), predecessor_choice=choice(old),
            successor_title=title(new), successor_choice=choice(new),
            was_pinned=self._was_unpinned_by(predecessor_id, successor_id),
        )
        return plan

    def _was_unpinned_by(self, old_id: str, new_id: str) -> bool:
        """Whether the audit log says ``old_id`` lost its pin when ``new_id`` replaced it."""
        for name in ("audit.log.1", "audit.log"):
            try:
                with open(self.root / name, encoding="utf-8", errors="replace") as handle:
                    for line in handle:
                        if "pin/auto_unpin" not in line or old_id not in line:
                            continue
                        try:
                            entry = json.loads(line)
                        except ValueError:
                            continue
                        if entry.get("id") == old_id and entry.get("by") in ("", None, new_id):
                            return True
            except OSError:
                continue
        return False

    @staticmethod
    def _lineage_owner_only(successor_id: str, predecessor_id: str) -> dict:
        return {"schema": 1, "action": "lineage_unlink", "successor": successor_id,
                "predecessor": predecessor_id, "changed": False, "error": "owner_cli_only",
                "message": "Only the Owner's local 'engram lineage unlink' removes a supersedes relation."}

    def preview_decision_lineage_unlink(self, successor_id: str, predecessor_id: str) -> dict:
        """What ``unlink_decision_lineage`` would do. Reads only; refused for an AI client."""
        successor_id, predecessor_id = str(successor_id or ""), str(predecessor_id or "")
        if _review_boundary.mcp_origin():
            return self._lineage_owner_only(successor_id, predecessor_id)
        plan = self._lineage_unlink_plan(successor_id, predecessor_id)
        if not plan.get("error"):
            plan.update(dry_run=True, status="preview", restored=False)
        return plan

    def unlink_decision_lineage(
        self, successor_id: str, predecessor_id: str, *, dry_run: bool = True, note: str = "",
    ) -> dict:
        """Owner repair: remove a wrong ``successor supersedes predecessor`` edge.

        The predecessor comes back as an active decision when this relation is
        what retired it: its status is ``superseded`` by this successor (also
        when retention has moved it to the archive), or it is ``outdated`` and
        ``engram conflicts resolve --action supersede`` recorded this pair. Any
        other status stays as it is and only the edge goes. A pin the
        predecessor lost is not put back. ``other_successors`` names further
        decisions recorded as replacing the same one; it stays hidden from
        recall until those relations are removed too. The pair is recorded as
        ``unlinked`` so an import does not bring the edge back.

        The edge goes first and the removal is checked: when it cannot be
        removed nothing else changes, and when the predecessor cannot be
        restored the edge is put back.

        Local owner command only: refused for an AI client (MCP origin).
        ``dry_run`` (the default) reads and reports; nothing is written.
        """
        from .governance_store import RelationStore, ResolutionStore
        from .storage import hold_directory_lock

        successor_id, predecessor_id = str(successor_id or ""), str(predecessor_id or "")
        if dry_run:
            return self.preview_decision_lineage_unlink(successor_id, predecessor_id)
        if _review_boundary.mcp_origin():
            return self._lineage_owner_only(successor_id, predecessor_id)
        with hold_directory_lock(self._knowledge_dir, timeout=30):
            plan = self._lineage_unlink_plan(successor_id, predecessor_id)
            if plan.get("error"):
                return plan
            before_status = plan["predecessor_status"]
            relations = RelationStore(self.root)
            if not relations.remove_matching(successor_id, "supersedes", predecessor_id):
                return {**plan, "error": "edge_not_removed",
                        "message": "The relation could not be removed; nothing was changed."}
            archived = (self._archived_only_rows("decision").get(predecessor_id)
                        if plan["from_archive"] else None)
            box = {"restored": False, "old": None, "new": None}

            def revive(row: dict) -> dict:
                row = dict(row)
                row["status"] = "active"
                for name in ("superseded_by", "superseded_at", "retired_at"):
                    row.pop(name, None)
                row["last_updated"] = _now_iso()
                return self._ensure_fields(row, "decision")

            def restore(rows: list[dict]) -> list[dict]:
                found = False
                for row in rows:
                    if row.get("id") == successor_id:
                        box["new"] = dict(row)
                    if row.get("id") != predecessor_id:
                        continue
                    found = True
                    box["old"] = dict(row)
                    if not plan["restore"] or row.get("snapshot_of"):
                        continue
                    fixed = revive(row)
                    row.clear()
                    row.update(fixed)
                    box["restored"] = True
                    box["old"] = dict(row)
                if not found and archived is not None and plan["restore"]:
                    entry = {k: v for k, v in archived.items() if k not in self._OVERFLOW_FIELDS}
                    if entry.get("tier") == "archived":
                        prior = entry.pop("archived_from_tier", None)
                        entry["tier"] = prior if prior in {"staging", "verified"} else "verified"
                        entry.pop("archived_at", None)
                    entry = revive(entry)
                    rows.append(entry)
                    box["restored"] = True
                    box["old"] = dict(entry)
                return rows

            try:
                # The Owner is correcting a mistake: the verified cap does not stand in the way.
                self._update_entries(
                    self._knowledge_dir / "decisions.json", "decision", restore,
                    capacity_ctx=_capacity.CapacityContext(
                        owner_override=True, keep_ids=frozenset({predecessor_id, successor_id})),
                )
            except BaseException:
                relations.add_relation(successor_id, "supersedes", predecessor_id)
                raise
            ResolutionStore(self.root).record(
                box["new"] or {"id": successor_id}, box["old"] or {"id": predecessor_id},
                action="unlinked", note=str(note or ""))
        restored = "->active" if box["restored"] else " (kept)"
        self._audit.log(
            "write", "knowledge/relations",
            detail=f"lineage unlink {successor_id} supersedes {predecessor_id} restored={before_status}{restored}",
        )
        plan.update(dry_run=False, status="applied", changed=True, restored=box["restored"])
        return plan

    _HISTORY_BODY_FIELDS: dict[str, tuple[str, ...]] = {
        "lesson": ("summary", "detail", "domain", "applies_when"),
        "decision": ("title", "question", "choice", "reasoning", "alternatives", "applies_when"),
        "playbook": (
            "title", "description", "triggers", "domain", "steps",
            "preconditions", "pitfalls", "outcome", "parameters",
            "required_tools",
        ),
    }

    def _load_history_record(self, item_type: str, snapshot_id: str) -> dict | None:
        if item_type == "playbook":
            return self._read_playbook_by_id(snapshot_id)
        filename = "lessons.json" if item_type == "lesson" else "decisions.json"
        for entry in self._read_entries(self._knowledge_dir / filename, item_type):
            if entry.get("id") == snapshot_id:
                return entry
        return None

    def get_knowledge_history(
        self,
        item_id: str,
        *,
        include_bodies: bool = False,
        version: int | None = None,
    ) -> dict:
        """Return the version history (superseded snapshots) of a knowledge item.

        Enumerates the ``supersedes`` star edges from the stable HEAD, loads
        the snapshot records, and orders them newest-first by
        ``snapshot_version`` (legacy snapshots without the field fall back to
        ``superseded_at`` + id collision suffix). Snapshots whose
        ``snapshot_version`` is >= the head's current version are commits that
        never saw their HEAD write finish; they are counted as
        ``pending_commits`` and excluded from the history list.

        ``version`` requests an exact by-version lookup — a miss returns
        ``{"error": "version_not_found", ...}``, never a nearest neighbor.

        By-id read (recall eligibility): the result names the item's own state
        (``eligibility``) and, when a newer version replaced it, its
        ``superseded_by`` id; every snapshot names the row that superseded it.
        """
        item_type, item = self._find_item_by_id(item_id)
        if item is None:
            item_type, item, _where = self._find_lineage_record(item_id)
        if item is None or item_type not in {"lesson", "decision", "playbook"}:
            return {"error": f"Item not found: {item_id}"}
        verdict = _recall_policy.classify(item, self._recall_supersede_index())
        head_version = int(item.get("version") or 1)
        records: dict[str, dict] = {}
        if item_type in {"lesson", "decision"}:
            # Snapshots live in the archive since v4.21; older ones may still
            # be in the active file. One read of each.
            records = self._archive_current_rows(item_type)
            filename = "lessons.json" if item_type == "lesson" else "decisions.json"
            for entry in self._read_entries(self._knowledge_dir / filename, item_type):
                if entry.get("id"):
                    records[str(entry["id"])] = entry

        from .governance_store import RelationStore

        snapshot_ids = [
            edge["dst"]
            for edge in RelationStore(self.root).all_edges()
            if edge["src"] == item_id and edge["rel"] == "supersedes"
        ]
        nodes: list[dict] = []
        pending: list[str] = []
        total_body_size = 0
        body_fields = self._HISTORY_BODY_FIELDS.get(item_type, ())
        for snapshot_id in snapshot_ids:
            if item_type == "playbook":
                record = self._load_history_record(item_type, snapshot_id)
            else:
                record = records.get(str(snapshot_id))
            if record is None:
                continue
            total_body_size += len(
                json.dumps(
                    {f: record.get(f) for f in body_fields},
                    ensure_ascii=False,
                    default=str,
                ).encode("utf-8")
            )
            raw_sv = record.get("snapshot_version")
            snapshot_version = None
            if isinstance(raw_sv, int):
                snapshot_version = raw_sv
            elif isinstance(raw_sv, str) and raw_sv.isdigit():
                snapshot_version = int(raw_sv)
            if snapshot_version is not None and snapshot_version >= head_version:
                pending.append(snapshot_id)
                continue
            node = {
                "id": record.get("id", ""),
                "snapshot_version": snapshot_version,
                "superseded_at": record.get("superseded_at", ""),
                "snapshot_of": record.get("snapshot_of", ""),
                "superseded_by": str(record.get("superseded_by") or item_id),
                "status": record.get("status", ""),
                "tier": record.get("tier", ""),
            }
            if include_bodies:
                for field in self._HISTORY_BODY_FIELDS.get(item_type, ()):
                    if field in record:
                        node[field] = record.get(field)
            nodes.append(node)

        # newest first: snapshot_version desc; legacy (None) last, ordered by
        # superseded_at desc then id (the collision suffix keeps ids unique)
        nodes.sort(
            key=lambda n: (n.get("superseded_at") or "", n.get("id") or ""),
            reverse=True,
        )
        nodes.sort(
            key=lambda n: (
                0,
                -(n["snapshot_version"] or 0),
            )
            if n["snapshot_version"] is not None
            else (1, 0)
        )

        if version is not None:
            for node in nodes:
                if node["snapshot_version"] == version:
                    return {"id": item_id, "type": item_type, "version": version, "snapshot": node}
            return {
                "error": "version_not_found",
                "item_id": item_id,
                "requested_version": version,
                "head_version": head_version,
            }
        result = {
            "id": item_id,
            "type": item_type,
            "head_version": head_version,
            "snapshots": nodes,
            "total": len(nodes),
            "total_body_size": total_body_size,
            "pending_commits": len(pending),
            "pending_commit_ids": pending,
            "eligibility": verdict.state,
            # the version an MCP write to this entry must name (expected_version)
            "current_version": head_version,
        }
        if verdict.superseded_by:
            result["superseded_by"] = verdict.superseded_by
        if verdict.state == _recall_policy.PENDING:
            result["pending_untrusted"] = True
        return result

    def create_onboard_candidate(
        self,
        claim_text: str,
        *,
        anchor_ref: str,
        anchor_detail: dict | None = None,
        anchor_project_id: str | None = None,
        extractor: str = "onboard-repo",
    ) -> dict:
        """Create a STAGING repo-fact candidate from an enumerated anchor.

        Agent-proposed and trust-stripped: tier is forced to "staging" (not
        auto-verified) and NO confirmation_source/anchor_status is set here. The
        owner grants trust later via accept_onboard_candidate. Uses the internal
        provenance path only to retain the anchor binding (anchor_project_id is
        otherwise stripped on ordinary writes) — never to self-attest trust.
        """
        provenance: dict[str, Any] = {"extractor": extractor, "anchor_ref": anchor_ref}
        if anchor_detail is not None:
            provenance["anchor_detail"] = anchor_detail
        if anchor_project_id is not None:
            provenance["anchor_project_id"] = anchor_project_id
        lesson = {
            "summary": claim_text,
            "domain": "repo-fact",
            "tier": "staging",
            "provenance": provenance,
        }
        return self.add_lesson(lesson, _allow_internal_provenance=True)

    @staticmethod
    def _onboard_claim_text(kind: str, ref: str, detail: dict | None) -> str:
        detail = detail if isinstance(detail, dict) else {}
        if kind == "dep":
            version = detail.get("version")
            if version:
                return f"This project depends on `{ref}` ({version})."
            return f"This project depends on `{ref}`."
        return f"This project includes the file `{ref}`."

    @overflow_batch
    def create_onboard_candidates(
        self,
        anchors: list[dict],
        *,
        repo_id: str | None = None,
        extractor: str = "onboard-repo",
    ) -> dict:
        """Turn enumerate_anchors() output into STAGING candidate facts.

        Idempotent per repo, keyed on (repo_id, anchor_ref): a new anchor is
        created; an unchanged one is left alone (existing); a changed one (e.g. a
        version bump) updates the STAGING candidate in place. Already-accepted
        (verified) facts are never silently rewritten -- they count as existing.
        kind="unsupported" markers are skipped + counted, not dropped.
        """
        # Index current repo-facts for this repo by anchor_ref (for upsert).
        index: dict[str, dict] = {}
        for entry in self.get_lessons(limit=None, _update_access=False):
            prov = entry.get("provenance")
            if isinstance(prov, dict) and prov.get("anchor_project_id") == repo_id:
                ref_str = prov.get("anchor_ref")
                if isinstance(ref_str, str) and ref_str:
                    index[ref_str] = entry
        # A candidate the capacity rules moved to the archive was already
        # proposed once: it counts as existing and is not created again.
        archived_refs: set[str] = set()
        for entry in self._archived_only_rows("lesson").values():
            prov = entry.get("provenance")
            if isinstance(prov, dict) and prov.get("anchor_project_id") == repo_id:
                ref_str = prov.get("anchor_ref")
                if isinstance(ref_str, str) and ref_str and ref_str not in index:
                    archived_refs.add(ref_str)

        created: list[dict] = []
        existing = 0
        updated = 0
        skipped = 0
        for anchor in anchors:
            if not isinstance(anchor, dict):
                skipped += 1
                continue
            kind = anchor.get("kind")
            ref = str(anchor.get("ref", ""))
            if kind not in {"dep", "file"} or not ref:
                skipped += 1
                continue
            detail = anchor.get("detail") if isinstance(anchor.get("detail"), dict) else {}
            anchor_ref = anchor.get("anchor_ref") or _freshness_anchors.format_anchor_ref(kind, ref)
            claim = self._onboard_claim_text(kind, ref, detail)

            if anchor_ref in archived_refs:
                existing += 1
                continue
            prior = index.get(anchor_ref)
            if prior is not None:
                prior_prov = prior.get("provenance") if isinstance(prior.get("provenance"), dict) else {}
                prior_detail = prior_prov.get("anchor_detail")
                prior_detail = prior_detail if isinstance(prior_detail, dict) else {}
                if prior_detail == detail:
                    existing += 1
                    continue
                if prior.get("tier") == "staging":
                    def _mark(entry: dict, _claim: str = claim, _detail: dict = detail) -> dict:
                        entry["summary"] = _claim
                        prov2 = entry.get("provenance") if isinstance(entry.get("provenance"), dict) else {}
                        prov2["anchor_detail"] = _detail
                        entry["provenance"] = prov2
                        return self._ensure_fields(entry, "lesson")
                    self._update_knowledge_item("lesson", prior.get("id", ""), _mark)
                    updated += 1
                else:
                    existing += 1  # owner-accepted (verified) -- leave it intact
                continue

            created.append(self.create_onboard_candidate(
                claim,
                anchor_ref=anchor_ref,
                anchor_detail=detail,
                anchor_project_id=repo_id,
                extractor=extractor,
            ))
        self._record_fv_candidates(created, existing, updated, skipped)
        return {
            "created": len(created),
            "existing": existing,
            "updated": updated,
            "skipped": skipped,
            "candidates": created,
        }

    def onboard_repo(
        self,
        project_root: str,
        *,
        repo_id: str | None = None,
        extractor: str = "onboard-repo",
    ) -> dict:
        """Scan a repo's anchors and create STAGING candidate facts.

        Orchestrates M1 enumeration + M2 candidate creation: resolve the repo
        identity (git remote, unless repo_id is given), enumerate npm/Python/file
        anchors, and create/upsert staging repo-fact candidates. The owner accepts
        each later via accept_onboard_candidate; nothing is auto-verified here.
        """
        if repo_id is None:
            repo_id = _freshness_anchors.read_project_id(project_root)
        anchors = _freshness_anchors.enumerate_anchors(project_root)
        self._record_fv_scan(anchors, repo_id)
        summary = self.create_onboard_candidates(
            anchors, repo_id=repo_id, extractor=extractor
        )
        summary["repo_id"] = repo_id
        summary["anchors_scanned"] = len(anchors)
        return summary

    def _stamp_validated_entry(
        self,
        entry: dict,
        entry_type: str,
        *,
        source_agent: str = "owner",
        validated_at: str | None = None,
        confirmation_source: str | None = None,
    ) -> dict:
        ts = validated_at or _now_iso()
        stamp = _provenance.normalize_provenance_fields({
            "source_agent": source_agent or "owner",
            "last_validated_at": ts,
        })
        if "last_validated_at" not in stamp:
            stamp["last_validated_at"] = _now_iso()
        if "source_agent" not in stamp:
            stamp["source_agent"] = "owner"
        try:
            reviewed_at = datetime.fromisoformat(
                stamp["last_validated_at"].replace("Z", "+00:00")
            ).replace(tzinfo=None, microsecond=0).isoformat()
        except (TypeError, ValueError):
            reviewed_at = _now_iso()

        provenance = entry.get("provenance")
        if not isinstance(provenance, dict):
            provenance = {}
        provenance.update(stamp)
        if confirmation_source in {"human", "test_signal", "anchor"}:
            provenance["confirmation_source"] = confirmation_source
            # Every confirmation records where it came from. Only one made
            # outside the MCP server (engram review, the local CLI) is an
            # Owner review, and it covers the entry as it is now: a later
            # content edit raises the version and the review no longer counts.
            origin = _write_provenance.current().get("origin") or _write_provenance.ORIGIN_LOCAL
            provenance["confirmation_origin"] = origin
            if origin != _write_provenance.ORIGIN_MCP:
                try:
                    provenance["owner_reviewed_version"] = int(entry.get("version") or 1)
                except (TypeError, ValueError):
                    provenance.pop("owner_reviewed_version", None)
        entry["provenance"] = provenance
        entry["last_reviewed"] = reviewed_at
        entry["last_updated"] = reviewed_at
        return self._ensure_fields(entry, entry_type)

    def confirm_knowledge(
        self,
        item_id: str,
        *,
        by: str,
        anchor_ref: str | None = None,
        anchor_project_id: str | None = None,
    ) -> dict:
        """Owner-confirm a knowledge item with an explicit freshness source."""
        mode = str(by or "").strip().lower()
        source_by_mode = {
            "human": "human",
            "test": "test_signal",
            "anchor": "anchor",
        }
        confirmation_source = source_by_mode.get(mode)
        if confirmation_source is None:
            return {"error": f"Invalid confirmation mode: {by}"}
        if mode == "anchor":
            if not isinstance(anchor_ref, str) or not anchor_ref.strip():
                return {"error": "anchor_ref is required when by=anchor"}

        item_type, item = self._find_item_by_id(item_id)
        if item is None or item_type not in {"lesson", "decision", "playbook"}:
            return {"error": f"Item not found: {item_id}"}
        if _review_boundary.refuses_decision(item):
            # an Owner confirmation stamp on a pending proposal is a review decision
            return _review_boundary.refusal(item_id, action="confirm")

        ts = _now_iso()

        def _mark(entry: dict) -> dict:
            updated = self._stamp_validated_entry(
                entry,
                item_type,
                source_agent="owner",
                validated_at=ts,
                confirmation_source=confirmation_source,
            )
            if mode == "anchor":
                provenance = updated.get("provenance")
                if not isinstance(provenance, dict):
                    provenance = {}
                provenance["anchor_status"] = "valid"
                provenance["anchor_ref"] = anchor_ref
                if isinstance(anchor_project_id, str) and anchor_project_id.strip():
                    provenance["anchor_project_id"] = anchor_project_id.strip()
                for _k in ("anchor_event", "anchor_successor_ref", "anchor_successor_status"):
                    provenance.pop(_k, None)
                updated["provenance"] = provenance
            return updated

        updated = self._update_knowledge_item(item_type, item_id, _mark)
        if updated is None:
            return {"error": f"Item not found: {item_id}"}
        self._audit.log("write", "knowledge/confirm", detail=item_id)
        return updated

    def accept_onboard_candidate(
        self,
        item_id: str,
        *,
        project_root: str | None = None,
    ) -> dict:
        """Owner-accept an onboard candidate: atomically promote it to verified
        and stamp the anchor confirmation.

        Owner is the trust authority, so this DOES promote tier staging->verified
        (unlike confirm_knowledge, which is stamp-only), and it stamps
        confirmation_source="anchor" (not "human" like promote_knowledge).
        anchor_status is derived by checking the anchor against project_root when
        given, else "unknown" — never fabricated. (A later read-time check_anchors
        pass demotes the fact if the anchor is INVALID.)
        """
        if _review_boundary.mcp_origin():
            # Accepting a candidate is the Owner's local command, in every mode.
            return _review_boundary.refusal(item_id, action="onboard_accept",
                                            hint=_ONBOARD_ACCEPT_HINT)
        item_type, item = self._find_item_by_id(item_id)
        if item is None or item_type not in {"lesson", "decision", "playbook"}:
            return {"error": f"Item not found: {item_id}"}
        if item_type == "playbook" and item.get("pending_supersedes"):
            # A playbook update proposal replaces another playbook when it is
            # approved; that is a review decision (engram review), never an
            # onboard accept, which would mark it verified without retiring
            # the old one or honoring its pin.
            return {
                "error": "revision_proposal",
                "item_id": item_id,
                "changed": False,
                "message": "This playbook is a revision proposal, not an onboard candidate; "
                           "decide it with engram review. Nothing was written.",
            }
        provenance = item.get("provenance")
        anchor_ref = provenance.get("anchor_ref") if isinstance(provenance, dict) else None
        if not isinstance(anchor_ref, str) or not anchor_ref.strip():
            return {"error": "Item has no anchor_ref to accept"}

        status = _freshness_anchors.UNKNOWN
        if project_root:
            candidate_project_id = provenance.get("anchor_project_id") if isinstance(provenance, dict) else None
            if isinstance(candidate_project_id, str) and candidate_project_id.strip():
                root_project_id = _freshness_anchors.read_project_id(project_root)
                if root_project_id is not None and root_project_id != candidate_project_id.strip():
                    return {
                        "error": (
                            "candidate anchor_project_id "
                            f"{candidate_project_id.strip()!r} does not match project "
                            f"{root_project_id!r}; not accepting"
                        ),
                    }
            parsed = _freshness_anchors.parse_anchor_ref(anchor_ref)
            status = _freshness_anchors.check_anchor(parsed, project_root)
        if status == _freshness_anchors.INVALID:
            # Refuse to verify a fact bound to a broken anchor; don't rely on a
            # later check_anchors pass to demote it. (UNKNOWN stays acceptable.)
            return {
                "error": f"anchor {anchor_ref!r} is INVALID in the given project; not accepting",
                "anchor_status": status,
            }

        ts = _now_iso()

        def _mark(entry: dict) -> dict:
            entry["tier"] = "verified"
            entry.pop("duplicate_candidate", None)
            updated = self._stamp_validated_entry(
                entry,
                item_type,
                source_agent="owner",
                validated_at=ts,
                confirmation_source="anchor",
            )
            prov = updated.get("provenance")
            if not isinstance(prov, dict):
                prov = {}
            prov["anchor_status"] = status
            prov["anchor_ref"] = anchor_ref
            if status == _freshness_anchors.VALID:
                for _k in ("anchor_event", "anchor_successor_ref", "anchor_successor_status"):
                    prov.pop(_k, None)
            updated["provenance"] = prov
            return updated

        box: dict[str, Any] = {}
        refusal = self._capacity_refusal(
            lambda: box.setdefault("updated", self._update_knowledge_item(item_type, item_id, _mark)),
            item_id,
        )
        if refusal is not None:
            return refusal
        updated = box.get("updated")
        if updated is None:
            return {"error": f"Item not found: {item_id}"}
        self._audit.log("write", "knowledge/onboard-accept", detail=item_id)
        return updated

    def accept_onboard_candidates(
        self,
        *,
        project_root: str | None = None,
        repo_id: str | None = None,
        dry_run: bool = False,
    ) -> dict:
        """Owner-accept ALL staging onboard candidates in one batch.

        Per-item atomic: reuses accept_onboard_candidate for each candidate, so
        every one is independently anchor-verified, cross-repo-guarded, and
        refused if its anchor is INVALID. The batch can partially succeed — one
        bad anchor never rolls back the others, and one unexpected exception
        never aborts the rest. Candidates whose anchor_project_id differs from
        this batch's repo are SKIPPED; that cross-repo filter stays active even
        when the repo identity can't be resolved (resolved_repo_id is None), so
        an unresolved root never silently accepts an identified repo's candidate.
        dry_run is a zero-write preview that still verifies anchors read-only, so
        would_accept / would_reject are honest. The CLI runs dry by default;
        --yes commits. Over MCP only the dry run is allowed (local command only).
        """
        if not dry_run and _review_boundary.mcp_origin():
            return _review_boundary.refusal(action="onboard_accept", hint=_ONBOARD_ACCEPT_HINT)
        resolved_repo_id = repo_id
        if resolved_repo_id is None and project_root:
            resolved_repo_id = _freshness_anchors.read_project_id(project_root)

        results: list[dict] = []
        preview: list[dict] = []
        accepted = rejected = skipped = 0
        would_accept = would_reject = 0

        for entry in self.get_lessons(limit=None, _update_access=False):
            if entry.get("domain") != "repo-fact" or entry.get("tier") != "staging":
                continue
            prov = entry.get("provenance") if isinstance(entry.get("provenance"), dict) else {}
            anchor_ref = prov.get("anchor_ref")
            item_id = entry.get("id", "")
            if not isinstance(anchor_ref, str) or not anchor_ref.strip():
                # surface (never silently drop) a staging repo-fact with no anchor
                skipped += 1
                results.append({"id": item_id, "status": "skipped", "reason": "no anchor_ref"})
                continue
            cand_pid = prov.get("anchor_project_id")
            # Cross-repo guard stays active regardless of resolved_repo_id: a
            # candidate carrying a repo identity different from this batch's
            # (including when resolved_repo_id is None) is never accepted here.
            if (
                isinstance(cand_pid, str)
                and cand_pid.strip()
                and cand_pid.strip() != resolved_repo_id
            ):
                skipped += 1
                results.append({
                    "id": item_id, "anchor_ref": anchor_ref,
                    "status": "skipped", "reason": "different repo",
                })
                continue

            # A candidate with no anchor_project_id (e.g. a repo with no git
            # remote) is not cross-repo-identifiable, so it is verified soundly
            # by the per-item anchor check below: that only accepts a fact that
            # is actually true of project_root (an absent dep -> INVALID ->
            # refused), which keeps no-remote repos usable without weakening the
            # cross-repo guard for identified candidates.
            if dry_run:
                # zero-write but honest: read-only anchor check so the owner sees
                # what would actually succeed before committing with --yes.
                status = _freshness_anchors.UNKNOWN
                if project_root:
                    parsed = _freshness_anchors.parse_anchor_ref(anchor_ref)
                    status = _freshness_anchors.check_anchor(parsed, project_root)
                if status == _freshness_anchors.INVALID:
                    would_reject += 1
                    results.append({
                        "id": item_id, "anchor_ref": anchor_ref,
                        "status": "would_reject", "reason": "anchor INVALID",
                    })
                else:
                    would_accept += 1
                    preview.append({
                        "id": item_id, "anchor_ref": anchor_ref, "summary": entry.get("summary"),
                    })
                continue

            try:
                res = self.accept_onboard_candidate(item_id, project_root=project_root)
            except Exception as exc:  # per-item isolation: never abort the batch
                rejected += 1
                results.append({
                    "id": item_id, "anchor_ref": anchor_ref,
                    "status": "rejected", "reason": f"exception: {exc}",
                })
                continue
            if isinstance(res, dict) and res.get("error"):
                rejected += 1
                results.append({
                    "id": item_id, "anchor_ref": anchor_ref,
                    "status": "rejected", "reason": res["error"],
                })
            else:
                accepted += 1
                results.append({"id": item_id, "anchor_ref": anchor_ref, "status": "accepted"})

        if dry_run:
            self._record_fv_accept_batch(
                dry_run=True, accepted=would_accept, rejected=would_reject,
                skipped=skipped, results=results,
            )
            return {
                "dry_run": True,
                "repo_id": resolved_repo_id,
                "would_accept": would_accept,
                "would_reject": would_reject,
                "skipped": skipped,
                "candidates": preview,
                "accepted": 0,
                "rejected": 0,
                "results": results,
            }
        self._record_fv_accept_batch(
            dry_run=False, accepted=accepted, rejected=rejected,
            skipped=skipped, results=results,
        )
        return {
            "dry_run": False,
            "repo_id": resolved_repo_id,
            "accepted": accepted,
            "rejected": rejected,
            "skipped": skipped,
            "results": results,
        }

    # ------------------------------------------------------------------
    # First-value funnel telemetry — result extractors (content-blind).
    # Each derives a bucketed outcome from the RESULT only (never args), is
    # gated by first_value_enabled(), and is wrapped so telemetry can never
    # break the onboarding flow. Nothing here writes content, ids, paths,
    # names, versions, or reasons — only closed bucket/enum values.
    # ------------------------------------------------------------------

    def _record_fv_scan(self, anchors: list, repo_id: object) -> None:
        from . import telemetry as _tel
        if not _tel.first_value_enabled():
            return
        try:
            kinds = [a.get("kind") for a in anchors if isinstance(a, dict)]
            _tel.record_first_value_event("onboard.scan.completed", {
                "anchors_bucket": _tel.bucket_scan(len(anchors)),
                "dep_anchors_bucket": _tel.bucket_wide(kinds.count("dep")),
                "file_anchors_bucket": _tel.bucket_wide(kinds.count("file")),
                "unsupported_bucket": _tel.bucket_med(kinds.count("unsupported")),
                "repo_identity": "resolved" if repo_id else "unresolved",
                "outcome": "success" if anchors else "empty",
                "error_category": "none",
            })
        except Exception:
            pass

    def _record_fv_candidates(
        self, created: list, existing: int, updated: int, skipped: int
    ) -> None:
        from . import telemetry as _tel
        if not _tel.first_value_enabled():
            return
        try:
            kinds: set[str] = set()
            for c in created:
                ref = (c.get("provenance") or {}).get("anchor_ref", "") if isinstance(c, dict) else ""
                if ref.startswith("dep:"):
                    kinds.add("dep")
                elif ref.startswith("file:"):
                    kinds.add("file")
            n = len(created)
            if not n:
                mix = "none"
            elif {"dep", "file"} <= kinds:
                mix = "mixed"
            elif "dep" in kinds:
                mix = "dep_only"
            elif "file" in kinds:
                mix = "file_only"
            else:
                mix = "none"
            if n and not existing and not updated:
                idem = "new_candidates"
            elif not n and updated:
                idem = "updated_existing"
            elif not n and not updated:
                idem = "all_existing"
            else:
                idem = "mixed"
            _tel.record_first_value_event("onboard.candidates.materialized", {
                "created_bucket": _tel.bucket_wide(n),
                "existing_bucket": _tel.bucket_wide(existing),
                "updated_bucket": _tel.bucket_med(updated),
                "skipped_bucket": _tel.bucket_small(skipped),
                "candidate_mix": mix,
                "idempotency": idem,
            })
        except Exception:
            pass

    def _record_fv_accept_batch(
        self, *, dry_run: bool, accepted: int, rejected: int, skipped: int, results: list
    ) -> None:
        from . import telemetry as _tel
        if not _tel.first_value_enabled():
            return
        try:
            total = accepted + rejected
            if total == 0 or accepted == 0:
                rate = "none"
            elif accepted == total:
                rate = "all"
            else:
                frac = accepted / total
                rate = "high" if frac >= 0.75 else "medium" if frac >= 0.4 else "low"
            counts: dict[str, int] = {}
            for r in results:
                if not isinstance(r, dict) or r.get("status") not in ("rejected", "would_reject"):
                    continue
                reason = str(r.get("reason") or "").lower()
                if "invalid" in reason:
                    cat = "anchor_invalid"
                elif "does not match" in reason or "anchor_project_id" in reason:
                    cat = "repo_mismatch"
                elif "no anchor" in reason or "missing" in reason:
                    cat = "missing_anchor"
                else:
                    cat = "exception"
                counts[cat] = counts.get(cat, 0) + 1
            if not counts:
                dom = "none"
            elif len(counts) == 1:
                dom = next(iter(counts))
            else:
                dom = "mixed"
            _tel.record_first_value_event("onboard.accept.batch_completed", {
                "dry_run": bool(dry_run),
                "accepted_bucket": _tel.bucket_wide(accepted),
                "rejected_bucket": _tel.bucket_med(rejected),
                "skipped_bucket": _tel.bucket_small(skipped),
                "acceptance_rate": rate,
                "dominant_reject_reason": dom,
            })
        except Exception:
            pass

    def revalidate_anchors(
        self,
        project_root: str,
        *,
        adopt_legacy: bool = False,
    ) -> dict:
        """Owner-run recheck for already-confirmed anchor provenance."""
        project_id = _freshness_anchors.read_project_id(project_root)
        report = {
            "checked": 0,
            "valid": 0,
            "invalid": 0,
            "unknown": 0,
            "demoted": 0,
            "superseded": 0,
            "skipped_mismatch": 0,
            "skipped_legacy": 0,
            "project_id": project_id,
        }

        def _iter_anchor_items() -> list[tuple[str, dict]]:
            rows: list[tuple[str, dict]] = []
            for item in self.get_lessons(limit=None, _update_access=False):
                rows.append(("lesson", item))
            for item in self.get_decisions(limit=None, _update_access=False):
                rows.append(("decision", item))
            for item in self.get_playbooks(limit=None, _update_access=False):
                rows.append(("playbook", item))
            return rows

        for item_type, item in _iter_anchor_items():
            provenance = item.get("provenance")
            if not isinstance(provenance, dict):
                continue
            source = str(provenance.get("confirmation_source") or "").strip().lower()
            if source != "anchor":
                continue

            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id:
                continue
            if _pinning.mcp_refuses(item):
                # An MCP caller never changes an Owner-pinned entry; the Owner's
                # own `engram anchors check` still checks it.
                report["pinned_skipped"] = report.get("pinned_skipped", 0) + 1
                continue

            item_project_id = provenance.get("anchor_project_id")
            if not isinstance(item_project_id, str) or not item_project_id.strip():
                if adopt_legacy and project_id:
                    def _adopt(entry: dict) -> dict:
                        prov = entry.get("provenance")
                        if not isinstance(prov, dict):
                            prov = {}
                        prov["anchor_project_id"] = project_id
                        entry["provenance"] = prov
                        return entry

                    self._update_knowledge_item(item_type, item_id, _adopt)
                    self._audit.log("write", "knowledge/anchor_check", detail=item_id)
                else:
                    report["skipped_legacy"] += 1
                continue

            if project_id is None or item_project_id.strip() != project_id:
                report["skipped_mismatch"] += 1
                continue

            parsed = _freshness_anchors.parse_anchor_ref(provenance.get("anchor_ref"))
            status = _freshness_anchors.check_anchor(parsed, project_root)
            checked_at = _now_iso()

            # Successor detection: only for dep: anchors that are INVALID.
            # This is SIDE metadata only — it does NOT change status or demotion.
            successor_ref: str | None = None
            if (
                status == _freshness_anchors.INVALID
                and isinstance(parsed, dict)
                and parsed.get("kind") == "dep"
            ):
                dep_ref = parsed.get("ref", "")
                successor_name = _freshness_anchors._detect_dep_successor(
                    dep_ref, Path(project_root).expanduser()
                )
                if successor_name is not None:
                    successor_ref = _freshness_anchors.format_anchor_ref(
                        "dep", successor_name
                    )

            def _mark(
                entry: dict,
                *,
                _status: str = status,
                _item_type: str = item_type,
                _successor_ref: str | None = successor_ref,
            ) -> dict:
                prov = entry.get("provenance")
                if not isinstance(prov, dict):
                    prov = {}
                prov["anchor_status"] = _status
                prov["anchor_checked_at"] = checked_at
                if _status == _freshness_anchors.INVALID:
                    # An INVALID anchor (the dependency/config the
                    # fact was tied to is gone) is a definitive staleness EVENT,
                    # not gradual aging. Drop the fact straight back to an
                    # unconfirmed guess instead of letting it ride the 90-day
                    # clock. UNKNOWN (couldn't check) deliberately does NOT take
                    # this path — it still falls back to time decay, so an
                    # unresolvable miss never hides a real invalidation. Keep the
                    # anchor_* fields as evidence of why it was demoted; clear
                    # only the confirmation that no longer holds.
                    prov.pop("confirmation_source", None)
                    if _successor_ref is not None:
                        prov["anchor_event"] = "superseded"
                        prov["anchor_successor_ref"] = _successor_ref
                        prov["anchor_successor_status"] = "valid"
                    entry["provenance"] = prov
                    entry["tier"] = "staging"
                    # Re-derive memory_state / approval_status / approval_required
                    # / labeling so the demoted entry isn't left internally
                    # inconsistent (tier=staging but still approval_status=
                    # approved). _ensure_fields derives memory_state="staging"
                    # from the tier and cascades the dependent fields.
                    return self._ensure_fields(entry, _item_type)
                if _status == _freshness_anchors.VALID:
                    for _k in ("anchor_event", "anchor_successor_ref", "anchor_successor_status"):
                        prov.pop(_k, None)
                entry["provenance"] = prov
                return entry

            self._update_knowledge_item(item_type, item_id, _mark)
            self._audit.log("write", "knowledge/anchor_check", detail=item_id)
            report["checked"] += 1
            if status in {"valid", "invalid", "unknown"}:
                report[status] += 1
            else:
                report["unknown"] += 1
            if status == _freshness_anchors.INVALID:
                report["demoted"] += 1
                if successor_ref is not None:
                    report["superseded"] += 1

        return report

    def mark_validated_knowledge(
        self,
        item_id: str,
        *,
        source_agent: str = "owner",
        validated_at: str | None = None,
        increment_access: bool = False,
    ) -> dict:
        """Stamp an item as explicitly validated without changing its content."""
        item_type, item = self._find_item_by_id(item_id)
        if item is None or item_type not in {"lesson", "decision", "playbook"}:
            return {"error": f"Item not found: {item_id}"}

        def _mark(entry: dict) -> dict:
            if increment_access:
                entry["access_count"] = entry.get("access_count", 0) + 1
            return self._stamp_validated_entry(
                entry,
                item_type,
                source_agent=source_agent,
                validated_at=validated_at,
            )

        updated = self._update_knowledge_item(item_type, item_id, _mark)
        if updated is None:
            return {"error": f"Item not found: {item_id}"}
        self._audit.log("write", "knowledge/validate", detail=item_id)
        return updated

    def archive_knowledge(
        self, item_id: str, *, _owner_reject: str = "", expected_version: int | None = None
    ) -> dict:
        """Archive a lesson, decision, or playbook by ID (auto-detects type).

        ``expected_version`` (optional here, required over MCP) is checked under
        the write lock: a stale value writes nothing (``version_conflict``).
        """
        item_type, item = self._find_item_by_id(item_id)
        if item_type is None:
            return {"error": f"Item not found: {item_id}"}
        if _review_boundary.refuses_decision(item) or (_owner_reject and _review_boundary.mcp_origin()):
            # retiring a pending proposal is the Owner's review decision
            return _review_boundary.refusal(item_id, action="archive")
        if item_type == "lesson":
            return self.archive_lesson(item_id, _owner_reject=_owner_reject, expected_version=expected_version)
        if item_type == "playbook":
            return self.archive_playbook(item_id, expected_version=expected_version)
        return self.archive_decision(item_id, _owner_reject=_owner_reject, expected_version=expected_version)

    # -- MCP write contract: an existing entry is changed only at a named version --

    def mcp_existing_write_guard(
        self,
        item_id: str,
        expected_version: Any,
        *,
        example: dict,
        param: str = "expected_version",
        allow_pinned: bool = False,
    ) -> dict | None:
        """The refusal for an MCP write to an existing entry, or None to go ahead.

        ``pinned_entry`` (the Owner pinned it: only a revision proposal is
        possible), else ``version_required`` (no version given) or
        ``version_conflict`` (another version is current). An id that is not a
        live lesson, decision or playbook (unknown, a history snapshot, in the
        overflow archive) passes through so the write itself reports it. Reads only.
        """
        item_type, item = self._find_item_by_id(item_id)
        if item is None or item_type not in {"lesson", "decision", "playbook"}:
            return None
        if self._is_snapshot_record(item):
            return None
        if _pinning.is_pinned(item) and not allow_pinned:
            return _pinning.refusal(item_id, item_type, item)
        return _version_guard.check(item_id, item, expected_version, example, param=param)

    def mcp_entry_version(self, item_id: str) -> int | None:
        """The current version of a live lesson, decision or playbook (None when there is none)."""
        item_type, item = self._find_item_by_id(item_id)
        if item is None or item_type not in {"lesson", "decision", "playbook"}:
            return None
        return _version_guard.current_version(item)

    def mcp_supersede_guard(
        self,
        target_id: str,
        expected_version: Any,
        *,
        kind: str,
        example: dict,
        content: dict | None = None,
    ) -> dict | None:
        """The refusal for a proposal that supersedes ``target_id``, or None.

        The target must be an active ``kind`` entry in the same project scope
        as the proposal (``content``): one that does not exist is
        ``supersedes_target_not_found``; one in another project, or archived
        (retired, or moved to the overflow archive), is
        ``supersedes_target_not_applicable`` with the reason. The proposal must
        name the target's current version (``supersedes_expected_version``).
        Reads only.
        """
        target_id = str(target_id or "").strip()
        row, where = self._supersede_lookup(kind, target_id)
        if row is None:
            return {
                "error": "supersedes_target_not_found",
                "supersedes": target_id,
                "kind": kind,
                "changed": False,
                "message": f"No {kind} with this id to supersede. Nothing was written.",
            }
        reason = ""
        why = ""
        if (
            where == "archive"
            or str(row.get("status") or "active") != "active"
            or str(row.get("tier") or "") == "archived"
        ):
            reason = "archived"
            why = "it is archived (restore it first, or write a new entry)."
        elif isinstance(content, dict) and not self._supersede_same_scope(kind, content, row):
            new_scope = self._supersede_scope_kind(kind, content)
            old_scope = self._supersede_scope_kind(kind, row)
            if new_scope == old_scope:
                reason = "different_project"
                why = "it belongs to a different project than the proposal."
            elif old_scope == "global":
                reason = "scope_mismatch"
                why = ("it is a global entry; a revision of a global entry must be global too "
                       "(leave project_folder empty / use scope_type global).")
            else:
                reason = "scope_mismatch"
                why = ("it belongs to a project; a revision of a project entry must be in the "
                       "same project (pass that project_folder).")
        if reason:
            return {
                "error": "supersedes_target_not_applicable",
                "supersedes": target_id,
                "kind": kind,
                "reason": reason,
                "changed": False,
                "message": f"This {kind} cannot be superseded by this proposal: {why} Nothing was written.",
            }
        return _version_guard.check(target_id, row, expected_version, example,
                                    param="supersedes_expected_version")

    def _supersede_scope_kind(self, kind: str, row: dict) -> str:
        """"global" or "project" (a project or shared scope)."""
        if kind == "playbook":
            scope_type = str(self._normalize_playbook_scope(dict(row)).get("type") or "global")
            return "global" if scope_type == "global" else "project"
        normalized = self._normalize_project_scope_for_entry(dict(row))
        has_project = self._entry_project_id(normalized) or self._entry_project_label(normalized)
        return "project" if has_project else "global"

    def _supersede_same_scope(self, kind: str, content: dict, target: dict) -> bool:
        if kind == "playbook":
            return self._same_playbook_scope(dict(content), target)
        new_row = self._normalize_project_scope_for_entry(dict(content))
        return self._entries_share_project_scope(new_row, target)

    def _supersede_lookup(self, kind: str, target_id: str) -> tuple[dict | None, str]:
        """(row, "active" | "archive") of a supersede target, or (None, "")."""
        if not target_id:
            return None, ""
        if kind == "playbook":
            row = self._read_playbook_by_id(target_id)
            if isinstance(row, dict) and not self._is_snapshot_record(row):
                return row, "active"
            return None, ""
        if kind not in {"lesson", "decision"}:
            return None, ""
        filename = "lessons.json" if kind == "lesson" else "decisions.json"
        for row in self._read_entries(self._knowledge_dir / filename, kind, migrate=False):
            if str(row.get("id") or "") == target_id and not self._is_snapshot_record(row):
                return row, "active"
        row = self._archive_current_rows(kind).get(target_id)
        if isinstance(row, dict) and not self._is_snapshot_record(row):
            return row, "archive"
        return None, ""

    def soft_archive_knowledge_tier(
        self,
        item_id: str,
        *,
        now: str | None = None,
        allow_verified: bool = False,
    ) -> dict:
        """Reversibly soft-archive a lesson/decision into the ``archived`` tier.

        This is the tier-transition primitive behind the owner-confirmed
        lifecycle archive apply path. It sets ``tier="archived"`` plus an
        ``archived_at`` timestamp and records the prior tier in
        ``archived_from_tier`` so the move can be undone. It never deletes and
        never changes ``status``.

        Fail-closed protections:
        - a ``verified`` entry is refused (``error="protected_verified"``) unless
          ``allow_verified=True`` (owner-confirmed manual archive from the dock);
        - an entry already in the ``archived`` tier is an idempotent no-op
          (``changed=False``), leaving its existing ``archived_at`` intact.

        Returns a metadata-only dict ``{id, type, changed, from_tier, to_tier,
        archived_at}`` (no bodies), or ``{"error": ...}`` if not found.
        """
        ts = now or _now_iso()
        for kind, fname in (("lesson", "lessons.json"), ("decision", "decisions.json")):
            path = self._knowledge_dir / fname
            result_box: dict[str, Any] = {}

            def _mutate_entries(entries: list[dict]) -> list[dict]:
                for entry in entries:
                    if entry.get("id") != item_id:
                        continue
                    current = entry.get("tier") if isinstance(entry.get("tier"), str) else ""
                    if current == "verified" and not allow_verified:
                        result_box["result"] = {
                            "id": item_id, "type": kind, "changed": False,
                            "from_tier": current, "to_tier": current,
                            "error": "protected_verified",
                        }
                        return entries
                    if current == "archived":
                        result_box["result"] = {
                            "id": item_id, "type": kind, "changed": False,
                            "from_tier": "archived", "to_tier": "archived",
                            "archived_at": entry.get("archived_at"),
                        }
                        return entries
                    entry["archived_from_tier"] = current
                    entry["tier"] = "archived"
                    entry["archived_at"] = ts
                    entry["last_updated"] = ts
                    self._ensure_fields(entry, kind)
                    result_box["result"] = {
                        "id": item_id, "type": kind, "changed": True,
                        "from_tier": current, "to_tier": "archived",
                        "archived_at": ts,
                    }
                    return entries
                result_box["result"] = None
                return entries

            self._update_entries(path, kind, _mutate_entries)
            result = result_box.get("result")
            if result is None:
                continue
            if result.get("changed"):
                self._audit.log(
                    "write",
                    "knowledge/lifecycle_archive",
                    detail=f"{kind} {item_id}: {result.get('from_tier') or 'none'} -> archived",
                )
            return result
        return {"error": f"Item not found: {item_id}"}

    def restore_lifecycle_archive(
        self,
        item_id: str,
        *,
        now: str | None = None,
    ) -> dict:
        """Undo a lifecycle soft archive: move an ``archived`` entry back.

        Restores the entry to its recorded prior tier (``archived_from_tier``,
        falling back to ``staging``) and clears the archive markers. A
        non-archived entry is an idempotent no-op (``changed=False``). Returns a
        metadata-only dict, or ``{"error": ...}`` if not found.
        """
        ts = now or _now_iso()
        for kind, fname in (("lesson", "lessons.json"), ("decision", "decisions.json")):
            path = self._knowledge_dir / fname
            result_box: dict[str, Any] = {}

            def _mutate_entries(entries: list[dict]) -> list[dict]:
                for entry in entries:
                    if entry.get("id") != item_id:
                        continue
                    current = entry.get("tier") if isinstance(entry.get("tier"), str) else ""
                    if current != "archived":
                        result_box["result"] = {
                            "id": item_id, "type": kind, "changed": False,
                            "from_tier": current, "to_tier": current,
                        }
                        return entries
                    prior = entry.get("archived_from_tier")
                    to_tier = prior if prior in {"staging", "verified"} else "staging"
                    entry["tier"] = to_tier
                    entry.pop("archived_at", None)
                    entry.pop("archived_from_tier", None)
                    entry["last_updated"] = ts
                    self._ensure_fields(entry, kind)
                    result_box["result"] = {
                        "id": item_id, "type": kind, "changed": True,
                        "from_tier": "archived", "to_tier": to_tier,
                    }
                    return entries
                result_box["result"] = None
                return entries

            refusal = self._capacity_refusal(
                lambda: self._update_entries(
                    path, kind, _mutate_entries,
                    capacity_ctx=_capacity.CapacityContext(on_queue_full="refuse"),
                ),
                item_id,
            )
            if refusal is not None:
                return refusal
            result = result_box.get("result")
            if result is None:
                continue
            if result.get("changed"):
                self._audit.log(
                    "write",
                    "knowledge/lifecycle_restore",
                    detail=f"{kind} {item_id}: archived -> {result.get('to_tier')}",
                )
            return result
        restored = self._restore_from_overflow_archive(item_id, ts)
        if restored is not None:
            return restored
        return {"error": f"Item not found: {item_id}"}

    def _restore_from_overflow_archive(self, item_id: str, ts: str) -> dict | None:
        """Put an archived row back into its active file, or None when it is not archived.

        A soft-archived row returns to its prior tier. The V cap and the review
        queue ceiling refuse with typed errors and nothing written. The archive
        keeps its line (append-only); readers prefer the active row. Snapshots
        are immutable history and are never restored.
        """
        for kind, fname in (("lesson", "lessons.json"), ("decision", "decisions.json")):
            row = self._archived_only_rows(kind).get(item_id)
            if row is None:
                continue
            if self._is_snapshot_record(row):
                return {
                    "error": "snapshot_immutable",
                    "item_id": item_id,
                    "message": "history snapshots stay in the archive; read them via get_knowledge_history",
                }
            entry = {k: v for k, v in row.items() if k not in self._OVERFLOW_FIELDS}
            from_tier = entry.get("tier") if isinstance(entry.get("tier"), str) else ""
            if from_tier == "archived":
                prior = entry.get("archived_from_tier")
                entry["tier"] = prior if prior in {"staging", "verified"} else "staging"
                entry.pop("archived_at", None)
                entry.pop("archived_from_tier", None)
            entry["last_updated"] = ts
            entry = self._ensure_fields(entry, kind)
            result_box: dict[str, Any] = {}

            def _mutate_entries(entries: list[dict]) -> list[dict]:
                if any(str(e.get("id") or "") == item_id for e in entries):
                    result_box["result"] = {
                        "id": item_id, "type": kind, "changed": False,
                        "from_tier": from_tier, "to_tier": from_tier,
                    }
                    return entries
                entries.append(entry)
                result_box["result"] = {
                    "id": item_id, "type": kind, "changed": True,
                    "from_tier": from_tier, "to_tier": entry.get("tier"),
                    "status": entry.get("status", "active"),
                    "from_overflow_archive": True,
                }
                return entries

            path = self._knowledge_dir / fname
            refusal = self._capacity_refusal(
                lambda: self._update_entries(
                    path, kind, _mutate_entries,
                    capacity_ctx=_capacity.CapacityContext(on_queue_full="refuse"),
                ),
                item_id,
            )
            if refusal is not None:
                return refusal
            result = result_box["result"]
            if result.get("changed"):
                self._audit.log(
                    "write",
                    "knowledge/lifecycle_restore",
                    detail=f"{kind} {item_id}: overflow archive -> {result.get('to_tier')}",
                )
            return result
        return None

    def review_knowledge(self, knowledge_id: str) -> dict:
        """Mark a lesson, decision, or playbook as reviewed without changing its content."""
        item_type, item = self._find_item_by_id(knowledge_id)
        if item is None or item_type not in {"lesson", "decision", "playbook"}:
            return {"error": f"Item not found: {knowledge_id}"}

        item = self.mark_validated_knowledge(
            knowledge_id,
            source_agent="owner",
            validated_at=_now_iso(),
            increment_access=True,
        )
        if item.get("error"):
            return item
        self._audit.log("write", "knowledge/review", detail=knowledge_id)
        return item

    def merge_knowledge(
        self,
        primary_id: str,
        secondary_id: str,
        *,
        primary_expected_version: int | None = None,
        secondary_expected_version: int | None = None,
    ) -> dict:
        """Merge secondary into primary, then archive the secondary item.

        The expected versions (optional here, required over MCP) are checked
        inside the commit locks before any write; a stale one returns
        ``version_conflict``.
        """
        refusal = self._merge_knowledge_locked(
            primary_id, secondary_id,
            primary_expected_version=primary_expected_version,
            secondary_expected_version=secondary_expected_version,
            _validate_only=True,
        )
        if refusal is not None:
            return refusal
        with self._review_locks():
            return self._merge_knowledge_locked(
                primary_id, secondary_id,
                primary_expected_version=primary_expected_version,
                secondary_expected_version=secondary_expected_version,
            )

    def _merge_knowledge_locked(self, primary_id: str, secondary_id: str, *,
                                primary_expected_version: int | None,
                                secondary_expected_version: int | None,
                                _validate_only: bool = False) -> dict | None:
        if primary_id == secondary_id:
            return {"error": "Cannot merge an item with itself"}

        lessons, decisions, playbooks = self._read_link_collections(migrate=not _review_boundary.mcp_origin())
        primary_type, primary = self._find_item_in_collections(primary_id, lessons, decisions, playbooks)
        secondary_type, secondary = self._find_item_in_collections(secondary_id, lessons, decisions, playbooks)

        if primary is None:
            return {"error": f"Primary item not found: {primary_id}"}
        if secondary is None:
            return {"error": f"Secondary item not found: {secondary_id}"}
        for item_id, row in ((primary_id, primary), (secondary_id, secondary)):
            if _review_boundary.refuses_decision(row):
                return _review_boundary.refusal(item_id, action="merge")
        if primary.get("status") != "active":
            return {"error": f"Primary item is not active (status={primary.get('status')})"}
        if secondary.get("status") != "active":
            return {"error": f"Secondary item is not active (status={secondary.get('status')})"}
        for item_id, item_type, row in ((primary_id, primary_type, primary), (secondary_id, secondary_type, secondary)):
            if _pinning.mcp_refuses(row):
                return _pinning.refusal(item_id, str(item_type), row)
        for item_id, row, expected, param in (
            (primary_id, primary, primary_expected_version, "primary_expected_version"),
            (secondary_id, secondary, secondary_expected_version, "secondary_expected_version"),
        ):
            if expected is None:
                continue
            current = _version_guard.current_version(row)
            wanted = _version_guard.parse(expected)
            if wanted is _version_guard.INVALID:
                return _version_guard.invalid(item_id, expected, current, param=param)
            if wanted != current:
                return _version_guard.conflict(item_id, wanted if wanted is not None else -1, current,
                                               param=param)

        if _validate_only:
            # Refusals need not create lock files; repeat every check inside
            # the commit locks so the preflight is never the authority.
            return None
        primary_related = set(primary.get("related_ids", []))
        transferred = []
        secondary_related = list(secondary.get("related_ids", []))

        for related_id in secondary_related:
            if related_id in (primary_id, secondary_id):
                continue
            if related_id not in primary_related:
                primary_related.add(related_id)
                transferred.append(related_id)

        primary_related.discard(primary_id)
        primary_related.discard(secondary_id)
        merged_primary_related = sorted(primary_related)

        related_types: dict[str, str] = {}
        for related_id in secondary_related:
            if related_id in (primary_id, secondary_id):
                continue
            related_type, related_item = self._find_item_in_collections(
                related_id, lessons, decisions, playbooks
            )
            if related_item is None or related_type is None:
                continue
            if _review_boundary.mcp_origin() or _pinning.is_pinned(related_item):
                # MCP guards only the two operands; neighbors retain their links
                # to the merged-away entry, which remains readable by id.
                continue
            related_types[related_id] = related_type

        def _merge_primary(entry: dict) -> dict:
            current_related = set(entry.get("related_ids", []))
            current_related.update(merged_primary_related)
            current_related.discard(primary_id)
            current_related.discard(secondary_id)
            entry["related_ids"] = sorted(current_related)
            return entry

        updated_primary = self._update_merge_operand(primary_type, primary_id, _merge_primary)
        if updated_primary is None:
            return {"error": f"Primary item not found: {primary_id}"}

        # Only Owner-local merges retarget unpinned neighbors.
        for related_id, related_type in related_types.items():
            def _retarget_related(entry: dict, *, _related_id: str = related_id) -> dict:
                related_ids = set(entry.get("related_ids", []))
                related_ids.discard(secondary_id)
                related_ids.discard(_related_id)
                related_ids.add(primary_id)
                entry["related_ids"] = sorted(related_ids)
                return entry

            self._update_knowledge_item(related_type, related_id, _retarget_related)

        ts = _now_iso()

        def _archive_secondary(entry: dict) -> dict:
            entry["status"] = "outdated"
            entry["merged_into"] = primary_id
            entry["last_updated"] = ts
            return entry

        updated_secondary = self._update_merge_operand(
            secondary_type, secondary_id, _archive_secondary, keep_ids=frozenset({primary_id})
        )
        if updated_secondary is None:
            return {"error": f"Secondary item not found: {secondary_id}"}
        self._audit.log(
            "write",
            "knowledge/merge",
            detail=f"{secondary_type}:{secondary_id} -> {primary_type}:{primary_id}",
        )

        return {
            "success": True,
            "primary_id": primary_id,
            "secondary_id": secondary_id,
            "secondary_archived": True,
            "related_ids_transferred": len(transferred),
            "primary_title": self._knowledge_title(primary_type, updated_primary),
            "secondary_title": self._knowledge_title(secondary_type, updated_secondary),
        }

    def _read_link_collections(self, *, migrate: bool = True) -> tuple[list[dict], list[dict], list[dict]]:
        lessons = self._read_entries(self._knowledge_dir / "lessons.json", "lesson", migrate=migrate)
        decisions = self._read_entries(self._knowledge_dir / "decisions.json", "decision", migrate=migrate)
        playbooks = self._export_playbooks()
        return lessons, decisions, playbooks

    def _find_item_in_collections(
        self,
        item_id: str,
        lessons: list[dict],
        decisions: list[dict],
        playbooks: list[dict] | None = None,
    ) -> tuple[str | None, dict | None]:
        for item in lessons:
            if item.get("id") == item_id:
                return "lesson", item
        for item in decisions:
            if item.get("id") == item_id:
                return "decision", item
        if playbooks is not None:
            for item in playbooks:
                if item.get("id") == item_id:
                    return "playbook", item
        return None, None

    def _find_item_by_id(self, item_id: str) -> tuple[str | None, dict | None]:
        """Find a lesson, decision, playbook, or tool by id without updating access metadata."""
        if item_id.startswith("identity-"):
            for row in self.get_identity_proposals(include_decided=True):
                if row.get("id") == item_id:
                    return "identity", row
        lessons, decisions, playbooks = self._read_link_collections()
        item_type, item = self._find_item_in_collections(item_id, lessons, decisions, playbooks)
        if item_type is not None:
            return item_type, item
        # Fall through to tools registry
        for tool in self._read_tools():
            if tool.get("id") == item_id:
                return "tool", tool
        return None, None

    def _update_merge_operand(self, item_type: str, item_id: str, mutator, *, keep_ids: frozenset = frozenset()) -> dict | None:
        """An MCP merge writes only an operand, never migrates or archives peers.

        Owner-local merges retain the ordinary capacity/link maintenance path.
        The caller holds the review locks and has checked both operand versions.
        """
        if not _review_boundary.mcp_origin() or item_type == "playbook":
            return self._update_knowledge_item(item_type, item_id, mutator, keep_ids=keep_ids)
        from copy import deepcopy

        from .storage import ReadOnlyStoreError, SkipWrite, _update_json, knowledge_write_allowed

        if self._read_only:
            raise ReadOnlyStoreError("read-only handle: refused merge write")
        if item_type not in {"lesson", "decision"}:
            return None
        path = self._knowledge_dir / ("lessons.json" if item_type == "lesson" else "decisions.json")
        result: dict[str, dict] = {}
        unpinned: list[str] = []

        def _locked(rows):
            if not isinstance(rows, list):
                raise SkipWrite
            for idx, raw in enumerate(rows):
                if not isinstance(raw, dict) or raw.get("id") != item_id:
                    continue
                entry = self._entries_for_locked_mutation([deepcopy(raw)], item_type)[0]
                before = deepcopy(entry)
                updated = mutator(entry)
                if updated is None:
                    updated = entry
                unpinned[:] = _pinning.clear_stale([updated])
                result["row"] = updated
                if updated == before:
                    raise SkipWrite
                rows[idx] = self._entries_for_storage([updated], item_type)[0]
                return rows
            raise SkipWrite

        with knowledge_write_allowed():
            _update_json(path, _locked, default=[])
        if unpinned:
            _pinning.audit_auto_unpin(self, item_type, unpinned, reason="no_longer_trusted")
        return result.get("row")

    def _update_knowledge_item(
        self, item_type: str, item_id: str, mutator, *, keep_ids: frozenset = frozenset()
    ) -> dict | None:
        """Update one lesson, decision, or playbook without stale whole-list writes."""
        if item_type == "playbook":
            return self._update_playbook_file_by_id(item_id, mutator)
        if item_type not in {"lesson", "decision"}:
            return None

        filename = "lessons.json" if item_type == "lesson" else "decisions.json"
        path = self._knowledge_dir / filename
        result_box: dict[str, dict | None] = {}

        def _mutate(entries: list[dict]) -> list[dict]:
            for idx, entry in enumerate(entries):
                if entry.get("id") != item_id:
                    continue
                updated = mutator(entry)
                if updated is None:
                    updated = entry
                entries[idx] = updated
                result_box["result"] = updated
                return entries
            result_box["result"] = None
            return entries

        self._update_entries(
            path, item_type, _mutate,
            capacity_ctx=_capacity.CapacityContext(keep_ids=frozenset({item_id}) | keep_ids),
        )
        return result_box.get("result")

    def _knowledge_title(self, item_type: str | None, item: dict | None) -> str:
        if not item:
            return ""
        if item_type == "decision":
            return self._entry_identity_text(item, "decision")
        if item_type == "playbook":
            return item.get("title", "")
        return item.get("summary", "")

    def _knowledge_view(self, item_type: str, item: dict) -> dict:
        # Display-only view: substitute a placeholder for any content field
        # whose decryption silently failed, so raw ciphertext is never surfaced
        # as content. Operates on a sanitized copy; the source object (and any
        # write-back of it) is untouched.
        item = self._display_sanitize_one(item, item_type)
        if item_type == "decision":
            return {
                "id": item.get("id", ""),
                "type": "decision",
                "title": self._entry_identity_text(item, "decision"),
                "choice": item.get("choice", ""),
                "rationale": item.get("reasoning", ""),
            }
        if item_type == "playbook":
            return {
                "id": item.get("id", ""),
                "type": "playbook",
                "title": item.get("title", ""),
                "triggers": item.get("triggers", []),
                "description": item.get("description", ""),
                "domain": item.get("domain", ""),
            }
        return {
            "id": item.get("id", ""),
            "type": "lesson",
            "title": item.get("summary", ""),
            "content": item.get("detail") or item.get("summary", ""),
            "domain": item.get("domain", ""),
        }

    def link_knowledge(self, id_a: str, id_b: str) -> dict:
        """Create a bidirectional link between two knowledge items (lessons, decisions, or playbooks)."""
        type_a, item_a = self._find_item_by_id(id_a)
        type_b, item_b = self._find_item_by_id(id_b)

        if item_a is None or type_a not in {"lesson", "decision", "playbook"}:
            return {"error": f"Item not found: {id_a}"}
        if item_b is None or type_b not in {"lesson", "decision", "playbook"}:
            return {"error": f"Item not found: {id_b}"}

        def _add_related(target_id: str):
            def _mutate(entry: dict) -> dict:
                related_ids = list(entry.get("related_ids") or [])
                if target_id not in related_ids:
                    related_ids.append(target_id)
                entry["related_ids"] = related_ids
                return entry
            return _mutate

        updated_a = self._update_knowledge_item(type_a, id_a, _add_related(id_b))
        updated_b = self._update_knowledge_item(type_b, id_b, _add_related(id_a))
        if updated_a is None:
            return {"error": f"Item not found: {id_a}"}
        if updated_b is None:
            return {"error": f"Item not found: {id_b}"}

        title_a = self._knowledge_title(type_a, item_a)
        title_b = self._knowledge_title(type_b, item_b)
        return {"success": True, "message": f"Linked: {title_a} ↔ {title_b}"}

    def unlink_knowledge(self, id_a: str, id_b: str) -> dict:
        """Remove the bidirectional link between two knowledge items."""
        type_a, item_a = self._find_item_by_id(id_a)
        type_b, item_b = self._find_item_by_id(id_b)

        if item_a is None or type_a not in {"lesson", "decision", "playbook"}:
            return {"error": f"Item not found: {id_a}"}
        if item_b is None or type_b not in {"lesson", "decision", "playbook"}:
            return {"error": f"Item not found: {id_b}"}

        def _remove_related(target_id: str):
            def _mutate(entry: dict) -> dict:
                entry["related_ids"] = [
                    item_id for item_id in (entry.get("related_ids") or [])
                    if item_id != target_id
                ]
                return entry
            return _mutate

        updated_a = self._update_knowledge_item(type_a, id_a, _remove_related(id_b))
        updated_b = self._update_knowledge_item(type_b, id_b, _remove_related(id_a))
        if updated_a is None:
            return {"error": f"Item not found: {id_a}"}
        if updated_b is None:
            return {"error": f"Item not found: {id_b}"}

        title_a = self._knowledge_title(type_a, item_a)
        title_b = self._knowledge_title(type_b, item_b)
        return {"success": True, "message": f"Unlinked: {title_a} ↔ {title_b}"}

    def get_related_knowledge(self, item_id: str) -> dict:
        """Return all knowledge items linked to a lesson, decision, or playbook id."""
        lessons, decisions, playbooks = self._read_link_collections()
        if self._hide_pending_playbooks():
            # strict: a pending playbook is not visible to agents, not even by id
            playbooks = [pb for pb in playbooks if not self.is_pending_playbook(pb)]
        item_type, item = self._find_item_in_collections(item_id, lessons, decisions, playbooks)
        if item is None or item_type is None:
            return {"error": f"Item not found: {item_id}"}

        # By-id read: every row comes back, labelled with its eligibility.
        index = self._recall_supersede_index()

        def _view(kind: str, row: dict) -> dict:
            return _recall_policy.label(
                self._knowledge_view(kind, row), _recall_policy.classify(row, index)
            )

        related = []
        for related_id in item.get("related_ids", []):
            related_type, related_item = self._find_item_in_collections(
                related_id,
                lessons,
                decisions,
                playbooks,
            )
            if related_item is not None and related_type is not None:
                related.append(_view(related_type, related_item))

        return {
            "source": _view(item_type, item),
            "related": related,
            "total": len(related),
        }
