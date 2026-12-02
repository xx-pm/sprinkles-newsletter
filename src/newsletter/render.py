"""Stage 3: render an issue as Markdown, HTML email, and plain text per language."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from jinja2 import Environment, FileSystemLoader, select_autoescape

from newsletter.config import SECTIONS, TEMPLATES_DIR, Lang, Settings

if TYPE_CHECKING:
    from pathlib import Path

    from newsletter.models import Issue, IssueItem, QuickLink

LABELS: dict[Lang, dict[str, str]] = {
    "de": {
        "take": "Mein Take",
        "monday": "Wochenstart",
        "friday": "Wochen-tl;dr",
        "top": "🔭 Top-Thema",
        "market": "🏢 Markt & Unternehmen",
        "sovereign": "☁️ Souveräne Cloud & KI",
        "regulation": "⚖️ Regulierung & Sicherheit",
        "tech": "🛠️ Technik & Tools",
        "leadership": "🧭 Führung & Karriere",
        "calendar": "📅 Diese Woche wichtig",
        "quick": "⚡ Quick Links",
        "number": "🔢 Zahl der Woche",
        "for_you": "Für dich",
        "minutes": "{n} Min. Lesezeit",
        "paywall": "Paywall",
        "source": "Quelle",
        "sources": "Quellen",
        "week": "KW",
        "read_time": "{n} Minuten Lesezeit",
        "other_lang": "Read in English",
        "web": "Im Browser lesen",
        "unsubscribe": "Abmelden",
        "imprint": "Impressum",
        "forwarded": "Wurde dir Sprinkles weitergeleitet? Hier anmelden",
        "reply": "Fragen oder Hinweise? Antworte einfach auf diese Mail.",
        "made": "Gesammelt aus {sources} Quellen mit {items} KI-Meldungen, ausgewählt und geschrieben "
        "mit KI, jede Zahl gegen den Artikeltext geprüft.",
        "lang_suffix": " (englisch)",
    },
    "en": {
        "take": "My take",
        "monday": "Week start",
        "friday": "Week’s tl;dr",  # noqa: RUF001 - typographic apostrophe on purpose
        "top": "🔭 Top story",
        "market": "🏢 Market and companies",
        "sovereign": "☁️ Sovereign cloud and AI",
        "regulation": "⚖️ Regulation and security",
        "tech": "🛠️ Technology and tools",
        "leadership": "🧭 Leadership and career",
        "calendar": "📅 This week",
        "quick": "⚡ Quick links",
        "number": "🔢 Number of the week",
        "for_you": "For you",
        "minutes": "{n} minute read",
        "paywall": "Paywall",
        "source": "Source",
        "sources": "Sources",
        "week": "CW",
        "read_time": "{n}-minute read",
        "other_lang": "Auf Deutsch lesen",
        "web": "View in browser",
        "unsubscribe": "Unsubscribe",
        "imprint": "Imprint",
        "forwarded": "Was Sprinkles forwarded to you? Sign up here",
        "reply": "Questions or tips? Just reply to this email.",
        "made": "Collected from {sources} sources with {items} AI news items, selected and written "
        "with AI, every figure checked against the article text.",
        "lang_suffix": " (German)",
    },
}

WEEKDAYS_DE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
MONTHS_DE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
             "September", "Oktober", "November", "Dezember"]  # fmt: skip


def format_date(value: str, lang: Lang) -> str:
    day = date.fromisoformat(value)
    if lang == "de":
        return f"{day.day}. {MONTHS_DE[day.month - 1]} {day.year}"
    return f"{day:%B} {day.day}, {day.year}"


def format_short_date(value: str, lang: Lang) -> str:
    """Weekday and date for the calendar: "Di, 15.12." or "Tue, Dec 15"."""
    day = date.fromisoformat(value)
    if lang == "de":
        return f"{WEEKDAYS_DE[day.weekday()]}, {day.day:02d}.{day.month:02d}."
    return f"{day:%a, %b} {day.day}"


def label(entry: IssueItem | QuickLink, lang: Lang) -> str:
    """The TLDR-style label after a headline: reading time or paywall, empty if unknown."""
    labels = LABELS[lang]
    if entry.paywall:
        return f" ({labels['paywall']})"
    if entry.minutes:
        return f" ({labels['minutes'].format(n=entry.minutes)})"
    return ""


def sections(issue: Issue, lang: Lang) -> list[tuple[str, list[IssueItem]]]:
    """Full stories grouped under their section titles, in reading order."""
    labels = LABELS[lang]
    if issue.edition == "monday":
        return [(labels["top"], issue.stories)] if issue.stories else []
    groups = []
    for section in SECTIONS:
        items = [s for s in issue.stories if s.section == section]
        if items:
            groups.append((labels[section], items))
    return groups


def environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        autoescape=select_autoescape(enabled_extensions=("html.j2",), default_for_string=False),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    env.filters["date"] = format_date
    env.filters["short_date"] = format_short_date
    # Keep emojis in the subject readable in the Markdown front matter.
    env.policies["json.dumps_kwargs"] = {"ensure_ascii": False}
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
        "edition": labels[issue.edition],
        "read_time": labels["read_time"].format(n=settings.editions[issue.edition].read_minutes),
        "sections": sections(issue, lang),
        "label": lambda entry: label(entry, lang),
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
