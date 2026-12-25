import unittest
from unittest import mock

from opensc3 import protocol as P
from opensc3.device import Sc3
from tests.fake import FakeTransport


class Flow(unittest.TestCase):
    def test_reads_need_verify(self):
        s = Sc3(FakeTransport(), delay=0)
        with self.assertRaises(P.ProtocolError):
            s.read(0x07)
        self.assertEqual(s.t.sent, [])

    def test_full_dump_sends_only_reads(self):
        t = FakeTransport()
        s = Sc3(t, delay=0)
        s.verify()
        res = s.dump()
        self.assertEqual(res["counters"]["fail"], 0)
        self.assertEqual(len(res["nodes"]), 54)
        self.assertEqual(res["nodes"]["0xb6"]["name"], "1:Fake 54")
        self.assertEqual(res["fc"], P.STOCK_FC.hex(" "))
        for f in t.sent:
            self.assertTrue(f[3] == 0 or (f[2] == P.NAMES and f[3] == 1), f.hex(" "))

    def test_wrong_descriptor_stops_before_acp(self):
        bad = bytes.fromhex("0600ff0aaa55a1018501750896000109018102960001090291 02c0".replace(" ", ""))
        t = FakeTransport(desc=bad)
        with self.assertRaises(P.ProtocolError):
            Sc3(t, delay=0).verify()
        self.assertEqual(t.sent, [])

    def test_other_firmware_stops_after_version(self):
        t = FakeTransport(version=bytes.fromhex("31000101012205"))
        s = Sc3(t, delay=0)
        with self.assertRaises(P.ProtocolError):
            s.verify()
        self.assertEqual(len(t.sent), 1)
        with self.assertRaises(P.ProtocolError):
            s.read(0x07)

    def test_dropped_name_is_not_taken_from_previous(self):
        s = Sc3(FakeTransport(drop_names={7}), delay=0)
        s.verify()
        self.assertEqual(s.name(0x86), "1:Fake 6")
        self.assertIsNone(s.name(0x87))  # устройство промолчало и отдало бы прошлое имя
        self.assertEqual(s.name(0x88), "1:Fake 8")

    def test_reverify_resets_state_and_name_bounds(self):
        t = FakeTransport()
        s = Sc3(t, delay=0)
        s.verify()
        self.assertTrue(s.verified)
        for bad in (P.NODE_MIN - 1, P.NODE_MAX + 1):
            with self.assertRaises(P.ProtocolError):
                s.name(bad)
        t.version = bytes.fromhex("31000101012205")
        with self.assertRaises(P.ProtocolError):
            s.verify()
        self.assertFalse(s.verified)
        self.assertEqual(s.version, t.version)
        t.desc = b"\x05\x0c"
        with self.assertRaises(P.ProtocolError):
            s.verify()
        self.assertFalse(s.verified)
        self.assertIsNone(s.version)

    def test_dump_empty_body_is_empty_string_not_none(self):
        s = Sc3(FakeTransport(blocks={0x81: b""}), delay=0)
        s.verify()
        res = s.dump()
        self.assertEqual(res["nodes"]["0x81"]["raw"], "")
        self.assertEqual(res["nodes"]["0x81"]["values"], [])


class Open(unittest.TestCase):
    def test_failed_claim_closes_transport(self):
        for err in (P.Sc3Busy(), P.ProtocolError("claim интерфейса 4: LIBUSB_ERROR_IO")):
            t = mock.MagicMock()
            t.claim.side_effect = err
            with self.assertRaises(type(err)):
                Sc3.open(lambda t=t: t)
            t.close.assert_called_once_with()

    def test_open_ok_keeps_transport(self):
        t = mock.MagicMock()
        s = Sc3.open(lambda: t)
        self.assertIs(s.t, t)
        t.close.assert_not_called()
        s.close()
        t.close.assert_called_once_with()

    def test_busy_is_typed(self):
        from opensc3 import usb
        self.assertTrue(issubclass(P.Sc3Busy, P.ProtocolError))
        self.assertEqual(str(P.Sc3Busy()), "SC3 занят другим процессом (окно SC3?)")
        tr = object.__new__(usb.LibusbTransport)   # без libusb: только ветка claim
        tr.h, tr.claimed, tr.lib = 1, False, mock.MagicMock()
        tr.lib.libusb_claim_interface.return_value = usb.LIBUSB_ERROR_BUSY
        with self.assertRaises(P.Sc3Busy):
            tr.claim()
        tr.lib.libusb_claim_interface.return_value = -1
        tr.lib.libusb_error_name.return_value = b"LIBUSB_ERROR_IO"
        with self.assertRaises(P.ProtocolError) as cm:
            tr.claim()
        self.assertNotIsInstance(cm.exception, P.Sc3Busy)
        self.assertFalse(tr.claimed)

    def test_usb_guards_and_context_manager(self):
        from opensc3 import usb
        tr = object.__new__(usb.LibusbTransport)
        tr.h, tr.ctx, tr.claimed, tr.lib = 1, 2, False, mock.MagicMock()
        with self.assertRaises(P.ProtocolError):
            tr._ctl(0x21, 0x09, 0x0300, bytearray(8), 8)
        tr.lib.libusb_control_transfer.assert_not_called()
        tr.lib.libusb_control_transfer.return_value = 10  # short GET_REPORT
        with self.assertRaises(P.ProtocolError):
            tr.get_input()
        with tr as inside:
            self.assertIs(inside, tr)
        self.assertIsNone(tr.h)
        self.assertIsNone(tr.ctx)
        with self.assertRaises(P.ProtocolError):
            tr.claim()
        with self.assertRaises(P.ProtocolError):
            tr._ctl(0xA1, 0x01, 0x0100, None, P.REPORT)

    def test_usb_kernel_driver_active_error_vs_attached(self):
        from opensc3 import usb

        def fake_init(ctx_ptr):
            ctx_ptr._obj.value = 456
            return 0

        for code, expect in ((-5, "kernel_driver_active"), (1, "драйвер ядра")):
            fake_lib = mock.MagicMock()
            fake_lib.libusb_init.side_effect = fake_init
            fake_lib.libusb_open_device_with_vid_pid.return_value = 123
            fake_lib.libusb_kernel_driver_active.return_value = code
            fake_lib.libusb_error_name.return_value = b"LIBUSB_ERROR_NOT_FOUND"
            with mock.patch("opensc3.usb.C.CDLL", return_value=fake_lib), \
                    self.assertRaises(P.ProtocolError) as cm:
                usb.LibusbTransport()
            self.assertIn(expect, str(cm.exception))
            fake_lib.libusb_close.assert_called_once()
            fake_lib.libusb_exit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
