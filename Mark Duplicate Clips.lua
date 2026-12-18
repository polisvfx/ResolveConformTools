--
-- Mark Duplicate Clips - part of ResolveConformTools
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
--[[
Timeline Duplicate Clip Marker - DaVinci Resolve Script
Version: 1.4

This script scans the current timeline for duplicate clips (including image sequences)
and marks them with colored markers to easily identify them.
Each set of duplicates gets its own color for easy identification.
Markers are placed at 25% of the clip's source range on the timeline and tagged
so re-running cleanly replaces previous duplicate markers.
]]

local SCRIPT_VERSION = "1.4"
local MARKER_CUSTOM_DATA = "RCT_DUP"
local PREFS_KEY = "ResolveConformTools.MarkDuplicateClips"

-- All 16 Resolve marker colors
local colors = {
    "Red", "Yellow", "Green", "Cyan", "Blue", "Purple", "Pink", "Fuchsia",
    "Rose", "Lavender", "Sky", "Mint", "Lemon", "Sand", "Cocoa", "Cream"
}

local function getResolveHandle()
    local res = (bmd and bmd.scriptapp and bmd.scriptapp("Resolve")) or (Resolve and Resolve())
    return res
end

local function getActiveTimeline(project, fallbackTl)
    local tl = nil
    pcall(function() tl = project:GetCurrentTimeline() end)
    return tl or fallbackTl
end

local function isTrackEnabled(tl, trackIndex)
    local enabled = true
    pcall(function()
        local val = tl:GetIsTrackEnabled("video", trackIndex)
        if val == false then enabled = false end
    end)
    return enabled
end

local function isClipEnabled(clip)
    local enabled = true
    pcall(function()
        local val = clip:GetClipEnabled()
        if val == false then enabled = false end
    end)
    return enabled
end

local function getGroupKey(clipInfo, matchByPath)
    local mpi = clipInfo.mediaPoolItem
    if matchByPath then
        local fp = nil
        pcall(function() fp = mpi:GetClipProperty("File Path") end)
        if type(fp) == "string" and fp ~= "" then
            return "fp:" .. fp:gsub("\\", "/"):lower()
        end
    end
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
    return "ref:" .. tostring(mpi)
end

local function hasTimelineSelectionAPI(tl)
    if tl == nil then return false end
    local ok, hasFn = pcall(function() return tl.GetSelectedClips ~= nil end)
    return ok and hasFn
end

local function isTransitionItem(clip)
    local itemType = nil
    pcall(function()
        if clip.GetType ~= nil then itemType = clip:GetType() end
    end)
    return type(itemType) == "string" and itemType:lower() == "transition"
end

local function getSelectedVideoItemSet(tl)
    local sel = nil
    pcall(function()
        if tl.GetSelectedClips ~= nil then sel = tl:GetSelectedClips() end
    end)
    if type(sel) ~= "table" then return {}, 0 end
    local set = {}
    local count = 0
    for k, item in pairs(sel) do
        if k ~= "__flags" and (type(item) == "userdata" or type(item) == "table") and not isTransitionItem(item) then
            local uid = nil
            pcall(function() uid = item:GetUniqueId() end)
            if uid and uid ~= "" then
                set["uid:" .. tostring(uid)] = true
            else
                set["ref:" .. tostring(item)] = true
            end
            count = count + 1
        end
    end
    return set, count
end

local function getAllClips(tl, skipDisabled, selectedOnly)
    local clipList = {}
    if not tl then return clipList end
    local selSet = nil
    if selectedOnly then
        local selCount = 0
        selSet, selCount = getSelectedVideoItemSet(tl)
        if selCount == 0 then
            print("WARNING: 'Selected clips only' is enabled, but no timeline clips are selected. Aborting safely.")
            return clipList
        end
    end
    local tracksCount = tl:GetTrackCount("video") or 0
    print("Scanning " .. tracksCount .. " video track(s)...")

    for trackIndex = 1, tracksCount do
        if skipDisabled and not isTrackEnabled(tl, trackIndex) then
            -- Skip disabled video track
        else
            local clipsInTrack = tl:GetItemListInTrack("video", trackIndex)
            if type(clipsInTrack) == "table" then
                for _, clip in ipairs(clipsInTrack) do
                    if not isTransitionItem(clip) then
                        local inScope = true
                        if selSet ~= nil then
                            local uid = nil
                            pcall(function() uid = clip:GetUniqueId() end)
                            local key = (uid and uid ~= "") and ("uid:" .. tostring(uid)) or ("ref:" .. tostring(clip))
                            inScope = selSet[key] == true
                        end
                        if inScope and not (skipDisabled and not isClipEnabled(clip)) then
                            local mediaPoolItem = clip:GetMediaPoolItem()
                            if mediaPoolItem then
                                local sourceName = mediaPoolItem:GetName() or clip:GetName() or "Unnamed"
                                table.insert(clipList, {
                                    clip = clip,
                                    mediaPoolItem = mediaPoolItem,
                                    startFrame = clip:GetStart() or 0,
                                    name = clip:GetName() or sourceName,
                                    sourceName = sourceName,
                                    trackIndex = trackIndex,
                                })
                            end
                        end
                    end
                end
            end
        end
    end

    table.sort(clipList, function(a, b)
        if a.startFrame == b.startFrame then
            return a.trackIndex < b.trackIndex
        end
        return a.startFrame < b.startFrame
    end)

    print("Total valid clips collected for analysis: " .. #clipList)
    return clipList
end

local function isDuplicateMarker(info)
    if type(info) ~= "table" then return false end
    if info.customData == MARKER_CUSTOM_DATA then return true end
    if type(info.name) == "string" and info.name:match("^Dup Set #%d+") then
        return true
    end
    return false
end

local function clearDuplicateMarkers(tl)
    if not tl then return 0 end
    local cleared = 0
    local tracksCount = tl:GetTrackCount("video") or 0
    for trackIndex = 1, tracksCount do
        local clips = tl:GetItemListInTrack("video", trackIndex)
        if type(clips) == "table" then
            for _, clip in ipairs(clips) do
                if not isTransitionItem(clip) then
                    local markers = clip:GetMarkers()
                    if type(markers) == "table" then
                        local clipHadDelete = false
                        for frameId, info in pairs(markers) do
                            if isDuplicateMarker(info) then
                                if clip:DeleteMarkerAtFrame(frameId) then
                                    clipHadDelete = true
                                end
                            end
                        end
                        if clipHadDelete then
                            cleared = cleared + 1
                        end
                    end
                end
            end
        end
    end
    return cleared
end

local function getClipSourceBounds(clip)
    local s, e = nil, nil
    pcall(function()
        s = clip:GetSourceStartFrame()
        e = clip:GetSourceEndFrame()
    end)
    if type(s) == "number" and type(e) == "number" then
        return math.min(s, e), math.max(s, e)
    end
    local left, dur = nil, nil
    pcall(function()
        left = clip:GetLeftOffset()
        dur = clip:GetDuration()
    end)
    if type(left) == "number" and type(dur) == "number" and dur > 0 then
        return left, left + dur - 1
    end
    return nil, nil
end

local function pickFreeMarkerFrame(clip, lo, hi, ideal)
    local markers = clip:GetMarkers()
    if type(markers) ~= "table" then
        return ideal
    end
    local occupied = {}
    for f, _ in pairs(markers) do
        occupied[math.floor(tonumber(f) or f)] = true
    end
    if not occupied[ideal] then
        return ideal
    end
    local maxOffset = math.max(ideal - lo, hi - ideal)
    for d = 1, maxOffset do
        if ideal + d <= hi and not occupied[ideal + d] then
            return ideal + d
        end
        if ideal - d >= lo and not occupied[ideal - d] then
            return ideal - d
        end
    end
    return ideal
end

local function loadPrefs(fusion)
    local cfg = { skipDisabled = true, matchByPath = false, clearPrevious = true, selectedOnly = false }
    if not fusion then return cfg end
    pcall(function()
        local sd = fusion:GetData(PREFS_KEY .. ".skipDisabled")
        if sd ~= nil then cfg.skipDisabled = (sd == true) end
        local mp = fusion:GetData(PREFS_KEY .. ".matchByPath")
        if mp ~= nil then cfg.matchByPath = (mp == true) end
        local cp = fusion:GetData(PREFS_KEY .. ".clearPrevious")
        if cp ~= nil then cfg.clearPrevious = (cp == true) end
        local so = fusion:GetData(PREFS_KEY .. ".selectedOnly")
        if so ~= nil then cfg.selectedOnly = (so == true) end
    end)
    return cfg
end

local function savePrefs(fusion, cfg)
    if not fusion then return end
    pcall(function()
        fusion:SetData(PREFS_KEY .. ".skipDisabled", cfg.skipDisabled)
        fusion:SetData(PREFS_KEY .. ".matchByPath", cfg.matchByPath)
        fusion:SetData(PREFS_KEY .. ".clearPrevious", cfg.clearPrevious)
        fusion:SetData(PREFS_KEY .. ".selectedOnly", cfg.selectedOnly)
    end)
end

local function showConfigDialog(fusion, project, initialTl)
    local fuObj = (fu ~= nil) and fu or fusion
    if not fuObj or not fuObj.UIManager then
        return loadPrefs(fusion)
    end
    local ui = fuObj.UIManager
    local disp = bmd.UIDispatcher(ui)
    local cfg = loadPrefs(fusion)
    local result = nil

    local canSelect = hasTimelineSelectionAPI(initialTl)
    local win = disp:AddWindow({
        WindowTitle = "Mark Duplicate Clips (v" .. SCRIPT_VERSION .. ")",
        ID = "DupWin",
        Geometry = { 100, 100, 440, 250 },
        Spacing = 10,
        ui:VGroup{
            ID = "root",
            ui:CheckBox{
                ID = "SelectedOnly",
                Text = "Selected clips only" .. (canSelect and "" or " (requires Resolve 21.0.4+)"),
                Checked = canSelect and cfg.selectedOnly or false,
                Enabled = canSelect,
            },
            ui:CheckBox{
                ID = "SkipDisabled",
                Text = "Skip disabled tracks and clips",
                Checked = cfg.skipDisabled,
            },
            ui:CheckBox{
                ID = "MatchByPath",
                Text = "Match duplicates by source File Path (across separate bin imports)",
                Checked = cfg.matchByPath,
            },
            ui:CheckBox{
                ID = "ClearPrevious",
                Text = "Replace previous duplicate markers before marking",
                Checked = cfg.clearPrevious,
            },
            ui:VGap(8),
            ui:Button{ ID = "ClearOnlyButton", Text = "Clear Duplicate Markers Now" },
            ui:VGap(8),
            ui:HGroup{
                ui:Button{ ID = "CancelButton", Text = "Cancel" },
                ui:Button{ ID = "RunButton", Text = "Mark Duplicates" },
            },
        },
    })
    local itm = win:GetItems()

    function win.On.DupWin.Close(ev) result = nil; disp:ExitLoop() end
    function win.On.CancelButton.Clicked(ev) result = nil; disp:ExitLoop() end
    function win.On.RunButton.Clicked(ev)
        cfg.selectedOnly = canSelect and itm.SelectedOnly.Checked or false
        cfg.skipDisabled = itm.SkipDisabled.Checked
        cfg.matchByPath = itm.MatchByPath.Checked
        cfg.clearPrevious = itm.ClearPrevious.Checked
        savePrefs(fusion, cfg)
        result = cfg
        disp:ExitLoop()
    end
    function win.On.ClearOnlyButton.Clicked(ev)
        local tl = getActiveTimeline(project, initialTl)
        local cleared = clearDuplicateMarkers(tl)
        itm.ClearOnlyButton.Text = string.format("Cleared Duplicate Markers (%d clip(s))", cleared)
        print(string.format("Cleared duplicate markers from %d clip(s).", cleared))
    end

    win:Show()
    disp:RunLoop()
    win:Hide()
    return result
end

local function findAndMarkDuplicates()
    local resolve = getResolveHandle()
    if resolve == nil then
        print("Error: Unable to connect to DaVinci Resolve.")
        return
    end
    local fusion = resolve:Fusion()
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
    local initialTl = project:GetCurrentTimeline()
    if initialTl == nil then
        print("ERROR: No timeline is open. Please open a timeline.")
        return
    end

    local cfg = showConfigDialog(fusion, project, initialTl)
    if cfg == nil then
        print("Operation canceled by user.")
        return
    end

    local timeline = getActiveTimeline(project, initialTl)
    if timeline == nil then
        print("ERROR: No timeline is active.")
        return
    end

    if cfg.clearPrevious then
        local cleared = clearDuplicateMarkers(timeline)
        if cleared > 0 then
            print(string.format("Cleared previous duplicate markers from %d clip(s).", cleared))
        end
    end

    local clips = getAllClips(timeline, cfg.skipDisabled, cfg.selectedOnly and hasTimelineSelectionAPI(timeline))
    if #clips < 2 then
        print("Not enough clips found in the timeline to search for duplicates.")
        return
    end

    print("Scanning for duplicates among " .. #clips .. " clip(s)...")
    local groups = {}
    local groupOrder = {}
    for _, clipInfo in ipairs(clips) do
        local key = getGroupKey(clipInfo, cfg.matchByPath)
        if not groups[key] then
            groups[key] = {}
            table.insert(groupOrder, key)
        end
        table.insert(groups[key], clipInfo)
    end

    local duplicateSets = {}
    for _, key in ipairs(groupOrder) do
        local bucket = groups[key]
        if #bucket >= 2 then
            table.insert(duplicateSets, bucket)
        end
    end

    local totalMarkersAttempted = 0
    local totalMarkersSucceeded = 0

    if #duplicateSets > 0 then
        print("\nMarking " .. #duplicateSets .. " duplicate set(s)...")
        for setIndex, duplicateSet in ipairs(duplicateSets) do
            local colorIndex = (setIndex - 1) % #colors + 1
            local color = colors[colorIndex]
            print(string.format("Marking Set #%d (%d clips) with Color: %s",
                setIndex, #duplicateSet, color))

            for i, clipInfo in ipairs(duplicateSet) do
                local markerText = string.format("Dup Set #%d (%d/%d)", setIndex, i, #duplicateSet)
                local markerNote = "Duplicate of source: " .. clipInfo.sourceName
                local lo, hi = getClipSourceBounds(clipInfo.clip)

                if lo ~= nil and hi ~= nil then
                    local span = math.max(0, hi - lo)
                    local ideal = lo + math.floor(span * 0.25)
                    local markerFrameId = pickFreeMarkerFrame(clipInfo.clip, lo, hi, ideal)
                    local success = clipInfo.clip:AddMarker(
                        markerFrameId, color, markerText, markerNote, 1, MARKER_CUSTOM_DATA)

                    totalMarkersAttempted = totalMarkersAttempted + 1
                    if success then
                        totalMarkersSucceeded = totalMarkersSucceeded + 1
                        print(string.format("  [%d/%d] Added marker to '%s' on V%d @ timeline %d (Source Frame: %d)",
                            i, #duplicateSet, clipInfo.name, clipInfo.trackIndex,
                            clipInfo.startFrame, markerFrameId))
                    else
                        print(string.format("  [%d/%d] FAILED to add marker to '%s' on V%d @ timeline %d (Target Source Frame: %d)",
                            i, #duplicateSet, clipInfo.name, clipInfo.trackIndex,
                            clipInfo.startFrame, markerFrameId))
                    end
                else
                    print(string.format("  [%d/%d] Skipped marker for '%s' on V%d (Could not read source bounds)",
                        i, #duplicateSet, clipInfo.name, clipInfo.trackIndex))
                end
            end
        end

        print("\n--- Summary ---")
        print("Found " .. #duplicateSets .. " set(s) of duplicate clips.")
        print("Attempted to add " .. totalMarkersAttempted .. " marker(s).")
        print("Successfully added " .. totalMarkersSucceeded .. " marker(s).")
        if totalMarkersSucceeded < totalMarkersAttempted then
            print("WARNING: Some markers could not be added (check locked tracks or occupied source frames).")
        end
    else
        print("\n--- Summary ---")
        print("No duplicate clips were found in the timeline.")
    end
end

print("--- Starting Timeline Duplicate Clip Marker Script (v" .. SCRIPT_VERSION .. ") ---")
findAndMarkDuplicates()
print("--- Script Finished ---")