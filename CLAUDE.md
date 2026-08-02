# CLAUDE.md

Read `AGENTS.md` in this folder first — it carries the laws, the commands and the playbooks, and
it applies to you unchanged.

Two things it does not say, because they only matter to somebody changing the tool rather than
running it:

- **`week.py` is one file on purpose, and it stays one file.** It carries its own reader, differ
  and HTML renderer, and spells out its own vocabulary — the status set, the field names, the
  manual printed on the form — instead of reading them from anywhere. Do not split it into a
  package, do not add a config file, do not factor the grammar out. It has to keep working when it
  is the only thing somebody copied onto another machine, which is the whole reason this folder
  exists in the form it does.
- **Verify by running, including the ugly cases.** Not by reasoning about them. The standard set:
  a week file nobody filled in, a field written `Status:` or `- next :`, a file an editor re-saved
  with a BOM and CRLF, a bullet list inside `did`, two identical weeks in a row, a file that will
  not decode, two files claiming the same week, a task that vanished without an outcome, a
  duplicate id, a task with no id, a week nobody reported at all in the middle of a history,
  `2026-W53` against `2025-W53`, and the same render under a different locale and timezone. Never
  fix a finding by weakening what you expected — check whether the tool or the expectation is
  wrong, and if it is the expectation, make it stricter, not looser. Anything you have not run, do
  not call done.
