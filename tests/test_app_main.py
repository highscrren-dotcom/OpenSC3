"""Точка входа окна (opensc3/app/main.py): разбор аргументов, D-Bus одного экземпляра, prepare_screenshot, SIGINT."""
import importlib.util
import signal
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from opensc3.app import main as app_main

HAVE_QT = importlib.util.find_spec("PySide6") is not None


class ParseArgs(unittest.TestCase):
    def test_defaults(self):
        a = app_main.parse_args([])
        self.assertIsNone(a.fake)
        self.assertFalse(a.tray)
        self.assertIsNone(a.screenshot)
        self.assertFalse(a.software)
        self.assertEqual(a.settle, app_main.SHOT_SETTLE_MS)
        self.assertFalse(a.verbose)

    def test_flags_and_fake_default(self):
        a = app_main.parse_args(["--fake", "--tray", "-v"])
        self.assertEqual(a.fake, "normal")
        self.assertTrue(a.tray)
        self.assertTrue(a.verbose)

        b = app_main.parse_args([
            "--fake", "write", "--screenshot", "out.png", "--section", "routing",
            "--software", "--tip", "profiles", "--apply", "stream", "--settle", "1500",
        ])
        self.assertEqual(b.fake, "write")
        self.assertEqual(b.screenshot, Path("out.png"))
        self.assertEqual(b.section, "routing")
        self.assertTrue(b.software)
        self.assertEqual(b.tip, "profiles")
        self.assertEqual(b.shot_profile, "stream")
        self.assertEqual(b.settle, 1500)


class PrepareScreenshot(unittest.TestCase):
    def test_sets_properties_size_and_shows(self):
        calls = []

        class FakeWindow:
            def setProperty(self, k, v):
                calls.append(("prop", k, v))

            def property(self, k):
                return {"designWidth": 1200.0, "fullHeight": 938.4}[k]

            def setWidth(self, w):
                calls.append(("w", w))

            def setHeight(self, h):
                calls.append(("h", h))

            def show(self):
                calls.append(("show",))

        args = SimpleNamespace(section="mic", tip="settings", software=True)
        app_main.prepare_screenshot(FakeWindow(), args)
        self.assertEqual(calls, [
            ("prop", "animations", False),
            ("prop", "software", True),
            ("prop", "section", "mic"),
            ("prop", "settingsOpen", True),
            ("w", 1200),
            ("h", 938),
            ("show",),
        ])


@unittest.skipUnless(HAVE_QT, "нет PySide6")
class SingleInstanceAndSigint(unittest.TestCase):
    def _mock_dbus(self, *, connected=True, register_obj_ok=True, valid=True, reg_value=1, error_reply=False):
        from PySide6.QtDBus import QDBusMessage
        order = []
        bus = mock.MagicMock()
        bus.isConnected.return_value = connected

        def reg_obj(*_a, **_kw):
            order.append("registerObject")
            return register_obj_ok

        def reg_svc(*_a, **_kw):
            order.append("registerService")
            r = mock.MagicMock()
            r.isValid.return_value = valid
            r.value.return_value = reg_value
            r.error.return_value.message.return_value = "service err"
            return r

        def unreg_obj(*_a, **_kw):
            order.append("unregisterObject")

        bus.registerObject.side_effect = reg_obj
        bus.unregisterObject.side_effect = unreg_obj
        bus.interface.return_value.registerService.side_effect = reg_svc

        iface = mock.MagicMock()
        reply = mock.MagicMock()
        reply.type.return_value = (QDBusMessage.MessageType.ErrorMessage if error_reply
                                    else QDBusMessage.MessageType.ReplyMessage)
        reply.errorMessage.return_value = "activate failed"
        iface.call.return_value = reply
        return bus, iface, order

    def test_no_session_bus(self):
        from PySide6.QtDBus import QDBusConnection
        bus, _iface, _order = self._mock_dbus(connected=False)
        with mock.patch.object(QDBusConnection, "sessionBus", return_value=bus):
            self.assertIsNone(app_main.claim_single_instance(lambda: None))

    def test_first_instance_registers_object_before_service(self):
        from PySide6.QtDBus import QDBusConnection, QDBusConnectionInterface
        reg_ok = QDBusConnectionInterface.RegisterServiceReply.ServiceRegistered.value
        bus, _iface, order = self._mock_dbus(reg_value=reg_ok)
        calls = []
        controls = {
            "toggle": lambda: calls.append(("toggle",)),
            "toggle_mic_mute": lambda: calls.append(("toggleMicMute",)),
            "set_mic_mute": lambda m: calls.append(("setMicMute", m)),
            "apply_profile": lambda s: calls.append(("applyProfile", s)),
            "ab_toggle": lambda: calls.append(("abToggle",)),
            "open_section": lambda sec: calls.append(("openSection", sec)),
        }
        with mock.patch.object(QDBusConnection, "sessionBus", return_value=bus):
            self.assertIs(app_main.claim_single_instance(lambda: calls.append(("activate",)), controls), True)
        self.assertEqual(order, ["registerObject", "registerService"])
        act = app_main.claim_single_instance.activator
        act.activate()
        act.toggle()
        act.toggleMicMute()
        act.setMicMute(True)
        act.applyProfile("stream")
        act.abToggle()
        act.openSection("routing")
        act.openSection("invalid_section")
        self.assertEqual(calls, [
            ("activate",),
            ("toggle",),
            ("toggleMicMute",),
            ("setMicMute", True),
            ("applyProfile", "stream"),
            ("abToggle",),
            ("openSection", "routing"),
        ])

    def test_second_instance_activates_first(self):
        from PySide6 import QtDBus
        from PySide6.QtDBus import QDBusConnection, QDBusConnectionInterface
        not_reg = QDBusConnectionInterface.RegisterServiceReply.ServiceNotRegistered.value
        bus, iface, order = self._mock_dbus(reg_value=not_reg, error_reply=False)
        with mock.patch.object(QDBusConnection, "sessionBus", return_value=bus), \
                mock.patch.object(QtDBus, "QDBusInterface", return_value=iface):
            self.assertIs(app_main.claim_single_instance(lambda: None), False)
        self.assertEqual(order, ["registerObject", "registerService", "unregisterObject"])
        iface.call.assert_called_once_with("activate")

    def test_second_instance_logs_activate_error(self):
        from PySide6 import QtDBus
        from PySide6.QtDBus import QDBusConnection, QDBusConnectionInterface
        not_reg = QDBusConnectionInterface.RegisterServiceReply.ServiceNotRegistered.value
        bus, iface, order = self._mock_dbus(reg_value=not_reg, error_reply=True)
        with mock.patch.object(QDBusConnection, "sessionBus", return_value=bus), \
                mock.patch.object(QtDBus, "QDBusInterface", return_value=iface), \
                self.assertLogs("opensc3.app", level="WARNING") as logs:
            self.assertIsNone(app_main.claim_single_instance(lambda: None))
        self.assertEqual(order, ["registerObject", "registerService", "unregisterObject"])
        self.assertTrue(any("activate failed" in line for line in logs.output))

    def test_sigint_handler_quits_via_timer(self):
        fake_app = mock.MagicMock()
        callbacks = []

        class FakeTimer:
            def __init__(self, _parent):
                self.stopped = False
                self.started = False
                self.interval = 0
                self.timeout = mock.MagicMock()
                self.timeout.connect.side_effect = callbacks.append

            def setInterval(self, ms):
                self.interval = ms

            def start(self):
                self.started = True

            def stop(self):
                self.stopped = True

        timer, prev = app_main.install_sigint_handler(fake_app, FakeTimer)
        try:
            self.assertTrue(timer.started)
            callbacks[0]()
            fake_app.quit.assert_not_called()
            handler = signal.getsignal(signal.SIGINT)
            handler(signal.SIGINT, None)
            callbacks[0]()
            fake_app.quit.assert_called_once_with()
            self.assertTrue(timer.stopped)
        finally:
            signal.signal(signal.SIGINT, prev)


if __name__ == "__main__":
    unittest.main()
