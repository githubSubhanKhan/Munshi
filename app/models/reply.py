"""What the bot sends back for one customer message."""

from pydantic import BaseModel, ConfigDict

from app.models.order import PlaceResult


class Reply(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    # Set when a person should take over the conversation. Only logged for now: Phase 10 passes it on
    # to the restaurant.
    handoff_reason: str | None = None
    # Set when this message placed an order, or recorded one for a person to check, so the restaurant
    # is told about it once the customer has their reply (app/notify).
    new_order: PlaceResult | None = None

    @property
    def needs_handoff(self) -> bool:
        return self.handoff_reason is not None
