Name = "@name@"
NamePretty = "@title@"
Icon = "notifications-symbolic"
Parent = "@parent@"
FixedOrder = true
History = false
HideFromProviderlist = true

local program = "@program@"

function GetEntries()
  local command = program .. " " .. Name
  if Name == "alert-messages" then
    local key = lastMenuValue("alert-groups")
    if not key or not key:match("^%x+$") then return {} end
    command = command .. " " .. key
  end
  local entries = {}
  local pipe = io.popen(command)
  if pipe then
    entries = jsonDecode(pipe:read("*a")) or {}
    pipe:close()
  end
  if Name == "alert-messages" then
    for _, entry in ipairs(entries) do
      if entry.Value and entry.Value:match("^%x+$") then
        entry.Actions = { copy = program .. " copy " .. entry.Value }
      end
    end
  end
  if Name == "intelligence" then
    @extras@
  end
  return entries
end
