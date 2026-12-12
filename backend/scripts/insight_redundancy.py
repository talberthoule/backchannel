"""Measure an exported GET /api/sessions/{id}/questions array, offline.

python scripts/insight_redundancy.py questions.json  (or pipe JSON to stdin)
Theme counts are approximate connected components, not a semantic gold set.
"""

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

_STOP = set("""
about above after again against all also and any are around back because been
before being below between both but can come could did does doing down during
each few for from further get give had has have having her here hers herself
him himself his how into its itself just know like make may might more most
much must need now off once only other our ours ourselves out over own same
say she should some such take than that the their theirs them themselves then
there these they this those through too under until very want was way were
what when where which while who whom why will with would you your yours
yourself yourselves
""".split())


def _terms(text):
    for word in re.findall(r"\w{3,}", text.lower()):
        if word in _STOP:
            continue
        for suffix in ("ing", "ies", "ed", "es", "s"):
            if word.endswith(suffix) and len(word) >= len(suffix) + 3:
                word = word[:-len(suffix)]
                break
        yield word


def _themes(rows, threshold):
    documents = [Counter(_terms(row["question"])) for row in rows]
    frequencies = Counter(term for doc in documents for term in doc)
    parent = list(range(len(rows)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    # Accumulate dot products only for pairs sharing a term.
    postings = defaultdict(list)
    for index, doc in enumerate(documents):
        weights = {
            term: (1 + math.log(count)) * (1 + math.log((1 + len(rows)) / (1 + frequencies[term])))
            for term, count in doc.items()
        }
        norm = math.sqrt(sum(w * w for w in weights.values()))
        similarities = defaultdict(float)
        for term, weight in weights.items():
            unit = weight / norm
            for earlier, value in postings[term]:
                similarities[earlier] += unit * value
            postings[term].append((index, unit))
        for earlier, similarity in similarities.items():
            if similarity >= threshold:
                parent[root(index)] = root(earlier)
    return len({root(i) for i in range(len(rows))})


def measure(rows, threshold=0.30):
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("question"), str) for row in rows
    ):
        raise ValueError("Expected an array of question records")
    if not 0 < threshold <= 1:
        raise ValueError("Threshold must be in (0, 1]")
    themes = _themes(rows, threshold)
    return {
        "insights": len(rows),
        "distinct_themes": themes,
        "cosine_threshold": threshold,
        "redundancy_percent": round(100 * (len(rows) - themes) / len(rows), 2) if rows else 0,
        "synthesizer_merges": sum("Dismissed by merge" in (r.get("enrichment_notes") or "") for r in rows),
        "opportunities": sum(r.get("item_type") == "opportunity" for r in rows),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--threshold", type=float, default=0.30)
    args = parser.parse_args()
    try:
        data = args.file.read_bytes() if args.file else sys.stdin.buffer.read()
        print(json.dumps(measure(json.loads(data), args.threshold), indent=2))
    except (ValueError, TypeError, OSError):
        parser.error("Check the questions JSON file and cosine threshold (0, 1].")
