"""Send messages through the same steps a WhatsApp message goes through and print each reply,
without WhatsApp. Uses the live menu sheet and the live model.

Run from the project root:
    python -m scripts.ask                                    (the built in sample questions)
    python -m scripts.ask --delay 8                          (pause between messages, for the free tier rate limit)
    python -m scripts.ask "biryani kitne ki hai?" "menu"     (your own messages)
"""

import argparse
import asyncio
import logging
import sys
import time

from app.agent.router import IntentRouter
from app.config import get_settings
from app.models.message import IncomingMessage
from app.nlp.intent_classifier import IntentClassifier
from app.nlp.llm import GeminiLLM
from app.nlp.menu_answers import MenuAnswerer
from app.sheets.menu import get_menu_repository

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


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--delay", type=float, default=0.0, help="seconds to wait between messages")
    parser.add_argument("messages", nargs="*", help="send these messages instead of the built in samples")
    args = parser.parse_args()
    messages = args.messages or SAMPLES
    # Urdu script must print on a Windows console too.
    sys.stdout.reconfigure(encoding="utf-8")
    # Shows the intent of each message, handoffs, and model answers that failed a check.
    logging.basicConfig(level=logging.WARNING, format="    log %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    logging.getLogger("app").setLevel(logging.INFO)

    settings = get_settings()
    # More retries than the live bot uses, so a free tier rate limit slows the run instead of failing it.
    llm = GeminiLLM(settings.llm_api_key, settings.llm_model, settings.llm_timeout_seconds, retry_attempts=6)
    router = IntentRouter(
        IntentClassifier(llm), get_menu_repository(), MenuAnswerer(llm, settings.restaurant_name), settings.restaurant_name
    )

    for number, text in enumerate(messages, start=1):
        if number > 1 and args.delay:
            await asyncio.sleep(args.delay)
        message = IncomingMessage(
            message_id=f"local.{number}", sender="local", message_type="text", text=text, timestamp=int(time.time())
        )
        print(f"\n[{number}] Customer: {text}")
        started = time.perf_counter()
        reply = await router.reply_to(message)
        elapsed = time.perf_counter() - started
        print(f"    Bot ({elapsed:.1f}s):")
        print("\n".join(f"      {line}" for line in reply.text.splitlines()))
        if reply.needs_handoff:
            print(f"    HANDOFF: {reply.handoff_reason}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
