# One prompt for the look, applied to a tool that already works

Use this **after** the tool is built and its output is correct. It changes nothing about what the
page says, only how it says it.

Why it needs to be its own prompt: "make it look good" is not an instruction, and a model given
that will reach for the things it has seen most, which is a dashboard — cards with rounded corners,
drop shadows, four accent colours, a coloured number for every figure, an emoji in front of every
heading. That is the wrong genre. This is a document somebody prints and hands to their manager.

The prompt below is not a mood. It is a list of decisions with numbers in them, because numbers are
the only part of a design brief a model can actually execute.

**One warning before you paste it.** A model asked to redesign a page will rewrite the wording while
it is in there, and a reworded sentence in this tool is a changed fact. The prompt forbids it
explicitly. Check it anyway: `git diff` should show CSS and tags, and no English.

---

## The prompt

```
The tool works and what it says is correct. Do not change any of that. This is a pass over the look
of the page and nothing else.

## What you may and may not touch

You may change CSS, class names, and the tags that carry layout. You may not change the reader, the
diff engine, the counting, the commands, or the WORDING of one single sentence. If you believe a
sentence is wrong, say so in your report and leave it exactly as it is. When you are finished, the
same week files must still produce byte-identical output on two runs, and every case the tool
already reports must still be reported in the same words.

## The one idea everything follows from

This is a printed engineering document that happens to open in a browser. It is not a dashboard.
Somebody reads it on a Friday afternoon, prints it, and puts it in front of another engineer. Every
decision below comes from that, and when something is not specified, decide it the way a document
would rather than the way a dashboard would.

## The frame

One centred wrapper, max-width 1500px, padding 0 26px, and everything on the page lives inside it.

A solid accent bar 10px tall across the very top of the document, above everything. Under it the
header, closed by a 3px accent bottom border. In the header, on the left: an eyebrow line, then the
title, then one sentence of prose at max-width 80ch saying what the page is. On the right,
right-aligned and small: the dates the newest week covers, how many weeks were read, and where the
page was rebuilt from.

The eyebrow is 14.5px, weight 750, uppercase, letter-spacing .16em, in the accent colour. The title
is clamp(32px, 4.2vw, 50px), and the part of it that is data rather than a name is set in the muted
ink at weight 500 so the two are told apart without a second colour.

## Type

Body: 400 17.5px/1.55, one system sans stack, no web fonts, nothing fetched.
Headings: line-height 1.15, weight 750, letter-spacing -.01em.
Monospace only for ids, statuses quoted inside a sentence, and file paths. Never for prose.
Prose measures around 100ch; an explanatory note under a heading may go to 110ch. Nothing wider.
Every number that a reader will compare against another number gets font-variant-numeric:
tabular-nums. That means the stat strip, every table column of figures, every age, every count.

## Colour

Warm neutrals, not blue-grey. Use exactly this set and add nothing to it:

  accent        #c8102e     accent ink #a30d24     accent wash #fdeef1
  ink           #17161b     ink-2      #2b2a28     ink-3       #57544e
  paper         #ffffff     paper-2    #faf8f6     paper-3     #f4f1ed
  line          #e3ded7     line-2     #cdc6bc

The accent is used for four things and nothing else: the bar at the top, the border closing the
header and the stat strip, the selected tab, and a figure that is bad news. Not for emphasis, not
for links inside prose, not for a heading.

Text always wears an ink colour. A coloured mark may sit beside text to carry meaning, but the text
itself never turns into the colour of its category.

Each status gets its own ink and its own pale wash of the same hue:

  next     #57544e on #f1eeea        wip      #1a5c86 on #e7f0f7
  review   #8a6100 on #fbf2d6        blocked  #b30f28 on #fdeaee
  done     #1f5c3f on #e5f2ea        dropped  #8c877d on #f1eeea

A question uses #6d5310 on #fcf3d8. A task with no status at all is drawn in #8c877d on plain paper
with a DASHED border, because a blank is a different kind of thing from a status and must not look
like one. A word that is not a status at all is drawn in the accent colour.

## Forbidden, everywhere on the page

No shadows. No gradients. No rounded corners. No icon font, no SVG icon set, no emoji anywhere. No
second accent colour. No coloured text for emphasis. No centred prose. No animation or transition
except a background change on hover. No card that floats; a group is a box with a border, and its
heading sits in a filled band at the top of that box.

## The stat strip

A CSS grid, repeat(auto-fit, minmax(180px, 1fr)), with a 2px gap over a line-coloured background so
the gaps read as hairlines rather than as space. Bounded above by a 1px line and below by the 3px
accent border.

Each cell: the figure at clamp(34px, 4vw, 52px), weight 800, line-height .95, letter-spacing
-.035em; under it the label at 15px weight 700; under that one muted line at 14.5px saying what the
figure counts. That third line is not decoration. A number with no definition beside it is the thing
this whole tool exists to avoid.

A figure that is bad news, and only such a figure, is set in the accent colour.

## Tabs

A flex row closed by a 2px bottom line. Each tab: 17.5px weight 700, padding 12px 20px, a 5px
transparent bottom border, and margin-bottom -2px so that the selected tab's border sits on top of
the row's line rather than under it. The selected tab takes the accent ink and an accent bottom
border. Hover only tints the background.

Every tab carries its own count, small and muted, inside the tab. About fifteen lines of JavaScript
switch panels; with JavaScript off every panel is visible and the page still reads.

## A group of things

A box: 2px solid line-2 border, paper background, no radius. Its heading sits in a band of paper-3
closed by a 2px bottom border, with the name on the left and its figures on the right, muted and
tabular. Items inside are separated by 1px hairlines, and the last one has none.

## A field line

Every "label: value" line on the page is one shape. The label is 13px, weight 850, uppercase,
letter-spacing .05em, in muted ink, in a fixed 82px column. The value is 16.5px in ink-2, and the
line the reader most needs takes full ink instead. A value the tool is describing rather than
quoting, such as "nothing written down for this week", is italic and muted so it can never be
mistaken for something somebody typed.

The label column is held by a hanging indent, not by a first-line indent, so the second line of a
long value stays in the column instead of sliding back under the label.

## A list of changes

An unordered list with no bullets. Each item carries a 5px left border and, at its head, a small
uppercase badge with a 2px border, both in the colour of what kind of change it is: green for
finished, accent for a task that left with no outcome, blue for a status move or an arrival, amber
for anything about a question. Everything else stays neutral. The badge is the only coloured thing
in the line.

## Tables

Border-collapse, rows separated by 1px hairlines, no vertical rules at all. The header row is a
paper-3 band, 13px, uppercase, letter-spacing .05em. Numeric columns are right-aligned, nowrap,
weight 750, tabular. A row tints on hover. Every table sits in a box that scrolls, so a wide one is
never cut off by the page.

## The timeline

The header row and the first column are both sticky while the box scrolls, so neither the week nor
the task ever leaves the screen. The header is a solid accent band in white type, 13px uppercase.

Cells are centred, 12.5px, weight 800, and carry the status as a WORD. A week nobody reported gets a
diagonal striped fill in the accent wash and a header cell in muted ink set italic. A week where a
task simply was not on the report gets a different, quieter diagonal fill and a single centred
middot. Those two must not look alike: one means nobody wrote a report, the other means this task
was not on a report that exists.

Any label you truncate carries a title attribute with the whole of it.

## A fold

A 2px bordered box whose summary is a paper-3 band: the week in 19px bold ink, then muted tabular
metadata after it. Opening it adds a 2px border under the summary. Nothing inside a fold is styled
differently from the same thing outside one.

## The foot of the page

A legend, separated by a 2px top rule, in a two-column shape: a label column about 11em wide in
bold ink-2, and a definition beside it in muted ink. It defines the things a reader will otherwise
guess at: a blank did, a dash in did, a blank effort, a task that went, an age in weeks, and what an
id is for. Then a footer above a 3px accent rule saying what generated the page and that editing it
by hand is pointless.

## Printing

Printing is a first-class output, not an afterthought. Hide the tabs, show every panel, open every
fold, and release every scroll box so nothing is clipped onto a page edge.

## Now measure it, and report

Render the page, then:

1. Open it and print it to PDF. Report the page count and say what still looks wrong in your own
   words.
2. Measure it in a browser at 1920, 1280, 900, 768 and 480 and report any width at which content
   is unreachable, meaning body scrollWidth exceeds documentElement scrollWidth, or an element with
   overflow hidden is wider than its own box and carries no title attribute.
3. Render twice and compare the two files byte for byte.
4. Run the tool's own checks again and confirm every case is still reported in the same words.
5. Show me the diff of any English text you changed. The correct answer is that there is none.
```

---

## What to look at when it hands the page back

Open it and ask these five, in this order:

1. **Is there a shadow, a rounded corner, or an emoji anywhere?** If yes, it reverted to the dashboard
   genre and everything else it decided is suspect too.
2. **Count the colours that are not the status set.** More than one accent means the page has stopped
   being able to say "this one matters".
3. **Look at a blank status beside a real one.** The blank must be visibly a different kind of thing
   — dashed, unfilled — not just a paler status. This is the whole three-answers rule expressed in
   pixels, and it is the first thing a design pass flattens.
4. **Narrow the window to 900px and look at a long `did`.** Text must reflow, never disappear.
5. **`git diff` and search for English.** A design pass that reworded a sentence changed a fact.
