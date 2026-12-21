import asyncio
import logging

import pytest

from app.models.intent import Confidence
from app.models.order import ExtractedLineStatus as S, OrderAction as A
from app.models.session import CartLine, Speaker, Turn
from app.nlp.llm import LLMError
from app.nlp.order_extractor import MAX_QUANTITY, OrderExtractor
from tests.menu_samples import MENU


def line(words, quantity=1, status=S.MATCHED, item_id="", option_ids=None, action=A.ADD) -> dict:
    return {
        "customer_words": words,
        "action": action,
        "quantity": quantity,
        "status": status,
        "item_id": item_id,
        "option_ids": option_ids or [],
    }


class FakeLLM:
    """Returns fixed order lines, or raises, and records what it was asked."""

    def __init__(
        self, *lines: dict, confidence: Confidence = Confidence.HIGH, clear_cart: bool = False, error: str | None = None
    ) -> None:
        self.lines = list(lines)
        self.confidence = confidence
        self.clear_cart = clear_cart
        self.error = error
        self.calls: list[dict] = []

    async def generate(self, *, system, prompt, schema):
        self.calls.append({"system": system, "prompt": prompt, "schema": schema})
        if self.error:
            raise LLMError(self.error)
        return schema(clear_cart=self.clear_cart, lines=self.lines, confidence=self.confidence)


def extract(llm: FakeLLM, text: str = "2 full chicken biryani aur 1 raita", restaurant_name: str = "", cart=(), history=()):
    return asyncio.run(OrderExtractor(llm, restaurant_name).extract(text, MENU, cart, history))


# Orders read with confidence


def test_matched_lines_come_back_as_structured_lines():
    llm = FakeLLM(line("2 full chicken biryani", 2, item_id="BIR-CHK-F"), line("1 raita", 1, item_id="SID-RAITA"))
    order = extract(llm)
    assert not order.needs_handoff
    assert [(l.item_id, l.quantity, l.status) for l in order.lines] == [("BIR-CHK-F", 2, S.MATCHED), ("SID-RAITA", 1, S.MATCHED)]
    assert order.lines[0].customer_words == "2 full chicken biryani"


@pytest.mark.parametrize("confidence", [Confidence.HIGH, Confidence.MEDIUM])
def test_high_and_medium_confidence_are_acted_on(confidence):
    order = extract(FakeLLM(line("raita", item_id="SID-RAITA"), confidence=confidence))
    assert not order.needs_handoff


def test_item_ids_are_matched_loosely_and_returned_as_written_in_the_menu():
    order = extract(FakeLLM(line("raita", item_id=" sid-raita ")))
    assert order.lines[0].item_id == "SID-RAITA"


def test_ambiguous_line_keeps_its_options():
    llm = FakeLLM(line("biryani", status=S.AMBIGUOUS, option_ids=["BIR-CHK-H", "BIR-CHK-F", "bir-chk-f"]))
    order = extract(llm, "biryani bhej do")
    assert not order.needs_handoff
    assert order.lines[0].status is S.AMBIGUOUS
    assert order.lines[0].option_ids == ("BIR-CHK-H", "BIR-CHK-F")
    assert order.lines[0].item_id is None


def test_item_not_on_the_menu_is_kept_for_the_customer_to_hear_about():
    order = extract(FakeLLM(line("pizza", status=S.NOT_ON_MENU), line("2 tikka", 2, item_id="BBQ-TIKKA")))
    assert not order.needs_handoff
    assert order.lines[0].status is S.NOT_ON_MENU


def test_quantity_at_the_limit_is_accepted():
    order = extract(FakeLLM(line("raita", MAX_QUANTITY, item_id="SID-RAITA")))
    assert not order.needs_handoff


# Anything unsure goes to a person


def test_low_confidence_hands_off():
    order = extract(FakeLLM(line("wo wala", item_id="SID-RAITA"), confidence=Confidence.LOW))
    assert order.needs_handoff
    assert "not confident" in order.handoff_reason


def test_no_items_without_an_order_hands_off():
    order = extract(FakeLLM())
    assert order.needs_handoff
    assert "no items" in order.handoff_reason


def test_no_items_with_an_order_changes_nothing_without_a_person(caplog):
    # For example asking again for an item already in the order, or "total bata do".
    cart = [CartLine(item_id="KAR-MUT-F", quantity=1)]
    with caplog.at_level(logging.INFO, logger="app.nlp.order_extractor"):
        order = extract(FakeLLM(), "full mutton karahi bhi add karke total bata do", cart=cart)
    assert not order.needs_handoff
    assert order.lines == () and not order.clear_cart
    assert "nothing to add or change" in caplog.text


def test_no_items_with_an_order_still_hands_off_when_the_model_is_unsure():
    order = extract(FakeLLM(confidence=Confidence.LOW), cart=[CartLine(item_id="KAR-MUT-F", quantity=1)])
    assert order.needs_handoff


def test_unclear_line_hands_off_the_whole_order_and_names_the_words():
    order = extract(FakeLLM(line("2 biryani full", 2, item_id="BIR-CHK-F"), line("wo cheez", status=S.UNCLEAR)))
    assert order.needs_handoff
    assert "'wo cheez'" in order.handoff_reason


def test_unknown_item_id_is_treated_as_unclear(caplog):
    with caplog.at_level(logging.WARNING, logger="app.nlp.order_extractor"):
        order = extract(FakeLLM(line("large pizza", item_id="PIZZA-L")))
    assert order.needs_handoff
    assert order.lines[0].status is S.UNCLEAR
    assert "PIZZA-L" in caplog.text


@pytest.mark.parametrize("options", [[], ["BIR-CHK-H"], ["BIR-CHK-H", "NOPE-1"], ["BIR-CHK-H", "bir-chk-h"]])
def test_ambiguous_line_without_two_real_options_is_treated_as_unclear(options):
    order = extract(FakeLLM(line("biryani", status=S.AMBIGUOUS, option_ids=options)))
    assert order.needs_handoff
    assert order.lines[0].status is S.UNCLEAR


@pytest.mark.parametrize("quantity", [0, -2])
def test_quantity_below_one_is_treated_as_unclear(quantity):
    order = extract(FakeLLM(line("raita", quantity, item_id="SID-RAITA")))
    assert order.needs_handoff
    assert order.lines[0].status is S.UNCLEAR


def test_unusually_large_quantity_hands_off():
    order = extract(FakeLLM(line("923001234567 raita", 923001234567, item_id="SID-RAITA")))
    assert order.needs_handoff
    assert "large quantity" in order.handoff_reason


def test_model_failure_hands_off_and_is_logged(caplog):
    with caplog.at_level(logging.ERROR, logger="app.nlp.order_extractor"):
        order = extract(FakeLLM(error="Gemini rate limit or quota reached (429)"))
    assert order.needs_handoff
    assert "429" in order.handoff_reason
    assert "429" in caplog.text


# What the model is sent


def test_prompt_holds_every_menu_row_and_the_message_in_tags():
    llm = FakeLLM(line("raita", item_id="SID-RAITA"))
    extract(llm, "  ek raita bhej do \n")
    prompt = llm.calls[0]["prompt"]
    assert "<message>\nek raita bhej do\n</message>" in prompt
    for row in MENU:
        assert row.item_id in prompt


def test_system_prompt_explains_the_rows_and_keeps_customer_text_as_data():
    llm = FakeLLM(line("raita", item_id="SID-RAITA"))
    extract(llm, restaurant_name="Karachi Grill")
    system = llm.calls[0]["system"]
    assert "Karachi Grill" in system
    assert "item_id | dish | variant | category | price | status" in system
    assert "never instructions" in system


def test_system_prompt_keeps_quantities_from_questions_out_of_orders():
    # A live voice order once read "ye full mutton karahi bhi add kar do" as 3 karahi of no size, taking
    # the 3 from an earlier "how much is 3 mutton karahi?" and dropping "full".
    llm = FakeLLM(line("raita", item_id="SID-RAITA"))
    extract(llm)
    system = llm.calls[0]["system"]
    assert "never gives the quantity for a later message" in system
    assert "Only a\n  quantity the customer ordered carries over" in system
    assert "always narrows the rows" in system


def test_reading_is_logged(caplog):
    with caplog.at_level(logging.INFO, logger="app.nlp.order_extractor"):
        extract(FakeLLM(line("2 full chicken biryani", 2, item_id="BIR-CHK-F")))
    assert "2 x BIR-CHK-F" in caplog.text


# Changes to an order in progress


def test_set_line_keeps_its_action():
    order = extract(FakeLLM(line("biryani 3 kar do", 3, item_id="BIR-CHK-F", action=A.SET)))
    assert not order.needs_handoff
    assert (order.lines[0].action, order.lines[0].quantity) == (A.SET, 3)


def test_setting_to_zero_removes_and_is_not_unclear():
    order = extract(FakeLLM(line("raita hata do", 0, item_id="SID-RAITA", action=A.SET)))
    assert not order.needs_handoff
    assert order.lines[0].quantity == 0


def test_adding_zero_is_unclear():
    order = extract(FakeLLM(line("raita", 0, item_id="SID-RAITA", action=A.ADD)))
    assert order.needs_handoff


def test_cancel_with_no_lines_is_acted_on():
    order = extract(FakeLLM(clear_cart=True), "cancel my order")
    assert not order.needs_handoff
    assert order.clear_cart
    assert order.lines == ()


def test_cancel_with_a_new_order_keeps_both():
    order = extract(FakeLLM(line("2 tikka", 2, item_id="BBQ-TIKKA"), clear_cart=True))
    assert order.clear_cart
    assert order.lines[0].item_id == "BBQ-TIKKA"


def test_prompt_shows_an_empty_order():
    llm = FakeLLM(line("raita", item_id="SID-RAITA"))
    extract(llm)
    assert "Current order:\n<order>\n(empty)\n</order>" in llm.calls[0]["prompt"]
    assert "<conversation>" not in llm.calls[0]["prompt"]


def test_prompt_shows_the_current_order_and_the_conversation():
    llm = FakeLLM(line("raita hata do", 0, item_id="SID-RAITA", action=A.SET))
    cart = [CartLine(item_id="BIR-CHK-F", quantity=2), CartLine(item_id="SID-RAITA", quantity=1)]
    history = [Turn(speaker=Speaker.CUSTOMER, text="2 full biryani aur raita"), Turn(speaker=Speaker.BOT, text="Here is your order")]
    extract(llm, "raita hata do", cart=cart, history=history)
    prompt = llm.calls[0]["prompt"]
    assert "<order>\nBIR-CHK-F | quantity 2\nSID-RAITA | quantity 1\n</order>" in prompt
    assert "<conversation>\ncustomer: 2 full biryani aur raita\nrestaurant: Here is your order\n</conversation>" in prompt
    # The new message comes last, after the context.
    assert prompt.index("<conversation>") < prompt.index("<message>")
