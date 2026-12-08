"""Unit tests for the pure parts of zotac.py: python3 -m unittest test_zotac"""
import unittest

import zotac


class ParseHex(unittest.TestCase):
    def test_plain_and_hash(self):
        self.assertEqual(zotac.parse_hex("009bde"), (0x00, 0x9B, 0xDE))
        self.assertEqual(zotac.parse_hex("#FF0040"), (0xFF, 0x00, 0x40))

    def test_rejects_bad_input(self):
        for bad in ("fff", "12345g", "", "#1234567"):
            with self.assertRaises(ValueError):
                zotac.parse_hex(bad)


class BuildPacket(unittest.TestCase):
    def test_static_matches_plugin_layout(self):
        # The packet written and read back on the card on 2026-12-07.
        p = zotac.build_packet((0x00, 0x9B, 0xDE), area=2, state=1, mode=0x00)
        self.assertEqual(len(p), 30)
        self.assertEqual(p[:20], [0x01, 0, 0, 0, 0x01, 0x02, 0x00, 0x00, 0x9B, 0xDE,
                                  20, 0x64, 0x01, 0, 0, 0, 0x93, 0x34, 0xC2, 0x00])
        self.assertEqual(p[20:], [0] * 10)

    def test_slide_reverse_speed(self):
        p = zotac.build_packet((1, 2, 3), area=0, state=0, mode=0x07, speed=55, forward=False)
        self.assertEqual((p[4], p[5], p[6], p[10], p[12]), (0, 0, 0x07, 55, 0))


class Matches(unittest.TestCase):
    def readback(self, packet):
        r = bytearray(packet + [0, 0])
        r[2] = 0x01  # readback byte 2 is 0x01 where the write has 0x00
        return bytes(r)

    def test_same_settings_match_despite_byte2(self):
        p = zotac.build_packet((0, 0x9B, 0xDE), 0, 1, 0x00)
        self.assertTrue(zotac.matches(self.readback(p), p))

    def test_any_visible_change_differs(self):
        base = zotac.build_packet((0, 0x9B, 0xDE), 0, 1, 0x07)
        for other in (zotac.build_packet((0, 0x9B, 0xDF), 0, 1, 0x07),
                      zotac.build_packet((0, 0x9B, 0xDE), 0, 1, 0x00),
                      zotac.build_packet((0, 0x9B, 0xDE), 0, 1, 0x07, speed=21),
                      zotac.build_packet((0, 0x9B, 0xDE), 0, 1, 0x07, forward=False)):
            self.assertFalse(zotac.matches(self.readback(base), other))


if __name__ == "__main__":
    unittest.main()
