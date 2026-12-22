#!/usr/bin/env python3
"""reelkit/longform_publish.py — dry-run preview only; live compilation publishing is disabled.

    python3 reelkit/longform_publish.py <slug> --release <tag> --publish-at 2026-12-01T19:00 [--tz America/New_York]
                                        [--channels youtube,facebook,instagram] [--dry-run]

Inputs (committed): longform/<slug>/copy.json  — title/description/tags per platform (SEO copy, owner-approved)
                    longform/<slug>/cover.jpg  — approved 1280×720 thumbnail (≤ 2 MB)
Release assets (private repo, GH_TOKEN): <slug>.mp4 master (1080p, 10 Mbps, can exceed 100 MB).

Why not reelkit/buffer.py: Shorts are 40 s / 45 MB and go through episode.json + postkit; a compilation has no episode dir,
is 6+ minutes, exceeds the 100 MB Git limit of the Pages media site, and needs chapters + real tags on YouTube.

Paths
  YouTube   direct Data-API upload of the MASTER (videos.insert, 1600 units), private + status.publishAt → public at the slot.
            Full SEO: title, description with chapters, tags, category, language. Waits for processing, then thumbnails.set
            (50) with the approved cover and playlistItems.insert (50) into the series playlist. Ledger row provider
            youtube-direct with yt_thumbnail_at/yt_series_item/yt_tags_at set so publish-sync leaves it alone.
  Buffer    Facebook VIDEO POST (metadata.facebook.type = post — Reels are capped at 90 s) and Instagram REEL (API allows
            up to 15 min, 16:9 is accepted) via createPost mode customScheduled + dueAt. Buffer fetches the media at
            publish time, so the file must be public and stable: a SOCIAL COPY re-encoded to ≤ 90 MB (2-pass x264) is
            pushed to the public Pages media repo under longform/<sha12>/. Facebook/Instagram transcode to 2–4 Mbps
            anyway; YouTube gets the full master.
Ledger: dispatch/ledger.json rows with episode = <slug>, same shape as buffer.py rows (publish-sync refreshes them).
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "reelkit"))
import buffer as B          # noqa: E402  Client, cfg, ledger helpers, verify_media
import mediahost as MH      # noqa: E402  git_workspace, git, verify, sha256
import yt_enrich as Y       # noqa: E402  YT, quota_save, UPLOAD, UA

SOCIAL_MAX_BYTES = 90_000_000


def log(*a): print(*a, flush=True)


def require_dry_run(dry_run):
    if not dry_run: raise SystemExit("longform_publish: live compilation publishing is disabled; only --dry-run is allowed")


def gh_token(): return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or sys.exit("longform_publish: GH_TOKEN missing")


def release_assets(tag):
    repo = os.environ.get("GITHUB_REPOSITORY", "zainkhan122/thequizwire")
    r = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/tags/{tag}",
                               headers={"Authorization": f"Bearer {gh_token()}", "Accept": "application/vnd.github+json", "User-Agent": Y.UA})
    with urllib.request.urlopen(r, timeout=60) as resp: return {a["name"]: a for a in json.loads(resp.read())["assets"]}


def download(asset, dst):
    r = urllib.request.Request(asset["url"], headers={"Authorization": f"Bearer {gh_token()}", "Accept": "application/octet-stream", "User-Agent": Y.UA})
    with urllib.request.urlopen(r, timeout=600) as resp, open(dst, "wb") as f: shutil.copyfileobj(resp, f, 1 << 20)
    if dst.stat().st_size != asset["size"]: sys.exit(f"longform_publish: {asset['name']} truncated ({dst.stat().st_size} ≠ {asset['size']})")


def ffprobe_duration(p):
    if shutil.which("ffprobe"):
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)], capture_output=True, text=True).stdout.strip()
        if out: return float(out)
    err = subprocess.run(["ffmpeg", "-i", str(p)], capture_output=True, text=True).stderr        # fallback: parse ffmpeg's banner
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", err)
    if not m: sys.exit(f"longform_publish: cannot read duration of {p}")
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])


def social_encode(master, out):
    """2-pass x264 at the bitrate that lands the file under SOCIAL_MAX_BYTES (audio 128 kbps AAC, 1080p30 kept); re-encodes
    at a lower rate if the first pass overshoots (2-pass ABR lands within ~10 %)."""
    dur = ffprobe_duration(master); audio_k = 128; scale = 0.90
    for attempt in range(3):
        video_k = int((SOCIAL_MAX_BYTES * 8 / dur) / 1000 * scale) - audio_k
        video_k = max(600, min(video_k, 8000))
        log(f"social copy: {dur:.1f}s → video {video_k} kbps + audio {audio_k} kbps (target ≤ {SOCIAL_MAX_BYTES // 1_000_000} MB)")
        base = ["ffmpeg", "-y", "-v", "error", "-i", str(master), "-c:v", "libx264", "-preset", "slow", "-profile:v", "high", "-pix_fmt", "yuv420p",
                "-b:v", f"{video_k}k", "-maxrate", f"{int(video_k * 1.3)}k", "-bufsize", f"{video_k * 2}k", "-g", "60", "-r", "30"]
        with tempfile.TemporaryDirectory() as td:
            pl = str(Path(td) / "x264pass")
            subprocess.run(base + ["-pass", "1", "-passlogfile", pl, "-an", "-f", "mp4", os.devnull], check=True)
            subprocess.run(base + ["-pass", "2", "-passlogfile", pl, "-c:a", "aac", "-b:a", f"{audio_k}k", "-ar", "48000", "-movflags", "+faststart", str(out)], check=True)
        size = out.stat().st_size; log(f"social copy: {size / 1e6:.1f} MB")
        if size <= SOCIAL_MAX_BYTES: return size
        scale *= (SOCIAL_MAX_BYTES / size) * 0.97
    sys.exit(f"longform_publish: social copy {size / 1e6:.1f} MB still over the cap after 3 attempts")


def host(slug, files, dry):
    """Push files to the public media repo in one commit under longform/<sha12 of the mp4>/ and wait for Pages. Returns {name: url}."""
    mp4 = next(f for f in files if f.suffix == ".mp4"); digest = MH.sha256(mp4)[:12]
    base = f"{MH.CFG['base_url'].rstrip('/')}/longform/{digest}"
    urls = {f.name: f"{base}/{f.name}" for f in files}
    if dry: log("DRY host:", json.dumps(urls, indent=1)); return urls
    repo, env = MH.git_workspace()
    rel_dir = f"longform/{digest}"
    MH.git(repo, "sparse-checkout", "add", rel_dir, env=env)
    ipath = repo / "media-index.json"; idx = json.loads(ipath.read_text()) if ipath.exists() else {"version": 1, "files": {}}
    staged = 0
    for f in files:
        rel = f"{rel_dir}/{f.name}"
        if rel in idx["files"] and MH.git(repo, "cat-file", "-e", f"HEAD:{rel}", check=False).returncode == 0: log(f"already hosted: {rel}"); continue
        dst = repo / rel; dst.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(f, dst); MH.git(repo, "add", rel, env=env); staged += 1
        idx["files"][rel] = {"episode": slug, "stem": slug, "size": f.stat().st_size, "sha256": MH.sha256(f), "url": urls[f.name], "kind": "longform",
                             "pushed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    ipath.write_text(json.dumps(idx, indent=1, ensure_ascii=False) + "\n"); MH.git(repo, "add", "media-index.json", env=env)
    if MH.git(repo, "diff", "--cached", "--quiet", check=False).returncode != 0:
        MH.git(repo, "commit", "-q", "-m", f"longform: {slug}", env=env)
        for i in range(4):
            if MH.git(repo, "push", "-q", "origin", "HEAD:main", env=env, check=False).returncode == 0: break
            time.sleep(5); MH.git(repo, "pull", "--rebase", "-q", "origin", "main", env=env)
        else: sys.exit("longform_publish: media push failed")
        log(f"pushed {staged} file(s) → {MH.slug()}")
    shutil.rmtree(repo.parent, ignore_errors=True)
    deadline = time.time() + 900
    while True:
        ok, info = MH.verify(urls[mp4.name])
        if ok and (info is None or info == mp4.stat().st_size): log(f"live: {urls[mp4.name]}"); break
        if time.time() > deadline: sys.exit(f"longform_publish: {urls[mp4.name]} not live after 15 min ({info})")
        log(f"   waiting for Pages deploy… ({info})"); time.sleep(20)
    return urls


def yt_upload(slug, master, cover, Yc, when, dry):
    """videos.insert of the master with publishAt, then wait for processing → thumbnails.set → playlist. Returns the ledger row."""
    c = B.cfg(); A = c["youtube_api"]
    body = {"snippet": {"title": Yc["title"], "description": Yc["description"], "tags": Yc["tags"][:30], "categoryId": Yc.get("categoryId", "27"),
                        "defaultLanguage": "en", "defaultAudioLanguage": "en"},
            "status": {"privacyStatus": "private", "publishAt": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "selfDeclaredMadeForKids": bool(Yc.get("madeForKids", False)),
                       "embeddable": bool(Yc.get("embeddable", True)), "license": Yc.get("license", "youtube"), "containsSyntheticMedia": bool(Yc.get("isAiGenerated", False))}}
    size = master.stat().st_size
    log(f"youtube: {size // 1_000_000} MB · publishAt {body['status']['publishAt']} · \"{Yc['title']}\" · {len(body['snippet']['tags'])} tags")
    yt = Y.YT(dry, offline=dry and not all(Y.creds(required=False)), cap=A["daily_units_cap"])
    if dry: log("   DRY videos.insert 1600 + thumbnails.set 50 + playlistItems.insert 50 units"); return None
    yt._charge(1600)
    params = urllib.parse.urlencode({"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "true" if Yc.get("notifySubscribers", True) else "false"})
    r = urllib.request.Request(f"{Y.UPLOAD}/videos?{params}", data=json.dumps(body).encode(), method="POST",
                               headers={"Authorization": f"Bearer {yt.tok}", "Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": "video/mp4",
                                        "X-Upload-Content-Length": str(size), "User-Agent": Y.UA})
    try:
        with urllib.request.urlopen(r, timeout=120) as resp: loc = resp.headers.get("Location")
    except urllib.error.HTTPError as e: sys.exit(f"longform_publish: resumable session refused ({e.code}): {e.read()[:400].decode(errors='replace')}")
    media = master.read_bytes(); vid = None
    for i in range(3):
        r = urllib.request.Request(loc, data=media, method="PUT", headers={"Authorization": f"Bearer {yt.tok}", "Content-Type": "video/mp4", "Content-Length": str(size), "User-Agent": Y.UA})
        try:
            with urllib.request.urlopen(r, timeout=1800) as resp: vid = json.loads(resp.read() or b"{}").get("id"); break
        except urllib.error.HTTPError as e:
            raw = e.read()[:400].decode(errors="replace")
            if e.code >= 500 and i < 2: time.sleep(15 * (i + 1)); continue
            sys.exit(f"longform_publish: upload failed ({e.code}): {raw}")
    if not vid: sys.exit("longform_publish: upload returned no video id")
    del media
    link = f"https://youtu.be/{vid}"; log(f"   uploaded → {link} (private until publishAt)")
    row = {"episode": slug, "platform": "youtube", "post_id": f"yt:{vid}", "channel_id": c["buffer"]["channels"]["youtube"]["buffer_id"], "state": "scheduled",
           "media_url": None, "due_at": body["status"]["publishAt"], "created_at": B.now(), "recorded_at": B.now(), "title": Yc["title"], "account": "YT_OAUTH",
           "provider": "youtube-direct", "kind": "longform", "yt_video_id": vid, "external_link": link, "yt_tags_at": B.now()}
    # wait for processing before thumbnails.set (a set fired on a still-processing upload is silently dropped — 11-28)
    status = "unknown"
    for _ in range(40):
        d = yt.call("GET", "videos", {"part": "processingDetails,status", "id": vid})
        it = (d.get("items") or [{}])[0]; status = (it.get("processingDetails") or {}).get("processingStatus", "unknown")
        if status in ("succeeded", "terminated"): break
        log(f"   processing… ({status})"); time.sleep(30)
    log(f"   processing status: {status}")
    try:
        yt.set_thumbnail(vid, cover.read_bytes()); row.update({"yt_thumbnail_at": B.now(), "yt_thumbnail_src": "approved longform cover"}); log("   thumbnail set")
    except Exception as e: row["yt_thumbnail_error"] = str(e)[:200]; log(f"::warning::thumbnail failed: {e}")
    pid = Yc.get("playlist_id")
    if pid:
        try:
            item = yt.in_playlist(pid, vid) or yt.add_to_playlist(pid, vid); row.update({"yt_playlist_id": pid, "yt_series_item": item}); log(f"   playlist {pid}")
        except Exception as e: log(f"::warning::playlist failed: {e}")
    else: row["yt_series_item"] = "no-playlist"
    Y.quota_save(yt.q, {"units": yt.spent(), "last_run": Y.now()})
    return row


def buffer_schedule(slug, copy, urls, platforms, when, dry):
    c = B.cfg(); rows = []
    text_fb = copy["facebook"]["text"]; ig = copy["instagram"]
    payload_of = {
        "facebook": lambda ch: {"channelId": ch["buffer_id"], "mode": "customScheduled", "dueAt": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "schedulingType": "automatic",
                                "needsApproval": False, "aiAssisted": False, "source": "thequizwire-reelkit", "text": text_fb,
                                "assets": [{"video": {"url": urls["mp4"]}}], "metadata": {"facebook": {"type": "post"}}},
        "instagram": lambda ch: {"channelId": ch["buffer_id"], "mode": "customScheduled", "dueAt": (when + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), "schedulingType": "automatic",
                                 "needsApproval": False, "aiAssisted": False, "source": "thequizwire-reelkit", "text": ig["caption"],
                                 "assets": [{"video": {"url": urls["mp4"], "metadata": {"thumbnailOffset": 0}}}],
                                 "metadata": {"instagram": {"type": "reel", "shouldShareToFeed": bool(ig.get("shouldShareToFeed", True)), "isAiGenerated": bool(ig.get("isAiGenerated", True))}}},
    }
    L = B.load_ledger(); clients = {}
    for platform in platforms:
        if platform not in payload_of: log(f"   {platform:<10} not supported for long-form — skipped"); continue
        ch = c["buffer"]["channels"][platform]
        have = [p for p in L.get("posts", []) if p.get("episode") == slug and p["platform"] == platform and p.get("state") in ("scheduled", "sending", "sent")]
        if have: log(f"   {platform:<10} already scheduled ({have[-1].get('post_id')}) — skip"); continue
        payload = payload_of[platform](ch); acc = B.account_of(c, platform)
        if dry: log(f"   {platform:<10} DRY createPost {payload['mode']} at {payload['dueAt']} · text {len(payload['text'])} chars · {payload['metadata']}"); continue
        if B.blocked(acc): log(f"::warning::{platform}: Buffer account {acc} is rate-limited — not scheduled"); continue
        cl = clients.get(acc) or clients.setdefault(acc, B.Client(c, acc))
        try: p = cl.create(payload)
        except Exception as e: log(f"::error::{platform}: createPost failed: {e}"); continue
        rows.append({"episode": slug, "platform": platform, "post_id": p["id"], "channel_id": p["channelId"], "state": p["status"], "media_url": urls["mp4"],
                     "due_at": p.get("dueAt"), "created_at": p.get("createdAt"), "recorded_at": B.now(), "account": acc, "kind": "longform",
                     "title": copy["youtube"]["title"] if platform == "youtube" else None})
        log(f"   {platform:<10} queued → post {p['id']} · status {p['status']} · due {p.get('dueAt')}")
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("slug"); ap.add_argument("--release", required=True); ap.add_argument("--publish-at", required=True, help="local wall time, e.g. 2026-12-01T19:00")
    ap.add_argument("--tz", default="America/New_York"); ap.add_argument("--channels", default="youtube,facebook,instagram"); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--work", default=os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    a = ap.parse_args()
    require_dry_run(a.dry_run)
    from zoneinfo import ZoneInfo
    when = datetime.fromisoformat(a.publish_at).replace(tzinfo=ZoneInfo(a.tz)).astimezone(timezone.utc)
    if when < datetime.now(timezone.utc) + timedelta(minutes=30): sys.exit("longform_publish: --publish-at must be ≥ 30 min ahead")
    slug = a.slug; d = ROOT / "longform" / slug
    copy = json.loads((d / "copy.json").read_text()); cover = d / "cover.jpg"
    if not cover.exists() or cover.stat().st_size > 2_000_000: sys.exit("longform_publish: longform/<slug>/cover.jpg missing or > 2 MB")
    plats = [p.strip() for p in a.channels.split(",") if p.strip()]
    log(f"{slug}: release {a.release} · publish {when.isoformat()} ({a.publish_at} {a.tz}) · channels {','.join(plats)}{' · DRY RUN' if a.dry_run else ''}")
    work = Path(a.work) / f"lf-{slug}"; work.mkdir(parents=True, exist_ok=True)
    assets = release_assets(a.release); master = work / f"{slug}.mp4"
    if f"{slug}.mp4" not in assets: sys.exit(f"longform_publish: release {a.release} has no {slug}.mp4")
    if not master.exists() or master.stat().st_size != assets[f"{slug}.mp4"]["size"]: download(assets[f"{slug}.mp4"], master)
    log(f"master: {master.stat().st_size / 1e6:.1f} MB · {ffprobe_duration(master):.1f} s")
    L = B.load_ledger(); new_rows = []
    if "youtube" in plats:
        have = [p for p in L.get("posts", []) if p.get("episode") == slug and p["platform"] == "youtube" and p.get("state") in ("scheduled", "sending", "sent")]
        if have: log(f"   youtube    already scheduled ({have[-1].get('post_id')}) — skip")
        else:
            row = yt_upload(slug, master, cover, copy["youtube"], when, a.dry_run)
            if row: new_rows.append(row)
    social = [p for p in plats if p in ("facebook", "instagram")]
    if social:
        sm = work / f"{slug}.social.mp4"
        if not sm.exists(): social_encode(master, sm)
        hosted_cover = work / f"{slug}.social_cover.jpg"; shutil.copyfile(cover, hosted_cover)
        urls_by_name = host(slug, [sm, hosted_cover], a.dry_run)
        urls = {"mp4": urls_by_name[sm.name], "cover": urls_by_name[hosted_cover.name]}
        if not a.dry_run: B.verify_media(urls["mp4"])
        new_rows += buffer_schedule(slug, copy, urls, social, when, a.dry_run)
    if new_rows and not a.dry_run:
        L = B.load_ledger(); L.setdefault("posts", []).extend(new_rows); B.save_ledger(L); log(f"ledger: +{len(new_rows)} row(s)")
    log("done")


if __name__ == "__main__":
    main()
