#!/usr/bin/env python3
"""VIDEO METADATA SYSTEM (owner directive 2026-12-25): every Short AND long video ships a complete,
professional metadata pack — no video is uploaded with bare copy. See docs/VIDEO_METADATA_SYSTEM.md.

  python3 reelkit/metadata.py short <episode_dir> [--out metadata.json]
  python3 reelkit/metadata.py long  <spec.json> [--chapters chapters.txt] [--out metadata.json]
  python3 reelkit/metadata.py check <metadata.json>

Pack fields (both formats): title, description, tags/keywords, hashtags, thumbnail_text,
pinned_comment (score prompt), first_comment (site link + UTM), site_link_utm.
Long adds: chapters (YouTube format, first 00:00), question list for AI citation.
Deterministic: same input -> same pack. Author overrides: episode.json#post.metadata / spec#metadata.
"""
import argparse, json, re, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
SITE = "https://thequizwire.com"
def utm(slug, medium):
    return f"{SITE}/?utm_source=youtube&utm_medium={medium}&utm_campaign={slug}"
def clean(s): return re.sub(r"\s+", " ", str(s or "")).strip()
def hashtags(words, limit=5):
    out=[]
    for w in words:
        h="#"+re.sub(r"[^A-Za-z0-9]","",str(w).title().replace(" ",""))
        if len(h)>2 and h.lower() not in [x.lower() for x in out]: out.append(h)
    return out[:limit]
def short_pack(ep):
    ep=Path(ep); E=json.loads((ep/"episode.json").read_text()); post=E.get("post",{}); ov=post.get("metadata",{})
    q=clean(E.get("title")); slug=ep.name; series=E.get("series","quiz")
    kw=list(dict.fromkeys([series.replace("-"," ")+" quiz","general knowledge mcq","quiz questions with answers"]+[clean(k).lower() for k in post.get("keywords",[])]))[:12]
    title=ov.get("title") or (q if len(q)<=80 else q[:77].rsplit(" ",1)[0]+"…")
    tags=hashtags(kw+["TheQuizWire","GKQuiz"])
    desc=ov.get("description") or "\n".join([q,"","Guess before the timer runs out — drop your answer in the comments! 👇",
        f"More daily MCQs & GK: {utm(slug,'shorts')}",""," ".join(tags)])
    return {"format":"short","slug":slug,"title":title,"description":desc,"tags":kw,"hashtags":tags,
      "thumbnail_text":ov.get("thumbnail_text") or clean(re.sub(r"[?].*$","",q))[:40].upper(),
      "pinned_comment":ov.get("pinned_comment") or "What was your score — 1/1 or 0/1? 👇 No Googling! Daily MCQs at thequizwire.com",
      "first_comment":ov.get("first_comment") or f"🧠 More MCQs with answers & explanations: {utm(slug,'shorts-comment')}",
      "site_link_utm":utm(slug,"shorts")}
def long_pack(spec_path, chapters_path=None):
    spec=json.loads(Path(spec_path).read_text()); ov=spec.get("metadata",{})
    slug=spec.get("slug") or Path(spec_path).stem; qs=spec.get("questions",[])
    n=spec.get("n") or len(qs) or spec.get("count","")
    exam=clean(spec.get("exam") or spec.get("topic") or "General Knowledge")
    title=ov.get("title") or f"{exam} Top {n} MCQs with Answers & Explanations | {exam} Exam Preparation Quiz"
    kw=list(dict.fromkeys([f"{exam.lower()} mcqs",f"{exam.lower()} mcqs with answers",f"{exam.lower()} exam preparation",
        "mcqs with answers and explanations","general knowledge mcqs","competitive exam mcqs pakistan","fpsc ppsc css mcqs"]))[:12]
    chapters=[]
    if chapters_path and Path(chapters_path).exists():
        chapters=[clean(l) for l in Path(chapters_path).read_text().splitlines() if clean(l)]
    if not chapters and qs:
        per=20; chapters=["00:00 Intro"]+[f"{(i*per)//60:02d}:{(i*per)%60:02d} Q{i+1}: {clean(q.get('question',q) if isinstance(q,dict) else q)[:60]}" for i,q in enumerate(qs)]
    tags=hashtags(kw+["TheQuizWire"])
    lines=[title,"",f"Test yourself with {n} {exam} MCQs — 5 seconds per question, answer revealed with a short explanation. Drop your score in the comments! 👇",""]
    if chapters: lines+=["Chapters"]+chapters+[""]
    if qs: lines+=["Questions in this video:"]+[f"{i+1}. {clean(q.get('question',q) if isinstance(q,dict) else q)}" for i,q in enumerate(qs)]+[""]
    lines+=[f"Practice more {exam} MCQs with answers: {utm(slug,'long')}","New quiz videos daily — subscribe to TheQuizWire.",""," ".join(tags)]
    return {"format":"long","slug":slug,"title":title[:100],"description":ov.get("description") or "\n".join(lines),
      "tags":kw,"hashtags":tags,"chapters":chapters,
      "thumbnail_text":ov.get("thumbnail_text") or f"{exam.upper()} TOP {n} MCQs"[:40],
      "pinned_comment":ov.get("pinned_comment") or f"What was your score out of {n}? 👇 Tell us which question caught you out! More {exam} MCQs: thequizwire.com",
      "first_comment":ov.get("first_comment") or f"🧠 Practice {exam} MCQs with answers & explanations: {utm(slug,'long-comment')}",
      "site_link_utm":utm(slug,"long")}
def check(pack):
    F=[]
    for k in ("title","description","tags","hashtags","thumbnail_text","pinned_comment","first_comment","site_link_utm"):
        if not pack.get(k): F.append(f"missing {k}")
    if len(pack.get("title",""))>100: F.append("title >100 chars")
    if "utm_" not in pack.get("site_link_utm",""): F.append("site link missing UTM")
    if pack.get("format")=="long" and not pack.get("chapters"): F.append("long video missing chapters")
    if pack.get("format")=="long" and pack["chapters"] and not pack["chapters"][0].startswith("00:00"): F.append("chapters must start 00:00")
    return F
def main():
    ap=argparse.ArgumentParser(); ap.add_argument("cmd",choices=["short","long","check"]); ap.add_argument("path")
    ap.add_argument("--chapters"); ap.add_argument("--out"); a=ap.parse_args()
    pack=json.loads(Path(a.path).read_text()) if a.cmd=="check" else (short_pack(a.path) if a.cmd=="short" else long_pack(a.path,a.chapters))
    F=check(pack)
    if a.cmd!="check":
        out=Path(a.out) if a.out else Path("metadata.json"); out.write_text(json.dumps(pack,indent=1,ensure_ascii=False)+"\n"); print(f"metadata: wrote {out}")
    for f in F: print("  FAIL",f)
    print(f"metadata: {pack.get('format')} {pack.get('slug')} title={len(pack.get('title',''))}ch tags={len(pack.get('tags',[]))} -> FAIL {len(F)}")
    sys.exit(1 if F else 0)
if __name__=="__main__": main()
