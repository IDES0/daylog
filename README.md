# daylog

A personal app in two halves: a **journal** that turns voice notes into
quantified, place-linked facts, and an **assistant** that researches, plans
and reviews on top of them. No database — plain markdown and YAML in a
private git-backed vault, with an installable web app (PWA) as the one
interface and Web Push notifications for what it does on its own.

This file documents what's built and how to run it. Why it's built this way,
the rules and the decision log are in [`docs/DESIGN.md`](docs/DESIGN.md);
the short working rules are in [`CLAUDE.md`](CLAUDE.md).

## What it does

### Journaling (voice or text)
Record a voice note or type one in the app's Log tab. Voice is transcribed
locally (faster-whisper, no audio ever leaves the machine except as
already-transcribed text to Anthropic), then a single Claude call extracts
structured facts — activities, mood, goal progress, goal slips, itinerary
changes — while the raw transcript is always kept verbatim alongside it.
The result is appended to `journal/YYYY-MM-DD.md` in the vault and
committed.

- **Multiple entries on the same day append**, they don't overwrite —
  each gets its own `### HH:MM` subsection.
- **Backdating**: pick the day in the Log tab before recording or typing
  (`date` on `POST /api/log` / `/api/voice`); a day that hasn't happened
  yet is refused.
- **A mid-message aside about a different day** ("...oh yeah, yesterday I
  also went surfing, forgot to mention it") — `other_day_notes` in
  extraction resolves the relative date and logs just that fact under the
  *other* day, while everything else in the message still logs under
  today as normal. This is for a forgotten fact dropped into an otherwise
  today-focused message, not for backdating the whole message (that's
  still the job of the Log tab's day picker, above) — extraction
  is told explicitly not to use this for a message that's entirely about
  one other day. The other day's entry gets a labeled pointer back to
  today's entry rather than a second copy of the full transcript, which
  stays complete and verbatim under today's date, where the recording
  actually belongs.

### Times and the week calendar
Each activity can carry when it happened: `at` (start), `until` (end),
`hours`, and `sessions` for one thing done in separate timed sessions
("did the 4pm, 6pm and 7pm sessions" is one surf with three sessions, not
a 16:00–19:00 block). A time the user says is copied exactly and marked
`time: said`; one the extraction infers ("after lunch", the order things
were told, when the note was recorded) is `time: estimated`. "12am" said
of a midday session is read as noon, and a time before the 4am cutoff
("hit the sack at 2am") is that night. The nightly reconcile keeps a said
time when its re-read comes back vaguer (`timeline.keep_said_times`).

The Home tab's week calendar (`GET /api/calendar`, laid out by
`timeline.py`) draws each block from its start to its end (else its
hours, else 1 h) on an hour grid running past midnight when needed: solid
where the time was said, a softer fill (`~`) where it was estimated, and
dashed (`≈`) for an activity with no time, which goes after whatever was
told before it in the first free stretch (or just before the first timed
thing, when it was told first). Overlaps sit side by side in lanes. Each
block shows its name and, when tall enough, its start; tapping a day
opens an hour-by-hour column with every block's times, session ("2/3")
and detail, then the summary. Apple Watch workouts replace these
estimates with measured times (see **Health** below), and bookings found in
email (Waco Surf sessions, flights, tours, tables) show at their booked
times: the nightly evening routine reads confirmations (Gmail read-only)
into `research/times/<date>.yaml`, a told activity without a said time is
drawn at its booking's time (marked ✉), and a booking nothing matches is
its own planned block. The brief gets today's and tomorrow's bookings.
- **Corrections**: say a correction out loud ("actually I only surfed 1
  hour, not 2") and extraction is given the day's entry so far to resolve
  it against, by index. Only `activities`/`skipped`/`open_questions` can be
  corrected this way — the raw transcript is never edited or removed, only
  the structured facts, and only after a Confirm/Cancel card (a bad
  overwrite is worse than a harmless duplicate). If the entry changed
  between the correction being proposed and confirmed, the removal is
  refused rather than risk deleting the wrong thing. Corrections to a goal
  or itinerary date go through the existing slip/confirmation flow instead
  — see Goal tracking / Itinerary below. Mood and the per-day `location`
  field already self-correct: a restated value simply overwrites the old
  one.
- **Location tracking**: `location.yaml` (a separate, date-ranged history —
  see Vault layout below) drives what the morning brief thinks your
  current base is. It changes when extraction detects an explicit statement
  that you've moved ("I'm in Ubud now"), never from a place just mentioned
  in passing, or when the phone has slept two nights running somewhere far
  from it, near a known town (see Where you were). It's given your current recorded
  location on every extraction call so it can tell an actual move apart
  from a place already correctly recorded. This applies immediately, no
  confirmation — low stakes, and easy to correct by just saying where you
  actually are. Approximate coordinates are recorded only when the model
  is confident in them; without them the location still updates, it just
  won't have a marine/wind forecast until coordinates are known.

### Goal tracking
`goals.yaml` holds hard-deadline and soft-target goals. Voice mentions of
progress or slipped dates are extracted automatically:
- **Soft** goals (a target window, no hard deadline) auto-apply and record
  every slip in `slip_history` — a goal that's slipped four times is the
  signal worth surfacing, not just its current date.
- **Hard** goals (a real deadline) never move silently — the app asks for
  a Confirm/Cancel card before writing a moved date.
- **Counted** goals (`metric: sessions` with a `discipline`) aren't kept as
  a running total: progress is `baseline` plus the sessions logged under
  that discipline, so fixing a day fixes the goal. A session is one timed
  session when an activity lists `sessions` (three Waco Surf hours in a day
  are 3), else one activity.

### Day scores
Each journal day can carry two 1–10 scores, kept apart:
- **`rating: {score, note}`**: yours, only when a note says one ("I'd give
  today a 7", "solid 8/10", "terrible day, like a 3"). Never filled in for
  you; a reconcile that misses it keeps it.
- **`assessment: {score, why}`**: the assistant's read of how well the
  day's time went toward your goals (goals, itinerary, the sports you do),
  with a one-line reason. Written by the nightly reconcile, so it costs no
  extra call on a multi-note day; a single-note day gets the same pass but
  keeps its record and only gains the assessment. The rubric
  (`prompts/reconcile.md`) judges against what was realistic (travel,
  sick and rest days aren't failures) and is calibrated: most days 4–7,
  9–10 rare. A single note never sets it.
- **Where it shows**: a badge per day on the Home week calendar (yours
  filled, the assistant's dashed), both with their reasons when you tap the
  day and in a day's details, the week's averages under the calendar, and
  `avg_rating` / `avg_assessment` in the weekly review's numbers.

### Disciplines
`disciplines.yaml` holds your sports as a graph rather than a flat list.
Each sport names what it is a kind of (`parents`, possibly more than one:
wingfoiling is Foiling and Air) and what has to come first (`requires`: a
goal done, or a sport logged at least once). The roots are Water, Air,
Earth (with Mountain → Snow under it) and Body.
- **Logging**: extraction is given the graph and logs a sport under its id.
  Old labels still count through each node's `aliases`.
- **Vague sports**: "went foiling" is narrowed in code to the kind you log
  most at that spot, then in that region, then by place (`resolve.by_place`,
  e.g. Austin → wakefoil), then a default (tow foil). The reply says which
  and why, with buttons to change it; a reconcile keeps what you said or
  tapped.
- **Misheard sports**: a note is read against the 7 days before it, so
  "Wakefoil" the day after two Waco Surf sessions is logged as surf. When
  the logged sport differs from the word transcribed, the reply says so,
  with a button to switch it back.
- **New sports**: one the graph doesn't know gets an Add card (pursuing,
  want, or no); nothing joins the graph without the tap.
- **State**: you set `active` or `want`. The app derives *not started*
  (active, nothing logged), *ready* (wanted, prerequisites met) and
  *locked* (wanted, still needs something).
- **Totals**: sessions and hours roll up every ancestor once, computed on
  demand. A kitefoil session counts toward Water and Air; the roots are
  never added together.
- **Training**: practice toward a sport is that sport with `training`
  (`ground`: ground handling, kiting the wing, launch or harness drills;
  `theory`; `tandem`: a passenger with an instructor; `drill`: dry-land
  practice for a water or board sport). It's counted apart ("4 · 8
  training"), drawn quieter on the calendar, and never moves a goal: a
  flights goal counts solo flights. Goals with `metric: sessions`,
  `flights` or `dives` tied to a discipline are counted from the journal.
- **By place**: each sport's all-time sessions are also counted by spot
  (the activity's `place`) and by every town, region and country above it
  (Impossibles → Uluwatu → Bali → Indonesia), each once. A session linked
  only to a town reads "Uluwatu (spot not said)"; one with no place reads
  "spot unknown" (with what was said, if anything). Wave pools are their
  own place kind (`wave_pool`), so Waco Surf vs the ocean is a count, and
  pools are left out of the surf forecasts.
- **Where it shows**: the You tab (`GET /api/disciplines`) shows
  the tree; tapping a sport in the graph opens its Where (spots, towns,
  regions, countries: sessions, hours, last date) under it, and the list
  view has a Where fold per sport. The brief, the planner and chat get a
  compact summary including a "Where, all time" line per pursued sport,
  and the weekly review gets per-discipline numbers. A goal with a
  `discipline` shows under it.

### Itinerary / "flexible calendar"
`itinerary.yaml` mirrors the same hard/soft/slip pattern for travel:
candidate destinations, soft target windows, and hard dates/deadlines
(e.g. a visa expiry) that also require confirmation before moving. A
`candidate` entry is a loose, undecided plan — it shows up on the
calendar feed marked `TENTATIVE` rather than looking identical to a
firm, `CONFIRMED` one.

### Status and upcoming
`GET /api/status` is an on-demand plain-text read of current goals and itinerary
state — doesn't touch the LLM, doesn't get misfiled as a journal entry.
`GET /api/upcoming` is the same underlying data reshaped as a timeline: every
active goal/itinerary item that has a resolvable date, soonest first,
with anything past its date and still active marked `(overdue)` instead
of hidden.

### Morning brief (scheduled daily, and on demand)
One Claude call with the `web_search` tool (for anything time-sensitive —
local events, closures, festival dates) combined with everything already
in the vault:
- Goals and itinerary, weighed for judgment (a slip worth mentioning, a
  destination decision), not a rote recap — the status read covers the
  plain numbers.
- The places tree: each region's open checklist items, and the current
  region's spots with their facts (break, tide, level). The current region
  comes from location.yaml, never a hand-set flag.
- The morning research routine's file for the day, the wishlist's research
  timing, and the latest plan.
- Live swell and wind forecasts (Open-Meteo, free, no key) for the current
  location **and** any curated nearby spots, so the brief can say "swell's
  better at X than where you are" instead of only reporting one spot.
- `profile.yaml`: durable personal preferences (skill level, preferred
  wave direction) the brief weighs recommendations against.
- An explicit date+weekday reference table handed to the model — it's
  told to read weekdays off the table rather than compute them, which
  previously produced wrong answers ("the 25th is a Friday" when it
  wasn't).

Scheduled once daily at `BRIEF_HOUR` (local `TZ`), and available on demand
from Home (`POST /api/brief`). Every brief is saved to `briefs/YYYY-MM-DD.md`,
so `GET /api/brief` still has the latest one after a restart. The scheduled
one also arrives as a notification (see **Notifications** below).

### Web surface (optional)
A small HTTP server (`calendar_server.py`) serves these, each off
until its variable is set, and 404s everything else:

- **Calendar feed** at `/calendar/<CALENDAR_FEED_SECRET>.ics`. Google and
  Apple Calendar subscribe to it by URL. Built fresh on every request: goal
  and itinerary dates as all-day events, one event per journal day with
  the day's summary, and, for the last 120 days, the day itself as timed
  events: each told activity (`~` estimated, `≈` placed by order), watch
  workouts at their real times (⌚, with heart rate and kcal), each night of
  sleep, and screen-time stretches of half an hour or more. Read-only: editing an event in the calendar app changes
  nothing in the vault. Refresh is the calendar app's own polling interval.
  It carries journal summaries, so treat the URL like a password.
- **Status site** at `/`, meant for its own domain
  (`status.johnalexborkowski.com`; nothing on the personal site links to
  it). One address, two views:
  - **Guest view**: the current place; a map of where you're headed next,
    styled like the site's travel map (the route from where you are through
    the legs still ahead, in date order); the same legs as a list; active
    goals, milestones, the last 7 days and where you've been. A leg is
    ahead if its window hasn't begun or its deadline hasn't passed: the leg
    you're on is "now", and undated candidates (the wishlist) don't show.
    A leg is placed by its `place_id`, or by an unambiguous name (exactly
    one place with that name, or one country named in it); a country with
    no coordinates is pinned at its middle.
  - **Private view**, when `STATUS_PASSWORD` is set: the guest view ends with
    one password line. The right password sets a signed 30-day cookie and
    the same address then shows the private view; anything else just
    shows the guest view again. The private view adds goal slips, phone
    numbers by day, and a **week calendar** (Monday first, ‹ › for other
    weeks via `/?week=YYYY-MM-DD`), drawn the same way as the web app's
    (see **Times and the week calendar** above). Tapping a day
    opens its full summary and its times. It also draws the
    **discipline graph** (d3, radial): Water, Air, Earth and Body around the
    centre, every sport on the outer ring under its first parent, a dashed
    curve to any other parent; size is all-time sessions, fill and stroke
    the state (pursuing, not started, ready, locked). Tapping a sport shows
    its numbers, goals and what it still needs; tapping a root zooms into
    it; "As a list" has the same facts as text. After 10 misses in 15 minutes every login
    fails until the window passes. Changing the password signs everyone
    out. Once the web app's shell (`webapp/static/index.html`) ships, a
    signed-in `/` serves the web app instead (see **Web app** below); the
    private view is the fallback when the shell is missing.
  - **Installable**: a manifest, icons and a service worker (it caches
    nothing; it only shows an offline note), so Safari's Share → Add to Home
    Screen or Chrome's Install opens it as an app. Sign in inside the
    installed app, since iOS keeps its cookies apart from Safari's. The
    worker leaves form posts alone, and the password line answers with a
    small page that sets the cookie and moves on to `/` rather than a
    redirect: an installed iPhone app dropped the cookie from the redirect,
    so the right password just showed the guest view again.
- **Health inlet** at `POST /health/<HEALTH_INGEST_SECRET>`: measurements
  from the user's own devices (setup: [`docs/health-setup.md`](docs/health-setup.md)).
  It takes a Health Auto Export payload (Apple Watch: daily metrics, sleep
  with stages, workouts with real start and end), screen time (Mac sessions
  per app and site from `tools/screentime`, iPhone per-app daily totals and
  app opened/closed events from Shortcuts), or the old one-object-a-day
  shape (`{"date": "2026-10-02", "steps": 8423}`). Daily numbers merge into
  `health.yaml`, timed records into `health/days/YYYY-MM-DD.yaml`, one
  commit per post; re-sending the same data changes nothing. Bodies up to
  8 MB; the reply names what was saved and what was ignored.
- **Web app** (with the status site): a JSON API under `/api/` and the app
  shell at `/` (signed in), `/app.js`, `/app.css`. See below.
- **Booking pages** (with the status site): a link someone can use to pick
  one of your free slots, at `book.<domain>/<slug>` (or `/book/<slug>` on
  the status domain); `book.<domain>/` itself is the generic page,
  `booking/index.yaml`. `?name=Charlee`, or the page's `guest`, fills in
  their name. Each page is a file, `booking/<slug>.yaml`:
  - `extends: <slug>` inherits everything from another page; the file
    overrides only what it says (`extends`, `template`, `open`, `once` and
    `guest` are never inherited). `template: true` is a base only, never
    served. So one base holds the times and wording, and a personal link is
    a few lines on top.
  - Wording: `kicker`, `title` (`*italic*`), `lede`, `details`, `types`,
    `type_label`, `order_label`, `notes_label`, `notes_hint`, `checks`,
    `checks_error`, `name_label`, `submit_label`, `stamp`, `done_text`,
    `fine`; `where`, `minutes`, `event` (the calendar title), `ref_prefix`,
    `share_title` and `share_text` for link previews (plus
    `booking/<slug>.png`, 1200×630, or its base's, as the preview image).
  - `theme`: one of the presets in booking.py (`firm`, the default, `surf`,
    `sunset`, `alpine`, `night`, `paper`): colours and fonts, nothing freeform.
  - Times: `weekly` (`weekdays`/`weekends`/`daily`/`mon`…`sun`: `["13:00"]`)
    over the next `horizon` days (default 14), within `from`/`until`; then
    `days`, each a `date` with `times` (replacing that day's), `held` times
    with a note, or `off: true`. A slot booked on any page is taken on all.
  - `once: true` closes the link once its booking is accepted; `open: false`
    or deleting the file closes any page.

  A booking is saved as pending in `bookings.yaml`, you get one
  notification, and a card in the app asks Accept or Decline; only an
  accepted one goes on the calendar feed, and nothing is sent to the guest.
  In the app, You → Booking pages lists every page with its link, status and
  bookings: copy or share the link, edit the file, open/close, delete, or
  cancel a booking; "New page" makes one from a base. Chat can make or change
  one too ("make Sam a surf booking link") as a confirm card. Links use
  `BOOK_HOST` if set, else `book.` + the site's domain. No session on the
  page itself: the guard is JSON-only posts with a same-host Origin, a
  hidden field bots fill in, 5 bookings per client an hour, 4 KB bodies and
  at most 10 waiting per page. The book. domain serves nothing else.

### Web app
The status site, signed in, is the app: the only interface (Telegram was
retired on 2026-10-24, see DESIGN.md). It calls the service functions
(`journal_service.py`, `services.py`, the `*_flow.py` modules). The
contract is [`docs/web-api.md`](docs/web-api.md).

- Every `/api/*` request needs the session cookie (401 `signed_out`);
  every non-GET also the header `X-Daylog: 1` and, when sent, an `Origin`
  equal to the host (403). No CORS headers. Bodies: 64 KB JSON, 20 MB
  voice; never logged.
- Anything inferred comes back as a **card** (server memory, 24 h) and is
  applied only when answered: `GET /api/cards`, `POST /api/cards/{id}`.
- Endpoints: `me`, `home`, `map`, `calendar`, `health`, `journal`, `journal/{date}`,
  `log`, `voice`, `reconcile`, `chat` (+ `chat/reset`), `brief`, `surf`,
  `fly`, `upcoming`, `status`, `usage`, `site`, `plan`, `ripple`, `trail`,
  `places`, `places/{id}`, `wishlist`, `rankings` (+ `rankings/session`,
  `rankings/session/next`, `rankings/move`, `rankings/remove`), `research`, `review`,
  `disciplines`, `changes` (+ `changes/{sha}/revert`), `cards`.
- The frontend is plain HTML/CSS/JS in `src/daylog/webapp/static/`, shipped
  as package data. Rankings (one list per category, head-to-heads, drag to reorder) live in
  the You tab, the top five of each list until "Show all"; a note that mentions an
  unranked place offers a Rank card, and one that names a restaurant, bar or other
  rankable place the tree doesn't know offers it as a new place (free, no web lookup),
  then a Rank card once it's added.

### Health (watch, phone, computer)
Once the device feeds are set up ([`docs/health-setup.md`](docs/health-setup.md)),
the measurements are the source of truth for when and how long:

- **Week calendar**: a told activity matched to an Apple Watch workout of
  the same sport (through the discipline graph, nearest in time) is drawn
  at the watch's start and end with the journal's words (a generic "Other"
  workout, as the watch logs a paragliding flight, takes the day's told
  session within 5 h, never ground school), and its numbers
  (heart rate, kcal, distance) show on a tap; a workout never told gets its
  own block. Sleep is drawn under the day, full width (a night
  splits at the 4am cutoff: the morning piece is labelled with when you
  woke and carries the night's hours, the evening piece with when you went
  to bed), and screen time as a strip at each column's
  edge (Mac and iPhone, coalesced into stretches; a tap lists the top apps
  and sites). Tapping a day opens it **across**: lanes left to right
  (sleep, activities, heart, where, screen; scrolling sideways on a phone,
  a tap on anything says what it is), the heart lane a line of your heart
  rate per 5 minutes with workouts shaded (when Health Auto Export sends
  it by the minute; until then each workout's average and peak), then what
  happened in order (woke, sessions, places, trips, "phone quiet" gaps,
  bed) beside the day's numbers. **Down** switches to the tall clock; the
  choice is remembered.
- **Health tab** (`GET /api/health?days=`): sleep (bed → wake per night,
  stages), resting HR and HRV against their 28-day usual, steps, exercise
  and workouts by kind, screen time per device with the top apps and sites,
  and correlations worth a glance (sleep vs energy, screen tonight vs
  sleep tomorrow), with the journal's energy, mood and focus. Facts and
  drift from your own usual, never a score.
- **Assistant**: the brief gets a few measured lines (last night, heart vs
  usual, yesterday's workouts, steps, screen time) and uses at most one;
  the weekly review the week's averages and workouts; chat a `get_health`
  tool.

### Where you were
With Overland on the iPhone posting to `/location/<HEALTH_INGEST_SECRET>`
(setup in `docs/health-setup.md`), daylog keeps **visits**: stays of 10+
minutes, named after a known place nearby. They show as a strip on the left
edge of each calendar day, named ones go in the calendar feed, and chat can
look them up. Raw points never reach the vault. They also:

- **time what you told**: an activity with an estimated time takes the
  times of a stay at the spot it names, or at a known place of its sport's
  kind (a paraglide at a fly site), after the watch and bookings;
- **move your base**: two nights running in one spot 50+ km from it, near a
  known town, and location.yaml follows (with a notification and Undo);
- **give real travel times** between named places, which the morning brief
  and chat use instead of guesses.

An unnamed stay of half an hour or more can be named from that day on the
calendar ("Name it", with a satellite / street map of the spot and a Street
View link): it becomes a place and every stay there takes the name. Home
asks about one such spot at a time ("Where is this?": the one you've spent
the most recent time at, with its map and when you were there): name it,
"Not worth naming" (never asked again), or Later (three days). Before that,
Home shows **a day's places to name** in one card (the latest of the last 7
days with any): each stop's guess filled in from what you said that day
(the place you dove, flew, surfed), where you slept, and OpenStreetMap
(airport, restaurant, hotel, cenote, gas station...); quick stops mid-trip
count as the trip and short one-offs aren't asked. Tick to save, untick to
never be asked; a day's sheet has "Name them all". Map lookups run in the
background (nightly, and when a card opens) and are cached, each spot once
(spot_guess.py). The map
tiles (Esri imagery, OpenStreetMap) load in your browser only when a spot
is shown.

### Drafts you send yourself
When you ask chat for a message to someone, or the brief has one worth
sending, it comes as a draft card: the recipient, the exact text, and
buttons that open WhatsApp, Messages or Mail with it filled in (or the
contact picker when the number isn't known), plus Copy. daylog never sends
it; you do, from your own app.

### From the Apple Watch
Two Shortcuts, **Log to daylog** and **Ask daylog** (setup:
[`docs/watch-setup.md`](docs/watch-setup.md)), run on the watch from Siri, a
complication or the Action button. They post dictated text to `/watch/log`
or `/watch/ask` with a per-device key made in You → Watch & Shortcuts
(shown once, stored hashed, revocable). A note goes through the Log tab's
pipeline and one notification says what was logged; a question goes into
the Chat tab's conversation and the answer is spoken back if it's quick,
else sent as one notification. Cards still wait in the app. A third
action, `/watch/brief`, lets an iOS "Waking Up" automation make the
morning brief when you get up (once a day; the scheduled `BRIEF_HOUR`
brief then skips that day).

### Notifications
What the app does on its own arrives as a Web Push notification on the
devices that turned it on (You → Session; needs the VAPID keys below), one
per event, never more, and only ever to the user. A tap opens the app where
the result is:

| When | Notification | Where it lands in the app |
|---|---|---|
| `BRIEF_HOUR` | ☀️ Brief · the opening lines | Home: Morning brief (`GET /api/brief`) |
| After the brief, if any wait | "N decisions waiting" | Home: one card per proposal |
| Day cutoff, only if a goal total changed | "Goal totals corrected" | You: Goals |
| Sunday `REVIEW_HOUR` | "Weekly review is ready" (says so when the budget skipped the plan) | You: Weekly review |
| After the review (`WEEKLY_PLAN`) | "A plan for the next weeks" | Trips: Plan, with its option card |
| A note named places the lookup turned into proposals | "Places to confirm" | Home: Add/Skip cards |
| A scheduled job failed | "Brief failed", "Planning failed", ... | Server logs |

## Architecture

```
src/daylog/
  app.py           Entrypoint (`python -m daylog.app`): the web server and
                   the scheduler in one process.
  scheduler.py     The scheduled jobs (brief, reconcile, weekly review +
                   plan) on an APScheduler clock in local time, and the
                   notification each one sends.
  push.py          Web Push to the user's own devices.
  runtime.py       The vault handle and the timezone, shared by all.
  journal_service.py  The journaling pipeline (extract -> location -> goals
                   -> itinerary -> corrections -> journal -> disciplines),
                   client-free; returns what waits for a confirm.
  services.py      Read-side helpers: status, upcoming, trail, place card,
                   conditions, the brief (saved under briefs/).
  webapp/          The web app: api.py (routes), cards.py (confirm cards in
                   memory), chat_store.py, jobs.py (notes logged in the
                   background), static/ (the app shell).
  vault.py         The ONLY module that touches the filesystem or git.
                   Syncs with the remote at most once a minute.
  transcribe.py    Voice (OGG) -> text via faster-whisper, lazy-loaded and
                   dropped after 5 idle minutes to keep RAM low.
  vocab.py         The primer that biases transcription toward the user's
                   words: profile.yaml `vocabulary`, nearby places, sports.
  extract.py       Transcript -> structured facts (activities, meals, felt,
                   goal progress, itinerary changes, place links, ...) via
                   one forced tool call, grounded in the places tree.
  places.py        The places tree (country -> region -> town -> spot):
                   lookup, disambiguation by region, prompt outlines.
  trail.py         Where the user has been — derived from location.yaml +
                   journal place links, never stored.
  daily.py         The 4am day cutoff, end-of-day reconcile, the weekly
                   review.
  reconcile.py     Rebuilds a multi-note day in one pass; scores each day.
  rankings.py      One list per category, binary insertion, moves, the after-a-
                   note prompt (pure); rank_flow.py: which places in an
                   entry can be ranked, the list as text.
  llm.py           Pricing, monthly spend ledger (usage.yaml), budget
                   caps, and streamed calls for long requests.
  research.py      Web-search agent: resolve place names, map a region,
                   reconstruct a trip, write research files.
                   research_flow.py: linking, proposals, explore, trip, ...
  wishlist_flow.py itinerary.yaml as a researched wishlist.
  chat.py          The assistant: vault read tools, web search, proposal
                   tools. chat_flow.py: applies a confirmed proposal.
  planner.py       2-3 dated route options; plan_flow.py applies a pick.
  ripple.py        A decision traced through itinerary, goals and plan.
  proposals.py     research/proposals/*.yaml: changes waiting for a tap;
                   ripple_flow.py reads, applies and marks them.
  review.py        Weekly numbers (exact) + the weekly review.
  brief.py         Morning brief (uses routine research, plans, wishlist).
  goals.py         Goal resolution, slip tracking, confirmation logic.
  disciplines.py   The sports graph: roll-ups, prerequisites, states, the
                   vague-sport resolver, the fix-it and Add answers.
  itinerary.py     The same hard/soft/slip pattern for travel.
  calendar_feed.py The .ics feed; calendar_server.py serves it, the status
                   page, the health inlet and the booking pages.
  booking.py       Booking pages: the slots a page offers, a guest's
                   booking, Accept/Decline; the page is webapp/static/book.html.
  dashboard.py     The read-only status page (one static HTML page).
  webapp/watch.py  The watch inlet: per-device keys, /watch/log, /watch/ask.
  health.py        The device inlet: Health Auto Export, screen time and the
                   simple daily shape, merged into health.yaml and health/days/.
  measures.py      Derived from the day files: screen sessions and blocks,
                   minutes per app, which workout is which told activity.
  spot_guess.py    What the phone's stops are: guesses from notes, nights
                   and OpenStreetMap (cached lookups), the one-tap day card.
  health_stats.py  Trends, 28-day baselines, correlations; the measured lines
                   for the brief, the weekly review and chat.
  analytics.py     Read-only PostHog queries for the personal site;
                   site_flow.py: the brief's Site block.
  export.py        The journal as CSV tables for analysis; run from a shell
                   (`python -m daylog.export days|meals [N|all]`).
  sources/surf.py  Surfline-style hourly ratings per spot (`surf:` profiles).
  sources/fly.py   Paragliding flyability per launch (`fly:` profiles + user rules).
  edits.py         Confirmed edits proposed by chat (places, journal, goals, ...).
  sources/{marine,wind}.py   daily fallback numbers for unprofiled regions.
  prompts/*.md     All LLM system prompts — never inlined in Python.
tests/             pytest, temp git repo fixtures — never the real vault.
```

## Vault layout

The vault is a **separate, private** git repo (`daylog-vault`), cloned
locally and referenced via `VAULT_PATH`. The app commits and pushes to it
after every write. Nothing personal ever goes in this (public) repo — the
schema below uses invented example data.

```
daylog-vault/
  journal/YYYY-MM-DD.md   # frontmatter + raw transcript + summary
  places/<region>.yaml     # the places tree, one file per region
  location.yaml            # where the user was based: stays, trips, transit
  itinerary.yaml           # the wishlist: intentions + hard dates
  goals.yaml               # hard/soft goals, slip_history
  disciplines.yaml         # the sports graph: parents, requires, status, aliases
  rankings.yaml            # one ordered list per category, best first
  booking/<slug>.yaml      # a booking page: wording, days and times on offer
  bookings.yaml            # bookings from those pages: pending/accepted/declined
  research/<place>.md      # destination research files
  research/daily/<date>.md # the morning research routine's output
  plans/<date>.md          # planner output (+ the chosen option)
  reviews/<week>.md        # weekly reviews
  usage.yaml               # API spend per month and kind
  health.yaml              # daily numbers from the devices (steps, sleep_h, resting HR, ...) by date
  health/days/<date>.yaml  # timed records: sleep, workouts, screen sessions/events/totals
  health/units.yaml        # the units Health Auto Export sent each metric in
  research/proposals/      # proposed itinerary/goal/plan changes, answered by a tap
  site.yaml                # site analytics: one summary per day, written with the brief
  profile.yaml             # durable preferences (surf comfort, fly rules, vocabulary)
  profile.md               # the user's operating principles — read by chat, planner, review, brief
```

```yaml
# goals.yaml
- id: appli-2027
  title: 2027 new-grad applications
  type: hard              # hard | soft — hard deadlines need confirmation to move
  deadline: 2026-10-31
  metric: applications_sent
  target: 150
  progress: 0
  status: active

- id: appi-solo
  title: APPI solo pilot rating
  type: soft
  target_window: [2026-10-01, 2026-12-31]
  discipline: paraglide   # optional: the goal shows under it in the disciplines view
  status: active
  slip_history:
    - from: 2026-09-30
      to: 2026-12-31
      on: 2026-08-21
      reason: "prioritising applications"
```

```yaml
# disciplines.yaml — a node counts toward every ancestor
water: {name: Water}
air: {name: Air}
foil:
  name: Foiling
  parents: [water]
  status: active                # active | want
  aliases: [foiling]
  resolve: {by_place: {some-town: wake_foil}, default: tow_foil}
wing_foil: {name: Wingfoil, parents: [foil, air], status: active}
speedwing:
  name: Speedwinging
  parents: [air]
  status: want
  requires: [goal: paragliding] # met when that goal is done
```

```yaml
# places/example-island.yaml — a node's region is its parent chain
- id: example-island
  name: Example Island
  kind: region
  parent: somecountry
  checklist:
    - item: Dive the reef pass
      status: todo
- id: example-town
  name: Example Town
  kind: town
  parent: example-island
- id: left-point
  name: Left Point
  kind: surf_spot                # wave_pool for a surf park: counted apart, never forecast
  parent: example-town
  aliases: [the point]          # spoken names learned from the journal
  lat: 0.0
  lon: 0.0
  confidence: approximate       # verified | approximate | inferred
  description: Long left over reef.
  facts: {break: left, swell_tide: "SW 4-6ft, mid tide", level: intermediate}
  sources: [{url: "https://example.com", fetched: 2026-01-01}]
  my_notes: [{date: 2026-01-02, text: best at dawn}]
```

## Using the app

| Tab | What's there |
|---|---|
| Home | Today, the morning brief (and "make one now"), surf and fly conditions (rated, no LLM cost), the last 7 days, the week, goals, what's next, milestones, and the cards waiting on you |
| Log | Record or type a note for today (before `DAY_CUTOFF_HOUR`, yesterday) or a picked day; recent days, each with a reconcile button |
| Assistant | The chat (vault tools + web search); changes it proposes come back as confirm cards, research it offers runs only on a tap. `/help` lists the slash shortcuts (`/reconcile`, `/research`, `/explore`, `/trip`, `/backfill`, `/new`), which run without a model call |
| Trips (under You) | Reached from the You · Trips switch at the top of You. The map of next legs, the plan (2-3 dated route options to pick from), "What changed?" (trace a decision through itinerary, goals and plan now, instead of waiting for the morning research run), places, the wishlist (with "research now"), where you've been |
| Health | Sleep, heart, activity, workouts and screen time against your 28-day usual (see **Health** above) |
| You | Disciplines, the weekly review (and "write it now"), goals, reports (API spend, site analytics), rankings, milestones, recent changes (undo one), the session and notifications |

Research without a button yet (explore the area, reconstruct the last trip,
look up unlinked place names) is `POST /api/research` with `kind`
`explore` | `trip` | `backfill`, or ask the assistant.

Scheduled: morning brief (`BRIEF_HOUR`), reconcile (`DAY_CUTOFF_HOUR`),
weekly review + plan (Sunday `REVIEW_HOUR`), and the cloud research
routines: daily at 05:30 and weekly on Sunday (see
`docs/research-routine-prompt.md` and `docs/research-weekly-prompt.md`).

For analysis, the journal exports as CSV from a shell or a Claude Code
session: `uv run python -m daylog.export days > days.csv` (one row per day:
place, rough nutrition, energy/mood/focus, hours per activity, phone
numbers) and `... meals` (one row per meal).

## Running locally

```
uv sync
cp .env.example .env   # fill in ANTHROPIC_API_KEY, VAULT_PATH, STATUS_PASSWORD
uv run python -m daylog.app   # web server + scheduler; open http://localhost:8080
```

Requires a local clone of the private vault repo at the path set by
`VAULT_PATH` (default `../daylog-vault`), with git remote push access.

### Environment variables

| Var | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | For extraction, chat, research, the brief and reviews |
| `VAULT_PATH` | Path to the local clone of `daylog-vault` |
| `BRIEF_HOUR` | Local hour (0-23) the scheduled brief sends, default `7` |
| `TZ` | IANA timezone, used for the brief schedule and date resolution |
| `DAY_CUTOFF_HOUR` | Local hour the journal day ends and the reconcile runs, default `4` |
| `REVIEW_HOUR` | Local hour of the Sunday weekly review, default `20` |
| `WEEKLY_PLAN` | `0` to skip the plan that follows the weekly review |
| `MONTHLY_BUDGET_USD` | Optional API work (research, planning, chat web search) pauses above this, default `40` |
| `RESEARCH_RUN_BUDGET_USD` | Per research run cap, default `1.50` |
| `CALENDAR_FEED_SECRET` | Optional. Enables the calendar feed at `/calendar/<secret>.ics` |
| `STATUS_SITE` | Optional. `1` serves the status site's guest view at `/` without a password line; `STATUS_PASSWORD` turns the site on by itself |
| `STATUS_PASSWORD` | Serves the status site at `/` with its password line, behind which is the web app — the only interface. Use a long passphrase |
| `VAPID_PRIVATE_KEY`, `VAPID_PUBLIC_KEY` | Web Push keys (base64url): the notifications (see **Notifications**) on devices that turned them on in the app (You → Session); without them the app still works, it just never notifies. `VAPID_SUBJECT` (`mailto:…`) is optional |
| `HEALTH_INGEST_SECRET` | Optional. Enables `POST /health/<secret>`, the inlet for the watch, phone and computer (Health Auto Export, the Mac screen-time forwarder, iPhone Shortcuts; see docs/health-setup.md); unset disables it |
| `POSTHOG_PERSONAL_API_KEY` | Optional. A read-only PostHog personal key (scopes `query:read` and friends). With `POSTHOG_PROJECT_ID`, enables a Site block at the end of the morning brief (last 24 h, including visitors who came through a company `?ref=` tag, i.e. not linkedin/github/test) and the Reports card's site breakdown (`GET /api/site`). Nothing polls. Never written to the vault or logs |
| `POSTHOG_PROJECT_ID` | The PostHog project the site reports to |
| `PORT` | For the web server. Railway injects this itself; default `8080` for local testing |

## Testing

```
uv run ruff check .
uv run ruff format --check .
uv run mypy src/daylog tests
uv run pytest -q
```

Tests never touch the real vault — a temp git repo fixture (`tests/conftest.py`)
stands in for it.

## Deployment

Railway, Dockerfile-based build (`railway.json`):
- The whisper model is pre-downloaded at image build time so the
  container never needs Hugging Face access at runtime.
- A persistent volume holds the local vault clone across restarts.
- `docker-entrypoint.sh` checks the volume's git state is actually healthy
  (not just that `.git` exists) before deciding to reuse vs. re-clone —
  guards against a corrupted state from an overlapping redeploy. On every
  boot it also fast-forwards onto the remote before anything else — the
  app itself only reconciles with the remote reactively (when its own
  push is rejected), so a fix pushed directly to the vault from elsewhere
  would otherwise sit invisible until the container happened to write
  something that conflicted with it.
- Git push to the vault goes over SSH on port 443 (`ssh.github.com`),
  since Railway blocks outbound port 22.
- The web server (feed, status site, health inlet) needs a public
  domain generated for this service in the Railway dashboard — Railway
  doesn't expose one by default just because a port is listening. For the
  status site's own domain, add it as a custom domain on the service
  (Settings → Networking) and point a CNAME for `status` at the target
  Railway gives; Railway issues the certificate. The booking pages' domain
  is the same: add `book.<domain>` on the service and a CNAME for `book`.

## Status

The journal and the assistant are built and deployed. The decision log and
what was deliberately not built are in [`docs/DESIGN.md`](docs/DESIGN.md).
