# Rendering Markdown to HTML and PDF

```sh
md-doc-converter md-to-html docs/spec.md   # docs/spec.html
md-doc-converter md-to-pdf docs            # docs/docs.pdf, from every page in docs/
```

`md-to-html` and `md-to-pdf` render one Markdown file, or a folder of Markdown
files. Rendering needs Node.js and the toolchain that `md-doc-converter setup`
installs; see [Requirements](../README.md#requirements). A render that is
missing one fails before it writes anything.

## Output

Each render writes one file:

| Input | Default output |
| --- | --- |
| `docs/spec.md` | `docs/spec.html` or `docs/spec.pdf` |
| `docs/` (a folder) | `docs/docs.html` or `docs/docs.pdf`, inside the folder |
| `.` | `<current folder name>.html` or `.pdf`, in the current folder |

A file input is named without its final extension; a folder input keeps its
complete name, including dots. Spaces and Unicode are preserved. `-o` selects
another file and creates its folder if needed; it must end in `.html` or
`.htm` for HTML and `.pdf` for PDF:

```sh
md-doc-converter md-to-pdf docs/spec.md -o "reviews/spec review.pdf"
```

An existing output is replaced in one step, and only after rendering succeeds:
a failed render leaves the previous file untouched. Rendering refuses an output
that is the input, the extra stylesheet, a symlink or a directory.

The source Markdown and its images are never changed. The intermediate files,
such as the prepared document and, for a PDF, the staged HTML, stay in a
private temporary directory that is removed after the render. To inspect them,
keep them in a new or empty directory; they are kept even when rendering fails:

```sh
md-doc-converter md-to-pdf docs/spec.md --keep-intermediates spec-render
```

The HTML is self-contained: it embeds its images, the GitHub Markdown
stylesheet and, for a document with math, KaTeX's stylesheet and fonts. It
opens anywhere without a network, and printing it to PDF needs none either.

A link to a local file that is not part of the output, such as a spreadsheet
or, for a file input, another page, keeps only its text, since other readers do
not have the file. A warning names each such link.

The title of the HTML, and of the PDF, is the one that
[`--title`](#title-and-table-of-contents) gives, or else the text of the level-1
heading that the document opens with, such as `# Cache controller`; without
either, it is the output's name without its extension, such as `spec`.

## Messages

Rendering warns about what it cannot show as written, such as a missing image
or a link to a heading that does not exist:

```text
md-to-html: rendering docs
md-to-html: warning: docs/notes.md:12: Duplicate note reference '1'
rendered docs -> docs/docs.html
```

`--verbose` also lists the files that a folder render reads, and the Git-ignored
ones it skips, and what preparing them changed, such as the wiki macro lines it
dropped. See [Messages](../README.md#messages) for the options that choose what
is shown.

## Folder input

A folder is collected recursively into one document. A folder laid out as an
Azure DevOps Wiki keeps the wiki's order: a `.order` file lists a folder's
entries one per line, as Markdown file names without `.md` or as subfolder
names, and unlisted entries follow, sorted by name. A `topic.md` beside a
`topic/` folder is the title page for that folder's pages and is placed with
them. Without `.order`, entries are sorted by name, except that the first
Markdown file leads when the folder has no title page. Entries whose names
begin with `.` are skipped.

Symbolic links are followed only to pages and folders inside the folder. A
link that leads outside it, or to a folder already read, is skipped with a
warning.

When the folder is inside a Git work tree, Git-ignored files are skipped,
unless Git ignores the folder itself, as it might a scratch folder of local
documents: every file in it is ignored. `--no-respect-gitignore` includes
Git-ignored files; `--respect-gitignore` skips them even in an ignored folder,
and warns when it has no effect. A folder with no Markdown to render is an
error.

## How Markdown is read

Rendering reads Markdown with Pandoc's reader for GitHub Flavored Markdown, so a
page renders as GitHub shows it. Pandoc's own syntax, such as `{#id}` after a
heading, is text. A page is also prepared, so that:

- Heading IDs are GitHub's, the same that Word conversion writes. In a folder,
  links between files lead to the right heading of the combined document, even
  among repeated headings. A link can also lead to an HTML anchor, such as
  `<a id="ref-spec"></a>`, or another HTML element's ID; a link to a heading or
  anchor that does not exist is reported.
- In a Git repository, a link or image path that starts with `/`, such as
  `/.attachments/chart.png`, is read from the repository's root, as GitHub and
  Azure DevOps project wikis read it. Outside Git, it is read from the
  computer's root.
- In a folder, a link that spells a page's path in another case, such as
  `design.MD` for `Design.md`, still leads to that page, as in Azure DevOps. It
  is reported, since GitHub does not find it.
- Each file's link references, footnotes and lists are its own: a label used in
  two files keeps each file's definition, and a list that ends one file does not
  continue into the next. A label that one file defines twice, and a footnote
  that nothing refers to, are reported.
- Azure DevOps Wiki's `[[_TOC_]]` and `[[_TOSP_]]` macro lines are dropped.
- HTML comments are left out of the HTML, as GitHub and Azure DevOps leave them
  out of their pages.

Known differences from GitHub:

- `#123`, `@name` and commit hashes are not links, since they lead somewhere
  only in a repository.
- Maps and 3D models, in `geojson`, `topojson` and `stl` code blocks, stay code.
- Bit-field notation that would define a link reference, such as `[1:0]: Mode`
  at the start of a line, stays text.

## Images and documents from elsewhere

Rendering embeds the image files that a document shows from inside its Git
repository or, outside Git, from the folder that holds the input: the file's
folder, or a folder input's parent, where its title page and Word images are.
It reads no other file and, without `--download-images`, downloads nothing that
a document names, so a document from elsewhere cannot copy your files, such as
SSH keys, into its HTML or PDF, nor tell its author when and where it was
rendered. On Windows, it looks at no file on a network share but the input's,
such as `\\server\share\chart.png`. Any other image stays a reference to the
path or URL that the page gives, with a warning: the HTML loads it from there
when it is opened, and the PDF is printed without it.

`--download-images` downloads and embeds the images that a document shows by
http(s) URL, so that the PDF shows them too. One that cannot be downloaded, or
is not an image, stays a reference, with a warning that says why. Use it only
for documents you trust: it lets a document make rendering request any URL,
including addresses inside your network.

Rendered HTML runs no script: its content security policy allows none. The PDF
is printed with JavaScript off, and the browser loads nothing but the HTML.

## Mermaid diagrams

Each `mermaid` code block becomes an image of its diagram, drawn by
[Mermaid](https://github.com/mermaid-js/mermaid) and embedded in the HTML.
Diagrams use Mermaid's defaults. A diagram can choose others in its front
matter, for example the ELK layout, `theme: classic` for the colors of earlier
Mermaid versions, or with `fontFamily`, another font that is installed:

````markdown
```mermaid
---
config:
  layout: elk
---
flowchart LR
  Request --> Response
```
````

Diagrams are shown at 75% of their natural size, and no wider than the page. A
diagram that Mermaid cannot draw stops the render with Mermaid's message and
the diagram's position, such as `Mermaid diagram 2 of 3 (flowchart LR)`. What
Mermaid leaves out, such as a setting that it doesn't know or an image from a
file, is a warning.

HTML works in labels for simple formatting, such as `<b>`, `<sub>` and `<br>`;
other tags show as written. `fa:fa-car` shows a
[Font Awesome](https://fontawesome.com/search?ic=free) icon, with `fab:` for
brands and `far:` for the regular style.

Diagrams load nothing from the network, even with `--download-images`: an image
shape whose image has a web address stops the render.

A diagram's alt text, which screen readers read and the PDF keeps, is its
accessible title and description, given with `accTitle` and `accDescr`; or else
the title in its front matter; or else its type, such as `Flowchart`:

````markdown
```mermaid
flowchart LR
  accTitle: Request path
  accDescr: A request reaches the worker through the queue.
  Client --> Queue --> Worker
```
````

`accDescr { ... }` holds a description over several lines.

## Math

TeX math between `$` signs, or between `$$` for display math, is rendered with
[KaTeX](https://katex.org/), also in HTML, such as a table's cell. GitHub's
other forms work too: `` $`...`$ `` for inline math, and a code block whose
language is `math` for display math. Math that KaTeX cannot parse is shown as
its TeX source in red, with KaTeX's message as its tooltip, rather than stopping
the render.

## Page header and footer

PDF pages show page numbers, centered at the bottom as `Page N of M`. Header and
footer text is optional and empty by default:

```sh
md-doc-converter md-to-pdf docs/spec.md --header "Design review" --footer "Draft"
```

The header appears at the top right and the footer at the bottom left, in
8-point gray text. `MD_DOC_CONVERTER_HEADER` and `MD_DOC_CONVERTER_FOOTER` set
defaults; the options override them, and an empty option, such as `--header=`,
clears a default.

The text is literal, never CSS or HTML, and is escaped safely. Quote it for the
shell, using single quotes when it contains `$` or other shell-special
characters, in bash and PowerShell alike. Headers, footers, and page numbers use
the body's sans-serif font stack; code keeps its monospace stack.

Page-margin rules affect only PDF output. The header uses the `@top-right`
margin box, the footer `@bottom-left`, and the page number `@bottom-center`.
See [margin at-rules](https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@page#margin_at-rules)
for the other boxes, and the `counter(page)` and `counter(pages)` values, which
an extra stylesheet can use.

## Title and table of contents

`--title` puts a title above the document, such as one for a folder, whose pages
keep their own headings. `--toc` adds a list of the headings, of every level,
each a link to its heading:

```sh
md-doc-converter md-to-pdf docs --title "Design guide" --toc
```

The list is below the title. Without `--title`, a level-1 heading that starts the
document is its title if it is the only one; otherwise, the list comes first.

The PDF has a bookmark for each heading with or without the list.

## Document language

The HTML and the PDF declare the document's language, which screen readers
need to read it aloud: English, `en`, unless `--lang` gives another language
tag, such as `en-GB`, `fr-CA` or `zh-Hant-TW`. `MD_DOC_CONVERTER_LANG` sets a
default, which the option overrides:

```sh
md-doc-converter md-to-pdf docs/spec.md --lang en-GB
```

## Extra stylesheet

`--extra-css FILE` applies a stylesheet after the shared styles and the header
and footer, for additional branding or layout. It is inlined into the HTML, so
it must not contain `</style`. Files it references with `url()`, such as fonts
or a logo, are embedded: paths, absolute or relative to the stylesheet, and
URLs, which are downloaded. Keep content other than tables within the page
width: when anything is wider, Chrome shrinks every page of the PDF to fit it.
A table wider than the page is printed smaller instead, as
[Table styling](#table-styling) describes; the page size and margins that the
stylesheet's `@page` rules give count.

The shared styles provide:

- US Letter pages with one-inch margins; `@page { size: A4; }` makes them A4;
- page numbering and the optional header and footer text;
- headings kept on the page of the text they introduce;
- headings printed whole on the page that they start, and with the spaces where
  they wrap, so that PDF bookmarks show them as written;
- text and monospace font stacks of fonts that Linux, macOS and Windows have;
- image, table, code-block, and page-width overflow protection;
- table rows kept whole across pages;
- Mermaid diagram scaling;
- reusable compact and fixed-width table classes;
- the text of a closed `<details>` in the PDF.

A template or other data file in your Pandoc data folder, or in a folder that
`PANDOC_DATA_DIRS` names, does not change renders. To change their look, use
`--extra-css`.

## PDF time limit

Each browser step of a PDF render (loading the page, then printing it) may take
up to 600 seconds by default. Large folder renders on busy hosts can need more.
Set `--pdf-timeout` to a larger whole number of seconds, or to `0` to remove the
limit; `MD_DOC_CONVERTER_PDF_TIMEOUT` sets a default:

```sh
md-doc-converter md-to-pdf docs --pdf-timeout 1800
md-doc-converter md-to-pdf docs --pdf-timeout 0
```

A step that exceeds the limit fails the render with a message naming the
setting, and any previous output is left unchanged. HTML rendering does not use
the limit.

## Table styling

In a PDF, a table wider than the page, such as one whose columns hold long
identifiers that cannot wrap, is printed smaller to fit the page, down to half
its size; one still too wide then breaks its words wherever it must. The rest
of the document keeps its size.

Wrap a Markdown table in a classed `div` when it needs tighter PDF layout.
Blank lines before and after the table are required.

| Class | Effect |
| --- | --- |
| `table-sm` | 85% font size |
| `table-xs` | 75% font size |
| `table-compact` | Reduced cell padding |
| `table-fixed` | Equal-width columns |
| `table-cols` | Widths controlled by `--col1` through `--col6` |

Classes can be combined. For wide tables, start with `table-sm table-compact`
for about five or six columns and `table-xs table-compact` for seven or more.
Add `table-fixed` for equal-width columns, or use `table-cols` to size
individual columns.

Example:

```markdown
<div class="table-sm table-compact">

| Signal | Bits | Description |
| --- | --- | --- |
| example | [7:0] | Example value |

</div>
```

Explicit widths:

```markdown
<div class="table-cols" style="--col1: 20%; --col3: 60%">

| Signal | Bits | Description |
| --- | --- | --- |
| example | [7:0] | Example value |

</div>
```

Markdown tables cannot span columns. Use a raw HTML table inside the wrapper
when cells must span columns; the classes apply to it in the same way:

```markdown
<div class="table-xs table-compact">

<table>
<tr>
  <th>Manager</th>
  <th>Bit 3</th><th>Bit 2</th><th>Bit 1</th><th>Bit 0</th>
</tr>
<tr>
  <td>FOO</td>
  <td>0</td>
  <td colspan="3">some_signal[2:0]</td>
</tr>
</table>

</div>
```
