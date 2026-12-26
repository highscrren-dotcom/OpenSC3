"""sc3 set / profile / undo / params: по умолчанию — сухой прогон без USB; --write — только вне эфира и через гвард."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from opensc3 import cli
from opensc3 import write as W
from opensc3.device import Sc3
from opensc3.model import Live
from tests.fake import FakeTransport
from tests.test_write import NODES, TYPES

OFF, ON, UNKNOWN = (Live.OFF, None), (Live.ON, 1.0), (Live.UNKNOWN, None)


class CliWrite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        env = {
            "XDG_CONFIG_HOME": str(self.dir / "config"),
            "XDG_DATA_HOME": str(self.dir / "data"),
            "XDG_RUNTIME_DIR": str(self.dir / "run"),
        }
        p_env = mock.patch.dict(os.environ, env)
        p_env.start()
        self.addCleanup(p_env.stop)
        self.journal = self.dir / "writes.jsonl"
        self.stamps = iter(self.dir / f"acp-last-{k}" for k in range(100))  # каждый вызов — своя отметка гварда
        self.t = FakeTransport(nodes={a: list(v) for a, v in NODES.items()}, types=TYPES)
        self.opened = 0
        self.dump = self.dir / "dump.json"
        self.dump.write_text(json.dumps({"nodes": {f"{a:#04x}": {"values": v} for a, v in NODES.items()}}))

    def fake_open(self):
        self.opened += 1
        return Sc3(self.t, delay=0)

    def run_cli(self, argv, live=OFF):
        out, err = io.StringIO(), io.StringIO()
        status = mock.Mock(return_value=live)
        with mock.patch("opensc3.obs.live_status", status), \
                mock.patch("opensc3.guard.default_stamp", side_effect=lambda: next(self.stamps)), \
                mock.patch.object(W, "default_journal", return_value=self.journal), \
                mock.patch.object(cli, "_open", self.fake_open), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue(), status

    def test_dry_run_is_default_and_touches_nothing(self):
        for argv in (["set", "mic.trim", "1"], ["set", "mic.trim", "1", "--dry-run"],
                     ["profile", "apply", "podcast"], ["profile", "show", "podcast"], ["params"], ["undo"]):
            code, out, _err, status = self.run_cli(argv, live=ON)
            self.assertEqual(code, 0, argv)
            self.assertEqual(self.opened, 0, argv)
            status.assert_not_called()
        self.assertEqual(self.t.sent, [])
        self.assertFalse(self.journal.exists())
        code, out, _err, _ = self.run_cli(["set", "mic.trim", "1"])
        self.assertIn(f"a5 5a {W.MIC_TRIM:02x} 03 02 f4 11 16", out)
        self.assertIn("сухой прогон", out)

    def test_dry_run_from_dump_shows_rollback(self):
        code, out, _err, _ = self.run_cli(["set", "mic.trim", "1", "--from", str(self.dump)])
        self.assertEqual(code, 0)
        self.assertIn("+0,0 дБ → +1,0 дБ", out)
        self.assertIn("откат", out)
        self.assertIn(f"a5 5a {W.MIC_TRIM:02x} 03 02 fa 0f 16", out)  # 4090 — как было
        code, out, _err, _ = self.run_cli(["profile", "diff", "podcast", "--from", str(self.dump)])
        self.assertEqual(code, 0)
        self.assertIn("отличается:", out)
        self.assertEqual(self.opened, 0)

    def test_outside_whitelist(self):
        for argv in (["set", "adc1.volume", "1"], ["set", "mic.trim", "40"], ["set", "eq.1.type", "allpass"]):
            code, _out, err, _ = self.run_cli(argv)
            self.assertEqual(code, 1, argv)
            self.assertIn("✗", err)
        self.assertEqual(self.opened, 0)

    def test_write_with_from_refused(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["set", "mic.trim", "1", "--write", "--from", str(self.dump)])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["set", "mic.trim", "1", "--write", "--dry-run"])

    def test_write_live_refuses_before_usb(self):
        for live in (ON, UNKNOWN):
            code, _out, err, _ = self.run_cli(["set", "mic.trim", "1", "--write"], live=live)
            self.assertEqual(code, 3)
            self.assertIn("к SC3 не обращаюсь", err)
        self.assertEqual((self.opened, self.t.sent), (0, []))

    def test_write_then_undo(self):
        code, out, err, _ = self.run_cli(["set", "mic.trim", "1", "--write"])
        self.assertEqual(code, 0, err)
        self.assertIn("✓ mic.trim", out)
        self.assertIn("вернуть как было: sc3 undo --write", out)
        self.assertEqual(self.t.nodes[W.MIC_TRIM][2], 4596)
        rows = [json.loads(x) for x in self.journal.read_text().splitlines()]
        self.assertEqual([(r["op"], r.get("key"), r.get("before"), r.get("value"), r.get("ok")) for r in rows],
                         [("intent", "mic.trim", 4090, 4596, None), ("write", "mic.trim", 4090, 4596, True),
                          ("end", None, None, None, None)])
        code, out, _err, _ = self.run_cli(["undo"])
        self.assertIn("если сейчас +1,0 дБ", out)
        self.assertEqual(self.t.nodes[W.MIC_TRIM][2], 4596)  # сухой прогон ничего не вернул
        code, out, err, _ = self.run_cli(["undo", "--write"])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.t.nodes[W.MIC_TRIM][2], 4090)
        self.assertIn("снова применить отменённое: sc3 undo --write", out)  # после отката — не «вернуть как было»
        self.assertNotIn("вернуть как было", out)

    def test_interrupted_undo_resumes(self):
        with mock.patch("time.sleep"):
            self.run_cli(["profile", "apply", "podcast", "--write"])
            live = iter([OFF] * 10 + [ON])  # CLI, apply, check_types, snapshot(3), кадры 1-2 (до и чтение), кадр 3 — ON
            out, err = io.StringIO(), io.StringIO()
            with mock.patch("opensc3.obs.live_status", side_effect=lambda: next(live)), \
                    mock.patch("opensc3.guard.default_stamp", return_value=self.dir / "u"), \
                    mock.patch.object(W, "default_journal", return_value=self.journal), \
                    mock.patch.object(cli, "_open", self.fake_open), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["undo", "--write"]), 3)
            self.assertIn("sc3 undo --write", out.getvalue())
            code, _out, err, _ = self.run_cli(["undo", "--write"])  # совет CLI доделывает откат, а не накатывает
        self.assertEqual(code, 0, err)
        self.assertEqual(self.t.nodes, {a: list(v) for a, v in NODES.items()})

    def test_undo_reports_skip(self):
        self.run_cli(["set", "mic.trim", "2", "--write"])
        self.t.nodes[W.MIC_TRIM][2] = 4000  # сеанс оставил +2 дБ, а теперь там другое
        code, out, err, _ = self.run_cli(["undo", "--write"])
        self.assertEqual(code, 0, err)
        self.assertIn("mic.trim: пропуск — сейчас", out)
        self.assertIn("не трогаю", out)
        self.assertNotIn("всё уже так", out)
        self.assertEqual(self.t.nodes[W.MIC_TRIM][2], 4000)

    def test_unwritable_journal(self):
        with tempfile.TemporaryDirectory() as d:
            ro = Path(d) / "ro"
            ro.mkdir()
            ro.chmod(0o500)
            try:
                self.journal = ro / "sub" / "writes.jsonl"
                code, out, err, _ = self.run_cli(["set", "mic.trim", "2", "--write"])
            finally:
                ro.chmod(0o700)
        self.assertEqual(code, 1)
        self.assertIn("без журнала не пишу", err)
        self.assertNotIn("журнал:", out)
        self.assertEqual([f for f in self.t.sent if f[3] and f[2] != 0x80], [])

    def test_profile_write(self):
        with mock.patch("time.sleep"):  # 0,5 с между кадрами — в тесте не ждём
            code, _out, err, _ = self.run_cli(["profile", "apply", "podcast", "--write"])
        self.assertEqual(code, 0, err)
        code, out, _err, _ = self.run_cli(["profile", "diff", "podcast"])  # чтение с SC3 через гвард
        self.assertEqual(code, 0)
        self.assertIn("отличается: 0 из", out)

    def test_write_readback_mismatch_exit_code(self):
        self.t.stuck = {W.MIC_TRIM}
        code, _out, err, _ = self.run_cli(["set", "mic.trim", "1", "--write"])
        self.assertEqual(code, 1)
        self.assertIn("прочитал", err)

    def test_live_starts_during_write(self):
        live = iter([OFF] * 9 + [ON])  # CLI, apply, check_types, snapshot(3), budget(0x02), кадр 1 (до и чтение), кадр 2 — эфир
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("opensc3.obs.live_status", side_effect=lambda: next(live)), \
                mock.patch("opensc3.guard.default_stamp", return_value=self.dir / "s"), \
                mock.patch.object(W, "default_journal", return_value=self.journal), \
                mock.patch.object(cli, "_open", self.fake_open), mock.patch("time.sleep"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["profile", "apply", "podcast", "--write"])
        self.assertEqual(code, 3)
        self.assertEqual(len([f for f in self.t.sent if f[3] and f[2] != 0x80]), 1)
        self.assertIn("записано до отказа", out.getvalue())
        self.assertIn("sc3 undo --write", out.getvalue())

    def test_profile_show_diff_reject_write(self):
        for action in ("show", "diff"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                cli.main(["profile", action, "podcast", "--write"])

    def test_dump_write_error_and_bad_state_from(self):
        self.t = FakeTransport(nodes={a: list(v) for a, v in NODES.items()}, types=TYPES)
        code, _out, err, _ = self.run_cli(["dump", "-o", str(self.dir / "missing" / "dump.json")])
        self.assertEqual(code, 1)
        self.assertIn("не удалось сохранить", err)
        bad = self.dir / "bad.json"
        bad.write_text("{broken")
        code, _out, err, _ = self.run_cli(["set", "mic.trim", "1", "--from", str(bad)])
        self.assertEqual(code, 1)
        self.assertIn("дамп", err)

    def test_write_marks_guard_if_open_fails(self):
        stamp = self.dir / "open-fail-stamp"

        def broken():
            raise cli.P.ProtocolError("не открыть SC3")

        with mock.patch("opensc3.obs.live_status", return_value=OFF), \
                mock.patch("opensc3.guard.default_stamp", return_value=stamp), \
                mock.patch.object(W, "default_journal", return_value=self.journal), \
                mock.patch.object(cli, "_open", broken), \
                contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["set", "mic.trim", "1", "--write"])
        self.assertEqual(code, 1)
        self.assertTrue(stamp.exists())

    def test_status_handles_missing_blocks_and_prints_ac_ae(self):
        self.t = FakeTransport(nodes={a: list(v) for a, v in NODES.items()}, types=TYPES, silent={0x02, 0x06})
        code, out, _err, _ = self.run_cli(["status"])
        self.assertEqual(code, 2)
        self.assertIn("0xAC", out)
        self.assertIn("0xAE", out)

    def test_listen_closes_evdev_on_exit(self):
        import types
        fake_dev = mock.MagicMock()
        fake_dev.fd = 10
        fake_dev.name = "Fake SC3"
        fake_evdev = types.SimpleNamespace(InputDevice=lambda path: fake_dev, ecodes=types.SimpleNamespace(EV_SYN=0, EV_KEY=1, EV_MSC=4, KEY={}))
        ev = self.dir / "ev"
        hr = self.dir / "hr"
        ev.write_text("")
        hr.write_text("")
        with mock.patch.dict("sys.modules", {"evdev": fake_evdev}), \
                mock.patch.object(cli, "_find_input_devices", return_value=(ev, hr)), \
                mock.patch("opensc3.cli.select.select", return_value=([], [], [])), \
                mock.patch("opensc3.cli.subprocess.run", return_value=mock.Mock(stdout="Volume: 1.00")), \
                contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["listen", "0"])
        self.assertEqual(code, 0)
        fake_dev.close.assert_called_once()

if __name__ == "__main__":
    unittest.main()
