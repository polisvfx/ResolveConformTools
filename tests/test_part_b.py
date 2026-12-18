"""
Part B test: Find Clip in Timelines get_target_clip() tier logic.

The script calls main() at import (and would open a tkinter popup), so the real
functions are extracted from source via ast and exec'd into one namespace.

Two halves:
  1. Stub tests proving tier precedence and every degradation path, with no
     dependence on what happens to be selected in Resolve.
  2. A live smoke test of the helpers against the open project.
"""

import ast
import os
import re
import sys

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
SCRIPT = os.path.join(REPO, "Find Clip in Timelines.py")
WANTED = ["_as_list", "get_media_pool_selection", "get_timeline_selection",
          "_earliest_media_pool_item", "get_target_clip",
          "_scan_container_for_clip", "_read_timeline_fps_and_df", "_hit_label",
          "find_timelines_for_clip", "parse_fps_and_df", "frames_to_timecode"]


def extract(path, names):
    with open(path, "r", encoding="utf-8") as fh:
        src = fh.read()
    tree = ast.parse(src)
    nodes = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name in names]
    found = {n.name for n in nodes}
    missing = set(names) - found
    if missing:
        raise SystemExit(f"not found in source: {sorted(missing)}")
    ns = {"print": print, "re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), path, "exec"), ns)
    for n in nodes:
        print(f"  extracted {n.name}()  lines {n.lineno}-{n.end_lineno}")
    return ns


ns = extract(SCRIPT, WANTED)
get_target_clip = ns["get_target_clip"]
find_timelines_for_clip = ns["find_timelines_for_clip"]
frames_to_timecode = ns["frames_to_timecode"]

# ---------------------------------------------------------------------------
# Part 1 - stubs
# ---------------------------------------------------------------------------


class MPI:
    def __init__(self, name):
        self._n = name

    def GetName(self):
        return self._n

    def __repr__(self):
        return f"MPI({self._n!r})"


class Item:
    """Stub TimelineItem."""

    def __init__(self, start, mpi):
        self._s, self._m = start, mpi

    def GetStart(self):
        return self._s

    def GetMediaPoolItem(self):
        return self._m


class MediaPool:
    def __init__(self, sel=None, absent=False):
        self._sel = sel or []
        if absent:
            # Mimic the bridge: unknown attribute resolves to None, not a raise.
            self.GetSelectedClips = None

    def GetSelectedClips(self):  # noqa: F811 - overwritten above when absent
        return self._sel


class Timeline:
    def __init__(self, name, sel=None, playhead=None, absent=False,
                 raises=False):
        self._name, self._sel, self._ph = name, sel, playhead
        self._raises = raises
        if absent:
            self.GetSelectedClips = None

    def GetName(self):
        return self._name

    def GetSelectedClips(self):  # noqa: F811
        if self._raises:
            raise RuntimeError("boom")
        return self._sel

    def GetCurrentVideoItem(self):
        return self._ph


class Project:
    def __init__(self, mp, tl):
        self._mp, self._tl = mp, tl

    def GetMediaPool(self):
        return self._mp

    def GetCurrentTimeline(self):
        return self._tl


a, b, c = MPI("bin_clip"), MPI("tl_clip"), MPI("playhead_clip")
fails = []


def case(label, project, want_mpi, want_label_contains):
    got, lbl = get_target_clip(project)
    ok_mpi = (got is want_mpi)
    ok_lbl = want_label_contains.lower() in (lbl or "").lower()
    status = "ok  " if (ok_mpi and ok_lbl) else "FAIL"
    if not (ok_mpi and ok_lbl):
        fails.append(label)
    print(f"  [{status}] {label}")
    print(f"           -> {got!r}  label={lbl!r}")
    if not ok_mpi:
        print(f"           expected mpi {want_mpi!r}")
    if not ok_lbl:
        print(f"           expected label to contain {want_label_contains!r}")


print("\n--- tier precedence ---")
case("bin selection beats timeline selection and playhead",
     Project(MediaPool([a]), Timeline("T", [Item(5, b)], Item(9, c))),
     a, "Media Pool selection")

case("timeline selection beats playhead when bin is empty",
     Project(MediaPool([]), Timeline("T", [Item(5, b)], Item(9, c))),
     b, "Timeline selection")

case("playhead used when nothing is selected",
     Project(MediaPool([]), Timeline("T", [], Item(9, c))),
     c, "under playhead")

print("\n--- multi-select labelling ---")
case("multi bin selection notes the count",
     Project(MediaPool([a, b]), Timeline("T", [], None)),
     a, "2 clips selected, using the first")

print("\n--- ordering: arbitrary API order must be sorted ---")
later, earlier = MPI("later"), MPI("earlier")
case("earliest GetStart wins regardless of list order",
     Project(MediaPool([]),
             Timeline("T", [Item(900, later), Item(100, earlier)], None)),
     earlier, "using the earliest")

print("\n--- degradation paths ---")
case("timeline API absent (pre-21.0.4) falls through to playhead",
     Project(MediaPool([]), Timeline("T", None, Item(9, c), absent=True)),
     c, "under playhead")

case("timeline API raising falls through to playhead",
     Project(MediaPool([]), Timeline("T", None, Item(9, c), raises=True)),
     c, "under playhead")

case("bin API absent falls through to timeline selection",
     Project(MediaPool(absent=True), Timeline("T", [Item(5, b)], Item(9, c))),
     b, "Timeline selection")

case("selection of generators (no MPI) falls through to playhead",
     Project(MediaPool([]), Timeline("T", [Item(5, None)], Item(9, c))),
     c, "under playhead")

got, lbl = get_target_clip(Project(MediaPool([]), Timeline("T", [], None)))
ok = got is None and "nothing selected" in lbl.lower()
print(f"  [{'ok  ' if ok else 'FAIL'}] nothing anywhere -> (None, reason)")
print(f"           -> {got!r}  label={lbl!r}")
if not ok:
    fails.append("nothing anywhere")

got, lbl = get_target_clip(Project(MediaPool([]), None))
ok = got is None and "nothing selected" in lbl.lower()
print(f"  [{'ok  ' if ok else 'FAIL'}] no timeline at all -> (None, reason)")
if not ok:
    fails.append("no timeline")

print("\n--- find_timelines_for_clip hit sorting & frames_to_timecode ---")


class SearchMPI:
    def __init__(self, uid):
        self._uid = uid

    def GetUniqueId(self):
        return self._uid


class SearchItem:
    def __init__(self, mpi, start):
        self._mpi, self._start = mpi, start

    def GetMediaPoolItem(self):
        return self._mpi

    def GetStart(self):
        return self._start


class SearchTL:
    def __init__(self, name, video_tracks, audio_tracks=None):
        self._name = name
        self._v = video_tracks
        self._a = audio_tracks or []

    def GetName(self):
        return self._name

    def GetTrackCount(self, tt):
        return len(self._v) if tt == "video" else len(self._a)

    def GetItemListInTrack(self, tt, idx):
        tracks = self._v if tt == "video" else self._a
        return tracks[idx - 1]


class SearchProj:
    def __init__(self, tls):
        self._tls = tls

    def GetTimelineCount(self):
        return len(self._tls)

    def GetTimelineByIndex(self, idx):
        return self._tls[idx - 1]


target_mpi = SearchMPI("target-uid-1")
other_mpi = SearchMPI("other-uid-2")
# V2 has earlier hit (500) than V1 (900); audio has hit at 500 too (video wins tie)
tl_multi = SearchTL(
    "Edit_V2",
    video_tracks=[
        [SearchItem(other_mpi, 100), SearchItem(target_mpi, 900)],
        [SearchItem(target_mpi, 500)],
    ],
    audio_tracks=[[SearchItem(target_mpi, 500)]],
)
search_res = find_timelines_for_clip(SearchProj([tl_multi]), "target-uid-1")
ok_sort = (
    len(search_res) == 1
    and [h["start_frame"] for h in search_res[0]["hits"]] == [500, 500, 900]
    and search_res[0]["hits"][0]["track_type"] == "video"
    and search_res[0]["hits"][0]["track"] == 2
)
print(f"  [{'ok  ' if ok_sort else 'FAIL'}] hits sorted chronologically with video before audio")
if not ok_sort:
    fails.append("hits sort order")

ok_empty_id = (find_timelines_for_clip(SearchProj([tl_multi]), "") == [])
print(f"  [{'ok  ' if ok_empty_id else 'FAIL'}] empty target_id returns [] safely")
if not ok_empty_id:
    fails.append("empty target_id")

tc_checks = [
    ("25fps NDF 90000 -> 01:00:00:00", frames_to_timecode(90000, 25, False), "01:00:00:00"),
    ("29.97 DF string frame 1800 -> 00:01:00;02", frames_to_timecode(1800, "29.97 DF", False), "00:01:00;02"),
    ("negative frame -> None", frames_to_timecode(-5, 25, False), None),
]
for label, got_tc, want_tc in tc_checks:
    ok_tc = (got_tc == want_tc)
    print(f"  [{'ok  ' if ok_tc else 'FAIL'}] {label} -> {got_tc!r}")
    if not ok_tc:
        fails.append(label)

print("\n--- Phase 2 & 3: CompoundClip recursion + cycle guard + GetSettings ---")
class _CCObj:
    def __init__(self, name, uid, tracks):
        self._name, self._uid, self._tracks = name, uid, tracks
    def GetName(self): return self._name
    def GetUniqueId(self): return self._uid
    def GetTrackCount(self, tt): return len(self._tracks) if tt == "video" else 0
    def GetItemListInTrack(self, tt, idx): return self._tracks[idx - 1] if tt == "video" else []

class _CCItemStub:
    def __init__(self, start, cc):
        self._start, self._cc = start, cc
    def GetStart(self): return self._start
    def GetName(self): return self._cc.GetName()
    def GetType(self): return "video"
    def GetMediaPoolItem(self): return None
    def GetCompoundClip(self): return self._cc

_inner_hit = SearchItem(target_mpi, 10)
_cc_cycle = _CCObj("CompCycle", "cc-1", [[_inner_hit]])
# Add self-cycle
_cc_cycle._tracks[0].append(_CCItemStub(20, _cc_cycle))
_tl_cc = SearchTL("NestedTL", video_tracks=[[_CCItemStub(90250, _cc_cycle)]])
_cc_res = find_timelines_for_clip(SearchProj([_tl_cc]), "target-uid-1")
_ok_cc = (
    len(_cc_res) == 1
    and len(_cc_res[0]["hits"]) == 1
    and _cc_res[0]["hits"][0]["start_frame"] == 90250
    and _cc_res[0]["hits"][0].get("compound_path") == ["CompCycle"]
)
print(f"  [{'ok  ' if _ok_cc else 'FAIL'}] CompoundClip recursion finds nested hit and stops on cycle")
if not _ok_cc:
    fails.append("compound clip recursion")
_lbl = ns["_hit_label"](_cc_res[0]["hits"][0], 25.0, False)
_ok_lbl = "in Compound: CompCycle" in _lbl
print(f"  [{'ok  ' if _ok_lbl else 'FAIL'}] _hit_label shows compound breadcrumb -> {_lbl!r}")
if not _ok_lbl:
    fails.append("hit label compound path")

class _SettingsTL:
    def GetSettings(self):
        return {"timelineFrameRate": "29.97 DF", "timelineDropFrameTimecode": "1"}
_ok_gs = (ns["_read_timeline_fps_and_df"](_SettingsTL()) == (29.97, True))
print(f"  [{'ok  ' if _ok_gs else 'FAIL'}] _read_timeline_fps_and_df reads GetSettings()")
if not _ok_gs:
    fails.append("GetSettings fps read")

# ---------------------------------------------------------------------------
# Part 2 - live smoke test
# ---------------------------------------------------------------------------
print("\n--- live API smoke test ---")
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
except Exception as exc:
    print(f"  (skipped: {exc})")
    project = None

if project:
    tl = project.GetCurrentTimeline()
    mp_sel = ns["get_media_pool_selection"](project)
    tl_sel = ns["get_timeline_selection"](tl)
    print(f"  media pool selection: {len(mp_sel)} item(s)")
    print(f"  timeline selection:   {len(tl_sel)} item(s)")
    target, label = get_target_clip(project)
    print(f"  get_target_clip -> {target.GetName() if target else None!r}")
    print(f"  source label    -> {label!r}")
    if target is not None and not label:
        fails.append("live: empty label")
    # a real MediaPoolItem must expose GetUniqueId, which main() relies on
    if target is not None:
        try:
            print(f"  target GetUniqueId() -> {target.GetUniqueId()!r}")
        except Exception as exc:
            fails.append(f"live: GetUniqueId failed: {exc}")

print("\n" + ("RESULT: PASS" if not fails
              else f"RESULT: FAIL ({len(fails)}): {fails}"))
sys.exit(0 if not fails else 1)
