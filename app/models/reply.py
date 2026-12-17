"""What the bot sends back for one customer message."""

from pydantic import BaseModel, ConfigDict


class Reply(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    # Set when a person should take over the conversation. Only logged for now: Phase 9 and
    # Phase 10 pass it on to the restaurant.
    handoff_reason: str | None = None

    @property
    def needs_handoff(self) -> bool:
        return self.handoff_reason is not None
