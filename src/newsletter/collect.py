"""Stage 1: fetch all feeds and store new items in daily JSONL files.

Storage layout (the `data` branch is checked out into the data directory):

    <data>/items/YYYY-MM-DD.jsonl     items first seen on that day
    <data>/reports/collect-YYYY-MM-DD.json
"""

from __future__ import annotations

import calendar
import hashlib
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from html import unescape
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx

from newsletter.models import Item

if TYPE_CHECKING:
    from pathlib import Path

    from newsletter.config import Settings, Source

log = logging.getLogger(__name__)

AI_KEYWORDS = re.compile(
    r"\b(KI|AI|künstliche[nrs]? Intelligenz|artificial intelligence|LLMs?|GPT[-\w]*|Claude|Gemini|"
    r"Copilot|Joule|Agent\w*|agentic|Chatbot\w*|generativ\w*|Mistral|DeepL|Aleph Alpha|AI Act|"
    r"KI-\w+|machine learning|maschinell\w*|Sprachmodell\w*|language models?|OpenAI|Anthropic|"
    r"Nvidia|Rechenzentr\w*|data cent(?:er|re)s?|Embedding\w*|Inferenz|inference|"
    # Sovereign cloud and AI, a focus since 2026-12-02 (spec decision 16)
    r"souverän\w*|Souveränität|sovereign\w*|sovereignty|CLOUD Act|Gaia-X|STACKIT|Delos|"
    r"Hyperscaler\w*)\b",
    re.IGNORECASE,
)

TRACKING_PARAMS = re.compile(
    r"^(utm_\w+|wt_mc|wt_zmc|fbclid|gclid|mc_cid|mc_eid|ref|source)$", re.I
)
KEEP_DAYS_FOR_DEDUPE = 21


def normalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query) if not TRACKING_PARAMS.match(k)]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


def normalize_title(title: str) -> str:
    title = re.sub(r"\s+-\s+[^-]{2,60}$", "", title)  # Google News appends " - Publisher"
    return re.sub(r"[^\w]+", " ", title.lower()).strip()


def item_id(url: str) -> str:
    return hashlib.sha1(normalize_url(url).encode("utf-8")).hexdigest()[:16]


def clean_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return " ".join(unescape(text).split())


def entry_datetime(entry: feedparser.FeedParserDict) -> datetime | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    return datetime.fromtimestamp(calendar.timegm(parsed), UTC)


def parse_feed(source: Source, content: bytes, since: datetime) -> list[Item]:
    feed = feedparser.parse(content)
    items: list[Item] = []
    for entry in feed.entries:
        published = entry_datetime(entry)
        link = entry.get("link")
        title = clean_html(entry.get("title", ""))
        if not published or not link or not title or published < since:
            continue
        summary = clean_html(entry.get("summary", ""))[:1000]
        if source.filter and not AI_KEYWORDS.search(f"{title} {summary}"):
            continue
        items.append(
            Item(
                id=item_id(link),
                source=source.id,
                lang=source.lang,
                access=source.access,
                published=published,
                title=title,
                link=link,
                summary=summary,
            )
        )
    return items


def known_ids(data_dir: Path, today: datetime) -> set[str]:
    ids: set[str] = set()
    for day in range(KEEP_DAYS_FOR_DEDUPE):
        path = data_dir / "items" / f"{(today - timedelta(days=day)):%Y-%m-%d}.jsonl"
        if path.exists():
            ids.update(json.loads(line)["id"] for line in path.read_text().splitlines() if line)
    return ids


def collect(
    sources: list[Source],
    settings: Settings,
    data_dir: Path,
    now: datetime | None = None,
    client: httpx.Client | None = None,
) -> dict[str, int | str]:
    """Fetch every source, append unseen items, and return items per source."""
    now = now or datetime.now(UTC)
    since = now - timedelta(days=settings.window_days)
    seen = known_ids(data_dir, now)
    stats: dict[str, int | str] = {}
    new_items: list[Item] = []
    own_client = client is None
    client = client or httpx.Client(
        timeout=25, follow_redirects=True, headers={"User-Agent": settings.user_agent}
    )
    try:
        for source in sources:
            try:
                response = client.get(source.url)
                response.raise_for_status()
                items = parse_feed(source, response.content, since)
            except (httpx.HTTPError, ValueError) as error:
                # One broken feed must not stop the run.
                log.warning("source %s failed: %s", source.id, error)
                stats[source.id] = f"error: {error}"
                continue
            fresh = [i for i in items if i.id not in seen]
            seen.update(i.id for i in fresh)
            new_items.extend(fresh)
            stats[source.id] = len(fresh)
    finally:
        if own_client:
            client.close()

    items_dir = data_dir / "items"
    items_dir.mkdir(parents=True, exist_ok=True)
    with (items_dir / f"{now:%Y-%m-%d}.jsonl").open("a", encoding="utf-8") as handle:
        for item in new_items:
            handle.write(item.model_dump_json() + "\n")

    reports_dir = data_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report = {"run": now.isoformat(), "new_items": len(new_items), "sources": stats}
    (reports_dir / f"collect-{now:%Y-%m-%d}.json").write_text(json.dumps(report, indent=2) + "\n")
    return stats


def load_window(data_dir: Path, now: datetime, days: int) -> list[Item]:
    """Items published within `days` before `now`, without duplicate URLs or titles."""
    since = now - timedelta(days=days)
    by_id: dict[str, Item] = {}
    titles: set[str] = set()
    for day in range(days + 2):
        path = data_dir / "items" / f"{(now - timedelta(days=day)):%Y-%m-%d}.jsonl"
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line:
                continue
            item = Item.model_validate_json(line)
            key = normalize_title(item.title)
            if item.published < since or item.id in by_id or key in titles:
                continue
            by_id[item.id] = item
            titles.add(key)
    return sorted(by_id.values(), key=lambda i: i.published, reverse=True)
