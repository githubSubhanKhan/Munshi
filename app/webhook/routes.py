"""WhatsApp webhook endpoints: Meta's verification handshake and incoming message events."""

import hmac
import json
import logging
from collections import OrderedDict
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.agent.router import IntentRouter, get_intent_router
from app.config import Settings, get_settings
from app.models.message import IncomingMessage
from app.webhook.client import WhatsAppClient, WhatsAppSendError, split_text
from app.webhook.parser import extract_messages
from app.webhook.security import is_valid_signature

logger = logging.getLogger(__name__)

router = APIRouter()

# A reaction is an emoji on an earlier message, not something to answer.
NO_REPLY_MESSAGE_TYPES = {"reaction"}

# Sent when building the reply crashed, so the customer is not left with no answer at all.
SOMETHING_WENT_WRONG_REPLY = (
    "Sorry, something went wrong on our side. A member of our team will reply to you here shortly."
)

# How much of each reply goes into the log.
LOGGED_REPLY_CHARS = 300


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
    agent: Annotated[IntentRouter, Depends(get_intent_router)],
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
            background_tasks.add_task(send_reply, client, agent, message)
    return {"status": "received"}


async def send_reply(client: WhatsAppClient, agent: IntentRouter, message: IncomingMessage) -> None:
    """Work out the reply to one message and send it, split into several messages if it is long."""
    try:
        text = (await agent.reply_to(message)).text
    except Exception:
        # Runs as a background task, so nothing above would report a crash. Log it and still answer.
        logger.exception("Could not build a reply to message %s", message.message_id)
        text = SOMETHING_WENT_WRONG_REPLY

    for part in split_text(text):
        try:
            reply_id = await client.send_text(message.sender, part)
        except WhatsAppSendError as exc:
            logger.error("Could not reply to message %s: %s", message.message_id, exc)
            return
        logger.info(
            "Replied to message %s (reply id %s): %r", message.message_id, reply_id, part[:LOGGED_REPLY_CHARS]
        )
