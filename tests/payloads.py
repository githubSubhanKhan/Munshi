"""Sample webhook bodies in the shape Meta's WhatsApp Cloud API sends them."""

SENDER = "923001234567"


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


def reaction_message(message_id: str = "wamid.REACT1", sender: str = SENDER) -> dict:
    return {
        "from": sender,
        "id": message_id,
        "timestamp": "1763700000",
        "type": "reaction",
        "reaction": {"message_id": "wamid.OUT1", "emoji": "\U0001f44d"},
    }


def _envelope(value: dict) -> dict:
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
                            "metadata": {"display_phone_number": "15550000000", "phone_number_id": "PHONE_ID"},
                            **value,
                        },
                    }
                ],
            }
        ],
    }


def messages_payload(*messages: dict, name: str = "Ali") -> dict:
    senders = {m["from"] for m in messages if "from" in m}
    return _envelope(
        {
            "contacts": [{"profile": {"name": name}, "wa_id": sender} for sender in senders],
            "messages": list(messages),
        }
    )


def status_payload(status: str = "delivered") -> dict:
    return _envelope(
        {"statuses": [{"id": "wamid.OUT1", "status": status, "timestamp": "1763700001", "recipient_id": SENDER}]}
    )
