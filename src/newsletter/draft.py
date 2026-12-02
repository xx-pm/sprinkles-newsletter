"""Stage 2: score, select, write, and check one issue."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from newsletter.articles import ArticleText, fetch_article
from newsletter.collect import load_window
from newsletter.config import Settings, Source, load_prompt
from newsletter.llm import LLM, LLMError
from newsletter.models import (
    Area,
    CheckResult,
    Issue,
    IssueItem,
    IssueNumber,
    Item,
    ItemScore,
    NumberDraft,
    ScoreBatch,
    Selection,
    SourceRef,
    StoryDraft,
    StoryPick,
    Subjects,
)

if TYPE_CHECKING:
    from pathlib import Path

    import httpx

log = logging.getLogger(__name__)

MIN_SCORE = 5
MAX_ITEMS_FOR_SELECTION = 80
MAX_SOURCES_PER_STORY = 4
NUMBER = re.compile(r"\d[\d.,]*\d|\d")
# Dates such as 2.12.2026, 28.11. or 2026-12-02. They are left to the model check, because
# the sources often write them differently ("2. Dezember 2026").
DATE = re.compile(
    r"\b(?:0?[1-9]|[12]\d|3[01])\.(?:0?[1-9]|1[0-2])\.(?:\d{4}\b|\d{2}\b)?|\b\d{4}-\d{2}-\d{2}\b"
)


class IssueBlocked(RuntimeError):
    """Too few verified stories. Nothing must be sent."""


def prompt(name: str, **values: str) -> str:
    text = (
        load_prompt(name)
        .replace("{audience}", load_prompt("audience"))
        .replace("{style}", load_prompt("style"))
    )
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def next_friday(today: date) -> date:
    return today + timedelta(days=(4 - today.weekday()) % 7)


def issue_key(send: date) -> str:
    year, week, _ = send.isocalendar()
    return f"{year}-W{week:02d}"


def numbers_in(text: str) -> set[str]:
    """Digits of every number with at least two digits, separators removed.

    "1,25", "1.25" and "125" all become "125", so German and English formats match.
    """
    found = set()
    for match in NUMBER.findall(DATE.sub(" ", text)):
        digits = re.sub(r"\D", "", match)
        if len(digits) >= 2:
            found.add(digits.lstrip("0") or "0")
    return found


def unsupported_numbers(written: str, sources: str) -> set[str]:
    return numbers_in(written) - numbers_in(sources)


def is_blocked(item: Item, blocklist: list[str]) -> bool:
    text = f"{item.title} {item.summary}".lower()
    return any(term.lower() in text for term in blocklist)


def describe(item: Item, score: ItemScore | None = None) -> str:
    rating = f" | score {score.score} {score.area}" if score else ""
    return (
        f"- id: {item.id} | source: {item.source} | access: {item.access} | "
        f"{item.published:%Y-%m-%d}{rating}\n  title: {item.title}\n  teaser: {item.summary[:300]}"
    )


def source_block(articles: list[ArticleText]) -> str:
    parts = []
    for article in articles:
        kind = "full text" if article.full else "teaser only"
        parts.append(
            f'<source id="{article.item.id}" name="{article.item.source}" ({kind})>\n'
            f"Title: {article.item.title}\nURL: {article.url}\n\n{article.text}\n</source>"
        )
    return "\n\n".join(parts)


class Drafter:
    def __init__(
        self,
        settings: Settings,
        sources: list[Source],
        llm: LLM,
        http: httpx.Client,
    ) -> None:
        self.settings = settings
        self.sources = {s.id: s for s in sources}
        self.llm = llm
        self.http = http
        self.log: dict[str, list[str]] = {"dropped": [], "notes": []}
        self.used_ids: set[str] = set()  # items behind the stories in the issue

    # --- steps --------------------------------------------------------------

    def score(self, items: list[Item]) -> dict[str, ItemScore]:
        scores: dict[str, ItemScore] = {}
        size = self.settings.scoring_batch_size
        for start in range(0, len(items), size):
            batch = items[start : start + size]
            result = self.llm.structured(
                "score",
                prompt("score"),
                "\n".join(describe(i) for i in batch),
                ScoreBatch,
                effort="low",
            )
            known = {i.id for i in batch}
            scores.update({s.id: s for s in result.scores if s.id in known})
        return scores

    def select(self, items: list[Item], scores: dict[str, ItemScore]) -> Selection:
        ranked = sorted(
            (i for i in items if i.id in scores and scores[i.id].area != "none"),
            key=lambda i: scores[i.id].score,
            reverse=True,
        )
        top = [i for i in ranked if scores[i.id].score >= MIN_SCORE][:MAX_ITEMS_FOR_SELECTION]
        return self.llm.structured(
            "select",
            prompt("select", candidates=str(self.settings.candidates_per_area)),
            "\n".join(describe(i, scores[i.id]) for i in top),
            Selection,
            effort="high",
        )

    def articles_for(self, ids: list[str], by_id: dict[str, Item]) -> list[ArticleText]:
        items = [by_id[i] for i in ids if i in by_id and by_id[i].access != "hint"]
        return [fetch_article(i, self.settings, self.http) for i in items[:MAX_SOURCES_PER_STORY]]

    def verify(self, step: str, written: str, articles: list[ArticleText]) -> list[str]:
        sources = "\n".join(a.text for a in articles)
        problems = [
            f"figure {n} not found in sources"
            for n in sorted(unsupported_numbers(written, sources))
        ]
        if problems:
            return problems  # cheap check first; no model call needed
        check = self.llm.structured(
            step,
            load_prompt("check"),
            f"{source_block(articles)}\n\n<item>\n{written}\n</item>",
            CheckResult,
            effort="medium",
        )
        return [] if check.supported else check.problems or ["check failed without reason"]

    def refs(self, ids: list[str], articles: list[ArticleText]) -> list[SourceRef]:
        refs = []
        for article in articles:
            if article.item.id in ids and article.text:
                source = self.sources.get(article.item.source)
                refs.append(
                    SourceRef(
                        name=source.name if source else article.item.source,
                        url=article.url,
                        lang=article.item.lang,
                    )
                )
        return refs

    def write_story(self, pick: StoryPick, by_id: dict[str, Item]) -> IssueItem | None:
        ordered = [pick.primary_id, *[i for i in pick.item_ids if i != pick.primary_id]]
        articles = [a for a in self.articles_for(ordered, by_id) if a.text]
        if not any(a.full for a in articles) and len(articles) < 2:
            self.log["dropped"].append(f"{pick.title}: no readable source")
            return None
        try:
            draft = self.llm.structured(
                "write", prompt("write"), source_block(articles), StoryDraft, effort="high"
            )
            used = [a for a in articles if a.item.id in draft.source_ids] or articles
            written = draft.model_dump_json(include={"de", "en"})
            problems = self.verify("check", written, used)
        except LLMError as error:
            self.log["dropped"].append(f"{pick.title}: {error}")
            return None
        if problems:
            self.log["dropped"].append(f"{pick.title}: {'; '.join(problems)}")
            return None
        refs = self.refs([a.item.id for a in used], used)
        if not refs:
            self.log["dropped"].append(f"{pick.title}: no source link")
            return None
        self.used_ids.update(pick.item_ids)
        return IssueItem(area=pick.area, de=draft.de, en=draft.en, sources=refs)

    def write_area(
        self, area: Area, picks: list[StoryPick], by_id: dict[str, Item]
    ) -> list[IssueItem]:
        written: list[IssueItem] = []
        for pick in picks[: self.settings.candidates_per_area]:
            if len(written) == self.settings.per_area:
                break
            story = self.write_story(pick.model_copy(update={"area": area}), by_id)
            if story:
                written.append(story)
        return written

    def write_number(self, ids: list[str], by_id: dict[str, Item]) -> IssueNumber | None:
        articles = [a for a in self.articles_for(ids, by_id) if a.full]
        if not articles:
            self.log["notes"].append("number of the week: no readable source")
            return None
        try:
            draft = self.llm.structured(
                "number", prompt("number"), source_block(articles), NumberDraft, effort="high"
            )
            used = [a for a in articles if a.item.id in draft.source_ids] or articles
            problems = self.verify("check", draft.model_dump_json(exclude={"source_ids"}), used)
        except LLMError as error:
            self.log["notes"].append(f"number of the week: {error}")
            return None
        if problems:
            self.log["notes"].append(f"number of the week dropped: {'; '.join(problems)}")
            return None
        return IssueNumber(
            **draft.model_dump(exclude={"source_ids"}),
            sources=self.refs([a.item.id for a in used], used),
        )

    def subjects(self, week: int, business: list[IssueItem], tech: list[IssueItem]) -> Subjects:
        names = self.settings.brand.name
        lines = [
            f"German name: {names['de']} · KW {week}",
            f"English name: {names['en']} · CW {week}",
        ]
        lines += [f"- {s.de.headline} / {s.en.headline}" for s in [*business, *tech]]
        return self.llm.structured(
            "subjects",
            prompt("subjects"),
            "\n".join(lines),
            Subjects,
            effort="low",
            max_tokens=2000,
        )

    # --- whole issue --------------------------------------------------------

    def run(self, data_dir: Path, now: datetime | None = None) -> Issue:
        now = now or datetime.now(UTC)
        items = [
            i
            for i in load_window(data_dir, now, self.settings.window_days)
            if not is_blocked(i, self.settings.blocklist)
        ]
        if not items:
            raise IssueBlocked("no items in the window; did collect run?")
        by_id = {i.id: i for i in items}
        scores = self.score(items)
        selection = self.select(items, scores)
        business = self.write_area("business", selection.business, by_id)
        tech = self.write_area("tech", selection.tech, by_id)
        for area, stories in (("business", business), ("tech", tech)):
            if len(stories) < self.settings.min_per_area:
                raise IssueBlocked(f"only {len(stories)} verified {area} stories")
        # The number of the week must not repeat a story of the issue.
        candidates = [i for i in selection.number_candidates if i not in self.used_ids]
        number = self.write_number(candidates, by_id)
        send = next_friday(now.date())
        week = send.isocalendar().week
        subjects = self.subjects(week, business, tech)
        return Issue(
            key=issue_key(send),
            week=week,
            send_date=send.isoformat(),
            period_start=(now - timedelta(days=self.settings.window_days)).date().isoformat(),
            period_end=now.date().isoformat(),
            **subjects.model_dump(),
            business=business,
            tech=tech,
            number=number,
            stats={
                "items": len(items),
                "sources": len({i.source for i in items}),
                "scored": len(scores),
                "models": {
                    step: self.settings.model_for(step)
                    for step in ("score", "select", "write", "number", "check", "subjects")
                },
                "llm_calls": self.llm.usage.calls,
                "input_tokens": self.llm.usage.input_tokens,
                "output_tokens": self.llm.usage.output_tokens,
            },
        )

    def report(self) -> str:
        return json.dumps(
            {**self.log, "usage": self.llm.usage.__dict__}, indent=2, ensure_ascii=False
        )
