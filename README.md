# Speech to Text — Real-time Multilingual Transcription

Speak in Hindi, English or a mix of both (Hinglish) and watch the words appear live. Every transcription can be saved to PostgreSQL and managed from a dashboard (create, read, update, delete, search).

**Live demo:** https://speech-to-text-utiy.onrender.com  
_(Free Render plan: the first load can take up to a minute while the server wakes up.)_

![Speech to Text dashboard](docs/screenshot.png)

## Features
- **Real-time streaming transcription** with the Gemini Live API, including interim (live) and final text. The server asks Google which live models the API key supports and picks the best one automatically (preferring `gemini-3.5-transcribe-live`).
- **Multilingual / code-switching:** auto language detection, or a Hindi + English hint.
- **Fallback engine:** the browser's built-in Web Speech API (`hi-IN`), so the app still works without an API key.
- **Dashboard with full CRUD** backed by PostgreSQL: save, list with search and pagination, edit, delete.
- **Text to Speech:** play any transcription back using the browser's free built-in speech synthesis.
- REST API docs are generated automatically at `/docs` (Swagger).

## Architecture
```
Browser mic ──► AudioWorklet (16 kHz, 16-bit PCM, 100 ms chunks)
            ──► WebSocket /ws/transcribe ──► FastAPI ──► Gemini Live API
Browser    ◄── {"type":"interim"|"final", "text"} ◄────────┘
Dashboard  ◄──► REST /api/transcriptions ◄──► PostgreSQL
```
The API key stays on the server and is never sent to the browser.

## Tech stack
Python 3.12 · FastAPI · WebSockets · SQLAlchemy 2 · PostgreSQL (SQLite for quick local runs) · google-genai SDK · Vanilla JS · Docker

## API
| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/api/transcriptions` | Create |
| GET | `/api/transcriptions?q=&limit=&offset=` | List / search |
| GET | `/api/transcriptions/{id}` | Read one |
| PUT | `/api/transcriptions/{id}` | Update title/text/language |
| DELETE | `/api/transcriptions/{id}` | Delete |
| WS | `/ws/transcribe?lang=auto\|hi-en\|en-IN\|hi-IN` | Stream PCM audio, receive text |
| GET | `/api/health` | Status + whether Gemini is configured |
| GET | `/api/live-models` | Diagnostic: Gemini Live models available to the API key |

## Run locally
```bash
cp .env.example .env          # add GEMINI_API_KEY (free: https://aistudio.google.com/apikey)
docker compose up --build     # app + PostgreSQL on http://localhost:8000
```
Without Docker:
```bash
pip install -r requirements-dev.txt
uvicorn app.main:app --reload   # uses SQLite if DATABASE_URL is not set
pytest                          # API, validation and WebSocket bridge tests
```
Microphone access needs `localhost` or HTTPS.

## Deploy (Render, free)
1. Push this repo to GitHub.
2. On Render: **New → Blueprint** → choose the repo. `render.yaml` creates the web service and a PostgreSQL database.
3. Set `GEMINI_API_KEY` in the service's environment and deploy.

## Notes and trade-offs
- Gemini Live was chosen for streaming quality on mixed Hindi-English speech. For a fully self-hosted option, the WebSocket bridge in `app/live_transcriber.py` is the only file to swap (for example, faster-whisper or Vosk).
- Gemini live-transcription sessions are limited to about 10 minutes each.
