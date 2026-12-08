"""Places visited from the phone's location (Overland / OwnTracks), invented data."""

from __future__ import annotations

import http.client
import json
import threading
from datetime import UTC, date, datetime, timedelta
from http.server import ThreadingHTTPServer
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from daylog import calendar_feed, calendar_server, location_feed, timeline
from daylog.places import PlaceIndex
from daylog.vault import Vault

TZ = ZoneInfo("America/Chicago")
HOME = (30.2672, -97.7431)
WAVE_POOL = (31.5493, -97.1467)


def _index() -> PlaceIndex:
    return PlaceIndex(
        [
            {"id": "austin", "name": "Austin", "kind": "town", "lat": HOME[0], "lon": HOME[1]},
            {
                "id": "waco-surf",
                "name": "Waco Surf",
                "kind": "wave_pool",
                "lat": WAVE_POOL[0],
                "lon": WAVE_POOL[1],
            },
        ]
    )


def _overland(points: list[tuple[str, tuple[float, float]]], acc: float = 20) -> dict[str, Any]:
    return {
        "locations": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": {"timestamp": ts, "horizontal_accuracy": acc, "motion": []},
            }
            for ts, (lat, lon) in points
        ]
    }


def _near(p: tuple[float, float], metres: float) -> tuple[float, float]:
    return (p[0] + metres / 111_000, p[1])


def test_parse_reads_both_apps_and_drops_vague_fixes() -> None:
    overland = location_feed.parse(
        _overland([("2026-11-23T15:40:00-06:00", WAVE_POOL)])
        | {"locations": _overland([("2026-11-23T15:41:00Z", WAVE_POOL)], acc=900)["locations"]}
    )
    assert len(overland) == 0  # the second batch replaced the first and was too vague
    (p,) = location_feed.parse(_overland([("2026-11-23T15:40:00-06:00", WAVE_POOL)]))
    assert p.at == datetime(2026, 11, 23, 21, 40, tzinfo=UTC) and p.lat == WAVE_POOL[0]
    owntracks = location_feed.parse(
        [
            {"_type": "location", "lat": HOME[0], "lon": HOME[1], "tst": 1_763_900_000, "acc": 15},
            {"_type": "transition", "lat": 0, "lon": 0, "tst": 1},
        ]
    )
    assert len(owntracks) == 1 and owntracks[0].lon == HOME[1]
    assert location_feed.parse({"nothing": True}) == []


def test_stays_need_ten_minutes_and_the_last_one_stays_open() -> None:
    t0 = datetime(2026, 11, 23, 21, 0, tzinfo=UTC)
    pts = [
        location_feed.Point(t0 + timedelta(minutes=m), *pos)
        for m, pos in [
            (0, HOME),
            (20, _near(HOME, 40)),
            (45, _near(HOME, 60)),  # home 45 min
            (60, (30.5, -97.5)),  # a pass-through, not a stay
            (120, WAVE_POOL),
            (200, _near(WAVE_POOL, 50)),  # the wave pool, still there
        ]
    ]
    closed, still_open = location_feed.stays([], pts)
    assert len(closed) == 1
    start, end, lat, lon = closed[0]
    assert (start, end) == (t0, t0 + timedelta(minutes=45))
    assert location_feed.distance_m(lat, lon, *HOME) < 50
    assert [p.lat for p in still_open][0] == WAVE_POOL[0]
    # A re-sent point changes nothing.
    again, open2 = location_feed.stays(still_open, pts[-1:])
    assert again == [] and len(open2) == len(still_open)


def test_visits_split_at_midnight_and_name_known_places() -> None:
    start = datetime(2026, 11, 24, 3, 0, tzinfo=UTC)  # 21:00 local
    end = datetime(2026, 11, 24, 14, 0, tzinfo=UTC)  # 08:00 local next day
    by_day = location_feed.visits_by_day([(start, end, *WAVE_POOL)], _index(), TZ)
    first, second = by_day[date(2026, 11, 23)], by_day[date(2026, 11, 24)]
    assert first[0]["start"] == "2026-11-23 21:00:00 -0600"
    assert first[0]["end"] == "2026-11-23 23:59:59 -0600"
    assert second[0]["end"] == "2026-11-24 08:00:00 -0600"
    assert first[0]["name"] == "Waco Surf" and first[0]["place"] == "waco-surf"
    unnamed = location_feed.visits_by_day([(start, end, 10.0, 10.0)], _index(), TZ)
    assert "name" not in unnamed[date(2026, 11, 23)][0]  # a town isn't "here"


def test_ingest_keeps_raw_points_off_git_and_writes_visits(vault: Vault) -> None:
    first = _overland(
        [
            ("2026-11-23T15:40:00-06:00", WAVE_POOL),
            ("2026-11-23T17:00:00-06:00", _near(WAVE_POOL, 30)),
        ]
    )
    line, reply, _ = location_feed.ingest(vault, json.dumps(first).encode(), _index(), TZ)
    assert reply == {"result": "ok"} and line == "2 points, 0 visit(s) closed"
    assert location_feed.read_days(vault, date(2026, 11, 23), date(2026, 11, 23)) == {}
    cur = location_feed.current(vault)
    assert cur is not None and abs(cur[0] - WAVE_POOL[0]) < 0.001
    second = _overland(
        [("2026-11-23T19:10:00-06:00", _near(WAVE_POOL, 20)), ("2026-11-23T21:00:00-06:00", HOME)]
    )
    line, _, closed = location_feed.ingest(vault, json.dumps(second).encode(), _index(), TZ)
    assert line == "2 points, 1 visit(s) closed"
    (visit,) = location_feed.read_days(vault, date(2026, 11, 23), date(2026, 11, 23))[
        date(2026, 11, 23)
    ]
    assert (visit["start"], visit["end"], visit["name"]) == (
        "2026-11-23 15:40:00 -0600",
        "2026-11-23 19:10:00 -0600",
        "Waco Surf",
    )
    tracked = vault._run_git("ls-files").stdout
    assert "location/days/2026-11-23.yaml" in tracked and "location_stay" not in tracked
    assert location_feed.ingest(vault, b'[{"_type": "location"}]', _index(), TZ)[1] == []
    with pytest.raises(location_feed.LocationError):
        location_feed.ingest(vault, b"nope", _index(), TZ)


def test_visits_on_the_calendar_and_in_the_feed() -> None:
    visits: list[dict[str, Any]] = [
        {
            "start": "2026-11-23 15:40:00 -0600",
            "end": "2026-11-23 19:10:00 -0600",
            "name": "Waco Surf",
            "place": "waco-surf",
        },
        {
            "start": "2026-11-23 20:00:00 -0600",
            "end": "2026-11-23 20:20:00 -0600",
            "lat": 30.1,
            "lon": -97.1,
        },
    ]
    day = date(2026, 11, 23)
    blocks = [
        b
        for b in timeline.day_blocks({}, None, None, None, day, None, visits)
        if b.layer == "place"
    ]
    assert [(b.detail, b.start, b.end) for b in blocks] == [
        ("Waco Surf", 15 + 40 / 60, 19 + 10 / 60),
        ("", 20.0, 20 + 20 / 60),
    ]
    events = calendar_feed.block_events(day, blocks, TZ)
    assert [e["summary"] for e in events] == ["📍 Waco Surf"]  # the short unnamed stop stays off


def test_the_http_route_answers_overland(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAULT_PATH", str(vault.path))
    handler = calendar_server._make_handler(None, "/health/s3cret")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        body = json.dumps(_overland([("2026-11-23T15:40:00-06:00", WAVE_POOL)])).encode()
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        conn.request(
            "POST", "/location/s3cret", body=body, headers={"Content-Type": "application/json"}
        )
        r = conn.getresponse()
        assert r.status == 200 and json.loads(r.read()) == {"result": "ok"}
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        conn.request("POST", "/location/wrong", body=body)
        assert conn.getresponse().status == 404
    finally:
        httpd.shutdown()


def test_a_stay_takes_its_name_from_the_note_and_trips_show_between() -> None:
    day = date(2026, 11, 21)
    fm = {
        "meals": [{"items": ["paella"], "place": "bolas", "when": "dinner"}],
        "activities": [{"type": "surf", "place_mention": "Waco Surf", "at": "15:00", "hours": 2}],
    }
    visits: list[dict[str, Any]] = [
        {
            "start": "2026-11-21 15:00:00 -0600",
            "end": "2026-11-21 17:10:00 -0600",
            "lat": WAVE_POOL[0],
            "lon": WAVE_POOL[1],
        },
        {
            "start": "2026-11-21 19:30:00 -0600",
            "end": "2026-11-21 20:45:00 -0600",
            "lat": HOME[0],
            "lon": HOME[1],
        },
    ]
    names = {"bolas": "Bola's Restaurant"}
    blocks = [
        b
        for b in timeline.day_blocks(fm, None, None, None, day, None, visits, names)
        if b.layer == "place"
    ]
    surf, trip, dinner = blocks
    assert (surf.detail, surf.facts["guess"]) == ("Waco Surf", True)
    assert (dinner.detail, dinner.facts["noted_place"]) == ("Bola's Restaurant", "bolas")
    assert (trip.kind, trip.detail, trip.facts["minutes"]) == (
        "travel",
        "to Bola's Restaurant",
        140,
    )
    assert trip.facts["km"] > 100
    events = calendar_feed.block_events(day, blocks, TZ)
    assert [e["summary"] for e in events] == ["📍 Waco Surf?", "📍 Bola's Restaurant?"]


def test_a_matched_stay_offers_to_save_the_places_location(vault: Vault) -> None:
    from daylog.webapp import api as webapi

    day = date(2026, 11, 21)
    vault.write_place_files(
        {
            "texas": [
                {"id": "austin", "name": "Austin", "kind": "town"},
                {"id": "bolas", "name": "Bola's Restaurant", "kind": "food", "parent": "austin"},
            ]
        },
        {"texas"},
        "places",
    )
    vault.write_journal_entry(
        datetime(2026, 11, 21, 21, 0),
        {"meals": [{"items": ["paella"], "place": "bolas", "when": "dinner"}]},
        "t",
        "s",
    )
    visit = {
        "start": "2026-11-21 19:30:00 -0600",
        "end": "2026-11-21 20:45:00 -0600",
        "lat": 30.2601,
        "lon": -97.7502,
    }
    vault.write_yaml(location_feed.day_file(day), {"visits": [visit]}, "visits")
    app = webapi.Api(vault=lambda: vault, spawn=lambda fn: None, run_notes=lambda fn: fn())
    (card,) = app.visit_cards({day: [visit]})
    assert card.title == "Save where Bola's Restaurant is?"
    assert app.visit_cards({day: [visit]}) == []  # offered once
    outcome = app.cards.answer(card.id, "save")
    assert outcome is not None and outcome.message.startswith("Saved where Bola's Restaurant is")
    node = PlaceIndex(vault.read_places()).get("bolas")
    assert node is not None and (node["lat"], node["lon"], node["confidence"]) == (
        30.2601,
        -97.7502,
        "approximate",
    )
    (named,) = location_feed.read_days(vault, day, day)[day]
    assert named["name"] == "Bola's Restaurant" and named["place"] == "bolas"
    # Two stays in the dinner window: ambiguous, no card.
    other = dict(visit, start="2026-11-21 21:00:00 -0600", end="2026-11-21 22:30:00 -0600")
    app2 = webapi.Api(vault=lambda: vault, spawn=lambda fn: None, run_notes=lambda fn: fn())
    vault.write_place_files(
        {
            "texas": [
                {"id": "austin", "name": "Austin", "kind": "town"},
                {"id": "bolas", "name": "Bola's Restaurant", "kind": "food", "parent": "austin"},
            ]
        },
        {"texas"},
        "places: forget the location",
    )
    assert app2.visit_cards({day: [visit, other]}) == []


# -- the base follows where you sleep ---------------------------------------------------


def _night(vault: Vault, day: str, lat: float, lon: float) -> None:
    """The phone's file for `day`: the night before, then the evening after."""
    vault.write_yaml(
        f"location/days/{day}.yaml",
        {
            "visits": [
                {
                    "start": f"{day} 00:00:00 -0600",
                    "end": f"{day} 08:30:00 -0600",
                    "lat": lat,
                    "lon": lon,
                },
                {
                    "start": f"{day} 21:30:00 -0600",
                    "end": f"{day} 23:59:59 -0600",
                    "lat": lat,
                    "lon": lon,
                },
            ]
        },
        f"location: {day}",
    )


def _base_world(vault: Vault) -> PlaceIndex:
    nodes = [
        {"id": "southland", "name": "Southland", "kind": "country"},
        {
            "id": "coastland",
            "name": "Coastland",
            "kind": "region",
            "parent": "southland",
            "lat": 10.25,
            "lon": -85.85,
        },
        {"id": "farland", "name": "Farland", "kind": "country"},
        {
            "id": "lakeside",
            "name": "Lakeside",
            "kind": "town",
            "parent": "farland",
            "lat": 45.1932,
            "lon": -110.1322,
        },
    ]
    vault.write_yaml("places/_world.yaml", nodes, "places: seed")
    vault.write_yaml(
        "location.yaml",
        [
            {
                "place": "Coastland, Southland",
                "place_id": "coastland",
                "lat": 10.25,
                "lon": -85.85,
                "from": date(2026, 11, 21),
                "to": None,
            }
        ],
        "location: seed",
    )
    return PlaceIndex(nodes)


def test_two_nights_far_away_near_a_known_town_move_the_base(vault: Vault) -> None:
    index = _base_world(vault)
    _night(vault, "2026-12-02", 45.1854, -110.1275)
    assert location_feed.base_move(vault, index, date(2026, 12, 3)) is None  # one night: wait
    _night(vault, "2026-12-03", 45.1853, -110.1276)

    move = location_feed.base_move(vault, index, date(2026, 12, 4))

    assert move is not None and move.moved
    assert move.message == "Your base is now Lakeside, Farland, from Dec 1."
    old, new = vault.read_location()
    assert old["to"] == date(2026, 12, 1)
    assert (new["place_id"], new["from"], new["to"]) == ("lakeside", date(2026, 12, 1), None)
    # Moved: the next morning has nothing to do.
    _night(vault, "2026-12-04", 45.1853, -110.1276)
    assert location_feed.base_move(vault, index, date(2026, 12, 5)) is None


def test_far_away_near_nothing_known_is_said_once_and_writes_nothing(vault: Vault) -> None:
    index = _base_world(vault)
    for day in ("2026-12-02", "2026-12-03"):
        _night(vault, day, 40.0, -3.7)
    move = location_feed.base_move(vault, index, date(2026, 12, 4))
    assert move is not None and not move.moved and "Say where you are" in move.message
    assert len(vault.read_location()) == 1
    _night(vault, "2026-12-04", 40.0, -3.7)
    assert location_feed.base_move(vault, index, date(2026, 12, 5)) is None


def test_nights_near_the_base_or_on_the_road_leave_it(vault: Vault) -> None:
    index = _base_world(vault)
    _night(vault, "2026-12-02", 10.3, -85.84)
    _night(vault, "2026-12-03", 10.31, -85.84)
    assert location_feed.base_move(vault, index, date(2026, 12, 4)) is None
    _night(vault, "2026-12-02", 45.1854, -110.1275)
    _night(vault, "2026-12-03", 30.04, -95.87)  # a different bed each night
    assert location_feed.base_move(vault, index, date(2026, 12, 4)) is None


def test_travel_times_are_medians_between_named_stays_either_way() -> None:
    def visit(day: str, start: str, end: str, name: str | None, lat: float) -> dict[str, Any]:
        out: dict[str, Any] = {
            "start": f"{day} {start}:00 -0600",
            "end": f"{day} {end}:00 -0600",
            "lat": lat,
            "lon": -110.1,
        }
        if name:
            out |= {"place": name.lower(), "name": name}
        return out

    by_day = {
        date(2026, 12, 2): [
            visit("2026-12-02", "08:00", "08:30", "Town", 45.19),
            visit("2026-12-02", "09:30", "11:00", "Launch", 45.06),
            visit("2026-12-02", "11:40", "15:00", None, 45.04),  # unnamed: breaks the chain
            visit("2026-12-02", "15:30", "16:00", "Launch", 45.06),
        ],
        date(2026, 12, 3): [
            visit("2026-12-03", "16:00", "17:00", "Launch", 45.06),
            visit("2026-12-03", "17:50", "20:00", "Town", 45.19),
            visit("2026-12-03", "23:10", "23:59", "Launch", 45.06),  # 3 h later: a day out
        ],
    }
    [row] = location_feed.travel_times(by_day)
    assert row["between"] == ("Launch", "Town") and row["trips"] == 2
    assert row["minutes"] == 55 and row["last"] == date(2026, 12, 3)


def test_naming_a_stay_adds_the_place_and_names_its_stays(vault: Vault) -> None:
    index = _base_world(vault)
    _night(vault, "2026-12-02", 45.0387, -110.0988)
    _night(vault, "2026-12-03", 45.0388, -110.0987)

    place_id, named = location_feed.name_stay(
        vault, index, date(2026, 12, 3), 45.0387, -110.0988, "  Fly   school ", "venue"
    )

    assert (place_id, named) == ("fly-school", 4)
    node = next(n for n in vault.read_places() if n["id"] == "fly-school")
    assert (node["parent"], node["kind"], node["lat"]) == ("lakeside", "venue", 45.0387)
    days = location_feed.read_days(vault, date(2026, 12, 2), date(2026, 12, 3))
    assert {v["name"] for visits in days.values() for v in visits} == {"Fly school"}
    with pytest.raises(location_feed.StayNameError, match="already Fly school"):
        location_feed.name_stay(
            vault,
            PlaceIndex(vault.read_places()),
            date(2026, 12, 3),
            45.0387,
            -110.0988,
            "Again",
            "venue",
        )
    with pytest.raises(location_feed.StayNameError, match="Unknown kind"):
        location_feed.name_stay(vault, index, date(2026, 12, 3), 1.0, 1.0, "X", "town")


# -- asking about spots it can't name (invented coordinates) --------------------------


def _visit(day: str, a: str, b: str, lat: float, lon: float, **extra: Any) -> dict[str, Any]:
    return {
        "start": f"{day} {a}:00 -0600",
        "end": f"{day} {b}:00 -0600",
        "lat": lat,
        "lon": lon,
        **extra,
    }


def test_unnamed_spots_group_stays_and_put_recent_time_first() -> None:
    by_day = {
        date(2026, 11, 2): [_visit("2026-11-02", "08:00", "20:00", 45.0, 7.0)],  # long, a month ago
        date(2026, 12, 6): [
            _visit("2026-12-06", "11:00", "13:00", 45.5, 7.5),
            _visit("2026-12-06", "14:00", "14:20", 45.6, 7.6),  # too short to ask about
            _visit("2026-12-06", "15:00", "18:00", 45.4, 7.4, place="cafe", name="Cafe"),
        ],
        date(2026, 12, 7): [_visit("2026-12-07", "11:30", "13:30", 45.5005, 7.5005)],
    }
    spots = location_feed.unnamed_spots(by_day, today=date(2026, 12, 8))
    assert [(round(s["lat"], 2), s["hours"], s["days"]) for s in spots] == [
        (45.5, 4.0, ["2026-12-06", "2026-12-07"]),
        (45.0, 12.0, ["2026-11-02"]),
    ]
    assert spots[0]["stays"][-1] == {
        "date": "2026-12-07",
        "from": "11:30",
        "to": "13:30",
        "hours": 2.0,
    }
    skipped = location_feed.unnamed_spots(
        by_day, [{"lat": 45.5001, "lon": 7.5001}], today=date(2026, 12, 8)
    )
    assert [round(s["lat"], 2) for s in skipped] == [45.0]


def test_a_skipped_spot_is_not_asked_about_again(vault: Vault) -> None:
    vault.write_yaml(
        location_feed.day_file(date(2026, 12, 7)),
        {"visits": [_visit("2026-12-07", "09:00", "12:00", 45.5, 7.5)]},
        "location: seed",
    )
    today = date(2026, 12, 8)
    assert len(location_feed.spots_to_ask(vault, today)) == 1
    location_feed.skip_spot(vault, 45.5, 7.5, today)
    assert location_feed.spots_to_ask(vault, today) == []
