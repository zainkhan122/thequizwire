#!/usr/bin/env python3
"""Scheduler health report — the one place that says whether the pipeline is actually working, without anyone opening Actions.

Checks (OK / WARN / FAIL), prints a Markdown report, exits 1 if anything FAILed (so GitHub emails the owner):
  1. plan      — today's episodes were picked (dispatch/daily.json) once the 07:00Z run should have happened
  2. dispatch  — every planned episode of the last 2 days has a ledger post (or a pending row) on every enabled channel
  3. coverage  — a YouTube Short is scheduled/sent for each of the next 7 days (gaps in the next 3 days = FAIL)
  4. covers    — every upcoming / recent direct YouTube upload has its thumbnail set (yt_thumbnail_at)
  5. runs      — last 24 h of daily / render / dispatch / publish-sync workflow runs: any failure = FAIL (with link)
  6. buffer    — remembered rate-limit windows + pending.json rows (stale pending = FAIL)
  7. backlog   — ready, unshipped, lint-clean episodes left (< 4 = WARN, < 2 = FAIL)
  8. quota     — YouTube Data API units used today (Pacific day)

Usage: tools/health.py [--json out.json] [--no-lint]     (GH_TOKEN enables the workflow-run check via the GitHub API)
"""
import argparse, json, os, subprocess, sys, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = os.environ.get("GITHUB_REPOSITORY", "zainkhan122/thequizwire")
NOW = datetime.now(timezone.utc)
OK, WARN, FAIL = "✅", "⚠️", "❌"


def load(p, default):
    try: return json.loads((ROOT / p).read_text())
    except Exception: return default


def day(s): return (s or "")[:10]


def gh(path):
    tok = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not tok: return None
    req = urllib.request.Request(f"https://api.github.com/{path}", headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json", "User-Agent": "quizwire-health"})
    with urllib.request.urlopen(req, timeout=30) as r: return json.loads(r.read())


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--json"); ap.add_argument("--no-lint", action="store_true"); a = ap.parse_args()
    cfg = load("config/publishing.json", {}); chans = [k for k, v in cfg.get("buffer", {}).get("channels", {}).items() if v.get("enabled")]
    ledger = load("dispatch/ledger.json", {}).get("posts", []); plan = load("dispatch/daily.json", {}).get("days", {})
    pending = load("dispatch/pending.json", {}).get("rows", []); limits = load("dispatch/buffer_limits.json", {}); quota = load("dispatch/yt_quota.json", {})
    live = [p for p in ledger if p.get("state") in ("scheduled", "sending", "sent")]
    today = NOW.strftime("%Y-%m-%d"); R = []        # (status, section, text)

    # 1. plan
    todays = plan.get(today, [])
    if todays: R.append((OK, "plan", f"today's pick: {', '.join(Path(e).name for e in todays)}"))
    elif NOW.hour >= 10: R.append((FAIL, "plan", "no episodes planned today (daily.yml 07:00Z/09:30Z did not plan anything — backlog empty or the run failed)"))
    else: R.append((WARN, "plan", "today's 07:00Z pick has not run yet"))

    # 2. dispatch completeness for the last 2 planned days
    for d in sorted(plan)[-2:]:
        for e in plan[d]:
            name = Path(e).name
            have = {p["platform"] for p in live if p["episode"] == name} | {r["platform"] for r in pending if r["episode"] == name}
            missing = [c for c in chans if c not in have]
            pend = [r["platform"] for r in pending if r["episode"] == name]
            if not missing: R.append((OK if not pend else WARN, "dispatch", f"{d} {name}: all {len(chans)} channels" + (f" (pending: {', '.join(pend)} — retried by publish-sync)" if pend else "")))
            elif d == today and NOW.hour < 10: R.append((WARN, "dispatch", f"{d} {name}: still rendering — missing {', '.join(missing)}"))
            else: R.append((FAIL, "dispatch", f"{d} {name}: NOT posted on {', '.join(missing)} (render or dispatch failed — see runs below)"))

    # 3. 7-day YouTube coverage
    yt_days = {day(p.get("due_at")): p for p in live if p["platform"] == "youtube"}
    gaps = [(NOW + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(0, 7) if (NOW + timedelta(days=i)).strftime("%Y-%m-%d") not in yt_days]
    sched = [f"{d[5:]}: {yt_days[d]['episode'][:34]}" for d in sorted(yt_days) if d >= today]
    R.append((OK if not gaps else (FAIL if any(g <= (NOW + timedelta(days=2)).strftime("%Y-%m-%d") and g > today for g in gaps) else WARN), "coverage",
              f"YouTube next 7 days — gaps: {', '.join(g[5:] for g in gaps) or 'none'}\n    " + "\n    ".join(sched[:10])))

    # 4. covers on direct uploads (upcoming + last 2 days)
    for p in live:
        if p["platform"] != "youtube" or not str(p.get("post_id", "")).startswith("yt:"): continue
        if day(p.get("due_at")) < (NOW - timedelta(days=2)).strftime("%Y-%m-%d"): continue
        age = (NOW - datetime.fromisoformat((p.get("created_at") or "2000-01-01T00:00:00+00:00").replace("Z", "+00:00"))).total_seconds() / 60
        if p.get("yt_thumbnail_at"): R.append((OK, "covers", f"{p['episode'][:34]} ({p.get('external_link','')}) cover set"))
        elif age < 60: R.append((WARN, "covers", f"{p['episode'][:34]} uploaded {int(age)} min ago — cover set by the next publish-sync"))
        else: R.append((FAIL, "covers", f"{p['episode'][:34]} ({p.get('external_link','')}) has NO cover — {p.get('yt_thumbnail_error') or 'publish-sync has not set it'}"))

    # 5. workflow runs (last 24 h)
    try:
        runs = gh(f"repos/{REPO}/actions/runs?per_page=60&created=>{(NOW - timedelta(hours=24)).strftime('%Y-%m-%dT%H:%M:%SZ')}")
        if runs is None: R.append((WARN, "runs", "no GH_TOKEN — workflow runs not checked"))
        else:
            seen = {}
            for r in runs["workflow_runs"]:
                if r["name"] in ("daily", "render", "dispatch", "publish-sync"): seen.setdefault(r["name"], []).append(r)   # newest first
            for n in ("daily", "render", "dispatch", "publish-sync"):
                rs = seen.get(n, [])
                if not rs: R.append((WARN, "runs", f"{n}: no run in 24 h")); continue
                last_ok = next((x["created_at"] for x in rs if x["conclusion"] == "success"), "")
                for x in rs:
                    if x["conclusion"] in ("failure", "timed_out", "cancelled"):
                        recovered = x["created_at"] < last_ok
                        R.append((WARN if recovered else FAIL, "runs", f"{n} run {x['conclusion']} {x['created_at'][5:16]}Z" + (" — a later run succeeded" if recovered else " — NOT recovered: ") + x["html_url"]))
                latest = rs[0]
                R.append((OK if latest["conclusion"] in ("success", None) else FAIL, "runs", f"{n}: {len(rs)} run(s) in 24 h, latest {latest['status']}/{latest['conclusion']} {latest['created_at'][5:16]}Z"))
            if not seen.get("publish-sync"): R.append((FAIL, "runs", "publish-sync has not run in 24 h (cron 01:23/09:23/17:23Z)"))
    except Exception as e: R.append((WARN, "runs", f"GitHub API check failed: {str(e)[:120]}"))

    # 6. Buffer limits + pending
    for acc, w in limits.items():
        until = datetime.fromisoformat(w["until"]); left = (until - NOW).total_seconds() / 3600
        if left > 0: R.append((WARN, "buffer", f"{acc} rate-limited for {left:.0f} h more (until {w['until'][:16]}Z) — its channels go to pending / YouTube direct"))
    if pending:
        oldest = min(r.get("queued_at", "") for r in pending); age_h = (NOW - datetime.fromisoformat(oldest.replace("Z", "+00:00"))).total_seconds() / 3600 if oldest else 0
        blocked = max([(datetime.fromisoformat(w["until"]) - NOW).total_seconds() / 3600 for w in limits.values()] + [0])
        by = {}
        for r in pending: by.setdefault(r["platform"], []).append(r["episode"][:20])
        st = OK if age_h < 24 or blocked > 0 else FAIL
        R.append((st, "buffer", f"{len(pending)} pending row(s): " + "; ".join(f"{k}×{len(v)}" for k, v in by.items()) + f" — oldest {age_h:.0f} h" + ("" if blocked > 0 else ", nothing blocks them: retry is not working" if age_h >= 24 else "")))
    else: R.append((OK, "buffer", "no pending rows"))

    # 7. backlog
    done = {p["episode"] for p in live} | {r["episode"] for r in pending}
    ready = [ej.parent for ej in sorted(ROOT.glob("series/*/ep*/episode.json")) if "_template" not in str(ej) and load(ej.relative_to(ROOT), {}).get("status") == "ready" and ej.parent.name not in done]
    clean = []
    if a.no_lint: clean = ready
    else:
        for d in ready:
            r = subprocess.run([sys.executable, str(ROOT / "reelkit/quizlint.py"), str(d)], capture_output=True, text=True)
            if r.returncode == 0 and "FAIL" not in (r.stdout.splitlines() or [""])[-1]: clean.append(d)
    n = len(clean); R.append((OK if n >= 4 else (WARN if n >= 2 else FAIL), "backlog", f"{n} lint-clean ready episode(s) unshipped ({len(ready)} ready) ≈ {n / 2:.0f} days — " + ", ".join(d.name[:22] for d in clean[:8])))

    # 8. quota
    R.append((OK if quota.get("units", 0) < 8000 else WARN, "quota", f"YouTube API {quota.get('units', 0)} / {cfg.get('youtube_api', {}).get('daily_units_cap', 10000)} units used ({quota.get('date')}, Pacific day)"))

    fails = [r for r in R if r[0] == FAIL]; warns = [r for r in R if r[0] == WARN]
    head = f"{'❌ ATTENTION' if fails else ('⚠️ OK with warnings' if warns else '✅ ALL GOOD')} — {NOW.strftime('%Y-%m-%d %H:%M')}Z · {len(fails)} fail · {len(warns)} warn"
    out = [f"## Scheduler health: {head}", ""]
    if fails: out += ["**Needs action:**"] + [f"- {s} `{sec}` {t}" for s, sec, t in fails] + [""]
    cur = None
    for s, sec, t in R:
        if sec != cur: out.append(f"\n**{sec}**"); cur = sec
        out.append(f"- {s} {t}")
    md = "\n".join(out); print(md)
    if a.json: Path(a.json).write_text(json.dumps({"ok": not fails, "fails": len(fails), "warns": len(warns), "head": head, "markdown": md}, indent=1))
    for s, sec, t in fails: print(f"::error title=health {sec}::{t.splitlines()[0]}")
    sys.exit(1 if fails else 0)


if __name__ == "__main__": main()
