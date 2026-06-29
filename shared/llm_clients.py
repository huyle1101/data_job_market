import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from google import genai

try:
    from cerebras.cloud.sdk import Cerebras
except ImportError:
    Cerebras = None

try:
    from groq import Groq
except ImportError:
    Groq = None

try:
    from openrouter import OpenRouter
except ImportError:
    OpenRouter = None


_logger = logging.getLogger(__name__)


DEFAULT_GEMINI_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-3.5-flash",
]

OPENROUTER_MODELS = [
    "google/gemini-2.0-flash-exp:free",
    "meta-llama/llama-3.3-70b-instruct:free",
    "mistralai/mistral-7b-instruct:free",
]

GROQ_MODELS = [
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "llama-3.3-70b-versatile",
]

CEREBRAS_MODELS = [
    "gpt-oss-120b",
]

# Groq models that require the reasoning_effort parameter
GROQ_REASONING_MODELS = {
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
}

CEREBRAS_REASONING_MODELS = {
    "gpt-oss-120b",
}

DEFAULT_MAX_COMPLETION_TOKENS = 1024


def _sdk_status_code(exc: Exception) -> Optional[int]:
    for attr in ("status_code", "status", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)

    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    if isinstance(value, int):
        return value
    return None


def _missing_sdk_error(provider: str, package: str):
    return ProviderError(
        provider,
        f"{provider} SDK is not installed. Install {package} before using this provider.",
    )


class ProviderError(Exception):
    def __init__(self, provider: str, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code

    @property
    def is_rate_limit(self) -> bool:
        text = str(self).upper()
        return self.status_code == 429 or "429" in text or "RATE_LIMIT" in text or "RESOURCE_EXHAUSTED" in text

    @property
    def is_auth_error(self) -> bool:
        text = str(self).upper()
        return self.status_code in (401, 403) or "401" in text or "403" in text or "UNAUTHENTICATED" in text

    @property
    def is_server_error(self) -> bool:
        text = str(self).upper()
        return (
            self.status_code is not None and 500 <= self.status_code < 600
        ) or any(token in text for token in ["500", "502", "503", "504", "INTERNAL", "UNAVAILABLE"])


class LLMClient:
    name = "base"

    def generate(self, api_key: str, model: str, prompt: str, config: Any = None, temperature: float = 0.1) -> str:
        raise NotImplementedError

    @staticmethod
    def _get(obj, key: str, default=None):
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    @classmethod
    def _message_content_to_text(cls, content) -> Optional[str]:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict):
                    text = part.get("text") or part.get("content")
                else:
                    text = getattr(part, "text", None) or getattr(part, "content", None)
                if text:
                    parts.append(str(text))
            return "\n".join(parts) if parts else None
        if content is None:
            return None
        return str(content)

    @classmethod
    def _chat_completion_to_text(cls, response) -> Optional[str]:
        choices = cls._get(response, "choices") or []
        if not choices:
            return None
        message = cls._get(choices[0], "message")
        content = cls._get(message, "content")
        return cls._message_content_to_text(content)

    @classmethod
    def _stream_to_text(cls, stream) -> str:
        parts = []
        for chunk in stream:
            choices = cls._get(chunk, "choices") or []
            if not choices:
                continue
            delta = cls._get(choices[0], "delta")
            content = cls._get(delta, "content")
            text = cls._message_content_to_text(content)
            if text:
                parts.append(text)
        return "".join(parts)

    @classmethod
    def _require_text(cls, provider: str, text: Optional[str]) -> str:
        if text is None or not str(text).strip():
            raise ProviderError(provider, "message content is None or empty.")
        return str(text)


class GeminiClient(LLMClient):
    name = "gemini"

    def generate(self, api_key: str, model: str, prompt: str, config: Any = None, temperature: float = 0.1) -> str:
        try:
            client = genai.Client(api_key=api_key)
            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=config,
            )
        except Exception as exc:
            raise ProviderError(self.name, str(exc)) from exc

        if response.text is None:
            raise ProviderError(self.name, "response.text is None (empty or blocked response).")
        return response.text


class GroqClient(LLMClient):
    name = "groq"

    def generate(self, api_key: str, model: str, prompt: str, config: Any = None, temperature: float = 0.1) -> str:
        if Groq is None:
            raise _missing_sdk_error(self.name, "groq")

        try:
            client = Groq(api_key=api_key)
            kwargs = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": temperature,
                "max_completion_tokens": DEFAULT_MAX_COMPLETION_TOKENS,
                "top_p": 1,
                "stream": True,
                "stop": None,
            }
            if model in GROQ_REASONING_MODELS:
                kwargs["reasoning_effort"] = "medium"

            stream = client.chat.completions.create(**kwargs)
            text = self._stream_to_text(stream)
        except Exception as exc:
            raise ProviderError(
                self.name,
                f"{self.name} SDK request failed: {exc}",
                _sdk_status_code(exc),
            ) from exc

        return self._require_text(self.name, text)


class CerebrasClient(LLMClient):
    name = "cerebras"

    def generate(self, api_key: str, model: str, prompt: str, config: Any = None, temperature: float = 0.1) -> str:
        if Cerebras is None:
            raise _missing_sdk_error(self.name, "cerebras-cloud-sdk")

        try:
            client = Cerebras(api_key=api_key)
            kwargs = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": temperature,
                "max_completion_tokens": DEFAULT_MAX_COMPLETION_TOKENS,
                "top_p": 1,
                "stream": True,
            }
            if model in CEREBRAS_REASONING_MODELS:
                kwargs["reasoning_effort"] = "medium"

            stream = client.chat.completions.create(**kwargs)
            text = self._stream_to_text(stream)
        except Exception as exc:
            raise ProviderError(
                self.name,
                f"{self.name} SDK request failed: {exc}",
                _sdk_status_code(exc),
            ) from exc

        return self._require_text(self.name, text)


class OpenRouterClient(LLMClient):
    name = "openrouter"

    def generate(self, api_key: str, model: str, prompt: str, config: Any = None, temperature: float = 0.1) -> str:
        if OpenRouter is None:
            raise _missing_sdk_error(self.name, "openrouter")

        try:
            with OpenRouter(api_key=api_key) as client:
                try:
                    response = client.chat.send(
                        model=model,
                        messages=[{"role": "user", "content": prompt}],
                        temperature=temperature,
                        max_completion_tokens=DEFAULT_MAX_COMPLETION_TOKENS,
                    )
                except TypeError:
                    response = client.chat.send(
                        model=model,
                        messages=[{"role": "user", "content": prompt}],
                        max_completion_tokens=DEFAULT_MAX_COMPLETION_TOKENS,
                    )
            text = self._chat_completion_to_text(response)
        except Exception as exc:
            raise ProviderError(
                self.name,
                f"{self.name} SDK request failed: {exc}",
                _sdk_status_code(exc),
            ) from exc

        return self._require_text(self.name, text)


@dataclass
class ProviderSpec:
    name: str
    keys: list[str]
    models: list[str]
    client: LLMClient
    dead_keys: set[str] = field(default_factory=set)

    def live_keys(self) -> list[str]:
        return [key for key in self.keys if key and key not in self.dead_keys]


class ProviderPool:
    def __init__(self, providers: list[ProviderSpec], log=None, name: str = "llm"):
        self.providers = [p for p in providers if p.keys and p.models]
        self.log = log or _logger
        self.name = name
        self.provider_idx = 0
        self.key_idx = 0
        self.model_idx = 0
        self.server_attempts: dict[str, int] = {}
        self._ensure_available()

    def has_available_provider(self) -> bool:
        return any(provider.live_keys() and provider.models for provider in self.providers)

    def total_slots(self) -> int:
        return sum(len(provider.live_keys()) * len(provider.models) for provider in self.providers)

    def describe(self) -> str:
        parts = []
        for provider in self.providers:
            parts.append(f"{provider.name}: {len(provider.live_keys())} key(s), {len(provider.models)} model(s)")
        return "; ".join(parts) if parts else "none"

    def current_provider(self) -> Optional[ProviderSpec]:
        if not self._ensure_available():
            return None
        return self.providers[self.provider_idx]

    def current_key(self) -> Optional[str]:
        provider = self.current_provider()
        if provider is None:
            return None
        return provider.keys[self.key_idx]

    def current_model(self) -> Optional[str]:
        provider = self.current_provider()
        if provider is None:
            return None
        return provider.models[self.model_idx]

    def current_label(self) -> str:
        provider = self.current_provider()
        if provider is None:
            return "no provider available"
        live_count = len(provider.live_keys())
        return (
            f"provider={provider.name} | key #{self.key_idx + 1}/{len(provider.keys)} "
            f"({live_count} live) | model={provider.models[self.model_idx]} "
            f"[{self.model_idx + 1}/{len(provider.models)}]"
        )

    def generate(self, prompt: str, config: Any = None, max_retries: int = 10, temperature: float = 0.1) -> str:
        if not self.has_available_provider():
            raise ProviderError(self.name, f"{self.name}: no provider has live keys/models.")

        max_attempts = max(1, max_retries) * max(1, self.total_slots())
        attempt = 0
        last_error: Optional[Exception] = None

        while attempt < max_attempts and self._ensure_available():
            provider = self.providers[self.provider_idx]
            api_key = provider.keys[self.key_idx]
            model = provider.models[self.model_idx]

            try:
                self.log.info(f"{self.name} provider call | {self.current_label()}")
                return provider.client.generate(
                    api_key=api_key,
                    model=model,
                    prompt=prompt,
                    config=config,
                    temperature=temperature,
                )
            except ProviderError as exc:
                last_error = exc
                attempt += 1
                if exc.is_auth_error:
                    provider.dead_keys.add(api_key)
                    self.log.warning(
                        f"{self.name}: dead key detected for provider={provider.name}; "
                        f"rotating key. error={str(exc)[:200]}"
                    )
                    self._rotate_key_or_provider()
                    continue

                if exc.is_rate_limit:
                    self.log.warning(
                        f"{self.name}: rate limit on {self.current_label()}; rotating model/key/provider. "
                        f"error={str(exc)[:200]}"
                    )
                    self._rotate_model_key_provider()
                    time.sleep(2)
                    continue

                if exc.is_server_error:
                    provider_attempt = self.server_attempts.get(provider.name, 0) + 1
                    self.server_attempts[provider.name] = provider_attempt
                    wait_time = min(60, 5 * (2 ** (provider_attempt - 1)))
                    wait_time += random.uniform(0, wait_time * 0.2)
                    self.log.warning(
                        f"{self.name}: server error from provider={provider.name} "
                        f"(attempt {provider_attempt}/{max_retries}); sleeping {wait_time:.1f}s. "
                        f"error={str(exc)[:200]}"
                    )
                    time.sleep(wait_time)
                    if provider_attempt >= max_retries:
                        self.server_attempts[provider.name] = 0
                        self._rotate_provider()
                    continue

                self.log.error(
                    f"{self.name}: non-retryable provider error on {self.current_label()}; "
                    f"rotating. error={str(exc)[:200]}",
                    exc_info=True,
                )
                self._rotate_model_key_provider()

        raise ProviderError(self.name, f"{self.name}: max retries exceeded. last_error={last_error}")

    def _ensure_available(self) -> bool:
        if not self.providers:
            return False

        checked_providers = 0
        while checked_providers < len(self.providers):
            provider = self.providers[self.provider_idx]
            if provider.models and provider.live_keys():
                if self.model_idx >= len(provider.models):
                    self.model_idx = 0
                if self.key_idx >= len(provider.keys):
                    self.key_idx = 0
                checked_keys = 0
                while checked_keys < len(provider.keys):
                    key = provider.keys[self.key_idx]
                    if key and key not in provider.dead_keys:
                        return True
                    self.key_idx = (self.key_idx + 1) % len(provider.keys)
                    checked_keys += 1

            self.provider_idx = (self.provider_idx + 1) % len(self.providers)
            self.key_idx = 0
            self.model_idx = 0
            checked_providers += 1

        return False

    def _rotate_model_key_provider(self):
        provider = self.providers[self.provider_idx]
        if self.model_idx + 1 < len(provider.models):
            self.model_idx += 1
            return
        self._rotate_key_or_provider()

    def _rotate_key_or_provider(self):
        provider = self.providers[self.provider_idx]
        self.model_idx = 0
        next_key_idx = self.key_idx + 1
        while next_key_idx < len(provider.keys):
            if provider.keys[next_key_idx] and provider.keys[next_key_idx] not in provider.dead_keys:
                self.key_idx = next_key_idx
                return
            next_key_idx += 1
        self._rotate_provider()

    def _rotate_provider(self):
        if not self.providers:
            return
        self.provider_idx = (self.provider_idx + 1) % len(self.providers)
        self.key_idx = 0
        self.model_idx = 0
        self._ensure_available()


def _clean_keys(keys) -> list[str]:
    return [str(key).strip() for key in (keys or []) if key and str(key).strip()]


def build_extraction_providers(gemini_keys, groq_keys, openrouter_keys, cerebras_keys) -> list[ProviderSpec]:
    return [
        ProviderSpec(
            name="gemini",
            keys=_clean_keys(gemini_keys),
            models=list(DEFAULT_GEMINI_MODELS),
            client=GeminiClient(),
        ),
        ProviderSpec(
            name="openrouter",
            keys=_clean_keys(openrouter_keys),
            models=list(OPENROUTER_MODELS),
            client=OpenRouterClient(),
        ),
        ProviderSpec(
            name="groq",
            keys=_clean_keys(groq_keys),
            models=list(GROQ_MODELS),
            client=GroqClient(),
        ),
        ProviderSpec(
            name="cerebras",
            keys=_clean_keys(cerebras_keys),
            models=list(CEREBRAS_MODELS),
            client=CerebrasClient(),
        ),
    ]


def build_relevance_providers(gemini_keys, groq_keys, cerebras_keys) -> list[ProviderSpec]:
    return [
        ProviderSpec(
            name="groq",
            keys=_clean_keys(groq_keys),
            models=list(GROQ_MODELS),
            client=GroqClient(),
        ),
        ProviderSpec(
            name="cerebras",
            keys=_clean_keys(cerebras_keys),
            models=list(CEREBRAS_MODELS),
            client=CerebrasClient(),
        ),
        ProviderSpec(
            name="gemini",
            keys=_clean_keys(gemini_keys),
            models=list(DEFAULT_GEMINI_MODELS),
            client=GeminiClient(),
        ),
    ]