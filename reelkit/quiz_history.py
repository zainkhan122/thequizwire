#!/usr/bin/env python3
"""Deterministic repository ordering for quiz answer-balance history.

Order published episodes by their YouTube publish timestamp, followed by ready
backlog episodes in the priority order used by tools/daily_pick.py. Other episode
statuses are appended by stable repository path. This helper is read-only.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SHIP_BY_RE = re.compile(r"##\s+Ship by\s*\n+\s*(\d{4}-\d{2}-\d{2})")


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _ship_by(episode_dir: Path) -> str:
    topic_path = episode_dir / "topic.md"
    try:
        text = topic_path.read_text()
    except OSError:
        return "9999-12-31"
    match = SHIP_BY_RE.search(text)
    return match.group(1) if match else "9999-12-31"


def _number(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _publish_timestamp(post: dict[str, Any]) -> str | None:
    for key in ("published_at", "sent_at", "due_at"):
        value = post.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def ordered_episode_records(root: Path) -> list[dict[str, Any]]:
    """Return all episode records in published-then-picker priority order.

    The ``data`` field is an empty dict for unreadable or malformed episode JSON
    so callers that audit history can safely skip it, matching the scaffold's
    previous best-effort behavior. ``published_at`` is populated from the first
    YouTube ``sent`` row for published episodes, preferring the explicit publish
    timestamp and then falling back to sent/due timestamps.
    """
    root = Path(root).resolve()
    paths = sorted((root / "series").glob("*/ep*/episode.json"))
    records: list[dict[str, Any]] = []
    series_by_episode: dict[str, str] = {}
    for path in paths:
        data = _load_json(path)
        folder_series = path.parent.parent.name
        episode_key = path.parent.name
        series_by_episode.setdefault(episode_key, folder_series)
        records.append({
            "path": path,
            "relative_path": path.parent.relative_to(root).as_posix(),
            "episode_key": episode_key,
            "folder_series": folder_series,
            "series": data.get("series") or folder_series,
            "status": data.get("status"),
            "number": data.get("number", 0),
            "data": data,
            "ship_by": _ship_by(path.parent),
            "published_at": None,
            "publish_ledger_index": None,
            "last_series_due_at": "",
        })

    by_episode_key = {record["episode_key"]: record for record in records}
    ledger_path = root / "dispatch/ledger.json"
    ledger = _load_json(ledger_path).get("posts", [])
    if not isinstance(ledger, list):
        ledger = []

    latest_due_by_series: dict[str, str] = {}
    for post in ledger:
        if not isinstance(post, dict):
            continue
        if post.get("state") not in ("scheduled", "sent") or not post.get("due_at"):
            continue
        series = series_by_episode.get(post.get("episode"))
        if series:
            latest_due_by_series[series] = max(latest_due_by_series.get(series, ""), str(post["due_at"]))

    published_keys = {
        record["episode_key"] for record in records if record["status"] == "published"
    }
    publish_events: dict[str, tuple[str, int]] = {}
    for ledger_index, post in enumerate(ledger):
        if not isinstance(post, dict) or post.get("platform") != "youtube" or post.get("state") != "sent":
            continue
        episode_key = post.get("episode")
        if episode_key not in published_keys:
            continue
        timestamp = _publish_timestamp(post)
        if timestamp is None:
            continue
        candidate = (timestamp, ledger_index)
        if episode_key not in publish_events or candidate < publish_events[episode_key]:
            publish_events[episode_key] = candidate

    for record in records:
        key = record["episode_key"]
        if key in publish_events:
            record["published_at"], record["publish_ledger_index"] = publish_events[key]
        record["last_series_due_at"] = latest_due_by_series.get(record["folder_series"], "")

    published = [record for record in records if record["status"] == "published"]
    published.sort(key=lambda record: (
        record["published_at"] is None,
        record["published_at"] or "",
        record["publish_ledger_index"] if record["publish_ledger_index"] is not None else 2**63,
        record["relative_path"],
    ))

    ready = [record for record in records if record["status"] == "ready"]
    # daily_pick.py sorts a path-sorted candidate list by (ship_by, most recent
    # scheduled/sent series due_at, episode number); path is the stable tie-break.
    ready.sort(key=lambda record: (
        record["ship_by"], record["last_series_due_at"],
        _number(record["number"]), record["relative_path"],
    ))

    other = [record for record in records if record["status"] not in ("published", "ready")]
    other.sort(key=lambda record: record["relative_path"])
    return published + ready + other


def ordered_episode_paths(root: Path) -> list[Path]:
    """Convenience wrapper returning only paths in answer-history order."""
    return [record["path"] for record in ordered_episode_records(root)]
