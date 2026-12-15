"""Gemini calls with a model fallback chain.

Single Gemini models regularly fail for reasons that have nothing to do with the
request: overloaded (503), free-tier quota exhausted (429), or retired (404).
Try each configured model in turn and use the first that answers.
"""

import time
from typing import Optional, Sequence

from notebooklm.config import GEMINI_MODELS

# Errors worth moving on to the next model for. Anything else (bad prompt,
# invalid key) fails the same way on every model, so it is raised at once.
_RETRYABLE_CODES = {404, 429, 500, 503, 504}
_RETRYABLE_TEXT = ("UNAVAILABLE", "RESOURCE_EXHAUSTED", "NOT_FOUND", "DEADLINE_EXCEEDED", "overloaded")


def _is_retryable(error: Exception) -> bool:
    code = getattr(error, "code", None) or getattr(error, "status_code", None)
    if code in _RETRYABLE_CODES:
        return True
    text = str(error)
    return any(marker in text for marker in _RETRYABLE_TEXT)


def generate_with_fallback(
    client,
    contents,
    config=None,
    models: Optional[Sequence[str]] = None,
    rounds: int = 3,
    wait_seconds: float = 30,
):
    """Call ``client.models.generate_content`` on each model until one succeeds.

    Free-tier overload is usually brief, so the whole chain is retried ``rounds``
    times with a growing pause. Returns ``(response, model_used)``; raises when
    every model fails in every round.
    """
    candidates = list(models) if models else list(GEMINI_MODELS)
    if not candidates:
        raise RuntimeError("No Gemini models configured (GEMINI_MODEL is empty).")

    last_error: Optional[Exception] = None
    for round_number in range(1, rounds + 1):
        for model in candidates:
            try:
                response = client.models.generate_content(model=model, contents=contents, config=config)
                return response, model
            except Exception as error:  # google.genai raises its own ClientError/ServerError
                if not _is_retryable(error):
                    raise
                print(f"  Gemini {model} unavailable ({str(error)[:80]}); trying next model.")
                last_error = error
        if round_number < rounds:
            pause = wait_seconds * round_number
            print(f"  All Gemini models busy; retrying in {pause:.0f}s (round {round_number + 1}/{rounds}).")
            time.sleep(pause)
    raise RuntimeError(f"All Gemini models failed: {', '.join(candidates)}") from last_error
