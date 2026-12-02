"""Model routing per step and prompt assembly, without network calls."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from newsletter.config import PROMPTS_DIR, load_settings
from newsletter.draft import prompt
from newsletter.llm import LLM
from newsletter.models import Subjects


def test_scoring_uses_the_fast_model_and_writing_the_strong_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NEWSLETTER_MODEL_FAST", raising=False)
    monkeypatch.delenv("NEWSLETTER_MODEL_STRONG", raising=False)
    settings = load_settings()
    assert settings.model_for("score") == "claude-haiku-5-5"
    assert settings.model_for("write") == "claude-opus-5-5"
    assert settings.model_for("unknown-step") == "claude-opus-5-5"


def test_environment_overrides_model_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEWSLETTER_MODEL_FAST", "gateway-haiku")
    monkeypatch.setenv("NEWSLETTER_MODEL_STRONG", "gateway-opus")
    settings = load_settings()
    assert settings.model_for("score") == "gateway-haiku"
    assert settings.model_for("check") == "gateway-opus"


class FakeMessages:
    def __init__(self) -> None:
        self.models: list[str] = []

    def parse(self, *, model: str, **_: object) -> SimpleNamespace:
        self.models.append(model)
        subjects = Subjects(subject_de="s", subject_en="s", preheader_de="p", preheader_en="p")
        return SimpleNamespace(
            parsed_output=subjects,
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        )


def test_llm_sends_each_step_to_its_model_and_counts_tokens_per_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NEWSLETTER_MODEL_FAST", raising=False)
    monkeypatch.delenv("NEWSLETTER_MODEL_STRONG", raising=False)
    messages = FakeMessages()
    llm = LLM(load_settings(), client=SimpleNamespace(messages=messages))
    llm.structured("score", "system", "prompt", Subjects)
    llm.structured("write", "system", "prompt", Subjects)
    llm.structured("write", "system", "prompt", Subjects)
    assert messages.models == ["claude-haiku-5-5", "claude-opus-5-5", "claude-opus-5-5"]
    assert llm.usage.by_model["claude-haiku-5-5"]["calls"] == 1
    assert llm.usage.by_model["claude-opus-5-5"]["input_tokens"] == 20


@pytest.mark.parametrize("name", ["score", "select", "write", "number", "subjects"])
def test_prompts_have_no_unfilled_placeholders(name: str) -> None:
    text = prompt(name, candidates="7")
    assert "{" not in text, text


@pytest.mark.parametrize("name", ["write", "number", "subjects"])
def test_writing_prompts_carry_the_style_guide(name: str) -> None:
    assert "Verbs, not nouns" in prompt(name)
    assert (PROMPTS_DIR / "style.md").exists()
