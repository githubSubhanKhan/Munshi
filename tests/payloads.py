"""Sample webhook bodies in the shape Meta's WhatsApp Cloud API sends them."""

SENDER = "923001234567"
# The business number the bot is configured for (WHATSAPP_PHONE_NUMBER_ID in the test settings).
PHONE_NUMBER_ID = "PHONE_ID"


def text_message(body: str = "hello", message_id: str = "wamid.TEST1", sender: str = SENDER) -> dict:
    return {"from": sender, "id": message_id, "timestamp": "1763700000", "type": "text", "text": {"body": body}}


def media_message(message_type: str, message_id: str = "wamid.MEDIA1", sender: str = SENDER) -> dict:
    return {
        "from": sender,
        "id": message_id,
        "timestamp": "1763700000",
        "type": message_type,
        message_type: {"id": "MEDIA_ID", "mime_type": "application/octet-stream"},
    }


def voice_message(message_id: str = "wamid.VOICE1", sender: str = SENDER, media_id: str = "MEDIA_ID") -> dict:
    """A voice note recorded in WhatsApp, as Meta sends it: the file is downloaded by its id."""
    return {
        "from": sender,
        "id": message_id,
        "timestamp": "1763700000",
        "type": "audio",
        "audio": {"mime_type": "audio/ogg; codecs=opus", "sha256": "abc=", "id": media_id, "voice": True},
    }


def reaction_message(message_id: str = "wamid.REACT1", sender: str = SENDER) -> dict:
    return {
        "from": sender,
        "id": message_id,
        "timestamp": "1763700000",
        "type": "reaction",
        "reaction": {"message_id": "wamid.OUT1", "emoji": "\U0001f44d"},
    }


def _envelope(value: dict, phone_number_id: str = PHONE_NUMBER_ID) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_ID",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"display_phone_number": "15550000000", "phone_number_id": phone_number_id},
                            **value,
                        },
                    }
                ],
            }
        ],
    }


def messages_payload(*messages: dict, name: str = "Ali", phone_number_id: str = PHONE_NUMBER_ID) -> dict:
    senders = {m["from"] for m in messages if "from" in m}
    return _envelope(
        {
            "contacts": [{"profile": {"name": name}, "wa_id": sender} for sender in senders],
            "messages": list(messages),
        },
        phone_number_id,
    )


def status_payload(status: str = "delivered") -> dict:
    return _envelope(
        {"statuses": [{"id": "wamid.OUT1", "status": status, "timestamp": "1763700001", "recipient_id": SENDER}]}
    )


# What WhatsApp says, in a failed status, about plain text sent outside the 24 hour window.
RE_ENGAGEMENT_ERROR = {
    "code": 131047,
    "title": "Re-engagement message",
    "message": "Re-engagement message",
    "error_data": {
        "details": "Message failed to send because more than 24 hours have passed since the customer last replied to this number."
    },
    "href": "https://developers.facebook.com/docs/whatsapp/cloud-api/support/error-codes/",
}


def failed_status_payload(
    message_id: str = "wamid.OUT1",
    recipient: str = SENDER,
    errors: list | None = None,
    phone_number_id: str = PHONE_NUMBER_ID,
) -> dict:
    """WhatsApp saying that a message it accepted earlier could not be delivered."""
    status = {
        "id": message_id,
        "status": "failed",
        "timestamp": "1763700001",
        "recipient_id": recipient,
        "errors": [RE_ENGAGEMENT_ERROR] if errors is None else errors,
    }
    return _envelope({"statuses": [status]}, phone_number_id)
