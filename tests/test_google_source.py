"""The Google Sheets store: setup mistakes produce an error that says what to fix, and writes go to the
right cells as RAW values.

No network: gspread's step that opens the sheet is replaced with one that returns fake tabs, or
raises what gspread raises.
"""

import json

import gspread
import pytest
import requests

from app.sheets import google_source
from app.sheets.errors import MenuError, OrderError
from app.sheets.google_source import GoogleSheetsStore, _first_row
from app.sheets.order_rows import ORDER_COLUMNS

SERVICE_ACCOUNT_EMAIL = "munshi-sheets@example-project.iam.gserviceaccount.com"
ORDER_VALUES = ["261219-K4QX", "2026-12-19 14:05:33 PKT", "+923001234567", "", "1 x Raita", "1 x SID-RAITA", 80, "pending"]


@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / "service_account.json"
    path.write_text(json.dumps({"type": "service_account", "client_email": SERVICE_ACCOUNT_EMAIL}), encoding="utf-8")
    return path


def api_error(status: int, message: str = "error") -> gspread.exceptions.APIError:
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps({"error": {"code": status, "message": message, "status": "ERROR"}}).encode()
    return gspread.exceptions.APIError(response)


class FakeWorksheet:
    """A tab. Records every write, and raises error from any call once error is set."""

    def __init__(self, rows=None, error: Exception | None = None) -> None:
        self.rows = [["item_id"], ["BIR-CHK-H"]] if rows is None else rows
        self.error = error
        self.calls: list[tuple] = []

    def _record(self, *call):
        if self.error:
            raise self.error
        self.calls.append(call)

    def get_all_values(self, value_render_option=None):
        self._record("get_all_values")
        return self.rows

    def row_values(self, row):
        self._record("row_values", row)
        return list(self.rows[row - 1]) if len(self.rows) >= row else []

    def batch_update(self, data, **kwargs):
        self._record("batch_update", data, kwargs)

    def update(self, values=None, range_name=None, **kwargs):
        self._record("update", values, range_name, kwargs)
        if range_name.startswith("A1:"):
            self.rows[:1] = [values[0]]

    def append_row(self, values, **kwargs):
        self._record("append_row", values, kwargs)
        self.rows.append(values)
        row = len(self.rows)
        return {"updates": {"updatedRange": f"'Orders'!A{row}:H{row}"}}

    def format(self, ranges, cell_format):
        self._record("format", ranges, cell_format)

    def freeze(self, rows=None, cols=None):
        self._record("freeze", rows)


class FakeSpreadsheet:
    def __init__(self, **tabs: FakeWorksheet) -> None:
        self.tabs = tabs
        self.added: list[tuple] = []

    def worksheet(self, name):
        if name not in self.tabs:
            raise gspread.exceptions.WorksheetNotFound(name)
        return self.tabs[name]

    def add_worksheet(self, title, rows, cols):
        self.added.append((title, rows, cols))
        self.tabs[title] = FakeWorksheet(rows=[])
        return self.tabs[title]


def store_opening(monkeypatch, key_file, *spreadsheets):
    """A store whose successive attempts to open the sheet return these spreadsheets in turn, or raise
    the exception given in their place."""
    opened = []
    remaining = list(spreadsheets)

    def open_next(self):
        opened.append(remaining.pop(0))
        if isinstance(opened[-1], Exception):
            raise opened[-1]
        return opened[-1]

    monkeypatch.setattr(GoogleSheetsStore, "_open_spreadsheet", open_next)
    return GoogleSheetsStore(str(key_file), "SHEET_ID", "Menu", "Orders"), opened


def store_that_raises(monkeypatch, key_file, exc: Exception) -> GoogleSheetsStore:
    """Opening the sheet raises exc every time, including the one retry a dropped connection gets."""
    store, _ = store_opening(monkeypatch, key_file, exc, exc)
    return store


# Setup mistakes


def test_missing_sheet_id_is_reported(key_file):
    with pytest.raises(MenuError, match="GOOGLE_SHEET_ID is not set"):
        GoogleSheetsStore(str(key_file), "", "Menu").fetch_rows()


def test_missing_key_file_is_reported(tmp_path):
    with pytest.raises(MenuError, match="key not found"):
        GoogleSheetsStore(str(tmp_path / "nope.json"), "SHEET_ID", "Menu").fetch_rows()


def test_invalid_key_file_is_reported(key_file):
    # Has client_email but no private key, so Google's library refuses it.
    with pytest.raises(MenuError, match="not a valid service account key"):
        GoogleSheetsStore(str(key_file), "SHEET_ID", "Menu").fetch_rows()


def test_sheet_not_shared_names_the_email_to_share_with(monkeypatch, key_file):
    store = store_that_raises(monkeypatch, key_file, PermissionError())
    with pytest.raises(MenuError, match=SERVICE_ACCOUNT_EMAIL):
        store.fetch_rows()


def test_wrong_sheet_id_is_reported(monkeypatch, key_file):
    store = store_that_raises(monkeypatch, key_file, gspread.exceptions.SpreadsheetNotFound("not found"))
    with pytest.raises(MenuError, match="No Google Sheet found"):
        store.fetch_rows()


def test_missing_menu_tab_names_the_setting(monkeypatch, key_file):
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet())
    with pytest.raises(MenuError, match="GOOGLE_SHEETS_MENU_TAB"):
        store.fetch_rows()


def test_rate_limit_is_reported(monkeypatch, key_file):
    store = store_that_raises(monkeypatch, key_file, api_error(429, "Quota exceeded"))
    with pytest.raises(MenuError, match="rate limit"):
        store.fetch_rows()


def test_other_api_errors_include_google_message(monkeypatch, key_file):
    store = store_that_raises(monkeypatch, key_file, api_error(500, "Internal error encountered"))
    with pytest.raises(MenuError, match="Internal error encountered"):
        store.fetch_rows()


def test_network_failure_is_reported(monkeypatch, key_file):
    store = store_that_raises(monkeypatch, key_file, requests.ConnectionError("no route to host"))
    with pytest.raises(MenuError, match="Could not read the menu"):
        store.fetch_rows()


def test_scope_is_limited_to_spreadsheets():
    assert google_source.SCOPES == ["https://www.googleapis.com/auth/spreadsheets"]


# Reading the menu


def test_menu_is_read_from_the_menu_tab(monkeypatch, key_file):
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet(Menu=FakeWorksheet()))
    assert store.fetch_rows() == [["item_id"], ["BIR-CHK-H"]]


def test_sheet_is_opened_once_and_reused(monkeypatch, key_file):
    store, opened = store_opening(monkeypatch, key_file, FakeSpreadsheet(Menu=FakeWorksheet()))
    store.fetch_rows()
    store.fetch_rows()
    assert len(opened) == 1


def test_dropped_connection_is_retried_once_on_a_new_connection(monkeypatch, key_file, caplog):
    dropped = requests.ConnectionError("Connection aborted. ConnectionResetError(104, 'Connection reset by peer')")
    store, opened = store_opening(
        monkeypatch, key_file, FakeSpreadsheet(Menu=FakeWorksheet(error=dropped)), FakeSpreadsheet(Menu=FakeWorksheet())
    )
    with caplog.at_level("WARNING", logger="app.sheets.google_source"):
        assert store.fetch_rows() == [["item_id"], ["BIR-CHK-H"]]
    assert len(opened) == 2
    assert "retrying once" in caplog.text


def test_connection_that_drops_twice_is_reported(monkeypatch, key_file):
    dropped = requests.ConnectionError("Connection reset by peer")
    store, opened = store_opening(
        monkeypatch, key_file, FakeSpreadsheet(Menu=FakeWorksheet(error=dropped)), FakeSpreadsheet(Menu=FakeWorksheet(error=dropped))
    )
    with pytest.raises(MenuError, match="Connection reset by peer"):
        store.fetch_rows()
    assert len(opened) == 2


@pytest.mark.parametrize(
    "error",
    [api_error(429, "Quota exceeded"), requests.ReadTimeout("read timed out"), requests.ConnectTimeout("connect timed out")],
)
def test_other_failures_are_not_retried(monkeypatch, key_file, error):
    # A rate limit would only be hit again, and a timeout already made the customer wait 15 seconds.
    store, opened = store_opening(
        monkeypatch, key_file, FakeSpreadsheet(Menu=FakeWorksheet(error=error)), FakeSpreadsheet(Menu=FakeWorksheet())
    )
    with pytest.raises(MenuError):
        store.fetch_rows()
    assert len(opened) == 1


# Writing stock


def test_stock_is_written_to_the_given_cells_in_one_raw_request(monkeypatch, key_file):
    menu = FakeWorksheet()
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet(Menu=menu))
    store.write_menu_cells({(3, 6): 1, (12, 6): 39})
    [(name, data, options)] = menu.calls
    assert name == "batch_update"
    assert data == [{"range": "F3", "values": [[1]]}, {"range": "F12", "values": [[39]]}]
    assert options == {"value_input_option": "RAW"}


def test_sheet_shared_as_viewer_only_says_to_make_it_editor(monkeypatch, key_file):
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet(Menu=FakeWorksheet(error=api_error(403, "PERMISSION_DENIED"))))
    with pytest.raises(OrderError, match=f"Share it with {SERVICE_ACCOUNT_EMAIL} as Editor, not Viewer"):
        store.write_menu_cells({(3, 6): 1})


def test_failed_stock_write_is_an_order_error(monkeypatch, key_file):
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet(Menu=FakeWorksheet(error=requests.ReadTimeout("timed out"))))
    with pytest.raises(OrderError, match="Could not update the stock"):
        store.write_menu_cells({(3, 6): 1})


# Writing orders


def test_order_row_is_added_below_the_last_order_and_its_row_number_returned(monkeypatch, key_file):
    orders = FakeWorksheet(rows=[list(ORDER_COLUMNS), ["earlier order"]])
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet(Orders=orders))
    assert store.append_order_row(ORDER_VALUES) == 3
    [_, (name, values, options)] = orders.calls
    assert name == "append_row"
    assert values == ORDER_VALUES
    assert options == {"value_input_option": "RAW", "insert_data_option": "INSERT_ROWS", "table_range": "A1"}


def test_missing_orders_tab_is_created_with_its_headers(monkeypatch, key_file, caplog):
    spreadsheet = FakeSpreadsheet(Menu=FakeWorksheet())
    store, _ = store_opening(monkeypatch, key_file, spreadsheet)
    with caplog.at_level("INFO", logger="app.sheets.google_source"):
        assert store.append_order_row(ORDER_VALUES) == 2
    assert spreadsheet.added == [("Orders", 1000, len(ORDER_COLUMNS))]
    calls = spreadsheet.tabs["Orders"].calls
    assert ("update", [list(ORDER_COLUMNS)], "A1:H1", {"value_input_option": "RAW"}) in calls
    assert ("freeze", 1) in calls
    assert "Created the 'Orders' tab" in caplog.text


def test_empty_orders_tab_gets_its_headers(monkeypatch, key_file):
    orders = FakeWorksheet(rows=[])
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet(Orders=orders))
    store.append_order_row(ORDER_VALUES)
    assert ("update", [list(ORDER_COLUMNS)], "A1:H1", {"value_input_option": "RAW"}) in orders.calls


def test_orders_tab_with_other_headers_is_refused_before_anything_is_written(monkeypatch, key_file):
    orders = FakeWorksheet(rows=[["Order", "Customer", "Total"]])
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet(Orders=orders))
    with pytest.raises(OrderError, match="must start with the headers order_id, placed_at"):
        store.append_order_row(ORDER_VALUES)
    assert [call[0] for call in orders.calls] == ["row_values"]


def test_orders_tab_may_have_extra_columns_after_ours(monkeypatch, key_file):
    orders = FakeWorksheet(rows=[[*ORDER_COLUMNS, "delivered by"]])
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet(Orders=orders))
    assert store.append_order_row(ORDER_VALUES) == 2


def test_orders_tab_headers_are_matched_loosely(monkeypatch, key_file):
    orders = FakeWorksheet(rows=[["Order ID", "Placed At", "Customer Phone", "Customer Name", "Items", "Item IDs", "Total", "Status"]])
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet(Orders=orders))
    assert store.append_order_row(ORDER_VALUES) == 2


def test_failed_append_is_not_retried(monkeypatch, key_file):
    # A retry after a request that did reach Google would record the order twice.
    orders = FakeWorksheet(rows=[list(ORDER_COLUMNS)])
    store, opened = store_opening(monkeypatch, key_file, FakeSpreadsheet(Orders=orders), FakeSpreadsheet(Orders=FakeWorksheet()))

    def dropped(values, **kwargs):
        raise requests.ConnectionError("Connection reset by peer")

    orders.append_row = dropped
    with pytest.raises(OrderError, match="Could not record the order"):
        store.append_order_row(ORDER_VALUES)
    assert len(opened) == 1


def test_order_status_is_written_to_its_cell(monkeypatch, key_file):
    orders = FakeWorksheet(rows=[list(ORDER_COLUMNS)])
    store, _ = store_opening(monkeypatch, key_file, FakeSpreadsheet(Orders=orders))
    store.write_order_cell(5, 8, "confirmed")
    assert orders.calls[-1] == ("update", [["confirmed"]], "H5", {"value_input_option": "RAW"})


@pytest.mark.parametrize(
    ("updated_range", "row"),
    [("Orders!A5:H5", 5), ("'My Orders'!A12:H12", 12), ("Orders!$A$7:$H$7", 7), ("'Tab!Name'!A3:H3", 3)],
)
def test_row_number_is_read_from_the_range_google_reports(updated_range, row):
    assert _first_row(updated_range) == row
