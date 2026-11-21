# Version 1 Phases

Each phase below ends in something that can actually be run and shown, not just code that exists. Work through them in order. A phase is not complete until its runnable milestone has been verified, and that verification has been recorded in `CHECKPOINTS.md`.

## Phase 0: Project scaffolding

Goal: a working, empty FastAPI app that runs.

Tasks:
* Set up the folder structure described in `README.md`.
* Add `requirements.txt`, `.env.example`, and basic FastAPI app in `app/main.py`.
* Add a `/health` endpoint.

Runnable milestone: running `uvicorn app.main:app --reload` and hitting `/health` returns a success response.

## Phase 1: WhatsApp webhook connection

Goal: real messages from WhatsApp reach the backend and a reply goes back.

Tasks:
* Implement webhook verification (the GET request Meta sends to confirm the endpoint).
* Implement the POST handler that receives incoming message events and logs them.
* Send a simple static reply back to whoever messages the test number.
* Set up ngrok and connect it to the Meta Cloud API test number.

Runnable milestone: sending a WhatsApp message to the test number produces a logged event in the backend and a reply message is received back on WhatsApp.

## Phase 2: Google Sheets connector

Goal: the backend can read live menu, pricing, and stock data.

Tasks:
* Set up `gspread` with service account credentials.
* Build a sheet schema: item id, name, category, price, stock quantity, available flag.
* Build a module in `app/sheets` that reads and caches this data for a short interval.

Runnable milestone: a script or temporary endpoint that prints the current menu, prices, and stock levels pulled live from the sheet.

## Phase 3: Intent classification

Goal: incoming messages are classified before anything else happens to them.

Tasks:
* Build the intent classifier using the LLM: greeting, menu query, price query, stock query, order intent, order modification, order confirmation, small talk, complaint or escalation.
* Add a confidence or fallback path for anything ambiguous.

Runnable milestone: a script or test endpoint that takes a sample of real looking messages and prints the classified intent for each one, including at least one Roman Urdu example.

## Phase 4: RAG answers for informational intents

Goal: menu, price, and stock questions get accurate answers pulled from the sheet.

Tasks:
* Route menu query, price query, and stock query intents to a module that retrieves the relevant rows from the sheet data and has the LLM phrase an answer grounded in that data.
* Connect this to the live WhatsApp webhook from Phase 1.

Runnable milestone: messaging the test number "what's on the menu" or "how much is the biryani" returns a correct, live answer pulled from the actual sheet.

## Phase 5: Order extraction and confirmation readback

Goal: an order intent turns into a structured order with a confirmation step, no stock changes yet.

Tasks:
* Build structured order extraction (item, quantity, variant) using the LLM's structured output mode.
* Match extracted items against the actual sheet rows.
* Reply with an order summary and total, asking the customer to confirm.

Runnable milestone: messaging an order on WhatsApp produces a correct summary and total back, matching what was actually ordered.

## Phase 6: Session and cart state with Redis

Goal: multi message conversations work, not just single turn replies.

Tasks:
* Set up Redis and a session store keyed by phone number.
* Track the current cart, conversation stage, and recent message history per customer.
* Support follow up messages like "add fries to that" or "remove the raita".

Runnable milestone: a multi message conversation on WhatsApp (add an item, then add another, then change one) correctly builds a single accurate cart.

## Phase 7: Order confirmation and stock update

Goal: confirming an order actually updates the sheet, safely.

Tasks:
* On customer confirmation, decrement stock in the menu sheet.
* Write the finalized order to a separate orders sheet or tab with status (pending, confirmed).
* Add a lock or safe update path to avoid two simultaneous orders corrupting stock counts.

Runnable milestone: confirming an order on WhatsApp results in the correct stock decrement in the sheet and a new row appearing in the orders sheet.

## Phase 8: Voice note handling

Goal: voice notes work the same way text does.

Tasks:
* Download incoming voice note media from the WhatsApp API.
* Transcribe it with the Whisper API.
* Feed the transcription into the same pipeline used for text messages.

Runnable milestone: sending a voice note order on WhatsApp (including a Roman Urdu or Urdu example) produces the same correct behavior as the equivalent text message.

## Phase 9: Restaurant side order notification

Goal: the restaurant actually sees new orders without watching the customer chat.

Tasks:
* Send a formatted message to a separate restaurant facing WhatsApp number or group when an order is confirmed.
* Include the order summary, total, and customer contact in that message.

Runnable milestone: placing and confirming an order on the customer side results in a correctly formatted notification arriving on the restaurant side, within a few seconds.

## Phase 10: Pilot readiness

Goal: the system is stable enough to hand to a real restaurant for a trial.

Tasks:
* Add error handling and the human handoff path for low confidence cases across the whole pipeline.
* Add logging across webhook, intent classification, order extraction, and sheet updates.
* Deploy the app to Railway or Render with environment variables configured there.
* Run a short end to end trial with a real menu and real test orders.

Runnable milestone: the deployed, public version of the app handles a full conversation (greeting, menu question, voice note order, confirmation, stock update, restaurant notification) correctly from a phone that is not the developer's own test device.
