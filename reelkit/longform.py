#!/usr/bin/env python3
"""reelkit/longform.py — assemble a native 16:9 long-form compilation ("Quiz + Why") from per-episode wide renders.

    python3 reelkit/longform.py build <spec.json> --out <dir> [--videos <dir> ...] [--fetch] [--preset faster]
    python3 reelkit/longform.py spec  <slug> --series geo-blitz --title "..." <episode_dir>... > longform/<slug>.json

Spec (longform/<slug>.json):
  {"slug": "geo-blitz-vol-1", "series": "geo-blitz", "title": "11 Geography Questions Most People Get Wrong",
   "episodes": ["series/geo-blitz/ep32-…", …], "source": {"tags": {"<episode_id>": "<release tag>"}}}

Per episode the wide render is looked up as (first hit wins):
  1. <episode>/out/final_wide.mp4            (same runner, right after render.yml's `wide` stage)
  2. <videos dir>/<STEM>.wide.mp4            (any --videos dir; STEM = reelkit/naming.py stem)
  3. --fetch: the release named in spec.source.tags[<id>] (else the latest release holding <STEM>.wide.mp4) via reelkit/cloud.py
A missing episode is a hard error — a compilation never silently ships with fewer questions than its title promises.

Structure (all 1920×1080 · 30 fps · h264 yuv420p · aac 48 kHz stereo; cards are PIL-rendered PNGs, fonts from fonts/):
  intro card 2.4 s  →  [ bumper "QUESTION n / N · DIFFICULTY" 1.4 s  →  episode ]×N  →  outro card 6 s
Every segment is concatenated with the ffmpeg concat filter (one re-encode) so mixed sources never break the stream.

Outputs in --out: <slug>.mp4, <slug>.jpg (1280×720 thumbnail), chapters.txt (YouTube chapter lines, first is 00:00),
description.md (title + chapters + credits tail), manifest.json (segments, timings, sources, sha of every input).
"""
import argparse, hashlib, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import naming  # noqa: E402

W, H, FPS = 1920, 1080, 30
FONTS = {"lilita": REPO / "fonts/LilitaOne-Regular.ttf", "oswald": REPO / "fonts/Oswald.ttf", "anton": REPO / "fonts/Anton-Regular.ttf"}
INK, CREAM, YELLOW = "#141414", "#FFF6E5", "#FFD400"
INTRO_S, BUMPER_S, OUTRO_S = 2.4, 1.0, 6.0
CTA_TAIL, FADE = 0.0, 0.3                       # stop at the Short-only CTA scene boundary; the last FADE s is the preceding story's silent handoff.
                                                # Wide renders retain 0.6 s of CTA, but the final voice line starts there and must not be cut mid-sentence.


def ffmpeg():
    for c in (shutil.which("ffmpeg"), Path.home() / ".cache/bin/ffmpeg"):
        if c and Path(c).exists(): return str(c)
    sys.exit("longform: ffmpeg not found")


def sh(*cmd, quiet=True):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    if r.returncode: sys.exit(f"longform: command failed\n  {' '.join(str(c) for c in cmd)}\n{r.stderr[-2000:]}")
    return r.stdout


def duration(ff, path):
    out = subprocess.run([ff, "-i", str(path)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", out)
    if not m: sys.exit(f"longform: cannot read duration of {path}")
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])


def sha(path, n=12):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()[:n]


def registry():
    reg = json.loads((REPO / "series/series.json").read_text())
    return reg["channel"], {s["slug"]: s for s in reg["series"]}


# ---------------------------------------------------------------- cards (PIL)
def _font(name, size):
    from PIL import ImageFont
    return ImageFont.truetype(str(FONTS[name]), size)


def _wrap(draw, text, font, width):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= width: cur = t
        else: lines.append(cur); cur = w
    if cur: lines.append(cur)
    return lines


def _hex(c):
    c = c.lstrip("#"); return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def _base(color):
    """Dark ink canvas with a soft series-colour glow top-right and the brand strip bottom-left."""
    from PIL import Image, ImageDraw, ImageFilter
    im = Image.new("RGB", (W, H), _hex(INK))
    glow = Image.new("RGB", (W, H), _hex(INK)); g = ImageDraw.Draw(glow)
    g.ellipse([W - 900, -500, W + 500, 700], fill=tuple(int(v * 0.55) for v in _hex(color)))
    glow = glow.filter(ImageFilter.GaussianBlur(160))
    im = Image.blend(im, glow, 1.0)
    d = ImageDraw.Draw(im)
    d.rectangle([0, H - 14, W, H], fill=_hex(color))
    return im, d


def _logo(im, x, y, size):
    from PIL import Image
    p = REPO / "brand/logo.png"
    if not p.exists(): return
    lg = Image.open(p).convert("RGBA").resize((size, size), Image.LANCZOS)
    im.paste(lg, (x, y), lg)


def _stroke_text(d, xy, text, font, fill, stroke=6):
    d.text(xy, text, font=font, fill=fill, stroke_width=stroke, stroke_fill=_hex(INK))


def card_intro(path, series, title, n, channel):
    im, d = _base(series["color"])
    _logo(im, 96, 84, 140)
    d.text((262, 100), channel["name"].upper(), font=_font("oswald", 56), fill=CREAM)
    d.text((262, 164), f"{series['name'].upper()}  ·  QUIZ + WHY", font=_font("oswald", 40), fill=series["color"])
    f = _font("lilita", 120); lines = _wrap(d, title.upper(), f, W - 192)
    while len(lines) > 3: f = _font("lilita", f.size - 10); lines = _wrap(d, title.upper(), f, W - 192)
    y = 330
    for ln in lines: _stroke_text(d, (96, y), ln, f, CREAM); y += int(f.size * 1.08)
    d.text((96, min(y + 40, H - 200)), f"{n} QUESTIONS  ·  GUESS BEFORE THE TIMER  ·  EVERY ANSWER EXPLAINED", font=_font("oswald", 44), fill=YELLOW)
    im.save(path, quality=95)


def card_bumper(path, series, i, n, difficulty, question=None):
    """Number + difficulty only — the episode itself asks the question (owner 2026-11-29: showing it here made it 'blink' twice)."""
    im, d = _base(series["color"])
    f = _font("lilita", 210); _stroke_text(d, (96, 360), f"QUESTION {i}", f, YELLOW, 8)
    d.text((96 + d.textlength(f"QUESTION {i}", font=f) + 40, 460), f"/ {n}", font=_font("lilita", 100), fill=CREAM)
    d.text((100, 620), (difficulty or "").upper(), font=_font("oswald", 60), fill=series["color"])
    _logo(im, W - 96 - 120, 84, 120)
    im.save(path, quality=95)


def card_outro(path, series, n, channel):
    im, d = _base(series["color"])
    _logo(im, (W - 260) // 2, 120, 260)
    f = _font("lilita", 128); t = f"HOW MANY DID YOU GET OUT OF {n}?"
    lines = _wrap(d, t, f, W - 192); y = 420
    for ln in lines: _stroke_text(d, ((W - d.textlength(ln, font=f)) // 2, y), ln, f, CREAM); y += 140
    d.text(((W - d.textlength("DROP YOUR SCORE IN THE COMMENTS  ·  SUBSCRIBE FOR NEXT WEEK'S SET", font=_font("oswald", 46))) // 2, y + 30),
           "DROP YOUR SCORE IN THE COMMENTS  ·  SUBSCRIBE FOR NEXT WEEK'S SET", font=_font("oswald", 46), fill=YELLOW)
    d.text(((W - d.textlength(channel["site"], font=_font("oswald", 44))) // 2, y + 120), channel["site"], font=_font("oswald", 44), fill=(200, 200, 200))
    im.save(path, quality=95)


def thumbnail(path, series, title, n, cover=None):
    """1280×720 YouTube thumbnail: series-colour wash, a clean story-beat frame of the first episode right (no baked-in question text), big title left."""
    from PIL import Image, ImageDraw, ImageEnhance
    im, d = _base(series["color"])
    if cover and Path(cover).exists():
        c = Image.open(cover).convert("RGB").resize((W, H), Image.LANCZOS); c = ImageEnhance.Brightness(c).enhance(0.55)
        # the episode's info column (x < ~950) and caption band carry text — hide them: opaque ink left and bottom, map shows top-right
        mask = Image.new("L", (W, H), 0); mp = mask.load()
        for x in range(W):
            ax = 0 if x < 900 else min(255, int((x - 900) / 500 * 255))
            for y in range(H):
                ay = 255 if y < 820 else max(0, int((1 - (y - 820) / 200) * 255))
                mp[x, y] = ax * ay // 255
        im.paste(c, (0, 0), mask); d = ImageDraw.Draw(im)
    f = _font("lilita", 170); lines = _wrap(d, title.upper(), f, 1300)
    while len(lines) > 3: f = _font("lilita", f.size - 10); lines = _wrap(d, title.upper(), f, 1300)
    y = 160
    for ln in lines: _stroke_text(d, (80, y), ln, f, YELLOW if ln is lines[0] else CREAM, 10); y += int(f.size * 1.05)
    d.rounded_rectangle([80, y + 40, 80 + 420, y + 150], radius=24, fill=_hex(series["color"]))
    d.text((80 + 30, y + 52), f"{n} QUESTIONS", font=_font("oswald", 70), fill=INK)
    _logo(im, W - 96 - 180, 80, 180)
    im.resize((1280, 720), Image.LANCZOS).save(path, quality=92)


# ---------------------------------------------------------------- sources
def cut_point(ep, src, full):
    """Keep the complete story and stop at the Short-only CTA boundary, before its spoken line begins.

    Read the real scene start from the timeline shipped next to the render (<STEM>.timeline.json — render.yml `wide` stage).
    The wide MP4 intentionally ends 0.6 s into that CTA, so its duration is shorter than timeline.total; that is expected.
    Falls back to the repo timeline only if it is not an estimate."""
    for cand in (src.parent / (naming.stem(ep) + ".timeline.json"), ep / "timeline.json"):
        if not cand.exists(): continue
        T = json.loads(cand.read_text())
        if cand == ep / "timeline.json" and T.get("estimated"): continue
        cta = [sc for sc in T.get("scenes", []) if sc.get("role") == "cta"]
        if cta:
            start = float(cta[0]["start"])
            if full + 0.05 < start:
                sys.exit(f"longform: {src.name} ends at {full:.2f}s before its CTA/story boundary {start:.2f}s — wide source is truncated")
            return min(full, start + CTA_TAIL), f"cta@{start:.2f}s ({cand.name})"
    return full, "no timeline — kept whole (CTA included)"


def find_video(ep, videos, spec, fetch):
    stem = naming.stem(ep)
    cands = [ep / "out/final_wide.mp4"] + [Path(v) / f"{stem}.wide.mp4" for v in videos]
    for c in cands:
        if c.exists(): return c, str(c)
    if fetch:
        import cloud; from media import repo_slug  # noqa
        tag = (spec.get("source", {}).get("tags") or {}).get(ep.name)
        if not tag: sys.exit(f"longform: {ep.name}: no local wide render and no spec.source.tags entry to fetch from")
        d = Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / f"longform-{tag}"
        if not (d / f"{stem}.wide.mp4").exists(): cloud.fetch_tag(repo_slug(), tag, d)
        if (d / f"{stem}.wide.mp4").exists(): return d / f"{stem}.wide.mp4", f"release {tag}"
    sys.exit(f"longform: {ep.name}: no wide render found (looked for out/final_wide.mp4, {stem}.wide.mp4 in {[str(v) for v in videos] or '—'})")


# ---------------------------------------------------------------- build
def mmss(t):
    t = int(round(t)); return f"{t // 3600}:{(t % 3600) // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60:02d}:{t % 60:02d}"


def build(a):
    ff = ffmpeg(); spec = json.loads(Path(a.spec).read_text())
    channel, series_reg = registry(); series = series_reg[spec["series"]]
    eps = [REPO / e if not Path(e).is_absolute() else Path(e) for e in spec["episodes"]]
    n = len(eps); out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    work = out / "work"; work.mkdir(exist_ok=True)
    enc = ["-c:v", "libx264", "-preset", a.preset, "-crf", "20", "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.2", "-r", str(FPS), "-g", str(FPS * 2),
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]

    def still(png, secs, mp4):
        # image → silent clip with the same stream layout as the episodes (video+stereo audio), short fade in/out
        sh(ff, "-hide_banner", "-loglevel", "error", "-y", "-loop", "1", "-framerate", str(FPS), "-t", f"{secs}", "-i", png,
           "-f", "lavfi", "-t", f"{secs}", "-i", "anullsrc=r=48000:cl=stereo",
           "-vf", f"fade=t=in:st=0:d=0.25,fade=t=out:st={secs - 0.25:.2f}:d=0.25,format=yuv420p", "-shortest", *enc, mp4)

    segments, chapters, sources = [], [], []
    card_intro(work / "intro.jpg", series, spec["title"], n, channel); still(work / "intro.jpg", INTRO_S, work / "intro.mp4")
    segments.append(("intro", work / "intro.mp4", INTRO_S))
    first_cover = None
    for i, ep in enumerate(eps, 1):
        E = json.loads((ep / "episode.json").read_text())
        src, where = find_video(ep, a.videos, spec, a.fetch)
        full = duration(ff, src); d, how = cut_point(ep, src, full)
        if first_cover is None:   # thumbnail backdrop: a story-beat frame (map/visual with only a caption), not the cover with the question baked in
            first_cover = work / "thumb_src.jpg"
            sh(ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{d * 0.62:.2f}", "-i", src, "-frames:v", "1", "-q:v", "2", first_cover)
        q = E.get("quiz", {}).get("question") or E.get("title", "")
        card_bumper(work / f"b{i:02d}.jpg", series, i, n, E.get("difficulty", ""), q); still(work / f"b{i:02d}.jpg", BUMPER_S, work / f"b{i:02d}.mp4")
        segments.append((f"bumper{i}", work / f"b{i:02d}.mp4", BUMPER_S)); segments.append((f"q{i}", src, d))   # d < full → trimmed in the concat graph
        sources.append({"n": i, "episode": str(ep.relative_to(REPO)) if ep.is_relative_to(REPO) else str(ep), "title": E.get("title"), "series_number": E.get("number"),
                        "file": str(src), "from": where, "sha256_12": sha(src), "seconds": round(d, 2), "full_seconds": round(full, 2), "cut": how, "correct": E.get("quiz", {}).get("answer_line")})
    card_outro(work / "outro.jpg", series, n, channel); still(work / "outro.jpg", OUTRO_S, work / "outro.mp4")
    segments.append(("outro", work / "outro.mp4", OUTRO_S))

    # chapters: one per question at its bumper (YouTube needs ≥ 3 chapters, first at 00:00, each ≥ 10 s — bumper+episode is 30 s+)
    t = 0.0; chapters.append((0.0, "Intro"))
    for name, path, d in segments:
        if name.startswith("bumper"):
            i = int(name[6:]); chapters.append((t, f"Q{i}: {sources[i - 1]['title']}"))
        t += d
    chapters.append((t - OUTRO_S, "Your score?")); total = t

    # one-pass concat (filter) — inputs have identical geometry but different encoders/GOPs; the filter never desyncs
    inputs = []; pre = []; fc = []
    for k, (name, path, d) in enumerate(segments):
        inputs += ["-i", str(path)]
        if name.startswith("q"):   # trim the Short's CTA and fade the last FADE s (video + audio) into the next bumper
            pre.append(f"[{k}:v:0]trim=0:{d:.3f},setpts=PTS-STARTPTS,fade=t=out:st={max(0, d - FADE):.3f}:d={FADE}[v{k}];"
                       f"[{k}:a:0]atrim=0:{d:.3f},asetpts=PTS-STARTPTS,afade=t=out:st={max(0, d - FADE):.3f}:d={FADE}[a{k}]")
            fc.append(f"[v{k}][a{k}]")
        else: fc.append(f"[{k}:v:0][{k}:a:0]")
    fc = ";".join(pre + ["".join(fc) + f"concat=n={len(segments)}:v=1:a=1[v][a]"])
    final = out / f"{spec['slug']}.mp4"
    sh(ff, "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex", fc, "-map", "[v]", "-map", "[a]", *enc, "-movflags", "+faststart", final)
    got = duration(ff, final)
    if abs(got - total) > 1.0: sys.exit(f"longform: output is {got:.1f}s, expected {total:.1f}s — a segment dropped")

    thumbnail(out / f"{spec['slug']}.jpg", series, spec["title"], n, first_cover)
    (out / "chapters.txt").write_text("".join(f"{mmss(t)} {name}\n" for t, name in chapters))
    tail = channel.get("description_tail", "")
    desc = [spec["title"], "", f"{n} {series['name']} questions — guess before the timer, then hear why. Score yourself in the comments.", "", "Chapters"]
    desc += [f"{mmss(t)} {name}" for t, name in chapters] + ["", tail, "", "Maps: Natural Earth · Satellite imagery: NASA Blue Marble · Voice: synthetic (Kokoro)"]
    (out / "description.md").write_text("\n".join(desc) + "\n")
    man = {"slug": spec["slug"], "series": spec["series"], "title": spec["title"], "questions": n, "seconds": round(got, 2), "fps": FPS, "size": [W, H],
           "segments": [{"name": s[0], "seconds": round(s[2], 2)} for s in segments], "chapters": [{"at": round(t, 2), "name": nm} for t, nm in chapters],
           "sources": sources, "output": {"mp4": final.name, "sha256_12": sha(final), "bytes": final.stat().st_size, "thumbnail": f"{spec['slug']}.jpg"}}
    (out / "manifest.json").write_text(json.dumps(man, indent=1, ensure_ascii=False) + "\n")
    if not a.keep_work: shutil.rmtree(work, ignore_errors=True)
    print(f"longform: {final} · {mmss(got)} · {n} questions · {len(chapters)} chapters · {final.stat().st_size / 1e6:.0f} MB")
    return man


def make_spec(a):
    _, series_reg = registry()
    eps = [str(Path(e).relative_to(REPO)) if Path(e).is_absolute() else e.rstrip("/") for e in a.episodes]
    for e in eps:
        E = json.loads((REPO / e / "episode.json").read_text())
        if E.get("series") != a.series: sys.exit(f"longform: {e} is {E.get('series')}, not {a.series} (series-only compilations for now)")
    # release tags: daily.yml renders under `daily-<date>` (dispatch/daily.json maps date → episodes); anything else must be given --tag id=tag
    days = json.loads((REPO / "dispatch/daily.json").read_text()).get("days", {}) if (REPO / "dispatch/daily.json").exists() else {}
    by_ep = {e: f"daily-{day}" for day, lst in days.items() for e in lst}
    tags = {Path(e).name: by_ep[e] for e in eps if e in by_ep}
    for kv in a.tag or []:
        k, _, v = kv.partition("="); tags[k] = v
    spec = {"slug": a.slug, "series": a.series, "title": a.title or f"{len(eps)} {series_reg[a.series]['name']} Questions — Can You Get Them All?", "episodes": eps, "source": {"tags": tags}}
    missing = [Path(e).name for e in eps if Path(e).name not in tags]
    if missing: print(f"longform: no release tag known for {missing} — render them (cloud.py render --tag …) and add --tag <id>=<tag>", file=sys.stderr)
    print(json.dumps(spec, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    b = sp.add_parser("build"); b.add_argument("spec"); b.add_argument("--out", required=True); b.add_argument("--videos", action="append", default=[])
    b.add_argument("--fetch", action="store_true"); b.add_argument("--preset", default="faster"); b.add_argument("--keep-work", action="store_true")
    s = sp.add_parser("spec"); s.add_argument("slug"); s.add_argument("--series", required=True); s.add_argument("--title"); s.add_argument("--tag", action="append", help="<episode_id>=<release tag> (overrides dispatch/daily.json)"); s.add_argument("episodes", nargs="+")
    a = ap.parse_args()
    build(a) if a.cmd == "build" else make_spec(a)
