"""Stateless relay for the optional Francisca voice; no request content logging."""
import asyncio
import hashlib
import hmac
import secrets
import os
import re
import time
from collections import OrderedDict, deque

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
import edge_tts

MAX_BODY = 32 * 1024
MAX_AUDIO = 4 * 1024 * 1024
BODY_TIMEOUT = 5
SYNTHESIS_TIMEOUT = 15
WINDOW = 60
CLIENT_LIMIT = 60
GLOBAL_LIMIT = 180
MAX_CLIENTS = 2048
MAX_CONCURRENT = 4
DEFAULT_ORIGINS = (
    "https://jornada-de-bia-piloto.onrender.com",
    "https://rafaelrmayer.github.io",
)
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def allowed_origins():
    # A wildcard never authorizes arbitrary browser origins. Additional official
    # origins must be configured explicitly, including the final store URL.
    configured = os.getenv("TTS_ALLOWED_ORIGINS", "")
    origins = [value.strip().rstrip("/") for value in configured.split(",")]
    origins = [value for value in origins if re.fullmatch(r"https://[A-Za-z0-9.-]+(?::\d+)?", value)]
    return list(dict.fromkeys(origins or DEFAULT_ORIGINS))


class BodyLimit:
    """Limit the entire streamed request, including chunked uploads, before JSON parsing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != "/api/tts" or scope["method"] != "POST":
            return await self.app(scope, receive, send)

        async def reject(status, message):
            await JSONResponse({"detail": message}, status_code=status, headers=NO_STORE)(scope, receive, send)

        for name, value in scope["headers"]:
            if name == b"content-length":
                try:
                    length = int(value)
                    if length < 0:
                        raise ValueError()
                except ValueError:
                    return await reject(400, "Requisição inválida.")
                if length > MAX_BODY:
                    return await reject(413, "Requisição muito grande.")

        async def read():
            body = bytearray()
            while True:
                event = await receive()
                if event["type"] == "http.disconnect":
                    return None
                body.extend(event.get("body", b""))
                if len(body) > MAX_BODY:
                    raise OverflowError()
                if not event.get("more_body", False):
                    return bytes(body)

        try:
            body = await asyncio.wait_for(read(), BODY_TIMEOUT)
        except asyncio.TimeoutError:
            return await reject(408, "Tempo de envio excedido.")
        except OverflowError:
            return await reject(413, "Requisição muito grande.")
        if body is None:
            return
        replayed = False

        async def replay():
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)


class Admission:
    """Bounded, in-memory request counters; timestamps only, no text or audio."""

    def __init__(self):
        self.clients = OrderedDict()
        self.secret = secrets.token_bytes(32)
        self.total = deque()
        self.active = 0

    def admit(self, client, now=None):
        now = time.monotonic() if now is None else now
        # Keyed, process-local digest; avoid retaining raw IP in counters.
        client = hmac.new(self.secret, client.encode(), hashlib.sha256).digest()
        cutoff = now - WINDOW
        while self.total and self.total[0] <= cutoff:
            self.total.popleft()
        # Ordered by last accepted call, hence idle entries can be swept cheaply.
        while self.clients:
            _, oldest = next(iter(self.clients.items()))
            if oldest[-1] > cutoff:
                break
            self.clients.popitem(last=False)
        if len(self.total) >= GLOBAL_LIMIT or self.active >= MAX_CONCURRENT:
            return False
        recent = self.clients.get(client)
        if recent is None:
            if len(self.clients) >= MAX_CLIENTS:
                return False
            recent = self.clients[client] = deque()
        while recent and recent[0] <= cutoff:
            recent.popleft()
        if len(recent) >= CLIENT_LIMIT:
            return False
        recent.append(now)
        self.clients.move_to_end(client)
        self.total.append(now)
        self.active += 1
        return True

    def release(self):
        self.active -= 1


admission = Admission()
app = FastAPI(title="Jornada de Bia - Edge TTS relay", version="1.1.0")
app.add_middleware(BodyLimit)
app.add_middleware(CORSMiddleware, allow_origins=allowed_origins(),
                   allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Content-Type", "Accept"])


class TTSRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1200)
    voice: str = Field(default="pt-BR-FranciscaNeural", max_length=100)
    rate: int = Field(default=-8, ge=-50, le=50)
    pitch: int = Field(default=0, ge=-50, le=50)


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    # Do not echo submitted text or malformed JSON in validation responses.
    return JSONResponse({"detail": "Parâmetros de voz inválidos."}, status_code=422, headers=NO_STORE)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "edge-tts-relay"}


async def render_audio(payload, text):
    communicate = edge_tts.Communicate(
        text, payload.voice, rate=f"{payload.rate:+d}%", pitch=f"{payload.pitch:+d}Hz")
    audio = bytearray()
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio":
            data = chunk["data"]
            if len(audio) + len(data) > MAX_AUDIO:
                raise RuntimeError("Audio limit")
            audio.extend(data)
    if not audio:
        raise RuntimeError("Empty audio")
    return bytes(audio)


@app.post("/api/tts")
async def synthesize(payload: TTSRequest, request: Request):
    text = payload.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="O texto não pode ficar vazio.", headers=NO_STORE)
    if not re.fullmatch(r"pt-BR-[A-Za-z]+(?:Multilingual)?Neural", payload.voice):
        raise HTTPException(status_code=400, detail="Voz não permitida. Use uma voz pt-BR Neural.", headers=NO_STORE)

    # Use the ASGI peer, not arbitrary X-Forwarded-For from a caller. With
    # a reverse proxy, per-IP limits may apply to a shared proxy/NAT.
    client = request.client.host if request.client else "unknown"
    if not admission.admit(client):
        raise HTTPException(status_code=429, detail="Voz online temporariamente ocupada. Use a voz local.",
                            headers={**NO_STORE, "Retry-After": "5"})
    try:
        audio = await asyncio.wait_for(render_audio(payload, text), SYNTHESIS_TIMEOUT)
        return Response(content=audio, media_type="audio/mpeg", headers=NO_STORE)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="Tempo de voz online excedido.", headers=NO_STORE) from None
    except Exception:
        raise HTTPException(status_code=502, detail="Não foi possível gerar a voz online. Tente novamente.",
                            headers=NO_STORE) from None
    finally:
        admission.release()
