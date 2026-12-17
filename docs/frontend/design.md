# Design

Design patterns and conventions for all Open Library UI — templates, Vue components, Lit web components, and plain HTML/CSS alike. These guidelines apply whenever you're writing or modifying frontend code.

## Scope

These rules apply to every line you write or modify, in any file. Much of `static/css` predates them, so:

- **Don't match the surrounding legacy convention when it conflicts with a rule here.** The file's existing `--grey` or ungated `:hover` is not a precedent.
- **Fix the declaration you touch, not the file.** Changing a hover background? Move that value to a semantic token. Rewriting the whole rule block? Gate it to hover-capable pointers too. Leave untouched neighbors alone — whole-file migrations are their own PR.
- **`legacy.css` and `legacy-tools.css` are delete-only.** Move rules out; never edit them toward compliance in place. The exception is a mechanical token swap across the whole file (as #14298 did for weights), done as its own PR.

The principles these rules serve — and the tensions between them — are on `/developers/design/principles`, registered as `PRINCIPLES` and `TENSIONS` in `openlibrary/plugins/openlibrary/design.py`. When a rule here feels arbitrary, that page has the reason; when two rules conflict, the *Tensions* list says which wins.

## Typography

### Preventing Layout Shift

**Font weight:** Never change font weight on hover or selected states. This causes layout shift.

```css
/* Bad - causes layout shift */
.tab:hover {
  font-weight: 600;
}
.tab.selected {
  font-weight: 600;
}

/* Good - consistent weight */
.tab {
  font-weight: 500;
}
.tab.selected {
  color: var(--color-primary);
}
```

**Tabular numbers:** Use `font-variant-numeric: tabular-nums` for numbers that change dynamically (counters, prices, timers), so the text doesn't shift width as digits change.

```css
.counter {
  font-variant-numeric: tabular-nums;
}
```

### Text-style roles

`tokens/typography.css` holds every text token: the primitives (families, the size ramp, the four weights `--font-weight-regular/medium/semibold/bold`, line heights) and the roles built from them, one token per property. Apply a role's tokens **together** — setting the size from the token and hand-coding the weight or tracking is how six copies of "overline" drifted apart. Never write a bare weight or font size (`bold`, `600`, `14px`, `0.9rem`); take it from a role, or from a weight or size primitive where no role fits. When a literal is genuinely right, such as an `em` size that must scale with its parent text, keep it with a comment giving the reason and a `/* stylelint-disable-next-line declaration-property-value-allowed-list */` above it. Headings take the **heading** role (h1–h3) or **subheading** (h4–h6) in `base/common.css`. The **overline** role is the small all-caps heading over a group (a popover's "Sort by", the search modal's "Top results", a scorecard label):

```css
.section-heading {
  font-size: var(--font-size-overline);
  font-weight: var(--font-weight-overline);
  letter-spacing: var(--letter-spacing-overline);
  text-transform: var(--text-transform-overline);
}
```

Headings take `--color-text-heading`, one step darker than the body's `--color-text`; size and weight still carry most of the hierarchy.

Control labels are a role of their own: `--font-family-button` with `--font-weight-button` (`--font-weight-book`, 450), on buttons, chips, segments, pagination, the toggle's button variant and the rows inside a menu panel. The sans is a light 400 at 14px and sat under the 20px icons beside it, while its 500 reads as emphasis, so controls sit half a step up from body copy. The sans is a variable font, so 450 is a real cut; a static fallback face snaps it to whichever weight it has nearest. Annotations inside a control (a toggle's count, a row's description or count) go back to `--font-weight-regular`.

### Actions wrap; passive text truncates

A button label never ellipsizes. "Присоедин…" in a 140px carousel card hides the one thing the button does, so action labels wrap instead: give the control a `min-height` (not `height`), `text-wrap: balance`, and `hyphens: auto` with `overflow-wrap: anywhere` for single long words. In a flex row, the label or the button's half of a split control needs `min-width: 0`, or a long label sets its minimum width and pushes its neighbour out of the column. Ellipsis stays for passive text — titles, author names, subject chips — where the full value is one click away.

A state with nothing to act on ("Not in Library", "Checked Out") is status text, not a disabled-looking button. That is a book-page rule: off the book page (carousel cards, search results in list or grid, lists, the reading log) every entry ends in a button, and a book that can't be read here gets one secondary "Learn More" to its page instead of a preview, a library lookup, or status text. Where status text does stand in a card it takes the button's slot: centred in `--control-height-medium`, which holds two lines at `--font-size-label-medium`, and clamped at two so the row stays one height.

### Text Wrapping

Use `text-wrap: balance` on headings for better line breaks.

```css
h1,
h2,
h3 {
  text-wrap: balance;
}
```

## Interface text

Interface text is light. Every sentence on a page is one more thing to read before acting, so text has to earn its place the same way a control does: add it when the page is unclear without it, and not otherwise.

- **No heading followed by a line that only restates it.** A "Recipes" heading over "Each recipe opens as a full page" tells the reader nothing the list below doesn't. If the content under a heading explains itself, the heading stands alone; if the heading adds nothing either, drop both.
- **No intro paragraph that sets a mood.** Text that describes the page, welcomes the reader or adds colour is removed, not shortened. Keep an intro only when it says what the reader can do here and that isn't already plain from the page.
- **A link or a label is often the whole content.** A list of destinations is a list of links; a description under each one is needed only when the names alone can't be told apart.
- **Help text answers a question the reader will actually have**: the expected format, a limit, what happens next. A field whose label is enough gets no help.

The test for any line: remove it and ask whether someone would get stuck or choose wrongly. If not, leave it out.

## Visual Design

### Scroll Margins

Set `scroll-margin-top` on anchor targets so a sticky header doesn't cover them when scrolling to a fragment. Derive the offset from the header's height token, never a bare pixel value:

```css
/* page-design.css — the design page's sticky masthead */
[id] {
  scroll-margin-top: calc(var(--ds-masthead-height) + var(--spacing-inset-md));
}
```

### Breakpoints

Custom properties can't be used in `@media`, so breakpoints are hard-coded px values with the token name in a comment. The scale is in `tokens/breakpoints.css`: 375 (`mobile-s`), 425 (`mobile-m`), 450 (`mobile`), 768 (`tablet`), 960 (`desktop`).

- Write `min-width: N` for at-or-above and `max-width: N-1` for below — `767px` is the correct mirror of `768px`. Never `N+1`: `min-width: 769px` leaves a one-pixel hole at exactly 768 where neither rule applies.
- Don't introduce values off the scale. `480px`, `600px`, `800px`, `769px` and `961px` exist in the codebase; they're the migration list, not precedent.

```css
/* --width-breakpoint-tablet */
@media (min-width: 768px) { … }
@media (max-width: 767px) { … }
```

### Right-to-left

Open Library serves Arabic, Hebrew, and Persian readers, so layout must mirror under `dir="rtl"`. Use **logical properties** for anything horizontal — `margin-inline-start`, `padding-inline`, `inset-inline-end`, `text-align: start` — and they mirror for free. `left`, `right`, `margin-left`, and `text-align: left` do not, and are the bugs the playground's *Right-to-left* check (`/developers/design/playground#rtl`) exists to catch.

Glyphs that point in the reading direction (a "next" arrow, a toggle knob's travel) don't mirror on their own; flip them explicitly, scoped to the host:

```css
/* OlPagination.js — the arrow points "forward" in both directions */
:host(:dir(rtl)) .pagination-arrow ol-icon {
  transform: scaleX(-1);
}
```

Symmetric glyphs (close, search, chevron-down) stay as they are.

## Pages

A new page starts from a recipe, not from an existing page. The Cookbook at `/developers/design/cookbook` has full-page examples (a form, a detail page, a card collection, a browse page, a builder flow, and the book edit page as a worked example) built only from the components below and the page primitives in `static/css/components/`:

| File | Classes |
|---|---|
| `ol-page.css` | `.ol-page` (and `--narrow`, `--medium`), `.ol-page-header`, `.ol-section` (and `--ruled`, `--split`, `--major`), `.ol-prose`, `.ol-meta-line`, `.ol-toolbar`, `.ol-detail` |
| `ol-card.css` | `.ol-card-grid`, `.ol-card`, `.ol-aside`, `.ol-empty` |
| `ol-list.css` | `.ol-meta-list`, `.ol-item-list`, `.ol-link-columns` |
| `ol-field.css` | `.ol-form` (groups take `--rows`, `--split`; `.ol-form__actions--sticky` for a form longer than the window), `.ol-field` (and `--switch`, `--wide`), `.ol-input`, `.ol-combobox` |

Import `ol-page.css` first and the two webfonts before it; `static/css/page-cookbook.css` is the reference bundle. Find the closest recipe, copy its structure, and keep these rules. They are what keeps a page calm, and they are the same text the Cookbook shows, sourced from `PAGE_RULES` in `openlibrary/plugins/openlibrary/design.py`:

- **Two families, each with one job.** Literata (`--font-family-title`) sets the page title, and a book's title where the book is the subject. Schibsted Grotesk sets everything else, section headings included.
- **Two weights.** `--font-weight-regular` for copy, `--font-weight-medium` for titles and labels. Controls bring their own label weight. To make something stand out more, change its size, ink or position, not its weight. A form is the one exception: a field label and the group name are `--font-weight-semibold`, because the help under a label and the value typed below it are the same size and need telling apart.
- **Three inks.** `--color-text` for what the page is about, `--color-text-secondary` for what describes it, `--color-text-muted` for what could be removed. Blue is for links and the one primary action. In a row, link the title and leave its facts plain.
- **Big steps at the top, one size below.** The title is 24px (`headline-small`), or 32px (`headline-large`, `.ol-detail__title`) when the page is about one thing. The few sections a page is about take a 22px heading (`title-large`, `.ol-section--major`); the lede under a page title is 16px. Everything else is 14px (`body-medium`): running prose, every label, fact and control, and the heading of a split section, so the details stay quiet; 12px (`body-small`) is for small print. Hierarchy comes from the distance between the top sizes, not from variety among the small ones. In a form the small print is the help text, errors, option descriptions and the "Optional" tag, so the label is the only full-size line above its control.
- **One gap inside, one margin between.** Sections take the same bottom margin all the way down the page (`--spacing-section-gap`, 32px), or a rule with `--spacing-xl` (20px) either side of it (`.ol-section--ruled`). `gap` is for related items inside a section, and stays close: 4, 8 or 12px.
- **One surface.** The page is `--color-surface`. Forms and detail pages have no boxes: sections are separated by `--border-divider` and repeated rows by the lighter `--color-border-extra-subtle`. A card is `--border-card`, with no shadow and no tint, and is for a grid of separate things that are each a link. `--color-surface-sunken` is for an empty state or a single aside.
- **Dense, then calm.** Show a lot, quietly. Controls are `--control-height-medium` (32px), rows are one line where they can be, and in a form the label and help sit above the control, a short menu or a button included, so every control starts on the fields' left edge and none sits across the column from its label. A switch leads its row as a radio does, with its label and help beside it (`.ol-field--switch`). Settings-only groups can still use `.ol-form__group--rows` with `.ol-field--split`. On a page of rows, section headings move to a left column so every section's rows start on one line (`.ol-section--split`, `.ol-form__group--split`, on an `.ol-page--medium`); covers and prose stay stacked. Calm comes from alignment, not empty space.
- **One primary action per view.** A page header puts it on the right; a page form puts it first on the left (see [below](#primary-action-goes-right-in-a-dialog-left-in-a-page-form)).

When a page needs something no recipe has, add it to a recipe first, so the next page finds it there.

## Components

Before writing new markup or CSS, check whether an existing component already does the job. Every row is documented with live examples and a generated API table at `/developers/design`; the *Avoid* column is the same text the design page shows, sourced from `COMPONENTS` in `openlibrary/plugins/openlibrary/design.py` — change it there and here together.

| Component | Tag | Use it for | Avoid |
|---|---|---|---|
| Button | `ol-button` | One-shot actions, including form submit/reset | For a state that stays on or off, use Toggle. For a filter that can be removed, use Chip. |
| Toggle | `ol-toggle` | A setting that is on or off | For picking one of several options use Segmented Control. |
| Segmented Control | `ol-segmented-control` | Pick one of a few options, shown side by side | More than about four options belong in a Select Popover. |
| Chip | `ol-chip` | A selectable or removable filter | A chip is a removable or selectable filter. A one-shot action is a Button. |
| Chip Group | `ol-chip-group` | Wrapping layout for a set of Chips | Only for laying out Chips; don't wrap other controls in it. |
| Pagination | `ol-pagination` | Navigate numbered pages of results | For an open-ended feed, load more in place instead of paging. |
| Tooltip | `ol-tooltip` | A short hint on hover or focus | Never put essential information or interactive content in a tooltip. |
| Popover | `ol-popover` | An anchored panel with custom content | Use the composed variants (Select, Options, Menu) before a bare Popover; reserve it for custom panel content. |
| Select Popover | `ol-select-popover` | Pick several values from a list | For a single choice use Options Popover; for four or fewer choices use Segmented Control. |
| Options Popover | `ol-options-popover` | Pick one value from a list | Multiple selections belong in a Select Popover. |
| Menu Popover | `ol-menu-popover` | Pick one action from a list | A choice that is read or submitted later is a value, not an action — use Options Popover. |
| Dialog | `ol-dialog` | A centered modal interruption | For a task with its own scrolling content, use Drawer. For a passive message, use Toast or Banner. |
| Drawer | `ol-drawer` | A panel that slides in from a viewport edge: modal by default, or `modeless` as a side panel for a task done beside the page | A centered interruption is a Dialog. A panel anchored to its trigger is a Popover. |
| Lightbox | `ol-lightbox` | Enlarge one image out of its thumbnail, full-viewport | Only for looking closer at one image. Anything with text or controls is a Dialog. |
| Toast | `ol-toast` | Transient confirmation of something that just happened (`ol-toast-region` hosts them) | Anything the reader must act on belongs in a Dialog or a Banner. |
| Banner | `ol-banner` | A persistent page-level announcement | Page-level and persistent. For confirmation of an action the user just took, use Toast. |
| Message | `.ol-message` | An inline notice next to the thing it describes (CSS classes, no tag) | Inline, next to the thing it describes. For page-level notices use Banner. |
| Scorecard | `ol-scorecard` | The book-quality score (`ol-score-gauge` is its internal gauge) | Purpose-built for the book-quality score; don't repurpose it as a generic gauge. |
| Search Status | `ol-search-status` | How up to date search is: the full summary on /status, or a notice above search results when search is behind | Only for how up to date search is. For any other notice use Banner or Message. |
| Carousel | `ol-carousel` | A horizontal, page-based row of items | For fewer than about six items, lay them out in a row instead. |
| Read More | `ol-read-more` | Collapse long prose behind an expander | Only for prose. Don't hide controls or lists behind it. |
| Markdown Editor | `ol-markdown-editor` | WYSIWYG editing of a Markdown body | For a plain text field use <textarea>; this is for Markdown bodies only. |
| Icon | `ol-icon` | One icon from the Open Library set | Only for icons from the set; don't use it to embed arbitrary SVG. |
| Book Cover | `ol-book-cover` | A cover in a 2:3 slot that keeps the artwork's own proportions, with a title/author panel when there is no artwork and an `overlay` slot for a control | |
| Shelf Button | `ol-shelf-button` | Put a book on a reading-log shelf; split, icon, and outline shapes all open Shelf Actions | |
| Shelf Actions | `ol-shelf-actions` | The per-book popover: shelves, rating, add to list, check-in | |

`ol-otp-login` is also registered but is a single login flow, not a reusable component. For when to build something new versus enhance a template, see [When to Build a Component](web-components.md#when-to-build-a-component).

### Popover placement

The default `ol-popover` placement is `bottom-start`, and the panel is never narrower than what it is anchored to. A short menu under a wide button fills the button's width, and a wider panel grows to one side instead of straddling the control. Keep that default in stacked columns of controls (the book page sidebar, a result row). Reserve `bottom-center` for icon-only or very small triggers, and `bottom-end` for triggers flush against a right edge. When only part of a control opens the popover, such as a split button's caret, set `anchor` (a selector) or `anchorElement` (across a shadow boundary) to the whole control so the panel lines up under it.

### Primary action goes right in a dialog, left in a page form

Two conventions, each standard in its own context. Both are deliberate — a page form whose button order disagrees with a dialog's is not a bug.

- **Dialogs and other contained surfaces** put the primary action on the right, matching OS and web convention. `olConfirm()` renders `[Cancel] [Confirm]` into a `justify-content: flex-end` row, and the footer example on `/developers/design` follows the same order.
- **Page forms** left-align their buttons with the primary action first, so it lines up with the inputs and sits where the reader's eye already is after the last field.

GitHub, Atlassian and Adobe split the same way.

### Menu rows

Rows inside a panel — the menu, options, and select popovers, the browse popover, the hamburger drawer, the design-site nav — are one shape, and share the tokens in `tokens/control-heights.css`:

- **Height** is `--menu-row-height`, applied as `min-height` so a row with a description can grow. Keep the row's own vertical padding under it, or the padding sets the height and rows drift apart again. On hover-capable pointers the token drops to `--control-height-medium`, so a menu reads as a stack of medium controls.
- **Inset as a pill.** A row sits `--menu-row-inset` in from the panel edge and takes `--border-radius-menu-row`, so its hover fill reads as a pill inside the panel rather than a band running to the edges. It gives that inset back as `--menu-row-padding-inline`, which keeps the label at 16px from the panel. A light-DOM panel that can't put a margin on its rows (the browse popover, the drawer) puts the inset on the panel's padding instead — on all four sides, not just the sides, or the corner rows stop being concentric (see [Nested radii are computed](#nested-radii-are-computed-not-chosen)). The row padding is the same either way.
- **Rows are control labels**: `--font-weight-button` (book, 450), the same weight as the button that opened the panel. Headings keep the overline role; counts and descriptions go regular.
- **Hover and press are `--color-hover-overlay`**, so they darken whatever the panel is painted on; the press fill is what a touch reader gets in place of hover. No press-scale — see [Press feedback](#press-feedback-self-contained-controls-squeeze-rows-and-surfaces-dont).
- **The selected row takes the control-selected look on its pill:** `--color-control-selected-bg` with `--color-link` on the label and glyph, the same pair as `ol-button[selected]` and the current pagination page. Hover and press on a selected row go to `--color-control-selected-bg-hover`, deepening the tint the way the button does, never the grey overlay. The radio, checkbox, filled icon, `aria-checked` or `aria-pressed` still carries the state for assistive tech; the tint only paints it, so a row never gains a glyph, a border or a weight change for being selected: a single-choice list of links or buttons has no checkmark. A row whose indicator is always there may swap it in place, as the shelf-actions list rows turn their plus into a check, because that glyph also says what a tap does. Colour and fill only — the row is already at the control weight, and a heavier label re-measures.

The playground's *Menus and panels* check (`/developers/design/playground#menus`) pins the menu, options, select, shelf-actions and bare popovers open side by side, which is where a row height, inset, selected tint or indicator that has drifted shows up.

```css
.item {
  min-height: var(--menu-row-height);
  margin-inline: var(--menu-row-inset);
  padding-inline: var(--menu-row-padding-inline);
  border-radius: var(--border-radius-menu-row);
}
```

Inside a Lit component, compose `menuRow` from `openlibrary/components/lit/control-styles.js` rather than restating these — the menu, options and select popovers all do, and keep only their row-specific rules (a `<button>`'s UA reset, the `gap` for a radio or checkbox) locally.

## Icons

One set — sources in `static/icons/src/`, built into `static/icons/sprite.svg` — and two ways to draw from it. Pick by who renders the markup:

| Markup rendered by | Use | Why |
|---|---|---|
| The server — Templetor or Jinja templates, macros | the `icon()` macro (`openlibrary/macros/icon.html`): `icon("name", size="md", label="…")` | Sprite `<use>` — one cached request covers every icon on the page |
| Client-side JS, or anything inside a shadow root | `<ol-icon name="name" size="md" label="…">` | Inlines the glyph — sprite `<use>` is unreliable across shadow roots |

- **Never hand-inline an `<svg>` for a glyph that is in the set.** If a glyph is missing, drop a 24×24 `currentColor` SVG into `static/icons/src/<group>/` and run `make icons` — the filename becomes the icon name, and both outputs are generated, not committed.
- **Size is the `size` argument** — `sm` 16px, `md` 20px (default), `lg` 24px, from `tokens/icon-sizes.css`, which also corrects stroke width per size. Don't set width or height on the SVG.
- **`label` decides the semantics.** Omit it for decorative icons (rendered `aria-hidden`); pass it when the icon is the control's only content.
- Inside `ol-button`, pass `slot="icon-start"` or `slot="icon-end"` (the macro takes a `slot` argument) and let the button size and gap it.

## Design Tokens

Open Library uses a two-tier token system defined as CSS custom properties in `static/css/tokens/`.

### Tier 1: Primitives

Raw values with no semantic meaning — the base palette. `colors.css` defines five ramps:

- **Warm neutrals** `--neutral-50…900` — one "paper to ink" ramp (hue 41–48) that replaces the legacy grey and beige families. 50 is the lightest tint (raised warm surfaces), 800 is primary text ink. The page canvas is not on the ramp: it's `--paper`, a one-off a shade deeper and warmer than 200, so the full-bleed background stays close to the beige on openlibrary.org today.
- **Blue** `--blue-50…800` — the single brand accent. 500 is the brand blue, 600 the link blue.
- **Status ramps** `--red-*`, `--green-*`, `--amber-*` — muted tints (50/100/200) for backgrounds and borders, plus text-safe foreground steps (500/600/700).

```css
--neutral-800: hsl(41, 14%, 21%);
--blue-500: hsl(210, 82%, 40%);
--spacing-lg: 1rem;
--border-radius-lg: 12px;
```

You should rarely use primitives directly in component or template styles.

### Tier 2: Semantic Tokens

Semantic tokens reference primitives and describe purpose, not appearance.

```css
--color-text: var(--neutral-800);
--color-link: var(--blue-600);
--color-surface: var(--white);
--border-radius-card: var(--border-radius-md);
```

The radius tokens carry one extra rule, because a shape says what kind of object
it is: **12px floats** (dialog, popover, toast, tray), **8px sits in the page**
(card, banner, button, input, menu row), **4px is a small object in its own
right** (badge, tag), **2px is a printed object** (a book cover, which has an
edge of its own). Reach for the token whose tier matches the thing, not the
one whose number you like — a card at the overlay radius makes a search result
and a modal the same shape, and the page loses a distinction it was using.

The main semantic groups in `colors.css`: text (`--color-text`, `-heading`, `-secondary`, `-muted`, `-inverse`), icons (`--color-icon-muted`), surfaces (`--color-background`, `--color-surface`, `-raised`, `-sunken`, `-header`, `-inverse`), links (`--color-link`, `-hover`, `-visited`), primary action (`--color-primary`, `-hover`, `-active`, `-subtle`, `--color-on-primary`), destructive action (`--color-destructive`), borders (`--color-border`, `-muted`, `-subtle`, `-extra-subtle`, `-hover`, `-focused`, `-error`, `--color-focus-ring`), and status (`--color-{info,success,error,warning}-{fg,bg,border}`, plus `--color-{success,error,warning,neutral}-object` for status *shapes* like badges and switch tracks).

Three of these are a **decorative tier** and carry that caveat in `colors.css`: `--color-border-muted` (1.6:1 on white), `--color-border-extra-subtle` (1.11:1) and `--color-icon-muted` (2.5:1). In new code they're for dividers and inert chrome — anything a user has to *read*, or that is the sole marker of a control's edge, needs `--color-border` or darker.

The three border weights are a scale, not three names for the same job. `--color-border-subtle` (1.3:1) is the everyday divider. `--color-border-extra-subtle` is for a separator that *repeats* — the rules between rows of a result list — where the everyday weight accumulates into a grid and the list starts reading as a spreadsheet.

You will find existing control borders on `--color-border-muted`. They were migrated at their original weight so the token rollout stayed a no-op; that they sit below 3:1 is a pre-existing gap to fix deliberately, not a precedent to copy.

Selected has one look: `--color-control-selected-bg` with `--color-link` text, shared by `ol-button[selected]`, the toggle's button variant, the current pagination page, the Scorecard's active tab, the editor's pressed toolbar buttons, and the selected row in every menu panel (see [Menu rows](#menu-rows)). A grey fill for "selected" is legacy, not a second option. Every component's selected state stands beside the reference on the playground's *Selected look* check (`/developers/design/playground#selected-look`), grouped by the mechanism it actually uses; the *Surfaces and text* check beside it (`#surfaces`) paints each text token on each surface with its measured contrast.

Hover has two tokens, split by mechanism rather than by surface. `--color-hover-overlay` is a translucent overlay for flat interactive rows (popover items, menu items, list rows) — it composes over whatever surface it lands on, so a row on `--color-surface-sunken` or `-header` still darkens instead of matching its own background. `--color-control-hover` is an opaque fill for raised controls, and must stay opaque: alpha fed to `--control-surface` inverts the specular highlight.

This indirection enables visual redesigns, dark mode, and brand refreshes by changing token values in one place. Semantic tokens are the dark-mode seam: a future theme re-points them at different primitives.

`tests/unit/js/token-contrast.test.js` asserts the WCAG AA contrast matrix over these tokens (text ≥ 4.5:1 on its surfaces, non-text UI ≥ 3:1) — palette changes that break accessibility fail `npm test`.

### Deprecated aliases

The bottom of `colors.css` re-points every legacy token name (`--grey`, `--beige`, `--primary-blue`, …) at the ramps so old consumers keep working. Never use these in new code; when you modify a declaration that uses one, migrate that declaration to a semantic token (see [Scope](#scope)).

### Which tier to use

Always use semantic tokens. If one doesn't exist for your use case, create it in the appropriate token file rather than using a primitive or hardcoded value.

### Token files

| File | Contents |
|---|---|
| `static/css/tokens/colors.css` | Color primitives, semantic color tokens, deprecated legacy aliases |
| `static/css/tokens/spacing.css` | Spacing scale (inset / inline / stack) |
| `static/css/tokens/border-radius.css` | Border radius primitives and semantic tokens |
| `static/css/tokens/typography.css` | All text tokens: family, size, weight, and line-height primitives, then the text-style roles (`heading`, `subheading`, `overline`) one token per property; apply a role's tokens together |
| `static/css/tokens/motion.css` | Easing primitives and semantic motion tokens (`--ease-enter`, `--duration-base`, …) |
| `static/css/tokens/press.css` | Press-feedback scale tiers (`--press-scale-compact` / `--press-scale` / `--press-scale-wide`) |
| `static/css/tokens/borders.css` | Border and shadow tokens, plus the modal overlay scrim (`--overlay-backdrop-color` / `--overlay-backdrop-blur`) |
| `static/css/tokens/z-index.css` | Stacking primitives and semantic layers (`--z-index-sticky`, `-dropdown`, `-modal`, `-toast`, …) plus `--z-index-local-*` for layering inside an `isolation: isolate` root |
| `static/css/tokens/breakpoints.css` | Breakpoint scale — reference only, see [Breakpoints](#breakpoints) |
| `static/css/tokens/control-heights.css` | Outer heights for single-line controls, plus the menu-row height and pill inset (`--menu-row-height` / `-inset` / `-padding-inline`) |
| `static/css/tokens/icon-sizes.css` | Icon size and per-size stroke tokens |

### Tokens in Shadow DOM

CSS custom properties inherit through the shadow boundary, so design tokens work directly inside Lit component `static styles` blocks without any extra wiring.

## Overlays

### Every floating surface shares one edge

A popover panel, a dialog, a drawer, a toast, and the mobile tray are the same object — a surface floating over the page — and take the same three tokens from `tokens/borders.css`: `--border-overlay`, `--border-radius-overlay`, `--box-shadow-overlay`. The hairline border draws the edge, which is what lets the shadow stay light enough to read as depth rather than a smudge. Don't drop the border on one surface or hand-roll a heavier shadow on another; a toast with a different edge from the popover next to it reads as a third kind of thing.

### Nested radii are computed, not chosen

When a shape sits inside a rounded surface, its radius is not a taste call — it
falls out of the surface it sits in:

```
inner radius = outer radius − inset
```

Two corners look right together when their arcs share a centre. Pick the inner
radius independently and the arcs drift apart, which is what a menu row looks
like when it turns its corner early and leaves a wedge of panel showing behind
it. Apple ships this rule as an API (`ConcentricRectangle` in iOS 26); we spell
it out in the tokens instead:

| Outer | Inset | Inner | Token |
|---|---|---|---|
| `--border-radius-overlay` 12px | `--menu-row-inset` 4px | 8px | `--border-radius-menu-row` |

Two things follow. **The inset has to be equal on all four sides** — a row inset
4px at the side but 8px at the top has no single concentric radius, so a panel
that puts the gutter on its own padding uses one value, not a two-value
shorthand. And **the pair moves together**: change `--border-radius-overlay` and
`--border-radius-menu-row` has to move with it, which is why the row has its own
token rather than borrowing `--border-radius-button`. A button is a free-standing
control and keeps its radius wherever it sits; a menu row does not.

### Blur follows modality, not viewport width

An overlay dims and blurs the page behind it **if and only if it is modal** — it
traps focus, inerts the background, and the page behind genuinely cannot be
reached. The blur is not decoration; it is how "the page is inert" gets
rendered. An overlay whose page stays interactive gets no scrim and no blur: its
own border and shadow do the separating, and dimming a page you can still click
is a lie.

| Surface | Modal? | Scrim + blur |
|---|---|---|
| `ol-dialog` | yes — native `showModal()` | yes |
| `ol-drawer` | yes — `showModal()` + focus trap | yes |
| `ol-drawer[modeless]` | no — `show()`, Tab leaves, page stays live | no |
| `ol-lightbox` | yes — `showModal()` | yes — same blur, deeper dim (`--overlay-backdrop-color-image`) |
| `ol-popover` mobile tray | yes — `aria-modal`, scrim, scroll lock | yes |
| `ol-popover` desktop panel | no — Tab leaves, page stays live | no |
| `ol-tooltip` | no | no |

A modeless drawer turns into a bottom sheet under 768px and still gets no scrim:
the sheet stops short of the top, so the page above it is still in reach.

The one pair that looks like a viewport rule is `ol-popover`, whose tray blurs
and whose desktop panel doesn't. **That is not a mobile rule.** The 767px check
in `OlPopover` picks the *shape*; modality follows from the shape; blur follows
modality. Never key a blur off a breakpoint — the first modal surface on desktop
(or non-modal panel on mobile) breaks it.

Every modal surface reads the same two tokens, `--overlay-backdrop-color` and
`--overlay-backdrop-blur`. Don't hand-roll a per-component scrim value: a
hamburger drawer that dims harder than a confirm dialog reads as the more
serious interruption, which is backwards.

The one exception is keyed to what the surface *is*, not which component:
`ol-lightbox` dims with `--overlay-backdrop-color-image`. A panel sits on the
page, so its scrim stays light enough to keep the page present; an enlarged
image replaces the page, and the light scrim leaves it competing with the
picture. It keeps the shared blur. A dialog that merely contains an image is
still a panel and keeps the shared dim.

**The blur is what lets the dim stay light.** 32% black over a page of book
covers still leaves a legible, busy field competing with the panel — you can
read the titles through it. The blur destroys that detail so nothing behind
reads as content any more, which is what buys the dim the freedom to stay at
0.32 and keep the page feeling present rather than switched off. Drop the blur
and you inevitably compensate with more black.

**Declare the blur constant; animate only opacity.** Never transition a blur
radius — the layer is viewport-sized and the drawer's enter runs 400ms. Setting
`backdrop-filter` on the scrim and transitioning the scrim's `opacity` fades the
blur in with it for free, since an element's opacity carries its own
`backdrop-filter`. This is also what makes the drawer's swipe-to-dismiss work:
it drives `opacity` directly from drag progress and the blur tracks it.

Two consequences worth knowing before adding a scrim to something new:

- **`backdrop-filter` establishes a containing block**, so a blurred scrim is a
  positioning trap for any `position: fixed` descendant. Our scrims have no
  descendants (the drawer's panel is a *sibling* of its scrim, not a child) —
  keep it that way, and see [Overlays and the top
  layer](web-components.md#overlays-and-the-top-layer) for the full trap.
- **Nested modals compound**, since each scrim blurs whatever is painted below
  it. A popover tray opened from inside the drawer stacks two scrims, and the
  drawer panel is pushed back along with the page. That reads as depth rather
  than a bug — but only because the shared token is light. Don't raise it.

## Animations

### Hover state changes are instant

Don't transition the background-color, color, or border-color of a hover
state. A hover should snap in the instant the pointer arrives — easing it in
makes the control feel laggy and unresponsive, and on a fast pointer sweep the
fade is just visual noise. Transitions belong on press feedback (`transform`
on `:active`), enter/exit animations, and loading states — not on `:hover`
color changes.

```css
/* Bad - hover background eases in, feels laggy */
.button {
  background: var(--color-surface);
  transition: background-color 0.15s ease;
}
.button:hover {
  background: var(--color-control-hover);
}

/* Good - hover is instant; only the press-scale animates */
.button {
  background: var(--color-surface);
  transition: transform var(--duration-press);
}
.button:hover {
  background: var(--color-control-hover);
}
.button:active {
  transform: scale(var(--press-scale));
}
```

### Hover moves the whole control, and its direction depends on the fill

Two rules keep hover feedback coherent across our controls (`ol-button`,
`ol-toggle`, `ol-chip`, and anything built on them):

**1. The border moves with the fill.** When a control darkens (or lightens) its
fill on hover, its border must shift by the same amount. A fill that darkens
inside a static outline reads as two disconnected pieces; moving both together
reads as one solid shape. Match the magnitude — our light controls step the fill
one rung down the ramp (`--color-surface` → `--color-control-hover`) and the border
tracks it (`--color-border-subtle` → `--color-border-muted`), each a 6–9% drop in
lightness. `OLButton.js` is the reference implementation; keep these examples in
lockstep with it.

```css
/* Bad - fill darkens inside a frozen border */
.button:hover {
  background: var(--color-control-hover);
}

/* Good - border tracks the fill by the same amount */
.button:hover {
  background: var(--color-control-hover);
  border-color: var(--color-border-muted);
}
```

**2. Light fills darken; saturated/dark fills lighten.** Hover should always
shift the fill toward *more* activation, and the visible direction of that shift
depends on where the fill starts. A near-white control (secondary button,
unchecked toggle, neutral chip) darkens. A solid, saturated fill (a primary button,
with or without `tone="danger"`, or the selected chip) instead *lightens* —
darkening an already-dark fill barely registers, and lightening reads as the control coming
forward. For a saturated fill, `filter: brightness(1.1)` is the cleanest tool:
it carries the fill, the border, and any inset specular highlight together in
one declaration, so there's nothing to keep in sync.

```css
/* Light fill: darken fill + border on hover */
:host([variant="secondary"]) .control:hover {
  background-color: var(--color-control-hover);
  border-color: var(--color-border-muted);
}

/* Saturated fill: lighten the whole thing at once */
:host([variant="primary"]) .control:hover {
  filter: brightness(1.1);
}
```

Both still obey "hover is instant" above — no transition on the color/filter
change; only the `:active` press-scale animates.

### Press feedback: self-contained controls squeeze, rows and surfaces don't

Scale a control on `:active` only if it is **self-contained**: it has its own visible boundary (fill, border, or shadow) separating it from its neighbors, and pressing it completes an action. Buttons, chips, icon buttons, pagination items, and carousel arrows qualify. Menu rows and drawer items press with a fill and no squeeze — their edges touch their siblings, so a shrinking row reads as the panel moving rather than the row being pressed. Surfaces (popover, dialog, drawer, toast) are never pressed; their `scale(0.95)` is an enter animation, not press feedback.

**Pick the tier by width, not importance.** The percentage is tuned so the edge travels about 1.5px: 3% is sub-pixel on a 32px icon button and a 15px lurch on a 500px search bar.

```css
/* Square icon controls (26–40px) */
.icon-button:active { transform: scale(var(--press-scale-compact)); } /* 0.92 */

/* Text controls (60–160px) */
.button:active { transform: scale(var(--press-scale)); }              /* 0.97 */

/* Stretched controls: full-width buttons, the search bar (200px+) */
.search-bar:active { transform: scale(var(--press-scale-wide)); }     /* 0.985 */
```

A split control — `ol-shelf-button`'s split, the CTA dropper — is one fused shape, so the wrapper carries the press and `:active` reaches it from either half; a half that squeezes on its own reads as the control breaking. The wrapper stretches to its column, so it takes the wide tier, the same as `ol-button[full-width]` and the Buy trigger it sits beside on the book page.

`ol-toggle` is the one self-contained control that does not scale: the knob is its press feedback, in both variants. Press stretches the knob 2px along the track and squashes it 2px (growing toward the middle, so the outer edge stays pinned), and release springs it across on `--ease-spring`. Hover leaves the knob alone: a thumb that swells on hover was judged too playful for this UI. The knob already tells the story, and the button variant is wide enough that a container scale read as a lurch beside it.

Tokens live in `static/css/tokens/press.css`; Lit controls take the rule from `pressable` in `openlibrary/components/lit/control-styles.js` and set `--_press-scale` to pick the tier. The press transition is the one place a hover-adjacent transition is allowed — `transform` only, never color (see [Hover state changes are instant](#hover-state-changes-are-instant)).

### Motion: pick the token for what is happening, not a curve

Every duration and easing comes from `tokens/motion.css`. Choose by what the element is doing:

| What's happening | Easing | Duration |
|---|---|---|
| A surface appears (popover, dialog, banner) | `--ease-enter` | `--duration-base` (200ms); large surfaces like the drawer and toast use `--duration-slower` (400ms) |
| That surface leaves | `--ease-exit` — same curve, shorter | `--duration-fast` or `--duration-base`; `--duration-slow` (300ms) for large surfaces. Exit ≤ enter, always |
| Something already on screen moves (segmented pill, a reorder) | `--ease-move` | `--duration-base` |
| A control changes state (checked, selected, loading, focused) | `--ease-state` | `--duration-fast` (150ms), `--duration-base` for a crossfade |
| A small object springs into a pose (the browse-stacks cover fan, the toggle knob on release) — overshoots a little | `--ease-spring`; settle back with `--ease-move` | `--duration-slow` (300ms) out, `--duration-base` back; `--duration-fast` (150ms) for the toggle knob's short travel. Never on a surface |
| Press | none needed | `--duration-press` (80ms), `transform` only |
| A spinner | `linear` | `--duration-spin` (700ms) per revolution |

Never write a raw `cubic-bezier()` or a bare `200ms` in a component. If a surface needs a different curve, add a named primitive to `motion.css` and a semantic token that references it — the codebase had reached five hand-written curves and three spinner speeds before these tokens existed.

```css
/* Bad - a bespoke curve and a magic number */
.tray { transition: transform 280ms cubic-bezier(0.23, 1, 0.32, 1); }

/* Good - says what it is */
.tray { transition: transform var(--duration-slow) var(--ease-enter); }
```

### Honor `prefers-reduced-motion`

Every transition and animation gets a `prefers-reduced-motion: reduce` override that sets it to `none`. Motion is enhancement; users who asked for less get the end state immediately. Every animated Lit component does this — match them, including in `static/css`, where most animated files still don't. Looping illustrations (the design page's principle figures) are gated the same way.

```css
.panel {
  transition: transform var(--duration-base) var(--ease-enter);
}

@media (prefers-reduced-motion: reduce) {
  .panel {
    transition: none;
  }
}
```

**Never wait on `transitionend` or `animationend` unconditionally.** Under `reduce` the element has no transition, so the event never fires — a close handler waiting for the exit animation leaves a drawer stuck open with focus trapped. Read the computed duration and run the callback immediately when it is `0s`, with a timer fallback for dropped events (backgrounded tabs). `OlDrawer._afterTransition()` is the reference; `OlDialog` handles the same case for its open/close keyframes.

### Practical Tips

| Scenario | Solution |
| --- | --- |
| Icon next to a button label | Put the SVG in `ol-button`'s `icon-start` / `icon-end` slot — it's sized to the button (14/16/18px by size) and gapped automatically; don't set width/height/margin on the SVG or add a `::part(label)` gap |
| Hover on a solid/colored button | Lighten with `filter: brightness(1.1)`, not a darker color — see [above](#hover-moves-the-whole-control-and-its-direction-depends-on-the-fill) |
| Element appears from nowhere | Start from `scale(0.95)`, not `scale(0)`; time it with `--duration-base` and `--ease-enter` |
| Sequential tooltips feel slow | Skip delay/animation after first tooltip |
| Hover triggers on mobile | Use `@media (hover: hover) and (pointer: fine)` — see [Mobile](#mobile) |

## Mobile

### Prevent iOS Safari auto-zoom on input focus

iOS Safari auto-zooms the viewport when the user focuses any text-entry control with `font-size < 16px`. The page stays zoomed after the control blurs, which is jarring and breaks fixed-position layout. Fix: set `font-size: 16px` on every focusable text-entry control on mobile — this covers `<input>`, `<textarea>`, `<select>`, and `contenteditable` elements, not just `<input>`.

```css
.search-modal__input {
  /* Visually 14px-feeling input, but 16px to dodge iOS auto-zoom. */
  font-size: 16px;
}
```

If you need the control to look smaller, scale it visually rather than dropping below 16px (e.g., reduce padding, use `transform: scale()` only on non-text affordances).

This fix relies on the page declaring `<meta name="viewport" content="width=device-width, initial-scale=1">` (set site-wide in the base layout). Do **not** suppress auto-zoom with `maximum-scale=1` or `user-scalable=no` on the viewport meta — that disables pinch-zoom entirely, which is an accessibility failure for low-vision users. The 16px rule is the correct fix.

### Fullscreen on mobile is for scrolling content, not forms

`ol-dialog`'s `fullscreen-on-mobile` renders the dialog edge-to-edge at ≤767px with `height: 100dvh`. **`dvh` tracks browser chrome, not the virtual keyboard** — and the site's viewport meta (`openlibrary/templates/shell/head.html.jinja`) has no `interactive-widget=resizes-content`, so on iOS the keyboard doesn't resize the layout viewport at all. A full-height dialog therefore stays taller than the visible area while a field is focused: its footer is pinned to the bottom of a box that is now behind the keyboard, so the buttons the reader needs are unreachable. The taller-than-visible box also lets iOS pan the visual viewport and expose the page behind the dialog, which is why `ol-dialog` blurs the focused field on `touchmove` in fullscreen mode — a mitigation, not a fix.

Reach for fullscreen when the content itself scrolls and the actions are in the header or inline: a search palette, a result list, a picker. A dialog that is a label, a field, and two buttons stays compact, and the footer sits directly under the field where the keyboard can't reach it. The notes dialog (`macros/NotesModalDialog.html`) measures 372×396 at phone width against roughly 508px of keyboard-free space.

If a fullscreen dialog does contain a text field, its primary action has to be reachable without scrolling past the keyboard — put it in the header rather than a bottom footer.

### A grid column with no template grows to its widest child

A `display: grid` stack with no `grid-template-columns` gets one implicit `auto` column, and that column is as wide as its widest child's preferred width. `max-width: 100%` on the child doesn't help: during column sizing the percentage has nothing to resolve against, so it's ignored. A `width: 34rem; max-width: 100%` search field therefore makes the column 544px on a 375px phone, and every sibling (the lede, the title) overflows with it. `min-width: 0` on the grid itself doesn't fix it either; that only lets the grid shrink, not its column.

Any grid that holds a fixed- or max-content-width child declares its column:

```css
.ol-page-header__text {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
}
```

The flex version of this trap is the `min-width: 0` rule under [Actions wrap; passive text truncates](#actions-wrap-passive-text-truncates). Check any new layout at 375px wide: if text is clipped at the right edge instead of wrapping, a column or flex item has been sized by its content.

### Gate hover styles to hover-capable pointers

Touch devices fire `:hover` on tap and the style sticks until the next tap elsewhere. That makes plain `:hover` rules feel broken on phones — buttons stay highlighted, tooltips linger.

Wrap hover styles in `@media (hover: hover) and (pointer: fine)` so they only apply on devices with a precise hover-capable pointer (mouse, trackpad):

```css
.chip {
  background: var(--color-surface);
}

@media (hover: hover) and (pointer: fine) {
  .chip:hover {
    background: var(--color-control-hover);
  }
}
```

Use the same query to decide which affordance to render in markup. For example, the search modal shows a tappable close button on touch devices and an "ESC" pill on hover-capable pointers (where the keyboard is the expected dismiss path). Pick one or the other rather than showing both.

```css
.dismiss-touch { display: block; }
.dismiss-keyboard { display: none; }

@media (hover: hover) and (pointer: fine) {
  .dismiss-touch { display: none; }
  .dismiss-keyboard { display: block; }
}
```

## Enforcement

What checks each rule today. "Review" means only a human or the Copilot UI checklist (`.github/instructions/ui.instructions.md`) catches it; those are the candidates for a lint. When a rule gains a check, shorten its entry above to a pointer here.

| Rule | Checked by |
|---|---|
| No raw colors; tokens for `color`, `background-color`, `font-family`, `z-index` | stylelint `color-no-hex`, `color-named`, `declaration-strict-value` — `static/**/*.css` and `openlibrary/**/*.css` only, **not** CSS inside Lit `static styles` |
| Font weight via `--font-weight-*` tokens | stylelint `declaration-property-value-allowed-list` (**warning**), static CSS and Lit `static styles`; `base/common.css` is an error via `declaration-strict-value`; `static/css/fonts/` exempt |
| Font size via `--font-size-*` tokens | stylelint `declaration-property-value-allowed-list` (**warning**), Lit `static styles` only; static CSS is Review |
| `z-index` via tokens in Lit | stylelint `declaration-strict-value`, Lit `static styles` |
| Semantic tokens meet WCAG AA | `tests/unit/js/token-contrast.test.js` (palette matrix), `tests/unit/js/design-contrast.test.js` (design-page badges) |
| Deprecated aliases | Review |
| No font-weight change on hover | Review |
| Action labels wrap, never ellipsize; status text instead of dead buttons | Review |
| Hover is instant / border tracks fill / fill direction | Review |
| Press feedback tiers | Review |
| Motion via tokens, no raw curves or durations | Review |
| Blur follows modality; shared scrim tokens | Review |
| 16px text-entry controls | Review |
| Fullscreen dialogs only for scrolling content, not forms | Review |
| Hover gated to hover-capable pointers | Review |
| Menu rows on the shared height/inset tokens at the control weight; selected rows on the control-selected tint, no weight change | Review |
| Overline via the typography role tokens, applied together | Review |
| Logical properties; directional glyphs flipped under `:dir(rtl)` | Review |
| Floating surfaces on the shared overlay border/radius/shadow | Review |
| Reduced-motion override on every transition/animation | Review |
| Breakpoints on the token scale, `max-width: N-1` | Review |
| Icons via macro / `ol-icon`, never inline SVG | Review |
| Page rules: two families, two weights, three inks, big size steps over one small size, one section margin | Review, against the Cookbook recipes |
