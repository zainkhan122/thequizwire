#!/usr/bin/env python3
"""Read-only replay of answer-letter balancing over the repository quiz inventory.

The replay orders the fixed published v3 episodes by their YouTube publish
timestamps, then follows with every ready v3 episode in daily-picker priority
order. Published letters remain historical observations; ready episodes form
the forward acceptance sequence. The primary 3-choice arm is seeded by the
published 3-choice letters. The 4-choice arm starts clean unless published
4-choice history exists. A clean-start 3-choice sensitivity run is also
reported. No episode files are edited and no dispatch/publishing action occurs.

Usage:
  python3 tools/simulate_answer_balance.py
  python3 tools/simulate_answer_balance.py --report docs/ANSWER_BALANCE_SIMULATION.md
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import shlex
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "reelkit"))
from quiz_contract import (  # noqa: E402
    BALANCE_ALGORITHM,
    BALANCE_LOOKBACK,
    LETTERS,
    balanced_target_index,
    build_answer_shuffle,
    make_question_id,
    validate_answer_shuffle,
)
from quiz_history import ordered_episode_records  # noqa: E402

DONE_STATES = {"sent", "scheduled", "sending"}


def _read_json(path: Path, fallback: Any) -> Any:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return fallback


def _load_episodes(root: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for path in sorted((root / "series").glob("*/ep*/episode.json")):
        episode = json.loads(path.read_text())
        if episode.get("format") != "quiz-v3":
            continue
        series = episode.get("series") or path.parent.parent.name
        episode_id = episode.get("id") or path.parent.name
        question_id = make_question_id(series, episode_id)
        stored_id = episode.get("question_id")
        if stored_id is not None and stored_id != question_id:
            raise ValueError(f"{path}: question_id {stored_id!r} does not match {question_id!r}")
        if question_id in seen_ids:
            raise ValueError(f"duplicate stable question ID: {question_id}")
        seen_ids.add(question_id)

        quiz = episode.get("quiz")
        if not isinstance(quiz, dict):
            raise ValueError(f"{path}: quiz must be an object")
        options = quiz.get("options")
        correct = quiz.get("correct")
        if (not isinstance(options, list) or len(options) not in (3, 4)
                or not all(isinstance(option, str) and option.strip() for option in options)):
            raise ValueError(f"{path}: v3 quiz options must be 3 or 4 non-empty strings")
        if type(correct) is not int or not 0 <= correct < len(options):
            raise ValueError(f"{path}: quiz.correct is outside quiz.options")
        if len({option.strip().casefold() for option in options}) != len(options):
            raise ValueError(f"{path}: quiz.options must be distinct")

        rows.append({
            "series": series,
            "episode_id": episode_id,
            "episode_key": path.parent.name,
            "question_id": question_id,
            "relative_path": path.parent.relative_to(root).as_posix(),
            "episode_dir": path.parent,
            "episode_json_path": path,
            "status": episode.get("status", "(missing)"),
            "number": episode.get("number", 0),
            "options": options,
            "source_correct": correct,
            "actual_letter": LETTERS[correct],
        })
    return rows


def _ordered_inventory(root: Path, episodes: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return published rows, ready rows, and all rows in accepted replay order."""
    by_path = {row["episode_json_path"].resolve(): row for row in episodes}
    ordered: list[dict[str, Any]] = []
    for record in ordered_episode_records(root):
        row = by_path.get(record["path"].resolve())
        if row is None:
            continue
        row["publish_timestamp"] = record["published_at"]
        row["ship_by"] = record["ship_by"]
        row["last_series_due_at"] = record["last_series_due_at"]
        ordered.append(row)

    if len(ordered) != len(episodes):
        missing = sorted(row["relative_path"] for row in episodes
                         if row["episode_json_path"].resolve() not in {r["episode_json_path"].resolve() for r in ordered})
        raise ValueError("quiz-history ordering omitted v3 episode(s): " + ", ".join(missing))
    other = [row for row in ordered if row["status"] not in ("published", "ready")]
    if other:
        details = ", ".join(f"{row['relative_path']} ({row['status']})" for row in other)
        raise ValueError("selected replay accepts only published and ready v3 episodes; found " + details)

    published = [row for row in ordered if row["status"] == "published"]
    ready = [row for row in ordered if row["status"] == "ready"]
    if len(published) + len(ready) != len(episodes):
        raise ValueError("published and ready v3 inventory rows are not a disjoint partition")
    for position, row in enumerate(published, 1):
        if not row.get("publish_timestamp"):
            raise ValueError(f"published episode lacks a YouTube publish timestamp in dispatch/ledger.json: {row['relative_path']}")
        row["publish_position"] = position
        row["sequence_position"] = position
    for position, row in enumerate(ready, 1):
        row["picker_position"] = position
        row["sequence_position"] = len(published) + position
    return published, ready, published + ready


def _current_inventory(root: Path, episodes: list[dict[str, Any]],
                       published: list[dict[str, Any]], ready: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    ledger = _read_json(root / "dispatch/ledger.json", {}).get("posts", [])
    if not isinstance(ledger, list):
        ledger = []
    done = {
        row.get("episode") for row in ledger
        if isinstance(row, dict) and row.get("state") in DONE_STATES
    }
    pending_rows = _read_json(root / "dispatch/pending.json", {}).get("rows", [])
    if not isinstance(pending_rows, list):
        pending_rows = []
    done.update(row.get("episode") for row in pending_rows if isinstance(row, dict))
    eligible = [row for row in ready if row["episode_key"] not in done]
    inventory = {
        "v3_episode_count": len(episodes),
        "status_counts": dict(sorted(collections.Counter(row["status"] for row in episodes).items())),
        "stored_option_counts": dict(sorted(collections.Counter(str(len(row["options"])) for row in episodes).items())),
        "published_count": len(published),
        "ready_status_backlog_rows": len(ready),
        "daily_picker_eligible_ready_rows": len(eligible),
        "pending_queue_rows": len(pending_rows),
    }
    return inventory, eligible


def _fit_options(row: dict[str, Any], count: int) -> tuple[list[str], int, bool]:
    """Fit a content record to an arm while keeping its semantic correct answer.

    Missing choices are synthetic placeholders; extra distractors are removed
    deterministically, never the correct answer. This allows the 4-choice arm
    to test position balance without pretending that a fourth real distractor
    exists.
    """
    if row["options"] is None:
        options = [f"Simulation correct answer {row['question_id']}"]
        options.extend(f"Simulation distractor {i}" for i in range(1, count))
        return options, 0, True

    options = list(row["options"])
    correct = row["source_correct"]
    synthetic = False
    if len(options) > count:
        candidates = [i for i in range(len(options)) if i != correct]
        candidates.sort(key=lambda i: (row["question_id"] + f"\0drop\0{i}"), reverse=True)
        removed = set(candidates[:len(options) - count])
        kept = [i for i in range(len(options)) if i not in removed]
        correct = kept.index(correct)
        options = [options[i] for i in kept]
    while len(options) < count:
        synthetic = True
        filler = f"__SIMULATION_ONLY_DISTRACTOR_{len(options) + 1}_{row['episode_id']}__"
        while any(filler.casefold() == old.casefold() for old in options):
            filler += "_"
        options.append(filler)
    return options, correct, synthetic


def _rolling_summary(letters: list[str], rows: list[dict[str, Any]], window: int,
                     max_share: float) -> dict[str, Any]:
    allowed_count = math.floor(window * max_share + 1e-12)
    windows = []
    for start in range(max(0, len(letters) - window + 1)):
        subset = letters[start:start + window]
        counts = collections.Counter(subset)
        peak = max(counts.values())
        windows.append((peak, start, counts))
    if not windows:
        return {
            "window_count": 0,
            "allowed_count": allowed_count,
            "max_count": 0,
            "max_share": 0.0,
            "passed": True,
            "worst_window": None,
        }
    peak, start, counts = max(windows, key=lambda item: (item[0], -item[1]))
    worst_rows = rows[start:start + window]
    return {
        "window_count": len(windows),
        "allowed_count": allowed_count,
        "max_count": peak,
        "max_share": peak / window,
        "passed": peak <= allowed_count,
        "worst_window": {
            "start_position_1_based": start + 1,
            "end_position_1_based": start + window,
            "first_question_id": worst_rows[0]["question_id"],
            "last_question_id": worst_rows[-1]["question_id"],
            "counts": {letter: counts.get(letter, 0) for letter in LETTERS},
        },
    }


def _simulate_arm(rows: list[dict[str, Any]], count: int, window: int,
                  max_share: float, initial_letters: list[str]) -> dict[str, Any]:
    prior = [letter for letter in initial_letters if isinstance(letter, str) and letter in LETTERS[:count]]
    initial_seed = list(prior)
    replay_rows = []
    for row in rows:
        options, source_correct, synthetic = _fit_options(row, count)
        target, counts_before = balanced_target_index(row["question_id"], count, prior)
        display, display_correct, record = build_answer_shuffle(
            row["question_id"], options, source_correct,
            target_index=target, balance_counts=counts_before,
        )
        if display[display_correct] != options[source_correct]:
            raise AssertionError(f"correct answer remapping failed for {row['question_id']}")
        simulated_episode = {
            "id": row["episode_id"],
            "series": row["series"],
            "question_id": row["question_id"],
            "format": "quiz-v3",
            "quiz": {
                "options": display,
                "correct": display_correct,
                "option_count": count,
                "option_shuffle": record,
            },
        }
        failures = validate_answer_shuffle(simulated_episode)
        if failures:
            raise AssertionError(f"simulated answer-order contract failed for {row['question_id']}: {failures}")
        letter = LETTERS[display_correct]
        prior.append(letter)
        replay_rows.append({
            **row,
            "simulated_letter": letter,
            "synthetic_choice_used": synthetic,
            "balance_counts_before": record["balance_counts_before"],
        })

    distribution = collections.Counter(row["simulated_letter"] for row in replay_rows)
    rolling = _rolling_summary([row["simulated_letter"] for row in replay_rows], replay_rows, window, max_share)
    return {
        "option_count": count,
        "episode_count": len(replay_rows),
        "initial_history_episode_count": len(initial_seed),
        "initial_history_distribution": {
            letter: collections.Counter(initial_seed).get(letter, 0) for letter in LETTERS[:count]
        },
        "initial_history_sequence": "".join(initial_seed),
        "balance_algorithm": BALANCE_ALGORITHM,
        "balance_lookback": BALANCE_LOOKBACK,
        "distribution": {letter: distribution.get(letter, 0) for letter in LETTERS[:count]},
        "letter_sequence": "".join(row["simulated_letter"] for row in replay_rows),
        "synthetic_choice_rows": sum(row["synthetic_choice_used"] for row in replay_rows),
        "rolling": rolling,
        "passed": rolling["passed"],
        "rows": replay_rows,
    }


def _distribution(rows: list[dict[str, Any]], key: str = "actual_letter") -> dict[str, int]:
    counts = collections.Counter(row[key] for row in rows if row.get(key) in LETTERS)
    return {letter: counts.get(letter, 0) for letter in LETTERS}


def run_simulation(root: Path = ROOT, window: int = 20,
                   max_share: float = 0.4) -> dict[str, Any]:
    if window < 1:
        raise ValueError("window must be at least 1")
    if not 0 < max_share <= 1:
        raise ValueError("max_share must be > 0 and <= 1")

    episodes = _load_episodes(root)
    published, ready, ordered = _ordered_inventory(root, episodes)
    inventory, eligible = _current_inventory(root, episodes, published, ready)
    if len({row["question_id"] for row in ordered}) != len(ordered):
        raise ValueError("the accepted replay order contains duplicate question IDs")

    published_seed = {
        count: [row["actual_letter"] for row in published if len(row["options"]) == count]
        for count in (3, 4)
    }
    primary_arms = {
        str(count): _simulate_arm(ready, count, window, max_share, published_seed[count])
        for count in (3, 4)
    }
    clean_start_3 = _simulate_arm(ready, 3, window, max_share, [])

    primary_rows_by_id = {
        str(count): {row["question_id"]: row for row in arm["rows"]}
        for count, arm in primary_arms.items()
    }
    clean3_by_id = {row["question_id"]: row for row in clean_start_3["rows"]}
    eligible_rank = {row["question_id"]: position for position, row in enumerate(eligible, 1)}

    sequence_rows: list[dict[str, Any]] = []
    for row in published:
        sequence_rows.append({
            "phase": "historical baseline",
            "sequence_position": row["sequence_position"],
            "forward_position": None,
            "eligible_rank": None,
            "question_id": row["question_id"],
            "series": row["series"],
            "episode_id": row["episode_id"],
            "status": row["status"],
            "publish_timestamp": row["publish_timestamp"],
            "ship_by": None,
            "currently_eligible": False,
            "stored_letter": row["actual_letter"],
            "seeded_3_choice_letter": None,
            "clean_3_choice_letter": None,
            "4_choice_letter": None,
        })
    for row in ready:
        qid = row["question_id"]
        primary3 = primary_rows_by_id["3"][qid]
        primary4 = primary_rows_by_id["4"][qid]
        clean3 = clean3_by_id[qid]
        sequence_rows.append({
            "phase": "forward acceptance",
            "sequence_position": row["sequence_position"],
            "forward_position": row["picker_position"],
            "eligible_rank": eligible_rank.get(qid),
            "question_id": qid,
            "series": row["series"],
            "episode_id": row["episode_id"],
            "status": row["status"],
            "publish_timestamp": None,
            "ship_by": row["ship_by"],
            "currently_eligible": qid in eligible_rank,
            "stored_letter": row["actual_letter"],
            "seeded_3_choice_letter": primary3["simulated_letter"],
            "clean_3_choice_letter": clean3["simulated_letter"],
            "4_choice_letter": primary4["simulated_letter"],
        })

    published_stored = _distribution(published)
    ready_stored = _distribution(ready)
    combined_stored = _distribution(ordered)
    report = {
        "window": window,
        "max_share": max_share,
        "inventory": inventory,
        "replay_episode_count": len(ordered),
        "sequence_policy": (
            "status=published v3 episodes by dispatch/ledger.json YouTube publish timestamp "
            "(published_at, then sent_at, then due_at), followed by every status=ready v3 episode "
            "in tools/daily_pick.py priority order: topic ship-by, latest scheduled/sent due_at for "
            "the series, episode number, then repository path."
        ),
        "historical_seed_by_option_count": {
            str(count): {
                "episode_count": len(published_seed[count]),
                "sequence": "".join(published_seed[count]),
                "distribution": {
                    letter: collections.Counter(published_seed[count]).get(letter, 0)
                    for letter in LETTERS[:count]
                },
            }
            for count in (3, 4)
        },
        "stored_positions": {
            "episode_count": len(ordered),
            "distribution": combined_stored,
            "historical_baseline": {
                "episode_count": len(published),
                "distribution": published_stored,
                "letter_sequence": "".join(row["actual_letter"] for row in published),
            },
            "ready_forward": {
                "episode_count": len(ready),
                "distribution": ready_stored,
                "letter_sequence": "".join(row["actual_letter"] for row in ready),
            },
        },
        "arms": primary_arms,
        "clean_start_sensitivity": {"3": clean_start_3},
        "sequence_rows": sequence_rows,
        "immediate_eligible_rows": [row for row in sequence_rows if row["currently_eligible"]],
        "ordered_question_ids": [row["question_id"] for row in sequence_rows],
    }
    return report


def _fmt_counts(counts: dict[str, int], include_zero: bool = False) -> str:
    return ", ".join(
        f"{letter}={count}" for letter, count in counts.items()
        if include_zero or count
    ) or "none"


def _rolling_text(rolling: dict[str, Any], window: int) -> str:
    worst = rolling["worst_window"]
    if not worst:
        return "no full rolling window"
    counts = {letter: value for letter, value in worst["counts"].items() if value}
    return (
        f"{rolling['max_count']}/{window} ({rolling['max_share']:.0%}), "
        f"positions {worst['start_position_1_based']}–{worst['end_position_1_based']} "
        f"({_fmt_counts(counts)})"
    )


def render_markdown(report: dict[str, Any], command: str = "python3 tools/simulate_answer_balance.py") -> str:
    inventory = report["inventory"]
    stored = report["stored_positions"]
    arms = report["arms"]
    sensitivity = report["clean_start_sensitivity"]["3"]
    window = report["window"]
    allowed = math.floor(window * report["max_share"] + 1e-12)
    sequence_rows = report["sequence_rows"]
    published = [row for row in sequence_rows if row["phase"] == "historical baseline"]
    ready = [row for row in sequence_rows if row["phase"] == "forward acceptance"]
    eligible = report["immediate_eligible_rows"]

    lines = [
        "# Correct-answer letter balance simulation",
        "",
        f"Reproduce from the repository root with `{command}`.",
        "",
        "## Inventory and replay order",
        "",
        f"- **Unique v3 episodes:** {report['replay_episode_count']} total: "
        f"{len(published)} published historical baseline + {len(ready)} ready forward acceptance rows.",
        f"- **Stored choices:** " + "; ".join(
            f"{count} choice(s) × {n}" for count, n in inventory["stored_option_counts"].items()
        ) + ".",
        f"- **Current ready eligibility:** {inventory['daily_picker_eligible_ready_rows']} of "
        f"{inventory['ready_status_backlog_rows']} ready rows pass the ledger/pending filter; "
        f"the pending queue contains {inventory['pending_queue_rows']} row(s). The eligible rows are a subset of the 65, not extra episodes.",
        f"- **Order:** {report['sequence_policy']}",
        "- Each v3 question ID appears once in the 77-row inventory. The 14 `config/calendar.json` prompts are excluded until they have episode IDs and option sets; no separate backlog manifest is used.",
        "",
        "### Published historical baseline",
        "",
        "These are fixed observed positions, not counterfactually reassigned.",
        "",
        "| Publish order | Publish timestamp (ledger) | Question ID | Stored letter |",
        "|---:|---|---|:---:|",
    ]
    for row in published:
        lines.append(
            f"| {row['sequence_position']} | {row['publish_timestamp']} | `{row['question_id']}` | {row['stored_letter']} |"
        )

    lines.extend([
        "",
        "### Ready forward acceptance sequence",
        "",
        "The ordered rows below are the exact 65-episode picker-priority sequence. The `eligible now` rank is a filtered view of this list; it does not add or replay an episode a second time.",
        "",
        "| Picker position | Question ID | Ship by | Eligible now | Stored | Seeded 3-choice | Clean 3-choice | 4-choice |",
        "|---:|---|---|---:|:---:|:---:|:---:|:---:|",
    ])
    for row in ready:
        eligible_label = str(row["eligible_rank"]) if row["eligible_rank"] is not None else "—"
        lines.append(
            f"| {row['forward_position']} | `{row['question_id']}` | {row['ship_by']} | {eligible_label} | "
            f"{row['stored_letter']} | {row['seeded_3_choice_letter']} | {row['clean_3_choice_letter']} | {row['4_choice_letter']} |"
        )

    lines.extend([
        "",
        "### Six currently eligible episodes (immediate picker window)",
        "",
        "This is the current ledger/pending-eligible subset, shown in picker priority. Each entry refers to its existing row above; the simulated letters are the same single-replay assignments, not a second run.",
        "",
        "| Eligible rank | Position in 65-row sequence | Ship by | Question ID | Stored | Seeded 3-choice | Clean 3-choice | 4-choice |",
        "|---:|---:|---|---|:---:|:---:|:---:|:---:|",
    ])
    for row in eligible:
        lines.append(
            f"| {row['eligible_rank']} | {row['forward_position']} | {row['ship_by']} | `{row['question_id']}` | "
            f"{row['stored_letter']} | {row['seeded_3_choice_letter']} | {row['clean_3_choice_letter']} | {row['4_choice_letter']} |"
        )
    if len(eligible) < window:
        lines.append("")
        lines.append(
            f"The immediate subset has {len(eligible)} rows, fewer than a full rolling-{window} window; "
            "the cap is evaluated across the full forward sequence, not on this subset alone."
        )

    lines.extend([
        "",
        "## Stored positions (unchanged repository data)",
        "",
        "| Portion | Episodes | Current correct-letter positions |",
        "|---|---:|---|",
        f"| Published historical baseline | {stored['historical_baseline']['episode_count']} | {_fmt_counts(stored['historical_baseline']['distribution'])} |",
        f"| Ready forward inventory | {stored['ready_forward']['episode_count']} | {_fmt_counts(stored['ready_forward']['distribution'])} |",
        f"| Combined unique inventory | {stored['episode_count']} | {_fmt_counts(stored['distribution'])} |",
        "",
        "## Rolling-window allocator and acceptance results",
        "",
        f"The allocator is `{BALANCE_ALGORITHM}`: for each option-count arm it selects the least-used correct letter in the most recent **{BALANCE_LOOKBACK}** valid same-count answers, with a question-ID SHA-256 tie-break. Older imbalance therefore decays instead of forcing a large catch-up run. The seeded primary uses the actual published history for matching option counts; the 4-choice arm starts clean because the historical baseline contains no four-choice episode.",
        "",
        f"Acceptance is checked on every full rolling-{window} window wholly within the 65-row forward sequence (cap **{allowed}/{window}**, {report['max_share']:.0%}). The fixed historical baseline is reported and seeds the allocator, but is not itself retested as a future acceptance window.",
        "",
        "| Primary arm | Matching published seed | Forward letter counts | Worst forward rolling window | Result |",
        "|---|---:|---|---|---|",
    ])
    for key in ("3", "4"):
        arm = arms[key]
        lines.append(
            f"| {key} choices | {arm['initial_history_episode_count']} | "
            f"{_fmt_counts(arm['distribution'], include_zero=True)} | "
            f"{_rolling_text(arm['rolling'], window)} | {'PASS' if arm['passed'] else 'FAIL'} |"
        )
    lines.extend([
        "",
        f"**Full forward windows checked:** {arms['3']['rolling']['window_count']} per primary arm. "
        f"The seeded 3-choice acceptance result is {'PASS' if arms['3']['passed'] else 'FAIL'}; "
        f"the clean-start 4-choice result is {'PASS' if arms['4']['passed'] else 'FAIL'}.",
        "",
        "### Clean-start sensitivity (3 choices only)",
        "",
        f"With no historical letters seeded, the 3-choice forward distribution is **{_fmt_counts(sensitivity['distribution'], include_zero=True)}**; "
        f"worst rolling window **{_rolling_text(sensitivity['rolling'], window)}** — "
        f"{'PASS' if sensitivity['passed'] else 'FAIL'}. This is sensitivity only, not the primary acceptance result.",
        "",
        "### Exact forward answer-letter sequences",
        "",
        f"- **3-choice, historically seeded (primary):** `{arms['3']['letter_sequence']}`",
        f"- **3-choice, clean-start sensitivity:** `{sensitivity['letter_sequence']}`",
        f"- **4-choice, clean start (primary):** `{arms['4']['letter_sequence']}`",
        "",
        "The four-choice arm uses a simulation-only fourth distractor where needed; this tests answer-letter placement, not distractor quality. No episode file is changed.",
        "",
        "## Experiment-plan gate status",
        "",
        "The experiment remains **documentation only**. Four-choice browser layout QA is recorded as passing in `docs/FOUR_CHOICE_BROWSER_QA.md`. The seeded rolling-20 simulation must pass, and orchestrator approval is still required before activation. This simulator does not activate an experiment, dispatch content, or publish anything.",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root (default: this checkout)")
    parser.add_argument("--window", type=int, default=20, help="rolling window length (default: 20)")
    parser.add_argument("--max-share", type=float, default=0.4, help="maximum permitted letter share (default: 0.4)")
    parser.add_argument("--report", type=Path, help="also write the Markdown report to this path")
    args = parser.parse_args()

    command_parts = ["python3", "tools/simulate_answer_balance.py"]
    if args.window != 20:
        command_parts += ["--window", str(args.window)]
    if args.max_share != 0.4:
        command_parts += ["--max-share", str(args.max_share)]
    command = " ".join(shlex.quote(part) for part in command_parts)

    try:
        report = run_simulation(args.root.resolve(), args.window, args.max_share)
        markdown = render_markdown(report, command)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    if args.report:
        destination = args.report if args.report.is_absolute() else args.root / args.report
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(markdown)
    print(markdown, end="")
    return 0 if all(arm["passed"] for arm in report["arms"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
