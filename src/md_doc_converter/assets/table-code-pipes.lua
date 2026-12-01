-- GFM reads an escaped pipe in a pipe-table cell as a pipe, even in a code span or math, where
-- Pandoc's Markdown reader keeps the backslash: in a cell, `a\|b` is the code a|b, and $\|e\|$
-- the math |e|, not the double bar that \| draws. It runs before katex.lua replaces the math.
local function unescape(element)
  element.text = element.text:gsub("\\|", "|")
  return element
end

function Table(tbl)
  return tbl:walk({ Code = unescape, Math = unescape })
end
