"""A customer message as the rest of the app sees it, independent of Meta's webhook payload shape."""

from pydantic import BaseModel


class IncomingMessage(BaseModel):
    message_id: str
    # Customer's number in international format without the plus sign, for example 923001234567.
    sender: str
    sender_name: str | None = None
    # As WhatsApp names it: "text", "audio", "image", "reaction", and so on.
    message_type: str
    # Set for text messages only.
    text: str | None = None
    # Set for media messages (a voice note, an image, and so on): the id WhatsApp downloads the file by.
    media_id: str | None = None
    # The media file's type as WhatsApp reports it, for example "audio/ogg; codecs=opus".
    media_mime_type: str | None = None
    # Unix seconds, as sent by WhatsApp.
    timestamp: int
