"""AudioSocket protocol (Asterisk app_audiosocket).

Every message is: 1 byte kind | 2 bytes payload length (big-endian) | payload.
Audio (kind 0x10) is signed linear PCM, 8 kHz, 16-bit little-endian, mono, sent as 20 ms frames.
"""

from __future__ import annotations

import asyncio
import struct
import uuid
from dataclasses import dataclass
from enum import IntEnum

SAMPLE_RATE_HZ = 8000
SAMPLE_WIDTH_BYTES = 2
FRAME_MS = 20
FRAME_BYTES = SAMPLE_RATE_HZ * FRAME_MS // 1000 * SAMPLE_WIDTH_BYTES  # 320

HEADER = struct.Struct(">BH")
MAX_PAYLOAD = 0xFFFF


class Kind(IntEnum):
    HANGUP = 0x00
    UUID = 0x01
    DTMF = 0x03
    AUDIO_SLIN = 0x10  # 8 kHz slin, the only audio format we accept
    ERROR = 0xFF


class ProtocolError(Exception):
    """The peer sent something that is not valid AudioSocket."""


@dataclass(frozen=True, slots=True)
class Frame:
    kind: int
    payload: bytes


async def read_frame(reader: asyncio.StreamReader) -> Frame | None:
    """Read one frame. Returns None on a clean EOF between frames; raises ProtocolError mid-frame."""
    try:
        header = await reader.readexactly(HEADER.size)
    except asyncio.IncompleteReadError as exc:
        if not exc.partial:
            return None
        raise ProtocolError("connection closed in the middle of a frame header") from exc

    kind, length = HEADER.unpack(header)
    try:
        payload = await reader.readexactly(length) if length else b""
    except asyncio.IncompleteReadError as exc:
        raise ProtocolError(f"connection closed after {len(exc.partial)}/{length} payload bytes") from exc
    return Frame(kind, payload)


def encode_frame(kind: int, payload: bytes = b"") -> bytes:
    """Build one frame (header + payload)."""
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload too large: {len(payload)} bytes")
    return HEADER.pack(kind, len(payload)) + payload


def parse_uuid(payload: bytes) -> uuid.UUID:
    """The first frame of every call carries the call's 16-byte UUID."""
    if len(payload) != 16:
        raise ProtocolError(f"UUID frame must be 16 bytes, got {len(payload)}")
    return uuid.UUID(bytes=payload)
