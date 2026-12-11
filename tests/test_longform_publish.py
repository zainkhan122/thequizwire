import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import reelkit.longform_publish as lp


def _buffer_fixture(monkeypatch, counts):
    channels = {name: {"enabled": True, "buffer_id": f"id-{name}", "account": "A", "organization_id": "O"}
                for name in ("youtube", "facebook", "instagram", "twitter", "threads")}
    calls = []

    class FakeClient:
        def __init__(self, config, account):
            pass

        def posts(self, org, ids, statuses, **kwargs):
            calls.append(tuple(ids))
            rows = []
            for channel in ids:
                name = next(p for p, config in channels.items() if config["buffer_id"] == channel)
                rows.extend({"channelId": channel} for _ in range(counts[name]))
            return rows, True

    monkeypatch.setattr(lp.B, "cfg", lambda: {"buffer": {"channels": channels, "queue_limit_per_channel": 10}})
    monkeypatch.setattr(lp.B, "chan_cfg", lambda c, p: c["buffer"]["channels"][p])
    monkeypatch.setattr(lp.B, "account_of", lambda c, p: "A")
    monkeypatch.setattr(lp.B, "groups", lambda c, want: {("A", "O"): [(p, channels[p]["buffer_id"]) for p in want]})
    monkeypatch.setattr(lp.B, "token", lambda *a, **k: "test-token")
    monkeypatch.setattr(lp.B, "blocked", lambda account: None)
    monkeypatch.setattr(lp.B, "Client", FakeClient)
    return calls


def test_queue_preflight_counts_only_selected_channels(monkeypatch, capsys):
    counts = {"youtube": 0, "facebook": 1, "instagram": 6, "twitter": 10, "threads": 10}
    calls = _buffer_fixture(monkeypatch, counts)
    lp.queue_preflight("wild-files-vol-1", ["youtube", "facebook", "instagram"], {"posts": []})
    assert set(calls[0]) == {"id-youtube", "id-facebook", "id-instagram"}
    output = capsys.readouterr().out
    assert "instagram: 6 queued + 1 new = 7/10" in output
    assert "twitter" not in output and "threads" not in output


def test_queue_preflight_fails_at_ten_and_preserves_one_slot(monkeypatch):
    counts = {"youtube": 0, "facebook": 1, "instagram": 9, "twitter": 0, "threads": 0}
    _buffer_fixture(monkeypatch, counts)
    with pytest.raises(SystemExit, match="instagram would have 10/10.*one free slot"):
        lp.queue_preflight("wild-files-vol-1", ["youtube", "facebook", "instagram"], {"posts": []})


def test_buffer_media_probe_uses_a_draft_and_deletes_it(monkeypatch):
    channels = {"instagram": {"enabled": True, "buffer_id": "ig-id", "account": "A", "organization_id": "O"}}
    observed = {}

    class FakeClient:
        def __init__(self, config, account):
            pass

        def create(self, payload):
            observed["payload"] = payload
            return {"id": "temporary-draft", "status": "draft"}

        def delete(self, post_id):
            observed["deleted"] = post_id
            return True

    monkeypatch.setattr(lp.B, "cfg", lambda: {"buffer": {"channels": channels}})
    monkeypatch.setattr(lp.B, "chan_cfg", lambda c, p: c["buffer"]["channels"][p])
    monkeypatch.setattr(lp.B, "account_of", lambda c, p: "A")
    monkeypatch.setattr(lp.B, "token", lambda *a, **k: "test-token")
    monkeypatch.setattr(lp.B, "blocked", lambda account: None)
    monkeypatch.setattr(lp.B, "Client", FakeClient)
    lp.buffer_draft_probe("wild-files-vol-1", "instagram", "https://github.com/zainkhan122/thequizwire-media/releases/download/tag/video.mp4")
    assert observed["payload"]["saveToDraft"] is True
    assert observed["payload"]["metadata"]["instagram"]["type"] == "reel"
    assert observed["deleted"] == "temporary-draft"


def test_release_digest_changes_when_file_content_changes(tmp_path):
    p = tmp_path / "x.social.mp4"
    p.write_bytes(b"one")
    first = lp.release_digest([p])
    p.write_bytes(b"two")
    assert lp.release_digest([p]) != first


def test_media_release_prune_uses_sent_plus_retention(monkeypatch, tmp_path):
    import reelkit.mediahost as mh

    now = datetime.now(timezone.utc)
    sent_at = (now - timedelta(days=3)).isoformat()
    index = {"version": 1, "files": {}, "release_assets": {"tag/video.mp4": {
        "url": "https://github.com/o/r/releases/download/tag/video.mp4", "release_tag": "tag", "asset_name": "video.mp4",
        "release_id": 1, "asset_id": 2, "pushed_at": (now - timedelta(days=4)).isoformat(), "size": 10
    }}}
    ledger = {"posts": [{"media_url": "https://github.com/o/r/releases/download/tag/video.mp4", "state": "sent", "sent_at": sent_at}]}
    path = tmp_path / "ledger.json"; path.write_text(json.dumps(ledger))
    deleted = []; saved = []
    monkeypatch.setattr(mh, "LEDGER", path)
    monkeypatch.setattr(mh, "CFG", {"repo": "o/r", "retention_days_after_sent": 2})
    monkeypatch.setattr(mh, "load_index", lambda: (index, "sha"))
    monkeypatch.setattr(mh, "_delete_release_asset", lambda entry: deleted.append(entry["asset_id"]) or True)
    monkeypatch.setattr(mh, "save_index", lambda idx, sha, message, removals=None: saved.append((idx, removals)))
    mh.cmd_prune(SimpleNamespace(apply=True))
    assert deleted == [2]
    assert not index["release_assets"]
    assert saved and saved[0][1]["release_assets"] == ["tag/video.mp4"]


def _write_longform_spec(root, slug, series, episodes):
    path = root / "longform" / f"{slug}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"slug": slug, "series": series, "episodes": episodes}))


def test_longform_dedupe_requires_next_category_after_wild_files(tmp_path, monkeypatch, capsys):
    _write_longform_spec(tmp_path, "geo-blitz-vol-1", "geo-blitz", ["series/geo-blitz/ep1"])
    _write_longform_spec(tmp_path, "wild-files-vol-1", "wild-files", ["series/wild-files/ep1"])
    monkeypatch.setattr(lp, "ROOT", tmp_path)
    sports = {"slug": "sports-sprint-vol-1", "series": "sports-sprint", "episodes": ["series/sports-sprint/ep12", "series/sports-sprint/ep13"]}
    ledger = {"posts": [
        {"kind": "longform", "episode": "geo-blitz-vol-1", "platform": "youtube", "state": "scheduled", "due_at": "2026-12-02T00:00:00Z"},
        {"kind": "longform", "episode": "wild-files-vol-1", "platform": "youtube", "state": "scheduled", "due_at": "2026-12-14T00:00:00Z"},
        {"kind": "longform", "episode": "wild-files-vol-1", "platform": "instagram", "state": "sent", "due_at": "2026-12-14T01:00:00Z"},
    ]}
    lp.longform_dedupe_preflight("sports-sprint-vol-1", sports, ledger)
    assert "sports-sprint is next" in capsys.readouterr().out
    geo = {"slug": "geo-blitz-vol-2", "series": "geo-blitz", "episodes": ["series/geo-blitz/ep2"]}
    with pytest.raises(SystemExit, match="next weekly category after wild-files.*is sports-sprint, not geo-blitz"):
        lp.longform_dedupe_preflight("geo-blitz-vol-2", geo, ledger)


def test_longform_dedupe_rejects_reused_source_episode(tmp_path, monkeypatch):
    _write_longform_spec(tmp_path, "sports-sprint-vol-1", "sports-sprint", ["series/sports-sprint/ep12"])
    monkeypatch.setattr(lp, "ROOT", tmp_path)
    current = {"slug": "sports-sprint-vol-2", "series": "sports-sprint", "episodes": ["series/sports-sprint/ep12", "series/sports-sprint/ep13"]}
    ledger = {"posts": [{"kind": "longform", "episode": "sports-sprint-vol-1", "platform": "youtube", "state": "sent",
                         "due_at": "2026-12-20T00:00:00Z"}]}
    with pytest.raises(SystemExit, match="reuses source episode.*sports-sprint-vol-1.*ep12"):
        lp.longform_dedupe_preflight("sports-sprint-vol-2", current, ledger)


@pytest.mark.parametrize("state", ["scheduled", "sending", "sent", "published"])
def test_longform_dedupe_fails_closed_for_same_slug_in_ledger(tmp_path, monkeypatch, state):
    slug = "wild-files-vol-1"
    spec = {"slug": slug, "series": "wild-files", "episodes": ["series/wild-files/ep10"]}
    monkeypatch.setattr(lp, "ROOT", tmp_path)
    # Legacy rows without kind metadata must also trip the slug-level guard.
    ledger = {"posts": [{"episode": slug, "platform": "youtube", "state": state, "due_at": "2026-12-14T00:00:00Z"}]}
    with pytest.raises(SystemExit, match="duplicate guard: wild-files-vol-1 already has scheduled/published ledger row"):
        lp.longform_dedupe_preflight(slug, spec, ledger)


def _compilation_release(tag):
    return {"tag_name": tag, "draft": False, "prerelease": False,
            "assets": [{"name": "manifest.json"}, {"name": "chapters.txt"}, {"name": "compiled.mp4"}]}


def _release_manifest(slug, episodes):
    return {"slug": slug, "sources": [{"episode": episode} for episode in episodes]}


def test_release_dedupe_accepts_exact_target_and_rejects_overlap(monkeypatch):
    slug = "sports-sprint-vol-1"
    target_tag = f"longform-{slug}"
    spec = {"slug": slug, "series": "sports-sprint", "episodes": ["series/sports-sprint/ep13", "series/sports-sprint/ep14"]}
    target = _compilation_release(target_tag)
    old = _compilation_release("longform-wild-files-vol-1")
    releases = [target, old]
    manifests = {
        target_tag: _release_manifest(slug, spec["episodes"]),
        old["tag_name"]: _release_manifest("wild-files-vol-1", ["series/wild-files/ep10"]),
    }
    monkeypatch.setattr(lp, "list_github_releases", lambda: releases)
    monkeypatch.setattr(lp, "release_manifest", lambda rel: manifests[rel["tag_name"]])
    lp.longform_release_dedupe_preflight(slug, spec, target_tag)

    repeated = _compilation_release("longform-sports-sprint-vol-2")
    releases.append(repeated)
    manifests[repeated["tag_name"]] = _release_manifest("sports-sprint-vol-2", ["series/sports-sprint/ep14"])
    with pytest.raises(SystemExit, match="reuses source episode.*release longform-sports-sprint-vol-2.*ep14"):
        lp.longform_release_dedupe_preflight(slug, spec, target_tag)


def test_release_dedupe_rejects_duplicate_compilation_slug(monkeypatch):
    slug = "sports-sprint-vol-1"; target_tag = f"longform-{slug}"
    spec = {"slug": slug, "series": "sports-sprint", "episodes": ["series/sports-sprint/ep13"]}
    target = _compilation_release(target_tag); duplicate = _compilation_release("longform-sports-sprint-vol-1-rebuild")
    releases = [target, duplicate]
    manifests = {
        target_tag: _release_manifest(slug, spec["episodes"]),
        duplicate["tag_name"]: _release_manifest(slug, spec["episodes"]),
    }
    monkeypatch.setattr(lp, "list_github_releases", lambda: releases)
    monkeypatch.setattr(lp, "release_manifest", lambda rel: manifests[rel["tag_name"]])
    with pytest.raises(SystemExit, match="duplicate compilation slug sports-sprint-vol-1.*longform-sports-sprint-vol-1-rebuild"):
        lp.longform_release_dedupe_preflight(slug, spec, target_tag)


def test_release_dedupe_fails_closed_if_target_release_missing(monkeypatch):
    monkeypatch.setattr(lp, "list_github_releases", lambda: [_compilation_release("longform-wild-files-vol-1")])
    monkeypatch.setattr(lp, "release_manifest", lambda rel: _release_manifest("wild-files-vol-1", ["series/wild-files/ep10"]))
    spec = {"slug": "sports-sprint-vol-1", "series": "sports-sprint", "episodes": ["series/sports-sprint/ep13"]}
    with pytest.raises(SystemExit, match="expected compilation release longform-sports-sprint-vol-1 was not found"):
        lp.longform_release_dedupe_preflight("sports-sprint-vol-1", spec, "longform-sports-sprint-vol-1")
