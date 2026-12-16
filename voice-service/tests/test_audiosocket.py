"""AudioSocket protocol and whole calls over a real TCP socket (fake models)."""

import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient

from app.audiosocket import FRAME_BYTES, HEADER, Kind, ProtocolError, encode_frame, parse_uuid, read_frame
from app.config import Settings
from app.main import create_app
from app.session import BUSY_MESSAGE
from conftest import FakeSTT, ScriptedLLM, fake_manager, silence, to_frames, tone


def read_bytes(data: bytes):
    async def go():
        r = asyncio.StreamReader()
        r.feed_data(data)
        r.feed_eof()
        return await read_frame(r)

    return asyncio.run(go())


def test_frame_roundtrip():
    payload = bytes(range(256)) + bytes(64)
    raw = encode_frame(Kind.AUDIO_SLIN, payload)
    assert raw[:3] == HEADER.pack(0x10, 320)
    frame = read_bytes(raw)
    assert frame.kind == Kind.AUDIO_SLIN and frame.payload == payload


def test_eof_and_truncation():
    assert read_bytes(b"") is None
    with pytest.raises(ProtocolError):
        read_bytes(b"\x10\x01")  # truncated header
    with pytest.raises(ProtocolError):
        read_bytes(b"\x10\x01\x40" + b"\x00" * 10)  # truncated payload


def test_parse_uuid():
    u = uuid.uuid4()
    assert parse_uuid(u.bytes) == u
    with pytest.raises(ProtocolError):
        parse_uuid(b"short")


def run_with_server(call, settings: Settings | None = None, stt: FakeSTT | None = None):
    """Start the AudioSocket server with fake models, run `call(port)` against it."""
    settings = settings or Settings()

    async def go():
        manager = fake_manager(settings, ScriptedLLM(["Hello there."]).client(settings), stt=stt)
        server = await asyncio.start_server(manager.handle_connection, "127.0.0.1", 0)
        try:
            return await call(server.sockets[0].getsockname()[1]), manager
        finally:
            server.close()
            await server.wait_closed()
            await manager.llm.aclose()

    return asyncio.run(go())


def test_call_end_to_end(caplog):
    """Like Asterisk: UUID, caller speech in real time, the spoken reply comes back, then hangup."""
    caplog.set_level("INFO")

    async def call(port):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(encode_frame(Kind.UUID, uuid.uuid4().bytes))
        received = []

        async def collect():
            while (f := await read_frame(reader)) is not None:
                received.append(f)

        collector = asyncio.create_task(collect())
        for frame in to_frames(tone(400) + silence(1500)):
            writer.write(encode_frame(Kind.AUDIO_SLIN, frame))
            await writer.drain()
            await asyncio.sleep(0.02)
        writer.write(encode_frame(Kind.HANGUP))
        await writer.drain()
        await asyncio.wait_for(collector, 5)
        writer.close()
        return received

    received, manager = run_with_server(call, stt=FakeSTT(["hi"]))
    audio = [f for f in received if f.kind == Kind.AUDIO_SLIN]
    assert audio and all(len(f.payload) == FRAME_BYTES for f in audio)
    assert manager.total_calls == 1 and not manager.active
    end = [r.message for r in caplog.records if r.message.startswith("call end")]
    assert end and "reason=hangup" in end[0] and "turns=1" in end[0]


def test_idle_timeout_sends_hangup():
    async def call(port):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(encode_frame(Kind.UUID, uuid.uuid4().bytes))
        await writer.drain()
        frame = await asyncio.wait_for(read_frame(reader), 2)
        writer.close()
        return frame

    frame, _ = run_with_server(call, Settings(idle_timeout_s=0.2))
    assert frame.kind == Kind.HANGUP


def test_rejects_missing_uuid(caplog):
    async def call(port):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(encode_frame(Kind.AUDIO_SLIN, bytes(FRAME_BYTES)))
        await writer.drain()
        result = await asyncio.wait_for(read_frame(reader), 2)
        writer.close()
        return result

    result, manager = run_with_server(call)
    assert result is None and manager.total_calls == 0
    assert any("call rejected" in r.message for r in caplog.records)


def test_health_endpoint():
    s = Settings(audiosocket_bind_host="127.0.0.1", audiosocket_bind_port=0)
    with TestClient(create_app(s, fake_manager(s, ScriptedLLM([""]).client(s)))) as client:
        body = client.get("/health").json()
    assert body == {"status": "ok", "llm_ok": True, "rag_ok": None, "active_calls": 0, "total_calls": 0}


def test_extra_call_hears_busy_and_hangs_up(caplog):
    """The call already in the pipeline is left alone. The next one hears the busy line and is hung up."""
    caplog.set_level("INFO")
    settings = Settings(max_concurrent_calls=1, idle_timeout_s=3)
    llm = ScriptedLLM(["Hello there."])

    async def go():
        tts_calls = []
        manager = fake_manager(settings, llm.client(settings))
        original = manager.tts.synthesize

        def record(text, language):
            tts_calls.append((text, language))
            return original(text, language)

        manager.tts.synthesize = record
        server = await asyncio.start_server(manager.handle_connection, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        first = second = None
        try:
            first = await asyncio.open_connection("127.0.0.1", port)
            first[1].write(encode_frame(Kind.UUID, uuid.uuid4().bytes))
            await first[1].drain()
            for _ in range(50):
                if manager.live_calls == 1:
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError("first call was not admitted")

            second = await asyncio.open_connection("127.0.0.1", port)
            second[1].write(encode_frame(Kind.UUID, uuid.uuid4().bytes))
            await second[1].drain()
            got = []
            while True:
                frame = await asyncio.wait_for(read_frame(second[0]), 5)
                if frame is None or frame.kind == Kind.HANGUP:
                    if frame is not None:
                        got.append(frame)
                    break
                got.append(frame)
            still_held = manager.live_calls
            return got, tts_calls, still_held
        finally:
            for pair in (first, second):
                if pair is not None:
                    pair[1].close()
            server.close()
            await server.wait_closed()
            if manager.active:
                await asyncio.wait(manager.active, timeout=2)
            await manager.llm.aclose()
            manager.stt_executor.shutdown(wait=False, cancel_futures=True)
            manager.tts_executor.shutdown(wait=False, cancel_futures=True)

    got, tts_calls, still_held = asyncio.run(go())
    audio = [f for f in got if f.kind == Kind.AUDIO_SLIN]
    assert audio and all(len(f.payload) == FRAME_BYTES for f in audio)
    assert got[-1].kind == Kind.HANGUP
    assert tts_calls == [(BUSY_MESSAGE, "en")]
    assert llm.requests == []  # the busy call never entered the pipeline
    assert still_held == 1
    assert any("reason=busy" in r.message for r in caplog.records)
