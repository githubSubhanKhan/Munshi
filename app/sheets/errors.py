"""Errors raised by app/sheets. Callers see these, never the storage library's own exceptions."""


class SheetsError(Exception):
    """The data store could not be read or changed. The message says what to fix."""


class MenuError(SheetsError):
    """The menu could not be read, or its layout is wrong. The message says what to fix."""


class OrderError(SheetsError):
    """An order could not be recorded, or the stock could not be changed. The message says what went wrong."""
