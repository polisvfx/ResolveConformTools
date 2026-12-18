--
-- Copy Timeline Settings - part of ResolveConformTools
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
Copy Timeline Settings
Version: 1.3
]]

local SCRIPT_VERSION = "1.3"

local function safeGetUid(obj)
    local uid = nil
    pcall(function() uid = obj:GetUniqueId() end)
    if uid ~= nil and uid ~= "" then
        return tostring(uid)
    end
    return nil
end

local function resolveTargetTimeline(mediaPoolItem, byUid, byName)
    local tl = nil
    pcall(function() tl = mediaPoolItem:GetTimeline() end)
    if tl ~= nil then
        return tl
    end
    local uid = safeGetUid(mediaPoolItem)
    if uid and byUid[uid] then
        return byUid[uid]
    end
    local name = mediaPoolItem:GetName()
    if name and byName[name] then
        return byName[name]
    end
    return nil
end

local function collectFolderTimelines(folder, includeSubfolders, out, seenKeys, byUid, byName, depth)
    depth = depth or 0
    if folder == nil or depth > 16 then
        return
    end
    local clips = folder:GetClipList()
    if type(clips) == "table" then
        for _, item in pairs(clips) do
            if item ~= nil and type(item) == "userdata" then
                local isTimeline = false
                pcall(function() isTimeline = (item:GetClipProperty("Type") == "Timeline") end)
                if not isTimeline then
                    pcall(function() isTimeline = (item:GetTimeline() ~= nil) end)
                end
                if isTimeline then
                    local tl = resolveTargetTimeline(item, byUid, byName)
                    local key = (tl and safeGetUid(tl)) or safeGetUid(item) or item:GetName()
                    if tl ~= nil and key and not seenKeys[key] then
                        seenKeys[key] = true
                        table.insert(out, {
                            name = tl:GetName() or item:GetName() or "Unnamed",
                            timeline = tl,
                            uid = safeGetUid(tl),
                        })
                    elseif tl == nil then
                        table.insert(out, {
                            name = item:GetName() or "Unnamed",
                            timeline = nil,
                            uid = nil,
                        })
                    end
                end
            end
        end
    end
    if includeSubfolders then
        local subs = folder:GetSubFolderList()
        if type(subs) == "table" then
            for k, sub in pairs(subs) do
                if k ~= "__flags" and (type(sub) == "userdata" or type(sub) == "table") then
                    collectFolderTimelines(sub, true, out, seenKeys, byUid, byName, depth + 1)
                end
            end
        end
    end
end

local function collectSelectedTimelines(mediaPool, out, seenKeys, byUid, byName)
    local selected = nil
    pcall(function() selected = mediaPool:GetSelectedClips() end)
    if type(selected) ~= "table" then
        return
    end
    for _, item in pairs(selected) do
        if item ~= nil and type(item) == "userdata" then
            local isTimeline = false
            pcall(function() isTimeline = (item:GetClipProperty("Type") == "Timeline") end)
            if not isTimeline then
                pcall(function() isTimeline = (item:GetTimeline() ~= nil) end)
            end
            if isTimeline then
                local tl = resolveTargetTimeline(item, byUid, byName)
                local key = (tl and safeGetUid(tl)) or safeGetUid(item) or item:GetName()
                if tl ~= nil and key and not seenKeys[key] then
                    seenKeys[key] = true
                    table.insert(out, {
                        name = tl:GetName() or item:GetName() or "Unnamed",
                        timeline = tl,
                        uid = safeGetUid(tl),
                    })
                elseif tl == nil then
                    table.insert(out, {
                        name = item:GetName() or "Unnamed",
                        timeline = nil,
                        uid = nil,
                    })
                end
            end
        end
    end
end

local function readTimelineSettings(tl)
    local res = nil
    pcall(function()
        if tl.GetSettings ~= nil then res = tl:GetSettings() end
    end)
    if type(res) == "table" then return res end
    pcall(function() res = tl:GetSetting() end)
    return res
end

local function hasOutputBlankingAPI(tl)
    if tl == nil then return false end
    local okGet, hasGet = pcall(function() return tl.GetOutputBlanking ~= nil end)
    local okSet, hasSet = pcall(function() return tl.SetOutputBlanking ~= nil end)
    return okGet and hasGet and okSet and hasSet
end

local function tablesEqual(a, b)
    if type(a) ~= "table" or type(b) ~= "table" then return a == b end
    for k, v in pairs(a) do
        if k ~= "__flags" and b[k] ~= v then return false end
    end
    for k, v in pairs(b) do
        if k ~= "__flags" and a[k] ~= v then return false end
    end
    return true
end

local function copyAllSettings(sourceTimeline, targetTimeline, includeBlanking)
    local sourceSettings = readTimelineSettings(sourceTimeline)
    if type(sourceSettings) ~= "table" then
        print("  ERROR: Could not read settings from source timeline.")
        return 0, 0, 0
    end
    local targetSettings = readTimelineSettings(targetTimeline)
    if type(targetSettings) ~= "table" then
        targetSettings = {}
    end

    local applied = 0
    local matching = 0
    local failedKeys = {}

    -- Apply useCustomSettings first so resolution/FPS/custom fields take.
    local customVal = sourceSettings["useCustomSettings"]
    if customVal ~= nil then
        if targetSettings["useCustomSettings"] ~= customVal then
            local okCustom = false
            pcall(function()
                if targetTimeline.SetSettings ~= nil then
                    okCustom = targetTimeline:SetSettings({ useCustomSettings = customVal }) == true
                end
            end)
            if not okCustom then
                pcall(function() okCustom = targetTimeline:SetSetting("useCustomSettings", customVal) == true end)
            end
            if okCustom then
                applied = applied + 1
            else
                table.insert(failedKeys, "useCustomSettings")
            end
        else
            matching = matching + 1
        end
    end

    local pending = {}
    local diffTable = {}
    for k, v in pairs(sourceSettings) do
        if k ~= "useCustomSettings" and k ~= "__flags" then
            if targetSettings[k] == v then
                matching = matching + 1
            else
                table.insert(pending, { key = k, value = v })
                diffTable[k] = v
            end
        end
    end
    table.sort(pending, function(a, b) return tostring(a.key) < tostring(b.key) end)

    local batchApplied = false
    if #pending > 0 then
        local okBatch, batchRes = pcall(function()
            if targetTimeline.SetSettings ~= nil then
                return targetTimeline:SetSettings(diffTable)
            end
            return false
        end)
        if okBatch and batchRes == true then
            batchApplied = true
            applied = applied + #pending
        end
    end

    if not batchApplied then
        local retry = {}
        for _, entry in ipairs(pending) do
            local ok = targetTimeline:SetSetting(entry.key, entry.value)
            if ok then
                applied = applied + 1
            else
                table.insert(retry, entry)
            end
        end

        -- Single retry only for settings that returned false (order dependency).
        local afterPass = readTimelineSettings(targetTimeline)
        if type(afterPass) ~= "table" then
            afterPass = {}
        end
        for _, entry in ipairs(retry) do
            if afterPass[entry.key] == entry.value then
                applied = applied + 1
            elseif targetTimeline:SetSetting(entry.key, entry.value) then
                applied = applied + 1
            else
                table.insert(failedKeys, tostring(entry.key))
            end
        end
    end

    -- Optional output blanking copy (Resolve 21+)
    if includeBlanking and hasOutputBlankingAPI(sourceTimeline) and hasOutputBlankingAPI(targetTimeline) then
        local okS, srcBlank = pcall(function() return sourceTimeline:GetOutputBlanking() end)
        local okT, tgtBlank = pcall(function() return targetTimeline:GetOutputBlanking() end)
        if okS and type(srcBlank) == "table" and next(srcBlank) ~= nil then
            if okT and tablesEqual(srcBlank, tgtBlank) then
                matching = matching + 1
            else
                local okSet, resSet = pcall(function() return targetTimeline:SetOutputBlanking(srcBlank) end)
                if okSet and resSet then
                    applied = applied + 1
                else
                    table.insert(failedKeys, "outputBlanking")
                end
            end
        end
    end

    print(string.format("  Result: %d applied, %d already matched, %d failed",
        applied, matching, #failedKeys))
    if #failedKeys > 0 then
        print("  Failed keys: " .. table.concat(failedKeys, ", "))
    end
    return applied, matching, #failedKeys
end

local function main()
    local resolve = (bmd and bmd.scriptapp and bmd.scriptapp("Resolve")) or (Resolve and Resolve())
    if resolve == nil then
        print("Error: Unable to connect to DaVinci Resolve.")
        return
    end
    local fuObj = (fu ~= nil) and fu or resolve:Fusion()
    if fuObj == nil then
        print("Error: Unable to get Fusion UI manager.")
        return
    end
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
    local mediaPool = project:GetMediaPool()
    if mediaPool == nil then
        print("Error: Unable to get Media Pool.")
        return
    end
    local selectedBin = mediaPool:GetCurrentFolder()
    if selectedBin == nil then
        print("Error: No Media Pool bin is selected.")
        return
    end

    local numTimelines = project:GetTimelineCount() or 0
    if numTimelines == 0 then
        print("Error: No timelines exist in the current project.")
        return
    end

    local entries = {}
    local nameCounts = {}
    local byUid = {}
    local byName = {}
    for idx = 1, numTimelines do
        local tl = project:GetTimelineByIndex(idx)
        if tl ~= nil then
            local name = tl:GetName() or ("Timeline " .. idx)
            local uid = safeGetUid(tl)
            nameCounts[name] = (nameCounts[name] or 0) + 1
            table.insert(entries, {
                index = idx,
                timeline = tl,
                name = name,
                uid = uid,
            })
            if uid then
                byUid[uid] = tl
            end
            if byName[name] == nil then
                byName[name] = tl
            else
                -- Ambiguous name: clear fallback so we rely on GetTimeline/UID.
                byName[name] = false
            end
        end
    end
    for k, v in pairs(byName) do
        if v == false then byName[k] = nil end
    end

    if #entries == 0 then
        print("Error: Could not resolve any timelines in the project.")
        return
    end

    local seenNameIdx = {}
    for _, entry in ipairs(entries) do
        if (nameCounts[entry.name] or 0) > 1 then
            seenNameIdx[entry.name] = (seenNameIdx[entry.name] or 0) + 1
            entry.label = string.format("%s (#%d)", entry.name, seenNameIdx[entry.name])
        else
            entry.label = entry.name
        end
    end
    table.sort(entries, function(a, b)
        if a.label:lower() == b.label:lower() then
            return a.index < b.index
        end
        return a.label:lower() < b.label:lower()
    end)

    local currentTl = project:GetCurrentTimeline()
    local currentUid = currentTl and safeGetUid(currentTl)
    local currentName = currentTl and currentTl:GetName()
    local defaultSourceIdx = 0
    for i, entry in ipairs(entries) do
        if currentUid and entry.uid and entry.uid == currentUid then
            defaultSourceIdx = i - 1
            break
        elseif not currentUid and currentName and entry.name == currentName then
            defaultSourceIdx = i - 1
            break
        end
    end

    local canBlanking = hasOutputBlankingAPI(currentTl or entries[1].timeline)
    local ui = fuObj.UIManager
    local disp = bmd.UIDispatcher(ui)
    local width, height = 520, 260

    local win = disp:AddWindow({
        ID = "MyWin",
        WindowTitle = "Copy Timeline Settings (v" .. SCRIPT_VERSION .. ")",
        Geometry = { 100, 100, width, height },
        Spacing = 10,
        ui:VGroup{
            ID = "root",
            ui:HGroup{
                ui:Label{ ID = "SourceAttributes", Text = "Copy Settings From:", Weight = 0.32 },
                ui:ComboBox{ ID = "SourceTimeline", Weight = 0.68 },
            },
            ui:HGroup{
                ui:Label{ ID = "TargetScopeLabel", Text = "Target Timelines:", Weight = 0.32 },
                ui:ComboBox{ ID = "TargetScope", Weight = 0.68 },
            },
            ui:CheckBox{
                ID = "IncludeSubfolders",
                Text = "Include subfolders when targeting Current Bin",
                Checked = false,
            },
            ui:CheckBox{
                ID = "IncludeBlanking",
                Text = "Include output blanking" .. (canBlanking and "" or " (requires Resolve 21+)"),
                Checked = canBlanking,
                Enabled = canBlanking,
            },
            ui:Label{ ID = "ScopeStatus", Text = "", WordWrap = true },
            ui:VGap(6),
            ui:HGroup{
                ID = "buttons",
                ui:Button{ ID = "cancelButton", Text = "Cancel" },
                ui:Button{ ID = "goButton", Text = "Copy Timeline Settings" },
            },
        },
    })

    local itm = win:GetItems()
    for _, entry in ipairs(entries) do
        itm.SourceTimeline:AddItem(entry.label)
    end
    itm.SourceTimeline.CurrentIndex = defaultSourceIdx

    itm.TargetScope:AddItem("Current bin")
    itm.TargetScope:AddItem("Selected timelines in Media Pool")
    itm.TargetScope.CurrentIndex = 0

    local function gatherTargets(scopeIdx, includeSub)
        local targets = {}
        local seen = {}
        local binNow = mediaPool:GetCurrentFolder() or selectedBin
        local binName = (binNow and binNow:GetName()) or "Root"
        if scopeIdx == 1 then
            collectSelectedTimelines(mediaPool, targets, seen, byUid, byName)
            return targets, string.format("Target: Selected in Media Pool (%d timeline(s) found)", #targets)
        else
            collectFolderTimelines(binNow, includeSub, targets, seen, byUid, byName)
            return targets, string.format("Target: Bin '%s' (%d timeline(s) found)", binName, #targets)
        end
    end

    local function updateScopeUI()
        local isBin = (itm.TargetScope.CurrentIndex == 0)
        itm.IncludeSubfolders.Enabled = isBin
        local _, statusText = gatherTargets(itm.TargetScope.CurrentIndex, itm.IncludeSubfolders.Checked)
        itm.ScopeStatus.Text = statusText
    end
    updateScopeUI()

    local runCode = false
    function win.On.TargetScope.CurrentIndexChanged(ev) updateScopeUI() end
    function win.On.IncludeSubfolders.Clicked(ev) updateScopeUI() end
    function win.On.MyWin.Close(ev) runCode = false; disp:ExitLoop() end
    function win.On.cancelButton.Clicked(ev) runCode = false; disp:ExitLoop() end
    function win.On.goButton.Clicked(ev) runCode = true; disp:ExitLoop() end

    win:Show()
    disp:RunLoop()
    win:Hide()

    if not runCode then
        print("Operation canceled by user.")
        return
    end

    local chosenIdx = (itm.SourceTimeline.CurrentIndex or 0) + 1
    local sourceEntry = entries[chosenIdx]
    if sourceEntry == nil or sourceEntry.timeline == nil then
        print("Could not resolve the selected source timeline.")
        return
    end

    local targets = gatherTargets(itm.TargetScope.CurrentIndex, itm.IncludeSubfolders.Checked)
    if #targets == 0 then
        print("No target timelines found in the chosen scope.")
        return
    end

    local updated = 0
    local skipped = 0
    local totalFailed = 0
    for _, target in ipairs(targets) do
        local isSame = false
        if sourceEntry.uid and target.uid then
            isSame = (sourceEntry.uid == target.uid)
        elseif target.timeline ~= nil then
            isSame = (target.name == sourceEntry.name and (nameCounts[sourceEntry.name] or 0) == 1)
        end
        if target.timeline == nil then
            print(string.format("Skipping '%s': could not resolve timeline object", target.name))
            skipped = skipped + 1
        elseif isSame then
            print(string.format("Skipping '%s': it is the source timeline", target.name))
            skipped = skipped + 1
        else
            print(string.format("\nCopying settings from '%s' --> '%s'", sourceEntry.label, target.name))
            local _, _, failed = copyAllSettings(sourceEntry.timeline, target.timeline,
                canBlanking and itm.IncludeBlanking.Checked == true)
            updated = updated + 1
            totalFailed = totalFailed + failed
        end
    end
    print(string.format("\nDone! Updated %d timeline(s), skipped %d, failed setting keys: %d.",
        updated, skipped, totalFailed))
end

main()
