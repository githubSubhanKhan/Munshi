"""Errors raised by app/sheets. Callers see these, never the storage library's own exceptions."""


class MenuError(Exception):
    """The menu could not be read, or its layout is wrong. The message says what to fix."""
