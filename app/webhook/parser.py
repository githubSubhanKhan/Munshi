"""Turns Meta's webhook payload into IncomingMessage objects. Only this file knows the payload's shape."""

import logging
from typing import Any

from app.models.message import IncomingMessage

logger = logging.getLogger(__name__)


def extract_messages(payload: Any) -> list[IncomingMessage]:
    """Return the customer messages in a webhook payload.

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


def _dicts(value: Any) -> list[dict]:
    """The dict items of a list, or nothing if value is not a list."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]
