"""What the bot sends back for one customer message."""

from pydantic import BaseModel, ConfigDict

from app.models.order import PlaceResult


class Reply(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    # Set when a person should take over the conversation: the reply told the customer that a team
    # member will contact them, so the restaurant is told too (app/notify).
    handoff_reason: str | None = None
    # What the customer said, typed or as their voice note was heard, so a person told about this
    # message can read it. "[audio message]" and the like for a message with no words to act on.
    customer_said: str | None = None
    # Set when this message placed an order, or recorded one for a person to check, so the restaurant
    # is told about it once the customer has their reply (app/notify).
    new_order: PlaceResult | None = None

    @property
    def needs_handoff(self) -> bool:
        return self.handoff_reason is not None
