"""The PII vault: per-session tokens for real values, stored encrypted.

Encode path (``token_for``): the value is normalized, keyed-hashed for lookup,
and either matched to the session's existing token or given the next ordinal
in its category. The stored ciphertext is Fernet under a key derived from the
DATA_DIR master key for this purpose alone, so the vault shares the
credentials' root of trust without sharing their key.

Decode path (``reveal_map``): the session's token-to-value map, decrypted on
demand. Only ``shield.reveal_text`` calls it.

Keep a bounded working set. Readers and pending writes share the same
vault until the last in-flight operation finishes. Eviction never removes
the redaction and egress protections owned by a meeting.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import hashlib
import logging
import re
import threading
import uuid
import weakref
from collections import OrderedDict
from dataclasses import dataclass, field

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import PiiVaultEntry
from app.services.pii import known_values
from app.services.pii.recognizers import CATEGORIES, normalize_value
from app.services.secrets import derive_subkey

logger = logging.getLogger(__name__)

_VAULT_PURPOSE = b"backchannel.pii.vault.v1"
_LOOKUP_PURPOSE = b"backchannel.pii.lookup.v1"

_CATEGORY_ALTERNATION = "|".join(CATEGORIES)
# The bracketed form is what the shield writes; the bare form is what a model
# sometimes hands back after rewriting a sentence around the token.
TOKEN_PATTERN = re.compile(rf"\[({_CATEGORY_ALTERNATION})_(\d+)\]|\b({_CATEGORY_ALTERNATION})_(\d+)\b")


def make_token(category: str, ordinal: int) -> str:
    return f"[{category}_{ordinal}]"


def has_tokens(text: str | None) -> bool:
    return bool(text) and TOKEN_PATTERN.search(text) is not None


@dataclass
class _SessionVault:
    by_hmac: dict[str, str] = field(default_factory=dict)      # value_hmac -> token
    by_token: dict[str, str] = field(default_factory=dict)     # token -> ciphertext
    next_ordinal: dict[str, int] = field(default_factory=dict)  # category -> next free
    loaded: bool = False
    egress_ready: bool = False
    revealed: dict[str, str] = field(default_factory=dict)
    saved_variants: list[tuple[str, str]] = field(default_factory=list)


_CACHE_LIMIT = 32
_vaults: OrderedDict[uuid.UUID, _SessionVault] = OrderedDict()
_active = weakref.WeakValueDictionary()
# A flush can precede commit by the duration of an entire import. Keep
# pending ordinals visible even if other meetings fill the working set.
_writes = weakref.WeakKeyDictionary()
_lock = threading.Lock()
_fernet: Fernet | None = None
_lookup_key: bytes | None = None


def _get_fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(base64.urlsafe_b64encode(derive_subkey(_VAULT_PURPOSE)))
    return _fernet


def _get_lookup_key() -> bytes:
    global _lookup_key
    if _lookup_key is None:
        _lookup_key = derive_subkey(_LOOKUP_PURPOSE)
    return _lookup_key


def value_hmac(category: str, value: str) -> str:
    normalized = normalize_value(value, category)
    return hmac.new(_get_lookup_key(), f"{category}\x00{normalized}".encode("utf-8"), hashlib.sha256).hexdigest()


def encrypt(value: str) -> str:
    return _get_fernet().encrypt(value.encode("utf-8")).decode("ascii")


def known_plaintext_values() -> list[tuple[str, str]]:
    return known_values.values()


def _category_of(token: str) -> str:
    return token[1:token.index("_")] if token.startswith("[") and "_" in token else ""


def decrypt(ciphertext: str) -> str:
    try:
        value = _get_fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
        return value
    except (InvalidToken, ValueError):
        logger.warning("A PII vault entry could not be decrypted; master key changed?")
        return ""


def _vault(session_id: uuid.UUID) -> _SessionVault:
    with _lock:
        vault = _active.get(session_id)
        if vault is None:
            vault = _SessionVault()
            _active[session_id] = vault
        _vaults[session_id] = vault
        _vaults.move_to_end(session_id)
        if len(_vaults) > _CACHE_LIMIT:
            _vaults.popitem(last=False)
        return vault


async def _ensure_loaded(db: AsyncSession, session_id: uuid.UUID) -> _SessionVault:
    vault = _vault(session_id)
    if vault.loaded:
        return vault
    result = await db.execute(select(PiiVaultEntry).where(PiiVaultEntry.session_id == session_id))
    rows = list(result.scalars().all())
    _populate(session_id, vault, rows)
    return vault


def _populate(session_id, vault, rows):
    with _lock:
        if _active.get(session_id) is not vault:
            raise ValueError("PII Shield session changed. Nothing was sent.")
        if not vault.loaded:
            for row in rows:
                vault.by_hmac[row.value_hmac] = row.token
                vault.by_token[row.token] = row.value_encrypted
                variants_blob = getattr(row, "variants_encrypted", None)
                if isinstance(variants_blob, str) and variants_blob:
                    vault.saved_variants.append((row.category, variants_blob))
                vault.next_ordinal[row.category] = max(vault.next_ordinal.get(row.category, 1), row.ordinal + 1)
            vault.egress_ready = not rows
            vault.loaded = True


async def preload(db, session_ids):
    """Load missing vaults for the bounded multi-meeting chat selection."""
    missing = {sid: v for sid in session_ids if not (v := _vault(sid)).loaded}
    if not missing:
        return
    grouped = {sid: [] for sid in missing}
    rows = await db.execute(select(PiiVaultEntry).where(PiiVaultEntry.session_id.in_(missing.keys())))
    for row in rows.scalars().all():
        grouped[row.session_id].append(row)
    for sid, active in missing.items():
        _populate(sid, active, grouped[sid])


def tokens_in(payload):
    if isinstance(payload, str):
        for m in TOKEN_PATTERN.finditer(payload):
            yield make_token(m[1] or m[3], m[2] or m[4])
    elif isinstance(payload, dict):
        for value in payload.values():
            yield from tokens_in(value)
    elif isinstance(payload, list):
        for value in payload:
            yield from tokens_in(value)


async def list_reveal_maps(db, requested):
    """Fetch only exact (owner, token) pairs visible in the response."""
    owners = {sid: _vault(sid) for sid, _ in requested}
    with _lock:
        values = {sid: {} for sid in owners}
        missing = []
        for sid, token in requested:
            value = owners[sid].revealed.get(token)
            if value:
                values[sid][token] = value
            else:
                missing.append((sid, token))
    for offset in range(0, len(missing), 400):
        rows = (await db.execute(select(
            PiiVaultEntry.session_id, PiiVaultEntry.token, PiiVaultEntry.value_encrypted
        ).where(tuple_(PiiVaultEntry.session_id, PiiVaultEntry.token).in_(missing[offset:offset + 400])))).all()
        decoded = await asyncio.to_thread(_decode_list_rows, rows)
        for sid, token, value in decoded:
            if value:
                values[sid][token] = value
    with _lock:
        for sid, mapping in values.items():
            if _active.get(sid) is not owners[sid]:
                mapping.clear()
                continue
            for token, value in mapping.items():
                known_values.remember(sid, value, _category_of(token))
    return values


def _decode_list_rows(rows):
    return [(sid, token, decrypt(blob)) for sid, token, blob in rows]


def _restore_egress_values(canonical, spellings):
    """Decrypt a snapshot off the loop. Only its still-live owner can publish it."""
    try:
        fernet = _get_fernet()
        decoded = {
            token: fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
            for token, ciphertext in canonical
        }
        variants = []
        for category, ciphertext in spellings:
            values = json.loads(fernet.decrypt(ciphertext.encode("ascii")))
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                raise ValueError("Invalid stored spelling list")
            variants.extend((value, category) for value in values)
        return decoded, variants
    except (InvalidToken, ValueError, TypeError):
        raise ValueError("PII Shield could not verify the session vault. Nothing was sent.") from None


async def ensure_egress_values(session_id: uuid.UUID, db: AsyncSession | None = None) -> None:
    """Hydrate each selected vault once, even when no UI reveal has occurred."""
    cached = _vault(session_id)
    if cached.egress_ready:
        return
    if not cached.loaded:
        if db is None:
            from app.database import async_session

            async with async_session() as reader:
                cached = await _ensure_loaded(reader, session_id)
        else:
            cached = await _ensure_loaded(db, session_id)
    if not cached.egress_ready:
        with _lock:
            canonical = [(k, v) for k, v in cached.by_token.items() if k not in cached.revealed]
            spellings = list(cached.saved_variants)
        decoded, variants = await asyncio.to_thread(_restore_egress_values, canonical, spellings)
        with _lock:
            if _active.get(session_id) is not cached:
                raise ValueError("PII Shield session changed. Nothing was sent.")
            for token, value in decoded.items():
                known_values.remember(session_id, value, _category_of(token))
            for value, category in variants:
                known_values.remember(session_id, value, category)
            cached.revealed.update(decoded)
            cached.egress_ready = True
            cached.saved_variants.clear()


async def token_for(db: AsyncSession, session_id: uuid.UUID, category: str, value: str) -> str:
    """The session's token for this value, minting one on first sight.

    The new row is flushed, not committed: it belongs to the caller's
    transaction so a rolled-back transcript write leaves no orphan token.
    """
    vault = await _ensure_loaded(db, session_id)
    digest = value_hmac(category, value)
    existing = vault.by_hmac.get(digest)
    if existing:
        return existing
    with _lock:
        ordinal = vault.next_ordinal.get(category, 1)
        vault.next_ordinal[category] = ordinal + 1
    token = make_token(category, ordinal)
    known_values.remember(session_id, value, category)
    row = PiiVaultEntry(
        session_id=session_id,
        category=category,
        ordinal=ordinal,
        token=token,
        value_hmac=digest,
        value_encrypted=encrypt(value.strip()),
    )
    db.add(row)
    if isinstance(db, AsyncSession):
        transaction = db.sync_session.get_transaction()
        if transaction is not None:
            with _lock:
                _writes.setdefault(transaction, {})[session_id] = vault
    try:
        await db.flush()
    except IntegrityError:
        # Another writer minted this value first (two imports racing). Drop
        # our row, reload, and use theirs.
        await db.rollback()
        with _lock:
            _active.pop(session_id, None)
            _vaults.pop(session_id, None)
        vault = await _ensure_loaded(db, session_id)
        found = vault.by_hmac.get(digest)
        if found:
            return found
        raise
    with _lock:
        vault.by_hmac[digest] = token
        vault.by_token[token] = row.value_encrypted
        vault.revealed[token] = value.strip()
    return token


def variants(row: PiiVaultEntry) -> list[str]:
    encrypted = getattr(row, "variants_encrypted", None)
    return json.loads(decrypt(encrypted) or "[]") if isinstance(encrypted, str) and encrypted else []


async def note_variant(db: AsyncSession, session_id: uuid.UUID, token: str, spelling: str) -> None:
    row = await db.scalar(select(PiiVaultEntry).where(
        PiiVaultEntry.session_id == session_id, PiiVaultEntry.token == token,
    ).with_for_update())
    if row is None:
        return
    seen = variants(row)
    if len(seen) < 20 and spelling not in seen:
        known_values.remember(session_id, spelling, row.category)
        row.variants_encrypted = encrypt(json.dumps([*seen, spelling]))


async def reveal_map(db: AsyncSession, session_id: uuid.UUID) -> dict[str, str]:
    """token -> real value for one session. Decode path only."""
    vault = await _ensure_loaded(db, session_id)
    with _lock:
        if len(vault.revealed) == len(vault.by_token):
            return vault.revealed.copy()
        missing = [(k, v) for k, v in vault.by_token.items() if k not in vault.revealed]
    decoded = await asyncio.to_thread(lambda: {key: decrypt(blob) for key, blob in missing})
    with _lock:
        if _active.get(session_id) is not vault:
            return {}
        for token, value in decoded.items():
            if value:  # An unreadable entry must still fail the strict egress check.
                vault.revealed[token] = value
                known_values.remember(session_id, value, _category_of(token))
        return {**decoded, **vault.revealed}


async def entry_count(db: AsyncSession, session_id: uuid.UUID) -> int:
    vault = await _ensure_loaded(db, session_id)
    return len(vault.by_token)


def invalidate(session_id: uuid.UUID) -> None:
    """Reload after a rollback without removing the meeting's leak protections."""
    with _lock:
        _vaults.pop(session_id, None)
        _active.pop(session_id, None)
        for held in _writes.values():
            held.pop(session_id, None)


def forget(session_id: uuid.UUID | None = None) -> None:
    """Drop cached state: one session (on delete) or everything (tests)."""
    with _lock:
        if session_id is None:
            _vaults.clear()
            _active.clear()
            _writes.clear()
        else:
            _vaults.pop(session_id, None)
            _active.pop(session_id, None)
            for held in _writes.values():
                held.pop(session_id, None)
        known_values.forget(session_id)


def reset_keys_for_tests() -> None:
    global _fernet, _lookup_key
    _fernet = None
    _lookup_key = None
    forget()
