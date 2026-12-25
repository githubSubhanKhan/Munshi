"""WhatsApp webhook endpoints: Meta's verification handshake and incoming message events."""

import hmac
import json
import logging
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.agent.router import IntentRouter, get_intent_router
from app.config import Settings, get_settings
from app.models.message import IncomingMessage
from app.models.reply import Reply
from app.notify.restaurant import RestaurantNotifier, get_restaurant_notifier
from app.session.store import SessionError, SessionStore, get_session_store
from app.webhook.client import WhatsAppClient, WhatsAppSendError, split_text, whatsapp_client
from app.webhook.parser import extract_failed_deliveries, extract_messages
from app.webhook.security import is_valid_signature

logger = logging.getLogger(__name__)

router = APIRouter()

# A reaction is an emoji on an earlier message, not something to answer.
NO_REPLY_MESSAGE_TYPES = {"reaction"}

# Sent when building the reply crashed, so the customer is not left with no answer at all.
SOMETHING_WENT_WRONG_REPLY = "Sorry, something went wrong on our side. A member of our team will contact you shortly."
CRASH_HANDOFF_REASON = "The bot hit an error while working out its reply (the server log has the details)"

# The restaurant is told about a customer who needs a person at most once in this long, so a customer
# who sends several messages the bot cannot handle does not set off one alert for each.
HANDOFF_ALERT_EVERY_SECONDS = 10 * 60

# How much of each reply goes into the log.
LOGGED_REPLY_CHARS = 300


def get_whatsapp_client(settings: Annotated[Settings, Depends(get_settings)]) -> WhatsAppClient:
    return whatsapp_client(settings)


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
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    agent: Annotated[IntentRouter, Depends(get_intent_router)],
    notifier: Annotated[RestaurantNotifier, Depends(get_restaurant_notifier)],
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
    for failure in extract_failed_deliveries(payload, settings.whatsapp_phone_number_id):
        logger.error(
            "WhatsApp could not deliver message %s to %s: %s",
            failure.message_id,
            failure.recipient,
            "; ".join(failure.errors) or "no reason given",
        )
    for message in extract_messages(payload, settings.whatsapp_phone_number_id):
        if await is_repeat(sessions, message.message_id):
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
            background_tasks.add_task(send_reply, client, agent, notifier, sessions, message)
    return {"status": "received"}


async def is_repeat(sessions: SessionStore, message_id: str) -> bool:
    """True if the message was handled already (Meta sometimes delivers one twice)."""
    try:
        return await sessions.is_repeat(message_id)
    except SessionError as exc:
        # Answering a repeat twice is better than not answering a new message at all.
        logger.warning("Could not check whether message %s is a repeat, handling it: %s", message_id, exc)
        return False


async def send_reply(
    client: WhatsAppClient,
    agent: IntentRouter,
    notifier: RestaurantNotifier,
    sessions: SessionStore,
    message: IncomingMessage,
) -> None:
    """Work out the reply to one message and send it, split into several messages if it is long.

    If the message placed an order, the restaurant is told about it once the customer has their reply,
    and also when the reply could not be sent, since the order is placed either way. If the reply
    passed the customer to a person, the restaurant is told who, what they said, and why.
    """
    try:
        reply = await agent.reply_to(message)
    except Exception:
        # Runs as a background task, so nothing above would report a crash. Log it and still answer.
        logger.exception("Could not build a reply to message %s", message.message_id)
        reply = Reply(text=SOMETHING_WENT_WRONG_REPLY, handoff_reason=CRASH_HANDOFF_REASON)

    await send_text(client, message, reply.text)
    if reply.new_order is not None:
        # The order alert already says when a person must check the order.
        await notifier.order_placed(reply.new_order)
    elif reply.needs_handoff:
        await tell_restaurant_of_handoff(notifier, sessions, message, reply)


async def tell_restaurant_of_handoff(
    notifier: RestaurantNotifier, sessions: SessionStore, message: IncomingMessage, reply: Reply
) -> None:
    """Tell the restaurant that this customer needs a person, unless it was told in the last few minutes.

    A confirmed order that did not go through is always told, since an earlier alert about the same
    customer says nothing about that order.
    """
    try:
        first = await sessions.claim(f"handoff:{message.sender}", HANDOFF_ALERT_EVERY_SECONDS)
    except SessionError as exc:
        # Better the restaurant hears twice than not at all.
        logger.warning("Could not check for a recent handoff alert about %s, sending it anyway: %s", message.sender, exc)
        first = True
    if not first and not reply.order_at_risk:
        logger.info(
            "Handoff for %s not sent to the restaurant: it was told about this customer in the last %d minutes",
            message.sender,
            HANDOFF_ALERT_EVERY_SECONDS // 60,
        )
        return
    said = reply.customer_said or message.text or f"[{message.message_type} message]"
    await notifier.customer_needs_help(message.sender, message.sender_name, said, reply.handoff_reason or "")


async def send_text(client: WhatsAppClient, message: IncomingMessage, text: str) -> None:
    """Send the reply to one message, stopping at the first part that cannot be sent."""
    for part in split_text(text):
        try:
            reply_id = await client.send_text(message.sender, part)
        except WhatsAppSendError as exc:
            logger.error("Could not reply to message %s: %s", message.message_id, exc)
            return
        logger.info(
            "Replied to message %s (reply id %s): %r", message.message_id, reply_id, part[:LOGGED_REPLY_CHARS]
        )
