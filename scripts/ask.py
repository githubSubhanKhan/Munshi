"""Send messages through the same steps a WhatsApp message goes through and print each reply,
without WhatsApp. Uses the live menu sheet and the live model. Carts are kept in memory for the run,
never in Redis, so the script does not touch the live bot's sessions.

A confirmed order is checked against the live menu as the bot would check it, but nothing is
written to the sheet unless --place-orders is given: the stock changes it would make are printed.
The restaurant alert for each confirmed order, and for each message passed to a person, is printed
too, and only sent on WhatsApp, to ORDER_ALERT_NUMBERS, with --send-alerts (also for a dry run order,
so it checks the alert templates without taking any stock). Unlike the live bot, every handoff here
gets its own alert, with no 10 minute wait between alerts about the same customer.

Run from the project root:
    python -m scripts.ask                                    (the built in sample questions)
    python -m scripts.ask --orders                           (the built in sample orders, each on its own)
    python -m scripts.ask --conversation                     (the built in conversations, one cart each)
    python -m scripts.ask --delay 8                          (pause between messages, for the free tier rate limit)
    python -m scripts.ask "2 full biryani" "aur ek raita"    (your own messages, as one conversation)
    python -m scripts.ask --place-orders "1 raita" "yes"     (really take the stock and record the order)
    python -m scripts.ask @order.ogg "yes"                   (a message starting with @ is a voice note, read from that file)
    python -m scripts.ask --send-alerts "1 raita" "yes"      (really send the restaurant alert on WhatsApp)
"""

import argparse
import asyncio
import logging
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from app.agent.router import IntentRouter
from app.config import get_settings
from app.models.media import MediaDownloadError, MediaFile, MediaTooLargeError
from app.models.message import IncomingMessage
from app.nlp.intent_classifier import IntentClassifier
from app.nlp.llm import GeminiLLM
from app.nlp.menu_answers import MenuAnswerer
from app.nlp.order_extractor import OrderExtractor
from app.notify.restaurant import RestaurantNotifier, get_restaurant_notifier, restaurant_notifier
from app.session.store import InMemorySessionStore
from app.sheets.google_source import get_google_sheets_store
from app.sheets.menu import get_menu_repository
from app.sheets.orders import OrderBook, restaurant_timezone
from app.voice.transcriber import VoiceTranscriber

SAMPLES = [
    "what's on the menu",
    "how much is the biryani",
    "biryani kitne ki hai?",
    "half karahi ka rate kya hai",
    "aaj mutton karahi hai?",
    "Is malai boti available?",
    "What do you have in BBQ?",
    "Can I get 10 seekh kababs?",
    "بریانی کتنے کی ہے؟",
    "Do you have pizza?",
    "Is the biryani spicy?",
    "Assalam o Alaikum",
    "2 chicken biryani bhej do",
]

# Orders, each with what a correct readback holds (against the sample menu from seed_sample_menu).
ORDER_SAMPLES = [
    ("2 full chicken biryani aur 4 naan bhej do", "2 Chicken Biryani Full Rs 1,700 + 4 Naan Plain Rs 160 = Rs 1,860"),
    ("I want a full chicken karahi, 6 roti and 2 regular cold drinks", "Rs 2,000 + Rs 150 + Rs 200 = Rs 2,350"),
    ("ek half beef biryani, ek raita aur ek salad", "Rs 500 + Rs 80 + Rs 100 = Rs 680"),
    ("2 seekh kabab and 2 garlic naan", "Rs 1,200 + Rs 160 = Rs 1,360"),
    ("Can I get 10 seekh kababs?", "10 Seekh Kabab Rs 6,000"),
    ("دو چکن بریانی فل اور ایک رائتہ", "Rs 1,700 + Rs 80 = Rs 1,780"),
    ("biryani bhej do", "asks which biryani (4 options)"),
    ("1 full karahi", "asks Chicken or Mutton Karahi Full"),
    ("2 half mutton karahi", "Mutton Karahi Half sold out"),
    ("malai boti 2 plate", "Malai Boti not available"),
    ("1 pizza aur 2 chicken tikka", "pizza not on menu, the rest is 2 Chicken Tikka"),
    ("10 full mutton karahi", "only 4 left"),
]

# Conversations: every message in one conversation comes from the same customer and builds one cart.
CONVERSATIONS = [
    [
        ("2 full chicken biryani bhej do", "2 Chicken Biryani Full, total Rs 1,700"),
        ("aur ek raita bhi add kar do", "adds Raita, total Rs 1,780"),
        ("biryani 3 kar do", "3 biryani, total Rs 2,630"),
        ("raita hata do", "raita gone, total Rs 2,550"),
        ("ek chicken karahi bhi", "asks Half or Full, no YES yet"),
        ("full wali", "adds Chicken Karahi Full, total Rs 4,550"),
        ("is lassi available?", "answers from the menu"),
        ("yes", "reads the order back first (the last message was not a readback), total Rs 4,550"),
        ("haan confirm kar do", "confirmed with an order number and total Rs 4,550 (dry run: stock changes printed, not written)"),
    ],
    [
        ("2 half beef biryani", "2 Beef Biryani Half, total Rs 1,000"),
        ("half nahi full kar do", "2 Beef Biryani Full, total Rs 1,900"),
        ("cancel my order", "order cancelled"),
        ("yes", "not a confirmation, since nothing was read back: no order is confirmed"),
    ],
]


# Audio types by file extension, for voice notes read from files. WhatsApp voice notes are Ogg Opus.
AUDIO_TYPES = {
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
}


class LocalVoiceNotes:
    """Serves voice notes from files, where the live bot downloads them from WhatsApp. The media id is the path."""

    async def download_media(self, media_id: str, max_bytes: int) -> MediaFile:
        path = Path(media_id)
        try:
            content = path.read_bytes()
        except OSError as exc:
            raise MediaDownloadError(f"Could not read {path}: {exc}") from exc
        if len(content) > max_bytes:
            raise MediaTooLargeError(f"{path} is {len(content):,} bytes, over the limit of {max_bytes:,}")
        return MediaFile(content=content, mime_type=AUDIO_TYPES.get(path.suffix.lower(), "application/octet-stream"))


class PrintedAlerts:
    """Prints the restaurant alerts the live bot would send, instead of sending them."""

    async def send_text(self, to: str, body: str) -> str:
        print(f"    ALERT to {to} (printed, not sent):")
        print("\n".join(f"      {line}" for line in body.splitlines()))
        return "not-sent"

    async def send_template(self, to: str, name: str, language: str, parameters: Sequence[str] = ()) -> str:
        print(f"    ALERT to {to} as template {name!r} ({language}) (printed, not sent):")
        for number, value in enumerate(parameters, start=1):
            print(f"      {{{{{number}}}}} {value}")
        return "not-sent"


def printed_notifier(settings) -> RestaurantNotifier:
    """Prints the alerts, to the configured numbers, or to a stand in number when none are set."""
    notifier = restaurant_notifier(settings, PrintedAlerts())
    if notifier.numbers:
        return notifier
    return RestaurantNotifier(
        PrintedAlerts(),
        ["restaurant"],
        settings.order_alert_template.strip(),
        settings.order_alert_template_language,
        settings.handoff_alert_template.strip(),
    )


class DryRunStore:
    """Reads the live menu, but prints the writes an order would make instead of making them."""

    def __init__(self, store) -> None:
        self._store = store
        self._rows_added = 0

    def fetch_rows(self) -> list[list[Any]]:
        return self._store.fetch_rows()

    def write_menu_cells(self, values: Mapping[tuple[int, int], Any]) -> None:
        for (row, column), value in values.items():
            print(f"    DRY RUN: would set the menu cell at row {row}, column {column} to {value}")

    def append_order_row(self, values: Sequence[Any]) -> int:
        self._rows_added += 1
        print(f"    DRY RUN: would add this row to the orders tab: {list(values)}")
        return 1 + self._rows_added

    def write_order_cell(self, row: int, column: int, value: Any) -> None:
        print(f"    DRY RUN: would set the order's status to {value!r}")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--delay", type=float, default=0.0, help="seconds to wait between messages")
    parser.add_argument("--orders", action="store_true", help="send the built in sample orders, each on its own")
    parser.add_argument("--conversation", action="store_true", help="send the built in conversations")
    parser.add_argument(
        "--place-orders", action="store_true", help="really take the stock and record confirmed orders in the sheet"
    )
    parser.add_argument(
        "--send-alerts", action="store_true", help="really send the restaurant alerts on WhatsApp to ORDER_ALERT_NUMBERS"
    )
    parser.add_argument("messages", nargs="*", help="send these messages, as one conversation")
    args = parser.parse_args()
    # Each conversation is a list of (message, expected), sent from one customer.
    if args.messages:
        conversations = [[(text, None) for text in args.messages]]
    elif args.conversation:
        conversations = CONVERSATIONS
    elif args.orders:
        conversations = [[sample] for sample in ORDER_SAMPLES]
    else:
        conversations = [[(text, None)] for text in SAMPLES]
    # Urdu script must print on a Windows console too.
    sys.stdout.reconfigure(encoding="utf-8")
    # Shows the intent of each message, handoffs, and model answers that failed a check.
    logging.basicConfig(level=logging.WARNING, format="    log %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    logging.getLogger("app").setLevel(logging.INFO)

    settings = get_settings()
    # More retries than the live bot uses, so a free tier rate limit slows the run instead of failing it.
    llm = GeminiLLM(settings.llm_api_key, settings.llm_model, settings.llm_timeout_seconds, retry_attempts=6)
    store = get_google_sheets_store()
    if not args.place_orders:
        store = DryRunStore(store)
        print("Dry run: confirmed orders are checked against the live menu, but nothing is written to the sheet.")
    orders = OrderBook(store, get_menu_repository(), restaurant_timezone(settings.restaurant_timezone))
    router = IntentRouter(
        IntentClassifier(llm),
        get_menu_repository(),
        MenuAnswerer(llm, settings.restaurant_name),
        OrderExtractor(llm, settings.restaurant_name),
        InMemorySessionStore(settings.session_ttl_seconds),
        orders,
        VoiceTranscriber(LocalVoiceNotes(), llm),
        settings.restaurant_name,
    )
    notifier = get_restaurant_notifier() if args.send_alerts else printed_notifier(settings)

    samples = [
        (f"local{conversation_number}", text, expected)
        for conversation_number, conversation in enumerate(conversations, start=1)
        for text, expected in conversation
    ]
    for number, (sender, text, expected) in enumerate(samples, start=1):
        if number > 1 and args.delay:
            await asyncio.sleep(args.delay)
        if number == 1 or sender != samples[number - 2][0]:
            if len(conversations) > 1 and any(len(conversation) > 1 for conversation in conversations):
                print(f"\n===== Conversation with customer {sender} =====")
        if text.startswith("@"):
            message = IncomingMessage(
                message_id=f"local.{number}", sender=sender, message_type="audio", media_id=text[1:], timestamp=int(time.time())
            )
            print(f"\n[{number}] Customer sends the voice note {text[1:]}")
        else:
            message = IncomingMessage(
                message_id=f"local.{number}", sender=sender, message_type="text", text=text, timestamp=int(time.time())
            )
            print(f"\n[{number}] Customer: {text}")
        if expected:
            print(f"    Expected: {expected}")
        started = time.perf_counter()
        reply = await router.reply_to(message)
        elapsed = time.perf_counter() - started
        print(f"    Bot ({elapsed:.1f}s):")
        print("\n".join(f"      {line}" for line in reply.text.splitlines()))
        if reply.needs_handoff:
            print(f"    HANDOFF: {reply.handoff_reason}")
        if reply.new_order is not None:
            await notifier.order_placed(reply.new_order)
        elif reply.needs_handoff:
            await notifier.customer_needs_help(sender, None, reply.customer_said or "", reply.handoff_reason or "")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
