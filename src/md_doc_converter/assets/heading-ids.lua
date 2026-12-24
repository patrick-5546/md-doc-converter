-- The headings that make up the document, each read alone, as Markdown by the reader that the
-- metadata field md-doc-converter-reader names, so that its identifier is not numbered.
function Pandoc(document)
  local reader = pandoc.utils.stringify(document.meta["md-doc-converter-reader"])
  local blocks = pandoc.Blocks({})
  for _, header in ipairs(document.blocks) do
    blocks:extend(pandoc.read(pandoc.write(pandoc.Pandoc({ header }), reader), reader).blocks)
  end
  return pandoc.Pandoc(blocks)
end
