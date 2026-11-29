"""Minimal, zero-dependency Protocol Buffers wire-format encoder/decoder.

Designed specifically for Raspberry Pi Zero W (ARMv6 32-bit, 512MB RAM) so the
controller needs no compiled C++/Rust protobuf extensions.
"""

from __future__ import annotations

import struct
from typing import Dict, List, Tuple, Union

WIRE_VARINT = 0
WIRE_FIXED64 = 1
WIRE_LENGTH_DELIMITED = 2
WIRE_FIXED32 = 5

FieldValue = Union[int, bytes]


class ProtobufDecodeError(ValueError):
    """Raised when a protobuf wire payload is malformed or truncated."""


def encode_varint(value: int) -> bytes:
    """Encode a non-negative integer as a protobuf base-128 varint."""
    if value < 0:
        # Protobuf encodes negative int32/int64 as 64-bit two's complement varint.
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def decode_varint(data: bytes, offset: int = 0) -> Tuple[int, int]:
    """Decode a base-128 varint starting at offset. Returns (value, next_offset)."""
    result = 0
    shift = 0
    pos = offset
    length = len(data)
    while pos < length:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise ProtobufDecodeError("Varint exceeds maximum 10-byte length")
    raise ProtobufDecodeError("Truncated varint in protobuf payload")


def encode_zigzag32(value: int) -> int:
    """ZigZag-encode a signed 32-bit integer (sint32)."""
    if value < -(1 << 31) or value >= (1 << 31):
        raise ValueError(f"sint32 value out of range: {value}")
    return ((value << 1) ^ (value >> 31)) & 0xFFFFFFFF


def decode_zigzag32(value: int) -> int:
    """ZigZag-decode an unsigned 32-bit integer into a signed 32-bit int."""
    return (value >> 1) ^ -(value & 1)


def encode_tag(field_number: int, wire_type: int) -> bytes:
    """Encode a protobuf field tag."""
    if field_number <= 0:
        raise ValueError(f"Invalid protobuf field number: {field_number}")
    return encode_varint((field_number << 3) | wire_type)


def encode_varint_field(field_number: int, value: int) -> bytes:
    """Encode a varint field (uint32 / uint64 / int32 / bool / enum)."""
    return encode_tag(field_number, WIRE_VARINT) + encode_varint(value)


def encode_sint32_field(field_number: int, value: int) -> bytes:
    """Encode a ZigZag-encoded sint32 field."""
    return encode_tag(field_number, WIRE_VARINT) + encode_varint(encode_zigzag32(value))


def encode_bytes_field(field_number: int, payload: bytes) -> bytes:
    """Encode a length-delimited field (bytes / string / embedded submessage)."""
    return (
        encode_tag(field_number, WIRE_LENGTH_DELIMITED)
        + encode_varint(len(payload))
        + payload
    )


def decode_fields(data: bytes) -> Dict[int, List[FieldValue]]:
    """Decode all top-level protobuf fields into {field_number: [values...]}.

    Wire types:
      - VARINT (0), FIXED32 (5), FIXED64 (1) -> int
      - LENGTH_DELIMITED (2) -> bytes
    """
    fields: Dict[int, List[FieldValue]] = {}
    pos = 0
    length = len(data)
    while pos < length:
        tag, pos = decode_varint(data, pos)
        field_number = tag >> 3
        wire_type = tag & 0x07
        if field_number == 0:
            raise ProtobufDecodeError("Protobuf field number 0 is invalid")

        if wire_type == WIRE_VARINT:
            val, pos = decode_varint(data, pos)
            fields.setdefault(field_number, []).append(val)
        elif wire_type == WIRE_FIXED64:
            if pos + 8 > length:
                raise ProtobufDecodeError("Truncated fixed64 field")
            (val,) = struct.unpack_from("<Q", data, pos)
            pos += 8
            fields.setdefault(field_number, []).append(val)
        elif wire_type == WIRE_LENGTH_DELIMITED:
            sub_len, pos = decode_varint(data, pos)
            if pos + sub_len > length:
                raise ProtobufDecodeError("Truncated length-delimited field")
            sub = data[pos : pos + sub_len]
            pos += sub_len
            fields.setdefault(field_number, []).append(sub)
        elif wire_type == WIRE_FIXED32:
            if pos + 4 > length:
                raise ProtobufDecodeError("Truncated fixed32 field")
            (val,) = struct.unpack_from("<I", data, pos)
            pos += 4
            fields.setdefault(field_number, []).append(val)
        else:
            raise ProtobufDecodeError(f"Unsupported protobuf wire type: {wire_type}")

    return fields
