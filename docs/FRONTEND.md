# Frontend: audit, plan and design system

How the web app in `web/src` is built, and why. Section 1 is the audit made on
20 December 2026 before any change, and section 2 the plan that followed. Sections
3 to 6 describe the app as it is now.

| A call on a laptop | After a lost connection |
|---|---|
| ![Transcript on the left, quick replies on the right](screenshots/frontend-call.png) | ![Two replies with "Say again", and a line marking the gap](screenshots/frontend-reconnected.png) |

## 1. Audit

**How it was done.** Every file in `web/src` was read. Every screen was opened in
Microsoft Edge at 360, 820 and 1366 px wide, with the real server and a scripted
call, and scanned with axe-core. Keyboard focus and contrast were checked separately,
because a scanner cannot see most focus problems.

### Functional problems

| # | Finding | Where |
|---|---|---|
| F1 | New lines appear below the visible area and nothing scrolls to them. In a long call the user reads old words | `App.tsx` |
| F2 | When the connection drops, a phone shows only three dots changing colour. The word is hidden below 400 px | `index.css`, `App.tsx` |
| F3 | After a reconnection nothing marks that words may be missing | `App.tsx` |
| F4 | A reply looks the same while waiting, after being spoken and after failing | `App.tsx` |
| F5 | In talk mode the microphone cannot be paused, and has no visible state once it is on | `App.tsx`, `talk.ts` |

### Accessibility problems (WCAG 2.2)

| # | Finding | Criterion |
|---|---|---|
| A1 | Main buttons and reply chips show no focus ring: their cut corner is made with `clip-path`, which also cuts the ring off | 2.4.7 |
| A2 | Borders of fields and switches measure 1.34–1.49:1 against their background; 3:1 is needed | 1.4.11 |
| A3 | The tour says it is modal, but focus stays behind it and can leave it | 2.4.3 |
| A4 | Connection state is shown by colour alone on small phones (F2) | 1.4.1 |
| A5 | The transcript does not say who is speaking to a screen reader | 1.3.1 |
| A6 | Form errors are not connected to their fields | 3.3.1 |
| A7 | The language button's name does not contain its visible text | 2.5.3 |
| A8 | The browser tab has the same title on every page | 2.4.2 |
| A9 | No main landmark on the sign-in screen; call settings are outside every landmark | Best practice |
| A10 | Labels of 8–11 px; sizes in `px` ignore the browser's text size setting | 1.4.4 (advisory) |
| A11 | No support for Windows high contrast or "more contrast" | Advisory |

### Layout and consistency

| # | Finding |
|---|---|
| L1 | The call is a 430 px strip on every screen, so two thirds of a laptop is empty |
| L2 | No navigation between the call, dashboard and settings, only "Back" |
| L3 | On a phone, search and dates fill the first screen and push conversations out of view |
| L4 | Settings sections have no headings, and "Sign out everywhere" is the brightest button on the page |
| L5 | "End call" is the faintest control on the call screen |
| L6 | Two of five replies are visible on a phone; the rest are cut off at the edge |
| L7 | Deleting uses the browser's own box, which is not translated |

### Duplicated or unstructured code

| # | Finding |
|---|---|
| C1 | `LanguageMenu`, `ThemeMenu` and `AccountMenu` each contain the same 20 lines of open and close logic |
| C2 | `App.tsx` mixes the call's state, the microphone and the layout in 617 lines |
| C3 | Fields, errors and buttons are built by hand on every page |
| C4 | One 1,431-line stylesheet with about 30 different font sizes |

### What was already good and is kept

The dot-screen identity with three themes ([D-016](DECISIONS.md)), text contrast of
at least 7:1, large transcript text, the four languages, 44 px controls, reduced
motion, the call staying connected while other pages are open, and the dashboard's
handling of slow and failed requests.

## 2. Plan

| Phase | Work | Findings |
|---|---|---|
| 2 Design system | Type, space and colour tokens in `rem`; shared button, field, notice, menu, dialog and icon components; stylesheet split by purpose | A1–A3, A7, A10, A11, C1–C4 |
| 3 Dashboard | Shared top bar with navigation and account menu, bottom tabs on a phone; compact filters with date shortcuts; loading, empty and error states | L2–L4, L7, A8 |
| 4 Live call | Follow the latest words; connection banner and gap marker; reply status with "Say again"; microphone state, level and pause; two columns on a large screen | F1–F5, L1, L5, L6, A4, A5 |
| 5 Sign-in | Field-level errors, show password, landmarks, two columns on a large screen | A6, A9 |
| 6 Accessibility | Keyboard walk, high contrast, text at 200%, axe on every screen | All A |
| 7 Quality | Tests for every behaviour above, breakpoints, all existing suites | |

**Not planned, because the server does not support it:** password reset, editing the
profile, filtering by type of call, partial transcripts, and a "writing suggestions…"
indicator (the server does not say when it is preparing suggestions).

**Identity.** The request asks for a polished, modern product look. The owner chose
the current dot-screen identity, so it is refined, not replaced by a generic one.
No new dependencies are needed.

## 3. Design system

### Styles

`index.css` only imports the files in `web/src/styles/`.

| File | Contents |
|---|---|
| `tokens.css` | Three themes, type sizes, spacing, target size, focus colour |
| `ui.css` | Text, buttons, fields, notices, switches, menus, dialogs |
| `layout.css` | Top bar, navigation, page frame, short screens |
| `call.css` | Live call |
| `pages.css` | Dashboard, settings, sign-in |

Rules to keep:

- Take colours from tokens. `--line` only separates surfaces; anything a person
  operates is outlined in `--control`, which has at least 3.3:1 contrast.
- Type sizes are in `rem`, at least 13 px by default, so they follow the browser's
  text size. Controls are at least 44 px high.
- **Never put `clip-path` on something that takes focus.** It cuts off the focus
  ring. The cut corner of the main button is a background gradient instead.
- Colour is never the only sign of a state. Add a word or an icon.

A new theme is one block in `tokens.css` and one row in `theme.tsx`.

### Components

| Component | Use |
|---|---|
| `ui/Field` | Label, hint, error and "Show password", connected for screen readers |
| `ui/Notice` | Information or a problem, with an optional action |
| `ui/Dialog`, `ConfirmDialog` | Native `<dialog>`: focus stays inside and returns on closing |
| `ui/Popover` | Menus: closes with Escape, a click outside or leaving it |
| `ui/Switch`, `ui/Icon` | On/off settings; icons |
| `TopBar`, `Page`, `Brand`, `Preferences` | App frame, page heading, language and theme |
| `pages/metrics/Chart` | SVG line chart with a text alternative and a table of its numbers; no chart library |

### Screens

| Width | Layout |
|---|---|
| Below 760 px | Tabs at the bottom, except during a call, where the space is needed |
| 760 px and wider | Navigation in the top bar |
| 900 px and wider | Sign-in in two columns |
| 960 px and wider | Transcript and replies side by side |
| 460 px high or less | Compact bars, so the reply box stays reachable |

### Engineering metrics page

`#/metrics`, for administrators (`web/src/pages/metrics/`). The menu shows it only to
them, but that is a convenience: the server refuses everyone else, and the page
stops asking once it gets a 403. It is in English only, marked `lang="en"`, because
its terms come from the server's series; only the menu label is translated.

| Part | What it shows |
|---|---|
| Overview | Speech-to-text sessions and open pages now, with the window's peak; language model and speech synthesis requests; provider failures and their share of requests sent (skipped requests left out, as in the table); unsaved metric minutes, the whole backlog from `persistence` (an older server's windowed count is labelled "in this window"); the last successful save, as minutes ago by the server's clock, marked when it is over 5 minutes old |
| Performance | Count, average, p50, p95 and maximum for speech-to-text, first audio, reply queue wait and transcript to suggestions, and for the language model by purpose and outcome; a latency chart (average and p95) for any of them |
| Reliability | Provider requests by outcome, with a chart of served against failed for one provider; how page connections ended; unsaved and dropped minutes, failed saves and deletions, and task restarts, labelled as counts since the server started |

Rules it follows: a missing series or field reads "Not available" or "–", never 0;
percentiles are blank below 20 values, with the reason for screen readers; figures
from one window are never shown under another; a failed refresh keeps the last
figures and says when they are from. Charts are an image with a summary, plus a
"Show the numbers" table. Wide tables scroll inside a focusable, named frame.

Requests: four per load or refresh (the overview, one latency series, and the
provider chart as two comma-list requests, `b=ok,cached` and
`b=failed,timeout,gave_up`). Refresh and "Try again" are marked `aria-disabled`
and do nothing while a request runs; the one-minute timer skips its tick then too.
Coming back to the tab refreshes at once if the figures are over a minute old.
Changing the window clears the old window's error. Warnings are keyed by kind and
hold no counts, so a refresh that changes a count does not announce them again.

## 4. The live call

`call/useCall.ts` holds the state of a call. `App.tsx`, `Transcript`, `Microphone`
and `Summary` only draw it. The call stays connected while another page is open, and
the navigation marks it as live.

| Situation | What the user sees |
|---|---|
| Reply sent, not yet spoken | "Waiting to be spoken" under the reply, then "Speaking" |
| Reply refused or failed | "Not spoken" with **Say again** |
| Connection lost | A message and "Reconnecting"; the text stays |
| Connected again | A line in the transcript where words may be missing; unconfirmed replies say "May not have been spoken" |
| Reading older words | The page stays there and offers **Latest words** |
| Microphone (browser mode) | Off, starting, on with a sound level, paused, or paused while a reply is spoken; permission and device errors with an explanation |

**Pause** turns off this page's audio track, so no speech is captured. The connection
stays open and the server receives silence.

### Translation of the other person's words (phase 5)

Shown only when the server's `hello` says translation is available
(`TRANSLATION_ENABLED=1` with a model key). Then **Call options** has a switch,
**Translate what they say**, with the warning that machine translation can be wrong.
It is off until the user turns it on. Once the server confirms, a choice of
**English** or **हिंदी** appears, and the call bar shows "Translating into …". The
page offers only these two, whatever else a server lists.

| Situation | What the user sees |
|---|---|
| Switch or language changed, server not yet answered | "Waiting for the server…" in the options; the switch shows the server's state, not the tap |
| A caller line while translation is on | The line, marked **Original**, then "Translating…" below it |
| Translated | **Translation (English)** below the original, in its own block with the target `lang`. The original is never replaced |
| Line already in the chosen language | Nothing extra |
| Too many lines at once | "Not translated: too many lines at once" |
| Provider slow, failing or paused | "Translation not available for this line" (no reason shown) |
| Caller's language not translatable | "This language can't be translated yet" |
| Too long, empty or translation switched off on the server | "Not translated" |
| Server refuses the switch | A notice that translation is not available; the switch goes back off; the call goes on |

**How results are matched.** Each transcript carries the server's `id`, kept with
the line together with the connection it arrived on. A result attaches only to the
line with that id on the current connection, and only if it is in the language
asked for that line. So a late result for an old language, an earlier call or an
earlier connection is dropped. Changing the language or turning translation off
removes "Translating…" from waiting lines, because the server cancels them too.

**Reconnecting.** The server forgets the choice with the connection. After each
`hello` the page asks once more if the user had it on, and lines still waiting are
marked "Translation not available for this line". A choice the server refused is
not asked for again.

**Screen readers.** The transcript is a `log`, so each translation or note is
announced once, when it is added. "Translating…" is hidden from screen readers so
lines are not announced twice.

**Privacy.** The page stores only the chosen language (`divya.translationTarget`),
never text, and writes nothing said to the console. Saved conversations show a
translation only if the server kept one, which it does only with history on.

## 5. Accessibility results

Checked on 20 December 2026 in Microsoft Edge, against WCAG 2.2 A and AA rules and
axe-core's best practices.

| Check | Result |
|---|---|
| axe-core: 4 languages × 3 themes × 2 widths (320 and 1280 px) × 4 screens | 96 scans, no violations |
| axe-core on dialogs, menus, errors, reconnection, filters and the summary | No violations |
| 320 × 256 px (400% zoom), 740 × 360 px, 200% text | No sideways scrolling; reply box reachable |
| Windows high contrast and "more contrast" | Controls and focus visible |
| Focus after starting, ending and renewing a call, in dialogs, menus and paging | Moves to the right place and returns |
| Browser console | One expected line: 401 from the first session check of a signed-out visitor |

All audit findings (F1–F5, A1–A11, L1–L7, C1–C4) are addressed.

**This is not a WCAG conformance claim.** Automated checks find only part of the
problems, and no screen reader or person who depends on one has tried the app.

### Phase 5 browser check (21 December 2026)

Microsoft Edge, built app, the server replaced by a script (HTTP answers and the
WebSocket); axe-core, WCAG 2.2 A and AA rules, on the whole document.

| Check | Result |
|---|---|
| Call options open with translation on, and the transcript with a translated line and a failed one: 1280 px, 390 px, 320 px, the light theme at 390 px, reduced motion at 390 px | 10 scans, no violations |
| Sideways scrolling | None at any width |
| Options panel inside the screen; status label not cut off | Yes at every width, after a fix: at 390 px and below the "Translating into …" badge first squeezed the status and pushed the options panel off the left edge. It now takes its own row on screens up to 640 px |
| Keyboard | Switch turned on with Space; focus ring 3 px solid; language changed with the arrow keys (in the unit tests) |
| Reduced motion | The spinner's animation is cut to 0.01 ms |
| Browser console | No line containing the transcript or its translation |

Not checked: a screen reader, Windows high contrast with this feature, other
languages of the interface in the browser, physical phones.

## 6. Tests and what is missing

`web/src/test/` has 98 tests: run `bun run test`. `translation.test.tsx` (16) covers
the translation controls and lines described above. They cover sign-in errors, reply
states, pausing, reconnection, following the transcript, the summary, navigation,
dialogs, filters, paging and the engineering metrics page. Layout, contrast and focus rings need a real browser and
were checked with temporary scripts that are not in the repository.

Still missing:

- **Needs server work:** password reset and email verification, editing the profile,
  filtering by type of call, partial transcripts, a sign that suggestions are being
  prepared, and continuing the same server conversation after a reconnection.
- **Not tested:** physical phones, Safari, Firefox, screen readers, and real speech or
  phone providers.
- **Needs review:** the new Hindi, Bengali and Marathi wording, by native speakers,
  including the translation controls added in phase 5.
- **Translation:** no way to ask again for one line that failed (the server has no
  such message yet), and replies are not translated.
- Most older pictures in `docs/screenshots/` show the previous interface.
