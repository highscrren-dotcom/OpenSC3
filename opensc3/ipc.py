"""Локальный IPC `sc3d` поверх Unix-сокета: JSON-RPC 2.0 и поток событий NDJSON (только stdlib `asyncio`).

Каталог сокета — `$XDG_RUNTIME_DIR/opensc3/sc3d.sock` (или `~/.local/state/opensc3/sc3d.sock`, никогда `/tmp`),
права каталога `0o700`, права сокета `0o600`, проверка `SO_PEERCRED` (`peer_uid == os.getuid()`) на обеих сторонах.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import dataclasses
import json
import logging
import os
import socket
import stat
import struct
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Self

from .model import AppState, AudioState, Channel, Link, Live, Sc3State

log = logging.getLogger(__name__)

PROTOCOL_VERSION = "1.0"
DEFAULT_MAX_LINE = 65536
DEFAULT_MAX_QUEUE = 64
DEFAULT_MAX_CLIENTS = 32
DEFAULT_TOPICS = ("state", "notice", "write", "config", "section")
ALL_TOPICS = (*DEFAULT_TOPICS, "levels")

# Коды ошибок JSON-RPC 2.0
ERR_WRITE_DISABLED = -32003
ERR_WRITE_IN_PROGRESS = -32009
ERR_INVALID_PARAM = -32022
ERR_LIVE_GUARD_BLOCKED = -32053
ERR_SC3_UNAVAILABLE = -32054
ERR_DSP_BUDGET_EXCEEDED = -32055
ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_BAD_PARAMS = -32602
ERR_INTERNAL = -32603

_ERROR_CODES = {
    ERR_WRITE_DISABLED: "WRITE_DISABLED",
    ERR_WRITE_IN_PROGRESS: "WRITE_IN_PROGRESS",
    ERR_INVALID_PARAM: "INVALID_PARAM",
    ERR_LIVE_GUARD_BLOCKED: "LIVE_GUARD_BLOCKED",
    ERR_SC3_UNAVAILABLE: "SC3_UNAVAILABLE",
    ERR_DSP_BUDGET_EXCEEDED: "DSP_BUDGET_EXCEEDED",
    ERR_PARSE: "PARSE_ERROR",
    ERR_INVALID_REQUEST: "INVALID_REQUEST",
    ERR_METHOD_NOT_FOUND: "METHOD_NOT_FOUND",
    ERR_BAD_PARAMS: "BAD_PARAMS",
    ERR_INTERNAL: "INTERNAL",
}

_PEERCRED_STRUCT = struct.Struct("3i")
_SO_PEERCRED = getattr(socket, "SO_PEERCRED", None)


class IpcUnavailable(OSError):
    """Сокет `sc3d` отсутствует, не слушает или разорвал соединение."""


class IpcError(Exception):
    """Ошибка протокола или бизнес-логики JSON-RPC 2.0."""

    def __init__(self, code: int, error_code: str, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = int(code)
        self.error_code = str(error_code)
        self.message = str(message)
        self.data = dict(data) if data else {}

    def to_jsonrpc(self) -> dict[str, Any]:
        payload_data = {"error_code": self.error_code, **self.data}
        return {"code": self.code, "message": self.message, "data": payload_data}

    @classmethod
    def from_jsonrpc(cls, err: Mapping[str, Any]) -> IpcError:
        raw_code = err.get("code", ERR_INTERNAL)
        code = raw_code if isinstance(raw_code, int) and not isinstance(raw_code, bool) else ERR_INTERNAL
        message = str(err.get("message", "IPC error"))
        raw_data = err.get("data")
        data = dict(raw_data) if isinstance(raw_data, Mapping) else {}
        error_code = str(data.pop("error_code", _ERROR_CODES.get(code, "INTERNAL")))
        return cls(code, error_code, message, data)


def _is_under_tmp(path: Path) -> bool:
    parts = path.parts
    return len(parts) >= 2 and parts[0] == "/" and parts[1] == "tmp"


def default_socket_path() -> Path:
    """Путь к Unix-сокету `sc3d` (`$XDG_RUNTIME_DIR/opensc3/sc3d.sock` или `~/.local/state/opensc3/sc3d.sock`)."""
    raw = os.environ.get("XDG_RUNTIME_DIR")
    if raw and "\x00" not in raw and os.path.isabs(raw):
        cand = Path(raw)
        if not _is_under_tmp(cand):
            return cand / "opensc3" / "sc3d.sock"
    return Path.home() / ".local" / "state" / "opensc3" / "sc3d.sock"


def verify_peer_uid(sock: socket.socket) -> int:
    """Проверяет UID процесса на другом конце Unix-сокета через `SO_PEERCRED`."""
    if _SO_PEERCRED is None:
        raise PermissionError("SO_PEERCRED недоступен на этой платформе")
    raw = sock.getsockopt(socket.SOL_SOCKET, _SO_PEERCRED, _PEERCRED_STRUCT.size)
    if len(raw) != _PEERCRED_STRUCT.size:
        raise PermissionError("некорректный ответ SO_PEERCRED")
    _pid, peer_uid, _gid = _PEERCRED_STRUCT.unpack(raw)
    my_uid = os.getuid()
    if peer_uid != my_uid:
        raise PermissionError(f"отказ доступа: UID пира {peer_uid} != {my_uid}")
    return peer_uid


def _encode_line(obj: Mapping[str, Any]) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _ensure_private_dir(parent: Path) -> None:
    if os.path.lexists(parent):
        st = os.lstat(parent)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise OSError(f"каталог сокета — симлинк или не каталог: {parent}")
        os.chmod(parent, 0o700)
        return
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(parent, 0o700)


def _prepare_socket_path(path: Path) -> None:
    if not path.is_absolute():
        raise ValueError(f"путь сокета должен быть абсолютным: {path}")
    _ensure_private_dir(path.parent)
    if not os.path.lexists(path):
        return
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise OSError(f"отказ использовать симлинк вместо сокета: {path}")
    if not stat.S_ISSOCK(st.st_mode):
        raise OSError(f"по пути сокета уже существует не-сокет: {path}")
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(0.2)
    try:
        probe.connect(str(path))
    except ConnectionRefusedError:
        path.unlink(missing_ok=True)
    except OSError:
        path.unlink(missing_ok=True)
    else:
        raise OSError(f"сокет уже занят другим процессом: {path}")
    finally:
        with contextlib.suppress(OSError):
            probe.close()


def _topic_of(event_name: str) -> str:
    if "." in event_name:
        return event_name.split(".", 1)[0]
    return event_name


def _normalize_topics(raw: Any) -> set[str]:
    if raw is None:
        return set(DEFAULT_TOPICS)
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Iterable):
        raise IpcError(ERR_BAD_PARAMS, "BAD_PARAMS", "topics должен быть списком строк")
    out: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or item not in ALL_TOPICS:
            raise IpcError(ERR_BAD_PARAMS, "BAD_PARAMS", f"неизвестная тема подписки: {item!r}")
        out.add(item)
    return out


class ClientSession:
    """Подключённый клиент Unix-сокета с ограниченной очередью отправки."""

    def __init__(self, writer: asyncio.StreamWriter, max_queue: int) -> None:
        self.writer = writer
        self.max_queue = max(1, int(max_queue))
        self.subscriptions: set[str] = set()
        self.queue: collections.deque[tuple[bool, bytes]] = collections.deque()
        self.wake = asyncio.Event()
        self.draining = False
        self.closed = False
        self.dropped_levels = 0
        self.task: asyncio.Task[None] | None = None
        self.conn_task: asyncio.Task[None] | None = None

    def enqueue(self, payload: bytes, *, droppable: bool = False) -> bool:
        """Кладёт байты в очередь. При переполнении сначала вытесняет `levels`; иначе закрывает клиента."""
        if self.closed:
            return False
        if len(self.queue) >= self.max_queue:
            if droppable:
                self.dropped_levels += 1
                return False
            evicted = False
            for idx, (is_drop, _data) in enumerate(self.queue):
                if is_drop:
                    del self.queue[idx]
                    self.dropped_levels += 1
                    evicted = True
                    break
            if not evicted:
                self.close()
                return False
        self.queue.append((droppable, payload))
        self.wake.set()
        return True

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.wake.set()
        with contextlib.suppress(OSError):
            self.writer.close()


Handler = Callable[[str, dict[str, Any], ClientSession], Awaitable[Any] | Any]


class IpcServer:
    """Асинхронный Unix-сокет сервер JSON-RPC 2.0 + поток событий NDJSON."""

    def __init__(
        self,
        socket_path: Path | None,
        handler: Handler,
        *,
        max_line: int = DEFAULT_MAX_LINE,
        max_queue: int = DEFAULT_MAX_QUEUE,
        max_clients: int = DEFAULT_MAX_CLIENTS,
        on_client_change: Callable[[int], None] | None = None,
        on_subscribe_change: Callable[[dict[str, int]], None] | None = None,
        epoch: int | None = None,
    ) -> None:
        self.socket_path = default_socket_path() if socket_path is None else Path(socket_path)
        self.handler = handler
        self.max_line = max(1024, int(max_line))
        self.max_queue = max(1, int(max_queue))
        self.max_clients = max(1, int(max_clients))
        self._on_client_change = on_client_change
        self._on_subscribe_change = on_subscribe_change
        self.epoch = int(time.time()) if epoch is None else int(epoch)
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._server: asyncio.AbstractServer | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[ClientSession] = set()
        self._bound_inode: tuple[int, int] | None = None

    @property
    def seq(self) -> int:
        with self._seq_lock:
            return self._seq

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def topic_counts(self) -> dict[str, int]:
        counts = {t: 0 for t in ALL_TOPICS}
        for client in self._clients:
            for topic in client.subscriptions:
                counts[topic] = counts.get(topic, 0) + 1
        return counts

    def levels_subscriber_count(self) -> int:
        return sum(1 for c in self._clients if "levels" in c.subscriptions)

    def _notify_counts(self, *, client_changed: bool = False, sub_changed: bool = False) -> None:
        if client_changed and self._on_client_change is not None:
            with contextlib.suppress(Exception):
                self._on_client_change(len(self._clients))
        if sub_changed and self._on_subscribe_change is not None:
            with contextlib.suppress(Exception):
                self._on_subscribe_change(self.topic_counts())

    async def start(self) -> None:
        if self._server is not None:
            return
        self._loop = asyncio.get_running_loop()
        _prepare_socket_path(self.socket_path)
        self._server = await asyncio.start_unix_server(
            self._handle_conn,
            path=str(self.socket_path),
            limit=self.max_line,
        )
        os.chmod(self.socket_path, 0o600)
        st = os.lstat(self.socket_path)
        self._bound_inode = (st.st_dev, st.st_ino)

    async def stop(self) -> None:
        srv, self._server = self._server, None
        clients = list(self._clients)
        self._clients.clear()
        for client in clients:
            client.close()
            if client.task is not None:
                client.task.cancel()
            if client.conn_task is not None:
                client.conn_task.cancel()
        if clients:
            tasks = [t for c in clients for t in (c.task, c.conn_task) if t is not None]
            if tasks:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=1.0)
            for client in clients:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(client.writer.wait_closed(), timeout=0.5)
        if srv is not None:
            srv.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(srv.wait_closed(), timeout=1.0)
        if self._bound_inode is not None and os.path.lexists(self.socket_path):
            with contextlib.suppress(OSError):
                st = os.lstat(self.socket_path)
                if stat.S_ISSOCK(st.st_mode) and (st.st_dev, st.st_ino) == self._bound_inode:
                    self.socket_path.unlink(missing_ok=True)
        self._bound_inode = None
        self._notify_counts(client_changed=bool(clients), sub_changed=bool(clients))

    def _next_seq(self) -> int:
        with self._seq_lock:
            self._seq += 1
            return self._seq

    def emit(self, event_name: str, data: Mapping[str, Any] | dict[str, Any] | None = None, *,
             droppable: bool | None = None) -> int:
        """Публикует NDJSON-событие всем подписанным клиентам (потокобезопасно)."""
        seq = self._next_seq()
        payload = _encode_line({
            "event": event_name,
            "epoch": self.epoch,
            "seq": seq,
            "data": dict(data) if isinstance(data, Mapping) else ({} if data is None else data),
        })
        topic = _topic_of(event_name)
        is_drop = (topic == "levels") if droppable is None else bool(droppable)
        loop = self._loop
        if loop is None or loop.is_closed():
            return seq
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._broadcast(topic, payload, droppable=is_drop)
        else:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._broadcast, topic, payload, is_drop)
        return seq

    def _broadcast(self, topic: str, payload: bytes, droppable: bool) -> None:
        for client in list(self._clients):
            if topic in client.subscriptions:
                client.enqueue(payload, droppable=droppable)

    def _update_subscription(self, client: ClientSession, topics: set[str], *, replace: bool) -> set[str]:
        before = set(client.subscriptions)
        if replace:
            client.subscriptions = set(topics)
        else:
            client.subscriptions.update(topics)
        if client.subscriptions != before:
            self._notify_counts(sub_changed=True)
        return set(client.subscriptions)

    async def _writer_loop(self, client: ClientSession) -> None:
        try:
            while not client.closed:
                while client.queue and not client.closed:
                    _drop, data = client.queue.popleft()
                    client.writer.write(data)
                    await client.writer.drain()
                if client.draining:
                    break
                client.wake.clear()
                if not client.queue and not client.closed:
                    await client.wake.wait()
        except (OSError, ConnectionError, asyncio.CancelledError):
            client.close()
        finally:
            with contextlib.suppress(Exception):
                client.writer.close()

    async def _flush_and_finish_writer(self, client: ClientSession, timeout: float = 0.5) -> None:
        client.draining = True
        client.wake.set()
        task, client.task = client.task, None
        if task is not None:
            with contextlib.suppress(TimeoutError, asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=timeout)

    async def _send_reply(self, client: ClientSession, req_id: Any, *, result: Any = None,
                          error: IpcError | None = None) -> None:
        if error is not None:
            msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "error": error.to_jsonrpc()}
        else:
            msg = {"jsonrpc": "2.0", "id": req_id, "result": result}
        client.enqueue(_encode_line(msg), droppable=False)

    async def _handle_line(self, client: ClientSession, raw_line: bytes) -> None:
        try:
            req = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            await self._send_reply(client, None, error=IpcError(ERR_PARSE, "PARSE_ERROR", "некорректный JSON"))
            return
        if not isinstance(req, Mapping) or req.get("jsonrpc") != "2.0":
            req_id = req.get("id") if isinstance(req, Mapping) else None
            await self._send_reply(
                client, req_id, error=IpcError(ERR_INVALID_REQUEST, "INVALID_REQUEST", "ожидался JSON-RPC 2.0")
            )
            return
        req_id = req.get("id")
        method = req.get("method")
        if not isinstance(method, str) or not method:
            await self._send_reply(
                client, req_id, error=IpcError(ERR_INVALID_REQUEST, "INVALID_REQUEST", "метод должен быть строкой")
            )
            return
        raw_params = req.get("params")
        if raw_params is None:
            params: dict[str, Any] = {}
        elif isinstance(raw_params, Mapping):
            params = dict(raw_params)
        else:
            await self._send_reply(
                client, req_id, error=IpcError(ERR_BAD_PARAMS, "BAD_PARAMS", "params должен быть объектом")
            )
            return

        if method == "ping":
            result: Any = {
                "ok": True,
                "protocol_version": PROTOCOL_VERSION,
                "epoch": self.epoch,
                "seq": self.seq,
            }
            if req_id is not None:
                await self._send_reply(client, req_id, result=result)
            return
        if method == "events.subscribe":
            try:
                topics = _normalize_topics(params.get("topics"))
                replace = bool(params.get("replace", True))
                active = self._update_subscription(client, topics, replace=replace)
            except IpcError as err:
                if req_id is not None:
                    await self._send_reply(client, req_id, error=err)
                return
            if req_id is not None:
                await self._send_reply(
                    client, req_id, result={"topics": sorted(active), "epoch": self.epoch, "seq": self.seq}
                )
            return
        if method == "events.unsubscribe":
            try:
                topics = _normalize_topics(params.get("topics", []))
                before = set(client.subscriptions)
                client.subscriptions.difference_update(topics)
                if client.subscriptions != before:
                    self._notify_counts(sub_changed=True)
            except IpcError as err:
                if req_id is not None:
                    await self._send_reply(client, req_id, error=err)
                return
            if req_id is not None:
                await self._send_reply(client, req_id, result={"topics": sorted(client.subscriptions)})
            return

        try:
            maybe = self.handler(method, params, client)
            result = await maybe if asyncio.iscoroutine(maybe) else maybe
        except IpcError as err:
            if req_id is not None:
                await self._send_reply(client, req_id, error=err)
            return
        except Exception as exc:  # noqa: BLE001 — не роняем сервер на ошибке обработчика
            log.warning("IPC %s: %s", method, exc)
            if req_id is not None:
                await self._send_reply(
                    client, req_id, error=IpcError(ERR_INTERNAL, "INTERNAL", f"внутренняя ошибка: {exc}")
                )
            return
        if method == "session.hello" and "topics" in params:
            with contextlib.suppress(IpcError):
                self._update_subscription(client, _normalize_topics(params.get("topics")), replace=True)
        if req_id is not None:
            await self._send_reply(client, req_id, result=result)

    async def _handle_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        if sock is None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            return
        try:
            verify_peer_uid(sock)
        except (OSError, PermissionError) as exc:
            log.warning("IPC отказ пиру: %s", exc)
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            return

        if len(self._clients) >= self.max_clients:
            log.warning("IPC лимит клиентов (%d) достигнут — отказ в соединении", self.max_clients)
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            return

        client = ClientSession(writer, self.max_queue)
        client.conn_task = asyncio.current_task()
        self._clients.add(client)
        client.task = asyncio.create_task(self._writer_loop(client))
        self._notify_counts(client_changed=True)
        try:
            while not client.closed:
                try:
                    raw = await reader.readline()
                except ValueError:
                    await self._send_reply(
                        client, None, error=IpcError(ERR_INVALID_REQUEST, "INVALID_REQUEST", "строка слишком длинная")
                    )
                    await self._flush_and_finish_writer(client)
                    break
                if not raw:
                    break
                if len(raw) > self.max_line:
                    await self._send_reply(
                        client, None, error=IpcError(ERR_INVALID_REQUEST, "INVALID_REQUEST", "строка слишком длинная")
                    )
                    await self._flush_and_finish_writer(client)
                    break
                stripped = raw.strip()
                if not stripped:
                    continue
                await self._handle_line(client, stripped)
        except (OSError, ConnectionError):
            pass
        finally:
            self._clients.discard(client)
            had_subs = bool(client.subscriptions)
            client.subscriptions.clear()
            client.close()
            if client.task is not None:
                client.task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await client.task
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            self._notify_counts(client_changed=True, sub_changed=had_subs)


def _open_unix_client(path: Path, timeout: float) -> socket.socket:
    if not path.is_absolute():
        raise IpcUnavailable(f"относительный путь сокета запрещён: {path}")
    if not os.path.lexists(path):
        raise IpcUnavailable(f"сокет не найден: {path}")
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISSOCK(st.st_mode):
        raise IpcUnavailable(f"не Unix-сокет: {path}")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
        verify_peer_uid(sock)
    except (OSError, PermissionError) as exc:
        with contextlib.suppress(OSError):
            sock.close()
        raise IpcUnavailable(f"не подключиться к {path}: {exc}") from None
    return sock


class EventStream:
    """Синхронный поток NDJSON-событий от `sc3d` (используется CLI и рабочим потоком окна)."""

    def __init__(self, socket_path: Path, topics: Iterable[str] | None = None, *, timeout: float | None = 5.0) -> None:
        self.socket_path = Path(socket_path)
        self.topics = list(DEFAULT_TOPICS if topics is None else topics)
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._closed = False
        self.epoch: int | None = None
        self.seq: int | None = None
        self._connect()

    def _connect(self) -> None:
        connect_timeout = 2.0 if self.timeout is None else self.timeout
        sock = _open_unix_client(self.socket_path, connect_timeout)
        sock.settimeout(self.timeout)
        self._sock = sock
        req = _encode_line({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "events.subscribe",
            "params": {"topics": self.topics, "replace": True},
        })
        try:
            sock.sendall(req)
            while True:
                msg = self._read_msg(timeout=connect_timeout)
                if msg is None:
                    raise IpcUnavailable("соединение закрыто до подтверждения подписки")
                if msg.get("id") == 1:
                    if "error" in msg:
                        raise IpcError.from_jsonrpc(msg["error"])
                    res = msg.get("result") or {}
                    self.epoch = res.get("epoch")
                    self.seq = res.get("seq")
                    return
        except BaseException:
            self.close()
            raise

    def _read_msg(self, timeout: float | None = None) -> dict[str, Any] | None:
        if self._closed or self._sock is None:
            return None
        sock = self._sock
        old_timeout = sock.gettimeout()
        if timeout is not None:
            sock.settimeout(timeout)
        try:
            while True:
                nl = self._buf.find(b"\n")
                if nl >= 0:
                    line = bytes(self._buf[:nl])
                    del self._buf[: nl + 1]
                    if not line.strip():
                        continue
                    data = json.loads(line.decode("utf-8"))
                    if isinstance(data, dict):
                        return data
                    continue
                chunk = sock.recv(4096)
                if not chunk:
                    if self._closed:
                        return None
                    self._closed = True
                    raise IpcUnavailable("соединение с sc3d закрыто")
                self._buf.extend(chunk)
                if len(self._buf) > DEFAULT_MAX_LINE * 4:
                    raise IpcUnavailable("поток событий превысил допустимый размер строки")
        except TimeoutError:
            raise
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise IpcUnavailable(str(exc)) from None
        finally:
            if not self._closed and self._sock is sock and timeout is not None:
                with contextlib.suppress(OSError):
                    sock.settimeout(old_timeout)

    def next(self, timeout: float | None = None) -> dict[str, Any] | None:
        """Читает следующее событие (`{"event", "epoch", "seq", "data"}`); None — таймаут или локальное закрытие.

        При обрыве/EOF со стороны службы поднимает `IpcUnavailable`.
        """
        try:
            while True:
                msg = self._read_msg(timeout=self.timeout if timeout is None else timeout)
                if msg is None:
                    return None
                if "event" in msg:
                    return msg
        except TimeoutError:
            return None

    def close(self) -> None:
        self._closed = True
        sock, self._sock = self._sock, None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __iter__(self) -> EventStream:
        return self

    def __next__(self) -> dict[str, Any]:
        ev = self.next(timeout=self.timeout)
        if ev is None:
            raise StopIteration
        return ev


class IpcClient:
    """Синхронный потокобезопасный клиент JSON-RPC 2.0 к `sc3d`."""

    def __init__(self, socket_path: Path | None = None, timeout: float = 2.0) -> None:
        self.socket_path = default_socket_path() if socket_path is None else Path(socket_path)
        self.timeout = float(timeout)
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._next_id = 0

    def _ensure_conn(self, timeout: float) -> socket.socket:
        if self._sock is None:
            self._sock = _open_unix_client(self.socket_path, timeout)
            self._buf.clear()
        self._sock.settimeout(timeout)
        return self._sock

    def close(self) -> None:
        with self._lock:
            sock, self._sock = self._sock, None
            self._buf.clear()
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def ping(self, timeout: float | None = None) -> dict[str, Any]:
        return self.call("ping", timeout=timeout)

    def call(self, method: str, params: Mapping[str, Any] | None = None, timeout: float | None = None) -> Any:
        eff_timeout = self.timeout if timeout is None else float(timeout)
        deadline = time.monotonic() + eff_timeout
        with self._lock:
            sock = self._ensure_conn(eff_timeout)
            self._next_id += 1
            req_id = self._next_id
            payload = _encode_line({
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
                "params": dict(params) if params is not None else {},
            })
            try:
                sock.sendall(payload)
                while True:
                    nl = self._buf.find(b"\n")
                    if nl >= 0:
                        raw = bytes(self._buf[:nl])
                        del self._buf[: nl + 1]
                        if not raw.strip():
                            continue
                        msg = json.loads(raw.decode("utf-8"))
                        if isinstance(msg, dict) and msg.get("id") == req_id:
                            if "error" in msg:
                                raise IpcError.from_jsonrpc(msg["error"])
                            return msg.get("result")
                        continue
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise TimeoutError(f"таймаут IPC для {method}")
                    sock.settimeout(left)
                    chunk = sock.recv(4096)
                    if not chunk:
                        raise IpcUnavailable("соединение с sc3d закрыто")
                    self._buf.extend(chunk)
                    if len(self._buf) > DEFAULT_MAX_LINE * 4:
                        raise IpcUnavailable("ответ sc3d превысил допустимый размер")
            except IpcError:
                raise
            except TimeoutError:
                self._sock = None
                self._buf.clear()
                with contextlib.suppress(OSError):
                    sock.close()
                raise
            except (OSError, ValueError, UnicodeDecodeError) as exc:
                self._sock = None
                self._buf.clear()
                with contextlib.suppress(OSError):
                    sock.close()
                raise IpcUnavailable(str(exc)) from None

    def subscribe(self, topics: Iterable[str] | None = None, *, timeout: float | None = 5.0) -> EventStream:
        return EventStream(self.socket_path, topics, timeout=timeout)


# -- сериализация AppState --------------------------------------------------------------------------------

def _serialize_channel(ch: Channel) -> dict[str, Any]:
    return dataclasses.asdict(ch)


def _deserialize_channel(raw: Any) -> Channel:
    if not isinstance(raw, Mapping):
        raise TypeError("канал должен быть объектом")
    return Channel(
        fader=raw.get("fader"),
        muted=raw.get("muted"),
        trim_db=raw.get("trim_db"),
        locked=bool(raw.get("locked", False)),
        muted_guess=bool(raw.get("muted_guess", False)),
    )


def _parse_node_key(raw_key: Any) -> int:
    if isinstance(raw_key, int) and not isinstance(raw_key, bool):
        return raw_key
    if isinstance(raw_key, str):
        text = raw_key.strip().lower()
        return int(text, 16) if text.startswith("0x") else int(text, 10)
    raise ValueError(f"недопустимый адрес узла: {raw_key!r}")


def serialize_state(state: AppState) -> dict[str, Any]:
    """Сериализует `AppState` в JSON-совместимый словарь (ключи `nodes` — hex-строки)."""
    sc3 = state.sc3
    return {
        "sc3": {
            "link": sc3.link.value,
            "firmware": sc3.firmware,
            "dsp_load": sc3.dsp_load,
            "read_at": sc3.read_at,
            "mic": _serialize_channel(sc3.mic),
            "line_in": _serialize_channel(sc3.line_in),
            "headphone": _serialize_channel(sc3.headphone),
            "line_out": _serialize_channel(sc3.line_out),
            "mic_monitor": sc3.mic_monitor,
            "voice": sc3.voice,
            "electric_key": sc3.electric_key,
            "nodes": {f"{addr:#04x}": list(vals) for addr, vals in sorted(sc3.nodes.items())},
        },
        "audio": dataclasses.asdict(state.audio),
        "live": state.live.value,
        "live_since": state.live_since,
        "profile": state.profile,
        "acp_note": state.acp_note,
    }


def deserialize_state(data: Mapping[str, Any]) -> AppState:
    """Восстанавливает `AppState` из словаря, возвращаемого `serialize_state`."""
    if not isinstance(data, Mapping):
        raise TypeError("ожидался объект AppState")
    raw_sc3 = data.get("sc3") or {}
    if not isinstance(raw_sc3, Mapping):
        raise TypeError("поле sc3 должно быть объектом")
    raw_nodes = raw_sc3.get("nodes") or {}
    if not isinstance(raw_nodes, Mapping):
        raise TypeError("поле sc3.nodes должно быть объектом")
    nodes: dict[int, tuple[int, ...]] = {}
    for k, vals in raw_nodes.items():
        addr = _parse_node_key(k)
        if not isinstance(vals, (list, tuple)) or any(isinstance(x, bool) or not isinstance(x, int) for x in vals):
            raise ValueError(f"некорректные значения узла {k!r}")
        nodes[addr] = tuple(vals)

    raw_audio = data.get("audio") or {}
    if not isinstance(raw_audio, Mapping):
        raise TypeError("поле audio должно быть объектом")

    sc3 = Sc3State(
        link=Link(raw_sc3.get("link", Link.DISCONNECTED.value)),
        firmware=raw_sc3.get("firmware"),
        dsp_load=raw_sc3.get("dsp_load"),
        read_at=raw_sc3.get("read_at"),
        mic=_deserialize_channel(raw_sc3["mic"]) if "mic" in raw_sc3 else Channel(),
        line_in=_deserialize_channel(raw_sc3["line_in"]) if "line_in" in raw_sc3 else Channel(),
        headphone=_deserialize_channel(raw_sc3["headphone"]) if "headphone" in raw_sc3 else Channel(locked=True),
        line_out=_deserialize_channel(raw_sc3["line_out"]) if "line_out" in raw_sc3 else Channel(locked=True),
        mic_monitor=raw_sc3.get("mic_monitor"),
        voice=raw_sc3.get("voice"),
        electric_key=raw_sc3.get("electric_key"),
        nodes=nodes,
    )
    audio = AudioState(
        present=bool(raw_audio.get("present", False)),
        to_pc_db=raw_audio.get("to_pc_db"),
        from_pc_db=raw_audio.get("from_pc_db"),
        pw_muted=raw_audio.get("pw_muted"),
    )
    return AppState(
        sc3=sc3,
        audio=audio,
        live=Live(data.get("live", Live.UNKNOWN.value)),
        live_since=data.get("live_since"),
        profile=data.get("profile"),
        acp_note=str(data.get("acp_note", "")),
    )
