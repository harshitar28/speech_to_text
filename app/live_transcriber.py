"""Bridge between the browser WebSocket and the Gemini Live API.

Browser  --(16 kHz 16-bit PCM binary frames)-->  FastAPI  --(send_realtime_input)-->  Gemini Live
Browser  <--(JSON: interim / final text)--------  FastAPI  <--(server_content)---------  Gemini Live
"""
import asyncio
import logging
import os

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

log = logging.getLogger("live")

MODEL = os.getenv("GEMINI_LIVE_MODEL", "gemini-3.5-transcribe-live")
AUDIO_MIME = "audio/pcm;rate=16000"


def _build_config(language: str) -> types.LiveConnectConfig:
    # Empty list => automatic language detection, incl. code-switching (Hindi + English)
    codes: list[str] = []
    if language == "hi-en":
        codes = ["hi-IN", "en-IN"]
    elif language not in ("", "auto"):
        codes = [language]
    return types.LiveConnectConfig(
        response_modalities=["TEXT"],
        input_audio_transcription=types.AudioTranscriptionConfig(language_codes=codes),
    )


async def run_session(ws: WebSocket, language: str) -> None:
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        await ws.send_json({"type": "error", "message": "Server has no GEMINI_API_KEY. Use the Browser engine or set the key."})
        await ws.close()
        return

    client = genai.Client(api_key=api_key)
    try:
        async with client.aio.live.connect(model=MODEL, config=_build_config(language)) as session:
            await ws.send_json({"type": "ready", "model": MODEL})
            stopped, flushed = asyncio.Event(), asyncio.Event()
            uplink = asyncio.create_task(_pump_audio(ws, session, stopped))
            downlink = asyncio.create_task(_pump_text(ws, session, stopped, flushed))
            done, pending = await asyncio.wait({uplink, downlink}, return_when=asyncio.FIRST_COMPLETED)
            if uplink in done:
                # Client said stop: give Gemini a moment to flush the final transcript.
                try:
                    await asyncio.wait_for(flushed.wait(), timeout=3)
                except (asyncio.TimeoutError, Exception):
                    pass
            for t in pending:
                t.cancel()
    except WebSocketDisconnect:
        return
    except Exception as exc:  # surface API errors (bad key, model name, quota) to the UI
        log.exception("Gemini Live session failed")
        try:
            await ws.send_json({"type": "error", "message": f"Gemini Live error: {exc}"})
        except Exception:
            pass
    try:
        await ws.send_json({"type": "closed"})
        await ws.close()
    except Exception:
        pass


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
