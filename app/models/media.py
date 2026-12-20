"""A file a customer sent, such as a voice note, once downloaded. Independent of where it came from."""

from pydantic import BaseModel, ConfigDict


class MediaFile(BaseModel):
    model_config = ConfigDict(frozen=True)

    content: bytes
    # As the sender reports it, for example "audio/ogg; codecs=opus" for a WhatsApp voice note.
    mime_type: str


class MediaDownloadError(Exception):
    """The file could not be downloaded. The message says what went wrong."""


class MediaTooLargeError(MediaDownloadError):
    """The file is larger than the caller accepts, so it was not downloaded (or not all of it)."""
