"""Stage 5: export a sent issue for the archive on pm-michalik.de.

The website renders issues itself from this JSON. The copy drops what only the pipeline
needs: the ids of the items behind the issue and the run statistics.
"""

from __future__ import annotations

import json
from datetime import date
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from newsletter.models import Issue

PIPELINE_ONLY = {"used_ids", "stats"}


def web_copy(issue: Issue) -> dict[str, object]:
    return issue.model_dump(mode="json", exclude=PIPELINE_ONLY)


def publish_issue(issue: Issue, target_dir: Path, sent_on: str | None = None) -> Path:
    """Write `<key>.json` into the website's issue folder and return its path.

    `sent_on` replaces the planned send date when the issue went out on another day; the
    website shows this date.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{issue.key}.json"
    data = web_copy(issue)
    if sent_on:
        data["send_date"] = date.fromisoformat(sent_on).isoformat()
    text = json.dumps(data, ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8")
    return path
