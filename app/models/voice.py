"""A voice note as the bot heard it."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class TranscriptOutcome(StrEnum):
    # text holds what the customer said, clear enough to act on.
    HEARD = "heard"
    # The voice note has no speech, or a dish, a quantity or the request could not be made out.
    UNCLEAR = "unclear"
    # Longer than the bot listens to, so it was not transcribed.
    TOO_LONG = "too_long"
    # The voice note could not be downloaded, or the model failed.
    FAILED = "failed"


class Transcript(BaseModel):
    model_config = ConfigDict(frozen=True)

    outcome: TranscriptOutcome
    # What the customer said, for HEARD. Urdu is written in Roman Urdu, like a typed message.
    text: str = ""
    # Why the voice note cannot be acted on, for every outcome but HEARD.
    reason: str | None = None
