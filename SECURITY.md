# Security policy

The latest release gets security fixes. Earlier releases don't.

To report a vulnerability, use
[Report a vulnerability](https://github.com/patrick-5546/md-doc-converter/security/advisories/new)
on the repository's Security tab, not a public issue. Say which version and
command you ran, and attach a small made-up file that shows the problem, not a
real document.

A document that makes a command do more than convert or render it is a
vulnerability, such as one that:

- makes a command read, write or delete a file that it shouldn't, or run a
  program;
- makes a command use the network without `--download-images`;
- puts a script that runs into the HTML;
- uses up the computer's memory or disk with a small file.

Report a vulnerability in Pandoc, Chrome, Mermaid or another program that
md-doc-converter runs to its own project, unless md-doc-converter makes it
possible.
