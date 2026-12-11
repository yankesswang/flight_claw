# Journey collection / workspace redesign — 2026-11-15

The user rejected the prior palette-oriented travel-journal layout and supplied https://curations.supply/ as visual inspiration. Inspected the live site visually: image-led collection, persistent category rail, consistent section headers. Applied these principles to the app's own journey workflow rather than copying the site's content or marketing hero.

## Structural changes

- Home: image-led journey collection with upcoming/past filters, factual counts, dates, occupancy and tracking status. Removed the featured-trip/recent-trips/assistant-card stack.
- Desktop: persistent primary rail; a selected journey adds its own vertical content navigation. Existing tab IDs, selected-state semantics, deep links and keyboard interaction remain; Up/Down also work.
- Mobile: compact header, sticky horizontal journey navigation, existing three-destination bottom bar.
- Journey: compact working header; panoramic cover appears only on overview. Flight/stay tracking and itinerary no longer repeat the cover.
- Assistant: desktop pane preserves the journey context. Narrow content uses a horizontal date selector rather than squeezing the itinerary.
- The prior 1,600-line visual layer was replaced with a cohesive shared stylesheet, rather than appending another competing visual theme.

## Verification

- `node --test tests/ui/*.test.cjs`: 24 passed.
- Changed JS syntax checks passed; stylesheet declarations/nested media rules parsed without errors using tinycss2; `git diff --check` passed.
- Live homepage upcoming/past switching displayed the correct existing records.
- Opened creation form and cancelled; opened journey-scoped accommodation tracking form and verified inherited city/dates/occupancy, then cancelled. No real journey or tracker was created for QA.
- Home and tracking at 320/375/414/768px: no document-level horizontal overflow.
- Desktop overview, tracking and itinerary visually checked. Fixed inherited absolute-cover positioning and overly narrow date-label layout.
- Opened/closed assistant with actual journey context; no message submitted.
- Dark home visually checked, then restored light. Last browser error log query returned no errors.

Artifacts: `collection-home.jpg`, `collection-mobile.jpg`, `collection-tracking.jpg`.

Remaining product boundaries: each journey still has one existing flight-track association and one stay-track association. This redesign does not add autonomous booking, additional destination image assets, or a new agent backend.
