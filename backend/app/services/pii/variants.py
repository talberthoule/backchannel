"""Bounded speech spelling comparisons. Never cache text from a meeting."""

import re

# Common English words and meeting vocabulary. A high-frequency everyday word
# is never enough evidence of a misspelled name. Exact roster rules still apply.
_COMMON = frozenset("""
a an and as at be by do go he i if in is it me my no of on or so the to up us we you
about above after again against agree ahead already always among another answer around
asked available away back based because become before being believe below better between
black blue board both bring brown business call called calls came cannot change check
clear close color come company complete could course create current daily data decide
decision different doing early email enough every everyone example family final first
follow found friday further general getting give given going great group happy having
heard hello help hours house human ideas important information inside issue items
keep large later least leave level light little local long looking lower made major
make making march market matter maybe means meeting meetings might model monday money
month months more morning most move much must names need needs never next night notes
nothing number numbers often once only open order other others outside over paper
part people person personal place plan point possible present price problem process
product project public question questions rather ready really report review right
said same second security seems service share short should since small something
speak start state still story system table take taking team teams tell terms thank
thanks their them there these thing things think thinking this those though thought
three through time times today together tomorrow under until using very voice want
water week weeks well were what when where which while white whole will with within
without words work working world would write years yesterday young your yours
""".split())

_WORD = re.compile(r"(?<![\w'])[^\W\d_]+(?![\w'])")
_CODES = str.maketrans({c: str(i) for i, group in enumerate(
    ("aeiouhwy", "bfpv", "cgjkqsxz", "dt", "l", "mn", "r")
) for c in group})


def _sound(word: str) -> str:
    codes = word.translate(_CODES)
    tail = "".join(c for i, c in enumerate(codes[1:], 1) if c != "0" and c != codes[i-1])
    return word[0] + tail[:3]


def _distance(a: str, b: str, limit: int) -> int:
    """Optimal string alignment distance with adjacent transpositions."""
    previous = list(range(len(b) + 1))
    older = previous
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            cost = min(row[-1] + 1, previous[j] + 1, previous[j-1] + (x != y))
            if i > 1 and j > 1 and x == b[j-2] and y == a[i-2]:
                cost = min(cost, older[j-2] + 1)
            row.append(cost)
        if min(row) > limit:
            return limit + 1
        older, previous = previous, row
    return previous[-1]


def _score(expected: str, actual: str) -> float:
    if expected == actual:
        return 1.0
    limit = 2 if len(expected) >= 9 else 1
    if (len(expected) <= 4 or len(expected) > 40 or abs(len(expected) - len(actual)) > limit
            or actual in _COMMON or expected in _COMMON):
        return 0.0
    # Each edit can change at most two character counts.
    if sum(abs(expected.count(c) - actual.count(c)) for c in set(expected + actual)) > limit * 2:
        return 0.0
    distance = _distance(expected, actual, limit)
    if distance > limit:
        return 0.0
    same_sound = expected.isascii() and actual.isascii() and _sound(expected) == _sound(actual)
    return round(1 - distance / len(expected) + (0.04 if same_sound else 0), 3)


def _align(expected: list[str], heard: list[str]) -> float:
    if len(expected) == len(heard):
        return min(_score(a, b) for a, b in zip(expected, heard))
    long, short = (expected, heard) if len(expected) > len(heard) else (heard, expected)
    best = 0.0
    for i in range(len(long) - 1):
        merged = long[i] + long[i+1]
        if len(merged) < 5 or merged in _COMMON or any(len(w) < 2 or w in _COMMON for w in long[i:i+2]):
            continue
        joined = long[:i] + [merged] + long[i+2:]
        left, right = (joined, short) if long is expected else (short, joined)
        best = max(best, min(0.96, _align(left, right)))
    return best


def candidates(text: str, terms):
    """Adjacent words only, with at most one space inserted or removed."""
    if not terms:
        return
    words = list(_WORD.finditer(text))
    for value, category, canonical, capitalized in terms:
        expected = value.casefold().split()
        if not 1 <= len(expected) <= 6 or not all(s.isalpha() for s in expected):
            continue
        for i, first in enumerate(words):
            if capitalized and not first.group()[0].isupper():
                continue
            heard = []
            for j in range(i, min(i + len(expected) + 1, len(words))):
                if j > i and not text[words[j-1].end():words[j].start()].isspace():
                    break
                heard.append(words[j].group().casefold())
                if len(heard) < len(expected) - 1 or heard == expected:
                    continue
                score = _align(expected, heard)
                if score:
                    yield first.start(), words[j].end(), category, canonical, score
