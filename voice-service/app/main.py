"""Voice service entry point: the AudioSocket server (calls) and a FastAPI /health endpoint, in one process."""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from .config import Settings, get_settings
from .llm import LLMClient
from .rag import RagClient
from .session import CallManager

log = logging.getLogger("voice.service")


def configure_logging(level: str) -> None:
    logging.basicConfig(level=level.upper(), datefmt="%H:%M:%S",
                        format="%(asctime)s.%(msecs)03d %(levelname)-5s %(name)-12s %(message)s")
    for noisy in ("faster_whisper", "httpx", "huggingface_hub", "kokoro_onnx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("phonemizer").setLevel(logging.ERROR)  # harmless espeak warning on most sentences


async def build_manager(settings: Settings) -> CallManager:
    """Load every model once (downloading on first run) and wait for the LLM server."""
    from .stt import Transcriber
    from .tts import KokoroTTS
    from .vad import SileroVad

    transcriber = await asyncio.to_thread(Transcriber, settings)
    tts = await asyncio.to_thread(KokoroTTS, settings)
    llm = LLMClient(settings)
    for _ in range(120):  # llama-server may still be loading the model onto the GPU
        if await llm.health():
            log.info("llm ready url=%s model=%s", settings.llm_base_url, settings.llm_model_name)
            break
        await asyncio.sleep(1)
    else:
        log.warning("LLM at %s not healthy yet; callers get a fallback reply until it is", settings.llm_base_url)
    rag = RagClient(settings)
    if not rag.enabled:
        log.warning("RAG off: RAG_URL is not set, so calls get no knowledge-base answers")
    elif await rag.health():
        log.info("rag ready url=%s collection=%s top_k=%d timeout=%.1fs", settings.rag_url,
                 settings.rag_collection, settings.rag_top_k, settings.rag_timeout_s)
    else:  # not fatal: each turn tries again, and answers without the knowledge base while it fails
        log.warning("rag NOT reachable at %s or collection %r missing; turns answer without it until it is",
                    settings.rag_url, settings.rag_collection)
    return CallManager(
        settings, SileroVad(), transcriber, ThreadPoolExecutor(1, thread_name_prefix="stt"),
        llm, tts, ThreadPoolExecutor(1, thread_name_prefix="tts"), rag,
    )


def create_app(settings: Settings | None = None, manager: CallManager | None = None) -> FastAPI:
    """The FastAPI app; its lifespan runs the AudioSocket server. Tests pass a ready-made `manager`."""
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        m = app.state.manager = manager or await build_manager(settings)
        server = await asyncio.start_server(m.handle_connection, settings.audiosocket_bind_host,
                                            settings.audiosocket_bind_port)
        log.info("AudioSocket server listening on %s:%d", settings.audiosocket_bind_host, settings.audiosocket_bind_port)
        try:
            yield
        finally:
            server.close()
            for task in list(m.active):
                task.cancel()
            await asyncio.gather(*m.active, return_exceptions=True)
            await server.wait_closed()
            for ex in (m.stt_executor, m.tts_executor):
                ex.shutdown(wait=False, cancel_futures=True)
            await m.llm.aclose()
            if m.rag is not None:
                await m.rag.aclose()
            log.info("AudioSocket server stopped")

    app = FastAPI(title="voice-service", lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict:
        m: CallManager = app.state.manager
        rag_ok = await m.rag.health() if m.rag is not None and m.rag.enabled else None
        return {"status": "ok", "llm_ok": await m.llm.health(), "rag_ok": rag_ok, "active_calls": len(m.active),
                "total_calls": m.total_calls}

    return app


def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    try:  # before the slow model loading, so a bad prompt file shows up at once
        log.info("system prompt file=%s chars=%d", settings.llm_system_prompt_file, len(settings.llm_system_prompt))
    except ValueError as e:
        raise SystemExit(f"ERROR: {e}") from None
    uvicorn.run(create_app(settings), host=settings.http_bind_host, port=settings.http_bind_port,
                log_level=settings.log_level.lower(), access_log=False)
