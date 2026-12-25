"""engine/geo.py — vector map scenes for HyperFrames builds (Python -> HTML/CSS/GSAP strings, runtime = geo-runtime.js).

Usage in an episode build.py (see series/_template/build.py):
    sys.path.insert(0, str(REPO / "engine")); import geo
    G = geo.Geo(J, HF, REPO)                                   # J = js-line appender; copies the runtime into HF
    m = G.scene("s03", GEO["scenes"]["s03"], box=(0, 230, 1080, 1100), z=10)   # spec straight from geo.json
    body.append(m.html())                                      # <div> + inline data + mount script (runs at load)
    m.cam_set(0, k=1)                                          # camera keyframes (flat: zoom k about a lon/lat or bbox)
    m.cam_to(t0, t1, k=3.2, lonlat=[73.05, 33.69])             #   -> single GSAP proxy tween, labels stay unscaled
    m.pin_in(t, "isb"); m.label_in(t, "arab"); m.highlight_in(t, "356"); m.route_draw(t0, t1, "r1")
    m.disputed_in(t, "kashmir")                                # dashed line + "Administered by / Claimed by" plates
    m.spin(t0, t1, lon=-20, lat=-25)                           # globe only (orthographic): rotate to a lon/lat
    CSS += geo.CSS; HEAD += geo.head_scripts()

geo.json is the SSOT for every map beat (geolint reads it): scenes[sid] = {projection, fit, layers, pins, labels,
routes, disputed, scalebar, source, anchor}. Data for a scene comes from HF/assets/geo/<sid>.json when geodata.py has
prepared it (Natural Earth 10m/50m clipped to the scene bbox) and falls back to the vendored world-atlas 110m so a
sandbox preview never blocks on a download (the fallback is flagged in meta so geolint can refuse it for release).

Rules honoured: one paused timeline; fromTo has immediateRender:false; hidden elements get autoAlpha; no Date/random.
"""
import json, math, html, shutil, re
import layout
from pathlib import Path

ENGINE = Path(__file__).resolve().parent
VENDOR = ["d3-array.min.js", "d3-geo.min.js", "topojson-client.min.js"]
RUNTIME = "geo-runtime.js"
STUTTER_FPS = 12          # map-animation-skills doctrine: pins/labels pop on a 12 fps grid, camera moves stay smooth

# palette (plan §2): sea / land / sand / red / cream
SEA, LAND, SAND, RED, CREAM, INK, CYAN = "#0F2A3A", "#1D3A4A", "#E3A72F", "#C8102E", "#EFE6D2", "#0B1620", "#4FD1E0"


def f(x): return f"{x:.3f}"


def head_scripts():
    return "".join(f'<script src="{v}"></script>' for v in VENDOR) + f'<script src="{RUNTIME}"></script>'


def _inline_json(obj):
    # inline JSON inside <script type=application/json>: only "</" needs escaping
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")


class Geo:
    def __init__(self, J, hf, repo, data_dir=None):
        self.J, self.hf, self.repo = J, Path(hf), Path(repo)
        self.data_dir = Path(data_dir) if data_dir else self.hf / "assets" / "geo"
        self.scenes = {}
        self.hf.mkdir(parents=True, exist_ok=True)
        for v in VENDOR + [RUNTIME]:
            src = ENGINE / "vendor" / v if v != RUNTIME else ENGINE / RUNTIME
            shutil.copy(src, self.hf / v)

    def scene(self, sid, spec, box=(0, 230, 1080, 1100), z=10, anchor=None):
        s = Scene(self, sid, spec, box, z, anchor)
        self.scenes[sid] = s
        return s

    def credits(self):
        """On-screen data credit line (geolint requires it whenever a map scene exists)."""
        srcs = {"Natural Earth"}
        for s in self.scenes.values():
            srcs.update(s.sources)
        return " · ".join(sorted(srcs, key=lambda x: (x != "Natural Earth", x)))


def _coords(g):
    """Flat list of [lon, lat] from any GeoJSON geometry."""
    t = g.get("type"); c = g.get("coordinates", [])
    if t == "Point": return [c]
    if t in ("LineString", "MultiPoint"): return list(c)
    if t in ("MultiLineString", "Polygon"): return [p for r in c for p in r]
    if t == "MultiPolygon": return [p for poly in c for r in poly for p in r]
    if t == "GeometryCollection": return [p for gg in g.get("geometries", []) for p in _coords(gg)]
    return []


def _merc(lat):
    return math.log(math.tan(math.pi / 4 + math.radians(max(-85, min(85, lat))) / 2))


class Scene:
    def __init__(self, G, sid, spec, box, z, anchor):
        self.G, self.sid, self.box, self.z = G, sid, box, z
        self.id = f"geo_{sid}"
        self.spec = {**spec}
        self.spec["w"], self.spec["h"] = box[2], box[3]
        self.spec["anchor"] = anchor or spec.get("anchor") or [box[2] / 2, box[3] * 0.5]
        if layout.WIDE and self.spec.get("projection") != "orthographic" and "fitExtent" not in self.spec:
            self.spec["fitExtent"] = layout.geo_fit_extent(self.spec["anchor"], self.spec.pop("fit_box_short", None))   # see layout.geo_fit_extent
        self.spec.setdefault("layers", [{"kind": "land"}, {"kind": "borders"}])
        self.sources = set(spec.get("sources", []))
        self.data, self.data_quality = self._load_data()
        self._lengths = {}
        self._hl = self._subject_bbox() if layout.WIDE else None

    # ---------------------------------------------------------------- wide: subject-aware zoom
    def _subject_bbox(self):
        """lon/lat bboxes, one per highlight layer, decoded from the shipped topology; None when unknown."""
        groups = [[str(i) for i in ly.get("ids", [])] for ly in self.spec.get("layers", []) if ly.get("kind") == "highlight" and ly.get("ids")]
        topo = (self.data or {}).get("topo") if isinstance(self.data, dict) else None
        out = [b for b in (self._ids_bbox(topo, set(g)) for g in groups) if b] if (groups and topo) else []
        if not out:                                                              # no highlight polygon: a drawn route (the Amazon) is the subject instead
            for ly in self.spec.get("layers", []):
                if ly.get("kind") != "route" or not ly.get("geojson"): continue
                pts = [c for ft in ly["geojson"].get("features", []) for c in _coords(ft.get("geometry") or {})]
                b = [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)] if pts else None
                if b and b[2] - b[0] < 90 and b[3] - b[1] < 60: out.append(b)   # a river, not an ocean-wide ring (the Pacific tsunami arcs stay on the authored cameras)
        return out or None

    def _ids_bbox(self, topo, ids):
        tr = topo.get("transform"); arcs = topo["arcs"]
        def arc_pts(i):
            a = arcs[~i if i < 0 else i]; x = y = 0; out = []
            for d in a:
                if tr: x += d[0]; y += d[1]; out.append((x * tr["scale"][0] + tr["translate"][0], y * tr["scale"][1] + tr["translate"][1]))
                else: out.append((d[0], d[1]))
            return out
        def rings(g):
            if g["type"] == "Polygon": return [r for r in g["arcs"]]
            if g["type"] == "MultiPolygon": return [r for poly in g["arcs"] for r in poly]
            if g["type"] == "GeometryCollection": return [r for gg in g["geometries"] for r in rings(gg)]
            return []
        lo, la = [], []
        for obj in topo["objects"].values():
            for g in obj.get("geometries", []):
                if str(g.get("id")) not in ids: continue
                for ring in rings(g):
                    for ai in ring:
                        for x, y in arc_pts(ai): lo.append(x); la.append(y)
        if not lo: return None
        # drop far-flung specks (French Guiana-style exclaves): keep the 2–98 % spread of the points
        lo.sort(); n = len(lo)
        gaps = [(lo[i + 1] - lo[i], i) for i in range(n - 1)] + [(lo[0] + 360 - lo[-1], n - 1)]
        g, gi = max(gaps)                                                                 # the widest empty longitude gap: the feature lives in its complement
        if gi < n - 1 and g > 60:                                                          # antimeridian straddler (Russia, Fiji, USA w/ Aleutians): bbox continues past 180°
            lo = lo[gi + 1:] + [x + 360 for x in lo[:gi + 1]]
        i0, i1 = int(n * 0.02), max(int(n * 0.98), int(n * 0.02) + 1) - 1
        y0, y1 = min(la), max(la)
        if y0 < 60 < 74 < y1: y1 = 74.0                                                   # a big northern country (Canada, Russia): the High Arctic islands are sparse specks in
        return [lo[i0], y0, lo[i1], y1]                                                   # mercator and dragged the framing centre north (ep21 mainland sat at the bottom)

    def _base_scale(self):
        """Mercator scale (px per radian) of the fitted base projection at k = 1, mirroring d3's fitExtent on the fit bbox."""
        fit = self.spec.get("fit") or {}
        if self.spec.get("projection") != "mercator" or fit.get("type") != "bbox": return None
        fe = self.spec.get("fitExtent"); pad = self.spec.get("padding", 40)
        fw = (fe[1][0] - fe[0][0] - 2 * pad) if fe else (self.spec["w"] - 2 * pad)
        fh = (fe[1][1] - fe[0][1] - 2 * pad) if fe else (self.spec["h"] - 2 * pad)
        x0, y0, x1, y1 = fit["bbox"]; dx = math.radians(x1 - x0); dy = _merc(y1) - _merc(y0)
        return min(fw / max(dx, 1e-9), fh / max(dy, 1e-9))

    def _k_subject_wide(self, k, lonlat):
        """Wide only: a camera aimed at the highlight subject zooms in up to K_SUBJECT_WIDE× the authored k (the subject keeps the pixel size it
        had on a phone-wide frame otherwise), capped so the subject still fits the map area right of the column (≤ SUBJ_MAX_W × SUBJ_MAX_H px)."""
        s = self._base_scale()
        if not (self._hl and s and lonlat): return None
        hit = []
        for x0, y0, x1, y1 in self._hl:                                                        # the highlight layer(s) the camera is aimed at (20 % + 3° margin)
            mx, my = 0.2 * (x1 - x0) + 3, 0.2 * (y1 - y0) + 3
            lon = lonlat[0] + 360 if lonlat[0] < x0 - mx and lonlat[0] + 360 <= x1 + mx else lonlat[0]   # bboxes may run past 180° (antimeridian straddlers)
            if x0 - mx <= lon <= x1 + mx and y0 - my <= lonlat[1] <= y1 + my: hit.append(((x1 - x0) * (y1 - y0), [x0, y0, x1, y1]))
        if not hit: return None
        if len(hit) > 1:                                                                       # aimed between subject and rival (comparison shot): frame the pair
            x0, y0 = min(b[1][0] for b in hit), min(b[1][1] for b in hit); x1, y1 = max(b[1][2] for b in hit), max(b[1][3] for b in hit)
        else: x0, y0, x1, y1 = hit[0][1]
        w1 = s * math.radians(x1 - x0); h1 = s * (_merc(y1) - _merc(y0))                   # subject size at k = 1
        if w1 <= 0 or h1 <= 0: return None
        k_fit = min(layout.SUBJ_MAX_W / w1, layout.SUBJ_MAX_H / h1)
        rk = getattr(self, "reveal_k", None) or k
        if len(hit) == 1:
            if k > 1.5 * k_fit and k > 1.4 * rk: return k * layout.K_WIDE, None          # a detail zoom inside the subject (Great Bear Lake, Meroë): keep the authored aim
            if k < 0.95 * rk:                                                            # authored wider than the reveal (route to Giza, neighbour context): keep that relation
                rn = max(rk * layout.K_SUBJECT_MIN, min(rk * layout.K_SUBJECT_WIDE, k_fit))
                return k * rn / rk, None
        kn = max(k * layout.K_SUBJECT_MIN, min(k * layout.K_SUBJECT_WIDE, k_fit))     # tall subjects (Sweden, Canada) back off until they fit the 1080-px height
        centre = None
        if k * layout.K_SUBJECT_WIDE >= k_fit:                                           # the subject fills its area: it is the shot → centre it on the map anchor
            cx = (x0 + x1) / 2; cx = cx - 360 if cx > 180 else cx
            centre = [cx, math.degrees(2 * math.atan(math.exp((_merc(y0) + _merc(y1)) / 2)) - math.pi / 2)]   # (authored lonlat offsets framed it under a tall title)
        return kn, centre

    # ---------------------------------------------------------------- data
    def _load_data(self):
        p = self.G.data_dir / f"{self.sid}.json"
        if p.exists():
            d = json.loads(p.read_text()); self.sources.update(d.get("sources", []))
            if d.get("basemap"):                                            # v3 raster: ship it with the build, reference it relative to index.html
                src = self.G.data_dir / d["basemap"]["src"]; dst = self.G.hf / "assets" / "geo" / src.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.exists() and (not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime): shutil.copy(src, dst)
                d["basemap"]["src"] = f"assets/geo/{src.name}"
                if d["basemap"].get("far"):
                    fsrc = self.G.data_dir / d["basemap"]["far"]["src"]; fdst = dst.parent / fsrc.name
                    if fsrc.exists() and (not fdst.exists() or fdst.stat().st_mtime < fsrc.stat().st_mtime): shutil.copy(fsrc, fdst)
                    d["basemap"]["far"]["src"] = f"assets/geo/{fsrc.name}"
                for nr in d["basemap"].get("near") or []:
                    nsrc = self.G.data_dir / nr["src"]; ndst = dst.parent / nsrc.name
                    if nsrc.exists() and (not ndst.exists() or ndst.stat().st_mtime < nsrc.stat().st_mtime): shutil.copy(nsrc, ndst)
                    nr["src"] = f"assets/geo/{nsrc.name}"
            for cc, rel in list((d.get("flags") or {}).items()):          # flag-icons SVGs used by lifts / characters
                src = self.G.data_dir / rel; dst = self.G.hf / "assets" / "geo" / "flags" / src.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.exists() and not dst.exists(): shutil.copy(src, dst)
                d["flags"][cc] = f"assets/geo/flags/{src.name}"
            return d, d.get("quality", "scene")
        # preview fallback: vendored world-atlas 110m (Natural Earth, public domain)
        topo = json.loads((ENGINE / "data" / "countries-110m.json").read_text())
        geo = {}
        for L in self.spec.get("layers", []):
            if L.get("source") and L.get("source") in self.spec.get("geo", {}):
                geo[L["source"]] = self.spec["geo"][L["source"]]
        return {"topo": topo, "geo": {**geo, **self.spec.get("geo", {})}}, "preview-110m"

    # ---------------------------------------------------------------- html
    def html(self):
        x, y, w, h = self.box
        data_id = f"{self.id}_data"
        spec_js = _inline_json({k: v for k, v in self.spec.items() if k not in ("geo",)})
        spec_id = f"{self.id}_spec"     # JSON (not a JS literal) so factcheck/geolint can read every run-time label without a browser
        night = (self.spec.get("basemap") or {}).get("layer") == "night"       # Black Marble: lift the lights, black beyond the raster, quiet borders
        style = (f'<style>#{self.id}{{background:#000}}#{self.id} .g-border{{stroke:rgba(255,255,255,.22)}}</style>') if night else ""   # lights are boosted in the raster itself (basemap.py)
        return (style + f'<div id="{self.id}" class="geo{" night" if night else ""}" data-quality="{self.data_quality}" style="left:{x}px;top:{y}px;width:{w}px;height:{h}px;z-index:{self.z}"></div>'
                f'<script type="application/json" id="{spec_id}">{spec_js}</script>'
                f'<script type="application/json" id="{data_id}">{_inline_json(self.data)}</script>'
                f'<script>GeoRT.mount("{self.id}", JSON.parse(document.getElementById("{spec_id}").textContent), JSON.parse(document.getElementById("{data_id}").textContent));</script>')

    def _k_raster_cap(self):
        """Wide: the camera k at which the sharp basemap raster is magnified RASTER_MAG× (None without raster metadata, e.g. local previews)."""
        bm = (self.data or {}).get("basemap") if isinstance(self.data, dict) else None
        s = self._base_scale()
        if not (bm and bm.get("scale") and s): return None
        sc = max([float(bm["scale"])] + [float(n["scale"]) for n in bm.get("near") or [] if n.get("scale")])   # a near patch under the deep shots lifts the budget
        return layout.RASTER_MAG * sc / s

    def _k_floor_wide(self):
        """Smallest k at which the 1920-px frame spans ≤ 360° of longitude (mercator/bbox scenes only; else 0)."""
        fit = self.spec.get("fit") or {}
        if self.spec.get("projection") != "mercator" or fit.get("type") != "bbox": return 0.0
        fe = self.spec.get("fitExtent"); pad = self.spec.get("padding", 40)
        fw = (fe[1][0] - fe[0][0] - 2 * pad) if fe else (self.spec["w"] - 2 * pad)
        ppd = fw / max(fit["bbox"][2] - fit["bbox"][0], 1e-6)          # px per degree at k = 1 (lon-fitted scenes; lat-fitted ones are narrower → safe)
        return layout.W / (ppd * 356.0)

    # ---------------------------------------------------------------- camera
    def _cam_vars(self, k=None, lonlat=None, bbox=None, xy=None, lon=None, lat=None, ease="power2.inOut", dur=0.0, fit_pad=None, t0=None):
        v = {"duration": round(dur, 3), "ease": ease}
        if k is not None and layout.WIDE and self.spec.get("projection") != "orthographic":
            after_reveal = t0 is None or t0 >= getattr(self, "reveal_t", 0.0) - 0.01
            kw = k * layout.K_WIDE
            ks = self._k_subject_wide(k, lonlat) if after_reveal else None   # subject shots zoom closer / re-centre (see _k_subject_wide); pre-reveal shots keep the authored ground
            if ks:
                k, lonlat = ks[0], ks[1] or lonlat
                cap = self._k_raster_cap()                               # ...but never magnify the stitched raster past ~2.6× its pixels (Venezuela at 6.6× read as a blur)
                if cap: k = max(min(k, cap), min(ks[0], kw))              # (never below the plain wide k)
            else: k = k * layout.K_WIDE                                  # 1080-tall frame vs the vertical map box: tall subjects (Finland) clipped at k authored for short
            k = round(max(k, self._k_floor_wide()), 4)                   # and never wider than the world: hook zoom-outs authored for a 1080-px frame left black beyond ±180°
        if k is not None: v["k"] = k
        if lonlat is not None: v["lonlat"] = lonlat
        if bbox is not None: v["bbox"] = bbox
        if xy is not None: v["xy"] = xy
        if lon is not None: v["lon"] = lon
        if lat is not None: v["lat"] = lat
        if fit_pad is not None: v["fitPad"] = fit_pad
        return json.dumps(v)

    def cam_set(self, t, **kw):
        """Instant camera state at time t (use at scene start)."""
        self.G.J(f"tl.set(GeoRT.cam('{self.id}'), GeoRT.camTarget('{self.id}', {self._cam_vars(dur=0, t0=t, **kw)}), {f(t)});")
        if t <= 0.001:                                                           # frame 0: a paused timeline seeked to 0 never renders a set() placed AT 0 →
            self.G.J(f"GeoRT.setCam('{self.id}', {self._cam_vars(dur=0, t0=t, **kw)});")   # the first frame showed the fitted view (k=1) then popped (2026-11-20)

    def cam_to(self, t0, t1, **kw):
        """Smooth camera move t0->t1 (k = zoom factor about the anchor; lonlat|bbox|xy = focus). Globe: lonlat rotates to it."""
        self.G.J(f"tl.to(GeoRT.cam('{self.id}'), GeoRT.camTarget('{self.id}', {self._cam_vars(dur=t1 - t0, t0=t0, **kw)}), {f(t0)});")

    def spin(self, t0, t1, lon, lat=None, k=None, ease="power1.inOut"):
        """Globe rotation (orthographic): bring lon/lat (degrees) to the centre."""
        self.cam_to(t0, t1, lonlat=[lon, lat if lat is not None else 0], k=k, ease=ease)

    # ---------------------------------------------------------------- beats
    def _steps(self, dur): return f"steps({max(1, round(dur * STUTTER_FPS))})"

    def pin_in(self, t, pid, dur=0.35, stutter=True):
        ease = self._steps(dur) if stutter else "back.out(2.2)"
        self.G.J(f"tl.fromTo('#{self.id}_pin_{pid}',{{autoAlpha:0,scale:0.2}},{{autoAlpha:1,scale:1,duration:{f(dur)},ease:'{ease}',immediateRender:false}},{f(t)});")

    def pin_out(self, t, pid, dur=0.2):
        self.G.J(f"tl.to('#{self.id}_pin_{pid}',{{autoAlpha:0,duration:{f(dur)},ease:'power1.in'}},{f(t)});")

    def label_in(self, t, lid, dur=0.3, stutter=True):
        ease = self._steps(dur) if stutter else "power2.out"
        self.G.J(f"tl.fromTo('#{self.id}_lbl_{lid}',{{autoAlpha:0,y:12}},{{autoAlpha:1,y:0,duration:{f(dur)},ease:'{ease}',immediateRender:false}},{f(t)});")

    def label_out(self, t, lid, dur=0.2):
        self.G.J(f"tl.to('#{self.id}_lbl_{lid}',{{autoAlpha:0,duration:{f(dur)},ease:'power1.in'}},{f(t)});")

    def _layer(self, lid):
        for L in self.spec.get("layers", []):
            if (L.get("id") or L.get("kind")) == lid: return L
        return {}

    def highlight_in(self, t, fid, dur=0.5, layer="highlight", opacity=1):
        """Fade a per-feature layer path in (highlight_<id>); CSS sets the colours. Lifted layers (v3 `lift`) pop in with a scale."""
        sel = f"#{self.id}_{layer}_{fid}"
        if self._layer(layer).get("lift"):
            self.G.J(f"tl.fromTo('{sel}',{{opacity:0,scale:0.86,svgOrigin:()=>GeoRT.centroid('{self.id}','{layer}_{fid}')}},{{opacity:1,scale:1,duration:{f(max(dur, 0.45))},ease:'back.out(1.6)',immediateRender:false}},{f(t)});")   # lifts are always solid
            return
        self.G.J(f"tl.fromTo('{sel}',{{opacity:0}},{{opacity:{opacity},duration:{f(dur)},ease:'power2.out',immediateRender:false}},{f(t)});")

    def highlight_out(self, t, fid, dur=0.4, layer="highlight"):
        self.G.J(f"tl.to('#{self.id}_{layer}_{fid}',{{opacity:0,duration:{f(dur)},ease:'power1.in'}},{f(t)});")

    def route_out(self, t, rid, dur=0.4, layer="route"):
        self.G.J(f"tl.to('#{self.id}_{layer}_{rid}',{{opacity:0,duration:{f(dur)},ease:'power1.in'}},{f(t)});")

    def clear(self, t, dur=0.5):
        """Loop-frame reset (Plan v2 Q12): fade every per-feature highlight/route path, pin, label and scalebar of this scene,
        so the last frame matches the first. Policy plates (disputed) are kept — they must stay while the border is on screen."""
        for L in self.spec.get("layers", []):
            kind = L.get("kind")
            if kind not in ("highlight", "route", "area", "feature"): continue
            lid = L.get("id") or kind
            fids = [str(x) for x in (L.get("ids") or [])]
            gj = L.get("geojson") or {}
            fids += [str(ft.get("id", i)) for i, ft in enumerate(gj.get("features", []))] if gj else []
            if L.get("ne"):                                                 # Natural Earth name layers (geodata.ne_features): ids = group keys / name slugs
                ne = L["ne"]; fids += list((ne.get("groups") or {}).keys()) or [re.sub(r"[^a-z0-9]+", "_", n.lower()).strip("_") for n in ne.get("names", [])]
            if kind == "area" and L.get("static"): continue                 # static areas (lakes) stay on the loop frame too
            if L.get("perFeature") is False or not fids:
                self.G.J(f"tl.to('#{self.id}_{lid}',{{opacity:0,duration:{f(dur)},ease:'power1.in'}},{f(t)});")
            for fid in fids:
                self.G.J(f"tl.to('#{self.id}_{lid}_{fid}',{{opacity:0,duration:{f(dur)},ease:'power1.in'}},{f(t)});")
        for p in self.spec.get("pins", []): self.pin_out(t, p["id"], dur=dur)
        for D in self.spec.get("discs", []): self.G.J(f"tl.to('#{self.id}_disc_{D['id']}',{{opacity:0,duration:{f(dur)},ease:'power1.in'}},{f(t)});")
        for L in self.spec.get("labels", []):
            if not L.get("for"): self.label_out(t, L["id"], dur=dur)
        if self.spec.get("scalebar"):                                       # the scalebar goes too (v3 outro dims the map over it)
            self.G.J(f"tl.to('#{self.id}_scale',{{autoAlpha:0,duration:{f(dur)},ease:'power1.in'}},{f(t)});")

    def highlight_pulse(self, t, fid, dur=1.2, layer="highlight"):
        if self._layer(layer).get("lift"):                                  # lifted shapes pulse in size, not opacity
            self.G.J(f"tl.fromTo('#{self.id}_{layer}_{fid}',{{scale:1,svgOrigin:()=>GeoRT.centroid('{self.id}','{layer}_{fid}')}},{{scale:1.05,duration:{f(dur / 2)},ease:'sine.inOut',yoyo:true,repeat:1,immediateRender:false}},{f(t)});")
            return
        self.G.J(f"tl.fromTo('#{self.id}_{layer}_{fid}',{{opacity:0.55}},{{opacity:1,duration:{f(dur / 2)},ease:'sine.inOut',yoyo:true,repeat:1,immediateRender:false}},{f(t)});")

    def route_draw(self, t0, t1, rid, layer="route"):
        """Draw-on for a route/line layer path via stroke-dash over a pathLength-normalised path (deterministic in every renderer)."""
        sel = f"#{self.id}_{layer}_{rid}"                                   # route paths carry pathLength="1000" (geo-runtime; with 1 GSAP snapped the px offset to whole numbers → the draw popped instead of drawing), so no length measuring at script time;
        # opacity sits in BOTH var sets: a from-only property is tweened back to the CSS value (0) by GSAP, which hid every drawn route in the renderer
        self.G.J(f"tl.fromTo('{sel}',{{strokeDasharray:'1000 1000',strokeDashoffset:1000,opacity:1}},{{strokeDashoffset:0,opacity:1,duration:{f(t1 - t0)},ease:'power1.inOut',immediateRender:false}},{f(t0)});")
        # Chromium scales the dash pattern of a non-scaling-stroke path by the camera transform (k): at k ≈ 3 a finished '1000 1000' dash shows only
        # 1000/k of the route and a hole opens mid-line (st04 Diomede). Once drawn, drop the dash so the whole route stays visible at every zoom.
        self.G.J(f"tl.set('{sel}',{{strokeDasharray:'none'}},{f(t1 + 0.02)});")

    def travel(self, t0, t1, rid, sid, layer="route", ease="power1.inOut", offset=(0, 0)):
        """M2 device: move the screen element #sid (a sticker / character) along the route path rid, from start to end, between t0 and t1.
        Position is sampled every frame from the SVG path in screen space, so it keeps following the path while the camera moves."""
        sel = f"{self.id}_{layer}_{rid}"; ox, oy = offset
        self.G.J("{const o={p:0},el=document.getElementById('%s');let path=document.getElementById('%s');if(path&&path.tagName==='g')path=path.querySelector('path:last-child');"
                 "const put=()=>{if(!path||!el||!path.getPointAtLength||!path.getScreenCTM)return;const L=path.getTotalLength();if(!L)return;const pt=path.getPointAtLength(o.p*L).matrixTransform(path.getScreenCTM());"
                 "const st=el.closest('.stage3')||document.body,r=st.getBoundingClientRect(),sx=%d/r.width,sy=%d/r.height;"
                 "el.style.left=((pt.x-r.left)*sx-el.offsetWidth/2+%d)+'px';el.style.top=((pt.y-r.top)*sy-el.offsetHeight/2+%d)+'px';};"
                 "tl.to(o,{p:1,duration:%s,ease:'%s',onStart:put,onUpdate:put},%s);}" % (sid, sel, layout.W, layout.H, ox, oy, f(t1 - t0), ease, f(t0)))

    def rise(self, t, fid, eid, layer="highlight", dur=0.7, lift=0):
        """P2 device: a photo / sticker / character RISES out of a map feature — bottom-centre of #eid is placed on the feature's
        bounding-box centre (screen space, at that moment's camera) and it scales up from the ground like a pop-up book."""
        self.G.J("{const el=document.getElementById('%s');const put=()=>{const g=document.getElementById('%s_%s_%s');if(!el||!g||!g.getBBox||!g.getScreenCTM)return;"
                 "const bb=g.getBBox();const pt=new DOMPoint(bb.x+bb.width/2,bb.y+bb.height/2).matrixTransform(g.getScreenCTM());"
                 "const st=el.closest('.stage3')||document.body,r=st.getBoundingClientRect();"
                 "el.style.left=((pt.x-r.left)*%d/r.width-el.offsetWidth/2)+'px';el.style.top=((pt.y-r.top)*%d/r.height-el.offsetHeight-%d)+'px';};"
                 "tl.call(put,[],%s);tl.fromTo(el,{autoAlpha:0,scaleY:0.05,scaleX:0.6,transformOrigin:'50%% 100%%'},{autoAlpha:1,scaleY:1,scaleX:1,duration:%s,ease:'back.out(1.7)',immediateRender:false},%s);}"
                 % (eid, self.id, layer, fid, layout.W, layout.H, lift, f(t), f(dur), f(t + 0.02)))

    def disputed_out(self, t, did, dur=0.3):
        """Fade a disputed outline and its policy plate (use before the outro / when the camera leaves the border)."""
        self.G.J(f"tl.to('#{self.id}_disputed_{did}',{{opacity:0,duration:{f(dur)},ease:'power1.in'}},{f(t)});")
        for L in self.spec.get("labels", []):                                   # plate-less entries (plate:false, grouped) have no label
            if L.get("for") == did:
                self.G.J(f"tl.to('#{self.id}_lbl_{L['id']}',{{autoAlpha:0,duration:{f(dur)},ease:'power1.in'}},{f(t)});")

    def disputed_in(self, t, did, dur=0.4):
        """Disputed boundary/area: dashed line fades in, then its policy plates (controller / claimants) pop.
        The plates are `labels` entries in geo.json (geolint requires one per disputed feature, see docs/BORDER_POLICY.md)."""
        self.G.J(f"tl.fromTo('#{self.id}_disputed_{did}',{{opacity:0}},{{opacity:1,duration:{f(dur)},ease:'power2.out',immediateRender:false}},{f(t)});")
        for L in self.spec.get("labels", []):
            if L.get("for") == did:
                self.label_in(t + 0.25, L["id"])

    # ---------------------------------------------------------------- owner 2026-11-19: animated objects on the map
    def pin_ping(self, t, pid, dur=0.9, n=1):
        """Sonar ring bursting out of a pin head (use right after pin_in)."""
        self.G.J(f"tl.fromTo('#{self.id}_ping_{pid}',{{opacity:0.9,scale:0.3}},{{opacity:0,scale:3.2,duration:{f(dur)},ease:'power2.out',repeat:{n - 1},immediateRender:false}},{f(t)});")

    def disc_in(self, t, did, dur=0.9, frm="drop", dx=0):
        """Show a true-scale disc (geo.json `discs`). frm: drop = falls onto the map and settles · roll = rolls in from `dx` map-px west (default: 2.4 diameters) · pop."""
        sel = f"#{self.id}_disc_{did}"; org = f"()=>{{const e=document.querySelector('{sel}');return e?e.getAttribute('data-cx')+' '+e.getAttribute('data-cy'):'0 0'}}"
        if frm == "drop":
            self.G.J(f"tl.fromTo('{sel}',{{opacity:0,scale:1.9,svgOrigin:{org}}},{{opacity:0.92,scale:1,duration:{f(dur)},ease:'power3.in',immediateRender:false}},{f(t)});")
            self.G.J(f"tl.fromTo('{sel}',{{scale:1}},{{scale:0.97,duration:0.12,ease:'power1.out',yoyo:true,repeat:1,immediateRender:false}},{f(t + dur)});")
        elif frm == "roll":
            self.G.J(f"{{const e=document.querySelector('{sel}');const r=e?parseFloat(e.getAttribute('data-r')):100;const off={dx if dx else 0}||-(r*4.8);"
                     f"tl.fromTo(e,{{opacity:0.92,x:off,rotation:-540,svgOrigin:{org}}},{{x:0,rotation:0,duration:{f(dur)},ease:'power2.out',immediateRender:false}},{f(t)});}}")
        else:
            self.G.J(f"tl.fromTo('{sel}',{{opacity:0,scale:0.2,svgOrigin:{org}}},{{opacity:0.92,scale:1,duration:{f(dur)},ease:'back.out(1.6)',immediateRender:false}},{f(t)});")

    def disc_out(self, t, did, dur=0.6):
        """The disc lifts off the map (grows a little while it fades)."""
        sel = f"#{self.id}_disc_{did}"; org = f"()=>{{const e=document.querySelector('{sel}');return e?e.getAttribute('data-cx')+' '+e.getAttribute('data-cy'):'0 0'}}"
        self.G.J(f"tl.to('{sel}',{{opacity:0,scale:1.25,svgOrigin:{org},duration:{f(dur)},ease:'power2.in'}},{f(t)});")

    def disc_pulse(self, t, did, dur=0.8):
        sel = f"#{self.id}_disc_{did}"; org = f"()=>{{const e=document.querySelector('{sel}');return e?e.getAttribute('data-cx')+' '+e.getAttribute('data-cy'):'0 0'}}"
        self.G.J(f"tl.fromTo('{sel}',{{scale:1,svgOrigin:{org}}},{{scale:1.04,duration:{f(dur / 2)},ease:'sine.inOut',yoyo:true,repeat:1,immediateRender:false}},{f(t)});")

    def scalebar_in(self, t, dur=0.3):
        self.G.J(f"tl.fromTo('#{self.id}_scale',{{autoAlpha:0}},{{autoAlpha:1,duration:{f(dur)},immediateRender:false}},{f(t)});")

    def fade(self, t0, t1, to=0.0):
        self.G.J(f"tl.to('#{self.id}',{{opacity:{to},duration:{f(t1 - t0)},ease:'power1.inOut'}},{f(t0)});")


CSS = f"""
.geo{{position:absolute;overflow:hidden;background:{SEA}}}
.geo .geo-svg{{position:absolute;left:0;top:0}}
.geo .geo-ui{{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none}}
.geo .g-sphere{{fill:{SEA};stroke:none}}
.geo .g-grat{{fill:none;stroke:rgba(239,230,210,.14);stroke-width:1}}
.geo .g-land{{fill:{LAND};stroke:none}}
.geo.has-basemap .g-land,.geo.has-basemap .g-countries{{fill:none}}                    /* v3: the raster is the land */
.geo.has-basemap .g-border{{stroke:rgba(255,255,255,.55);stroke-width:1.4}}
.geo.has-basemap .geo-basemap{{image-rendering:auto}}
.v3 .geo.has-basemap{{background:#07132a}}   /* beyond the raster: Blue Marble's deep-ocean tone, not the v2 sea */
.v3 .geo{{background:#040914}}                                                                  /* vector globes float in near-black space */
.v3 .geo .g-sphere{{filter:drop-shadow(0 0 34px rgba(90,170,255,.55)) drop-shadow(0 0 6px rgba(140,200,255,.5))}}   /* atmosphere */
.v3 .geo:not(.has-basemap) .g-land{{fill:#3b5a49;stroke:rgba(190,220,200,.35);stroke-width:.8}}                  /* dusk land over the ocean gradient */
.v3 .geo .g-border{{stroke:rgba(255,255,255,.28);stroke-width:1.1}}
.v3 .geo .g-grat{{stroke:rgba(255,255,255,.07)}}
.v3 .geo .g-highlight{{fill:rgba(234,246,255,.92);stroke:#fff;stroke-width:2}}
.v3 .geo .geo-pin .pinhead{{left:-16px;top:-16px;width:32px;height:32px;border:5px solid #fff;background:#FF2D2D}}
.v3 .geo .geo-pin .pinlabel{{font-size:42px;top:-30px;left:26px;background:rgba(10,16,28,.9);border-left:7px solid #FF2D2D;border-radius:0 10px 10px 0;padding:6px 18px 4px}}
.v3 .geo .geo-pin.left .pinlabel{{right:26px;border-right:7px solid #FF2D2D;border-radius:10px 0 0 10px}}
.v3 .geo .geo-label{{font-size:34px;color:#fff;text-shadow:0 2px 8px rgba(0,0,0,.9)}}
.v3 .geo .geo-label.sea{{font-size:36px;color:rgba(255,255,255,.85);text-shadow:0 2px 8px rgba(0,0,0,.9)}}
.v3 .geo .geo-label.ink{{color:#fff;text-shadow:0 2px 6px rgba(0,0,0,.8)}}
.v3 .geo .geo-label.big{{font-family:'Lilita';font-weight:400;font-size:64px;letter-spacing:.04em;text-transform:uppercase;color:var(--acc,#FFD400);-webkit-text-stroke:2px #141414;paint-order:stroke fill;text-shadow:0 4px 0 rgba(0,0,0,.6),0 8px 18px rgba(0,0,0,.8)}}   /* title-weight place names (city halves, regions) */
.geo .g-countries{{fill:{LAND};stroke:none}}
.geo .g-border{{fill:none;stroke:rgba(239,230,210,.38);stroke-width:1.2;stroke-linejoin:round}}
.geo .g-highlight{{fill:{SAND};stroke:{CREAM};stroke-width:1.6;opacity:0}}
.geo .g-lift{{opacity:0}}                                                            /* v3 lifted highlight: shadow + flag/colour + white outline */
.geo .g-lift .lift-shadow{{fill:#ffffff}}
.geo .g-lift .lift-fill{{stroke:none}}
.geo .g-lift .lift-outline{{fill:none;stroke:#ffffff;stroke-width:7;stroke-linejoin:round}}
.geo .g-highlight.alt{{fill:{RED}}}
.geo .g-area{{fill:rgba(227,167,47,.35);stroke:{SAND};stroke-width:1.4}}
.geo .g-feature{{fill:none;stroke:{CREAM};stroke-width:2}}
.geo .g-feature.faint{{stroke:rgba(239,230,210,.32);stroke-width:1.2;stroke-dasharray:6 5}}
.geo .g-feature.draw{{fill:none;stroke:#FFD400;stroke-width:6;stroke-linejoin:round;stroke-linecap:round;opacity:0;filter:drop-shadow(0 0 4px rgba(0,0,0,.8))}}   /* border-draw reveal: route_draw on a feature outline (pathLength=1 like routes) */
.geo .g-feature.draw.trace{{stroke:#FFD400;stroke-width:5;filter:drop-shadow(0 0 8px rgba(255,212,0,.7)) drop-shadow(0 0 2px rgba(0,0,0,.8))}}   /* story border trace: a pen drawing the subject's outline (route_draw on an edge_* layer) */
.geo .g-route{{fill:none;stroke:{SAND};stroke-width:4;stroke-linecap:round;opacity:0}}
.geo .g-route.river{{stroke:#5FE3FF;stroke-width:7;stroke-linejoin:round;filter:drop-shadow(0 0 3px rgba(0,0,0,.9)) drop-shadow(0 0 1px rgba(0,0,0,.8))}}   /* rivers: bright over sand/orange fills, dark halo for contrast */
.geo .g-area.lake{{fill:#0E4F8F;stroke:#9ADCFF;stroke-width:1.6}}   /* NE lakes drawn above country fills (geo.json layer {{kind:area, cls:lake, source:ne-lakes}}) */
.geo .g-disputed{{fill:none;stroke:{CREAM};stroke-width:3;stroke-dasharray:10 8;stroke-linecap:round;opacity:0}}
.geo .g-disputed.area{{fill:rgba(239,230,210,.16);stroke-width:2}}
.geo .geo-pin{{position:absolute;width:0;height:0;transform-origin:0 0}}
.geo .geo-pin .pinhead{{position:absolute;left:-13px;top:-13px;width:26px;height:26px;border-radius:50%;background:{RED};border:4px solid {CREAM};box-shadow:0 4px 14px rgba(0,0,0,.45)}}
.geo .geo-pin .pinlabel{{position:absolute;left:22px;top:-24px;white-space:nowrap;font-family:'Oswald';font-weight:600;font-size:36px;letter-spacing:.04em;color:{CREAM};background:{INK};padding:4px 14px 2px;border-left:6px solid {RED}}}
.geo .geo-pin.outline .pinlabel{{-webkit-text-stroke:3px #0B1620;paint-order:stroke fill}}   /* pin-label edge over bright satellite pixels */
.geo .geo-pin.left .pinlabel{{left:auto;right:22px;border-left:0;border-right:6px solid {RED}}}   /* pins {{"side": "left"}}: label runs west of the head (avoids a neighbour to the east) */
.geo .geo-pin.back,.geo .geo-label.back{{visibility:hidden!important}}
.geo .geo-pin .ping{{position:absolute;left:-22px;top:-22px;width:44px;height:44px;border-radius:50%;border:5px solid #FF2D2D;opacity:0;pointer-events:none}}
.geo .g-disc{{opacity:0}}
/* owner 2026-11-19 — neon map lines: glowing border trace / route over the bright satellite raster */
.geo .g-feature.draw.neon{{stroke:#FFE600;stroke-width:7}}
.geo .g-highlight.neon{{fill:rgba(255,230,0,.10);stroke:#FFE600;stroke-width:4}}
.geo .g-route.neon{{stroke:#FF3B3B;stroke-width:8}}
.geo .g-route.neon.blue{{stroke:#36C9FF}}
.geo .g-route.neon.yellow{{stroke:#FFE600}}
.geo .g-route.neon.dashed{{stroke-dasharray:18 14}}
.geo .geo-label{{position:absolute;width:0;height:0}}
.geo .geo-label .lbl,.geo .geo-label>span{{position:absolute;left:0;top:0;transform:translate(-50%,-50%);white-space:nowrap}}
.geo .geo-label.al>span{{transform:translate(0,-50%)}}      /* cls "al": label starts at the anchor (runs east) */
.geo .geo-label.ar>span{{transform:translate(-100%,-50%)}}  /* cls "ar": label ends at the anchor (runs west)  */
.geo .geo-label{{font-family:'Oswald';font-weight:500;font-size:30px;letter-spacing:.14em;text-transform:uppercase;color:rgba(239,230,210,.85)}}
.geo .geo-label.ink{{color:{INK};opacity:1;text-shadow:none}}   /* plain label over a sand highlight */
.geo .geo-label.sea{{font-style:italic;font-family:'DM Serif';text-transform:none;letter-spacing:.06em;font-size:32px;color:rgba(239,230,210,.7)}}
.geo .geo-label.tag>span{{background:rgba(11,22,32,.9);border-left:5px solid {SAND};padding:6px 16px 4px;font-size:34px;letter-spacing:.1em;color:{CREAM};border-radius:4px}}   /* plated place/number label: legible over highlights and satellite alike (textqa) */
.geo .geo-label.tag.outline>span{{-webkit-text-stroke:3px #0B1620;paint-order:stroke fill}}   /* explicit dark glyph edge for labels over bright basemap pixels (textqa) */
.geo .geo-label.policy{{text-transform:none;letter-spacing:.02em;font-size:30px;line-height:1.15;color:{CREAM}}}
.geo .geo-label.policy .plate{{position:absolute;left:0;top:0;transform:translate(-50%,-50%);white-space:normal;width:max-content;max-width:520px;background:rgba(11,22,32,.92);border:2px solid {CREAM};padding:10px 18px 8px;text-align:left}}   /* long controller strings wrap instead of running into the right-hand UI column */
.geo .geo-label.policy .plate b{{display:block;font-weight:700;color:{SAND};font-size:26px;letter-spacing:.12em;text-transform:uppercase;margin-bottom:2px}}
.geo .geo-label.policy .plate i{{display:block;font-style:normal;color:rgba(239,230,210,.8);font-size:26px;margin-top:4px}}
.geo .geo-label.policy.small{{font-size:22px}}                                  /* continental scale: plate_cls "small" */
.geo .geo-label.policy.small .plate{{max-width:380px;padding:8px 12px 6px}}
.geo .geo-label.policy.small .plate b{{font-size:20px}} .geo .geo-label.policy.small .plate i{{font-size:19px}}
.geo .geo-scale{{position:absolute;left:40px;bottom:36px;font-family:'Oswald';font-size:24px;letter-spacing:.08em;color:{CREAM};visibility:hidden;opacity:0;background:rgba(11,22,32,.72);padding:6px 10px 4px;border-radius:6px}}   /* readable over a sand highlight (textqa contrast) */
.geo .geo-scale span{{display:block;line-height:36px;height:36px;white-space:nowrap;background:#0B1620;padding:0 8px;border-radius:4px}}   /* opaque label plate keeps the scale text legible over satellite/light-map pixels */
.geo .geo-scale .bar{{height:8px;background:{CREAM};border-left:3px solid {CREAM};border-right:3px solid {CREAM};margin-bottom:6px}}
"""


def policy_label_html(name, controller, claimants, note=""):
    """Disputed-border plate text per docs/BORDER_POLICY.md: name · Administered by X · Claimed by Y, Z (· note)."""
    cl = ", ".join(claimants) if isinstance(claimants, (list, tuple)) else str(claimants)
    al = 'data-layout-allow-overlap="true" data-layout-allow-occlusion="true"'
    extra = f"<i {al}>{html.escape(note)}</i>" if note else ""
    return (f'<div class="plate" {al}><b {al}>{html.escape(name)}</b><span {al}>Administered by {html.escape(controller)}'
            f'<br>Claimed by {html.escape(cl)}</span>{extra}</div>')


def policy_labels(disputed):
    """geo.json `disputed` entries -> `labels` entries (id = pl_<id>, for = <id>) ready for the scene spec."""
    out = []
    for d in disputed:
        if d.get("plate") is False: continue                      # outline only; its policy text lives on the plate named in `plate_group`
        out.append({"id": f"pl_{d['id']}", "for": d["id"], "lonlat": d["label_at"], "cls": ("policy " + d["plate_cls"]).strip() if d.get("plate_cls") else "policy",
                    "html": policy_label_html(d["name"], d["controller"], d["claimants"], d.get("note", ""))})
    return out
