"""Where the user actually was: places visited, from the phone's location.

A background logger on the iPhone posts points to `POST /location/<secret>`
(the same secret as the health inlet): Overland (recommended, open source,
batches points) or OwnTracks in HTTP mode. This module turns points into
**visits** — a stay of at least MIN_STAY within STAY_RADIUS — and keeps only
those in the vault, one file per day, `location/days/YYYY-MM-DD.yaml`:

    visits:
    - start: "2026-11-23 15:40:00 -0600"
      end: "2026-11-23 19:10:00 -0600"
      lat: 31.5493
      lon: -97.1467
      place: waco-surf          # a known place within PLACE_RADIUS, if any
      name: Waco Surf

Raw points never reach the vault (it's a git repo on GitHub, and a
minute-by-minute map of someone's movements is more than the calendar
needs): the stay still in progress lives in the spool's state (uncommitted,
on the server's disk) until the user moves on, then becomes a visit. A stay
over midnight is split per day. Coordinates are rounded to ~10 m.

This doesn't move `location.yaml` (the base camp): that still changes only
when the user says so. The visits feed the calendar, the feed, chat and
travel times.
"""

from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any

from daylog import health

if TYPE_CHECKING:
    from daylog.places import PlaceIndex
    from daylog.vault import Vault

DAYS_DIR = "location/days"
STATE = "location_stay"
MAX_BODY_BYTES = 2 * 1024 * 1024
STAY_RADIUS_M = 150.0
MIN_STAY = timedelta(minutes=10)
PLACE_RADIUS_M = 250.0
MAX_ACCURACY_M = 200.0
# A stay this long without a point closes anyway (the phone was off).
MAX_SILENCE = timedelta(hours=18)

_LOCK = threading.Lock()


class LocationError(ValueError):
    pass


@dataclass
class Point:
    at: datetime  # aware
    lat: float
    lon: float


def distance_m(a_lat: float, a_lon: float, b_lat: float, b_lon: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _when(value: Any) -> datetime | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return datetime.fromtimestamp(float(value), UTC)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def parse(data: Any) -> list[Point]:
    """Points from an Overland batch ({"locations": [GeoJSON features]}) or
    OwnTracks messages ({"_type": "location", ...} or a list of them).
    Inaccurate fixes are dropped."""
    points: list[Point] = []
    if isinstance(data, dict) and isinstance(data.get("locations"), list):
        for f in data["locations"]:
            geometry = f.get("geometry") if isinstance(f, dict) else None
            props = f.get("properties") if isinstance(f, dict) else None
            coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
            if not isinstance(props, dict) or not isinstance(coords, list) or len(coords) < 2:
                continue
            acc = _num(props.get("horizontal_accuracy"))
            at, lon, lat = _when(props.get("timestamp")), _num(coords[0]), _num(coords[1])
            if (
                at
                and lat is not None
                and lon is not None
                and (acc is None or acc <= MAX_ACCURACY_M)
            ):
                points.append(Point(at, lat, lon))
        return sorted(points, key=lambda p: p.at)
    messages = data if isinstance(data, list) else [data]
    for m in messages:
        if not isinstance(m, dict) or m.get("_type") != "location":
            continue
        acc = _num(m.get("acc"))
        at, lat, lon = _when(m.get("tst")), _num(m.get("lat")), _num(m.get("lon"))
        if at and lat is not None and lon is not None and (acc is None or acc <= MAX_ACCURACY_M):
            points.append(Point(at, lat, lon))
    return sorted(points, key=lambda p: p.at)


def _centre(points: list[Point]) -> tuple[float, float]:
    return (
        sum(p.lat for p in points) / len(points),
        sum(p.lon for p in points) / len(points),
    )


def stays(
    open_points: list[Point], new: list[Point]
) -> tuple[list[tuple[datetime, datetime, float, float]], list[Point]]:
    """Closed stays (start, end, lat, lon) and the points of the stay still open.

    A stay is consecutive points within STAY_RADIUS_M of their running centre,
    kept when it lasts MIN_STAY. A point outside it closes the stay; the last
    one stays open until the user moves (or MAX_SILENCE passes)."""
    closed: list[tuple[datetime, datetime, float, float]] = []
    cluster = list(open_points)
    for p in sorted(new, key=lambda p: p.at):
        if cluster and p.at <= cluster[-1].at:
            continue  # a re-sent or out-of-order point
        if cluster:
            lat, lon = _centre(cluster)
            silent = p.at - cluster[-1].at > MAX_SILENCE
            if distance_m(lat, lon, p.lat, p.lon) <= STAY_RADIUS_M and not silent:
                cluster.append(p)
                continue
            if cluster[-1].at - cluster[0].at >= MIN_STAY:
                closed.append((cluster[0].at, cluster[-1].at, lat, lon))
        cluster = [p]
    return closed, cluster


def nearest_place(index: PlaceIndex, lat: float, lon: float) -> dict[str, Any] | None:
    """The closest known place with coordinates within PLACE_RADIUS_M, if any
    (towns and regions are too big to be "here")."""
    best: tuple[float, dict[str, Any]] | None = None
    for node in index.nodes:
        if node.get("kind") in ("country", "region", "town", "park"):
            continue
        n_lat, n_lon = _num(node.get("lat")), _num(node.get("lon"))
        if n_lat is None or n_lon is None:
            continue
        d = distance_m(lat, lon, n_lat, n_lon)
        if d <= PLACE_RADIUS_M and (best is None or d < best[0]):
            best = (d, node)
    return best[1] if best else None


def _stamp(moment: datetime, tz: tzinfo) -> str:
    local = moment.astimezone(tz)
    return local.strftime("%Y-%m-%d %H:%M:%S %z")


def visits_by_day(
    closed: list[tuple[datetime, datetime, float, float]], index: PlaceIndex, tz: tzinfo
) -> dict[date, list[dict[str, Any]]]:
    """Closed stays as visit records, split at local midnight, by day."""
    out: dict[date, list[dict[str, Any]]] = {}
    for start, end, lat, lon in closed:
        node = nearest_place(index, lat, lon)
        a, b = start.astimezone(tz), end.astimezone(tz)
        while a < b:
            midnight = datetime.combine(a.date() + timedelta(days=1), datetime.min.time(), a.tzinfo)
            piece_end = min(b, midnight - timedelta(seconds=1))
            record: dict[str, Any] = {
                "start": _stamp(a, tz),
                "end": _stamp(piece_end, tz),
                "lat": round(lat, 4),
                "lon": round(lon, 4),
            }
            if node is not None:
                record["place"] = str(node["id"])
                record["name"] = str(node.get("name") or node["id"])
            out.setdefault(a.date(), []).append(record)
            a = midnight
    return out


def day_file(day: date) -> str:
    return f"{DAYS_DIR}/{day.isoformat()}.yaml"


def merge_visits(existing: Any, new: list[dict[str, Any]]) -> dict[str, Any]:
    """A day file with visits added; one already there (same start) is replaced."""
    current = [dict(v) for v in (existing or {}).get("visits") or [] if isinstance(v, dict)]
    by_start = {v.get("start"): v for v in current}
    for v in new:
        by_start[v["start"]] = v
    ordered = sorted(by_start.values(), key=lambda v: health.wall(v.get("start")) or datetime.min)
    return {"visits": ordered}


def name_visits(vault: Vault, day: date, place_id: str, name: str, lat: float, lon: float) -> int:
    """Name the day's unnamed visits within PLACE_RADIUS_M of a place just
    located; returns how many."""
    data = vault.read_yaml(day_file(day), None)
    visits = [dict(v) for v in (data or {}).get("visits") or [] if isinstance(v, dict)]
    named = 0
    for v in visits:
        if v.get("place") or not isinstance(v.get("lat"), int | float):
            continue
        if distance_m(float(v["lat"]), float(v["lon"]), lat, lon) <= PLACE_RADIUS_M:
            v["place"], v["name"] = place_id, name
            named += 1
    if named:
        vault.write_yaml(
            day_file(day), {"visits": visits}, f"location: name {named} visit(s) {name}"
        )
    return named


def read_days(vault: Vault, start: date, end: date) -> dict[date, list[dict[str, Any]]]:
    out: dict[date, list[dict[str, Any]]] = {}
    day = start
    while day <= end:
        data = vault.read_yaml(day_file(day), None)
        visits = [dict(v) for v in (data or {}).get("visits") or [] if isinstance(v, dict)]
        if visits:
            out[day] = visits
        day += timedelta(days=1)
    return out


def _points_state(raw: Any) -> list[Point]:
    out = []
    for p in raw if isinstance(raw, list) else []:
        at = _when(p.get("at")) if isinstance(p, dict) else None
        if at and isinstance(p.get("lat"), int | float) and isinstance(p.get("lon"), int | float):
            out.append(Point(at, float(p["lat"]), float(p["lon"])))
    return out


def ingest(
    vault: Vault, body: bytes, index: PlaceIndex, tz: tzinfo
) -> tuple[str, Any, dict[date, list[dict[str, Any]]]]:
    """Store one post; returns (log line, the reply the sender expects, the
    visits it closed by day). Overland wants {"result": "ok"} or it retries;
    OwnTracks a JSON list."""
    if len(body) > MAX_BODY_BYTES:
        raise LocationError("body too large")
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise LocationError("not JSON") from exc
    reply: Any = {"result": "ok"} if isinstance(data, dict) and "locations" in data else []
    points = parse(data)
    if not points:
        return "no usable points", reply, {}
    with _LOCK:
        spool = vault.spool()
        open_points = _points_state(spool.load_state(STATE, []))
        closed, still_open = stays(open_points, points)
        spool.save_state(
            STATE,
            [{"at": p.at.isoformat(), "lat": p.lat, "lon": p.lon} for p in still_open],
        )
        files: dict[str, Any] = {}
        new_visits = visits_by_day(closed, index, tz)
        for day, visits in new_visits.items():
            files[day_file(day)] = merge_visits(vault.read_yaml(day_file(day), {}), visits)
        if files:
            vault.write_yaml_many(files, f"location: {len(closed)} visit(s)")
    return f"{len(points)} points, {len(closed)} visit(s) closed", reply, new_visits


def current(vault: Vault) -> tuple[float, float, datetime] | None:
    """Where the user is now (the stay in progress, or the last point), if known."""
    points = _points_state(vault.spool().load_state(STATE, []))
    if not points:
        return None
    lat, lon = _centre(points)
    return lat, lon, points[-1].at


# -- the base follows where you sleep -----------------------------------------------

MOVE_NIGHTS = 2  # nights running somewhere else before the base moves
MOVE_KM = 50.0  # farther than this from the base is somewhere else
SAME_BED_KM = 5.0  # the nights must be in one place, not a road trip
TOWN_KM = 30.0  # the town or region named as the new base must be this close


@dataclass
class BaseMove:
    """What the phone says about the base (location.yaml): moved, or far
    from it with no known town to name."""

    moved: bool
    message: str


def nights(by_day: dict[date, list[dict[str, Any]]]) -> list[tuple[date, float, float]]:
    """(the evening's date, lat, lon) for each night the phone stayed put: a
    stay that starts at midnight (visits split there) and lasts past 4am."""
    out: list[tuple[date, float, float]] = []
    for day, visits in sorted(by_day.items()):
        for v in visits:
            a, b = health.wall(v.get("start")), health.wall(v.get("end"))
            lat, lon = _num(v.get("lat")), _num(v.get("lon"))
            if not (a and b) or lat is None or lon is None:
                continue
            if a.date() == day and a.hour == 0 and a.minute == 0 and b.hour >= 4:
                out.append((day - timedelta(days=1), lat, lon))
                break
    return out


def base_move(v: Vault, index: PlaceIndex, today: date) -> BaseMove | None:
    """Move the base when the phone's latest MOVE_NIGHTS nights (running, the
    newest within 3 days) were in one spot over MOVE_KM from it, near a known
    town or region; the new stay starts the first of those evenings. Far away
    near nothing known: say so, write nothing. None when the base is right (or
    can't be judged)."""
    # Last night is still the stay in progress (uncommitted) when the brief
    # runs at waking, so the newest night on file is usually the one before.
    slept = nights(read_days(v, today - timedelta(days=MOVE_NIGHTS + 2), today))
    last = slept[-MOVE_NIGHTS:]
    dates = [d for d, _, _ in last]
    if len(last) < MOVE_NIGHTS or dates[-1] < today - timedelta(days=3):
        return None
    if any((b - a).days != 1 for a, b in zip(dates, dates[1:], strict=False)):
        return None
    _, lat, lon = last[-1]
    if any(distance_m(lat, lon, la, lo) > SAME_BED_KM * 1000 for _, la, lo in last):
        return None
    entries = [e for e in v.read_location() or [] if isinstance(e, dict)]
    base = next((e for e in reversed(entries) if e.get("to") is None), None)
    if base is None:
        return None
    node = index.current_place(base)
    b_lat, b_lon = _num(base.get("lat")), _num(base.get("lon"))
    if (b_lat is None or b_lon is None) and node is not None:
        b_lat, b_lon = _num(node.get("lat")), _num(node.get("lon"))
    if b_lat is None or b_lon is None or distance_m(lat, lon, b_lat, b_lon) <= MOVE_KM * 1000:
        return None

    town: tuple[float, dict[str, Any]] | None = None
    for n in index.nodes:
        if n.get("kind") not in ("town", "region", "park"):
            continue
        n_lat, n_lon = _num(n.get("lat")), _num(n.get("lon"))
        if n_lat is None or n_lon is None:
            continue
        d = distance_m(lat, lon, n_lat, n_lon)
        # A town beats a region it's in: prefer the smaller area when both are near.
        rank = d if n.get("kind") == "town" else d + TOWN_KM * 1000
        if d <= TOWN_KM * 1000 and (town is None or rank < town[0]):
            town = (rank, n)
    first = last[0][0]
    if town is None:
        before = slept[-MOVE_NIGHTS - 1] if len(slept) > MOVE_NIGHTS else None
        if (
            before
            and before[0] == first - timedelta(days=1)
            and distance_m(lat, lon, before[1], before[2]) <= SAME_BED_KM * 1000
        ):
            return None  # said yesterday
        return BaseMove(
            False,
            f"Your phone has slept near {lat:.3f}, {lon:.3f} since {first:%b} {first.day}, far "
            f"from {base.get('place')}. Say where you are in a note and the base moves.",
        )
    place = town[1]
    if node is not None and place["id"] in {
        node["id"],
        *(a["id"] for a in index.ancestors(node["id"])),
    }:
        return None
    name = index.path_name(str(place["id"]))
    v.write_location(
        name,
        _num(place.get("lat")),
        _num(place.get("lon")),
        first,
        f"location: {name} from {first.isoformat()} (the phone, {MOVE_NIGHTS} nights)",
        place_id=str(place["id"]),
    )
    return BaseMove(True, f"Your base is now {name}, from {first:%b} {first.day}.")


# -- naming a stay from the calendar -----------------------------------------------

NAME_BACK_DAYS = 180  # how far back a newly named place names your stays
STAY_PLACE_KINDS = (
    "stay",
    "food",
    "venue",
    "fly_site",
    "surf_spot",
    "wave_pool",
    "wind_spot",
    "dive_site",
    "beach",
    "viewpoint",
    "hike",
    "transit",
    "other",
)


class StayNameError(ValueError):
    pass


def name_stay(
    v: Vault, index: PlaceIndex, day: date, lat: float, lon: float, name: str, kind: str
) -> tuple[str, int]:
    """The user names a spot their phone stayed at: it joins the places tree
    (under the town it's in, else the base) with the stay's coordinates, and
    every stay within PLACE_RADIUS_M of it over the last NAME_BACK_DAYS takes
    its name. A spot that's already a place is refused, naming it. Returns
    (place id, stays named)."""
    from daylog.places import file_for, new_node_id

    name = " ".join(name.split())[:80]
    if not name:
        raise StayNameError("Give the place a name.")
    if kind not in STAY_PLACE_KINDS:
        raise StayNameError(f"Unknown kind {kind!r}.")
    known = nearest_place(index, lat, lon)
    if known is not None:
        raise StayNameError(f"That spot is already {known.get('name', known['id'])}.")

    parent: dict[str, Any] | None = None
    best = TOWN_KM * 1000
    for n in index.nodes:
        n_lat, n_lon = _num(n.get("lat")), _num(n.get("lon"))
        if n.get("kind") == "town" and n_lat is not None and n_lon is not None:
            d = distance_m(lat, lon, n_lat, n_lon)
            if d <= best:
                best, parent = d, n
    if parent is None:
        base = next(
            (
                e
                for e in reversed(v.read_location() or [])
                if isinstance(e, dict) and e.get("to") is None
            ),
            None,
        )
        parent = index.current_place(base)
    parent_id = str(parent["id"]) if parent else None

    place_id = new_node_id(index, name, parent_id)
    node: dict[str, Any] = {"id": place_id, "name": name, "kind": kind}
    if parent_id:
        node["parent"] = parent_id
    node |= {
        "lat": round(lat, 4),
        "lon": round(lon, 4),
        "confidence": "approximate",
        "description": f"Named by you from your phone's stay on {day.isoformat()}.",
    }
    files = v.read_place_files()
    stem = file_for(index, parent_id)
    files.setdefault(stem, []).append(node)
    v.write_place_files(files, {stem}, f"places: add {name} (a stay you named)")

    changed: dict[str, Any] = {}
    named = 0
    for on, visits in read_days(
        v, day - timedelta(days=NAME_BACK_DAYS), day + timedelta(days=NAME_BACK_DAYS)
    ).items():
        hit = False
        for visit in visits:
            v_lat, v_lon = _num(visit.get("lat")), _num(visit.get("lon"))
            if visit.get("place") or v_lat is None or v_lon is None:
                continue
            if distance_m(v_lat, v_lon, lat, lon) <= PLACE_RADIUS_M:
                visit["place"], visit["name"] = place_id, name
                named += 1
                hit = True
        if hit:
            changed[day_file(on)] = {"visits": visits}
    if changed:
        v.write_yaml_many(changed, f"location: name {named} visit(s) {name}")
    return place_id, named


# -- asking about spots it can't name ----------------------------------------------

SKIPPED = "location/skipped.yaml"  # spots the user said aren't worth naming
ASK_BACK_DAYS = 30
ASK_MIN_HOURS = 0.75  # a spot is asked about once you've spent this long there


def unnamed_spots(
    by_day: dict[date, list[dict[str, Any]]],
    skipped: list[dict[str, Any]] | None = None,
    limit: int = 5,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Places the phone kept stopping at that have no name: stays at no known
    place grouped within PLACE_RADIUS_M, each with its centre, total hours,
    the days seen and its recent stays. Ranked by time spent, a week ago
    counting half as much as today, so the question is about where you are
    now. Spots near one the user skipped are left out."""
    spots: list[dict[str, Any]] = []
    newest = today or max(by_day, default=date.today())
    for day in sorted(by_day):
        for v in by_day[day]:
            lat, lon = _num(v.get("lat")), _num(v.get("lon"))
            a, b = _when(v.get("start")), _when(v.get("end"))
            if v.get("place") or lat is None or lon is None or a is None or b is None:
                continue
            hours = (b - a).total_seconds() / 3600
            if hours <= 0:
                continue
            spot = next(
                (s for s in spots if distance_m(s["lat"], s["lon"], lat, lon) <= PLACE_RADIUS_M),
                None,
            )
            if spot is None:
                spot = {
                    "lat": lat,
                    "lon": lon,
                    "hours": 0.0,
                    "weight": 0.0,
                    "days": [],
                    "stays": [],
                }
                spots.append(spot)
            spot["weight"] += hours * 0.5 ** (max(0, (newest - day).days) / 7)
            total = spot["hours"] + hours
            spot["lat"] = (spot["lat"] * spot["hours"] + lat * hours) / total
            spot["lon"] = (spot["lon"] * spot["hours"] + lon * hours) / total
            spot["hours"] = total
            if day.isoformat() not in spot["days"]:
                spot["days"].append(day.isoformat())
            spot["stays"].append(
                {
                    "date": day.isoformat(),
                    "from": f"{a:%H:%M}",
                    "to": f"{b:%H:%M}",
                    "hours": round(hours, 2),
                }
            )
    out = []
    for s in sorted(spots, key=lambda s: -s["weight"]):
        if s["hours"] < ASK_MIN_HOURS:
            continue
        near_skip = any(
            (k_lat := _num(k.get("lat"))) is not None
            and (k_lon := _num(k.get("lon"))) is not None
            and distance_m(s["lat"], s["lon"], k_lat, k_lon) <= PLACE_RADIUS_M
            for k in skipped or []
        )
        if near_skip:
            continue
        out.append(
            {
                "lat": round(s["lat"], 6),
                "lon": round(s["lon"], 6),
                "hours": round(s["hours"], 1),
                "days": s["days"],
                "stays": s["stays"][-6:],
            }
        )
        if len(out) >= limit:
            break
    return out


def spots_to_ask(v: Vault, today: date, limit: int = 5) -> list[dict[str, Any]]:
    by_day = read_days(v, today - timedelta(days=ASK_BACK_DAYS), today)
    skipped = v.read_yaml(SKIPPED, [])
    return unnamed_spots(by_day, skipped if isinstance(skipped, list) else [], limit, today)


def skip_spot(v: Vault, lat: float, lon: float, today: date) -> None:
    """Stop asking about a spot (and anything within PLACE_RADIUS_M of it)."""
    skipped = v.read_yaml(SKIPPED, [])
    skipped = skipped if isinstance(skipped, list) else []
    skipped.append({"lat": round(lat, 6), "lon": round(lon, 6), "on": today.isoformat()})
    v.write_yaml(SKIPPED, skipped, "location: stop asking about a spot")


# -- travel times, measured ----------------------------------------------------------

MAX_LEG_HOURS = 3.0  # a longer gap is a day out, not a trip between two places
MIN_LEG_M = 300.0


def travel_times(by_day: dict[date, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """How long getting between two named places really takes: each run from
    one named stay straight to the next (5 min to 3 h apart, 300 m+ away),
    either direction, as {"between": (a, b), "minutes" (median), "trips",
    "last"}; most travelled first."""
    legs: dict[tuple[str, str], list[tuple[float, date]]] = {}
    for day, visits in sorted(by_day.items()):
        named = []
        for v in visits:
            a, b = health.wall(v.get("start")), health.wall(v.get("end"))
            if a and b:
                named.append((a, b, v))
        named.sort(key=lambda t: t[0])
        for (_, p_end, p), (n_start, _, n) in zip(named, named[1:], strict=False):
            if not (p.get("name") and n.get("name")) or p.get("place") == n.get("place"):
                continue
            hours = (n_start - p_end).total_seconds() / 3600
            coords = [
                _num(p.get("lat")),
                _num(p.get("lon")),
                _num(n.get("lat")),
                _num(n.get("lon")),
            ]
            if not (5 / 60 <= hours <= MAX_LEG_HOURS) or None in coords:
                continue
            if distance_m(*coords) < MIN_LEG_M:  # type: ignore[arg-type]
                continue
            pair = tuple(sorted((str(p["name"]), str(n["name"]))))
            legs.setdefault(pair, []).append((hours * 60, day))  # type: ignore[arg-type]
    out = []
    for pair, trips in legs.items():
        minutes = sorted(m for m, _ in trips)
        mid = len(minutes) // 2
        median = minutes[mid] if len(minutes) % 2 else (minutes[mid - 1] + minutes[mid]) / 2
        out.append(
            {
                "between": pair,
                "minutes": round(median),
                "trips": len(trips),
                "last": max(d for _, d in trips),
            }
        )
    return sorted(out, key=lambda t: (-t["trips"], t["between"]))


def travel_text(v: Vault, today: date, days: int = 60, limit: int = 12) -> str:
    """Measured travel times as lines for a prompt; '' when there are none."""
    rows = travel_times(read_days(v, today - timedelta(days=days), today))[:limit]
    return "\n".join(
        f"- {a} ↔ {b}: ~{t['minutes']} min ({t['trips']} trip{'s' * (t['trips'] != 1)}, "
        f"last {t['last']:%b} {t['last'].day})"
        for t in rows
        for a, b in [t["between"]]
    )
