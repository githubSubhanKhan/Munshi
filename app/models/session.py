"""What the bot remembers about one customer between messages: the cart, the stage, and recent messages."""

from enum import StrEnum

from pydantic import BaseModel

from app.models.order import QuotedLine

# How many messages (customer and bot together) are kept, and how much of each.
MAX_HISTORY_TURNS = 10
MAX_TURN_CHARS = 500


class Stage(StrEnum):
    # No order in progress.
    IDLE = "idle"
    # An order is in progress, but the bot's last message was not a readback of it, so a "yes" now
    # cannot be taken as confirming it.
    ORDERING = "ordering"
    # The bot's last message read the whole order back with a total and asked for a YES.
    AWAITING_CONFIRMATION = "awaiting_confirmation"


class Speaker(StrEnum):
    CUSTOMER = "customer"
    BOT = "restaurant"


class CartLine(BaseModel):
    item_id: str
    quantity: int


class Turn(BaseModel):
    speaker: Speaker
    text: str


class Session(BaseModel):
    # The customer's WhatsApp number, which the session is stored under.
    phone: str
    cart: list[CartLine] = []
    stage: Stage = Stage.IDLE
    # While awaiting confirmation: the order exactly as the bot read it back, with the prices it
    # quoted. A YES places this, and nothing else.
    quote: list[QuotedLine] = []
    # Oldest first.
    history: list[Turn] = []

    def remember(self, speaker: Speaker, text: str) -> None:
        """Add a message to the history, cut to MAX_TURN_CHARS, keeping only the last MAX_HISTORY_TURNS."""
        text = text.strip()
        if len(text) > MAX_TURN_CHARS:
            text = text[: MAX_TURN_CHARS - 3].rstrip() + "..."
        self.history = [*self.history, Turn(speaker=speaker, text=text)][-MAX_HISTORY_TURNS:]
