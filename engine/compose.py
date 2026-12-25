#!/usr/bin/env python3
"""engine/compose.py — data-driven HyperFrames composition for a QuizWire episode (no per-episode build.py needed).

    python3 engine/compose.py <episode_dir> [<hf_dir>]            default hf = ~/.cache/build/<ep>/hf

Reads  episode.json (series, number, quiz, difficulty, credits), timeline.json (reelkit/plan.py), visuals.json
       (stages, elements, beats), geo.json (map scene specs, optional), clips.json (optional, via engine/fx.py),
       series/series.json (brand per series).
Writes <hf>/index.html + hyperframes.json + meta.json + package.json, copies fonts + runtime JS.

visuals.json
  stage[]    = long-lived visual layers: {"id","type": "geo"|"chart"|"plate"|"color", ..., "from": "s01", "to": "end", "z"}
  elements[] = quiz copy created once: {"id","type": "answer"|"fact", ...} or charts {"type":"counter"|"bars"|"compare"|"callouts"|"strip"}
  beats[]    = timed actions: {"at": "<time expr>", "do": "<action>", ...}
  time expr  = "s03" (scene start) · "s03+0.4" · "s03-0.5" (before scene end) · "s03.end" · "s03@cue" (voice.json cue word)
               · "end" / "end-2.5" (composition end) · a bare number
  actions    = quiz: card_in card_out options_in countdown reveal answer_in answer_out fact_in end_in
               quiz v2 (episode.json format "quiz-v2", docs/PLAN_V2.md): hook_in hook_out chips_in beat reveal chips_out bug_in
               cta_in credit_in (+ "captions": {roles, max_words, max_chars, hold} → word-timed captions from timeline words)
               geo.<Scene method> (needs "stage"; "until" gives t1 for cam_to/spin/route_draw; geo.clear = loop-frame reset)
               hide (needs "id"; fades any element, e.g. a counter, before the loop frame)
               chart.<Charts method>_in / counter_run (needs "id"; "until" for counter_run)
               fx.flash
A bare `python3 engine/compose.py` on the template episode is the engine smoke test (tests/selftest.py).
"""
import html, json, re, shutil, sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parent
REPO = ENGINE.parent
sys.path.insert(0, str(ENGINE))
import fx, geo, quiz, charts, story, props, layout  # noqa: E402
W, H = layout.W, layout.H

FONTS = ["Anton-Regular.ttf", "Oswald.ttf", "DMSerifDisplay-Regular.ttf", "DMSerifDisplay-Italic.ttf", "SpecialElite-Regular.ttf", "LilitaOne-Regular.ttf"]
INK, CREAM, SEA = "#0B1620", "#EFE6D2", "#0F2A3A"


def f(x): return f"{x:.3f}"


class Composer:
    def __init__(self, ep: Path, hf: Path):
        self.ep, self.hf = ep, hf
        self.E = json.loads((ep / "episode.json").read_text())
        self.TL = json.loads((ep / "timeline.json").read_text())
        self.V = json.loads((ep / "visuals.json").read_text())
        gp = ep / "geo.json"
        self.GEO = json.loads(gp.read_text()) if gp.exists() else {"scenes": {}}
        reg = json.loads((REPO / "series" / "series.json").read_text())
        self.series = next(s for s in reg["series"] if s["slug"] == self.E["series"])
        self.SC = {s["id"]: s for s in self.TL["scenes"]}
        self.TOTAL = self.TL["total"]
        self.CUT = None                                   # wide: the Short's CTA scene (follow us / like / loop-back) is not part of a long-form question
        if layout.WIDE:
            cta = next((s for s in self.TL["scenes"] if s.get("role") == "cta"), None)
            if cta: self.CUT = float(cta["start"]) + layout.CTA_HOLD_WIDE; self.TOTAL = round(min(self.TOTAL, self.CUT), 3)
        self.body, self.js, self.css = [], [], []
        self.J = self.js.append
        self.FX = fx.FX(self.J, ep / "clips.json", self.SC, seed=int(self.E.get("seed", 2026)), hf=hf)
        self.G = geo.Geo(self.J, hf, REPO, data_dir=hf.parent / "geo")      # reelkit/geodata.py prep writes <build>/geo/<scene>.json
        _pal=["#FFD400","#4FD1E0","#FF8A5B","#8FD694","#F27BB5","#FFC857"]
        self.accent=self.E.get("accent") or _pal[int(self.E.get("seed",2026))%len(_pal)]  # de-template: accent rotates per episode
        self.Q = quiz.Quiz(self.J, self.series, self.E.get("number"), accent=self.accent)
        self.CH = charts.Charts(self.J)
        self.ST = story.Story(self.J)
        self.PR = None                                                    # props.Props, built once stages exist (see stage())
        self.stages, self.credit_bits = {}, list(self.E.get("credits", []))

    # ---------------------------------------------------------------- time expressions
    def T(self, expr):
        if isinstance(expr, (int, float)): return float(expr)
        m = re.fullmatch(r"(end|s\w+?)(?:\.(end))?(?:@([\w-]+))?(?:([+-])([\d.]+))?", expr.strip())
        if not m: raise ValueError(f"bad time expr {expr!r}")
        base, end, cue, sign, off = m.groups()
        if base == "end": t = self.TL["total"]                 # the authored end: in wide (TOTAL cut at the CTA) 'end-1.0' loop beats land past the cut and are dropped
        else:
            s = self.SC[base]
            if cue: t = self.TL["cues"][f"{base}@{cue}"]
            elif end or sign == "-": t = s["end"]
            else: t = s["start"]
        if sign and off: t += float(off) * (1 if sign == "+" else -1)
        return round(t, 3)

    # ---------------------------------------------------------------- build
    def clip(self, id_, start, end, inner, z=10, style=""):
        self.clip_ids = getattr(self, "clip_ids", []) + [id_]
        end = min(end, self.TOTAL)                                            # wide: the composition is cut at the CTA; a stage authored to "end" must not outlive it (hfstatic)
        # content lives in a child wrapper: the HyperFrames runtime owns the clip's visibility, so fades (end card)
        # tween #<id>_in, never the clip element itself (lint/gsap_animates_clip_element)
        self.body.append(f'<div id="{id_}" class="clip" data-start="{f(start)}" data-duration="{f(end - start)}" data-track-index="{z // 10}" style="z-index:{z};{style}">'
                         f'<div id="{id_}_in" class="clipin">{inner}</div></div>')

    def stage(self, st):
        t0 = self.T(st.get("from", "s01")) if st.get("from") != "start" else 0.0
        t0 = 0.0 if st.get("from") in (None, "start") or st.get("from") == self.TL["scenes"][0]["id"] else t0
        t1 = self.T(st.get("to", "end"))
        z = st.get("z", 10); kind = st["type"]
        if kind == "geo":
            spec = self.GEO["scenes"][st["scene"]]
            if spec.get("disputed"):
                spec = {**spec, "labels": spec.get("labels", []) + geo.policy_labels(spec["disputed"]),
                        "layers": spec.get("layers", []) + [{"kind": "disputed", "source": "disputed", "cls": "policy"}],
                        "geo": {**spec.get("geo", {}), "disputed": {"type": "FeatureCollection", "features": [
                            {"type": "Feature", "id": d["id"], "properties": {k: d[k] for k in ("name", "controller", "claimants") if k in d}, "geometry": d["geometry"]}
                            for d in spec["disputed"] if d.get("geometry")]}}}
            box = layout.geo_box(st.get("box"), st.get("box_wide"))
            if layout.WIDE and st.get("box"): spec = {**spec, "fit_box_short": st["box"]}
            sc = self.G.scene(st["scene"], spec, box=box, z=0, anchor=layout.geo_anchor(st.get("anchor"), st.get("anchor_wide")))
            self.stages[st["id"]] = sc
            rv = next((x for x in self.TL["scenes"] if x.get("role") == "reveal"), None)
            sc.reveal_t = rv["start"] if rv else 0.0                           # wide: subject-aware cameras only from the reveal on (hook/options keep the authored, non-spoiling framing)
            rc = next((b for b in self.V.get("beats", []) if b.get("do") == "geo.cam_to" and rv and str(b.get("at", "")).startswith(rv["id"]) and "k" in b.get("args", {})), None)
            sc.reveal_k = float(rc["args"]["k"]) if rc else None               # the authored reveal zoom: shots authored wider than it are context shots and scale with it
            self.clip(st["id"], t0, t1, sc.html(), z=z)
        elif kind == "chart":
            html = getattr(self.CH, st["chart"])(st["id"], **st.get("args", {}))
            self.clip(st["id"] + "_w", t0, t1, html, z=z)
            self.stages[st["id"]] = ("chart", st["chart"])
        elif kind == "plate":
            img = st["image"]
            self.clip(st["id"], t0, t1, f'<div class="kb" id="{st["id"]}_kb">{self.FX.plate(img, st["id"] + "_kb")}</div>', z=z)
            if st.get("kenburns"):
                a, b = st["kenburns"]
                self.J(f"tl.fromTo('#{st['id']}_kb',{{scale:{a}}},{{scale:{b},duration:{f(t1 - t0)},ease:'none',immediateRender:false}},{f(t0)});")
            if st.get("credit"): self.credit_bits.append(st["credit"])
        elif kind == "color":
            self.clip(st["id"], t0, t1, "", z=z, style=f"position:absolute;left:0;top:0;width:{W}px;height:{H}px;background:{st.get('color', SEA)}")
        else:
            raise ValueError(f"stage {st['id']}: unknown type {kind}")

    def element(self, el):
        k = el["type"]
        if k == "kw": self.body.append(self.ST.kw(el["id"], el["text"], y=el.get("y", 1380)))                          # story keyword caption
        elif k == "close": self.body.append(self.ST.close(el["id"], el["text"], y=el.get("y", 760)))
        elif k == "answer": self.body.append(self.Q.answer_plate(el["id"], el["text"], y=el.get("y", 980), sub=el.get("sub", "")))
        elif k == "fact":
            if getattr(self, "v3", False): self.body.append(self.Q.fact3(el["id"], el["text"], kicker=el.get("kicker", ""), y=el.get("y", 1250)))
            else: self.body.append(self.Q.fact(el["id"], el["text"], y=el.get("y", 1230), kicker=el.get("kicker", "")))
        elif k == "photo":
            pw, ph = layout.photo_size(el.get("w", 560), el.get("h", 420))
            px, py = layout.prop_xy(el["x"], el["y"], pw, ph, el)
            self.body.append(self.Q.photo(el["id"], f"assets/photos/{el['id']}.jpg", px, py, w=pw, h=ph, caption=el.get("caption", ""), credit="", rot=el.get("rot", 0), z=el.get("z", 58)))
            if el.get("credit"): self.credit_bits.append(el["credit"])
        elif k == "sticker":
            src = f"assets/stickers/{el['emoji'].lower()}.svg" if el.get("emoji") else el["src"]
            ps = layout.prop_size(el.get("size", 240)); sx, sy = layout.prop_xy(el["x"], el["y"], ps, ps, el)
            self.body.append(self.Q.sticker(el["id"], src, sx, sy, size=ps, rot=el.get("rot", 0), z=el.get("z", 60)))
            if el.get("credit"): self.credit_bits.append(el["credit"])
        elif k == "rig": self.body.append(props.rig_html(el))                                                            # animated prop (engine/props.py)
        elif k == "character":
            ps = layout.prop_size(el.get("size", 200)); r = ps / 2; cx, cy = layout.prop_xy(el["x"] - r, el["y"] - r, ps, ps, el)     # characters are centre-anchored
            self.body.append(self.Q.character(el["id"], el["flag"], face=el.get("face", "happy"), x=cx + r, y=cy + r, size=ps, rot=el.get("rot", 0), z=el.get("z", 62)))
        elif k in ("counter", "bars", "compare", "callouts", "strip", "split", "erase"):
            args = {kk: vv for kk, vv in el.items() if kk not in ("id", "type", "z", "x_wide", "y_wide", "w_wide", "h_wide")}
            if layout.WIDE and k != "callouts":                                                          # charts move to the info column
                d = {"bars": (60, 300, 900, None), "counter": (60, 520, 960, None), "split": (60, 310, 620, 540), "erase": (0, 560, 1080, 420), "compare": (60, 320, 960, None), "strip": (60, 900, 960, None)}[k]
                hk = "h" if k in ("split", "erase") else None
                x, y, w, h = layout.chart_box(args.get("x", d[0]), args.get("y", d[1]), args.get("w", d[2]), args.get(hk, d[3]) if hk else None, el)
                if k != "erase": args["x"] = x; args["w"] = w
                args["y"] = y
                if hk and h is not None: args[hk] = h
                if k == "compare": args["max_h"] = min(args.get("max_h", 700), layout.H - y - 180)
            elif layout.WIDE:
                args["x"], args["y"], args["w"], args["h"] = layout.STAGE_X0, 70, layout.STAGE_X1 - layout.STAGE_X0, round(args.get("h", 940) * (layout.STAGE_X1 - layout.STAGE_X0) / args.get("w", 1080))
            if k in ("bars", "compare"): args["rows" if k == "bars" else "items"] = [tuple(r) for r in args.pop("rows" if k == "bars" else "items")]
            if k == "callouts": args["points"] = [tuple(p) for p in args["points"]]
            html = getattr(self.CH, k)(el["id"], **args)
            self.body.append(f'<div style="position:absolute;left:0;top:0;z-index:{el.get("z", 40)}">{html}</div>')
        else:
            raise ValueError(f"element {el['id']}: unknown type {k}")

    def beat(self, b):
        t = self.T(b["at"]); do = b["do"]; args = dict(b.get("args", {}))
        t1 = self.T(b["until"]) if "until" in b else None
        if self.CUT is not None:
            if t >= self.CUT - 0.05 or do == "cta_in": return          # beats of the dropped CTA scene (outro, loop hook, camera return)
            if t1 is not None and t1 > self.TOTAL: t1 = self.TOTAL
        if do.startswith("geo."):
            sc = self.stages[b["stage"]]; m = getattr(sc, do[4:])
            if do in ("geo.cam_to", "geo.spin", "geo.route_draw", "geo.fade", "geo.travel"): m(t, t1 if t1 is not None else t + float(b.get("dur", 1.2)), **args)
            else: m(t, **args)
        elif do.startswith("prop."):                                                                                   # engine/props.py devices
            if self.PR is None: self.PR = props.Props(self.J, self.stages)
            m = getattr(self.PR, do[5:])
            st = {"stage": b["stage"]} if do in ("prop.anchor", "prop.orbit", "prop.fall") else {}
            if do in ("prop.anchor", "prop.orbit", "prop.wave", "prop.flutter", "prop.hop"): m(t, t1 if t1 is not None else t + float(b.get("dur", 1.2)), b["id"], **st, **args)
            else: m(t, b["id"], **st, **args)
        elif do.startswith("chart."):
            m = getattr(self.CH, do[6:])
            if do in ("chart.counter_run", "chart.erase_run"): m(t, t1 if t1 is not None else t + float(b.get("dur", 1.5)), b["id"], **args)
            else: m(t, b["id"], **args)
        elif do == "fx.flash": self.FX.flash(t, **args)
        elif do == "title_in": self.ST.title_in(t, **args)
        elif do == "title_out": self.ST.title_out(t, **args)
        elif do == "kw_in": self.ST.kw_in(t, t1, b["id"], **args)
        elif do == "kw_pulse": self.ST.kw_pulse(t, b["id"], **args)
        elif do == "kw_out": self.ST.kw_out(t, b["id"], **args)
        elif do == "close_in": self.ST.close_in(t, t1, b.get("id", "close"), **args)
        elif do == "reveal": (self.Q.reveal_pills if getattr(self, "v3", False) else self.Q.reveal_chips if self.v2 else self.Q.reveal)(t, **args)
        elif do in ("card_in", "card_out", "options_in", "countdown"): getattr(self.Q, do)(t, **args)
        elif getattr(self, "v3", False) and do in ("hook_in", "hook_out", "chips_in", "chips_out"):                   # v3 aliases of the v2 verbs
            {"hook_in": self.Q.hook3_in, "hook_out": self.Q.hook3_out, "chips_in": self.Q.pills_in, "chips_out": self.Q.pills_out}[do](t, **args)
        elif do in ("hook_in", "hook_out", "chips_in", "chips_out", "bug_in"): getattr(self.Q, do)(t, **args)        # v2
        elif do == "beat": (self.Q.beat3 if getattr(self, "v3", False) else self.Q.beat)(t, seconds=float(self.E["quiz"].get("beat", 1.5)), **args)
        elif do in ("banner_in", "banner_out"): getattr(self.Q, do)(t, **args)                                        # v3
        elif do in ("photo_in", "photo_out"): getattr(self.Q, do)(t, b["id"], **args)                                  # P2 media
        elif do in ("sticker_in", "sticker_out", "sticker_pulse", "character_in", "character_out"): getattr(self.Q, do)(t, b["id"], **args)   # v3
        elif do == "cta_in": (self.Q.outro_in if getattr(self, "v3", False) else self.Q.cta_in)(t, t1, **args)          # v3 outro · v2 tease
        elif do == "credit_in": pass                                      # no credit line on screen (owner 2026-10-22)                                                       # v2
        elif do in ("answer_in", "answer_out"): getattr(self.Q, do)(t, b["id"], **args)
        elif do == "fact_in": (self.Q.fact3_in if getattr(self, "v3", False) else self.Q.fact_in)(t, t1, b["id"], **args)
        elif do == "hide": self.J(f"tl.to('#{b['id']}',{{autoAlpha:0,duration:{float(args.get('dur', 0.4))},ease:'power1.in'}},{t:.3f});")   # any element (counter, chart…)
        elif do == "end_in": self.Q.end_in(t, getattr(self, "clip_ids", []))
        else: raise ValueError(f"beat: unknown action {do}")

    # ---------------------------------------------------------------- v2 captions (docs/PLAN_V2.md §2: word-timed, ≤ 4 words)
    def caption_groups(self):
        cfg = self.V.get("captions", {})
        if cfg is False or cfg.get("off"): return []
        roles = set(cfg.get("roles", ["reveal", "story", "cta"])); max_w = int(cfg.get("max_words", 4)); max_c = int(cfg.get("max_chars", 26))
        hold = float(cfg.get("hold", 0.12)); groups, cur, k = [], [], 0
        scene_role = {s["id"]: s.get("role") for s in self.TL["scenes"]}
        words = [w for w in self.TL.get("words", []) if scene_role.get(w.get("scene")) in roles]

        def flush():
            nonlocal cur, k
            if cur:
                k += 1; groups.append((f"cap{k:02d}", " ".join(w["w"] for w in cur), cur[0]["s"], cur[-1]["e"])); cur = []
        for w in words:
            if cur and (w["scene"] != cur[-1]["scene"] or len(cur) >= max_w or len(" ".join(x["w"] for x in cur + [w])) > max_c or (w["s"] - cur[-1]["e"]) > 0.6):
                flush()
            cur.append(w)
            if w["w"].rstrip('"\'')[-1:] in ".?!…": flush()
        flush()
        out = []
        for i, (gid, txt, s, e) in enumerate(groups):
            nxt = groups[i + 1][2] if i + 1 < len(groups) else self.TOTAL
            out.append((gid, txt, round(s, 3), round(min(e + hold, nxt - 0.02, self.TOTAL), 3)))
        return out

    def run(self):
        E, Q = self.E, self.Q
        self.story = E.get("format") == "story-v1"
        q = E.get("quiz") or {"question": E["title"], "options": [], "correct": 0, "outro": (E.get("story") or {}).get("outro", {})}
        self.v3 = E.get("format") in ("quiz-v3", "story-v1")
        self.v2 = E.get("format") == "quiz-v2" or self.v3
        # chrome
        self.body.append(Q.bug())
        if not self.v2: self.body.append(Q.badge(E.get("difficulty", "MEDIUM")))
        for st in self.V.get("stage", []): self.stage(st)
        if self.v3:
            self.body.append(Q.scrims())
            for sub, pat in (("stickers", "*.svg"), ("brand", "*.*"), ("photos", "*.jpg")):                            # Twemoji (reelkit/stickers.py) · brand kit (reelkit/brand.py)
                bsrc = self.hf.parent / sub; bdst = self.hf / "assets" / sub
                if bsrc.exists():
                    bdst.mkdir(parents=True, exist_ok=True)
                    for fsrc in bsrc.glob(pat):
                        if not (bdst / fsrc.name).exists(): shutil.copy(fsrc, bdst / fsrc.name)
        mapc = self.G.credits() if self.G.scenes else ""
        bits = [b for b in self.credit_bits if b not in mapc]                                   # "Natural Earth" is already in the map-data credit
        credit = " · ".join(dict.fromkeys(([f"Map data: {mapc}"] if mapc else []) + bits + ["Voice: AI (Kokoro) · thequizwire.com"]))
        if self.story:                                                                               # Geo Stories: title block + keyword captions + close line + outro (docs/STORY_GUIDELINES.md)
            st = E["story"]; self.J("tl.set('#bug',{autoAlpha:0},0);")
            self.body.append(self.ST.title("title", st["place"], st["headline"]))
            if E.get("screen_credit"):                                                                   # CC BY basemap (Sentinel-2 cloudless): attribution line under the outro, owner 2026-11-19
                self.body.append(f'<div id="scredit" class="scredit tu" data-fc="skip" data-tq-dwell="off" data-tq-safe="off" data-layout-allow-overlap="true" data-layout-allow-occlusion="true">{html.escape(E["screen_credit"])}</div>')
                t_cta = next((self.T(b["at"]) for b in self.V.get("beats", []) if b.get("do") == "cta_in"), None)
                if t_cta is not None: self.J(f"tl.fromTo('#scredit',{{autoAlpha:0}},{{autoAlpha:1,duration:0.4,immediateRender:false}},{t_cta + 0.4:.3f});")
            o = st.get("outro", {}); self.body.append(Q.outro3(headline=o.get("headline", "KNOW A STRANGER PLACE?"), url=o.get("url", "thequizwire.com")))
            self.caption_count = 0
        elif self.v3:
            self.J("tl.set('#bug',{autoAlpha:0},0);")
            self.body.append(Q.hook3("hook", q["question"], q.get("keyword")))
            self.body.append(Q.pills("q1", q["options"], q["correct"], meta=q.get("option_meta")))
            self.body.append(Q.banner(q.get("banner") or q["options"][q["correct"]], q.get("banner_sub", f"✓  {quiz.LETTERS[q['correct']]} was right")))
            caps = self.caption_groups()
            busy = [(self.T(b["at"]), self.T(b["until"]) if "until" in b else self.TOTAL) for b in self.V.get("beats", []) if b.get("do") in ("fact_in", "cta_in")]
            caps = [(g, t, t0, t1) for g, t, t0, t1 in caps if not any(a - 0.05 <= (t0 + t1) / 2 <= z for a, z in busy)]   # one text block at a time: facts/CTA win
            self.body.append(Q.captions([(g, t) for g, t, _, _ in caps]))
            for g, _, t0, t1 in caps: Q.caption_show(g, t0, t1)
            o = q.get("outro", {})
            self.body.append(Q.outro3(headline=o.get("headline", "DID YOU GET IT?"), url=o.get("url", "thequizwire.com")))
            # owner 2026-10-22: no legal/credit/source text in the video — credits live in out/credits.md (provenance --credits-md)
            self.caption_count = len(caps)
        elif self.v2:
            self.J("tl.set('#bug',{autoAlpha:0},0);")                                   # Q9: no chrome before the question lands
            self.body.append(Q.hook("hook", q["question"], q.get("keyword")))
            self.body.append(Q.chips("q1", q["options"], q["correct"]))
            caps = self.caption_groups()
            self.body.append(Q.captions([(g, t) for g, t, _, _ in caps]))
            for g, _, t0, t1 in caps: Q.caption_show(g, t0, t1)
            self.body.append(Q.cta(q.get("tease", "Tomorrow: a new question"), q.get("cta_line", "One map question a day · Subscribe")))
            self.caption_count = len(caps)
        else:
            self.body.append(Q.card("q1", q["question"], q["options"], q["correct"], seconds=q.get("countdown", 3)))
        for el in self.V.get("elements", []): self.element(el)
        if not (self.v2 or self.v3): self.body.append(Q.end_card(""))          # v1 legacy: no credit text either
        self.body.append(Q.progress(self.TOTAL))
        self.body.append(self.FX.overlays())
        for b in self.V.get("beats", []): self.beat(b)
        self.body.append(self.FX.video_layers())
        return self.write()

    def write(self):
        hf = self.hf; hf.mkdir(parents=True, exist_ok=True)
        (hf / "fonts").mkdir(exist_ok=True)
        for fn in FONTS: shutil.copy(REPO / "fonts" / fn, hf / "fonts" / fn)
        shutil.copy(ENGINE / "vendor" / "gsap.min.js", hf / "gsap.min.js")
        KB = layout.kb_frame()
        css = f"""
@font-face{{font-family:'Oswald';src:url('fonts/Oswald.ttf');font-weight:200 700}}
@font-face{{font-family:'Anton';src:url('fonts/Anton-Regular.ttf')}}
@font-face{{font-family:'DM Serif';src:url('fonts/DMSerifDisplay-Regular.ttf')}}
@font-face{{font-family:'DM Serif';src:url('fonts/DMSerifDisplay-Italic.ttf');font-style:italic}}
@font-face{{font-family:'Elite';src:url('fonts/SpecialElite-Regular.ttf')}}
@font-face{{font-family:'Lilita';src:url('fonts/LilitaOne-Regular.ttf')}}
*{{margin:0;padding:0;box-sizing:border-box}}
html,body{{width:{W}px;height:{H}px;overflow:hidden;background:{INK}}}
#root{{--acc:{getattr(self,"accent","#FFD400")};position:relative;width:{W}px;height:{H}px;overflow:hidden;background:{INK};color:{CREAM}}}
.clipin{{position:absolute;left:0;top:0;width:100%;height:100%}}
.clip{{position:absolute;left:0;top:0;width:{W}px;height:{H}px;overflow:hidden}}
.kb{{position:absolute;left:{KB[0]}px;top:{KB[1]}px;width:{KB[2]}px;height:{KB[3]}px;transform-origin:50% 50%}}
.kb img{{position:absolute;left:0;top:0;width:{KB[2]}px;height:{KB[3]}px;object-fit:cover}}
{fx.CSS}{geo.CSS}{quiz.CSS}{charts.CSS}{story.CSS}{props.CSS}{layout.wide_css()}
"""
        title = f"{self.series['name']} #{self.E.get('number', '')}: {self.E['title']}"
        audio = f'<audio id="mix" src="assets/mix.wav" data-start="0" data-duration="{f(self.TOTAL)}" data-track-index="9"></audio>' if (hf / "assets" / "mix.wav").exists() else ""
        doc = f"""<!doctype html>
<html lang="en" data-resolution="{layout.RESOLUTION}">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width={W}, height={H}" />
<title>{quiz.esc(title)}</title>
<script src="gsap.min.js"></script>
{geo.head_scripts()}
<style>{css}</style>
</head>
<body>
<div id="root" class="{"v3" if getattr(self, "v3", False) else ""}" data-composition-id="main" data-start="0" data-duration="{f(self.TOTAL)}" data-width="{W}" data-height="{H}">
{audio}
{chr(10).join(self.body)}
</div>
<script>
window.__timelines = window.__timelines || {{}};
const tl = gsap.timeline({{ paused: true }});
{chr(10).join(self.js)}
window.__timelines["main"] = tl;
tl.seek(0);
</script>
</body>
</html>
"""
        (hf / "index.html").write_text(doc)
        (hf / "hyperframes.json").write_text('{\n  "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",\n  "paths": {"blocks": "compositions", "components": "compositions/components", "assets": "assets"},\n  "media": {"autoProxy": false}\n}\n')
        (hf / "meta.json").write_text(json.dumps({"id": self.E["id"], "name": title, "estimated_timeline": bool(self.TL.get("estimated")), "format": layout.FMT, "width": W, "height": H}) + "\n")
        (hf / "package.json").write_text(json.dumps({"name": self.E["id"], "private": True, "type": "module",
                                                      "scripts": {"check": "npx --yes hyperframes@0.8.137 check", "render": "npx --yes hyperframes@0.8.137 render"}}, indent=2) + "\n")
        return {"index_kb": len(doc) // 1024, "ops": len(self.js), "stages": len(self.stages), "total": self.TOTAL, "estimated": bool(self.TL.get("estimated")), "captions": getattr(self, "caption_count", 0)}


def main():
    ep = Path(sys.argv[1]).resolve()
    hf = Path(sys.argv[2]) if len(sys.argv) > 2 else Path.home() / ".cache/build" / ep.name / "hf"
    r = Composer(ep, hf).run()
    print(f"index.html: {r['index_kb']} KB, {r['ops']} timeline ops, {r['stages']} stages, total {r['total']} s" + ("  [ESTIMATED timeline]" if r["estimated"] else ""))


if __name__ == "__main__":
    main()
