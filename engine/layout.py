"""engine/layout.py — ONE place for the canvas format. Every engine module asks here instead of hard-coding 1080×1920.

    QW_FORMAT=short  (default)  1080×1920 vertical — Shorts / Reels / TikTok (docs/V3_LOOK.md zones)
    QW_FORMAT=wide              1920×1080 landscape — long-form YouTube (owner decision 2026-11-29: native 16:9, never a
                                vertical inset). Same episode data, same voice/timeline; the UI is re-set for the wide frame:

        ┌──────────────────────────────────────────────────────────────┐
        │ bug                                                           │
        │ ┌─ info column (x 80–940) ──────┐    full-bleed map, camera    │
        │ │ question / answer banner       │    anchored right of centre │
        │ │ option pills   (countdown ring)│                             │
        │ │ charts · big fact              │   stickers · characters ·   │
        │ │ word captions                  │   photos live over the map  │
        │ └────────────────────────────────┘                             │
        └──────────────────────────────────────────────────────────────┘

Episode files keep authoring in vertical coordinates (visuals.json x/y are 1080×1920). The remap functions below move
them into the wide frame; an episode can pin a wide position explicitly with "x_wide"/"y_wide"/"box_wide"/"anchor_wide".
"""
import os

FMT = os.environ.get("QW_FORMAT", "short").strip().lower() or "short"
WIDE = FMT == "wide"
W, H = (1920, 1080) if WIDE else (1080, 1920)
SW, SH = 1080, 1920                                   # the authoring canvas (vertical)
RESOLUTION = "landscape" if WIDE else "portrait"

# wide zones
COL_X, COL_W = 80, 860                                # info column
STAGE_X0, STAGE_X1 = 1000, 1860                       # where floating props (stickers / characters / photos) live over the map
MAP_ANCHOR_WIDE = [1400, 560]
CTA_HOLD_WIDE = 0.6                                   # seconds of the CTA scene kept in wide (the reveal visual settles; no outro UI)
K_WIDE = 0.92
K_SUBJECT_WIDE = 3.0                                  # cameras aimed at the highlight subject zoom up to 3× the authored k (same pixels on a 1920 canvas read half-size; small subjects like Venezuela need more), capped by the fit below
RASTER_MAG = 2.6                                      # subject zooms stop where the stitched raster would be magnified more than this (softness budget)
K_SUBJECT_MIN = 0.55                                  # ...and may back off to 0.55× when the subject is taller than the frame
SUBJ_MAX_W, SUBJ_MAX_H = 640, 720                     # ...but the subject must still fit the map area right of the overlay column                                         # zoom factor applied to authored flat-map k in wide (frame is 1080 tall, the short map box 1180–1920)                         # camera focus right of centre so the subject is not under the info column


def kb_frame():
    """Ken Burns plate frame = canvas × 1.2 centred (left, top, w, h)."""
    if not WIDE: return (-108, -201, 1296, 2322)              # the vertical frame as it always was (byte-identical index.html)
    return (-192, -108, 2304, 1296)


def geo_box(box=None, box_wide=None):
    """Default map box: vertical = the given box (or 0,0,1080,1180); wide = full bleed unless the episode pins box_wide."""
    if WIDE: return tuple(box_wide) if box_wide else (0, 0, W, H)
    return tuple(box) if box else (0, 0, SW, 1180)


def geo_fit_extent(anchor, box=None):
    """Wide only: the base projection is fitted into a short-sized box (the episode's vertical map box, default 1080×1180) centred on
    the camera anchor, so k/lonlat cameras authored for the vertical format frame the same ground at the same scale.
    (A full 1920×1080 fit zoomed landscape regions ~1.7× closer and pushed the subject off to the frame edge.)"""
    if not WIDE: return None
    _, _, fw, fh = geo_box_short(box)
    ax, ay = anchor
    return [[ax - fw / 2, ay - fh / 2], [ax + fw / 2, ay + fh / 2]]


def geo_box_short(box=None):
    return tuple(box) if box else (0, 0, SW, 1180)


def geo_anchor(anchor=None, anchor_wide=None):
    if WIDE: return list(anchor_wide) if anchor_wide else list(MAP_ANCHOR_WIDE)
    return list(anchor) if anchor else None


PROP_SCALE_WIDE = 0.72                                # stickers/characters authored for a 1080-wide frame are too big next to a 16:9 map
_prop_slots = {"right": 0, "bottom": 0}               # stacking order within a compose run (deterministic: element order in visuals.json)


def photo_size(w, h):
    """Photos in wide: at most 300 px wide so they fit the right-edge prop strip (x 1560–1860) beside the subject."""
    if not WIDE: return w, h
    k = min(PROP_SCALE_WIDE, 300 / max(w, 1)); return round(w * k), round(h * k)


def prop_size(size):
    return round(size * PROP_SCALE_WIDE) if WIDE else size


def prop_xy(x, y, size_w=0, size_h=0, el=None):
    """Sticker / character / photo position. Vertical coords → an L-shaped prop zone in the wide frame that stays clear of the
    map subject (camera anchor [1260,560] ± ~450 px): props that sat over the map in the vertical cut (y < 1180) stack down
    the right edge; props from the lower band stack along the bottom. size_w/size_h are the WIDE (already scaled) sizes.
    (2026-11-29 owner review: props covered the subject and its labels; they were also too big.)"""
    if not WIDE: return x, y
    if el and "x_wide" in el: return el["x_wide"], el.get("y_wide", y)
    if y < 1180:
        k = _prop_slots["right"]; _prop_slots["right"] += 1
        nx = STAGE_X1 - size_w; ny = 110 + (k % 4) * (size_h + 40)        # 4 slots down the right edge; consecutive elements (one beat) never share one
    else:
        k = _prop_slots["bottom"]; _prop_slots["bottom"] += 1
        ny = H - 60 - size_h; nx = STAGE_X1 - size_w - (k % 3) * (size_w + 40)   # 3 slots along the bottom, right to left
    return round(nx), round(ny)


def chart_box(x, y, w, h=None, el=None):
    """Charts (bars / split / compare / counter / strip): the info column in wide; heights capped to the frame."""
    if not WIDE: return x, y, w, h
    if el and "x_wide" in el: return el["x_wide"], el.get("y_wide", 150), el.get("w_wide", w), el.get("h_wide", h)
    ny = 150 + max(0, y - 230) * 0.5
    nw = min(w, COL_W)
    nh = None if h is None else min(h, H - ny - 60)
    return COL_X, round(ny), round(nw), (None if nh is None else round(nh))


def wide_css():
    """Overrides appended after quiz/charts/fx CSS when WIDE — keeps the vertical sheet untouched."""
    if not WIDE: return ""
    return """
/* ---- wide (16:9) overrides — engine/layout.py ---- */
.v3 .scrim{width:1920px}
.v3 .scrim-top{top:0;left:0;width:1040px;height:1080px;background:linear-gradient(90deg,rgba(0,0,0,.50) 0%,rgba(0,0,0,.34) 55%,rgba(0,0,0,0) 100%)}   /* light backing for the column only — the map stays visible edge to edge (owner 2026-11-30) */
.v3 .scrim-bot{top:760px;height:320px;background:linear-gradient(0deg,rgba(0,0,0,.82) 0%,rgba(0,0,0,.5) 55%,rgba(0,0,0,0) 100%)}
.v3 .bug{left:80px;top:44px;font-size:28px}
.v3 .hook3{left:80px;top:140px;width:900px;text-align:left;font-size:82px;line-height:1.02}   /* ≤ 3 lines above the pills even with a long word (ep31 "LANDLOCKED" wrapped to 4 at 92px and ran under option A) */
.v3 .hook3.m{font-size:72px} .v3 .hook3.s{font-size:62px}
.v3 .pills{left:80px;top:500px;width:720px;height:400px}
.v3 .pill{width:720px;height:116px;font-size:54px;gap:22px;padding:0 28px 0 20px}
.v3 .pill:nth-child(1){top:0} .v3 .pill:nth-child(2){top:140px} .v3 .pill:nth-child(3){top:280px}
.v3 .pill .let{flex:0 0 66px;width:66px;height:66px;line-height:66px;font-size:40px}
.v3 .pill .pflag{flex:0 0 76px;width:76px;height:76px} .v3 .pill .pemo{flex:0 0 72px;width:72px;height:72px}
.v3 .ring3{left:840px;top:600px;width:200px;height:200px}
.v3 .tease3{left:80px;top:900px;width:720px;text-align:left;font-size:32px}
.v3 .banner3{left:80px;top:170px;width:860px;text-align:left;font-size:124px}
.v3 .banner3.m{font-size:100px} .v3 .banner3.s{font-size:80px}
.v3 .bannersub{left:84px;top:320px;width:860px;text-align:left;font-size:40px;white-space:normal;line-height:1.25}
.v3 .geo .geo-label.tag>span{font-size:28px;padding:4px 12px 3px}  .v3 .geo .geo-pin .pinlabel{font-size:28px}  .v3 .geo .geo-label.sea{font-size:30px}   /* map labels ~15 % smaller: the subject is smaller next to the column */
.v3 .fact3{left:80px;width:860px;top:640px !important;text-align:left;font-size:66px}
.v3 .fact3.m{font-size:58px} .v3 .fact3.s{font-size:50px}
.v3 .fact3::before{left:-30px;right:-30px}
.v3 .cap, .cap{top:960px;left:80px;width:900px;text-align:left;font-size:54px}
.v3 .cta3{left:80px;top:700px;width:860px;text-align:left}
.v3 .credit3{left:80px;top:1020px;width:900px;text-align:left}
.v3 .o-dim,.v3 .outro3{width:1920px;height:1080px}
.v3 .o-logo{left:820px;top:96px;width:280px;height:280px}
.v3 .o-name{left:460px;top:400px;width:1000px;font-size:96px}
.v3 .o-head{left:480px;top:520px;width:960px;font-size:54px}
.v3 .o-btn{top:620px} .v3 .o-like{left:520px} .v3 .o-sub{left:980px}
.v3 .o-burst{left:650px;top:604px} .v3 .o-cursor{left:690px;top:650px}
.v3 .o-soc{top:790px}
.v3 .o-url{left:610px;top:950px}
.chart.erase{width:1920px !important}
.fxvs,.fxlayer{width:1920px;height:1080px}
"""
