"""reelkit/longform.py — cards, chapters/timecodes and spec generation (no ffmpeg; the concat path is exercised by longform.yml)."""
import json, subprocess, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "reelkit"))
import longform as L


def test_mmss():
    assert L.mmss(0) == "00:00" and L.mmss(61.4) == "01:01" and L.mmss(3600) == "1:00:00"


def test_cards_render(tmp_path):
    ch, reg = L.registry(); s = reg["geo-blitz"]
    L.card_intro(tmp_path / "i.jpg", s, "Can you beat this geography quiz? Eleven questions most people get wrong", 11, ch)
    L.card_bumper(tmp_path / "b.jpg", s, 3, 11, "HARD")
    L.card_outro(tmp_path / "o.jpg", s, 11, ch)
    L.thumbnail(tmp_path / "t.jpg", s, "Can you beat this geography quiz?", 11, None)
    from PIL import Image
    assert Image.open(tmp_path / "i.jpg").size == (1920, 1080) and Image.open(tmp_path / "t.jpg").size == (1280, 720)


def test_spec_from_daily(tmp_path):
    r = subprocess.run([sys.executable, "reelkit/longform.py", "spec", "x", "--series", "geo-blitz", "series/geo-blitz/ep32-eight-thousanders-nepal",
                        "--tag", "ep32-eight-thousanders-nepal=wide-test-4"], cwd=REPO, capture_output=True, text=True)
    spec = json.loads(r.stdout)
    assert spec["source"]["tags"]["ep32-eight-thousanders-nepal"] == "wide-test-4" and spec["episodes"] == ["series/geo-blitz/ep32-eight-thousanders-nepal"]


def test_spec_refuses_mixed_series():
    r = subprocess.run([sys.executable, "reelkit/longform.py", "spec", "x", "--series", "geo-blitz", "series/body-brain/ep13-most-coffee-per-person-finland"], cwd=REPO, capture_output=True, text=True)
    assert r.returncode != 0 and "series-only" in r.stderr


def test_smoke_spec_is_valid():
    spec = json.loads((REPO / "longform/smoke-2q.json").read_text())
    for e in spec["episodes"]: assert (REPO / e / "episode.json").exists()
    assert set(Path(e).name for e in spec["episodes"]) <= set(spec["source"]["tags"])


def test_longform_publisher_fails_closed_without_dry_run():
    r = subprocess.run([sys.executable, "reelkit/longform_publish.py", "geo-blitz-vol-1", "--release", "longform-geo-blitz-vol-1",
                        "--publish-at", "2099-01-01T19:00", "--tz", "UTC"], cwd=REPO, capture_output=True, text=True)
    assert r.returncode != 0 and "live compilation publishing is disabled" in r.stderr


if __name__ == "__main__":
    test_longform_publisher_fails_closed_without_dry_run()
    print("longform live-publish safety: passed")
