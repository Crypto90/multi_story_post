-- Tells Castwerk when your stream starts, so that your prepared posts go out.
-- OBS: Tools, Scripts, plus sign, choose this file. Nothing else has to be installed.
-- The key below can do nothing but report the start of a stream.

local obs, ffi = obslua, require("ffi")
local address, key = "@ADDRESS@", "@KEY@"

if ffi.os == "Windows" then
  ffi.cdef [[ void* ShellExecuteA(void*, const char*, const char*, const char*, const char*, int); ]]
end

-- These two end up in a command line, so only harmless characters may pass.
local function clean(text, allowed)
  return #text > 0 and text:find(allowed) ~= nil
end

local function send(state)
  if not clean(address, "^https?://[%w%.:%[%]%-]+$") or not clean(key, "^[%w_%-]+$") then
    obs.script_log(obs.LOG_WARNING, "Enter the address of Castwerk and the key in the settings of this script.")
    return
  end
  -- Castwerk may be restarting right now, so curl keeps trying for five minutes in the background.
  local call = string.format(
    '-s -m 10 --retry 8 --retry-connrefused --retry-max-time 300 -X POST -H "Authorization: Bearer %s" -H "Content-Type: application/json" -d "{\\"state\\":\\"%s\\",\\"at\\":%d}" "%s/api/live"',
    key, state, os.time(), address)
  if ffi.os == "Windows" then
    ffi.load("shell32").ShellExecuteA(nil, "open", "curl.exe", call, nil, 0)
  else
    os.execute("curl " .. call .. " >/dev/null 2>&1 &")
  end
end

local function on_event(event)
  if event == obs.OBS_FRONTEND_EVENT_STREAMING_STARTED then send("started") end
  if event == obs.OBS_FRONTEND_EVENT_STREAMING_STOPPED then send("stopped") end
end

function script_description()
  return "Tells Castwerk when your stream starts, so that your prepared posts go out."
end

function script_properties()
  local fields = obs.obs_properties_create()
  obs.obs_properties_add_text(fields, "address", "Address of Castwerk", obs.OBS_TEXT_DEFAULT)
  obs.obs_properties_add_text(fields, "key", "Key", obs.OBS_TEXT_PASSWORD)
  return fields
end

function script_defaults(settings)
  obs.obs_data_set_default_string(settings, "address", address)
  obs.obs_data_set_default_string(settings, "key", key)
end

function script_update(settings)
  address = obs.obs_data_get_string(settings, "address"):gsub("/+$", "")
  key = obs.obs_data_get_string(settings, "key")
end

function script_load(_settings)
  obs.obs_frontend_add_event_callback(on_event)
end
