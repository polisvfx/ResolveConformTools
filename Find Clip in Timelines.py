#
# Find Clip in Timelines - part of ResolveConformTools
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
Find Clip in Timelines.py
─────────────────────────
Version: 1.5

Searches all timelines in the current project for the selected clip and
shows a popup listing the timelines that contain it (and every occurrence
with its track and timecode).

Double-click a timeline or occurrence in the popup to switch to it; the
playhead will jump (best-effort) to that occurrence's in-point.

Source detection priority:
  1. Selected clip in the Media Pool — explicit, and the only signal
     that stays visible from every page.
  2. Selected clip in the active Timeline — Timeline.GetSelectedClips(),
     added in DaVinci Resolve 21.0.4. Skipped on older builds.
  3. Item under the playhead on the active Timeline — implicit fallback,
     used only when nothing is selected anywhere.

Run from:  Workspace ▸ Scripts  – or –  Workspace ▸ Console (exec/run)
"""

import re
import tkinter as tk
from tkinter import messagebox, ttk


# ─── Resolve bootstrapping ────────────────────────────────────────────────────

def get_resolve():
    try:
        import DaVinciResolveScript as dvr
        return dvr.scriptapp("Resolve")
    except ImportError:
        pass
    # Console context: bmd is already in globals
    if "bmd" in dir(__builtins__) or "bmd" in globals():
        return bmd.scriptapp("Resolve")          # noqa: F821
    # Last resort: try the global injected by Resolve's script runner
    import builtins
    if hasattr(builtins, "bmd"):
        return builtins.bmd.scriptapp("Resolve")
    raise RuntimeError("Could not obtain Resolve handle. "
                       "Run this script from inside DaVinci Resolve.")


# ─── Selection helpers ────────────────────────────────────────────────────────

def _as_list(value):
    """Normalise a Resolve list-returning API result into a plain list."""
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [v for v in value if v is not None]
    return [value]


def get_media_pool_selection(project):
    """MediaPool.GetSelectedClips() — available on every supported build.

    Guarded anyway: Resolve's scripting bridge resolves an unknown attribute
    name to None rather than raising AttributeError, so a future rename would
    otherwise surface as "'NoneType' object is not callable".
    """
    mp = project.GetMediaPool() if project else None
    getter = getattr(mp, "GetSelectedClips", None) if mp else None
    if not callable(getter):
        return []
    try:
        return _as_list(getter())
    except Exception:
        return []


def get_timeline_selection(timeline):
    """Timeline.GetSelectedClips() — DaVinci Resolve 21.0.4 and newer.

    Earlier builds have no such method and resolve the attribute to None, so
    probe with getattr + callable() before calling. Verified on 21.0.4.5:
    returns a plain list, [] when nothing is selected, and never leaks another
    timeline's selection.
    """
    getter = getattr(timeline, "GetSelectedClips", None) if timeline else None
    if not callable(getter):
        return []
    try:
        return _as_list(getter())
    except Exception:
        return []


def _earliest_media_pool_item(items):
    """MediaPoolItem of the earliest selected item that has one, else None.

    The returned order of GetSelectedClips() is arbitrary — verified on
    21.0.4.5, where a 23-clip selection came back in neither timeline nor track
    order — so sort explicitly rather than trusting position.

    Audio items are kept on purpose: find_timelines_for_clip searches audio
    tracks as well as video tracks, so an audio selection is a valid target.
    """
    def _start(item):
        try:
            return int(item.GetStart())
        except Exception:
            return 0

    for item in sorted(items, key=_start):
        try:
            mpi = item.GetMediaPoolItem()
        except Exception:
            mpi = None
        if mpi:
            return mpi
    return None


# ─── Clip detection ───────────────────────────────────────────────────────────

def get_target_clip(project):
    """
    Returns (media_pool_item, source_label) or (None, reason_string).

    Priority:
      1. Media Pool selection — the most explicit signal, and the only one
         visible from every page.
      2. Timeline selection — Timeline.GetSelectedClips(), Resolve 21.0.4+.
         Also explicit, but a timeline selection can sit around stale while
         the user works in the bin, so it loses to a live bin selection.
      3. Item under the playhead — implicit. The playhead is always somewhere,
         so it can never be read as a deliberate choice.

    Tiers 2 and 3 are both best-effort: on builds older than 21.0.4 tier 2 is
    silently unavailable and tier 3 is the only timeline-side signal.
    """
    # 1 – Explicit Media Pool selection wins.
    mp_selected = get_media_pool_selection(project)
    if mp_selected:
        extra = (f" ({len(mp_selected)} clips selected, using the first)"
                 if len(mp_selected) > 1 else "")
        return mp_selected[0], f"Media Pool selection{extra}"

    tl = project.GetCurrentTimeline()
    if tl:
        tl_name = tl.GetName()

        # 2 – Explicit timeline selection (Resolve 21.0.4+).
        tl_selected = get_timeline_selection(tl)
        if tl_selected:
            mpi = _earliest_media_pool_item(tl_selected)
            if mpi:
                extra = (f" — {len(tl_selected)} clips selected, using the earliest"
                         if len(tl_selected) > 1 else "")
                return mpi, f"Timeline selection{extra}  [{tl_name}]"
            print("[INFO] Timeline selection holds no clip backed by a Media "
                  "Pool item (generator / adjustment clip?) — falling back "
                  "to the playhead.")

        # 3 – Whatever sits under the playhead.
        current_item = tl.GetCurrentVideoItem()
        if current_item:
            mpi = current_item.GetMediaPoolItem()
            if mpi:
                return mpi, f"Timeline — under playhead  [{tl_name}]"

    return None, ("Nothing selected in the Media Pool or the timeline, and no "
                  "clip under the timeline playhead.")


# ─── Search ───────────────────────────────────────────────────────────────────

def _read_timeline_fps_and_df(tl):
    """Read (fps, drop_frame) via Timeline.GetSettings(), falling back to GetSetting()."""
    if tl is None:
        return None, False
    settings_fn = getattr(tl, "GetSettings", None)
    if callable(settings_fn):
        try:
            s = settings_fn()
            if isinstance(s, dict) and s:
                return parse_fps_and_df(
                    s.get("timelineFrameRate"),
                    s.get("timelineDropFrameTimecode"),
                )
        except Exception:
            pass
    try:
        return parse_fps_and_df(
            tl.GetSetting("timelineFrameRate"),
            tl.GetSetting("timelineDropFrameTimecode"),
        )
    except Exception:
        return None, False


def _scan_container_for_clip(container, target_id, hits, visited_cc,
                             outer_start=None, compound_path=None):
    """Recursively scan a Timeline or CompoundClip for target_id (cycle-guarded)."""
    for track_type in ("video", "audio"):
        track_count = container.GetTrackCount(track_type) or 0
        for t in range(1, track_count + 1):
            items = container.GetItemListInTrack(track_type, t) or []
            for idx, item in enumerate(items):
                type_fn = getattr(item, "GetType", None)
                if callable(type_fn):
                    try:
                        if str(type_fn() or "").lower() == "transition":
                            continue
                    except Exception:
                        pass
                item_start = outer_start if outer_start is not None else int(item.GetStart())
                mpi = item.GetMediaPoolItem()
                if mpi and mpi.GetUniqueId() == target_id:
                    hit = {
                        "track_type":  track_type,
                        "track":       t,
                        "index":       idx + 1,
                        "start_frame": item_start,
                    }
                    if compound_path:
                        hit["compound_path"] = list(compound_path)
                    hits.append(hit)
                    continue
                cc_fn = getattr(item, "GetCompoundClip", None)
                if callable(cc_fn):
                    try:
                        cc = cc_fn()
                    except Exception:
                        cc = None
                    if cc is not None:
                        cc_uid = None
                        try:
                            cc_uid = cc.GetUniqueId()
                        except Exception:
                            cc_uid = None
                        if cc_uid and cc_uid in visited_cc:
                            continue
                        if cc_uid:
                            visited_cc.add(cc_uid)
                        try:
                            cc_name = cc.GetName() or item.GetName() or "Compound"
                        except Exception:
                            cc_name = "Compound"
                        _scan_container_for_clip(
                            cc, target_id, hits, visited_cc,
                            outer_start=item_start,
                            compound_path=(list(compound_path or []) + [cc_name]),
                        )


def find_timelines_for_clip(project, target_id):
    """
    Returns a list of dicts:
      {
        "name":     str,
        "timeline": Timeline,
        "hits": [
            {
              "track_type":    "video" | "audio",
              "track":         int,
              "index":         int,   # 1-based item index on the track
              "start_frame":   int,   # absolute timeline frame (outer compound if nested)
              "compound_path": list[str],  # optional
            }, ...
        ]
      }
    """
    if not target_id:
        return []
    results = []
    tl_count = project.GetTimelineCount() or 0

    for i in range(1, tl_count + 1):
        tl = project.GetTimelineByIndex(i)
        if tl is None:
            continue
        hits = []
        _scan_container_for_clip(tl, target_id, hits, set())

        if hits:
            hits.sort(key=lambda h: (
                h["start_frame"],
                0 if h["track_type"] == "video" else 1,
                h["track"],
            ))
            results.append({"name": tl.GetName(), "timeline": tl, "hits": hits})

    return results


# ─── Timecode helper ──────────────────────────────────────────────────────────

def parse_fps_and_df(fps_val, df_val=None):
    """Parse Resolve timelineFrameRate + timelineDropFrameTimecode into (fps, df)."""
    df = str(df_val or "") in ("1", "True", "true")
    if fps_val is None:
        return None, df
    s = str(fps_val).strip()
    if "df" in s.lower() and "ndf" not in s.lower():
        df = True
    m = re.match(r"(\d+(?:\.\d+)?)", s)
    if not m:
        return None, df
    try:
        fps = float(m.group(1))
        return (fps if fps > 0 else None), df
    except ValueError:
        return None, df


def frames_to_timecode(frame, fps, drop_frame=False):
    """
    Convert an absolute timeline frame to "HH:MM:SS:FF" (or ";FF" when DF).
    Returns None if inputs can't be parsed or frame is negative.
    """
    try:
        frame = int(frame)
        if frame < 0:
            return None
        parsed_fps, df_from_str = parse_fps_and_df(fps)
        if parsed_fps is None:
            return None
        drop_frame = bool(drop_frame) or df_from_str
        nominal = int(round(parsed_fps))
        if nominal <= 0:
            return None

        if drop_frame and nominal in (30, 60):
            drop = 2 if nominal == 30 else 4
            fpm  = nominal * 60 - drop          # frames per minute
            fp10 = fpm * 10 + drop              # frames per 10 minutes

            d, m = divmod(frame, fp10)
            if m > drop:
                m += drop * ((m - drop) // fpm)
            adj = d * (nominal * 600) + m

            f  = adj % nominal
            s  = (adj // nominal) % 60
            mn = ((adj // nominal) // 60) % 60
            h  = ((adj // nominal) // 3600) % 24
            return f"{h:02d}:{mn:02d}:{s:02d};{f:02d}"

        f  = frame % nominal
        s  = (frame // nominal) % 60
        mn = (frame // (nominal * 60)) % 60
        h  = (frame // (nominal * 3600)) % 24
        return f"{h:02d}:{mn:02d}:{s:02d}:{f:02d}"
    except Exception:
        return None


# ─── UI ───────────────────────────────────────────────────────────────────────

# Resolve-style dark palette
BG_MAIN  = "#2b2b2b"   # window background
BG_PANEL = "#3a3a3a"   # listbox / button background
BG_ALT   = "#323232"   # alternating row tint
FG_TEXT  = "#d8d8d8"   # primary text
FG_MUTED = "#8a8a8a"   # subtitle / secondary text
FG_ERR   = "#ff8080"   # status errors
SEL_BG   = "#5a5a5a"   # selected row background
SEL_FG   = "#ffffff"   # selected row text
BORDER   = "#1a1a1a"   # subtle dividers


def _hit_label(hit, fps, df):
    prefix = "V" if hit["track_type"] == "video" else "A"
    tc = frames_to_timecode(hit["start_frame"], fps, df)
    loc = tc if tc else f"frame {hit['start_frame']}"
    label = f"{prefix}{hit['track']}  {loc}"
    cp = hit.get("compound_path")
    if cp:
        label += f"  (in Compound: {' > '.join(cp)})"
    return label


def show_popup(project, clip_name, source_label, results):
    root = tk.Tk()
    root.withdraw()                        # hide the blank root window
    root.configure(bg=BG_MAIN)

    win = tk.Toplevel(root)
    win.title("Clip Usage — Find in Timelines")
    win.configure(bg=BG_MAIN)
    win.resizable(True, True)
    win.minsize(420, 220)
    win.attributes("-topmost", True)       # float above Resolve

    # ── Header ──
    header = tk.Label(
        win,
        text=f'"{clip_name}"',
        font=("Helvetica", 13, "bold"),
        bg=BG_MAIN, fg=FG_TEXT,
        padx=18, pady=10,
        anchor="w",
        justify="left"
    )
    header.pack(fill="x")

    sub = tk.Label(
        win,
        text=f"Source: {source_label}",
        font=("Helvetica", 10),
        bg=BG_MAIN, fg=FG_MUTED,
        padx=18,
        anchor="w",
        justify="left"
    )
    sub.pack(fill="x")

    separator = tk.Frame(win, height=1, bg=BORDER)
    separator.pack(fill="x", padx=12, pady=(6, 0))

    if not results:
        empty = tk.Label(
            win,
            text="Not found in any timeline.",
            font=("Helvetica", 11),
            bg=BG_MAIN, fg=FG_TEXT,
            padx=18, pady=20,
            anchor="w",
            justify="left"
        )
        empty.pack(fill="x")
    else:
        # ── Timeline tree (expandable per-occurrence jumps) ──
        count_label = tk.Label(
            win,
            text=f"Used in {len(results)} timeline(s)  —  double-click a timeline or occurrence to jump:",
            font=("Helvetica", 10, "bold"),
            bg=BG_MAIN, fg=FG_TEXT,
            padx=18,
            anchor="w"
        )
        count_label.pack(fill="x", pady=(10, 4))

        frame = tk.Frame(win, bg=BG_MAIN, padx=18, pady=2)
        frame.pack(fill="both", expand=True)

        style = ttk.Style(win)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "RCT.Treeview",
            background=BG_PANEL,
            foreground=FG_TEXT,
            fieldbackground=BG_PANEL,
            borderwidth=0,
            rowheight=24,
            font=("Helvetica", 10),
        )
        style.map(
            "RCT.Treeview",
            background=[("selected", SEL_BG)],
            foreground=[("selected", SEL_FG)],
        )

        scrollbar = tk.Scrollbar(
            frame,
            orient="vertical",
            bg=BG_PANEL,
            troughcolor=BG_MAIN,
            activebackground=SEL_BG,
            highlightthickness=0,
            bd=0,
        )
        tree_rows = 0
        for r in results:
            tree_rows += 1 + (len(r["hits"]) if len(r["hits"]) > 1 and len(results) <= 5 else 0)
        tree = ttk.Treeview(
            frame,
            style="RCT.Treeview",
            show="tree",
            selectmode="browse",
            height=min(max(tree_rows, 4), 16),
            yscrollcommand=scrollbar.set,
        )
        tree.column("#0", width=440, minwidth=320, stretch=True)
        scrollbar.config(command=tree.yview)
        tree.tag_configure("alt", background=BG_ALT)
        tree.tag_configure("hit", foreground=FG_MUTED)

        row_targets = {}
        for idx, r in enumerate(results):
            tl = r["timeline"]
            fps, df = _read_timeline_fps_and_df(tl)

            hits = r["hits"]
            tags = ("alt",) if idx % 2 == 0 else ()
            if len(hits) == 1:
                label = f"{r['name']}   [{_hit_label(hits[0], fps, df)}]"
                iid = tree.insert("", "end", text=label, tags=tags)
                row_targets[iid] = (r, hits[0], fps, df)
            else:
                label = f"{r['name']}   ({len(hits)}×)"
                parent_iid = tree.insert(
                    "", "end", text=label, open=(len(results) <= 5), tags=tags
                )
                row_targets[parent_iid] = (r, hits[0], fps, df)
                for h_i, h in enumerate(hits, start=1):
                    child_text = f"#{h_i}  {_hit_label(h, fps, df)}"
                    child_iid = tree.insert(
                        parent_iid, "end", text=child_text, tags=("hit",)
                    )
                    row_targets[child_iid] = (r, h, fps, df)

        tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # ── Status line (used for open-attempt errors) ──
        status_var = tk.StringVar(value="")
        status_label = tk.Label(
            win,
            textvariable=status_var,
            font=("Helvetica", 9),
            bg=BG_MAIN, fg=FG_ERR,
            padx=18,
            anchor="w",
            justify="left"
        )
        status_label.pack(fill="x")

        # ── Open handler ──
        def open_selected(event=None):
            sel = tree.selection()
            if not sel:
                return
            target = row_targets.get(sel[0])
            if not target:
                return
            r, hit, fps, df = target
            tl = r["timeline"]

            if not project.SetCurrentTimeline(tl):
                status_var.set(f'Could not switch to "{r["name"]}".')
                return
            status_var.set("")

            try:
                if fps is None:
                    fps, df = _read_timeline_fps_and_df(tl)
                tc = frames_to_timecode(hit["start_frame"], fps, df)
                if tc:
                    tl.SetCurrentTimecode(tc)
            except Exception:
                pass  # non-critical — timeline switch already succeeded

        tree.bind("<Double-Button-1>", open_selected)
        tree.bind("<Return>",          open_selected)

    # ── Close button ──
    btn_frame = tk.Frame(win, bg=BG_MAIN, pady=10)
    btn_frame.pack()
    tk.Button(
        btn_frame,
        text="   Close   ",
        command=win.destroy,
        bg=BG_PANEL, fg=FG_TEXT,
        activebackground=SEL_BG,
        activeforeground=SEL_FG,
        relief="flat",
        bd=0,
        padx=12, pady=4,
        highlightthickness=0,
        font=("Helvetica", 10)
    ).pack()

    # Centre window on screen
    win.update_idletasks()
    w  = max(win.winfo_width(), 480)
    h  = win.winfo_height()
    sw = win.winfo_screenwidth()
    sh = win.winfo_screenheight()
    win.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    win.bind("<Escape>", lambda _e: win.destroy())
    win.protocol("WM_DELETE_WINDOW", win.destroy)
    win.grab_set()
    root.wait_window(win)
    root.destroy()


# ─── Main ─────────────────────────────────────────────────────────────────────

def _show_warning(title, msg):
    r = tk.Tk()
    r.withdraw()
    try:
        messagebox.showwarning(title, msg, parent=r)
    finally:
        r.destroy()


def main():
    try:
        resolve = get_resolve()
    except RuntimeError as e:
        print(f"[ERROR] {e}")
        return

    pm      = resolve.GetProjectManager()
    project = pm.GetCurrentProject() if pm else None

    if not project:
        print("[ERROR] No project open.")
        return

    # ── Detect clip ──
    target, source_label = get_target_clip(project)

    if target is None:
        print(f"[INFO] {source_label}")
        _show_warning("Clip Usage", source_label)
        return

    clip_name = target.GetName()
    target_id = target.GetUniqueId()
    if not target_id:
        msg = f'Could not read unique ID for "{clip_name}".'
        print(f"[ERROR] {msg}")
        _show_warning("Clip Usage", msg)
        return

    print(f"\n{'─'*60}")
    print(f"  Clip    : {clip_name}")
    print(f"  ID      : {target_id}")
    print(f"  Source  : {source_label}")
    print(f"{'─'*60}")

    # ── Search ──
    tl_count = project.GetTimelineCount() or 0
    print(f"  Scanning {tl_count} timeline(s)…")
    results = find_timelines_for_clip(project, target_id)

    # ── Console output ──
    if not results:
        print("\n  Not found in any timeline.\n")
    else:
        print(f"\n  Found in {len(results)} timeline(s):\n")
        for r in results:
            print(f"    ▸  {r['name']}")
            for h in r["hits"]:
                print(f"         {h['track_type']} track {h['track']}, "
                      f"item {h['index']}  (frame {h['start_frame']})")
        print()

    # ── Popup ──
    show_popup(project, clip_name, source_label, results)


main()
