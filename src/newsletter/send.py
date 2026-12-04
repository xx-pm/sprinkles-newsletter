"""Stage 4: hand a rendered issue to Brevo.

Per language, two campaigns:
- a review copy to the test list (the owner's own addresses), sent right away;
- the real campaign to the subscriber list. With review `required` it stays a draft until
  the owner schedules it in Brevo. With review `veto` it is scheduled for the morning of its
  send day (Monday or Friday) and goes out unless the owner stops it.

Every campaign has a fixed name per issue and language, so a rerun never creates a second
one: it brings a waiting draft up to date and leaves scheduled and sent campaigns alone.
`send_at` schedules the real campaigns for a given time; if the issue's campaign was sent
before, a new one carries the send date in its name. (Campaign tags would be nicer but need
a paid Brevo plan.)
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from pathlib import Path

    import httpx

    from newsletter.config import Lang, Settings
    from newsletter.models import Issue

log = logging.getLogger(__name__)

API = "https://api.brevo.com/v3"
BERLIN = ZoneInfo("Europe/Berlin")
UNSUBSCRIBE = "{{ unsubscribe }}"
PLANNED = ("queued", "in_process", "inProcess")


class SendError(RuntimeError):
    pass


@dataclass
class Brevo:
    api_key: str
    http: httpx.Client

    def _request(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        response = self.http.request(
            method, f"{API}{path}", headers={"api-key": self.api_key}, **kwargs
        )
        if response.status_code >= 400:
            raise SendError(f"Brevo {method} {path}: {response.status_code} {response.text[:300]}")
        return response

    def campaigns(self) -> list[dict]:
        found: list[dict] = []
        while True:
            page = self._request(
                "GET",
                "/emailCampaigns",
                params={
                    "limit": 100,
                    "offset": len(found),
                    "sort": "desc",
                    "excludeHtmlContent": "true",
                },
            ).json()
            batch = page.get("campaigns") or []
            found += batch
            if not batch or len(found) >= page.get("count", 0):
                return found

    def update_campaign(self, campaign_id: int, payload: dict[str, object]) -> None:
        self._request("PUT", f"/emailCampaigns/{campaign_id}", json=payload)

    def create_campaign(self, payload: dict[str, object]) -> int:
        return int(self._request("POST", "/emailCampaigns", json=payload).json()["id"])

    def send_now(self, campaign_id: int) -> None:
        self._request("POST", f"/emailCampaigns/{campaign_id}/sendNow")


def scheduled_at(send_date: str, send_time: str) -> str:
    """The send time in Berlin as the UTC timestamp Brevo expects."""
    local = datetime.combine(date.fromisoformat(send_date), time.fromisoformat(send_time), BERLIN)
    return local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def list_ids(campaign: dict) -> set[int]:
    recipients = campaign.get("recipients") or {}
    return set(recipients.get("lists") or recipients.get("listIds") or [])


def describe(campaign: dict) -> str:
    return (
        f"{campaign.get('id')} | {campaign.get('status')} | {campaign.get('name')} | "
        f"lists {sorted(list_ids(campaign))} | scheduled {campaign.get('scheduledAt') or '-'} | "
        f"sent {campaign.get('sentDate') or '-'} | {campaign.get('subject')}"
    )


def deliver(
    issue: Issue,
    settings: Settings,
    lang: Lang,
    html: str,
    brevo: Brevo,
    send_at: str | None,
) -> str:
    """Create or update the campaign to the subscribers of one language."""
    list_id = settings.email.lists[lang]
    real = payload(issue, settings, lang, html, list_id, False)
    name = str(real["name"])
    dated = f"{name} {issue.send_date}"
    campaigns = brevo.campaigns()
    by_name = {c.get("name"): c for c in campaigns}
    existing = by_name.get(dated) or by_name.get(name)

    if send_at:
        # Whatever its name, a second planned campaign to this list would send twice.
        for other in campaigns:
            if (
                other.get("status") in PLANNED
                and list_id in list_ids(other)
                and (existing is None or other.get("id") != existing.get("id"))
            ):
                raise SendError(
                    f"{lang}: campaign {other.get('id')} ({other.get('name')}) is already "
                    "scheduled for this list; stop it in Brevo first"
                )
        if existing and existing.get("status") == "sent":
            if existing.get("name") == dated:
                return f"{lang}: campaign {existing['id']} was sent already, nothing changed"
            real["name"] = dated
            existing = None

    if (
        existing
        and existing.get("status") != "draft"
        and not (send_at and existing.get("status") == "queued")
    ):
        return f"{lang}: campaign {existing['id']} is {existing.get('status')}, left unchanged"

    when = None
    if send_at:
        day, _, clock = send_at.partition("T")
        when = scheduled_at(day, clock)
    elif settings.email.review == "veto":
        when = scheduled_at(issue.send_date, settings.editions[issue.edition].send_time)
    if when:
        real["scheduledAt"] = when

    if existing:
        real["name"] = existing["name"]  # a dated campaign keeps its name
        campaign_id = int(existing["id"])
        brevo.update_campaign(campaign_id, real)
        done = "updated"
    else:
        campaign_id = brevo.create_campaign(real)
        done = "created"
    if when:
        return f"{lang}: campaign {campaign_id} {done} and scheduled for {when}"
    return f"{lang}: campaign {campaign_id} {done}, waits as a draft for approval in Brevo"


def payload(
    issue: Issue, settings: Settings, lang: Lang, html: str, list_id: int, review_copy: bool
) -> dict[str, object]:
    subject = issue.subject_de if lang == "de" else issue.subject_en
    email = settings.email
    return {
        "name": f"Kontext {issue.key} {lang}{' review' if review_copy else ''}",
        "subject": f"[Review] {subject}" if review_copy else subject,
        "previewText": issue.preheader_de if lang == "de" else issue.preheader_en,
        "sender": {"name": email.sender_name, "email": email.sender_email},
        "replyTo": email.reply_to,
        "htmlContent": html,
        "recipients": {"listIds": [list_id]},
        "mirrorActive": True,
    }


def send_issue(
    issue: Issue,
    settings: Settings,
    issue_dir: Path,
    brevo: Brevo,
    test: bool = False,
    send_at: str | None = None,
) -> list[str]:
    """Create the campaigns for one issue. Returns a line per campaign for the run log.

    With `test`, only the review copies go out, each run with a fresh campaign name so that
    repeated tests always arrive; no subscriber campaign is created.
    """
    lines = []
    run_stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    for lang in ("de", "en"):
        html = (issue_dir / f"{issue.key}.{lang}.html").read_text(encoding="utf-8")
        if UNSUBSCRIBE not in html:
            raise SendError(f"{lang}: the email has no unsubscribe link")

        review = payload(issue, settings, lang, html, settings.email.lists["test"], True)
        if test:
            review["name"] = f"{review['name']} test {run_stamp}"
        existing = None
        if not test:
            existing = next(
                (c["id"] for c in brevo.campaigns() if c.get("name") == review["name"]), None
            )
        if existing:
            lines.append(
                f"{lang}: review copy exists already (campaign {existing}), not sent again"
            )
        else:
            campaign_id = brevo.create_campaign(review)
            brevo.send_now(campaign_id)
            lines.append(f"{lang}: review copy sent to the test list (campaign {campaign_id})")

        if test:
            continue
        lines.append(deliver(issue, settings, lang, html, brevo, send_at))
    log.info("sent issue %s: %s", issue.key, json.dumps(lines))
    return lines
