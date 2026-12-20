"""The Gemini wrapper must turn every failure into an LLMError. No network: the SDK call is replaced."""

import asyncio
from types import SimpleNamespace

import pytest
from google.genai import errors
from pydantic import BaseModel

from app.models.media import MediaFile
from app.nlp.llm import GeminiLLM, LLMError, gemini_audio_type


class Answer(BaseModel):
    value: str


class FakeModels:
    def __init__(self, result=None, error: Exception | None = None):
        self.result = result
        self.error = error
        self.kwargs = None

    async def generate_content(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.result


def make_llm(result=None, error=None) -> tuple[GeminiLLM, FakeModels]:
    llm = GeminiLLM("test-key", "gemini-test", timeout_seconds=5)
    models = FakeModels(result, error)
    llm._client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return llm, models


def generate(llm: GeminiLLM):
    return asyncio.run(llm.generate(system="sys", prompt="hello", schema=Answer))


def api_error(code: int, message: str, status: str = "ERROR") -> errors.APIError:
    cls = errors.ClientError if code < 500 else errors.ServerError
    return cls(code, {"error": {"code": code, "message": message, "status": status}})


def test_parsed_reply_is_returned_and_request_uses_structured_output():
    llm, models = make_llm(SimpleNamespace(parsed=Answer(value="ok"), text='{"value":"ok"}'))
    assert generate(llm) == Answer(value="ok")
    assert models.kwargs["model"] == "gemini-test"
    assert models.kwargs["contents"] == "hello"
    config = models.kwargs["config"]
    assert config.system_instruction == "sys"
    assert config.response_mime_type == "application/json"
    assert config.response_schema is Answer


def test_audio_is_sent_before_the_prompt_as_gemini_names_its_type():
    llm, models = make_llm(SimpleNamespace(parsed=Answer(value="ok"), text='{"value":"ok"}'))
    audio = MediaFile(content=b"OggS voice", mime_type="audio/ogg; codecs=opus")
    assert asyncio.run(llm.generate(system="sys", prompt="hello", schema=Answer, audio=audio)) == Answer(value="ok")
    [part, prompt] = models.kwargs["contents"]
    assert part.inline_data.data == b"OggS voice"
    assert part.inline_data.mime_type == "audio/ogg"
    assert prompt == "hello"


@pytest.mark.parametrize(
    "mime_type, expected",
    [
        ("audio/ogg; codecs=opus", "audio/ogg"),
        ("audio/mpeg", "audio/mp3"),
        ("Audio/AAC", "audio/aac"),
        ("audio/wav", "audio/wav"),
    ],
)
def test_audio_types_are_named_as_gemini_names_them(mime_type, expected):
    assert gemini_audio_type(mime_type) == expected


def test_missing_api_key_fails_without_calling_the_api():
    with pytest.raises(LLMError, match="LLM_API_KEY is not set"):
        generate(GeminiLLM("", "gemini-test", timeout_seconds=5))


def test_reply_that_does_not_fit_the_schema_is_an_error():
    llm, _ = make_llm(SimpleNamespace(parsed=None, text="not json"))
    with pytest.raises(LLMError, match="did not return a valid Answer"):
        generate(llm)


@pytest.mark.parametrize(
    "code, message, expected",
    [
        (400, "API key not valid. Please pass a valid API key.", "rejected LLM_API_KEY"),
        (404, "models/gemini-test is not found", "Set LLM_MODEL"),
        (429, "Resource has been exhausted", "rate limit or quota"),
        (503, "The model is overloaded", "Gemini API error 503"),
    ],
)
def test_api_errors_become_llm_errors_that_say_what_to_fix(code, message, expected):
    llm, _ = make_llm(error=api_error(code, message))
    with pytest.raises(LLMError, match=expected):
        generate(llm)


def test_network_failure_becomes_llm_error():
    llm, _ = make_llm(error=ConnectionError("no route to host"))
    with pytest.raises(LLMError, match="request failed"):
        generate(llm)
