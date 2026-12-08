"""Moving a note to the day it was really about.

A day's transcript is a run of notes, each under a `### HH:MM` heading (when
it was told, not when it happened). A note filed on the wrong day moves
whole: its words leave one day and join the other, and each day's facts are
rebuilt from the words it now holds (the end-of-day reconcile, run at once),
because a day's facts are merged and can't be split by hand. Two shortcuts
skip the model: a day's only note moving to a day with none takes its facts
along as they are, and a day left with no notes is removed.

`plan` is pure; `move_note` writes (through vault.py) and rebuilds.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from daylog.vault import JournalEntry, Vault, merge_frontmatter

logger = logging.getLogger(__name__)

_HEADING = re.compile(r"^### (\d{1,2}:\d{2})[ \t]*$", re.MULTILINE)

Parts = tuple[dict[str, Any], str, str]


class MoveError(ValueError):
    """A move that can't be made, with a reason the user can read."""


@dataclass
class Note:
    heading: str  # "07:33", or "" for a day told before notes had headings
    text: str


def split(text: str) -> tuple[str, list[Note]]:
    """Text before the first heading, and the notes under each heading. Text
    with no headings at all is one note with no heading."""
    text = (text or "").strip()
    marks = list(_HEADING.finditer(text))
    if not marks:
        return "", ([Note("", text)] if text else [])
    notes = [
        Note(m.group(1), text[m.end() : marks[i + 1].start() if i + 1 < len(marks) else None])
        for i, m in enumerate(marks)
    ]
    return text[: marks[0].start()].strip(), [Note(n.heading, n.text.strip()) for n in notes]


def join(lead: str, notes: list[Note]) -> str:
    parts = [lead] if lead else []
    parts += [f"### {n.heading}\n\n{n.text}" if n.heading else n.text for n in notes]
    return "\n\n".join(parts)


def notes(entry: JournalEntry) -> list[Note]:
    return split(entry.transcript)[1]


@dataclass
class Plan:
    source: date
    target: date
    heading: str
    days: dict[date, Parts | None]
    rebuild: list[date] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"the {self.heading} note" if self.heading else "the note"


def plan(
    source: JournalEntry,
    index: int,
    heading: str | None,
    target_date: date,
    target: JournalEntry | None,
) -> Plan:
    """What each day becomes when note `index` of `source` moves to `target_date`.

    `heading`, when given, must match that note's heading: it's how a move
    asked for on an old view of the day is refused instead of moving
    the wrong note."""
    if target_date == source.date:
        raise MoveError("That note is already on that day.")
    lead, told = split(source.transcript)
    if not (0 <= index < len(told)):
        raise MoveError(f"{source.date.isoformat()} has no note {index + 1}.")
    note = told[index]
    if heading is not None and heading != note.heading:
        raise MoveError(
            f"{source.date.isoformat()} changed since you looked: note {index + 1} "
            f"is no longer the {heading} note. Nothing was moved."
        )
    rest = told[:index] + told[index + 1 :]

    # The summary moves with its note when it's still one section per note;
    # after a reconcile it's one paragraph for the day, and is rebuilt instead.
    s_lead, s_notes = split(source.summary)
    paired = len(s_notes) == len(told) and not s_lead
    moved_summary = s_notes[index] if paired else None
    kept_summaries = s_notes[:index] + s_notes[index + 1 :] if paired else []

    days: dict[date, Parts | None] = {}
    rebuild: list[date] = []
    whole_day = not rest and not lead

    if whole_day:
        days[source.date] = None
    else:
        source_fm = dict(source.frontmatter)
        source_fm.pop("reconciled", None)
        days[source.date] = (
            source_fm,
            join(lead, rest),
            join("", kept_summaries) if paired else source.summary,
        )
        rebuild.append(source.date)

    if target is None:
        summary = join("", [moved_summary]) if moved_summary else ""
        if whole_day:
            # Its facts were drawn from this note alone: they move as they are.
            days[target_date] = (dict(source.frontmatter), join("", [note]), source.summary)
        else:
            days[target_date] = ({}, join("", [note]), summary)
            rebuild.append(target_date)
    else:
        target_fm = dict(target.frontmatter)
        if whole_day:
            # The note's facts join the day's, as a second note's do, and the
            # rebuild then tidies the two into one record.
            moved = {k: v for k, v in source.frontmatter.items() if k not in ("date", "reconciled")}
            target_fm = merge_frontmatter(target_fm, moved, target_date)
        target_fm.pop("reconciled", None)
        t_lead, t_notes = split(target.transcript)
        ts_lead, ts_notes = split(target.summary)
        summary = target.summary
        if moved_summary and len(ts_notes) == len(t_notes) and not ts_lead:
            summary = join("", [*ts_notes, moved_summary])
        days[target_date] = (target_fm, join(t_lead, [*t_notes, note]), summary)
        rebuild.append(target_date)

    return Plan(source.date, target_date, note.heading, days, sorted(rebuild))


def check(v: Vault, source_date: date, index: int, heading: str | None, target_date: date) -> Plan:
    """The plan for a move, read from the vault now; raises MoveError."""
    source = v.read_journal_entry(source_date)
    if source is None:
        raise MoveError(f"There's no journal for {source_date.isoformat()}.")
    return plan(source, index, heading, target_date, v.read_journal_entry(target_date))


def move_note(
    v: Vault, source_date: date, index: int, heading: str | None, target_date: date
) -> str:
    """Move the note, then rebuild each day that now holds a mix. Returns what
    happened, including a day whose rebuild failed (its words moved; its
    facts wait for the Rebuild button or the nightly reconcile)."""
    from daylog import daily, llm

    p = check(v, source_date, index, heading, target_date)
    v.replace_journal_entries(
        p.days,
        f"journal: move {p.label} from {source_date.isoformat()} to {target_date.isoformat()}",
    )
    lines = [f"Moved {p.label} from {source_date.isoformat()} to {target_date.isoformat()}."]
    if p.days.get(source_date) is None:
        lines.append(f"{source_date.isoformat()} had no other notes, so it's gone.")
    try:
        for day in p.rebuild:
            try:
                lines.append(daily.run_reconcile(v, day, force=True))
            except Exception:
                logger.exception("rebuild after a move failed for %s", day)
                lines.append(
                    f"Rebuilding {day.isoformat()} failed — its facts may still be off; "
                    "open it and tap Rebuild."
                )
    finally:
        llm.flush(v)
    return "\n".join(lines)
