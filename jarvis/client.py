from __future__ import annotations

from itertools import cycle
from threading import Lock

from django.conf import settings
from google import genai
from google.genai import errors, types


RETRYABLE_CODES = {401, 403, 429, 500, 502, 503, 504}

_key_cycle = cycle(settings.GEMINI_API_KEYS)
_key_lock = Lock()


def _next_key() -> str:
    with _key_lock:
        return next(_key_cycle)


def generate_text(
    prompt: str,
    system_instruction: str = "",
    max_key_attempts: int = 5,
) -> str:
    prompt = prompt.strip()

    if not prompt:
        raise ValueError("Prompt cannot be empty.")

    if not settings.GEMINI_API_KEYS:
        raise RuntimeError("No Gemini API keys are configured.")

    models = tuple(
        dict.fromkeys(
            [
                settings.GEMINI_MODEL,
                settings.GEMINI_FALLBACK_MODEL,
            ]
        )
    )

    attempts = min(max_key_attempts, len(settings.GEMINI_API_KEYS))
    last_error: Exception | None = None

    for model in models:
        for _ in range(attempts):
            try:
                config = types.GenerateContentConfig(
                    system_instruction=system_instruction or None,
                    temperature=0.2,
                    max_output_tokens=500,
                )

                with genai.Client(api_key=_next_key()) as client:
                    response = client.models.generate_content(
                        model=model,
                        contents=prompt,
                        config=config,
                    )

                text = (response.text or "").strip()

                if not text:
                    raise RuntimeError("Gemini returned an empty response.")

                return text

            except errors.APIError as exc:
                last_error = exc
                code = getattr(exc, "code", None)

                if code == 404:
                    break

                if code not in RETRYABLE_CODES:
                    raise

    raise RuntimeError("Gemini is temporarily unavailable.") from last_error