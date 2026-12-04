"""Stage 2: score, select, write, and check one issue."""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from newsletter.articles import ArticleText, fetch_article
from newsletter.collect import load_window
from newsletter.config import (
    SECTIONS,
    CalendarEntry,
    Edition,
    EditionConfig,
    Settings,
    Source,
    load_calendar,
    load_prompt,
)
from newsletter.llm import LLM, LLMError
from newsletter.models import (
    CheckResult,
    Issue,
    IssueItem,
    IssueNumber,
    Item,
    ItemScore,
    NumberDraft,
    QuickDraft,
    QuickLink,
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
MAX_ITEMS_FOR_SELECTION = 90
MAX_SUBJECT_CHARS = 90
MAX_SOURCES_PER_STORY = 4
WORDS_PER_MINUTE = 230
MAX_CALENDAR_ENTRIES = 5
NUMBER = re.compile(r"\d[\d.,]*\d|\d")
# Dates such as 2.12.2026, 28.11. or 2026-12-02. They are left to the model check, because
# the sources often write them differently ("2. Dezember 2026").
DATE = re.compile(
    r"\b(?:0?[1-9]|[12]\d|3[01])\.(?:0?[1-9]|1[0-2])\.(?:\d{4}\b|\d{2}\b)?|\b\d{4}-\d{2}-\d{2}\b"
)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ0-9„“\"])")
# Tokens that end with a period without ending a sentence ("4,2 Mio. Euro", "z. B. SAP").
ABBREVIATIONS = {
    "mio.", "mrd.", "bio.", "tsd.", "z.", "b.", "u.", "a.", "bzw.", "ca.", "dr.", "prof.",
    "nr.", "inc.", "corp.", "ltd.", "co.", "e.", "v.", "mr.", "ms.", "st.", "vs.", "jan.",
    "feb.", "aug.", "sep.", "sept.", "okt.", "oct.", "nov.", "dez.", "dec.", "u.s.",
}  # fmt: skip


def fit_subject(subject: str) -> str:
    """Drop topics from the end until the subject fits; the top story comes first."""
    while len(subject) > MAX_SUBJECT_CHARS and ", " in subject:
        subject = subject.rsplit(", ", 1)[0]
    return subject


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


def default_edition(today: date) -> Edition:
    """The edition whose send day comes next, counting today: Sunday drafts Monday's issue."""
    to_monday = (0 - today.weekday()) % 7
    to_friday = (4 - today.weekday()) % 7
    return "monday" if to_monday < to_friday else "friday"


def next_send(today: date, edition: Edition, settings: Settings) -> date:
    weekday = settings.editions[edition].weekday
    return today + timedelta(days=(weekday - today.weekday()) % 7)


def issue_key(send: date, edition: Edition) -> str:
    year, week, _ = send.isocalendar()
    return f"{year}-W{week:02d}-{'mon' if edition == 'monday' else 'fri'}"


def reading_minutes(words: int) -> int | None:
    return max(1, math.ceil(words / WORDS_PER_MINUTE)) if words else None


def first_sentence(text: str) -> str:
    text = text.strip()
    for match in SENTENCE_END.finditer(text):
        token = text[: match.start()].rsplit(maxsplit=1)[-1].lower()
        if token in ABBREVIATIONS or token[:-1].isdigit():  # "Mio." or "2. Dezember"
            continue
        return text[: match.start()]
    return text


def previously_used(data_dir: Path, key: str, since: date) -> set[str]:
    """Item ids behind recent issues, so the Monday issue does not repeat Friday's stories."""
    used: set[str] = set()
    for path in (data_dir / "issues").glob("*/issue.json"):
        if path.parent.name == key:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("send_date", "") >= since.isoformat():
            used.update(data.get("used_ids") or [])
    return used


def calendar_for(send: date, entries: list[CalendarEntry]) -> list[CalendarEntry]:
    """Entries from the send day to the following Sunday, in date order."""
    end = send + timedelta(days=6 - send.weekday())
    week = [e for e in entries if send <= date.fromisoformat(e.date) <= end]
    return sorted(week, key=lambda e: e.date)[:MAX_CALENDAR_ENTRIES]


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
    rating = f" | score {score.score} {score.section}" if score else ""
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


def plan_text(edition: EditionConfig, candidates: int) -> str:
    """The section counts of an edition, as the selection prompt reads them."""
    lines = []
    for section, count in edition.stories.items():
        name = "any section (the top stories of the week)" if section == "any" else section
        lines.append(f"- {name}: {count} full stories; return up to {candidates} candidates")
    lines.append(
        f"- quick links: {edition.quick_links}; return up to {edition.quick_links + 4} more "
        "stories of any section, best first, after the candidates above"
    )
    return "\n".join(lines)


class Drafter:
    def __init__(
        self,
        settings: Settings,
        sources: list[Source],
        llm: LLM,
        http: httpx.Client,
        calendar: list[CalendarEntry] | None = None,
    ) -> None:
        self.settings = settings
        self.sources = {s.id: s for s in sources}
        self.llm = llm
        self.http = http
        self.calendar = load_calendar() if calendar is None else calendar
        self.log: dict[str, list[str]] = {"dropped": [], "notes": []}
        self.used_ids: set[str] = set()  # items behind the stories in the issue
        self.tried: set[str] = set()  # story titles already written or dropped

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

    def select(
        self, items: list[Item], scores: dict[str, ItemScore], edition: EditionConfig
    ) -> Selection:
        ranked = sorted(
            (i for i in items if i.id in scores and scores[i.id].section != "none"),
            key=lambda i: scores[i.id].score,
            reverse=True,
        )
        top = [i for i in ranked if scores[i.id].score >= MIN_SCORE][:MAX_ITEMS_FOR_SELECTION]
        return self.llm.structured(
            "select",
            prompt("select", plan=plan_text(edition, self.settings.candidates_per_section)),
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

    def label(self, article: ArticleText) -> tuple[int | None, bool]:
        """Reading time and paywall flag of the source a story links first."""
        source = self.sources.get(article.item.source)
        if source and source.paywall:
            return None, True
        return reading_minutes(article.words), False

    def readable(self, pick: StoryPick, by_id: dict[str, Item]) -> list[ArticleText] | None:
        self.tried.add(pick.title)
        ordered = [pick.primary_id, *[i for i in pick.item_ids if i != pick.primary_id]]
        articles = [a for a in self.articles_for(ordered, by_id) if a.text]
        if not any(a.full for a in articles) and len(articles) < 2:
            self.log["dropped"].append(f"{pick.title}: no readable source")
            return None
        return articles

    def write_story(self, pick: StoryPick, by_id: dict[str, Item]) -> IssueItem | None:
        articles = self.readable(pick, by_id)
        if not articles:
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
        minutes, paywall = self.label(used[0])
        return IssueItem(
            section=pick.section,
            de=draft.de,
            en=draft.en,
            sources=refs,
            minutes=minutes,
            paywall=paywall,
        )

    def write_quick(self, pick: StoryPick, by_id: dict[str, Item]) -> QuickLink | None:
        articles = self.readable(pick, by_id)
        if not articles:
            return None
        try:
            draft = self.llm.structured(
                "quick", prompt("quick"), source_block(articles), QuickDraft, effort="medium"
            )
            used = [a for a in articles if a.item.id in draft.source_ids] or articles
            problems = self.verify("check", draft.model_dump_json(include={"de", "en"}), used)
        except LLMError as error:
            self.log["dropped"].append(f"quick link {pick.title}: {error}")
            return None
        if problems:
            self.log["dropped"].append(f"quick link {pick.title}: {'; '.join(problems)}")
            return None
        refs = self.refs([a.item.id for a in used], used)[:1]  # one link, as in TLDR
        if not refs:
            return None
        self.used_ids.update(pick.item_ids)
        minutes, paywall = self.label(used[0])
        return QuickLink(de=draft.de, en=draft.en, sources=refs, minutes=minutes, paywall=paywall)

    def write_stories(
        self, edition: EditionConfig, picks: list[StoryPick], by_id: dict[str, Item]
    ) -> list[IssueItem]:
        """Full stories per section, in the edition's reading order."""
        stories: list[IssueItem] = []
        sections = [s for s in SECTIONS if s in edition.stories]
        if "any" in edition.stories:
            sections = ["any", *sections]  # type: ignore[list-item]
        for section in sections:
            wanted = edition.stories[section]
            pool = [p for p in picks if section == "any" or p.section == section]
            written = 0
            for pick in pool[: self.settings.candidates_per_section]:
                if written == wanted:
                    break
                if pick.title in self.tried:
                    continue
                story = self.write_story(pick, by_id)
                if story:
                    stories.append(story)
                    written += 1
            if written < wanted:
                self.log["notes"].append(f"{section}: {written} of {wanted} stories")
        return stories

    def write_quick_links(
        self, edition: EditionConfig, picks: list[StoryPick], by_id: dict[str, Item]
    ) -> list[QuickLink]:
        links: list[QuickLink] = []
        attempts = 0
        for pick in picks:
            if len(links) == edition.quick_links or attempts == edition.quick_links + 4:
                break
            if pick.title in self.tried or set(pick.item_ids) & self.used_ids:
                continue
            attempts += 1
            link = self.write_quick(pick, by_id)
            if link:
                links.append(link)
        return links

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

    def subjects(self, week: int, stories: list[IssueItem], links: list[QuickLink]) -> Subjects:
        lines = [f"German prefix: KW {week}", f"English prefix: CW {week}", "Stories, top first:"]
        lines += [f"- {s.de.headline} / {s.en.headline}" for s in stories]
        lines += [f"- {q.de.headline} / {q.en.headline}" for q in links]
        subjects = self.llm.structured(
            "subjects",
            prompt("subjects"),
            "\n".join(lines),
            Subjects,
            effort="low",
            max_tokens=2000,
        )
        return Subjects(
            subject_de=fit_subject(subjects.subject_de),
            subject_en=fit_subject(subjects.subject_en),
        )

    # --- whole issue --------------------------------------------------------

    def run(
        self, data_dir: Path, now: datetime | None = None, edition: Edition | None = None
    ) -> Issue:
        now = now or datetime.now(UTC)
        edition = edition or default_edition(now.date())
        config = self.settings.editions[edition]
        send = next_send(now.date(), edition, self.settings)
        key = issue_key(send, edition)
        # Leave out what the issues of the last week already covered.
        repeated = previously_used(data_dir, key, send - timedelta(days=7))
        items = [
            i
            for i in load_window(data_dir, now, config.window_days)
            if not is_blocked(i, self.settings.blocklist) and i.id not in repeated
        ]
        if not items:
            raise IssueBlocked("no items in the window; did collect run?")
        by_id = {i.id: i for i in items}
        scores = self.score(items)
        selection = self.select(items, scores, config)
        picks = [p for p in selection.stories if not set(p.item_ids) & repeated and p.item_ids]
        stories = self.write_stories(config, picks, by_id)
        if len(stories) < config.min_stories:
            raise IssueBlocked(f"only {len(stories)} verified stories, {config.min_stories} needed")
        links = self.write_quick_links(config, picks, by_id)
        if len(links) < config.min_quick_links:
            raise IssueBlocked(
                f"only {len(links)} verified quick links, {config.min_quick_links} needed"
            )
        number = None
        if config.number:
            # The number of the week must not repeat a story of the issue.
            candidates = [i for i in selection.number_candidates if i not in self.used_ids]
            number = self.write_number(candidates, by_id)
        calendar = calendar_for(send, self.calendar) if config.calendar else []
        if config.calendar and not calendar:
            self.log["notes"].append("calendar: no entries for this week in config/calendar.yaml")
        week = send.isocalendar().week
        subjects = self.subjects(week, stories, links)
        return Issue(
            key=key,
            edition=edition,
            week=week,
            send_date=send.isoformat(),
            period_start=(now - timedelta(days=config.window_days)).date().isoformat(),
            period_end=now.date().isoformat(),
            subject_de=subjects.subject_de,
            subject_en=subjects.subject_en,
            preheader_de=first_sentence(stories[0].de.what),
            preheader_en=first_sentence(stories[0].en.what),
            stories=stories,
            quick_links=links,
            calendar=calendar,
            number=number,
            used_ids=sorted(self.used_ids),
            stats={
                "items": len(items),
                "sources": len({i.source for i in items}),
                "scored": len(scores),
                "models": {
                    step: self.settings.model_for(step)
                    for step in ("score", "select", "write", "quick", "number", "check", "subjects")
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
