-- Render Mermaid diagrams, the `mermaid` code blocks, as SVG images.
--
-- mermaid-render.mjs draws all of a document's diagrams, with Mermaid's defaults, in one run of
-- MD_DOC_CONVERTER_NODE, Node.js, and a document without diagrams runs none. Each block becomes a
-- paragraph holding an image of its diagram, embedded as a data URI and tagged with the
-- mermaid-diagram class that style-overrides.css scales.

local RENDERER = pandoc.path.join({ pandoc.path.directory(PANDOC_SCRIPT_FILE), "mermaid-render.mjs" })
local IMAGE_CLASS = "mermaid-diagram"
-- The alt text for each type of diagram, which Mermaid names in its SVG's aria-roledescription.
local DIAGRAM_TYPES = {
  agentflow = "Agent flow diagram",
  architecture = "Architecture diagram",
  block = "Block diagram",
  c4 = "C4 diagram",
  classDiagram = "Class diagram",
  cynefin = "Cynefin diagram",
  er = "Entity relationship diagram",
  eventmodeling = "Event model",
  flowchart = "Flowchart",
  gantt = "Gantt chart",
  gitGraph = "Git graph",
  ishikawa = "Ishikawa diagram",
  journey = "User journey",
  json = "Data tree",
  kanban = "Kanban board",
  mindmap = "Mind map",
  packet = "Packet diagram",
  pie = "Pie chart",
  quadrantChart = "Quadrant chart",
  radar = "Radar chart",
  railroad = "Railroad diagram",
  railroadAbnf = "Railroad diagram",
  railroadEbnf = "Railroad diagram",
  railroadPeg = "Railroad diagram",
  requirement = "Requirement diagram",
  sankey = "Sankey diagram",
  sequence = "Sequence diagram",
  stateDiagram = "State diagram",
  swimlane = "Swimlane diagram",
  timeline = "Timeline",
  treeView = "Tree view",
  treemap = "Treemap",
  usecase = "Use case diagram",
  venn = "Venn diagram",
  wardley = "Wardley map",
  xychart = "XY chart",
  zenuml = "Sequence diagram",
}

local function is_diagram(block)
  return block.classes:includes("mermaid")
end

-- A diagram's front matter, between lines of three dashes, or nil; and the rest of it.
local function front_matter(diagram)
  local front, body = diagram:match("^%s*%-%-%-[ \t]*\n(.-)\n%-%-%-[ \t]*\n(.*)$")
  if front then
    return front, body
  end
  return nil, diagram
end

local function describe(diagram, index, count)
  local _, body = front_matter(diagram)
  local first = body:match("^%s*([^\n]*)") or ""
  if #first > 40 then
    first = first:sub(1, 37) .. "..."
  end
  return string.format("Mermaid diagram %d of %d (%s)", index, count, first)
end

-- The SVG of each diagram, in order, or nil and why there is none. What Mermaid leaves out of a
-- diagram, such as a setting that it does not know, is a warning.
local function render(diagrams)
  local node = os.getenv("MD_DOC_CONVERTER_NODE") or ""
  if node == "" then
    return nil, "Node.js, which draws the diagrams, was not found on PATH"
  end
  local status, output, errors =
    pandoc.system.command(node, { RENDERER }, pandoc.json.encode(diagrams))
  if status then
    return nil, "cannot draw the diagrams:\n" .. errors:gsub("%s+$", "")
  end
  local result = pandoc.json.decode(output, false)
  if result.failed then
    local diagram = describe(diagrams[result.failed], result.failed, #diagrams)
    -- Without the lines that point at a character of the line above, which the renderer joins.
    local message = result.message:gsub("\n +|[^\n]*", ""):gsub("%s+$", "")
    return nil, diagram .. " could not be rendered:\n" .. message
  end
  local svgs = {}
  for index, drawn in ipairs(result.diagrams) do
    svgs[index] = drawn.svg
    for _, warning in ipairs(drawn.warnings) do
      local message = describe(diagrams[index], index, #diagrams) .. ": " .. warning
      io.stderr:write("[WARNING] ", (message:gsub("%s+", " ")), "\n")
    end
  end
  return svgs
end

local function squeeze(text)
  return (text:gsub("%s+", " "):gsub("^ ", ""):gsub(" $", ""))
end

-- The accessible title and description that a diagram gives itself, as sentences: `accTitle:`,
-- and `accDescr:` or `accDescr { ... }` over one line or several. They are read from the
-- diagram, since Mermaid escapes them twice in its SVG and drops any text that looks like a tag.
local function accessible_text(diagram)
  local _, body = front_matter(diagram)
  local parts, open = {}, nil
  for line in (body .. "\n"):gmatch("(.-)\n") do
    if open then
      local text, closed = line:match("^([^}]*)(}?)")
      open[#open + 1] = text
      if closed ~= "" then
        parts[#parts + 1] = squeeze(table.concat(open, " "))
        open = nil
      end
    else
      local key, text = line:match("^%s*(acc%a+)%s*:%s*(.-)%s*$")
      local braced = line:match("^%s*accDescr%s*{(.*)$")
      if key == "accTitle" or key == "accDescr" then
        parts[#parts + 1] = squeeze(text)
      elseif braced then
        local inline, closed = braced:match("^([^}]*)(}?)")
        if closed ~= "" then
          parts[#parts + 1] = squeeze(inline)
        else
          open = { inline }
        end
      end
    end
  end
  local text = ""
  for _, part in ipairs(parts) do
    if text == "" then
      text = part
    elseif part ~= "" then
      text = text .. (text:find("[%.%?!:]$") and " " or ". ") .. part
    end
  end
  return text
end

-- The title in a diagram's front matter, which Mermaid shows above it, without its quotes.
local function front_matter_title(diagram)
  local front = front_matter(diagram)
  for line in ((front or "") .. "\n"):gmatch("(.-)\n") do
    local value = line:match("^title:%s*(.-)%s*$")
    if value then
      local quote = value:sub(1, 1)
      if #value >= 2 and (quote == '"' or quote == "'") and value:sub(-1) == quote then
        value = value:sub(2, -2)
      end
      return value
    end
  end
  return ""
end

local function alt_text(diagram, svg)
  local text = accessible_text(diagram)
  if text == "" then
    text = front_matter_title(diagram)
  end
  if text == "" then
    local root = svg:match("<svg%f[%s>][^>]*>") or ""
    text = DIAGRAM_TYPES[root:match('%saria%-roledescription="([^"]*)"') or ""] or "Mermaid diagram"
  end
  return text
end

function Pandoc(document)
  local diagrams = {}
  document:walk({
    CodeBlock = function(block)
      if is_diagram(block) then
        diagrams[#diagrams + 1] = block.text
      end
    end,
  })
  if #diagrams == 0 then
    return nil
  end
  local svgs, problem = render(diagrams)
  if not svgs then
    error("mermaid.lua: " .. problem, 0)
  end
  local position = 0
  return document:walk({
    CodeBlock = function(block)
      if not is_diagram(block) then
        return nil
      end
      position = position + 1
      local source = pandoc.mediabag.make_data_uri("image/svg+xml", svgs[position])
      local alt = alt_text(diagrams[position], svgs[position])
      return pandoc.Para({ pandoc.Image(alt, source, "", pandoc.Attr(block.identifier, { IMAGE_CLASS })) })
    end,
  })
end
