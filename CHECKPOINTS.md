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

Status: not started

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
