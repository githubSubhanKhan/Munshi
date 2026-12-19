from datetime import UTC, datetime
from decimal import Decimal

from app.agent.orders import (
    CHOOSE_PROMPT,
    CHOOSE_THEN_CONFIRM_PROMPT,
    CONFIRM_PROMPT,
    CONFIRMED_INTRO,
    WHAT_TO_ORDER_PROMPT,
    apply_changes,
    cart_order,
    confirmed_order_text,
    format_order_summary,
    order_one_line,
    order_reply_text,
    price_change_notes,
    quote_for,
    quote_matches_cart,
    quote_one_line,
)
from app.models.order import ExtractedLine, ExtractedLineStatus as S, ExtractedOrder, OrderAction as A, PlacedOrder, QuotedLine
from app.models.session import CartLine
from tests.menu_samples import MENU, item


def add(item_id, quantity=1, words=None) -> ExtractedLine:
    return ExtractedLine(customer_words=words or item_id, action=A.ADD, quantity=quantity, status=S.MATCHED, item_id=item_id)


def set_to(item_id, quantity, words=None) -> ExtractedLine:
    return ExtractedLine(customer_words=words or item_id, action=A.SET, quantity=quantity, status=S.MATCHED, item_id=item_id)


def ambiguous(words, *option_ids, action=A.ADD, quantity=1) -> ExtractedLine:
    return ExtractedLine(customer_words=words, action=action, quantity=quantity, status=S.AMBIGUOUS, option_ids=option_ids)


def cart(**quantities) -> list[CartLine]:
    """cart(BIR_CHK_F=2) is [CartLine("BIR-CHK-F", 2)]: underscores stand for the dashes in item ids."""
    return [CartLine(item_id=key.replace("_", "-"), quantity=quantity) for key, quantity in quantities.items()]


def apply(current, *lines, clear_cart=False, menu=MENU):
    return apply_changes(current, ExtractedOrder(clear_cart=clear_cart, lines=lines), menu)


def as_pairs(lines: list[CartLine]) -> list[tuple[str, int]]:
    return [(line.item_id, line.quantity) for line in lines]


# Building a cart


def test_new_order_fills_an_empty_cart():
    update = apply([], add("BIR-CHK-F", 2), add("SID-RAITA"))
    assert as_pairs(update.cart) == [("BIR-CHK-F", 2), ("SID-RAITA", 1)]
    assert update.issues == []
    assert not update.open_question


def test_adding_puts_new_items_after_the_existing_ones():
    update = apply(cart(BIR_CHK_F=2), add("SID-RAITA"))
    assert as_pairs(update.cart) == [("BIR-CHK-F", 2), ("SID-RAITA", 1)]


def test_adding_an_item_already_in_the_cart_adds_to_its_quantity():
    update = apply(cart(BIR_CHK_F=2), add("BIR-CHK-F", 1))
    assert as_pairs(update.cart) == [("BIR-CHK-F", 3)]


def test_same_item_twice_in_one_message_is_added_up():
    update = apply([], add("SID-RAITA", 2), add("BIR-CHK-H"), add("SID-RAITA", 1))
    assert as_pairs(update.cart) == [("SID-RAITA", 3), ("BIR-CHK-H", 1)]


# Changing a cart


def test_set_changes_the_quantity():
    update = apply(cart(BIR_CHK_F=2, SID_RAITA=1), set_to("BIR-CHK-F", 3))
    assert as_pairs(update.cart) == [("BIR-CHK-F", 3), ("SID-RAITA", 1)]


def test_set_to_zero_removes_the_item():
    update = apply(cart(BIR_CHK_F=2, SID_RAITA=1), set_to("SID-RAITA", 0, words="raita hata do"))
    assert as_pairs(update.cart) == [("BIR-CHK-F", 2)]
    assert update.issues == []


def test_removing_an_item_not_in_the_cart_says_so():
    update = apply(cart(BIR_CHK_F=2), set_to("SID-RAITA", 0, words="raita"))
    assert as_pairs(update.cart) == [("BIR-CHK-F", 2)]
    assert update.issues == ['• "raita": Raita is not in your order.']


def test_switching_a_variant_is_a_removal_and_an_addition():
    update = apply(cart(BIR_CHK_H=2, SID_RAITA=1), set_to("BIR-CHK-H", 0), add("BIR-CHK-F", 2))
    assert as_pairs(update.cart) == [("SID-RAITA", 1), ("BIR-CHK-F", 2)]


def test_lowering_a_quantity_is_always_possible():
    update = apply(cart(KAR_MUT_F=4), set_to("KAR-MUT-F", 1))
    assert as_pairs(update.cart) == [("KAR-MUT-F", 1)]


def test_clear_cart_empties_it():
    update = apply(cart(BIR_CHK_F=2, SID_RAITA=1), clear_cart=True)
    assert update.cart == []
    assert update.issues == []


def test_clear_cart_with_new_lines_starts_a_new_order():
    update = apply(cart(BIR_CHK_F=2), add("BBQ-TIKKA", 2), clear_cart=True)
    assert as_pairs(update.cart) == [("BBQ-TIKKA", 2)]


def test_change_to_an_ambiguous_item_uses_the_only_option_in_the_cart():
    # "remove the biryani" when only the full one is in the order can only mean the full one.
    update = apply(cart(BIR_CHK_F=2, SID_RAITA=1), ambiguous("biryani", "BIR-CHK-H", "BIR-CHK-F", action=A.SET, quantity=0))
    assert as_pairs(update.cart) == [("SID-RAITA", 1)]
    assert not update.open_question


def test_change_to_an_ambiguous_item_asks_which_when_several_are_in_the_cart():
    update = apply(cart(BIR_CHK_H=1, BIR_CHK_F=2), ambiguous("biryani", "BIR-CHK-H", "BIR-CHK-F", action=A.SET, quantity=0))
    assert as_pairs(update.cart) == [("BIR-CHK-H", 1), ("BIR-CHK-F", 2)]
    assert update.issues == ['• "biryani": which one? Chicken Biryani (Half), Chicken Biryani (Full)']
    assert update.open_question


def test_change_to_an_ambiguous_item_with_none_in_the_cart():
    update = apply(cart(SID_RAITA=1), ambiguous("biryani", "BIR-CHK-H", "BIR-CHK-F", action=A.SET, quantity=0))
    assert update.issues == ['• "biryani": that is not in your order.']


# What cannot be ordered


def test_switched_off_item_is_not_added():
    update = apply([], add("BBQ-MALAI", 2, words="malai boti"))
    assert update.cart == []
    assert update.issues == ['• "malai boti": Malai Boti is not available right now.']


def test_sold_out_item_is_not_added():
    update = apply([], add("KAR-MUT-H", words="half mutton karahi"))
    assert update.issues == ['• "half mutton karahi": Mutton Karahi (Half) is sold out.']


def test_more_than_the_stock_leaves_the_cart_as_it_was():
    update = apply(cart(KAR_MUT_F=2), set_to("KAR-MUT-F", 10))
    assert as_pairs(update.cart) == [("KAR-MUT-F", 2)]
    assert update.issues == ["• Mutton Karahi (Full): only 4 left."]


def test_adding_past_the_stock_counts_what_is_already_in_the_cart():
    update = apply(cart(KAR_MUT_F=3), add("KAR-MUT-F", 2))
    assert as_pairs(update.cart) == [("KAR-MUT-F", 3)]
    assert update.issues == ["• Mutton Karahi (Full): only 4 left."]


def test_ambiguous_addition_asks_which_one_with_prices():
    update = apply([], ambiguous("biryani", "BIR-CHK-H", "BIR-CHK-F"))
    assert update.issues == ['• "biryani": which one? Chicken Biryani (Half) Rs 450, Chicken Biryani (Full) Rs 850']
    assert update.open_question


def test_ambiguous_addition_leaves_out_options_that_cannot_be_ordered():
    update = apply([], ambiguous("mutton karahi", "KAR-MUT-H", "KAR-MUT-F"))
    assert update.issues == ['• "mutton karahi": only Mutton Karahi (Full) is available, at Rs 3,600.']
    assert not update.open_question


def test_ambiguous_addition_with_no_option_available():
    update = apply([], ambiguous("boti", "BBQ-MALAI", "KAR-MUT-H"))
    assert update.issues == ['• "boti": not available right now.']


def test_item_not_on_the_menu():
    pizza = ExtractedLine(customer_words="pizza", quantity=1, status=S.NOT_ON_MENU)
    assert apply([], pizza).issues == ['• "pizza": not on our menu.']


def test_unclear_line_is_never_added():
    line = ExtractedLine(customer_words="wo cheez", quantity=1, status=S.UNCLEAR)
    update = apply([], line)
    assert update.cart == []
    assert update.issues == ['• "wo cheez": I could not tell which item you mean.']


# The cart checked against the menu as it is now


def test_item_switched_off_since_it_was_added_is_taken_out():
    update = apply(cart(BBQ_MALAI=1, SID_RAITA=1))
    assert as_pairs(update.cart) == [("SID-RAITA", 1)]
    assert update.issues == ["• Malai Boti is no longer available, so I took it out of your order."]


def test_item_gone_from_the_menu_is_taken_out():
    update = apply(cart(PIZZA_L=1))
    assert update.cart == []
    assert update.issues == ["• PIZZA-L is no longer on our menu, so I took it out of your order."]


def test_item_whose_stock_fell_below_the_cart_quantity_is_taken_out():
    update = apply(cart(KAR_MUT_F=6))
    assert update.cart == []
    assert update.issues == ["• Mutton Karahi (Full): only 4 left, so I took it out of your order."]


# Pricing and the reply


def test_cart_is_priced_from_the_menu():
    order = cart_order(cart(KAR_MUT_F=2, BIR_CHK_H=3, SID_RAITA=1), MENU)
    assert order.total == Decimal("3600") * 2 + Decimal("450") * 3 + Decimal("80")


def test_prices_with_paisa_add_up_exactly():
    menu = [item("TEA", "Chai", None, "Drinks", "99.50")]
    order = cart_order([CartLine(item_id="TEA", quantity=3)], menu)
    assert order.total == Decimal("298.50")
    assert "*Total: Rs 298.50*" in format_order_summary(order)


def test_clean_readback_asks_for_yes():
    text = order_reply_text(cart_order(cart(BIR_CHK_F=2, SID_RAITA=4), MENU), [], open_question=False)
    assert text == (
        "Here is your order:\n"
        "• 2 x Chicken Biryani (Full): Rs 1,700\n"
        "• 4 x Raita: Rs 320\n"
        "*Total: Rs 2,020*\n"
        "\n"
        f"{CONFIRM_PROMPT}"
    )


def test_readback_with_notes_puts_them_first():
    notes = ['• "pizza": not on our menu.']
    text = order_reply_text(cart_order(cart(BBQ_TIKKA=2), MENU), notes, open_question=False)
    assert text.startswith('• "pizza": not on our menu.\n\nHere is your order:\n• 2 x Chicken Tikka: Rs 900')
    assert text.endswith(CONFIRM_PROMPT)


def test_readback_with_an_open_question_asks_for_the_choice_first():
    notes = ['• "biryani": which one? Chicken Biryani (Half) Rs 450, Chicken Biryani (Full) Rs 850']
    text = order_reply_text(cart_order(cart(SID_RAITA=1), MENU), notes, open_question=True)
    assert "*Total: Rs 80*" in text
    assert text.endswith(CHOOSE_THEN_CONFIRM_PROMPT)


def test_empty_order_with_a_question_asks_only_for_the_choice():
    notes = ['• "biryani": which one? Chicken Biryani (Half) Rs 450, Chicken Biryani (Full) Rs 850']
    text = order_reply_text(cart_order([], MENU), notes, open_question=True)
    assert "Total" not in text
    assert text.endswith(CHOOSE_PROMPT)


def test_empty_order_without_a_question_asks_what_to_order():
    text = order_reply_text(cart_order([], MENU), ['• "pizza": not on our menu.'], open_question=False)
    assert text == f'• "pizza": not on our menu.\n\n{WHAT_TO_ORDER_PROMPT}'


def test_order_on_one_line():
    assert order_one_line(cart_order(cart(BIR_CHK_F=2, SID_RAITA=1), MENU)) == (
        "2 x Chicken Biryani (Full), 1 x Raita, total Rs 1,780"
    )


# The quote a YES places, and the reply once an order is placed


def quoted(item_id: str, quantity: int, price: str) -> QuotedLine:
    return QuotedLine(item_id=item_id, quantity=quantity, unit_price=Decimal(price))


def test_quote_holds_each_line_at_the_price_read_back():
    assert quote_for(cart_order(cart(BIR_CHK_F=2, SID_RAITA=1), MENU)) == [
        quoted("BIR-CHK-F", 2, "850"),
        quoted("SID-RAITA", 1, "80"),
    ]


def test_quote_matches_the_same_cart_in_any_order():
    quote = [quoted("BIR-CHK-F", 2, "850"), quoted("SID-RAITA", 1, "80")]
    assert quote_matches_cart(quote, cart(SID_RAITA=1, BIR_CHK_F=2))


def test_quote_does_not_match_a_changed_cart():
    quote = [quoted("BIR-CHK-F", 2, "850")]
    assert not quote_matches_cart(quote, cart(BIR_CHK_F=3))
    assert not quote_matches_cart(quote, cart(BIR_CHK_F=2, SID_RAITA=1))
    assert not quote_matches_cart([], [])


def test_price_change_is_noted_with_the_old_and_new_price():
    dearer = [item if item.item_id != "BIR-CHK-F" else item.model_copy(update={"price": Decimal("900")}) for item in MENU]
    notes = price_change_notes([quoted("BIR-CHK-F", 2, "850"), quoted("SID-RAITA", 1, "80")], cart(BIR_CHK_F=2, SID_RAITA=1), dearer)
    assert notes == ["• Chicken Biryani (Full) is now Rs 900 (it was Rs 850)."]


def test_no_price_notes_when_prices_are_unchanged_or_nothing_was_quoted():
    assert price_change_notes([quoted("BIR-CHK-F", 2, "850")], cart(BIR_CHK_F=2), MENU) == []
    assert price_change_notes([], cart(BIR_CHK_F=2), MENU) == []


def test_quote_on_one_line_for_handoff_notes():
    assert quote_one_line([quoted("BIR-CHK-F", 2, "850"), quoted("SID-RAITA", 1, "80")]) == (
        "2 x BIR-CHK-F, 1 x SID-RAITA, total Rs 1,780"
    )


def test_confirmed_order_gives_the_order_number_and_the_whole_order():
    placed = PlacedOrder(
        order_id="261219-K4QX",
        placed_at=datetime(2026, 12, 19, 9, 5, tzinfo=UTC),
        customer_phone="923001234567",
        order=cart_order(cart(BIR_CHK_F=2, SID_RAITA=1), MENU),
    )
    assert confirmed_order_text(placed) == (
        f"{CONFIRMED_INTRO}\n"
        "Order number: *261219-K4QX*\n"
        "\n"
        "• 2 x Chicken Biryani (Full): Rs 1,700\n"
        "• 1 x Raita: Rs 80\n"
        "*Total: Rs 1,780*"
    )
