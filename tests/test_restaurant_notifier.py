import asyncio
import logging
from datetime import UTC, datetime

import pytest

from app.config import Settings
from app.models.order import Order, OrderLine, PlacedOrder, PlaceOutcome, PlaceResult
from app.models.sending import MessageSendError
from app.notify.restaurant import (
    HANDOFF_FOOTER,
    MAX_REASON_CHARS,
    MAX_SAID_CHARS,
    STATUS_CONFIRMED,
    STATUS_NEEDS_CHECK,
    STATUS_NOT_MARKED,
    RestaurantNotifier,
    alert_text,
    handoff_values,
    items_line,
    parse_numbers,
    restaurant_notifier,
    template_values,
)
from tests.menu_samples import BIRYANI_FULL, KARAHI_MUTTON_FULL, RAITA, item

KITCHEN = "923331112222"
OWNER = "923004445555"


class FakeSender:
    """Records every message, and fails for the numbers it is told to."""

    def __init__(self, failing: tuple[str, ...] = (), templates_fail: bool = False) -> None:
        self.templates_fail = templates_fail
        self.texts: list[tuple[str, str]] = []
        self.templates: list[tuple[str, str, str, list[str]]] = []
        self.failing = failing

    async def send_text(self, to, body):
        if to in self.failing:
            raise MessageSendError("WhatsApp API returned 400: Recipient phone number not in allowed list")
        self.texts.append((to, body))
        return f"wamid.TEXT{len(self.texts)}"

    async def send_template(self, to, name, language, parameters=()):
        if to in self.failing or self.templates_fail:
            raise MessageSendError("WhatsApp API returned 404: Template name does not exist in the translation")
        self.templates.append((to, name, language, list(parameters)))
        return f"wamid.TPL{len(self.templates)}"


def placed(name: str | None = "Ali", lines=((BIRYANI_FULL, 2), (RAITA, 1))) -> PlacedOrder:
    return PlacedOrder(
        order_id="261220-K4QX",
        placed_at=datetime(2026, 12, 20, 10, 42, tzinfo=UTC),
        customer_phone="923001234567",
        customer_name=name,
        order=Order(lines=tuple(OrderLine(item=menu_item, quantity=quantity) for menu_item, quantity in lines)),
    )


def result(outcome=PlaceOutcome.PLACED, problem=None, order=None) -> PlaceResult:
    return PlaceResult(outcome=outcome, order=order or placed(), problem=problem)


def notify(notifier: RestaurantNotifier, place_result: PlaceResult) -> None:
    asyncio.run(notifier.order_placed(place_result))


# What the restaurant is told


def test_alert_as_text_has_the_order_number_customer_lines_total_and_status():
    sender = FakeSender()
    notify(RestaurantNotifier(sender, [KITCHEN]), result())
    assert sender.texts == [
        (
            KITCHEN,
            "*New order 261220-K4QX*\n"
            "Customer: Ali, +923001234567\n"
            "\n"
            "• 2 x Chicken Biryani (Full): Rs 1,700\n"
            "• 1 x Raita: Rs 80\n"
            "*Total: Rs 1,780*\n"
            "\n"
            f"Status: {STATUS_CONFIRMED}",
        )
    ]
    assert sender.templates == []


def test_alert_as_template_fills_its_five_values_in_order():
    sender = FakeSender()
    notify(RestaurantNotifier(sender, [KITCHEN], "new_order_alert", "en"), result())
    assert sender.templates == [
        (
            KITCHEN,
            "new_order_alert",
            "en",
            ["261220-K4QX", "Ali, +923001234567", "2 x Chicken Biryani (Full), 1 x Raita", "Rs 1,780", STATUS_CONFIRMED],
        )
    ]
    assert sender.texts == []


def test_every_template_value_fits_on_one_line():
    order = placed(name="Ali\nKhan   (home)")
    assert all("\n" not in value and "  " not in value for value in template_values(order, STATUS_NEEDS_CHECK))
    assert template_values(order, STATUS_CONFIRMED)[1] == "Ali Khan (home), +923001234567"


def test_customer_without_a_whatsapp_name_is_shown_by_number():
    assert "Customer: +923001234567\n" in alert_text(placed(name=None), STATUS_CONFIRMED)
    assert template_values(placed(name="   "), STATUS_CONFIRMED)[1] == "+923001234567"


def test_long_customer_name_is_cut():
    name = template_values(placed(name="A" * 500), STATUS_CONFIRMED)[1]
    assert name == "A" * 60 + ", +923001234567"


def test_order_left_for_a_person_says_it_is_not_final():
    sender = FakeSender()
    notify(RestaurantNotifier(sender, [KITCHEN]), result(PlaceOutcome.NEEDS_CHECK, problem="taking its stock failed"))
    assert sender.texts[0][1].endswith(f"Status: {STATUS_NEEDS_CHECK}")
    assert STATUS_NEEDS_CHECK.startswith("NOT final")


def test_placed_order_still_pending_in_the_sheet_asks_to_set_its_status():
    sender = FakeSender()
    notify(RestaurantNotifier(sender, [KITCHEN], "new_order_alert"), result(problem="status still pending"))
    assert sender.templates[0][3][4] == STATUS_NOT_MARKED


@pytest.mark.parametrize("outcome", [PlaceOutcome.FAILED, PlaceOutcome.MENU_CHANGED])
def test_order_that_was_not_placed_is_not_sent(outcome):
    sender = FakeSender()
    notify(RestaurantNotifier(sender, [KITCHEN]), result(outcome))
    assert sender.texts == []


def test_result_without_an_order_is_not_sent():
    sender = FakeSender()
    notify(RestaurantNotifier(sender, [KITCHEN]), PlaceResult(outcome=PlaceOutcome.NEEDS_CHECK, problem="x"))
    assert sender.texts == []


def test_long_list_of_items_is_cut_and_says_how_many_more():
    many = tuple((item(f"X-{n}", f"Dish number {n}", None, "Test", "100"), 1) for n in range(60))
    line = items_line(placed(lines=many).order)
    assert len(line) <= 600
    assert line.startswith("1 x Dish number 0, 1 x Dish number 1, ")
    assert line.endswith("more (see the orders tab)")
    shown = line.count("1 x Dish number")
    assert f" and {60 - shown} more " in line


def test_short_list_of_items_is_not_cut():
    order = placed(lines=((KARAHI_MUTTON_FULL, 1),)).order
    assert items_line(order) == "1 x Mutton Karahi (Full)"


# Who is told, and what happens when sending fails


def test_every_alert_number_is_told():
    sender = FakeSender()
    notify(RestaurantNotifier(sender, [KITCHEN, OWNER]), result())
    assert sorted(to for to, _ in sender.texts) == sorted([KITCHEN, OWNER])


def test_sent_alert_is_logged_with_its_message_id(caplog):
    with caplog.at_level(logging.INFO, logger="app.notify.restaurant"):
        notify(RestaurantNotifier(FakeSender(), [KITCHEN]), result())
    assert f"Order 261220-K4QX sent to the restaurant number {KITCHEN} (message id wamid.TEXT1)" in caplog.text


def test_number_that_fails_is_logged_and_the_others_are_still_told(caplog):
    sender = FakeSender(failing=(KITCHEN,))
    with caplog.at_level(logging.ERROR, logger="app.notify.restaurant"):
        notify(RestaurantNotifier(sender, [KITCHEN, OWNER], "new_order_alert"), result())
    assert [to for to, *_ in sender.templates] == [OWNER]
    assert f"Order 261220-K4QX could not be sent to the restaurant number {KITCHEN}" in caplog.text
    assert "Template name does not exist" in caplog.text


def test_order_alert_goes_as_text_when_its_template_is_refused(caplog):
    sender = FakeSender(templates_fail=True)
    with caplog.at_level(logging.ERROR, logger="app.notify.restaurant"):
        notify(RestaurantNotifier(sender, [KITCHEN], "new_order_alert"), result())
    assert sender.texts == [(KITCHEN, alert_text(placed(), STATUS_CONFIRMED))]
    assert "as a template, trying plain text" in caplog.text


def test_no_alert_numbers_sends_nothing_and_says_so(caplog):
    sender = FakeSender()
    with caplog.at_level(logging.WARNING, logger="app.notify.restaurant"):
        notify(RestaurantNotifier(sender, []), result())
    assert sender.texts == [] and sender.templates == []
    assert "Order 261220-K4QX was not sent to the restaurant: ORDER_ALERT_NUMBERS is not set" in caplog.text


# Alert numbers from settings


@pytest.mark.parametrize(
    "text, numbers",
    [
        ("923331112222", (KITCHEN,)),
        ("+92 333 1112222", (KITCHEN,)),
        ("+92-333-111-2222", (KITCHEN,)),
        ("0092 (333) 1112222", (KITCHEN,)),
        (f"{KITCHEN}, +{OWNER}", (KITCHEN, OWNER)),
        (f"{KITCHEN},{KITCHEN}, +{KITCHEN}", (KITCHEN,)),
        (" , ", ()),
        ("", ()),
    ],
)
def test_alert_numbers_are_read_in_international_format(text, numbers):
    assert parse_numbers(text) == numbers


@pytest.mark.parametrize("bad", ["03331112222", "12345", "92333111222233334", "92333abc2222", "kitchen"])
def test_number_that_is_not_international_is_left_out_and_logged(bad, caplog):
    with caplog.at_level(logging.ERROR, logger="app.notify.restaurant"):
        assert parse_numbers(f"{bad}, {OWNER}") == (OWNER,)
    assert repr(bad) in caplog.text
    assert "country code first" in caplog.text


def settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_notifier_from_settings_uses_the_numbers_template_and_language():
    sender = FakeSender()
    notifier = restaurant_notifier(
        settings(order_alert_numbers=f"+{KITCHEN}", order_alert_template=" new_order_alert ", order_alert_template_language="en_US"),
        sender,
    )
    assert notifier.numbers == (KITCHEN,)
    notify(notifier, result())
    assert sender.templates[0][:3] == (KITCHEN, "new_order_alert", "en_US")


def test_notifier_from_settings_defaults_to_english():
    sender = FakeSender()
    notify(restaurant_notifier(settings(order_alert_numbers=KITCHEN, order_alert_template="new_order_alert"), sender), result())
    assert sender.templates[0][2] == "en"


def test_notifier_without_a_template_warns_that_text_needs_the_24_hour_window(caplog):
    with caplog.at_level(logging.WARNING, logger="app.notify.restaurant"):
        restaurant_notifier(settings(order_alert_numbers=KITCHEN), FakeSender())
    assert "ORDER_ALERT_TEMPLATE is not set" in caplog.text
    assert "24 hours" in caplog.text


def test_notifier_without_numbers_warns_that_the_restaurant_is_not_told(caplog):
    with caplog.at_level(logging.WARNING, logger="app.notify.restaurant"):
        restaurant_notifier(settings(), FakeSender())
    assert "ORDER_ALERT_NUMBERS is not set" in caplog.text


# Customers the bot passed to a person


def needs_help(notifier: RestaurantNotifier, said="biryani mein mirch kam kar dena", reason="A request the bot does not handle (special_request)", name="Ali"):
    asyncio.run(notifier.customer_needs_help("923001234567", name, said, reason))


def test_handoff_as_text_has_the_customer_their_message_and_the_reason():
    sender = FakeSender()
    needs_help(RestaurantNotifier(sender, [KITCHEN]))
    assert sender.texts == [
        (
            KITCHEN,
            "*Customer needs help*\n"
            "Customer: Ali, +923001234567\n"
            "Their message: biryani mein mirch kam kar dena\n"
            "Reason: A request the bot does not handle (special_request)\n"
            "\n"
            f"{HANDOFF_FOOTER}",
        )
    ]
    assert sender.templates == []


def test_handoff_as_template_fills_its_three_values_in_order():
    sender = FakeSender()
    needs_help(RestaurantNotifier(sender, [KITCHEN], "new_order_alert", "en_US", "customer_needs_help"))
    assert sender.templates == [
        (
            KITCHEN,
            "customer_needs_help",
            "en_US",
            ["Ali, +923001234567", "biryani mein mirch kam kar dena", "A request the bot does not handle (special_request)"],
        )
    ]


def test_handoff_without_its_own_template_goes_as_text_even_when_orders_have_one():
    sender = FakeSender()
    needs_help(RestaurantNotifier(sender, [KITCHEN], "new_order_alert"))
    assert sender.templates == []
    assert sender.texts[0][1].startswith("*Customer needs help*")


def test_handoff_values_fit_on_one_line_and_are_cut():
    customer, said, reason = handoff_values("923001234567", None, "line one\n\nline   two " * 100, "x" * 1000)
    assert customer == "+923001234567"
    assert "\n" not in said and "  " not in said
    assert len(said) <= MAX_SAID_CHARS and said.endswith("...") and not said.endswith(" ...")
    assert len(reason) == MAX_REASON_CHARS and reason.endswith("...")


def test_short_handoff_values_are_not_cut():
    assert handoff_values("+923001234567", "Ali", "1 raita", "unsure")[1:] == ["1 raita", "unsure"]


def test_handoff_goes_to_every_alert_number_and_is_logged(caplog):
    sender = FakeSender(failing=(KITCHEN,))
    with caplog.at_level(logging.INFO, logger="app.notify.restaurant"):
        needs_help(RestaurantNotifier(sender, [KITCHEN, OWNER]))
    assert [to for to, _ in sender.texts] == [OWNER]
    assert f"Handoff for 923001234567 could not be sent to the restaurant number {KITCHEN}" in caplog.text
    assert f"Handoff for 923001234567 sent to the restaurant number {OWNER}" in caplog.text


def test_handoff_with_no_alert_numbers_sends_nothing_and_says_so(caplog):
    sender = FakeSender()
    with caplog.at_level(logging.WARNING, logger="app.notify.restaurant"):
        needs_help(RestaurantNotifier(sender, []))
    assert sender.texts == [] and sender.templates == []
    assert "Handoff for 923001234567 was not sent to the restaurant: ORDER_ALERT_NUMBERS is not set" in caplog.text


def test_notifier_from_settings_uses_the_handoff_template_in_the_same_language():
    sender = FakeSender()
    notifier = restaurant_notifier(
        settings(
            order_alert_numbers=KITCHEN,
            order_alert_template="new_order_alert",
            handoff_alert_template=" customer_needs_help ",
            order_alert_template_language="en_US",
        ),
        sender,
    )
    needs_help(notifier)
    assert sender.templates[0][:3] == (KITCHEN, "customer_needs_help", "en_US")


def test_notifier_without_a_handoff_template_warns_that_text_needs_the_24_hour_window(caplog):
    with caplog.at_level(logging.WARNING, logger="app.notify.restaurant"):
        restaurant_notifier(settings(order_alert_numbers=KITCHEN, order_alert_template="new_order_alert"), FakeSender())
    assert "HANDOFF_ALERT_TEMPLATE is not set" in caplog.text
    assert "ORDER_ALERT_TEMPLATE is not set" not in caplog.text
