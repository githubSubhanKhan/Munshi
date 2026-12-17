import asyncio
import logging

import pytest

from app.agent import router as router_module
from app.agent.router import IntentRouter
from app.models.answer import MenuAnswer, MenuAnswerOutcome
from app.models.intent import Confidence, Intent, IntentResult
from app.models.message import IncomingMessage
from app.models.order import ExtractedLine, ExtractedLineStatus, ExtractedOrder, OrderAction
from app.models.session import CartLine, Session, Speaker, Stage
from app.nlp.menu_answers import MenuAnswerer
from app.nlp.order_extractor import OrderExtractor
from app.session.store import InMemorySessionStore, SessionError
from app.sheets.errors import MenuError
from tests.menu_samples import MALAI_BOTI, MENU

PHONE = "923001234567"


class FakeClassifier:
    """Returns the given intents in turn (the last one repeats), and records what it was given."""

    def __init__(self, *intents: Intent, handoff_reason: str | None = None) -> None:
        self.intents = list(intents) or [Intent.GREETING]
        self.handoff_reason = handoff_reason
        self.texts: list[str] = []
        self.histories: list[list] = []

    async def classify(self, text, history=()):
        self.texts.append(text)
        self.histories.append(list(history))
        intent = self.intents.pop(0) if len(self.intents) > 1 else self.intents[0]
        return IntentResult(intent=intent, confidence=Confidence.HIGH, handoff_reason=self.handoff_reason)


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

    async def answer(self, question, menu, history=()):
        self.calls.append((question, menu))
        return self.answer_to_give


def matched(item_id: str, quantity: int = 1, action: OrderAction = OrderAction.ADD) -> ExtractedLine:
    return ExtractedLine(
        customer_words=f"{quantity} {item_id}", action=action, quantity=quantity, status=ExtractedLineStatus.MATCHED, item_id=item_id
    )


def order(*lines: ExtractedLine, clear_cart: bool = False) -> ExtractedOrder:
    return ExtractedOrder(clear_cart=clear_cart, lines=lines)


class FakeExtractor:
    """Returns the given orders in turn (the last one repeats), and records what it was given."""

    def __init__(self, *orders: ExtractedOrder) -> None:
        self.orders = list(orders) or [order(matched("BIR-CHK-F", 2))]
        self.calls: list[tuple[str, list]] = []
        self.carts: list[list] = []
        self.histories: list[list] = []

    async def extract(self, text, menu, cart=(), history=()):
        self.calls.append((text, menu))
        self.carts.append([(line.item_id, line.quantity) for line in cart])
        self.histories.append(list(history))
        return self.orders.pop(0) if len(self.orders) > 1 else self.orders[0]


class BrokenStore(InMemorySessionStore):
    """Fails like Redis that is not running, at the given step."""

    def __init__(self, fail_on: str = "lock") -> None:
        super().__init__(ttl_seconds=60)
        self.fail_on = fail_on

    def lock(self, phone):
        if self.fail_on == "lock":
            raise SessionError("Redis error (ConnectionError): Connection refused")
        return super().lock(phone)

    async def save(self, session):
        if self.fail_on == "save":
            raise SessionError("Redis error (ConnectionError): Connection refused")
        await super().save(session)


def message(text: str | None = "hello", message_type: str = "text") -> IncomingMessage:
    return IncomingMessage(message_id="wamid.R1", sender=PHONE, message_type=message_type, text=text, timestamp=1763700000)


def make_router(classifier=None, menu=None, answerer=None, extractor=None, sessions=None, restaurant_name: str = ""):
    return IntentRouter(
        classifier or FakeClassifier(),
        menu or FakeMenu(),
        answerer or FakeAnswerer(),
        extractor or FakeExtractor(),
        sessions if sessions is not None else InMemorySessionStore(ttl_seconds=60),
        restaurant_name,
    )


def reply_to(msg, classifier=None, menu=None, answerer=None, extractor=None, sessions=None, restaurant_name: str = ""):
    router = make_router(classifier, menu, answerer, extractor, sessions, restaurant_name)
    return asyncio.run(router.reply_to(msg))


def chat(router: IntentRouter, *texts: str):
    """Send several messages from the same customer, one after the other, and return the replies."""

    async def main():
        return [await router.reply_to(message(text)) for text in texts]

    return asyncio.run(main())


def stored(sessions: InMemorySessionStore) -> Session:
    return asyncio.run(sessions.load(PHONE))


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


# Orders: one message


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
    assert f"Order read back to {PHONE}: 2 x Chicken Biryani (Full), total Rs 1,700" in caplog.text


def test_order_with_only_a_problem_asks_what_to_order_without_a_total():
    pizza = ExtractedLine(customer_words="pizza", quantity=1, status=ExtractedLineStatus.NOT_ON_MENU)
    reply = reply_to(message("1 pizza"), classifier=FakeClassifier(Intent.ORDER_INTENT), extractor=FakeExtractor(order(pizza)))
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


# Orders: a conversation


def test_add_add_and_change_build_one_cart():
    sessions = InMemorySessionStore(ttl_seconds=60)
    router = make_router(
        classifier=FakeClassifier(Intent.ORDER_INTENT, Intent.ORDER_INTENT, Intent.ORDER_MODIFICATION, Intent.ORDER_MODIFICATION),
        extractor=FakeExtractor(
            order(matched("BIR-CHK-F", 2)),
            order(matched("SID-RAITA", 1)),
            order(matched("BIR-CHK-F", 3, action=OrderAction.SET)),
            order(matched("SID-RAITA", 0, action=OrderAction.SET)),
        ),
        sessions=sessions,
    )
    replies = chat(router, "2 full chicken biryani", "aur ek raita", "biryani 3 kar do", "raita hata do")
    assert "*Total: Rs 1,700*" in replies[0].text
    assert "*Total: Rs 1,780*" in replies[1].text
    assert "• 3 x Chicken Biryani (Full): Rs 2,550\n• 1 x Raita: Rs 80\n*Total: Rs 2,630*" in replies[2].text
    assert "• 3 x Chicken Biryani (Full): Rs 2,550\n*Total: Rs 2,550*" in replies[3].text
    assert not any(reply.needs_handoff for reply in replies)
    session = stored(sessions)
    assert session.cart == [CartLine(item_id="BIR-CHK-F", quantity=3)]
    assert session.stage is Stage.AWAITING_CONFIRMATION


def test_extractor_and_classifier_get_the_cart_and_recent_conversation():
    classifier = FakeClassifier(Intent.ORDER_INTENT)
    extractor = FakeExtractor(order(matched("BIR-CHK-F", 2)), order(matched("SID-RAITA")))
    router = make_router(classifier=classifier, extractor=extractor)
    chat(router, "2 full chicken biryani", "aur ek raita")
    assert extractor.carts == [[], [("BIR-CHK-F", 2)]]
    history = extractor.histories[1]
    assert [(turn.speaker, turn.text) for turn in history][0] == (Speaker.CUSTOMER, "2 full chicken biryani")
    assert history[1].speaker is Speaker.BOT and "Total: Rs 1,700" in history[1].text
    assert classifier.histories[0] == []
    assert classifier.histories[1] == history


def test_every_message_and_reply_is_remembered():
    sessions = InMemorySessionStore(ttl_seconds=60)
    router = make_router(classifier=FakeClassifier(Intent.SMALL_TALK), sessions=sessions)
    chat(router, "shukriya")
    asyncio.run(router.reply_to(message(None, "audio")))
    history = [(turn.speaker, turn.text) for turn in stored(sessions).history]
    assert history == [
        (Speaker.CUSTOMER, "shukriya"),
        (Speaker.BOT, router_module.SMALL_TALK_REPLY),
        (Speaker.CUSTOMER, "[audio message]"),
        (Speaker.BOT, router_module.NOT_TEXT_REPLY),
    ]


def test_unsure_change_leaves_the_cart_as_it_was():
    sessions = InMemorySessionStore(ttl_seconds=60)
    router = make_router(
        classifier=FakeClassifier(Intent.ORDER_INTENT),
        extractor=FakeExtractor(order(matched("BIR-CHK-F", 2)), ExtractedOrder(handoff_reason="not confident")),
        sessions=sessions,
    )
    replies = chat(router, "2 full chicken biryani", "wo wala bhi")
    assert replies[1].needs_handoff
    assert stored(sessions).cart == [CartLine(item_id="BIR-CHK-F", quantity=2)]


def test_question_about_an_item_waits_for_the_answer_before_asking_for_yes():
    sessions = InMemorySessionStore(ttl_seconds=60)
    biryani = ExtractedLine(
        customer_words="biryani", quantity=1, status=ExtractedLineStatus.AMBIGUOUS, option_ids=("BIR-CHK-H", "BIR-CHK-F")
    )
    router = make_router(
        classifier=FakeClassifier(Intent.ORDER_INTENT),
        extractor=FakeExtractor(order(biryani, matched("SID-RAITA")), order(matched("BIR-CHK-F"))),
        sessions=sessions,
    )
    first, second = chat(router, "biryani aur raita", "chicken full")
    assert '"biryani": which one?' in first.text
    assert first.text.endswith("Tell me which one you would like, then reply *YES* to confirm.")
    assert "*Total: Rs 930*" in second.text
    assert stored(sessions).stage is Stage.AWAITING_CONFIRMATION


def test_cancel_empties_the_cart():
    sessions = InMemorySessionStore(ttl_seconds=60)
    router = make_router(
        classifier=FakeClassifier(Intent.ORDER_INTENT, Intent.ORDER_MODIFICATION),
        extractor=FakeExtractor(order(matched("BIR-CHK-F", 2)), order(clear_cart=True)),
        sessions=sessions,
    )
    replies = chat(router, "2 full chicken biryani", "cancel my order")
    assert replies[1].text == router_module.ORDER_CANCELLED_REPLY
    assert stored(sessions).cart == []
    assert stored(sessions).stage is Stage.IDLE


def test_cancel_without_an_order():
    reply = reply_to(
        message("cancel"), classifier=FakeClassifier(Intent.ORDER_MODIFICATION), extractor=FakeExtractor(order(clear_cart=True))
    )
    assert reply.text == router_module.NO_ORDER_REPLY


# Confirming


def test_yes_straight_after_the_readback_confirms_and_clears_the_cart(caplog):
    sessions = InMemorySessionStore(ttl_seconds=60)
    router = make_router(classifier=FakeClassifier(Intent.ORDER_INTENT, Intent.ORDER_CONFIRMATION), sessions=sessions)
    with caplog.at_level(logging.INFO, logger="app.agent.router"):
        _, confirmed = chat(router, "2 full chicken biryani", "haan confirm")
    assert confirmed.text == router_module.ORDER_CONFIRMED_REPLY
    assert "2 x Chicken Biryani (Full), total Rs 1,700" in confirmed.handoff_reason
    assert f"Order confirmed by {PHONE}" in caplog.text
    assert stored(sessions).cart == []
    assert stored(sessions).stage is Stage.IDLE


def test_yes_after_another_message_reads_the_order_back_before_confirming():
    sessions = InMemorySessionStore(ttl_seconds=60)
    router = make_router(
        classifier=FakeClassifier(Intent.ORDER_INTENT, Intent.PRICE_QUERY, Intent.ORDER_CONFIRMATION, Intent.ORDER_CONFIRMATION),
        sessions=sessions,
    )
    _, _, first_yes, second_yes = chat(router, "2 full chicken biryani", "raita kitne ka hai?", "yes", "yes")
    assert first_yes.text.startswith(router_module.CHECK_BEFORE_CONFIRMING)
    assert "*Total: Rs 1,700*" in first_yes.text
    assert not first_yes.needs_handoff
    assert second_yes.text == router_module.ORDER_CONFIRMED_REPLY


def test_yes_while_a_question_is_open_reads_the_order_back_instead():
    biryani = ExtractedLine(
        customer_words="biryani", quantity=1, status=ExtractedLineStatus.AMBIGUOUS, option_ids=("BIR-CHK-H", "BIR-CHK-F")
    )
    router = make_router(
        classifier=FakeClassifier(Intent.ORDER_INTENT, Intent.ORDER_CONFIRMATION),
        extractor=FakeExtractor(order(biryani, matched("SID-RAITA"))),
    )
    _, yes = chat(router, "biryani aur raita", "yes")
    assert yes.text.startswith(router_module.CHECK_BEFORE_CONFIRMING)
    assert not yes.needs_handoff


def test_yes_after_a_readback_with_notes_but_no_question_confirms():
    pizza = ExtractedLine(customer_words="pizza", quantity=1, status=ExtractedLineStatus.NOT_ON_MENU)
    router = make_router(
        classifier=FakeClassifier(Intent.ORDER_INTENT, Intent.ORDER_CONFIRMATION),
        extractor=FakeExtractor(order(pizza, matched("BBQ-TIKKA", 2))),
    )
    _, yes = chat(router, "1 pizza aur 2 tikka", "yes")
    assert yes.text == router_module.ORDER_CONFIRMED_REPLY


def test_yes_without_an_order():
    reply = reply_to(message("yes"), classifier=FakeClassifier(Intent.ORDER_CONFIRMATION))
    assert reply.text == router_module.NO_ORDER_REPLY
    assert not reply.needs_handoff


def test_item_switched_off_before_the_yes_is_read_back_not_confirmed():
    sessions = InMemorySessionStore(ttl_seconds=60)
    menu = FakeMenu()
    router = make_router(
        classifier=FakeClassifier(Intent.ORDER_INTENT, Intent.ORDER_CONFIRMATION),
        extractor=FakeExtractor(order(matched("BIR-CHK-F", 2), matched("BBQ-TIKKA"))),
        menu=menu,
        sessions=sessions,
    )
    chat(router, "2 full chicken biryani aur tikka")
    menu.items = [item if item.item_id != "BBQ-TIKKA" else item.model_copy(update={"available": False}) for item in MENU]
    (yes,) = chat(router, "yes")
    assert "Chicken Tikka is no longer available, so I took it out of your order." in yes.text
    assert "*Total: Rs 1,700*" in yes.text
    assert not yes.needs_handoff
    assert stored(sessions).stage is Stage.AWAITING_CONFIRMATION


# When the session store is down


def test_store_down_still_answers_menu_questions():
    answerer = FakeAnswerer()
    reply = reply_to(
        message("raita kitne ka hai?"), classifier=FakeClassifier(Intent.PRICE_QUERY), answerer=answerer, sessions=BrokenStore()
    )
    assert reply.text == "Raita is Rs 80."
    assert answerer.calls


@pytest.mark.parametrize("intent", [Intent.ORDER_INTENT, Intent.ORDER_MODIFICATION, Intent.ORDER_CONFIRMATION])
def test_store_down_hands_orders_to_a_person(intent, caplog):
    extractor = FakeExtractor()
    with caplog.at_level(logging.ERROR, logger="app.agent.router"):
        reply = reply_to(message("2 biryani"), classifier=FakeClassifier(intent), extractor=extractor, sessions=BrokenStore())
    assert reply.text == router_module.ORDERING_UNAVAILABLE_REPLY
    assert reply.needs_handoff
    assert extractor.calls == []
    assert "Connection refused" in caplog.text


def test_failed_save_still_sends_the_reply(caplog):
    with caplog.at_level(logging.ERROR, logger="app.agent.router"):
        reply = reply_to(message("2 biryani"), classifier=FakeClassifier(Intent.ORDER_INTENT), sessions=BrokenStore("save"))
    assert "*Total: Rs 1,700*" in reply.text
    assert "Could not save the session" in caplog.text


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
        return schema(clear_cart=False, lines=self.lines, confidence="high")


def test_order_from_the_model_is_priced_from_the_menu():
    llm = FakeOrderLLM(
        {"customer_words": "2 full chicken biryani", "action": "add", "quantity": 2, "status": "matched", "item_id": "BIR-CHK-F", "option_ids": []},
        {"customer_words": "ek raita", "action": "add", "quantity": 1, "status": "matched", "item_id": "SID-RAITA", "option_ids": []},
    )
    reply = reply_to(
        message("2 full chicken biryani aur ek raita"),
        classifier=FakeClassifier(Intent.ORDER_INTENT),
        extractor=OrderExtractor(llm),
    )
    assert "• 2 x Chicken Biryani (Full): Rs 1,700\n• 1 x Raita: Rs 80\n*Total: Rs 1,780*" in reply.text
