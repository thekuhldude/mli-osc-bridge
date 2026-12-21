-- MLI timecode probe: helper functions.
--
-- probe.py puts a few constants in front of this file and one small action behind
-- it, saves the result under outputs/ma3_probe/generated/ and runs it with LuaFile.
-- Every log line is written to OUT immediately, so a script that dies half way
-- still shows how far it got. The last line is always "DONE".
--
-- No yields and no structure building here: track groups, tracks and targets are
-- created by separate /cmd commands beforehand, because their automatic children
-- only exist from the next frame on.

local ONE_SECOND = 16777216 -- 2^24 ticks per second (forum thread 68641; unverified for 2.3.2)

local function log(text)
  local f = io.open(OUT, "a")
  if f then
    f:write(tostring(text), "\n")
    f:close()
  end
end

-- Run fn; log the error instead of stopping the script.
local function try(label, fn)
  local ok, result = pcall(fn)
  if ok then return result end
  log("ERR " .. label .. ": " .. tostring(result))
  return nil
end

local function quiet(fn)
  local ok, result = pcall(fn)
  if ok then return result end
  return nil
end

local function raw(h, prop)
  return quiet(function() return h:Get(prop) end)
end

local function shown(h, prop)
  local v = quiet(function() return h:Get(prop, Enums.Roles.Display) end)
  if v == nil then v = raw(h, prop) end
  return v
end

local function addr(h)
  return tostring(quiet(function() return h:ToAddr() end))
end

local function class(h)
  return tostring(quiet(function() return h:GetClass() end))
end

local function count(h)
  return quiet(function() return h:Count() end) or 0
end

local function child(h, i)
  return quiet(function() return h:Ptr(i) end)
end

-- First child of the given class, or nil.
local function first(h, wanted)
  for i = 1, count(h) do
    local c = child(h, i)
    if c and class(c) == wanted then return c end
  end
  return nil
end

local function pool(kind, n)
  return quiet(function() return DataPool()[kind]:Ptr(n) end)
end

local PROPS = {
  Timecode = { "Duration", "Cursor", "LoopMode", "TCSlot", "SwitchOff", "PlaybackAndRecord", "AssertPrevEvents" },
  Track = { "Target", "Play", "Rec" },
  TimeRange = { "Start", "Duration" },
  CmdEvent = { "Time", "RawTime", "Token", "CueDestination", "Status" },
  Cue = { "No", "TrigType", "TrigTime", "CueFade", "CueInFade" },
}

-- Print an object and its children, one line each.
local function dump(h, depth, maxdepth)
  local cls = class(h)
  local line = string.rep("  ", depth) .. cls .. " [" .. addr(h) .. "] name=" .. tostring(shown(h, "Name"))
  for _, p in ipairs(PROPS[cls] or {}) do
    local v = shown(h, p)
    if v ~= nil then line = line .. " " .. p .. "=" .. tostring(v) end
  end
  if cls == "CmdEvent" then
    local cue = raw(h, "CueDestination")
    if cue then line = line .. " CueAddr=" .. addr(cue) end
  end
  log(line)
  if depth < maxdepth then
    for i = 1, count(h) do
      local c = child(h, i)
      if c then dump(c, depth + 1, maxdepth) end
    end
  end
end

local function dump_pool(kind, n, maxdepth)
  local h = pool(kind, n)
  if h then
    dump(h, 0, maxdepth)
  else
    log(kind .. " " .. n .. ": does not exist")
  end
  return h
end

-- Add events {seconds, cue number} to track 1 of track group 1.
local function add_events(tc_no, seq_no, events)
  local tc = pool("Timecodes", tc_no)
  local group = tc and first(tc, "TrackGroup")
  local track = group and first(group, "Track")
  local range = track and first(track, "TimeRange")
  if not range then
    log("FAIL add_events: no TrackGroup/Track/TimeRange in Timecode " .. tc_no)
    return
  end
  local sub = first(range, "CmdSubTrack")
  if not sub then
    sub = try("Append CmdSubTrack", function() return range:Append("CmdSubTrack") end)
    log("Append CmdSubTrack -> " .. tostring(sub))
  end
  if not sub then
    sub = try("Acquire CmdSubTrack", function() return range:Acquire("CmdSubTrack") end)
    log("Acquire CmdSubTrack -> " .. tostring(sub))
  end
  if not sub then
    log("FAIL add_events: no CmdSubTrack")
    return
  end
  for _, spec in ipairs(events) do
    local seconds, cue_no = spec[1], spec[2]
    local event = try("Append CmdEvent", function() return sub:Append("CmdEvent") end)
    if not event then
      event = try("Acquire CmdEvent", function() return sub:Acquire("CmdEvent") end)
    end
    if event then
      try("Set RawTime", function() event:Set("RawTime", math.floor(seconds * ONE_SECOND + 0.5)) end)
      try("Set Token", function() event:Set("Token", "Goto") end)
      try("Set CueDestination", function()
        local cue = ObjectList("Sequence " .. seq_no .. " Cue " .. cue_no)[1]
        event:Set("CueDestination", cue)
      end)
      log("event for cue " .. cue_no .. " at " .. seconds .. " s created")
    else
      log("FAIL add_events: no event for cue " .. cue_no)
    end
  end
end
