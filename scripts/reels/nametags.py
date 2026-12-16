"""Name tags: a rider's first name in small white text that floats above their head and moves with
them for a second or two, while the voice-over says it.

Plan, on a video segment or a cutaway:
    "nameTags": [{"name": "owen", "at": 9.6, "for": 1.6, "x": 0.5, "y": 0.5}]
`at` / `for` = seconds from the segment (or cutaway) start; `x`/`y` = a spot on that rider in the picture as
the reel shows it, at `at` (or at `pick`, when another moment shows the rider more clearly).

Whoever writes the plan picks the rider by position. Nothing here recognises faces or works out who somebody
is: Apple's on-device Vision says where people are in each frame (vision.swift `people`), and the rider under
the picked spot is followed from frame to frame by place, size and jersey colour. Teammates wear the same kit,
so the follower is built to give up rather than guess: it stops where riders overlap, where another rider
fits nearly as well, or after a short gap, and the tag fades out there. A missing tag is fine, a wrong name
is not.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import statistics
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import vision
from .config import Project
from .util import ReelsError, clamp, log, read_json, slugify, write_json

KEYS = {"name", "at", "for", "x", "y", "pick"}
W, H = 1080, 1920  # the template's frame; every size below is in its pixels
DEFAULT_SECONDS = 1.6
MIN_SECONDS, MAX_SECONDS = 0.5, 6.0  # shorter reads as a glitch; a tag isn't a label that stays up
MAX_CHARS = 18
FONT, TEXT_H, GAP = 42, 64, 10  # text size, height of text + pointer, and the space left above the helmet
SAFE_TOP, BUTTONS_TOP, BUTTONS_LEFT, EDGE = 220, 1000, 950, 24
CACHE_VERSION = 1  # bump when vision.swift's `people` output changes

# Following (see follow()). Distances are in rider sizes: sqrt(width x height) of their box.
REACH, REACH_START = 0.3, 0.55  # how far from the predicted spot a match may be; looser until the speed is known
SCALE = math.log(1.3)  # how much the height may change between two sightings
COLOURS = 0.72  # least similarity (0-1) of the torso's colours
RIVAL = 1.8  # another rider whose match costs less than this many times the best one is too close to call
HIDDEN = 0.45  # share of the smaller box covered by another box: one rider is in front of the other
MAX_GAP = 4  # frames a rider may go unseen before the track ends
SAFETY = 2  # frames dropped before a track was lost: the last sightings are the least sure
GONE = "left the frame"
LOST = "lost sight of the rider"
SMOOTH = 2.5  # frames (sigma) of the zero-lag smoothing


# --------------------------------------------------------------------------
# Following one rider through the detections
# --------------------------------------------------------------------------


def sightings(rows: list[dict]) -> list[list[dict]]:
    """Per frame, everyone Vision found, in pixels of the 1080x1920 frame: {x, y (top), w, h, colours, head}."""
    out = []
    for r in rows:
        seen = []
        for p in r.get("people") or []:
            x, y, w, h = p["box"]
            if w > 0 and h > 0:
                seen.append({"x": (x + w / 2) * W, "y": y * H, "w": w * W, "h": h * H, "colours": p.get("colours") or [], "head": None})
        for hd in r.get("heads") or []:
            hx, hy, nx, ny = hd["x"] * W, hd["y"] * H, hd["neck"][0] * W, hd["neck"][1] * H
            inside = [s for s in seen if abs(hx - s["x"]) < 0.55 * s["w"] and -0.08 * s["h"] < hy - s["y"] < 0.35 * s["h"]
                      and abs(nx - s["x"]) < 0.55 * s["w"] and ny - s["y"] < 0.45 * s["h"]]  # fmt: skip
            if inside:  # the box this head fits the top of best
                s = min(inside, key=lambda s: abs(hy - s["y"]) + abs(hx - s["x"]) * 0.2)
                if s["head"] is None:
                    s["head"] = (hx, hy)
        out.append(seen)
    return out


def _alike(a: list[float], b: list[float]) -> float:
    """0-1: how much two torsos' colours overlap (1 when either is unknown)."""
    return sum(math.sqrt(p * q) for p, q in zip(a, b)) if a and b else 1.0


def _covered(a: dict, b: dict) -> float:
    """Share of the smaller of two boxes that the other one covers."""
    ox = min(a["x"] + a["w"] / 2, b["x"] + b["w"] / 2) - max(a["x"] - a["w"] / 2, b["x"] - b["w"] / 2)
    oy = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return max(0.0, ox) * max(0.0, oy) / max(1e-6, min(a["w"] * a["h"], b["w"] * b["h"]))


def _cost(prev: dict, new: dict, dx: float, dy: float, reach: float, colours: list[float], slack: float = 0.0) -> float | None:
    """How badly `new` fits as `prev` moved on by (dx, dy): 0 = exactly, None = it can't be them."""
    size = math.sqrt(prev["w"] * prev["h"])
    far = math.hypot(new["x"] - prev["x"] - dx, new["y"] - prev["y"] - dy) / size
    grew = abs(math.log(new["h"] / prev["h"]))
    like = _alike(colours, new["colours"])
    if far > reach or grew > SCALE + slack or like < COLOURS:
        return None
    return far / reach + 0.5 * grew / SCALE + (1 - like) / (1 - COLOURS)


def pick(frame: list[dict], x: float, y: float) -> tuple[dict | None, str]:
    """The rider at (x, y) px: the box around that spot; inside two boxes, the one whose upper body it's on."""
    inside = [s for s in frame if abs(x - s["x"]) <= s["w"] / 2 + 12 and s["y"] - 40 <= y <= s["y"] + s["h"] + 12]
    if not inside:
        return None, "nobody found at that spot" if frame else "nobody found in that frame"

    def off(s: dict) -> float:
        return math.hypot((x - s["x"]) / s["w"], (y - s["y"] - 0.3 * s["h"]) / s["h"])

    inside.sort(key=off)
    if len(inside) > 1 and off(inside[1]) < 1.5 * off(inside[0]) + 0.05:
        return None, "two riders overlap at that spot"
    return inside[0], ""


def shifts(rows: list[dict]) -> list[tuple[float, float]]:
    """Per frame, how far (px) the whole picture moved since the frame before: the camera bumping or swinging."""
    out = []
    for r in rows:
        x, y = r.get("shift") or (0.0, 0.0)
        out.append((x * W, y * H) if abs(x) < 0.35 and abs(y) < 0.35 else (0.0, 0.0))  # further than that is a misreading
    return out


def _panned(moves: list[tuple[float, float]], a: int, b: int) -> tuple[float, float]:
    """How far the picture moved from frame a to frame b (b may be earlier)."""
    lo, hi, sign = (a + 1, b + 1, 1) if b >= a else (b + 1, a + 1, -1)
    return sign * sum(m[0] for m in moves[lo:hi]), sign * sum(m[1] for m in moves[lo:hi])


def follow(frames: list[list[dict]], moves: list[tuple[float, float]], start: int, rider: dict, step: int = 1) -> tuple[dict[int, dict], str]:
    """The rider picked in frame `start`, frame by frame forwards (step 1) or backwards (-1) for as long as it is
    surely the same person: {frame: sighting} and why it ended ("" = reached the last frame)."""
    track = {start: rider}
    last, last_i, known = rider, start, 0
    v, own = (0.0, 0.0), (0.0, 0.0)  # px a frame across the picture, and what's left of it without the camera's own movement
    colours = list(rider["colours"])
    others = [(start, s) for s in frames[start] if s is not rider]  # the latest sighting of everyone else nearby
    i = start + step
    why = ""
    while 0 <= i < len(frames):
        gap = abs(i - last_i)
        if gap > MAX_GAP + 1:
            break
        reach = (REACH if known >= 2 else REACH_START) + 0.04 * (gap - 1)
        cam = _panned(moves, last_i, i)
        # where they should be now: carried along by the camera's movement, or (when that was misread) at the same speed, or still
        guesses = [(cam[0] + own[0] * gap, cam[1] + own[1] * gap), (v[0] * gap, v[1] * gap), (0.0, 0.0)]
        fits = []
        for s in frames[i]:
            c = _best(last, s, guesses, reach, colours, 0.05 * (gap - 1))
            if c is None:
                continue
            # someone else who was already there explains this sighting better: it's them, not our rider
            theirs = [_best(o, s, [_panned(moves, oi, i), (v[0] * abs(i - oi), v[1] * abs(i - oi))], reach, o["colours"]) for oi, o in others]
            if any(t is not None and t < c for t in theirs):
                continue
            fits.append((c, s))
        fits.sort(key=lambda f: f[0])
        if len(fits) > 1 and fits[1][0] < RIVAL * fits[0][0] + 0.25:
            why = "another rider is too close to tell them apart"
            break
        taken = fits[0][1] if fits else None
        if taken:
            if any(o is not taken and _covered(taken, o) > HIDDEN and o["h"] > 0.75 * taken["h"] for o in frames[i]):
                why = "another rider crosses in front"
                break
            now = ((taken["x"] - last["x"]) / gap, (taken["y"] - last["y"]) / gap)
            rest = (now[0] - cam[0] / gap, now[1] - cam[1] / gap)
            k = 1.0 if known == 0 else 0.5
            v = (v[0] + k * (now[0] - v[0]), v[1] + k * (now[1] - v[1]))
            if math.hypot(*rest) < 0.2 * math.sqrt(taken["w"] * taken["h"]):  # else the camera's movement was misread here
                own = (own[0] + k * (rest[0] - own[0]), own[1] + k * (rest[1] - own[1]))
            known += 1
            if taken["colours"] and colours:
                colours = [0.9 * a + 0.1 * b for a, b in zip(colours, taken["colours"])]
            track[i], last, last_i, why = taken, taken, i, ""
        elif not why:
            why = _why_lost(last, *min(guesses, key=lambda g: math.hypot(*g)), frames[i])
        seen = [(i, s) for s in frames[i] if s is not taken]
        others = seen + [(oi, o) for oi, o in others if abs(i - oi) <= MAX_GAP and not any(_covered(o, s) > 0.5 for _, s in seen)]
        i += step
    if last_i == i - step and not 0 <= i < len(frames):
        why = ""
    return track, why


def _best(prev: dict, new: dict, guesses: list[tuple[float, float]], reach: float, colours: list[float], slack: float = 0.0) -> float | None:
    costs = [c for c in (_cost(prev, new, dx, dy, reach, colours, slack) for dx, dy in guesses) if c is not None]
    return min(costs, default=None)


def _why_lost(last: dict, dx: float, dy: float, seen: list[dict]) -> str:
    x, y = last["x"] + dx, last["y"] + dy
    if x - last["w"] * 0.6 < 0 or x + last["w"] * 0.6 > W or y < 0 or y > H:
        return GONE
    where = {**last, "x": x, "y": y}
    if any(_covered(where, s) > 0.3 for s in seen):
        return "hidden by another rider"
    if last["h"] < 0.11 * H:
        return "too small to follow"
    return LOST


def steady(track: dict[int, dict], moves: list[tuple[float, float]], lo: int, hi: int) -> list[tuple[float, float, float]]:
    """Where the top of the rider's helmet is in every frame [lo, hi): (x, y, height of the rider), gaps filled and
    detection jitter smoothed out. The smoothing is done relative to the camera's own movement, so when the
    picture jolts or swings the tag moves with the rider instead of floating after them."""
    idx = sorted(track)
    heads = [i for i in idx if track[i]["head"]]
    # the face is a steadier guide than the box; the box says where the helmet ends
    side = {i: (track[i]["head"][0] - track[i]["x"]) / track[i]["w"] for i in heads}
    down = {i: (track[i]["head"][1] - track[i]["y"]) / track[i]["h"] for i in heads}

    def near(known: dict[int, float], i: int, empty: float) -> float:
        return statistics.median(known[j] for j in sorted(known, key=lambda j: abs(j - i))[:5]) if known else empty

    raw: dict[int, tuple[float, float, float]] = {}
    for i in idx:
        s = track[i]
        face_x = s["head"][0] if s["head"] else s["x"] + near(side, i, 0.0) * s["w"]
        face_y = s["head"][1] if s["head"] else s["y"] + near(down, i, 0.0) * s["h"]
        raw[i] = (face_x, min(s["y"], face_y - 0.14 * s["h"]) if heads else s["y"], s["h"])
    full: list[tuple[float, float, float]] = []
    for i in range(idx[0], idx[-1] + 1):
        if i in raw:
            full.append(raw[i])
            continue
        a, b = max(j for j in idx if j < i), min(j for j in idx if j > i)
        total = _panned(moves, a, b)  # through a gap: carried by the camera, the rest shared out evenly
        done, f = _panned(moves, a, i), (i - a) / (b - a)
        full.append((raw[a][0] + done[0] + (raw[b][0] - raw[a][0] - total[0]) * f, raw[a][1] + done[1] + (raw[b][1] - raw[a][1] - total[1]) * f,
                     raw[a][2] + (raw[b][2] - raw[a][2]) * f))  # fmt: skip
    # The camera's path. A step that's far from what the rider did was misread (a fast swing, a bump that blurs
    # the frame): there the sightings themselves say how far the picture jumped.
    went = [(full[k][0] - full[k - 1][0], full[k][1] - full[k - 1][1]) for k in range(1, len(full))]
    own = [(w[0] - m[0], w[1] - m[1]) for w, m in zip(went, moves[idx[0] + 1 :])]
    cam = [(0.0, 0.0)]
    for k, (w, m) in enumerate(zip(went, moves[idx[0] + 1 :])):
        usual = [statistics.median(o[a] for o in own[max(0, k - 4) : k + 5]) for a in (0, 1)]
        step = [m[a] if abs(own[k][a] - usual[a]) < 20 + 0.05 * full[k][2] else w[a] - usual[a] for a in (0, 1)]
        cam.append((cam[-1][0] + step[0], cam[-1][1] + step[1]))
    rest = [(p[0] - c[0], p[1] - c[1], p[2]) for p, c in zip(full, cam)]
    rest = [tuple(statistics.median(r[a] for r in rest[max(0, k - 2) : k + 3]) if 2 <= k < len(rest) - 2 else rest[k][a] for a in range(3))
            for k in range(len(rest))]  # fmt: skip
    out = []
    for i in range(lo, hi):
        k = i - idx[0]
        acc, weight = [0.0, 0.0, 0.0], 0.0
        radius = min(round(SMOOTH * 3), k, len(rest) - 1 - k)  # an even window, so there's no pull at either end
        for j in range(k - radius, k + radius + 1):
            g = math.exp(-0.5 * ((j - k) / SMOOTH) ** 2)
            weight += g
            acc = [a + g * v for a, v in zip(acc, rest[j])]
        x, y, h = (a / weight for a in acc)
        out.append((x + cam[k][0], y + cam[k][1], h))
    return out


# --------------------------------------------------------------------------
# Looking at the clip
# --------------------------------------------------------------------------


def detections(project: Project, sg: Any, windows: list[tuple[int, int]], fps: int) -> list[dict[int, dict]]:
    """vision.swift `people` for stretches [lo, hi) of a clip (frames from its start): one {frame: row} per window.

    They're looked for in the picture exactly as the reel frames it: 360 view and camera move, stabilization, crop
    and speed (punch-ins are added to the result). The clip is always staged from its first frame, because starting it
    later picks slightly different source frames, and in stabilized 360 footage that moves a rider by up to 100 px.
    Kept in library/telemetry/riders/, so the editor, which can't run this in its sandbox, has it too."""
    spec = sg.spec
    ident = {k: spec.get(k) for k in ("in", "speed", "frame", "zoom", "focusX", "focusY", "sphere")}
    blob = json.dumps([CACHE_VERSION, sg.asset.get("hash"), ident, fps], sort_keys=True, default=str)
    stem = f"{sg.asset['id']}-{hashlib.sha1(blob.encode()).hexdigest()[:16]}"
    folder = project.root / "library" / "telemetry" / "riders"
    paths = [folder / f"{stem}-{lo}-{hi}.json" for lo, hi in windows]
    todo = [(w, p) for w, p in dict(zip(windows, paths)).items() if not p.exists()]
    if todo:
        if os.environ.get("REELS_TRACKING") == "off":
            raise ReelsError("riders aren't followed inside the editor: run ./reels check on this plan and the tag shows here too")
        why = vision.available()
        if why:
            raise ReelsError("name tags" + why.removeprefix("hand anchoring and depth"))
        from .render import stage_video

        log(f"  looking for riders in {sg.asset['id']} ({sum(hi - lo for (lo, hi), _ in todo) / fps:.0f}s of footage)…")
        frames = max(hi for (_, hi), _ in todo)
        sub = replace(sg, frames=frames, spec=dict(spec, out=min(spec["out"], spec["in"] + frames / fps * spec["speed"])))
        with tempfile.TemporaryDirectory(prefix="reels-riders-") as td:
            clip = Path(td) / "look.mp4"
            stage_video(project, sub, clip, fps, audio=False)
            folder.mkdir(parents=True, exist_ok=True)
            for (lo, hi), path in todo:
                write_json(path, vision.people(project, clip, lo, hi))
    return [{r["i"]: r for r in read_json(p)["rows"]} for p in paths]


# --------------------------------------------------------------------------
# Plan -> placed tags
# --------------------------------------------------------------------------


def _seconds(raw: dict, key: str, default: float | None, lo: float, hi: float, errors: list[str], where: str) -> float | None:
    v = raw.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        errors.append(f"{where}: {key} must be a number from {lo:g} to {hi:g}")
        return None
    return float(v)


def punch_at(keys: list | None, f: int) -> tuple[float, float, float]:
    """(scale, originX, originY) of a punch-in at a frame, eased exactly as the template eases the footage (SegmentView.punchAt)."""
    if not keys:
        return 1.0, 0.5, 0.5
    if f <= keys[0][0]:
        return tuple(keys[0][1:4])
    for a, b in zip(keys, keys[1:]):
        if f < b[0]:
            want, lo, hi = (f - a[0]) / max(1, b[0] - a[0]), 0.0, 1.0
            for _ in range(30):  # cubic-bezier(0.25, 0.9, 0.3, 1): find the curve's parameter at this x
                t = (lo + hi) / 2
                lo, hi = (t, hi) if 3 * (1 - t) ** 2 * t * 0.25 + 3 * (1 - t) * t * t * 0.3 + t**3 < want else (lo, t)
            e = 3 * (1 - t) ** 2 * t * 0.9 + 3 * (1 - t) * t * t + t**3
            return tuple(a[k] + (b[k] - a[k]) * e for k in (1, 2, 3))
    return tuple(keys[-1][1:4])


def tag_width(text: str) -> float:
    return len(text) * FONT * 0.56 + 12


def obstacles(props: dict) -> list[tuple[int, int, float, float, float, float]]:
    """(first frame, end frame, left, top, right, bottom) px of everything a tag must not sit on. `props` = the reel's
    template props as placed: text widths are estimates, on the generous side."""
    from .exhibits import _band, _lines, bounds
    from .progress import BAR_HEIGHT, BAR_TOP
    from .render import ROUTE_SIZE, ROUTE_TOP, STAT_ROW, STATS_TOP

    out = []

    def text(item: dict, words: str, kind: str, size: float) -> None:
        top, bottom = _band(item, kind)
        half = min(440.0, len(words) * size * 0.3 + 20) if _lines(words) == 1 else 440.0
        out.append((item["startFrame"], item["endFrame"], W / 2 - half, top - 8, W / 2 + half, bottom + 8))

    for p in props.get("captions") or []:
        text(p, " ".join(w["text"] for w in p["words"]), "caption", 58)
    for b in props.get("beats") or []:
        text(b, b["text"], "beat", 60)
    hook = props.get("hook")
    if hook and hook.get("size") == "big":
        out.append((hook["startFrame"], hook["endFrame"], 0, 0, W, H))
    elif hook:
        text(hook, hook["text"], "hook", 72)
    for e in props.get("exhibits") or []:
        out.append((e["startFrame"], e["endFrame"], *bounds(e)))
    stats = props.get("stats") or []
    for s in stats:
        rows = max(sum(1 for o in stats if o["startFrame"] <= f < o["endFrame"]) for f in (s["startFrame"], s["endFrame"] - 1))
        out.append((s["startFrame"], s["endFrame"], 40, STATS_TOP, 620, STATS_TOP + rows * STAT_ROW))
    for r in props.get("routes") or []:
        out.append((r["startFrame"], r["endFrame"], W - 60 - ROUTE_SIZE, ROUTE_TOP, W, ROUTE_TOP + ROUTE_SIZE))
    for b in props.get("progress") or []:
        out.append((b["startFrame"], b["endFrame"], 0, BAR_TOP, W, BAR_TOP + BAR_HEIGHT))
    card = props.get("titleCard")
    if card:
        out.append((card["startFrame"], card["endFrame"], 0, 0, W, H))
    return out


def _place(x: float, y: float, text: str) -> tuple[float, float, str]:
    """(x, bottom y) of the tag for a helmet top at (x, y), and why it can't be shown there ("" = it can)."""
    half, bottom = tag_width(text) / 2, y - GAP
    if not 0 <= x <= W or not 0 <= y <= H:
        return x, bottom, GONE
    if bottom - TEXT_H < SAFE_TOP:
        return x, bottom, "their head is under Instagram's top bar"
    right = BUTTONS_LEFT if bottom > BUTTONS_TOP else W - EDGE
    at = clamp(x, EDGE + half, right - half)
    if abs(at - x) > half - 14:  # the name would no longer be over their head
        return at, bottom, "they're under Instagram's buttons" if bottom > BUTTONS_TOP and x > W / 2 else "they're at the edge of the frame"
    return at, bottom, ""


def headless(track: dict[int, dict], i: int) -> bool:
    """Whether the rider is cut off by the side of the picture around frame i with no head in sight: a name would float over
    their back. (Riders seen whole from behind have no face to find either, and are fine.)"""
    s = track[min(track, key=lambda j: abs(j - i))]
    cut = s["x"] - s["w"] / 2 < 8 or s["x"] + s["w"] / 2 > W - 8
    return cut and not any(track[j]["head"] for j in track if abs(j - i) <= 10)


def _hosts(segs: list) -> list[tuple[Any, int, Any, str, list]]:
    """(segment, first reel frame, its clip, where, raw tags) for every segment and cutaway with tags."""
    out = []
    for sg in segs:
        if getattr(sg, "disabled", False):
            continue
        if sg.spec.get("nameTags"):
            out.append((sg, sg.start, sg, f"segment {sg.index + 1}", sg.spec["nameTags"]))
        for c in sg.spec.get("_cutaways") or []:
            if c["seg"].spec.get("nameTags"):
                out.append((sg, sg.start + c["start"], c["seg"], c["where"], c["seg"].spec["nameTags"]))
    return out


def build_tags(project: Project, plan: dict, segs: list, limit: int, fps: int, props: dict, errors: list[str], warnings: list[str]) -> list[dict]:
    """Every name tag in the plan, followed and placed: [{"props": template props or None when it can't be shown,
    "where", "name", "asked": (first, end frame), "note"}]. `props` = what else is on screen (see obstacles)."""
    if plan.get("nameTags"):
        errors.append('nameTags go on the segment or cutaway the rider is in, not on the plan')
    found = _hosts(segs)
    if not found:
        return []
    busy = obstacles(props)
    out: list[dict] = []
    for sg, base, clip, host, raws in found:
        if not isinstance(raws, list):
            errors.append(f'{host}: nameTags must be a list like [{{"name": "owen", "at": 9.6, "for": 1.6, "x": 0.5, "y": 0.5}}]')
            continue
        for n, raw in enumerate(raws):
            where = f"{host} name tag {n + 1}"
            tag = _tag(project, segs, sg, base, clip, raw, where, limit, fps, busy, out, errors, warnings)
            if tag:
                tag["path"] = (f"/segments/{sg.index}" + (f"/cutaways/{_cut_index(sg, clip)}" if clip is not sg else "") + f"/nameTags/{n}")
                if tag["props"] and sg.spec.get("timeline"):
                    tag["props"]["ownerSegmentIndex"] = sg.index
                out.append(tag)
    return out


def _cut_index(sg: Any, clip: Any) -> int:
    c = next(c for c in sg.spec["_cutaways"] if c["seg"] is clip)
    return int(c["where"].rsplit(" ", 1)[1]) - 1


def window(clip: Any, start: int, end: int, spot: int, fps: int) -> tuple[int, int]:
    """The stretch of the clip to look at: whole seconds, so nudging at/for/x/y rarely means looking again."""
    return min(start, spot) // fps * fps, min(clip.frames, -(-max(end, spot + 1) // fps) * fps)


def _asked_window(clip: Any, raw: Any, fps: int) -> tuple[int, int] | None:
    """window() of a raw tag, None when it has a problem of its own (reported when it's its turn)."""
    try:
        at, secs = float(raw["at"]), float(raw.get("for", DEFAULT_SECONDS))
        start, spot = round(at * fps), round(float(raw.get("pick", at)) * fps)
        lo, hi = window(clip, start, min(round((at + secs) * fps), clip.frames), spot, fps)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return None
    return (lo, hi) if 0 <= lo < hi else None


def _tag(project: Project, segs: list, sg: Any, base: int, clip: Any, raw: Any, where: str, limit: int, fps: int,
         busy: list, placed: list[dict], errors: list[str], warnings: list[str]) -> dict | None:  # fmt: skip
    from .punch import punch_keys

    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"].strip():
        errors.append(f'{where}: use {{"name": "owen", "at": 9.6, "for": 1.6, "x": 0.5, "y": 0.5}} — x/y is a spot on that rider at that moment')
        return None
    unknown = sorted(k for k in set(raw) - KEYS if not k.startswith("_"))
    if unknown:
        errors.append(f"{where}: unknown field(s) {', '.join(unknown)} — name tags take {', '.join(sorted(KEYS))}")
        return None
    if clip.kind != "video":
        errors.append(f"{where}: name tags follow a rider through video — a photo can't have one")
        return None
    name = " ".join(raw["name"].split()).lower()
    if len(name) > MAX_CHARS:
        errors.append(f"{where}: '{name}' is too long — a first name, {MAX_CHARS} characters at most")
        return None
    if not name.isprintable() or "/" in name or "\\" in name:
        errors.append(f"{where}: {name!r} — a name can't have slashes or control characters")
        return None
    known = len(errors)
    at = _seconds(raw, "at", None, 0, 600, errors, where)
    secs = _seconds(raw, "for", DEFAULT_SECONDS, MIN_SECONDS, MAX_SECONDS, errors, where)
    look = _seconds(raw, "pick", raw.get("at"), 0, 600, errors, where)
    x, y = (_seconds(raw, k, None, 0, 1, errors, where) for k in ("x", "y"))
    if len(errors) > known:
        return None
    start, end, spot = round(at * fps), min(round((at + secs) * fps), clip.frames), round(look * fps)
    if start >= clip.frames or spot >= clip.frames:
        errors.append(f"{where}: {'at' if start >= clip.frames else 'pick'} is past the end of its clip ({clip.frames / fps:.2f}s)")
        return None

    tag: dict[str, Any] = {"props": None, "where": where, "name": name, "asked": (base + start, base + end), "note": ""}

    def give_up(why: str) -> dict:
        tag["note"] = f"not shown: {why}"
        warnings.append(f"{where} '{name}': {why} — no tag")
        return tag

    lo, hi = window(clip, start, end, spot, fps)
    try:
        # every tag of this clip at once: it's staged only one time
        wanted = [w for w in (_asked_window(clip, r, fps) for r in clip.spec["nameTags"]) if w]
        found = detections(project, clip, wanted, fps)[wanted.index((lo, hi))]
    except ReelsError as e:
        return give_up(str(e).splitlines()[0])
    rows = [found.get(i, {}) for i in range(lo, hi)]
    while rows and not rows[-1]:
        rows.pop()
    frames, moves = sightings(rows), shifts(rows)
    if spot - lo >= len(frames):
        return give_up("the clip has no picture at that moment")
    punch = punch_keys(clip, fps) if clip is sg else None
    s, ox, oy = punch_at(punch, spot)
    rider, why = pick(frames[spot - lo], (ox + (x - ox) / s) * W, (oy + (y - oy) / s) * H)
    if rider is None:
        return give_up(f"{why} (x {x:g}, y {y:g} at {look:g}s)")
    ahead, lost = follow(frames, moves, spot - lo, rider)
    back, missed = follow(frames, moves, spot - lo, rider, -1)
    track = {**back, **ahead}
    first, last = min(track) + (SAFETY if missed else 0), max(track) - (SAFETY if lost else 0)
    a, b = max(start - lo, first), min(end - lo, last + 1)
    if b <= a:
        return give_up(f"{lost if start >= spot else missed or lost} before the tag would start")
    points = steady(track, moves, a, b)

    # where it may show: on this clip's own picture, clear of the app's buttons, the text and other tags
    nxt = next((o for o in segs if o.index > sg.index and not getattr(o, "disabled", False)), None)
    covers = [(sg.start + c["start"], sg.start + c["start"] + c["seg"].frames) for c in sg.spec.get("_cutaways") or []] if clip is sg else []
    path, blocks = [], []
    for k, (px, py, _) in enumerate(points):
        f = base + lo + a + k
        s, ox, oy = punch_at(punch, lo + a + k)
        sx, sy = (ox + (px / W - ox) * s) * W, (oy + (py / H - oy) * s) * H
        tx, ty, why = _place(sx, sy, name)
        half = tag_width(name) / 2
        box = (tx - half, ty - TEXT_H, tx + half, ty)

        def hits(o: tuple) -> bool:
            return o[0] < box[2] and box[0] < o[2] and o[1] < box[3] and box[1] < o[3]

        if f >= limit or f < sg.start + sg.trans or (not sg.spec.get("timeline") and nxt is not None and nxt.trans and f >= nxt.start):
            why = why or "the clip is fading or over"
        elif headless(track, a + k):
            why = why or "their head is out of the frame"
        elif any(u <= f < v for u, v in covers):
            why = why or "a cutaway covers the rider"
        elif any(o[0] <= f < o[1] and hits(o[2:]) for o in busy):
            why = why or "it would sit on other text"
        elif any(f in t["boxes"] and hits(t["boxes"][f]) for t in placed):
            why = why or "it would sit on another tag"
        path.append((tx, ty))
        blocks.append((why, box))
    runs: list[tuple[int, int]] = []
    for k, (why, _) in enumerate(blocks):
        if why:
            continue
        if runs and runs[-1][1] == k:
            runs[-1] = (runs[-1][0], k + 1)
        else:
            runs.append((k, k + 1))
    best = max(runs, key=lambda r: r[1] - r[0], default=(0, 0))
    reasons = [w for w, _ in blocks if w]
    if best[1] - best[0] < min(round(MIN_SECONDS * fps), end - start):
        return give_up(reasons[0] if reasons else lost or missed or "they're followed too briefly")
    u, v = best
    shown_a, shown_b = base + lo + a + u, base + lo + a + v
    seen = sum(1 for i in range(a + u, a + v) if i in track) / (v - u)
    tall = statistics.median(p[2] for p in points[u:v]) / H
    tag["boxes"] = {base + lo + a + k: blocks[k][1] for k in range(u, v)}
    tag["props"] = {
        "name": name, "startFrame": shown_a, "endFrame": shown_b,
        "path": [[round(tx, 1), round(ty, 1)] for tx, ty in path[u:v]],
    }  # fmt: skip
    late, early = shown_a - (base + start), base + end - shown_b
    ended = ""
    if early > 0:
        ended = blocks[v][0] if v < len(blocks) else lost
    began = (blocks[u - 1][0] if u > 0 else missed) if late > 0 else ""
    tag.update(seen=seen, tall=tall, late=late, early=early)
    tag["note"] = (f"on the rider {(shown_b - shown_a) / fps:.2f}s of {(end - start) / fps:.2f}s, seen in {seen:.0%} of frames, rider {tall:.0%} of the frame tall"
                   + (f"; starts {late / fps:.2f}s late ({began})" if late > 0 else "") + (f"; fades {early / fps:.2f}s early ({ended})" if early > 0 else ""))  # fmt: skip
    if late > 0.15 * fps or early > 0.25 * fps:
        warnings.append(f"{where} '{name}': {tag['note']} — check the frames (./reels nametags preview)")
    elif seen < 0.8:
        warnings.append(f"{where} '{name}': a shaky track, only seen in {seen:.0%} of frames — check the frames (./reels nametags preview)")
    return tag


def check_lines(built: dict) -> list[str]:
    fps = built["fps"]
    return [f"  name tag {t['asked'][0] / fps:5.2f}-{t['asked'][1] / fps:.2f}s  \"{t['name']}\"  {t['note']}" for t in built.get("nameTags") or []]


def preview(project: Project, plan_path: str | Path, at: float | None = None) -> list[Path]:
    """For each tag (or the ones up at `at` seconds), the reel from its first frame to its last, as a short silent clip
    and a sheet of stills in out/<slug>/tags/: to see the name stays on the right rider all the way. Only the tagged
    clips are staged (and kept for the render), so it takes seconds."""
    import subprocess

    from PIL import Image

    from .media import extract_frame
    from .render import build, load_plan, stage
    from .sheets import build_sheet
    from .util import warn

    plan = load_plan(project, plan_path)
    built = build(project, plan)
    fps = built["fps"]
    tags = [t for t in built.get("nameTags") or [] if at is None or t["asked"][0] <= at * fps < t["asked"][1]]
    if not tags:
        raise ReelsError(f"{plan['slug']} has no name tags" + (f" at {at:g}s" if at is not None else " — add \"nameTags\" to a segment or cutaway")
                         + " (reference/plan-schema.md)")  # fmt: skip
    for line in check_lines({**built, "nameTags": tags}):
        log(line)
    for w in built["warnings"]:
        if "name tag" in w:
            warn(w)
    tags = [t for t in tags if t["props"]]
    if not tags:
        return []
    binary = project.remotion_dir / "node_modules" / ".bin" / "remotion"
    if not binary.exists():
        raise ReelsError("Remotion isn't installed yet — run ./setup.sh (or: cd remotion && npm install)")
    spans = [(t["props"]["startFrame"], t["props"]["endFrame"]) for t in tags]
    staging = project.staging_dir / f"{plan['slug']}-tags"
    out_dir = project.out_dir / plan["slug"] / "tags"
    out_dir.mkdir(parents=True, exist_ok=True)
    made = []
    try:
        shown = [sg for sg in built["segs"] if any(sg.start < b and a < sg.end for a, b in spans)]
        stage(project, {**built, "segs": shown, "loop": None}, staging, use_cache=True)
        write_json(staging / "props.json", built["props"])
        for t, (a, b) in zip(tags, spans):
            clip = out_dir / f"{a / fps:06.2f}s-{slugify(t['name'])}.mp4"
            cmd = [str(binary), "render", "src/index.ts", "CyclingReel", str(clip), f"--props={staging / 'props.json'}", f"--public-dir={staging}",
                   f"--frames={a}-{b - 1}", "--codec=h264", "--crf=18", "--pixel-format=yuv420p", "--color-space=bt709", "--muted", "--log=error"]  # fmt: skip
            browser = os.environ.get("REELS_BROWSER") or project.cfg("render", "browserExecutable")
            if browser:
                cmd.append(f"--browser-executable={browser}")
            proc = subprocess.run(cmd, cwd=project.remotion_dir, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            if proc.returncode != 0 or not clip.exists():
                raise ReelsError(f"preview failed:\n{(proc.stdout + proc.stderr)[-2000:]}")
            tiles = []
            for k in range(8):
                f = round(k * (b - 1 - a) / 7)
                still = staging / f"still{k}.jpg"
                extract_frame(clip, max(0.0, f - 0.5) / fps, still, width=720)
                with Image.open(still) as im:
                    tiles.append((f"{(a + f) / fps:.2f}s", im.convert("RGB")))
            sheet = build_sheet(tiles, clip.with_suffix(".jpg"), f"{t['name']}  ·  {a / fps:.2f}-{b / fps:.2f}s", cols=4)
            made += [sheet, clip]
            log(f"  ✓ {project.rel(sheet)} (and the clip next to it)")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return made
