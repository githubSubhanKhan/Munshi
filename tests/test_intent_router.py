import asyncio
import logging
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.agent import router as router_module
from app.agent.orders import CONFIRMED_INTRO
from app.agent.router import IntentRouter
from app.models.answer import MenuAnswer, MenuAnswerOutcome
from app.models.intent import Confidence, Intent, IntentResult
from app.models.message import IncomingMessage
from app.models.order import (
    ExtractedLine,
    ExtractedLineStatus,
    ExtractedOrder,
    Order,
    OrderAction,
    OrderLine,
    PlacedOrder,
    PlaceOutcome,
    PlaceResult,
    QuotedLine,
)
from app.models.session import CartLine, Session, Speaker, Stage
from app.models.voice import Transcript, TranscriptOutcome
from app.nlp.menu_answers import MenuAnswerer
from app.nlp.order_extractor import OrderExtractor
from app.session.store import InMemorySessionStore, SessionError
from app.sheets.errors import MenuError
from app.sheets.menu import MenuRepository
from app.sheets.orders import OrderBook
from tests.menu_samples import MALAI_BOTI, MENU
from tests.sheet_fakes import FakeStorage, menu_rows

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


class FakeOrderBook:
    """Returns the given results in turn (the last one repeats). Without results, places every order,
    priced from the quote. Records what it was asked to place."""

    def __init__(self, *results: PlaceResult) -> None:
        self.results = list(results)
        self.calls: list[tuple[list[QuotedLine], str, str | None]] = []
        # The customer's stored session at the moment the order was placed.
        self.stored_sessions: list[Session] = []
        self.sessions: InMemorySessionStore | None = None

    async def place(self, quote, customer_phone, customer_name=None):
        self.calls.append((list(quote), customer_phone, customer_name))
        if self.sessions is not None:
            self.stored_sessions.append(await self.sessions.load(customer_phone))
        if self.results:
            return self.results.pop(0) if len(self.results) > 1 else self.results[0]
        return placed_result(quote, customer_phone, customer_name)


def placed_result(quote, customer_phone=PHONE, customer_name=None, problem=None) -> PlaceResult:
    by_id = {item.item_id: item for item in MENU}
    lines = tuple(OrderLine(item=by_id[line.item_id].model_copy(update={"price": line.unit_price}), quantity=line.quantity) for line in quote)
    placed = PlacedOrder(
        order_id="261219-TEST",
        placed_at=datetime(2026, 12, 19, 9, 5, tzinfo=UTC),
        customer_phone=customer_phone,
        customer_name=customer_name,
        order=Order(lines=lines),
    )
    return PlaceResult(outcome=PlaceOutcome.PLACED, order=placed, problem=problem)


class FakeTranscriber:
    """Hears every voice note as the given transcript, and records what it was given."""

    def __init__(self, transcript: Transcript | str = "2 full chicken biryani bhej do") -> None:
        if isinstance(transcript, str):
            transcript = Transcript(outcome=TranscriptOutcome.HEARD, text=transcript)
        self.transcript = transcript
        self.calls: list[str | None] = []

    async def transcribe(self, media_id):
        self.calls.append(media_id)
        return self.transcript


class BrokenStore(InMemorySessionStore):
    """Fails like Redis that is not running, at the given step."""

    def __init__(self, fail_on: str = "lock") -> None:
        super().__init__(ttl_seconds=60)
        self.fail_on = fail_on

    def lock(self, phone):
        if self.fail_on == "lock":
            raise SessionError("Redis error (ConnectionError): Connection refused")
        return super().lock(phone)

    def stock_lock(self):
        if self.fail_on == "stock_lock":
            raise SessionError("Waited 30 seconds for another order to finish taking its stock")
        return super().stock_lock()

    async def save(self, session):
        if self.fail_on == "save":
            raise SessionError("Redis error (ConnectionError): Connection refused")
        await super().save(session)


def message(text: str | None = "hello", message_type: str = "text", sender: str = PHONE, sender_name: str | None = None) -> IncomingMessage:
    return IncomingMessage(
        message_id="wamid.R1", sender=sender, sender_name=sender_name, message_type=message_type, text=text, timestamp=1763700000
    )


def make_router(
    classifier=None, menu=None, answerer=None, extractor=None, sessions=None, restaurant_name: str = "", orders=None, voice=None
):
    return IntentRouter(
        classifier or FakeClassifier(),
        menu or FakeMenu(),
        answerer or FakeAnswerer(),
        extractor or FakeExtractor(),
        sessions if sessions is not None else InMemorySessionStore(ttl_seconds=60),
        orders or FakeOrderBook(),
        voice or FakeTranscriber(),
        restaurant_name,
    )


def reply_to(
    msg, classifier=None, menu=None, answerer=None, extractor=None, sessions=None, restaurant_name: str = "", orders=None, voice=None
):
    router = make_router(classifier, menu, answerer, extractor, sessions, restaurant_name, orders, voice)
    return asyncio.run(router.reply_to(msg))


def chat(router: IntentRouter, *texts: str, sender_name: str | None = None):
    """Send several messages from the same customer, one after the other, and return the replies."""

    async def main():
        return [await router.reply_to(message(text, sender_name=sender_name)) for text in texts]

    return asyncio.run(main())


def stored(sessions: InMemorySessionStore) -> Session:
    return asyncio.run(sessions.load(PHONE))


# Messages the classifier never sees


@pytest.mark.parametrize(("text", "message_type"), [(None, "image"), (None, "video"), ("", "text"), ("  \n", "text")])
def test_message_without_text_asks_the_customer_to_type(text, message_type):
    classifier, voice = FakeClassifier(), FakeTranscriber()
    reply = reply_to(message(text, message_type), classifier=classifier, voice=voice)
    assert reply.text == router_module.NOT_TEXT_REPLY
    assert not reply.needs_handoff
    assert classifier.texts == []
    assert voice.calls == []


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


def test_message_that_changes_nothing_in_the_order_reads_it_back_as_it_is():
    # "full mutton karahi bhi add karke total bill bata do" with the karahi already in the order once went
    # to a person. The extractor now finds nothing to change, and the order is read back for a YES.
    sessions = InMemorySessionStore(ttl_seconds=60)
    extractor = FakeExtractor(order(matched("BIR-CHK-F", 2)), order())
    router = make_router(classifier=FakeClassifier(Intent.ORDER_INTENT), extractor=extractor, sessions=sessions)
    _, again = chat(router, "2 full chicken biryani", "biryani bhi add karke total bata do")
    assert again.text.startswith(f"{router_module.NOTHING_CHANGED_NOTE}\n\nHere is your order:")
    assert "• 2 x Chicken Biryani (Full): Rs 1,700" in again.text
    assert not again.needs_handoff
    assert stored(sessions).stage is Stage.AWAITING_CONFIRMATION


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
    asyncio.run(router.reply_to(message(None, "image")))
    history = [(turn.speaker, turn.text) for turn in stored(sessions).history]
    assert history == [
        (Speaker.CUSTOMER, "shukriya"),
        (Speaker.BOT, router_module.SMALL_TALK_REPLY),
        (Speaker.CUSTOMER, "[image message]"),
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


# Confirming: a YES places the order read back


def ordered_then(*intents: Intent, extractor=None, **kwargs):
    """A router whose customer orders 2 full chicken biryani, then sends messages with these intents."""
    return make_router(classifier=FakeClassifier(Intent.ORDER_INTENT, *intents), extractor=extractor, **kwargs)


def test_yes_straight_after_the_readback_places_the_order():
    sessions, orders = InMemorySessionStore(ttl_seconds=60), FakeOrderBook()
    router = ordered_then(Intent.ORDER_CONFIRMATION, sessions=sessions, orders=orders)
    _, confirmed = chat(router, "2 full chicken biryani", "haan confirm", sender_name="Test Customer")
    assert confirmed.text == (
        f"{CONFIRMED_INTRO}\nOrder number: *261219-TEST*\n\n• 2 x Chicken Biryani (Full): Rs 1,700\n*Total: Rs 1,700*"
    )
    assert not confirmed.needs_handoff
    assert orders.calls == [([QuotedLine(item_id="BIR-CHK-F", quantity=2, unit_price=Decimal("850"))], PHONE, "Test Customer")]
    # The reply carries the placed order, so the restaurant is told about it.
    assert confirmed.new_order == placed_result(orders.calls[0][0], PHONE, "Test Customer")
    session = stored(sessions)
    assert session.cart == []
    assert session.stage is Stage.IDLE
    assert session.quote == []


def test_readback_stores_the_quote_a_yes_will_place():
    sessions = InMemorySessionStore(ttl_seconds=60)
    chat(make_router(classifier=FakeClassifier(Intent.ORDER_INTENT), sessions=sessions), "2 full chicken biryani")
    session = stored(sessions)
    assert session.stage is Stage.AWAITING_CONFIRMATION
    assert session.quote == [QuotedLine(item_id="BIR-CHK-F", quantity=2, unit_price=Decimal("850"))]


def test_order_is_taken_out_of_the_stored_session_before_it_is_placed():
    # If saving failed after the order was placed, a later YES must not find it still waiting.
    sessions, orders = InMemorySessionStore(ttl_seconds=60), FakeOrderBook()
    orders.sessions = sessions
    chat(ordered_then(Intent.ORDER_CONFIRMATION, sessions=sessions, orders=orders), "2 full chicken biryani", "yes")
    [during] = orders.stored_sessions
    assert during.cart == []
    assert during.quote == []
    assert during.stage is Stage.IDLE


def test_yes_after_another_message_reads_the_order_back_before_placing_it():
    orders = FakeOrderBook()
    router = ordered_then(Intent.PRICE_QUERY, Intent.ORDER_CONFIRMATION, Intent.ORDER_CONFIRMATION, orders=orders)
    _, _, first_yes, second_yes = chat(router, "2 full chicken biryani", "raita kitne ka hai?", "yes", "yes")
    assert first_yes.text.startswith(router_module.CHECK_BEFORE_CONFIRMING)
    assert "*Total: Rs 1,700*" in first_yes.text
    assert not first_yes.needs_handoff
    assert second_yes.text.startswith(CONFIRMED_INTRO)
    assert len(orders.calls) == 1


def test_yes_while_a_question_is_open_reads_the_order_back_instead():
    biryani = ExtractedLine(
        customer_words="biryani", quantity=1, status=ExtractedLineStatus.AMBIGUOUS, option_ids=("BIR-CHK-H", "BIR-CHK-F")
    )
    orders = FakeOrderBook()
    router = ordered_then(Intent.ORDER_CONFIRMATION, extractor=FakeExtractor(order(biryani, matched("SID-RAITA"))), orders=orders)
    _, yes = chat(router, "biryani aur raita", "yes")
    assert yes.text.startswith(router_module.CHECK_BEFORE_CONFIRMING)
    assert not yes.needs_handoff
    assert orders.calls == []


def test_yes_after_a_readback_with_notes_but_no_question_places_the_order():
    pizza = ExtractedLine(customer_words="pizza", quantity=1, status=ExtractedLineStatus.NOT_ON_MENU)
    orders = FakeOrderBook()
    router = ordered_then(Intent.ORDER_CONFIRMATION, extractor=FakeExtractor(order(pizza, matched("BBQ-TIKKA", 2))), orders=orders)
    _, yes = chat(router, "1 pizza aur 2 tikka", "yes")
    assert yes.text.startswith(CONFIRMED_INTRO)
    assert orders.calls[0][0] == [QuotedLine(item_id="BBQ-TIKKA", quantity=2, unit_price=Decimal("450"))]


def test_yes_without_an_order():
    orders = FakeOrderBook()
    reply = reply_to(message("yes"), classifier=FakeClassifier(Intent.ORDER_CONFIRMATION), orders=orders)
    assert reply.text == router_module.NO_ORDER_REPLY
    assert not reply.needs_handoff
    assert orders.calls == []


def test_order_changed_since_the_readback_is_read_back_again_not_placed():
    sessions = InMemorySessionStore(ttl_seconds=60)
    tikka_off = [item if item.item_id != "BBQ-TIKKA" else item.model_copy(update={"available": False}) for item in MENU]
    orders = FakeOrderBook(PlaceResult(outcome=PlaceOutcome.MENU_CHANGED, menu=tuple(tikka_off)))
    router = ordered_then(
        Intent.ORDER_CONFIRMATION,
        extractor=FakeExtractor(order(matched("BIR-CHK-F", 2), matched("BBQ-TIKKA"))),
        sessions=sessions,
        orders=orders,
    )
    _, yes = chat(router, "2 full chicken biryani aur tikka", "yes")
    assert yes.text.startswith(router_module.CHECK_BEFORE_CONFIRMING)
    assert "Chicken Tikka is no longer available, so I took it out of your order." in yes.text
    assert "*Total: Rs 1,700*" in yes.text
    assert not yes.needs_handoff
    assert yes.new_order is None
    session = stored(sessions)
    assert session.cart == [CartLine(item_id="BIR-CHK-F", quantity=2)]
    assert session.stage is Stage.AWAITING_CONFIRMATION
    assert session.quote == [QuotedLine(item_id="BIR-CHK-F", quantity=2, unit_price=Decimal("850"))]


def test_new_price_is_read_back_and_the_next_yes_places_it_at_that_price():
    sessions = InMemorySessionStore(ttl_seconds=60)
    dearer = [item if item.item_id != "BIR-CHK-F" else item.model_copy(update={"price": Decimal("900")}) for item in MENU]
    orders = FakeOrderBook(PlaceResult(outcome=PlaceOutcome.MENU_CHANGED, menu=tuple(dearer)))
    router = ordered_then(Intent.ORDER_CONFIRMATION, sessions=sessions, orders=orders)
    _, first_yes = chat(router, "2 full chicken biryani", "yes")
    assert "• Chicken Biryani (Full) is now Rs 900 (it was Rs 850)." in first_yes.text
    assert "*Total: Rs 1,800*" in first_yes.text
    orders.results = []
    (second_yes,) = chat(router, "yes")
    assert second_yes.text.startswith(CONFIRMED_INTRO)
    assert orders.calls[1][0] == [QuotedLine(item_id="BIR-CHK-F", quantity=2, unit_price=Decimal("900"))]


def test_order_that_could_not_be_placed_goes_to_a_person_and_keeps_the_cart(caplog):
    sessions = InMemorySessionStore(ttl_seconds=60)
    failed = PlaceResult(outcome=PlaceOutcome.FAILED, problem="The menu could not be read, so nothing was written: timeout")
    orders = FakeOrderBook(failed)
    router = ordered_then(Intent.ORDER_CONFIRMATION, Intent.ORDER_CONFIRMATION, sessions=sessions, orders=orders)
    with caplog.at_level(logging.ERROR, logger="app.agent.router"):
        _, yes, again = chat(router, "2 full chicken biryani", "yes", "yes")
    assert yes.text == router_module.ORDER_NOT_PLACED_REPLY
    assert "nothing was written" in yes.handoff_reason
    assert yes.handoff_reason.startswith("Confirmed order NOT placed: 2 x BIR-CHK-F, total Rs 1,700.")
    assert yes.order_at_risk
    assert "nothing was written" in caplog.text
    assert yes.new_order is None
    # A second YES is not taken as placing it: the order is read back first.
    assert again.text.startswith(router_module.CHECK_BEFORE_CONFIRMING)
    assert len(orders.calls) == 1
    assert stored(sessions).cart == [CartLine(item_id="BIR-CHK-F", quantity=2)]


class CrashingOrderBook(FakeOrderBook):
    async def place(self, quote, customer_phone, customer_name=None):
        await super().place(quote, customer_phone, customer_name)
        raise KeyError("updates")


def test_crash_while_placing_tells_the_restaurant_the_order_and_never_places_it_twice(caplog):
    sessions, orders = InMemorySessionStore(ttl_seconds=60), CrashingOrderBook()
    router = ordered_then(Intent.ORDER_CONFIRMATION, Intent.ORDER_CONFIRMATION, sessions=sessions, orders=orders)
    _, yes, again = chat(router, "2 full chicken biryani", "yes", "yes")
    assert yes.text == router_module.ORDER_PASSED_TO_TEAM_REPLY
    assert yes.order_at_risk
    assert "2 x BIR-CHK-F, total Rs 1,700" in yes.handoff_reason
    assert "crashed" in caplog.text
    assert again.text == router_module.NO_ORDER_REPLY
    assert len(orders.calls) == 1
    assert stored(sessions).cart == []


def test_order_left_for_a_person_to_check_clears_the_cart():
    sessions = InMemorySessionStore(ttl_seconds=60)
    problem = "Order 261219-TEST is recorded as pending in row 2 of the orders tab, but taking its stock failed"
    needs_check = PlaceResult(outcome=PlaceOutcome.NEEDS_CHECK, problem=problem)
    orders = FakeOrderBook(needs_check)
    _, yes = chat(ordered_then(Intent.ORDER_CONFIRMATION, sessions=sessions, orders=orders), "2 full chicken biryani", "yes")
    assert yes.text == router_module.ORDER_PASSED_TO_TEAM_REPLY
    assert yes.handoff_reason == problem
    # The restaurant is told about it too, since it is recorded and a person must act on it.
    assert yes.new_order == needs_check
    assert stored(sessions).cart == []


def test_placed_order_with_a_status_problem_is_confirmed_and_flagged():
    quote = [QuotedLine(item_id="BIR-CHK-F", quantity=2, unit_price=Decimal("850"))]
    orders = FakeOrderBook(placed_result(quote, problem="its status in row 2 of the orders tab is still pending"))
    _, yes = chat(ordered_then(Intent.ORDER_CONFIRMATION, orders=orders), "2 full chicken biryani", "yes")
    assert yes.text.startswith(CONFIRMED_INTRO)
    assert "still pending" in yes.handoff_reason
    assert "still pending" in yes.new_order.problem


def test_stock_lock_unavailable_places_nothing_and_keeps_the_cart():
    sessions, orders = BrokenStore("stock_lock"), FakeOrderBook()
    _, yes = chat(ordered_then(Intent.ORDER_CONFIRMATION, sessions=sessions, orders=orders), "2 full chicken biryani", "yes")
    assert yes.text == router_module.ORDER_NOT_PLACED_REPLY
    assert yes.new_order is None
    assert "No stock was taken" in yes.handoff_reason
    assert yes.order_at_risk
    assert "2 x BIR-CHK-F, total Rs 1,700" in yes.handoff_reason
    assert orders.calls == []
    assert stored(sessions).cart == [CartLine(item_id="BIR-CHK-F", quantity=2)]


class SecondSaveFails(InMemorySessionStore):
    """Saves the first message's session, then fails on the save made just before an order is placed."""

    def __init__(self) -> None:
        super().__init__(ttl_seconds=60)
        self.saves = 0

    async def save(self, session):
        self.saves += 1
        if self.saves == 2:
            raise SessionError("Redis error (ConnectionError): Connection refused")
        await super().save(session)


def test_session_that_cannot_be_saved_before_placing_places_nothing():
    sessions, orders = SecondSaveFails(), FakeOrderBook()
    _, yes = chat(ordered_then(Intent.ORDER_CONFIRMATION, sessions=sessions, orders=orders), "2 full chicken biryani", "yes")
    assert yes.text == router_module.ORDER_NOT_PLACED_REPLY
    assert yes.needs_handoff
    assert orders.calls == []
    assert stored(sessions).cart == [CartLine(item_id="BIR-CHK-F", quantity=2)]


# Confirming with the real order book, against a sheet kept in memory


def real_order_book(storage: FakeStorage) -> tuple[OrderBook, MenuRepository]:
    menu = MenuRepository(storage.fetch_rows, cache_seconds=30)
    return OrderBook(storage, menu, UTC, make_order_id=lambda local_time: "261219-REAL"), menu


def test_confirmed_order_takes_the_stock_and_is_recorded():
    storage = FakeStorage(menu_rows(MENU))
    orders, menu = real_order_book(storage)
    router = ordered_then(Intent.ORDER_CONFIRMATION, menu=menu, orders=orders)
    _, yes = chat(router, "2 full chicken biryani", "yes", sender_name="Test Customer")
    assert yes.text.startswith(f"{CONFIRMED_INTRO}\nOrder number: *261219-REAL*")
    assert yes.new_order.order.order_id == "261219-REAL"
    assert storage.stock("BIR-CHK-F") == 13
    [_, row] = storage.orders
    assert row[0] == "261219-REAL"
    assert row[2:] == ["+923001234567", "Test Customer", "2 x Chicken Biryani (Full)", "2 x BIR-CHK-F", 1700, "confirmed"]


def test_two_customers_confirming_at_once_cannot_both_take_the_last_stock():
    # 4 Mutton Karahi (Full) left, and two customers each confirm 3 at the same moment.
    storage = FakeStorage(menu_rows(MENU), read_delay=0.05)
    orders, menu = real_order_book(storage)
    router = make_router(
        classifier=FakeClassifier(Intent.ORDER_INTENT, Intent.ORDER_INTENT, Intent.ORDER_CONFIRMATION),
        extractor=FakeExtractor(order(matched("KAR-MUT-F", 3))),
        menu=menu,
        orders=orders,
    )
    first, second = "923001111111", "923002222222"

    async def main():
        await router.reply_to(message("3 full mutton karahi", sender=first))
        await router.reply_to(message("3 full mutton karahi", sender=second))
        return await asyncio.gather(router.reply_to(message("yes", sender=first)), router.reply_to(message("yes", sender=second)))

    replies = asyncio.run(main())
    placed = [reply for reply in replies if reply.text.startswith(CONFIRMED_INTRO)]
    read_back = [reply for reply in replies if reply.text.startswith(router_module.CHECK_BEFORE_CONFIRMING)]
    assert len(placed) == 1
    assert len(read_back) == 1
    assert "Mutton Karahi (Full): only 1 left, so I took it out of your order." in read_back[0].text
    assert storage.stock("KAR-MUT-F") == 1
    assert len(storage.orders) == 2


# Voice notes: written down, then handled exactly like the same words typed


def voice_note(media_id: str | None = "MEDIA_1", sender: str = PHONE) -> IncomingMessage:
    return IncomingMessage(
        message_id="wamid.V1",
        sender=sender,
        message_type="audio",
        media_id=media_id,
        media_mime_type="audio/ogg; codecs=opus",
        timestamp=1763700000,
    )


def test_voice_note_is_classified_and_answered_from_its_words():
    classifier, answerer, voice = FakeClassifier(Intent.PRICE_QUERY), FakeAnswerer(), FakeTranscriber("raita kitne ka hai?")
    reply = reply_to(voice_note(), classifier=classifier, answerer=answerer, voice=voice)
    assert reply.text == "Raita is Rs 80."
    assert classifier.texts == ["raita kitne ka hai?"]
    assert answerer.calls[0][0] == "raita kitne ka hai?"
    assert voice.calls == ["MEDIA_1"]


def test_spoken_order_gets_the_same_readback_as_the_typed_order():
    typed = reply_to(message("2 full chicken biryani bhej do"), classifier=FakeClassifier(Intent.ORDER_INTENT))
    extractor = FakeExtractor()
    spoken = reply_to(
        voice_note(),
        classifier=FakeClassifier(Intent.ORDER_INTENT),
        extractor=extractor,
        voice=FakeTranscriber("2 full chicken biryani bhej do"),
    )
    assert spoken == typed
    assert "*Total: Rs 1,700*" in spoken.text
    assert extractor.calls[0][0] == "2 full chicken biryani bhej do"


def test_spoken_order_then_typed_yes_places_it():
    orders = FakeOrderBook()
    router = ordered_then(Intent.ORDER_CONFIRMATION, orders=orders, voice=FakeTranscriber("2 full chicken biryani bhej do"))

    async def main():
        return [await router.reply_to(voice_note()), await router.reply_to(message("yes"))]

    readback, yes = asyncio.run(main())
    assert "*Total: Rs 1,700*" in readback.text
    assert yes.text.startswith(CONFIRMED_INTRO)
    assert len(orders.calls) == 1


def test_spoken_yes_places_the_order_read_back():
    classifier, orders = FakeClassifier(Intent.ORDER_INTENT, Intent.ORDER_CONFIRMATION), FakeOrderBook()
    router = make_router(classifier=classifier, orders=orders, voice=FakeTranscriber("haan ji confirm kar dein"))

    async def main():
        return [await router.reply_to(message("2 full chicken biryani")), await router.reply_to(voice_note())]

    _, yes = asyncio.run(main())
    assert yes.text.startswith(CONFIRMED_INTRO)
    assert classifier.texts == ["2 full chicken biryani", "haan ji confirm kar dein"]
    assert len(orders.calls) == 1


def test_voice_note_is_remembered_as_its_words():
    sessions = InMemorySessionStore(ttl_seconds=60)
    router = make_router(classifier=FakeClassifier(Intent.SMALL_TALK), sessions=sessions, voice=FakeTranscriber("shukriya bhai"))
    asyncio.run(router.reply_to(voice_note()))
    history = [(turn.speaker, turn.text) for turn in stored(sessions).history]
    assert history == [(Speaker.CUSTOMER, "shukriya bhai"), (Speaker.BOT, router_module.SMALL_TALK_REPLY)]


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (TranscriptOutcome.UNCLEAR, router_module.VOICE_UNCLEAR_REPLY),
        (TranscriptOutcome.TOO_LONG, router_module.VOICE_TOO_LONG_REPLY),
    ],
)
def test_voice_note_that_cannot_be_made_out_asks_for_it_again_without_guessing(outcome, expected, caplog):
    # Not passed to a person: the customer is asked to send it again or type it, and many such notes
    # are sent by mistake, so telling the restaurant about each would only be noise.
    classifier, extractor = FakeClassifier(Intent.ORDER_INTENT), FakeExtractor()
    voice = FakeTranscriber(Transcript(outcome=outcome, text="2 ... biryani", reason="background noise"))
    with caplog.at_level(logging.INFO, logger="app.agent.router"):
        reply = reply_to(voice_note(), classifier=classifier, extractor=extractor, voice=voice)
    assert reply.text == expected
    assert not reply.needs_handoff
    assert "background noise" in caplog.text
    assert classifier.texts == []
    assert extractor.calls == []


def test_voice_note_that_could_not_be_listened_to_goes_to_a_person_without_guessing():
    classifier, extractor = FakeClassifier(Intent.ORDER_INTENT), FakeExtractor()
    voice = FakeTranscriber(Transcript(outcome=TranscriptOutcome.FAILED, reason="download failed"))
    reply = reply_to(voice_note(), classifier=classifier, extractor=extractor, voice=voice)
    assert reply.text == router_module.VOICE_FAILED_REPLY
    assert reply.needs_handoff
    assert "download failed" in reply.handoff_reason
    assert classifier.texts == []
    assert extractor.calls == []


def test_every_reply_that_passes_the_customer_to_a_person_says_the_team_will_contact_them():
    for name in dir(router_module):
        value = getattr(router_module, name)
        if name.endswith("_REPLY") and isinstance(value, str) and "team" in value:
            assert value.endswith(router_module.TEAM_WILL_REPLY), name
    assert "here" not in router_module.TEAM_WILL_REPLY


# What the customer said, carried on the reply for the restaurant


def test_reply_carries_the_customers_typed_words():
    classifier = FakeClassifier(Intent.UNCLEAR, handoff_reason="could not tell")
    assert reply_to(message("  asdfgh \n"), classifier=classifier).customer_said == "asdfgh"


def test_reply_carries_the_words_of_a_voice_note_as_heard():
    classifier = FakeClassifier(Intent.COMPLAINT_OR_ESCALATION)
    reply = reply_to(voice_note(), classifier=classifier, voice=FakeTranscriber("khana thanda tha"))
    assert reply.needs_handoff
    assert reply.customer_said == "khana thanda tha"


def test_reply_to_a_voice_note_that_could_not_be_listened_to_says_it_was_a_voice_note():
    voice = FakeTranscriber(Transcript(outcome=TranscriptOutcome.FAILED, reason="download failed"))
    assert reply_to(voice_note(), voice=voice).customer_said == "[audio message]"


def test_reply_carries_the_customers_words_when_the_store_is_down():
    classifier = FakeClassifier(Intent.UNCLEAR, handoff_reason="could not tell")
    assert reply_to(message("asdfgh"), classifier=classifier, sessions=BrokenStore()).customer_said == "asdfgh"


def test_voice_note_that_cannot_be_acted_on_is_remembered_as_a_voice_note():
    sessions = InMemorySessionStore(ttl_seconds=60)
    voice = FakeTranscriber(Transcript(outcome=TranscriptOutcome.UNCLEAR, reason="No speech could be made out"))
    asyncio.run(make_router(sessions=sessions, voice=voice).reply_to(voice_note()))
    history = [(turn.speaker, turn.text) for turn in stored(sessions).history]
    assert history == [(Speaker.CUSTOMER, "[audio message]"), (Speaker.BOT, router_module.VOICE_UNCLEAR_REPLY)]


def test_yes_after_a_voice_note_that_was_not_understood_reads_the_order_back_first():
    orders = FakeOrderBook()
    voice = FakeTranscriber(Transcript(outcome=TranscriptOutcome.UNCLEAR, reason="No speech could be made out"))
    router = ordered_then(Intent.ORDER_CONFIRMATION, orders=orders, voice=voice)

    async def main():
        await router.reply_to(message("2 full chicken biryani"))
        await router.reply_to(voice_note())
        return await router.reply_to(message("yes"))

    yes = asyncio.run(main())
    assert yes.text.startswith(router_module.CHECK_BEFORE_CONFIRMING)
    assert orders.calls == []


def test_voice_note_is_written_down_once_when_the_store_is_down():
    voice = FakeTranscriber("raita kitne ka hai?")
    reply = reply_to(voice_note(), classifier=FakeClassifier(Intent.PRICE_QUERY), sessions=BrokenStore(), voice=voice)
    assert reply.text == "Raita is Rs 80."
    assert len(voice.calls) == 1


class SlowTranscriber(FakeTranscriber):
    async def transcribe(self, media_id):
        await asyncio.sleep(0.05)
        return await super().transcribe(media_id)


def test_voice_note_is_answered_before_a_message_sent_after_it():
    # The voice note takes a while to write down. A message sent just after it must wait its turn,
    # so "biryani 3 kar do" cannot be applied before the order it changes.
    classifier = FakeClassifier(Intent.ORDER_INTENT)
    router = make_router(classifier=classifier, voice=SlowTranscriber("2 full chicken biryani"))

    async def main():
        await asyncio.gather(router.reply_to(voice_note()), router.reply_to(message("biryani 3 kar do")))

    asyncio.run(main())
    assert classifier.texts == ["2 full chicken biryani", "biryani 3 kar do"]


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
