#!/usr/bin/env python
#
# Copy Clip to Nuke - part of ResolveConformTools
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
Copy Clip to Nuke
Version: 1.6

Copies the selected DaVinci Resolve timeline clip's file path, editorial data,
and metadata into a Nuke-ready format on the clipboard.

Clip source priority:
  1. The clip(s) selected in the timeline (Timeline.GetSelectedClips(), added in
     DaVinci Resolve 21.0.4). Topmost video track wins when exporting one clip,
     or all selected video clips when "Export all selected video clips" is on.
  2. The clip under the playhead, on older builds or when nothing is selected.

Two output modes:
  - Python (Script Editor): Full setup including Nuke project settings
    (format, FPS, frame range). Paste into Nuke's Script Editor and execute.
  - TCL (Node Graph Paste): Nuke node paste format. Paste directly into
    the Node Graph with Ctrl+V / Cmd+V.

Both modes create: Read -> ModifyMetaData -> ShotSetup group.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Optional

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_HANDLES = 12
DEFAULT_COLORSPACE = "ARRI LogC4"
DEFAULT_FORMAT_NAME = "Plate"
DEFAULT_START_FRAME = 1001

PREFS_KEY = "ResolveConformTools.CopyClipToNuke"

# Only files with an image-sequence extension use trailing-digit `####` inference.
IMAGE_SEQ_EXTS = frozenset({
    ".exr", ".dpx", ".tif", ".tiff", ".png", ".jpg", ".jpeg", ".tga",
    ".cin", ".ari", ".dng", ".jp2", ".j2k", ".hdr",
})

COLORSPACE_PRESETS = [
    "ARRI LogC4",
    "ARRI LogC3 (EI800)",
    "REDLog3G10 / REDWideGamutRGB",
    "S-Log3 / S-Gamut3.Cine",
    "ACEScg",
    "linear",
    "sRGB",
]


# ---------------------------------------------------------------------------
# Resolve Bootstrap
# ---------------------------------------------------------------------------

def _get_resolve():
    """Return the DaVinci Resolve handle or None if unavailable."""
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
    import builtins
    if hasattr(builtins, "bmd"):
        try:
            return builtins.bmd.scriptapp("Resolve")
        except Exception:
            pass
    return None


def _get_fusion():
    res = _get_resolve()
    if res is not None:
        try:
            return res.Fusion()
        except Exception:
            pass
    return globals().get("fu")


# ---------------------------------------------------------------------------
# Data Classes
# ---------------------------------------------------------------------------

@dataclass
class ClipData:
    """All data extracted from the selected DaVinci Resolve timeline item."""
    file_path: str
    nuke_path: str
    reel_name: str
    width: int
    height: int
    fps: float
    first_frame: int
    last_frame: int
    start_frame: int
    end_frame: int
    start_tc: int
    end_tc: int
    shot_name: str = ""
    timeline_fps: float = 0.0
    drop_frame: bool = False
    is_retimed: bool = False
    retime_speed: float = 100.0
    editorial_metadata: dict = field(default_factory=dict)


@dataclass
class NukeSettings:
    """User-configurable settings from the UI dialog."""
    handles: int = DEFAULT_HANDLES
    colorspace: str = DEFAULT_COLORSPACE
    format_name: str = DEFAULT_FORMAT_NAME
    clear_existing_nodes: bool = False
    set_project_settings: bool = True
    output_mode: str = "Python"
    export_all_selected: bool = False
    use_clip_name: bool = False


@dataclass
class ItemPick:
    """The single timeline item chosen for export, plus how it was chosen."""
    item: object
    label: str            # human-readable source, printed before the dialog
    selected_count: int   # video clips in the selection; 0 = playhead fallback


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def _parse_fps(val) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    m = re.match(r"(\d+(?:\.\d+)?)", s)
    if not m:
        return None
    try:
        fps = float(m.group(1))
        return fps if fps > 0 else None
    except ValueError:
        return None


def format_timecode(frames: int, fps: float, drop_frame: bool = False) -> str:
    """Convert a frame count to HH:MM:SS:FF (or ;FF when drop-frame) string."""
    frame = max(0, int(frames))
    nominal = max(1, int(round(float(fps))))
    if drop_frame and nominal in (30, 60):
        drop = 2 if nominal == 30 else 4
        fpm = nominal * 60 - drop
        fp10 = fpm * 10 + drop
        d, m = divmod(frame, fp10)
        if m > drop:
            m += drop * ((m - drop) // fpm)
        adj = d * (nominal * 600) + m
        f = adj % nominal
        s = (adj // nominal) % 60
        mn = ((adj // nominal) // 60) % 60
        h = ((adj // nominal) // 3600) % 24
        return f"{h:02d}:{mn:02d}:{s:02d};{f:02d}"
    total_seconds = frame // nominal
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    seconds = total_seconds % 60
    remaining_frames = frame % nominal
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}:{remaining_frames:02d}"


def _sanitize_nuke_name(raw: str, fallback: str = "Shot") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", (raw or "").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"{fallback}_{cleaned}" if cleaned else fallback
    return cleaned


def _tcl_quote(value: str) -> str:
    """Quote a string safely for a Nuke TCL node knob."""
    escaped = (
        str(value)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )
    return f'"{escaped}"'


def _tcl_meta_value(value: str) -> str:
    """Format a ModifyMetaData value safely for Nuke TCL script syntax."""
    s = str(value).replace("\\", "/").replace("{", "\\{").replace("}", "\\}").replace('"', '\\"')
    if any(ch.isspace() for ch in s) or s == "":
        return "{" + s + "}"
    return s


def copy_to_clipboard(text: str) -> bool:
    """Copy text to the system clipboard. Returns True on success."""
    payload = text.encode("utf-8")
    try:
        if os.name == "nt":
            fd, tmp_path = tempfile.mkstemp(suffix=".txt")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                quoted = tmp_path.replace("'", "''")
                subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                     f"Get-Content -Raw -Encoding UTF8 -LiteralPath '{quoted}'"
                     f" | Set-Clipboard"],
                    check=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            finally:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
        elif sys.platform == "darwin":
            subprocess.run(["pbcopy"], input=payload, check=True)
        else:
            candidates = []
            if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
                candidates.append(["wl-copy"])
            if shutil.which("xclip"):
                candidates.append(["xclip", "-selection", "clipboard"])
            if shutil.which("xsel"):
                candidates.append(["xsel", "--clipboard", "--input"])
            if not candidates:
                candidates.append(["xclip", "-selection", "clipboard"])
            last_err = None
            for cmd in candidates:
                try:
                    subprocess.run(cmd, input=payload, check=True)
                    return True
                except Exception as exc:
                    last_err = exc
            if last_err is not None:
                raise last_err
        return True
    except Exception as e:
        print(f"Error copying to clipboard: {e}")
        return False


# ---------------------------------------------------------------------------
# Settings Persistence (per-project via fu.SetData / fu.GetData)
# ---------------------------------------------------------------------------

def _prefs_key(project) -> str:
    """Return a project-scoped preferences key."""
    project_id = ""
    try:
        project_id = project.GetUniqueId()
    except Exception:
        pass
    if project_id:
        return f"{PREFS_KEY}.{project_id}"
    return PREFS_KEY


def save_settings(project, settings: NukeSettings) -> None:
    """Persist the current UI settings for this project."""
    try:
        key = _prefs_key(project)
        fusion = _get_fusion()
        if fusion is None:
            return
        fusion.SetData(f"{key}.handles", settings.handles)
        fusion.SetData(f"{key}.colorspace", settings.colorspace)
        fusion.SetData(f"{key}.format_name", settings.format_name)
        fusion.SetData(f"{key}.clear_existing_nodes", settings.clear_existing_nodes)
        fusion.SetData(f"{key}.set_project_settings", settings.set_project_settings)
        fusion.SetData(f"{key}.output_mode", settings.output_mode)
        fusion.SetData(f"{key}.export_all_selected", settings.export_all_selected)
        fusion.SetData(f"{key}.use_clip_name", settings.use_clip_name)
    except Exception as e:
        print(f"  Could not save settings: {e}")


def has_saved_settings(project) -> bool:
    """Check whether settings have been previously saved for this project."""
    try:
        key = _prefs_key(project)
        fusion = _get_fusion()
        if fusion is None:
            return False
        return fusion.GetData(f"{key}.output_mode") is not None
    except Exception:
        return False


def load_settings(project) -> NukeSettings:
    """Load previously saved settings for this project, falling back to defaults."""
    settings = NukeSettings()
    try:
        key = _prefs_key(project)
        fusion = _get_fusion()
        if fusion is None:
            return settings

        val = fusion.GetData(f"{key}.handles")
        if val is not None:
            settings.handles = max(0, int(val))

        val = fusion.GetData(f"{key}.colorspace")
        if val is not None:
            settings.colorspace = str(val)

        val = fusion.GetData(f"{key}.format_name")
        if val is not None:
            settings.format_name = str(val)

        val = fusion.GetData(f"{key}.clear_existing_nodes")
        if val is not None:
            settings.clear_existing_nodes = bool(val)

        val = fusion.GetData(f"{key}.set_project_settings")
        if val is not None:
            settings.set_project_settings = bool(val)

        val = fusion.GetData(f"{key}.output_mode")
        if val is not None:
            settings.output_mode = str(val)

        val = fusion.GetData(f"{key}.export_all_selected")
        if val is not None:
            settings.export_all_selected = bool(val)

        val = fusion.GetData(f"{key}.use_clip_name")
        if val is not None:
            settings.use_clip_name = bool(val)
    except Exception as e:
        print(f"  Could not load saved settings, using defaults: {e}")

    return settings


# ---------------------------------------------------------------------------
# Timeline Clip Selection
# ---------------------------------------------------------------------------

def _as_list(value) -> list:
    """Normalise a Resolve list-returning API result into a Python list."""
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [v for v in value if v is not None]
    return [value]


def get_selected_timeline_items(timeline) -> list:
    """Return the user's timeline selection, or [] when unavailable.

    Timeline.GetSelectedClips() was added in DaVinci Resolve 21.0.4. Older
    builds resolve the unknown attribute to None instead of raising
    AttributeError, so probe with getattr + callable() before calling.
    """
    getter = getattr(timeline, "GetSelectedClips", None) if timeline else None
    if not callable(getter):
        return []
    try:
        return _as_list(getter())
    except Exception:
        return []


def _video_track_index(item) -> Optional[int]:
    """1-based video track index for a timeline item, or None if not video."""
    getter = getattr(item, "GetTrackTypeAndIndex", None)
    if not callable(getter):
        return None
    try:
        track_type, track_index = getter()
    except Exception:
        return None
    if track_type != "video":
        return None
    try:
        return int(track_index)
    except (TypeError, ValueError):
        return None


def pick_export_items(timeline, multi: bool = False) -> list[ItemPick]:
    """Choose selected video timeline item(s), or fall back to the playhead.

    When multi=False, returns at most 1 ItemPick (topmost track first, then
    earliest start). When multi=True, returns all selected video clips sorted
    in edit order (earliest start, then lowest track index).
    """
    selected = get_selected_timeline_items(timeline)

    if selected:
        candidates = []
        for item in selected:
            type_getter = getattr(item, "GetType", None)
            if callable(type_getter):
                try:
                    item_type = str(type_getter() or "").lower()
                except Exception:
                    item_type = ""
                if item_type and item_type != "video":
                    continue
            track_index = _video_track_index(item)
            if track_index is None:
                continue
            try:
                start = int(item.GetStart())
            except Exception:
                continue
            candidates.append((track_index, start, item))

        if candidates:
            if multi:
                candidates.sort(key=lambda c: (c[1], c[0]))
                return [
                    ItemPick(
                        item=it,
                        label=f"timeline selection (V{ti} @ frame {st})",
                        selected_count=len(candidates),
                    )
                    for ti, st, it in candidates
                ]
            # Single-item mode: topmost track wins, ties broken by earliest start.
            candidates.sort(key=lambda c: (-c[0], c[1]))
            track_index, start, item = candidates[0]
            dropped = len(selected) - len(candidates)
            if len(candidates) > 1:
                print(f"Note: {len(candidates)} video clips selected in the "
                      f"timeline - exporting the topmost one (V{track_index}).")
            if dropped:
                print(f"Note: ignored {dropped} selected item(s) that are not "
                      f"on a video track.")
            return [ItemPick(
                item=item,
                label=f"timeline selection (V{track_index} @ frame {start})",
                selected_count=len(candidates),
            )]

        print(f"Note: {len(selected)} timeline item(s) selected, but none are "
              f"on a video track - falling back to the playhead.")

    current = timeline.GetCurrentVideoItem()
    if current:
        if not selected:
            print("Note: nothing selected in the timeline - using the clip "
                  "under the playhead.")
        return [ItemPick(item=current, label="clip under the playhead",
                         selected_count=0)]
    return []


def pick_export_item(timeline) -> Optional[ItemPick]:
    """Choose the one timeline item to export (topmost selected video or playhead)."""
    picks = pick_export_items(timeline, multi=False)
    return picks[0] if picks else None


# ---------------------------------------------------------------------------
# Resolve Data Extraction
# ---------------------------------------------------------------------------

_EDITORIAL_TRANSFORM_DEFAULTS = {
    "Pan": 0.0,
    "Tilt": 0.0,
    "ZoomX": 1.0,
    "ZoomY": 1.0,
    "RotationAngle": 0.0,
    "AnchorPointX": 0.0,
    "AnchorPointY": 0.0,
    "CropLeft": 0.0,
    "CropRight": 0.0,
    "CropTop": 0.0,
    "CropBottom": 0.0,
    "Opacity": 100.0,
    "Distortion": 0.0,
}


def _extract_editorial_metadata(timeline_item) -> dict:
    """Read non-default Transform/Crop/Flip/Opacity via TimelineItem.GetProperties()."""
    props = None
    getter = getattr(timeline_item, "GetProperties", None)
    if callable(getter):
        try:
            res = getter()
            if isinstance(res, dict):
                props = res
        except Exception:
            props = None
    if props is None:
        pg = getattr(timeline_item, "GetProperty", None)
        if callable(pg):
            try:
                res = pg()
                if isinstance(res, dict):
                    props = res
            except Exception:
                props = None
    if not props:
        return {}
    meta: dict = {}
    for key, default_val in _EDITORIAL_TRANSFORM_DEFAULTS.items():
        if key not in props:
            continue
        raw = props[key]
        if raw in (None, ""):
            continue
        try:
            fval = float(raw)
        except (TypeError, ValueError):
            continue
        if abs(fval - default_val) > 1e-4:
            meta[f"resolve/{key[0].lower() + key[1:]}"] = f"{fval:g}"
    for key in ("FlipX", "FlipY"):
        if props.get(key):
            meta[f"resolve/{key[0].lower() + key[1:]}"] = "true"
    return meta


def _read_clip_properties_batch(media_pool_item) -> dict:
    """Fetch all non-empty clip properties in one IPC call when supported."""
    getter = getattr(media_pool_item, "GetClipProperty", None)
    if not callable(getter):
        return {}
    try:
        res = getter(None, {"skipEmpty": True})
        if isinstance(res, dict):
            return res
    except TypeError:
        pass
    except Exception:
        pass
    try:
        res = getter()
        if isinstance(res, dict):
            return res
    except Exception:
        pass
    return {}


def get_selected_clip_data(timeline, timeline_item) -> Optional[ClipData]:
    """Extract all clip data from the chosen timeline item.

    Returns None if the item has no media pool item (e.g. generators,
    compound clips) or if required properties cannot be read.
    """
    cc_getter = getattr(timeline_item, "GetCompoundClip", None)
    if callable(cc_getter):
        try:
            cc = cc_getter()
        except Exception:
            cc = None
        if cc is not None:
            try:
                cc_name = cc.GetName() or timeline_item.GetName() or "Compound"
            except Exception:
                cc_name = "Compound"
            print(f"Error: '{cc_name}' is a Compound Clip. Open or decompose it "
                  "to export its underlying plate(s) to Nuke.")
            return None

    media_pool_item = timeline_item.GetMediaPoolItem()
    if media_pool_item is None:
        print("Error: The chosen timeline clip has no media pool item "
              "(generators and compound clips are not supported).")
        return None

    clip_props = _read_clip_properties_batch(media_pool_item)

    def _cp(key: str):
        if clip_props:
            return clip_props.get(key)
        return media_pool_item.GetClipProperty(key)

    file_path = _cp("File Path")
    if not file_path:
        print("Error: Could not read File Path from the selected clip.")
        return None

    # Convert backslashes to forward slashes for Nuke
    nuke_path = file_path.replace("\\", "/")

    # -- Reel name ----------------------------------------------------------
    reel_name = _cp("Reel Name") or ""
    if not reel_name:
        base_name = os.path.splitext(os.path.basename(file_path))[0]
        m = re.match(r"([A-Z]\d+[A-Z]\d+_\d+_[A-Z]+)", base_name)
        reel_name = m.group(1) if m else base_name

    # -- Resolution ---------------------------------------------------------
    width: Optional[int] = None
    height: Optional[int] = None
    resolution = _cp("Resolution")
    if resolution:
        m = re.match(r"(\d+)\s*x\s*(\d+)", str(resolution))
        if m:
            width, height = int(m.group(1)), int(m.group(2))

    if width is None:
        width, height = 1920, 1080
        print("  Warning: Could not read resolution. "
              f"Using default {width}x{height}.")

    # -- FPS & Drop-frame ---------------------------------------------------
    raw_tl_fps = None
    df_raw = ""
    tl_settings_fn = getattr(timeline, "GetSettings", None)
    tl_settings = None
    if callable(tl_settings_fn):
        try:
            res = tl_settings_fn()
            if isinstance(res, dict):
                tl_settings = res
        except Exception:
            tl_settings = None
    if tl_settings is not None:
        raw_tl_fps = tl_settings.get("timelineFrameRate")
        df_raw = str(tl_settings.get("timelineDropFrameTimecode") or "")
    else:
        try:
            raw_tl_fps = timeline.GetSetting("timelineFrameRate")
        except Exception:
            raw_tl_fps = None
        try:
            df_raw = str(timeline.GetSetting("timelineDropFrameTimecode") or "")
        except Exception:
            df_raw = ""
    timeline_fps = _parse_fps(raw_tl_fps)
    df_flag = df_raw in ("1", "True", "true") or (
        isinstance(raw_tl_fps, str) and "df" in raw_tl_fps.lower()
    )

    clip_fps = _parse_fps(_cp("FPS"))
    if clip_fps is None and timeline_fps is not None:
        clip_fps = timeline_fps
        print(f"  FPS: {clip_fps} (from the timeline frame rate)")
    if clip_fps is None:
        clip_fps = 24.0
        print(f"  Warning: Could not read FPS. Using default {clip_fps}.")
    if timeline_fps is None:
        timeline_fps = clip_fps

    # -- Frame range --------------------------------------------------------
    first_frame = 1
    last_frame: Optional[int] = None

    frame_match = re.search(r"\[(\d+)-(\d+)\]", nuke_path)
    if frame_match:
        first_str, last_str = frame_match.group(1), frame_match.group(2)
        first_frame = int(first_str)
        last_frame = int(last_str)
        padding = max(len(first_str), len(last_str))
        hashes = "#" * padding
        nuke_path = re.sub(r"\[\d+-\d+\]", hashes, nuke_path)
    else:
        ext = os.path.splitext(nuke_path)[1].lower()
        matched_seq_digits = False
        if ext in IMAGE_SEQ_EXTS:
            # Detect trailing frame number before the extension ONLY on image sequences.
            num_match = re.search(r"(\d+)(?=\.\w+$)", nuke_path)
            if num_match:
                frame_str = num_match.group(1)
                first_frame = int(frame_str)
                padding = len(frame_str)
                hashes = "#" * padding
                nuke_path = (nuke_path[:num_match.start()]
                             + hashes
                             + nuke_path[num_match.end():])
                matched_seq_digits = True

        seq_dur: Optional[int] = None
        for prop in ("Frames", "Full Duration", "Duration"):
            val = _cp(prop)
            if val:
                try:
                    seq_dur = int(val)
                    break
                except (ValueError, TypeError):
                    continue

        if matched_seq_digits:
            if seq_dur is not None and seq_dur > 0:
                last_frame = first_frame + seq_dur - 1
            else:
                last_frame = first_frame
        elif seq_dur is not None:
            last_frame = seq_dur

        if last_frame is None:
            last_frame = first_frame + 999
            print("  Warning: Could not determine clip length. Using default.")

    # -- Editorial frames ---------------------------------------------------
    start_tc = int(timeline_item.GetStart())
    end_tc = int(timeline_item.GetEnd())
    left_offset = int(timeline_item.GetLeftOffset())
    start_frame = (first_frame - 1) + left_offset
    end_frame = start_frame + (end_tc - start_tc)

    # -- Shot name & retime status ------------------------------------------
    shot_name = ""
    try:
        shot_name = str(timeline_item.GetName() or "").strip()
    except Exception:
        shot_name = ""

    is_retimed = False
    retime_speed = 100.0
    speed_getter = getattr(timeline_item, "GetSpeed", None)
    if callable(speed_getter):
        try:
            sp = speed_getter()
            if isinstance(sp, dict) and sp.get("Percentage") is not None:
                retime_speed = float(sp["Percentage"])
                if abs(retime_speed - 100.0) > 0.05:
                    is_retimed = True
        except Exception:
            pass
    if not is_retimed:
        try:
            src_s = timeline_item.GetSourceStartFrame()
            src_e = timeline_item.GetSourceEndFrame()
            tl_dur = end_tc - start_tc
            if src_s is not None and src_e is not None and tl_dur > 0:
                src_span = int(src_e) - int(src_s)
                if src_span < 0 or abs(abs(src_span) - tl_dur) > 2:
                    is_retimed = True
                    retime_speed = (src_span / tl_dur) * 100.0
        except Exception:
            pass

    editorial_meta = _extract_editorial_metadata(timeline_item)
    if editorial_meta:
        summary_pairs = ", ".join(f"{k}={v}" for k, v in editorial_meta.items())
        print(f"  Warning: Editorial transform/repo present on '{shot_name or reel_name}': "
              f"{summary_pairs} (stamped into ModifyMetaData).")

    return ClipData(
        file_path=file_path,
        nuke_path=nuke_path,
        reel_name=reel_name,
        width=width,
        height=height,
        fps=clip_fps,
        first_frame=first_frame,
        last_frame=last_frame,
        start_frame=start_frame,
        end_frame=end_frame,
        start_tc=start_tc,
        end_tc=end_tc,
        shot_name=shot_name,
        timeline_fps=timeline_fps,
        drop_frame=df_flag,
        is_retimed=is_retimed,
        retime_speed=retime_speed,
        editorial_metadata=editorial_meta,
    )


# ---------------------------------------------------------------------------
# Nuke Python Generator
# ---------------------------------------------------------------------------

def _node_names_for_clip(clip: ClipData, settings: NukeSettings, idx: Optional[int] = None) -> tuple[str, str, str]:
    """Return (read_name, meta_name, group_name) for one exported clip chain."""
    if settings.use_clip_name and clip.shot_name:
        suffix = _sanitize_nuke_name(clip.shot_name, "Shot")
        if idx is not None and idx > 1:
            suffix = f"{suffix}_{idx}"
        return f"Read_{suffix}", f"ModifyMetaData_{suffix}", f"ShotSetup_{suffix}"
    n = 1 if idx is None else idx
    group_name = "ShotSetup" if idx is None else f"ShotSetup{n}"
    return f"ReadFromResolve{n}", f"ModifyMetaData{n}", group_name


def _python_clip_chain_sections(clip: ClipData, settings: NukeSettings,
                                idx: Optional[int] = None) -> list[str]:
    """Generate Python code creating Read -> ModifyMetaData -> ShotSetup for one clip."""
    read_name, meta_name, group_name = _node_names_for_clip(clip, settings, idx)
    var_suf = "" if idx is None else f"_{idx}"
    read_var = f"read{var_suf}"
    meta_var = f"metadata_node{var_suf}"
    group_var = f"group{var_suf}"

    meta_pairs = [f"{{set exr/reelName {_tcl_meta_value(clip.reel_name)}}}",
                  f"{{set exr/owner {_tcl_meta_value(clip.reel_name)}}}"]
    if settings.use_clip_name and clip.shot_name:
        meta_pairs.append(f"{{set exr/shotName {_tcl_meta_value(clip.shot_name)}}}")
    for mkey, mval in (clip.editorial_metadata or {}).items():
        meta_pairs.append(f"{{set {mkey} {_tcl_meta_value(str(mval))}}}")
    meta_script_literal = json.dumps("\n".join(meta_pairs))

    return [
        f"""\
# Create Read node ({read_name})
{read_var} = nuke.createNode("Read")
{read_var}["file"].setValue({json.dumps(clip.nuke_path)})
{read_var}["first"].setValue({clip.first_frame})
{read_var}["last"].setValue({clip.last_frame})
{read_var}["origfirst"].setValue({clip.first_frame})
{read_var}["origlast"].setValue({clip.last_frame})
{read_var}["colorspace"].setValue({json.dumps(settings.colorspace)})
{read_var}["name"].setValue({json.dumps(read_name)})
""",
        f"""\
# Create ModifyMetaData node ({meta_name})
{meta_var} = None
try:
    {meta_var} = nuke.createNode("ModifyMetaData")
    {meta_var}.setName({json.dumps(meta_name)})
    {meta_var}["metadata"].fromScript({meta_script_literal})
    print("Created ModifyMetaData node")
except Exception as e:
    print(f"Error creating ModifyMetaData node: {{e}}")
""",
        f"""\
# Create ShotSetup group ({group_name})
{group_var} = nuke.createNode("Group")
{group_var}.setName({json.dumps(group_name)})

# Connect node chain
{read_var}.setInput(0, None)
if {meta_var} is not None:
    {meta_var}.setInput(0, {read_var})
    {group_var}.setInput(0, {meta_var})
else:
    {group_var}.setInput(0, {read_var})

# Build group internals
{group_var}.begin()

# Group knobs
tab = nuke.Tab_Knob("Shotdata", "Shot Settings")
{group_var}.addKnob(tab)

length_from_input = nuke.Boolean_Knob("length_from_input", "Input Length")
{group_var}.addKnob(length_from_input)

inpoint = nuke.Int_Knob("inpoint", "")
inpoint.setTooltip("Source first frame.")
{group_var}.addKnob(inpoint)
inpoint.setExpression("[value length_from_input] > 0 ? first_frame : Input1.firstframe")

outpoint = nuke.Int_Knob("outpoint", "")
{group_var}.addKnob(outpoint)
outpoint.setExpression("[value length_from_input] > 0 ? last_frame : Input1.lastframe")

firstframe_link = nuke.Link_Knob("firstframe_1", "First Frame")
firstframe_link.setLink("Input1.firstframe")
{group_var}.addKnob(firstframe_link)

lastframe_link = nuke.Link_Knob("lastframe", "Last Frame")
lastframe_link.setLink("Input1.lastframe")
{group_var}.addKnob(lastframe_link)

handles_link = nuke.Link_Knob("handles", "Included Handles")
handles_link.setLink("Input1.handles")
{group_var}.addKnob(handles_link)

addhandles_link = nuke.Link_Knob("addhandles", "Add Handles")
addhandles_link.setLink("Input1.addhandles")
{group_var}.addKnob(addhandles_link)

metadatafilter_link = nuke.Link_Knob("metadatafilter", "search metadata for")
metadatafilter_link.setLink("ViewMetaData1.metadatafilter")
{group_var}.addKnob(metadatafilter_link)

# Input node
input_node = nuke.createNode("Input")
input_node.setName("Input1")

tab_input = nuke.Tab_Knob("Shotdata", "Shot Settings")
input_node.addKnob(tab_input)

firstframe_knob = nuke.Int_Knob("firstframe", "First Frame")
input_node.addKnob(firstframe_knob)
input_node["firstframe"].setValue({clip.start_frame})

lastframe_knob = nuke.Int_Knob("lastframe", "Last Frame")
input_node.addKnob(lastframe_knob)
input_node["lastframe"].setValue({clip.end_frame})

handles_knob = nuke.Int_Knob("handles", "Included Handles")
input_node.addKnob(handles_knob)

addhandles_knob = nuke.Int_Knob("addhandles", "Add Handles")
input_node.addKnob(addhandles_knob)
input_node["addhandles"].setValue({settings.handles})

# FrameRange nodes
original_range = nuke.createNode("FrameRange")
original_range.setName("OriginalFramerange")
original_range["first_frame"].setExpression("parent.Input1.first_frame")
original_range["last_frame"].setExpression("parent.Input1.last_frame")
original_range["disable"].setExpression("!parent.length_from_input")

custom_range = nuke.createNode("FrameRange")
custom_range.setName("CustomFramerange")
custom_range["first_frame"].setExpression("parent.Input1.firstframe+1")
custom_range["last_frame"].setExpression("parent.Input1.lastframe")
custom_range["disable"].setExpression("parent.length_from_input")

# TimeOffset node
time_offset = nuke.createNode("TimeOffset")
time_offset.setName("TimeOffset")
time_offset["time_offset"].setExpression("(parent.length_from_input < 1 ? -parent.CustomFramerange.knob.first_frame+1001 : -parent.OriginalFramerange.knob.first_frame+1001)-Input1.handles")

setup_tab = nuke.Tab_Knob("setup", "Setup")
time_offset.addKnob(setup_tab)
handles_to = nuke.Int_Knob("handles", "Handles")
time_offset.addKnob(handles_to)
time_offset["handles"].setExpression("parent.Input1.handles")

# Target FrameRange
target_range = nuke.createNode("FrameRange")
target_range.setName("TargetRange")
target_range["first_frame"].setExpression("input.first_frame-Input1.addhandles")
target_range["last_frame"].setExpression("input.last_frame+Input1.addhandles")

# ViewMetaData
view_metadata = nuke.createNode("ViewMetaData")
view_metadata.setName("ViewMetaData1")
view_metadata["metadatafilter"].setValue("timecode")

# Output
output = nuke.createNode("Output")
output.setName("Output1")

{group_var}.end()
""",
    ]


def generate_nuke_python(clip: ClipData, settings: NukeSettings) -> str:
    """Generate Nuke Python code for a single clip for the Script Editor."""
    return generate_nuke_python_multi([clip], settings)


def generate_nuke_python_multi(clips: list[ClipData], settings: NukeSettings) -> str:
    """Generate Nuke Python code for one or more clips for the Script Editor."""
    if not clips:
        return ""
    sections: list[str] = ["import nuke\n"]

    if settings.clear_existing_nodes:
        sections.append(
            "# Clear existing nodes\n"
            "for n in nuke.allNodes():\n"
            "    nuke.delete(n)\n"
        )

    if settings.set_project_settings:
        primary = clips[0]
        max_clip_len = max(max(1, c.end_frame - c.start_frame) for c in clips)
        first = DEFAULT_START_FRAME - settings.handles
        last = DEFAULT_START_FRAME + max_clip_len - 1 + settings.handles
        fmt_name_safe = re.sub(r"\s+", "_", (settings.format_name or DEFAULT_FORMAT_NAME).strip()) or DEFAULT_FORMAT_NAME
        format_str = f"{primary.width} {primary.height} {fmt_name_safe}"

        sections.append(f"""\
def modify_project_settings():
    print("Modifying project settings...")

    # Set frame range
    nuke.root()["first_frame"].setValue({first})
    print("Set first_frame to {first}")

    nuke.root()["last_frame"].setValue({last})
    print("Set last_frame to {last}")

    # Set FPS
    nuke.root()["fps"].setValue({primary.fps})
    print("Set fps to {primary.fps}")

    # Create and set format
    try:
        format_string = {json.dumps(format_str)}
        nuke.addFormat(format_string)
        nuke.root()["format"].setValue({json.dumps(fmt_name_safe)})
        print("Set project format to " + {json.dumps(fmt_name_safe)})
    except Exception as e:
        print(f"Error setting format: {{e}}")

    print("Project settings modification completed")

modify_project_settings()
""")

    multi = len(clips) > 1
    for i, clip in enumerate(clips, start=1):
        sections.extend(_python_clip_chain_sections(clip, settings, idx=i if multi else None))

    sections.append("""\
# Arrange nodes
nuke.autoplace_all()

# Close all node panels
for node in nuke.allNodes():
    try:
        node.hideControlPanel()
    except Exception:
        pass

print("Nuke setup created successfully")
""")
    return "\n".join(sections)


# ---------------------------------------------------------------------------
# Nuke TCL Generator
# ---------------------------------------------------------------------------

def _tcl_clip_chain_lines(clip: ClipData, settings: NukeSettings,
                          idx: Optional[int] = None, xpos: int = 0) -> list[str]:
    """Generate Nuke TCL lines for one Read -> ModifyMetaData -> ShotSetup chain."""
    read_name, meta_name, group_name = _node_names_for_clip(clip, settings, idx)
    lines: list[str] = []

    # Read node
    lines.append("Read {")
    lines.append(" inputs 0")
    lines.append(f" file {_tcl_quote(clip.nuke_path)}")
    lines.append(f" first {clip.first_frame}")
    lines.append(f" last {clip.last_frame}")
    lines.append(f" origfirst {clip.first_frame}")
    lines.append(f" origlast {clip.last_frame}")
    lines.append(" origset true")
    lines.append(f" colorspace {_tcl_quote(settings.colorspace)}")
    lines.append(f" name {_tcl_quote(read_name)}")
    lines.append(" selected true")
    lines.append(f" xpos {xpos}")
    lines.append(" ypos 0")
    lines.append("}")

    # ModifyMetaData node
    lines.append("ModifyMetaData {")
    lines.append(" metadata {")
    lines.append(f"  {{set exr/reelName {_tcl_meta_value(clip.reel_name)}}}")
    lines.append(f"  {{set exr/owner {_tcl_meta_value(clip.reel_name)}}}")
    if settings.use_clip_name and clip.shot_name:
        lines.append(f"  {{set exr/shotName {_tcl_meta_value(clip.shot_name)}}}")
    for mkey, mval in (clip.editorial_metadata or {}).items():
        lines.append(f"  {{set {mkey} {_tcl_meta_value(str(mval))}}}")
    lines.append(" }")
    lines.append(f" name {_tcl_quote(meta_name)}")
    lines.append(" selected true")
    lines.append(f" xpos {xpos}")
    lines.append(" ypos 100")
    lines.append("}")

    # ShotSetup group
    lines.append("Group {")
    lines.append(f" name {_tcl_quote(group_name)}")
    lines.append(" selected true")
    lines.append(' addUserKnob {20 Shotdata l "Shot Settings"}')
    lines.append(' addUserKnob {6 length_from_input l "Input Length" +STARTLINE}')
    lines.append(' addUserKnob {3 inpoint l "" t "Source first frame." -STARTLINE}')
    lines.append(' inpoint {{"\\[value length_from_input] > 0 ? first_frame : Input1.firstframe"}}')
    lines.append(' addUserKnob {3 outpoint l "" -STARTLINE}')
    lines.append(' outpoint {{"\\[value length_from_input] > 0 ? last_frame : Input1.lastframe"}}')
    lines.append(' addUserKnob {41 firstframe_1 l "First Frame" T Input1.firstframe}')
    lines.append(' addUserKnob {41 lastframe l "Last Frame" T Input1.lastframe}')
    lines.append(' addUserKnob {41 handles l "Included Handles" T Input1.handles}')
    lines.append(' addUserKnob {41 addhandles l "Add Handles" T Input1.addhandles}')
    lines.append(' addUserKnob {41 shownmetadata l "" +STARTLINE T ViewMetaData1.shownmetadata}')
    lines.append(' addUserKnob {41 metadatafilter l "search metadata for" T ViewMetaData1.metadatafilter}')
    lines.append(f" xpos {xpos}")
    lines.append(" ypos 200")
    lines.append("}")

    # Input node (inside group)
    lines.append(" Input {")
    lines.append("  inputs 0")
    lines.append("  name Input1")
    lines.append("  xpos -29")
    lines.append('  addUserKnob {20 Shotdata l "Shot Settings"}')
    lines.append('  addUserKnob {3 firstframe l "First Frame"}')
    lines.append(f"  firstframe {clip.start_frame}")
    lines.append('  addUserKnob {3 lastframe l "Last Frame" -STARTLINE}')
    lines.append(f"  lastframe {clip.end_frame}")
    lines.append('  addUserKnob {3 handles l "Included Handles"}')
    lines.append('  addUserKnob {3 addhandles l "Add Handles"}')
    lines.append(f"  addhandles {settings.handles}")
    lines.append(" }")

    # OriginalFramerange
    lines.append(" FrameRange {")
    lines.append("  first_frame {{parent.Input1.first_frame}}")
    lines.append("  last_frame {{parent.Input1.last_frame}}")
    lines.append('  time ""')
    lines.append("  name OriginalFramerange")
    lines.append("  xpos -29")
    lines.append("  ypos 56")
    lines.append("  disable {{!parent.length_from_input}}")
    lines.append(" }")

    # CustomFramerange
    lines.append(" FrameRange {")
    lines.append("  first_frame {{parent.Input1.firstframe+1}}")
    lines.append("  last_frame {{parent.Input1.lastframe}}")
    lines.append('  time ""')
    lines.append("  name CustomFramerange")
    lines.append("  xpos -29")
    lines.append("  ypos 101")
    lines.append("  disable {{parent.length_from_input}}")
    lines.append(" }")

    # TimeOffset
    lines.append(" TimeOffset {")
    lines.append('  time_offset {{"(parent.length_from_input < 1 ? -parent.CustomFramerange.knob.first_frame+1001 : -parent.OriginalFramerange.knob.first_frame+1001)-Input1.handles"}}')
    lines.append('  time ""')
    lines.append("  name TimeOffset")
    lines.append("  selected true")
    lines.append("  xpos -29")
    lines.append("  ypos 160")
    lines.append("  addUserKnob {20 setup l Setup}")
    lines.append("  addUserKnob {3 handles l Handles}")
    lines.append("  handles {{parent.Input1.handles}}")
    lines.append(" }")

    # TargetRange
    lines.append(" FrameRange {")
    lines.append("  first_frame {{input.first_frame-Input1.addhandles}}")
    lines.append("  last_frame {{input.last_frame+Input1.addhandles}}")
    lines.append('  time ""')
    lines.append("  name TargetRange")
    lines.append("  xpos -29")
    lines.append("  ypos 222")
    lines.append(" }")

    # ViewMetaData
    lines.append(" ViewMetaData {")
    lines.append("  metadatafilter timecode")
    lines.append("  name ViewMetaData1")
    lines.append("  xpos -29")
    lines.append("  ypos 298")
    lines.append(" }")

    # Output
    lines.append(" Output {")
    lines.append("  name Output1")
    lines.append("  xpos -29")
    lines.append("  ypos 361")
    lines.append(" }")
    lines.append("end_group")

    return lines


def generate_nuke_tcl(clip: ClipData, settings: NukeSettings) -> str:
    """Generate Nuke TCL paste format for a single clip."""
    return generate_nuke_tcl_multi([clip], settings)


def generate_nuke_tcl_multi(clips: list[ClipData], settings: NukeSettings) -> str:
    """Generate Nuke TCL paste format for one or more clips."""
    if not clips:
        return ""
    lines: list[str] = ["set cut_paste_input [stack 0]"]
    multi = len(clips) > 1
    for i, clip in enumerate(clips, start=1):
        lines.extend(_tcl_clip_chain_lines(
            clip, settings, idx=i if multi else None, xpos=(i - 1) * 250))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Console Logging
# ---------------------------------------------------------------------------

def log_clip_info(clip: ClipData, settings: NukeSettings) -> None:
    """Print clip information to the DaVinci Resolve console."""
    tc_fps = clip.timeline_fps if clip.timeline_fps > 0 else clip.fps
    print("Selected Clip Information:")
    if clip.shot_name:
        print(f"  Clip Name: {clip.shot_name}")
    print(f"  Filepath: {clip.file_path}")
    print(f"  Reel Name: {clip.reel_name}")
    print(f"  Resolution: {clip.width}x{clip.height}")
    print(f"  FPS: {clip.fps}")
    print(f"  Cut In TC: {format_timecode(clip.start_tc, tc_fps, clip.drop_frame)}")
    print(f"  Cut Out TC: {format_timecode(clip.end_tc, tc_fps, clip.drop_frame)}")
    print(f"  Start Frame: {clip.start_frame}")
    print(f"  End Frame: {clip.end_frame}")
    print(f"  Sequence First Frame: {clip.first_frame}")
    print(f"  Sequence Last Frame: {clip.last_frame}")
    print(f"  Handles: {settings.handles}")
    print(f"  Colorspace: {settings.colorspace}")
    print(f"  Output Mode: {settings.output_mode}")
    if clip.is_retimed:
        print(f"  WARNING: Clip is retimed ({clip.retime_speed:.1f}% speed) — "
              f"source frame range may need manual retime verification in Nuke.")


# ---------------------------------------------------------------------------
# UI Dialog
# ---------------------------------------------------------------------------

def build_and_show_ui(saved: NukeSettings, selected_count: int = 1) -> Optional[NukeSettings]:
    """Build the Fusion UI dialog and return user settings, or None if cancelled."""
    ui = fu.UIManager  # noqa: F821
    disp = bmd.UIDispatcher(ui)  # noqa: F821
    width, height = 470, 420

    win = disp.AddWindow({
        "ID": "NukeExportWin",
        "WindowTitle": "Copy Clip to Nuke (v1.4)",
        "Geometry": [100, 100, width, height],
        "Spacing": 10,
    }, [
        ui.VGroup({"ID": "root"}, [
            ui.HGroup({}, [
                ui.Label({"ID": "OutputModeLabel", "Text": "Output Mode", "Weight": 0.35}),
                ui.ComboBox({"ID": "OutputMode", "Weight": 0.65}),
            ]),
            ui.HGroup({}, [
                ui.Label({"ID": "HandlesLabel", "Text": "Handles (frames)", "Weight": 0.35}),
                ui.SpinBox({
                    "ID": "Handles",
                    "Minimum": 0,
                    "Maximum": 10000,
                    "Value": max(0, int(saved.handles)),
                    "Weight": 0.65,
                }),
            ]),
            ui.HGroup({}, [
                ui.Label({"ID": "ColorspaceLabel", "Text": "Colorspace Preset", "Weight": 0.35}),
                ui.ComboBox({"ID": "ColorspacePreset", "Weight": 0.65}),
            ]),
            ui.HGroup({}, [
                ui.Label({"ID": "ColorspaceCustomLabel", "Text": "Colorspace", "Weight": 0.35}),
                ui.LineEdit({
                    "ID": "ColorspaceCustom",
                    "Text": saved.colorspace,
                    "PlaceholderText": DEFAULT_COLORSPACE,
                    "Weight": 0.65,
                }),
            ]),
            ui.HGroup({}, [
                ui.Label({"ID": "FormatNameLabel", "Text": "Format Name", "Weight": 0.35}),
                ui.LineEdit({
                    "ID": "FormatName",
                    "Text": saved.format_name,
                    "PlaceholderText": DEFAULT_FORMAT_NAME,
                    "Weight": 0.65,
                }),
            ]),
            ui.CheckBox({
                "ID": "UseClipName",
                "Text": "Name Nuke nodes from timeline clip name",
                "Checked": saved.use_clip_name,
            }),
            ui.CheckBox({
                "ID": "ExportAllSelected",
                "Text": f"Export all selected video clips ({selected_count} selected)" if selected_count > 1 else "Export all selected video clips",
                "Checked": saved.export_all_selected,
            }),
            ui.CheckBox({
                "ID": "ClearNodes",
                "Text": "Clear existing nodes (destructive!)",
                "Checked": saved.clear_existing_nodes,
            }),
            ui.CheckBox({
                "ID": "SetProjectSettings",
                "Text": "Set Nuke project settings (format, FPS, frame range)",
                "Checked": saved.set_project_settings,
            }),
            ui.HGroup({"ID": "buttons"}, [
                ui.Button({"ID": "cancelButton", "Text": "Cancel"}),
                ui.Button({"ID": "goButton", "Text": "Copy to Clipboard"}),
            ]),
        ]),
    ])

    run_export = {"value": False}
    python_proj_pref = {"value": bool(saved.set_project_settings)}

    def on_close(ev):
        disp.ExitLoop()
        run_export["value"] = False

    def on_cancel(ev):
        disp.ExitLoop()
        run_export["value"] = False

    def on_go(ev):
        disp.ExitLoop()
        run_export["value"] = True

    def on_colorspace_preset_changed(ev):
        preset = itm["ColorspacePreset"].CurrentText
        if preset:
            itm["ColorspaceCustom"].Text = preset

    def sync_mode_controls(is_python: bool):
        itm["SetProjectSettings"].Enabled = is_python
        itm["SetProjectSettings"].Checked = python_proj_pref["value"] if is_python else False
        itm["ClearNodes"].Enabled = is_python
        itm["FormatName"].Enabled = is_python

    def on_output_mode_changed(ev):
        is_python = itm["OutputMode"].CurrentIndex == 0
        if not is_python:
            # Remember Python preference before unchecking for TCL
            if itm["SetProjectSettings"].Enabled:
                python_proj_pref["value"] = itm["SetProjectSettings"].Checked
        sync_mode_controls(is_python)

    def on_set_proj_clicked(ev):
        if itm["SetProjectSettings"].Enabled:
            python_proj_pref["value"] = itm["SetProjectSettings"].Checked

    win.On.NukeExportWin.Close = on_close
    win.On.cancelButton.Clicked = on_cancel
    win.On.goButton.Clicked = on_go
    win.On.ColorspacePreset.CurrentIndexChanged = on_colorspace_preset_changed
    win.On.OutputMode.CurrentIndexChanged = on_output_mode_changed
    win.On.SetProjectSettings.Clicked = on_set_proj_clicked

    itm = win.GetItems()

    itm["OutputMode"].AddItem("Python (Script Editor)")
    itm["OutputMode"].AddItem("TCL (Node Graph Paste)")
    itm["OutputMode"].CurrentIndex = 0 if saved.output_mode == "Python" else 1

    for cs in COLORSPACE_PRESETS:
        itm["ColorspacePreset"].AddItem(cs)
    if saved.colorspace in COLORSPACE_PRESETS:
        itm["ColorspacePreset"].CurrentIndex = COLORSPACE_PRESETS.index(saved.colorspace)

    sync_mode_controls(saved.output_mode == "Python")

    win.Show()
    disp.RunLoop()
    win.Hide()

    if not run_export["value"]:
        return None

    is_python = itm["OutputMode"].CurrentIndex == 0
    handles = max(0, int(itm["Handles"].Value))
    colorspace = itm["ColorspaceCustom"].Text.strip() or DEFAULT_COLORSPACE
    format_name = itm["FormatName"].Text.strip() or DEFAULT_FORMAT_NAME
    output_mode = "Python" if is_python else "TCL"

    return NukeSettings(
        handles=handles,
        colorspace=colorspace,
        format_name=format_name,
        clear_existing_nodes=bool(itm["ClearNodes"].Checked),
        set_project_settings=python_proj_pref["value"],
        output_mode=output_mode,
        export_all_selected=bool(itm["ExportAllSelected"].Checked),
        use_clip_name=bool(itm["UseClipName"].Checked),
    )


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

def main():
    """Script entry point: show UI, extract clip data, generate and copy Nuke code."""
    res = _get_resolve()
    if res is None:
        print("Error: Unable to connect to DaVinci Resolve.")
        return
    globals()["resolve"] = res
    pm = res.GetProjectManager()
    project = pm.GetCurrentProject() if pm else None
    if project is None:
        print("Error: No project is currently open.")
        return
    timeline = project.GetCurrentTimeline()

    if not timeline:
        print("Error: No timeline is active. Please open a timeline.")
        return

    pick = pick_export_item(timeline)
    if pick is None:
        print("Error: No clip selected in the timeline and no clip under the "
              "playhead. Select a clip in the timeline (or park the playhead "
              "over one) and run again.")
        return

    print(f"Source: {pick.label}")

    clip = get_selected_clip_data(timeline, pick.item)
    if clip is None:
        return

    saved = load_settings(project)
    settings = build_and_show_ui(saved, selected_count=pick.selected_count)
    if settings is None:
        print("Cancelled by user.")
        return

    save_settings(project, settings)

    clips: list[ClipData] = [clip]
    if settings.export_all_selected:
        picks = pick_export_items(timeline, multi=True)
        extracted = []
        for p in picks:
            c = get_selected_clip_data(timeline, p.item)
            if c is not None:
                extracted.append(c)
        if extracted:
            clips = extracted

    if settings.output_mode == "Python":
        output = generate_nuke_python_multi(clips, settings)
        output_label = "NUKE PYTHON CODE"
    else:
        output = generate_nuke_tcl_multi(clips, settings)
        output_label = "NUKE TCL NODE SETUP"

    if copy_to_clipboard(output):
        print(f"\n{'=' * 45}")
        print(f"{output_label} ({len(clips)} clip(s) — Copied to clipboard)")
        print(f"{'=' * 45}\n")
    else:
        print("WARNING: Failed to copy to clipboard. Output printed below:")

    for c in clips:
        log_clip_info(c, settings)
    print(f"\n{output}")
    print(f"\n{'=' * 45}")


# Guard: skip auto-execution when loaded by the Quick variant
if not globals().get("_NUKE_EXPORT_IMPORTED"):
    main()
