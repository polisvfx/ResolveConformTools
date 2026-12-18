#!/usr/bin/env python
#
# Generate All Clips Timeline PRO - part of ResolveConformTools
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
Generate All Clips Timeline PRO
Version: 3.6

Two modes.

CREATE: builds a master timeline from the selected timelines, collecting all
unique source clips, merging overlapping source ranges (with optional head/tail
pull handles), and placing them on a new timeline. Detects and marks:
- Duplicate clips (colored markers)
- Retimed clips (red markers with speed info)
- Frame holds / freeze frames
- Non-linear retimes / speed ramps (via XML analysis)
- Reversed clips (normalized to forward-playing)
- Transitions: each shot's range includes the handle frames its dissolves need

UPDATE: re-reads the source timelines and reconciles an existing All Clips
timeline against them — lengthening and shortening shots to the newest state,
appending genuinely new shots on a track of their own, and marking every shot it
touched with a timestamped changelog. The source timelines and the settings used
are stamped onto the timeline so a later run can find them again.

Update mode only touches clips whose source range actually moved. On Resolve
21.1.2 and later it TRIMS them in place, so their grade, colour versions, Fusion
comps and markers stay exactly as they are — provided the clip has room to grow
on its own track (and on its linked audio track) and plays at 100%.

A clip with no room where it stands gets room made for it, so there is still
only one version of the shot: either every later clip is shifted right to open
the gap, or the clip itself is moved up a track and trimmed there (3.3+).

Anything that can be neither trimmed nor moved falls back to an update copy
(preserving name, colour, flags, markers, and copying grades via CopyGrades)
or an in-place rebuild when there is room. Clips carrying grades, extra colour
versions, or Fusion comps that would be destroyed are skipped by default, and
dry run exists because Resolve's undo stack is not scriptable.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import re
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

# Constants
# Keep in step with the "Version:" line in the module docstring above — the repo
# convention is that the docstring is authoritative, this is what gets recorded
# into the manifest so an old timeline says which build last touched it.
TOOL_VERSION = "3.6"
PREFS_KEY = "ResolveConformTools.GenAllClipsPRO.prefs"
DEFAULT_PULL_HANDLES = 0
MIN_FRAME_DIFF = 3
MIN_PERCENT_DIFF = 3.0
# Above this speed a clip is a whip or a ramp rather than a plain speed change,
# and the percentage stops carrying information — the marker reports the source
# span instead. Measured across three real commercial conform timelines: an
# ordinary slow/fast shot lands at 200-300%, while genuine whips came back at
# 800%, 1018%, 2020%, 3066% and 4616%. 400% sits in the empty gap between them.
EXTREME_RETIME_PERCENT = 400.0
DEFAULT_CONNECTION_THRESHOLD = 25
INTER_TIMELINE_GAP = 25  # frames between source-timeline blocks in preserve-layout mode
# AppendToTimeline can place clips with a small source-frame slip relative to
# what we requested (observed: -1/0 on start, 0/-1 on end depending on whether
# the request hits a media-end clamp or an auto pre-roll handle). The post-
# processing matchers (duplicate/retime markers, clip-name import) use this
# tolerance when correlating placed timeline items back to their ClipInfo.
SLIP_TOLERANCE = 2
# Max attempts to compensate for AppendToTimeline source-frame slip before
# accepting whatever Resolve produced and logging a warning.
SLIP_RETRY_LIMIT = 2

# Diagnostics
# If XML retime expansion would grow a clip's source range by more than this
# factor, skip the expansion and keep the API range. Catches the "full length
# inclusion" case caused by Time Remap keyframes referencing the entire source.
XML_EXPANSION_MAX_GROWTH = 5.0
# In the end-of-run Range Audit, flag any clip whose final source range on the
# new timeline is >= this many times the original API-reported range.
RANGE_AUDIT_GROWTH_THRESHOLD = 2.0

TIMELINE_BLOCK_MARKER_COLORS = [
    "Blue", "Cyan", "Green", "Yellow", "Red",
    "Pink", "Purple", "Fuchsia", "Rose", "Lavender",
    "Sky", "Mint", "Lemon", "Sand", "Cocoa",
]

DUPLICATE_MARKER_COLORS = [
    "Yellow", "Green", "Cyan", "Blue", "Purple", "Pink",
    "Fuchsia", "Lavender", "Rose", "Cocoa", "Sand", "Sky", "Mint", "Lemon",
]

# Update-mode manifest. Stamped onto an All Clips timeline so a later run knows
# which source timelines it was built from and with which settings — neither is
# recoverable by looking at the output. Everything else (which clips are on the
# timeline, where, and over what source range) is deliberately NOT stored: it is
# re-scanned every run so edits made in between are respected rather than
# overwritten from a stale cache.
MANIFEST_SCHEMA = 1
MANIFEST_KEY = "RCT_AllClipsManifest"
MANIFEST_MARKER_PREFIX = "RCT_AllClipsManifest_v1:"
MANIFEST_MARKER_COLOR = "Cream"  # the one colour no other pass in this file uses
MANIFEST_MARKER_NAME = "All Clips Manifest"
MANIFEST_MAX_RUNS = 20
# The customData size limit is undocumented. A 16,000-character payload was
# verified to round-trip intact on 21.0.4.5, so this cap is conservative on
# purpose — the oldest run records are dropped first if it is ever reached.
MANIFEST_MARKER_MAX_CHARS = 8000

# customData prefix on the per-clip update marker. Carries the desired range the
# clip was last reconciled against, which is what stops a clip whose target is
# physically unreachable from being rebuilt on every run forever.
UPDATE_MARKER_PREFIX = "RCT_UPD:"
# A source range must GROW by more than this many frames before the update
# rebuilds the clip. Must stay >= SLIP_TOLERANCE so last run's own placement slip
# never reads as a change; 3 also matches MIN_FRAME_DIFF, the "difference that
# matters" threshold the retime detector already uses.
UPDATE_CHANGE_TOLERANCE = 3
# ...and by more than this many frames before a clip is SHORTENED. The two are
# deliberately asymmetric: missing frames break a pull, surplus frames do not.
# Rebuilding to remove a few frames of handle costs that clip its grade and its
# Fusion comps and leaves a gap, which is a bad trade for frames nobody minds.
# Observed in practice: an All Clips timeline built by an earlier version of this
# script carried a reversed clip with 5 frames of extra handle — real, harmless,
# and not worth a rebuild. 12 frames is about half a second at 24/25 fps, well
# clear of handle and rounding differences but far below a genuine edit change.
UPDATE_SHRINK_TOLERANCE = 12
# Free space after the last clip on a track: there is always more timeline.
FREE_SPACE_UNBOUNDED = 1 << 30
# Spare frames to reserve on each side when deciding whether a grown clip may
# also use the append helper's +/-1 widening fallback. Without it, widening
# collides with the neighbour and the append fails.
REBUILD_FIT_SLACK = 1

# Per-clip update markers. Colours are Resolve marker names; the overlap with
# DUPLICATE_MARKER_COLORS is harmless — different frame, name and customData.
UPDATE_MARKER_COLORS = {
    "extended": "Green",
    "shortened": "Yellow",
    "both": "Sand",
    "new": "Mint",
    "superseded": "Purple",
    "dropped": "Rose",
    "manual": "Fuchsia",
    "stacked": "Lavender",
}
# Fraction of the clip the update marker sits at. The duplicate pass uses 0.25
# and the retime pass 0.5, so 0.75 keeps all three apart on all but tiny clips —
# and pick_marker_frame() steps off a collision even then.
UPDATE_MARKER_FRACTION = 0.75
RUN_MARKER_PREFIX = "RCT_RUN:"
RUN_MARKER_COLOR = "Sky"
# Changelog lines kept in a clip's update marker note before the tail is folded
# into a "... (N earlier changes)" summary line.
CHANGELOG_MAX_LINES = 8
CHANGELOG_TRUNCATION_MARK = "... ("
# Marker text stays ASCII: it round-trips through the scripting bridge and back
# out through GetMarkers on every subsequent run.
CHANGELOG_SEPARATOR = " | "

# UI mode labels, and the update-source options mapped to the internal names
# run_update_workflow expects.
MODE_CREATE = "Create New Timeline"
MODE_UPDATE = "Update Existing Timeline"
# How update mode makes room for a clip that has none where it stands.
ROOM_SHIFT = "shift"   # push every later clip, on every track, to the right
ROOM_LIFT = "lift"     # move the clip itself up a track
ROOM_MODES = [
    ("Shift later clips", ROOM_SHIFT),
    ("Move the clip up a track", ROOM_LIFT),
]
SOURCE_MODES = [
    ("Recorded in timeline", "Recorded"),
    ("Current selection", "Selection"),
    ("Recorded + current selection", "Union"),
]


# ---------------------------------------------------------------------------
# Data Classes
# ---------------------------------------------------------------------------

@dataclass
class ClipInfo:
    """Source clip frame range for timeline assembly.

    All frame ranges are normalized: start_frame <= end_frame.
    Metadata fields track the original clip's editorial state.
    """
    media_pool_item: object
    start_frame: int
    end_frame: int
    timeline_inpoint: int = 0
    timeline_endpoint: int = 0
    source_track_index: int = 1
    source_timeline_name: str = ""
    source_timeline_key: str = ""
    is_reversed: bool = False
    is_retimed: bool = False
    is_frame_hold: bool = False
    is_non_linear_retime: bool = False
    retime_percentage: Optional[float] = None
    xml_source_min: Optional[int] = None
    xml_source_max: Optional[int] = None
    source_name: Optional[str] = None
    version_names: list = field(default_factory=list)
    current_version_name: Optional[str] = None
    # Populated by find_duplicate_groups after merging. None = not a duplicate.
    duplicate_set_index: Optional[int] = None
    duplicate_position: Optional[int] = None
    duplicate_set_size: Optional[int] = None
    # Raw API-reported source range, captured BEFORE XML expansion and merging.
    # Used by the end-of-run Range Audit to detect ranges that grew unexpectedly.
    api_source_start: Optional[int] = None
    api_source_end: Optional[int] = None


@dataclass
class TimelineClipData:
    """Wrapper for timeline items used in duplicate detection and marker placement."""
    clip: object
    media_pool_item: object
    start_frame: int
    name: str
    track_index: int
    retime_percentage: Optional[float] = None
    is_non_linear_retime: bool = False


@dataclass
class RetimeKeyframe:
    """A single keyframe from the FCP XML Time Remap effect."""
    when: int
    value: int


@dataclass
class PlacedClip:
    """A clip found on an existing All Clips timeline during an update scan.

    record_end is EXCLUSIVE and is computed as GetStart() + GetDuration() rather
    than from GetEnd(). Verified on 21.0.4.5 that GetEnd() is itself exclusive
    (start 90100 + duration 79 = end 90179), so the two agree — but duration is
    unambiguous by definition, so the arithmetic here does not rest on that.
    """
    item: object
    identity: str
    source_start: int          # inclusive, normalised so start <= end
    source_end: int            # inclusive
    record_start: int          # absolute timeline frame
    record_end: int            # exclusive
    track_index: int
    name: str = ""
    # Desired range this clip was last reconciled against, read back from its own
    # update marker. None when the clip has never been through an update.
    accepted_start: Optional[int] = None
    accepted_end: Optional[int] = None
    linked_item_count: int = 0


@dataclass
class ItemState:
    """Everything about a TimelineItem that survives a delete + re-append.

    Only the rebuild path needs it; an in-place trim keeps the item itself.
    Grades and Fusion comps are absent because they cannot be carried across:
    CopyGrades copies FROM a live source item, and SetCDL has no getter. Their
    presence is recorded so a clip that would lose them can be reported, and
    optionally left alone.
    """
    name: Optional[str] = None
    clip_color: Optional[str] = None
    flags: list = field(default_factory=list)
    markers: dict = field(default_factory=dict)
    enabled: Optional[bool] = None
    fusion_comp_count: int = 0
    version_names: list = field(default_factory=list)
    has_grade: bool = False
    has_effects: bool = False
    remote_version_names: list = field(default_factory=list)
    linked_item_count: int = 0
    track_index: int = 1
    record_start: int = 0
    duration: int = 0
    source_start: int = 0
    source_end: int = 0


@dataclass
class ClipDiff:
    """One reconciliation decision: what to do about one shot."""
    identity: str
    kind: str                          # unchanged|extended|shortened|both|new|dropped
    clip_info: Optional[ClipInfo] = None   # None for "dropped"
    placed: Optional[PlacedClip] = None    # None for "new"
    head_delta: int = 0                # desired_start - placed_start; <0 grows
    tail_delta: int = 0                # desired_end - placed_end;    >0 grows


# ---------------------------------------------------------------------------
# XML Retime Analysis
# ---------------------------------------------------------------------------

def _parse_fps(raw) -> Optional[float]:
    """Parse Resolve timelineFrameRate strings including '29.97 DF'."""
    if raw is None or raw == "":
        return None
    m = re.match(r"(\d+(?:\.\d+)?)", str(raw).strip())
    if not m:
        return None
    try:
        val = float(m.group(1))
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def export_timeline_to_xml(timeline) -> Optional[str]:
    """Export a timeline to FCP 7 XML in a temp file. Returns the file path or None."""
    try:
        fd, temp_path = tempfile.mkstemp(suffix=".xml", prefix="resolve_export_")
        os.close(fd)
        export_none = getattr(resolve, "EXPORT_NONE", 0)  # noqa: F821
        try:
            success = timeline.Export(temp_path, resolve.EXPORT_FCP_7_XML, export_none)  # noqa: F821
        except TypeError:
            success = timeline.Export(temp_path, resolve.EXPORT_FCP_7_XML)  # noqa: F821
        if success:
            print(f"  Exported timeline XML to: {temp_path}")
            return temp_path
        else:
            print("  Warning: XML export failed (may require Resolve Studio)")
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            return None
    except Exception as e:
        print(f"  Warning: XML export error: {e}")
        return None


def parse_time_remap_keyframes(clip_element: ET.Element) -> list[RetimeKeyframe]:
    """Extract Time Remap graphdict keyframes from a <clipitem> element."""
    keyframes = []
    for effect in clip_element.findall(".//effect"):
        name_el = effect.find("name")
        if name_el is None or name_el.text != "Time Remap":
            continue
        params = effect.findall("parameter")
        graph_params = []
        for param in params:
            pid = param.findtext("parameterid") or ""
            if pid.strip().lower() == "graphdict":
                graph_params.append(param)
        if not graph_params:
            with_kfs = [p for p in params if p.findall("keyframe")]
            if len(with_kfs) == 1:
                graph_params = with_kfs
        for param in graph_params:
            for kf in param.findall("keyframe"):
                when_el = kf.find("when")
                value_el = kf.find("value")
                if when_el is not None and value_el is not None:
                    try:
                        keyframes.append(RetimeKeyframe(
                            when=int(round(float(when_el.text))),
                            value=int(round(float(value_el.text))),
                        ))
                    except (ValueError, TypeError):
                        continue
    return keyframes


def curve_value_at(keyframes: list[RetimeKeyframe], when: float) -> float:
    """The retime curve's source frame at output frame `when`, interpolated.

    The curve is piecewise linear between keyframes and flat outside them.
    """
    points = sorted(keyframes, key=lambda kf: kf.when)
    if when <= points[0].when:
        return float(points[0].value)
    if when >= points[-1].when:
        return float(points[-1].value)
    for first, second in zip(points, points[1:]):
        if first.when <= when <= second.when:
            if second.when == first.when:
                return float(second.value)
            progress = (when - first.when) / (second.when - first.when)
            return first.value + progress * (second.value - first.value)
    return float(points[-1].value)


def compute_source_range_from_keyframes(
    keyframes: list[RetimeKeyframe],
    when_start: Optional[int] = None,
    when_end: Optional[int] = None,
) -> tuple[int, int, bool]:
    """From retime keyframes, compute (min_source_frame, max_source_frame, is_non_linear).

    is_non_linear is True if the speed varies between keyframe segments.

    `when_start`/`when_end` scope the answer to one timeline instance, and are
    the clipitem's own <in>/<out>. Resolve writes ONE curve per source clip,
    covering the whole file, and each instance is a window into it -- so
    min/max over every keyframe describes the entire media, not this shot.
    Measured across three real conform timelines: unscoped, 76 of 82 ramped
    clips came back spanning >500 source frames (their whole file), while
    scoping reproduced the API's own range exactly on 74 of 82.

    Within the window the extremes are taken over the endpoints AND every
    keyframe inside it, which is what catches an overshoot: a curve that runs
    past its out-point and reverses back turns around at an interior keyframe,
    so its furthest frame is never at either end.
    """
    if not keyframes:
        return (0, 0, False)

    if when_start is None or when_end is None:
        values = [kf.value for kf in keyframes]
        scoped = list(keyframes)
    else:
        low, high = min(when_start, when_end), max(when_start, when_end)
        values = [curve_value_at(keyframes, low), curve_value_at(keyframes, high)]
        scoped = sorted([kf for kf in keyframes if low < kf.when < high],
                        key=lambda kf: kf.when)
        values.extend(kf.value for kf in scoped)
        # Endpoints act as the segment bounds for the linearity test below.
        scoped = ([RetimeKeyframe(when=low, value=round(values[0]))]
                  + scoped
                  + [RetimeKeyframe(when=high, value=round(values[1]))])

    src_min = int(round(min(values)))
    src_max = int(round(max(values)))

    # Check for non-linear speed: compare speed ratios between consecutive segments
    is_non_linear = False
    if len(scoped) >= 3:
        speeds = []
        for i in range(len(scoped) - 1):
            dt = scoped[i + 1].when - scoped[i].when
            dv = scoped[i + 1].value - scoped[i].value
            if dt != 0:
                speeds.append(dv / dt)
        if speeds:
            ref_speed = speeds[0]
            for s in speeds[1:]:
                if abs(s - ref_speed) > 0.01:
                    is_non_linear = True
                    break

    return (src_min, src_max, is_non_linear)


def build_xml_clip_lookup(xml_path: str) -> dict[str, list[dict]]:
    """Parse FCP 7 XML and build a lookup from clip name to retime data.

    Returns: {clip_file_name: [{source_min, source_max, is_non_linear}, ...]}
    """
    lookup: dict[str, list[dict]] = {}
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
    except ET.ParseError as e:
        print(f"  Warning: XML parse error: {e}")
        return lookup

    video_tracks = root.findall(".//media/video/track")
    if video_tracks:
        clip_elements = [ci for tr in video_tracks for ci in tr.findall("clipitem")]
    else:
        audio_ids = {id(ci) for au in root.findall(".//media/audio") for ci in au.iter("clipitem")}
        clip_elements = [ci for ci in root.iter("clipitem") if id(ci) not in audio_ids]

    for clip_item in clip_elements:
        keyframes = parse_time_remap_keyframes(clip_item)
        if not keyframes:
            continue

        # Get clip name from <name> or <file><name>
        clip_name = None
        name_el = clip_item.find("name")
        if name_el is not None and name_el.text:
            clip_name = name_el.text
        if not clip_name:
            file_el = clip_item.find("file")
            if file_el is not None:
                file_name_el = file_el.find("name")
                if file_name_el is not None and file_name_el.text:
                    clip_name = file_name_el.text
        if not clip_name:
            continue

        when_start = when_end = None
        try:
            in_el, out_el = clip_item.find("in"), clip_item.find("out")
            if in_el is not None and out_el is not None:
                w_in = int(round(float(in_el.text)))
                w_out = int(round(float(out_el.text)))
                if w_in >= 0 and w_out >= 0:
                    when_start, when_end = w_in, w_out
        except (TypeError, ValueError):
            when_start = when_end = None

        src_min, src_max, is_non_linear = compute_source_range_from_keyframes(
            keyframes, when_start, when_end)
        lookup.setdefault(clip_name, []).append({
            "source_min": src_min,
            "source_max": src_max,
            "is_non_linear": is_non_linear,
        })

    return lookup


def match_xml_retime_to_clip(
    clip_name: str,
    clip_source_start: int,
    clip_source_end: int,
    xml_lookup: dict[str, list[dict]],
) -> Optional[dict]:
    """Match a Resolve timeline clip to its XML counterpart by name and overlapping range."""
    entries = xml_lookup.get(clip_name)
    if not entries:
        return None
    for entry in entries:
        # Check for overlapping source range
        if entry["source_max"] >= clip_source_start and entry["source_min"] <= clip_source_end:
            return entry
    # No overlap found — don't guess; returning a wrong entry would expand ranges incorrectly
    return None


# ---------------------------------------------------------------------------
# Sorting Functions
# ---------------------------------------------------------------------------

def sort_by_start_frame(clip_infos: list[ClipInfo]) -> None:
    clip_infos.sort(key=lambda c: c.start_frame)


def sort_by_source_name(clip_infos: list[ClipInfo]) -> None:
    clip_infos.sort(key=lambda c: (c.media_pool_item.GetName(), c.timeline_inpoint))


def sort_by_reel_name(clip_infos: list[ClipInfo]) -> None:
    def reel_key(c: ClipInfo):
        reel = c.media_pool_item.GetClipProperty("Reel Name") or ""
        name = c.media_pool_item.GetName()
        if reel:
            return (0, reel, c.timeline_inpoint)
        return (1, name, c.timeline_inpoint)
    clip_infos.sort(key=reel_key)


def sort_by_timeline_inpoint(clip_infos: list[ClipInfo]) -> None:
    clip_infos.sort(key=lambda c: c.timeline_inpoint)


SORT_METHODS = {
    "Source Name": sort_by_source_name,
    "Source Inpoint": sort_by_start_frame,
    "Inpoint on Timeline": sort_by_timeline_inpoint,
    "Reel Name": sort_by_reel_name,
    "None": lambda _: None,
}


# ---------------------------------------------------------------------------
# Clip Merging Functions
# ---------------------------------------------------------------------------

def check_overlap(a: ClipInfo, b: ClipInfo, threshold: int) -> bool:
    """Check if two normalized ClipInfos overlap within threshold."""
    return not (a.end_frame < b.start_frame - threshold or
                b.end_frame < a.start_frame - threshold)


def merge_two(a: ClipInfo, b: ClipInfo) -> ClipInfo:
    """Merge two overlapping ClipInfos into one spanning both ranges."""
    merged_min = min(a.start_frame, b.start_frame)
    merged_max = max(a.end_frame, b.end_frame)

    print(f"Merging clips with frames:")
    print(f"  A: {a.start_frame} to {a.end_frame}")
    print(f"  B: {b.start_frame} to {b.end_frame}")
    print(f"  Merged: {merged_min} to {merged_max}")

    # Merge XML source ranges if available
    xml_min = None
    xml_max = None
    if a.xml_source_min is not None and b.xml_source_min is not None:
        xml_min = min(a.xml_source_min, b.xml_source_min)
    else:
        xml_min = a.xml_source_min if a.xml_source_min is not None else b.xml_source_min
    if a.xml_source_max is not None and b.xml_source_max is not None:
        xml_max = max(a.xml_source_max, b.xml_source_max)
    else:
        xml_max = a.xml_source_max if a.xml_source_max is not None else b.xml_source_max

    # Carry the API-reported source range through the merge as the span of
    # constituent API ranges. Range Audit compares final start/end_frame to
    # this span — any growth past 1.0x means XML expansion was applied to
    # at least one constituent.
    api_min: Optional[int] = None
    api_max: Optional[int] = None
    if a.api_source_start is not None and b.api_source_start is not None:
        api_min = min(a.api_source_start, b.api_source_start)
    else:
        api_min = a.api_source_start if a.api_source_start is not None else b.api_source_start
    if a.api_source_end is not None and b.api_source_end is not None:
        api_max = max(a.api_source_end, b.api_source_end)
    else:
        api_max = a.api_source_end if a.api_source_end is not None else b.api_source_end

    # Union version names from both clips, preserving order; active version taken from a
    merged_versions: list = []
    seen_versions: set = set()
    for vname in (a.version_names or []) + (b.version_names or []):
        if vname not in seen_versions:
            merged_versions.append(vname)
            seen_versions.add(vname)

    return ClipInfo(
        media_pool_item=a.media_pool_item,
        start_frame=merged_min,
        end_frame=merged_max,
        timeline_inpoint=min(a.timeline_inpoint, b.timeline_inpoint),
        timeline_endpoint=max(a.timeline_endpoint, b.timeline_endpoint),
        source_track_index=a.source_track_index,
        source_timeline_name=a.source_timeline_name,
        is_reversed=a.is_reversed or b.is_reversed,
        is_retimed=a.is_retimed or b.is_retimed,
        is_frame_hold=a.is_frame_hold and b.is_frame_hold,
        is_non_linear_retime=a.is_non_linear_retime or b.is_non_linear_retime,
        retime_percentage=a.retime_percentage if a.retime_percentage is not None else b.retime_percentage,
        xml_source_min=xml_min,
        xml_source_max=xml_max,
        source_name=a.source_name if a.source_name is not None else b.source_name,
        version_names=merged_versions,
        current_version_name=a.current_version_name if a.current_version_name is not None else b.current_version_name,
        api_source_start=api_min,
        api_source_end=api_max,
    )


def merge_all_overlapping(clip_infos: list[ClipInfo], threshold: int) -> list[ClipInfo]:
    """Iteratively merge all overlapping clips for the same media pool item."""
    sort_by_start_frame(clip_infos)
    i = 0
    while i < len(clip_infos):
        j = i + 1
        merged = False
        while j < len(clip_infos):
            if check_overlap(clip_infos[i], clip_infos[j], threshold):
                print(f"Merging clips: {clip_infos[i].media_pool_item.GetName()}")
                clip_infos[i] = merge_two(clip_infos[i], clip_infos[j])
                clip_infos.pop(j)
                merged = True
            else:
                j += 1
        if not merged:
            i += 1
    return clip_infos


# ---------------------------------------------------------------------------
# Clip Identity
# ---------------------------------------------------------------------------

def clip_identity_key(media_pool_item, merge_by_source_file: bool) -> Optional[str]:
    """Bucket identity for a MediaPoolItem.

    Normalizes Windows drive / UNC file paths (slashes + case) while leaving
    POSIX paths case-sensitive so cross-platform test inputs behave identically.
    """
    media_id = None
    try:
        media_id = media_pool_item.GetMediaId()
    except Exception:
        media_id = None

    if merge_by_source_file:
        try:
            file_path = media_pool_item.GetClipProperty("File Path") or ""
        except Exception:
            file_path = ""
        if file_path:
            fp = str(file_path).strip().replace("\\", "/")
            is_unc = fp.startswith("//")
            while "//" in fp[2:] if is_unc else "//" in fp:
                if is_unc:
                    fp = "//" + fp[2:].replace("//", "/")
                else:
                    fp = fp.replace("//", "/")
            if is_unc or (len(fp) >= 2 and fp[1] == ":" and fp[0].isalpha()):
                fp = fp.lower()
            return f"FP:{fp}"

    return media_id or None


def _read_tl_fps(holder) -> tuple[str, Optional[float]]:
    """Read timelineFrameRate via GetSettings() (Resolve 21+), fallback GetSetting()."""
    if holder is None:
        return "", None
    raw = None
    fn = getattr(holder, "GetSettings", None)
    if callable(fn):
        try:
            s = fn()
            if isinstance(s, dict) and s.get("timelineFrameRate"):
                raw = s.get("timelineFrameRate")
        except Exception:
            raw = None
    if not raw:
        try:
            raw = holder.GetSetting("timelineFrameRate") or ""
        except Exception:
            raw = ""
    if not raw:
        return "", None
    fps_str = str(raw)
    return fps_str, _parse_fps(fps_str)


def _get_cached_clip_props(media_item, props_cache: dict) -> dict:
    """Fetch and cache clip properties per MediaPoolItem (skipEmpty when supported)."""
    if media_item is None:
        return {}
    try:
        key = media_item.GetUniqueId() or media_item.GetMediaId() or id(media_item)
    except Exception:
        key = id(media_item)
    if key in props_cache:
        return props_cache[key]
    props = {}
    getter = getattr(media_item, "GetClipProperty", None)
    if callable(getter):
        try:
            res = getter(None, {"skipEmpty": True})
            if isinstance(res, dict):
                props = res
        except TypeError:
            try:
                res = getter()
                if isinstance(res, dict):
                    props = res
            except Exception:
                props = {}
        except Exception:
            props = {}
    props_cache[key] = props
    return props


def _copy_item_attributes_and_extras(src_item, dst_item, video_only: bool = True) -> bool:
    """Copy grade, transforms, OFX/Fusion effects, fades, and ColorGroup from src to dst."""
    copied = False
    ca_fn = getattr(src_item, "CopyAttributes", None)
    if callable(ca_fn):
        try:
            copied = bool(ca_fn([dst_item], {
                "allVideoAttributes": True,
                "allAudioAttributes": not video_only,
                "clipColor": True,
                "flags": True,
                "retimeEffect": False,
            }))
        except Exception:
            copied = False
    if not copied:
        copier = getattr(src_item, "CopyGrades", None)
        if callable(copier):
            try:
                copied = bool(copier([dst_item]))
            except Exception:
                copied = False
    gf = getattr(src_item, "GetFades", None)
    sf = getattr(dst_item, "SetFades", None)
    if callable(gf) and callable(sf):
        try:
            fades = gf()
            if isinstance(fades, dict) and any((fades.get(k) or 0) > 0 for k in ("FadeIn", "FadeOut")):
                sf(fades)
        except Exception:
            pass
    gg = getattr(src_item, "GetColorGroup", None)
    ag = getattr(dst_item, "AssignToColorGroup", None)
    if callable(gg) and callable(ag):
        try:
            cg = gg()
            if cg is not None:
                ag(cg)
        except Exception:
            pass
    return copied


def _media_bounds(media_item, props_cache: Optional[dict] = None) -> tuple[int, Optional[int]]:
    """Return inclusive (media_start, media_end) from GetClipProperty."""
    media_start = 0
    media_end = None
    if media_item is None:
        return media_start, media_end
    cached = _get_cached_clip_props(media_item, props_cache) if props_cache is not None else {}
    try:
        raw_start = cached.get("Start") if cached else media_item.GetClipProperty("Start")
        if raw_start not in (None, ""):
            media_start = int(raw_start)
    except (TypeError, ValueError, Exception):
        media_start = 0
    try:
        raw_end = cached.get("End") if cached else media_item.GetClipProperty("End")
        if raw_end not in (None, ""):
            media_end = int(raw_end)
    except (TypeError, ValueError, Exception):
        media_end = None
    if media_end is None:
        try:
            raw_frames = cached.get("Frames") if cached else media_item.GetClipProperty("Frames")
            if raw_frames not in (None, "") and int(raw_frames) > 0:
                media_end = media_start + int(raw_frames) - 1
        except (TypeError, ValueError, Exception):
            media_end = None
    return media_start, media_end


# ---------------------------------------------------------------------------
# Duplicate Detection & Marking
# ---------------------------------------------------------------------------

def find_duplicate_groups(all_clip_infos: list[ClipInfo],
                          merge_by_source_file: bool = True) -> int:
    """Identify duplicate ClipInfo groups (same identity key, 2+ entries after merging)."""
    by_key: dict[str, list[ClipInfo]] = {}
    for ci in all_clip_infos:
        key = clip_identity_key(ci.media_pool_item, merge_by_source_file)
        if not key:
            continue
        by_key.setdefault(key, []).append(ci)

    set_index = 0
    for group in by_key.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda c: (c.timeline_inpoint, c.source_track_index))
        size = len(group)
        for position, ci in enumerate(group):
            ci.duplicate_set_index = set_index
            ci.duplicate_position = position
            ci.duplicate_set_size = size
        set_index += 1

    return set_index


# ---------------------------------------------------------------------------
# Transition handles
# ---------------------------------------------------------------------------
#
# A dissolve needs source frames beyond the cut. GetSourceStartFrame() and
# GetSourceEndFrame() describe the clip between its cut points only, so a shot
# collected from those alone is too short to re-conform its transitions.
#
# Measured on 21.2.0.6: GetItemListInTrack() returns each transition as an item
# of its own, GetType() == 'transition', spanning the record frames it covers,
# with GetProperty('TransitionDuration'/'TransitionAlignment'). A 66-frame
# centred Cross Dissolve over a cut at 3651 spans 3618-3684; a left-aligned one
# ends exactly on the cut. The handle a clip needs is read from that geometry,
# so every alignment works the same way:
#
#   head = cut_in  - transition_start   (transition covering the clip's in point)
#   tail = transition_end - cut_out     (transition covering its out point)

def is_transition_item(item) -> bool:
    getter = getattr(item, "GetType", None)
    if not callable(getter):
        return False
    try:
        return getter() == "transition"
    except Exception:
        return False


def track_transitions(items) -> list:
    """[(record_start, record_end_exclusive), ...] of the transitions on a track."""
    spans = []
    for item in items or []:
        if item is None or not is_transition_item(item):
            continue
        try:
            start = int(item.GetStart())
            spans.append((start, start + int(item.GetDuration())))
        except Exception:
            continue
    return spans


def transition_handle_need(record_start: int, record_end: int,
                           transitions: list) -> tuple:
    """(head, tail) record frames a clip must reach past its cut points.

    `record_end` is exclusive. A transition covers the in point when it starts
    before it and has not ended before it (a left-aligned one ends exactly on
    it); it covers the out point when it starts on or before it and runs past
    it (a right-aligned one starts exactly on it).
    """
    head = tail = 0
    for start, end in transitions:
        if start < record_start <= end:
            head = max(head, record_start - start)
        if start <= record_end < end:
            tail = max(tail, end - record_end)
    return head, tail


def record_to_source_frames(frames: int, speed_percent) -> int:
    """Record frames of handle as source frames, at the clip's speed."""
    if frames <= 0:
        return 0
    try:
        speed = abs(float(speed_percent))
    except (TypeError, ValueError):
        speed = 100.0
    if speed <= 0:
        return 0
    # Ceiling division: a partial source frame of handle is still needed.
    return int(-(-(frames * speed) // 100.0))


def get_all_timeline_clips(timeline) -> list[TimelineClipData]:
    """Extract all video clips from all tracks of a timeline."""
    clip_list = []
    if not timeline:
        return clip_list

    tracks_count = timeline.GetTrackCount("video")
    print(f"Found {tracks_count} video tracks")

    for track_index in range(1, tracks_count + 1):
        clips = timeline.GetItemListInTrack("video", track_index)
        if not clips:
            print(f"No clips found in track {track_index}")
            continue

        print(f"Track {track_index}: Found {len(clips)} clips")
        for clip_index, clip in enumerate(clips):
            try:
                media_pool_item = clip.GetMediaPoolItem()
            except Exception:
                media_pool_item = None

            if media_pool_item:
                file_path = media_pool_item.GetClipProperty("File Path") or "N/A"
                clip_name = clip.GetName()
                print(f"Clip {clip_index + 1} on track {track_index}: {clip_name}")
                print(f"  File Path: {file_path}")
                clip_list.append(TimelineClipData(
                    clip=clip,
                    media_pool_item=media_pool_item,
                    start_frame=clip.GetStart(),
                    name=clip_name,
                    track_index=track_index,
                ))
            else:
                print(f"Clip {clip_index + 1} on track {track_index} has no media pool item")

    print(f"Total clips found: {len(clip_list)}")
    return clip_list


# ---------------------------------------------------------------------------
# Retime Detection
# ---------------------------------------------------------------------------

def check_retime_properties(clip: TimelineClipData) -> tuple[bool, Optional[float], bool]:
    """Ask Resolve for the clip's speed directly (TimelineItem.GetSpeed, 21.1+).

    Returns: (is_retimed, retime_percentage, is_non_linear)

    Measured on 21.2.0.6: GetSpeed() answers {'Percentage': 100.0} for a plain
    clip and reads back 50, 200 and 0 (freeze) after SetSpeed — the same
    source-over-timeline convention is_clip_retimed() uses. It is exact, so any
    speed other than 100% counts, with no frame threshold.

    Before 21.1 there was no way to read the speed: this used to try
    GetClipProperty("Speed"), which TimelineItem does not have, and never fired.
    GetProperty("Speed") still returns False on 21.2. A speed ramp is not
    distinguishable here; the XML pass is what flags those.
    """
    speed = item_speed_percent(clip.clip)
    if speed is not None and abs(speed - 100.0) > 0.01:
        print(f"Detected retimed clip via GetSpeed: {clip.name} at {speed:g}%")
        return (True, speed, False)
    return (False, None, False)


def is_clip_retimed(clip: TimelineClipData,
                    speed_pct: Optional[float] = None,
                    clip_fps: Optional[float] = None,
                    timeline_fps: Optional[float] = None) -> tuple[bool, Optional[float], bool]:
    """Comprehensive retime detection: GetSpeed() first, duration ratio fallback.

    Returns: (is_retimed, retime_percentage, is_non_linear)
    """
    if not clip or not clip.clip:
        print("Warning: Invalid clip object in is_clip_retimed")
        return (False, None, False)

    # Check frame hold (source_duration == 0) before trusting GetSpeed() == 100%
    try:
        timeline_duration = clip.clip.GetEnd() - clip.clip.GetStart()
        source_duration = clip.clip.GetSourceEndFrame() - clip.clip.GetSourceStartFrame()
        have_durs = True
    except Exception:
        timeline_duration = 0
        source_duration = None
        have_durs = False

    if have_durs and source_duration == 0:
        print(f"Warning: Source duration is {source_duration} for clip: {clip.name} (likely frame hold)")
        return (True, 0.0, False)

    # Prefer TimelineItem.GetSpeed() (Resolve 21.1+) when available: exact and
    # immune to mixed-FPS source-vs-timeline duration ratios.
    if speed_pct is None:
        speed_pct = item_speed_percent(clip.clip)
    if speed_pct is not None:
        if abs(speed_pct - 100.0) > 0.01:
            print(f"Detected retimed clip via GetSpeed: {clip.name} at {speed_pct:g}%")
            return (True, speed_pct, False)
        return (False, None, False)

    # Pre-21.1 fallback: compare timeline duration against source duration.
    if not have_durs:
        print(f"Warning: Could not calculate durations for clip: {clip.name}")
        return (False, None, False)
    if timeline_duration <= 0:
        print(f"Warning: Timeline duration is {timeline_duration} for clip: {clip.name}")
        return (False, None, False)

    abs_source = abs(source_duration)
    if clip_fps and timeline_fps and clip_fps > 0 and timeline_fps > 0:
        abs_source = abs_source * (timeline_fps / clip_fps)
    frame_diff = abs(timeline_duration - abs_source)
    retime_percentage = (abs_source / timeline_duration) * 100
    percent_diff = abs(retime_percentage - 100)

    if frame_diff > MIN_FRAME_DIFF and percent_diff > MIN_PERCENT_DIFF:
        print(f"Detected retimed clip: {clip.name} with speed: {retime_percentage:.1f}%")
        return (True, retime_percentage, False)

    return (False, None, False)


# ---------------------------------------------------------------------------
# API Helper
# ---------------------------------------------------------------------------

def sanitize_for_api(clip_info: ClipInfo) -> dict:
    """Create a clean dict with only API-recognized fields for AppendToTimeline.

    AppendToTimeline's endFrame is EXCLUSIVE: requesting endFrame=E places source
    frames start..E-1. ClipInfo ranges are inclusive (they come from a source
    clip's GetSourceStartFrame/GetSourceEndFrame, where the last frame is
    included), so the request has to be end + 1.

    Measured on 21.0.4.5 against a 158-frame clip:

        bare append, whole clip          duration 158   (ground truth)
        startFrame=0, endFrame=157       duration 157   one frame short
        startFrame=0, endFrame=158       duration 158   correct
        startFrame=10, endFrame=19       duration 9     covers 10..18
        startFrame=10, endFrame=10       REFUSED        zero-length

    Without the +1 every generated clip lost the last frame of its range, and a
    frame hold - where start == end - asked for a zero-length clip, which Resolve
    refuses outright, so freeze frames silently never appeared on the timeline.
    """
    return {
        "mediaPoolItem": clip_info.media_pool_item,
        "startFrame": clip_info.start_frame,
        "endFrame": clip_info.end_frame + 1,
    }


# ---------------------------------------------------------------------------
# Timeline Resolution
# ---------------------------------------------------------------------------

def get_timeline_for_media_pool_item(media_pool_item):
    """Return the Timeline a timeline-type MediaPoolItem points at, or None.

    MediaPoolItem.GetTimeline() arrived in DaVinci Resolve 21.0.4 and resolves the
    item exactly, with no dependence on timeline names being unique. Older builds
    resolve the unknown attribute to None instead of raising AttributeError, so
    probe with getattr + callable() and let the caller fall back to a name lookup.

    The 21.0.4 docs label the return type "TimelineItem" while the prose says
    "timeline object". Verified on 21.0.4.5: it is a real Timeline — GetTrackCount
    and GetItemListInTrack work, GetLeftOffset and GetSourceStartFrame are absent.
    The duck-type check keeps that verification honest: anything that does not
    behave like a Timeline falls through to the name lookup, so a future API
    surprise degrades to the old behaviour instead of crashing.
    """
    getter = getattr(media_pool_item, "GetTimeline", None)
    if not callable(getter):
        return None
    try:
        timeline = getter()
    except Exception:
        return None
    if timeline is None:
        return None
    if not callable(getattr(timeline, "GetTrackCount", None)):
        return None
    return timeline


# ---------------------------------------------------------------------------
# Update Manifest
# ---------------------------------------------------------------------------

def utc_now_iso() -> str:
    """Current UTC time as 2026-08-06T12:22:33Z — the manifest's machine clock."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_settings_record(*, connection_threshold, merge_by_source_file,
                          video_only, allow_disabled_clips, use_xml_retime,
                          import_clip_names, mark_duplicates,
                          mark_retimed_clips,
                          preserve_track_layout=False,
                          pull_handles=0) -> dict:
    """The generation settings a manifest records."""
    return {
        "connection_threshold": max(0, int(connection_threshold)),
        "merge_by_source_file": merge_by_source_file,
        "video_only": video_only,
        "allow_disabled_clips": allow_disabled_clips,
        "use_xml_retime": use_xml_retime,
        "import_clip_names": import_clip_names,
        "mark_duplicates": mark_duplicates,
        "mark_retimed_clips": mark_retimed_clips,
        "preserve_track_layout": preserve_track_layout,
        "pull_handles": max(0, int(pull_handles or 0)),
    }


def build_manifest(timeline_uid, timeline_name, sources, settings, now_iso,
                   tool_version) -> dict:
    """A fresh manifest for an All Clips timeline.

    `sources` is [{"uid": ..., "name": ...}] for the timelines it was built from;
    the uid is exact and survives renames, the name is the only thing a human can
    act on once a uid stops resolving. `settings` is the generation settings that
    shaped the merged ranges — re-running with a different connection threshold
    reshapes nearly every clip, so the previous value has to be recoverable.
    """
    return {
        "schema": MANIFEST_SCHEMA,
        "tool": "Generate All Clips Timeline PRO",
        "tool_version": tool_version,
        "timeline_uid": timeline_uid or "",
        "timeline_name": timeline_name or "",
        "created_utc": now_iso,
        "last_run_utc": now_iso,
        "run_counter": 0,
        "adopted": False,
        "sources": list(sources or []),
        "settings": dict(settings or {}),
        "runs": [],
    }


def manifest_add_run(manifest: dict, run_record: dict,
                     max_runs: int = MANIFEST_MAX_RUNS) -> dict:
    """Append a run record, bump the counters, cap the history. Returns a copy."""
    updated = dict(manifest)
    runs = list(manifest.get("runs") or [])
    runs.append(dict(run_record))
    if max_runs >= 0:
        runs = runs[-max_runs:] if max_runs else []
    updated["runs"] = runs
    updated["run_counter"] = run_record.get("n", manifest.get("run_counter", 0) + 1)
    if run_record.get("utc"):
        updated["last_run_utc"] = run_record["utc"]
    return updated


def encode_manifest(manifest: dict) -> str:
    """Compact, key-sorted JSON so the same manifest always encodes identically."""
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"))


def decode_manifest(text) -> Optional[dict]:
    """Parse a manifest payload, with or without the marker prefix.

    Returns None for anything unusable — absent, junk, not an object, or written
    by a schema this build does not understand. A newer schema is reported loudly
    rather than half-read, because acting on a manifest we only partly understand
    is how an update deletes the wrong clips.
    """
    if not text:
        return None
    if isinstance(text, dict):
        # GetThirdPartyMetadata can hand back {key: value} instead of the value.
        text = text.get(MANIFEST_KEY) or ""
    if not isinstance(text, str):
        return None
    payload = text.strip()
    if payload.startswith(MANIFEST_MARKER_PREFIX):
        payload = payload[len(MANIFEST_MARKER_PREFIX):]
    if not payload:
        return None
    try:
        data = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    schema = data.get("schema")
    if schema != MANIFEST_SCHEMA:
        if schema is not None:
            print(f"  NOTE: ignoring manifest with unsupported schema {schema!r} "
                  f"(this build understands {MANIFEST_SCHEMA}).")
        return None
    return data


def trim_manifest_for_marker(manifest: dict,
                             max_chars: int = MANIFEST_MARKER_MAX_CHARS) -> dict:
    """Drop the oldest run records until the encoded manifest fits `max_chars`.

    Never drops sources or settings — those are the parts that cannot be
    re-derived. If it still does not fit with no runs left, the manifest is
    returned as-is and the caller writes what it can.
    """
    trimmed = dict(manifest)
    runs = list(manifest.get("runs") or [])
    while runs and len(MANIFEST_MARKER_PREFIX) + len(
            encode_manifest({**trimmed, "runs": runs})) > max_chars:
        runs = runs[1:]
    trimmed["runs"] = runs
    return trimmed


def normalised_markers(obj) -> dict:
    """GetMarkers() as {int frame: info}. Resolve returns float keys (96.0)."""
    getter = getattr(obj, "GetMarkers", None)
    if not callable(getter):
        return {}
    try:
        raw = getter()
    except Exception:
        return {}
    if not raw:
        return {}
    markers = {}
    try:
        for frame, info in raw.items():
            try:
                markers[int(frame)] = info
            except (TypeError, ValueError):
                continue
    except AttributeError:
        return {}
    return markers


def first_free_frame(existing_frames, preferred: int,
                     lower: Optional[int] = None,
                     upper: Optional[int] = None) -> int:
    """First frame free of `existing_frames` at or after `preferred`.

    Falls back to searching backwards towards `lower` when the forward range is
    exhausted. Returns -1 when every frame in [lower, upper] is taken. Resolve
    permits only one marker per frame, so any code adding a marker near a
    fraction of a clip has to be able to step off a collision.
    """
    taken = {int(f) for f in existing_frames}
    if upper is None:
        upper = preferred + len(taken) + 1
    start = preferred if lower is None else max(preferred, lower)
    for frame in range(start, upper + 1):
        if frame not in taken:
            return frame
    if lower is not None:
        for frame in range(min(preferred, upper), lower - 1, -1):
            if frame not in taken:
                return frame
    return -1


def find_manifest_marker_frame(markers: dict) -> Optional[int]:
    """Frame of the manifest marker in a normalised markers dict, or None.

    Scans for the customData prefix rather than using GetMarkerByCustomData,
    which matches the whole string exactly and so cannot find a payload whose
    tail changes on every run.
    """
    for frame in sorted(markers):
        info = markers[frame] or {}
        custom = info.get("customData") or ""
        if isinstance(custom, str) and custom.startswith(MANIFEST_MARKER_PREFIX):
            return frame
    return None


def read_manifest(timeline) -> tuple:
    """Read the manifest off a timeline. Returns (manifest, source) where source is
    "metadata", "marker", or "none", preferring the fresher run_counter/timestamp.
    """
    meta_manifest = None
    getter = getattr(timeline, "GetMediaPoolItem", None)
    if callable(getter):
        try:
            mpi = getter()
        except Exception:
            mpi = None
        if mpi is not None:
            reader = getattr(mpi, "GetThirdPartyMetadata", None)
            if callable(reader):
                try:
                    raw = reader(MANIFEST_KEY)
                except Exception:
                    raw = None
                meta_manifest = decode_manifest(raw)

    marker_manifest = None
    markers = normalised_markers(timeline)
    frame = find_manifest_marker_frame(markers)
    if frame is not None:
        marker_manifest = decode_manifest((markers[frame] or {}).get("customData"))

    if meta_manifest is not None and marker_manifest is not None:
        meta_key = (int(meta_manifest.get("run_counter") or 0),
                    str(meta_manifest.get("last_run_utc") or ""))
        mark_key = (int(marker_manifest.get("run_counter") or 0),
                    str(marker_manifest.get("last_run_utc") or ""))
        if mark_key > meta_key:
            return marker_manifest, "marker"
        return meta_manifest, "metadata"
    if meta_manifest is not None:
        return meta_manifest, "metadata"
    if marker_manifest is not None:
        return marker_manifest, "marker"
    return None, "none"


def write_manifest(timeline, manifest: dict) -> dict:
    """Write the manifest to both stores. Returns {"metadata": ok, "marker": ok}."""
    result = {"metadata": False, "marker": False}
    encoded = encode_manifest(manifest)

    getter = getattr(timeline, "GetMediaPoolItem", None)
    if callable(getter):
        try:
            mpi = getter()
        except Exception:
            mpi = None
        if mpi is not None:
            writer = getattr(mpi, "SetThirdPartyMetadata", None)
            if callable(writer):
                wrote = False
                try:
                    wrote = bool(writer({MANIFEST_KEY: encoded}))
                except TypeError:
                    wrote = False
                except Exception:
                    wrote = False
                if not wrote:
                    try:
                        wrote = bool(writer(MANIFEST_KEY, encoded))
                    except Exception:
                        wrote = False
                result["metadata"] = wrote

    markers = normalised_markers(timeline)
    existing = find_manifest_marker_frame(markers)

    trimmed = trim_manifest_for_marker(manifest)
    dropped = len(manifest.get("runs") or []) - len(trimmed.get("runs") or [])
    if dropped > 0:
        print(f"  NOTE: manifest marker trimmed by {dropped} old run record(s) "
              f"to stay under {MANIFEST_MARKER_MAX_CHARS} characters.")

    note = (f"Managed by Generate All Clips Timeline PRO.\n"
            f"Run {manifest.get('run_counter', 0)} - "
            f"{manifest.get('last_run_utc', '')}\n"
            f"Sources: "
            + ", ".join(s.get("name", "?") for s in manifest.get("sources") or []))
    payload_str = MANIFEST_MARKER_PREFIX + encode_manifest(trimmed)

    # Write-before-delete on a temporary free frame (or direct write if no old marker),
    # then relocate back to existing frame 0 if needed so an AddMarker failure never
    # wipes out the old badge.
    marker_added = False
    if existing is None:
        frame = first_free_frame(markers, 0, lower=0)
        if frame < 0:
            print("  WARNING: no free frame for the manifest marker.")
            return result
        try:
            marker_added = bool(timeline.AddMarker(
                frame, MANIFEST_MARKER_COLOR, MANIFEST_MARKER_NAME,
                note, 1, payload_str,
            ))
        except Exception:
            marker_added = False
    else:
        staging = first_free_frame(markers, existing + 1, lower=0)
        if staging >= 0:
            try:
                staged_ok = bool(timeline.AddMarker(
                    staging, MANIFEST_MARKER_COLOR, MANIFEST_MARKER_NAME,
                    note, 1, payload_str,
                ))
            except Exception:
                staged_ok = False
            if staged_ok:
                try:
                    timeline.DeleteMarkerAtFrame(existing)
                except Exception:
                    pass
                try:
                    moved_ok = bool(timeline.AddMarker(
                        existing, MANIFEST_MARKER_COLOR, MANIFEST_MARKER_NAME,
                        note, 1, payload_str,
                    ))
                except Exception:
                    moved_ok = False
                if moved_ok:
                    try:
                        timeline.DeleteMarkerAtFrame(staging)
                    except Exception:
                        pass
                marker_added = True
        if not marker_added:
            try:
                timeline.DeleteMarkerAtFrame(existing)
            except Exception:
                pass
            try:
                marker_added = bool(timeline.AddMarker(
                    existing, MANIFEST_MARKER_COLOR, MANIFEST_MARKER_NAME,
                    note, 1, payload_str,
                ))
            except Exception:
                marker_added = False
    result["marker"] = marker_added

    if not result["metadata"] and not result["marker"]:
        print("  WARNING: could not persist the manifest — this timeline will "
              "not be recognised as an All Clips timeline on the next run.")
    return result


# ---------------------------------------------------------------------------
# Source Timeline Resolution
# ---------------------------------------------------------------------------

def resolve_source_timelines(media_pool, selection_method: str,
                             project_timelines: dict, progress_cb=None,
                             skip_managed: bool = False) -> list:
    """Resolve the user's Media Pool selection into [(name, Timeline), ...]."""

    def _p(stage: str, current: int = 0, total: int = 0) -> None:
        if progress_cb is not None:
            progress_cb(stage, current, total)

    # Get selected clips
    selected_clips = []
    if selection_method == "Current Bin":
        selected_bin = media_pool.GetCurrentFolder()
        if selected_bin:
            bin_clips = selected_bin.GetClipList()
            if bin_clips:
                selected_clips = bin_clips
    elif selection_method == "Current Selection":
        sel_clips = media_pool.GetSelectedClips()
        if sel_clips:
            selected_clips = sel_clips
    else:
        print("Unknown selection method.")
        return []

    if not selected_clips:
        print("No clips selected or found in bin. Please select clips or timelines.")
        return []

    print("Processing selected clips...")

    resolved = []
    total_selected = len(selected_clips)
    _p("Resolving timelines...", 0, total_selected)

    for sel_idx, media_pool_item in enumerate(selected_clips, start=1):
        if media_pool_item is None:
            continue

        clip_type = ""
        try:
            clip_type = media_pool_item.GetClipProperty("Type")
        except Exception:
            pass

        if clip_type != "Timeline":
            print(f"Skipping non-timeline item: {media_pool_item.GetName()}")
            _p(f"Skipping non-timeline item ({sel_idx}/{total_selected})",
               sel_idx, total_selected)
            continue

        timeline_name = media_pool_item.GetName()
        _p(f"Resolving: {timeline_name} ({sel_idx}/{total_selected})",
           sel_idx, total_selected)

        curr_timeline = get_timeline_for_media_pool_item(media_pool_item)
        if curr_timeline is None:
            curr_timeline = project_timelines.get(timeline_name)
        if not curr_timeline:
            print(f"Timeline not found in project: {timeline_name}")
            continue

        if skip_managed and selection_method == "Current Bin":
            existing_manifest, _src = read_manifest(curr_timeline)
            if existing_manifest is not None:
                print(f"  Skipping managed All Clips timeline in Current Bin mode: '{timeline_name}'")
                continue

        resolved.append((timeline_name, curr_timeline))

    return resolved


# ---------------------------------------------------------------------------
# Clip Collection
# ---------------------------------------------------------------------------

def _same_timeline(a, b) -> bool:
    """True if two Resolve Timeline handles refer to the same timeline."""
    if a is None or b is None:
        return False
    if a is b:
        return True
    for obj in (a, b):
        if getattr(obj, "GetUniqueId", None) is None:
            break
    else:
        try:
            uid_a = a.GetUniqueId() or ""
            uid_b = b.GetUniqueId() or ""
            if uid_a and uid_b:
                return uid_a == uid_b
        except Exception:
            pass
    try:
        name_a = a.GetName() or ""
        name_b = b.GetName() or ""
        return bool(name_a and name_a == name_b)
    except Exception:
        return False


def collect_desired_clips(
    source_timelines: list,
    *,
    connection_threshold: int,
    allow_disabled_clips: bool,
    mark_duplicates: bool,
    mark_retimed_clips: bool,
    use_xml_retime: bool,
    import_clip_names: bool,
    preserve_track_layout: bool,
    merge_by_source_file: bool,
    sorting_method: str,
    pull_handles: int = 0,
    expand_compounds: bool = True,
    project=None,
    progress_cb=None,
) -> tuple:
    """Walk the source timelines and produce the desired clip set."""

    connection_threshold = max(0, int(connection_threshold))
    handles_amt = max(0, int(pull_handles or 0))
    props_cache: dict = {}

    def _expand_item(item, idx, trs, visited_cc, outer_window=None):
        if not expand_compounds:
            yield (idx, item, trs, outer_window)
            return
        cc_fn = getattr(item, "GetCompoundClip", None)
        if not callable(cc_fn):
            yield (idx, item, trs, outer_window)
            return
        try:
            cc = cc_fn()
        except Exception:
            cc = None
        if cc is None:
            yield (idx, item, trs, outer_window)
            return
        try:
            cc_uid = cc.GetUniqueId()
        except Exception:
            cc_uid = None
        if cc_uid and cc_uid in visited_cc:
            return
        next_visited = (visited_cc | {cc_uid}) if cc_uid else visited_cc
        try:
            cc_start_frame = int(cc.GetStartFrame() or 0)
        except Exception:
            cc_start_frame = 0
        try:
            cs = item.GetSourceStartFrame()
            ce = item.GetSourceEndFrame()
        except Exception:
            cs = ce = None
        if cs is None or ce is None:
            return
        win_lo = cc_start_frame + min(int(cs), int(ce))
        win_hi = cc_start_frame + max(int(cs), int(ce))
        if outer_window is not None:
            win_lo = max(win_lo, outer_window[0])
            win_hi = min(win_hi, outer_window[1])
        try:
            cc_tracks = int(cc.GetTrackCount("video") or 0)
        except Exception:
            cc_tracks = 0
        for ct in range(1, cc_tracks + 1):
            if not allow_disabled_clips:
                try:
                    if cc.GetIsTrackEnabled("video", ct) is False:
                        continue
                except Exception:
                    pass
            try:
                ct_items = cc.GetItemListInTrack("video", ct) or []
            except Exception:
                ct_items = []
            ct_trs = track_transitions(ct_items)
            for cidx, citem in enumerate(ct_items):
                if citem is None or is_transition_item(citem):
                    continue
                yield from _expand_item(citem, cidx, ct_trs, next_visited, (win_lo, win_hi))

    def _p(stage: str, current: int = 0, total: int = 0) -> None:
        if progress_cb is not None:
            progress_cb(stage, current, total)

    clips: dict[str, list[ClipInfo]] = {}
    total_selected = len(source_timelines)
    _p("Reading clips...", 0, total_selected)

    orig_timeline = None
    switched_timeline = False
    if project is not None and not allow_disabled_clips:
        try:
            orig_timeline = project.GetCurrentTimeline()
        except Exception:
            orig_timeline = None

    try:
        for sel_idx, (timeline_name, curr_timeline) in enumerate(source_timelines, start=1):
            print(f"Processing timeline: {timeline_name}")
            _p(f"Reading: {timeline_name} ({sel_idx}/{total_selected})",
               sel_idx, total_selected)

            tl_uid = ""
            _ug = getattr(curr_timeline, "GetUniqueId", None)
            if callable(_ug):
                try:
                    tl_uid = _ug() or ""
                except Exception:
                    tl_uid = ""
            tl_key = tl_uid or f"idx:{sel_idx}"

            xml_lookup = {}
            xml_temp_path = None
            try:
                if use_xml_retime:
                    xml_temp_path = export_timeline_to_xml(curr_timeline)
                    if xml_temp_path:
                        xml_lookup = build_xml_clip_lookup(xml_temp_path)
                        print(f"  XML lookup built with {len(xml_lookup)} clip entries")

                # Measured on DaVinci Resolve 21.2.0.6: GetIsTrackEnabled()
                # returns False for every track on any timeline that is not
                # currently active in the project. Activate non-current source
                # timelines while reading track state and restore afterward.
                can_query_track_enabled = True
                if not allow_disabled_clips and project is not None:
                    try:
                        cur_tl = project.GetCurrentTimeline()
                    except Exception:
                        cur_tl = None
                    if not _same_timeline(cur_tl, curr_timeline):
                        try:
                            if project.SetCurrentTimeline(curr_timeline):
                                switched_timeline = True
                            else:
                                can_query_track_enabled = False
                        except Exception:
                            can_query_track_enabled = False

                num_tracks = curr_timeline.GetTrackCount("video")
                for track_idx in range(1, num_tracks + 1):
                    if not allow_disabled_clips and can_query_track_enabled:
                        track_enabled = True
                        _te = getattr(curr_timeline, "GetIsTrackEnabled", None)
                        if callable(_te):
                            try:
                                if _te("video", track_idx) is False:
                                    track_enabled = False
                            except Exception:
                                pass
                        if not track_enabled:
                            print(f"  Skipping disabled video track {track_idx}")
                            continue

                    track_items = curr_timeline.GetItemListInTrack("video", track_idx)
                    if not track_items:
                        print(f"No items in track {track_idx}")
                        continue
                    transitions = track_transitions(track_items)
                    if transitions:
                        print(f"  Track {track_idx}: {len(transitions)} transition(s); "
                              f"their handles are added to the shots they join")

                    expanded_entries = []
                    for raw_item_index, raw_track_item in enumerate(track_items):
                        if raw_track_item is None:
                            print(f"Track item #{raw_item_index + 1} is nil")
                            continue
                        if is_transition_item(raw_track_item):
                            continue
                        _raw_type_fn = getattr(raw_track_item, "GetType", None)
                        if callable(_raw_type_fn):
                            try:
                                if str(_raw_type_fn() or "").lower() == "generator":
                                    continue
                            except Exception:
                                pass
                        expanded_entries.extend(
                            _expand_item(raw_track_item, raw_item_index, transitions, set())
                        )

                    for item_index, track_item, item_transitions, outer_window in expanded_entries:
                        _ti_type_fn = getattr(track_item, "GetType", None)
                        if callable(_ti_type_fn):
                            try:
                                if str(_ti_type_fn() or "").lower() == "generator":
                                    continue
                            except Exception:
                                pass

                        item_name = "Unknown"
                        try:
                            item_name = track_item.GetName()
                        except Exception:
                            pass
                        print(f"Processing item #{item_index + 1}: {item_name}")

                        is_enabled = True
                        try:
                            is_enabled = track_item.GetClipEnabled()
                        except Exception:
                            pass

                        if not allow_disabled_clips and not is_enabled:
                            print(f"  Skipping disabled clip: {item_name}")
                            continue

                        try:
                            media_item = track_item.GetMediaPoolItem()
                        except Exception:
                            media_item = None
                        if not media_item:
                            print(f"  Could not retrieve media item for clip: {item_name}")
                            continue

                        try:
                            media_id = media_item.GetMediaId()
                        except Exception:
                            media_id = None
                        if not media_id:
                            print(f"  Could not retrieve media ID for clip: {item_name}")
                            continue

                        try:
                            raw_start = track_item.GetSourceStartFrame()
                            raw_end = track_item.GetSourceEndFrame()
                        except Exception:
                            print(f"  Could not retrieve frame range for clip: {item_name}")
                            continue

                        if raw_start is None or raw_end is None:
                            print(f"  Could not retrieve frame range for clip: {item_name}")
                            continue

                        if outer_window is not None:
                            try:
                                it_rec_s = int(track_item.GetStart())
                                it_rec_e = int(track_item.GetEnd())
                            except Exception:
                                it_rec_s = it_rec_e = None
                            if it_rec_s is not None and it_rec_e is not None:
                                if it_rec_e <= outer_window[0] or it_rec_s >= outer_window[1]:
                                    continue
                                clip_s = max(it_rec_s, outer_window[0]) - it_rec_s
                                clip_e = it_rec_e - min(it_rec_e, outer_window[1])
                                if raw_start <= raw_end:
                                    raw_start += clip_s
                                    raw_end -= clip_e
                                else:
                                    raw_start -= clip_s
                                    raw_end += clip_e

                        media_start, media_end = _media_bounds(media_item, props_cache=props_cache)
                        item_speed = item_speed_percent(track_item)
                        try:
                            item_duration = int(track_item.GetDuration())
                        except Exception:
                            item_duration = None
                        _cached_mp = _get_cached_clip_props(media_item, props_cache)
                        try:
                            clip_type_prop = str(_cached_mp.get("Type") if _cached_mp else (media_item.GetClipProperty("Type") or ""))
                        except Exception:
                            clip_type_prop = ""
                        is_still_clip = clip_type_prop.strip().lower() == "still"

                        raw_source_duration = abs(raw_end - raw_start)
                        if is_still_clip:
                            is_frame_hold = False
                        else:
                            is_frame_hold = (
                                raw_source_duration == 0
                                or (item_speed is not None and abs(item_speed) < 0.01)
                                or (raw_source_duration == 1
                                    and item_duration is not None and item_duration > 2)
                            )

                        if is_frame_hold:
                            print(f"  FOUND FRAME HOLD CLIP: {item_name}")
                            print(f"  Source frames (raw): {raw_start} to {raw_end}")

                        is_reversed = raw_start > raw_end
                        if is_reversed:
                            print(f"  FOUND REVERSED CLIP: {item_name}")
                            print(f"  Source frames (raw): {raw_start} to {raw_end}")

                        norm_start = min(raw_start, raw_end)
                        norm_end = max(raw_start, raw_end)

                        if (not is_frame_hold and not is_reversed
                                and (item_speed is None or abs(item_speed - 100.0) < 0.01)
                                and item_duration is not None
                                and norm_end - norm_start + 1 - item_duration == 1):
                            norm_end -= 1

                        api_source_start = norm_start
                        api_source_end = norm_end

                        is_retimed = False
                        is_non_linear = False
                        retime_pct = None
                        xml_min = None
                        xml_max = None

                        if is_frame_hold:
                            is_retimed = True
                            retime_pct = 0.0
                            print(f"  Frame hold marked as retimed (0% speed)")
                        elif mark_retimed_clips:
                            temp_clip = TimelineClipData(
                                clip=track_item,
                                media_pool_item=media_item,
                                name=item_name,
                                start_frame=track_item.GetStart(),
                                track_index=track_idx,
                            )
                            is_retimed, retime_pct, is_non_linear = is_clip_retimed(
                                temp_clip, speed_pct=item_speed)
                            if is_retimed:
                                print(f"  FOUND RETIMED CLIP: {item_name}")
                                if retime_pct is not None:
                                    print(f"  Speed: {retime_pct}%")
                                if is_non_linear:
                                    print(f"  Non-linear retime (speed curve) detected")

                        if use_xml_retime and xml_lookup:
                            xml_data = match_xml_retime_to_clip(
                                item_name, norm_start, norm_end, xml_lookup,
                            )
                            if xml_data:
                                xml_min = xml_data["source_min"]
                                xml_max = xml_data["source_max"]
                                is_non_lin = xml_data["is_non_linear"]
                                print(f"  XML matched: keyframe range {xml_min}-{xml_max}, "
                                      f"non_linear={is_non_lin}")
                                if is_non_lin:
                                    is_non_linear = True
                                    is_retimed = True
                                if not is_frame_hold:
                                    proposed_start = max(media_start, min(norm_start, xml_min))
                                    proposed_end = max(norm_end, xml_max)
                                    if media_end is not None:
                                        proposed_end = min(proposed_end, media_end)
                                    proposed_end = max(proposed_end, proposed_start)
                                    old_duration = max(1, norm_end - norm_start + 1)
                                    new_duration = max(1, proposed_end - proposed_start + 1)
                                    growth = new_duration / old_duration
                                    if (proposed_start, proposed_end) == (norm_start, norm_end):
                                        pass
                                    elif growth > XML_EXPANSION_MAX_GROWTH:
                                        print(f"  XML EXPANSION SKIPPED: would grow "
                                              f"{old_duration}f -> {new_duration}f "
                                              f"({growth:.1f}x, cap is "
                                              f"{XML_EXPANSION_MAX_GROWTH:.0f}x). "
                                              f"Keeping API range {norm_start}-{norm_end}.")
                                    else:
                                        added = new_duration - old_duration
                                        print(f"  XML EXPANDED range: "
                                              f"{norm_start}-{norm_end} ({old_duration}f) -> "
                                              f"{proposed_start}-{proposed_end} "
                                              f"({new_duration}f, +{added}f, {growth:.2f}x)")
                                        norm_start = proposed_start
                                        norm_end = proposed_end

                        if item_transitions and not is_frame_hold:
                            try:
                                rec_start = int(track_item.GetStart())
                                rec_end = rec_start + int(track_item.GetDuration())
                            except Exception:
                                rec_start = rec_end = None
                            if rec_start is not None:
                                head_rec, tail_rec = transition_handle_need(
                                    rec_start, rec_end, item_transitions)
                                if head_rec or tail_rec:
                                    speed = item_speed
                                    if speed is None:
                                        speed = retime_pct if (is_retimed and retime_pct) else 100.0
                                    head_src = record_to_source_frames(head_rec, speed)
                                    tail_src = record_to_source_frames(tail_rec, speed)
                                    before = (norm_start, norm_end)
                                    if is_reversed:
                                        wanted = (norm_start - tail_src, norm_end + head_src)
                                    else:
                                        wanted = (norm_start - head_src, norm_end + tail_src)
                                    norm_start = max(media_start, wanted[0])
                                    norm_end = wanted[1]
                                    if media_end is not None:
                                        norm_end = min(norm_end, media_end)
                                    norm_end = max(norm_end, norm_start)
                                    note = ""
                                    if (norm_start, norm_end) != wanted:
                                        note = (" (clamped at the media's edge - the "
                                                "transition will be short of frames)")
                                    print(f"  TRANSITION HANDLES: head +{head_rec}f, "
                                          f"tail +{tail_rec}f on the timeline -> source "
                                          f"{before[0]}-{before[1]} -> "
                                          f"{norm_start}-{norm_end}{note}")

                        if handles_amt > 0 and not is_frame_hold and not is_still_clip:
                            norm_start = max(media_start, norm_start - handles_amt)
                            norm_end = norm_end + handles_amt
                            if media_end is not None:
                                norm_end = min(norm_end, media_end)
                            norm_end = max(norm_end, norm_start)

                        source_clip_name: Optional[str] = None
                        version_names_list: list = []
                        current_version_name: Optional[str] = None
                        if import_clip_names:
                            try:
                                source_clip_name = track_item.GetName()
                            except Exception:
                                pass
                            try:
                                vlist = track_item.GetVersionNameList(0)
                                if vlist:
                                    version_names_list = list(vlist)
                            except Exception:
                                pass
                            try:
                                try:
                                    cur_ver = track_item.GetCurrentVersion()
                                except TypeError:
                                    cur_ver = track_item.GetCurrentVersion(0)
                                if isinstance(cur_ver, dict):
                                    current_version_name = cur_ver.get("versionName")
                                elif isinstance(cur_ver, str):
                                    current_version_name = cur_ver
                            except Exception:
                                pass

                        try:
                            track_item_endpoint = track_item.GetEnd()
                        except Exception:
                            track_item_endpoint = track_item.GetStart() + 1

                        clip_info = ClipInfo(
                            media_pool_item=media_item,
                            start_frame=norm_start,
                            end_frame=norm_end,
                            timeline_inpoint=track_item.GetStart(),
                            timeline_endpoint=track_item_endpoint,
                            source_track_index=track_idx,
                            source_timeline_name=timeline_name,
                            source_timeline_key=tl_key,
                            is_reversed=is_reversed,
                            is_retimed=is_retimed,
                            is_frame_hold=is_frame_hold,
                            is_non_linear_retime=is_non_linear,
                            retime_percentage=retime_pct,
                            xml_source_min=xml_min,
                            xml_source_max=xml_max,
                            source_name=source_clip_name,
                            version_names=version_names_list,
                            current_version_name=current_version_name,
                            api_source_start=api_source_start,
                            api_source_end=api_source_end,
                        )
                        identity_key = clip_identity_key(media_item, merge_by_source_file) or media_id
                        clips_key = (f"{tl_key}|{identity_key}_T{track_idx}"
                                     if preserve_track_layout else identity_key)
                        clips.setdefault(clips_key, []).append(clip_info)
                        print(f"  Added clip to processing list: {item_name} "
                              f"(Start: {norm_start}, End: {norm_end}, Track: {track_idx})")
            finally:
                if xml_temp_path:
                    try:
                        os.unlink(xml_temp_path)
                        print(f"  Cleaned up temp XML: {xml_temp_path}")
                    except OSError:
                        pass
    finally:
        if switched_timeline and project is not None and orig_timeline is not None:
            try:
                project.SetCurrentTimeline(orig_timeline)
            except Exception:
                pass

    if not clips:
        print("No valid clips found to process.")
        return [], [], 0

    path_to_buckets: dict[str, list[tuple[str, ClipInfo]]] = {}
    for bucket_key, bucket_clips in clips.items():
        for ci in bucket_clips:
            try:
                fp = ci.media_pool_item.GetClipProperty("File Path") or ""
            except Exception:
                fp = ""
            if not fp:
                continue
            norm_fp = (clip_identity_key(ci.media_pool_item, True) or fp)
            path_to_buckets.setdefault(norm_fp, []).append((bucket_key, ci))

    cross_bucket = []
    for fp, entries in path_to_buckets.items():
        distinct_keys = {bk for bk, _ in entries}
        if len(distinct_keys) > 1:
            cross_bucket.append((fp, entries, distinct_keys))

    if cross_bucket and not merge_by_source_file:
        print("")
        print(f"=== Pre-Merge Warning: {len(cross_bucket)} source file(s) "
              f"appear under multiple MediaPoolItems ===")
        print("(These won't merge across buckets — different MediaIds, often "
              "sub-clip vs full clip or the same file imported twice. Enable "
              "'Merge clips by source file path' to merge them.)")
        for fp, entries, distinct_keys in cross_bucket:
            print(f"  File: {fp}")
            print(f"  -> {len(distinct_keys)} distinct bucket(s):")
            for bk, ci in entries:
                try:
                    mid = ci.media_pool_item.GetMediaId() or "?"
                except Exception:
                    mid = "?"
                print(f"       bucket='{bk}'  MediaPoolItem='{ci.media_pool_item.GetName()}'  "
                      f"MediaId={mid}  range={ci.start_frame}-{ci.end_frame}  "
                      f"(from '{ci.source_timeline_name}')")
        print("")

    # Canonicalize MediaPoolItem per logical identity across all buckets (including
    # across tracks in preserve_track_layout mode) so every copy uses the widest source item.
    if merge_by_source_file:
        def _item_frames(item) -> int:
            try:
                val = item.GetClipProperty("Frames")
                return int(val) if val else 0
            except (ValueError, TypeError, Exception):
                return 0

        by_identity: dict[str, list[ClipInfo]] = {}
        for bucket_clips in clips.values():
            for ci in bucket_clips:
                ik = clip_identity_key(ci.media_pool_item, True)
                if ik:
                    by_identity.setdefault(ik, []).append(ci)

        canonicalized_buckets = 0
        for _ik, id_clips in by_identity.items():
            distinct_items: dict = {}
            for ci in id_clips:
                try:
                    mid = ci.media_pool_item.GetMediaId() or ""
                except Exception:
                    mid = ""
                key = mid or f"id:{id(ci.media_pool_item)}"
                if key not in distinct_items:
                    distinct_items[key] = ci.media_pool_item
            if len(distinct_items) <= 1:
                continue
            canonical = max(distinct_items.values(), key=_item_frames)
            canonical_name = canonical.GetName()
            canonical_frames = _item_frames(canonical)
            try:
                canonical_path = canonical.GetClipProperty("File Path") or ""
            except Exception:
                canonical_path = ""
            print(f"INFO: Merging {len(distinct_items)} MediaPoolItems for "
                  f"'{canonical_path or canonical_name}'. Canonical: "
                  f"{canonical_name} ({canonical_frames}f)")
            for ci in id_clips:
                ci.media_pool_item = canonical
            canonicalized_buckets += 1
        if canonicalized_buckets:
            print(f"=== File-Path Merge: canonicalized {canonicalized_buckets} "
                  f"identity group(s) across multiple MediaPoolItems ===")
            print("")

    _p("Merging overlapping ranges...", 0, 0)
    for media_id in clips:
        clips[media_id] = merge_all_overlapping(clips[media_id], connection_threshold)

    print("Merged Clips — creating flat list for sorting...")

    all_clip_infos: list[ClipInfo] = []
    for clip_infos in clips.values():
        all_clip_infos.extend(clip_infos)

    timeline_markers: list[dict] = []
    if preserve_track_layout:
        timeline_order: list[str] = []
        seen_tl: set = set()
        tl_display_name: dict[str, str] = {}
        for ci in all_clip_infos:
            tkey = ci.source_timeline_key or ci.source_timeline_name or "__unknown__"
            if tkey not in seen_tl:
                timeline_order.append(tkey)
                seen_tl.add(tkey)
                tl_display_name[tkey] = ci.source_timeline_name or "__unknown__"

        by_timeline: dict[str, list[ClipInfo]] = {tkey: [] for tkey in timeline_order}
        for ci in all_clip_infos:
            tkey = ci.source_timeline_key or ci.source_timeline_name or "__unknown__"
            by_timeline[tkey].append(ci)

        rebuilt: list[ClipInfo] = []
        covered_ranges: dict[str, list[tuple[int, int]]] = {}
        output_cursor = 0

        for tl_idx, tkey in enumerate(timeline_order):
            group = by_timeline[tkey]
            tname = tl_display_name[tkey]
            if not group:
                continue

            min_ip = min(ci.timeline_inpoint for ci in group)
            for ci in group:
                endpoint = ci.timeline_endpoint or (ci.timeline_inpoint + 1)
                ci.timeline_inpoint -= min_ip
                ci.timeline_endpoint = endpoint - min_ip

            regroup: dict[str, list[ClipInfo]] = {}
            for ci in group:
                ik = clip_identity_key(ci.media_pool_item, merge_by_source_file) or ci.media_pool_item.GetMediaId()
                key = f"{ik}_T{ci.source_track_index}"
                regroup.setdefault(key, []).append(ci)
            merged_group: list[ClipInfo] = []
            for subgroup in regroup.values():
                merged_group.extend(merge_all_overlapping(subgroup, connection_threshold))

            unique_group: list[ClipInfo] = []
            for ci in merged_group:
                ik = clip_identity_key(ci.media_pool_item, merge_by_source_file) or ci.media_pool_item.GetMediaId()
                already = any(ps <= ci.start_frame and pe >= ci.end_frame
                              for ps, pe in covered_ranges.get(ik, ()))
                if not already:
                    unique_group.append(ci)
                    covered_ranges.setdefault(ik, []).append((ci.start_frame, ci.end_frame))
                else:
                    print(f"  Skipping '{ci.media_pool_item.GetName()}' "
                          f"({ci.start_frame}-{ci.end_frame}, already covered by earlier timeline)")

            color = TIMELINE_BLOCK_MARKER_COLORS[tl_idx % len(TIMELINE_BLOCK_MARKER_COLORS)]
            timeline_markers.append({
                "frame": output_cursor,
                "name": tname,
                "color": color,
            })

            if not unique_group:
                print(f"Timeline '{tname}': no unique clips — marker only at frame {output_cursor}")
                output_cursor += 1
                continue

            block_end = max(
                max(ci.timeline_endpoint or (ci.timeline_inpoint + 1),
                    ci.timeline_inpoint + max(1, ci.end_frame - ci.start_frame + 1))
                for ci in unique_group
            )

            for ci in unique_group:
                endpoint = ci.timeline_endpoint or (ci.timeline_inpoint + 1)
                ci.timeline_inpoint += output_cursor
                ci.timeline_endpoint = endpoint + output_cursor
                rebuilt.append(ci)

            output_cursor += block_end + INTER_TIMELINE_GAP
            print(f"Timeline '{tname}': {len(unique_group)} unique clips, "
                  f"block_end={block_end}, next_cursor={output_cursor}")

        all_clip_infos = rebuilt
        print(f"After per-timeline processing: {len(all_clip_infos)} unique clip entries")

    if mark_duplicates:
        _p("Detecting duplicates...", 0, 0)
        dup_set_count = find_duplicate_groups(all_clip_infos, merge_by_source_file=merge_by_source_file)
        print(f"Detected {dup_set_count} duplicate set(s) across {len(all_clip_infos)} clips")
    else:
        dup_set_count = 0

    if preserve_track_layout and sorting_method != "None":
        print(f"Preserve Source Track Layout is on — overriding sort '{sorting_method}' to 'None'")
        sorting_method = "None"

    print(f"Sorting using method: {sorting_method}")
    sort_fn = SORT_METHODS.get(sorting_method)
    if sort_fn:
        sort_fn(all_clip_infos)
    else:
        print(f"Unknown sorting method '{sorting_method}', using default (Source Name)")
        sort_by_source_name(all_clip_infos)

    return all_clip_infos, timeline_markers, dup_set_count


# ---------------------------------------------------------------------------
# Append Helper
# ---------------------------------------------------------------------------

def placed_source_range(item) -> tuple:
    """(source_start, source_end_EXCLUSIVE) of a clip AppendToTimeline just placed.

    Derived from GetDuration() because GetSourceEndFrame() changed convention
    between builds. On 21.0.4.5 a clip placed from an explicit range echoed back
    the exclusive endFrame that was requested; on 21.2.0.6 the same request
    (endFrame=201) reports the INCLUSIVE last frame, 200. The slip check
    compared that against the exclusive request, so on 21.2 every clip read as
    one frame short, was retried and ended up widened by a frame. A placed clip
    is never retimed, so start + duration is the exclusive end on every build.
    """
    try:
        start = item.GetSourceStartFrame()
        duration = item.GetDuration()
    except Exception:
        return None, None
    if start is None or duration is None:
        return None, None
    return int(start), int(start) + int(duration)


def with_linked(item) -> list:
    """`item` plus everything linked to it, for DeleteClips."""
    return [item] + linked_others(item)


def _pick_video_item(placed_items) -> object:
    """Select the video item from AppendToTimeline's return list."""
    for it in placed_items:
        getter = getattr(it, "GetTrackTypeAndIndex", None)
        if callable(getter):
            try:
                tr = getter()
                if tr and str(tr[0]).lower() == "video":
                    return it
            except Exception:
                pass
    return placed_items[0]


def append_clip_with_slip_compensation(
    media_pool,
    timeline,
    clip_info: ClipInfo,
    *,
    video_only: bool,
    track_index: Optional[int] = None,
    record_frame: Optional[int] = None,
    timeline_fps: Optional[float] = None,
    allow_widening: bool = True,
) -> tuple:
    """Append one ClipInfo, compensating for AppendToTimeline source-frame slip."""
    mpi = clip_info.media_pool_item
    clip_name = mpi.GetName()
    media_start, media_end = _media_bounds(mpi)

    try:
        _clip_fps_raw = mpi.GetClipProperty("FPS")
        _clip_fps_val = float(_clip_fps_raw) if _clip_fps_raw not in (None, "") else None
    except (TypeError, ValueError, Exception):
        _clip_fps_val = None
    if (timeline_fps is not None and _clip_fps_val is not None
            and abs(timeline_fps - _clip_fps_val) > 0.01):
        print(
            f"  WARN: FPS mismatch on '{clip_name}' "
            f"(clip={_clip_fps_val}, timeline={timeline_fps})"
        )

    api_dict = sanitize_for_api(clip_info)
    if video_only:
        api_dict["mediaType"] = 1  # 1 = video, 2 = audio
    if track_index is not None:
        api_dict["trackIndex"] = track_index
    if record_frame is not None:
        api_dict["recordFrame"] = record_frame

    target_start = api_dict["startFrame"]
    target_end = api_dict["endFrame"]

    try:
        placed_items = media_pool.AppendToTimeline([api_dict])
    except Exception:
        print(f"  ERROR: Failed to add clip: {clip_name}")
        print(f"  Frame range attempted: {api_dict['startFrame']} to {api_dict['endFrame']}")
        return None, "error", None, None

    if record_frame is not None and placed_items:
        print(f"  Placed on track {track_index} at frame {record_frame}")

    def _delete_placed_and_linked(items_list, primary_item):
        to_del = list(items_list)
        for ln in with_linked(primary_item):
            if all(ln is not existing for existing in to_del):
                to_del.append(ln)
        return timeline.DeleteClips(to_del, False)

    last_item = None
    retry_count = 0
    while placed_items and retry_count <= SLIP_RETRY_LIMIT:
        placed = _pick_video_item(placed_items)
        last_item = placed
        actual_start, actual_end = placed_source_range(placed)
        if actual_start is None or actual_end is None:
            break
        start_delta = actual_start - target_start
        end_delta = actual_end - target_end
        if start_delta == 0 and end_delta == 0:
            return (placed, "corrected" if retry_count > 0 else "exact",
                    actual_start, actual_end)
        if retry_count >= SLIP_RETRY_LIMIT:
            if not allow_widening:
                print(
                    f"  WARN: '{clip_name}' slip unfixable (target "
                    f"{target_start}-{target_end}, placed "
                    f"{actual_start}-{actual_end}); no room to widen here"
                )
                return placed, "unfixed", actual_start, actual_end
            wide_start = max(media_start, target_start - 1)
            wide_end = target_end + 1
            if media_end is not None:
                wide_end = min(wide_end, media_end + 1)
            if wide_end <= wide_start:
                return placed, "unfixed", actual_start, actual_end
            try:
                _delete_placed_and_linked(placed_items, placed)
            except Exception:
                print(
                    f"  ERROR: '{clip_name}' slip unfixable and DeleteClips "
                    f"failed before widening; clip left at "
                    f"{actual_start}-{actual_end} "
                    f"(target {target_start}-{target_end})"
                )
                return placed, "unfixed", actual_start, actual_end
            api_dict["startFrame"] = wide_start
            api_dict["endFrame"] = wide_end
            if record_frame is not None and wide_start < target_start:
                api_dict["recordFrame"] = record_frame - (target_start - wide_start)
            try:
                wide_items = media_pool.AppendToTimeline([api_dict])
            except Exception:
                print(
                    f"  ERROR: '{clip_name}' widening append raised; clip is "
                    f"no longer on the timeline (target "
                    f"{target_start}-{target_end})"
                )
                return None, "unfixed", None, None
            covers = False
            w_start = w_end = None
            wide_item = None
            if wide_items:
                wide_item = _pick_video_item(wide_items)
                w_start, w_end = placed_source_range(wide_item)
                if w_start is not None and w_end is not None:
                    covers = (w_start <= target_start and w_end >= target_end)
            if covers:
                print(
                    f"  WARN: '{clip_name}' slip unfixable "
                    f"(target {target_start}-{target_end}); "
                    f"widened to {w_start}-{w_end} — "
                    f"target frames preserved with handles"
                )
                return wide_item, "widened", w_start, w_end
            print(
                f"  ERROR: '{clip_name}' slip unfixable; "
                f"widened to {w_start}-{w_end} but target "
                f"{target_start}-{target_end} NOT covered "
                f"(frames missing)"
            )
            return wide_item, "unfixed", w_start, w_end

        next_start = max(media_start, api_dict["startFrame"] - start_delta)
        next_end = api_dict["endFrame"] - end_delta
        if media_end is not None:
            next_end = min(next_end, media_end + 1)
        if next_end <= next_start:
            return placed, "unfixed", actual_start, actual_end

        try:
            _delete_placed_and_linked(placed_items, placed)
        except Exception:
            print(
                f"  ERROR: '{clip_name}' DeleteClips failed during "
                f"retry; leaving slipped clip at "
                f"{actual_start}-{actual_end} "
                f"(target {target_start}-{target_end})"
            )
            return placed, "unfixed", actual_start, actual_end
        api_dict["startFrame"] = next_start
        api_dict["endFrame"] = next_end
        try:
            placed_items = media_pool.AppendToTimeline([api_dict])
        except Exception:
            print(
                f"  ERROR: '{clip_name}' retry append raised; clip is no "
                f"longer on the timeline (target {target_start}-{target_end})"
            )
            return None, "unfixed", None, None
        if not placed_items:
            print(
                f"  ERROR: '{clip_name}' retry append returned empty; clip is "
                f"no longer on the timeline (attempted {next_start}-{next_end})"
            )
            return None, "unfixed", None, None
        last_item = None
        retry_count += 1

    return last_item, "unknown", None, None


# ---------------------------------------------------------------------------
# Marker Text
# ---------------------------------------------------------------------------

def build_duplicate_marker_text(clip_info: ClipInfo) -> tuple:
    """(color, name, note) for a duplicate-set marker."""
    set_idx = clip_info.duplicate_set_index
    color = DUPLICATE_MARKER_COLORS[set_idx % len(DUPLICATE_MARKER_COLORS)]
    marker_text = (f"Dup Set #{set_idx + 1} "
                   f"({clip_info.duplicate_position + 1}/{clip_info.duplicate_set_size})")
    return color, marker_text, "Duplicate clip detected"


def build_retime_marker_text(clip_info: ClipInfo) -> tuple:
    """(name, note) for a retime marker. The colour is always Red."""
    pct = clip_info.retime_percentage
    if clip_info.is_frame_hold:
        marker_text = "Frame Hold"
        marker_note = ("Source clip used a frame hold (freeze frame). "
                       "Manual check recommended.")
    elif clip_info.is_non_linear_retime:
        marker_text = "Non-Linear Retime"
        marker_note = ("Speed curve/ramp detected. Source range may not "
                       "cover all frames used. Manual check recommended.")
        if clip_info.is_reversed:
            marker_note += " (originally reversed)"
    elif pct is not None and abs(pct) >= EXTREME_RETIME_PERCENT:
        span = clip_info.end_frame - clip_info.start_frame + 1
        marker_text = "Extreme Retime"
        marker_note = (
            f"Whip or speed ramp - check by hand. {span} source frames "
            f"({clip_info.start_frame}-{clip_info.end_frame}) played over "
            f"roughly {max(1, round(span * 100 / abs(pct)))} "
            f"timeline frames."
        )
        if clip_info.is_reversed:
            marker_note += " (originally reversed)"
    else:
        speed_str = f"{pct:.1f}" if pct is not None else "Unknown"
        marker_text = "Retimed Clip"
        marker_note = f"Manual check recommended. Speed: {speed_str}%"
        if clip_info.is_reversed:
            marker_note += " (originally reversed)"
    return marker_text, marker_note


# ---------------------------------------------------------------------------
# Update Diff
# ---------------------------------------------------------------------------

def read_accepted_range(markers: dict) -> tuple:
    """(accepted_start, accepted_end) from a clip's own update marker.

    Returns (None, None) when the clip has never been through an update. If more
    than one update marker survives, the highest run number wins.
    """
    best_run = None
    best = (None, None)
    for frame in sorted(markers):
        info = markers[frame] or {}
        custom = info.get("customData") or ""
        if not isinstance(custom, str) or not custom.startswith(UPDATE_MARKER_PREFIX):
            continue
        try:
            data = json.loads(custom[len(UPDATE_MARKER_PREFIX):])
        except (ValueError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        start, end = data.get("ds"), data.get("de")
        if not isinstance(start, int) or not isinstance(end, int):
            continue
        run = data.get("run")
        run = run if isinstance(run, int) else -1
        if best_run is None or run >= best_run:
            best_run = run
            best = (start, end)
    return best


def diff_ranges(desired_ranges: list, placed_ranges: list) -> tuple:
    """Greedy maximum-overlap matching between two lists of inclusive ranges.

    Returns (pairs, unmatched_desired, unmatched_placed) where pairs is
    [(desired_index, placed_index), ...].

    Merging legitimately leaves several disjoint ranges for one source file, so
    both sides are lists. Pairing them by index breaks the moment one range is
    deleted or a new one lands in the middle, hence the overlap match. Ties are
    broken by total endpoint distance and then by index, so the result is
    deterministic for a given input.
    """
    candidates = []
    for di, (d_start, d_end) in enumerate(desired_ranges):
        for pi, (p_start, p_end) in enumerate(placed_ranges):
            overlap = min(d_end, p_end) - max(d_start, p_start) + 1
            if overlap <= 0:
                continue
            distance = abs(d_start - p_start) + abs(d_end - p_end)
            candidates.append((-overlap, distance, di, pi))
    candidates.sort()

    pairs = []
    used_desired = set()
    used_placed = set()
    for _overlap, _distance, di, pi in candidates:
        if di in used_desired or pi in used_placed:
            continue
        used_desired.add(di)
        used_placed.add(pi)
        pairs.append((di, pi))
    pairs.sort()

    unmatched_desired = [i for i in range(len(desired_ranges)) if i not in used_desired]
    unmatched_placed = [i for i in range(len(placed_ranges)) if i not in used_placed]
    return pairs, unmatched_desired, unmatched_placed


def classify_change(desired: tuple, placed: tuple, accepted=None,
                    tolerance: int = UPDATE_CHANGE_TOLERANCE,
                    shrink_tolerance: int = UPDATE_SHRINK_TOLERANCE) -> str:
    """'unchanged' | 'extended' | 'shortened' | 'both' for one matched pair.

    Each end is tested against a threshold chosen by DIRECTION, not by size:
    growth beyond `tolerance` counts, shrink only beyond `shrink_tolerance`.
    Missing frames break a pull; surplus frames are just handle, and rebuilding
    to remove them costs the clip its grade for nothing.

    That asymmetry also hardens the anti-churn guarantee. The append helper's
    widening fallback can place a clip WIDER than requested, which reads as a
    shrink on both ends — now measured against the larger threshold, so a
    widened clip stays unchanged by an even wider margin.

    `accepted` is the desired range this clip was last reconciled against, and is
    compared with the tight tolerance because it asks a different question: has
    the target itself moved? When it has not, the clip is unchanged no matter
    where it actually landed — the escape hatch for a target that is physically
    unreachable (media clamp, unfixable slip, sub-clip range limit), which would
    otherwise be retried forever.
    """
    desired_start, desired_end = desired
    if accepted is not None:
        accepted_start, accepted_end = accepted
        if (accepted_start is not None and accepted_end is not None
                and abs(desired_start - accepted_start) <= tolerance
                and abs(desired_end - accepted_end) <= tolerance):
            return "unchanged"

    placed_start, placed_end = placed
    head_delta = desired_start - placed_start
    tail_delta = desired_end - placed_end

    # head_delta < 0 reaches further back (growth); > 0 pulls the head in.
    # tail_delta > 0 reaches further on (growth); < 0 pulls the tail in.
    head_grows = head_delta < 0 and -head_delta > tolerance
    head_shrinks = head_delta > 0 and head_delta > shrink_tolerance
    tail_grows = tail_delta > 0 and tail_delta > tolerance
    tail_shrinks = tail_delta < 0 and -tail_delta > shrink_tolerance

    grows = head_grows or tail_grows
    shrinks = head_shrinks or tail_shrinks

    if not grows and not shrinks:
        return "unchanged"
    if grows and shrinks:
        return "both"
    return "extended" if grows else "shortened"


def plan_rebuild_placement(record_start: int, old_src: tuple,
                           new_src: tuple) -> tuple:
    """(new_record, new_duration, head_need, tail_need) for a rebuilt clip.

    Anchored on the source frame, not the record frame: every source frame the
    clip keeps stays at the same timeline position. A head trim therefore opens
    the gap at the head instead of sliding the whole clip left, so anything the
    user lined up against it on another track stays lined up.
    """
    old_start, old_end = old_src
    new_start, new_end = new_src
    old_duration = max(1, old_end - old_start + 1)
    new_duration = max(1, new_end - new_start + 1)
    new_record = record_start + (new_start - old_start)
    head_need = max(0, record_start - new_record)
    tail_need = max(0, (new_record + new_duration) - (record_start + old_duration))
    return new_record, new_duration, head_need, tail_need


def compute_free_space(bounds: list, index: int, timeline_start: int = 0) -> tuple:
    """(free_before, free_after) around bounds[index] on a single track.

    `bounds` is [(start, end_exclusive), ...] for one track, sorted by start.
    The last clip on a track has unbounded room after it.
    """
    start, end = bounds[index]
    if index == 0:
        free_before = max(0, start - timeline_start)
    else:
        free_before = max(0, start - bounds[index - 1][1])
    if index >= len(bounds) - 1:
        free_after = FREE_SPACE_UNBOUNDED
    else:
        free_after = max(0, bounds[index + 1][0] - end)
    return free_before, free_after


def fits_in_place(free_before: int, free_after: int, head_need: int,
                  tail_need: int, slack: int = 0) -> bool:
    """Whether a rebuilt clip's growth fits the gaps around it.

    Head and tail are independent: a clip can grow left into a gap while having
    no room at all on the right. Call once with slack=0 to ask "does it fit",
    then again with slack=REBUILD_FIT_SLACK to ask "and may it also widen".
    Widening pushes out both ends at once, so it needs a spare frame on each
    side even when only one end grew.
    """
    return (head_need + slack <= free_before
            and tail_need + slack <= free_after)


# ---------------------------------------------------------------------------
# In-place trim (Resolve 21.1.2+)
# ---------------------------------------------------------------------------
#
# Resolve 21.1.2 added TimelineItem.Get/SetLeftOffset and Get/SetRightOffset.
# Measured on 21.2.0.6 (tests/live_trim_probe.py, tests/README.md):
#
#   - GetLeftOffset() is the head handle and GetRightOffset() the tail handle, in
#     TIMELINE frames. At 100% speed they equal source frames; on a 50% clip ten
#     offset frames are five source frames; on a freeze frame they are garbage.
#   - SetLeftOffset moves the record start and leaves the end; SetRightOffset
#     moves the end and leaves the start. Nothing ripples.
#   - Asking for more handle than the media has, or for a zero-length clip,
#     returns False and leaves the clip as it was.
#   - Extending into a neighbour returns True AND OVERWRITES THE NEIGHBOUR. The
#     free-space check before the call is the only thing preventing that.
#   - The grade, every colour version and the Fusion comps survive, as do the
#     clip's own markers (they are keyed in source frames).
#   - updateLinkedItems=True trims linked audio identically.

def item_uid(item) -> Optional[str]:
    getter = getattr(item, "GetUniqueId", None)
    if not callable(getter):
        return None
    try:
        return getter() or None
    except Exception:
        return None


def linked_others(item) -> list:
    """The items linked to `item`, not counting `item` itself.

    Whether GetLinkedItems() lists the item itself is not consistent: 21.2.0.6
    returns only the others (a video clip with one audio channel answered with
    one item, the audio). Counting len - 1, as earlier versions did, read that
    clip as having no linked audio at all, so a rebuild deleted the video and
    orphaned the audio. Filter by uid (wrapper identity is unreliable) and fall
    back to identity only when there is no uid.
    """
    getter = getattr(item, "GetLinkedItems", None)
    if not callable(getter):
        return []
    try:
        linked = list(getter() or [])
    except Exception:
        return []
    own = item_uid(item)
    others = []
    for other in linked:
        if other is None or other is item:
            continue
        if own is not None and item_uid(other) == own:
            continue
        others.append(other)
    return others


def trim_api_available(item) -> bool:
    return all(callable(getattr(item, name, None)) for name in (
        "GetLeftOffset", "GetRightOffset", "SetLeftOffset", "SetRightOffset"))


def item_speed_percent(item) -> Optional[float]:
    """TimelineItem.GetSpeed()'s percentage (21.1+), or None if unavailable."""
    getter = getattr(item, "GetSpeed", None)
    if not callable(getter):
        return None
    try:
        speed = getter()
    except Exception:
        return None
    if not isinstance(speed, dict):
        return None
    try:
        return float(speed.get("Percentage"))
    except (TypeError, ValueError):
        return None


def plan_trim(left: int, right: int, old_src: tuple, new_src: tuple) -> tuple:
    """(new_left, new_right, head_need, tail_need) for an in-place trim.

    Only valid at 100% speed, where an offset frame is a source frame. The new
    offsets are clamped at zero — the media's own edge — and the needs are
    computed from the clamped values, so a request past the media asks for no
    more room than it can actually use.
    """
    new_left = max(0, left + (new_src[0] - old_src[0]))
    new_right = max(0, right - (new_src[1] - old_src[1]))
    head_need = max(0, left - new_left)
    tail_need = max(0, right - new_right)
    return new_left, new_right, head_need, tail_need


def gap_around(bounds: list, start: int, end: int, timeline_start: int = 0) -> tuple:
    """(free_before, free_after) around [start, end) among other clips' bounds.

    `bounds` are [(start, end_exclusive), ...] of the OTHER clips on the track.
    Anything overlapping the clip itself leaves no room on that side.
    """
    before_edge = timeline_start
    after_edge = None
    for other_start, other_end in bounds:
        if other_end <= start:
            before_edge = max(before_edge, other_end)
        elif other_start >= end:
            after_edge = other_start if after_edge is None else min(after_edge,
                                                                    other_start)
        else:
            return 0, 0
    free_before = max(0, start - before_edge)
    free_after = FREE_SPACE_UNBOUNDED if after_edge is None else max(0, after_edge - end)
    return free_before, free_after


def span_is_free(bounds: list, start: int, end: int) -> bool:
    """Whether [start, end) touches none of a track's [start, end) bounds."""
    return all(other_end <= start or other_start >= end
               for other_start, other_end in bounds)


def plan_lift(record_start: int, record_end: int, left: int, right: int,
              new_left: int, new_right: int, timeline_start: int) -> tuple:
    """(move_to, need_start, need_end) for trimming a clip on another track.

    A boxed-in clip is moved up a track and trimmed there. Its kept frames stay
    at the same record position unless the grown head would start before the
    timeline does - Resolve allows that trim (measured on 21.2.0.6: the clip
    ends up at 89980 on a timeline starting at 90000) and it must not happen -
    in which case the whole clip is shifted right by the shortfall.

    `move_to` is where the untrimmed clip has to sit before the trim.
    [need_start, need_end) is everything it covers on the way: where it lands
    untrimmed and where it ends up, so a clip growing at one end and shrinking
    at the other still has its landing spot checked.
    """
    final_start = record_start + (new_left - left)
    final_end = record_end - (new_right - right)
    shift = max(0, timeline_start - final_start)
    move_to = record_start + shift
    moved_end = record_end + shift
    return (move_to, min(final_start + shift, move_to),
            max(final_end + shift, moved_end))


def linked_item_room(timeline, linked_item, timeline_start: int = 0):
    """(free_before, free_after) around a linked item on its own track, or None.

    Read live from the timeline every time, so a trim earlier in the same run is
    already accounted for. None means the item could not be located — the
    caller must then not trim, since it cannot prove the trim is safe.
    """
    try:
        track_type, track_index = linked_item.GetTrackTypeAndIndex()
        start = int(linked_item.GetStart())
        end = start + int(linked_item.GetDuration())
        items = timeline.GetItemListInTrack(track_type, int(track_index)) or []
    except Exception:
        return None
    own = item_uid(linked_item)
    bounds = []
    for other in items:
        if other is None or other is linked_item or is_transition_item(other):
            continue
        if own is not None and item_uid(other) == own:
            continue
        try:
            other_start = int(other.GetStart())
            bounds.append((other_start, other_start + int(other.GetDuration())))
        except Exception:
            return None
    return gap_around(bounds, start, end, timeline_start)


def apply_trim(item, left: int, right: int, new_left: int, new_right: int,
               old_src: tuple) -> tuple:
    """Trim `item` to the new offsets, running growing edits before shrinking edits."""
    def _restore():
        try:
            item.SetLeftOffset(left)
        except Exception:
            pass
        try:
            item.SetRightOffset(right)
        except Exception:
            pass

    steps = [
        ("SetLeftOffset", left, new_left, "head"),
        ("SetRightOffset", right, new_right, "tail"),
    ]
    # Apply growing offsets (smaller offset value) before shrinking ones so a
    # crossing shift on a short clip does not transiently collapse duration <= 0.
    steps.sort(key=lambda s: 0 if s[2] < s[1] else 1)

    for setter, current, wanted, side in steps:
        if wanted == current:
            continue
        try:
            done = bool(getattr(item, setter)(wanted))
        except Exception as exc:
            _restore()
            return False, None, None, f"{setter} raised {exc}"
        if not done:
            _restore()
            return False, None, None, f"Resolve refused the {side} trim"

    try:
        got_left = int(round(item.GetLeftOffset()))
        got_right = int(round(item.GetRightOffset()))
    except Exception:
        _restore()
        return False, None, None, "could not read the offsets back"
    if got_left != new_left or got_right != new_right:
        _restore()
        return False, None, None, (f"offsets read back {got_left}/{got_right}, "
                                   f"wanted {new_left}/{new_right}")
    achieved_start = old_src[0] + (got_left - left)
    achieved_end = old_src[1] - (got_right - right)
    return True, achieved_start, achieved_end, ""


def group_desired_by_identity(clip_infos: list, merge_by_source_file: bool) -> dict:
    """identity -> [ClipInfo] sorted by source start, for the diff."""
    grouped: dict = {}
    for clip_info in clip_infos:
        identity = clip_identity_key(clip_info.media_pool_item, merge_by_source_file)
        if not identity:
            continue
        grouped.setdefault(identity, []).append(clip_info)
    for entries in grouped.values():
        entries.sort(key=lambda ci: ci.start_frame)
    return grouped


def scan_timeline_placements(timeline, merge_by_source_file: bool) -> tuple:
    """(placed_by_identity, unmanaged_items) for an existing All Clips timeline.

    The timeline is the authority on what is currently placed — nothing is read
    from the manifest here, so any reordering, retracking or deletion the user
    did between runs is simply what we see.

    Items with no MediaPoolItem (titles, generators, compound and Fusion clips)
    cannot be identified as a shot and are returned separately so the caller can
    report them. They are never touched.
    """
    placed_by_identity: dict = {}
    unmanaged = []

    try:
        track_count = timeline.GetTrackCount("video")
    except Exception:
        track_count = 0

    for track_index in range(1, (track_count or 0) + 1):
        try:
            items = timeline.GetItemListInTrack("video", track_index)
        except Exception:
            items = None
        if not items:
            continue

        for item in items:
            if item is None or is_transition_item(item):
                continue
            try:
                media_pool_item = item.GetMediaPoolItem()
            except Exception:
                media_pool_item = None
            if not media_pool_item:
                unmanaged.append(item)
                continue

            identity = clip_identity_key(media_pool_item, merge_by_source_file)
            if not identity:
                unmanaged.append(item)
                continue

            try:
                raw_start = item.GetSourceStartFrame()
                raw_end = item.GetSourceEndFrame()
                record_start = item.GetStart()
                duration = item.GetDuration()
            except Exception:
                unmanaged.append(item)
                continue
            if None in (raw_start, raw_end, record_start, duration):
                unmanaged.append(item)
                continue

            # A clip the user reversed by hand would otherwise scan backwards.
            source_start = min(raw_start, raw_end)
            source_end = max(raw_start, raw_end)

            spd = item_speed_percent(item)
            if ((spd is None or abs(spd - 100.0) < 0.01)
                    and raw_end >= raw_start
                    and source_end - source_start + 1 - duration == 1):
                source_end -= 1

            accepted_start, accepted_end = read_accepted_range(normalised_markers(item))

            linked_count = len(linked_others(item))

            name = ""
            try:
                name = item.GetName() or ""
            except Exception:
                name = ""

            placed_by_identity.setdefault(identity, []).append(PlacedClip(
                item=item,
                identity=identity,
                source_start=source_start,
                source_end=source_end,
                record_start=record_start,
                record_end=record_start + duration,
                track_index=track_index,
                name=name,
                accepted_start=accepted_start,
                accepted_end=accepted_end,
                linked_item_count=linked_count,
            ))

    for entries in placed_by_identity.values():
        entries.sort(key=lambda pc: pc.source_start)

    return placed_by_identity, unmanaged


def diff_desired_vs_placed(desired_by_identity: dict, placed_by_identity: dict,
                           tolerance: int = UPDATE_CHANGE_TOLERANCE,
                           shrink_tolerance: int = UPDATE_SHRINK_TOLERANCE) -> list:
    """Reconcile desired against placed. Returns [ClipDiff] in identity order."""
    diffs = []
    identities = sorted(set(desired_by_identity) | set(placed_by_identity))

    for identity in identities:
        desired = desired_by_identity.get(identity) or []
        placed = placed_by_identity.get(identity) or []
        desired_ranges = [(ci.start_frame, ci.end_frame) for ci in desired]
        placed_ranges = [(pc.source_start, pc.source_end) for pc in placed]

        pairs, only_desired, only_placed = diff_ranges(desired_ranges, placed_ranges)

        for desired_index, placed_index in pairs:
            clip_info = desired[desired_index]
            placed_clip = placed[placed_index]
            kind = classify_change(
                desired_ranges[desired_index], placed_ranges[placed_index],
                (placed_clip.accepted_start, placed_clip.accepted_end),
                tolerance, shrink_tolerance,
            )
            diffs.append(ClipDiff(
                identity=identity,
                kind=kind,
                clip_info=clip_info,
                placed=placed_clip,
                head_delta=clip_info.start_frame - placed_clip.source_start,
                tail_delta=clip_info.end_frame - placed_clip.source_end,
            ))

        for desired_index in only_desired:
            diffs.append(ClipDiff(identity=identity, kind="new",
                                  clip_info=desired[desired_index]))

        for placed_index in only_placed:
            diffs.append(ClipDiff(identity=identity, kind="dropped",
                                  placed=placed[placed_index]))

    return diffs


def find_stacked_clips(diffs: list) -> dict:
    """Relabel clips stacked above a shot as 'stacked'. id(base placed) -> diffs.

    A clip the sources do not account for is normally reported as no longer
    used. But a clip sitting exactly above a shot - same record in and out, on
    a higher track - was put there on purpose: typically the published plate,
    conformed over the shot it replaces. It is not a shot of its own, so it is
    neither flagged nor left behind: it follows the shot below when that one is
    trimmed or moved.

    A stacked clip whose media ran out of frames no longer matches its shot's
    in and out exactly. It carries a 'stacked' update marker from the run that
    trimmed it, and is recognised again as long as it still lies within the
    span of a shot on a lower track.
    """
    bases = [d for d in diffs
             if d.placed is not None
             and d.kind in ("unchanged", "extended", "shortened", "both")]
    stacked: dict = {}
    for diff in diffs:
        if diff.kind != "dropped" or diff.placed is None:
            continue
        clip = diff.placed
        marked = None
        chosen = None
        for base_diff in bases:
            base = base_diff.placed
            if base.track_index >= clip.track_index:
                continue
            exact = (base.record_start == clip.record_start
                     and base.record_end == clip.record_end)
            if not exact:
                within = (base.record_start <= clip.record_start
                          and clip.record_end <= base.record_end)
                if not within:
                    continue
                if marked is None:
                    marked = previous_update_kind(
                        normalised_markers(clip.item)) == "stacked"
                if not marked:
                    continue
            # The nearest shot below wins if several qualify.
            if chosen is None or base.track_index > chosen.track_index:
                chosen = base
        if chosen is not None:
            diff.kind = "stacked"
            stacked.setdefault(id(chosen), []).append(diff)
    return stacked


def summarise_diffs(diffs: list) -> dict:
    """Counts per change kind, for logging and the manifest run record."""
    counts = {"unchanged": 0, "extended": 0, "shortened": 0, "both": 0,
              "new": 0, "dropped": 0}
    for diff in diffs:
        counts[diff.kind] = counts.get(diff.kind, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# Main Workflow
# ---------------------------------------------------------------------------

def run_workflow(
    dst_timeline_name: str,
    selection_method: str,
    sorting_method: str,
    connection_threshold: int,
    allow_disabled_clips: bool,
    video_only: bool,
    mark_duplicates: bool,
    mark_retimed_clips: bool,
    use_xml_retime: bool,
    import_clip_names: bool,
    preserve_track_layout: bool,
    merge_by_source_file: bool = True,
    pull_handles: int = 0,
    expand_compounds: bool = True,
    progress: Optional["ProgressUI"] = None,
):
    """Execute the complete timeline generation workflow."""

    connection_threshold = max(0, int(connection_threshold))
    pull_handles = max(0, int(pull_handles or 0))

    def _p(stage: str, current: int = 0, total: int = 0) -> None:
        if progress is not None:
            progress.set(stage, current, total)

    project_manager = resolve.GetProjectManager()  # noqa: F821
    project = project_manager.GetCurrentProject()
    if project is None:
        print("No project is open.")
        return None
    media_pool = project.GetMediaPool()
    num_timelines = project.GetTimelineCount()

    project_timelines = {}
    for timeline_idx in range(1, num_timelines + 1):
        tl = project.GetTimelineByIndex(timeline_idx)
        if tl is not None:
            project_timelines[tl.GetName()] = tl

    source_timelines = resolve_source_timelines(
        media_pool, selection_method, project_timelines,
        progress_cb=_p, skip_managed=True,
    )
    if not source_timelines:
        return None

    all_clip_infos, timeline_markers, dup_set_count = collect_desired_clips(
        source_timelines,
        connection_threshold=connection_threshold,
        allow_disabled_clips=allow_disabled_clips,
        mark_duplicates=mark_duplicates,
        mark_retimed_clips=mark_retimed_clips,
        use_xml_retime=use_xml_retime,
        import_clip_names=import_clip_names,
        preserve_track_layout=preserve_track_layout,
        merge_by_source_file=merge_by_source_file,
        sorting_method=sorting_method,
        pull_handles=pull_handles,
        expand_compounds=expand_compounds,
        project=project,
        progress_cb=_p,
    )
    if not all_clip_infos:
        return None

    if dst_timeline_name in project_timelines:
        counter = 1
        while True:
            candidate = f"{dst_timeline_name}_{counter:02d}"
            if candidate not in project_timelines:
                print(f"Timeline name '{dst_timeline_name}' already exists, "
                      f"using '{candidate}' instead")
                dst_timeline_name = candidate
                break
            counter += 1

    print("Adding all clips to new timeline...")
    new_timeline = media_pool.CreateEmptyTimeline(dst_timeline_name)
    if new_timeline is None:
        print(f"ERROR: could not create the timeline '{dst_timeline_name}'. "
              f"Nothing was changed.")
        return None
    if not project.SetCurrentTimeline(new_timeline):
        print(f"ERROR: created '{dst_timeline_name}' but could not make it "
              f"current. Aborting rather than appending to the wrong timeline.")
        return None

    _timeline_fps_str = ""
    _timeline_fps = None
    for fps_holder in (new_timeline, project):
        _s, _f = _read_tl_fps(fps_holder)
        if _s:
            _timeline_fps_str = _s
        if _f is not None:
            _timeline_fps = _f
            break
    print(f"Timeline FPS: {_timeline_fps_str or '<unknown>'}")

    _timeline_start = 0
    _start_getter = getattr(new_timeline, "GetStartFrame", None)
    if callable(_start_getter):
        try:
            _timeline_start = int(_start_getter() or 0)
        except Exception:
            _timeline_start = 0

    if preserve_track_layout and all_clip_infos:
        max_track = max(ci.source_track_index for ci in all_clip_infos)
        cur = new_timeline.GetTrackCount("video")
        while cur < max_track:
            new_timeline.AddTrack("video")
            cur += 1
            print(f"Pre-created video track {cur}")

    append_success_count = 0
    append_error_count = 0
    slip_corrected_count = 0
    slip_widened_count = 0
    slip_unfixed_count = 0
    placed_records: list[tuple[object, ClipInfo]] = []
    total_to_append = len(all_clip_infos)

    for i, clip_info in enumerate(all_clip_infos):
        clip_name = clip_info.media_pool_item.GetName()
        _p(f"Appending clip: {clip_name}", i + 1, total_to_append)
        print(f"Adding clip #{i + 1} to timeline:")
        print(f"  Clip name: {clip_name}")
        print(f"  Frame range: {clip_info.start_frame} to {clip_info.end_frame}")

        status_parts = []
        if clip_info.is_reversed:
            status_parts.append("REVERSED")
        if clip_info.is_frame_hold:
            status_parts.append("FRAME HOLD")
        if clip_info.is_non_linear_retime:
            status_parts.append("NON-LINEAR RETIME")
        if clip_info.is_retimed:
            status_parts.append("RETIMED")
        if status_parts:
            print(f"  Original clip status: {', '.join(status_parts)}")
            print("  (Adding normalized forward-playing version)")

        _item, _status, _s, _e = append_clip_with_slip_compensation(
            media_pool, new_timeline, clip_info,
            video_only=video_only,
            track_index=clip_info.source_track_index if preserve_track_layout else None,
            record_frame=(_timeline_start + clip_info.timeline_inpoint
                          if preserve_track_layout else None),
            timeline_fps=_timeline_fps,
        )
        if _item is None or _status in ("error", "unknown"):
            append_error_count += 1
        else:
            append_success_count += 1
            placed_records.append((_item, clip_info))
        if _status == "corrected":
            slip_corrected_count += 1
        elif _status == "widened":
            slip_widened_count += 1
        elif _status == "unfixed":
            slip_unfixed_count += 1

    # Post-hoc audio cleanup fallback when video_only=True
    if video_only:
        try:
            aud_tracks = int(new_timeline.GetTrackCount("audio") or 0)
        except Exception:
            aud_tracks = 0
        stray_audio = []
        for a_idx in range(1, aud_tracks + 1):
            try:
                stray_audio.extend(new_timeline.GetItemListInTrack("audio", a_idx) or [])
            except Exception:
                pass
        if stray_audio:
            try:
                if new_timeline.DeleteClips(stray_audio, False):
                    print(f"Audio cleanup: removed {len(stray_audio)} stray audio clip(s)")
            except Exception:
                pass

    print(f"Clip addition summary: {append_success_count} succeeded, "
          f"{append_error_count} failed")
    if (slip_corrected_count or slip_widened_count or slip_unfixed_count):
        print(
            f"Slip compensation: {slip_corrected_count} corrected via retry, "
            f"{slip_widened_count} widened with handles, "
            f"{slip_unfixed_count} unfixable"
        )
    print(f"New timeline created: {dst_timeline_name}")

    if preserve_track_layout and timeline_markers:
        print("Adding timeline block markers...")
        for m in timeline_markers:
            try:
                ok = new_timeline.AddMarker(
                    m["frame"], m["color"], m["name"],
                    f"Source timeline: {m['name']}", 1, "",
                )
            except Exception:
                ok = False
            if ok:
                print(f"  Marker '{m['name']}' at frame {m['frame']} ({m['color']})")
            else:
                print(f"  WARNING: failed to add marker '{m['name']}' at frame {m['frame']}")

    if mark_duplicates or mark_retimed_clips or import_clip_names:
        _p("Marking clips...", 0, 0)
        total_clips = len(placed_records)
        dup_marker_count = dup_success_count = 0
        retime_marker_count = retime_success_count = 0
        name_apply_count = version_apply_count = 0

        for ci_idx, (placed_item, match) in enumerate(placed_records, start=1):
            clip_label = match.media_pool_item.GetName()
            _p(f"Marking: {clip_label}", ci_idx, total_clips)

            try:
                source_start = int(placed_item.GetSourceStartFrame())
                clip_duration = max(1, int(placed_item.GetDuration()))
            except Exception:
                continue

            if mark_duplicates and match.duplicate_set_index is not None:
                color, marker_text, marker_note = build_duplicate_marker_text(match)
                position = pick_marker_frame(
                    source_start, clip_duration, normalised_markers(placed_item), 0.25)
                dup_marker_count += 1
                success = False
                if position >= 0:
                    try:
                        success = bool(placed_item.AddMarker(
                            position, color, marker_text, marker_note, 1, ""))
                    except Exception:
                        success = False
                if success:
                    dup_success_count += 1
                    print(f"  Added duplicate marker to: {clip_label}")
                else:
                    print(f"  Failed to add duplicate marker to: {clip_label}")

            if mark_retimed_clips and match.is_retimed:
                marker_text, marker_note = build_retime_marker_text(match)
                position = pick_marker_frame(
                    source_start, clip_duration, normalised_markers(placed_item), 0.5)
                retime_marker_count += 1
                success = False
                if position >= 0:
                    try:
                        success = bool(placed_item.AddMarker(
                            position, "Red", marker_text, marker_note, 1, ""))
                    except Exception:
                        success = False
                if success:
                    retime_success_count += 1
                    print(f"  Added retime marker to clip: {clip_label}")
                else:
                    print(f"  Failed to add retime marker to clip: {clip_label}")

            if import_clip_names:
                if match.source_name:
                    ok = False
                    try:
                        ok = bool(placed_item.SetName(match.source_name))
                    except Exception:
                        pass
                    if ok:
                        print(f"  Renamed clip to: {match.source_name}")
                        name_apply_count += 1
                    else:
                        print(f"  WARNING: SetName failed for: {clip_label}")

                vnames = match.version_names or []
                if vnames:
                    for vname in vnames:
                        try:
                            placed_item.AddVersion(vname, 0)
                        except Exception:
                            pass
                    if match.current_version_name:
                        set_ok = False
                        loader = getattr(placed_item, "LoadVersionByName", None)
                        if callable(loader):
                            try:
                                set_ok = bool(loader(match.current_version_name, 0))
                            except Exception:
                                set_ok = False
                        if set_ok:
                            print(f"  Loaded version '{match.current_version_name}' on: {clip_label}")
                        else:
                            print(f"  WARNING: LoadVersionByName failed for: {clip_label}")
                    version_apply_count += 1

        if mark_duplicates:
            if dup_set_count > 0:
                print(f"Successfully added {dup_success_count} duplicate markers "
                      f"out of {dup_marker_count} attempts.")
            else:
                print("No duplicate clips were found.")
        if mark_retimed_clips:
            print(f"Successfully added {retime_success_count} retime markers out "
                  f"of {retime_marker_count} attempts.")
        if import_clip_names:
            print(f"Clip names applied to {name_apply_count} clips.")
            print(f"Color version names applied to {version_apply_count} clips.")

    audit_rows = []
    for ci in all_clip_infos:
        if ci.api_source_start is None or ci.api_source_end is None:
            continue
        api_dur = max(1, ci.api_source_end - ci.api_source_start + 1)
        final_dur = max(1, ci.end_frame - ci.start_frame + 1)
        if final_dur >= api_dur * RANGE_AUDIT_GROWTH_THRESHOLD:
            audit_rows.append((
                final_dur / api_dur,
                ci.media_pool_item.GetName(),
                ci.source_timeline_name,
                ci.api_source_start, ci.api_source_end, api_dur,
                ci.start_frame, ci.end_frame, final_dur,
                ci.is_non_linear_retime,
            ))

    if audit_rows:
        audit_rows.sort(reverse=True)
        print("")
        print(f"=== Range Audit: {len(audit_rows)} clip(s) grew "
              f">={RANGE_AUDIT_GROWTH_THRESHOLD:.1f}x vs raw API range ===")
        print("(Cause: XML retime expansion, pull handles, or transition handles on a short "
              "clip — see TRANSITION HANDLES lines above. Disabling 'Use "
              "XML for Precise Retime Detection' removes the first.)")
        for (growth, name, tl, api_s, api_e, api_d,
             fin_s, fin_e, fin_d, non_lin) in audit_rows:
            tag = " [non-linear]" if non_lin else ""
            print(f"  [{growth:5.1f}x]{tag} {name}  (from '{tl}')")
            print(f"           API: {api_s}-{api_e} ({api_d}f)  "
                  f"->  Final: {fin_s}-{fin_e} ({fin_d}f)")
        print("")
    elif use_xml_retime:
        print("Range Audit: no clips grew significantly beyond API range.")

    _p("Recording sources...", 0, 0)
    new_timeline_uid = ""
    _uid_getter = getattr(new_timeline, "GetUniqueId", None)
    if callable(_uid_getter):
        try:
            new_timeline_uid = _uid_getter() or ""
        except Exception:
            new_timeline_uid = ""

    manifest = build_manifest(
        new_timeline_uid,
        dst_timeline_name,
        [timeline_source_record(name, tl) for name, tl in source_timelines],
        build_settings_record(
            connection_threshold=connection_threshold,
            merge_by_source_file=merge_by_source_file,
            video_only=video_only,
            allow_disabled_clips=allow_disabled_clips,
            use_xml_retime=use_xml_retime,
            import_clip_names=import_clip_names,
            mark_duplicates=mark_duplicates,
            mark_retimed_clips=mark_retimed_clips,
            preserve_track_layout=preserve_track_layout,
            pull_handles=pull_handles,
        ),
        utc_now_iso(),
        TOOL_VERSION,
    )
    stored = write_manifest(new_timeline, manifest)
    if stored["metadata"] or stored["marker"]:
        print(f"Recorded {len(source_timelines)} source timeline(s) on "
              f"'{dst_timeline_name}'. Update mode can re-read them.")

    _p("Done!", 1, 1)
    print("Done!")
    return {
        "mode": MODE_CREATE,
        "timeline_name": dst_timeline_name,
        "succeeded": append_success_count,
        "failed": append_error_count,
        "dup_sets": dup_set_count,
        "slip_corrected": slip_corrected_count,
        "slip_widened": slip_widened_count,
        "slip_unfixed": slip_unfixed_count,
        "audit_count": len(audit_rows),
    }


# ---------------------------------------------------------------------------
# Update Execution Helpers
# ---------------------------------------------------------------------------

def local_now_str() -> str:
    """Local wall clock as 2026-08-06 14:22, for human-readable changelogs."""
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def format_change_line(now_str: str, run_no: int, head_delta: int,
                       tail_delta: int, old_range: tuple,
                       new_range: tuple) -> str:
    """One changelog line. head_delta/tail_delta are desired minus placed.

    Reported from the clip's point of view: "head +12f" means twelve more frames
    at the head, which is a head_delta of -12.
    """
    parts = []
    head_grow = -head_delta
    if head_grow:
        parts.append(f"head {head_grow:+d}f")
    if tail_delta:
        parts.append(f"tail {tail_delta:+d}f")
    change = ", ".join(parts) if parts else "no range change"
    return CHANGELOG_SEPARATOR.join([
        now_str,
        f"run {run_no}",
        change,
        f"{old_range[0]}-{old_range[1]} -> {new_range[0]}-{new_range[1]}",
    ])


def merge_changelog(previous_note, new_line: str,
                    max_lines: int = CHANGELOG_MAX_LINES) -> str:
    """Prepend a change line to a marker note, keeping a bounded history.

    The previous note has to be read off the old marker before the clip is
    deleted — a rebuilt clip has no markers of its own until they are restored.
    Any earlier truncation count is folded in rather than lost.
    """
    earlier = 0
    kept = []
    for line in (previous_note or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(CHANGELOG_TRUNCATION_MARK):
            digits = "".join(ch for ch in stripped if ch.isdigit())
            if digits:
                earlier += int(digits)
            continue
        kept.append(stripped)

    room = max(0, max_lines - 1)
    lines = [new_line] + kept[:room]
    dropped = max(0, len(kept) - room) + earlier
    if dropped > 0:
        lines.append(f"{CHANGELOG_TRUNCATION_MARK}{dropped} earlier "
                     f"change{'s' if dropped != 1 else ''})")
    return "\n".join(lines)


def pick_marker_frame(source_start: int, duration: int, existing_frames,
                      fraction: float) -> int:
    """Frame for a clip marker at `fraction` through it, stepping off collisions.

    Resolve permits one marker per frame, and this file already puts markers at
    0.25 (duplicates) and 0.5 (retimes), so on a short clip the preferred frame
    is often taken. Returns -1 when every frame of the clip has a marker.
    """
    duration = max(1, duration)
    upper = source_start + duration - 1
    preferred = source_start + int(math.floor(duration * fraction))
    preferred = min(max(preferred, source_start), upper)
    return first_free_frame(existing_frames, preferred,
                            lower=source_start, upper=upper)


def format_update_track_name(run_no: int, date_str: str) -> str:
    """Track name for the clips a run adds, e.g. 'Update 3 - 2026-08-06'."""
    return f"Update {run_no} - {date_str}"[:60]


def build_update_customdata(run_no: int, kind: str, desired_start,
                            desired_end) -> str:
    """customData for a per-clip update marker.

    ds/de are the desired range the clip was reconciled against — the accepted
    range classify_change() reads back to stop an unreachable target being
    retried on every run.
    """
    payload = {"v": 1, "run": run_no, "kind": kind}
    if desired_start is not None and desired_end is not None:
        payload["ds"] = int(desired_start)
        payload["de"] = int(desired_end)
    return UPDATE_MARKER_PREFIX + json.dumps(payload, sort_keys=True,
                                             separators=(",", ":"))


def timeline_marker_offset(timeline, absolute_frame: int) -> int:
    """Timeline marker frames are offsets from GetStartFrame(), not absolutes.

    Verified on 21.0.4.5: AddMarker(0, ...) on a timeline starting at frame
    90000 comes back from GetMarkers() keyed 0.

    Note that AppendToTimeline's recordFrame is the opposite — it is absolute,
    in the same space as TimelineItem.GetStart() (asked for 90100, landed on
    90100). Marker frames and record frames are therefore NOT interchangeable
    on a timeline that does not start at zero, which is why every marker frame
    in the update path goes through this function.
    """
    start = 0
    getter = getattr(timeline, "GetStartFrame", None)
    if callable(getter):
        try:
            start = getter() or 0
        except Exception:
            start = 0
    return max(0, int(absolute_frame) - int(start))


def capture_item_state(item, track_index: int) -> ItemState:
    """Read back everything about a TimelineItem worth restoring after a rebuild."""
    state = ItemState(track_index=track_index)

    def _try(getter_name, default=None):
        getter = getattr(item, getter_name, None)
        if not callable(getter):
            return default
        try:
            value = getter()
        except Exception:
            return default
        return default if value is None else value

    state.name = _try("GetName")
    state.clip_color = _try("GetClipColor")
    state.flags = list(_try("GetFlagList", []) or [])
    state.enabled = _try("GetClipEnabled")
    state.markers = normalised_markers(item)
    state.fusion_comp_count = int(_try("GetFusionCompCount", 0) or 0)
    state.record_start = int(_try("GetStart", 0) or 0)
    state.duration = int(_try("GetDuration", 0) or 0)

    raw_start = _try("GetSourceStartFrame", 0) or 0
    raw_end = _try("GetSourceEndFrame", 0) or 0
    state.source_start = min(raw_start, raw_end)
    state.source_end = max(raw_start, raw_end)

    versions = getattr(item, "GetVersionNameList", None)
    if callable(versions):
        try:
            state.version_names = list(versions(0) or [])
        except Exception:
            state.version_names = []
        try:
            state.remote_version_names = list(versions(1) or [])
        except Exception:
            state.remote_version_names = []
        if len(state.remote_version_names) > 1:
            state.has_grade = True

    if not state.has_grade:
        ng_fn = getattr(item, "GetNodeGraph", None)
        if callable(ng_fn):
            def _graph_has_grade(ng_obj) -> bool:
                if ng_obj is None:
                    return False
                try:
                    num_nodes = int(getattr(ng_obj, "GetNumNodes", lambda: 1)() or 1)
                    if num_nodes > 1:
                        return True
                except Exception:
                    pass
                try:
                    if getattr(ng_obj, "GetLUT", lambda _i: "")(1):
                        return True
                except Exception:
                    pass
                try:
                    if getattr(ng_obj, "GetToolsInNode", lambda _i: [])(1):
                        return True
                except Exception:
                    pass
                return False

            try:
                ng_l1 = ng_fn()
            except Exception:
                ng_l1 = None
            if _graph_has_grade(ng_l1):
                state.has_grade = True
            else:
                for layer_idx in range(2, 10):
                    try:
                        ng_ln = ng_fn(layer_idx)
                    except TypeError:
                        break
                    except Exception:
                        break
                    if ng_ln is None:
                        break
                    if _graph_has_grade(ng_ln):
                        state.has_grade = True
                        break

    eff_fn = getattr(item, "GetEffects", None)
    if callable(eff_fn):
        for cat in ("ofx", "fusion"):
            try:
                effs = eff_fn(cat) or []
            except Exception:
                effs = []
            if effs:
                state.has_effects = True
                break

    if not state.has_grade:
        cdl_fn = getattr(item, "GetCDL", None)
        if callable(cdl_fn):
            try:
                cdl = cdl_fn(1)
            except TypeError:
                try:
                    cdl = cdl_fn()
                except Exception:
                    cdl = None
            except Exception:
                cdl = None
            if isinstance(cdl, dict):
                def _non_neutral(val_str, target):
                    for tok in str(val_str or "").split():
                        try:
                            if abs(float(tok) - target) > 1e-4:
                                return True
                        except ValueError:
                            pass
                    return False

                if (_non_neutral(cdl.get("Slope"), 1.0)
                        or _non_neutral(cdl.get("Offset"), 0.0)
                        or _non_neutral(cdl.get("Power"), 1.0)):
                    state.has_grade = True
                sat = cdl.get("Saturation")
                if not state.has_grade and sat not in (None, ""):
                    try:
                        if abs(float(sat) - 1.0) > 1e-4:
                            state.has_grade = True
                    except (TypeError, ValueError):
                        pass

    state.linked_item_count = len(linked_others(item))

    return state


def restore_item_state(item, state: ItemState, new_source_start: int,
                       new_source_end: int,
                       skip_customdata_prefix: Optional[str] = None) -> dict:
    """Put a rebuilt clip's name, colour, flags and markers back.

    TimelineItem marker frames are in source/media frame space — verified on
    21.0.4.5: a marker added at GetSourceStartFrame() + 5 on a clip starting at
    source frame 100 reads back keyed 105. So a restored marker lands on the same
    picture even when the clip's head has moved, which is the whole reason the
    frames are reused unchanged.

    Markers whose frame falls outside the new source range are dropped rather
    than clamped: that picture is no longer in the clip, so a marker there would
    point at something else.
    """
    result = {"name": False, "color": False, "flags": 0, "markers": 0,
              "markers_dropped": 0, "enabled": False}

    if state.name:
        setter = getattr(item, "SetName", None)
        if callable(setter):
            try:
                result["name"] = bool(setter(state.name))
            except Exception:
                result["name"] = False

    if state.clip_color:
        setter = getattr(item, "SetClipColor", None)
        if callable(setter):
            try:
                result["color"] = bool(setter(state.clip_color))
            except Exception:
                result["color"] = False

    adder = getattr(item, "AddFlag", None)
    if callable(adder):
        for flag in state.flags:
            try:
                if adder(flag):
                    result["flags"] += 1
            except Exception:
                pass

    if state.enabled is False:
        setter = getattr(item, "SetClipEnabled", None)
        if callable(setter):
            try:
                result["enabled"] = bool(setter(False))
            except Exception:
                result["enabled"] = False

    marker_adder = getattr(item, "AddMarker", None)
    if callable(marker_adder):
        for frame in sorted(state.markers):
            info = state.markers[frame] or {}
            custom = info.get("customData") or ""
            if (skip_customdata_prefix and isinstance(custom, str)
                    and custom.startswith(skip_customdata_prefix)):
                continue
            if frame < new_source_start or frame > new_source_end:
                result["markers_dropped"] += 1
                continue
            try:
                ok = marker_adder(
                    frame, info.get("color") or "Blue", info.get("name") or "",
                    info.get("note") or "", int(info.get("duration") or 1),
                    custom if isinstance(custom, str) else "",
                )
            except Exception:
                ok = False
            if ok:
                result["markers"] += 1

    return result


def add_update_track(timeline, track_name: str) -> Optional[int]:
    """Append a video track and name it. Returns its index, or None on failure.

    Deliberately never passes {"index": n}: that INSERTS a track and renumbers
    every track above it, which would invalidate every track index held by the
    run in flight.
    """
    try:
        before = timeline.GetTrackCount("video")
    except Exception:
        return None
    try:
        if not timeline.AddTrack("video"):
            return None
    except Exception:
        return None
    try:
        after = timeline.GetTrackCount("video")
    except Exception:
        return None
    if after <= before:
        return None

    setter = getattr(timeline, "SetTrackName", None)
    if callable(setter):
        try:
            setter("video", after, track_name)
        except Exception:
            pass
    print(f"  Added video track {after} '{track_name}'")
    return after


def build_track_occupancy(timeline) -> dict:
    """track index -> sorted [[start, end_exclusive], ...] for every video item.

    Includes items the diff cannot identify (titles, generators, compound clips):
    they still occupy the track, so a rebuilt clip must not be planned on top of
    them. Maintained in memory for the rest of the run — we are the only writer,
    and re-querying per clip would be O(n^2) bridge calls.
    """
    occupancy: dict = {}
    try:
        track_count = timeline.GetTrackCount("video")
    except Exception:
        return occupancy

    for track_index in range(1, (track_count or 0) + 1):
        bounds = []
        try:
            items = timeline.GetItemListInTrack("video", track_index)
        except Exception:
            items = None
        for item in items or []:
            if item is None or is_transition_item(item):
                continue
            try:
                start = item.GetStart()
                duration = item.GetDuration()
            except Exception:
                continue
            if start is None or duration is None:
                continue
            bounds.append([int(start), int(start) + int(duration)])
        bounds.sort()
        occupancy[track_index] = bounds
    return occupancy


def occupancy_index(bounds: list, record_start: int) -> int:
    """Index of the entry starting at `record_start`, or -1."""
    for index, (start, _end) in enumerate(bounds):
        if start == record_start:
            return index
    return -1


def insert_occupancy(bounds: list, start: int, end: int) -> None:
    """Insert [start, end) keeping the track's bounds sorted."""
    position = len(bounds)
    for index, (existing_start, _existing_end) in enumerate(bounds):
        if existing_start > start:
            position = index
            break
    bounds.insert(position, [int(start), int(end)])


def resolve_timelines_by_source_record(project, sources: list) -> tuple:
    """Resolve manifest source records to timelines. Returns (resolved, missing).

    Uses Project.GetTimelineFromUniqueId() (Resolve 21+) directly per uid and
    only falls back to scanning GetTimelineByIndex(1..N) when a uid is missing
    or fails to resolve.
    """
    uid_getter_fn = getattr(project, "GetTimelineFromUniqueId", None)
    resolved_by_idx = {}
    need_scan = False
    for idx, source in enumerate(sources or []):
        uid = source.get("uid")
        if uid and callable(uid_getter_fn):
            try:
                tl = uid_getter_fn(uid)
            except Exception:
                tl = None
            if tl is not None:
                try:
                    tname = tl.GetName()
                except Exception:
                    tname = source.get("name") or uid
                resolved_by_idx[idx] = (tname, tl)
                continue
        need_scan = True

    by_uid = {}
    by_name = {}
    if need_scan:
        try:
            count = project.GetTimelineCount()
        except Exception:
            count = 0
        for index in range(1, (count or 0) + 1):
            try:
                timeline = project.GetTimelineByIndex(index)
            except Exception:
                timeline = None
            if timeline is None:
                continue
            try:
                name = timeline.GetName()
            except Exception:
                continue
            uid = None
            getter = getattr(timeline, "GetUniqueId", None)
            if callable(getter):
                try:
                    uid = getter()
                except Exception:
                    uid = None
            if uid:
                by_uid[uid] = (name, timeline)
            by_name.setdefault(name, (name, timeline))

    resolved = []
    missing = []
    for idx, source in enumerate(sources or []):
        if idx in resolved_by_idx:
            resolved.append(resolved_by_idx[idx])
            continue
        uid = source.get("uid")
        name = source.get("name")
        hit = by_uid.get(uid) if uid else None
        if hit is None and name:
            hit = by_name.get(name)
            if hit is not None and uid:
                print(f"  NOTE: source '{name}' matched by name — its unique id "
                      f"changed since the last run.")
        if hit is None:
            missing.append(name or uid or "?")
        else:
            resolved.append(hit)
    return resolved, missing


def timeline_source_record(name: str, timeline) -> dict:
    """{"uid": ..., "name": ...} for the manifest's source list."""
    uid = ""
    getter = getattr(timeline, "GetUniqueId", None)
    if callable(getter):
        try:
            uid = getter() or ""
        except Exception:
            uid = ""
    return {"uid": uid, "name": name}


def clamp_desired_to_media(clip_info: ClipInfo) -> tuple:
    """(start, end) clamped to the media's own extents."""
    media_start, media_end = _media_bounds(clip_info.media_pool_item)
    start = max(media_start, clip_info.start_frame)
    end = clip_info.end_frame
    if media_end is not None:
        end = min(end, media_end)
    if end < start:
        end = start
    return start, end


def remove_update_markers(item, markers: dict) -> int:
    """Delete a clip's own update markers, before a trimmed clip gets this run's."""
    deleter = getattr(item, "DeleteMarkerAtFrame", None)
    if not callable(deleter):
        return 0
    removed = 0
    for frame, info in (markers or {}).items():
        custom = (info or {}).get("customData") or ""
        if isinstance(custom, str) and custom.startswith(UPDATE_MARKER_PREFIX):
            try:
                if deleter(frame):
                    removed += 1
            except Exception:
                pass
    return removed


def write_update_marker(item, kind: str, run_no: int, note: str,
                        marker_name: str, desired_range=None) -> bool:
    """Add this run's marker to a clip within [source_start, source_end], stepping off collisions."""
    adder = getattr(item, "AddMarker", None)
    if not callable(adder):
        return False
    try:
        source_start = item.GetSourceStartFrame()
        duration = item.GetDuration()
    except Exception:
        return False
    if source_start is None or duration is None:
        return False

    s_start = int(source_start)
    dur = max(1, int(duration))
    try:
        raw_end = item.GetSourceEndFrame()
    except Exception:
        raw_end = None
    if raw_end is not None:
        lo = min(s_start, int(raw_end))
        hi = max(s_start, int(raw_end))
        dur = max(1, min(dur, hi - lo + 1))
        s_start = lo

    existing = normalised_markers(item)
    frame = pick_marker_frame(s_start, dur, existing, UPDATE_MARKER_FRACTION)
    if frame < 0:
        print(f"  WARNING: no free frame for an update marker on "
              f"'{marker_name}'.")
        return False

    custom = build_update_customdata(
        run_no, kind,
        desired_range[0] if desired_range else None,
        desired_range[1] if desired_range else None,
    )
    try:
        return bool(adder(frame, UPDATE_MARKER_COLORS.get(kind, "Blue"),
                          marker_name, note, 1, custom))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Update Workflow
# ---------------------------------------------------------------------------

def _sorted_update_markers(markers: dict) -> list:
    """Update markers ordered newest first by recorded run number, then frame."""
    found = []
    for frame in sorted(markers or {}):
        info = (markers or {})[frame] or {}
        custom = info.get("customData") or ""
        if not isinstance(custom, str) or not custom.startswith(UPDATE_MARKER_PREFIX):
            continue
        run_num = -1
        try:
            data = json.loads(custom[len(UPDATE_MARKER_PREFIX):])
            if isinstance(data, dict) and isinstance(data.get("run"), int):
                run_num = data["run"]
        except (ValueError, TypeError):
            data = None
        found.append((run_num, int(frame), info, data))
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return found


def previous_update_note(markers: dict) -> str:
    """The note off the newest update marker, so the changelog can accumulate."""
    for _run_num, _frame, info, _data in _sorted_update_markers(markers):
        return info.get("note") or ""
    return ""


def previous_update_kind(markers: dict) -> Optional[str]:
    """The kind recorded by the newest update marker, or None."""
    for _run_num, _frame, _info, data in _sorted_update_markers(markers):
        if isinstance(data, dict) and isinstance(data.get("kind"), str):
            return data["kind"]
    return None


def run_update_workflow(
    source_selection_mode: str,
    selection_method: str,
    connection_threshold: int,
    allow_disabled_clips: bool,
    video_only: bool,
    mark_duplicates: bool,
    mark_retimed_clips: bool,
    use_xml_retime: bool,
    import_clip_names: bool,
    merge_by_source_file: bool,
    protect_graded_clips: bool,
    dry_run: bool,
    progress: Optional["ProgressUI"] = None,
    make_room: str = ROOM_SHIFT,
    sync_stacked: bool = True,
    pull_handles: int = 0,
    expand_compounds: bool = True,
    close_gaps_after_shorten: bool = False,
) -> Optional[dict]:
    """Reconcile the current All Clips timeline against its source timelines.

    Minimal disturbance: only clips whose source range actually moved are
    touched. They are trimmed in place where the build supports it and there is
    room (_trim_in_place); otherwise they are rebuilt, which costs that clip its
    grade and Fusion comps. Everything else is left exactly as it is.
    """
    connection_threshold = max(0, int(connection_threshold))
    pull_handles = max(0, int(pull_handles))

    def _p(stage: str, current: int = 0, total: int = 0) -> None:
        if progress is not None:
            progress.set(stage, current, total)

    project_manager = resolve.GetProjectManager()  # noqa: F821
    project = project_manager.GetCurrentProject()
    if project is None:
        print("No project is open.")
        return None
    media_pool = project.GetMediaPool()

    target = project.GetCurrentTimeline()
    if target is None:
        print("No current timeline. Open the All Clips timeline you want to update.")
        return None

    target_name = target.GetName()
    target_uid = ""
    uid_getter = getattr(target, "GetUniqueId", None)
    if callable(uid_getter):
        try:
            target_uid = uid_getter() or ""
        except Exception:
            target_uid = ""
    print(f"Update target: '{target_name}' (uid {target_uid or '<unavailable>'})")

    manifest, store = read_manifest(target)
    adopted = manifest is None
    forked = False

    # Preserve Source Track Layout is a create-time layout, so update mode has
    # no value of its own to record: carry the recorded one forward rather than
    # stamping this run's False over it and losing the note it drives below.
    current_settings = build_settings_record(
        connection_threshold=connection_threshold,
        merge_by_source_file=merge_by_source_file,
        video_only=video_only,
        allow_disabled_clips=allow_disabled_clips,
        use_xml_retime=use_xml_retime,
        import_clip_names=import_clip_names,
        mark_duplicates=mark_duplicates,
        mark_retimed_clips=mark_retimed_clips,
        preserve_track_layout=bool(
            ((manifest or {}).get("settings") or {}).get("preserve_track_layout")),
        pull_handles=pull_handles,
    )

    if manifest is None:
        print("This timeline carries no All Clips manifest.")
        if source_selection_mode == "Recorded":
            print("  Nothing records where its clips came from, so there is nothing "
                  "to re-read. Choose 'Current selection' as the source to adopt "
                  "this timeline, or use Create New Timeline instead.")
            return None
        print("  ADOPTING unmanaged timeline — sources come from the current selection.")
    else:
        print(f"Manifest found via {store}: run {manifest.get('run_counter', 0)}, "
              f"last {manifest.get('last_run_utc', '?')}, "
              f"{len(manifest.get('sources') or [])} recorded source timeline(s)")
        recorded = manifest.get("settings") or {}
        for key in ("connection_threshold", "merge_by_source_file",
                    "use_xml_retime", "allow_disabled_clips", "pull_handles"):
            if key in recorded and recorded[key] != current_settings[key]:
                print(f"  WARNING: {key} changed since the last run "
                      f"({recorded[key]!r} -> {current_settings[key]!r}). Merged "
                      f"ranges will differ and many clips may read as changed.")
        if recorded.get("preserve_track_layout"):
            print("  NOTE: this timeline was built with Preserve Source Track "
                  "Layout. Update mode reconciles by clip identity only — block "
                  "boundaries are not re-derived.")
        if target_uid and manifest.get("timeline_uid") \
                and manifest["timeline_uid"] != target_uid:
            print("  NOTE: this is a copy of the timeline the manifest was written "
                  "for. Taking it over; the history is kept.")
            forked = True

    # Build the pre-21.0.4 name fallback map lazily, only when Selection/Union runs.
    def _build_project_timelines():
        pt = {}
        try:
            tl_cnt = project.GetTimelineCount()
        except Exception:
            tl_cnt = 0
        for index in range(1, (tl_cnt or 0) + 1):
            try:
                tl = project.GetTimelineByIndex(index)
            except Exception:
                tl = None
            if tl is not None:
                pt[tl.GetName()] = tl
        return pt

    # ---- source timelines -------------------------------------------------
    sources = []
    if manifest is not None and source_selection_mode in ("Recorded", "Union"):
        recorded_sources, missing = resolve_timelines_by_source_record(
            project, manifest.get("sources") or [])
        sources.extend(recorded_sources)
        if missing:
            print(f"  WARNING: {len(missing)} recorded source timeline(s) no longer "
                  f"resolve: {', '.join(missing)}")
            print("  Every shot that came only from them will be reported as no "
                  "longer used. Cancel now if that is not what you meant.")

    if manifest is None or source_selection_mode in ("Selection", "Union"):
        project_timelines = _build_project_timelines()
        sources.extend(resolve_source_timelines(
            media_pool, selection_method, project_timelines, progress_cb=_p))

    unique_sources = []
    seen_keys = set()
    for name, timeline in sources:
        record = timeline_source_record(name, timeline)
        if timeline is target or (target_uid and record["uid"] == target_uid) \
                or (not target_uid and target_name and name == target_name):
            print(f"  Skipping '{name}': that is the timeline being updated.")
            continue
        key = record["uid"] or f"name:{name}"
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique_sources.append((name, timeline))

    if not unique_sources:
        print("No source timelines to read. Nothing to do.")
        return None
    print(f"Reading {len(unique_sources)} source timeline(s): "
          f"{', '.join(name for name, _tl in unique_sources)}")

    # Compare this run's source set against the recorded one. In "Current
    # selection" mode the recorded list is not otherwise consulted, so dropping a
    # source by forgetting to select it would silently mark every shot that came
    # only from it as no longer used. Edit changes usually arrive as a new
    # version of a timeline rather than an edit to the old one, so replacing the
    # source set is the normal path — and quietly losing an unrelated source
    # along with it is the accident worth catching.
    recorded_records = (manifest.get("sources") or []) if manifest else []
    if recorded_records:
        current = [(timeline_source_record(name, timeline)["uid"], name)
                   for name, timeline in unique_sources]
        unmatched = list(range(len(current)))
        kept, dropped = [], []
        # Match on uid first, then on name. A copied or re-imported project gives
        # every timeline a new uid, so resolve_timelines_by_source_record() finds
        # them by name — matching on uid alone here then reported all of them as
        # dropped and re-added, with a warning that shots would go unused.
        for record in recorded_records:
            rec_uid, rec_name = record.get("uid"), record.get("name") or "?"
            hit = next((i for i in unmatched if rec_uid and current[i][0] == rec_uid),
                       None)
            if hit is None:
                hit = next((i for i in unmatched if current[i][1] == rec_name), None)
            if hit is None:
                dropped.append(rec_name)
            else:
                unmatched.remove(hit)
                kept.append(rec_name)
        added = [current[i][1] for i in unmatched]

        print(f"Source set: {len(kept)} kept, {len(added)} added, "
              f"{len(dropped)} dropped")
        if added:
            print(f"  added:   {', '.join(added)}")
        if dropped:
            print(f"  DROPPED: {', '.join(dropped)}")
            print("  WARNING: those were recorded sources and are not part of this "
                  "run. Every shot that came only from them will be reported as "
                  "no longer used. If you meant to replace one version of an edit "
                  "with another, that is expected — if you simply forgot to "
                  "select a source, cancel and include it.")

    # ---- desired state ----------------------------------------------------
    all_clip_infos, _blocks, _dup_count = collect_desired_clips(
        unique_sources,
        connection_threshold=connection_threshold,
        allow_disabled_clips=allow_disabled_clips,
        mark_duplicates=mark_duplicates,
        mark_retimed_clips=mark_retimed_clips,
        use_xml_retime=use_xml_retime,
        import_clip_names=import_clip_names,
        preserve_track_layout=False,
        merge_by_source_file=merge_by_source_file,
        sorting_method="Source Name",
        pull_handles=pull_handles,
        expand_compounds=expand_compounds,
        project=project,
        progress_cb=_p,
    )
    if not all_clip_infos:
        return None

    for clip_info in all_clip_infos:
        clip_info.start_frame, clip_info.end_frame = clamp_desired_to_media(clip_info)

    # ---- current state ----------------------------------------------------
    _p("Scanning the timeline...", 0, 0)
    placed_by_identity, unmanaged = scan_timeline_placements(
        target, merge_by_source_file)
    placed_total = sum(len(v) for v in placed_by_identity.values())
    print(f"Scanned {placed_total} placed clip(s) on '{target_name}'")
    if unmanaged:
        print(f"NOTE: {len(unmanaged)} timeline item(s) have no source clip "
              f"(titles, generators, compound or Fusion clips). Left untouched.")

    desired_by_identity = group_desired_by_identity(
        all_clip_infos, merge_by_source_file)
    diffs = diff_desired_vs_placed(desired_by_identity, placed_by_identity)
    stacked_by_base = find_stacked_clips(diffs) if sync_stacked else {}
    stacked_diffs = [d for group in stacked_by_base.values() for d in group]
    counts = summarise_diffs(diffs)

    run_no = (manifest.get("run_counter", 0) if manifest else 0) + 1
    now_local = local_now_str()
    now_utc = utc_now_iso()

    # Shrinking frees space a later grow can use, so range changes are applied
    # by net duration change ascending: every shortening before any lengthening.
    def _net_change(diff):
        old = diff.placed.source_end - diff.placed.source_start
        new = diff.clip_info.end_frame - diff.clip_info.start_frame
        return new - old

    changed = sorted(
        [d for d in diffs if d.kind in ("extended", "shortened", "both")],
        key=_net_change)
    added = [d for d in diffs if d.kind == "new"]

    # A shot that dropped out stays dropped. Once it carries a marker saying so,
    # it is not actionable again — otherwise every later run would report it and
    # stack another marker on it.
    removed = []
    already_flagged = 0
    for diff in diffs:
        if diff.kind != "dropped":
            continue
        if previous_update_kind(normalised_markers(diff.placed.item)) in (
                "dropped", "superseded"):
            already_flagged += 1
        else:
            removed.append(diff)
    removed_ids = {id(d) for d in removed}

    print("")
    print(f"=== Update plan for '{target_name}' (run {run_no}) ===")
    print(f"  acting on growth over {UPDATE_CHANGE_TOLERANCE}f and shrink over "
          f"{UPDATE_SHRINK_TOLERANCE}f")
    print(f"  unchanged      {counts.get('unchanged', 0)}")
    print(f"  extended       {counts.get('extended', 0)}")
    print(f"  shortened      {counts.get('shortened', 0)}")
    print(f"  both ends      {counts.get('both', 0)}")
    print(f"  new            {len(added)}")
    print(f"  no longer used {len(removed)}")
    if stacked_diffs:
        print(f"  stacked        {len(stacked_diffs)}  (clips sitting exactly "
              f"above a shot; they follow it and are not flagged)")
    if already_flagged:
        print(f"  ({already_flagged} already flagged as unused by an earlier run)")
    for diff in diffs:
        if diff.kind == "unchanged":
            continue
        if diff.kind == "new":
            print(f"  + new       {diff.clip_info.media_pool_item.GetName()} "
                  f"{diff.clip_info.start_frame}-{diff.clip_info.end_frame}")
        elif diff.kind == "dropped":
            if id(diff) not in removed_ids:
                continue
            print(f"  - unused    {diff.placed.name or diff.identity} "
                  f"{diff.placed.source_start}-{diff.placed.source_end}")
        elif diff.kind == "stacked":
            continue
        else:
            print(f"  ~ {diff.kind:<9} {diff.placed.name or diff.identity} "
                  f"{diff.placed.source_start}-{diff.placed.source_end} -> "
                  f"{diff.clip_info.start_frame}-{diff.clip_info.end_frame} "
                  f"(head {-diff.head_delta:+d}f, tail {diff.tail_delta:+d}f)")
    print("")

    source_records = [timeline_source_record(n, t) for n, t in unique_sources]

    def _save_manifest(run_record) -> None:
        """Write the manifest back. run_record=None records no run.

        A run that changed nothing still refreshes the sources, settings and
        timestamp — that is what makes adopting an already-matching timeline
        useful — but it does not bump the run counter or add to the history,
        which would fill the log with no-ops.
        """
        nonlocal manifest
        if manifest is None:
            manifest = build_manifest(target_uid, target_name, source_records,
                                      current_settings, now_utc, TOOL_VERSION)
            manifest["adopted"] = True
        else:
            manifest = dict(manifest)
            manifest["timeline_uid"] = target_uid
            manifest["timeline_name"] = target_name
            manifest["sources"] = source_records
            manifest["settings"] = current_settings
            manifest["tool_version"] = TOOL_VERSION
        if run_record is None:
            manifest["last_run_utc"] = now_utc
        else:
            manifest = manifest_add_run(manifest, run_record)
        write_manifest(target, manifest)

    # A stacked clip or a returning unchanged shot an earlier run flagged as
    # no longer used is not unused now: take that stale marker off again.
    if not dry_run:
        for check_diff in list(stacked_diffs) + [
                d for d in diffs if d.kind == "unchanged" and d.placed is not None]:
            stale = normalised_markers(check_diff.placed.item)
            if previous_update_kind(stale) == "dropped":
                remove_update_markers(check_diff.placed.item, stale)

    actionable = changed + added + removed
    if not actionable:
        print("Nothing to do — the timeline already matches its sources.")
        if not dry_run:
            _save_manifest(None)
        _p("Done!", 1, 1)
        return {
            "mode": MODE_UPDATE,
            "target": target_name,
            "run_no": run_no,
            "dry_run": dry_run,
            "nothing_to_do": True,
            "counts": dict(counts),
            "tally": {},
            "state": {},
        }

    if dry_run:
        print("DRY RUN — nothing was changed. Untick 'Dry run' to apply this plan.")
        _p("Done!", 1, 1)
        return {
            "mode": MODE_UPDATE,
            "target": target_name,
            "run_no": run_no,
            "dry_run": True,
            "nothing_to_do": False,
            "counts": dict(counts),
            "tally": {},
            "state": {},
            "planned_changed": len(changed),
            "planned_new": len(added),
            "planned_dropped": len(removed),
        }

    # ---- execute ----------------------------------------------------------
    if not project.SetCurrentTimeline(target):
        print("ERROR: could not make the target timeline current. AppendToTimeline "
              "always targets the current timeline, so this run would edit the "
              "wrong one. Aborting without changes.")
        return None

    timeline_fps = None
    for fps_holder in (target, project):
        _s, _f = _read_tl_fps(fps_holder)
        if _f is not None:
            timeline_fps = _f
            break

    timeline_start = 0
    start_getter = getattr(target, "GetStartFrame", None)
    if callable(start_getter):
        try:
            timeline_start = int(start_getter() or 0)
        except Exception:
            timeline_start = 0

    occupancy = build_track_occupancy(target)

    # Anchor the run's cursor on where the video content actually ends, not on
    # GetEndFrame(). They agree on a normally built timeline, but a timeline
    # whose clips sit before its declared start - which is what preserve-layout
    # produced before the recordFrame rebase - reports an end frame that does not
    # account for its own content, and new clips would land an hour past it.
    content_end = None
    for bounds in occupancy.values():
        for _start, bound_end in bounds:
            content_end = bound_end if content_end is None else max(content_end,
                                                                   bound_end)
    if content_end is None:
        content_end = timeline_start
        end_getter = getattr(target, "GetEndFrame", None)
        if callable(end_getter):
            try:
                content_end = int(end_getter() or timeline_start)
            except Exception:
                content_end = timeline_start
    end_frame = content_end

    track_name = format_update_track_name(run_no, now_local.split(" ")[0])
    state_box = {
        "track": None,
        # Appended clips go flush: right after the existing content, and right
        # after one another. Each is fully placed - slip retries, widening and
        # all - before the next position is taken from its actual length, so no
        # spare frames are needed between them. (Up to 3.2 a 25-frame gap was
        # left here for no stated reason.)
        "cursor": end_frame,
        "warned_record": False,
        "first_new_record": None,
        "trimmed": 0,
        "lifted": 0,
        "shifts": 0,
        "shift_frames": 0,
        "stacked_synced": 0,
        "stacked_short": 0,
    }
    tally = {"extended": 0, "shortened": 0, "both": 0, "new": 0, "superseded": 0,
             "dropped": 0, "skipped": 0, "failed": 0}

    def _ensure_update_track():
        if state_box["track"] is None:
            index = add_update_track(target, track_name)
            if index is None:
                print("ERROR: could not add a video track for this run's clips.")
                return None
            state_box["track"] = index
            occupancy.setdefault(index, [])
        return state_box["track"]

    def _record_placement(item, track_index, requested_record):
        """Book a placed item into the occupancy map. Returns its duration.

        recordFrame was verified to be absolute, in the same space as GetStart(),
        on 21.0.4.5. The check below stays as a guard: it is undocumented, and a
        silent frame-space change would otherwise scatter clips across the
        timeline with nothing in the log to explain it.
        """
        try:
            actual_start = int(item.GetStart())
            duration = int(item.GetDuration())
        except Exception:
            actual_start, duration = requested_record, 1
        if actual_start != requested_record and not state_box["warned_record"]:
            print(f"  WARNING: asked for record frame {requested_record} but the "
                  f"clip landed at {actual_start}. recordFrame and GetStart() "
                  f"appear to use different frame spaces on this build; "
                  f"placement may be off by {actual_start - requested_record} "
                  f"frames for the rest of this run.")
            state_box["warned_record"] = True
        insert_occupancy(occupancy.setdefault(track_index, []),
                         actual_start, actual_start + max(1, duration))
        return duration

    def _accepted_for(clip_info, achieved_start, achieved_end,
                      *, end_exclusive: bool = False):
        """The desired range, but only when the placement could not reach it."""
        if achieved_start is None or achieved_end is None:
            return (clip_info.start_frame, clip_info.end_frame)
        cmp_end = achieved_end - 1 if end_exclusive else achieved_end
        if (abs(achieved_start - clip_info.start_frame) > UPDATE_CHANGE_TOLERANCE
                or abs(cmp_end - clip_info.end_frame) > UPDATE_CHANGE_TOLERANCE):
            return (clip_info.start_frame, clip_info.end_frame)
        return None

    def _annotate_new(item, clip_info, *, skip_existing_name: bool = False,
                      existing_markers: Optional[dict] = None):
        """Duplicate/retime markers and imported names for a clip we just placed."""
        try:
            source_start = int(item.GetSourceStartFrame())
            duration = int(item.GetDuration())
        except Exception:
            return
        markers_now = (existing_markers if existing_markers is not None
                       else normalised_markers(item))
        existing_names = {
            str((m or {}).get("name") or "") for m in markers_now.values()
        }
        if mark_duplicates and clip_info.duplicate_set_index is not None:
            color, text, note = build_duplicate_marker_text(clip_info)
            if text not in existing_names:
                frame = pick_marker_frame(source_start, duration,
                                          markers_now, 0.25)
                if frame >= 0:
                    try:
                        if item.AddMarker(frame, color, text, note, 1, ""):
                            markers_now[frame] = {"name": text}
                    except Exception:
                        pass
        if mark_retimed_clips and clip_info.is_retimed:
            text, note = build_retime_marker_text(clip_info)
            if not any(n == text or n.startswith("Retimed")
                       for n in existing_names):
                frame = pick_marker_frame(source_start, duration,
                                          markers_now, 0.5)
                if frame >= 0:
                    try:
                        if item.AddMarker(frame, "Red", text, note, 1, ""):
                            markers_now[frame] = {"name": text}
                    except Exception:
                        pass
        if import_clip_names:
            if clip_info.source_name and not skip_existing_name:
                try:
                    item.SetName(clip_info.source_name)
                except Exception:
                    pass
            for version_name in clip_info.version_names or []:
                try:
                    item.AddVersion(version_name, 0)
                except Exception:
                    pass
            if clip_info.current_version_name:
                loader = getattr(item, "LoadVersionByName", None)
                if callable(loader):
                    try:
                        loader(clip_info.current_version_name, 0)
                    except Exception:
                        pass

    def _place_on_update_track(clip_info, kind, marker_name, note,
                               restore_state=None, grade_source=None):
        track = _ensure_update_track()
        if track is None:
            return None
        requested = state_box["cursor"]
        item, status, achieved_start, achieved_end = \
            append_clip_with_slip_compensation(
                media_pool, target, clip_info, video_only=video_only,
                track_index=track, record_frame=requested,
                timeline_fps=timeline_fps)
        if item is None:
            print(f"  ERROR: could not place '{clip_info.media_pool_item.GetName()}' "
                  f"on the update track (status {status}).")
            return None
        duration = _record_placement(item, track, requested)
        if state_box["first_new_record"] is None:
            state_box["first_new_record"] = requested
        state_box["cursor"] = requested + max(1, duration)
        if restore_state is not None:
            r_start = (achieved_start if achieved_start is not None
                       else clip_info.start_frame)
            r_end = ((achieved_end - 1) if achieved_end is not None
                     else clip_info.end_frame)
            restore_item_state(item, restore_state, r_start, r_end,
                               UPDATE_MARKER_PREFIX)
        if grade_source is not None:
            _copy_item_attributes_and_extras(grade_source, item, video_only=video_only)
        _annotate_new(
            item, clip_info,
            skip_existing_name=bool(restore_state and restore_state.name),
            existing_markers=(normalised_markers(item)
                              if restore_state is not None else None),
        )
        write_update_marker(
            item, kind, run_no, note, marker_name,
            _accepted_for(clip_info, achieved_start, achieved_end,
                          end_exclusive=True))
        return item

    def _mark_in_place(placed, kind, marker_name, note):
        remove_update_markers(placed.item, normalised_markers(placed.item))
        write_update_marker(placed.item, kind, run_no, note, marker_name)

    def _rollback_shift(moved_items: list, delta: int, point_before: int) -> None:
        """Undo a _shift_from move across the timeline and in-memory trackers."""
        mover = getattr(target, "MoveItems", None)
        if callable(mover) and moved_items:
            sorted_moved = sorted(moved_items, key=lambda pair: pair[0])
            leftmost_orig = sorted_moved[0][0]
            atomic_ok = False
            try:
                atomic_ok = bool(mover(
                    [other for _s, other in sorted_moved],
                    {"startFrame": leftmost_orig}, False))
            except Exception:
                atomic_ok = False
            if not atomic_ok:
                for orig_start, other in sorted_moved:
                    try:
                        mover([other], {"startFrame": orig_start}, False)
                    except Exception:
                        pass
        for track_bounds in occupancy.values():
            for entry in track_bounds:
                if entry[0] >= point_before + delta:
                    entry[0] -= delta
                    entry[1] -= delta
        for other_diff in diffs:
            other_placed = other_diff.placed
            if (other_placed is not None
                    and other_placed.record_start >= point_before + delta):
                other_placed.record_start -= delta
                other_placed.record_end -= delta
        state_box["cursor"] -= delta
        if (state_box["first_new_record"] is not None
                and state_box["first_new_record"] >= point_before + delta):
            state_box["first_new_record"] -= delta
        state_box["shifts"] = max(0, state_box["shifts"] - 1)
        state_box["shift_frames"] = max(0, state_box["shift_frames"] - delta)

    def _shift_from(point: int, delta: int,
                    moved_out: Optional[list] = None) -> bool:
        """Move everything starting at or after `point` right by `delta`.

        Every video and audio track moves together, so clips stacked above one
        another stay stacked. Measured on 21.2.0.6: one MoveItems call takes
        video and audio items from several tracks, keeps each on its own track,
        and accepts a block whose new positions overlap its own old ones.
        Timeline ruler markers do not move with the clips.

        A clip on another track that straddles `point` stays where it is; the
        clips after it only move away from it, so nothing can collide.
        """
        mover = getattr(target, "MoveItems", None)
        if not callable(mover) or delta <= 0:
            return False
        locked_getter = getattr(target, "GetIsTrackLocked", None)
        moving = []
        for kind in ("video", "audio"):
            try:
                count = target.GetTrackCount(kind) or 0
            except Exception:
                count = 0
            for track in range(1, count + 1):
                if callable(locked_getter):
                    try:
                        if locked_getter(kind, track):
                            print(f"  Track {kind[0].upper()}{track} is locked; "
                                  f"not shifting clips.")
                            return False
                    except Exception:
                        pass
                try:
                    items = target.GetItemListInTrack(kind, track) or []
                except Exception:
                    return False
                for other in items:
                    if other is None:
                        continue
                    if is_transition_item(other):
                        try:
                            tr_end = int(other.GetEnd())
                        except Exception:
                            tr_end = None
                        if tr_end is None or tr_end > point:
                            # How a transition travels with its clips is unmeasured.
                            print("  This timeline has transitions on or after the "
                                  "shift point; not shifting clips around them.")
                            return False
                        continue
                    try:
                        start = int(other.GetStart())
                    except Exception:
                        return False
                    if start >= point:
                        moving.append((start, other))
        for _s, other in moving:
            for companion in linked_others(other):
                try:
                    c_start = int(companion.GetStart())
                except Exception:
                    return False
                if c_start < point:
                    print(f"  A linked item starts before frame {point}; "
                          f"not shifting clips across a split sync pair.")
                    return False
        if moving:
            leftmost = min(start for start, _other in moving)
            try:
                done = bool(mover([other for _start, other in moving],
                                  {"startFrame": leftmost + delta}, False))
            except Exception:
                done = False
            if not done:
                return False
            moved_ok = []
            bad = []
            for orig_start, other in moving:
                try:
                    landed = int(other.GetStart())
                except Exception:
                    landed = None
                if landed != orig_start + delta:
                    bad.append((orig_start, landed))
                else:
                    moved_ok.append((orig_start, other))
            if bad:
                first_orig, first_landed = bad[0]
                print(f"  ERROR: asked Resolve to shift clips from frame "
                      f"{point} by {delta}f, but one moved from {first_orig} "
                      f"to {first_landed}. Rolling back partial shift.")
                sorted_ok = sorted(moved_ok, key=lambda p: p[0])
                rb_ok = False
                if sorted_ok:
                    try:
                        rb_ok = bool(mover(
                            [other for _s, other in sorted_ok],
                            {"startFrame": sorted_ok[0][0]}, False))
                    except Exception:
                        rb_ok = False
                if not rb_ok:
                    for orig_start, other in sorted_ok:
                        try:
                            mover([other], {"startFrame": orig_start}, False)
                        except Exception:
                            pass
                return False
            if moved_out is not None:
                moved_out.extend(moved_ok)

        for track_bounds in occupancy.values():
            for entry in track_bounds:
                if entry[0] >= point:
                    entry[0] += delta
                    entry[1] += delta
        for other_diff in diffs:
            other_placed = other_diff.placed
            if other_placed is not None and other_placed.record_start >= point:
                other_placed.record_start += delta
                other_placed.record_end += delta
        state_box["cursor"] += delta
        if (state_box["first_new_record"] is not None
                and state_box["first_new_record"] >= point):
            state_box["first_new_record"] += delta
        state_box["shifts"] += 1
        state_box["shift_frames"] += delta
        return True

    def _open_gaps(placed, head_need, tail_need, free_before, free_after) -> bool:
        """Push later clips right until this clip has the room it needs.

        The head gap is opened by moving the clip itself (and everything after
        it) right, so that trimming its head back brings it to where it was.
        The tail gap is opened by moving only what follows it.
        """
        head_short = max(0, head_need - free_before)
        tail_short = max(0, tail_need - free_after)
        head_moved: list = []
        orig_point = placed.record_start
        if head_short and not _shift_from(orig_point, head_short, head_moved):
            return False
        if tail_short and not _shift_from(placed.record_end, tail_short):
            if head_short:
                _rollback_shift(head_moved, head_short, orig_point)
            return False
        return True

    def _sync_stacked(base_placed, label, left_change, right_change) -> None:
        """Trim the clips stacked above a shot by what the shot just changed.

        `left_change` / `right_change` are the shot's offset changes: negative
        grows that end, positive pulls it in. A stacked clip grows as far as
        its own media and the room on its own track allow and no further - it
        may end up shorter than the shot, but a trim never moves the frames a
        clip keeps, so it stays in sync with the shot either way.
        """
        for stacked_diff in stacked_by_base.get(id(base_placed), []):
            clip = stacked_diff.placed
            item = clip.item
            name = clip.name or "stacked clip"
            if not trim_api_available(item) or clip.source_end - clip.source_start < 1:
                set_s = getattr(item, "SetStart", None)
                set_e = getattr(item, "SetEnd", None)
                if callable(set_s) and callable(set_e):
                    bounds = occupancy.setdefault(clip.track_index, [])
                    index = occupancy_index(bounds, clip.record_start)
                    if index >= 0:
                        free_before, free_after = compute_free_space(bounds, index, timeline_start)
                        new_start = clip.record_start + left_change
                        new_end = clip.record_end - right_change
                        if left_change < 0:
                            new_start = max(clip.record_start - free_before, timeline_start, new_start)
                        if right_change < 0:
                            new_end = min(clip.record_end + free_after, new_end)
                        if new_end > new_start and (new_start != clip.record_start or new_end != clip.record_end):
                            try:
                                if new_end > clip.record_end:
                                    set_e(new_end)
                                if new_start != clip.record_start:
                                    set_s(new_start)
                                if new_end < clip.record_end:
                                    set_e(new_end)
                                bounds.pop(index)
                                insert_occupancy(bounds, new_start, new_end)
                                clip.record_start, clip.record_end = new_start, new_end
                                state_box["stacked_synced"] += 1
                            except Exception:
                                pass
                continue
            speed = item_speed_percent(item)
            if speed is not None and abs(speed - 100.0) > 0.01:
                print(f"  '{name}' above '{label}' is retimed ({speed:g}%); "
                      f"it was not trimmed with the shot. Check it by hand.")
                continue
            try:
                left = int(round(item.GetLeftOffset()))
                right = int(round(item.GetRightOffset()))
            except Exception:
                continue
            bounds = occupancy.setdefault(clip.track_index, [])
            index = occupancy_index(bounds, clip.record_start)
            if index < 0:
                continue
            free_before, free_after = compute_free_space(bounds, index,
                                                         timeline_start)
            s_linked = linked_others(item)
            if s_linked:
                # Its audio is trimmed with it and has neighbours of its own.
                for other in s_linked:
                    room = linked_item_room(target, other, timeline_start)
                    if room is None:
                        free_before = free_after = 0
                    else:
                        free_before = min(free_before, room[0])
                        free_after = min(free_after, room[1])
            want_left = left + left_change
            want_right = right + right_change
            new_left = max(want_left, 0, left - free_before) \
                if left_change < 0 else want_left
            new_right = max(want_right, 0, right - free_after) \
                if right_change < 0 else want_right
            duration = clip.record_end - clip.record_start
            if (new_left - left) + (new_right - right) >= duration:
                print(f"  '{name}' above '{label}' would be trimmed away "
                      f"entirely; left as it is.")
                continue
            if (new_left, new_right) == (left, right):
                short_head = new_left - want_left
                short_tail = new_right - want_right
                if not (short_head or short_tail):
                    continue
                ok, achieved = True, (clip.source_start, clip.source_end)
            else:
                ok, a_start, a_end, why = apply_trim(
                    item, left, right, new_left, new_right,
                    (clip.source_start, clip.source_end))
                achieved = (a_start, a_end)
                if not ok:
                    print(f"  '{name}' above '{label}' could not be trimmed "
                          f"with the shot ({why}). Check it by hand.")
                    continue
                short_head = new_left - want_left
                short_tail = new_right - want_right
                bounds.pop(index)
                try:
                    new_start = int(item.GetStart())
                    new_end = new_start + max(1, int(item.GetDuration()))
                except Exception:
                    new_start = clip.record_start + (new_left - left)
                    new_end = clip.record_end - (new_right - right)
                insert_occupancy(bounds, new_start, new_end)
                clip.record_start, clip.record_end = new_start, new_end
                clip.source_start, clip.source_end = achieved

            line = (f"{now_local}{CHANGELOG_SEPARATOR}run {run_no}"
                    f"{CHANGELOG_SEPARATOR}followed '{label}': head "
                    f"{left - new_left:+d}f, tail {right - new_right:+d}f")
            if short_head or short_tail:
                line += (f"{CHANGELOG_SEPARATOR}SHORT of the shot by "
                         f"{short_head}f at the head and {short_tail}f at the "
                         f"tail (no more frames, or no room on its track)")
                state_box["stacked_short"] += 1
            markers = normalised_markers(item)
            note = merge_changelog(previous_update_note(markers), line)
            remove_update_markers(item, markers)
            write_update_marker(
                item, "stacked", run_no, note,
                f"In sync with the shot below (run {run_no})"
                + (" - SHORT" if (short_head or short_tail) else ""))
            state_box["stacked_synced"] += 1
            print(f"  SYNCED '{name}' above '{label}': head "
                  f"{left - new_left:+d}f, tail {right - new_right:+d}f"
                  + (f" - {short_head}f short at the head, {short_tail}f at "
                     f"the tail" if (short_head or short_tail) else ""))

    def _move_item_to_free_track(item, label, src_track, src_start, move_to,
                                 need_start, need_end, min_track,
                                 *, allow_update_track: bool = True) -> Optional[int]:
        """Move `item` onto the lowest free non-locked track > `min_track`."""
        mover = getattr(item, "SetPosition", None)
        if not callable(mover):
            return None
        locked_getter = getattr(target, "GetIsTrackLocked", None)
        chosen = None
        for track in sorted(t for t in occupancy if t > min_track):
            if callable(locked_getter):
                try:
                    if locked_getter("video", track):
                        continue
                except Exception:
                    pass
            if span_is_free(occupancy[track], need_start, need_end):
                chosen = track
                break
        if chosen is None:
            if allow_update_track and state_box["track"] is None:
                chosen = _ensure_update_track()
            else:
                chosen = add_update_track(target, track_name)
                if chosen is not None:
                    occupancy.setdefault(chosen, [])
            if chosen is None or chosen <= min_track:
                return None
            if not span_is_free(occupancy.get(chosen, []), need_start, need_end):
                return None

        try:
            moved = bool(mover({"trackIndex": chosen, "startFrame": move_to},
                               False))
        except Exception:
            moved = False
        landed_track = landed_start = None
        if moved:
            try:
                landed_track = item.GetTrackTypeAndIndex()[1]
                landed_start = int(item.GetStart())
            except Exception:
                landed_track = landed_start = None
        if not moved or landed_track != chosen or landed_start != move_to:
            print(f"  '{label}' could not be moved to V{chosen}; leaving it "
                  f"where it is.")
            if moved:
                try:
                    mover({"trackIndex": src_track, "startFrame": src_start},
                          False)
                except Exception:
                    pass
            return None
        return chosen

    def _lift(item, placed, label, linked, left, right, new_left,
              new_right) -> Optional[tuple]:
        """Move a boxed-in clip up a track; returns (track, move_to) or None."""
        move_to, need_start, need_end = plan_lift(
            placed.record_start, placed.record_end, left, right, new_left,
            new_right, timeline_start)
        if linked and move_to != placed.record_start:
            # The audio would have to shift too, and it has nowhere to go.
            return None
        chosen = _move_item_to_free_track(
            item, label, placed.track_index, placed.record_start,
            move_to, need_start, need_end, placed.track_index,
            allow_update_track=True)
        if chosen is None:
            return None
        return (chosen, move_to)

    def _trim_in_place(diff, state, label, history) -> Optional[str]:
        """Trim the clip where it stands. Returns the outcome, or None to rebuild.

        None covers every case the trim cannot prove safe or cannot do: no trim
        API (pre-21.1.2), a retimed or frozen clip (offsets are not source
        frames there), no room on its own track or on a linked audio track, or
        Resolve refusing. The rebuild path that follows then handles it exactly
        as before — including routing a boxed-in clip to the update track.
        """
        placed = diff.placed
        clip_info = diff.clip_info
        item = placed.item
        if not trim_api_available(item):
            return None
        if placed.source_end - placed.source_start < 1:
            return None
        speed = item_speed_percent(item)
        if speed is not None and abs(speed - 100.0) > 0.01:
            print(f"  '{label}' plays at {speed:g}%, so its handles are not in "
                  f"source frames; rebuilding it instead of trimming.")
            return None
        try:
            left = int(round(item.GetLeftOffset()))
            right = int(round(item.GetRightOffset()))
        except Exception:
            return None
        old_src = (placed.source_start, placed.source_end)
        new_src = (clip_info.start_frame, clip_info.end_frame)
        new_left, new_right, head_need, tail_need = plan_trim(left, right,
                                                              old_src, new_src)

        bounds = occupancy.setdefault(placed.track_index, [])
        index = occupancy_index(bounds, placed.record_start)
        if index < 0:
            return None
        free_before, free_after = compute_free_space(bounds, index, timeline_start)
        linked = linked_others(item)

        def _linked_audio_fits() -> bool:
            for other in linked:
                room = linked_item_room(target, other, timeline_start)
                if room is None or not fits_in_place(room[0], room[1], head_need,
                                                     tail_need):
                    return False
            return True

        # No room where it stands: move the clip itself up a track and trim it
        # there, rather than leaving it and adding a second copy of the shot.
        # ...or, by choice, push the later clips right to open the gap, which
        # keeps everything on its own track and in order.
        lifted_to = None
        lifted_start = placed.record_start
        lifted_stacked: list = []
        shifted_by = 0
        if not fits_in_place(free_before, free_after, head_need, tail_need):
            frames_before = state_box["shift_frames"]
            made_room = (make_room == ROOM_SHIFT and _open_gaps(
                placed, head_need, tail_need, free_before, free_after))
            shifted_by = state_box["shift_frames"] - frames_before
            if shifted_by:
                # Some or all of it moved: the clip's own entry moved with it.
                index = occupancy_index(bounds, placed.record_start)
                if index < 0:
                    return None
                free_before, free_after = compute_free_space(
                    bounds, index, timeline_start)
                lifted_start = placed.record_start
                made_room = made_room and fits_in_place(
                    free_before, free_after, head_need, tail_need)
            if not made_room:
                if linked and not _linked_audio_fits():
                    print(f"  '{label}' has no room on its linked audio track; "
                          f"not lifting or trimming it.")
                    return None
                lifted = _lift(item, placed, label, linked,
                               left, right, new_left, new_right)
                if lifted is None:
                    return None
                lifted_to, lifted_start = lifted
                bounds.pop(index)
                bounds = occupancy.setdefault(lifted_to, [])
                index = None
                # Also lift stacked clips above `placed` that now sit at or below
                # `lifted_to`, preserving their relative vertical order above it.
                base_shift = lifted_start - placed.record_start
                top_track = lifted_to
                for s_diff in sorted(stacked_by_base.get(id(placed), []),
                                     key=lambda d: d.placed.track_index):
                    s_clip = s_diff.placed
                    s_old_track = s_clip.track_index
                    s_old_start = s_clip.record_start
                    s_old_end = s_clip.record_end
                    s_dur = max(1, s_old_end - s_old_start)
                    s_move_to = s_old_start + base_shift
                    s_need_start = min(s_move_to, s_move_to + (new_left - left))
                    s_need_end = max(s_move_to + s_dur,
                                     s_move_to + s_dur - (new_right - right))
                    if s_old_track > top_track and base_shift == 0:
                        s_bounds = occupancy.setdefault(s_old_track, [])
                        s_idx = occupancy_index(s_bounds, s_old_start)
                        if s_idx >= 0:
                            s_before, s_after = compute_free_space(
                                s_bounds, s_idx, timeline_start)
                            if fits_in_place(s_before, s_after,
                                             max(0, left - new_left),
                                             max(0, right - new_right)):
                                top_track = s_old_track
                                continue
                    if linked_others(s_clip.item) and base_shift != 0:
                        # Cannot shift audio cleanly when lifting stacked overlay.
                        lifted_target = None
                    else:
                        lifted_target = _move_item_to_free_track(
                            s_clip.item, s_clip.name or "stacked clip",
                            s_old_track, s_old_start, s_move_to,
                            s_need_start, s_need_end, top_track,
                            allow_update_track=False)
                    if lifted_target is None:
                        for sc, old_t, old_s, old_e, new_t in reversed(lifted_stacked):
                            try:
                                sc.item.SetPosition(
                                    {"trackIndex": old_t, "startFrame": old_s},
                                    False)
                            except Exception:
                                pass
                            nb = occupancy.setdefault(new_t, [])
                            ni = occupancy_index(nb, sc.record_start)
                            if ni >= 0:
                                nb.pop(ni)
                            insert_occupancy(occupancy.setdefault(old_t, []),
                                             old_s, old_e)
                            sc.track_index, sc.record_start, sc.record_end = (
                                old_t, old_s, old_e)
                        try:
                            item.SetPosition({"trackIndex": placed.track_index,
                                              "startFrame": placed.record_start},
                                             False)
                        except Exception:
                            pass
                        insert_occupancy(
                            occupancy.setdefault(placed.track_index, []),
                            placed.record_start, placed.record_end)
                        return None
                    s_bounds = occupancy.setdefault(s_old_track, [])
                    s_idx = occupancy_index(s_bounds, s_old_start)
                    if s_idx >= 0:
                        s_bounds.pop(s_idx)
                    s_new_end = s_move_to + s_dur
                    insert_occupancy(occupancy.setdefault(lifted_target, []),
                                     s_move_to, s_new_end)
                    lifted_stacked.append(
                        (s_clip, s_old_track, s_old_start, s_old_end,
                         lifted_target))
                    s_clip.track_index = lifted_target
                    s_clip.record_start = s_move_to
                    s_clip.record_end = s_new_end
                    top_track = lifted_target

        def _put_back():
            for sc, old_t, old_s, old_e, new_t in reversed(lifted_stacked):
                try:
                    sc.item.SetPosition({"trackIndex": old_t,
                                         "startFrame": old_s}, False)
                except Exception:
                    pass
                nb = occupancy.setdefault(new_t, [])
                ni = occupancy_index(nb, sc.record_start)
                if ni >= 0:
                    nb.pop(ni)
                insert_occupancy(occupancy.setdefault(old_t, []), old_s, old_e)
                sc.track_index, sc.record_start, sc.record_end = (
                    old_t, old_s, old_e)
            if lifted_to is None:
                return
            try:
                item.SetPosition({"trackIndex": placed.track_index,
                                  "startFrame": placed.record_start}, False)
            except Exception:
                pass
            insert_occupancy(occupancy.setdefault(placed.track_index, []),
                             placed.record_start, placed.record_end)

        # Linked audio is trimmed with the video, so it needs the same room on
        # its own track. Resolve would otherwise overwrite the neighbour there.
        if not _linked_audio_fits():
            print(f"  '{label}' has room on its video track but not on its "
                  f"linked audio track; not trimming it.")
            _put_back()
            return None

        ok, achieved_start, achieved_end, why = apply_trim(
            item, left, right, new_left, new_right, old_src)
        if not ok:
            print(f"  '{label}' could not be trimmed in place ({why}); "
                  f"falling back to a rebuild.")
            _put_back()
            return None

        if index is not None:
            bounds.pop(index)
        try:
            new_start = int(item.GetStart())
            new_end = new_start + max(1, int(item.GetDuration()))
        except Exception:
            new_start = lifted_start + (new_left - left)
            new_end = (lifted_start + (placed.record_end - placed.record_start)
                       - (new_right - right))
        insert_occupancy(bounds, new_start, new_end)
        old_track_index = placed.track_index
        if lifted_to is not None:
            placed.track_index = lifted_to
        placed.record_start = new_start
        placed.record_end = new_end

        remove_update_markers(item, state.markers)
        where = "" if lifted_to is None else f", moved to V{lifted_to}"
        write_update_marker(item, diff.kind, run_no, history,
                            f"Updated ({diff.kind}{where}, run {run_no})",
                            _accepted_for(clip_info, achieved_start, achieved_end))
        state_box["trimmed"] += 1
        if lifted_to is None:
            how = (f"after shifting later clips {shifted_by}f right"
                   if shifted_by else "in place")
            print(f"  TRIMMED '{label}' {how}: {old_src[0]}-{old_src[1]} -> "
                  f"{achieved_start}-{achieved_end}; grade and comps untouched.")
        else:
            state_box["lifted"] += 1
            # New shots queue up on the update track from this cursor; keep it
            # clear of anything a lifted clip now reaches.
            if lifted_to == state_box["track"]:
                state_box["cursor"] = max(state_box["cursor"], new_end)
            print(f"  LIFTED '{label}' from V{old_track_index} to "
                  f"V{lifted_to} and trimmed it there: {old_src[0]}-{old_src[1]} "
                  f"-> {achieved_start}-{achieved_end}; grade and comps "
                  f"untouched.")
        _sync_stacked(placed, label, new_left - left, new_right - right)
        return diff.kind

    def _rebuild(diff) -> str:
        placed = diff.placed
        clip_info = diff.clip_info
        state = capture_item_state(placed.item, placed.track_index)
        label = state.name or placed.name or clip_info.media_pool_item.GetName()
        old_src = (placed.source_start, placed.source_end)
        new_src = (clip_info.start_frame, clip_info.end_frame)
        line = format_change_line(now_local, run_no, diff.head_delta,
                                  diff.tail_delta, old_src, new_src)
        history = merge_changelog(previous_update_note(state.markers), line)

        trimmed = _trim_in_place(diff, state, label, history)
        if trimmed is not None:
            return trimmed

        if state.linked_item_count > 0:
            print(f"  SKIP '{label}': it has linked audio. Deleting the video item "
                  f"would orphan it, and re-appending gives no control over the "
                  f"audio track. Update it by hand.")
            _mark_in_place(placed, "manual", f"Needs manual update (run {run_no})",
                           history)
            return "skipped"

        new_record, new_duration, head_need, tail_need = plan_rebuild_placement(
            placed.record_start, old_src, new_src)

        bounds = occupancy.setdefault(placed.track_index, [])
        index = occupancy_index(bounds, placed.record_start)
        if index < 0:
            free_before = free_after = 0
        else:
            free_before, free_after = compute_free_space(bounds, index,
                                                         timeline_start)
        fits = fits_in_place(free_before, free_after, head_need, tail_need)
        may_widen = fits_in_place(free_before, free_after, head_need, tail_need,
                                  REBUILD_FIT_SLACK)

        if state.fusion_comp_count > 0 and protect_graded_clips:
            print(f"  SKIP '{label}': item carries {state.fusion_comp_count} "
                  f"Fusion comp(s) that cannot be preserved without an in-place "
                  f"trim. Untick 'Update only: skip clips with grades, versions "
                  f"or Fusion comps' to rebuild it anyway.")
            _mark_in_place(placed, "manual", f"Needs manual update (run {run_no})",
                           history)
            return "skipped"

        if not fits:
            print(f"  '{label}' needs {head_need}f before and {tail_need}f after "
                  f"but has {free_before}f/{free_after}f — placing the updated "
                  f"version on the update track instead.")
            new_item = _place_on_update_track(
                clip_info, diff.kind, f"Updated (moved, run {run_no})", history,
                restore_state=state, grade_source=placed.item)
            if new_item is None:
                return "failed"
            _mark_in_place(placed, "superseded", f"Superseded (run {run_no})",
                           merge_changelog(
                               previous_update_note(state.markers),
                               f"{now_local}{CHANGELOG_SEPARATOR}run {run_no}"
                               f"{CHANGELOG_SEPARATOR}superseded by the updated "
                               f"copy on '{track_name}'"))
            return "superseded"

        loses_work = (
            state.has_grade
            or state.has_effects
            or state.fusion_comp_count > 0
            or len(state.version_names) > 1
            or len(state.remote_version_names) > 1
        )
        if loses_work and protect_graded_clips:
            print(f"  SKIP '{label}': rebuilding would lose colour grade / "
                  f"{state.fusion_comp_count} Fusion comp(s) / "
                  f"{len(state.version_names)} colour version(s). Untick "
                  f"'Update only: skip clips with grades, versions or Fusion comps' "
                  f"to rebuild it anyway.")
            _mark_in_place(placed, "manual", f"Needs manual update (run {run_no})",
                           history)
            return "skipped"
        if loses_work:
            print(f"  WARNING: '{label}' loses colour grade / "
                  f"{state.fusion_comp_count} Fusion comp(s) / "
                  f"{len(state.version_names)} colour version(s) — "
                  f"they cannot survive a delete and re-append.")

        original_mpi = None
        try:
            original_mpi = placed.item.GetMediaPoolItem()
        except Exception:
            original_mpi = None

        if index >= 0:
            bounds.pop(index)

        # Prefer move-before-delete when SetPosition + CopyAttributes are available:
        # keeps placed.item live during append so grades/effects/fades/ColorGroups
        # transfer across, and rolls back cleanly if append fails.
        set_pos = getattr(placed.item, "SetPosition", None)
        can_move_before_delete = (
            callable(set_pos) and callable(getattr(placed.item, "CopyAttributes", None))
        )
        parked = False
        if can_move_before_delete:
            park_track = _ensure_update_track() or (placed.track_index + 1)
            park_frame = max(state_box["cursor"], placed.record_end) + 10000
            try:
                parked = bool(set_pos(
                    {"trackIndex": park_track, "startFrame": park_frame}, False))
            except Exception:
                parked = False

        if parked:
            item, status, achieved_start, achieved_end = \
                append_clip_with_slip_compensation(
                    media_pool, target, clip_info, video_only=video_only,
                    track_index=placed.track_index, record_frame=new_record,
                    timeline_fps=timeline_fps, allow_widening=may_widen)
            if item is None:
                print(f"  ERROR: re-append failed for '{label}' (status {status}); "
                      f"moving the original clip back intact.")
                try:
                    set_pos({"trackIndex": placed.track_index, "startFrame": placed.record_start}, False)
                except Exception:
                    pass
                if index >= 0:
                    insert_occupancy(bounds, placed.record_start, placed.record_end)
                return "failed"
            _copy_item_attributes_and_extras(placed.item, item, video_only=video_only)
            try:
                target.DeleteClips([placed.item], False)
            except Exception:
                print(f"  WARNING: could not remove temporary parked clip for '{label}'.")
        else:
            try:
                deleted = target.DeleteClips([placed.item], False)
            except Exception:
                deleted = False
            if not deleted:
                print(f"  ERROR: DeleteClips failed for '{label}'; leaving it alone.")
                if index >= 0:
                    insert_occupancy(bounds, placed.record_start, placed.record_end)
                return "failed"

            item, status, achieved_start, achieved_end = \
                append_clip_with_slip_compensation(
                    media_pool, target, clip_info, video_only=video_only,
                    track_index=placed.track_index, record_frame=new_record,
                    timeline_fps=timeline_fps, allow_widening=may_widen)

            if item is None:
                print(f"  ERROR: re-append failed for '{label}' (status {status}); "
                      f"restoring the previous version.")
                rollback = ClipInfo(media_pool_item=original_mpi or clip_info.media_pool_item,
                                    start_frame=old_src[0], end_frame=old_src[1])
                back, back_status, _bs, _be = append_clip_with_slip_compensation(
                    media_pool, target, rollback, video_only=video_only,
                    track_index=placed.track_index, record_frame=placed.record_start,
                    timeline_fps=timeline_fps, allow_widening=False)
                if back is None:
                    print(f"  ERROR: rollback ALSO failed for '{label}'. The clip is "
                          f"gone from the timeline. Re-add "
                          f"{old_src[0]}-{old_src[1]} on track "
                          f"{placed.track_index} at frame {placed.record_start}.")
                else:
                    _record_placement(back, placed.track_index, placed.record_start)
                    restore_item_state(back, state, old_src[0], old_src[1],
                                       skip_customdata_prefix=None)
                return "failed"

        _record_placement(item, placed.track_index, new_record)
        restored = restore_item_state(item, state, new_src[0], new_src[1],
                                      UPDATE_MARKER_PREFIX)
        if restored["markers_dropped"]:
            print(f"  {restored['markers_dropped']} marker(s) on '{label}' fell "
                  f"outside the new range and were not restored.")
        _annotate_new(item, clip_info,
                      skip_existing_name=bool(state.name),
                      existing_markers=normalised_markers(item))
        write_update_marker(item, diff.kind, run_no, history,
                            f"Updated ({diff.kind}, run {run_no})",
                            _accepted_for(clip_info, achieved_start, achieved_end,
                                          end_exclusive=True))
        return diff.kind

    total_steps = len(changed) + len(added) + len(removed)
    step = 0

    print(f"Applying {len(changed)} range change(s)...")
    for diff in changed:
        step += 1
        _p(f"Updating: {diff.placed.name or diff.identity}", step, total_steps)
        outcome = _rebuild(diff)
        tally[outcome] = tally.get(outcome, 0) + 1

    print(f"Adding {len(added)} new shot(s)...")
    for diff in added:
        step += 1
        name = diff.clip_info.media_pool_item.GetName()
        _p(f"Adding: {name}", step, total_steps)
        note = (f"{now_local}{CHANGELOG_SEPARATOR}run {run_no}"
                f"{CHANGELOG_SEPARATOR}new shot"
                f"{CHANGELOG_SEPARATOR}"
                f"{diff.clip_info.start_frame}-{diff.clip_info.end_frame}")
        item = _place_on_update_track(diff.clip_info, "new",
                                      f"New (run {run_no})", note)
        tally["new" if item is not None else "failed"] += 1

    print(f"Marking {len(removed)} shot(s) that are no longer used...")
    for diff in removed:
        step += 1
        _p(f"Marking unused: {diff.placed.name or diff.identity}", step, total_steps)
        markers = normalised_markers(diff.placed.item)
        note = merge_changelog(
            previous_update_note(markers),
            f"{now_local}{CHANGELOG_SEPARATOR}run {run_no}"
            f"{CHANGELOG_SEPARATOR}no longer used in any source timeline")
        remove_update_markers(diff.placed.item, markers)
        if write_update_marker(diff.placed.item, "dropped", run_no, note,
                               f"No longer used (run {run_no})"):
            tally["dropped"] += 1

    if close_gaps_after_shorten and (tally.get("shortened", 0) > 0 or tally.get("both", 0) > 0):
        del_gaps = getattr(target, "DeleteGaps", None)
        if callable(del_gaps):
            try:
                if del_gaps():
                    print("  Closed gaps left by shortened clip(s) (Timeline.DeleteGaps).")
            except Exception as exc:
                print(f"  WARNING: DeleteGaps failed: {exc}")

    # ---- record the run ---------------------------------------------------
    run_record = {
        "n": run_no,
        "utc": now_utc,
        "track": state_box["track"],
        "track_name": track_name if state_box["track"] else "",
        "unchanged": counts.get("unchanged", 0),
        "extended": tally.get("extended", 0),
        "shortened": tally.get("shortened", 0),
        "both": tally.get("both", 0),
        "new": tally.get("new", 0),
        "superseded": tally.get("superseded", 0),
        "dropped": tally.get("dropped", 0),
        "skipped": tally.get("skipped", 0),
        "failed": tally.get("failed", 0),
        "sources": [timeline_source_record(n, t)["uid"] for n, t in unique_sources],
    }
    if forked:
        run_record["forked"] = True
    _save_manifest(run_record)

    # Sit the run marker at the start of what this run added, so the ruler reads
    # as a changelog. Offset 0 is the manifest badge, hence lower=1.
    preferred_run_frame = 1
    if state_box["first_new_record"] is not None:
        preferred_run_frame = max(
            1, timeline_marker_offset(target, state_box["first_new_record"]))
    run_marker_frame = first_free_frame(normalised_markers(target),
                                        preferred_run_frame, lower=1)
    if run_marker_frame >= 0:
        try:
            target.AddMarker(
                run_marker_frame, RUN_MARKER_COLOR,
                f"Update run {run_no} - {now_local}",
                (f"{tally.get('extended', 0)} extended, "
                 f"{tally.get('shortened', 0)} shortened, "
                 f"{tally.get('both', 0)} both ends, "
                 f"{tally.get('new', 0)} new, "
                 f"{tally.get('superseded', 0)} superseded, "
                 f"{tally.get('dropped', 0)} no longer used, "
                 f"{tally.get('skipped', 0)} skipped, "
                 f"{tally.get('failed', 0)} failed.\nSources: "
                 + ", ".join(n for n, _t in unique_sources)),
                1, RUN_MARKER_PREFIX + json.dumps(
                    {"v": 1, "run": run_no, "utc": now_utc},
                    sort_keys=True, separators=(",", ":")),
            )
        except Exception:
            pass

    print("")
    print(f"=== Update run {run_no} complete ===")
    for key in ("extended", "shortened", "both", "new", "superseded", "dropped",
                "skipped", "failed"):
        print(f"  {key:<11} {tally.get(key, 0)}")
    if changed:
        print(f"  ({state_box['trimmed']} of the range changes were trimmed "
              f"without a rebuild, keeping their grade - "
              f"{state_box['lifted']} of them after moving the clip up a "
              f"track for room; the rest were rebuilt or copied.)")
    if state_box["stacked_synced"]:
        print(f"  {state_box['stacked_synced']} clip(s) stacked above a changed "
              f"shot were trimmed with it"
              + (f"; {state_box['stacked_short']} ended up SHORTER than their "
                 f"shot and are marked" if state_box["stacked_short"] else "")
              + ".")
    if state_box["shifts"]:
        print(f"  Later clips were shifted right {state_box['shifts']} time(s), "
              f"{state_box['shift_frames']}f in total, to open gaps. Timeline "
              f"ruler markers do not move with clips, so markers from earlier "
              f"runs may no longer sit over the clips they were placed at.")
    if tally.get("failed"):
        print("  Check the log above for the clips that failed.")
    _p("Done!", 1, 1)
    print("Done!")
    return {
        "mode": MODE_UPDATE,
        "target": target_name,
        "run_no": run_no,
        "dry_run": False,
        "nothing_to_do": False,
        "counts": dict(counts),
        "tally": dict(tally),
        "state": dict(state_box),
    }


# ---------------------------------------------------------------------------
# Progress UI
# ---------------------------------------------------------------------------

class ProgressUI:
    """Modeless progress window built with Resolve's UIManager.

    Fusion's UI doesn't tick during blocking Python — we call Fusion:Wait(0)
    after each update to flush pending events so the window stays responsive.
    If Wait isn't available, the label/slider values still update; refresh
    happens on the next natural event-loop tick.
    """

    def __init__(self) -> None:
        try:
            self.fu = fu  # noqa: F821
            self.ui = self.fu.UIManager
            self.disp = bmd.UIDispatcher(self.ui)  # noqa: F821
            self.win = self.disp.AddWindow({
                "ID": "GenAllClipsProgress",
                "WindowTitle": "Generate All Clips Timeline PRO — Progress",
                "Geometry": [150, 150, 520, 120],
                "Spacing": 8,
            }, [
                self.ui.VGroup({"ID": "root"}, [
                    self.ui.Label({"ID": "StageLabel", "Text": "Starting..."}),
                    self.ui.Slider({
                        "ID": "ProgressBar",
                        "Integer": True,
                        "Minimum": 0,
                        "Maximum": 100,
                        "Value": 0,
                    }),
                    self.ui.Label({"ID": "CounterLabel", "Text": ""}),
                ]),
            ])
            self.itm = self.win.GetItems()
            self.win.Show()
            self._tick()
            self._ok = True
        except Exception as e:
            print(f"Progress UI unavailable: {e}")
            self._ok = False

    def set(self, stage: str, current: int = 0, total: int = 0) -> None:
        if not self._ok:
            return
        try:
            self.itm["StageLabel"].Text = stage
            if total > 0:
                pct = int(100 * current / total) if total else 0
                if pct < 0:
                    pct = 0
                elif pct > 100:
                    pct = 100
                self.itm["ProgressBar"].Value = pct
                self.itm["CounterLabel"].Text = f"{current} / {total}  ({pct}%)"
            else:
                self.itm["ProgressBar"].Value = 0
                self.itm["CounterLabel"].Text = ""
        except Exception:
            pass
        self._tick()

    def _tick(self) -> None:
        try:
            fusion = getattr(self, "fu", None)
            if fusion is not None:
                fusion.Wait(0)
        except Exception:
            pass

    def close(self) -> None:
        if not self._ok:
            return
        try:
            self.win.Hide()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# UI Dialog
# ---------------------------------------------------------------------------

def build_and_show_ui() -> Optional[dict]:
    """Build the UI dialog and return user selections, or None if cancelled."""
    # fu and bmd are pre-injected globals in Resolve's scripting environment
    ui = fu.UIManager  # noqa: F821
    disp = bmd.UIDispatcher(ui)  # noqa: F821
    width, height = 560, 680

    # Look at the current timeline up front so update mode can say what it would
    # be updating, and offer the settings the timeline was last built with.
    target_label = "Update mode acts on the current timeline (none open)"
    recorded_settings: dict = {}
    _manifest = None
    try:
        _project = resolve.GetProjectManager().GetCurrentProject()  # noqa: F821
        _target = _project.GetCurrentTimeline() if _project else None
    except Exception:
        _target = None
    if _target is not None:
        try:
            _manifest, _store = read_manifest(_target)
            _name = _target.GetName()
        except Exception:
            _manifest, _name = None, "?"
        if _manifest:
            recorded_settings = _manifest.get("settings") or {}
            target_label = (
                f"Update target: '{_name}' - managed, run "
                f"{_manifest.get('run_counter', 0)}, "
                f"{len(_manifest.get('sources') or [])} source timeline(s)")
        else:
            target_label = (f"Update target: '{_name}' - not managed yet; pick a "
                            f"source that includes the current selection to adopt it")
    has_manifest = bool(_manifest)

    saved_prefs: dict = {}
    try:
        raw_prefs = fu.GetData(PREFS_KEY)  # noqa: F821
        if isinstance(raw_prefs, dict):
            saved_prefs = raw_prefs
    except Exception:
        saved_prefs = {}

    win = disp.AddWindow({
        "ID": "MyWin",
        "WindowTitle": "Generate All Clips Timeline PRO",
        "Geometry": [100, 100, width, height],
        "Spacing": 10,
    }, [
        ui.VGroup({"ID": "root"}, [
            ui.HGroup({}, [
                ui.Label({"ID": "modeLabel", "Text": "Mode:"}),
                ui.ComboBox({"ID": "mode"}),
            ]),
            ui.Label({"ID": "targetLabel", "Text": target_label}),
            ui.HGroup({}, [
                ui.Label({"ID": "sourceTimelinesLabel",
                          "Text": "Update Sources:"}),
                ui.ComboBox({
                    "ID": "sourceTimelines",
                    "ToolTip": (
                        "Which source timelines an update re-reads.\n\n"
                        "Recorded in timeline: the ones stored on the All Clips "
                        "timeline when it was last built or updated.\n\n"
                        "Current selection: the timelines selected in the Media "
                        "Pool. Use this to adopt a timeline that has no record "
                        "of its sources.\n\n"
                        "Recorded + current selection: both, which is how you "
                        "add a new reel to an existing All Clips timeline."
                    ),
                }),
            ]),
            ui.HGroup({"ID": "dst"}, [
                ui.Label({"ID": "DstLabel", "Text": "New Timeline Name"}),
                ui.LineEdit({
                    "ID": "DstTimelineName",
                    "Text": "All_Sources",
                    "PlaceholderText": "All_Sources",
                }),
            ]),
            ui.HGroup({}, [
                ui.Label({"ID": "selectionMethodLabel", "Text": "Select Timelines By:"}),
                ui.ComboBox({"ID": "selectionMethod", "Text": "Current Selection"}),
            ]),
            ui.HGroup({}, [
                ui.Label({"ID": "sortingMethodLabel", "Text": "Sort Clips By:"}),
                ui.ComboBox({"ID": "sortingMethod", "Text": "Source Name"}),
            ]),
            ui.HGroup({}, [
                ui.Label({
                    "ID": "ConnectionThresholdLabel",
                    "Text": "Connection Threshold (Frames)",
                }),
                ui.LineEdit({
                    "ID": "ConnectionThreshold",
                    "Text": str(DEFAULT_CONNECTION_THRESHOLD),
                    "PlaceholderText": str(DEFAULT_CONNECTION_THRESHOLD),
                }),
            ]),
            ui.HGroup({}, [
                ui.Label({
                    "ID": "pullHandlesLabel",
                    "Text": "Pull Handles (Frames per side)",
                }),
                ui.SpinBox({
                    "ID": "pullHandles",
                    "Minimum": 0,
                    "Maximum": 500,
                    "Value": DEFAULT_PULL_HANDLES,
                    "ToolTip": (
                        "Extra head/tail handles (in frames per side) to include "
                        "around every shot's merged source range, clamped to "
                        "available media bounds."
                    ),
                }),
            ]),
            ui.CheckBox({"ID": "includeDisabledItems", "Text": "Include Disabled Clips"}),
            ui.CheckBox({
                "ID": "videoOnly",
                "Text": "Video Only (No Audio)",
                "Checked": True,
            }),
            ui.CheckBox({
                "ID": "markDuplicates",
                "Text": "Mark Duplicate Clips with Colored Markers",
                "Checked": True,
            }),
            ui.CheckBox({
                "ID": "markRetimedClips",
                "Text": "Mark Retimed Clips with Red Markers",
                "Checked": True,
            }),
            ui.CheckBox({
                "ID": "useXmlRetime",
                "Text": "Use XML for Precise Retime Detection",
                "Checked": True,
            }),
            ui.CheckBox({
                "ID": "importClipNames",
                "Text": "Import Clip Names from Source Timelines",
                "Checked": False,
            }),
            ui.CheckBox({
                "ID": "preserveTrackLayout",
                "Text": "Preserve Source Track Layout",
                "Checked": False,
            }),
            ui.CheckBox({
                "ID": "mergeBySourceFile",
                "Text": "Merge Clips by Source File Path (across MediaPool entries)",
                "Checked": True,
                "ToolTip": (
                    "When ON (default): clips that reference the same source "
                    "file on disk are merged into one max-length entry, even "
                    "if Resolve sees them as separate Media Pool items "
                    "(different MediaIds). This is the common case when each "
                    "source timeline was prepped or round-tripped separately "
                    "and the same file ended up imported into the bin under "
                    "two entries. The Media Pool item with the widest source "
                    "range is used for the merged clip so AppendToTimeline "
                    "can place the full range.\n\n"
                    "When OFF: clips are bucketed strictly by MediaId. Two "
                    "imports of the same file stay separate on the output "
                    "timeline. Use this only if you intentionally want "
                    "duplicate Media Pool entries kept distinct (e.g. you "
                    "rely on sub-clips being treated as their own sources)."
                ),
            }),
            ui.HGroup({}, [
                ui.Label({"ID": "makeRoomLabel",
                          "Text": "Update only: make room by"}),
                ui.ComboBox({
                    "ID": "makeRoom",
                    "ToolTip": (
                        "What to do when a shot got longer but has no free "
                        "space next to it, which is the normal case on a "
                        "gapless All Clips timeline. Either way it stays the "
                        "same clip and keeps its grade.\n\n"
                        "Shift later clips: every clip after it, on every "
                        "track, is pushed right to open the gap. Shots stay on "
                        "their tracks and in order, but everything after the "
                        "shot changes timecode, and ruler markers do not "
                        "move with the clips.\n\n"
                        "Move the clip up a track: only that shot moves, to "
                        "the first track above it with room. Nothing else "
                        "changes position."
                    ),
                }),
            ]),
            ui.CheckBox({
                "ID": "syncStacked",
                "Text": "Update only: keep clips stacked exactly above a shot in sync with it",
                "Checked": True,
                "ToolTip": (
                    "For clips you placed on a higher track exactly over a "
                    "shot - same in and out on the timeline - such as a "
                    "published plate conformed over its source.\n\n"
                    "When ON (default): such a clip is not reported as no "
                    "longer used. When its shot gets longer, shorter or is "
                    "moved, it is trimmed and moved the same way. If its media "
                    "has too few frames it grows as far as it can and is "
                    "marked as short; it still stays in sync with the shot.\n\n"
                    "When OFF: clips that are not in any source timeline are "
                    "marked as no longer used, wherever they sit."
                ),
            }),
            ui.CheckBox({
                "ID": "protectGradedClips",
                "Text": "Update only: skip clips with grades, versions or Fusion comps",
                "Checked": True,
                "ToolTip": (
                    "On Resolve 21.1.2 and later a changed clip is trimmed in "
                    "place and keeps its grade, versions and Fusion comps, so "
                    "this option does not apply to it.\n\n"
                    "It applies when a clip cannot be trimmed - an older "
                    "Resolve, a retimed clip, or a trim Resolve refuses - and "
                    "has to be deleted and re-appended instead. Its name, "
                    "colour, flags and markers are put back, but its grade, "
                    "extra versions and Fusion comps cannot be.\n\n"
                    "When ON (default): such a clip carrying a grade, Fusion "
                    "comp or extra colour version is left alone and marked "
                    "for manual attention instead.\n\n"
                    "When OFF: it is rebuilt anyway and that work is lost."
                ),
            }),
            ui.CheckBox({
                "ID": "expandCompounds",
                "Text": "Expand compound clips",
                "Checked": True,
                "ToolTip": (
                    "When ON (default): descends into compound clips on source "
                    "timelines and collects their underlying camera originals "
                    "clipped to the compound clip's used range."
                ),
            }),
            ui.CheckBox({
                "ID": "closeGaps",
                "Text": "Update only: close gaps after shortening",
                "Checked": False,
                "ToolTip": (
                    "When ON: calls Timeline.DeleteGaps() after an update run "
                    "that shortened clips. Ripples timeline timecode."
                ),
            }),
            ui.CheckBox({
                "ID": "dryRun",
                "Text": "Update only: dry run (report the plan, change nothing)",
                "Checked": False,
                "ToolTip": (
                    "Prints exactly what would be extended, shortened, added "
                    "and marked unused, and writes nothing at all.\n\n"
                    "Resolve's undo stack is not scriptable, so an update "
                    "cannot be undone as a single step. Run this first."
                ),
            }),
            ui.HGroup({"ID": "buttons"}, [
                ui.Button({"ID": "cancelButton", "Text": "Cancel"}),
                ui.Button({"ID": "goButton", "Text": "Go"}),
            ]),
        ]),
    ])

    run_export = {"value": False}

    def on_close(ev):
        disp.ExitLoop()
        run_export["value"] = False

    def on_cancel(ev):
        print("Cancel Clicked")
        disp.ExitLoop()
        run_export["value"] = False

    def on_go(ev):
        print("Go Clicked")
        disp.ExitLoop()
        run_export["value"] = True

    win.On.MyWin.Close = on_close
    win.On.cancelButton.Clicked = on_cancel
    win.On.goButton.Clicked = on_go

    itm = win.GetItems()

    mode_items = [MODE_CREATE, MODE_UPDATE]
    source_items = [label for label, _value in SOURCE_MODES]
    room_items = [label for label, _value in ROOM_MODES]
    selection_items = ["Current Selection", "Current Bin"]
    sorting_items = [
        "Source Name", "Source Inpoint", "Inpoint on Timeline", "Reel Name", "None"
    ]

    for item_label in mode_items:
        itm["mode"].AddItem(item_label)
    for label in source_items:
        itm["sourceTimelines"].AddItem(label)
    for label in room_items:
        itm["makeRoom"].AddItem(label)
    for label in selection_items:
        itm["selectionMethod"].AddItem(label)
    for label in sorting_items:
        itm["sortingMethod"].AddItem(label)

    def _set(widget_id: str, attr: str, value) -> None:
        """UIManager silently ignores some properties on some builds."""
        try:
            setattr(itm[widget_id], attr, value)
        except Exception:
            pass

    def _set_combo(widget_id: str, target_text: str, items_list: list) -> None:
        if target_text in items_list:
            _set(widget_id, "CurrentIndex", items_list.index(target_text))

    # Restore saved preferences first, then apply timeline-context auto-defaults.
    if "dst_timeline_name" in saved_prefs:
        _set("DstTimelineName", "Text", str(saved_prefs["dst_timeline_name"]))
    if "connection_threshold" in saved_prefs:
        _set("ConnectionThreshold", "Text",
             str(max(0, int(saved_prefs["connection_threshold"]))))
    if "pull_handles" in saved_prefs:
        _set("pullHandles", "Value", max(0, int(saved_prefs["pull_handles"])))
    if "selection_method" in saved_prefs:
        _set_combo("selectionMethod", saved_prefs["selection_method"],
                   selection_items)
    if "sorting_method" in saved_prefs:
        _set_combo("sortingMethod", saved_prefs["sorting_method"],
                   sorting_items)
    if "make_room_label" in saved_prefs:
        _set_combo("makeRoom", saved_prefs["make_room_label"], room_items)
    for widget_id, pref_key in (
        ("includeDisabledItems", "allow_disabled_clips"),
        ("videoOnly", "video_only"),
        ("markDuplicates", "mark_duplicates"),
        ("markRetimedClips", "mark_retimed_clips"),
        ("useXmlRetime", "use_xml_retime"),
        ("importClipNames", "import_clip_names"),
        ("preserveTrackLayout", "preserve_track_layout"),
        ("mergeBySourceFile", "merge_by_source_file"),
        ("syncStacked", "sync_stacked"),
        ("protectGradedClips", "protect_graded_clips"),
        ("expandCompounds", "expand_compounds"),
        ("closeGaps", "close_gaps_after_shorten"),
        ("dryRun", "dry_run"),
    ):
        if pref_key in saved_prefs:
            _set(widget_id, "Checked", bool(saved_prefs[pref_key]))

    if has_manifest:
        _set_combo("mode", MODE_UPDATE, mode_items)
        _set_combo("sourceTimelines", SOURCE_MODES[0][0], source_items)
    else:
        _set_combo("mode", MODE_CREATE, mode_items)
        _set_combo("sourceTimelines", SOURCE_MODES[1][0], source_items)

    prefilled = {"done": False}

    def on_mode(ev):
        updating = itm["mode"].CurrentText == MODE_UPDATE
        # Create-only: an update never renames, re-sorts or re-blocks a timeline
        # that already exists and that the user has since worked on.
        for widget_id in ("DstTimelineName", "sortingMethod", "preserveTrackLayout"):
            _set(widget_id, "Enabled", not updating)
        for widget_id in ("sourceTimelines", "makeRoom", "syncStacked",
                          "protectGradedClips", "dryRun"):
            _set(widget_id, "Enabled", updating)
        if updating and recorded_settings and not prefilled["done"]:
            # Offer the settings this timeline was last built with: changing the
            # connection threshold between runs reshapes nearly every merged
            # range, which would read as "everything changed".
            prefilled["done"] = True
            threshold_value = str(recorded_settings.get(
                "connection_threshold", DEFAULT_CONNECTION_THRESHOLD))
            _set("ConnectionThreshold", "Text", threshold_value)
            _set("ConnectionThreshold", "PlainText", threshold_value)
            if "pull_handles" in recorded_settings:
                try:
                    _set("pullHandles", "Value",
                         max(0, int(recorded_settings["pull_handles"])))
                except (TypeError, ValueError):
                    pass
            for widget_id, key in (
                ("includeDisabledItems", "allow_disabled_clips"),
                ("videoOnly", "video_only"),
                ("markDuplicates", "mark_duplicates"),
                ("markRetimedClips", "mark_retimed_clips"),
                ("useXmlRetime", "use_xml_retime"),
                ("importClipNames", "import_clip_names"),
                ("mergeBySourceFile", "merge_by_source_file"),
            ):
                if key in recorded_settings:
                    _set(widget_id, "Checked", bool(recorded_settings[key]))

    win.On.mode.CurrentIndexChanged = on_mode
    on_mode(None)

    win.Show()
    disp.RunLoop()
    win.Hide()

    if not run_export["value"]:
        return None

    def _read_text(widget_id: str, default: str = "") -> str:
        w = itm[widget_id]
        for attr in ("Text", "PlainText"):
            try:
                val = getattr(w, attr, None)
            except Exception:
                val = None
            if val is not None:
                return str(val)
        return default

    timeline_name = _read_text("DstTimelineName", "All_Sources").strip() or "All_Sources"

    threshold_text = _read_text("ConnectionThreshold", str(DEFAULT_CONNECTION_THRESHOLD))
    try:
        threshold = max(0, int(threshold_text))
    except (ValueError, TypeError):
        threshold = DEFAULT_CONNECTION_THRESHOLD

    try:
        pull_handles = max(0, int(itm["pullHandles"].Value))
    except (ValueError, TypeError, AttributeError):
        pull_handles = DEFAULT_PULL_HANDLES

    source_label = itm["sourceTimelines"].CurrentText
    source_mode = dict(SOURCE_MODES).get(source_label, "Recorded")

    result = {
        "mode": itm["mode"].CurrentText,
        "source_selection_mode": source_mode,
        "dst_timeline_name": timeline_name,
        "selection_method": itm["selectionMethod"].CurrentText,
        "sorting_method": itm["sortingMethod"].CurrentText,
        "connection_threshold": threshold,
        "pull_handles": pull_handles,
        "allow_disabled_clips": itm["includeDisabledItems"].Checked,
        "video_only": itm["videoOnly"].Checked,
        "mark_duplicates": itm["markDuplicates"].Checked,
        "mark_retimed_clips": itm["markRetimedClips"].Checked,
        "use_xml_retime": itm["useXmlRetime"].Checked,
        "import_clip_names": itm["importClipNames"].Checked,
        "preserve_track_layout": itm["preserveTrackLayout"].Checked,
        "merge_by_source_file": itm["mergeBySourceFile"].Checked,
        "protect_graded_clips": itm["protectGradedClips"].Checked,
        "expand_compounds": itm["expandCompounds"].Checked,
        "close_gaps_after_shorten": itm["closeGaps"].Checked,
        "make_room": dict(ROOM_MODES).get(itm["makeRoom"].CurrentText, ROOM_SHIFT),
        "sync_stacked": itm["syncStacked"].Checked,
        "dry_run": itm["dryRun"].Checked,
    }
    try:
        prefs_to_save = dict(result)
        prefs_to_save["make_room_label"] = itm["makeRoom"].CurrentText
        fu.SetData(PREFS_KEY, prefs_to_save)  # noqa: F821
    except Exception:
        pass
    return result


def show_summary_ui(summary: dict, log_text: str) -> None:
    """Display a scrollable post-run summary dialog with TXT/CSV report export."""
    ui = fu.UIManager  # noqa: F821
    disp = bmd.UIDispatcher(ui)  # noqa: F821

    mode = summary.get("mode", "")
    target = summary.get("target", "timeline")
    headline = f"{mode} — '{target}'"
    if summary.get("dry_run"):
        headline += " (DRY RUN)"
    elif summary.get("nothing_to_do"):
        headline += " (No changes needed)"

    report_lines = [headline]
    if "counts" in summary and isinstance(summary["counts"], dict):
        for k, v in summary["counts"].items():
            report_lines.append(f"  plan {k}: {v}")
    if "tally" in summary and isinstance(summary["tally"], dict):
        for k, v in summary["tally"].items():
            report_lines.append(f"  applied {k}: {v}")
    for key in ("placed", "total_requested", "duplicates", "retime_count",
                "unfixed_slip"):
        if key in summary:
            report_lines.append(f"  {key}: {summary[key]}")
    full_report = "\n".join(report_lines) + "\n\n" + (log_text or "")

    win = disp.AddWindow({
        "ID": "SummaryWin",
        "WindowTitle": "Generate All Clips Timeline PRO — Run Summary",
        "Geometry": [140, 140, 680, 480],
        "Spacing": 8,
    }, [
        ui.VGroup({"ID": "root"}, [
            ui.Label({"ID": "headlineLabel", "Text": headline}),
            ui.TextEdit({
                "ID": "logView",
                "Text": full_report,
                "PlainText": full_report,
                "ReadOnly": True,
                "LineWrapMode": "NoWrap",
            }),
            ui.HGroup({"ID": "buttons", "Weight": 0}, [
                ui.Button({"ID": "saveTxtButton", "Text": "Save TXT..."}),
                ui.Button({"ID": "saveCsvButton", "Text": "Save CSV..."}),
                ui.HGap(0, 1),
                ui.Button({"ID": "closeButton", "Text": "Close"}),
            ]),
        ]),
    ])

    def _safe_name(name: str) -> str:
        return "".join(ch if ch.isalnum() or ch in ("-", "_") else "_"
                       for ch in str(name)) or "all_clips"

    def on_save_txt(ev):
        try:
            default_path = os.path.join(
                os.path.expanduser("~"), f"{_safe_name(target)}_report.txt")
            path = fu.RequestFile(  # noqa: F821
                os.path.dirname(default_path), os.path.basename(default_path),
                {"FReqB_Saving": True})
            if path:
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(full_report)
        except Exception as exc:
            print(f"Could not save TXT report: {exc}")

    def on_save_csv(ev):
        try:
            default_path = os.path.join(
                os.path.expanduser("~"), f"{_safe_name(target)}_report.csv")
            path = fu.RequestFile(  # noqa: F821
                os.path.dirname(default_path), os.path.basename(default_path),
                {"FReqB_Saving": True})
            if path:
                with open(path, "w", encoding="utf-8", newline="") as fh:
                    writer = csv.writer(fh)
                    writer.writerow(["section", "metric", "value"])
                    writer.writerow(["meta", "mode", mode])
                    writer.writerow(["meta", "target", target])
                    for section in ("counts", "tally", "state"):
                        block = summary.get(section)
                        if isinstance(block, dict):
                            for k, v in block.items():
                                writer.writerow([section, k, v])
                    for key in ("run_no", "dry_run", "nothing_to_do", "placed",
                                "total_requested", "duplicates", "retime_count",
                                "unfixed_slip"):
                        if key in summary:
                            writer.writerow(["meta", key, summary[key]])
        except Exception as exc:
            print(f"Could not save CSV report: {exc}")

    def on_close(ev):
        disp.ExitLoop()

    win.On.SummaryWin.Close = on_close
    win.On.closeButton.Clicked = on_close
    win.On.saveTxtButton.Clicked = on_save_txt
    win.On.saveCsvButton.Clicked = on_save_csv

    win.Show()
    disp.RunLoop()
    win.Hide()


class _TeeStream:
    """Mirror stdout writes to both the original console and a StringIO buffer."""

    def __init__(self, primary, mirror: io.StringIO) -> None:
        self.primary = primary
        self.mirror = mirror

    def write(self, data: str) -> int:
        self.mirror.write(data)
        if self.primary is not None:
            try:
                return self.primary.write(data)
            except Exception:
                pass
        return len(data)

    def flush(self) -> None:
        if self.primary is not None:
            try:
                self.primary.flush()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

def main():
    """Script entry point: show UI, collect parameters, run the chosen workflow."""
    params = build_and_show_ui()
    if params is None:
        return

    mode = params.get("mode", MODE_CREATE)
    shared = (
        "selection_method", "connection_threshold", "allow_disabled_clips",
        "video_only", "mark_duplicates", "mark_retimed_clips", "use_xml_retime",
        "import_clip_names", "merge_by_source_file",
    )

    log_buf = io.StringIO()
    tee = _TeeStream(sys.stdout, log_buf)
    summary = None
    progress = ProgressUI()
    try:
        with contextlib.redirect_stdout(tee):
            if mode == MODE_UPDATE:
                call = {key: params[key] for key in shared}
                call["source_selection_mode"] = params["source_selection_mode"]
                call["protect_graded_clips"] = params["protect_graded_clips"]
                call["make_room"] = params["make_room"]
                call["sync_stacked"] = params["sync_stacked"]
                call["expand_compounds"] = params.get("expand_compounds", True)
                call["close_gaps_after_shorten"] = params.get("close_gaps_after_shorten", False)
                call["dry_run"] = params["dry_run"]
                call["pull_handles"] = params.get(
                    "pull_handles", DEFAULT_PULL_HANDLES)
                summary = run_update_workflow(progress=progress, **call)
            else:
                call = {key: params[key] for key in shared}
                call["dst_timeline_name"] = params["dst_timeline_name"]
                call["sorting_method"] = params["sorting_method"]
                call["preserve_track_layout"] = params["preserve_track_layout"]
                call["expand_compounds"] = params.get("expand_compounds", True)
                call["pull_handles"] = params.get(
                    "pull_handles", DEFAULT_PULL_HANDLES)
                summary = run_workflow(progress=progress, **call)
    finally:
        progress.close()

    if isinstance(summary, dict):
        try:
            show_summary_ui(summary, log_buf.getvalue())
        except Exception:
            pass


main()
