"""A small menu for tests, with the same kinds of rows as the development sheet."""

from decimal import Decimal

from app.models.menu import MenuItem


def item(item_id, name, variant, category, price, stock=10, available=True) -> MenuItem:
    return MenuItem(
        item_id=item_id,
        name=name,
        variant=variant,
        category=category,
        price=Decimal(price),
        stock_quantity=stock,
        available=available,
    )


BIRYANI_HALF = item("BIR-CHK-H", "Chicken Biryani", "Half", "Rice", "450", stock=20)
BIRYANI_FULL = item("BIR-CHK-F", "Chicken Biryani", "Full", "Rice", "850", stock=15)
PULAO = item("PUL-CHK", "Chicken Pulao", None, "Rice", "700")
KARAHI_MUTTON_HALF = item("KAR-MUT-H", "Mutton Karahi", "Half", "Karahi", "1900", stock=0)
KARAHI_MUTTON_FULL = item("KAR-MUT-F", "Mutton Karahi", "Full", "Karahi", "3600", stock=4)
MALAI_BOTI = item("BBQ-MALAI", "Malai Boti", None, "BBQ", "750", stock=12, available=False)
TIKKA = item("BBQ-TIKKA", "Chicken Tikka", None, "BBQ", "450", stock=25)
RAITA = item("SID-RAITA", "Raita", None, "Sides", "80", stock=40)

MENU = [BIRYANI_HALF, BIRYANI_FULL, PULAO, KARAHI_MUTTON_HALF, KARAHI_MUTTON_FULL, MALAI_BOTI, TIKKA, RAITA]
