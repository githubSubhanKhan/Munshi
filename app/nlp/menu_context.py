"""The menu as the language model sees it, shared by every prompt that needs the menu."""

from app.models.menu import MenuItem, format_price

# Describes the rows for a system prompt, so every prompt explains them the same way.
MENU_ROWS_EXPLAINED = """\
Each row is: item_id | dish | variant | category | price | status.
A dish sold in several sizes or flavours has one row per variant, each with its own price.
Status is "available (N in stock)", "sold out", or "not being served right now"."""


def menu_rows_text(menu: list[MenuItem]) -> str:
    """One line per menu row, in the layout MENU_ROWS_EXPLAINED describes."""
    lines = ["item_id | dish | variant | category | price | status"]
    for item in menu:
        cells = (item.item_id, item.name, item.variant or "-", item.category or "-", format_price(item.price), _status(item))
        lines.append(" | ".join(cells))
    return "\n".join(lines)


def specials_text(menu: list[MenuItem]) -> str:
    """The dishes the restaurant marked as special, one per line, or "(none marked)"."""
    return "\n".join(f"{item.item_id} | {item.display_name}" for item in menu if item.special) or "(none marked)"


def descriptions_text(menu: list[MenuItem]) -> str:
    """The restaurant's note about each dish that has one, one per line, or "(none)"."""
    lines = [f"{item.item_id} | {item.display_name} | {item.description}" for item in menu if item.description]
    return "\n".join(lines) or "(none)"


def id_key(item_id: str) -> str:
    """An item_id normalised for matching. The model sometimes changes the case of an id or adds spaces."""
    return item_id.strip().casefold()


def _status(item: MenuItem) -> str:
    if not item.available:
        return "not being served right now"
    if item.stock_quantity <= 0:
        return "sold out"
    return f"available ({item.stock_quantity} in stock)"
