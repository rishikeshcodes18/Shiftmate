# UI rules (unslop)

Source: the **unslop** skill by Damir Sokolovsky (@heydamir), github.com/heydamir/unslop, CC BY 4.0. Keep this
credit in the repo. It is the same plugin as our Android app.

## Setup
- Install for this project and commit `.claude/settings.json`:
  `claude plugin marketplace add heydamir/unslop` then `claude plugin install unslop@heydamir --scope project`.
  Start a new session or run `/reload-plugins`. Delete any old copy in `.claude/skills/unslop`.
- **Our Android app's tokens win.** Before building any screen, copy its colors, spacing scale, radius, type
  scale and font into `frontend/src/tokens.ts`. Use the unslop values below only where the app has none.

## How to run it on each screen
1. Render the screen and screenshot it; judge what people see, not only the code.
2. Audit against the skill's `references/signs.md`, one line per sign with where it lives.
3. Decide the size of the change: heavy slop → full process; light slop → fix only the audit list; no slop →
   say so and suggest at most three small refinements.
4. Use the direction below. Show the audit to the user and wait before editing, unless told to just do it.
5. Run the nine passes in order, each across the whole screen: spacing, color, icons, copy, type, layout,
   details, visuals, motion.
6. Run the checklist at the end of this section; render at most three times per run.
7. Report what changed per pass.

## Direction for this dashboard
- **Product:** a control tower that replays a warehouse night shift into memory architectures and scores
  their answers, for the ShiftMate team and hackathon judges.
- **Character:** exact, calm, wide awake.
- **World:** a dispatch office on a night shift, with dock lights and a wall clock.
- **Moments:** (1) the accuracy-by-stage chart in Results; (2) the shift timeline with its playhead.
- **Signature:** the shift timeline, 21:00 to 09:00 with a moving playhead, shown in the top bar and nowhere
  else.

## Pass rules
- **Spacing:** 4px grid (4, 8, 12, 16, 20, 24, 32, 40, 48, 64). Same things, same size. Space inside a group is
  smaller than between groups. Rows 32 compact / 36 default. Panel padding 16, cards 20 to 24, page edges 24 to
  32. No one-off values like `mt-[13px]`.
- **Color:** graphite neutral ramp for every surface (dark default: sidebar `#0f0f10`, page `#141415`, card
  `#19191b`, raised `#232325`; text `#ededed` / `#a1a1a6` / `#85858b`; hairlines = primary text at 8%). Three
  text roles only. One accent, amber from the dock lights, on a few percent of the screen: primary action,
  selection, the key figure. Semantic colors only for meaning: positive `#4cc38a`, negative `#e5484d`. No hue
  gradients, gradient text, glows, colored shadows or blobs. Depth from surface steps and hairlines.
- **Icons:** lucide, one size (16 or 18), stroke 1.5, colored by their text role. No emoji anywhere. Fixed
  8 to 10px gap to the label.
- **Copy:** plain, sentence case, no exclamation marks, no trailing periods on labels or buttons. Short labels
  ("Speed", "Escalations", "Accuracy"). A change says what it compares to ("+8 pts vs baseline"). No hype
  words, no greeting headline; the title names the context ("Run 20261205-0130 · Architecture A · 60×").
  Previews and empty states use real IDs and times from `data/`, never placeholders.
- **Type:** Geist for the interface, Geist Mono for timestamps, IDs, token counts and figures. Weights 400 and
  500, 600 only for rare emphasis. Sizes: meta 12/16, captions 13 to 14/20, body 14 to 15/20 to 22, card figures
  28 to 32 tabular, page title 28 to 36. Hierarchy from size and color, not weight. No uppercase tracked
  labels, no italic, no negative tracking under 16px. `tabular-nums` and one number format everywhere.
- **Layout:** real app proportions, fills the viewport, content capped around 1440 to 1600. Top bar 56 to 64
  tall. Keep the four areas from D8 in their order.
- **Details:** radius 8 to 10 for rows, inputs and buttons, 12 to 16 for cards, 14 to 20 for panels; inner
  radius = outer − padding, never below 4. Counts and meta are quiet mono text, not pills. Stat cards are a
  label, a big figure and a comparison, with no sparklines or icons. The main chart spans at least two thirds
  of the width and is 280 to 360 tall; anything beside it is a list or table, never a second chart of the same
  size. One accent per chart: the architecture being judged gets the accent, the others and baselines sit in
  neutral steps. Charts on a muted grid with muted mono labels. Table rows show header, in-use, selected and
  focused states clearly. Visible focus ring.
- **Visuals:** no generated images, blobs or decorative filler. The moments are the chart and the timeline.
- **Motion:** one easing curve `cubic-bezier(0.22, 1, 0.36, 1)`; 120 to 180ms for hover and press, 160 to 220ms
  for menus, 300 to 500ms for entrances. Transition color, background, border, opacity and transform only, never
  `transition-all` or layout properties. No `animate-pulse`/`animate-ping` except on something truly live: the
  running playhead may show a live state. A new answer row may fade and rise 6 to 12px; nothing else enters.
  Changed numbers may tween.

## Checklist (run before calling a screen done)
- [ ] Direction above is followed
- [ ] Every spacing value on the 4px scale; equal things equal
- [ ] Icons, labels and numbers each in one aligned column
- [ ] Graphite ramp, three text roles, one amber accent with 4.5:1 contrast for text on it
- [ ] No gradients, glows, colored shadows, blobs or emoji
- [ ] One icon set at one size and stroke
- [ ] Weights 400 to 600, sentence case, no italic, no negative tracking on small text
- [ ] No exclamation marks, no trailing periods on short strings, no unverified claims
- [ ] Numbers tabular and in one format
- [ ] Nested radii add up; buttons share the control radius
- [ ] One main chart, clearly the biggest thing in Results
- [ ] No looping or bouncy motion apart from the live playhead; one easing curve
- [ ] Template check: if this were another product's dashboard, would it still fit? If yes, push the timeline
      signature and the copy harder
