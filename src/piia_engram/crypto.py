"""Engram field-level encryption engine.

Uses AES-GCM 256 symmetric encryption.
Key is derived from user passphrase (ENGRAM_SECRET) via PBKDF2-SHA256 + random salt.

Three encryption versions are supported on disk:

- ``enc:v1:`` — legacy 100,000 PBKDF2 iterations (still decrypted, never re-emitted).
- ``enc:v2:`` — current 600,000 PBKDF2 iterations (matches OWASP 2023+ guidance).
  Used for identity/profile fields (infrequent encrypt/decrypt).
- ``enc:v2c:`` — corpus encryption. Pre-derived key (PBKDF2-SHA256 600K, fixed
  per-engram salt) + per-field random nonce. Fast enough for bulk re-encryption
  of 200+ knowledge entries on every write. Used for lessons/decisions/playbooks.

New profile writes use ``enc:v2:``.  New corpus writes use ``enc:v2c:``.

Requires the `cryptography` package (optional dependency):
    pip install piia-engram[secure]
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os

logger = logging.getLogger(__name__)


class DecryptionError(Exception):
    """Raised when ``EncryptionEngine.decrypt(..., strict=True)`` cannot recover
    the plaintext — typically wrong key, corrupted payload, or truncated data.

    The default ``decrypt(value)`` call still returns the original ciphertext
    on failure (with a logger warning) for backward compatibility, but callers
    that need explicit error handling should pass ``strict=True``.
    """


# Encryption prefix markers — version-aware on disk for forward upgrades
ENC_PREFIX_V1 = "enc:v1:"
ENC_PREFIX_V2 = "enc:v2:"
ENC_PREFIX_V2C = "enc:v2c:"  # corpus encryption (pre-derived key)
ENC_PREFIX = ENC_PREFIX_V2  # default for new profile writes
ENC_PREFIXES = (ENC_PREFIX_V2C, ENC_PREFIX_V2, ENC_PREFIX_V1)

# PBKDF2 iteration counts per version
PBKDF2_ITERATIONS_V1 = 100_000   # legacy, decrypt-only
PBKDF2_ITERATIONS_V2 = 600_000   # OWASP 2023+ recommended floor

# Shown to the model/agent in place of a content field whose decryption failed
# (wrong/missing ENGRAM_SECRET or corrupted payload). NEVER persist this value:
# it is one-way and would overwrite the recoverable ciphertext on disk. It is
# only ever substituted into a display copy, after the write-back has used the
# raw (still-encrypted) value. See ``sanitize_failed_decryption``.
DECRYPT_FAILED_PLACEHOLDER = (
    "[内容已加密，本次无法解密——请检查 ENGRAM_SECRET 是否正确 / "
    "encrypted content unavailable: decryption failed, check ENGRAM_SECRET]"
)

# Try importing cryptography (optional dependency)
try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False


def _derive_key(secret: str, salt: bytes, iterations: int = PBKDF2_ITERATIONS_V2) -> bytes:
    """Derive a 256-bit AES key from passphrase (PBKDF2-SHA256)."""
    return hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, iterations)


def _starts_with_enc_prefix(value: str) -> bool:
    return any(value.startswith(p) for p in ENC_PREFIXES)


class EncryptionEngine:
    """Field-level encrypt/decrypt engine."""

    def __init__(self, secret: str | None = None):
        """Initialize. If secret is None, encryption is disabled (passthrough)."""
        self._secret = secret or ""
        self.enabled = bool(secret) and HAS_CRYPTO
        # Corpus key cache (derived once, reused for all entry encrypt/decrypt)
        self._corpus_cache_salt: bytes = b""
        self._corpus_cache_key: bytes = b""
        if secret and not HAS_CRYPTO:
            raise RuntimeError(
                "ENGRAM_SECRET is set but 'cryptography' package is not installed. "
                "Data would be stored in plaintext despite user expectation of encryption. "
                "Install it: pip install piia-engram[secure]"
            )

    def encrypt(self, value: str) -> str:
        """Encrypt a string value. Already-encrypted values are returned as-is.

        New writes always use ENC_PREFIX_V2 (600k PBKDF2 iterations).
        """
        if not self.enabled or not value or _starts_with_enc_prefix(value):
            return value
        salt = os.urandom(16)
        nonce = os.urandom(12)
        key = _derive_key(self._secret, salt, PBKDF2_ITERATIONS_V2)
        aesgcm = AESGCM(key)
        ciphertext = aesgcm.encrypt(nonce, value.encode("utf-8"), None)
        # Format: enc:v2:<base64(salt + nonce + ciphertext)>
        payload = base64.urlsafe_b64encode(salt + nonce + ciphertext).decode("ascii")
        return f"{ENC_PREFIX_V2}{payload}"

    def decrypt(self, value: str, *, strict: bool = False) -> str:
        """Decrypt a string value. Non-encrypted values are returned as-is.

        Supports both ``enc:v1:`` (100k PBKDF2) and ``enc:v2:`` (600k PBKDF2) on input.

        Args:
            value: The string to decrypt. Non-string or non-prefixed values pass through.
            strict: When ``True``, raise :class:`DecryptionError` if a prefixed
                value cannot be decrypted (wrong key, truncated, corrupted).
                When ``False`` (default — backward compatible), log a warning
                and return the original ciphertext so callers don't crash.

        ⚠ The default behavior can mask wrong-key bugs: if the caller doesn't
        check whether the return value still has an ``enc:`` prefix, they may
        treat ciphertext as plaintext. New code should prefer ``strict=True``
        and catch :class:`DecryptionError` explicitly.
        """
        if not self.enabled or not isinstance(value, str):
            return value
        if value.startswith(ENC_PREFIX_V2):
            prefix, iterations = ENC_PREFIX_V2, PBKDF2_ITERATIONS_V2
        elif value.startswith(ENC_PREFIX_V1):
            prefix, iterations = ENC_PREFIX_V1, PBKDF2_ITERATIONS_V1
        else:
            return value
        try:
            payload = base64.urlsafe_b64decode(value[len(prefix):])
            salt = payload[:16]
            nonce = payload[16:28]
            ciphertext = payload[28:]
            key = _derive_key(self._secret, salt, iterations)
            aesgcm = AESGCM(key)
            plaintext = aesgcm.decrypt(nonce, ciphertext, None)
            return plaintext.decode("utf-8")
        except Exception as exc:
            if strict:
                # Don't include exc as __cause__ to avoid leaking timing/oracle
                # information about which stage failed (b64, key derivation, AEAD tag).
                raise DecryptionError(
                    f"decryption failed for {prefix} payload (wrong key or corrupted data)"
                ) from None
            # Backward-compatible fallback: log + return original ciphertext.
            # Callers that don't validate the prefix after this call may treat
            # ciphertext as plaintext — prefer strict=True in new code.
            logger.warning("decryption failed: %s", exc)
            return value

    def encrypt_fields(self, data: dict, fields: set[str]) -> dict:
        """Encrypt specified fields in a dictionary."""
        if not self.enabled or not fields:
            return data
        result = dict(data)
        for field in fields:
            if field in result and isinstance(result[field], str):
                result[field] = self.encrypt(result[field])
        return result

    def decrypt_fields(self, data: dict, fields: set[str], *, strict: bool = False) -> dict:
        """Decrypt specified fields in a dictionary.

        Args:
            data: The dictionary holding the encrypted values.
            fields: Set of field names to attempt decryption on.
            strict: Passed through to :meth:`decrypt`. When ``True``, the first
                failing field raises :class:`DecryptionError` and processing stops
                (no partial mutation — the input is copied first).
        """
        if not self.enabled or not fields:
            return data
        result = dict(data)
        for field in fields:
            if field in result and isinstance(result[field], str):
                result[field] = self.decrypt(result[field], strict=strict)
        return result

    # ------------------------------------------------------------------
    # Corpus encryption — fast bulk encrypt/decrypt for knowledge entries
    # ------------------------------------------------------------------

    def derive_corpus_key(self, salt: bytes) -> bytes:
        """Derive and cache the corpus encryption key from ENGRAM_SECRET + salt.

        The key is derived ONCE (PBKDF2-SHA256, 600K iterations) and cached
        for the lifetime of this engine instance. Subsequent calls with the
        same salt return the cached key instantly; a different salt forces
        re-derivation (should not happen in normal use).

        Returns empty bytes when encryption is disabled.
        """
        if not self.enabled:
            return b""
        if self._corpus_cache_salt == salt and self._corpus_cache_key:
            return self._corpus_cache_key
        key = _derive_key(self._secret, salt, PBKDF2_ITERATIONS_V2)
        self._corpus_cache_salt = salt
        self._corpus_cache_key = key
        return key

    def corpus_encrypt(self, value: str, key: bytes) -> str:
        """Encrypt a string using the pre-derived corpus key.

        Fast: AES-GCM with random nonce, no per-field PBKDF2. Already-encrypted
        values are returned as-is (idempotent). Empty/falsy values pass through.
        """
        if not self.enabled or not key or not value:
            return value
        if _starts_with_enc_prefix(value):
            return value  # already encrypted
        nonce = os.urandom(12)
        aesgcm = AESGCM(key)
        ciphertext = aesgcm.encrypt(nonce, value.encode("utf-8"), None)
        payload = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
        return f"{ENC_PREFIX_V2C}{payload}"

    def corpus_decrypt(self, value: str, key: bytes, *, strict: bool = False) -> str:
        """Decrypt a corpus-encrypted string using the pre-derived key.

        Non-encrypted values pass through. ``enc:v2c:`` uses the corpus key
        directly; ``enc:v1:``/``enc:v2:`` fall back to the per-field PBKDF2
        path (in case a field was encrypted with the profile method).

        Args:
            strict: When True, raise DecryptionError on failure instead of
                returning ciphertext.
        """
        if not self.enabled or not isinstance(value, str):
            return value
        if not _starts_with_enc_prefix(value):
            return value  # plaintext — pass through
        if value.startswith(ENC_PREFIX_V2C):
            if not key:
                if strict:
                    raise DecryptionError("no corpus key available")
                return value
            try:
                payload = base64.urlsafe_b64decode(value[len(ENC_PREFIX_V2C):])
                nonce = payload[:12]
                ciphertext = payload[12:]
                aesgcm = AESGCM(key)
                return aesgcm.decrypt(nonce, ciphertext, None).decode("utf-8")
            except Exception:
                if strict:
                    raise DecryptionError(
                        "corpus decryption failed (wrong key or corrupted)"
                    ) from None
                logger.warning("corpus decryption failed for enc:v2c: payload")
                return value
        # Fall back to per-field PBKDF2 (enc:v1: or enc:v2:)
        return self.decrypt(value, strict=strict)

    def encrypt_entry(self, entry: dict, key: bytes, entry_type: str) -> dict:
        """Encrypt content fields of a knowledge entry for at-rest storage.

        String content fields (summary, detail, question, choice, reasoning,
        title, description, outcome) are encrypted directly. Compound fields
        (steps, pitfalls, preconditions) have their string sub-values encrypted
        recursively. Metadata (id, sensitivity, domain, timestamps, etc.)
        stays plaintext for search/filter.

        Idempotent: already-encrypted fields are returned as-is.
        """
        if not self.enabled or not key or not isinstance(entry, dict):
            return entry
        fields = CORPUS_CONTENT_FIELDS.get(entry_type, frozenset())
        compound = CORPUS_COMPOUND_FIELDS.get(entry_type, {})
        if not fields and not compound:
            return entry
        result = dict(entry)
        for field in fields:
            if field in result and isinstance(result[field], str):
                result[field] = self.corpus_encrypt(result[field], key)
        for field, sub_keys in compound.items():
            if field in result and isinstance(result[field], list):
                result[field] = self._encrypt_compound(result[field], key, sub_keys)
        return result

    def decrypt_entry(self, entry: dict, key: bytes, entry_type: str,
                      *, strict: bool = False) -> dict:
        """Decrypt content fields of a knowledge entry for in-memory use.

        Non-encrypted fields pass through, so mixed corpora (some entries
        encrypted, some plaintext) are handled transparently.
        """
        if not self.enabled or not key or not isinstance(entry, dict):
            return entry
        fields = CORPUS_CONTENT_FIELDS.get(entry_type, frozenset())
        compound = CORPUS_COMPOUND_FIELDS.get(entry_type, {})
        if not fields and not compound:
            return entry
        result = dict(entry)
        for field in fields:
            if field in result and isinstance(result[field], str):
                result[field] = self.corpus_decrypt(result[field], key, strict=strict)
        for field, sub_keys in compound.items():
            if field in result and isinstance(result[field], list):
                result[field] = self._decrypt_compound(result[field], key, sub_keys, strict=strict)
        return result

    def _encrypt_compound(self, items: list, key: bytes,
                          sub_keys: frozenset[str] | None) -> list:
        """Encrypt string values in a list of compound items.

        If *sub_keys* is ``None``, each item is a bare string to encrypt.
        Otherwise each item is a dict, and only the named *sub_keys* are
        encrypted (other keys pass through as metadata).
        """
        result = []
        for item in items:
            if sub_keys is None:
                # List of strings (pitfalls, preconditions)
                if isinstance(item, str):
                    result.append(self.corpus_encrypt(item, key))
                else:
                    result.append(item)
            elif isinstance(item, dict):
                d = dict(item)
                for k in sub_keys:
                    if k in d and isinstance(d[k], str):
                        d[k] = self.corpus_encrypt(d[k], key)
                result.append(d)
            elif isinstance(item, str):
                # Legacy string steps
                result.append(self.corpus_encrypt(item, key))
            else:
                result.append(item)
        return result

    def _decrypt_compound(self, items: list, key: bytes,
                          sub_keys: frozenset[str] | None,
                          *, strict: bool = False) -> list:
        """Decrypt string values in a list of compound items."""
        result = []
        for item in items:
            if sub_keys is None:
                if isinstance(item, str):
                    result.append(self.corpus_decrypt(item, key, strict=strict))
                else:
                    result.append(item)
            elif isinstance(item, dict):
                d = dict(item)
                for k in sub_keys:
                    if k in d and isinstance(d[k], str):
                        d[k] = self.corpus_decrypt(d[k], key, strict=strict)
                result.append(d)
            elif isinstance(item, str):
                result.append(self.corpus_decrypt(item, key, strict=strict))
            else:
                result.append(item)
        return result

    # ------------------------------------------------------------------
    # Display-safety: never surface raw ciphertext as if it were content
    # ------------------------------------------------------------------

    def sanitize_failed_decryption(self, entry: dict, entry_type: str) -> dict:
        """Return a display-safe copy of an already-decrypted entry.

        Any content field (or compound sub-field) that *still* carries an
        ``enc:`` prefix means decryption silently failed (wrong/missing key or
        corrupted payload) and the raw ciphertext leaked through. For display we
        replace it with :data:`DECRYPT_FAILED_PLACEHOLDER` so the model never
        treats ciphertext as plaintext.

        SAFETY: this is one-way and MUST only ever be applied to a copy that is
        returned to the caller for display — never to a value that will be
        written back to disk. The on-disk write paths keep using the raw
        decrypt output (ciphertext preserved on failure, idempotently
        re-encrypted), so the recoverable ciphertext is never destroyed.
        """
        if not isinstance(entry, dict):
            return entry
        fields = CORPUS_CONTENT_FIELDS.get(entry_type, frozenset())
        compound = CORPUS_COMPOUND_FIELDS.get(entry_type, {})
        if not fields and not compound:
            return entry
        result = dict(entry)
        for field in fields:
            value = result.get(field)
            if isinstance(value, str) and _starts_with_enc_prefix(value):
                result[field] = DECRYPT_FAILED_PLACEHOLDER
        for field, sub_keys in compound.items():
            if field in result and isinstance(result[field], list):
                result[field] = self._sanitize_compound(result[field], sub_keys)
        return result

    def _sanitize_compound(self, items: list,
                           sub_keys: frozenset[str] | None) -> list:
        """Display-sanitize a compound list, mirroring ``_decrypt_compound``."""
        result = []
        for item in items:
            if sub_keys is None:
                if isinstance(item, str) and _starts_with_enc_prefix(item):
                    result.append(DECRYPT_FAILED_PLACEHOLDER)
                else:
                    result.append(item)
            elif isinstance(item, dict):
                d = dict(item)
                for k in sub_keys:
                    v = d.get(k)
                    if isinstance(v, str) and _starts_with_enc_prefix(v):
                        d[k] = DECRYPT_FAILED_PLACEHOLDER
                result.append(d)
            elif isinstance(item, str) and _starts_with_enc_prefix(item):
                result.append(DECRYPT_FAILED_PLACEHOLDER)
            else:
                result.append(item)
        return result


# ---------------------------------------------------------------------------
# Corpus content field definitions (per entry type)
# ---------------------------------------------------------------------------
# String fields are encrypted directly via corpus_encrypt.
# Compound fields (lists) are encrypted recursively:
#   - frozenset value → encrypt only those sub-keys in each dict item
#   - None value → each list item is a bare string to encrypt

CORPUS_CONTENT_FIELDS: dict[str, frozenset[str]] = {
    "lesson": frozenset({"summary", "detail", "applies_when"}),
    "decision": frozenset({"question", "choice", "reasoning", "applies_when"}),
    "playbook": frozenset({"title", "description", "outcome"}),
}

CORPUS_COMPOUND_FIELDS: dict[str, dict[str, frozenset[str] | None]] = {
    "playbook": {
        "steps": frozenset({"action", "detail"}),   # encrypt action/detail in each step dict
        "pitfalls": None,       # each item is a bare string
        "preconditions": None,  # each item is a bare string
    },
}
