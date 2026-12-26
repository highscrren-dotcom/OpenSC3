"""Интеграционные тесты `sc3d` (`opensc3/daemon.py`) целиком офлайн на `FakeCore(time_scale=40.0)`."""
import asyncio
import contextlib
import io
import json
import os
import stat
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from opensc3 import cli, ipc
from opensc3 import config as C
from opensc3 import daemon as D
from opensc3 import protocol as P
from opensc3 import reader as R
from opensc3 import write as W
from opensc3.app.fake import EQ_PLAIN, GATE_PLAIN, FakeAcp, FakeCore, FakeMeter, FakeNodes, FakeSession
from opensc3.model import Link, Live


def _wait_until(pred, timeout: float = 4.0, step: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(step)
    return bool(pred())


class _Tier2FakeAcp(FakeAcp):
    """Расширение `FakeAcp` для тестов Tier 2: синхронизирует `0x85`/`0x86` и принимает групповые кадры DRC."""

    def set_output(self, frame: bytes) -> None:
        P.check_frame(frame)
        ctrl, ln = frame[2], frame[3]
        if ln and ctrl != P.NAMES:
            idx = frame[4]
            count = (ln - 1) // 2
            vals = struct.unpack(f"<{count}h", frame[5: 5 + 2 * count])
            value = vals[0] if count == 1 else vals
            self.core.acp.append((ctrl, ln, self.core.clock(), threading.current_thread().name))
            self.core.writes.append((ctrl, idx, value))
            if count == 1:
                self.core.sc3_nodes[ctrl][idx] = vals[0]
                if ctrl == W.PITCH:
                    self.core.pitch[idx] = vals[0]
                elif ctrl == W.AUTOTUNE:
                    self.core.autotune[idx] = vals[0]
            else:
                off, need = W.DRC_GROUPS[idx]
                assert need == count
                self.core.sc3_nodes[ctrl][off: off + count] = list(vals)
            self.last = bytes([ctrl]) + bytes(P.REPORT - 1)
            return
        super().set_output(frame)


class _Tier2FakeCore(FakeCore):
    def open_sc3(self):
        session = super().open_sc3()
        assert isinstance(session, FakeSession)
        session.t = _Tier2FakeAcp(self)
        return session


def _extend_fake_nodes_for_tier2(core: FakeCore) -> None:
    """Добавляет синтетические узлы Tier 2 в `FakeCore`, чтобы проверять `dsp_full` без железа."""
    core.sc3_nodes.setdefault(W.PITCH, list(core.pitch))
    core.sc3_nodes.setdefault(W.AUTOTUNE, list(core.autotune))
    core.sc3_nodes.setdefault(W.VC, [0, 100, 100])
    core.sc3_nodes.setdefault(W.VC_PRO, [0, 100, 100])
    core.sc3_nodes.setdefault(W.ECHO, [0, 8000, 1000, 120, 1, 200])
    core.sc3_nodes.setdefault(W.REVERB, [0, 100, 50, 50, 50, 50, 0])
    core.sc3_nodes.setdefault(W.PLATE_REVERB, [0, 8000, 20, 10, 50, 50, 50, 50])
    core.sc3_nodes.setdefault(W.FREQ_SHIFTER, [0, 0])
    core.sc3_nodes.setdefault(W.HOWLING, [0, 0])
    core.sc3_nodes.setdefault(W.DRC_MUSIC, [0, 1000, 0, 700, 700, -2000, -2000, -2000, 4, 4, 4, 10, 10, 10, 100, 100, 100, 4096, 4096])
    core.sc3_nodes.setdefault(W.DRC_MON, [0, 1000, 0, 700, 700, -2000, -2000, -2000, 4, 4, 4, 10, 10, 10, 100, 100, 100, 4096, 4096])
    core.sc3_nodes.setdefault(W.DRC_REC, [0, 1000, 0, 700, 700, -2000, -2000, -2000, 4, 4, 4, 10, 10, 10, 100, 100, 100, 4096, 4096])
    for addr in (W.MUSIC_EQ1, W.MUSIC_EQ2, W.MON_EQ, W.REC_EQ):
        core.sc3_nodes.setdefault(addr, list(EQ_PLAIN))
    core.sc3_nodes.setdefault(W.MUSIC_GATE, list(GATE_PLAIN))
    for addr in (W.MUSIC_TRIM, W.MON_MIC_TRIM, W.MON_ECHO_TRIM, W.MON_REVERB_TRIM,
                 W.MON_MASTER_TRIM, W.FX_TRIM, W.PAD_TRIM, W.USB_MASTER_TRIM):
        core.sc3_nodes.setdefault(addr, [1, 0, 4096])


class DaemonHarness:
    def __init__(
        self,
        tmp: Path,
        cfg: C.Config | None = None,
        *,
        core: FakeCore | None = None,
        find_filter=None,
        allow_overlay_ws: bool = False,
    ):
        self.tmp = tmp
        self.cfg_dir = tmp / "config"
        self.data_dir = tmp / "data"
        self.run_dir = tmp / "run"
        self.cfg_path = self.cfg_dir / "opensc3" / "config.toml"
        self.baseline_path = self.data_dir / "opensc3" / "factory-v22.json"
        self.journal_path = tmp / "state" / "opensc3" / "writes.jsonl"
        self.sock_path = self.run_dir / "opensc3" / "sc3d.sock"
        if cfg is not None:
            C.save_config(cfg, self.cfg_path)
        self.core = core if core is not None else FakeCore("normal", time_scale=40.0)
        self.core.journal = self.journal_path
        self.daemon = D.Daemon(
            core=self.core,
            socket_path=self.sock_path,
            config_path=self.cfg_path,
            baseline_path=self.baseline_path,
            journal_path=self.journal_path,
            find_filter=find_filter,
            allow_overlay_ws=allow_overlay_ws,
        )
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        ready = threading.Event()
        err_box: list[BaseException] = []

        def runner():
            async def main():
                try:
                    await self.daemon.start()
                except BaseException as exc:  # noqa: BLE001
                    err_box.append(exc)
                    ready.set()
                    return
                ready.set()
                assert self.daemon._stop_event is not None
                await self.daemon._stop_event.wait()
                await self.daemon.stop()

            asyncio.run(main())

        self._thread = threading.Thread(target=runner, daemon=True)
        self._thread.start()
        ready.wait(timeout=5.0)
        if err_box:
            raise err_box[0]

    def stop(self) -> None:
        self.daemon.request_shutdown()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None


class DaemonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = {
            "XDG_CONFIG_HOME": str(self.root / "config"),
            "XDG_DATA_HOME": str(self.root / "data"),
            "XDG_STATE_HOME": str(self.root / "state"),
            "XDG_RUNTIME_DIR": str(self.root / "run"),
        }
        p_env = mock.patch.dict(os.environ, env)
        p_env.start()
        self.addCleanup(p_env.stop)

    def _start(
        self,
        cfg: C.Config | None = None,
        *,
        core: FakeCore | None = None,
        find_filter=None,
        allow_overlay_ws: bool = False,
    ) -> DaemonHarness:
        h = DaemonHarness(self.root, cfg, core=core, find_filter=find_filter, allow_overlay_ws=allow_overlay_ws)
        h.start()
        self.addCleanup(h.stop)
        return h

    def _wait_nodes(self, client: ipc.IpcClient) -> None:
        want = {f"{addr:#04x}" for addr in R.DSP_NODES}
        ok = _wait_until(lambda: want.issubset(client.call("state.snapshot")["state"]["sc3"]["nodes"]))
        self.assertTrue(ok, "демон не дочитал DSP_NODES")

    def _wait_write_done(self, stream: ipc.EventStream, job_id: str, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ev = stream.next(timeout=0.2)
            if ev and ev.get("event") == "write.done" and ev["data"].get("job_id") == job_id:
                return ev["data"]
        self.fail(f"не дождались write.done для {job_id}")

    def test_default_off_rejects_all_writes(self):
        h = self._start()
        with ipc.IpcClient(h.sock_path) as client:
            hello = client.call("session.hello")
            self.assertEqual(hello["config"]["safety"]["write_tier"], "off")
            self._wait_nodes(client)
            for method, params in (
                ("params.patch", {"items": {"mic.trim": 2}}),
                ("profile.apply", {"name": "podcast"}),
                ("write.undo", {}),
            ):
                with self.assertRaises(ipc.IpcError) as ctx:
                    client.call(method, params)
                self.assertEqual(ctx.exception.code, ipc.ERR_WRITE_DISABLED)
        self.assertEqual(h.core.writes, [])

    def test_dsp_safe_allows_tier1_and_rejects_tier2(self):
        cfg = C.Config(safety=C.SafetyConfig(write_tier="dsp_safe"))
        h = self._start(cfg)
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("write", "state"), timeout=2.0) as stream:
            self._wait_nodes(client)
            with self.assertRaises(ipc.IpcError) as ctx:
                client.call("params.patch", {"items": {"pitch.on": "on"}})
            self.assertEqual(ctx.exception.code, ipc.ERR_WRITE_DISABLED)
            self.assertEqual(ctx.exception.error_code, "TIER_DENIED")

            res = client.call("params.patch", {"items": {"mic.trim": 2, "eq.1.freq": 90}})
            done = self._wait_write_done(stream, res["job_id"])
            self.assertEqual(done["status"], "ok", done)
            self.assertEqual(h.core.sc3_nodes[W.MIC_TRIM][2], W.q12(2))

            # undo возвращает исходное
            undo_res = client.call("write.undo", {})
            self.assertIsNotNone(undo_res["job_id"])
            undo_done = self._wait_write_done(stream, undo_res["job_id"])
            self.assertEqual(undo_done["status"], "ok", undo_done)
            self.assertEqual(h.core.sc3_nodes[W.MIC_TRIM][2], 4096)

    def test_dsp_full_allows_voice_autotune_and_drc(self):
        core = _Tier2FakeCore("normal", time_scale=40.0)
        _extend_fake_nodes_for_tier2(core)
        cfg = C.Config(safety=C.SafetyConfig(write_tier="dsp_full"))
        h = self._start(cfg, core=core)
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("write",), timeout=2.0) as stream:
            self._wait_nodes(client)
            res = client.call(
                "params.patch",
                {"items": {"autotune.key": "X", "autotune.on": "on", "drc_rec.ratio": [3, 4, 5]}},
            )
            done = self._wait_write_done(stream, res["job_id"])
            self.assertEqual(done["status"], "ok", done)
            self.assertEqual(core.sc3_nodes[W.AUTOTUNE][1], ord("X"))
            self.assertEqual(core.sc3_nodes[W.DRC_REC][8:11], [3, 4, 5])

    def test_live_on_and_unknown_refuse_writes_and_polls(self):
        for live_mode in (Live.ON, Live.UNKNOWN):
            with self.subTest(live=live_mode):
                core = FakeCore("normal", time_scale=40.0)
                core.live = live_mode
                cfg = C.Config(safety=C.SafetyConfig(write_tier="dsp_safe"))
                h = self._start(cfg, core=core)
                with ipc.IpcClient(h.sock_path) as client:
                    with self.assertRaises(ipc.IpcError) as ctx:
                        client.call("params.patch", {"items": {"mic.trim": 2}})
                    self.assertEqual(ctx.exception.code, ipc.ERR_LIVE_GUARD_BLOCKED)
                time.sleep(0.1)
                self.assertEqual(core.sessions_opened, 0)
                self.assertEqual(core.writes, [])
                h.stop()

    def test_hotplug_auto_applies_active_profile(self):
        core = FakeCore("disconnected", time_scale=40.0)
        cfg = C.Config(
            safety=C.SafetyConfig(write_tier="dsp_safe"),
            profiles=C.ProfilesConfig(active="clean", auto_apply_on_hotplug=True, hotplug_settle_ms=500),
        )
        self._start(cfg, core=core)
        # Подключаем SC3 после старта службы
        core.plug(Link.CONNECTED)
        ok = _wait_until(lambda: core.sc3_nodes[W.GATE][0] == 0 and core.sc3_nodes[W.MIC_TRIM][2] == 4096 and bool(core.writes), timeout=5.0)
        self.assertTrue(ok, "автоприменение при подключении не сработало")
        self.assertEqual(core.sc3_nodes[W.VOICE_EQ][3], 0)

    def test_drift_monitor_notify_and_reapply_on_off(self):
        # Режим notify: только уведомление и перечитывание, без повторного применения
        core_n = FakeCore("normal", time_scale=40.0)
        core_n.autotune = [0, ord("B"), ord("u"), 0]
        cfg_n = C.Config(
            safety=C.SafetyConfig(write_tier="dsp_safe"),
            profiles=C.ProfilesConfig(active="clean", auto_apply_on_hotplug=False, on_button_overwrite="notify"),
        )
        h_n = self._start(cfg_n, core=core_n)
        with ipc.IpcClient(h_n.sock_path) as client, client.subscribe(("notice", "state", "write"), timeout=2.0) as stream:
            self._wait_nodes(client)
            core_n.press_voice("male")
            seen_drift = False
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not seen_drift:
                ev = stream.next(timeout=0.1)
                if ev and ev.get("event") == "notice" and ev["data"].get("kind") == "drift":
                    seen_drift = True
            self.assertTrue(seen_drift)
            core_n.pitch = [0, -40]
            time.sleep(0.25)
            self.assertEqual(core_n.writes, [])
        h_n.stop()

        # Режим reapply_on_off: после возврата обеих кнопок в выкл. — профиль применяется снова
        core_r = FakeCore("normal", time_scale=40.0)
        core_r.autotune = [0, ord("B"), ord("u"), 0]
        cfg_r = C.Config(
            safety=C.SafetyConfig(write_tier="dsp_safe"),
            profiles=C.ProfilesConfig(
                active="podcast", auto_apply_on_hotplug=False, on_button_overwrite="reapply_on_off"
            ),
        )
        h_r = self._start(cfg_r, core=core_r)
        with ipc.IpcClient(h_r.sock_path) as client, client.subscribe(("notice", "write"), timeout=2.0) as stream:
            self._wait_nodes(client)
            core_r.press_voice("robot")
            seen_drift = False
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not seen_drift:
                ev = stream.next(timeout=0.1)
                if ev and ev.get("event") == "notice" and ev["data"].get("kind") == "drift":
                    seen_drift = True
            self.assertTrue(seen_drift)
            core_r.pitch = [0, -40]
            core_r.autotune = [0, ord("B"), ord("u"), 0]
            ok = _wait_until(lambda: core_r.sc3_nodes[W.MIC_TRIM][2] == W.q12(6), timeout=5.0)
            self.assertTrue(ok, "reapply_on_off не вернул активный профиль")

    def test_profile_crud_factory_capture_and_ab_toggle(self):
        cfg = C.Config(
            safety=C.SafetyConfig(write_tier="dsp_safe"),
            profiles=C.ProfilesConfig(active="podcast", ab_slot_b="factory", auto_apply_on_hotplug=False),
        )
        h = self._start(cfg)
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("write",), timeout=2.0) as stream:
            self._wait_nodes(client)
            cap = client.call("factory.capture", {"source": "test_clean"})
            self.assertGreaterEqual(cap["node_count"], 3)
            self.assertTrue(h.baseline_path.is_file())
            raw_baseline = json.loads(h.baseline_path.read_text())
            self.assertNotIn("name", json.dumps(raw_baseline))

            saved = client.call("profile.save", {"name": "stream-talk", "title": "Стрим", "items": {"mic.trim": 3}})
            self.assertEqual(saved["name"], "stream-talk")
            listed = client.call("profile.list")
            names = [p["name"] for p in listed["profiles"]]
            self.assertIn("podcast", names)
            self.assertIn("clean", names)
            self.assertIn("factory", names)
            self.assertIn("stream-talk", names)

            # A/B: первый вызов переключает на слот b (factory), второй — на слот a (podcast)
            ab1 = client.call("profile.ab_toggle", {})
            self.assertEqual((ab1["slot"], ab1["profile"]), ("b", "factory"))
            self.assertEqual(self._wait_write_done(stream, ab1["job_id"])["status"], "ok")
            ab2 = client.call("profile.ab_toggle", {})
            self.assertEqual((ab2["slot"], ab2["profile"]), ("a", "podcast"))
            self.assertEqual(self._wait_write_done(stream, ab2["job_id"])["status"], "ok")
            self.assertEqual(h.core.sc3_nodes[W.MIC_TRIM][2], W.q12(6))

            deleted = client.call("profile.delete", {"name": "stream-talk"})
            self.assertEqual(deleted["deleted"], "stream-talk")

    def test_idempotency_and_write_cancel(self):
        cfg = C.Config(safety=C.SafetyConfig(write_tier="dsp_safe"))
        h = self._start(cfg)
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("write",), timeout=2.0) as stream:
            self._wait_nodes(client)
            r1 = client.call("params.patch", {"items": {"mic.trim": 1.5}, "idempotency_key": "k-1"})
            r2 = client.call("params.patch", {"items": {"mic.trim": 1.5}, "idempotency_key": "k-1"})
            self.assertEqual(r1["job_id"], r2["job_id"])
            self.assertTrue(r2.get("duplicate"))
            self.assertEqual(self._wait_write_done(stream, r1["job_id"])["status"], "ok")

            # Отмена многокадрового профиля
            rp = client.call("profile.apply", {"name": "podcast"})
            rc = client.call("write.cancel", {"job_id": rp["job_id"]})
            self.assertTrue(rc["cancelled"])
            done = self._wait_write_done(stream, rp["job_id"])
            self.assertEqual(done["status"], "cancelled")

    def test_circuit_breaker_and_device_refresh(self):
        core = FakeCore("normal", time_scale=40.0)
        core.fail_reads = 5
        h = self._start(core=core)
        with ipc.IpcClient(h.sock_path) as client:
            ok = _wait_until(lambda: client.call("state.snapshot")["circuit_open"], timeout=4.0)
            self.assertTrue(ok, "предохранитель 3 ошибок не сработал")
            ref = client.call("device.refresh")
            self.assertTrue(ref["circuit_reset"])
            ok2 = _wait_until(lambda: not client.call("state.snapshot")["circuit_open"] and bool(client.call("state.snapshot")["state"]["sc3"]["nodes"]), timeout=4.0)
            self.assertTrue(ok2)

    def test_read_section_and_mute_and_config_update(self):
        h = self._start(find_filter=lambda name: name == "my-voice-eq")
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("section", "config"), timeout=2.0) as stream:
            self._wait_nodes(client)
            res = client.call("device.read_section", {"section": "mic"})
            self.assertIn(W.VOICE_EQ, res["queued"])
            done = False
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline and not done:
                ev = stream.next(timeout=0.1)
                if ev and ev.get("event") == "section" and ev["data"].get("section") == "mic" and ev["data"].get("done"):
                    done = True
            self.assertTrue(done)

            m = client.call("audio.set_mute", {"muted": True})
            self.assertTrue(m["pw_muted"])
            self.assertTrue(h.core.pw_muted)

            updated = client.call(
                "config.update",
                {"pipewire.companion_filter_node": "my-voice-eq", "safety.write_tier": "dsp_safe"},
            )
            self.assertEqual(updated["safety"]["write_tier"], "dsp_safe")
            self.assertEqual(stat.S_IMODE(os.lstat(h.cfg_path).st_mode), 0o600)
            snap = client.call("state.snapshot")
            # В FakeCore EQ_PLAIN содержит активные фильтры -> при наличии companion_filter_node double_processing=True
            self.assertTrue(snap["double_processing"])

    def test_refcount_level_meter(self):
        h = self._start()
        with ipc.IpcClient(h.sock_path) as client:
            time.sleep(0.1)
            self.assertFalse(h.daemon.meter_running)
            with client.subscribe(("levels",), timeout=1.0) as stream:
                self.assertTrue(_wait_until(lambda: h.daemon.meter_running, timeout=2.0))
                ev = stream.next(timeout=1.0)
                self.assertIsNotNone(ev)
                self.assertEqual(ev["event"], "levels")
                self.assertIn("to_pc_db", ev["data"])
            self.assertTrue(_wait_until(lambda: not h.daemon.meter_running, timeout=2.0))

    def test_cli_routes_via_daemon_and_direct_flag(self):
        cfg = C.Config(safety=C.SafetyConfig(write_tier="dsp_safe"))
        h = self._start(cfg)
        with ipc.IpcClient(h.sock_path) as client:
            self._wait_nodes(client)

        with mock.patch.object(ipc, "default_socket_path", return_value=h.sock_path):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["daemon", "status"]), 0)
            self.assertIn("sc3d работает", out.getvalue())

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["status"]), 0)
            self.assertIn("через sc3d", out.getvalue())

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["set", "mic.trim", "2", "--write"]), 0)
            self.assertEqual(h.core.sc3_nodes[W.MIC_TRIM][2], W.q12(2))

            # --direct обходит sc3d
            with mock.patch("opensc3.obs.live_status", return_value=(Live.ON, 1.0)), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["status", "--direct"]), 3)

    def test_sd_notify_sends_ready_and_stopping_and_query_queued(self):
        import socket as sock_mod
        dgram_path = Path(self.tmp.name) / "notify.sock"
        srv = sock_mod.socket(sock_mod.AF_UNIX, sock_mod.SOCK_DGRAM)
        srv.bind(str(dgram_path))
        srv.settimeout(1.0)
        received: list[str] = []
        try:
            with mock.patch.dict(os.environ, {"NOTIFY_SOCKET": str(dgram_path)}):
                h = self._start()
                received.append(srv.recv(128).decode())
                with ipc.IpcClient(h.sock_path) as client:
                    ok = _wait_until(
                        lambda: client.call("state.snapshot").get("dsp_metrics") is not None,
                        timeout=4.0,
                    )
                    self.assertTrue(ok)
                    snap = client.call("state.snapshot")
                    self.assertIsNotNone(snap["state"]["sc3"]["dsp_load"])
                    self.assertIsNotNone(snap["dsp_metrics"]["cpuPct"])
                h.stop()
                received.append(srv.recv(128).decode())
        finally:
            srv.close()
        self.assertEqual(received, ["READY=1", "STOPPING=1"])

    def test_start_poll_queues_query_even_when_full_false(self):
        h = self._start()
        with ipc.IpcClient(h.sock_path) as client:
            self._wait_nodes(client)
        d = h.daemon
        # Эмулируем повторное открытие в окне full=False (недавняя отметка guard) при dsp_load=None
        d._guard.mark()
        d._stop_poll("reset")
        d._state = d.state.__class__(
            sc3=d.state.sc3.__class__(link=d.state.sc3.link, dsp_load=None),
            audio=d.state.audio,
            live=Live.OFF,
        )
        d._live = Live.OFF
        d._start_poll()
        self.assertIsNotNone(d._plan)
        self.assertIn(R.QUERY, d._plan.queue)

    def test_overlay_http_and_ws_serve_html_and_levels(self):
        import json
        import re
        import socket
        import urllib.error
        import urllib.request

        # Pick a free local port
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        h = self._start(allow_overlay_ws=True)
        with ipc.IpcClient(h.sock_path) as client:
            client.call("config.update", {"obs": {"overlay_ws_enabled": True, "overlay_ws_port": port}})
            self._wait_nodes(client)

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2.0) as resp:
            self.assertEqual(resp.status, 200)
            ctype = resp.headers.get("Content-Type", "")
            self.assertIn("text/html", ctype)
            csp = resp.headers.get("Content-Security-Policy", "")
            self.assertIn("default-src 'none'", csp)
            self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")
            html = resp.read().decode("utf-8")
            self.assertIn("OpenSC3 Overlay", html)
            self.assertIsNone(re.search(r"https?://", html))
            self.assertIn("hide_when_ok", html)

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2.0) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")
            payload = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(payload["ok"])

        req_post = urllib.request.Request(f"http://127.0.0.1:{port}/", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as post_ctx:
            urllib.request.urlopen(req_post, timeout=2.0)
        try:
            self.assertEqual(post_ctx.exception.code, 405)
        finally:
            post_ctx.exception.close()

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/nope", timeout=2.0)
        try:
            self.assertEqual(ctx.exception.code, 404)
        finally:
            ctx.exception.close()

        async def check_ws(path: str) -> dict:
            from websockets.asyncio.client import connect
            async with connect(f"ws://127.0.0.1:{port}{path}") as ws:
                raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                return json.loads(raw)

        for path in ("/", "/ws"):
            data = asyncio.run(check_ws(path))
            self.assertEqual(data["type"], "state")
            for k in (
                "link", "live", "live_since", "to_pc_db", "from_pc_db",
                "dsp_load_pct", "dsp_ram_pct", "mic_trim_db", "drift", "circuit_open", "profile_title",
            ):
                self.assertIn(k, data)

    def test_profile_duplicate_and_voices_list(self):
        h = self._start()
        with ipc.IpcClient(h.sock_path) as client:
            dup = client.call("profile.duplicate", {"src": "podcast", "name": "pod_copy", "title": "Копия"})
            self.assertEqual(dup["name"], "pod_copy")
            self.assertEqual(dup["title"], "Копия")
            self.assertFalse(dup["builtin"])
            with self.assertRaises(ipc.IpcError) as ctx:
                client.call("profile.duplicate", {"src": "podcast", "name": "clean"})
            self.assertEqual(ctx.exception.code, ipc.ERR_INVALID_PARAM)
            client.call(
                "profile.save",
                {
                    "name": "custom_v",
                    "title": "Мой голос",
                    "kind": "voice",
                    "tier": "dsp_full",
                    "items": [["vcpro.on", "on"], ["vcpro.pitch", 110], ["vcpro.formant", 90]],
                },
            )
            listed = client.call("profile.list")
            self.assertIn("voices", listed)
            self.assertTrue(any(v["name"] == "custom_v" for v in listed["voices"]))
            self.assertTrue(any(p["name"] == "pod_copy" for p in listed["profiles"]))

    def test_profile_save_voice_empty_snapshot_and_reserved_name(self):
        h = self._start()
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("section",), timeout=2.0) as stream:
            self._wait_nodes(client)
            with self.assertRaises(ipc.IpcError) as reserved_ctx:
                client.call(
                    "profile.save",
                    {
                        "name": "robot",
                        "title": "Подмена",
                        "kind": "voice",
                        "tier": "dsp_full",
                        "items": [["vcpro.on", "on"]],
                    },
                )
            self.assertEqual(reserved_ctx.exception.code, ipc.ERR_INVALID_PARAM)

            with self.assertRaises(ipc.IpcError) as empty_ctx:
                client.call(
                    "profile.save",
                    {"name": "auto_v", "title": "Авто голос", "kind": "voice", "tier": "dsp_full"},
                )
            self.assertEqual(empty_ctx.exception.code, ipc.ERR_INVALID_PARAM)
            self.assertIn("voice", empty_ctx.exception.message)

            done = False
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not done:
                ev = stream.next(timeout=0.1)
                if ev and ev.get("event") == "section" and ev["data"].get("section") == "voice" and ev["data"].get("done"):
                    done = True
            self.assertTrue(done, "демон не поставил и не завершил чтение секции voice")

            saved = client.call(
                "profile.save",
                {"name": "auto_v", "title": "Авто голос", "kind": "voice", "tier": "dsp_full"},
            )
            self.assertEqual(saved["name"], "auto_v")
            self.assertTrue(saved["items"])

    def test_milestone1_reliability_fixes(self):
        self.assertIn(0xA6, R.SECTION_NODES["mic"])
        mute_calls = 0

        class CountingCore(FakeCore):
            def get_mute(self, nodes):
                nonlocal mute_calls
                mute_calls += 1
                return super().get_mute(nodes)

        core = CountingCore("write", time_scale=40.0)
        core.live = Live.OFF
        cfg = C.update_config(C.Config(), {"safety": {"write_tier": "dsp_full"}})
        h = self._start(cfg, core=core)
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("levels", "notice", "write"), timeout=2.0) as st:
            self._wait_nodes(client)
            # За 0.3 с с активным LevelMeter (25 Гц) get_mute не должен опрашиваться 25 раз/с
            mute_calls = 0
            time.sleep(0.32)
            self.assertLessEqual(mute_calls, 2)

            # write.cancel с неверным job_id отклоняется, пока задание стоит в очереди
            orig_sleep = h.daemon._sleep
            h.daemon._sleep = lambda _s: time.sleep(0.05)
            try:
                resp = client.call("profile.apply", {"name": "podcast"})
                jid = resp["job_id"]
                with self.assertRaises(ipc.IpcError) as bad_cancel:
                    client.call("write.cancel", {"job_id": "wrong-id"})
                self.assertEqual(bad_cancel.exception.code, ipc.ERR_INVALID_PARAM)
                ok_cancel = client.call("write.cancel", {"job_id": jid})
                self.assertTrue(ok_cancel["cancelled"])
                self.assertEqual(ok_cancel["job_id"], jid)
                self._wait_write_done(st, jid, timeout=4.0)
            finally:
                h.daemon._sleep = orig_sleep

            # profile.ab_toggle без factory-эталона переключается на clean
            ab = client.call("profile.ab_toggle")
            self.assertTrue(ab["job_id"])
            done_ab = self._wait_write_done(st, ab["job_id"], timeout=5.0)
            self.assertEqual(done_ab["status"], "ok")

            # Дрейф сбрасывает state.profile
            h.daemon._handle_drift_event()
            self.assertEqual(client.call("state.snapshot")["state"]["profile"], "")

            # Программная запись 0x85 не вызывает ложный drift
            drifts_before = 0
            while st.next(timeout=0.02) is not None:
                pass
            pj = client.call("params.patch", {"items": [["pitch.semitones", -5.5], ["pitch.on", "on"]]})
            done_p = self._wait_write_done(st, pj["job_id"], timeout=5.0)
            self.assertEqual(done_p["status"], "ok")
            deadline = time.monotonic() + 0.4
            while time.monotonic() < deadline:
                ev = st.next(timeout=0.05)
                if ev and ev.get("event") == "notice" and ev["data"].get("kind") == "drift":
                    drifts_before += 1
            self.assertEqual(drifts_before, 0)

    def test_schedule_resets_grid_on_interval_change(self):
        cfg = C.update_config(C.Config(), {"polling": {"background_mode": "drift_only"}})
        d = D.Daemon(
            FakeCore("normal", time_scale=40.0),
            socket_path=self.root / "sched.sock",
            config_path=self.root / "sched.toml",
            baseline_path=self.root / "sched-base.json",
            journal_path=self.root / "sched.jsonl",
            allow_overlay_ws=False,
        )
        d._cfg = cfg
        d._mono = lambda: 350.0
        d._t0 = 100.0
        d._last = 350.0
        d._k = 500
        d._sched_interval = 0.5
        d._client_count = 0
        d._active_job = None

        # Переход с 0,5 с (k=500) на 2,0 с (drift_only) обязан сбросить сетку, а не прыгать в 100 + 501 * 2 = 1102 с
        d._schedule()
        self.assertAlmostEqual(d._at, 352.0)
        self.assertEqual(d._sched_interval, 2.0)

        # Возврат к активному клиенту (0,5 с) обязан перестроить сетку на 350,5 с
        d._client_count = 1
        d._schedule()
        self.assertAlmostEqual(d._at, 350.5)
        self.assertEqual(d._sched_interval, 0.5)
        d._close_wake_pipe()

    def test_overlay_origin_validation_and_profile_slug(self):
        import socket

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        h = self._start(allow_overlay_ws=True)
        with ipc.IpcClient(h.sock_path) as client:
            client.call("config.update", {"obs": {"overlay_ws_enabled": True, "overlay_ws_port": port}})
            self._wait_nodes(client)
        h.daemon._applied_profile = "podcast"

        async def ws_handshake(origin: str | None) -> tuple[int, dict | None]:
            from websockets.asyncio.client import connect
            from websockets.exceptions import InvalidStatus

            headers = {} if origin is None else {"Origin": origin}
            try:
                async with connect(
                    f"ws://127.0.0.1:{port}/ws",
                    additional_headers=headers,
                    origin=None,
                ) as ws:
                    raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                    return 101, json.loads(raw)
            except InvalidStatus as exc:
                self.assertEqual(exc.response.headers.get("Referrer-Policy"), "no-referrer")
                return exc.response.status_code, None

        status_evil, data_evil = asyncio.run(ws_handshake("https://evil.example"))
        self.assertEqual(status_evil, 403)
        self.assertIsNone(data_evil)

        for ok_origin in (None, "null", f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            with self.subTest(origin=ok_origin):
                status, data = asyncio.run(ws_handshake(ok_origin))
                self.assertEqual(status, 101)
                self.assertIsNotNone(data)
                self.assertEqual(data["profile_slug"], "podcast")

        # Несколько заголовков Origin также отклоняются
        from websockets.datastructures import Headers

        req = mock.Mock()
        req.headers = Headers([("Upgrade", "websocket"), ("Origin", "null"), ("Origin", f"http://127.0.0.1:{port}")])
        resp = h.daemon._handle_overlay_http(None, req)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")

    def test_overlay_stalled_client_evicted_without_blocking_healthy(self):
        d = D.Daemon(
            FakeCore("normal", time_scale=40.0),
            socket_path=self.root / "ov.sock",
            config_path=self.root / "ov.toml",
            baseline_path=self.root / "ov-base.json",
            journal_path=self.root / "ov.jsonl",
            allow_overlay_ws=False,
        )
        self.addCleanup(d._close_wake_pipe)
        received: list[str] = []
        healthy_at: list[float] = []
        closed_stalled: list[bool] = []

        class HealthyWs:
            async def send(self, payload: str) -> None:
                received.append(payload)
                healthy_at.append(time.monotonic())

            async def close(self) -> None:
                pass

        class StalledWs:
            async def send(self, _payload: str) -> None:
                await asyncio.sleep(5.0)

            async def close(self) -> None:
                closed_stalled.append(True)

        healthy = HealthyWs()
        stalled = StalledWs()
        d._overlay_clients.update({healthy, stalled})
        t0 = time.monotonic()
        asyncio.run(d._broadcast_overlay('{"type":"state"}'))
        elapsed = time.monotonic() - t0
        self.assertEqual(received, ['{"type":"state"}'])
        self.assertLess(healthy_at[0] - t0, 0.25)
        self.assertLess(elapsed, 1.5)
        self.assertIn(healthy, d._overlay_clients)
        self.assertNotIn(stalled, d._overlay_clients)
        self.assertTrue(closed_stalled)

    def test_tier_downgrade_cancels_dsp_full_job_and_keeps_dsp_safe(self):
        paused_mid_write = threading.Event()
        resume_write = threading.Event()

        class PausingTier2Core(_Tier2FakeCore):
            def live_status(self):
                if self.writes and not paused_mid_write.is_set() and len(self.writes) >= 1:
                    paused_mid_write.set()
                    resume_write.wait(timeout=3.0)
                return super().live_status()

        core = PausingTier2Core("normal", time_scale=40.0)
        _extend_fake_nodes_for_tier2(core)
        cfg = C.Config(safety=C.SafetyConfig(write_tier="dsp_full"))
        h = self._start(cfg, core=core)
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("write",), timeout=2.0) as stream:
            self._wait_nodes(client)
            res = client.call(
                "params.patch",
                {
                    "items": {
                        "autotune.key": "X",
                        "autotune.on": "on",
                        "drc_rec.ratio": [3, 4, 5],
                        "pitch.semitones": -2.0,
                    }
                },
            )
            self.assertTrue(paused_mid_write.wait(timeout=4.0), "запись dsp_full не дошла до паузы")
            updated = client.call("config.update", {"safety.write_tier": "dsp_safe"})
            self.assertEqual(updated["safety"]["write_tier"], "dsp_safe")
            resume_write.set()
            done = self._wait_write_done(stream, res["job_id"], timeout=5.0)
            self.assertEqual(done["status"], "cancelled", done)

            # Очередное задание dsp_safe при понижении dsp_full -> dsp_safe не отменяется
            client.call("config.update", {"safety.write_tier": "dsp_full"})
            safe_plan = W.plan_write([("mic.trim", 1.5)], allowed_tier="dsp_safe")
            full_plan = W.plan_write([("autotune.on", "on")], allowed_tier="dsp_full")
            with h.daemon._lock:
                h.daemon._active_job = D._WriteJob(
                    job_id="job-full-q", plan=full_plan, what="t", title="t", total=1
                )
            client.call("config.update", {"safety.write_tier": "dsp_safe"})
            full_done = self._wait_write_done(stream, "job-full-q", timeout=2.0)
            self.assertEqual(full_done["status"], "cancelled", full_done)

            client.call("config.update", {"safety.write_tier": "dsp_full"})
            with h.daemon._lock:
                h.daemon._active_job = D._WriteJob(
                    job_id="job-safe-q", plan=safe_plan, what="t", title="t", total=1
                )
            client.call("config.update", {"safety.write_tier": "dsp_safe"})
            safe_done = self._wait_write_done(stream, "job-safe-q", timeout=4.0)
            self.assertEqual(safe_done["status"], "ok", safe_done)

    def test_level_meter_restarts_when_nodes_change(self):
        meters: list[FakeMeter] = []

        class TrackingCore(FakeCore):
            def meter(self, nodes):
                m = FakeMeter(self)
                meters.append(m)
                return m

        core = TrackingCore("normal", time_scale=40.0)
        h = self._start(core=core)
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("levels",), timeout=2.0):
            self.assertTrue(_wait_until(lambda: len(meters) == 1 and meters[0].running, timeout=2.0))
            core.nodes = FakeNodes(
                source_id=51,
                source_name="alsa_input.fake-sc3-replugged",
                sink_id=52,
                sink_name="alsa_output.fake-sc3-replugged",
            )
            client.call("device.refresh")
            self.assertTrue(_wait_until(lambda: len(meters) >= 2 and meters[1].running, timeout=3.0))
            self.assertFalse(meters[0].running)
            self.assertTrue(meters[1].running)

    def test_write_history_rpc(self):
        cfg = C.Config(safety=C.SafetyConfig(write_tier="dsp_safe"))
        h = self._start(cfg)
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("write",), timeout=2.0) as stream:
            self._wait_nodes(client)
            r1 = client.call("params.patch", {"items": {"mic.trim": 2}})
            self.assertEqual(self._wait_write_done(stream, r1["job_id"])["status"], "ok")
            r2 = client.call("params.patch", {"items": {"mic.trim": 1}})
            self.assertEqual(self._wait_write_done(stream, r2["job_id"])["status"], "ok")

            hist = client.call("write.history")
            self.assertEqual(len(hist["sessions"]), 2)
            self.assertIn("mic.trim", hist["sessions"][0]["keys"])
            limited = client.call("write.history", {"limit": 1})
            self.assertEqual(len(limited["sessions"]), 1)
            clamped_low = client.call("write.history", {"limit": 0})
            self.assertEqual(len(clamped_low["sessions"]), 1)
            clamped_high = client.call("write.history", {"limit": 999})
            self.assertEqual(len(clamped_high["sessions"]), 2)
            with self.assertRaises(ipc.IpcError) as ctx:
                client.call("write.history", {"limit": True})
            self.assertEqual(ctx.exception.code, ipc.ERR_BAD_PARAMS)

    def test_broken_watcher_disables_after_three_oserrors(self):
        d = D.Daemon(
            FakeCore("normal", time_scale=40.0),
            socket_path=self.root / "watch.sock",
            config_path=self.root / "watch.toml",
            baseline_path=self.root / "watch-base.json",
            journal_path=self.root / "watch.jsonl",
            allow_overlay_ws=False,
        )
        self.addCleanup(d._close_wake_pipe)
        closed = False

        class FlakyWatcher:
            def __init__(self):
                self.fail = True

            def fileno(self) -> int:
                if self.fail:
                    raise OSError("bad watcher fd")
                return d._wake_r

            def poll(self) -> bool:
                return False

            def close(self) -> None:
                nonlocal closed
                closed = True

        w = FlakyWatcher()
        d._watcher = w
        with mock.patch.object(d, "_probe"):
            d._drain_watcher()
            self.assertIs(d._watcher, w)
            d._drain_watcher()
            self.assertIs(d._watcher, w)
            # Здоровый тик сбрасывает счётчик ошибок подряд
            w.fail = False
            d._drain_watcher()
            self.assertIs(d._watcher, w)
            w.fail = True
            d._drain_watcher()
            d._drain_watcher()
            self.assertIs(d._watcher, w)
            d._drain_watcher()
            self.assertIsNone(d._watcher)
            self.assertTrue(closed)

    def test_ab_toggle_resets_after_explicit_profile_apply(self):
        cfg = C.Config(
            safety=C.SafetyConfig(write_tier="dsp_safe"),
            profiles=C.ProfilesConfig(active="podcast", ab_slot_b="clean", auto_apply_on_hotplug=False),
        )
        h = self._start(cfg)
        with ipc.IpcClient(h.sock_path) as client, client.subscribe(("write",), timeout=2.0) as stream:
            self._wait_nodes(client)
            ab1 = client.call("profile.ab_toggle", {})
            self.assertEqual((ab1["slot"], ab1["profile"]), ("b", "clean"))
            self.assertEqual(self._wait_write_done(stream, ab1["job_id"])["status"], "ok")

            applied = client.call("profile.apply", {"name": "studio"})
            self.assertEqual(self._wait_write_done(stream, applied["job_id"])["status"], "ok")

            ab2 = client.call("profile.ab_toggle", {})
            self.assertEqual((ab2["slot"], ab2["profile"]), ("b", "clean"))
            self.assertEqual(self._wait_write_done(stream, ab2["job_id"])["status"], "ok")

    def test_metadata_core_close_and_verbose_parser(self):
        closed_core = False

        class ClosingCore(FakeCore):
            def close(self) -> None:
                nonlocal closed_core
                closed_core = True

        h = self._start(core=ClosingCore("normal", time_scale=40.0))
        with ipc.IpcClient(h.sock_path) as client:
            self._wait_nodes(client)
            cap = client.call("factory.capture", {"source": "meta_test"})
            self.assertTrue(cap["partial"])
            listed = client.call("profile.list")
            self.assertIn("voice_errors", listed)
            self.assertIsInstance(listed["voice_errors"], dict)
        h.stop()
        self.assertTrue(closed_core)
        self.assertTrue(D._build_parser().parse_args(["-v"]).verbose)
        self.assertTrue(D._build_parser().parse_args(["--verbose"]).verbose)
        self.assertFalse(D._build_parser().parse_args([]).verbose)


if __name__ == "__main__":
    unittest.main()
