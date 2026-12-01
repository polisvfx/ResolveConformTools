#!/usr/bin/env lua
--
-- Shot Numbering (Clip Name) - part of ResolveConformTools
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

-- Script to set sequential shot numbers as Clip Names on timeline items
-- Version: 1.3
-- Requires: DaVinci Resolve 20.2+ (uses TimelineItem:SetName API)
--
-- Uses TimelineItem:SetName() to rename each clip instance on the timeline.
-- Each timeline item gets its own unique sequential name, regardless of
-- whether the same source clip appears multiple times.
-- Original clip names can be preserved as a suffix.
--
-- Scope can be limited to the clips selected on the timeline, which needs
-- Timeline:GetSelectedClips() (DaVinci Resolve 21.0.4+). If 'Selected clips only'
-- is chosen and nothing (or no video clip) is selected, the script aborts safely
-- without renaming or restoring any clips.

local SCRIPT_VERSION = "1.3"
local PREFS_KEY = "ResolveConformTools.ShotNumberingClipName"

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

function GetActiveTimeline()
    local tl = nil
    pcall(function() tl = project:GetCurrentTimeline() end)
    return tl or timeline
end


function HasTimelineSelectionAPI(tl)
    local present = false
    pcall(function() present = (tl.GetSelectedClips ~= nil) end)
    return present
end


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


function StripMediaExtension(name)
    if type(name) ~= "string" then return name end
    local stem, ext = name:match("^(.+)%.([^.]+)$")
    if stem and stem ~= "" and ext and MEDIA_EXTENSIONS[ext:lower()] then
        return stem
    end
    return name
end


function FindHighestShotNumber(items, prefix)
    prefix = prefix or ""
    local highest = nil
    for _, itemData in ipairs(items) do
        local name = nil
        pcall(function() name = itemData.item:GetName() end)
        if type(name) == "string" and name:sub(1, #prefix) == prefix then
            local digits = name:sub(#prefix + 1):match("^(%d+)")
            local n = digits and tonumber(digits)
            if n and (highest == nil or n > highest) then highest = n end
        end
    end
    return highest
end


function NextShotNumber(items, prefix, increment)
    local highest = FindHighestShotNumber(items, prefix)
    local n = (highest == nil) and increment or (highest + increment)
    if n < 0 then n = 0 end
    if n > 999999999 then n = 999999999 end
    return n
end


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


local function hasSetNameAPI(tl)
    local items = GetOrderedTimelineItems(tl, false)
    if #items == 0 then return true end
    local present = false
    pcall(function() present = (items[1].item.SetName ~= nil) end)
    return present
end

local function loadSavedConfig()
    local cfg = {
        prefix = "SH_",
        padding = 4,
        increment = 10,
        includeOriginalName = false,
        separator = "_",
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
        local sep = fusion:GetData(PREFS_KEY .. ".separator")
        if type(sep) == "string" then cfg.separator = sep end
        local incOrig = fusion:GetData(PREFS_KEY .. ".includeOriginalName")
        if incOrig ~= nil then cfg.includeOriginalName = (incOrig == true) end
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
        fusion:SetData(PREFS_KEY .. ".separator", cfg.separator)
        fusion:SetData(PREFS_KEY .. ".includeOriginalName", cfg.includeOriginalName)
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
        WindowTitle = "Shot Numbering - Clip Name (v" .. SCRIPT_VERSION .. ")",
        ID = "ConfigWin",
        Geometry = { 100, 100, 480, 500 },
        Spacing = 10,
        ui:VGroup{ ID = "root", Weight = 1.0,
            ui:HGroup{
                ui:Label{ Text = "Prefix:", Weight = 0.3 },
                ui:LineEdit{ ID = "PrefixInput", Text = config.prefix, PlaceholderText = "e.g. SH_", Weight = 0.7 }
            },
            ui:HGroup{
                ui:Label{ Text = "Number Padding:", Weight = 0.3 },
                ui:SpinBox{ ID = "PaddingInput", Value = config.padding, Minimum = 1, Maximum = 10, Weight = 0.7 }
            },
            ui:HGroup{
                ui:Label{ Text = "Increment By:", Weight = 0.3 },
                ui:SpinBox{ ID = "IncrementInput", Value = config.increment, Minimum = 1, Maximum = 1000, Weight = 0.7 }
            },
            ui:HGroup{
                ui:Label{ Text = "Separator:", Weight = 0.3 },
                ui:LineEdit{ ID = "SeparatorInput", Text = config.separator, PlaceholderText = "e.g. _", Weight = 0.7 }
            },
            ui:HGroup{
                ui:Label{ Text = "Apply To:", Weight = 0.3 },
                ui:ComboBox{ ID = "ScopeCombo", Weight = 0.7 }
            },
            ui:HGroup{
                ui:Label{ Text = "Numbering:", Weight = 0.3 },
                ui:ComboBox{ ID = "NumberingCombo", Weight = 0.7 }
            },
            ui:HGroup{
                ui:Label{ Text = "Start Number:", Weight = 0.3 },
                ui:SpinBox{ ID = "StartInput", Value = 10, Minimum = 0, Maximum = 999999999, Weight = 0.5 },
                ui:Button{ ID = "StartResetButton", Text = "Next free", Weight = 0.2 }
            },
            ui:Label{ ID = "ScopeNote", Text = "", WordWrap = true },
            ui:CheckBox{
                ID = "SkipDisabledCheckBox",
                Text = "Skip disabled tracks and clips",
                Checked = config.skipDisabled
            },
            ui:CheckBox{
                ID = "IncludeOriginalCheckBox",
                Text = "Append original clip name as suffix",
                Checked = config.includeOriginalName
            },
            ui:VGap(5),
            ui:Label{
                Text = "Requires DaVinci Resolve 20.2+. Uses TimelineItem:SetName() to rename each clip instance independently. The Media Pool source clip is not affected.",
                WordWrap = true
            },
            ui:VGap(8),
            ui:Button{ ID = "RestoreButton", Text = "Restore Original Clip Names" },
            ui:VGap(8),
            ui:HGroup{ Weight = 0,
                ui:Button{ ID = "CancelButton", Text = "Cancel" },
                ui:Button{ ID = "OKButton", Text = "Run Numbering" }
            }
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

    -- Cache clip names once on open (re-fetched on Next free click) so typing
    -- in PrefixInput never triggers Resolve IPC scans per keystroke.
    local cachedNames = {}
    local function refreshNameCache()
        cachedNames = {}
        local items = GetOrderedTimelineItems(GetActiveTimeline(), itm.SkipDisabledCheckBox.Checked)
        for _, itemData in ipairs(items) do
            local name = nil
            pcall(function() name = itemData.item:GetName() end)
            if type(name) == "string" then
                table.insert(cachedNames, name)
            end
        end
    end

    local function nextFromCache(prefix, increment)
        prefix = prefix or ""
        local highest = nil
        for _, name in ipairs(cachedNames) do
            if name:sub(1, #prefix) == prefix then
                local digits = name:sub(#prefix + 1):match("^(%d+)")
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
        if rescan then refreshNameCache() end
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
    refreshNameCache()
    refreshStartDefault(false)
    updateNumberingEnables()

    if not hasSetNameAPI(GetActiveTimeline()) then
        itm.ScopeNote.Text = "WARNING: TimelineItem:SetName() is unavailable on this Resolve build (requires 20.2+)."
    elseif not hasSelApi then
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
        if not startEdited then refreshStartDefault(true) else refreshNameCache() end
    end
    function win.On.StartResetButton.Clicked(ev) refreshStartDefault(true) end
    function win.On.ConfigWin.Close(ev) disp:ExitLoop() end
    function win.On.CancelButton.Clicked(ev) result = nil; disp:ExitLoop() end
    function win.On.OKButton.Clicked(ev)
        config.prefix = itm.PrefixInput.Text
        config.padding = itm.PaddingInput.Value
        config.increment = itm.IncrementInput.Value
        config.separator = itm.SeparatorInput.Text
        config.skipDisabled = itm.SkipDisabledCheckBox.Checked
        config.includeOriginalName = itm.IncludeOriginalCheckBox.Checked
        config.selectedOnly = (itm.ScopeCombo.CurrentIndex == 1)
        local numberingIndex = itm.NumberingCombo.CurrentIndex
        if numberingIndex == 2 then
            config.numbering = "custom"
            config.startNumber = itm.StartInput.Value
        elseif numberingIndex == 1 then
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

    function win.On.RestoreButton.Clicked(ev)
        print("\n--- Restoring Original Clip Names ---")
        local tl = GetActiveTimeline()
        local ordered = GetOrderedTimelineItems(tl, itm.SkipDisabledCheckBox.Checked)
        local _, selectedOnly, scopeLabel, aborted =
            ApplySelectionScope(ordered, itm.ScopeCombo.CurrentIndex == 1, tl)
        print("Scope: " .. scopeLabel)
        if aborted then
            itm.RestoreButton.Text = "No video clips selected (nothing restored)"
            return
        end
        local restored = RestoreOriginalClipNames(selectedOnly or ordered)
        itm.RestoreButton.Text = string.format("Restored (%d clips, %s)", restored, scopeLabel)
        print("--- Restore Complete ---")
    end

    win:Show()
    disp:RunLoop()
    win:Hide()
    return result
end


-- Main script execution
function Main()
    local config = ShowConfigDialog()
    if config == nil then
        print("\nOperation canceled by user.")
        return false
    end

    local prefix = config.prefix or ""
    local padding = config.padding
    local shotStep = config.increment
    local separator = config.separator or "_"
    local includeOriginalName = config.includeOriginalName
    local skipDisabled = (config.skipDisabled == true)
    local formatString = "%0" .. tostring(padding) .. "d"

    print("\n--- Starting Shot Numbering - Clip Name (v" .. SCRIPT_VERSION .. ") ---")
    print("Configuration:")
    print(string.format("  Prefix: '%s', Padding: %d, Increment: %d", prefix, padding, shotStep))
    print(string.format("  Include original name: %s, Separator: '%s'", includeOriginalName and "Yes" or "No", separator))

    local tl = GetActiveTimeline()
    print(string.format("  Timeline: %s", tl:GetName()))

    local items = GetOrderedTimelineItems(tl, skipDisabled)
    if #items == 0 then
        print("\nNo video clips found on the timeline.")
        return false
    end

    if not hasSetNameAPI(tl) then
        print("\nError: TimelineItem:SetName() is not available on this Resolve build (requires 20.2+).")
        return false
    end

    local orderedItems, selectedOnly, scopeLabel, aborted =
        ApplySelectionScope(items, config.selectedOnly, tl)
    if aborted then
        print("No clips were renamed.")
        return false
    end

    local customStart = (config.numbering == "custom")
    local renumberFromScratch = (selectedOnly ~= nil) and (config.numbering == "renumber")

    local firstNumber = shotStep
    if customStart then
        firstNumber = tonumber(config.startNumber)
            or NextShotNumber(items, prefix, shotStep)
    end

    print(string.format("  Scope: %s", scopeLabel))
    if customStart then
        print(string.format("  Numbering: start at %s", string.format(formatString, firstNumber)))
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

    local appliedCount = 0
    for _, entry in ipairs(workList) do
        if entry.apply then appliedCount = appliedCount + 1 end
    end

    local currentShotNumberValue = firstNumber
    local renamedCount = 0
    local failedCount = 0
    local skippedOutOfScope = 0

    local previewNumber = string.format(formatString, currentShotNumberValue)
    local previewName = prefix .. previewNumber
    if includeOriginalName then
        previewName = previewName .. separator .. "(clipname)"
    end
    print(string.format("\nProcessing %d timeline items...", #workList))
    if appliedCount ~= #workList then
        print(string.format("  (renaming %d of them; the rest are walked only to keep the numbering aligned)", appliedCount))
    end
    print(string.format("Name pattern: '%s'", previewName))

    for _, entry in ipairs(workList) do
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
            if originalName ~= "" then
                originalName = StripMediaExtension(originalName)
                local trimmed = originalName:match("^(.-)[%s%._%-]*%[%d+%-%d+%]$")
                if trimmed and trimmed ~= "" then
                    originalName = trimmed
                end
                newName = newName .. separator .. originalName
            end
        end

        local currentName = timelineItem:GetName() or "Unnamed"
        local clipInfoStr = string.format("'%s' (T%d @ %d)", currentName, itemData.trackIndex, itemData.start)

        if not entry.apply then
            skippedOutOfScope = skippedOutOfScope + 1
        elseif timelineItem:SetName(newName) then
            print(string.format("  Renamed %s -> '%s'", clipInfoStr, newName))
            renamedCount = renamedCount + 1
        else
            print(string.format("  FAILED to rename %s -> '%s'", clipInfoStr, newName))
            failedCount = failedCount + 1
        end

        currentShotNumberValue = currentShotNumberValue + shotStep
    end

    print("\n--- Shot Numbering Summary ---")
    print(string.format("Scope: %s", scopeLabel))
    print(string.format("Items walked for numbering: %d", #workList))
    print(string.format("  Successfully renamed: %d", renamedCount))
    if skippedOutOfScope > 0 then
        print(string.format("  Walked but left untouched (outside selection): %d", skippedOutOfScope))
    end
    if failedCount > 0 then
        print(string.format("  Failed: %d", failedCount))
    end

    return true
end

-- Run the script
Main()
print("\n--- Script Finished ---")
