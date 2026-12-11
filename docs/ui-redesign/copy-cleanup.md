# UI copy cleanup — 2026-11-15

Removed repeated page introductions, static workflow narration, decorative taglines and generic descriptions of controls from home, exploration, search, tracking, planning and journey views. Existing hooks used by feature scripts remain intact.

| Before | Result |
|---|---|
| Long instructions above itinerary | Action buttons with counts |
| Three-step narration inside an existing journey | Existing tabs and one state-derived next action |
| Flight notification prose on every card | Expandable notification conditions |
| Stay-tracking instructions | City, people and room count; explicit track-type option |
| Existing-track policy paragraph | Read-only current target and conditional reuse badge |
| Full map and duplicate geographic summary | Expandable map with factual scope |
| Generic positive itinerary audit and repeated statistics | No report when clean; actionable issue count otherwise |
| Area description and all daily warnings always visible | Optional area details; issue navigation opens the day's actual warnings |
| Repeated cost calculation prose | Optional calculation method |

Price units, estimates, booking/track distinction, cancellation deadlines, actual warning text, duplicate-place facts, user notes, errors and destructive-action confirmations remain available.

Validation: 24 frontend tests passed, including issue preservation, optional map state, warning navigation and journey creation/tracking regressions. Syntax checks and `git diff --check` passed. Browser verification covered notification disclosure, stay form fields, actual map rendering and issue navigation. No journey data or tracking relations were changed during browser verification.
