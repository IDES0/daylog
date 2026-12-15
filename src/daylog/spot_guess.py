"""Guessing what the spots the phone stopped at are, so naming a day's places
is one tap instead of one question per spot.

Each stay at no known place gets a guess from, in order: what you said that
day (a note's place for an activity whose kind fits the spot: "dive at Gran
Cenote" and a cenote on the map), where you slept (a night there), and the
map: OpenStreetMap's named features within LOOKUP_RADIUS_M (restaurants,
hotels, airports, stations, beaches, cenotes, dive centres...) and the area
it sits in (an airport's grounds, the town). A lookup is one Overpass query
per ~50 m cell; a place you named is found with Nominatim's search around
where you were that day. Both are cached in `location/lookups.yaml`, so a
spot or a name is looked up once ever; only coordinates and the names you
said are sent. The public servers are slow and sometimes full, so lookups
run in the background (`warm`: each morning, and when a card is opened) and
a card is built from the cache alone; a busy server just means a later try.
A short stop between two moves is part of the trip, and a short one-off
with no guess isn't worth asking.

Guesses are never saved on their own: the day's card shows them filled in
and one Confirm saves them (location_feed.name_stay), the rest are skipped.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

import httpx

from daylog import location_feed
from daylog.location_feed import PLACE_RADIUS_M, distance_m
from daylog.vault import Vault

logger = logging.getLogger(__name__)

# Public Overpass servers, tried in turn (the main one is often busy).
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)
NOMINATIM_SEARCH = "https://nominatim.openstreetmap.org/search"
NOMINATIM_GAP_S = 1.1  # Nominatim's usage policy: one request a second
SAID_BOX_DEG = 0.3  # a named place is searched for this far around the day
SAID_NEAR_M = 600.0  # and must be this close to a stay to name it
USER_AGENT = "daylog/1.0 (personal journal)"
LOOKUPS = "location/lookups.yaml"
LOOKUP_RADIUS_M = 80
CELL = 0.0005  # cache cell, ~50 m
SURE_M = 45.0  # a map feature this close (or one you're inside) is a sure guess
MIN_STAY_H = 0.25  # shorter stays aren't places
ASK_STAY_H = 0.5  # a one-off stay shorter than this with no guess isn't asked about
TRIP_STOP_H = 0.5  # a stop this short between two moves is part of the trip
TRIP_MOVE_M = 1000.0
ASK_BACK_DAYS = 7
MAX_LOOKUPS = 12  # network lookups per request; the rest wait for the cache

# OpenStreetMap tag -> (our place kind, a word for it). Checked in order.
TAG_KINDS: list[tuple[str, str, str, str]] = [
    ("aeroway", "aerodrome", "transit", "airport"),
    ("aeroway", "terminal", "transit", "airport terminal"),
    ("amenity", "bus_station", "transit", "bus station"),
    ("public_transport", "station", "transit", "station"),
    ("railway", "station", "transit", "train station"),
    ("amenity", "ferry_terminal", "transit", "ferry terminal"),
    ("amenity", "fuel", "transit", "gas station"),
    ("amenity", "car_rental", "transit", "car rental"),
    ("amenity", "parking", "transit", "parking"),
    ("amenity", "dive_centre", "dive_site", "dive centre"),
    ("sport", "scuba_diving", "dive_site", "dive spot"),
    ("sport", "free_flying", "fly_site", "flying site"),
    ("sport", "surfing", "surf_spot", "surf spot"),
    ("tourism", "hotel", "stay", "hotel"),
    ("tourism", "hostel", "stay", "hostel"),
    ("tourism", "guest_house", "stay", "guest house"),
    ("tourism", "motel", "stay", "motel"),
    ("tourism", "apartment", "stay", "apartment"),
    ("tourism", "chalet", "stay", "cabin"),
    ("tourism", "camp_site", "stay", "campsite"),
    ("amenity", "restaurant", "food", "restaurant"),
    ("amenity", "cafe", "food", "café"),
    ("amenity", "fast_food", "food", "fast food"),
    ("amenity", "food_court", "food", "food court"),
    ("amenity", "bar", "food", "bar"),
    ("amenity", "pub", "food", "pub"),
    ("amenity", "ice_cream", "food", "ice cream"),
    ("shop", "bakery", "food", "bakery"),
    ("natural", "beach", "beach", "beach"),
    ("leisure", "beach_resort", "beach", "beach club"),
    ("tourism", "viewpoint", "viewpoint", "viewpoint"),
    ("leisure", "fitness_centre", "venue", "gym"),
    ("leisure", "sports_centre", "venue", "sports centre"),
    ("amenity", "coworking_space", "venue", "coworking"),
    ("office", "coworking", "venue", "coworking"),
    ("amenity", "school", "venue", "school"),
    ("amenity", "university", "venue", "university"),
    ("tourism", "museum", "venue", "museum"),
    ("tourism", "attraction", "other", "attraction"),
    ("leisure", "park", "other", "park"),
    ("shop", "supermarket", "other", "supermarket"),
]
_KEYS = sorted({k for k, _, _, _ in TAG_KINDS} | {"shop", "amenity", "natural", "leisure"})

# The kind of place an activity happens at.
ACTIVITY_KINDS: dict[str, str] = {
    "dive": "dive_site",
    "diving": "dive_site",
    "scuba": "dive_site",
    "freedive": "dive_site",
    "freediving": "dive_site",
    "snorkel": "dive_site",
    "surf": "surf_spot",
    "foil": "surf_spot",
    "kite": "wind_spot",
    "paraglide": "fly_site",
    "speedfly": "fly_site",
    "paramotor": "fly_site",
    "hike": "hike",
    "travel": "transit",
}


class LookupError_(RuntimeError):
    """The map service couldn't be reached or answered nonsense."""


# -- the map ------------------------------------------------------------------------


def cell(lat: float, lon: float) -> str:
    return f"{round(lat / CELL) * CELL:.4f},{round(lon / CELL) * CELL:.4f}"


def _query(lat: float, lon: float) -> str:
    at = f"{lat:.6f},{lon:.6f}"
    near = "".join(f"nwr(around:{LOOKUP_RADIUS_M},{at})[name][{k}];" for k in _KEYS)
    return (
        "[out:json][timeout:20];"
        f"({near});out center tags 40;"
        f"is_in({at})->.a;"
        "(area.a[name][aeroway];area.a[name][tourism];area.a[name][leisure];"
        "area.a[name][natural];area.a[name][amenity];"
        'area.a[name][boundary=administrative][admin_level~"^(6|7|8|9)$"];);'
        "out tags 20;"
    )


def fetch(lat: float, lon: float, client: httpx.Client | None = None) -> dict[str, Any]:
    """What OpenStreetMap has around a point: {"pois": [{name, key, value,
    lat, lon, inside}], "town": name or None}. Raises LookupError_."""
    http = client or httpx.Client(timeout=50.0, headers={"User-Agent": USER_AGENT})
    elements: list[dict[str, Any]] | None = None
    errors = []
    try:
        for url in OVERPASS_URLS:
            try:
                r = http.post(url, data={"data": _query(lat, lon)})
                r.raise_for_status()
                elements = r.json().get("elements") or []
                break
            except (httpx.HTTPError, ValueError) as exc:
                errors.append(f"{url.split('/')[2]}: {exc}".splitlines()[0])
    finally:
        if client is None:
            http.close()
    if elements is None:
        raise LookupError_("; ".join(errors))
    pois: list[dict[str, Any]] = []
    town, town_level = None, -1
    for e in elements:
        tags = e.get("tags") or {}
        name = str(tags.get("name") or "").strip()
        if not name:
            continue
        if e.get("type") == "area" and tags.get("boundary") == "administrative":
            level = int(tags.get("admin_level") or 0)
            if level > town_level:
                town, town_level = name, level
            continue
        kind = _kind(tags, name)
        if kind is None:
            continue
        inside = e.get("type") == "area"
        p_lat = e.get("lat", (e.get("center") or {}).get("lat"))
        p_lon = e.get("lon", (e.get("center") or {}).get("lon"))
        pois.append(
            {
                "name": name[:80],
                "kind": kind[0],
                "label": kind[1],
                "lat": round(float(p_lat), 6) if p_lat is not None else None,
                "lon": round(float(p_lon), 6) if p_lon is not None else None,
                "inside": inside,
            }
        )
    return {"pois": pois[:40], "town": town}


def search_said(
    name: str, lat: float, lon: float, client: httpx.Client | None = None
) -> list[dict[str, Any]]:
    """Places called `name` within SAID_BOX_DEG of a point (Nominatim):
    [{name, kind, label, lat, lon}]. Raises LookupError_."""
    http = client or httpx.Client(timeout=20.0, headers={"User-Agent": USER_AGENT})
    box = f"{lon - SAID_BOX_DEG},{lat + SAID_BOX_DEG},{lon + SAID_BOX_DEG},{lat - SAID_BOX_DEG}"
    try:
        r = http.get(
            NOMINATIM_SEARCH,
            params={"q": name, "format": "jsonv2", "limit": 5, "viewbox": box, "bounded": 1},
        )
        r.raise_for_status()
        found = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise LookupError_(str(exc)) from exc
    finally:
        if client is None:
            http.close()
    out = []
    for f in found if isinstance(found, list) else []:
        kind = _kind({str(f.get("category")): f.get("type")}, str(f.get("name") or name))
        out.append(
            {
                "name": str(f.get("name") or name)[:80],
                "kind": kind[0] if kind else "other",
                "label": kind[1] if kind else str(f.get("type") or "place").replace("_", " "),
                "lat": round(float(f["lat"]), 6),
                "lon": round(float(f["lon"]), 6),
            }
        )
    return out


def _kind(tags: dict[str, Any], name: str) -> tuple[str, str] | None:
    if "cenote" in _plain(name):
        return "dive_site", "cenote"
    for key, value, kind, label in TAG_KINDS:
        if tags.get(key) == value:
            return kind, label
    if tags.get("shop"):
        return "other", "shop"
    if tags.get("amenity"):
        return "other", str(tags["amenity"]).replace("_", " ")
    return None


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower()).strip()


_FILLER = {"the", "de", "del", "la", "el", "los", "las", "a", "of"}


def same_name(said: str, name: str) -> bool:
    """Whether what you said names this place ("Gran Cenote" / "Grand Cenote")."""
    want = [w for w in _plain(said).split() if w not in _FILLER]
    have = [w for w in _plain(name).split() if w not in _FILLER]
    return bool(want) and all(
        any(SequenceMatcher(None, w, h).ratio() >= 0.8 for h in have) for w in want
    )


@dataclass
class Lookups:
    """The lookup cache, read once and written once."""

    v: Vault
    today: date
    client: httpx.Client | None = None
    budget: int = MAX_LOOKUPS
    data: dict[str, Any] = field(default_factory=dict)
    dirty: bool = False

    def __post_init__(self) -> None:
        raw = self.v.read_yaml(LOOKUPS, {})
        self.data = dict(raw) if isinstance(raw, dict) else {}

    def cached(self, lat: float, lon: float) -> dict[str, Any] | None:
        found = self.data.get(cell(lat, lon))
        return found if isinstance(found, dict) else None

    def missing(self, lat: float, lon: float) -> bool:
        return self.cached(lat, lon) is None

    def get(self, lat: float, lon: float) -> dict[str, Any] | None:
        """The cached answer, else a lookup while the budget lasts."""
        found = self.cached(lat, lon)
        if found is not None or self.budget <= 0:
            return found
        self.budget -= 1
        try:
            found = fetch(lat, lon, self.client)
        except LookupError_ as exc:
            logger.warning("map lookup failed: %s", exc)
            self.budget = 0  # the service is down or busy: stop asking it
            return None
        found["on"] = self.today.isoformat()
        self.data[cell(lat, lon)] = found
        self.dirty = True
        return found

    @staticmethod
    def _said_key(name: str, lat: float, lon: float) -> str:
        return f"said:{_plain(name)}@{round(lat, 1):.1f},{round(lon, 1):.1f}"

    def said(self, name: str, lat: float, lon: float) -> list[dict[str, Any]] | None:
        """Places called `name` around a point: cached, else searched while
        the budget lasts (None: not known yet)."""
        key = self._said_key(name, lat, lon)
        found = self.data.get(key)
        if isinstance(found, list) or self.budget <= 0:
            return found if isinstance(found, list) else None
        self.budget -= 1
        time.sleep(NOMINATIM_GAP_S if self.client is None else 0)
        try:
            found = search_said(name, lat, lon, self.client)
        except LookupError_ as exc:
            logger.warning("place search failed: %s", exc)
            return None
        self.data[key] = found
        self.dirty = True
        return found

    def save(self) -> None:
        if self.dirty:
            self.v.write_yaml(LOOKUPS, self.data, "location: map lookups")
            self.dirty = False


# -- a day's spots and their guesses -----------------------------------------------------


@dataclass
class Row:
    lat: float
    lon: float
    hours: float
    times: list[str]
    night: bool
    name: str = ""
    kind: str = "other"
    why: str = ""
    label: str = ""
    sure: bool = False
    also: list[list[float]] = field(default_factory=list)  # more spots of the same place

    def plain(self) -> dict[str, Any]:
        return {
            "lat": round(self.lat, 6),
            "lon": round(self.lon, 6),
            "hours": round(self.hours, 2),
            "times": self.times,
            "night": self.night,
            "name": self.name,
            "kind": self.kind,
            "why": self.why,
            "label": self.label,
            "sure": self.sure,
            "also": self.also,
        }


def _span(v: dict[str, Any]) -> tuple[datetime, datetime] | None:
    a, b = location_feed._when(v.get("start")), location_feed._when(v.get("end"))
    return (a, b) if a and b and b > a else None


def day_rows(
    visits: list[dict[str, Any]], skipped: list[dict[str, Any]] | None = None
) -> tuple[list[Row], int]:
    """The day's stays at no known place worth a row (same spot joined), and
    how many short stops were folded into a trip."""
    timed = [(v, s) for v in visits if (s := _span(v))]
    timed.sort(key=lambda t: t[1][0])
    rows: list[Row] = []
    folded = 0
    for i, (v, (a, b)) in enumerate(timed):
        lat, lon = location_feed._num(v.get("lat")), location_feed._num(v.get("lon"))
        if v.get("place") or lat is None or lon is None:
            continue
        hours = (b - a).total_seconds() / 3600
        if hours < MIN_STAY_H:
            continue
        if hours < TRIP_STOP_H and 0 < i < len(timed) - 1:
            before, after = timed[i - 1][0], timed[i + 1][0]
            far = [
                distance_m(lat, lon, float(o["lat"]), float(o["lon"]))
                for o in (before, after)
                if location_feed._num(o.get("lat")) is not None
                and location_feed._num(o.get("lon")) is not None
            ]
            if len(far) == 2 and min(far) > TRIP_MOVE_M:
                folded += 1
                continue
        if any(
            (k_lat := location_feed._num(k.get("lat"))) is not None
            and (k_lon := location_feed._num(k.get("lon"))) is not None
            and distance_m(lat, lon, k_lat, k_lon) <= PLACE_RADIUS_M
            for k in skipped or []
        ):
            continue
        # A night: into the small hours (the day's file starts at midnight)
        # or on past the end of the evening (it carries on in tomorrow's).
        long = (b - a) >= timedelta(hours=2)
        night = long and (a.hour <= 3 or (b.hour, b.minute) >= (23, 55))
        when = f"{a:%H:%M}–{b:%H:%M}"
        same = next((r for r in rows if distance_m(r.lat, r.lon, lat, lon) <= PLACE_RADIUS_M), None)
        if same:
            total = same.hours + hours
            same.lat = (same.lat * same.hours + lat * hours) / total
            same.lon = (same.lon * same.hours + lon * hours) / total
            same.hours, same.night = total, same.night or night
            same.times.append(when)
        else:
            rows.append(Row(lat, lon, hours, [when], night))
    return rows, folded


def _activities(frontmatter: dict[str, Any] | None) -> list[tuple[str, str]]:
    """(place kind, the place you said) for the day's activities."""
    out = []
    for act in (frontmatter or {}).get("activities") or []:
        if not isinstance(act, dict):
            continue
        kind = ACTIVITY_KINDS.get(str(act.get("type") or "").lower())
        said = str(act.get("place_mention") or "").strip()
        if kind or said:
            out.append((kind or "", said))
    return out


def _near(row: Row, pois: list[dict[str, Any]]) -> list[tuple[float, dict[str, Any]]]:
    out = []
    for p in pois:
        if p.get("inside"):
            out.append((0.0, p))
        elif p.get("lat") is not None and p.get("lon") is not None:
            out.append((distance_m(row.lat, row.lon, p["lat"], p["lon"]), p))
    return sorted(out, key=lambda t: t[0])


def guess(
    row: Row,
    found: dict[str, Any] | None,
    said: list[tuple[str, str]],
    named: dict[str, list[dict[str, Any]]] | None = None,
) -> None:
    """Fill a row's guess from what you said, where you slept and the map.
    `named`: what a search found for each place you said that day."""
    near = _near(row, (found or {}).get("pois") or [])
    town = (found or {}).get("town")
    # 1. A place you named that day, which the map (or the spot's kind) backs.
    for kind, place in said:
        if not place:
            continue
        hits = [(d, p) for d, p in near if same_name(place, p["name"])]
        hits += [
            (d, p)
            for p in (named or {}).get(place) or []
            if (d := distance_m(row.lat, row.lon, p["lat"], p["lon"])) <= SAID_NEAR_M
        ]
        if hits:
            p = min(hits, key=lambda t: t[0])[1]
            row.name, row.kind, row.label = place, kind or p["kind"], p["label"]
            row.why, row.sure = f"you said {place}; the map has {p['name']} here", True
            return
        if kind and any(p["kind"] == kind for _, p in near):
            p = next(p for _, p in near if p["kind"] == kind)
            row.name, row.kind, row.label = place, kind, p["label"]
            row.why, row.sure = f"you said {place}; the map has a {p['label']} here", True
            return
    # 2. Inside an airport or station's grounds: transit, even overnight.
    if near and near[0][1].get("inside") and near[0][1]["kind"] == "transit":
        p = near[0][1]
        row.name, row.kind, row.label = p["name"], "transit", p["label"]
        row.why, row.sure = f"map: {p['label']}", True
        return
    # 3. Where you slept.
    if row.night:
        lodging = next(((d, p) for d, p in near if p["kind"] == "stay"), None)
        if lodging and lodging[0] <= SURE_M * 2:
            row.name, row.label = lodging[1]["name"], lodging[1]["label"]
        else:
            row.name = f"Where I stayed in {town}" if town else "Where I stayed"
        row.kind, row.why, row.sure = "stay", "you slept here", True
        return
    # 4. The map: what you were inside, else the closest feature.
    if near:
        d, p = near[0]
        row.name, row.kind, row.label = p["name"], p["kind"], p["label"]
        row.why = f"map: {p['label']}" + (f" in {town}" if town else "")
        row.sure = d <= SURE_M
        return


def _centre(rows: list[Row]) -> tuple[float, float]:
    total = sum(r.hours for r in rows) or 1.0
    return (
        sum(r.lat * r.hours for r in rows) / total,
        sum(r.lon * r.hours for r in rows) / total,
    )


def day_guesses(v: Vault, day: date, look: Lookups) -> dict[str, Any]:
    """A day's card from what `look` knows (or may still fetch, within its
    budget): {"date", "rows": [...], "folded": n, "minor": n, "looking": n}.
    Rows are the stays worth asking about, each with its guess; `minor`
    counts the short one-offs left out, `looking` the spots not looked up
    yet."""
    visits = location_feed.read_days(v, day, day).get(day, [])
    skipped = v.read_yaml(location_feed.SKIPPED, [])
    rows, folded = day_rows(visits, skipped if isinstance(skipped, list) else [])
    entry = v.read_journal_entry(day)
    said = _activities(entry.frontmatter if entry else None)
    named: dict[str, list[dict[str, Any]]] = {}
    looking = 0
    if rows:
        lat, lon = _centre(rows)
        for _, place in said:
            if place and place not in named:
                hits = look.said(place, lat, lon)
                looking += hits is None
                named[place] = hits or []
    out: list[Row] = []
    minor = 0
    for row in rows:
        found = look.get(row.lat, row.lon)
        looking += found is None
        guess(row, found, said, named)
        # Two spots with one guess (two ends of an airport) are one place.
        same = next((r for r in out if row.name and (r.name, r.kind) == (row.name, row.kind)), None)
        if same:
            same.also.append([round(row.lat, 6), round(row.lon, 6)])
            same.hours += row.hours
            same.times += row.times
            continue
        if row.hours < ASK_STAY_H and not row.sure:
            minor += 1
            continue
        out.append(row)
    return {
        "date": day.isoformat(),
        "rows": [r.plain() for r in out],
        "folded": folded,
        "minor": minor,
        "looking": looking,
    }


def _recent(v: Vault, today: date) -> dict[date, list[dict[str, Any]]]:
    return location_feed.read_days(
        v, today - timedelta(days=ASK_BACK_DAYS), today - timedelta(days=1)
    )


def next_day(v: Vault, today: date) -> dict[str, Any] | None:
    """The latest finished day (last ASK_BACK_DAYS) with places to name, its
    guesses from the cache; None when every recent day is done. Never waits
    on the network."""
    skipped = v.read_yaml(location_feed.SKIPPED, [])
    skipped = skipped if isinstance(skipped, list) else []
    look = Lookups(v, today, budget=0)
    for day, visits in sorted(_recent(v, today).items(), reverse=True):
        if not day_rows(visits, skipped)[0]:
            continue
        card = day_guesses(v, day, look)
        if card["rows"]:
            return card
    return None


def warm(
    v: Vault,
    today: date,
    only: date | None = None,
    budget: int = MAX_LOOKUPS,
    client: httpx.Client | None = None,
) -> int:
    """Look up the spots (and the places you named) of the recent days, or
    of one day, that the cache doesn't know yet: newest day first, saving
    after each day. Returns how many lookups were made."""
    look = Lookups(v, today, client=client, budget=budget)
    days = [only] if only else sorted(_recent(v, today), reverse=True)
    for day in days:
        if look.budget <= 0:
            break
        day_guesses(v, day, look)
        look.save()
    return budget - look.budget


def label_for(look: Lookups, lat: float, lon: float) -> str:
    """What the map says is at a spot, from the cache only: "Taquería X
    (restaurant)", or ""."""
    found = look.cached(lat, lon)
    if not found:
        return ""
    row = Row(lat, lon, 0.0, [], False)
    near = _near(row, found.get("pois") or [])
    if not near or near[0][0] > SURE_M * 2:
        return ""
    p = near[0][1]
    return f"{p['name']} ({p['label']})"


def save_day(
    v: Vault, day: date, named: list[dict[str, Any]], skip: list[dict[str, Any]], today: date
) -> str:
    """The day's card confirmed: each named spot joins the places tree (its
    stays take the name), each skipped one is never asked about again."""
    from daylog.places import PlaceIndex

    saved, problems = 0, []
    for item in named:
        try:
            index = PlaceIndex(v.read_places())
            name = str(item["name"])
            place_id, _ = location_feed.name_stay(
                v, index, day, float(item["lat"]), float(item["lon"]), name, str(item["kind"])
            )
            for lat, lon in item.get("also") or []:
                location_feed.name_visits(v, day, place_id, name, float(lat), float(lon))
            saved += 1
        except location_feed.StayNameError as exc:
            problems.append(f"{item.get('name')}: {exc}")
    for item in skip:
        location_feed.skip_spot(v, float(item["lat"]), float(item["lon"]), today)
    parts = [f"Saved {saved} place{'s' * (saved != 1)}."] if saved else []
    if skip:
        parts.append(f"Won't ask about {len(skip)} more.")
    if problems:
        parts.append("Not saved: " + "; ".join(problems))
    return " ".join(parts) or "Nothing to save."
