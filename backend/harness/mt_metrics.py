"""Translation metrics and output checks, with no new dependency.

chrF follows Popović (2015) with the defaults sacreBLEU uses for chrF2: character
n-grams of order 1 to 6, whitespace removed, beta = 2, precision and recall averaged
over the orders that occur, corpus scores from summed statistics.

BLEU follows Papineni et al. (2002): clipped n-gram precision of order 1 to 4,
geometric mean, brevity penalty. Sentence scores use exponential smoothing (Chen
and Cherry 2014, method 3, as sacreBLEU's `exp`). The tokeniser is this module's
own, Unicode-aware and splitting punctuation including the danda, so **these BLEU
numbers are not comparable with published sacreBLEU scores**; compare runs of this
harness only.

The checks are the ones the server applies before showing a translation, plus
entity, omission and addition flags. They are warning signs, not accuracy.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from app.core.languages import TRANSLATABLE
from app.integrations.translation import numbers

# --- chrF ----------------------------------------------------------------------

CHAR_ORDER = 6
BETA = 2.0


def _chars(text: str) -> str:
    return "".join(unicodedata.normalize("NFC", text).split())


def _ngrams(items: Sequence[str] | str, n: int) -> Counter[tuple[str, ...] | str]:
    if isinstance(items, str):
        return Counter(items[i : i + n] for i in range(len(items) - n + 1))
    return Counter(tuple(items[i : i + n]) for i in range(len(items) - n + 1))


@dataclass
class ChrfStats:
    """Per order: matched n-grams, n-grams in the hypothesis, n-grams in the reference."""

    match: list[int] = field(default_factory=lambda: [0] * CHAR_ORDER)
    hyp: list[int] = field(default_factory=lambda: [0] * CHAR_ORDER)
    ref: list[int] = field(default_factory=lambda: [0] * CHAR_ORDER)

    def add(self, other: ChrfStats) -> None:
        for i in range(CHAR_ORDER):
            self.match[i] += other.match[i]
            self.hyp[i] += other.hyp[i]
            self.ref[i] += other.ref[i]


def chrf_stats(hypothesis: str, reference: str) -> ChrfStats:
    hyp, ref = _chars(hypothesis), _chars(reference)
    stats = ChrfStats()
    for n in range(1, CHAR_ORDER + 1):
        h, r = _ngrams(hyp, n), _ngrams(ref, n)
        stats.match[n - 1] = sum((h & r).values())
        stats.hyp[n - 1] = sum(h.values())
        stats.ref[n - 1] = sum(r.values())
    return stats


def chrf_from_stats(stats: ChrfStats, beta: float = BETA) -> float:
    """0–100. Orders where both sides have no n-grams are left out of the average."""
    precisions, recalls = [], []
    for match, hyp, ref in zip(stats.match, stats.hyp, stats.ref, strict=True):
        if hyp == 0 and ref == 0:
            continue
        precisions.append(match / hyp if hyp else 0.0)
        recalls.append(match / ref if ref else 0.0)
    if not precisions:
        return 0.0
    p, r = sum(precisions) / len(precisions), sum(recalls) / len(recalls)
    if p + r == 0:
        return 0.0
    b2 = beta * beta
    return 100 * (1 + b2) * p * r / (b2 * p + r)


def chrf(hypothesis: str, reference: str) -> float:
    return chrf_from_stats(chrf_stats(hypothesis, reference))


def corpus_chrf(pairs: Iterable[tuple[str, str]]) -> float:
    total = ChrfStats()
    for hyp, ref in pairs:
        total.add(chrf_stats(hyp, ref))
    return chrf_from_stats(total)


# --- BLEU ----------------------------------------------------------------------

BLEU_ORDER = 4
# A number kept whole (10:30, 1,250); a word with its Devanagari vowel signs, which
# are marks rather than letters; or one punctuation mark. The danda (।, ॥) is
# punctuation, so it is left out of the Devanagari range.
_TOKEN = re.compile(r"\d+(?:[.,:]\d+)*|[\w\u0900-\u0963\u0966-\u097F]+|[^\w\s]")


def tokenize(text: str) -> list[str]:
    """Words (with their combining marks), numbers kept whole, each punctuation mark alone."""
    text = unicodedata.normalize("NFC", text)
    tokens: list[str] = []
    for word in text.split():
        # Devanagari vowel signs are marks, not letters: keep them inside the word.
        tokens.extend(_TOKEN.findall(word))
    return tokens


@dataclass
class BleuStats:
    match: list[int] = field(default_factory=lambda: [0] * BLEU_ORDER)
    total: list[int] = field(default_factory=lambda: [0] * BLEU_ORDER)
    hyp_len: int = 0
    ref_len: int = 0

    def add(self, other: BleuStats) -> None:
        for i in range(BLEU_ORDER):
            self.match[i] += other.match[i]
            self.total[i] += other.total[i]
        self.hyp_len += other.hyp_len
        self.ref_len += other.ref_len


def bleu_stats(hypothesis: str, reference: str) -> BleuStats:
    hyp, ref = tokenize(hypothesis), tokenize(reference)
    stats = BleuStats(hyp_len=len(hyp), ref_len=len(ref))
    for n in range(1, BLEU_ORDER + 1):
        h, r = _ngrams(hyp, n), _ngrams(ref, n)
        stats.match[n - 1] = sum((h & r).values())
        stats.total[n - 1] = sum(h.values())
    return stats


def bleu_from_stats(stats: BleuStats, smooth: bool) -> float:
    """0–100. Without smoothing (corpus level) any order with no match gives 0."""
    if stats.hyp_len == 0:
        return 0.0
    logs = []
    k = 1
    for match, total in zip(stats.match, stats.total, strict=True):
        if total == 0:
            if smooth:
                continue  # effective order: a short sentence has no 4-grams to miss
            return 0.0
        if match == 0:
            if not smooth:
                return 0.0
            k *= 2
            logs.append(math.log(1 / (k * total)))
        else:
            logs.append(math.log(match / total))
    if not logs:
        return 0.0
    brevity = 1.0 if stats.hyp_len > stats.ref_len else math.exp(1 - stats.ref_len / stats.hyp_len)
    return 100 * brevity * math.exp(sum(logs) / len(logs))


def sentence_bleu(hypothesis: str, reference: str) -> float:
    return bleu_from_stats(bleu_stats(hypothesis, reference), smooth=True)


def corpus_bleu(pairs: Iterable[tuple[str, str]]) -> float:
    total = BleuStats()
    for hyp, ref in pairs:
        total.add(bleu_stats(hyp, ref))
    return bleu_from_stats(total, smooth=False)


# --- checks --------------------------------------------------------------------

ERROR_CATEGORIES = (
    "no_output",
    "empty",
    "same_as_source",
    "wrong_script",
    "number_missing",
    "number_invented",
    "entity_missing",
    "possible_omission",
    "possible_addition",
)


@dataclass(frozen=True)
class CheckSettings:
    min_script_share: float = 0.6
    omission_ratio: float = 0.5
    addition_ratio: float = 2.0


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFC", text).casefold()
    return text.replace("\u093c", "")  # nukta: ज़ and ज are the same name


def script_share(text: str, target: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    pattern = TRANSLATABLE[target].letter
    return sum(1 for ch in letters if pattern.match(ch)) / len(letters)


def check(
    source: str,
    hypothesis: str | None,
    reference: str,
    target: str,
    entities: Sequence[Sequence[str]] = (),
    settings: CheckSettings = CheckSettings(),
) -> list[str]:
    """Error categories for one output, in `ERROR_CATEGORIES` order; empty if none."""
    if hypothesis is None:
        return ["no_output"]
    found: list[str] = []
    text = " ".join(hypothesis.split())
    if not text:
        return ["empty"]
    if _fold(" ".join(source.split())) == _fold(text):
        found.append("same_as_source")
    if script_share(text, target) < settings.min_script_share:
        found.append("wrong_script")
    src_numbers, out_numbers = numbers(source), numbers(text)
    if src_numbers - out_numbers:
        found.append("number_missing")
    if out_numbers - src_numbers:
        found.append("number_invented")
    folded = _fold(text)
    if any(not any(_fold(alt) in folded for alt in options) for options in entities):
        found.append("entity_missing")
    ref_len = len(_chars(reference)) or 1
    ratio = len(_chars(text)) / ref_len
    if ratio < settings.omission_ratio:
        found.append("possible_omission")
    if ratio > settings.addition_ratio:
        found.append("possible_addition")
    return found
