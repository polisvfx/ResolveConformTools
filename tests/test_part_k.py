"""
Part K test: Batch Rename.

The script imports PySide6 and calls main() at import, so the engine is pulled
from source with ast: every module-level constant, every function and the four
data classes (OpType, RenameOp, RenamePreset, UndoRecord), exec'd into a real
module object (dataclasses look their module up in sys.modules). The Qt classes
are left out, so this runs on a plain Python with no PySide6 and no Resolve.

Covers numbering (placement, padding, increment, start, continue-after-highest,
full-timeline positions), Clean Name, Change Case, tokens, the colour / flag /
marker filters, timeline collection order and the track filter, selection
matching by uid with audio dropped, rename + undo by uid, Restore, and loading a
v1 preset.
"""

import ast
import json
import os
import sys
import types
from datetime import datetime


def _repo_root():
    try:
        here = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        cwd = os.path.abspath(os.getcwd())
        here = cwd if os.path.basename(cwd) == "tests" else os.path.join(cwd, "tests")
    return os.path.dirname(here)


REPO = _repo_root()
SCRIPT = os.path.join(REPO, "Batch Rename.py")
DATA_CLASSES = {"OpType", "RenameOp", "RenamePreset", "UndoRecord"}


def load_engine():
    with open(SCRIPT, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    body = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            body.append(node)
        elif isinstance(node, ast.Import) or (
                isinstance(node, ast.ImportFrom) and not (node.module or "").startswith("PySide6")):
            body.append(node)
        elif isinstance(node, ast.Assign) and all(
                isinstance(t, ast.Name) and t.id.isupper() for t in node.targets):
            body.append(node)
        elif isinstance(node, ast.ClassDef) and node.name in DATA_CLASSES:
            body.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name != "main":
            body.append(node)
    missing = DATA_CLASSES - {n.name for n in body if isinstance(n, ast.ClassDef)}
    if missing:
        raise SystemExit(f"not found in source: {sorted(missing)}")
    mod = types.ModuleType("batch_rename_under_test")
    sys.modules[mod.__name__] = mod
    exec(compile(ast.Module(body=body, type_ignores=[]), SCRIPT, "exec"), mod.__dict__)
    return mod


br = load_engine()
OpType, RenameOp = br.OpType, br.RenameOp
NOW = datetime(2026, 11, 24, 9, 5, 7)
fails = []
passes = 0


def check(label, got, want):
    global passes
    if got == want:
        passes += 1
    else:
        fails.append(label)
        print(f"FAIL {label}\n     got:  {got!r}\n     want: {want!r}")


def num(**kw):
    return RenameOp(OpType.NUMBERING, **kw)


def names(items, ops, all_names=None, full_index_of=None):
    return br.compute_new_names(items, ops, NOW, all_names, full_index_of)


def plain(*ns):
    return [{"name": n, "uid": f"id{i}"} for i, n in enumerate(ns)]


# ---------------------------------------------------------------------------
# Stub Resolve objects
# ---------------------------------------------------------------------------

class MPI:
    def __init__(self, name, uid=None, color="", flags=(), markers=None,
                 reel="", scene="", shot="", take="", start_tc=""):
        self.name, self.uid, self.color = name, uid or "mpi-" + name, color
        self.flags, self.markers = list(flags), markers or {}
        self.reel, self.scene, self.shot, self.take = reel, scene, shot, take
        self.start_tc = start_tc
        self.set_calls = []

    def GetName(self): return self.name
    def GetMediaId(self): return self.uid
    def GetUniqueId(self): return self.uid
    def SetName(self, n):
        self.set_calls.append(n)
        self.name = n
        return True
    def GetClipProperty(self, key):
        return {
            "Type": "Video",
            "Reel Name": self.reel,
            "Start TC": self.start_tc,
        }.get(key)
    def GetMetadata(self, key):
        return {"Scene": self.scene, "Shot": self.shot, "Take": self.take}.get(key, "")
    def GetClipColor(self): return self.color
    def GetFlagList(self): return self.flags
    def GetMarkers(self): return self.markers


class TItem:
    def __init__(self, uid, mpi, start, track_type="video", track=1, name=None,
                 color="", flags=(), markers=None, has_setname=True,
                 enabled=True, item_type="video"):
        self.uid, self.mpi, self.start = uid, mpi, start
        self.name = name if name is not None else (mpi.GetName() if mpi else "Title")
        self.track_type, self.track = track_type, track
        self.color, self.flags, self.markers = color, list(flags), markers or {}
        self.enabled, self.item_type = enabled, item_type
        self.set_calls = []
        if not has_setname:
            self.SetName = None  # the bridge returns None for unknown methods

    def GetUniqueId(self): return self.uid
    def GetMediaPoolItem(self): return self.mpi
    def GetName(self): return self.name
    def SetName(self, n):
        self.set_calls.append(n)
        self.name = n
        return True
    def GetStart(self): return self.start
    def GetClipColor(self): return self.color
    def GetFlagList(self): return self.flags
    def GetMarkers(self): return self.markers
    def GetTrackTypeAndIndex(self): return [self.track_type, self.track]
    def GetClipEnabled(self): return self.enabled
    def GetType(self): return self.item_type


class Timeline:
    def __init__(self, tracks, name="Edit_v3", uid="tl-1", selection=None,
                 audio_tracks=None, disabled_tracks=(), locked_tracks=(), track_names=None):
        self.tracks, self.name, self.uid, self.selection = tracks, name, uid, selection
        self.audio_tracks = audio_tracks or []
        self.disabled_tracks = set(disabled_tracks)
        self.locked_tracks = set(locked_tracks)
        self.track_names = track_names or {}

    def GetName(self): return self.name
    def GetUniqueId(self): return self.uid
    def GetTrackCount(self, kind):
        return len(self.audio_tracks) if kind == "audio" else (len(self.tracks) if kind == "video" else 0)
    def GetItemListInTrack(self, kind, idx):
        return self.audio_tracks[idx - 1] if kind == "audio" else self.tracks[idx - 1]
    def GetSelectedClips(self): return self.selection
    def GetIsTrackEnabled(self, kind, idx): return (kind, idx) not in self.disabled_tracks
    def GetIsTrackLocked(self, kind, idx): return (kind, idx) in self.locked_tracks
    def GetTrackName(self, kind, idx): return self.track_names.get((kind, idx), "")


class Project:
    def __init__(self, timelines, current=None):
        self.timelines, self.current = timelines, current

    def GetCurrentTimeline(self): return self.current
    def GetTimelineCount(self): return len(self.timelines)
    def GetTimelineByIndex(self, i): return self.timelines[i - 1]


class ResolveStub:
    def __init__(self, version): self.version = version
    def GetVersion(self): return self.version


# ---------------------------------------------------------------------------
# Numbering
# ---------------------------------------------------------------------------

items = plain("a.mov", "b.mov", "c.mov")
check("numbering default: replace, pad 4, from 10 step 10",
      names(items, [num()]), ["0010", "0020", "0030"])
check("numbering template + start + increment + padding",
      names(items, [num(num_template="SH_{n}", num_start=100, num_increment=5, num_padding=3)]),
      ["SH_100", "SH_105", "SH_110"])
check("numbering before name with separator",
      names(items, [num(num_placement="before", num_separator="-", num_padding=2,
                        num_start=1, num_increment=1)]),
      ["01-a.mov", "02-b.mov", "03-c.mov"])
check("numbering after name",
      names(items, [num(num_placement="after", num_template="v{n}", num_padding=3,
                        num_start=1, num_increment=1)]),
      ["a.mov_v001", "b.mov_v002", "c.mov_v003"])
check("padding narrower than the number does not truncate",
      names(plain("x"), [num(num_start=12345, num_padding=2)]), ["12345"])
check("format_number keeps a sign in front of the padding",
      br.format_number(-5, 3), "-005")

existing = ["SH_0040", "SH_0120_old", "XSH_0500", "SH_0030", "A001C003"]
check("continue (replace) matches whole names only",
      br.numbering_base(num(num_template="SH_{n}", num_start_mode="continue"), existing), 50)
check("continue (before) matches at the start, up to the separator",
      br.numbering_base(num(num_template="SH_{n}", num_placement="before",
                            num_start_mode="continue"), existing), 130)
check("continue (after) matches at the end, after the separator",
      br.numbering_base(num(num_template="{n}", num_placement="after", num_separator="_",
                            num_start_mode="continue"), ["clip_0070", "clip_x", "clip0900"]), 80)
check("continue with no match falls back to the start number",
      br.numbering_base(num(num_template="EP_{n}", num_start=7, num_start_mode="continue"),
                        existing), 7)
check("continue treats other tokens in the template as wildcards",
      br.numbering_base(num(num_template="{track}_{n}", num_start_mode="continue"),
                        ["V1_0010", "V2_0090", "V3x"]), 100)
check("continue drives compute_new_names",
      names(plain("new1", "new2"), [num(num_template="SH_{n}", num_start_mode="continue")],
            all_names=existing),
      ["SH_0050", "SH_0060"])
check("'start at' ignores existing names",
      br.numbering_base(num(num_template="SH_{n}", num_start=10), existing), 10)

# Full-timeline positions: a subset keeps the numbers a full run gives it.
full = plain("a", "b", "c", "d")
subset = [full[1], full[3]]
full_index_of = {i["uid"]: n for n, i in enumerate(full)}
check("count over shown clips renumbers the subset",
      names(subset, [num()], full_index_of=full_index_of), ["0010", "0020"])
check("count over the whole timeline keeps full-timeline numbers",
      names(subset, [num(num_count_over="timeline")], full_index_of=full_index_of),
      ["0020", "0040"])
check("full-timeline counting without an index (Media Pool tab) counts the shown clips",
      names(subset, [num(num_count_over="timeline")]), ["0010", "0020"])

two = [num(num_template="A{n}", num_start=1, num_increment=1, num_padding=1),
       num(num_template="B{n}", num_placement="after", num_separator="", num_start=10,
           num_increment=10, num_padding=1)]
check("two numbering ops keep their own sequences",
      names(plain("x", "y"), two), ["A1B10", "A2B20"])
check("a disabled numbering op is skipped",
      names(plain("x"), [num(enabled=False)]), ["x"])
check("numbering_regex refuses a template without {n}",
      br.numbering_regex(num(num_template="SH_")), None)
check("pipeline_needs_all_names only for an enabled continue op",
      (br.pipeline_needs_all_names([num()]),
       br.pipeline_needs_all_names([num(num_start_mode="continue")]),
       br.pipeline_needs_all_names([num(num_start_mode="continue", enabled=False)])),
      (False, True, False))

# ---------------------------------------------------------------------------
# Clean Name / Change Case
# ---------------------------------------------------------------------------

for raw, want in [
    ("A001C003_220101_R1AB.mov", "A001C003_220101_R1AB"),
    ("plate_[0001-0100].exr", "plate"),
    ("plate [1001-1100]", "plate"),
    ("clip.R3D", "clip"),
    ("clip.braw", "clip"),
    ("SH_010.v002", "SH_010.v002"),
    ("Shot 1.5 final", "Shot 1.5 final"),
    (".hidden", ".hidden"),
    ("[0001-0100]", "[0001-0100]"),
]:
    check(f"clean_name {raw!r}", br.clean_name(raw), want)
check("clean_name extension only", br.clean_name("p_[01-10].exr", True, False), "p_[01-10]")
check("clean_name range only keeps extension", br.clean_name("p_[01-10].exr", False, True), "p.exr")
check("Clean Name op in a pipeline",
      names(plain("plate_[0001-0100].exr"), [RenameOp(OpType.CLEAN_NAME)]), ["plate"])

check("upper keeps extension", br.change_case("my_clip-name.mov", "upper", True), "MY_CLIP-NAME.mov")
check("upper including extension", br.change_case("my_clip.mov", "upper", False), "MY_CLIP.MOV")
check("lower", br.change_case("SH_010.MOV", "lower", True), "sh_010.MOV")
check("title keeps separators", br.change_case("my_clip-name final.mov", "title", True),
      "My_Clip-Name Final.mov")
check("title lowercases the rest of a word", br.change_case("ABC_DEF", "title", True), "Abc_Def")
check("capitalize touches only the first letter",
      br.change_case("sH_010", "capitalize", True), "SH_010")
check("change case on an empty name", br.change_case("", "title", True), "")
check("Change Case op in a pipeline",
      names(plain("a_b.mov"), [RenameOp(OpType.CHANGE_CASE, case_mode="upper")]), ["A_B.mov"])

# ---------------------------------------------------------------------------
# Tokens and the existing operations
# ---------------------------------------------------------------------------

tok_items = [{"name": "A001.mov", "uid": "u",
              "tokens": {"{source}": "A001", "{track}": "V2", "{timeline}": "Edit_v3"}}]
check("timeline tokens in prefix",
      names(tok_items, [RenameOp(OpType.PREFIX, affix_text="{track}_")]), ["V2_A001.mov"])
check("timeline tokens in a numbering template",
      names(tok_items, [num(num_template="{timeline}_{n}_{source}", num_padding=3,
                            num_start=1, num_increment=1)]),
      ["Edit_v3_001_A001"])
check("date tokens still expand",
      names(plain("x"), [RenameOp(OpType.SUFFIX, affix_text="_{date}")]), ["x_2026-11-24"])
check("timeline tokens are left literal without values (Media Pool tab)",
      names(plain("x"), [RenameOp(OpType.SUFFIX, affix_text="_{track}")]), ["x_{track}"])
check("case-insensitive replace treats backslashes in the replacement literally",
      names(plain("Shot"), [RenameOp(OpType.SEARCH_REPLACE, search_text="shot",
                                     replace_text="a\\1", case_sensitive=False)]),
      ["a\\1"])
check("remove ops unchanged",
      [br.apply_pipeline("ABCDEF", [RenameOp(OpType.REMOVE_START, remove_count=2)], NOW),
       br.apply_pipeline("ABCDEF", [RenameOp(OpType.REMOVE_END, remove_count=2)], NOW),
       br.apply_pipeline("ABCDEF", [RenameOp(OpType.REMOVE_POSITION, remove_count=2,
                                             remove_position=1)], NOW)],
      ["CDEF", "ABCD", "ADEF"])
check("apply_pipeline still works without a ctx (v1 call shape)",
      br.apply_pipeline("x", [num(num_start=3, num_padding=1)], NOW), "3")

# ---------------------------------------------------------------------------
# Attribute filters
# ---------------------------------------------------------------------------

red = br.read_attrs(TItem("r", MPI("r"), 0, color="Orange", flags=["Red"],
                          markers={10: {"color": "Blue"}, 20: {"color": "Green"}}))
bare = br.read_attrs(TItem("b", MPI("b"), 0))
check("read_attrs", red, {"clip_color": "Orange", "flags": ["Red"],
                          "marker_colors": ["Blue", "Green"], "marker_count": 2})
check("read_attrs with missing methods", br.read_attrs(object()),
      {"clip_color": "", "flags": [], "marker_colors": [], "marker_count": 0})


def m(info, **f):
    return br.item_matches_attr_filters(info, dict(br.DEFAULT_ATTR_FILTERS, **f))


check("filters: Any passes everything", (m(red), m(bare)), (True, True))
check("filters: clip color", (m(red, clip_color="Orange"), m(bare, clip_color="Orange"),
                              m(red, clip_color="None"), m(bare, clip_color="None")),
      (True, False, False, True))
check("filters: flag", (m(red, flag="Red"), m(red, flag="Blue"), m(bare, flag="None"),
                        m(red, flag="None")), (True, False, True, False))
check("filters: markers", (m(red, marker="Has markers"), m(bare, marker="Has markers"),
                           m(bare, marker="No markers"), m(red, marker="Green"),
                           m(red, marker="Red")), (True, False, True, True, False))

# ---------------------------------------------------------------------------
# Timeline collection, scope, filters
# ---------------------------------------------------------------------------

src_a = MPI("A001C003.mov")
src_b = MPI("B002_[0001-0100].exr")
v1 = [TItem("u1", src_a, 90000, track=1), TItem("u2", src_b, 90100, track=1)]
v2 = [TItem("u3", src_a, 90000, track=2, color="Blue"), TItem("u4", None, 90050, track=2)]
timeline = Timeline([v1, v2])
tl_items = br.get_timeline_items(timeline)
check("timeline order: start, then track",
      [i["uid"] for i in tl_items], ["uid:u1", "uid:u3", "uid:u4", "uid:u2"])
check("timeline item tokens",
      tl_items[3]["tokens"], {"{source}": "B002", "{track}": "V1", "{timeline}": "Edit_v3"})
check("item without a media pool clip has no source", tl_items[2]["source_name"], "")
check("track filter",
      [i["uid"] for i in br.filter_timeline_items(tl_items, {2}, br.DEFAULT_ATTR_FILTERS)],
      ["uid:u3", "uid:u4"])
check("track filter None means all tracks",
      len(br.filter_timeline_items(tl_items, None, br.DEFAULT_ATTR_FILTERS)), 4)
check("attr filter on timeline items",
      [i["uid"] for i in br.filter_timeline_items(tl_items, None,
                                                  dict(br.DEFAULT_ATTR_FILTERS, clip_color="Blue"))],
      ["uid:u3"])
check("track_range_label", (br.track_range_label(tl_items),
                            br.track_range_label(tl_items[:1]),
                            br.track_range_label([{"track": 1}, {"track": 3}])),
      ("V1–V2", "V1", "V1, V3"))
check("get_timeline_items(None)", br.get_timeline_items(None), [])

# Selection: fresh wrappers per call, so matching must be by uid; audio dropped.
sel = [TItem("u2", src_b, 90100), TItem("u3", src_a, 90000, track=2),
       TItem("a1", src_a, 90000, track_type="audio")]
picked, ignored = br.filter_to_selection(tl_items, sel)
check("selection matches by uid, in timeline order",
      [i["uid"] for i in picked], ["uid:u3", "uid:u2"])
check("audio items in a selection are ignored and counted", ignored, 1)
check("selection API present vs missing",
      (br.get_timeline_selection(Timeline([], selection=[])),
       br.get_timeline_selection(type("Old", (), {"GetSelectedClips": None})())),
      ([], None))

# Numbering a selection with full-timeline positions.
fio = {i["uid"]: n for n, i in enumerate(tl_items)}
check("selected clips keep full-timeline numbers",
      names(picked, [num(num_template="SH_{n}", num_count_over="timeline")],
            full_index_of=fio),
      ["SH_0020", "SH_0040"])

check("rename support detected from a timeline item",
      (br.timeline_rename_supported(ResolveStub([19, 0]), timeline),
       br.timeline_rename_supported(ResolveStub([21, 0]),
                                    Timeline([[TItem("x", src_a, 0, has_setname=False)]]))),
      (True, False))
check("rename support from the version on an empty timeline",
      (br.timeline_rename_supported(ResolveStub([20, 2, 0]), Timeline([])),
       br.timeline_rename_supported(ResolveStub([20, 1, 4]), Timeline([])),
       br.timeline_rename_supported(ResolveStub(None), None)),
      (True, False, False))

# ---------------------------------------------------------------------------
# Rename, undo, restore (timeline)
# ---------------------------------------------------------------------------

ops = [num(num_template="SH_{n}")]
shown = br.filter_timeline_items(tl_items, None, br.DEFAULT_ATTR_FILTERS)
pairs = list(zip(shown, names(shown, ops)))
record, failed = br.execute_rename(pairs, kind="timeline", timeline_uid="tl-1",
                                   timeline_name="Edit_v3")
check("timeline rename writes the instances",
      [t.name for t in v1 + v2], ["SH_0010", "SH_0040", "SH_0020", "SH_0030"])
check("timeline rename leaves the media pool alone",
      (src_a.name, src_a.set_calls, src_b.set_calls), ("A001C003.mov", [], []))
check("undo record", (record.kind, record.timeline_uid, len(record.mappings), failed),
      ("timeline", "tl-1", 4, 0))

other_tl = Timeline([[TItem("zz", src_a, 0)]], name="Other", uid="tl-2")
project = Project([other_tl, timeline], current=other_tl)
check("find_timeline_by_uid looks past the current timeline",
      br.find_timeline_by_uid(project, "tl-1") is timeline, True)
check("undo reverts by uid", br.execute_undo(record, project), 4)
check("names after undo", [t.name for t in v1 + v2],
      ["A001C003.mov", "B002_[0001-0100].exr", "A001C003.mov", "Title"])
check("undo never touched the other timeline", other_tl.tracks[0][0].set_calls, [])
check("undo of a deleted timeline reverts nothing",
      br.execute_undo(br.UndoRecord("x", [("uid:u1", "a", "b")], "timeline", "gone"), project), 0)

# undo_lookup: duplicates by name are told apart by uid
dup = [{"uid": "uid:1", "name": "SH"}, {"uid": "uid:2", "name": "SH"}]
check("undo_lookup by uid",
      [(i["uid"], old) for i, old in br.undo_lookup(dup, [("uid:2", "b", "SH"), ("uid:1", "a", "SH")])],
      [("uid:2", "b"), ("uid:1", "a")])
check("undo_lookup falls back to the new name once per item",
      [(i["uid"], old) for i, old in br.undo_lookup(dup, [("x", "a", "SH"), ("y", "b", "SH")])],
      [("uid:1", "a"), ("uid:2", "b")])

v2[0].name = "SH_0099"
plan = br.restore_plan(br.get_timeline_items(timeline))
check("restore plan: only items whose name differs, with a source",
      [(i["uid"], n) for i, n in plan], [("uid:u3", "A001C003.mov")])
rec, _ = br.execute_rename(plan, kind="timeline", timeline_uid="tl-1", verb="Restored")
check("restore renames and is undoable",
      (v2[0].name, rec.description, rec.mappings),
      ("A001C003.mov", "Restored 1 timeline clip", [("uid:u3", "SH_0099", "A001C003.mov")]))

failing = TItem("f", src_a, 0)
failing.SetName = lambda n: False
rec, failed = br.execute_rename([({"item": failing, "name": "a", "uid": "f"}, "b")])
check("a failed SetName is counted and not recorded", (rec, failed), (None, 1))

blank = TItem("e", src_a, 0, name="abc")
rec, failed = br.execute_rename([({"item": blank, "name": "abc", "uid": "e"}, "  ")])
check("a rename to a blank name is skipped, not written",
      (rec, failed, blank.set_calls), (None, 1, []))

# ---------------------------------------------------------------------------
# Media pool ordering
# ---------------------------------------------------------------------------

mp_items = [{"name": "b", "bin_index": 0, "start_tc": "02:00:00:00"},
            {"name": "A", "bin_index": 1, "start_tc": "01:00:00:00"},
            {"name": "c", "bin_index": 2, "start_tc": ""}]
check("sort: bin order", [i["name"] for i in br.sort_media_pool_items(mp_items, "Bin order")],
      ["b", "A", "c"])
check("sort: name, case-insensitive",
      [i["name"] for i in br.sort_media_pool_items(mp_items, "Name")], ["A", "b", "c"])
check("sort: start TC, blanks last",
      [i["name"] for i in br.sort_media_pool_items(mp_items, "Start TC")], ["A", "b", "c"])
mp_clip = br._clip_to_item(MPI("x.mov", color="Teal", flags=["Red"]), 3)
check("media pool item dict", (mp_clip["uid"], mp_clip["type_label"], mp_clip["clip_color"],
                               mp_clip["flags"], mp_clip["bin_index"]),
      ("mpi-x.mov", "Video", "Teal", ["Red"], 3))
check("media pool filter: type + attrs",
      len(br.filter_media_pool_items([mp_clip], {"Video"}, dict(br.DEFAULT_ATTR_FILTERS, flag="Red"))
          + br.filter_media_pool_items([mp_clip], {"Audio"}, br.DEFAULT_ATTR_FILTERS)), 1)

# ---------------------------------------------------------------------------
# Presets and timecode
# ---------------------------------------------------------------------------

v1_op = {"op_type": "Add Prefix", "search_text": "", "replace_text": "", "case_sensitive": True,
         "use_regex": False, "affix_text": "X_", "remove_count": 0, "remove_position": 0,
         "enabled": True}
op = br.deserialize_op(v1_op)
check("v1 op loads with new-field defaults",
      (op.op_type, op.affix_text, op.num_template, op.case_mode), (OpType.PREFIX, "X_", "{n}", "upper"))
round_trip = br.deserialize_op(br.serialize_op(num(num_template="S{n}", num_start_mode="continue")))
check("numbering op round-trips", (round_trip.num_template, round_trip.num_start_mode),
      ("S{n}", "continue"))
p = br.preset_from_dict({"name": "old", "operations": [v1_op], "filters": {"FilterVideo": False}})
check("v1 preset loads on the media pool tab", (p.tab, p.extra, p.include_subfolders),
      ("media_pool", {}, False))
check("preset round-trips", br.preset_from_dict(br.preset_to_dict(
    br.RenamePreset("n", [], {}, True, "timeline", {"tl_scope": "selected"}))).extra,
      {"tl_scope": "selected"})

check("timecode 25 fps", br.frames_to_tc(90000, 25), "01:00:00:00")
check("timecode 23.976 counts at 24", br.frames_to_tc(86400 + 23, 23.976), "01:00:00:23")
check("drop-frame minute boundary", br.frames_to_tc(1800, 29.97, True), "00:01:00;02")
check("drop-frame ten-minute boundary", br.frames_to_tc(17982, 29.97, True), "00:10:00;00")
check("drop-frame one hour", br.frames_to_tc(107892, 29.97, True), "01:00:00;00")

# ---------------------------------------------------------------------------
# v2.1 regression & Phase 2 tests
# ---------------------------------------------------------------------------

with open(SCRIPT, encoding="utf-8") as _fh:
    _hdr = _fh.read(2000)
check("Version header matches SCRIPT_VERSION",
      f"Version: {br.SCRIPT_VERSION}" in _hdr, True)

# Dot-suffix preservation & clean_name sanitize
for raw in ("shot.v01a", "shot.final", "shot.draft", "shot.comp"):
    check(f"clean_name preserves {raw}", br.clean_name(raw), raw)
check("clean_name sanitize replaces unsafe chars and trims while keeping ext",
      br.clean_name("  SH_01:take/2*?.mov ", False, True, sanitize=True),
      "SH_01_take_2__.mov")

# Single-pass expand_tokens & regex token escaping
check("expand_tokens is single-pass",
      br.expand_tokens("{source}_X", NOW, {"{source}": "clip_{date}"}),
      "clip_{date}_X")
check("SEARCH_REPLACE regex escapes regex metacharacters from expanded tokens",
      names([{"name": "A.B_01.mov", "uid": "u", "tokens": {"{source}": "A.B"}}],
            [RenameOp(OpType.SEARCH_REPLACE, search_text="^{source}",
                      replace_text="Z", use_regex=True)]),
      ["Z_01.mov"])
check("SEARCH_REPLACE ignores empty expanded search in case-insensitive and regex modes",
      [names([{"name": "clip", "uid": "u", "tokens": {"{reel}": ""}}],
             [RenameOp(OpType.SEARCH_REPLACE, search_text="{reel}", replace_text="X",
                       case_sensitive=False)]),
       names([{"name": "clip", "uid": "u", "tokens": {"{reel}": ""}}],
             [RenameOp(OpType.SEARCH_REPLACE, search_text="{reel}", replace_text="X",
                       use_regex=True)])],
      [["clip"], ["clip"]])

# Continue + COUNT_TIMELINE no double-count & REMOVE_END boundary
check("Continue + COUNT_TIMELINE uses shown index rather than full_index",
      names(subset, [num(num_template="SH_{n}", num_start_mode="continue",
                         num_count_over="timeline")],
            all_names=["SH_0040"], full_index_of=full_index_of),
      ["SH_0050", "SH_0060"])
check("REMOVE_END removes entire name when remove_count >= len(name)",
      [br.apply_pipeline("ABC", [RenameOp(OpType.REMOVE_END, remove_count=3)], NOW),
       br.apply_pipeline("ABC", [RenameOp(OpType.REMOVE_END, remove_count=10)], NOW)],
      ["", ""])

# Before extension toggles
check("Suffix before extension",
      names(plain("clip.mov", "noext"),
            [RenameOp(OpType.SUFFIX, affix_text="_v01", affix_before_ext=True)]),
      ["clip_v01.mov", "noext_v01"])
check("Numbering after name before extension & Continue matching before ext",
      names(plain("shot.exr"),
            [num(num_placement="after", num_before_ext=True, num_template="v{n}",
                 num_padding=2, num_increment=1, num_start_mode="continue")],
            all_names=["other_v03.exr"]),
      ["shot_v04.exr"])

# Two-pass undo_lookup (missing UID entry cannot steal UID-matched item)
dup2 = [{"uid": "uid:1", "name": "SH"}, {"uid": "uid:2", "name": "SH"}]
check("undo_lookup two-pass prevents name fallback stealing another mapping's UID item",
      [(i["uid"], old) for i, old in br.undo_lookup(
          dup2, [("missing-uid", "oldA", "SH"), ("uid:2", "oldB", "SH")])],
      [("uid:1", "oldA"), ("uid:2", "oldB")])

# Empty UID guard in find_timeline_by_uid
empty_uid_tl = Timeline([], name="Blank", uid="")
check("find_timeline_by_uid refuses empty uid",
      br.find_timeline_by_uid(Project([empty_uid_tl], current=empty_uid_tl), ""),
      None)

# Geometric UID distinguishes tracks
g_v1 = TItem("", MPI("A.mov"), 10, track_type="video", track=1)
g_v2 = TItem("", MPI("A.mov"), 10, track_type="video", track=2)
check("timeline_item_uid geometric fallback includes track",
      br.timeline_item_uid(g_v1) != br.timeline_item_uid(g_v2), True)

# Conform tokens + timeline safety/audio filters + transition skip
meta_mpi = MPI("CamA_001.mxf", reel="A001", scene="12A", shot="SH010", take="3", start_tc="01:00:00:00")
tr_item = TItem("tr1", None, 95, item_type="transition")
title_item = TItem("t1", None, 100, track=1, name="Lower Third")
dis_item = TItem("d1", meta_mpi, 110, track=1, enabled=False)
locked_item = TItem("l1", meta_mpi, 120, track=2)
aud_item = TItem("a1", meta_mpi, 100, track_type="audio", track=1)
ok_vid = TItem("v1", meta_mpi, 100, track=1)
tl_adv = Timeline([[tr_item, title_item, dis_item, ok_vid], [locked_item]],
                  audio_tracks=[[aud_item]],
                  locked_tracks={("video", 2)},
                  track_names={("video", 1): "Main Vid", ("audio", 1): "Sync Aud"})
adv_items = br.get_timeline_items(tl_adv, include_audio=True, with_meta_tokens=True, fps=25.0)
check("transitions skipped and video+audio items collected",
      [i["type_label"] for i in adv_items], ["V1", "V1", "A1", "V1", "V2"])
toks_ok = next(i for i in adv_items if i["uid"] == "uid:v1")["tokens"]
check("conform tokens populated on timeline item",
      (toks_ok["{reel}"], toks_ok["{scene}"], toks_ok["{shot}"], toks_ok["{take}"],
       toks_ok["{track_name}"], toks_ok["{ext}"], toks_ok["{source_raw}"], toks_ok["{tc}"]),
      ("A001", "12A", "SH010", "3", "Main Vid", ".mxf", "CamA_001.mxf", "00-00-04-00"))
safe_items = br.filter_timeline_items(adv_items, None, br.DEFAULT_ATTR_FILTERS,
                                      skip_non_media=True, skip_disabled=True, skip_locked=True)
check("timeline safety filters skip titles, disabled clips, locked tracks",
      [i["uid"] for i in safe_items], ["uid:v1", "uid:a1"])

# Selection + subfolders in get_selected_media_pool_items
class BinStub:
    def __init__(self, name, clips, subs=()):
        self._name, self._clips, self._subs = name, list(clips), list(subs)
    def GetUniqueId(self): return "bin-" + self._name
    def GetName(self): return self._name
    def GetClipList(self): return self._clips
    def GetSubFolderList(self): return self._subs

class MPStub:
    def __init__(self, cur, sel):
        self._cur, self._sel = cur, sel
    def GetCurrentFolder(self): return self._cur
    def GetSelectedClips(self): return self._sel

c1, c2, c3 = MPI("SH_2.mov", uid="c1"), MPI("SH_10.mov", uid="c2"), MPI("SH_1.mov", uid="c3")
sub_bin = BinStub("Sub", [c2, c1])  # c1 duplicated across selection & bin
top_bin = BinStub("Top", [], [sub_bin])
empty_bin = BinStub("Empty", [])
proj_mp = type("P", (), {"GetMediaPool": lambda self: MPStub(BinStub("Cur", [c3]), [c1, top_bin])})()
sel_res, had_sel = br.get_selected_media_pool_items(proj_mp, include_subfolders=True)
check("selected clips + bin recursion deduplicates by UID",
      (had_sel, [i["name"] for i in sel_res], [i["tokens"]["{bin}"] for i in sel_res]),
      (True, ["SH_2.mov", "SH_10.mov"], ["Cur", "Sub"]))
proj_empty = type("P", (), {"GetMediaPool": lambda self: MPStub(BinStub("Cur", [c3]), [empty_bin])})()
empty_res, empty_had = br.get_selected_media_pool_items(proj_empty)
check("empty selected bin returns 0 items with had_selection=True",
      (empty_res, empty_had), ([], True))

# Natural sort (SH_2 before SH_10) & FPS DF parsing
check("natural sort puts SH_2 before SH_10",
      [i["name"] for i in br.sort_media_pool_items(
          [{"name": "SH_10", "bin_index": 0}, {"name": "SH_2", "bin_index": 1}], "Name")],
      ["SH_2", "SH_10"])
check("parse_fps_and_df handles '29.97 DF'", br.parse_fps_and_df("29.97 DF", "0"), (29.97, True))

# analyze_preview_names: changed-only collisions, case-insensitivity, blanks, unsafe chars
existing_items = [{"name": "KeepDup", "uid": "k1"}, {"name": "KeepDup", "uid": "k2"},
                  {"name": "TargetClip", "uid": "t1"}, {"name": "Other", "uid": "o1"}]
res_no_change = br.analyze_preview_names(
    existing_items[:2], ["KeepDup", "KeepDup"], all_items=existing_items,
    operations=[RenameOp(OpType.PREFIX, affix_text="Z_")])
check("unchanged duplicates do not trigger collision warning", res_no_change["collision_uids"], set())
res_clash = br.analyze_preview_names(
    [existing_items[3]], ["targetclip"], all_items=existing_items,
    operations=[RenameOp(OpType.NUMBERING)])
check("case-insensitive collision against hidden/unselected item detected",
      res_clash["collision_uids"], {"o1"})
res_flags = br.analyze_preview_names(
    [{"name": "A", "uid": "u1"}, {"name": "B", "uid": "u2"}],
    ["", "bad:name"], operations=[RenameOp(OpType.SEARCH_REPLACE, search_text="x", replace_text="y")])
check("blank and filename-unsafe results flagged separately",
      (res_flags["blank_uids"], res_flags["unsafe_uids"], res_flags["changed_count"]),
      ({"u1"}, {"u2"}, 1))

# Preset JSON resilience & new fields
p2 = br.RenamePreset("V21", [br.serialize_op(RenameOp(OpType.SUFFIX, affix_text="_v1", affix_before_ext=True))])
raw_bad_mix = json.dumps([
    br.preset_to_dict(p2),
    {"no_name": True},
    {"name": "Partial", "operations": [{"op_type": "Add Prefix", "affix_text": "X_"}, {"op_type": "BAD_OP"}]},
])
loaded = br.presets_from_json(raw_bad_mix)
check("presets_from_json preserves new fields and isolates malformed presets/ops",
      (len(loaded), loaded[0].operations[0].get("affix_before_ext"), len(loaded[1].operations)),
      (2, True, 1))

# ---------------------------------------------------------------------------
# Trim to Length (v2.2)
# ---------------------------------------------------------------------------

check("trim_name from start (longer, equal, shorter, empty)",
      [br.trim_name("ABCDEFGH", 4),
       br.trim_name("ABCD", 4),
       br.trim_name("AB", 4),
       br.trim_name("", 4)],
      ["ABCD", "ABCD", "AB", ""])

check("trim_name from end (longer, equal, shorter, empty)",
      [br.trim_name("ABCDEFGH", 4, from_end=True),
       br.trim_name("ABCD", 4, from_end=True),
       br.trim_name("AB", 4, from_end=True),
       br.trim_name("", 4, from_end=True)],
      ["EFGH", "ABCD", "AB", ""])

check("trim_name zero and negative length return empty string",
      [br.trim_name("ABCDEF.mov", 0, False, False),
       br.trim_name("ABCDEF.mov", 0, True, False),
       br.trim_name("ABCDEF.mov", 0, False, True),
       br.trim_name("ABCDEF.mov", 0, True, True),
       br.trim_name("ABCDEF.mov", -3, False, False),
       br.trim_name("ABCDEF.mov", -3, True, True)],
      ["", "", "", "", "", ""])

check("trim_name keep_extension with known media extensions, dot-versions, and leading dots",
      [br.trim_name("A001C003_220101.mov", 8, from_end=False, keep_extension=True),
       br.trim_name("A001C003_220101.mov", 6, from_end=True, keep_extension=True),
       br.trim_name("plate_shot_01.exr", 5, from_end=True, keep_extension=True),
       br.trim_name("SH_010.v002", 6, from_end=False, keep_extension=True),
       br.trim_name("SH_010.v002", 4, from_end=True, keep_extension=True),
       br.trim_name("no_extension_here", 4, from_end=True, keep_extension=True),
       br.trim_name(".hidden", 4, from_end=False, keep_extension=True),
       br.trim_name(".hidden", 4, from_end=True, keep_extension=True)],
      ["A001C003.mov", "220101.mov", "ot_01.exr", "SH_010", "v002", "here", ".hid", "dden"])

check("OpType.TRIM in apply_pipeline and compute_new_names",
      [br.apply_pipeline("A001C003.mov",
                         [RenameOp(OpType.TRIM, trim_length=4, trim_from_end=True, trim_keep_ext=True)],
                         NOW),
       names(plain("A001C003.mov", "B002_long.exr"),
             [RenameOp(OpType.TRIM, trim_length=4, trim_from_end=True, trim_keep_ext=True),
              RenameOp(OpType.PREFIX, affix_text="SH_")]),
       names(plain("ABCDEF"), [RenameOp(OpType.TRIM, trim_length=2, enabled=False)])],
      ["C003.mov", ["SH_C003.mov", "SH_long.exr"], ["ABCDEF"]])

check("RenameOp.describe() for OpType.TRIM",
      [RenameOp(OpType.TRIM, trim_length=8, trim_from_end=False, trim_keep_ext=False).describe(),
       RenameOp(OpType.TRIM, trim_length=1, trim_from_end=True, trim_keep_ext=False).describe(),
       RenameOp(OpType.TRIM, trim_length=6, trim_from_end=True, trim_keep_ext=True).describe(),
       RenameOp(OpType.TRIM, trim_length=1, trim_from_end=False, trim_keep_ext=True).describe()],
      ["Trim to first 8 chars",
       "Trim to last 1 char",
       "Trim to last 6 chars (keep extension)",
       "Trim to first 1 char (keep extension)"])

trim_op = RenameOp(OpType.TRIM, trim_length=6, trim_from_end=True, trim_keep_ext=True)
rt_trim = br.deserialize_op(br.serialize_op(trim_op))
p_trim = br.RenamePreset("TrimEnd", [br.serialize_op(trim_op)])
loaded_trim = br.presets_from_json(br.presets_to_json([p_trim]))
loaded_trim_op = br.deserialize_op(loaded_trim[0].operations[0])
old_trim_defaults = br.deserialize_op({"op_type": "Trim to Length"})
check("Trim op serialization, preset JSON round-trip, and old preset compatibility",
      [(rt_trim.op_type, rt_trim.trim_length, rt_trim.trim_from_end, rt_trim.trim_keep_ext),
       (len(loaded_trim), loaded_trim_op.op_type, loaded_trim_op.trim_length,
        loaded_trim_op.trim_from_end, loaded_trim_op.trim_keep_ext),
       (op.trim_length, op.trim_from_end, op.trim_keep_ext),
       (old_trim_defaults.trim_length, old_trim_defaults.trim_from_end, old_trim_defaults.trim_keep_ext)],
      [(OpType.TRIM, 6, True, True),
       (1, OpType.TRIM, 6, True, True),
       (8, False, False),
       (8, False, False)])

# ---------------------------------------------------------------------------
# Trim by Delimiter & Collision Resolution (v2.3)
# ---------------------------------------------------------------------------

check("trim_by_delimiter all 4 modes",
      [br.trim_by_delimiter("A001_C003_220101_R1AB", "_", br.DELIM_KEEP_FIRST, 2),
       br.trim_by_delimiter("A001_C003_220101_R1AB", "_", br.DELIM_KEEP_LAST, 2),
       br.trim_by_delimiter("A001_C003_220101_R1AB", "_", br.DELIM_DROP_FIRST, 1),
       br.trim_by_delimiter("A001_C003_220101_R1AB", "_", br.DELIM_DROP_LAST, 1)],
      ["A001_C003", "220101_R1AB", "C003_220101_R1AB", "A001_C003_220101"])

check("trim_by_delimiter multi-char, absent, empty delimiter, and boundary counts",
      [br.trim_by_delimiter("SH010--plate--v002", "--", br.DELIM_KEEP_FIRST, 2),
       br.trim_by_delimiter("plain.mov", "_", br.DELIM_KEEP_FIRST, 1, keep_extension=True),
       br.trim_by_delimiter("A_B.mov", "", br.DELIM_KEEP_FIRST, 1),
       br.trim_by_delimiter("A_B.mov", "_", br.DELIM_KEEP_FIRST, 0, keep_extension=True),
       br.trim_by_delimiter("A_B.mov", "_", br.DELIM_KEEP_LAST, 0, keep_extension=True),
       br.trim_by_delimiter("A_B.mov", "_", br.DELIM_DROP_FIRST, 0, keep_extension=True),
       br.trim_by_delimiter("A_B.mov", "_", br.DELIM_DROP_LAST, 0, keep_extension=True),
       br.trim_by_delimiter("A_B.mov", "_", br.DELIM_KEEP_FIRST, 5, keep_extension=True),
       br.trim_by_delimiter("A_B.mov", "_", br.DELIM_DROP_FIRST, 2, keep_extension=True),
       br.trim_by_delimiter("A_B.mov", "_", br.DELIM_DROP_LAST, 2, keep_extension=True)],
      ["SH010--plate", "plain.mov", "A_B.mov", "", "", "A_B.mov", "A_B.mov", "A_B.mov", "", ""])

check("trim_by_delimiter keep_extension with media ext, dot-version, no ext, leading dot",
      [br.trim_by_delimiter("A001_C003_take1.mov", "_", br.DELIM_KEEP_FIRST, 2, keep_extension=True),
       br.trim_by_delimiter("A001_C003_take1.exr", "_", br.DELIM_KEEP_LAST, 1, keep_extension=True),
       br.trim_by_delimiter("SH_010.v002", ".", br.DELIM_KEEP_FIRST, 1, keep_extension=True),
       br.trim_by_delimiter("SH_010_take1", "_", br.DELIM_DROP_LAST, 1, keep_extension=True),
       br.trim_by_delimiter(".hidden_name", "_", br.DELIM_KEEP_FIRST, 1, keep_extension=True)],
      ["A001_C003.mov", "take1.exr", "SH_010", "SH_010", ".hidden"])

check("OpType.TRIM_DELIMITER pipeline, compute_new_names, and disabled skip",
      [br.apply_pipeline("A001_C003_take1.mov",
                         [RenameOp(OpType.TRIM_DELIMITER, delim_text="_",
                                   delim_mode=br.DELIM_KEEP_FIRST, delim_count=2, delim_keep_ext=True)],
                         NOW),
       names(plain("A001_C003_t1.mov", "B002_C004_t2.exr"),
             [RenameOp(OpType.TRIM_DELIMITER, delim_text="_",
                       delim_mode=br.DELIM_DROP_LAST, delim_count=1, delim_keep_ext=True),
              RenameOp(OpType.PREFIX, affix_text="PRJ_")]),
       names(plain("A_B_C"),
             [RenameOp(OpType.TRIM_DELIMITER, delim_text="_", delim_count=1, enabled=False)])],
      ["A001_C003.mov", ["PRJ_A001_C003.mov", "PRJ_B002_C004.exr"], ["A_B_C"]])

check("RenameOp.describe() for OpType.TRIM_DELIMITER",
      [RenameOp(OpType.TRIM_DELIMITER, delim_text="_", delim_mode=br.DELIM_KEEP_FIRST,
                delim_count=1, delim_keep_ext=False).describe(),
       RenameOp(OpType.TRIM_DELIMITER, delim_text="-", delim_mode=br.DELIM_KEEP_LAST,
                delim_count=2, delim_keep_ext=True).describe(),
       RenameOp(OpType.TRIM_DELIMITER, delim_text="_", delim_mode=br.DELIM_DROP_FIRST,
                delim_count=1, delim_keep_ext=False).describe(),
       RenameOp(OpType.TRIM_DELIMITER, delim_text=".", delim_mode=br.DELIM_DROP_LAST,
                delim_count=3, delim_keep_ext=True).describe()],
      ['Keep first 1 segment by "_"',
       'Keep last 2 segments by "-" (keep extension)',
       'Remove first 1 segment by "_"',
       'Remove last 3 segments by "." (keep extension)'])

delim_op = RenameOp(OpType.TRIM_DELIMITER, delim_text="-", delim_mode=br.DELIM_KEEP_LAST,
                    delim_count=2, delim_keep_ext=True)
rt_delim = br.deserialize_op(br.serialize_op(delim_op))
p_delim = br.RenamePreset("DelimLast2", [br.serialize_op(delim_op)], extra={"auto_disambiguate": True})
loaded_delim = br.presets_from_json(br.presets_to_json([p_delim]))
loaded_delim_op = br.deserialize_op(loaded_delim[0].operations[0])
old_delim_defaults = br.deserialize_op({"op_type": "Trim by Delimiter"})
check("Trim by Delimiter serialization, preset JSON round-trip, and legacy defaults",
      [(rt_delim.op_type, rt_delim.delim_text, rt_delim.delim_mode,
        rt_delim.delim_count, rt_delim.delim_keep_ext),
       (len(loaded_delim), loaded_delim[0].extra.get("auto_disambiguate"),
        loaded_delim_op.op_type, loaded_delim_op.delim_text,
        loaded_delim_op.delim_mode, loaded_delim_op.delim_count, loaded_delim_op.delim_keep_ext),
       (op.delim_text, op.delim_mode, op.delim_count, op.delim_keep_ext),
       (old_delim_defaults.delim_text, old_delim_defaults.delim_mode,
        old_delim_defaults.delim_count, old_delim_defaults.delim_keep_ext)],
      [(OpType.TRIM_DELIMITER, "-", br.DELIM_KEEP_LAST, 2, True),
       (1, True, OpType.TRIM_DELIMITER, "-", br.DELIM_KEEP_LAST, 2, True),
       ("_", br.DELIM_KEEP_FIRST, 1, False),
       ("_", br.DELIM_KEEP_FIRST, 1, False)])

# Collision resolution
trim_dummy_ops = [RenameOp(OpType.TRIM, trim_length=4)]
col_no_ext = plain("A001_t1", "A001_t2")
res_no_ext = br.resolve_collisions(col_no_ext, ["A001", "A001"], operations=trim_dummy_ops)
check("resolve_collisions without extension", res_no_ext, ["A001_01", "A001_02"])
check("resolve_collisions leaves zero collisions in analyze_preview_names (no ext)",
      br.analyze_preview_names(col_no_ext, res_no_ext, operations=trim_dummy_ops)["collision_uids"],
      set())

col_with_ext = plain("A001_t1.mov", "A001_t2.mov")
res_with_ext = br.resolve_collisions(col_with_ext, ["A001.mov", "A001.mov"], operations=trim_dummy_ops)
check("resolve_collisions preserves known media extension", res_with_ext, ["A001_01.mov", "A001_02.mov"])

col_unchanged_mix = plain("A001", "A001_t2", "A001_t3")
res_unchanged_mix = br.resolve_collisions(
    col_unchanged_mix, ["A001", "A001", "A001"], operations=trim_dummy_ops)
check("resolve_collisions keeps unchanged item and numbers only changed colliding items",
      res_unchanged_mix, ["A001", "A001_01", "A001_02"])

shown_one = [{"name": "A001_t1.mov", "uid": "s1"}]
all_with_hidden = shown_one + [{"name": "A001.mov", "uid": "h1"}, {"name": "A001_01.mov", "uid": "h2"}]
res_hidden = br.resolve_collisions(shown_one, ["A001.mov"], all_items=all_with_hidden, operations=trim_dummy_ops)
check("resolve_collisions avoids hidden untouched items and skips existing _01",
      res_hidden, ["A001_02.mov"])
check("resolve_collisions against hidden items leaves zero collisions",
      br.analyze_preview_names(shown_one, res_hidden, all_items=all_with_hidden,
                               operations=trim_dummy_ops)["collision_uids"],
      set())

col_case = plain("Shot_a", "shot_b")
res_case = br.resolve_collisions(col_case, ["Shot", "shot"], operations=trim_dummy_ops)
check("resolve_collisions is case-insensitive", res_case, ["Shot_01", "shot_02"])
check("resolve_collisions case-insensitive leaves zero collisions",
      br.analyze_preview_names(col_case, res_case, operations=trim_dummy_ops)["collision_uids"],
      set())

untouched_dups = plain("Keep", "Keep")
check("resolve_collisions ignores untouched duplicates and disabled pipelines",
      [br.resolve_collisions(untouched_dups, ["Keep", "Keep"], operations=trim_dummy_ops),
       br.resolve_collisions(col_no_ext, ["A001", "A001"], operations=[RenameOp(OpType.TRIM, enabled=False)])],
      [["Keep", "Keep"], ["A001", "A001"]])

col_blanks = plain("A", "B", "C_1", "C_2")
res_blanks = br.resolve_collisions(col_blanks, ["", "  ", "C", "C"], operations=trim_dummy_ops)
check("resolve_collisions leaves blank names untouched while resolving others",
      res_blanks, ["", "  ", "C_01", "C_02"])

# Phase 1: GetParentFolder {bin}, audio undo via GetItemsByUniqueIds, Compound/Fusion filter, generator skip
class _FolderStub:
    def __init__(self, name): self._name = name
    def GetName(self): return self._name

class _BinMPI:
    def __init__(self, name, uid, bin_name):
        self._name, self._uid, self._bin = name, uid, _FolderStub(bin_name)
    def GetName(self): return self._name
    def GetUniqueId(self): return self._uid
    def GetParentFolder(self): return self._bin
    def GetClipProperty(self, k=None): return {"Type": "Video"}.get(k, "") if k else {"Type": "Video"}
    def GetMetadata(self, k=None): return "" if k else {}

class _TlAudioItem:
    def __init__(self, name, uid, track_type, track_idx, start, mpi=None, item_type="video"):
        self._name, self._uid, self._tt, self._ti = name, uid, track_type, track_idx
        self._start, self._mpi, self._type = start, mpi, item_type
    def GetName(self): return self._name
    def SetName(self, n): self._name = n; return True
    def GetUniqueId(self): return self._uid
    def GetTrackTypeAndIndex(self): return [self._tt, self._ti]
    def GetStart(self): return self._start
    def GetEnd(self): return self._start + 25
    def GetLeftOffset(self): return 0
    def GetMediaPoolItem(self): return self._mpi
    def GetType(self): return self._type
    def GetClipEnabled(self): return True

_bmpi = _BinMPI("ShotA.mov", "mpi-a", "HeroPlates")
_tl_v = _TlAudioItem("ShotA.mov", "tv-1", "video", 1, 0, mpi=_bmpi, item_type="video")
_tl_g = _TlAudioItem("TitleGen", "tg-1", "video", 1, 25, mpi=_bmpi, item_type="generator")
_tl_a = _TlAudioItem("RenamedAudio", "ta-1", "audio", 1, 0, mpi=_bmpi, item_type="audio")

class _TlStub:
    def __init__(self):
        self.uid_calls = []
    def GetName(self): return "MainTL"
    def GetUniqueId(self): return "tl-main"
    def GetTrackCount(self, kind): return 1
    def GetIsTrackEnabled(self, kind, idx): return True
    def GetIsTrackLocked(self, kind, idx): return False
    def GetTrackName(self, kind, idx): return ""
    def GetItemListInTrack(self, kind, idx):
        return [_tl_v, _tl_g] if kind == "video" else [_tl_a]
    def GetItemsByUniqueIds(self, uids):
        self.uid_calls.append(list(uids))
        by_id = {"tv-1": _tl_v, "tg-1": _tl_g, "ta-1": _tl_a}
        return [by_id.get(u) for u in uids]

class _ProjStub:
    def __init__(self, tl): self._tl = tl
    def GetTimelineFromUniqueId(self, uid): return self._tl if uid == "tl-main" else None

_tl_stub = _TlStub()
_items_meta = br.get_timeline_items(_tl_stub, with_attrs=False, include_audio=True, with_meta_tokens=True)
check("{bin} token populated via GetParentFolder on Timeline tab",
      _items_meta[0]["tokens"].get("{bin}"), "HeroPlates")
check("generator item with MediaPoolItem has has_media=False",
      next(i for i in _items_meta if i["uid"] == "uid:tg-1")["has_media"], False)

_undo_rec = br.UndoRecord(
    description="undo audio",
    mappings=[("uid:ta-1", "OrigAudio", "RenamedAudio")],
    kind=br.TAB_TIMELINE, timeline_uid="tl-main", timeline_name="MainTL",
)
_rev_cnt = br.execute_undo(_undo_rec, _ProjStub(_tl_stub))
check("execute_undo reverts audio timeline clip via GetItemsByUniqueIds",
      (_rev_cnt, _tl_a.GetName(), _tl_stub.uid_calls),
      (1, "OrigAudio", [["ta-1"]]))

_cf_dict = {k: vals for k, _lbl, vals in br.CLIP_TYPE_FILTERS}
check("CLIP_TYPE_FILTERS includes 'Compound' and 'Fusion'",
      ("Compound" in _cf_dict["FilterCompound"], "Fusion" in _cf_dict["FilterFusion"]),
      (True, True))

# Phase 3: batch GetClipProperty skipEmpty + lightweight Media Pool undo
class _BatchPropsMPI:
    def __init__(self): self.calls = []
    def GetName(self): return "ClipB.mov"
    def GetMediaId(self): return "mp-b"
    def GetUniqueId(self): return "mp-b"
    def GetClipProperty(self, k=None, opts=None):
        self.calls.append((k, opts))
        return {"Type": "Video", "Start TC": "01:00:00:00", "Reel Name": "R02"}
    def GetMetadata(self, k=None): return {"Scene": "7"} if k is None else ""
_bp_mpi = _BatchPropsMPI()
_bp_item = br._clip_to_item(_bp_mpi, bin_name="Dailies")
check("_clip_to_item batches GetClipProperty(None, {'skipEmpty': True}) once",
      (len(_bp_mpi.calls), _bp_mpi.calls[0], _bp_item["tokens"]["{" + "reel" + "}"], _bp_item["tokens"]["{scene}"]),
      (1, (None, {"skipEmpty": True}), "R02", "7"))

_lw_item = br._clip_to_item(_bp_mpi, with_attrs=False, with_tokens=False)
check("_clip_to_item lightweight undo path skips extra GetClipProperty calls",
      (len(_bp_mpi.calls), _lw_item["uid"], _lw_item["name"]),
      (1, "mp-b", "ClipB.mov"))

print(f"\n{passes} passed, {len(fails)} failed")
sys.exit(1 if fails else 0)
