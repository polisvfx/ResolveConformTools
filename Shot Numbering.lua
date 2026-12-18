#!/usr/bin/env lua
--
-- Shot Numbering - part of ResolveConformTools
-- Copyright (C) 2026 Maris Polis - marispolis.com
--
-- This program is free software: you can redistribute it and/or modify
-- it under the terms of the GNU General Public License as published by
-- the Free Software Foundation, either version 3 of the License, or
-- (at your option) any later version.
--
-- This program is distributed in the hope that it will be useful,
-- but WITHOUT ANY WARRANTY; without even the implied warranty of
-- MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
-- GNU General Public License for more details.
--
-- You should have received a copy of the GNU General Public License
-- along with this program.  If not, see <https://www.gnu.org/licenses/>.
--
-- SPDX-License-Identifier: GPL-3.0-or-later
--

-- Unified Shot Numbering script for DaVinci Resolve timelines
-- Version: 2.2
-- Supports three numbering targets:
--   1. Timeline Clip Name (TimelineItem:SetName, DaVinci Resolve 20.2+)
--      Each timeline instance is renamed independently without modifying the Media Pool.
--   2. Media Pool 'Shot' Metadata (MediaPoolItem:SetMetadata("Shot", ...))
--      Sets 'Shot' metadata on first instances; duplicates either receive a Cyan
--      marker with their sequential number or (optionally) duplicate their Media Pool
--      entry and swap in place so every shot owns an independent 'Shot' value.
--   3. Media Pool Clip Name (MediaPoolItem:SetName)
--      Renames Media Pool entries; duplicates either receive a Cyan marker or
--      (optionally) duplicate their Media Pool entry and swap in place.
--
-- Scope can be limited to clips selected on the timeline, which needs
-- Timeline:GetSelectedClips() (DaVinci Resolve 21.0.4+). If 'Selected clips only'
-- is chosen and nothing (or no video clip) is selected, the script aborts safely
-- without modifying any clips, metadata, or markers.

local SCRIPT_VERSION = "2.2"
local PREFS_KEY = "ResolveConformTools.ShotNumbering"
local LEGACY_CLIPNAME_PREFS_KEY = "ResolveConformTools.ShotNumberingClipName"

local MODE_TIMELINE_NAME = "timeline_name"
local MODE_MEDIAPOOL_SHOT = "mediapool_shot"
local MODE_MEDIAPOOL_NAME = "mediapool_name"
local MODE_ORDER = { MODE_TIMELINE_NAME, MODE_MEDIAPOOL_SHOT, MODE_MEDIAPOOL_NAME }

local DUP_MODE_NONE = "none"
local DUP_MODE_REPEATS = "repeats"
local DUP_MODE_ALL = "all"
local DUP_MODE_ORDER = { DUP_MODE_NONE, DUP_MODE_REPEATS, DUP_MODE_ALL }

-- Known media extensions for StripMediaExtension (preserves .v002 and dotted stems)
local MEDIA_EXTENSIONS = {
    mov = true, mp4 = true, mxf = true, r3d = true, braw = true, ari = true,
    arx = true, exr = true, dpx = true, tif = true, tiff = true, png = true,
    jpg = true, jpeg = true, tga = true, cin = true, dng = true, avi = true,
    mkv = true, wav = true, aif = true, aiff = true, mp3 = true, crm = true,
    mts = true, m4v = true, webm = true, psd = true, ogg = true, aac = true,
    flac = true, m2ts = true, mpg = true, mpeg = true, jp2 = true, j2k = true,
    hdr = true,
}

-- Media Pool item types that are not backed by a standalone importable media file
local NON_DUPLICABLE_CLIP_TYPES = {
    timeline = true,
    compound = true,
    multicam = true,
    fusion = true,
    generator = true,
    subtitle = true,
    adjustment = true,
}

-- Editable MediaPoolItem properties cloned onto duplicated entries when available
local CLONE_CLIP_PROPERTIES = {
    "Reel Name",
    "Start TC",
    "PAR",
    "Alpha mode",
    "Data Level",
    "Input Color Space",
    "Input Gamma",
    "IDT",
    "Input LUT",
    "Input Sizing Preset",
    "FPS",
    "Field Dominance",
    "Enable Deinterlacing",
    "Drop frame",
    "Audio Offset",
    "Super Scale",
    "SuperScale Noise Reduction",
    "SuperScale Sharpness",
}

-- Get Resolve API and Fusion object
local resolve = bmd.scriptapp("Resolve")
if resolve == nil then
    print("Error: Unable to connect to DaVinci Resolve.")
    return
end
local fusion = resolve:Fusion()

-- Get current project and timeline
local projectManager = resolve:GetProjectManager()
if projectManager == nil then
    print("Error: Unable to get Project Manager.")
    return
end
local project = projectManager:GetCurrentProject()
if project == nil then
    print("Error: No project is currently open.")
    return
end
local timeline = project:GetCurrentTimeline()

if timeline == nil then
    print("No timeline is open. Please open a timeline and try again.")
    return
end

local mediaPool = project:GetMediaPool()

-- Re-fetch the timeline the user is actually looking at.
function GetActiveTimeline()
    local tl = nil
    pcall(function() tl = project:GetCurrentTimeline() end)
    return tl or timeline
end


-- Does this build expose Timeline:GetSelectedClips()? (DaVinci Resolve 21.0.4+)
function HasTimelineSelectionAPI(tl)
    local present = false
    pcall(function() present = (tl.GetSelectedClips ~= nil) end)
    return present
end


-- Returns an array of selected TimelineItems, or nil when the API is missing.
function GetTimelineSelection(tl)
    if not HasTimelineSelectionAPI(tl) then return nil end
    local items = {}
    local ok = pcall(function()
        local sel = tl:GetSelectedClips()
        if type(sel) == "table" then
            for k, item in pairs(sel) do
                if k ~= "__flags" and (type(item) == "userdata" or type(item) == "table") then table.insert(items, item) end
            end
        end
    end)
    if not ok then return nil end
    return items
end


-- Stable key for a MediaPoolItem across separate Resolve API wrapper objects.
function MediaPoolItemKey(mpi)
    if mpi == nil then return nil end
    local uid = nil
    pcall(function() uid = mpi:GetUniqueId() end)
    if uid ~= nil and uid ~= "" then
        return "uid:" .. tostring(uid)
    end
    local mid = nil
    pcall(function() mid = mpi:GetMediaId() end)
    if mid ~= nil and mid ~= "" then
        return "mid:" .. tostring(mid)
    end
    return mpi
end


-- Stable key for a TimelineItem across separate API calls.
function TimelineItemKey(item)
    if item == nil then return nil end

    local uid = nil
    pcall(function() uid = item:GetUniqueId() end)
    if uid ~= nil and uid ~= "" then
        return "uid:" .. tostring(uid)
    end

    local mpiId, startFrame, endFrame, leftOffset = "", -1, -1, -1
    pcall(function()
        local mpi = item:GetMediaPoolItem()
        if mpi then mpiId = mpi:GetUniqueId() or "" end
        startFrame = item:GetStart()
        endFrame = item:GetEnd()
        leftOffset = item:GetLeftOffset() or -1
    end)
    return string.format("geo:%s:%d:%d:%d",
        tostring(mpiId), startFrame, endFrame, leftOffset)
end


-- Flags the entries of `orderedItems` that are in the timeline selection.
-- Returns orderedItems, selectedOnly, scopeLabel, aborted.
-- When `wantSelectionOnly` is true and the selection API exists, an empty
-- selection (or a selection with no video clips) aborts safely instead of
-- falling back to modifying the entire timeline.
function ApplySelectionScope(orderedItems, wantSelectionOnly, tl)
    for _, itemData in ipairs(orderedItems) do
        itemData.selected = false
    end

    if not wantSelectionOnly then
        return orderedItems, nil, "Whole timeline", false
    end

    local selection = GetTimelineSelection(tl)
    if selection == nil then
        print("NOTE: This DaVinci Resolve build has no Timeline:GetSelectedClips()")
        print("      (added in 21.0.4). Falling back to the whole timeline.")
        return orderedItems, nil, "Whole timeline (selection API unavailable)", false
    end
    if #selection == 0 then
        print("WARNING: 'Selected clips only' was chosen, but nothing is selected on")
        print("         the timeline. Aborting without making changes.")
        return orderedItems, {}, "Selected clips only (nothing selected)", true
    end

    local selectedKeys = {}
    for _, item in ipairs(selection) do
        local key = TimelineItemKey(item)
        if key then selectedKeys[key] = true end
    end

    local selectedOnly = {}
    local seenKeys = {}
    for _, itemData in ipairs(orderedItems) do
        local key = TimelineItemKey(itemData.item)
        if key and selectedKeys[key] then
            if seenKeys[key] then
                print(string.format("  WARNING: two items share identity key %s", key))
                print("           - both are treated as selected.")
            end
            seenKeys[key] = true
            itemData.selected = true
            table.insert(selectedOnly, itemData)
        end
    end

    if #selectedOnly == 0 then
        print(string.format("WARNING: %d item(s) selected, but none are video clips in scope", #selection))
        print("         on this timeline. Aborting without making changes.")
        return orderedItems, {}, "Selected clips only (no video clips selected)", true
    end

    local ignored = #selection - #selectedOnly
    if ignored > 0 then
        print(string.format("  Ignoring %d selected item(s) that are not video clips in scope.", ignored))
    end
    return orderedItems, selectedOnly,
        string.format("Selected clips only (%d of %d timeline items)",
            #selectedOnly, #orderedItems), false
end


local function isTrackEnabled(tl, trackType, trackIndex)
    local enabled = true
    pcall(function()
        local val = tl:GetIsTrackEnabled(trackType, trackIndex)
        if val == false then enabled = false end
    end)
    return enabled
end

local function isClipEnabled(item)
    local enabled = true
    pcall(function()
        local val = item:GetClipEnabled()
        if val == false then enabled = false end
    end)
    return enabled
end


-- Function to get all timeline items ordered by their position
function GetOrderedTimelineItems(tl, skipDisabled, transitionsOut)
    tl = tl or GetActiveTimeline()
    skipDisabled = (skipDisabled == true)
    local trackTypes = {"video"}
    local allItems = {}
    for _, trackType in ipairs(trackTypes) do
        local trackCount = tl:GetTrackCount(trackType)
        for trackIndex = trackCount, 1, -1 do
            if not (skipDisabled and not isTrackEnabled(tl, trackType, trackIndex)) then
                local trackItems = tl:GetItemListInTrack(trackType, trackIndex)
                if trackItems then
                    if transitionsOut and not transitionsOut[trackIndex] then
                        transitionsOut[trackIndex] = {}
                    end
                    for _, item in ipairs(trackItems) do
                        local itemType = nil
                        pcall(function() itemType = item:GetType() end)
                        if itemType == "transition" then
                            if transitionsOut then
                                local s, e = nil, nil
                                pcall(function()
                                    s = item:GetStart()
                                    e = item:GetEnd()
                                end)
                                if type(s) == "number" and type(e) == "number" then
                                    table.insert(transitionsOut[trackIndex], { startFrame = s, endFrame = e })
                                end
                            end
                        elseif itemType ~= "generator" then
                            if not (skipDisabled and not isClipEnabled(item)) then
                                table.insert(allItems, {
                                    item = item,
                                    start = item:GetStart(),
                                    trackType = trackType,
                                    trackIndex = trackIndex
                                })
                            end
                        end
                    end
                end
            end
        end
    end
    table.sort(allItems, function(a, b)
        if a.start == b.start then
            return a.trackIndex < b.trackIndex
        end
        return a.start < b.start
    end)
    return allItems
end


-- Collect transition spans per video track so we can guard against FinalizeTake
-- silently deleting an adjacent transition.
function GetTrackTransitions(tl)
    local byTrack = {}
    tl = tl or GetActiveTimeline()
    local trackCount = 0
    pcall(function() trackCount = tl:GetTrackCount("video") or 0 end)
    for trackIndex = 1, trackCount do
        local list = {}
        local trackItems = nil
        pcall(function() trackItems = tl:GetItemListInTrack("video", trackIndex) end)
        if type(trackItems) == "table" then
            for _, item in ipairs(trackItems) do
                local itemType = nil
                pcall(function() itemType = item:GetType() end)
                if itemType == "transition" then
                    local s, e = nil, nil
                    pcall(function()
                        s = item:GetStart()
                        e = item:GetEnd()
                    end)
                    if type(s) == "number" and type(e) == "number" then
                        table.insert(list, { startFrame = s, endFrame = e })
                    end
                end
            end
        end
        byTrack[trackIndex] = list
    end
    return byTrack
end


function HasAdjacentTransition(timelineItem, itemData, trackTransitions)
    if not trackTransitions or not itemData then return false end
    local list = trackTransitions[itemData.trackIndex]
    if type(list) ~= "table" or #list == 0 then return false end
    local itemStart, itemEnd = nil, nil
    pcall(function()
        itemStart = timelineItem:GetStart()
        itemEnd = timelineItem:GetEnd()
    end)
    if type(itemStart) ~= "number" or type(itemEnd) ~= "number" then
        return false
    end
    for _, tr in ipairs(list) do
        -- Inclusive check (<= / >=): Probe J2 on Resolve 21.2 confirmed FinalizeTake
        -- deletes even an abutting transition whose endFrame == itemStart.
        if tr.startFrame <= itemEnd and tr.endFrame >= itemStart then
            return true
        end
    end
    return false
end


function StripMediaExtension(name)
    if type(name) ~= "string" then return name end
    local stem, ext = name:match("^(.+)%.([^.]+)$")
    if stem and stem ~= "" and ext and MEDIA_EXTENSIONS[ext:lower()] then
        return stem
    end
    return name
end


function FormatOriginalSuffix(rawName)
    if type(rawName) ~= "string" or rawName == "" then return "" end
    local clean = StripMediaExtension(rawName)
    local trimmed = clean:match("^(.-)[%s%._%-]*%[%d+%-%d+%]$")
    if trimmed and trimmed ~= "" then
        clean = trimmed
    end
    return clean
end


function FindHighestShotInValues(values, prefix)
    prefix = prefix or ""
    local highest = nil
    for _, val in ipairs(values) do
        if type(val) == "string" and val:sub(1, #prefix) == prefix then
            local digits = val:sub(#prefix + 1):match("^(%d+)")
            local n = digits and tonumber(digits)
            if n and (highest == nil or n > highest) then highest = n end
        end
    end
    return highest
end


-- Highest shot number already present in 'Shot' metadata on the timeline for `prefix`.
function FindHighestShotMetadata(items, prefix)
    local values = {}
    for _, itemData in ipairs(items) do
        local mpi = nil
        pcall(function() mpi = itemData.item:GetMediaPoolItem() end)
        if mpi then
            local shotVal = nil
            pcall(function() shotVal = mpi:GetMetadata("Shot") end)
            if type(shotVal) == "string" and shotVal ~= "" then
                table.insert(values, shotVal)
            end
        end
    end
    return FindHighestShotInValues(values, prefix)
end


-- Highest shot number already present in timeline clip names (`TimelineItem:GetName`).
function FindHighestShotNumber(items, prefix)
    local values = {}
    for _, itemData in ipairs(items) do
        local name = nil
        pcall(function() name = itemData.item:GetName() end)
        if type(name) == "string" and name ~= "" then
            table.insert(values, name)
        end
    end
    return FindHighestShotInValues(values, prefix)
end


-- Highest shot number already present in Media Pool clip names (`MediaPoolItem:GetName`).
function FindHighestMediaPoolNameNumber(items, prefix)
    local values = {}
    for _, itemData in ipairs(items) do
        local mpi = nil
        pcall(function() mpi = itemData.item:GetMediaPoolItem() end)
        if mpi then
            local name = nil
            pcall(function() name = mpi:GetName() end)
            if type(name) == "string" and name ~= "" then
                table.insert(values, name)
            end
        end
    end
    return FindHighestShotInValues(values, prefix)
end


function NextShotNumber(items, prefix, increment, targetMode)
    local highest = nil
    if targetMode == MODE_TIMELINE_NAME then
        highest = FindHighestShotNumber(items, prefix)
    elseif targetMode == MODE_MEDIAPOOL_NAME then
        highest = FindHighestMediaPoolNameNumber(items, prefix)
    else
        highest = FindHighestShotMetadata(items, prefix)
    end
    local n = (highest == nil) and increment or (highest + increment)
    if n < 0 then n = 0 end
    if n > 999999999 then n = 999999999 end
    return n
end


-- Safe marker placement: handles retimes, reversed clips, freeze frames, and collisions.
function AddMarker(item, markerName, markerColor, markerNote)
    markerNote = markerNote or "Shotnumber Status"
    local lo, hi, ideal = nil, nil, nil
    local srcStart, srcEnd = nil, nil
    pcall(function()
        srcStart = item:GetSourceStartFrame()
        srcEnd = item:GetSourceEndFrame()
    end)
    if type(srcStart) == "number" and type(srcEnd) == "number" then
        lo = math.min(srcStart, srcEnd)
        hi = math.max(srcStart, srcEnd)
        ideal = lo + math.floor((hi - lo) * 0.75)
    else
        local sourceSegmentStartFrame = item:GetLeftOffset()
        local timelineDuration = item:GetDuration()
        if sourceSegmentStartFrame ~= nil and timelineDuration ~= nil and timelineDuration > 0 then
            lo = sourceSegmentStartFrame
            hi = sourceSegmentStartFrame + timelineDuration - 1
            ideal = sourceSegmentStartFrame + math.floor(timelineDuration * 0.75)
        end
    end

    if ideal == nil then
        return false
    end

    local markerFrameId = ideal
    local markers = nil
    pcall(function() markers = item:GetMarkers() end)
    if type(markers) == "table" then
        local occupied = {}
        for f, _ in pairs(markers) do
            occupied[math.floor(tonumber(f) or f)] = true
        end
        if occupied[markerFrameId] then
            local maxOff = math.max(ideal - lo, hi - ideal)
            for d = 1, maxOff do
                if ideal + d <= hi and not occupied[ideal + d] then
                    markerFrameId = ideal + d
                    break
                end
                if ideal - d >= lo and not occupied[ideal - d] then
                    markerFrameId = ideal - d
                    break
                end
            end
        end
    end

    local success = item:AddMarker(markerFrameId, markerColor, markerName, markerNote, 1)
    if not success then
        print(string.format("  FAILED to add %s marker '%s' to clip '%s' at target Source Frame %d",
            markerColor, markerName, item:GetName() or "?", markerFrameId))
    end
    return success
end


-- Function to clear all markers whose note matches `noteToClear` (exact or prefix,
-- so "Shotnumber Status" also clears "Shotnumber Status - Duplicate").
function ClearMarkersByNote(noteToClear, itemList)
    local items = itemList or GetOrderedTimelineItems()
    local clearedCount = 0
    print(string.format("Clearing all markers with note '%s'...", noteToClear))
    for _, itemData in ipairs(items) do
        local timelineItem = itemData.item
        local markers = timelineItem:GetMarkers()
        if type(markers) == "table" then
            local markersDeletedOnThisClip = false
            for frameId, markerInfo in pairs(markers) do
                if markerInfo and type(markerInfo.note) == "string"
                        and markerInfo.note:sub(1, #noteToClear) == noteToClear then
                    if timelineItem:DeleteMarkerAtFrame(frameId) then
                        markersDeletedOnThisClip = true
                    else
                        print(string.format("  WARNING: Failed to delete marker at frame %d from clip '%s'",
                            frameId, timelineItem:GetName() or "?"))
                    end
                end
            end
            if markersDeletedOnThisClip then clearedCount = clearedCount + 1 end
        end
    end
    print(string.format("Completed: Cleared '%s' markers from %d clips", noteToClear, clearedCount))
    return clearedCount
end


-- Set the 'Shot' metadata field using the documented 1-arg dict form, falling back to 2-arg form.
local function setShotMetadata(mpi, value)
    if mpi == nil then return false end
    local ok, res = pcall(function() return mpi:SetMetadata({ Shot = value }) end)
    if ok and res then return true end
    ok, res = pcall(function() return mpi:SetMetadata("Shot", value) end)
    return ok and res == true
end


-- Function to clear 'Shot' metadata (kept for direct callers; Main overwrites in place).
function ClearShotMetadata(itemList)
    local items = itemList or GetOrderedTimelineItems()
    local clearedCount = 0
    print("Clearing 'Shot' metadata values...")
    for _, itemData in ipairs(items) do
        local timelineItem = itemData.item
        local mediaPoolItem = timelineItem:GetMediaPoolItem()
        if mediaPoolItem then
            local currentShot = mediaPoolItem:GetMetadata("Shot")
            if currentShot and currentShot ~= "" then
                if setShotMetadata(mediaPoolItem, "") then
                    clearedCount = clearedCount + 1
                else
                    print(string.format("  WARNING: Failed to clear Shot value '%s' from clip '%s'",
                        currentShot, mediaPoolItem:GetName()))
                end
            end
        end
    end
    print(string.format("Completed: Cleared Shot metadata from %d clips", clearedCount))
    return clearedCount
end


-- Restore TimelineItem names back to their Media Pool clip names.
function RestoreOriginalClipNames(itemList)
    local items = itemList or GetOrderedTimelineItems()
    local restoredCount = 0
    local skippedNoMedia = 0
    print("Restoring original clip names from Media Pool items...")
    for _, itemData in ipairs(items) do
        local timelineItem = itemData.item
        local mediaPoolItem = timelineItem:GetMediaPoolItem()
        if mediaPoolItem then
            local originalName = mediaPoolItem:GetName()
            if originalName and originalName ~= "" then
                if timelineItem:SetName(originalName) then
                    restoredCount = restoredCount + 1
                else
                    print(string.format("  WARNING: Failed to restore name for clip at T%d @ %d",
                        itemData.trackIndex, itemData.start))
                end
            end
        else
            skippedNoMedia = skippedNoMedia + 1
        end
    end
    print(string.format("Completed: Restored original names on %d clips", restoredCount))
    if skippedNoMedia > 0 then
        print(string.format("  Skipped %d item(s) without a Media Pool source (titles/generators).", skippedNoMedia))
    end
    return restoredCount
end


-- Restore Media Pool clip names back to their File Name clip property.
function RestoreMediaPoolFileNames(itemList)
    local items = itemList or GetOrderedTimelineItems()
    local restoredCount = 0
    local skippedNoFileName = 0
    local seen = {}
    print("Restoring Media Pool clip names from File Name property...")
    for _, itemData in ipairs(items) do
        local timelineItem = itemData.item
        local mediaPoolItem = timelineItem:GetMediaPoolItem()
        if mediaPoolItem then
            local mpiKey = MediaPoolItemKey(mediaPoolItem)
            if not seen[mpiKey] then
                seen[mpiKey] = true
                local fileName = nil
                pcall(function() fileName = mediaPoolItem:GetClipProperty("File Name") end)
                if type(fileName) == "string" and fileName ~= "" then
                    if mediaPoolItem:SetName(fileName) then
                        restoredCount = restoredCount + 1
                    else
                        print(string.format("  WARNING: Failed to restore Media Pool name for '%s' -> '%s'",
                            mediaPoolItem:GetName() or "?", fileName))
                    end
                else
                    skippedNoFileName = skippedNoFileName + 1
                end
            end
        else
            skippedNoFileName = skippedNoFileName + 1
        end
    end
    print(string.format("Completed: Restored File Name on %d Media Pool clip(s)", restoredCount))
    if skippedNoFileName > 0 then
        print(string.format("  Skipped %d item(s) without a File Name clip property.", skippedNoFileName))
    end
    return restoredCount
end


local function hasSetNameAPI(tl)
    if not tl then return true end
    local trackCount = 0
    pcall(function() trackCount = tl:GetTrackCount("video") or 0 end)
    for trackIndex = 1, trackCount do
        local trackItems = nil
        pcall(function() trackItems = tl:GetItemListInTrack("video", trackIndex) end)
        if type(trackItems) == "table" and #trackItems > 0 then
            for _, item in ipairs(trackItems) do
                if item ~= nil then
                    local present = false
                    pcall(function() present = (item.SetName ~= nil) end)
                    return present
                end
            end
        end
    end
    return true
end


function NormalizeFilePath(fp)
    if type(fp) ~= "string" then return "" end
    return fp:gsub("\\", "/"):lower()
end


-- Non-blocking live progress dialog using Fusion UIDispatcher:StepLoop().
-- Falls back cleanly to a no-op stub when UIManager is unavailable (e.g. headless tests).
function CreateProgressWindow(title)
    local noop = {
        Update = function() end,
        IsCanceled = function() return false end,
        FinishWithWarning = function() end,
        Close = function() end,
    }
    if not fusion or not fusion.UIManager or not bmd or not bmd.UIDispatcher then
        return noop
    end

    local ui = fusion.UIManager
    local okSetup, disp, win, itm = pcall(function()
        local d = bmd.UIDispatcher(ui)
        if not d or not d.AddWindow then return nil, nil, nil end
        local w = d:AddWindow({
            WindowTitle = title or ("Shot Numbering (v" .. SCRIPT_VERSION .. ") — Working..."),
            ID = "ShotNumberingProgressWin",
            Geometry = { 160, 160, 520, 235 },
            WindowFlags = { Window = true, WindowStaysOnTopHint = true },
            Spacing = 8,
            ui:VGroup{ ID = "root", Weight = 1.0,
                ui:Label{ ID = "TitleLabel", Text = "<b>Shot Numbering in Progress</b>" },
                ui:Label{ ID = "PhaseLabel", Text = "Initializing...", WordWrap = true },
                ui:Slider{ ID = "ProgressBar", Value = 0, Minimum = 0, Maximum = 100, Enabled = false },
                ui:Label{ ID = "DetailLabel", Text = "", WordWrap = true },
                ui:Label{ ID = "WarnLabel", Text = "Please wait — do not interact with Resolve until finished.", WordWrap = true },
                ui:HGroup{ Weight = 0,
                    ui:HGap(0, 1),
                    ui:Button{ ID = "CancelButton", Text = "Cancel", Weight = 0 }
                }
            }
        })
        if not w then return nil, nil, nil end
        local items = w:GetItems()
        return d, w, items
    end)

    if not okSetup or not disp or not win or not itm then
        return noop
    end

    local canceled = false
    local closed = false

    local function markCanceled()
        if canceled then return end
        canceled = true
        pcall(function()
            itm.CancelButton.Enabled = false
            itm.CancelButton.Text = "Canceling safely..."
            itm.PhaseLabel.Text = "Canceling safely and restoring Media Pool..."
        end)
    end

    pcall(function()
        win.On.CancelButton.Clicked = function(ev) markCanceled() end
        win.On.ShotNumberingProgressWin.Close = function(ev) markCanceled() end
        win:Show()
        if disp.StepLoop then disp:StepLoop() end
    end)

    local handle = {}
    function handle:Update(pct, phaseText, detailText)
        if closed then return end
        pcall(function()
            if pct ~= nil then
                local v = math.floor(tonumber(pct) or 0)
                if v < 0 then v = 0 elseif v > 100 then v = 100 end
                itm.ProgressBar.Value = v
            end
            if phaseText ~= nil and not canceled then
                itm.PhaseLabel.Text = tostring(phaseText)
            end
            if detailText ~= nil then
                itm.DetailLabel.Text = tostring(detailText)
            end
            if disp.StepLoop then disp:StepLoop() end
        end)
    end
    function handle:IsCanceled()
        if not closed then
            pcall(function()
                if disp.StepLoop then disp:StepLoop() end
            end)
        end
        return canceled
    end
    function handle:FinishWithWarning(headerText, detailText)
        if closed then return end
        pcall(function()
            itm.TitleLabel.Text = "<b>Shot Numbering Completed with Warnings</b>"
            itm.ProgressBar.Value = 100
            itm.PhaseLabel.Text = tostring(headerText or "Some clips could not be duplicated.")
            itm.DetailLabel.Text = tostring(detailText or "")
            itm.WarnLabel.Text = "Check Workspace > Console for full details."
            itm.CancelButton.Enabled = true
            itm.CancelButton.Text = "Close"
            win.On.CancelButton.Clicked = function(ev) disp:ExitLoop() end
            win.On.ShotNumberingProgressWin.Close = function(ev) disp:ExitLoop() end
            if disp.StepLoop then disp:StepLoop() end
            disp:RunLoop()
        end)
        self:Close()
    end
    function handle:Close()
        if closed then return end
        closed = true
        pcall(function() win:Hide() end)
    end
    return handle
end


-- Convert a Resolve 'File Path' into an ImportMedia argument.
-- Image sequences like "plate.[1001-1100].exr" become { FilePath = "plate.%04d.exr", StartIndex = 1001, EndIndex = 1100 }.
-- Standard media files return the path string directly (Resolve 21.2 ImportMedia rejects { FilePath = path } without StartIndex/EndIndex).
function BuildImportClipInfo(filePath)
    if type(filePath) ~= "string" or filePath == "" then
        return nil, false
    end
    local pre, firstStr, lastStr, post = filePath:match("^(.-)%[(%d+)%-(%d+)%](.*)$")
    if pre and firstStr and lastStr then
        local pad = math.max(#firstStr, #lastStr)
        local pattern = pre .. "%0" .. tostring(pad) .. "d" .. (post or "")
        return {
            FilePath = pattern,
            StartIndex = tonumber(firstStr),
            EndIndex = tonumber(lastStr),
        }, true
    end
    return filePath, false
end


local function buildFolderCache(mp, cache, folder, depth)
    depth = depth or 0
    if folder == nil or depth > 32 then return end
    local clips = nil
    pcall(function() clips = folder:GetClipList() end)
    if type(clips) == "table" then
        for k, clip in pairs(clips) do
            if k ~= "__flags" and (type(clip) == "userdata" or type(clip) == "table") then
                local k = MediaPoolItemKey(clip)
                if k then cache[k] = folder end
            end
        end
    end
    local subs = nil
    pcall(function() subs = folder:GetSubFolderList() end)
    if type(subs) == "table" then
        for k, sub in pairs(subs) do
            if k ~= "__flags" and (type(sub) == "userdata" or type(sub) == "table") then
                buildFolderCache(mp, cache, sub, depth + 1)
            end
        end
    end
end


function FindParentFolder(mp, mpi, folderCache)
    if mpi == nil then return nil end
    local folder = nil
    pcall(function() folder = mpi:GetParentFolder() end)
    if folder ~= nil then
        return folder
    end
    folderCache = folderCache or {}
    local key = MediaPoolItemKey(mpi)
    if key and folderCache[key] then
        return folderCache[key]
    end
    if mp and not folderCache._built then
        folderCache._built = true
        local root = nil
        pcall(function() root = mp:GetRootFolder() end)
        if root then
            buildFolderCache(mp, folderCache, root, 0)
        end
        if key and folderCache[key] then
            return folderCache[key]
        end
    end
    if mp then
        pcall(function() folder = mp:GetCurrentFolder() end)
        if folder == nil then
            pcall(function() folder = mp:GetRootFolder() end)
        end
    end
    return folder
end


-- Find an existing subfolder by name or create it under baseFolder (idempotent;
-- MediaPool:AddSubFolder creates duplicate bins if called without checking first).
function FindOrCreateSubFolder(mp, baseFolder, name)
    if not mp or not baseFolder then return nil, false end
    local subs = nil
    pcall(function() subs = baseFolder:GetSubFolderList() end)
    if type(subs) == "table" then
        for k, sub in pairs(subs) do
            if k ~= "__flags" and (type(sub) == "userdata" or type(sub) == "table") then
                local subName = nil
                pcall(function() subName = sub:GetName() end)
                if subName == name then
                    return sub, false
                end
            end
        end
    end
    local created = nil
    pcall(function() created = mp:AddSubFolder(baseFolder, name) end)
    return created, (created ~= nil)
end


local function getClipPropertiesSkipEmpty(mpi)
    local props = nil
    local ok = pcall(function() props = mpi:GetClipProperty(nil, { skipEmpty = true }) end)
    if ok and type(props) == "table" then return props end
    pcall(function() props = mpi:GetClipProperty() end)
    return props
end

function BuildSourceSnapshot(srcMpi)
    if srcMpi == nil then return nil end

    local props = getClipPropertiesSkipEmpty(srcMpi)
    if type(props) ~= "table" then
        props = {}
        pcall(function() props["File Path"] = srcMpi:GetClipProperty("File Path") end)
        pcall(function() props["File Name"] = srcMpi:GetClipProperty("File Name") end)
        pcall(function() props["Type"] = srcMpi:GetClipProperty("Type") end)
        pcall(function() props["Proxy Media Path"] = srcMpi:GetClipProperty("Proxy Media Path") end)
        for _, propName in ipairs(CLONE_CLIP_PROPERTIES) do
            pcall(function() props[propName] = srcMpi:GetClipProperty(propName) end)
        end
    end

    local meta = nil
    pcall(function() meta = srcMpi:GetMetadata() end)
    if type(meta) ~= "table" then meta = {} end

    local thirdMeta = nil
    pcall(function() thirdMeta = srcMpi:GetThirdPartyMetadata() end)
    if type(thirdMeta) ~= "table" then thirdMeta = {} end

    local name = nil
    pcall(function() name = srcMpi:GetName() end)

    local color = nil
    pcall(function() color = srcMpi:GetClipColor() end)

    local flags = nil
    pcall(function() flags = srcMpi:GetFlagList() end)

    local audioMap = nil
    pcall(function() audioMap = srcMpi:GetAudioMapping() end)

    return {
        props = props,
        meta = meta,
        thirdMeta = thirdMeta,
        name = name,
        color = color,
        flags = flags,
        audioMap = audioMap,
    }
end


function CanDuplicateItem(timelineItem, mediaPoolItem, itemData, trackTransitions, srcProps)
    if timelineItem == nil or mediaPoolItem == nil then
        return false, "no Media Pool item"
    end

    local filePath = nil
    local clipType = nil
    if type(srcProps) == "table" then
        filePath = srcProps["File Path"]
        clipType = srcProps["Type"]
    else
        pcall(function() filePath = mediaPoolItem:GetClipProperty("File Path") end)
        pcall(function() clipType = mediaPoolItem:GetClipProperty("Type") end)
    end

    if type(filePath) ~= "string" or filePath == "" then
        return false, "clip has no source File Path (generator, compound, or offline)"
    end

    if type(clipType) == "string" and NON_DUPLICABLE_CLIP_TYPES[clipType:lower()] then
        return false, string.format("unsupported clip type '%s'", clipType)
    end

    local nestedTl = nil
    pcall(function() nestedTl = mediaPoolItem:GetTimeline() end)
    if nestedTl ~= nil then
        return false, "nested timeline clips cannot be duplicated"
    end

    local nestedCc = nil
    pcall(function()
        if timelineItem.GetCompoundClip ~= nil then nestedCc = timelineItem:GetCompoundClip() end
    end)
    if nestedCc == nil then
        pcall(function()
            if mediaPoolItem.GetCompoundClip ~= nil then nestedCc = mediaPoolItem:GetCompoundClip() end
        end)
    end
    if nestedCc ~= nil then
        return false, "compound clips cannot be duplicated"
    end

    local hasTakeApi = false
    pcall(function()
        hasTakeApi = (timelineItem.AddTake ~= nil
            and timelineItem.GetTakesCount ~= nil
            and timelineItem.SelectTakeByIndex ~= nil
            and timelineItem.FinalizeTake ~= nil)
    end)
    if not hasTakeApi then
        return false, "Take Selector API unavailable on this Resolve build"
    end

    local takesCount = 0
    pcall(function() takesCount = timelineItem:GetTakesCount() or 0 end)
    if takesCount > 0 then
        return false, "clip already uses a Take Selector"
    end

    local speedPct = nil
    pcall(function()
        local spd = timelineItem:GetSpeed()
        if type(spd) == "table" and spd.Percentage ~= nil then
            speedPct = tonumber(spd.Percentage)
        end
    end)
    if speedPct ~= nil and math.abs(speedPct - 100.0) > 0.01 then
        return false, string.format("clip has a speed change (%.1f%%)", speedPct)
    end

    if HasAdjacentTransition(timelineItem, itemData, trackTransitions) then
        return false, "clip touches a transition (swapping takes would remove the transition)"
    end

    return true, nil
end


function CloneMediaPoolItemAttributes(srcMpi, dstMpi, opts, srcSnapshot)
    if srcMpi == nil or dstMpi == nil then return end
    opts = opts or {}
    local snap = srcSnapshot or BuildSourceSnapshot(srcMpi)
    if not snap then return end

    local srcProps = snap.props or {}
    local srcMeta = snap.meta or {}
    local srcThird = snap.thirdMeta or {}

    -- Clone standard metadata in one batched SetMetadata(table) call where supported.
    local dstMeta = nil
    pcall(function() dstMeta = dstMpi:GetMetadata() end)
    if type(dstMeta) ~= "table" then dstMeta = {} end

    local metaDiff = {}
    local hasMetaDiff = false
    for k, v in pairs(srcMeta) do
        if type(k) == "string" and type(v) == "string" and v ~= "" then
            if not (opts.skipShotMetadata and k == "Shot") and dstMeta[k] ~= v then
                metaDiff[k] = v
                hasMetaDiff = true
            end
        end
    end
    if hasMetaDiff then
        local okDict = false
        pcall(function() okDict = (dstMpi:SetMetadata(metaDiff) == true) end)
        if not okDict then
            for k, v in pairs(metaDiff) do
                pcall(function() dstMpi:SetMetadata(k, v) end)
            end
        end
    end

    -- Clone third-party metadata only if source has non-empty entries.
    local thirdDiff = {}
    local hasThirdDiff = false
    for k, v in pairs(srcThird) do
        if type(k) == "string" and type(v) == "string" and v ~= "" then
            thirdDiff[k] = v
            hasThirdDiff = true
        end
    end
    if hasThirdDiff then
        local okDict = false
        pcall(function() okDict = (dstMpi:SetThirdPartyMetadata(thirdDiff) == true) end)
        if not okDict then
            for k, v in pairs(thirdDiff) do
                pcall(function() dstMpi:SetThirdPartyMetadata(k, v) end)
            end
        end
    end

    -- Read destination clip properties once (skipEmpty when supported) and only write diffs.
    local dstProps = getClipPropertiesSkipEmpty(dstMpi)
    local hasDstPropsTable = (type(dstProps) == "table")

    for _, propName in ipairs(CLONE_CLIP_PROPERTIES) do
        local srcVal = srcProps[propName]
        if srcVal ~= nil and tostring(srcVal) ~= "" then
            local dstVal = hasDstPropsTable and dstProps[propName] or nil
            if not hasDstPropsTable then
                pcall(function() dstVal = dstMpi:GetClipProperty(propName) end)
            end
            if tostring(srcVal) ~= tostring(dstVal) then
                pcall(function() dstMpi:SetClipProperty(propName, srcVal) end)
            end
        end
    end

    -- Copy display clip name in Shot metadata mode so the duplicate looks identical until numbered/renamed.
    if opts.copyClipName and type(snap.name) == "string" and snap.name ~= "" then
        local dstName = nil
        pcall(function() dstName = dstMpi:GetName() end)
        if dstName ~= snap.name then
            pcall(function() dstMpi:SetName(snap.name) end)
        end
    end

    -- Copy clip color.
    if type(snap.color) == "string" and snap.color ~= "" then
        pcall(function() dstMpi:SetClipColor(snap.color) end)
    end

    -- Copy flags.
    if type(snap.flags) == "table" then
        for _, flagColor in pairs(snap.flags) do
            if type(flagColor) == "string" and flagColor ~= "" then
                pcall(function() dstMpi:AddFlag(flagColor) end)
            end
        end
    end

    -- Copy proxy media link if present and different.
    local srcProxy = srcProps["Proxy Media Path"]
    if type(srcProxy) == "string" and srcProxy ~= "" then
        local dstProxy = hasDstPropsTable and dstProps["Proxy Media Path"] or nil
        if not hasDstPropsTable then
            pcall(function() dstProxy = dstMpi:GetClipProperty("Proxy Media Path") end)
        end
        if srcProxy ~= dstProxy then
            pcall(function() dstMpi:LinkProxyMedia(srcProxy) end)
        end
    end

    -- Copy audio channel mapping if customized.
    if type(snap.audioMap) == "string" and snap.audioMap ~= "" then
        local dstMap = nil
        pcall(function() dstMap = dstMpi:GetAudioMapping() end)
        if snap.audioMap ~= dstMap then
            pcall(function() dstMpi:SetAudioMapping(snap.audioMap) end)
        end
    end
end


local function folderKey(folder)
    if folder == nil then return nil end
    local uid = nil
    pcall(function() uid = folder:GetUniqueId() end)
    if uid ~= nil and uid ~= "" then
        return "fuid:" .. tostring(uid)
    end
    return folder
end


function CreateTempStagingFolder(mp)
    if not mp then return nil end
    local root = nil
    pcall(function() root = mp:GetRootFolder() end)
    if not root then return nil end

    local existing = {}
    local subs = nil
    pcall(function() subs = root:GetSubFolderList() end)
    if type(subs) == "table" then
        for k, sub in pairs(subs) do
            if k ~= "__flags" and (type(sub) == "userdata" or type(sub) == "table") then
                local nm = nil
                pcall(function() nm = sub:GetName() end)
                if type(nm) == "string" and nm ~= "" then
                    existing[nm] = true
                end
            end
        end
    end

    local baseName = "_ShotNumbering_Staging"
    local candidate = baseName
    local idx = 2
    while existing[candidate] do
        candidate = baseName .. "_" .. tostring(idx)
        idx = idx + 1
    end

    local created = nil
    pcall(function() created = mp:AddSubFolder(root, candidate) end)
    return created
end


-- Import a brand-new MediaPoolItem backed by `srcMpi`'s source file.
-- Tries the source clip's own bin first; if Resolve deduplicates in-bin (21.2),
-- imports into a staging subfolder ("Shot Duplicates") and moves the new item
-- back into the source clip's bin (or leaves it in the subfolder if MoveClips fails).
function DuplicateMediaPoolItem(mp, srcMpi, opts, folderCache, srcSnapshot)
    if not mp then return nil, "MediaPool handle unavailable" end
    if not srcMpi then return nil, "source MediaPoolItem is nil" end

    local filePath = nil
    if srcSnapshot and srcSnapshot.props then
        filePath = srcSnapshot.props["File Path"]
    else
        pcall(function() filePath = srcMpi:GetClipProperty("File Path") end)
    end
    local importArg, isSeq = BuildImportClipInfo(filePath)
    if not importArg then
        return nil, "source clip has no File Path"
    end

    local origFolder = nil
    pcall(function() origFolder = mp:GetCurrentFolder() end)
    local function restoreCurrentFolder()
        if origFolder ~= nil then
            pcall(function() mp:SetCurrentFolder(origFolder) end)
        end
    end

    local srcKey = MediaPoolItemKey(srcMpi)
    local parentFolder = FindParentFolder(mp, srcMpi, folderCache)
    if parentFolder == nil then
        restoreCurrentFolder()
        return nil, "could not locate parent Media Pool bin"
    end

    local function collectFolderKeys(folder)
        local keys = {}
        if srcKey then keys[srcKey] = true end
        local clips = nil
        pcall(function() clips = folder:GetClipList() end)
        if type(clips) == "table" then
            for k, c in pairs(clips) do
                if k ~= "__flags" and (type(c) == "userdata" or type(c) == "table") then
                    local ck = MediaPoolItemKey(c)
                    if ck then keys[ck] = true end
                end
            end
        end
        return keys
    end

    local function tryImportInto(folder)
        pcall(function() mp:SetCurrentFolder(folder) end)
        local existingKeys = collectFolderKeys(folder)
        local imported = nil
        pcall(function() imported = mp:ImportMedia({ importArg }) end)
        if (type(imported) ~= "table" or #imported == 0) and not isSeq then
            pcall(function() imported = mp:ImportMedia({ { FilePath = filePath } }) end)
        end
        if type(imported) == "table" then
            for k, cand in pairs(imported) do
                if k ~= "__flags" and (type(cand) == "userdata" or type(cand) == "table") then
                    local ck = MediaPoolItemKey(cand)
                    if ck and not existingKeys[ck] then
                        return cand
                    end
                end
            end
        end
        return nil
    end

    local dupMpi = tryImportInto(parentFolder)
    local destFolder = parentFolder
    local placementNote = "same bin"

    if dupMpi == nil then
        for attempt = 1, 50 do
            local subName = (attempt == 1) and "Shot Duplicates"
                or ("Shot Duplicates " .. tostring(attempt))
            local subFolder, createdSub = FindOrCreateSubFolder(mp, parentFolder, subName)
            if subFolder then
                dupMpi = tryImportInto(subFolder)
                if dupMpi then
                    local moved = false
                    pcall(function() moved = (mp:MoveClips({ dupMpi }, parentFolder) == true) end)
                    if moved then
                        destFolder = parentFolder
                        placementNote = "same bin"
                        if createdSub then
                            local rem = nil
                            pcall(function() rem = subFolder:GetClipList() end)
                            if type(rem) == "table" and #rem == 0 then
                                pcall(function() mp:DeleteFolders({ subFolder }) end)
                            end
                        end
                    else
                        destFolder = subFolder
                        placementNote = string.format("subfolder '%s'", subName)
                    end
                    break
                end
            end
        end
    end

    if dupMpi == nil then
        restoreCurrentFolder()
        return nil, "Resolve could not create a distinct Media Pool entry"
    end

    if folderCache then
        local dupKey = MediaPoolItemKey(dupMpi)
        if dupKey then folderCache[dupKey] = destFolder end
    end

    CloneMediaPoolItemAttributes(srcMpi, dupMpi, opts, srcSnapshot)
    restoreCurrentFolder()
    return dupMpi, placementNote
end


-- Match imported MediaPoolItem objects back to wave jobs by normalized File Path
-- (with a unique lowercased File Name fallback), skipping any key in `existingKeys`.
local function matchImportedToJobs(imported, jobs, existingKeys)
    if type(imported) ~= "table" or #jobs == 0 then return end

    local unclaimed = {}
    for idx, cand in pairs(imported) do
        if idx ~= "__flags" and (type(cand) == "userdata" or type(cand) == "table") then
            local k = MediaPoolItemKey(cand)
            if k and not existingKeys[k] then
                local fp, fn = nil, nil
                pcall(function() fp = cand:GetClipProperty("File Path") end)
                pcall(function() fn = cand:GetClipProperty("File Name") end)
                local entry = {
                    item = cand,
                    key = k,
                    normPath = NormalizeFilePath(fp),
                    fileNameLower = (type(fn) == "string") and fn:lower() or "",
                    used = false,
                }
                table.insert(unclaimed, entry)
            end
        end
    end

    -- Pass 1: exact normalized File Path match
    for _, job in ipairs(jobs) do
        if not job.dupMpi and job.normPath ~= "" then
            for _, cand in ipairs(unclaimed) do
                if not cand.used and cand.normPath == job.normPath then
                    job.dupMpi = cand.item
                    cand.used = true
                    existingKeys[cand.key] = true
                    break
                end
            end
        end
    end

    -- Pass 2: unique lowercased File Name match
    local nameCounts = {}
    for _, job in ipairs(jobs) do
        if not job.dupMpi and job.fileNameLower ~= "" then
            nameCounts[job.fileNameLower] = (nameCounts[job.fileNameLower] or 0) + 1
        end
    end
    for _, job in ipairs(jobs) do
        if not job.dupMpi and job.fileNameLower ~= "" and nameCounts[job.fileNameLower] == 1 then
            for _, cand in ipairs(unclaimed) do
                if not cand.used and cand.fileNameLower == job.fileNameLower then
                    job.dupMpi = cand.item
                    cand.used = true
                    existingKeys[cand.key] = true
                    break
                end
            end
        end
    end

    -- Pass 2.5: sequence-range-stripped path match for unique unmatched jobs
    local strippedCounts = {}
    for _, job in ipairs(jobs) do
        if not job.dupMpi and job.normPath ~= "" then
            local sp = job.normPath:gsub("%[%d+%-%d+%]", "")
            if sp ~= "" then
                strippedCounts[sp] = (strippedCounts[sp] or 0) + 1
            end
        end
    end
    for _, job in ipairs(jobs) do
        if not job.dupMpi and job.normPath ~= "" then
            local sp = job.normPath:gsub("%[%d+%-%d+%]", "")
            if sp ~= "" and strippedCounts[sp] == 1 then
                for _, cand in ipairs(unclaimed) do
                    if not cand.used and cand.normPath:gsub("%[%d+%-%d+%]", "") == sp then
                        job.dupMpi = cand.item
                        cand.used = true
                        existingKeys[cand.key] = true
                        break
                    end
                end
            end
        end
    end

    -- Pass 3: 1 unmatched job & 1 unclaimed candidate regardless of total wave size
    local unmatchedJobs = {}
    for _, job in ipairs(jobs) do
        if not job.dupMpi then table.insert(unmatchedJobs, job) end
    end
    local rem = {}
    for _, cand in ipairs(unclaimed) do
        if not cand.used then table.insert(rem, cand) end
    end
    if #unmatchedJobs == 1 and #rem == 1 then
        unmatchedJobs[1].dupMpi = rem[1].item
        rem[1].used = true
        existingKeys[rem[1].key] = true
    end
end


-- Create duplicates for all `dupJobs` in minimal waves with only 2 total bin switches
-- (once into a single staging folder, once back to the user's original bin).
function BatchDuplicateMediaPoolItems(mp, dupJobs, opts, folderCache, sourceSnapshots, progress)
    if not mp or type(dupJobs) ~= "table" or #dupJobs == 0 then return end

    -- Group jobs into waves so no two jobs in the same wave share a source File Path.
    local waves = {}
    local countByPath = {}
    for _, job in ipairs(dupJobs) do
        local k = (job.normPath and job.normPath ~= "") and job.normPath or ("__job_" .. tostring(job.workIdx))
        local wIdx = (countByPath[k] or 0) + 1
        countByPath[k] = wIdx
        if not waves[wIdx] then waves[wIdx] = {} end
        table.insert(waves[wIdx], job)
    end

    local origFolder = nil
    pcall(function() origFolder = mp:GetCurrentFolder() end)

    local stagingFolder = CreateTempStagingFolder(mp)
    if not stagingFolder then
        -- Fallback: process sequentially via DuplicateMediaPoolItem
        for idx, job in ipairs(dupJobs) do
            if progress and progress:IsCanceled() then break end
            if progress then
                progress:Update(10 + math.floor(45 * idx / #dupJobs),
                    string.format("Duplicating Media Pool clips (%d/%d)...", idx, #dupJobs),
                    job.clipName)
            end
            local d, noteOrErr = DuplicateMediaPoolItem(mp, job.srcMpi, opts, folderCache, sourceSnapshots[job.srcKey])
            if d then
                job.dupMpi = d
                job.placementNote = noteOrErr
            else
                job.errReason = noteOrErr
            end
        end
        if origFolder ~= nil then
            pcall(function() mp:SetCurrentFolder(origFolder) end)
        end
        return
    end

    -- Bin Switch #1: move to staging once for all waves.
    pcall(function() mp:SetCurrentFolder(stagingFolder) end)

    local moveClipsBroken = false
    local doneJobs = 0
    local totalJobs = #dupJobs

    for wIdx, waveJobs in ipairs(waves) do
        if progress and progress:IsCanceled() then break end

        if progress then
            progress:Update(10 + math.floor(45 * doneJobs / totalJobs),
                string.format("Importing duplicate Media Pool clips (wave %d/%d)...", wIdx, #waves),
                string.format("%d clip(s) in wave", #waveJobs))
        end

        if moveClipsBroken then
            for _, job in ipairs(waveJobs) do
                if progress and progress:IsCanceled() then break end
                local d, noteOrErr = DuplicateMediaPoolItem(mp, job.srcMpi, opts, folderCache, sourceSnapshots[job.srcKey])
                if d then
                    job.dupMpi = d
                    job.placementNote = noteOrErr
                else
                    job.errReason = noteOrErr
                end
                doneJobs = doneJobs + 1
                if progress then
                    progress:Update(10 + math.floor(45 * doneJobs / totalJobs),
                        string.format("Duplicating Media Pool clips (%d/%d)...", doneJobs, totalJobs),
                        job.clipName)
                end
            end
        else
            local existingKeys = {}
            local stageClips = nil
            pcall(function() stageClips = stagingFolder:GetClipList() end)
            if type(stageClips) == "table" then
                for idx, c in pairs(stageClips) do
                    if idx ~= "__flags" and (type(c) == "userdata" or type(c) == "table") then
                        local k = MediaPoolItemKey(c)
                        if k then existingKeys[k] = true end
                    end
                end
            end
            for _, job in ipairs(waveJobs) do
                if job.srcKey then existingKeys[job.srcKey] = true end
            end

            local singleJobs = {}
            local singleArgs = {}
            local seqJobs = {}
            local seqArgs = {}
            for _, job in ipairs(waveJobs) do
                if job.isSeq then
                    table.insert(seqJobs, job)
                    table.insert(seqArgs, job.importArg)
                else
                    table.insert(singleJobs, job)
                    table.insert(singleArgs, job.importArg)
                end
            end

            if #singleArgs > 0 then
                local importedSingle = nil
                pcall(function() importedSingle = mp:ImportMedia(singleArgs) end)
                matchImportedToJobs(importedSingle, singleJobs, existingKeys)
                -- Per-job fallback if Resolve rejected batch or required dict { FilePath = ... }
                for _, job in ipairs(singleJobs) do
                    if not job.dupMpi then
                        local retry = nil
                        pcall(function() retry = mp:ImportMedia({ job.importArg }) end)
                        if type(retry) ~= "table" or #retry == 0 then
                            pcall(function() retry = mp:ImportMedia({ { FilePath = job.filePath } }) end)
                        end
                        matchImportedToJobs(retry, { job }, existingKeys)
                    end
                end
            end

            if #seqArgs > 0 then
                local importedSeq = nil
                pcall(function() importedSeq = mp:ImportMedia(seqArgs) end)
                matchImportedToJobs(importedSeq, seqJobs, existingKeys)
                for _, job in ipairs(seqJobs) do
                    if not job.dupMpi then
                        local retry = nil
                        pcall(function() retry = mp:ImportMedia({ job.importArg }) end)
                        matchImportedToJobs(retry, { job }, existingKeys)
                    end
                end
            end

            -- Group newly created duplicates by parent bin and batch MoveClips (no bin switch needed).
            local destGroups = {}
            local destOrder = {}
            for _, job in ipairs(waveJobs) do
                if job.dupMpi then
                    if job.parentFolder then
                        local fk = folderKey(job.parentFolder)
                        if not destGroups[fk] then
                            destGroups[fk] = { folder = job.parentFolder, clips = {}, jobs = {} }
                            table.insert(destOrder, fk)
                        end
                        table.insert(destGroups[fk].clips, job.dupMpi)
                        table.insert(destGroups[fk].jobs, job)
                    else
                        job.placementNote = "staging bin"
                    end
                else
                    job.errReason = "Resolve did not create a distinct Media Pool entry"
                end
            end

            for _, fk in ipairs(destOrder) do
                local grp = destGroups[fk]
                local moved = false
                pcall(function() moved = (mp:MoveClips(grp.clips, grp.folder) == true) end)
                if moved then
                    for _, job in ipairs(grp.jobs) do
                        job.placementNote = "same bin"
                        if folderCache then
                            local dk = MediaPoolItemKey(job.dupMpi)
                            if dk then folderCache[dk] = grp.folder end
                        end
                    end
                else
                    -- MoveClips failed: clean up staging copies and fall back to per-bin Shot Duplicates subfolder.
                    pcall(function() mp:DeleteClips(grp.clips) end)
                    moveClipsBroken = true
                    for _, job in ipairs(grp.jobs) do
                        job.dupMpi = nil
                        if not (progress and progress:IsCanceled()) then
                            local d, noteOrErr = DuplicateMediaPoolItem(mp, job.srcMpi, opts, folderCache, sourceSnapshots[job.srcKey])
                            if d then
                                job.dupMpi = d
                                job.placementNote = noteOrErr
                                job._clonedInFallback = true
                            else
                                job.errReason = noteOrErr
                            end
                        end
                    end
                    -- Ensure we stay in staging if more waves existed (actually moveClipsBroken skips staging on later waves).
                end
            end

            -- Delete any unexpected leftover clips in staging so the next wave starts empty,
            -- excluding any clip intentionally left in staging via "staging bin" fallback.
            local leftovers = nil
            pcall(function() leftovers = stagingFolder:GetClipList() end)
            if type(leftovers) == "table" and #leftovers > 0 then
                local claimedStagingKeys = {}
                for _, j in ipairs(dupJobs) do
                    if j.dupMpi ~= nil and j.placementNote == "staging bin" then
                        local dk = MediaPoolItemKey(j.dupMpi)
                        if dk then claimedStagingKeys[dk] = true end
                    end
                end
                local toDelete = {}
                for _, c in ipairs(leftovers) do
                    local ck = MediaPoolItemKey(c)
                    if not (ck and claimedStagingKeys[ck]) then
                        table.insert(toDelete, c)
                    end
                end
                if #toDelete > 0 then
                    pcall(function() mp:DeleteClips(toDelete) end)
                end
            end

            -- Clone attributes onto wave duplicates using cached source snapshots.
            for _, job in ipairs(waveJobs) do
                if progress and progress:IsCanceled() then break end
                if job.dupMpi and not job._clonedInFallback then
                    if not moveClipsBroken then
                        CloneMediaPoolItemAttributes(job.srcMpi, job.dupMpi, opts, sourceSnapshots[job.srcKey])
                    else
                        -- Any group that moved cleanly before moveClipsBroken hit still needs cloning unless already cloned in fallback
                        if job.placementNote == "same bin" then
                            CloneMediaPoolItemAttributes(job.srcMpi, job.dupMpi, opts, sourceSnapshots[job.srcKey])
                        end
                    end
                end
                doneJobs = doneJobs + 1
                if progress then
                    progress:Update(10 + math.floor(45 * doneJobs / totalJobs),
                        string.format("Preparing duplicates (%d/%d)...", doneJobs, totalJobs),
                        job.clipName)
                end
            end
        end
    end

    -- Bin Switch #2: restore original folder and delete empty staging folder once.
    if origFolder ~= nil then
        pcall(function() mp:SetCurrentFolder(origFolder) end)
    end
    local rem = nil
    pcall(function() rem = stagingFolder:GetClipList() end)
    if type(rem) == "table" and #rem == 0 then
        pcall(function() mp:DeleteFolders({ stagingFolder }) end)
    end
end


-- Swap `timelineItem` in place onto `dupMpi` using Resolve's Take Selector API.
-- Preserves grade, color versions, Fusion comps, transform/crop, markers, linked audio,
-- and enabled state; explicitly restores clip color, flags, and custom clip name.
function SwapTimelineItemSource(timelineItem, dupMpi, origMpi, preserveCustomName)
    if timelineItem == nil or dupMpi == nil then
        return false, "missing timeline item or duplicate MediaPoolItem"
    end

    local snapColor, snapFlags, snapName = nil, nil, nil
    pcall(function() snapColor = timelineItem:GetClipColor() end)
    pcall(function() snapFlags = timelineItem:GetFlagList() end)
    pcall(function() snapName = timelineItem:GetName() end)
    local origMpiName = nil
    if origMpi then
        pcall(function() origMpiName = origMpi:GetName() end)
    end

    local leftOff, dur = nil, nil
    pcall(function()
        leftOff = timelineItem:GetLeftOffset()
        dur = timelineItem:GetDuration()
    end)

    local addOk = false
    if type(leftOff) == "number" and leftOff >= 0 and type(dur) == "number" and dur > 0 then
        local startF = math.floor(leftOff)
        local endF = math.floor(leftOff + dur - 1)
        pcall(function() addOk = (timelineItem:AddTake(dupMpi, startF, endF) == true) end)
    end
    if not addOk then
        pcall(function() addOk = (timelineItem:AddTake(dupMpi) == true) end)
    end

    if not addOk then
        return false, "AddTake rejected the clip"
    end

    local function rollbackTakeSelector(takeIdxToDelete)
        pcall(function() timelineItem:SelectTakeByIndex(1) end)
        if takeIdxToDelete and takeIdxToDelete >= 2 then
            pcall(function() timelineItem:DeleteTakeByIndex(takeIdxToDelete) end)
        end
        pcall(function() timelineItem:FinalizeTake() end)
    end

    local takesCount = 0
    pcall(function() takesCount = timelineItem:GetTakesCount() or 0 end)
    if takesCount < 2 then
        rollbackTakeSelector(nil)
        return false, "Take Selector did not register the duplicate take"
    end

    -- Align Take 2's source frame extents with Take 1 if they differ (e.g. non-standard container offset
    -- or image sequences where Take 1 uses 0-based offsets while Take 2 uses native StartIndex frames).
    local t1, t2 = nil, nil
    pcall(function() t1 = timelineItem:GetTakeByIndex(1) end)
    pcall(function() t2 = timelineItem:GetTakeByIndex(takesCount) end)
    if type(t1) == "table" and t1.startFrame ~= nil and t1.endFrame ~= nil then
        if type(t2) ~= "table" or t2.startFrame ~= t1.startFrame or t2.endFrame ~= t1.endFrame then
            local origT2Start = (type(t2) == "table" and type(t2.startFrame) == "number") and t2.startFrame or nil
            local delOk, reAddOk = false, false
            pcall(function() delOk = (timelineItem:DeleteTakeByIndex(takesCount) == true) end)
            if delOk then
                pcall(function() reAddOk = (timelineItem:AddTake(dupMpi, t1.startFrame, t1.endFrame) == true) end)
                if not reAddOk and origT2Start ~= nil and origT2Start > 0 then
                    pcall(function()
                        reAddOk = (timelineItem:AddTake(dupMpi, origT2Start + t1.startFrame, origT2Start + t1.endFrame) == true)
                    end)
                end
                pcall(function() takesCount = timelineItem:GetTakesCount() or 0 end)
            end
            if not delOk or not reAddOk or takesCount < 2 then
                rollbackTakeSelector(takesCount >= 2 and takesCount or nil)
                return false, "Failed to match original take source range"
            end
        end
    end

    local selOk = false
    pcall(function() selOk = (timelineItem:SelectTakeByIndex(takesCount) == true) end)
    if not selOk then
        rollbackTakeSelector(takesCount)
        return false, "SelectTakeByIndex failed"
    end

    local finOk = false
    pcall(function() finOk = (timelineItem:FinalizeTake() == true) end)
    if not finOk then
        rollbackTakeSelector(takesCount)
        return false, "FinalizeTake failed"
    end

    local swappedMpi = nil
    pcall(function() swappedMpi = timelineItem:GetMediaPoolItem() end)
    if MediaPoolItemKey(swappedMpi) ~= MediaPoolItemKey(dupMpi) then
        return false, "TimelineItem still references original MediaPoolItem after FinalizeTake"
    end

    -- Restore TimelineItem attributes that FinalizeTake clears.
    if type(snapColor) == "string" and snapColor ~= "" then
        pcall(function() timelineItem:SetClipColor(snapColor) end)
    end
    if type(snapFlags) == "table" then
        for _, fl in pairs(snapFlags) do
            if type(fl) == "string" and fl ~= "" then
                pcall(function() timelineItem:AddFlag(fl) end)
            end
        end
    end
    if preserveCustomName and type(snapName) == "string" and snapName ~= ""
            and origMpiName ~= nil and snapName ~= origMpiName then
        if timelineItem:GetName() ~= snapName then
            pcall(function() timelineItem:SetName(snapName) end)
        end
    end

    return true, nil
end


function MakeUniqueTimelineName(proj, baseName)
    baseName = (type(baseName) == "string" and baseName ~= "") and baseName or "Timeline"
    local existing = {}
    if proj then
        local tlCount = 0
        pcall(function() tlCount = proj:GetTimelineCount() or 0 end)
        for i = 1, tlCount do
            local tlObj = nil
            pcall(function() tlObj = proj:GetTimelineByIndex(i) end)
            if tlObj then
                local nm = nil
                pcall(function() nm = tlObj:GetName() end)
                if type(nm) == "string" and nm ~= "" then
                    existing[nm] = true
                end
            end
        end
    end
    local stem = baseName:gsub("_ShotNumbered_%d+$", ""):gsub("_ShotNumbered$", "")
    if stem == "" then stem = baseName end
    local candidate = stem .. "_ShotNumbered"
    if not existing[candidate] then
        return candidate
    end
    local n = 2
    while existing[candidate .. "_" .. tostring(n)] do
        n = n + 1
    end
    return candidate .. "_" .. tostring(n)
end


function DuplicateWorkingTimeline(proj, origTl, origItems, selectedOnly, skipDisabled)
    if origTl == nil then
        return nil, nil, nil, false, "missing active timeline"
    end
    local hasDupApi = false
    pcall(function() hasDupApi = (origTl.DuplicateTimeline ~= nil) end)
    if not hasDupApi then
        print("NOTE: Timeline:DuplicateTimeline() unavailable; working on active timeline.")
        return origTl, origItems, selectedOnly, false, nil
    end

    local origName = nil
    pcall(function() origName = origTl:GetName() end)
    local dupName = MakeUniqueTimelineName(proj, origName or "Timeline")
    local dupTl = nil
    pcall(function() dupTl = origTl:DuplicateTimeline(dupName) end)
    if dupTl == nil then
        pcall(function() dupTl = origTl:DuplicateTimeline() end)
    end
    if dupTl == nil then
        return nil, nil, nil, false, "Timeline:DuplicateTimeline() failed"
    end

    if proj then
        pcall(function() proj:SetCurrentTimeline(dupTl) end)
    end

    local dupItems = GetOrderedTimelineItems(dupTl, skipDisabled)
    local newSelectedOnly = nil
    if selectedOnly ~= nil then
        newSelectedOnly = {}
        local exactAligned = (#dupItems == #origItems)
        if exactAligned then
            for i, od in ipairs(origItems) do
                if od.trackIndex ~= dupItems[i].trackIndex or od.start ~= dupItems[i].start then
                    exactAligned = false
                    break
                end
            end
        end
        if exactAligned then
            for i, od in ipairs(origItems) do
                if od.selected then
                    dupItems[i].selected = true
                    table.insert(newSelectedOnly, dupItems[i])
                end
            end
        else
            local selCounts = {}
            local function itemGeoKey(d)
                local e = d.start
                pcall(function() e = d.item:GetEnd() or e end)
                return string.format("%d:%d:%d", d.trackIndex, d.start, e)
            end
            for _, od in ipairs(origItems) do
                if od.selected then
                    local k = itemGeoKey(od)
                    selCounts[k] = (selCounts[k] or 0) + 1
                end
            end
            for _, dd in ipairs(dupItems) do
                local k = itemGeoKey(dd)
                if (selCounts[k] or 0) > 0 then
                    selCounts[k] = selCounts[k] - 1
                    dd.selected = true
                    table.insert(newSelectedOnly, dd)
                end
            end
        end
    end

    return dupTl, dupItems, newSelectedOnly, true, nil
end


function AuditSharedMediaPoolItems(tl)
    local allItems = GetOrderedTimelineItems(tl, false)
    local groupsByKey = {}
    local groupOrder = {}
    for _, itemData in ipairs(allItems) do
        local mpi = nil
        pcall(function() mpi = itemData.item:GetMediaPoolItem() end)
        if mpi then
            local k = MediaPoolItemKey(mpi)
            if k then
                local g = groupsByKey[k]
                if not g then
                    local nm = nil
                    pcall(function() nm = mpi:GetName() end)
                    g = { key = k, name = nm or "Unnamed Clip", count = 0, items = {} }
                    groupsByKey[k] = g
                    table.insert(groupOrder, g)
                end
                g.count = g.count + 1
                table.insert(g.items, itemData)
            end
        end
    end
    local shared = {}
    for _, g in ipairs(groupOrder) do
        if g.count >= 2 then
            table.insert(shared, g)
        end
    end
    return shared
end


local function loadSavedConfig()
    local cfg = {
        targetMode = MODE_TIMELINE_NAME,
        prefixes = {
            [MODE_TIMELINE_NAME] = "SH_",
            [MODE_MEDIAPOOL_SHOT] = "",
            [MODE_MEDIAPOOL_NAME] = "SH_",
        },
        padding = 4,
        increment = 10,
        separator = "_",
        includeOriginalName = false,
        clearExisting = false,
        duplicateMode = DUP_MODE_NONE,
        duplicateMediaPool = false,
        selectedOnly = false,
        numbering = "keep",
        startNumber = nil,
        skipDisabled = false,
    }
    if not fusion then return cfg end
    pcall(function()
        local tm = fusion:GetData(PREFS_KEY .. ".targetMode")
        if tm == MODE_TIMELINE_NAME or tm == MODE_MEDIAPOOL_SHOT or tm == MODE_MEDIAPOOL_NAME then
            cfg.targetMode = tm
        end

        local pTl = fusion:GetData(PREFS_KEY .. ".prefix." .. MODE_TIMELINE_NAME)
        if type(pTl) == "string" then
            cfg.prefixes[MODE_TIMELINE_NAME] = pTl
        else
            local legacyClip = fusion:GetData(LEGACY_CLIPNAME_PREFS_KEY .. ".prefix")
            if type(legacyClip) == "string" then
                cfg.prefixes[MODE_TIMELINE_NAME] = legacyClip
            end
        end

        local pShot = fusion:GetData(PREFS_KEY .. ".prefix." .. MODE_MEDIAPOOL_SHOT)
        if type(pShot) == "string" then
            cfg.prefixes[MODE_MEDIAPOOL_SHOT] = pShot
        else
            local legacyShot = fusion:GetData(PREFS_KEY .. ".prefix")
            if type(legacyShot) == "string" then
                cfg.prefixes[MODE_MEDIAPOOL_SHOT] = legacyShot
            end
        end

        local pMpName = fusion:GetData(PREFS_KEY .. ".prefix." .. MODE_MEDIAPOOL_NAME)
        if type(pMpName) == "string" then
            cfg.prefixes[MODE_MEDIAPOOL_NAME] = pMpName
        end

        local pad = tonumber(fusion:GetData(PREFS_KEY .. ".padding"))
        if pad and pad >= 1 and pad <= 10 then cfg.padding = math.floor(pad) end
        local inc = tonumber(fusion:GetData(PREFS_KEY .. ".increment"))
        if inc and inc >= 1 and inc <= 1000 then cfg.increment = math.floor(inc) end

        local sep = fusion:GetData(PREFS_KEY .. ".separator")
        if type(sep) == "string" then
            cfg.separator = sep
        else
            local legacySep = fusion:GetData(LEGACY_CLIPNAME_PREFS_KEY .. ".separator")
            if type(legacySep) == "string" then cfg.separator = legacySep end
        end

        local incOrig = fusion:GetData(PREFS_KEY .. ".includeOriginalName")
        if incOrig ~= nil then
            cfg.includeOriginalName = (incOrig == true)
        else
            local legacyInc = fusion:GetData(LEGACY_CLIPNAME_PREFS_KEY .. ".includeOriginalName")
            if legacyInc ~= nil then cfg.includeOriginalName = (legacyInc == true) end
        end

        local clr = fusion:GetData(PREFS_KEY .. ".clearExisting")
        if clr ~= nil then cfg.clearExisting = (clr == true) end
        local dm = fusion:GetData(PREFS_KEY .. ".duplicateMode")
        if dm == DUP_MODE_NONE or dm == DUP_MODE_REPEATS or dm == DUP_MODE_ALL then
            cfg.duplicateMode = dm
            cfg.duplicateMediaPool = (dm ~= DUP_MODE_NONE)
        else
            local dup = fusion:GetData(PREFS_KEY .. ".duplicateMediaPool")
            if dup ~= nil then
                cfg.duplicateMediaPool = (dup == true)
                cfg.duplicateMode = cfg.duplicateMediaPool and DUP_MODE_REPEATS or DUP_MODE_NONE
            end
        end
        local sel = fusion:GetData(PREFS_KEY .. ".selectedOnly")
        if sel ~= nil then cfg.selectedOnly = (sel == true) end
        local num = fusion:GetData(PREFS_KEY .. ".numbering")
        if num == "keep" or num == "renumber" or num == "custom" then cfg.numbering = num end
        local sd = fusion:GetData(PREFS_KEY .. ".skipDisabled")
        if sd ~= nil then cfg.skipDisabled = (sd == true) end
    end)
    return cfg
end


local function saveConfig(cfg)
    if not fusion then return end
    pcall(function()
        fusion:SetData(PREFS_KEY .. ".targetMode", cfg.targetMode)
        if type(cfg.prefixes) == "table" then
            for _, mode in ipairs(MODE_ORDER) do
                if type(cfg.prefixes[mode]) == "string" then
                    fusion:SetData(PREFS_KEY .. ".prefix." .. mode, cfg.prefixes[mode])
                end
            end
        end
        fusion:SetData(PREFS_KEY .. ".prefix", cfg.prefix)
        fusion:SetData(PREFS_KEY .. ".padding", cfg.padding)
        fusion:SetData(PREFS_KEY .. ".increment", cfg.increment)
        fusion:SetData(PREFS_KEY .. ".separator", cfg.separator)
        fusion:SetData(PREFS_KEY .. ".includeOriginalName", cfg.includeOriginalName)
        fusion:SetData(PREFS_KEY .. ".clearExisting", cfg.clearExisting)
        local dupModeToSave = cfg.duplicateMode
        if dupModeToSave ~= DUP_MODE_NONE and dupModeToSave ~= DUP_MODE_REPEATS and dupModeToSave ~= DUP_MODE_ALL then
            dupModeToSave = (cfg.duplicateMediaPool == true) and DUP_MODE_REPEATS or DUP_MODE_NONE
        end
        fusion:SetData(PREFS_KEY .. ".duplicateMode", dupModeToSave)
        fusion:SetData(PREFS_KEY .. ".duplicateMediaPool", dupModeToSave ~= DUP_MODE_NONE)
        fusion:SetData(PREFS_KEY .. ".selectedOnly", cfg.selectedOnly)
        fusion:SetData(PREFS_KEY .. ".numbering", cfg.numbering)
        fusion:SetData(PREFS_KEY .. ".skipDisabled", cfg.skipDisabled)
    end)
end


-- Function to show configuration dialog
function ShowConfigDialog()
    local ui = fusion.UIManager
    local disp = bmd.UIDispatcher(ui)
    local config = loadSavedConfig()
    local currentMode = config.targetMode or MODE_TIMELINE_NAME
    local modePrefixes = {
        [MODE_TIMELINE_NAME] = config.prefixes[MODE_TIMELINE_NAME] or "SH_",
        [MODE_MEDIAPOOL_SHOT] = config.prefixes[MODE_MEDIAPOOL_SHOT] or "",
        [MODE_MEDIAPOOL_NAME] = config.prefixes[MODE_MEDIAPOOL_NAME] or "SH_",
    }
    local result = nil

    local win = disp:AddWindow({
        WindowTitle = "Shot Numbering (v" .. SCRIPT_VERSION .. ")",
        ID = "ConfigWin",
        Geometry = { 100, 100, 540, 680 },
        Spacing = 10,
        ui:VGroup{ ID = "root", Weight = 1.0,
            ui:HGroup{ Weight = 0, ui:Label{ Text = "Target:", Weight = 0.32 }, ui:ComboBox{ ID = "TargetCombo", Weight = 0.68 } },
            ui:HGroup{ Weight = 0, ui:Label{ Text = "Prefix:", Weight = 0.32 }, ui:LineEdit{ ID = "PrefixInput", Text = modePrefixes[currentMode] or "", PlaceholderText = "e.g. SH_", Weight = 0.68 } },
            ui:HGroup{ Weight = 0, ui:Label{ Text = "Number Padding:", Weight = 0.32 }, ui:SpinBox{ ID = "PaddingInput", Value = config.padding, Minimum = 1, Maximum = 10, Weight = 0.68 } },
            ui:HGroup{ Weight = 0, ui:Label{ Text = "Increment By:", Weight = 0.32 }, ui:SpinBox{ ID = "IncrementInput", Value = config.increment, Minimum = 1, Maximum = 1000, Weight = 0.68 } },
            ui:HGroup{ Weight = 0, ui:Label{ Text = "Separator:", Weight = 0.32 }, ui:LineEdit{ ID = "SeparatorInput", Text = config.separator, PlaceholderText = "e.g. _", Weight = 0.68 } },
            ui:HGroup{ Weight = 0, ui:Label{ Text = "Apply To:", Weight = 0.32 }, ui:ComboBox{ ID = "ScopeCombo", Weight = 0.68 } },
            ui:HGroup{ Weight = 0, ui:Label{ Text = "Numbering:", Weight = 0.32 }, ui:ComboBox{ ID = "NumberingCombo", Weight = 0.68 } },
            ui:HGroup{ Weight = 0,
                ui:Label{ Text = "Start Number:", Weight = 0.32 },
                ui:SpinBox{ ID = "StartInput", Value = 10, Minimum = 0, Maximum = 999999999, Weight = 0.48 },
                ui:Button{ ID = "StartResetButton", Text = "Next free", Weight = 0.20 }
            },
            ui:Label{ ID = "ScopeNote", Text = "", WordWrap = true, Weight = 0 },
            ui:CheckBox{ ID = "SkipDisabledCheckBox", Text = "Skip disabled tracks and clips", Checked = config.skipDisabled, Weight = 0 },
            ui:CheckBox{ ID = "IncludeOriginalCheckBox", Text = "Append original clip name as suffix", Checked = config.includeOriginalName, Weight = 0 },
            ui:CheckBox{ ID = "ClearCheckBox", Text = "Overwrite existing 'Shot' metadata (on first instances)", Checked = config.clearExisting, Weight = 0 },
            ui:HGroup{ Weight = 0,
                ui:Label{ Text = "Media Pool Duplication:", Weight = 0.32 },
                ui:ComboBox{ ID = "DupModeCombo", Weight = 0.68 },
            },
            ui:VGap(4),
            ui:TextEdit{
                ID = "ModeNote",
                ReadOnly = true,
                PlainText = "",
                Weight = 1.0,
                MinimumSize = { 0, 100 },
            },
            ui:VGap(8),
            ui:HGroup{ Weight = 0,
                ui:Button{ ID = "ClearMarkersButton", Text = "Clear 'Shotnumber Status' Markers" },
                ui:Button{ ID = "RestoreButton", Text = "Restore Original Clip Names" }
            },
            ui:VGap(8),
            ui:HGroup{ Weight = 0, ui:Button{ ID = "CancelButton", Text = "Cancel" }, ui:Button{ ID = "OKButton", Text = "Run Numbering" } }
        }
    })
    local itm = win:GetItems()

    itm.TargetCombo:AddItem("Timeline Clip Name (TimelineItem)")
    itm.TargetCombo:AddItem("Media Pool 'Shot' Metadata")
    itm.TargetCombo:AddItem("Media Pool Clip Name (MediaPoolItem)")
    itm.ScopeCombo:AddItem("Whole timeline")
    itm.ScopeCombo:AddItem("Selected clips only")
    itm.NumberingCombo:AddItem("Keep full-timeline numbers")
    itm.NumberingCombo:AddItem("Renumber selection from the first number")
    itm.NumberingCombo:AddItem("Start at a custom number")
    itm.DupModeCombo:AddItem("None (mark repeats with Cyan markers)")
    itm.DupModeCombo:AddItem("Repeated clips only (duplicates timeline)")
    itm.DupModeCombo:AddItem("All in-scope clips — full isolation (duplicates timeline)")

    for i, mode in ipairs(MODE_ORDER) do
        if mode == currentMode then
            itm.TargetCombo.CurrentIndex = i - 1
            break
        end
    end

    local savedDupMode = config.duplicateMode
    if savedDupMode ~= DUP_MODE_NONE and savedDupMode ~= DUP_MODE_REPEATS and savedDupMode ~= DUP_MODE_ALL then
        savedDupMode = (config.duplicateMediaPool == true) and DUP_MODE_REPEATS or DUP_MODE_NONE
    end
    for i, dm in ipairs(DUP_MODE_ORDER) do
        if dm == savedDupMode then
            itm.DupModeCombo.CurrentIndex = i - 1
            break
        end
    end

    local activeTl = GetActiveTimeline()
    local hasSelApi = HasTimelineSelectionAPI(activeTl)
    local hasTimelineRenameApi = hasSetNameAPI(activeTl)

    if hasSelApi and config.selectedOnly then
        itm.ScopeCombo.CurrentIndex = 1
    else
        itm.ScopeCombo.CurrentIndex = 0
    end
    if config.numbering == "custom" then
        itm.NumberingCombo.CurrentIndex = 2
    elseif config.numbering == "renumber" and itm.ScopeCombo.CurrentIndex == 1 then
        itm.NumberingCombo.CurrentIndex = 1
    else
        itm.NumberingCombo.CurrentIndex = 0
    end

    -- Snapshot existing values for all 3 modes once on open (re-fetched on
    -- Next free click or SkipDisabled toggle) so typing Prefix or switching
    -- Target never triggers Resolve IPC scans per keystroke.
    local cachedValues = {
        [MODE_TIMELINE_NAME] = {},
        [MODE_MEDIAPOOL_SHOT] = {},
        [MODE_MEDIAPOOL_NAME] = {},
    }
    local function refreshValueCache()
        cachedValues[MODE_TIMELINE_NAME] = {}
        cachedValues[MODE_MEDIAPOOL_SHOT] = {}
        cachedValues[MODE_MEDIAPOOL_NAME] = {}
        local items = GetOrderedTimelineItems(GetActiveTimeline(), itm.SkipDisabledCheckBox.Checked)
        for _, itemData in ipairs(items) do
            local tlName = nil
            pcall(function() tlName = itemData.item:GetName() end)
            if type(tlName) == "string" and tlName ~= "" then
                table.insert(cachedValues[MODE_TIMELINE_NAME], tlName)
            end
            local mpi = nil
            pcall(function() mpi = itemData.item:GetMediaPoolItem() end)
            if mpi then
                local shotVal = nil
                pcall(function() shotVal = mpi:GetMetadata("Shot") end)
                if type(shotVal) == "string" and shotVal ~= "" then
                    table.insert(cachedValues[MODE_MEDIAPOOL_SHOT], shotVal)
                end
                local mpName = nil
                pcall(function() mpName = mpi:GetName() end)
                if type(mpName) == "string" and mpName ~= "" then
                    table.insert(cachedValues[MODE_MEDIAPOOL_NAME], mpName)
                end
            end
        end
    end

    local function nextFromCache(mode, prefix, increment)
        local highest = FindHighestShotInValues(cachedValues[mode] or {}, prefix)
        local n = (highest == nil) and increment or (highest + increment)
        if n < 0 then n = 0 end
        if n > 999999999 then n = 999999999 end
        return n
    end

    local startEdited = false
    local settingStart = false
    local settingPrefix = false
    local function refreshStartDefault(rescan)
        if rescan then refreshValueCache() end
        local n = nextFromCache(currentMode, itm.PrefixInput.Text, itm.IncrementInput.Value)
        settingStart = true
        itm.StartInput.Value = n
        settingStart = false
        startEdited = false
    end

    local function updateModeNotesAndEnables()
        local isTimeline = (currentMode == MODE_TIMELINE_NAME)
        local isShotMeta = (currentMode == MODE_MEDIAPOOL_SHOT)
        local isMpName = (currentMode == MODE_MEDIAPOOL_NAME)
        local dupMode = isTimeline and DUP_MODE_NONE
            or (DUP_MODE_ORDER[itm.DupModeCombo.CurrentIndex + 1] or DUP_MODE_NONE)

        itm.SeparatorInput.Enabled = (isTimeline or isMpName)
        itm.IncludeOriginalCheckBox.Enabled = (isTimeline or isMpName)
        itm.ClearCheckBox.Enabled = isShotMeta
        itm.DupModeCombo.Enabled = (isShotMeta or isMpName)
        itm.ClearMarkersButton.Enabled = (isShotMeta or isMpName)
        itm.RestoreButton.Enabled = (isTimeline or isMpName)

        if isTimeline then
            itm.PrefixInput.PlaceholderText = "e.g. SH_"
            itm.RestoreButton.Text = "Restore Original Clip Names"
            itm.ModeNote.PlainText = "Requires DaVinci Resolve 20.2+. Uses TimelineItem:SetName() to rename each clip instance independently. Media Pool source clips are not affected."
        elseif isShotMeta then
            itm.PrefixInput.PlaceholderText = "e.g. SH_ (blank for digits only)"
            itm.RestoreButton.Text = "Restore Media Pool File Names"
            if dupMode == DUP_MODE_ALL then
                itm.ModeNote.PlainText = "Full isolation: duplicates the active timeline first ('<Timeline>_ShotNumbered') AND duplicates EVERY eligible in-scope clip into separate Media Pool entries (leaving the original timeline and original Media Pool clips untouched). Non-duplicable clips (e.g. retimed clips or overlapping transitions) receive Cyan markers instead of mutating originals."
            elseif dupMode == DUP_MODE_REPEATS then
                itm.ModeNote.PlainText = "Duplicates the active timeline first ('<Timeline>_ShotNumbered') so your original timeline stays untouched, keeps one keeper copy per clip on the original entry, and creates separate Media Pool entries for repeats (in the same bin or 'Shot Duplicates' fallback) via Take Selector; non-duplicable clips fall back to Cyan markers."
            else
                itm.ModeNote.PlainText = "Sets 'Shot' metadata using a strict sequential number only on the FIRST instance of a source clip. Duplicates consume a number and get a Cyan marker instead; metadata is unchanged."
            end
        else
            itm.PrefixInput.PlaceholderText = "e.g. SH_"
            itm.RestoreButton.Text = "Restore Media Pool File Names"
            local overrideNote = " Note: timeline clips previously renamed with Timeline Clip Name keep their timeline override."
            if dupMode == DUP_MODE_ALL then
                itm.ModeNote.PlainText = "Full isolation: duplicates the active timeline first ('<Timeline>_ShotNumbered') AND duplicates EVERY eligible in-scope clip into separate Media Pool entries before renaming (leaving the original timeline and original Media Pool clips untouched). Non-duplicable clips receive Cyan markers instead." .. overrideNote
            elseif dupMode == DUP_MODE_REPEATS then
                itm.ModeNote.PlainText = "Duplicates the active timeline first ('<Timeline>_ShotNumbered') so your original timeline stays untouched, keeps one keeper copy per clip on the original entry, and creates separate Media Pool entries for repeats via Take Selector so each shot gets its own clip name." .. overrideNote
            else
                itm.ModeNote.PlainText = "Renames Media Pool source clips on first instances only. Duplicates consume a number and receive a Cyan marker instead." .. overrideNote
            end
        end

        if isTimeline and not hasTimelineRenameApi then
            itm.ScopeNote.Text = "WARNING: TimelineItem:SetName() is unavailable on this Resolve build (requires 20.2+)."
        elseif not hasSelApi then
            itm.ScopeCombo.Enabled = false
            itm.ScopeNote.Text = "'Selected clips only' needs DaVinci Resolve 21.0.4 or newer."
        else
            itm.ScopeCombo.Enabled = true
            itm.ScopeNote.Text = "Selection is read when this dialog closes, so you can select clips now."
        end
    end

    local function updateNumberingEnables()
        if itm.ScopeCombo.CurrentIndex ~= 1 and itm.NumberingCombo.CurrentIndex == 1 then
            itm.NumberingCombo.CurrentIndex = 0
        end
        local custom = (itm.NumberingCombo.CurrentIndex == 2)
        itm.StartInput.Enabled = custom
        itm.StartResetButton.Enabled = custom
    end

    refreshValueCache()
    refreshStartDefault(false)
    updateNumberingEnables()
    updateModeNotesAndEnables()

    function win.On.TargetCombo.CurrentIndexChanged(ev)
        modePrefixes[currentMode] = itm.PrefixInput.Text
        currentMode = MODE_ORDER[itm.TargetCombo.CurrentIndex + 1] or MODE_TIMELINE_NAME
        settingPrefix = true
        itm.PrefixInput.Text = modePrefixes[currentMode] or ""
        settingPrefix = false
        updateModeNotesAndEnables()
        if not startEdited then
            refreshStartDefault(false)
        end
    end

    function win.On.DupModeCombo.CurrentIndexChanged(ev)
        updateModeNotesAndEnables()
    end

    function win.On.ScopeCombo.CurrentIndexChanged(ev) updateNumberingEnables() end
    function win.On.NumberingCombo.CurrentIndexChanged(ev) updateNumberingEnables() end
    function win.On.StartInput.ValueChanged(ev)
        if not settingStart then startEdited = true end
    end
    function win.On.PrefixInput.TextChanged(ev)
        if not settingPrefix then
            modePrefixes[currentMode] = itm.PrefixInput.Text
            if not startEdited then refreshStartDefault(false) end
        end
    end
    function win.On.IncrementInput.ValueChanged(ev)
        if not startEdited then refreshStartDefault(false) end
    end
    function win.On.SkipDisabledCheckBox.Clicked(ev)
        if not startEdited then refreshStartDefault(true) else refreshValueCache() end
    end
    function win.On.StartResetButton.Clicked(ev) refreshStartDefault(true) end
    function win.On.ConfigWin.Close(ev) disp:ExitLoop() end
    function win.On.CancelButton.Clicked(ev) result = nil; disp:ExitLoop() end

    function win.On.OKButton.Clicked(ev)
        modePrefixes[currentMode] = itm.PrefixInput.Text
        config.targetMode = currentMode
        config.prefixes = modePrefixes
        config.prefix = itm.PrefixInput.Text
        config.padding = itm.PaddingInput.Value
        config.increment = itm.IncrementInput.Value
        config.separator = itm.SeparatorInput.Text
        config.includeOriginalName = itm.IncludeOriginalCheckBox.Checked
        config.clearExisting = itm.ClearCheckBox.Checked
        config.duplicateMode = DUP_MODE_ORDER[itm.DupModeCombo.CurrentIndex + 1] or DUP_MODE_NONE
        config.duplicateMediaPool = (config.duplicateMode ~= DUP_MODE_NONE)
        config.skipDisabled = itm.SkipDisabledCheckBox.Checked
        config.selectedOnly = (itm.ScopeCombo.CurrentIndex == 1)
        local nIdx = itm.NumberingCombo.CurrentIndex
        if nIdx == 2 then
            config.numbering = "custom"
            config.startNumber = itm.StartInput.Value
        elseif nIdx == 1 then
            config.numbering = "renumber"
            config.startNumber = nil
        else
            config.numbering = "keep"
            config.startNumber = nil
        end
        saveConfig(config)
        result = config
        disp:ExitLoop()
    end

    function win.On.ClearMarkersButton.Clicked(ev)
        print("\n--- Clearing Markers via Button ---")
        local tl = GetActiveTimeline()
        local ordered = GetOrderedTimelineItems(tl, itm.SkipDisabledCheckBox.Checked)
        local _, selectedOnly, scopeLabel, aborted =
            ApplySelectionScope(ordered, itm.ScopeCombo.CurrentIndex == 1, tl)
        print("Scope: " .. scopeLabel)
        if aborted then
            itm.ClearMarkersButton.Text = "No video clips selected"
            return
        end
        local cleared = ClearMarkersByNote("Shotnumber Status", selectedOnly or ordered)
        itm.ClearMarkersButton.Text = string.format("Cleared Status Markers (%d clips)", cleared)
        print("--- Marker Clearing Complete ---")
    end

    function win.On.RestoreButton.Clicked(ev)
        print("\n--- Restoring Names via Button ---")
        local tl = GetActiveTimeline()
        local ordered = GetOrderedTimelineItems(tl, itm.SkipDisabledCheckBox.Checked)
        local _, selectedOnly, scopeLabel, aborted =
            ApplySelectionScope(ordered, itm.ScopeCombo.CurrentIndex == 1, tl)
        print("Scope: " .. scopeLabel)
        if aborted then
            itm.RestoreButton.Text = "No video clips selected"
            return
        end
        if currentMode == MODE_TIMELINE_NAME then
            local restored = RestoreOriginalClipNames(selectedOnly or ordered)
            itm.RestoreButton.Text = string.format("Restored (%d clips, %s)", restored, scopeLabel)
        else
            local restored = RestoreMediaPoolFileNames(selectedOnly or ordered)
            itm.RestoreButton.Text = string.format("Restored (%d MP clips, %s)", restored, scopeLabel)
        end
        if not startEdited then refreshStartDefault(true) else refreshValueCache() end
        print("--- Restore Complete ---")
    end

    win:Show()
    disp:RunLoop()
    win:Hide()
    return result
end


-- Unified main script execution
function Main()
    local config = ShowConfigDialog()
    if config == nil then print("\nOperation canceled by user."); return false end

    local targetMode = config.targetMode or MODE_TIMELINE_NAME
    local prefix = config.prefix or ""
    local padding = config.padding
    local shotStep = config.increment
    local separator = config.separator or "_"
    local includeOriginalName = (config.includeOriginalName == true)
    local clearExisting = (config.clearExisting == true)
    local duplicateMode = config.duplicateMode
    if duplicateMode ~= DUP_MODE_NONE and duplicateMode ~= DUP_MODE_REPEATS and duplicateMode ~= DUP_MODE_ALL then
        duplicateMode = (config.duplicateMediaPool == true) and DUP_MODE_REPEATS or DUP_MODE_NONE
    end
    if targetMode == MODE_TIMELINE_NAME then
        duplicateMode = DUP_MODE_NONE
    end
    local duplicateMediaPool = (duplicateMode ~= DUP_MODE_NONE)
    local duplicateAll = (duplicateMode == DUP_MODE_ALL)
    local skipDisabled = (config.skipDisabled == true)
    local formatString = "%0" .. tostring(padding) .. "d"
    local markerNote = "Shotnumber Status"

    print("\n--- Starting Shot Numbering (v" .. SCRIPT_VERSION .. ") ---")
    print("Configuration:")
    print(string.format("  Target: %s, Prefix: '%s', Padding: %d, Increment: %d",
        targetMode, prefix, padding, shotStep))
    if targetMode == MODE_TIMELINE_NAME or targetMode == MODE_MEDIAPOOL_NAME then
        print(string.format("  Include original name: %s, Separator: '%s'",
            includeOriginalName and "Yes" or "No", separator))
    end
    if targetMode == MODE_MEDIAPOOL_SHOT then
        print(string.format("  Overwrite Existing (First Instances): %s", clearExisting and "Yes" or "No"))
    end
    if targetMode ~= MODE_TIMELINE_NAME then
        print(string.format("  Media Pool duplication: %s", duplicateMode))
    end

    local tl = GetActiveTimeline()
    print(string.format("  Timeline: %s", tl:GetName()))

    local collectedTransitions = duplicateMediaPool and {} or nil
    local items = GetOrderedTimelineItems(tl, skipDisabled, collectedTransitions)
    if #items == 0 then print("\nNo video clips found on the timeline."); return false end

    if targetMode == MODE_TIMELINE_NAME then
        local present = false
        pcall(function() present = (items[1].item.SetName ~= nil) end)
        if not present then
            print("\nError: TimelineItem:SetName() is not available on this Resolve build (requires 20.2+).")
            return false
        end
    end

    local orderedItems, selectedOnly, scopeLabel, aborted =
        ApplySelectionScope(items, config.selectedOnly, tl)
    if aborted then
        print("No clips were modified.")
        return false
    end

    local workList = {}
    local appliedItems = {}
    local currentShotNumberValue = shotStep
    local modifiedCount = 0
    local duplicateMarkerCount = 0
    local firstInstanceSkippedCount = 0
    local firstInstanceMarkerCount = 0
    local duplicatedCount = 0
    local duplicateFallbackCount = 0
    local failedCount = 0
    local skippedOutOfScope = 0
    local canceledByUser = false
    local abortEarly = false
    local abortMessage = nil
    local sharedAudit = {}

    local progress = CreateProgressWindow("Shot Numbering (v" .. SCRIPT_VERSION .. ") — Working...")

    local okRun, runErr = pcall(function()
        if duplicateMediaPool then
            local origTl = tl
            local origTlName = nil
            pcall(function() origTlName = origTl:GetName() end)
            progress:Update(1, "Duplicating timeline...", tostring(origTlName or ""))
            local dupTl, dupItems, dupSel, didDupTl, dupTlErr =
                DuplicateWorkingTimeline(project, origTl, orderedItems, selectedOnly, skipDisabled)
            if dupTl == nil then
                abortEarly = true
                abortMessage = "\nError: " .. tostring(dupTlErr or "Failed to duplicate timeline") .. ". Aborting without making changes."
                return
            end
            if didDupTl then
                local newTlName = nil
                pcall(function() newTlName = dupTl:GetName() end)
                tl = dupTl
                items = dupItems
                orderedItems = dupItems
                selectedOnly = dupSel
                collectedTransitions = nil
                print(string.format("  Duplicated Timeline: '%s' -> '%s' (active)",
                    tostring(origTlName or "Timeline"), tostring(newTlName or "Copy")))
            end
        end

        local customStart = (config.numbering == "custom")
        local renumberFromScratch = (selectedOnly ~= nil) and (config.numbering == "renumber")
        local firstNumber = shotStep
        if customStart then
            firstNumber = tonumber(config.startNumber) or NextShotNumber(items, prefix, shotStep, targetMode)
        end

        print(string.format("  Scope: %s", scopeLabel))
        if customStart then
            print(string.format("  Numbering: start at %s%s", prefix, string.format(formatString, firstNumber)))
        else
            print(string.format("  Numbering: %s", renumberFromScratch
                and "renumber selection from the first number"
                or "keep full-timeline numbers"))
        end

        if customStart then
            for _, itemData in ipairs(selectedOnly or orderedItems) do
                table.insert(workList, { data = itemData, apply = true })
            end
        elseif renumberFromScratch then
            for _, itemData in ipairs(selectedOnly) do
                table.insert(workList, { data = itemData, apply = true })
            end
        else
            for _, itemData in ipairs(orderedItems) do
                table.insert(workList, {
                    data = itemData,
                    apply = (selectedOnly == nil) or itemData.selected,
                })
            end
        end

        for _, entry in ipairs(workList) do
            if entry.apply then table.insert(appliedItems, entry.data) end
        end

        if targetMode == MODE_MEDIAPOOL_SHOT then
            if clearExisting then
                print("\nOverwriting existing 'Shot' metadata on in-scope first instances.")
            else
                print("\nPreserving existing 'Shot' metadata where found.")
            end
        end

        currentShotNumberValue = firstNumber
        print(string.format("\nProcessing %d timeline items...", #workList))
        if #appliedItems ~= #workList then
            print(string.format("  (writing to %d of them; the rest are walked only to keep the numbering aligned)", #appliedItems))
        end
        local previewName = prefix .. string.format(formatString, currentShotNumberValue)
        if (targetMode == MODE_TIMELINE_NAME or targetMode == MODE_MEDIAPOOL_NAME) and includeOriginalName then
            previewName = previewName .. separator .. "(clipname)"
        end
        print(string.format("Using pattern: '%s', Starting #: %s%s",
            previewName, prefix, string.format(formatString, currentShotNumberValue)))

        local totalWork = math.max(1, #workList)
        if targetMode == MODE_TIMELINE_NAME then
            for idx, entry in ipairs(workList) do
                if progress:IsCanceled() then
                    canceledByUser = true
                    break
                end

                local itemData = entry.data
                local timelineItem = itemData.item
                local shotNumberStr = string.format(formatString, currentShotNumberValue)
                local newName = prefix .. shotNumberStr

                if includeOriginalName then
                    local originalName = ""
                    local mediaPoolItem = timelineItem:GetMediaPoolItem()
                    if mediaPoolItem then
                        originalName = mediaPoolItem:GetName() or ""
                    end
                    local cleanOrig = FormatOriginalSuffix(originalName)
                    if cleanOrig ~= "" then
                        newName = newName .. separator .. cleanOrig
                    end
                end

                local currentName = timelineItem:GetName() or "Unnamed"
                local clipInfoStr = string.format("'%s' (T%d @ %d)", currentName, itemData.trackIndex, itemData.start)

                if not entry.apply then
                    skippedOutOfScope = skippedOutOfScope + 1
                elseif timelineItem:SetName(newName) then
                    print(string.format("  Renamed %s -> '%s'", clipInfoStr, newName))
                    modifiedCount = modifiedCount + 1
                else
                    print(string.format("  FAILED to rename %s -> '%s'", clipInfoStr, newName))
                    failedCount = failedCount + 1
                end

                progress:Update(math.floor(100 * idx / totalWork),
                    string.format("Renaming timeline clips (%d/%d)...", idx, #workList),
                    clipInfoStr)
                currentShotNumberValue = currentShotNumberValue + shotStep
            end
        else
            -- Snapshot pre-run MediaPoolItem names (used for suffix & timeline override notes in mediapool_name mode)
            local origMpiNames = {}
            for _, itemData in ipairs(orderedItems) do
                local mpi = nil
                pcall(function() mpi = itemData.item:GetMediaPoolItem() end)
                if mpi then
                    local k = MediaPoolItemKey(mpi)
                    if k and origMpiNames[k] == nil then
                        origMpiNames[k] = mpi:GetName() or ""
                    end
                end
            end

            local trackTransitions = duplicateMediaPool and (collectedTransitions or GetTrackTransitions(tl)) or nil
            local folderCache = duplicateMediaPool and {} or nil
            local sourceSnapshots = duplicateMediaPool and {} or nil
            local dupJobs = {}
            local dupJobByWorkIdx = {}
            local dupSkipReasons = {}

            -- Keyed by MediaPoolItemKey (UID/MediaId) so separate Resolve API proxies
            -- for the same source clip never reset duplicate detection.
            local processedMediaPoolItems = {}

            -- Phase 1 & 2 (only when duplicateMediaPool is enabled): inspect all video clips
            -- (including unselected/disabled) with Smart Keeper Selection and batch-duplicate in waves.
            if duplicateMediaPool then
                progress:Update(2, string.format("Scanning %d timeline item(s) for duplicates...", #workList), "")

                local inScopeWorkIdxByKey = {}
                for idx, entry in ipairs(workList) do
                    if entry.apply then
                        local tk = TimelineItemKey(entry.data.item)
                        if tk then
                            inScopeWorkIdxByKey[tk] = idx
                        end
                    end
                end

                local allTimelineVideoItems = GetOrderedTimelineItems(tl, false)
                local groupsByMpi = {}
                local groupOrder = {}
                for _, tlItemData in ipairs(allTimelineVideoItems) do
                    local tItem = tlItemData.item
                    local mpi = nil
                    pcall(function() mpi = tItem:GetMediaPoolItem() end)
                    if mpi then
                        local mpiKey = MediaPoolItemKey(mpi)
                        if mpiKey then
                            local grp = groupsByMpi[mpiKey]
                            if not grp then
                                grp = { mpiKey = mpiKey, mpi = mpi, members = {} }
                                groupsByMpi[mpiKey] = grp
                                table.insert(groupOrder, grp)
                            end
                            local tk = TimelineItemKey(tItem)
                            local wIdx = tk and inScopeWorkIdxByKey[tk] or nil
                            table.insert(grp.members, {
                                itemData = tlItemData,
                                item = tItem,
                                mpi = mpi,
                                workIdx = wIdx,
                                outOfScope = (wIdx == nil),
                                canDup = nil,
                                cantReason = nil,
                            })
                        end
                    end
                end

                for _, grp in ipairs(groupOrder) do
                    if progress:IsCanceled() then
                        canceledByUser = true
                        break
                    end
                    local needGroup = duplicateAll or (#grp.members >= 2)
                    if needGroup then
                        local hasInScope = false
                        for _, m in ipairs(grp.members) do
                            if m.workIdx ~= nil then
                                hasInScope = true
                                break
                            end
                        end

                        if duplicateAll then
                            processedMediaPoolItems[grp.mpiKey] = true
                        end

                        if hasInScope then
                            if not sourceSnapshots[grp.mpiKey] then
                                sourceSnapshots[grp.mpiKey] = BuildSourceSnapshot(grp.mpi)
                            end
                            local snap = sourceSnapshots[grp.mpiKey]
                            local srcProps = snap and snap.props or nil

                            local outKeeper = nil
                            local nonDupKeeper = nil
                            for _, m in ipairs(grp.members) do
                                if m.outOfScope then
                                    if not outKeeper then outKeeper = m end
                                else
                                    m.canDup, m.cantReason = CanDuplicateItem(m.item, m.mpi, m.itemData, trackTransitions, srcProps)
                                    if not m.canDup and not nonDupKeeper then
                                        nonDupKeeper = m
                                    end
                                end
                            end

                            local keeper = nil
                            if not duplicateAll then
                                keeper = outKeeper or nonDupKeeper or grp.members[1]
                                if keeper.outOfScope then
                                    processedMediaPoolItems[grp.mpiKey] = true
                                end
                            end

                            for _, m in ipairs(grp.members) do
                                if (duplicateAll or m ~= keeper) and m.workIdx ~= nil then
                                    if m.canDup then
                                        local fp = srcProps and srcProps["File Path"] or nil
                                        local fn = srcProps and srcProps["File Name"] or nil
                                        local importArg, isSeq = BuildImportClipInfo(fp)
                                        local parentFolder = FindParentFolder(mediaPool, m.mpi, folderCache)
                                        local job = {
                                            workIdx = m.workIdx,
                                            itemData = m.itemData,
                                            timelineItem = m.item,
                                            srcMpi = m.mpi,
                                            srcKey = grp.mpiKey,
                                            clipName = (snap and snap.name) or m.mpi:GetName() or "Unnamed Clip",
                                            filePath = fp,
                                            normPath = NormalizeFilePath(fp),
                                            fileNameLower = (type(fn) == "string") and fn:lower() or "",
                                            importArg = importArg,
                                            isSeq = isSeq,
                                            parentFolder = parentFolder,
                                            dupMpi = nil,
                                            placementNote = nil,
                                            errReason = nil,
                                            consumed = false,
                                        }
                                        table.insert(dupJobs, job)
                                        dupJobByWorkIdx[m.workIdx] = job
                                    else
                                        dupSkipReasons[m.workIdx] = m.cantReason
                                    end
                                end
                            end
                        end
                    end
                end

                if not canceledByUser and #dupJobs > 0 then
                    progress:Update(10,
                        string.format("Duplicating %d Media Pool clip(s)...", #dupJobs),
                        "")
                    local dupOpts = {
                        skipShotMetadata = (targetMode == MODE_MEDIAPOOL_SHOT),
                        copyClipName = (targetMode == MODE_MEDIAPOOL_SHOT),
                    }
                    BatchDuplicateMediaPoolItems(mediaPool, dupJobs, dupOpts, folderCache, sourceSnapshots, progress)
                    if progress:IsCanceled() then
                        canceledByUser = true
                    end
                elseif not canceledByUser then
                    progress:Update(55, "No eligible clips to duplicate; applying shot numbers...", "")
                end
            end

            local function buildMediaPoolClipName(mpi, mpiKey, shotStr)
                local newName = prefix .. shotStr
                if includeOriginalName then
                    local rawOrig = nil
                    local snap = sourceSnapshots and sourceSnapshots[mpiKey]
                    if snap and snap.props then
                        rawOrig = snap.props["File Name"]
                    else
                        pcall(function() rawOrig = mpi:GetClipProperty("File Name") end)
                    end
                    if type(rawOrig) ~= "string" or rawOrig == "" then
                        rawOrig = origMpiNames[mpiKey] or mpi:GetName() or ""
                    end
                    local cleanOrig = FormatOriginalSuffix(rawOrig)
                    if cleanOrig ~= "" then
                        newName = newName .. separator .. cleanOrig
                    end
                end
                return newName
            end

            local function applyToMediaPoolItem(mpi, mpiKey, timelineItem, clipInfoStr, shotStr, labelPrefix)
                if targetMode == MODE_MEDIAPOOL_SHOT then
                    if setShotMetadata(mpi, shotStr) then
                        print(string.format("%s %s Shot to '%s'", labelPrefix, clipInfoStr, shotStr))
                        modifiedCount = modifiedCount + 1
                        return true
                    else
                        print(string.format("WARNING: Failed to set %s %s Shot to '%s'", labelPrefix, clipInfoStr, shotStr))
                        failedCount = failedCount + 1
                        return false
                    end
                else
                    local newName = buildMediaPoolClipName(mpi, mpiKey, shotStr)
                    local preTimelineName = nil
                    pcall(function() preTimelineName = timelineItem:GetName() end)
                    local preMpiName = origMpiNames[mpiKey] or mpi:GetName()
                    if mpi:SetName(newName) then
                        print(string.format("%s %s Media Pool name -> '%s'", labelPrefix, clipInfoStr, newName))
                        if type(preTimelineName) == "string" and preMpiName and preTimelineName ~= preMpiName then
                            print(string.format("  NOTE: Timeline item '%s' has a custom timeline clip name override and will keep it.", preTimelineName))
                        end
                        modifiedCount = modifiedCount + 1
                        return true
                    else
                        print(string.format("WARNING: Failed to rename %s %s -> '%s'", labelPrefix, clipInfoStr, newName))
                        failedCount = failedCount + 1
                        return false
                    end
                end
            end

            local function addDuplicateFallbackMarker(timelineItem, clipInfoStr, shotStr)
                local actionNoun = (targetMode == MODE_MEDIAPOOL_SHOT) and "Metadata unchanged" or "Media Pool name unchanged"
                print(string.format("Duplicate Instance %s - %s. Adding marker with sequential number '%s'",
                    clipInfoStr, actionNoun, shotStr))
                if AddMarker(timelineItem, shotStr, "Cyan", markerNote .. " - Duplicate") then
                    duplicateMarkerCount = duplicateMarkerCount + 1
                else
                    print(string.format("  WARNING: Failed to add duplicate marker to %s", clipInfoStr))
                end
            end

            -- Phase 3: Walk workList sequentially to write numbers/names and swap pre-duplicated entries.
            if not canceledByUser then
                for idx, entry in ipairs(workList) do
                    if progress:IsCanceled() then
                        canceledByUser = true
                        break
                    end

                    local itemData = entry.data
                    local timelineItem = itemData.item
                    local mediaPoolItem = timelineItem:GetMediaPoolItem()
                    local shotNumberStr = string.format(formatString, currentShotNumberValue)
                    local currentSequentialShotString = prefix .. shotNumberStr

                    if mediaPoolItem then
                        local clipName = mediaPoolItem:GetName() or "Unnamed Clip"
                        local clipInfoStr = string.format("'%s' (T%d @ %d)", clipName, itemData.trackIndex, itemData.start)
                        local mpiKey = MediaPoolItemKey(mediaPoolItem)

                        local pct = duplicateMediaPool and (55 + math.floor(45 * idx / totalWork))
                            or math.floor(100 * idx / totalWork)
                        progress:Update(pct,
                            string.format("Applying shot numbers (%d/%d)...", idx, #workList),
                            clipInfoStr)

                        local isSwapTarget = duplicateMediaPool
                            and (dupJobByWorkIdx[idx] ~= nil or dupSkipReasons[idx] ~= nil)

                        if not entry.apply then
                            if mpiKey then processedMediaPoolItems[mpiKey] = true end
                            skippedOutOfScope = skippedOutOfScope + 1
                        elseif isSwapTarget then
                            local handledByDup = false
                            local job = dupJobByWorkIdx[idx]
                            local skipReason = dupSkipReasons[idx]
                            if skipReason then
                                duplicateFallbackCount = duplicateFallbackCount + 1
                                print(string.format("  WARNING: Skipping Media Pool duplication for %s (%s) — falling back to marker.",
                                    clipInfoStr, tostring(skipReason)))
                            elseif job and job.dupMpi then
                                local dupMpi = job.dupMpi
                                local placeNote = job.placementNote
                                local dupKey = MediaPoolItemKey(dupMpi)
                                local preserveCustom = (targetMode == MODE_MEDIAPOOL_SHOT)
                                -- Pre-name duplicate in mediapool_name mode so FinalizeTake adopts it without locking a timeline override
                                if targetMode == MODE_MEDIAPOOL_NAME then
                                    local targetMpName = buildMediaPoolClipName(mediaPoolItem, mpiKey, shotNumberStr)
                                    local preTlName = nil
                                    pcall(function() preTlName = timelineItem:GetName() end)
                                    local preMpiName = origMpiNames[mpiKey] or mediaPoolItem:GetName()
                                    if preTlName and preMpiName and preTlName ~= preMpiName then
                                        preserveCustom = true
                                    end
                                    pcall(function() dupMpi:SetName(targetMpName) end)
                                end
                                job.consumed = true
                                local swapped, swapErr = SwapTimelineItemSource(timelineItem, dupMpi, mediaPoolItem, preserveCustom)
                                if swapped then
                                    if dupKey then processedMediaPoolItems[dupKey] = true end
                                    duplicatedCount = duplicatedCount + 1
                                    local valArg = (targetMode == MODE_MEDIAPOOL_SHOT) and currentSequentialShotString or shotNumberStr
                                    if targetMode == MODE_MEDIAPOOL_SHOT then
                                        if setShotMetadata(dupMpi, valArg) then
                                            print(string.format("Duplicated & Set %s Shot to '%s' (%s)", clipInfoStr, valArg, tostring(placeNote)))
                                            modifiedCount = modifiedCount + 1
                                        else
                                            print(string.format("WARNING: Duplicated %s (%s) but failed to set Shot to '%s'", clipInfoStr, tostring(placeNote), valArg))
                                            failedCount = failedCount + 1
                                        end
                                    else
                                        local targetMpName = buildMediaPoolClipName(mediaPoolItem, mpiKey, shotNumberStr)
                                        if dupMpi:GetName() == targetMpName or dupMpi:SetName(targetMpName) then
                                            print(string.format("Duplicated & Renamed %s -> '%s' (%s)", clipInfoStr, targetMpName, tostring(placeNote)))
                                            modifiedCount = modifiedCount + 1
                                        else
                                            print(string.format("WARNING: Duplicated %s (%s) but failed to rename to '%s'", clipInfoStr, tostring(placeNote), targetMpName))
                                            failedCount = failedCount + 1
                                        end
                                    end
                                    handledByDup = true
                                else
                                    pcall(function() mediaPool:DeleteClips({ dupMpi }) end)
                                    duplicateFallbackCount = duplicateFallbackCount + 1
                                    print(string.format("  WARNING: Swap failed for %s (%s) — cleaned up duplicate and falling back to marker.",
                                        clipInfoStr, tostring(swapErr)))
                                end
                            else
                                local errMsg = (job and job.errReason) or "Resolve could not create a distinct Media Pool entry"
                                duplicateFallbackCount = duplicateFallbackCount + 1
                                print(string.format("  WARNING: Could not duplicate Media Pool entry for %s (%s) — falling back to marker.",
                                    clipInfoStr, tostring(errMsg)))
                            end

                            if not handledByDup then
                                addDuplicateFallbackMarker(timelineItem, clipInfoStr, currentSequentialShotString)
                            end
                        else
                            local isFirstInstance = not processedMediaPoolItems[mpiKey]
                            processedMediaPoolItems[mpiKey] = true

                            if isFirstInstance then
                                if targetMode == MODE_MEDIAPOOL_SHOT then
                                    local currentShotMetadata = mediaPoolItem:GetMetadata("Shot")
                                    if clearExisting or not currentShotMetadata or currentShotMetadata == "" then
                                        applyToMediaPoolItem(mediaPoolItem, mpiKey, timelineItem, clipInfoStr, currentSequentialShotString, "Set First Instance")
                                    else
                                        firstInstanceSkippedCount = firstInstanceSkippedCount + 1
                                        local markerColor = "Orange"
                                        if currentShotMetadata == currentSequentialShotString then
                                            markerColor = "Green"
                                            print(string.format("Skipped First Instance %s - Preserved correct Shot: '%s' (Added Green marker)", clipInfoStr, currentShotMetadata))
                                        else
                                            markerColor = "Red"
                                            print(string.format("Skipped First Instance %s - Preserved different Shot: '%s' (sequential #: '%s') (Added Red marker)", clipInfoStr, currentShotMetadata, currentSequentialShotString))
                                        end
                                        if AddMarker(timelineItem, currentShotMetadata .. " (Preserved)", markerColor, markerNote) then
                                            firstInstanceMarkerCount = firstInstanceMarkerCount + 1
                                        end
                                    end
                                else
                                    applyToMediaPoolItem(mediaPoolItem, mpiKey, timelineItem, clipInfoStr, shotNumberStr, "Renamed First Instance")
                                end
                            else
                                addDuplicateFallbackMarker(timelineItem, clipInfoStr, currentSequentialShotString)
                            end
                        end
                    else
                        print(string.format("Warning: Skipping item at T%d @ %d - Could not get Media Pool Item.", itemData.trackIndex, itemData.start))
                    end

                    currentShotNumberValue = currentShotNumberValue + shotStep
                end
            end

            -- Delete any pre-created duplicate MediaPoolItems that were never swapped onto a timeline clip (e.g. canceled early).
            if canceledByUser and #dupJobs > 0 then
                local unusedDups = {}
                for _, job in ipairs(dupJobs) do
                    if job.dupMpi and not job.consumed then
                        table.insert(unusedDups, job.dupMpi)
                    end
                end
                if #unusedDups > 0 then
                    pcall(function() mediaPool:DeleteClips(unusedDups) end)
                    print(string.format("\nCanceled: cleaned up %d unused pre-duplicated Media Pool item(s).", #unusedDups))
                end
            end

            if duplicateMediaPool and not canceledByUser then
                sharedAudit = AuditSharedMediaPoolItems(tl)
            end
        end
    end)

    if not okRun then
        progress:Close()
        error(runErr)
    end

    if abortEarly then
        progress:Close()
        if abortMessage then print(abortMessage) end
        return false
    end

    print("\n--- Shot Numbering Summary ---")
    if canceledByUser then
        print("Status: CANCELED BY USER (partial work may have been applied before cancellation)")
    end
    print(string.format("Target: %s", targetMode))
    print(string.format("Scope: %s", scopeLabel))
    print(string.format("Items walked for numbering: %d", #workList))
    print(string.format("Clips in write scope: %d", #appliedItems))
    if skippedOutOfScope > 0 then
        print(string.format("  Walked but left untouched (outside selection): %d", skippedOutOfScope))
    end
    if targetMode == MODE_TIMELINE_NAME then
        print(string.format("  Successfully renamed (TimelineItem): %d", modifiedCount))
    elseif targetMode == MODE_MEDIAPOOL_SHOT then
        print(string.format("  'Shot' metadata set/overwritten: %d", modifiedCount))
        print(string.format("  First instances skipped (metadata preserved): %d", firstInstanceSkippedCount))
    else
        print(string.format("  Media Pool clips renamed: %d", modifiedCount))
    end
    if duplicateMediaPool then
        print(string.format("  Media Pool entries duplicated & swapped: %d", duplicatedCount))
        if duplicateFallbackCount > 0 then
            print(string.format("  Duplication fallbacks (marked instead): %d", duplicateFallbackCount))
        end
        if not canceledByUser then
            print(string.format("  Shared video Media Pool items remaining on timeline: %d", #sharedAudit))
            for _, sg in ipairs(sharedAudit) do
                local locs = {}
                for _, itemData in ipairs(sg.items) do
                    table.insert(locs, string.format("V%d@%d", itemData.trackIndex, itemData.start))
                end
                print(string.format("    - '%s' (%dx: %s)", sg.name, sg.count, table.concat(locs, ", ")))
            end
        end
    end
    if targetMode ~= MODE_TIMELINE_NAME then
        print(string.format("  Markers added for duplicate instances: %d", duplicateMarkerCount))
        if targetMode == MODE_MEDIAPOOL_SHOT then
            print(string.format("  Markers added for skipped first instances: %d", firstInstanceMarkerCount))
        end
        print(string.format("  Total markers added: %d", duplicateMarkerCount + firstInstanceMarkerCount))
    end
    if failedCount > 0 then
        print(string.format("  Failed: %d", failedCount))
    end

    local hasWarnings = (not canceledByUser)
        and (not config.nonInteractive)
        and (duplicateFallbackCount > 0 or #sharedAudit > 0 or failedCount > 0)
    if hasWarnings then
        local hdrParts = {}
        if duplicateFallbackCount > 0 then
            table.insert(hdrParts, string.format("%d clip(s) fell back to markers", duplicateFallbackCount))
        end
        if #sharedAudit > 0 then
            table.insert(hdrParts, string.format("%d shared Media Pool item(s) still on timeline", #sharedAudit))
        end
        if failedCount > 0 then
            table.insert(hdrParts, string.format("%d failed", failedCount))
        end
        local detailLines = {}
        for i = 1, math.min(4, #sharedAudit) do
            table.insert(detailLines, string.format("- %s (%dx)", sharedAudit[i].name, sharedAudit[i].count))
        end
        if #sharedAudit > 4 then
            table.insert(detailLines, string.format("- ... and %d more", #sharedAudit - 4))
        end
        progress:FinishWithWarning(table.concat(hdrParts, "; ") .. ".", table.concat(detailLines, "\n"))
    else
        progress:Close()
    end

    return not canceledByUser
end

-- Run the script
Main()
print("\n--- Script Finished ---")
