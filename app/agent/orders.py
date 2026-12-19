"""Applies what the order extractor read to the customer's cart, checked against the menu, and builds
the reply that reads the whole order back with a total, and the one that confirms a placed order.

Plain code on purpose: availability, stock, prices and the total all come straight from the menu
rows, never from the language model, since the readback is what the customer checks before an order
becomes final.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from app.models.menu import MenuItem, format_price
from app.models.order import ExtractedLineStatus, ExtractedOrder, Order, OrderAction, OrderLine, PlacedOrder, QuotedLine
from app.models.session import CartLine

SUMMARY_INTRO = "Here is your order:"
CONFIRMED_INTRO = "Thank you, your order is confirmed!"
CONFIRM_PROMPT = "Reply *YES* to confirm, or tell me what to add, remove or change."
CHOOSE_THEN_CONFIRM_PROMPT = "Tell me which one you would like, then reply *YES* to confirm."
CHOOSE_PROMPT = "Tell me which one you would like."
WHAT_TO_ORDER_PROMPT = "What would you like to order?"


@dataclass(frozen=True)
class CartUpdate:
    cart: list[CartLine]
    # A customer facing note for every change that could not be made as asked.
    issues: list[str] = field(default_factory=list)
    # The bot asked "which one?", so the order is not ready to confirm until the customer answers.
    open_question: bool = False


def apply_changes(cart: list[CartLine], extracted: ExtractedOrder, menu: list[MenuItem]) -> CartUpdate:
    """The cart after the extracted changes, and a note for each change that could not be made.

    The cart is first checked against the current menu, since an item may have been switched off
    or sold out since it was added. Nothing is ever swapped, capped or guessed: a change that cannot
    be made as asked leaves the cart as it was and becomes a note. Passing an empty ExtractedOrder
    only checks the cart.
    """
    by_id = {item.item_id: item for item in menu}
    quantities: dict[str, int] = {}
    issues: list[str] = []
    open_question = False

    if not extracted.clear_cart:
        for line in cart:
            item = by_id.get(line.item_id)
            if item is None:
                issues.append(f"• {line.item_id} is no longer on our menu, so I took it out of your order.")
            elif not item.can_be_ordered:
                issues.append(f"• {item.display_name} is no longer available, so I took it out of your order.")
            elif line.quantity > item.stock_quantity:
                issues.append(f"• {item.display_name}: only {item.stock_quantity} left, so I took it out of your order.")
            else:
                quantities[item.item_id] = line.quantity

    for line in extracted.lines:
        words = line.customer_words
        if line.status is ExtractedLineStatus.MATCHED and line.item_id in by_id:
            issue = _change_quantity(quantities, by_id[line.item_id], line.action, line.quantity, words)
            if issue:
                issues.append(issue)
        elif line.status is ExtractedLineStatus.AMBIGUOUS and line.action is OrderAction.SET:
            # A change to "the biryani": only the options already in the order can be meant.
            in_order = [by_id[i] for i in line.option_ids if i in quantities]
            if len(in_order) == 1:
                issue = _change_quantity(quantities, in_order[0], line.action, line.quantity, words)
                if issue:
                    issues.append(issue)
            elif in_order:
                issues.append(f'• "{words}": which one? {", ".join(item.display_name for item in in_order)}')
                open_question = True
            else:
                issues.append(f'• "{words}": that is not in your order.')
        elif line.status is ExtractedLineStatus.AMBIGUOUS:
            options = [by_id[i] for i in line.option_ids if i in by_id and by_id[i].can_be_ordered]
            if len(options) > 1:
                choices = ", ".join(f"{option.display_name} {format_price(option.price)}" for option in options)
                issues.append(f'• "{words}": which one? {choices}')
                open_question = True
            elif options:
                only = options[0]
                issues.append(f'• "{words}": only {only.display_name} is available, at {format_price(only.price)}.')
            else:
                issues.append(f'• "{words}": not available right now.')
        elif line.status is ExtractedLineStatus.NOT_ON_MENU:
            issues.append(f'• "{words}": not on our menu.')
        else:
            issues.append(f'• "{words}": I could not tell which item you mean.')

    new_cart = [CartLine(item_id=item_id, quantity=quantity) for item_id, quantity in quantities.items()]
    return CartUpdate(cart=new_cart, issues=issues, open_question=open_question)


def _change_quantity(
    quantities: dict[str, int], item: MenuItem, action: OrderAction, quantity: int, words: str
) -> str | None:
    """Apply one change to the quantities in place. Returns a note when the change cannot be made."""
    current = quantities.get(item.item_id, 0)
    new = current + quantity if action is OrderAction.ADD else quantity
    if new == 0:
        if not current:
            return f'• "{words}": {item.display_name} is not in your order.'
        del quantities[item.item_id]
        return None
    if new < current:
        # Less of something already in the order is always possible.
        quantities[item.item_id] = new
        return None
    if not item.available:
        return f'• "{words}": {item.display_name} is not available right now.'
    if item.stock_quantity <= 0:
        return f'• "{words}": {item.display_name} is sold out.'
    if new > item.stock_quantity:
        return f"• {item.display_name}: only {item.stock_quantity} left."
    quantities[item.item_id] = new
    return None


def cart_order(cart: list[CartLine], menu: list[MenuItem]) -> Order:
    """The cart as an order priced from the menu. The cart must already be checked by apply_changes."""
    by_id = {item.item_id: item for item in menu}
    return Order(lines=tuple(OrderLine(item=by_id[line.item_id], quantity=line.quantity) for line in cart))


def order_reply_text(order: Order, issues: list[str], open_question: bool) -> str:
    """Notes on anything that could not be done, then the whole order with a total, then what to do next."""
    parts = [*issues, ""] if issues else []
    if order.lines:
        parts += [format_order_summary(order), "", CHOOSE_THEN_CONFIRM_PROMPT if open_question else CONFIRM_PROMPT]
    else:
        parts.append(CHOOSE_PROMPT if open_question else WHAT_TO_ORDER_PROMPT)
    return "\n".join(parts)


def format_order_summary(order: Order) -> str:
    return "\n".join([SUMMARY_INTRO, *_priced_lines(order)])


def _priced_lines(order: Order) -> list[str]:
    """Each line with its price, then the total."""
    lines = [f"• {line.quantity} x {line.item.display_name}: {format_price(line.total)}" for line in order.lines]
    return [*lines, f"*Total: {format_price(order.total)}*"]


def order_one_line(order: Order) -> str:
    """The order on one line, for logs and handoff notes."""
    items = ", ".join(f"{line.quantity} x {line.item.display_name}" for line in order.lines)
    return f"{items}, total {format_price(order.total)}"


def quote_for(order: Order) -> list[QuotedLine]:
    """The order as it is being read back, at the prices quoted, so a YES places exactly this."""
    return [QuotedLine(item_id=line.item.item_id, quantity=line.quantity, unit_price=line.item.price) for line in order.lines]


def quote_matches_cart(quote: Sequence[QuotedLine], cart: Sequence[CartLine]) -> bool:
    """True if the quote holds exactly the cart's items and quantities."""
    return bool(quote) and sorted((line.item_id, line.quantity) for line in quote) == sorted(
        (line.item_id, line.quantity) for line in cart
    )


def price_change_notes(quote: Sequence[QuotedLine], cart: Sequence[CartLine], menu: list[MenuItem]) -> list[str]:
    """A note for each item still in the cart whose price is no longer the one quoted."""
    by_id = {item.item_id: item for item in menu}
    quoted = {line.item_id: line.unit_price for line in quote}
    notes = []
    for line in cart:
        item = by_id.get(line.item_id)
        if item is not None and line.item_id in quoted and item.price != quoted[line.item_id]:
            notes.append(
                f"• {item.display_name} is now {format_price(item.price)} (it was {format_price(quoted[line.item_id])})."
            )
    return notes


def quote_one_line(quote: Sequence[QuotedLine]) -> str:
    """A quote on one line, for handoff notes when the order could not be placed."""
    items = ", ".join(f"{line.quantity} x {line.item_id}" for line in quote)
    total = sum((line.unit_price * line.quantity for line in quote), Decimal(0))
    return f"{items}, total {format_price(total)}"


def confirmed_order_text(placed: PlacedOrder) -> str:
    """The reply once an order is placed: its number, then the whole order with its total."""
    return "\n".join([CONFIRMED_INTRO, f"Order number: *{placed.order_id}*", "", *_priced_lines(placed.order)])
