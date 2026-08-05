# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Read `AGENTS.md` in this folder first — it carries the laws, the commands and the playbooks, and
it applies to you unchanged. Everything below is what it does not say, because it only matters to
somebody changing the tool rather than running it.

## Layout

- `week.py` — the whole tool. Standard-library Python, no dependencies, no network.
- `weeks/` — the input: one Markdown file per week, `<who>-<ISO week>.md`. Never edit, rename or
  delete anything in it (law 7).
- `<who>-weekly.html` — the output, rebuilt from scratch on every run and gitignored
  (`*-weekly.html`). It stays in the repo root because `week.py` writes it there and `week.py` is
  not to be modified for layout reasons.
- `prompts/` — the prompts that specify this tool for a code-generation model (`seed-prompts.md`
  is the spec as nineteen prompts, `one-shot-prompt.md` as a single paste, `one-shot-ui-prompt.md`
  the look alone). They are documentation of intent, not configuration; the tool reads nothing
  from them.

## Commands

```
python3 week.py <who>                         # rebuild <who>-weekly.html from weeks/
python3 week.py --new-week <who> [2026-W32]   # this week's form (refuses to overwrite)
python3 week.py --new-week <who> --sample     # a first week, filled with an example
python3 week.py --dump <file>                 # show what is inside a week file, and stop
```

There is no build, no lint step and no test suite — verification is running the tool against the
ugly cases (see below). The determinism self-check from `AGENTS.md` applies to every change: run
the render twice and `cmp` the two files.

## Architecture of `week.py`

One file, ~1800 lines, ordered as a pipeline; the section banners (`# ── ... ──`) mark the stages:

1. **Vocabulary and grammar constants** (top of file) — the closed status set, the field names,
   the manual (`>` lines) printed on a new form, and the sample week. Spelled out here rather than
   read from anywhere, so the tool can describe its own form.
2. **`parse_week`** — reads one Markdown file into a `Week` of `Task`s and `Ask`s (the question
   ledger). Four line shapes only: `#` title, `## domain`, `### [id] task`, `- key: value` with
   two-space-indented continuations. Anything it cannot read is carried as an `Item` (a reported
   finding), never repaired.
3. **`discover`** — finds `weeks/<who>-*.md`, keyed by the ISO week in the FILENAME (a title that
   disagrees is reported and the filename wins).
4. **`diff_pair` / `_ask_changes`** — the heart: every difference between two consecutive weeks
   as a `Change` sentence. Task identity is the `[T7]` id and nothing else — no title-similarity
   matching. Missing weeks between two files are named, not skipped.
5. **Renderer** (bottom half) — writes the six-tab self-contained HTML page plus the plain-text
   block. Deterministic: no "now", no randomness; ages count calendar weeks from the ISO dates.

`week.py` is one file **on purpose, and it stays one file**. Do not split it into a package, do
not add a config file, do not factor the grammar out. It has to keep working when it is the only
thing somebody copied onto another machine, which is the whole reason this folder exists in the
form it does.

## Verify by running, including the ugly cases

Not by reasoning about them. The standard set: a week file nobody filled in, a field written
`Status:` or `- next :`, a file an editor re-saved with a BOM and CRLF, a bullet list inside
`did`, two identical weeks in a row, a file that will not decode, two files claiming the same
week, a task that vanished without an outcome, a duplicate id, a task with no id, a week nobody
reported at all in the middle of a history, `2026-W53` against `2025-W53`, and the same render
under a different locale and timezone. Never fix a finding by weakening what you expected — check
whether the tool or the expectation is wrong, and if it is the expectation, make it stricter, not
looser. Anything you have not run, do not call done.
