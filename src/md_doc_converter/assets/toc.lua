-- Add a table of contents, with --toc: a list of links to the headings, as Pandoc writes it.
--
-- Pandoc's own is above everything but the title that --title gives. Without one, a level-1
-- heading that opens the document, and is its only one, is the title: the list goes below it and
-- leaves it out.

function Pandoc(document)
  local blocks = document.blocks
  local start = 1
  if not document.meta.title then
    local titles = blocks:filter(function(block)
      return block.t == "Header" and block.level == 1
    end)
    if #titles == 1 and titles[1] == blocks[1] then
      start = 2
    end
  end
  local listed = pandoc.Blocks({ table.unpack(blocks, start) })
  local contents = pandoc.structure.table_of_contents(listed, PANDOC_WRITER_OPTIONS)
  if #contents.content == 0 then
    return nil
  end
  blocks:insert(start, pandoc.RawBlock("html", '<nav id="TOC" role="doc-toc">'))
  blocks:insert(start + 1, contents)
  blocks:insert(start + 2, pandoc.RawBlock("html", "</nav>"))
  return document
end
