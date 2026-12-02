"""
Live capability probes for Shot Numbering v2.0 Media Pool duplication & swap
on DaVinci Resolve (21.2+).

    RCT_LIVE_WRITE=1 py -3.12 -u tests/live_shot_numbering_dup_probe.py

Works in a throwaway project: saves the open project, creates RCT_SHOTDUP_<pid>,
generates small test media with ffmpeg (a 25fps ProRes clip with stereo audio
and Start TC 01:00:00:00, plus a 10-frame PNG sequence), runs all Media Pool
duplication and Take Selector swap probes, reloads your home project, and
deletes the throwaway project + temp files.

Nothing is asserted — every line is a measured answer for the implementation.

Exit codes: 0 ran, 1 harness error, 2 skipped.
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback

SKIP = 2
if os.environ.get("RCT_LIVE_WRITE") != "1":
    print("SKIPPED: set RCT_LIVE_WRITE=1 to run (saves the open project, works")
    print("  in a throwaway project, then reloads yours).")
    sys.exit(SKIP)

if not shutil.which("ffmpeg"):
    print("SKIPPED: ffmpeg is needed on PATH to generate test media.")
    sys.exit(SKIP)

api = os.environ.get(
    "RESOLVE_SCRIPT_API",
    r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting",
)
sys.path.append(os.path.join(api, "Modules"))
os.environ.setdefault(
    "RESOLVE_SCRIPT_LIB",
    r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll",
)

import DaVinciResolveScript as dvr  # noqa: E402

resolve = dvr.scriptapp("Resolve")
if resolve is None:
    print("SKIPPED: Resolve is not running, or external scripting is disabled.")
    sys.exit(SKIP)

pm = resolve.GetProjectManager()
home = pm.GetCurrentProject()
if not callable(getattr(home, "GetName", None)):
    print("SKIPPED: no project is open in Resolve.")
    sys.exit(SKIP)
home_name = home.GetName()
print(f"  Resolve {resolve.GetVersionString()}  home project {home_name!r}",
      flush=True)

pid = os.getpid()
scratch_name = f"RCT_SHOTDUP_{pid}"


def note(key, answer, detail=""):
    print(f"  {key:<38} {answer}" + (f"   {detail}" if detail else ""),
          flush=True)


def call(obj, name, *args, **kw):
    fn = getattr(obj, name, None)
    if not callable(fn):
        return "<absent>"
    try:
        return fn(*args, **kw)
    except Exception as exc:  # noqa: BLE001
        return f"<raised {exc}>"


def snap(item):
    if item is None:
        return None
    return {
        "start": call(item, "GetStart"),
        "end": call(item, "GetEnd"),
        "dur": call(item, "GetDuration"),
        "src": (call(item, "GetSourceStartFrame"),
                call(item, "GetSourceEndFrame")),
        "L": call(item, "GetLeftOffset"),
        "R": call(item, "GetRightOffset"),
        "mpi_uid": call(call(item, "GetMediaPoolItem"), "GetUniqueId")
        if call(item, "GetMediaPoolItem") else None,
        "name": call(item, "GetName"),
    }


def fmt(s):
    if s is None:
        return "None"
    return (f"rec {s['start']}-{s['end']} dur {s['dur']} "
            f"src {s['src'][0]}-{s['src'][1]} L{s['L']} R{s['R']} "
            f"mpi={s['mpi_uid']} name={s['name']!r}")


def lut_hash(item, tag):
    path = os.path.join(tempfile.gettempdir(), f"rct_dup_{pid}_{tag}.cube")
    try:
        if not item.ExportLUT(resolve.EXPORT_LUT_17PTCUBE, path):
            return None
        with open(path, "rb") as fh:
            body = b"".join(l for l in fh.read().splitlines(True)
                            if l[:1].isdigit() or l[:1] in (b"-", b"."))
        return hashlib.md5(body).hexdigest()[:10]
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


GRADE = {"NodeIndex": "1", "Slope": "1.4 0.8 0.9", "Offset": "0.02 0 -0.02",
         "Power": "1.1 1 0.9", "Saturation": "0.6"}
GRADE2 = {"NodeIndex": "1", "Slope": "0.7 1.2 1.1", "Offset": "-0.02 0.01 0",
          "Power": "1.0 1.0 1.0", "Saturation": "0.2"}

work = tempfile.mkdtemp(prefix="rct_shotdup_")
mov_path = os.path.join(work, "shot_tc.mov")
seq_dir = os.path.join(work, "seq")
os.makedirs(seq_dir, exist_ok=True)

# 150 frames @ 25fps (6s) ProRes 422 Proxy + stereo sine audio + Start TC 01:00:00:00
subprocess.run([
    "ffmpeg", "-loglevel", "error", "-y",
    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=6",
    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
    "-c:v", "prores_ks", "-profile:v", "0",
    "-c:a", "pcm_s16le", "-ac", "2",
    "-timecode", "01:00:00:00",
    mov_path,
], check=True)

# 10-frame PNG sequence: seq_1001.png .. seq_1010.png
subprocess.run([
    "ffmpeg", "-loglevel", "error", "-y",
    "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=0.4",
    "-start_number", "1001",
    os.path.join(seq_dir, "seq_%04d.png"),
], check=True)

ran = False
project = None
try:
    pm.SaveProject()
    if scratch_name in (pm.GetProjectListInCurrentFolder() or []):
        pm.DeleteProject(scratch_name)
    project = pm.CreateProject(scratch_name)
    if project is None:
        print("SKIPPED: could not create the throwaway project.")
        sys.exit(SKIP)
    project.SetSetting("timelineFrameRate", "25")
    pool = project.GetMediaPool()
    ms = resolve.GetMediaStorage()
    root = pool.GetRootFolder()

    # ====================================================================
    # Part 1: Media Pool Duplication Probes
    # ====================================================================
    print("\n  -- Part 1: Media Pool Duplication --", flush=True)
    orig_bin = pool.AddSubFolder(root, "OrigBin")
    set_folder_ok = pool.SetCurrentFolder(orig_bin)
    note("OrigBin created & set", f"orig_bin={orig_bin is not None} set_ok={set_folder_ok}")

    def import_clip(fp):
        res = pool.ImportMedia([{"FilePath": fp}]) or []
        if res:
            return res, "dict"
        res2 = pool.ImportMedia([fp]) or []
        if res2:
            return res2, "str"
        return [], "none"

    imported_dict = pool.ImportMedia([{"FilePath": mov_path}]) or []
    imported_str = []
    if not imported_dict:
        imported_str = pool.ImportMedia([mov_path]) or []
    note("Initial ImportMedia(dict) vs (str)",
         f"dict_cnt={len(imported_dict)} str_cnt={len(imported_str)}")
    imported = imported_dict or imported_str
    if not imported:
        raise RuntimeError(f"Initial ImportMedia returned nothing for {mov_path}")
    orig_mpi = imported[0]
    orig_uid = orig_mpi.GetUniqueId()
    frames = int(orig_mpi.GetClipProperty("Frames") or 0)
    note("Orig clip", f"uid={orig_uid} frames={frames} StartTC={orig_mpi.GetClipProperty('Start TC')!r}")
    note("Orig File Path", orig_mpi.GetClipProperty("File Path"))
    note("Orig File Name", orig_mpi.GetClipProperty("File Name"))
    note("Orig Type", orig_mpi.GetClipProperty("Type"))

    # Probe A: ImportMedia in SAME bin (dict form + string form)
    r_same_dict = pool.ImportMedia([{"FilePath": mov_path}]) or []
    same_dict_uids = [c.GetUniqueId() for c in r_same_dict]
    note("Probe A1 ImportMedia(dict) same bin",
         f"count={len(r_same_dict)} uids={same_dict_uids} distinct={any(u != orig_uid for u in same_dict_uids)}")

    r_same_str = pool.ImportMedia([mov_path]) or []
    same_str_uids = [c.GetUniqueId() for c in r_same_str]
    note("Probe A2 ImportMedia(str) same bin",
         f"count={len(r_same_str)} uids={same_str_uids} distinct={any(u != orig_uid for u in same_str_uids)}")

    # Probe B: MediaStorage.AddItemListToMediaPool in SAME bin
    r_ms_same = ms.AddItemListToMediaPool([{"media": mov_path}]) or []
    ms_same_uids = [c.GetUniqueId() for c in r_ms_same]
    note("Probe B AddItemList same bin",
         f"count={len(r_ms_same)} uids={ms_same_uids} distinct={any(u != orig_uid for u in ms_same_uids)}")

    # Probe C: Subfolder 'Shot Duplicates' (copy #1 and copy #2)
    dup_bin = pool.AddSubFolder(orig_bin, "Shot Duplicates")
    pool.SetCurrentFolder(dup_bin)
    c1, c1_mode = import_clip(mov_path)
    c1_uids = [c.GetUniqueId() for c in c1]
    note("Probe C1 ImportMedia into Shot Duplicates",
         f"mode={c1_mode} count={len(c1)} uids={c1_uids} distinct={any(u != orig_uid for u in c1_uids)}")

    c2, c2_mode = import_clip(mov_path)
    c2_uids = [c.GetUniqueId() for c in c2]
    known = {orig_uid, *c1_uids}
    note("Probe C2 2nd ImportMedia in same subfolder",
         f"mode={c2_mode} count={len(c2)} uids={c2_uids} distinct={any(u not in known for u in c2_uids)}")

    # Probe D: MoveClips back into OrigBin (and verify 2nd move + cleanup of empty staging bin)
    dup_mpi_1 = c1[0] if c1 else None
    if dup_mpi_1 and dup_mpi_1.GetUniqueId() != orig_uid:
        before_cnt = len(orig_bin.GetClipList() or [])
        mv_ok = pool.MoveClips([dup_mpi_1], orig_bin)
        after_list = orig_bin.GetClipList() or []
        after_uids = [c.GetUniqueId() for c in after_list]
        note("Probe D MoveClips to OrigBin",
             f"ok={mv_ok} orig_bin clips {before_cnt}->{len(after_list)} "
             f"dup_uid_present={dup_mpi_1.GetUniqueId() in after_uids} "
             f"dup_parent={call(call(dup_mpi_1, 'GetParentFolder'), 'GetName')}")
        # Probe D2: Reuse the now-empty Shot Duplicates bin for a 2nd duplicate, move it too, then delete empty bin
        pool.SetCurrentFolder(dup_bin)
        c3, c3_mode = import_clip(mov_path)
        c3_uid = c3[0].GetUniqueId() if c3 else None
        mv2_ok = pool.MoveClips(c3, orig_bin) if (c3 and c3_uid not in {orig_uid, dup_mpi_1.GetUniqueId()}) else False
        del_sub_ok = pool.DeleteFolders([dup_bin])
        note("Probe D2 reuse+MoveClips+DeleteFolders",
             f"c3_distinct={c3_uid not in {orig_uid, dup_mpi_1.GetUniqueId()}} "
             f"mv2_ok={mv2_ok} orig_bin_clips={len(orig_bin.GetClipList() or [])} "
             f"del_empty_bin={del_sub_ok}")
    else:
        note("Probe D MoveClips", "skipped (no distinct subfolder duplicate)")

    # Make sure we have at least 5 distinct duplicate MPIs for later tests
    dup_pool = []
    for candidate in (r_same_dict + r_same_str + r_ms_same + c1 + c2):
        if candidate and candidate.GetUniqueId() != orig_uid and all(
            candidate.GetUniqueId() != d.GetUniqueId() for d in dup_pool
        ):
            dup_pool.append(candidate)
    # Create extra via numbered subfolders if needed
    idx_sub = 2
    while len(dup_pool) < 5:
        sb = pool.AddSubFolder(orig_bin, f"Shot Duplicates {idx_sub}")
        idx_sub += 1
        pool.SetCurrentFolder(sb)
        got, _ = import_clip(mov_path)
        if not got or got[0].GetUniqueId() == orig_uid:
            break
        dup_pool.append(got[0])
    note("Available distinct dup_mpis", len(dup_pool))

    # Probe E: Image sequence ImportMedia
    pool.SetCurrentFolder(orig_bin)
    seq_imported = pool.ImportMedia([{"FilePath": os.path.join(seq_dir, "seq_%04d.png"),
                                      "StartIndex": 1001, "EndIndex": 1010}]) or []
    if seq_imported:
        seq_mpi = seq_imported[0]
        seq_fp = seq_mpi.GetClipProperty("File Path")
        seq_fn = seq_mpi.GetClipProperty("File Name")
        note("Probe E seq File Path", repr(seq_fp))
        note("Probe E seq File Name", repr(seq_fn))
        m = re.match(r"^(.*)\[(\d+)-(\d+)\](.*)$", seq_fp or "")
        if m:
            pre, s_str, e_str, post = m.groups()
            pad = max(len(s_str), len(e_str))
            pat = f"{pre}%0{pad}d{post}"
            seq_sub = pool.AddSubFolder(orig_bin, "SeqDup")
            pool.SetCurrentFolder(seq_sub)
            seq_dup = pool.ImportMedia([{"FilePath": pat,
                                         "StartIndex": int(s_str),
                                         "EndIndex": int(e_str)}]) or []
            note("Probe E seq duplicate",
                 f"pat={pat!r} count={len(seq_dup)} "
                 f"distinct={bool(seq_dup and seq_dup[0].GetUniqueId() != seq_mpi.GetUniqueId())}")
        else:
            note("Probe E seq pattern parse", "File Path did not contain [start-end]")
    else:
        note("Probe E seq import", "FAILED initial import")

    # Probe F: Metadata / SetMetadata / SetName independence
    if dup_pool:
        d0 = dup_pool[0]
        r_meta_dict = d0.SetMetadata({"Shot": "0020"})
        r_meta_orig = orig_mpi.SetMetadata({"Shot": "0010"})
        note("Probe F SetMetadata(dict)",
             f"orig_ok={r_meta_orig} dup_ok={r_meta_dict} "
             f"orig={orig_mpi.GetMetadata('Shot')!r} dup={d0.GetMetadata('Shot')!r}")
        r_meta_2arg = d0.SetMetadata("Shot", "0021")
        note("Probe F SetMetadata(2-arg)",
             f"ok={r_meta_2arg} dup={d0.GetMetadata('Shot')!r} orig={orig_mpi.GetMetadata('Shot')!r}")
        note("Probe F GetMetadata(0-arg) type", type(orig_mpi.GetMetadata()).__name__)
        r_name = d0.SetName("DUP_NAME_TEST")
        note("Probe F SetName",
             f"ok={r_name} dup={d0.GetName()!r} orig={orig_mpi.GetName()!r}")

    # ====================================================================
    # Part 2: Take Selector Swap Probes
    # ====================================================================
    print("\n  -- Part 2: Take Selector Swap --", flush=True)
    pool.SetCurrentFolder(orig_bin)
    tl = pool.CreateEmptyTimeline("SwapProbeTL")
    project.SetCurrentTimeline(tl)
    T0 = tl.GetStartFrame()
    note("Timeline start frame", T0)

    def place(mpi_obj, s, e_excl, rec, track=1, video_only=True):
        info = {"mediaPoolItem": mpi_obj, "startFrame": s, "endFrame": e_excl,
                "trackIndex": track, "recordFrame": T0 + rec}
        if video_only:
            info["mediaType"] = 1
        got = pool.AppendToTimeline([info]) or []
        vids = [i for i in got if (call(i, "GetTrackTypeAndIndex") or [""])[0] == "video"]
        return vids[0] if vids else (got[0] if got else None)

    # Note: mov has Start TC 01:00:00:00 (90000 frames at 25fps), 150 frames long!
    # Check what AppendToTimeline expects for startFrame/endFrame and what GetSourceStartFrame returns.
    a_probe = place(orig_mpi, 40, 100, 0)
    if a_probe is None:
        a_probe = place(orig_mpi, 90040, 90100, 0)
        note("Append frame space", "TC frames (90040..90100)")
    else:
        note("Append frame space", "0-based offsets (40..100)")

    sa_p = snap(a_probe)
    note("Probe G0 trimmed clip snap", fmt(sa_p))
    # Add take with omitted frames first on a dummy clip to see what GetTakeByIndex(1) and (2) report!
    if len(dup_pool) >= 4:
        a_omit = place(orig_mpi, 40, 100, 200)
        note("G1 before AddTake(omitted)", fmt(snap(a_omit)))
        ok_add = call(a_omit, "AddTake", dup_pool[0])
        note("G1 AddTake(dup) omitted ->", ok_add)
        note("G1 GetTakeByIndex(1)", call(a_omit, "GetTakeByIndex", 1))
        note("G1 GetTakeByIndex(2)", call(a_omit, "GetTakeByIndex", 2))
        call(a_omit, "SelectTakeByIndex", 2)
        call(a_omit, "FinalizeTake")
        note("G1 after FinalizeTake (omitted)", fmt(snap(a_omit)))

        # Candidate 2: startFrame=L, endFrame=L+dur (exclusive) vs L+dur-1 (inclusive)
        a_l_excl = place(orig_mpi, 40, 100, 400)
        s_le = snap(a_l_excl)
        call(a_l_excl, "AddTake", dup_pool[1], int(s_le["L"]), int(s_le["L"] + s_le["dur"]))
        note("G2 Take1 vs Take2 (L, L+dur)",
             f"T1={call(a_l_excl, 'GetTakeByIndex', 1)} | T2={call(a_l_excl, 'GetTakeByIndex', 2)}")
        call(a_l_excl, "SelectTakeByIndex", 2)
        call(a_l_excl, "FinalizeTake")
        note("G2 after FinalizeTake (L, L+dur)", fmt(snap(a_l_excl)))

        a_l_incl = place(orig_mpi, 40, 100, 600)
        s_li = snap(a_l_incl)
        call(a_l_incl, "AddTake", dup_pool[2], int(s_li["L"]), int(s_li["L"] + s_li["dur"] - 1))
        note("G3 Take1 vs Take2 (L, L+dur-1)",
             f"T1={call(a_l_incl, 'GetTakeByIndex', 1)} | T2={call(a_l_incl, 'GetTakeByIndex', 2)}")
        call(a_l_incl, "SelectTakeByIndex", 2)
        call(a_l_incl, "FinalizeTake")
        note("G3 after FinalizeTake (L, L+dur-1)", fmt(snap(a_l_incl)))

        # Candidate 3: GetSourceStartFrame, GetSourceEndFrame (or matching Take1's exact startFrame/endFrame!)
        a_src = place(orig_mpi, 40, 100, 800)
        s_sr = snap(a_src)
        call(a_src, "AddTake", dup_pool[3], int(s_sr["src"][0]), int(s_sr["src"][1]))
        note("G4 Take1 vs Take2 (srcS, srcE)",
             f"T1={call(a_src, 'GetTakeByIndex', 1)} | T2={call(a_src, 'GetTakeByIndex', 2)}")
        call(a_src, "SelectTakeByIndex", 2)
        call(a_src, "FinalizeTake")
        note("G4 after FinalizeTake (srcS, srcE)", fmt(snap(a_src)))

    # Probe G5: Full state preservation test (grades, versions, fusion, transform, color, flags, markers, name)
    a_state = place(orig_mpi, 40, 100, 1000)
    project_page = resolve.GetCurrentPage()
    resolve.OpenPage("color")
    call(a_state, "SetCDL", GRADE)
    call(a_state, "AddVersion", "ExtraVer", 0)
    call(a_state, "LoadVersionByName", "ExtraVer", 0)
    call(a_state, "SetCDL", GRADE2)
    call(a_state, "AddFusionComp")
    call(a_state, "SetProperty", "ZoomX", 1.25)
    call(a_state, "SetProperty", "Pan", 42.0)
    call(a_state, "SetClipColor", "Orange")
    call(a_state, "AddFlag", "Blue")
    call(a_state, "AddMarker", int(snap(a_state)["src"][0]) + 10, "Red", "ExistingMarker", "Keep me", 1)
    call(a_state, "SetName", "CustomBeforeSwap")

    h_before = lut_hash(a_state, "before")
    vers_before = call(a_state, "GetVersionNameList", 0)
    cur_ver_before = call(a_state, "GetCurrentVersion")
    fc_before = call(a_state, "GetFusionCompCount")
    zx_before = call(a_state, "GetProperty", "ZoomX")
    pan_before = call(a_state, "GetProperty", "Pan")
    cc_before = call(a_state, "GetClipColor")
    fl_before = call(a_state, "GetFlagList")
    mk_before = call(a_state, "GetMarkers")
    nm_before = call(a_state, "GetName")
    note("G5 state BEFORE",
         f"lut={h_before} vers={vers_before} curVer={cur_ver_before} fc={fc_before} "
         f"ZoomX={zx_before} Pan={pan_before} color={cc_before} flags={fl_before} "
         f"markers={len(mk_before or {})} name={nm_before!r}")

    # Create a separate duplicate for G5
    sb_g5 = pool.AddSubFolder(orig_bin, "Shot Duplicates G5")
    pool.SetCurrentFolder(sb_g5)
    g5_dups, _ = import_clip(mov_path)
    g5_dup = g5_dups[0] if g5_dups else None

    # Use Take1's own start/end or L..L+dur? Wait: let's add a dummy take? No, just read snap before,
    # Wait: if we call AddTake(g5_dup), Take1 now exists! We can check Take1, or use L / src from above.
    # Let's use L and L+dur (or test matching Take1 by inspecting G1-G4 above - we print both!).
    s_g5 = snap(a_state)
    call(a_state, "AddTake", g5_dup, int(s_g5["L"]), int(s_g5["L"] + s_g5["dur"]))
    t1_g5 = call(a_state, "GetTakeByIndex", 1)
    t2_g5 = call(a_state, "GetTakeByIndex", 2)
    note("G5 Take1 vs Take2", f"T1={t1_g5} | T2={t2_g5}")
    if t1_g5 and t2_g5 and (t1_g5.get("startFrame") != t2_g5.get("startFrame") or t1_g5.get("endFrame") != t2_g5.get("endFrame")):
        # Also test adding a 3rd take matching Take1's exact startFrame/endFrame!
        call(a_state, "DeleteTakeByIndex", 2)
        call(a_state, "AddTake", g5_dup, int(t1_g5["startFrame"]), int(t1_g5["endFrame"]))
        note("G5 adjusted Take2 to match Take1", call(a_state, "GetTakeByIndex", 2))
    call(a_state, "SelectTakeByIndex", 2)
    call(a_state, "FinalizeTake")

    h_after = lut_hash(a_state, "after")
    note("G5 state AFTER",
         f"snap={fmt(snap(a_state))}")
    note("G5 preservation",
         f"same_lut={h_after == h_before} ({h_before}->{h_after}) "
         f"vers={call(a_state, 'GetVersionNameList', 0)} curVer={call(a_state, 'GetCurrentVersion')} "
         f"fc={call(a_state, 'GetFusionCompCount')} "
         f"ZoomX={call(a_state, 'GetProperty', 'ZoomX')} Pan={call(a_state, 'GetProperty', 'Pan')} "
         f"color={call(a_state, 'GetClipColor')} flags={call(a_state, 'GetFlagList')} "
         f"markers={call(a_state, 'GetMarkers')} name={call(a_state, 'GetName')!r}")
    if project_page:
        resolve.OpenPage(project_page)

    # Probe H: Linked audio
    print("\n  -- Probe H: Linked Audio --", flush=True)
    sb_h = pool.AddSubFolder(orig_bin, "Shot Duplicates H")
    pool.SetCurrentFolder(sb_h)
    h_dups, _ = import_clip(mov_path)
    h_dup = h_dups[0] if h_dups else None
    a_av = place(orig_mpi, 40, 100, 1200, video_only=False)
    linked_before = call(a_av, "GetLinkedItems") or []
    aud_before = [i for i in linked_before if (call(i, "GetTrackTypeAndIndex") or [""])[0] == "audio"]
    note("H before", f"v={fmt(snap(a_av))} | aud_count={len(aud_before)} | a0={fmt(snap(aud_before[0])) if aud_before else 'none'}")
    call(a_av, "AddTake", h_dup)
    t1_h = call(a_av, "GetTakeByIndex", 1)
    if t1_h:
        call(a_av, "DeleteTakeByIndex", 2)
        call(a_av, "AddTake", h_dup, int(t1_h["startFrame"]), int(t1_h["endFrame"]))
    call(a_av, "SelectTakeByIndex", 2)
    call(a_av, "FinalizeTake")
    linked_after = call(a_av, "GetLinkedItems") or []
    aud_after = [i for i in linked_after if (call(i, "GetTrackTypeAndIndex") or [""])[0] == "audio"]
    note("H after video swap",
         f"v={fmt(snap(a_av))} | linked={len(linked_after)} aud={len(aud_after)} "
         f"a0={fmt(snap(aud_after[0])) if aud_after else 'none'}")

    # Probe I: Retimes and Freeze Frames
    print("\n  -- Probe I: Retimes & Freeze Frame --", flush=True)
    for label, spd, rec in [("50pct", 50.0, 1400), ("rev-100", -100.0, 1600), ("freeze0", 0.0, 1800)]:
        sb_i = pool.AddSubFolder(orig_bin, f"Shot Duplicates I_{label}")
        pool.SetCurrentFolder(sb_i)
        i_dups, _ = import_clip(mov_path)
        i_dup = i_dups[0] if i_dups else None
        it = place(orig_mpi, 40, 100, rec)
        ok_spd = call(it, "SetSpeed", {"Percentage": spd})
        s_b = snap(it)
        spd_b = call(it, "GetSpeed")
        ok_add = call(it, "AddTake", i_dup)
        t1_i = call(it, "GetTakeByIndex", 1)
        if ok_add and t1_i:
            call(it, "DeleteTakeByIndex", 2)
            call(it, "AddTake", i_dup, int(t1_i["startFrame"]), int(t1_i["endFrame"]))
        ok_sel = call(it, "SelectTakeByIndex", 2)
        ok_fin = call(it, "FinalizeTake")
        s_a = snap(it)
        spd_a = call(it, "GetSpeed")
        note(f"I {label}",
             f"setSpd={ok_spd} add={ok_add} sel={ok_sel} fin={ok_fin} "
             f"spd {spd_b}->{spd_a} "
             f"before=({s_b['dur']},src={s_b['src']}) after=({s_a['dur']},src={s_a['src']},mpi={i_dup is not None and s_a['mpi_uid']==i_dup.GetUniqueId()})")

    # Probe J: Adjacent Transition
    print("\n  -- Probe J: Adjacent Transition --", flush=True)
    sb_j = pool.AddSubFolder(orig_bin, "Shot Duplicates J")
    pool.SetCurrentFolder(sb_j)
    j_dups, _ = import_clip(mov_path)
    j_dup = j_dups[0] if j_dups else None
    j1 = place(orig_mpi, 20, 60, 2000)
    j2 = place(orig_mpi, 40, 90, 2040)
    tr = call(j2, "AddTransition", {
        "category": "simple", "type": "Cross Dissolve",
        "position": "start", "alignment": "center", "duration": 10,
    })
    items_before_j = [call(x, "GetType") for x in (tl.GetItemListInTrack("video", 1) or [])]
    call(j2, "AddTake", j_dup)
    t1_j = call(j2, "GetTakeByIndex", 1)
    if t1_j:
        call(j2, "DeleteTakeByIndex", 2)
        call(j2, "AddTake", j_dup, int(t1_j["startFrame"]), int(t1_j["endFrame"]))
    call(j2, "SelectTakeByIndex", 2)
    call(j2, "FinalizeTake")
    items_after_j = [call(x, "GetType") for x in (tl.GetItemListInTrack("video", 1) or [])]
    note("J transition", f"addTr={tr is not None} types before={items_before_j[-3:]} after={items_after_j[-3:]}")

    # Probe J2: End-aligned transition right before next clip (tr.endFrame == j2b.GetStart())
    sb_j2 = pool.AddSubFolder(orig_bin, "Shot Duplicates J2")
    pool.SetCurrentFolder(sb_j2)
    j2_dups, _ = import_clip(mov_path)
    j2_dup = j2_dups[0] if j2_dups else None
    j2a = place(orig_mpi, 20, 60, 2090)
    j2b = place(orig_mpi, 40, 90, 2130)
    tr2 = call(j2a, "AddTransition", {
        "category": "simple", "type": "Cross Dissolve",
        "position": "end", "alignment": "left", "duration": 10,
    })
    j2_tr_span = [(call(x, "GetStart"), call(x, "GetEnd")) for x in (tl.GetItemListInTrack("video", 1) or [])
                  if call(x, "GetType") == "transition" and call(x, "GetStart") >= 2090]
    j2b_start = call(j2b, "GetStart")
    types_before_j2 = [call(x, "GetType") for x in (tl.GetItemListInTrack("video", 1) or [])][-3:]
    call(j2b, "AddTake", j2_dup)
    t1_j2 = call(j2b, "GetTakeByIndex", 1)
    if t1_j2:
        call(j2b, "DeleteTakeByIndex", 2)
        call(j2b, "AddTake", j2_dup, int(t1_j2["startFrame"]), int(t1_j2["endFrame"]))
    call(j2b, "SelectTakeByIndex", 2)
    call(j2b, "FinalizeTake")
    types_after_j2 = [call(x, "GetType") for x in (tl.GetItemListInTrack("video", 1) or [])][-3:]
    note("J2 end-aligned transition",
         f"addTr2={tr2 is not None} trSpan={j2_tr_span} j2bStart={j2b_start} types before={types_before_j2} after={types_after_j2}")

    # Probe K: Disabled clip preservation
    print("\n  -- Probe K: Disabled Clip State --", flush=True)
    sb_k = pool.AddSubFolder(orig_bin, "Shot Duplicates K")
    pool.SetCurrentFolder(sb_k)
    k_dups, _ = import_clip(mov_path)
    k_dup = k_dups[0] if k_dups else None
    k_item = place(orig_mpi, 40, 100, 2200)
    call(k_item, "SetClipEnabled", False)
    en_before = call(k_item, "GetClipEnabled")
    call(k_item, "AddTake", k_dup)
    t1_k = call(k_item, "GetTakeByIndex", 1)
    if t1_k:
        call(k_item, "DeleteTakeByIndex", 2)
        call(k_item, "AddTake", k_dup, int(t1_k["startFrame"]), int(t1_k["endFrame"]))
    call(k_item, "SelectTakeByIndex", 2)
    call(k_item, "FinalizeTake")
    en_after = call(k_item, "GetClipEnabled")
    note("K disabled clip", f"enabled {en_before} -> {en_after} swapped={call(call(k_item, 'GetMediaPoolItem'), 'GetUniqueId') == k_dup.GetUniqueId()}")

    # Probe L: Lua 5.1 table calling conventions via fuscript.exe
    print("\n  -- Probe L: Lua 5.1 Calling Conventions --", flush=True)
    fuscript = r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fuscript.exe"
    if os.path.isfile(fuscript):
        lua_probe_path = os.path.join(work, "lua_probe.lua")
        seq_pat = os.path.join(seq_dir, "seq_%04d.png").replace("\\", "\\\\")
        mov_esc = mov_path.replace("\\", "\\\\")
        with open(lua_probe_path, "w", encoding="utf-8") as lfh:
            lfh.write(f"""
local resolve = bmd.scriptapp("Resolve")
local proj = resolve:GetProjectManager():GetCurrentProject()
local mp = proj:GetMediaPool()
local root = mp:GetRootFolder()
local lbin = mp:AddSubFolder(root, "LuaProbeBin")
mp:SetCurrentFolder(lbin)
local r1 = mp:ImportMedia({{ "{mov_esc}" }})
local r2 = mp:ImportMedia({{ {{ FilePath = "{seq_pat}", StartIndex = 1001, EndIndex = 1010 }} }})
print("LUA ImportMedia str count=" .. tostring(r1 and #r1 or 0) .. " seq count=" .. tostring(r2 and #r2 or 0))
if r1 and r1[1] then
    local c = r1[1]
    local ok1 = c:SetMetadata("Shot", "L001")
    local v1 = c:GetMetadata("Shot")
    local ok2 = c:SetMetadata({{ Shot = "L002" }})
    local v2 = c:GetMetadata("Shot")
    local allm = c:GetMetadata()
    local fp = c:GetClipProperty("File Path")
    local allp = c:GetClipProperty()
    print("LUA meta ok1=" .. tostring(ok1) .. " v1=" .. tostring(v1) .. " ok2=" .. tostring(ok2) .. " v2=" .. tostring(v2) .. " allm=" .. type(allm) .. " fp=" .. tostring(fp) .. " allp=" .. type(allp))
    local tl = proj:GetCurrentTimeline()
    local app = mp:AppendToTimeline({{ {{ mediaPoolItem = c, startFrame = 40, endFrame = 100, mediaType = 1, trackIndex = 1, recordFrame = tl:GetStartFrame() + 2500 }} }})
    local ti = app and app[1]
    if ti then
        local lb2 = mp:AddSubFolder(lbin, "LuaDup")
        mp:SetCurrentFolder(lb2)
        local d = mp:ImportMedia({{ "{mov_esc}" }})
        local d1 = d and d[1]
        if d1 then
            local aok = ti:AddTake(d1, 40, 99)
            local t1 = ti:GetTakeByIndex(1)
            local sok = ti:SelectTakeByIndex(2)
            local fok = ti:FinalizeTake()
            print("LUA take aok=" .. tostring(aok) .. " t1s=" .. tostring(t1 and t1.startFrame) .. " t1e=" .. tostring(t1 and t1.endFrame) .. " sok=" .. tostring(sok) .. " fok=" .. tostring(fok) .. " swapped=" .. tostring(ti:GetMediaPoolItem():GetUniqueId() == d1:GetUniqueId()))
        end
    end
end
""")
        lua_res = subprocess.run([fuscript, "-l", "lua", lua_probe_path],
                                 capture_output=True, text=True, timeout=60)
        for line in (lua_res.stdout + lua_res.stderr).splitlines():
            if line.strip():
                print("  " + line, flush=True)
        note("L fuscript exit", lua_res.returncode)
    else:
        note("L fuscript", "not found")

    # ====================================================================
    # Part 3: End-to-End Real Shot Numbering.lua (v2.0) Execution Probe
    # ====================================================================
    if os.path.isfile(fuscript):
        print("\n  -- Part 3: Real Shot Numbering.lua End-to-End --", flush=True)
        e2e_bin = pool.AddSubFolder(root, "E2EBin")
        e2e_bin2 = pool.AddSubFolder(root, "E2EBin2")
        pool.SetCurrentFolder(e2e_bin)
        e2e_a = (pool.ImportMedia([mov_path]) or [None])[0]
        pool.SetCurrentFolder(e2e_bin2)
        e2e_seq = (pool.ImportMedia([{"FilePath": os.path.join(seq_dir, "seq_%04d.png"),
                                      "StartIndex": 1001, "EndIndex": 1010}]) or [None])[0]
        pool.SetCurrentFolder(e2e_bin)
        if e2e_a and e2e_seq:
            e2e_a.SetMetadata("Scene", "99")
            e2e_a.SetClipColor("Yellow")
            e2e_a.AddFlag("Red")
            e2e_tl = pool.CreateEmptyTimeline("E2E_ShotNumbering_TL")
            project.SetCurrentTimeline(e2e_tl)
            e2e_t0 = e2e_tl.GetStartFrame()
            pool.AppendToTimeline([
                {"mediaPoolItem": e2e_a, "startFrame": 10, "endFrame": 40,
                 "trackIndex": 1, "recordFrame": e2e_t0},
                {"mediaPoolItem": e2e_seq, "startFrame": 0, "endFrame": 10,
                 "trackIndex": 1, "recordFrame": e2e_t0 + 30},
                {"mediaPoolItem": e2e_a, "startFrame": 50, "endFrame": 90,
                 "trackIndex": 1, "recordFrame": e2e_t0 + 40},
                {"mediaPoolItem": e2e_seq, "startFrame": 0, "endFrame": 10,
                 "trackIndex": 1, "recordFrame": e2e_t0 + 80},
                {"mediaPoolItem": e2e_a, "startFrame": 10, "endFrame": 40,
                 "trackIndex": 1, "recordFrame": e2e_t0 + 90},
            ])
            e2e_items = e2e_tl.GetItemListInTrack("video", 1) or []
            if len(e2e_items) == 5:
                e2e_items[2].SetClipColor("Orange")
                e2e_items[2].AddFlag("Blue")
            repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            script_esc = os.path.join(repo_root, "Shot Numbering.lua").replace("\\", "\\\\")
            lua_e2e_path = os.path.join(work, "lua_e2e.lua")
            with open(lua_e2e_path, "w", encoding="utf-8") as efh:
                efh.write(f"""
io.stdout:setvbuf("no")
local fh = assert(io.open("{script_esc}", "r"))
local src = fh:read("*a")
fh:close()
local stripped, cnt = src:gsub("\\nMain%(%)\\n", "\\n-- stripped\\n")
assert(cnt == 1, "expected 1 Main() call, got " .. tostring(cnt))
local env = setmetatable({{}}, {{ __index = _G }})
local fn = assert(loadstring(stripped, "ShotNumberingLive"))
setfenv(fn, env)
fn()

local proj = env.bmd.scriptapp("Resolve"):GetProjectManager():GetCurrentProject()
local origTl = env.GetActiveTimeline()
assert(origTl:GetName() == "E2E_ShotNumbering_TL", "expected initial timeline E2E_ShotNumbering_TL")

-- Run 1: mediapool_shot with duplicateMode = "repeats" (duplicates timeline + batched waves across 2 bins + real progress window)
env.ShowConfigDialog = function()
    return {{
        targetMode = "mediapool_shot",
        prefix = "SH_",
        padding = 4,
        increment = 10,
        clearExisting = true,
        duplicateMode = "repeats",
        duplicateMediaPool = true,
        selectedOnly = false,
        numbering = "keep",
        skipDisabled = false,
        nonInteractive = true,
    }}
end
local t1_start = os.clock()
assert(env.Main() == true, "Run 1 Main() failed")
local t1_elapsed = os.clock() - t1_start
local tl = env.GetActiveTimeline()
assert(tl:GetName() == "E2E_ShotNumbering_TL_ShotNumbered", "expected duplicated timeline name, got " .. tostring(tl:GetName()))
local origOrd = env.GetOrderedTimelineItems(origTl, false)
assert(origOrd[1].item:GetMediaPoolItem():GetUniqueId() == origOrd[3].item:GetMediaPoolItem():GetUniqueId(),
       "expected original E2E_ShotNumbering_TL to remain untouched")
local ord = env.GetOrderedTimelineItems(tl, false)
assert(#ord == 5, "expected 5 items, got " .. tostring(#ord))
assert(#env.AuditSharedMediaPoolItems(tl) == 0, "expected 0 shared video MediaPoolItems on duplicated timeline")
local m1 = ord[1].item:GetMediaPoolItem()
local m2 = ord[2].item:GetMediaPoolItem()
local m3 = ord[3].item:GetMediaPoolItem()
local m4 = ord[4].item:GetMediaPoolItem()
local m5 = ord[5].item:GetMediaPoolItem()
local id1, id3, id5 = m1:GetUniqueId(), m3:GetUniqueId(), m5:GetUniqueId()
local id2, id4 = m2:GetUniqueId(), m4:GetUniqueId()
assert(id1 ~= id3 and id1 ~= id5 and id3 ~= id5, "expected distinct UIDs for m1, m3, m5")
assert(id2 ~= id4, "expected distinct UIDs for m2, m4")
assert(m1:GetMetadata("Shot") == "SH_0010", "m1 Shot=" .. tostring(m1:GetMetadata("Shot")))
assert(m2:GetMetadata("Shot") == "SH_0020", "m2 Shot=" .. tostring(m2:GetMetadata("Shot")))
assert(m3:GetMetadata("Shot") == "SH_0030", "m3 Shot=" .. tostring(m3:GetMetadata("Shot")))
assert(m4:GetMetadata("Shot") == "SH_0040", "m4 Shot=" .. tostring(m4:GetMetadata("Shot")))
assert(m5:GetMetadata("Shot") == "SH_0050", "m5 Shot=" .. tostring(m5:GetMetadata("Shot")))
assert(m3:GetMetadata("Scene") == "99", "m3 Scene=" .. tostring(m3:GetMetadata("Scene")))
assert(m5:GetMetadata("Scene") == "99", "m5 Scene=" .. tostring(m5:GetMetadata("Scene")))
assert(m3:GetClipColor() == "Yellow", "m3 MPI color=" .. tostring(m3:GetClipColor()))
assert(m5:GetClipColor() == "Yellow", "m5 MPI color=" .. tostring(m5:GetClipColor()))
assert(ord[3].item:GetClipColor() == "Orange", "item3 color=" .. tostring(ord[3].item:GetClipColor()))
assert(ord[3].item:GetLeftOffset() == 50, "item3 leftOffset=" .. tostring(ord[3].item:GetLeftOffset()))
local bin1 = m1:GetParentFolder()
local bin2 = m2:GetParentFolder()
assert(#bin1:GetSubFolderList() == 0, "expected 0 subfolders in E2EBin")
assert(#bin2:GetClipList() == 2, "expected 2 items in E2EBin2, got " .. tostring(#bin2:GetClipList()))
assert(#bin2:GetSubFolderList() == 0, "expected 0 subfolders in E2EBin2")
local rootFolder = proj:GetMediaPool():GetRootFolder()
for _, sf in ipairs(rootFolder:GetSubFolderList() or {{}}) do
    assert(sf:GetName() ~= "_ShotNumbering_Staging", "staging folder leaked under root")
end
print(string.format("E2E_RUN1_OK elapsed=%.3fs bin1Clips=%d bin2Clips=%d", t1_elapsed, #bin1:GetClipList(), #bin2:GetClipList()))

-- Run 2: mediapool_name with duplicateMode = "all" (full isolation: duplicates _ShotNumbered -> _ShotNumbered_2 + ALL 5 clips!)
local r1Mpis = {{ m1, m2, m3, m4, m5 }}
local r1Ids = {{ m1:GetUniqueId(), m2:GetUniqueId(), m3:GetUniqueId(), m4:GetUniqueId(), m5:GetUniqueId() }}
env.ShowConfigDialog = function()
    return {{
        targetMode = "mediapool_name",
        prefix = "VFX_",
        padding = 4,
        increment = 10,
        includeOriginalName = true,
        separator = "_",
        duplicateMode = "all",
        duplicateMediaPool = true,
        selectedOnly = false,
        numbering = "keep",
        skipDisabled = false,
        nonInteractive = true,
    }}
end
assert(env.Main() == true, "Run 2 Main() failed")
tl = env.GetActiveTimeline()
assert(tl:GetName() == "E2E_ShotNumbering_TL_ShotNumbered_2", "expected _ShotNumbered_2, got " .. tostring(tl:GetName()))
ord = env.GetOrderedTimelineItems(tl, false)
assert(#ord == 5, "expected 5 items after Run 2")
assert(#env.AuditSharedMediaPoolItems(tl) == 0, "expected 0 shared items after Run 2")
for i = 1, 5 do
    local newM = ord[i].item:GetMediaPoolItem()
    assert(newM:GetUniqueId() ~= r1Ids[i], "expected new isolated UID for clip " .. tostring(i))
end
assert(r1Mpis[1]:GetName() == "shot_tc.mov", "Run 1 clip 1 MPI name should stay untouched, got " .. tostring(r1Mpis[1]:GetName()))
assert(ord[1].item:GetMediaPoolItem():GetName() == "VFX_0010_shot_tc", "mpname 1=" .. tostring(ord[1].item:GetMediaPoolItem():GetName()))
assert(ord[2].item:GetMediaPoolItem():GetName() == "VFX_0020_seq", "mpname 2=" .. tostring(ord[2].item:GetMediaPoolItem():GetName()))
assert(ord[3].item:GetMediaPoolItem():GetName() == "VFX_0030_shot_tc", "mpname 3=" .. tostring(ord[3].item:GetMediaPoolItem():GetName()))
assert(ord[4].item:GetMediaPoolItem():GetName() == "VFX_0040_seq", "mpname 4=" .. tostring(ord[4].item:GetMediaPoolItem():GetName()))
assert(ord[5].item:GetMediaPoolItem():GetName() == "VFX_0050_shot_tc", "mpname 5=" .. tostring(ord[5].item:GetMediaPoolItem():GetName()))
print("E2E_RUN2_OK")

-- Run 3: RestoreMediaPoolFileNames + targetMode omitted (defaults to timeline_name) + RestoreOriginalClipNames
local mpRestored = env.RestoreMediaPoolFileNames(ord)
assert(mpRestored == 5, "mpRestored=" .. tostring(mpRestored))
assert(ord[1].item:GetMediaPoolItem():GetName() == "shot_tc.mov", "restored mp 1=" .. tostring(ord[1].item:GetMediaPoolItem():GetName()))
env.ShowConfigDialog = function()
    return {{
        prefix = "TL_",
        padding = 4,
        increment = 10,
        includeOriginalName = false,
        separator = "_",
        selectedOnly = false,
        numbering = "keep",
        skipDisabled = false,
        nonInteractive = true,
    }}
end
assert(env.Main() == true, "Run 3 Main() failed")
assert(ord[1].item:GetName() == "TL_0010", "tlname 1=" .. tostring(ord[1].item:GetName()))
assert(ord[3].item:GetName() == "TL_0030", "tlname 3=" .. tostring(ord[3].item:GetName()))
assert(ord[5].item:GetName() == "TL_0050", "tlname 5=" .. tostring(ord[5].item:GetName()))
local tlRestored = env.RestoreOriginalClipNames(ord)
assert(tlRestored == 5, "tlRestored=" .. tostring(tlRestored))
print("E2E_RUN3_OK")
""")
            e2e_res = subprocess.run([fuscript, "-l", "lua", lua_e2e_path],
                                     capture_output=True, text=True, timeout=60)
            e2e_out = e2e_res.stdout + e2e_res.stderr
            for line in e2e_out.splitlines():
                if line.strip():
                    print("  " + line, flush=True)
            note("E2E Shot Numbering.lua exit", e2e_res.returncode)
            if e2e_res.returncode != 0 or "E2E_RUN3_OK" not in e2e_out:
                raise RuntimeError(f"E2E Shot Numbering.lua failed (exit={e2e_res.returncode})")

    ran = True
except Exception:  # noqa: BLE001
    traceback.print_exc()
finally:
    print("\n  cleaning up", flush=True)
    try:
        pm.LoadProject(home_name)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    back = pm.GetCurrentProject()
    if back is not None and back.GetName() == home_name:
        if not pm.DeleteProject(scratch_name):
            print(f"  *** could not delete throwaway project {scratch_name!r} ***")
        else:
            print(f"  reloaded {home_name!r}, deleted {scratch_name!r}")
    else:
        print(f"  *** did not get back to {home_name!r}; throwaway project "
              f"{scratch_name!r} left in place ***")
    shutil.rmtree(work, ignore_errors=True)

sys.exit(0 if ran else 1)
