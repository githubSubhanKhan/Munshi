"""Menu text for customers, built straight from the menu data with no language model involved.

Used for the full menu, and as the fallback when a model written answer cannot be used, so the
prices a customer reads here are always exactly the ones in the menu.
"""

from app.models.menu import MenuItem, format_price

UNCATEGORISED = "Other"


def format_full_menu(items: list[MenuItem]) -> str:
    """The whole menu in WhatsApp formatting, grouped by category, with a dish's variants on one line.

    Items the restaurant switched off are left out. Sold out items are kept and marked, so the
    customer sees the dish exists. Returns an empty string when nothing is left to show.
    """
    shown = [item for item in items if item.available]
    categories = list(dict.fromkeys(item.category or UNCATEGORISED for item in shown))
    sections = []
    for category in categories:
        dishes: dict[str, list[MenuItem]] = {}
        for item in shown:
            if (item.category or UNCATEGORISED) == category:
                dishes.setdefault(item.name, []).append(item)
        lines = [f"*{category}*"]
        lines += [f"• {name}: " + ", ".join(_variant_text(item) for item in variants) for name, variants in dishes.items()]
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def format_item_lines(items: list[MenuItem]) -> str:
    """One line per item with its price and whether it can be ordered."""
    return "\n".join(f"• {item.display_name}: {format_price(item.price)}, {availability(item)}" for item in items)


def availability(item: MenuItem) -> str:
    if not item.available:
        return "not available right now"
    if item.stock_quantity <= 0:
        return "sold out"
    return "available"


def _variant_text(item: MenuItem) -> str:
    text = f"{item.variant} {format_price(item.price)}" if item.variant else format_price(item.price)
    return text if item.stock_quantity > 0 else f"{text} (sold out)"
