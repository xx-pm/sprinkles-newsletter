"""End-to-end run of draft and render with a fake model and fake web pages."""

from __future__ import annotations

import re
from datetime import timedelta

import httpx
import pytest

from newsletter.collect import item_id
from newsletter.config import load_sources
from newsletter.draft import Drafter, IssueBlocked
from newsletter.llm import Usage
from newsletter.models import (
    CheckResult,
    Item,
    ItemScore,
    NumberDraft,
    ScoreBatch,
    Selection,
    StoryDraft,
    StoryPick,
    Subjects,
    WrittenText,
)
from newsletter.render import render_issue

from .conftest import NOW

STORIES = {
    "b1": ("business", "Studie: 37 Prozent wechseln wegen KI", "37"),
    "b2": ("business", "Sicherheitsfirmen melden 72 Prozent mehr Fälle", "72"),
    "b3": ("business", "OpenAI sucht 20 Milliarden", "20"),
    "b4": ("business", "Bitkom: 44 Prozent nutzen KI", "44"),
    "t1": ("tech", "Mistral: Modell mit 124 Millionen Downloads", "124"),
    "t2": ("tech", "Amazon Ergo mit 55 Milliarden aktiven Parametern", "55"),
    "t3": ("tech", "AWS Quick bekommt 500 Funktionen", "500"),
}
INVENTED = "b2"  # the fake writer puts a figure into this story that the source lacks


def url(key: str) -> str:
    return f"https://news.example/{key}"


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
                scores=[ItemScore(id=i, score=8, area="business", reason="x") for i in ids]
            )
        if schema is Selection:
            key_of = {item_id(url(k)): k for k in STORIES}
            picks = {"business": [], "tech": []}
            for i in ids:
                area = STORIES[key_of[i]][0]
                picks[area].append(
                    StoryPick(title=key_of[i], area=area, item_ids=[i], primary_id=i)
                )
            # b4 becomes a story, so the number of the week must come from b2 (dropped story).
            return Selection(**picks, number_candidates=[item_id(url("b4")), item_id(url("b2"))])
        source_id = re.search(r'<source id="(\w+)"', prompt).group(1)
        key = next(k for k in STORIES if item_id(url(k)) == source_id)
        _, title, figure = STORIES[key]
        if schema is StoryDraft:
            shown = "99" if key == INVENTED else figure
            text = WrittenText(
                headline=title, what=f"Es geht um {shown} Prozent.", meaning="Prüfe das."
            )
            return StoryDraft(de=text, en=text, source_ids=[source_id])
        if schema is NumberDraft:
            return NumberDraft(figure_de=f"{figure} %", figure_en=f"{figure}%", text_de="nutzen KI.",
                               text_en="use AI.", source_ids=[source_id])  # fmt: skip
        if schema is CheckResult:
            return CheckResult(supported=True, problems=[])
        raise AssertionError(f"unexpected schema {schema}")

    def subjects(self):  # pragma: no cover - not used
        raise NotImplementedError


class FakeSubjectsLLM(FakeLLM):
    def structured(self, step, system, prompt, schema, effort="medium", max_tokens=16000):
        if schema is Subjects:
            return Subjects(subject_de="Sprinkles ✨ · KW 49: Test", subject_en="Sprinkles ✨ · CW 49: Test",
                            preheader_de="Außerdem: Test", preheader_en="Also: Test")  # fmt: skip
        return super().structured(step, system, prompt, schema, effort, max_tokens)


def write_items(data_dir) -> None:
    items_dir = data_dir / "items"
    items_dir.mkdir(parents=True)
    lines = []
    for n, (key, (_, title, _)) in enumerate(STORIES.items()):
        item = Item(id=item_id(url(key)), source="heise", lang="de", access="full",
                    published=NOW - timedelta(hours=n + 1), title=title, link=url(key), summary=title)  # fmt: skip
        lines.append(item.model_dump_json())
    (items_dir / f"{NOW:%Y-%m-%d}.jsonl").write_text("\n".join(lines) + "\n")


def http_client() -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        key = str(request.url).rsplit("/", 1)[-1]
        return httpx.Response(200, text=article_html(key), headers={"content-type": "text/html"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_draft_and_render(tmp_path, settings) -> None:
    write_items(tmp_path)
    drafter = Drafter(settings, load_sources(), FakeSubjectsLLM(), http_client())
    issue = drafter.run(tmp_path, NOW)

    assert issue.key == "2026-W49"
    assert issue.send_date == "2026-12-04"
    assert [i.de.headline for i in issue.business] == [STORIES[k][1] for k in ("b1", "b3", "b4")]
    assert len(issue.tech) == 3
    assert any("99" in d and "not found" in d for d in drafter.log["dropped"])
    assert issue.number and issue.number.figure_de == "72 %"  # not 44 %, b4 is already a story
    assert issue.business[0].sources[0].name == "heise"

    paths = render_issue(issue, settings, tmp_path / "out", test=True)
    assert len(paths) == 6
    html = (tmp_path / "out" / "2026-W49.de.html").read_text()
    assert "Was das für dich heißt" in html and "Testausgabe" in html
    md = (tmp_path / "out" / "2026-W49.en.md").read_text()
    assert md.startswith("---\nissue: 2026-W49\nlang: en")
    assert "## Number of the week: 72%" in md


def test_draft_blocks_when_too_few_stories(tmp_path, settings) -> None:
    write_items(tmp_path)
    settings = settings.model_copy(update={"min_per_area": 4})
    drafter = Drafter(settings, load_sources(), FakeSubjectsLLM(), http_client())
    with pytest.raises(IssueBlocked):
        drafter.run(tmp_path, NOW)
