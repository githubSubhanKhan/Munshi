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

Status: in progress (code built and tested locally, live WhatsApp milestone not yet run)

Built on 2026-11-21:
* `app/webhook/routes.py`: `GET /webhook` answers Meta's verification handshake. `POST /webhook` checks the signature, logs each incoming message, skips status updates and reactions, ignores repeat deliveries of the same message id, answers 200 right away and sends the reply in a background task.
* `app/webhook/parser.py`: turns Meta's payload into `IncomingMessage` (`app/models/message.py`). Nothing outside `app/webhook` sees Meta's payload shape.
* `app/webhook/client.py`: async `httpx` call to the Graph API `/{phone_number_id}/messages` endpoint. A 401 error names the likely cause (expired temporary token).
* `app/webhook/security.py`: `X-Hub-Signature-256` check.
* `app/config.py`: settings read from `.env` through `pydantic-settings`.

Verified so far:
* `pytest` passes, 46 tests (routes, parser, signature check, Graph API client against a mocked transport).
* Ran `python -m uvicorn app.main:app --port 8001` with test credentials and sent requests shaped like Meta's with curl. The handshake returned the challenge with HTTP 200, a wrong verify token got 403, a signed text message got 200 and logged `Incoming message id=wamid.SMOKE1 from=... type=text text='biryani kitne ki hai?'`, and an unsigned one got 403.

Still to do for the milestone: add `WHATSAPP_APP_SECRET` to `.env`, run ngrok, register `https://<ngrok-url>/webhook` in Meta and subscribe to `messages`, then message the test number from a phone and confirm the logged event and the reply.

Deviations and notes:
* Added a webhook signature check (not in `PHASES.md`). It needs the new `WHATSAPP_APP_SECRET` setting, and incoming events are rejected while it is empty. Reason: without it, anyone who finds the ngrok or hosting URL can post fake messages that the bot answers, and later fake orders that change stock.
* The placeholder reply echoes the received text (truncated to 200 characters) instead of being fully static, so a live test also shows the message was read correctly. Intent routing replaces it from Phase 3.
* Repeat delivery protection keeps recent message ids in process memory, so it resets on restart and only works with one worker. Move it to Redis in Phase 6.
* Added `pydantic-settings` to `requirements.txt` for reading `.env`.
* Graph API version defaults to `v27.0`, the version Meta's API Setup page showed on 2026-11-21. It can be changed with `WHATSAPP_API_VERSION`.

## Phase 2: Google Sheets connector

Status: not started

Planned change from `PHASES.md`: the sheet gets one row per sellable variant, with a `variant` column added to the schema (item id, name, variant, category, price, stock quantity, available flag). Reason: order extraction returns a variant, and variants such as half and full plate usually differ in both price and stock, so each needs its own row. The sheet is a sample built for development, not a real restaurant's sheet, so its layout is ours to choose.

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
