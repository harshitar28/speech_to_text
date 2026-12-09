import csv
import io
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket  # noqa: E402
from fastapi.responses import FileResponse, StreamingResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from sqlalchemy import func, or_, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from .db import Transcription, get_db, init_db  # noqa: E402
from .live_transcriber import current_model, list_live_models, run_session  # noqa: E402
from .schemas import TranscriptionCreate, TranscriptionOut, TranscriptionPage, TranscriptionUpdate  # noqa: E402

logging.basicConfig(level=logging.INFO)
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="Speech to Text", version="1.0.0", lifespan=lifespan)


# ---------- Pages ----------
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "gemini_configured": bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")),
        "model": current_model(),
    }


@app.get("/api/live-models")
async def live_models():
    """Diagnostic: which Gemini Live models this server's API key can use."""
    key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not key:
        return {"models": [], "error": "GEMINI_API_KEY not set"}
    from google import genai

    try:
        return {"models": await list_live_models(genai.Client(api_key=key))}
    except Exception as exc:
        return {"models": [], "error": str(exc)}


# ---------- CRUD ----------
@app.post("/api/transcriptions", response_model=TranscriptionOut, status_code=201)
def create_transcription(body: TranscriptionCreate, db: Session = Depends(get_db)):
    row = Transcription(**body.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@app.get("/api/transcriptions", response_model=TranscriptionPage)
def list_transcriptions(
    q: str | None = Query(default=None, description="Search in title/text"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    stmt = select(Transcription)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Transcription.text.ilike(like), Transcription.title.ilike(like)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(Transcription.created_at.desc()).offset(offset).limit(limit)).all()
    return {"total": total, "items": rows}


@app.get("/api/transcriptions/export.csv")
def export_csv(q: str | None = Query(default=None), db: Session = Depends(get_db)):
    """Download all (or searched) transcriptions as a CSV file that opens in Excel."""
    stmt = select(Transcription)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Transcription.text.ilike(like), Transcription.title.ilike(like)))
    rows = db.scalars(stmt.order_by(Transcription.created_at.desc())).all()

    buf = io.StringIO()
    buf.write("\ufeff")  # BOM so Excel shows Hindi (Devanagari) text correctly
    w = csv.writer(buf)
    w.writerow(["id", "title", "text", "language", "engine", "duration_seconds", "created_at", "updated_at"])
    for r in rows:
        w.writerow([r.id, r.title, r.text, r.language, r.engine, r.duration_seconds, r.created_at.isoformat(), r.updated_at.isoformat()])
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="transcriptions.csv"'},
    )


def _get_or_404(db: Session, tid: int) -> Transcription:
    row = db.get(Transcription, tid)
    if not row:
        raise HTTPException(status_code=404, detail="Transcription not found")
    return row


@app.get("/api/transcriptions/{tid}", response_model=TranscriptionOut)
def get_transcription(tid: int, db: Session = Depends(get_db)):
    return _get_or_404(db, tid)


@app.put("/api/transcriptions/{tid}", response_model=TranscriptionOut)
def update_transcription(tid: int, body: TranscriptionUpdate, db: Session = Depends(get_db)):
    row = _get_or_404(db, tid)
    for k, v in body.model_dump(exclude_unset=True, exclude_none=True).items():
        setattr(row, k, v)
    db.commit()
    db.refresh(row)
    return row


@app.delete("/api/transcriptions/{tid}", status_code=204)
def delete_transcription(tid: int, db: Session = Depends(get_db)):
    row = _get_or_404(db, tid)
    db.delete(row)
    db.commit()


# ---------- Real-time transcription ----------
@app.websocket("/ws/transcribe")
async def ws_transcribe(ws: WebSocket, lang: str = "auto"):
    await ws.accept()
    await run_session(ws, lang)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
