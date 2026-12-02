from __future__ import annotations

from datetime import date

import pytest

from newsletter.articles import strip_boilerplate
from newsletter.config import CalendarEntry
from newsletter.draft import (
    calendar_for,
    default_edition,
    first_sentence,
    issue_key,
    next_send,
    numbers_in,
    reading_minutes,
    unsupported_numbers,
)
from newsletter.llm import LLMError, extract_json


def test_numbers_match_across_german_and_english_formats() -> None:
    assert numbers_in("1,25 Billionen und 72 % sowie 1.200 Nutzer") == {"125", "72", "1200"}
    assert numbers_in("$1.25 trillion, 72%, 1,200 users") == {"125", "72", "1200"}
    assert numbers_in("H100 und 3 Agenten") == {"100"}  # single digits are ignored


def test_dates_are_left_to_the_model_check() -> None:
    assert numbers_in("Seit dem 2.12.2026 gilt das Verbot, ab 28.11. die Pflicht.") == set()
    assert numbers_in("On 2026-12-02 the ban applied.") == set()
    assert numbers_in("It costs $1.25. Then 72%.") == {"125", "72"}  # not a date


def test_unsupported_numbers_flags_invented_figures() -> None:
    source = "Eine Umfrage unter 306 Firmen: 37 Prozent nennen KI."
    assert unsupported_numbers("306 Firmen, 37 %", source) == set()
    assert unsupported_numbers("306 Firmen, 39 %", source) == {"39"}


@pytest.mark.parametrize(
    ("today", "edition", "send"),
    [(date(2026, 12, 3), "friday", date(2026, 12, 4)),   # Thursday drafts Friday
     (date(2026, 12, 4), "friday", date(2026, 12, 4)),
     (date(2026, 12, 5), "monday", date(2026, 12, 7)),   # Saturday
     (date(2026, 12, 6), "monday", date(2026, 12, 7)),   # Sunday drafts Monday
     (date(2026, 12, 7), "monday", date(2026, 12, 7)),
     (date(2026, 12, 8), "friday", date(2026, 12, 11))],
)  # fmt: skip
def test_the_next_send_day_picks_the_edition(
    today: date, edition: str, send: date, settings
) -> None:
    assert default_edition(today) == edition
    assert next_send(today, edition, settings) == send


def test_issue_keys_name_week_and_edition() -> None:
    assert issue_key(date(2026, 12, 14), "monday") == "2026-W51-mon"
    assert issue_key(date(2026, 12, 18), "friday") == "2026-W51-fri"


def test_reading_time_rounds_up_and_is_empty_without_text() -> None:
    assert reading_minutes(0) is None
    assert reading_minutes(100) == 1
    assert reading_minutes(231) == 2


def test_first_sentence_becomes_the_preheader() -> None:
    assert first_sentence("Amazon zeigt Ergo. Das Modell ist offen.") == "Amazon zeigt Ergo."
    assert (
        first_sentence("Es kostet 4,2 Mio. Euro. Ab 2. Dezember gilt das.")
        == "Es kostet 4,2 Mio. Euro."
    )
    assert (
        first_sentence("Ab dem 2. Dezember gilt das. Mehr folgt.") == "Ab dem 2. Dezember gilt das."
    )


def test_calendar_shows_the_send_week_in_date_order() -> None:
    def entry(day: str) -> CalendarEntry:
        return CalendarEntry(date=day, title_de="t", title_en="t", why_de="w", why_en="w",
                             source="https://x.de")  # fmt: skip

    entries = [entry("2026-12-20"), entry("2026-12-15"), entry("2026-12-13"), entry("2026-12-21")]
    assert [e.date for e in calendar_for(date(2026, 12, 14), entries)] == [
        "2026-12-15", "2026-12-20"
    ]  # fmt: skip


def test_strip_boilerplate_cuts_at_first_marker() -> None:
    text = "Article body.\nTHE DECODER+\nSubscribe now"
    assert strip_boilerplate(text, ["THE DECODER+"]) == "Article body."


def test_extract_json_handles_fences_and_prose() -> None:
    assert extract_json('Sure:\n```json\n{"a": 1}\n```') == '{"a": 1}'
    assert extract_json('Here {"a": {"b": 2}} done') == '{"a": {"b": 2}}'
    with pytest.raises(LLMError):
        extract_json("no json")


def test_google_redirects_and_consent_pages_count_as_unreadable() -> None:
    from newsletter.articles import is_unresolved_redirect

    assert is_unresolved_redirect("https://news.google.com/rss/articles/CBMi")
    assert is_unresolved_redirect("https://consent.google.com/ml?continue=x")
    assert not is_unresolved_redirect("https://www.heise.de/news/x.html")
