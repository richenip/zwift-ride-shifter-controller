"""Unit tests for minimal zero-dependency protobuf wire encoder/decoder."""

from __future__ import annotations

import struct
import unittest

from zwift_shifter.protobuf_wire import (
    ProtobufDecodeError,
    decode_fields,
    decode_varint,
    decode_zigzag32,
    encode_bytes_field,
    encode_sint32_field,
    encode_varint,
    encode_varint_field,
    encode_zigzag32,
)


class TestProtobufWire(unittest.TestCase):
    def test_varint_roundtrip(self) -> None:
        for val in (0, 1, 127, 128, 300, 16384, 20400, 54900, 0xFFFFFFFF):
            enc = encode_varint(val)
            dec, next_off = decode_varint(enc)
            self.assertEqual(dec, val)
            self.assertEqual(next_off, len(enc))

    def test_zigzag32_roundtrip(self) -> None:
        cases = [
            (0, 0),
            (-1, 1),
            (1, 2),
            (-2, 3),
            (-500, 999),
            (1000, 2000),
            (-2147483648, 4294967295),
            (2147483647, 4294967294),
        ]
        for signed_val, expected_zig in cases:
            self.assertEqual(encode_zigzag32(signed_val), expected_zig)
            self.assertEqual(decode_zigzag32(expected_zig), signed_val)

    def test_nested_message_fields(self) -> None:
        inner = encode_varint_field(2, 24000) + encode_sint32_field(3, -350)
        outer = encode_bytes_field(5, inner)
        top = decode_fields(outer)
        self.assertIn(5, top)
        self.assertIsInstance(top[5][0], bytes)
        nested = decode_fields(top[5][0])
        self.assertEqual(nested[2], [24000])
        self.assertEqual(decode_zigzag32(nested[3][0]), -350)

    def test_fixed32_and_fixed64_decoding(self) -> None:
        # field 1 fixed32 (wire type 5 -> tag 0x0D), field 2 fixed64 (wire type 1 -> tag 0x11)
        payload = bytes([0x0D]) + struct.pack("<I", 0x12345678) + bytes([0x11]) + struct.pack("<Q", 0xCAFEBABE0001)
        fields = decode_fields(payload)
        self.assertEqual(fields[1], [0x12345678])
        self.assertEqual(fields[2], [0xCAFEBABE0001])

    def test_truncated_varint_raises(self) -> None:
        with self.assertRaises(ProtobufDecodeError):
            decode_varint(b"\x80\x80")

    def test_truncated_length_delimited_raises(self) -> None:
        with self.assertRaises(ProtobufDecodeError):
            decode_fields(bytes([(5 << 3) | 2, 10, 1, 2]))


if __name__ == "__main__":
    unittest.main()
