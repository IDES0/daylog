"""The chat assistant: Claude with read access to the vault, web search, and
proposal tools.

Typed text that isn't a journal entry lands here. The assistant can read
anything in the vault through tools (journal, trail, places, rankings,
research files) and search the web; it can *change* things only by
proposing — each proposal becomes a confirm card the user taps, the same
rule as research. The one exception is a note on a known place (the
user's own words about it), which is written straight away.

Pure apart from the API call and the Vault passed in: the web app
(webapp/chat_store.py, webapp/api.py) owns history and cards.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import anthropic
from anthropic.types import MessageParam, ToolParam

from daylog import (
    booking,
    brief,
    disciplines,
    edits,
    goals,
    health_stats,
    journal_move,
    llm,
    location_feed,
    measures,
    rankings,
    trail,
)
from daylog.places import PlaceIndex
from daylog.runtime import tz
from daylog.vault import Vault, dump_yaml_text

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).parent / "prompts" / "chat.md"
MAX_TURNS = 10
# Keep this many recent messages as conversation history.
HISTORY_LIMIT = 30


def _tool(
    name: str, description: str, properties: dict[str, Any], required: list[str]
) -> ToolParam:
    return {
        "name": name,
        "description": description,
        "input_schema": {"type": "object", "properties": properties, "required": required},
    }


TOOLS: list[ToolParam] = [
    _tool(
        "get_journal",
        "Journal summaries and structured facts (activities, meals, felt, goal progress) "
        "for a date range, inclusive. Max 31 days per call.",
        {"start": {"type": "string"}, "end": {"type": "string"}},
        ["start", "end"],
    ),
    _tool(
        "search_journal",
        "Full-text search of the whole journal (what they said, not just the summaries): "
        "days whose transcript or summary contains every word of `query`, ignoring case, "
        "newest first, with the matching lines. Use it for 'when did I last…', 'what did I "
        "say about…', and to find days before reading them with get_journal.",
        {"query": {"type": "string"}, "limit": {"type": "integer"}},
        ["query"],
    ),
    _tool(
        "get_health",
        "What their own devices measured, per day, for a date range (max 31 days): sleep "
        "(hours, bed and wake times, stages), resting heart rate, HRV, steps, exercise, each "
        "Apple Watch workout with its real start and end, screen time per device and "
        "app, and the places their phone says they visited. Plus the last 7 days against "
        "their 28-day usual. Exact, unlike the journal's estimated times; the journal says "
        "what and why.",
        {"start": {"type": "string"}, "end": {"type": "string"}},
        ["start", "end"],
    ),
    _tool(
        "get_trail",
        "Where the user was based and which places they went, day by day, for a date range.",
        {"start": {"type": "string"}, "end": {"type": "string"}},
        ["start", "end"],
    ),
    _tool(
        "find_places",
        "Search the places tree by name, kind and/or region id. Returns ids, kinds and paths.",
        {
            "query": {"type": "string"},
            "kind": {"type": "string"},
            "region_id": {"type": "string"},
        },
        [],
    ),
    _tool(
        "get_place",
        "Everything known about one place: description, facts, notes, visits, rank.",
        {"place_id": {"type": "string"}},
        ["place_id"],
    ),
    _tool(
        "get_rankings",
        "The user's ranked list for a category: food, surf, dive, stay, outdoors, nightlife.",
        {"category": {"type": "string"}},
        ["category"],
    ),
    _tool(
        "get_research",
        "A research file: a place id (destination research), or a path under research/ "
        "such as 'decisions/paragliding-school', 'focus/surf-technique', 'daily/2026-09-28' "
        "or 'weekly/2026-10-04'. Call list_research to see what exists.",
        {"place_id": {"type": "string", "description": "Place id or research/ path."}},
        ["place_id"],
    ),
    _tool(
        "list_research",
        "List the research files: destination research, decisions in progress, focus "
        "guides, and recent daily/weekly routine files.",
        {},
        [],
    ),
    _tool(
        "add_place_note",
        "Save something the user said about a known place to its notes. Written immediately.",
        {"place_id": {"type": "string"}, "text": {"type": "string"}},
        ["place_id", "text"],
    ),
    _tool(
        "propose_itinerary_change",
        "Propose adding/updating a wishlist destination or trip date. The user confirms "
        "with a button before anything changes. One call per change.",
        {
            "id": {"type": "string", "description": "Existing itinerary id, if updating."},
            "place": {"type": "string"},
            "place_id": {"type": "string"},
            "status": {"type": "string", "enum": ["candidate", "planned", "done", "dropped"]},
            "new_date": {"type": "string", "description": "ISO date (target or deadline)."},
            "why": {"type": "array", "items": {"type": "string"}},
            "notes": {"type": "string"},
            "summary": {"type": "string", "description": "One line shown on the confirm card."},
        },
        ["summary"],
    ),
    _tool(
        "propose_place_edit",
        "Rename a place (old name is kept as an alias), add/remove aliases, change its "
        "kind or parent (which region/town it's in), set coordinates or description. "
        "The user confirms with a button.",
        {
            "place_id": {"type": "string"},
            "name": {"type": "string", "description": "New name."},
            "add_aliases": {"type": "array", "items": {"type": "string"}},
            "remove_aliases": {"type": "array", "items": {"type": "string"}},
            "kind": {"type": "string"},
            "parent_id": {"type": "string"},
            "lat": {"type": "number"},
            "lon": {"type": "number"},
            "description": {"type": "string"},
            "summary": {"type": "string", "description": "One line for the confirm card."},
        },
        ["place_id", "summary"],
    ),
    _tool(
        "propose_merge_places",
        "Two ids are the same real place: fold source into target (names become aliases, "
        "journal links and rankings move to target, source is removed).",
        {
            "source_id": {"type": "string"},
            "target_id": {"type": "string"},
            "summary": {"type": "string"},
        },
        ["source_id", "target_id", "summary"],
    ),
    _tool(
        "propose_delete_place",
        "Delete a place that isn't real. Refused if journal days link to it (merge instead).",
        {"place_id": {"type": "string"}, "summary": {"type": "string"}},
        ["place_id", "summary"],
    ),
    _tool(
        "propose_journal_edit",
        "Change a past day's record: update, remove or add one item in activities, meals, "
        "felt, skipped or open_questions. Read the day with get_journal first to get the "
        '0-based index. `values` holds the fields to set (e.g. {"hours": 2} or '
        '{"place": "compass-warung"}); null removes a field. A time the user gives is '
        '{"at": "16:00", "time": "said"} (plus "until" for an end, or "sessions": '
        '[{"at": "16:00"}, {"at": "18:00"}] for separate sessions). For skipped/'
        'open_questions use {"text": ...}. Practice toward a sport is the sport with '
        '{"training": "ground"|"theory"|"tandem"|"drill"} (ground school, kiting the wing, '
        "a tandem, dry-land drills): counted apart, so a flights or surf goal counts only "
        "the real ones; null clears it. Goal totals are not touched — use "
        "propose_goal_edit for those.",
        {
            "date": {"type": "string"},
            "field": {
                "type": "string",
                "enum": ["activities", "meals", "felt", "skipped", "open_questions"],
            },
            "action": {"type": "string", "enum": ["update", "remove", "add"]},
            "index": {"type": "integer"},
            "values": {"type": "object"},
            "summary": {"type": "string"},
        },
        ["date", "field", "action", "summary"],
    ),
    _tool(
        "get_travel_times",
        "How long trips between the user's named places really take, measured from their "
        "phone (median minutes, door to door, either direction) over the last `days` "
        "(default 60). Use for timing plans; an unnamed spot has no times until named.",
        {"days": {"type": "integer"}},
        [],
    ),
    _tool(
        "propose_note_move",
        "Move one note to the day it was really about, when the user says it was filed on "
        "the wrong day. Use this, not propose_journal_edit, for a misfiled note: the note's "
        "words move and both days' facts are rebuilt from their notes. get_journal lists "
        "each day's notes as [index] HH:MM; pass that index and heading.",
        {
            "date": {"type": "string", "description": "The day the note is on now."},
            "index": {"type": "integer", "description": "0-based note index from get_journal."},
            "heading": {"type": "string", "description": "That note's HH:MM heading."},
            "to": {"type": "string", "description": "The day it belongs to (YYYY-MM-DD)."},
            "summary": {"type": "string"},
        },
        ["date", "index", "to", "summary"],
    ),
    _tool(
        "propose_location_edit",
        "Fix where the user was based: add a stay, or update/remove one by its 0-based "
        "index in the trail (get_trail). Dates are ISO; `to` empty means still there.",
        {
            "action": {"type": "string", "enum": ["add", "update", "remove"]},
            "index": {"type": "integer"},
            "place": {"type": "string"},
            "place_id": {"type": "string"},
            "from": {"type": "string"},
            "to": {"type": "string"},
            "mode": {"type": "string", "enum": ["stay", "trip", "transit"]},
            "summary": {"type": "string"},
        },
        ["action", "summary"],
    ),
    _tool(
        "propose_goal_edit",
        "Create a goal (omit goal_id, give title) or change one: title, metric, target, "
        "progress_delta (e.g. +10 applications not logged), date (deadline or target), "
        "status (active/done/dropped).",
        {
            "goal_id": {"type": "string"},
            "title": {"type": "string"},
            "type": {"type": "string", "enum": ["hard", "soft"]},
            "metric": {"type": "string"},
            "target": {"type": "number"},
            "progress_delta": {"type": "number"},
            "date": {"type": "string"},
            "status": {"type": "string", "enum": ["active", "done", "dropped"]},
            "notes": {"type": "string"},
            "summary": {"type": "string"},
        },
        ["summary"],
    ),
    _tool(
        "propose_focus_edit",
        "Change what research and the brief centre on right now: the user's explicit "
        "`focus` list (e.g. 'Surf: rights technique — pop-up, stay low'), or their research "
        "preferences (`research_more` / `research_less`). add/remove one item, or replace "
        "the whole list.",
        {
            "list": {"type": "string", "enum": ["focus", "research_more", "research_less"]},
            "action": {"type": "string", "enum": ["add", "remove", "replace"]},
            "item": {"type": "string"},
            "items": {"type": "array", "items": {"type": "string"}},
            "summary": {"type": "string"},
        },
        ["action", "summary"],
    ),
    _tool(
        "list_booking_pages",
        "The user's booking pages (links a guest uses to pick a slot): each page's link "
        "name, status (open/closed/template/used), what it extends, guest, theme, open slots "
        "and recent bookings; plus the preset themes.",
        {},
        [],
    ),
    _tool(
        "get_booking_page",
        "One booking page's file as written (YAML) and what it inherits. Read it before "
        "proposing an update.",
        {"slug": {"type": "string"}},
        ["slug"],
    ),
    _tool(
        "propose_booking_page",
        "Make, change, open/close or delete a booking page; the user confirms the card. "
        "`slug` is the link name (book.<domain>/<slug>, lower-case, digits, dashes; 'index' "
        "is the generic page at the root). `fields` holds the page's fields for create/update "
        "(null removes one on update): extends (a base page to inherit from), template (true = "
        "a base only, never served), guest (their name, pre-filled), theme, once (true = a "
        "one-time link), kicker, title (*word* in italics), lede, details (label: text), where, "
        "minutes, event (calendar title), types, type_label, order_label, notes_label, "
        "notes_hint, checks, checks_error, name_label, submit_label, stamp, done_text, fine, "
        "ref_prefix, share_title, share_text, weekly ({mon..sun|weekdays|weekends|daily: "
        '["13:00", ...]}), horizon (days ahead, default 14), from, until (dates), days '
        "([{date, times, held: {time: note}, off}] overrides per date).",
        {
            "action": {
                "type": "string",
                "enum": ["create", "update", "open", "close", "delete"],
            },
            "slug": {"type": "string"},
            "fields": {"type": "object"},
            "summary": {"type": "string", "description": "One line for the confirm card."},
        },
        ["action", "slug", "summary"],
    ),
    _tool(
        "start_ranking",
        'Put a "Rank X?" card in the app for a place (head-to-heads against the '
        "places already ranked), to rank or re-rank it.",
        {"place_id": {"type": "string"}},
        ["place_id"],
    ),
    _tool(
        "start_research",
        "Start a background research job: 'explore' (spots around the user now) or "
        "'dossier' (a research file on place_or_name). Uses the API budget; results arrive "
        "as separate messages later.",
        {
            "job": {"type": "string", "enum": ["explore", "dossier"]},
            "place_or_name": {"type": "string"},
        },
        ["job"],
    ),
]


@dataclass
class ChatResult:
    text: str
    proposals: list[dict[str, Any]] = field(default_factory=list)
    research_jobs: list[dict[str, Any]] = field(default_factory=list)
    new_history: list[MessageParam] = field(default_factory=list)
    cost: float = 0.0


def _parse_day(value: Any, default: date) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return default


class Tools:
    """Client-side tool implementations over one vault snapshot."""

    def __init__(self, v: Vault, today: date) -> None:
        self.v = v
        self.today = today
        self.index = PlaceIndex(v.read_places())
        self.proposals: list[dict[str, Any]] = []
        self.research_jobs: list[dict[str, Any]] = []

    def run(self, name: str, args: dict[str, Any]) -> str:
        handler = getattr(self, f"t_{name}", None)
        if handler is None:
            return f"unknown tool {name}"
        try:
            return str(handler(**args))
        except TypeError as exc:
            return f"bad arguments: {exc}"

    def _range(self, start: Any, end: Any) -> tuple[date, date]:
        e = _parse_day(end, self.today)
        s = _parse_day(start, e - timedelta(days=6))
        if (e - s).days > 31:
            s = e - timedelta(days=31)
        return s, e

    def t_get_journal(self, start: str, end: str) -> str:
        s, e = self._range(start, end)
        entries = self.v.read_journal_range(s, e)
        if not entries:
            return "No entries in that range."
        blocks = []
        for d, entry in sorted(entries.items()):
            fm = {k: v for k, v in entry.frontmatter.items() if k != "date"}
            told = "\n".join(
                f"[{i}] {n.heading or '(no time)'} {n.text[:100]}"
                for i, n in enumerate(journal_move.notes(entry))
            )
            blocks.append(
                f"## {d.isoformat()}\n{entry.summary}\n{json.dumps(fm, default=str)}"
                f"\nNotes:\n{told}"
            )
        return "\n\n".join(blocks)

    def t_search_journal(self, query: str, limit: int = 12) -> str:
        words = [w.lower() for w in query.split()]
        if not words:
            return "Give some words to search for."
        cap = max(1, min(int(limit), 30))
        hits = []
        entries = self.v.read_journal_range(date(2000, 1, 1), self.today)
        for d, entry in sorted(entries.items(), reverse=True):
            text = f"{entry.transcript}\n{entry.summary}"
            if not all(w in text.lower() for w in words):
                continue
            lines = [
                line.strip()
                for line in text.splitlines()
                if line.strip()
                and not line.startswith("#")
                and any(w in line.lower() for w in words)
            ]
            hits.append(f"## {d.isoformat()}\n" + " … ".join(line[:300] for line in lines[:3]))
            if len(hits) >= cap:
                break
        return "\n\n".join(hits) or f"Nothing in the journal mentions {query!r}."

    def t_get_health(self, start: str, end: str) -> str:
        s, e = self._range(start, end)
        rows, records = health_stats.load(self.v, s - timedelta(days=35), e)
        shown = [r for r in rows if r["date"] >= s.isoformat()]
        places = location_feed.read_days(self.v, s, e)
        days = []
        for row in shown:
            d = date.fromisoformat(row["date"])
            rec = records.get(d) or {}
            numbers = {k: v for k, v in row.items() if k != "date"}
            workouts = [
                {k: w.get(k) for k in ("kind", "start", "end", "minutes", "kcal", "hr_avg")}
                for w in rec.get("workouts") or []
            ]
            screen = {
                device: dict(list(apps.items())[:6])
                for device, apps in measures.screen_minutes(rec).items()
            }
            visits = [
                f"{str(v.get('start'))[11:16]}-{str(v.get('end'))[11:16]} "
                + str(v.get("name") or "unnamed place")
                for v in places.get(d, [])
            ]
            if numbers or workouts or screen or visits:
                days.append(
                    f"## {row['date']}\n"
                    + json.dumps(
                        {**numbers, "workouts": workouts, "screen_min": screen, "visits": visits},
                        default=str,
                    )
                )
        if not days:
            return "Nothing measured in that range (no watch, phone or computer data came in)."
        drift = health_stats.baselines(rows)
        return "\n\n".join(days) + "\n\n7 days vs 28-day usual: " + json.dumps(drift)

    def t_get_travel_times(self, days: int = 60) -> str:
        span = max(1, min(int(days), 365))
        text = location_feed.travel_text(self.v, self.today, span, limit=30)
        return text or (
            "No measured trips between named places yet: the phone's stays need names "
            "(the user can name one from a day on the calendar)."
        )

    def t_get_trail(self, start: str, end: str) -> str:
        s, e = self._range(start, end)
        entries = self.v.read_journal_range(s, e)
        days = trail.build(
            self.v.read_location(),
            {d: x.frontmatter for d, x in entries.items()},
            {},
            s,
            e,
        )
        # Kinds matter here: without them 'The Field' (a restaurant) reads like a spot.
        return trail.format_trail(days, self.index, with_kinds=True)

    def t_find_places(self, query: str = "", kind: str = "", region_id: str = "") -> str:
        nodes = list(self.index.by_id.values())
        if region_id and region_id in self.index.by_id:
            nodes = self.index.descendants(region_id)
        if kind:
            nodes = [n for n in nodes if n.get("kind") == kind]
        if query:
            q = query.lower()
            nodes = [
                n
                for n in nodes
                if q in str(n.get("name", "")).lower()
                or any(q in str(a).lower() for a in n.get("aliases") or [])
            ]
        lines = [
            f"{n['id']} ({n.get('kind')}): {self.index.path_name(n['id'])}" for n in nodes[:60]
        ]
        return "\n".join(lines) or "No matching places."

    def t_get_place(self, place_id: str) -> str:
        node = self.index.get(place_id)
        if node is None:
            return f"No place with id {place_id}."
        journal = self.v.read_journal_range(date(2000, 1, 1), self.today)
        visited = trail.visits({d: e.frontmatter for d, e in journal.items()}, self.index)
        category = rankings.category_for(node.get("kind"))
        rank = (
            rankings.describe(self.v.read_yaml("rankings.yaml", {}), category, place_id)
            if category
            else None
        )
        data = {k: v for k, v in node.items()}
        data["path"] = self.index.path_name(place_id)
        data["visited"] = [d.isoformat() for d in visited.get(place_id, [])]
        data["rank"] = rank
        return json.dumps(data, default=str)

    def t_get_rankings(self, category: str) -> str:
        current = self.v.read_yaml("rankings.yaml", {})
        order = rankings.ranked(current, category)
        if not order:
            return f"Nothing ranked in {category}."
        return "\n".join(
            f"{i}. {self.index.path_name(pid)} — {rankings.score(current, category, pid)}"
            for i, pid in enumerate(order, start=1)
        )

    def t_get_research(self, place_id: str) -> str:
        path = place_id.strip().removeprefix("research/").removesuffix(".md")
        if ".." in path:
            return "Bad path."
        return self.v.read_text(f"research/{path}.md") or "No research file there yet."

    def t_list_research(self) -> str:
        lines = []
        for folder in ("research", "research/decisions", "research/focus"):
            lines += self.v.list_docs(folder)
        # Every routine file from the last three days with any, then the last 3 weeklies.
        daily = self.v.list_docs("research/daily")
        days = sorted({Path(p).name[:10] for p in daily})[-3:]
        lines += [p for p in daily if Path(p).name[:10] in days]
        lines += self.v.list_docs("research/weekly")[-3:]
        return (
            "\n".join(p.removeprefix("research/").removesuffix(".md") for p in lines) or "None yet."
        )

    def t_add_place_note(self, place_id: str, text: str) -> str:
        files = self.v.read_place_files()
        for stem, nodes in files.items():
            for node in nodes:
                if node.get("id") == place_id:
                    notes = node.get("my_notes")
                    if notes is None:
                        notes = []
                        node["my_notes"] = notes
                    notes.append({"date": self.today, "text": text})
                    self.v.write_place_files(files, {stem}, f"places: note on {place_id}")
                    return "Saved."
        return f"No place with id {place_id}."

    def t_propose_itinerary_change(self, **change: Any) -> str:
        self.proposals.append({"edit": "itinerary", **change})
        return "Proposed — the user will see a confirm button after your reply."

    def _propose(self, kind: str, change: dict[str, Any]) -> str:
        """Dry-run the edit on copies so a bad proposal fails now, with a reason
        the model can act on, instead of on the user's tap."""
        try:
            edits_preview(self.v, kind, change, self.today)
        except edits.EditError as exc:
            return f"Can't propose that: {exc}"
        self.proposals.append({"edit": kind, **change})
        return "Proposed — the user will see a confirm button after your reply."

    def t_propose_place_edit(self, **change: Any) -> str:
        return self._propose("place", change)

    def t_propose_merge_places(self, **change: Any) -> str:
        return self._propose("merge", change)

    def t_propose_delete_place(self, **change: Any) -> str:
        return self._propose("delete_place", change)

    def t_propose_journal_edit(self, **change: Any) -> str:
        return self._propose("journal", change)

    def t_propose_note_move(self, **change: Any) -> str:
        return self._propose("move_note", change)

    def t_propose_location_edit(self, **change: Any) -> str:
        return self._propose("location", change)

    def t_propose_goal_edit(self, **change: Any) -> str:
        return self._propose("goal", change)

    def t_propose_focus_edit(self, **change: Any) -> str:
        return self._propose("focus", change)

    def t_list_booking_pages(self) -> str:
        pages = booking.overview(self.v, datetime.now(tz()))
        for p in pages:
            p["bookings"] = [
                {k: b[k] for k in ("name", "when", "status")} for b in p["bookings"][:5]
            ]
        themes = {name: t["label"] for name, t in booking.THEMES.items()}
        return json.dumps({"pages": pages, "themes": themes}, ensure_ascii=False)

    def t_get_booking_page(self, slug: str) -> str:
        own = booking.raw(self.v, slug)
        if own is None:
            return f"No booking page called {slug}."
        inherited = {
            k: val for k, val in (booking.resolve(self.v, slug) or {}).items() if k not in own
        }
        return (
            f"booking/{slug}.yaml:\n{dump_yaml_text(own)}\n"
            f"Inherited (not in the file):\n{dump_yaml_text(inherited) if inherited else '-'}"
        )

    def t_propose_booking_page(
        self, action: str, slug: str, summary: str, fields: dict[str, Any] | None = None
    ) -> str:
        slug = str(slug).strip().lower()
        try:
            if action in ("create", "update"):
                if not isinstance(fields, dict) or not fields:
                    return "Can't propose that: give the page's fields."
                spec = booking.preview_update(self.v, slug, fields, create=action == "create")
                detail = booking.describe(slug, spec)
            elif action in ("open", "close", "delete"):
                if booking.raw(self.v, slug) is None:
                    return f"Can't propose that: there's no booking page called {slug}."
                kids = booking.children(self.v, slug) if action == "delete" else []
                if kids:
                    return f"Can't propose that: {', '.join(kids)} extend {slug}."
                detail = f"Link: {booking.link_path(slug)}"
            else:
                return f"Can't propose that: unknown action {action!r}."
        except booking.BookingError as exc:
            return f"Can't propose that: {exc.message}"
        self.proposals.append(
            {
                "edit": "booking",
                "action": action,
                "slug": slug,
                "fields": fields or {},
                "summary": summary,
                "detail": detail,
            }
        )
        return "Proposed — the user will see a confirm button after your reply."

    def t_start_ranking(self, place_id: str) -> str:
        if place_id not in self.index.by_id:
            return f"No place with id {place_id}."
        self.research_jobs.append({"job": "rank", "place": place_id})
        return "Ranking buttons will be sent after your reply."

    def t_start_research(self, job: str, place_or_name: str = "") -> str:
        self.research_jobs.append({"job": job, "place": place_or_name})
        return "Started — results arrive as separate messages."


def edits_preview(v: Vault, kind: str, change: dict[str, Any], today: date) -> str:
    """Apply an edit to deep copies of the vault data; raises EditError if it can't apply."""
    import copy

    if kind == "place":
        return edits.edit_place(copy.deepcopy(v.read_place_files()), change)[1]
    if kind == "merge":
        return edits.merge_places(
            copy.deepcopy(v.read_place_files()),
            str(change.get("source_id")),
            str(change.get("target_id")),
        )[1]
    if kind == "delete_place":
        linked = linked_days(v, str(change.get("place_id")), today)
        return edits.delete_place(
            copy.deepcopy(v.read_place_files()), str(change.get("place_id")), linked
        )[1]
    if kind == "journal":
        try:
            day = date.fromisoformat(str(change.get("date")))
        except ValueError as exc:
            raise edits.EditError(f"bad date {change.get('date')!r}") from exc
        entry = v.read_journal_entry(day)
        if entry is None:
            raise edits.EditError(f"no journal entry for {day}")
        known = {n["id"] for n in v.read_places()}
        return edits.edit_journal(copy.deepcopy(entry.frontmatter), change, known)
    if kind == "move_note":
        return note_move_plan(v, change, today).label
    if kind == "location":
        return edits.edit_location(copy.deepcopy(list(v.read_location())), change)
    if kind == "goal":
        return edits.edit_goal(copy.deepcopy(list(v.read_goals())), change, today)
    if kind == "focus":
        return edits.edit_focus(copy.deepcopy(v.read_profile() or {}), change)
    raise edits.EditError(f"unknown edit kind {kind!r}")


def note_move_plan(v: Vault, change: dict[str, Any], today: date) -> journal_move.Plan:
    """Check a proposed note move against the vault now; raises EditError."""
    try:
        source = date.fromisoformat(str(change.get("date")))
        target = date.fromisoformat(str(change.get("to")))
    except ValueError as exc:
        raise edits.EditError("dates must be YYYY-MM-DD") from exc
    if target > today:
        raise edits.EditError("can't move a note to a day that hasn't happened yet")
    index = change.get("index")
    if not isinstance(index, int) or isinstance(index, bool):
        raise edits.EditError("index must be the note's 0-based number")
    heading = change.get("heading")
    try:
        return journal_move.check(v, source, index, str(heading) if heading else None, target)
    except journal_move.MoveError as exc:
        raise edits.EditError(str(exc)) from exc


def linked_days(v: Vault, place_id: str, today: date) -> list[date]:
    journal = v.read_journal_range(date(2000, 1, 1), today)
    return trail.visits({d: e.frontmatter for d, e in journal.items()}).get(place_id, [])


def context_block(v: Vault, today: date, now: datetime) -> str:
    """Volatile per-message context: where the user is, goals, wishlist, recent days."""
    index = PlaceIndex(v.read_places())
    location = brief.current_location(v.read_location())
    node = index.current_place(location)
    where = index.path_name(node["id"]) if node else (location or {}).get("place", "unknown")
    goal_lines = []
    for g in disciplines.live_goals(v):
        if g.get("status", "active") != "active":
            continue
        target = goals.current_target_date(g)
        progress = f"{g.get('progress', 0):g} {g['metric']}" if g.get("metric") else ""
        goal_lines.append(
            f"- {g['id']}: {g.get('title')} ({g.get('type', 'soft')}) {progress}"
            + (f" target {target}" if target else "")
        )
    wish_lines = [
        f"- {e['id']}: {e.get('place')} [{e.get('status')}] research={e.get('research', 'none')}"
        for e in v.read_itinerary()
        if e.get("status") in ("candidate", "planned")
    ]
    recent = brief.recent_journal_summaries(v, today + timedelta(days=1), days=4)
    principles = v.read_principles().strip()
    principles_block = f"\n\nTheir own operating principles:\n{principles}" if principles else ""
    profile = v.read_profile() or {}
    focus = profile.get("focus") if isinstance(profile, dict) else None
    focus_lines = "\n".join(f"- {f}" for f in focus or []) or "(none set — infer from goals)"
    return (
        f"Now: {now.strftime('%Y-%m-%d %H:%M %A')}\n"
        f"User is based in: {where}\n\n"
        f"Active goals:\n{chr(10).join(goal_lines) or '(none)'}\n\n"
        f"Current focus (their explicit steer):\n{focus_lines}\n\n"
        f"Disciplines (their sports, computed):\n{disciplines.summary(v, today)}\n\n"
        f"Wishlist:\n{chr(10).join(wish_lines) or '(empty)'}\n\n"
        f"Last few days:\n{recent}"
        f"{principles_block}"
    )


def trim_history(history: list[MessageParam], limit: int = HISTORY_LIMIT) -> list[MessageParam]:
    """Keep the last `limit` messages, starting on a plain user text turn so no
    tool_result is left without its tool_use."""
    trimmed = history[-limit:]
    while trimmed:
        first = trimmed[0]
        if first["role"] == "user" and isinstance(first["content"], str):
            break
        trimmed = trimmed[1:]
    return trimmed


def respond(
    v: Vault,
    history: list[MessageParam],
    user_text: str,
    now: datetime,
    *,
    allow_web: bool = True,
    client: anthropic.Anthropic | None = None,
) -> ChatResult:
    client = client or anthropic.Anthropic()
    today = now.date()
    tools_impl = Tools(v, today)
    system = PROMPT_PATH.read_text(encoding="utf-8")
    # Plain dicts: this turn's tool traffic is built from model_dump()s and
    # tool_result dicts, which the SDK accepts but its TypedDicts don't describe.
    turn: list[Any] = [
        {
            "role": "user",
            "content": f"<context>\n{context_block(v, today, now)}\n</context>\n\n{user_text}",
        }
    ]
    tools: list[Any] = list(TOOLS)
    if allow_web:
        tools += llm.web_tools(5, fetches=3)
    spent = 0.0
    text = ""
    for _ in range(MAX_TURNS):
        response = llm.create(
            client,
            model=llm.MAIN_MODEL,
            max_tokens=16000,  # thinking counts against it (see brief.py)
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            tools=tools,
            messages=[*history, *turn],
            output_config={"effort": "medium"},
        )
        spent += llm.record("chat", llm.MAIN_MODEL, response.usage)
        content = [block.model_dump(exclude_none=True) for block in response.content]
        turn.append({"role": "assistant", "content": content})
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        if response.stop_reason == "pause_turn":
            continue
        if response.stop_reason != "tool_use":
            break
        results = []
        for block in response.content:
            if block.type == "tool_use":
                output = tools_impl.run(block.name, dict(block.input))
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
        turn.append({"role": "user", "content": results})
    # History keeps only the user's words and the final answer — tool traffic is
    # re-derivable and would crowd out older conversation.
    new_history: list[MessageParam] = [
        *history,
        {"role": "user", "content": user_text},
        {"role": "assistant", "content": text or "(no reply)"},
    ]
    return ChatResult(
        text=text or "I couldn't come up with an answer — try rephrasing?",
        proposals=tools_impl.proposals,
        research_jobs=tools_impl.research_jobs,
        new_history=trim_history(new_history),
        cost=spent,
    )
