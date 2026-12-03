"""Conservative lexical match between a user prompt and memory headlines.

Used by the per-prompt hook (``prompt_recall``). Pure and stdlib-only: no store
access, no network, no model. The gate prefers silence: an entry is named only
when the prompt shares several informative words with the entry's headline, and
words that most entries of the store share (a project name, say) count for
almost nothing.

Tokens
    Latin words and numbers, lower-cased, lightly stemmed, without stop words;
    CJK text as character bigrams (each worth half a word).
Rarity
    ``ln((N + 1) / df) / ln(N + 1)`` over the candidate entries: 1.0 for a word
    only one entry has, near 0 for a word every entry has.
Score
    Sum over the prompt's words found in the entry of ``rarity x unit``, counted
    in full for the headline and at ``BODY_WEIGHT`` for the body.
Gate
    At least ``MIN_HEAD_UNITS`` matched headline words, and a score of at least
    ``max(MIN_SCORE, QUERY_SCALE x prompt words)`` so that a long prompt needs
    proportionally more overlap than a short one.
Same topic
    A newer headline covers an older one when the older headline's words,
    weighted by their rarity among all headlines, are at least
    ``SAME_TOPIC_SHARE`` present in the newer one, with at least
    ``SAME_TOPIC_MIN_SHARED`` shared words that are not in every headline.
    Where an entry's matching headline carries more than its topic (a
    condition), :class:`Entries` is given the topic headline for this check.
Open items
    Whether a prompt is answered from the project's open handoff items as well
    (:func:`wants_open_items`): it plainly picks up earlier work (a phrase of
    ``_CONTINUATION_PHRASES`` / ``_CONTINUATION_CJK`` in its first
    ``CONTINUATION_SCAN_CHARS`` characters), or it is short: at most
    ``SHORT_PROMPT_CHARS`` characters and ``SHORT_PROMPT_UNITS`` informative
    units, and more than a greeting or an acknowledgement. A slash command
    never is. Each open item is then matched like a prompt, with the same gate.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Iterable, Sequence

#: Prompt characters looked at; the rest of a very long prompt is ignored.
MAX_PROMPT_CHARS = 4000
#: Body characters looked at per entry.
MAX_BODY_CHARS = 1500
MIN_HEAD_UNITS = 2.0
MIN_SCORE = 2.0
QUERY_SCALE = 0.12
BODY_WEIGHT = 0.5
CJK_UNIT = 0.5
SAME_TOPIC_SHARE = 0.5
SAME_TOPIC_MIN_SHARED = 2
#: Prompt characters a continuation phrase is looked for in.
CONTINUATION_SCAN_CHARS = 80
#: A prompt this long or shorter, with this few informative units, is short.
SHORT_PROMPT_CHARS = 40
SHORT_PROMPT_UNITS = 3.0

_STOP_WORDS = frozenset("""
about above after again all also and any are because been before being below between both but
can cannot could did does doing done down during each else even every few for from further had
has have having her here hers him his how into its itself just let like more most much must
myself new not now off once one only other our ours out over own same shall she should some
such than that the their theirs them then there these they this those through too under until
upon very was way were what when where which while who whom why will with without would you
your yours yet via per
add added adding change changed changes check code create created does file files fix fixed
function get give implement keep look make makes making need needs please put run see set
show still sure take tell thing things time try update updated use used uses using want wants
work works write
""".split())

_CJK_STOP_CHARS = frozenset("的了是在我你他她它们这那吗呢吧啊把请和与就都也")
_CJK_STOP_BIGRAMS = frozenset("""
一下 一个 如何 怎么 什么 可以 需要 修改 添加 文件 代码 问题 现在 然后 没有 不是 还是 或者 以及
进行 使用 实现 功能 时候 处理 增加 看看 继续 帮忙 一些 这样 那样 已经 应该 能否 能不
""".split())

# A prompt that plainly picks up earlier work (looked for near its start).
_CONTINUATION_PHRASES = re.compile(
    r"\b(?:continue|continuing|carry on|go on|keep going|resume|pick up where|pick it up|"
    r"where we left off|where were we|left off|last time|last session|previous session|"
    r"as planned|next step|let'?s start|get started|start working|proceed|what'?s next)\b"
)
_CONTINUATION_CJK = ("继续", "接着", "接上次", "接下来", "上次", "上一次", "上回", "下一步",
                     "开始做", "开始吧", "开干", "按计划", "照计划", "没做完", "剩下的")
# A prompt made of these alone says nothing about the work (a greeting, an acknowledgement).
_ACK_WORDS = re.compile(
    r"\b(?:ok|okay|k|kk|yes|yeah|yep|yup|sure|no|nope|thanks|thank|thx|ty|you|cool|nice|great|"
    r"good|perfect|fine|hi|hello|hey|done|got|it|understood|agreed|alright|right|lol|wow|awesome)\b"
)
_ACK_CJK = ("知道了", "太好了", "没问题", "谢谢", "多谢", "感谢", "好的", "好吧", "好滴", "收到", "明白",
            "了解", "可以", "你好", "不错", "很好", "辛苦", "是的", "行", "嗯", "哦", "对", "好")
_WORD_OR_CJK = re.compile(r"[0-9a-z]|[一-鿿]")

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_WORD = re.compile(r"[a-z0-9]+")
_CJK_RUN = re.compile(r"[一-鿿]+")


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    else:
        for suffix in ("ing", "ly", "ed", "s"):
            if word.endswith(suffix) and len(word) - len(suffix) >= 4 and not word.endswith("ss"):
                word = word[: -len(suffix)]
                break
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    return word


def tokens(text: str) -> dict[str, float]:
    """Informative tokens of ``text`` with their unit weight."""
    found: dict[str, float] = {}
    if not text:
        return found
    for word in _WORD.findall(_CAMEL.sub(" ", text).lower()):
        if word.isdigit():
            if len(word) >= 2:
                found[word] = 1.0
            continue
        if len(word) < 3 or word in _STOP_WORDS:
            continue
        stem = _stem(word)
        if stem not in _STOP_WORDS:
            found[stem] = 1.0
    for run in _CJK_RUN.findall(text):
        for i in range(len(run) - 1):
            bigram = run[i:i + 2]
            if bigram in _CJK_STOP_BIGRAMS or bigram[0] in _CJK_STOP_CHARS or bigram[1] in _CJK_STOP_CHARS:
                continue
            found[bigram] = CJK_UNIT
    return found


class Entries:
    """``(head, body)`` entries, tokenized on first use and kept for further queries.

    The prompt hook ranks the prompt and, for a short or continuing prompt, each
    open item; the review preview ranks a few prompts. Each entry is tokenized
    once, at the first query that passes the word gate, so a query too short to
    match anything costs nothing.

    ``topics``: per entry, the headline the same-topic check compares, when it
    is not the matching headline (a lesson's or decision's condition helps it
    match a prompt but does not make it another topic). A topic equal to its
    headline reuses the headline's tokens.
    """

    def __init__(self, entries: Sequence[tuple[str, str]], topics: Sequence[str] | None = None):
        self._entries = list(entries)
        self._topic_texts = list(topics) if topics is not None else None
        if self._topic_texts is not None and len(self._topic_texts) != len(self._entries):
            raise ValueError("one topic per entry")
        self._tokenized: tuple[list[dict[str, float]], list[dict[str, float]]] | None = None
        self._topics: "SameTopic | None" = None

    def __len__(self) -> int:
        return len(self._entries)

    def tokenized(self) -> tuple[list[dict[str, float]], list[dict[str, float]]]:
        """(head tokens, body tokens) per entry."""
        if self._tokenized is None:
            heads = [tokens(head or "") for head, _body in self._entries]
            bodies = [tokens((body or "")[:MAX_BODY_CHARS]) for _head, body in self._entries]
            self._tokenized = (heads, bodies)
        return self._tokenized

    def same_topic(self) -> "SameTopic":
        """The same-topic check over the topics (else the headlines), built once."""
        if self._topics is None:
            heads = self.tokenized()[0]
            if self._topic_texts is None:
                topic_tokens = heads
            else:
                topic_tokens = [
                    heads[i] if topic == (head or "") else tokens(topic or "")
                    for i, ((head, _body), topic) in enumerate(zip(self._entries, self._topic_texts))
                ]
            self._topics = SameTopic((), tokenized=topic_tokens)
        return self._topics

    def rank(self, prompt: str) -> list[tuple[int, float]]:
        return rank(prompt, self)


def rank(prompt: str, entries: "Sequence[tuple[str, str]] | Entries") -> list[tuple[int, float]]:
    """Indexes of the ``(head, body)`` entries that pass the gate, best first.

    Ties keep the input order, so the caller decides which of two equal entries
    comes first (the prompt hook passes the newest first).
    """
    query = tokens((prompt or "")[:MAX_PROMPT_CHARS])
    query_units = sum(query.values())
    if query_units < MIN_HEAD_UNITS or not len(entries):
        return []
    if not isinstance(entries, Entries):
        entries = Entries(entries)
    heads, bodies = entries.tokenized()
    frequency: dict[str, int] = {}
    for head_tokens, body_tokens in zip(heads, bodies):
        for token in query:
            if token in head_tokens or token in body_tokens:
                frequency[token] = frequency.get(token, 0) + 1
    if not frequency:
        return []
    scale = math.log(len(heads) + 1)
    rarity = {
        token: math.log((len(heads) + 1) / count) / scale for token, count in frequency.items()
    }
    needed = max(MIN_SCORE, QUERY_SCALE * query_units)
    passed: list[tuple[int, float]] = []
    for index, (head_tokens, body_tokens) in enumerate(zip(heads, bodies)):
        head_units = 0.0
        score = 0.0
        for token, unit in query.items():
            if token in head_tokens:
                head_units += unit
                score += rarity[token] * unit
            elif token in body_tokens:
                score += rarity[token] * unit * BODY_WEIGHT
        if head_units >= MIN_HEAD_UNITS and score >= needed:
            passed.append((index, score))
    passed.sort(key=lambda pair: -pair[1])
    return passed


class SameTopic:
    """Which newer headline covers an older one (see "Same topic" above)."""

    def __init__(self, heads: Sequence[str] = (), *, tokenized: Sequence[dict[str, float]] | None = None):
        self._heads = list(tokenized) if tokenized is not None else [tokens(head or "") for head in heads]
        frequency: dict[str, int] = {}
        for head in self._heads:
            for token in head:
                frequency[token] = frequency.get(token, 0) + 1
        count = len(self._heads)
        scale = math.log(count + 1) if count else 1.0
        self._rarity = {
            token: math.log((count + 1) / seen) / scale for token, seen in frequency.items()
        }

    def covers(self, older: int, newer: int) -> bool:
        """Whether headline ``newer`` covers headline ``older``."""
        old, new = self._heads[older], self._heads[newer]
        total = sum(self._rarity[token] * unit for token, unit in old.items())
        if total <= 0:
            return False
        shared = [token for token in old if token in new and self._rarity[token] > 0]
        if len(shared) < SAME_TOPIC_MIN_SHARED:
            return False
        return sum(self._rarity[token] * old[token] for token in shared) / total >= SAME_TOPIC_SHARE


def _folded(prompt: str) -> str:
    text = unicodedata.normalize("NFKC", prompt or "").replace("\u2019", "'").casefold()
    return " ".join(text.split())


def continues_earlier_work(prompt: str) -> bool:
    """The prompt plainly picks up earlier work: a continuation phrase near its start."""
    head = _folded(prompt)[:CONTINUATION_SCAN_CHARS]
    return bool(_CONTINUATION_PHRASES.search(head)) or any(phrase in head for phrase in _CONTINUATION_CJK)


def says_nothing(prompt: str) -> bool:
    """Nothing but greetings, acknowledgements, punctuation and spaces."""
    rest = _ACK_WORDS.sub(" ", _folded(prompt))
    for phrase in _ACK_CJK:
        rest = rest.replace(phrase, " ")
    return not _WORD_OR_CJK.search(rest)


def is_short(prompt: str) -> bool:
    """Few characters, few informative words, and more than an acknowledgement."""
    text = " ".join((prompt or "").split())
    if not text or len(text) > SHORT_PROMPT_CHARS or says_nothing(text):
        return False
    return sum(tokens(text).values()) <= SHORT_PROMPT_UNITS


def wants_open_items(prompt: str) -> bool:
    """Whether the project's open handoff items are a second cue for this prompt."""
    text = (prompt or "").strip()
    if not text or text.startswith("/"):
        return False
    return continues_earlier_work(text) or is_short(text)


def one_line(text: object, limit: int) -> str:
    """``text`` as one line of at most ``limit`` characters, angle brackets escaped."""
    line = " ".join(str(text or "").split())
    if len(line) > limit:
        line = line[: max(0, limit - 3)].rstrip() + "..."
    return line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))
