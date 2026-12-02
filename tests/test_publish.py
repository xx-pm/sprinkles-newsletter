"""Export for the website archive."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from newsletter.cli import main
from newsletter.publish import publish_issue
from tests.test_send import make_issue

if TYPE_CHECKING:
    from pathlib import Path


def test_publish_drops_pipeline_fields(tmp_path: Path) -> None:
    issue = make_issue().model_copy(update={"used_ids": ["a", "b"], "stats": {"items": 3}})
    path = publish_issue(issue, tmp_path / "site")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == "2026-W49-fri.json"
    assert "used_ids" not in data
    assert "stats" not in data
    assert data["subject_de"] == "KW 49: Test 🤖"  # emojis stay readable
    assert "🤖" in path.read_text(encoding="utf-8")


def test_publish_takes_the_actual_send_day(tmp_path: Path) -> None:
    path = publish_issue(make_issue(), tmp_path, sent_on="2026-12-02")
    assert json.loads(path.read_text(encoding="utf-8"))["send_date"] == "2026-12-02"


def test_publish_command(tmp_path: Path) -> None:
    issue_dir = tmp_path / "data" / "issues" / "2026-W49-fri"
    issue_dir.mkdir(parents=True)
    (issue_dir / "issue.json").write_text(make_issue().model_dump_json(), encoding="utf-8")
    code = main(
        [
            "--data-dir",
            str(tmp_path / "data"),
            "publish",
            "2026-W49-fri",
            "--to",
            str(tmp_path / "out"),
        ]
    )
    assert code == 0
    assert (tmp_path / "out" / "2026-W49-fri.json").exists()
