"""End-to-end run of draft and render with a fake model and fake web pages."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from newsletter.collect import item_id
from newsletter.config import CalendarEntry, load_sources
from newsletter.draft import Drafter, IssueBlocked
from newsletter.llm import Usage
from newsletter.models import (
    CheckResult,
    Item,
    ItemScore,
    NumberDraft,
    QuickDraft,
    QuickText,
    ScoreBatch,
    Selection,
    StoryDraft,
    StoryPick,
    Subjects,
    WrittenText,
)
from newsletter.render import render_issue

from .conftest import NOW

SUNDAY = datetime(2026, 12, 6, 14, 0, tzinfo=UTC)

# key: (section, title, figure in the source)
STORIES = {
    "m1": ("market", "Studie: 37 Prozent wechseln wegen KI", "37"),
    "m2": ("market", "Sicherheitsfirmen melden 72 Prozent mehr Fälle", "72"),
    "m3": ("market", "OpenAI sucht 20 Milliarden", "20"),
    "m4": ("market", "Bitkom: 44 Prozent nutzen KI", "44"),
    "s1": ("sovereign", "STACKIT gewinnt 124 Behörden", "124"),
    "s2": ("sovereign", "Mistral eröffnet Rechenzentrum mit 55 Megawatt", "55"),
    "r1": ("regulation", "AI Act: 30 Pflichten für Betreiber", "30"),
    "r2": ("regulation", "BSI zählt 15 neue Lücken", "15"),
    "t1": ("tech", "AWS Quick bekommt 500 Funktionen", "500"),
    "t2": ("tech", "Amazon Ergo mit 88 Milliarden Parametern", "88"),
    "l1": ("leadership", "64 Prozent der CIOs bauen Teams um", "64"),
    "q1": ("tech", "Python-Checker mit 12 Regeln", "12"),
    "q2": ("market", "Startup sammelt 33 Millionen", "33"),
}
INVENTED = "m2"  # the fake writer puts a figure into this story that the source lacks


def url(key: str) -> str:
    return f"https://news.example/{key}"


def key_of(source_id: str) -> str:
    return next(k for k in STORIES if item_id(url(k)) == source_id)


def article_html(key: str) -> str:
    _, title, figure = STORIES[key]
    body = (
        f"{title}. Die Zahl {figure} stammt aus der Quelle. " + "Weiterer Kontext zum Thema. " * 40
    )
    return f"<html><body><article><h1>{title}</h1><p>{body}</p></article></body></html>"


class FakeLLM:
    def __init__(self) -> None:
        self.usage = Usage()

    def structured(self, step, system, prompt, schema, effort="medium", max_tokens=16000):  # noqa: ARG002
        self.usage.calls += 1
        ids = re.findall(r"id: (\w+)", prompt)
        if schema is ScoreBatch:
            return ScoreBatch(
                scores=[
                    ItemScore(id=i, score=8, section=STORIES[key_of(i)][0], reason="x") for i in ids
                ]
            )
        if schema is Selection:
            picks = [
                StoryPick(
                    title=key_of(i), section=STORIES[key_of(i)][0], item_ids=[i], primary_id=i
                )
                for i in ids
            ]
            # m4 becomes a quick link, so the number of the week must come from m2 (dropped story).
            return Selection(
                stories=picks, number_candidates=[item_id(url("m4")), item_id(url("m2"))]
            )
        if schema is Subjects:
            return Subjects(subject_de="KW 49: Test 🤖", subject_en="CW 49: Test 🤖")
        source_id = re.search(r'<source id="(\w+)"', prompt).group(1)
        key = key_of(source_id)
        _, title, figure = STORIES[key]
        if schema is StoryDraft:
            shown = "99" if key == INVENTED else figure
            text = WrittenText(
                headline=title, what=f"Es geht um {shown} Prozent. Mehr dazu.", meaning="Prüfe das."
            )
            return StoryDraft(de=text, en=text, source_ids=[source_id])
        if schema is QuickDraft:
            text = QuickText(headline=title, line=f"Es geht um {figure}.")
            return QuickDraft(de=text, en=text, source_ids=[source_id])
        if schema is NumberDraft:
            return NumberDraft(figure_de=f"{figure} %", figure_en=f"{figure}%", text_de="nutzen KI.",
                               text_en="use AI.", source_ids=[source_id])  # fmt: skip
        if schema is CheckResult:
            return CheckResult(supported=True, problems=[])
        raise AssertionError(f"unexpected schema {schema}")


def write_items(data_dir, now: datetime) -> None:
    items_dir = data_dir / "items"
    items_dir.mkdir(parents=True)
    lines = []
    for n, (key, (_, title, _)) in enumerate(STORIES.items()):
        item = Item(id=item_id(url(key)), source="heise", lang="de", access="full",
                    published=now - timedelta(hours=n + 1), title=title, link=url(key), summary=title)  # fmt: skip
        lines.append(item.model_dump_json())
    (items_dir / f"{now:%Y-%m-%d}.jsonl").write_text("\n".join(lines) + "\n")


def http_client() -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        key = str(request.url).rsplit("/", 1)[-1]
        return httpx.Response(200, text=article_html(key), headers={"content-type": "text/html"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def drafter(settings, calendar=None) -> Drafter:
    return Drafter(settings, load_sources(), FakeLLM(), http_client(), calendar=calendar or [])


def test_friday_issue_follows_the_sections(tmp_path, settings) -> None:
    write_items(tmp_path, NOW)
    run = drafter(settings)
    issue = run.run(tmp_path, NOW)

    assert issue.key == "2026-W49-fri" and issue.edition == "friday"
    assert issue.send_date == "2026-12-04"
    assert [s.section for s in issue.stories] == [
        "market", "market", "sovereign", "sovereign", "regulation", "regulation", "tech", "tech",
        "leadership",
    ]  # fmt: skip
    assert [s.de.headline for s in issue.stories[:2]] == [STORIES["m1"][1], STORIES["m3"][1]]
    assert any("99" in d and "not found" in d for d in run.log["dropped"])
    assert [q.de.headline for q in issue.quick_links] == [STORIES[k][1] for k in ("m4", "q1", "q2")]
    assert issue.number and issue.number.figure_de == "72 %"  # not 44 %, m4 is a quick link
    assert issue.preheader_de == "Es geht um 37 Prozent."
    assert issue.stories[0].minutes == 1 and not issue.stories[0].paywall
    assert item_id(url("m1")) in issue.used_ids

    paths = render_issue(issue, settings, tmp_path / "out", test=True)
    assert len(paths) == 6
    html = (tmp_path / "out" / "2026-W49-fri.de.html").read_text()
    assert "Für dich" in html and "Testausgabe" in html and "Souveräne Cloud" in html
    assert "(1 Min. Lesezeit)" in html and "Quick Links" in html
    md = (tmp_path / "out" / "2026-W49-fri.en.md").read_text()
    assert md.startswith("---\nissue: 2026-W49-fri\nedition: friday\nlang: en")
    assert "## 🔢 Number of the week: 72%" in md
    assert "→ **For you:** Prüfe das." in md


def test_monday_issue_skips_friday_stories_and_shows_the_week(tmp_path, settings) -> None:
    write_items(tmp_path, SUNDAY)
    friday = tmp_path / "issues" / "2026-W49-fri"
    friday.mkdir(parents=True)
    friday.joinpath("issue.json").write_text(
        json.dumps({"send_date": "2026-12-04", "used_ids": [item_id(url("m1"))]})
    )
    calendar = [
        CalendarEntry(
            date=day,
            title_de=f"Termin {day}",
            title_en=f"Date {day}",
            why_de="Wichtig.",
            why_en="Matters.",
            source="https://x.de",
        )
        for day in ("2026-12-08", "2026-12-15")
    ]
    issue = drafter(settings, calendar).run(tmp_path, SUNDAY)

    assert issue.key == "2026-W50-mon" and issue.send_date == "2026-12-07"
    assert [s.de.headline for s in issue.stories] == [STORIES["m3"][1]]  # m1 ran on Friday
    assert len(issue.quick_links) == 5
    assert [e.date for e in issue.calendar] == ["2026-12-08"]
    assert issue.number is None

    render_issue(issue, settings, tmp_path / "out")
    md = (tmp_path / "out" / "2026-W50-mon.de.md").read_text()
    assert "Wochenstart" in md and "## 🔭 Top-Thema" in md
    assert "## 📅 Diese Woche wichtig" in md and "**Di, 08.12.** [Termin 2026-12-08]" in md


def test_draft_blocks_when_too_few_stories(tmp_path, settings) -> None:
    write_items(tmp_path, NOW)
    friday = settings.editions["friday"].model_copy(update={"min_stories": 10})
    settings = settings.model_copy(update={"editions": {**settings.editions, "friday": friday}})
    with pytest.raises(IssueBlocked):
        drafter(settings).run(tmp_path, NOW)
