# Claude Code Project Context

Read this file first in every session, before touching any code. It gives you everything you need to pick up the project without re reading the whole codebase.

## What this project is

A WhatsApp connected AI agent for restaurants. A customer messages the restaurant's WhatsApp number, the agent understands what they want (greeting, menu question, pricing, stock check, or order) and replies directly, pulling live menu, pricing, and stock data from a Google Sheet. When an order is confirmed, it updates the stock in that sheet. Voice notes are transcribed and handled the same as text. No phone call handling in version 1.

Full product reasoning, architecture tradeoffs, and tech stack choices are in `README.md`. Read that too if anything here is unclear.

## How to work in this project

* Before starting work in a new session, read `CHECKPOINTS.md` to see what phase the project is in and what has already been verified as working.
* Then read `PHASES.md` to see what the current and next phases require.
* Work one phase at a time, in order. Do not start a later phase's tasks while an earlier phase is incomplete.
* Every phase has a defined "runnable milestone": a concrete thing that can be demonstrated working (an endpoint that responds, a message that gets a real reply, a sheet that updates). Do not mark a phase complete in `CHECKPOINTS.md` until that milestone actually runs and you have confirmed it, not just that the code compiles.
* After finishing a phase, update `CHECKPOINTS.md` yourself: mark the phase done, note the date, and describe briefly how the milestone was verified (what command was run, what output was seen). This is what lets the next session trust the record instead of re checking everything.
* If you have to deviate from what `PHASES.md` describes (a different library, a changed approach), note the change and the reason in `CHECKPOINTS.md` under that phase, so future sessions understand why the code does not match the original plan exactly.

## Conventions

* Python, FastAPI, async handlers for anything that calls an external API (WhatsApp, the LLM, Whisper, Google Sheets).
* Keep the Google Sheets access, the LLM calls, and the WhatsApp API calls each behind their own module in `app/sheets`, `app/nlp`, and `app/webhook` respectively, so any one of them can be swapped later without touching the others. In particular, `app/sheets` should be the only place that knows it is talking to Google Sheets, since this is expected to move to PostgreSQL after version 1.
* Order extraction from a customer message must return structured data (item, quantity, variant) using the LLM's structured output or function calling mode, not free text that then gets parsed with string matching.
* Every confirmed order must be read back to the customer as a summary with a total before it is treated as final. This is a deliberate safeguard, not an optional nicety, since it is what catches misunderstood orders before they become stock changes.
* Anything the intent classifier or order extractor is not confident about should be flagged for human handoff rather than guessed at.
* Write tests for the intent router and order extraction logic specifically. These two are the parts most likely to fail silently, so they should not rely only on manual chat testing.
* No music in anything generated for demo videos of this project, non musical sound effects only, per standing preference.
* No dash punctuation in any `.md` file, README content, or written documentation produced for this project. Use periods, commas, parentheses, or "and" / "or" instead of em dashes or hyphens as sentence connectors.

## Where things are

See the "Project structure" section in `README.md` for the folder layout.
