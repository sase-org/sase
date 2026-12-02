"""Best-effort protobuf wire decoding for Antigravity trajectory payloads."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

_MAX_PROTO_DEPTH = 5
_MAX_PROTO_FIELDS = 400
_MAX_STRING_BYTES = 128 * 1024


def payload_strings(payload: bytes) -> list[str]:
    fields = _decode_wire_fields(payload, depth=0)
    strings: list[str] = []
    _collect_wire_strings(fields, strings)
    return _dedupe_strings(strings)


@dataclass(frozen=True)
class _WireField:
    number: int
    wire_type: int
    value: int | bytes
    children: tuple[_WireField, ...] = ()
    text: str | None = None


def _decode_wire_fields(payload: bytes, *, depth: int) -> tuple[_WireField, ...]:
    if depth > _MAX_PROTO_DEPTH or not payload:
        return ()

    pos = 0
    fields: list[_WireField] = []
    try:
        while pos < len(payload) and len(fields) < _MAX_PROTO_FIELDS:
            key, pos = _read_varint(payload, pos)
            field_number = key >> 3
            wire_type = key & 0x07
            if field_number <= 0:
                return ()

            if wire_type == 0:
                value, pos = _read_varint(payload, pos)
                fields.append(_WireField(field_number, wire_type, value))
            elif wire_type == 1:
                if pos + 8 > len(payload):
                    return ()
                fixed64_value = payload[pos : pos + 8]
                pos += 8
                fields.append(_WireField(field_number, wire_type, fixed64_value))
            elif wire_type == 2:
                length, pos = _read_varint(payload, pos)
                if length < 0 or pos + length > len(payload):
                    return ()
                blob = payload[pos : pos + length]
                pos += length
                text = _decode_printable_text(blob)
                children = _decode_wire_fields(blob, depth=depth + 1)
                fields.append(
                    _WireField(
                        field_number,
                        wire_type,
                        blob,
                        children=children,
                        text=text,
                    )
                )
            elif wire_type == 5:
                if pos + 4 > len(payload):
                    return ()
                fixed32_value = payload[pos : pos + 4]
                pos += 4
                fields.append(_WireField(field_number, wire_type, fixed32_value))
            else:
                return ()
    except ValueError:
        return ()

    return tuple(fields) if pos == len(payload) else ()


def _read_varint(payload: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while pos < len(payload) and shift < 70:
        byte = payload[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
    raise ValueError("malformed protobuf varint")


def _decode_printable_text(blob: bytes) -> str | None:
    if not blob or len(blob) > _MAX_STRING_BYTES or b"\x00" in blob:
        return None
    try:
        text = blob.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text:
        return None
    printable = sum(
        1 for char in text if char in "\n\r\t" or (" " <= char and char != "\x7f")
    )
    if printable / len(text) < 0.85:
        return None
    return text


def _collect_wire_strings(fields: Iterable[_WireField], output: list[str]) -> None:
    for field in fields:
        if field.text:
            output.append(field.text)
        if field.children:
            _collect_wire_strings(field.children, output)


def _dedupe_strings(strings: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for text in strings:
        if text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return deduped


__all__ = ["payload_strings"]
