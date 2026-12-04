# Kontext newsletter

A bilingual (German and English) AI tl;dr for IT leaders in Germany, Austria, and Switzerland, in the format of the TLDR newsletter plus one line per story on what it means for the reader. It comes twice a week: Monday as a short "Wochenstart" (top story, the dates of the week, quick links) and Friday as the "Wochen-tl;dr" (stories on market, sovereign cloud and AI, regulation and security, technology, and leadership, the number of the week, quick links). Promise: „Damit du mitredest, wenn im nächsten Meeting jemand nach KI fragt.“ This repository holds the pipeline that collects the news, selects and writes the stories, checks every figure against its source, and renders the issue.

The spec, the decisions, and the roadmap live in the owner's private `pm-os` repository under `projects/newsletter/SPEC.md`.

## How it works

| Stage | Command | When | What it does |
| --- | --- | --- | --- |
| Collect | `newsletter collect` | Daily, 05:15 UTC | Fetches every feed in [`config/sources.yaml`](config/sources.yaml), keeps AI items of the last seven days, and appends new ones to `data/items/YYYY-MM-DD.jsonl`. A broken feed is logged and skipped. |
| Draft | `newsletter draft [--edition monday\|friday]` | Sunday 13:00 UTC (Monday issue), Thursday 13:00 UTC (Friday issue) | Scores the items of the edition's window into sections, groups them into stories, fills the sections set in `editions` in [`config/settings.yaml`](config/settings.yaml), then the quick links. Fetches the article texts, writes each story in German and English, checks it, and labels it with the reading time or `(Paywall)`. Friday adds the number of the week, Monday the dates from [`config/calendar.yaml`](config/calendar.yaml). The Monday issue leaves out stories the Friday issue had. The subject follows `KW 51: topic 🤖, topic 🛰️, topic 👨‍💻`; the preheader is the first sentence of the top story. |
| Render | part of `draft`, or `newsletter render <issue.json>` | | Writes Markdown, an HTML email, and plain text per language to `data/issues/<key>/`, for example `2026-W51-mon`. |
| Send | `newsletter send` | After the draft | Creates the Brevo campaigns. Per language a review copy goes to the test list right away. The real campaign to the subscriber list waits as a draft until the owner schedules it in Brevo (`review: required`), or is scheduled for 07:00 Berlin time on its send day and can be stopped in Brevo (`review: veto`). Reruns never create or send a campaign twice; they bring a waiting draft up to date, which replaces edits made in Brevo. `--at` schedules the campaigns for a given Berlin time. Without `ESP_API_KEY` the step is skipped. |

**Two models.** A fast, cheap model (Claude Haiku 5.5) scores the several hundred items of a week. A strong model (Claude Opus 5.5) picks the stories, writes them, and checks them. The mapping per step is in [`config/settings.yaml`](config/settings.yaml). The run report lists calls and tokens per model.

**No web search.** The pipeline reads RSS feeds and fetches the article pages itself (httpx and trafilatura). The model only sees texts the pipeline hands it, so a gateway without server tools works.

**Style.** The writing steps (`write`, `quick`, `number`, `subjects`) get [`prompts/style.md`](prompts/style.md), a digest of the owner's copywriting playbook in `pm-os` (`knowledge/branding/copywriting.md`). Update it when the playbook changes.

**Checks before a story gets in.** Every figure in the text must appear in the source texts (German and English number formats are matched). Then a second model pass compares all claims with the sources. A story that fails is dropped and the next candidate takes its place. If an issue ends up with fewer full stories than its `min_stories` (or fewer quick links than `min_quick_links`), it is blocked, nothing is rendered, and the workflow fails so GitHub notifies the owner.

**Where things are stored.** Code lives on `main`. Collected items and issues live on the separate branch `data`, which the workflows check out into `data/`. Each draft run also shows the German issue on the Actions run page and uploads the files as an artifact.

Not built yet: review in Notion (M3) and the signup form on the website (M5). Until M3, the owner reviews the review copy in the inbox and approves the issue in Brevo.

## Review twice a week

The owner approves every issue (review mode `required`): the Monday issue on Sunday afternoon, the Friday issue on Thursday afternoon.

1. Around 14:15 on Sunday or Thursday, the review copies "[Review] KW …" (DE and EN) arrive at the test list.
2. Read each story: would an IT leader be asked about it this week? Do the figures hold?
3. To drop or fix a story, edit the draft campaigns `Kontext <issue> de` and `Kontext <issue> en` in Brevo. Always both languages.
4. Schedule both drafts in Brevo for 07:00 Europe/Berlin on Monday or Friday. Unscheduled drafts are never sent.

Before each Monday issue, check [`config/calendar.yaml`](config/calendar.yaml): it needs the dates of the coming week, each with its primary source.
5. No review copy: check the "Draft" run under Actions.

Subscribers join only through the double opt-in form on pm-michalik.de. Never import or add addresses by hand.

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync
cp .env.example .env              # then fill in the key
git worktree add data data        # check out the data branch into ./data
```

## Commands

```sh
uv run newsletter collect                          # fetch feeds into ./data
uv run --env-file .env newsletter draft --test     # draft the next issue (costs API tokens)
uv run --env-file .env newsletter draft --test --edition monday
uv run newsletter render data/issues/2026-W51-mon/issue.json --test
uv run --env-file .env newsletter send --issue 2026-W51-mon --test   # review copies only
uv run --env-file .env newsletter send --issue 2026-W49-fri --at 2026-12-04T07:15
uv run --env-file .env newsletter campaigns        # list the campaigns in Brevo
uv run newsletter --now 2026-12-03T13:00 draft     # replay a past week (Friday issue)
uv run newsletter publish 2026-W51-mon --to ../os/sites/personal/newsletter  # archive copy for pm-michalik.de
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## Configuration

| File | Content |
| --- | --- |
| [`config/sources.yaml`](config/sources.yaml) | Feeds with language, area, keyword filter, and how far the article can be read (`full`, `teaser`, `hint`). |
| [`config/settings.yaml`](config/settings.yaml) | Models and which step uses which, stories per area, thresholds, brand names, blocklist, boilerplate markers. |
| [`prompts/`](prompts/) | Audience definition, style guide, and the instructions for each model step: `score`, `select`, `write`, `number`, `check`, `subjects`. |
| [`templates/`](templates/) | Markdown, HTML email, and plain-text templates. |

## Secrets and variables (GitHub → Settings → Secrets and variables → Actions)

| Name | Kind | Required | Purpose |
| --- | --- | --- | --- |
| `ANTHROPIC_API_KEY` | Secret | Yes | Key for the Anthropic API or the gateway. |
| `ESP_API_KEY` | Secret | For sending | Brevo API key restricted to email campaigns. List ids, sender, and review mode are in `config/settings.yaml`. |
| `ANTHROPIC_BASE_URL` | Secret | No | Base URL of an LLM gateway that speaks the Anthropic Messages format. Leave unset for the Anthropic API. |
| `NEWSLETTER_MODEL_FAST` | Variable | No | Name of the fast model, if the gateway uses a different one than `claude-haiku-5-5`. |
| `NEWSLETTER_MODEL_STRONG` | Variable | No | Name of the strong model, if the gateway uses a different one than `claude-opus-5-5`. |

If the gateway does not support structured outputs (`output_config.format`), set `structured_outputs: false` in `config/settings.yaml`. The pipeline then asks for JSON in the prompt and validates it.
