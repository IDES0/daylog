"""The web app's JSON API: the route table and its handlers (docs/web-api.md).

Every handler returns (status, dict); calendar_server.py does the HTTP.
Before any handler runs: the session (401 signed_out), then for anything
but GET the CSRF rule (header `X-Daylog: 1`, and an Origin, when sent,
equal to the host; 403 otherwise). No CORS headers are ever sent.

Writes go through the service functions (journal_service, services, the
*_flow modules), and anything inferred comes back as a confirm card
(cards.py), never applied directly. The app never contacts anyone but the
user: the only thing sent from here is a notification to their own devices.

Never log request bodies, passwords or transcripts.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from daylog import (
    analytics,
    booked,
    booking,
    brief,
    chat,
    chat_flow,
    daily,
    dashboard,
    disciplines,
    edits,
    extract,
    health,
    health_stats,
    itinerary,
    journal_move,
    journal_service,
    llm,
    location_feed,
    measures,
    plan_flow,
    push,
    rankings,
    research,
    research_flow,
    review,
    ripple_flow,
    services,
    spot_guess,
    timeline,
    transcribe,
    vocab,
    wishlist_flow,
)
from daylog.disciplines import Graph
from daylog.places import PlaceIndex
from daylog.rankings import Insertion
from daylog.runtime import tz
from daylog.vault import (
    CorrectionConflictError,
    Vault,
    VaultError,
    dump_yaml_text,
    load_yaml_text,
)
from daylog.webapp import watch
from daylog.webapp.cards import Card, CardStore, Outcome, UnknownAction, action
from daylog.webapp.chat_store import ChatStore
from daylog.webapp.jobs import Jobs, key_for

logger = logging.getLogger(__name__)

MAX_JSON_BYTES = 64 * 1024
MAX_VOICE_BYTES = 20 * 1024 * 1024
JOURNAL_DEFAULT_DAYS = 14
JOURNAL_MAX_DAYS = 366
STATIC_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
}
_VOICE_SUFFIX = {"audio/webm": ".webm", "audio/mp4": ".m4a", "audio/ogg": ".ogg"}

Reply = tuple[int, dict[str, Any]]


def static_file(name: str) -> bytes | None:
    """One of the app shell's files from the package (static/), or None."""
    if name not in STATIC_FILES:
        return None
    try:
        return (resources.files("daylog.webapp") / "static" / name).read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None


def default_vault() -> Vault:
    """The vault, caught up with the remote (throttled — see Vault.sync)."""
    spool = os.environ.get("SPOOL_PATH")
    v = Vault(
        Path(os.environ.get("VAULT_PATH", "../daylog-vault")),
        Path(spool) if spool else None,
    )
    v.sync()
    return v


@dataclass
class Request:
    method: str
    path: str
    query: Mapping[str, list[str]] = field(default_factory=dict)
    # Lower-cased names.
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""
    signed_in: bool = False

    def arg(self, name: str, default: str = "") -> str:
        return (self.query.get(name) or [default])[0]


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message

    def reply(self) -> Reply:
        body = {"error": self.code}
        if self.message:
            body["message"] = self.message
        return self.status, body


def csrf_ok(method: str, headers: Mapping[str, str]) -> bool:
    """A non-GET request must carry X-Daylog: 1, and an Origin (when sent) must be
    this host (or the proxy's forwarded host)."""
    if method == "GET":
        return True
    if headers.get("x-daylog") != "1":
        return False
    origin = headers.get("origin")
    if origin is None:
        return True
    netloc = urlsplit(origin).netloc
    hosts = {h for h in (headers.get("host"), headers.get("x-forwarded-host")) if h}
    return bool(netloc) and netloc in hosts


def body_limit(path: str) -> int:
    return MAX_VOICE_BYTES if path == "/api/voice" else MAX_JSON_BYTES


_LOOKING = threading.Lock()  # one background map lookup run at a time


def heart_line(
    day: date, records: Mapping[str, Any] | None, after: Mapping[str, Any] | None
) -> list[list[float]]:
    """The day's heart rate per 5 minutes, 4am to 4am: [[hour, avg, min, max]],
    hours on the day's axis (past 24 is after midnight)."""
    out: list[list[float]] = []
    for recs in (records, after):
        for r in (recs or {}).get("heart") or []:
            moment = health.wall(r.get("at"))
            if moment is None or not isinstance(r.get("avg"), int | float):
                continue
            hour = measures.clock_hours(moment, day)
            if timeline.DAY_START <= hour < timeline.DAY_END:
                out.append(
                    [round(hour, 3), r["avg"], r.get("min", r["avg"]), r.get("max", r["avg"])]
                )
    return sorted(out)


def heart_range(daily: Mapping[str, Any] | None) -> dict[str, float]:
    """The day's lowest, average and highest heart rate, from the daily export."""
    out: dict[str, float] = {}
    for key in ("min", "avg", "max"):
        value = (daily or {}).get(f"heart_rate_{key}")
        if isinstance(value, int | float):
            out[key] = round(value)
    return out


def plain(value: Any) -> Any:
    """Vault data (ruamel maps, dates) as JSON-ready values."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [plain(v) for v in value]
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)


def day_scores(frontmatter: Mapping[str, Any] | None) -> dict[str, Any]:
    """A day's two scores, each {score, note|why} or None: `rating` is the
    user's own, `assessment` the assistant's."""
    fm = frontmatter or {}
    return {
        key: extract.day_score(fm.get(key), text_key)
        for key, text_key in extract.SCORE_FIELDS.items()
    }


def _date(value: Any, name: str = "date") -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ApiError(400, "bad_date", f"{name} must be YYYY-MM-DD") from exc


def _int(value: str, default: int, low: int = 1, high: int = 3650) -> int:
    if not value:
        return default
    if not value.isdigit():
        raise ApiError(400, "bad_number", f"expected a number, got {value[:20]!r}")
    return max(low, min(high, int(value)))


def _text_field(data: Mapping[str, Any], name: str, limit: int = 20000) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, "missing_field", f"'{name}' is required")
    return value.strip()[:limit]


def book_base(req: Request) -> str:
    """Where booking links live: https://<BOOK_HOST>, else book.<the site's domain>
    (book.example.com for app.example.com), else /book on this host."""
    env = os.environ.get("BOOK_HOST", "").strip()
    if env:
        return f"https://{env}"
    host = (req.headers.get("x-forwarded-host") or req.headers.get("host") or "").split(",")[0]
    name = host.strip().split(":")[0]
    labels = name.split(".")
    if len(labels) >= 2 and not name.replace(".", "").isdigit() and name != "localhost":
        return "https://book." + ".".join(labels[-2:])
    return f"http://{host.strip()}/book" if host else "/book"


Handler = Callable[[Request, re.Match[str]], Reply]


class Api:
    """One per server: the routes, the open cards and the web chat."""

    def __init__(
        self,
        vault: Callable[[], Vault] = default_vault,
        now: Callable[[], datetime] | None = None,
        spawn: Callable[[Callable[[], None]], None] | None = None,
        run_notes: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._vault = vault
        self._now = now or (lambda: datetime.now(tz()))
        self._spawn = spawn or _spawn_thread
        self.cards = CardStore()
        self._offered_spots: set[tuple[str, date]] = set()
        self.chat = ChatStore()
        # Notes are logged off the request, and spooled so a restart resumes
        # them: see jobs.py and `resume`.
        self.jobs = Jobs(run_notes or _spawn_thread, spool=lambda: self._vault().spool())
        gets: list[tuple[str, Handler]] = [
            (r"/api/me", self.me),
            (r"/api/jobs", self.job_list),
            (r"/api/push", self.push_status),
            (r"/api/jobs/([0-9a-f]{16})", self.job),
            (r"/api/home", self.home),
            (r"/api/map", self.map),
            (r"/api/calendar", self.calendar),
            (r"/api/health", self.health_view),
            (r"/api/devices", self.device_list),
            (r"/api/journal", self.journal),
            (r"/api/journal/(\d{4}-\d{2}-\d{2})", self.journal_day),
            (r"/api/chat", self.chat_history),
            (r"/api/brief", self.brief),
            (r"/api/surf", self.surf),
            (r"/api/fly", self.fly),
            (r"/api/upcoming", self.upcoming),
            (r"/api/status", self.status),
            (r"/api/usage", self.usage),
            (r"/api/site", self.site),
            (r"/api/plan", self.plan),
            (r"/api/trail", self.trail),
            (r"/api/places", self.places),
            (r"/api/places/unnamed", self.unnamed_spots),
            (r"/api/places/day-card", self.day_card),
            (r"/api/places/([A-Za-z0-9_.-]+)", self.place),
            (r"/api/wishlist", self.wishlist),
            (r"/api/rankings", self.rankings),
            (r"/api/review", self.review),
            (r"/api/disciplines", self.disciplines),
            (r"/api/changes", self.changes),
            (r"/api/cards", self.open_cards),
            (r"/api/booking", self.booking_list),
            (r"/api/booking/pages/([a-z0-9-]{1,40})", self.booking_get),
        ]
        posts: list[tuple[str, Handler]] = [
            (r"/api/log", self.log),
            (r"/api/voice", self.voice),
            (r"/api/reconcile", self.reconcile),
            (r"/api/journal/(\d{4}-\d{2}-\d{2})/move", self.move_note),
            (r"/api/places/from-stay", self.name_stay),
            (r"/api/places/skip-spot", self.skip_spot),
            (r"/api/places/day-card", self.save_day_card),
            (r"/api/chat", self.chat_send),
            (r"/api/chat/reset", self.chat_reset),
            (r"/api/push/subscribe", self.push_subscribe),
            (r"/api/devices", self.device_add),
            (r"/api/devices/([0-9a-f]{8})/revoke", self.device_revoke),
            (r"/api/push/test", self.push_test),
            (r"/api/brief", self.make_brief),
            (r"/api/plan", self.make_plan),
            (r"/api/ripple", self.ripple),
            (r"/api/wishlist", self.want),
            (r"/api/research", self.research),
            (r"/api/rankings/session", self.rank_start),
            (r"/api/rankings/session/next", self.rank_next),
            (r"/api/rankings/move", self.rank_move),
            (r"/api/rankings/remove", self.rank_remove),
            (r"/api/review", self.make_review),
            (r"/api/changes/([0-9a-f]{4,40})/revert", self.revert),
            (r"/api/cards/(c_[0-9a-f]+)", self.answer_card),
            (r"/api/booking/pages", self.booking_create),
            (r"/api/booking/pages/([a-z0-9-]{1,40})", self.booking_save),
            (r"/api/booking/pages/([a-z0-9-]{1,40})/open", self.booking_open),
            (r"/api/booking/pages/([a-z0-9-]{1,40})/delete", self.booking_delete),
            (r"/api/booking/(b_[0-9a-f]{4,20})/cancel", self.booking_cancel),
        ]
        self._routes: list[tuple[str, re.Pattern[str], Handler]] = [
            ("GET", re.compile(p), h) for p, h in gets
        ] + [("POST", re.compile(p), h) for p, h in posts]

    # -- dispatch ---------------------------------------------------------------

    def precheck(self, req: Request) -> Reply | None:
        """Session first, then CSRF; run before the body is even read."""
        if not req.signed_in:
            return 401, {"error": "signed_out"}
        if not csrf_ok(req.method, req.headers):
            return 403, {"error": "forbidden", "message": "Missing X-Daylog header or bad Origin."}
        return None

    def handle(self, req: Request) -> Reply:
        refused = self.precheck(req)
        if refused is not None:
            return refused
        for method, pattern, handler in self._routes:
            match = pattern.fullmatch(req.path)
            if match and method == req.method:
                try:
                    return handler(req, match)
                except ApiError as exc:
                    return exc.reply()
                except Exception:
                    logger.exception("api %s %s failed", req.method, req.path)
                    return 500, {
                        "error": "server_error",
                        "message": "Something went wrong — check the server logs.",
                    }
        if any(p.fullmatch(req.path) for _, p, _ in self._routes):
            return 405, {"error": "method_not_allowed"}
        return 404, {"error": "not_found"}

    # -- helpers ------------------------------------------------------------------

    def _today(self) -> date:
        return daily.logical_day(self._now())

    @staticmethod
    def _json(req: Request) -> dict[str, Any]:
        if not req.body.strip():
            return {}
        try:
            data = json.loads(req.body)
        except ValueError as exc:
            raise ApiError(400, "bad_json", "The body isn't valid JSON.") from exc
        if not isinstance(data, dict):
            raise ApiError(400, "bad_json", "The body must be a JSON object.")
        return data

    def _cards(self, cards: list[Card]) -> list[dict[str, Any]]:
        return [c.to_json() for c in cards]

    def _budget(self, v: Vault, estimate: float) -> None:
        if not llm.can_spend(v, estimate):
            raise ApiError(402, "budget", "The monthly API budget is spent.")

    # -- session / home -----------------------------------------------------------

    def me(self, req: Request, m: re.Match[str]) -> Reply:
        return 200, {"signed_in": True, "today": self._today().isoformat(), "tz": str(tz())}

    def home(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        today = self._today()
        location = v.read_location() or []
        index = PlaceIndex(v.read_places())
        current = brief.current_location(location)
        where = None
        if current:
            since = dashboard._as_date(current.get("from"))
            node = index.current_place(current)
            where = {
                "place": str(current.get("place", "")),
                "since": since.isoformat() if since else None,
                "day": (today - since).days + 1 if since else None,
                "path": index.path_name(node["id"]) if node else None,
            }

        legs = []
        here_id = dashboard._here_id(index, location)
        for e in v.read_itinerary() or []:
            ahead = dashboard._ahead(e, today, index, here_id)
            if ahead is not None:
                legs.append(
                    {
                        "place": str(e.get("place", e.get("id", "?"))),
                        "when": ahead[1],
                        "date": ahead[0].isoformat(),
                        "status": e.get("status"),
                        "type": e.get("type", "soft"),
                    }
                )
        legs.sort(key=lambda leg: leg["date"])

        goal_list = []
        for g in disciplines.live_goals(v):
            if not isinstance(g, dict) or g.get("status", "active") != "active":
                continue
            progress, target = (
                dashboard._number(g.get("progress")),
                dashboard._number(g.get("target")),
            )
            goal_list.append(
                {
                    "id": g.get("id"),
                    "title": str(g.get("title", g.get("id", "?"))),
                    "type": g.get("type", "soft"),
                    "metric": g.get("metric"),
                    "progress": progress,
                    "target": target,
                    "percent": min(100, round(100 * progress / target))
                    if progress is not None and target
                    else None,
                    "when": dashboard._when(g)[1],
                    "slips": len(g.get("slip_history") or []),
                    "discipline": g.get("discipline"),
                    "notes": g.get("notes"),
                }
            )

        dates = v.list_journal_dates()
        everything = v.read_journal_range(min(dates), today) if dates else {}
        start = today - timedelta(days=dashboard.RECENT_DAYS - 1)
        stats = review.week_stats({d: e for d, e in everything.items() if d >= start})
        week = {
            "days_logged": stats["days_logged"],
            "of": dashboard.RECENT_DAYS,
            "activities": [
                {"label": kind, "days": n, "hours": stats["activity_hours"].get(kind)}
                for kind, n in stats["activity_days"].items()
            ],
            "energy": stats["avg_energy"],
            "mood": stats["avg_mood"],
            "focus": stats["avg_focus"],
            "kcal": stats["avg_kcal_per_day"],
            "protein_g": stats["avg_protein_g_per_day"],
        }
        milestones = list(
            reversed(review.week_stats(everything)["milestones"][-dashboard.MAX_MILESTONES :])
        )
        entry = everything.get(today)
        today_entry = (
            {
                "summary": entry.summary,
                "activities": plain(entry.frontmatter.get("activities") or []),
            }
            if entry
            else None
        )
        self._sync_proposals(v)
        return 200, {
            "today": today.isoformat(),
            "weekday": today.strftime("%A"),
            "where": where,
            "next": legs[:8],
            "goals": goal_list,
            "week": week,
            "milestones": milestones,
            "today_entry": today_entry,
            "open_cards": len(self.cards.open()),
        }

    def map(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        data = dashboard.future_map(
            v.read_itinerary(), PlaceIndex(v.read_places()), v.read_location(), self._today()
        )
        return 200, plain(data)

    def calendar(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        today = self._today()
        week_of = _date(req.arg("week"), "week") if req.arg("week") else today
        monday = dashboard.week_start(min(week_of, today))
        days = [monday + timedelta(days=i) for i in range(7)]
        entries = v.read_journal_range(monday, days[-1])
        measured = health.read_days(v, monday, days[-1] + timedelta(days=1))
        bookings = booked.read(v, monday, days[-1])
        places = location_feed.read_days(v, monday, days[-1] + timedelta(days=1))
        place_nodes = v.read_places()
        names = {str(n["id"]): str(n.get("name") or n["id"]) for n in place_nodes if n.get("id")}
        numbers = v.read_yaml(health.FILE, {})
        graph = Graph(v.read_disciplines())
        look = spot_guess.Lookups(v, today, budget=0)
        out = []
        for d in days:
            entry = entries.get(d)
            blocks = timeline.day_blocks(
                entry.frontmatter if entry else None,
                measured.get(d),
                measured.get(d + timedelta(days=1)),
                graph,
                d,
                bookings.get(d),
                places.get(d, []) + places.get(d + timedelta(days=1), []),
                names,
                place_nodes,
            )
            for b in blocks:
                # An unnamed stay says what the map has there (cache only).
                lat, lon = b.facts.get("lat"), b.facts.get("lon")
                if b.layer != "place" or b.detail:
                    continue
                if not (isinstance(lat, float | int) and isinstance(lon, float | int)):
                    continue
                if label := spot_guess.label_for(look, float(lat), float(lon)):
                    b.facts["map"] = label
            out.append(
                {
                    "date": d.isoformat(),
                    "summary": entry.summary if entry else None,
                    "blocks": [
                        {
                            "label": b.kind,
                            "detail": b.detail,
                            "start": b.start,
                            "end": b.end,
                            "hours": round(b.end - b.start, 2),
                            "time": b.time,
                            "guess": b.guessed,
                            "session": b.session,
                            "lane": b.lane,
                            "lanes": b.lanes,
                            "layer": b.layer,
                            "source": b.source,
                            "facts": plain(b.facts),
                            "hue": dashboard._hue(b.kind),
                        }
                        for b in blocks
                    ],
                    "measured": health_stats.day_numbers(
                        health.for_day(numbers, d), measured.get(d)
                    ),
                    "heart": heart_line(d, measured.get(d), measured.get(d + timedelta(days=1))),
                    "heart_range": heart_range(health.for_day(numbers, d)),
                    **day_scores(entry.frontmatter if entry else None),
                }
            )
        nxt = monday + timedelta(days=7)
        frontmatters = [e.frontmatter for e in entries.values()]
        return 200, {
            "week_of": monday.isoformat(),
            "days": out,
            "averages": {key: review.score_avg(frontmatters, key) for key in extract.SCORE_FIELDS},
            "prev": (monday - timedelta(days=7)).isoformat(),
            "next": nxt.isoformat() if nxt <= today else None,
        }

    # -- watch & shortcuts (webapp/watch.py) ----------------------------------------

    @staticmethod
    def _watch_urls(req: Request) -> dict[str, str]:
        host = (req.headers.get("x-forwarded-host") or req.headers.get("host") or "").split(",")[0]
        host = host.strip()
        local = host.startswith(("localhost", "127.0.0.1"))
        origin = f"{'http' if local else 'https'}://{host}" if host else ""
        return {"log": f"{origin}/watch/log", "ask": f"{origin}/watch/ask"}

    def device_list(self, req: Request, m: re.Match[str]) -> Reply:
        found = [watch.public(d) for d in watch.devices(self._vault())]
        return 200, {"devices": found, "urls": self._watch_urls(req)}

    def device_add(self, req: Request, m: re.Match[str]) -> Reply:
        name = str(self._json(req).get("name") or "")
        try:
            device, token = watch.add(self._vault(), name, self._today())
        except ValueError as exc:
            raise ApiError(409, "too_many", str(exc)) from exc
        # The token exists in clear only in this reply; the vault keeps its hash.
        return 200, {"device": watch.public(device), "token": token, "urls": self._watch_urls(req)}

    def device_revoke(self, req: Request, m: re.Match[str]) -> Reply:
        if not watch.revoke(self._vault(), m.group(1), self._today()):
            raise ApiError(404, "not_found", "No such device, or already revoked.")
        return 200, {"ok": True}

    def health_view(self, req: Request, m: re.Match[str]) -> Reply:
        """Trends from the watch, phone and computer (health_stats.py); `days` 7..400."""
        v = self._vault()
        today = self._today()
        n = _int(req.arg("days"), 30, 7, 400)
        # Enough history behind the range for its last week's 28-day baseline.
        span = max(n, health_stats.BASELINE_RECENT + health_stats.BASELINE_BEFORE)
        start = today - timedelta(days=span - 1)
        dates = [start + timedelta(days=i) for i in range(span)]
        records = health.read_days(v, start, today)
        journal = {d: e.frontmatter for d, e in v.read_journal_range(start, today).items()}
        rows = health_stats.series(dates, v.read_yaml(health.FILE, {}), records, journal)
        shown = rows[-n:]
        in_range = {d: r for d, r in records.items() if d >= today - timedelta(days=n - 1)}
        measured = [r["date"] for r in rows if set(r) - {"date", "energy", "mood", "focus"}]
        labels = {k: [label, unit] for k, (label, unit, _) in health_stats.DAILY.items()}
        labels.update({k: [label, unit] for k, (label, unit) in health_stats.DERIVED.items()})
        return 200, {
            "today": today.isoformat(),
            "days": n,
            "series": shown,
            "baselines": health_stats.baselines(rows),
            "correlations": health_stats.correlations(shown),
            "workouts": health_stats.workout_totals(in_range),
            "screen": health_stats.screen_totals(in_range),
            "labels": labels,
            "last_measured": measured[-1] if measured else None,
        }

    # -- journal ----------------------------------------------------------------------

    @staticmethod
    def _day(d: date, entry: Any) -> dict[str, Any]:
        fm = entry.frontmatter
        return {
            "date": d.isoformat(),
            "summary": entry.summary,
            "activities": plain(fm.get("activities") or []),
            "meals": plain(fm.get("meals") or []),
            "felt": plain(fm.get("felt") or []),
            "milestones": plain(fm.get("milestones") or []),
            "location": plain(fm.get("location")),
            "notes": journal_service.note_count(entry.summary),
            **day_scores(fm),
        }

    def journal(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        end = _date(req.arg("to"), "to") if req.arg("to") else self._today()
        start = (
            _date(req.arg("from"), "from")
            if req.arg("from")
            else end - timedelta(days=JOURNAL_DEFAULT_DAYS - 1)
        )
        if start > end:
            raise ApiError(400, "bad_range", "'from' is after 'to'.")
        start = max(start, end - timedelta(days=JOURNAL_MAX_DAYS - 1))
        entries = v.read_journal_range(start, end)
        return 200, {"days": [self._day(d, e) for d, e in sorted(entries.items(), reverse=True)]}

    def journal_day(self, req: Request, m: re.Match[str]) -> Reply:
        day = _date(m.group(1))
        entry = self._vault().read_journal_entry(day)
        if entry is None:
            raise ApiError(404, "not_found", f"No entry for {day.isoformat()}.")
        told = [
            {"index": i, "heading": n.heading, "text": n.text}
            for i, n in enumerate(journal_move.notes(entry))
        ]
        return 200, {**self._day(day, entry), "transcript": entry.transcript, "told": told}

    def name_stay(self, req: Request, m: re.Match[str]) -> Reply:
        """The user names a spot the phone stayed at (location_feed.name_stay):
        their own words, so it's written without a confirm card."""
        data = self._json(req)
        day = self._past_day(data.get("date"))
        raw = (data.get("lat"), data.get("lon"))
        if not all(isinstance(x, int | float) and not isinstance(x, bool) for x in raw):
            raise ApiError(400, "bad_coords", "'lat' and 'lon' must be numbers.")
        lat, lon = float(raw[0]), float(raw[1])  # type: ignore[arg-type]
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ApiError(400, "bad_coords", "Those coordinates aren't on Earth.")
        v = self._vault()
        try:
            place_id, named = location_feed.name_stay(
                v,
                PlaceIndex(v.read_places()),
                day,
                lat,
                lon,
                str(data.get("name") or ""),
                str(data.get("kind") or "other"),
            )
        except location_feed.StayNameError as exc:
            raise ApiError(409, "cant_name", str(exc)) from exc
        message = f"Saved. {named} stay{'s' * (named != 1)} there now carry the name."
        return 200, {"id": place_id, "named": named, "message": message}

    def unnamed_spots(self, req: Request, m: re.Match[str]) -> Reply:
        """Spots the phone kept stopping at with no name, for the "Where is
        this?" card (location_feed.unnamed_spots)."""
        return 200, {"spots": location_feed.spots_to_ask(self._vault(), self._today())}

    def day_card(self, req: Request, m: re.Match[str]) -> Reply:
        """A day's stays at no known place with their guesses, for the one-tap
        "name your places" card (spot_guess). `?date=` for one day, else the
        latest recent day with any. Built from the map cache alone; spots not
        looked up yet are looked up in the background (`looking`), so the app
        can ask again in a while."""
        v, today = self._vault(), self._today()
        if req.arg("date"):
            day = self._past_day(req.arg("date"))
            card: dict[str, Any] | None = spot_guess.day_guesses(
                v, day, spot_guess.Lookups(v, today, budget=0)
            )
        else:
            day, card = None, spot_guess.next_day(v, today)
        if card and card["looking"]:
            self._look_up_spots(day or date.fromisoformat(card["date"]))
        return 200, {"card": card if card and card["rows"] else None}

    def _look_up_spots(self, day: date) -> None:
        """One background lookup run at a time."""
        if not _LOOKING.acquire(blocking=False):
            return
        v, today = self._vault(), self._today()

        def run() -> None:
            try:
                spot_guess.warm(v, today, only=day)
            except Exception:
                logger.exception("looking up spots on the map failed")
            finally:
                _LOOKING.release()

        self._spawn(run)

    def save_day_card(self, req: Request, m: re.Match[str]) -> Reply:
        """The day's card confirmed: the user's own taps on each name and kind,
        so the places are written at once (as Name it does)."""
        data = self._json(req)
        day = self._past_day(data.get("date"))

        def spots(key: str) -> list[dict[str, Any]]:
            items = data.get(key) or []
            if not isinstance(items, list) or len(items) > 40:
                raise ApiError(400, "bad_items", f"'{key}' must be a list.")
            out = []
            for item in items:
                if not isinstance(item, dict):
                    raise ApiError(400, "bad_items", f"Each of '{key}' must be an object.")
                for k in ("lat", "lon"):
                    x = item.get(k)
                    if not isinstance(x, int | float) or isinstance(x, bool):
                        raise ApiError(400, "bad_coords", "'lat' and 'lon' must be numbers.")
                also = item.get("also") or []
                if not isinstance(also, list) or not all(
                    isinstance(p, list)
                    and len(p) == 2
                    and all(isinstance(x, int | float) and not isinstance(x, bool) for x in p)
                    for p in also
                ):
                    raise ApiError(400, "bad_coords", "'also' must be [lat, lon] pairs.")
                out.append(item)
            return out

        message = spot_guess.save_day(
            self._vault(), day, spots("named"), spots("skip"), self._today()
        )
        return 200, {"message": message}

    def skip_spot(self, req: Request, m: re.Match[str]) -> Reply:
        """Stop asking about a spot: the user's own tap, written at once."""
        data = self._json(req)
        raw = (data.get("lat"), data.get("lon"))
        if not all(isinstance(x, int | float) and not isinstance(x, bool) for x in raw):
            raise ApiError(400, "bad_coords", "'lat' and 'lon' must be numbers.")
        lat, lon = float(raw[0]), float(raw[1])  # type: ignore[arg-type]
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ApiError(400, "bad_coords", "Those coordinates aren't on Earth.")
        location_feed.skip_spot(self._vault(), lat, lon, self._today())
        return 200, {"message": "Won't ask about that spot again."}

    def move_note(self, req: Request, m: re.Match[str]) -> Reply:
        """Move one note to the day it was about (journal_move.py). The user's own
        tap on a named note and day, so it's written without a confirm card."""
        source = _date(m.group(1))
        data = self._json(req)
        index = data.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            raise ApiError(400, "bad_index", "Say which note to move ('index').")
        heading = data.get("heading")
        if heading is not None and not isinstance(heading, str):
            raise ApiError(400, "bad_heading", "'heading' is the note's HH:MM.")
        target = self._past_day(data.get("to"))
        v = self._vault()
        try:
            message = journal_move.move_note(v, source, index, heading, target)
        except journal_move.MoveError as exc:
            raise ApiError(409, "cant_move", str(exc)) from exc
        return 200, {"message": message, "from": source.isoformat(), "to": target.isoformat()}

    def log(self, req: Request, m: re.Match[str]) -> Reply:
        data = self._json(req)
        text = _text_field(data, "text")
        day = self._past_day(data["date"]) if data.get("date") else None
        key = key_for(req.headers.get("idempotency-key"), "log", text.encode(), str(day))
        note = {"text": text, "date": day.isoformat() if day else None}
        return self._submit(key, "log", lambda: self._log(text, day), note)

    def voice(self, req: Request, m: re.Match[str]) -> Reply:
        if not req.body:
            raise ApiError(400, "empty", "No audio in the request.")
        day = self._past_day(req.arg("date")) if req.arg("date") else None
        key = key_for(req.headers.get("idempotency-key"), "voice", req.body, str(day))
        audio, kind = req.body, req.headers.get("content-type", "")
        note = {"content_type": kind, "date": day.isoformat() if day else None}
        return self._submit(key, "voice", lambda: self._voice(audio, kind, day), note, audio)

    def _past_day(self, raw: Any) -> date:
        """A day to log to, checked before the note is accepted, not after."""
        day = _date(raw)
        if day > daily.logical_day(self._now()):
            raise ApiError(400, "bad_date", "Can't log a day that hasn't happened yet.")
        return day

    def _submit(
        self,
        key: str,
        kind: str,
        work: Callable[[], Reply],
        note: dict[str, Any],
        audio: bytes | None = None,
    ) -> Reply:
        """Accept the note now and log it in the background (see jobs.py). A note
        sent again gets its existing job back instead of being logged twice."""
        job, new = self.jobs.submit(key, kind, _guarded(work), note, audio)
        if not new:
            logger.info("note sent again; answered with its existing job")
        return 202, {"job": job.id, "status": job.status, "repeated": not new}

    def resume(self) -> None:
        """On start: know the spooled jobs again and log the notes a restart
        interrupted, once each, under their old job ids (see jobs.py)."""
        spool = self._vault().spool()
        for job in self.jobs.load():
            note = job.note or {}
            try:
                day = date.fromisoformat(note["date"]) if note.get("date") else None
            except (TypeError, ValueError):
                day = None
            if job.kind == "log" and isinstance(note.get("text"), str):
                text = note["text"]
                self.jobs.resume(job, _guarded(partial(self._log, text, day)))
                continue
            audio = spool.read_audio(job.id) if job.kind == "voice" else None
            if audio is None:
                self.jobs.fail(
                    job,
                    (500, {"error": "lost", "message": "This note was lost in a restart."}),
                )
                continue
            kind = str(note.get("content_type") or "")
            self.jobs.resume(job, _guarded(partial(self._voice, audio, kind, day)))

    def job(self, req: Request, m: re.Match[str]) -> Reply:
        job = self.jobs.get(m.group(1))
        if job is None:
            raise ApiError(
                404, "unknown_job", "That note isn't known here (jobs are kept for a day)."
            )
        return 200, job.view()

    def job_list(self, req: Request, m: re.Match[str]) -> Reply:
        return 200, {"jobs": [j.view() for j in self.jobs.recent()]}

    # -- lock-screen notifications (push.py) -----------------------------------

    def push_status(self, req: Request, m: re.Match[str]) -> Reply:
        return 200, {
            "configured": push.configured(),
            "publicKey": push.public_key(),
            "devices": len(push.devices(self._vault())),
        }

    def push_subscribe(self, req: Request, m: re.Match[str]) -> Reply:
        if not push.configured():
            raise ApiError(409, "not_configured", "Notifications aren't set up on the server.")
        data = self._json(req)
        try:
            count = push.add(self._vault(), data.get("subscription") or {}, self._today())
        except ValueError:
            raise ApiError(400, "bad_subscription", "That isn't a push subscription.") from None
        return 200, {"ok": True, "devices": count}

    def push_test(self, req: Request, m: re.Match[str]) -> Reply:
        sent = push.send(self._vault(), "daylog", "Notifications are on. The brief comes at 7.")
        return 200, {"ok": sent > 0, "sent": sent}

    def _voice(self, audio: bytes, content_type: str, day: date | None) -> Reply:
        kind = content_type.split(";")[0].strip().lower()
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                audio_path = Path(tmp_dir) / f"voice{_VOICE_SUFFIX.get(kind, '.webm')}"
                audio_path.write_bytes(audio)
                transcript = transcribe.transcribe(
                    audio_path, primer=vocab.primer_for(self._vault())
                )
        except Exception:
            logger.exception("failed to transcribe a web voice note")
            raise ApiError(
                500, "transcribe_failed", "Couldn't transcribe that. Nothing was saved."
            ) from None
        if not transcript:
            raise ApiError(422, "no_speech", "Couldn't make out any speech in that.")
        status, body = self._log(transcript, day)
        body["transcript"] = transcript
        return status, body

    def _log(self, text: str, day: date | None) -> Reply:
        now = self._now()
        today = daily.logical_day(now)
        if day is not None and day > today:
            raise ApiError(400, "bad_date", "Can't log a day that hasn't happened yet.")
        v = self._vault()
        try:
            result = journal_service.log(v, text, day or today, now, backdated=day is not None)
        except Exception:
            logger.exception("failed to process a web entry")
            return 500, {
                "error": "log_failed",
                "message": "Something went wrong logging that, so nothing was saved.",
                "text": text,
            }
        cards = self._log_cards(result)
        cards += self._rank_prompts(v, result.facts)
        # A new region is researched only if asked: it costs ~$1–2.
        if result.location_changed and research_flow.plan_arrive(v) is not None:
            card = self._research_job_card({"job": "explore"})
            if card is not None:
                cards.append(card)
        if result.place_mentions:
            self._spawn(lambda: self._mentions_in_background([result.date]))
        # A stay the phone already saw that this note now explains: "Save where X is?"
        try:
            visits = location_feed.read_days(v, result.date, result.date)
            cards += self.visit_cards(visits)
        except Exception:
            logger.exception("visit cards after a note failed")
        if not result.saved:
            return 500, {
                "error": "commit_failed",
                "message": f"Wrote {result.date.isoformat()} to the vault, but the git commit "
                "failed — it's on disk, just not committed yet.",
                "cards": self._cards(cards),
            }
        return 200, {
            "date": result.date.isoformat(),
            "summary": result.summary,
            "notes": result.notes,
            "cards": self._cards(cards),
        }

    def reconcile(self, req: Request, m: re.Match[str]) -> Reply:
        data = self._json(req)
        day = _date(data["date"]) if data.get("date") else self._today()
        v = self._vault()
        try:
            message = daily.run_reconcile(v, day, force=True)
        finally:
            llm.flush(v)
        return 200, {"message": message}

    # -- cards made by a note -----------------------------------------------------------

    def _log_cards(self, result: journal_service.LogResult) -> list[Card]:
        cards = [self._slip_card(s) for s in result.slips]
        cards += [self._change_card(c) for c in result.changes]
        cards += [self._correction_card(c) for c in result.corrections]
        cards += [
            card
            for g in result.guesses
            if (card := self._fix_card(result.graph, result.date, g)) is not None
        ]
        cards += [self._add_card(result.graph, p) for p in result.new_disciplines]
        return cards

    def _slip_card(self, slip: Any) -> Card:
        def apply(answer: str) -> Outcome:
            if answer == "cancel":
                return Outcome(f"Cancelled — '{slip.title}' deadline unchanged.")
            try:
                journal_service.confirm_slip(self._vault(), slip, self._today())
            except VaultError:
                logger.exception("goals commit failed confirming slip for %s", slip.goal_id)
                return Outcome(f"Saving failed for '{slip.title}' — check the logs.", ok=False)
            return Outcome(f"Confirmed — '{slip.title}' deadline moved to {slip.new_date}.")

        return self.cards.add("goal_slip", journal_service.slip_question(slip), apply)

    def _change_card(self, change: Any) -> Card:
        def apply(answer: str) -> Outcome:
            if answer == "cancel":
                return Outcome(f"Cancelled — '{change.place}' left unchanged.")
            try:
                journal_service.confirm_change(self._vault(), change, self._today())
            except VaultError:
                logger.exception("itinerary commit failed confirming change for %s", change.id)
                return Outcome(f"Saving failed for '{change.place}' — check the logs.", ok=False)
            return Outcome(f"Confirmed — '{change.place}' set to {change.new_date}.")

        return self.cards.add("itinerary", journal_service.change_question(change), apply)

    def _correction_card(self, correction: journal_service.PendingCorrection) -> Card:
        def apply(answer: str) -> Outcome:
            if answer == "cancel":
                return Outcome(f"Cancelled — '{correction.description}' left unchanged.")
            try:
                journal_service.confirm_correction(self._vault(), correction)
            except CorrectionConflictError:
                return Outcome(
                    f"'{correction.description}' no longer matches that entry — it may have "
                    "already changed. Nothing was removed.",
                    ok=False,
                )
            except VaultError:
                logger.exception("correction commit failed for %s", correction.entry_date)
                return Outcome("Saving failed — check the logs.", ok=False)
            return Outcome(
                f"Removed '{correction.description}' from {correction.entry_date.isoformat()}."
            )

        return self.cards.add("correction", journal_service.correction_question(correction), apply)

    def _fix_card(self, graph: Graph, entry_date: date, guess: disciplines.Guess) -> Card | None:
        others = [o for o in guess.options if o != guess.chosen]
        if not others:
            return None
        fix = disciplines.Fix(entry_date, guess.index, guess.said)

        def apply(answer: str) -> Outcome:
            if answer == "cancel":
                return Outcome(f"Kept {graph.name(guess.chosen)}.")
            try:
                fixed = disciplines.apply_fix(self._vault(), fix, answer)
            except VaultError:
                logger.exception("discipline fix commit failed")
                return Outcome("The fix didn't save — check the logs.", ok=False)
            if not fixed:
                return Outcome("That entry changed since — nothing was edited.", ok=False)
            return Outcome(f"Fixed — logged as {graph.name(answer)}.")

        return self.cards.add(
            "discipline_fix",
            f"Not {graph.name(guess.chosen)}? Tap what it was.",
            apply,
            actions=[action(o, graph.name(o)) for o in others]
            + [action("cancel", f"Keep {graph.name(guess.chosen)}")],
        )

    def _add_card(self, graph: Graph, proposal: disciplines.Proposal) -> Card:
        under = ", ".join(graph.name(p) for p in proposal.parents if p in graph) or "the top level"

        def apply(answer: str) -> Outcome:
            if answer == "cancel":
                return Outcome(
                    f"Left {proposal.name} out of the disciplines; the day still logs it."
                )
            try:
                added = disciplines.add_discipline(self._vault(), proposal, answer)
            except VaultError:
                logger.exception("disciplines commit failed")
                return Outcome("Adding it didn't save — check the logs.", ok=False)
            if not added:
                return Outcome(f"{proposal.name} is already a discipline.")
            return Outcome(f"Added {proposal.name} to the disciplines.")

        return self.cards.add(
            "discipline_add",
            f"New discipline: {proposal.name}, under {under}. Add it?",
            apply,
            actions=[
                action("active", "Add (pursuing)", "primary"),
                action("want", "Add (want)"),
                action("cancel", "No"),
            ],
        )

    # -- research cards --------------------------------------------------------------

    def _place_cards(
        self, findings: research.Findings, days: list[date], bulk: bool = False
    ) -> list[Card]:
        if not findings.new_places:
            return []
        v = self._vault()
        index = PlaceIndex(v.read_places())
        batch = research_flow.new_batch(findings, days)
        if bulk and len(findings.new_places) > 3:

            def apply_bulk(answer: str) -> Outcome:
                if answer == "skipall":
                    return Outcome("Skipped all.")
                if answer == "review":
                    return Outcome("One by one:", cards=self._each_place(batch))
                return self._add_places(batch, list(range(len(batch["proposals"]))))

            return [
                self.cards.add(
                    "place",
                    f"{len(findings.new_places)} new places found",
                    apply_bulk,
                    detail="\n".join(research_flow.bulk_lines(index, findings)),
                    actions=[
                        action("addall", "Add all", "primary"),
                        action("review", "Review each"),
                        action("skipall", "Skip all"),
                    ],
                )
            ]
        return self._each_place(batch)

    def _each_place(self, batch: dict[str, Any]) -> list[Card]:
        index = PlaceIndex(self._vault().read_places())
        cards = []
        for i, proposal in enumerate(batch["proposals"]):
            title, _, detail = research_flow.card_text(index, batch, i).partition("\n")

            def apply(answer: str, i: int = i, name: str = str(proposal.get("name"))) -> Outcome:
                if answer == "skip":
                    return Outcome(f"Skipped {name}.")
                return self._add_places(batch, [i], rank=True)

            cards.append(
                self.cards.add(
                    "place",
                    title.removeprefix("📍 "),
                    apply,
                    detail=detail.strip(),
                    actions=[action("add", "Add", "primary"), action("skip", "Skip")],
                )
            )
        return cards

    def _add_places(self, batch: dict[str, Any], indexes: list[int], rank: bool = False) -> Outcome:
        """Add the chosen proposals; with `rank`, offer to rank a rankable one right away
        (a new restaurant from a note is otherwise never asked about)."""
        v = self._vault()
        try:
            new_ids = research_flow.add_proposals(v, batch, indexes)
        except VaultError:
            logger.exception("adding places failed")
            return Outcome("Saving failed — nothing was added.", ok=False)
        index = PlaceIndex(v.read_places())
        cards = []
        if rank:
            ranked = v.read_yaml(rankings.RANKINGS_FILE, {})
            for pid in new_ids:
                node = index.get(pid)
                category = rankings.category_for(node.get("kind")) if node else None
                if node and category and pid not in rankings.ranked(ranked, category):
                    cards.append(self._rank_card(pid, category, str(node.get("name", pid))))
        return Outcome(
            f"Added: {', '.join(index.path_name(p) for p in new_ids) or 'already added'}",
            cards=cards,
        )

    def _mentions_in_background(self, days: list[date]) -> None:
        v = self._vault()
        _, findings = research_flow.lookup_mentions(v, days)
        if findings is not None and self._place_cards(findings, days):
            # The app may be closed by now: one notification for the batch.
            n = len(findings.new_places)
            body = f"{n} new place{'s' * (n != 1)} from your note. Add or skip."
            push.send(v, "Places to confirm", body, "/#/home")

    # -- where a noted place is, learned from a visit (location_feed.py) ---------

    def visit_cards(
        self, by_day: Mapping[date, list[dict[str, Any]]], notify: bool = False
    ) -> list[Card]:
        """A "Save where X is?" card for each unnamed stay that lines up with a
        place the notes name and the tree has no coordinates for. Only when it's
        unambiguous: one stay for that place that day. Each (place, day) once."""
        v = self._vault()
        nodes = v.read_places()
        index = PlaceIndex(nodes)
        names = {str(n["id"]): str(n.get("name") or n["id"]) for n in nodes if n.get("id")}
        cards: list[Card] = []
        for day, visits in by_day.items():
            entry = v.read_journal_entry(day)
            candidates = timeline.note_places(entry.frontmatter if entry else None, names)
            matches: dict[str, list[dict[str, Any]]] = {}
            for visit in visits:
                a, b = health.wall(visit.get("start")), health.wall(visit.get("end"))
                if visit.get("place") or not a or not b:
                    continue
                s, e = measures.clock_hours(a, day), measures.clock_hours(b, day)
                guess = timeline.best_note_place(s, e, candidates)
                if guess and guess[1]:
                    matches.setdefault(guess[1], []).append(visit)
            for pid, found in matches.items():
                node = index.get(pid)
                if (
                    len(found) != 1
                    or node is None
                    or isinstance(node.get("lat"), int | float)
                    or (pid, day) in self._offered_spots
                ):
                    continue
                self._offered_spots.add((pid, day))
                cards.append(self._spot_card(pid, names[pid], found[0], day))
        if cards and notify:
            n = len(cards)
            push.send(
                v,
                "Where were you?",
                f"{n} place{'s' * (n != 1)} from your notes to save on the map.",
                "/#/home",
            )
        return cards

    def _spot_card(self, place_id: str, name: str, visit: dict[str, Any], day: date) -> Card:
        lat, lon = float(visit["lat"]), float(visit["lon"])
        when = f"{str(visit.get('start'))[11:16]}–{str(visit.get('end'))[11:16]}"

        def apply(answer: str) -> Outcome:
            if answer == "skip":
                return Outcome(f"Left {name} without a location.")
            v = self._vault()
            files = v.read_place_files()
            for stem, file_nodes in files.items():
                for node in file_nodes:
                    if node.get("id") == place_id:
                        node["lat"], node["lon"] = round(lat, 4), round(lon, 4)
                        if node.get("confidence") in (None, "inferred"):
                            node["confidence"] = "approximate"
                        v.write_place_files(
                            files, {stem}, f"places: where {name} is (from a visit)"
                        )
                        location_feed.name_visits(v, day, place_id, name, lat, lon)
                        return Outcome(f"Saved where {name} is. Visits there will be named.")
            return Outcome(f"{name} is no longer in the places tree.", ok=False)

        return self.cards.add(
            "place",
            f"Save where {name} is?",
            apply,
            detail=f"Your phone was at one spot {when} on {day.isoformat()}, "
            f"when your note says you were at {name}.",
            actions=[action("save", "Save location", "primary"), action("skip", "Skip")],
        )

    def _research_job_card(self, job: dict[str, Any]) -> Card | None:
        kind = job.get("job")
        name = str(job.get("place") or "")
        if kind == "explore":
            title = "Research what's around here? (API budget, a minute or two)"
        elif kind == "dossier" and name:
            title = f"Research {name} now? (API budget, a minute or two)"
        elif kind == "rank" and name:
            return self._rank_card_for(name)
        else:
            return None

        def apply(answer: str) -> Outcome:
            if answer == "cancel":
                return Outcome("Left it.")
            if kind == "explore":
                return self._explore()
            return self._dossier(name)

        return self.cards.add("research", title, apply)

    def _explore(self) -> Outcome:
        v = self._vault()
        job = research_flow.plan_arrive(v, force=True)
        if job is None:
            return Outcome("Monthly research budget reached.", ok=False)
        findings = research_flow.run_job(v, job)
        text = f"Around {job.where}: {len(findings.new_places)} places found."
        if findings.summary:
            text += f"\n\n{findings.summary}"
        return Outcome(text, cards=self._place_cards(findings, [], bulk=True))

    def _dossier(self, query: str) -> Outcome:
        v = self._vault()
        if not llm.can_spend(v, research_flow.RUN_ESTIMATE_USD):
            return Outcome("Monthly research budget reached.", ok=False)
        place_id, name = research_flow.place_target(v, query)
        path, text = research_flow.dossier_now(v, place_id, name)
        return Outcome(f"{text}\n\n(saved to {path})")

    # -- ripple proposals ---------------------------------------------------------------

    def _sync_proposals(self, v: Vault) -> None:
        """One ripple card per pending proposal file; drop cards answered elsewhere."""
        pending = set(ripple_flow.pending(v))
        for key in self.cards.card_keys():
            if key.startswith("proposal:") and key.removeprefix("proposal:") not in pending:
                self.cards.drop_key(key)
        have = self.cards.card_keys()
        for path in sorted(pending):
            if f"proposal:{path}" not in have:
                self._ripple_card(v, path)

    def _ripple_card(self, v: Vault, path: str) -> Card | None:
        data = v.read_yaml(path, None)
        if isinstance(data, dict) and data.get("places"):
            return self._places_proposal_card(v, path, data)
        opened = ripple_flow.open_card(v, path)
        if opened is None:
            return None
        text, changes, has_plan = opened
        title, _, detail = text.partition("\n")

        def apply(answer: str) -> Outcome:
            v = self._vault()
            if answer == "skip":
                ripple_flow.mark(v, path, "skipped", [])
                return Outcome("Left everything as is.")
            if answer == "each":
                each, has_draft = ripple_flow.review_each(v, path)
                follow = [self._proposal_card(c) for c in each]
                if has_draft:
                    follow.append(self._adopt_card(path))
                return Outcome("One at a time:", cards=follow)
            return Outcome(ripple_flow.apply_proposal(v, path))

        return self.cards.add(
            "ripple",
            title.removeprefix("⚡ "),
            apply,
            detail=detail.strip(),
            actions=[
                action("all", ripple_flow.apply_label(len(changes), has_plan), "primary"),
                action("each", "One by one"),
                action("skip", "Skip"),
            ],
            key=f"proposal:{path}",
        )

    def _places_proposal_card(self, v: Vault, path: str, data: dict[str, Any]) -> Card | None:
        """New places a research routine proposes (a region's surf spots on arrival,
        or before a leg): one card, Add all / Review each / Skip. Nothing joins the
        tree without the tap."""
        index = PlaceIndex(v.read_places())
        findings = research._parse({"new_places": data["places"]}, index)
        if not findings.new_places:
            ripple_flow.mark(v, path, "reviewed", ["nothing usable in it"])
            return None
        batch = research_flow.new_batch(findings, [])
        n = len(findings.new_places)
        title = str(data.get("decision") or f"{n} new places proposed")
        lines = research_flow.bulk_lines(index, findings)
        summary = "\n".join(str(x) for x in data.get("summary") or [])

        def apply(answer: str) -> Outcome:
            v = self._vault()
            if answer == "skip":
                ripple_flow.mark(v, path, "skipped", [])
                return Outcome("Skipped them.")
            if answer == "each":
                ripple_flow.mark(v, path, "reviewed", ["reviewed one by one"])
                return Outcome("One at a time:", cards=self._each_place(batch))
            try:
                new_ids = research_flow.add_proposals(v, batch, list(range(n)))
            except VaultError:
                logger.exception("adding proposed places failed")
                return Outcome("Saving failed — nothing was added.", ok=False)
            ripple_flow.mark(v, path, "applied", [f"added {len(new_ids)}"])
            return Outcome(f"Added {len(new_ids)} places.")

        return self.cards.add(
            "place",
            title,
            apply,
            detail="\n".join([*([summary] if summary else []), *lines]),
            actions=[
                action("all", f"Add all {n}", "primary"),
                action("each", "Review each"),
                action("skip", "Skip"),
            ],
            key=f"proposal:{path}",
        )

    def _adopt_card(self, path: str) -> Card:
        def apply(answer: str) -> Outcome:
            if answer == "cancel":
                return Outcome("Kept the current plan.")
            plan = ripple_flow.adopt(self._vault(), path, self._today().isoformat())
            return Outcome(f"Current plan is now {plan}." if plan else "No draft found.")

        return self.cards.add(
            "ripple",
            "And the revised plan?",
            apply,
            actions=[action("adopt", "Use it", "primary"), action("cancel", "Keep mine")],
        )

    def _proposal_card(self, proposal: dict[str, Any]) -> Card:
        summary = str(proposal.get("summary") or "Change")
        link = str(proposal.get("link") or "")

        def apply(answer: str) -> Outcome:
            if answer == "cancel":
                return Outcome(f"Left as is: {summary}")
            try:
                outcome = chat_flow.apply_edit(self._vault(), proposal, self._today())
            except edits.EditError as exc:
                return Outcome(f"Couldn't apply that: {exc}", ok=False)
            except VaultError:
                logger.exception("applying a chat proposal failed")
                return Outcome("Saving failed — check the logs.", ok=False)
            done = f"Done: {outcome or summary}"
            if link and proposal.get("action") != "delete":
                done += f" · {link}"
            return Outcome(done)

        detail = str(proposal.get("detail") or "")
        if link:
            detail = detail.replace(f"Link: {urlsplit(link).path or '/'}", f"Link: {link}", 1)
        return self.cards.add("chat_proposal", summary, apply, detail=detail)

    def waiting_decisions(self, v: Vault) -> int:
        """Card every pending proposal now; how many are waiting."""
        self._sync_proposals(v)
        return sum(1 for k in self.cards.card_keys() if k.startswith("proposal:"))

    def open_cards(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        self._sync_proposals(v)
        self._sync_bookings(v)
        return 200, {"cards": self._cards(self.cards.open())}

    # -- bookings from a booking page (booking.py) ------------------------------------

    def _sync_bookings(self, v: Vault) -> None:
        """One Accept/Decline card per pending booking; it lives in the vault, so
        a restart or the 24-hour card expiry only re-cards it."""
        waiting = {str(b["id"]): b for b in booking.pending(v)}
        for key in self.cards.card_keys():
            if key.startswith("booking:") and key.removeprefix("booking:") not in waiting:
                self.cards.drop_key(key)
        have = self.cards.card_keys()
        for booking_id, b in waiting.items():
            if f"booking:{booking_id}" not in have:
                self._booking_card(b)

    def _booking_card(self, b: dict[str, Any]) -> Card:
        booking_id, name = str(b["id"]), str(b["name"])

        def apply(answer: str) -> Outcome:
            done = booking.answer(self._vault(), booking_id, answer == "accept", self._today())
            if done is None:
                return Outcome("That booking was already answered.", ok=False)
            if answer == "accept":
                return Outcome(f"On your calendar: {name}, {booking.when(done)}. Let them know.")
            return Outcome(f"Declined. The slot is open again; let {name} know.")

        return self.cards.add(
            "booking",
            f"{name} booked {booking.when(b)}",
            apply,
            detail=booking.card_detail(b),
            actions=[action("accept", "Accept", "primary"), action("decline", "Decline")],
            key=f"booking:{booking_id}",
        )

    # -- the Booking screen (You tab): the pages and what's been booked ---------------

    def booking_list(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        themes = [
            {"id": k, "label": t["label"], "accent": t["light"]["accent"], "bg": t["light"]["bg"]}
            for k, t in booking.THEMES.items()
        ]
        return 200, {
            "base": book_base(req),
            "pages": booking.overview(v, self._now()),
            "themes": themes,
        }

    def booking_get(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        own = booking.raw(v, m.group(1))
        if own is None:
            raise ApiError(404, "not_found", "No such booking page.")
        resolved = booking.resolve(v, m.group(1)) or {}
        inherited = {k: val for k, val in resolved.items() if k not in own}
        return 200, {
            "slug": m.group(1),
            "yaml": dump_yaml_text(own),
            "inherited": dump_yaml_text(inherited) if inherited else "",
        }

    def _booking_call(self, call: Callable[[], str]) -> Reply:
        try:
            message = call()
        except booking.BookingError as exc:
            raise ApiError(exc.status, "booking", exc.message) from exc
        return 200, {"ok": True, "message": message}

    def booking_create(self, req: Request, m: re.Match[str]) -> Reply:
        """A new page from the app's form: a link name, and optionally the page it
        extends, the guest's name, a theme and a title. The rest is edited after."""
        data = self._json(req)
        slug = str(data.get("slug") or "").strip().lower()
        fields: dict[str, Any] = {}
        for key in ("extends", "guest", "theme", "title"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                fields[key] = value.strip()
        if data.get("once") is True:
            fields["once"] = True
        if data.get("template") is True:
            fields["template"] = True
        if "extends" not in fields:
            fields.setdefault("title", "Book a *time*")
            fields["weekly"] = {"weekdays": ["12:00", "13:00"]}
        return self._booking_call(lambda: booking.update(self._vault(), slug, fields, create=True))

    def booking_save(self, req: Request, m: re.Match[str]) -> Reply:
        """The whole page file, edited as YAML in the app."""
        text = _text_field(self._json(req), "yaml", limit=40000)
        try:
            spec = load_yaml_text(text)
        except ValueError as exc:
            raise ApiError(400, "bad_yaml", f"That isn't valid YAML: {exc}") from exc
        v = self._vault()
        if booking.raw(v, m.group(1)) is None:
            raise ApiError(404, "not_found", "No such booking page.")
        return self._booking_call(lambda: booking.save(v, m.group(1), spec))

    def booking_open(self, req: Request, m: re.Match[str]) -> Reply:
        is_open = self._json(req).get("open")
        if not isinstance(is_open, bool):
            raise ApiError(400, "missing_field", "'open' must be true or false")
        return self._booking_call(lambda: booking.set_open(self._vault(), m.group(1), is_open))

    def booking_delete(self, req: Request, m: re.Match[str]) -> Reply:
        return self._booking_call(lambda: booking.delete(self._vault(), m.group(1)))

    def booking_cancel(self, req: Request, m: re.Match[str]) -> Reply:
        done = booking.cancel(self._vault(), m.group(1), self._today())
        if done is None:
            raise ApiError(409, "booking", "That booking isn't pending or accepted any more.")
        return 200, {
            "ok": True,
            "message": f"Cancelled {done['name']}, {booking.when(done)}. Let them know.",
        }

    def answer_card(self, req: Request, m: re.Match[str]) -> Reply:
        answer = self._json(req).get("action")
        if not isinstance(answer, str) or not answer:
            raise ApiError(400, "missing_field", "'action' is required")
        try:
            outcome = self.cards.answer(m.group(1), answer)
        except UnknownAction as exc:
            raise ApiError(400, "bad_action", "That card has no such action.") from exc
        if outcome is None:
            raise ApiError(410, "expired", "This card expired or was already answered.")
        return 200, {
            "ok": outcome.ok,
            "message": outcome.message,
            "cards": self._cards(outcome.cards),
        }

    # -- chat -----------------------------------------------------------------------------

    def chat_history(self, req: Request, m: re.Match[str]) -> Reply:
        return 200, {"messages": self.chat.messages()}

    def chat_send(self, req: Request, m: re.Match[str]) -> Reply:
        text = _text_field(self._json(req), "text", limit=8000)
        return 200, self.ask(text, book_base(req))

    def ask(self, text: str, links: str) -> dict[str, Any]:
        """One chat turn, shared by the web chat and the watch (webapp/watch.py):
        the reply, and anything it proposes as cards in the app. `links` is
        where booking links live (book_base)."""
        v = self._vault()
        now = self._now()
        try:
            result = chat.respond(v, self.chat.history(), text, now, allow_web=llm.can_spend(v))
        finally:
            llm.flush(v)
        self.chat.record(text, result.text, result.new_history, now)
        for p in result.proposals:
            if p.get("edit") == "booking":
                p["link"] = links + booking.link_path(str(p.get("slug")))
        cards = [self._proposal_card(p) for p in result.proposals]
        cards += [c for job in result.research_jobs if (c := self._research_job_card(job))]
        return {
            "reply": result.text,
            "cards": self._cards(cards),
            "cost": round(result.cost, 4),
        }

    def chat_reset(self, req: Request, m: re.Match[str]) -> Reply:
        self.chat.reset()
        return 200, {"ok": True}

    # -- daily tools ------------------------------------------------------------------------

    def brief(self, req: Request, m: re.Match[str]) -> Reply:
        last = services.last_brief(self._vault())
        if last is None:
            return 200, {"date": None, "text": None}
        return 200, {"date": last.date.isoformat(), "text": last.text}

    def make_brief(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        today = self._today()
        try:
            text = services.build_brief(v, today)
        finally:
            llm.flush(v)
        self.chat.remember("The app built the morning brief", text)
        return 200, {"date": today.isoformat(), "text": text}

    def surf(self, req: Request, m: re.Match[str]) -> Reply:
        spots = services.surf_data(self._vault())
        empty = (
            None
            if spots
            else "No surf forecast for here (no coast nearby, or the model had no data)."
        )
        return 200, {"spots": spots, "message": empty}

    def fly(self, req: Request, m: re.Match[str]) -> Reply:
        sites = services.fly_data(self._vault())
        empty = None if sites else "No launch sites with a profile around here yet."
        return 200, {"sites": sites, "message": empty}

    def upcoming(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        return 200, {
            "items": services.upcoming_items(
                disciplines.live_goals(v), v.read_itinerary(), self._today()
            )
        }

    def status(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        return 200, {"text": services.format_status(disciplines.live_goals(v), v.read_itinerary())}

    def usage(self, req: Request, m: re.Match[str]) -> Reply:
        return 200, llm.usage_data(self._vault())

    def site(self, req: Request, m: re.Match[str]) -> Reply:
        if not analytics.configured():
            return 200, {"text": None, "message": "not configured"}
        days = _int(req.arg("days"), 7, high=365)
        try:
            data = analytics.fetch_report_data(days)
            return 200, {"text": analytics.format_report(data), "data": data}
        except analytics.AnalyticsError as exc:
            logger.warning("site report failed: %s", exc)
            raise ApiError(502, "upstream", "Couldn't reach PostHog.") from exc

    # -- planning -----------------------------------------------------------------------------

    @staticmethod
    def _options(plan: Any) -> list[dict[str, Any]]:
        if plan is None:
            return []
        return [
            {
                "index": i,
                "title": f"{chr(65 + i)}. {o.get('label')}",
                "summary": o.get("summary", ""),
            }
            for i, o in enumerate(plan.options)
        ]

    def plan(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        docs = v.list_docs("plans")
        if not docs:
            return 200, {"date": None, "text": None, "options": []}
        path = docs[-1]
        return 200, {
            "date": path.rsplit("/", 1)[-1][:10],
            "text": v.read_text(path),
            "options": self._options(plan_flow.recent_plan(path)),
            # The weekly job's plan leaves its 'Which option?' card open.
            "cards": self._cards([c for c in self.cards.open() if c.kind == "plan"]),
        }

    def make_plan(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        self._budget(v, plan_flow.PLAN_ESTIMATE_USD)
        now = self._now()
        plan, text, path = plan_flow.generate(v, now)
        if not plan.options:
            return 200, {
                "date": now.date().isoformat(),
                "text": plan.situation,
                "options": [],
                "cards": [],
            }
        self.chat.remember("The app made a travel plan", text)
        card = self.plan_card(plan, path)
        return 200, {
            "date": now.date().isoformat(),
            "text": text,
            "options": self._options(plan),
            "cards": self._cards([card]),
        }

    def plan_card(self, plan: Any, path: str) -> Card:
        """The 'Which option?' card for a saved plan (also made by the weekly job)."""

        def apply(answer: str) -> Outcome:
            if answer == "hold":
                return Outcome("Held. Tell the assistant what to change and it'll rework it.")
            try:
                label, applied = plan_flow.choose(
                    self._vault(), plan, path, int(answer), self._today()
                )
            except VaultError:
                logger.exception("applying plan failed")
                return Outcome("Saving failed — check the logs.", ok=False)
            return Outcome(f"Going with {label}. Planned:\n" + "\n".join(f"- {a}" for a in applied))

        return self.cards.add(
            "plan",
            "Which option?",
            apply,
            actions=[
                action(
                    str(i),
                    f"Go with {chr(65 + i)}: {str(o.get('label'))[:30]}",
                    "primary" if i == plan.recommended else None,
                )
                for i, o in enumerate(plan.options)
            ]
            + [action("hold", "Not yet — I'll adjust in chat")],
        )

    def ripple(self, req: Request, m: re.Match[str]) -> Reply:
        decision = _text_field(self._json(req), "decision", limit=2000)
        v = self._vault()
        self._budget(v, ripple_flow.RIPPLE_ESTIMATE_USD)
        path, analysis = ripple_flow.trace(v, self._now(), decision)
        text = analysis.replace("**", "")
        self.chat.remember("The app traced a decision", analysis)
        card = self._ripple_card(v, path)
        return 200, {"text": text, "cards": self._cards([card] if card else [])}

    # -- places, trail, wishlist, rankings ---------------------------------------------------

    def trail(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        today = self._today()
        arg = req.arg("days", "30")
        if arg != "all":
            arg = str(_int(arg, 30))
        dates = v.list_journal_dates()
        everything = v.read_journal_range(min(dates), today) if dates else {}
        return 200, {
            "text": services.trail_text(v, [arg], today),
            "stays": dashboard.stay_rows(v.read_location(), everything, today),
        }

    def places(self, req: Request, m: re.Match[str]) -> Reply:
        query = req.arg("q").strip()[:100]
        if not query:
            return 200, {"results": []}
        index = PlaceIndex(self._vault().read_places())
        return 200, {
            "results": [
                {
                    "id": pid,
                    "name": index.by_id[pid].get("name"),
                    "kind": index.by_id[pid].get("kind"),
                    "path": index.path_name(pid),
                }
                for pid in services.find_places(index, query)[:20]
            ]
        }

    def place(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        index = PlaceIndex(v.read_places())
        node = index.get(m.group(1))
        if node is None:
            raise ApiError(404, "not_found", "No such place.")
        children = index.descendants(node["id"])
        return 200, {
            "id": node["id"],
            "name": node.get("name"),
            "kind": node.get("kind"),
            "path": index.path_name(node["id"]),
            "description": plain(node.get("description")),
            "facts": plain(node.get("facts") or {}),
            "checklist": plain(node.get("checklist") or []),
            "my_notes": plain(node.get("my_notes") or []),
            "children": [
                {"id": c["id"], "name": c.get("name"), "kind": c.get("kind")}
                for c in children[:100]
            ],
            "card_text": services.place_card_text(v, index, node, self._today()),
        }

    def wishlist(self, req: Request, m: re.Match[str]) -> Reply:
        entries = wishlist_flow.active_entries(self._vault().read_itinerary())
        return 200, {
            "entries": [
                {
                    "id": e.get("id"),
                    "place": e.get("place"),
                    "status": e.get("status"),
                    "type": e.get("type", "soft"),
                    "date": itinerary.current_date(e),
                    "research": e.get("research", "none"),
                    "why": plain(e.get("why") or []),
                }
                for e in entries
            ]
        }

    def want(self, req: Request, m: re.Match[str]) -> Reply:
        query = _text_field(self._json(req), "place", limit=200)
        entry, created = wishlist_flow.add_wish(self._vault(), query, self._today())
        entry_id = str(entry["id"])

        def apply(answer: str) -> Outcome:
            if answer == "later":
                return Outcome("Queued — tomorrow's morning routine will research it.")
            v = self._vault()
            target = wishlist_flow.research_target(v, entry_id)
            if isinstance(target, str):
                return Outcome(target, ok=False)
            place_id, name = target
            path, text = wishlist_flow.research_entry(v, entry_id, place_id, name)
            return Outcome(f"{text}\n\n(saved to {path})")

        card = self.cards.add(
            "want",
            wishlist_flow.want_message(entry, created),
            apply,
            actions=[
                action("now", "Research now", "primary"),
                action("later", "Leave it for the morning routine"),
            ],
        )
        return 200, {"cards": self._cards([card])}

    # -- rankings: lists, the head-to-head flow, manual reorder -----------------------
    #
    # The flow is stateless: each comparison answer carries the insertion's
    # bounds ({place, category, lo, hi}) and the server checks them against the
    # list as it is now, so a restart or a second tab never loses a flow.
    # rankings.yaml is written once, when the slot is found.

    @staticmethod
    def _place_view(index: PlaceIndex, place_id: str) -> dict[str, Any]:
        node = index.get(place_id) or {}
        region = index.region_of(place_id)
        return {
            "id": place_id,
            "name": str(node.get("name", place_id)),
            "kind": node.get("kind"),
            "path": index.path_name(place_id) if node else None,
            "region": str(region.get("name")) if region and region is not node else None,
        }

    def rankings(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        current = v.read_yaml(rankings.RANKINGS_FILE, {})
        index = PlaceIndex(v.read_places())
        wanted = req.arg("category")
        categories = list(rankings.CATEGORIES)
        lists: dict[str, list[dict[str, Any]]] = {}
        counts: dict[str, int] = {}
        for cat in categories:
            order = rankings.ranked(current, cat)
            counts[cat] = len(order)
            if wanted and cat != wanted:
                continue
            lists[cat] = [
                {
                    **self._place_view(index, pid),
                    "rank": i + 1,
                    "score": rankings.score(current, cat, pid),
                }
                for i, pid in enumerate(order)
            ]
        return 200, {
            "categories": categories,
            "kinds": {cat: list(kinds) for cat, kinds in rankings.CATEGORIES.items()},
            "counts": counts,
            "lists": lists,
        }

    def _rank_target(self, data: Mapping[str, Any], index: PlaceIndex) -> tuple[str, str]:
        place_id = _text_field(data, "place", limit=200)
        node = index.get(place_id)
        if node is None:
            raise ApiError(404, "not_found", "No such place.")
        category = data.get("category") or rankings.category_for(node.get("kind"))
        if category is None:
            raise ApiError(
                400, "not_rankable", f"A {str(node.get('kind')).replace('_', ' ')} isn't ranked."
            )
        if category not in rankings.CATEGORIES:
            raise ApiError(400, "bad_category", "Unknown category.")
        return place_id, str(category)

    def _rank_step(self, v: Vault, current: Any, index: PlaceIndex, ins: Insertion) -> Reply:
        """The next comparison, or (when the slot is found) save and say where it went."""
        new = self._place_view(index, ins.place_id)
        opponent = rankings.next_opponent(current, ins)
        if opponent is not None:
            return 200, {
                "done": False,
                "state": {
                    "place": ins.place_id,
                    "category": ins.category,
                    "lo": ins.lo,
                    "hi": ins.hi,
                },
                "place": new,
                "other": self._place_view(index, opponent),
                "left": rankings.comparisons_left(ins),
            }
        rankings.finish(current, ins)
        self._save_rankings(v, current, f"rankings: {ins.category} +{ins.place_id}")
        line = rankings.describe(current, ins.category, ins.place_id)
        found = rankings.position(current, ins.category, ins.place_id)
        return 200, {
            "done": True,
            "place": new,
            "category": ins.category,
            "index": ins.lo if found is None else found,
            "line": line,
            "message": f"Ranked {new['name']}: {line}",
        }

    @staticmethod
    def _save_rankings(v: Vault, current: Any, message: str) -> None:
        try:
            v.write_yaml(rankings.RANKINGS_FILE, current, message)
        except VaultError as exc:
            logger.exception("rankings commit failed")
            raise ApiError(500, "commit_failed", "Saving the ranking failed.") from exc

    def rank_start(self, req: Request, m: re.Match[str]) -> Reply:
        data = self._json(req)
        v = self._vault()
        index = PlaceIndex(v.read_places())
        place_id, category = self._rank_target(data, index)
        if isinstance(data.get("card"), str):
            # Started from a "Rank X?" card: the card is answered.
            self.cards.discard(data["card"])
        current = v.read_yaml(rankings.RANKINGS_FILE, {})
        return self._rank_step(v, current, index, rankings.start(current, category, place_id))

    def rank_next(self, req: Request, m: re.Match[str]) -> Reply:
        data = self._json(req)
        v = self._vault()
        index = PlaceIndex(v.read_places())
        place_id, category = self._rank_target(data, index)
        answer = data.get("answer")
        if answer not in ("better", "worse", "tie"):
            raise ApiError(400, "bad_action", "'answer' must be better, worse or tie.")
        lo, hi = data.get("lo"), data.get("hi")
        if not isinstance(lo, int) or not isinstance(hi, int):
            raise ApiError(400, "bad_number", "'lo' and 'hi' must be numbers.")
        current = v.read_yaml(rankings.RANKINGS_FILE, {})
        try:
            ins = rankings.restore(current, category, place_id, lo, hi)
        except ValueError:
            raise ApiError(409, "stale", "The list changed meanwhile. Start again.") from None
        ins = (
            rankings.settle(ins)
            if answer == "tie"
            else rankings.answer(ins, new_is_better=answer == "better")
        )
        return self._rank_step(v, current, index, ins)

    def rank_move(self, req: Request, m: re.Match[str]) -> Reply:
        data = self._json(req)
        v = self._vault()
        index = PlaceIndex(v.read_places())
        place_id, category = self._rank_target({**data, "place": data.get("item")}, index)
        position = data.get("index")
        if not isinstance(position, int) or position < 0:
            raise ApiError(400, "bad_number", "'index' must be a number from 0.")
        current = v.read_yaml(rankings.RANKINGS_FILE, {})
        slot = rankings.move(current, category, place_id, position)
        self._save_rankings(v, current, f"rankings: {category} move {place_id}")
        return 200, {
            "ok": True,
            "index": slot,
            "line": rankings.describe(current, category, place_id),
        }

    def rank_remove(self, req: Request, m: re.Match[str]) -> Reply:
        data = self._json(req)
        v = self._vault()
        index = PlaceIndex(v.read_places())
        place_id, category = self._rank_target({**data, "place": data.get("item")}, index)
        current = v.read_yaml(rankings.RANKINGS_FILE, {})
        if not rankings.remove(current, category, place_id):
            raise ApiError(404, "not_found", "That place isn't ranked there.")
        self._save_rankings(v, current, f"rankings: {category} -{place_id}")
        name = self._place_view(index, place_id)["name"]
        return 200, {"ok": True, "message": f"Unranked {name}."}

    # -- "Rank X?" cards (after a note, or from chat) --

    def _rank_prompts(self, v: Vault, facts: dict[str, Any]) -> list[Card]:
        try:
            index = PlaceIndex(v.read_places())
            current = v.read_yaml(rankings.RANKINGS_FILE, {})
            todo = rankings.to_prompt(current, facts, index)
        except Exception:
            logger.exception("ranking prompt failed")
            return []
        return [
            self._rank_card(pid, cat, self._place_view(index, pid)["name"]) for pid, cat in todo
        ]

    def _rank_card_for(self, place_id: str) -> Card | None:
        index = PlaceIndex(self._vault().read_places())
        node = index.get(place_id)
        category = rankings.category_for(node.get("kind")) if node else None
        if node is None or category is None:
            return None
        return self._rank_card(place_id, category, str(node.get("name", place_id)))

    def _rank_card(self, place_id: str, category: str, name: str) -> Card:
        """Rank it / Skip; the app turns "Rank it" into the head-to-head flow
        (POST /api/rankings/session with this card's id). Answered here instead
        (another client), it lands mid-list, like "too close to call"."""

        def apply(answer: str) -> Outcome:
            if answer == "skip":
                return Outcome(f"Skipped {name}.")
            v = self._vault()
            current = v.read_yaml(rankings.RANKINGS_FILE, {})
            rankings.finish(current, rankings.settle(rankings.start(current, category, place_id)))
            try:
                v.write_yaml(rankings.RANKINGS_FILE, current, f"rankings: {category} +{place_id}")
            except VaultError:
                logger.exception("rankings commit failed for %s", place_id)
                return Outcome("Saving failed — check the logs.", ok=False)
            return Outcome(f"Ranked {name}: {rankings.describe(current, category, place_id)}")

        return self.cards.add(
            "rank",
            f"Rank {name}?",
            apply,
            detail=category,
            actions=[action("rank", "Rank it"), action("skip", "Skip")],
            key=f"rank:{category}:{place_id}",
            data={"place": place_id, "category": category, "name": name},
        )

    def research(self, req: Request, m: re.Match[str]) -> Reply:
        data = self._json(req)
        if data.get("place"):
            outcome = self._dossier(_text_field(data, "place", limit=200))
            return 200, {"message": outcome.message, "cards": []}
        kind = data.get("kind")
        v = self._vault()
        if kind == "explore":
            outcome = self._explore()
            return 200, {"message": outcome.message, "cards": self._cards(outcome.cards)}
        if kind == "trip":
            job = research_flow.plan_trip(v, self._today())
            if isinstance(job, str):
                return 200, {"message": job, "cards": []}
            headline, findings = research_flow.run_trip(v, job)
            return 200, {
                "message": headline,
                "cards": self._cards(self._place_cards(findings, job.days)),
            }
        if kind == "backfill":
            n = _int(str(data.get("arg") or ""), 30, high=365)
            today = self._today()
            days = [today - timedelta(days=i) for i in range(n)]
            said, found = research_flow.lookup_mentions(v, days, quiet=False)
            cards = self._place_cards(found, days) if found else []
            return 200, {"message": said or "Nothing to look up.", "cards": self._cards(cards)}
        raise ApiError(400, "bad_kind", "Send 'place', or 'kind': explore | trip | backfill.")

    # -- review, disciplines, undo -----------------------------------------------------------

    def review(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        docs = v.list_docs("reviews")
        if not docs:
            return 200, {"week": None, "text": None}
        return 200, {
            "week": docs[-1].rsplit("/", 1)[-1].removesuffix(".md"),
            "text": v.read_text(docs[-1]),
        }

    def make_review(self, req: Request, m: re.Match[str]) -> Reply:
        written = daily.write_review(self._vault(), self._today())
        if written is None:
            raise ApiError(404, "nothing_to_review", "No journal entries this week to review.")
        label, _start, _end, text = written
        self.chat.remember("The app wrote the weekly review", text)
        return 200, {"week": label, "text": text}

    def disciplines(self, req: Request, m: re.Match[str]) -> Reply:
        v = self._vault()
        days = _int(req.arg("days"), disciplines.RECENT_DAYS)
        graph, recent, all_time = disciplines.snapshot(v, self._today(), days)
        if not graph:
            return 200, {"days": days, "nodes": [], "slots": {}}
        places, by_place = disciplines.where_snapshot(v, self._today(), graph)
        return 200, {
            "days": days,
            "nodes": disciplines.graph_data(
                graph, v.read_goals(), recent, all_time, by_place, places
            ),
            "slots": dashboard.discipline_slots(graph),
        }

    def changes(self, req: Request, m: re.Match[str]) -> Reply:
        return 200, {
            "changes": [
                {"sha": sha, "subject": subject} for sha, subject in self._vault().recent_changes()
            ]
        }

    def revert(self, req: Request, m: re.Match[str]) -> Reply:
        sha = m.group(1)
        v = self._vault()
        # Only the recent changes /undo offers, never an arbitrary commit.
        if sha not in {s for s, _ in v.recent_changes()}:
            raise ApiError(404, "unknown_change", "That isn't one of the recent changes.")
        try:
            v.revert(sha)
        except VaultError as exc:
            raise ApiError(409, "conflict", f"Couldn't undo that: {exc}") from exc
        return 200, {"ok": True, "message": f"Undone ({sha})."}


def _guarded(work: Callable[[], Reply]) -> Callable[[], Reply]:
    """A note's work, with a refusal (ApiError) as its failed reply."""

    def run() -> Reply:
        try:
            return work()
        except ApiError as exc:
            return exc.reply()

    return run


def _spawn_thread(fn: Callable[[], None]) -> None:
    def run() -> None:
        try:
            fn()
        except Exception:
            logger.exception("background research failed")

    threading.Thread(target=run, daemon=True).start()
