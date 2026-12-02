from __future__ import annotations

from datetime import date

import pytest

from newsletter.articles import strip_boilerplate
from newsletter.draft import next_friday, numbers_in, unsupported_numbers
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
    ("today", "friday"),
    [(date(2026, 12, 3), date(2026, 12, 4)), (date(2026, 12, 4), date(2026, 12, 4)),
     (date(2026, 12, 5), date(2026, 12, 11))],
)  # fmt: skip
def test_next_friday(today: date, friday: date) -> None:
    assert next_friday(today) == friday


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
