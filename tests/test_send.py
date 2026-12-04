"""Hand-over to Brevo against a fake Brevo API (httpx.MockTransport)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx
import pytest

from newsletter.draft import fit_subject
from newsletter.models import Issue, IssueItem, SourceRef, WrittenText
from newsletter.render import render_issue
from newsletter.send import Brevo, SendError, scheduled_at, send_issue

if TYPE_CHECKING:
    from pathlib import Path

    from newsletter.config import Settings


def make_issue() -> Issue:
    text = WrittenText(headline="Schlagzeile", what="Es passierte.", meaning="Prüfe das.")
    item = IssueItem(
        section="market",
        de=text,
        en=text,
        sources=[SourceRef(name="heise", url="https://x.de", lang="de")],
    )
    return Issue(
        key="2026-W49-fri", edition="friday", week=49, send_date="2026-12-04",
        period_start="2026-11-26", period_end="2026-12-03", subject_de="KW 49: Test 🤖",
        subject_en="CW 49: Test 🤖", preheader_de="Es passierte.", preheader_en="It happened.",
        stories=[item, item],
    )  # fmt: skip


class FakeBrevo:
    def __init__(self, existing: list[dict] | None = None) -> None:
        self.campaigns = list(existing or [])
        self.sent: list[int] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["api-key"] == "key"
        path = request.url.path
        if request.method == "GET" and path == "/v3/emailCampaigns":
            return httpx.Response(
                200, json={"campaigns": self.campaigns, "count": len(self.campaigns)}
            )
        if request.method == "POST" and path == "/v3/emailCampaigns":
            body = json.loads(request.content)
            body["id"] = len(self.campaigns) + 1
            self.campaigns.append(body)
            body.setdefault("status", "queued" if "scheduledAt" in body else "draft")
            return httpx.Response(201, json={"id": body["id"]})
        if request.method == "PUT":
            campaign = next(c for c in self.campaigns if c["id"] == int(path.split("/")[-1]))
            campaign.update(json.loads(request.content))
            if "scheduledAt" in campaign:
                campaign["status"] = "queued"
            return httpx.Response(204)
        if request.method == "POST" and path.endswith("/sendNow"):
            self.sent.append(int(path.split("/")[-2]))
            return httpx.Response(204)
        return httpx.Response(404)


@pytest.fixture
def issue_dir(tmp_path: Path, settings: Settings) -> Path:
    render_issue(make_issue(), settings, tmp_path)
    return tmp_path


def run(fake: FakeBrevo, settings: Settings, issue_dir: Path, test: bool = False) -> list[str]:
    with httpx.Client(transport=httpx.MockTransport(fake.handler)) as http:
        return send_issue(make_issue(), settings, issue_dir, Brevo("key", http), test=test)


def test_review_copies_go_out_and_real_campaigns_wait_as_drafts(
    settings: Settings, issue_dir: Path
) -> None:
    fake = FakeBrevo()
    run(fake, settings, issue_dir)
    by_name = {c["name"]: c for c in fake.campaigns}
    assert set(by_name) == {
        "Kontext 2026-W49-fri de review", "Kontext 2026-W49-fri en review",
        "Kontext 2026-W49-fri de", "Kontext 2026-W49-fri en",
    }  # fmt: skip
    review = by_name["Kontext 2026-W49-fri de review"]
    assert review["recipients"] == {"listIds": [settings.email.lists["test"]]}
    assert review["subject"] == "[Review] KW 49: Test 🤖"
    assert review["sender"]["name"] == "Philipp | Kontext"
    assert "{{ unsubscribe }}" in review["htmlContent"]
    assert by_name["Kontext 2026-W49-fri en"]["recipients"] == {
        "listIds": [settings.email.lists["en"]]
    }
    assert "scheduledAt" not in by_name["Kontext 2026-W49-fri de"]  # review: required
    assert fake.sent == [by_name["Kontext 2026-W49-fri de review"]["id"],
                         by_name["Kontext 2026-W49-fri en review"]["id"]]  # fmt: skip


def test_test_mode_sends_only_review_copies_on_every_run(
    settings: Settings, issue_dir: Path
) -> None:
    fake = FakeBrevo()
    run(fake, settings, issue_dir, test=True)
    names = [c["name"] for c in fake.campaigns]
    assert names[0].startswith("Kontext 2026-W49-fri de review test ")
    assert names[1].startswith("Kontext 2026-W49-fri en review test ")
    test_list = {"listIds": [settings.email.lists["test"]]}
    assert all(c["recipients"] == test_list for c in fake.campaigns)
    run(fake, settings, issue_dir, test=True)
    assert len(fake.sent) == 4  # a second test run sends again


def test_rerun_creates_and_sends_nothing_twice(settings: Settings, issue_dir: Path) -> None:
    fake = FakeBrevo()
    run(fake, settings, issue_dir)
    created, sent = len(fake.campaigns), list(fake.sent)
    run(fake, settings, issue_dir)
    assert len(fake.campaigns) == created
    assert fake.sent == sent


def test_veto_mode_schedules_for_the_send_morning_in_berlin(
    settings: Settings, issue_dir: Path
) -> None:
    settings = settings.model_copy(
        update={"email": settings.email.model_copy(update={"review": "veto"})}
    )
    fake = FakeBrevo()
    run(fake, settings, issue_dir)
    real = next(c for c in fake.campaigns if c["name"] == "Kontext 2026-W49-fri de")
    assert real["scheduledAt"] == "2026-12-04T06:00:00.000Z"  # 07:00 CET
    assert scheduled_at("2026-07-03", "07:00") == "2026-07-03T05:00:00.000Z"  # 07:00 CEST


def test_email_without_unsubscribe_link_is_refused(settings: Settings, issue_dir: Path) -> None:
    path = issue_dir / "2026-W49-fri.de.html"
    path.write_text(path.read_text().replace("{{ unsubscribe }}", "#"))
    with pytest.raises(SendError, match="unsubscribe"):
        run(FakeBrevo(), settings, issue_dir)


def test_brevo_errors_stop_the_run(settings: Settings, issue_dir: Path) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:  # noqa: ARG001
        return httpx.Response(401, json={"code": "unauthorized", "message": "Key not found"})

    with httpx.Client(transport=httpx.MockTransport(refuse)) as http, pytest.raises(SendError):
        send_issue(make_issue(), settings, issue_dir, Brevo("key", http))


def run_at(fake: FakeBrevo, settings: Settings, issue_dir: Path) -> list[str]:
    with httpx.Client(transport=httpx.MockTransport(fake.handler)) as http:
        return send_issue(
            make_issue(), settings, issue_dir, Brevo("key", http), send_at="2026-12-04T07:15"
        )


def named(fake: FakeBrevo, name: str) -> dict:
    return next(c for c in fake.campaigns if c["name"] == name)


def test_rerun_brings_a_waiting_draft_up_to_date(settings: Settings, issue_dir: Path) -> None:
    old = {"id": 1, "name": "Kontext 2026-W49-fri de", "status": "draft", "subject": "old"}
    fake = FakeBrevo([old])
    run(fake, settings, issue_dir)
    assert named(fake, "Kontext 2026-W49-fri de")["subject"] == "KW 49: Test 🤖"
    assert "scheduledAt" not in named(fake, "Kontext 2026-W49-fri de")


def test_send_at_schedules_the_waiting_drafts(settings: Settings, issue_dir: Path) -> None:
    fake = FakeBrevo()
    run(fake, settings, issue_dir)
    count = len(fake.campaigns)
    run_at(fake, settings, issue_dir)
    run_at(fake, settings, issue_dir)
    assert len(fake.campaigns) == count
    assert named(fake, "Kontext 2026-W49-fri en")["scheduledAt"] == "2026-12-04T06:15:00.000Z"


def test_send_at_after_an_earlier_send_creates_a_dated_campaign_once(
    settings: Settings, issue_dir: Path
) -> None:
    fake = FakeBrevo(
        [
            {"id": 1, "name": "Kontext 2026-W49-fri de", "status": "sent", "subject": "old"},
            {"id": 2, "name": "Kontext 2026-W49-fri en", "status": "sent", "subject": "old"},
        ]
    )
    run_at(fake, settings, issue_dir)
    count = len(fake.campaigns)
    run_at(fake, settings, issue_dir)
    assert len(fake.campaigns) == count
    assert named(fake, "Kontext 2026-W49-fri de")["subject"] == "old"
    assert named(fake, "Kontext 2026-W49-fri de 2026-12-04")["status"] == "queued"


def test_send_at_refuses_when_another_campaign_is_planned_for_the_list(
    settings: Settings, issue_dir: Path
) -> None:
    copy = {
        "id": 1,
        "name": "manual copy",
        "status": "queued",
        "recipients": {"lists": [settings.email.lists["de"]]},
    }
    with pytest.raises(SendError, match="already scheduled"):
        run_at(FakeBrevo([copy]), settings, issue_dir)


def test_long_subjects_lose_their_last_topic() -> None:
    long = "KW 49: " + ", ".join(["ein ziemlich langes Thema 🤖"] * 4)
    assert len(fit_subject(long)) <= 90
    assert fit_subject("KW 49: kurz 🤖") == "KW 49: kurz 🤖"
