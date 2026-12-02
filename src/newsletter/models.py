"""Data models shared by the pipeline stages."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from newsletter.config import Access, CalendarEntry, Edition, Lang, Section


class Item(BaseModel):
    """One news entry from a feed."""

    id: str
    source: str
    lang: Lang
    access: Access
    published: datetime
    title: str
    link: str
    summary: str = ""


# --- Model outputs (structured) -------------------------------------------------
# Kept free of numeric constraints so the JSON schema works with structured outputs.


class ItemScore(BaseModel):
    id: str
    score: int = Field(description="Relevance from 0 (irrelevant) to 10 (must read)")
    section: Literal["market", "sovereign", "regulation", "tech", "leadership", "none"]
    reason: str = Field(description="At most 15 words")


class ScoreBatch(BaseModel):
    scores: list[ItemScore]


class StoryPick(BaseModel):
    title: str = Field(description="Working title of the story in English")
    section: Section
    item_ids: list[str] = Field(description="All item ids that report this story")
    primary_id: str = Field(description="The item closest to the primary source")


class Selection(BaseModel):
    stories: list[StoryPick] = Field(description="All picked stories, best first")
    number_candidates: list[str] = Field(
        description="Item ids that contain a strong figure for 'number of the week'"
    )


class WrittenText(BaseModel):
    headline: str
    what: str = Field(description="Summary of what happened, two to four short sentences")
    meaning: str = Field(description="What it means for an IT leader, one sentence")


class StoryDraft(BaseModel):
    de: WrittenText
    en: WrittenText
    source_ids: list[str] = Field(description="Item ids whose text supports the item")


class QuickText(BaseModel):
    headline: str
    line: str = Field(description="One sentence")


class QuickDraft(BaseModel):
    de: QuickText
    en: QuickText
    source_ids: list[str] = Field(description="Item ids whose text supports the link")


class NumberDraft(BaseModel):
    figure_de: str = Field(description="The figure as shown in German, for example '44 %'")
    figure_en: str = Field(description="The figure as shown in English, for example '44%'")
    text_de: str
    text_en: str
    source_ids: list[str]


class CheckResult(BaseModel):
    supported: bool = Field(description="True if every claim is backed by the source texts")
    problems: list[str] = Field(description="Claims that the sources do not support")


class Subjects(BaseModel):
    subject_de: str
    subject_en: str


# --- Issue ------------------------------------------------------------------------


class SourceRef(BaseModel):
    name: str
    url: str
    lang: Lang


class IssueItem(BaseModel):
    section: Section
    de: WrittenText
    en: WrittenText
    sources: list[SourceRef]
    minutes: int | None = None  # reading time of the primary source
    paywall: bool = False


class QuickLink(BaseModel):
    de: QuickText
    en: QuickText
    sources: list[SourceRef]
    minutes: int | None = None
    paywall: bool = False


class IssueNumber(BaseModel):
    figure_de: str
    figure_en: str
    text_de: str
    text_en: str
    sources: list[SourceRef]


class Issue(BaseModel):
    key: str = Field(description="ISO week and edition, for example 2026-W51-mon")
    edition: Edition
    week: int
    send_date: str
    period_start: str
    period_end: str
    subject_de: str
    subject_en: str
    preheader_de: str
    preheader_en: str
    take_de: str = ""
    take_en: str = ""
    stories: list[IssueItem]  # in reading order
    quick_links: list[QuickLink] = []
    calendar: list[CalendarEntry] = []
    number: IssueNumber | None = None
    used_ids: list[str] = []  # items behind the issue, so the next issue does not repeat them
    stats: dict[str, int | float | str | dict[str, str]] = {}
