"""Tells the restaurant about each new order, and about each customer the bot passed to a person, on
the WhatsApp numbers in ORDER_ALERT_NUMBERS.

An alert goes out as the message template named in ORDER_ALERT_TEMPLATE, since WhatsApp delivers an
approved template at any time. Without a template it goes out as plain text, which WhatsApp delivers
only to a number that messaged the bot in the last 24 hours: enough for testing, not for a restaurant.

The template's body takes 5 values, in this order (the README has the whole template to submit to Meta):
    {{1}} the order number          261220-K4QX
    {{2}} the customer              Ali, +923001234567
    {{3}} the items, on one line    2 x Chicken Biryani (Full), 1 x Raita
    {{4}} the total                 Rs 1,780
    {{5}} the status                Confirmed. The stock is already taken from the sheet.

A customer the bot passed to a person goes out as the template in HANDOFF_ALERT_TEMPLATE, with 3 values:
    {{1}} the customer              Ali, +923001234567
    {{2}} what they said            biryani mein mirch kam kar dena
    {{3}} why the bot passed it on  A request the bot does not handle (special_request)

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
# What the customer said and why the bot passed it on are cut to fit in one alert.
MAX_SAID_CHARS = 300
MAX_REASON_CHARS = 200

HANDOFF_FOOTER = "The bot told the customer that a team member will contact them. Please contact the customer directly."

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
        self,
        sender: AlertSender,
        numbers: Sequence[str],
        template: str = "",
        template_language: str = "en",
        handoff_template: str = "",
    ) -> None:
        self._sender = sender
        self._numbers = tuple(numbers)
        self._template = template
        self._template_language = template_language
        self._handoff_template = handoff_template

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
        what = f"Order {placed.order_id}"
        values, text = template_values(placed, status), alert_text(placed, status)
        await asyncio.gather(*(self._send(number, what, self._template, values, text) for number in self._numbers))

    async def customer_needs_help(self, phone: str, name: str | None, said: str, reason: str) -> None:
        """Tell every alert number that the bot passed this customer to a person, and why. Never raises."""
        what = f"Handoff for {phone}"
        if not self._numbers:
            logger.warning("%s was not sent to the restaurant: ORDER_ALERT_NUMBERS is not set", what)
            return
        values = handoff_values(phone, name, said, reason)
        text = handoff_text(*values)
        await asyncio.gather(
            *(self._send(number, what, self._handoff_template, values, text) for number in self._numbers)
        )

    async def _send(self, number: str, what: str, template: str, values: list[str], text: str) -> None:
        """Send one alert as the template if there is one, else as plain text. Logs the outcome.

        If the template cannot be sent (paused by Meta, or its name or language is wrong), plain text is
        tried, which still arrives if that phone messaged the bot in the last 24 hours.
        """
        if template:
            try:
                message_id = await self._sender.send_template(number, template, self._template_language, values)
            except MessageSendError as exc:
                logger.error(
                    "%s could not be sent to the restaurant number %s as a template, trying plain text: %s", what, number, exc
                )
            else:
                logger.info("%s sent to the restaurant number %s (message id %s)", what, number, message_id)
                return
        try:
            message_id = await self._sender.send_text(number, text)
        except MessageSendError as exc:
            logger.error("%s could not be sent to the restaurant number %s: %s", what, number, exc)
            return
        logger.info("%s sent to the restaurant number %s (message id %s)", what, number, message_id)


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
    return contact(placed.customer_phone, placed.customer_name)


def contact(phone: str, name: str | None) -> str:
    """For example "Ali, +923001234567", or only the number when there is no name."""
    number = phone if phone.startswith("+") else f"+{phone}"
    short_name = " ".join((name or "").split())[:MAX_NAME_CHARS].strip()
    return f"{short_name}, {number}" if short_name else number


def handoff_values(phone: str, name: str | None, said: str, reason: str) -> list[str]:
    """The handoff template's 3 values: the customer, what they said, and why the bot passed it on."""
    return [contact(phone, name), shorten(said, MAX_SAID_CHARS), shorten(reason, MAX_REASON_CHARS)]


def handoff_text(customer: str, said: str, reason: str) -> str:
    """The handoff alert as plain text, for when no template is set."""
    return "\n".join(
        ["*Customer needs help*", f"Customer: {customer}", f"Their message: {said}", f"Reason: {reason}", "", HANDOFF_FOOTER]
    )


def shorten(text: str, limit: int) -> str:
    """The text on one line, cut to the limit with "..." at the end if it is longer."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 3].rstrip() + "..."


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
    handoff_template = settings.handoff_alert_template.strip()
    if numbers:
        for setting, value, kind in (
            ("ORDER_ALERT_TEMPLATE", template, "order alerts"),
            ("HANDOFF_ALERT_TEMPLATE", handoff_template, "alerts about customers who need a person"),
        ):
            if not value:
                logger.warning(
                    "%s is not set, so %s go out as plain text, which WhatsApp delivers only to a number that "
                    "messaged the bot in the last 24 hours",
                    setting,
                    kind,
                )
    language = settings.order_alert_template_language.strip() or "en"
    return RestaurantNotifier(sender, numbers, template, language, handoff_template)


@lru_cache
def get_restaurant_notifier() -> RestaurantNotifier:
    settings = get_settings()
    return restaurant_notifier(settings, whatsapp_client(settings))
