# Checkpoints

This is the living, authoritative record of what has actually been built and verified, phase by phase. Read this before doing anything else in a new session. Update it yourself immediately after a phase's runnable milestone has been confirmed working, not before.

Format for each entry: phase, status, date, what was verified and how, and any deviation from `PHASES.md` with the reason for it.

## Phase 0: Project scaffolding

Status: complete

Date: 2026-11-21

Verified:
* Started the server with `python -m uvicorn app.main:app --reload`. The log showed the WatchFiles reloader and the server process both starting, then "Application startup complete".
* Requested `GET http://127.0.0.1:8000/health`. The response was `HTTP 200 {"status":"ok"}`, and the server log recorded `"GET /health HTTP/1.1" 200 OK`.
* `pytest` passes (1 test in `tests/test_health.py`) on Python 3.14.3.

Deviations and notes:
* Renamed `README (1).md` to `README.md` so it matches the name every other doc uses.
* Added `pytest.ini` (sets `pythonpath = .` so tests can import `app`).
* `requirements.txt` holds only what Phase 0 needs (fastapi, uvicorn, httpx, pytest), pinned to the versions that installed. Each later phase adds its own dependencies when it first needs them.
* On this machine, Windows Application Control blocks the `uvicorn.exe` launcher inside the venv, so the server is started with `python -m uvicorn`. It is the same server through a different entry point.
* `fastapi.testclient` prints a deprecation warning suggesting `httpx2` in place of `httpx`. Left as is for now since it does not affect the app. Revisit if it turns into an error.
* `.gitignore` now covers `venv/`, `.env`, `credentials/` (where the Google service account JSON will live), and Python caches.
* Decision for Phase 3 onward: Claude (Anthropic API) handles intent classification, answers, and order extraction through `LLM_API_KEY`. OpenAI is used only for Whisper through `WHISPER_API_KEY`. The README tech stack was updated to match.

## Phase 1: WhatsApp webhook connection

Status: complete

Date: 2026-11-21

Built:
* `app/webhook/routes.py`: `GET /webhook` answers Meta's verification handshake. `POST /webhook` checks the signature, logs each incoming message, skips status updates and reactions, ignores repeat deliveries of the same message id, answers 200 right away and sends the reply in a background task.
* `app/webhook/parser.py`: turns Meta's payload into `IncomingMessage` (`app/models/message.py`). Nothing outside `app/webhook` sees Meta's payload shape.
* `app/webhook/client.py`: async `httpx` call to the Graph API `/{phone_number_id}/messages` endpoint. A 401 error names the likely causes (revoked or replaced System User token) and where to make a new one.
* `app/webhook/security.py`: `X-Hub-Signature-256` check.
* `app/config.py`: settings read from `.env` through `pydantic-settings`.

Verified:
* `pytest` passes, 46 tests (routes, parser, signature check, Graph API client against a mocked transport).
* Ran `python -m uvicorn app.main:app --port 8001` with test credentials and sent requests shaped like Meta's with curl. The handshake returned the challenge with HTTP 200, a wrong verify token got 403, a signed text message got 200 and logged `Incoming message id=wamid.SMOKE1 from=... type=text text='biryani kitne ki hai?'`, and an unsigned one got 403.
* Live milestone: with the server on port 8000 and ngrok forwarding a static domain to it, Meta verified the webhook (`GET /webhook` 200 at 19:56). A WhatsApp message sent from the developer's phone to the test number was logged by the backend, and the echo reply arrived back on the phone. ngrok's request history showed every `POST /webhook` from Meta answered with 200 (signatures valid), including the incoming message at 20:17:49 and the three status updates (sent, delivered, read) for the reply right after it.

How to run it again: start the server (`python -m uvicorn app.main:app --reload`), then `ngrok http --url=<static-domain> 8000` in a second terminal, then message the test number.

Deviations and notes:
* Added a webhook signature check (not in `PHASES.md`). It needs the new `WHATSAPP_APP_SECRET` setting, and incoming events are rejected while it is empty. Reason: without it, anyone who finds the ngrok or hosting URL can post fake messages that the bot answers, and later fake orders that change stock.
* The placeholder reply echoes the received text (truncated to 200 characters) instead of being fully static, so a live test also shows the message was read correctly. Intent routing replaces it from Phase 3.
* Repeat delivery protection keeps recent message ids in process memory, so it resets on restart and only works with one worker. Move it to Redis in Phase 6.
* Added `pydantic-settings` to `requirements.txt` for reading `.env`.
* Graph API version defaults to `v27.0`, the version Meta's API Setup page showed on 2026-11-21. It can be changed with `WHATSAPP_API_VERSION`.
* `WHATSAPP_TOKEN` is now a permanent System User token (expiry "never", permissions `whatsapp_business_messaging` and `whatsapp_business_management`), made in Business Settings, System users. The temporary token from the API Setup page expired after about an hour, so it is not usable even for a day of development.
* Setup problems hit along the way, worth checking first if messages stop arriving:
  * ngrok was first started on port 80 instead of 8000, so Meta's verification got a 502 from ngrok. ngrok must forward to the port uvicorn runs on.
  * The Messaging account (WhatsApp Business Account) that owns the test number was subscribed to a different Meta app, not Munshi Dev, so Meta never sent message events to our webhook even though verification passed. Fixed by calling `POST /{messaging_account_id}/subscribed_apps` with the Munshi Dev token. `GET` on the same path lists the subscribed apps. The other app is still subscribed too.
  * The server reads `.env` only at startup, and `--reload` does not watch `.env`, so restart the server after changing it.

Follow up fixes (2026-11-23), made after a review of Phase 1 and before starting Phase 2:
* Only messages sent to the configured business number (`WHATSAPP_PHONE_NUMBER_ID`, matched against `metadata.phone_number_id` in the payload) are answered. Messages to any other number on the same WhatsApp business account are logged and skipped. Reason: the webhook receives events for every number on the account, but replies always go out from the configured number, so a second number would otherwise get its customers answered from the wrong one. A payload with no business number is skipped as well.
* The 401 error text and the `.env.example` comments now describe the permanent System User token instead of the temporary API Setup token.
* The other Meta app that is still subscribed to the WhatsApp business account is not sending replies. The only automatic reply seen on the phone is our own Phase 1 placeholder ("Munshi is still being set up"), so the subscription was left alone.
* Verified: `pytest` passes, 51 tests (5 new: four parser tests for the business number filter, one route test showing a message to another number gets no reply). A read only Graph API call confirmed the `WHATSAPP_PHONE_NUMBER_ID` in `.env` is the test number, so live messages still pass the filter.

## Phase 2: Google Sheets connector

Status: complete

Date: 2026-11-23

Built:
* `app/models/menu.py`: `MenuItem` (item_id, name, variant, category, price as `Decimal`, stock_quantity, available), frozen so cached menu data cannot be changed in place. `display_name` gives "Chicken Biryani (Half)", `can_be_ordered` is available and stock above zero.
* `app/sheets/google_source.py`: the only module that imports gspread. Reads the menu tab with raw values (numbers as numbers, checkboxes as booleans), keeps the opened tab between reads, 15 second request timeout, and turns every setup mistake (missing key file, invalid key, sheet not shared, wrong sheet id, missing tab, rate limit, network failure) into a `MenuError` whose message says what to fix.
* `app/sheets/menu_rows.py`: turns cell values into `MenuItem` objects. Headers are matched loosely ("Stock Quantity" works) and columns may be in any order. Blank rows are ignored. A row with a bad cell, or a repeated item_id, is skipped with a warning naming the row number, so one typo does not take the whole menu offline.
* `app/sheets/menu.py`: `MenuRepository.get_menu()` caches the menu for `MENU_CACHE_SECONDS` (default 30), reads the sheet in a worker thread so the event loop is not blocked, and lets simultaneous requests share one read. `force_refresh=True` skips the cache, for the stock check right before an order is confirmed (Phase 7). `get_menu_repository()` builds the shared instance from settings.
* `scripts/seed_sample_menu.py`: fills an empty sheet with a 25 row sample menu (renames the empty `Sheet1` to `Menu`, bold frozen header, checkboxes in `available`). Refuses to touch a tab that has data unless `--overwrite` is given.
* `scripts/show_menu.py`: the milestone script. Prints every item grouped by category with price, stock, and status, read live from the sheet.

Sheet layout: tab `Menu` of the "Munshi Menu" Google Sheet, columns item_id, name, variant, category, price, stock_quantity, available. One row per sellable variant, and item_id is unique per row (for example `BIR-CHK-H` and `BIR-CHK-F` for half and full Chicken Biryani), since orders and stock updates need one key per row. The sample includes an out of stock item (Mutton Karahi Half, stock 0) and two switched off items (Malai Boti, Gulab Jamun) for testing those answers later.

Verified:
* `python -m scripts.seed_sample_menu` printed "Wrote 25 menu rows to the 'Menu' tab of 'Munshi Menu'".
* `python -m scripts.show_menu` printed all 25 items in 7 categories with the right prices, stock, and status (for example `BIR-CHK-H Chicken Biryani (Half) Rs 450 stock 20 available`, `KAR-MUT-H Mutton Karahi (Half) Rs 1,900 stock 0 OUT OF STOCK`, `BBQ-MALAI Malai Boti Rs 750 stock 12 switched off`).
* Live round trip from a scratch script: first read gave price 450 (3.5 seconds, includes signing in and opening the sheet), changed cell E2 in the sheet to 475, a read within 30 seconds still gave 450 from the cache in under a millisecond, a forced refresh gave 475 in 0.3 seconds, then E2 was set back to 450 and read back as 450.
* `pytest` passes, 106 tests (55 new: row parsing, the cache, and the setup error messages, all without network access).

How to run it again: `python -m scripts.show_menu` from the project root.

Deviations and notes:
* `variant` column added to the schema in `PHASES.md`, one row per sellable variant. Reason: order extraction returns a variant, and variants such as half and full plate usually differ in both price and stock, so each needs its own row. The sheet is a sample built for development, not a real restaurant's sheet, so its layout is ours to choose.
* The milestone uses a script, not a temporary endpoint, so the menu is not exposed over the ngrok URL.
* `scripts/seed_sample_menu.py` imports gspread directly. It is a development tool that sets up the sample sheet itself, and the app never imports it, so `app/sheets` is still the only app code that knows about Google Sheets.
* The service account is authorised with the spreadsheets scope only, not Drive, so it can reach only sheets shared with it. The Google Drive API is not enabled in the Cloud project and is not needed.
* A blank `available` cell counts as not available, the same as an unticked checkbox. A blank price or stock makes the row invalid (skipped with a warning) instead of guessing a value.
* New settings: `GOOGLE_SHEETS_MENU_TAB` (default `Menu`) and `MENU_CACHE_SECONDS` (default 30). Added `gspread` to `requirements.txt`.
* On this machine Windows Application Control blocks the compiled module of `charset_normalizer` (pulled in by `requests`), which made every gspread import print a `RequestsDependencyWarning`. Fixed by reinstalling the same version as pure Python (`pip install --force-reinstall --no-deps --no-binary charset_normalizer charset_normalizer==3.5.3`). Only needed on this machine. A normal install on the hosting server is unaffected.
* Google Cloud project `munshi-bot-515607`, service account `munshi-sheets`, key at `credentials/service_account.json` (ignored by git).

## Phase 3: Intent classification

Status: not started

## Phase 4: RAG answers for informational intents

Status: not started

## Phase 5: Order extraction and confirmation readback

Status: not started

## Phase 6: Session and cart state with Redis

Status: not started

## Phase 7: Order confirmation and stock update

Status: not started

## Phase 8: Voice note handling

Status: not started

## Phase 9: Restaurant side order notification

Status: not started

## Phase 10: Pilot readiness

Status: not started

---

Notes for whoever (or whatever) updates this file: each entry should be enough on its own for a new session to trust that a phase truly works, without needing to re run anything to confirm it. Vague entries like "done" with no detail defeat the purpose of this file.
