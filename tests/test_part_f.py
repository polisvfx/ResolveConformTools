"""
Part F test: Generate All Clips Timeline PRO update mode, end to end.

Part E covers the pure decision functions. This drives run_update_workflow()
itself against a stubbed Resolve, which is where the wiring lives: reading the
manifest, resolving sources, deleting and re-appending, restoring item state,
writing markers, creating the run's track and recording the run.

The script calls main() at import, so the trailing call is stripped and the rest
is exec'd into a module registered in sys.modules (@dataclass needs that) with
`resolve` injected as a global — the same shape Resolve's own environment has.

The AppendToTimeline stub refuses to place a clip over an existing one rather
than silently overwriting, which is the conservative reading of undocumented
behaviour. If a real Resolve turns out to overwrite instead, this suite still
holds: the code never plans an overlapping placement.

No Resolve needed.
"""

import io
import os
import sys
import types
import contextlib
import xml.etree.ElementTree as ET


def _repo_root():
    try:
        here = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        cwd = os.path.abspath(os.getcwd())
        here = cwd if os.path.basename(cwd) == "tests" else os.path.join(cwd, "tests")
    return os.path.dirname(here)


REPO = _repo_root()
SCRIPT = os.path.join(REPO, "Generate All Clips Timeline PRO.py")

fails = []


def check(label, got, want):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        print(f"       got  {got!r}")
        print(f"       want {want!r}")
        fails.append(label)


def check_true(label, got):
    check(label, bool(got), True)


# ---------------------------------------------------------------------------
# Stubbed Resolve
# ---------------------------------------------------------------------------


class MPI:
    """Stub MediaPoolItem. Media runs 0..end inclusive."""

    def __init__(self, name, media_id, path, end=5000, clip_type="Video"):
        self._name, self._id, self._path = name, media_id, path
        self._end, self._type = end, clip_type
        self.timeline = None
        self.third_party = {}

    def GetName(self):
        return self._name

    def GetMediaId(self):
        return self._id

    def GetClipProperty(self, key):
        return {
            "File Path": self._path, "Type": self._type,
            "Frames": str(self._end + 1), "End": str(self._end),
            "FPS": "25.0", "Reel Name": "",
        }.get(key)

    def GetTimeline(self):
        return self.timeline

    def GetThirdPartyMetadata(self, key=None):
        if key is None:
            return dict(self.third_party)
        return self.third_party.get(key)

    def SetThirdPartyMetadata(self, key, value):
        self.third_party[key] = value
        return True


class Item:
    """Stub TimelineItem."""

    _seq = 0

    def __init__(self, mpi, source_start, source_end, record_start, track=1,
                 name=None, fusion_comps=0, versions=None, linked=0,
                 color=None, flags=None, enabled=True, reported_end=None,
                 current_version=None, remote_versions=None,
                 node_graph=None, cdl=None):
        Item._seq += 1
        self.uid = f"item{Item._seq}"
        self.mpi = mpi
        # source_start/source_end are the frames the clip actually covers,
        # inclusive. reported_end is what GetSourceEndFrame() answers, which is
        # NOT the same thing for a clip AppendToTimeline placed from an explicit
        # range: Resolve mirrors back the exclusive endFrame that was requested.
        # Verified on 21.0.4.5. Clips a human cut report the inclusive end.
        self.source_start, self.source_end = source_start, source_end
        self.reported_end = source_end if reported_end is None else reported_end
        self.record_start = record_start
        self.track = track
        self.name = name or mpi.GetName()
        self.markers = {}
        self.fusion_comps = fusion_comps
        self.versions = list(versions or [])
        self.remote_versions = list(remote_versions or [])
        self.current_version = current_version
        self.linked = linked
        self.color = color
        self.flags = list(flags or [])
        self.enabled = enabled
        self._node_graph = node_graph
        self._cdl = cdl
        self.copied_to = []

    # --- geometry ---
    def GetSourceStartFrame(self):
        return self.source_start

    def GetSourceEndFrame(self):
        return self.reported_end

    def GetStart(self):
        return self.record_start

    def GetDuration(self):
        return self.source_end - self.source_start + 1

    def GetEnd(self):
        return self.record_start + self.GetDuration()

    # --- identity / state ---
    def GetMediaPoolItem(self):
        return self.mpi

    def GetName(self):
        return self.name

    def SetName(self, value):
        self.name = value
        return True

    def GetClipColor(self):
        return self.color

    def SetClipColor(self, value):
        self.color = value
        return True

    def GetFlagList(self):
        return list(self.flags)

    def AddFlag(self, color):
        self.flags.append(color)
        return True

    def GetClipEnabled(self):
        return self.enabled

    def SetClipEnabled(self, value):
        self.enabled = value
        return True

    def GetFusionCompCount(self):
        return self.fusion_comps

    def GetVersionNameList(self, version_type):
        if version_type == 0:
            return list(self.versions)
        return list(self.remote_versions)

    def GetCurrentVersion(self):
        name = self.current_version or (self.versions[0] if self.versions else "Version 1")
        return {"versionName": name, "versionType": 0}

    def AddVersion(self, name, version_type):
        self.versions.append(name)
        return True

    def LoadVersionByName(self, name, version_type):
        self.current_version = name
        return True

    def GetType(self):
        return "video"

    def CopyGrades(self, items):
        self.copied_to.extend(items or [])
        return True

    def GetNodeGraph(self):
        return self._node_graph

    def GetCDL(self, *args):
        return self._cdl

    def GetLinkedItems(self):
        # 21.2.0.6 lists only the OTHER linked items, not the item itself.
        if not self.linked:
            return []
        if not hasattr(self, "_linked_objs"):
            self._linked_objs = [object() for _ in range(self.linked)]
        return list(self._linked_objs)

    # --- markers ---
    def GetMarkers(self):
        return {float(f): dict(v) for f, v in self.markers.items()}

    def AddMarker(self, frame, color, name, note, duration, custom=""):
        frame = int(frame)
        if frame in self.markers:
            return False
        self.markers[frame] = {"color": color, "name": name, "note": note,
                               "duration": duration, "customData": custom}
        return True

    def __repr__(self):
        return (f"Item({self.name} src {self.source_start}-{self.source_end} "
                f"@V{self.track}:{self.record_start})")


class Timeline:
    def __init__(self, name, uid, tracks=None, start_frame=86400, mpi=None):
        self.name, self.uid = name, uid
        self.tracks = tracks or {1: []}
        self.start_frame = start_frame
        self.markers = {}
        self.track_names = {}
        self.tracks_enabled = {}
        self.tracks_locked = {}
        self.mpi = mpi

    def GetName(self):
        return self.name

    def GetUniqueId(self):
        return self.uid

    def GetMediaPoolItem(self):
        return self.mpi

    def GetStartFrame(self):
        return self.start_frame

    def GetEndFrame(self):
        ends = [i.GetEnd() for items in self.tracks.values() for i in items]
        return max(ends) if ends else self.start_frame

    def GetTrackCount(self, track_type):
        return max(self.tracks) if track_type == "video" and self.tracks else 0

    def GetItemListInTrack(self, track_type, index):
        if track_type != "video":
            return []
        return sorted(self.tracks.get(index, []), key=lambda i: i.record_start)

    def AddTrack(self, track_type, *args):
        if track_type != "video":
            return False
        self.tracks[self.GetTrackCount("video") + 1] = []
        return True

    def SetTrackName(self, track_type, index, name):
        self.track_names[index] = name
        return True

    def GetTrackName(self, track_type, index):
        return self.track_names.get(index, f"Video {index}")

    def GetIsTrackEnabled(self, track_type, index):
        return self.tracks_enabled.get((track_type, index), True)

    def GetIsTrackLocked(self, track_type, index):
        return self.tracks_locked.get((track_type, index), False)

    def DeleteClips(self, items, ripple=False):
        for item in items:
            for track in self.tracks.values():
                if item in track:
                    track.remove(item)
        return True

    def GetSetting(self, name):
        return "25.0" if name == "timelineFrameRate" else ""

    def GetMarkers(self):
        return {float(f): dict(v) for f, v in self.markers.items()}

    def AddMarker(self, frame, color, name, note, duration, custom=""):
        frame = int(frame)
        if frame in self.markers:
            return False
        self.markers[frame] = {"color": color, "name": name, "note": note,
                               "duration": duration, "customData": custom}
        return True

    def DeleteMarkerAtFrame(self, frame):
        return self.markers.pop(int(frame), None) is not None

    def Export(self, path, fmt):
        return False

    def all_items(self):
        return [i for items in self.tracks.values() for i in items]


class MediaPool:
    def __init__(self, project, selection=None):
        self.project = project
        self.selection = selection or []
        self.append_calls = []
        self.refused = 0

    def GetCurrentFolder(self):
        return None

    def GetSelectedClips(self):
        return self.selection

    def CreateEmptyTimeline(self, name):
        # Real timelines start at 01:00:00:00, which is the whole point of the
        # preserve-layout regression below.
        created = Timeline(name, f"tl:{name}", {1: []}, start_frame=86400,
                           mpi=MPI(name, f"mid_{name}", "", clip_type="Timeline"))
        created.mpi.timeline = created
        self.project.timelines.append(created)
        self.project.current = created
        return created

    def AppendToTimeline(self, clip_infos):
        timeline = self.project.current
        placed = []
        for info in clip_infos:
            self.append_calls.append(dict(info))
            track = info.get("trackIndex", 1)
            items = timeline.tracks.setdefault(track, [])
            start = info["startFrame"]
            end = info["endFrame"]
            # endFrame is EXCLUSIVE: the clip covers start..end-1. A zero-length
            # request is refused outright, which is what silently swallowed frame
            # holds before sanitize_for_api() started adding the +1.
            duration = end - start
            if duration <= 0:
                self.refused += 1
                return []
            record = info.get("recordFrame")
            if record is None:
                record = (max((i.GetEnd() for i in items), default=timeline.start_frame))
            # Refuse to place over an existing clip rather than overwriting it.
            for existing in items:
                if record < existing.GetEnd() and existing.record_start < record + duration:
                    self.refused += 1
                    return []
            item = Item(info["mediaPoolItem"], start, end - 1, record, track,
                        reported_end=end)
            items.append(item)
            placed.append(item)
        return placed


class Project:
    def __init__(self, timelines, current):
        self.timelines = timelines
        self.current = current
        self.media_pool = None

    def GetMediaPool(self):
        return self.media_pool

    def GetCurrentTimeline(self):
        return self.current

    def SetCurrentTimeline(self, timeline):
        self.current = timeline
        return True

    def GetTimelineCount(self):
        return len(self.timelines)

    def GetTimelineByIndex(self, index):
        return self.timelines[index - 1]

    def GetSetting(self, name):
        return "25.0" if name == "timelineFrameRate" else ""


class Resolve:
    EXPORT_FCP_7_XML = 1

    def __init__(self, project):
        self.project = project

    def GetProjectManager(self):
        return self

    def GetCurrentProject(self):
        return self.project


# ---------------------------------------------------------------------------
# Module loading
# ---------------------------------------------------------------------------

with open(SCRIPT, "r", encoding="utf-8") as fh:
    SRC = fh.read().rstrip()
if not SRC.endswith("main()"):
    raise SystemExit("expected the script to end with a main() call")
SRC = SRC[: -len("main()")]

_LOADS = [0]


def load(resolve_stub):
    _LOADS[0] += 1
    name = f"genallpro_{_LOADS[0]}"
    module = types.ModuleType(name)
    module.resolve = resolve_stub
    sys.modules[name] = module
    try:
        exec(compile(SRC, SCRIPT, "exec"), module.__dict__)
    finally:
        sys.modules.pop(name, None)
    return module


# ---------------------------------------------------------------------------
# World builder
# ---------------------------------------------------------------------------

DEFAULTS = dict(
    source_selection_mode="Union",
    selection_method="Current Selection",
    connection_threshold=25,
    allow_disabled_clips=False,
    video_only=True,
    mark_duplicates=False,
    mark_retimed_clips=False,
    use_xml_retime=False,
    import_clip_names=False,
    merge_by_source_file=True,
    protect_graded_clips=True,
    dry_run=False,
)


def build_world(source_ranges, dest_items, dest_start=86400):
    """source_ranges: {clip_name: [(src_start, src_end), ...]} on one source
    timeline. dest_items: list of Item built by make_dest_item().
    """
    Item._seq = 0
    media = {}
    for name in set(list(source_ranges) + [i["name"] for i in dest_items]):
        media[name] = MPI(name, f"mid_{name}", f"/vol/{name}.mov")

    src_items = {1: []}
    cursor = 0
    for name, ranges in source_ranges.items():
        for start, end in ranges:
            src_items[1].append(Item(media[name], start, end, cursor))
            cursor += end - start + 1

    source_tl = Timeline("SRC_01", "tl:src01", src_items, start_frame=0)
    source_mpi = MPI("SRC_01", "mid_srctl", "", clip_type="Timeline")
    source_mpi.timeline = source_tl

    dest_tracks = {}
    for spec in dest_items:
        item = Item(media[spec["name"]], spec["src"][0], spec["src"][1],
                    spec["record"], spec.get("track", 1),
                    name=spec.get("label"),
                    fusion_comps=spec.get("fusion_comps", 0),
                    versions=spec.get("versions"),
                    linked=spec.get("linked", 0),
                    color=spec.get("color"), flags=spec.get("flags"))
        dest_tracks.setdefault(spec.get("track", 1), []).append(item)
    dest_tracks.setdefault(1, [])

    dest_mpi = MPI("All_Sources", "mid_desttl", "", clip_type="Timeline")
    dest_tl = Timeline("All_Sources", "tl:dest", dest_tracks,
                       start_frame=dest_start, mpi=dest_mpi)
    dest_mpi.timeline = dest_tl

    project = Project([source_tl, dest_tl], dest_tl)
    project.media_pool = MediaPool(project, [source_mpi])
    return Resolve(project), project, dest_tl, source_tl


def make_dest(name, src, record, **kw):
    spec = {"name": name, "src": src, "record": record}
    spec.update(kw)
    return spec


def run_update(module, **overrides):
    params = dict(DEFAULTS)
    params.update(overrides)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        module.run_update_workflow(**params)
    return buf.getvalue()


def items_on(timeline, track):
    return timeline.GetItemListInTrack("video", track)


def update_markers(item):
    return [m for m in item.markers.values()
            if str(m.get("customData", "")).startswith("RCT_UPD:")]


# ---------------------------------------------------------------------------
# 1. Refusing to guess
# ---------------------------------------------------------------------------

print("\n== no manifest ==")

res, project, dest, src = build_world(
    {"shot_a": [(100, 200)]},
    [make_dest("shot_a", (100, 200), 86400)])
mod = load(res)
log = run_update(mod, source_selection_mode="Recorded")
check_true("Recorded sources with no manifest stops", "no All Clips manifest" in log)
check("nothing was appended", len(project.media_pool.append_calls), 0)
check("the timeline is untouched", len(dest.all_items()), 1)

# ---------------------------------------------------------------------------
# 2. Adoption, and a timeline that already matches
# ---------------------------------------------------------------------------

print("\n== adoption and the no-op run ==")

res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501)])
mod = load(res)
log = run_update(mod)
check_true("an unmanaged timeline is adopted", "ADOPTING" in log)
check_true("a matching timeline reports nothing to do",
           "Nothing to do" in log)
check("no clips were touched", len(project.media_pool.append_calls), 0)
check("no track was added", dest.GetTrackCount("video"), 1)

# Adoption still records a manifest so the next run can use Recorded sources.
manifest, store = mod.read_manifest(dest)
check_true("adoption writes a manifest", manifest is not None)
check("the manifest is marked adopted", manifest["adopted"], True)
check("the manifest records the source timeline",
      [s["name"] for s in manifest["sources"]], ["SRC_01"])
check("the manifest records the connection threshold",
      manifest["settings"]["connection_threshold"], 25)
check_true("the manifest is readable back from metadata", store == "metadata")

# The badge marker carries the same payload for when metadata does not persist.
badge = mod.find_manifest_marker_frame(mod.normalised_markers(dest))
check_true("a badge marker is written too", badge is not None)
dest.mpi.third_party.clear()
manifest_from_marker, store2 = mod.read_manifest(dest)
check("the marker alone can rebuild the manifest",
      manifest_from_marker["sources"], manifest["sources"])
check("and reports where it came from", store2, "marker")

# ---------------------------------------------------------------------------
# 3. Extending a shot that has room
# ---------------------------------------------------------------------------

print("\n== extend, in place ==")

# Room to grow: the clip sits 100 frames into the timeline and is last on its
# track, so there is space at the head and unbounded space at the tail.
res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]},
    [make_dest("shot_a", (100, 200), 86500, color="Orange", flags=["Blue"],
               label="A010_plate")])
dest.tracks[1][0].markers[150] = {"color": "Green", "name": "check this",
                                  "note": "user note", "duration": 1,
                                  "customData": ""}
mod = load(res)
log = run_update(mod)

placed = items_on(dest, 1)
check("the clip is still on its own track", len(placed), 1)
check("the source range now covers the new extents",
      (placed[0].source_start, placed[0].source_end), (80, 240))
check("the clip is anchored so kept frames hold position",
      placed[0].record_start, 86500 - 20)
check("no update track was created", dest.GetTrackCount("video"), 1)
check("the user's clip name is reapplied", placed[0].name, "A010_plate")
check("the clip colour is reapplied", placed[0].color, "Orange")
check("the flags are reapplied", placed[0].flags, ["Blue"])
check_true("the user's own marker is restored", 150 in placed[0].markers)
check("the restored marker keeps its note",
      placed[0].markers[150]["note"], "user note")
marks = update_markers(placed[0])
check("exactly one update marker is written", len(marks), 1)
check("it is coloured for an extension", marks[0]["color"], "Green")
check_true("its name says what happened", "extended" in marks[0]["name"])
check_true("its note carries the deltas",
           "head +20f" in marks[0]["note"] and "tail +40f" in marks[0]["note"])
check_true("its note carries the ranges",
           "100-200 -> 80-240" in marks[0]["note"])

# ---------------------------------------------------------------------------
# 4. Extending a shot boxed in by its neighbour
# ---------------------------------------------------------------------------

print("\n== extend, no room ==")

# A gapless spine is the normal shape of a freshly generated All Clips timeline,
# and it is exactly the case where a clip cannot grow where it stands. The
# updated copy goes to the run's track and the original is left intact.

res, project, dest, src = build_world(
    {"shot_a": [(80, 240)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501)])
mod = load(res)
log = run_update(mod)

track1 = items_on(dest, 1)
check("the boxed-in clip stays where it was", len(track1), 2)
check("its range is unchanged",
      (track1[0].source_start, track1[0].source_end), (100, 200))
check("an update track was created", dest.GetTrackCount("video"), 2)
check_true("the track is named for the run",
           dest.GetTrackName("video", 2).startswith("Update 1 - "))
moved = items_on(dest, 2)
check("the updated copy is on the update track", len(moved), 1)
check("the copy carries the full new range",
      (moved[0].source_start, moved[0].source_end), (80, 240))
check("the copy starts after the existing content",
      moved[0].record_start >= dest.start_frame, True)
old_marks = update_markers(track1[0])
check("the original is marked superseded", old_marks[0]["color"], "Purple")
check_true("the superseded note names the update track",
           "Update 1 - " in old_marks[0]["note"])

# ---------------------------------------------------------------------------
# 5. Shortening leaves a gap and does not move its neighbours
# ---------------------------------------------------------------------------

print("\n== shorten ==")

res, project, dest, src = build_world(
    {"shot_a": [(100, 150)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501)])
mod = load(res)
log = run_update(mod)

track1 = items_on(dest, 1)
check("both clips are still there", len(track1), 2)
check("the shortened clip has the new range",
      (track1[0].source_start, track1[0].source_end), (100, 150))
check("it keeps its record frame", track1[0].record_start, 86400)
check("the untouched neighbour has not moved", track1[1].record_start, 86501)
check("the neighbour was never re-appended",
      [c for c in project.media_pool.append_calls
       if c["mediaPoolItem"].GetName() == "shot_b"], [])
marks = update_markers(track1[0])
check("the shortened clip is marked yellow", marks[0]["color"], "Yellow")

# ---------------------------------------------------------------------------
# 6. New and dropped shots
# ---------------------------------------------------------------------------

print("\n== new and dropped ==")

res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_new": [(10, 90)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_gone", (700, 800), 86501)])
mod = load(res)
log = run_update(mod)

check("the new shot went to a new track", dest.GetTrackCount("video"), 2)
added = items_on(dest, 2)
check("exactly one clip was added", len(added), 1)
check("it is the new shot", added[0].mpi.GetName(), "shot_new")
check("with the collected range",
      (added[0].source_start, added[0].source_end), (10, 90))
check("its marker is the new colour",
      update_markers(added[0])[0]["color"], "Mint")
check("it starts flush with the end of the existing content",
      added[0].record_start, 86501 + 101)

# Several new shots in one run sit back to back, with no gap between them.
res2, project2, dest2, src2 = build_world(
    {"shot_a": [(100, 200)], "shot_n1": [(10, 90)], "shot_n2": [(300, 349)],
     "shot_n3": [(600, 620)]},
    [make_dest("shot_a", (100, 200), 86400)])
run_update(load(res2))
news = items_on(dest2, 2)
check("three new shots were appended", len(news), 3)
check("the first right after the existing content", news[0].record_start,
      86400 + 101)
check("and each flush against the one before",
      [b.record_start - a.GetEnd() for a, b in zip(news, news[1:])], [0, 0])

track1 = items_on(dest, 1)
check("the dropped shot is still on the timeline", len(track1), 2)
gone = [i for i in track1 if i.mpi.GetName() == "shot_gone"][0]
check("nothing was deleted", gone.source_start, 700)
drop_marks = update_markers(gone)
check("the dropped shot is marked", len(drop_marks), 1)
check("with the dropped colour", drop_marks[0]["color"], "Rose")
check_true("and says so", "No longer used" in drop_marks[0]["name"])

# ---------------------------------------------------------------------------
# 7. The churn test: run again with nothing changed
# ---------------------------------------------------------------------------

print("\n== churn: a second run with unchanged sources ==")

before_appends = len(project.media_pool.append_calls)
before_tracks = dest.GetTrackCount("video")
log2 = run_update(mod, source_selection_mode="Recorded")
check_true("the second run finds nothing to do", "Nothing to do" in log2)
# The source-set comparison must not cry wolf on an ordinary repeat run.
check_true("and does not claim the source set changed",
           "1 kept, 0 added, 0 dropped" in log2 and "DROPPED:" not in log2)
check("no clip was re-appended",
      len(project.media_pool.append_calls), before_appends)
check("no track was added", dest.GetTrackCount("video"), before_tracks)

# A copied or re-imported project gives every timeline a new unique id. The
# source is then found by name, and must count as kept, not dropped and added.
src.uid = "tl:src01-after-project-copy"
log3 = run_update(mod, source_selection_mode="Recorded")
check_true("a source whose uid changed is matched by name",
           "matched by name" in log3)
check_true("and counted as kept, without a dropped-source warning",
           "1 kept, 0 added, 0 dropped" in log3 and "DROPPED:" not in log3)

# A dropped shot stays dropped without collecting a marker on every run.
gone_marks = update_markers(gone)
check("the dropped shot is not re-marked", len(gone_marks), 1)

# ---------------------------------------------------------------------------
# 8. Dry run
# ---------------------------------------------------------------------------

print("\n== dry run ==")

res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]},
    [make_dest("shot_a", (100, 200), 86400)])
mod = load(res)
log = run_update(mod, dry_run=True)
check_true("the dry run says so", "DRY RUN" in log)
check_true("it still reports the plan", "extended" in log)
check("nothing was appended", len(project.media_pool.append_calls), 0)
check("the clip is untouched",
      (items_on(dest, 1)[0].source_start, items_on(dest, 1)[0].source_end),
      (100, 200))
check("no marker was written", len(update_markers(items_on(dest, 1)[0])), 0)
check("no manifest was written", mod.read_manifest(dest)[0], None)

# ---------------------------------------------------------------------------
# 9. Clips that must not be rebuilt
# ---------------------------------------------------------------------------

print("\n== protected clips ==")

res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]},
    [make_dest("shot_a", (100, 200), 86400, fusion_comps=2)])
mod = load(res)
log = run_update(mod)
kept = items_on(dest, 1)[0]
check("a clip with a Fusion comp is not rebuilt",
      (kept.source_start, kept.source_end), (100, 200))
check("its Fusion comps are intact", kept.fusion_comps, 2)
check_true("the log explains the skip", "Fusion comp" in log)
marks = update_markers(kept)
check("it is marked for manual attention", marks[0]["color"], "Fuchsia")

res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]},
    [make_dest("shot_a", (100, 200), 86500, fusion_comps=2)])
mod = load(res)
log = run_update(mod, protect_graded_clips=False)
rebuilt = items_on(dest, 1)[0]
check("unprotecting rebuilds it anyway",
      (rebuilt.source_start, rebuilt.source_end), (80, 240))
check_true("but the loss is reported", "cannot survive" in log)

res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]},
    [make_dest("shot_a", (100, 200), 86400, linked=1)])
mod = load(res)
log = run_update(mod)
linked_item = items_on(dest, 1)[0]
check("a clip with linked audio is not rebuilt",
      (linked_item.source_start, linked_item.source_end), (100, 200))
check_true("the log explains why", "linked audio" in log)

# ---------------------------------------------------------------------------
# 10. Manifest bookkeeping across runs
# ---------------------------------------------------------------------------

print("\n== run history ==")

res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]},
    [make_dest("shot_a", (100, 200), 86500)])
mod = load(res)
run_update(mod)
manifest, _store = mod.read_manifest(dest)
check("the run counter starts at 1", manifest["run_counter"], 1)
check("one run is recorded", len(manifest["runs"]), 1)
check("the run counts the extension", manifest["runs"][0]["extended"], 1)
check("a run that adds nothing creates no track",
      manifest["runs"][0]["track"], None)
run_marker = [m for m in dest.markers.values()
              if str(m.get("customData", "")).startswith("RCT_RUN:")]
check("a run marker is written to the timeline ruler", len(run_marker), 1)
check_true("it names the run", run_marker[0]["name"].startswith("Update run 1"))

# ---------------------------------------------------------------------------
# 11. main() dispatch
# ---------------------------------------------------------------------------
#
# The dialog cannot be driven headlessly, but the parameter hand-off from it to
# the two workflows can — and a mismatched keyword there would only surface as a
# TypeError inside Resolve.

print("\n== main() dispatch ==")

res, project, dest, src = build_world(
    {"shot_a": [(100, 200)]}, [make_dest("shot_a", (100, 200), 86400)])
mod = load(res)

UI_RESULT = {
    "mode": mod.MODE_CREATE,
    "source_selection_mode": "Union",
    "dst_timeline_name": "All_Sources",
    "selection_method": "Current Selection",
    "sorting_method": "Source Name",
    "connection_threshold": 25,
    "pull_handles": 0,
    "allow_disabled_clips": False,
    "video_only": True,
    "mark_duplicates": True,
    "mark_retimed_clips": True,
    "use_xml_retime": False,
    "import_clip_names": False,
    "preserve_track_layout": False,
    "merge_by_source_file": True,
    "protect_graded_clips": True,
    "make_room": "shift",
    "sync_stacked": True,
    "dry_run": True,
}

calls = []
mod.run_workflow = lambda **kw: calls.append(("create", kw))
mod.run_update_workflow = lambda **kw: calls.append(("update", kw))
mod.ProgressUI = lambda: types.SimpleNamespace(close=lambda: None, set=lambda *a: None)

mod.build_and_show_ui = lambda: dict(UI_RESULT)
mod.main()
check("create mode calls run_workflow", calls[-1][0], "create")
check("create mode passes the destination name",
      calls[-1][1]["dst_timeline_name"], "All_Sources")
check("create mode does not pass update-only options",
      [k for k in ("dry_run", "protect_graded_clips", "source_selection_mode")
       if k in calls[-1][1]], [])

mod.build_and_show_ui = lambda: dict(UI_RESULT, mode=mod.MODE_UPDATE)
mod.main()
check("update mode calls run_update_workflow", calls[-1][0], "update")
check("update mode passes the source mode",
      calls[-1][1]["source_selection_mode"], "Union")
check("update mode passes dry run", calls[-1][1]["dry_run"], True)
check("update mode passes how to make room", calls[-1][1]["make_room"], "shift")
check("update mode does not pass create-only options",
      [k for k in ("dst_timeline_name", "sorting_method", "preserve_track_layout")
       if k in calls[-1][1]], [])

mod.build_and_show_ui = lambda: None
mod.main()
check("cancelling the dialog runs nothing", len(calls), 2)

# The kwargs the dialog produces must actually satisfy the two signatures.
import inspect  # noqa: E402

fresh = load(res)
for mode, func in ((mod.MODE_CREATE, fresh.run_workflow),
                   (mod.MODE_UPDATE, fresh.run_update_workflow)):
    captured = []
    fresh.run_workflow = lambda **kw: captured.append(kw)
    fresh.run_update_workflow = lambda **kw: captured.append(kw)
    fresh.ProgressUI = lambda: types.SimpleNamespace(close=lambda: None,
                                                     set=lambda *a: None)
    fresh.build_and_show_ui = lambda m=mode: dict(UI_RESULT, mode=m)
    fresh.main()
    try:
        # captured[0] already carries the progress kwarg main() supplies.
        inspect.signature(func).bind(**captured[0])
        bound = True
        problem = ""
    except TypeError as exc:
        bound = False
        problem = str(exc)
    check(f"{mode} kwargs satisfy the workflow signature", bound, True)
    if not bound:
        print(f"       {problem}")


# ---------------------------------------------------------------------------
# 12. Preserve Source Track Layout record frames (create mode)
# ---------------------------------------------------------------------------
#
# Regression for a bug that predates update mode. AppendToTimeline's recordFrame
# is absolute - the same space as GetStart() - while the preserve-layout cursor
# and its block markers are zero-based offsets from the timeline start. Passing
# the raw cursor put every clip an hour before the timeline's own start, with the
# block marker meant to label it 90000 frames away. Verified on 21.0.4.5 before
# fixing: recordFrame=0 on a timeline starting at 90000 really does place the
# clip at absolute frame 0.

print("\n== preserve track layout record frames ==")

res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86400)])
mod = load(res)

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    mod.run_workflow(
        dst_timeline_name="Layout_Test",
        selection_method="Current Selection",
        sorting_method="None",
        connection_threshold=25,
        allow_disabled_clips=False,
        video_only=True,
        mark_duplicates=False,
        mark_retimed_clips=False,
        use_xml_retime=False,
        import_clip_names=False,
        preserve_track_layout=True,
        merge_by_source_file=True,
    )

created = project.timelines[-1]
check("a timeline was created", created.GetName(), "Layout_Test")
record_frames = [c.get("recordFrame") for c in project.media_pool.append_calls
                 if c.get("recordFrame") is not None]
check_true("preserve layout passes explicit record frames", record_frames)
check("no clip is placed before the timeline start",
      [f for f in record_frames if f < created.start_frame], [])

placed_starts = sorted(i.GetStart() for i in created.all_items())
check("the first clip sits at the timeline start",
      placed_starts[0], created.start_frame)

# The block marker and the block it labels must land on the same picture.
marker_offsets = sorted(created.markers)
check_true("a source-timeline block marker was written", marker_offsets)
check("the block marker is aligned with the block it labels",
      created.start_frame + marker_offsets[0], placed_starts[0])

# Relative layout within the block is still preserved.
check("relative spacing between clips is unchanged",
      placed_starts[1] - placed_starts[0], 101)


# ---------------------------------------------------------------------------
# 13. The exclusive endFrame (create mode)
# ---------------------------------------------------------------------------
#
# AppendToTimeline's endFrame is exclusive: endFrame=E places start..E-1.
# Measured on 21.0.4.5 against a 158-frame clip - a bare append gave duration
# 158, endFrame=157 gave 157, endFrame=158 gave 158, and endFrame==startFrame was
# refused outright. Before sanitize_for_api() added the +1, every generated clip
# lost the last frame of its range and every frame hold silently vanished.

print("\n== exclusive endFrame ==")

res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_hold": [(900, 900)]}, [])
mod = load(res)

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    mod.run_workflow(
        dst_timeline_name="EndFrame_Test",
        selection_method="Current Selection",
        sorting_method="Source Name",
        connection_threshold=25,
        allow_disabled_clips=False,
        video_only=True,
        mark_duplicates=False,
        mark_retimed_clips=False,
        use_xml_retime=False,
        import_clip_names=False,
        preserve_track_layout=False,
        merge_by_source_file=True,
    )

built = project.timelines[-1]
placed = {i.mpi.GetName(): i for i in built.all_items()}
check("both source clips were placed", sorted(placed), ["shot_a", "shot_hold"])

normal = placed.get("shot_a")
if normal is not None:
    check("the requested range is covered end to end",
          (normal.source_start, normal.source_end), (100, 200))
    check("including its last frame, so the duration is right",
          normal.GetDuration(), 101)

# The regression that made freeze frames disappear: start == end asked for a
# zero-length clip, which Resolve refuses.
hold = placed.get("shot_hold")
check_true("a frame hold survives", hold is not None)
if hold is not None:
    check("a frame hold is exactly one frame",
          (hold.source_start, hold.source_end, hold.GetDuration()),
          (900, 900, 1))

requests = {c["mediaPoolItem"].GetName(): c
            for c in project.media_pool.append_calls}
check("no zero-length request is ever made",
      [n for n, c in requests.items() if c["endFrame"] <= c["startFrame"]], [])
check("the frame hold is requested as a one-frame range",
      (requests["shot_hold"]["startFrame"], requests["shot_hold"]["endFrame"]),
      (900, 901))
check("nothing was refused by the stub", project.media_pool.refused, 0)


# ---------------------------------------------------------------------------
# 14. Swapping a source for a new version of it
# ---------------------------------------------------------------------------
#
# Edit changes usually arrive as a NEW timeline rather than an edit to the old
# one, so replacing the source set is the normal path. "Current selection" does
# that, and the run has to say what it is dropping - forgetting to select an
# unrelated source would otherwise silently mark every shot from it as unused.

print("\n== swapping a source version ==")


def add_version_two(project, src_timeline, keep_shot):
    """A second source timeline carrying only `keep_shot`, and select it."""
    original = {i.mpi.GetName(): i.mpi
                for i in src_timeline.GetItemListInTrack("video", 1)}
    items = {1: [Item(original[keep_shot], 100, 200, 0)]}
    v2 = Timeline("SRC_01_V2", "tl:src01v2", items, start_frame=0)
    v2_mpi = MPI("SRC_01_V2", "mid_srctl_v2", "", clip_type="Timeline")
    v2_mpi.timeline = v2
    project.timelines.append(v2)
    project.media_pool.selection = [v2_mpi]
    return v2


res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501)])
mod = load(res)
run_update(mod)  # adopt: sources = SRC_01

add_version_two(project, src, "shot_a")
log = run_update(mod, source_selection_mode="Selection")

check_true("the run reports the source set", "Source set:" in log)
check_true("it counts one added and one dropped",
           "0 kept, 1 added, 1 dropped" in log)
check_true("it names the dropped source", "DROPPED: SRC_01" in log)
check_true("and warns what that means", "no longer used" in log)

shot_b = [i for i in dest.all_items() if i.mpi.GetName() == "shot_b"][0]
check("the shot only in the old version is marked",
      [m["color"] for m in update_markers(shot_b)], ["Rose"])
check("but it is not removed", shot_b in dest.all_items(), True)

manifest, _store = mod.read_manifest(dest)
check("the manifest now points at the new version",
      [s["name"] for s in manifest["sources"]], ["SRC_01_V2"])

# Union is the other intent: keep the old source and add the new one.
res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501)])
mod = load(res)
run_update(mod)
add_version_two(project, src, "shot_a")
log = run_update(mod, source_selection_mode="Union")

check_true("union keeps the recorded source", "1 kept, 1 added, 0 dropped" in log)
check_true("union drops nothing", "DROPPED:" not in log)
shot_b = [i for i in dest.all_items() if i.mpi.GetName() == "shot_b"][0]
check("so the shot from the old version is untouched",
      update_markers(shot_b), [])

manifest, _store = mod.read_manifest(dest)
check("and both sources are recorded",
      sorted(s["name"] for s in manifest["sources"]), ["SRC_01", "SRC_01_V2"])


# ---------------------------------------------------------------------------
# 15. Create mode stamps the manifest
# ---------------------------------------------------------------------------
#
# Create mode used to build the timeline and record nothing, so update mode did
# not recognise its own output: "Recorded in timeline" found no manifest and
# refused, and every freshly generated timeline had to be adopted by hand via
# "Current selection" first. Which sources produced a timeline, and with which
# settings, cannot be recovered by looking at the result — so if create does not
# write them down, nothing can.

print("\n== create mode stamps the manifest ==")

res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(500, 600)]}, [])
mod = load(res)

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    mod.run_workflow(
        dst_timeline_name="Stamped",
        selection_method="Current Selection",
        sorting_method="Source Name",
        connection_threshold=25,
        allow_disabled_clips=False,
        video_only=True,
        mark_duplicates=False,
        mark_retimed_clips=False,
        use_xml_retime=False,
        import_clip_names=False,
        preserve_track_layout=False,
        merge_by_source_file=True,
    )

built = project.timelines[-1]
manifest, store = mod.read_manifest(built)
check_true("a created timeline carries a manifest", manifest is not None)

if manifest is not None:
    check("it records the timeline it was written for",
          manifest["timeline_uid"], built.GetUniqueId())
    check("it records the sources the run read",
          [s["name"] for s in manifest["sources"]], ["SRC_01"])
    check("with their uids, so a rename does not lose them",
          [s["uid"] for s in manifest["sources"]], [src.GetUniqueId()])
    check("it records the settings that shaped the ranges",
          manifest["settings"]["connection_threshold"], 25)
    check("including the create-only layout flag update mode reads back",
          manifest["settings"]["preserve_track_layout"], False)
    check("no update run has happened yet", manifest["run_counter"], 0)
    check("and it was not adopted from an unmanaged timeline",
          manifest["adopted"], False)

# The visible half of the record: a Cream badge on the ruler.
badge_frame = mod.find_manifest_marker_frame(mod.normalised_markers(built))
check_true("a manifest badge sits on the timeline", badge_frame is not None)
if badge_frame is not None:
    check("the badge is the Cream marker",
          built.markers[badge_frame]["color"], "Cream")

# The point of all of it: update mode now works on the timeline create made,
# with no adoption step and with "Recorded" as the source.
log = run_update(mod, source_selection_mode="Recorded")
check_true("update mode no longer refuses it",
           "carries no All Clips manifest" not in log)
check_true("it re-reads the recorded source", "Reading 1 source timeline" in log)
check_true("and finds nothing to do, because nothing has changed",
           "already matches its sources" in log)

# Settings recorded by create and by update have to agree key for key, or the
# first update would report settings that "changed" only because the two lists
# were written separately.
after, _store = mod.read_manifest(built)
check("create and update record the same settings keys",
      sorted((after or {}).get("settings") or {}),
      sorted((manifest or {}).get("settings") or {}))


# ---------------------------------------------------------------------------
# 16. Retime markers stop at the first matching ClipInfo
# ---------------------------------------------------------------------------
#
# The three post-processing passes correlate a placed clip back to the ClipInfo
# it came from by source name and containing range. The retime pass used to keep
# searching after a match whose ClipInfo was not retimed, so a later ClipInfo —
# same name, wider range — could claim the clip and put a red "Retimed Clip"
# marker on a clip that is not retimed. The duplicate and clip-name passes both
# stop at the first match; this one now does too.

print("\n== retime markers stop at the first match ==")

res, project, dest, src = build_world({"shot_a": [(100, 200)]}, [])

# A second Media Pool item with the SAME name as the first — one file imported
# twice, which is routine on round-tripped conform timelines — carrying a wider,
# retimed instance of the shot. Different file paths, so the two never merge,
# and the narrow range sits entirely inside the wide one.
twin_mpi = MPI("shot_a", "mid_shot_a_copy", "/vol/shot_a_copy.mov")
twin = Item(twin_mpi, 90, 210, 500)
twin.GetSpeed = lambda: {"Percentage": 50.0}
src.tracks[1].append(twin)

mod = load(res)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    mod.run_workflow(
        dst_timeline_name="Retime_Match",
        selection_method="Current Selection",
        sorting_method="Source Name",
        connection_threshold=25,
        allow_disabled_clips=False,
        video_only=True,
        mark_duplicates=False,
        mark_retimed_clips=True,
        use_xml_retime=False,
        import_clip_names=False,
        preserve_track_layout=False,
        merge_by_source_file=True,
    )

built = project.timelines[-1]
by_range = {(i.source_start, i.source_end): i for i in built.all_items()}
plain = by_range.get((100, 200))
retimed = by_range.get((90, 210))


def red_markers(item):
    return [m["name"] for m in item.markers.values() if m["color"] == "Red"]


check("both instances were placed", sorted(by_range), [(90, 210), (100, 200)])
if plain is not None:
    check("the unretimed instance is left unmarked", red_markers(plain), [])
if retimed is not None:
    check("the retimed instance is marked", red_markers(retimed), ["Retimed Clip"])


# ---------------------------------------------------------------------------
# 17. Time Remap keyframes are fractional
# ---------------------------------------------------------------------------
#
# Resolve writes the retime curve into the "graphdict" parameter with
# FRACTIONAL values. parse_time_remap_keyframes() used int() on them, so
# int("7781.12") raised ValueError straight into the except that skips a
# keyframe -- and every curve came back looking like a single keyframe, because
# only an all-integer pair survived. compute_source_range_from_keyframes() then
# saw fewer than three and never reported a ramp, so the whole XML pass found
# nothing and expanded nothing.
#
# The keyframes below are copied verbatim from a hand-authored negative speed
# ramp exported by 21.0.4.5. It runs forward to 7781, back to 3819, forward to
# 8750, then ends at 3123 -- so the frames it touches reach 5631 past the
# out-point the API reports, and a pull built from the API range alone would be
# missing every one of them.

print("\n== fractional Time Remap keyframes ==")

RAMP_XML = """<clipitem>
  <name>Ramp.mov</name><in>0</in><out>9264</out>
  <filter><effect>
    <name>Time Remap</name><effectid>timeremap</effectid>
    <parameter><parameterid>speed</parameterid><value>94.464</value></parameter>
    <parameter><parameterid>graphdict</parameterid>
      <keyframe><when>0</when><value>0</value></keyframe>
      <keyframe><when>2226</when><value>7781.12</value></keyframe>
      <keyframe><when>5094</when><value>3819.31</value></keyframe>
      <keyframe><when>7009</when><value>8750.2</value></keyframe>
      <keyframe><when>9264</when><value>3122.6</value></keyframe>
    </parameter>
  </effect></filter>
</clipitem>"""

kfs = mod.parse_time_remap_keyframes(ET.fromstring(RAMP_XML))
check("every keyframe is parsed, not just the integer one", len(kfs), 5)
check("fractional values round to whole source frames",
      [k.value for k in kfs], [0, 7781, 3819, 8750, 3123])
check("and the times come through in order",
      [k.when for k in kfs], [0, 2226, 5094, 7009, 9264])

src_min, src_max, non_linear = mod.compute_source_range_from_keyframes(kfs)
check("the curve's reach is found", (src_min, src_max), (0, 8750))
check("a turning curve is classified non-linear", non_linear, True)

# The frames at stake: the API would report the clip ending at 3119.
check("the curve reaches past the API out-point", src_max > 3119, True)
check("by the number of frames that would otherwise be lost",
      src_max - 3119, 5631)

# Integer-only keyframes must keep working — that is the case that used to be
# the only one that did.
INT_XML = RAMP_XML.replace("7781.12", "7781").replace("3819.31", "3819") \
                  .replace("8750.2", "8750").replace("3122.6", "3123")
check("integer keyframes still parse",
      [k.value for k in mod.parse_time_remap_keyframes(ET.fromstring(INT_XML))],
      [0, 7781, 3819, 8750, 3123])

# Junk must still be skipped rather than raising.
BAD_XML = RAMP_XML.replace("<value>7781.12</value>", "<value>oops</value>")
check("an unparseable keyframe is skipped, not fatal",
      len(mod.parse_time_remap_keyframes(ET.fromstring(BAD_XML))), 4)


# ---------------------------------------------------------------------------
# 18. The curve is scoped to the instance that uses it
# ---------------------------------------------------------------------------
#
# Resolve writes ONE retime curve per source clip, covering the whole file, and
# each timeline instance is a window into it. Taking min/max over every keyframe
# therefore describes the entire media, not the shot -- measured across three
# real conforms, 76 of 82 ramped clips came back spanning their whole file, so
# every expansion proposed was refused by XML_EXPANSION_MAX_GROWTH and the pass
# achieved nothing. Scoping to the clipitem's <in>/<out> reproduced the API's
# own range on 74 of 82.
#
# Within the window the extremes must include INTERIOR keyframes, not just the
# endpoints: a curve that overshoots and reverses turns around in the middle, so
# its furthest frame is at neither end. That is the whole protection.

print("\n== the curve is scoped to the instance ==")

kfs = mod.parse_time_remap_keyframes(ET.fromstring(RAMP_XML))

check("unscoped still reads the whole curve",
      mod.compute_source_range_from_keyframes(kfs), (0, 8750, True))

# A window over the first leg only: the curve rises 0 -> 7781 and never turns.
check("a window sees only its own leg of the curve",
      mod.compute_source_range_from_keyframes(kfs, 0, 2226)[:2], (0, 7781))

# A window over the second leg, where the curve runs backwards.
check("a backwards leg reports its own extremes",
      mod.compute_source_range_from_keyframes(kfs, 2226, 5094)[:2], (3819, 7781))

# The decisive one. Over output frames 6000..8000 the curve enters at ~6152,
# climbs to the turnaround at 8750, then falls back to ~6277. Both ENDPOINTS
# sit around 6200 -- so an endpoint-only read would report 6152-6277 and miss
# 2473 frames that this window actually plays.
lo, hi, _nl = mod.compute_source_range_from_keyframes(kfs, 6000, 8000)
check("a turnaround inside the window is caught", (lo, hi), (6152, 8750))
check("an endpoint-only read would have missed it", hi > 6277, True)

# Scoping must never invent frames outside the curve.
check("a window past the end clamps to the curve",
      mod.compute_source_range_from_keyframes(kfs, 20000, 30000)[:2],
      (3123, 3123))

# Interpolation happens between keyframes, not just at them. 1100 of the way
# along the first leg (0..2226 -> 0..7781) is 1100/2226 * 7781 = 3845.05.
check("the curve interpolates between keyframes",
      round(mod.curve_value_at(kfs, 1100)), 3845)

# A plain two-keyframe linear retime stays linear once scoped.
LINEAR_XML = """<clipitem><name>Linear.mov</name><in>286</in><out>291</out>
  <filter><effect><name>Time Remap</name>
    <parameter><parameterid>graphdict</parameterid>
      <keyframe><when>0</when><value>0</value></keyframe>
      <keyframe><when>1050</when><value>6299</value></keyframe>
    </parameter></effect></filter></clipitem>"""
lin = mod.parse_time_remap_keyframes(ET.fromstring(LINEAR_XML))
whole = mod.compute_source_range_from_keyframes(lin)
scoped = mod.compute_source_range_from_keyframes(lin, 286, 291)
check("unscoped, a linear curve reads as the whole media", whole[:2], (0, 6299))
check("scoped, it reads as the few frames the shot uses",
      scoped[:2], (1716, 1746))
check("and it is not mistaken for a ramp", scoped[2], False)


# ---------------------------------------------------------------------------
# 3.0: in-place trim on builds with the 21.1.2 offset API
# ---------------------------------------------------------------------------
#
# Everything above runs against a stub with no offset methods, which is what a
# pre-21.1.2 Resolve looks like, so it covers the rebuild fallback. Here the
# stub gains the offsets, behaving as measured on 21.2.0.6: head trims move the
# record start, tail trims the end, a request past the media is refused, and an
# overlap is NOT refused (Resolve overwrites the neighbour, so the script must
# never ask for one).

print("\n== 3.0 in-place trim ==")


def _left(self):
    return float(self.source_start)


def _right(self):
    return float(self.mpi._end - self.source_end)


def _set_left(self, off, subframe=False, linked=True):
    if getattr(self, "refuse_trim", False) or off < 0 or off > self.source_end:
        return False
    self.record_start += off - self.source_start
    self.source_start = off
    self.reported_end = self.source_end + 1   # exclusive, as Resolve mirrors it
    return True


def _set_right(self, off, subframe=False, linked=True):
    new_end = self.mpi._end - off
    if getattr(self, "refuse_trim", False) or off < 0 or new_end < self.source_start:
        return False
    self.source_end = new_end
    self.reported_end = new_end + 1
    return True


def _delete_marker(self, frame):
    return self.markers.pop(int(frame), None) is not None


TRIM_API = {
    "GetLeftOffset": _left, "GetRightOffset": _right,
    "SetLeftOffset": _set_left, "SetRightOffset": _set_right,
    "GetSpeed": lambda self: {"Percentage": getattr(self, "speed", 100.0)},
    "GetUniqueId": lambda self: self.uid,
    "DeleteMarkerAtFrame": _delete_marker,
}
for _name, _fn in TRIM_API.items():
    setattr(Item, _name, _fn)


def no_overlaps(timeline):
    for track in timeline.tracks.values():
        spans = sorted((i.record_start, i.GetEnd()) for i in track)
        for (_s1, e1), (s2, _e2) in zip(spans, spans[1:]):
            if s2 < e1:
                return False
    return True


# -- extend with room: the same item, trimmed, keeping its comps -------------
res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]},
    [make_dest("shot_a", (100, 200), 86500, fusion_comps=2,
               versions=["Version 1", "v2"], label="A010_plate")])
original = dest.tracks[1][0]
original.markers[150] = {"color": "Green", "name": "check this", "note": "user",
                         "duration": 1, "customData": ""}
mod = load(res)
log = run_update(mod)
placed = items_on(dest, 1)
check("the clip is trimmed, not replaced", placed[0] is original, True)
check("nothing was appended", project.media_pool.append_calls, [])
check("it covers the new range", (original.source_start, original.source_end),
      (80, 240))
check("kept frames hold position", original.record_start, 86500 - 20)
check("its Fusion comps are still there", original.fusion_comps, 2)
check("its colour versions are still there", original.versions,
      ["Version 1", "v2"])
check_true("protection does not skip a clip that is trimmed",
           "SKIP" not in log)
check_true("the user's marker is untouched", 150 in original.markers)
marks = update_markers(original)
check("one update marker", len(marks), 1)
check("coloured for an extension", marks[0]["color"], "Green")
check_true("the log says it was trimmed in place", "TRIMMED" in log)
check_true("the summary counts it", "1 of the range changes were trimmed" in log)

# A second run must find nothing to do, and must not stack markers.
log2 = run_update(mod, source_selection_mode="Recorded")
check_true("an immediate re-run has nothing to do", "Nothing to do" in log2)
check("still one update marker", len(update_markers(original)), 1)

# -- a second change on a trimmed clip replaces its update marker ------------
src.tracks[1][0].source_start, src.tracks[1][0].source_end = 60, 240
log3 = run_update(mod, source_selection_mode="Recorded")
check("the clip is trimmed again", (original.source_start, original.source_end),
      (60, 240))
marks = update_markers(original)
check("the old update marker is replaced, not stacked", len(marks), 1)
check_true("the changelog keeps both runs",
           "run 1" in marks[0]["note"] and "run 2" in marks[0]["note"])

# -- shorten: the neighbour is not moved, the gap stays ------------------------
res, project, dest, src = build_world(
    {"shot_a": [(100, 150)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501)])
first, second = dest.tracks[1]
mod = load(res)
run_update(mod)
check("the shortened clip is trimmed, not replaced",
      items_on(dest, 1)[0] is first, True)
check("to the new range", (first.source_start, first.source_end), (100, 150))
check("it keeps its record start", first.record_start, 86400)
check("the neighbour has not moved", second.record_start, 86501)
check("nothing was appended", project.media_pool.append_calls, [])

# -- boxed in: still routed to the update track; nothing overwritten ---------
res, project, dest, src = build_world(
    {"shot_a": [(80, 240)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501)])
first = dest.tracks[1][0]
mod = load(res)
log = run_update(mod)
check("the boxed-in clip keeps its old range",
      (first.source_start, first.source_end), (100, 200))
check("an updated copy goes to the update track", len(items_on(dest, 2)), 1)
check("no clip overlaps another", no_overlaps(dest), True)

# -- the head can grow into its gap even with no room at the tail -------------
res, project, dest, src = build_world(
    {"shot_a": [(80, 200)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86450),
     make_dest("shot_b", (500, 600), 86551)])
first = dest.tracks[1][0]
mod = load(res)
run_update(mod)
check("head growth into a gap is trimmed in place",
      (items_on(dest, 1)[0] is first, first.source_start, first.record_start),
      (True, 80, 86430))
check("no clip overlaps another", no_overlaps(dest), True)

# -- a retimed clip is rebuilt, because its offsets are not source frames -----
res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]}, [make_dest("shot_a", (100, 200), 86500)])
first = dest.tracks[1][0]
first.speed = 50.0
mod = load(res)
log = run_update(mod)
check("a 50% clip is not trimmed", items_on(dest, 1)[0] is first, False)
check_true("the log says why", "plays at 50%" in log)

# -- a trim Resolve refuses falls back to the rebuild ------------------------
res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]}, [make_dest("shot_a", (100, 200), 86500)])
dest.tracks[1][0].refuse_trim = True
mod = load(res)
log = run_update(mod)
check_true("a refused trim is reported", "could not be trimmed in place" in log)
check("and the clip is rebuilt to the new range",
      (items_on(dest, 1)[0].source_start, items_on(dest, 1)[0].source_end),
      (80, 240))


# -- linked audio ------------------------------------------------------------
class AudioItem:
    def __init__(self, uid, start, duration, track=1):
        self.uid, self.start, self.duration, self.track = uid, start, duration, track

    def GetUniqueId(self):
        return self.uid

    def GetTrackTypeAndIndex(self):
        return ["audio", self.track]

    def GetStart(self):
        return self.start

    def GetDuration(self):
        return self.duration


def with_audio(timeline, audio_items):
    video_list = timeline.GetItemListInTrack

    def listing(track_type, index):
        if track_type == "audio":
            return [a for a in audio_items if a.track == index]
        return video_list(track_type, index)
    timeline.GetItemListInTrack = listing


res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]}, [make_dest("shot_a", (100, 200), 86500)])
first = dest.tracks[1][0]
own_audio = AudioItem("a1", 86500, 101)
first.GetLinkedItems = lambda: [own_audio]
with_audio(dest, [own_audio])
mod = load(res)
log = run_update(mod)
check("a clip with linked audio and room on both tracks is trimmed",
      (items_on(dest, 1)[0] is first, first.source_start, first.source_end),
      (True, 80, 240))

res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]}, [make_dest("shot_a", (100, 200), 86500)])
first = dest.tracks[1][0]
own_audio = AudioItem("a1", 86500, 101)
blocker = AudioItem("a2", 86601, 50)     # right after it on the audio track
first.GetLinkedItems = lambda: [own_audio]
with_audio(dest, [own_audio, blocker])
mod = load(res)
log = run_update(mod)
check_true("no room on the audio track is reported",
           "not on its linked audio track" in log)
check("so the clip is not trimmed", (first.source_start, first.source_end),
      (100, 200))
check_true("and, being linked, it is left for a manual update",
           "linked audio" in log and "SKIP" in log)

for _name in TRIM_API:
    delattr(Item, _name)


# ---------------------------------------------------------------------------
# 3.3: a boxed-in clip is moved up a track and trimmed there
# ---------------------------------------------------------------------------
#
# Measured on 21.2.0.6: SetPosition to another track keeps the item (and its
# grade), creates the track if needed, and overwrites whatever is in the way.

print("\n== 3.3 lift a boxed-in clip ==")


def _set_position(self, position, move_linked=True, subframe=False):
    timeline = Item.timeline
    new_track = position.get("trackIndex", self.track)
    for track in timeline.tracks.values():
        if self in track:
            track.remove(self)
    timeline.tracks.setdefault(new_track, []).append(self)
    self.track = new_track
    self.record_start = position.get("startFrame", self.record_start)
    return True


LIFT_API = dict(TRIM_API)
LIFT_API["SetPosition"] = _set_position
LIFT_API["GetTrackTypeAndIndex"] = lambda self: ["video", self.track]
for _name, _fn in LIFT_API.items():
    setattr(Item, _name, _fn)

# -- the gapless spine: the first clip grows both ways ------------------------
res, project, dest, src = build_world(
    {"shot_a": [(80, 240)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86400, fusion_comps=1),
     make_dest("shot_b", (500, 600), 86501)])
Item.timeline = dest
first, second = dest.tracks[1]
mod = load(res)
log = run_update(mod)
check("the boxed-in clip itself moved up a track",
      [i is first for i in items_on(dest, 2)], [True])
check("only its neighbour is left on V1", items_on(dest, 1), [second])
check("it covers the new range", (first.source_start, first.source_end), (80, 240))
check("it does not start before the timeline", first.record_start, 86400)
check("nothing was appended - there is one version of the shot",
      project.media_pool.append_calls, [])
check("its Fusion comp is still there", first.fusion_comps, 1)
check("the neighbour is untouched",
      (second.record_start, second.source_start, second.source_end),
      (86501, 500, 600))
check("no clip overlaps another", no_overlaps(dest), True)
marks = update_markers(first)
check("one update marker, none marked superseded",
      [m["color"] for m in marks], ["Green"])
check_true("the marker says where it went", "moved to V2" in marks[0]["name"])
check_true("the new track is named for the run",
           dest.GetTrackName("video", 2).startswith("Update 1 - "))
check_true("the log says it was lifted", "LIFTED" in log)
log2 = run_update(mod, source_selection_mode="Recorded")
check_true("an immediate re-run has nothing to do", "Nothing to do" in log2)

# -- a middle clip keeps its kept frames in place on the track above ----------
res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(480, 640)], "shot_c": [(700, 800)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501),
     make_dest("shot_c", (700, 800), 86602)])
Item.timeline = dest
middle = dest.tracks[1][1]
mod = load(res)
run_update(mod)
check("a middle clip is lifted and anchored on its kept frames",
      (middle.track, middle.record_start, middle.source_start, middle.source_end),
      (2, 86501 - 20, 480, 640))

# -- an existing upper track is used when the span is free, skipped when not --
res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(480, 640)], "shot_c": [(700, 800)],
     "shot_d": [(900, 1000)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501),
     make_dest("shot_c", (700, 800), 86602),
     make_dest("shot_d", (900, 1000), 86550, track=2)])
Item.timeline = dest
middle = dest.tracks[1][1]
blocker = dest.tracks[2][0]
mod = load(res)
run_update(mod)
check("a busy V2 is skipped for a new track above it", middle.track, 3)
check("the clip on V2 is untouched",
      (blocker.track, blocker.record_start), (2, 86550))
check("no clip overlaps another", no_overlaps(dest), True)

res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(480, 640)], "shot_c": [(700, 800)],
     "shot_d": [(900, 1000)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501),
     make_dest("shot_c", (700, 800), 86602),
     make_dest("shot_d", (900, 1000), 87000, track=2)])
Item.timeline = dest
middle = dest.tracks[1][1]
mod = load(res)
run_update(mod)
check("a V2 with room there is used", middle.track, 2)
check("and no extra track is created", dest.GetTrackCount("video"), 2)

# -- a trim Resolve refuses after the move puts the clip back ----------------
res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(480, 640)], "shot_c": [(700, 800)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501),
     make_dest("shot_c", (700, 800), 86602)])
Item.timeline = dest
middle = dest.tracks[1][1]
middle.refuse_trim = True
mod = load(res)
log = run_update(mod)
check("a clip whose trim is refused is put back where it was",
      (middle.track, middle.record_start, middle.source_start), (1, 86501, 500))
check_true("and handled the old way, with a copy on the update track",
           "placing the updated version on the update track" in log)
check("no clip overlaps another", no_overlaps(dest), True)

for _name in LIFT_API:
    delattr(Item, _name)
del Item.timeline


# ---------------------------------------------------------------------------
# 3.4: make room by shifting later clips
# ---------------------------------------------------------------------------
#
# Measured on 21.2.0.6: Timeline.MoveItems moves a block from several tracks in
# one call, each item keeping its track, the leftmost going to startFrame.

print("\n== 3.4 shift later clips to open gaps ==")


def _move_items(self, items, position, move_linked=True, subframe=False):
    delta = position["startFrame"] - min(i.record_start for i in items)
    for item in items:
        item.record_start += delta
    self.move_calls = getattr(self, "move_calls", 0) + 1
    return True


for _name, _fn in LIFT_API.items():
    setattr(Item, _name, _fn)
Timeline.MoveItems = _move_items

# -- a middle clip growing both ways on a gapless spine, with a clip above ----
res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(480, 640)], "shot_c": [(700, 800)],
     "shot_d": [(900, 1000)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501, fusion_comps=1),
     make_dest("shot_c", (700, 800), 86602),
     make_dest("shot_d", (900, 1000), 86620, track=2)])
Item.timeline = dest
a, b, c = dest.tracks[1]
above = dest.tracks[2][0]
mod = load(res)
log = run_update(mod)          # make_room defaults to shifting
check("the grown clip is still the same clip on its own track",
      (items_on(dest, 1)[1] is b, b.track), (True, 1))
check("it covers the new range", (b.source_start, b.source_end), (480, 640))
check("it starts where it did - right after the clip before it",
      b.record_start, 86501)
check("the clip before it has not moved", a.record_start, 86400)
check("the clip after it moved right by both gaps (20 + 40)",
      c.record_start, 86602 + 60)
check("the clip stacked above moved by the same amount",
      (above.track, above.record_start), (2, 86620 + 60))
check("the spine is still gapless",
      (a.GetEnd() == b.record_start, b.GetEnd() == c.record_start), (True, True))
check("no clip overlaps another", no_overlaps(dest), True)
check("nothing was appended and no track was added",
      (project.media_pool.append_calls, dest.GetTrackCount("video")), ([], 2))
check("its Fusion comp is still there", b.fusion_comps, 1)
check_true("the log says what was shifted",
           "after shifting later clips 60f right" in log
           and "60f in total" in log)
log2 = run_update(mod, source_selection_mode="Recorded")
check_true("an immediate re-run has nothing to do", "Nothing to do" in log2)

# -- the first clip's head grows: it must not start before the timeline -------
res, project, dest, src = build_world(
    {"shot_a": [(80, 200)], "shot_b": [(500, 600)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501)])
Item.timeline = dest
first, second = dest.tracks[1]
mod = load(res)
run_update(mod)
check("the first clip grows its head and still starts the timeline",
      (first.record_start, first.source_start), (86400, 80))
check("the next clip moved right to make the room", second.record_start,
      86501 + 20)

# -- two clips grow in one run: the second sees the first one's shift ---------
res, project, dest, src = build_world(
    {"shot_a": [(100, 230)], "shot_b": [(470, 600)], "shot_c": [(700, 800)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501),
     make_dest("shot_c", (700, 800), 86602)])
Item.timeline = dest
a, b, c = dest.tracks[1]
mod = load(res)
run_update(mod)
check("both grew", ((a.source_start, a.source_end), (b.source_start, b.source_end)),
      ((100, 230), (470, 600)))
check("in order, gapless, nothing overlapping",
      (a.record_start, a.GetEnd() == b.record_start, b.GetEnd() == c.record_start,
       no_overlaps(dest)), (86400, True, True, True))

# -- the other choice still moves the clip up a track -------------------------
res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(480, 640)], "shot_c": [(700, 800)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501),
     make_dest("shot_c", (700, 800), 86602)])
Item.timeline = dest
a, b, c = dest.tracks[1]
mod = load(res)
run_update(mod, make_room="lift")
check("with 'move up a track' nothing is shifted",
      (b.track, c.record_start, getattr(dest, "move_calls", 0)), (2, 86602, 0))

# -- a timeline with a transition on it is not shifted; the clip is lifted ----
res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(480, 640)], "shot_c": [(700, 800)]},
    [make_dest("shot_a", (100, 200), 86400),
     make_dest("shot_b", (500, 600), 86501),
     make_dest("shot_c", (700, 800), 86602)])
Item.timeline = dest
a, b, c = dest.tracks[1]
_listing = dest.GetItemListInTrack
_dissolve = types.SimpleNamespace(
    GetType=lambda: "transition", GetStart=lambda: 86700,
    GetDuration=lambda: 20, GetMediaPoolItem=lambda: None,
    GetName=lambda: "Cross Dissolve")
dest.GetItemListInTrack = lambda kind, index: (
    _listing(kind, index) + ([_dissolve]
                             if (kind, index) == ("video", 1) else []))
mod = load(res)
log = run_update(mod)
check_true("transitions on the timeline stop the shift",
           "not shifting clips around them" in log)
check("and nothing was moved along the track", c.record_start, 86602)

del Timeline.MoveItems
for _name in LIFT_API:
    delattr(Item, _name)
del Item.timeline


# ---------------------------------------------------------------------------
# Clips stacked exactly above a shot follow it
# ---------------------------------------------------------------------------
#
# The user duplicates a shot to the track above and conforms it to the
# published plate: different media, same record in and out. It is in no source
# timeline, so without this it was reported as no longer used.

print("\n== clips stacked above a shot ==")

for _name, _fn in LIFT_API.items():
    setattr(Item, _name, _fn)
Timeline.MoveItems = _move_items


def stacked_world(source_ranges, plate_src=(1000, 1100), plate_end=5000):
    res, project, dest, src = build_world(
        source_ranges,
        [make_dest("shot_a", (100, 200), 86400),
         make_dest("shot_b", (500, 600), 86501),
         make_dest("shot_c", (700, 800), 86602),
         make_dest("plate_b", plate_src, 86501, track=2)])
    Item.timeline = dest
    plate = dest.tracks[2][0]
    plate.mpi._end = plate_end
    return res, project, dest, plate


SAME = {"shot_a": [(100, 200)], "shot_b": [(500, 600)], "shot_c": [(700, 800)]}
GROWN = {"shot_a": [(100, 200)], "shot_b": [(480, 640)], "shot_c": [(700, 800)]}

# -- nothing changed: the plate is not flagged ---------------------------------
res, project, dest, plate = stacked_world(SAME)
log = run_update(load(res))
check_true("a clip exactly above a shot is reported as stacked",
           "stacked        1" in log)
check_true("it is not reported as unused", "- unused" not in log)
check("and gets no marker", update_markers(plate), [])
check_true("so a matching timeline still has nothing to do", "Nothing to do" in log)

# -- with the option off it is flagged, as before ------------------------------
res, project, dest, plate = stacked_world(SAME)
log = run_update(load(res), sync_stacked=False)
check("with the option off it is marked no longer used",
      [m["color"] for m in update_markers(plate)], ["Rose"])

# -- a stale 'no longer used' marker from an earlier run is taken off again ----
res, project, dest, plate = stacked_world(SAME)
mod = load(res)
run_update(mod, sync_stacked=False)
run_update(mod, source_selection_mode="Recorded")
check("the stale marker is removed once the clip is recognised as stacked",
      update_markers(plate), [])

# -- the shot grows; later clips shift; the plate grows with it ----------------
res, project, dest, plate = stacked_world(GROWN)
a, b, c = dest.tracks[1]
log = run_update(load(res))
check("the shot grew in place", (b.record_start, b.source_start, b.source_end),
      (86501, 480, 640))
check("the plate grew by the same frames at each end",
      (plate.source_start, plate.source_end), (980, 1140))
check("and still sits exactly above its shot",
      (plate.track, plate.record_start, plate.GetEnd()),
      (2, b.record_start, b.GetEnd()))
check("the next shot moved right to make the room", c.record_start, 86602 + 60)
check("no clip overlaps another", no_overlaps(dest), True)
marks = update_markers(plate)
check("the plate is marked as following its shot",
      [m["color"] for m in marks], ["Lavender"])
check_true("and its note says by how much",
           "head +20f, tail +40f" in marks[0]["note"])
check_true("it is not called short", "SHORT" not in marks[0]["name"])

# -- the plate has too few frames: as far as it goes, still in sync -----------
# Plate media runs 990..1110 only: 10 spare frames at each end.
res, project, dest, plate = stacked_world(GROWN, plate_src=(1000, 1100),
                                          plate_end=1110)
plate.GetLeftOffset = lambda: float(plate.source_start - 990)
_plain_set_left = Item.SetLeftOffset
plate.SetLeftOffset = lambda off, *a: _plain_set_left(plate, off + 990, *a)
a, b, c = dest.tracks[1]
mod = load(res)
log = run_update(mod)
check("the shot still gets its full range", (b.source_start, b.source_end),
      (480, 640))
check("the plate takes every frame it has",
      (plate.source_start, plate.source_end), (990, 1110))
check("it is shorter than the shot now",
      (plate.record_start - b.record_start, b.GetEnd() - plate.GetEnd()),
      (10, 30))
# Sync: plate frame 1000 was over shot frame 500 before, and must still be.
check("but the frames it had are still over the same shot frames",
      (plate.record_start + (1000 - plate.source_start))
      - (b.record_start + (500 - b.source_start)), 0)
marks = update_markers(plate)
check_true("it is marked short", "SHORT" in marks[0]["name"]
           and "10f at the head and 30f at the tail" in marks[0]["note"])
check_true("the log counts it", "ended up SHORTER" in log)

# A later run still knows the short plate belongs to the shot.
log2 = run_update(mod, source_selection_mode="Recorded")
check_true("a short plate is still recognised on the next run",
           "stacked        1" in log2 and "- unused" not in log2)
check_true("and there is nothing to do", "Nothing to do" in log2)

# -- the shot shrinks: the plate shrinks with it and the gap stays -------------
res, project, dest, plate = stacked_world(
    {"shot_a": [(100, 200)], "shot_b": [(520, 570)], "shot_c": [(700, 800)]})
a, b, c = dest.tracks[1]
run_update(load(res))
check("the shot was shortened at both ends", (b.source_start, b.source_end),
      (520, 570))
check("the plate was shortened the same way",
      (plate.source_start, plate.source_end, plate.record_start, plate.GetEnd()),
      (1020, 1070, b.record_start, b.GetEnd()))
check("the shots either side did not move - the gaps stay",
      (a.record_start, c.record_start, b.record_start - a.GetEnd(),
       c.record_start - b.GetEnd()), (86400, 86602, 20, 30))

# -- moving the shot up a track also lifts its plate above it ----------------
res, project, dest, plate = stacked_world(GROWN)
a, b, c = dest.tracks[1]
mod = load(res)
run_update(mod, make_room="lift")
check("with 'move up a track' the shot goes above its plate's old track", b.track, 3)
check("and the plate lifts above it and grows in sync",
      (plate.track, plate.source_start, plate.source_end, plate.record_start),
      (4, 980, 1140, b.record_start))
check_true("so an immediate re-run still sees the plate as stacked",
           "Nothing to do" in run_update(mod, source_selection_mode="Recorded"))

del Timeline.MoveItems
for _name in LIFT_API:
    delattr(Item, _name)
del Item.timeline


# ---------------------------------------------------------------------------
# 3.0: GetSourceEndFrame convention change, and retries orphaning audio
# ---------------------------------------------------------------------------
#
# On 21.2.0.6 a clip AppendToTimeline places from endFrame=E reports
# GetSourceEndFrame() == E - 1 (inclusive); 21.0.4.5 reported E. The slip check
# used to compare that against E, so every clip on 21.2 was retried and widened.

print("\n== 3.0 slip check on the 21.2 GetSourceEndFrame convention ==")


def create_once(res, project):
    mod = load(res)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mod.run_workflow(
            dst_timeline_name="Conv_Check", selection_method="Current Selection",
            sorting_method="Source Name", connection_threshold=25,
            allow_disabled_clips=False, video_only=True, mark_duplicates=False,
            mark_retimed_clips=False, use_xml_retime=False,
            import_clip_names=False, preserve_track_layout=False,
            merge_by_source_file=True)
    return mod, buf.getvalue(), project.timelines[-1]


res, project, dest, src = build_world(
    {"shot_a": [(100, 200)], "shot_b": [(300, 380)]}, [])
_append = MediaPool.AppendToTimeline


def _append_inclusive(self, clip_infos):
    placed = _append(self, clip_infos)
    for item in placed:
        item.reported_end = item.source_end     # 21.2: inclusive last frame
    return placed


MediaPool.AppendToTimeline = _append_inclusive
try:
    _mod, log, built = create_once(res, project)
finally:
    MediaPool.AppendToTimeline = _append
check("one append per clip, no slip retries",
      len(project.media_pool.append_calls), 2)
check("each clip covers exactly its range",
      sorted((i.source_start, i.source_end) for i in built.all_items()),
      [(100, 200), (300, 380)])
check_true("nothing is reported as widened", "widened" not in log)

# A SOURCE clip that was itself placed by AppendToTimeline can echo back the
# exclusive end (21.2.0.6 does so when a recordFrame was given). Create must read
# it as the frames it covers, not one more.
res, project, dest, src = build_world({"shot_a": [(100, 199)]}, [])
src.tracks[1][0].reported_end = 200
_mod, log, built = create_once(res, project)
check("an exclusive-end source clip is read as the frames it covers",
      [(i.source_start, i.source_end) for i in built.all_items()], [(100, 199)])

# A retry must take the clip's linked audio with it.
res, project, dest, src = build_world({"shot_a": [(100, 200)]}, [])
deleted_batches = []


def _append_slipping(self, clip_infos):
    placed = _append(self, clip_infos)
    for item in placed:
        # Every append lands one frame late, so the compensated retry is exact.
        item.source_start += 1
        item.source_end += 1
        item.reported_end += 1
        item.linked = 1
    return placed


_delete = Timeline.DeleteClips


def _delete_spy(self, items, ripple=False):
    deleted_batches.append(len(items))
    return _delete(self, items, ripple)


MediaPool.AppendToTimeline = _append_slipping
Timeline.DeleteClips = _delete_spy
try:
    _mod, log, built = create_once(res, project)
finally:
    MediaPool.AppendToTimeline = _append
    Timeline.DeleteClips = _delete
check("the slipped clip was retried", len(project.media_pool.append_calls), 2)
check("the retry deleted the video AND its linked audio", deleted_batches, [2])


# ---------------------------------------------------------------------------
# 3.1: transition handles are part of a shot's range
# ---------------------------------------------------------------------------

print("\n== 3.1 transition handles ==")


class TransitionItem:
    """Stub transition, as 21.2.0.6 lists it among a track's items."""

    def __init__(self, record_start, duration):
        self.record_start, self.duration = record_start, duration

    def GetType(self):
        return "transition"

    def GetName(self):
        return "Cross Dissolve"

    def GetStart(self):
        return self.record_start

    def GetDuration(self):
        return self.duration

    def GetEnd(self):
        return self.record_start + self.duration

    def GetMediaPoolItem(self):
        return None


# shot_a 100..199 at record 0..99, shot_b 500..599 at 100..199, and a 20-frame
# centred dissolve over the cut at 100. A reversed shot_c 300..349 at 200..249
# with a 10-frame left-aligned dissolve ending on its in point.
res, project, dest, src = build_world(
    {"shot_a": [(100, 199)], "shot_b": [(500, 599)]}, [])
src.tracks[1].append(TransitionItem(90, 20))
_mod, log, built = create_once(res, project)
ranges = sorted((i.mpi.GetName(), i.source_start, i.source_end)
                for i in built.all_items())
check("the outgoing shot gains the dissolve's tail half, the incoming its head",
      ranges, [("shot_a", 100, 209), ("shot_b", 490, 599)])
check_true("the log reports the handles", "TRANSITION HANDLES" in log)
check_true("the transition itself is not treated as a clip",
           "Could not retrieve media item for clip: Cross Dissolve" not in log)

# Handles past the start of the media are clamped and the log says so.
res, project, dest, src = build_world({"shot_a": [(5, 99)]}, [])
src.tracks[1].append(TransitionItem(-10, 20))
_mod, log, built = create_once(res, project)
check("a head handle past frame 0 is clamped",
      [(i.source_start, i.source_end) for i in built.all_items()], [(0, 99)])
check_true("and reported as short", "clamped at the media's edge" in log)


# ---------------------------------------------------------------------------
# 3.4: fixes and new conform features
# ---------------------------------------------------------------------------

print("\n== 3.4 fixes and features ==")

# -- 1. _accepted_for inclusive/exclusive boundary on new shots ----------------
res, project, dest, src = build_world(
    {"shot_a": [(100, 199)], "shot_b": [(300, 399)]},
    [make_dest("shot_a", (100, 199), 86400)])
mod = load(res)
run_update(mod)
placed_new = [i for i in dest.all_items() if i.mpi.GetName() == "shot_b"][0]
check("exact exclusive-end placement does not write a spurious accepted range",
      mod.read_accepted_range(mod.normalised_markers(placed_new)),
      (None, None))

# -- 2. widening recordFrame shifts left when head is widened ------------------
res, project, dest, src = build_world({}, [])
mod = load(res)
slip_mpi = MPI("shot_slip", "mid_slip", "/vol/slip.mov")
slip_ci = mod.ClipInfo(media_pool_item=slip_mpi, start_frame=100, end_frame=199)
_orig_append_ref = MediaPool.AppendToTimeline
_append_attempt = [0]


def _slipping_append(self, clip_infos):
    _append_attempt[0] += 1
    if _append_attempt[0] == 1:
        # First placement slips head +1 -> triggers retry
        info = dict(clip_infos[0])
        self.append_calls.append(dict(info))
        item = Item(info["mediaPoolItem"], info["startFrame"] + 1,
                    info["endFrame"] - 1, info.get("recordFrame", 90000),
                    info.get("trackIndex", 1), reported_end=info["endFrame"])
        self.project.current.tracks.setdefault(item.track, []).append(item)
        return [item]
    if _append_attempt[0] == 2:
        # Retry still slips head +1 (past MAX_RETRIES -> triggers widening)
        info = dict(clip_infos[0])
        self.append_calls.append(dict(info))
        item = Item(info["mediaPoolItem"], 101, 199,
                    info.get("recordFrame", 90000),
                    info.get("trackIndex", 1), reported_end=200)
        self.project.current.tracks.setdefault(item.track, []).append(item)
        return [item]
    return _orig_append_ref(self, clip_infos)


MediaPool.AppendToTimeline = _slipping_append
try:
    w_item, w_status, _ws, _we = mod.append_clip_with_slip_compensation(
        project.media_pool, dest, slip_ci, video_only=True,
        track_index=1, record_frame=90000, allow_widening=True)
finally:
    MediaPool.AppendToTimeline = _orig_append_ref

wide_call = project.media_pool.append_calls[-1]
check("widening prepend shifts recordFrame earlier by widened head frames",
      (w_status, wide_call["startFrame"], wide_call.get("recordFrame")),
      ("widened", 99, 89999))

# -- 3. preserve_track_layout multi-timeline and disjoint ranges ---------------
res, project, dest, src1 = build_world({}, [])
Item._seq = 0
m_x = MPI("shot_x", "mid_x", "/vol/x.mov")
m_y = MPI("shot_y", "mid_y", "/vol/y.mov")
m_z = MPI("shot_z", "mid_z", "/vol/z.mov")
tl1 = Timeline("TL_One", "tl:one", {
    1: [Item(m_x, 10, 50, 86400), Item(m_x, 200, 240, 86500)],
    2: [Item(m_y, 30, 70, 86420)],
}, start_frame=86400, mpi=MPI("TL_One", "mid_tl1", "", clip_type="Timeline"))
tl1.mpi.timeline = tl1
tl2 = Timeline("TL_Two", "tl:two", {
    1: [Item(m_z, 40, 99, 86400)],
}, start_frame=86400, mpi=MPI("TL_Two", "mid_tl2", "", clip_type="Timeline"))
tl2.mpi.timeline = tl2
project.timelines.extend([tl1, tl2])
project.media_pool.selection = [tl1.mpi, tl2.mpi]
mod = load(res)
with contextlib.redirect_stdout(io.StringIO()):
    mod.run_workflow(
        dst_timeline_name="MultiLayout", selection_method="Current Selection",
        sorting_method="None", connection_threshold=25,
        allow_disabled_clips=False, video_only=True, mark_duplicates=False,
        mark_retimed_clips=False, use_xml_retime=False,
        import_clip_names=False, preserve_track_layout=True,
        merge_by_source_file=True)
built_layout = project.timelines[-1]
x_clips = sorted((i.source_start, i.source_end, i.record_start, i.track)
                 for i in built_layout.all_items() if i.mpi is m_x)
y_clip = [i for i in built_layout.all_items() if i.mpi is m_y][0]
z_clip = [i for i in built_layout.all_items() if i.mpi is m_z][0]
check("preserve_track_layout keeps disjoint ranges separate on V1",
      x_clips, [(10, 50, 86400, 1), (200, 240, 86500, 1)])
check("preserve_track_layout keeps V2 overlay track",
      (y_clip.track, y_clip.record_start), (2, 86420))
check("second source timeline starts strictly after first block + gap",
      z_clip.record_start >= 86541 + mod.INTER_TIMELINE_GAP, True)
check("no overlaps in multi-timeline preserve layout",
      no_overlaps(built_layout), True)

# -- 4. adjacent lifts allocate V2 then V3 without collisions ------------------
for _name, _fn in LIFT_API.items():
    setattr(Item, _name, _fn)
try:
    res, project, dest, src = build_world(
        {"shot_a": [(80, 220)], "shot_b": [(500, 640)], "shot_c": [(700, 800)]},
        [make_dest("shot_a", (100, 200), 86400),
         make_dest("shot_b", (500, 600), 86501),
         make_dest("shot_c", (700, 800), 86602)])
    Item.timeline = dest
    a, b, _c = dest.tracks[1]
    mod = load(res)
    run_update(mod, make_room="lift")
    check("adjacent boxed-in clips lift to V2 and V3 without colliding",
          (a.track, b.track, no_overlaps(dest)), (2, 3, True))
finally:
    for _name in LIFT_API:
        delattr(Item, _name)
    del Item.timeline

# -- 5. transition items on destination timeline are ignored as unmanaged ------
res, project, dest, src = build_world(
    {"shot_a": [(100, 200)]}, [make_dest("shot_a", (100, 200), 86400)])
dest.tracks[1].append(TransitionItem(86490, 20))
mod = load(res)
_placed_map, _unmanaged = mod.scan_timeline_placements(dest, True)
check("scan_timeline_placements ignores transition items", _unmanaged, [])

# -- 6. disabled track clips skipped unless allow_disabled_clips=True ----------
res, project, dest, src = build_world(
    {"shot_a": [(100, 200)]}, [])
src.tracks[2] = [Item(MPI("shot_b", "mid_b", "/vol/b.mov"), 10, 50, 0, track=2)]
src.tracks_enabled[("video", 1)] = False
mod = load(res)
with contextlib.redirect_stdout(io.StringIO()):
    mod.run_workflow(
        dst_timeline_name="EnabledOnly", selection_method="Current Selection",
        sorting_method="Source Name", connection_threshold=25,
        allow_disabled_clips=False, video_only=True, mark_duplicates=False,
        mark_retimed_clips=False, use_xml_retime=False,
        import_clip_names=False, preserve_track_layout=False,
        merge_by_source_file=True)
check("disabled track skipped when allow_disabled_clips=False",
      [i.mpi.GetName() for i in project.timelines[-1].all_items()], ["shot_b"])
with contextlib.redirect_stdout(io.StringIO()):
    mod.run_workflow(
        dst_timeline_name="WithDisabled", selection_method="Current Selection",
        sorting_method="Source Name", connection_threshold=25,
        allow_disabled_clips=True, video_only=True, mark_duplicates=False,
        mark_retimed_clips=False, use_xml_retime=False,
        import_clip_names=False, preserve_track_layout=False,
        merge_by_source_file=True)
check("disabled track included when allow_disabled_clips=True",
      sorted(i.mpi.GetName() for i in project.timelines[-1].all_items()),
      ["shot_a", "shot_b"])

# -- 7. pull_handles extends merged ranges and clamps to media bounds ----------
res, project, dest, src = build_world({"shot_h": [(5, 99)]}, [])
src.tracks[1][0].mpi._end = 105
mod = load(res)
with contextlib.redirect_stdout(io.StringIO()):
    mod.run_workflow(
        dst_timeline_name="Handles_Test", selection_method="Current Selection",
        sorting_method="Source Name", connection_threshold=25,
        allow_disabled_clips=False, video_only=True, mark_duplicates=False,
        mark_retimed_clips=False, use_xml_retime=False,
        import_clip_names=False, preserve_track_layout=False,
        merge_by_source_file=True, pull_handles=10)
h_item = project.timelines[-1].all_items()[0]
check("pull_handles expands source range and clamps to media bounds",
      (h_item.source_start, h_item.source_end), (0, 105))

# -- 8. grade detection protects graded clips & copies grades on superseded ----
class _LutGraph:
    def GetNumNodes(self):
        return 1

    def GetLUT(self, idx):
        return "show_lut.cube"

    def GetToolsInNode(self, idx):
        return []


res, project, dest, src = build_world(
    {"shot_lut": [(80, 240)], "shot_cdl": [(80, 240)]},
    [make_dest("shot_lut", (100, 200), 86500),
     make_dest("shot_cdl", (100, 200), 87000)])
lut_item = dest.tracks[1][0]
cdl_item = dest.tracks[1][1]
lut_item._node_graph = _LutGraph()
cdl_item._cdl = {"NodeIndex": 1, "Slope": "1.250000 1.000000 1.000000",
                 "Offset": "0.0 0.0 0.0", "Power": "1.0 1.0 1.0",
                 "Saturation": "1.0"}
mod = load(res)
log_prot = run_update(mod, protect_graded_clips=True)
check("LUT and CDL graded clips are both protected on destructive rebuild",
      (lut_item.source_start, cdl_item.source_start,
       update_markers(lut_item)[0]["color"],
       update_markers(cdl_item)[0]["color"]),
      (100, 100, "Fuchsia", "Fuchsia"))
log_unprot = run_update(mod, protect_graded_clips=False)
check("unprotecting rebuilds graded clips with warning",
      "cannot survive" in log_unprot and
      len([i for i in dest.all_items() if i.source_start == 80]) == 2,
      True)

# Boxed-in graded clip (no Fusion comp) supersedes cleanly & calls CopyGrades
res, project, dest, src = build_world(
    {"shot_a": [(80, 240)]},
    [make_dest("shot_a", (100, 200), 86400)])
graded_orig = dest.tracks[1][0]
graded_orig._node_graph = _LutGraph()
mod = load(res)
log_sup = run_update(mod, protect_graded_clips=True)
upd_track_items = dest.tracks.get(2, [])
check("boxed-in graded clip supersedes to update track and copies its grade",
      (len(upd_track_items), len(graded_orig.copied_to),
       upd_track_items[0] is graded_orig.copied_to[0],
       update_markers(graded_orig)[0]["color"]),
      (1, 1, True, "Purple"))

# -- 9. skip_managed skips existing managed timelines in Current Bin Create ----
res, project, dest, src = build_world(
    {"shot_a": [(100, 200)]},
    [make_dest("shot_a", (100, 200), 86400)])
mod_tmp = load(res)
mod_tmp.write_manifest(dest, mod_tmp.build_manifest(
    dest.uid, dest.name, [{"uid": src.uid, "name": src.name}],
    mod_tmp.build_settings_record(
        connection_threshold=25, merge_by_source_file=True, video_only=True,
        allow_disabled_clips=False, use_xml_retime=False,
        import_clip_names=False, mark_duplicates=False,
        mark_retimed_clips=False, preserve_track_layout=False),
    "2026-08-06T10:00:00Z", "3.4"))
dest.tracks[1][0].mpi = MPI("other_shot", "mid_other", "/vol/other.mov")


class _BinFolder:
    def __init__(self, clips):
        self._clips = clips

    def GetClipList(self):
        return list(self._clips)

    def GetSubFolderList(self):
        return []


src_mpi = project.media_pool.selection[0]
project.media_pool.GetCurrentFolder = lambda: _BinFolder([src_mpi, dest.mpi])
mod = load(res)
with contextlib.redirect_stdout(io.StringIO()):
    mod.run_workflow(
        dst_timeline_name="BinNoLoop", selection_method="Current Bin",
        sorting_method="Source Name", connection_threshold=25,
        allow_disabled_clips=False, video_only=True, mark_duplicates=False,
        mark_retimed_clips=False, use_xml_retime=False,
        import_clip_names=False, preserve_track_layout=False,
        merge_by_source_file=True)
check("Current Bin Create skips timelines carrying an All Clips manifest",
      (project.timelines[-1].GetName(),
       [i.mpi.GetName() for i in project.timelines[-1].all_items()]),
      ("BinNoLoop", ["shot_a"]))

# -- 10. 0-arg GetCurrentVersion + LoadVersionByName -------------------------
res, project, dest, src = build_world({"shot_v": [(100, 200)]}, [])
src_item = src.tracks[1][0]
src_item.versions = ["Version 1", "HeroGrade"]
src_item.current_version = "HeroGrade"
# Verify 0-arg enforcement (real Resolve raises if passed an arg):
src_item.GetCurrentVersion = lambda: {"versionName": "HeroGrade", "versionType": 0}
mod = load(res)
with contextlib.redirect_stdout(io.StringIO()):
    mod.run_workflow(
        dst_timeline_name="Versions_Test", selection_method="Current Selection",
        sorting_method="Source Name", connection_threshold=25,
        allow_disabled_clips=False, video_only=True, mark_duplicates=False,
        mark_retimed_clips=False, use_xml_retime=False,
        import_clip_names=True, preserve_track_layout=False,
        merge_by_source_file=True)
v_placed = project.timelines[-1].all_items()[0]
check("colour versions imported and activated via 0-arg GetCurrentVersion + LoadVersionByName",
      (v_placed.versions, v_placed.current_version),
      (["Version 1", "HeroGrade"], "HeroGrade"))

# -- 11. non-current GetIsTrackEnabled returns False (Resolve 21.2.0.6 bug) ----
res, project, dest, src = build_world(
    {"shot_a": [(80, 220)]},
    [make_dest("shot_a", (100, 200), 86500)])
src.tracks[2] = [Item(MPI("shot_dis", "mid_dis", "/vol/dis.mov"), 10, 50, 0, track=2)]
src.tracks_enabled[("video", 1)] = True
src.tracks_enabled[("video", 2)] = False


def _resolve212_track_enabled(track_type, index):
    # Mimics Resolve 21.2.0.6: False whenever `src` is not active in `project`.
    if project.GetCurrentTimeline() is not src:
        return False
    return src.tracks_enabled.get((track_type, index), True)


src.GetIsTrackEnabled = _resolve212_track_enabled
mod = load(res)
run_update(mod)
check("non-current source timeline enabled tracks read & disabled skipped",
      ([(i.mpi.GetName(), i.source_start, i.source_end) for i in dest.all_items()],
       project.GetCurrentTimeline() is dest),
      ([("shot_a", 80, 220)], True))

# If SetCurrentTimeline refuses, fallback assumes tracks enabled instead of dropping all.
project.current = dest
project.SetCurrentTimeline = lambda _tl: False
with contextlib.redirect_stdout(io.StringIO()):
    fallback_cis, _bm, _dc = mod.collect_desired_clips(
        [("SRC_01", src)],
        connection_threshold=25, allow_disabled_clips=False,
        mark_duplicates=False, mark_retimed_clips=False,
        use_xml_retime=False, import_clip_names=False,
        preserve_track_layout=False, merge_by_source_file=True,
        sorting_method="Source Name", project=project)
check("SetCurrentTimeline failure does not drop clips via false-disabled check",
      sorted(ci.media_pool_item.GetName() for ci in fallback_cis),
      ["shot_a", "shot_dis"])


# ---------------------------------------------------------------------------

print("")
if fails:
    print(f"RESULT: FAIL ({len(fails)} failed)")
    for f in fails:
        print(f"  - {f}")
    sys.exit(1)
print("RESULT: PASS")
sys.exit(0)
