from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest

from daylog import chat, chat_flow, edits, extract, journal_move
from daylog.vault import Vault

NOV30 = date(2026, 11, 30)
DEC2 = date(2026, 12, 2)


def _surf_note(vault: Vault) -> None:
    vault.write_journal_entry(
        datetime(2026, 11, 30, 22, 28),
        {"activities": [{"type": "surf", "hours": 1}]},
        "night surf, Finn's board hit my arm",
        "Night surf cut short.",
    )


def _paraglide_note(vault: Vault, when: datetime) -> None:
    vault.write_journal_entry(
        when,
        {
            "activities": [{"type": "paraglide", "hours": 2}],
            "meals": [{"items": ["risotto"]}],
            "goal_progress": [{"goal_id": "paragliding", "delta": 1}],
        },
        "met my instructor, ground training, risotto",
        "Met the instructor.",
    )


def _fake_extract(transcript: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """Facts drawn only from the words the day holds now."""
    facts: dict[str, Any] = {"activities": [], "meals": [], "summary": ""}
    if "surf" in transcript:
        facts["activities"].append({"type": "surf", "hours": 1})
        facts["summary"] += "Night surf. "
    if "instructor" in transcript:
        facts["activities"].append({"type": "paraglide", "hours": 2})
        facts["meals"].append({"items": ["risotto"]})
        facts["goal_progress"] = [{"goal_id": "paragliding", "delta": 1}]
        facts["summary"] += "Ground training."
    return facts


def test_split_and_join_round_trip() -> None:
    text = "### 07:00\n\nfirst\n\n### 21:30\n\nsecond, two\nlines"
    lead, notes = journal_move.split(text)
    assert lead == "" and [n.heading for n in notes] == ["07:00", "21:30"]
    assert notes[1].text == "second, two\nlines"
    assert journal_move.join(lead, notes) == text
    # A day told before headings existed is one note.
    assert journal_move.split("just words") == ("", [journal_move.Note("", "just words")])


def test_moving_one_of_two_notes_rebuilds_both_days(
    vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault.write_goals([{"id": "paragliding", "title": "Paragliding", "progress": 1}], "goals: seed")
    _surf_note(vault)
    _paraglide_note(vault, datetime(2026, 11, 30, 7, 33))  # filed on the wrong day
    monkeypatch.setattr(extract, "extract", _fake_extract)

    message = journal_move.move_note(vault, NOV30, 1, "07:33", DEC2)

    nov30, dec2 = vault.read_journal_entry(NOV30), vault.read_journal_entry(DEC2)
    assert nov30 is not None and dec2 is not None
    assert "instructor" not in nov30.transcript and "Finn" in nov30.transcript
    assert [a["type"] for a in nov30.frontmatter["activities"]] == ["surf"]
    assert "meals" not in nov30.frontmatter and "goal_progress" not in nov30.frontmatter
    assert dec2.transcript.startswith("### 07:33\n\nmet my instructor")
    assert [a["type"] for a in dec2.frontmatter["activities"]] == ["paraglide"]
    # The +1 left one day and joined the other: the total is unchanged.
    assert vault.read_goals()[0]["progress"] == 1
    assert "Moved the 07:33 note from 2026-11-30 to 2026-12-02." in message


def test_a_days_only_note_moves_with_its_facts_and_no_model_call(
    vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paraglide_note(vault, datetime(2026, 11, 30, 7, 33))

    def no_model(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("no rebuild needed")

    monkeypatch.setattr(extract, "extract", no_model)
    message = journal_move.move_note(vault, NOV30, 0, "07:33", DEC2)

    assert vault.read_journal_entry(NOV30) is None
    dec2 = vault.read_journal_entry(DEC2)
    assert dec2 is not None and dec2.frontmatter["date"] == DEC2
    assert dec2.frontmatter["meals"] == [{"items": ["risotto"]}]
    assert dec2.summary == "### 07:33\n\nMet the instructor."
    assert "had no other notes" in message


def test_a_days_only_note_joins_a_day_that_has_notes(
    vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault.write_goals([{"id": "paragliding", "title": "Paragliding", "progress": 1}], "goals: seed")
    _paraglide_note(vault, datetime(2026, 12, 1, 7, 33))
    vault.write_journal_entry(
        datetime(2026, 12, 2, 21, 0), {"activities": [{"type": "surf", "hours": 1}]}, "surf", "S."
    )
    monkeypatch.setattr(extract, "extract", _fake_extract)

    journal_move.move_note(vault, date(2026, 12, 1), 0, "07:33", DEC2)

    assert vault.read_journal_entry(date(2026, 12, 1)) is None
    dec2 = vault.read_journal_entry(DEC2)
    assert dec2 is not None and dec2.transcript.count("### ") == 2
    assert sorted(a["type"] for a in dec2.frontmatter["activities"]) == ["paraglide", "surf"]
    assert dec2.frontmatter["reconciled"] is True
    assert vault.read_goals()[0]["progress"] == 1


def test_a_move_asked_for_on_a_stale_view_is_refused(vault: Vault) -> None:
    _surf_note(vault)
    _paraglide_note(vault, datetime(2026, 11, 30, 7, 33))
    before = vault.read_journal_entry(NOV30)
    with pytest.raises(journal_move.MoveError, match="changed since you looked"):
        journal_move.move_note(vault, NOV30, 1, "22:28", DEC2)
    with pytest.raises(journal_move.MoveError, match="no note 3"):
        journal_move.move_note(vault, NOV30, 2, None, DEC2)
    with pytest.raises(journal_move.MoveError, match="already on that day"):
        journal_move.move_note(vault, NOV30, 0, None, NOV30)
    after = vault.read_journal_entry(NOV30)
    assert before is not None and after is not None and after.raw == before.raw


def test_a_failed_rebuild_still_moves_the_words_and_says_so(
    vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    _surf_note(vault)
    _paraglide_note(vault, datetime(2026, 11, 30, 7, 33))

    def down(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("API down")

    monkeypatch.setattr(extract, "extract", down)
    message = journal_move.move_note(vault, NOV30, 1, "07:33", DEC2)
    dec2 = vault.read_journal_entry(DEC2)
    assert dec2 is not None and "instructor" in dec2.transcript
    assert "Rebuilding 2026-11-30 failed" in message and "Rebuilding 2026-12-02 failed" in message


def test_chat_proposes_a_move_and_the_confirm_applies_it(
    vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    _surf_note(vault)
    _paraglide_note(vault, datetime(2026, 11, 30, 7, 33))
    today = date(2026, 12, 8)
    change = {"date": "2026-11-30", "index": 1, "heading": "07:33", "to": "2026-12-02"}

    assert chat.edits_preview(vault, "move_note", change, today) == "the 07:33 note"
    with pytest.raises(edits.EditError, match="hasn't happened"):
        chat.edits_preview(vault, "move_note", {**change, "to": "2026-12-09"}, today)
    with pytest.raises(edits.EditError, match="changed since you looked"):
        chat.edits_preview(vault, "move_note", {**change, "heading": "09:00"}, today)

    monkeypatch.setattr(extract, "extract", _fake_extract)
    outcome = chat_flow.apply_edit(vault, {"edit": "move_note", **change}, today)
    assert "Moved the 07:33 note" in outcome
    dec2 = vault.read_journal_entry(DEC2)
    assert dec2 is not None and "instructor" in dec2.transcript
