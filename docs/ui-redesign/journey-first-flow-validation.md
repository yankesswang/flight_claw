# Journey-first flow — 2026-11-15

The homepage creates a journey directly from origin, destination, dates, party and room count. The journey then owns the flight/accommodation tracking entry points. Daily itinerary follows tracking in the journey tabs and next-action guidance. A booking is not required to start planning.

The implementation uses existing `flight_id` and `stay_track_id` associations: one current track per category per journey. Changing the association preserves original tracks and price history. Accommodation may be a city price-band watch (not a hotel booking) or an eligible already tracked property. Global price tracking is a secondary aggregate view under more tools.

## Checks
- `node --test tests/ui/*.test.cjs`: 19 passed.
- `python3 -m unittest discover -s tests -p test_trip_watch_flow.py`: 1 passed, using a temporary SQLite database.
- Regression coverage: same-journey persistence, no implicit booked status, inherited origin/dates/occupancy, avoiding duplicate price searches, recoverable creation/link failures, tracking candidates, and next-action order without buying.
- Browser: journey-scoped flight and stay forms, automatic dates and occupancy, existing flight reuse, positive-price validation, required new-journey fields, cancellation, handoff to daily itinerary, and the full creation form at 375 × 812.
- Syntax checks and `git diff --check` passed.

Browser checks did not submit a real price search, create a journey, or change an existing journey's tracking links. The isolated integration test exercised creation, both persisted relations, and retrieval of the same unbooked journey.
