"""Stage 4: hand a rendered issue to Brevo.

Per language, two campaigns:
- a review copy to the test list (the owner's own addresses), sent right away;
- the real campaign to the subscriber list. With review `required` it stays a draft until
  the owner schedules it in Brevo. With review `veto` it is scheduled for the morning of its
  send day (Monday or Friday) and goes out unless the owner stops it.

Every campaign has a fixed name per issue and language, so a rerun never creates or sends
a second one. (Campaign tags would be nicer but need a paid Brevo plan.)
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

    def find_campaign(self, name: str) -> int | None:
        offset = 0
        while True:
            page = self._request(
                "GET",
                "/emailCampaigns",
                params={
                    "limit": 100,
                    "offset": offset,
                    "sort": "desc",
                    "excludeHtmlContent": "true",
                },
            ).json()
            campaigns = page.get("campaigns") or []
            for campaign in campaigns:
                if campaign.get("name") == name:
                    return int(campaign["id"])
            offset += len(campaigns)
            if not campaigns or offset >= page.get("count", 0):
                return None

    def create_campaign(self, payload: dict[str, object]) -> int:
        return int(self._request("POST", "/emailCampaigns", json=payload).json()["id"])

    def send_now(self, campaign_id: int) -> None:
        self._request("POST", f"/emailCampaigns/{campaign_id}/sendNow")


def scheduled_at(send_date: str, send_time: str) -> str:
    """The send time in Berlin as the UTC timestamp Brevo expects."""
    local = datetime.combine(date.fromisoformat(send_date), time.fromisoformat(send_time), BERLIN)
    return local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def payload(
    issue: Issue, settings: Settings, lang: Lang, html: str, list_id: int, review_copy: bool
) -> dict[str, object]:
    subject = issue.subject_de if lang == "de" else issue.subject_en
    email = settings.email
    return {
        "name": f"Sprinkles {issue.key} {lang}{' review' if review_copy else ''}",
        "subject": f"[Review] {subject}" if review_copy else subject,
        "previewText": issue.preheader_de if lang == "de" else issue.preheader_en,
        "sender": {"name": email.sender_name, "email": email.sender_email},
        "replyTo": email.reply_to,
        "htmlContent": html,
        "recipients": {"listIds": [list_id]},
        "mirrorActive": True,
    }


def send_issue(
    issue: Issue, settings: Settings, issue_dir: Path, brevo: Brevo, test: bool = False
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
        existing = None if test else brevo.find_campaign(str(review["name"]))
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
        real = payload(issue, settings, lang, html, settings.email.lists[lang], False)
        existing = brevo.find_campaign(str(real["name"]))
        if existing:
            lines.append(f"{lang}: campaign exists already (campaign {existing})")
            continue
        if settings.email.review == "veto":
            send_time = settings.editions[issue.edition].send_time
            real["scheduledAt"] = scheduled_at(issue.send_date, send_time)
        campaign_id = brevo.create_campaign(real)
        if settings.email.review == "veto":
            lines.append(f"{lang}: campaign {campaign_id} scheduled for {real['scheduledAt']}")
        else:
            lines.append(f"{lang}: campaign {campaign_id} waits as a draft for approval in Brevo")
    log.info("sent issue %s: %s", issue.key, json.dumps(lines))
    return lines
