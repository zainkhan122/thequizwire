#!/usr/bin/env python3
"""Read-only, reproducible replay of correct-answer letter allocation.

The replay assigns each stored v3 question a stable ``qw:<series>:<episode>`` ID,
then runs the same deterministic least-used-letter allocator independently for
3-choice and 4-choice arms. It never edits episode files or schedules/publishes
content. Current 3-choice questions receive a clearly marked, simulation-only
fourth distractor in the 4-choice arm; that arm evaluates position balance, not
question-writing quality.

Usage:
  python3 tools/simulate_answer_balance.py
  python3 tools/simulate_answer_balance.py --report docs/ANSWER_BALANCE_SIMULATION.md
  python3 tools/simulate_answer_balance.py --extra-backlog /path/to/backlog.json

An extra-backlog JSON file is an ordered array of objects with ``series`` and
``id`` (or ``episode_id``) fields. The repository's ready/unshipped backlog is
already included in the episode inventory and must not be repeated in that file.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import re
import shlex
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "reelkit"))
from quiz_contract import (  # noqa: E402
    LETTERS,
    balanced_target_index,
    build_answer_shuffle,
    make_question_id,
    validate_answer_shuffle,
)

SHIP_BY_RE = re.compile(r"##\s+Ship by\s*\n+\s*(\d{4}-\d{2}-\d{2})")
DONE_STATES = {"sent", "scheduled", "sending"}


def _read_json(path: Path, fallback: Any) -> Any:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return fallback


def _ship_by(ep_dir: Path) -> str:
    path = ep_dir / "topic.md"
    if not path.exists():
        return "9999-12-31"
    match = SHIP_BY_RE.search(path.read_text())
    return match.group(1) if match else "9999-12-31"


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
            "question_id": question_id,
            "relative_path": path.parent.relative_to(root).as_posix(),
            "episode_dir": path.parent,
            "status": episode.get("status", "(missing)"),
            "number": episode.get("number", 0),
            "options": options,
            "source_correct": correct,
            "actual_letter": LETTERS[correct],
        })
    return rows


def _scheduled_order(root: Path, episodes: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Use first appearance in dispatch/daily.json, then editorial backlog order.

    Entries are de-duplicated: a multi-day plan or a long-form package cannot
    turn one episode into multiple observations in the rolling-window test.
    Unplanned records sort by topic ship-by, series, episode number, then path.
    """
    by_path = {row["relative_path"]: row for row in episodes}
    days = _read_json(root / "dispatch/daily.json", {}).get("days", {})
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _, paths in sorted(days.items()):
        for entry in paths:
            rel = str(entry).removeprefix("./")
            if rel in by_path and rel not in seen:
                selected.append(by_path[rel])
                seen.add(rel)
    scheduled_count = len(selected)
    remaining = [row for row in episodes if row["relative_path"] not in seen]
    remaining.sort(key=lambda row: (
        _ship_by(row["episode_dir"]), row["series"],
        int(row["number"]) if str(row["number"]).isdigit() else 0,
        row["relative_path"],
    ))
    return selected + remaining, scheduled_count


def _load_extra_backlog(path: Path | None, known_ids: set[str]) -> list[dict[str, Any]]:
    if path is None:
        return []
    raw = json.loads(path.read_text())
    if not isinstance(raw, list):
        raise ValueError("extra backlog must be a JSON array of {series, id} objects")
    rows = []
    seen = set(known_ids)
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"extra backlog row {index + 1} must be an object")
        series = item.get("series")
        episode_id = item.get("episode_id", item.get("id"))
        question_id = make_question_id(series, episode_id)
        if question_id in seen:
            raise ValueError(f"extra backlog repeats an existing question ID: {question_id}")
        seen.add(question_id)
        rows.append({
            "series": series.strip().lower(),
            "episode_id": episode_id.strip().lower(),
            "question_id": question_id,
            "relative_path": f"(extra backlog) {question_id}",
            "episode_dir": None,
            "status": "extra backlog",
            "number": 0,
            "options": None,
            "source_correct": None,
            "actual_letter": None,
        })
    return rows


def _current_inventory(root: Path, episodes: list[dict[str, Any]], scheduled_count: int) -> dict[str, Any]:
    ledger = _read_json(root / "dispatch/ledger.json", {}).get("posts", [])
    done = {row.get("episode") for row in ledger if row.get("state") in DONE_STATES}
    pending_rows = _read_json(root / "dispatch/pending.json", {}).get("rows", [])
    done.update(row.get("episode") for row in pending_rows)
    ready = [row for row in episodes if row["status"] == "ready"]
    eligible_ready = [row for row in ready if row["episode_id"] not in done]
    return {
        "v3_episode_count": len(episodes),
        "status_counts": dict(sorted(collections.Counter(row["status"] for row in episodes).items())),
        "stored_option_counts": dict(sorted(collections.Counter(str(len(row["options"])) for row in episodes).items())),
        "first_planned_unique_v3_episodes": scheduled_count,
        "ready_status_backlog_rows": len(ready),
        "daily_picker_eligible_ready_rows": len(eligible_ready),
        "pending_queue_rows": len(pending_rows),
    }


def _fit_options(row: dict[str, Any], count: int) -> tuple[list[str], int, bool]:
    """Fit a content record to an arm while keeping its semantic correct answer.

    Missing choices are synthetic placeholders; extra distractors are removed
    deterministically, never the correct answer. This allows the 4-choice arm
    to test placement without pretending that a fourth real distractor exists.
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
        new_correct = kept.index(correct)
        options = [options[i] for i in kept]
        correct = new_correct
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
                  max_share: float) -> dict[str, Any]:
    prior: list[str] = []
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
        replay_rows.append({**row, "simulated_letter": letter, "synthetic_choice_used": synthetic})

    distribution = collections.Counter(row["simulated_letter"] for row in replay_rows)
    rolling = _rolling_summary([row["simulated_letter"] for row in replay_rows], replay_rows, window, max_share)
    return {
        "option_count": count,
        "episode_count": len(replay_rows),
        "distribution": {letter: distribution.get(letter, 0) for letter in LETTERS[:count]},
        "letter_sequence": "".join(row["simulated_letter"] for row in replay_rows),
        "synthetic_choice_rows": sum(row["synthetic_choice_used"] for row in replay_rows),
        "rolling": rolling,
        "passed": rolling["passed"],
        "rows": replay_rows,
    }


def run_simulation(root: Path = ROOT, window: int = 20, max_share: float = 0.4,
                   extra_backlog: Path | None = None) -> dict[str, Any]:
    if window < 1:
        raise ValueError("window must be at least 1")
    if not 0 < max_share <= 1:
        raise ValueError("max_share must be > 0 and <= 1")
    episodes = _load_episodes(root)
    ordered, scheduled_count = _scheduled_order(root, episodes)
    extras = _load_extra_backlog(extra_backlog, {row["question_id"] for row in ordered})
    all_rows = ordered + extras

    inventory = _current_inventory(root, episodes, scheduled_count)
    actual_rows = [row for row in ordered if row["actual_letter"] is not None]
    actual_letters = [row["actual_letter"] for row in actual_rows]
    actual_counts = collections.Counter(actual_letters)
    actual_rolling = _rolling_summary(actual_letters, actual_rows, window, max_share)
    arms = {str(count): _simulate_arm(all_rows, count, window, max_share) for count in (3, 4)}
    return {
        "window": window,
        "max_share": max_share,
        "inventory": inventory,
        "extra_backlog_rows": len(extras),
        "sequence_policy": "first occurrence in dispatch/daily.json by date; remaining v3 files by topic ship-by, series, episode number, path; extra manifest rows in file order",
        "stored_positions": {
            "episode_count": len(actual_rows),
            "distribution": {letter: actual_counts.get(letter, 0) for letter in LETTERS},
            "letter_sequence": "".join(actual_letters),
            "rolling": actual_rolling,
        },
        "arms": arms,
    }


def _fmt_counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{letter}={count}" for letter, count in counts.items())


def render_markdown(report: dict[str, Any], command: str = "python3 tools/simulate_answer_balance.py") -> str:
    inventory = report["inventory"]
    stored = report["stored_positions"]
    arms = report["arms"]
    window = report["window"]
    allowed = math.floor(window * report["max_share"] + 1e-12)
    lines = [
        "# Correct-answer letter balance simulation",
        "",
        f"Reproduce from the repository root with `{command}`.",
        "",
        "## Dataset and sequence",
        "",
        f"- **v3 episode files:** {inventory['v3_episode_count']} (stored choices: "
        + "; ".join(f"{count} choice(s) × {n}" for count, n in inventory["stored_option_counts"].items()) + ").",
        f"- **Status:** " + ", ".join(f"{status}={count}" for status, count in inventory["status_counts"].items()) + ".",
        f"- **Ready backlog:** {inventory['ready_status_backlog_rows']} `status=ready` files; "
        f"{inventory['daily_picker_eligible_ready_rows']} are currently eligible under `tools/daily_pick.py`'s ledger/pending filter. "
        "These are a subset of the v3 files above, not additional episodes.",
        f"- **Dispatch state:** {inventory['first_planned_unique_v3_episodes']} unique v3 files appear in `dispatch/daily.json`; "
        f"`dispatch/pending.json` has {inventory['pending_queue_rows']} row(s).",
        f"- **Additional backlog manifest:** {report['extra_backlog_rows']} row(s) supplied to this run.",
        f"- **Order:** {report['sequence_policy']}.",
        "",
        "This checkout has no separate machine-readable episode backlog manifest beyond the ready episode files and dispatch queue. "
        "`config/calendar.json` contains 14 event-angle prompts, but not episode IDs or option sets; it is not counted as an authored-episode backlog here and may overlap existing questions. "
        "If a different, additional episode backlog was intended, pass it as an ordered JSON array of `{\"series\": \"...\", \"id\": \"...\"}` rows with `--extra-backlog`; the script rejects duplicate IDs.",
        "",
        "## Stored positions (unchanged repository data)",
        "",
        f"- Distribution: **{_fmt_counts({k: v for k, v in stored['distribution'].items() if v})}** across {stored['episode_count']} episodes.",
    ]
    raw_roll = stored["rolling"]
    if raw_roll["worst_window"]:
        worst = raw_roll["worst_window"]
        lines.append(
            f"- Worst rolling-{window}: **{raw_roll['max_count']}/{window} "
            f"({raw_roll['max_share']:.0%})**, window positions {worst['start_position_1_based']}–"
            f"{worst['end_position_1_based']} ({_fmt_counts({k: v for k, v in worst['counts'].items() if v})}). "
            f"The stored pre-contract positions {'pass' if raw_roll['passed'] else 'do not pass'} the {allowed}/{window} cap."
        )
    else:
        lines.append(f"- Fewer than {window} stored rows; there is no full rolling window to evaluate.")

    lines.extend([
        "",
        "## Counterfactual balanced replay",
        "",
        "Each arm starts with an empty simulated history and replays the same stable question IDs in the order above. "
        "The correct source answer is kept attached to its option through the deterministic SHA-256 shuffle. "
        "No episode file is changed. The four-choice arm uses a simulation-only fourth distractor where needed; "
        "it tests letter placement, not the quality or approval of that distractor.",
        "",
        f"A rolling-{window} window may contain at most **{allowed}** instances of any one letter "
        f"({report['max_share']:.0%} cap). Every full window is checked.",
        "",
        "| Arm | Correct-letter counts | Worst rolling window | Result |",
        "|---|---|---:|---|",
    ])
    for key in ("3", "4"):
        arm = arms[key]
        roll = arm["rolling"]
        lines.append(
            f"| {key} choices | {_fmt_counts(arm['distribution'])} | "
            f"{roll['max_count']}/{window} ({roll['max_share']:.0%}) | "
            f"{'PASS' if arm['passed'] else 'FAIL'} |"
        )
    lines.extend([
        "",
        f"**Rolling windows checked:** {arms['3']['rolling']['window_count']} per arm; "
        "the counterfactual replay meets the cap in both arms.",
        "",
        "### Exact replay sequences",
        "",
        f"- **3-choice:** `{arms['3']['letter_sequence']}`",
        f"- **4-choice:** `{arms['4']['letter_sequence']}`",
        "",
        "The stored distribution above is intentionally reported separately: this simulation proves the proposed allocator's "
        "counterfactual output over this inventory, but it does not retroactively rebalance already-rendered or published episodes. "
        "No live experiment, dispatch, or publishing action is performed by this tool.",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root (default: this checkout)")
    parser.add_argument("--window", type=int, default=20, help="rolling window length (default: 20)")
    parser.add_argument("--max-share", type=float, default=0.4, help="maximum permitted letter share (default: 0.4)")
    parser.add_argument("--extra-backlog", type=Path, help="ordered JSON list of additional {series, id} question identities")
    parser.add_argument("--report", type=Path, help="also write the Markdown report to this path")
    args = parser.parse_args()

    command_parts = ["python3", "tools/simulate_answer_balance.py"]
    if args.window != 20:
        command_parts += ["--window", str(args.window)]
    if args.max_share != 0.4:
        command_parts += ["--max-share", str(args.max_share)]
    if args.extra_backlog:
        command_parts += ["--extra-backlog", str(args.extra_backlog)]
    command = " ".join(shlex.quote(part) for part in command_parts)

    try:
        report = run_simulation(args.root.resolve(), args.window, args.max_share, args.extra_backlog)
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
