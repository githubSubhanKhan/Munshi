from decimal import Decimal

from app.agent.orders import (
    CONFIRM_PROMPT,
    ISSUES_INTRO,
    RESEND_PROMPT,
    check_order,
    format_order_summary,
    order_reply_text,
)
from app.models.order import ExtractedLine, ExtractedLineStatus as S, ExtractedOrder
from tests.menu_samples import MENU, item


def matched(item_id, quantity=1, words=None) -> ExtractedLine:
    return ExtractedLine(customer_words=words or item_id, quantity=quantity, status=S.MATCHED, item_id=item_id)


def order_of(*lines: ExtractedLine) -> ExtractedOrder:
    return ExtractedOrder(lines=lines)


def reply_for(*lines: ExtractedLine, menu=MENU) -> str:
    order, issues = check_order(order_of(*lines), menu)
    return order_reply_text(order, issues)


# Orders that can be made as asked


def test_order_is_read_back_with_line_totals_and_a_total():
    text = reply_for(matched("BIR-CHK-F", 2), matched("SID-RAITA", 4))
    assert text == (
        "Here is your order:\n"
        "• 2 x Chicken Biryani (Full): Rs 1,700\n"
        "• 4 x Raita: Rs 320\n"
        "*Total: Rs 2,020*\n"
        "\n"
        f"{CONFIRM_PROMPT}"
    )


def test_total_is_worked_out_from_menu_prices():
    order, issues = check_order(order_of(matched("KAR-MUT-F", 2), matched("BIR-CHK-H", 3), matched("SID-RAITA")), MENU)
    assert issues == []
    assert order.total == Decimal("3600") * 2 + Decimal("450") * 3 + Decimal("80")


def test_prices_with_paisa_add_up_exactly():
    menu = [item("TEA", "Chai", None, "Drinks", "99.50")]
    order, _ = check_order(order_of(matched("TEA", 3)), menu)
    assert order.total == Decimal("298.50")
    assert "*Total: Rs 298.50*" in format_order_summary(order)


def test_same_item_twice_becomes_one_line_with_quantities_added():
    order, issues = check_order(order_of(matched("SID-RAITA", 2), matched("BIR-CHK-H"), matched("SID-RAITA", 1)), MENU)
    assert issues == []
    assert [(line.item.item_id, line.quantity) for line in order.lines] == [("SID-RAITA", 3), ("BIR-CHK-H", 1)]


def test_quantity_equal_to_stock_is_fine():
    order, issues = check_order(order_of(matched("KAR-MUT-F", 4)), MENU)
    assert issues == []
    assert order.lines[0].quantity == 4


# Lines that cannot be made as asked


def test_switched_off_item_is_not_ordered():
    order, issues = check_order(order_of(matched("BBQ-MALAI", 2, words="malai boti")), MENU)
    assert order.lines == ()
    assert issues == ['• "malai boti": Malai Boti is not available right now.']


def test_sold_out_item_is_not_ordered():
    _, issues = check_order(order_of(matched("KAR-MUT-H", words="half mutton karahi")), MENU)
    assert issues == ['• "half mutton karahi": Mutton Karahi (Half) is sold out.']


def test_more_than_the_stock_is_not_ordered_or_capped():
    order, issues = check_order(order_of(matched("KAR-MUT-F", 10)), MENU)
    assert order.lines == ()
    assert issues == ["• Mutton Karahi (Full): only 4 left."]


def test_stock_is_checked_against_the_added_up_quantity():
    _, issues = check_order(order_of(matched("KAR-MUT-F", 3), matched("KAR-MUT-F", 2)), MENU)
    assert issues == ["• Mutton Karahi (Full): only 4 left."]


def test_ambiguous_line_asks_which_one_with_prices():
    line = ExtractedLine(customer_words="biryani", quantity=1, status=S.AMBIGUOUS, option_ids=("BIR-CHK-H", "BIR-CHK-F"))
    _, issues = check_order(order_of(line), MENU)
    assert issues == ['• "biryani": which one? Chicken Biryani (Half) Rs 450, Chicken Biryani (Full) Rs 850']


def test_ambiguous_line_leaves_out_options_that_cannot_be_ordered():
    line = ExtractedLine(
        customer_words="mutton karahi", quantity=1, status=S.AMBIGUOUS, option_ids=("KAR-MUT-H", "KAR-MUT-F")
    )
    _, issues = check_order(order_of(line), MENU)
    assert issues == ['• "mutton karahi": only Mutton Karahi (Full) is available, at Rs 3,600.']


def test_ambiguous_line_with_no_option_available():
    line = ExtractedLine(customer_words="boti", quantity=1, status=S.AMBIGUOUS, option_ids=("BBQ-MALAI", "KAR-MUT-H"))
    _, issues = check_order(order_of(line), MENU)
    assert issues == ['• "boti": not available right now.']


def test_item_not_on_the_menu():
    line = ExtractedLine(customer_words="pizza", quantity=1, status=S.NOT_ON_MENU)
    _, issues = check_order(order_of(line), MENU)
    assert issues == ['• "pizza": not on our menu.']


def test_unclear_line_is_never_ordered():
    line = ExtractedLine(customer_words="wo cheez", quantity=1, status=S.UNCLEAR)
    order, issues = check_order(order_of(line), MENU)
    assert order.lines == ()
    assert issues == ['• "wo cheez": I could not tell which item you mean.']


# The reply when something needs changing


def test_reply_with_issues_names_the_fine_lines_and_asks_for_the_order_again_without_a_total():
    pizza = ExtractedLine(customer_words="pizza", quantity=1, status=S.NOT_ON_MENU)
    text = reply_for(pizza, matched("BBQ-TIKKA", 2))
    assert text == (
        f"{ISSUES_INTRO}\n"
        '• "pizza": not on our menu.\n'
        "\n"
        "The rest is fine: 2 x Chicken Tikka.\n"
        "\n"
        f"{RESEND_PROMPT}"
    )
    assert "Total" not in text
    assert "YES" not in text


def test_reply_with_only_issues_has_no_fine_lines():
    text = reply_for(matched("BBQ-MALAI", words="malai boti"))
    assert "The rest is fine" not in text
    assert text.endswith(RESEND_PROMPT)
