# Travel journal visual pass — 2026-11-15

Replaced the shared visual presentation while preserving the established journey-first flow and concise product copy. Existing feature files, hashes, APIs, data, logo and destination photography remain in place.

## Visual system
- Warm paper canvas, off-white working surfaces, charcoal text and existing terracotta brand accent.
- Noto Serif TC for journey names / page titles; Noto Sans TC for functional content. Roman type only.
- Asymmetric photo-led homepage, photographic supporting journeys and a compact assistant entry.
- Journey title spread: trip facts on paper beside a larger destination photograph.
- Flat itinerary workspace, narrow date rail and compact issue notice.
- Active trackers prioritize observed price. Missing trackers have a subdued dashed surface and a primary add action.
- No new decorative product copy, fake metrics, new animation library or generated destination imagery.

## Validation
- 24 frontend regression tests passed.
- JS syntax checks passed for modified renderers; shared CSS parsed without errors.
- `git diff --check` passed.
- Homepage and itinerary inspected at 320 / 375 / 414 / 768 px: no whole-page horizontal overflow; header actions and tabs remained inside the viewport.
- Desktop checked for title spread, tracker cards, assistant side pane and accommodation modal. Modal cancelled; no new watch/search/journey was submitted.
- Dark theme inspected, then original light preference restored.
- Contrast ratios: body 10.72:1; muted 4.86:1; primary action 5.04:1; dark primary 8.00:1; dark muted 6.91:1.
- Focus remains immediate; controls keep native semantics and reduced-motion support.

Hallmark scoped self-review: Philosophy 4 / Hierarchy 4 / Execution 4 / Specificity 4 / Restraint 4 / Variety 4. This review covers the new shared visual layer; it does not certify every legacy feature stylesheet.
