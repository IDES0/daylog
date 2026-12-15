# daylog — design

Why daylog is built the way it is: the rules, the data model's reasoning and
the decisions made along the way. What exists and how to run it is in
[`README.md`](../README.md); the short working rules are in
[`CLAUDE.md`](../CLAUDE.md). This file replaces the original `SPEC.md`
(2026-08) and `ASSISTANT_PLAN.md` (2026-09); both are in git history.

## What it is

A single-user system in two halves.

1. **Ledger.** Voice notes become quantified, place-linked facts: what was
   done, where (a place id), meals with rough nutrition, how the user felt,
   goal progress. The raw transcript is always kept; everything else can be
   rebuilt from it.
2. **Assistant.** Reads the ledger plus goals and does work on it: researches
   places, keeps a wishlist with research files, plans when to go where,
   writes the morning brief and the weekly review.

The ledger is the foundation; the assistant is only as good as its grounding.

## Rules

- **No database.** The vault is plain markdown and YAML in a private git
  repo. `vault.py` is the only module that touches the filesystem or git.
- **The web app is the one interface.** The web surface: the calendar feed
  (secret path), the status site (one address on its own domain: a guest
  view, and the web app once one password line is answered), and one inlet
  for measurements from the user's own devices — watch, phone and computer
  (secret path). The web app writes
  only behind the session and a CSRF header, through the service functions
  and confirm cards. The status site installs as a home-screen app. What the
  app does on its own (the brief, the review, a plan, decisions and places
  waiting) is left in the app and announced by one notification per event.
- **The app never contacts anyone but the user.** Notifications go only to
  the user's own devices. It may draft a message to someone else, and send
  it only after the user taps Confirm on the exact text and recipient.
  (Sending isn't built; today it only drafts.) The research routines stay
  read-only for email.
- **Every `/api/*` handler checks the session first.** The app and every
  `/api/*` call need the session cookie the password line sets, and every
  write also the `X-Daylog: 1` header with a same-host Origin; the health
  inlet and the calendar feed have their own secrets. The watch inlet
  (`/watch/log`, `/watch/ask`) is the one other way in: a bearer key per
  device, kept only as a hash and revocable in the app, that can log a note
  or ask the assistant and nothing else.
- **Hard dates never move silently.** A hard goal or itinerary date changes
  only after a Confirm card. Soft dates move freely and record every
  move in `slip_history`; a goal that has slipped four times is the signal.
- **Inferred facts are confirmed before they're written.** Research and
  chat propose; a confirm card applies. Notes on known places are written
  without asking, and so is the kind of a vague sport ("went foiling"),
  marked `guessed` with one tap to change it.
- **One source of truth per fact; everything else is derived.** The trail,
  visits, the "current" place, the export tables and the status page are
  computed on demand, never stored.
- **Days get two scores at most, never mixed.** The user's own `rating`,
  only when they say one, and the assistant's nightly `assessment`, shown
  as the assistant's. Nothing else grades a day. Record facts; surface
  slippage. (Until 2026-11-06 the rule was no scoring at all.)
- **Nothing personal in the code repo.** Tests use invented fixtures and a
  temp git repo, never the real vault.
- **Research reads the web properly** (search, fetch, read full pages). The
  original "RSS and public APIs only" rule was lifted on 2026-09-27.

## Data model, and why

- **Places are a tree** (`places/<region>.yaml`: country → region → town →
  spot) with ids, aliases, coordinates and a confidence. Journal activities
  and meals link to a place id. Free-text places caused the worst early
  errors (below).
- **`location.yaml` is the base-camp trail**: date-ranged stays, trips and
  transit. "Where am I" always comes from the open entry, never a flag.
- **`disciplines.yaml` is the sports graph**: each sport names what it is
  a kind of (`parents`, several allowed: wingfoil is Foiling and Air) and
  what must come first (`requires`: a goal done, or a sport logged). Roots
  are Water, Air, Earth, Body; snow sits under Earth → Mountain. Sessions
  roll up every ancestor once and are never stored; the roots are never
  summed. Each sport is `active` or `want`; not started, ready and locked
  are derived. Goals can name a `discipline`.
- **`itinerary.yaml` holds intentions only**: places the user wants to go
  and hard dates, each `candidate | planned | done | dropped`. It doubles as
  the wishlist, with research status per entry.
- **`goals.yaml`**: hard goals (a deadline) and soft goals (a target window),
  optional metric/target/progress, and `slip_history`.
- **`journal/YYYY-MM-DD.md`**: frontmatter (activities, meals, felt, goal
  progress, milestones, decisions, ...), the verbatim transcript, a summary. A day ends at the 4am
  cutoff; a day told in several notes is rebuilt once at day end.
  Activities may carry times for the week calendar: `at` (start, "HH:MM"),
  `until` (end), `sessions` (separate timed sessions of one activity, each
  `{at, until?, hours?}`) and `time: said | estimated`. A time the user
  said is copied exactly and marked `said`; an inferred one is
  `estimated` (unmarked times are estimated). A time before the 4am cutoff
  is late that night.
  `rating: {score, note}` is the user's own 1-10 for the day, only when
  said; `assessment: {score, why}` is the assistant's 1-10 for how the
  day's time went toward the goals, written by the nightly reconcile.
- **`health.yaml`** and **`health/days/YYYY-MM-DD.yaml`**: what the user's
  devices measured, kept beside the journal and joined by date. The first
  holds daily numbers (steps, resting HR, HRV, sleep hours...); the day
  files hold timed records: `sleep` (filed under the morning woken),
  `workouts` (Apple Watch, real start and end), `screen` sessions (Mac),
  `screen_events` and `screen_totals` (iPhone). Times are the device's wall
  clock with its offset. The journal says what and why; these say when and
  how long. Matching a workout to a told activity, the calendar's layers,
  trends and baselines are all derived on demand (`measures.py`,
  `timeline.py`, `health_stats.py`).
- **`site.yaml`**: summaries of the personal site's PostHog analytics —
  one entry per day, written with the brief: counts by ref and the
  company-ref visits (ref, pages, what they tried, country). No IPs,
  person ids or recordings; those stay in PostHog.
- **`profile.md` / `profile.yaml`**: the user's principles, risk rules and
  preferences. Read by chat, planner, brief and review.
- **`research/`, `plans/`, `reviews/`**: markdown written by the assistant
  and the cloud research routines.

### What went wrong early, and the design answer

| Failure | Root cause | Answer |
|---|---|---|
| A Bali surf spot placed in Lombok | itinerary entries had no region; a stale `current:` flag | place ids with a parent region; "current" derived from the trail |
| Kuta (Lombok) logged as Kuta (Bali) | ambiguous names resolved by fame | resolver matches known places and the recent trail; asks when unsure |
| A liveaboard and a town missing from the trail | location only changed on "I moved to X" | trips are location entries with stops, inferred by research and marked so |
| No knowledge of a region on arrival | nothing researched new regions | arrival triggers a research draft, confirmed before writing |
| Surf spots filed as itinerary stops | "itinerary" was the only bucket for a place | mentions resolve to places; the itinerary holds intentions only |

## Where the work runs

- **The app (Railway)**: one process (`python -m daylog.app`) runs the web
  server (journaling, chat, research, planner on request) and the scheduler
  (brief, reconcile, weekly review + plan). Models and prices are in
  `llm.py`, with a monthly budget and a per-run research cap. Long calls
  stream.
- **Cloud routines (Claude Code, on the user's plan)**: a daily research
  run before the brief and a weekly deep dive, plus five narrower ones
  (prompts in `docs/routines/`, sharing `_shared.md`): the evening request
  sweep (nightly), the job-hunt check (weekdays), the decision push
  (Wednesdays), the crew finder (Tuesdays) and the weekend planner
  (Thursdays). Each writes `research/daily/<date>-<job>.md` dated for the
  next morning, which the brief reads with the main daily file. They write under `research/`
  and may enrich existing places; they never create places or touch the
  journal. Changes to the itinerary, goals or plan they only propose, as
  `research/proposals/*.yaml`; the app shows each as one card (the brief's
  notification says how many wait) and the user's tap applies it. Their prompts live in the routine
  config; `docs/research-routine-prompt.md` and
  `docs/research-weekly-prompt.md` are the copies to edit and paste.
- **PostHog (read-only)**: the brief ends with a Site block for the last
  24 hours, and `GET /api/site` gives the deeper breakdown on demand.
  Read-only personal key; no polling.
- **Sessions in Claude Code**: one-off work (bulk imports, backfills, deep
  research, analysis of the export tables) is done here rather than through
  the app's paid API.

## Decisions

| Date | Decision |
|---|---|
| 2026-08-21 | Phase 1 (capture loop) built; goal tracking added early as a deliberate exception |
| 2026-09-27 | Moved to the ledger + assistant plan; places tree, trail, rankings, research agent, wishlist, planner, chat, weekly review built |
| 2026-09-27 | Research may read full web pages |
| 2026-09-27 | `itinerary.yaml` kept (not renamed to a wishlist file) to avoid churning the calendar feed and hard-date flow |
| 2026-09-27 | Activity types have a fixed vocabulary, after a review split "diving" and "scuba diving" |
| 2026-09-28 | Research follows an explicit focus list in `profile.yaml`; two routines (daily, weekly) |
| 2026-10-02 | Meals carry rough nutrition estimates; mood and focus scored beside energy |
| 2026-10-02 | Read-only status page and a health inlet allowed on the web server |
| 2026-10-02 | "Never messages third parties" narrowed to "never without a Confirm on the exact text and recipient", so confirmed email can be added later |
| 2026-10-02 | The CSV export is a session tool (`python -m daylog.export`), not a bot command |
| 2026-10-10 | Activities are summarised by days done, with hours only where said (hours alone undercounted); journal gains `milestones` (certs, PBs, firsts), listed on the status page; `freedive` and `paraglide` join the activity vocabulary |
| 2026-10-10 | Read-only PostHog analytics for the personal site: a daily Site block in the brief (company refs included) and `/site` on demand; no 15-minute polling, since a few visits a day don't need it; summaries only in `site.yaml` |
| 2026-10-15 | A stated decision (job, flight home, injury) is traced through the itinerary, goals and plan: what it fixes, what it blocks or moves, ways to keep pursuing each goal, what it opens up. The morning research routine does it (on the user's plan, not the API) and writes a proposal file plus an optional revised plan; the bot shows it after the brief as one card. `/ripple` does it on the spot with the API. Prompted by accepting NASCO, which made seven itinerary entries and two goals stale |
| 2026-10-15 | The journal outranks the inbox and the routines' own files: a thing the user says is settled stays settled. The brief is a fixed, skimmable layout under ~200 words; forecasts come from the bot, not the routine |
| 2026-10-15 | The status page becomes a small status site on its own domain (`status.johnalexborkowski.com`, not linked from the personal site): one address (no slug, no `/status/...` or `/me` paths): a nicer guest view with a map of where you're headed (the travel page's style, future instead of past: only legs still ahead, not the wishlist and not the leg you're on), one password line whose wrong answer just shows the guest view again and whose right one shows the private view at the same address, and a PWA manifest so it installs as an app. `STATUS_PAGE_SLUG` and the status page under the feed secret are gone. Still read-only. Direction, not yet decided: the web app may take over from Telegram over time; each step that writes from the web gets its own entry here |
| 2026-10-15 | Events are researched every morning (today and the next 7 days, here, at the next base, and anything worth travelling for) and weekly (the next ~4 weeks); the brief carries the best five. Collecting experiences is one of the user's goals |
| 2026-10-15 | The routines work out their focus each day from the journal (what the user asked to have looked into, what keeps coming up, decisions and open questions), not a fixed list; `profile.yaml` `focus` becomes optional pins. The fixed list had gone three weeks stale |
| 2026-10-15 | Sports become a discipline graph (`disciplines.yaml`), replacing the fixed sport vocabulary: a DAG under Water, Air, Earth (Mountain → Snow) and Body, with two kinds of link kept apart — "kind of" (sessions roll up) and "requires" (unlocks, nothing rolls up), so a speedwing session is never paragliding time. The user sets only `active` or `want`; not started, ready and locked are derived. Goals take a `discipline`; progress stays as extracted, not recomputed. A vague sport is narrowed in code, not by the model: the kind logged most at that spot, then in that region, then by place (Austin → wakefoil), then a default (tow foil), written with `guessed` and a one-tap fix — an exception to confirming inferred facts, like location changes, because it's low stakes and corrected faster than confirmed. A sport the graph lacks joins only after an Add tap. Cliff jumping is Air only and deep water solo is climbing only: the water just catches you |
| 2026-10-15 | The private view gets a week calendar of the journal: activities as blocks at rough times, a tap opens the day's summary (not the transcript). Extraction now estimates a rough start (`at`) per activity from what's said and when the note was recorded; untimed ones follow the one before. Direction, not built: measured times from a smartwatch or GPS (workouts with real start/end, e.g. posted through the health inlet) would replace estimates where they exist |
| 2026-10-15 | The private view draws the whole discipline graph: a radial tree (sports on the outer ring, groupings inside, dashed curves to second parents), sized by all-time sessions, state shown by fill and stroke, a tap for each node's numbers and a list view beside it. Private only for now, since it carries goals and session counts; the guest view could show it later. Read-only, like the rest |
| 2026-10-16 | The web app may now write, behind the session and a CSRF header (`X-Daylog: 1`, same-host Origin, no CORS), through the same service functions and confirm cards as Telegram: the journaling pipeline moved out of `bot.py` into `journal_service.py`, read helpers into `services.py`, and the other flows expose the pure functions both clients call. Telegram stays an equal client. Web confirm cards live in server memory for 24 h; the contract is `docs/web-api.md` |
| 2026-10-17 | Speech-to-text gets a primer of the words the user says (Whisper's `initial_prompt`): `vocabulary` in profile.yaml first, then the current region's places, then the active sports, capped at ~700 characters. Before transcription, not after, because transcripts are kept verbatim — it's the only point a name can be heard right. Extraction also gets the user's list and writes those spellings in the facts. Prompted by NASCO → "Lasco", foiling → "forling", heelside → "hillside". Skate joins the disciplines (skateboarding and surfskating, under Earth and Body) |
| 2026-10-20 | Nothing spends money on its own over a passing mention. After a note, unlinked place names are only matched against known places (free); a web lookup for a new place runs only when asked (/backfill, the assistant), at most 3 searches, once per mention (`place_lookup` stamps it), never for a description ("…next to Savaya"). Prompted by ~$4 of automatic lookups on 2026-10-18 for one 1am shisha bar, run twice at once by two notes about the same day. The brief gets room to write after thinking (32k, effort medium) after two days of briefs lost to max_tokens; the server's TZ follows where the user lives |
| 2026-10-24 | The morning brief also arrives as a lock-screen notification through the installed web app (Web Push, iOS 16.4+): the app subscribes on a tap, the subscription lives in the vault (`push.yaml`), the server signs pushes with its VAPID keys, and only the scheduled brief notifies (a manual /brief doesn't). It's the user's own channel, like Telegram, so "never contacts anyone" holds. Web notes also keep the transcript when logging fails, with Try again |
| 2026-10-24 | Telegram is retired; the web app is the only interface. The user wants one interface, and a Railway env-var breach on 2026-10-21 left the bot token possibly exposed: with no bot, the token is harmless (revoke it with @BotFather anyway). `python -m daylog.app` runs the web server and an APScheduler clock (local `TZ`) for the brief, reconcile and the weekly review + plan. Every message the bot used to send becomes something in the app plus one notification per event: the brief (saved to `briefs/YYYY-MM-DD.md`, so it survives a restart), "N decisions waiting", the weekly review (it says when the budget skipped the plan), the weekly plan (its option card in the card store), new places from a note, a corrected goal total, a failed job. Commands without a screen (/explore, /trip, /backfill) stay on `POST /api/research` and the assistant. The `*_flow.py` modules keep their names and only their pure functions; `bot.py`, `tg.py`, `discipline_flow.py`, `dateparse.py` and python-telegram-bot are gone |
| 2026-10-24 | Web notes survive a deploy: the upload and a small job record are spooled before the 202 in `<vault>/.spool/` (on the volume, in `.git/info/exclude`, never committed; `SPOOL_PATH` overrides), a note a restart cut off is logged on start under its old job id and key, finished jobs keep answering for a day, and the audio is deleted once its job ends. A note that keeps taking the server down is failed after 3 starts |
| 2026-10-24 | The Site report gets a 1-day range (charted by local hour) and a list of the latest 50 visits, each a collapsed row that opens to where they were, on what, how they came, the pages in order, what they tried, how long, and a replay link when PostHog has one. Read live from PostHog, never written to the vault (`site.yaml` stays summaries only). Company refs already in the list aren't shown twice. Asked for to see who visited and what they did, not just totals |
| 2026-10-24 | Rankings move to the web ahead of retiring Telegram: the same tier + head-to-head insertion (logic in `rankings.py`, shared), a "Rank X?" card after a note that mentions an unranked place, and manual reordering by drag (or up/down and tier buttons) plus unranking. A manual move is the user's own statement, so it's written without a confirm. The flow is stateless on the server (the client carries the bounds) so a deploy mid-flow loses nothing. The You tab is reordered by use (disciplines, goals, rankings, milestones, then the review collapsed) |
| 2026-10-24 | Chat slash commands come back for the actions without a screen: `/reconcile [date]`, `/research <place>`, `/explore`, `/trip`, `/backfill [days]`, `/new`, and `/help` to list them. The app runs them against the same endpoints, so no model call and nothing in the chat history. Stays are no longer ranked (the user doesn't care how stays compare); outdoors (hikes, viewpoints, beaches) stays |
| 2026-10-24 | Rankings drop the liked/fine/disliked tiers: each category is one ordered list and every score is relative to it (10 for #1, 1 for last). The user wants everything graded against everything else. A new place is placed by head-to-heads over the whole list (about 7 for 100 places); a rank card is just Rank it / Skip. Old tiered files read as one list (liked, then fine, then disliked) and flatten on the next write |
| 2026-10-24 | The discipline graph gets three looks, picked under it and remembered per device: Constellation (default: Me in the centre, Earth/Water/Body/Air as solid hubs, dot size and branch width by sessions, a sport's other parents drawn only while it's tapped), Classic (the first radial tree) and Petals (a sunburst, slice width by sessions). The user liked both Constellation and the original, and wanted Petals to show how much each sport is done |
| 2026-10-26 | The research routines run on the user's clock (America/Chicago; daily 11:30 UTC, weekly Sunday 17:00 UTC) so the morning file is written hours before the 07:00 brief, not the afternoon before. The graph drops the "Me" label; the branches meet at a plain dot |
| 2026-10-27 | More background research on the user's plan, not more paid API calls: five extra routines (request sweep, job hunt, decision push, crew finder, weekend planner). They write only under `research/`, never contact anyone and never get send access. The brief now reads every `research/daily/<today>*.md`, chat lists the last three days of them, and chat gets `search_journal`, a full-text search over transcripts and summaries (no embeddings yet: the journal is small enough to scan) |
| 2026-10-29 | Booking pages: the first thing a stranger can write. A page is a vault file (`booking/<slug>.yaml`, the slots on offer and its wording) served on its own domain, `book.johnalexborkowski.com/<slug>?name=…`, which serves nothing else. A guest can only take an offered, free slot; the booking lands in `bookings.yaml` as pending, the user gets one notification and an Accept/Decline card, and only an accepted one goes on the calendar feed, so a guest never puts a hard date in the plans without a Confirm. Nothing goes back to the guest. Guarded by JSON-only posts with a same-host Origin, a honeypot field, 5 per client an hour, 4 KB bodies and 10 waiting per page. The user wanted a coffee booking page to report back on its own instead of the guest texting a confirmation, and a reusable scheduling tool; pages are written by hand (or by Claude in a session) for now, a screen to make them comes later if it's used (it did: 2026-11-06) |
| 2026-11-06 | Notes are read in context. Extraction (and the nightly reconcile, which also gains the vocabulary) gets a digest of the 7 days before the note: each sport, where, and decisions. The prompt treats a misheard word as possibly a real word and reads it against that context, the places and the user's words; when it logs a sport other than the one transcribed it sets `heard_as`, and the app keeps `guessed` plus a one-tap card to switch it back. Prompted by a week where "Waco" came out as "Wakefoil" twice, two Waco Surf days were logged as wake foiling and the surf goal never moved; the static vocabulary only nudges Whisper, it can't infer. A sessions goal tied to a discipline is now counted from the journal (`baseline` plus sessions under it), shown that way everywhere, and a note's +1 no longer touches it; this reverses 2026-10-15's "progress stays as extracted", because the stored total drifted from the graph and a fixed day never fixed the goal. Unlogged sessions told in chat go into `baseline` |
| 2026-11-06 | Days get scored, which lifts "no scoring or grading of days": the user asked for their own rating per date plus the assistant's on how well the time was filled toward their goals. Two fields, never mixed: `rating {score, note}`, 1-10, extracted only when a note states one (never inferred; a reconcile that misses it keeps the old one), and `assessment {score, why}`, the assistant's 1-10 with a one-line reason, written only by the whole-day reconcile so a morning note can't score a day that hasn't happened. It rides on the reconcile's model call; a single-note day (or one reconciled before this) now also gets that nightly pass, but only gains the assessment and keeps its record, since rebuilding it would gain nothing; a day that's only a pointer from another day's note isn't scored. The rubric in `prompts/reconcile.md` judges against what was realistic (travel, sick and rest days aren't failures), counts goal time and good non-goal time, and is calibrated so most days are 4-7 and 9-10 rare. Shown as a badge per day on the week calendar (the user's filled, the assistant's dashed), with reasons in the day view, week averages under the calendar and in the weekly review's numbers. The last four weeks were scored in a Claude Code session, not through the API |
| 2026-11-06 | Sports are quantified by place. Each discipline's all-time sessions are counted by spot (the activity's `place` id) and rolled up the places tree to every town, region and country above it, each once (Uluwatu → Bali → Indonesia), computed on demand like the totals, never stored. A session linked only to an area shows as "X (spot not said)", one with no place as "spot unknown" plus what was said. Wave pools get their own place kind, `wave_pool`, rather than a fact on a surf_spot: it keeps them out of the swell forecasts and makes "Waco Surf vs normal surf" a count. Shown as a Where panel when a sport is tapped in the graph (and a fold in the list view), and as one line per pursued sport in the summary the brief, planner and chat get. The user asked to track sessions per site (Waco Surf vs the ocean, Uluwatu vs Sumbawa). Backfilled in session: Waco and Waco Surf added under Texas, and sports with a clear place in the transcript or the day's base linked to it (town-level where the spot wasn't said) |
| 2026-11-06 | The week calendar places things where the user said they were. Stated times win and are copied exactly (`time: said`); one activity can hold several timed `sessions` and an end (`until`); estimated times are drawn softer and untimed ones dashed, placed after what was told before them in the first free stretch instead of piling onto timed blocks. The day runs to the 4am cutoff, so "bed at 2am" is that night's end, not 2am that morning (they were clamped to 5am before). The reconcile keeps a said time when its re-read comes back vaguer. The grid gets hour lines and labels inside blocks, and a tapped day opens its own hour-by-hour column. Prompted by 2026-11-02, where "the 4pm, 6pm and 7pm sessions" became one 16:00–19:00 block drawn exactly like every rough guess, a 4-hour drive was stacked after the surf, and a 2am viewpoint sat at 5am. The last three weeks were backfilled from the transcripts in a session. Times from email and from a watch are designed (To do), not built |
| 2026-11-06 | Booking pages grow into a tool: pages `extends` a base (a `template: true` page never served itself), so a personal link is a few lines over shared times and wording; times are a `weekly` pattern over a `horizon` plus per-date overrides; six preset `theme`s (colours and fonts only, no freeform CSS on a page strangers see); `once: true` one-time links; `guest` pre-fills the name; `book.<domain>/` serves `booking/index.yaml` as the generic page. A slot booked on any page is now taken on all, since they share one person's time. The user can manage them in the app (You → Booking pages: links, bookings, YAML edit, open/close, delete, cancel a booking) and chat proposes new or changed pages as confirm cards. Considered keying the custom page on `?name=` and kept one link per page instead: a name is guessable and collides, and one link can be closed alone; `?name=` stays a pre-fill. The user asked for something more versatile than one hand-written page per person |
| 2026-11-07 | Discipline totals (and the goals and Where breakdowns counted from them) count sessions, not logged activities: an activity with timed `sessions` counts one per session, so three hour-long Waco Surf sessions in a day are 3, not 1. Days done stay the unit for the weekly summaries |
| 2026-11-23 | The user's devices become the source of truth for when and how long. Apple Watch data arrives through **Health Auto Export** (an iOS app that pushes Apple Health to a URL on a schedule) instead of the hand-built Shortcut the To do sketched: a Shortcut can't read sleep stages or heart-rate summaries reliably and needs rebuilding per metric, while the app sends metrics, sleep (summarised or as stage segments) and workouts as JSON, and backfills any range. The one inlet also takes screen time: Mac sessions per app and site from **ActivityWatch** (free, local, handles idle and lock; `tools/screentime` forwards app + bare domain + times, never titles or URLs), iPhone per-app daily totals from the iOS 26 Shortcuts action "Get App & Website Data", and optional opened/closed events for a few apps when the exact time matters. iPhone usage can't be exported any other way: Apple's Screen Time API keeps raw data inside a sandbox, and the Biome files that sync it to the Mac are undocumented. Timed records live in one file per day (`health/days/`), so a year's backfill doesn't grow one file without bound, and a post touching many days is one commit. The week calendar draws a told activity matched to a workout (same sport through the discipline graph, nearest in time; a generic "Other" or "Water Sports" only by overlap) at the watch's times, a workout never told as its own block, sleep full width under the day (tonight's night split at the 4am cutoff), and screen time as a strip at the column's edge so it never squeezes the activities. A Health tab shows trends against the user's own 28-day usual and correlations worth a glance (sleep vs energy, screen tonight vs sleep tomorrow), labelled as a glance, not a finding; nothing measured is scored. The brief gets a few measured lines (one line at most in the brief, only when it changes the day), the weekly review the week's averages, chat a `get_health` tool. The subscribed calendar feed gets the same day as timed events for the last 120 days (told activities marked by how sure their time is, workouts, each night once, screen stretches over half an hour), so Google or Apple Calendar shows what the day actually held. The measured data stays private: not on the guest view, and the matched times are derived, never written back into the journal |
| 2026-11-23 | Voice from the Apple Watch, through two Shortcuts rather than a native app. watchOS has no browser and a Shortcut can't keep the session cookie, so the user approved a second way in: `POST /watch/log` and `/watch/ask` with a bearer key per device, made in the app (You → Watch & Shortcuts), shown once, stored as a SHA-256 hash in `devices.yaml`, revocable there. Outside `/api/*`, so the session-and-CSRF rule stays whole; a key can only log a note (the Log tab's pipeline, spooled, answered at once, then one notification with what was logged) or ask (the Chat tab's conversation; an answer within ~20 s comes back as plain text to show or speak, a slower one as one notification). The watch can't confirm, so cards wait in the app and the notification says how many. 30 requests per device per 10 minutes, and after 10 bad keys in 15 minutes the inlet refuses everyone, since chat spends money. Text only: watch Shortcuts can't record audio, so watch notes use Apple's dictation. A native watch app (real audio, Keychain) stays the next step if this sees daily use |
| 2026-11-23 | The brief can come when the user wakes instead of at a fixed hour: the watch key gains one more action, `POST /watch/brief`, for an iOS "Waking Up" automation that first has Health Auto Export send last night's sleep. It makes the brief once a day (a second call says it's already made) with the scheduled job's own notification, and the scheduled brief now skips a day that already has one, so `BRIEF_HOUR` becomes the fallback. Asked for so the brief reads the night just slept. The inlet also says why it couldn't read screen totals (what came, in the reply to the sender only; the server log keeps the gist), after the first iPhone Screen Time run saved nothing without saying why |
| 2026-11-23 | A restaurant, bar or other rankable place named in a note but unknown to the places tree is offered as a new place right away: an Add card (confidence `inferred`, under where the user is, no web lookup, so still free), then a Rank card once added. Each name is offered once. Before this, a new place only came from a paid lookup that runs when asked, so about twenty restaurants told since October were never linked and never asked to be ranked. The tab bar goes back to five (Home, Log, Chat, Health, You): Trips, the least used, moves under You behind a You · Trips switch, and rankings show the top five of a list until "Show all" |
| 2026-11-23 | Bookings from email reach the calendar and the brief. The app still has no mail access: the nightly evening routine (Gmail read-only) also writes `research/times/<date>.yaml` for yesterday through the next 14 days (kind, title, place, local start and end, status, which email). The week calendar draws a told activity that matches a booking at the booked time when no time was said (`booked`, drawn with a mail mark; a said time wins over a booking, the watch over both), and a booking nothing matches as its own block, planned rather than proof; the feed carries them too, and the brief gets today's and tomorrow's. Derived on display, so nothing is written to the journal and no confirm card is needed; the To do's confirm card for filling journal times waits until display alone proves not enough, and flights don't feed the trail yet |
| 2026-11-23 | Drafts get tap-to-send buttons instead of a send path: when chat or the brief writes a message for the user to send, it's a ```` ```draft ```` block (channel, recipient, optional number or email, text) that the app shows with the exact recipient and text and buttons that open WhatsApp (`wa.me`), Messages (`sms:`) or Mail (`mailto:`) with it filled in. The user sends it from their own app, so "never contacts anyone without a tap on the exact text and recipient" holds with no new confirm step, no API and no WhatsApp terms risk (the Business API needs opt-in templates; automating a personal account risks a ban). A sending outreach address stays a possible next step. The brief's notification carries ~600 characters (the watch shows all of it), and `/watch/brief` reads an already-made brief back so a watch shortcut can speak it |
| 2026-11-23 | Where the user was, measured: a background logger on the phone (Overland, free and open source; OwnTracks also read) posts location to `POST /location/<secret>` (the health inlet's secret). daylog keeps **visits** only — a stay of 10 minutes within ~150 m, named after a known place within ~250 m — in `location/days/<date>.yaml`, split at midnight, coordinates rounded to ~10 m. The stay in progress lives in the spool's state, uncommitted, so no raw GPS trail ever reaches the GitHub repo. Visits draw a left-edge strip on the week calendar, named ones of 30+ minutes go in the feed, and chat's `get_health` lists them. `location.yaml` still moves only on the user's word (until 2026-12-08: see below). Free to run. Chosen over a native app: background location is solved by existing apps, and a native app wouldn't sync Health any more often (iOS locks Health while the phone is locked) or reach iPhone screen time |
| 2026-11-23 | Visits get names without the user curating places: an unnamed stay that lines up with a place the day's notes name (an activity's time, or a meal's window: dinner 17–23, lunch 11–15, ...) is labelled after it with a "?" on the calendar (derived, not written), and when that place has no coordinates and exactly one stay matches, a "Save where X is?" card writes them (confidence `approximate`) and names that day's matching visits, after which later visits there are named by distance. Checked when a visit closes and after each note. Trips between stays are drawn as travel legs (time and straight-line distance), the base for learned drive times. An OpenStreetMap lookup for stays nothing explains stays off, since it would send the user's stop coordinates to an outside service |
| 2026-11-25 | The surf card is never empty where there's ocean, and a new region fills itself in. Prompted by arriving in Guanacaste to "no surf spots near you". Spots without a researched `surf:` profile get a rough rating (any swell direction, wind judged by strength alone) marked "no profile yet", and a region with no spots at all shows the open-ocean forecast at the base. New places can arrive as proposals (`research/proposals/<date>-places-<region>.yaml`, a `places:` list in the research shape), carded as one Add all / Review each / Skip; nothing joins the tree without the tap. The morning routine gains a job: for the base region and every itinerary leg in the next 21 days with fewer than 5 profiled surf spots, research the named breaks (coordinates of the break, cross-checked, with `surf:` profiles) and write that proposal, on the user's plan, not the API. The in-app research (paid, on a tap) now asks for profiles too, and proposed profiles are checked before they're kept. A global surf-spot dataset was considered: the size is trivial, but the complete ones (Surfline, surf-forecast, Wannasurf) are proprietary and OpenStreetMap has only ~1,300 tagged spots worldwide |
| 2026-12-08 | A note filed on the wrong day moves whole: "Move to another day" under each note in a day's transcript, or `propose_note_move` from chat (a confirm card). Its words leave one day and join the other, and each day that now holds a mix is rebuilt from its notes at once (the reconcile, forced), since a day's facts are merged and can't be split by hand; a day's only note moving to an empty day takes its facts along without a model call, and a day left with no notes is removed. The app's tap is written without a confirm (the user named the note and the day), like a manual rank move. Prompted by a Dec 2 note logged under Nov 30: the chat fixed it with item-by-item journal edits, deleted some pieces, left others, and the undo taps mixed it further |
| 2026-12-08 | The phone's stays now do work, not just draw a strip. (1) A told activity whose time is estimated or untold takes a stay's times, after the watch and bookings: a stay at the spot it names (named after it, or within ~250 m of its coordinates), or, naming no spot, a stay at a known place of the sport's kind (paraglide → fly site, surf → surf spot or wave pool); within 2 h of an estimated time; from the stay's start for the hours told, never past its end; drawn `measured`, source `phone`. Nothing is written to the journal: like a matched workout, it's how the day is drawn. (2) **The base follows where you sleep**, reversing 2026-11-23's "location.yaml still moves only on the user's word": before the morning brief, if the phone's last two nights running were in one spot over 50 km from the base and within 30 km of a known town (or region), location.yaml gets a new stay from the first of those evenings, with a notification and the usual Undo; near nothing known, one notification asks where you are and nothing is written. Prompted by the app still placing the user at their previous base a week after they'd moved countries, with the phone sleeping in the new town every night. (3) An unnamed stay of 30+ minutes can be named from the day on the calendar (name + kind): it joins the tree under the nearest town (else the base) and every stay within ~250 m over 180 days takes the name; the user's own words, so no confirm. (4) Measured travel times — median minutes between two named places, from one stay straight to the next (5 min–3 h apart, 300 m+), either direction — go into the morning brief ("use these, not guesses") and chat's `get_travel_times`. The weekly planner's legs are trips between regions, so it doesn't use them |
| 2026-12-08 | Training is counted apart from the sport. An activity may carry `training` (ground, theory, tandem, drill): it stays under its discipline (so ground school is still paragliding time) but adds to a separate count, is drawn quieter, and never moves a goal, which counts the real sessions. Flights and dives goals tied to a discipline are now counted from the journal like sessions goals. Chosen over a separate discipline node per kind of practice ("ground handling" as a kind of paragliding would roll up as flights; as its own node it would lose the link to the sport) and over two goals per sport. Prompted by a paragliding goal at 7 after 4 solo flights: ground school, two tandems and one flight logged twice had each added 1, and "kiting" (the wing) was logged as kitesurfing. With it the calendar was consolidated: a generic watch workout ("Other", how the watch records a flight) takes the day's told session within 5 h, never ground school; the place strip joins back-to-back stays at one spot (and a return within the hour), folds unnamed stops under 20 minutes into the trip, gives a note's place to the one stay that fits it best and never to the night's bed, and stops drawing a gap over 3 h as travel; a drive told without a stated time isn't drawn beside the phone's |
| 2026-12-08 | A day opens across, and the app asks where unknown spots are. (1) The day sheet defaults to lanes left to right (sleep, activities, heart, where, screen) with what happened in order and the day's numbers beside it; the tall clock stays behind Across / Down, remembered per device. Chosen over a story-only view because the lanes show overlap and the gaps at a glance and the story says it in words. (2) Heart rate through the day: Health Auto Export's Day grouping only ever sent a day's min / avg / max, so a line was impossible. A Minutes-grouped Heart Rate automation now posts readings, kept per 5 minutes in the day file (`heart`: at, avg, min, max; a re-sent slot replaces). A post counts as a series only when entries fall between hours or a day has more than 24 of them, so Day- and hour-grouped exports stay daily numbers; a series day's heart_rate_min / _avg / _max are worked out on save from the whole stored day of slots (the average over slots, so a workout's dense readings count for their minutes; changed the same day, when the user's main metrics automation moved to Minutes and the Day-grouped numbers stopped coming). (3) "Where is this?" on Home: stays at no known place over 30 days, grouped within 250 m, at least 45 min in all, ranked by time with a week ago counting half, asked one at a time with a satellite / street map (a dot and a ~50 m ring), Street View and Apple Maps links, the recent stays, and Name it / Not worth naming (location/skipped.yaml) / Later (3 days, on the device). The same map opens in a day's Name it. Tiles come from Esri World Imagery and OpenStreetMap, fetched by the user's browser only when a spot is on screen: the coordinates reach those tile servers, as with any map app; nothing is sent server-side. |
| 2026-12-14 | Smart place naming: a day's stops are guessed and confirmed in one tap, instead of one "Where is this?" per spot (the user, after a travel day left 9 of 10 stops unnamed). Guesses (spot_guess.py), in order: a place the user named that day (an activity's place_mention) found near the stop by OpenStreetMap's Nominatim search or among the map features there (fuzzy: "Gran" / "Grand Cenote"); inside an airport or station's grounds → transit, even overnight; a night there (into the small hours, or on past 23:55) → "Where I stayed in <town>" or the lodging the map has; else the nearest named map feature (Overpass: restaurants, hotels, stations, fuel, beaches, cenotes, dive centres, gyms…, 80 m) with its kind. A stop under 30 min between two moves is part of the trip (not asked); a one-off under 30 min with no guess isn't asked. Two stops with the same guess are one place. Confirm stays the rule (inferred facts are confirmed): Home shows one card for the latest of the last 7 days with stops to name, every guess filled in (name and kind editable, a map per row); Save names the ticked ones (location_feed.name_stay; extra spots of one place via name_visits) and skips the unticked for good; a day's sheet has "Name them all". Unnamed stops on the calendar say what the map has ("maybe Corner Diner (restaurant)"). Provider: OpenStreetMap, chosen by the user over Google Places (cost, key) and over no lookups. Public Overpass is slow (20–45 s) and often full, so lookups never run while the user waits: the nightly end-of-day job and an opened card start a background run (up to 12 lookups), cached per ~50 m cell / per name in location/lookups.yaml, so each spot is looked up once; only coordinates and the names the user said are sent, with a generic User-Agent; Nominatim's one-a-second rule is kept. **Later:** Google Places (Nearby Search) as an optional second source when a key is set: far better coverage of small businesses (taquerías, cafés) than OSM in Mexico; same cache and card, a few cents a month at this volume. |

## Not built

From the original spec: RSS feeds and the new-grad jobs-repo diff in the
brief, static map images. Considered and declined: Strava (API needs a paid
subscription since 2026-06), Surfline (no official API; unofficial access
breaks its terms).

### To do (wanted, not started — roughly in order)

- **A native watch app.** Real audio to `/api/voice` (Whisper with the
  vocabulary instead of Apple's dictation), the key in the Keychain, a
  complication; $99/yr and a few days of Swift. Only if the Shortcuts see
  daily use and dictation proves the limit. It could also replace Health
  Auto Export, since it would need the developer account anyway.
- **"Log this" for a workout the journal never mentioned.** One tap on the
  calendar's measured block to add it as an activity (a confirm card, since
  it writes the journal).
- **Discipline hours from the watch.** Totals count sessions and said hours;
  a matched workout's measured minutes could fill the hours where nothing
  was said.
- **Bed and wake from notes** ("hit the sack around 9") on nights the watch
  wasn't worn.
- **Quantified analytics, the rest.** The Health tab covers sleep, heart,
  activity, workouts and screen time; still wanted: sessions and hours per
  discipline over months, food and spend trends.
- **Periods.** Spans without daily entries ("10 days in Lombok, ~3 surfs"):
  coarse counts with sources, shown as bands, never as made-up days; backfill
  from email (flights, bookings, receipts) and photo locations, each as a
  confirm card. Then migrate the "day approximate" stub entries into them.
- **Timezone follows location.** Store each stay's timezone (Open-Meteo
  returns it) and run the brief and the day cutoff by local time, instead of
  a fixed TZ env var changed by hand.
- **Cheaper chat.** A cheaper model for simple questions and/or caching the
  repeated context; a chat question costs ~$0.08 today.
- **Cheaper brief and plan.** Lower effort and fewer searches for the brief;
  the weekly plan on demand or fortnightly.

## Working rule for new features

Anything not described here or in the README needs an explicit conversation
with the user first. Build on a branch, keep ruff, mypy and the tests clean,
then merge.
