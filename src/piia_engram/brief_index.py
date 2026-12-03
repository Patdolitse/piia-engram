"""The lesson / decision index of the resume brief: which few rows, and their lines.

The brief carries a short index instead of bodies: one line per row with a
title, the row id and a trust label. This module picks the rows and renders
the lines; the caller decides which rows are eligible at all (scope, status,
recall eligibility) and passes them newest first, pinned rows first.

Pure module: stdlib only, no store access, no network.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, Sequence

MAX_PER_SECTION = 3
MAX_TITLE_CHARS = 240
MAX_CUE_TERMS = 32
_SCAN_CHARS = 1200  # per row; a title and the start of the body are enough to rank

LABEL_APPROVED = "approved"
LABEL_UNREVIEWED = "auto-extracted, unreviewed; a lead to check, not an established fact"

LESSONS_HEADING = "## Lessons (index)"
DECISIONS_HEADING = "## Decisions (index)"
MAX_APPLIES_WHEN_CHARS = 80
# Where the full text of a listed entry is. The one wording for every surface
# that lists titles (the resume brief index, the prompt hook). A statement of
# where things are, not an order; names default-surface tools only.
FULL_TEXT_LINE = (
    "Only titles are listed. `search_knowledge` returns the full text of an entry for a "
    "query made of words from its title, with project_folder set to the project directory "
    "for an entry of that project; each result carries the id listed here. "
    "`get_knowledge_history` takes an id and returns that entry's review state and "
    "earlier versions."
)

_ASCII_WORD = re.compile(r"[a-z0-9_]+")
_CJK_RUN = re.compile(r"[一-鿿]+")
_STOPWORDS = frozenset(
    "the and for with from that this these those into onto over under then than "
    "are was were not but can will should would could may must have has had "
    "use using used add adds added fix fixes fixed make makes made get gets set "
    "run runs new old next after before when what which who how why "
    "unknown none todo task tasks work continue".split()
)


def cue_terms(texts: Iterable[Any]) -> frozenset:
    """Terms of the current task cue (focus, next action, blocker): words and CJK pairs.

    Empty when there is no usable cue; ``unknown`` placeholders carry no terms.
    """
    terms: list[str] = []
    for value in texts or ():
        text = str(value or "").strip().lower()
        if not text or text == "unknown":
            continue
        for word in _ASCII_WORD.findall(text):
            if len(word) >= 3 and word not in _STOPWORDS and not word.isdigit():
                terms.append(word)
        for run in _CJK_RUN.findall(text):
            terms.extend(run[i:i + 2] for i in range(len(run) - 1))
    unique = list(dict.fromkeys(terms))
    return frozenset(unique[:MAX_CUE_TERMS])


def _stem(word: str) -> str:
    """Crude plural / tense folding so a cue word meets its inflections."""
    for suffix in ("ies", "ing", "ed", "es", "s", "y"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


class _Matcher:
    """Finds which cue terms a text mentions, in one pass over the text."""

    def __init__(self, cue: frozenset):
        ascii_terms = [t for t in cue if _ASCII_WORD.fullmatch(t)]
        self._cjk = sorted(t for t in cue if not _ASCII_WORD.fullmatch(t))
        # Short words match whole words only; longer ones match by stem, so
        # "retry" in the cue meets "retries" in a title.
        self._exact = {t for t in ascii_terms if len(t) < 4}
        self._stems = sorted({_stem(t) for t in ascii_terms if len(t) >= 4}, key=len, reverse=True)
        parts = []
        if self._stems or self._exact:
            parts.append(r"(?<![a-z0-9_])[a-z0-9_]+")
        if self._cjk:
            parts.append("(?:" + "|".join(re.escape(t) for t in self._cjk) + ")")
        self._pattern = re.compile("|".join(parts)) if parts else None

    def count(self, text: str) -> int:
        """How many different cue terms ``text`` mentions."""
        if self._pattern is None or not text:
            return 0
        found: set[str] = set()
        for token in self._pattern.findall(text[:_SCAN_CHARS].lower()):
            if token in self._exact or token in self._cjk:
                found.add(token)
                continue
            for stem in self._stems:
                if token.startswith(stem):
                    found.add(stem)
                    break
        return len(found)


def relevance(text: str, cue: frozenset) -> int:
    """How many different cue terms the text mentions."""
    return _Matcher(cue).count(text) if cue else 0


def cue_counter(cue: frozenset) -> Callable[[str], int]:
    """:func:`relevance` for many texts against one cue (the matcher is built once)."""
    if not cue:
        return lambda text: 0
    return _Matcher(cue).count


def select(
    rows: Sequence[Any],
    cue: frozenset,
    *,
    text_of: Callable[[Any], str],
    reviewed: Callable[[Any], bool],
    pinned: Callable[[Any], bool] = lambda row: False,
    limit: int = MAX_PER_SECTION,
) -> list:
    """The few rows the index lists, in listing order.

    ``rows`` is newest first. Owner-reviewed rows come first; unreviewed rows
    fill the places that are left. Inside each of the two groups: Owner-pinned,
    then more cue terms mentioned, then newer. Without a cue this is the newest
    rows, reviewed ones first.
    """
    matcher = _Matcher(cue) if cue else None
    is_reviewed = [bool(reviewed(row)) for row in rows]
    ranked = sorted(
        range(len(rows)),
        key=lambda i: (
            0 if is_reviewed[i] else 1,
            0 if pinned(rows[i]) else 1,
            -matcher.count(text_of(rows[i])) if matcher else 0,
            i,
        ),
    )
    return [rows[i] for i in ranked[:max(0, int(limit))]]


def one_line(text: Any, limit: int = MAX_TITLE_CHARS) -> str:
    """First line of ``text``, bounded: an index line is a title, not a body."""
    stripped = str(text or "").strip()
    first = stripped.splitlines()[0].strip() if stripped else ""
    if len(first) > limit:
        return first[: limit - 1].rstrip() + "…"
    return first


# Words that make a fragment of a title read like a label or an id. A title or
# condition that contains one loses its brackets, so ``[approved]`` or
# ``(id: x; approved)`` inside it is plain text after the line's real label.
_MARKER_WORDS = re.compile(r"approved|reviewed|auto-extracted|\bhead\b|\bid\s*:", re.IGNORECASE)
_BRACKETS = re.compile(r"[\[\]()\uff08\uff09\u3010\u3011]")
_ID_COLON = re.compile(r"\bid\s*:", re.IGNORECASE)


def neutralize(text: str) -> str:
    """``text`` without anything that reads like a trust label or an id.

    When the text mentions a label word (approved, unreviewed, auto-extracted,
    HEAD) or ``id:``, its brackets and parentheses are dropped and ``id:``
    loses its colon. Other text is returned unchanged.
    """
    value = str(text or "")
    if not value or not _MARKER_WORDS.search(value):
        return value
    value = _ID_COLON.sub("id", _BRACKETS.sub("", value))
    return " ".join(value.split())


def index_line(title: str, item_id: Any, *, reviewed: bool, head: bool = False,
               applies_when: str = "", kind: str = "") -> str:
    """``- [<trust label>] [HEAD] <kind> <id>: title [applies when: <condition>]``.

    The label and the id come first, the entry's own text after the colon, so
    nothing a title says can stand where the label is. ``title`` and
    ``applies_when`` are already escaped and bounded; they are neutralized here
    (see :func:`neutralize`), and square brackets in the condition become round
    ones so it cannot close its own bracket. ``kind`` (the prompt hook names
    it) and the condition part appear only when given. The resume brief and the
    prompt hook both write their lines with this function.
    """
    label = LABEL_APPROVED if reviewed else LABEL_UNREVIEWED
    marks = f"[{label}]" + (" [HEAD]" if head else "")
    who = f"{kind} {item_id}" if kind else f"{item_id}"
    condition = ""
    if applies_when:
        condition = str(applies_when).replace("[", "(").replace("]", ")")
        condition = f" [applies when: {neutralize(condition)}]"
    return f"- {marks} {who}: {neutralize(title)}{condition}"
