#!/usr/bin/env python3
"""Stable question identity and answer-order contract for newly scaffolded quizzes.

Answer positions are derived from SHA-256, never Python's process-randomized hash().
The author marks the correct option in source order; the contract records the source
and display orders so the correct answer can be audited after shuffling.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

LETTERS = "ABCD"
SHUFFLE_ALGORITHM = "sha256-rank-v1"
BALANCE_ALGORITHM = "rolling-least-used-v1"
BALANCE_LOOKBACK = 19
ID_PART_RE = re.compile(r"[a-z0-9][a-z0-9._-]*\Z")


def make_question_id(series: str, episode_id: str) -> str:
    """Return a stable ID for one canonical series/episode pair."""
    if not isinstance(series, str) or not isinstance(episode_id, str):
        raise ValueError("series and episode_id must be strings")
    s, e = series.strip().lower(), episode_id.strip().lower()
    if not ID_PART_RE.fullmatch(s) or not ID_PART_RE.fullmatch(e):
        raise ValueError("series and episode_id must be non-empty lowercase slug identifiers (letters, digits, '.', '_' or '-')")
    return f"qw:{s}:{e}"


def _rank(question_id: str, index: int) -> bytes:
    payload = (SHUFFLE_ALGORITHM.encode("ascii") + b"\0" + question_id.encode("utf-8")
               + b"\0" + str(index).encode("ascii"))
    return hashlib.sha256(payload).digest()


def seeded_permutation(question_id: str, count: int, source_correct: int | None = None,
                       target_index: int | None = None) -> list[int]:
    """Return display-index -> source-index order, reproducible from ID and target letter.

    With no target, rank every source index. With a target, put the correct source
    option at that display index and hash-rank only the distractors.
    """
    if not isinstance(question_id, str) or not question_id.strip():
        raise ValueError("question_id is required as the answer-order seed")
    if type(count) is not int or count not in (3, 4):
        raise ValueError("quiz option count must be 3 or 4")
    if target_index is None:
        return sorted(range(count), key=lambda i: (_rank(question_id, i), i))
    if (type(source_correct) is not int or not 0 <= source_correct < count
            or type(target_index) is not int or not 0 <= target_index < count):
        raise ValueError("source_correct and target_index must be valid option positions")
    distractors = [i for i in range(count) if i != source_correct]
    distractors.sort(key=lambda i: (_rank(question_id, i), i))
    return distractors[:target_index] + [source_correct] + distractors[target_index:]


def _normalise_balance_counts(count: int, balance_counts: Any) -> dict[str, int]:
    letters = LETTERS[:count]
    if not isinstance(balance_counts, dict) or set(balance_counts) != set(letters):
        raise ValueError("balance_counts must contain every answer letter exactly once")
    if any(type(balance_counts[letter]) is not int or balance_counts[letter] < 0 for letter in letters):
        raise ValueError("balance_counts must be non-negative integers")
    return {letter: balance_counts[letter] for letter in letters}


def _target_from_counts(question_id: str, count: int, counts: dict[str, int]) -> int:
    letters = LETTERS[:count]
    least_used = min(counts[letter] for letter in letters)
    eligible = [letter for letter in letters if counts[letter] == least_used]
    chosen = min(
        eligible,
        key=lambda letter: hashlib.sha256(
            (question_id + "\0balance\0" + letter).encode("utf-8")
        ).digest(),
    )
    return LETTERS.index(chosen)


def balanced_target_index(question_id: str, count: int, prior_letters: list[str]) -> tuple[int, dict[str, int]]:
    """Choose the least-used letter in the recent same-count history.

    Only the latest ``BALANCE_LOOKBACK`` valid answer letters participate. This
    bounds correction after an imbalanced historical run, while the question-ID
    hash keeps ties deterministic. Callers must provide ``prior_letters`` in the
    intended replay order.
    """
    if not isinstance(question_id, str) or not question_id.strip():
        raise ValueError("question_id is required for answer-letter allocation")
    if type(count) is not int or count not in (3, 4):
        raise ValueError("quiz option count must be 3 or 4")
    if not isinstance(prior_letters, (list, tuple)):
        raise ValueError("prior_letters must be a list or tuple")
    letters = LETTERS[:count]
    recent = [letter for letter in prior_letters if isinstance(letter, str) and letter in letters]
    recent = recent[-BALANCE_LOOKBACK:]
    counts = {letter: 0 for letter in letters}
    for letter in recent:
        counts[letter] += 1
    return _target_from_counts(question_id, count, counts), counts


def build_answer_shuffle(question_id: str, source_options: list[str], source_correct: int,
                         override_reason: str | None = None, target_index: int | None = None,
                         balance_counts: dict[str, int] | None = None) -> tuple[list[str], int, dict[str, Any]]:
    """Create display choices, remapped correct index, and an auditable order record."""
    if not isinstance(source_options, (list, tuple)):
        raise ValueError("quiz options must be a list or tuple of strings")
    source_options = list(source_options)
    if len(source_options) not in (3, 4):
        raise ValueError("quiz options must contain exactly 3 or 4 choices")
    if not all(isinstance(x, str) and x.strip() for x in source_options):
        raise ValueError("every option must be non-empty text")
    if type(source_correct) is not int or not 0 <= source_correct < len(source_options):
        raise ValueError("source_correct is outside the option list")
    if len({x.strip().casefold() for x in source_options}) != len(source_options):
        raise ValueError("quiz options must be distinct")

    if target_index is None:
        if balance_counts is not None:
            raise ValueError("balance_counts requires a target_index")
        order = seeded_permutation(question_id, len(source_options))
        recorded_counts = None
    else:
        order = seeded_permutation(question_id, len(source_options), source_correct, target_index)
        recorded_counts = _normalise_balance_counts(len(source_options), balance_counts)
        if _target_from_counts(question_id, len(source_options), recorded_counts) != target_index:
            raise ValueError("target_index must be the least-used letter selected by balance_counts")

    if override_reason is not None:
        reason = str(override_reason).strip()
        if len(reason) < 12:
            raise ValueError("answer-order override requires a documented reason of at least 12 characters")
    else:
        reason = None

    display_options = [source_options[i] for i in order]
    display_correct = order.index(source_correct)
    record = {
        "algorithm": SHUFFLE_ALGORITHM,
        "seed": question_id,
        "pre_order": source_options,
        "post_order": display_options,
        "display_to_source": order,
        "source_correct": source_correct,
        "source_correct_letter": LETTERS[source_correct],
        "display_correct": display_correct,
        "display_correct_letter": LETTERS[display_correct],
        "target_letter": LETTERS[target_index] if target_index is not None else None,
        "balance_algorithm": BALANCE_ALGORITHM if target_index is not None else None,
        "balance_window": BALANCE_LOOKBACK if target_index is not None else None,
        "balance_counts_before": recorded_counts,
        "override_reason": reason,
    }
    return display_options, display_correct, record


def validate_answer_shuffle(episode: dict[str, Any]) -> list[str]:
    """Return named violations. Legacy episodes without either contract field remain readable."""
    E = episode if isinstance(episode, dict) else {}
    quiz = E.get("quiz") if isinstance(E.get("quiz"), dict) else {}
    if "question_id" not in E and "option_shuffle" not in quiz:
        return []

    qid = E.get("question_id")
    record = quiz.get("option_shuffle")
    if not isinstance(qid, str) or not qid.strip():
        return ["question_id must be a non-empty string"]
    if not isinstance(record, dict):
        return ["quiz.option_shuffle is required whenever question_id is present"]

    failures: list[str] = []
    if E.get("series") is not None or E.get("id") is not None:
        try:
            canonical_id = make_question_id(E.get("series"), E.get("id"))
            if qid != canonical_id:
                failures.append("question_id must equal qw:<series>:<episode id>")
        except ValueError:
            failures.append("question_id cannot be verified without valid series and episode id")
    if record.get("algorithm") != SHUFFLE_ALGORITHM:
        failures.append(f"quiz.option_shuffle.algorithm must be {SHUFFLE_ALGORITHM}")
    if record.get("seed") != qid:
        failures.append("quiz.option_shuffle.seed must equal question_id")

    source = record.get("pre_order")
    order = record.get("display_to_source")
    display = record.get("post_order")
    current = quiz.get("options")
    if (not isinstance(source, list) or len(source) not in (3, 4)
            or not all(isinstance(x, str) and x.strip() for x in source)):
        failures.append("quiz.option_shuffle.pre_order must contain 3 or 4 non-empty option strings")
        return failures
    n = len(source)
    if len({x.strip().casefold() for x in source}) != n:
        failures.append("quiz.option_shuffle.pre_order options must be distinct")
    if (not isinstance(order, list) or len(order) != n or any(type(i) is not int for i in order)
            or set(order) != set(range(n))):
        failures.append("quiz.option_shuffle.display_to_source must be a permutation of the source indices")
        return failures
    source_correct = record.get("source_correct")
    if type(source_correct) is not int or not 0 <= source_correct < n:
        failures.append("quiz.option_shuffle.source_correct is outside pre_order")
        return failures

    target_letter = record.get("target_letter")
    balance_counts = record.get("balance_counts_before")
    target_index: int | None = None
    if target_letter is None:
        expected = seeded_permutation(qid, n)
        if balance_counts is not None:
            failures.append("balance_counts_before requires a target_letter")
    elif not isinstance(target_letter, str) or target_letter not in LETTERS[:n]:
        failures.append("quiz.option_shuffle.target_letter is outside the option set")
        expected = seeded_permutation(qid, n)
    else:
        target_index = LETTERS.index(target_letter)
        expected = seeded_permutation(qid, n, source_correct, target_index)
        try:
            counts = _normalise_balance_counts(n, balance_counts)
            selected_index = _target_from_counts(qid, n, counts)
            if selected_index != target_index:
                failures.append("target_letter does not follow the recorded least-used-letter allocation")
        except ValueError:
            failures.append("balanced option order requires non-negative balance_counts_before for every letter")
        if "balance_algorithm" in record or "balance_window" in record:
            if record.get("balance_algorithm") != BALANCE_ALGORITHM:
                failures.append(f"quiz.option_shuffle.balance_algorithm must be {BALANCE_ALGORITHM}")
            balance_window = record.get("balance_window")
            if type(balance_window) is not int or balance_window != BALANCE_LOOKBACK:
                failures.append(f"quiz.option_shuffle.balance_window must be {BALANCE_LOOKBACK}")
            elif isinstance(balance_counts, dict):
                recorded_count = sum(value for value in balance_counts.values() if type(value) is int)
                if recorded_count > balance_window:
                    failures.append("balance_counts_before exceeds the recorded rolling balance window")

    reason = record.get("override_reason")
    if order != expected and (not isinstance(reason, str) or len(reason.strip()) < 12):
        failures.append("non-seeded option order requires quiz.option_shuffle.override_reason")
    computed = [source[i] for i in order]
    if display != computed:
        failures.append("quiz.option_shuffle.post_order does not match its recorded permutation")
    if current != computed:
        failures.append("quiz.options must equal the recorded post_order")
    correct = order.index(source_correct)
    if target_index is not None and correct != target_index:
        failures.append("display correct answer does not match target_letter")
    if type(quiz.get("correct")) is not int or quiz.get("correct") != correct:
        failures.append("quiz.correct was not recomputed from the pre/post order")
    if record.get("source_correct_letter") != LETTERS[source_correct]:
        failures.append("quiz.option_shuffle.source_correct_letter does not match source_correct")
    if (type(record.get("display_correct")) is not int or record.get("display_correct") != correct
            or record.get("display_correct_letter") != LETTERS[correct]):
        failures.append("quiz.option_shuffle display correct index/letter is inconsistent")
    if "question_id" in E and "option_count" not in quiz:
        failures.append("quiz.option_count is required with question_id")
    if type(quiz.get("option_count", n)) is not int or quiz.get("option_count", n) != n:
        failures.append("quiz.option_count does not match the option order")
    return failures


def correct_letter(episode: dict[str, Any]) -> str | None:
    quiz = episode.get("quiz") if isinstance(episode, dict) else None
    if not isinstance(quiz, dict):
        return None
    options = quiz.get("options")
    correct = quiz.get("correct")
    if (not isinstance(options, list) or len(options) not in (3, 4)
            or type(correct) is not int or not 0 <= correct < len(options)):
        return None
    return LETTERS[correct]
