# NanoGPTWin

A Windows desktop chat client for the [nano-gpt.com](https://nano-gpt.com) API. Pure
Python + customtkinter — no Electron, no browser engine. Ships as a single `.exe`.

![Python](https://img.shields.io/badge/python-3.11%2B-blue) ![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-lightgrey)

## Features

- Streaming replies, rendered token-by-token, with a **Stop** button that aborts mid-response
- All 648 models from the API, with a live search box and plan-included models marked `*`
- Fenced code blocks rendered in monospace with a per-block **Copy** button
- System prompt, temperature, and max-tokens controls; conversation capped to the last 20 turns
- API key stored in the **Windows Credential Manager** via `keyring` — never written to a file
- Dark/light themes; window size, model, and settings persist between launches

## Requirements

- Windows 10/11
- Python 3.11+ (only to run from source or build — the packaged `.exe` needs nothing installed)
- A nano-gpt.com API key

## Run from source

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

## Build the executable

```bat
build.bat
```

Produces `dist\NanoGPTWin.exe` (~21 MB, single file, no console window). The build
uses the project's `.venv` when one is present.

## First launch

The app prompts for an API key and offers a **Test Key** button, which validates against
`POST /api/check-balance` and reports your balance. Note that `GET /api/v1/models` is
*unauthenticated*, so it cannot be used to check a key — an invalid key would still
return the full model list.

## Subscription-only keys

If your API key is set to subscription-only billing, models outside your plan return
HTTP 429 with code `api_key_usd_limit`. The app detects this, explains it, and switches
the model list to plan-included entries only. Tick **Plan-included only** up front to
avoid the round-trip.

Accounts with PII redaction enabled as an API-key default also need a `redaction: false`
header on every request, or chat calls fail with HTTP 403. The client sends it.

## Layout

```
main.py              Entry point; DPI awareness, top-level error handling
api/client.py        HTTP + SSE streaming, typed error hierarchy
config/manager.py    keyring credential storage, JSON settings I/O
ui/app.py            Window, layout, worker threads, queue pump
ui/sidebar.py        Model picker, filters, generation controls
ui/chat_view.py      Scrollable transcript, message bubbles, code blocks
ui/dialogs.py        API key modal, toasts
utils/logger.py      Rotating file log
```

Settings and logs live in `%LOCALAPPDATA%\NanoGPTWin\`.
