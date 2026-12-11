#!/usr/bin/env python3
"""reelkit/longform_publish.py — schedule a long-form compilation (reelkit/longform.py release) on YouTube and Buffer.

    python3 reelkit/longform_publish.py <slug> --release <tag> --publish-at 2026-12-01T19:00 [--tz America/New_York]
                                        [--channels youtube,facebook,instagram] [--dry-run]

Inputs (committed): longform/<slug>/copy.json  — title/description/tags per platform (SEO copy, owner-approved)
Optional:          longform/<slug>/cover.jpg  — approved 1280×720 thumbnail (≤ 2 MB); else use <slug>.jpg from the private release.
Release assets (private repo, GH_TOKEN): <slug>.mp4 master (1080p, can exceed 100 MB) and <slug>.jpg.
Public delivery (MEDIA_TOKEN): a content-addressed release in the public media repo; Buffer URLs are probed unauthenticated and
accepted in a temporary Buffer draft which is deleted before the scheduled posts are created. `mediahost.py prune --apply`
removes these assets after every linked post is sent + the configured retention period.

Why not reelkit/buffer.py: Shorts are 40 s / 45 MB and go through episode.json + postkit; a compilation has no episode dir,
is 6+ minutes, exceeds the 100 MB Git limit of the Pages media site, and needs chapters + real tags on YouTube.

Paths
  YouTube   direct Data-API upload of the MASTER (videos.insert, 1600 units), private + status.publishAt → public at the slot.
            Full SEO: title, description with chapters, tags, category, language. Waits for processing, then thumbnails.set
            (50) with the approved cover and playlistItems.insert (50) into the series playlist. Ledger row provider
            youtube-direct with yt_thumbnail_at/yt_series_item/yt_tags_at set so publish-sync leaves it alone.
  Buffer    Facebook VIDEO POST (metadata.facebook.type = post — Reels are capped at 90 s) and Instagram REEL (up to 15 min,
            16:9 accepted), customScheduled + dueAt. A SOCIAL COPY ≤ 90 MB is stored as an asset in the public media repo's
            content-addressed GitHub Release, outside the Pages-site budget. The stable browser_download_url is checked from
            the public internet, then Buffer must accept it in a temporary saveToDraft post (deleted immediately) before any
            YouTube/Buffer schedule write. The release asset is indexed for retention cleanup.
Ledger: dispatch/ledger.json rows with episode = <slug>, same shape as buffer.py rows (publish-sync refreshes them).
"""
import argparse, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "reelkit"))
import buffer as B          # noqa: E402  Client, cfg, ledger helpers, verify_media
import mediahost as MH      # noqa: E402  git_workspace, git, verify, sha256
import yt_enrich as Y       # noqa: E402  YT, quota_save, UPLOAD, UA

SOCIAL_MAX_BYTES = 90_000_000


class _StripAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward the private code-repo token from api.github.com to the release-assets CDN."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new and urllib.parse.urlsplit(req.full_url).netloc != urllib.parse.urlsplit(newurl).netloc:
            for k in [k for k in new.headers if k.lower() == "authorization"]: del new.headers[k]
            new.unredirected_hdrs.pop("Authorization", None)
        return new


_OPENER = urllib.request.build_opener(_StripAuthOnRedirect())


def log(*a): print(*a, flush=True)


# Weekly long-form category rotation documented in docs/VARIETY.md. Geo Stories is a separate story format;
# the weekly quiz compilations rotate Geo Blitz → Wild Files → Sports Sprint → Body & Brain.
LONGFORM_ROTATION = ("geo-blitz", "wild-files", "sports-sprint", "body-brain")
LONGFORM_ACTIVE_STATES = {"scheduled", "sending", "sent", "published"}
LONGFORM_RELEASE_PREFIXES = ("longform-src-", "longform-media-")


def _source_ids(values):
    return sorted({Path(str(v).replace(chr(92), "/")).name for v in values or [] if str(v).strip()})


def _spec_for_slug(slug):
    path = ROOT / "longform" / f"{slug}.json"
    if not path.is_file(): return None
    try: spec = json.loads(path.read_text())
    except Exception as e: sys.exit(f"longform_publish: cannot read prior longform spec {path}: {e}")
    return spec


def _ledger_time(row):
    for key in ("due_at", "created_at", "recorded_at"):
        value = row.get(key)
        if not value: continue
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except (TypeError, ValueError):
            pass
    return datetime.min.replace(tzinfo=timezone.utc)


def longform_dedupe_preflight(slug, spec, ledger):
    """Fail before hosting if this slug is already scheduled/published, or its sources were used before."""
    if spec.get("slug") != slug: sys.exit(f"longform_publish: spec slug {spec.get('slug')!r} does not match {slug!r}")
    series = spec.get("series")
    if series not in LONGFORM_ROTATION:
        sys.exit(f"longform_publish: {series!r} is not in the weekly long-form quiz rotation {', '.join(LONGFORM_ROTATION)}")
    episode_ids = _source_ids(spec.get("episodes"))
    if not episode_ids: sys.exit(f"longform_publish: {slug} has no source episodes")
    if len(episode_ids) != len(spec.get("episodes", [])):
        sys.exit(f"longform_publish: {slug} repeats a source episode internally")
    wrong_series = [e for e in spec.get("episodes", []) if not str(e).replace(chr(92), "/").startswith(f"series/{series}/")]
    if wrong_series: sys.exit(f"longform_publish: {slug} contains episode(s) outside {series}: {wrong_series}")

    duplicate_rows = [p for p in ledger.get("posts", [])
                      if p.get("episode") == slug and str(p.get("state", "")).lower() in LONGFORM_ACTIVE_STATES]
    if duplicate_rows:
        details = ", ".join(sorted({f"{p.get('platform', '?')}:{p.get('state')}" for p in duplicate_rows}))
        sys.exit(f"longform_publish: duplicate guard: {slug} already has scheduled/published ledger row(s) ({details}); reconcile manually")

    active = [p for p in ledger.get("posts", []) if p.get("kind") == "longform"
              and str(p.get("state", "")).lower() in LONGFORM_ACTIVE_STATES and p.get("episode")]
    by_slug = {}
    for row in active: by_slug.setdefault(row["episode"], []).append(row)
    prior = []
    for old_slug, rows in by_slug.items():
        old_spec = _spec_for_slug(old_slug)
        old_series = (old_spec or {}).get("series") or next((r.get("series") for r in rows if r.get("series")), None)
        old_episodes = _source_ids((old_spec or {}).get("episodes") or next((r.get("source_episodes") for r in rows if r.get("source_episodes")), []))
        if not old_series or not old_episodes:
            sys.exit(f"longform_publish: cannot verify dedup against active compilation {old_slug}; add its spec or ledger source_episodes metadata")
        overlap = sorted(set(episode_ids) & set(old_episodes))
        if overlap: sys.exit(f"longform_publish: {slug} reuses source episode(s) already in {old_slug}: {', '.join(overlap)}")
        prior.append((old_slug, rows, old_series))

    if prior:
        rot = [item for item in prior if item[2] in LONGFORM_ROTATION]
        if rot:
            last_slug, last_rows, last_series = max(rot, key=lambda item: max(_ledger_time(r) for r in item[1]))
            expected = LONGFORM_ROTATION[(LONGFORM_ROTATION.index(last_series) + 1) % len(LONGFORM_ROTATION)]
            if series != expected:
                sys.exit(f"longform_publish: next weekly category after {last_series} ({last_slug}) is {expected}, not {series}")
    log(f"dedupe/rotation preflight: {series} is next; {len(episode_ids)} unique source episodes; no duplicate ledger slug or active compilation overlap")


def gh_token(): return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or sys.exit("longform_publish: GH_TOKEN missing")


def release_assets(tag):
    repo = os.environ.get("GITHUB_REPOSITORY", "zainkhan122/thequizwire")
    r = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/tags/{urllib.parse.quote(tag, safe='-_.')}",
                               headers={"Authorization": f"Bearer {gh_token()}", "Accept": "application/vnd.github+json", "User-Agent": Y.UA})
    with urllib.request.urlopen(r, timeout=60) as resp: return {a["name"]: a for a in json.loads(resp.read())["assets"]}


def list_github_releases():
    """Read the complete release inventory or fail closed; pagination is required for old compilations too."""
    repo = os.environ.get("GITHUB_REPOSITORY", "zainkhan122/thequizwire")
    releases = []
    for page in range(1, 101):
        url = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {gh_token()}", "Accept": "application/vnd.github+json", "User-Agent": Y.UA})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp: batch = json.loads(resp.read())
        except Exception as e:
            sys.exit(f"longform_publish: cannot verify GitHub release history (page {page}): {type(e).__name__}: {e}")
        if not isinstance(batch, list): sys.exit("longform_publish: GitHub release history returned an unexpected response")
        releases.extend(batch)
        if len(batch) < 100: return releases
    sys.exit("longform_publish: GitHub release history exceeded 10,000 entries; refusing to schedule without a complete scan")


def _is_compilation_release(release):
    tag = str(release.get("tag_name", ""))
    if not tag.startswith("longform-") or tag.startswith(LONGFORM_RELEASE_PREFIXES): return False
    names = {str(a.get("name", "")) for a in release.get("assets", [])}
    # Production volume releases and any other long-form build carrying a video/chapter asset count as compilations.
    return "-vol-" in tag or "chapters.txt" in names or any(name.lower().endswith(".mp4") for name in names)


def release_manifest(release):
    """Read a small manifest through the authenticated Assets API without forwarding auth to GitHub's CDN."""
    assets = [a for a in release.get("assets", []) if a.get("name") == "manifest.json"]
    tag = release.get("tag_name", "<unknown>")
    if len(assets) != 1: sys.exit(f"longform_publish: cannot verify compilation release {tag}; expected exactly one manifest.json asset")
    asset = assets[0]; size = int(asset.get("size", -1)); url = str(asset.get("url", ""))
    if size < 1 or size > 2_000_000: sys.exit(f"longform_publish: cannot verify compilation release {tag}; manifest size is invalid")
    if urllib.parse.urlsplit(url).hostname != "api.github.com": sys.exit(f"longform_publish: cannot verify compilation release {tag}; unexpected manifest API URL")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {gh_token()}", "Accept": "application/octet-stream", "User-Agent": Y.UA})
    try:
        with _OPENER.open(req, timeout=90) as resp: raw = resp.read(2_000_001)
    except Exception as e:
        sys.exit(f"longform_publish: cannot read manifest for compilation release {tag}: {type(e).__name__}: {e}")
    if len(raw) != size: sys.exit(f"longform_publish: compilation release {tag} manifest is truncated or changed ({len(raw)} ≠ {size})")
    try: data = json.loads(raw)
    except Exception as e: sys.exit(f"longform_publish: invalid manifest for compilation release {tag}: {e}")
    if not isinstance(data, dict): sys.exit(f"longform_publish: invalid manifest for compilation release {tag}: expected an object")
    return data


def longform_release_dedupe_preflight(slug, spec, expected_tag, releases=None):
    """Require an exact target build and reject any other release with a duplicate slug or source episode."""
    expected_ids = _source_ids(spec.get("episodes"))
    if not expected_ids: sys.exit(f"longform_publish: {slug} has no source episodes for release deduplication")
    inventory = list_github_releases() if releases is None else releases
    found_expected = False
    for release in inventory:
        if not _is_compilation_release(release): continue
        tag = str(release.get("tag_name", ""))
        manifest = release_manifest(release)
        old_slug = manifest.get("slug")
        sources = manifest.get("sources")
        if not isinstance(old_slug, str) or not old_slug or not isinstance(sources, list) or not sources:
            sys.exit(f"longform_publish: cannot verify compilation release {tag}; manifest lacks slug/source metadata")
        source_paths = [row.get("episode") for row in sources if isinstance(row, dict) and isinstance(row.get("episode"), str) and row.get("episode")]
        if len(source_paths) != len(sources):
            sys.exit(f"longform_publish: cannot verify compilation release {tag}; manifest has incomplete source metadata")
        old_ids = _source_ids(source_paths)
        if len(old_ids) != len(source_paths):
            sys.exit(f"longform_publish: cannot verify compilation release {tag}; manifest repeats a source episode")
        if tag == expected_tag:
            if release.get("draft") or release.get("prerelease"):
                sys.exit(f"longform_publish: expected compilation release {tag} is a draft or prerelease")
            if old_slug != slug or set(old_ids) != set(expected_ids):
                sys.exit(f"longform_publish: expected release {tag} does not match {slug}'s exact slug/source manifest")
            found_expected = True
            continue
        if old_slug == slug:
            sys.exit(f"longform_publish: duplicate compilation slug {slug} already exists in release {tag}")
        overlap = sorted(set(expected_ids) & set(old_ids))
        if overlap:
            sys.exit(f"longform_publish: {slug} reuses source episode(s) already present in release {tag}: {', '.join(overlap)}")
    if not found_expected:
        sys.exit(f"longform_publish: expected compilation release {expected_tag} was not found in the complete GitHub release inventory")
    log(f"release dedupe preflight: {expected_tag} manifest exactly matches {len(expected_ids)} sources; no other compilation release overlaps")


def download(asset, dst):
    r = urllib.request.Request(asset["url"], headers={"Authorization": f"Bearer {gh_token()}", "Accept": "application/octet-stream", "User-Agent": Y.UA})
    with _OPENER.open(r, timeout=600) as resp, open(dst, "wb") as f: shutil.copyfileobj(resp, f, 1 << 20)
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
    """Reuse an already-small validated master; otherwise 2-pass x264 under the social cap (audio 128 kbps AAC)."""
    if master.stat().st_size <= SOCIAL_MAX_BYTES:
        shutil.copyfile(master, out); log(f"social copy: reused validated master unchanged ({out.stat().st_size / 1e6:.1f} MB)"); return out.stat().st_size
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


def media_api(method, url, data=None, raw=False, content_type=None, ok404=False):
    token = os.environ.get("MEDIA_TOKEN")
    if not token: sys.exit("longform_publish: MEDIA_TOKEN missing (public media release write permission required)")
    body = data if raw else (json.dumps(data).encode() if data is not None else None)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": Y.UA}
    if content_type: headers["Content-Type"] = content_type
    elif data is not None and not raw: headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            payload = resp.read(); return json.loads(payload) if payload else {}
    except urllib.error.HTTPError as e:
        if ok404 and e.code == 404: return None
        detail = e.read(500).decode(errors="replace").replace(token, "[redacted]")
        sys.exit(f"longform_publish: public media API {method} → HTTP {e.code}: {detail[:300]}")


def release_digest(files):
    h = hashlib.sha256()
    for f in sorted(files, key=lambda p: p.name):
        h.update(f.name.encode("utf-8") + b"\0"); h.update(bytes.fromhex(MH.sha256(f)))
    return h.hexdigest()[:16]


def ensure_media_release(slug, files):
    """Create/reuse an immutable, public, content-addressed release in the media repo; return release and assets."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", slug).strip("-.")[:80]
    if not safe: sys.exit("longform_publish: invalid slug for public media release")
    digest = release_digest(files); tag = f"longform-media-{safe}-{digest}"
    repo = MH.CFG["repo"]; base = f"https://api.github.com/repos/{repo}"
    rel = media_api("GET", f"{base}/releases/tags/{urllib.parse.quote(tag, safe='-_.')}", ok404=True)
    if not rel:
        rel = media_api("POST", f"{base}/releases", {
            "tag_name": tag, "target_commitish": "main", "name": f"Longform media: {slug}",
            "body": "Public, content-addressed media for scheduled TheQuizWire posts. Automatically pruned after all linked posts are sent and retention expires.",
            "draft": False, "prerelease": False
        })
    if rel.get("draft") or rel.get("tag_name") != tag:
        sys.exit("longform_publish: media release is not the expected public release")
    have = {a["name"]: a for a in rel.get("assets", [])}; assets = {}
    for f in files:
        sha = MH.sha256(f); asset = have.get(f.name)
        if asset:
            if int(asset.get("size", -1)) != f.stat().st_size or (asset.get("digest") and asset["digest"] != "sha256:" + sha):
                sys.exit(f"longform_publish: immutable media release asset differs from local file: {f.name}")
        else:
            upload = rel["upload_url"].split("{", 1)[0]
            if urllib.parse.urlsplit(upload).hostname != "uploads.github.com":
                sys.exit("longform_publish: unexpected GitHub release upload host")
            mime = "video/mp4" if f.suffix.lower() == ".mp4" else "image/jpeg" if f.suffix.lower() in (".jpg", ".jpeg") else "application/octet-stream"
            asset = media_api("POST", upload + "?" + urllib.parse.urlencode({"name": f.name}), f.read_bytes(), raw=True, content_type=mime)
        if not asset.get("browser_download_url") or int(asset.get("size", -1)) != f.stat().st_size:
            sys.exit(f"longform_publish: GitHub did not confirm release asset {f.name}")
        assets[f.name] = asset
    return tag, rel, assets


def verify_release_media(url, expected_size):
    """Unauthenticated probe through GitHub's redirect, validating the exact bytes Buffer will later fetch from the stable URL."""
    expected_prefix = f"https://github.com/{MH.CFG['repo']}/releases/download/"
    if not url.startswith(expected_prefix): sys.exit("longform_publish: media URL is not this public repository's stable release URL")
    req = urllib.request.Request(url, headers={"Range": "bytes=0-1023", "User-Agent": Y.UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status = resp.status; ctype = resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            head = resp.read(1024); final = urllib.parse.urlsplit(resp.geturl())
            total = resp.headers.get("Content-Range", "").rsplit("/", 1)[-1] if status == 206 else resp.headers.get("Content-Length", "")
    except Exception as e: sys.exit(f"longform_publish: public release URL not fetchable without auth: {type(e).__name__}: {e}")
    if final.scheme != "https" or not (final.hostname == "github.com" or (final.hostname or "").endswith(".githubusercontent.com")):
        sys.exit("longform_publish: release URL redirected outside GitHub's HTTPS asset CDN")
    if status not in (200, 206) or ctype not in ("video/mp4", "application/octet-stream"):
        sys.exit(f"longform_publish: release download probe failed: HTTP {status}, Content-Type {ctype}")
    if len(head) < 12 or head[4:8] != b"ftyp": sys.exit("longform_publish: public release URL does not serve an MP4 ftyp box")
    if not str(total).isdigit() or int(total) != expected_size: sys.exit(f"longform_publish: public release URL size {total!r} != {expected_size}")
    log(f"public media probe OK: unauthenticated HTTPS via {final.hostname} · {ctype} · {int(total)/1e6:.1f} MB")


def host_release(slug, files, dry):
    """Publish social assets in an immutable release on the public media repo and index them for retention cleanup."""
    tag = f"longform-media-{re.sub(r'[^A-Za-z0-9._-]+', '-', slug).strip('-.')[:80]}-{release_digest(files)}"
    repo = MH.CFG["repo"]
    urls = {f.name: f"https://github.com/{repo}/releases/download/{tag}/{urllib.parse.quote(f.name)}" for f in files}
    if dry:
        log("DRY public release assets:", json.dumps(urls, indent=1)); return urls
    tag, rel, assets = ensure_media_release(slug, files)
    idx, sha = MH.load_index(); idx.setdefault("release_assets", {})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for f in files:
        asset = assets[f.name]; url = asset["browser_download_url"]
        key = f"{tag}/{f.name}"
        idx["release_assets"][key] = {"episode": slug, "stem": slug, "kind": "longform-release", "release_tag": tag,
            "release_id": rel["id"], "asset_id": asset["id"], "asset_name": f.name, "size": f.stat().st_size,
            "sha256": MH.sha256(f), "url": url, "pushed_at": now}
        urls[f.name] = url
    MH.save_index(idx, sha, f"longform media release: {slug}")
    for f in files: verify_release_media(urls[f.name], f.stat().st_size)
    return urls


def buffer_draft_probe(slug, platform, url):
    """Ask Buffer to validate the public video URL as an unscheduled draft, then delete the draft before any live scheduling."""
    c = B.cfg(); ch = B.chan_cfg(c, platform); acc = B.account_of(c, platform)
    if not ch.get("buffer_id") or not acc or not B.token(acc, required=False):
        sys.exit(f"longform_publish: cannot run Buffer media probe for {platform}; channel or API key missing")
    if B.blocked(acc): sys.exit(f"longform_publish: cannot run Buffer media probe for {platform}; {B.blocked(acc)}")
    cl = B.Client(c, acc); marker = f"TEMP MEDIA PROBE {slug} {hashlib.sha256(url.encode()).hexdigest()[:8]}"
    video = {"url": url}; metadata = {"facebook": {"type": "post"}}
    if platform == "instagram":
        video["metadata"] = {"thumbnailOffset": 0}
        metadata = {"instagram": {"type": "reel", "shouldShareToFeed": True, "isAiGenerated": True}}
    payload = {"channelId": ch["buffer_id"], "mode": "customScheduled", "dueAt": "2099-01-01T00:00:00Z", "schedulingType": "automatic",
               "saveToDraft": True, "needsApproval": False, "aiAssisted": False, "source": "thequizwire-reelkit-media-probe", "text": marker,
               "assets": [{"video": video}], "metadata": metadata}
    try:
        post = cl.create(payload)
    except B.Ambiguous:
        org = B.org_of(c, platform); matches, complete = cl.posts(org, [ch["buffer_id"]], ["draft", "scheduled", "sending"], max_pages=3, since_days=1)
        if complete:
            for p in matches:
                if p.get("text") == marker:
                    try: cl.delete(p["id"]); log(f"removed ambiguous Buffer probe draft {p['id']}")
                    except Exception as e: sys.exit(f"longform_publish: probe may exist in Buffer (post {p['id']}); delete it before retry: {e}")
        sys.exit("longform_publish: Buffer media probe response was ambiguous; no schedule was attempted")
    post_id = post.get("id")
    if not post_id: sys.exit("longform_publish: Buffer media probe returned no post id")
    status = post.get("status")
    try: cl.delete(post_id)
    except Exception as e: sys.exit(f"longform_publish: temporary Buffer media probe {post_id} ({status}) could not be deleted: {e}")
    if status != "draft": sys.exit(f"longform_publish: Buffer media probe was not a draft (status={status}); it was deleted and scheduling was stopped")
    log("Buffer accepted the release video URL in a draft; the probe was deleted (no queue slot consumed)")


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


def queue_preflight(slug, platforms, ledger):
    """Fail closed unless selected channels will still have at least one of their ten queue slots unused."""
    c = B.cfg(); cap = int(c["buffer"].get("queue_limit_per_channel", 10))
    want = list(dict.fromkeys(platforms))
    missing = [p for p in want if not B.chan_cfg(c, p).get("enabled") or not B.chan_cfg(c, p).get("buffer_id") or not B.account_of(c, p)]
    if missing: sys.exit(f"longform_publish: cannot verify selected channel(s): {', '.join(missing)}")
    groups = B.groups(c, want)
    if not groups: sys.exit("longform_publish: no selected Buffer channels available for queue-capacity check")
    seen = set(); posts = ledger.get("posts", [])
    for (acc, org), items in groups.items():
        if not B.token(acc, required=False): sys.exit(f"longform_publish: missing {acc}; refusing to schedule without queue-capacity verification")
        if B.blocked(acc): sys.exit(f"longform_publish: {acc} is rate-limited; refusing to schedule without queue-capacity verification")
        cl = B.Client(c, acc)
        queued, complete = cl.posts(org, [cid for _, cid in items], ["scheduled", "sending"])
        if not complete: sys.exit(f"longform_publish: incomplete queue scan for {acc}; refusing to schedule")
        for platform, cid in items:
            seen.add(platform)
            n = sum(1 for post in queued if post.get("channelId") == cid)
            already = any(p.get("episode") == slug and p.get("platform") == platform and p.get("state") in ("scheduled", "sending", "sent") for p in posts)
            after = n + int(not already)
            log(f"queue check {platform}: {n} queued + {int(not already)} new = {after}/{cap}; reserve 1 slot")
            if after >= cap: sys.exit(f"longform_publish: {platform} would have {after}/{cap} queued after scheduling; need at least one free slot")
    if seen != set(want): sys.exit(f"longform_publish: queue scan missed selected channel(s): {', '.join(sorted(set(want)-seen))}")
    log("queue check: every selected channel retains at least one free slot")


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
    ap.add_argument("--probe-only", action="store_true", help="host and verify the release asset, Buffer draft, and queues; create no scheduled posts")
    a = ap.parse_args()
    if a.probe_only and a.dry_run: sys.exit("longform_publish: --probe-only and --dry-run are mutually exclusive")
    from zoneinfo import ZoneInfo
    when = datetime.fromisoformat(a.publish_at).replace(tzinfo=ZoneInfo(a.tz)).astimezone(timezone.utc)
    if when < datetime.now(timezone.utc) + timedelta(minutes=30): sys.exit("longform_publish: --publish-at must be ≥ 30 min ahead")
    slug = a.slug; d = ROOT / "longform" / slug
    spec_path = ROOT / "longform" / f"{slug}.json"
    if not spec_path.is_file(): sys.exit(f"longform_publish: missing longform/{slug}.json — cannot run category/source dedup")
    spec = json.loads(spec_path.read_text())
    L = B.load_ledger()
    longform_dedupe_preflight(slug, spec, L)
    longform_release_dedupe_preflight(slug, spec, a.release)
    copy = json.loads((d / "copy.json").read_text()); cover = d / "cover.jpg"
    if cover.exists() and cover.stat().st_size > 2_000_000: sys.exit("longform_publish: local cover.jpg > 2 MB")
    plats = [p.strip() for p in a.channels.split(",") if p.strip()]
    log(f"{slug}: release {a.release} · publish {when.isoformat()} ({a.publish_at} {a.tz}) · channels {','.join(plats)}{' · DRY RUN' if a.dry_run else ''}")
    work = Path(a.work) / f"lf-{slug}"; work.mkdir(parents=True, exist_ok=True)
    assets = release_assets(a.release); master = work / f"{slug}.mp4"
    if f"{slug}.mp4" not in assets: sys.exit(f"longform_publish: release {a.release} has no {slug}.mp4")
    if not master.exists() or master.stat().st_size != assets[f"{slug}.mp4"]["size"]: download(assets[f"{slug}.mp4"], master)
    if not cover.exists():
        asset = assets.get(f"{slug}.jpg")
        if not asset: sys.exit(f"longform_publish: release {a.release} has neither local cover.jpg nor {slug}.jpg")
        cover = work / f"{slug}.cover.jpg"
        if not cover.exists() or cover.stat().st_size != asset["size"]: download(asset, cover)
    if cover.stat().st_size > 2_000_000: sys.exit("longform_publish: cover image > 2 MB")
    log(f"master: {master.stat().st_size / 1e6:.1f} MB · {ffprobe_duration(master):.1f} s · cover {cover.stat().st_size / 1000:.0f} KB")
    new_rows = []; social = [p for p in plats if p in ("facebook", "instagram")]; social_urls = {}
    if social:
        sm = work / f"{slug}.social.mp4"
        if not sm.exists(): social_encode(master, sm)
        if sm.stat().st_size > SOCIAL_MAX_BYTES: sys.exit("longform_publish: social asset exceeds 90 MB")
        social_urls = host_release(slug, [sm], a.dry_run)
        if not a.dry_run: buffer_draft_probe(slug, "instagram" if "instagram" in social else "facebook", social_urls[sm.name])
    if not a.dry_run: queue_preflight(slug, plats, L)
    if a.probe_only:
        log("probe complete: public release URL, Buffer draft, and selected-channel capacity checked; no posts scheduled")
        return
    if "youtube" in plats:
        have = [p for p in L.get("posts", []) if p.get("episode") == slug and p["platform"] == "youtube" and p.get("state") in ("scheduled", "sending", "sent")]
        if have: log(f"   youtube    already scheduled ({have[-1].get('post_id')}) — skip")
        else:
            row = yt_upload(slug, master, cover, copy["youtube"], when, a.dry_run)
            if row: new_rows.append(row)
    if social:
        urls = {"mp4": social_urls[sm.name]}
        new_rows += buffer_schedule(slug, copy, urls, social, when, a.dry_run)
    if new_rows and not a.dry_run:
        source_episodes = _source_ids(spec.get("episodes"))
        for row in new_rows:
            row.update({"series": spec["series"], "source_episodes": source_episodes})
        L = B.load_ledger(); L.setdefault("posts", []).extend(new_rows); B.save_ledger(L); log(f"ledger: +{len(new_rows)} row(s)")
    log("done")


if __name__ == "__main__":
    main()
