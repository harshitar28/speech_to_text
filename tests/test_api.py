import os

os.environ.setdefault("DATABASE_URL", "sqlite:///./test.db")
os.environ.pop("GEMINI_API_KEY", None)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


def test_crud_flow():
    with TestClient(app) as c:
        r = c.post("/api/transcriptions", json={"text": "Kal meeting hai at 5 pm", "language": "hi-en"})
        assert r.status_code == 201
        tid = r.json()["id"]

        assert c.get(f"/api/transcriptions/{tid}").json()["text"] == "Kal meeting hai at 5 pm"
        assert c.get("/api/transcriptions", params={"q": "meeting"}).json()["total"] >= 1

        r = c.put(f"/api/transcriptions/{tid}", json={"title": "Reminder"})
        assert r.json()["title"] == "Reminder"

        assert c.delete(f"/api/transcriptions/{tid}").status_code == 204
        assert c.get(f"/api/transcriptions/{tid}").status_code == 404


def test_validation_and_health():
    with TestClient(app) as c:
        assert c.post("/api/transcriptions", json={"text": ""}).status_code == 422
        assert c.get("/api/health").json()["gemini_configured"] is False
        assert c.get("/").status_code == 200


def test_ws_without_key_reports_error():
    with TestClient(app) as c:
        with c.websocket_connect("/ws/transcribe") as ws:
            assert ws.receive_json()["type"] == "error"


def test_ws_bridge_with_fake_gemini(monkeypatch):
    """Simulates Gemini Live to check audio goes up and interim/final text comes down."""
    import asyncio
    from types import SimpleNamespace as NS

    import app.live_transcriber as lt

    sent = []

    class FakeSession:
        def __init__(self):
            self.ended = asyncio.Event()

        async def send_realtime_input(self, audio=None, audio_stream_end=None):
            sent.append(audio.data if audio else "END")
            if audio_stream_end:
                self.ended.set()

        async def receive(self):
            yield NS(server_content=NS(interim_input_transcription=NS(text="namaste"), input_transcription=None))
            await self.ended.wait()
            yield NS(server_content=NS(interim_input_transcription=None, input_transcription=NS(text="Namaste, how are you?")))
            await asyncio.sleep(10)

    class FakeConnect:
        async def __aenter__(self):
            return FakeSession()

        async def __aexit__(self, *a):
            return False

    class FakeClient:
        def __init__(self, api_key):
            self.aio = NS(live=NS(connect=lambda model, config: FakeConnect()))

    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setattr(lt.genai, "Client", FakeClient)
    monkeypatch.setattr(lt, "_candidates", None)
    monkeypatch.setattr(lt, "_working_model", None)

    with TestClient(app) as c:
        with c.websocket_connect("/ws/transcribe?lang=hi-en") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_bytes(b"\x00\x01" * 1600)
            assert ws.receive_json() == {"type": "interim", "text": "namaste"}
            ws.send_text("stop")
            assert ws.receive_json() == {"type": "final", "text": "Namaste, how are you?"}
            assert ws.receive_json()["type"] == "closed"
    assert sent[0] == b"\x00\x01" * 1600 and sent[-1] == "END"


def test_falls_back_to_a_model_the_key_supports(monkeypatch):
    """If Google returns 404 for the first model, the next live model is tried."""
    from types import SimpleNamespace as NS

    import app.live_transcriber as lt

    tried = []

    class Session:
        async def send_realtime_input(self, **kw):
            pass

        async def receive(self):
            if False:
                yield

    class Connect:
        def __init__(self, model):
            self.model = model

        async def __aenter__(self):
            tried.append(self.model)
            if self.model != "gemini-live-2.5-flash-preview":
                raise RuntimeError("server rejected WebSocket connection: HTTP 404")
            return Session()

        async def __aexit__(self, *a):
            return False

    class Pager:
        def __init__(self, items):
            self.items = items

        def __aiter__(self):
            async def gen():
                for i in self.items:
                    yield i
            return gen()

    async def list_models():
        return Pager([
            NS(name="models/gemini-3.5-transcribe-live", supported_actions=["bidiGenerateContent"]),
            NS(name="models/gemini-live-2.5-flash-preview", supported_actions=["bidiGenerateContent"]),
            NS(name="models/gemini-2.5-flash", supported_actions=["generateContent"]),
        ])

    class Client:
        def __init__(self, api_key):
            self.aio = NS(live=NS(connect=lambda model, config: Connect(model)), models=NS(list=list_models))

    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setattr(lt.genai, "Client", Client)
    monkeypatch.setattr(lt, "_candidates", None)
    monkeypatch.setattr(lt, "_working_model", None)

    with TestClient(app) as c:
        with c.websocket_connect("/ws/transcribe") as ws:
            msg = ws.receive_json()
            assert msg == {"type": "ready", "model": "gemini-live-2.5-flash-preview"}
            ws.send_text("stop")
    assert tried == ["gemini-3.5-transcribe-live", "gemini-live-2.5-flash-preview"]


def test_export_csv():
    with TestClient(app) as c:
        c.post("/api/transcriptions", json={"text": "नमस्ते, export test", "title": "CSV"})
        r = c.get("/api/transcriptions/export.csv", params={"q": "export test"})
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/csv")
        body = r.content.decode("utf-8-sig")
        assert body.splitlines()[0].startswith("id,title,text")
        assert "नमस्ते, export test" in body
