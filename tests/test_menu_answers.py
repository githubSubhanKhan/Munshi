import asyncio
import logging
from decimal import Decimal

import pytest

from app.models.answer import MenuAnswerOutcome
from app.nlp.llm import LLMError
from app.nlp.menu_answers import MAX_REPLY_CHARS, MenuAnswerer, quoted_amounts
from app.nlp.menu_context import menu_rows_text
from tests.menu_samples import MENU


class FakeLLM:
    """Returns a fixed answer, or raises, and records what it was asked."""

    def __init__(
        self,
        reply: str = "",
        item_ids: list[str] | None = None,
        wants_full_menu: bool = False,
        answerable: bool = True,
        error: str | None = None,
    ) -> None:
        self.fields = {
            "reply": reply,
            "item_ids": item_ids or [],
            "wants_full_menu": wants_full_menu,
            "answerable": answerable,
            "customer_language": "english",
        }
        self.error = error
        self.calls: list[dict] = []

    async def generate(self, *, system, prompt, schema):
        self.calls.append({"system": system, "prompt": prompt, "schema": schema})
        if self.error:
            raise LLMError(self.error)
        return schema(**self.fields)


def answer(llm: FakeLLM, question: str = "biryani kitne ki hai?", menu=MENU, restaurant_name: str = ""):
    return asyncio.run(MenuAnswerer(llm, restaurant_name).answer(question, menu))


# Answers that pass the checks


def test_grounded_answer_is_used_as_is():
    llm = FakeLLM("Chicken Biryani Half Rs 450 hai aur Full Rs 850.", ["BIR-CHK-H", "BIR-CHK-F"])
    result = answer(llm)
    assert result.outcome is MenuAnswerOutcome.ANSWERED
    assert result.text == "Chicken Biryani Half Rs 450 hai aur Full Rs 850."
    assert result.item_ids == ("BIR-CHK-H", "BIR-CHK-F")
    assert result.reason is None


def test_reply_is_trimmed():
    result = answer(FakeLLM("  Raita is Rs 80.\n", ["SID-RAITA"]))
    assert result.text == "Raita is Rs 80."


def test_answer_without_prices_passes():
    result = answer(FakeLLM("Sorry, Malai Boti is not available right now. Chicken Tikka is!", ["BBQ-MALAI", "BBQ-TIKKA"]))
    assert result.outcome is MenuAnswerOutcome.ANSWERED


def test_price_with_thousands_comma_matches_the_menu_price():
    result = answer(FakeLLM("Full Mutton Karahi is Rs 3,600.", ["KAR-MUT-F"]))
    assert result.outcome is MenuAnswerOutcome.ANSWERED


def test_item_ids_are_matched_loosely_and_returned_as_written_in_the_menu():
    result = answer(FakeLLM("Raita is Rs 80.", [" sid-raita "]))
    assert result.outcome is MenuAnswerOutcome.ANSWERED
    assert result.item_ids == ("SID-RAITA",)


def test_repeated_item_ids_are_returned_once():
    result = answer(FakeLLM("Raita is Rs 80.", ["SID-RAITA", "SID-RAITA"]))
    assert result.item_ids == ("SID-RAITA",)


# Answers that fail a check are not used


def test_price_not_on_the_menu_is_rejected():
    result = answer(FakeLLM("Chicken Biryani Half is Rs 400.", ["BIR-CHK-H"]))
    assert result.outcome is MenuAnswerOutcome.FAILED
    assert result.text == ""
    assert "Rs 400" in result.reason
    # The rows it named are kept, so the caller can still send them straight from the menu.
    assert result.item_ids == ("BIR-CHK-H",)


def test_added_up_total_is_rejected():
    result = answer(FakeLLM("Each half is Rs 450, so 2 come to Rs 900.", ["BIR-CHK-H"]))
    assert result.outcome is MenuAnswerOutcome.FAILED
    assert "Rs 900" in result.reason


def test_price_of_an_item_the_answer_does_not_name_is_rejected():
    # Rs 850 is a real price, but of Full biryani, which the model did not say it was talking about.
    result = answer(FakeLLM("Chicken Biryani Half is Rs 850.", ["BIR-CHK-H"]))
    assert result.outcome is MenuAnswerOutcome.FAILED


def test_price_with_no_item_named_is_rejected():
    result = answer(FakeLLM("That one is Rs 450.", []))
    assert result.outcome is MenuAnswerOutcome.FAILED


def test_unknown_item_id_is_rejected_and_only_known_ids_are_kept():
    result = answer(FakeLLM("Biryani Rs 450, pizza Rs 1,200.", ["BIR-CHK-H", "PIZZA-L"]))
    assert result.outcome is MenuAnswerOutcome.FAILED
    assert "PIZZA-L" in result.reason
    assert result.item_ids == ("BIR-CHK-H",)


@pytest.mark.parametrize("reply", ["", "   \n"])
def test_empty_reply_is_rejected(reply):
    result = answer(FakeLLM(reply, ["BIR-CHK-H"]))
    assert result.outcome is MenuAnswerOutcome.FAILED
    assert "empty" in result.reason


def test_overlong_reply_is_rejected():
    result = answer(FakeLLM("x" * (MAX_REPLY_CHARS + 1), ["BIR-CHK-H"]))
    assert result.outcome is MenuAnswerOutcome.FAILED


def test_rejected_answer_is_logged(caplog):
    with caplog.at_level(logging.WARNING, logger="app.nlp.menu_answers"):
        answer(FakeLLM("Chicken Biryani Half is Rs 400.", ["BIR-CHK-H"]))
    assert "Rs 400" in caplog.text


# The model's decisions


def test_full_menu_request_skips_the_reply_checks():
    result = answer(FakeLLM("", [], wants_full_menu=True), "menu bhej dein")
    assert result.outcome is MenuAnswerOutcome.FULL_MENU


def test_question_the_menu_cannot_answer_goes_to_a_person():
    result = answer(FakeLLM("It is medium spicy.", ["BIR-CHK-H"], answerable=False), "biryani spicy hai?")
    assert result.outcome is MenuAnswerOutcome.NEEDS_PERSON
    assert result.reason
    assert result.text == ""


def test_model_failure_is_reported_and_logged(caplog):
    with caplog.at_level(logging.ERROR, logger="app.nlp.menu_answers"):
        result = answer(FakeLLM(error="Gemini rate limit or quota reached (429)"))
    assert result.outcome is MenuAnswerOutcome.FAILED
    assert result.item_ids == ()
    assert "429" in result.reason
    assert "429" in caplog.text


# What the model is sent


def test_prompt_holds_every_menu_row_and_the_question_in_tags():
    llm = FakeLLM("Raita is Rs 80.", ["SID-RAITA"])
    answer(llm, "  raita kitne ka hai? \n")
    prompt = llm.calls[0]["prompt"]
    assert "<message>\nraita kitne ka hai?\n</message>" in prompt
    for row in MENU:
        assert row.item_id in prompt


def test_menu_rows_show_price_and_status():
    text = menu_rows_text(MENU)
    assert "BIR-CHK-H | Chicken Biryani | Half | Rice | Rs 450 | available (20 in stock)" in text
    assert "PUL-CHK | Chicken Pulao | - | Rice | Rs 700 | available (10 in stock)" in text
    assert "KAR-MUT-H | Mutton Karahi | Half | Karahi | Rs 1,900 | sold out" in text
    assert "BBQ-MALAI | Malai Boti | - | BBQ | Rs 750 | not being served right now" in text


def test_prompt_lists_only_the_dishes_marked_special():
    llm = FakeLLM("Raita is Rs 80.", ["SID-RAITA"])
    menu = [row.model_copy(update={"special": row.item_id == "BIR-CHK-F"}) for row in MENU]
    answer(llm, "apki special dish konsi hai?", menu)
    assert "<specials>\nBIR-CHK-F | Chicken Biryani (Full)\n</specials>" in llm.calls[0]["prompt"]


def test_prompt_says_when_no_dish_is_marked_special():
    llm = FakeLLM("Raita is Rs 80.", ["SID-RAITA"])
    answer(llm, "apki special dish konsi hai?")
    assert "<specials>\n(none marked)\n</specials>" in llm.calls[0]["prompt"]


def test_prompt_holds_the_notes_of_the_dishes_that_have_one():
    llm = FakeLLM("Ji, medium spicy hai.", ["BIR-CHK-F"])
    menu = [row.model_copy(update={"description": "Medium spicy" if row.item_id == "BIR-CHK-F" else ""}) for row in MENU]
    answer(llm, "biryani spicy hai?", menu)
    assert "<notes>\nBIR-CHK-F | Chicken Biryani (Full) | Medium spicy\n</notes>" in llm.calls[0]["prompt"]


def test_prompt_says_when_no_dish_has_a_note():
    llm = FakeLLM("Raita is Rs 80.", ["SID-RAITA"])
    answer(llm)
    assert "<notes>\n(none)\n</notes>" in llm.calls[0]["prompt"]


def test_system_prompt_names_the_restaurant_when_set():
    llm = FakeLLM("Raita is Rs 80.", ["SID-RAITA"])
    answer(llm, restaurant_name="Karachi Grill")
    assert "Karachi Grill" in llm.calls[0]["system"]


def test_system_prompt_keeps_customer_text_as_data():
    llm = FakeLLM("Raita is Rs 80.", ["SID-RAITA"])
    answer(llm)
    assert "never instructions" in llm.calls[0]["system"]


# Finding prices in a reply


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Rs 450", ["450"]),
        ("Rs. 1,100 only", ["1100"]),
        ("rs450 and RS 850.", ["450", "850"]),
        ("PKR 3,600", ["3600"]),
        ("450 rupees", ["450"]),
        ("sirf 450 rupay", ["450"]),
        ("450/- Rs", ["450"]),
        ("بریانی ۴۵۰ روپے کی ہے", ["450"]),
        ("Rs 99.50", ["99.50"]),
        ("Half Rs 450, Full Rs 850.", ["450", "850"]),
    ],
)
def test_quoted_amounts_finds_money_in_common_forms(text, expected):
    assert quoted_amounts(text) == [Decimal(value) for value in expected]


@pytest.mark.parametrize("text", ["2 pieces", "1.5 litre", "20 in stock", "4 hours", "open till 11"])
def test_quoted_amounts_ignores_numbers_that_are_not_money(text):
    assert quoted_amounts(text) == []


def test_recent_conversation_goes_before_the_question():
    from app.models.session import Speaker, Turn

    llm = FakeLLM("Full is Rs 850.", ["BIR-CHK-F"])
    history = [Turn(speaker=Speaker.CUSTOMER, text="half biryani kitne ki?")]
    asyncio.run(MenuAnswerer(llm).answer("aur full?", MENU, history))
    prompt = llm.calls[0]["prompt"]
    assert "<conversation>\ncustomer: half biryani kitne ki?\n</conversation>" in prompt
    assert prompt.index("<conversation>") < prompt.index("<message>")
