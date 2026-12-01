-- Give every column the default width, so that columns size to their content: Pandoc gives
-- a pipe table widths from its separator line when a line of it is longer than 72 characters.
function Table(tbl)
  for i, colspec in ipairs(tbl.colspecs) do
    colspec[2] = nil  -- remove width (ColWidth -> ColWidthDefault)
  end
  return tbl
end
