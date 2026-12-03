"""Engram — AI 记忆印记，核心读写库。"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from copy import deepcopy
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

from . import applies_when as _applies_when
from . import capacity as _capacity
from .storage import ReadOnlyStoreError
from . import strict_mode as _strict_mode
from . import tombstones as _tombstones
from . import provenance as _provenance
from . import recall_policy as _recall_policy
from . import write_provenance as _write_provenance
from . import dedup_review as _dedup_review
from . import pinning as _pinning
from . import review_boundary as _review_boundary

# (store root, cycle ids) pairs already reported, so a cycle warns once per process.
_SUPERSEDE_CYCLES_WARNED: set[tuple[str, frozenset]] = set()

# All constants and I/O utilities live in storage.py — re-exported here
# for backward compatibility (tests import from piia_engram.core).
from .storage import (  # noqa: F401 — re-exports
    CONFLICT_C_CEILING,
    CONFLICT_Q_THRESHOLD,
    DEFAULT_TRUST_BOUNDARIES,
    DECISION_TRIGGERS,
    DOMAIN_KEYWORDS,
    ENCRYPTED_PROFILE_FIELDS,
    FIELD_WEIGHTS,
    LESSON_TRIGGERS,
    MAX_KNOWLEDGE_ENTRIES,
    MEMORY_RISK_LEVELS,
    MEMORY_STATES,
    OWNER_ONLY_PROVENANCE_FIELDS,
    PLAYBOOK_TRIGGERS,
    SCHEMA_VERSION,
    SEARCH_RELEVANCE_THRESHOLD,
    SIMILARITY_DUPLICATE_THRESHOLD,
    SIMILARITY_THRESHOLD,
    _SUPPLEMENT_MARKERS,
    STALE_KNOWLEDGE_DAYS,
    TOOL_CATEGORIES,
    UNTRUSTED_TRUST_FIELDS,
    _AFFIRMATION_MARKERS,
    _ALIAS_LOOKUP,
    _ALLOWED_PLAYBOOK_UPDATE_FIELDS,
    _ALLOWED_PREFERENCES_FIELDS,
    _ALLOWED_PROFILE_FIELDS,
    _ALLOWED_QUALITY_FIELDS,
    _ALLOWED_TOOL_UPDATE_FIELDS,
    _ALLOWED_TRUST_FIELDS,
    _ENGRAM_DIR_NAME,
    _LEGACY_DIR_NAME,
    _NEGATION_MARKERS,
    _TERM_ALIASES,
    _atomic_write_json,
    _engram_root,
    detect_data_fragmentation,
    _now_iso,
    _parse_iso,
    _project_id,
    _project_id_aliases,
    _read_json,
    _update_json,
    _write_json,
    _append_jsonl_lines,
    _read_jsonl_rows,
    _OVERFLOW_BATCH,
    DataCorruptionError,
    SkipWrite,
    knowledge_write_allowed,
    strip_untrusted_trust_fields,
    non_quarantining_reads,
)
from .retrieval import RetrievalMixin
from .context import ContextMixin
from .context import EXTRACTION_PROMPT, extract_knowledge  # noqa: F401
from .reconcile import ReconcileMixin
from .reports import ReportsMixin
from .contexts import ContextStoreMixin
from .import_export import ImportExportMixin
from .knowledge_ops import KnowledgeOpsMixin
from .playbooks import PlaybookMixin
from .tools_registry import ToolRegistryMixin
from .encoding_repair import normalize_entry_text
from .identity_review import IdentityReviewMixin
# Compat helpers re-exported for backward compatibility (tests import these
# from piia_engram.core directly).
from .compat import (  # noqa: F401
    export_to_openclaw,
    hermes_handoff_payload,
    import_from_openclaw,
    migrate_from_oca_memory,
)


@dataclass
class CapacityOutcome:
    """What the capacity rules did during one knowledge write."""

    archived: list[tuple[str, str]] = field(default_factory=list)  # (id, reason)
    placed_ids: list[str] = field(default_factory=list)
    promoted_supersedes: list[tuple[str, str]] = field(default_factory=list)

    @property
    def archived_ids(self) -> list[str]:
        """Rows moved for capacity reasons (history snapshots are not a capacity event)."""
        return [
            row_id for row_id, reason in self.archived if reason != _capacity.REASON_SNAPSHOT
        ]


def _strip_untrusted_freshness_provenance(entry: dict[str, Any]) -> None:
    """Remove trust/evidence claims from ordinary core dict writes."""
    evidence = entry.get("evidence")
    if (
        isinstance(evidence, dict)
        and str(evidence.get("source_type") or "").strip() == "session_digest"
    ):
        entry.pop("evidence", None)

    for field in OWNER_ONLY_PROVENANCE_FIELDS:
        entry.pop(f"provenance.{field}", None)

    provenance = entry.get("provenance")
    if not isinstance(provenance, dict):
        return
    clean = dict(provenance)
    for field in OWNER_ONLY_PROVENANCE_FIELDS:
        clean.pop(field, None)
    entry["provenance"] = clean



# ---------------------------------------------------------------------------
# Engram Core Class
# ---------------------------------------------------------------------------

class BackupFailedError(RuntimeError):
    """Raised when a pre-upgrade backup fails AND a schema migration is pending,
    so init is halted rather than migrating the irreplaceable store unprotected.
    """


class Engram(
    IdentityReviewMixin,
    ImportExportMixin,
    RetrievalMixin,
    ContextMixin,
    ReconcileMixin,
    ReportsMixin,
    ContextStoreMixin,
    PlaybookMixin,
    ToolRegistryMixin,
    KnowledgeOpsMixin,
):
    """Read/write interface to the user's global Engram."""

    def __init__(self, root: Path | None = None, *, read_only: bool = False,
                 store_mode: str = "production"):
        from contextlib import nullcontext
        from .isolated_store import root_mode

        candidate = root or _engram_root()
        self._store_mode = root_mode(candidate, store_mode)

        with non_quarantining_reads() if read_only else nullcontext():
            self._initialize(candidate, read_only=read_only)

    def _read_store_mode(self) -> str:
        from .isolated_store import root_mode

        return root_mode(self.root, self._store_mode)

    def _initialize(self, root: Path | None, *, read_only: bool):
        # read_only: open the store for a guaranteed zero-write read — e.g. a
        # local desktop client that only needs a resume brief and must never
        # mutate the store. Skips the session-state stamp, structure
        # creation (mkdir / schema_version / migration / trust boundaries), the
        # audit log, and the encryption index purge — so the store root is never
        # mutated. Reads still work; they tolerate missing optional dirs.
        self._read_only = read_only
        self.root = root or _engram_root()
        self._identity_dir = self.root / "identity"
        self._knowledge_dir = self.root / "knowledge"
        self._playbooks_dir = self.root / "playbooks"
        self._projects_dir = self.root / "projects"
        self._exports_dir = self.root / "exports"
        self._environment_dir = self.root / "environment"

        # Encryption engine (transparent when ENGRAM_SECRET is not set)
        from piia_engram.crypto import EncryptionEngine
        secret = os.environ.get("ENGRAM_SECRET", "").strip()
        self._crypto = EncryptionEngine(secret if secret else None)
        # Corpus encryption key (derived once, reused for all entry I/O)
        self._corpus_key: bytes = b""
        if self._crypto.enabled:
            from .hooks._spool_protection import (
                POLICY_GATE_WAIT_SECONDS, ProtectionError, _ensure_required_locked,
                _required_marker, policy_gate, read_salt,
            )

            def initialize_salt():
                # Writable callers hold the enablement gate and recheck salt/marker
                # after acquisition. Read-only callers never create either file.
                salt_path = self.root / ".corpus_salt"
                salt = b""
                if salt_path.is_file() and not salt_path.is_symlink():
                    with salt_path.open("rb") as handle:
                        salt = handle.read(17)
                    if len(salt) != 16:
                        if self._has_existing_ciphertext():
                            raise RuntimeError(
                                f".corpus_salt in {self.root} is corrupted "
                                f"({len(salt)} bytes, expected 16). Encrypted "
                                "corpus data (enc:v2c:) exists — restore the "
                                "original .corpus_salt from backup."
                            )
                        if not read_only:
                            salt = os.urandom(16)
                            _ensure_required_locked(self.root)
                            self._atomic_write_bytes(salt_path, salt)
                        else:
                            salt = b""
                else:
                    if self._has_existing_ciphertext():
                        raise RuntimeError(
                            f".corpus_salt is missing from {self.root} but encrypted "
                            "corpus data (enc:v2c:) exists. Restore the original "
                            ".corpus_salt file to recover your data. Creating a new "
                            "salt would make existing data permanently unreadable."
                        )
                    if not read_only:
                        salt = os.urandom(16)
                        _ensure_required_locked(self.root)
                        self._atomic_write_bytes(salt_path, salt)
                if salt and not read_only:
                    _ensure_required_locked(self.root)
                return salt

            if read_only:
                salt = initialize_salt()
            else:
                try:
                    salt = read_salt(self.root)
                except ProtectionError:
                    salt = b""
                # Normal encrypted opens are readers of these immutable signals.
                # Only one-time creation/replacement needs the exclusive gate.
                if not salt or not _required_marker(self.root):
                    with policy_gate(self.root, timeout=POLICY_GATE_WAIT_SECONDS):
                        salt = initialize_salt()
            if salt:
                self._corpus_key = self._crypto.derive_corpus_key(salt)
            # A plaintext hybrid search index left over from a pre-encryption
            # run would keep the decrypted bodies readable on disk even though
            # all new writes are encrypted. Purge it on init so enabling
            # encryption can't be silently undermined by a stale index
            # (Codex a5 round-2 P1-2). purge_search_index is provided by the
            # RetrievalMixin.
            try:
                if not read_only:
                    self.purge_search_index()
            except RuntimeError:
                # Fail-closed: a plaintext index survived purge under encryption
                # (Codex a5 round-3 O2). Refuse to construct the engram rather
                # than leave decrypted bodies readable on disk.
                raise
            except Exception:
                # Tolerate MRO/availability surprises — the purge is a
                # best-effort defensive step for everything except the
                # fail-closed condition above.
                pass

        # Audit logger: a local, tamper-evident audit.log is ON BY DEFAULT so
        # every identity/knowledge write leaves a trail the owner can inspect.
        # This is a *local file only* — never network/telemetry; telemetry
        # remains opt-in / off by default and is unrelated to this trail.
        # Opt out explicitly with ENGRAM_AUDIT=0/false/no/off. Under
        # ENGRAM_TEST=1 audit defaults OFF (suite isolation, same carve-out as
        # data-fragmentation detection below) so the test suite doesn't litter
        # every temp root with an audit.log; tests that need it set
        # ENGRAM_AUDIT=1 explicitly.
        from piia_engram.audit import AuditLogger
        _audit_env = os.environ.get("ENGRAM_AUDIT", "").strip().lower()
        if read_only:
            audit_enabled = False  # a zero-write open never appends audit.log
        elif _audit_env in ("1", "true", "yes", "on"):
            audit_enabled = True
        elif _audit_env in ("0", "false", "no", "off"):
            audit_enabled = False
        else:
            _audit_in_test = os.environ.get("ENGRAM_TEST", "").strip().lower() in (
                "1", "true", "yes",
            )
            audit_enabled = not _audit_in_test
        self._audit = AuditLogger(
            log_path=self.root / "audit.log" if audit_enabled else None,
            enabled=audit_enabled,
        )

        # Data fragmentation detection — warn, don't silently split.
        # Skip in test environments (ENGRAM_TEST=1) to avoid noisy warnings
        # when a temporary ENGRAM_DIR coexists with the real ~/.engram.
        # Replay roots only inspect their dedicated data area, including on startup.
        if (self._store_mode == "replay_experience"
                or os.environ.get("ENGRAM_TEST", "").strip().lower() in ("1", "true", "yes")):
            self.data_orphans: list[str] = []
        else:
            self.data_orphans = detect_data_fragmentation(self.root)
        if self.data_orphans:
            logger.warning(
                "DATA FRAGMENTATION: active root is %s but data also "
                "exists at: %s — knowledge may be incomplete!",
                self.root, ", ".join(self.data_orphans),
            )

        # Auto-backup before any migration: snapshot the user's data the FIRST time
        # the store is opened under a NEWER Engram version, so an upgrade migration
        # can never silently lose or corrupt the irreplaceable memory. Best-effort (a
        # failure warns, never blocks); opt out with ENGRAM_NO_AUTO_BACKUP=1. Skipped
        # under ENGRAM_TEST=1 for suite isolation (same carve-out as the audit above);
        # the dedicated test drives _maybe_backup_on_upgrade() directly.
        if not read_only and os.environ.get("ENGRAM_TEST", "").strip().lower() not in (
            "1", "true", "yes",
        ):
            self._maybe_backup_on_upgrade()

        # Directory/file creation (mkdir, schema_version, migration, trust
        # boundaries) is a write — skip it for a read-only open.
        if not read_only:
            self._ensure_structure()

        # v3.30 mechanism (1): unclean-exit detection.
        # Each Engram() init stamps session_state.json with current pid +
        # last_clean_exit=False. Normal shutdown rewrites it with True
        # via _mark_clean_exit. If a later instance sees the previous
        # state was last_clean_exit=False, doctor (mechanism 1) surfaces
        # "previous session may have ended unexpectedly". This is the
        # crash-recovery user-visible signal — the data itself is already
        # safe thanks to _atomic_write_json + portalocker.
        if not read_only:
            try:
                self._mark_session_start()
            except Exception:
                pass  # Best-effort; never block init.

    def _maybe_backup_on_upgrade(self) -> None:
        """Snapshot the user's data store once when first opened under a NEWER Engram
        version — BEFORE any schema/field migration can touch it — so an upgrade can
        never silently lose or corrupt the irreplaceable memory.

        Best-effort by default (a failure warns but never blocks). The one exception:
        if a backup fails *and a schema migration is actually pending*, init is halted
        rather than migrating the store unprotected. Opt out with ENGRAM_NO_AUTO_BACKUP=1.
        """
        if self._read_only:
            return
        if os.environ.get("ENGRAM_NO_AUTO_BACKUP", "").strip().lower() in (
            "1", "true", "yes", "on",
        ):
            return
        try:
            from piia_engram import __version__ as current_version
        except Exception:
            return
        state_path = self.root / ".backup_state.json"
        meta = _read_json(state_path, allow_corrupt=True)  # {} if missing/corrupt; never raises
        last_version = (
            str(meta.get("last_backed_up_version", "") or "")
            if isinstance(meta, dict)
            else ""
        )
        if not self._is_upgrade(last_version, current_version):
            return  # unchanged or a downgrade — no newer migration to protect against

        # Only back up if there is real memory to protect — skip a brand-new/empty
        # store (nothing to lose; just record the version so we don't back up later).
        if not self._store_has_user_data():
            self._record_backup_version(current_version)
            return

        try:
            self._backup_store(current_version)
        except Exception as exc:
            # A backup failed. If a real schema migration is pending, refuse to migrate
            # the irreplaceable store unprotected — halt so the user can free disk space
            # / investigate (or set ENGRAM_NO_AUTO_BACKUP=1). With no migration pending
            # the open won't mutate data, so stay best-effort and proceed.
            if self._schema_migration_pending():
                raise BackupFailedError(
                    "Engram could not back up your data before a pending schema "
                    "migration, so the upgrade was halted to avoid touching the store "
                    f"unprotected ({exc}). Free disk space and retry, or set "
                    "ENGRAM_NO_AUTO_BACKUP=1 to proceed without a backup."
                ) from exc
            logger.warning(
                "Engram auto-backup before upgrade failed (%s); no schema migration is "
                "pending, so proceeding without a fresh backup. Set "
                "ENGRAM_NO_AUTO_BACKUP=1 to silence this.", exc,
            )
            return
        # Record + prune only after a complete backup so a failed attempt retries next open.
        self._record_backup_version(current_version)
        self._prune_backups()

    @staticmethod
    def _is_upgrade(last_version: str, current_version: str) -> bool:
        """True when ``current_version`` is newer than ``last_version`` (a backup is
        due). An empty or unparseable version falls back to 'back up on any change' —
        we never silently skip protecting data because a version string looked odd.
        """
        if not last_version:
            return True  # never recorded → first open under this feature → protect

        def _tuple(v: str) -> tuple[int, ...] | None:
            parts = str(v).split(".")
            out: list[int] = []
            for p in parts:
                if not p.isdigit():
                    return None
                out.append(int(p))
            return tuple(out) if out else None

        lt, ct = _tuple(last_version), _tuple(current_version)
        if lt is None or ct is None:
            return last_version != current_version  # can't order → conservative
        return ct > lt

    def _store_has_user_data(self) -> bool:
        """True if the store holds any irreplaceable user data — knowledge, identity
        facts, playbooks, or project snapshots. Excludes default-seeded files (e.g.
        trust_boundaries) so a freshly-initialised empty store reads as nothing to
        protect.
        """
        def _has_content(p: Path) -> bool:
            try:
                return p.is_file() and p.stat().st_size > 2  # bigger than "[]"/"{}"
            except Exception:
                return False

        if _has_content(self._knowledge_dir / "lessons.json"):
            return True
        if _has_content(self._knowledge_dir / "decisions.json"):
            return True
        for name in ("profile.json", "preferences.json", "work_style.json", "quality_standards.json"):
            if _has_content(self._identity_dir / name):
                return True
        if self._playbooks_dir.is_dir() and any(self._playbooks_dir.glob("*.json")):
            return True
        if self._projects_dir.is_dir() and any(self._projects_dir.glob("*.json")):
            return True
        return False

    def _schema_migration_pending(self) -> bool:
        """True if the on-disk schema is older than the code's SCHEMA_VERSION, so a
        data-touching migration will run in _ensure_structure."""
        ver_data = _read_json(self.root / "schema_version.json", allow_corrupt=True)
        current = (
            ver_data.get("schema_version", "1.0") if isinstance(ver_data, dict) else "1.0"
        )
        return self._parse_schema_version(current) < self._parse_schema_version(SCHEMA_VERSION)

    def _backup_store(self, version: str) -> Path:
        """Copy the store's data into backups/engram-<version>-<timestamp>/, skipping
        transient logs (telemetry/audit/session/update markers) and the backups dir
        itself (never recurse). Keeps .corpus_salt so an encrypted store stays
        restorable. The copy is staged to a hidden .partial dir and atomically renamed
        into place only on full success, so a failed/partial copy never survives as a
        seemingly-valid backup.
        """
        import shutil
        from datetime import datetime

        # Sub-second + pid uniqueness so two near-simultaneous opens can't collide.
        ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        bdir = self.root / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        final = bdir / f"engram-{version}-{ts}-{os.getpid()}"
        staging = bdir / f".{final.name}.partial"
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

        # Skip operational logs, rotated generations, transient stamps, and the
        # backups dir itself: they are not irreplaceable memory, and copying the
        # ledger/audit logs made each upgrade snapshot ~6x larger than the data.
        skip_exact = {
            "backups", "audit.log", "audit.log.1", "beta_events.jsonl",
            ".update_check.json", "file_safety_ledger.jsonl",
            "file_safety_ledger.jsonl.1", "telemetry.log",
            "session_state.json", ".backup_state.json",
        }

        def _ignore(_directory: str, names: list[str]) -> set[str]:
            out: set[str] = set()
            for n in names:
                if n in skip_exact or n.endswith(".tmp") or "heartbeat" in n:
                    out.add(n)
            return out

        try:
            shutil.copytree(self.root, staging, ignore=_ignore)
            os.replace(staging, final)  # atomic rename within the same dir/filesystem
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)  # leave no partial behind
            raise
        return final

    def _record_backup_version(self, version: str) -> None:
        try:
            _write_json(self.root / ".backup_state.json", {"last_backed_up_version": version})
        except Exception:
            pass  # best-effort metadata; never block init

    def _prune_backups(self, keep: int = 3) -> None:
        """Keep the newest backup per version, capped at ``keep`` versions.

        Dir names look like ``engram-<version>-<timestamp>-<pid>``; two
        near-simultaneous opens of one version used to leave duplicate
        full-store snapshots. Override the cap via ENGRAM_UPGRADE_BACKUP_KEEP.
        """
        import shutil

        try:
            keep = max(1, int(os.environ.get("ENGRAM_UPGRADE_BACKUP_KEEP", str(keep))))
        except ValueError:
            keep = max(1, keep)
        try:
            bdir = self.root / "backups"
            if not bdir.is_dir():
                return
            backups = sorted(
                (p for p in bdir.iterdir() if p.is_dir() and p.name.startswith("engram-")),
                # name-embedded timestamp+pid breaks mtime ties deterministically
                key=lambda p: (p.stat().st_mtime, p.name),
                reverse=True,
            )
            newest_per_version: dict[str, Path] = {}
            doomed: list[Path] = []
            import re as _re
            # dir names: engram-<version>-<YYYYMMDD-HHMMSS-ffffff-pid>; the
            # version itself may contain dashes (e.g. 4.15.0-rc1), so cut at
            # the timestamp segment instead of splitting on every dash
            _name_re = _re.compile(r"^engram-(.+?)-\d{8}-\d{6}-")
            for p in backups:  # newest first
                m = _name_re.match(p.name)
                if m:
                    version = m.group(1)
                else:
                    parts = p.name.split("-")
                    version = parts[1] if len(parts) > 1 else p.name
                if version in newest_per_version:
                    doomed.append(p)  # older duplicate of a kept version
                elif len(newest_per_version) >= keep:
                    doomed.append(p)  # beyond the version cap
                else:
                    newest_per_version[version] = p
            for old in doomed:
                shutil.rmtree(old, ignore_errors=True)
        except Exception:
            pass  # pruning is best-effort

    @property
    def _session_state_path(self) -> Path:
        return self.root / "session_state.json"

    def get_unclean_exit_marker(self) -> dict | None:
        """Return the prior session's state iff it ended uncleanly.

        Returns None when:
        - no prior state exists (fresh install or first run after migration);
        - prior state recorded a clean exit (last_clean_exit=True);
        - the stored pid is the CURRENT process (so we never mis-report
          our own in-progress session as "unclean" — only the previous
          process's leftover state qualifies).

        Returns a dict with ``pid``, ``started_at``, ``last_seen_at``,
        ``last_session_id`` when the previous session ended without
        ``_mark_clean_exit`` firing (process killed, OS crashed, etc.).
        Doctor surfaces this so the user knows a checkpoint may have
        been lost (limited to the heartbeat interval, mechanism 2).
        """
        try:
            data = _read_json(self._session_state_path)
            if not isinstance(data, dict):
                return None
            if data.get("last_clean_exit"):
                return None
            pid = data.get("pid")
            if not pid:
                return None
            # The "in-progress current session" must not be reported as
            # unclean — that's the breadcrumb _mark_session_start just
            # wrote 1ms ago, not a kill survivor. ``_owns_session_state``
            # uses nonce + started_at so a fresh process that happens to
            # inherit a recycled pid won't accidentally suppress the
            # warning either (M1).
            if self._owns_session_state(data):
                return None
            return {
                "pid": pid,
                "started_at": data.get("started_at", ""),
                "last_seen_at": data.get("last_seen_at", ""),
                "last_session_id": data.get("last_session_id", ""),
            }
        except Exception:
            return None

    def _mark_session_start(self) -> None:
        """Stamp session_state.json with the new session's metadata.

        v3.30 H5 fix: also record a per-process ``session_nonce`` so we
        can later prove ownership of the on-disk breadcrumb when marking
        a clean exit. Without that nonce two Engram processes that share
        the same ``ENGRAM_DIR`` would step on each other's session
        markers — A's clean exit could erase B's unclean-exit signal.
        """
        # We deliberately don't preserve the previous file: get_unclean_exit_marker
        # is meant to be called once per init (before we overwrite the file).
        # Callers that need to surface the warning must do so on init.
        self._prev_unclean = self.get_unclean_exit_marker()
        # Per-process owner identifiers. ``session_nonce`` is the
        # canonical owner key — pid + started_at alone are not unique
        # enough across pid reuse (M1) or NTP clock skew.
        import secrets
        self._session_pid = os.getpid()
        self._session_started_at = _now_iso()
        self._session_nonce = secrets.token_hex(8)
        payload = {
            "pid": self._session_pid,
            "started_at": self._session_started_at,
            "last_seen_at": self._session_started_at,
            "last_clean_exit": False,
            "last_session_id": "",
            "session_nonce": self._session_nonce,
        }
        try:
            _write_json(self._session_state_path, payload)
        except Exception:
            pass

    def _owns_session_state(self, data: dict | None) -> bool:
        """Return True iff ``data`` on disk was written by this process.

        Owner is verified by ``session_nonce`` (preferred) with a
        ``pid + started_at`` fallback for older v3.30 files that don't
        yet have a nonce. Anything else means another process owns the
        breadcrumb and we must not touch ``last_clean_exit``.
        """
        if not isinstance(data, dict):
            return False
        my_nonce = getattr(self, "_session_nonce", None)
        on_disk_nonce = data.get("session_nonce")
        if on_disk_nonce:
            # Disk has a v3.30+ nonce.  We can only claim ownership if
            # we also have a nonce AND the two match.  During init
            # (before _mark_session_start sets our nonce) my_nonce is
            # None — that means the on-disk marker belongs to a
            # *previous* session, not ours. Returning False here lets
            # get_unclean_exit_marker correctly surface a crash even
            # when the OS has recycled the old process's pid (H1 fix).
            return bool(my_nonce) and on_disk_nonce == my_nonce
        # Pre-nonce fallback: disk has no nonce (pre-v3.30 marker).
        # We must have our own identifiers already set to make a
        # meaningful comparison; during init they're absent, so we
        # can't prove ownership and must return False (safe default).
        my_pid = getattr(self, "_session_pid", None)
        if my_pid is None:
            return False
        if data.get("pid") != my_pid:
            return False
        my_started = getattr(self, "_session_started_at", None)
        if my_started and data.get("started_at") != my_started:
            return False
        return True

    def _mark_clean_exit(self, last_session_id: str = "") -> None:
        """Stamp session_state.json with last_clean_exit=True on graceful shutdown.

        v3.30 H5 fix: only writes when the breadcrumb on disk is the one
        this process wrote at ``_mark_session_start``. If another
        Engram process has since taken over the file, we leave its
        ``last_clean_exit=False`` flag alone so its eventual crash is
        still detectable.
        """
        try:
            data = _read_json(self._session_state_path)
            if not self._owns_session_state(data if isinstance(data, dict) else None):
                # Another process owns the marker. Don't clobber it.
                return
            if not isinstance(data, dict):
                data = {}
            data.update({
                "last_clean_exit": True,
                "last_seen_at": _now_iso(),
                "last_session_id": last_session_id,
            })
            _write_json(self._session_state_path, data)
        except Exception:
            pass

    @staticmethod
    def _atomic_write_bytes(path: Path, data: bytes) -> None:
        """Write bytes atomically via temp file + fsync + rename."""
        import tempfile

        from .atomic_replace import replace_with_retry

        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            offset = 0
            while offset < len(data):
                written = os.write(fd, data[offset:])
                if written <= 0:
                    raise OSError("byte write made no progress")
                offset += written
            os.fsync(fd)
            os.close(fd)
            fd = -1
            replace_with_retry(tmp, path)
        except BaseException:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _has_existing_ciphertext(self) -> bool:
        """Quick check: do any corpus files contain enc:v2c: data?

        Scans the FULL contents of knowledge/*.json and playbooks/*.json (plus
        the playbook ``_index.json`` and execution plans) for the corpus
        encryption prefix. Used during init to fail-closed when .corpus_salt is
        missing but encrypted data exists.

        A truncated (first-4KB) scan would miss ciphertext that appears after
        the prefix window — a large lessons.json whose first entry is plaintext
        metadata but whose encrypted ``content`` lands past 4KB would be wrongly
        treated as "no ciphertext", silently minting a fresh salt and making the
        real data permanently unreadable (Codex a5 round-2 P1-3).

        ``playbooks/_index.json`` is included rather than skipped: it carries
        encrypted playbook titles, so a root whose ONLY surviving ciphertext is
        the index (e.g. partial restore) must still fail-closed instead of
        minting a fresh salt (Codex a5 round-3 O1).
        """
        from .crypto import ENC_PREFIX_V2C
        from .hooks._spool_protection import queue_needs_original_salt
        if queue_needs_original_salt(self.root):
            return True
        marker = ENC_PREFIX_V2C.encode("ascii")
        for pattern in (
            "knowledge/*.json",
            "knowledge/overflow_archive/*.jsonl",
            "playbooks/*.json",
            "playbooks/executions/*.json",
        ):
            for path in self.root.glob(pattern):
                try:
                    if marker in path.read_bytes():
                        return True
                except OSError:
                    continue
        return False

    def _ensure_structure(self) -> None:
        """Create directory structure if it doesn't exist."""
        for sub in ["identity", "knowledge", "playbooks", "projects", "exports", "compat", "contexts", "environment"]:
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        # Write schema version
        ver_path = self.root / "schema_version.json"
        if not ver_path.exists():
            _write_json(ver_path, {
                "schema_version": SCHEMA_VERSION,
                "created_at": _now_iso(),
            })
        # Auto-migrate from v1 to v2
        self._migrate_v1_to_v2()
        self._ensure_trust_boundaries()

    def _atomic_write(self, path: Path, data: Any) -> None:
        """Atomically write JSON through the shared Engram file lock.

        Under ``read_only`` this is a no-op: a read-only open is a guaranteed
        zero-write, so any lazy backfill (trust-boundary defaults, etc.) that
        routes through here keeps its in-memory value but never persists. This is
        the central guard that makes read_only bulletproof against read-time
        lazy writes (companion to the _read_entries migration guard).
        """
        if getattr(self, "_read_only", False):
            return
        _write_json(path, data)

    def _ensure_trust_boundaries(self) -> dict:
        """Backfill trust boundary defaults, including v2.2 restricted fields."""
        path = self._identity_dir / "trust_boundaries.json"
        existing = _read_json(path)
        if not isinstance(existing, dict):
            existing = {}

        changed = False
        for key, value in DEFAULT_TRUST_BOUNDARIES.items():
            if key not in existing:
                existing[key] = deepcopy(value)
                changed = True

        if changed:
            existing["updated_at"] = existing.get("updated_at") or _now_iso()
            self._atomic_write(path, existing)
        return existing

    # =====================================================================
    # Schema Migration
    # =====================================================================

    @staticmethod
    def _parse_schema_version(value: str) -> tuple[int, ...]:
        """Parse a dotted schema version into a tuple for numeric comparison.

        String comparison fails once any component reaches double digits
        (e.g. "10.0" < "2.0" lexicographically).  Tuple comparison is safe.
        """
        try:
            return tuple(int(part) for part in str(value).split("."))
        except (ValueError, AttributeError):
            return (0, 0)

    def _migrate_v1_to_v2(self) -> None:
        """Migrate from schema v1.0 to v2.0 (idempotent)."""
        ver_path = self.root / "schema_version.json"
        ver_data = _read_json(ver_path, allow_corrupt=True)
        current = ver_data.get("schema_version", "1.0") if isinstance(ver_data, dict) else "1.0"
        if self._parse_schema_version(current) >= (2, 0):
            return

        # 1) work_style.json → preferences.json (keep old file for compat)
        old_style = self.root / "identity" / "work_style.json"
        new_prefs = self.root / "identity" / "preferences.json"
        if old_style.is_file() and not new_prefs.is_file():
            data = _read_json(old_style)
            prefs = {
                "work_patterns": data.get("preferences", {}),
                "communication": data.get("communication", ""),
                "tool_preferences": {},
                "updated_at": _now_iso(),
                "migrated_from": "work_style.json",
            }
            _write_json(new_prefs, prefs)

        # 2) Initialize trust_boundaries.json if missing
        tb_path = self.root / "identity" / "trust_boundaries.json"
        if not tb_path.is_file():
            _write_json(tb_path, {
                "default_sharing": "full",
                "tool_access": {},
                "private_fields": [],
                "notes": "默认所有工具可访问全部Engram数据。可按工具或字段限制。",
                "updated_at": _now_iso(),
            })

        # 3) Bump schema version
        if not isinstance(ver_data, dict):
            ver_data = {}
        ver_data["schema_version"] = "2.0"
        ver_data["migrated_at"] = _now_iso()
        _write_json(ver_path, ver_data)

    # =====================================================================
    # Identity — who the user is
    # =====================================================================

    def get_profile(self, safe: bool = False) -> dict:
        profile = _read_json(self._identity_dir / "profile.json")
        profile = self._crypto.decrypt_fields(profile, ENCRYPTED_PROFILE_FIELDS)
        if safe:
            # The safe projection must NEVER surface the inherently-sensitive
            # encrypted PII fields (email/phone/real_name/id_number/...), even
            # when the user has not configured restricted_fields (which defaults
            # to []). These fields are encrypted at rest precisely because they
            # are private, so a "safe" read — used by resource_profile, shareable
            # reports, and the non-owner facet path — strips them unconditionally,
            # unioned with any user-configured restricted_fields. (Code review
            # 2026-06-23 S2-1/A1-1: empty restricted_fields let safe=True leak PII.)
            tb = self.get_trust_boundaries()
            restricted = set(tb.get("restricted_fields", [])) | set(ENCRYPTED_PROFILE_FIELDS)
            profile = {key: value for key, value in profile.items() if key not in restricted}
        self._audit.log("read", "identity/profile")
        return profile

    def get_safe_profile(self) -> dict:
        """Return profile with trust_boundaries.restricted_fields filtered out."""
        return self.get_profile(safe=True)

    @staticmethod
    def _filter_allowed(updates: dict, allowed: frozenset) -> tuple[dict, list[str]]:
        """Return (filtered_updates, rejected_keys)."""
        rejected = [k for k in updates if k not in allowed]
        filtered = {k: v for k, v in updates.items() if k in allowed}
        return filtered, rejected

    def update_profile(self, updates: dict, source_tool: str = "") -> None:
        """Merge updates into the user profile.

        ``description`` uses append semantics: new tokens that are not
        already present are appended so that markers from multiple tools
        coexist rather than overwriting each other.

        Field-level provenance is tracked in ``_provenance`` so callers
        can determine which tool last touched each field.
        """
        if _review_boundary.mcp_origin():
            return self.propose_identity("profile", updates, source_tool=source_tool)
        updates, rejected = self._filter_allowed(updates, _ALLOWED_PROFILE_FIELDS)
        if rejected:
            self._audit.log("warn", "identity/profile",
                            detail=f"rejected unknown fields: {rejected}")
        if not updates:
            return
        updates = self._repair_incoming_text(dict(updates))
        path = self._identity_dir / "profile.json"

        def _mutate(profile):
            if not isinstance(profile, dict):
                profile = {}
            profile = self._crypto.decrypt_fields(profile, ENCRYPTED_PROFILE_FIELDS)

            if "description" in updates and profile.get("description"):
                old_desc = profile["description"]
                new_desc = updates["description"]
                if not new_desc:
                    updates["description"] = old_desc
                else:
                    existing_parts = set(old_desc.split())
                    new_parts = [p for p in new_desc.split() if p not in existing_parts]
                    if new_parts:
                        updates["description"] = old_desc + " " + " ".join(new_parts)
                    else:
                        updates["description"] = old_desc

            now = _now_iso()

            provenance = profile.get("_provenance", {})
            for key in updates:
                if key not in ("updated_at",):
                    provenance[key] = {"by": source_tool or "unknown", "at": now}

            profile.update(updates)
            profile["updated_at"] = now
            profile["_provenance"] = provenance
            if source_tool:
                profile["_last_updated_by"] = source_tool
            return self._crypto.encrypt_fields(profile, ENCRYPTED_PROFILE_FIELDS)

        _update_json(path, _mutate, default={})
        self._audit.log("write", "identity/profile", detail=str(list(updates.keys())))

    def get_work_style(self) -> dict:
        return _read_json(self._identity_dir / "work_style.json")

    def update_work_style(self, updates: dict) -> None:
        if _review_boundary.mcp_origin():
            return self.propose_identity("work_style", updates)
        updates = self._repair_incoming_text(dict(updates))
        def _mutate(style):
            if not isinstance(style, dict):
                style = {}
            style.update(updates)
            style["updated_at"] = _now_iso()
            return style

        _update_json(self._identity_dir / "work_style.json", _mutate, default={})

    # -- Preferences (v2.0, replaces work_style) --

    def get_preferences(self) -> dict:
        """Get user preferences (v2.0). Falls back to work_style.json if needed."""
        prefs = _read_json(self._identity_dir / "preferences.json")
        if prefs:
            return prefs
        # Fallback: read old work_style.json
        old = self.get_work_style()
        if old:
            return {
                "work_patterns": old.get("preferences", {}),
                "communication": old.get("communication", ""),
                "tool_preferences": {},
            }
        return {}

    def update_preferences(self, updates: dict) -> None:
        if _review_boundary.mcp_origin():
            return self.propose_identity("preferences", updates)
        updates, rejected = self._filter_allowed(updates, _ALLOWED_PREFERENCES_FIELDS)
        if rejected:
            self._audit.log("warn", "identity/preferences",
                            detail=f"rejected unknown fields: {rejected}")
        if not updates:
            return
        updates = self._repair_incoming_text(dict(updates))
        path = self._identity_dir / "preferences.json"

        def _mutate(prefs):
            if not isinstance(prefs, dict):
                prefs = self.get_preferences()
            prefs.update(updates)
            prefs["updated_at"] = _now_iso()
            return prefs

        _update_json(path, _mutate, default={})

    # -- Trust Boundaries (v2.0, new) --

    def get_trust_boundaries(self) -> dict:
        """The trust boundaries with any missing default filled in memory.

        A read never writes identity/trust_boundaries.json: the store's own
        initialisation backfills the file, update_trust_boundaries changes it.
        """
        existing = _read_json(self._identity_dir / "trust_boundaries.json")
        view = dict(existing) if isinstance(existing, dict) else {}
        for key, value in DEFAULT_TRUST_BOUNDARIES.items():
            if key not in view:
                view[key] = deepcopy(value)
        return view

    def update_trust_boundaries(self, updates: dict) -> None:
        if _review_boundary.mcp_origin():
            return self.propose_identity("trust_boundaries", updates)
        updates, rejected = self._filter_allowed(updates, _ALLOWED_TRUST_FIELDS)
        if rejected:
            self._audit.log("warn", "identity/trust_boundaries",
                            detail=f"rejected unknown fields: {rejected}")
        if not updates:
            return
        path = self._identity_dir / "trust_boundaries.json"

        def _mutate(tb):
            if not isinstance(tb, dict):
                tb = {}
            tb.update(updates)
            tb["updated_at"] = _now_iso()
            return tb

        _update_json(path, _mutate, default={})

    def get_quality_standards(self) -> dict:
        return _read_json(self._identity_dir / "quality_standards.json")

    def update_quality_standards(self, updates: dict) -> None:
        if _review_boundary.mcp_origin():
            return self.propose_identity("quality_standards", updates)
        updates, rejected = self._filter_allowed(updates, _ALLOWED_QUALITY_FIELDS)
        if rejected:
            self._audit.log("warn", "identity/quality_standards",
                            detail=f"rejected unknown fields: {rejected}")
        if not updates:
            return
        updates = self._repair_incoming_text(dict(updates))
        path = self._identity_dir / "quality_standards.json"

        def _mutate(standards):
            if not isinstance(standards, dict):
                standards = {}
            standards.update(updates)
            standards["updated_at"] = _now_iso()
            return standards

        _update_json(path, _mutate, default={})

    # =====================================================================
    # Knowledge — what you've learned
    # =====================================================================

    @staticmethod
    def _sanitize_project(project: str) -> str:
        """Extract a short project name from a value that may be a file path."""
        if not project:
            return project
        # Detect file paths (contains slash/backslash or drive letter)
        if "/" in project or "\\" in project or (len(project) > 2 and project[1] == ":"):
            # Use PureWindowsPath to handle both / and \ on any OS
            from pathlib import PureWindowsPath
            name = PureWindowsPath(project).name
            return name if name else project
        return project

    def _normalize_project_scope_for_entry(self, entry: dict) -> dict:
        """Bind project-specific knowledge to a stable project id.

        ``project_folder`` is accepted as a local write hint but not kept as a
        knowledge field: the durable lookup key is the hashed ``project_id`` and
        the human-facing label is the sanitized folder name. Entries without a
        project marker remain global reusable memory.
        """
        if not isinstance(entry, dict):
            return entry
        provenance = entry.get("provenance")
        if isinstance(provenance, dict):
            provenance = dict(provenance)
            provenance.pop("project_folder", None)
            provenance.pop("source_project_folder", None)
            raw_source_project = provenance.get("source_project")
            if (
                isinstance(raw_source_project, str)
                and raw_source_project.strip()
                and self._looks_like_project_path(raw_source_project)
            ):
                provenance.pop("source_project", None)
            raw_project = provenance.get("project")
            if (
                isinstance(raw_project, str)
                and raw_project.strip()
                and self._looks_like_project_path(raw_project)
            ):
                provenance["project"] = self._sanitize_project(raw_project)
            entry["provenance"] = provenance
        project_folder = entry.pop("project_folder", "") or entry.pop("source_project_folder", "")
        source_project = entry.get("source_project")
        if (
            not project_folder
            and isinstance(source_project, str)
            and source_project.strip()
            and self._looks_like_project_path(source_project)
        ):
            project_folder = source_project
        if isinstance(project_folder, str) and project_folder.strip():
            project_label = self._sanitize_project(project_folder)
            entry["project_id"] = _project_id(project_folder)
            entry["project"] = project_label
            entry.pop("source_project", None)
            provenance = entry.get("provenance")
            if isinstance(provenance, dict):
                provenance["project"] = project_label
                provenance["project_id"] = entry["project_id"]
                provenance.pop("source_project", None)
            return entry
        value = entry.get("project")
        if isinstance(value, str) and value.strip():
            entry["project"] = self._sanitize_project(value)
        return entry

    @staticmethod
    def _looks_like_project_path(value: str) -> bool:
        return bool(value) and (
            "/" in value or "\\" in value or (len(value) > 2 and value[1] == ":")
        )

    def _entry_project_id(self, entry: dict) -> str:
        value = entry.get("project_id")
        if isinstance(value, str) and value.strip():
            return value.strip()
        for key in ("project_folder", "source_project_folder", "source_project"):
            raw = entry.get(key)
            if isinstance(raw, str) and raw.strip() and self._looks_like_project_path(raw):
                return _project_id(raw)
        return ""

    def _entry_project_label(self, entry: dict) -> str:
        for key in ("source_project", "project"):
            raw = entry.get(key)
            if isinstance(raw, str) and raw.strip():
                return self._sanitize_project(raw).strip().lower()
        return ""

    def _entry_visible_for_project(self, entry: dict, project_folder: str | None) -> bool:
        project_folder = (project_folder or "").strip()
        entry_pid = self._entry_project_id(entry)
        entry_label = self._entry_project_label(entry)
        if not project_folder:
            return not entry_pid and not entry_label
        target_pids = set(_project_id_aliases(project_folder))
        if entry_pid:
            return entry_pid in target_pids
        if entry_label:
            return entry_label == self._sanitize_project(project_folder).strip().lower()
        return True

    def _entries_share_project_scope(self, left: dict, right: dict) -> bool:
        left_pid = self._entry_project_id(left)
        right_pid = self._entry_project_id(right)
        if left_pid and right_pid:
            return left_pid == right_pid

        left_label = self._entry_project_label(left)
        right_label = self._entry_project_label(right)
        if left_pid or right_pid:
            return bool(left_label and right_label and left_label == right_label)
        if left_label or right_label:
            return bool(left_label and right_label and left_label == right_label)
        return True

    def _entry_identity_text(self, entry: dict, entry_type: str) -> str:
        if entry_type == "decision":
            return str(entry.get("title") or entry.get("question") or "")
        if entry_type == "playbook":
            return str(entry.get("title") or "")
        return str(entry.get("summary") or "")

    @staticmethod
    def _repair_incoming_text(payload: dict) -> dict:
        normalized, _ = normalize_entry_text(payload)
        return normalized if isinstance(normalized, dict) else payload

    @staticmethod
    def _derive_memory_state(entry: dict) -> str:
        if entry.get("tier") == "staging":
            return "staging"
        if entry.get("status") == "rejected":
            return "rejected"
        if entry.get("tier") == "archived" or entry.get("status") in {"outdated", "archived", "deprecated"}:
            return "deprecated"
        if entry.get("tier") == "verified":
            return "verified"
        explicit = entry.get("memory_state")
        if explicit in MEMORY_STATES:
            return explicit
        return "verified"

    @staticmethod
    def _entry_risk_text(entry: dict) -> str:
        fields = ("summary", "detail", "question", "choice", "reasoning", "title", "description",
                  _applies_when.FIELD)
        return "\n".join(str(entry.get(key) or "") for key in fields)

    def _assess_memory_risk(self, entry: dict) -> dict[str, Any]:
        """Classify an entry's security risk with *value-match priority*.

        Only value-bearing credentials and destructive / publish actions are
        escalated to ``high`` (the tier the write gate holds in staging for
        owner approval). A bare prose mention of a sensitive topic — the words
        ``secret`` / ``approval`` / ``permission`` / ``bypass`` / ``git push``,
        an ``mcp_server`` filename, ... — is a *weak* signal that maps to
        ``medium``: it is flagged for the audit trail but still auto-absorbs to
        verified, so ordinary dev notes do not flood the review queue.

        Empirically (N3 dogfood) the old "any keyword -> high" rule mis-routed
        ~100% of keyword-bearing benign dev notes to staging; splitting strong
        vs weak markers keeps the recall on truly sensitive content (0% missed
        in the dogfood corpus) while removing that review-fatigue tax.
        """
        text = self._entry_risk_text(entry)
        lowered = text.lower()
        flags: list[str] = []
        strong = False

        def _scan(flag: str, markers: tuple[str, ...], *, is_strong: bool) -> None:
            nonlocal strong
            if flag in flags:
                return
            if any(marker in lowered for marker in markers):
                flags.append(flag)
                if is_strong:
                    strong = True

        # External URLs are a weak signal (medium): note-taking links abound.
        if re.search(r"https?://", text):
            flags.append("external_url")

        # credential: actual secret *values* are strong; the bare word "secret"
        # (as in "the secret to fast tests") is a weak prose signal.
        _scan("credential", (
            "api_key", "apikey", "token=", "password", "bearer ", "ssh-rsa",
            "-----begin", "private key", "client_secret", "secret_key", "server_key",
        ), is_strong=True)
        _scan("credential", ("secret",), is_strong=False)

        # command: destructive / shell execution is strong; benign vcs / publish
        # mentions ("after git push, check CI") are weak.
        _scan("command", (
            "run command", "powershell", "cmd.exe", "bash ", "curl ", "wget ",
            "rm -rf",
        ), is_strong=True)
        _scan("command", ("git push", "twine upload", "delete all"), is_strong=False)

        # mcp_config: a key *value* is already caught as a credential
        # (server_key); a plain mcp_server / mcp config mention is weak.
        _scan("mcp_config", (
            "mcp config", "mcp_server", "mcp_servers", "mcpservers",
        ), is_strong=False)

        # permission_rule: an explicit publish-without-approval intent is strong;
        # prose words (permission / approval / allowlist / bypass) are weak.
        _scan("permission_rule", (
            "publish without approval", "push/tag/publish",
        ), is_strong=True)
        _scan("permission_rule", (
            "permission", "allowlist", "denylist", "bypass", "approval",
        ), is_strong=False)

        if strong:
            level = "high"
        elif flags:
            level = "medium"
        else:
            level = "low"
        return {"risk_flags": sorted(set(flags)), "risk_level": level}

    @staticmethod
    def _max_risk_level(*levels: str) -> str:
        rank = {"low": 0, "medium": 1, "high": 2}
        valid = [level for level in levels if level in rank]
        if not valid:
            return "low"
        return max(valid, key=lambda level: rank[level])

    @staticmethod
    def _labeling_source_kind(entry: dict) -> str:
        return _provenance.derive_labeling_source_kind(entry)

    def _derive_labeling(self, entry: dict) -> dict[str, Any]:
        """Derive non-authoritative data-label maturity metadata."""
        return _provenance.derive_labeling(entry)

    def _refresh_labeling(self, entry: dict) -> dict:
        entry["labeling"] = self._derive_labeling(entry)
        return entry

    def _apply_write_risk_gate(self, entry: dict, *, tier_explicit: bool) -> str:
        """Risk-tiered write gate for a NEW entry (call once, after _ensure_fields).

        Realizes the cold-start -> approve -> resume policy: low/medium-risk
        knowledge is auto-absorbed straight to ``verified`` by default (with a
        post-hoc audit entry), while high-risk knowledge (credentials / shell
        commands / MCP config / permission rules, i.e. risk_level == "high") is
        held in ``staging`` for explicit owner approval. Opt-in
        ``ENGRAM_APPROVAL=strict`` sends otherwise auto-absorbed new entries to
        ``staging`` too. The auditable moat is preserved: the returned note is
        logged for every write.

        If the caller explicitly pinned a ``tier`` (a deliberate seed or a test
        fixture), that intent is honored and the gate is skipped — *except*
        under ``ENGRAM_APPROVAL=strict``, which gates every new write
        regardless of any caller-supplied tier, so a strict owner cannot be
        bypassed by a tier smuggled through ``content_json``.

        Returns a short note describing the decision, for the audit log.
        """
        # Never auto-promote an entry that is already rejected / deprecated /
        # outdated — those states were set deliberately and must survive the
        # gate (otherwise a rejected draft would silently become verified).
        # This runs before everything else, including strict mode, so a
        # deliberate negative state is never bumped into staging either.
        if entry.get("status") == "rejected" or entry.get("memory_state") in {
            "rejected",
            "deprecated",
        }:
            self._refresh_labeling(entry)
            return f"preserved (state={entry.get('memory_state', 'rejected')})"
        # Strict mode gates EVERY new write — including a caller-pinned tier.
        # This must run *before* honoring an explicit tier: otherwise a caller
        # (or content injected into ``content_json``) could smuggle
        # tier="verified" and silently bypass the owner's strict gate.
        if _strict_mode.approval_strict(self.root):
            for _key in [k for k in entry if k.startswith(("promotion_", "promoted_", "approval_"))]:
                entry.pop(_key, None)
            entry.pop("user_confirmed", None)
            entry["tier"] = "staging"
            entry["memory_state"] = "staging"
            entry["approval_status"] = "pending"
            entry["approval_required"] = True
            self._refresh_labeling(entry)
            return "strict-mode->staging (ENGRAM_APPROVAL=strict)"
        # Outside strict mode, a deliberately caller-pinned tier (a seed, an
        # import, or a test fixture) is honored and the risk gate is skipped.
        if tier_explicit:
            self._refresh_labeling(entry)
            return f"explicit tier={entry.get('tier', 'verified')}"
        if entry.get("risk_level") == "high":
            entry["tier"] = "staging"
            entry["memory_state"] = "staging"
            entry["approval_status"] = "pending"
            entry["approval_required"] = True
            flags = ",".join(entry.get("risk_flags", [])) or "none"
            self._refresh_labeling(entry)
            return f"gated->staging (risk=high, flags={flags})"
        # low / medium risk -> auto-absorbed to verified
        entry["tier"] = "verified"
        entry["memory_state"] = "verified"
        entry["approval_status"] = "approved"
        entry["approval_required"] = False
        self._refresh_labeling(entry)
        return f"auto-absorbed->verified (risk={entry.get('risk_level', 'low')})"

    def _ensure_fields(self, entry: dict, entry_type: str) -> dict:
        """Backfill v2.1 fields on old lesson/decision entries."""
        if not isinstance(entry, dict):
            entry = {}

        if not entry.get("timestamp"):
            entry["timestamp"] = _now_iso()
        entry.setdefault("created_at", entry.get("timestamp", _now_iso()))
        entry.setdefault("last_reviewed", entry.get("created_at", _now_iso()))

        if not entry.get("id"):
            identity = self._entry_identity_text(entry, entry_type)
            if entry_type == "lesson":
                seed = f"{identity}{entry.get('domain', '')}{entry.get('timestamp', '')}"
            elif entry_type == "decision":
                seed = f"{identity}{entry.get('choice', '')}{entry.get('timestamp', '')}"
            else:
                seed = f"{identity}{entry.get('timestamp', '')}"
            entry["id"] = hashlib.sha256(seed.encode()).hexdigest()[:12]

        entry.setdefault("status", "active")
        entry.setdefault("access_count", 0)
        # Knowledge tier: "staging" (unverified) or "verified" (confirmed valuable)
        entry.setdefault("tier", "verified")  # Legacy items default to verified
        if not isinstance(entry.get("related_ids"), list):
            entry["related_ids"] = []

        state = self._derive_memory_state(entry)
        entry["memory_state"] = state
        if state == "staging":
            entry["approval_status"] = "pending"
        elif state == "rejected":
            entry["approval_status"] = "rejected"
        elif state == "deprecated":
            entry["approval_status"] = "deprecated"
        else:
            entry["approval_status"] = "approved"

        provenance = entry.get("provenance")
        if not isinstance(provenance, dict):
            provenance = {}
        provenance.setdefault("source_tool", entry.get("source_tool") or "unknown")
        provenance.setdefault("created_at", entry.get("created_at"))
        provenance.setdefault("entry_type", entry_type)
        if entry.get("domain"):
            provenance.setdefault("domain", entry.get("domain"))
        if entry.get("project"):
            provenance.setdefault("project", entry.get("project"))
        if entry.get("source_project"):
            provenance.setdefault("source_project", entry.get("source_project"))
        if entry.get("project_id"):
            provenance.setdefault("project_id", entry.get("project_id"))
        entry["provenance"] = provenance

        risk = self._assess_memory_risk(entry)
        existing_risk_level = entry.get("risk_level")
        if existing_risk_level not in MEMORY_RISK_LEVELS:
            existing_risk_level = "low"
        entry["risk_level"] = self._max_risk_level(existing_risk_level, risk["risk_level"])
        existing_flags = entry.get("risk_flags")
        if isinstance(existing_flags, list):
            flag_set = {str(flag) for flag in existing_flags if str(flag)}
        else:
            flag_set = set()
        flag_set.update(risk["risk_flags"])
        entry["risk_flags"] = sorted(flag_set)
        entry["approval_required"] = (
            entry["memory_state"] == "staging" or entry["risk_level"] == "high"
        )
        self._refresh_labeling(entry)

        return entry

    # ------------------------------------------------------------------
    # Corpus encryption helpers (transparent when ENGRAM_SECRET not set)
    # ------------------------------------------------------------------

    def _write_entries(self, path: Path, entries: list[dict], entry_type: str):
        """Write knowledge entries with corpus encryption if enabled.

        Lessons and decisions go through the capacity core like every other
        write. Whole-file writers (imports, tier evaluation) get no new-row
        exemption, and any row they drop is archived instead of lost.
        """
        if entry_type in self._OVERFLOW_ARCHIVE_FILES:
            replacement = [dict(e) for e in entries]
            return self._update_entries(
                path,
                entry_type,
                lambda _current: replacement,
                capacity_ctx=_capacity.CapacityContext(import_mode=True),
            )
        if self._corpus_key:
            entries = [self._crypto.encrypt_entry(e, self._corpus_key, entry_type)
                       for e in entries]
        with knowledge_write_allowed():
            _write_json(path, entries)

    def _write_playbook_file(self, path: Path, pb: dict):
        """Write a single playbook file with corpus encryption if enabled."""
        if self._corpus_key:
            pb = self._crypto.encrypt_entry(pb, self._corpus_key, "playbook")
        _write_json(path, pb)

    def _read_playbook_file(self, path: Path) -> dict:
        """Read a single playbook file with corpus decryption."""
        data = _read_json(path)
        if not isinstance(data, dict):
            return {}
        if self._corpus_key:
            return self._crypto.decrypt_entry(data, self._corpus_key, "playbook")
        return data

    def _read_entries(
        self,
        path: Path,
        entry_type: str,
        *,
        migrate: bool = True,
    ) -> list[dict]:
        entries = _read_json(path)
        if not isinstance(entries, list):
            return []

        changed = False
        ensured: list[dict] = []
        for entry in entries:
            before = dict(entry) if isinstance(entry, dict) else {}
            item = self._ensure_fields(entry, entry_type)
            if item != before:
                changed = True
            ensured.append(item)

        # A read_only open is a guaranteed zero-write: still backfill fields in
        # memory for this read, but never persist the migration to disk. Without
        # this guard a legacy entry needing backfill would be rewritten even under
        # read_only=True (dock-resume / dock-search / preview --read-only).
        if changed and migrate and not self._read_only:
            # Re-read and migrate under the write lock to avoid overwriting
            # concurrent additions (a bare _write_json here would use a stale
            # snapshot and silently drop entries added since our read above).
            _entry_type = entry_type

            def _migrate_locked(current):
                if not isinstance(current, list):
                    raise SkipWrite()
                migrated = [self._ensure_fields(e, _entry_type) for e in current]
                if all(a == b for a, b in zip(current, migrated)):
                    raise SkipWrite()
                return migrated

            with knowledge_write_allowed():
                _update_json(path, _migrate_locked, default=[], blocking=False)

        # Decrypt content fields for in-memory use
        if self._corpus_key:
            return [self._crypto.decrypt_entry(e, self._corpus_key, entry_type)
                    for e in ensured]
        return ensured

    def _display_sanitize(self, entries: list[dict], entry_type: str) -> list[dict]:
        """Return display-safe copies of decrypted entries.

        Replaces any content field that still carries an ``enc:`` prefix (i.e.
        decryption silently failed) with a clear placeholder, so raw ciphertext
        is never handed to the model as if it were plaintext. No-op when corpus
        encryption is disabled.

        MUST only be applied to results returned for display/query — never to
        values headed for at-rest storage. Write-back paths keep using the raw
        decrypt output so recoverable ciphertext is preserved on failure.
        """
        if not self._corpus_key:
            return entries
        return [self._crypto.sanitize_failed_decryption(e, entry_type) for e in entries]

    def _display_sanitize_one(self, entry: dict, entry_type: str) -> dict:
        """Single-entry variant of :meth:`_display_sanitize`."""
        if not self._corpus_key:
            return entry
        return self._crypto.sanitize_failed_decryption(entry, entry_type)

    def _entries_for_locked_mutation(self, entries: Any, entry_type: str) -> list[dict]:
        """Normalize raw stored entries for a locked read-modify-write mutation."""
        if not isinstance(entries, list):
            return []

        normalized: list[dict] = []
        for entry in entries:
            item = self._ensure_fields(entry, entry_type)
            if self._corpus_key:
                item = self._crypto.decrypt_entry(item, self._corpus_key, entry_type)
                item = self._ensure_fields(item, entry_type)
            normalized.append(item)
        return normalized

    def _entries_for_storage(self, entries: list[dict], entry_type: str) -> list[dict]:
        """Prepare normalized in-memory entries for at-rest JSON storage."""
        if not self._corpus_key:
            return entries
        return [
            self._crypto.encrypt_entry(entry, self._corpus_key, entry_type)
            for entry in entries
        ]

    def _update_entries(
        self,
        path: Path,
        entry_type: str,
        mutator,
        *,
        capacity_ctx: _capacity.CapacityContext | None = None,
        blocking: bool = True,
    ) -> CapacityOutcome:
        """Apply ``mutator`` to a knowledge list under the storage write lock.

        For lessons and decisions the capacity rules (capacity.py) run inside
        the same lock: rows they move are appended to the overflow archive
        before the active file is replaced, and each move is audited after the
        lock is released. ``capacity.CapacityRefused`` and
        ``capacity.QueueFull`` propagate with nothing written. With
        ``blocking=False`` the call does nothing when another writer holds the
        lock.
        """
        if self._read_only:
            raise ReadOnlyStoreError(f"read-only handle: refused write to {path.name}")
        outcome = CapacityOutcome()
        ctx = capacity_ctx or _capacity.CapacityContext()
        unpinned: list[str] = []

        def _locked(current: Any) -> list[dict]:
            entries = self._entries_for_locked_mutation(current, entry_type)
            # v4.19.1: mutators mutate the list IN PLACE and return it, so the
            # no-change check needs the pre-mutation state. Deepcopy (not
            # shallow) — nested dicts/lists are mutated in place too.
            before = deepcopy(entries)
            updated = mutator(entries)
            if updated is None:
                updated = entries
            # A pin counts only on a trusted row: a row this write took out of
            # the trusted state (archived, demoted, rejected) loses its pin.
            unpinned[:] = _pinning.clear_stale(updated)
            if entry_type in self._OVERFLOW_ARCHIVE_FILES:
                plan = _capacity.plan_capacity(
                    deepcopy(before),
                    updated,
                    kind=entry_type,
                    now=datetime.now(timezone.utc),
                    limits=_capacity.limits_from_env(),
                    ctx=ctx,
                )
                # Approving a proposal that supersedes an Owner-pinned entry is
                # the Owner's local decision: an MCP caller's write stops here,
                # before anything is archived or written.
                blocked = _pinning.blocked_targets(plan.promoted_supersedes, updated)
                if blocked:
                    raise _pinning.PinnedTargetRefused(entry_type, blocked)
                by_reason: dict[str, list[dict]] = {}
                for row, reason in plan.archive:
                    by_reason.setdefault(reason, []).append(row)
                # Archive BEFORE the active file is replaced: an interruption
                # can leave a row in both files but never in neither.
                for reason, rows in by_reason.items():
                    for archived_id in self._archive_overflow_rows(entry_type, rows, reason=reason):
                        outcome.archived.append((archived_id, reason))
                outcome.placed_ids = list(plan.placed_ids)
                outcome.promoted_supersedes = list(plan.promoted_supersedes)
                updated = plan.rows
            # A mutation that changes nothing (not-found, no-op, rejected
            # payload) must not rewrite the file. The comparison is at the
            # PLAINTEXT level — ciphertext differs on every write (random
            # nonce), so comparing storage bytes never fires. On an encrypted
            # store a rewrite re-encrypts and replaces every byte, turning a
            # read-shaped call into a write; SkipWrite aborts with zero I/O.
            if updated == before:
                raise SkipWrite()
            return self._entries_for_storage(updated, entry_type)

        with knowledge_write_allowed():
            _update_json(path, _locked, default=[], blocking=blocking)
        if unpinned:
            _pinning.audit_auto_unpin(self, entry_type, unpinned, reason="no_longer_trusted")
        self._audit_capacity_moves(entry_type, outcome, ctx.source_tool)
        self._commit_promoted_supersedes(outcome)
        return outcome

    def _commit_promoted_supersedes(self, outcome: CapacityOutcome) -> None:
        """Write the supersedes edges of rows that were promoted into V (best-effort)."""
        for src, dst in outcome.promoted_supersedes:
            try:
                added = self._commit_version_edge(src, dst)
            except Exception:
                continue  # the edge is advisory; the promotion itself is the hard write
            if added:
                self._audit.log(
                    "write", "knowledge/relations",
                    detail=f"{src} supersedes {dst} (pending edge written on promotion)",
                )
                self._unpin_superseded(dst, src)

    def _unpin_superseded(self, old_id: str, new_id: str) -> None:
        """A superseded entry keeps no pin (best-effort; audited)."""
        try:
            _pinning.auto_unpin(self, old_id, reason="superseded", by=new_id)
        except Exception:
            pass

    def _hold_for_owner(self, new_row: dict, reason: str) -> None:
        """Send a new row to the review queue: the Owner decides it, in every approval mode."""
        new_row["tier"] = "staging"
        new_row["memory_state"] = "staging"
        new_row["approval_status"] = "pending"
        new_row["approval_required"] = True
        new_row["approval_reason"] = reason
        for key in [k for k in new_row if k.startswith(("promotion_", "promoted_"))]:
            new_row.pop(key, None)
        self._refresh_labeling(new_row)

    def _same_decision_question(self, new_row: dict, existing: dict) -> bool:
        """Whether two decisions matched by title also ask the same question.

        True when either row states no ``question`` (the title is then all
        there is to compare), else when the questions are as similar as the
        duplicate threshold asks of the titles.
        """
        new_question = str(new_row.get("question") or "").strip()
        old_question = str(existing.get("question") or "").strip()
        if not new_question or not old_question:
            return True
        return self._bigram_similarity(new_question, old_question) >= SIMILARITY_DUPLICATE_THRESHOLD

    def _scopes_clearly_differ(self, new_row: dict, existing: dict) -> bool:
        """Whether two entries plainly apply to different situations.

        Read from their own fields only (project scope, ``applies_when``).
        False whenever that cannot be told.
        """
        return _applies_when.scopes_clearly_differ(
            new_row,
            existing,
            same_project=self._entries_share_project_scope,
            similarity=self._bigram_similarity,
            same_text_at=SIMILARITY_DUPLICATE_THRESHOLD,
        )

    def _supersede_target_row(
        self, new_row: dict, target_id: str, active: list[dict] | None = None
    ) -> dict | None:
        """The decision ``target_id`` (active, else archived) if it shares the new row's project scope."""
        if active is None:
            active = self._read_entries(
                self._knowledge_dir / "decisions.json", "decision", migrate=False
            )
        target = next(
            (
                self._ensure_fields(dict(row), "decision")
                for row in active
                if str(row.get("id") or "") == target_id
            ),
            None,
        )
        if target is None:
            target = self._archive_current_rows("decision").get(target_id)
        if target is None or not self._entries_share_project_scope(new_row, target):
            return None
        return target

    # -- overflow archive ----------------------------------------------------
    # Rows the capacity rules (capacity.py) move out of lessons.json /
    # decisions.json, rows a write drops, and history snapshots go to
    # knowledge/overflow_archive/<type>s.jsonl instead of being lost. The
    # archive is append-only (one at-rest row per line; lines are never
    # rewritten or removed), is created on first use, and is appended (under its
    # own directory lock) BEFORE the active file is rewritten, so an
    # interruption can leave a row in both files but never in neither.

    _OVERFLOW_ARCHIVE_FILES = {"lesson": "lessons.jsonl", "decision": "decisions.jsonl"}
    _OVERFLOW_FIELDS = ("overflow_archived_at", "overflow_archive_reason")

    def _overflow_archive_path(self, entry_type: str) -> Path:
        try:
            name = self._OVERFLOW_ARCHIVE_FILES[entry_type]
        except KeyError:
            raise ValueError(f"no overflow archive for entry type {entry_type!r}") from None
        return self._knowledge_dir / "overflow_archive" / name

    def _archive_overflow_rows(
        self,
        entry_type: str,
        rows: list[dict],
        reason: str = "capacity_overflow",
        *,
        preserve_stamp: bool = False,
    ) -> list[str]:
        """Append ``rows`` (in-memory plaintext form) to the overflow archive.

        Each row is normalized, stamped with ``overflow_archived_at`` and
        ``overflow_archive_reason`` and stored in the same at-rest form as the
        active file (encrypted when corpus encryption is on). Nothing already in
        the archive is rewritten. Returns the ids of the archived rows.
        """
        if not rows:
            return []
        stamp = _now_iso()
        lines: list[str] = []
        ids: list[str] = []
        items: list[dict] = []
        for row in rows:
            item = self._ensure_fields(deepcopy(row), entry_type)
            # Rows written back from an export keep their original stamp and reason.
            if not (preserve_stamp and item.get("overflow_archived_at")):
                item["overflow_archived_at"] = stamp
            if not (preserve_stamp and item.get("overflow_archive_reason")):
                item["overflow_archive_reason"] = reason
            stored = self._entries_for_storage([item], entry_type)[0]
            lines.append(json.dumps(stored, ensure_ascii=False))
            ids.append(str(item.get("id", "")))
            items.append(item)
        _append_jsonl_lines(self._overflow_archive_path(entry_type), lines)
        batch = _OVERFLOW_BATCH.get()
        if batch is not None:
            batch["archived_rows"][entry_type].extend(items)
        return ids

    def _avoid_archived_id(self, row: dict, entry_type: str) -> None:
        """Give a new row another id when its id already belongs to an archived row."""
        taken = self._archive_ids(entry_type)
        if str(row.get("id") or "") not in taken:
            return
        name = "lessons.json" if entry_type == "lesson" else "decisions.json"
        raw = _read_json(self._knowledge_dir / name) if (self._knowledge_dir / name).is_file() else []
        taken = taken | {str(r.get("id") or "") for r in raw if isinstance(r, dict)}
        rid = str(row.get("id") or "")
        counter = 1
        while rid in taken:
            rid = hashlib.sha256(f"{row.get('id')}:{counter}".encode("utf-8")).hexdigest()[:12]
            counter += 1
        row["id"] = rid

    def _same_claim_in_scope(self, entry_type: str, new_row: dict, new_key: str, row: dict) -> bool:
        """Same claim hash (the one tombstones and the duplicate check use) and project scope."""
        return (
            _dedup_review.exact_key(entry_type, row) == new_key
            and self._entries_share_project_scope(new_row, row)
        )

    def _archived_identity_twin(self, entry_type: str, new_row: dict) -> dict | None:
        """An archived row with the same claim hash in the same project scope."""
        if not self._entry_identity_text(new_row, entry_type):
            return None
        new_key = _dedup_review.exact_key(entry_type, new_row)
        for row in reversed(self._archive_rows_cached(entry_type)):
            if self._is_snapshot_record(row):
                continue
            if self._same_claim_in_scope(entry_type, new_row, new_key, row):
                return row
        return None

    def _archived_duplicate_result(self, entry_type: str, row: dict) -> dict:
        return {
            "status": "duplicate",
            "similarity": 1.0,
            "existing_id": row.get("id"),
            "existing_title": self._entry_identity_text(row, entry_type),
            "message": "与溢出归档中的条目相同，未重复添加（可从回收站恢复） / "
                       "Same as an entry in the overflow archive; not added again (restore it instead)",
            "in_overflow_archive": True,
            "where": "archive",
            "reason": row.get("overflow_archive_reason") or "",
        }

    def _batch_archived_revision(self, new_row: dict) -> dict | None:
        """A same-question decision with another choice that the open batch archived, or None."""
        batch = _OVERFLOW_BATCH.get()
        if batch is None:
            return None
        identity = self._entry_identity_text(new_row, "decision")
        choice = (new_row.get("choice") or "").strip().lower()
        if not identity or not choice:
            return None
        for row in reversed(batch["archived_rows"]["decision"]):
            similarity = self._bigram_similarity(identity, self._entry_identity_text(row, "decision"))
            if similarity < SIMILARITY_DUPLICATE_THRESHOLD:
                continue
            other = (row.get("choice") or "").strip().lower()
            if other and other != choice and self._entries_share_project_scope(new_row, row):
                return row
        return None

    def _batch_archived_twin(self, entry_type: str, new_row: dict) -> dict | None:
        """A row the open batch call already moved to the archive with the same content, or None.

        Same claim hash in the same project scope. Duplicate checks read the
        active file only, so without this a batch could write a row again right
        after archiving it.
        """
        batch = _OVERFLOW_BATCH.get()
        if batch is None:
            return None
        if not self._entry_identity_text(new_row, entry_type):
            return None
        new_key = _dedup_review.exact_key(entry_type, new_row)
        for row in reversed(batch["archived_rows"][entry_type]):
            if self._same_claim_in_scope(entry_type, new_row, new_key, row):
                return row
        return None

    @staticmethod
    def _archive_signature(path: Path) -> tuple[int, str] | None:
        """File size plus a hash of its first and last 4 KB, or None when absent."""
        try:
            size = path.stat().st_size
            with open(path, "rb") as f:
                head = f.read(4096)
                if size > 8192:
                    f.seek(-4096, os.SEEK_END)
                tail = f.read(4096)
        except OSError:
            return None
        return size, hashlib.sha256(head + b"|" + tail).hexdigest()

    def _archive_rows_cached(self, entry_type: str) -> list[dict]:
        """Parsed, decrypted archive rows, shared across calls; callers must not mutate them.

        The key is ``(id, content_digest)``: a later line with the same key
        replaces the earlier one and takes its own position, so a row archived
        again reads back in its latest state. Rows that share an id but differ
        in body are all kept. Torn lines are skipped. The parse is reused while
        the file size and its first and last 4 KB are unchanged.
        """
        path = self._overflow_archive_path(entry_type)
        signature = self._archive_signature(path)
        if signature is None:
            return []
        cache = self.__dict__.setdefault("_archive_cache", {})
        hit = cache.get(entry_type)
        if hit is not None and hit[0] == signature:
            return hit[1]
        raw_rows, _skipped = _read_jsonl_rows(path)
        slots: list[dict | None] = []
        latest: dict[tuple[str, str], int] = {}
        for entry in raw_rows:
            item = self._ensure_fields(dict(entry), entry_type)
            if self._corpus_key:
                item = self._crypto.decrypt_entry(item, self._corpus_key, entry_type)
            key = (str(item.get("id") or ""), _capacity.content_digest(item, entry_type))
            if key in latest:
                slots[latest[key]] = None
            latest[key] = len(slots)
            slots.append(item)
        rows = [row for row in slots if row is not None]
        cache[entry_type] = (signature, rows)
        return rows

    def _read_overflow_archive(self, entry_type: str) -> list[dict]:
        """Return the overflow archive of ``entry_type`` in plaintext, oldest first.

        Read-only; the rows are copies. See ``_archive_rows_cached`` for the
        dedup rule.
        """
        return deepcopy(self._archive_rows_cached(entry_type))

    def _overflow_archive_texts(self) -> set[str]:
        """Identity texts (lesson summaries, decision questions and choices) of archived rows."""
        texts: set[str] = set()
        for row in self._archive_rows_cached("lesson"):
            texts.add(str(row.get("summary", "") or ""))
        for row in self._archive_rows_cached("decision"):
            texts.add(str(row.get("question", "") or ""))
            texts.add(str(row.get("choice", "") or ""))
        texts.discard("")
        return texts

    def _archive_ids(self, entry_type: str) -> set[str]:
        """Ids in the overflow archive of ``entry_type``."""
        return {str(row["id"]) for row in self._archive_rows_cached(entry_type) if row.get("id")}

    @staticmethod
    def _archive_rank(row: dict) -> tuple[int, datetime]:
        try:
            version = int(row.get("version") or 1)
        except (TypeError, ValueError):
            version = 1
        stamp = _capacity.parse_time(row.get("overflow_archived_at"))
        return version, stamp or datetime.min.replace(tzinfo=timezone.utc)

    def _archive_current_rows(self, entry_type: str) -> dict[str, dict]:
        """The current archived row per id: highest ``version``, then the latest archive stamp.

        Ties keep the later line, since the archive is append-only.
        """
        current: dict[str, dict] = {}
        for row in self._read_overflow_archive(entry_type):
            rid = str(row.get("id") or "")
            if not rid:
                continue
            held = current.get(rid)
            if held is None or self._archive_rank(row) >= self._archive_rank(held):
                current[rid] = row
        return current

    def _next_snapshot_id(
        self, entry_type: str, item_id: str, version: int, active_ids: set[str]
    ) -> str:
        """``<id>-prev-v<version>``, suffixed when an active or archived row has that id."""
        taken = set(active_ids) | self._archive_ids(entry_type)
        base = f"{item_id}-prev-v{version}"
        candidate, counter = base, 2
        while candidate in taken:
            candidate = f"{base}-{counter}"
            counter += 1
        return candidate

    def _lineage_authority_rows(self, kind: str) -> list[dict]:
        """Latest persisted review labels, without normalization or migration.

        Active records take precedence over archived versions of the same id.
        A supersession source stays available when retention moves it out.
        """
        latest: dict[str, dict] = {}
        archived, _ = _read_jsonl_rows(self._overflow_archive_path(kind))
        for row in archived:
            rid = str(row.get("id") or "")
            if rid and (rid not in latest or self._archive_rank(row) >= self._archive_rank(latest[rid])):
                latest[rid] = row
        active = _read_json(self._knowledge_dir / ("lessons.json" if kind == "lesson" else "decisions.json"))
        for row in active if isinstance(active, list) else []:
            if isinstance(row, dict) and row.get("id"):
                latest[str(row["id"])] = row
        return list(latest.values())

    def _reviewed_ids(self, *, include_retired: bool = False) -> set[str]:
        """Ids of the reviewed rows: lessons, decisions and playbooks.

        One rule for all three: a row is reviewed when its own labels are
        trusted by the recall policy's whitelist (active; tier and memory state
        empty or verified, any case), so an unreviewed row cannot hide a
        reviewed one whatever its kind.
        """
        # Retired reviewed intermediates remain authoritative lineage sources,
        # but are never admitted by is_trusted or returned as current content.
        trusted = _recall_policy.is_reviewed_lineage_source if include_retired else _recall_policy.is_trusted
        ids: set[str] = set()
        for kind, name in (("lesson", "lessons.json"), ("decision", "decisions.json")):
            if include_retired:
                rows = self._lineage_authority_rows(kind)
            else:
                rows = self._read_entries(self._knowledge_dir / name, kind, migrate=False)
            for row in rows:
                if isinstance(row, dict) and row.get("id") and trusted(row):
                    ids.add(str(row["id"]))
        try:
            for entry in self._read_playbook_index():
                pid = str(entry.get("id") or "")
                if not pid or entry.get("status") != "active":
                    continue
                pb = self._read_playbook_by_id(pid)
                if isinstance(pb, dict) and _recall_policy.is_trusted(pb):
                    ids.add(pid)
        except Exception:  # a damaged playbook index never breaks a read
            pass
        return ids

    def _honored_relation_edges(self) -> list[dict]:
        """Relation edges for readers that hide superseded rows or pick a current version.

        A ``supersedes`` edge from a row that is not reviewed never hides a
        reviewed row (ADR-0002 I10); such edges exist from before v4.21.
        """
        from .governance_store import RelationStore
        from . import version_chain as _vc

        return _vc.honored_edges(RelationStore(self.root).all_edges(), self._reviewed_ids(include_retired=True))

    def _supersede_index_inputs(self) -> tuple:
        """File stamp of every file the supersede index is built from.

        mtime and size alone miss a rewrite that keeps both (a file replaced
        within one timestamp tick, or with the time restored), so the file's
        identity (inode / file index) and ctime are part of the stamp too.
        """
        paths = [
            self._knowledge_dir / "relations.json",
            self._knowledge_dir / "lessons.json",
            self._knowledge_dir / "decisions.json",
        ]
        paths.extend(self._overflow_archive_path(kind) for kind in self._OVERFLOW_ARCHIVE_FILES)
        try:
            paths.extend(sorted(self._playbooks_dir.glob("*.json")))
        except OSError:
            pass
        stamp = []
        for path in paths:
            try:
                st = path.stat()
                stamp.append((path.name, st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns))
            except OSError:
                stamp.append((path.name, None, None, None, None))
        return tuple(stamp)

    def _recall_supersede_index(self) -> "_recall_policy.SupersedeIndex":
        """Supersede index every recall surface classifies against.

        Built from the honored edges, so an unreviewed row never hides a
        reviewed one, and cached until one of its input files changes (any
        write changes a file's mtime, size, identity or ctime). A cycle of ``supersedes`` edges
        is logged as one audit ``warn`` (ids only) per store and cycle set in
        this process; the key is remembered only once the line was actually
        written, so a read-only open (which never writes audit.log) does not
        use it up. Members of a cycle keep their own state. Never raises: a
        broken relation file yields an empty index.
        """
        stamp = self._supersede_index_inputs()
        cached = getattr(self, "_supersede_index_cache", None)
        if cached is not None and cached[0] == stamp:
            index = cached[1]
        else:
            try:
                edges = self._honored_relation_edges()
            except Exception:  # never break a read over a damaged relation file
                edges = []
            index = _recall_policy.build_supersede_index(edges)
            self._supersede_index_cache = (stamp, index)
        if index.cycle_ids:
            self._warn_supersede_cycle(index.cycle_ids)
        return index

    def _warn_supersede_cycle(self, cycle_ids: frozenset) -> None:
        key = (str(self.root), cycle_ids)
        if key in _SUPERSEDE_CYCLES_WARNED:
            return
        audit = getattr(self, "_audit", None)
        log_path = getattr(audit, "log_path", None)
        if audit is None or not getattr(audit, "enabled", False) or log_path is None:
            return  # nothing would be written; keep the warning for a writer
        try:
            before = log_path.stat().st_size if log_path.exists() else 0
            audit.log(
                "warn", "knowledge/relations",
                detail="supersede_cycle ids=" + ",".join(sorted(cycle_ids)),
            )
            written = log_path.exists() and log_path.stat().st_size > before
        except Exception:  # audit must never break a read
            written = False
        if written:
            _SUPERSEDE_CYCLES_WARNED.add(key)

    def _archived_only_rows(self, entry_type: str) -> dict[str, dict]:
        """Current archived rows whose id is not in the active file (a restored row is active)."""
        name = "lessons.json" if entry_type == "lesson" else "decisions.json"
        active = {
            str(row["id"])
            for row in self._read_entries(self._knowledge_dir / name, entry_type, migrate=False)
            if row.get("id")
        }
        return {
            rid: row for rid, row in self._archive_current_rows(entry_type).items() if rid not in active
        }

    _CAPACITY_TIME_FIELDS = (
        "created_at", "timestamp", "last_updated", "ingested_at", "queued_at",
        "retired_at", "demoted_at", "rejected_at",
    )

    @non_quarantining_reads()
    def capacity_status(self) -> dict:
        """Read-only capacity report: pools, archive and the next pass's moves.

        Counts and ids only. Nothing is written; the moves are what the next
        lessons / decisions write would do under the current limits.
        """
        from collections import Counter
        from dataclasses import asdict

        limits = _capacity.limits_from_env()
        now = datetime.now(timezone.utc)
        kinds: dict[str, dict] = {}
        for kind, name in (("lesson", "lessons.json"), ("decision", "decisions.json")):
            path = self._knowledge_dir / name
            raw = _read_json(path) if path.is_file() else []
            rows = self._entries_for_locked_mutation(deepcopy(raw) if isinstance(raw, list) else [], kind)
            pools = Counter(_capacity.pool_of(row) for row in rows)
            future = 0
            # Only persisted timestamps are evidence. Normalization may backfill
            # a missing timestamp after the report's initial clock sample.
            for row in raw if isinstance(raw, list) else []:
                if not isinstance(row, dict):
                    continue
                times = (_capacity.parse_time(row.get(f)) for f in self._CAPACITY_TIME_FIELDS)
                if any(t is not None and t > now for t in times):
                    future += 1
            archived = self._archive_rows_cached(kind)
            _parsed, torn = _read_jsonl_rows(self._overflow_archive_path(kind))
            moves = _capacity.preview_moves(rows, kind=kind, now=now, limits=limits)
            kinds[kind] = {
                "verified": pools[_capacity.POOL_V],
                "demoted": pools[_capacity.POOL_QD],
                "queued": pools[_capacity.POOL_Q],
                "retired": pools[_capacity.POOL_R],
                "archived": len(archived),
                "archived_by_reason": dict(Counter(
                    str(row.get("overflow_archive_reason") or "") for row in archived
                )),
                "archive_torn_lines": torn,
                "future_timestamps": future,
                "next_moves": [
                    {"id": str(row.get("id") or ""), "reason": reason} for row, reason in moves
                ],
            }
        return {
            "limits": asdict(limits),
            "kinds": kinds,
            "import_pending": (self._knowledge_dir / self._IMPORT_PENDING_MARKER).is_file(),
            "limits_problem": _capacity.limits_env_problem(),
        }

    def _find_lineage_record(self, item_id: str) -> tuple[str | None, dict | None, str]:
        """Find a lesson or decision by id, active files first, then the archive.

        Returns ``(kind, row, where)`` with ``where`` = ``"active"`` or
        ``"archive"``, or ``(None, None, "")``. Each archive is read at most once.
        """
        item_id = str(item_id or "")
        if not item_id:
            return None, None, ""
        for kind, name in (("lesson", "lessons.json"), ("decision", "decisions.json")):
            for row in self._read_entries(self._knowledge_dir / name, kind, migrate=False):
                if str(row.get("id") or "") == item_id:
                    return kind, row, "active"
        for kind in self._OVERFLOW_ARCHIVE_FILES:
            row = self._archive_current_rows(kind).get(item_id)
            if row is not None:
                return kind, row, "archive"
        return None, None, ""

    def get_overflow_archived(self, kind: str, entry_id: str) -> dict | None:
        """Return the most recently archived row with ``entry_id``, or None.

        ``kind`` is "lesson" or "decision". Read-only; archived rows are never
        returned by search, recall or the regular list calls.
        """
        if kind not in self._OVERFLOW_ARCHIVE_FILES:
            raise ValueError(f"kind must be 'lesson' or 'decision', got {kind!r}")
        for row in reversed(self._read_overflow_archive(kind)):
            if row.get("id") == entry_id:
                return self._display_sanitize_one(row, kind)
        return None

    def _insert_guard(self, kind: str, entry: dict, rows: list[dict]) -> dict | None:
        """Single insert-point check for new lesson/decision rows (every route).

        * rejected_before: an Owner reject mark tombstoned this claim (same h1 and
          scope). Permanent; citing the rejection as ``supersedes`` does not help.
        * duplicate_retired: the same claim sits retired (not active) in this file.
          Revocable: restoring the row lifts the block. Overflow-archive copies keep
          their 4.21.0 rule (a queued write is a duplicate, a reviewed write is not);
          that response now also names where and why the copy was archived.
        A re-proposal with different text that cites a tombstoned id is staged and
        flagged ``reproposal_of_rejected``.
        """
        from .isolated_store import PRODUCTION, REPLAY_EXPERIENCE, carries_replay_marker

        if self._store_mode == PRODUCTION and carries_replay_marker(entry):
            from .isolated_store import refuse_replay_import

            return refuse_replay_import(self, entry)
        if self._store_mode == REPLAY_EXPERIENCE:
            entry["store_mode"] = REPLAY_EXPERIENCE
        stone = _tombstones.lookup(self.root, kind, entry)
        if stone is not None:
            self._audit.log(
                "refused", f"knowledge/{kind}s",
                detail=f"rejected_before rejection_id={stone.get('id')}",
                source_tool=str(entry.get("source_tool") or ""),
            )
            return {
                "status": "rejected_before",
                "rejection_id": stone.get("id"),
                "message": "The Owner rejected this before; it is not proposed again.",
            }
        h1, _h2 = _tombstones.claim_hashes(kind, entry)
        scope = _tombstones.scope_of(entry)
        retired = None
        for row in rows:
            if (row.get("status") or "active") == "active":
                continue
            if row.get("snapshot_of") or row.get("status") == "superseded":
                continue  # a version snapshot of a live row, not a retired claim
            if _tombstones.scope_of(row) == scope and _tombstones.claim_hashes(kind, row)[0] == h1:
                retired = {"existing_id": row.get("id"), "where": "retired",
                           "reason": row.get("status") or "outdated"}
                break
        if retired is not None:
            self._audit.log(
                "refused", f"knowledge/{kind}s",
                detail=f"duplicate_retired existing_id={retired['existing_id']} where={retired['where']}",
                source_tool=str(entry.get("source_tool") or ""),
            )
            return {"status": "duplicate_retired", **retired,
                    "message": "The same entry is retired; the Owner can restore it."}
        for key in ("supersedes", "pending_supersedes"):
            cited = str(entry.get(key) or "")
            if cited and _tombstones.by_id(self.root, cited) is not None:
                entry.pop(key, None)
                entry["reproposal_of_rejected"] = cited
        return None

    def _archive_with_reject(self, kind: str, item_id: str, owner_reject: str, archive,
                             expected_version: int | None = None) -> dict:
        """Archive a row; tombstone it only for an explicit Owner reject mark.

        The tombstone is written FIRST, so the Owner's rejection holds even if the
        status write that follows never lands. That window is visible, not silent:
        doctor lists a tombstoned row that is still pending, and re-applying the
        same reject mark finishes it (the tombstone append is idempotent).

        A reject mark holds the knowledge write lock across the version check,
        the tombstone and the status write: a row changed since the Owner
        reviewed it (``expected_version``) gets neither.
        """
        if owner_reject and _review_boundary.mcp_origin():
            return _review_boundary.refusal(item_id, action="reject")
        if not owner_reject:
            return archive()
        from .storage import hold_directory_lock

        with hold_directory_lock(self._knowledge_dir, timeout=30):
            _t, before = self._find_item_by_id(item_id)
            if isinstance(before, dict) and expected_version is not None:
                current = int(before.get("version") or 1)
                if current != expected_version:
                    return {"error": "version_conflict", "item_id": item_id,
                            "expected_version": expected_version, "actual_version": current,
                            "current_version": current, "changed": False}
            if isinstance(before, dict) and before.get("tier") == "staging":
                _tombstones.append(
                    self.root, kind, before, via=owner_reject,
                    prior_rejection_id=str(before.get("reproposal_of_rejected") or ""),
                )
            return archive()

    def tombstoned_but_pending(self) -> list[dict]:
        """Rows an Owner reject mark tombstoned whose status write did not land."""
        stones = {r.get("id"): r for r in _tombstones.load(self.root) if isinstance(r.get("id"), str)}
        if not stones:
            return []
        out = []
        for kind, rows in (
            ("lesson", self.get_lessons(limit=None, _update_access=False)),
            ("decision", self.get_decisions(limit=None, _update_access=False)),
        ):
            for row in rows:
                if row.get("id") in stones:
                    out.append({"id": row.get("id"), "kind": kind, "tier": row.get("tier")})
        for entry in self._read_playbook_index():
            if entry.get("id") in stones and entry.get("status", "active") == "active":
                out.append({"id": entry.get("id"), "kind": "playbook", "tier": "staging"})
        return out

    def _hold_duplicate_candidate(
        self, entry: dict, existing: dict, similarity: float, result_box: dict
    ) -> None:
        """Queue a very similar (not identical) new row for the Owner, in every mode.

        The row is stored as pending with ``duplicate_candidate`` naming the
        earlier entry. A deliberately inactive, negative or archived row is left
        alone and gets no marker, so the write reply matches what was stored.
        """
        if (
            entry.get("status", "active") != "active"
            or entry.get("tier") == "archived"
            or entry.get("memory_state") in {"rejected", "deprecated"}
        ):
            return
        record = _dedup_review.candidate_record(existing.get("id", ""), similarity)
        entry["duplicate_candidate"] = record
        # Same reset as the strict-mode gate: nothing pre-approves a pending row.
        for key in [k for k in entry if k.startswith(("promotion_", "promoted_", "approval_"))]:
            entry.pop(key, None)
        entry.pop("user_confirmed", None)
        entry["tier"] = "staging"
        entry["memory_state"] = "staging"
        entry["approval_status"] = "pending"
        entry["approval_required"] = True
        self._refresh_labeling(entry)
        result_box["gate_note"] = (
            f"duplicate-candidate->staging (of {record['existing_id']}, sim={record['similarity']:.2f})"
        )

    def add_lesson(
        self,
        lesson: dict | str,
        domain: str = "",
        detail: str = "",
        source_tool: str = "",
        source_url: str = "",
        _audit_metadata_only: bool = False,
        allow_similar_new: bool = False,
        *,
        _replay_admission: bool = False,
        _isolated_event_key: str | None = None,
        _isolated_supersedes: str | None = None,
        **extra: Any,
    ) -> dict:
        """Add a lesson learned.

        Accepts either the original dict form or a convenience form:
        add_lesson("summary", "domain", source_tool="codex").
        Isolated replay admission may keep similar new summaries in the related
        tier; this internal option is unavailable to production roots or MCP.
        """
        if _isolated_event_key is not None or _isolated_supersedes is not None:
            from .isolated_store import GuardRefused, MARKER, root_mode, validate_event_key

            if _review_boundary.mcp_origin() or not (self.root / MARKER).is_file():
                raise GuardRefused("isolated_event_parameters_not_supported")
            root_mode(self.root, self._store_mode)
            validate_event_key(_isolated_event_key)
            if _isolated_supersedes is not None:
                from .isolated_store import _identifier

                _identifier(_isolated_supersedes, "supersedes")
        if _replay_admission:
            from .isolated_store import GuardRefused, REPLAY_EXPERIENCE

            if (_replay_admission is not True or self._store_mode != REPLAY_EXPERIENCE
                    or _review_boundary.mcp_origin()):
                raise GuardRefused("replay_parameters_not_supported")
            allow_similar_new = True
        path = self._knowledge_dir / "lessons.json"

        allow_internal_provenance = extra.pop("_allow_internal_provenance", False) is True
        tier_explicit = ("tier" in lesson) if isinstance(lesson, dict) else False
        tier_explicit = tier_explicit or ("tier" in extra)

        if isinstance(lesson, dict):
            new_lesson = dict(lesson)
            for k in ("summary", "detail", "domain"):
                if k in new_lesson and not isinstance(new_lesson[k], str):
                    new_lesson[k] = str(new_lesson[k])
        else:
            new_lesson = {"summary": str(lesson)}
            if domain:
                new_lesson["domain"] = domain
            if detail:
                new_lesson["detail"] = detail
            if source_tool:
                new_lesson["source_tool"] = source_tool
            if source_url:
                new_lesson["source_url"] = source_url

        for key, value in extra.items():
            if value is not None:
                new_lesson[key] = value

        if _isolated_event_key is not None:
            new_lesson["event_key"] = _isolated_event_key
            # Ordinary IDs derive from summary + second-resolution timestamp;
            # distinct events with identical text need independent row IDs too.
            new_lesson["id"] = hashlib.sha256(_isolated_event_key.encode("utf-8")).hexdigest()

        new_lesson = self._normalize_project_scope_for_entry(new_lesson)

        if not allow_internal_provenance:
            _strip_untrusted_freshness_provenance(new_lesson)
        _write_provenance.stamp(new_lesson, allow_reserved=allow_internal_provenance)

        for _field in _capacity.SYSTEM_FIELDS:
            new_lesson.pop(_field, None)
        _dedup_review.strip_caller_fields(new_lesson)

        new_lesson = self._repair_incoming_text(new_lesson)
        applies_refusal = _applies_when.prepare(new_lesson)
        if applies_refusal is not None:
            return applies_refusal
        new_lesson["timestamp"] = new_lesson.get("timestamp") or _now_iso()
        new_lesson = self._ensure_fields(new_lesson, "lesson")
        self._avoid_archived_id(new_lesson, "lesson")
        _gate_note = self._apply_write_risk_gate(new_lesson, tier_explicit=tier_explicit)

        # Round-3: embedding neighbors of the identity text, computed BEFORE the
        # write lock (gated; [] unless hybrid+backend+not-encrypted). Used only
        # to cross-link when the lexical tier passes — never to reject.
        semantic_neighbors = self._semantic_neighbors_for_write(
            new_lesson.get("summary", ""), exclude_id=new_lesson.get("id", "")
        )

        result_box: dict[str, dict] = {}
        lesson_ctx = _capacity.CapacityContext(source_tool=new_lesson.get("source_tool", ""))

        def _mutate_lessons(lessons: list[dict]) -> list[dict]:
            guard = (self._isolated_event_guard(new_lesson, lessons)
                     if _isolated_event_key is not None else self._insert_guard("lesson", new_lesson, lessons))
            if guard is not None:
                result_box["result"] = guard
                return lessons
            archived_twin = (self._batch_archived_twin("lesson", new_lesson)
                             if _isolated_event_key is None else None)
            if archived_twin is not None:
                result_box["result"] = {
                    "status": "duplicate",
                    "similarity": 1.0,
                    "existing_id": archived_twin.get("id"),
                    "existing_summary": archived_twin.get("summary"),
                    "message": "与本批次刚移入溢出归档的条目相同，未重复添加",
                    "likely_revision": False,
                    "in_overflow_archive": True,
                }
                return lessons
            # Three-tier dedup: exact duplicate / semantically related / pass
            same_scope_lessons = [
                self._ensure_fields(existing, "lesson")
                for existing in lessons
                if _isolated_event_key is None and self._entries_share_project_scope(new_lesson, existing)
            ]
            best_sim = 0.0
            best_match = None
            # Only the same claim (normalized text hash, same scope) is refused.
            new_key = _dedup_review.exact_key("lesson", new_lesson)
            exact_match = None
            for existing in same_scope_lessons:
                if existing.get("status") != "active":
                    continue
                sim = self._bigram_similarity(
                    new_lesson.get("summary", ""),
                    existing.get("summary", ""),
                )
                if sim > best_sim:
                    best_sim = sim
                    best_match = existing
                if exact_match is None and _dedup_review.exact_key("lesson", existing) == new_key:
                    exact_match = existing
            if exact_match is not None:
                best_match, best_sim = exact_match, 1.0

            if best_sim >= SIMILARITY_DUPLICATE_THRESHOLD and best_match:
                # Check for supplement markers — demote to related if new text
                # signals extension/supplement rather than true duplication
                new_summary_lower = new_lesson.get("summary", "").lower()
                existing_summary_lower = (best_match.get("summary") or "").lower()
                has_supplement_signal = any(
                    marker in new_summary_lower and marker not in existing_summary_lower
                    for marker in _SUPPLEMENT_MARKERS
                )
                summaries_identical = exact_match is not None
                if not summaries_identical:
                    if not allow_similar_new and not has_supplement_signal:
                        # Very similar but not the same claim: stored, held for
                        # the Owner as a duplicate candidate (never refused).
                        self._hold_duplicate_candidate(new_lesson, best_match, best_sim, result_box)
                    # allow_similar_new / supplement: the related tier below.
                else:
                    # Tier 1: exact duplicate — reject, but never silently: a
                    # differing body means this is probably a REVISION, and the
                    # rejection must carry the explicit path to revise it.
                    detail_differs = (best_match.get("detail") or "") != (
                        new_lesson.get("detail") or ""
                    )
                    domain_differs = (best_match.get("domain") or "") != (
                        new_lesson.get("domain") or ""
                    )
                    applies_differs = _applies_when.text_of(best_match) != _applies_when.text_of(new_lesson)
                    likely_revision = bool(detail_differs or domain_differs or applies_differs)
                    result = {
                        "status": "duplicate",
                        "similarity": round(best_sim, 2),
                        "existing_id": best_match.get("id"),
                        "existing_summary": best_match.get("summary"),
                        "message": f"与现有教训相似度 {best_sim:.0%}，未重复添加",
                        "likely_revision": likely_revision,
                    }
                    # Identical content has no new-entry bypass; the reply
                    # names the existing entry and how to revise it.
                    result["guidance"] = {
                        "existing": _dedup_review.existing_guidance(best_match.get("id", ""), "lesson"),
                    }
                    if likely_revision:
                        # EXACT claim identity: safe to point at the revision
                        # target (v4.19.1: a similarity match never does; it
                        # is a duplicate candidate instead, see above).
                        result["guidance"]["revision"] = {
                            "tool_hint": "update_knowledge",
                            "target_id": best_match.get("id"),
                            "expected_version": int(best_match.get("version") or 1),
                        }
                    result_box["result"] = result
                    return lessons

            if best_sim >= SIMILARITY_THRESHOLD and best_match:
                # Tier 2: semantically related — add but link
                new_id = new_lesson.get("id", "")
                existing_id = best_match.get("id", "")
                # Guard against self-reference
                if existing_id and existing_id != new_id and existing_id not in new_lesson.get("related_ids", []):
                    new_lesson.setdefault("related_ids", []).append(existing_id)
                if new_id and new_id != existing_id and new_id not in best_match.get("related_ids", []):
                    best_match.setdefault("related_ids", []).append(new_id)
                new_lesson["_dedup_note"] = f"related to {existing_id} (sim={best_sim:.0%})"

            # Round-3 additive hook: when lexical passed (best_sim < threshold),
            # surface a close embedding neighbor by cross-linking only. Re-verifies
            # the neighbor against this fresh active list inside the lock.
            self._semantic_crosslink_in_lock(
                new_lesson, same_scope_lessons, semantic_neighbors, best_sim
            )

            # A lesson that names another lesson in ``supersedes`` is a revision
            # proposal: it always waits for the Owner, and the supersedes edge
            # is written when it is approved (as for decisions).
            supersede_target = str(new_lesson.get("supersedes") or "")
            if supersede_target:
                target_row = next(
                    (
                        row for row in lessons
                        if str(row.get("id") or "") == supersede_target
                        and not self._is_snapshot_record(row)
                    ),
                    None,
                )
                if target_row is not None and self._entries_share_project_scope(new_lesson, target_row):
                    self._hold_for_owner(new_lesson, "supersede_proposal")
                    new_lesson["pending_supersedes"] = supersede_target
                    lesson_ctx.supersede_target = supersede_target
            if _isolated_supersedes is not None:
                from .isolated_store import GuardRefused, _family_key

                target = next((r for r in lessons if r.get("id") == _isolated_supersedes), None)
                if target is None or target.get("status", "active") != "active":
                    raise GuardRefused("supersedes_inactive")
                if (_family_key(target.get("source_family")) != _family_key(new_lesson.get("source_family"))
                        or any(target.get(k) != new_lesson.get(k) for k in ("subject_id", "source_decision_point"))):
                    raise GuardRefused("supersedes_identity_mismatch")
                if new_lesson.get("tier") != "verified":
                    raise GuardRefused("not_verified_after_write")
                # Both rows are committed by the SAME atomic lessons.json replace.
                # No Owner-proposal edge or separate archive/retire write is used.
                target["status"] = "retired"
                target["superseded_by"] = new_lesson["id"]
                new_lesson["supersedes"] = target["id"]
            self._redirect_when_verified_full(new_lesson, lessons)
            # A queued capture already in the archive is not placed there again.
            if _isolated_event_key is None and _capacity.pool_of(new_lesson) != _capacity.POOL_V:
                archived_copy = self._archived_identity_twin("lesson", new_lesson)
                if archived_copy is not None:
                    result_box["result"] = self._archived_duplicate_result("lesson", archived_copy)
                    return lessons
            lessons.append(new_lesson)
            result_box["result"] = new_lesson
            return lessons

        outcome = self._update_entries(path, "lesson", _mutate_lessons, capacity_ctx=lesson_ctx)
        result = result_box["result"]
        if result.get("status") in ("duplicate", "rejected_before", "duplicate_retired",
                                    "replay_experience_import_refused", "event_key_conflict"):
            return result
        _gate_note = result_box.get("gate_note", _gate_note)

        summary = new_lesson.get("summary", "")
        if _audit_metadata_only:
            # unsupervised transcript-derived capture: the audit trail carries
            # category + gate only, never item text (B-F1 privacy contract)
            self._audit.log(
                "write", "knowledge/lessons",
                detail=f"[{_gate_note}] [metadata-only]",
                source_tool=new_lesson.get("source_tool", ""),
            )
        else:
            self._audit.log(
                "write", "knowledge/lessons",
                detail=f"[{_gate_note}] {summary[:100]}",
                source_tool=new_lesson.get("source_tool", ""),
            )
        if new_lesson.get("domain"):
            for _d in new_lesson["domain"].split(","):
                _d = _d.strip()
                if _d:
                    self.increment_domain_usage(_d)
        return self._with_capacity_result(new_lesson, outcome)

    def _isolated_event_guard(self, entry: dict, rows: list[dict]) -> dict | None:
        """Key-based twin rules, called only by mode-gated isolated admission."""
        from .isolated_store import PRODUCTION, REPLAY_EXPERIENCE, carries_replay_marker, content_hash

        if self._store_mode == PRODUCTION and carries_replay_marker(entry):
            from .isolated_store import refuse_replay_import

            return refuse_replay_import(self, entry)
        if self._store_mode == REPLAY_EXPERIENCE:
            entry["store_mode"] = REPLAY_EXPERIENCE
        key = entry["event_key"]
        if any(stone.get("event_key") == key for stone in _tombstones.load(self.root)):
            return {"status": "rejected_before"}
        for row in rows + list(self._archive_current_rows("lesson").values()):
            if self._is_snapshot_record(row) or row.get("event_key") != key:
                continue
            status = ("duplicate_retired" if (row.get("status") or "active") != "active"
                      else "duplicate" if content_hash(row) == content_hash(entry) else "event_key_conflict")
            return {"status": status, "existing_id": row.get("id")}
        return None

    def _audit_capacity_moves(self, entry_type: str, outcome: CapacityOutcome, source_tool: str = "") -> None:
        """Audit each archived row (id and reason only) and add it to the open batch's list."""
        resource = f"knowledge/{entry_type}s"
        for archived_id, reason in outcome.archived:
            self._audit.log(
                "archive", resource,
                detail=f"{reason} id={archived_id}",
                source_tool=source_tool,
            )
        batch = _OVERFLOW_BATCH.get()
        if batch is not None:
            batch["archived"].extend(outcome.archived_ids)

    @staticmethod
    def _invalid_status_error(item_id: str, updates: dict) -> dict | None:
        """Reject a status a caller may not set (``superseded`` is system-only)."""
        if "status" not in updates or updates["status"] in _capacity.UPDATABLE_STATUSES:
            return None
        return {
            "error": "invalid_status",
            "item_id": item_id,
            "status": updates["status"],
            "allowed": sorted(_capacity.UPDATABLE_STATUSES),
            "message": "status must be one of " + ", ".join(sorted(_capacity.UPDATABLE_STATUSES)),
        }

    @staticmethod
    def _capacity_refusal(write, item_id: str) -> dict | None:
        """Run ``write``; return an error dict instead of raising a capacity refusal."""
        try:
            write()
        except _capacity.CapacityRefused as exc:
            return {
                "error": "capacity_full",
                "item_id": item_id,
                "kind": exc.kind,
                "hard_cap": exc.hard_cap,
                "message": "reviewed entries are at their limit; retire or archive some before adding more",
            }
        except _capacity.QueueFull as exc:
            return {
                "error": "review_queue_full",
                "item_id": item_id,
                "kind": exc.kind,
                "ceiling": exc.ceiling,
                "message": "the review queue is full; review or archive queued entries first",
            }
        except _pinning.PinnedTargetRefused as exc:
            return _pinning.pinned_target_refusal(item_id, exc.targets)
        return None

    def _redirect_when_verified_full(self, new_row: dict, rows: list[dict]) -> None:
        """Send a new verified row to the review queue when the verified budget is full."""
        if new_row.get("tier") != "verified":
            return
        limits = _capacity.limits_from_env()
        budget = sum(
            1 for row in rows
            if row is not new_row and _capacity.pool_of(row) in (_capacity.POOL_V, _capacity.POOL_QD)
        )
        if budget < limits.hard_cap:
            return
        new_row["tier"] = "staging"
        new_row["memory_state"] = "staging"
        new_row["approval_status"] = "pending"
        new_row["approval_required"] = True
        new_row["approval_reason"] = "capacity"
        self._refresh_labeling(new_row)

    @staticmethod
    def _with_capacity_result(row: dict, outcome: CapacityOutcome) -> dict:
        """The write result: archived ids and, when the row itself went to the archive, its placement."""
        archived_ids = outcome.archived_ids
        if not archived_ids:
            return row
        out = dict(row)
        out["overflow_archived_ids"] = list(archived_ids)
        if row.get("id") in outcome.placed_ids:
            out["placement"] = "archived"
        return out

    def get_lessons(
        self,
        domain: str | None = None,
        source_tool: str | None = None,
        project_folder: str | None = None,
        limit: int | None = 50,
        tier: str | None = None,
        _update_access: bool = True,
        _migrate_fields: bool = True,
    ) -> list[dict]:
        path = self._knowledge_dir / "lessons.json"
        lessons = self._read_entries(path, "lesson", migrate=_migrate_fields)
        result = []
        for lesson in lessons:
            if lesson.get("status") != "active":
                continue
            if tier is not None and (lesson.get("tier") or lesson.get("memory_state")) != tier:
                continue
            if domain:
                lesson_domains = {d.strip() for d in (lesson.get("domain") or "").split(",") if d.strip()}
                if domain not in lesson_domains:
                    continue
            if source_tool and lesson.get("source_tool") != source_tool:
                continue
            if not self._entry_visible_for_project(lesson, project_folder):
                continue
            result.append(lesson)
        result = result[-limit:] if limit is not None else result
        if _update_access and result and not self._read_only:
            self._record_lesson_reads(result)
        self._audit.log("read", "knowledge/lessons", detail=f"returned {len(result)} items")
        if _update_access:
            # Model-facing read: never surface raw ciphertext as content.
            # (Export/internal callers pass _update_access=False and keep the
            # recoverable ciphertext untouched.)
            result = self._display_sanitize(result, "lesson")
        return result

    def _record_lesson_reads(self, lessons: list[dict]) -> None:
        """Count a read of ``lessons`` (best-effort; skipped while a writer holds the lock).

        A read-only handle never counts reads: it must not write the store. A
        read only counts an access; ``last_reviewed`` is set by the Owner's
        confirm / review actions, never by a read.
        """
        if self._read_only:
            return
        now = _now_iso()
        selected_ids = {lesson.get("id") for lesson in lessons if lesson.get("id")}
        for lesson in lessons:
            lesson["access_count"] = lesson.get("access_count", 0) + 1

        def _bump_access(entries: list[dict]) -> list[dict]:
            for entry in entries:
                if entry.get("id") in selected_ids:
                    entry["access_count"] = entry.get("access_count", 0) + 1
            return entries

        self._update_entries(
            self._knowledge_dir / "lessons.json", "lesson", _bump_access, blocking=False
        )

    def update_lesson(
        self, lesson_id: str, updates: dict, expected_version: int | None = None
    ) -> dict:
        """Update fields on a lesson entry.

        v3.31 P0-1: ``tier`` is now updatable so users can promote a staging
        lesson to ``verified`` or demote a stale ``verified`` lesson to
        ``archived`` in a single call, instead of the previous two-step
        ``archive_knowledge`` + ``add_lesson`` workaround. Tier change is
        recorded in the audit log so the transition is traceable.

        v4.19 revision contract (state machine addendum v2.2): content changes
        create an immutable snapshot and bump the lazily-materialized numeric
        ``version``; metadata-only changes (tier/status) do neither. An
        ``expected_version`` that no longer matches the current head fails
        closed with zero writes (CAS). An updates dict that changes nothing is
        a no-op: no timestamp touch, no snapshot, no version bump.
        """
        path = self._knowledge_dir / "lessons.json"
        updates = self._repair_incoming_text(dict(updates))
        smuggled = sorted(self._LINEAGE_FIELDS.intersection(updates))
        if smuggled:
            return {
                "error": "lineage_fields_rejected",
                "item_id": lesson_id,
                "fields": smuggled,
                "message": "version-lineage fields are generated internally by the revision primitive; resend the update without them",
            }
        immutable = _write_provenance.update_refusal(lesson_id, updates)
        if immutable:
            return immutable
        invalid_status = self._invalid_status_error(lesson_id, updates)
        if invalid_status:
            return invalid_status
        applies_refusal = _applies_when.prepare_update(updates, item_id=lesson_id)
        if applies_refusal is not None:
            return applies_refusal
        allowed_fields = {"summary", "detail", "domain", "status", "tier", _applies_when.FIELD}
        content_fields = {"summary", "detail", "domain", _applies_when.FIELD}
        valid_tiers = {"staging", "verified", "archived"}
        result_box: dict[str, Any] = {}

        def _mutate_lessons(lessons: list[dict]) -> list[dict]:
            existing_ids = {str(item.get("id")) for item in lessons if item.get("id")}
            for lesson in lessons:
                if lesson.get("id") != lesson_id:
                    continue
                if self._is_snapshot_record(lesson):
                    result_box["result"] = {
                        "error": "snapshot_immutable",
                        "item_id": lesson_id,
                    }
                    return lessons
                if _pinning.mcp_refuses(lesson):
                    result_box["result"] = _pinning.refusal(lesson_id, "lesson", lesson)
                    return lessons
                decided = _review_boundary.update_refusal(lesson, updates, lesson_id)
                if decided is not None:
                    result_box["result"] = decided
                    return lessons
                current_version = int(lesson.get("version") or 1)
                if expected_version is not None and expected_version != current_version:
                    result_box["result"] = {
                        "error": "version_conflict",
                        "item_id": lesson_id,
                        "expected_version": expected_version,
                        "actual_version": current_version,
                        "current_version": current_version,
                    }
                    return lessons
                before = dict(lesson)
                content_changed = False
                any_changed = False
                old_tier = lesson.get("tier")
                tier_changed = False
                new_tier = None
                now = _now_iso()
                for key, value in updates.items():
                    if key not in allowed_fields:
                        continue
                    if key == "tier":
                        if value not in valid_tiers:
                            result_box["result"] = {
                                "error": (
                                    f"Invalid tier {value!r}; "
                                    f"must be one of {sorted(valid_tiers)}"
                                )
                            }
                            return lessons
                        if value != old_tier:
                            tier_changed = True
                            new_tier = value
                    if key == _applies_when.FIELD and not value:
                        # an empty value clears the condition; no empty key is kept
                        if lesson.get(key):
                            any_changed = content_changed = True
                        lesson.pop(key, None)
                        continue
                    if value != lesson.get(key):
                        any_changed = True
                        if key in content_fields:
                            content_changed = True
                        lesson[key] = value
                if not any_changed:
                    result_box["result"] = dict(lesson)
                    result_box["result"]["revision_outcome"] = "noop"
                    result_box["noop"] = True
                    return lessons
                lesson["last_updated"] = now
                if tier_changed and new_tier != "staging":
                    _dedup_review.clear_review_fields(lesson)
                if content_changed:
                    snapshot_id = self._next_snapshot_id(
                        "lesson", lesson_id, current_version, existing_ids
                    )
                    snapshot = dict(before)
                    snapshot["id"] = snapshot_id
                    snapshot["status"] = "superseded"
                    snapshot["tier"] = "archived"
                    snapshot["snapshot_of"] = lesson_id
                    snapshot["superseded_by"] = lesson_id
                    snapshot["superseded_at"] = now
                    snapshot["last_updated"] = now
                    snapshot["snapshot_version"] = current_version
                    snapshot = self._ensure_fields(snapshot, "lesson")
                    lessons.append(snapshot)
                    result_box["snapshot_id"] = snapshot_id
                    lesson["version"] = current_version + 1
                lesson = self._ensure_fields(lesson, "lesson")
                result_box["result"] = lesson
                result_box["tier_changed"] = tier_changed
                result_box["old_tier"] = old_tier
                result_box["new_tier"] = new_tier
                return lessons
            result_box["result"] = {"error": f"Lesson not found: {lesson_id}"}
            result_box["not_found"] = True
            return lessons

        outcome_box: dict[str, CapacityOutcome] = {}
        refusal = self._capacity_refusal(
            lambda: outcome_box.setdefault("outcome", self._update_entries(
                path, "lesson", _mutate_lessons,
                capacity_ctx=_capacity.CapacityContext(
                    on_queue_full="refuse", keep_ids=frozenset({lesson_id})
                ),
            )),
            lesson_id,
        )
        if refusal is not None:
            return refusal
        if result_box.get("not_found"):
            return self._archived_update_error(lesson_id) or result_box["result"]
        result = result_box["result"]
        if result_box.get("tier_changed"):
            self._audit.log(
                "write",
                "knowledge/tier_change",
                detail=f"lesson {lesson_id}: {result_box.get('old_tier')} -> {result_box.get('new_tier')}",
            )
        snapshot_id = result_box.get("snapshot_id")
        if snapshot_id:
            self._commit_version_edge(lesson_id, snapshot_id)
            self._audit.log(
                "write",
                "knowledge/version_snapshot",
                detail=f"lesson {lesson_id} supersedes {snapshot_id}",
            )
        return self._with_capacity_result(result, outcome_box.get("outcome") or CapacityOutcome())

    def archive_lesson(
        self, lesson_id: str, *, _owner_reject: str = "", expected_version: int | None = None
    ) -> dict:
        """Mark a lesson as outdated without deleting it."""
        return self._archive_with_reject(
            "lesson", lesson_id, _owner_reject,
            lambda: self.update_lesson(lesson_id, {"status": "outdated"}, expected_version=expected_version),
            expected_version=expected_version)

    def add_decision(
        self,
        decision: dict | str,
        choice: str = "",
        reasoning: str = "",
        alternatives: list[str] | None = None,
        source_tool: str = "",
        project: str = "",
        _audit_metadata_only: bool = False,
        **extra: Any,
    ) -> dict:
        """Record a key decision.

        Accepts either the original dict form or:
        add_decision("question", "choice", "reasoning").
        """
        path = self._knowledge_dir / "decisions.json"

        allow_internal_provenance = extra.pop("_allow_internal_provenance", False) is True
        tier_explicit = ("tier" in decision) if isinstance(decision, dict) else False
        tier_explicit = tier_explicit or ("tier" in extra)

        if isinstance(decision, dict):
            new_decision = dict(decision)
        else:
            new_decision = {"question": str(decision), "choice": choice}
            if reasoning:
                new_decision["reasoning"] = reasoning
            if alternatives:
                new_decision["alternatives"] = alternatives
            if source_tool:
                new_decision["source_tool"] = source_tool
            if project:
                new_decision["project"] = self._sanitize_project(project)

        for key, value in extra.items():
            if value is not None:
                new_decision[key] = value

        new_decision = self._normalize_project_scope_for_entry(new_decision)

        if not allow_internal_provenance:
            _strip_untrusted_freshness_provenance(new_decision)
        _write_provenance.stamp(new_decision, allow_reserved=allow_internal_provenance)

        for _field in _capacity.SYSTEM_FIELDS:
            new_decision.pop(_field, None)
        _dedup_review.strip_caller_fields(new_decision)
        # Written by the scope check below, never by a caller.
        new_decision.pop(_applies_when.KEPT_ALONGSIDE, None)

        new_decision = self._repair_incoming_text(new_decision)
        applies_refusal = _applies_when.prepare(new_decision)
        if applies_refusal is not None:
            return applies_refusal
        # Sanitize project field regardless of input path (dict or kwargs)
        if new_decision.get("project"):
            new_decision["project"] = self._sanitize_project(new_decision["project"])

        new_decision["timestamp"] = new_decision.get("timestamp") or _now_iso()
        new_decision = self._ensure_fields(new_decision, "decision")
        self._avoid_archived_id(new_decision, "decision")
        _gate_note = self._apply_write_risk_gate(new_decision, tier_explicit=tier_explicit)

        new_title = self._entry_identity_text(new_decision, "decision")

        # Round-3: embedding neighbors of the identity text, computed BEFORE the
        # write lock (gated; [] unless hybrid+backend+not-encrypted). Used only
        # to cross-link when the lexical tier passes — never to reject.
        semantic_neighbors = self._semantic_neighbors_for_write(
            new_title, exclude_id=new_decision.get("id", "")
        )

        result_box: dict[str, dict] = {}
        supersedes_box: dict[str, str | None] = {}
        decision_ctx = _capacity.CapacityContext(source_tool=new_decision.get("source_tool", ""))

        def _mutate_decisions(decisions: list[dict]) -> list[dict]:
            guard = self._insert_guard("decision", new_decision, decisions)
            if guard is not None:
                result_box["result"] = guard
                return decisions
            archived_twin = self._batch_archived_twin("decision", new_decision)
            if archived_twin is not None:
                result_box["result"] = {
                    "status": "duplicate",
                    "similarity": 1.0,
                    "existing_id": archived_twin.get("id"),
                    "existing_title": self._entry_identity_text(archived_twin, "decision"),
                    "message": "与本批次刚移入溢出归档的决策相同，未重复添加",
                    "in_overflow_archive": True,
                }
                return decisions
            # Three-tier dedup for decisions.
            # >= (not strict >) so that when multiple entries share the same
            # similarity (e.g. same question text, sim=1.0), the LAST entry
            # (most recent by list position) wins. This is correct for both
            # dedup (compare against the latest) and auto-supersedes (chain
            # should target the most recent predecessor, not an older one).
            same_scope_decisions = [
                self._ensure_fields(existing, "decision")
                for existing in decisions
                if self._entries_share_project_scope(new_decision, existing)
            ]
            best_sim = 0.0
            best_match = None
            # Only the same claim (question, else title, + choice; normalized
            # text hash, same scope) is refused.
            new_key = _dedup_review.exact_key("decision", new_decision)
            exact_match = None
            for existing in same_scope_decisions:
                if existing.get("status") != "active":
                    continue
                existing_title = self._entry_identity_text(existing, "decision")
                sim = self._bigram_similarity(new_title, existing_title)
                if sim >= best_sim:
                    best_sim = sim
                    best_match = existing
                if _dedup_review.exact_key("decision", existing) == new_key:
                    exact_match = existing  # the latest identical row, like best_match

            # Track whether the new decision should auto-supersede the best match.
            # Set when same question + different choice (a decision revision).
            auto_supersedes_target: str | None = None
            inferred_row: dict | None = None

            if exact_match is not None:
                result_box["result"] = {
                    "status": "duplicate",
                    "similarity": 1.0,
                    "existing_id": exact_match.get("id"),
                    "existing_title": self._entry_identity_text(exact_match, "decision"),
                    "message": "与现有决策相似度 100%，未重复添加",
                    "guidance": {
                        "existing": _dedup_review.existing_guidance(exact_match.get("id", ""), "decision"),
                    },
                }
                return decisions
            if best_sim >= SIMILARITY_DUPLICATE_THRESHOLD and best_match:
                # For decisions: different choice on same question = conflict, not duplicate
                new_choice = (new_decision.get("choice") or "").strip().lower()
                existing_choice = (best_match.get("choice") or "").strip().lower()
                choices_differ = new_choice and existing_choice and new_choice != existing_choice
                new_title_lower = new_title.lower()
                existing_title_lower = self._entry_identity_text(best_match, "decision").lower()
                has_supplement = any(
                    m in new_title_lower and m not in existing_title_lower
                    for m in _SUPPLEMENT_MARKERS
                )
                if not choices_differ and not has_supplement:
                    # Very similar but not the same claim (an opposite
                    # conclusion can be one word away): stored and held for the
                    # Owner as a duplicate candidate, never refused.
                    self._hold_duplicate_candidate(new_decision, best_match, best_sim, result_box)
                # Different choice or supplement — fall through to related tier.
                # Same question + different choice → the new decision proposes to
                # supersede the old. A shared title is not enough when both rows
                # also state a question: the questions must match as well.
                if choices_differ and self._same_decision_question(new_decision, best_match):
                    auto_supersedes_target = best_match.get("id")
                    inferred_row = best_match

            # A same-question decision that this batch just moved to the archive
            # is no longer in the active list; this one revises it all the same.
            if auto_supersedes_target is None and not new_decision.get("supersedes"):
                archived_prior = self._batch_archived_revision(new_decision)
                if archived_prior is not None:
                    auto_supersedes_target = archived_prior.get("id")
                    inferred_row = archived_prior

            # Same question, other choice, but the two plainly apply to
            # different situations: no replacement is inferred (no
            # pending_supersedes, no edge). The new decision still waits for
            # the Owner, in every approval mode; its card says which decision
            # it shares the question with and suggests keeping both. Approving
            # it keeps both; rejecting it drops it. The two are linked as
            # related (below, or here for a row that is no longer in the active
            # list). A target the caller named in ``supersedes`` is not touched
            # by this.
            if (
                auto_supersedes_target
                and inferred_row is not None
                and not new_decision.get("supersedes")
                and self._scopes_clearly_differ(new_decision, inferred_row)
            ):
                kept_id = str(auto_supersedes_target)
                auto_supersedes_target = None
                if kept_id != new_decision.get("id") and kept_id not in new_decision.get("related_ids", []):
                    new_decision.setdefault("related_ids", []).append(kept_id)
                new_decision[_applies_when.KEPT_ALONGSIDE] = kept_id
                result_box["kept_alongside"] = kept_id

            if best_sim >= SIMILARITY_THRESHOLD and best_match:
                new_id = new_decision.get("id", "")
                existing_id = best_match.get("id", "")
                # Guard against self-reference
                if existing_id and existing_id != new_id and existing_id not in new_decision.get("related_ids", []):
                    new_decision.setdefault("related_ids", []).append(existing_id)
                if new_id and new_id != existing_id and new_id not in best_match.get("related_ids", []):
                    best_match.setdefault("related_ids", []).append(new_id)
                new_decision["_dedup_note"] = f"related to {existing_id} (sim={best_sim:.0%})"

            # Round-3 additive hook: when lexical passed (best_sim < threshold),
            # surface a close embedding neighbor by cross-linking only. Re-verifies
            # the neighbor against this fresh active list inside the lock.
            self._semantic_crosslink_in_lock(
                new_decision, same_scope_decisions, semantic_neighbors, best_sim
            )

            self._redirect_when_verified_full(new_decision, decisions)
            # A queued capture already in the archive is not placed there again.
            if _capacity.pool_of(new_decision) != _capacity.POOL_V:
                archived_copy = self._archived_identity_twin("decision", new_decision)
                if archived_copy is not None:
                    result_box["result"] = self._archived_duplicate_result("decision", archived_copy)
                    return decisions
            # The decision this write is about to supersede is never moved out
            # by the same write (explicit ``supersedes`` or auto-detected).
            target = str(new_decision.get("supersedes") or auto_supersedes_target or "")
            decision_ctx.supersede_target = target
            if target and _review_boundary.mcp_origin():
                predecessor = self._supersede_target_row(new_decision, target, decisions)
                if predecessor is not None:
                    # The enclosing write lock makes these persisted labels the
                    # authoritative check, before any derived-field backfill.
                    raw_predecessor = next((row for row in _read_json(path) if row.get("id") == target), predecessor)
                    if not _recall_policy.is_trusted(raw_predecessor):
                        self._hold_for_owner(new_decision, "untrusted_supersede_target")
                    elif new_decision.get("supersedes"):
                        # The AI chose the target and nothing checks that the two
                        # are related: the Owner sees both before one replaces the
                        # other, in every approval mode.
                        self._hold_for_owner(new_decision, "explicit_supersede")
            # A decision that would replace a reviewed one by inference (same
            # question, other choice) is a proposal for every caller and in
            # every approval mode: no edge without the Owner's review.
            if (
                auto_supersedes_target
                and not new_decision.get("supersedes")
                and _capacity.pool_of(new_decision) == _capacity.POOL_V
            ):
                inferred = self._supersede_target_row(new_decision, target, decisions)
                if inferred is not None and _capacity.pool_of(inferred) == _capacity.POOL_V:
                    self._hold_for_owner(new_decision, "inferred_supersede")
            # Same question as an existing decision, judged to apply to another
            # situation: a proposal to keep both, never saved straight away
            # (this also covers a pinned decision with the same question).
            if new_decision.get(_applies_when.KEPT_ALONGSIDE) and _capacity.pool_of(new_decision) == _capacity.POOL_V:
                self._hold_for_owner(new_decision, "scope_differs")
            # Replacing an Owner-pinned decision is always the Owner's call.
            if target and _capacity.pool_of(new_decision) == _capacity.POOL_V:
                pinned_target = self._supersede_target_row(new_decision, target, decisions)
                if pinned_target is not None and _pinning.is_pinned(pinned_target):
                    self._hold_for_owner(new_decision, "pinned_target")
            # An unreviewed decision must not hide a reviewed one: it records
            # the supersede, and the edge is written when it is promoted.
            if target and _capacity.pool_of(new_decision) != _capacity.POOL_V:
                if self._supersede_target_row(new_decision, target, decisions) is not None:
                    new_decision["pending_supersedes"] = target
            decisions.append(new_decision)
            result_box["result"] = new_decision
            supersedes_box["target"] = auto_supersedes_target
            return decisions

        from .storage import hold_directory_lock

        with hold_directory_lock(self._knowledge_dir, timeout=30):
            outcome = self._update_entries(path, "decision", _mutate_decisions, capacity_ctx=decision_ctx)
            result = result_box["result"]
            if result.get("status") in ("duplicate", "rejected_before", "duplicate_retired",
                                        "replay_experience_import_refused"):
                return result
            _gate_note = result_box.get("gate_note", _gate_note)
            if result_box.get("kept_alongside"):
                _gate_note = (f"{_gate_note}; same question as {result_box['kept_alongside']}, "
                              "applies to another situation: held for review to keep both")
            title = new_decision.get("question", "") or new_decision.get("title", "")
            if _audit_metadata_only:
                self._audit.log(
                    "write", "knowledge/decisions",
                    detail=f"[{_gate_note}] [metadata-only]",
                    source_tool=new_decision.get("source_tool", ""),
                )
            else:
                self._audit.log(
                    "write", "knowledge/decisions",
                    detail=f"[{_gate_note}] {title[:100]}",
                    source_tool=new_decision.get("source_tool", ""),
                )

            # Auto-supersedes: build a directed edge in the decision thread.
            # Priority: (1) explicit ``supersedes`` field in the input,
            #           (2) auto-detected same-question conflict (different choice).
            # The shared lock remains held through edge publication and retirement.
            # Unreviewed decisions (queued, or placed in the archive) only carry
            # ``pending_supersedes``; the edge is written when they are promoted.
            supersedes_id = new_decision.get("supersedes") or supersedes_box.get("target")
            if supersedes_id and _capacity.pool_of(new_decision) == _capacity.POOL_V:
                try:
                    target_decision = self._supersede_target_row(new_decision, str(supersedes_id))
                    if target_decision is not None:
                        # v4.19.1: decision-thread edges are INTERNAL version
                        # lineage — write via RelationStore directly (the
                        # caller-facing add_relation now refuses supersedes).
                        from .governance_store import RelationStore as _RS

                        if self._commit_version_edge(str(new_decision["id"]), str(supersedes_id)):
                            self._audit.log(
                                "write",
                                "knowledge/relations",
                                detail=f"{new_decision['id']} supersedes {supersedes_id} (decision thread)",
                            )
                            self._unpin_superseded(str(supersedes_id), str(new_decision["id"]))
                except Exception:
                    pass  # edge is advisory; the decision itself is the hard write

            return self._with_capacity_result(new_decision, outcome)

    def get_decisions(
        self,
        limit: int | None = 30,
        source_tool: str | None = None,
        project: str | None = None,
        project_folder: str | None = None,
        domain: str | None = None,
        tier: str | None = None,
        _update_access: bool = True,
        _migrate_fields: bool = True,
    ) -> list[dict]:
        path = self._knowledge_dir / "decisions.json"
        decisions = self._read_entries(path, "decision", migrate=_migrate_fields)
        result = []
        supersede_index = self._recall_supersede_index()
        for decision in decisions:
            if supersede_index.successor(decision.get("id")):
                continue
            if decision.get("status") != "active":
                continue
            if tier is not None and (decision.get("tier") or decision.get("memory_state")) != tier:
                continue
            if source_tool and decision.get("source_tool") != source_tool:
                continue
            if not project and not self._entry_visible_for_project(decision, project_folder):
                continue
            if project and project_folder and not self._entry_visible_for_project(decision, project_folder):
                continue
            if project:
                decision_project = decision.get("project") or decision.get("source_project")
                if decision_project != project:
                    continue
            if domain:
                decision_domains = {d.strip() for d in (decision.get("domain") or "").split(",") if d.strip()}
                if domain not in decision_domains:
                    continue
            result.append(decision)
        result = result[-limit:] if limit is not None else result
        if _update_access and result and not self._read_only:
            now = _now_iso()
            selected_ids = {decision.get("id") for decision in result if decision.get("id")}
            # a read counts an access only; last_reviewed is the Owner's review
            for decision in result:
                decision["access_count"] = decision.get("access_count", 0) + 1

            def _bump_access(entries: list[dict]) -> list[dict]:
                for entry in entries:
                    if entry.get("id") in selected_ids:
                        entry["access_count"] = entry.get("access_count", 0) + 1
                return entries

            self._update_entries(path, "decision", _bump_access, blocking=False)
        self._audit.log("read", "knowledge/decisions", detail=f"returned {len(result)} items")
        if _update_access:
            # Model-facing read: never surface raw ciphertext as content.
            result = self._display_sanitize(result, "decision")
        return result

    def update_decision(
        self, decision_id: str, updates: dict, expected_version: int | None = None
    ) -> dict:
        """Update fields on a decision entry.

        v3.31 P0-1: ``tier`` is updatable; same validation + audit semantics
        as :meth:`update_lesson`.

        v4.19 revision contract (state machine addendum v2.2): mirrors
        :meth:`update_lesson` — content changes snapshot + bump the
        lazily-materialized ``version``; metadata-only changes do neither;
        stale ``expected_version`` fails closed with zero writes; a no-op
        updates dict touches nothing.
        """
        path = self._knowledge_dir / "decisions.json"
        updates = self._repair_incoming_text(dict(updates))
        smuggled = sorted(self._LINEAGE_FIELDS.intersection(updates))
        if smuggled:
            return {
                "error": "lineage_fields_rejected",
                "item_id": decision_id,
                "fields": smuggled,
                "message": "version-lineage fields are generated internally by the revision primitive; resend the update without them",
            }
        immutable = _write_provenance.update_refusal(decision_id, updates)
        if immutable:
            return immutable
        invalid_status = self._invalid_status_error(decision_id, updates)
        if invalid_status:
            return invalid_status
        applies_refusal = _applies_when.prepare_update(updates, item_id=decision_id)
        if applies_refusal is not None:
            return applies_refusal
        allowed_fields = {
            "title",
            "question",
            "choice",
            "reasoning",
            "alternatives",
            "status",
            "project",
            "tier",
            _applies_when.FIELD,
        }
        content_fields = {"title", "question", "choice", "reasoning", "alternatives", _applies_when.FIELD}
        valid_tiers = {"staging", "verified", "archived"}
        result_box: dict[str, Any] = {}

        def _mutate_decisions(decisions: list[dict]) -> list[dict]:
            existing_ids = {str(item.get("id")) for item in decisions if item.get("id")}
            for decision in decisions:
                if decision.get("id") != decision_id:
                    continue
                if self._is_snapshot_record(decision):
                    result_box["result"] = {
                        "error": "snapshot_immutable",
                        "item_id": decision_id,
                    }
                    return decisions
                if _pinning.mcp_refuses(decision):
                    result_box["result"] = _pinning.refusal(decision_id, "decision", decision)
                    return decisions
                decided = _review_boundary.update_refusal(decision, updates, decision_id)
                if decided is not None:
                    result_box["result"] = decided
                    return decisions
                current_version = int(decision.get("version") or 1)
                if expected_version is not None and expected_version != current_version:
                    result_box["result"] = {
                        "error": "version_conflict",
                        "item_id": decision_id,
                        "expected_version": expected_version,
                        "actual_version": current_version,
                        "current_version": current_version,
                    }
                    return decisions
                before = dict(decision)
                content_changed = False
                any_changed = False
                old_tier = decision.get("tier")
                tier_changed = False
                new_tier = None
                now = _now_iso()
                for key, value in updates.items():
                    if key not in allowed_fields:
                        continue
                    if key == "tier":
                        if value not in valid_tiers:
                            result_box["result"] = {
                                "error": (
                                    f"Invalid tier {value!r}; "
                                    f"must be one of {sorted(valid_tiers)}"
                                )
                            }
                            return decisions
                        if value != old_tier:
                            tier_changed = True
                            new_tier = value
                    if key == _applies_when.FIELD and not value:
                        # an empty value clears the condition; no empty key is kept
                        if decision.get(key):
                            any_changed = content_changed = True
                        decision.pop(key, None)
                        continue
                    if value != decision.get(key):
                        any_changed = True
                        if key in content_fields:
                            content_changed = True
                        decision[key] = value
                if not any_changed:
                    result_box["result"] = dict(decision)
                    result_box["result"]["revision_outcome"] = "noop"
                    result_box["noop"] = True
                    return decisions
                decision["last_updated"] = now
                if tier_changed and new_tier != "staging":
                    _dedup_review.clear_review_fields(decision)
                if content_changed:
                    snapshot_id = self._next_snapshot_id(
                        "decision", decision_id, current_version, existing_ids
                    )
                    snapshot = dict(before)
                    snapshot["id"] = snapshot_id
                    snapshot["status"] = "superseded"
                    snapshot["tier"] = "archived"
                    snapshot["snapshot_of"] = decision_id
                    snapshot["superseded_by"] = decision_id
                    snapshot["superseded_at"] = now
                    snapshot["last_updated"] = now
                    snapshot["snapshot_version"] = current_version
                    snapshot = self._ensure_fields(snapshot, "decision")
                    decisions.append(snapshot)
                    result_box["snapshot_id"] = snapshot_id
                    decision["version"] = current_version + 1
                decision = self._ensure_fields(decision, "decision")
                result_box["result"] = decision
                result_box["tier_changed"] = tier_changed
                result_box["old_tier"] = old_tier
                result_box["new_tier"] = new_tier
                return decisions
            result_box["result"] = {"error": f"Decision not found: {decision_id}"}
            result_box["not_found"] = True
            return decisions

        outcome_box: dict[str, CapacityOutcome] = {}
        refusal = self._capacity_refusal(
            lambda: outcome_box.setdefault("outcome", self._update_entries(
                path, "decision", _mutate_decisions,
                capacity_ctx=_capacity.CapacityContext(
                    on_queue_full="refuse", keep_ids=frozenset({decision_id})
                ),
            )),
            decision_id,
        )
        if refusal is not None:
            return refusal
        if result_box.get("not_found"):
            return self._archived_update_error(decision_id) or result_box["result"]
        result = result_box["result"]
        if result_box.get("tier_changed"):
            self._audit.log(
                "write",
                "knowledge/tier_change",
                detail=f"decision {decision_id}: {result_box.get('old_tier')} -> {result_box.get('new_tier')}",
            )
        snapshot_id = result_box.get("snapshot_id")
        if snapshot_id:
            self._commit_version_edge(decision_id, snapshot_id)
            self._audit.log(
                "write",
                "knowledge/version_snapshot",
                detail=f"decision {decision_id} supersedes {snapshot_id}",
            )
        return self._with_capacity_result(result, outcome_box.get("outcome") or CapacityOutcome())

    def archive_decision(
        self, decision_id: str, *, _owner_reject: str = "", expected_version: int | None = None
    ) -> dict:
        """Mark a decision as outdated without deleting it."""
        return self._archive_with_reject(
            "decision", decision_id, _owner_reject,
            lambda: self.update_decision(decision_id, {"status": "outdated"}, expected_version=expected_version),
            expected_version=expected_version)

    def update_domain(self, domain: str, updates: dict) -> None:
        """Update skill/experience data for a domain (e.g. "python", "frontend")."""
        path = self._knowledge_dir / "domains.json"

        def _mutate(domains):
            if not isinstance(domains, dict):
                domains = {}
            if domain not in domains:
                domains[domain] = {"first_seen": _now_iso(), "project_count": 0}
            domains[domain].update(updates)
            domains[domain]["updated_at"] = _now_iso()
            return domains

        _update_json(path, _mutate, default={})

    def get_domains(self) -> dict:
        path = self._knowledge_dir / "domains.json"
        stored = _read_json(path)
        if not isinstance(stored, dict):
            stored = {}

        active_counts: dict[str, int] = {}
        # Read-aggregation only — never trigger a field-migration write (a read
        # path must not persist; keeps build_user_portrait truly all-reads).
        for lesson in self.get_lessons(limit=None, _update_access=False, _migrate_fields=False):
            raw = lesson.get("domain") or ""
            for _d in raw.split(","):
                _d = _d.strip()
                if _d:
                    active_counts[_d] = active_counts.get(_d, 0) + 1

        result: dict[str, dict] = {}
        for domain, count in active_counts.items():
            entry = stored.get(domain, {})
            if not isinstance(entry, dict):
                entry = {}
            merged = dict(entry)
            merged["project_count"] = count
            result[domain] = merged
        return result

    def increment_domain_usage(self, domain: str) -> None:
        """Increment project count for a domain."""
        path = self._knowledge_dir / "domains.json"

        def _mutate(domains):
            if not isinstance(domains, dict):
                domains = {}
            entry = domains.get(domain, {"first_seen": _now_iso(), "project_count": 0})
            entry["project_count"] = entry.get("project_count", 0) + 1
            entry["last_used"] = _now_iso()
            domains[domain] = entry
            return domains

        _update_json(path, _mutate, default={})

    # =====================================================================
    # Projects — per-project knowledge
    # =====================================================================

    def save_project_snapshot(
        self,
        project_folder: str,
        data: dict,
        *,
        source_tool: str = "",
        source_session: str = "",
    ) -> None:
        """Save project metadata and advance its canonical checkpoint.

        Recognized top-level fields remain merge-compatible. When ``current_state``
        is supplied, it is replaced as one structured value and the previous
        state moves to bounded history; omitted state fields therefore cannot
        survive through a shallow merge.
        """
        pid = _project_id(project_folder)
        path = self._projects_dir / f"{pid}.json"
        from .project_snapshots import read_raw, require_writable
        require_writable(data)
        require_writable(read_raw(path))
        legacy_default: dict = {}
        if not path.exists():
            for alias in _project_id_aliases(project_folder):
                if alias == pid:
                    continue
                candidate = read_raw(self._projects_dir / f"{alias}.json")
                if candidate:
                    require_writable(candidate)
                    legacy_default = candidate
                    break
        data = self._repair_incoming_text(dict(data))
        has_current_state = "current_state" in data
        incoming_current_state = data.get("current_state")
        if has_current_state and not isinstance(incoming_current_state, dict):
            raise ValueError("current_state must be an object")

        def _mutate(existing):
            require_writable(existing)
            now = _now_iso()
            old_checkpoint = existing.get("checkpoint")
            if not isinstance(old_checkpoint, dict):
                old_checkpoint = {}
            try:
                old_revision = max(0, int(old_checkpoint.get("revision") or 0))
            except (TypeError, ValueError):
                old_revision = 0

            if has_current_state:
                previous_state = existing.get("current_state")
                if isinstance(previous_state, dict) and previous_state != incoming_current_state:
                    history = existing.get("checkpoint_history")
                    if not isinstance(history, list):
                        history = []
                    history.append({
                        "revision": old_revision,
                        "generated_at": str(old_checkpoint.get("generated_at") or ""),
                        "source_scope": deepcopy(old_checkpoint.get("source_scope") or {}),
                        "source_session": deepcopy(old_checkpoint.get("source_session") or {}),
                        "current_state": deepcopy(previous_state),
                    })
                    existing["checkpoint_history"] = history[-5:]

            existing.update(data)
            if has_current_state:
                existing["current_state"] = deepcopy(incoming_current_state)

            existing["schema"] = "project_snapshot.v2"
            if has_current_state:
                session_meta: dict[str, str] = {}
                if source_tool:
                    session_meta["tool"] = str(source_tool)[:80]
                if source_session:
                    session_meta["session_ref"] = str(source_session)[:120]
                existing["checkpoint"] = {
                    "revision": old_revision + 1,
                    "generated_at": now,
                    "source_scope": {
                        "mode": "project_exact",
                        "project_id": pid,
                    },
                    "source_session": session_meta,
                }
            elif old_checkpoint:
                existing["checkpoint"] = old_checkpoint
            existing["project_folder"] = project_folder
            existing["updated_at"] = now
            if "created_at" not in existing:
                existing["created_at"] = now
            return existing

        from .storage import DataCorruptionError
        from .project_snapshots import SnapshotMigrationRequired
        try:
            _update_json(path, _mutate, default=legacy_default)
        except DataCorruptionError as exc:
            raise SnapshotMigrationRequired("snapshot became corrupt before the write lock") from exc

    def get_project_snapshot(self, project_folder: str) -> dict:
        from .project_snapshots import read_snapshot
        for pid in _project_id_aliases(project_folder):
            data = read_snapshot(self._projects_dir / f"{pid}.json")
            if data:
                return data
        return {}

    def migrate_project_snapshot(self, project_folder: str, *, apply: bool = False, prefer: str = "") -> dict:
        """Preview or apply an explicit local snapshot migration with a backup."""
        from .project_snapshots import migrate
        paths = [self._projects_dir / f"{pid}.json" for pid in _project_id_aliases(project_folder)]
        path = next((p for p in paths if p.is_file()), paths[0])
        return migrate(self.root, path, apply=apply, prefer=prefer)

    def list_projects(self) -> list[dict]:
        """List all known projects with basic info."""
        result = []
        for f in sorted(self._projects_dir.glob("*.json")):
            from .project_snapshots import read_snapshot
            data = read_snapshot(f)
            if data:
                result.append({
                    "id": f.stem,
                    "folder": data.get("project_folder", ""),
                    "title": data.get("title", ""),
                    "updated_at": data.get("updated_at", ""),
                    "session_count": data.get("session_count", 0),
                    **({"migration": data["migration"]} if "migration" in data else {}),
                })
        return result


# ---------------------------------------------------------------------------
# Read-only handles (4.21.1, plan amendment A6)
#
# Engram(read_only=True) promises that the store is never written. Every public
# method is classified below; a write verb called on a read-only handle returns
# {"error": "read_only"} and writes nothing. The write entry points
# (_update_entries, the playbook file writers) raise ReadOnlyStoreError as a
# backstop for anything that reaches them unguarded. A public method that is in
# neither list fails tests/test_read_only_handle.py.
# ---------------------------------------------------------------------------

STORE_WRITE_METHODS = frozenset({
    "propose_identity", "review_identity_proposal",
    "accept_onboard_candidate", "accept_onboard_candidates", "add_decision", "add_lesson",
    "add_playbook", "add_relation", "append_daily_log", "apply_legacy_playbook_scope_suggestions",
    "apply_review", "apply_session_digest_backfill", "approve_playbook", "archive_decision",
    "archive_knowledge", "archive_lesson", "archive_playbook", "bulk_add_decisions",
    "bulk_add_knowledge", "bulk_add_lessons", "commit_candidates", "confirm_knowledge",
    "create_onboard_candidate", "create_onboard_candidates", "delete_playbook", "evaluate_tiers",
    "export_all", "export_all_with_summary",
    "export_identity_card", "export_knowledge_report", "export_review_page",
    "extract_playbook_from_session", "extract_session_insights", "import_all",
    "increment_domain_usage", "ingest_notes", "install_builtin_playbook", "link_knowledge",
    "mark_validated_knowledge", "merge_knowledge", "merge_playbooks", "onboard_repo",
    "prepare_playbook_execution", "promote_knowledge", "propose_playbook_update", "purge_search_index",
    "rebuild_index",
    "reconcile_ai_configs", "reconcile_memories", "refresh_quick_context", "register_tool",
    "reject_playbook", "remove_relation", "remove_tool", "resolve_playbook_scope_review",
    "restore_lifecycle_archive", "restore_playbook", "revalidate_anchors", "revoke_caller",
    "rollback_playbook_scope_migration", "save_agent_context", "save_execution_plan",
    "save_project_snapshot", "save_user_portrait", "set_caller_trust",
    "soft_archive_knowledge_tier", "unlink_decision_lineage", "unlink_knowledge", "update_decision",
    "update_domain",
    "update_execution_step", "update_knowledge", "update_lesson", "update_playbook",
    "update_preferences", "update_profile", "update_quality_standards", "update_tool",
    "update_trust_boundaries", "update_work_style", "recover_identity_proposals", "migrate_project_snapshot",
})

READ_ONLY_SAFE_METHODS = frozenset({
    "get_identity_proposals",
    "available_builtin_playbooks", "build_agent_context_pack", "build_project_resume_pack",
    "build_user_portrait", "build_user_portrait_rich", "builtin_playbook_template",
    "capacity_status", "classify_legacy_playbooks", "classify_rarity", "collect_memory_candidates",
    "compare_user_portraits", "detect_active_decision_conflicts",
    "extract_candidates", "find_similar_knowledge", "find_tool", "generate_context",
    "generate_context_report",
    "generate_review_page", "get_daily_log", "get_decision_history", "get_decision_thread",
    "get_decisions", "get_domains", "get_execution_status", "get_health_report",
    "get_knowledge_digest", "get_knowledge_history", "get_knowledge_inheritance",
    "get_knowledge_overview", "get_latest_portrait", "get_lessons", "get_overflow_archived",
    "get_permission_profile", "get_playbook", "get_playbook_scope_review_queue", "get_playbooks",
    "get_preferences", "get_previous_portrait", "get_profile", "get_project_snapshot",
    "get_quality_standards", "get_recent_context", "get_recent_playbooks", "get_related_knowledge",
    "get_relevant_lessons", "get_resume_brief", "get_safe_profile", "get_session_digest",
    "get_staging_summary", "get_stale_knowledge", "get_stats", "get_trust_boundaries",
    "get_unclean_exit_marker", "get_work_style", "is_pending_playbook", "list_agent_sessions",
    "list_playbooks_for_management", "list_projects", "list_tools", "list_user_portraits",
    "mcp_entry_version", "mcp_existing_write_guard", "mcp_supersede_guard",
    "pending_playbook_count", "preview_decision_lineage_unlink", "preview_session_digest_backfill",
    "render_portrait_growth",
    "render_user_portrait", "render_user_portrait_html", "review_knowledge", "search_knowledge",
    "suggest_merges", "tombstoned_but_pending", "unfinished_playbook_replacement",
})


def _read_only_guard(method):
    import functools

    @functools.wraps(method)
    def guarded(self, *args, **kwargs):
        if getattr(self, "_read_only", False):
            return {
                "error": "read_only",
                "method": method.__name__,
                "message": "This Engram handle is read-only; nothing was written.",
            }
        from .isolated_store import root_mode, refuse_replay_import

        root_mode(self.root, self._store_mode)
        refused = refuse_replay_import(self, (args, kwargs))
        if refused is not None:
            return refused
        return method(self, *args, **kwargs)

    guarded.__engram_write_verb__ = True
    return guarded


for _name in sorted(STORE_WRITE_METHODS):
    setattr(Engram, _name, _read_only_guard(getattr(Engram, _name)))


# Guarded reads of one Engram instance that are still running in this context:
# {id(instance): (instance, mode)}. A read nested inside another read of the same
# instance reuses the outer store mode instead of re-reading the store metadata
# (lessons, decisions and the overflow archives) for every nested call.
_ACTIVE_READ_MODES: ContextVar[dict[int, tuple[Engram, str]] | None] = ContextVar(
    "engram_active_read_modes", default=None)


def _enter_guarded_read(eng):
    """Return ``(store mode, reset token)`` for one guarded read of ``eng``.

    The outermost read of an instance in this thread/context validates the store
    mode as before. Reads nested inside it get that same mode and no token.
    """
    active = _ACTIVE_READ_MODES.get()
    key = id(eng)
    if active is not None and key in active:
        return active[key][1], None
    mode = eng._read_store_mode()
    scoped = dict(active) if active else {}
    scoped[key] = (eng, mode)  # the reference keeps id(eng) unique while scoped
    return mode, _ACTIVE_READ_MODES.set(scoped)


def one_guarded_read(eng):
    """A context in which the guarded reads of ``eng`` count as nested in one read.

    For a caller outside any public read (a hook) that makes many guarded
    reads in a row: the store mode is checked once on entry instead of once
    per read. Inside a running read it adds nothing.
    """
    from contextlib import contextmanager

    @contextmanager
    def scope():
        _mode, token = _enter_guarded_read(eng)
        try:
            yield
        finally:
            if token is not None:
                _ACTIVE_READ_MODES.reset(token)

    return scope()


def _non_quarantining_read_guard(method):
    import functools

    @functools.wraps(method)
    def guarded(self, *args, **kwargs):
        from .isolated_store import (REPLAY_EXPERIENCE, mark_replay_export,
                                     carries_replay_marker)

        mode, token = _enter_guarded_read(self)
        try:
            if getattr(self, '_read_only', False):
                with non_quarantining_reads():
                    result = method(self, *args, **kwargs)
            else:
                result = method(self, *args, **kwargs)
            export_reads = {
                "get_project_snapshot", "get_knowledge_history", "build_project_resume_pack",
                "build_agent_context_pack", "get_resume_brief", "build_user_portrait",
                "build_user_portrait_rich", "get_latest_portrait", "get_previous_portrait",
                "list_user_portraits", "compare_user_portraits", "render_user_portrait",
                "render_user_portrait_html", "render_portrait_growth", "generate_context",
                "generate_context_report",
                "get_recent_context", "get_session_digest", "get_daily_log",
            }
            if method.__name__ in export_reads and (mode == REPLAY_EXPERIENCE
                                                   or carries_replay_marker((args, kwargs))):
                if method.__name__ == "generate_context_report":
                    text, omitted = result
                    return mark_replay_export(text), omitted
                result = mark_replay_export(result)
                if method.__name__ == "get_resume_brief":
                    markdown = result["markdown"]
                    result["byte_size"] = len(markdown.encode("utf-8"))
                    result["estimated_tokens"] = max(1, len(markdown) // 4)
                    result["budget"]["over_budget"] = (
                        result["estimated_tokens"] > max(100, int(result["budget"]["requested_tokens"])))
                return result
            return result
        finally:
            if token is not None:
                _ACTIVE_READ_MODES.reset(token)

    return guarded


for _name in sorted(READ_ONLY_SAFE_METHODS):
    import inspect

    if not isinstance(inspect.getattr_static(Engram, _name), (staticmethod, classmethod)):
        setattr(Engram, _name, _non_quarantining_read_guard(getattr(Engram, _name)))
del _name
