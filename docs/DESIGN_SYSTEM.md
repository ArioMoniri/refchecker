# Design system

How the web and desktop interface is built, and the rules that keep it consistent.
The source of truth is `web-ui/src/index.css` (tokens) and `web-ui/src/components/common/` (parts).

RefChecker tells a researcher, reviewer or editor which references match a real record, which do
not, and why. The interface behaves like a proofreader's desk: a quiet white page, ink, and a sheet
of clear glass laid over it for the tools. Colour is reserved for verdicts and one accent.

## Glass

Glass comes from [glisse](https://github.com/0kzh/glisse) 1.0.2.

| Allowed on | Never on |
|---|---|
| Top bar, results toolbar | Reference cards, tables, lists |
| Segmented-control thumb, switch | Forms, banners, long text |
| Menus and popovers | The sidebar, the PDF page, full-screen graphs |
| Dialog title bar and footer, confirm dialogs | Anything repeated per list item |

Rules, with the place that enforces them:

- Only files in `components/common/` import `glisse` (`src/test/designRules.test.js`).
- `GlassSurface` is an empty layer beside the content, not a wrapper. A wrapper with
  `backdrop-filter` becomes the containing block of fixed children and misplaces menus.
- Bending what is behind a surface is limited by `glassPolicy.js` to a thumb while it moves and to
  menus up to 40,000 square pixels. Bars and dialogs only frost.
- Never add `data-glisse-backdrop`: Firefox and WebKit would redraw the marked content.
- If the glass engine throws, the plain surface stays (`glassWrappers.test.jsx`).
- Glass turns into a solid surface when the browser has no `backdrop-filter`, the system asks for
  reduced transparency or more contrast, the desktop app runs on Linux, or the user turns on
  **Settings, General, Reduce transparency**.
- The theme sets the `dark` class and `data-theme` on `<html>` together (`utils/appearance.js`, and
  `index.html` before the first paint). glisse reads the second one.

A Content Security Policy in front of the app must allow `style-src 'unsafe-inline'` and
`img-src data:`, which glisse needs for its filters.

## Verdicts

`utils/verdicts.js` is the only map from a status to its word and colour, and `StatusMark` the only
place that draws it. The status always comes from `getEffectiveReferenceStatus`, which can be applied
to its own output. `backend/reference_status.py` holds the same rules for the history counters and
the exported report, and one list of cases (`tests/fixtures/reference_status_cases.json`) tests all
three. Each verdict has its
own silhouette and is always accompanied by its word or, in a dense row, by a mark with an
accessible name.

Only a result can be a pass. A reference that was waiting, running, cancelled, skipped or timed out
when the run ended reads "Not checked". A result without a verdict, or with a status this version
does not know, reads "Unknown". Neither is counted as processed-and-verified, and neither is part of
the health score. Two cases do count as verified: a reference whose issues were withdrawn by the
language-model check, and one whose only differences are allowed by the citation style. The second is
shown on the card and counted in the summary as "not counted", with the cited and found values.

| Verdict | Mark | Light | On surface | Dark | On surface |
|---|---|---|---|---|---|
| Verified | disc, check | `#0a755a` | 5.7 | `#3cc9a0` | 8.0 |
| Likely hallucinated | octagon, bang | `#a8480b` | 5.8 | `#ff9e5e` | 8.2 |
| Error | rounded square, cross | `#c02b30` | 5.8 | `#ff8a8a` | 7.3 |
| Warning | triangle, bang | `#8f5600` | 6.0 | `#f2b84b` | 9.3 |
| Suggestion | bulb | `#6d45c9` | 6.3 | `#b9a0ff` | 7.6 |
| Unverified | disc, question mark | `#5c6762` | 5.9 | `#97a29d` | 6.3 |
| Not checked | dashed ring, bar | `#5c6762` | 5.9 | `#97a29d` | 6.3 |
| Checking | turning arc | `#4a5450` | 7.9 | `#b0bab6` | 8.4 |
| Waiting | ring, clock hands | `#5c6762` | 5.9 | `#97a29d` | 6.3 |
| Unknown | plain ring | `#5c6762` | 5.9 | `#97a29d` | 6.3 |

Ratios are WCAG 2 contrast ratios computed from the tokens. `src/test/tokens.contrast.test.js`
recomputes them from the stylesheet and fails below 4.5 for text or 3 for the sign inside a mark, on
every surface, and for text on glass over white, black, red and amber. The lowest results on glass
are 5.7 (light) and 4.9 (dark), for secondary text.

Graph nodes are too small for the full marks and use the outline only: disc, square, triangle,
diamond (likely hallucinated) and ring (no verdict). `utils/graphMarks.js` holds the shapes.
The 3D graph can draw spheres only, so it relies on colour, its legend and the hover label.

Wording: a flagged reference is "likely hallucinated". The app reports what it found and does not
call a reference fake or fabricated. A run that stopped early or failed says so and gets no health
score. "No references found" is said only after a completed run.

A correction the reader accepts is not a result. The verdict, the counts and the score stay until the
reference has been checked again; until then the row says "checking again" or "not re-checked" with
the reason.

## Rows and their actions

- `utils/referenceIdentity.js` holds the only two names a row has: `refNumber` for the reader and
  `refRequestId` for the server, which is the `uid` the server gave the reference. The uid stays the
  same through edits, removal, undo and renumbering. Never send `ref.index`: it is the position on
  screen. The server stores an answer only for that uid, and only if the cited values are still the
  ones that were checked. Otherwise it stores nothing, answers 409, and the notice above the list says so.
- What an action answers, an error or a list of suggestions, opens in the row it was started from.
- An answer belongs to the check it was asked for. The reader may have opened another one since, where
  the same number is a different reference: pass the check id along and drop what cannot be shown.
- One request per reference at a time. `stores/useRecheckStore.js` knows which references are being
  checked again; while one is, every action that would change it is disabled, in every tab. Remove
  stays available: the answer is then not stored.
- Refreshing the open check leaves it on screen until the new data is there.
- `CardBoundary` keeps one reference that cannot be drawn from taking the page with it.

## Tokens

- **Neutrals**: one ramp with a trace of green: `--color-bg-primary` (page), `--color-surface`
  (cards), `--color-bg-tertiary` (raised, tracks), `--color-bg-hover`.
- **Text**: `--color-text-primary`, `-secondary`, `-muted`. Do not go lighter. Muted text is not for
  `--status-*-fill`: in the dark theme it falls below 4.5:1 there.
- **Accent**: `--color-accent`, for the main action, links, focus and the selected item.
- **Type**: system font, 14/20 body, 13/20 dense rows, 12 for hints. Weights 400, 500 and 600.
  Sentence case, no letter-spacing, tabular figures for counts. Serif only for the paper's own text.
- **Shape**: controls 8px, cards 12px, dialogs 16px. Hairline borders; a shadow only on things that float.
- **Motion**: `--ease` and `--dur-1` to `--dur-3`. See Motion below.
- **Layers**: `--z-toolbar`, `--z-topbar`, `--z-drawer`, `--z-dialog`, `--z-viewer`, `--z-menu`,
  `--z-tooltip`, `--z-drop`. Do not write z-index numbers.
- **Icons**: `Icon`, one 24px grid and one 1.75 stroke. No emoji or typed symbols as icons.

## Motion

Motion explains a change: which item is selected, where a panel came from, that work is running,
where a jump landed. Anything else stays still.

| Token | Value | For |
|---|---|---|
| `--ease` | `cubic-bezier(0.22, 1, 0.36, 1)` | every change of state |
| `--dur-1` | 140 ms | hover, press, small fades |
| `--dur-2` | 200 ms | segmented thumb, menus, chevrons, a progress step, an arriving verdict |
| `--dur-3` | 320 ms | dialogs and the drawer |
| `--dur-signal` | 1600 ms | the ring around the target of a jump |
| `--dur-turn` | 1000 ms | one turn of a spinner |

- Animate opacity, transform and colour only. Sizes change at once.
- A loop needs work that is running now: `Spinner`, the "checking" mark, and `ProgressTrack` without
  a value. Those three run at constant speed; everything else uses `--ease`.
- Never draw progress that was not measured. `ProgressTrack` takes a share from 0 to 1, or nothing,
  and then it sweeps.
- Numbers do not count up. The values on the way would be results nobody computed.
- A mark moves only when it turns from "checking" into a verdict, not when a list is opened or filtered.
- Things close at once; only the drawer slides out, because it goes back to where it came from.
- Scripts use `utils/motion.js`: `scrollBehavior()`, `cameraMs()`, `flash()`, and `jumpTo()`, which
  scrolls to a target and rings it on arrival.
- With reduced motion the three durations become 0, so a rule that uses them needs no exception.
  Panels keep a 120 ms fade, spinners breathe instead of turning, scrolling and graph cameras jump,
  and the landing ring stays still for the same time. Force graphs still settle into place, because
  that movement is the layout being computed.

`src/test/motion.test.js` checks these rules on the source.

## Parts

| Need | Use |
|---|---|
| A bar over scrolling content | `GlassBar` |
| One of a few choices, or tabs | `SegmentedControl` (`semantics`: buttons, tabs, radio) |
| A menu, or a small form in a popover | `GlassMenu` with `MenuItem` (`role`: menu, dialog) |
| A panel over the page | `GlassDialog`; it traps focus and Escape closes the top layer only |
| A yes/no question | `const [confirm, confirmDialog] = useConfirm()`. Never `window.confirm` |
| A message in place | `Notice`. Never `alert` |
| Nothing to show | `EmptyState` |
| On/off | `Switch` |
| How far a task is, or that it runs | `ProgressTrack` |
| A panel that is heavy to load | `lazyPanel(() => import(...))`, with a retry when the download fails |
| A window-filling view | `FullscreenPanel` |
| Buttons and fields | `rc-btn` with `rc-btn-primary`, `-secondary`, `-outline`, `-ghost`, `-danger`; `rc-input`, `rc-select`, `rc-textarea` |

New screens should need no new colours. If a test in `designRules.test.js` fails, use the token or
the part it points to rather than adding an exception.

## Measurements

Taken on 28 December 2026 in headless Chromium 158 on a shared 4-core Linux machine without a GPU,
1440 by 900, a synthetic finished check, scrolling 60px per frame for 240 frames, median of 5 runs.
"Before" is commit `8bb10ff2`, "now" is `f3babc61`.

| 500 references | Mean frame | 95th percentile | Main thread per frame | Idle for 2 s |
|---|---|---|---|---|
| Light, before | 16.7 ms | 17.6 ms | 6.8 ms | 267 ms |
| Light, now | 16.7 ms | 17.7 ms | 7.1 ms | 0.4 ms |
| Dark, before | 16.6 ms | 17.5 ms | 6.3 ms | 187 ms |
| Dark, now | 16.7 ms | 17.7 ms | 7.2 ms | 0.4 ms |

- JavaScript for the first page: 255 kB gzip in five files; before, 384 kB in one.
- Streaming 300 results: no task over 50 ms; cumulative layout shift 0.014, the same as before.
- No glass filter is active while nothing moves.

The machine was busy, and other runs of the same build varied by several milliseconds at the 95th
percentile. Firefox, Safari and the desktop webviews (WebView2, WKWebView, WebKitGTK) were not
measured.

## Credits

- glisse by Kelvin Zhang, MIT license.
- The review method behind this redesign follows
  [unslop](https://github.com/heydamir/unslop) by Damir Sokolovsky, CC BY 4.0. The method was adapted
  to this product; its text is not reproduced here.
