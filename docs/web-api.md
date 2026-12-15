# daylog web app — API contract

The status site is the app, and the only interface (Telegram was retired on
2026-10-24). One address
(`status.johnalexborkowski.com`), two faces:

- **Guest** (no session): the existing read-only guest page, unchanged in
  substance (`GET /` without a session still renders `dashboard.render`).
- **App** (session cookie set by the password line): `GET /` serves the app
  shell (`index.html`), which loads `/app.css` and `/app.js` and talks to the
  JSON API below, which calls the service functions. What the scheduler
  does on its own (brief, review, plan, decisions waiting) is left here and
  announced by one Web Push notification per event (README, Notifications).

## Rules every endpoint follows

- **Auth.** Every `/api/*` request needs a valid session cookie
  (`web.valid_session`). Missing/expired → `401 {"error": "signed_out"}`.
  The app then shows the password line.
- **CSRF.** Every non-GET `/api/*` request must carry the header
  `X-Daylog: 1` (a custom header can't be sent cross-site without a CORS
  preflight, which the server never grants) **and**, when present, an
  `Origin` equal to the request's own host. Otherwise `403`.
- **JSON in, JSON out.** Request bodies are `application/json` (except
  voice upload, see below), max 64 KB. Responses are
  `application/json; charset=utf-8`, `Cache-Control: no-store`.
- **Errors.** `{"error": "<code>", "message": "<human text>"}` with a 4xx/5xx.
- **Slow calls** (LLM: brief, chat, plan, ripple, review, research, log) are
  plain blocking requests; the client shows progress and uses a 180 s
  timeout. Nothing is streamed in the prototype.
- **Confirmations.** Anything that would change the vault after an inference
  comes back as a **card**, never applied directly (see
  `docs/DESIGN.md`). A card is:

  ```json
  {"id": "c_8f2…", "kind": "goal_slip|itinerary|correction|chat_proposal|discipline_fix|discipline_add|ripple|plan|place|want|research",
   "title": "One-line question", "detail": "optional longer text",
   "actions": [{"id": "confirm", "label": "Confirm", "style": "primary"},
               {"id": "cancel", "label": "Cancel"}]}
  ```

  Answer it with `POST /api/cards/{id}` `{"action": "<action id>"}` →
  `{"ok": true, "message": "Confirmed — …", "cards": [...follow-up cards]}`.
  Cards live in server memory (single user) for 24 h; an unknown id →
  `410 {"error": "expired"}`. `GET /api/cards` lists the open ones (so a
  reload doesn't lose them).

## Endpoints

### Session
- `POST /login` and `POST /logout` — unchanged (form posts, landing page).
- `GET /api/me` → `{"signed_in": true, "today": "2026-10-16", "tz": "Asia/Makassar"}`

### Home / dashboard
- `GET /api/home` →
  ```json
  {"today": "2026-10-16", "weekday": "Friday",
   "where": {"place": "Uluwatu, Bali, ID", "since": "2026-10-08", "day": 9, "path": "Uluwatu, Bali, Indonesia"},
   "next": [{"place": "Austin", "when": "Oct 20 – Apr 20", "date": "2026-10-20", "status": "planned", "type": "soft"}],
   "goals": [{"id": "surf", "title": "…", "type": "soft", "metric": "sessions", "progress": 24,
              "target": null, "percent": null, "when": "", "slips": 0, "discipline": "surf", "notes": "…"}],
   "week": {"days_logged": 5, "of": 7, "activities": [{"label": "surf", "days": 4, "hours": 7.5}],
            "energy": 3.8, "mood": 4.0, "focus": 3.2, "kcal": 2100, "protein_g": 110},
   "milestones": [{"date": "2026-10-07", "what": "23 m depth PB"}],
   "today_entry": {"summary": "…", "activities": [...]} ,
   "open_cards": 2}
  ```
- `GET /api/map` → the same payload `dashboard.future_map` builds (`{"here": {...}, "stops": [...]}`).
- `GET /api/calendar?week=YYYY-MM-DD` → `{"week_of": "2026-10-12", "days": [{"date": "…", "summary": "…", "blocks": [{"label": "surf", "start": 6.0, "hours": 2, "guess": false, "hue": 200}]}], "prev": "2026-10-05", "next": null}`
- `GET /api/health?days=30` → trends from the watch, phone and computer (shape below).
- `GET /api/devices` → `{"devices": [{"id", "name", "created", "revoked"}], "urls": {"log", "ask"}}`;
  `POST /api/devices` `{"name"}` → `{"device", "token", "urls"}` (the token only here; 409 past 10 devices);
  `POST /api/devices/{id}/revoke` → `{"ok": true}` (404 if unknown or already revoked). The watch
  itself calls `POST /watch/log` / `/watch/ask` / `/watch/brief` (not under `/api/`) with `Authorization: Bearer <token>`
  and `{"text"}`, and gets plain text back: 202 for a note accepted or an answer still coming (as a
  notification), 200 with the answer, 400/401/413/429 otherwise.

### Journal
- `GET /api/journal?from=YYYY-MM-DD&to=YYYY-MM-DD` → `{"days": [{"date", "summary", "activities", "meals", "felt", "milestones", "location", "notes": <count of ### HH:MM notes>}]}` (default: last 14 days, newest first)
- `GET /api/journal/{date}` → one day incl. `"transcript"` (verbatim). and `"told"`: its notes, `[{"index", "heading": "HH:MM" or "", "text"}]`.
- `GET /api/places/unnamed` → `{"spots": [{"lat", "lon", "hours", "days": ["YYYY-MM-DD"], "stays": [{"date", "from", "to", "hours"}]}]}`: spots the phone stopped at over the last 30 days with no name (stays grouped within ~250 m, at least 45 min in all), up to 5, by time spent with a week ago counting half (location_feed.unnamed_spots). Feeds Home's "Where is this?" card.
- `GET /api/places/day-card[?date=YYYY-MM-DD]` → `{"card": null | {"date", "rows": [{"lat", "lon", "hours", "times": ["HH:MM–HH:MM"], "night", "name", "kind", "why", "label", "sure", "also": [[lat, lon]]}], "folded", "minor", "looking"}}`: a day's stops at no known place with their guesses (spot_guess.py), from the map cache only; without `date`, the latest of the last 7 finished days with any. `looking` > 0 starts a background lookup; ask again in a while.
- `POST /api/places/day-card` `{"date", "named": [{"lat", "lon", "name", "kind", "also"?}], "skip": [{"lat", "lon"}]}` → `{"message"}`: names each (location_feed.name_stay; `also` spots join the same place) and stops asking about each skipped one. 400 for bad coordinates or lists over 40.
- `POST /api/places/skip-spot` `{"lat", "lon"}` → `{"message"}`: stop asking about that spot (and anything within ~250 m); kept in `location/skipped.yaml`. 400 for bad coordinates.
- `POST /api/places/from-stay` `{"date", "lat", "lon", "name", "kind"}` → `{"id", "named", "message"}`: names a spot the phone stayed at (location_feed.name_stay). `kind` is one of stay, food, venue, fly_site, surf_spot, wave_pool, wind_spot, dive_site, beach, viewpoint, hike, transit, other. 409 `cant_name` when the spot is already a place (within ~250 m), the name is empty or the kind unknown; 400 for bad coordinates or a future date.
- `POST /api/journal/{date}/move` `{"index", "heading"?, "to": "YYYY-MM-DD"}` → `{"message", "from", "to"}`: moves one note to the day it was about and rebuilds both days from their notes (journal_move.py). The user's own tap, so no confirm card. `heading`, if sent, must still match note `index` (409 `cant_move` otherwise, and for a note already on that day); `to` can't be in the future (400). Synchronous: up to two extractions.
- `POST /api/log` `{"text": "…", "date": "YYYY-MM-DD"|null}` → runs the same
  pipeline as a voice note →
  ```json
  {"date": "2026-10-16", "summary": "…", "notes": ["Updated current location to …", "Foiling → logged as Tow foil (the default)."],
   "cards": [ ...goal_slip / itinerary / correction / discipline_fix / discipline_add / ripple... ]}
  ```
- **Logging runs in the background (since 2026-10-23).** `POST /api/log` and
  `POST /api/voice` answer `202 {"job": "<16 hex>", "status": "processing",
  "repeated": false}` as soon as the note has arrived; the app can close.
  `GET /api/jobs/{id}` → `{"id", "kind", "status": "processing|done|failed",
  "code", "result"}` where `result` is the body described below;
  `GET /api/jobs` lists the last day's jobs; an unknown id (older than a
  day) → 404 `unknown_job`. Jobs survive a restart (since 2026-10-24): the
  note is spooled before the 202 (`<vault>/.spool/`, git-excluded, or
  `SPOOL_PATH`), a note a restart interrupted is logged on start under the
  same job id, and a finished job's status and result still answer. Send `Idempotency-Key: <one id per note>` and reuse it
  on Retry: a note sent again gets its existing job (`"repeated": true`)
  instead of being logged twice; only a failed job runs again. Without the
  header, the body's hash stands in. A future `date` is refused at once (400).
- `POST /api/voice` — body is the raw audio (`audio/webm`, `audio/mp4`,
  `audio/ogg`; ≤ 20 MB), optional `?date=YYYY-MM-DD` → transcribes
  (faster-whisper, local) then the same as `/api/log`, plus `"transcript"`.
- `POST /api/reconcile` `{"date": "…"}` → `{"message": "…"}`

### Assistant (chat)
- `GET /api/chat` → `{"messages": [{"role": "user|assistant", "text": "…", "at": "ISO"}]}` (web chat history, server memory, last 40)
- `POST /api/chat` `{"text": "…"}` → `{"reply": "…", "cards": [...chat_proposal / research...], "cost": 0.012}`
- `POST /api/chat/reset` → `{"ok": true}`

### Daily tools
- `GET /api/brief` → latest saved brief `{"date", "text"}` or `{"text": null}`
- `POST /api/brief` → generates now (paid) → `{"date", "text"}`
- `GET /api/surf` → `{"spots": [{"id", "name", "days": [{"date", "label", "rating", "start", "end", "faces": [lo, hi], "period", "swell_dir", "wind_kn", "wind_from", "wind_dir", "offshore", "tide", "tide_trend", "drops_to": {"label", "hour"}|null, "above_comfort", "hours": [{"hour", "rating"}]}]}], "message": null|"…"}` — the same ratings `/surf` sends as text
- `GET /api/fly` → `{"sites": [{"id", "name", "elevation", "days": [{"date", "flyable", "hours": [{"hour", "ok"}], …flyable: "start", "end", "flyable_hours", "wind_kn", "wind_from", "wind_dir", "gust_kn", "thermals", "base_m", "headroom_m"; not: "blockers": ["…"]}]}], "message": null|"…"}`
- `GET /api/upcoming` → `{"items": ["…"]}` ; `GET /api/status` → `{"text": "…"}`
- `GET /api/usage` → `{"month": "2026-10", "spent": 10.87, "budget": 40, "projected": 33.7, "by_kind": [{"kind", "usd"}], "history": [{"month", "usd"}]}` — `projected` is a straight-line month-end estimate; `history` is up to 6 month totals from `usage.yaml`, oldest first, ending with this month
- `GET /api/site?days=7` (1–90) → `{"text": "…", "data": {…}}` or `{"text": null, "message": "not configured"}`. `data`: `{"days", "people", "views", "resume", "chess_people", "spacetime_people", "by_ref": [{"key", "people"}], "by_day": [{"key": "2026-10-21", "people", "n"}] (every UTC day of the window, zeros filled; empty when `days` is 1), "by_hour": [{"key": "2026-10-24T09:00", "people", "n"}] (only when `days` is 1: the last 24 hours by local hour, server `TZ`, zeros filled; else empty), "pages"|"sources"|"countries"|"devices": [{"key", "people", "n"}] (largest first), "engagement": {"games", "moves", "engine_s", "sources", "exports"}|null, "visitors": [{"session", "start": ISO time, "seconds" (first to last event), "pages": ["/…"] (in order, a reload once, ≤30), "ref" (`?ref=` tag or ""), "source" (referrer domain or "(direct)"), "city", "region", "country", "device", "browser", "os", "resume" (downloads), "chess" (events), "games", "moves", "spacetime" (events), "sources", "exports", "visits" (this person's sessions in the list), "recording": url|null}] (one per session, latest 50, most recent first), "company": [{"ref", "first_seen", "pages": ["/…"], "resume", "chess", "spacetime", "city", "country", "session", "recording": url|null}]}` — `people` are unique visitors, `n` the page views behind them. `recording` is set only where PostHog holds a replay (every session if that lookup fails). With no visitors the lists are empty.

### Planning
- `GET /api/plan` → latest plan `{"date", "text", "options": [{"index": 0, "title": "…", "summary": "…"}]}`
- `POST /api/plan` → makes a new one (paid) → same shape, plus `"cards": [plan card]`
- `POST /api/ripple` `{"decision": "…"}` → `{"text": "…", "cards": [ripple card]}`

### Places, trail, wishlist, rankings
- `GET /api/trail?days=30|all` → `{"text": "…", "stays": [{"place", "when", "did"}]}`
- `GET /api/places?q=…` → `{"results": [{"id", "name", "kind", "path"}]}`
- `GET /api/places/{id}` → `{"id", "name", "kind", "path", "description", "facts", "checklist", "my_notes", "children": [...], "card_text": "…"}`
- `GET /api/wishlist` → `{"entries": [{"id", "place", "status", "type", "date", "research", "why"}]}`
- `POST /api/wishlist` `{"place": "…"}` → `{"cards": [want card]}`
- `GET /api/rankings?category=` → see "Rankings" under As built
- `POST /api/research` `{"place": "…"}` / `{"kind": "explore"|"trip"|"backfill", "arg": "…"}` → `{"message": "…", "cards": [...]}`

### Review, disciplines, undo
- `GET /api/review` → latest weekly review `{"week", "text"}` ; `POST /api/review` → writes this week's (paid)
- `GET /api/disciplines?days=30` → `{"days": 30, "nodes": [...disciplines.graph_data...], "slots": {"water": 1, "body": 2, "earth": 3, "air": 4}}` (each node's `recent`/`total` are sessions; `training`/`training_total` count practice apart)
- `GET /api/changes` → `{"changes": [{"sha", "subject"}]}` (vault.recent_changes) ;
  `POST /api/changes/{sha}/revert` → `{"ok": true, "message": "…"}`

## Static files
`GET /app.js`, `GET /app.css` (and the existing manifest/icons/sw). The
frontend is plain HTML/CSS/JS (no build step), may load **d3@7.9.0** and
**topojson-client@3.1.0** from jsdelivr (already used), nothing else.

## As built (backend, 2026-10-16)

Additions and precisions to the contract above; nothing above was removed.

### Errors
| Status | `error` | When |
|---|---|---|
| 400 | `bad_json`, `missing_field`, `bad_date`, `bad_number`, `bad_range`, `bad_action`, `bad_kind`, `empty` | malformed request; `bad_date` also for a future `date` on `/api/log` |
| 401 | `signed_out` | no/expired session (checked before anything else, also for unknown `/api/*` paths) |
| 402 | `budget` | a paid call (`POST /api/plan`, `POST /api/ripple`) when the monthly budget is spent |
| 403 | `forbidden` | missing `X-Daylog: 1` or an `Origin` that isn't this host |
| 404 | `not_found`, `unknown_change`, `nothing_to_review` | |
| 405 | `method_not_allowed` | known path, wrong method |
| 409 | `conflict` | an undo that can't revert cleanly |
| 410 | `expired` | unknown/answered/expired card |
| 413 | `too_large` | body over 64 KB (20 MB for `/api/voice`) |
| 422 | `no_speech` | voice note with no speech |
| 500 | `log_failed` (+ `"text"`, the note, so it isn't lost), `commit_failed` (+ `"cards"`: the entry is on disk, uncommitted), `transcribe_failed`, `server_error` | |
| 502 | `upstream` | PostHog unreachable (`/api/site`) |

### Cards: kinds and action ids
`POST /api/cards/{id}` answers with `{"ok": bool, "message", "cards"}`; `ok`
is false when the answer couldn't be applied (the card is gone either way).

| kind | title | actions |
|---|---|---|
| `goal_slip`, `itinerary`, `correction` | the confirm question for that change | `confirm`, `cancel` |
| `chat_proposal` | the proposal's summary | `confirm`, `cancel` |
| `discipline_fix` | "Not Tow foil? Tap what it was." | one per alternative (`id` = discipline id, `label` = its name), `cancel` (keep) |
| `discipline_add` | "New discipline: X, under Y. Add it?" | `active`, `want`, `cancel` |
| `ripple` (a proposal) | the decision; `detail` = summary + changes | `all`, `each` (follow-ups: `chat_proposal` cards, plus a `ripple` card `adopt`/`cancel` for a draft plan), `skip` |
| `plan` | "Which option?" | `"0"`, `"1"`, … (option index; the recommended one has `style: primary`), `hold` |
| `place` | "New place: …"; `detail` = what you said, description, facts | `add`, `skip`; a bulk card (more than 3 found by explore) has `addall`, `review` (follow-ups: one card each), `skipall` |
| `want` | "Added X. Research is queued…" | `now` (runs the research, slow), `later` |
| `research` (from chat) | "Research X now? (API budget…)" | `confirm` (slow; explore returns `place` follow-ups), `cancel` |

`style` is only sent when set. Ripple cards are made from
`research/proposals/*.yaml` whenever `GET /api/cards` or `GET /api/home`
runs, and disappear once answered. A logged note with
unlinked place names, or a location change, starts a background place
lookup; its `place` cards show up later in `GET /api/cards`
(poll it, e.g. on focus), with one "Places to confirm" notification.

Kind `rank`: title "Rank X?", `detail` = category, `data` = `{"place",
"category", "name"}`, actions `rank`, `skip`. It comes with a logged note
that mentions an unranked place of a rankable kind (at most 2) and from
chat's "rank" job. The app turns "Rank it" into the head-to-head flow
(`POST /api/rankings/session` with `"card"`); answered through `/api/cards`
instead, `rank` places it mid-list ("too close to call" from the start). A
card may carry `data` (only rank cards do).

### Rankings (since 2026-10-24)
One ordered list per category, best first. There are no tiers: a score
(10 for #1, 1 for last, evenly spaced) only says where a place sits in its
list.
- `GET /api/rankings?category=` →
  ```json
  {"categories": ["food", "surf", …],
   "kinds": {"food": ["food"], "outdoors": ["hike", "viewpoint", "beach"], …},
   "counts": {"food": 8, "surf": 2, …},
   "lists": {"food": [{"id", "name", "kind", "path", "region", "rank": 1, "score": 10.0}, …]}}
  ```
  `lists` holds only `category` when one is given.
- **The flow is stateless.** The client carries the insertion's bounds; the
  server re-checks them against the list as it is now, so a restart or a
  second tab never strands a flow. rankings.yaml is written once, when the
  slot is found (one commit).
  - `POST /api/rankings/session` `{"place": id, "category"?: …, "card"?: card id}`
    starts (re-ranking takes the place out first). `category` defaults to
    the one for the place's kind (400 `not_rankable` otherwise); `card`
    closes that rank card.
  - `POST /api/rankings/session/next` `{...state, "answer": "better|worse|tie"}` — `better` means
    the new place beat `other`; `tie` stops and takes the midpoint.
  - Both answer either a comparison
    `{"done": false, "state": {"place", "category", "lo", "hi"}, "place": {…}, "other": {…}, "left": 3}`
    (`left` = at most this many more) or the result
    `{"done": true, "place", "category", "index", "line": "#2 of 9 food · 8.9", "message"}`.
  - 409 `stale` when the bounds no longer fit the list (start again).
- `POST /api/rankings/move` `{"category", "item": id, "index"}` — a manual reorder;
  `index` is the slot (0 = best) counted without the item, clamped →
  `{"ok": true, "index", "line"}`.
- `POST /api/rankings/remove` `{"category", "item"}` → `{"ok": true, "message"}`; 404 if it wasn't ranked.
- Errors besides the usual: 400 `bad_category`, `not_rankable`; 404 `not_found` (place);
  500 `commit_failed` (nothing changed in git).

### Booking pages (since 2026-11-06)
The You tab's Booking screen; see booking.py and the README.
- `GET /api/booking` → `{"base", "pages", "themes"}`: `base` is where links live
  (`https://<BOOK_HOST>`, else `book.` + the site's domain); each page has `slug`,
  `path` (`/` for `index`), `title`, `status` (`open`/`closed`/`template`/`used`),
  `extends`, `children`, `guest`, `theme`, `once`, `minutes`, `open_slots`,
  `next_open` and its last 20 `bookings` (`id`, `name`, `when`, `date`, `status`,
  `type`, `notes`).
- `GET /api/booking/pages/{slug}` → `{"slug", "yaml", "inherited"}`: the file as
  written, and what it inherits as YAML.
- `POST /api/booking/pages` `{"slug", "extends"?, "guest"?, "theme"?, "title"?,
  "once"?, "template"?}` → `{"ok": true, "message"}`; 409 if it exists. Without
  `extends` the page gets weekday 12:00/13:00 slots to start from.
- `POST /api/booking/pages/{slug}` `{"yaml"}` → saves the whole file, checked
  first: 400 `bad_yaml` or `booking` with every problem named.
- `POST /api/booking/pages/{slug}/open` `{"open": bool}`;
  `POST /api/booking/pages/{slug}/delete` (409 while another page extends it).
- `POST /api/booking/{booking id}/cancel` → a pending or accepted booking is
  cancelled (off the calendar feed, slot free again); 409 otherwise. Nothing is
  sent to the guest.
- Chat proposes pages with `propose_booking_page`: a `chat_proposal` card whose
  `detail` lists the fields and the link.

### Shapes
- `GET /api/home`: `where` is null when no location is known; `next` is at
  most 8 legs; goal `progress`/`target` are numbers or null.
- `GET /api/calendar`: each day also has `"heart"`: `[[hour, avg, min, max]]` per 5 minutes on the day's axis (4 to 28; empty until heart rate arrives finer than an hour, docs/health-setup.md) and `"heart_range"`: `{"min", "avg", "max"}` from the daily numbers.
- `GET /api/calendar`: each block also has `"detail"`; a day without an
  entry has `"summary": null, "blocks": []`. Each block has `"layer"`
  (`activity` | `sleep` | `screen` | `place`), `"time"` (`measured` | `booked` |
  `said` | `estimated` | `guessed`), `"source"` (`watch`, `sleep`, `mac`,
  `iphone` for measured blocks, `email` for booked ones, else empty; a booked
  block's `facts` has `title`, `place`, `source`) and `"facts"` (a workout's `kind`,
  `minutes`, `kcal`, `distance_km`, `hr_avg`, `hr_max`; a night's
  `asleep_h`, `deep_h`, `rem_h`, `from`, `to`; a screen stretch's `device`,
  `minutes`, `apps` {name: minutes}). Lanes are for the activity layer
  only. Each day has `"measured"`: the day's numbers (`sleep_h`, `bed`,
  `wake`, `resting_hr`, `hrv`, `steps`, `workout_min`, `screen_mac_min`,
  ...; `{}` when nothing came in).
- `GET /api/health?days=30` (7–400): `{"today", "days", "series": [one row
  per day, oldest first, with any of the keys in "labels"], "baselines":
  {key: {"recent", "baseline", "change", "days"}} (last 7 days vs the 28
  before; baseline null under 7 days of history), "correlations": [{"x",
  "y", "next_day", "r", "n", "word"}] (pairs with ≥ 10 days), "workouts":
  [{"kind", "sessions", "minutes", "kcal"}], "screen": {device: {"minutes",
  "days", "per_day", "top": [{"app", "minutes"}]}}, "labels": {key: [label,
  unit]}, "last_measured": date | null}`. `bed_h` / `wake_h` are hours from
  the wake day's midnight (23:30 is -0.5). Each day also has `"rating"`
  (the user's own, `{"score": 1-10, "note"?}`) and `"assessment"` (the
  assistant's, `{"score": 1-10, "why"}`), each null when absent or
  malformed; the week has `"averages": {"rating", "assessment"}` (null
  when no day has one). `GET /api/journal` and `/api/journal/{date}` days
  carry the same two fields.
- `GET /api/journal`: `location` is the day's `location` frontmatter or null;
  the range is capped at 366 days.
- `GET /api/journal/{date}`: 404 when there's no entry.
- `GET /api/brief`: the latest brief, scheduled or made here; every brief
  is saved to `briefs/YYYY-MM-DD.md`, so it survives a restart → `{"date": null,
  "text": null}` before the first. The brief (scheduled or `POST /api/brief`) joins the web
  chat's context, as plans, ripples and reviews do.
- `GET /api/plan`: `{"date": null, "text": null, "options": []}` with no plan;
  `options` only for a plan made since the server started (the markdown
  can't be turned back into options). `POST /api/plan` with no workable
  option returns the planner's `text` and empty `options`/`cards`. `GET`
  also returns `"cards"`: the open `plan` card (e.g. the Sunday plan's).
- `GET /api/review`: `{"week": null, "text": null}` with none; `POST` → 404
  `nothing_to_review` for an empty week.
- `POST /api/research {"place"}` → `{"message": dossier text, "cards": []}`;
  `{"kind": "backfill", "arg": "30"}` (days).
- `GET /api/disciplines`: no graph → `{"nodes": [], "slots": {}}`.
- `POST /api/changes/{sha}/revert`: only a sha from `GET /api/changes`.
- Static: `GET /` signed in serves `static/index.html` (`no-store`), or the
  old private page if the file is missing; `/app.js`, `/app.css` are
  `no-cache` (404 if missing).
