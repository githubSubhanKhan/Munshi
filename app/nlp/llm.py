"""Calls to the language model (Google Gemini).

The only module that knows which LLM provider is used. Everything else in app/nlp asks for a
reply in the shape of a Pydantic model and gets that model back, so the provider can be swapped
by replacing this file.
"""

from functools import lru_cache
from typing import Protocol, TypeVar

from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from app.config import get_settings

T = TypeVar("T", bound=BaseModel)

# One retry for a brief overload or rate limit. More would keep a customer waiting too long.
DEFAULT_RETRY_ATTEMPTS = 2


class LLMError(Exception):
    """The model could not be reached, refused the request, or returned something unusable."""


class StructuredLLM(Protocol):
    async def generate(self, *, system: str, prompt: str, schema: type[T]) -> T: ...


class GeminiLLM:
    def __init__(
        self,
        api_key: str,
        model: str,
        timeout_seconds: float,
        retry_attempts: int = DEFAULT_RETRY_ATTEMPTS,
    ) -> None:
        self._model = model
        self._client = None
        if api_key:
            self._client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(
                    timeout=int(timeout_seconds * 1000),
                    retry_options=types.HttpRetryOptions(attempts=retry_attempts),
                ),
            )

    async def generate(self, *, system: str, prompt: str, schema: type[T]) -> T:
        """Ask the model for a reply that fits schema, using Gemini's structured output mode.

        The schema is enforced by the API, so the reply is parsed into the model directly
        instead of being picked out of free text.
        """
        if self._client is None:
            raise LLMError("LLM_API_KEY is not set in .env")
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=self._model, contents=prompt, config=config
            )
        except errors.APIError as exc:
            raise LLMError(_describe_api_error(exc, self._model)) from exc
        except Exception as exc:
            # Network failures and timeouts surface as the HTTP library's own exceptions.
            raise LLMError(f"Gemini request failed: {exc!r}") from exc
        parsed = response.parsed
        if not isinstance(parsed, schema):
            raise LLMError(f"Gemini did not return a valid {schema.__name__}: {response.text!r}")
        return parsed


def _describe_api_error(exc: errors.APIError, model: str) -> str:
    if exc.code in (400, 401, 403) and "API key" in (exc.message or ""):
        return f"Gemini rejected LLM_API_KEY ({exc.code}): {exc.message}"
    if exc.code == 404:
        return f"Gemini model {model!r} not found (404). Set LLM_MODEL in .env to a current model. {exc.message}"
    if exc.code == 429:
        return f"Gemini rate limit or quota reached (429): {exc.message}"
    return f"Gemini API error {exc.code} {exc.status}: {exc.message}"


@lru_cache
def get_llm() -> GeminiLLM:
    settings = get_settings()
    return GeminiLLM(settings.llm_api_key, settings.llm_model, settings.llm_timeout_seconds)
