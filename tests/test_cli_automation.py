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


if __name__ == "__main__":
    unittest.main()
