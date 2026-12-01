#!/usr/bin/env python
#
# Copy Clip to Nuke (Quick) - part of ResolveConformTools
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
Copy Clip to Nuke (Quick)
Version: 1.2

Skips the settings dialog when settings have already been configured
for the current project. Shows the full UI only on first use.

Use "Copy Clip to Nuke" (the non-Quick version) to change settings.
"""

from __future__ import annotations

import os
import sys

# ---------------------------------------------------------------------------
# Load shared functions from the main script
# ---------------------------------------------------------------------------

_MAIN_FILENAME = "Copy Clip to Nuke.py"


def _find_main_script() -> str:
    """Locate the companion 'Copy Clip to Nuke.py' script."""
    # 1. Try __file__ (works when run directly outside Resolve)
    try:
        here = os.path.dirname(os.path.realpath(__file__))
        candidate = os.path.join(here, _MAIN_FILENAME)
        if os.path.isfile(candidate):
            return candidate
    except NameError:
        pass

    # 2. Probe Fusion's mapped Scripts: paths (handles custom folder names)
    fu_obj = globals().get("fu")
    if fu_obj is not None:
        try:
            mapped = fu_obj.MapPath("Scripts:")
            if mapped:
                for base in str(mapped).split(";"):
                    base = base.strip()
                    if not base:
                        continue
                    for sub in ("Utility", os.path.join("Utility", "ResolveConformTools"), ""):
                        folder = os.path.join(base, sub) if sub else base
                        candidate = os.path.join(folder, _MAIN_FILENAME)
                        if os.path.isfile(candidate):
                            return candidate
                        if sub == "Utility" and os.path.isdir(folder):
                            for entry in os.listdir(folder):
                                nested = os.path.join(folder, entry, _MAIN_FILENAME)
                                if os.path.isfile(nested):
                                    return nested
        except Exception:
            pass

    # 3. Search standard Resolve script directories
    rel = os.path.join("Fusion", "Scripts", "Utility",
                       "ResolveConformTools", _MAIN_FILENAME)
    search_roots: list[str] = []

    if sys.platform == "win32":
        for env in ("PROGRAMDATA", "APPDATA"):
            base = os.environ.get(env)
            if base:
                search_roots.append(os.path.join(
                    base, "Blackmagic Design", "DaVinci Resolve"))
    elif sys.platform == "darwin":
        search_roots.append("/Library/Application Support/"
                            "Blackmagic Design/DaVinci Resolve")
        search_roots.append(os.path.expanduser(
            "~/Library/Application Support/"
            "Blackmagic Design/DaVinci Resolve"))
    else:
        search_roots.append("/opt/resolve")
        search_roots.append(os.path.expanduser("~/.local/share/DaVinciResolve"))
        search_roots.append(os.path.expanduser("~/.local/share/DaVinci Resolve"))

    for root in search_roots:
        candidate = os.path.join(root, rel)
        if os.path.isfile(candidate):
            return candidate

    raise FileNotFoundError(
        f"Could not locate '{_MAIN_FILENAME}' next to this script or in "
        f"any standard DaVinci Resolve scripts directory.")


_main_path = _find_main_script()

_ns: dict = {"_NUKE_EXPORT_IMPORTED": True}
for _g in ("resolve", "fu", "bmd"):
    if _g in globals():
        _ns[_g] = globals()[_g]

with open(_main_path, "r", encoding="utf-8") as _f:
    exec(compile(_f.read(), _main_path, "exec"), _ns)

_get_resolve = _ns["_get_resolve"]
has_saved_settings = _ns["has_saved_settings"]
load_settings = _ns["load_settings"]
save_settings = _ns["save_settings"]
build_and_show_ui = _ns["build_and_show_ui"]
pick_export_item = _ns["pick_export_item"]
pick_export_items = _ns["pick_export_items"]
get_selected_clip_data = _ns["get_selected_clip_data"]
generate_nuke_python_multi = _ns["generate_nuke_python_multi"]
generate_nuke_tcl_multi = _ns["generate_nuke_tcl_multi"]
copy_to_clipboard = _ns["copy_to_clipboard"]
log_clip_info = _ns["log_clip_info"]


# ---------------------------------------------------------------------------
# Quick Entry Point
# ---------------------------------------------------------------------------

def main():
    """Quick mode: use saved settings if available, otherwise show UI."""
    res = _get_resolve()
    if res is None:
        print("Error: Unable to connect to DaVinci Resolve.")
        return
    _ns["resolve"] = res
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

    if has_saved_settings(project):
        settings = load_settings(project)
        print("(Quick mode: using saved settings)")
    else:
        print("No saved settings found — opening settings dialog...")
        saved = load_settings(project)
        settings = build_and_show_ui(saved, selected_count=pick.selected_count)
        if settings is None:
            print("Cancelled by user.")
            return
        save_settings(project, settings)

    clips = [clip]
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


main()
