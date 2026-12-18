#
# Render Scaled Plates - part of ResolveConformTools
# Copyright (C) 2026 Maris Polis - marispolis.com
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
"""
Render Scaled Plates.py
───────────────────────
Version: 1.3

Queues every active plate of the current timeline for rendering at a reduced
resolution, in Individual Clips mode (or builds the render timelines without
queuing).

Scale rules:
  * Height   - scale to a fixed height, width follows display aspect
  * Width    - scale to a fixed width, height follows display aspect
  * Factor   - scale by a factor (0.5 or 50% = half resolution)
  * Longest  - scale so the longest edge equals target pixels
  * Fit      - scale proportionally to fit within WxH (e.g. 1920x1080)

Run from:  Workspace ▸ Scripts
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import platform
import re
import sys
from datetime import datetime, timezone

TOOL_NAME = "Render Scaled Plates"
TOOL_VERSION = "1.3"

MANIFEST_KEY = "RCT_RenderScaledPlates"
MANIFEST_MARKER_NAME = "Render Scaled Plates"
MANIFEST_MARKER_PREFIX = "RCT_RSP:"
MANIFEST_MARKER_COLOR = "Cream"
RENDER_BIN_NAME = "Render Timelines"

MODES = ("height", "width", "factor", "longest", "fit")
DEFAULT_VALUES = {
    "height": "2160",
    "width": "4096",
    "factor": "0.5",
    "longest": "2048",
    "fit": "1920x1080",
}
SLIDER_STEPS = 100
SCOPES = ("selection", "all", "inout")
SCOPE_LABELS = {
    "selection": "Selected clips (all enabled clips if none)",
    "all": "All enabled clips",
    "inout": "Enabled clips between In and Out",
}
MODE_LABELS = {
    "height": "Scale to height",
    "width": "Scale to width",
    "factor": "Scale by factor",
    "longest": "Longest edge",
    "fit": "Fit within (WxH)",
}
EXISTING_POLICIES = ("reuse", "replace", "new")
EXISTING_LABELS = {
    "reuse": "Re-use if unchanged (queue without rebuilding)",
    "replace": "Replace it (delete and rebuild)",
    "new": "Build a new one alongside (_v2, _v3 ...)",
}
PAR_MODES = ("square", "preserve")
PAR_MODE_LABELS = {
    "square": "Desqueeze to square pixels",
    "preserve": "Preserve native PAR",
}
INPUT_SCALING_MODES = ("scaleToFit", "scaleToCrop")
INPUT_SCALING_LABELS = {
    "scaleToFit": "Fit entire frame (scaleToFit)",
    "scaleToCrop": "Fill frame & crop sub-pixel edges (scaleToCrop)",
}
CURRENT_SETTINGS = "<current render settings>"
FILE_NAMINGS = ("preset", "source", "clip")
FILE_NAMING_LABELS = {
    "preset": "From the render preset",
    "source": "Source name (the media file's name)",
    "clip": "Clip name (carries timeline shot names through)",
}
FILE_NAMING_TOKENS = {"source": "%{Source Name}", "clip": "%{Clip Name}"}
RESOLVE_COLORS = (
    "", "Orange", "Apricot", "Yellow", "Lime", "Olive", "Green", "Teal",
    "Navy", "Blue", "Purple", "Violet", "Pink", "Tan", "Beige", "Brown", "Chocolate",
)
RESOLVE_FLAG_COLORS = (
    "", "Blue", "Cyan", "Green", "Yellow", "Red", "Pink", "Purple", "Fuchsia",
    "Rose", "Lavender", "Sky", "Mint", "Lemon", "Sand", "Cocoa", "Cream",
)

SLIP_RETRY_LIMIT = 2


def _default_prefs_file() -> str:
    sys_name = platform.system()
    if sys_name == "Windows":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys_name == "Darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "ResolveConformTools", "render_scaled_plates.json")


PREFS_FILE = _default_prefs_file()


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def _get_resolve():
    res = globals().get("resolve")
    if res is not None:
        return res
    try:
        import DaVinciResolveScript as dvr  # type: ignore
        res = dvr.scriptapp("Resolve")
        if res is not None:
            return res
    except Exception:
        pass
    bmd_obj = globals().get("bmd")
    if bmd_obj is not None:
        try:
            return bmd_obj.scriptapp("Resolve")
        except Exception:
            pass
    return None


def parse_resolution(text):
    """'3840x2160' -> (3840, 2160), or None."""
    if not text:
        return None
    m = re.match(r"^\s*(\d+)\s*[xX×]\s*(\d+)\s*$", str(text))
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        return None
    return w, h


def parse_par(par_value) -> float:
    """Parse Resolve PAR property ('Square', '1.0', '2.0', 'Anamorphic 2x') -> float."""
    if not par_value:
        return 1.0
    s = str(par_value).strip().lower()
    if not s or s == "square":
        return 1.0
    if "cinemascope" in s or "anamorphic" in s:
        m = re.search(r"(\d+(?:\.\d+)?)", s)
        return float(m.group(1)) if m else 2.0
    try:
        val = float(s)
        return val if (math.isfinite(val) and val > 0) else 1.0
    except ValueError:
        return 1.0


def round_even(value):
    """Nearest even integer (halves round up), at least 2."""
    val = float(value)
    if not math.isfinite(val):
        raise ValueError("dimension must be finite")
    n = int(val / 2.0 + 0.5) * 2
    return max(2, n)


def compute_target(src_w, src_h, mode, value, allow_upscale=False,
                   par=1.0, par_mode="square"):
    """Target (w, h, note) for a plate of src_w x src_h under the rule."""
    if src_w <= 0 or src_h <= 0:
        raise ValueError("source dimensions must be positive")
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")

    par_val = float(par) if (par and math.isfinite(float(par)) and float(par) > 0) else 1.0
    disp_w = src_w * par_val if par_mode == "square" else float(src_w)

    if mode == "fit":
        if isinstance(value, (tuple, list)) and len(value) == 2:
            box_w, box_h = float(value[0]), float(value[1])
        else:
            parsed = parse_resolution(str(value))
            if not parsed:
                raise ValueError("fit target must look like 1920x1080")
            box_w, box_h = float(parsed[0]), float(parsed[1])
        if box_w <= 0 or box_h <= 0 or not (math.isfinite(box_w) and math.isfinite(box_h)):
            raise ValueError("fit dimensions must be greater than zero")
        scale = min(box_w / disp_w, box_h / src_h)
        if scale > 1.0 and not allow_upscale:
            if par_mode == "square" and abs(par_val - 1.0) > 1e-3:
                return round_even(disp_w), round_even(src_h), "native"
            return src_w, src_h, "native"
        w = min(round_even(box_w), round_even(disp_w * scale))
        h = min(round_even(box_h), round_even(src_h * scale))
        if (w, h) == (src_w, src_h):
            return w, h, "same"
        return w, h, ""

    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("the scale value must be greater than zero")

    if mode == "height":
        scale = value / src_h
    elif mode == "width":
        scale = value / disp_w
    elif mode == "longest":
        scale = value / max(disp_w, float(src_h))
    else:
        scale = value

    if scale > 1.0 and not allow_upscale:
        if par_mode == "square" and abs(par_val - 1.0) > 1e-3:
            return round_even(disp_w), round_even(src_h), "native"
        return src_w, src_h, "native"

    if mode == "height":
        h = round_even(value)
        w = round_even(disp_w * (h / src_h))
    elif mode == "width":
        w = round_even(value)
        h = round_even(src_h * (w / disp_w))
    elif mode == "longest":
        if disp_w >= src_h:
            w = round_even(value)
            h = round_even(src_h * (w / disp_w))
        else:
            h = round_even(value)
            w = round_even(disp_w * (h / src_h))
    else:
        if abs(scale - 1.0) < 1e-9 and not allow_upscale and abs(par_val - 1.0) <= 1e-3:
            if src_w % 2 != 0 or src_h % 2 != 0:
                return src_w, src_h, "same"
        w, h = round_even(disp_w * scale), round_even(src_h * scale)

    if (w, h) == (src_w, src_h):
        return w, h, "same"
    return w, h, ""


def merge_plate_ranges(plates):
    """Merge uses of the same source whose ranges overlap or touch."""
    by_key = {}
    for plate in plates:
        by_key.setdefault(plate["key"], []).append(plate)
    merged = []
    for group in by_key.values():
        group = sorted(group, key=lambda p: (p["start"], p["end"]))
        current = None
        for plate in group:
            if current is not None and plate["start"] <= current["end"] + 1:
                current["end"] = max(current["end"], plate["end"])
                if plate["order"] < current["order"]:
                    current["order"] = plate["order"]
                    if plate.get("timeline_name"):
                        current["timeline_name"] = plate["timeline_name"]
                current["uses"] += plate.get("uses", 1)
                continue
            if current is not None:
                merged.append(current)
            current = dict(plate)
            current["uses"] = plate.get("uses", 1)
        if current is not None:
            merged.append(current)
    merged.sort(key=lambda p: p["order"])
    return merged


def group_by_resolution(plates):
    """{(w, h): [plates in order]} keyed by each plate's 'target'."""
    groups = {}
    for plate in sorted(plates, key=lambda p: p["order"]):
        groups.setdefault(tuple(plate["target"]), []).append(plate)
    return groups


def resolution_label(w, h):
    return f"{int(w)}x{int(h)}"


def render_timeline_name(base, w, h):
    base = (base or "").strip() or "Plates"
    return f"{base}_{resolution_label(w, h)}"


def unique_name(name, taken):
    if name not in taken:
        return name
    n = 2
    while f"{name}_v{n}" in taken:
        n += 1
    return f"{name}_v{n}"


def target_dir_for(base_dir, w, h, per_resolution_subfolders):
    base_dir = (base_dir or "").strip()
    if not base_dir:
        return ""
    if per_resolution_subfolders:
        return os.path.join(base_dir, resolution_label(w, h))
    return base_dir


def utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_manifest(*, base_name, width, height, mode, value, allow_upscale,
                   source_name, source_uid, clip_count, now_iso,
                   copy_grades=False, merge=True, export_audio=False,
                   handles=0, par_mode="square", par_value="square"):
    return {
        "tool": TOOL_NAME,
        "tool_version": TOOL_VERSION,
        "schema": 1,
        "base_name": base_name,
        "resolution": [int(width), int(height)],
        "rule": {"mode": mode, "value": value, "allow_upscale": bool(allow_upscale)},
        "source_timeline": {"name": source_name, "uid": source_uid},
        "clip_count": int(clip_count),
        "copy_grades": bool(copy_grades),
        "merge": bool(merge),
        "export_audio": bool(export_audio),
        "handles": int(handles),
        "par_mode": par_mode,
        "par_value": str(par_value or "square"),
        "created_utc": now_iso,
        "last_queued_utc": None,
        "last_preset": None,
        "last_target_dir": None,
    }


def encode_manifest(manifest):
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"))


def decode_manifest(text):
    """Manifest dict, or None for anything that is not one of ours."""
    if not text or not isinstance(text, str):
        return None
    if text.startswith(MANIFEST_MARKER_PREFIX):
        text = text[len(MANIFEST_MARKER_PREFIX):]
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("tool") != TOOL_NAME:
        return None
    if "schema" in data and (isinstance(data["schema"], bool) or data["schema"] != 1):
        return None
    res = data.get("resolution")
    if (not isinstance(res, list) or len(res) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in res)):
        return None
    return data


def normalise_source_range(raw_start, raw_end, duration, speed_pct=None):
    """Inclusive (start, end) of the source frames a timeline item uses."""
    start, end = min(raw_start, raw_end), max(raw_start, raw_end)
    reversed_clip = raw_start > raw_end
    is_unity = (speed_pct is None or abs(float(speed_pct) - 100.0) < 0.05)
    if (not reversed_clip and is_unity and end - start > 1 and duration is not None
            and end - start + 1 - int(duration) == 1):
        end -= 1
    return start, end


def parse_scale_value(mode, text):
    """Parse scale rule GUI text. Raises ValueError for invalid/non-finite input."""
    text = (text or "").strip().replace(",", ".")
    if not text:
        raise ValueError("enter a value for the scale rule")
    if mode == "fit":
        res = parse_resolution(text)
        if not res:
            raise ValueError("fit target must look like 1920x1080")
        return f"{res[0]}x{res[1]}"
    if mode == "factor":
        pct = text.endswith("%")
        body = text[:-1].strip() if pct else text
        if "%" in body:
            raise ValueError("enter a valid factor (e.g. 0.5 or 50%)")
        num = float(body)
        if pct:
            num /= 100.0
        if not math.isfinite(num) or num <= 0:
            raise ValueError("the factor must be greater than zero")
        return num
    num = float(text)
    if not math.isfinite(num) or num < 2 or num != int(num):
        raise ValueError(f"the {mode} must be a whole number of pixels (2 or more)")
    return int(num)


def initial_values(saved):
    values = dict(DEFAULT_VALUES)
    if isinstance(saved, dict):
        for mode in MODES:
            text = saved.get(mode)
            if isinstance(text, str) and text.strip():
                try:
                    parse_scale_value(mode, text)
                    values[mode] = text.strip()
                except ValueError:
                    pass
    return values


def factor_to_slider(factor):
    val = float(factor)
    if not math.isfinite(val):
        raise ValueError("factor must be finite")
    pos = int(val * SLIDER_STEPS + 0.5)
    return max(1, min(SLIDER_STEPS, pos))


def slider_to_factor_text(pos):
    pos = max(1, min(SLIDER_STEPS, int(pos)))
    return f"{pos / SLIDER_STEPS:g}"


def custom_name_for(naming):
    return FILE_NAMING_TOKENS.get(naming)


def plan_lines(groups, base_name):
    lines = []
    for (w, h), plates in sorted(groups.items(), key=lambda kv: (-kv[0][1], -kv[0][0])):
        lines.append(f"{render_timeline_name(base_name, w, h)}  "
                     f"({len(plates)} plate{'s' if len(plates) != 1 else ''})")
        for p in plates:
            note = ""
            if p.get("note") == "native":
                note = "  [smaller than target, kept native]"
            elif p.get("note") == "same":
                note = "  [already this size]"
            uses = f"  [{p['uses']} uses merged]" if p.get("uses", 1) > 1 else ""
            lines.append(f"    {p['name']}  {p['src_res'][0]}x{p['src_res'][1]} "
                         f"-> {w}x{h}  src {p['start']}-{p['end']}{note}{uses}")
    return lines


def mark_range(marks, timeline_start):
    """Absolute (in, out) record frames of In/Out marks (out INCLUSIVE), or None."""
    if not isinstance(marks, dict):
        return None
    v = marks.get("video")
    a = marks.get("audio")
    if isinstance(v, dict) and (v.get("in") is not None or v.get("out") is not None):
        side = v
    elif isinstance(a, dict):
        side = a
    else:
        return None
    start = int(timeline_start or 0)
    m_in, m_out = side.get("in"), side.get("out")
    if m_in is None and m_out is None:
        return None
    return (None if m_in is None else start + int(m_in),
            None if m_out is None else start + int(m_out))


def overlaps_range(rec_start, rec_end, in_out):
    if rec_start is None or rec_end is None:
        return False
    lo, hi = in_out
    if lo is not None and rec_end <= lo:
        return False
    if hi is not None and rec_start > hi:
        return False
    return True


def range_label(in_out):
    lo, hi = in_out
    return f"{'start' if lo is None else lo}-{'end' if hi is None else hi}"


def summary_headline(action, built, queued, wanted, rendering, dry_run, failed_builds=0):
    """One line saying what a run did, for the summary window."""
    if dry_run:
        return "Dry run: nothing was changed. The plan is below."
    parts = []
    if action == "create":
        msg = f"Built or re-used {built} render timeline(s)"
        if failed_builds:
            msg += f" ({failed_builds} failed)"
        parts.append(msg)
    parts.append(f"queued {queued} of {wanted} job(s)")
    if rendering is True:
        parts.append("rendering started")
    elif rendering is False:
        parts.append("rendering did NOT start")
    text = ", ".join(parts)
    return text[0].upper() + text[1:] + "."


# ---------------------------------------------------------------------------
# Preferences
# ---------------------------------------------------------------------------

def load_prefs():
    try:
        with open(PREFS_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_prefs(prefs):
    try:
        parent = os.path.dirname(PREFS_FILE)
        os.makedirs(parent, exist_ok=True)
        tmp = f"{PREFS_FILE}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(prefs, fh, indent=2)
        os.replace(tmp, PREFS_FILE)
    except Exception as exc:
        print(f"  NOTE: could not save preferences ({exc})")


# ---------------------------------------------------------------------------
# Resolve helpers
# ---------------------------------------------------------------------------

def _call(obj, name, *args, default=None):
    fn = getattr(obj, name, None)
    if not callable(fn):
        return default
    try:
        return fn(*args)
    except Exception:
        return default


def item_uid(item):
    return _call(item, "GetUniqueId") or None


def _item_speed_pct(item):
    sp = _call(item, "GetSpeed")
    if isinstance(sp, dict) and sp.get("Percentage") is not None:
        try:
            return float(sp["Percentage"])
        except (TypeError, ValueError):
            pass
    return None


def _transition_handles_for_track(items):
    """Map clip_index -> (head_rec_frames, tail_rec_frames) from adjacent transitions."""
    out = {}
    transitions = []
    for idx, it in enumerate(items):
        if str(_call(it, "GetType", default="") or "").lower() == "transition":
            s, e = _call(it, "GetStart"), _call(it, "GetEnd")
            if s is not None and e is not None and e > s:
                transitions.append((int(s), int(e)))
    if not transitions:
        return out
    for idx, it in enumerate(items):
        if str(_call(it, "GetType", default="") or "").lower() == "transition":
            continue
        cs, ce = _call(it, "GetStart"), _call(it, "GetEnd")
        if cs is None or ce is None:
            continue
        cs, ce = int(cs), int(ce)
        head = tail = 0
        for ts, te in transitions:
            if ts < cs < te:
                head = max(head, cs - ts)
            elif ts == cs and te <= ce:
                head = max(head, te - ts)
            if ts < ce < te:
                tail = max(tail, te - ce)
            elif te == ce and ts >= cs:
                tail = max(tail, te - ts)
        if head or tail:
            out[idx] = (head, tail)
    return out


def _read_tl_settings(timeline) -> dict:
    """Read timeline settings via GetSettings() (Resolve 21+), fallback to GetSetting()."""
    if timeline is None:
        return {}
    fn = getattr(timeline, "GetSettings", None)
    if callable(fn):
        try:
            res = fn()
            if isinstance(res, dict) and res:
                return res
        except Exception:
            pass
    out = {}
    for key in ("timelineFrameRate", "timelineDropFrameTimecode"):
        val = _call(timeline, "GetSetting", key)
        if val not in (None, ""):
            out[key] = val
    return out


def _collect_raw_clips(timeline, *, scope="selection",
                       track_filter=None, clip_color="", flag_color="",
                       include_transitions=False, expand_compounds=True):
    """Query Resolve once for usable clips in scope (cached by the UI)."""
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}")
    in_out = None
    if scope == "inout":
        in_out = mark_range(_call(timeline, "GetMarkInOut", default=None),
                            _call(timeline, "GetStartFrame", default=0))
        if in_out is None:
            return [], "no In or Out mark is set on the timeline", [], 0, False

    selected = []
    if scope == "selection":
        selected = _call(timeline, "GetSelectedClips", default=[]) or []
    selected_uids = set()
    for item in selected:
        track = _call(item, "GetTrackTypeAndIndex", default=None)
        if track and str(track[0]).lower() != "video":
            continue
        uid = item_uid(item)
        if uid:
            selected_uids.add(uid)
    use_sel = bool(selected_uids)

    records, skipped = [], []
    enabled_total = 0

    def _collect_item(item, idx, items, tr_handles, track_index, track_on,
                      in_selection, visited_cc, outer_window=None):
        nonlocal enabled_total
        if item is None:
            return
        item_type = str(_call(item, "GetType", default="") or "").lower()
        if item_type == "transition":
            return
        if item_type == "generator":
            if in_selection:
                skipped.append((_call(item, "GetName", default="?") or "?", "generator or title"))
            return

        uid = item_uid(item)
        item_enabled = (track_on is not False and _call(item, "GetClipEnabled", default=True) is not False)
        if outer_window is None:
            if not use_sel and not item_enabled:
                return
            if not use_sel and in_out is not None and not overlaps_range(
                    _call(item, "GetStart"), _call(item, "GetEnd"), in_out):
                return
            if clip_color and (_call(item, "GetClipColor", default="") or "").lower() != clip_color.lower():
                return
            if flag_color:
                flags = _call(item, "GetFlagList", default=[]) or []
                if not any(str(f).lower() == flag_color.lower() for f in flags):
                    return
        elif not item_enabled:
            return

        name = _call(item, "GetName", default="?") or "?"

        # Expand Compound Clips (default ON, cycle-guarded)
        if expand_compounds:
            cc = _call(item, "GetCompoundClip")
            if cc is not None:
                cc_uid = item_uid(cc)
                if not (cc_uid and cc_uid in visited_cc):
                    if cc_uid:
                        visited_cc = visited_cc | {cc_uid}
                    cc_start_frame = int(_call(cc, "GetStartFrame", default=0) or 0)
                    raw_cs = _call(item, "GetSourceStartFrame")
                    raw_ce = _call(item, "GetSourceEndFrame")
                    if raw_cs is not None and raw_ce is not None:
                        win_lo = cc_start_frame + min(int(raw_cs), int(raw_ce))
                        win_hi = cc_start_frame + max(int(raw_cs), int(raw_ce))
                        if outer_window is not None:
                            win_lo = max(win_lo, outer_window[0])
                            win_hi = min(win_hi, outer_window[1])
                        cc_tracks = int(_call(cc, "GetTrackCount", "video", default=0) or 0)
                        for ct in range(1, cc_tracks + 1):
                            ct_on = _call(cc, "GetIsTrackEnabled", "video", ct, default=True)
                            if ct_on is False:
                                continue
                            ct_items = _call(cc, "GetItemListInTrack", "video", ct, default=[]) or []
                            ct_tr = _transition_handles_for_track(ct_items) if include_transitions else {}
                            for cidx, citem in enumerate(ct_items):
                                _collect_item(
                                    citem, cidx, ct_items, ct_tr, track_index, True,
                                    in_selection, visited_cc, outer_window=(win_lo, win_hi),
                                )
                        return

        mpi = _call(item, "GetMediaPoolItem")
        if mpi is None:
            if in_selection:
                skipped.append((name, "no media (generator or title)"))
            return
        src_res = parse_resolution(_call(mpi, "GetClipProperty", "Resolution"))
        if src_res is None:
            if in_selection:
                skipped.append((name, "no readable resolution (compound or Fusion clip?)"))
            return
        raw_start = _call(item, "GetSourceStartFrame")
        raw_end = _call(item, "GetSourceEndFrame")
        if raw_start is None or raw_end is None:
            if in_selection:
                skipped.append((name, "no source range"))
            return

        if outer_window is not None:
            it_rec_s = int(_call(item, "GetStart", default=0) or 0)
            it_rec_e = int(_call(item, "GetEnd", default=it_rec_s) or it_rec_s)
            if it_rec_e <= outer_window[0] or it_rec_s >= outer_window[1]:
                return
            clip_s = max(it_rec_s, outer_window[0]) - it_rec_s
            clip_e = it_rec_e - min(it_rec_e, outer_window[1])
            if int(raw_start) <= int(raw_end):
                raw_start = int(raw_start) + clip_s
                raw_end = int(raw_end) - clip_e
            else:
                raw_start = int(raw_start) - clip_s
                raw_end = int(raw_end) + clip_e

        if item_enabled and outer_window is None:
            enabled_total += 1
        if use_sel and not in_selection:
            return

        speed_pct = _item_speed_pct(item)
        duration = _call(item, "GetDuration")
        start, end = normalise_source_range(
            int(raw_start), int(raw_end), duration, speed_pct=speed_pct)
        is_reversed = int(raw_start) > int(raw_end)
        is_retimed = (speed_pct is not None and abs(speed_pct - 100.0) > 0.05) or is_reversed
        is_still = (str(_call(mpi, "GetClipProperty", "Type") or "").lower() == "still")

        try:
            m_start_raw = _call(mpi, "GetClipProperty", "Start")
            media_start = int(m_start_raw) if m_start_raw not in (None, "") else 0
        except (TypeError, ValueError):
            media_start = 0
        try:
            frames_raw = _call(mpi, "GetClipProperty", "Frames")
            frames_cnt = int(frames_raw) if frames_raw not in (None, "") else 0
            media_end = (media_start + frames_cnt - 1) if frames_cnt > 0 else None
        except (TypeError, ValueError):
            media_end = None
        try:
            clip_fps = float(_call(mpi, "GetClipProperty", "FPS") or 0) or None
        except (TypeError, ValueError):
            clip_fps = None

        head_tr, tail_tr = tr_handles.get(idx, (0, 0))
        if head_tr or tail_tr:
            sp_abs = abs(speed_pct) / 100.0 if (speed_pct and speed_pct != 0) else 1.0
            if is_reversed:
                head_tr, tail_tr = tail_tr, head_tr
            start -= int(math.ceil(head_tr * sp_abs))
            end += int(math.ceil(tail_tr * sp_abs))

        file_path = _call(mpi, "GetClipProperty", "File Path") or ""
        media_id = _call(mpi, "GetMediaId") or _call(mpi, "GetUniqueId") or name
        par_raw = _call(mpi, "GetClipProperty", "PAR") or ""
        media_name = _call(mpi, "GetName", default=name) or name
        records.append({
            "key": media_id,
            "name": media_name,
            "timeline_name": name,
            "file_path": file_path,
            "mpi": mpi,
            "item": item,
            "start": start,
            "end": end,
            "media_start": media_start,
            "media_end": media_end,
            "order": (int(_call(item, "GetStart", default=0) or 0), track_index),
            "src_res": src_res,
            "par": par_raw,
            "par_float": parse_par(par_raw),
            "fps": clip_fps,
            "is_retimed": is_retimed,
            "retime_speed": speed_pct,
            "is_still": is_still,
        })

    track_count = _call(timeline, "GetTrackCount", "video", default=0) or 0
    for track_index in range(1, int(track_count) + 1):
        if track_filter and track_index not in track_filter:
            continue
        track_on = _call(timeline, "GetIsTrackEnabled", "video", track_index, default=True)
        items = _call(timeline, "GetItemListInTrack", "video", track_index, default=[]) or []
        tr_handles = _transition_handles_for_track(items) if include_transitions else {}

        for idx, item in enumerate(items):
            if item is None:
                continue
            uid = item_uid(item)
            in_selection = (uid in selected_uids) if use_sel else True
            _collect_item(item, idx, items, tr_handles, track_index, track_on,
                          in_selection, set())

    if use_sel:
        label = (f"only the {len(records)} SELECTED clip(s), of {enabled_total} "
                 f"enabled; deselect, or choose All enabled clips, to take them all")
    elif in_out is not None:
        label = (f"{len(records)} enabled video clip(s) between In and Out "
                 f"({range_label(in_out)})")
    else:
        label = f"all {len(records)} enabled video clip(s)"
    return records, label, skipped, enabled_total, use_sel


def _apply_rule_to_records(records, *, mode, value, allow_upscale,
                           handles=0, par_mode="square", tl_fps=None):
    """Apply scaling rule and frame handles in pure Python."""
    plates = []
    h_amt = max(0, int(handles or 0))
    for rec in records:
        start = rec["start"]
        end = rec["end"]
        if h_amt > 0 and not rec.get("is_still"):
            start = max(rec.get("media_start", 0), start - h_amt)
            end = end + h_amt
            if rec.get("media_end") is not None:
                end = min(rec["media_end"], end)
        else:
            start = max(rec.get("media_start", 0), start)
            if rec.get("media_end") is not None:
                end = min(rec["media_end"], end)
        if end < start:
            end = start

        w, h, note = compute_target(
            rec["src_res"][0], rec["src_res"][1], mode, value, allow_upscale,
            par=rec.get("par_float", 1.0), par_mode=par_mode,
        )
        p = dict(rec)
        p["start"] = start
        p["end"] = end
        p["target"] = (w, h)
        p["note"] = note
        p["uses"] = 1
        p["tl_fps"] = tl_fps
        plates.append(p)
    return plates


def collect_plates(timeline, *, mode, value, allow_upscale, scope="selection",
                   handles=0, include_transitions=False, par_mode="square",
                   track_filter=None, clip_color="", flag_color="",
                   expand_compounds=True):
    """Read and scale plates from `timeline`."""
    records, label, skipped, _enabled_total, _use_sel = _collect_raw_clips(
        timeline, scope=scope, track_filter=track_filter,
        clip_color=clip_color, flag_color=flag_color,
        include_transitions=include_transitions,
        expand_compounds=expand_compounds,
    )
    tl_fps = None
    try:
        raw_fps = _read_tl_settings(timeline).get("timelineFrameRate")
        m = re.match(r"(\d+(?:\.\d+)?)", str(raw_fps or ""))
        if m:
            tl_fps = float(m.group(1))
    except Exception:
        tl_fps = None
    plates = _apply_rule_to_records(
        records, mode=mode, value=value, allow_upscale=allow_upscale,
        handles=handles, par_mode=par_mode, tl_fps=tl_fps,
    )
    return plates, label, skipped


def get_or_create_bin(media_pool, name):
    root = media_pool.GetRootFolder()
    for sub in (_call(root, "GetSubFolderList", default=[]) or []):
        if _call(sub, "GetName") == name:
            return sub
    return media_pool.AddSubFolder(root, name)


def timeline_markers(timeline):
    markers = _call(timeline, "GetMarkers", default={}) or {}
    out = {}
    for frame, data in markers.items():
        try:
            out[int(float(frame))] = data or {}
        except (TypeError, ValueError):
            continue
    return out


def first_free_frame(markers, start=0):
    f = int(start)
    while f in markers:
        f += 1
    return f


def read_manifest(timeline):
    """Read manifest from third-party metadata and Cream marker, preferring newer."""
    meta_man = None
    mpi = _call(timeline, "GetMediaPoolItem")
    if mpi is not None:
        raw = _call(mpi, "GetThirdPartyMetadata", MANIFEST_KEY)
        if isinstance(raw, dict):
            raw = raw.get(MANIFEST_KEY)
        meta_man = decode_manifest(raw)

    marker_man = None
    for data in timeline_markers(timeline).values():
        custom = data.get("customData") or ""
        if custom.startswith(MANIFEST_MARKER_PREFIX):
            cand = decode_manifest(custom)
            if cand is not None:
                marker_man = cand
                break

    if meta_man is not None and marker_man is not None:
        t_meta = meta_man.get("last_queued_utc") or meta_man.get("created_utc") or ""
        t_mark = marker_man.get("last_queued_utc") or marker_man.get("created_utc") or ""
        return marker_man if t_mark > t_meta else meta_man
    return meta_man if meta_man is not None else marker_man


def write_manifest(timeline, manifest):
    """Write to both stores; True if at least one took."""
    encoded = encode_manifest(manifest)
    ok_meta = False
    mpi = _call(timeline, "GetMediaPoolItem")
    if mpi is not None:
        ok_meta = bool(_call(mpi, "SetThirdPartyMetadata", MANIFEST_KEY, encoded))

    markers = timeline_markers(timeline)
    for frame, data in list(markers.items()):
        if (data.get("customData") or "").startswith(MANIFEST_MARKER_PREFIX):
            if _call(timeline, "DeleteMarkerAtFrame", frame, default=False):
                markers.pop(frame, None)
    marker_frame = first_free_frame(markers, 0)
    w, h = manifest["resolution"]
    src = (manifest.get("source_timeline") or {}).get("name") or "?"
    note = (f"Built by {TOOL_NAME} {manifest.get('tool_version')}\n"
            f"{w}x{h} from '{src}', {manifest.get('clip_count')} plate(s)")
    if manifest.get("last_queued_utc"):
        note += f"\nLast queued {manifest['last_queued_utc']}"
    ok_marker = bool(_call(timeline, "AddMarker", marker_frame, MANIFEST_MARKER_COLOR,
                           MANIFEST_MARKER_NAME, note, 1,
                           MANIFEST_MARKER_PREFIX + encoded))
    if not ok_meta and not ok_marker:
        print(f"  WARNING: could not record '{tl_name(timeline)}' as a render "
              f"timeline; Re-submit will not find it.")
    return ok_meta or ok_marker


def list_timelines(project):
    count = _call(project, "GetTimelineCount", default=0) or 0
    out = []
    for i in range(1, int(count) + 1):
        tl = _call(project, "GetTimelineByIndex", i)
        if tl is not None:
            out.append(tl)
    return out


def find_render_timelines(project):
    found = []
    for tl in list_timelines(project):
        manifest = read_manifest(tl)
        if manifest is not None:
            found.append((tl, manifest))
    found.sort(key=lambda tm: (tm[1].get("base_name") or "", -tm[1]["resolution"][1],
                               tl_name(tm[0])))
    return found


def tl_name(timeline):
    return _call(timeline, "GetName", default="?") or "?"


def placed_source_range(item):
    """(start, end_EXCLUSIVE) of a clip AppendToTimeline just placed."""
    start = _call(item, "GetSourceStartFrame")
    duration = _call(item, "GetDuration")
    if start is None or duration is None:
        return None, None
    return int(start), int(start) + int(duration)


def _with_linked(item):
    linked = _call(item, "GetLinkedItems", default=[]) or []
    items = [item]
    for ln in linked:
        if ln is not None and ln is not item:
            items.append(ln)
    return items


def _pick_video_item(placed):
    for it in placed:
        tr = _call(it, "GetTrackTypeAndIndex")
        if not tr or str(tr[0]).lower() == "video":
            return it
    return placed[0]


def append_plate(media_pool, timeline, plate, *, export_audio=False):
    """Append one plate, correcting a +-1 frame source slip."""
    target_start, target_end = plate["start"], plate["end"] + 1
    request = {"mediaPoolItem": plate["mpi"], "startFrame": target_start,
               "endFrame": target_end}
    if not export_audio:
        request["mediaType"] = 1
    try:
        placed = media_pool.AppendToTimeline([request])
    except Exception:
        placed = None
    if not placed:
        return None, "error"

    # Skip timeline-duration-vs-source-frame slip math for stills or FPS-mismatched clips
    clip_fps = plate.get("fps")
    tl_fps = plate.get("tl_fps")
    skip_slip = bool(
        plate.get("is_still")
        or plate.get("is_retimed")
        or (clip_fps and tl_fps and abs(float(clip_fps) - float(tl_fps)) > 0.05)
    )
    if skip_slip:
        return _pick_video_item(placed), "exact"

    media_start = plate.get("media_start", 0)
    media_end = plate.get("media_end")
    for attempt in range(SLIP_RETRY_LIMIT + 1):
        item = _pick_video_item(placed)
        a_start, a_end = placed_source_range(item)
        if a_start is None:
            return item, "unfixed"
        ds, de = a_start - target_start, a_end - target_end
        if ds == 0 and de == 0:
            return item, ("corrected" if attempt else "exact")
        if attempt == SLIP_RETRY_LIMIT:
            print(f"    WARN: '{plate['name']}' placed at {a_start}-{a_end - 1}, "
                  f"wanted {target_start}-{target_end - 1}")
            return item, "unfixed"

        next_start = max(media_start, request["startFrame"] - ds)
        next_end = request["endFrame"] - de
        if media_end is not None:
            next_end = min(media_end + 1, next_end)
        if next_end <= next_start:
            return item, "unfixed"

        to_del = list(placed)
        for ln in _with_linked(item):
            if all(ln is not existing for existing in to_del):
                to_del.append(ln)
        if not _call(timeline, "DeleteClips", to_del, False, default=False):
            return item, "unfixed"
        prev_request = dict(request)
        request["startFrame"] = next_start
        request["endFrame"] = next_end
        try:
            placed = media_pool.AppendToTimeline([request])
        except Exception:
            placed = None
        if not placed:
            try:
                media_pool.AppendToTimeline([prev_request])
            except Exception:
                pass
            return None, "error"
    return None, "error"


def fps_text(value):
    if value is None:
        return ""
    s = str(value).strip()
    m = re.match(r"(\d+(?:\.\d+)?)", s)
    if not m:
        return ""
    try:
        return f"{float(m.group(1)):g}"
    except (TypeError, ValueError):
        return ""


def configure_timeline(timeline, w, h, fps, *, drop_frame="0",
                       par="square", input_scaling="scaleToFit"):
    cur_settings = _read_tl_settings(timeline)
    settings_dict = {"useCustomSettings": "1"}
    want_fps = fps_text(fps)
    cur_fps = fps_text(cur_settings.get("timelineFrameRate"))
    if want_fps and want_fps != cur_fps:
        settings_dict["timelineFrameRate"] = want_fps
    if str(drop_frame) in ("1", "True", "true"):
        settings_dict["timelineDropFrameTimecode"] = "1"
    settings_dict.update({
        "timelineResolutionWidth": str(w),
        "timelineResolutionHeight": str(h),
        "timelineOutputResMatchTimelineRes": "1",
        "timelineOutputResolutionWidth": str(w),
        "timelineOutputResolutionHeight": str(h),
        "timelinePixelAspectRatio": str(par or "square"),
        "timelineOutputPixelAspectRatio": str(par or "square"),
        "timelineInputResMismatchBehavior": input_scaling or "scaleToFit",
    })
    failed = []
    batch_ok = False
    set_many = getattr(timeline, "SetSettings", None)
    if callable(set_many):
        try:
            batch_ok = bool(set_many(settings_dict))
        except Exception:
            batch_ok = False
    if not batch_ok:
        for key, val in settings_dict.items():
            if val in (None, ""):
                continue
            if not _call(timeline, "SetSetting", key, val, default=False):
                failed.append(key)
    after = _read_tl_settings(timeline)
    got = (str(after.get("timelineResolutionWidth")),
           str(after.get("timelineResolutionHeight")))
    if got != (str(w), str(h)):
        print(f"    WARNING: timeline resolution reads back {got[0]}x{got[1]}, wanted {w}x{h}")
    if failed:
        print(f"    NOTE: Resolve refused: {', '.join(failed)}")


def build_render_timeline(project, media_pool, name, w, h, plates, *, fps,
                          drop_frame="0", par="square", input_scaling="scaleToFit",
                          copy_grades, export_audio=False, manifest=None):
    """Create one render timeline and fill it. Returns the timeline or None."""
    prev_folder = _call(media_pool, "GetCurrentFolder")
    timeline = None
    try:
        bin_folder = get_or_create_bin(media_pool, RENDER_BIN_NAME)
        if bin_folder is not None:
            media_pool.SetCurrentFolder(bin_folder)
        timeline = media_pool.CreateEmptyTimeline(name)
        if timeline is None:
            print(f"  ERROR: could not create timeline '{name}'")
            return None
        if not project.SetCurrentTimeline(timeline):
            print(f"  ERROR: could not open newly created timeline '{name}'")
            _call(media_pool, "DeleteTimelines", [timeline])
            return None
        configure_timeline(timeline, w, h, fps, drop_frame=drop_frame,
                           par=par, input_scaling=input_scaling)

        counts = {}
        placed_ok = 0
        for plate in plates:
            item, status = append_plate(media_pool, timeline, plate, export_audio=export_audio)
            counts[status] = counts.get(status, 0) + 1
            if item is None:
                print(f"    ERROR: could not place '{plate['name']}'")
                continue
            placed_ok += 1
            tl_clip_name = plate.get("timeline_name")
            if tl_clip_name and tl_clip_name != plate.get("name"):
                _call(item, "SetName", tl_clip_name)
            if copy_grades:
                ca_fn = getattr(plate["item"], "CopyAttributes", None)
                copied = False
                if callable(ca_fn):
                    try:
                        copied = bool(ca_fn([item], {
                            "colorCorrection": True,
                            "videoPlugins": True,
                            "fusionEffects": True,
                            "clipColor": True,
                            "flags": True,
                            "markers": True,
                        }))
                    except Exception:
                        copied = False
                if not copied:
                    if not _call(plate["item"], "CopyGrades", [item], default=False):
                        print(f"    NOTE: grade not copied for '{plate['name']}'")
                cg = _call(plate["item"], "GetColorGroup")
                if cg is not None:
                    _call(item, "AssignToColorGroup", cg)
        print("    placed: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        if placed_ok == 0:
            print(f"  ERROR: 0 plates could be placed onto '{name}'; removing empty timeline.")
            _call(media_pool, "DeleteTimelines", [timeline])
            return None
        if manifest is not None:
            manifest["clip_count"] = placed_ok
            write_manifest(timeline, manifest)
        return timeline
    finally:
        if prev_folder is not None:
            _call(media_pool, "SetCurrentFolder", prev_folder)


def _timeline_has_duplicate_names(timeline, naming):
    if naming not in ("source", "clip"):
        return False
    seen = set()
    items = _call(timeline, "GetItemListInTrack", "video", 1, default=[]) or []
    for it in items:
        mpi = _call(it, "GetMediaPoolItem")
        if naming == "source" and mpi is not None:
            key = (_call(mpi, "GetClipProperty", "File Path") or _call(mpi, "GetName") or "").lower()
        else:
            key = (_call(it, "GetName") or "").lower()
        if key in seen:
            return True
        seen.add(key)
    return False


def queue_timeline(project, timeline, manifest, *, preset, base_dir, subfolders,
                   export_audio, naming="preset", disable_burnin=False):
    w, h = manifest["resolution"]
    if not project.SetCurrentTimeline(timeline):
        print(f"  ERROR: could not open '{tl_name(timeline)}'")
        return None
    if preset and preset != CURRENT_SETTINGS:
        if not project.LoadRenderPreset(preset):
            print(f"  ERROR: could not load render preset '{preset}'")
            return None
    if not project.SetCurrentRenderMode(0):
        print("  ERROR: could not switch the Deliver page to Individual Clips")
        return None
    # Do NOT pass RenderAtSourceResolution=False: on Resolve 21.2.2.9 it causes
    # SetRenderSettings to ignore FormatWidth/FormatHeight and render unscaled.
    settings = {
        "SelectAllFrames": True,
        "FormatWidth": int(w),
        "FormatHeight": int(h),
        "ExportAudio": bool(export_audio),
    }
    if manifest.get("par_mode") == "preserve":
        par_val = str(manifest.get("par_value") or "").strip()
        if par_val and par_val.lower() != "square":
            settings["PixelAspectRatio"] = par_val
    if disable_burnin:
        settings["DataBurnIn"] = "None"
    target = target_dir_for(base_dir, w, h, subfolders)
    if target:
        try:
            os.makedirs(target, exist_ok=True)
            settings["TargetDir"] = target
        except OSError as exc:
            print(f"  ERROR: could not create output folder {target}: {exc}")
            return None
    custom = custom_name_for(naming)
    if custom:
        settings["CustomName"] = custom
    if _timeline_has_duplicate_names(timeline, naming):
        settings["UseUniqueFilenames"] = True
        print("    note: enabled unique filenames to prevent overwriting duplicate sources")
    res_getter = getattr(project, "GetRenderResolutions", None)
    fc_getter = getattr(project, "GetCurrentRenderFormatAndCodec", None)
    if callable(res_getter) and callable(fc_getter):
        try:
            fc = fc_getter() or {}
            fmt, codec = fc.get("format"), fc.get("codec")
            allowed = res_getter(fmt, codec) if (fmt and codec) else None
            if isinstance(allowed, list) and allowed:
                if not any(int(r.get("Width", -1)) == int(w) and int(r.get("Height", -1)) == int(h) for r in allowed if isinstance(r, dict)):
                    print(f"  WARNING: codec '{codec}' restricts resolutions and does not list {w}x{h}; "
                          "Resolve may clamp the output size.")
        except Exception:
            pass
    if not project.SetRenderSettings(settings):
        print(f"  ERROR: Resolve refused the render settings for '{tl_name(timeline)}'")
        return None
    job_id = project.AddRenderJob()
    if not job_id:
        print(f"  ERROR: Resolve did not add a job for '{tl_name(timeline)}' "
              f"(check that a target folder is set on the preset or in Target folder)")
        return None
    for job in (_call(project, "GetRenderJobList", default=[]) or []):
        if job.get("JobId") == job_id:
            got = (job.get("FormatWidth"), job.get("FormatHeight"))
            if got != (int(w), int(h)):
                print(f"  WARNING: job for '{tl_name(timeline)}' reads back "
                      f"{got[0]}x{got[1]}, wanted {w}x{h}")
            break
    manifest["last_queued_utc"] = utc_now_iso()
    manifest["last_preset"] = preset
    manifest["last_target_dir"] = target or None
    write_manifest(timeline, manifest)
    print(f"  queued '{tl_name(timeline)}' at {w}x{h}"
          + (f" -> {target}" if target else " (preset's folder)"))
    return job_id


def _manifest_matches_run(manifest, source_uid, group, opts):
    src = manifest.get("source_timeline") or {}
    if source_uid and src.get("uid") and src.get("uid") != source_uid:
        return False
    if manifest.get("clip_count") != len(group):
        return False
    if "copy_grades" in manifest and bool(manifest["copy_grades"]) != bool(opts.get("copy_grades", False)):
        return False
    if "merge" in manifest and bool(manifest["merge"]) != bool(opts.get("merge", True)):
        return False
    if "export_audio" in manifest and bool(manifest["export_audio"]) != bool(opts.get("export_audio", False)):
        return False
    if "handles" in manifest and int(manifest["handles"]) != int(opts.get("handles", 0)):
        return False
    if "par_mode" in manifest and manifest["par_mode"] != opts.get("par_mode", "square"):
        return False
    rule = manifest.get("rule")
    if isinstance(rule, dict):
        if rule.get("mode") != opts.get("mode"):
            return False
        if rule.get("value") != opts.get("value"):
            return False
        if bool(rule.get("allow_upscale")) != bool(opts.get("allow_upscale", False)):
            return False
    return True


def _export_pull_sheet(base_dir, base_name, plates, groups):
    """Write CSV and JSON pull sheet summarizing exported plates."""
    out_dir = (base_dir or "").strip() or os.path.expanduser("~")
    os.makedirs(out_dir, exist_ok=True)
    slug = re.sub(r"[^\w\-]+", "_", base_name or "plates").strip("_") or "plates"
    csv_path = os.path.join(out_dir, f"{slug}_pull_sheet.csv")
    json_path = os.path.join(out_dir, f"{slug}_pull_sheet.json")
    rows = []
    for p in plates:
        w, h = p["target"]
        rows.append({
            "clip_name": p.get("timeline_name") or p["name"],
            "media_name": p["name"],
            "file_path": p.get("file_path", ""),
            "source_start": p["start"],
            "source_end": p["end"],
            "frames": p["end"] - p["start"] + 1,
            "src_resolution": f"{p['src_res'][0]}x{p['src_res'][1]}",
            "target_resolution": f"{w}x{h}",
            "par": p.get("par") or "Square",
            "fps": p.get("fps") or "",
            "uses_merged": p.get("uses", 1),
            "retimed": bool(p.get("is_retimed")),
            "note": p.get("note", ""),
        })
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        if rows:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"base_name": base_name, "groups": [resolution_label(*k) for k in groups],
                   "plates": rows}, f, indent=2)
    print(f"  pull sheet written: {csv_path}")
    print(f"  pull sheet written: {json_path}")


# ---------------------------------------------------------------------------
# Workflows
# ---------------------------------------------------------------------------

def run_create(project, opts):
    source = opts.get("_source_timeline") or project.GetCurrentTimeline()
    if source is None:
        print("ERROR: no timeline is open.")
        return {"entries": [], "failed_builds": 0, "wanted": 0}
    media_pool = project.GetMediaPool()
    plates, scope, skipped = collect_plates(
        source, mode=opts["mode"], value=opts["value"],
        allow_upscale=opts["allow_upscale"],
        scope=opts.get("scope", "selection"),
        handles=opts.get("handles", 0),
        include_transitions=opts.get("include_transitions", True),
        expand_compounds=opts.get("expand_compounds", True),
        par_mode=opts.get("par_mode", "square"),
        track_filter=opts.get("track_filter"),
        clip_color=opts.get("clip_color", ""),
        flag_color=opts.get("flag_color", ""),
    )
    print(f"Source: '{tl_name(source)}', {scope}")
    for name, why in skipped:
        print(f"  skipped '{name}': {why}")
    if opts["merge"]:
        plates = merge_plate_ranges(plates)
    if not plates:
        print("Nothing to do: no usable plates.")
        return {"entries": [], "failed_builds": 0, "wanted": 0}
    groups = group_by_resolution(plates)
    base = opts["base_name"]
    for line in plan_lines(groups, base):
        print("  " + line)
    nonsquare = sorted({str(p["par"]) for p in plates
                        if p.get("par_float", 1.0) != 1.0})
    if nonsquare and opts.get("par_mode", "square") == "square":
        print(f"  NOTE: non-square pixel aspect ({', '.join(nonsquare)}) desqueezed into square-pixel timelines.")
    retimed_cnt = sum(1 for p in plates if p.get("is_retimed"))
    if retimed_cnt:
        print(f"  NOTE: {retimed_cnt} retimed/reversed clip(s) included — speed ramps that overshoot "
              f"out-points need XML retime analysis (Generate All Clips Timeline PRO).")

    if opts["dry_run"]:
        print(f"  preset: {opts['preset']}, naming: {opts['naming']}, "
              f"export_audio: {opts['export_audio']}, policy: {opts['existing']}")
        print(f"  target folder: {opts['target_dir'] or '(preset folder)'}")
        print("Dry run: nothing written.")
        return {"entries": [], "failed_builds": 0, "wanted": len(groups)}

    if opts.get("export_pull_sheet"):
        try:
            _export_pull_sheet(opts.get("target_dir", ""), base, plates, groups)
        except Exception as exc:
            print(f"  WARNING: failed to write pull sheet: {exc}")

    src_settings = _read_tl_settings(source)
    fps = src_settings.get("timelineFrameRate") or ""
    df = src_settings.get("timelineDropFrameTimecode") or "0"
    source_uid = item_uid(source)
    existing = {}
    for tl, manifest in find_render_timelines(project):
        existing.setdefault(tl_name(tl), []).append((tl, manifest))
    all_names = {tl_name(tl) for tl in list_timelines(project)}

    to_queue = []
    failed_builds = 0
    try:
        for (w, h), group in sorted(groups.items(), key=lambda kv: (-kv[0][1], -kv[0][0])):
            name = render_timeline_name(base, w, h)
            par_out = "square"
            if opts.get("par_mode") == "preserve" and group:
                par_out = group[0].get("par") or "square"
            manifest = build_manifest(
                base_name=base, width=w, height=h, mode=opts["mode"], value=opts["value"],
                allow_upscale=opts["allow_upscale"], source_name=tl_name(source),
                source_uid=source_uid, clip_count=len(group), now_iso=utc_now_iso(),
                copy_grades=opts["copy_grades"], merge=opts["merge"],
                export_audio=opts["export_audio"], handles=opts.get("handles", 0),
                par_mode=opts.get("par_mode", "square"), par_value=par_out,
            )
            if name in all_names:
                prior = existing.get(name)
                policy = opts["existing"]
                if prior and policy == "reuse":
                    if _manifest_matches_run(prior[0][1], source_uid, group, opts):
                        print(f"  '{name}' exists and matches: re-using it")
                        to_queue.append(prior[0])
                        continue
                    print(f"  '{name}' exists but is stale for current settings/clips: building a new version")
                    name = unique_name(name, all_names)
                elif prior and policy == "replace":
                    if prior[0][0] is source or (source_uid and item_uid(prior[0][0]) == source_uid):
                        print(f"  WARNING: refusing to delete open source timeline '{name}'; building a new version")
                        name = unique_name(name, all_names)
                    else:
                        print(f"  '{name}' exists: replacing it")
                        if not media_pool.DeleteTimelines([prior[0][0]]):
                            print(f"  ERROR: could not delete '{name}'; building a new one instead")
                            name = unique_name(name, all_names)
                else:
                    name = unique_name(name, all_names)
            all_names.add(name)
            print(f"  building '{name}' ({w}x{h}, {len(group)} plate(s))")
            tl = build_render_timeline(
                project, media_pool, name, w, h, group, fps=fps,
                drop_frame=df, par=par_out,
                input_scaling=opts.get("input_scaling", "scaleToFit"),
                copy_grades=opts["copy_grades"],
                export_audio=opts["export_audio"], manifest=manifest,
            )
            if tl is not None:
                to_queue.append((tl, manifest))
            else:
                failed_builds += 1
    finally:
        _call(project, "SetCurrentTimeline", source)
    return {"entries": to_queue, "failed_builds": failed_builds, "wanted": len(groups)}


def run_queue(project, entries, opts):
    if not entries:
        return [], None
    restore = project.GetCurrentTimeline()
    jobs = []
    render_started = None
    print(f"Queuing {len(entries)} render timeline(s), preset '{opts['preset']}'")
    try:
        for tl, manifest in entries:
            jid = queue_timeline(
                project, tl, manifest, preset=opts["preset"],
                base_dir=opts["target_dir"], subfolders=opts["subfolders"],
                export_audio=opts["export_audio"],
                naming=opts.get("naming", "preset"),
                disable_burnin=opts.get("disable_burnin", False),
            )
            if jid:
                jobs.append(jid)
        print(f"{len(jobs)} of {len(entries)} job(s) added to the render queue.")
        if jobs and opts["start_render"]:
            render_started = bool(project.StartRendering(jobs, False))
            if render_started:
                print(f"Rendering started: {len(jobs)} job(s).")
                status_fn = getattr(project, "GetRenderJobStatus", None)
                if callable(status_fn):
                    for jid in jobs:
                        try:
                            st = status_fn(jid) or {}
                        except Exception:
                            st = {}
                        jstatus = str(st.get("JobStatus") or "")
                        jerr = str(st.get("Error") or "")
                        if jerr or jstatus.lower() in ("failed", "error"):
                            print(f"  WARNING: render job {jid} status='{jstatus}'"
                                  + (f": {jerr}" if jerr else ""))
            else:
                print("ERROR: Resolve did not start rendering.")
    finally:
        if restore is not None:
            _call(project, "SetCurrentTimeline", restore)
    return jobs, render_started


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

def build_and_show_ui(project):
    ui = fu.UIManager  # noqa: F821
    disp = bmd.UIDispatcher(ui)  # noqa: F821
    prefs = load_prefs()

    source = project.GetCurrentTimeline()
    source_name = tl_name(source) if source is not None else ""
    presets = [CURRENT_SETTINGS] + list(_call(project, "GetRenderPresetList", default=[]) or [])
    found = find_render_timelines(project)

    win = disp.AddWindow({
        "ID": "RSPWin",
        "WindowTitle": f"{TOOL_NAME} {TOOL_VERSION}",
        "Geometry": [100, 90, 740, 820],
        "Spacing": 6,
    }, [
        ui.VGroup({"ID": "root"}, [
            ui.HGroup({"Weight": 0}, [
                ui.Label({"Text": "Mode:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.ComboBox({"ID": "action"}),
            ]),
            ui.Label({"ID": "scopeLabel", "Text": "", "Weight": 0, "WordWrap": True}),
            # --- create ---
            ui.HGroup({"ID": "rowBase", "Weight": 0}, [
                ui.Label({"Text": "Base name:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.LineEdit({"ID": "baseName", "Text": f"{source_name}_plates"}),
            ]),
            ui.HGroup({"ID": "rowScope", "Weight": 0}, [
                ui.Label({"Text": "Clips:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.ComboBox({"ID": "scope"}),
            ]),
            ui.HGroup({"ID": "rowFilters", "Weight": 0}, [
                ui.Label({"Text": "Track / Color / Flag:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.LineEdit({"ID": "trackFilter", "Text": str(prefs.get("track_filter") or ""),
                             "PlaceholderText": "Tracks (e.g. 1,2 or blank=all)", "MaximumSize": [180, 1000]}),
                ui.ComboBox({"ID": "clipColor"}),
                ui.ComboBox({"ID": "flagColor"}),
            ]),
            ui.HGroup({"ID": "rowRule", "Weight": 0}, [
                ui.Label({"Text": "Rule:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.ComboBox({"ID": "mode"}),
                ui.LineEdit({"ID": "value", "Text": "", "MaximumSize": [130, 1000]}),
            ]),
            ui.HGroup({"ID": "rowSlider", "Weight": 0}, [
                ui.Label({"Text": "Factor:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.Label({"Text": "0.01", "Weight": 0}),
                ui.Slider({"ID": "factorSlider", "Orientation": "Horizontal",
                           "Minimum": 1, "Maximum": SLIDER_STEPS,
                           "Value": SLIDER_STEPS // 2, "PageStep": 10}),
                ui.Label({"Text": "1.0", "Weight": 0}),
            ]),
            ui.HGroup({"ID": "rowHandles", "Weight": 0}, [
                ui.Label({"Text": "Handles (frames):", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.SpinBox({"ID": "handles", "Minimum": 0, "Maximum": 500,
                            "Value": max(0, int(prefs.get("handles", 0) or 0)), "MaximumSize": [90, 1000]}),
                ui.CheckBox({"ID": "includeTransitions", "Text": "Include transition handles",
                             "Checked": bool(prefs.get("include_transitions", True))}),
                ui.CheckBox({"ID": "expandCompounds", "Text": "Expand compound clips",
                             "Checked": bool(prefs.get("expand_compounds", True))}),
                ui.HGap(0, 1),
            ]),
            ui.HGroup({"ID": "rowPar", "Weight": 0}, [
                ui.Label({"Text": "PAR & Scaling:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.ComboBox({"ID": "parMode"}),
                ui.ComboBox({"ID": "inputScaling"}),
            ]),
            ui.HGroup({"ID": "rowChecks", "Weight": 0}, [
                ui.CheckBox({"ID": "allowUpscale", "Text": "Allow upscaling",
                             "Checked": bool(prefs.get("allow_upscale", False))}),
                ui.CheckBox({"ID": "copyGrades", "Text": "Copy grades",
                             "Checked": bool(prefs.get("copy_grades", False))}),
                ui.CheckBox({"ID": "merge", "Text": "Merge overlapping uses",
                             "Checked": bool(prefs.get("merge", True))}),
            ]),
            ui.HGroup({"ID": "rowExisting", "Weight": 0}, [
                ui.Label({"Text": "If it exists:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.ComboBox({"ID": "existing"}),
            ]),
            # --- list ---
            ui.Tree({"ID": "tree", "SortingEnabled": False,
                     "SelectionMode": "ExtendedSelection",
                     "AlternatingRowColors": True}),
            ui.HGroup({"ID": "rowTreeBtns", "Weight": 0}, [
                ui.Button({"ID": "refresh", "Text": "Refresh preview"}),
                ui.Button({"ID": "selectAll", "Text": "Select all"}),
            ]),
            # --- shared ---
            ui.HGroup({"Weight": 0}, [
                ui.Label({"Text": "Render preset:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.ComboBox({"ID": "preset"}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.Label({"Text": "File names:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.ComboBox({"ID": "naming"}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.Label({"Text": "Target folder:", "Weight": 0, "MinimumSize": [120, 0]}),
                ui.LineEdit({"ID": "targetDir", "Text": str(prefs.get("target_dir") or ""),
                             "PlaceholderText": "empty = the preset's folder"}),
                ui.Button({"ID": "browse", "Text": "...", "Weight": 0, "MaximumSize": [40, 1000]}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.CheckBox({"ID": "subfolders", "Text": "Subfolder per res",
                             "Checked": bool(prefs.get("subfolders", True))}),
                ui.CheckBox({"ID": "exportAudio", "Text": "Export audio",
                             "Checked": bool(prefs.get("export_audio", False))}),
                ui.CheckBox({"ID": "disableBurnin", "Text": "No Data Burn-In",
                             "Checked": bool(prefs.get("disable_burnin", False))}),
                ui.CheckBox({"ID": "exportPullSheet", "Text": "Pull sheet (CSV/JSON)",
                             "Checked": bool(prefs.get("export_pull_sheet", False))}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.CheckBox({"ID": "buildOnly", "Text": "Build timelines only (don't queue)",
                             "Checked": bool(prefs.get("build_only", False))}),
                ui.CheckBox({"ID": "startRender", "Text": "Start rendering",
                             "Checked": bool(prefs.get("start_render", False))}),
                ui.CheckBox({"ID": "dryRun", "Text": "Dry run", "Checked": False}),
            ]),
            ui.HGroup({"Weight": 0}, [
                ui.HGap(0, 1),
                ui.Button({"ID": "cancel", "Text": "Cancel"}),
                ui.Button({"ID": "go", "Text": "Create && Queue", "Default": True}),
            ]),
        ]),
    ])
    items = win.GetItems()

    items["action"].AddItem("Create render timelines")
    items["action"].AddItem("Re-submit existing render timelines")
    if prefs.get("action") == "resubmit" and found:
        items["action"].CurrentIndex = 1
    for sc in SCOPES:
        items["scope"].AddItem(SCOPE_LABELS[sc])
    if prefs.get("scope") in SCOPES:
        items["scope"].CurrentIndex = SCOPES.index(prefs["scope"])
    for m in MODES:
        items["mode"].AddItem(MODE_LABELS[m])
    if prefs.get("mode") in MODES:
        items["mode"].CurrentIndex = MODES.index(prefs["mode"])
    for pm in PAR_MODES:
        items["parMode"].AddItem(PAR_MODE_LABELS[pm])
    if prefs.get("par_mode") in PAR_MODES:
        items["parMode"].CurrentIndex = PAR_MODES.index(prefs["par_mode"])
    for isc in INPUT_SCALING_MODES:
        items["inputScaling"].AddItem(INPUT_SCALING_LABELS[isc])
    if prefs.get("input_scaling") in INPUT_SCALING_MODES:
        items["inputScaling"].CurrentIndex = INPUT_SCALING_MODES.index(prefs["input_scaling"])

    items["clipColor"].AddItem("Any Clip Color")
    for cc in RESOLVE_COLORS[1:]:
        items["clipColor"].AddItem(cc)
    items["flagColor"].AddItem("Any Flag Color")
    for fc in RESOLVE_FLAG_COLORS[1:]:
        items["flagColor"].AddItem(fc)

    values = initial_values(prefs.get("values"))
    rule = {"mode": MODES[items["mode"].CurrentIndex], "syncing": False}
    for p in EXISTING_POLICIES:
        items["existing"].AddItem(EXISTING_LABELS[p])
    if prefs.get("existing") in EXISTING_POLICIES:
        items["existing"].CurrentIndex = EXISTING_POLICIES.index(prefs["existing"])
    for nm in FILE_NAMINGS:
        items["naming"].AddItem(FILE_NAMING_LABELS[nm])
    if prefs.get("naming") in FILE_NAMINGS:
        items["naming"].CurrentIndex = FILE_NAMINGS.index(prefs["naming"])
    for p in presets:
        items["preset"].AddItem(p)
    if prefs.get("preset") in presets:
        items["preset"].CurrentIndex = presets.index(prefs["preset"])

    tree = items["tree"]
    state = {
        "result": None,
        "rows": {},
        "source": source,
        "source_name": source_name,
        "found": found,
        "raw_cache": None,
        "taken_names": {tl_name(tl) for tl in list_timelines(project)},
    }

    def _parse_track_filter():
        txt = (items["trackFilter"].Text or "").strip()
        if not txt:
            return None
        out = set()
        for tok in re.split(r"[,\s]+", txt):
            if tok.isdigit():
                out.add(int(tok))
        return out or None

    def is_resubmit():
        return items["action"].CurrentIndex == 1

    def set_header(labels, widths):
        tree.Clear()
        hdr = tree.NewItem()
        for i, text in enumerate(labels):
            hdr.Text[i] = text
        tree.SetHeaderItem(hdr)
        tree.ColumnCount = len(labels)
        for i, wdt in enumerate(widths):
            tree.ColumnWidth[i] = wdt

    def add_row(texts):
        row = tree.NewItem()
        for i, text in enumerate(texts):
            row.Text[i] = str(text)
        tree.AddTopLevelItem(row)
        return row

    def read_rule():
        mode = MODES[items["mode"].CurrentIndex]
        return mode, parse_scale_value(mode, items["value"].Text)

    def sync_slider_from_text():
        try:
            factor = parse_scale_value("factor", items["value"].Text)
            target_pos = factor_to_slider(factor)
        except ValueError:
            return
        rule["syncing"] = True
        try:
            items["factorSlider"].Value = target_pos
        finally:
            rule["syncing"] = False

    def relayout():
        recalc = getattr(win, "RecalcLayout", None)
        if callable(recalc):
            try:
                recalc()
            except Exception:
                pass

    def show_rule():
        mode = rule["mode"]
        rule["syncing"] = True
        try:
            items["value"].Text = values[mode]
        finally:
            rule["syncing"] = False
        items["rowSlider"].Hidden = is_resubmit() or mode != "factor"
        relayout()
        if mode == "factor":
            sync_slider_from_text()

    def refresh_source_cache(rescan_timelines=True):
        src = project.GetCurrentTimeline()
        prev_name = state["source_name"]
        state["source"] = src
        state["source_name"] = tl_name(src) if src is not None else ""
        if rescan_timelines:
            state["taken_names"] = {tl_name(tl) for tl in list_timelines(project)}
        if not items["baseName"].Text.strip() or items["baseName"].Text == f"{prev_name}_plates":
            items["baseName"].Text = f"{state['source_name']}_plates" if state["source_name"] else "Plates"
        if src is None:
            state["raw_cache"] = None
            return
        scope = SCOPES[items["scope"].CurrentIndex]
        cc_idx = items["clipColor"].CurrentIndex
        fc_idx = items["flagColor"].CurrentIndex
        cc = RESOLVE_COLORS[cc_idx] if cc_idx > 0 else ""
        fc = RESOLVE_FLAG_COLORS[fc_idx] if fc_idx > 0 else ""
        tf = _parse_track_filter()
        inc_tr = bool(items["includeTransitions"].Checked)
        exp_cc = bool(items["expandCompounds"].Checked)
        raw_fps = _read_tl_settings(src).get("timelineFrameRate")
        m = re.match(r"(\d+(?:\.\d+)?)", str(raw_fps or ""))
        tl_fps = float(m.group(1)) if m else None
        records, scope_lbl, skipped, _, _ = _collect_raw_clips(
            src, scope=scope, track_filter=tf, clip_color=cc, flag_color=fc,
            include_transitions=inc_tr, expand_compounds=exp_cc,
        )
        for name, why in skipped:
            print(f"  skipped '{name}': {why}")
        state["raw_cache"] = (records, scope_lbl, skipped, tl_fps)

    def fill_preview(rescan=False):
        if rescan or state["raw_cache"] is None:
            refresh_source_cache(rescan_timelines=rescan)
        set_header(["Render timeline", "Plates", "Notes"], [330, 60, 290])
        state["rows"] = {}
        if state["source"] is None or state["raw_cache"] is None:
            items["scopeLabel"].Text = "No timeline is open."
            return
        try:
            mode, value = read_rule()
        except ValueError as exc:
            items["scopeLabel"].Text = f"Rule: {exc}"
            return
        records, scope_lbl, skipped, tl_fps = state["raw_cache"]
        par_mode = PAR_MODES[items["parMode"].CurrentIndex]
        plates = _apply_rule_to_records(
            records, mode=mode, value=value,
            allow_upscale=bool(items["allowUpscale"].Checked),
            handles=int(items["handles"].Value),
            par_mode=par_mode, tl_fps=tl_fps,
        )
        if items["merge"].Checked:
            plates = merge_plate_ranges(plates)
        groups = group_by_resolution(plates)
        base = items["baseName"].Text
        taken = state["taken_names"]
        managed_names = {tl_name(tl) for tl, _ in state["found"]}
        for (w, h), group in sorted(groups.items(), key=lambda kv: (-kv[0][1], -kv[0][0])):
            name = render_timeline_name(base, w, h)
            notes = []
            native = sum(1 for p in group if p["note"] == "native")
            if native:
                notes.append(f"{native} kept native")
            if name in taken:
                notes.append("managed exists" if name in managed_names else "unmanaged exists -> _vN")
            add_row([name, len(group), ", ".join(notes)])
        text = f"Source '{state['source_name']}': {scope_lbl} -> {len(groups)} render timeline(s)"
        nonsq = sorted({str(p["par"]) for p in plates if p.get("par_float", 1.0) != 1.0})
        if nonsq:
            text += f" | Non-square PAR: {', '.join(nonsq)}"
        if skipped:
            text += f" | {len(skipped)} skipped (see console)"
        items["scopeLabel"].Text = text

    def fill_found(rescan=False):
        if rescan:
            state["found"] = find_render_timelines(project)
        set_header(["Render timeline", "Res", "Plates", "Source", "Last queued"],
                   [240, 90, 60, 150, 150])
        state["rows"] = {}
        for idx, (tl, manifest) in enumerate(state["found"]):
            w, h = manifest["resolution"]
            row = add_row([tl_name(tl), f"{w}x{h}", manifest.get("clip_count", "?"),
                           (manifest.get("source_timeline") or {}).get("name", "?"),
                           (manifest.get("last_queued_utc") or "never").replace("T", " ")])
            state["rows"][idx] = row
        items["scopeLabel"].Text = (
            f"{len(state['found'])} render timeline(s) found. Select the ones to queue again.")

    def refresh_mode(ev=None):
        resub = is_resubmit()
        for wid in ("rowBase", "rowScope", "rowFilters", "rowRule", "rowHandles",
                    "rowPar", "rowChecks", "rowExisting"):
            items[wid].Hidden = resub
        items["rowSlider"].Hidden = resub or rule["mode"] != "factor"
        items["selectAll"].Hidden = not resub
        items["buildOnly"].Enabled = not resub
        relayout()
        items["go"].Text = "Queue selected" if resub else (
            "Build timelines" if items["buildOnly"].Checked else "Create && Queue")
        if resub:
            fill_found(rescan=True)
        else:
            fill_preview(rescan=True)

    def on_mode_changed(ev):
        cur_txt = items["value"].Text.strip()
        if cur_txt:
            try:
                parse_scale_value(rule["mode"], cur_txt)
                values[rule["mode"]] = cur_txt
            except ValueError:
                pass
        rule["mode"] = MODES[items["mode"].CurrentIndex]
        show_rule()
        fill_preview(rescan=False)

    def on_slider(ev):
        if rule["syncing"] or rule["mode"] != "factor":
            return
        pos = items["factorSlider"].Value
        # Avoid overwriting user-typed fine values like 1.5 or 0.125 if slider already matches
        try:
            cur_val = parse_scale_value("factor", items["value"].Text)
            if factor_to_slider(cur_val) == pos:
                return
        except ValueError:
            pass
        rule["syncing"] = True
        try:
            items["value"].Text = slider_to_factor_text(pos)
            values["factor"] = items["value"].Text
        finally:
            rule["syncing"] = False
        fill_preview(rescan=False)

    def on_value_edited(ev):
        if rule["syncing"]:
            return
        txt = items["value"].Text.strip()
        try:
            parse_scale_value(rule["mode"], txt)
            values[rule["mode"]] = txt
        except ValueError:
            pass
        if rule["mode"] == "factor":
            sync_slider_from_text()

    def on_select_all(ev):
        for row in state["rows"].values():
            row.Selected = True

    def on_browse(ev):
        start = (items["targetDir"].Text or "").strip()
        path = fu.RequestDir(start) if start else fu.RequestDir()  # noqa: F821
        if path:
            items["targetDir"].Text = str(path)

    def on_build_only_clicked(ev):
        if not is_resubmit():
            bo = bool(items["buildOnly"].Checked)
            items["startRender"].Enabled = not bo
            items["go"].Text = "Build timelines" if bo else "Create && Queue"

    def collect_common():
        return {
            "preset": presets[items["preset"].CurrentIndex],
            "target_dir": items["targetDir"].Text.strip(),
            "subfolders": bool(items["subfolders"].Checked),
            "export_audio": bool(items["exportAudio"].Checked),
            "disable_burnin": bool(items["disableBurnin"].Checked),
            "export_pull_sheet": bool(items["exportPullSheet"].Checked),
            "naming": FILE_NAMINGS[items["naming"].CurrentIndex],
            "build_only": bool(items["buildOnly"].Checked) if not is_resubmit() else False,
            "start_render": bool(items["startRender"].Checked) and not (bool(items["buildOnly"].Checked) and not is_resubmit()),
            "dry_run": bool(items["dryRun"].Checked),
        }

    def on_go(ev):
        opts = collect_common()
        if is_resubmit():
            chosen = [state["found"][idx] for idx, row in state["rows"].items() if row.Selected]
            if not chosen:
                items["scopeLabel"].Text = "Select at least one render timeline."
                return
            opts.update({"action": "resubmit", "entries": chosen})
        else:
            try:
                mode, value = read_rule()
            except ValueError as exc:
                items["scopeLabel"].Text = f"Rule: {exc}"
                return
            if state["source"] is None:
                items["scopeLabel"].Text = "Open the timeline to take plates from first."
                return
            cc_idx = items["clipColor"].CurrentIndex
            fc_idx = items["flagColor"].CurrentIndex
            opts.update({
                "action": "create",
                "_source_timeline": state["source"],
                "base_name": items["baseName"].Text.strip() or f"{state['source_name']}_plates",
                "mode": mode, "value": value,
                "handles": int(items["handles"].Value),
                "include_transitions": bool(items["includeTransitions"].Checked),
                "expand_compounds": bool(items["expandCompounds"].Checked),
                "par_mode": PAR_MODES[items["parMode"].CurrentIndex],
                "input_scaling": INPUT_SCALING_MODES[items["inputScaling"].CurrentIndex],
                "track_filter_text": items["trackFilter"].Text.strip(),
                "track_filter": _parse_track_filter(),
                "clip_color": RESOLVE_COLORS[cc_idx] if cc_idx > 0 else "",
                "flag_color": RESOLVE_FLAG_COLORS[fc_idx] if fc_idx > 0 else "",
                "allow_upscale": bool(items["allowUpscale"].Checked),
                "copy_grades": bool(items["copyGrades"].Checked),
                "merge": bool(items["merge"].Checked),
                "scope": SCOPES[items["scope"].CurrentIndex],
                "existing": EXISTING_POLICIES[items["existing"].CurrentIndex],
            })
        state["result"] = opts
        disp.ExitLoop()

    def on_cancel(ev):
        disp.ExitLoop()

    win.On.RSPWin.Close = on_cancel
    win.On.cancel.Clicked = on_cancel
    win.On.go.Clicked = on_go
    win.On.action.CurrentIndexChanged = refresh_mode
    win.On.refresh.Clicked = lambda ev: (fill_found(rescan=True) if is_resubmit() else fill_preview(rescan=True))
    win.On.mode.CurrentIndexChanged = on_mode_changed
    win.On.factorSlider.ValueChanged = on_slider
    win.On.value.TextChanged = on_value_edited
    win.On.value.EditingFinished = lambda ev: fill_preview(rescan=False)
    win.On.baseName.EditingFinished = lambda ev: fill_preview(rescan=False)
    win.On.existing.CurrentIndexChanged = lambda ev: fill_preview(rescan=False)
    win.On.parMode.CurrentIndexChanged = lambda ev: fill_preview(rescan=False)
    win.On.handles.ValueChanged = lambda ev: fill_preview(rescan=False)
    win.On.allowUpscale.Clicked = lambda ev: fill_preview(rescan=False)
    win.On.merge.Clicked = lambda ev: fill_preview(rescan=False)
    win.On.scope.CurrentIndexChanged = lambda ev: fill_preview(rescan=True)
    win.On.includeTransitions.Clicked = lambda ev: fill_preview(rescan=True)
    win.On.trackFilter.EditingFinished = lambda ev: fill_preview(rescan=True)
    win.On.clipColor.CurrentIndexChanged = lambda ev: fill_preview(rescan=True)
    win.On.flagColor.CurrentIndexChanged = lambda ev: fill_preview(rescan=True)
    win.On.buildOnly.Clicked = on_build_only_clicked
    win.On.selectAll.Clicked = on_select_all
    win.On.browse.Clicked = on_browse

    show_rule()
    on_build_only_clicked(None)
    refresh_mode()
    win.Show()
    disp.RunLoop()
    win.Hide()

    result = state["result"]
    if result is not None and not result.get("dry_run"):
        prefs.update({k: result[k] for k in (
            "preset", "target_dir", "subfolders", "export_audio", "start_render",
            "naming", "disable_burnin", "export_pull_sheet", "build_only")})
        prefs["action"] = result["action"]
        if result["action"] == "create":
            prefs.update({k: result[k] for k in (
                "mode", "allow_upscale", "copy_grades", "merge", "existing",
                "scope", "handles", "include_transitions", "expand_compounds", "par_mode", "input_scaling")})
            prefs["track_filter"] = result.get("track_filter_text", "")
            values[result["mode"]] = str(result["value"])
            prefs["values"] = values
            prefs.pop("value", None)
        save_prefs(prefs)
    return result


class _Tee(io.TextIOBase):
    def __init__(self, target):
        self.target, self.parts = target, []

    def write(self, text):
        self.parts.append(text)
        try:
            return self.target.write(text)
        except Exception:
            return len(text)

    def flush(self):
        try:
            self.target.flush()
        except Exception:
            pass


def show_summary(headline, log_text):
    ui = fu.UIManager  # noqa: F821
    disp = bmd.UIDispatcher(ui)  # noqa: F821
    mono_family = "Consolas" if platform.system() == "Windows" else ("Menlo" if platform.system() == "Darwin" else "Monospace")
    win = disp.AddWindow({
        "ID": "RSPSummary",
        "WindowTitle": f"{TOOL_NAME} - done",
        "Geometry": [160, 160, 760, 520],
    }, [
        ui.VGroup({}, [
            ui.Label({"ID": "headline", "Text": headline, "Weight": 0,
                      "WordWrap": True, "StyleSheet": "font-weight: bold;"}),
            ui.TextEdit({"ID": "log", "ReadOnly": True, "PlainText": log_text,
                         "Font": ui.Font({"Family": mono_family, "PixelSize": 12})}),
            ui.HGroup({"Weight": 0}, [
                ui.HGap(0, 1),
                ui.Button({"ID": "ok", "Text": "OK", "Default": True}),
            ]),
        ]),
    ])
    win.On.ok.Clicked = lambda ev: disp.ExitLoop()
    win.On.RSPSummary.Close = lambda ev: disp.ExitLoop()
    win.Show()
    disp.RunLoop()
    win.Hide()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def run(project, opts):
    """Carry out what the dialog asked for. Returns the summary headline."""
    print(f"=== {TOOL_NAME} {TOOL_VERSION} ===")
    failed_builds = 0
    if opts["action"] == "create":
        create_res = run_create(project, opts)
        entries = create_res["entries"]
        failed_builds = create_res["failed_builds"]
        wanted = create_res["wanted"]
    else:
        entries = opts["entries"]
        wanted = len(entries)
        if opts["dry_run"]:
            for tl, manifest in entries:
                w, h = manifest["resolution"]
                where = (target_dir_for(opts["target_dir"], w, h, opts["subfolders"])
                         or "the preset's folder")
                print(f"  would queue '{tl_name(tl)}' at {w}x{h} -> {where}")

    if opts.get("build_only") and not opts["dry_run"]:
        return summary_headline("create", len(entries), 0, 0, None, False, failed_builds=failed_builds)

    jobs, rendering = ([], None)
    if not opts["dry_run"]:
        jobs, rendering = run_queue(project, entries, opts)
        if not opts.get("start_render"):
            rendering = None
    return summary_headline(
        opts["action"], len(entries), len(jobs),
        wanted if opts["action"] == "create" else len(entries),
        rendering, opts["dry_run"], failed_builds=failed_builds,
    )


def main():
    res = _get_resolve()
    if res is None:
        print("ERROR: unable to connect to DaVinci Resolve.")
        return
    globals()["resolve"] = res
    pm = res.GetProjectManager()
    project = pm.GetCurrentProject() if pm else None
    if project is None:
        print("ERROR: no project is open.")
        return
    opts = build_and_show_ui(project)
    if opts is None:
        print("Cancelled.")
        return
    tee = _Tee(sys.stdout)
    old_stdout, sys.stdout = sys.stdout, tee
    try:
        headline = run(project, opts)
    except Exception as exc:
        import traceback
        traceback.print_exc(file=tee)
        headline = f"Stopped by an error: {exc}"
    finally:
        sys.stdout = old_stdout
    try:
        show_summary(headline, "".join(tee.parts))
    except Exception as exc:
        print(f"(could not show the summary window: {exc})")


main()
