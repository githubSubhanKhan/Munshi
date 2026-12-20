"""Sending a message out, independent of which messaging service sends it."""

from pydantic import BaseModel, ConfigDict


class MessageSendError(Exception):
    """The message could not be sent. The message says what went wrong."""


class FailedDelivery(BaseModel):
    """A message that was sent, but that the messaging service reported later it could not deliver."""

    model_config = ConfigDict(frozen=True)

    # The id the service gave the message when it was sent.
    message_id: str
    recipient: str
    # What went wrong, as the service describes it, for example "131047 Re-engagement message: Message
    # failed to send because more than 24 hours have passed since the customer last replied to this number."
    errors: tuple[str, ...] = ()
