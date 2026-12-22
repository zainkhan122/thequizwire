"""Experiment/attribution metadata for the publishing ledger. UTM URLs are prepared only; post copy is never changed here."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo


def slug(value):
    return re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")


def _expand(template, values):
    try:
        return str(template).format_map({k: v or "" for k, v in values.items()}).strip()
    except (KeyError, ValueError) as exc:
        raise ValueError(f"invalid UTM template {template!r}: {exc}") from exc


def _url_with_params(base, params):
    parts = urlsplit(str(base or ""))
    if parts.scheme != "https" or not parts.netloc:
        raise ValueError("measurement.landing_url must be an absolute HTTPS URL")
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({k: str(v) for k, v in params.items() if v not in (None, "")})
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", urlencode(query), parts.fragment))


def _slot(when, timezone_name):
    if not when:
        return None
    dt = datetime.fromisoformat(str(when).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(ZoneInfo(timezone_name))
    return {
        "scheduled_at_utc": dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "timezone": timezone_name,
        "local_datetime": local.isoformat(timespec="minutes"),
        "local_hour": local.hour,
        "local_weekday": local.strftime("%a"),
    }


def build_measurement(config, episode, platform, scheduled_at=None):
    """Return ledger-safe assignment, slot, and GA4 UTM data for one post; never modifies payload/copy."""
    settings = config.get("measurement", {})
    experiment = episode.get("experiment") if isinstance(episode.get("experiment"), dict) else {}
    quiz = episode.get("quiz") if isinstance(episode.get("quiz"), dict) else {}
    options = quiz.get("options") if isinstance(quiz.get("options"), list) else []
    option_count = quiz.get("option_count") or len(options) or None
    try:
        option_count = int(option_count) if option_count is not None else None
    except (TypeError, ValueError):
        option_count = None

    experiment_id = slug(experiment.get("id")) or None
    arm = slug(experiment.get("arm")) or None
    variant = slug(experiment.get("variant")) or (f"{option_count}-choice" if option_count else None)
    episode_slug = slug(episode.get("id") or episode.get("episode") or "unknown-episode")
    series = slug(episode.get("series") or "")
    values = {
        "platform": slug(platform),
        "experiment_id": experiment_id or "",
        "episode_slug": episode_slug,
        "arm_or_variant": arm or variant or "unassigned",
        "series": series,
    }
    template = settings.get("utm_template", {})
    campaign = slug(_expand(template.get("campaign", "{experiment_id}"), values))
    if not campaign:
        campaign = slug(template.get("campaign_fallback", "thequizwire-organic"))
    params = {
        "utm_source": slug(_expand(template.get("source", "{platform}"), values)),
        "utm_medium": str(template.get("medium", "organic_social")).strip().lower(),
        "utm_campaign": campaign,
        "utm_content": slug(_expand(template.get("content", "{episode_slug}-{arm_or_variant}"), values)),
        "utm_term": slug(_expand(template.get("term", "{series}"), values)),
    }
    if experiment_id:
        params["utm_id"] = slug(_expand(template.get("id", "{experiment_id}"), values)) or experiment_id
    landing_url = settings.get("landing_url", "https://thequizwire.com/")
    utm_url = _url_with_params(landing_url, params)
    audience_tz = config.get("buffer", {}).get("scheduling", {}).get("audience_tz", "UTC")
    return {
        "schema_version": 1,
        "analytics": settings.get("analytics", "GA4"),
        "scope": settings.get("scope", "social_only"),
        "primary_metric": settings.get("primary_metric", "platform_views"),
        "experiment_id": experiment_id,
        "experiment_arm": arm,
        "experiment_variant": variant,
        "quiz_option_count": option_count,
        "assignment_status": "assigned" if experiment_id and arm else "unassigned",
        "assignment_source": "episode.json" if experiment_id or arm else None,
        "scheduled_slot": _slot(scheduled_at, audience_tz),
        "utm": {
            **params,
            "landing_url": landing_url,
            "url": utm_url,
            "placement": settings.get("link_placement", "none"),
            "status": "not_placed",
        },
    }


def ledger_measurement(config, episode_dir, episode_id, platform, scheduled_at=None):
    """Load optional episode experiment assignment and build one measurement record."""
    episode = {"id": episode_id}
    path = Path(episode_dir) / "episode.json" if episode_dir else None
    if path and path.is_file():
        try:
            episode = json.loads(path.read_text())
        except (OSError, ValueError):
            episode = {"id": episode_id}
    episode.setdefault("id", episode_id)
    return build_measurement(config, episode, platform, scheduled_at)
