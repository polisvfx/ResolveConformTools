"""
Part J test: Render Scaled Plates.

The script calls main() at import (and would open a Fusion UIManager dialog), so
the real functions are extracted from source via ast and exec'd into one
namespace, the same way as Part E. The pure rules (target resolution, grouping,
merging, naming, manifest) are tested directly; plate collection, the manifest
stores and the slip-corrected append are driven against stub Resolve objects.

No Resolve needed.
"""

import __future__
import ast
import csv
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime, timezone


def _repo_root():
    try:
        here = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        cwd = os.path.abspath(os.getcwd())
        here = cwd if os.path.basename(cwd) == "tests" else os.path.join(cwd, "tests")
    return os.path.dirname(here)


REPO = _repo_root()
SCRIPT = os.path.join(REPO, "Render Scaled Plates.py")
WANTED = [
    "summary_headline", "custom_name_for",
    "parse_resolution", "parse_par", "round_even", "compute_target",
    "merge_plate_ranges", "group_by_resolution", "resolution_label",
    "render_timeline_name", "unique_name", "target_dir_for", "utc_now_iso",
    "build_manifest", "encode_manifest", "decode_manifest",
    "normalise_source_range", "parse_scale_value", "plan_lines", "_call",
    "item_uid", "_item_speed_pct", "_transition_handles_for_track",
    "_read_tl_settings", "_collect_raw_clips", "_apply_rule_to_records", "collect_plates",
    "get_or_create_bin", "timeline_markers", "first_free_frame",
    "read_manifest", "write_manifest", "list_timelines",
    "find_render_timelines", "placed_source_range", "_with_linked",
    "_pick_video_item", "append_plate", "fps_text", "configure_timeline",
    "build_render_timeline", "_timeline_has_duplicate_names",
    "queue_timeline", "_manifest_matches_run", "_export_pull_sheet",
    "run_create", "tl_name", "mark_range", "overlaps_range", "range_label",
    "initial_values", "factor_to_slider", "slider_to_factor_text",
]

_SELF_CONTAINED = (
    ast.Constant, ast.BinOp, ast.UnaryOp, ast.Tuple, ast.List, ast.Set, ast.Dict,
    ast.operator, ast.unaryop, ast.expr_context,
)


def extract(path, names):
    with open(path, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    consts = [n for n in tree.body
              if isinstance(n, ast.Assign) and len(n.targets) == 1
              and isinstance(n.targets[0], ast.Name) and n.targets[0].id.isupper()
              and all(isinstance(s, _SELF_CONTAINED) for s in ast.walk(n.value))]
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    missing = set(names) - {n.name for n in nodes}
    if missing:
        raise SystemExit(f"not found in source: {sorted(missing)}")
    ns = {"print": print, "csv": csv, "json": json, "math": math, "os": os, "re": re,
          "datetime": datetime, "timezone": timezone}
    exec(compile(ast.Module(body=consts + nodes, type_ignores=[]), path, "exec",
                 flags=__future__.annotations.compiler_flag), ns)
    return ns


ns = extract(SCRIPT, WANTED)
fails = []


def check(label, got, want):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"       got  {got!r}")
        print(f"       want {want!r}")
        fails.append(label)


def raises(label, fn, *args):
    try:
        fn(*args)
    except ValueError:
        print(f"ok   {label}")
        return
    print(f"FAIL {label} (no ValueError)")
    fails.append(label)


# --- the script header ------------------------------------------------------

with open(SCRIPT, encoding="utf-8") as fh:
    header = fh.read(3000)
m = re.search(r"Version:\s*(\d+\.\d+)", header)
check("the script carries a Version header", bool(m), True)
check("TOOL_VERSION matches the Version header",
      ns["TOOL_VERSION"], m.group(1) if m else None)

# --- parse_resolution -------------------------------------------------------

pr = ns["parse_resolution"]
check("parses 3840x2160", pr("3840x2160"), (3840, 2160))
check("tolerates spaces and capital X", pr(" 4096 X 2160 "), (4096, 2160))
check("None for empty", pr(""), None)
check("None for None", pr(None), None)
check("None for junk", pr("Unknown"), None)
check("None for zero", pr("0x1080"), None)

# --- compute_target ---------------------------------------------------------

ct = ns["compute_target"]
check("height 1080 on UHD", ct(3840, 2160, "height", 1080), (1920, 1080, ""))
check("height 1080 on DCI 4K", ct(4096, 2160, "height", 1080), (2048, 1080, ""))
check("height 1080 on a scope 2048x858 is native (smaller)",
      ct(2048, 858, "height", 1080), (2048, 858, "native"))
check("height 1080 on 1280x720 is native without upscale",
      ct(1280, 720, "height", 1080), (1280, 720, "native"))
check("height 1080 on 1280x720 scales up when allowed",
      ct(1280, 720, "height", 1080, True), (1920, 1080, ""))
check("width 1920 on DCI 4K: odd height rounds to even",
      ct(4096, 2160, "width", 1920), (1920, 1012, ""))
check("factor 0.5 on UHD", ct(3840, 2160, "factor", 0.5), (1920, 1080, ""))
check("factor 0.5 on 2048x858 -> 1024x430 (429 rounds to even)",
      ct(2048, 858, "factor", 0.5), (1024, 430, ""))
check("factor 1 is the same size", ct(1920, 1080, "factor", 1), (1920, 1080, "same"))
check("factor 2 without upscale is native",
      ct(1920, 1080, "factor", 2), (1920, 1080, "native"))
check("height equal to the source is 'same', not 'native'",
      ct(1920, 1080, "height", 1080), (1920, 1080, "same"))
check("every output dimension is even",
      all(v % 2 == 0 for w in (1997, 3423, 4608, 6144) for h in (857, 2161, 3888)
          for mode, val in (("height", 1001), ("width", 1001), ("factor", 0.37))
          for v in ct(w, h, mode, val)[:2] if ct(w, h, mode, val)[2] != "native"),
      True)
raises("an unknown mode is refused", ct, 1920, 1080, "diagonal", 1)
raises("a zero value is refused", ct, 1920, 1080, "factor", 0)

# --- parse_scale_value ------------------------------------------------------

psv = ns["parse_scale_value"]
check("height text to int", psv("height", "1080"), 1080)
check("factor accepts 0.5", psv("factor", "0.5"), 0.5)
check("factor accepts a comma", psv("factor", "0,25"), 0.25)
check("factor accepts 50%", psv("factor", "50%"), 0.5)
raises("height refuses a fraction", psv, "height", "1080.5")
raises("height refuses empty", psv, "height", "")
raises("factor refuses negative", psv, "factor", "-1")
raises("width refuses text", psv, "width", "big")

# --- file naming override -------------------------------------------------

cn = ns["custom_name_for"]
check("preset naming sends no CustomName", cn("preset"), None)
check("source name token", cn("source"), "%{Source Name}")
check("clip name token", cn("clip"), "%{Clip Name}")
check("an unknown choice keeps the preset's", cn("bogus"), None)
check("every choice has a label", sorted(ns["FILE_NAMING_LABELS"]), sorted(ns["FILE_NAMINGS"]))

# --- summary headline --------------------------------------------------------

sh = ns["summary_headline"]
check("create, queued, rendering", sh("create", 6, 6, 6, True, False),
      "Built or re-used 6 render timeline(s), queued 6 of 6 job(s), rendering started.")
check("a short queue is visible", sh("create", 3, 2, 3, None, False),
      "Built or re-used 3 render timeline(s), queued 2 of 3 job(s).")
check("re-submit, render refused", sh("resubmit", 2, 2, 2, False, False),
      "Queued 2 of 2 job(s), rendering did NOT start.")
check("dry run", sh("create", 3, 0, 3, None, True),
      "Dry run: nothing was changed. The plan is below.")

# --- GUI value defaults and the factor slider -------------------------------

iv = ns["initial_values"]
check("defaults: height 2160, width 4096, factor 0.5, longest 2048, fit 1920x1080", iv(None),
      {"height": "2160", "width": "4096", "factor": "0.5", "longest": "2048", "fit": "1920x1080"})
check("each rule remembers its own last value",
      iv({"height": "1080", "factor": "0.25"}),
      {"height": "1080", "width": "4096", "factor": "0.25", "longest": "2048", "fit": "1920x1080"})
check("blank or junk saved values fall back", iv({"width": "  ", "height": 5}),
      {"height": "2160", "width": "4096", "factor": "0.5", "longest": "2048", "fit": "1920x1080"})
check("every default parses", [psv(m, iv(None)[m]) for m in ns["MODES"]],
      [2160, 4096, 0.5, 2048, "1920x1080"])

f2s, s2f = ns["factor_to_slider"], ns["slider_to_factor_text"]
check("slider: 0.5 is the middle", f2s(0.5), 50)
check("slider: 1.0 is the top", f2s(1.0), 100)
check("slider: a factor above 1 pins to the top", f2s(1.5), 100)
check("slider: 0 pins to the lowest step, never 0", f2s(0), 1)
check("slider text", (s2f(50), s2f(100), s2f(1), s2f(33)), ("0.5", "1", "0.01", "0.33"))
check("slider round trip", all(f2s(float(s2f(v))) == v for v in range(1, 101)), True)

# --- merge / group / name ---------------------------------------------------


def plate(key, start, end, order, target=(1920, 1080)):
    return {"key": key, "name": key, "start": start, "end": end, "order": order,
            "target": target, "src_res": (3840, 2160), "note": "", "uses": 1}


mp = ns["merge_plate_ranges"]
merged = mp([plate("A", 100, 200, 3), plate("B", 0, 50, 1), plate("A", 150, 300, 2),
             plate("A", 301, 320, 5), plate("A", 400, 450, 4)])
check("overlapping and touching uses merge; a gap stays separate",
      [(p["key"], p["start"], p["end"], p["uses"]) for p in merged],
      [("B", 0, 50, 1), ("A", 100, 320, 3), ("A", 400, 450, 1)])
check("a merged plate takes the earliest order",
      [p["order"] for p in merged], [1, 2, 4])
src = [plate("A", 1, 2, 1)]
mp(src + [plate("A", 2, 5, 2)])
check("merging does not modify its input", src[0]["end"], 2)

groups = ns["group_by_resolution"]([plate("A", 0, 1, 2, (2048, 1080)),
                                    plate("B", 0, 1, 1, (1920, 1080)),
                                    plate("C", 0, 1, 0, (2048, 1080))])
check("groups by target resolution", sorted(groups), [(1920, 1080), (2048, 1080)])
check("a group keeps edit order", [p["key"] for p in groups[(2048, 1080)]], ["C", "A"])

check("timeline name", ns["render_timeline_name"]("Spot_plates", 1920, 1080),
      "Spot_plates_1920x1080")
check("empty base falls back", ns["render_timeline_name"]("  ", 2, 2), "Plates_2x2")
check("unique_name keeps a free name", ns["unique_name"]("A", {"B"}), "A")
check("unique_name counts up", ns["unique_name"]("A", {"A", "A_v2"}), "A_v3")

tdf = ns["target_dir_for"]
check("subfolder per resolution", tdf(os.path.join("x", "out"), 1920, 1080, True),
      os.path.join("x", "out", "1920x1080"))
check("no subfolder", tdf("out", 1920, 1080, False), "out")
check("empty dir means the preset's own", tdf("", 1920, 1080, True), "")

lines = ns["plan_lines"]({(1920, 1080): [dict(plate("A", 0, 9, 0), uses=2)],
                          (1280, 720): [dict(plate("B", 0, 9, 1, (1280, 720)),
                                             note="native", src_res=(1280, 720))]},
                         "S")
check("plan lists the biggest resolution first", lines[0], "S_1920x1080  (1 plate)")
check("plan mentions merged uses", "[2 uses merged]" in lines[1], True)
check("plan flags native plates", any("kept native" in ln for ln in lines), True)

# --- normalise_source_range -------------------------------------------------

nsr = ns["normalise_source_range"]
check("a human cut: inclusive end kept", nsr(10, 39, 30), (10, 39))
check("an appended clip echoing the exclusive end", nsr(10, 40, 30), (10, 39))
check("a reversed clip is normalised", nsr(40, 10, 31), (10, 40))
check("a 50% retime keeps its whole span", nsr(10, 40, 62), (10, 40))
check("a frame hold is left alone", nsr(10, 11, 50), (10, 11))

# --- manifest ---------------------------------------------------------------

man = ns["build_manifest"](base_name="S", width=1920, height=1080, mode="height",
                           value=1080, allow_upscale=False, source_name="Edit",
                           source_uid="u1", clip_count=4, now_iso="2026-11-19T00:00:00Z")
enc = ns["encode_manifest"](man)
check("manifest round-trips", ns["decode_manifest"](enc), man)
check("marker form (with prefix) decodes",
      ns["decode_manifest"](ns["MANIFEST_MARKER_PREFIX"] + enc), man)
check("someone else's JSON is not ours",
      ns["decode_manifest"](json.dumps({"tool": "Other", "resolution": [1, 1]})), None)
check("a manifest without a resolution is refused",
      ns["decode_manifest"](json.dumps({"tool": ns["TOOL_NAME"]})), None)
check("junk is refused", ns["decode_manifest"]("{nope"), None)

# --- stubs ------------------------------------------------------------------


class MPI:
    def __init__(self, name, res="3840x2160", end=999, par="Square",
                 fps="24", start_prop=0, file_path="", clip_type="Video", uid=None):
        self.name, self.res, self.end = name, res, end
        self.par, self.fps, self.start_prop = par, fps, start_prop
        self.file_path, self.clip_type = file_path, clip_type
        self.uid = uid or ("uid-" + name)
        self.meta = {}

    def GetName(self):
        return self.name

    def GetMediaId(self):
        return "id-" + self.name

    def GetUniqueId(self):
        return self.uid

    def GetClipProperty(self, key):
        return {
            "Resolution": self.res,
            "PAR": self.par,
            "FPS": self.fps,
            "Start": str(self.start_prop),
            "End": str(self.end),
            "File Path": self.file_path,
            "Type": self.clip_type,
        }.get(key)

    def GetThirdPartyMetadata(self, key):
        return self.meta.get(key)

    def SetThirdPartyMetadata(self, key, value):
        self.meta[key] = value
        return True


class Item:
    _n = 0

    def __init__(self, mpi, start, end, rec, enabled=True, track=("video", 1),
                 duration=None, name=None, item_type="video", clip_color="",
                 flags=None, speed_pct=100.0, linked=None):
        Item._n += 1
        self.uid = f"uid{Item._n}"
        self.mpi, self.s, self.e, self.rec = mpi, start, end, rec
        self.enabled, self.track = enabled, track
        self.duration = duration if duration is not None else abs(end - start) + 1
        self._name = name
        self.item_type = item_type
        self.clip_color = clip_color
        self.flags = list(flags or [])
        self.speed_pct = speed_pct
        self.linked = list(linked or [])
        self.copied_to = []
        self.color_group = None

    def GetUniqueId(self):
        return self.uid

    def GetName(self):
        if self._name is not None:
            return self._name
        return self.mpi.name if self.mpi else "Title"

    def SetName(self, new_name):
        self._name = new_name
        return True

    def GetType(self):
        return self.item_type

    def GetClipColor(self):
        return self.clip_color

    def GetFlagList(self):
        return list(self.flags)

    def GetSpeed(self):
        return {"Percentage": self.speed_pct}

    def GetLinkedItems(self):
        return list(self.linked)

    def CopyGrades(self, targets):
        self.copied_to.extend(targets)
        return True

    def GetColorGroup(self):
        return self.color_group

    def AssignToColorGroup(self, cg):
        self.color_group = cg
        return True

    def GetMediaPoolItem(self):
        return self.mpi

    def GetSourceStartFrame(self):
        return self.s

    def GetSourceEndFrame(self):
        return self.e

    def GetDuration(self):
        return self.duration

    def GetStart(self):
        return self.rec

    def GetEnd(self):
        return self.rec + self.duration

    def GetClipEnabled(self):
        return self.enabled

    def GetTrackTypeAndIndex(self):
        return list(self.track)


class TL:
    def __init__(self, tracks, selected=(), disabled_tracks=(), marks=None, start=0,
                 name="Edit", fps="24", df="0"):
        self.tracks, self.selected, self.disabled = tracks, list(selected), set(disabled_tracks)
        self.marks, self.start = marks or {"video": {}, "audio": {}}, start
        self.markers, self.mpi = {}, MPI(name)
        self.name = name
        self.settings = {"timelineFrameRate": fps, "timelineDropFrameTimecode": df}
        self.deleted = []

    def GetName(self):
        return self.name

    def GetUniqueId(self):
        return "tl-uid-" + self.name

    def GetSetting(self, key):
        return self.settings.get(key)

    def SetSetting(self, key, value):
        self.settings[key] = str(value)
        return True

    def GetMarkInOut(self):
        return self.marks

    def GetStartFrame(self):
        return self.start

    def GetSelectedClips(self):
        return self.selected

    def GetTrackCount(self, kind):
        return len(self.tracks) if kind == "video" else 0

    def GetIsTrackEnabled(self, kind, idx):
        return idx not in self.disabled

    def GetItemListInTrack(self, kind, idx):
        return self.tracks[idx - 1]

    def GetMediaPoolItem(self):
        return self.mpi

    def GetMarkers(self):
        return dict(self.markers)

    def AddMarker(self, frame, color, name, note, dur, custom):
        if frame in self.markers:
            return False
        self.markers[frame] = {"color": color, "name": name, "note": note,
                               "duration": dur, "customData": custom}
        return True

    def DeleteMarkerAtFrame(self, frame):
        return self.markers.pop(frame, None) is not None

    def DeleteClips(self, items, ripple):
        self.deleted.extend(items)
        return True


uhd, dci, hd = MPI("uhd"), MPI("dci", "4096x2160"), MPI("hd", "1280x720")
i1 = Item(uhd, 100, 199, 1000)
i2 = Item(dci, 0, 49, 900)
i3 = Item(hd, 10, 19, 1100, enabled=False)
i4 = Item(None, 0, 10, 1200)
i5 = Item(uhd, 300, 349, 2000)
tl = TL([[i1, i2, i3, i4], [i5]])

cp = ns["collect_plates"]
plates, scope, skipped = cp(tl, mode="height", value=1080, allow_upscale=False)
check("no selection: every enabled video clip",
      sorted(p["name"] for p in plates), ["dci", "uhd", "uhd"])
check("scope label says all", scope.startswith("all 3"), True)
check("a clip without media is reported as skipped", [s[0] for s in skipped], ["Title"])
check("targets are computed per plate",
      sorted({p["target"] for p in plates}), [(1920, 1080), (2048, 1080)])

tl.selected = [i3, i5, Item(uhd, 0, 1, 0, track=("audio", 1))]
plates, scope, _ = cp(tl, mode="height", value=1080, allow_upscale=False)
check("a selection wins, disabled or not; audio is ignored",
      sorted(p["name"] for p in plates), ["hd", "uhd"])
check("scope label says selected, and of how many",
      scope, "only the 2 SELECTED clip(s), of 3 enabled; deselect, or choose "
      "All enabled clips, to take them all")
check("the selected smaller plate stays native",
      [p["note"] for p in plates if p["name"] == "hd"], ["native"])

tl.selected = []
tl.disabled = {2}
plates, _, _ = cp(tl, mode="factor", value=0.5, allow_upscale=False)
check("a disabled track is skipped", sorted(p["name"] for p in plates), ["dci", "uhd"])

# --- In and Out ------------------------------------------------------------

mr = ns["mark_range"]
check("marks are offsets from the timeline start, out inclusive",
      mr({"video": {"in": 25, "out": 45}, "audio": {}}, 86400), (86425, 86445))
check("no marks is None", mr({"video": {}, "audio": {}}, 86400), None)
check("an In alone leaves the end open", mr({"video": {"in": 30}}, 100), (130, None))
check("an Out alone leaves the start open", mr({"video": {"out": 9}}, 100), (None, 109))
check("audio marks fill in when video has none",
      mr({"video": {}, "audio": {"in": 1, "out": 2}}, 0), (1, 2))
check("junk is None", mr(None, 0), None)

ov = ns["overlaps_range"]
check("a clip inside the range", ov(110, 120, (100, 200)), True)
check("a clip straddling In comes in", ov(90, 101, (100, 200)), True)
check("a clip ending exactly at In does not (end is exclusive)", ov(90, 100, (100, 200)), False)
check("a clip starting on Out comes in (Out is inclusive)", ov(200, 210, (100, 200)), True)
check("a clip after Out does not", ov(201, 210, (100, 200)), False)
check("open sides", (ov(0, 5, (None, 10)), ov(500, 600, (100, None))), (True, True))
check("range label", ns["range_label"]((None, 10)), "start-10")

# i1 uhd rec 1000-1099, i2 dci 900-949, i3 hd (disabled) 1100-1109, i5 uhd 2000-2049
tl.disabled = set()
tl.marks = {"video": {"in": 940, "out": 1100}}
tl.selected = [i5]
plates, scope, _ = cp(tl, mode="height", value=1080, allow_upscale=False, scope="inout")
check("In-Out: enabled clips touching the range, selection ignored, disabled left out",
      sorted(p["name"] for p in plates), ["dci", "uhd"])
check("In-Out: whole clips, not trimmed to the marks",
      sorted((p["start"], p["end"]) for p in plates), [(0, 49), (100, 199)])
check("In-Out scope label", scope, "2 enabled video clip(s) between In and Out (940-1100)")
tl.marks = {"video": {}, "audio": {}}
plates, scope, _ = cp(tl, mode="height", value=1080, allow_upscale=False, scope="inout")
check("In-Out without marks takes nothing and says why",
      (plates, scope), ([], "no In or Out mark is set on the timeline"))
plates, _, _ = cp(tl, mode="height", value=1080, allow_upscale=False, scope="all")
check("scope 'all' ignores a selection", sorted(p["name"] for p in plates),
      ["dci", "uhd", "uhd"])
tl.selected = []
raises("an unknown scope is refused", lambda: cp(tl, mode="height", value=1, allow_upscale=False,
                                                  scope="bogus"))

# --- manifest stores --------------------------------------------------------

store_tl = TL([[]])
ns["write_manifest"](store_tl, man)
check("written to third-party metadata",
      ns["decode_manifest"](store_tl.mpi.meta.get(ns["MANIFEST_KEY"])), man)
check("and to one marker at frame 0", list(store_tl.markers), [0])
check("read back from metadata", ns["read_manifest"](store_tl), man)
store_tl.mpi.meta.clear()
check("read back from the marker when metadata is gone",
      ns["read_manifest"](store_tl), man)
man2 = dict(man, last_preset="ProRes 422 HQ")
ns["write_manifest"](store_tl, man2)
check("a rewrite replaces the marker rather than adding one",
      (list(store_tl.markers), ns["read_manifest"](store_tl)["last_preset"]),
      ([0], "ProRes 422 HQ"))
check("an unmanaged timeline reads None", ns["read_manifest"](TL([[]])), None)

# --- append with slip correction --------------------------------------------


class Placed:
    def __init__(self, start, duration, track=("video", 1), mpi=None, name="placed"):
        self.start, self.duration = start, duration
        self.track = track
        self.mpi = mpi
        self._name = name
        self.color_group = None

    def GetSourceStartFrame(self):
        return self.start

    def GetDuration(self):
        return self.duration

    def GetTrackTypeAndIndex(self):
        return list(self.track)

    def GetName(self):
        return self._name

    def SetName(self, name):
        self._name = name
        return True

    def GetMediaPoolItem(self):
        return self.mpi

    def AssignToColorGroup(self, cg):
        self.color_group = cg
        return True

    def GetLinkedItems(self):
        return []


class Pool:
    """Places each request shifted by a programmable slip."""

    def __init__(self, slips, folder=None):
        self.slips, self.requests = list(slips), []
        self.folder = folder or {"name": "Master"}
        self.root = {"name": "Master", "subs": []}
        self.created_timelines = []
        self.deleted_timelines = []

    def GetCurrentFolder(self):
        return self.folder

    def GetRootFolder(self):
        return self.root

    def GetFolderList(self):
        return list(self.root["subs"])

    def AddSubFolder(self, parent, name):
        sub = {"name": name, "subs": []}
        parent["subs"].append(sub)
        return sub

    def SetCurrentFolder(self, folder):
        self.folder = folder
        return True

    def CreateEmptyTimeline(self, name):
        t = TL([[]], name=name)
        self.created_timelines.append(t)
        return t

    def DeleteTimelines(self, tls):
        self.deleted_timelines.extend(tls)
        return True

    def AppendToTimeline(self, reqs):
        req = dict(reqs[0])
        self.requests.append(req)
        ds, de = self.slips.pop(0) if self.slips else (0, 0)
        start = req["startFrame"] + ds
        return [Placed(start, req["endFrame"] + de - start, mpi=req.get("mediaPoolItem"),
                       name=getattr(req.get("mediaPoolItem"), "name", "placed"))]


ap = ns["append_plate"]
p = {"name": "uhd", "mpi": uhd, "start": 100, "end": 199}
pool = Pool([(0, 0)])
item, status = ap(pool, TL([[]]), p)
check("exact append: endFrame is exclusive and video only",
      (status, pool.requests[0]["endFrame"], pool.requests[0]["mediaType"]),
      ("exact", 200, 1))
pool = Pool([(-1, 0), (0, 0)])
item, status = ap(pool, TL([[]]), p)
check("a one-frame slip is corrected by re-requesting",
      (status, pool.requests[1]["startFrame"]), ("corrected", 101))
class StuckPool(Pool):
    """Always places the same wrong range, whatever is asked for."""

    def AppendToTimeline(self, reqs):
        self.requests.append(dict(reqs[0]))
        return [Placed(101, 100)]


pool = StuckPool([])
work_tl = TL([[]])
item, status = ap(pool, work_tl, p)
check("a slip that will not go away is reported, not looped on",
      (status, len(pool.requests), len(work_tl.deleted)), ("unfixed", 3, 2))

# --- v1.1 regression & Phase 2 tests ---------------------------------------

raises("parse_scale_value rejects nan", psv, "factor", "nan")
raises("parse_scale_value rejects inf", psv, "factor", "inf")
raises("parse_scale_value rejects double %%", psv, "factor", "50%%")
check("parse_scale_value parses fit WxH", psv("fit", "1920 x 1080"), "1920x1080")
raises("parse_scale_value refuses malformed fit", psv, "fit", "1080p")
check("parse_scale_value parses longest edge", psv("longest", "2048"), 2048)

check("compute_target factor=1 preserves odd native dims",
      ct(1999, 1081, "factor", 1.0, False), (1999, 1081, "same"))
check("compute_target odd height rounds target FIRST before aspect width",
      ct(3840, 2160, "height", 1001, False), (1782, 1002, ""))
check("compute_target anamorphic PAR 2.0 desqueezed to square",
      ct(2048, 1080, "height", 1080, False, par=2.0, par_mode="square"),
      (4096, 1080, ""))
check("compute_target anamorphic PAR 2.0 preserved",
      ct(2048, 1080, "height", 1080, False, par=2.0, par_mode="preserve"),
      (2048, 1080, "same"))
check("compute_target longest edge (landscape)",
      ct(3840, 2160, "longest", 2048, False), (2048, 1152, ""))
check("compute_target longest edge (portrait)",
      ct(1080, 1920, "longest", 960, False), (540, 960, ""))
check("compute_target fit within box",
      ct(3840, 2160, "fit", "2048x858", False), (1526, 858, ""))
check("compute_target fit without upscale stays native",
      ct(1280, 720, "fit", "3840x2160", False), (1280, 720, "native"))

check("normalise_source_range preserves reversed clip inclusive end",
      nsr(50, 20, 31, speed_pct=-100.0), (20, 50))
check("normalise_source_range preserves retimed 101% span",
      nsr(10, 41, 31, speed_pct=101.0), (10, 41))

check("decode_manifest rejects wrong schema",
      ns["decode_manifest"](json.dumps({"tool": ns["TOOL_NAME"], "schema": 2, "resolution": [1920, 1080]})),
      None)
check("decode_manifest rejects bool schema",
      ns["decode_manifest"](json.dumps({"tool": ns["TOOL_NAME"], "schema": True, "resolution": [1920, 1080]})),
      None)
check("decode_manifest rejects bool inside resolution",
      ns["decode_manifest"](json.dumps({"tool": ns["TOOL_NAME"], "schema": 1, "resolution": [1920, True]})),
      None)
check("summary_headline counts failed builds",
      sh("create", 2, 1, 2, True, False, failed_builds=1),
      "Built or re-used 2 render timeline(s) (1 failed), queued 1 of 2 job(s), rendering started.")

# Phase 2 filters & transition / frame handles
mpi_a = MPI("A_001", res="3840x2160", end=150, start_prop=10)
it_a = Item(mpi_a, 20, 40, 100, track=("video", 1), name="SH010", clip_color="Orange", flags=["Blue"])
tr_a = Item(None, 0, 11, 94, track=("video", 1), item_type="transition", duration=12)
it_b = Item(mpi_a, 60, 80, 200, track=("video", 2), name="SH020", clip_color="Green", flags=["Red"])
tl_f = TL([[tr_a, it_a], [it_b]])
plates_tr, _, skipped_tr = cp(tl_f, mode="height", value=1080, allow_upscale=False,
                              scope="all", handles=5, include_transitions=True,
                              track_filter={1}, clip_color="Orange", flag_color="Blue")
check("transition item is ignored (not in skipped) and filters select SH010",
      (len(plates_tr), len(skipped_tr), plates_tr[0]["timeline_name"]), (1, 0, "SH010"))
check("transition head overlap + handles expand start/end and clamp to media_start",
      (plates_tr[0]["start"], plates_tr[0]["end"]), (10, 45))

# Manifest frame collision & dict third-party metadata & timestamp ordering
col_tl = TL([[]], name="Occupied")
col_tl.markers[0] = {"color": "Blue", "name": "Ed", "note": "", "duration": 1, "customData": "user"}
check("first_free_frame skips occupied frame 0", ns["first_free_frame"](col_tl.markers, 0), 1)
ns["write_manifest"](col_tl, man)
check("manifest marker moved to frame 1 when frame 0 occupied", sorted(col_tl.markers), [0, 1])
dict_man = dict(man, last_queued_utc="2026-12-01T10:00:00Z")
col_tl.mpi.meta[ns["MANIFEST_KEY"]] = {ns["MANIFEST_KEY"]: ns["encode_manifest"](dict_man)}
check("read_manifest unwraps dict metadata and prefers newer last_queued_utc",
      ns["read_manifest"](col_tl)["last_queued_utc"], "2026-12-01T10:00:00Z")

# append_plate with export_audio=True, multi-item slip retry, media_start clamp, restore on retry failure
class AudioAndSlipPool(Pool):
    def AppendToTimeline(self, reqs):
        req = dict(reqs[0])
        self.requests.append(req)
        ds, de = self.slips.pop(0) if self.slips else (0, 0)
        start = req["startFrame"] + ds
        vid = Placed(start, req["endFrame"] + de - start, track=("video", 1))
        aud = Placed(start, req["endFrame"] + de - start, track=("audio", 1))
        vid.GetLinkedItems = lambda: [aud]
        return [vid, aud]


audio_pool = AudioAndSlipPool([(-1, 0), (-1, 0)])
audio_tl = TL([[]])
p_aud = {"name": "audclip", "mpi": uhd, "start": 100, "end": 199, "media_start": 95}
it_aud, st_aud = ap(audio_pool, audio_tl, p_aud, export_audio=True)
check("export_audio omits mediaType=1 and corrects slip on multi-item return",
      ("mediaType" not in audio_pool.requests[0], st_aud, len(audio_tl.deleted),
       audio_pool.requests[1]["startFrame"]),
      (True, "corrected", 2, 101))

clamp_pool = Pool([(-5, 0), (0, 0)])
p_clamp = {"name": "clamp", "mpi": uhd, "start": 2, "end": 20, "media_start": 0}
_, st_clamp = ap(clamp_pool, TL([[]]), p_clamp)
check("append_plate slip delta cannot yield negative startFrame below media_start",
      clamp_pool.requests[1]["startFrame"] >= 0, True)

class RetryFailPool(Pool):
    def AppendToTimeline(self, reqs):
        req = dict(reqs[0])
        self.requests.append(req)
        if len(self.requests) == 1:
            return [Placed(req["startFrame"] - 1, req["endFrame"] - req["startFrame"])]
        if len(self.requests) == 2:
            return None
        return [Placed(req["startFrame"], req["endFrame"] - req["startFrame"])]


rf_pool = RetryFailPool([])
res_rf = ap(rf_pool, TL([[]]), p)
check("retry empty result restores prev_request and returns error",
      (res_rf, len(rf_pool.requests), rf_pool.requests[-1]["startFrame"]),
      ((None, "error"), 3, 100))

fps_pool = Pool([(-2, 0)])
_, st_fps = ap(fps_pool, TL([[]]), {"name": "50fps", "mpi": uhd, "start": 10, "end": 30, "fps": 50.0, "tl_fps": 25.0})
check("mismatched FPS skips slip check", (st_fps, len(fps_pool.requests)), ("exact", 1))

# build_render_timeline failure guard & queue_timeline flags & unique filenames
class StubProject:
    def __init__(self, pool, allow_set_tl=True):
        self.pool = pool
        self.allow_set_tl = allow_set_tl
        self.current_tl = None
        self.timelines = []
        self.render_mode = None
        self.render_settings = None
        self.jobs = []

    def GetMediaPool(self):
        return self.pool

    def GetCurrentTimeline(self):
        return self.current_tl

    def SetCurrentTimeline(self, tl):
        if not self.allow_set_tl:
            return False
        self.current_tl = tl
        return True

    def GetTimelineCount(self):
        return len(self.timelines)

    def GetTimelineByIndex(self, idx):
        return self.timelines[idx - 1]

    def LoadRenderPreset(self, name):
        return True

    def SetCurrentRenderMode(self, mode):
        self.render_mode = mode
        return True

    def SetRenderSettings(self, settings):
        self.render_settings = dict(settings)
        return True

    def AddRenderJob(self):
        jid = f"job-{len(self.jobs) + 1}"
        s = dict(self.render_settings)
        s["JobId"] = jid
        self.jobs.append(s)
        return jid

    def GetRenderJobList(self):
        return list(self.jobs)


fail_pool = Pool([(0, 0)])
fail_proj = StubProject(fail_pool, allow_set_tl=False)
check("build_render_timeline aborts & deletes timeline if SetCurrentTimeline fails",
      (ns["build_render_timeline"](fail_proj, fail_pool, "BadTL", 1920, 1080,
                                   [{"name": "uhd", "mpi": uhd, "start": 0, "end": 10}],
                                   fps="24", copy_grades=False) is None,
       len(fail_pool.deleted_timelines), len(fail_pool.requests)),
      (True, 1, 0))

dup_mpi = MPI("SameSource", file_path="/media/same.mov")
p_dup1 = Placed(0, 10, mpi=dup_mpi, name="SH010")
p_dup2 = Placed(20, 10, mpi=dup_mpi, name="SH020")
dup_tl = TL([[p_dup1, p_dup2]], name="RenderDup")
check("duplicate source paths detected when naming=='source'",
      ns["_timeline_has_duplicate_names"](dup_tl, "source"), True)
check("distinct clip names not flagged as duplicate when naming=='clip'",
      ns["_timeline_has_duplicate_names"](dup_tl, "clip"), False)

ok_pool = Pool([(0, 0)])
ok_proj = StubProject(ok_pool, allow_set_tl=True)
ok_tl = TL([[p_dup1, p_dup2]], name="QTL")
with tempfile.TemporaryDirectory() as tmp_dir:
    jid = ns["queue_timeline"](ok_proj, ok_tl, dict(man), preset="Custom",
                               base_dir=tmp_dir, subfolders=False,
                               export_audio=True, naming="source", disable_burnin=True)
    check("queue_timeline forwards ExportAudio, UseUniqueFilenames, DataBurnIn",
          (bool(jid), ok_proj.render_settings.get("ExportAudio"),
           ok_proj.render_settings.get("UseUniqueFilenames"),
           ok_proj.render_settings.get("DataBurnIn")),
          (True, True, True, "None"))

    ns["_export_pull_sheet"](tmp_dir, "Spot", [{
        "name": "A", "timeline_name": "SH010", "file_path": "/a.mov",
        "start": 10, "end": 20, "src_res": (3840, 2160), "target": (1920, 1080),
        "par": "Square", "fps": 24, "uses": 2, "is_retimed": False, "note": "",
    }], {(1920, 1080): [{}]})
    check("pull sheet creates CSV & JSON",
          (os.path.isfile(os.path.join(tmp_dir, "Spot_pull_sheet.csv")),
           os.path.isfile(os.path.join(tmp_dir, "Spot_pull_sheet.json"))),
          (True, True))

base_opts = {"mode": "height", "value": 1080, "allow_upscale": False,
             "copy_grades": False, "merge": True, "export_audio": False,
             "handles": 0, "par_mode": "square"}
check("_manifest_matches_run true for matching manifest",
      ns["_manifest_matches_run"](man, "u1", [1, 2, 3, 4], base_opts), True)
check("_manifest_matches_run false when value changes",
      ns["_manifest_matches_run"](man, "u1", [1, 2, 3, 4], dict(base_opts, value=2160)), False)
check("_manifest_matches_run false when export_audio changes",
      ns["_manifest_matches_run"](man, "u1", [1, 2, 3, 4], dict(base_opts, export_audio=True)), False)

# Phase 1: tail handle clamping via Start+Frames, RenderAtSourceResolution=False, PixelAspectRatio
print("\nPhase 1: Frames tail clamping & RenderSettings safety")
class _FramesMPI(MPI):
    def __init__(self, name, start, frames, res="3840x2160", par="Cinemascope"):
        super().__init__(name, res)
        self._start = start
        self._frames = frames
        self._par = par
    def GetClipProperty(self, key):
        if key == "Start":
            return str(self._start)
        if key == "Frames":
            return str(self._frames)
        if key == "End":
            raise AssertionError("should not query nonexistent End property")
        if key == "PAR":
            return self._par
        return super().GetClipProperty(key)

_fmpi = _FramesMPI("tail", 100, 50)  # valid range 100..149
_fit = Item(_fmpi, 100, 145, 1000)
_ftl = TL([[_fit]])
_fplates, _, _ = cp(_ftl, mode="height", value=1080, allow_upscale=False, handles=12)
check("tail handle clamped using Start+Frames (100+50-1=149)",
      (_fplates[0]["start"], _fplates[0]["end"]), (100, 149))

_captured_rs = {}
class _QProj:
    def SetCurrentTimeline(self, _tl): return True
    def LoadRenderPreset(self, _p): return True
    def SetCurrentRenderMode(self, _m): return True
    def SetRenderSettings(self, s):
        _captured_rs.clear()
        _captured_rs.update(s)
        return True
    def AddRenderJob(self): return "job-1"
    def GetRenderJobList(self): return [{"JobId": "job-1", "FormatWidth": 1920, "FormatHeight": 804}]

with tempfile.TemporaryDirectory() as _td:
    _qman = ns["build_manifest"](
        base_name="P", width=1920, height=804, mode="height", value=804,
        allow_upscale=False, source_name="S", source_uid="u", clip_count=1,
        now_iso="2026-01-01T00:00:00Z", par_mode="preserve", par_value="cinemascope")
    ns["queue_timeline"](_QProj(), TL([]), _qman, preset="P", base_dir=_td,
                         subfolders=False, export_audio=False)
check("queue_timeline omits RenderAtSourceResolution (21.2.2.9 scaling regression guard)",
      "RenderAtSourceResolution" not in _captured_rs, True)
check("queue_timeline forwards PixelAspectRatio when par_mode=='preserve'",
      _captured_rs.get("PixelAspectRatio"), "cinemascope")

# Phase 2 & 3: generator skip, Expand Compound Clips, batch SetSettings
print("\nPhase 2 & 3: generator skip, compound expansion, batch SetSettings")
_gen_it = Item(uhd, 0, 10, 500)
_gen_it.GetType = lambda: "generator"
_inner_clip = Item(dci, 0, 19, 100)
class _RSPCC:
    def GetUniqueId(self): return "cc-rsp"
    def GetStartFrame(self): return 100
    def GetTrackCount(self, tt): return 1 if tt == "video" else 0
    def GetIsTrackEnabled(self, tt, idx): return True
    def GetItemListInTrack(self, tt, idx): return [_inner_clip]
_cc_it = Item(None, 0, 15, 1000)
_cc_it.GetCompoundClip = lambda: _RSPCC()
_cc_tl = TL([[_gen_it, _cc_it]])
_cc_plates, _, _ = cp(_cc_tl, mode="height", value=1080, allow_upscale=False, expand_compounds=True)
check("generator skipped and CompoundClip expanded to inner clip clipped to outer range",
      (len(_cc_plates), _cc_plates[0]["name"], _cc_plates[0]["start"], _cc_plates[0]["end"]),
      (1, "dci", 0, 14))

_batch_sets = []
class _BatchSetTL(TL):
    def GetSettings(self): return dict(self.settings)
    def SetSettings(self, d): _batch_sets.append(dict(d)); self.settings.update(d); return True
_btl = _BatchSetTL([])
ns["configure_timeline"](_btl, 1920, 1080, "25")
check("configure_timeline applies settings in one SetSettings batch",
      (len(_batch_sets), _batch_sets[0].get("timelineResolutionWidth"), _batch_sets[0].get("useCustomSettings")),
      (1, "1920", "1"))

# ---------------------------------------------------------------------------

print("")
if fails:
    print(f"RESULT: FAIL ({len(fails)} failed)")
    for f in fails:
        print(f"  - {f}")
    sys.exit(1)
print("RESULT: PASS")
sys.exit(0)
