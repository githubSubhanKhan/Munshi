"""The intent router: classifies each customer message, then hands it to the right handler.

Menu, price and stock questions are answered from the live menu. Ordering arrives in Phase 5, so
for now an order is passed to a person, the same as anything the bot cannot handle or did not
understand.
"""

import logging
import re
from functools import lru_cache

from app.agent.menu_text import format_full_menu, format_item_lines
from app.config import get_settings
from app.models.answer import MenuAnswerOutcome
from app.models.intent import Intent
from app.models.menu import MenuItem
from app.models.message import IncomingMessage
from app.models.reply import Reply
from app.nlp.intent_classifier import IntentClassifier, get_intent_classifier
from app.nlp.menu_answers import MenuAnswerer, get_menu_answerer
from app.sheets.errors import MenuError
from app.sheets.menu import MenuRepository, get_menu_repository

logger = logging.getLogger(__name__)

MENU_INTENTS = {Intent.MENU_QUERY, Intent.PRICE_QUERY, Intent.STOCK_QUERY}
ORDER_INTENTS = {Intent.ORDER_INTENT, Intent.ORDER_MODIFICATION, Intent.ORDER_CONFIRMATION}

TEAM_WILL_REPLY = "A member of our team will reply to you here shortly."
NOT_TEXT_REPLY = "Sorry, I can only read text messages for now. Please type your question."
NOT_UNDERSTOOD_REPLY = f"Sorry, I did not quite get that. {TEAM_WILL_REPLY}"
ORDERING_NOT_READY_REPLY = f"Thank you! I cannot take orders on WhatsApp yet. {TEAM_WILL_REPLY}"
SMALL_TALK_REPLY = "Happy to help! You can ask me for the menu, prices, or what is available today."
COMPLAINT_REPLY = f"I am sorry to hear that. I have passed your message to our team. {TEAM_WILL_REPLY}"
PASSED_TO_TEAM_REPLY = f"I cannot answer that one myself, so I have passed it to our team. {TEAM_WILL_REPLY}"
MENU_UNAVAILABLE_REPLY = f"Sorry, I cannot check the menu right now. {TEAM_WILL_REPLY}"
NOTHING_AVAILABLE_REPLY = f"Sorry, nothing on our menu is available right now. {TEAM_WILL_REPLY}"
FOUND_ITEMS_INTRO = "Here is what I found on our menu:"
MENU_FOOTER = "Ask me about any dish, its price, or whether it is available today."

# A customer who opens with salam gets the reply to salam. Only changes the greeting's first words.
SALAM_PATTERN = re.compile(r"sala+m|\bslam|\baoa\b|سلام", re.IGNORECASE)


class IntentRouter:
    def __init__(
        self,
        classifier: IntentClassifier,
        menu: MenuRepository,
        answerer: MenuAnswerer,
        restaurant_name: str = "",
    ) -> None:
        self._classifier = classifier
        self._menu = menu
        self._answerer = answerer
        self._restaurant_name = restaurant_name

    async def reply_to(self, message: IncomingMessage) -> Reply:
        """The reply to one customer message. Never raises for a failure it knows about."""
        reply = await self._route(message)
        if reply.needs_handoff:
            logger.warning(
                "HANDOFF needed for message %s from %s: %s", message.message_id, message.sender, reply.handoff_reason
            )
        return reply

    async def _route(self, message: IncomingMessage) -> Reply:
        text = (message.text or "").strip()
        if message.message_type != "text" or not text:
            return Reply(text=NOT_TEXT_REPLY)

        result = await self._classifier.classify(text)
        logger.info("Message %s classified as %s (%s confidence)", message.message_id, result.intent, result.confidence)
        if result.needs_handoff:
            return Reply(text=NOT_UNDERSTOOD_REPLY, handoff_reason=result.handoff_reason)

        intent = result.intent
        if intent is Intent.GREETING:
            return Reply(text=self._greeting(text))
        if intent in MENU_INTENTS:
            return await self._answer_from_menu(text)
        if intent in ORDER_INTENTS:
            return Reply(
                text=ORDERING_NOT_READY_REPLY,
                handoff_reason=f"Customer wants to order ({intent}), and ordering on WhatsApp is not built yet",
            )
        if intent is Intent.SMALL_TALK:
            return Reply(text=SMALL_TALK_REPLY)
        if intent is Intent.COMPLAINT_OR_ESCALATION:
            return Reply(text=COMPLAINT_REPLY, handoff_reason="Complaint, or the customer asked for a person")
        return Reply(text=PASSED_TO_TEAM_REPLY, handoff_reason=f"A request the bot does not handle ({intent})")

    async def _answer_from_menu(self, question: str) -> Reply:
        try:
            menu = await self._menu.get_menu()
        except MenuError as exc:
            logger.error("Could not read the menu: %s", exc)
            return Reply(text=MENU_UNAVAILABLE_REPLY, handoff_reason=f"The menu could not be read: {exc}")
        if not menu:
            return Reply(text=MENU_UNAVAILABLE_REPLY, handoff_reason="The menu has no items")

        answer = await self._answerer.answer(question, menu)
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
        get_settings().restaurant_name,
    )
