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
