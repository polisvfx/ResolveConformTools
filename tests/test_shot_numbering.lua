--[[
Part C test: unified Shot Numbering.lua (v2.0) scope, target modes,
Media Pool duplication, Take Selector swap, and fallback semantics.

Loads the real script with Main() stripped and a stubbed environment, then calls
the real Main() with a stubbed ShowConfigDialog to drive each scenario. Stub
MediaPool, Folder, MediaPoolItem, and TimelineItem objects mirror Resolve 21.2
behavior (including in-bin deduplication, staging subfolder MoveClips,
DeleteFolders, and FinalizeTake resetting clip color/flags/name).

Run:  fuscript.exe -l lua test_shot_numbering.lua
--]]

-- Repo root is the parent of this tests/ directory, derived from this file's own
-- path so the suite works from any checkout. Pass a root as arg[1] to override.
local function repoRoot()
    if arg and arg[1] and arg[1] ~= "" then
        return (arg[1]:gsub("[/\\]$", "")) .. "/"
    end
    local src = debug.getinfo(1, "S").source:gsub("^@", "")
    local dir = src:match("^(.*)[/\\][^/\\]+$")
    if not dir or dir == "" then dir = "." end
    local parent = dir:match("^(.*)[/\\]tests$")
    if parent and parent ~= "" then return parent .. "/" end
    if dir == "tests" then return "./" end
    return dir .. "/"
end

local SCRIPT = repoRoot() .. "Shot Numbering.lua"

local failures = 0
local function check(label, got, want)
    if got == want then
        print(string.format("  [ok  ] %s", label))
    else
        failures = failures + 1
        print(string.format("  [FAIL] %s", label))
        print(string.format("           got  %s", tostring(got)))
        print(string.format("           want %s", tostring(want)))
    end
end

-- ---------------------------------------------------------------------------
-- Stubs
-- ---------------------------------------------------------------------------

local uidCounter = 0
local function nextUid()
    uidCounter = uidCounter + 1
    return "uid-" .. tostring(uidCounter)
end

local function cloneTable(t)
    if type(t) ~= "table" then return {} end
    local out = {}
    for k, v in pairs(t) do out[k] = v end
    return out
end

local NewFolder
local NewMediaPoolItem
local NewMediaPool

NewMediaPoolItem = function(name, opts)
    opts = opts or {}
    local self = {
        _name = name,
        _meta = cloneTable(opts.meta),
        _thirdMeta = cloneTable(opts.thirdMeta),
        _props = cloneTable(opts.props),
        _uid = opts.uid or nextUid(),
        _color = opts.color or "",
        _flags = cloneTable(opts.flags),
        _proxy = opts.proxy or "",
        _audioMap = opts.audioMap or "",
        _parentFolder = opts.parentFolder,
        _timeline = opts.timeline,
        setCalls = {},
        setNameCalls = {},
        setPropCalls = {},
        getProp0ArgCalls = 0,
        setMetaDictCalls = 0,
    }
    if self._props["File Path"] == nil and opts.filePath ~= false then
        self._props["File Path"] = opts.filePath or ("C:\\media\\" .. tostring(name))
    end
    if self._props["File Name"] == nil and opts.fileName ~= false then
        self._props["File Name"] = opts.fileName or tostring(name)
    end
    if self._props["Type"] == nil then
        self._props["Type"] = opts.clipType or "Video"
    end
    if self._proxy ~= "" and self._props["Proxy Media Path"] == nil then
        self._props["Proxy Media Path"] = self._proxy
    end

    function self:GetName() return self._name end
    function self:SetName(n)
        self._name = n
        table.insert(self.setNameCalls, n)
        return true
    end
    function self:GetUniqueId() return self._uid end
    function self:GetParentFolder() return self._parentFolder end
    function self:GetTimeline() return self._timeline end
    function self:GetMetadata(k)
        if k == nil then return cloneTable(self._meta) end
        return self._meta[k]
    end
    function self:SetMetadata(k, v)
        if type(k) == "table" then
            self.setMetaDictCalls = self.setMetaDictCalls + 1
            for mk, mv in pairs(k) do
                self._meta[mk] = mv
                table.insert(self.setCalls, mv)
            end
            return true
        end
        self._meta[k] = v
        table.insert(self.setCalls, v)
        return true
    end
    function self:GetThirdPartyMetadata(k)
        if k == nil then return cloneTable(self._thirdMeta) end
        return self._thirdMeta[k]
    end
    function self:SetThirdPartyMetadata(k, v)
        if type(k) == "table" then
            for mk, mv in pairs(k) do self._thirdMeta[mk] = mv end
            return true
        end
        self._thirdMeta[k] = v
        return true
    end
    function self:GetClipProperty(k)
        if k == nil then
            self.getProp0ArgCalls = self.getProp0ArgCalls + 1
            return cloneTable(self._props)
        end
        return self._props[k]
    end
    function self:SetClipProperty(k, v)
        self._props[k] = v
        table.insert(self.setPropCalls, { k = k, v = v })
        return true
    end
    function self:GetClipColor() return self._color end
    function self:SetClipColor(c) self._color = c; return true end
    function self:GetFlagList() return cloneTable(self._flags) end
    function self:AddFlag(f)
        for _, existing in ipairs(self._flags) do
            if existing == f then return true end
        end
        table.insert(self._flags, f)
        return true
    end
    function self:LinkProxyMedia(p)
        self._proxy = p
        self._props["Proxy Media Path"] = p
        return true
    end
    function self:GetAudioMapping() return self._audioMap end
    function self:SetAudioMapping(m) self._audioMap = m; return true end
    return self
end

NewFolder = function(name)
    local self = {
        _name = name,
        _uid = nextUid(),
        _clips = {},
        _subfolders = {},
    }
    function self:GetName() return self._name end
    function self:GetUniqueId() return self._uid end
    function self:GetClipList()
        local out = {}
        for _, c in ipairs(self._clips) do table.insert(out, c) end
        return out
    end
    function self:GetSubFolderList()
        local out = {}
        for _, s in ipairs(self._subfolders) do table.insert(out, s) end
        return out
    end
    function self:_addClip(c)
        c._parentFolder = self
        table.insert(self._clips, c)
    end
    function self:_removeClip(c)
        for i, item in ipairs(self._clips) do
            if item == c then
                table.remove(self._clips, i)
                return true
            end
        end
        return false
    end
    return self
end

NewMediaPool = function(opts)
    opts = opts or {}
    local root = opts.root or NewFolder("Master")
    local self = {
        _root = root,
        _current = opts.currentFolder or root,
        _dedupInBin = (opts.dedupInBin == true),
        _allowMoveClips = (opts.allowMoveClips ~= false),
        _importShouldFail = (opts.importShouldFail == true),
        _defaultImportProps = opts.defaultImportProps,
        importCalls = {},
        deletedClips = {},
        deletedFolders = {},
        moveCalls = {},
        setCurrentFolderCalls = {},
    }

    local function findParentRecursive(folder, target)
        for _, sub in ipairs(folder._subfolders) do
            if sub == target then return folder end
            local deeper = findParentRecursive(sub, target)
            if deeper then return deeper end
        end
        return nil
    end

    local function removeClipAnywhere(folder, target)
        if folder:_removeClip(target) then return true end
        for _, sub in ipairs(folder._subfolders) do
            if removeClipAnywhere(sub, target) then return true end
        end
        return false
    end

    local function baseNameFromPath(fp)
        local clean = fp:gsub("%%0%d+d", "[1001-1100]")
        return clean:match("([^/\\]+)$") or clean
    end

    local function normalizeImportSpec(argItem)
        if type(argItem) == "string" then
            return argItem, false
        elseif type(argItem) == "table" and type(argItem.FilePath) == "string" then
            if argItem.StartIndex and argItem.EndIndex then
                local pat = argItem.FilePath:gsub("%%0%d+d",
                    string.format("[%d-%d]", argItem.StartIndex, argItem.EndIndex))
                return pat, true
            end
            return argItem.FilePath, false
        end
        return nil, false
    end

    function self:GetRootFolder() return self._root end
    function self:GetCurrentFolder() return self._current end
    function self:SetCurrentFolder(f)
        if f == nil then return false end
        self._current = f
        table.insert(self.setCurrentFolderCalls, f)
        return true
    end
    function self:AddSubFolder(parent, name)
        local sub = NewFolder(name)
        table.insert(parent._subfolders, sub)
        return sub
    end
    function self:ImportMedia(clipInfos)
        table.insert(self.importCalls, clipInfos)
        if self._importShouldFail then return {} end
        local created = {}
        for _, info in ipairs(clipInfos or {}) do
            local fp, isSeq = normalizeImportSpec(info)
            if fp then
                -- Mirror Resolve 21.2: dict {FilePath=...} without StartIndex/EndIndex fails if non-seq
                if type(info) == "table" and not isSeq then
                    -- Simulate Resolve 21.2 rejecting single-file dict ImportMedia
                else
                    if self._dedupInBin then
                        local existing = nil
                        for _, c in ipairs(self._current._clips) do
                            if c:GetClipProperty("File Path") == fp then
                                existing = c
                                break
                            end
                        end
                        if existing then
                            table.insert(created, existing)
                        else
                            local nm = baseNameFromPath(fp)
                            local item = NewMediaPoolItem(nm, {
                                filePath = fp,
                                fileName = nm,
                                parentFolder = self._current,
                                props = self._defaultImportProps and cloneTable(self._defaultImportProps) or nil,
                            })
                            self._current:_addClip(item)
                            table.insert(created, item)
                        end
                    else
                        local nm = baseNameFromPath(fp)
                        local item = NewMediaPoolItem(nm, {
                            filePath = fp,
                            fileName = nm,
                            parentFolder = self._current,
                            props = self._defaultImportProps and cloneTable(self._defaultImportProps) or nil,
                        })
                        self._current:_addClip(item)
                        table.insert(created, item)
                    end
                end
            end
        end
        return created
    end
    function self:MoveClips(clips, targetFolder)
        table.insert(self.moveCalls, { clips = clips, target = targetFolder })
        if not self._allowMoveClips or not targetFolder then return false end
        for _, c in ipairs(clips or {}) do
            removeClipAnywhere(self._root, c)
            targetFolder:_addClip(c)
        end
        return true
    end
    function self:DeleteClips(clips)
        for _, c in ipairs(clips or {}) do
            removeClipAnywhere(self._root, c)
            table.insert(self.deletedClips, c)
        end
        return true
    end
    function self:DeleteFolders(folders)
        for _, f in ipairs(folders or {}) do
            local p = findParentRecursive(self._root, f)
            if p then
                for i, sub in ipairs(p._subfolders) do
                    if sub == f then
                        table.remove(p._subfolders, i)
                        table.insert(self.deletedFolders, f)
                        break
                    end
                end
            end
        end
        return true
    end
    return self
end

-- track/start/mpi -> a stub TimelineItem
local function NewTimelineItem(mpi, trackIndex, startFrame, dur, trackType, opts)
    opts = opts or {}
    local itemDur = dur or 10
    local leftOff = opts.leftOffset or 0
    local self = {
        _mpi = mpi,
        _track = trackIndex,
        _start = startFrame,
        _dur = itemDur,
        _leftOff = leftOff,
        _uid = nextUid(),
        _trackType = trackType or "video",
        _itemType = opts.itemType or (trackType or "video"),
        _enabled = (opts.enabled == nil) and true or opts.enabled,
        _name = opts.name or (mpi and mpi:GetName()) or "generator",
        _customName = (opts.name ~= nil),
        _color = opts.color or "",
        _flags = cloneTable(opts.flags),
        _speed = opts.speed or 100.0,
        _takes = cloneTable(opts.takes),
        _selectedTake = (opts.takes and #opts.takes > 0) and 1 or 0,
        _failAddTake = (opts.failAddTake == true),
        _fail3ArgAddTake = (opts.fail3ArgAddTake == true),
        _failSelectTake = (opts.failSelectTake == true),
        _failFinalizeTake = (opts.failFinalizeTake == true),
        markers = {},
        _markersByFrame = {},
        setNames = {},
    }
    function self:GetMediaPoolItem() return self._mpi end
    function self:GetUniqueId() return self._uid end
    function self:GetType() return self._itemType end
    function self:GetStart() return self._start end
    function self:GetEnd() return self._start + self._dur end
    function self:GetDuration() return self._dur end
    function self:GetLeftOffset() return self._leftOff end
    function self:GetClipEnabled() return self._enabled end
    function self:GetClipColor() return self._color end
    function self:SetClipColor(c) self._color = c; return true end
    function self:GetFlagList() return cloneTable(self._flags) end
    function self:AddFlag(f) table.insert(self._flags, f); return true end
    function self:GetSpeed() return { Percentage = self._speed } end
    function self:GetName()
        if not self._customName and self._mpi then
            return self._mpi:GetName()
        end
        return self._name
    end
    function self:SetName(n)
        self._name = n
        self._customName = true
        table.insert(self.setNames, n)
        return true
    end
    function self:AddMarker(frame, color, name, note, duration)
        if self._markersByFrame[frame] ~= nil then return false end
        local info = { color = color, name = name, note = note, duration = duration }
        self._markersByFrame[frame] = info
        table.insert(self.markers, info)
        return true
    end
    function self:GetMarkers() return self._markersByFrame end
    function self:DeleteMarkerAtFrame(f)
        if self._markersByFrame[f] ~= nil then
            self._markersByFrame[f] = nil
            return true
        end
        return false
    end

    -- Take Selector API stubs (matching Resolve 21.2.0.6 probe behavior)
    function self:GetTakesCount() return #self._takes end
    function self:GetSelectedTakeIndex() return self._selectedTake end
    function self:GetTakeByIndex(idx) return self._takes[idx] end
    function self:AddTake(takeMpi, startF, endF)
        if self._failAddTake or math.abs(self._speed - 100.0) > 0.01 then
            return false
        end
        if self._fail3ArgAddTake and startF ~= nil then
            return false
        end
        if #self._takes == 0 then
            table.insert(self._takes, {
                mediaPoolItem = self._mpi,
                startFrame = self._leftOff,
                endFrame = self._leftOff + self._dur - 1,
            })
            self._selectedTake = 1
        end
        table.insert(self._takes, {
            mediaPoolItem = takeMpi,
            startFrame = startF or 0,
            endFrame = endF or 149,
        })
        return true
    end
    function self:DeleteTakeByIndex(idx)
        if idx >= 1 and idx <= #self._takes then
            table.remove(self._takes, idx)
            return true
        end
        return false
    end
    function self:SelectTakeByIndex(idx)
        if self._failSelectTake then return false end
        if idx >= 1 and idx <= #self._takes then
            self._selectedTake = idx
            return true
        end
        return false
    end
    function self:FinalizeTake()
        if self._failFinalizeTake then return false end
        local active = self._takes[self._selectedTake]
        if active and active.mediaPoolItem then
            self._mpi = active.mediaPoolItem
            if active.startFrame ~= nil then
                self._leftOff = active.startFrame
            end
            -- Resolve 21.2 clears clip color, flags, and custom clip name on FinalizeTake
            self._color = ""
            self._flags = {}
            self._name = self._mpi:GetName()
            self._customName = false
        end
        self._takes = {}
        self._selectedTake = 0
        return true
    end
    return self
end

-- Builds a stub Timeline out of a list of TimelineItems.
local function NewTimeline(name, items, opts)
    opts = opts or {}
    local self = {
        _name = name, _items = items, _sel = opts.selection,
        _disabledTracks = opts.disabledTracks or {},
    }
    function self:GetName() return self._name end
    function self:GetIsTrackEnabled(tt, idx)
        if tt ~= "video" then return true end
        return not self._disabledTracks[idx]
    end
    function self:GetTrackCount(tt)
        if tt ~= "video" then return 0 end
        local maxTrack = 0
        for _, it in ipairs(self._items) do
            if it._trackType == "video" and it._track > maxTrack then
                maxTrack = it._track
            end
        end
        return maxTrack
    end
    function self:GetItemListInTrack(tt, idx)
        local out = {}
        for _, it in ipairs(self._items) do
            if it._trackType == tt and it._track == idx then
                table.insert(out, it)
            end
        end
        return out
    end
    if not opts.noSelectionAPI then
        function self:GetSelectedClips() return self._sel or {} end
    end
    if opts.enableDuplicateTimeline then
        function self:DuplicateTimeline(newName)
            if opts.failDuplicateTimeline then return nil end
            local clonedItems = {}
            for _, it in ipairs(self._items) do
                local cl = NewTimelineItem(it._mpi, it._track, it._start, it._dur, it._trackType, {
                    leftOffset = it._leftOff,
                    itemType = it._itemType,
                    enabled = it._enabled,
                    name = it._customName and it._name or nil,
                    color = it._color,
                    flags = cloneTable(it._flags),
                    speed = it._speed,
                    takes = (#it._takes > 0) and cloneTable(it._takes) or nil,
                    failAddTake = it._failAddTake,
                    fail3ArgAddTake = it._fail3ArgAddTake,
                    failSelectTake = it._failSelectTake,
                    failFinalizeTake = it._failFinalizeTake,
                })
                for frame, mk in pairs(it._markersByFrame or {}) do
                    cl:AddMarker(frame, mk.color, mk.name, mk.note, mk.duration)
                end
                table.insert(clonedItems, cl)
            end
            local dupName = newName or (self._name .. " copy")
            local dupTl = NewTimeline(dupName, clonedItems, {
                disabledTracks = cloneTable(self._disabledTracks),
                noSelectionAPI = opts.noSelectionAPI,
                enableDuplicateTimeline = true,
            })
            if self._project and self._project._registerTimeline then
                self._project:_registerTimeline(dupTl)
            end
            return dupTl
        end
    end
    return self
end

-- ---------------------------------------------------------------------------
-- Load the real script with Main() stripped, into a stub environment
-- ---------------------------------------------------------------------------

local fh = io.open(SCRIPT, "r")
if not fh then
    print("FATAL: cannot open " .. SCRIPT)
    os.exit(1)
end
local src = fh:read("*a")
fh:close()

local stripped, n = src:gsub("\nMain%(%)\n", "\n-- Main() call stripped for test\n")
if n ~= 1 then
    print(string.format("FATAL: expected exactly 1 Main() call, found %d", n))
    os.exit(1)
end

local function loadWith(timelineObj, mediaPoolObj)
    local env = {}
    env.print = print; env.string = string; env.table = table; env.math = math
    env.ipairs = ipairs; env.pairs = pairs; env.next = next; env.type = type; env.pcall = pcall
    env.tostring = tostring; env.tonumber = tonumber; env.os = os; env.io = io
    env.setmetatable = setmetatable; env.rawget = rawget; env.select = select
    env.error = error; env.unpack = unpack

    local mp = mediaPoolObj or NewMediaPool()
    local activeTl = timelineObj
    local timelines = {}
    local project = {}
    if timelineObj then
        timelineObj._project = project
        table.insert(timelines, timelineObj)
    end
    function project:_registerTimeline(tlObj)
        tlObj._project = project
        table.insert(timelines, tlObj)
    end
    function project:GetCurrentTimeline() return activeTl end
    function project:SetCurrentTimeline(tlObj)
        if tlObj == nil then return false end
        activeTl = tlObj
        return true
    end
    function project:GetTimelineCount() return #timelines end
    function project:GetTimelineByIndex(idx) return timelines[idx] end
    function project:GetMediaPool() return mp end

    local pm = {}
    function pm:GetCurrentProject() return project end

    local resolve = {}
    function resolve:GetProjectManager() return pm end
    function resolve:Fusion() return { UIManager = {} } end

    env.bmd = {
        scriptapp = function() return resolve end,
        UIDispatcher = function() return {} end,
    }

    local chunk = assert(loadstring(stripped, "ShotNumbering"))
    setfenv(chunk, env)
    chunk()
    return env, mp
end

local function run(label, timelineObj, config, mediaPoolObj)
    print("\n" .. string.rep("-", 66))
    print("SCENARIO: " .. label)
    print(string.rep("-", 66))
    local env, mp = loadWith(timelineObj, mediaPoolObj)
    env.ShowConfigDialog = function() return config end
    local ret = env.Main()
    return env, mp, ret
end

local function metaOf(mpi) return mpi._meta["Shot"] end
local function markerNames(item)
    local out = {}
    for _, m in ipairs(item.markers) do table.insert(out, m.color .. ":" .. m.name) end
    return table.concat(out, ",")
end
local function lastName(item)
    if #item.setNames == 0 then return nil end
    return item.setNames[#item.setNames]
end

local baseShotCfg = {
    targetMode = "mediapool_shot", padding = 4, increment = 10, clearExisting = false,
    selectedOnly = false, numbering = "keep",
}
local function cfgShot(over)
    local c = {}
    for k, v in pairs(baseShotCfg) do c[k] = v end
    for k, v in pairs(over or {}) do c[k] = v end
    return c
end

local baseClipCfg = {
    targetMode = "timeline_name", prefix = "SH_", padding = 4, increment = 10,
    includeOriginalName = false, separator = "_",
    selectedOnly = false, numbering = "keep",
}
local function cfgClip(over)
    local c = {}
    for k, v in pairs(baseClipCfg) do c[k] = v end
    for k, v in pairs(over or {}) do c[k] = v end
    return c
end

local baseMpNameCfg = {
    targetMode = "mediapool_name", prefix = "SH_", padding = 4, increment = 10,
    includeOriginalName = false, separator = "_", duplicateMediaPool = false,
    selectedOnly = false, numbering = "keep",
}
local function cfgMpName(over)
    local c = {}
    for k, v in pairs(baseMpNameCfg) do c[k] = v end
    for k, v in pairs(over or {}) do c[k] = v end
    return c
end

-- ===========================================================================
-- SECTION A: Media Pool 'Shot' Metadata Mode (legacy parity)
-- ===========================================================================

local function buildShotLayout(opts)
    local mp = NewMediaPool(opts and opts.mpOpts)
    local bin = opts and opts.bin or mp:GetRootFolder()
    local A = NewMediaPoolItem("clipA", opts and opts.aOpts)
    local B = NewMediaPoolItem("clipB", opts and opts.bOpts)
    bin:_addClip(A)
    bin:_addClip(B)
    local a1 = NewTimelineItem(A, 1, 0, nil, "video", opts and opts.a1Opts)
    local b1 = NewTimelineItem(B, 1, 10)
    local a2 = NewTimelineItem(A, 1, 20, nil, "video", opts and opts.a2Opts)
    local items = { a1, b1, a2 }
    local sel = nil
    if opts and opts.select then
        sel = {}
        local map = { a1 = a1, b1 = b1, a2 = a2 }
        for _, which in ipairs(opts.select) do
            table.insert(sel, map[which])
        end
        if opts.extraAudio then
            local C = NewMediaPoolItem("audioC")
            table.insert(sel, NewTimelineItem(C, 1, 5, 10, "audio"))
        end
    end
    local tl = NewTimeline("TL", items,
        { selection = sel, noSelectionAPI = opts and opts.noAPI })
    return { mp = mp, bin = bin, A = A, B = B, a1 = a1, b1 = b1, a2 = a2, tl = tl }
end

print("\n=== 1. mediapool_shot whole timeline (legacy parity) ===")
local s = buildShotLayout()
run("whole timeline", s.tl, cfgShot())
check("A gets 0010 (first instance)", metaOf(s.A), "0010")
check("B gets 0020", metaOf(s.B), "0020")
check("A@20 duplicate gets Cyan marker for 0030", markerNames(s.a2), "Cyan:0030")
check("A@20 wrote no metadata", #s.A.setCalls, 1)

print("\n=== 2. mediapool_shot scoped to B, keep full-timeline numbers ===")
s = buildShotLayout{ select = { "b1" } }
run("selected={B}, keep", s.tl, cfgShot{ selectedOnly = true })
check("B still gets 0020", metaOf(s.B), "0020")
check("A untouched", metaOf(s.A), nil)
check("A@0 got no marker", markerNames(s.a1), "")
check("A@20 got no marker", markerNames(s.a2), "")

print("\n=== 3. mediapool_shot scoped to duplicate A@20, keep ===")
s = buildShotLayout{ select = { "a2" } }
run("selected={A@20}, keep", s.tl, cfgShot{ selectedOnly = true })
check("A metadata untouched", metaOf(s.A), nil)
check("A@20 gets Cyan duplicate marker 0030", markerNames(s.a2), "Cyan:0030")

print("\n=== 4. mediapool_shot scoped to duplicate A@20, renumber ===")
s = buildShotLayout{ select = { "a2" } }
run("selected={A@20}, renumber", s.tl, cfgShot{ selectedOnly = true, numbering = "renumber" })
check("A@20 is now first instance -> 0010", metaOf(s.A), "0010")
check("A@20 got no duplicate marker", markerNames(s.a2), "")

print("\n=== 5. mediapool_shot scoped to {B, A@20}, renumber ===")
s = buildShotLayout{ select = { "b1", "a2" } }
run("selected={B,A@20}, renumber", s.tl, cfgShot{ selectedOnly = true, numbering = "renumber" })
check("B gets 0010", metaOf(s.B), "0010")
check("A gets 0020", metaOf(s.A), "0020")

print("\n=== 6. mediapool_shot selection API absent (pre-21.0.4) ===")
s = buildShotLayout{ noAPI = true }
run("no API, selectedOnly requested", s.tl, cfgShot{ selectedOnly = true })
check("falls back to whole timeline: A=0010", metaOf(s.A), "0010")
check("falls back to whole timeline: B=0020", metaOf(s.B), "0020")

print("\n=== 7. mediapool_shot scope requested but nothing selected -> safe no-op ===")
s = buildShotLayout{ select = {} }
run("empty selection", s.tl, cfgShot{ selectedOnly = true })
check("no-op: A untouched", metaOf(s.A), nil)
check("no-op: B untouched", metaOf(s.B), nil)
check("no-op: no marker on A@20", markerNames(s.a2), "")

print("\n=== 8. mediapool_shot selection includes audio item ===")
s = buildShotLayout{ select = { "b1" }, extraAudio = true }
run("selected={B,audio}, keep", s.tl, cfgShot{ selectedOnly = true })
check("audio ignored, B still 0020", metaOf(s.B), "0020")
check("A untouched", metaOf(s.A), nil)

print("\n=== 9. mediapool_shot overwrite sweep stays inside selection ===")
s = buildShotLayout{ select = { "b1" } }
s.A._meta["Shot"] = "PRESET_A"
s.B._meta["Shot"] = "PRESET_B"
run("selected={B}, clearExisting", s.tl, cfgShot{ selectedOnly = true, clearExisting = true })
check("B overwritten with 0020", metaOf(s.B), "0020")
check("A preexisting value survives", metaOf(s.A), "PRESET_A")

print("\n=== 10. fresh MediaPoolItem wrapper proxies sharing GetUniqueId() ===")
local sharedMeta = {}
local function NewProxyMPI(name, uid)
    local p = { _name = name, _uid = uid }
    function p:GetName() return self._name end
    function p:GetUniqueId() return self._uid end
    function p:GetMetadata(k)
        if k == nil then return cloneTable(sharedMeta) end
        return sharedMeta[k]
    end
    function p:SetMetadata(k, v)
        if type(k) == "table" then
            for mk, mv in pairs(k) do sharedMeta[mk] = mv end
        else
            sharedMeta[k] = v
        end
        return true
    end
    return p
end
local p1 = NewProxyMPI("clipProxy", "shared-uid-999")
local p2 = NewProxyMPI("clipProxy", "shared-uid-999")
local px1 = NewTimelineItem(p1, 1, 0)
local px2 = NewTimelineItem(p2, 1, 10)
local ptl = NewTimeline("ProxyTL", { px1, px2 })
run("distinct wrapper tables with same UID", ptl, cfgShot())
check("shared source keeps first-instance 0010", sharedMeta["Shot"], "0010")
check("second wrapper recognized as duplicate -> Cyan:0020", markerNames(px2), "Cyan:0020")

print("\n=== 11. ClearMarkersByNote clears preserved & duplicate markers ===")
s = buildShotLayout()
s.A._meta["Shot"] = "0010"
local env = run("mark preserved and duplicate", s.tl, cfgShot())
local cnt = 0
for _ in pairs(s.a1:GetMarkers()) do cnt = cnt + 1 end
for _ in pairs(s.a2:GetMarkers()) do cnt = cnt + 1 end
check("both clips got markers before clear", cnt, 2)
local cleared = env.ClearMarkersByNote("Shotnumber Status", env.GetOrderedTimelineItems(s.tl))
check("cleared both clips", cleared, 2)
local rem = 0
for _ in pairs(s.a1:GetMarkers()) do rem = rem + 1 end
for _ in pairs(s.a2:GetMarkers()) do rem = rem + 1 end
check("0 Shotnumber markers remain", rem, 0)

print("\n=== 12. overwrite on selected duplicate does NOT wipe source Shot ===")
s = buildShotLayout{ select = { "a2" } }
s.A._meta["Shot"] = "KEEP_ME"
run("selected={a2}, clearExisting=true, keep", s.tl, cfgShot{ selectedOnly = true, clearExisting = true })
check("A Shot metadata survives", metaOf(s.A), "KEEP_ME")
check("a2 still marked as duplicate 0030", markerNames(s.a2), "Cyan:0030")

print("\n=== 13. mediapool_shot skipDisabled skips disabled tracks and clips ===")
local A3 = NewMediaPoolItem("A")
local B3 = NewMediaPoolItem("B")
local C3 = NewMediaPoolItem("C")
local d1 = NewTimelineItem(A3, 1, 0)
local d2 = NewTimelineItem(B3, 1, 10, 10, "video", { enabled = false })
local d3 = NewTimelineItem(C3, 2, 20)
local d4 = NewTimelineItem(NewMediaPoolItem("D"), 1, 30)
local dtl = NewTimeline("DisabledTL", { d1, d2, d3, d4 }, { disabledTracks = { [2] = true } })
run("skipDisabled=true", dtl, cfgShot{ skipDisabled = true })
check("A3 gets 0010", metaOf(A3), "0010")
check("disabled clip B3 untouched", metaOf(B3), nil)
check("clip on disabled track V2 untouched", metaOf(C3), nil)
check("D gets 0020", metaOf(d4:GetMediaPoolItem()), "0020")

print("\n=== 14. mediapool_shot prefix + custom start + NextShotNumber ===")
s = buildShotLayout()
s.A._meta["Shot"] = "VFX_0120"
env = loadWith(s.tl)
local ord = env.GetOrderedTimelineItems(s.tl)
check("NextShotNumber 3-arg reads Shot metadata", env.NextShotNumber(ord, "VFX_", 10), 130)
check("NextShotNumber 4-arg mediapool_shot", env.NextShotNumber(ord, "VFX_", 10, "mediapool_shot"), 130)
run("prefix + custom start", s.tl, cfgShot{ prefix = "VFX_", numbering = "custom", startNumber = 200, clearExisting = true })
check("A gets VFX_0200", metaOf(s.A), "VFX_0200")
check("B gets VFX_0210", metaOf(s.B), "VFX_0210")

-- ===========================================================================
-- SECTION B: Timeline Clip Name Mode (ported from Clip Name test suite)
-- ===========================================================================

local function buildClipNameLayout(opts)
    opts = opts or {}
    local A = NewMediaPoolItem("clipA.mov")
    local B = NewMediaPoolItem("clipB.mov")
    local C = NewMediaPoolItem("clipC.mov")
    local a = NewTimelineItem(A, 1, 0)
    local b = NewTimelineItem(B, 1, 10)
    local c = NewTimelineItem(C, 1, 20)
    local items = { a, b, c }
    local sel = nil
    if opts.select then
        sel = {}
        local map = { a = a, b = b, c = c }
        for _, w in ipairs(opts.select) do table.insert(sel, map[w]) end
    end
    local tl = NewTimeline("TL", items,
        { selection = sel, noSelectionAPI = opts.noAPI })
    return { A = A, B = B, C = C, a = a, b = b, c = c, tl = tl }
end

print("\n=== 15. timeline_name whole timeline ===")
local cs = buildClipNameLayout()
run("timeline_name whole timeline", cs.tl, cfgClip())
check("a -> SH_0010", lastName(cs.a), "SH_0010")
check("b -> SH_0020", lastName(cs.b), "SH_0020")
check("c -> SH_0030", lastName(cs.c), "SH_0030")
check("Media Pool item A untouched", cs.A:GetName(), "clipA.mov")

print("\n=== 16. timeline_name scoped to b, keep ===")
cs = buildClipNameLayout{ select = { "b" } }
run("timeline_name selected={b}, keep", cs.tl, cfgClip{ selectedOnly = true })
check("b -> SH_0020", lastName(cs.b), "SH_0020")
check("a untouched", lastName(cs.a), nil)
check("c untouched", lastName(cs.c), nil)

print("\n=== 17. timeline_name scoped to c, renumber ===")
cs = buildClipNameLayout{ select = { "c" } }
run("timeline_name selected={c}, renumber", cs.tl, cfgClip{ selectedOnly = true, numbering = "renumber" })
check("c -> SH_0010", lastName(cs.c), "SH_0010")
check("a untouched", lastName(cs.a), nil)
check("b untouched", lastName(cs.b), nil)

print("\n=== 18. timeline_name scoped to {a,c}, keep vs renumber ===")
cs = buildClipNameLayout{ select = { "a", "c" } }
run("timeline_name selected={a,c}, keep", cs.tl, cfgClip{ selectedOnly = true })
check("a -> SH_0010", lastName(cs.a), "SH_0010")
check("c -> SH_0030", lastName(cs.c), "SH_0030")
check("b untouched", lastName(cs.b), nil)

cs = buildClipNameLayout{ select = { "a", "c" } }
run("timeline_name selected={a,c}, renumber", cs.tl, cfgClip{ selectedOnly = true, numbering = "renumber" })
check("a -> SH_0010", lastName(cs.a), "SH_0010")
check("c -> SH_0020", lastName(cs.c), "SH_0020")
check("b untouched", lastName(cs.b), nil)

print("\n=== 19. timeline_name API absent / empty selection ===")
cs = buildClipNameLayout{ noAPI = true }
run("timeline_name no API", cs.tl, cfgClip{ selectedOnly = true })
check("no API: a -> SH_0010", lastName(cs.a), "SH_0010")
check("no API: c -> SH_0030", lastName(cs.c), "SH_0030")

cs = buildClipNameLayout{ select = {} }
run("timeline_name empty selection", cs.tl, cfgClip{ selectedOnly = true })
check("empty selection no-op: a untouched", lastName(cs.a), nil)
check("empty selection no-op: c untouched", lastName(cs.c), nil)

print("\n=== 20. timeline_name suffix mode strips extension ===")
cs = buildClipNameLayout{ select = { "b" } }
run("timeline_name suffix", cs.tl, cfgClip{ selectedOnly = true, includeOriginalName = true })
check("b -> SH_0020_clipB", lastName(cs.b), "SH_0020_clipB")

print("\n=== 21. timeline_name scoped restore ===")
cs = buildClipNameLayout{ select = { "b" } }
env = loadWith(cs.tl)
env.ShowConfigDialog = function() return cfgClip() end
env.Main()
check("pre-restore: a renamed", lastName(cs.a), "SH_0010")
local ordC = env.GetOrderedTimelineItems(cs.tl)
local _, selOnlyC = env.ApplySelectionScope(ordC, true, cs.tl)
env.RestoreOriginalClipNames(selOnlyC)
check("b restored to clipB.mov", cs.b:GetName(), "clipB.mov")
check("a still renamed", cs.a:GetName(), "SH_0010")
check("c still renamed", cs.c:GetName(), "SH_0030")

print("\n=== 22. timeline_name next-number reads existing clip names ===")
cs = buildClipNameLayout()
cs.a:SetName("SH_0010")
cs.b:SetName("SH_0120_clipB")
cs.c:SetName("XX_0500")
env = loadWith(cs.tl)
ordC = env.GetOrderedTimelineItems(cs.tl)
check("highest SH_ number is 120", env.FindHighestShotNumber(ordC, "SH_"), 120)
check("next SH_ number is 130", env.NextShotNumber(ordC, "SH_", 10, "timeline_name"), 130)
check("next XX_ number is 505", env.NextShotNumber(ordC, "XX_", 5, "timeline_name"), 505)
check("no match -> increment", env.NextShotNumber(ordC, "VFX_", 10, "timeline_name"), 10)

print("\n=== 23. timeline_name custom start, whole timeline ===")
cs = buildClipNameLayout()
run("timeline_name custom start 200", cs.tl, cfgClip{ numbering = "custom", startNumber = 200 })
check("a -> SH_0200", lastName(cs.a), "SH_0200")
check("b -> SH_0210", lastName(cs.b), "SH_0210")
check("c -> SH_0220", lastName(cs.c), "SH_0220")

print("\n=== 24. timeline_name custom start, scoped to {b,c} ===")
cs = buildClipNameLayout{ select = { "b", "c" } }
cs.a:SetName("SH_0120")
run("timeline_name custom 130 scoped", cs.tl, cfgClip{ selectedOnly = true, numbering = "custom", startNumber = 130 })
check("b -> SH_0130", lastName(cs.b), "SH_0130")
check("c -> SH_0140", lastName(cs.c), "SH_0140")
check("a kept SH_0120", cs.a:GetName(), "SH_0120")

print("\n=== 25. timeline_name custom start nil -> next free ===")
cs = buildClipNameLayout{ select = { "c" } }
cs.a:SetName("SH_0050")
run("timeline_name custom nil", cs.tl, cfgClip{ selectedOnly = true, numbering = "custom" })
check("c -> SH_0060", lastName(cs.c), "SH_0060")

print("\n=== 26. timeline_name suffix preserves .v002 & strips media ext ===")
local mv = NewMediaPoolItem("clipB.v002.mov")
local nv = NewMediaPoolItem("clipC.v002")
local iv1 = NewTimelineItem(mv, 1, 0)
local iv2 = NewTimelineItem(nv, 1, 10)
local vtl = NewTimeline("VerTL", { iv1, iv2 })
run("timeline_name .v002 preservation", vtl, cfgClip{ includeOriginalName = true })
check("clipB.v002.mov -> SH_0010_clipB.v002", lastName(iv1), "SH_0010_clipB.v002")
check("clipC.v002 -> SH_0020_clipC.v002", lastName(iv2), "SH_0020_clipC.v002")

print("\n=== 27. timeline_name skipDisabled ===")
local A3c = NewMediaPoolItem("A.mov")
local B3c = NewMediaPoolItem("B.mov")
local C3c = NewMediaPoolItem("C.mov")
local D3c = NewMediaPoolItem("D.mov")
local d1c = NewTimelineItem(A3c, 1, 0)
local d2c = NewTimelineItem(B3c, 1, 10, nil, "video", { enabled = false })
local d3c = NewTimelineItem(C3c, 2, 20)
local d4c = NewTimelineItem(D3c, 1, 30)
local dtlc = NewTimeline("DisabledTL", { d1c, d2c, d3c, d4c }, { disabledTracks = { [2] = true } })
run("timeline_name skipDisabled", dtlc, cfgClip{ skipDisabled = true })
check("d1c -> SH_0010", lastName(d1c), "SH_0010")
check("disabled d2c untouched", lastName(d2c), nil)
check("track-disabled d3c untouched", lastName(d3c), nil)
check("d4c -> SH_0020", lastName(d4c), "SH_0020")

print("\n=== 28. RestoreOriginalClipNames skips generators cleanly ===")
local gen = NewTimelineItem(nil, 1, 20, nil, "video", { name = "SH_0020" })
local real = NewTimelineItem(NewMediaPoolItem("orig.mov"), 1, 0, nil, "video", { name = "SH_0010" })
local rtl = NewTimeline("RestoreTL", { real, gen })
local renv = loadWith(rtl)
local rCount = renv.RestoreOriginalClipNames(renv.GetOrderedTimelineItems(rtl))
check("restored 1 real clip", rCount, 1)
check("real clip back to orig.mov", real:GetName(), "orig.mov")
check("generator unchanged", gen:GetName(), "SH_0020")

-- ===========================================================================
-- SECTION C: Media Pool Clip Name Mode (without duplication)
-- ===========================================================================

print("\n=== 29. mediapool_name whole timeline without duplication ===")
s = buildShotLayout{
    aOpts = { fileName = "clipA.mov" },
    bOpts = { fileName = "clipB.mov" },
}
run("mediapool_name baseline", s.tl, cfgMpName())
check("A renamed to SH_0010", s.A:GetName(), "SH_0010")
check("B renamed to SH_0020", s.B:GetName(), "SH_0020")
check("a1 follows A -> SH_0010", s.a1:GetName(), "SH_0010")
check("a2 gets Cyan marker for SH_0030", markerNames(s.a2), "Cyan:SH_0030")
check("A renamed once only", #s.A.setNameCalls, 1)

print("\n=== 30. mediapool_name scoped keep vs renumber ===")
s = buildShotLayout{ select = { "b1" } }
run("mediapool_name selected={b1}, keep", s.tl, cfgMpName{ selectedOnly = true })
check("B renamed to SH_0020", s.B:GetName(), "SH_0020")
check("A untouched", s.A:GetName(), "clipA")

s = buildShotLayout{ select = { "b1", "a2" } }
run("mediapool_name selected={b1,a2}, renumber", s.tl, cfgMpName{ selectedOnly = true, numbering = "renumber" })
check("B renamed to SH_0010", s.B:GetName(), "SH_0010")
check("A renamed to SH_0020", s.A:GetName(), "SH_0020")

print("\n=== 31. mediapool_name NextShotNumber + custom start ===")
s = buildShotLayout()
s.A:SetName("SH_0090_clipA")
env = loadWith(s.tl)
ord = env.GetOrderedTimelineItems(s.tl)
check("NextShotNumber reads Media Pool names", env.NextShotNumber(ord, "SH_", 10, "mediapool_name"), 100)
run("mediapool_name custom 300", s.tl, cfgMpName{ numbering = "custom", startNumber = 300 })
check("A -> SH_0300", s.A:GetName(), "SH_0300")
check("B -> SH_0310", s.B:GetName(), "SH_0310")

print("\n=== 32. mediapool_name suffix uses File Name & stays idempotent on re-run ===")
s = buildShotLayout{
    aOpts = { fileName = "A001_C001.v002.mov" },
    bOpts = { fileName = "B002_C002.exr" },
}
run("mediapool_name suffix pass 1", s.tl, cfgMpName{ includeOriginalName = true })
check("pass 1 A -> SH_0010_A001_C001.v002", s.A:GetName(), "SH_0010_A001_C001.v002")
check("pass 1 B -> SH_0020_B002_C002", s.B:GetName(), "SH_0020_B002_C002")
-- Re-run with different increment/start: suffix should still come from File Name, not double-prefix!
run("mediapool_name suffix pass 2", s.tl, cfgMpName{ includeOriginalName = true, numbering = "custom", startNumber = 100 })
check("pass 2 A -> SH_0100_A001_C001.v002 (no double prefix)", s.A:GetName(), "SH_0100_A001_C001.v002")

print("\n=== 33. mediapool_name RestoreMediaPoolFileNames ===")
s = buildShotLayout{
    aOpts = { fileName = "A_orig.mov" },
    bOpts = { fileName = "B_orig.mov" },
    select = { "a1", "a2" },
}
local genItem = NewTimelineItem(NewMediaPoolItem("gen", { fileName = false }), 1, 30)
table.insert(s.tl._items, genItem)
run("rename first", s.tl, cfgMpName())
check("A renamed", s.A:GetName(), "SH_0010")
check("B renamed", s.B:GetName(), "SH_0020")
env = loadWith(s.tl, s.mp)
ord = env.GetOrderedTimelineItems(s.tl)
local _, selRestore = env.ApplySelectionScope(ord, true, s.tl)
local mpRestored = env.RestoreMediaPoolFileNames(selRestore)
check("restored 1 unique Media Pool item in selection", mpRestored, 1)
check("A back to A_orig.mov", s.A:GetName(), "A_orig.mov")
check("B outside selection stays SH_0020", s.B:GetName(), "SH_0020")
local allRestored = env.RestoreMediaPoolFileNames(ord)
check("full restore touches A and B, skips item without File Name", allRestored, 2)
check("B back to B_orig.mov", s.B:GetName(), "B_orig.mov")

-- ===========================================================================
-- SECTION D: Media Pool Duplication & Take Selector Swap
-- ===========================================================================

print("\n=== 34. mediapool_shot duplication (same-bin allowed, 3x uses + attribute cloning) ===")
local mp34 = NewMediaPool{ dedupInBin = false }
local bin34 = mp34:AddSubFolder(mp34:GetRootFolder(), "Dailies")
local A34 = NewMediaPoolItem("A001.mov", {
    filePath = "C:\\media\\A001.mov",
    fileName = "A001.mov",
    meta = { Scene = "12", Take = "3" },
    thirdMeta = { ClientNote = "KeepMe" },
    props = { ["Reel Name"] = "A001R", ["Input Color Space"] = "ARRI LogC4" },
    color = "Yellow",
    flags = { "Red" },
    proxy = "C:\\proxies\\A001_proxy.mov",
    audioMap = '{"track_mapping":{"1":{"type":"Stereo"}}}',
})
local B34 = NewMediaPoolItem("B001.mov")
bin34:_addClip(A34)
bin34:_addClip(B34)
local t34_a1 = NewTimelineItem(A34, 1, 0, 25)
local t34_b1 = NewTimelineItem(B34, 1, 25, 25)
local t34_a2 = NewTimelineItem(A34, 1, 50, 25, "video", { leftOffset = 40, color = "Orange", flags = { "Blue" }, name = "CustomOverride" })
local t34_a3 = NewTimelineItem(A34, 1, 75, 25, "video", { leftOffset = 80 })
local tl34 = NewTimeline("DupShotTL", { t34_a1, t34_b1, t34_a2, t34_a3 })
local origCurr34 = mp34:GetCurrentFolder()

run("mediapool_shot dup 3x same bin", tl34, cfgShot{ duplicateMediaPool = true }, mp34)
check("currentFolder restored to Master", mp34:GetCurrentFolder(), origCurr34)
check("a1 keeps A34", t34_a1:GetMediaPoolItem(), A34)
check("A34 Shot = 0010", metaOf(A34), "0010")
check("B34 Shot = 0020", metaOf(B34), "0020")
check("a2 swapped to distinct MPI", t34_a2:GetMediaPoolItem() ~= A34, true)
check("a3 swapped to another distinct MPI", t34_a3:GetMediaPoolItem() ~= A34 and t34_a3:GetMediaPoolItem() ~= t34_a2:GetMediaPoolItem(), true)
local dup34_1 = t34_a2:GetMediaPoolItem()
local dup34_2 = t34_a3:GetMediaPoolItem()
check("dup1 Shot = 0030", metaOf(dup34_1), "0030")
check("dup2 Shot = 0040", metaOf(dup34_2), "0040")
check("dup1 in Dailies bin", dup34_1:GetParentFolder(), bin34)
check("dup2 in Dailies bin", dup34_2:GetParentFolder(), bin34)
check("dup1 cloned Scene metadata", dup34_1:GetMetadata("Scene"), "12")
check("dup1 cloned third-party metadata", dup34_1:GetThirdPartyMetadata("ClientNote"), "KeepMe")
check("dup1 cloned Reel Name", dup34_1:GetClipProperty("Reel Name"), "A001R")
check("dup1 cloned Input Color Space", dup34_1:GetClipProperty("Input Color Space"), "ARRI LogC4")
check("dup1 cloned MPI color", dup34_1:GetClipColor(), "Yellow")
check("dup1 cloned MPI flag", dup34_1:GetFlagList()[1], "Red")
check("dup1 cloned proxy path", dup34_1:GetClipProperty("Proxy Media Path"), "C:\\proxies\\A001_proxy.mov")
check("dup1 cloned audio mapping", dup34_1:GetAudioMapping(), '{"track_mapping":{"1":{"type":"Stereo"}}}')
check("dup1 preserved source clip display name", dup34_1:GetName(), "A001.mov")
check("a2 preserved leftOffset 40 after Take swap", t34_a2:GetLeftOffset(), 40)
check("a2 restored TimelineItem color Orange", t34_a2:GetClipColor(), "Orange")
check("a2 restored TimelineItem flag Blue", t34_a2:GetFlagList()[1], "Blue")
check("a2 restored TimelineItem custom name override", t34_a2:GetName(), "CustomOverride")
check("a2 got no duplicate marker", markerNames(t34_a2), "")

print("\n=== 35. Resolve 21.2 in-bin deduplication -> staging subfolder + MoveClips + DeleteFolders ===")
local mp35 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local bin35 = mp35:AddSubFolder(mp35:GetRootFolder(), "Selects")
local A35 = NewMediaPoolItem("A002.mov")
bin35:_addClip(A35)
local t35_a1 = NewTimelineItem(A35, 1, 0, 25)
local t35_a2 = NewTimelineItem(A35, 1, 25, 25)
local t35_a3 = NewTimelineItem(A35, 1, 50, 25)
local tl35 = NewTimeline("DedupMoveTL", { t35_a1, t35_a2, t35_a3 })

run("in-bin dedup + MoveClips", tl35, cfgShot{ duplicateMediaPool = true }, mp35)
check("a1=0010", metaOf(A35), "0010")
check("a2 dup=0020", metaOf(t35_a2:GetMediaPoolItem()), "0020")
check("a3 dup=0030", metaOf(t35_a3:GetMediaPoolItem()), "0030")
check("all 3 distinct", t35_a1:GetMediaPoolItem() ~= t35_a2:GetMediaPoolItem() and t35_a2:GetMediaPoolItem() ~= t35_a3:GetMediaPoolItem(), true)
check("dup1 moved into Selects bin", t35_a2:GetMediaPoolItem():GetParentFolder(), bin35)
check("dup2 moved into Selects bin", t35_a3:GetMediaPoolItem():GetParentFolder(), bin35)
check("Selects bin now holds all 3 clips", #bin35:GetClipList(), 3)
check("empty staging subfolder cleaned up", #bin35:GetSubFolderList(), 0)

print("\n=== 36. Subfolder fallback when MoveClips fails (2x & 3x repeats) ===")
local mp36 = NewMediaPool{ dedupInBin = true, allowMoveClips = false }
local bin36 = mp36:AddSubFolder(mp36:GetRootFolder(), "CameraA")
local A36 = NewMediaPoolItem("A003.mov")
bin36:_addClip(A36)
local t36_a1 = NewTimelineItem(A36, 1, 0, 25)
local t36_a2 = NewTimelineItem(A36, 1, 25, 25)
local t36_a3 = NewTimelineItem(A36, 1, 50, 25)
local tl36 = NewTimeline("SubFallbackTL", { t36_a1, t36_a2, t36_a3 })

run("subfolder fallback when MoveClips fails", tl36, cfgShot{ duplicateMediaPool = true }, mp36)
check("a1=0010 in CameraA", metaOf(A36), "0010")
check("a2=0020 in Shot Duplicates", metaOf(t36_a2:GetMediaPoolItem()), "0020")
check("a2 parent is 'Shot Duplicates'", t36_a2:GetMediaPoolItem():GetParentFolder():GetName(), "Shot Duplicates")
check("a3=0030 in Shot Duplicates 2", metaOf(t36_a3:GetMediaPoolItem()), "0030")
check("a3 parent is 'Shot Duplicates 2'", t36_a3:GetMediaPoolItem():GetParentFolder():GetName(), "Shot Duplicates 2")

print("\n=== 37. mediapool_name + duplication + suffix mode ===")
local mp37 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local bin37 = mp37:GetRootFolder()
local A37 = NewMediaPoolItem("A004.mov", { fileName = "A004.mov" })
local B37 = NewMediaPoolItem("B004.mov", { fileName = "B004.mov" })
bin37:_addClip(A37)
bin37:_addClip(B37)
local t37_a1 = NewTimelineItem(A37, 1, 0, 25)
local t37_b1 = NewTimelineItem(B37, 1, 25, 25)
local t37_a2 = NewTimelineItem(A37, 1, 50, 25)
local tl37 = NewTimeline("MpNameDupTL", { t37_a1, t37_b1, t37_a2 })

run("mediapool_name + dup + suffix", tl37, cfgMpName{ duplicateMediaPool = true, includeOriginalName = true }, mp37)
check("A37 -> SH_0010_A004", A37:GetName(), "SH_0010_A004")
check("B37 -> SH_0020_B004", B37:GetName(), "SH_0020_B004")
check("a2 swapped to distinct MPI", t37_a2:GetMediaPoolItem() ~= A37, true)
check("a2 dup MPI -> SH_0030_A004", t37_a2:GetMediaPoolItem():GetName(), "SH_0030_A004")
check("a2 timeline item displays SH_0030_A004", t37_a2:GetName(), "SH_0030_A004")

print("\n=== 38. Idempotency: re-running after duplication creates 0 new duplicates ===")
local importsBefore = #mp37.importCalls
run("re-run mediapool_name + dup", tl37, cfgMpName{ duplicateMediaPool = true, includeOriginalName = true, prefix = "VFX_" }, mp37)
check("0 new ImportMedia calls on re-run", #mp37.importCalls, importsBefore)
check("A37 -> VFX_0010_A004", A37:GetName(), "VFX_0010_A004")
check("B37 -> VFX_0020_B004", B37:GetName(), "VFX_0020_B004")
check("a2 dup -> VFX_0030_A004", t37_a2:GetMediaPoolItem():GetName(), "VFX_0030_A004")

print("\n=== 39. BuildImportClipInfo + image sequence duplication ===")
env = loadWith(tl37, mp37)
local singleArg, singleSeq = env.BuildImportClipInfo("C:\\media\\clip.mov")
check("single file returns string", singleArg, "C:\\media\\clip.mov")
check("single file isSeq false", singleSeq, false)
local seqArg, seqIsSeq = env.BuildImportClipInfo("C:\\plates\\plate.[1001-1100].exr")
check("seq isSeq true", seqIsSeq, true)
check("seq FilePath pattern", seqArg.FilePath, "C:\\plates\\plate.%04d.exr")
check("seq StartIndex", seqArg.StartIndex, 1001)
check("seq EndIndex", seqArg.EndIndex, 1100)

local mp39 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local seqMpi = NewMediaPoolItem("plate.[1001-1100].exr", {
    filePath = "C:\\plates\\plate.[1001-1100].exr",
    fileName = "plate.[1001-1100].exr",
})
mp39:GetRootFolder():_addClip(seqMpi)
local s39_1 = NewTimelineItem(seqMpi, 1, 0, 25)
local s39_2 = NewTimelineItem(seqMpi, 1, 25, 25)
local tl39 = NewTimeline("SeqDupTL", { s39_1, s39_2 })
run("image sequence duplication", tl39, cfgShot{ duplicateMediaPool = true }, mp39)
check("seq 1 = 0010", metaOf(seqMpi), "0010")
check("seq 2 swapped to distinct MPI", s39_2:GetMediaPoolItem() ~= seqMpi, true)
check("seq 2 = 0020", metaOf(s39_2:GetMediaPoolItem()), "0020")

print("\n=== 40. Selected duplicate only + keep + duplicateMediaPool ===")
s = buildShotLayout{
    mpOpts = { dedupInBin = true, allowMoveClips = true },
    select = { "a2" },
}
run("selected={a2}, keep, dup=true", s.tl, cfgShot{ selectedOnly = true, duplicateMediaPool = true }, s.mp)
check("a1 untouched (Shot=nil)", metaOf(s.A), nil)
check("B untouched (Shot=nil)", metaOf(s.B), nil)
check("a2 duplicated & gets 0030", s.a2:GetMediaPoolItem() ~= s.A and metaOf(s.a2:GetMediaPoolItem()) == "0030", true)

print("\n=== 41. Safe fallback: compound clip / empty File Path ===")
local mp41 = NewMediaPool()
local compMpi = NewMediaPoolItem("Compound Clip 1", { filePath = false, clipType = "Compound" })
mp41:GetRootFolder():_addClip(compMpi)
local c41_1 = NewTimelineItem(compMpi, 1, 0, 25)
local c41_2 = NewTimelineItem(compMpi, 1, 25, 25)
local tl41 = NewTimeline("CompTL", { c41_1, c41_2 })
run("compound clip fallback", tl41, cfgShot{ duplicateMediaPool = true }, mp41)
check("0 ImportMedia calls on compound", #mp41.importCalls, 0)
check("c41_1 gets 0010", metaOf(compMpi), "0010")
check("c41_2 gets Cyan fallback marker 0020", markerNames(c41_2), "Cyan:0020")

print("\n=== 42. Safe fallback: existing Take Selector items ===")
local mp42 = NewMediaPool()
local takeMpi = NewMediaPoolItem("TakeClip.mov")
mp42:GetRootFolder():_addClip(takeMpi)
local tk1 = NewTimelineItem(takeMpi, 1, 0, 25, "video", {
    takes = { { mediaPoolItem = takeMpi, startFrame = 0, endFrame = 24 } }
})
local tk2 = NewTimelineItem(takeMpi, 1, 25, 25, "video", {
    takes = { { mediaPoolItem = takeMpi, startFrame = 0, endFrame = 24 } }
})
local tl42 = NewTimeline("TakeSelTL", { tk1, tk2 })
run("existing Take Selector fallback", tl42, cfgShot{ duplicateMediaPool = true }, mp42)
check("0 ImportMedia calls on Take Selector", #mp42.importCalls, 0)
check("tk2 gets Cyan fallback marker 0020", markerNames(tk2), "Cyan:0020")

print("\n=== 43. Safe fallback: retimed / reversed / freeze-frame items ===")
local mp43 = NewMediaPool()
local rtMpi = NewMediaPoolItem("RetimeClip.mov")
mp43:GetRootFolder():_addClip(rtMpi)
local rt1 = NewTimelineItem(rtMpi, 1, 0, 25, "video", { speed = 150.0 })
local rt2 = NewTimelineItem(rtMpi, 1, 25, 25, "video", { speed = 50.0 })
local tl43 = NewTimeline("RetimeTL", { rt1, rt2 })
run("retimed clip fallback", tl43, cfgShot{ duplicateMediaPool = true }, mp43)
check("0 ImportMedia calls on retimed clip", #mp43.importCalls, 0)
check("rt2 gets Cyan fallback marker 0020", markerNames(rt2), "Cyan:0020")

print("\n=== 44. Safe fallback: clip touching an adjacent transition ===")
local mp44 = NewMediaPool()
local trMpi = NewMediaPoolItem("TransClip.mov")
mp44:GetRootFolder():_addClip(trMpi)
local tr1 = NewTimelineItem(trMpi, 1, 0, 40)
local trans = NewTimelineItem(nil, 1, 35, 10, "video", { itemType = "transition", name = "Cross Dissolve" })
local tr2 = NewTimelineItem(trMpi, 1, 40, 40)
local tl44 = NewTimeline("TransTL", { tr1, trans, tr2 })
run("adjacent transition fallback", tl44, cfgShot{ duplicateMediaPool = true }, mp44)
check("0 ImportMedia calls when touching transition", #mp44.importCalls, 0)
check("tr1 gets 0010", metaOf(trMpi), "0010")
check("tr2 gets Cyan fallback marker 0020", markerNames(tr2), "Cyan:0020")

print("\n=== 45. Safe fallback + orphan cleanup when Take swap fails ===")
local mp45 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local fMpi = NewMediaPoolItem("FailSwap.mov")
mp45:GetRootFolder():_addClip(fMpi)
local fs1 = NewTimelineItem(fMpi, 1, 0, 25)
local fs2 = NewTimelineItem(fMpi, 1, 25, 25, "video", { failSelectTake = true })
local fs3 = NewTimelineItem(fMpi, 1, 50, 25, "video", { failFinalizeTake = true })
local tl45 = NewTimeline("FailSwapTL", { fs1, fs2, fs3 })
run("swap failure orphan cleanup", tl45, cfgShot{ duplicateMediaPool = true }, mp45)
check("fs2 still points to original fMpi", fs2:GetMediaPoolItem(), fMpi)
check("fs3 still points to original fMpi", fs3:GetMediaPoolItem(), fMpi)
check("both orphan duplicates deleted via DeleteClips", #mp45.deletedClips, 2)
check("fs2 rolled back Take Selector cleanly (SelectTakeByIndex failure)", fs2:GetTakesCount(), 0)
check("fs3 selected Take 1 & removed Take 2 (FinalizeTake failure)",
      fs3:GetSelectedTakeIndex() == 1 and fs3:GetTakesCount() == 1, true)
check("fs2 got Cyan fallback marker 0020", markerNames(fs2), "Cyan:0020")
check("fs3 got Cyan fallback marker 0030", markerNames(fs3), "Cyan:0030")

print("\n=== 46. Safe fallback when ImportMedia fails ===")
local mp46 = NewMediaPool{ importShouldFail = true }
local imMpi = NewMediaPoolItem("ImpFail.mov")
mp46:GetRootFolder():_addClip(imMpi)
local im1 = NewTimelineItem(imMpi, 1, 0, 25)
local im2 = NewTimelineItem(imMpi, 1, 25, 25)
local tl46 = NewTimeline("ImpFailTL", { im1, im2 })
run("ImportMedia failure fallback", tl46, cfgMpName{ duplicateMediaPool = true }, mp46)
check("im2 still points to imMpi", im2:GetMediaPoolItem(), imMpi)
check("imMpi name is SH_0010 (unchanged by failed duplicate)", imMpi:GetName(), "SH_0010")
check("im2 got Cyan fallback marker SH_0020", markerNames(im2), "Cyan:SH_0020")

print("\n=== 47. Batched wave duplication: 2 bins, 3 duplicates, <= 2 bin switches ===")
do
local mp47 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local camA = mp47:AddSubFolder(mp47:GetRootFolder(), "CamA")
local camB = mp47:AddSubFolder(mp47:GetRootFolder(), "CamB")
local mpiA47 = NewMediaPoolItem("A.mov")
local mpiB47 = NewMediaPoolItem("B.mov")
camA:_addClip(mpiA47)
camB:_addClip(mpiB47)
mp47:SetCurrentFolder(camA)
mp47.setCurrentFolderCalls = {}
local a47_1 = NewTimelineItem(mpiA47, 1, 0, 10)
local b47_1 = NewTimelineItem(mpiB47, 1, 10, 10)
local a47_2 = NewTimelineItem(mpiA47, 1, 20, 10)
local b47_2 = NewTimelineItem(mpiB47, 1, 30, 10)
local a47_3 = NewTimelineItem(mpiA47, 1, 40, 10)
local tl47 = NewTimeline("WaveTL", { a47_1, b47_1, a47_2, b47_2, a47_3 })
run("batched waves across 2 bins", tl47, cfgShot{ duplicateMediaPool = true }, mp47)
check("total bin switches <= 2", #mp47.setCurrentFolderCalls <= 2, true)
check("exact bin switch count is 2 (into staging, back to orig)", #mp47.setCurrentFolderCalls, 2)
check("original folder CamA restored", mp47:GetCurrentFolder(), camA)
check("2 ImportMedia wave calls (not 3 per-clip imports)", #mp47.importCalls, 2)
check("wave 1 batched A and B in one call", type(mp47.importCalls[1]) == "table" and #mp47.importCalls[1] == 2, true)
check("wave 2 imported remaining A", type(mp47.importCalls[2]) == "table" and #mp47.importCalls[2] == 1, true)
check("staging folder deleted from root", #mp47:GetRootFolder():GetSubFolderList(), 2)
check("deletedFolders count is 1", #mp47.deletedFolders, 1)
check("CamA holds 3 distinct entries", #camA:GetClipList(), 3)
check("CamB holds 2 distinct entries", #camB:GetClipList(), 2)
check("A@0 -> 0010", metaOf(a47_1:GetMediaPoolItem()), "0010")
check("B@10 -> 0020", metaOf(b47_1:GetMediaPoolItem()), "0020")
check("A@20 -> 0030", metaOf(a47_2:GetMediaPoolItem()), "0030")
check("B@30 -> 0040", metaOf(b47_2:GetMediaPoolItem()), "0040")
check("A@40 -> 0050", metaOf(a47_3:GetMediaPoolItem()), "0050")
end

print("\n=== 48. Optimized attribute cloning: cached 0-arg snapshot, batched SetMetadata, diff-only props ===")
do
local mp48 = NewMediaPool{
    dedupInBin = true,
    allowMoveClips = true,
    defaultImportProps = { FPS = "25" },
}
local src48 = NewMediaPoolItem("Src48.mov", {
    meta = { Scene = "12", Take = "4", Shot = "PREEXISTING" },
    thirdMeta = { Note = "custom3p" },
    props = { ["Reel Name"] = "R01", FPS = "25" },
    color = "Yellow",
    flags = { "Red" },
    proxy = "C:\\proxies\\Src48_proxy.mov",
    audioMap = "CustomMap",
})
mp48:GetRootFolder():_addClip(src48)
local s48_1 = NewTimelineItem(src48, 1, 0, 20)
local s48_2 = NewTimelineItem(src48, 1, 20, 20)
local s48_3 = NewTimelineItem(src48, 1, 40, 20)
local tl48 = NewTimeline("OptCloneTL", { s48_1, s48_2, s48_3 })
run("optimized cloning", tl48, cfgShot{ duplicateMediaPool = true }, mp48)
local dup48 = s48_2:GetMediaPoolItem()
check("src 0-arg GetClipProperty called once (snapshot reused for both duplicates)", src48.getProp0ArgCalls, 1)
check("dup SetMetadata(dict) used twice (cloned metadata + Shot)", dup48.setMetaDictCalls, 2)
check("dup inherited Scene = 12", dup48:GetMetadata("Scene"), "12")
check("dup inherited Take = 4", dup48:GetMetadata("Take"), "4")
check("dup ThirdPartyMetadata copied", dup48:GetThirdPartyMetadata("Note"), "custom3p")
check("dup got own Shot = 0020 (first stays PREEXISTING -> Red preserved)", dup48:GetMetadata("Shot"), "0020")
check("src stayed PREEXISTING", src48:GetMetadata("Shot"), "PREEXISTING")
local hasReelWrite, hasFpsWrite = false, false
for _, pw in ipairs(dup48.setPropCalls) do
    if pw.k == "Reel Name" and pw.v == "R01" then hasReelWrite = true end
    if pw.k == "FPS" then hasFpsWrite = true end
end
check("diff-only SetClipProperty wrote differing Reel Name", hasReelWrite, true)
check("diff-only SetClipProperty skipped matching FPS", hasFpsWrite, false)
check("dup inherited Proxy Media Path", dup48:GetClipProperty("Proxy Media Path"), "C:\\proxies\\Src48_proxy.mov")
check("dup inherited AudioMapping", dup48:GetAudioMapping(), "CustomMap")
end

print("\n=== 49. Mid-run cancellation cleans up unswapped pre-created duplicates ===")
do
local mp49 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local origFolder49 = mp49:GetRootFolder()
local cancelA = NewMediaPoolItem("CancelA.mov")
local cancelB = NewMediaPoolItem("CancelB.mov")
origFolder49:_addClip(cancelA)
origFolder49:_addClip(cancelB)
local c1 = NewTimelineItem(cancelA, 1, 0, 10)
local c2 = NewTimelineItem(cancelB, 1, 10, 10)
local c3 = NewTimelineItem(cancelA, 1, 20, 10)
local c4 = NewTimelineItem(cancelB, 1, 30, 10)
local tl49 = NewTimeline("CancelTL", { c1, c2, c3, c4 })
local env49, _ = loadWith(tl49, mp49)
local prog49Closed = false
local phase3Updates = 0
local canceledNow = false
env49.CreateProgressWindow = function()
    return {
        Update = function(_, _, phaseText)
            if type(phaseText) == "string" and phaseText:find("^Applying shot numbers") then
                phase3Updates = phase3Updates + 1
                if phase3Updates >= 3 then
                    -- Trigger cancellation after first dup swap (c3), before c4 swaps its pre-created duplicate
                    canceledNow = true
                end
            end
        end,
        IsCanceled = function() return canceledNow end,
        Close = function() prog49Closed = true end,
    }
end
env49.ShowConfigDialog = function() return cfgShot{ duplicateMediaPool = true } end
local ok49 = env49.Main()
check("Main returned false on user cancel", ok49, false)
check("progress window closed cleanly on cancel", prog49Closed, true)
check("unconsumed pre-created duplicate for c4 deleted", #mp49.deletedClips, 1)
check("c4 still points to original cancelB (not swapped)", c4:GetMediaPoolItem(), cancelB)
check("origFolder contains cancelA + cancelB + consumed c3 dup = 3 clips", #origFolder49:GetClipList(), 3)
check("original folder restored after cancel", mp49:GetCurrentFolder(), origFolder49)
end

print("\n=== 50. Progress window updates & closes across all 3 target modes ===")
do
for _, spec in ipairs({
    { name = "timeline_name", cfg = cfgClip{}, dup = false, minUpdates = 2 },
    { name = "mediapool_shot", cfg = cfgShot{}, dup = false, minUpdates = 2 },
    { name = "mediapool_name", cfg = cfgMpName{}, dup = false, minUpdates = 2 },
    { name = "mediapool_shot_dup", cfg = cfgShot{ duplicateMediaPool = true }, dup = true, minUpdates = 5 },
}) do
    local mp50 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
    local m50a = NewMediaPoolItem("P50A.mov")
    local m50b = NewMediaPoolItem("P50B.mov")
    mp50:GetRootFolder():_addClip(m50a)
    mp50:GetRootFolder():_addClip(m50b)
    local tlItems50 = {
        NewTimelineItem(m50a, 1, 0, 10),
        NewTimelineItem(m50b, 1, 10, 10),
    }
    if spec.dup then
        table.insert(tlItems50, NewTimelineItem(m50a, 1, 20, 10))
    end
    local tl50 = NewTimeline("Prog_" .. spec.name, tlItems50)
    local env50 = loadWith(tl50, mp50)
    local updates50 = {}
    local closed50 = false
    env50.CreateProgressWindow = function()
        return {
            Update = function(_, pct, phase, detail)
                table.insert(updates50, { pct = pct, phase = phase, detail = detail })
            end,
            IsCanceled = function() return false end,
            Close = function() closed50 = true end,
        }
    end
    env50.ShowConfigDialog = function() return spec.cfg end
    local ok50 = env50.Main()
    check(spec.name .. " Main returned true", ok50, true)
    check(spec.name .. " progress Updates >= " .. tostring(spec.minUpdates), #updates50 >= spec.minUpdates, true)
    check(spec.name .. " progress ends at 100%", #updates50 > 0 and updates50[#updates50].pct == 100, true)
    check(spec.name .. " progress closed cleanly", closed50, true)
end
end

print("\n=== 51. Timeline duplication when duplicateMediaPool = true ===")
do
local mp51 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local a51 = NewMediaPoolItem("ShotA51.mov")
local b51 = NewMediaPoolItem("ShotB51.mov")
mp51:GetRootFolder():_addClip(a51)
mp51:GetRootFolder():_addClip(b51)
local orig1 = NewTimelineItem(a51, 1, 0, 20)
local orig2 = NewTimelineItem(b51, 1, 20, 20)
local orig3 = NewTimelineItem(a51, 1, 40, 20)
local tl51 = NewTimeline("Edit_v1", { orig1, orig2, orig3 }, { enableDuplicateTimeline = true })

local env51, _ = loadWith(tl51, mp51)
env51.ShowConfigDialog = function() return cfgShot{ duplicateMediaPool = true } end
local ok51 = env51.Main()
check("run 1 Main returned true", ok51, true)
local dupTl1 = env51.GetActiveTimeline()
check("duplicated timeline named Edit_v1_ShotNumbered", dupTl1:GetName(), "Edit_v1_ShotNumbered")
check("dupTl1 is distinct from tl51", dupTl1 ~= tl51, true)
check("orig1 on tl51 still points to original a51", orig1:GetMediaPoolItem(), a51)
check("orig3 on tl51 still points to original a51", orig3:GetMediaPoolItem(), a51)
check("orig3 on tl51 has no markers", markerNames(orig3), "")
local dItems = env51.GetOrderedTimelineItems(dupTl1, false)
check("dupTl1 clip 1 & 3 now point to distinct MediaPoolItems",
      dItems[1].item:GetMediaPoolItem() ~= dItems[3].item:GetMediaPoolItem(), true)
check("dupTl1 Shots = 0010, 0020, 0030",
      metaOf(dItems[1].item:GetMediaPoolItem()) == "0010"
      and metaOf(dItems[2].item:GetMediaPoolItem()) == "0020"
      and metaOf(dItems[3].item:GetMediaPoolItem()) == "0030", true)
check("AuditSharedMediaPoolItems on dupTl1 == 0", #env51.AuditSharedMediaPoolItems(dupTl1), 0)

-- Run a second time from tl51 on same project -> unique _2 suffix
env51.GetActiveTimeline() -- still dupTl1; re-point current to tl51 and run again
tl51._project:SetCurrentTimeline(tl51)
local ok51b = env51.Main()
check("run 2 Main returned true", ok51b, true)
check("second duplicated timeline named Edit_v1_ShotNumbered_2",
      env51.GetActiveTimeline():GetName(), "Edit_v1_ShotNumbered_2")

-- Run with duplicateMediaPool = false -> does NOT duplicate timeline
tl51._project:SetCurrentTimeline(tl51)
env51.ShowConfigDialog = function() return cfgShot{ duplicateMediaPool = false, clearExisting = true } end
local countBefore = tl51._project:GetTimelineCount()
env51.Main()
check("duplicateMediaPool=false stays on tl51", env51.GetActiveTimeline(), tl51)
check("duplicateMediaPool=false creates no extra timeline", tl51._project:GetTimelineCount(), countBefore)
end

print("\n=== 52. Timeline duplication preserves Selected clips only & aborts cleanly on failure ===")
do
local mp52 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local a52 = NewMediaPoolItem("SelDupA.mov")
local b52 = NewMediaPoolItem("SelDupB.mov")
mp52:GetRootFolder():_addClip(a52)
mp52:GetRootFolder():_addClip(b52)
local s1 = NewTimelineItem(a52, 1, 0, 20)
local s2 = NewTimelineItem(b52, 1, 20, 20)
local s3 = NewTimelineItem(a52, 1, 40, 20)
local tl52 = NewTimeline("SelEdit", { s1, s2, s3 }, {
    selection = { s3 },
    enableDuplicateTimeline = true,
})
local env52 = run("selected + duplicate timeline", tl52, cfgShot{
    selectedOnly = true, numbering = "keep", duplicateMediaPool = true,
}, mp52)
local dTl52 = env52.GetActiveTimeline()
check("duplicated timeline named SelEdit_ShotNumbered", dTl52:GetName(), "SelEdit_ShotNumbered")
local d52 = env52.GetOrderedTimelineItems(dTl52, false)
check("s3 copy on dTl52 duplicated & got 0030",
      d52[3].item:GetMediaPoolItem() ~= a52 and metaOf(d52[3].item:GetMediaPoolItem()) == "0030", true)
check("unselected s1/a52 untouched (Shot == nil)", metaOf(a52), nil)
check("unselected b52 untouched (Shot == nil)", metaOf(b52), nil)
check("original tl52 s3 still points to a52", s3:GetMediaPoolItem(), a52)

-- Failure path when DuplicateTimeline returns nil
local mp52f = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local af = NewMediaPoolItem("FailDupTL.mov")
mp52f:GetRootFolder():_addClip(af)
local f1 = NewTimelineItem(af, 1, 0, 20)
local f2 = NewTimelineItem(af, 1, 20, 20)
local tl52f = NewTimeline("FailTL", { f1, f2 }, {
    enableDuplicateTimeline = true, failDuplicateTimeline = true,
})
local env52f, _, ok52f = run("DuplicateTimeline failure aborts", tl52f, cfgShot{ duplicateMediaPool = true }, mp52f)
check("Main returned false on DuplicateTimeline failure", ok52f, false)
check("0 ImportMedia calls on DuplicateTimeline failure", #mp52f.importCalls, 0)
check("af Shot untouched", metaOf(af), nil)
end

print("\n=== 53. Smart Keeper Selection: 1st clean + 2nd retimed or transition -> 0 markers & 0 shared ===")
do
local mp53 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local a53 = NewMediaPoolItem("SmartA.mov")
local b53 = NewMediaPoolItem("SmartB.mov")
mp53:GetRootFolder():_addClip(a53)
mp53:GetRootFolder():_addClip(b53)
local sa1 = NewTimelineItem(a53, 1, 0, 25)                          -- clean (will duplicate & swap)
local sa2 = NewTimelineItem(a53, 1, 25, 25, "video", { speed = 50 }) -- retimed (kept on original a53)
local sb1 = NewTimelineItem(b53, 1, 50, 25)                          -- clean (will duplicate & swap)
local trans53 = NewTimelineItem(nil, 1, 90, 10, "video", { itemType = "transition", name = "Cross Dissolve" })
local sb2 = NewTimelineItem(b53, 1, 75, 25)                          -- overlaps transition (kept on original b53)
local tl53 = NewTimeline("SmartTL", { sa1, sa2, sb1, trans53, sb2 })
local env53 = run("Smart Keeper Selection", tl53, cfgShot{ duplicateMediaPool = true }, mp53)
check("sa1 swapped to duplicate with Shot = 0010",
      sa1:GetMediaPoolItem() ~= a53 and metaOf(sa1:GetMediaPoolItem()) == "0010", true)
check("sa2 (retimed) kept original a53 with Shot = 0020",
      sa2:GetMediaPoolItem() == a53 and metaOf(a53) == "0020", true)
check("sb1 swapped to duplicate with Shot = 0030",
      sb1:GetMediaPoolItem() ~= b53 and metaOf(sb1:GetMediaPoolItem()) == "0030", true)
check("sb2 (transition) kept original b53 with Shot = 0040",
      sb2:GetMediaPoolItem() == b53 and metaOf(b53) == "0040", true)
check("sa2 has 0 Cyan markers", markerNames(sa2), "")
check("sb2 has 0 Cyan markers", markerNames(sb2), "")
check("AuditSharedMediaPoolItems == 0", #env53.AuditSharedMediaPoolItems(tl53), 0)
end

print("\n=== 54. Inclusive transition boundary: abutting fade guarded, 1-frame gap allowed ===")
do
-- Part A: abutting edge (tr.endFrame == b2.startFrame == 25) is guarded; Smart Keeper duplicates b1 instead
local mp54 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local a54 = NewMediaPoolItem("BoundaryA.mov")
mp54:GetRootFolder():_addClip(a54)
local b1 = NewTimelineItem(a54, 1, 0, 9) -- ends at 9 (clean)
local adjTrans = NewTimelineItem(nil, 1, 10, 15, "video", { itemType = "transition", name = "Fade Out" }) -- 10..25
local b2 = NewTimelineItem(a54, 1, 25, 25) -- starts right at 25 (abuts tr.endFrame == 25)
local tl54 = NewTimeline("BoundaryTL", { b1, adjTrans, b2 })
local env54 = run("abutting transition boundary", tl54, cfgShot{ duplicateMediaPool = true }, mp54)
local tr54 = env54.GetTrackTransitions(tl54)
check("HasAdjacentTransition is true for abutting frame-25 edge",
      env54.HasAdjacentTransition(b2, { trackIndex = 1 }, tr54), true)
check("b1 duplicated onto fresh MPI; b2 kept on original a54",
      b1:GetMediaPoolItem() ~= a54 and b2:GetMediaPoolItem() == a54, true)
check("b1 = 0010, b2 = 0020", metaOf(b1:GetMediaPoolItem()) == "0010" and metaOf(b2:GetMediaPoolItem()) == "0020", true)
check("AuditSharedMediaPoolItems == 0", #env54.AuditSharedMediaPoolItems(tl54), 0)

-- Part B: 1-frame gap (tr.endFrame == 24 < g2.startFrame == 25) allows duplication
local mp54b = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local a54b = NewMediaPoolItem("GapB.mov")
mp54b:GetRootFolder():_addClip(a54b)
local g1 = NewTimelineItem(a54b, 1, 0, 9)
local gapTrans = NewTimelineItem(nil, 1, 10, 14, "video", { itemType = "transition", name = "Fade Out" }) -- 10..24
local g2 = NewTimelineItem(a54b, 1, 25, 25) -- 1-frame gap from transition
local tl54b = NewTimeline("GapTL", { g1, gapTrans, g2 })
local env54b = run("gapped transition boundary", tl54b, cfgShot{ duplicateMediaPool = true }, mp54b)
local tr54b = env54b.GetTrackTransitions(tl54b)
check("HasAdjacentTransition is false with 1-frame gap",
      env54b.HasAdjacentTransition(g2, { trackIndex = 1 }, tr54b), false)
check("g1 & g2 now have distinct MediaPoolItems", g1:GetMediaPoolItem() ~= g2:GetMediaPoolItem(), true)
check("g1 = 0010, g2 = 0020", metaOf(g1:GetMediaPoolItem()) == "0010" and metaOf(g2:GetMediaPoolItem()) == "0020", true)
check("Part B AuditSharedMediaPoolItems == 0", #env54b.AuditSharedMediaPoolItems(tl54b), 0)
end

print("\n=== 55. Out-of-scope keepers (selectedOnly+renumber & skipDisabled) prevent shared links ===")
do
-- Part A: selectedOnly + renumber
local mp55a = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local a55a = NewMediaPoolItem("RenSel.mov")
mp55a:GetRootFolder():_addClip(a55a)
local r1 = NewTimelineItem(a55a, 1, 0, 20)
local r2 = NewTimelineItem(a55a, 1, 20, 20)
local tl55a = NewTimeline("RenSelTL", { r1, r2 }, { selection = { r2 } })
local env55a = run("selectedOnly + renumber + dup", tl55a, cfgShot{
    selectedOnly = true, numbering = "renumber", duplicateMediaPool = true,
}, mp55a)
check("r2 duplicated onto fresh MPI with 0010", r2:GetMediaPoolItem() ~= a55a and metaOf(r2:GetMediaPoolItem()) == "0010", true)
check("unselected r1 untouched (still a55a, Shot nil)", r1:GetMediaPoolItem() == a55a and metaOf(a55a) == nil, true)
check("Part A AuditSharedMediaPoolItems == 0", #env55a.AuditSharedMediaPoolItems(tl55a), 0)

-- Part B: skipDisabled
local mp55b = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local a55b = NewMediaPoolItem("SkipDis.mov")
mp55b:GetRootFolder():_addClip(a55b)
local d1 = NewTimelineItem(a55b, 1, 0, 20, "video", { enabled = false })
local d2 = NewTimelineItem(a55b, 1, 20, 20, "video", { enabled = true })
local tl55b = NewTimeline("SkipDisTL", { d1, d2 })
local env55b = run("skipDisabled + dup", tl55b, cfgShot{
    skipDisabled = true, duplicateMediaPool = true,
}, mp55b)
check("d2 duplicated onto fresh MPI with 0010", d2:GetMediaPoolItem() ~= a55b and metaOf(d2:GetMediaPoolItem()) == "0010", true)
check("disabled d1 untouched (still a55b, Shot nil)", d1:GetMediaPoolItem() == a55b and metaOf(a55b) == nil, true)
check("Part B AuditSharedMediaPoolItems == 0", #env55b.AuditSharedMediaPoolItems(tl55b), 0)
end

print("\n=== 56. 1-arg AddTake fallback, Pass 3 multi-job wave match & AuditSharedMediaPoolItems ===")
do
-- Part A: 1-arg AddTake fallback when 3-arg AddTake fails (dur=150, leftOffset=0 matches Take 1 default endFrame=149)
local mp56 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local origImport56 = mp56.ImportMedia
function mp56:ImportMedia(clipInfos)
    local res = origImport56(self, clipInfos)
    -- Rename 2nd item's File Path/Name when batched with 2 items so Pass 1 & 2 miss it and Pass 3 catches it!
    if type(clipInfos) == "table" and #clipInfos == 2 and type(res) == "table" and res[2] then
        res[2]._props["File Path"] = "C:\\media\\renamed_by_resolve.mxf"
        res[2]._props["File Name"] = "renamed_by_resolve.mxf"
    end
    return res
end
local a56 = NewMediaPoolItem("ClipA56.mov")
local b56 = NewMediaPoolItem("ClipB56.mov")
mp56:GetRootFolder():_addClip(a56)
mp56:GetRootFolder():_addClip(b56)
local x1 = NewTimelineItem(a56, 1, 0, 150)
local x2 = NewTimelineItem(b56, 1, 150, 150)
local x3 = NewTimelineItem(a56, 1, 300, 150)
local x4 = NewTimelineItem(b56, 1, 450, 150, "video", { fail3ArgAddTake = true })
local tl56 = NewTimeline("Fallback56TL", { x1, x2, x3, x4 })
local env56 = run("1-arg AddTake + Pass 3 wave match", tl56, cfgShot{ duplicateMediaPool = true }, mp56)
check("x3 matched in 2-item wave", x3:GetMediaPoolItem() ~= a56 and metaOf(x3:GetMediaPoolItem()) == "0030", true)
check("x4 matched via Pass 3 AND swapped via 1-arg AddTake",
      x4:GetMediaPoolItem() ~= b56 and metaOf(x4:GetMediaPoolItem()) == "0040", true)
check("x4 has 0 markers", markerNames(x4), "")
check("Part A AuditSharedMediaPoolItems == 0", #env56.AuditSharedMediaPoolItems(tl56), 0)

-- Part B: AuditSharedMediaPoolItems detects remaining unswappable shared links (2x retimed)
local rtShared = NewMediaPoolItem("BothRetimed.mov")
local mp56b = NewMediaPool()
mp56b:GetRootFolder():_addClip(rtShared)
local rA = NewTimelineItem(rtShared, 1, 0, 20, "video", { speed = 50 })
local rB = NewTimelineItem(rtShared, 1, 20, 20, "video", { speed = 200 })
local tl56b = NewTimeline("AuditTL", { rA, rB })
local env56b = run("audit detects genuinely unswappable shared links", tl56b, cfgShot{ duplicateMediaPool = true }, mp56b)
local audit56b = env56b.AuditSharedMediaPoolItems(tl56b)
check("audit reports 1 shared MediaPoolItem", #audit56b, 1)
check("audit count == 2", #audit56b >= 1 and audit56b[1].count == 2, true)
end

print("\n=== 57. Default targetMode when omitted is timeline_name ===")
do
local mp57 = NewMediaPool()
local a57 = NewMediaPoolItem("DefA.mov")
local b57 = NewMediaPoolItem("DefB.mov")
mp57:GetRootFolder():_addClip(a57)
mp57:GetRootFolder():_addClip(b57)
local t57a = NewTimelineItem(a57, 1, 0, 20)
local t57b = NewTimelineItem(b57, 1, 20, 20)
local tl57 = NewTimeline("DefaultTL", { t57a, t57b })
run("targetMode omitted defaults to timeline_name", tl57, {
    prefix = "SH_", padding = 4, increment = 10,
    includeOriginalName = false, separator = "_",
    selectedOnly = false, numbering = "keep",
}, mp57)
check("t57a renamed via TimelineItem:SetName -> SH_0010", lastName(t57a), "SH_0010")
check("t57b renamed via TimelineItem:SetName -> SH_0020", lastName(t57b), "SH_0020")
check("original a57 MPI name unchanged", a57:GetName(), "DefA.mov")
check("original a57 Shot metadata untouched", metaOf(a57), nil)
end

print("\n=== 58. duplicateMode = 'all': full isolation of single-use, repeated & non-duplicable clips ===")
do
-- Part A: mediapool_shot with duplicateMode = 'all'
local mp58 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local cam58 = mp58:AddSubFolder(mp58:GetRootFolder(), "Cam58")
local a58 = NewMediaPoolItem("ShotA58.mov", { meta = { Scene = "5" } })
local b58 = NewMediaPoolItem("ShotB58.mov", { meta = { Scene = "6" } })
local c58 = NewMediaPoolItem("RetimedC58.mov")
cam58:_addClip(a58)
cam58:_addClip(b58)
cam58:_addClip(c58)
local u1 = NewTimelineItem(a58, 1, 0, 20)
local u2 = NewTimelineItem(b58, 1, 20, 20) -- single-use!
local u3 = NewTimelineItem(a58, 1, 40, 20)
local u4 = NewTimelineItem(c58, 1, 60, 20, "video", { speed = 50 }) -- non-duplicable single-use
local tl58 = NewTimeline("EditAll", { u1, u2, u3, u4 }, { enableDuplicateTimeline = true })
local env58 = run("duplicateMode = all (mediapool_shot)", tl58, cfgShot{
    duplicateMode = "all",
}, mp58)
local dupTl58 = env58.GetActiveTimeline()
check("duplicated timeline named EditAll_ShotNumbered", dupTl58:GetName(), "EditAll_ShotNumbered")
local d58 = env58.GetOrderedTimelineItems(dupTl58, false)
check("u1 swapped to fresh MPI distinct from a58", d58[1].item:GetMediaPoolItem() ~= a58, true)
check("u2 (single-use) ALSO swapped to fresh MPI distinct from b58", d58[2].item:GetMediaPoolItem() ~= b58, true)
check("u3 swapped to fresh MPI distinct from a58 & u1",
      d58[3].item:GetMediaPoolItem() ~= a58 and d58[3].item:GetMediaPoolItem() ~= d58[1].item:GetMediaPoolItem(), true)
check("duplicated clips got Shots 0010, 0020, 0030",
      metaOf(d58[1].item:GetMediaPoolItem()) == "0010"
      and metaOf(d58[2].item:GetMediaPoolItem()) == "0020"
      and metaOf(d58[3].item:GetMediaPoolItem()) == "0030", true)
check("u2 inherited Scene = 6", d58[2].item:GetMediaPoolItem():GetMetadata("Scene"), "6")
check("original a58 Shot untouched (nil)", metaOf(a58), nil)
check("original b58 Shot untouched (nil)", metaOf(b58), nil)
check("original c58 Shot untouched (nil even though u4 retimed)", metaOf(c58), nil)
check("u4 retimed copy got Cyan fallback marker 0040", markerNames(d58[4].item), "Cyan:0040")
check("original tl58 clips still point to originals", u1:GetMediaPoolItem() == a58 and u2:GetMediaPoolItem() == b58, true)
check("AuditSharedMediaPoolItems == 0", #env58.AuditSharedMediaPoolItems(dupTl58), 0)

-- Part B: mediapool_name with duplicateMode = 'all' + includeOriginalName = true
local mp58b = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local s58b = NewMediaPoolItem("PlateS58b.mov")
mp58b:GetRootFolder():_addClip(s58b)
local tl58b = NewTimeline("NameAllTL", { NewTimelineItem(s58b, 1, 0, 20) }, { enableDuplicateTimeline = true })
local env58b = run("duplicateMode = all (mediapool_name)", tl58b, cfgMpName{
    duplicateMode = "all", includeOriginalName = true,
}, mp58b)
local d58b = env58b.GetOrderedTimelineItems(env58b.GetActiveTimeline(), false)
check("single-use PlateS58b duplicated & renamed SH_0010_PlateS58b",
      d58b[1].item:GetMediaPoolItem() ~= s58b and d58b[1].item:GetMediaPoolItem():GetName() == "SH_0010_PlateS58b", true)
check("original s58b name untouched (PlateS58b.mov)", s58b:GetName(), "PlateS58b.mov")
end

print("\n=== 59. MakeUniqueTimelineName strips _ShotNumbered suffix & staging leftover guard ===")
do
-- Part A: MakeUniqueTimelineName without suffix chaining
local mp59 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local t1 = NewTimeline("Edit_v1", {}, { enableDuplicateTimeline = true })
local env59 = loadWith(t1, mp59)
local t2 = t1:DuplicateTimeline("Edit_v1_ShotNumbered")
local t3 = t1:DuplicateTimeline("Edit_v1_ShotNumbered_2")
local proj59 = t1._project
check("from Edit_v1_ShotNumbered with _2 existing -> Edit_v1_ShotNumbered_3",
      env59.MakeUniqueTimelineName(proj59, t2:GetName()), "Edit_v1_ShotNumbered_3")
check("from Edit_v1_ShotNumbered_2 -> Edit_v1_ShotNumbered_3",
      env59.MakeUniqueTimelineName(proj59, t3:GetName()), "Edit_v1_ShotNumbered_3")

-- Part B: BatchDuplicateMediaPoolItems leftover cleanup preserves claimed 'staging bin' clips
local origImport59 = mp59.ImportMedia
local strayClip = nil
function mp59:ImportMedia(clipInfos)
    local res = origImport59(self, clipInfos)
    if strayClip == nil and type(res) == "table" and #res > 0 then
        strayClip = NewMediaPoolItem("UnexpectedStray.mov", { parentFolder = self:GetCurrentFolder() })
        self:GetCurrentFolder():_addClip(strayClip)
    end
    return res
end
local m59a = NewMediaPoolItem("ClaimedStaging.mov")
mp59:GetRootFolder():_addClip(m59a)
local fp59 = m59a:GetClipProperty("File Path")
local arg59, seq59 = env59.BuildImportClipInfo(fp59)
local snap59 = { [env59.MediaPoolItemKey(m59a)] = env59.BuildSourceSnapshot(m59a) }
local jClaimed = {
    workIdx = 1, srcMpi = m59a, srcKey = env59.MediaPoolItemKey(m59a), clipName = "ClaimedStaging.mov",
    filePath = fp59, normPath = env59.NormalizeFilePath(fp59), fileNameLower = "claimedstaging.mov",
    importArg = arg59, isSeq = seq59, parentFolder = nil, -- forces placementNote = "staging bin"
    dupMpi = nil, placementNote = nil, errReason = nil, consumed = false,
}
env59.BatchDuplicateMediaPoolItems(mp59, { jClaimed }, { skipShotMetadata = true, copyClipName = true }, {}, snap59, nil)
check("claimed 'staging bin' duplicate kept alive", jClaimed.dupMpi ~= nil and jClaimed.placementNote == "staging bin", true)
check("unclaimed stray deleted (count == 1) while claimed duplicate not deleted",
      #mp59.deletedClips == 1 and mp59.deletedClips[1] == strayClip, true)
end

print("\n=== 60. Progress window opens before DuplicateTimeline & FinishWithWarning surfaces warnings ===")
do
-- Part A: clean run opens progress before DuplicateTimeline and auto-closes without warning
local mp60a = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local a60 = NewMediaPoolItem("P60A.mov")
mp60a:GetRootFolder():_addClip(a60)
local tl60a = NewTimeline("OrderTL", { NewTimelineItem(a60, 1, 0, 20), NewTimelineItem(a60, 1, 20, 20) },
    { enableDuplicateTimeline = true })
local origDupFn = tl60a.DuplicateTimeline
local events60 = {}
function tl60a:DuplicateTimeline(nm)
    table.insert(events60, "dup_tl")
    return origDupFn(self, nm)
end
local env60a = loadWith(tl60a, mp60a)
local warnCount60a, closed60a = 0, false
env60a.CreateProgressWindow = function()
    table.insert(events60, "open_progress")
    return {
        Update = function(_, pct, phase)
            if phase == "Duplicating timeline..." then table.insert(events60, "update_dup_tl") end
        end,
        IsCanceled = function() return false end,
        FinishWithWarning = function() warnCount60a = warnCount60a + 1 end,
        Close = function() closed60a = true; table.insert(events60, "close_progress") end,
    }
end
env60a.ShowConfigDialog = function() return cfgShot{ duplicateMode = "repeats" } end
env60a.Main()
check("progress opened before DuplicateTimeline", events60[1], "open_progress")
check("progress updated with 'Duplicating timeline...' before DuplicateTimeline", events60[2], "update_dup_tl")
check("DuplicateTimeline ran third", events60[3], "dup_tl")
check("clean run triggers 0 FinishWithWarning calls & closes", warnCount60a == 0 and closed60a == true, true)

-- Part B: warning run calls FinishWithWarning once with fallback + shared details
local mp60b = NewMediaPool()
local r60 = NewMediaPoolItem("WarnRetimed.mov")
mp60b:GetRootFolder():_addClip(r60)
local tl60b = NewTimeline("WarnTL", {
    NewTimelineItem(r60, 1, 0, 20, "video", { speed = 50 }),
    NewTimelineItem(r60, 1, 20, 20, "video", { speed = 200 }),
})
local env60b = loadWith(tl60b, mp60b)
local warnHdr, warnDet, warnCount60b, closed60b = nil, nil, 0, false
env60b.CreateProgressWindow = function()
    return {
        Update = function() end,
        IsCanceled = function() return false end,
        FinishWithWarning = function(_, h, d)
            warnCount60b = warnCount60b + 1
            warnHdr = h; warnDet = d
            closed60b = true
        end,
        Close = function() closed60b = true end,
    }
end
env60b.ShowConfigDialog = function() return cfgShot{ duplicateMode = "repeats" } end
env60b.Main()
check("warning run triggers FinishWithWarning once", warnCount60b, 1)
check("warning header mentions fallback & shared",
      type(warnHdr) == "string" and warnHdr:find("fell back") ~= nil and warnHdr:find("shared") ~= nil, true)
check("warning detail lists clip name WarnRetimed.mov",
      type(warnDet) == "string" and warnDet:find("WarnRetimed.mov", 1, true) ~= nil, true)
check("window closed cleanly", closed60b, true)
end

print("\n=== 61. Image sequence SwapTimelineItemSource rebases negative leftOffset + native StartIndex frames ===")
do
local seqOrig = NewMediaPoolItem("seq_[1001-1010].png")
local seqDup = NewMediaPoolItem("seq_[1001-1010].png")
local seqItem = NewTimelineItem(seqOrig, 1, 90030, 6, "video", { leftOffset = -1042 })
local takeCalls = {}
local origAddTake = seqItem.AddTake
function seqItem:AddTake(takeMpi, startF, endF)
    table.insert(takeCalls, { s = startF, e = endF })
    if startF ~= nil then
        if startF < 1001 then
            return false
        end
        if #self._takes == 0 then
            table.insert(self._takes, { mediaPoolItem = self._mpi, startFrame = 2, endFrame = 7 })
            self._selectedTake = 1
        end
        table.insert(self._takes, { mediaPoolItem = takeMpi, startFrame = startF, endFrame = endF })
        return true
    else
        if #self._takes == 0 then
            table.insert(self._takes, { mediaPoolItem = self._mpi, startFrame = 2, endFrame = 7 })
            self._selectedTake = 1
        end
        table.insert(self._takes, { mediaPoolItem = takeMpi, startFrame = 1001, endFrame = 1010 })
        return true
    end
end
local mp61 = NewMediaPool()
local env61 = loadWith(NewTimeline("SeqRebaseTL", { seqItem }), mp61)
local ok61, err61 = env61.SwapTimelineItemSource(seqItem, seqDup, seqOrig, true)
check("SwapTimelineItemSource succeeded", ok61, true)
check("no swap error", err61, nil)
check("seqItem swapped to seqDup", seqItem:GetMediaPoolItem(), seqDup)
check("negative leftOffset skipped 3-arg AddTake; final call rebased to 1003..1008",
      #takeCalls == 3
      and takeCalls[1].s == nil
      and takeCalls[2].s == 2 and takeCalls[2].e == 7
      and takeCalls[3].s == 1003 and takeCalls[3].e == 1008, true)
end

print("\n=== 62. Phase 1: generator skip, ACES/RCM clone props, dict SetMetadata ===")
do
local mp62 = NewMediaPool{ dedupInBin = true, allowMoveClips = true }
local src62 = NewMediaPoolItem("Plate62.mov", {
    props = { ["Input Color Space"] = "ARRI LogC4", ["Input Gamma"] = "LogC4", IDT = "ARRI LogC4", ["Enable Deinterlacing"] = "1" },
})
mp62:GetRootFolder():_addClip(src62)
local c62a = NewTimelineItem(src62, 1, 0, 20)
local gen62 = NewTimelineItem(nil, 1, 20, 10)
gen62.GetType = function() return "generator" end
local c62b = NewTimelineItem(src62, 1, 30, 20)
local tl62 = NewTimeline("Phase1TL", { c62a, gen62, c62b })
local env62 = run("phase1 generator + clone props", tl62, cfgShot{ duplicateMediaPool = true }, mp62)
local d62 = env62.GetOrderedTimelineItems(env62.GetActiveTimeline(), false)
check("generator filtered out of GetOrderedTimelineItems", #d62, 2)
local dup62 = d62[2].item:GetMediaPoolItem()
check("second clip got 0020 (generator did not burn a number)", dup62:GetMetadata("Shot"), "0020")
check("dup cloned Input Gamma", dup62:GetClipProperty("Input Gamma"), "LogC4")
check("dup cloned IDT", dup62:GetClipProperty("IDT"), "ARRI LogC4")
check("dup cloned Enable Deinterlacing", dup62:GetClipProperty("Enable Deinterlacing"), "1")
check("dict SetMetadata used for Shot write", dup62.setMetaDictCalls >= 1, true)
end

print("\n=== 63. Phase 2 & 3: GetCompoundClip guard, early-exit hasSetNameAPI, single-pass transitions ===")
do
local mp63 = NewMediaPool()
local src63 = NewMediaPoolItem("Comp63", { props = { ["File Path"] = "/tmp/comp.mov", Type = "Video" } })
src63.GetCompoundClip = function() return { GetName = function() return "Comp63" end } end
local ccItem63 = NewTimelineItem(src63, 1, 0, 20)
local tr63 = { _trackType = "video", _track = 1, GetType = function() return "transition" end, GetStart = function() return 18 end, GetEnd = function() return 22 end }
local tl63 = NewTimeline("Phase2TL", { ccItem63, tr63 })
local env63 = loadWith(tl63, mp63)
local canDup, why = env63.CanDuplicateItem(ccItem63, src63, { trackIndex = 1, start = 0 }, {}, nil)
check("CanDuplicateItem rejects compound clip via GetCompoundClip()", canDup, false)
check("rejection reason mentions compound", tostring(why):lower():find("compound") ~= nil, true)
local trOut = {}
local ord = env63.GetOrderedTimelineItems(tl63, false, trOut)
check("single-pass GetOrderedTimelineItems collects 1 clip and 1 transition",
      #ord == 1 and trOut[1] ~= nil and #trOut[1] == 1, true)
end

print("\n" .. string.rep("=", 66))
if failures == 0 then
    print("RESULT: PASS")
else
    print(string.format("RESULT: FAIL (%d assertion(s))", failures))
end
print(string.rep("=", 66))
os.exit(failures == 0 and 0 or 1)
