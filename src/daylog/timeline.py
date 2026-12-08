"""A day's activities laid out on a clock, for the week calendar.

Pure logic. An activity may carry (all optional):

- `at`: its start, "HH:MM";
- `until`: its end, "HH:MM" ("got home around 4");
- `hours`: how long it took (the total, across sessions);
- `sessions`: separate timed sessions of one activity, each
  `{at, until?, hours?}` ("did the 4pm, 6pm and 7pm sessions");
- `time`: `said` when the user stated the time(s), `estimated` when the
  extraction inferred them ("after lunch"). Unmarked times are estimated:
  before 2026-11-06 every `at` was a ballpark.

The logical day runs from the 4am cutoff to the next 4am, so a time before
CUTOFF is after midnight: "02:00" is 26.0, the end of the day, not its start.

Each block is one of three kinds, drawn from firmest to softest:

- `said`: where the user said, exactly;
- `estimated`: where the extraction put it;
- `guessed`: no time at all: after the thing told before it (or before the
  first timed one), moved on to the first free stretch that fits.

A block's length comes from `until`, else its hours (an activity's hours
shared across its sessions), else DEFAULT_HOURS. Overlaps that remain (a
call during a long beach day) are split into side-by-side lanes.

Measured times are a fourth kind, firmer than all three: `measured`, from
the user's devices (health.py's day files, see measures.py). A told activity
matched to a watch workout is drawn at the workout's real start and end
with the journal's words; a workout the journal never mentioned gets a
block of its own. Sleep and screen use are measured too, but sit on their
own layers so they never squeeze the activities into narrower lanes:
`sleep` (drawn full width, under everything) and `screen` (a thin strip at
the edge). A measured record is placed on the logical day it falls in: a
1am screen session is the end of the day before, and tonight's sleep, filed
under tomorrow, shows from bedtime to 4am here and from 4am to waking there.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from daylog import booked, measures
from daylog.disciplines import Graph
from daylog.health import wall
from daylog.places import AREA_KINDS

CUTOFF = 4.0  # daily.DAY_CUTOFF_HOUR's default: the logical day starts here
DAY_START = CUTOFF
DAY_END = CUTOFF + 24.0
FIRST_GUESS = 8.0
DEFAULT_HOURS = 1.0
MIN_HOURS = 0.5  # shorter is too thin to see or tap
# Logged, but not something you'd put on a calendar.
OFF_CALENDAR = ("meal",)

SAID, ESTIMATED, GUESSED, MEASURED = "said", "estimated", "guessed", "measured"
BOOKED = "booked"  # from a booking confirmation in email (booked.py)
ACTIVITY, SLEEP, SCREEN, PLACE = "activity", "sleep", "screen", "place"  # layers
TIME_FIELDS = ("at", "until", "sessions", "time")

_CLOCK = re.compile(r"(\d{1,2}):(\d{2})")


@dataclass
class Block:
    kind: str
    detail: str
    start: float  # hours since midnight; past 24 is after midnight
    end: float
    time: str = ESTIMATED  # SAID | ESTIMATED | GUESSED | MEASURED
    session: str = ""  # "2/3" for the second of three sessions
    lane: int = 0
    lanes: int = 1
    layer: str = ACTIVITY  # ACTIVITY | SLEEP | SCREEN
    source: str = ""  # for measured blocks: watch | sleep | mac | iphone | ...
    facts: dict[str, Any] = field(default_factory=dict)

    @property
    def guessed(self) -> bool:
        return self.time == GUESSED


def clock(value: Any) -> float | None:
    """'06:30' / '~6:30' -> 6.5; anything else -> None."""
    match = _CLOCK.search(str(value or ""))
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour + minute / 60


def day_clock(value: Any) -> float | None:
    """A clock time on the logical day's axis: before the cutoff is after midnight."""
    t = clock(value)
    if t is None:
        return None
    return t + 24 if t < CUTOFF else t


def hhmm(t: float) -> str:
    """6.5 -> '06:30'; 26.0 -> '02:00'."""
    minutes = round(t * 60) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return float(value)


def _span(
    at: float | None, until: float | None, hours: float | None
) -> tuple[float | None, float | None]:
    """Start and end from whatever was given; (None, None) when nothing places it."""
    if at is not None and until is not None and until > at:
        return at, until
    # An end at or before the start can't be read; the start wins.
    until = None if at is not None else until
    length = max(MIN_HOURS, hours or DEFAULT_HOURS)
    if at is not None:
        return at, at + length
    if until is not None:
        return until - length, until
    return None, None


def _clamp(start: float, end: float) -> tuple[float, float]:
    length = max(MIN_HOURS, end - start)
    start = min(max(start, DAY_START), DAY_END - MIN_HOURS)
    return start, min(start + length, DAY_END)


def _time_kind(item: dict[str, Any]) -> str:
    return SAID if item.get("time") == SAID else ESTIMATED


def _sessions(item: dict[str, Any]) -> list[dict[str, Any]]:
    raw = item.get("sessions")
    if not isinstance(raw, list):
        return []
    return [s for s in raw if isinstance(s, dict) and (clock(s.get("at")) or clock(s.get("until")))]


def _timed(item: dict[str, Any]) -> list[tuple[float, float, str]]:
    """(start, end, session label) for each timed piece of one activity, or []."""
    hours = _number(item.get("hours"))
    sessions = _sessions(item)
    if sessions:
        share = hours / len(sessions) if hours else None
        out = []
        for i, s in enumerate(sessions, 1):
            start, end = _span(
                day_clock(s.get("at")),
                day_clock(s.get("until")),
                _number(s.get("hours")) or share,
            )
            if start is not None and end is not None:
                out.append((*_clamp(start, end), f"{i}/{len(sessions)}"))
        return out
    start, end = _span(day_clock(item.get("at")), day_clock(item.get("until")), hours)
    if start is None or end is None:
        return []
    return [(*_clamp(start, end), "")]


def _free_from(start: float, length: float, taken: list[tuple[float, float]]) -> float:
    """The first start at or after `start` where `length` fits between taken spans."""
    for a, b in sorted(taken):
        if start + length <= a:
            break
        if b > start:
            start = b
    return start


def _measured_span(start: Any, end: Any, day: date) -> tuple[float, float] | None:
    """A measured record's start and end on `day`'s axis, clipped to it; None if outside."""
    a, b = wall(start), wall(end)
    if not a or not b:
        return None
    s, e = max(measures.clock_hours(a, day), DAY_START), min(measures.clock_hours(b, day), DAY_END)
    return (s, e) if e - s > 0.01 else None


def _on_day(records: list[dict[str, Any]], day: date) -> list[tuple[float, float, dict[str, Any]]]:
    """Records whose start falls on `day`'s axis (cutoff to cutoff), with their span."""
    out = []
    for r in records:
        a = wall(r.get("start"))
        span = _measured_span(r.get("start"), r.get("end"), day)
        if a and span and DAY_START <= measures.clock_hours(a, day) < DAY_END:
            out.append((span[0], span[1], r))
    return out


def _workout_facts(w: dict[str, Any]) -> dict[str, Any]:
    keys = ("kind", "minutes", "kcal", "distance_km", "hr_avg", "hr_max", "effort")
    return {k: w[k] for k in keys if w.get(k) not in (None, "")}


def _sleep_blocks(day: date, nights: list[dict[str, Any]]) -> list[Block]:
    out = []
    seen: set[tuple[Any, Any]] = set()
    for night in nights:
        key = (night.get("start"), night.get("end"))
        span = _measured_span(night.get("start"), night.get("end"), day)
        if key in seen or span is None:
            continue
        seen.add(key)
        facts = {
            k: night[k]
            for k in ("asleep_h", "deep_h", "rem_h", "core_h", "awake_h")
            if isinstance(night.get(k), int | float)
        }
        a, b = wall(night.get("start")), wall(night.get("end"))
        if a and b:
            facts["from"], facts["to"] = f"{a:%H:%M}", f"{b:%H:%M}"
            start_h, end_h = measures.clock_hours(a, day), measures.clock_hours(b, day)
            # A night crosses the 4am line, so a day shows two pieces of two
            # nights: the morning's end of last night (when you woke; the
            # night's numbers go here, as they do on the day) and the start of
            # tonight (when you went to bed; its numbers are tomorrow's).
            if start_h < DAY_START <= end_h:
                facts["part"] = "wake"
            elif start_h < DAY_END < end_h:
                facts = {"from": facts["from"], "to": facts["to"], "part": "bed"}
        out.append(Block("sleep", "", *span, MEASURED, layer=SLEEP, source="sleep", facts=facts))
    return out


def _screen_blocks(day: date, records: list[dict[str, Any]]) -> list[Block]:
    out = []
    sessions = [s for r in records for s in measures.screen_sessions(r)]
    for b in measures.screen_blocks(sessions):
        s, e = measures.clock_hours(b.start, day), measures.clock_hours(b.end, day)
        if not DAY_START <= s < DAY_END:
            continue
        top = sorted(b.apps.items(), key=lambda kv: -kv[1])[:4]
        facts = {
            "device": b.device,
            "apps": {name: round(m) for name, m in top},
            "minutes": round(sum(b.apps.values())),
        }
        out.append(
            Block(
                "screen",
                b.top,
                s,
                min(e, DAY_END),
                MEASURED,
                layer=SCREEN,
                source=b.device,
                facts=facts,
            )
        )
    return out


def day_blocks(
    frontmatter: dict[str, Any] | None,
    records: dict[str, Any] | None = None,
    next_records: dict[str, Any] | None = None,
    graph: Graph | None = None,
    day: date | None = None,
    bookings: list[dict[str, Any]] | None = None,
    visits: list[dict[str, Any]] | None = None,
    place_names: dict[str, str] | None = None,
    places: Sequence[Mapping[str, Any]] | None = None,
) -> list[Block]:
    """The day's blocks, told, measured and booked.

    `records` and `next_records` are the measured files (health.read_days) for
    `day`'s date and the one after: the logical day runs past midnight, and
    tonight's sleep is filed under tomorrow. `bookings` are the day's from
    email (booked.read). Without either, only the journal.

    A told activity takes a watch workout's times first; failing that, a
    matching booking's, unless the user said the time (a said time wins over
    a booking, never over the watch). A booking nothing matches is drawn as
    its own `booked` block: planned, not proof it happened.

    Still unmatched and not said, a told activity takes the times of a phone
    stay (`visits`) that fits it: at the place it names, or, naming none, at a
    known place of the sport's kind (a paraglide at a fly site) — see
    match_stays. `places` (the tree's nodes) is what tells the kinds apart."""
    items = [
        item
        for item in (frontmatter or {}).get("activities") or []
        if isinstance(item, dict) and item.get("type") not in OFF_CALENDAR
    ]
    if day is not None and visits and _on_day(visits, day):
        # The phone drew the day's moves on the place strip: a drive told
        # without a stated time would only sit beside it as a second guess.
        items = [i for i in items if not (i.get("type") == "travel" and i.get("time") != SAID)]
    timed = [_timed(item) for item in items]
    files = [r for r in (records, next_records) if r]
    if day is None or not (files or bookings or visits):
        blocks = _journal_blocks(items, timed, {}, [])
        _lay_out_lanes(blocks)
        return blocks

    workouts = _on_day(measures.sessions([w for r in files for w in r.get("workouts") or []]), day)
    # Every piece the journal told, timed or not, may be a watch workout. A unit
    # is activity * 100 + its piece (99 for an untimed activity).
    units: list[tuple[int, str, float | None, float]] = []
    for i, (item, pieces) in enumerate(zip(items, timed, strict=True)):
        kind = str(item.get("type", "?"))
        if pieces:
            units += [(i * 100 + j, kind, s, e - s) for j, (s, e, _) in enumerate(pieces)]
        else:
            units.append((i * 100 + 99, kind, None, _number(item.get("hours")) or DEFAULT_HOURS))
    # Ground school, theory and dry drills record no workout of their own.
    grounded = {
        u[0]
        for u in units
        if str(items[u[0] // 100].get("training") or "").lower() in ("ground", "theory", "drill")
    }
    matched = measures.match_workouts(units, [w for _, _, w in workouts], graph, day, grounded)
    booked_records = _on_day(booked.as_records(day, bookings or []), day)
    open_units = [
        u for u in units if u[0] not in matched and items[u[0] // 100].get("time") != SAID
    ]
    matched.update(
        measures.match_workouts(open_units, [b for _, _, b in booked_records], graph, day)
    )
    if visits:
        nodes = {str(n["id"]): n for n in places or [] if n.get("id")}
        still_open = [u for u in open_units if u[0] not in matched]
        matched.update(match_stays(still_open, items, stays(day, visits), graph, nodes))
    nights = [n for r in files for n in r.get("sleep") or []]
    sleep = _sleep_blocks(day, nights)
    blocks = _journal_blocks(items, timed, matched, [(b.start, b.end) for b in sleep], day)
    used = {id(w) for w in matched.values()}
    for start, end, w in workouts:
        if id(w) not in used:
            kind = str(w.get("kind") or "workout").strip().lower()
            blocks.append(
                Block(kind, "", start, end, MEASURED, source="watch", facts=_workout_facts(w))
            )
    for start, end, b in booked_records:
        if id(b) not in used:
            blocks.append(
                Block(
                    str(b["kind"]),
                    str(b["title"]),
                    start,
                    end,
                    BOOKED,
                    source="email",
                    facts=_booking_facts(b),
                )
            )
    _lay_out_lanes(blocks)
    strip = _place_blocks(day, visits or [], frontmatter, place_names)
    return blocks + sleep + _screen_blocks(day, files) + strip


# A meal's rough window, hours on the day's axis, by what the journal says.
MEAL_WINDOWS: dict[str, tuple[float, float]] = {
    "breakfast": (6, 11),
    "brunch": (9, 14),
    "late morning": (9.5, 12.5),
    "lunch": (11, 15),
    "afternoon": (12, 18),
    "dinner": (17, 23),
    "evening": (17, 23),
    "night": (19, 27),
    "late night": (21, 28),
}
MIN_TRAVEL_HOURS = 5 / 60
# A longer gap between stays is the phone not knowing, not one long drive.
MAX_TRAVEL_HOURS = 3.0
MIN_TRAVEL_M = 300.0


def note_places(
    frontmatter: dict[str, Any] | None, names: dict[str, str] | None = None
) -> list[tuple[float, float, str, str | None]]:
    """Where the day's notes say the user was, roughly when: (start, end, name,
    place id or None) for each activity or meal that names a place."""
    out: list[tuple[float, float, str, str | None]] = []
    fm = frontmatter or {}
    for item in fm.get("activities") or []:
        if not isinstance(item, dict):
            continue
        pid = item.get("place")
        name = (names or {}).get(str(pid)) if pid else None
        name = name or item.get("place_mention")
        if not name:
            continue
        for s, e, _ in _timed(item):
            out.append((s, e, str(name), str(pid) if pid else None))
    for meal in fm.get("meals") or []:
        if not isinstance(meal, dict):
            continue
        pid = meal.get("place")
        name = (names or {}).get(str(pid)) if pid else None
        name = name or meal.get("place_mention")
        if not name:
            continue
        when = str(meal.get("when") or "").strip().lower()
        t = day_clock(when)
        window = (t - 0.5, t + 1.5) if t is not None else MEAL_WINDOWS.get(when)
        if window:
            out.append((window[0], window[1], str(name), str(pid) if pid else None))
    return out


def best_note_place(
    start: float, end: float, candidates: list[tuple[float, float, str, str | None]]
) -> tuple[str, str | None] | None:
    """The noted place a stay overlaps most (at least 15 minutes), if one."""
    scored = [
        (min(end, e) - max(start, s), name, pid)
        for s, e, name, pid in candidates
        if min(end, e) - max(start, s) >= 0.25
    ]
    if not scored:
        return None
    _, name, pid = max(scored, key=lambda t: t[0])
    return name, pid


MERGE_GAP_HOURS = 20 / 60  # back-to-back stays this close at one spot are one stay
SAME_SPOT_M = 200.0
NIGHT_STAY_HOURS = 3.0  # a stay running past midnight this long is where you slept
SHORT_STOP_HOURS = 20 / 60  # an unnamed stop shorter than this folds into the trip
REJOIN_GAP_HOURS = 1.0


def _close(a: Mapping[str, Any], b: Mapping[str, Any], metres: float) -> bool:
    from daylog.location_feed import distance_m

    coords = [a.get("lat"), a.get("lon"), b.get("lat"), b.get("lon")]
    if not all(isinstance(x, int | float) for x in coords):
        return False
    return distance_m(*[float(x) for x in coords]) <= metres  # type: ignore[arg-type]


def stays(day: date, visits: list[dict[str, Any]]) -> list[tuple[float, float, dict[str, Any]]]:
    """The day's stays, back-to-back ones at the same spot joined: the stay
    split at midnight, or broken by a GPS blip, is one stay. A named stay
    keeps its name when joined to an unnamed one there."""
    return _join(sorted(_on_day(visits, day), key=lambda t: t[0]), MERGE_GAP_HOURS)


def _join(
    found: list[tuple[float, float, dict[str, Any]]], gap: float
) -> list[tuple[float, float, dict[str, Any]]]:
    """Consecutive stays at one spot no more than `gap` hours apart, as one."""
    out: list[tuple[float, float, dict[str, Any]]] = []
    for start, end, v in found:
        if out:
            p_start, p_end, p = out[-1]
            same_place = p.get("place") == v.get("place") or not (p.get("place") and v.get("place"))
            if start - p_end <= gap and same_place and _close(p, v, SAME_SPOT_M):
                out[-1] = (p_start, max(p_end, end), p if p.get("place") else v)
                continue
        out.append((start, end, v))
    return out


def _place_blocks(
    day: date,
    visits: list[dict[str, Any]],
    frontmatter: dict[str, Any] | None = None,
    names: dict[str, str] | None = None,
) -> list[Block]:
    """Where the phone says the user was (location_feed.py), as a strip at the
    column's left edge, with the trips between stops. `visits` covers `day`'s
    date and the one after. A place the notes name labels the one unnamed
    stay that lines up with it best (`guess` in its facts), never the night's
    bed, so a dinner spot isn't stamped on every evening stop."""
    from daylog.location_feed import distance_m

    candidates = note_places(frontmatter, names)
    day_stays = stays(day, visits)
    # A short unnamed stop between two others (a red light, fuel, a pickup) is
    # part of the trip around it, not a place of its own.
    day_stays = [
        t
        for k, t in enumerate(day_stays)
        if t[2].get("name") or t[1] - t[0] >= SHORT_STOP_HOURS or k in (0, len(day_stays) - 1)
    ]
    # Back at the same spot within the hour (a lunch run): still one stay.
    day_stays = _join(day_stays, REJOIN_GAP_HOURS)
    best: dict[str, tuple[float, int, str | None]] = {}
    for k, (start, end, v) in enumerate(day_stays):
        if v.get("name") or (end > 24 and end - start >= NIGHT_STAY_HOURS):
            continue
        for c_start, c_end, c_name, c_pid in candidates:
            overlap = min(end, c_end) - max(start, c_start)
            if overlap >= 0.25 and (c_name not in best or overlap > best[c_name][0]):
                best[c_name] = (overlap, k, c_pid)
    guessed = {k: (name, pid) for name, (_, k, pid) in best.items()}

    out: list[Block] = []
    previous: tuple[float, dict[str, Any], str] | None = None
    for k, (start, end, v) in enumerate(day_stays):
        facts: dict[str, Any] = {
            k2: v[k2] for k2 in ("place", "lat", "lon") if v.get(k2) is not None
        }
        name = str(v.get("name") or "")
        if not name and k in guessed:
            name, facts["guess"] = guessed[k][0], True
            if guessed[k][1]:
                facts["noted_place"] = guessed[k][1]
        if previous is not None:
            p_end, p_visit, _ = previous
            gap = start - p_end
            lat_lon = [p_visit.get("lat"), p_visit.get("lon"), v.get("lat"), v.get("lon")]
            if MIN_TRAVEL_HOURS <= gap <= MAX_TRAVEL_HOURS and all(
                isinstance(x, int | float) for x in lat_lon
            ):
                metres = distance_m(*[float(x) for x in lat_lon])  # type: ignore[arg-type]
                if metres >= MIN_TRAVEL_M:
                    out.append(
                        Block(
                            "travel",
                            f"to {name or 'the next stop'}",
                            p_end,
                            start,
                            MEASURED,
                            layer=PLACE,
                            source="phone",
                            facts={"minutes": round(gap * 60), "km": round(metres / 1000, 1)},
                        )
                    )
        out.append(
            Block("place", name, start, end, MEASURED, layer=PLACE, source="phone", facts=facts)
        )
        previous = (end, v, name)
    return out


# The kinds of place a sport happens at (by discipline id, matched through the
# graph's lineage, so a tow-foil session counts as foil): a phone stay at one
# can time it.
STAY_KINDS: dict[str, tuple[str, ...]] = {
    "surf": ("surf_spot", "wave_pool"),
    "foil": ("surf_spot", "wind_spot", "wave_pool"),
    "kite": ("wind_spot",),
    "diving": ("dive_site",),
    "paraglide": ("fly_site",),
    "speedfly": ("fly_site",),
    "paramotor": ("fly_site",),
    "hike": ("hike", "viewpoint"),
}
# A stay longer than this is a base (where you slept), not a session.
MAX_STAY_HOURS = 10.0
STAY_MATCH_RADIUS_M = 250.0  # location_feed.PLACE_RADIUS_M


def _place_kinds_for(graph: Graph | None, activity_type: str) -> set[str]:
    ids = {activity_type.strip().lower()}
    resolved = graph.resolve(activity_type) if graph else None
    if graph and resolved:
        ids |= graph.lineage(resolved)
    return {kind for i in ids for kind in STAY_KINDS.get(i, ())}


def _near(node: Mapping[str, Any], visit: Mapping[str, Any]) -> bool:
    from daylog.location_feed import distance_m

    coords = [node.get("lat"), node.get("lon"), visit.get("lat"), visit.get("lon")]
    if not all(isinstance(x, int | float) for x in coords):
        return False
    return distance_m(*[float(x) for x in coords]) <= STAY_MATCH_RADIUS_M  # type: ignore[arg-type]


def match_stays(
    units: list[tuple[int, str, float | None, float]],
    items: list[dict[str, Any]],
    stays: list[tuple[float, float, dict[str, Any]]],
    graph: Graph | None,
    nodes: Mapping[str, Mapping[str, Any]],
) -> dict[int, dict[str, Any]]:
    """{unit: stay record} for told activities a phone stay can time.

    A stay fits an activity that names a spot when it's at that spot (named
    after it, or within ~250 m of its coordinates); one that names no spot (or
    only a town) when it's at a known place of the sport's kind. Near the
    estimated time (within MATCH_WINDOW_HOURS) if there is one; nearest wins,
    then the longer stay. Each stay times one activity. The block starts when
    the stay did and lasts the hours told, never past the stay's end."""
    out: dict[int, dict[str, Any]] = {}
    taken: set[int] = set()
    for unit, a_type, at, length in units:
        item = items[unit // 100]
        pid = str(item.get("place") or "")
        spot = nodes.get(pid) if pid else None
        if spot is not None and spot.get("kind") in AREA_KINDS:
            spot, pid = None, ""
        kinds = _place_kinds_for(graph, a_type) if not pid else set()
        best: tuple[tuple[float, float], int] | None = None
        for k, (s, e, visit) in enumerate(stays):
            if k in taken or e - s > MAX_STAY_HOURS:
                continue
            at_place = str(visit.get("place") or "")
            if pid:
                fits = at_place == pid or (not at_place and spot is not None and _near(spot, visit))
            else:
                fits = bool(at_place) and nodes.get(at_place, {}).get("kind") in kinds
            if not fits:
                continue
            gap = 0.0 if at is None else max(0.0, max(at, s) - min(at + length, e))
            if gap > measures.MATCH_WINDOW_HOURS:
                continue
            score = (gap, -(e - s))
            if best is None or score < best[0]:
                best = (score, k)
        if best is None:
            continue
        taken.add(best[1])
        _, _, visit = stays[best[1]]
        told = None if item.get("sessions") else _number(item.get("hours"))
        out[unit] = _stay_record(visit, told)
    return out


def _stay_record(visit: Mapping[str, Any], hours: float | None) -> dict[str, Any]:
    start, end = wall(visit.get("start")), wall(visit.get("end"))
    assert start is not None and end is not None  # _on_day kept only readable stays
    if hours and start + timedelta(hours=hours) < end:
        end_stamp = (start + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    else:
        end_stamp = str(visit.get("end"))
    return {
        "start": visit.get("start"),
        "end": end_stamp,
        "_stay": True,
        "place": visit.get("place"),
        "name": visit.get("name"),
        "stay": f"{start:%H:%M}–{end:%H:%M}",
    }


def _booking_facts(b: dict[str, Any]) -> dict[str, Any]:
    return {k: b[k] for k in ("title", "place", "source") if b.get(k)}


def _matched_block(
    kind: str, detail: str, start: float, end: float, w: dict[str, Any], session: str = ""
) -> Block:
    """A told activity drawn at a workout's (measured), a phone stay's
    (measured) or a booking's times."""
    if w.get("_stay"):
        facts = {k: w[k] for k in ("place", "name", "stay") if w.get(k)}
        return Block(kind, detail, start, end, MEASURED, session, source="phone", facts=facts)
    if w.get("_booked"):
        return Block(
            kind, detail, start, end, BOOKED, session, source="email", facts=_booking_facts(w)
        )
    return Block(
        kind, detail, start, end, MEASURED, session, source="watch", facts=_workout_facts(w)
    )


def _journal_blocks(
    items: list[dict[str, Any]],
    timed: list[list[tuple[float, float, str]]],
    matched: dict[int, dict[str, Any]],
    asleep: list[tuple[float, float]],
    day: date | None = None,
) -> list[Block]:
    """The told activities; a piece matched to a watch workout takes its real times."""

    def measured(unit: int) -> tuple[float, float] | None:
        w = matched.get(unit)
        return _measured_span(w.get("start"), w.get("end"), day) if w and day else None

    for i, pieces in enumerate(timed):
        timed[i] = [
            (*(measured(i * 100 + j) or (s, e)), label) for j, (s, e, label) in enumerate(pieces)
        ]
    taken = [(s, e) for pieces in timed for s, e, _ in pieces] + asleep
    blocks: list[Block] = []
    marks: list[tuple[int, str]] = []
    cursor: float | None = None  # where the thing told before ended
    for i, (item, pieces) in enumerate(zip(items, timed, strict=True)):
        kind, detail = str(item.get("type", "?")), str(item.get("detail") or "")
        # Where this activity's blocks start, to mark training on them after.
        marks.append((len(blocks), str(item.get("training") or "").strip().lower()))
        if pieces:
            when = _time_kind(item)
            for j, (start, end, label) in enumerate(pieces):
                w = matched.get(i * 100 + j)
                if w and day:
                    blocks.append(_matched_block(kind, detail, start, end, w, label))
                else:
                    blocks.append(Block(kind, detail, start, end, when, label))
            cursor = max(e for _, e, _ in pieces)
            continue
        span = measured(i * 100 + 99)
        if span:
            blocks.append(_matched_block(kind, detail, *span, matched[i * 100 + 99]))
            cursor = span[1]
            continue
        length = max(MIN_HOURS, _number(item.get("hours")) or DEFAULT_HOURS)
        if cursor is None:
            # The first thing told, untimed: just before the next timed thing if
            # there's room, else the first free stretch after the morning guess.
            later = [p[0][0] for p in timed[i + 1 :] if p]
            if (
                later
                and later[0] - length >= FIRST_GUESS - 1
                and not _overlaps(later[0] - length, later[0], taken)
            ):
                start = later[0] - length
            else:
                start = _free_from(FIRST_GUESS, length, taken)
        else:
            start = _free_from(cursor, length, taken)
        start, end = _clamp(start, start + length)
        blocks.append(Block(kind, detail, start, end, GUESSED))
        taken.append((start, end))
        cursor = end
    for k, (first, practice) in enumerate(marks):
        last = marks[k + 1][0] if k + 1 < len(marks) else len(blocks)
        if practice:
            for b in blocks[first:last]:
                b.facts = {**b.facts, "training": practice}
    return blocks


def _overlaps(start: float, end: float, taken: list[tuple[float, float]]) -> bool:
    return any(a < end and start < b for a, b in taken)


def _lay_out_lanes(blocks: list[Block]) -> None:
    """Side-by-side lanes for overlapping blocks, per cluster of overlaps."""
    ordered = sorted(blocks, key=lambda b: (b.start, b.end))
    cluster: list[Block] = []
    lane_ends: list[float] = []
    cluster_end = -1.0

    def close() -> None:
        for b in cluster:
            b.lanes = len(lane_ends)

    for b in ordered:
        if cluster and b.start >= cluster_end:
            close()
            cluster, lane_ends = [], []
        for i, lane_end in enumerate(lane_ends):
            if lane_end <= b.start:
                b.lane, lane_ends[i] = i, b.end
                break
        else:
            b.lane = len(lane_ends)
            lane_ends.append(b.end)
        cluster.append(b)
        cluster_end = max(cluster_end, b.end)
    if cluster:
        close()


# -- tidying what the extraction wrote ------------------------------------------------


def tidy_times(activity: dict[str, Any]) -> None:
    """Normalise one extracted activity's time fields in place: clock strings as
    'HH:MM', sessions kept only when they carry a time, `time` only said or
    estimated, the first session's start mirrored to `at`. Drops what can't be read."""
    for key in ("at", "until"):
        if key in activity:
            t = clock(activity[key])
            if t is None:
                del activity[key]
            else:
                activity[key] = hhmm(t)
    if "sessions" in activity:
        tidy: list[dict[str, Any]] = []
        for s in activity["sessions"] if isinstance(activity["sessions"], list) else []:
            if not isinstance(s, dict):
                continue
            one: dict[str, Any] = {}
            for key in ("at", "until"):
                t = clock(s.get(key))
                if t is not None:
                    one[key] = hhmm(t)
            if _number(s.get("hours")):
                one["hours"] = s["hours"]
            if "at" in one or "until" in one:
                tidy.append(one)
        if len(tidy) > 1:
            activity["sessions"] = tidy
            first = tidy[0].get("at")
            if first:
                activity["at"] = first
        else:
            del activity["sessions"]
            if tidy:  # one session is just the activity's own time
                for key, value in tidy[0].items():
                    activity.setdefault(key, value)
    if activity.get("time") not in (SAID, ESTIMATED) or not (
        "at" in activity or "until" in activity
    ):
        activity.pop("time", None)


def keep_said_times(old: list[Any] | None, new: list[Any] | None) -> int:
    """Carry times the user stated from a day's old record onto its rebuilt one.

    The nightly reconcile re-extracts the whole day; when it comes back with a
    softer time (or none) for an activity whose time was said, keep the said
    one. Matched by type, in order. Returns how many were carried."""
    spare = [a for a in old or [] if isinstance(a, dict) and a.get("time") == SAID]
    carried = 0
    for activity in new or []:
        if not isinstance(activity, dict) or activity.get("time") == SAID:
            continue
        match = next((a for a in spare if a.get("type") == activity.get("type")), None)
        if match is None:
            continue
        spare.remove(match)
        for key in TIME_FIELDS:
            activity.pop(key, None)
            if key in match:
                activity[key] = match[key]
        if activity.get("hours") is None and match.get("hours") is not None:
            activity["hours"] = match["hours"]
        carried += 1
    return carried
