from app.agent.menu_text import availability, format_full_menu, format_item_lines
from tests.menu_samples import BIRYANI_HALF, KARAHI_MUTTON_HALF, MALAI_BOTI, MENU, item


def test_full_menu_groups_categories_in_sheet_order_and_variants_on_one_line():
    text = format_full_menu(MENU)
    assert text == (
        "*Rice*\n"
        "• Chicken Biryani: Half Rs 450, Full Rs 850\n"
        "• Chicken Pulao: Rs 700\n"
        "\n"
        "*Karahi*\n"
        "• Mutton Karahi: Half Rs 1,900 (sold out), Full Rs 3,600\n"
        "\n"
        "*BBQ*\n"
        "• Chicken Tikka: Rs 450\n"
        "\n"
        "*Sides*\n"
        "• Raita: Rs 80"
    )


def test_full_menu_leaves_out_switched_off_items():
    assert "Malai Boti" not in format_full_menu(MENU)


def test_category_with_only_switched_off_items_is_left_out():
    text = format_full_menu([BIRYANI_HALF, MALAI_BOTI])
    assert "BBQ" not in text


def test_item_without_category_goes_under_other():
    text = format_full_menu([item("X-1", "Special", None, "", "300")])
    assert text == "*Other*\n• Special: Rs 300"


def test_sold_out_single_item_is_marked():
    text = format_full_menu([item("DST-KHEER", "Kheer", None, "Desserts", "250", stock=0)])
    assert "• Kheer: Rs 250 (sold out)" in text


def test_full_menu_is_empty_when_everything_is_switched_off():
    assert format_full_menu([MALAI_BOTI]) == ""
    assert format_full_menu([]) == ""


def test_item_lines_show_price_and_availability():
    assert format_item_lines([BIRYANI_HALF, KARAHI_MUTTON_HALF, MALAI_BOTI]) == (
        "• Chicken Biryani (Half): Rs 450, available\n"
        "• Mutton Karahi (Half): Rs 1,900, sold out\n"
        "• Malai Boti: Rs 750, not available right now"
    )


def test_availability_treats_switched_off_as_unavailable_whatever_the_stock():
    assert availability(MALAI_BOTI) == "not available right now"
