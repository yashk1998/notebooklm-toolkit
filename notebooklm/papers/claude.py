"""Claude client for the Paper to Practice pipeline.

The API key is scoped to an organization, so every request must carry the
``anthropic-workspace-id`` header. Environment variables are loaded from
``.env`` by ``notebooklm/__init__.py`` on import.
"""

import os

import anthropic
from pydantic import BaseModel

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Thinking counts toward max_tokens, so leave room for it plus a long answer.
MAX_TOKENS = 64000


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set; add it to .env")
    return value


def make_client() -> anthropic.Anthropic:
    """Build a client that sends the organization workspace header."""
    api_key = _require_env("ANTHROPIC_API_KEY")
    workspace_id = _require_env("ANTHROPIC_WORKSPACE_ID")
    return anthropic.Anthropic(
        api_key=api_key,
        default_headers={"anthropic-workspace-id": workspace_id},
    )


def structured(
    output_model: type[BaseModel],
    system: str,
    user: str,
    *,
    tools: list | None = None,
    effort: str = "high",
) -> BaseModel:
    """Ask Claude for output validated against ``output_model``.

    Thinking is always on for this model and is controlled by ``effort``.
    Refusals are retried server-side on the default fallback model; a refusal
    that survives the fallbacks raises ``RuntimeError``. Streaming is used
    because ``MAX_TOKENS`` is large.
    """
    kwargs: dict = {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": system,
        "messages": [{"role": "user", "content": user}],
        "output_format": output_model,
        "output_config": {"effort": effort},
        "betas": [FALLBACK_BETA],
        "fallbacks": "default",
    }
    if tools:
        kwargs["tools"] = tools

    with make_client().beta.messages.stream(**kwargs) as stream:
        message = stream.get_final_message()

    if message.stop_reason == "refusal":
        raise RuntimeError(
            f"Claude refused the request (even after fallbacks): "
            f"{getattr(message, 'stop_details', None)}"
        )
    for block in reversed(message.content):
        parsed = getattr(block, "parsed_output", None) if block.type == "text" else None
        if parsed is not None:
            return parsed
    raise RuntimeError(
        f"Claude returned no structured output (stop_reason={message.stop_reason})"
    )
