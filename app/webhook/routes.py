"""WhatsApp webhook endpoints: Meta's verification handshake and incoming message events."""

import hmac
import json
import logging
from collections import OrderedDict
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.config import Settings, get_settings
from app.models.message import IncomingMessage
from app.webhook.client import WhatsAppClient, WhatsAppSendError
from app.webhook.parser import extract_messages
from app.webhook.security import is_valid_signature

logger = logging.getLogger(__name__)

router = APIRouter()

# A reaction is an emoji on an earlier message, not something to answer.
NO_REPLY_MESSAGE_TYPES = {"reaction"}

ECHO_MAX_CHARS = 200


class RecentMessageIds:
    """Remembers recent message ids, so a message Meta delivers twice is only handled once.

    Lives in process memory: it resets on restart and is not shared between workers.
    Redis arrives in Phase 6 and can take this over.
    """

    def __init__(self, max_size: int = 1000) -> None:
        self._ids: OrderedDict[str, None] = OrderedDict()
        self._max_size = max_size

    def check_and_add(self, message_id: str) -> bool:
        """Record message_id. Return True if it had already been recorded."""
        if message_id in self._ids:
            return True
        self._ids[message_id] = None
        if len(self._ids) > self._max_size:
            self._ids.popitem(last=False)
        return False


_recent_message_ids = RecentMessageIds()


def get_recent_message_ids() -> RecentMessageIds:
    return _recent_message_ids


def get_whatsapp_client(settings: Annotated[Settings, Depends(get_settings)]) -> WhatsAppClient:
    return WhatsAppClient(
        settings.whatsapp_token,
        settings.whatsapp_phone_number_id,
        settings.whatsapp_api_version,
    )


@router.get("/webhook")
async def verify_webhook(
    settings: Annotated[Settings, Depends(get_settings)],
    mode: Annotated[str | None, Query(alias="hub.mode")] = None,
    verify_token: Annotated[str | None, Query(alias="hub.verify_token")] = None,
    challenge: Annotated[str | None, Query(alias="hub.challenge")] = None,
) -> PlainTextResponse:
    """Meta calls this when the webhook URL is registered and expects the challenge echoed back."""
    expected = settings.whatsapp_verify_token
    if (
        mode == "subscribe"
        and expected
        and verify_token
        and hmac.compare_digest(verify_token.encode(), expected.encode())
        and challenge is not None
    ):
        logger.info("Webhook verified by Meta")
        return PlainTextResponse(challenge)
    logger.warning(
        "Webhook verification failed (mode=%r). Check that WHATSAPP_VERIFY_TOKEN in .env matches "
        "the verify token entered in Meta's webhook settings.",
        mode,
    )
    raise HTTPException(status_code=403, detail="Verification failed")


@router.post("/webhook")
async def receive_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    settings: Annotated[Settings, Depends(get_settings)],
    client: Annotated[WhatsAppClient, Depends(get_whatsapp_client)],
    recent_ids: Annotated[RecentMessageIds, Depends(get_recent_message_ids)],
) -> dict[str, str]:
    """Meta posts every incoming message and delivery status here.

    Answers 200 right away and sends replies in the background, since Meta resends events
    that are not acknowledged quickly.
    """
    body = await request.body()
    if not settings.whatsapp_app_secret:
        logger.error(
            "WHATSAPP_APP_SECRET is not set, so webhook events cannot be verified and are being "
            "rejected. Copy it from App settings > Basic in the Meta app into .env."
        )
        raise HTTPException(status_code=403, detail="Signature check not configured")
    if not is_valid_signature(body, request.headers.get("X-Hub-Signature-256"), settings.whatsapp_app_secret):
        logger.warning("Rejected webhook event with a missing or invalid signature")
        raise HTTPException(status_code=403, detail="Invalid signature")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="Body is not valid JSON")

    logger.debug("Webhook payload: %s", payload)
    for message in extract_messages(payload, settings.whatsapp_phone_number_id):
        if recent_ids.check_and_add(message.message_id):
            logger.info("Skipping repeat delivery of message %s", message.message_id)
            continue
        logger.info(
            "Incoming message id=%s from=%s name=%r type=%s text=%r",
            message.message_id,
            message.sender,
            message.sender_name,
            message.message_type,
            message.text,
        )
        if message.message_type not in NO_REPLY_MESSAGE_TYPES:
            background_tasks.add_task(send_reply, client, message)
    return {"status": "received"}


def build_reply(message: IncomingMessage) -> str:
    """Phase 1 placeholder reply. Intent routing replaces it from Phase 3 onward.

    Text is echoed back so a test can confirm the message was read correctly.
    """
    notice = "Munshi is still being set up, so this is an automatic test reply."
    if message.text:
        return f'Thanks for your message. We received: "{message.text[:ECHO_MAX_CHARS]}". {notice}'
    return f"Thanks for your message. {notice}"


async def send_reply(client: WhatsAppClient, message: IncomingMessage) -> None:
    try:
        reply_id = await client.send_text(message.sender, build_reply(message))
    except WhatsAppSendError as exc:
        logger.error("Could not reply to message %s: %s", message.message_id, exc)
        return
    logger.info("Replied to message %s (reply id %s)", message.message_id, reply_id)
