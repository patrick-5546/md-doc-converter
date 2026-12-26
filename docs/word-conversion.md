# Word conversion

```sh
md-doc-converter docx-to-md docs/spec.docx                     # docs/spec.md, docs/.images/spec/
md-doc-converter docx-to-md docs/spec.docx -o wiki/review.md   # wiki/review.md, wiki/.images/review/
md-doc-converter docx-to-md docs -o wiki                       # the same for each document in docs/
```

`docx-to-md` writes the Markdown, as GitHub Flavored Markdown, beside the Word
document, or to the `-o` file, and the document's images to `.images/<name>/`
beside the Markdown. The image folder and file names use Unicode NFC to match
the names Git records on macOS. It needs Pandoc, and LibreOffice and Poppler for
EMF and WMF drawings and some SVG images; see
[Requirements](../README.md#requirements). This guide explains the options that
need more than a line.

Given a folder, it converts every `.docx` file in it and its subfolders, as the
Excel and CSV commands do; see [Folders](excel-and-csv.md#folders). Each
document gets its own report, and the exit status is 1 if any of them fails.

## What the Markdown holds

The Markdown shows the document as Word shows it with every tracked change
accepted. The sections below list where it differs; "(reported)" marks what
[the report](#the-report) names.

For example, a short document with a Title paragraph, a cross-reference to a
bookmarked paragraph, text in a monospace font, a captioned figure, and a table
with a numbered list in a cell becomes:

```markdown
# Cache Controller

## Overview

The controller starts after [the reset step](#reset).

## Setup

#### Reset

Hold the reset for two cycles.

Then set `ctrl_reg[3:0]` to idle.

![Block diagram](.images/Example/image1.png)

Figure 1: Block diagram

| Field | Values |
| --- | --- |
| MODE | 1. Off<br>2. On<br>Takes effect after a reset. |
```

The Title paragraph is the only `#` heading, and the other headings moved down
a level; `Reset`, a level 3 heading in a level 1 section, keeps its level, and
the report names it. The cross-reference leads to the section that holds its
bookmark, and the figure, which has no alt text in Word, takes its caption's
title.

### Headings

- Word's heading levels 1 to 6 stay headings; levels 7 to 9 become paragraphs
  (reported).
- Word's heading numbers, such as 2.1, are not kept (reported).
- A paragraph in Word's Title style before the first heading becomes the only
  `#` heading, and every other heading moves down a level. A Heading 6 then
  becomes a paragraph (reported).
- A heading that skips a level, such as a Heading 3 right after a Heading 1,
  keeps its level (reported).
- A line break in a heading becomes a space (reported).
- A heading with no text is omitted (reported).
- A paragraph that has an outline level and Word's numbering is a heading when
  its style gives it both, as a numbered heading style does, and otherwise a
  numbered list item (reported).
- With `--qualify-duplicate-headings`, a repeated heading also names the
  headings of the sections that hold it: two `## Overview` headings under
  `# Block A` and `# Block B` become `## Block A - Overview` and
  `## Block B - Overview`. The title, which holds every heading, is not named.

### Lists

- Bullets become `-`, and numbered items keep Word's numbers; a lettered or
  Roman level is numbered with digits, the only numbering Markdown has.
- An empty bullet is omitted, and so is an empty numbered item at the start or
  end of its list.
- A list paragraph that shows no number or bullet, which Word uses to indent
  text, is a plain paragraph, inside the item before it.
- A table or paragraph between two items stays in the list when Word indents it
  into an item, and otherwise ends the list. If the item after it is nested, it
  is then at the new list's top level (reported).

### Tables

- Tables become Markdown tables, with Word's first row as the header.
- A table that Markdown cannot hold, such as one with merged cells, a nested
  table, or a heading or nested list in a cell, becomes minimal HTML
  (reported).
- In a cell, line breaks, paragraphs and a one-level list become lines
  separated by `<br>`; in the header, they become spaces, unless the table has
  only that row.
- Rows that show nothing are omitted, except the first after the header, such
  as a template's row to fill in.
- A table that shows nothing is omitted (reported).
- Column widths, colors, borders and cell alignment are not kept.

### Code

- Text in a monospace font, such as Consolas, becomes code: whole paragraphs of
  it, or a one-cell table of them, a fenced `text` block, and shorter runs
  inline code. Text in the document's normal font, which its Normal style sets,
  does not, even if that font is monospace.
- A note reference stays between inline code spans rather than inside a code
  block.
- Curly quotes and dashes in code become ASCII.

### Formatting

- Bold, italic and strikethrough stay Markdown, or become `<strong>`, `<em>`
  and `<del>` where Markdown would not read them, as in `**Note:**next`.
- Underline, subscript, superscript and highlight become `<u>`, `<sub>`,
  `<sup>` and `<mark>`; underline in links, headings and code is not kept.
- A phonetic guide, such as furigana, becomes HTML ruby, shown above its text,
  or in parentheses after it in code.
- Paragraphs in Word's quote styles become block quotes.
- A line break becomes a Markdown hard line break, a backslash at the end of
  the line; two in a row start a new paragraph.
- Text that Markdown would read as markup, such as `<speeds>`, a backtick, a
  leading `#` or a line of `---`, stays text. A backslash escapes only what
  Markdown would read, as in `\<speeds>`, so `bits [3:0]`, `a -> b` and
  `x <= 4` stay as typed. Only GitHub still shows an emoji code such as
  `:smile:` as an emoji.

### Links

- Links keep their targets, and a ScreenTip becomes the link's title.
- A link with neither an address nor a bookmark keeps its text without a link.
- A link to another local file or folder, by its path or a `file:` address,
  leads to it from the Markdown's folder; one to a file or folder that does not
  exist stays as Word wrote it (reported). One that no relative path leads to,
  such as on another drive, names its absolute path, which works only on this
  computer (reported).
- On Windows, a link to a file on another computer's share stays as Word wrote
  it, unchecked (reported).
- A link to a Word bookmark, such as a cross-reference, leads to the heading
  the bookmark marks, or else to the section that holds it (reported).
- For a bookmark in a footnote or endnote, that section is the one containing
  the note reference.
- A table-of-contents entry or cross-reference whose bookmark starts before
  the paragraph it marks, as when text was typed at the start of a heading,
  leads where the bookmark starts, as in Word (reported). Update the table of
  contents, and insert the cross-reference again, in Word.
- A web or e-mail address typed as text becomes a link.

### Fields

- Fields keep the text Word shows, such as caption numbers; a check box shows
  ☐ or ☒, and page numbers stay text.
- A table of contents, or of figures, keeps each entry's link, number and
  title, but not its page number.
- Word shows a field's text as of its last update, so update the fields before
  converting, as [Updating the fields in Word](#updating-the-fields-in-word)
  describes.
- A caption number that shows nothing until then, as in
  `Figure 3-: Clock tree`, stays so (reported).
- A cross-reference to a paragraph number that shows 0, as Word shows one to a
  paragraph without a number, stays so (reported).

### Footnotes and endnotes

- Footnotes and endnotes become footnotes, `[^1]`, numbered in order and
  defined at the end of the Markdown.
- A note that a table which stays HTML refers to is a footnote too, except
  where Markdown cannot hold the paragraph that refers to it, such as a heading:
  there, the reference is a letter, and the note follows the table (reported).
- GitHub, GitLab and `md-to-html` show them. Azure DevOps Wiki needs
  [`--target azure-devops`](#azure-devops-wiki), and VS Code's Markdown preview
  the [Markdown Footnotes](https://marketplace.visualstudio.com/items?itemName=bierner.markdown-footnotes)
  extension.

### Equations

- Equations are TeX: `` $`x`$ `` inline and a ```` ```math ```` block on their
  own line, as GitHub writes them.
- With `--math dollars`, they are `$x$` and `$$x$$`, for renderers that read
  only those.
- A typed dollar sign that GitHub would read as the start of an equation, though
  it is escaped, is written as `<span>&#36;</span>`, which shows as `$`. A
  paragraph that starts and ends with `$$` stays an equation on GitHub.

### Text boxes

- The text of a text box follows the paragraph that holds it.
- A drawing of shapes and text boxes, such as a block diagram drawn in Word,
  keeps only its labels, after its paragraph (reported).

### Images

- Images keep their place, but not Word's display size.
- An image's alt text is the one that its author wrote in Word, or else the
  title of its figure caption; without either, it is empty (reported). The
  caption also replaces a file name, and a description that Word generated in
  English.
- EMF and WMF drawings, which Word keeps for drawings pasted from Visio and
  other programs, become SVG cropped to the drawing. Their text is drawn as
  shapes, with an invisible copy that a search of a PDF of the page finds.
- A drawing whose SVG would be far larger than the drawing, or over 5 MB,
  which Azure DevOps Wiki does not show, becomes a PNG, whose text is not
  searchable (reported).
- With LibreOffice before 7.4, a drawing keeps the whole page around it
  (reported).
- An SVG image that could run a script, such as a draw.io diagram with HTML
  labels, is replaced by the PNG copy that Word keeps with it. One without a
  copy is drawn as a PNG, in which its text may be cut short (reported), or left
  out if it cannot be drawn (reported).
- A picture whose file is not an image, such as a web page, is left out
  (reported).

### Spaces and symbols

- No-break and other Unicode spaces become plain spaces, except those that
  indent a line, which stay no-break spaces so that the indent shows.
- Zero-width spaces are dropped, and so are the left-to-right marks that Word
  puts in cross-references, unless the document has right-to-left text.
- An arrow in a symbol font, such as Wingdings, becomes the arrow that every
  font has, such as → or ↖, by its direction.
- A no-break hyphen, as in Word's caption numbers, becomes a hyphen, which a
  search for `Table 2-1` finds.

## What is left out

- Comments, tracked-change history, hidden text, headers and footers, and the
  page layout.
- What a field shows when its code names no field, as when the code is empty
  or holds only switches: Word does not show it either. A result that spans
  paragraphs, or that a hyperlink splits, stays, and the report names it, so
  that the field can be deleted in Word.
- Images linked from outside the document, and drawings without a picture, such
  as charts, SmartArt and shapes; the report names each.
- A file imported into the document, such as HTML or RTF, which Word merges
  into it only when it saves it; the report names each, so that the document
  can be saved in Word first.

## The report

Each item that could not be carried over as Word shows it gets a
`docx-to-md: warning:` line, which names it and where it is; see
[Messages](../README.md#messages) for which are shown. A summary then counts
every kind of warning in two parts: what to check in Word, which the
document's author can fix, and what is expected in Markdown, which shows it
differently. An excerpt:

```text
docx-to-md: converting spec.docx
docx-to-md: warning: images: SmartArt at paragraph 87: no embedded image; omitted
docx-to-md: warning: links: link to missing Word bookmark '_Ref1234'; kept as plain text
docx-to-md: warning: Table 4 remains HTML: merged cells
docx-to-md: warning: Table 9 remains HTML: merged cells
docx-to-md: warning: Table 12 remains HTML: merged cells
docx-to-md: to check in Word:
  1  SmartArt: no embedded image; omitted
  1  link to a missing Word bookmark; kept as plain text
docx-to-md: expected in Markdown:
  5  table kept as HTML: merged cells
docx-to-md: --verbose shows every warning
converted spec.docx -> spec.md: 25 tables, 16 image references, 40 Word bookmarks
```

The summary quotes nothing from the document: to report a problem without
sharing the document, share the summary, not the warnings, which can quote it.

`--verbose` also shows the details that worked out, such as an image published
under another name because its own was taken, and the status of each transform,
such as `fields` or `tables`: `applied`, `partial`, `not applied`, `not needed`
or `not requested`. An element that a transform cannot handle stays as Pandoc
reads it.

With `--verbose`, the report ends with the time that the conversion took, in
all and in each phase, and in each program that it ran, such as Pandoc or
LibreOffice.

`docx-to-md` exits with status 0 when it converts the document; 1 when it
refuses the document, Pandoc cannot read it, a path is invalid, an earlier
output needs `--replace-generated`, or the output cannot be written; and 2 when
an option is invalid.

## Converting again

An earlier conversion's output is replaced only with permission: a Markdown
file at the default output needs `-o` naming it or `--replace-generated`, and a
nonempty images folder always needs `--replace-generated`. For a folder of
documents, so does each file in the `-o` folder, and nothing is converted while
one is in the way. A document without images gets no images folder, and
converting it again removes an earlier one.

Every output is prepared and checked before any is replaced. If replacing one
fails, the earlier outputs are restored; if that fails too, the message names
the backups to recover them from. Run one conversion at a time for the same
output.

## Azure DevOps Wiki

```sh
md-doc-converter docx-to-md docs/spec.docx --target azure-devops
```

`--target azure-devops` writes the Markdown for Azure DevOps Wiki instead of
GitHub:

- Links to headings use the wiki's heading IDs, such as `#what's-new%3F` for
  "What's new?". The first digit of an ID that starts with a number is encoded,
  as in `#%32026-plans` for "2026 plans", or the wiki would link `#2026` to a
  work item.
- Equations are written as with `--math dollars`, unless `--math` says
  otherwise. The wiki draws them with an old version of KaTeX, so one with a
  brace, an arrow or a wide hat over it, for example, or with a character
  outside ASCII shows as its TeX (reported).
- Footnotes and endnotes, which the wiki has no Markdown for, become superscript
  numbers, with each note's text after its number at the end of the page.
- Phonetic guides are in parentheses after their text, since the wiki shows the
  tags of HTML ruby.

The wiki gives repeated headings one ID, so a link to a later one cannot work
(reported). `--qualify-duplicate-headings` makes the headings differ.

`md-to-html` and `md-to-pdf` follow GitHub, so for them, convert without
`--target`.

## Refused documents

A document encrypted with a password or by rights management, one in the Word
97-2003 format (`.doc`), and one whose contents expand to more than 1,024 MiB
are refused before conversion; a crafted file can expand to far more than its
own size. Convert an unencrypted `.docx` copy.

## Updating the fields in Word

To update every field before converting, such as caption numbers,
cross-references, and tables of contents or of figures:

1. In Word for Windows or Mac, not Word for the web, select the whole document
   with Ctrl+A (Cmd+A on a Mac), then press F9, or Fn+F9 where F9 is a media
   key. For each table of contents or of figures, choose **Update entire
   table**.

2. That updates the fields of the body, not those in headers, footers, notes,
   or text boxes. To update them all, or where the keys do nothing, run this
   macro from Normal.dotm, the template that Word keeps your macros in: a
   `.docx` cannot hold a macro, and Word asks to save it as a macro-enabled
   document if one is added to it. Press Alt+F11, select **Normal** in the
   project list, choose **Insert** > **Module**, and paste the macro; then, in
   the document, press Alt+F8 and run it.

   ```vb
   Sub UpdateAllFields()
       Dim story As Range
       For Each story In ActiveDocument.StoryRanges
           Do Until story Is Nothing
               story.Fields.Update
               Set story = story.NextStoryRange
           Loop
       Next
       ' The tables last, so that they list the updated captions and headings.
       Dim contents As TableOfContents
       For Each contents In ActiveDocument.TablesOfContents
           contents.Update
       Next
       Dim figures As TableOfFigures
       For Each figures In ActiveDocument.TablesOfFigures
           figures.Update
       Next
   End Sub
   ```

3. Save the document, and convert it.

## After converting

Read the warnings and the summary, then check the Markdown's tables, code
blocks, links and images. It is usually easiest to correct problems in the Word
document and convert again.
