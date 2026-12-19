"""Reads and writes the restaurant's Google Sheet through gspread: the menu tab and the orders tab.

The only module that talks to Google. Swapping the data store (PostgreSQL after version 1)
means replacing this file and keeping the rest of app/sheets.
"""

import json
import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any

import google.auth.exceptions
import gspread
import requests
from gspread.utils import InsertDataOption, ValueInputOption, ValueRenderOption, a1_to_rowcol, rowcol_to_a1

from app.config import get_settings
from app.sheets.errors import MenuError, OrderError, SheetsError
from app.sheets.menu_rows import column_key
from app.sheets.order_rows import ORDER_COLUMNS

logger = logging.getLogger(__name__)

# Spreadsheets shared with the service account, and nothing else in the Google account's Drive.
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
REQUEST_TIMEOUT_SECONDS = 15.0
# Rows in the orders tab when the app creates it. Google adds more as orders are added.
NEW_ORDERS_TAB_ROWS = 1000


class GoogleSheetsStore:
    """The menu tab and the orders tab of one Google Sheet, through one connection to Google.

    Every write goes in as RAW, so text is stored exactly as given: a customer name starting with
    "=" stays text and never becomes a formula. Methods are blocking network calls: run them in a
    worker thread from async code.
    """

    def __init__(
        self,
        credentials_path: str,
        sheet_id: str,
        menu_tab: str,
        orders_tab: str = "Orders",
        orders_header: Sequence[str] = ORDER_COLUMNS,
    ) -> None:
        self._credentials_path = Path(credentials_path)
        self._sheet_id = sheet_id
        self._menu_tab = menu_tab
        self._orders_tab = orders_tab
        self._orders_header = list(orders_header)
        self._spreadsheet: gspread.Spreadsheet | None = None
        self._worksheets: dict[str, gspread.Worksheet] = {}

    def fetch_rows(self) -> list[list[Any]]:
        """Every cell of the menu tab, row by row, as raw values (numbers as numbers, checkboxes as booleans)."""
        try:
            return self._fetch_rows_once()
        except MenuError as exc:
            cause = exc.__cause__
            # A timeout already made the customer wait 15 seconds, so it is not tried again.
            if not isinstance(cause, requests.ConnectionError) or isinstance(cause, requests.Timeout):
                raise
            # The connection kept open since the last read can be closed while the server is idle, by
            # Google or by the network in between, and the next read then fails with "Connection reset
            # by peer". The failed read already dropped the old connection, so one more try uses a new one.
            logger.warning("Menu read failed on a dropped connection, retrying once: %r", cause)
        return self._fetch_rows_once()

    def _fetch_rows_once(self) -> list[list[Any]]:
        with self._google_errors(MenuError, "read the menu from Google Sheets"):
            return self._menu_worksheet().get_all_values(value_render_option=ValueRenderOption.unformatted)

    def write_menu_cells(self, values: Mapping[tuple[int, int], Any]) -> None:
        """Set cells of the menu tab, all in one request. Keys are (row, column), both counted from 1.

        Not retried: writes come straight after a fresh read of the menu, which already replaced a
        connection dropped while idle.
        """
        with self._google_errors(OrderError, "update the stock in Google Sheets"):
            self._menu_worksheet().batch_update(
                [{"range": rowcol_to_a1(row, column), "values": [[value]]} for (row, column), value in values.items()],
                value_input_option=ValueInputOption.raw,
            )

    def append_order_row(self, values: Sequence[Any]) -> int:
        """Add a row below the last one in the orders tab and return its row number.

        Never retried, since a retry after a request that did reach Google would record the order twice.
        """
        with self._google_errors(OrderError, "record the order in Google Sheets"):
            response = self._orders_worksheet().append_row(
                list(values),
                value_input_option=ValueInputOption.raw,
                # New rows are inserted, so nothing below the orders can ever be written over.
                insert_data_option=InsertDataOption.insert_rows,
                table_range="A1",
            )
            return _first_row(response["updates"]["updatedRange"])

    def write_order_cell(self, row: int, column: int, value: Any) -> None:
        """Set one cell of the orders tab. Row and column are counted from 1."""
        with self._google_errors(OrderError, "update the order in Google Sheets"):
            self._orders_worksheet().update(
                values=[[value]], range_name=rowcol_to_a1(row, column), value_input_option=ValueInputOption.raw
            )

    @contextmanager
    def _google_errors(self, error: type[SheetsError], action: str) -> Iterator[None]:
        """Turn whatever gspread, Google's sign in, or the network raised into error, saying what to fix."""
        try:
            yield
        except SheetsError:
            raise
        except gspread.exceptions.SpreadsheetNotFound:
            raise error(
                f"No Google Sheet found with GOOGLE_SHEET_ID={self._sheet_id!r}. Copy the ID again from the "
                "sheet's URL, the part between /d/ and /edit."
            ) from None
        except PermissionError:
            raise error(
                f"Google refused access to the sheet. Share it with {self._service_account_email()} as Editor."
            ) from None
        except gspread.exceptions.WorksheetNotFound:
            raise error(
                f"The Google Sheet has no tab named {self._menu_tab!r}. Rename the menu tab, or set "
                "GOOGLE_SHEETS_MENU_TAB in .env to its name."
            ) from None
        except gspread.exceptions.APIError as exc:
            self._forget_connection()
            status = exc.response.status_code
            if status == 429:
                raise error(
                    "Google Sheets rate limit reached (429). A longer MENU_CACHE_SECONDS reads the sheet less often."
                ) from exc
            if status == 403:
                raise error(
                    f"Google refused to change the sheet (403). Share it with {self._service_account_email()} "
                    f"as Editor, not Viewer: {exc}"
                ) from exc
            raise error(f"Google Sheets API error {status}: {exc}") from exc
        except (gspread.exceptions.GSpreadException, google.auth.exceptions.GoogleAuthError, requests.RequestException) as exc:
            self._forget_connection()
            raise error(f"Could not {action}: {exc!r}") from exc

    def _forget_connection(self) -> None:
        """After a failure, the next call signs in and opens the sheet again, on a new connection."""
        self._spreadsheet = None
        self._worksheets = {}

    def _menu_worksheet(self) -> gspread.Worksheet:
        worksheet = self._worksheets.get(self._menu_tab)
        if worksheet is None:
            worksheet = self._get_spreadsheet().worksheet(self._menu_tab)
            self._worksheets[self._menu_tab] = worksheet
        return worksheet

    def _orders_worksheet(self) -> gspread.Worksheet:
        """The orders tab, created with its header row if the sheet does not have it yet."""
        worksheet = self._worksheets.get(self._orders_tab)
        if worksheet is None:
            spreadsheet = self._get_spreadsheet()
            try:
                worksheet = spreadsheet.worksheet(self._orders_tab)
            except gspread.exceptions.WorksheetNotFound:
                worksheet = spreadsheet.add_worksheet(self._orders_tab, rows=NEW_ORDERS_TAB_ROWS, cols=len(self._orders_header))
                logger.info("Created the %r tab for orders", self._orders_tab)
            self._check_orders_header(worksheet)
            self._worksheets[self._orders_tab] = worksheet
        return worksheet

    def _check_orders_header(self, worksheet: gspread.Worksheet) -> None:
        """Orders are written by column position, so the header must be the expected one.

        An empty first row gets the header. Extra columns after it are fine, so staff can add their own.
        """
        found = worksheet.row_values(1)
        if not any(str(cell or "").strip() for cell in found):
            last_cell = rowcol_to_a1(1, len(self._orders_header))
            worksheet.update(values=[self._orders_header], range_name=f"A1:{last_cell}", value_input_option=ValueInputOption.raw)
            worksheet.format(f"A1:{last_cell}", {"textFormat": {"bold": True}})
            worksheet.freeze(rows=1)
            return
        expected = [column_key(name) for name in self._orders_header]
        if [column_key(cell or "") for cell in found[: len(expected)]] != expected:
            raise OrderError(
                f"The first row of the {self._orders_tab!r} tab must start with the headers "
                f"{', '.join(self._orders_header)}, but it holds {', '.join(str(cell) for cell in found)}. Fix the "
                "headers, or set GOOGLE_SHEETS_ORDERS_TAB in .env to a tab that does not exist yet and the app creates it."
            )

    def _get_spreadsheet(self) -> gspread.Spreadsheet:
        """Opening costs an extra API call, so the sheet is opened once and reused."""
        if self._spreadsheet is None:
            self._spreadsheet = self._open_spreadsheet()
        return self._spreadsheet

    def _open_spreadsheet(self) -> gspread.Spreadsheet:
        if not self._sheet_id:
            raise MenuError("GOOGLE_SHEET_ID is not set in .env")
        if not self._credentials_path.is_file():
            raise MenuError(
                f"Google service account key not found at {self._credentials_path}. "
                "Set GOOGLE_SHEETS_CREDENTIALS_PATH in .env."
            )
        try:
            client = gspread.service_account(filename=self._credentials_path, scopes=SCOPES)
        except (ValueError, KeyError) as exc:
            raise MenuError(f"{self._credentials_path} is not a valid service account key file: {exc}") from exc
        client.set_timeout(REQUEST_TIMEOUT_SECONDS)
        return client.open_by_key(self._sheet_id)

    def _service_account_email(self) -> str:
        try:
            return json.loads(self._credentials_path.read_text(encoding="utf-8"))["client_email"]
        except (OSError, ValueError, KeyError, TypeError):
            return f"the client_email in {self._credentials_path}"


def _first_row(updated_range: str) -> int:
    """The first row of a range as Google reports it, such as 'Orders'!A5:H5 for row 5."""
    cells = updated_range.rsplit("!", 1)[-1]
    row, _ = a1_to_rowcol(cells.split(":")[0].replace("$", ""))
    return row


@lru_cache
def get_google_sheets_store() -> GoogleSheetsStore:
    """The one store the app uses, so the menu and orders share a connection to Google."""
    settings = get_settings()
    return GoogleSheetsStore(
        settings.google_sheets_credentials_path,
        settings.google_sheet_id,
        settings.google_sheets_menu_tab,
        settings.google_sheets_orders_tab,
    )
