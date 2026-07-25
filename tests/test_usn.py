from __future__ import annotations

import struct
import unittest

from cdrive_monitor.windows import parse_usn_buffer


class UsnParserTests(unittest.TestCase):
    def test_parses_v2_record(self) -> None:
        name = "alpha.txt".encode("utf-16-le")
        record_length = (60 + len(name) + 7) & ~7
        record = struct.pack(
            "<IHHQQqqIIIIHH",
            record_length,
            2,
            0,
            123,
            45,
            999,
            0,
            0x00000102,
            0,
            0,
            0x20,
            len(name),
            60,
        )
        record += name
        record += b"\x00" * (record_length - len(record))
        buffer = struct.pack("<q", 1000) + record

        next_usn, records = parse_usn_buffer(buffer)

        self.assertEqual(1000, next_usn)
        self.assertEqual(1, len(records))
        self.assertEqual("123", records[0].file_id)
        self.assertEqual("45", records[0].parent_file_id)
        self.assertEqual("alpha.txt", records[0].name)

    def test_rejects_unknown_major_version(self) -> None:
        record = struct.pack("<IHH", 60, 3, 0) + b"\x00" * 52
        with self.assertRaises(RuntimeError):
            parse_usn_buffer(struct.pack("<q", 1) + record)


if __name__ == "__main__":
    unittest.main()
