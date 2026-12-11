# UI redesign verification — 2026-11-14

Implemented with UI/UX Pro Max and Hallmark, using the existing vanilla JavaScript modules and FastAPI endpoints.

## Verified

- Production entry loads at `/`; the separate review entry remains `/ui/redesign-preview.html`.
- Home summaries load existing trips, reminders, and actual job records. No example counts or invented prices are inserted.
- Destination photographs load locally and match Osaka / Vienna; unsupported destinations keep a text-only presentation.
- The journey list opens a journey. Overview, itinerary, bookings, money, and prep views render through existing feature modules.
- Journey hashes update when switching views; leaving a journey clears its context and hash.
- Mobile tools popover opens and navigates to the flight search form.
- Chat opens through the shared existing panel; no paid model request was submitted during verification.
- Light → dark → system → light cycle works; the user's original light preference was restored.
- Responsive home inspection at 320, 375, 414, 768, 1024, 1280, and 1440 CSS pixels. No document-level horizontal overflow was observed. The default viewport was restored.
- New script passes `node --check`; production and preview HTML have no duplicate IDs or missing local script / stylesheet paths. `git diff --check` passes.
- Main token contrast pairs pass WCAG AA: muted text ≥5.59:1 in light mode, ≥7.4:1 in dark mode; accent labels ≥5.05:1; focus on paper ≥6.01:1.

## Scope

This is a UI and navigation change. Existing booking, expense, search, and assistant business logic remains in its original modules. Browser checks exercised read and navigation flows, not real bookings, cancellations, or paid searches. No broad backend test run was needed for this UI-only change.

Existing local changes were retained. This work adds the workspace stylesheet, runtime tokens, workspace controller, local destination assets, and shared design documentation; it edits the existing HTML entry in place.

## Design review

Shared app chrome and new home components were checked against Hallmark's hierarchy, restraint, contrast, responsive, honest-content, and icon rules. Legacy feature modules retain their established layouts; this is not a claim that every pre-existing component passes every Hallmark gate.

Screenshot: `home-desktop.jpg`.

## Simplification follow-up

- Four persistent navigation items; secondary travel tools and settings stay folded.
- Home shows one next journey with one primary continuation action. Routine price details are collapsed; empty reminders are omitted; urgent FINAL_CALL accommodation signals expand the price disclosure.
- One visible persistent chat entry. Closing chat restores focus to it.
- Search cabin / stop / sort fields remain in an expandable advanced section.
- Journey overview previews the next three days (or the final three days of a completed itinerary); the full itinerary remains in its dedicated view.
- Journey tabs omit counts and duplicate workspace guidance; contextual assistant access uses the top-bar entry.
- Trip summaries render independently of slower price requests.

## Task-flow follow-up

- Unified the new-journey action across home, trip list, empty state, and mobile tools. Already-booked journeys have a direct-registration link before the intent form.
- Natural-language parsing now hands directly to editable conditions, without triggering search. Empty input, repeated submits, changed input during parsing, and parse errors have explicit feedback.
- Corrected month/nights handoff and prevented unknown dates from retaining an old route. Three Node regression tests cover flexible months, exact dates, and stale date clearing: `node --test tests/ui/plan-flow.test.cjs`.
- Flexible-date comparison explicitly states that its budget ceiling has not been applied; this change does not add budget filtering to that solver.
- Explore now uses a compact scope selector and folded date/filter/view controls; current view, cost basis, and applied-filter state remain visible in its summary. Price-tracking selection shows only tracking boards.
- Verified calendar/list switching, direct-registration modal opening and cancellation, desktop and mobile navigation, and 320px / 375px layout. No trip was created and no paid flight/LLM search was run during verification.
- Fixed low-contrast primary buttons in the planning area and removed a misleading green loading notice.
