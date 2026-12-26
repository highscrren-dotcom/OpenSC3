"""Тесты CLI-команд автоматизации: `watch`, `ab`, `voice`, `electric`, `overlay`."""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from opensc3 import cli, ipc
from opensc3 import config as C
from opensc3 import write as W
from opensc3.app.fake import FakeCore
from opensc3.daemon import Daemon


class _DaemonFixture:
    def __init__(self, tmp_root: Path, *, write_tier: str = "dsp_full", overlay: bool = False, port: int = 4466):
        self.root = tmp_root
        self.sock_path = tmp_root / "run" / "sc3d.sock"
        self.cfg_path = tmp_root / "cfg" / "opensc3" / "config.toml"
        self.base_path = tmp_root / "data" / "opensc3" / "factory-v22.json"
        self.journal_path = tmp_root / "state" / "opensc3" / "writes.jsonl"
        cfg = C.Config(
            safety=C.SafetyConfig(write_tier=write_tier),
            polling=C.PollingConfig(background_mode="drift_only"),
            profiles=C.ProfilesConfig(ab_slot_b="clean"),
            obs=C.ObsConfig(overlay_ws_enabled=overlay, overlay_ws_port=port),
        )
        C.save_config(cfg, self.cfg_path)
        self.core = FakeCore("normal", time_scale=50.0)
        self.daemon = Daemon(
            self.core,
            socket_path=self.sock_path,
            config_path=self.cfg_path,
            baseline_path=self.base_path,
            journal_path=self.journal_path,
            allow_overlay_ws=overlay,
        )
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread = threading.Thread(target=self._run, name="test-cli-sc3d", daemon=True)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        loop.run_until_complete(self.daemon.start())
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(self.daemon.stop())
            loop.close()

    def start(self) -> None:
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise TimeoutError("test sc3d failed to start")

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5.0)


class CliAutomation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.no_sock = self.root / "no-sc3d.sock"
        self.env = {
            "XDG_CONFIG_HOME": str(self.root / "cfg"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_RUNTIME_DIR": str(self.root / "run"),
        }

    def _run_cli(self, argv: list[str], *, sock: Path | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        target_sock = self.no_sock if sock is None else sock
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(ipc, "default_socket_path", return_value=target_sock), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_electric_aliases_and_dry_run(self):
        self.assertEqual(cli.resolve_electric_key("Ab"), "a")
        self.assertEqual(cli.resolve_electric_key("G#"), "a")
        self.assertEqual(cli.resolve_electric_key("C#"), "d")
        self.assertEqual(cli.resolve_electric_key("chromatic"), "X")
        self.assertEqual(cli.resolve_electric_key("X"), "X")
        self.assertIsNone(cli.resolve_electric_key("off"))
        with self.assertRaises(ValueError):
            cli.resolve_electric_key("H#")

        code, out, err = self._run_cli(["electric", "C", "--snap", "u", "--accuracy", "5"])
        self.assertEqual(code, 0, err)
        self.assertIn("сухой прогон", out)
        self.assertIn("pitch.on", out)
        self.assertIn("autotune.key", out)

        code, out, err = self._run_cli(["electric", "X"])
        self.assertEqual(code, 0, err)
        self.assertIn("X", out)

        code, out, err = self._run_cli(["electric", "off"])
        self.assertEqual(code, 0, err)
        self.assertIn("autotune.on", out)

    def test_voice_list_show_and_dry_run(self):
        code, out, err = self._run_cli(["voice", "list"])
        self.assertEqual(code, 0, err)
        for slug in ("clear", "male", "female", "robot", "monster", "baby", "elder", "hall", "radio_fx"):
            self.assertIn(slug, out)

        code, out, err = self._run_cli(["voice", "show", "robot"])
        self.assertEqual(code, 0, err)
        self.assertIn("vcpro.formant", out)

        code, out, err = self._run_cli(["voice", "apply", "robot"])
        self.assertEqual(code, 0, err)
        self.assertIn("сухой прогон", out)

    def test_ab_dry_run_and_overlay_url_without_daemon(self):
        code, out, err = self._run_cli(["ab"])
        self.assertEqual(code, 0, err)
        self.assertIn("A/B:", out)
        self.assertIn("сухой прогон", out)

        code, out, err = self._run_cli(["overlay", "--url"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "http://127.0.0.1:4466/")

        code, out, _err = self._run_cli(["overlay", "--check"])
        self.assertEqual(code, 1)
        self.assertIn("выключен", out)

    def test_format_waybar(self):
        snap = {
            "profile_label": "Подкаст",
            "dsp_metrics": {"cpuPct": 74, "ramPct": 59},
            "state": {
                "live": "on",
                "sc3": {"link": "connected", "mic": {"muted": False}, "voice": "Robot", "electric_key": "C"},
                "audio": {"pw_muted": False},
            },
        }
        wb = cli.format_waybar(snap)
        self.assertIn("Подкаст", wb["text"])
        self.assertIn("onair", wb["class"])
        self.assertIn("CPU 74%", wb["tooltip"])

        wb_muted = cli.format_waybar({
            "state": {"live": "off", "sc3": {"link": "connected", "mic": {"muted": True}}, "audio": {"pw_muted": False}}
        })
        self.assertEqual(wb_muted["alt"], "muted-hw")
        self.assertIn("muted-hw", wb_muted["class"])

    def test_watch_ab_voice_electric_via_fake_daemon(self):
        fix = _DaemonFixture(self.root, write_tier="dsp_full")
        fix.start()
        self.addCleanup(fix.stop)

        # Wait until daemon reads SC3 nodes
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if W.AUTOTUNE in fix.daemon.state.sc3.nodes:
                break
            time.sleep(0.05)

        code, out, err = self._run_cli(["watch", "--once", "--format", "json", "--socket", str(fix.sock_path)],
                                       sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        msg = json.loads(out.strip())
        self.assertEqual(msg["event"], "snapshot")

        code, out, err = self._run_cli(["watch", "--once", "--format", "waybar", "--socket", str(fix.sock_path)],
                                       sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        wb = json.loads(out.strip())
        self.assertIn("text", wb)
        self.assertIn("class", wb)

        code, _out, err = self._run_cli(["electric", "C", "--snap", "u", "--accuracy", "5", "--write"],
                                        sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertEqual(fix.core.sc3_nodes[W.AUTOTUNE][0], 1)
        self.assertEqual(fix.core.sc3_nodes[W.AUTOTUNE][1], ord("C"))
        self.assertEqual(fix.core.sc3_nodes[W.AUTOTUNE][2], ord("u"))
        self.assertEqual(fix.core.sc3_nodes[W.AUTOTUNE][3], 5)

        code, _out, err = self._run_cli(["voice", "apply", "robot", "--write"], sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertEqual(fix.core.sc3_nodes[W.AUTOTUNE][0], 0)
        self.assertEqual(fix.core.sc3_nodes[W.VC_PRO][0], 1)

        code, _out, err = self._run_cli(["ab", "--write"], sock=fix.sock_path)
        self.assertEqual(code, 0, err)

    def test_milestone5_config_profile_voice_factory_daemon_and_json_cli(self):
        # config path/get/set/reset (local fallback without daemon)
        code, out, err = self._run_cli(["config", "path"])
        self.assertEqual(code, 0, err)
        self.assertTrue(out.strip().endswith("config.toml"))

        code, out, err = self._run_cli(["config", "set", "obs.overlay_ws_port", "4477"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "obs.overlay_ws_port = 4477")

        code, out, err = self._run_cli(["config", "get", "obs.overlay_ws_port", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), 4477)

        code, out, err = self._run_cli(["config", "set", "obs.overlay_ws_enabled", "true"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "obs.overlay_ws_enabled = true")

        code, out, err = self._run_cli(["config", "reset", "obs"])
        self.assertEqual(code, 0, err)
        code, out, err = self._run_cli(["config", "get", "obs.overlay_ws_port"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "4466")

        # params: eq.on & eq.pregain visible, repeated bands collapsed, --tier & --json
        code, out, err = self._run_cli(["params"])
        self.assertEqual(code, 0, err)
        self.assertIn("eq.on", out)
        self.assertIn("eq.pregain", out)
        self.assertIn("eq.1.freq", out)
        self.assertNotIn("eq.2.freq", out)
        self.assertNotIn("mon_eq.2.freq", out)

        code, out, err = self._run_cli(["params", "--tier", "dsp_safe", "--json"])
        self.assertEqual(code, 0, err)
        plist = json.loads(out)
        self.assertTrue(all(item["tier"] == "dsp_safe" for item in plist))
        self.assertTrue(any(item["key"] == "eq.pregain" for item in plist))

        # live --json (mock live_status)
        from opensc3 import obs as OBS
        from opensc3.model import Live
        with mock.patch.object(OBS, "live_status", return_value=(Live.OFF, None)):
            code, out, err = self._run_cli(["live", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["live"], "off")

        # undo --list and empty undo --write returns 0 without opening USB
        code, out, err = self._run_cli(["undo", "--list"])
        self.assertEqual(code, 0, err)
        self.assertIn("журнал пуст", out)
        with mock.patch.object(cli, "_write") as m_write:
            code, out, err = self._run_cli(["undo", "--write"])
        self.assertEqual(code, 0, err)
        self.assertIn("возвращать нечего", out)
        m_write.assert_not_called()

        # factory status (missing -> 1)
        code, out, _err = self._run_cli(["factory", "status", "--json"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["exists"])

        # profile save (--from dump), export, import, duplicate, delete
        dump_path = self.root / "sample-dump.json"
        dump_path.write_text(json.dumps({
            "nodes": {
                "0xac": {"values": [1, 0, 4096]},
                "0x82": {"values": [1, -4500, 2, 10, 100]},
                "0x88": {"values": [1, 120, 80]},
            }
        }), encoding="utf-8")
        code, out, err = self._run_cli(["profile", "save", "night-test", "Night Test", "--from", str(dump_path)])
        self.assertEqual(code, 0, err)
        self.assertIn("night-test", out)

        exp_path = self.root / "night-exp.toml"
        code, _out, err = self._run_cli(["profile", "export", "night-test", "-o", str(exp_path)])
        self.assertEqual(code, 0, err)
        self.assertTrue(exp_path.is_file())

        code, _out, err = self._run_cli(["profile", "import", str(exp_path), "--slug", "night-imp"])
        self.assertEqual(code, 0, err)

        code, _out, err = self._run_cli(["profile", "duplicate", "night-imp", "night-dup", "--title", "Night Dup"])
        self.assertEqual(code, 0, err)

        for slug in ("night-dup", "night-imp", "night-test"):
            code, _out, err = self._run_cli(["profile", "delete", slug])
            self.assertEqual(code, 0, err)

        # voice save (--from dump), duplicate, delete
        code, _out, err = self._run_cli(["voice", "save", "my-v", "My Voice", "--from", str(dump_path)])
        self.assertEqual(code, 0, err)
        code, _out, err = self._run_cli(["voice", "duplicate", "my-v", "my-v2", "--title", "My Voice 2"])
        self.assertEqual(code, 0, err)
        for slug in ("my-v2", "my-v"):
            code, _out, err = self._run_cli(["voice", "delete", slug])
            self.assertEqual(code, 0, err)

        # daemon status --json, refresh, cancel, section, status --json, factory capture via daemon, config via daemon
        fix = _DaemonFixture(self.root, write_tier="off")
        fix.start()
        self.addCleanup(fix.stop)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if W.MIC_TRIM in fix.daemon.state.sc3.nodes:
                break
            time.sleep(0.05)

        code, out, err = self._run_cli(["daemon", "status", "--json", "--socket", str(fix.sock_path)],
                                       sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertIn("snapshot", json.loads(out))

        code, out, err = self._run_cli(["status", "--json"], sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertIn("state", json.loads(out))

        code, out, err = self._run_cli(["daemon", "refresh", "--json", "--socket", str(fix.sock_path)],
                                       sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["ok"])

        code, out, err = self._run_cli(["daemon", "cancel", "--json", "--socket", str(fix.sock_path)],
                                       sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertFalse(json.loads(out)["cancelled"])

        code, out, err = self._run_cli(["daemon", "section", "voice", "--json", "--socket", str(fix.sock_path)],
                                       sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["section"], "voice")

        code, out, err = self._run_cli(["config", "set", "ui.language", "en", "--socket", str(fix.sock_path)],
                                       sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertEqual(fix.daemon.config.ui.language, "en")

        code, out, err = self._run_cli(["factory", "capture", "--socket", str(fix.sock_path)],
                                       sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertIn("через sc3d", out)
        self.assertTrue(fix.base_path.is_file())

        code, out, err = self._run_cli(["factory", "status", "-o", str(fix.base_path), "--json"])
        self.assertEqual(code, 0, err)
        fst = json.loads(out)
        self.assertTrue(fst["exists"])
        self.assertGreater(fst["node_count"], 0)
        self.assertEqual(fst["source"], "cli_daemon_capture")
        self.assertNotIn("captured_at", fst)

        # profile duplicate kind="voice" via daemon RPC
        with ipc.IpcClient(fix.sock_path, timeout=2.0) as client:
            dup_res = client.call("profile.duplicate", {"src": "robot", "name": "robot-copy", "kind": "voice"})
            self.assertEqual(dup_res["name"], "robot-copy")
            client.call("profile.delete", {"name": "robot-copy", "kind": "voice"})

        # overlay check bypasses HTTP_PROXY via build_opener(ProxyHandler({})) and closes HTTPError
        import urllib.error
        import urllib.request
        fake_err = urllib.error.HTTPError("http://127.0.0.1:4466/health", 503, "Service Unavailable", {}, io.BytesIO(b""))
        fake_opener = mock.Mock()
        fake_opener.open.side_effect = fake_err
        with mock.patch.object(urllib.request, "build_opener", return_value=fake_opener) as m_build:
            code, _out, _err = self._run_cli(["overlay", "--check"], sock=fix.sock_path)
        self.assertEqual(code, 1)
        m_build.assert_called_once()
        self.assertTrue(fake_err.closed)

    def test_doctor_fresh_install_json_and_report(self):
        import ctypes
        import importlib.util

        from opensc3 import obs as OBS
        from opensc3 import pipewire as PW
        from opensc3.model import Live

        usb_dev = self.root / "usb" / "3-1"
        usb_dev.mkdir(parents=True)
        (usb_dev / "busnum").write_text("3\n", encoding="utf-8")
        (usb_dev / "devnum").write_text("7\n", encoding="utf-8")
        (usb_dev / "speed").write_text("480\n", encoding="utf-8")
        rule = self.root / "70-fifine-sc3.rules"
        rule.write_text(cli.REPO_RULE.read_text(encoding="utf-8"), encoding="utf-8")
        fake_ev = self.root / "event99"
        fake_hr = self.root / "hidraw99"
        fake_ev.write_text("", encoding="utf-8")
        fake_hr.write_text("", encoding="utf-8")

        real_access = os.access
        real_exists = Path.exists
        real_find_spec = importlib.util.find_spec

        def fake_access(path, mode):
            s = str(path)
            if s == "/dev/bus/usb/003/007":
                return True
            if s in (str(fake_ev), str(fake_hr)):
                return False
            return real_access(path, mode)

        def fake_exists(path_obj: Path) -> bool:
            if str(path_obj) == "/proc/asound/SC3":
                return True
            return real_exists(path_obj)

        def fake_find_spec(name: str, *args, **kwargs):
            if name in ("evdev", "websockets", "pyudev"):
                return None
            return real_find_spec(name, *args, **kwargs)

        # Seed a journal entry so --report includes recent_sessions.
        journal = self.root / "state" / "opensc3" / "writes.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text(
            json.dumps({"time": 1700000000.0, "session": "s1", "what": "set mic.trim 1", "op": "intent", "key": "mic.trim"})
            + "\n"
            + json.dumps({"time": 1700000001.0, "session": "s1", "what": "set mic.trim 1", "op": "write", "key": "mic.trim"})
            + "\n"
            + json.dumps({"time": 1700000002.0, "session": "s1", "what": "set mic.trim 1", "op": "end"})
            + "\n",
            encoding="utf-8",
        )

        secret_err = 'auth failed server_password="TOPSECRET123" details'
        nodes = PW.Sc3Nodes(56, "alsa_input.sc3", 38, "alsa_output.sc3")
        with mock.patch.object(cli, "_usb_dev", return_value=usb_dev), \
                mock.patch.object(cli, "_rule", return_value=rule), \
                mock.patch.object(cli, "_find_input_devices", return_value=(fake_ev, fake_hr)), \
                mock.patch.object(cli, "_open", side_effect=AssertionError("doctor must not open USB")), \
                mock.patch.object(os, "access", side_effect=fake_access), \
                mock.patch.object(Path, "exists", fake_exists), \
                mock.patch.object(ctypes, "CDLL", return_value=object()), \
                mock.patch.object(importlib.util, "find_spec", side_effect=fake_find_spec), \
                mock.patch.object(PW, "find_sc3", return_value=nodes), \
                mock.patch.object(OBS, "live_status_detail", return_value=(Live.UNKNOWN, None, secret_err)), \
                mock.patch.object(W, "default_journal", return_value=journal):
            code, out, err = self._run_cli(["doctor"])
            self.assertEqual(code, 0, f"stderr={err}\nstdout={out}")
            self.assertIn("всё в порядке", out)
            self.assertIn("pw-play", out)
            self.assertIn("sc3d:", out)
            self.assertIn("config.toml:", out)
            self.assertIn("factory-v22.json:", out)
            self.assertIn("PipeWire SC3:", out)
            self.assertIn("OBS LiveGuard: UNKNOWN", out)
            self.assertNotIn("TOPSECRET123", out)

            code, out, err = self._run_cli(["doctor", "--json"])
            self.assertEqual(code, 0, err)
            self.assertNotIn("TOPSECRET123", out)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["bad_count"], 0)
            self.assertIn("pw-play", payload["tools"])
            self.assertFalse(payload["sc3d"]["running"])
            self.assertEqual(payload["config"]["write_tier"], "off")
            self.assertFalse(payload["factory"]["exists"])
            self.assertTrue(payload["pipewire"]["present"])
            self.assertEqual(payload["obs"]["live"], "unknown")
            self.assertNotIn("TOPSECRET123", payload["obs"]["detail"])

            rep_path = self.root / "doctor-report.txt"
            code, out, err = self._run_cli(["doctor", "--report", "-o", str(rep_path)])
            self.assertEqual(code, 0, err)
            self.assertTrue(rep_path.is_file())
            self.assertEqual(rep_path.stat().st_mode & 0o777, 0o600)
            rep_text = rep_path.read_text(encoding="utf-8")
            self.assertIn("OpenSC3 bug-report bundle", rep_text)
            self.assertIn("recent_sessions: 1", rep_text)
            self.assertNotIn("TOPSECRET123", rep_text)

            rep_json = self.root / "doctor-report.json"
            code, _out, err = self._run_cli(["doctor", "--report", "--json", "-o", str(rep_json)])
            self.assertEqual(code, 0, err)
            rj = json.loads(rep_json.read_text(encoding="utf-8"))
            self.assertIn("bundle", rj)
            self.assertEqual(len(rj["bundle"]["recent_sessions"]), 1)
            self.assertNotIn("TOPSECRET123", json.dumps(rj))

            # Symlink target & symlink parent refusal for doctor --report -o
            victim = self.root / "victim.txt"
            victim.write_text("KEEP", encoding="utf-8")
            sym_target = self.root / "rep-link.txt"
            sym_target.symlink_to(victim)
            code, _out, err = self._run_cli(["doctor", "--report", "-o", str(sym_target)])
            self.assertEqual(code, 1)
            self.assertIn("симлинк", err)
            self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP")

            real_dir = self.root / "real-dir"
            real_dir.mkdir()
            sym_dir = self.root / "sym-dir"
            sym_dir.symlink_to(real_dir)
            code, _out, err = self._run_cli(["doctor", "--report", "-o", str(sym_dir / "out.txt")])
            self.assertEqual(code, 1)
            self.assertIn("симлинк", err)
            self.assertFalse((real_dir / "out.txt").exists())

        # Missing USB device still yields exit 1 with software checks present in JSON.
        with mock.patch.object(cli, "_usb_dev", return_value=None), \
                mock.patch.object(cli, "_rule", return_value=None), \
                mock.patch.object(cli, "_open", side_effect=AssertionError("doctor must not open USB")), \
                mock.patch.object(PW, "find_sc3", return_value=None), \
                mock.patch.object(OBS, "live_status_detail", return_value=(Live.OFF, None, "")):
            code, out, _err = self._run_cli(["doctor", "--json"])
        self.assertEqual(code, 1)
        miss = json.loads(out)
        self.assertFalse(miss["ok"])
        self.assertGreaterEqual(miss["bad_count"], 1)
        self.assertIn("config", miss)
        self.assertIn("factory", miss)
        self.assertIn("obs", miss)

        # Running fake sc3d is reported accurately.
        fix = _DaemonFixture(self.root, write_tier="off")
        fix.start()
        self.addCleanup(fix.stop)
        with mock.patch.object(cli, "_usb_dev", return_value=usb_dev), \
                mock.patch.object(cli, "_rule", return_value=rule), \
                mock.patch.object(cli, "_find_input_devices", return_value=(fake_ev, fake_hr)), \
                mock.patch.object(os, "access", side_effect=fake_access), \
                mock.patch.object(Path, "exists", fake_exists), \
                mock.patch.object(ctypes, "CDLL", return_value=object()), \
                mock.patch.object(importlib.util, "find_spec", side_effect=fake_find_spec), \
                mock.patch.object(PW, "find_sc3", return_value=nodes), \
                mock.patch.object(OBS, "live_status_detail", return_value=(Live.OFF, None, "")):
            code, out, err = self._run_cli(["doctor", "--json"], sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        d_info = json.loads(out)["sc3d"]
        self.assertTrue(d_info["running"])
        self.assertEqual(d_info["protocol_version"], ipc.PROTOCOL_VERSION)
        self.assertIn("link", d_info)
        self.assertIn("live", d_info)

    def test_set_group_param_csv_and_json_array(self):
        code_csv, out_csv, err_csv = self._run_cli(["set", "drc_mon.threshold", "-24,-22,-20", "--dry-run"])
        self.assertEqual(code_csv, 0, err_csv)
        self.assertIn("drc_mon.threshold", out_csv)
        self.assertIn("a5 5a 9e 07 04", out_csv)

        code_json, out_json, err_json = self._run_cli(["set", "drc_mon.threshold", "[-24,-22,-20]", "--dry-run"])
        self.assertEqual(code_json, 0, err_json)
        self.assertIn("a5 5a 9e 07 04", out_json)
        self.assertEqual(out_csv, out_json)

        code_q, out_q, err_q = self._run_cli(["set", "drc_mon.q", "0.7,0.8", "--dry-run"])
        self.assertEqual(code_q, 0, err_q)
        self.assertIn("drc_mon.q", out_q)
        self.assertIn("a5 5a 9e 05 03", out_q)

        for bad in ("-24,-22", "[true,-22,-20]", "-24,,-20", '{"a": 1}', "[NaN,0,0]", ""):
            with self.subTest(bad=bad):
                code, _out, err = self._run_cli(["set", "drc_mon.threshold", bad, "--dry-run"])
                self.assertEqual(code, 1)
                self.assertIn("✗", err)

    def test_profile_and_voice_rename_export_import_and_symlink_refusals(self):
        from opensc3 import profiles as PR
        from opensc3.device import Sc3
        from tests.fake import FakeTransport

        dump_path = self.root / "sample-dump.json"
        dump_path.write_text(json.dumps({
            "nodes": {
                "0xac": {"values": [1, 0, 4096]},
                "0x82": {"values": [1, -4500, 2, 10, 100]},
                "0x88": {"values": [1, 120, 80]},
            }
        }), encoding="utf-8")

        # Local profile rename + export/import safety
        code, _out, err = self._run_cli(["profile", "save", "old-prof", "Old Prof", "--from", str(dump_path)])
        self.assertEqual(code, 0, err)
        code, out, err = self._run_cli(["profile", "rename", "old-prof", "new-prof", "--title", "New Prof"])
        self.assertEqual(code, 0, err)
        self.assertIn("new-prof", out)
        self.assertIn("New Prof", out)
        code, lst, err = self._run_cli(["profile", "list"])
        self.assertEqual(code, 0, err)
        self.assertNotIn("old-prof", lst)
        self.assertIn("new-prof", lst)
        self.assertIn("New Prof", lst)

        # Profile export -o symlink target & symlink parent refusal
        victim = self.root / "victim.toml"
        victim.write_text("UNTOUCHED", encoding="utf-8")
        sym_exp = self.root / "exp-link.toml"
        sym_exp.symlink_to(victim)
        code, _out, err = self._run_cli(["profile", "export", "new-prof", "-o", str(sym_exp)])
        self.assertEqual(code, 1)
        self.assertIn("симлинк", err)
        self.assertEqual(victim.read_text(encoding="utf-8"), "UNTOUCHED")

        real_dir = self.root / "exp-real"
        real_dir.mkdir()
        sym_dir = self.root / "exp-symdir"
        sym_dir.symlink_to(real_dir)
        code, _out, err = self._run_cli(["profile", "export", "new-prof", "-o", str(sym_dir / "p.toml")])
        self.assertEqual(code, 1)
        self.assertIn("симлинк", err)

        # Profile import symlink & oversize refusal
        good_prof_toml = self.root / "good-prof.toml"
        code, _out, err = self._run_cli(["profile", "export", "new-prof", "-o", str(good_prof_toml)])
        self.assertEqual(code, 0, err)
        sym_imp = self.root / "imp-link.toml"
        sym_imp.symlink_to(good_prof_toml)
        code, _out, err = self._run_cli(["profile", "import", str(sym_imp), "--slug", "evil-prof"])
        self.assertEqual(code, 1)
        self.assertIn("симлинк", err)

        big_toml = self.root / "big.toml"
        big_toml.write_text("a" * (PR.MAX_PROFILE_BYTES + 16), encoding="utf-8")
        code, _out, err = self._run_cli(["profile", "import", str(big_toml), "--slug", "big-prof"])
        self.assertEqual(code, 1)
        self.assertIn("велик", err)

        # Local voice rename, export (stdout & -o), import (+ --slug + reserved check + symlink/oversize)
        code, _out, err = self._run_cli(["voice", "save", "old-v", "Old Voice", "--from", str(dump_path)])
        self.assertEqual(code, 0, err)
        code, out, err = self._run_cli(["voice", "rename", "old-v", "new-v", "--title", "New Voice"])
        self.assertEqual(code, 0, err)
        self.assertIn("new-v", out)

        code, v_stdout, err = self._run_cli(["voice", "export", "new-v"])
        self.assertEqual(code, 0, err)
        self.assertIn('name = "new-v"', v_stdout)

        v_exp = self.root / "new-v.toml"
        code, _out, err = self._run_cli(["voice", "export", "new-v", "-o", str(v_exp), "--tier", "dsp_full"])
        self.assertEqual(code, 0, err)
        self.assertTrue(v_exp.is_file())

        code, _out, err = self._run_cli(["voice", "import", str(v_exp), "--slug", "imp-v"])
        self.assertEqual(code, 0, err)
        code, v_list, err = self._run_cli(["voice", "list"])
        self.assertEqual(code, 0, err)
        self.assertIn("imp-v", v_list)
        self.assertNotIn("old-v", v_list)

        code, _out, err = self._run_cli(["voice", "import", str(v_exp), "--slug", "robot"])
        self.assertEqual(code, 1)
        self.assertIn("зарезервировано", err)

        code, _out, err = self._run_cli(["voice", "export", "new-v", "-o", str(sym_exp)])
        self.assertEqual(code, 1)
        self.assertIn("симлинк", err)
        self.assertEqual(victim.read_text(encoding="utf-8"), "UNTOUCHED")

        code, _out, err = self._run_cli(["voice", "export", "new-v", "-o", str(sym_dir / "v.toml")])
        self.assertEqual(code, 1)
        self.assertIn("симлинк", err)

        sym_vimp = self.root / "vimp-link.toml"
        sym_vimp.symlink_to(v_exp)
        code, _out, err = self._run_cli(["voice", "import", str(sym_vimp), "--slug", "evil-v"])
        self.assertEqual(code, 1)
        self.assertIn("симлинк", err)

        code, _out, err = self._run_cli(["voice", "import", str(big_toml), "--slug", "big-v"])
        self.assertEqual(code, 1)
        self.assertIn("велик", err)

        # dump -o symlink target & symlink parent refusal
        dump_sym = self.root / "dump-link.json"
        dump_sym.symlink_to(victim)

        @contextlib.contextmanager
        def fake_acp():
            yield Sc3(FakeTransport(), delay=0)

        with mock.patch.object(cli, "_acp", fake_acp):
            code, _out, err = self._run_cli(["dump", "-o", str(dump_sym)])
            self.assertEqual(code, 1)
            self.assertIn("симлинк", err)
            self.assertEqual(victim.read_text(encoding="utf-8"), "UNTOUCHED")

            code, _out, err = self._run_cli(["dump", "-o", str(sym_dir / "dump.json")])
            self.assertEqual(code, 1)
            self.assertIn("симлинк", err)

        # Rename via fake sc3d RPC
        fix = _DaemonFixture(self.root, write_tier="off")
        fix.start()
        self.addCleanup(fix.stop)
        code, out, err = self._run_cli(["profile", "rename", "new-prof", "rpc-prof", "--title", "RPC Prof"],
                                       sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertIn("rpc-prof", out)
        code, out, err = self._run_cli(["voice", "rename", "imp-v", "rpc-v", "--title", "RPC Voice"],
                                       sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertIn("rpc-v", out)

    def test_undo_list_json_limit_and_dsp_full_dry_run(self):
        journal = self.root / "state" / "opensc3" / "writes.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for idx in range(1, 7):
            sid = f"s{idx}"
            rows += [
                {"time": 1700000000.0 + idx * 10, "session": sid, "what": f"set mic.trim {idx}",
                 "op": "intent", "key": "mic.trim", "before": 4096, "value": 4096 + idx},
                {"time": 1700000001.0 + idx * 10, "session": sid, "what": f"set mic.trim {idx}",
                 "op": "write", "key": "mic.trim", "before": 4096, "value": 4096 + idx, "readback": 4096 + idx},
                {"time": 1700000002.0 + idx * 10, "session": sid, "what": f"set mic.trim {idx}", "op": "end"},
            ]
        # Newest session (s7) touches a dsp_full parameter.
        rows += [
            {"time": 1700000100.0, "session": "s7", "what": "set autotune.accuracy 7",
             "op": "intent", "key": "autotune.accuracy", "before": 3, "value": 7},
            {"time": 1700000101.0, "session": "s7", "what": "set autotune.accuracy 7",
             "op": "write", "key": "autotune.accuracy", "before": 3, "value": 7, "readback": 7},
            {"time": 1700000102.0, "session": "s7", "what": "set autotune.accuracy 7", "op": "end"},
        ]
        journal.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

        with mock.patch.object(W, "default_journal", return_value=journal):
            code, out, err = self._run_cli(["undo", "--list", "--json", "--limit", "5"])
            self.assertEqual(code, 0, err)
            sessions = json.loads(out)
            self.assertEqual([s["session"] for s in sessions], ["s7", "s6", "s5", "s4", "s3"])
            self.assertEqual(sessions[0]["keys"], ["autotune.accuracy"])
            self.assertEqual(sessions[0]["count"], 1)

            # Dry-run on dsp_full session succeeds without --tier.
            code, out, err = self._run_cli(["undo"])
            self.assertEqual(code, 0, err)
            self.assertIn("сухой прогон", out)
            self.assertIn("autotune.accuracy", out)

            # --write still enforces configured tier (default off -> dsp_safe).
            code, _out, err = self._run_cli(["undo", "--write"])
            self.assertEqual(code, 1)
            self.assertIn("dsp_full", err)

        for bad_argv in (["undo", "--limit", "0"], ["undo", "--json"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                cli.main(bad_argv)

        # Via fake sc3d write.history RPC
        fix = _DaemonFixture(self.root, write_tier="off")
        fix.start()
        self.addCleanup(fix.stop)
        code, out, err = self._run_cli(["undo", "--list", "--json", "--limit", "3"], sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        daemon_sessions = json.loads(out)
        self.assertEqual([s["session"] for s in daemon_sessions], ["s7", "s6", "s5"])

    def test_ab_prints_actual_target_and_factory_partial_warning(self):
        fix = _DaemonFixture(self.root, write_tier="dsp_full")
        cfg = C.update_config(
            C.load_config(fix.cfg_path),
            {"profiles.active": "podcast", "profiles.ab_slot_b": "clean", "profiles.auto_apply_on_hotplug": False},
        )
        C.save_config(cfg, fix.cfg_path)
        fix.daemon._cfg = cfg
        fix.start()
        self.addCleanup(fix.stop)

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if W.MIC_TRIM in fix.daemon.state.sc3.nodes:
                break
            time.sleep(0.05)

        code, out_b, err = self._run_cli(["ab", "--write"], sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertIn("ab clean (слот B)", out_b)

        # Wait until sc3d finishes clearing active_job/in_apply after emitting write.done.
        idle_deadline = time.monotonic() + 5.0
        while time.monotonic() < idle_deadline:
            with ipc.IpcClient(fix.sock_path, timeout=1.0) as client:
                snap = client.call("state.snapshot")
            if snap.get("active_job") is None:
                break
            time.sleep(0.02)

        code, out_a, err = self._run_cli(["ab", "--write"], sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertIn("ab podcast (слот A)", out_a)

        # Partial factory.capture warning via sc3d
        with mock.patch.object(
            ipc.IpcClient,
            "call",
            side_effect=lambda method, params=None, timeout=None: (
                {"path": str(fix.base_path), "node_count": 12, "partial": True}
                if method == "factory.capture" else {"protocol_version": ipc.PROTOCOL_VERSION}
            ),
        ):
            code, out, err = self._run_cli(["factory", "capture"], sock=fix.sock_path)
        self.assertEqual(code, 0, err)
        self.assertIn("sc3 factory capture --direct", out)
        self.assertIn("44", out)

    def test_completions_parity(self):
        import argparse

        captured: list[argparse.ArgumentParser] = []

        class _Stop(Exception):
            pass

        def spy_parse_args(self_ap, args=None, namespace=None):
            captured.append(self_ap)
            raise _Stop()

        with mock.patch.object(argparse.ArgumentParser, "parse_args", spy_parse_args), self.assertRaises(_Stop):
            cli.main([])

        self.assertEqual(len(captured), 1)
        ap = captured[0]
        sub_action = next(a for a in ap._actions if isinstance(a, argparse._SubParsersAction))
        top_cmds = set(sub_action.choices.keys())
        cfg_keys = {f"{sec}.{field}" for sec, fields in C._SECTION_FIELDS.items() for field in fields}

        comp_dir = Path(__file__).resolve().parent.parent / "completions"
        files = {
            name: (comp_dir / name).read_text(encoding="utf-8")
            for name in ("sc3.fish", "sc3.bash", "_sc3")
        }
        for name, text in files.items():
            for cmd in sorted(top_cmds):
                with self.subTest(file=name, cmd=cmd):
                    self.assertRegex(text, rf"(?<![A-Za-z0-9_-]){cmd}(?![A-Za-z0-9_-])")
            for key in sorted(cfg_keys):
                with self.subTest(file=name, cfg_key=key):
                    self.assertIn(key, text)
            for token in ("--report", "--limit", "--json", "rename", "export", "import", "--slug", "--title", "--output"):
                needle = f"-l {token[2:]}" if (name == "sc3.fish" and token.startswith("--")) else token
                with self.subTest(file=name, token=needle):
                    self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
