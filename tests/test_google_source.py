"""Setup mistakes in the Google Sheets connection must produce a MenuError that says what to fix.

No network: gspread's opening step is replaced with one that raises what gspread raises.
"""

import json

import gspread
import pytest
import requests

from app.sheets import google_source
from app.sheets.errors import MenuError
from app.sheets.google_source import GoogleSheetsMenuSource

SERVICE_ACCOUNT_EMAIL = "munshi-sheets@example-project.iam.gserviceaccount.com"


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


def source_that_raises(monkeypatch, key_file, exc: Exception) -> GoogleSheetsMenuSource:
    def fail_to_open(self):
        raise exc

    monkeypatch.setattr(GoogleSheetsMenuSource, "_get_worksheet", fail_to_open)
    return GoogleSheetsMenuSource(str(key_file), "SHEET_ID", "Menu")


def test_missing_sheet_id_is_reported(key_file):
    with pytest.raises(MenuError, match="GOOGLE_SHEET_ID is not set"):
        GoogleSheetsMenuSource(str(key_file), "", "Menu").fetch_rows()


def test_missing_key_file_is_reported(tmp_path):
    with pytest.raises(MenuError, match="key not found"):
        GoogleSheetsMenuSource(str(tmp_path / "nope.json"), "SHEET_ID", "Menu").fetch_rows()


def test_invalid_key_file_is_reported(key_file):
    # Has client_email but no private key, so Google's library refuses it.
    with pytest.raises(MenuError, match="not a valid service account key"):
        GoogleSheetsMenuSource(str(key_file), "SHEET_ID", "Menu").fetch_rows()


def test_sheet_not_shared_names_the_email_to_share_with(monkeypatch, key_file):
    source = source_that_raises(monkeypatch, key_file, PermissionError())
    with pytest.raises(MenuError, match=SERVICE_ACCOUNT_EMAIL):
        source.fetch_rows()


def test_wrong_sheet_id_is_reported(monkeypatch, key_file):
    source = source_that_raises(monkeypatch, key_file, gspread.exceptions.SpreadsheetNotFound("not found"))
    with pytest.raises(MenuError, match="No Google Sheet found"):
        source.fetch_rows()


def test_missing_tab_names_the_setting(monkeypatch, key_file):
    source = source_that_raises(monkeypatch, key_file, gspread.exceptions.WorksheetNotFound("Menu"))
    with pytest.raises(MenuError, match="GOOGLE_SHEETS_MENU_TAB"):
        source.fetch_rows()


def test_rate_limit_is_reported(monkeypatch, key_file):
    source = source_that_raises(monkeypatch, key_file, api_error(429, "Quota exceeded"))
    with pytest.raises(MenuError, match="rate limit"):
        source.fetch_rows()


def test_other_api_errors_include_google_message(monkeypatch, key_file):
    source = source_that_raises(monkeypatch, key_file, api_error(500, "Internal error encountered"))
    with pytest.raises(MenuError, match="Internal error encountered"):
        source.fetch_rows()


def test_network_failure_is_reported(monkeypatch, key_file):
    source = source_that_raises(monkeypatch, key_file, requests.ConnectionError("no route to host"))
    with pytest.raises(MenuError, match="Could not read the menu"):
        source.fetch_rows()


class FakeWorksheet:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def get_all_values(self, value_render_option=None):
        if self.error:
            raise self.error
        return [["item_id"], ["BIR-CHK-H"]]


def source_with_worksheets(monkeypatch, key_file, *worksheets: FakeWorksheet):
    """A source whose successive attempts to open the menu tab return these worksheets in turn."""
    opened = []
    remaining = list(worksheets)

    def open_next(self):
        opened.append(remaining.pop(0))
        return opened[-1]

    monkeypatch.setattr(GoogleSheetsMenuSource, "_get_worksheet", open_next)
    return GoogleSheetsMenuSource(str(key_file), "SHEET_ID", "Menu"), opened


def test_dropped_connection_is_retried_once_on_a_new_connection(monkeypatch, key_file, caplog):
    dropped = requests.ConnectionError("Connection aborted. ConnectionResetError(104, 'Connection reset by peer')")
    source, opened = source_with_worksheets(monkeypatch, key_file, FakeWorksheet(dropped), FakeWorksheet())
    with caplog.at_level("WARNING", logger="app.sheets.google_source"):
        assert source.fetch_rows() == [["item_id"], ["BIR-CHK-H"]]
    assert len(opened) == 2
    assert "retrying once" in caplog.text


def test_connection_that_drops_twice_is_reported(monkeypatch, key_file):
    dropped = requests.ConnectionError("Connection reset by peer")
    source, opened = source_with_worksheets(monkeypatch, key_file, FakeWorksheet(dropped), FakeWorksheet(dropped))
    with pytest.raises(MenuError, match="Connection reset by peer"):
        source.fetch_rows()
    assert len(opened) == 2


@pytest.mark.parametrize(
    "error",
    [api_error(429, "Quota exceeded"), requests.ReadTimeout("read timed out"), requests.ConnectTimeout("connect timed out")],
)
def test_other_failures_are_not_retried(monkeypatch, key_file, error):
    # A rate limit would only be hit again, and a timeout already made the customer wait 15 seconds.
    source, opened = source_with_worksheets(monkeypatch, key_file, FakeWorksheet(error), FakeWorksheet())
    with pytest.raises(MenuError):
        source.fetch_rows()
    assert len(opened) == 1


def test_scope_is_limited_to_spreadsheets():
    assert google_source.SCOPES == ["https://www.googleapis.com/auth/spreadsheets"]
