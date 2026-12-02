"""Load settings and sources from the `config/` directory."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
PROMPTS_DIR = REPO_ROOT / "prompts"
TEMPLATES_DIR = REPO_ROOT / "templates"

Lang = Literal["de", "en"]
Access = Literal["full", "teaser", "hint"]
ModelRole = Literal["fast", "strong"]
# Sections of the Friday issue, in reading order (spec decisions 14 and 16).
Section = Literal["market", "sovereign", "regulation", "tech", "leadership"]
SECTIONS: tuple[Section, ...] = ("market", "sovereign", "regulation", "tech", "leadership")
Edition = Literal["monday", "friday"]


class Source(BaseModel):
    id: str
    name: str
    url: str
    lang: Lang
    area: Literal["business", "tech", "both"]
    filter: bool
    access: Access
    paywall: bool = False  # stories from this source get the label "(Paywall)"


class Brand(BaseModel):
    author: str
    name: dict[Lang, str]
    links: dict[str, str]


class Email(BaseModel):
    """Delivery through Brevo. IDs and addresses are not secret; the API key is (ESP_API_KEY)."""

    lists: dict[Literal["de", "en", "test"], int]
    sender_email: str
    sender_name: str
    reply_to: str
    review: Literal["required", "veto"] = "required"


class EditionConfig(BaseModel):
    """One of the two weekly issues (spec decision 12)."""

    weekday: int  # send day, 0 = Monday, 4 = Friday
    window_days: int  # how far back the issue looks for news
    # Full stories per section, in reading order. "any" takes the best stories of any section.
    stories: dict[Section | Literal["any"], int]
    min_stories: int  # fewer verified full stories stop the issue
    quick_links: int = 5
    min_quick_links: int = 0
    number: bool = False  # number of the week
    calendar: bool = False  # dates of the week from config/calendar.yaml
    read_minutes: int  # shown in the header
    send_time: str = "07:00"  # Europe/Berlin


class Settings(BaseModel):
    models: dict[ModelRole, str]
    steps: dict[str, ModelRole] = {}
    structured_outputs: bool = True
    window_days: int = 7  # how far back `collect` keeps items
    editions: dict[Edition, EditionConfig]
    candidates_per_section: int = (
        4  # stories per section tried in writing; extras replace failed ones
    )
    scoring_batch_size: int = 60
    max_article_chars: int = 12000
    user_agent: str
    brand: Brand
    email: Email
    blocklist: list[str] = []
    boilerplate_markers: list[str] = []

    def model_for(self, step: str) -> str:
        """Model for one pipeline step; steps not listed in `steps` use the strong model.

        NEWSLETTER_MODEL_FAST and NEWSLETTER_MODEL_STRONG override the names, for gateways
        that expose the models under other names.
        """
        role = self.steps.get(step, "strong")
        return os.environ.get(f"NEWSLETTER_MODEL_{role.upper()}") or self.models[role]


def load_settings(path: Path | None = None) -> Settings:
    data = yaml.safe_load((path or CONFIG_DIR / "settings.yaml").read_text(encoding="utf-8"))
    return Settings.model_validate(data)


def load_sources(path: Path | None = None) -> list[Source]:
    data = yaml.safe_load((path or CONFIG_DIR / "sources.yaml").read_text(encoding="utf-8"))
    sources = [Source.model_validate(s) for s in data["sources"]]
    ids = [s.id for s in sources]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"Duplicate source ids: {sorted(duplicates)}")
    return sources


class CalendarEntry(BaseModel):
    """A date for the Monday issue's "this week" block. Kept by hand in config/calendar.yaml."""

    date: str  # ISO date
    title_de: str
    title_en: str
    why_de: str
    why_en: str
    source: str  # link to the primary source of the date


def load_calendar(path: Path | None = None) -> list[CalendarEntry]:
    path = path or CONFIG_DIR / "calendar.yaml"
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [CalendarEntry.model_validate(e) for e in data.get("entries") or []]


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
