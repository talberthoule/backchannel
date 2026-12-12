"""Select new findings within the analyst's existing structured call (ALP-286)."""

import re
import unicodedata
from collections import Counter

LIVE_SELECTION = """
## Live selection
Use the following rules across all lenses, overriding any per-lens quota.
Prefer a single actionable finding to multiple interpretations of the same fact.
For each candidate give importance from 1 (background) to 5 (material decision,
blocker, explicit commitment or urgent directive). Rank by impact and urgency.
Compare the meaning against the board and earlier candidates, even across
languages and lenses. For a paraphrase with no new information set duplicate_of
to the exact board reference (B1, B2, ...) or earlier item (F1 = first returned
item, F2 = second, ...). Otherwise leave duplicate_of null. A changed amount,
owner, deadline, decision or status, or a new action is new information.
Return up to two new findings total. Return zero when nothing has changed.
"""

# Distinct numeric claims and polarity must survive even a model's duplicate
# vote. Compare multisets so a repeated quantity is not silently lost.
_FACT = re.compile(
    r"[$€£]?\d+(?:[.,:/-]\d+)*%?|\b(?:no|not|never|without|cannot|can['’]t|"
    r"won['’]t|approved|rejected|cancelled|canceled|unblocked|blocked|"
    r"accepted|denied|increased|decreased|signed|unsigned|completed|pending|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|today|tomorrow)\b"
)


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _changed_facts(a: str, b: str) -> bool:
    if Counter(_FACT.findall(_normalized(a))) != Counter(_FACT.findall(_normalized(b))):
        return True
    # Keep substitutions such as "Alex will send" -> "Jane will send".
    # Ignore a change of sentence opener alone in a rephrased question.
    first = 0 if a.split()[1:] == b.split()[1:] else 1
    left = {word for word in a.split()[first:] if word.istitle()}
    right = {word for word in b.split()[first:] if word.istitle()}
    return bool(left - right and right - left)


def texts_similar(a: str, b: str) -> bool:
    """Conservative fallback for unranked agents and models missing references."""
    if not a.strip() or not b.strip() or _changed_facts(a, b):
        return False
    a, b = _normalized(a), _normalized(b)
    if a.rstrip(".!?") == b.rstrip(".!?"):
        return True
    # Avoid swallowing short questions inside a much longer recommendation.
    # For longer rewrites, compare character trigrams symmetrically. This also
    # works when words have no spaces and tolerates punctuation and inflection.
    if min(len(a), len(b)) < 65:
        return False
    left = {a[i:i + 3] for i in range(len(a) - 2)}
    right = {b[i:i + 3] for i in range(len(b) - 2)}
    return 2 * len(left & right) / (len(left) + len(right)) >= 0.72


def select_findings(items: list[dict], board: dict[str, str]) -> tuple[list[dict], int, int]:
    """Only trust references to supplied board rows or earlier retained findings.

    Never drop an item on a dangling reference. Keep the best ranked version
    of each in-cycle claim. Missing scores keep their original relative order.
    """
    seen = {_normalized(text).rstrip(".!?") for text in board.values()}
    groups: dict[str, tuple[int, dict]] = {}
    earlier: dict[str, str] = {}
    for position, item in enumerate(items, 1):
        position = item.pop("_position", position)
        reference = (item.pop("duplicate_of", None) or "").strip().upper()
        score = item.pop("importance", None)
        score = score if isinstance(score, int) and 1 <= score <= 5 else 0
        text = item["question"]
        if _normalized(text).rstrip(".!?") in seen:
            continue
        if reference in board and not _changed_facts(text, board[reference]):
            continue
        key = f"F{position}"
        previous = earlier.get(reference)
        if previous and not _changed_facts(text, groups[previous][1]["question"]):
            key = previous
        else:
            key = next((k for k, (_, other) in groups.items() if texts_similar(text, other["question"])), key)
        earlier[f"F{position}"] = key
        if key not in groups or score > groups[key][0]:
            groups[key] = score, item
    ranked = sorted(groups.values(), key=lambda pair: -pair[0])
    # Don't silently discard a finding when an older model omits the rank.
    selected = ranked[:2] if all(score for score, _ in ranked) else ranked
    return [item for _, item in selected], len(items) - len(ranked), len(ranked) - len(selected)
