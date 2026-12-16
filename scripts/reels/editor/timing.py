"""Frame-domain helpers and raw-plan timing edits for the native editor.

The renderer owns final timing.  These helpers are deliberately limited to
editing intent; compiled positions are supplied by ``render.build`` and passed
in when a gesture is anchored to a global frame.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any


def seconds_to_frames(seconds: float, fps: int) -> int:
    """Use the same Python ``round`` rule as the renderer."""
    return round(float(seconds) * fps)


def frames_to_seconds(frames: int, fps: int) -> float:
    return frames / fps


def source_duration(segment: dict[str, Any]) -> float:
    if "duration" in segment and "in" not in segment and "out" not in segment:
        return float(segment.get("duration", 2.5))
    speed = float(segment.get("speed", 1.0) or 1.0)
    return max(0.0, (float(segment.get("out", 0)) - float(segment.get("in", 0))) / speed)


def timeline_positions(segments: list[dict[str, Any]], fps: int, fade_frames: int) -> list[dict[str, int]]:
    """Approximate raw-plan positions using renderer fade semantics.

    For authoritative positions use ``render.build``. This helper is useful
    while forming an edit candidate before compilation.
    """
    positions: list[dict[str, int]] = []
    start = 0
    prior_frames = 0
    for index, segment in enumerate(segments):
        frames = max(1, seconds_to_frames(source_duration(segment), fps))
        trans = 0
        if index and segment.get("transition", "cut") == "fade":
            trans = max(0, min(fade_frames, prior_frames - 1, frames - 1))
        if index:
            start = positions[-1]["startFrame"] + prior_frames - trans
        positions.append({"startFrame": start, "endFrame": start + frames, "frames": frames, "transitionInFrames": trans})
        prior_frames = frames
    return positions


def _clip_events(value: Any, start: float, end: float, *, rebase: bool = False) -> Any:
    """Clip/rebase common segment-local ``at``/``for`` event collections."""
    if not isinstance(value, list):
        return deepcopy(value)
    kept = []
    for event in value:
        if isinstance(event, dict) and event.get("at") is None and event.get("endAt") is not None:
            at = float(event["endAt"])
            if start < at <= end:
                copy = deepcopy(event)
                copy["endAt"] = round(at - (start if rebase else 0), 6)
                kept.append(copy)
            continue
        if not isinstance(event, dict) or event.get("at") is None:
            kept.append(deepcopy(event))
            continue
        at = float(event["at"])
        duration = float(event["for"]) if event.get("for") is not None else max(0.0, end - at)
        event_end = at + duration
        left, right = max(at, start), min(event_end, end)
        if right <= left:
            continue
        copy = deepcopy(event)
        copy["at"] = round(left - start if rebase else left, 6)
        if "for" in copy:
            copy["for"] = round(right - left, 6)
        kept.append(copy)
    return kept


def _clip_name_tags(value: Any, start: float, end: float, *, rebase: bool = False) -> Any:
    """Clip name tags, keeping the moment their x/y was picked at: the same spot at another moment can be another rider.
    A tag whose pick is cut away is dropped, because nothing says who it belongs to any more."""
    if not isinstance(value, list):
        return deepcopy(value)
    tags = []
    for tag in value:
        if isinstance(tag, dict) and tag.get("at") is not None:
            tag = pin_name_tag(tag)
            if not start <= tag["pick"] < end:
                continue
            if tag.get("for") is None:
                tag["for"] = 1.6  # nametags.DEFAULT_SECONDS
        tags.append(tag)
    tags = _clip_events(tags, start, end, rebase=rebase)
    for tag in tags:
        if rebase and isinstance(tag, dict) and tag.get("pick") is not None:
            tag["pick"] = round(tag["pick"] - start, 6)
        if isinstance(tag, dict) and tag.get("pick") == tag.get("at"):
            tag.pop("pick", None)
    return tags


def pin_name_tag(tag: dict[str, Any]) -> dict[str, Any]:
    """A copy that says when its x/y was picked, so its start can move without pointing at somebody else."""
    return {**deepcopy(tag), "pick": float(tag["pick"] if tag.get("pick") is not None else tag["at"])}


def _slice_cutaways(value: Any, start: float, end: float, *, rebase: bool,
                    minimum: float = 0.4, frame_exact=False, resolved: list | None = None, fps: int = 30) -> Any:
    if not isinstance(value, list):
        return deepcopy(value)
    out = []
    cameras = {cut.get("rawIndex"): cut for cut in resolved or []}
    for index, cutaway in enumerate(value):
        if not isinstance(cutaway, dict) or cutaway.get("at") is None:
            out.append(deepcopy(cutaway))
            continue
        compiled = cameras.get(index, {})
        # Compiler bounds describe what is visible after beat/music retiming.
        # Raw bounds still describe the authored item and may be longer.
        source = {**cutaway, **(compiled.get("spec") or {})}
        speed = float(source.get("speed", 1.0) or 1.0)
        at = compiled["start"] / fps if compiled else float(cutaway["at"])
        if source.get("duration") is not None and "in" not in source:
            duration = float(source["duration"])
        elif source.get("out") is not None and source.get("in") is not None:
            duration = (float(source["out"]) - float(source["in"])) / speed
        else:
            duration = float(source.get("duration", 2.5))
        end_at = at + duration
        left, right = max(at, start), min(end_at, end)
        if right - left < minimum - 1e-10:
            continue
        item = deepcopy(cutaway)
        rounded = (lambda value: value) if frame_exact else (lambda value: round(value, 6))
        source_in = float(source.get("in", 0))
        item["at"] = rounded(left - start if rebase else left)
        if "out" in source:
            item["in"] = rounded(source_in + (left - at) * speed)
            item["out"] = rounded(source_in + (right - at) * speed)
        else:
            item["duration"] = rounded(right - left)
            window = cutaway.get("motionWindow") or {"offsetSeconds": 0, "durationSeconds": duration}
            item["motionWindow"] = {**window, "offsetSeconds": window["offsetSeconds"] + left-at}
        camera = (compiled.get("spec") or {}).get("sphere")
        if camera or isinstance(item.get("path"), list) or isinstance(item.get("cameraWindow"), dict):
            _slice_camera(source, item, left-at, duration=duration, camera=camera)
        if isinstance(item.get("sphere"), dict) and isinstance(item["sphere"].get("path"), list):
            item["sphere"]["path"] = _slice_keys(item["sphere"]["path"], left-at, right-at, rebase=True)
        if "nameTags" in item:
            item["nameTags"] = _clip_name_tags(item["nameTags"], left-at, right-at, rebase=True)
        out.append(item)
    return out


def _slice_keys(keys: list, start: float, end: float, *, rebase: bool,
                view: dict | None = None, projection: str = "flat") -> list:
    """Keep boundary-interpolated keys so a split retains its camera/blur pose.

    360 camera keys (numeric yaw) get their boundary pose from ``sphere.path_value``,
    the same shortest-arc path the renderer and the live viewer follow."""
    ordered = sorted((deepcopy(k) for k in keys if isinstance(k, dict) and "at" in k),
                     key=lambda k: float(k["at"]))
    if not ordered:
        return []
    def at_time(at):
        before = [k for k in ordered if float(k["at"]) <= at]
        after = [k for k in ordered if float(k["at"]) >= at]
        left = before[-1] if before else ordered[0]
        right = after[0] if after else ordered[-1]
        result = deepcopy(left)
        if at != float(left["at"]):
            result.pop("cut", None)
        distance = float(right["at"]) - float(left["at"])
        if right.get("cut") is True and at < float(right["at"]):
            distance = 0  # before a hard-cut keyframe the camera holds the previous pose
        if _is_camera_key(left) and _is_camera_key(right):
            result.update(_camera_pose(left, right, at, view=view, projection=projection))
        elif distance:
            fraction = (at - float(left["at"])) / distance
            for key, value in left.items():
                other = right.get(key)
                if key != "at" and isinstance(value, (int, float)) and isinstance(other, (int, float)):
                    result[key] = value + (other - value) * fraction
        result["at"] = at
        return result
    selected = [at_time(start)] + [k for k in ordered if start < float(k["at"]) < end] + [at_time(end)]
    selected[0].pop("cut", None)  # no incoming move at the piece's start
    from ..sphere import key_time_ms
    camera = _is_camera_key(selected[0])
    for key in selected:
        offset = -start if rebase else 0
        key["at"] = (key_time_ms(float(key["at"]), offset=offset) / 1000 if camera
                     else round(float(key["at"]) + offset, 6))
    return selected


def _is_camera_key(key: dict) -> bool:
    return isinstance(key.get("yaw"), (int, float)) and not isinstance(key.get("yaw"), bool)


def _camera_pose(left: dict, right: dict, at: float, *, view: dict | None = None,
                 projection: str = "flat") -> dict:
    """Sample complete views; missing components inherit the base, not the other key."""
    from ..sphere import parse_view, path_value

    def full(key):
        return {**key, **parse_view(key, {}, [], "split boundary", view)}

    pose = path_value([full(left), full(right)], at, projection)
    return {name: pose[name] for name in ("yaw", "pitch", "fov", "roll")}


def window_piece_keys(window_path: list, offset: float, seconds: float, *, projection: str = "flat") -> list:
    """A split piece's camera keys in its own 0…seconds, from its `cameraWindow` path.

    `window_path` holds resolved keys in window time; the piece starts `offset` into
    it. Keys outside the piece become boundary poses at 0 and `seconds` (on the same
    path the renderer follows), and keys too close to a boundary make way for it, so
    the result is a path `plan_camera` accepts for this piece."""
    from ..sphere import MIN_KEY_GAP_MS, key_time_ms

    end_ms = key_time_ms(seconds, upper_bound=seconds)
    if end_ms < MIN_KEY_GAP_MS or not window_path:
        return []
    keys = _slice_keys(window_path, offset, offset + seconds, rebase=True, projection=projection)
    first, *inner, last = keys
    last["at"] = end_ms / 1000
    kept = [first]
    previous_ms = 0
    for key in inner:
        at_ms = key_time_ms(key["at"])
        if at_ms - previous_ms >= MIN_KEY_GAP_MS and end_ms - at_ms >= MIN_KEY_GAP_MS:
            kept.append(key)
            previous_ms = at_ms
    return [*kept, last]


def window_with_piece_keys(window: dict, segment: dict[str, Any], keys: list, *,
                           tags: dict | None = None, moment_view: Any = None) -> dict | None:
    """Merge local integer-ms edits without changing exterior source-time poses."""
    import math
    from ..sphere import MIN_KEY_GAP_MS, key_time_ms, plan_camera

    duration = window.get("durationSeconds")
    if ("path" not in window or window["path"] is not None and not isinstance(window["path"], list)
            or not isinstance(duration, (int, float))):
        return None
    seconds = source_duration(segment)
    errors: list[str] = []
    outside = plan_camera({**segment, "cameraWindow": window, "path": window["path"]}, tags or {}, moment_view,
                          duration, errors, [], "camera window")["path"]
    local_spec = {k: v for k, v in segment.items() if k != "cameraWindow"}
    inside = plan_camera({**local_spec, "path": keys}, tags or {}, moment_view,
                         seconds, errors, [], "edited camera")["path"]
    if errors:
        raise ValueError("; ".join(errors))
    if not inside:
        return None
    if not outside:
        return {**deepcopy(window), "offsetSeconds": 0,
                "durationSeconds": max(duration, seconds), "path": inside}
    offset = float(window.get("offsetSeconds", 0))
    # Physical local time is key.at - window.offsetSeconds. Translate exterior
    # keys, offset AND duration together; only editable local keys use ms ticks.
    # A nonnegative integer-second origin keeps local hard cuts frame-exact and
    # permits negative-offset windows without producing negative stored keys.
    origin = max(0, math.ceil(offset))
    shift = origin - offset
    outside = [{**k, "at": k["at"] + shift} for k in outside]
    end_ms = key_time_ms(seconds, upper_bound=seconds)
    lo, hi = 0, end_ms
    first_ms, last_ms = key_time_ms(inside[0]["at"]), key_time_ms(inside[-1]["at"])
    # Hold the edited endpoints before reconnecting exterior keys. If an edge is
    # less than one key gap away, put its hold anchor just outside the piece.
    if first_ms > 0:
        lo = min(0, first_ms - MIN_KEY_GAP_MS)
        if origin + lo / 1000 >= 0:
            inside.insert(0, {**inside[0], "at": lo / 1000})
    inside[0].pop("cut", None)
    if last_ms < end_ms:
        hi = max(end_ms, last_ms + MIN_KEY_GAP_MS)
        inside.append({**inside[-1], "at": hi / 1000, "cut": False})
    lo, hi = origin + lo / 1000, origin + hi / 1000
    gap = MIN_KEY_GAP_MS / 1000
    before = [k for k in outside if k["at"] < origin and k["at"] <= lo - gap + 1e-10]
    after = [k for k in outside if k["at"] > origin + end_ms / 1000
             and k["at"] >= hi + gap - 1e-10]
    for key in inside:
        key["at"] = origin + key_time_ms(key["at"]) / 1000
    return {**deepcopy(window), "offsetSeconds": origin,
            "durationSeconds": max(float(duration) + shift, hi),
            "path": before + inside + after}


def _slice_camera(segment: dict, result: dict, start: float, *,
                  duration: float, camera: dict | None = None) -> None:
    """Keep playback clocks intact; bound handles by the finalized piece source."""
    from ..sphere import plan_camera

    window = segment.get("cameraWindow")
    if camera is None:
        spec = {**segment, "path": window["path"]} if window else segment
        camera = plan_camera(spec, {}, None, window["durationSeconds"] if window else duration,
                             [], [], "slice")
        if window and camera["path"]:
            for key in camera["path"]:
                key["at"] -= window["offsetSeconds"]
    result["view"] = deepcopy(camera["view"])
    window = window or {"offsetSeconds": 0, "durationSeconds": camera["durationSeconds"],
                        "path": camera["path"]}
    result["cameraWindow"] = {**deepcopy(window), "offsetSeconds": window["offsetSeconds"] + start}
    result["path"] = window_piece_keys(camera["path"], start, source_duration(result),
                                       projection=camera["projection"]) or None


def slice_local_events(segment: dict[str, Any], start: float, end: float, *,
                       piece_bounds: dict[str, float], rebase: bool = False,
                       minimum_cutaway_frames: int | None = None, fps: int = 30,
                       resolved: dict | None = None) -> dict[str, Any]:
    """Return segment metadata valid in [start, end), in segment-local seconds.

    ``bleep`` word selectors are intentionally retained; the renderer resolves
    them again against corrected transcript words. Explicit timed bleeps and
    ordinary segment-local events are clipped and, for a right-hand split,
    rebased to zero.
    ``piece_bounds`` contains the finalized source in/out (or photo duration),
    not frame-rounded timeline seconds. Camera handles use those compiler bounds.
    """
    result = deepcopy(segment)
    result.update(piece_bounds)
    camera = ((resolved or {}).get("spec") or {}).get("sphere")
    if camera:
        # Freeze the compiler's tag -> moment -> segment precedence before a
        # trim removes the moment selector; never resolve a second set of defaults.
        result["view"] = deepcopy(camera["view"])
    for key in ("text", "stats", "nat", "sfx", "cutaways", "punch", "blur", "path", "exhibits", "progress", "nameTags"):
        if key not in result or key == "punch" and isinstance(result[key], dict):
            continue
        if key == "cutaways":
            result[key] = _slice_cutaways(result[key], start, end, rebase=rebase,
                minimum=minimum_cutaway_frames / fps if minimum_cutaway_frames is not None else 0.4,
                frame_exact=minimum_cutaway_frames is not None, resolved=(resolved or {}).get("cutaways"), fps=fps)
        elif key == "nameTags":
            result[key] = _clip_name_tags(result[key], start, end, rebase=rebase)
        elif key == "path":
            continue  # camera playback windows and editing handles are sliced together below
        elif isinstance(result[key], dict) and "at" in result[key]:
            clipped = _clip_events([result[key]], start, end, rebase=rebase)
            result[key] = clipped[0] if clipped else False
        else:
            result[key] = _clip_events(result[key], start, end, rebase=rebase)
    if camera or isinstance(segment.get("path"), list) or isinstance(segment.get("cameraWindow"), dict):
        _slice_camera(segment, result, start,
                      duration=source_duration((resolved or {}).get("spec") or segment), camera=camera)
    if isinstance(result.get("blur"), list):
        patches = []
        for patch in result["blur"]:
            if not isinstance(patch, dict) or not isinstance(patch.get("keys"), list):
                patches.append(patch)
                continue
            keys = patch["keys"]
            if not keys:
                continue
            patch["keys"] = _slice_keys(keys, start, end, rebase=rebase)
            patches.append(patch)
        result["blur"] = patches
    bleep = result.get("bleep")
    if isinstance(bleep, list):
        result["bleep"] = _clip_events(bleep, start, end, rebase=rebase)
    elif isinstance(bleep, dict) and isinstance(bleep.get("at"), (int, float)):
        result["bleep"] = _clip_events([bleep], start, end, rebase=rebase)
    elif isinstance(bleep, dict) and isinstance(bleep.get("windows"), list):
        bleep["windows"] = _clip_events(bleep["windows"], start, end, rebase=rebase)
    sphere = result.get("sphere")
    if isinstance(sphere, dict) and isinstance(sphere.get("path"), list):
        sphere["path"] = _slice_keys(sphere["path"], start, end, rebase=rebase,
                                     view=sphere.get("view"), projection=sphere.get("projection", "flat"))
    return result


def ripple_global_events(plan: dict[str, Any], boundary_frame: int, delta_frames: int, fps: int) -> None:
    """Ripple top-level timed events after a changed segment boundary.

    Events straddling the boundary are shortened; an event wholly after it is
    shifted. The segment-local event collections are never touched here.
    """
    boundary = boundary_frame / fps
    delta = delta_frames / fps
    for key in ("text", "musicDrops", "sfx", "exhibits"):
        items = plan.get(key)
        if not isinstance(items, list):
            continue
        kept = []
        for item in items:
            if not isinstance(item, dict) or item.get("at") is None:
                kept.append(item)
                continue
            at = float(item["at"])
            duration = float(item.get("for", 0) or 0)
            end = float(item.get("endAt", at + duration) or at + duration)
            if at >= boundary:
                item["at"] = round(max(0.0, at + delta), 6)
                if "endAt" in item:
                    item["endAt"] = round(max(0.0, end + delta), 6)
            elif duration and end > boundary:
                new_end = max(at, end + delta)
                if "for" in item:
                    item["for"] = round(new_end - at, 6)
                if "endAt" in item:
                    item["endAt"] = round(new_end, 6)
                if new_end <= at:
                    continue
            kept.append(item)
        plan[key] = kept


def trim_segment(
    plan: dict[str, Any],
    index: int,
    source_in: float,
    source_out: float,
    *,
    fps: int,
    start_frame: int,
    old_frames: int,
    ripple: bool = True,
    resolved: dict | None = None,
) -> int:
    """Trim video source bounds and ripple global events after its old end."""
    segments = plan["segments"]
    segment = segments[index]
    trim_local_source(segment, source_in, source_out, resolved=resolved)
    new_frames = max(1, seconds_to_frames(source_duration(segment), fps))
    new_end = start_frame + new_frames
    old_end = start_frame + old_frames
    if ripple:
        ripple_global_events(plan, old_end, new_end - old_end, fps)
    return new_frames


def trim_local_source(segment: dict[str, Any], source_in: float, source_out: float, *, precision: int = 3,
                      resolved: dict | None = None) -> None:
    """Trim a video in place, rebasing only its own events (never its parent)."""
    import math
    if "duration" in segment and "in" not in segment:
        raise ValueError("photos use duration, not source In/Out")
    speed = float(segment.get("speed", 1) or 1)
    if not all(math.isfinite(v) for v in (source_in, source_out, speed)) or speed <= 0:
        raise ValueError("source bounds and speed must be finite, with positive speed")
    if source_in < 0 or source_out <= source_in:
        raise ValueError("sourceOut must be greater than nonnegative sourceIn")
    offset = (source_in - float(segment.get("in", 0))) / speed
    bounds = {"in": round(source_in, precision), "out": round(source_out, precision)}
    sliced = slice_local_events(segment, offset, offset + (source_out - source_in) / speed,
                                piece_bounds=bounds, rebase=True, resolved=resolved)
    segment.clear()
    segment.update(sliced)
    segment.pop("moment", None)


def split_segment(
    segment: dict[str, Any],
    local_frame: int,
    *,
    fps: int,
    total_frames: int,
    resolved: dict | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a source segment at a segment-local reel frame."""
    local, local_end = local_frame / fps, total_frames / fps
    spec = (resolved or {}).get("spec") or segment
    if "duration" in spec and "in" not in segment:
        left_bounds = {"duration": local}
        right_bounds = {"duration": (total_frames - local_frame) / fps}
    else:
        speed = float(segment.get("speed", 1.0) or 1.0)
        source_mid = float(segment["in"]) + local * speed
        source_mid = round(min(float(segment["out"]), max(float(segment["in"]), source_mid)), 3)
        left_bounds = {"in": segment["in"], "out": source_mid}
        right_bounds = {"in": source_mid, "out": segment["out"]}
    left = slice_local_events(segment, 0.0, local, piece_bounds=left_bounds, rebase=False, resolved=resolved)
    right = slice_local_events(segment, local, local_end, piece_bounds=right_bounds, rebase=True, resolved=resolved)
    if "duration" in left_bounds:
        window = segment.get("motionWindow") or {"offsetSeconds": 0, "durationSeconds": source_duration(spec)}
        left["motionWindow"] = deepcopy(window)
        right["motionWindow"] = {**deepcopy(window), "offsetSeconds": window["offsetSeconds"] + local}
    # The source segment's outgoing transition belongs on the right half;
    # the new internal cut is hard.
    left["transition"] = segment.get("transition", "cut")
    right["transition"] = "cut"
    # Keep word/beat selectors: build regenerates their derived events for each
    # half. Dropping selectors would silently remove the requested effect.
    return left, right
