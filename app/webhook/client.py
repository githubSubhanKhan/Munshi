"""Outgoing calls to the WhatsApp Cloud API (Meta's Graph API)."""

import httpx

GRAPH_API_BASE_URL = "https://graph.facebook.com"
REQUEST_TIMEOUT_SECONDS = 10.0
# WhatsApp accepts up to 4096 characters in one text. The margin covers characters it may count
# twice, such as emoji.
MAX_TEXT_CHARS = 4000


def split_text(text: str, limit: int = MAX_TEXT_CHARS) -> list[str]:
    """Split text into messages WhatsApp accepts, breaking at a blank line, a line end, or a space when possible."""
    text = text.strip()
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n\n", 0, limit + 1)
        if cut <= 0:
            cut = text.rfind("\n", 0, limit + 1)
        if cut <= 0:
            cut = text.rfind(" ", 0, limit + 1)
        if cut <= 0:
            cut = limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        parts.append(text)
    return parts


class WhatsAppSendError(Exception):
    """The Cloud API refused a message, or could not be reached."""


class WhatsAppClient:
    def __init__(
        self,
        token: str,
        phone_number_id: str,
        api_version: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = token
        self._phone_number_id = phone_number_id
        self._messages_url = f"{GRAPH_API_BASE_URL}/{api_version}/{phone_number_id}/messages"
        self._transport = transport

    async def send_text(self, to: str, body: str) -> str:
        """Send a plain text message and return the message id WhatsApp assigns to it."""
        if not self._token or not self._phone_number_id:
            raise WhatsAppSendError("WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID is not set in .env")

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"preview_url": False, "body": body},
        }
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=REQUEST_TIMEOUT_SECONDS) as http:
                response = await http.post(self._messages_url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise WhatsAppSendError(f"Could not reach the WhatsApp API: {exc!r}") from exc

        if response.status_code == 401:
            raise WhatsAppSendError(
                "WhatsApp API rejected the access token in WHATSAPP_TOKEN (401). Likely causes: the token was "
                "revoked or replaced by a newer one, or the system user lost access to the app or the WhatsApp "
                "account. Generate a new token in Meta Business Settings > Users > System users, put it in .env "
                f"and restart the server. {response.text}"
            )
        if response.is_error:
            raise WhatsAppSendError(f"WhatsApp API returned {response.status_code}: {response.text}")
        try:
            return response.json()["messages"][0]["id"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise WhatsAppSendError(f"Unexpected WhatsApp API response: {response.text}") from exc
