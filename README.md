# WhatsApp Restaurant Ordering Agent

An AI agent connected to WhatsApp that handles restaurant conversations end to end: greetings, menu questions, pricing, stock checks, and order placement. It answers from a knowledge base built on top of a Google Sheet (menu, pricing, stock, status) and updates that sheet when an order is placed. Voice notes are transcribed and handled the same way as text. Phone call handling is out of scope for version 1.

## Who this is for

This document, along with `CLAUDE.md`, `PHASES.md`, and `CHECKPOINTS.md`, is meant to be read by Claude Code at the start of every session. Together they explain what the project is, how it is structured, what phase it is currently in, and what has already been built, so the full codebase does not need to be re read from scratch each time.

Read order for a new session: `CLAUDE.md` first, then `CHECKPOINTS.md` to see what is already done, then `PHASES.md` for what comes next.

## Tech stack

* Backend: Python, FastAPI
* LLM: Google Gemini via the `google-genai` SDK (used for intent classification, RAG answers, structured order extraction, and voice note transcription)
* Voice transcription: Google Gemini, with the same model and API key as the rest of the language work (it listens to the voice note directly, so no separate speech to text service is needed)
* Data store: Google Sheets (via `gspread`) for version 1, with a planned migration to PostgreSQL once there is a real pilot
* Session and cart state: Redis
* Messaging channel: Meta WhatsApp Cloud API (free tier, test number)
* Local development tunnel: ngrok
* Hosting (once pilot ready): Railway or Render
* Testing: pytest

## Project structure

```
Munshi/
  app/
    main.py                 FastAPI app entry point
    agent/                  Intent router: decides how to answer each message, using nlp and sheets
    webhook/                WhatsApp webhook receiver and verification
    nlp/                    Intent classification, RAG answers, order extraction
    sheets/                 Google Sheets connector (menu, pricing, stock, orders)
    session/                Redis backed session and cart state
    voice/                  Voice note transcription (the download itself is in webhook/)
    models/                 Pydantic models for messages, orders, menu items
    notify/                 Restaurant side order notifications
  scripts/                  Developer scripts, run as modules (python -m scripts.show_menu)
  tests/
  credentials/              Google service account JSON (ignored by git)
  .env.example
  requirements.txt
  pytest.ini
  README.md
  PRODUCT_README.md         Product overview for announcements and social media posts
  CLAUDE.md
  PHASES.md
  CHECKPOINTS.md
```

## Setup

1. Create a virtual environment and install dependencies.

   ```
   python -m venv venv
   source venv/bin/activate        (on Windows: venv\Scripts\activate)
   pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and fill in the values:

   * `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_APP_SECRET`
   * `GOOGLE_SHEETS_CREDENTIALS_PATH` (the service account JSON, kept in `credentials/`), `GOOGLE_SHEET_ID`. Share the sheet with the service account as Editor, since confirmed orders change the stock and add a row to the `Orders` tab (created by the app the first time an order is placed).
   * `RESTAURANT_TIMEZONE` (optional, the time zone order times are written in, `Asia/Karachi` by default)
   * `LLM_API_KEY` (Google Gemini API key, also used to transcribe voice notes)
   * `RESTAURANT_NAME` (optional, shown in the greeting and the menu)
   * `REDIS_URL` (Redis for carts and conversation memory, for example `redis://localhost:6379/0`. On Ubuntu, install Redis with `sudo apt install redis-server`.)
   * `ORDER_ALERT_NUMBERS`, `ORDER_ALERT_TEMPLATE`, `HANDOFF_ALERT_TEMPLATE` (the restaurant's WhatsApp numbers that are told about each new order and each customer who needs a person, and the message templates used to tell them. See "Order alerts" and "Handoff alerts" below.)

3. Run the app locally.

   ```
   uvicorn app.main:app --reload
   ```

   If Windows Application Control blocks `uvicorn.exe` inside the venv, run `python -m uvicorn app.main:app --reload` instead. It starts the same server.

   If Windows Smart App Control blocks compiled packages such as `pydantic_core` ("An Application Control policy has blocked this file"), run the project inside a Linux VM or WSL instead. The "Development environment" section of `CHECKPOINTS.md` describes the VirtualBox setup used on the main development PC.

   If `requests` prints a `RequestsDependencyWarning` about `charset_normalizer`, Application Control is blocking that package's compiled module too. Reinstall it as pure Python with `pip install --force-reinstall --no-deps --no-binary charset_normalizer charset_normalizer`.

   To tell the bot which dishes are the restaurant's specials, add a column named `special` to the menu tab and tick (or write TRUE in) the rows to recommend. The column is optional. Without it, a customer who asks for the special dish gets a few suggestions from the available dishes.

   To let the bot answer questions about a dish itself (spice level, ingredients, how many it serves), add a column named `description` and write a short note for each dish. This column is optional too. The bot answers only from the note, and passes anything the note does not say to a person. List allergens such as nuts in the note, since the bot never assumes a dish is free of something.

   To fill an empty development sheet with a sample menu, run `python -m scripts.seed_sample_menu`. To print the menu as the app reads it, run `python -m scripts.show_menu`. To see the replies the bot would send, without WhatsApp, run `python -m scripts.ask` (add `--orders` for sample orders or `--conversation` for sample conversations, or pass your own messages in quotes, which are sent as one conversation). A confirmed order in `scripts.ask` is a dry run that prints the stock changes and the order row instead of writing them, unless `--place-orders` is added. The restaurant's alert for that order is printed too, and is only sent on WhatsApp if `--send-alerts` is added.

   Run the tests with `pytest`.

4. Expose it to Meta's webhook with ngrok.

   ```
   ngrok http 8000
   ```

5. Point the WhatsApp Cloud API webhook at `https://<ngrok-url>/webhook`, verify it with `WHATSAPP_VERIFY_TOKEN`, and subscribe to the `messages` webhook field.

## Order alerts

When a customer confirms an order, the bot first replies to the customer, then sends the order to the restaurant's own WhatsApp numbers (`ORDER_ALERT_NUMBERS`, for example the owner's and the kitchen's phones). The alert holds the order number, the customer's WhatsApp name and number, the items, the total, and whether the order is final or needs a person to check it.

WhatsApp only lets a business send ordinary text to a number that messaged it in the last 24 hours. A restaurant phone does not do that every day, so alerts are sent as a message template, which Meta approves once and which can then be sent at any time.

1. In Meta's WhatsApp Manager, open Message templates for the WhatsApp Business Account that holds the bot's number, and create a template:
   * Category: Utility
   * Name: `new_order_alert`
   * Language: English
   * Variable type: Number
   * Body:

     ```
     New order {{1}}

     Customer: {{2}}
     Items: {{3}}
     Total: {{4}}
     Status: {{5}}

     This alert was sent automatically when the customer confirmed the order on WhatsApp.
     ```

   * Sample values, which Meta asks for to review the template:
     * `{{1}}`: `261220-K4QX`
     * `{{2}}`: `Ali, +923001234567`
     * `{{3}}`: `2 x Chicken Biryani (Full), 1 x Raita`
     * `{{4}}`: `Rs 1,780`
     * `{{5}}`: `Confirmed. The stock is already taken from the sheet.`

2. Once Meta shows the template as Active, set `ORDER_ALERT_TEMPLATE=new_order_alert` in `.env`, and `ORDER_ALERT_TEMPLATE_LANGUAGE` to the language code Meta shows for it if that is not `en`.
3. Set `ORDER_ALERT_NUMBERS` to the numbers to alert, country code first, separated by commas. While the bot uses Meta's test number, add each of them to the test number's recipient list too (Meta app > WhatsApp > API Setup).
4. Check it without placing a real order: `python -m scripts.ask --send-alerts "1 raita" "yes"` sends the alert for a dry run order, without changing the sheet.

Without `ORDER_ALERT_TEMPLATE`, alerts are sent as plain text, which arrives only if that phone messaged the bot in the last 24 hours. That is enough for a quick test, not for a restaurant. When WhatsApp cannot deliver an alert, or any other message, the server logs "WhatsApp could not deliver message" with WhatsApp's reason.

## Handoff alerts

When the bot cannot help a customer (a complaint, a request it does not handle, a message it is not sure about, an order it could not place), it tells the customer that a team member will contact them, and tells the same `ORDER_ALERT_NUMBERS` who the customer is, what they said, and why. Staff then contact the customer from the restaurant's own phone, since the bot's number has no WhatsApp app to reply from. The restaurant is told about the same customer at most once every 10 minutes, so a customer who sends several such messages does not set off an alert for each.

A voice note the bot could not make out, or one that is too long, is not passed on: the customer is asked to send it again or type it.

Like order alerts, these need their own approved template to arrive at any time. Create a second template the same way as above:

* Category: Utility
* Name: `customer_needs_help`
* Language: the same as `new_order_alert`
* Variable type: Number
* Body:

  ```
  Customer needs help

  Customer: {{1}}
  Their message: {{2}}
  Reason: {{3}}

  The bot told the customer that a team member will contact them. Please contact the customer directly.
  ```

* Sample values:
  * `{{1}}`: `Ali, +923001234567`
  * `{{2}}`: `kal ka khana thanda tha, manager se baat karao`
  * `{{3}}`: `Complaint, or the customer asked for a person`

Once it is Active, set `HANDOFF_ALERT_TEMPLATE=customer_needs_help` in `.env`. Both templates use `ORDER_ALERT_TEMPLATE_LANGUAGE`, so submit them in the same language. To see the alert without sending it, run `python -m scripts.ask "kal ka khana thanda tha, manager se baat karao"`, and add `--send-alerts` to send it.

## Current status

See `CHECKPOINTS.md` for the authoritative, up to date record of what has been built and verified. See `PHASES.md` for what each phase of version 1 covers and what "done" looks like for each one.
