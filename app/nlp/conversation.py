"""Recent conversation as the language model sees it, so a follow up message can be understood."""

from collections.abc import Sequence

from app.models.session import Turn

# Enough to cover a question and its answer, and an order and its change.
PROMPT_TURNS = 6


def conversation_block(history: Sequence[Turn]) -> str:
    """The last PROMPT_TURNS messages, oldest first, ready to put before the customer's new message.

    Empty when there is no history, so a first message gets the same prompt as before.
    """
    turns = list(history)[-PROMPT_TURNS:]
    if not turns:
        return ""
    lines = "\n".join(f"{turn.speaker}: {turn.text}" for turn in turns)
    return f"Recent conversation, oldest first (context only):\n<conversation>\n{lines}\n</conversation>\n\n"
