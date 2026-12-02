"""Stage 3: render an issue as Markdown, HTML email, and plain text per language."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from jinja2 import Environment, FileSystemLoader, select_autoescape

from newsletter.config import TEMPLATES_DIR, Lang, Settings

if TYPE_CHECKING:
    from pathlib import Path

    from newsletter.models import Issue

LABELS: dict[Lang, dict[str, str]] = {
    "de": {
        "take": "Mein Take",
        "business": "Business & Markt",
        "tech": "Technik & Tools",
        "number": "Zahl der Woche",
        "what": "Was passiert ist",
        "meaning": "Was das für dich heißt",
        "source": "Quelle",
        "sources": "Quellen",
        "week": "KW",
        "read_time": "3 Minuten Lesezeit",
        "other_lang": "Read in English",
        "web": "Im Browser lesen",
        "unsubscribe": "Abmelden",
        "imprint": "Impressum",
        "made": "Gesammelt aus {sources} Quellen mit {items} KI-Meldungen der letzten sieben Tage, "
        "ausgewählt und geschrieben mit KI, jede Zahl gegen den Artikeltext geprüft.",
        "lang_suffix": " (englisch)",
    },
    "en": {
        "take": "My take",
        "business": "Business and market",
        "tech": "Technology and tools",
        "number": "Number of the week",
        "what": "What happened",
        "meaning": "What it means for you",
        "source": "Source",
        "sources": "Sources",
        "week": "CW",
        "read_time": "3-minute read",
        "other_lang": "Auf Deutsch lesen",
        "web": "View in browser",
        "unsubscribe": "Unsubscribe",
        "imprint": "Imprint",
        "made": "Collected from {sources} sources with {items} AI news items from the last seven days, "
        "selected and written with AI, every figure checked against the article text.",
        "lang_suffix": " (German)",
    },
}

MONTHS_DE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
             "September", "Oktober", "November", "Dezember"]  # fmt: skip


def format_date(value: str, lang: Lang) -> str:
    day = date.fromisoformat(value)
    if lang == "de":
        return f"{day.day}. {MONTHS_DE[day.month - 1]} {day.year}"
    return f"{day:%B} {day.day}, {day.year}"


def environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        autoescape=select_autoescape(enabled_extensions=("html.j2",), default_for_string=False),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["date"] = format_date
    return env


def context(issue: Issue, settings: Settings, lang: Lang, test: bool) -> dict[str, object]:
    labels = LABELS[lang]
    return {
        "issue": issue,
        "lang": lang,
        "l": labels,
        "name": settings.brand.name[lang],
        "author": settings.brand.author,
        "links": settings.brand.links,
        "subject": issue.subject_de if lang == "de" else issue.subject_en,
        "preheader": issue.preheader_de if lang == "de" else issue.preheader_en,
        "take": issue.take_de if lang == "de" else issue.take_en,
        "made": labels["made"].format(
            sources=issue.stats.get("sources", "?"), items=issue.stats.get("items", "?")
        ),
        "test": test,
    }


def render_issue(issue: Issue, settings: Settings, out_dir: Path, test: bool = False) -> list[Path]:
    env = environment()
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for lang in ("de", "en"):
        ctx = context(issue, settings, lang, test)
        for template, suffix in (
            ("issue.md.j2", "md"),
            ("email.html.j2", "html"),
            ("email.txt.j2", "txt"),
        ):
            path = out_dir / f"{issue.key}.{lang}.{suffix}"
            path.write_text(env.get_template(template).render(ctx), encoding="utf-8")
            written.append(path)
    return written
