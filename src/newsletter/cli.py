"""Command line: `newsletter collect | draft | send | render | publish`."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

from newsletter.collect import collect
from newsletter.config import load_settings, load_sources
from newsletter.models import Issue
from newsletter.render import render_issue

log = logging.getLogger("newsletter")


def parse_now(value: str | None) -> datetime:
    if not value:
        return datetime.now(UTC)
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def write_summary(markdown: str) -> None:
    """Show the issue on the GitHub Actions run page."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with Path(path).open("a", encoding="utf-8") as handle:
            handle.write(markdown + "\n")


def cmd_collect(args: argparse.Namespace) -> int:
    stats = collect(load_sources(), load_settings(), args.data_dir, parse_now(args.now))
    failed = {k: v for k, v in stats.items() if isinstance(v, str)}
    new = sum(v for v in stats.values() if isinstance(v, int))
    print(f"collected {new} new items from {len(stats) - len(failed)} sources")
    for source, error in failed.items():
        print(f"  failed: {source}: {error}")
    write_summary(f"Collected {new} new items. Failed sources: {', '.join(failed) or 'none'}.")
    # Fail the job only if most sources are down; single broken feeds are normal.
    return 1 if len(failed) > len(stats) / 2 else 0


def cmd_draft(args: argparse.Namespace) -> int:
    from newsletter.draft import Drafter, IssueBlocked
    from newsletter.llm import LLM

    settings = load_settings()
    sources = load_sources()
    now = parse_now(args.now)
    with httpx.Client(
        timeout=25, follow_redirects=True, headers={"User-Agent": settings.user_agent}
    ) as http:
        drafter = Drafter(settings, sources, LLM(settings), http)
        try:
            issue = drafter.run(args.data_dir, now, args.edition)
        except IssueBlocked as error:
            print(f"issue blocked: {error}", file=sys.stderr)
            print(drafter.report(), file=sys.stderr)
            write_summary(f"**Issue blocked:** {error}\n\n```json\n{drafter.report()}\n```")
            return 2
    out = args.data_dir / "issues" / issue.key
    out.mkdir(parents=True, exist_ok=True)
    (out / "issue.json").write_text(issue.model_dump_json(indent=2), encoding="utf-8")
    (out / "report.json").write_text(drafter.report(), encoding="utf-8")
    paths = render_issue(issue, settings, out, test=args.test)
    print(f"issue {issue.key}: {len(issue.stories)} stories, {len(issue.quick_links)} quick links")
    for path in paths:
        print(f"  {path}")
    write_summary((out / f"{issue.key}.de.md").read_text(encoding="utf-8"))
    write_summary(
        f"\n<details><summary>Run report</summary>\n\n```json\n{drafter.report()}\n```\n</details>"
    )
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    from newsletter.draft import default_edition, issue_key, next_send
    from newsletter.send import Brevo, SendError, send_issue

    api_key = os.environ.get("ESP_API_KEY")
    if not api_key:
        print("send skipped: ESP_API_KEY is not set")
        write_summary("Sending skipped: `ESP_API_KEY` is not set.")
        return 0
    settings = load_settings()
    today = parse_now(args.now).date()
    edition = args.edition or default_edition(today)
    key = args.issue or issue_key(next_send(today, edition, settings), edition)
    issue_dir = args.data_dir / "issues" / key
    issue = Issue.model_validate_json((issue_dir / "issue.json").read_text(encoding="utf-8"))
    with httpx.Client(timeout=60) as http:
        try:
            lines = send_issue(
                issue, settings, issue_dir, Brevo(api_key, http), test=args.test, send_at=args.at
            )
        except SendError as error:
            print(f"send failed: {error}", file=sys.stderr)
            write_summary(f"**Sending failed:** {error}")
            return 1
    for line in lines:
        print(line)
    write_summary("**Brevo**\n\n" + "\n".join(f"- {line}" for line in lines))
    return 0


def cmd_campaigns(_: argparse.Namespace) -> int:
    from newsletter.send import Brevo, describe

    api_key = os.environ.get("ESP_API_KEY")
    if not api_key:
        print("ESP_API_KEY is not set", file=sys.stderr)
        return 1
    with httpx.Client(timeout=60) as http:
        lines = [describe(c) for c in Brevo(api_key, http).campaigns()]
    print("\n".join(lines) or "no campaigns")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    issue = Issue.model_validate_json(args.issue.read_text(encoding="utf-8"))
    for path in render_issue(issue, load_settings(), args.issue.parent, test=args.test):
        print(path)
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    from newsletter.publish import publish_issue

    issue_file = args.data_dir / "issues" / args.issue / "issue.json"
    issue = Issue.model_validate_json(issue_file.read_text(encoding="utf-8"))
    print(publish_issue(issue, args.to, sent_on=args.date))
    return 0


def drop_empty_env() -> None:
    # GitHub Actions passes unset secrets as empty strings; the SDK would use them as is.
    for name in (
        "ANTHROPIC_BASE_URL",
        "NEWSLETTER_MODEL_FAST",
        "NEWSLETTER_MODEL_STRONG",
        "ESP_API_KEY",
    ):
        if os.environ.get(name) == "":
            del os.environ[name]


def main(argv: list[str] | None = None) -> int:
    drop_empty_env()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpx2"):  # the Anthropic SDK uses httpx2
        logging.getLogger(name).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="newsletter")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--now", help="ISO date or datetime to run as (UTC), for tests and replays")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("collect", help="fetch feeds and store new items").set_defaults(func=cmd_collect)
    draft = sub.add_parser("draft", help="select, write, check, and render the next issue")
    draft.add_argument("--test", action="store_true", help="mark the issue as a test issue")
    draft.add_argument(
        "--edition",
        choices=["monday", "friday"],
        help="which issue to draft (default: the one whose send day comes next)",
    )
    draft.set_defaults(func=cmd_draft)
    send = sub.add_parser("send", help="create the next issue's campaigns in Brevo")
    send.add_argument("--issue", help="issue key such as 2026-W51-mon (default: the next issue)")
    send.add_argument("--test", action="store_true", help="send only the review copies")
    send.add_argument(
        "--edition",
        choices=["monday", "friday"],
        help="which issue to send when --issue is not given (default: the next one)",
    )
    send.set_defaults(func=cmd_send)
    send.add_argument("--at", help="schedule for this Berlin time, such as 2026-12-04T07:15")
    campaigns = sub.add_parser("campaigns", help="list the campaigns in Brevo (read only)")
    campaigns.set_defaults(func=cmd_campaigns)
    render = sub.add_parser("render", help="render an existing issue.json again")
    render.add_argument("issue", type=Path)
    render.add_argument("--test", action="store_true")
    render.set_defaults(func=cmd_render)
    publish = sub.add_parser("publish", help="export an issue for the website archive")
    publish.add_argument("issue", help="issue key such as 2026-W51-mon")
    publish.add_argument(
        "--to",
        type=Path,
        required=True,
        help="the website's issue folder, for example ../os/sites/personal/newsletter",
    )
    publish.add_argument("--date", help="the day the issue went out, if not its planned send day")
    publish.set_defaults(func=cmd_publish)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
