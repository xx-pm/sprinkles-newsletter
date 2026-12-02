# Repository instructions

- Read [README.md](README.md) first. The spec and decisions live in the owner's private `pm-os` repository (`projects/newsletter/SPEC.md`); keep both aligned when scope changes.
- Python 3.12 with uv. Run `uv run ruff check .`, `uv run ruff format --check .`, and `uv run pytest` before every commit. Tests must not call the network or the model; use `httpx.MockTransport` and a fake LLM as in `tests/test_pipeline.py`.
- Write code, comments, docs, prompts, and commit messages in English. Newsletter copy is German and English. Communicate with the owner in German.
- Change editorial behaviour in `prompts/` and `config/`, not in code, where possible.
- Never commit secrets or `.env`. Secrets live in GitHub Actions secrets.
- Running `newsletter draft` calls the paid model API. Run it only when the owner asks.
- Nothing may be sent to subscribers without the review mode the owner chose (decision D4 in the spec). `newsletter send --test` reaches only the owner's test list; run `newsletter send` without `--test` only when the owner asks.
- Code goes to `main`; only the workflows write to the `data` branch.
