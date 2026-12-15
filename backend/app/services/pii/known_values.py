"""Shared, session-owned plaintext index for log masking and outbound checks."""

from __future__ import annotations

import re
import threading
import uuid

from app.services import redaction
from app.services.pii.recognizers import CARD, IP, PHONE, SSN

_MIN_VALUE_LENGTH = 5
_DIGIT_CATEGORIES = {PHONE, SSN, CARD, IP}
_lock = threading.Lock()
_owners: dict[tuple[str, str], set[uuid.UUID]] = {}
_snapshot = None


def remember(session_id: uuid.UUID, value: str, category: str) -> None:
    global _snapshot
    value = value.strip()
    if len(value) < _MIN_VALUE_LENGTH:
        return
    key = (value, category)
    with _lock:
        if key not in _owners:
            _owners[key] = set()
            _snapshot = None
        if session_id not in _owners[key]:
            redaction.register_secret(value, min_length=_MIN_VALUE_LENGTH, owner=session_id)
            _owners[key].add(session_id)


def forget(session_id: uuid.UUID | None) -> None:
    global _snapshot
    with _lock:
        retired = {session_id} if session_id is not None else set().union(*_owners.values())
        for owner in retired:
            redaction.forget_owner(owner)
        for key, owners in list(_owners.items()):
            owners.difference_update(retired)
            if not owners:
                del _owners[key]
                _snapshot = None
        if retired:
            # CPython's pattern cache would otherwise retain the removed literals.
            re.purge()


def values() -> list[tuple[str, str]]:
    with _lock:
        return list(_owners)


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _whole_word(alternatives: str) -> str:
    return rf"(?<![\w@.])(?:{alternatives})(?![\w@])"


class _Index:
    def __init__(self, entries):
        self.words = []
        self.numbers = []
        for value, category in entries:
            if category in _DIGIT_CATEGORIES:
                digits = _digits(value)
                if len(digits) >= 7:
                    self.numbers.append((value, category, digits))
            else:
                self.words.append((value, category))
        terms = "|".join(re.escape(v) for v, _ in self.words)
        self.text = re.compile(_whole_word(terms), re.I) if terms else None
        numbers = "|".join(n for _, _, n in self.numbers)
        self.numeric = re.compile(numbers) if numbers else None

    def matches(self, text: str) -> list[tuple[str, str]]:
        # The overwhelmingly common clean path does at most two searches.
        # On a refusal enumerate all affected values, including overlapping
        # names, case variants and numbers that share a normalized spelling.
        found = []
        if self.text and self.text.search(text):
            found.extend((value, category) for value, category in self.words
                         if re.search(_whole_word(re.escape(value)), text, re.I))
        if self.numeric:
            digits = _digits(text)
            if self.numeric.search(digits):
                found.extend((v, c) for v, c, n in self.numbers if n in digits)
        return found


def find_leaks(text: str) -> list[tuple[str, str]]:
    global _snapshot
    if not text:
        return []
    while True:
        with _lock:
            index = _snapshot
            if index is not None:
                break
            entries = tuple(_owners)
        # Compilation can be slow for a large vault. Never hold the write
        # lock while compiling or scanning a prompt on the worker thread.
        index = _Index(entries)
        with _lock:
            if entries == tuple(_owners):
                _snapshot = index
                break
    return index.matches(text)
