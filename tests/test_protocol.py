import unittest

from opensc3 import protocol as P
from tests.fake import DESC4


class Frames(unittest.TestCase):
    def test_never(self):
        for c in (0x11, 0xFB, 0xFD, 0xFE, 0xFF):
            with self.assertRaises(P.ProtocolError):
                P.read_frame(c)

    def test_ceiling_and_unknown(self):
        for c in (0xB7, 0xC0, 0xFA, 0x05, 0x0E, 0x0F, 0x10, 0x12, 0x7F):
            with self.assertRaises(P.ProtocolError):
                P.read_frame(c)

    def test_no_writes(self):
        for f in (bytes([0xA5, 0x5A, 0xB6, 0x03, 0x02, 0x00, 0x10, 0x16]),   # ползунок Line In
                  bytes([0xA5, 0x5A, 0x90, 0x03, 0x00, 0x00, 0x00, 0x16]),   # детектор тишины (только чтение)
                  bytes([0xA5, 0x5A, 0x01, 0x03, 0x01, 0x01, 0x00, 0x16]),   # sys_reset
                  bytes([0xA5, 0x5A, 0xFC, 0x04, 0x01, 1, 2, 3, 0x16]),       # RGB-Plus FC/04
                  bytes([0xA5, 0x5A, 0xFC, 0x01, 0x02, 0x16]),
                  bytes([0xA5, 0x5A, 0x07, 0x01, 0x00, 0x16]),
                  bytes([0xA5, 0x5A, 0xAC, 0x03, 0xFF, 0x00, 0x10, 0x16]),   # bulk idx=0xFF
                  bytes([0xA5, 0x5A, 0x9E, 0x05, 0x04, 0, 0, 0, 0, 0x16]),   # DRC threshold: нужно LEN=7, не 5
                  bytes([0xA5, 0x5A, 0x9E, 0x07, 0x03, 0, 0, 0, 0, 0, 0, 0x16]),  # DRC q: нужно LEN=5, не 7
                  bytes([0xA5, 0x5A, 0xAC, 0x05, 0x02, 0, 0x10, 0, 0x10, 0x16])):  # LEN=5 запрещён вне DRC
            with self.assertRaises(P.ProtocolError, msg=f.hex(" ")):
                P.check_frame(f)

    def test_drc_group_frames_allowed(self):
        # q (idx=3): 2 слова int16 LE -> LEN=5
        q_frame = bytes([0xA5, 0x5A, 0x9E, 0x05, 0x03, 0x00, 0x04, 0x00, 0x04, 0x16])
        self.assertEqual(P.check_frame(q_frame), q_frame)
        # threshold (idx=4): 3 слова int16 LE -> LEN=7 (−24 дБ = -2400 = 0xF6A0)
        thr = (-2400).to_bytes(2, "little", signed=True)
        thr_frame = bytes([0xA5, 0x5A, 0x9F, 0x07, 0x04]) + thr * 3 + b"\x16"
        self.assertEqual(P.check_frame(thr_frame), thr_frame)
        # Недопустимые длины (1, 2, 4, 6, 8) всегда отклоняются
        for ln in (1, 2, 4, 6, 8):
            f = bytes([0xA5, 0x5A, 0x9E, ln, 0x03]) + bytes(ln - 1) + b"\x16"
            with self.assertRaises(P.ProtocolError, msg=f"LEN={ln}"):
                P.check_frame(f)

    def test_names_index(self):
        P.name_frame(0)
        P.name_frame(54)
        with self.assertRaises(P.ProtocolError):
            P.name_frame(55)
        with self.assertRaises(P.ProtocolError):
            P.check_frame(bytes([0xA5, 0x5A, 0x80, 0x02, 0x01, 0x05, 0x16]))

    def test_reply_body(self):
        r = bytes([0xA5, 0x5A, 0x07, 0x03, 0xFF, 0x01, 0x00, 0x16]) + bytes(248)
        self.assertEqual(P.reply_body(r, 0x07), b"\xff\x01\x00")
        self.assertIsNone(P.reply_body(r, 0x08))          # чужой (устаревший) ответ не принимается
        n = bytes([0xA5, 0x5A, 0x80, 0x03, 0x07, 0x41, 0x42, 0x16])
        self.assertIsNone(P.reply_body(n, 0x80, echo=8))  # эхо индекса не то — это прошлое имя
        self.assertIsNone(P.reply_body(r[:6], 0x07))      # обрезан до конца тела/0x16
        bad_end = bytes([0xA5, 0x5A, 0x07, 0x03, 0xFF, 0x01, 0x00, 0x17])
        self.assertIsNone(P.reply_body(bad_end, 0x07))    # неверный стоп-байт

    def test_frame_bad_ctrl(self):
        for bad in (-1, 256, True, False, "a", None):
            with self.assertRaises(P.ProtocolError, msg=repr(bad)):
                P.frame(bad)

    def test_truncated_hid_descriptor(self):
        for desc in (b"\xfe", b"\xfe\x04\x00\x01", b"\x05", b"\x07\x01\x02"):
            with self.assertRaises(P.ProtocolError, msg=desc.hex(" ")):
                P.parse_hid(desc)

    def test_real_descriptor(self):
        self.assertEqual(len(DESC4), 36)
        p = P.parse_hid(DESC4)
        self.assertEqual((p["page"], p["usage"], p["report_ids"], p["in"], p["out"], p["feature"]),
                         (0xFF00, 0x55AA, [], 2048, 2048, 64))
        self.assertTrue(P.interface4_ok(p))
        consumer = bytes.fromhex("050c0901a10115002501 09e909ea09b509b609e209b309cd09b7750195088142c0".replace(" ", ""))
        c = P.parse_hid(consumer)
        self.assertEqual((c["page"], c["in"], c["out"]), (0x0C, 8, 0))
        self.assertFalse(P.interface4_ok(c))


if __name__ == "__main__":
    unittest.main()
