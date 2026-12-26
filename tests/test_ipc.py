"""Тесты локального Unix-сокет IPC (`opensc3/ipc.py`): права, SO_PEERCRED, JSON-RPC 2.0, NDJSON, сериализация."""
import asyncio
import json
import os
import socket
import stat
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from opensc3 import ipc
from opensc3.model import AppState, AudioState, Channel, Link, Live, Sc3State


def _run_server_in_thread(server: ipc.IpcServer):
    ready = threading.Event()
    stop_ev: list[asyncio.Event] = []
    loop_box: list[asyncio.AbstractEventLoop] = []
    err_box: list[BaseException] = []

    def runner():
        async def main():
            ev = asyncio.Event()
            stop_ev.append(ev)
            loop_box.append(asyncio.get_running_loop())
            try:
                await server.start()
            except BaseException as exc:  # noqa: BLE001
                err_box.append(exc)
                ready.set()
                return
            ready.set()
            await ev.wait()
            await server.stop()

        asyncio.run(main())

    th = threading.Thread(target=runner, daemon=True)
    th.start()
    ready.wait(timeout=3.0)
    if err_box:
        th.join(timeout=2.0)
        raise err_box[0]

    def shutdown():
        if loop_box and stop_ev:
            loop_box[0].call_soon_threadsafe(stop_ev[0].set)
        th.join(timeout=3.0)

    return loop_box[0], shutdown


class DefaultSocketPath(unittest.TestCase):
    def test_uses_xdg_runtime_dir_and_never_tmp(self):
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/run/user/1000"}, clear=False):
            self.assertEqual(ipc.default_socket_path(), Path("/run/user/1000/opensc3/sc3d.sock"))
        for bad in ("relative/dir", "/tmp", "/tmp/opensc3-test", ""):
            with self.subTest(bad=bad), mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": bad}, clear=False):
                path = ipc.default_socket_path()
                self.assertEqual(path, Path.home() / ".local" / "state" / "opensc3" / "sc3d.sock")
                self.assertFalse(str(path).startswith("/tmp"))


class PeerAuth(unittest.TestCase):
    def test_verify_peer_uid_accepts_self_and_rejects_other(self):
        s1, s2 = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.assertEqual(ipc.verify_peer_uid(s1), os.getuid())
        finally:
            s1.close()
            s2.close()
        fake_sock = mock.Mock()
        fake_sock.getsockopt.return_value = struct.pack("3i", 1234, os.getuid() + 1, 100)
        with self.assertRaises(PermissionError):
            ipc.verify_peer_uid(fake_sock)


class StateSerialization(unittest.TestCase):
    def test_round_trip_app_state_with_int_node_keys(self):
        orig = AppState(
            sc3=Sc3State(
                link=Link.CONNECTED,
                firmware="V22",
                dsp_load=0.73,
                read_at=1234.5,
                mic=Channel(fader=0.8, muted=False, trim_db=2.5, locked=False, muted_guess=False),
                line_in=Channel(fader=0.5, muted=True, trim_db=None, locked=False, muted_guess=True),
                headphone=Channel(locked=True),
                line_out=Channel(locked=True),
                mic_monitor=None,
                voice="male",
                electric_key="C",
                nodes={0x82: (1, -4500, 2, 3, 80), 0xAC: (1, 0, 4096)},
            ),
            audio=AudioState(present=True, to_pc_db=-18.5, from_pc_db=-24.0, pw_muted=False),
            live=Live.OFF,
            live_since=None,
            profile="podcast",
            acp_note="",
        )
        encoded = ipc.serialize_state(orig)
        self.assertEqual(set(encoded["sc3"]["nodes"]), {"0x82", "0xac"})
        restored = ipc.deserialize_state(encoded)
        self.assertEqual(restored, orig)
        self.assertTrue(all(isinstance(k, int) for k in restored.sc3.nodes))


class IpcTransport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sock_dir = Path(self.tmp.name) / "run"
        self.sock_path = self.sock_dir / "sc3d.sock"

    def test_permissions_and_round_trip_and_errors(self):
        def handler(method, params, _client):
            if method == "session.hello":
                return {"protocol_version": ipc.PROTOCOL_VERSION, "echo": params}
            if method == "fail":
                raise ipc.IpcError(ipc.ERR_WRITE_DISABLED, "WRITE_DISABLED", "off")
            raise ipc.IpcError(ipc.ERR_METHOD_NOT_FOUND, "METHOD_NOT_FOUND", method)

        srv = ipc.IpcServer(self.sock_path, handler, max_queue=4, epoch=42)
        _loop, shutdown = _run_server_in_thread(srv)
        self.addCleanup(shutdown)

        self.assertEqual(stat.S_IMODE(os.lstat(self.sock_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.lstat(self.sock_path).st_mode), 0o600)

        with ipc.IpcClient(self.sock_path) as client:
            pong = client.ping()
            self.assertTrue(pong["ok"])
            self.assertEqual(pong["protocol_version"], ipc.PROTOCOL_VERSION)
            self.assertEqual(pong["epoch"], 42)
            hello = client.call("session.hello", {"client": "test"})
            self.assertEqual(hello["echo"], {"client": "test"})
            with self.assertRaises(ipc.IpcError) as ctx:
                client.call("fail")
            self.assertEqual((ctx.exception.code, ctx.exception.error_code), (ipc.ERR_WRITE_DISABLED, "WRITE_DISABLED"))
            with self.assertRaises(ipc.IpcError) as ctx2:
                client.call("unknown.method")
            self.assertEqual(ctx2.exception.code, ipc.ERR_METHOD_NOT_FOUND)

    def test_unavailable_and_symlink_and_stale_socket(self):
        with self.assertRaises(ipc.IpcUnavailable), ipc.IpcClient(self.sock_path) as client:
            client.ping()

        # Симлинк вместо сокета должен быть отклонён
        self.sock_dir.mkdir(parents=True, mode=0o700)
        target = Path(self.tmp.name) / "real.sock"
        target.write_text("x")
        self.sock_path.symlink_to(target)
        srv = ipc.IpcServer(self.sock_path, lambda m, p, c: {})
        with self.assertRaises(OSError):
            _run_server_in_thread(srv)
        self.assertTrue(self.sock_path.is_symlink())
        self.sock_path.unlink()

        # Обычный файл на месте сокета также отклоняется
        self.sock_path.write_text("not a socket")
        with self.assertRaises(OSError):
            _run_server_in_thread(srv)
        self.sock_path.unlink()

        # Протухший (stale) сокет удаляется и заменяется новым
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(self.sock_path))
        stale.close()
        srv2 = ipc.IpcServer(self.sock_path, lambda m, p, c: {"ok": True})
        _loop, shutdown = _run_server_in_thread(srv2)
        self.addCleanup(shutdown)
        with ipc.IpcClient(self.sock_path) as client:
            self.assertTrue(client.ping()["ok"])

    def test_peer_uid_rejected_on_server(self):
        srv = ipc.IpcServer(self.sock_path, lambda m, p, c: {"ok": True})
        _loop, shutdown = _run_server_in_thread(srv)
        self.addCleanup(shutdown)
        with mock.patch("opensc3.ipc.verify_peer_uid", side_effect=PermissionError("wrong uid")), \
                self.assertRaises(ipc.IpcUnavailable), ipc.IpcClient(self.sock_path) as client:
            client.ping()

    def test_monotonic_seq_and_bounded_queue_drops_levels_first(self):
        srv = ipc.IpcServer(self.sock_path, lambda m, p, c: {"ok": True}, max_queue=3, epoch=7)
        _loop, shutdown = _run_server_in_thread(srv)
        self.addCleanup(shutdown)

        with ipc.IpcClient(self.sock_path) as client, client.subscribe(("state", "levels"), timeout=1.0) as stream:
            self.assertEqual(srv.levels_subscriber_count(), 1)
            s1 = srv.emit("levels", {"n": 1})
            s2 = srv.emit("state", {"n": 2})
            s3 = srv.emit("levels", {"n": 3})
            self.assertEqual((s1, s2, s3), (1, 2, 3))
            got = [stream.next(timeout=1.0) for _ in range(3)]
            self.assertEqual([e["seq"] for e in got], [1, 2, 3])
            self.assertTrue(all(e["epoch"] == 7 for e in got))

        # Проверка вытеснения levels при переполнении очереди клиента
        fake_writer = mock.MagicMock()
        cs = ipc.ClientSession(fake_writer, max_queue=2)
        self.assertTrue(cs.enqueue(b"lvl-1\n", droppable=True))
        self.assertTrue(cs.enqueue(b"lvl-2\n", droppable=True))
        # Третий levels отбрасывается
        self.assertFalse(cs.enqueue(b"lvl-3\n", droppable=True))
        self.assertEqual(cs.dropped_levels, 1)
        # Надёжное событие вытесняет старый levels, клиент остаётся жив
        self.assertTrue(cs.enqueue(b"state-1\n", droppable=False))
        self.assertFalse(cs.closed)
        self.assertEqual([p for _d, p in cs.queue], [b"lvl-2\n", b"state-1\n"])
        # Второй надёжный пакет вытесняет второй levels
        self.assertTrue(cs.enqueue(b"state-2\n", droppable=False))
        self.assertFalse(cs.closed)
        self.assertEqual([p for _d, p in cs.queue], [b"state-1\n", b"state-2\n"])
        # Переполнение только надёжными событиями закрывает медленного клиента
        self.assertFalse(cs.enqueue(b"state-3\n", droppable=False))
        self.assertTrue(cs.closed)

    def test_event_stream_eof_raises_and_timeout_returns_none(self):
        srv = ipc.IpcServer(self.sock_path, lambda m, p, c: {"ok": True}, epoch=9)
        _loop, shutdown = _run_server_in_thread(srv)
        with ipc.IpcClient(self.sock_path) as client, client.subscribe(("state",), timeout=0.1) as stream:
            self.assertIsNone(stream.next(timeout=0.05))
            shutdown()
            with self.assertRaises(ipc.IpcUnavailable):
                stream.next(timeout=0.5)

    def test_client_timeout_closes_socket_and_next_call_succeeds(self):
        async def handler(method, _params, _client):
            if method == "slow":
                await asyncio.sleep(0.25)
                return {"tag": "late"}
            return {"tag": "ok"}

        srv = ipc.IpcServer(self.sock_path, handler, epoch=11)
        _loop, shutdown = _run_server_in_thread(srv)
        self.addCleanup(shutdown)

        with ipc.IpcClient(self.sock_path, timeout=1.0) as client:
            with self.assertRaises(TimeoutError):
                client.call("slow", timeout=0.05)
            self.assertIsNone(client._sock)
            self.assertEqual(len(client._buf), 0)
            res = client.call("fast", timeout=1.0)
            self.assertEqual(res, {"tag": "ok"})

    def test_oversized_line_receives_invalid_request_json(self):
        max_line = 1024
        srv = ipc.IpcServer(self.sock_path, lambda m, p, c: {"ok": True}, max_line=max_line, epoch=12)
        _loop, shutdown = _run_server_in_thread(srv)
        self.addCleanup(shutdown)

        for payload in (b"a" * (max_line + 128), b"b" * max_line + b"\n"):
            with self.subTest(size=len(payload), has_nl=payload.endswith(b"\n")):
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(2.0)
                try:
                    sock.connect(str(self.sock_path))
                    sock.sendall(payload)
                    chunks: list[bytes] = []
                    while True:
                        chunk = sock.recv(4096)
                        if not chunk:
                            break
                        chunks.append(chunk)
                    raw = b"".join(chunks)
                finally:
                    sock.close()
                self.assertTrue(raw, "ожидался JSON-ответ ERR_INVALID_REQUEST, а получен EOF")
                msg = json.loads(raw.decode("utf-8").strip())
                self.assertEqual(msg["error"]["code"], ipc.ERR_INVALID_REQUEST)
                self.assertEqual(msg["error"]["data"]["error_code"], "INVALID_REQUEST")

    def test_max_clients_rejects_excess_connections(self):
        srv = ipc.IpcServer(self.sock_path, lambda m, p, c: {"ok": True}, max_clients=2, epoch=13)
        _loop, shutdown = _run_server_in_thread(srv)
        self.addCleanup(shutdown)

        c1 = ipc.IpcClient(self.sock_path)
        c2 = ipc.IpcClient(self.sock_path)
        c3 = ipc.IpcClient(self.sock_path)
        self.addCleanup(c1.close)
        self.addCleanup(c2.close)
        self.addCleanup(c3.close)

        self.assertTrue(c1.ping()["ok"])
        self.assertTrue(c2.ping()["ok"])
        self.assertEqual(srv.client_count, 2)
        with self.assertRaises(ipc.IpcUnavailable):
            c3.ping()
        self.assertEqual(srv.client_count, 2)

        c1.close()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and srv.client_count >= 2:
            time.sleep(0.01)
        self.assertEqual(srv.client_count, 1)
        self.assertTrue(c3.ping()["ok"])


if __name__ == "__main__":
    unittest.main()
