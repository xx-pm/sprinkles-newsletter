"""Thin wrapper around the Anthropic Messages API.

Works against the Anthropic API or any gateway that speaks the Anthropic format:
the SDK reads `ANTHROPIC_API_KEY` and `ANTHROPIC_BASE_URL` from the environment.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

if TYPE_CHECKING:
    from newsletter.config import Settings

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
Effort = Literal["low", "medium", "high"]


class LLMError(RuntimeError):
    pass


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    by_step: dict[str, int] = field(default_factory=dict)
    by_model: dict[str, dict[str, int]] = field(default_factory=dict)

    def add(self, step: str, model: str, response: anthropic.types.Message) -> None:
        self.calls += 1
        self.input_tokens += response.usage.input_tokens
        self.output_tokens += response.usage.output_tokens
        self.by_step[step] = self.by_step.get(step, 0) + 1
        totals = self.by_model.setdefault(
            model, {"calls": 0, "input_tokens": 0, "output_tokens": 0}
        )
        totals["calls"] += 1
        totals["input_tokens"] += response.usage.input_tokens
        totals["output_tokens"] += response.usage.output_tokens


def extract_json(text: str) -> str:
    """Return the outermost JSON object in `text` (for gateways without structured outputs)."""
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fenced:
        return fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise LLMError("No JSON object in model response")
    return text[start : end + 1]


class LLM:
    def __init__(self, settings: Settings, client: anthropic.Anthropic | None = None) -> None:
        self.settings = settings
        self.client = client or anthropic.Anthropic(max_retries=4, timeout=300)
        self.usage = Usage()

    def structured(
        self,
        step: str,
        system: str,
        prompt: str,
        schema: type[T],
        effort: Effort = "medium",
        max_tokens: int = 16000,
    ) -> T:
        model = self.settings.model_for(step)
        messages = [{"role": "user", "content": prompt}]
        if self.settings.structured_outputs:
            response = self.client.messages.parse(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                output_format=schema,
                output_config={"effort": effort},
            )
            self.usage.add(step, model, response)
            self._check_stop(step, response)
            if response.parsed_output is None:
                raise LLMError(f"{step}: no parsed output")
            return response.parsed_output

        schema_hint = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        response = self.client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=f"{system}\n\nAnswer with one JSON object only, matching this JSON schema:\n{schema_hint}",
            messages=messages,
            output_config={"effort": effort},
        )
        self.usage.add(step, model, response)
        self._check_stop(step, response)
        text = "".join(b.text for b in response.content if b.type == "text")
        try:
            return schema.model_validate_json(extract_json(text))
        except ValidationError as error:
            raise LLMError(f"{step}: response does not match schema: {error}") from error

    @staticmethod
    def _check_stop(step: str, response: anthropic.types.Message) -> None:
        if response.stop_reason == "refusal":
            raise LLMError(f"{step}: the model declined the request")
        if response.stop_reason == "max_tokens":
            raise LLMError(f"{step}: response hit max_tokens")
