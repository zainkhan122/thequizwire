#!/usr/bin/env python3
"""YouTube enrichment after Buffer has published a Short: COVER as the custom thumbnail, the Short into its SERIES playlist
and the channel-wide playlist, backend TAGS. YouTube Data API v3 with the owner's own OAuth grant (docs/YT_API_PLAN.md).

Buffer's YouTube input carries title/description/category/privacy only — no thumbnail, no playlist, no tags (API schema
2026-10-10). This worker closes the gap. Shorts are ordinary videos to the API (no Shorts endpoint, no flag).

  python3 reelkit/yt_enrich.py auth                  # one-time device-code flow; prints the refresh token to save as YT_REFRESH_TOKEN
  python3 reelkit/yt_enrich.py whoami                # channel title, subscriber/video counts, playlist count, quota used today (1 unit)
  python3 reelkit/yt_enrich.py playlists [--dry-run] # ensure the series playlists + the channel playlist exist (ids → config/publishing.json)
  python3 reelkit/yt_enrich.py run [--dry-run]       # ledger: every sent YouTube post → thumbnail → playlists → tags (each step idempotent)
  python3 reelkit/yt_enrich.py thumb <episode> [--force]   # (re)set one Short's thumbnail, e.g. after a cover redesign

Secrets (GitHub Actions): YT_CLIENT_ID, YT_CLIENT_SECRET (OAuth client of type "TVs and Limited Input devices" in a Google Cloud
project with YouTube Data API v3 enabled and the consent screen PUBLISHED — in "Testing" refresh tokens die after 7 days),
YT_REFRESH_TOKEN (from `auth`). One scope, https://www.googleapis.com/auth/youtube, covers all three writes.
Optional GH_TOKEN: lets the cover fall back to the GitHub release asset for Shorts published before covers were hosted.

Quota (official: 10,000 units/day shared): thumbnails.set 50 · playlistItems.insert 50 · videos.update 50 · every list 1.
≈ 153 units per new Short (thumb 50 + 2 playlist checks 2 + 2 inserts 100 + tags read 1 → 50). Guarded by
config/publishing.json#youtube_api.daily_units_cap and dispatch/yt_quota.json; the run stops cleanly at the cap and resumes next time.
Thumbnails are additionally capped per run (uploadRateLimitExceeded is a documented 429) and only attempted ≥ min_age_minutes
after Buffer reports `sent` (the upload is still processing for a few minutes).

Without secrets, `run --dry-run` prints the plan offline (used by selftest). Public copy is never changed: videos.update re-sends the
existing title/description/category and only adds tags.
"""
import argparse, json, os, re, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
import experiment_tracking as ET

ROOT = Path(__file__).resolve().parents[1]
CFG_PATH = ROOT / "config/publishing.json"
LEDGER = ROOT / "dispatch/ledger.json"
QUOTA = ROOT / "dispatch/yt_quota.json"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
SCOPE = "https://www.googleapis.com/auth/youtube"
UA = "TheQuizWire-reelkit/2"
DEFAULTS = {"daily_units_cap": 6000, "thumbnails_per_run": 12, "min_age_minutes": 10, "max_cover_bytes": 2_000_000,
            "channel_playlist": "TheQuizWire · Daily Map Quiz", "channel_playlist_id": None, "thumbnails": True}


def now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")
def today():
    """YouTube's quota day resets at midnight Pacific (08:00Z PST / 07:00Z PDT), not UTC — count the same day Google counts."""
    try:
        from zoneinfo import ZoneInfo; return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    except Exception: return (datetime.now(timezone.utc) - timedelta(hours=8)).strftime("%Y-%m-%d")


class Budget(Exception): pass          # daily cap reached — stop cleanly, resume next run
class RateLimited(Exception): pass     # 429 uploadRateLimitExceeded — stop thumbnails for this run only
class Forbidden(Exception): pass       # 403 on thumbnails — channel cannot set custom thumbnails (phone verification)


def http(method, url, data=None, headers=None, form=False, raw=None):
    """Returns (status, json|{}). `raw` = (bytes, content_type) for media uploads."""
    body = None; h = {"User-Agent": UA, **(headers or {})}
    if raw is not None: body, h["Content-Type"] = raw[0], raw[1]
    elif data is not None:
        body = urllib.parse.urlencode(data).encode() if form else json.dumps(data).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
    r = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            t = resp.read(); return resp.status, (json.loads(t) if t else {})
    except urllib.error.HTTPError as e:
        t = e.read()
        try: return e.code, json.loads(t)
        except ValueError: return e.code, {"raw": t[:300].decode(errors="replace")}


def fetch(url, limit=60_000_000):
    r = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(r, timeout=120) as resp: return resp.status, resp.read(limit + 1)
    except urllib.error.HTTPError as e: return e.code, b""
    except (urllib.error.URLError, TimeoutError): return 0, b""


def cfg():
    c = json.loads(CFG_PATH.read_text()); c.setdefault("youtube_api", {})
    for k, v in DEFAULTS.items(): c["youtube_api"].setdefault(k, v)
    return c


def creds(required=True):
    cid, sec, rt = os.environ.get("YT_CLIENT_ID"), os.environ.get("YT_CLIENT_SECRET"), os.environ.get("YT_REFRESH_TOKEN")
    if required and not (cid and sec): sys.exit("yt_enrich: YT_CLIENT_ID / YT_CLIENT_SECRET missing")
    return cid, sec, rt


def access_token():
    cid, sec, rt = creds()
    if not rt: sys.exit("yt_enrich: YT_REFRESH_TOKEN missing — run `yt_enrich.py auth` once")
    st, d = http("POST", "https://oauth2.googleapis.com/token", {"client_id": cid, "client_secret": sec, "refresh_token": rt, "grant_type": "refresh_token"}, form=True)
    if st != 200 or "access_token" not in d:
        why = d.get("error_description") or d.get("error") or d
        if d.get("error") == "invalid_grant":
            print("::error::YouTube refresh token rejected (invalid_grant): revoked, or the OAuth consent screen is still in 'Testing' (tokens expire after 7 days). "
                  "Publish the consent screen, then re-run `YT_CLIENT_ID=… YT_CLIENT_SECRET=… python3 reelkit/yt_enrich.py auth` and update YT_REFRESH_TOKEN. docs/YT_API_PLAN.md Phase A.")
        sys.exit(f"yt_enrich: token refresh failed ({st}): {why}")
    return d["access_token"]


# ---------------------------------------------------------------- quota ledger
def quota_load():
    q = json.loads(QUOTA.read_text()) if QUOTA.exists() else {}
    return q if q.get("date") == today() else {"date": today(), "units": 0, "runs": 0}


def quota_save(q, extra=None):
    q.update(extra or {}); QUOTA.write_text(json.dumps(q, indent=1) + "\n")


# ---------------------------------------------------------------- API client
class YT:
    def __init__(self, dry=False, offline=False, cap=None):
        self.dry, self.offline, self.units = dry, offline, 0
        self.q = quota_load(); self.cap = cap if cap is not None else DEFAULTS["daily_units_cap"]
        self.tok = None if offline else access_token()

    def spent(self): return self.q["units"] + self.units

    def _charge(self, cost):
        if self.spent() + cost > self.cap: raise Budget(f"daily cap {self.cap} units: {self.spent()} used today")
        self.units += cost

    def call(self, method, path, params=None, data=None, cost=1, raw=None, base=API):
        url = f"{base}/{path}?{urllib.parse.urlencode(params or {}, doseq=True)}"
        if self.offline or (self.dry and method != "GET"):
            print(f"   DRY {method} {path} {('<%d bytes>' % len(raw[0])) if raw else json.dumps(data)[:120]}"); return {}
        self._charge(cost)
        for i in range(3):
            st, d = http(method, url, data, {"Authorization": f"Bearer {self.tok}"}, raw=raw)
            if st in (200, 204): return d
            reason = ((d.get("error") or {}).get("errors") or [{}])[0].get("reason", "")
            msg = json.dumps(d).lower()
            if st in (403, 429) and ("quotaexceeded" in msg or "dailylimitexceeded" in msg): raise Budget(f"API says quota exceeded ({reason})")
            if st == 429 and reason == "uploadRateLimitExceeded": raise RateLimited("thumbnails: uploadRateLimitExceeded")
            if st == 403 and path.startswith("thumbnails"): raise Forbidden(f"thumbnails: {reason or 'forbidden'} — channel may lack custom-thumbnail permission (phone verification)")
            if (st >= 500 or (st == 409 and "service_unavailable" in msg)) and i < 2: time.sleep(5 * (i + 1)); continue   # transient
            raise RuntimeError(f"{method} {path} → {st}: {json.dumps(d)[:300]}")
        raise RuntimeError("retries exhausted")

    # reads (1 unit)
    def whoami(self):
        d = self.call("GET", "channels", {"part": "snippet,statistics,contentDetails", "mine": "true"})
        return (d.get("items") or [{}])[0]

    def uploads_playlist(self):
        return self.whoami().get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")

    def recent_uploads(self, n=50):
        up = self.uploads_playlist()
        if not up: return []
        d = self.call("GET", "playlistItems", {"part": "snippet", "playlistId": up, "maxResults": n})
        return [(i["snippet"]["resourceId"]["videoId"], i["snippet"]["title"], i["snippet"]["publishedAt"]) for i in d.get("items", [])]

    def my_playlists(self):
        out, tok = [], None
        while True:
            d = self.call("GET", "playlists", {"part": "snippet", "mine": "true", "maxResults": 50, **({"pageToken": tok} if tok else {})})
            out += [(p["id"], p["snippet"]["title"]) for p in d.get("items", [])]
            tok = d.get("nextPageToken")
            if not tok: return out

    def in_playlist(self, pid, vid):
        try: d = self.call("GET", "playlistItems", {"part": "id", "playlistId": pid, "videoId": vid, "maxResults": 1})
        except RuntimeError as e:
            if "404" in str(e): return None            # freshly created playlists 404 for a while (eventual consistency) — treat as "not in it"
            raise
        items = d.get("items") or []
        return items[0]["id"] if items else None

    def video(self, vid):
        d = self.call("GET", "videos", {"part": "snippet,status", "id": vid})
        return (d.get("items") or [None])[0]

    # writes (50 units)
    def create_playlist(self, title, description):
        d = self.call("POST", "playlists", {"part": "snippet,status"}, {"snippet": {"title": title, "description": description}, "status": {"privacyStatus": "public"}}, cost=50)
        return d.get("id", "<dry>")

    def add_to_playlist(self, pid, vid):
        for i in range(3):
            try:
                d = self.call("POST", "playlistItems", {"part": "snippet"}, {"snippet": {"playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": vid}}}, cost=50)
                return d.get("id", "<dry>")
            except RuntimeError as e:
                if "404" in str(e) and i < 2: time.sleep(5 * (i + 1)); continue   # new playlist not yet visible to writes
                raise

    def set_thumbnail(self, vid, jpg: bytes):
        d = self.call("POST", "thumbnails/set", {"videoId": vid, "uploadType": "media"}, cost=50, raw=(jpg, "image/jpeg"), base=UPLOAD)
        return ((d.get("items") or [{}])[0].get("high") or {}).get("url") or ("<dry>" if self.dry or self.offline else "")

    def add_tags(self, vid, tags, sn=None):
        sn = sn or (self.video(vid) or {}).get("snippet")
        if not sn: return False
        have = [t.lower() for t in sn.get("tags", [])]
        new = [t for t in tags if t.lower() not in have]
        if not new: return False
        merged = (sn.get("tags") or []) + new
        while sum(len(t) + 2 for t in merged) > 480: merged.pop()                   # the tags field is capped at 500 chars
        body = {"id": vid, "snippet": {"title": sn["title"], "description": sn.get("description", ""), "categoryId": sn.get("categoryId", "27"), "tags": merged,
                                       **({"defaultLanguage": sn["defaultLanguage"]} if sn.get("defaultLanguage") else {})}}
        self.call("PUT", "videos", {"part": "snippet"}, body, cost=50); return True


# ---------------------------------------------------------------- helpers
def video_id_from(link):
    if not link: return None
    m = urllib.parse.urlparse(link)
    if "youtu.be" in m.netloc: return m.path.strip("/").split("/")[0] or None
    if "/shorts/" in m.path: return m.path.split("/shorts/")[1].split("/")[0]
    q = urllib.parse.parse_qs(m.query); return (q.get("v") or [None])[0]


def series_of(c, ep):
    return next((s for s in c["series"] if (ROOT / "series" / s / ep).exists()), None)


def is_jpeg(b): return len(b) > 4 and b[:3] == b"\xff\xd8\xff"


def cover_bytes(row, ep_dir, limit, log=print):
    """Cover JPG for a ledger row: hosted sidecar (media_url .mp4 → _cover.jpg) → GitHub release asset → regenerate from the hosted MP4."""
    stem = Path(urllib.parse.urlparse(row.get("media_url") or "").path).stem
    if ep_dir and (Path(ep_dir) / "cover" / "spec.json").exists():                                 # approved bespoke cover (owner rule 2026-11-20) wins over any hosted/rendered copy
        try:                                                                                        # (no PIL here: CI runs this without reelkit deps)
            loc = Path(ep_dir) / "cover" / "cover.jpg"; url = json.loads((Path(ep_dir) / "cover" / "spec.json").read_text()).get("cover_url")
            if loc.exists(): b = loc.read_bytes()
            elif url:
                hdr = {"User-Agent": UA} if "UA" in globals() else {}
                if "api.github.com" in url:
                    tok = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
                    hdr.update({"Authorization": f"Bearer {tok}", "Accept": "application/octet-stream"})
                with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=120) as r: b = r.read()
            else: b = None
            if b and is_jpeg(b) and len(b) <= limit: return b, "approved"
            log(f"      approved cover unavailable: {'not a JPEG/too big' if b else 'no cover.jpg / cover_url'}")
        except Exception as e: log(f"      approved cover unavailable: {e}")
    if row.get("media_url"):
        url = row["media_url"][:-4] + "_cover.jpg" if row["media_url"].endswith(".mp4") else None
        if url:
            st, b = fetch(url, limit)
            if st == 200 and is_jpeg(b) and len(b) <= limit: return b, "hosted"
    tok = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if tok and stem:
        repo = os.environ.get("GITHUB_REPOSITORY", "zainkhan122/thequizwire")
        for page in (1, 2, 3):
            st, d = http("GET", f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}", headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"})
            if st != 200 or not d: break
            for rel in d:
                for a in rel.get("assets", []):
                    if a["name"] == f"{stem}_cover.jpg":
                        st2, b = fetch(a["browser_download_url"], limit)
                        if st2 == 200 and is_jpeg(b) and len(b) <= limit: return b, f"release {rel['tag_name']}"
    if row.get("media_url") and ep_dir and (ep_dir / "episode.json").exists():
        st, mp4 = fetch(row["media_url"])
        if st == 200 and mp4:
            with tempfile.TemporaryDirectory() as td:
                v = Path(td) / "final.mp4"; v.write_bytes(mp4); j = Path(td) / "cover.jpg"
                r = subprocess.run([sys.executable, str(ROOT / "reelkit/cover.py"), str(ep_dir), "--video", str(v), "--jpg", str(j), "--out", str(Path(td) / "cover.png")], capture_output=True, text=True)
                if r.returncode == 0 and j.exists():
                    b = j.read_bytes()
                    if is_jpeg(b) and len(b) <= limit: return b, "regenerated"
                log(f"      cover regen failed: {(r.stderr or r.stdout).strip()[-160:]}")
    if ep_dir and (ep_dir / "episode.json").exists():
        # media pruned from Pages/releases (early episodes): build the cover from the episode alone on the brand background —
        # the question, options and timer are the thumbnail; still far better than YouTube's auto-picked frame.
        with tempfile.TemporaryDirectory() as td:
            j = Path(td) / "cover.jpg"
            r = subprocess.run([sys.executable, str(ROOT / "reelkit/cover.py"), str(ep_dir), "--jpg", str(j), "--out", str(Path(td) / "cover.png")], capture_output=True, text=True)
            if r.returncode == 0 and j.exists():
                b = j.read_bytes()
                if is_jpeg(b) and len(b) <= limit: return b, "regenerated (no media, brand background)"
            log(f"      cover fallback failed: {(r.stderr or r.stdout).strip()[-160:]}")
    return None, "none"


def ensure_playlist(yt, c, title, description, holder, key, cache):
    pid = holder.get(key)
    if pid and not str(pid).startswith("<"): return pid
    if cache.get("_have") is None: cache["_have"] = {t: i for i, t in yt.my_playlists()}
    pid = cache["_have"].get(title) or yt.create_playlist(title, description)
    cache["_have"][title] = pid                                                   # one create per title per run, even in dry mode
    if pid and not str(pid).startswith("<"): holder[key] = pid
    return pid


def resolve_video_id(yt, p, uploads_cache):
    vid = p.get("yt_video_id") or video_id_from(p.get("external_link"))
    if vid: return vid
    if uploads_cache.get("_u") is None: uploads_cache["_u"] = yt.recent_uploads()
    title = (p.get("title") or "").strip()
    hit = [v for v, t, _ in uploads_cache["_u"] if t.strip() == title] if title else []
    return hit[0] if len(hit) == 1 else None


def age_minutes(p):
    t = (p.get("created_at") if str(p.get("post_id", "")).startswith("yt:") else None) or p.get("sent_at") or p.get("due_at")   # direct uploads: age since upload, not since the future publishAt
    if not t: return 0
    try: return (datetime.now(timezone.utc) - datetime.fromisoformat(t.replace("Z", "+00:00"))).total_seconds() / 60
    except ValueError: return 0


def enrich_rows(L):
    """YouTube rows `run` works on: Buffer-published videos (state sent) AND direct uploads (post_id yt:…, state scheduled
    until publishAt) — the latter were invisible before 11-28, so a scheduled Short premiered with no cover. Order: direct
    uploads by soonest publishAt first (cover must be on before the premiere), then published videos newest first."""
    rows = [p for p in L["posts"] if p["platform"] == "youtube" and (p.get("state") == "sent" or (p.get("state") == "scheduled" and str(p.get("post_id", "")).startswith("yt:")))]
    sch = sorted([p for p in rows if p.get("state") == "scheduled"], key=lambda p: p.get("due_at") or "")
    pub = sorted([p for p in rows if p.get("state") != "scheduled"], key=lambda p: p.get("sent_at") or p.get("due_at") or "", reverse=True)
    return sch + pub


def steps_for(p, A):
    """Which of thumb/series/channel/tags a row still needs. Legacy rows (v1 `enriched_at`) already have series playlist + tags."""
    if p.get("enriched_at") and not p.get("yt_series_item"):
        p["yt_series_item"] = "legacy"; p["yt_tags_at"] = p["enriched_at"]
    s = []
    if A["thumbnails"] and not p.get("yt_thumbnail_at") and not p.get("yt_thumbnail_error"): s.append("thumb")
    if not p.get("yt_series_item"): s.append("series")
    if A.get("channel_playlist") and not p.get("yt_channel_item"): s.append("channel")   # owner 2026-11-18: series playlists only unless a channel list is configured
    if not p.get("yt_tags_at"): s.append("tags")
    return s


EST = {"thumb": 50, "series": 51, "channel": 51, "tags": 51}


# ---------------------------------------------------------------- commands
def cmd_auth(a):
    cid, sec, _ = creds()
    st, d = http("POST", "https://oauth2.googleapis.com/device/code", {"client_id": cid, "scope": SCOPE}, form=True)
    if st != 200: sys.exit(f"device code failed ({st}): {d}")
    print(f"\n1. Open {d['verification_url']}\n2. Enter code: {d['user_code']}\n3. Sign in with the TheQuizWire channel's Google account and allow YouTube access.\n(waiting up to {d['expires_in'] // 60} min)")
    t0 = time.time(); iv = int(d.get("interval", 5))
    while time.time() - t0 < int(d["expires_in"]):
        time.sleep(iv)
        st, r = http("POST", "https://oauth2.googleapis.com/token", {"client_id": cid, "client_secret": sec, "device_code": d["device_code"], "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}, form=True)
        if st == 200 and r.get("refresh_token"):
            print("\nAuthorised. Save this as the GitHub secret YT_REFRESH_TOKEN (shown once, not stored here):\n" + r["refresh_token"] + "\n"); return
        if r.get("error") == "slow_down": iv += 5
        elif r.get("error") not in ("authorization_pending", None): sys.exit(f"auth failed: {r}")
    sys.exit("auth timed out")


def cmd_whoami(a):
    c = cfg(); A = c["youtube_api"]; yt = YT(cap=A["daily_units_cap"])
    ch = yt.whoami(); sn, stt = ch.get("snippet", {}), ch.get("statistics", {})
    pls = yt.my_playlists()
    print(f"channel: {sn.get('title')} ({ch.get('id')}) · {stt.get('subscriberCount')} subs · {stt.get('videoCount')} videos · {len(pls)} playlists")
    for pid, t in pls: print(f"   {pid}  {t}")
    print(f"quota today: {yt.spent()} / {A['daily_units_cap']} units (this call {yt.units})")
    quota_save(yt.q, {"units": yt.spent()})


def cmd_playlists(a):
    c = cfg(); A = c["youtube_api"]; yt = YT(a.dry_run, cap=A["daily_units_cap"]); cache = {}
    for slug, S in c["series"].items():
        pid = ensure_playlist(yt, c, S["playlist"], f"{S['name']} — a new {S['topic']} every day from TheQuizWire. More at {c['channel']['site']}", S, "playlist_id", cache)
        print(f"   {S['playlist']!r} → {pid}")
    pid = ensure_playlist(yt, c, A["channel_playlist"], f"Every TheQuizWire Short in one list — guess before the map reveals it. {c['channel']['site']}", A, "channel_playlist_id", cache)
    print(f"   {A['channel_playlist']!r} → {pid}")
    if not a.dry_run:
        CFG_PATH.write_text(json.dumps(c, indent=1, ensure_ascii=False) + "\n"); quota_save(yt.q, {"units": yt.spent()})
    print(f"yt_enrich: playlists ok · {yt.units} quota units")


def cmd_audit(a):
    """List every playlist on the channel with item counts, flag duplicate titles; cost ≈ 1 unit per 50 playlists."""
    c = cfg(); A = c["youtube_api"]; yt = YT(cap=A["daily_units_cap"]); tok = None; rows = []
    while True:
        d = yt.call("GET", "playlists", {"part": "snippet,contentDetails", "mine": "true", "maxResults": 50, **({"pageToken": tok} if tok else {})})
        rows += [(p["id"], p["snippet"]["title"], p["contentDetails"]["itemCount"], p["snippet"]["publishedAt"][:10]) for p in d.get("items", [])]
        tok = d.get("nextPageToken")
        if not tok: break
    ours = {S["playlist_id"]: slug for slug, S in c["series"].items() if S.get("playlist_id")}; ours[A.get("channel_playlist_id")] = "channel"
    for pid, t, n, dt in sorted(rows, key=lambda r: r[1].lower()):
        print(f"   {pid:36} {n:4d} items  {dt}  {t}" + (f"   ← config:{ours[pid]}" if pid in ours else ""))
    titles = {}
    for pid, t, n, dt in rows: titles.setdefault(re.sub(r"[^a-z]", "", t.lower()), []).append(pid)
    for k, v in titles.items():
        if len(v) > 1: print(f"   DUPLICATE title group: {v}")
    print(f"yt_enrich: audit {len(rows)} playlists · {yt.units} units")


def cmd_merge(a, yt=None):
    """Move every item of playlist SRC into playlist DST (skip items already there), then delete SRC; update config/ledger ids.
    Cost: 1 unit per 50 reads + 50 per insert + 50 for the delete."""
    c = cfg(); A = c["youtube_api"]; yt = yt or YT(a.dry_run, cap=A["daily_units_cap"]); src, dst = a.src, a.dst
    def items(pid):
        out, tok = [], None
        while True:
            d = yt.call("GET", "playlistItems", {"part": "snippet", "playlistId": pid, "maxResults": 50, **({"pageToken": tok} if tok else {})})
            out += [(i["id"], i["snippet"]["resourceId"]["videoId"]) for i in d.get("items", [])]
            tok = d.get("nextPageToken")
            if not tok: return out
    if dst == "-":                                                                   # plain delete (no destination)
        if not a.dry_run: yt.call("DELETE", "playlists", {"id": src}, cost=50)
        L = json.loads(LEDGER.read_text())
        for p in L["posts"]:
            if A.get("channel_playlist_id") == src: p.pop("yt_channel_item", None)
        if A.get("channel_playlist_id") == src: A["channel_playlist_id"] = None; A["channel_playlist"] = None
        if not a.dry_run:
            LEDGER.write_text(json.dumps(L, indent=1, ensure_ascii=False) + "\n"); CFG_PATH.write_text(json.dumps(c, indent=1, ensure_ascii=False) + "\n"); quota_save(yt.q, {"units": yt.spent()})
        print(f"yt_enrich: deleted playlist {src} · {yt.units} units"); return
    have = {v for _, v in items(dst)}; moved = 0
    for _, vid in items(src):
        if vid in have: continue
        yt.add_to_playlist(dst, vid); have.add(vid); moved += 1
    if not a.dry_run: yt.call("DELETE", "playlists", {"id": src}, cost=50)
    L = json.loads(LEDGER.read_text()); n = 0
    for p in L["posts"]:
        for k in ("yt_playlist_id",):
            if p.get(k) == src: p[k] = dst; p.pop("yt_series_item", None); n += 1
        if p.get("yt_channel_item") and A.get("channel_playlist_id") == src: p.pop("yt_channel_item", None)
    for slug, S in c["series"].items():
        if S.get("playlist_id") == src: S["playlist_id"] = dst
    if A.get("channel_playlist_id") == src: A["channel_playlist_id"] = dst
    if not a.dry_run:
        LEDGER.write_text(json.dumps(L, indent=1, ensure_ascii=False) + "\n"); CFG_PATH.write_text(json.dumps(c, indent=1, ensure_ascii=False) + "\n")
        quota_save(yt.q, {"units": yt.spent()})
    print(f"yt_enrich: merged {src} → {dst}: {moved} item(s) moved, {src} deleted, {n} ledger row(s) repointed · {yt.units} units")


def cmd_thumb(a):
    c = cfg(); A = c["youtube_api"]; L = json.loads(LEDGER.read_text()); ep = Path(a.episode).name
    rows = [p for p in L["posts"] if p["platform"] == "youtube" and p["episode"] == ep and (p.get("state") == "sent" or p.get("yt_video_id"))]   # sent, or direct-uploaded + scheduled (publishAt)
    if not rows: sys.exit(f"yt_enrich: no sent/uploaded YouTube post for {ep}")
    p = rows[-1]; yt = YT(a.dry_run, cap=A["daily_units_cap"])
    vid = resolve_video_id(yt, p, {})
    if not vid: sys.exit("yt_enrich: video id unknown")
    if p.get("yt_thumbnail_at") and not a.force: sys.exit(f"yt_enrich: thumbnail already set {p['yt_thumbnail_at']} — use --force")
    slug = series_of(c, ep); b, src = cover_bytes(p, ROOT / "series" / slug / ep if slug else None, A["max_cover_bytes"])
    if not b: sys.exit("yt_enrich: no cover available")
    url = yt.set_thumbnail(vid, b)
    p.update({"yt_video_id": vid, "yt_thumbnail_at": now(), "yt_thumbnail_src": src}); p.pop("yt_thumbnail_error", None)
    if not a.dry_run: LEDGER.write_text(json.dumps(L, indent=1, ensure_ascii=False) + "\n"); quota_save(yt.q, {"units": yt.spent()})
    print(f"   {ep}: thumbnail set from {src} ({len(b) // 1024} KB) → {url}\nyt_enrich: {yt.units} quota units")


def cmd_run(a):
    c = cfg(); A = c["youtube_api"]; L = json.loads(LEDGER.read_text()) if LEDGER.exists() else {"posts": []}
    cid, sec, rt = creds(required=False); offline = a.dry_run and not (cid and sec and rt)
    if offline: print("yt_enrich: no YT_* secrets — offline plan only")
    # Buffer-published videos (state sent) AND direct uploads (post_id yt:…, state scheduled until publishAt) — the latter were
    # invisible to `run` before 11-28, so a scheduled Short had no cover until it flipped to sent. Order: direct uploads by
    # soonest publishAt first (cover must be on before the premiere), then published videos newest first.
    rows = enrich_rows(L)
    todo = [(p, steps_for(p, A)) for p in rows]; todo = [(p, s) for p, s in todo if s]
    if not todo and not (ROOT / "dispatch/yt_merges.json").exists(): print("yt_enrich: nothing to do"); return
    est = sum(EST[s] for _, ss in todo for s in ss)
    print(f"yt_enrich: {len(todo)} video(s) with work · estimate {est} units · cap {A['daily_units_cap']}/day · thumbnails ≤ {A['thumbnails_per_run']}/run")
    # enrichment is nice-to-have; uploads are the product → `run` stops upload_reserve units short of the cap so the day's
    # 1–3 direct uploads (1600 units each) always fit even after thumbnails/playlists/stats ran first.
    yt = YT(a.dry_run, offline=offline, cap=max(0, A["daily_units_cap"] - A.get("upload_reserve", 3300))); cache = {}; done = {"thumb": 0, "series": 0, "channel": 0, "tags": 0}
    thumbs_open, stopped = True, None
    MQ = ROOT / "dispatch/yt_merges.json"                      # queued playlist merges (owner 2026-11-18: duplicates → owner's lists), run first
    if MQ.exists():
        q = json.loads(MQ.read_text()); left = []
        for m in q:
            try: cmd_merge(argparse.Namespace(src=m["src"], dst=m["dst"], dry_run=a.dry_run), yt=yt); c = cfg()
            except Budget as e: left.append(m); print(f"::notice::merge {m['src']}→{m['dst']} waits for quota ({e})"); left += [x for x in q if x is not m and x not in left]; break
            except Exception as e: print(f"::warning::merge {m['src']}→{m['dst']} failed: {str(e)[:200]}"); left.append(m)
        if not a.dry_run: (MQ.write_text(json.dumps(left, indent=1) + "\n") if left else MQ.unlink())
        L = json.loads(LEDGER.read_text()); rows = enrich_rows(L)
        todo = [(p, steps_for(p, A)) for p in rows]; todo = [(p, s) for p, s in todo if s]
    try:
        for p, steps in todo:
            try:
                ep = p["episode"]; slug = series_of(c, ep); S = c["series"].get(slug) if slug else None
                if not S: print(f"   {ep}: series unknown — skip"); continue
                vid = resolve_video_id(yt, p, cache)
                if not vid: print(f"   {ep}: video id not found yet (no externalLink, no unique title match) — retry later"); continue
                p["yt_video_id"] = vid; out = []
                if "thumb" in steps:
                    if age_minutes(p) < A["min_age_minutes"] and not offline: out.append("thumb: too fresh, next run")
                    elif not thumbs_open or done["thumb"] >= A["thumbnails_per_run"]: out.append("thumb: deferred (per-run cap)")
                    else:
                        b, src = cover_bytes(p, ROOT / "series" / slug / ep, A["max_cover_bytes"]) if not offline else (b"\xff\xd8\xff", "offline")
                        if not b: out.append("thumb: NO COVER (hosted/release/regen all failed)")
                        else:
                            try:
                                yt.set_thumbnail(vid, b); p.update({"yt_thumbnail_at": now(), "yt_thumbnail_src": src}); done["thumb"] += 1; out.append(f"thumb set ({src})")
                            except RateLimited as e: thumbs_open = False; out.append(f"thumb: {e} — rest next run")
                            except Forbidden as e: p["yt_thumbnail_error"] = str(e)[:200]; print(f"::warning::{ep}: {e}"); out.append("thumb: forbidden (see warning)")
                if "series" in steps and not S.get("playlist_id"):
                    out.append("series playlist: none configured (owner creates it; config/publishing.json playlist_id)"); p["yt_series_item"] = "no-playlist"
                elif "series" in steps:
                    pid = ensure_playlist(yt, c, S["playlist"], f"{S['name']} — a new {S['topic']} every day from TheQuizWire.", S, "playlist_id", cache)
                    item = yt.in_playlist(pid, vid) or yt.add_to_playlist(pid, vid); p.update({"yt_playlist_id": pid, "yt_series_item": item}); done["series"] += 1; out.append("series playlist")
                if "channel" in steps:
                    pid = ensure_playlist(yt, c, A["channel_playlist"], f"Every TheQuizWire Short in one list — guess before the map reveals it. {c['channel']['site']}", A, "channel_playlist_id", cache)
                    item = yt.in_playlist(pid, vid) or yt.add_to_playlist(pid, vid); p.update({"yt_channel_item": item}); done["channel"] += 1; out.append("channel playlist")
                if "tags" in steps:
                    kit = ROOT / "series" / slug / ep / "out/postkit.json"
                    tags = (json.loads(kit.read_text())["youtube"].get("keywords") if kit.exists() else None) or S.get("keywords", [])
                    tagged = yt.add_tags(vid, tags) if tags else False
                    p["yt_tags_at"] = now(); done["tags"] += 1; out.append("tags added" if tagged else "tags unchanged")
                print(f"   {ep} ({vid}): " + " · ".join(out))
            except (Budget, RateLimited): raise
            except Exception as e:                       # one video must not abort the whole run (409 SERVICE_UNAVAILABLE etc.)
                p["yt_error"] = f"{now()} {str(e)[:160]}"; print(f"::warning::{ep} ({vid}): {str(e)[:200]} — retried next run")
    except Budget as e:
        stopped = str(e); print(f"::notice::yt_enrich stopped at the quota cap — {e}; remaining work resumes next run")
    finally:
        if not a.dry_run:
            LEDGER.write_text(json.dumps(L, indent=1, ensure_ascii=False) + "\n"); CFG_PATH.write_text(json.dumps(c, indent=1, ensure_ascii=False) + "\n")
            quota_save(yt.q, {"units": yt.spent(), "runs": yt.q.get("runs", 0) + 1, "last_run": now()})
    left = sum(1 for p, _ in todo if steps_for(p, A))
    print(f"yt_enrich: thumbnails {done['thumb']} · series items {done['series']} · channel items {done['channel']} · tags {done['tags']} · {yt.units} units this run, {yt.spent()} today · {left} video(s) still pending" + (f" · stopped: {stopped}" if stopped else ""))


def cmd_upload(a):
    """Direct YouTube Data API upload (videos.insert, 1600 units) scheduled via publishAt — the path for a short Buffer refuses
    (its YouTube channel has a 2 posts/day cap). The video is uploaded PRIVATE with status.publishAt; YouTube flips it public at
    that instant. Copy comes from out/postkit.json (same text Buffer would post); cover set as thumbnail; series playlist added;
    ledger row {platform: youtube, state: scheduled, provider: youtube-direct} so a later Buffer dispatch skips the channel."""
    c = cfg(); A = c["youtube_api"]; ep_dir = Path(a.episode); ep = ep_dir.name; slug = series_of(c, ep); S = c["series"].get(slug) if slug else None
    kit_p = ep_dir / "out/postkit.json"
    if not kit_p.exists():                                                        # clean checkout (Actions): build the copy, gate included
        r = subprocess.run([sys.executable, str(ROOT / "reelkit/postkit.py"), "build", str(ep_dir)], capture_output=True, text=True)
        if r.returncode or not kit_p.exists(): sys.exit(f"yt_enrich: postkit build failed:\n{(r.stdout + r.stderr)[-600:]}")
    y = json.loads(kit_p.read_text())["youtube"]
    L = json.loads(LEDGER.read_text()) if LEDGER.exists() else {"posts": []}
    have = [p for p in L["posts"] if p["episode"] == ep and p["platform"] == "youtube" and p.get("state") in ("scheduled", "sent", "sending")]
    if have and not a.force: sys.exit(f"yt_enrich: {ep} already has a YouTube post ({have[-1].get('post_id')}, {have[-1]['state']}) — use --force to upload anyway")
    when = datetime.fromisoformat(a.publish_at.replace("Z", "+00:00")).astimezone(timezone.utc)
    if when < datetime.now(timezone.utc) + timedelta(minutes=15): sys.exit("yt_enrich: --publish-at must be ≥ 15 min in the future")
    st, media = fetch(a.media_url, limit=200_000_000)
    if st != 200 or len(media) < 100_000 or media[4:8] not in (b"ftyp", b"moov"): sys.exit(f"yt_enrich: media fetch failed ({st}, {len(media)} bytes) — {a.media_url}")
    body = {"snippet": {"title": y["title"], "description": y["description"], "tags": (y.get("keywords") or [])[:30], "categoryId": y.get("categoryId", "27"),
                        "defaultLanguage": "en", "defaultAudioLanguage": "en"},
            "status": {"privacyStatus": "private", "publishAt": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "selfDeclaredMadeForKids": bool(y.get("madeForKids", False)),
                       "embeddable": bool(y.get("embeddable", True)), "license": y.get("license", "youtube"), "containsSyntheticMedia": bool(y.get("isAiGenerated", False))}}
    print(f"upload: {ep} · {len(media) // 1024 // 1024} MB · publishAt {body['status']['publishAt']} · title \"{y['title']}\"")
    yt = YT(a.dry_run, offline=a.dry_run and not all(creds(required=False)), cap=A["daily_units_cap"])
    if a.dry_run: print("   DRY videos.insert (1600 units) + thumbnails.set (50) + playlistItems.insert (50)"); return
    yt._charge(1600)
    params = urllib.parse.urlencode({"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "true" if y.get("notifySubscribers", True) else "false"})
    r = urllib.request.Request(f"{UPLOAD}/videos?{params}", data=json.dumps(body).encode(), method="POST",
                               headers={"Authorization": f"Bearer {yt.tok}", "Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": "video/mp4",
                                        "X-Upload-Content-Length": str(len(media)), "User-Agent": UA})
    try:
        with urllib.request.urlopen(r, timeout=120) as resp: loc = resp.headers.get("Location")
    except urllib.error.HTTPError as e: sys.exit(f"yt_enrich: resumable session refused ({e.code}): {e.read()[:400].decode(errors='replace')}")
    if not loc: sys.exit("yt_enrich: no upload session URL")
    vid = None
    for i in range(3):
        r = urllib.request.Request(loc, data=media, method="PUT", headers={"Authorization": f"Bearer {yt.tok}", "Content-Type": "video/mp4", "Content-Length": str(len(media)), "User-Agent": UA})
        try:
            with urllib.request.urlopen(r, timeout=900) as resp: d = json.loads(resp.read() or b"{}"); vid = d.get("id"); break
        except urllib.error.HTTPError as e:
            raw = e.read()[:400].decode(errors="replace")
            if e.code >= 500 and i < 2: time.sleep(10 * (i + 1)); continue
            sys.exit(f"yt_enrich: upload failed ({e.code}): {raw}")
    if not vid: sys.exit("yt_enrich: upload returned no video id")
    link = f"https://youtu.be/{vid}"; print(f"   uploaded → {link} (private until publishAt)")
    row = {"episode": ep, "platform": "youtube", "post_id": f"yt:{vid}", "channel_id": c["buffer"]["channels"]["youtube"]["buffer_id"], "state": "scheduled",
           "media_url": a.media_url, "due_at": body["status"]["publishAt"], "created_at": now(), "recorded_at": now(), "title": y["title"], "account": "YT_OAUTH",
           "provider": "youtube-direct", "yt_video_id": vid, "external_link": link, "yt_tags_at": now(),
           "measurement": ET.ledger_measurement(c, ep_dir, ep, "youtube", body["status"]["publishAt"])}
    out = []
    try:
        # 11-28: a thumbnails.set fired seconds after videos.insert returns 200 but YouTube drops it while the upload is still
        # processing — four scheduled Shorts showed no cover. Leave yt_thumbnail_at unset: `run` (publish-sync, 3×/day) sets
        # the approved cover once the video is ≥ min_age_minutes old, exactly like Buffer-published videos.
        out.append("thumb: set by publish-sync once processed")
    except Exception as e: out.append(f"thumb: {str(e)[:120]}")
    try:
        if S:
            pid = ensure_playlist(yt, c, S["playlist"], f"{S['name']} — a new {S['topic']} every day from TheQuizWire.", S, "playlist_id", {})
            item = yt.in_playlist(pid, vid) or yt.add_to_playlist(pid, vid); row.update({"yt_playlist_id": pid, "yt_series_item": item}); out.append(f"playlist {S['playlist']}")
    except Exception as e: out.append(f"playlist: {str(e)[:120]}")
    L["posts"].append(row); LEDGER.write_text(json.dumps(L, indent=1, ensure_ascii=False) + "\n"); CFG_PATH.write_text(json.dumps(c, indent=1, ensure_ascii=False) + "\n")
    quota_save(yt.q, {"units": yt.spent(), "last_run": now()})
    print(f"   {ep} ({vid}): scheduled {body['status']['publishAt']} · " + " · ".join(out) + f"\nyt_enrich: {yt.units} quota units")


def main():
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("auth"); sp.add_parser("whoami")
    for n in ("run", "playlists"): sp.add_parser(n).add_argument("--dry-run", action="store_true")
    sp.add_parser("audit"); m = sp.add_parser("merge"); m.add_argument("src"); m.add_argument("dst"); m.add_argument("--dry-run", action="store_true")
    t = sp.add_parser("thumb"); t.add_argument("episode"); t.add_argument("--force", action="store_true"); t.add_argument("--dry-run", action="store_true")
    u = sp.add_parser("upload"); u.add_argument("episode"); u.add_argument("--media-url", required=True); u.add_argument("--publish-at", required=True, help="ISO-8601 UTC, e.g. 2026-11-21T00:00:00Z"); u.add_argument("--force", action="store_true"); u.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(); {"upload": cmd_upload, "auth": cmd_auth, "whoami": cmd_whoami, "run": cmd_run, "playlists": cmd_playlists, "thumb": cmd_thumb, "audit": cmd_audit, "merge": cmd_merge}[a.cmd](a)


if __name__ == "__main__":
    main()
