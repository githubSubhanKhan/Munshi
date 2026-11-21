# WhatsApp Restaurant Ordering Agent

An AI agent connected to WhatsApp that handles restaurant conversations end to end: greetings, menu questions, pricing, stock checks, and order placement. It answers from a knowledge base built on top of a Google Sheet (menu, pricing, stock, status) and updates that sheet when an order is placed. Voice notes are transcribed and handled the same way as text. Phone call handling is out of scope for version 1.

## Who this is for

This document, along with `CLAUDE.md`, `PHASES.md`, and `CHECKPOINTS.md`, is meant to be read by Claude Code at the start of every session. Together they explain what the project is, how it is structured, what phase it is currently in, and what has already been built, so the full codebase does not need to be re read from scratch each time.

Read order for a new session: `CLAUDE.md` first, then `CHECKPOINTS.md` to see what is already done, then `PHASES.md` for what comes next.

## Tech stack

* Backend: Python, FastAPI
* LLM: Claude or GPT (used for intent classification, RAG answers, and structured order extraction)
* Voice transcription: Whisper API
* Data store: Google Sheets (via `gspread`) for version 1, with a planned migration to PostgreSQL once there is a real pilot
* Session and cart state: Redis
* Messaging channel: Meta WhatsApp Cloud API (free tier, test number)
* Local development tunnel: ngrok
* Hosting (once pilot ready): Railway or Render
* Testing: pytest

## Project structure

```
whatsapp order agent/
  app/
    main.py                 FastAPI app entry point
    webhook/                WhatsApp webhook receiver and verification
    nlp/                    Intent classification, RAG answers, order extraction
    sheets/                 Google Sheets connector (menu, pricing, stock, orders)
    session/                Redis backed session and cart state
    voice/                  Voice note download and transcription
    models/                 Pydantic models for messages, orders, menu items
    notify/                 Restaurant side order notifications
  tests/
  .env.example
  requirements.txt
  README.md
  CLAUDE.md
  PHASES.md
  CHECKPOINTS.md
```

## Setup

1. Create a virtual environment and install dependencies.

   ```
   python -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and fill in the values:

   * `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN`
   * `GOOGLE_SHEETS_CREDENTIALS_PATH`, `GOOGLE_SHEET_ID`
   * `LLM_API_KEY`
   * `WHISPER_API_KEY`
   * `REDIS_URL`

3. Run the app locally.

   ```
   uvicorn app.main:app --reload
   ```

4. Expose it to Meta's webhook with ngrok.

   ```
   ngrok http 8000
   ```

5. Point the WhatsApp Cloud API webhook at the ngrok URL and verify it with `WHATSAPP_VERIFY_TOKEN`.

## Current status

See `CHECKPOINTS.md` for the authoritative, up to date record of what has been built and verified. See `PHASES.md` for what each phase of version 1 covers and what "done" looks like for each one.
