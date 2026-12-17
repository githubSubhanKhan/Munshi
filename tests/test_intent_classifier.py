import asyncio
import logging

import pytest

from app.models.intent import Confidence, Intent
from app.nlp.intent_classifier import MAX_MESSAGE_CHARS, SYSTEM_PROMPT, IntentClassifier
from app.nlp.llm import LLMError


class FakeLLM:
    """Returns a fixed classification, or raises, and records what it was asked."""

    def __init__(self, intent: Intent = Intent.GREETING, confidence: Confidence = Confidence.HIGH, error: str | None = None):
        self.intent = intent
        self.confidence = confidence
        self.error = error
        self.calls: list[dict] = []

    async def generate(self, *, system, prompt, schema):
        self.calls.append({"system": system, "prompt": prompt, "schema": schema})
        if self.error:
            raise LLMError(self.error)
        return schema(intent=self.intent, confidence=self.confidence)


def classify(llm: FakeLLM, text: str | None):
    return asyncio.run(IntentClassifier(llm).classify(text))


@pytest.mark.parametrize("intent", [i for i in Intent if i is not Intent.UNCLEAR])
@pytest.mark.parametrize("confidence", [Confidence.HIGH, Confidence.MEDIUM])
def test_confident_answer_is_used_without_handoff(intent, confidence):
    result = classify(FakeLLM(intent, confidence), "biryani kitne ki hai?")
    assert result.intent is intent
    assert result.confidence is confidence
    assert not result.needs_handoff


def test_low_confidence_is_flagged_for_handoff_with_the_best_guess():
    result = classify(FakeLLM(Intent.ORDER_INTENT, Confidence.LOW), "wo wala de do")
    assert result.intent is Intent.ORDER_INTENT
    assert result.needs_handoff
    assert "not confident" in result.handoff_reason
    assert "order_intent" in result.handoff_reason


@pytest.mark.parametrize("confidence", list(Confidence))
def test_unclear_is_always_flagged_for_handoff(confidence):
    result = classify(FakeLLM(Intent.UNCLEAR, confidence), "asdfgh")
    assert result.intent is Intent.UNCLEAR
    assert result.needs_handoff


def test_model_failure_is_flagged_for_handoff_and_logged(caplog):
    with caplog.at_level(logging.ERROR, logger="app.nlp.intent_classifier"):
        result = classify(FakeLLM(error="Gemini rate limit or quota reached (429)"), "menu bhej dein")
    assert result.intent is Intent.UNCLEAR
    assert result.confidence is Confidence.LOW
    assert result.needs_handoff
    assert "429" in result.handoff_reason
    assert "429" in caplog.text


@pytest.mark.parametrize("text", [None, "", "   \n "])
def test_message_without_text_is_flagged_without_calling_the_model(text):
    llm = FakeLLM()
    result = classify(llm, text)
    assert result.needs_handoff
    assert llm.calls == []


def test_customer_text_is_sent_inside_message_tags_and_trimmed():
    llm = FakeLLM()
    classify(llm, "  2 chicken biryani bhej do \n")
    prompt = llm.calls[0]["prompt"]
    assert "<message>\n2 chicken biryani bhej do\n</message>" in prompt


def test_very_long_message_is_cut():
    llm = FakeLLM()
    classify(llm, "a" * (MAX_MESSAGE_CHARS + 500))
    assert "a" * MAX_MESSAGE_CHARS + "\n</message>" in llm.calls[0]["prompt"]


def test_system_prompt_describes_every_intent():
    # Adding an intent without telling the model what it means would make it unreachable.
    for intent in Intent:
        assert f"- {intent.value}:" in SYSTEM_PROMPT


def test_reply_schema_only_allows_known_intents_and_confidences():
    llm = FakeLLM()
    classify(llm, "hi")
    schema = llm.calls[0]["schema"].model_json_schema()
    definitions = schema["$defs"]
    assert set(definitions["Intent"]["enum"]) == {i.value for i in Intent}
    assert set(definitions["Confidence"]["enum"]) == {c.value for c in Confidence}


def test_recent_conversation_goes_before_the_message():
    from app.models.session import Speaker, Turn

    llm = FakeLLM()
    history = [Turn(speaker=Speaker.BOT, text="Which biryani? Chicken or Beef?")]
    asyncio.run(IntentClassifier(llm).classify("chicken full", history))
    prompt = llm.calls[0]["prompt"]
    assert "<conversation>\nrestaurant: Which biryani? Chicken or Beef?\n</conversation>" in prompt
    assert prompt.index("<conversation>") < prompt.index("<message>\nchicken full\n</message>")


def test_first_message_has_no_conversation_block():
    llm = FakeLLM()
    classify(llm, "hi")
    assert "<conversation>" not in llm.calls[0]["prompt"]


def test_conversation_block_keeps_only_the_latest_turns():
    from app.models.session import Speaker, Turn
    from app.nlp.conversation import PROMPT_TURNS, conversation_block

    history = [Turn(speaker=Speaker.CUSTOMER, text=f"message {n}") for n in range(PROMPT_TURNS + 3)]
    block = conversation_block(history)
    assert "message 2\n" not in block
    assert f"message {PROMPT_TURNS + 2}" in block
