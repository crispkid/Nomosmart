"""Stored embedding vectors: float32 values, binary packing and checksums (CHG-602 VEC602-001).

Every vector is reduced to float32 as soon as it leaves the provider (``normalize_vector``):
OpenSearch ``knn_vector`` fields store and compare float32, so nothing a search can see is lost.
The database keeps the vector as big-endian float32 bytes (4 bytes per dimension); the checksum is
the SHA256 of those bytes. Big-endian matches PostgreSQL ``float4send``, which V081 uses to convert
the earlier JSONB vectors.
"""
from __future__ import annotations

import hashlib
import math
import struct
from typing import Any, Sequence


def _float32(value: float) -> float:
    return struct.unpack(">f", struct.pack(">f", value))[0]


def normalize_vector(values: Sequence[Any]) -> list[float]:
    """Return the vector as float32 values with ``-0.0`` replaced by ``0.0`` (identical for similarity)."""
    result = []
    for value in values:
        number = _float32(float(value))
        result.append(0.0 if number == 0.0 else number)
    return result


def pack_vector(values: Sequence[Any]) -> bytes:
    return struct.pack(f">{len(values)}f", *normalize_vector(values))


def unpack_vector(data: bytes | memoryview) -> list[float]:
    raw = bytes(data)
    if len(raw) % 4:
        raise ValueError("vector_bytes_length")
    return list(struct.unpack(f">{len(raw) // 4}f", raw))


def vector_checksum(vector: Sequence[Any]) -> str:
    return hashlib.sha256(pack_vector(vector)).hexdigest()


def stored_vector_matches(vector: Sequence[Any], expected: str | None) -> bool:
    """True when ``vector`` (as read back from the database) has checksum ``expected``."""
    return bool(expected) and all(math.isfinite(value) for value in vector) and vector_checksum(vector) == expected


def vectors_equal(left: Any, right: Any) -> bool:
    """Compare two vectors at float32 precision (CHG-602 D602-03).

    Index documents written before CHG-602 hold the provider's double values in ``_source``.
    """
    if not isinstance(left, list) or not isinstance(right, list) or len(left) != len(right):
        return False
    try:
        return normalize_vector(left) == normalize_vector(right)
    except (TypeError, ValueError, OverflowError):
        return False
