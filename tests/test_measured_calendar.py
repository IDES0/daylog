"""Watch workouts, sleep and screen time on the week calendar (invented data)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from daylog import measures, timeline
from daylog.disciplines import Graph

DAY = date(2026, 11, 20)
NEXT = date(2026, 11, 21)


def _graph() -> Graph:
    return Graph(
        {
            "water": {"name": "Water"},
            "body": {"name": "Body"},
            "surf": {"name": "Surfing", "parents": ["water"], "status": "active"},
            "foil": {"name": "Foiling", "parents": ["water"], "status": "active"},
            "wing_foil": {"name": "Wingfoil", "parents": ["foil"], "status": "active"},
            "gym": {"name": "Gym", "parents": ["body"], "status": "active"},
        }
    )


def _w(kind: str, start: str, end: str, **extra: object) -> dict[str, Any]:
    return {"id": f"{kind}-{start}", "kind": kind, "start": start, "end": end, **extra}


SURF = _w(
    "Surfing",
    "2026-11-20 06:40:00 -0600",
    "2026-11-20 08:25:00 -0600",
    minutes=105,
    hr_avg=128,
    kcal=500,
)
WALK = _w("Walking", "2026-11-20 18:00:00 -0600", "2026-11-20 18:45:00 -0600", minutes=45)


def by_layer(blocks: list[timeline.Block], layer: str) -> list[timeline.Block]:
    return [b for b in blocks if b.layer == layer]


def test_a_told_surf_takes_the_watch_times() -> None:
    fm = {"activities": [{"type": "surf", "at": "08:00", "hours": 2, "detail": "big day"}]}
    blocks = timeline.day_blocks(fm, {"workouts": [SURF, WALK]}, None, _graph(), DAY)
    surf, walk = by_layer(blocks, "activity")
    assert (surf.kind, surf.detail, surf.time, surf.source) == (
        "surf",
        "big day",
        "measured",
        "watch",
    )
    assert (surf.start, surf.end) == (6 + 40 / 60, 8 + 25 / 60)
    assert surf.facts["hr_avg"] == 128
    # The walk was never told: it gets its own block, under Apple's name.
    assert (walk.kind, walk.time, walk.start) == ("walking", "measured", 18.0)


def test_without_measurements_the_journal_alone_is_unchanged() -> None:
    fm = {"activities": [{"type": "surf", "at": "08:00", "hours": 2}]}
    assert timeline.day_blocks(fm) == timeline.day_blocks(fm, None, None, _graph(), DAY)
    (b,) = timeline.day_blocks(fm)
    assert (b.start, b.time) == (8.0, "estimated")


def test_a_far_off_workout_of_the_same_sport_is_not_the_told_one() -> None:
    fm = {"activities": [{"type": "surf", "at": "16:00", "hours": 1}]}
    blocks = timeline.day_blocks(fm, {"workouts": [SURF]}, None, _graph(), DAY)
    assert sorted((b.kind, b.time) for b in blocks) == [
        ("surf", "estimated"),
        ("surfing", "measured"),
    ]


def test_generic_workouts_match_a_sport_only_by_overlap_and_untimed_by_sport() -> None:
    other = _w("Water Sports", "2026-11-20 10:00:00 -0600", "2026-11-20 11:30:00 -0600")
    fm = {
        "activities": [
            {"type": "wing_foil", "at": "10:30", "hours": 1},
            {"type": "gym"},  # untimed: matched by sport alone
        ]
    }
    lift = _w(
        "Traditional Strength Training", "2026-11-20 17:00:00 -0600", "2026-11-20 18:00:00 -0600"
    )
    blocks = timeline.day_blocks(fm, {"workouts": [other, lift]}, None, _graph(), DAY)
    wing, gym = by_layer(blocks, "activity")
    assert (wing.kind, wing.start, wing.end, wing.time) == ("wing_foil", 10.0, 11.5, "measured")
    assert (gym.kind, gym.start, gym.time) == ("gym", 17.0, "measured")


def test_sleep_is_split_across_logical_days_and_guesses_avoid_it() -> None:
    last_night = {
        "start": "2026-11-19 23:30:00 -0600",
        "end": "2026-11-20 08:30:00 -0600",
        "asleep_h": 8.2,
    }
    tonight = {
        "start": "2026-11-20 23:00:00 -0600",
        "end": "2026-11-21 06:00:00 -0600",
        "asleep_h": 6.5,
    }
    fm = {"activities": [{"type": "gym"}]}  # untimed: the morning guess is 8:00
    blocks = timeline.day_blocks(fm, {"sleep": [last_night]}, {"sleep": [tonight]}, _graph(), DAY)
    morning, evening = by_layer(blocks, "sleep")
    assert (morning.start, morning.end) == (4.0, 8.5)  # from the cutoff to waking
    assert (evening.start, evening.end) == (23.0, 28.0)  # to the next cutoff
    assert morning.facts["from"] == "23:30" and morning.facts["asleep_h"] == 8.2
    (gym,) = by_layer(blocks, "activity")
    assert gym.time == "guessed" and gym.start == 8.5


def test_screen_time_is_a_coalesced_strip_including_after_midnight() -> None:
    def s(app: str, start: str, end: str, site: str = "") -> dict[str, Any]:
        return {"device": "mac", "app": app, "site": site, "start": start, "end": end}

    today = {
        "screen": [
            s("Code", "2026-11-20 09:00:00 -0600", "2026-11-20 09:50:00 -0600"),
            s("Dia", "2026-11-20 09:55:00 -0600", "2026-11-20 10:20:00 -0600", "github.com"),
            s("Messages", "2026-11-20 13:00:00 -0600", "2026-11-20 13:02:00 -0600"),  # too short
        ]
    }
    after_midnight = {
        "screen": [
            s("Dia", "2026-11-21 00:10:00 -0600", "2026-11-21 01:40:00 -0600", "youtube.com")
        ],
        "screen_events": [
            {
                "device": "iphone",
                "app": "Instagram",
                "event": "open",
                "at": "2026-11-21 00:30:00 -0600",
            },
            {
                "device": "iphone",
                "app": "Instagram",
                "event": "close",
                "at": "2026-11-21 00:55:00 -0600",
            },
        ],
    }
    blocks = by_layer(timeline.day_blocks({}, today, after_midnight, _graph(), DAY), "screen")
    work, late, phone = sorted(blocks, key=lambda b: (b.start, b.source))
    assert (work.start, work.end, work.detail) == (9.0, 10 + 20 / 60, "Code")
    assert work.facts["apps"] == {"Code": 50, "github.com": 25}
    assert (late.start, late.end, late.detail, late.source) == (
        24 + 10 / 60,
        25 + 40 / 60,
        "youtube.com",
        "mac",
    )
    assert (phone.source, phone.detail, phone.facts["minutes"]) == ("iphone", "Instagram", 25)


def test_paired_events_cap_an_unclosed_open() -> None:
    sessions = measures.paired_events(
        [
            {"app": "TikTok", "event": "open", "at": "2026-11-20 22:00:00"},
            {"app": "Maps", "event": "open", "at": "2026-11-20 22:10:00"},
            {"app": "Maps", "event": "close", "at": "2026-11-20 22:15:00"},
            {"app": "YouTube", "event": "open", "at": "2026-11-20 23:00:00"},
        ]
    )
    assert [(x.app, x.minutes) for x in sessions] == [("TikTok", 10), ("Maps", 5), ("YouTube", 30)]


def test_screen_minutes_prefers_a_devices_daily_totals() -> None:
    records = {
        "screen": [
            {
                "device": "mac",
                "app": "Code",
                "start": "2026-11-20 09:00:00",
                "end": "2026-11-20 10:00:00",
            }
        ],
        "screen_events": [
            {"device": "iphone", "app": "Instagram", "event": "open", "at": "2026-11-20 22:00:00"},
            {"device": "iphone", "app": "Instagram", "event": "close", "at": "2026-11-20 22:20:00"},
        ],
        "screen_totals": [
            {"device": "iphone", "app": "Instagram", "minutes": 75},
            {"device": "iphone", "app": "Safari", "minutes": 30},
        ],
    }
    assert measures.screen_minutes(records) == {
        "iphone": {"Instagram": 75.0, "Safari": 30.0},
        "mac": {"Code": 60.0},
    }


def test_same_sport_through_the_graph() -> None:
    g = _graph()
    assert measures.same_sport(g, "surf", "Surfing")
    assert measures.same_sport(None, "gym", "Functional Strength Training")
    assert not measures.same_sport(g, "wing_foil", "Surfing")
    assert not measures.same_sport(g, "surf", "Other")
    assert measures.clock_hours(datetime(2026, 11, 21, 1, 30), DAY) == 25.5


def test_feed_events_for_blocks_and_nights() -> None:
    from zoneinfo import ZoneInfo

    from daylog import calendar_feed

    tz = ZoneInfo("America/Chicago")
    fm = {"activities": [{"type": "surf", "at": "08:00", "hours": 2}, {"type": "gym"}]}
    night = {
        "start": "2026-11-19 23:30:00 -0600",
        "end": "2026-11-20 08:30:00 -0600",
        "asleep_h": 8.2,
    }
    records = {
        "workouts": [SURF],
        "sleep": [night],
        "screen": [
            {
                "device": "mac",
                "app": "Code",
                "start": "2026-11-20 13:00:00",
                "end": "2026-11-20 13:20:00",
            },
            {
                "device": "mac",
                "app": "Dia",
                "site": "youtube.com",
                "start": "2026-11-20 23:00:00",
                "end": "2026-11-21 00:00:00",
            },
        ],
    }
    blocks = timeline.day_blocks(fm, records, None, _graph(), DAY)
    events = calendar_feed.block_events(DAY, blocks, tz)
    titles = [e["summary"] for e in events]
    assert titles == [
        "surf ⌚",
        "≈gym",
        "Mac: youtube.com (1 h 00)",
    ]  # short Code stretch and sleep left out
    surf = events[0]
    assert surf["start"] == datetime(2026, 11, 20, 6, 40, tzinfo=tz)
    assert "Measured by your watch." in surf["description"] and "hr avg 128" in surf["description"]
    (sleep,) = calendar_feed.sleep_events([night], tz)
    assert sleep["summary"] == "Sleep 8.2 h"
    assert (sleep["start"], sleep["end"]) == (
        datetime(2026, 11, 19, 23, 30, tzinfo=tz),
        datetime(2026, 11, 20, 8, 30, tzinfo=tz),
    )
    feed = calendar_feed.build_feed([], [], [], events + [sleep]).decode()
    assert feed.count("BEGIN:VEVENT") == 4


def test_real_watch_quirks_blips_split_sessions_and_apple_names() -> None:
    surf = [
        _w("Surfing Sports", "2026-11-20 01:08:56 -0600", "2026-11-20 01:10:11 -0600", minutes=1.3),
        _w(
            "Surfing Sports",
            "2026-11-20 09:54:30 -0600",
            "2026-11-20 10:19:12 -0600",
            minutes=24.7,
            kcal=220,
            hr_avg=135,
            hr_max=166,
        ),
        _w(
            "Surfing Sports",
            "2026-11-20 10:23:48 -0600",
            "2026-11-20 10:50:27 -0600",
            minutes=26.6,
            kcal=224,
            hr_avg=130,
            hr_max=169,
        ),
    ]
    (one,) = measures.sessions(surf)
    assert (one["start"], one["end"], one["pieces"]) == (surf[1]["start"], surf[2]["end"], 2)
    assert (one["minutes"], one["kcal"], one["hr_max"], one["hr_avg"]) == (51.3, 444.0, 169.0, 132)
    fm = {"activities": [{"type": "surf", "hours": 1}]}
    (block,) = timeline.day_blocks(fm, {"workouts": surf}, None, _graph(), DAY)
    assert (block.kind, block.time, block.start) == ("surf", "measured", 9 + 54.5 / 60)
    assert measures.same_sport(_graph(), "surf", "Surfing Sports")
    assert measures.same_sport(None, "paddle", "Paddle Sports")


# -- phone stays time told activities ---------------------------------------------------

FLY_DAY = date(2026, 12, 3)
PLACES: list[dict[str, Any]] = [
    {"id": "lakeside", "name": "Lakeside", "kind": "town"},
    {
        "id": "high-launch",
        "name": "High Launch",
        "kind": "fly_site",
        "lat": 45.0616,
        "lon": -110.0910,
    },
    {"id": "school", "name": "Fly school", "kind": "venue", "lat": 45.0387, "lon": -110.0988},
]


def _stay(start: str, end: str, lat: float, lon: float, **extra: object) -> dict[str, Any]:
    return {
        "start": f"2026-12-03 {start}:00 -0600",
        "end": f"2026-12-03 {end}:00 -0600",
        "lat": lat,
        "lon": lon,
        **extra,
    }


STAYS = [
    _stay("00:00", "08:37", 45.1854, -110.1275),  # the night in town: a base, never a session
    _stay("09:46", "11:22", 45.062, -110.0904, place="high-launch", name="High Launch"),
    _stay("11:48", "15:45", 45.0387, -110.0988),
    _stay("16:14", "16:24", 45.062, -110.0905, place="high-launch", name="High Launch"),
]


def _fly_graph() -> Graph:
    return Graph(
        {
            "air": {"name": "Air"},
            "paraglide": {"name": "Paragliding", "parents": ["air"], "status": "active"},
        }
    )


def test_an_estimated_session_takes_a_fitting_stays_times() -> None:
    fm = {"activities": [{"type": "paraglide", "at": "10:00", "hours": 1, "detail": "launches"}]}
    [fly] = by_layer(
        timeline.day_blocks(fm, None, None, _fly_graph(), FLY_DAY, None, STAYS, None, PLACES),
        "activity",
    )
    assert (fly.time, fly.source, fly.facts["name"]) == ("measured", "phone", "High Launch")
    # Starts when the stay did; lasts the hour told, inside the 09:46–11:22 stay.
    assert (fly.start, fly.end) == (9 + 46 / 60, 10 + 46 / 60)
    assert fly.facts["stay"] == "09:46–11:22"


def test_a_session_naming_its_spot_takes_that_spots_stay_even_unnamed() -> None:
    fm = {"activities": [{"type": "ground handling", "place": "school", "at": "13:00"}]}
    [act] = by_layer(
        timeline.day_blocks(fm, None, None, _fly_graph(), FLY_DAY, None, STAYS, None, PLACES),
        "activity",
    )
    assert (act.time, act.source, act.start) == ("measured", "phone", 11 + 48 / 60)
    assert act.end == 15.75  # no hours told: the whole stay


def test_a_said_time_far_off_times_and_unknown_kinds_keep_their_own_times() -> None:
    def blocks(fm: dict[str, Any]) -> list[timeline.Block]:
        return by_layer(
            timeline.day_blocks(fm, None, None, _fly_graph(), FLY_DAY, None, STAYS, None, PLACES),
            "activity",
        )

    [said] = blocks({"activities": [{"type": "paraglide", "at": "10:30", "time": "said"}]})
    assert (said.time, said.start) == ("said", 10.5)
    [far] = blocks({"activities": [{"type": "paraglide", "at": "20:00"}]})
    assert far.time == "estimated"
    # A lunch has no place kind: a stay alone never times it.
    [other] = blocks({"activities": [{"type": "lunch break", "at": "12:00"}]})
    assert other.time == "estimated"


def test_the_watch_still_wins_over_a_stay() -> None:
    fm = {"activities": [{"type": "paraglide", "at": "10:00"}]}
    workout = {
        "id": "p",
        "kind": "Paragliding",
        "start": "2026-12-03 10:05:00 -0600",
        "end": "2026-12-03 10:35:00 -0600",
    }
    [fly] = by_layer(
        timeline.day_blocks(
            fm, {"workouts": [workout]}, None, _fly_graph(), FLY_DAY, None, STAYS, None, PLACES
        ),
        "activity",
    )
    assert fly.source == "watch"


def test_an_evening_other_workout_is_the_days_flight_not_the_ground_school() -> None:
    fm = {
        "activities": [
            {"type": "paraglide", "training": "ground", "at": "09:00", "hours": 1.5},
            {"type": "paraglide", "detail": "solo flight later that day", "at": "13:00"},
        ]
    }
    other = {
        "id": "o",
        "kind": "Other",
        "start": "2026-12-03 17:15:00 -0600",
        "end": "2026-12-03 17:40:00 -0600",
    }
    blocks = by_layer(
        timeline.day_blocks(fm, {"workouts": [other]}, None, _fly_graph(), FLY_DAY), "activity"
    )
    ground, flight = sorted(blocks, key=lambda b: b.start)
    assert (flight.source, flight.start, flight.detail) == (
        "watch",
        17.25,
        "solo flight later that day",
    )
    assert (ground.time, ground.facts["training"]) == ("estimated", "ground")
    assert len(blocks) == 2  # the workout isn't drawn again beside it


def test_the_place_strip_is_consolidated() -> None:
    day = date(2026, 12, 2)

    def stay(start: str, end: str, lat: float, d: str = "2026-12-02") -> dict[str, Any]:
        return {
            "start": f"{d} {start}:00 -0600",
            "end": f"{d} {end}:00 -0600",
            "lat": lat,
            "lon": -110.0,
        }

    visits = [
        stay("09:40", "12:05", 45.000),
        stay("12:18", "12:33", 45.010),  # a short stop: folded into the trip
        stay("12:49", "15:00", 45.0001),  # back at the morning spot: one stay
        stay("17:45", "18:40", 45.050),
        stay("19:40", "21:10", 45.060),  # dinner
        stay("21:55", "23:59", 45.070),  # home, split at midnight
        stay("00:00", "08:00", 45.070, "2026-12-03"),
    ]
    fm = {
        "activities": [{"type": "travel", "at": "17:00", "detail": "drove to town"}],
        "meals": [{"when": "dinner", "place_mention": "Corner Diner", "items": ["tacos"]}],
    }
    blocks = timeline.day_blocks(fm, None, None, None, day, None, visits, None, [])
    strip = [b for b in blocks if b.layer == "place" and b.kind == "place"]
    assert [(timeline.hhmm(b.start), timeline.hhmm(b.end)) for b in strip] == [
        ("09:40", "15:00"),
        ("17:45", "18:40"),
        ("19:40", "21:10"),
        ("21:55", "04:00"),  # the logical day ends at 4am
    ]
    # The dinner spot names one stay (the best fit), never the bed.
    assert [b.detail for b in strip] == ["", "", "Corner Diner", ""]
    # The phone drew the drive; the told one isn't drawn beside it.
    assert not by_layer(blocks, "activity")


def test_a_split_night_says_when_you_woke_and_when_you_went_to_bed() -> None:
    last_night = {
        "start": "2026-11-19 23:40:00 -0600",
        "end": "2026-11-20 06:52:00 -0600",
        "asleep_h": 6.8,
        "deep_h": 1.1,
    }
    tonight = {
        "start": "2026-11-21 00:48:00 -0600",
        "end": "2026-11-21 07:10:00 -0600",
        "asleep_h": 6.0,
    }
    sleep = by_layer(
        timeline.day_blocks({}, {"sleep": [last_night]}, {"sleep": [tonight]}, None, DAY), "sleep"
    )
    woke, bed = sorted(sleep, key=lambda b: b.start)
    assert (woke.start, woke.facts["part"], woke.facts["to"]) == (4.0, "wake", "06:52")
    assert woke.facts["asleep_h"] == 6.8  # the night's numbers sit on the morning
    assert (bed.end, bed.facts["part"], bed.facts["from"]) == (28.0, "bed", "00:48")
    assert "asleep_h" not in bed.facts  # tonight's hours are tomorrow's
