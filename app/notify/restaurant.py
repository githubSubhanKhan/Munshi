"""Tells the restaurant about each new order, on the WhatsApp numbers in ORDER_ALERT_NUMBERS.

An alert goes out as the message template named in ORDER_ALERT_TEMPLATE, since WhatsApp delivers an
approved template at any time. Without a template it goes out as plain text, which WhatsApp delivers
only to a number that messaged the bot in the last 24 hours: enough for testing, not for a restaurant.

The template's body takes 5 values, in this order (the README has the whole template to submit to Meta):
    {{1}} the order number          261220-K4QX
    {{2}} the customer              Ali, +923001234567
    {{3}} the items, on one line    2 x Chicken Biryani (Full), 1 x Raita
    {{4}} the total                 Rs 1,780
    {{5}} the status                Confirmed. The stock is already taken from the sheet.

The WhatsApp API call itself is made by app/webhook: this module only needs something that sends.
"""

import asyncio
import logging
import re
from collections.abc import Sequence
from functools import lru_cache
from typing import Protocol

from app.agent.orders import priced_lines
from app.config import Settings, get_settings
from app.models.menu import format_price
from app.models.order import Order, PlacedOrder, PlaceOutcome, PlaceResult
from app.models.sending import MessageSendError
from app.webhook.client import whatsapp_client

logger = logging.getLogger(__name__)

# A long list of items is cut to this many characters, ending with how many more there are, since
# WhatsApp limits the length of a template.
MAX_ITEMS_CHARS = 600
# The customer's WhatsApp profile name is theirs to choose, so it is kept short.
MAX_NAME_CHARS = 60

STATUS_CONFIRMED = "Confirmed. The stock is already taken from the sheet."
STATUS_NOT_MARKED = (
    "Confirmed and the stock is taken, but the order is still pending in the orders tab. "
    "Please set its status to confirmed."
)
STATUS_NEEDS_CHECK = (
    "NOT final yet. The stock could not be taken from the sheet, so please check the stock, "
    "set the order to confirmed in the orders tab, and contact the customer."
)

# Only spaces, brackets, dots, dashes and a leading + may surround the digits of a number.
NUMBER_PATTERN = re.compile(r"\+?[\d\s().\-]+")


class AlertSender(Protocol):
    """Sends WhatsApp messages, raising MessageSendError for one that cannot be sent."""

    async def send_text(self, to: str, body: str) -> str: ...

    async def send_template(self, to: str, name: str, language: str, parameters: Sequence[str] = ()) -> str: ...


class RestaurantNotifier:
    def __init__(
        self, sender: AlertSender, numbers: Sequence[str], template: str = "", template_language: str = "en"
    ) -> None:
        self._sender = sender
        self._numbers = tuple(numbers)
        self._template = template
        self._template_language = template_language

    @property
    def numbers(self) -> tuple[str, ...]:
        return self._numbers

    async def order_placed(self, result: PlaceResult) -> None:
        """Tell every alert number about an order the customer confirmed. Never raises.

        Sent for a placed order, and for one recorded for a person to check, since the restaurant
        must act on both. Every alert number is sent to at the same time.
        """
        placed = result.order
        if placed is None or result.outcome not in (PlaceOutcome.PLACED, PlaceOutcome.NEEDS_CHECK):
            return
        if not self._numbers:
            logger.warning("Order %s was not sent to the restaurant: ORDER_ALERT_NUMBERS is not set", placed.order_id)
            return
        status = order_status(result)
        await asyncio.gather(*(self._send(number, placed, status) for number in self._numbers))

    async def _send(self, number: str, placed: PlacedOrder, status: str) -> None:
        try:
            if self._template:
                values = template_values(placed, status)
                message_id = await self._sender.send_template(number, self._template, self._template_language, values)
            else:
                message_id = await self._sender.send_text(number, alert_text(placed, status))
        except MessageSendError as exc:
            logger.error("Order %s could not be sent to the restaurant number %s: %s", placed.order_id, number, exc)
            return
        logger.info("Order %s sent to the restaurant number %s (message id %s)", placed.order_id, number, message_id)


def order_status(result: PlaceResult) -> str:
    """What the restaurant needs to know about the order's state, in one sentence or two."""
    if result.outcome is PlaceOutcome.NEEDS_CHECK:
        return STATUS_NEEDS_CHECK
    return STATUS_NOT_MARKED if result.problem else STATUS_CONFIRMED


def template_values(placed: PlacedOrder, status: str) -> list[str]:
    """The template's 5 values: order number, customer, items, total, status. Each fits on one line."""
    return [placed.order_id, customer_contact(placed), items_line(placed.order), format_price(placed.order.total), status]


def alert_text(placed: PlacedOrder, status: str) -> str:
    """The alert as plain text, with each line's price, for when no template is set."""
    return "\n".join(
        [
            f"*New order {placed.order_id}*",
            f"Customer: {customer_contact(placed)}",
            "",
            *priced_lines(placed.order),
            "",
            f"Status: {status}",
        ]
    )


def customer_contact(placed: PlacedOrder) -> str:
    """The customer's WhatsApp name if they have one, then their number with a + so it can be tapped."""
    phone = placed.customer_phone if placed.customer_phone.startswith("+") else f"+{placed.customer_phone}"
    name = " ".join((placed.customer_name or "").split())[:MAX_NAME_CHARS].strip()
    return f"{name}, {phone}" if name else phone


def items_line(order: Order, limit: int = MAX_ITEMS_CHARS) -> str:
    """The items on one line, for example "2 x Chicken Biryani (Full), 1 x Raita", cut to fit the limit."""
    items = [f"{line.quantity} x {line.item.display_name}" for line in order.lines]
    text = ", ".join(items)
    if len(text) <= limit:
        return text
    for kept in range(len(items) - 1, 0, -1):
        text = f"{', '.join(items[:kept])} and {len(items) - kept} more (see the orders tab)"
        if len(text) <= limit:
            return text
    return f"{len(items)} items (see the orders tab)"


def parse_numbers(text: str) -> tuple[str, ...]:
    """The numbers in ORDER_ALERT_NUMBERS, as WhatsApp writes them: digits only, country code first.

    Spaces, brackets, dashes and a leading + or 00 are allowed. A number that is not a full international
    number (one written the local way, such as 03001234567) is left out, with an error in the log.
    """
    numbers: list[str] = []
    for raw in text.split(","):
        raw = raw.strip()
        if not raw:
            continue
        digits = re.sub(r"\D", "", raw)
        if digits.startswith("00"):
            digits = digits[2:]
        if not NUMBER_PATTERN.fullmatch(raw) or digits.startswith("0") or not 8 <= len(digits) <= 15:
            logger.error(
                "ORDER_ALERT_NUMBERS: %r is not a full international number, so no alerts go to it. Write it "
                "with the country code first, for example 923001234567.",
                raw,
            )
            continue
        if digits not in numbers:
            numbers.append(digits)
    return tuple(numbers)


def restaurant_notifier(settings: Settings, sender: AlertSender) -> RestaurantNotifier:
    """The notifier for the alert numbers and template in settings. Logs what would stop alerts arriving."""
    numbers = parse_numbers(settings.order_alert_numbers)
    template = settings.order_alert_template.strip()
    if not numbers:
        logger.warning("ORDER_ALERT_NUMBERS is not set, so the restaurant is not told about new orders")
    elif not template:
        logger.warning(
            "ORDER_ALERT_TEMPLATE is not set, so order alerts go out as plain text, which WhatsApp delivers "
            "only to a number that messaged the bot in the last 24 hours"
        )
    return RestaurantNotifier(sender, numbers, template, settings.order_alert_template_language.strip() or "en")


@lru_cache
def get_restaurant_notifier() -> RestaurantNotifier:
    settings = get_settings()
    return restaurant_notifier(settings, whatsapp_client(settings))
