--
-- Remove Audio - part of ResolveConformTools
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
    Script to remove all audio tracks from the active timeline in DaVinci Resolve.
    Requires DaVinci Resolve Studio.
    Version: 1.1
--]]

local function isTrackLocked(timeline, trackIndex)
    local locked = false
    pcall(function()
        locked = timeline:GetIsTrackLocked("audio", trackIndex) == true
    end)
    return locked
end

function main()
    -- Get resolve object
    local resolve = bmd.scriptapp("Resolve")
    if resolve == nil then
        print("Error: Unable to connect to DaVinci Resolve.")
        return
    end

    -- Get the project manager
    local projectManager = resolve:GetProjectManager()
    if projectManager == nil then
        print("Error: Unable to get Project Manager.")
        return
    end

    -- Get the current project
    local project = projectManager:GetCurrentProject()
    if project == nil then
        print("Error: No project is currently open.")
        return
    end

    -- Get the active timeline
    local timeline = project:GetCurrentTimeline()
    if timeline == nil then
        print("Error: No timeline is currently active.")
        return
    end

    local trackCount = timeline:GetTrackCount("audio") or 0
    print("Found " .. trackCount .. " audio track(s)")
    if trackCount == 0 then
        print("No audio tracks to clear.")
        return
    end

    local clipsDeleted = 0
    local tracksCleared = 0
    local tracksDeleted = 0
    local lockedTracks = {}
    local failedClips = {}
    local failedDeletes = {}

    local status, err = pcall(function()
        local lockedMap = {}
        -- Delete all clips from each unlocked track (non-ripple)
        for i = 1, trackCount do
            if isTrackLocked(timeline, i) then
                lockedMap[i] = true
                table.insert(lockedTracks, i)
                print("WARNING: Audio track " .. i .. " is locked; skipping.")
            else
                local items = timeline:GetItemListInTrack("audio", i)
                if items and #items > 0 then
                    print("Deleting " .. #items .. " item(s) from audio track " .. i)
                    local ok = timeline:DeleteClips(items, false)
                    if ok then
                        clipsDeleted = clipsDeleted + #items
                        tracksCleared = tracksCleared + 1
                    else
                        table.insert(failedClips, i)
                        print("WARNING: Failed to delete clips on audio track " .. i)
                    end
                else
                    tracksCleared = tracksCleared + 1
                end
            end
        end

        -- Delete all unlocked tracks except track 1
        for i = trackCount, 2, -1 do
            if lockedMap[i] then
                print("Skipping deletion of locked audio track " .. i)
            else
                local ok = timeline:DeleteTrack("audio", i)
                if ok then
                    tracksDeleted = tracksDeleted + 1
                    print("Deleted audio track " .. i)
                else
                    table.insert(failedDeletes, i)
                    print("WARNING: Failed to delete audio track " .. i)
                end
            end
        end
    end)

    if not status then
        print("Error: An unexpected error occurred: " .. tostring(err))
        return
    end

    print(string.format(
        "Summary: %d clip(s) deleted across %d track(s); %d extra track(s) deleted.",
        clipsDeleted, tracksCleared, tracksDeleted))
    if #lockedTracks > 0 then
        print("WARNING: Locked audio track(s) skipped: " .. table.concat(lockedTracks, ", "))
    end
    if #failedClips > 0 then
        print("WARNING: Failed to clear clips on audio track(s): " .. table.concat(failedClips, ", "))
    end
    if #failedDeletes > 0 then
        print("WARNING: Failed to delete audio track(s): " .. table.concat(failedDeletes, ", "))
    end
    if #lockedTracks == 0 and #failedClips == 0 and #failedDeletes == 0 then
        print("Successfully cleared all audio tracks.")
    end
end

-- Call the main function
main()