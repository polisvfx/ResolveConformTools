"""
Part A test: Copy Clip to Nuke pick_export_item().

Real functions + the ItemPick dataclass are extracted from source via ast (the
script calls main() at import). Stub tests cover the tie-break and every
degradation path; a live section runs against the open timeline.
"""

import ast
import os
import sys
from dataclasses import dataclass
from typing import Optional

def _repo_root():
    """Repo root = the parent of this tests/ directory.

    Derived from this file's path so the suite runs from any checkout rather
    than one hardcoded Resolve install. __file__ is undefined in some Resolve
    embedded-Python contexts (see commit 5e768cb), so fall back to the current
    working directory, which covers being run from the repo root or tests/.
    """
    try:
        here = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        cwd = os.path.abspath(os.getcwd())
        if os.path.basename(cwd) == "tests":
            here = cwd
        else:
            here = os.path.join(cwd, "tests")
    return os.path.dirname(here)


REPO = _repo_root()
SCRIPT = os.path.join(REPO, "Copy Clip to Nuke.py")
WANTED = ["ItemPick", "_as_list", "get_selected_timeline_items",
          "_video_track_index", "pick_export_items", "pick_export_item"]


def extract(path, names):
    with open(path, "r", encoding="utf-8") as fh:
        src = fh.read()
    tree = ast.parse(src)
    nodes = [n for n in tree.body
             if isinstance(n, (ast.FunctionDef, ast.ClassDef))
             and n.name in names]
    found = {n.name for n in nodes}
    if set(names) - found:
        raise SystemExit(f"not found: {sorted(set(names) - found)}")
    ns = {"dataclass": dataclass, "Optional": Optional, "print": print}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), path, "exec"), ns)
    for n in nodes:
        print(f"  extracted {n.name}  lines {n.lineno}-{n.end_lineno}")
    return ns


ns = extract(SCRIPT, WANTED)
pick_export_item = ns["pick_export_item"]

fails = []


class Item:
    """Stub TimelineItem. track=None mimics a missing GetTrackTypeAndIndex."""

    def __init__(self, name, track_type, track_index, start, has_tti=True):
        self.name = name
        self._tt, self._ti, self._s = track_type, track_index, start
        if not has_tti:
            self.GetTrackTypeAndIndex = None

    def GetTrackTypeAndIndex(self):  # noqa: F811
        return [self._tt, self._ti]

    def GetStart(self):
        return self._s

    def __repr__(self):
        return f"Item({self.name!r} {self._tt}{self._ti}@{self._s})"


class Timeline:
    def __init__(self, sel, playhead=None, absent=False, raises=False):
        self._sel, self._ph, self._raises = sel, playhead, raises
        if absent:
            self.GetSelectedClips = None

    def GetSelectedClips(self):  # noqa: F811
        if self._raises:
            raise RuntimeError("boom")
        return self._sel

    def GetCurrentVideoItem(self):
        return self._ph


def case(label, timeline, want_item, want_count=None, want_label_has=None):
    pick = pick_export_item(timeline)
    got_item = pick.item if pick else None
    ok = got_item is want_item
    if want_count is not None and pick and pick.selected_count != want_count:
        ok = False
    if want_label_has and pick and want_label_has.lower() not in pick.label.lower():
        ok = False
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}")
    if pick:
        print(f"           -> {pick.item!r} count={pick.selected_count} "
              f"label={pick.label!r}")
    else:
        print("           -> None")
    if not ok:
        fails.append(label)
        print(f"           expected {want_item!r}"
              + (f" count={want_count}" if want_count is not None else ""))


print("\n--- the real-world case that drove the tie-break correction ---")
# From the live project: E005C103_260506AE_58.mov stacked on V3@1303 and V4@1308.
# Earliest-start would pick the buried V3; the Viewer and GetCurrentVideoItem
# both show V4. Topmost must win.
v3 = Item("stacked_v3", "video", 3, 1303)
v4 = Item("stacked_v4", "video", 4, 1308)
case("stacked versions at offset starts -> topmost V4 wins, not earliest V3",
     Timeline([v3, v4]), v4, want_count=2, want_label_has="V4")

print("\n--- tie-break details ---")
a1 = Item("a", "video", 4, 1401)
a2 = Item("b", "video", 4, 1421)
case("same track -> earliest start wins", Timeline([a2, a1]), a1, 2)

hi = Item("hi", "video", 5, 9000)
lo = Item("lo", "video", 1, 10)
case("higher track wins even with a much later start",
     Timeline([lo, hi]), hi, 2, "V5")

solo = Item("solo", "video", 2, 500)
case("single selection is used as-is", Timeline([solo]), solo, 1)

print("\n--- audio / subtitle filtering ---")
vid = Item("vid", "video", 1, 100)
aud = Item("aud", "audio", 1, 50)
case("audio item dropped, video kept", Timeline([aud, vid]), vid, 1)

sub = Item("sub", "subtitle", 1, 10)
ph = Item("playhead", "video", 1, 777)
case("selection of only audio+subtitle falls back to playhead",
     Timeline([aud, sub], playhead=ph), ph, 0)

print("\n--- degradation paths ---")
case("API absent (pre-21.0.4) -> playhead",
     Timeline(None, playhead=ph, absent=True), ph, 0)
case("API raising -> playhead", Timeline(None, playhead=ph, raises=True), ph, 0)
case("empty selection -> playhead", Timeline([], playhead=ph), ph, 0)

no_tti = Item("legacy", "video", 1, 5, has_tti=False)
case("item without GetTrackTypeAndIndex is skipped -> playhead",
     Timeline([no_tti], playhead=ph), ph, 0)

pick = pick_export_item(Timeline([], playhead=None))
ok = pick is None
print(f"  [{'ok  ' if ok else 'FAIL'}] nothing selected and no playhead -> None")
if not ok:
    fails.append("no clip at all")

# ---------------------------------------------------------------------------
# Full module extraction + generator tests (v1.4)
# ---------------------------------------------------------------------------
print("\n--- v1.4 extractor, multi-select, Python & TCL generator checks ---")
full_ns = {"_NUKE_EXPORT_IMPORTED": True}
with open(SCRIPT, "r", encoding="utf-8") as _fh:
    exec(compile(_fh.read(), SCRIPT, "exec"), full_ns)


def check_eq(label, got, want):
    ok = (got == want)
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}")
    if not ok:
        fails.append(label)
        print(f"           got={got!r}, want={want!r}")


def check_in(label, needle, haystack):
    ok = (needle in haystack)
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}")
    if not ok:
        fails.append(label)
        print(f"           missing {needle!r}")


def check_not_in(label, needle, haystack):
    ok = (needle not in haystack)
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}")
    if not ok:
        fails.append(label)
        print(f"           unexpected {needle!r}")


class StubMPI:
    def __init__(self, props):
        self._props = props

    def GetClipProperty(self, k):
        return self._props.get(k)


class StubTimelineItem:
    def __init__(self, mpi, start=100, end=150, left=10, name="SH_0010", speed=100.0):
        self._mpi = mpi
        self._start = start
        self._end = end
        self._left = left
        self._name = name
        self._speed = speed

    def GetMediaPoolItem(self):
        return self._mpi

    def GetStart(self):
        return self._start

    def GetEnd(self):
        return self._end

    def GetLeftOffset(self):
        return self._left

    def GetName(self):
        return self._name

    def GetSpeed(self):
        return {"Percentage": self._speed}


class StubTL:
    def __init__(self, fps="25", df="0", sel=None):
        self._fps = fps
        self._df = df
        self._sel = sel or []

    def GetSetting(self, k):
        if k == "timelineFrameRate":
            return self._fps
        if k == "timelineDropFrameTimecode":
            return self._df
        return ""

    def GetSelectedClips(self):
        return self._sel

    def GetCurrentVideoItem(self):
        return None


# 1. Video filename ending in digits is NOT turned into ####
mov_mpi = StubMPI({
    "File Path": r"D:\Shoots\E005C103_260506AE_58.mov",
    "Reel Name": 'Reel "A"',
    "Resolution": "3840x2160",
    "FPS": "25",
    "Frames": "200",
})
mov_item = StubTimelineItem(mov_mpi, start=90000, end=90050, left=10, name="SH_0010")
mov_clip = full_ns["get_selected_clip_data"](StubTL(), mov_item)
check_eq("video ending in _58.mov keeps exact nuke_path",
         mov_clip.nuke_path, "D:/Shoots/E005C103_260506AE_58.mov")
check_eq("video first_frame is 1", mov_clip.first_frame, 1)
check_eq("video last_frame is 200", mov_clip.last_frame, 200)
check_eq("video start_frame is 10", mov_clip.start_frame, 10)
check_eq("video end_frame is 60", mov_clip.end_frame, 60)

# 2. Single numbered EXR sequence computes first_frame=1001, last_frame=1120, start_frame=1010
exr_mpi = StubMPI({
    "File Path": r"D:\Plates\shot_1001.exr",
    "Reel Name": "A001C001",
    "Resolution": "4096x2160",
    "FPS": "24",
    "Frames": "120",
})
exr_item = StubTimelineItem(exr_mpi, start=86400, end=86440, left=10, name="SH_0020")
exr_clip = full_ns["get_selected_clip_data"](StubTL("24"), exr_item)
check_eq("EXR sequence detects #### path", exr_clip.nuke_path, "D:/Plates/shot_####.exr")
check_eq("EXR sequence first_frame is 1001", exr_clip.first_frame, 1001)
check_eq("EXR sequence last_frame is first + dur - 1 (1120)", exr_clip.last_frame, 1120)
check_eq("EXR sequence start_frame offset by first_frame-1 (1010)", exr_clip.start_frame, 1010)
check_eq("EXR sequence end_frame is 1050", exr_clip.end_frame, 1050)

# 3. Bracketed EXR sequence [1001-1120]
brk_mpi = StubMPI({
    "File Path": r"D:\Plates\shot_[1001-1120].exr",
    "Reel Name": "A001C002",
    "Resolution": "2048x858",
    "FPS": "24",
})
brk_clip = full_ns["get_selected_clip_data"](StubTL("24"), StubTimelineItem(brk_mpi, 86400, 86430, 5))
check_eq("bracketed EXR path -> ####", brk_clip.nuke_path, "D:/Plates/shot_####.exr")
check_eq("bracketed EXR first_frame", brk_clip.first_frame, 1001)
check_eq("bracketed EXR last_frame", brk_clip.last_frame, 1120)
check_eq("bracketed EXR start_frame", brk_clip.start_frame, 1005)
check_eq("bracketed EXR end_frame", brk_clip.end_frame, 1035)

# 4. Python & TCL generation checks (off-by-1 fix, origfirst, escaping, use_clip_name, multi-clip)
NukeSettings = full_ns["NukeSettings"]
cfg_py = NukeSettings(handles=12, use_clip_name=True, set_project_settings=True, output_mode="Python")
py_code = full_ns["generate_nuke_python"](mov_clip, cfg_py)
# clip_length = 50 -> 1001 + 50 - 1 + 12 = 1062 (not 1063!)
check_in("Python project last_frame has no +1 off-by-1 (1062)", '"last_frame"].setValue(1062)', py_code)
check_in("Python ModifyMetaData guarded against failure", "if metadata_node is not None:", py_code)
check_in("Python use_clip_name node naming", 'Read_SH_0010', py_code)
check_in("Python valid syntax compiles cleanly", "import nuke", py_code)
try:
    compile(py_code, "<nuke_py>", "exec")
    print("  [ok  ] generated Python code compiles without syntax errors")
except SyntaxError as exc:
    fails.append(f"generated Python SyntaxError: {exc}")
    print(f"  [FAIL] generated Python SyntaxError: {exc}")

tcl_code = full_ns["generate_nuke_tcl"](exr_clip, NukeSettings(handles=8, use_clip_name=True, output_mode="TCL"))
check_in("TCL Read has origfirst 1001", " origfirst 1001", tcl_code)
check_in("TCL uses timeline shot name", ' name "ShotSetup_SH_0020"', tcl_code)
check_in("TCL includes exr/shotName metadata", "{set exr/shotName SH_0020}", tcl_code)

multi_tcl = full_ns["generate_nuke_tcl_multi"]([mov_clip, exr_clip], NukeSettings(handles=10, use_clip_name=False, output_mode="TCL"))
check_in("Multi TCL places clip 1 at xpos 0", " xpos 0", multi_tcl)
check_in("Multi TCL places clip 2 at xpos 250", " xpos 250", multi_tcl)
check_in("Multi TCL names ShotSetup1 & ShotSetup2", "name \"ShotSetup2\"", multi_tcl)

v1a = Item("a", "video", 1, 200)
v2b = Item("b", "video", 2, 100)
multi_picks = ns["pick_export_items"](Timeline([v1a, v2b]), multi=True)
check_eq("pick_export_items(multi=True) returns both in start order",
         [p.item for p in multi_picks], [v2b, v1a])

# ---------------------------------------------------------------------------
# Live
# ---------------------------------------------------------------------------
print("\n--- live ---")
api = os.environ.get(
    "RESOLVE_SCRIPT_API",
    r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting",
)
sys.path.append(os.path.join(api, "Modules"))
os.environ.setdefault(
    "RESOLVE_SCRIPT_LIB",
    r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll",
)
try:
    import DaVinciResolveScript as dvr
    resolve = dvr.scriptapp("Resolve")
    project = resolve.GetProjectManager().GetCurrentProject()
    tl = project.GetCurrentTimeline() if project else None
except Exception as exc:
    print(f"  (skipped: {exc})")
    tl = None

if tl:
    live_sel = ns["get_selected_timeline_items"](tl)
    print(f"  live selection: {len(live_sel)} item(s)")
    for it in live_sel:
        print(f"    _video_track_index -> {ns['_video_track_index'](it)}  "
              f"{it.GetName()!r}")
    pick = pick_export_item(tl)
    if pick:
        print(f"  pick: {pick.item.GetName()!r}  count={pick.selected_count}")
        print(f"  label: {pick.label!r}")
        # the picked item must be usable by the extractor
        mpi = pick.item.GetMediaPoolItem()
        print(f"  GetMediaPoolItem -> {mpi.GetName() if mpi else None!r}")
        for meth in ("GetStart", "GetEnd", "GetLeftOffset"):
            try:
                print(f"  {meth}() -> {getattr(pick.item, meth)()}")
            except Exception as exc:
                fails.append(f"live {meth}: {exc}")
    else:
        print("  pick: None (nothing selected, no clip under playhead)")

print("\n--- Phase 1: GetType() filters transitions and generators ---")
v1_clip = Item("V1_clip", "video", 1, 100)
v1_clip.GetType = lambda: "video"
v2_trans = Item("V2_trans", "video", 2, 100)
v2_trans.GetType = lambda: "transition"
v2_gen = Item("V2_adj", "video", 2, 100)
v2_gen.GetType = lambda: "generator"
case("ignores transition and generator on V2 in favor of V1 video clip",
     Timeline([v2_trans, v2_gen, v1_clip]), v1_clip, want_count=1)

print("\n--- Phase 2 & 3: GetProperties metadata, CompoundClip diagnostic, batch GetClipProperty ---")
class _PropItem:
    def GetProperties(self):
        return {"ZoomX": 1.25, "ZoomY": 1.25, "Pan": 42.0, "Tilt": 0.0, "FlipX": True, "Opacity": 100.0}
_em = full_ns["_extract_editorial_metadata"](_PropItem())
_ok_em = (_em.get("resolve/zoomX") == "1.25" and _em.get("resolve/pan") == "42"
          and _em.get("resolve/flipX") == "true" and "resolve/tilt" not in _em
          and "resolve/opacity" not in _em)
print(f"  [{'ok  ' if _ok_em else 'FAIL'}] _extract_editorial_metadata extracts non-default transforms + FlipX")
if not _ok_em:
    fails.append("editorial metadata")

_cd = full_ns["ClipData"](
    file_path="/p/A.mov", nuke_path="/p/A.mov", reel_name="R01",
    width=1920, height=1080, fps=25.0, first_frame=1, last_frame=100,
    start_frame=1, end_frame=50, start_tc=0, end_tc=50,
    editorial_metadata=_em,
)
_st = full_ns["NukeSettings"]()
_py_out = full_ns["generate_nuke_python"](_cd, _st)
_tcl_out = full_ns["generate_nuke_tcl"](_cd, _st)
_ok_meta_out = ("resolve/zoomX" in _py_out and "resolve/flipX" in _tcl_out)
print(f"  [{'ok  ' if _ok_meta_out else 'FAIL'}] Python & TCL ModifyMetaData include editorial transform keys")
if not _ok_meta_out:
    fails.append("editorial metadata in Python/TCL")

class _CCItem:
    def GetName(self): return "MyComp"
    def GetCompoundClip(self):
        class _CC:
            def GetName(self): return "MyComp"
        return _CC()
    def GetMediaPoolItem(self): return None
_ok_cc = (full_ns["get_selected_clip_data"](Timeline([]), _CCItem()) is None)
print(f"  [{'ok  ' if _ok_cc else 'FAIL'}] get_selected_clip_data rejects Compound Clip cleanly")
if not _ok_cc:
    fails.append("compound clip diagnostic")

class _BatchMPI:
    def __init__(self): self.calls = []
    def GetClipProperty(self, key=None, opts=None):
        self.calls.append((key, opts))
        return {"File Path": "/p/a.mov", "Resolution": "1920x1080"}
_bmpi = _BatchMPI()
_bprops = full_ns["_read_clip_properties_batch"](_bmpi)
_ok_batch = (_bprops.get("Resolution") == "1920x1080" and _bmpi.calls == [(None, {"skipEmpty": True})])
print(f"  [{'ok  ' if _ok_batch else 'FAIL'}] _read_clip_properties_batch sends skipEmpty=True once")
if not _ok_batch:
    fails.append("batch clip properties")

print("\n" + ("RESULT: PASS" if not fails
              else f"RESULT: FAIL ({len(fails)}): {fails}"))
sys.exit(0 if not fails else 1)
