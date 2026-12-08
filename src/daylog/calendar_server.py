"""Minimal HTTP server: the calendar feed, the status site and web app, one data inlet.

This serves the calendar feed at an unguessable path (a .ics file for a
calendar app to poll), the status site at / (see dashboard.py: the guest
view; once the password line has set a session, see web.py, the web app's
shell from webapp/static, falling back to the private view), the files that
make it installable as an app, the web app's JSON API under /api/ (see
webapp/api.py: session first, then the CSRF header on anything but GET),
the phone's daily health numbers (see health.py), under its own secret,
and booking pages (see booking.py) at /book/<slug>, or /<slug> on the
book. domain, which serves nothing else.
Request bodies are never logged.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from daylog import (
    booked,
    booking,
    calendar_feed,
    daily,
    dashboard,
    health,
    location_feed,
    push,
    timeline,
    web,
)
from daylog.disciplines import Graph
from daylog.places import PlaceIndex
from daylog.runtime import tz
from daylog.vault import Vault
from daylog.webapp import api as webapi
from daylog.webapp import watch

logger = logging.getLogger(__name__)


def _vault() -> Vault:
    return Vault(Path(os.environ.get("VAULT_PATH", "../daylog-vault")))


# Days back the feed carries each day's blocks (told, watch, sleep, screen) as timed events.
FEED_BLOCK_DAYS = 120


def _day_blocks_events(vault: Vault, journal_entries: list[Any]) -> list[dict[str, Any]]:
    today = daily.logical_day(datetime.now(tz()))
    start = today - timedelta(days=FEED_BLOCK_DAYS)
    by_day = {e.date: e for e in journal_entries if start <= e.date <= today}
    measured = health.read_days(vault, start, today + timedelta(days=1))
    bookings = booked.read(vault, start, today)
    places = location_feed.read_days(vault, start, today + timedelta(days=1))
    place_nodes = vault.read_places()
    names = {str(n["id"]): str(n.get("name") or n["id"]) for n in place_nodes if n.get("id")}
    graph = Graph(vault.read_disciplines())
    events: list[dict[str, Any]] = []
    for day in sorted(
        {
            *by_day,
            *bookings,
            *(d for d in measured if d <= today),
            *(d for d in places if d <= today),
        }
    ):
        entry = by_day.get(day)
        blocks = timeline.day_blocks(
            entry.frontmatter if entry else None,
            measured.get(day),
            measured.get(day + timedelta(days=1)),
            graph,
            day,
            bookings.get(day),
            places.get(day, []) + places.get(day + timedelta(days=1), []),
            names,
            place_nodes,
        )
        events += calendar_feed.block_events(day, blocks, tz())
    nights = [n for d, rec in measured.items() if d <= today for n in rec.get("sleep") or []]
    return events + calendar_feed.sleep_events(nights, tz())


def _build_feed_bytes() -> bytes:
    vault = _vault()
    journal_entries = [
        entry
        for entry_date in vault.list_journal_dates()
        if (entry := vault.read_journal_entry(entry_date)) is not None
    ]
    try:
        blocks = _day_blocks_events(vault, journal_entries)
    except Exception:
        logger.exception("feed: day blocks failed; serving without them")
        blocks = []
    return calendar_feed.build_feed(
        vault.read_goals(),
        vault.read_itinerary(),
        journal_entries,
        booking.events(booking.bookings(vault), tz()) + blocks,
    )


_BOOK_PATH = re.compile(r"/book/([a-z0-9-]+)(\.png)?")
_BOOK_HOST_PATH = re.compile(r"/([a-z0-9-]+)(\.png)?")


def _book_host(host: str | None) -> bool:
    """The booking domain (book.<domain>) serves booking pages and nothing else."""
    return (host or "").lower().startswith("book.")


def _booking_slug(host: str | None, path: str) -> tuple[str, bool] | None:
    """(slug, wants the preview image) for a booking path, else None."""
    if _book_host(host) and path == "/":
        return booking.ROOT_SLUG, False
    match = _BOOK_PATH.fullmatch(path) or (
        _BOOK_HOST_PATH.fullmatch(path) if _book_host(host) else None
    )
    return (match.group(1), bool(match.group(2))) if match else None


def _booking_vault() -> Vault:
    # Caught up with the remote (throttled), so a page written elsewhere shows.
    vault = _vault()
    vault.sync()
    return vault


def _booking_page(slug: str, host: str | None, path: str) -> bytes | None:
    vault = _booking_vault()
    spec = booking.page(vault, slug)
    if spec is None:
        return None
    shown = booking.view(slug, spec, booking.bookings(vault), datetime.now(tz()))
    image = booking.preview(vault, slug) is not None
    # The root page's preview image is at /index.png, not "/.png".
    base = f"https://{host}{path.rstrip('/') or '/' + slug}"
    return web.booking_page(shown, base, image)


def _week_of(query: str) -> date | None:
    """The `week` query value (any ISO date in that week), or None if absent or bad."""
    value = (parse_qs(query).get("week") or [""])[0]
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _build_status_bytes(
    private: bool = False, login: bool = False, week_of: date | None = None
) -> bytes:
    vault = _vault()
    today = daily.logical_day(datetime.now(tz()))
    return dashboard.render(vault, today, private=private, login=login, week_of=week_of).encode(
        "utf-8"
    )


# Unchanging files of the app shell: path -> (content type, body).
_SHELL: dict[str, tuple[str, bytes]] = {
    "/manifest.webmanifest": ("application/manifest+json", web.manifest()),
    "/sw.js": ("text/javascript; charset=utf-8", web.SERVICE_WORKER),
    "/icon.svg": ("image/svg+xml", web.icon_svg()),
    "/robots.txt": ("text/plain; charset=utf-8", web.ROBOTS),
}
_ICONS = {"/icon-180.png": 180, "/icon-192.png": 192, "/icon-512.png": 512}


def _store_health(body: bytes) -> str:
    reply = health.ingest(_vault(), body, daily.logical_day(datetime.now(tz())))
    # The log keeps the gist; what was ignored can quote the sender's data.
    gist, _, ignored = reply.partition("; ignored: ")
    logger.info("health inlet: %s%s", gist, " (some ignored)" if ignored else "")
    return reply + "\n"


def _make_handler(
    feed_path: str | None,
    health_path: str | None,
    site: bool = False,
    password: str | None = None,
    app: webapi.Api | None = None,
) -> type[BaseHTTPRequestHandler]:
    # One guard per server, so failed attempts are counted across requests.
    guard = web.LoginGuard(password) if password and site else None
    # The phone's location logger shares the health inlet's secret.
    location_path = health_path.replace("/health/", "/location/", 1) if health_path else None
    # One API per server too: it holds the open cards and the web chat.
    api = (app or webapi.Api()) if site else None
    # The watch inlet shares the app's jobs, chat and cards (webapp/watch.py).
    watch_inlet = watch.Watch(api) if api is not None else None
    if api is not None and app is None:
        # Web notes a restart interrupted are logged now (see webapp/jobs.py).
        try:
            api.resume()
        except Exception:
            logger.exception("couldn't resume spooled web notes")

    # Bookings per client, counted across requests like the login guard.
    book_limit = booking.RateLimit()

    class Handler(BaseHTTPRequestHandler):
        web_api = api

        def log_message(self, format: str, *args: Any) -> None:
            logger.info("calendar server: " + format, *args)

        def _send(self, code: int, content_type: str, body: bytes, cache: str = "no-store") -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("X-Robots-Tag", "noindex")
            self.send_header("Cache-Control", cache)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _land(self, cookie: str | None = None) -> None:
            # A page, not a 303: see web.LANDING.
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", str(len(web.LANDING)))
            self.end_headers()
            self.wfile.write(web.LANDING)

        def _not_found(self) -> None:
            # Read (and drop) a small unread body first: closing with it still
            # unread resets the connection before the client reads the 404.
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if 0 < length <= 64 * 1024:
                self.rfile.read(length)
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _signed_in(self) -> bool:
            return web.valid_session(web.session_from(self.headers.get("Cookie")), password)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            path = url.path
            build: Any
            host = self.headers.get("Host")
            wanted = _booking_slug(host, path) if site else None
            if wanted is not None and wanted[1]:
                image = booking.preview(_booking_vault(), wanted[0])
                if image is None:
                    self._not_found()
                else:
                    self._send(200, "image/png", image, cache="public, max-age=3600")
                return
            if wanted is not None:
                slug = wanted[0]
                build = lambda: _booking_page(slug, host, path)  # noqa: E731
                content_type = "text/html; charset=utf-8"
            elif site and _book_host(host):
                if path == "/robots.txt":
                    self._send(200, "text/plain; charset=utf-8", web.ROBOTS)
                else:
                    self._not_found()
                return
            elif feed_path and path == feed_path:
                build, content_type = _build_feed_bytes, "text/calendar; charset=utf-8"
            elif health_path and path == health_path:
                # An app checking the URL before saving it gets an OK; data is POSTed.
                self._reply(200, "daylog health inlet: POST JSON here\n")
                return
            elif api and path.startswith("/api/"):
                self._api("GET")
                return
            elif site and path == "/" and self._signed_in():
                # Signed in: the web app's shell, or the private view without one.
                shell = webapi.static_file("index.html")
                if shell is not None:
                    self._send(200, webapi.STATIC_FILES["index.html"], shell)
                    return
                week = _week_of(url.query)
                build = lambda: _build_status_bytes(True, guard is not None, week)  # noqa: E731
                content_type = "text/html; charset=utf-8"
            elif site and path in ("/app.js", "/app.css"):
                asset = webapi.static_file(path[1:])
                if asset is None:
                    self._not_found()
                    return
                self._send(200, webapi.STATIC_FILES[path[1:]], asset, cache="no-cache")
                return
            elif site and path == "/":
                # One address: the guest view when signed out.
                build = lambda: _build_status_bytes(False, guard is not None)  # noqa: E731
                content_type = "text/html; charset=utf-8"
            elif site and path in _SHELL:
                kind, body = _SHELL[path]
                # The worker is always re-checked, so a fix to it reaches
                # an installed app on its next open.
                cache = "no-cache" if path == "/sw.js" else "public, max-age=86400"
                self._send(200, kind, body, cache=cache)
                return
            elif site and path in _ICONS:
                body = web.icon_png(_ICONS[path])
                self._send(200, "image/png", body, cache="public, max-age=86400")
                return
            else:
                self._not_found()
                return

            try:
                body = build()
            except Exception:
                logger.exception("failed to build %s", path)
                self.send_response(500)
                self.end_headers()
                return
            if body is None:
                self._not_found()
                return
            self._send(200, content_type, body)

        def _reply(self, code: int, text: str) -> None:
            self._send(code, "text/plain; charset=utf-8", text.encode("utf-8"))

        def _body(self, limit: int) -> bytes | None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if not 0 < length <= limit:
                return None
            return self.rfile.read(length)

        def do_HEAD(self) -> None:
            path = urlsplit(self.path).path
            self.send_response(200 if health_path and path == health_path else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            host = self.headers.get("Host")
            wanted = _booking_slug(host, path) if site else None
            if wanted is not None and not wanted[1]:
                self._book(wanted[0])
            elif site and _book_host(host):
                self._not_found()
            elif health_path and path == health_path:
                self._store_health()
            elif location_path and path == location_path:
                self._store_location()
            elif watch_inlet and path in watch.PATHS:
                self._watch(path)
            elif site and path == "/login":
                self._login()
            elif site and path == "/logout":
                self._land(web.clear_cookie())
            elif api and path.startswith("/api/"):
                self._api("POST")
            else:
                self._not_found()

        def _json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Robots-Tag", "noindex")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _api(self, method: str) -> None:
            # No CORS headers, ever: another site's page can't read or send these.
            assert api is not None
            url = urlsplit(self.path)
            req = webapi.Request(
                method=method,
                path=url.path,
                query=parse_qs(url.query),
                headers={k.lower(): v for k, v in self.headers.items()},
                signed_in=self._signed_in(),
            )
            refused = api.precheck(req)
            if refused is not None:
                self._json(*refused)
                return
            if method == "POST":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    self._json(400, {"error": "bad_length"})
                    return
                if length < 0 or length > webapi.body_limit(url.path):
                    self._json(413, {"error": "too_large", "message": "The body is too large."})
                    return
                req.body = self.rfile.read(length) if length else b""
            self._json(*api.handle(req))

        def _client(self) -> str:
            # Behind Railway's proxy the caller is the first forwarded address.
            forwarded = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            return forwarded or self.client_address[0]

        def _book(self, slug: str) -> None:
            # No session: anyone with the link may book. JSON only (a plain
            # form from another site can't send it) and same-host Origin.
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                self._json(403, {"error": "forbidden"})
                return
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                self._json(415, {"error": "json_only"})
                return
            body = self._body(booking.MAX_BODY_BYTES)
            if body is None:
                self._json(413, {"error": "too_large"})
                return
            try:
                data = json.loads(body)
            except ValueError:
                data = None
            if not isinstance(data, dict):
                self._json(400, {"error": "bad_json"})
                return
            if data.get("website"):
                # The hidden field only a bot fills in: pretend it worked.
                self._json(200, {"ok": True, "ref": "BOOK-0000-0000"})
                return
            if not book_limit.allow(self._client()):
                self._json(429, {"error": "slow_down", "message": "Too many tries. Try later."})
                return
            vault = _booking_vault()
            try:
                saved = booking.request(vault, slug, data, datetime.now(tz()))
            except booking.BookingError as exc:
                self._json(exc.status, {"error": "refused", "message": exc.message})
                return
            except Exception:
                logger.exception("failed to save a booking")
                self._json(500, {"error": "server_error", "message": "Couldn't save that."})
                return
            logger.info("booking saved on %s for %s %s", slug, saved["date"], saved["time"])
            title, text = booking.notice(saved)
            threading.Thread(target=push.send, args=(vault, title, text), daemon=True).start()
            self._json(200, {"ok": True, "ref": saved["ref"], "when": booking.when(saved)})

        def _login(self) -> None:
            # Right password: a session, so / shows the private view. Anything
            # else (wrong, too many tries, no password configured): back to the
            # guest view, with nothing to say which it was.
            body = self._body(web.MAX_LOGIN_BODY)
            if guard and password and body and guard.attempt(web.password_from(body)):
                logger.info("status login")
                self._land(web.set_cookie(web.make_session(password)))
                return
            logger.warning("status login refused")
            self._land()

        def _watch(self, path: str) -> None:
            # Its own token per device (webapp/watch.py); never the session.
            assert watch_inlet is not None
            headers = {k.lower(): v for k, v in self.headers.items()}
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 <= length <= watch.MAX_BODY_BYTES:
                self._reply(413, "That's too long for one note.\n")
                return
            # /watch/brief has no body; the others are checked for text by the inlet.
            body = self.rfile.read(length) if length else b""
            links = webapi.book_base(webapi.Request("POST", path, headers=headers))
            try:
                code, text = watch_inlet.handle(watch.Request(path, headers, body, links))
            except Exception:
                logger.exception("watch inlet failed")
                code, text = 500, "Something went wrong. Try the app."
            self._reply(code, text + "\n")

        def _store_location(self) -> None:
            body = self._body(location_feed.MAX_BODY_BYTES)
            if body is None:
                self._reply(413, "body missing or too large\n")
                return
            try:
                vault = _vault()
                line, reply, new_visits = location_feed.ingest(
                    vault, body, PlaceIndex(vault.read_places()), tz()
                )
            except location_feed.LocationError as exc:
                logger.warning("location post rejected: %s", exc)
                self._reply(400, f"{exc}\n")
                return
            except Exception:
                logger.exception("failed to store location")
                self._reply(500, "could not save\n")
                return
            logger.info("location inlet: %s", line)
            self._send(200, "application/json", json.dumps(reply).encode())
            if api is not None and new_visits:
                # A stop that matches a noted place with no location yet: one card.
                try:
                    api.visit_cards(new_visits, notify=True)
                except Exception:
                    logger.exception("visit cards failed")

        def _store_health(self) -> None:
            body = self._body(health.MAX_EXPORT_BYTES)
            if body is None:
                self._reply(413, "body missing or too large\n")
                return
            try:
                self._reply(200, _store_health(body))
            except health.HealthError as exc:
                logger.warning("health post rejected: %s", exc)
                self._reply(400, f"{exc}\n")
            except Exception:
                logger.exception("failed to store health data")
                self._reply(500, "could not save\n")

    return Handler


def start(app: webapi.Api | None = None) -> ThreadingHTTPServer | None:
    """Start the server in a background thread, if configured; returns it.

    `app` is the web app's API (its card store and chat), shared with the
    scheduler so a scheduled plan's card shows up in the app.

    Opt-in per feature: CALENDAR_FEED_SECRET enables the feed,
    STATUS_PASSWORD enables the status site at / with its password line
    (STATUS_SITE=1 serves the guest view alone, without a password),
    HEALTH_INGEST_SECRET enables the health inlet. With none set this does
    nothing, and an unset secret never falls back to a guessable or open path.
    """
    view_secret = os.environ.get("CALENDAR_FEED_SECRET")
    health_secret = os.environ.get("HEALTH_INGEST_SECRET")
    password = os.environ.get("STATUS_PASSWORD") or None
    site = bool(password) or os.environ.get("STATUS_SITE", "").strip().lower() in (
        "1",
        "true",
        "on",
    )
    if not view_secret and not health_secret and not site:
        logger.warning("no web feature configured — web server not started")
        return None

    handler = _make_handler(
        f"/calendar/{view_secret}.ics" if view_secret else None,
        f"/health/{health_secret}" if health_secret else None,
        site,
        password,
        app,
    )
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info(
        "web server on port %d: feed %s, status site %s, private view %s, health inlet %s",
        port,
        "on" if view_secret else "off",
        "on" if site else "off",
        "on" if password else "off",
        "on" if health_secret else "off",
    )
    return server
