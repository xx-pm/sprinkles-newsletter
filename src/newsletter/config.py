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


class Source(BaseModel):
    id: str
    name: str
    url: str
    lang: Lang
    area: Literal["business", "tech", "both"]
    filter: bool
    access: Access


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
    send_time: str = "08:00"  # Friday, Europe/Berlin


class Settings(BaseModel):
    models: dict[ModelRole, str]
    steps: dict[str, ModelRole] = {}
    structured_outputs: bool = True
    window_days: int = 7
    per_area: int = 3
    candidates_per_area: int = 7
    min_per_area: int = 2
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


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
