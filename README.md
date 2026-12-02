# Resolve VFX Conform Helpers

A small assortment of scripts that might be helpful for everyday conform and onlining tasks. This is being develeoped from the viewpoint of a VFX artist working in the realm of car, beauty and other commericals/ads/TVCs.

## Install

Grab the latest `ResolveConformTools-X.Y.Z.zip` from the
[Releases page](https://github.com/polisvfx/ResolveConformTools/releases) and unzip it
into Resolve's Utility scripts folder, so the scripts land in a `ResolveConformTools`
subfolder:

| | |
|---|---|
| Windows | `%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Fusion\Scripts\Utility` |
| macOS | `/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility` |
| Linux | `/opt/resolve/Fusion/Scripts/Utility` |

They then show up under **Workspace > Scripts > ResolveConformTools**. The zip carries
a `VERSIONS.txt` listing the version of every script in it.

Cloning the repo into that same folder works just as well — it only additionally brings
the test suite, which does nothing inside Resolve.

## Generate All Clips Timeline PRO (v3.4)
Creates (or updates) a master timeline containing every unique shot used across your selected source timelines, with handle merging, XML speed-ramp recovery, transition handle expansion, duplicate colour markers, and non-destructive Update Timeline reconciliation. Builds upon earlier conform work by [Thatcher Freeman](https://github.com/thatcherfreeman/resolve-scripts "Thatcher Freeman").

![grafik](https://github.com/user-attachments/assets/1388dbcd-ec09-4f14-9353-a3994669dbf1)

- **Source merging & sorting**: Merge repeated cuts of the same clip within a configurable frame threshold, sort by Source Name / Source Inpoint / Timeline Inpoint / Reel Name / None, optionally preserve source track layout, exclude audio (`Video Only`), include disabled clips, and add configurable **Pull Handles (Frames per side)** clamped to each clip's media bounds.
- **`Current Bin` self-loop protection (3.4+)**: Running Create mode on *Current Bin* automatically skips existing managed All Clips timelines so they never feed back into themselves.
- **Retime handling**: Correctly detects and handles retimed clips, reversed clips, and frame holds (freeze frames). All clips are normalized to forward-playing source ranges on the master timeline.
- **XML retime analysis (2.8+)**: Optionally exports the source timeline to FCP 7 XML and reads the Time Remap curve, then widens each clip's source range to every frame its ramp actually touches. This matters because `GetSourceStartFrame`/`GetSourceEndFrame` can only express an in and an out, so a **negative speed ramp — one that runs past its out-point and reverses back — is under-reported by the API**, and those frames would be silently missing from a pull. Measured on a real ramp: the API reported source 0-3119 while the curve reached 8750, so 5631 frames were recovered. The range is scoped to the clip's own window into the curve and unioned with the API range, so it only ever widens.
- **Distinct retime markers**: Red markers distinguish between "Frame Hold", "Non-Linear Retime", "Retimed Clip" (with speed percentage) and "Extreme Retime", with a note when the source was originally reversed. A whip past 400% gets the last of those: the percentage stops meaning anything at that speed, so the marker reports the source span instead (`31 source frames (1717-1747) played over roughly 5 timeline frames`).
- **Transition handles (3.1+)**: A dissolve needs source frames beyond the cut, but the API's in and out describe only the cut. Each shot's range now includes the frames its transitions need, read from where each transition actually sits, so centred, start-on-edit and end-on-edit transitions all work: a 66-frame centred dissolve adds 33 frames to both shots it joins. Retimed shots are scaled by their speed, and a handle that runs past the start or end of the media is clamped and logged.
- **Clean API calls & Complete source ranges (2.3+)**: Passes only API-recognized fields to `AppendToTimeline` and requests the exclusive `endFrame` (`end + 1`), ensuring full clip ranges and 1-frame freeze holds place accurately, and restores colour versions using `LoadVersionByName` and 0-arg `GetCurrentVersion`.
- **Smart UI defaults, persistent preferences & run summary (3.4+)**: Opening the dialog on an already-managed timeline automatically selects *Update Existing Timeline* and *Recorded in timeline* (and picks *Create* / *Current selection* on other timelines), remembers your last settings across sessions, and shows a scrollable summary dialog with **Save TXT...** and **Save CSV...** export after the run.

*(The legacy Lua version `Generate All Clips Timeline.lua` has been removed; use `Generate All Clips Timeline PRO.py`.)*

#### Update Timeline mode (2.0+)

Update mode works on All Clips timelines created by **version 2.5 or later**,
which record their sources as they are built. Timelines from 2.0–2.4 were built
before create mode stamped anything, so they carry no record and have to be
adopted once (see *Where the state lives* below) or simply regenerated.

Open an All Clips timeline, set **Mode** to *Update Existing Timeline*, and the
script re-reads the source timelines and reconciles what is already there
against what they say now:

- shots whose source range grew or shrank are brought to the newest state,
- genuinely new shots are appended on a **new video track per run**, named for
  the run (`Update 3 - 2026-08-06`), flush after the existing content and back
  to back with no gaps between them (3.3+; earlier versions left 25 frames),
- shots that no longer appear in any source are **marked, never removed**,
- every shot it touches gets a marker with a timestamp and a short changelog,
  e.g. `2026-08-06 14:22 | run 3 | head +20f, tail +40f | 100-200 -> 80-240`,
  accumulating up to eight entries before the tail is summarised.

Marker colours: green extended, yellow shortened, sand both ends, mint new,
purple superseded, rose no longer used, fuchsia needs manual attention,
lavender stacked clip that followed its shot. A Sky
marker on the timeline ruler summarises each run.

**Run a dry run first.** Resolve's undo stack is not scriptable, so an update
cannot be undone in one step. Dry run prints the whole plan and writes nothing.

##### What it costs, and why

**On Resolve 21.1.2 and later (PRO 3.0+), a changed clip is trimmed in place.**
It stays the same clip, so its grade, colour versions, Fusion comps and markers
are all kept, and linked audio is trimmed along with it. Verified on 21.2.0.6.

A clip is only trimmed where it has room. Resolve does not refuse a trim that
runs into the next clip: it reports success and cuts into that clip. So the
script checks for free space on the clip's track, and on its linked audio track,
before every trim. Shortening always fits.

**On a gapless timeline a clip has nowhere to grow, so room is made for it.**
Either way it is still the same clip, with its grade, and there is only ever one
version of the shot. *Update only: make room by* chooses how:

- **Shift later clips (3.3+, the default).** Every clip after the shot, on every
  video and audio track, is pushed right by exactly the frames the shot needs,
  and the shot is lengthened into the gap. Shots stay on their own tracks and in
  the same order, and clips stacked above one another stay stacked. The cost is
  that everything after the shot changes timecode. Because all tracks move
  together, a shot growing on one track leaves a gap of that size on the others.
  Timeline ruler markers do not move with clips, so the run markers of earlier
  updates may no longer sit over the clips they were placed at. A timeline that
  has transitions on it is not shifted; its clips are moved up a track instead.
- **Move the clip up a track (3.3+).** Only that shot moves, to the lowest track
  above it that is free over the span it needs, or to a new track named for the
  run. Its kept frames stay at the same timeline position, so it sits directly
  above the gap it left, and nothing else changes position. The marker on the
  clip says which track it moved to.

In both, a shot at the very start of the timeline whose head grows never ends up
starting before the timeline does.

A full-range copy on the update track (`superseded`), preserving state and copying grades via `CopyGrades` (3.4+), is now only the fallback for a clip that can be neither trimmed nor moved.

Anything that cannot be trimmed falls back to the older behaviour: if rebuilding in place would delete the existing item, **a rebuilt clip loses its grade, extra versions and its Fusion comps** — there is no API to read them back out. That happens on Resolve builds before 21.1.2, for retimed clips (their handles are not counted in source frames), and when Resolve refuses a trim. Its name, clip colour, flags, enabled state and your own markers *are* restored. On that destructive path, clips carrying an active grade (`GetNodeGraph` / `GetCDL`), Fusion comp, or extra local/remote colour version are skipped by default and flagged for manual attention; untick *skip clips with grades, versions or Fusion comps* to rebuild them anyway.

**Clips stacked exactly above a shot follow it (3.3+).** If you duplicate a shot to the track above and conform it to something else - a published plate, say - that clip is in no source timeline. With *keep clips stacked exactly above a shot in sync with it* on (the default), a clip on a higher track with the same timeline in and out as a shot is treated as belonging to that shot:

- it is not marked as no longer used,
- when the shot gets longer or shorter it is trimmed by the same frames at the
  same ends, and when later clips are shifted it moves with them,
- if its media has too few frames, or there is no room on its track, it grows as
  far as it can and gets a Lavender marker saying how many frames short it is.
  It is then shorter than the shot, but the frames it has stay over the same
  frames of the shot, and later runs still recognise it from that marker.

With *Move the clip up a track*, any stacked clip sitting below the lifted shot's
new track also lifts above it (adding a track if needed) so it remains synced and
stacked above the shot on future runs (3.4+).

**A shot that got shorter leaves its gap.** Shortening never pulls later clips
left; the timeline keeps the hole, on every track.

Other things to know:

- **Growing and shrinking are not treated alike.** A shot is updated once it
  needs more than 3 frames it does not have, but only once it is carrying more
  than 12 surplus frames. Missing frames break a pull; surplus frames are just
  handle, and on the rebuild path removing a few of them would cost that clip
  its grade for nothing. Both are constants near the top of the script
  (`UPDATE_CHANGE_TOLERANCE`, `UPDATE_SHRINK_TOLERANCE`) if your handles differ.
- **The tool owns source ranges.** A clip you trimmed by hand — by more than
  those thresholds — reads as changed and is put back to the collected range.
  Every such rebuild is marked.
- **Video only.** A clip with linked audio is trimmed together with its audio
  when both tracks have room. Moving up a track helps only the video: the audio
  stays on its own track and still needs room there. When it would need a
  rebuild or an update-track copy instead, it is skipped and marked for manual
  attention: deleting the
  video item would orphan the audio. *Video Only* on, the default, avoids that.
- **The connection threshold matters between runs.** It decides which source
  edits merge into one range, so changing it makes nearly everything read as
  changed. The value used is stored and offered back to you; the script warns
  if you change it.
- **Preserve Source Track Layout** is a create-time layout and is not available
  in update mode; a timeline built with it is reconciled by clip identity only.

##### Where the state lives

The source timelines and settings are stamped onto the timeline in two places —
third-party metadata on the timeline's Media Pool item, and a `Cream` marker at
the start of the timeline whose custom data holds the same JSON. The marker
doubles as a visible "this timeline is managed" badge. Both are written by
create mode as the timeline is built, and refreshed by every update. Which clips
are on the timeline is deliberately *not* stored: it is re-scanned every run, so
anything you rearrange between runs is respected rather than overwritten.

A timeline with no such record can be **adopted**: choose *Current selection*
(or *Recorded + current selection*) as the update source, and the timelines you
have selected in the Media Pool become its recorded sources. The script never
guesses them.

##### When a new cut arrives as a new timeline

Edit changes usually turn up as `..._V2` rather than as an edit to `..._V1`, so
the source set has to change. Pick the mode by what you mean:

- ***Current selection*** **replaces** the recorded sources with what you have
  selected. This is the one for a version bump: shots only in V1 are marked *no
  longer used*, shots new in V2 are added, shots in both are left alone.
  Select **every source that is still current**, not just the new one.
- ***Recorded + current selection*** **adds** to them. Right when you are
  genuinely bringing in another reel; wrong for a version bump, because V1 stays
  a source forever and nothing ever drops out.

Either way the run prints what changed about the source set before it does
anything, and warns when a recorded source is not part of this run:

```
Source set: 2 kept, 1 added, 1 dropped
  added:   VW_GW_30s_V2
  DROPPED: VW_GW_30s_V1
  WARNING: those were recorded sources and are not part of this run...
```

Sources are matched by timeline ID, so V2 is simply a different source — there
is no automatic "V2 supersedes V1" link, which is exactly why that warning
exists. Combined with dry run, a source you forgot to select is obvious before
anything is written.

## Shot Naming
- **Shot Numbering (`v2.0`)**: Unified timeline and Media Pool shot numbering tool supporting three target modes (defaulting to **Timeline Clip Name**):
  - **Timeline Clip Name** *(Resolve 20.2+, default)*: Uses `TimelineItem:SetName()` to apply sequential shot numbers directly to timeline clip names — each timeline instance is renamed independently without modifying source Media Pool items.
  - **Media Pool `'Shot'` Metadata**: Writes sequential shot numbers into the global `"Shot"` metadata field (`MediaPoolItem:SetMetadata`). First instances receive the number (with **Overwrite existing 'Shot' metadata** or Green/Red preserved-status markers).
  - **Media Pool Clip Name**: Renames source clips via `MediaPoolItem:SetName()` (note: timeline items that already have an instance-level name override keep their timeline override).
  - **Media Pool Duplication, Timeline Duplication, Batched Waves & Live Progress Window**: In both Media Pool modes, **Media Pool Duplication** offers three choices: **None (mark repeats with Cyan markers)**, **Repeated clips only (duplicates timeline)**, or **All in-scope clips — full isolation (duplicates timeline)**. Both duplicating modes first copy the active timeline (`<Timeline>_ShotNumbered`, stripping prior `_ShotNumbered` suffixes instead of chaining) so the original timeline stays untouched, create separate Media Pool entries across minimal batched waves in a temporary staging bin using **at most 2 total bin switches** (`ImportMedia` + `MoveClips` back into each source clip's bin, falling back to a `Shot Duplicates` subfolder if `MoveClips` fails), clone metadata/properties/color/flags/proxies/audio mapping via cached 0-arg source snapshots, batched `SetMetadata`, and diff-only property writes, and swap timeline clips in place via Resolve's Take Selector API (including automatic `StartIndex` frame rebasing for image sequences, preserving grades, color versions, Fusion comps, transforms, markers, and linked audio). In **Repeated clips only** mode, Smart Keeper Selection keeps retimed, existing Take Selector, abutting/overlapping-transition, or out-of-scope copies on the original Media Pool entry so clean copies duplicate instead; in **All in-scope clips** mode, every eligible in-scope clip is duplicated onto a new Media Pool entry so original timeline clips and bin items stay untouched. Runs display a scrollable mode description in the config dialog, open a non-blocking live progress dialog (`CreateProgressWindow`) with safe **Cancel** support right away, print a post-run shared-link audit (`AuditSharedMediaPoolItems`), and keep the window open with a warning summary if any clips fell back or remained shared.
  - **Formatting, presets & helpers**: Configurable per-mode prefix (default `SH_` for clip names, blank for `'Shot'` metadata), padding, increment, separator, option to append original clip name (stripping known media extensions and `[start-end]` sequence ranges while preserving version tags like `.v002`), **Start at a custom number** with cached **Next free** auto-detection, **Skip disabled tracks and clips**, **Clear 'Shotnumber Status' Markers**, and **Restore Original Clip Names** / **Restore Media Pool File Names**.

*(The legacy `Shot Numbering (Clip Name).lua` script has been merged into `Shot Numbering.lua`.)*

![grafik](https://github.com/user-attachments/assets/46afb03e-5933-418f-8643-7c8608643081)

### Numbering only part of a timeline (Resolve 21.0.4+)
**Shot Numbering** can limit its scope to clips selected on the timeline via **Apply To > Selected clips only** (`Timeline:GetSelectedClips()` on Resolve 21.0.4+; disabled on older builds).

When **Selected clips only** is active and nothing (or no video clip) is selected, the script aborts safely with a warning instead of touching the whole timeline. **Clear Markers** and **Restore** follow the same selected scope.

- **Keep full-timeline numbers** (default) — assigns each selected clip the same number a full-timeline pass would produce so partial runs stay aligned.
- **Renumber selection from the first number** — numbers only the selected range sequentially from the start number.


## Copy Clip to Nuke (`v1.4`, Python)
Unified Python Nuke exporter that copies clip file paths, editorial ranges, frame rates, reel names, timecode, PAR, and retime metadata to the clipboard as ready-to-paste Python or TCL (`Read` → `ModifyMetaData` → `ShotSetup` group rebased to `1001 +/- handles`).

Which clip(s) it exports: selected timeline video clips via `Timeline:GetSelectedClips()` (Resolve 21.0.4+), falling back to the clip under the playhead on older builds or empty selections. In single-clip mode the topmost selected video track wins; tick **Export all selected video clips** to build node chains for every selected video clip at once.

- **Output Mode**: Python (Script Editor) or TCL (Node Graph Paste) with proper TCL quoting/escaping
- **Handles**: Configurable frame handles (default 12)
- **Colorspace**: Presets (ARRI LogC4, LogC3, REDLog3G10, S-Log3, ACEScg, etc.) or custom value
- **Format Name** & **Name Nuke nodes from timeline clip name**
- **Sequence detection**: Infers `####` padding strictly on image-sequence extensions while keeping video/MXF filenames intact
- **Set Project Settings** (Python mode) & optional **Clear Existing Nodes**
- Per-project settings persist across restarts

### Copy Clip to Nuke — Quick (`v1.2`)
Runs immediately with the last saved settings for the current project without opening a dialog (locating `Copy Clip to Nuke.py` via Fusion's mapped `Scripts:` folders as well as standard Resolve script directories). Opens the full settings UI automatically on first use.


## DCTL Report (`v1.3`, Python, PySide6)
Scans the currently open project — or standalone `.drp` / `.drt` files via **Scan File (.drp / .drt)...** — for every LUT and DCTL reference (plus nested `#include` headers), resolves each against Resolve's standard and custom LUT directories, reports what is present or missing, and checks every OFX plugin against Resolve's `OFXPluginCacheV2.xml` cache.

- **DRP/DRT scanning**: Decodes zstd-compressed body blobs via `zstandard` (`pip install zstandard`), `pyzstd`, or Python 3.14's built-in `compression.zstd` module
- **Scope modes**: Selected timelines, all timelines in project, or external `.drp` / `.drt` archive files
- **Inline filterable table**: Filter all / found / missing entries inside the dialog with right-click path copy and reveal-in-Explorer support
- **Refresh LUT List & Re-scan**: Calls `resolve.RefreshLUTList()` cleanly before re-scanning
- **Show Missing List / Show Complete List / Copy Existing Files / Export Report**

## Batch Rename (`v2.3`, Python, PySide6)
Advanced Renamer-style batch renamer with composable operations, filters, presets, live collision preview, and multi-level undo across two tabs:

- **Media Pool Clips** (blue) renames source clips (`MediaPoolItem.SetName`).
- **Timeline Clips** (orange) renames timeline instances (`TimelineItem.SetName`, Resolve 20.2+), with optional **Include audio tracks**, **Skip titles/generators**, **Skip disabled clips**, and **Skip locked tracks** toggles and per-track filter checkboxes.
- **Operations**: Search & Replace (plain text or regex), Add Prefix / Suffix (with **Before ext**), **Numbering** (templates like `SH_{n}`, **Before extension**, **Continue after highest existing**, **Next free**, **Count over: every clip on the timeline**), **Change Case** (keep extension option), **Clean Name** (strip extensions / Resolve `[start-end]` sequence ranges + **Trim whitespace & sanitize illegal filename chars**), Remove N characters, **Trim to Length** (keep first or last X characters, with optional keep extension), and **Trim by Delimiter** (keep or remove N delimiter-separated segments, with optional keep extension).
- **Tokens & Picker**: Insert tokens via the **`+ Token`** picker next to Replace, Prefix/Suffix, and Numbering Template — `{date}`, `{time}`, `{year}`, `{month}`, `{day}`, `{hour}`, `{minute}`, `{second}`, `{bin}`, `{reel}`, `{scene}`, `{shot}`, `{take}`, `{ext}`, `{tc}`, plus Timeline tab `{source}`, `{source_raw}`, `{track}`, `{track_name}`, `{timeline}`.
- **Filters, Live Preview & Collision Guard**: Live preview while building or editing operations (toggleable via **Live preview**); filter by clip colour, flag, marker presence/colour, clip type, subfolders, and **Show changed only**; **Auto-number collisions** (`_01`, `_02`...) plus a confirmation warning before writing colliding names; export/import presets as JSON; 20-level undo and **Restore Media Pool Names**; active-project verification guard before writing.

## Find Clip in Timelines (`v1.4`, Python)
Searches every timeline in the current project for a clip selected in the Media Pool, on the timeline (`GetSelectedClips()`, Resolve 21.0.4+), or under the playhead (video or audio).

- **Expandable occurrence tree**: Lists matching timelines with `(N×)` badges and expands individual timecode hits (`[TC]`) so double-clicking jumps directly to any occurrence (drop-frame aware for 29.97 / 59.94)
- Stays open across jumps and shows clear warnings if no project is open or no clip is selected


## Render Scaled Plates (`v1.1`, Python)
Queues every plate on the current timeline for rendering at scaled resolutions in **Individual Clips** mode (one generated timeline `<base>_<W>x<H>` in a `Render Timelines` bin per unique output resolution).

- **Five scaling modes**: **Height**, **Width**, **Factor** (`0.5` or `50%`), **Longest edge**, and **Fit inside WxH** (with native size kept unless *Allow upscaling* is checked)
- **PAR & Scaling**: Pixel aspect ratio handling (`square` / `preserve`) and input scaling (`scaleToFit` / `scaleToCrop`)
- **Clip scopes**: *Selected clips* (reporting `selected of enabled`), *All enabled clips*, or *Enabled clips between In and Out*, plus inline track filtering and **Include transition handles**
- **Conform extras**: Flattened forward ranges, source merge toggle, *Copy grades*, *Source name* / *Clip name* overrides, optional audio export with slip-retry cleanup, *No Data Burn-In*, **Pull sheet (CSV/JSON)** export, **Build timelines only (don't queue)**, **Dry run**, **Re-submit** mode for existing render timelines, and post-run summary dialog


## Additional Timeline Utilities (Lua)
- **Copy Timeline Settings (`v1.2`)**: Copies timeline resolution, frame rate, and colour/conform settings (`useCustomSettings` applied first with automatic retry for order-dependent keys) from the active or selected source timeline to selected timelines, a target bin (optionally recursive), or all project timelines.
- **Mark Duplicate Clips (`v1.3`)**: Scans the active timeline and colour-codes repeated source uses across all 16 Resolve marker colours, with options to match by **File Path** or **Media ID**, **Skip disabled clips / tracks**, clear prior duplicate markers, and remember preferences.
- **Remove Audio (`v1.1`)**: Instant zero-dialog utility that deletes all audio clips (non-ripple) and removes extra audio tracks above `A1`, safely skipping any locked audio tracks.

## Future Features
The nuke integration is in its infancy and I am contemplating making it a bit more robust and useful, maybe creating a script that will generate a project config file that handles all variables like, project resolution, handles and so on. You could theoretically also reference nukescript templates and generate nuke scripts out of Resolve.

## License

Copyright (C) 2026 Maris Polis - marispolis.com

Released under the **GNU General Public License v3.0** — see [LICENSE](LICENSE).

Use it for anything, including paid client work, with no restriction. If you
distribute a modified version you must ship its source under the same licence,
which is what stops these scripts being folded into a closed product and sold.

This program comes with ABSOLUTELY NO WARRANTY. It edits timelines in your
project and some of what it does cannot be undone in one step — read the notes
on Update Timeline mode before running it on work you care about.
