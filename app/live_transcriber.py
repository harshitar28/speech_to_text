"""Bridge between the browser WebSocket and the Gemini Live API.

Browser  --(16 kHz 16-bit PCM binary frames)-->  FastAPI  --(send_realtime_input)-->  Gemini Live
Browser  <--(JSON: interim / final text)--------  FastAPI  <--(server_content)---------  Gemini Live

Live model names change often and differ per API key, so the server asks Google which
live models this key can use and tries them in order of preference.
"""
import asyncio
import logging
import os

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

log = logging.getLogger("live")

PREFERRED_MODELS = [
    m
    for m in [
        os.getenv("GEMINI_LIVE_MODEL", "").strip(),
        "gemini-3.5-transcribe-live",
        "gemini-live-2.5-flash-preview",
        "gemini-2.5-flash-native-audio-preview-12-2025",
        "gemini-2.5-flash-native-audio-preview-09-2025",
        "gemini-2.5-flash-native-audio-latest",
        "gemini-2.0-flash-live-001",
    ]
    if m
]
AUDIO_MIME = "audio/pcm;rate=16000"

_working_model: str | None = None  # remembered after the first successful session
_candidates: list[str] | None = None


def _api_key() -> str | None:
    return os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")


def current_model() -> str:
    return _working_model or (PREFERRED_MODELS[0] if PREFERRED_MODELS else "auto")


async def list_live_models(client: genai.Client) -> list[str]:
    """Models this API key can use with the Live (bidiGenerateContent) API."""
    names = []
    async for m in await client.aio.models.list():
        if "bidiGenerateContent" in (m.supported_actions or []):
            names.append(m.name.removeprefix("models/"))
    return names


async def _model_candidates(client: genai.Client) -> list[str]:
    global _candidates
    if _candidates is None:
        try:
            available = await list_live_models(client)
            log.info("Live models for this key: %s", available)
            ordered = [m for m in PREFERRED_MODELS if m in available]
            # any other live models, transcription-capable ones first
            rest = sorted((m for m in available if m not in ordered), key=lambda m: ("transcribe" not in m, m))
            _candidates = ordered + rest or PREFERRED_MODELS
        except Exception:
            log.exception("Could not list models; using defaults")
            return PREFERRED_MODELS
    if _working_model and _working_model in _candidates:
        return [_working_model] + [m for m in _candidates if m != _working_model]
    return _candidates


def _build_config(model: str, language: str) -> types.LiveConnectConfig:
    # Empty list => automatic language detection, incl. code-switching (Hindi + English)
    codes: list[str] = []
    if language == "hi-en":
        codes = ["hi-IN", "en-IN"]
    elif language not in ("", "auto"):
        codes = [language]
    # Native-audio models only accept AUDIO output; we simply ignore the audio they send.
    modality = "AUDIO" if "native-audio" in model else "TEXT"
    return types.LiveConnectConfig(
        response_modalities=[modality],
        input_audio_transcription=types.AudioTranscriptionConfig(language_codes=codes),
        system_instruction="You are a silent transcriber. Do not reply to the user.",
    )


async def run_session(ws: WebSocket, language: str) -> None:
    global _working_model
    api_key = _api_key()
    if not api_key:
        await ws.send_json({"type": "error", "message": "Server has no GEMINI_API_KEY. Use the Browser engine or set the key."})
        await ws.close()
        return

    client = genai.Client(api_key=api_key)
    errors: list[str] = []
    ok = False
    for model in await _model_candidates(client):
        started = False
        try:
            async with client.aio.live.connect(model=model, config=_build_config(model, language)) as session:
                started = True
                _working_model = model
                await ws.send_json({"type": "ready", "model": model})
                await _bridge(ws, session)
            ok = True
            break
        except WebSocketDisconnect:
            return
        except Exception as exc:
            if started:  # failed mid-session: report it, don't try other models
                log.exception("Gemini Live session failed on %s", model)
                errors = [f"{model}: {exc}"]
                break
            log.warning("Model %s not usable: %s", model, exc)
            errors.append(f"{model}: {exc}")

    try:
        if not ok:
            detail = " | ".join(errors[-3:]) or "no live models available for this API key"
            await ws.send_json({"type": "error", "message": f"Gemini Live error: {detail}"})
        await ws.send_json({"type": "closed"})
        await ws.close()
    except Exception:
        pass


async def _bridge(ws: WebSocket, session) -> None:
    stopped, flushed = asyncio.Event(), asyncio.Event()
    uplink = asyncio.create_task(_pump_audio(ws, session, stopped))
    downlink = asyncio.create_task(_pump_text(ws, session, stopped, flushed))
    done, pending = await asyncio.wait({uplink, downlink}, return_when=asyncio.FIRST_COMPLETED)
    if uplink in done:
        # Client said stop: give Gemini a moment to flush the final transcript.
        try:
            await asyncio.wait_for(flushed.wait(), timeout=3)
        except asyncio.TimeoutError:
            pass
    for t in pending:
        t.cancel()
    for t in done:
        if t.exception() and not isinstance(t.exception(), WebSocketDisconnect):
            raise t.exception()


async def _pump_audio(ws: WebSocket, session, stopped: asyncio.Event) -> None:
    while True:
        msg = await ws.receive()
        if msg.get("type") == "websocket.disconnect":
            return
        if msg.get("bytes"):
            await session.send_realtime_input(audio=types.Blob(data=msg["bytes"], mime_type=AUDIO_MIME))
        elif msg.get("text") == "stop":
            stopped.set()
            await session.send_realtime_input(audio_stream_end=True)
            return


async def _pump_text(ws: WebSocket, session, stopped: asyncio.Event, flushed: asyncio.Event) -> None:
    # session.receive() yields until a turn completes, so loop to keep the stream open.
    while True:
        async for resp in session.receive():
            sc = resp.server_content
            if not sc:
                continue
            interim = getattr(sc, "interim_input_transcription", None)
            if interim and interim.text:
                await ws.send_json({"type": "interim", "text": interim.text})
            final = sc.input_transcription
            if final and final.text:
                await ws.send_json({"type": "final", "text": final.text})
                if stopped.is_set():
                    flushed.set()  # final transcript after stop => we can close early
        await asyncio.sleep(0.01)  # turn ended; yield to the event loop before listening again
