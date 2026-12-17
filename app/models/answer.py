"""The result of answering a menu, price or stock question from the menu data."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class MenuAnswerOutcome(StrEnum):
    # text holds an answer that passed every check and can be sent as is.
    ANSWERED = "answered"
    # The customer asked for the whole menu, which is sent straight from the menu data.
    FULL_MENU = "full_menu"
    # The menu data does not answer the question (ingredients, delivery, and so on), so a person should.
    NEEDS_PERSON = "needs_person"
    # The model failed, or its answer failed a check. item_ids lists the menu rows it pointed to, if any.
    FAILED = "failed"


class MenuAnswer(BaseModel):
    model_config = ConfigDict(frozen=True)

    outcome: MenuAnswerOutcome
    text: str = ""
    # Menu rows the answer is about, as item_ids exactly as they appear in the menu.
    item_ids: tuple[str, ...] = ()
    # Why the answer was not used, for NEEDS_PERSON and FAILED.
    reason: str | None = None
