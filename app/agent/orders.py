"""Turns the lines the order extractor read into an order checked against the menu, and the reply
that reads it back with a total.

Plain code on purpose: availability, stock, prices and the total all come straight from the menu
rows, never from the language model, since the readback is what the customer checks before an order
becomes final.
"""

from app.models.menu import MenuItem, format_price
from app.models.order import ExtractedLineStatus, ExtractedOrder, Order, OrderLine

SUMMARY_INTRO = "Here is your order:"
CONFIRM_PROMPT = "Reply *YES* to confirm, or send your whole order again with any changes."
ISSUES_INTRO = "Some of your order needs a change before I can read it back:"
RESEND_PROMPT = "Please send your whole order again with these changes, and I will read it back with the total."


def check_order(extracted: ExtractedOrder, menu: list[MenuItem]) -> tuple[Order, list[str]]:
    """The lines that can be ordered as they are, and a customer facing note for every line that cannot.

    The same item asked for twice ("2 naan ... aur 2 naan") becomes one line with the quantities added.
    Nothing is ever swapped, capped or guessed: a line that cannot be ordered as asked becomes a note.
    """
    by_id = {item.item_id: item for item in menu}
    quantities: dict[str, int] = {}
    issues: list[str] = []

    for line in extracted.lines:
        words = line.customer_words
        if line.status is ExtractedLineStatus.MATCHED and line.item_id in by_id:
            item = by_id[line.item_id]
            if not item.available:
                issues.append(f'• "{words}": {item.display_name} is not available right now.')
            elif item.stock_quantity <= 0:
                issues.append(f'• "{words}": {item.display_name} is sold out.')
            else:
                quantities[item.item_id] = quantities.get(item.item_id, 0) + line.quantity
        elif line.status is ExtractedLineStatus.AMBIGUOUS:
            options = [by_id[i] for i in line.option_ids if i in by_id and by_id[i].can_be_ordered]
            if len(options) > 1:
                choices = ", ".join(f"{option.display_name} {format_price(option.price)}" for option in options)
                issues.append(f'• "{words}": which one? {choices}')
            elif options:
                only = options[0]
                issues.append(f'• "{words}": only {only.display_name} is available, at {format_price(only.price)}.')
            else:
                issues.append(f'• "{words}": not available right now.')
        elif line.status is ExtractedLineStatus.NOT_ON_MENU:
            issues.append(f'• "{words}": not on our menu.')
        else:
            issues.append(f'• "{words}": I could not tell which item you mean.')

    lines = []
    for item_id, quantity in quantities.items():
        item = by_id[item_id]
        if quantity > item.stock_quantity:
            issues.append(f"• {item.display_name}: only {item.stock_quantity} left.")
        else:
            lines.append(OrderLine(item=item, quantity=quantity))
    return Order(lines=tuple(lines)), issues


def order_reply_text(order: Order, issues: list[str]) -> str:
    """The readback with a total when the whole order can be made, otherwise what needs fixing."""
    if issues:
        parts = [ISSUES_INTRO, *issues]
        if order.lines:
            fine = ", ".join(f"{line.quantity} x {line.item.display_name}" for line in order.lines)
            parts += ["", f"The rest is fine: {fine}."]
        parts += ["", RESEND_PROMPT]
        return "\n".join(parts)
    return format_order_summary(order)


def format_order_summary(order: Order) -> str:
    lines = [SUMMARY_INTRO]
    lines += [f"• {line.quantity} x {line.item.display_name}: {format_price(line.total)}" for line in order.lines]
    lines += [f"*Total: {format_price(order.total)}*", "", CONFIRM_PROMPT]
    return "\n".join(lines)
