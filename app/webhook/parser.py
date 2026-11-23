"""Turns Meta's webhook payload into IncomingMessage objects. Only this file knows the payload's shape."""

import logging
from typing import Any

from app.models.message import IncomingMessage

logger = logging.getLogger(__name__)


def extract_messages(payload: Any, phone_number_id: str | None = None) -> list[IncomingMessage]:
    """Return the customer messages in a webhook payload.

    When phone_number_id is given, only messages sent to that business number are returned.
    One WhatsApp business account can hold several numbers and the webhook receives events
    for all of them, but replies always go out from the configured number, so a message to
    any other number must not be answered from ours.

    Delivery status updates (sent, delivered, read) arrive on the same webhook and are skipped.
    Malformed parts are skipped too, so one bad item never hides the valid messages next to it.
    """
    if not isinstance(payload, dict):
        return []
    messages = []
    for entry in _dicts(payload.get("entry")):
        for change in _dicts(entry.get("changes")):
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            if phone_number_id and _business_number_id(value) != phone_number_id:
                if value.get("messages"):
                    logger.info(
                        "Skipping messages sent to another business number (phone_number_id=%r)",
                        _business_number_id(value),
                    )
                continue
            names = {
                contact.get("wa_id"): (contact.get("profile") or {}).get("name")
                for contact in _dicts(value.get("contacts"))
            }
            for raw in _dicts(value.get("messages")):
                message = _parse_message(raw, names)
                if message is not None:
                    messages.append(message)
    return messages


def _parse_message(raw: dict, names: dict) -> IncomingMessage | None:
    try:
        message_type = raw["type"]
        text = raw["text"]["body"] if message_type == "text" else None
        return IncomingMessage(
            message_id=raw["id"],
            sender=raw["from"],
            sender_name=names.get(raw["from"]),
            message_type=message_type,
            text=text,
            timestamp=int(raw["timestamp"]),
        )
    except (KeyError, TypeError, ValueError):
        logger.warning("Skipping malformed message in webhook payload: %r", raw)
        return None


def _business_number_id(value: dict) -> str | None:
    """The id of the business number a change was sent to, or None if the payload lacks it."""
    metadata = value.get("metadata")
    return metadata.get("phone_number_id") if isinstance(metadata, dict) else None


def _dicts(value: Any) -> list[dict]:
    """The dict items of a list, or nothing if value is not a list."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]
