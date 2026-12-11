# Flight Claw — journey workspace

## Product intent
A Traditional Chinese travel assistant. The journey is the shared home for itinerary, bookings, expenses, and preparation. People can edit directly or ask the assistant with the same journey context.

## Information architecture
- **我的旅程**: a photographic journey collection with working upcoming / past filters, factual tracking status and a secondary assistant entry. Price updates are secondary and collapsed.
- **探索靈感**: choose a date window, then compare a small set of destination/date recommendations. Each recommendation carries real observed dates and prices into the planning form. Detailed calendars, maps, tables and filters remain available on demand.
- **所有價格追蹤（首頁價格動態）**: consistent flight / accommodation / currency navigation. Results precede creation forms; creation forms open explicitly.
- The homepage directly opens the journey creation form, before searching or buying. The main workflow is create journey → track flights / stays in that journey → plan daily itinerary. The room count and origin are saved with the trip.
- Within a journey: **總覽 / 機票住宿 / 每日行程 / 旅費 / 行前準備**. The overview recommends the next action from actual booking, coverage and checklist state.
- The assistant is a desktop side pane and mobile modal. It uses existing context and chat services. Opening a suggested request fills a draft; it does not send a message.

## Design system
`flightclaw/ui/css/journey-tokens.css` provides semantic tokens; the shared visual layer currently overrides the neutral surface palette and rail dimensions. `journey-system.css` owns the workspace integration; `journey-art.css` is the final shared visual layer. Feature styles own their detailed components. The older product-system and assistant-workspace styles are retained but no longer loaded.

A quiet neutral canvas, white surfaces and charcoal type keep the travel photographs prominent. The existing terracotta action accent remains subordinate to the content. All page titles and controls use Noto Sans TC; page titles 25–30px, journey card titles 21–22px, working headings 17–20px. Cards use 12–14px radii and controls 8px.

Desktop uses a persistent 216px navigation rail. Global destinations appear first; an open journey adds its own labelled vertical navigation beneath them. The main content owns the remaining width. Mobile uses the compact app header, a horizontal sticky journey tab bar, and the existing three-item bottom navigation. The assistant remains a right-hand pane on desktop and a modal on mobile.

Home is a two-column image-led collection (one column on phones), with upcoming / past filters, actual date/party/track facts, and one explicit create action. Journey working views use a compact title and facts instead of repeating a large photo header. Only the overview has a panoramic destination photograph. Tracking cards put observed prices and add actions first. The daily itinerary retains a compact secondary date rail and a plain timeline canvas, with warnings and maps disclosed on demand.

The user supplied https://curations.supply/ as public visual inspiration. Observed principles: persistent category navigation, strong image-led collections and consistent section hierarchy. This app implements its own journey workflow; it does not copy that site's branding, artwork or marketing structure. Existing destination photographs and attribution remain in `flightclaw/ui/images/destinations/CREDITS.md`. Missing destination assets never use an unrelated photograph.

## Interaction rules
- Persistent rail navigation has journey and exploration destinations. Mobile has journey, exploration and assistant. Aggregate trackers are reached from the homepage price-activity heading. The settings popover contains only assistant preferences/history, automation status, usage and theme. Date/destination planning, flight/stay search and the holiday calendar are contextual exploration tools.
- Each journey currently links one flight track and one accommodation track through existing `flight_id` / `stay_track_id` fields. Changing the relation preserves the original tracks. Accommodation supports a city price-band track or an existing eligible property track. Tracking is separate from booking; planning does not require a booking.
- Direct page links and browser back/forward preserve the same conceptual location.
- Minimum primary touch target 44 px; labelled controls and visible keyboard focus.
- Mobile assistant traps keyboard focus and makes the background inert; closing returns control to the workspace.
- Reduced motion is respected. Loading, errors and empty results must be explicit.
- Price suggestions are observed prices or labelled estimates, never a guarantee of lowest live price. No generated progress or completion facts.

## Scope
This redesign connects existing API and feature modules. It does not add autonomous booking or a new agent backend. The design direction follows the user's request to simplify the interface, add travel imagery and apply UI UX Pro Max.

## Product copy
The user prefers controls and concise facts to explanatory prose. Remove repeated introductions, decorative taglines, and text that merely restates a button. Use labels and placeholders for field formats and units. Use badges for real tracking/booking status, and conditional errors beside the relevant control. Keep cancellation terms, observed-versus-estimated prices, booking facts, and user notes. Put notification rules, calculation methods, generated area descriptions, and detailed warnings in disclosures. Problem navigation must reveal the relevant warning automatically. Do not show a success report when there is nothing actionable.

## Visual direction — travel journal
- Genre: editorial, designed as an app.
- Home: asymmetric photo-led journey cover; supporting journeys become photographic cards; assistant is a quiet horizontal entry.
- Journey: title-and-facts spread beside a destination photograph, followed by a consistent five-view tab strip.
- Workbench: timeline, compact issue banner, date rail; working headings stay sans-serif.
- Tone: warm, considered, travel-specific. No new explanatory or decorative copy.
- Motion: color/border transitions only, 180 ms; reduced-motion disables them.
- Existing logo, routes, feature ownership, journey data and API contracts are preserved.

## Exports

### CSS
```css
@import url('./flightclaw/ui/css/journey-tokens.css');
/* --jp-bg, --jp-paper, --jp-ink, --jp-primary, --jp-display, --jp-font */
```

### Tailwind v4 mapping
```css
@theme inline {
  --color-background: var(--jp-bg); --color-surface: var(--jp-paper);
  --color-foreground: var(--jp-ink); --color-primary: var(--jp-primary);
  --font-display: var(--jp-display); --font-sans: var(--jp-font);
  --radius-card: var(--ja-radius); --spacing-layout: var(--ja-space-8);
}
```

### DTCG mapping
```json
{"color":{"paper":{"$type":"color","$value":"#f5f2eb"},"surface":{"$type":"color","$value":"#fffdf9"},"ink":{"$type":"color","$value":"#252922"},"accent":{"$type":"color","$value":"#bc482b"}},"font":{"display":{"$type":"fontFamily","$value":"Noto Serif TC"},"body":{"$type":"fontFamily","$value":"Noto Sans TC"}}}
```

### shadcn/ui mapping
```css
:root {
  --background: var(--jp-bg); --foreground: var(--jp-ink);
  --card: var(--jp-paper); --primary: var(--jp-primary);
  --primary-foreground: var(--jp-on-primary); --muted: var(--jp-soft);
  --muted-foreground: var(--jp-muted); --border: var(--jp-line);
  --ring: var(--jp-focus); --radius: var(--ja-small-radius);
}
```
