"""Reads the menu tab from Google Sheets through gspread.

The only module that talks to Google. Swapping the data store (PostgreSQL after version 1)
means replacing this file and keeping the rest of app/sheets.
"""

import json
import logging
from pathlib import Path
from typing import Any

import google.auth.exceptions
import gspread
import requests
from gspread.utils import ValueRenderOption

from app.sheets.errors import MenuError

logger = logging.getLogger(__name__)

# Spreadsheets shared with the service account, and nothing else in the Google account's Drive.
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
REQUEST_TIMEOUT_SECONDS = 15.0


class GoogleSheetsMenuSource:
    def __init__(self, credentials_path: str, sheet_id: str, tab_name: str) -> None:
        self._credentials_path = Path(credentials_path)
        self._sheet_id = sheet_id
        self._tab_name = tab_name
        self._worksheet: gspread.Worksheet | None = None

    def fetch_rows(self) -> list[list[Any]]:
        """Every cell of the menu tab, row by row, as raw values (numbers as numbers, checkboxes as booleans).

        Blocking network call: run it in a worker thread from async code.
        """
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
        try:
            worksheet = self._get_worksheet()
            return worksheet.get_all_values(value_render_option=ValueRenderOption.unformatted)
        except MenuError:
            raise
        except gspread.exceptions.SpreadsheetNotFound:
            raise MenuError(
                f"No Google Sheet found with GOOGLE_SHEET_ID={self._sheet_id!r}. Copy the ID again from the "
                "sheet's URL, the part between /d/ and /edit."
            ) from None
        except PermissionError:
            raise MenuError(
                f"Google refused access to the sheet. Share it with {self._service_account_email()} as Editor."
            ) from None
        except gspread.exceptions.WorksheetNotFound:
            raise MenuError(
                f"The Google Sheet has no tab named {self._tab_name!r}. Rename the menu tab, or set "
                "GOOGLE_SHEETS_MENU_TAB in .env to its name."
            ) from None
        except gspread.exceptions.APIError as exc:
            self._worksheet = None
            if exc.response.status_code == 429:
                raise MenuError(
                    "Google Sheets rate limit reached (429). A longer MENU_CACHE_SECONDS reads the sheet less often."
                ) from exc
            raise MenuError(f"Google Sheets API error {exc.response.status_code}: {exc}") from exc
        except (gspread.exceptions.GSpreadException, google.auth.exceptions.GoogleAuthError, requests.RequestException) as exc:
            self._worksheet = None
            raise MenuError(f"Could not read the menu from Google Sheets: {exc!r}") from exc

    def _get_worksheet(self) -> gspread.Worksheet:
        """Open the menu tab once and reuse it, since opening costs an extra API call."""
        if self._worksheet is None:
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
                raise MenuError(
                    f"{self._credentials_path} is not a valid service account key file: {exc}"
                ) from exc
            client.set_timeout(REQUEST_TIMEOUT_SECONDS)
            self._worksheet = client.open_by_key(self._sheet_id).worksheet(self._tab_name)
        return self._worksheet

    def _service_account_email(self) -> str:
        try:
            return json.loads(self._credentials_path.read_text(encoding="utf-8"))["client_email"]
        except (OSError, ValueError, KeyError, TypeError):
            return f"the client_email in {self._credentials_path}"
