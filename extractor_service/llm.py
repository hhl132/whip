"""
Thin wrapper around the active LLM provider.

All provider-specific imports and API details live here.
To swap providers, update this module — server.py is unaffected.
"""

from __future__ import annotations

import os
from typing import Type, TypeVar

import anthropic
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

_MODEL = "claude-opus-4-8"


def has_api_key() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def parse_structured(
    system_prompt: str,
    user_message: str,
    output_type: Type[T],
    max_tokens: int = 4000,
) -> T:
    """Send a structured-output request and return a parsed Pydantic model.

    The system prompt is marked for provider-side caching so repeated calls
    with the same system prompt (e.g. the taxonomy block) only pay full token
    cost once per cache TTL (~5 min).
    """
    client = anthropic.Anthropic()
    response = client.messages.parse(
        model=_MODEL,
        max_tokens=max_tokens,
        thinking={"type": "adaptive"},
        system=[{
            "type": "text",
            "text": system_prompt,
            "cache_control": {"type": "ephemeral"},
        }],
        messages=[{"role": "user", "content": user_message}],
        output_format=output_type,
    )
    return response.parsed_output
