import asyncio
import logging

import pytest

from app.agent import router as router_module
from app.agent.router import IntentRouter
from app.models.answer import MenuAnswer, MenuAnswerOutcome
from app.models.intent import Confidence, Intent, IntentResult
from app.models.message import IncomingMessage
from app.models.order import ExtractedLine, ExtractedLineStatus, ExtractedOrder
from app.nlp.menu_answers import MenuAnswerer
from app.nlp.order_extractor import OrderExtractor
from app.sheets.errors import MenuError
from tests.menu_samples import MALAI_BOTI, MENU


class FakeClassifier:
    def __init__(self, intent: Intent = Intent.GREETING, handoff_reason: str | None = None) -> None:
        self.result = IntentResult(intent=intent, confidence=Confidence.HIGH, handoff_reason=handoff_reason)
        self.texts: list[str] = []

    async def classify(self, text):
        self.texts.append(text)
        return self.result


class FakeMenu:
    def __init__(self, items=None, error: str | None = None) -> None:
        self.items = MENU if items is None else items
        self.error = error
        self.reads = 0

    async def get_menu(self, force_refresh: bool = False):
        self.reads += 1
        if self.error:
            raise MenuError(self.error)
        return list(self.items)


class FakeAnswerer:
    def __init__(self, answer: MenuAnswer | None = None) -> None:
        self.answer_to_give = answer or MenuAnswer(outcome=MenuAnswerOutcome.ANSWERED, text="Raita is Rs 80.")
        self.calls: list[tuple[str, list]] = []

    async def answer(self, question, menu):
        self.calls.append((question, menu))
        return self.answer_to_give


class FakeExtractor:
    def __init__(self, order: ExtractedOrder | None = None) -> None:
        self.order = order or ExtractedOrder(
            lines=(
                ExtractedLine(customer_words="2 full chicken biryani", quantity=2, status=ExtractedLineStatus.MATCHED, item_id="BIR-CHK-F"),
            )
        )
        self.calls: list[tuple[str, list]] = []

    async def extract(self, text, menu):
        self.calls.append((text, menu))
        return self.order


def message(text: str | None = "hello", message_type: str = "text") -> IncomingMessage:
    return IncomingMessage(
        message_id="wamid.R1", sender="923001234567", message_type=message_type, text=text, timestamp=1763700000
    )


def reply_to(msg, classifier=None, menu=None, answerer=None, extractor=None, restaurant_name: str = ""):
    router = IntentRouter(
        classifier or FakeClassifier(),
        menu or FakeMenu(),
        answerer or FakeAnswerer(),
        extractor or FakeExtractor(),
        restaurant_name,
    )
    return asyncio.run(router.reply_to(msg))


# Messages the classifier never sees


@pytest.mark.parametrize(("text", "message_type"), [(None, "audio"), (None, "image"), ("", "text"), ("  \n", "text")])
def test_message_without_text_asks_the_customer_to_type(text, message_type):
    classifier = FakeClassifier()
    reply = reply_to(message(text, message_type), classifier=classifier)
    assert reply.text == router_module.NOT_TEXT_REPLY
    assert not reply.needs_handoff
    assert classifier.texts == []


def test_classifier_gets_the_trimmed_text():
    classifier = FakeClassifier()
    reply_to(message("  biryani kitne ki hai? \n"), classifier=classifier)
    assert classifier.texts == ["biryani kitne ki hai?"]


# Handoff from the classifier


def test_unsure_classification_hands_off_without_reading_the_menu():
    menu, answerer = FakeMenu(), FakeAnswerer()
    classifier = FakeClassifier(Intent.UNCLEAR, handoff_reason="Classifier could not tell what the customer wants")
    reply = reply_to(message("asdfgh"), classifier=classifier, menu=menu, answerer=answerer)
    assert reply.text == router_module.NOT_UNDERSTOOD_REPLY
    assert reply.handoff_reason == "Classifier could not tell what the customer wants"
    assert menu.reads == 0
    assert answerer.calls == []


def test_low_confidence_menu_question_is_not_answered():
    classifier = FakeClassifier(Intent.PRICE_QUERY, handoff_reason="Classifier was not confident")
    answerer = FakeAnswerer()
    reply = reply_to(message("wo wala kitne ka"), classifier=classifier, answerer=answerer)
    assert reply.needs_handoff
    assert answerer.calls == []


def test_handoff_is_logged_as_a_warning(caplog):
    classifier = FakeClassifier(Intent.UNCLEAR, handoff_reason="could not tell")
    with caplog.at_level(logging.WARNING, logger="app.agent.router"):
        reply_to(message("asdfgh"), classifier=classifier)
    assert "HANDOFF" in caplog.text
    assert "could not tell" in caplog.text
    assert "wamid.R1" in caplog.text


# Greeting and small talk


def test_salam_gets_the_reply_to_salam():
    reply = reply_to(message("Assalam o Alaikum bhai"), classifier=FakeClassifier(Intent.GREETING))
    assert reply.text.startswith("Wa Alaikum Assalam!")
    assert not reply.needs_handoff


@pytest.mark.parametrize("text", ["AOA", "salaam", "السلام علیکم"])
def test_other_ways_of_writing_salam(text):
    assert reply_to(message(text), classifier=FakeClassifier(Intent.GREETING)).text.startswith("Wa Alaikum Assalam!")


def test_other_greeting_gets_salam():
    reply = reply_to(message("Hi"), classifier=FakeClassifier(Intent.GREETING))
    assert reply.text.startswith("Assalam o Alaikum!")


def test_greeting_names_the_restaurant_when_set():
    reply = reply_to(message("Hi"), classifier=FakeClassifier(Intent.GREETING), restaurant_name="Karachi Grill")
    assert "Welcome to Karachi Grill." in reply.text


def test_greeting_without_restaurant_name_still_welcomes():
    assert "Welcome!" in reply_to(message("Hi"), classifier=FakeClassifier(Intent.GREETING)).text


def test_small_talk_gets_a_friendly_reply_without_handoff():
    reply = reply_to(message("shukriya"), classifier=FakeClassifier(Intent.SMALL_TALK))
    assert reply.text == router_module.SMALL_TALK_REPLY
    assert not reply.needs_handoff


# Menu, price and stock questions


@pytest.mark.parametrize("intent", [Intent.MENU_QUERY, Intent.PRICE_QUERY, Intent.STOCK_QUERY])
def test_menu_questions_are_answered_from_the_live_menu(intent):
    menu, answerer = FakeMenu(), FakeAnswerer()
    reply = reply_to(message("raita kitne ka hai?"), classifier=FakeClassifier(intent), menu=menu, answerer=answerer)
    assert reply.text == "Raita is Rs 80."
    assert not reply.needs_handoff
    assert answerer.calls == [("raita kitne ka hai?", MENU)]


def test_full_menu_request_sends_the_menu_from_the_data():
    answerer = FakeAnswerer(MenuAnswer(outcome=MenuAnswerOutcome.FULL_MENU))
    reply = reply_to(message("menu bhej dein"), classifier=FakeClassifier(Intent.MENU_QUERY), answerer=answerer)
    assert reply.text.startswith("*Our menu*\n\n*Rice*\n• Chicken Biryani: Half Rs 450, Full Rs 850")
    assert "Malai Boti" not in reply.text
    assert reply.text.endswith(router_module.MENU_FOOTER)
    assert not reply.needs_handoff


def test_full_menu_title_names_the_restaurant_when_set():
    answerer = FakeAnswerer(MenuAnswer(outcome=MenuAnswerOutcome.FULL_MENU))
    reply = reply_to(
        message("menu"), classifier=FakeClassifier(Intent.MENU_QUERY), answerer=answerer, restaurant_name="Karachi Grill"
    )
    assert reply.text.startswith("*Karachi Grill menu*")


def test_failed_answer_falls_back_to_the_rows_it_named():
    answerer = FakeAnswerer(MenuAnswer(outcome=MenuAnswerOutcome.FAILED, item_ids=("BIR-CHK-H", "BIR-CHK-F")))
    reply = reply_to(message("biryani kitne ki hai?"), classifier=FakeClassifier(Intent.PRICE_QUERY), answerer=answerer)
    assert reply.text == (
        f"{router_module.FOUND_ITEMS_INTRO}\n"
        "• Chicken Biryani (Half): Rs 450, available\n"
        "• Chicken Biryani (Full): Rs 850, available"
    )
    assert not reply.needs_handoff


def test_failed_answer_with_no_rows_falls_back_to_the_full_menu():
    answerer = FakeAnswerer(MenuAnswer(outcome=MenuAnswerOutcome.FAILED, reason="Answer model failed: 429"))
    reply = reply_to(message("biryani kitne ki hai?"), classifier=FakeClassifier(Intent.PRICE_QUERY), answerer=answerer)
    assert reply.text.startswith("*Our menu*")
    assert "Rs 450" in reply.text


def test_question_the_menu_cannot_answer_goes_to_a_person():
    answerer = FakeAnswerer(MenuAnswer(outcome=MenuAnswerOutcome.NEEDS_PERSON, reason="not in the menu data"))
    reply = reply_to(message("biryani spicy hai?"), classifier=FakeClassifier(Intent.MENU_QUERY), answerer=answerer)
    assert reply.text == router_module.PASSED_TO_TEAM_REPLY
    assert reply.handoff_reason == "not in the menu data"


def test_unreadable_menu_hands_off_without_asking_the_model():
    answerer = FakeAnswerer()
    reply = reply_to(
        message("menu"),
        classifier=FakeClassifier(Intent.MENU_QUERY),
        menu=FakeMenu(error="Google Sheets rate limit reached (429)"),
        answerer=answerer,
    )
    assert reply.text == router_module.MENU_UNAVAILABLE_REPLY
    assert "429" in reply.handoff_reason
    assert answerer.calls == []


def test_empty_menu_hands_off():
    reply = reply_to(message("menu"), classifier=FakeClassifier(Intent.MENU_QUERY), menu=FakeMenu(items=[]))
    assert reply.text == router_module.MENU_UNAVAILABLE_REPLY
    assert reply.needs_handoff


def test_full_menu_with_everything_switched_off_hands_off():
    answerer = FakeAnswerer(MenuAnswer(outcome=MenuAnswerOutcome.FULL_MENU))
    reply = reply_to(
        message("menu"), classifier=FakeClassifier(Intent.MENU_QUERY), menu=FakeMenu(items=[MALAI_BOTI]), answerer=answerer
    )
    assert reply.text == router_module.NOTHING_AVAILABLE_REPLY
    assert reply.needs_handoff


# Orders


def test_order_is_read_back_with_a_total():
    extractor = FakeExtractor()
    reply = reply_to(
        message(" 2 full chicken biryani bhej do "), classifier=FakeClassifier(Intent.ORDER_INTENT), extractor=extractor
    )
    assert reply.text.startswith("Here is your order:\n• 2 x Chicken Biryani (Full): Rs 1,700\n*Total: Rs 1,700*")
    assert "YES" in reply.text
    assert not reply.needs_handoff
    assert extractor.calls == [("2 full chicken biryani bhej do", MENU)]


def test_readback_is_logged(caplog):
    with caplog.at_level(logging.INFO, logger="app.agent.router"):
        reply_to(message("2 full chicken biryani"), classifier=FakeClassifier(Intent.ORDER_INTENT))
    assert "Order read back: 2 x BIR-CHK-F, total 1700" in caplog.text


def test_order_with_a_problem_asks_for_a_change_without_a_total():
    pizza = ExtractedLine(customer_words="pizza", quantity=1, status=ExtractedLineStatus.NOT_ON_MENU)
    reply = reply_to(
        message("1 pizza"), classifier=FakeClassifier(Intent.ORDER_INTENT), extractor=FakeExtractor(ExtractedOrder(lines=(pizza,)))
    )
    assert '"pizza": not on our menu.' in reply.text
    assert "Total" not in reply.text
    assert not reply.needs_handoff


def test_order_the_extractor_is_unsure_about_goes_to_a_person():
    extractor = FakeExtractor(ExtractedOrder(handoff_reason="Order extractor was not confident about the order"))
    reply = reply_to(message("wo wala de do"), classifier=FakeClassifier(Intent.ORDER_INTENT), extractor=extractor)
    assert reply.text == router_module.ORDER_NOT_UNDERSTOOD_REPLY
    assert reply.handoff_reason == "Order extractor was not confident about the order"


def test_order_when_the_menu_cannot_be_read_goes_to_a_person_without_asking_the_model():
    extractor = FakeExtractor()
    reply = reply_to(
        message("2 biryani"),
        classifier=FakeClassifier(Intent.ORDER_INTENT),
        menu=FakeMenu(error="Connection reset by peer"),
        extractor=extractor,
    )
    assert reply.text == router_module.MENU_UNAVAILABLE_REPLY
    assert reply.needs_handoff
    assert extractor.calls == []


def test_order_change_goes_to_a_person_until_the_bot_has_memory():
    extractor = FakeExtractor()
    reply = reply_to(message("raita hata do"), classifier=FakeClassifier(Intent.ORDER_MODIFICATION), extractor=extractor)
    assert reply.text == router_module.ORDER_CHANGE_NOT_READY_REPLY
    assert reply.needs_handoff
    assert extractor.calls == []


def test_order_confirmation_goes_to_a_person_until_confirming_is_built():
    reply = reply_to(message("haan confirm"), classifier=FakeClassifier(Intent.ORDER_CONFIRMATION))
    assert reply.text == router_module.ORDER_CONFIRMED_REPLY
    assert "confirmed an order" in reply.handoff_reason


# Everything a person has to handle for now


def test_complaint_goes_to_a_person():
    reply = reply_to(message("khana thanda tha"), classifier=FakeClassifier(Intent.COMPLAINT_OR_ESCALATION))
    assert reply.text == router_module.COMPLAINT_REPLY
    assert reply.needs_handoff


def test_request_the_bot_does_not_handle_goes_to_a_person():
    reply = reply_to(message("Do you deliver to DHA?"), classifier=FakeClassifier(Intent.OTHER))
    assert reply.text == router_module.PASSED_TO_TEAM_REPLY
    assert "other" in reply.handoff_reason


# The real answerer and extractor behind the router, with the model faked


class FakeLLM:
    def __init__(self, **fields) -> None:
        self.fields = {
            "wants_full_menu": False,
            "answerable": True,
            "customer_language": "roman_urdu",
            "item_ids": [],
            "reply": "",
            **fields,
        }

    async def generate(self, *, system, prompt, schema):
        return schema(**self.fields)


def test_wrong_price_from_the_model_never_reaches_the_customer():
    llm = FakeLLM(item_ids=["BIR-CHK-H"], reply="Half biryani sirf Rs 300 ki hai!")
    reply = reply_to(
        message("half biryani kitne ki hai?"),
        classifier=FakeClassifier(Intent.PRICE_QUERY),
        answerer=MenuAnswerer(llm),
    )
    assert "Rs 300" not in reply.text
    assert "• Chicken Biryani (Half): Rs 450, available" in reply.text


def test_grounded_answer_from_the_model_reaches_the_customer():
    llm = FakeLLM(item_ids=["BIR-CHK-H"], reply="Half biryani Rs 450 ki hai.")
    reply = reply_to(
        message("half biryani kitne ki hai?"),
        classifier=FakeClassifier(Intent.PRICE_QUERY),
        answerer=MenuAnswerer(llm),
    )
    assert reply.text == "Half biryani Rs 450 ki hai."


class FakeOrderLLM:
    def __init__(self, *lines: dict) -> None:
        self.lines = list(lines)

    async def generate(self, *, system, prompt, schema):
        return schema(lines=self.lines, confidence="high")


def test_order_from_the_model_is_priced_from_the_menu():
    llm = FakeOrderLLM(
        {"customer_words": "2 full chicken biryani", "quantity": 2, "status": "matched", "item_id": "BIR-CHK-F", "option_ids": []},
        {"customer_words": "ek raita", "quantity": 1, "status": "matched", "item_id": "SID-RAITA", "option_ids": []},
    )
    reply = reply_to(
        message("2 full chicken biryani aur ek raita"),
        classifier=FakeClassifier(Intent.ORDER_INTENT),
        extractor=OrderExtractor(llm),
    )
    assert "• 2 x Chicken Biryani (Full): Rs 1,700\n• 1 x Raita: Rs 80\n*Total: Rs 1,780*" in reply.text
