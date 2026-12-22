"""Offline tests for GA4 UTM preparation and experiment-ledger rollups."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "reelkit"))
sys.path.insert(0, str(ROOT / "tools"))
import experiment_tracking as ET
import stats


CONFIG = {
    "buffer": {"scheduling": {"audience_tz": "America/New_York"}},
    "measurement": {
        "analytics": "GA4", "scope": "social_only", "primary_metric": "platform_views",
        "landing_url": "https://thequizwire.com/", "link_placement": "none",
        "utm_template": {
            "source": "{platform}", "medium": "organic_social", "campaign": "{experiment_id}",
            "campaign_fallback": "thequizwire-organic", "content": "{episode_slug}-{arm_or_variant}",
            "term": "{series}", "id": "{experiment_id}",
        },
    },
}


def test_prepares_ga4_utm_and_records_no_link_placement():
    episode = {
        "id": "ep01-example", "series": "geo-blitz", "quiz": {"options": ["a", "b", "c", "d"]},
        "experiment": {"id": "answer-balance-2027-01", "arm": "treatment", "variant": "4-choice"},
    }
    m = ET.build_measurement(CONFIG, episode, "youtube", "2027-01-15T00:00:00Z")
    assert m["analytics"] == "GA4" and m["scope"] == "social_only"
    assert m["experiment_id"] == "answer-balance-2027-01" and m["experiment_arm"] == "treatment"
    assert m["quiz_option_count"] == 4 and m["assignment_status"] == "assigned"
    assert m["scheduled_slot"]["local_hour"] == 19 and m["scheduled_slot"]["timezone"] == "America/New_York"
    assert m["utm"]["status"] == "not_placed" and m["utm"]["placement"] == "none"
    from urllib.parse import parse_qs, urlsplit
    q = parse_qs(urlsplit(m["utm"]["url"]).query)
    assert q == {
        "utm_source": ["youtube"], "utm_medium": ["organic_social"],
        "utm_campaign": ["answer-balance-2027-01"], "utm_content": ["ep01-example-treatment"],
        "utm_term": ["geo-blitz"], "utm_id": ["answer-balance-2027-01"],
    }


def test_unassigned_post_gets_descriptive_variant_but_not_an_experiment():
    m = ET.build_measurement(CONFIG, {"id": "ep02-example", "series": "wild-files", "quiz": {"options": ["a", "b", "c"]}}, "instagram")
    assert m["experiment_id"] is None and m["experiment_arm"] is None
    assert m["experiment_variant"] == "3-choice" and m["assignment_status"] == "unassigned"
    assert m["utm"]["utm_campaign"] == "thequizwire-organic"
    assert "utm_id" not in m["utm"]
    assert m["utm"]["status"] == "not_placed"


def test_experiment_rollup_counts_assigned_posts_without_a_snapshot():
    measurement = {"experiment_id": "ab-01", "experiment_arm": "control", "experiment_variant": "3-choice", "quiz_option_count": 3}
    posts = [
        {"post_id": "p1", "platform": "youtube", "measurement": measurement},
        {"post_id": "p2", "platform": "youtube", "measurement": measurement},
        {"post_id": "p3", "platform": "youtube", "measurement": {"experiment_id": None, "experiment_arm": None}},
    ]
    rows = [{"post_id": "p1", "platform": "youtube", "metric": "views", "score": 100,
             "first24": 40, "d24": 20, "d7": 80, "reactions": 8, "comments": 2, "shares": 1, "saves": 0}]
    result = stats.experiment_rollups(posts, rows)["ab-01"]["arms"]["control"]
    channel = result["channels"]["youtube"]
    assert result["variant"] == "3-choice" and result["quiz_option_count"] == 3
    assert channel["assigned_posts"] == 2 and channel["posts_with_metrics"] == 1
    assert channel["metrics"]["views"]["median_score"] == 100
    assert channel["metrics"]["views"]["median_first24"] == 40
    assert channel["metrics"]["views"]["median_d24"] == 20
    assert channel["median_comments"] == 2 and channel["median_reactions"] == 8


if __name__ == "__main__":
    test_prepares_ga4_utm_and_records_no_link_placement()
    test_unassigned_post_gets_descriptive_variant_but_not_an_experiment()
    test_experiment_rollup_counts_assigned_posts_without_a_snapshot()
    print("experiment measurement tests: 3 passed")
