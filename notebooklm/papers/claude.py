"""Claude client for the Paper to Practice pipeline.

The API key is scoped to an organization, so every request must carry the
``anthropic-workspace-id`` header. Environment variables are loaded from
``.env`` by ``notebooklm/__init__.py`` on import.
"""

import os

import anthropic
from pydantic import BaseModel, ValidationError

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Thinking counts toward max_tokens, so leave room for it plus a long answer.
MAX_TOKENS = 64000
# Server tools (web search) pause a long turn with stop_reason "pause_turn";
# resend it to continue, but never loop forever.
MAX_PAUSE_CONTINUATIONS = 5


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

    The schema goes in ``output_config.format`` and the reply is validated here
    rather than through the SDK's ``output_format`` helper: that helper parses
    every text block as it closes, before ``stop_reason`` is known, so a
    refusal, a truncated reply or an intermediate prose block (server tools
    such as web search) would raise a pydantic error instead of this contract.

    A turn that server tools pause (``stop_reason == "pause_turn"``) is resumed
    by appending every paused response, unchanged, as an assistant message and
    resending; the last ``container`` id seen is carried on later requests
    (web search uses server-side code execution). After
    ``MAX_PAUSE_CONTINUATIONS`` resumes a still-paused turn raises
    ``RuntimeError``.
    """
    kwargs: dict = {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": system,
        "messages": [{"role": "user", "content": user}],
        "output_config": {
            "effort": effort,
            "format": {
                "type": "json_schema",
                "schema": anthropic.transform_schema(output_model),
            },
        },
        "betas": [FALLBACK_BETA],
        "fallbacks": "default",
    }
    if tools:
        kwargs["tools"] = tools

    client = make_client()
    container_id: str | None = None
    for resumes in range(MAX_PAUSE_CONTINUATIONS + 1):
        with client.beta.messages.stream(**kwargs) as stream:
            message = stream.get_final_message()
        if message.stop_reason != "pause_turn":
            break
        if resumes == MAX_PAUSE_CONTINUATIONS:
            raise RuntimeError(
                f"Claude turn still paused (pause_turn) after "
                f"{MAX_PAUSE_CONTINUATIONS} resumes"
            )
        # Keep every paused response: a later one can depend on an earlier
        # server tool call. No extra user message; the server resumes itself.
        kwargs["messages"] = [
            *kwargs["messages"],
            {"role": "assistant", "content": message.content},
        ]
        container = getattr(message, "container", None)
        if container is not None:
            container_id = container.id
        if container_id:
            kwargs["container"] = container_id

    if message.stop_reason == "refusal":
        raise RuntimeError(
            f"Claude refused the request (even after fallbacks): "
            f"{getattr(message, 'stop_details', None)}"
        )
    if message.stop_reason == "max_tokens":
        raise RuntimeError(
            f"Claude output was truncated at max_tokens={MAX_TOKENS}; "
            "the structured reply is incomplete"
        )
    texts = [block.text for block in message.content if block.type == "text"]
    if not texts:
        raise RuntimeError(
            f"Claude returned no text output (stop_reason={message.stop_reason})"
        )
    try:
        # The final text block carries the JSON; earlier ones are prose.
        return output_model.model_validate_json(texts[-1])
    except ValidationError as exc:
        raise RuntimeError(
            f"Claude returned invalid structured output "
            f"(stop_reason={message.stop_reason}): {exc}"
        ) from exc
