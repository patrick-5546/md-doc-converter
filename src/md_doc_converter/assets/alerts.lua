-- Write an alert, such as > [!NOTE], as GitHub does, so that its stylesheet draws it. Pandoc
-- reads one as a Div of the class "note" whose first block holds the title.
local KINDS = { note = true, tip = true, important = true, warning = true, caution = true }

function Div(div)
  local kind = div.classes[1]
  if KINDS[kind] then
    local title = pandoc.utils.stringify(div.content[1])
    div.content[1] =
      pandoc.RawBlock("html", '<p class="markdown-alert-title">' .. title .. "</p>")
    div.classes = { "markdown-alert", "markdown-alert-" .. kind }
    return div
  end
end
