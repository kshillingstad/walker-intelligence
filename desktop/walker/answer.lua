Name = "answer"
NamePretty = "Answer"
Icon = "dialog-question-symbolic"
FixedOrder = true
History = false
Cache = false
HideFromProviderlist = true

local program = "@program@"

function GetEntries()
  local entries = {}
  local pipe = io.popen(program .. " launcher rows")
  if pipe then
    entries = jsonDecode(pipe:read("*a")) or {}
    pipe:close()
  end
  return entries
end
