"""Guessing what the phone's stops are (invented places, a fake map server)."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any

import httpx

from daylog import location_feed, spot_guess
from daylog.vault import Vault

DAY = date(2026, 12, 13)
TODAY = date(2026, 12, 14)
HOTEL = (45.1000, 7.1000)
CENOTE = (45.2000, 7.2000)
DINER = (45.3000, 7.3000)
AIRPORT_A, AIRPORT_B = (45.4000, 7.4000), (45.4040, 7.4040)
FUEL = (45.5000, 7.5000)


def _visit(a: str, b: str, at: tuple[float, float], **extra: Any) -> dict[str, Any]:
    return {
        "start": f"2026-12-13 {a}:00 -0600",
        "end": f"2026-12-13 {b}:00 -0600",
        "lat": at[0],
        "lon": at[1],
        **extra,
    }


VISITS = [
    _visit("03:20", "03:45", AIRPORT_A),
    _visit("03:46", "07:30", AIRPORT_B),
    _visit("09:00", "09:15", FUEL),  # a quick stop mid-trip
    _visit("11:30", "12:30", DINER),
    _visit("13:00", "14:00", CENOTE),
    _visit("18:15", "23:59", HOTEL),
]
# Where the trip went between stops: far apart, so the fuel stop is mid-trip.


def _elements(lat: float, lon: float) -> list[dict[str, Any]]:
    town = {
        "type": "area",
        "tags": {"name": "Testville", "boundary": "administrative", "admin_level": "8"},
    }
    if abs(lat - AIRPORT_A[0]) < 0.01:
        return [
            {"type": "area", "tags": {"name": "Testville Airport", "aeroway": "aerodrome"}},
            town,
        ]
    if abs(lat - DINER[0]) < 0.001:
        return [
            {
                "type": "node",
                "lat": lat + 0.0001,
                "lon": lon,
                "tags": {"name": "Corner Diner", "amenity": "restaurant"},
            },
            town,
        ]
    if abs(lat - HOTEL[0]) < 0.001:
        return [
            {
                "type": "node",
                "lat": lat + 0.0002,
                "lon": lon,
                "tags": {"name": "Corner Diner 2", "amenity": "restaurant"},
            },
            town,
        ]
    return [town]


def _server(calls: list[str]) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        if "nominatim" in str(request.url):
            calls.append("search")
            q = request.url.params["q"]
            hits = [
                {
                    "name": "Grand Cenote",
                    "category": "natural",
                    "type": "cave_entrance",
                    "lat": str(CENOTE[0] + 0.0003),
                    "lon": str(CENOTE[1]),
                }
            ]
            return httpx.Response(200, json=hits if "cenote" in q.lower() else [])
        calls.append("overpass")
        query = dict(httpx.QueryParams(request.content.decode()))["data"]
        lat, lon = (float(x) for x in query.split("is_in(")[1].split(")")[0].split(","))
        return httpx.Response(200, json={"elements": _elements(lat, lon)})

    return httpx.Client(transport=httpx.MockTransport(handle))


def _seed(vault: Vault) -> None:
    vault.write_yaml(location_feed.day_file(DAY), {"visits": VISITS}, "location: seed")
    vault.write_journal_entry(
        datetime(2026, 12, 13, 21, 0),
        {"activities": [{"type": "dive", "place_mention": "Gran Cenote", "hours": 1}]},
        "dove the gran cenote",
        "Dove.",
    )


def test_a_day_is_guessed_from_notes_nights_and_the_map(vault: Vault) -> None:
    _seed(vault)
    calls: list[str] = []
    made = spot_guess.warm(vault, TODAY, only=DAY, client=_server(calls))
    assert made == calls.count("overpass") + calls.count("search") and made > 0

    card = spot_guess.day_guesses(vault, DAY, spot_guess.Lookups(vault, TODAY, budget=0))
    rows = {r["name"]: r for r in card["rows"]}
    assert card["looking"] == 0 and card["folded"] == 1  # the fuel stop is part of the trip
    # Both ends of the airport are one place, transit even overnight.
    airport = rows["Testville Airport"]
    assert airport["kind"] == "transit" and airport["sure"] and len(airport["also"]) == 1
    # What you said, backed by the map's spelling.
    assert rows["Gran Cenote"]["kind"] == "dive_site" and rows["Gran Cenote"]["sure"]
    # The night spot is where you stayed, not the restaurant next door.
    assert rows["Where I stayed in Testville"]["kind"] == "stay"
    assert rows["Corner Diner"]["kind"] == "food" and rows["Corner Diner"]["sure"]

    # Looked up once: a second run asks the servers nothing.
    calls.clear()
    assert spot_guess.warm(vault, TODAY, only=DAY, client=_server(calls)) == 0 and calls == []


def test_a_busy_map_server_leaves_the_spot_for_later(vault: Vault) -> None:
    _seed(vault)
    busy = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(502, text="at capacity"))
    )
    spot_guess.warm(vault, TODAY, only=DAY, client=busy)
    card = spot_guess.next_day(vault, TODAY)
    assert card is not None and card["date"] == "2026-12-13" and card["looking"] > 0
    assert vault.read_yaml(spot_guess.LOOKUPS, {}) == {} or all(
        k.startswith("said:") for k in vault.read_yaml(spot_guess.LOOKUPS, {})
    )


def test_confirming_a_day_names_its_places_and_skips_the_rest(vault: Vault) -> None:
    _seed(vault)
    message = spot_guess.save_day(
        vault,
        DAY,
        [
            {
                "lat": AIRPORT_A[0],
                "lon": AIRPORT_A[1],
                "also": [list(AIRPORT_B)],
                "name": "Testville Airport",
                "kind": "transit",
            }
        ],
        [{"lat": DINER[0], "lon": DINER[1]}],
        TODAY,
    )
    assert message == "Saved 1 place. Won't ask about 1 more."
    visits = location_feed.read_days(vault, DAY, DAY)[DAY]
    assert {v.get("name") for v in visits[:2]} == {"Testville Airport"}
    rows, _ = spot_guess.day_rows(visits, vault.read_yaml(location_feed.SKIPPED, []))
    assert all(abs(r.lat - DINER[0]) > 0.01 for r in rows)


def test_names_match_despite_spelling() -> None:
    assert spot_guess.same_name("Gran Cenote", "Grand Cenote")
    assert spot_guess.same_name("the corner diner", "Corner Diner")
    assert not spot_guess.same_name("Gran Cenote", "Cenote Calavera")


def test_overpass_answer_is_read_into_places_and_town() -> None:
    client = _server([])
    found = spot_guess.fetch(*DINER, client=client)
    assert found["town"] == "Testville"
    assert found["pois"][0]["name"] == "Corner Diner" and found["pois"][0]["kind"] == "food"
    assert json.dumps(found)  # cacheable as plain data
