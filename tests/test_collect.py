from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx

from newsletter.collect import collect, load_window, normalize_title, normalize_url
from newsletter.config import Source

from .conftest import NOW

FEED = (Path(__file__).parent / "fixtures" / "feed.xml").read_bytes()


def source(**overrides) -> Source:
    values = {"id": "example", "name": "Example", "url": "https://example.com/feed", "lang": "de",
              "area": "both", "filter": True, "access": "full"}  # fmt: skip
    return Source(**{**values, **overrides})


def test_normalize_url_strips_tracking_and_fragments() -> None:
    assert (
        normalize_url("HTTPS://Example.com/a/?utm_source=rss&id=3#top")
        == "https://example.com/a?id=3"
    )
    assert (
        normalize_url("https://www.heise.de/x.html?wt_mc=rss.red") == "https://www.heise.de/x.html"
    )


def test_normalize_title_drops_google_news_publisher() -> None:
    assert normalize_title(
        "KI im Büro: 95 Prozent offen - Mittelstand Nachrichten"
    ) == normalize_title("KI im Büro: 95 Prozent offen")


def test_collect_filters_window_keywords_and_duplicates(tmp_path, settings) -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=FEED))
    )
    stats = collect([source()], settings, tmp_path, NOW, client)
    assert stats == {"example": 1}  # smartphone filtered out, old item outside the window

    again = collect([source()], settings, tmp_path, NOW, client)
    assert again == {"example": 0}  # already stored

    items = load_window(tmp_path, NOW, 7)
    assert [i.title for i in items] == ["KI im Mittelstand: Studie zeigt 37 Prozent"]
    assert items[0].summary == "Eine Studie mit 306 Firmen."
    assert load_window(tmp_path, NOW + timedelta(days=10), 7) == []


def test_collect_keeps_going_when_a_source_fails(tmp_path, settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "broken" in str(request.url):
            return httpx.Response(500)
        return httpx.Response(200, content=FEED)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    stats = collect(
        [source(id="broken", url="https://broken.example/feed"), source(filter=False)],
        settings, tmp_path, NOW, client,
    )  # fmt: skip
    assert str(stats["broken"]).startswith("error")
    assert stats["example"] == 2  # without the keyword filter the smartphone item stays
