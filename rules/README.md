# Project ast-grep rules

`sgconfig.yml` loads every `*.yml` rule in this directory; `ast-grep scan` runs them in CI. wizard puts its Stack rules
here on `wizard init`; add your own next to them. Keep this file: Git does not keep an empty directory, and
`ast-grep scan` fails when `rules/` is missing.
