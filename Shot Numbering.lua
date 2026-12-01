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

-- Script to set Shot metadata field for clips in the timeline
-- Version: 1.6
-- Assigns sequential shot numbers based strictly on timeline order.
-- 'Shot' metadata is set ONLY on the first instance of each source clip encountered.
-- Duplicate instances have their 'Shot' metadata UNCHANGED, but receive a marker
-- showing the sequential number they consumed in the timeline order.
-- Every clip consumes a number in the sequence.
-- Allows configuration of prefix, padding, increments, custom start, skipping
-- disabled clips/tracks, and overwriting existing values.
--
-- Scope can be limited to the clips selected on the timeline, which needs
-- Timeline:GetSelectedClips() (DaVinci Resolve 21.0.4+). If 'Selected clips only'
-- is chosen and nothing (or no video clip) is selected, the script aborts safely
-- without modifying any metadata or markers.

local SCRIPT_VERSION = "1.6"
local PREFS_KEY = "ResolveConformTools.ShotNumbering"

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
            for _, item in pairs(sel) do
                if item then table.insert(items, item) end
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
function GetOrderedTimelineItems(tl, skipDisabled)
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
                    for _, item in ipairs(trackItems) do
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
    table.sort(allItems, function(a, b)
        if a.start == b.start then
            return a.trackIndex < b.trackIndex
        end
        return a.start < b.start
    end)
    return allItems
end


-- Highest shot number already present in 'Shot' metadata on the timeline for `prefix`.
function FindHighestShotMetadata(items, prefix)
    prefix = prefix or ""
    local highest = nil
    for _, itemData in ipairs(items) do
        local mpi = nil
        pcall(function() mpi = itemData.item:GetMediaPoolItem() end)
        if mpi then
            local shotVal = nil
            pcall(function() shotVal = mpi:GetMetadata("Shot") end)
            if type(shotVal) == "string" and shotVal:sub(1, #prefix) == prefix then
                local digits = shotVal:sub(#prefix + 1):match("^(%d+)")
                local n = digits and tonumber(digits)
                if n and (highest == nil or n > highest) then highest = n end
            end
        end
    end
    return highest
end


function NextShotNumber(items, prefix, increment)
    local highest = FindHighestShotMetadata(items, prefix)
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
                if mediaPoolItem:SetMetadata("Shot", "") then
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


local function loadSavedConfig()
    local cfg = {
        prefix = "",
        padding = 4,
        increment = 10,
        clearExisting = false,
        selectedOnly = false,
        numbering = "keep",
        startNumber = nil,
        skipDisabled = false,
    }
    if not fusion then return cfg end
    pcall(function()
        local p = fusion:GetData(PREFS_KEY .. ".prefix")
        if type(p) == "string" then cfg.prefix = p end
        local pad = tonumber(fusion:GetData(PREFS_KEY .. ".padding"))
        if pad and pad >= 1 and pad <= 10 then cfg.padding = math.floor(pad) end
        local inc = tonumber(fusion:GetData(PREFS_KEY .. ".increment"))
        if inc and inc >= 1 and inc <= 1000 then cfg.increment = math.floor(inc) end
        local clr = fusion:GetData(PREFS_KEY .. ".clearExisting")
        if clr ~= nil then cfg.clearExisting = (clr == true) end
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
        fusion:SetData(PREFS_KEY .. ".prefix", cfg.prefix)
        fusion:SetData(PREFS_KEY .. ".padding", cfg.padding)
        fusion:SetData(PREFS_KEY .. ".increment", cfg.increment)
        fusion:SetData(PREFS_KEY .. ".clearExisting", cfg.clearExisting)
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
    local result = nil
    local win = disp:AddWindow({
        WindowTitle = "Shot Number Configuration v" .. SCRIPT_VERSION,
        ID = "ConfigWin",
        Geometry = { 100, 100, 480, 480 },
        Spacing = 10,
        ui:VGroup{ ID = "root", Weight = 1.0,
            ui:HGroup{ ui:Label{ Text = "Prefix (optional):", Weight = 0.32 }, ui:LineEdit{ ID = "PrefixInput", Text = config.prefix, PlaceholderText = "e.g. SH_ (blank for digits only)", Weight = 0.68 } },
            ui:HGroup{ ui:Label{ Text = "Number Padding:", Weight = 0.32 }, ui:SpinBox{ ID = "PaddingInput", Value = config.padding, Minimum = 1, Maximum = 10, Weight = 0.68 } },
            ui:HGroup{ ui:Label{ Text = "Increment By:", Weight = 0.32 }, ui:SpinBox{ ID = "IncrementInput", Value = config.increment, Minimum = 1, Maximum = 1000, Weight = 0.68 } },
            ui:HGroup{ ui:Label{ Text = "Apply To:", Weight = 0.32 }, ui:ComboBox{ ID = "ScopeCombo", Weight = 0.68 } },
            ui:HGroup{ ui:Label{ Text = "Numbering:", Weight = 0.32 }, ui:ComboBox{ ID = "NumberingCombo", Weight = 0.68 } },
            ui:HGroup{
                ui:Label{ Text = "Start Number:", Weight = 0.32 },
                ui:SpinBox{ ID = "StartInput", Value = 10, Minimum = 0, Maximum = 999999999, Weight = 0.48 },
                ui:Button{ ID = "StartResetButton", Text = "Next free", Weight = 0.20 }
            },
            ui:Label{ ID = "ScopeNote", Text = "", WordWrap = true },
            ui:CheckBox{ ID = "SkipDisabledCheckBox", Text = "Skip disabled tracks and clips", Checked = config.skipDisabled },
            ui:CheckBox{ ID = "ClearCheckBox", Text = "Overwrite existing 'Shot' metadata (on first instances)", Checked = config.clearExisting },
            ui:VGap(6),
            ui:Label{ Text = "Note: Sets 'Shot' metadata using a strict sequential number only on the FIRST instance of a source clip. Duplicates consume a number but get a marker instead; metadata is unchanged.", WordWrap = true },
            ui:VGap(10),
            ui:Button{ ID = "ClearMarkersButton", Text = "Clear 'Shotnumber Status' Markers Now" },
            ui:VGap(10),
            ui:HGroup{ Weight = 0, ui:Button{ ID = "CancelButton", Text = "Cancel" }, ui:Button{ ID = "OKButton", Text = "Run Numbering" } }
        }
    })
    local itm = win:GetItems()

    itm.ScopeCombo:AddItem("Whole timeline")
    itm.ScopeCombo:AddItem("Selected clips only")
    itm.NumberingCombo:AddItem("Keep full-timeline numbers")
    itm.NumberingCombo:AddItem("Renumber selection from the first number")
    itm.NumberingCombo:AddItem("Start at a custom number")

    local hasSelApi = HasTimelineSelectionAPI(GetActiveTimeline())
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

    -- Snapshot existing 'Shot' metadata values once so typing Prefix doesn't
    -- trigger Resolve IPC scans per keystroke. Re-scanned on Next free click.
    local cachedShots = {}
    local function refreshShotCache()
        cachedShots = {}
        local items = GetOrderedTimelineItems(GetActiveTimeline(), itm.SkipDisabledCheckBox.Checked)
        for _, itemData in ipairs(items) do
            local mpi = nil
            pcall(function() mpi = itemData.item:GetMediaPoolItem() end)
            if mpi then
                local shotVal = nil
                pcall(function() shotVal = mpi:GetMetadata("Shot") end)
                if type(shotVal) == "string" and shotVal ~= "" then
                    table.insert(cachedShots, shotVal)
                end
            end
        end
    end

    local function nextFromCache(prefix, increment)
        prefix = prefix or ""
        local highest = nil
        for _, shotVal in ipairs(cachedShots) do
            if shotVal:sub(1, #prefix) == prefix then
                local digits = shotVal:sub(#prefix + 1):match("^(%d+)")
                local n = digits and tonumber(digits)
                if n and (highest == nil or n > highest) then highest = n end
            end
        end
        local n = (highest == nil) and increment or (highest + increment)
        if n < 0 then n = 0 end
        if n > 999999999 then n = 999999999 end
        return n
    end

    local startEdited = false
    local settingStart = false
    local function refreshStartDefault(rescan)
        if rescan then refreshShotCache() end
        local n = nextFromCache(itm.PrefixInput.Text, itm.IncrementInput.Value)
        settingStart = true
        itm.StartInput.Value = n
        settingStart = false
        startEdited = false
    end

    local function updateNumberingEnables()
        if itm.ScopeCombo.CurrentIndex ~= 1 and itm.NumberingCombo.CurrentIndex == 1 then
            itm.NumberingCombo.CurrentIndex = 0
        end
        local custom = (itm.NumberingCombo.CurrentIndex == 2)
        itm.StartInput.Enabled = custom
        itm.StartResetButton.Enabled = custom
    end

    refreshShotCache()
    refreshStartDefault(false)
    updateNumberingEnables()

    if not hasSelApi then
        itm.ScopeCombo.Enabled = false
        itm.ScopeNote.Text = "'Selected clips only' needs DaVinci Resolve 21.0.4 or newer."
    else
        itm.ScopeNote.Text = "Selection is read when this dialog closes, so you can select clips now."
    end

    function win.On.ScopeCombo.CurrentIndexChanged(ev) updateNumberingEnables() end
    function win.On.NumberingCombo.CurrentIndexChanged(ev) updateNumberingEnables() end
    function win.On.StartInput.ValueChanged(ev)
        if not settingStart then startEdited = true end
    end
    function win.On.PrefixInput.TextChanged(ev)
        if not startEdited then refreshStartDefault(false) end
    end
    function win.On.IncrementInput.ValueChanged(ev)
        if not startEdited then refreshStartDefault(false) end
    end
    function win.On.SkipDisabledCheckBox.Clicked(ev)
        if not startEdited then refreshStartDefault(true) else refreshShotCache() end
    end
    function win.On.StartResetButton.Clicked(ev) refreshStartDefault(true) end
    function win.On.ConfigWin.Close(ev) disp:ExitLoop() end
    function win.On.CancelButton.Clicked(ev) result = nil; disp:ExitLoop() end
    function win.On.OKButton.Clicked(ev)
        config.prefix = itm.PrefixInput.Text
        config.padding = itm.PaddingInput.Value
        config.increment = itm.IncrementInput.Value
        config.clearExisting = itm.ClearCheckBox.Checked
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
            itm.ClearMarkersButton.Text = "No video clips selected (nothing cleared)"
            return
        end
        local cleared = ClearMarkersByNote("Shotnumber Status", selectedOnly or ordered)
        itm.ClearMarkersButton.Text = string.format("Cleared Status Markers (%d clips)", cleared)
        print("--- Marker Clearing Complete ---")
    end
    win:Show(); disp:RunLoop(); win:Hide()
    return result
end


-- *** REVISED Main script execution (Strict Sequential, Duplicates Marked) ***
function Main()
    local config = ShowConfigDialog()
    if config == nil then print("\nOperation canceled by user."); return false end

    local prefix = config.prefix or ""
    local padding = config.padding
    local shotStep = config.increment
    local clearExisting = config.clearExisting
    local skipDisabled = (config.skipDisabled == true)
    local formatString = "%0" .. tostring(padding) .. "d"
    local markerNote = "Shotnumber Status"

    print("\n--- Starting Shot Numbering (v" .. SCRIPT_VERSION .. " - Strict Sequential, Duplicates Marked) ---")
    print("Configuration:")
    print(string.format("  Prefix: '%s', Padding: %d, Increment: %d, Overwrite Existing (First Instances): %s",
        prefix, padding, shotStep, clearExisting and "Yes" or "No"))

    local tl = GetActiveTimeline()
    print(string.format("  Timeline: %s", tl:GetName()))

    local items = GetOrderedTimelineItems(tl, skipDisabled)
    if #items == 0 then print("\nNo video clips found on the timeline."); return false end

    local orderedItems, selectedOnly, scopeLabel, aborted =
        ApplySelectionScope(items, config.selectedOnly, tl)
    if aborted then
        print("No clips were modified.")
        return false
    end

    local customStart = (config.numbering == "custom")
    local renumberFromScratch = (selectedOnly ~= nil) and (config.numbering == "renumber")
    local firstNumber = shotStep
    if customStart then
        firstNumber = tonumber(config.startNumber) or NextShotNumber(items, prefix, shotStep)
    end

    print(string.format("  Scope: %s", scopeLabel))
    if customStart then
        print(string.format("  Numbering: start at %s%s", prefix, string.format(formatString, firstNumber)))
    else
        print(string.format("  Numbering: %s", renumberFromScratch
            and "renumber selection from the first number"
            or "keep full-timeline numbers"))
    end

    local workList = {}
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

    local appliedItems = {}
    for _, entry in ipairs(workList) do
        if entry.apply then table.insert(appliedItems, entry.data) end
    end

    if clearExisting then
        print("\nOverwriting existing 'Shot' metadata on in-scope first instances.")
    else
        print("\nPreserving existing 'Shot' metadata where found.")
    end

    -- Keyed by MediaPoolItemKey (UID/MediaId) so separate Resolve API proxies
    -- for the same source clip never reset duplicate detection.
    local processedMediaPoolItems = {}

    local currentShotNumberValue = firstNumber
    local modifiedCount = 0
    local duplicateMarkerCount = 0
    local firstInstanceSkippedCount = 0
    local firstInstanceMarkerCount = 0
    local skippedOutOfScope = 0

    print(string.format("\nProcessing %d timeline items...", #workList))
    if #appliedItems ~= #workList then
        print(string.format("  (writing to %d of them; the rest are walked only to keep the numbering aligned)", #appliedItems))
    end
    print(string.format("Using format: '%s%s', Starting number: %s%s",
        prefix, formatString, prefix, string.format(formatString, currentShotNumberValue)))

    for _, entry in ipairs(workList) do
        local itemData = entry.data
        local timelineItem = itemData.item
        local mediaPoolItem = timelineItem:GetMediaPoolItem()
        local currentSequentialShotString = prefix .. string.format(formatString, currentShotNumberValue)

        if mediaPoolItem then
            local clipName = mediaPoolItem:GetName() or "Unnamed Clip"
            local clipInfoStr = string.format("'%s' (T%d @ %d)", clipName, itemData.trackIndex, itemData.start)
            local mpiKey = MediaPoolItemKey(mediaPoolItem)

            local isFirstInstance = not processedMediaPoolItems[mpiKey]
            processedMediaPoolItems[mpiKey] = true

            if not entry.apply then
                skippedOutOfScope = skippedOutOfScope + 1
            elseif isFirstInstance then
                local currentShotMetadata = mediaPoolItem:GetMetadata("Shot")

                if clearExisting or not currentShotMetadata or currentShotMetadata == "" then
                    if mediaPoolItem:SetMetadata("Shot", currentSequentialShotString) then
                        print(string.format("Set First Instance %s Shot to '%s'", clipInfoStr, currentSequentialShotString))
                        modifiedCount = modifiedCount + 1
                    else
                        print(string.format("WARNING: Failed to set first instance %s Shot to '%s'", clipInfoStr, currentSequentialShotString))
                    end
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
                print(string.format("Duplicate Instance %s - Metadata unchanged. Adding marker with sequential number '%s'", clipInfoStr, currentSequentialShotString))
                if AddMarker(timelineItem, currentSequentialShotString, "Cyan", markerNote .. " - Duplicate") then
                    duplicateMarkerCount = duplicateMarkerCount + 1
                else
                    print(string.format("  WARNING: Failed to add duplicate marker to %s", clipInfoStr))
                end
            end
        else
            print(string.format("Warning: Skipping item at T%d @ %d - Could not get Media Pool Item.", itemData.trackIndex, itemData.start))
        end

        currentShotNumberValue = currentShotNumberValue + shotStep
    end

    print("\n--- Shot Numbering Summary ---")
    print(string.format("Scope: %s", scopeLabel))
    print(string.format("Items walked for numbering: %d", #workList))
    print(string.format("Clips written to: %d", #appliedItems))
    if skippedOutOfScope > 0 then
        print(string.format("  Walked but left untouched (outside selection): %d", skippedOutOfScope))
    end
    print(string.format("  'Shot' metadata set/overwritten (on first instances): %d", modifiedCount))
    print(string.format("  First instances skipped (metadata preserved): %d", firstInstanceSkippedCount))
    print(string.format("  Markers added for duplicate instances: %d", duplicateMarkerCount))
    print(string.format("  Markers added for skipped first instances: %d", firstInstanceMarkerCount))
    print(string.format("  Total markers added: %d", duplicateMarkerCount + firstInstanceMarkerCount))

    return true
end

-- Run the script
Main()
print("\n--- Script Finished ---")