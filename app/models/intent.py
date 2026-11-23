"""What a customer message is asking for, as decided by the intent classifier."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Intent(StrEnum):
    GREETING = "greeting"
    MENU_QUERY = "menu_query"
    PRICE_QUERY = "price_query"
    STOCK_QUERY = "stock_query"
    # Wants to order items, including adding more items to an order in progress.
    ORDER_INTENT = "order_intent"
    # Changes, removes or cancels items already in the order.
    ORDER_MODIFICATION = "order_modification"
    # Agrees to the order summary the bot read back.
    ORDER_CONFIRMATION = "order_confirmation"
    SMALL_TALK = "small_talk"
    COMPLAINT_OR_ESCALATION = "complaint_or_escalation"
    # A clear request the bot does not handle, such as delivery areas or opening hours.
    OTHER = "other"
    # The classifier cannot tell what the customer wants.
    UNCLEAR = "unclear"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class IntentResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    intent: Intent
    confidence: Confidence
    # Set when the classifier is not sure enough to act on its answer, so a person should take over.
    handoff_reason: str | None = None

    @property
    def needs_handoff(self) -> bool:
        return self.handoff_reason is not None
