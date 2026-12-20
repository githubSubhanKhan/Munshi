"""Outgoing calls to the WhatsApp Cloud API (Meta's Graph API)."""

import httpx

from app.config import Settings
from app.models.media import MediaDownloadError, MediaFile, MediaTooLargeError

GRAPH_API_BASE_URL = "https://graph.facebook.com"
REQUEST_TIMEOUT_SECONDS = 10.0
# Covers the two requests of a media download: where the file is, then the file itself.
MEDIA_TIMEOUT_SECONDS = 30.0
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
        self._api_url = f"{GRAPH_API_BASE_URL}/{api_version}"
        self._messages_url = f"{self._api_url}/{phone_number_id}/messages"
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
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=REQUEST_TIMEOUT_SECONDS) as http:
                response = await http.post(self._messages_url, json=payload, headers=self._headers())
        except httpx.HTTPError as exc:
            raise WhatsAppSendError(f"Could not reach the WhatsApp API: {exc!r}") from exc

        if response.status_code == 401:
            raise WhatsAppSendError(_rejected_token_message(response))
        if response.is_error:
            raise WhatsAppSendError(f"WhatsApp API returned {response.status_code}: {response.text}")
        try:
            return response.json()["messages"][0]["id"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise WhatsAppSendError(f"Unexpected WhatsApp API response: {response.text}") from exc

    async def download_media(self, media_id: str, max_bytes: int) -> MediaFile:
        """Download a file a customer sent, such as a voice note.

        Two requests: the API says where the file is (a link that works for a few minutes), then the
        file is fetched from there, with the same token. Raises MediaTooLargeError for a file over
        max_bytes, before or while downloading it, and MediaDownloadError for any other failure.
        """
        if not self._token:
            raise MediaDownloadError("WHATSAPP_TOKEN is not set in .env")
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=MEDIA_TIMEOUT_SECONDS) as http:
                response = await http.get(f"{self._api_url}/{media_id}", headers=self._headers())
                _raise_for_media_error(response, "find")
                try:
                    details = response.json()
                    url = details["url"]
                except (ValueError, KeyError, TypeError) as exc:
                    raise MediaDownloadError(f"Unexpected WhatsApp media details: {response.text}") from exc
                size = details.get("file_size")
                if isinstance(size, int) and size > max_bytes:
                    raise MediaTooLargeError(f"The file is {size:,} bytes, over the limit of {max_bytes:,}")

                async with http.stream("GET", url, headers=self._headers(), follow_redirects=True) as response:
                    if response.is_error:
                        await response.aread()
                    _raise_for_media_error(response, "download")
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        content.extend(chunk)
                        if len(content) > max_bytes:
                            raise MediaTooLargeError(f"The file is over the limit of {max_bytes:,} bytes")
                    mime_type = details.get("mime_type") or response.headers.get("content-type", "")
        except httpx.HTTPError as exc:
            raise MediaDownloadError(f"Could not reach the WhatsApp API: {exc!r}") from exc
        if not content:
            raise MediaDownloadError("WhatsApp sent an empty file")
        return MediaFile(content=bytes(content), mime_type=mime_type)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}


def _raise_for_media_error(response: httpx.Response, step: str) -> None:
    if response.status_code == 401:
        raise MediaDownloadError(_rejected_token_message(response))
    if response.is_error:
        raise MediaDownloadError(
            f"Could not {step} the media file, WhatsApp API returned {response.status_code}: {response.text}"
        )


def _rejected_token_message(response: httpx.Response) -> str:
    return (
        "WhatsApp API rejected the access token in WHATSAPP_TOKEN (401). Likely causes: the token was "
        "revoked or replaced by a newer one, or the system user lost access to the app or the WhatsApp "
        "account. Generate a new token in Meta Business Settings > Users > System users, put it in .env "
        f"and restart the server. {response.text}"
    )


def whatsapp_client(settings: Settings) -> WhatsAppClient:
    """The client for the business number configured in settings."""
    return WhatsAppClient(settings.whatsapp_token, settings.whatsapp_phone_number_id, settings.whatsapp_api_version)
