"""The intent router: classifies each customer message, then hands it to the right handler.

Each customer has a session (app/session) holding their cart, the conversation stage, and their
recent messages, so follow ups work: "aur ek raita", "biryani 3 kar do", "raita hata do", or
"chicken full" in answer to "which biryani?". One customer's messages are handled one at a time.

A voice note is written down first (app/voice), and its words then go through exactly the same
steps as the same words typed. One that cannot be made out is passed to a person, never guessed at.

Menu, price and stock questions are answered from the live menu. Orders and changes to them update
the cart, and every change is answered with the whole order read back with a total. A YES counts
only straight after such a readback, and places exactly the order read back: its stock is taken
from the menu and it is recorded in the orders tab (app/sheets/orders.py). The reply then carries the
order, so the restaurant is told about it (app/notify). Anything the bot cannot handle or did not
understand is passed to a person: the reply says a team member will contact the customer, and the
restaurant is told who and why (app/notify, sent by app/webhook).
"""

import logging
import re
from collections.abc import Sequence
from functools import lru_cache

from app.agent.menu_text import format_full_menu, format_item_lines
from app.agent.orders import (
    apply_changes,
    cart_order,
    confirmed_order_text,
    order_one_line,
    order_reply_text,
    price_change_notes,
    quote_for,
    quote_matches_cart,
    quote_one_line,
)
from app.config import get_settings
from app.models.answer import MenuAnswerOutcome
from app.models.intent import Intent
from app.models.menu import MenuItem
from app.models.message import IncomingMessage
from app.models.order import ExtractedOrder, PlaceOutcome, QuotedLine
from app.models.reply import Reply
from app.models.session import Session, Speaker, Stage, Turn
from app.models.voice import TranscriptOutcome
from app.nlp.intent_classifier import IntentClassifier, get_intent_classifier
from app.nlp.menu_answers import MenuAnswerer, get_menu_answerer
from app.nlp.order_extractor import OrderExtractor, get_order_extractor
from app.session.store import SessionError, SessionStore, get_session_store
from app.sheets.errors import MenuError
from app.sheets.menu import MenuRepository, get_menu_repository
from app.sheets.orders import OrderBook, get_order_book
from app.voice.transcriber import VoiceTranscriber, get_voice_transcriber

logger = logging.getLogger(__name__)

MENU_INTENTS = {Intent.MENU_QUERY, Intent.PRICE_QUERY, Intent.STOCK_QUERY}
# Adding to an order and changing it both go through the same extraction, which sees the cart.
ORDER_CHANGE_INTENTS = {Intent.ORDER_INTENT, Intent.ORDER_MODIFICATION}
# WhatsApp sends voice notes, and audio files a customer forwards, as "audio".
VOICE_MESSAGE_TYPES = {"audio"}

# Staff contact the customer from the restaurant's own phone, since the bot's number has no app to
# reply from, so the customer is not told the reply will come in this chat.
TEAM_WILL_REPLY = "A member of our team will contact you shortly."
NOT_TEXT_REPLY = "Sorry, I can only read text and voice messages for now. Please type your question."
VOICE_UNCLEAR_REPLY = "Sorry, I could not make out your voice note. Could you send it again, or type your message?"
VOICE_TOO_LONG_REPLY = "Sorry, your voice note is too long for me. Could you send a shorter one, or type your message?"
VOICE_FAILED_REPLY = f"Sorry, I could not listen to your voice note just now. {TEAM_WILL_REPLY}"
NOT_UNDERSTOOD_REPLY = f"Sorry, I did not quite get that. {TEAM_WILL_REPLY}"
ORDER_NOT_UNDERSTOOD_REPLY = f"Sorry, I could not follow that change to your order. {TEAM_WILL_REPLY}"
ORDERING_UNAVAILABLE_REPLY = f"Sorry, I cannot take orders right now. {TEAM_WILL_REPLY}"
ORDER_CANCELLED_REPLY = "Your order has been cancelled. Let me know if you would like anything else."
NO_ORDER_REPLY = "You do not have an order in progress. What would you like to order?"
CHECK_BEFORE_CONFIRMING = "Please check your order before confirming."
ORDER_NOT_PLACED_REPLY = f"Sorry, I could not place your order just now. {TEAM_WILL_REPLY}"
# The order is recorded, but a person has to check its stock before it is final.
ORDER_PASSED_TO_TEAM_REPLY = f"Thank you! I have passed your order to our team to confirm. {TEAM_WILL_REPLY}"
SMALL_TALK_REPLY = "Happy to help! You can ask me for the menu, prices, or what is available today."
COMPLAINT_REPLY = f"I am sorry to hear that. I have passed your message to our team. {TEAM_WILL_REPLY}"
PASSED_TO_TEAM_REPLY = f"I cannot answer that one myself, so I have passed it to our team. {TEAM_WILL_REPLY}"
MENU_UNAVAILABLE_REPLY = f"Sorry, I cannot check the menu right now. {TEAM_WILL_REPLY}"
NOTHING_AVAILABLE_REPLY = f"Sorry, nothing on our menu is available right now. {TEAM_WILL_REPLY}"
FOUND_ITEMS_INTRO = "Here is what I found on our menu:"
NOTHING_CHANGED_NOTE = "• I did not find anything new to add or change in your order."
MENU_FOOTER = "Ask me about any dish, its price, or whether it is available today."

# A customer who opens with salam gets the reply to salam. Only changes the greeting's first words.
SALAM_PATTERN = re.compile(r"sala+m|\bslam|\baoa\b|سلام", re.IGNORECASE)


def said(message: IncomingMessage, heard: str | Reply | None) -> str:
    """What the customer said: the typed text or the words of their voice note, or the kind of message
    it was when it has no words to act on, such as "[image message]"."""
    if isinstance(heard, str):
        return heard
    return message.text or f"[{message.message_type} message]"


class IntentRouter:
    def __init__(
        self,
        classifier: IntentClassifier,
        menu: MenuRepository,
        answerer: MenuAnswerer,
        extractor: OrderExtractor,
        sessions: SessionStore,
        orders: OrderBook,
        voice: VoiceTranscriber,
        restaurant_name: str = "",
    ) -> None:
        self._classifier = classifier
        self._menu = menu
        self._answerer = answerer
        self._extractor = extractor
        self._sessions = sessions
        self._orders = orders
        self._voice = voice
        self._restaurant_name = restaurant_name

    async def reply_to(self, message: IncomingMessage) -> Reply:
        """The reply to one customer message. Never raises for a failure it knows about."""
        heard: str | Reply | None = None
        try:
            async with self._sessions.lock(message.sender):
                session = await self._sessions.load(message.sender)
                # Inside the lock, so a voice note is answered before a message the customer sent after it.
                heard = await self._hear(message)
                reply = await self._route(message, heard, session)
                session.remember(Speaker.CUSTOMER, said(message, heard))
                session.remember(Speaker.BOT, reply.text)
                await self._save(session)
        except SessionError as exc:
            # Raised only while taking the lock or loading, before anything was handled.
            logger.error("Session store unavailable, answering message %s without memory: %s", message.message_id, exc)
            if heard is None:
                heard = await self._hear(message)
            reply = await self._route(message, heard, None)
        reply = reply.model_copy(update={"customer_said": said(message, heard)})
        if reply.needs_handoff:
            logger.warning(
                "HANDOFF needed for message %s from %s: %s", message.message_id, message.sender, reply.handoff_reason
            )
        return reply

    async def _save(self, session: Session) -> None:
        try:
            await self._sessions.save(session)
        except SessionError as exc:
            # The reply is still sent. The customer may have to repeat the change it made.
            logger.error("Could not save the session for %s: %s", session.phone, exc)

    async def _hear(self, message: IncomingMessage) -> str | Reply:
        """The words of the message, typed or spoken, or the reply to send when it has none to act on."""
        if message.message_type in VOICE_MESSAGE_TYPES:
            return await self._listen(message)
        text = (message.text or "").strip()
        if message.message_type != "text" or not text:
            return Reply(text=NOT_TEXT_REPLY)
        return text

    async def _listen(self, message: IncomingMessage) -> str | Reply:
        """The words of a voice note, or the reply to send when they cannot be made out."""
        transcript = await self._voice.transcribe(message.media_id)
        if transcript.outcome is TranscriptOutcome.HEARD:
            logger.info("Voice note %s heard as %r", message.message_id, transcript.text)
            return transcript.text
        if transcript.outcome in (TranscriptOutcome.UNCLEAR, TranscriptOutcome.TOO_LONG):
            # The customer is asked to send it again or type it, so there is nothing for a person to do
            # yet. Many such notes are sent by mistake and hold no speech at all.
            logger.info(
                "Voice note %s not acted on, the customer is asked to send it again: %s",
                message.message_id,
                transcript.reason,
            )
            unclear = transcript.outcome is TranscriptOutcome.UNCLEAR
            return Reply(text=VOICE_UNCLEAR_REPLY if unclear else VOICE_TOO_LONG_REPLY)
        return Reply(text=VOICE_FAILED_REPLY, handoff_reason=f"Voice note could not be listened to: {transcript.reason}")

    async def _route(self, message: IncomingMessage, heard: str | Reply, session: Session | None) -> Reply:
        """The reply to the message, whose words are heard (or the reply to send if it has none).
        session is None when the session store cannot be reached."""
        # The order a YES in this message would place: the one the bot's last message read back, if it did.
        quote: list[QuotedLine] = []
        if session is not None:
            if session.stage is Stage.AWAITING_CONFIRMATION and quote_matches_cart(session.quote, session.cart):
                quote = list(session.quote)
            # Stays awaiting confirmation only if this reply reads the order back again.
            session.stage = Stage.ORDERING if session.cart else Stage.IDLE
            session.quote = []

        if isinstance(heard, Reply):
            return heard
        text = heard

        history = session.history if session is not None else []
        result = await self._classifier.classify(text, history)
        logger.info("Message %s classified as %s (%s confidence)", message.message_id, result.intent, result.confidence)
        if result.needs_handoff:
            return Reply(text=NOT_UNDERSTOOD_REPLY, handoff_reason=result.handoff_reason)

        intent = result.intent
        if intent is Intent.GREETING:
            return Reply(text=self._greeting(text))
        if intent in MENU_INTENTS:
            return await self._answer_from_menu(text, history)
        if intent in ORDER_CHANGE_INTENTS or intent is Intent.ORDER_CONFIRMATION:
            if session is None:
                return Reply(
                    text=ORDERING_UNAVAILABLE_REPLY,
                    handoff_reason="The session store is unavailable, so the bot cannot keep track of an order",
                )
            if intent is Intent.ORDER_CONFIRMATION:
                return await self._confirm(session, quote, message.sender_name)
            return await self._update_order(text, session)
        if intent is Intent.SMALL_TALK:
            return Reply(text=SMALL_TALK_REPLY)
        if intent is Intent.COMPLAINT_OR_ESCALATION:
            return Reply(text=COMPLAINT_REPLY, handoff_reason="Complaint, or the customer asked for a person")
        return Reply(text=PASSED_TO_TEAM_REPLY, handoff_reason=f"A request the bot does not handle ({intent})")

    async def _load_menu(self) -> list[MenuItem] | Reply:
        """The menu, or the reply to send when it cannot be read."""
        try:
            menu = await self._menu.get_menu()
        except MenuError as exc:
            logger.error("Could not read the menu: %s", exc)
            return Reply(text=MENU_UNAVAILABLE_REPLY, handoff_reason=f"The menu could not be read: {exc}")
        if not menu:
            return Reply(text=MENU_UNAVAILABLE_REPLY, handoff_reason="The menu has no items")
        return menu

    async def _update_order(self, text: str, session: Session) -> Reply:
        """Apply a new order, an addition, or a change to the cart, and read the whole order back."""
        menu = await self._load_menu()
        if isinstance(menu, Reply):
            return menu
        extracted = await self._extractor.extract(text, menu, session.cart, session.history)
        if extracted.needs_handoff:
            return Reply(text=ORDER_NOT_UNDERSTOOD_REPLY, handoff_reason=extracted.handoff_reason)

        had_order = bool(session.cart)
        update = apply_changes(session.cart, extracted, menu)
        session.cart = update.cart
        if extracted.clear_cart and not extracted.lines:
            session.stage = Stage.IDLE
            return Reply(text=ORDER_CANCELLED_REPLY if had_order else NO_ORDER_REPLY)
        issues = update.issues
        if not extracted.lines and not extracted.clear_cart:
            # The extractor found nothing to change in the order the customer has, so it is read back as it is.
            issues = [NOTHING_CHANGED_NOTE, *issues]
        return self._read_back(session, menu, issues, update.open_question)

    async def _confirm(self, session: Session, quote: list[QuotedLine], customer_name: str | None) -> Reply:
        """A YES places the order only if the bot's last message read this exact order back.

        Otherwise the order is checked against the menu and read back, so the next YES can place it.
        """
        if not session.cart:
            return Reply(text=NO_ORDER_REPLY)
        if quote:
            return await self._place(session, quote, customer_name)
        menu = await self._load_menu()
        if isinstance(menu, Reply):
            return menu
        return self._read_back_first(session, menu)

    async def _place(self, session: Session, quote: list[QuotedLine], customer_name: str | None) -> Reply:
        """Take the stock for the order read back and record it, one order at a time across the restaurant."""
        try:
            # Saved with the order taken out before it is placed, so that if saving fails afterwards,
            # the stored session cannot let a later YES place the same order a second time.
            await self._sessions.save(session.model_copy(update={"cart": [], "quote": [], "stage": Stage.IDLE}))
            async with self._sessions.stock_lock():
                result = await self._orders.place(quote, session.phone, customer_name)
        except SessionError as exc:
            logger.error("Order from %s not placed, the session store failed: %s", session.phone, exc)
            return Reply(
                text=ORDER_NOT_PLACED_REPLY,
                # The order comes first in each of these reasons, since the alert cuts a long reason short.
                handoff_reason=(
                    f"Confirmed order NOT placed: {quote_one_line(quote)}. No stock was taken. The session store failed: {exc}"
                ),
                order_at_risk=True,
            )
        except Exception as exc:
            # A bug or an answer from the sheet nobody expected. The order may or may not be recorded by
            # now, so the cart is emptied: a later YES must not place it a second time.
            logger.exception("Placing the order from %s crashed: %s", session.phone, quote_one_line(quote))
            session.cart = []
            session.stage = Stage.IDLE
            return Reply(
                text=ORDER_PASSED_TO_TEAM_REPLY,
                handoff_reason=(
                    f"Confirmed order may NOT be placed: {quote_one_line(quote)}. Check the orders tab and the stock. "
                    f"The bot hit an error: {exc!r}"
                ),
                order_at_risk=True,
            )

        if result.outcome is PlaceOutcome.MENU_CHANGED:
            logger.info("Order from %s not placed: the menu changed since it was read back", session.phone)
            return self._read_back_first(session, list(result.menu), quote)
        if result.outcome is PlaceOutcome.FAILED:
            logger.error("Order from %s not placed: %s", session.phone, result.problem)
            return Reply(
                text=ORDER_NOT_PLACED_REPLY,
                handoff_reason=f"Confirmed order NOT placed: {quote_one_line(quote)}. {result.problem}",
                order_at_risk=True,
            )
        # Placed, or recorded for a person to check: either way the order is with the restaurant now.
        session.cart = []
        session.stage = Stage.IDLE
        if result.outcome is PlaceOutcome.NEEDS_CHECK:
            return Reply(text=ORDER_PASSED_TO_TEAM_REPLY, handoff_reason=result.problem, new_order=result)
        return Reply(text=confirmed_order_text(result.order), handoff_reason=result.problem, new_order=result)

    def _read_back_first(self, session: Session, menu: list[MenuItem], quote: Sequence[QuotedLine] = ()) -> Reply:
        """Check the cart against the menu as it is now, and read it back before a YES can place it."""
        update = apply_changes(session.cart, ExtractedOrder(), menu)
        session.cart = update.cart
        notes = [*update.issues, *price_change_notes(quote, update.cart, menu)]
        reply = self._read_back(session, menu, notes, open_question=False)
        return Reply(text=f"{CHECK_BEFORE_CONFIRMING}\n\n{reply.text}")

    def _read_back(self, session: Session, menu: list[MenuItem], issues: list[str], open_question: bool) -> Reply:
        """The whole order with a total. Sets the stage: a YES is accepted next only after a clean readback."""
        order = cart_order(session.cart, menu)
        if order.lines and not open_question:
            session.stage = Stage.AWAITING_CONFIRMATION
            session.quote = quote_for(order)
            logger.info("Order read back to %s: %s", session.phone, order_one_line(order))
        else:
            session.stage = Stage.ORDERING if session.cart else Stage.IDLE
            session.quote = []
        return Reply(text=order_reply_text(order, issues, open_question))

    async def _answer_from_menu(self, question: str, history: Sequence[Turn]) -> Reply:
        menu = await self._load_menu()
        if isinstance(menu, Reply):
            return menu

        answer = await self._answerer.answer(question, menu, history)
        if answer.outcome is MenuAnswerOutcome.ANSWERED:
            return Reply(text=answer.text)
        if answer.outcome is MenuAnswerOutcome.NEEDS_PERSON:
            return Reply(text=PASSED_TO_TEAM_REPLY, handoff_reason=answer.reason)
        if answer.outcome is MenuAnswerOutcome.FAILED:
            # The model's answer is not used, but the rows it pointed to (if any) still say what the
            # customer asked about, so those rows are sent as plain lines straight from the menu.
            by_id = {item.item_id: item for item in menu}
            items = [by_id[item_id] for item_id in answer.item_ids if item_id in by_id]
            if items:
                return Reply(text=f"{FOUND_ITEMS_INTRO}\n{format_item_lines(items)}")
        # The customer asked for the whole menu, or the model failed without naming any rows.
        return self._full_menu(menu)

    def _full_menu(self, menu: list[MenuItem]) -> Reply:
        body = format_full_menu(menu)
        if not body:
            return Reply(text=NOTHING_AVAILABLE_REPLY, handoff_reason="Every menu item is switched off")
        title = f"*{self._restaurant_name} menu*" if self._restaurant_name else "*Our menu*"
        return Reply(text=f"{title}\n\n{body}\n\n{MENU_FOOTER}")

    def _greeting(self, text: str) -> str:
        opener = "Wa Alaikum Assalam!" if SALAM_PATTERN.search(text) else "Assalam o Alaikum!"
        welcome = f"Welcome to {self._restaurant_name}." if self._restaurant_name else "Welcome!"
        return f"{opener} {welcome} I can share our menu, prices, and what is available today. What would you like to know?"


@lru_cache
def get_intent_router() -> IntentRouter:
    return IntentRouter(
        get_intent_classifier(),
        get_menu_repository(),
        get_menu_answerer(),
        get_order_extractor(),
        get_session_store(),
        get_order_book(),
        get_voice_transcriber(),
        get_settings().restaurant_name,
    )
