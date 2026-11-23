"""Fill the development Google Sheet with a sample menu, in the layout app/sheets reads.

Development only. It talks to gspread directly because it sets up the sample sheet itself
(headers, checkboxes, number format); the app reads the menu only through app/sheets.

Run from the project root:
    python -m scripts.seed_sample_menu              (refuses if the menu tab already has data)
    python -m scripts.seed_sample_menu --overwrite  (replaces whatever is in the menu tab)
"""

import argparse
import sys

import gspread
from gspread.utils import ValueInputOption

from app.config import get_settings
from app.sheets.google_source import SCOPES
from app.sheets.menu_rows import COLUMNS

# One row per sellable variant: item_id, name, variant, category, price, stock_quantity, available.
SAMPLE_MENU = [
    ("BIR-CHK-H", "Chicken Biryani", "Half", "Rice", 450, 20, True),
    ("BIR-CHK-F", "Chicken Biryani", "Full", "Rice", 850, 15, True),
    ("BIR-BEEF-H", "Beef Biryani", "Half", "Rice", 500, 10, True),
    ("BIR-BEEF-F", "Beef Biryani", "Full", "Rice", 950, 8, True),
    ("PUL-CHK", "Chicken Pulao", "", "Rice", 700, 12, True),
    ("KAR-CHK-H", "Chicken Karahi", "Half", "Karahi", 1100, 10, True),
    ("KAR-CHK-F", "Chicken Karahi", "Full", "Karahi", 2000, 6, True),
    ("KAR-MUT-H", "Mutton Karahi", "Half", "Karahi", 1900, 0, True),
    ("KAR-MUT-F", "Mutton Karahi", "Full", "Karahi", 3600, 4, True),
    ("BBQ-TIKKA", "Chicken Tikka", "", "BBQ", 450, 25, True),
    ("BBQ-SEEKH", "Seekh Kabab", "4 pieces", "BBQ", 600, 18, True),
    ("BBQ-MALAI", "Malai Boti", "", "BBQ", 750, 12, False),
    ("BRD-NAAN", "Naan", "Plain", "Bread", 40, 100, True),
    ("BRD-NAAN-G", "Naan", "Garlic", "Bread", 80, 50, True),
    ("BRD-ROTI", "Roti", "", "Bread", 25, 100, True),
    ("SID-RAITA", "Raita", "", "Sides", 80, 40, True),
    ("SID-SALAD", "Salad", "", "Sides", 100, 30, True),
    ("SID-FRIES-R", "Fries", "Regular", "Sides", 250, 30, True),
    ("SID-FRIES-L", "Fries", "Large", "Sides", 350, 20, True),
    ("DRK-COLD-R", "Cold Drink", "Regular", "Drinks", 100, 60, True),
    ("DRK-COLD-L", "Cold Drink", "1.5 litre", "Drinks", 250, 25, True),
    ("DRK-LASSI-S", "Lassi", "Sweet", "Drinks", 200, 20, True),
    ("DRK-LASSI-N", "Lassi", "Salted", "Drinks", 200, 20, True),
    ("DST-KHEER", "Kheer", "", "Desserts", 250, 15, True),
    ("DST-GULAB", "Gulab Jamun", "2 pieces", "Desserts", 200, 0, False),
]


def get_or_create_menu_tab(spreadsheet: gspread.Spreadsheet, tab_name: str) -> gspread.Worksheet:
    try:
        return spreadsheet.worksheet(tab_name)
    except gspread.exceptions.WorksheetNotFound:
        pass
    worksheets = spreadsheet.worksheets()
    # A brand new spreadsheet has a single empty "Sheet1". Reuse it rather than leave it lying around.
    if len(worksheets) == 1 and not any(any(cell for cell in row) for row in worksheets[0].get_all_values()):
        worksheets[0].update_title(tab_name)
        return worksheets[0]
    return spreadsheet.add_worksheet(tab_name, rows=200, cols=len(COLUMNS))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--overwrite", action="store_true", help="replace existing data in the menu tab")
    args = parser.parse_args()

    settings = get_settings()
    if not settings.google_sheet_id:
        print("GOOGLE_SHEET_ID is not set in .env", file=sys.stderr)
        return 1
    client = gspread.service_account(filename=settings.google_sheets_credentials_path, scopes=SCOPES)
    spreadsheet = client.open_by_key(settings.google_sheet_id)
    worksheet = get_or_create_menu_tab(spreadsheet, settings.google_sheets_menu_tab)

    if any(any(cell for cell in row) for row in worksheet.get_all_values()):
        if not args.overwrite:
            print(
                f"The {worksheet.title!r} tab already has data, so nothing was changed. "
                "Run again with --overwrite to replace it.",
                file=sys.stderr,
            )
            return 1
        worksheet.clear()

    rows = [list(COLUMNS)] + [list(row) for row in SAMPLE_MENU]
    worksheet.update(values=rows, range_name="A1", value_input_option=ValueInputOption.user_entered)
    last_row = len(rows)
    worksheet.format("A1:G1", {"textFormat": {"bold": True}})
    worksheet.format(f"E2:E{last_row}", {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}})
    worksheet.freeze(rows=1)
    # Checkboxes in the available column, so staff switch an item on or off with one click.
    available_column = COLUMNS.index("available")
    spreadsheet.batch_update(
        {
            "requests": [
                {
                    "setDataValidation": {
                        "range": {
                            "sheetId": worksheet.id,
                            "startRowIndex": 1,
                            "endRowIndex": last_row,
                            "startColumnIndex": available_column,
                            "endColumnIndex": available_column + 1,
                        },
                        "rule": {"condition": {"type": "BOOLEAN"}, "strict": True},
                    }
                }
            ]
        }
    )
    print(f"Wrote {len(SAMPLE_MENU)} menu rows to the {worksheet.title!r} tab of {spreadsheet.title!r}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
