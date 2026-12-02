"""Fetch and clean article text for the stories that go into writing."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx
import trafilatura

from newsletter.collect import normalize_url

if TYPE_CHECKING:
    from newsletter.config import Settings
    from newsletter.models import Item

log = logging.getLogger(__name__)

# Phrases that show we got a consent or paywall page instead of the article.
WALL_MARKERS = re.compile(
    r"consent to the use of all cookies|Zustimmung zur Nutzung|Consent is not possible|Privacy Center|"
    r"Jetzt abonnieren und weiterlesen|subscribe to continue reading|Before you continue to Google",
    re.IGNORECASE,
)
MIN_ARTICLE_CHARS = 600


@dataclass
class ArticleText:
    item: Item
    url: str
    text: str
    full: bool  # False when only the feed teaser is available
    words: int = 0  # length of the whole article, before truncation; 0 without full text


def strip_boilerplate(text: str, markers: list[str]) -> str:
    for marker in markers:
        position = text.find(marker)
        if position > 0:
            text = text[:position]
    return text.strip()


def is_unresolved_redirect(url: str) -> bool:
    host = urlsplit(url).netloc
    return host.endswith(("news.google.com", "consent.google.com"))


def fetch_article(item: Item, settings: Settings, client: httpx.Client) -> ArticleText:
    teaser = ArticleText(item=item, url=item.link, text=item.summary, full=False)
    if item.access == "teaser":
        return teaser
    try:
        response = client.get(item.link)
        response.raise_for_status()
    except httpx.HTTPError as error:
        log.info("article %s not readable: %s", item.link, error)
        return teaser
    final_url = normalize_url(str(response.url))
    if is_unresolved_redirect(final_url):
        return ArticleText(item=item, url=final_url, text="", full=False)
    text = trafilatura.extract(response.text, include_comments=False) or ""
    text = strip_boilerplate(text, settings.boilerplate_markers)
    if len(text) < MIN_ARTICLE_CHARS or WALL_MARKERS.search(text[:1500]):
        return ArticleText(item=item, url=final_url, text=item.summary, full=False)
    return ArticleText(
        item=item,
        url=final_url,
        text=text[: settings.max_article_chars],
        full=True,
        words=len(text.split()),
    )
