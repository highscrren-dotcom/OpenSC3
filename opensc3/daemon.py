"""Служба пользователя `sc3d` — единственный владелец USB-интерфейса 4 SC3.

Вся работа с USB/ACP, OBS и PipeWire выполняется в рабочем потоке, чтобы цикл `asyncio` (Unix-сокет JSON-RPC 2.0 +
NDJSON и необязательный read-only WebSocket оверлея на `127.0.0.1`) никогда не блокировался.
Запись в SC3 — ровно из одного места: `Daemon._apply_plan` (сторож: `tests/test_safety.py`, класс `DaemonSafety`).
По умолчанию `safety.write_tier = "off"`.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import math
import os
import select
import signal
import socket
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import config as C
from . import factory as F
from . import guard as G
from . import ipc
from . import layouts as L
from . import pipewire as PW
from . import profiles as PR
from . import protocol as P
from . import reader as R
from . import write as W
from .app import poll, view
from .app.core import SC3_BUSY, Core, OpenFailed, RealCore
from .model import AppState, Link, Live, Sc3State

log = logging.getLogger("opensc3.daemon")


def _sd_notify(msg: str) -> bool:
    """Уведомление systemd (`Type=notify`) через `NOTIFY_SOCKET` без внешних зависимостей."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    sock_addr = ("\0" + addr[1:]) if addr.startswith("@") else addr
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(sock_addr)
            sock.sendall(msg.encode("utf-8"))
        return True
    except OSError as exc:
        log.debug("sd_notify(%s): %s", msg, exc)
        return False

DAEMON_VERSION = "0.1.0"
LIVE_INTERVAL = 3.0
PROBE_FALLBACK = 3.0
AUDIO_INTERVAL = 2.0
DRIFT_POLL_INTERVAL = 2.0
METER_HZ = 25
IDEMPOTENCY_TTL = 60.0
MAX_IDEMPOTENCY_KEY = 128
WRITE_OFF = "Запись в SC3 выключена (safety.write_tier = off)"
CAPABILITIES = (
    "ipc_v1",
    "ndjson_events",
    "write_tiers",
    "batch_verify",
    "drift_monitor",
    "lazy_sections",
    "refcount_meter",
    "idempotency",
)


class WriteStopped(Exception):
    """Отмена записи через `write.cancel` или остановку службы."""


class ProgressJournal(W.Journal):
    """Журнал записи (`writes.jsonl`), дополнительно уведомляющий службу о каждом кадре и чтении назад."""

    def __init__(self, path: Path | None, *, what: str, undoes: str | None, step, on_intent=None) -> None:
        super().__init__(path, what=what, undoes=undoes)
        self.step = step
        self.on_intent = on_intent

    def intent(self, phase: str, w: W.Write) -> dict:
        entry = super().intent(phase, w)
        if self.on_intent is not None:
            intent_count = sum(1 for x in self.entries if x.get("op") == "intent" and x.get("phase") == phase)
            self.on_intent(phase, intent_count, w.param)
        return entry

    def add(self, op: str, w: W.Write, ack: bool, back: W.WriteValue | None) -> dict:
        entry = super().add(op, w, ack, back)
        op_count = sum(1 for x in self.entries if x.get("op") == op)
        write_count = sum(1 for x in self.entries if x.get("op") == "write")
        self.step(op, op_count, write_count, w.param, back)
        return entry


@dataclass
class _WriteJob:
    job_id: str
    plan: W.Plan
    what: str
    title: str
    undoes: str | None = None
    profile_name: str | None = None
    ab_slot: str | None = None
    total: int = 0
    idempotency_key: str | None = None


def _profile_summary(prof: PR.Profile) -> dict[str, Any]:
    return {
        "name": prof.name,
        "title": prof.title,
        "description": prof.description,
        "tier": prof.tier,
        "draft": prof.draft,
        "builtin": prof.builtin,
        "notes": list(prof.notes),
        "items": [[k, v] for k, v in prof.items],
    }


def _classify_write_error(err: BaseException) -> tuple[int, str]:
    msg = str(err)
    if isinstance(err, W.WriteRefused):
        return ipc.ERR_LIVE_GUARD_BLOCKED, "LIVE_GUARD_BLOCKED"
    if "превышен бюджет DSP" in msg:
        return ipc.ERR_DSP_BUDGET_EXCEEDED, "DSP_BUDGET_EXCEEDED"
    if "уровень" in msg or "выключена" in msg:
        return ipc.ERR_WRITE_DISABLED, "TIER_DENIED"
    if isinstance(err, W.WriteError):
        return ipc.ERR_INVALID_PARAM if "белом списке" in msg or "нельзя" in msg or "вне " in msg else ipc.ERR_INTERNAL, (
            "INVALID_PARAM" if "белом списке" in msg or "нельзя" in msg or "вне " in msg else "INTERNAL"
        )
    return ipc.ERR_INTERNAL, "INTERNAL"


def _nodes_dict_int(nodes: Mapping[int, tuple[int, ...]]) -> dict[int, list[int]]:
    return {a: list(v) for a, v in nodes.items()}


def _plan_exceeds_tier(job: _WriteJob | None, tier: str) -> bool:
    if job is None:
        return False
    limit = W.TIERS.get(tier, 0)
    return any(W.TIERS.get(w.param.tier, 99) > limit for w in job.plan.writes) or any(
        W.TIERS.get(w.param.tier, 99) > limit for w in job.plan.targets
    )


def _eq_is_active(nodes: Mapping[int, tuple[int, ...]]) -> bool:
    vals = nodes.get(W.VOICE_EQ)
    if not vals or len(vals) < 53 or not vals[0]:
        return False
    return any(vals[3 + 5 * slot] for slot in range(10))


def _section_addrs(section: str) -> tuple[int, ...]:
    if section not in R.SECTION_NODES:
        raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", f"неизвестная секция: {section!r}")
    out: list[int] = []
    for addr in R.SECTION_NODES[section]:
        if addr in P.NEVER:
            continue
        if addr in P.SYSTEM or (P.NODE_MIN <= addr <= P.NODE_MAX and addr not in P.WRITE_NEVER):
            out.append(addr)
    return tuple(out)


def _format_block_summary(ctrl: int, body: bytes) -> dict[str, Any]:
    summary: dict[str, Any] = {"hex": body.hex()}
    try:
        if ctrl == 0x02:
            summary["parsed"] = L.query(body)
        elif ctrl == 0x06:
            summary["parsed"] = L.pga1(body)
        elif ctrl == 0x07:
            summary["parsed"] = L.adc(body)
        elif ctrl == 0x08:
            summary["parsed"] = L.agc(body)
    except (KeyError, ValueError, Exception) as exc:  # noqa: BLE001 — остаётся только hex
        log.debug("блок %#04x не разобран: %s", ctrl, exc)
    return summary


class Daemon:
    """Арбитр доступа к SC3: единственный владелец USB, планировщик слотов ACP и локальный IPC-сервер."""

    def __init__(
        self,
        core: Core | None = None,
        *,
        socket_path: Path | None = None,
        config_path: Path | None = None,
        baseline_path: Path | None = None,
        journal_path: Path | None = None,
        find_filter=None,
        allow_overlay_ws: bool = True,
    ) -> None:
        self._core: Core = RealCore() if core is None else core
        self._config_path = C.default_config_path() if config_path is None else Path(config_path)
        self._baseline_path = F.default_baseline_path() if baseline_path is None else Path(baseline_path)
        self._explicit_journal = journal_path
        self._socket_path = ipc.default_socket_path() if socket_path is None else Path(socket_path)
        self._allow_overlay_ws = bool(allow_overlay_ws)
        if find_filter is not None:
            self._find_filter = find_filter
        elif isinstance(self._core, RealCore):
            self._find_filter = PW.find_node_by_name
        else:
            self._find_filter = getattr(self._core, "find_node_by_name", None)

        self._cfg: C.Config = C.load_config(self._config_path)
        self._mono = getattr(self._core, "clock", time.monotonic)
        self._sleep = getattr(self._core, "sleep", time.sleep)
        self._time_scale = float(getattr(self._core, "time_scale", 1.0))
        if not (math.isfinite(self._time_scale) and self._time_scale > 0):
            self._time_scale = 1.0

        self._guard = self._core.guard()
        self._watcher = None
        self._watcher_errors = 0
        self._lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._wake = threading.Event()
        self._wake_lock = threading.Lock()
        self._wake_r: int | None = None
        self._wake_w: int | None = None
        self._open_wake_pipe()
        self._audio_wake = threading.Event()
        self._stop = threading.Event()
        self._stop_req = False
        self._shutting_down = False
        self._running = False
        self._refresh_pending = False

        # Состояние устройства и PipeWire
        self._link = Link.DISCONNECTED
        self._live = Live.UNKNOWN
        self._live_since: float | None = None
        self._state = AppState(live=Live.UNKNOWN)
        self._pw_nodes: Any | None = None
        self._double_processing = False
        self._filter_present = False
        self._applied_profile = ""
        self._ab_side = "a"
        self._query_dict: dict[str, Any] | None = None
        self._section_blocks: dict[str, dict[str, Any]] = {}
        self._sections_loaded: set[str] = set()
        self._section_queue: list[tuple[str, int]] = []
        self._section_failed: set[str] = set()

        # Планировщик слотов ACP и запись
        self._session = None
        self._plan: poll.Plan | None = None
        self._t0 = 0.0
        self._at = 0.0
        self._last = 0.0
        self._k = 0
        self._sched_interval: float = 0.0
        self._fails = 0
        self._blocked = ""
        self._blocked_link: Link | None = None
        self._drift_turn = 0
        self._drift_active = False
        self._drift_reapply_pending = False
        self._hotplug_apply_at: float | None = None
        self._next_live_at = 0.0
        self._next_probe_at = 0.0
        self._last_audio_scan = -math.inf
        self._last_mute_poll = -math.inf
        self._mute_dirty = True

        self._active_job: _WriteJob | None = None
        self._running_job: _WriteJob | None = None
        self._in_apply = False
        self._stopping = False
        self._job_seq = 0
        self._idem_cache: dict[str, tuple[float, dict[str, Any]]] = {}

        # Клиенты, метр уровней, фоновая петля и оверлей WS
        self._client_count = 0
        self._levels_subs = 0
        self._meter_lock = threading.Lock()
        self._meter = None
        self._meter_nodes: tuple[str, str] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._control_thread: threading.Thread | None = None
        self._audio_thread: threading.Thread | None = None
        self._overlay_server = None
        self._overlay_clients: set[Any] = set()
        self._overlay_tasks: set[asyncio.Task[Any]] = set()
        self._overlay_port: int | None = None
        self._overlay_levels_tick = 0
        self._stop_event: asyncio.Event | None = None

        self._ipc = ipc.IpcServer(
            self._socket_path,
            self._handle_rpc,
            on_client_change=self._on_client_change,
            on_subscribe_change=self._on_subscribe_change,
        )

    @property
    def socket_path(self) -> Path:
        return self._socket_path

    @property
    def config(self) -> C.Config:
        with self._lock:
            return self._cfg

    @property
    def state(self) -> AppState:
        with self._state_lock:
            return self._state

    @property
    def meter_running(self) -> bool:
        with self._meter_lock:
            return self._meter is not None and bool(getattr(self._meter, "running", True))

    def _open_wake_pipe(self) -> None:
        with self._wake_lock:
            if self._wake_r is not None and self._wake_w is not None:
                return
            r_fd, w_fd = os.pipe()
            os.set_blocking(r_fd, False)
            os.set_blocking(w_fd, False)
            self._wake_r = r_fd
            self._wake_w = w_fd

    def _close_wake_pipe(self) -> None:
        with self._wake_lock:
            r_fd, self._wake_r = self._wake_r, None
            w_fd, self._wake_w = self._wake_w, None
        for fd in (r_fd, w_fd):
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)

    def _signal_wake(self) -> None:
        self._wake.set()
        with self._wake_lock:
            fd = self._wake_w
            if fd is not None:
                with contextlib.suppress(BlockingIOError, OSError):
                    os.write(fd, b"\x01")

    def _drain_wake_pipe(self) -> None:
        with self._wake_lock:
            fd = self._wake_r
        if fd is None:
            return
        with contextlib.suppress(BlockingIOError, OSError):
            while os.read(fd, 256):
                pass

    def _journal_path(self) -> Path | None:
        if self._explicit_journal is not None:
            return Path(self._explicit_journal)
        return self._core.journal_path()

    def _slot_interval(self) -> float:
        return max(G.POLL_INTERVAL, self._cfg.polling.interval_ms / 1000.0)

    def _active_poll_interval(self) -> float:
        if self._client_count == 0 and self._cfg.polling.background_mode == "drift_only" and self._active_job is None:
            return max(DRIFT_POLL_INTERVAL, self._slot_interval())
        return self._slot_interval()

    # -- жизненный цикл -----------------------------------------------------------------------------------

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._shutting_down = False
        self._open_wake_pipe()
        self._watcher_errors = 0
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        try:
            self._watcher = self._core.watcher()
        except Exception as exc:  # noqa: BLE001 — fallback на опрос sysfs
            log.warning("hotplug: %s — переход на периодическую проверку", exc)
            self._watcher = None

        # Первичный снимок присутствия и OBS до приёма IPC-запросов
        self._probe(initial=True)
        self._live_status()
        self._next_live_at = self._mono() + LIVE_INTERVAL
        self._next_probe_at = self._mono() + PROBE_FALLBACK
        self._scan_audio()

        await self._ipc.start()
        await self._sync_overlay_ws()

        self._control_thread = threading.Thread(target=self._control_loop, name="sc3d-control", daemon=True)
        self._audio_thread = threading.Thread(target=self._audio_loop, name="sc3d-audio", daemon=True)
        self._control_thread.start()
        self._audio_thread.start()
        _sd_notify("READY=1")

    async def stop(self) -> None:
        if not self._running:
            return
        _sd_notify("STOPPING=1")
        self._running = False
        with self._lock:
            self._shutting_down = True
            self._stop_req = True
            self._stop.set()
            self._hotplug_apply_at = None
            self._drift_reapply_pending = False
        self._signal_wake()
        self._audio_wake.set()

        if self._control_thread is not None:
            await asyncio.to_thread(self._control_thread.join, 10.0)
            self._control_thread = None
        if self._audio_thread is not None:
            await asyncio.to_thread(self._audio_thread.join, 5.0)
            self._audio_thread = None

        self._stop_meter()
        self._stop_poll("служба остановлена")
        if self._watcher is not None:
            close = getattr(self._watcher, "close", None)
            if close is not None:
                with contextlib.suppress(Exception):
                    close()
            self._watcher = None

        await self._stop_overlay_ws()
        await self._ipc.stop()
        self._close_wake_pipe()
        core_close = getattr(self._core, "close", None)
        if callable(core_close):
            with contextlib.suppress(Exception):
                core_close()
        if self._stop_event is not None:
            self._stop_event.set()
        self._loop = None

    async def serve_forever(self) -> None:
        await self.start()
        assert self._stop_event is not None
        try:
            await self._stop_event.wait()
        finally:
            await self.stop()

    def request_shutdown(self) -> None:
        with self._lock:
            self._shutting_down = True
            self._stop_req = True
            self._stop.set()
        self._signal_wake()
        self._audio_wake.set()
        loop, ev = self._loop, self._stop_event
        if loop is not None and ev is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(ev.set)

    # -- коллбеки IPC и события ---------------------------------------------------------------------------

    def _on_client_change(self, count: int) -> None:
        with self._lock:
            self._client_count = count
        self._signal_wake()

    def _on_subscribe_change(self, counts: dict[str, int]) -> None:
        with self._lock:
            self._levels_subs = int(counts.get("levels", 0))
        self._audio_wake.set()

    def _emit(self, name: str, data: Mapping[str, Any] | None = None, *, droppable: bool | None = None) -> int:
        seq = self._ipc.emit(name, data, droppable=droppable)
        if name == "state" and self._overlay_server is not None:
            self._schedule_overlay_push()
        return seq

    def _emit_state(self) -> None:
        self._emit("state", self._snapshot_payload())

    def _snapshot_payload(self) -> dict[str, Any]:
        with self._state_lock:
            st = self._state
            pw = self._pw_nodes
            double_proc = self._double_processing
            prof_label = self._applied_profile
            drift = self._drift_active
            blocks = dict(self._section_blocks)
            sections_loaded = sorted(self._sections_loaded)
            query_dict = dict(self._query_dict) if self._query_dict is not None else None
        if prof_label and st.profile != prof_label:
            st = replace(st, profile=prof_label)
        dsp_metrics = None
        if query_dict is not None:
            cpu_mhz = query_dict.get("cpu_mhz") or 0
            ram_max = query_dict.get("ram_max_kb") or 0
            dsp_metrics = {
                "cpuPct": round(100 * query_dict["mcps"] / cpu_mhz) if cpu_mhz else None,
                "ramPct": round(100 * query_dict["ram_kb"] / ram_max) if ram_max else None,
                "ramKb": query_dict.get("ram_kb"),
                "ramMaxKb": query_dict.get("ram_max_kb"),
                "mcps": query_dict.get("mcps"),
                "cpuMhz": query_dict.get("cpu_mhz"),
            }
        with self._lock:
            job = self._running_job or self._active_job
            running = self._running_job is not None
            active_job = None if job is None else {
                "job_id": job.job_id,
                "what": job.what,
                "title": job.title,
                "running": running,
                "total": job.total,
            }
            blocked = self._blocked
        pw_dict = None
        if pw is not None:
            pw_dict = {
                "source_id": getattr(pw, "source_id", None),
                "source_name": getattr(pw, "source_name", None),
                "sink_id": getattr(pw, "sink_id", None),
                "sink_name": getattr(pw, "sink_name", None),
            }
        return {
            "epoch": self._ipc.epoch,
            "seq": self._ipc.seq,
            "state": ipc.serialize_state(st),
            "pipewire": pw_dict,
            "double_processing": double_proc,
            "profile_label": prof_label,
            "dsp_metrics": dsp_metrics,
            "drift": drift,
            "active_job": active_job,
            "circuit_open": bool(blocked),
            "circuit_note": blocked,
            "sections_loaded": sections_loaded,
            "section_blocks": blocks,
        }

    # -- оверлей HTTP + WebSocket (строго read-only, только 127.0.0.1) ------------------------------------

    _OVERLAY_MAX_CLIENTS = 32
    _OVERLAY_HTML_PATH = Path(__file__).resolve().parent / "app" / "overlay.html"
    _OVERLAY_HTML_CACHE: bytes | None = None
    _OVERLAY_CSP = (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "connect-src ws://127.0.0.1:* ws://localhost:*; img-src data:;"
    )

    @classmethod
    def _load_overlay_html(cls) -> bytes:
        if cls._OVERLAY_HTML_CACHE is None:
            cls._OVERLAY_HTML_CACHE = cls._OVERLAY_HTML_PATH.read_bytes()
        return cls._OVERLAY_HTML_CACHE

    def _overlay_payload(self) -> str:
        with self._state_lock:
            st = self._state
            prof_label = self._applied_profile
            drift = self._drift_active
            query_dict = dict(self._query_dict) if self._query_dict is not None else None
        with self._lock:
            circuit_open = bool(self._blocked)
        dsp_load_pct = None
        dsp_ram_pct = None
        if query_dict is not None:
            cpu_mhz = query_dict.get("cpu_mhz") or 0
            ram_max = query_dict.get("ram_max_kb") or 0
            if cpu_mhz:
                dsp_load_pct = round(100 * query_dict["mcps"] / cpu_mhz)
            if ram_max:
                dsp_ram_pct = round(100 * query_dict["ram_kb"] / ram_max)
        electric_key = st.sc3.electric_key
        at_node = st.sc3.nodes.get(R.AUTOTUNE)
        if electric_key is None and at_node and len(at_node) >= 2 and at_node[0] and at_node[1] == ord("X"):
            electric_key = "X"
        prof_slug = st.profile or prof_label
        prof_title = ""
        if prof_slug:
            if prof_slug in PR.PROFILES:
                prof_title = PR.PROFILES[prof_slug].title
            elif prof_slug == "factory":
                prof_title = "Factory"
            else:
                prof_title = prof_slug
        return json.dumps({
            "type": "state",
            "link": st.sc3.link.value,
            "live": st.live.value,
            "live_since": st.live_since,
            "mic_fader": st.sc3.mic.fader,
            "mic_muted": st.sc3.mic.muted,
            "mic_trim_db": st.sc3.mic.trim_db,
            "pw_muted": st.audio.pw_muted,
            "line_in_fader": st.sc3.line_in.fader,
            "voice": st.sc3.voice,
            "electric_key": electric_key,
            "profile": prof_slug,
            "profile_slug": prof_slug,
            "profile_title": prof_title,
            "to_pc_db": st.audio.to_pc_db,
            "from_pc_db": st.audio.from_pc_db,
            "audio_present": st.audio.present,
            "dsp_load_pct": dsp_load_pct,
            "dsp_ram_pct": dsp_ram_pct,
            "drift": drift,
            "circuit_open": circuit_open,
        }, ensure_ascii=False, separators=(",", ":"))

    def _spawn_overlay_broadcast(self, payload: str) -> None:
        task = asyncio.create_task(self._broadcast_overlay(payload))
        self._overlay_tasks.add(task)
        task.add_done_callback(self._overlay_tasks.discard)

    def _schedule_overlay_push(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or not self._overlay_clients:
            return
        payload = self._overlay_payload()
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(self._spawn_overlay_broadcast, payload)

    def _schedule_overlay_levels(self, to_pc: float | None, from_pc: float | None) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or not self._overlay_clients:
            return
        self._overlay_levels_tick = (self._overlay_levels_tick + 1) & 1
        if self._overlay_levels_tick:
            return
        payload = json.dumps(
            {"type": "levels", "to_pc_db": to_pc, "from_pc_db": from_pc},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(self._spawn_overlay_broadcast, payload)

    async def _send_overlay_one(self, ws: Any, payload: str) -> Any | None:
        try:
            await asyncio.wait_for(ws.send(payload), timeout=0.5)
            return None
        except Exception:  # noqa: BLE001 — отключившийся или зависший клиент
            return ws

    async def _close_overlay_ws(self, ws: Any, timeout: float = 0.2) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(ws.close(), timeout=timeout)

    async def _broadcast_overlay(self, payload: str) -> None:
        clients = list(self._overlay_clients)
        if not clients:
            return
        results = await asyncio.gather(*(self._send_overlay_one(ws, payload) for ws in clients))
        dead = [ws for ws in results if ws is not None]
        if dead:
            for ws in dead:
                self._overlay_clients.discard(ws)
            await asyncio.gather(*(self._close_overlay_ws(ws) for ws in dead))
            self._audio_wake.set()

    def _is_allowed_overlay_origin(self, request) -> bool:
        get_all = getattr(request.headers, "get_all", None)
        if callable(get_all):
            origins = get_all("Origin")
        else:
            raw = request.headers.get("Origin")
            origins = [] if raw is None else [raw]
        if not origins:
            return True
        if len(origins) != 1:
            return False
        origin = origins[0]
        if origin == "null":
            return True
        port = self._overlay_port
        if port is None:
            return False
        return origin.lower() in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    def _handle_overlay_http(self, _connection, request):
        from websockets.datastructures import Headers
        from websockets.http11 import Response

        upgrade = request.headers.get("Upgrade", "")
        if upgrade.lower() == "websocket":
            if not self._is_allowed_overlay_origin(request):
                body = b"Forbidden\n"
                headers = Headers([
                    ("Content-Type", "text/plain; charset=utf-8"),
                    ("Referrer-Policy", "no-referrer"),
                    ("X-Content-Type-Options", "nosniff"),
                    ("Content-Length", str(len(body))),
                ])
                return Response(403, "Forbidden", headers, body)
            return None
        method = str(getattr(request, "method", "GET") or "GET").upper()
        if method not in ("GET", "HEAD"):
            body = b"Method Not Allowed\n"
            headers = Headers([
                ("Content-Type", "text/plain; charset=utf-8"),
                ("Allow", "GET, HEAD"),
                ("Referrer-Policy", "no-referrer"),
                ("X-Content-Type-Options", "nosniff"),
                ("Content-Length", str(len(body))),
            ])
            return Response(405, "Method Not Allowed", headers, body)
        path = request.path.split("?", 1)[0]
        if path in ("/", "/index.html", "/overlay", "/overlay.html"):
            body = b"" if method == "HEAD" else self._load_overlay_html()
            headers = Headers([
                ("Content-Type", "text/html; charset=utf-8"),
                ("Cache-Control", "no-store"),
                ("Referrer-Policy", "no-referrer"),
                ("X-Content-Type-Options", "nosniff"),
                ("Content-Security-Policy", self._OVERLAY_CSP),
                ("Content-Length", str(len(self._load_overlay_html()))),
            ])
            return Response(200, "OK", headers, body)
        if path == "/health":
            raw = json.dumps({"ok": True, "protocol": ipc.PROTOCOL_VERSION}).encode("utf-8")
            body = b"" if method == "HEAD" else raw
            headers = Headers([
                ("Content-Type", "application/json; charset=utf-8"),
                ("Cache-Control", "no-store"),
                ("Referrer-Policy", "no-referrer"),
                ("X-Content-Type-Options", "nosniff"),
                ("Content-Length", str(len(raw))),
            ])
            return Response(200, "OK", headers, body)
        body = b"Not Found\n" if method != "HEAD" else b""
        headers = Headers([
            ("Content-Type", "text/plain; charset=utf-8"),
            ("Referrer-Policy", "no-referrer"),
            ("X-Content-Type-Options", "nosniff"),
            ("Content-Length", str(len(b"Not Found\n"))),
        ])
        return Response(404, "Not Found", headers, body)

    async def _handle_overlay_ws(self, ws) -> None:
        if len(self._overlay_clients) >= self._OVERLAY_MAX_CLIENTS:
            with contextlib.suppress(Exception):
                await ws.close(code=1013, reason="too many overlay clients")
            return
        self._overlay_clients.add(ws)
        self._audio_wake.set()
        try:
            await ws.send(self._overlay_payload())
            async for _msg in ws:
                await ws.close(code=1008, reason="read-only")
                break
        except Exception as exc:  # noqa: BLE001
            log.debug("оверлей WebSocket клиент отключён: %s", exc)
        finally:
            self._overlay_clients.discard(ws)
            self._audio_wake.set()

    async def _sync_overlay_ws(self) -> None:
        cfg = self.config.obs
        want = self._allow_overlay_ws and cfg.overlay_ws_enabled
        if not want:
            await self._stop_overlay_ws()
            return
        if self._overlay_server is not None and self._overlay_port == cfg.overlay_ws_port:
            return
        await self._stop_overlay_ws()
        try:
            from websockets.asyncio.server import serve
        except ImportError:
            log.warning("websockets не установлен — оверлей WebSocket пропущен")
            return
        try:
            self._overlay_server = await serve(
                self._handle_overlay_ws,
                "127.0.0.1",
                cfg.overlay_ws_port,
                process_request=self._handle_overlay_http,
                compression=None,
                max_size=4096,
            )
            self._overlay_port = cfg.overlay_ws_port
        except OSError as exc:
            log.warning("оверлей WebSocket на 127.0.0.1:%d не запущен: %s", cfg.overlay_ws_port, exc)
            self._overlay_server = None
            self._overlay_port = None

    async def _stop_overlay_ws(self) -> None:
        srv, self._overlay_server = self._overlay_server, None
        self._overlay_port = None
        tasks = list(self._overlay_tasks)
        self._overlay_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=1.0)
        clients = list(self._overlay_clients)
        self._overlay_clients.clear()
        for ws in clients:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(ws.close(), timeout=0.5)
        if srv is not None:
            srv.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(srv.wait_closed(), timeout=1.0)

    # -- рабочий поток управления SC3 и OBS ---------------------------------------------------------------

    def _control_loop(self) -> None:
        while not self._shutting_down:
            with self._lock:
                refresh_pending = self._refresh_pending
                self._refresh_pending = False
            if refresh_pending:
                self._next_probe_at = 0.0
                self._fails = 0
                self._probe()
                if self._plan is not None:
                    self._plan.refresh()

            now = self._mono()
            if now >= self._next_live_at:
                self._live_status()
                self._next_live_at = self._mono() + LIVE_INTERVAL
                self._update_poll()

            if self._watcher is None and now >= self._next_probe_at:
                self._probe()
                self._next_probe_at = self._mono() + PROBE_FALLBACK
            elif self._watcher is not None:
                self._drain_watcher()

            self._maybe_arm_hotplug_apply()
            self._maybe_queue_drift_reapply()
            self._update_poll()

            if self._session is not None and self._active_poll_interval() < self._sched_interval:
                self._schedule()

            if self._session is not None and self._mono() >= self._at:
                self._slot()

            wait_s = self._next_wait_seconds()
            self._wait_control(wait_s)

        self._stop_poll("служба остановлена")

    def _on_watcher_error(self, exc: OSError) -> None:
        self._watcher_errors += 1
        log.warning("hotplug (%d/3): %s", self._watcher_errors, exc)
        if self._watcher_errors >= 3:
            watcher, self._watcher = self._watcher, None
            self._next_probe_at = self._mono() + PROBE_FALLBACK
            if watcher is not None:
                close = getattr(watcher, "close", None)
                if close is not None:
                    with contextlib.suppress(Exception):
                        close()
            log.warning("hotplug отключён после 3 ошибок подряд — переход на периодическую проверку")

    def _drain_watcher(self) -> None:
        watcher = self._watcher
        if watcher is None:
            return
        try:
            fd = watcher.fileno()
            ready, _, _ = select.select([fd], [], [], 0.0)
            if ready and watcher.poll():
                self._watcher_errors = 0
                self._probe()
            else:
                self._watcher_errors = 0
        except OSError as exc:
            self._on_watcher_error(exc)
            if self._watcher is not None:
                self._probe()
        except Exception as exc:  # noqa: BLE001
            log.warning("hotplug: %s", exc)
            self._probe()

    def _wait_control(self, real_seconds: float) -> None:
        if self._wake.is_set():
            self._wake.clear()
            self._drain_wake_pipe()
            return
        timeout = max(0.002, min(real_seconds, 0.05))
        fds: list[int] = []
        watcher = self._watcher
        watcher_fd: int | None = None
        if watcher is not None:
            try:
                watcher_fd = watcher.fileno()
                fds.append(watcher_fd)
            except OSError as exc:
                self._on_watcher_error(exc)
                watcher = None
                watcher_fd = None
            except Exception as exc:  # noqa: BLE001
                log.debug("ожидание watcher: %s", exc)
                watcher = None
                watcher_fd = None
        with self._wake_lock:
            wake_r = self._wake_r
        if wake_r is not None:
            fds.append(wake_r)
        if fds:
            try:
                ready, _, _ = select.select(fds, [], [], timeout)
            except OSError as exc:
                if watcher is not None:
                    self._on_watcher_error(exc)
                ready = []
                self._wake.wait(timeout)
            if wake_r is not None and wake_r in ready:
                self._drain_wake_pipe()
                self._wake.clear()
            if watcher is not None and watcher_fd is not None and watcher_fd in ready:
                try:
                    if watcher.poll():
                        self._watcher_errors = 0
                        self._probe()
                except OSError as exc:
                    self._on_watcher_error(exc)
                except Exception as exc:  # noqa: BLE001
                    log.debug("ожидание watcher: %s", exc)
            return
        self._wake.wait(timeout)
        self._wake.clear()

    def _next_wait_seconds(self) -> float:
        now = self._mono()
        deadlines = [self._next_live_at]
        if self._watcher is None:
            deadlines.append(self._next_probe_at)
        if self._session is not None:
            deadlines.append(self._at)
        if self._hotplug_apply_at is not None:
            deadlines.append(self._hotplug_apply_at)
        soonest = min(deadlines)
        return max(0.001, (soonest - now) / self._time_scale)

    def _probe(self, *, initial: bool = False) -> None:
        prev = self._link
        try:
            link, detail = self._core.probe()
        except Exception as exc:  # noqa: BLE001
            link, detail = Link.ERROR, f"проверка присутствия SC3: {exc}"
        with self._lock:
            self._link = link
            if link is not Link.CONNECTED:
                self._blocked = ""
                self._blocked_link = None
                self._hotplug_apply_at = None
                self._drift_active = False
                self._drift_reapply_pending = False
                self._section_queue.clear()
            elif prev is not Link.CONNECTED or initial:
                self._blocked = ""
                self._blocked_link = None
                if (
                    self._cfg.profiles.auto_apply_on_hotplug
                    and self._cfg.profiles.active
                    and self._cfg.safety.write_tier != "off"
                ):
                    self._hotplug_apply_at = self._mono() + self._cfg.profiles.hotplug_settle_ms / 1000.0
        with self._state_lock:
            sc3 = self._state.sc3
            note = self._state.acp_note
            if link is not Link.CONNECTED:
                sc3 = Sc3State(link=link)
                note = detail or f"SC3 {view.LINK_WORDS[link]}"
            elif sc3.link is not Link.CONNECTED:
                sc3 = replace(sc3, link=Link.CONNECTED)
                note = ""
            self._state = replace(self._state, sc3=sc3, acp_note=note)
        if prev != link or initial:
            self._audio_wake.set()
            self._emit_state()
        self._update_poll()

    def _live_status(self) -> tuple[Live, float | None]:
        """Свежий статус эфира из OBS (ошибка → UNKNOWN, fail-closed)."""
        try:
            live, since = self._core.live_status()
        except Exception as exc:  # noqa: BLE001
            log.warning("OBS: %s", exc)
            live, since = Live.UNKNOWN, None
        note = "" if live is Live.OFF else self._guard.check_live(live)
        with self._lock:
            changed = (live != self._live) or (since != self._live_since)
            self._live = live
            self._live_since = since
        with self._state_lock:
            prev_live = self._state.live
            next_note = note if note else ("" if prev_live is not Live.OFF else self._state.acp_note)
            self._state = replace(self._state, live=live, live_since=since, acp_note=next_note)
        if changed:
            self._emit_state()
        return live, since

    def _need_session(self) -> bool:
        with self._lock:
            if self._active_job is not None:
                return True
            if self._hotplug_apply_at is not None and self._cfg.profiles.auto_apply_on_hotplug:
                return True
            if self._drift_reapply_pending:
                return True
            if self._section_queue:
                return True
            if self._client_count > 0:
                return True
            return self._cfg.polling.background_mode == "drift_only"

    def _poll_unwanted(self) -> str:
        if not getattr(self._core, "continuous_polling", True):
            return "постоянный опрос выключен"
        if self._link is not Link.CONNECTED:
            return "SC3 не на связи"
        if self._blocked:
            return self._blocked
        if self._live is not Live.OFF:
            return "эфир"
        if not self._need_session():
            return "нет подключённых клиентов"
        return ""

    def _update_poll(self) -> None:
        if self._shutting_down:
            if self._session is not None:
                self._stop_poll("служба остановлена")
            return
        unwanted = self._poll_unwanted()
        if unwanted and self._session is not None:
            if unwanted in ("эфир", "SC3 не на связи", "нет подключённых клиентов") or self._blocked:
                self._stop_poll(self._blocked if self._blocked else unwanted)
        elif not unwanted and self._session is None:
            self._start_poll()

    def _start_poll(self) -> None:
        live, _since = self._live_status()
        if live is not Live.OFF:
            return
        note = self._guard.check_poll(live)
        if note:
            return
        full = not self._guard.check(live)
        self._guard.mark_poll()
        try:
            session = self._core.open_sc3()
        except OpenFailed as exc:
            if exc.note != SC3_BUSY:
                self._guard.mark()
            if exc.link is not None:
                with self._lock:
                    self._blocked = exc.note
                    self._blocked_link = exc.link
                with self._state_lock:
                    self._state = replace(self._state, sc3=Sc3State(link=exc.link), acp_note=exc.note)
            else:
                with self._state_lock:
                    self._state = replace(self._state, acp_note=exc.note)
            self._emit_state()
            return
        except Exception as exc:  # noqa: BLE001
            self._guard.mark()
            with self._state_lock:
                self._state = replace(self._state, acp_note=f"SC3 не открылся: {exc}")
            self._emit_state()
            return
        if full:
            self._guard.mark()
        self._session = session
        self._plan = poll.Plan(full, dsp=True)
        if self._state.sc3.dsp_load is None and R.QUERY not in self._plan.queue:
            self._plan.queue.append(R.QUERY)
        self._t0 = self._last = self._mono()
        self._k = 0
        self._sched_interval = 0.0
        self._fails = 0
        self._drift_turn = 0
        with self._state_lock:
            self._state = replace(
                self._state,
                sc3=replace(self._state.sc3, link=Link.CONNECTED, firmware="V22", read_at=time.time()),
                acp_note="",
            )
        self._schedule()
        self._emit_state()

    def _stop_poll(self, note: str) -> None:
        session, self._session = self._session, None
        if session is None:
            return
        self._drop_queued_job(note or "опрос SC3 остановлен")
        try:
            session.close()
        except Exception as exc:  # noqa: BLE001
            log.warning("закрытие SC3: %s", exc)
        self._guard.mark()
        with self._state_lock:
            if note and note != "нет подключённых клиентов":
                self._state = replace(self._state, acp_note=note)
        self._emit_state()

    def _schedule(self) -> None:
        interval = self._active_poll_interval()
        if interval != self._sched_interval:
            self._t0 = self._last
            self._k = 0
            self._sched_interval = interval
        self._k, self._at = poll.next_slot(
            self._t0, self._k, self._mono(), self._last, interval=interval
        )

    def _next_ctrl_for_slot(self) -> tuple[str | None, int]:
        assert self._plan is not None
        if self._plan.queue:
            return None, self._plan.next()
        with self._lock:
            if self._section_queue:
                return self._section_queue.pop(0)
        if self._client_count == 0 and self._cfg.polling.background_mode == "drift_only" and self._active_job is None:
            ctrl = R.PITCH if (self._drift_turn % 2 == 0) else R.AUTOTUNE
            self._drift_turn += 1
            return None, ctrl
        return None, self._plan.next()

    def _handle_section_slot(self, section: str, ctrl: int) -> None:
        self._guard.mark_poll()
        self._last = self._mono()
        if self._plan is not None:
            self._plan.delay_mute(self._slot_interval())
        ok = False
        try:
            if ctrl in P.SYSTEM:
                body = self._session.read(ctrl)
                if body is not None:
                    with self._state_lock:
                        self._section_blocks[f"{ctrl:#04x}"] = _format_block_summary(ctrl, body)
                    ok = True
            else:
                vals = self._session.node(ctrl)
                if vals is not None and len(vals) >= R.NEED.get(ctrl, 0):
                    tvals = tuple(vals)
                    with self._state_lock:
                        new_nodes = {**self._state.sc3.nodes, ctrl: tvals}
                        sc3_up: dict[str, Any] = {"nodes": new_nodes, "read_at": time.time()}
                        if ctrl == R.PITCH:
                            voice = R.voice(vals)
                            sc3_up["voice"] = voice
                            if self._plan is not None:
                                self._plan._seen["voice"] = voice
                        elif ctrl == R.AUTOTUNE:
                            ekey = R.electric_key(vals)
                            sc3_up["electric_key"] = ekey
                            if self._plan is not None:
                                self._plan._seen["electric_key"] = ekey
                        elif ctrl in R.DSP_NODES and self._plan is not None:
                            self._plan.nodes[ctrl] = tvals
                            if ctrl == R.MIC_TRIM:
                                sc3_up["mic_trim"] = R.mic_trim(vals)
                        self._state = replace(self._state, sc3=replace(self._state.sc3, **sc3_up))
                    ok = True
            if ok:
                self._fails = 0
            else:
                self._fails += 1
                self._section_failed.add(section)
                if self._fails >= poll.MAX_FAILS:
                    self._trip_circuit_breaker()
                    return
        except Exception as exc:  # noqa: BLE001
            log.info("секция %s %#04x: %s", section, ctrl, exc)
            self._fails += 1
            self._section_failed.add(section)
            if self._fails >= poll.MAX_FAILS:
                self._trip_circuit_breaker()
                return
        if section == "_sync":
            self._update_double_processing()
            self._emit_state()
            return
        with self._lock:
            done = all(sec != section for sec, _ in self._section_queue)
        if done:
            failed = section in self._section_failed
            self._section_failed.discard(section)
            if not failed:
                with self._state_lock:
                    self._sections_loaded.add(section)
        self._update_double_processing()
        self._emit("section", {"section": section, "ctrl": ctrl, "done": done, "ok": ok})
        if done:
            self._emit_state()

    def _trip_circuit_breaker(self) -> None:
        msg = f"{poll.MAX_FAILS} неудачи чтения подряд — опрос SC3 выключен до переподключения"
        with self._lock:
            self._blocked = msg
            self._blocked_link = Link.ERROR
        self._stop_poll(msg)
        with self._state_lock:
            self._state = replace(self._state, sc3=Sc3State(link=Link.ERROR, firmware="V22"), acp_note=msg)
        self._emit_state()

    def _slot(self) -> None:
        if self._session is None or self._plan is None:
            return
        if self._mono() < self._at:
            return
        note = self._guard.check_poll(self._live)
        if note:
            if self._live is not Live.OFF:
                self._stop_poll(note)
            else:
                self._at = self._last + self._active_poll_interval()
            return
        with self._lock:
            pending = self._active_job is not None
            cancelled = self._stop_req or self._stop.is_set()
        if pending and (cancelled or self._plan.ready_to_write()):
            self._run_job()
            if self._session is not None:
                self._schedule()
            return

        section, ctrl = self._next_ctrl_for_slot()
        if section is not None:
            self._handle_section_slot(section, ctrl)
            if self._session is not None:
                self._schedule()
            return

        self._guard.mark_poll()
        self._last = self._mono()
        try:
            body = self._session.read(ctrl)
        except Exception as exc:  # noqa: BLE001
            log.info("опрос %#04x: %s", ctrl, exc)
            body = None
        update = None
        if body is not None:
            try:
                update = self._plan.parse(ctrl, body, now=self._mono())
            except poll.BadReply as exc:
                log.info("опрос: %s", exc)
        if update is None:
            self._plan.retry(ctrl)
            self._fails += 1
            if self._fails >= poll.MAX_FAILS:
                self._trip_circuit_breaker()
                return
            self._schedule()
            return

        self._fails = 0
        preset_changed = bool(update.get("preset_changed"))
        if ctrl == R.QUERY and body is not None:
            with contextlib.suppress(Exception):
                self._query_dict = L.query(body)
        if update:
            update["read_at"] = time.time()
            with self._state_lock:
                self._state = replace(self._state, sc3=poll.merge(self._state.sc3, update))
            if preset_changed:
                self._handle_drift_event()
            self._maybe_arm_drift_reapply()
            self._update_double_processing()
            self._emit_state()
        self._schedule()

    def _handle_drift_event(self) -> None:
        st = self.state.sc3
        with self._lock:
            self._drift_active = True
            self._applied_profile = ""
        with self._state_lock:
            self._state = replace(self._state, profile="")
        self._emit(
            "notice",
            {
                "kind": "drift",
                "message": "кнопка на панели перезаписала узлы DSP — перечитываю состояние",
                "voice": st.voice,
                "electric_key": st.electric_key,
            },
        )

    def _maybe_arm_drift_reapply(self) -> None:
        st = self.state.sc3
        with self._lock:
            if not self._drift_active:
                return
            if self._cfg.profiles.on_button_overwrite != "reapply_on_off":
                return
            if self._cfg.safety.write_tier == "off" or not self._cfg.profiles.active:
                return
            if self._live is not Live.OFF or self._link is not Link.CONNECTED:
                return
            if st.voice == "" and st.electric_key == "":
                self._drift_active = False
                self._drift_reapply_pending = True

    def _maybe_queue_drift_reapply(self) -> None:
        with self._lock:
            if not self._drift_reapply_pending:
                return
            if self._active_job is not None:
                return
            if self._plan is None or not self._plan.ready_to_write():
                return
            self._drift_reapply_pending = False
            active = self._cfg.profiles.active
        if not active or self._cfg.safety.write_tier == "off" or self._live is not Live.OFF:
            return
        try:
            job = self._prepare_profile_job(active)
            self._queue_job(job)
            self._emit("notice", {"kind": "reapply", "profile": active, "message": f"повторное применение «{active}»"})
        except ipc.IpcError as exc:
            log.info("автовозврат профиля %s отклонён: %s", active, exc)

    def _maybe_arm_hotplug_apply(self) -> None:
        with self._lock:
            due = self._hotplug_apply_at
            if due is None or self._mono() < due:
                return
            self._hotplug_apply_at = None
            active = self._cfg.profiles.active
            auto = self._cfg.profiles.auto_apply_on_hotplug
            tier = self._cfg.safety.write_tier
            live = self._live
            link = self._link
            has_job = self._active_job is not None
        if not auto or not active or tier == "off" or live is not Live.OFF or link is not Link.CONNECTED or has_job:
            return
        try:
            job = self._prepare_profile_job(active)
            self._queue_job(job)
            self._emit(
                "notice",
                {"kind": "hotplug_apply", "profile": active, "message": f"автоприменение профиля «{active}»"},
            )
        except ipc.IpcError as exc:
            log.info("автоприменение %s при подключении отклонёно: %s", active, exc)

    # -- запись: единственный вход `_apply_plan` ----------------------------------------------------------

    def _write_unwanted(self) -> str:
        """«» — писать можно; иначе причина отказа. Проверяет `self._cfg.safety.write_tier`."""
        if self._cfg.safety.write_tier == "off":
            return WRITE_OFF
        if self._session is None:
            return self._poll_unwanted() or "SC3 сейчас не опрашивается"
        if self._live is not Live.OFF:
            return "эфир"
        return ""

    def _drop_queued_job(self, why: str) -> None:
        with self._lock:
            if self._in_apply or self._active_job is None:
                return
            job, self._active_job = self._active_job, None
            self._stop.clear()
            self._stop_req = False
        self._emit(
            "write.done",
            {
                "job_id": job.job_id,
                "what": job.what,
                "status": "cancelled" if "отмен" in why else "error",
                "done_count": 0,
                "skipped": [],
                "error": why,
                "error_code": "INTERNAL",
                "undoes": job.undoes,
            },
        )

    def _run_job(self) -> None:
        with self._lock:
            job, self._active_job = self._active_job, None
            if job is None:
                return
            self._running_job = job
            cancelled = self._stop_req or self._stop.is_set()
        try:
            if cancelled:
                self._finish_job(job, status="cancelled", done_count=0, skipped=[], error="остановлено до начала записи")
                return
            t_start = self._mono()
            self._apply_plan(job)
            if self._plan is not None:
                self._plan.delay_mute(self._mono() - t_start)
        finally:
            with self._lock:
                self._running_job = None

    def _apply_plan(self, job: _WriteJob) -> None:
        """ЕДИНСТВЕННОЕ место службы, где зовётся `write.apply` (сторож: `tests/test_safety.py`, `DaemonSafety`)."""
        if why := self._write_unwanted():
            code, err_code = (
                (ipc.ERR_WRITE_DISABLED, "WRITE_DISABLED")
                if self._cfg.safety.write_tier == "off"
                else (ipc.ERR_LIVE_GUARD_BLOCKED, "LIVE_GUARD_BLOCKED")
                if self._live is not Live.OFF
                else (ipc.ERR_SC3_UNAVAILABLE, "SC3_UNAVAILABLE")
            )
            self._finish_job(
                job,
                status="refused",
                done_count=0,
                skipped=[],
                error=why,
                error_code=err_code,
                code=code,
            )
            return
        with self._lock:
            if self._stop.is_set() or self._stop_req:
                self._finish_job(
                    job, status="cancelled", done_count=0, skipped=[], error="остановлено до начала записи"
                )
                return
            self._in_apply = True
            self._stopping = False

        session = self._session
        total = job.total

        def step(op: str, n: int, written: int, param, back) -> None:
            if op == "rollback":
                with self._lock:
                    self._stopping = True
            if back is not None:
                base_nodes = self._plan.nodes if self._plan is not None else {}
                cur_tuple = base_nodes.get(param.addr) or self.state.sc3.nodes.get(param.addr)
                if cur_tuple is not None:
                    vals = list(cur_tuple)
                    updated = False
                    if isinstance(param, W.GroupParam) and isinstance(back, tuple):
                        end = param.offset + param.count
                        if end <= len(vals):
                            vals[param.offset:end] = list(back)
                            updated = True
                    elif isinstance(back, int) and param.idx < len(vals):
                        vals[param.idx] = back
                        updated = True
                    if updated:
                        tvals = tuple(vals)
                        if self._plan is not None and param.addr in self._plan.nodes:
                            self._plan.nodes[param.addr] = tvals
                        up: dict[str, Any] = {"nodes": {param.addr: tvals}, "read_at": time.time()}
                        if param.addr == R.MIC_TRIM and isinstance(back, int):
                            up["mic_trim"] = R.mic_trim(vals)
                        elif param.addr == R.PITCH:
                            voice = R.voice(vals)
                            up["voice"] = voice
                            if self._plan is not None:
                                self._plan._seen["voice"] = voice
                        elif param.addr == R.AUTOTUNE:
                            ekey = R.electric_key(vals)
                            up["electric_key"] = ekey
                            if self._plan is not None:
                                self._plan._seen["electric_key"] = ekey
                        with self._state_lock:
                            self._state = replace(self._state, sc3=poll.merge(self._state.sc3, up))
                        self._emit_state()
            self._emit(
                "write.progress",
                {
                    "job_id": job.job_id,
                    "title": f"{job.title} — откат" if op == "rollback" else job.title,
                    "op": op,
                    "done": n,
                    "total": written if op == "rollback" else max(total, n),
                    "key": param.key,
                },
            )

        def on_intent(phase: str, n: int, param) -> None:
            self._emit(
                "write.progress",
                {
                    "job_id": job.job_id,
                    "title": f"{job.title} — откат" if phase == "rollback" else job.title,
                    "op": "intent",
                    "done": n,
                    "total": max(total, n),
                    "key": param.key,
                },
            )

        journal = ProgressJournal(
            self._journal_path(), what=job.what, undoes=job.undoes, step=step, on_intent=on_intent
        )
        self._emit(
            "write.progress",
            {"job_id": job.job_id, "title": job.title, "op": "start", "done": 0, "total": total},
        )
        session.pace = self._pace
        res, err = None, None
        try:
            res = W.apply(
                session,
                job.plan,
                live=self._live_before_acp,
                guard=poll.WriteGuard(self._guard),
                journal=journal,
                clock=self._mono,
                sleep=self._sleep,
                allowed_tier=self._cfg.safety.write_tier,
                cpu_ceiling_pct=float(self._cfg.safety.cpu_ceiling_pct),
                ram_ceiling_pct=float(self._cfg.safety.ram_ceiling_pct),
                batch_verify=True,
            )
        except (WriteStopped, W.WriteRefused, W.WriteError) as exc:
            err = exc
        except Exception as exc:  # noqa: BLE001 — не роняем поток службы
            log.warning("запись (%s): %s", job.what, exc)
            err = exc
        finally:
            session.pace = None
            with self._lock:
                self._in_apply = False
                self._stopping = False
                self._stop.clear()
                self._stop_req = False

        if self._plan is not None:
            self._plan.reread(R.DSP_NODES)
        done_params = [d.write.param for d in res.done] if res is not None else [w.param for w in job.plan.writes]
        written_extra = sorted({
            p.addr for p in done_params
            if p.addr not in R.DSP_NODES and p.addr not in P.NEVER
        })
        if written_extra:
            with self._lock:
                existing = set(self._section_queue)
                for addr in written_extra:
                    pair = ("_sync", addr)
                    if pair not in existing:
                        self._section_queue.append(pair)
                        existing.add(pair)
        if err is None and res is not None:
            if job.profile_name is not None:
                with self._lock:
                    self._applied_profile = job.profile_name
                    self._drift_active = False
                    if job.ab_slot in ("a", "b"):
                        self._ab_side = job.ab_slot
                    else:
                        self._ab_side = "a"
                with self._state_lock:
                    self._state = replace(self._state, profile=job.profile_name)
            elif job.undoes is not None:
                with self._lock:
                    self._applied_profile = ""
                with self._state_lock:
                    self._state = replace(self._state, profile=None)
            self._update_double_processing()
            self._finish_job(
                job,
                status="ok",
                done_count=len(res.done),
                skipped=[w.param.key for w in res.skipped],
            )
            self._emit_state()
        elif isinstance(err, WriteStopped):
            wrote = sum(1 for e in journal.entries if e.get("op") == "write")
            back = sum(1 for e in journal.entries if e.get("op") == "rollback" and e.get("ok"))
            self._finish_job(
                job,
                status="cancelled",
                done_count=wrote,
                skipped=[],
                error=str(err),
                rolled_back=(back == wrote),
            )
        else:
            code, err_code = _classify_write_error(err)
            status = "refused" if isinstance(err, W.WriteRefused) else "error"
            done_count = len(err.done) if isinstance(err, W.WriteRefused) else 0
            self._finish_job(
                job,
                status=status,
                done_count=done_count,
                skipped=[],
                error=str(err),
                error_code=err_code,
                code=code,
            )
        self._update_poll()

    def _finish_job(
        self,
        job: _WriteJob,
        *,
        status: str,
        done_count: int,
        skipped: list[str],
        error: str = "",
        error_code: str = "",
        code: int = 0,
        rolled_back: bool | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "job_id": job.job_id,
            "what": job.what,
            "title": job.title,
            "status": status,
            "done_count": done_count,
            "skipped": skipped,
            "error": error,
            "error_code": error_code,
            "code": code,
            "undoes": job.undoes,
            "profile": job.profile_name,
        }
        if rolled_back is not None:
            payload["rolled_back"] = rolled_back
        self._emit("write.done", payload)

    def _live_before_acp(self) -> Live:
        """Свежий статус OBS прямо перед каждым кадром записи + проверка отмены (одноразовый переход к откату)."""
        self._wait_slot()
        with self._lock:
            stop_now = self._stop.is_set() and not self._stopping
            if stop_now:
                self._stopping = True
        if stop_now:
            raise WriteStopped("остановлено клиентом")
        return self._live_status()[0]

    def _wait_slot(self) -> None:
        left = self._last + self._slot_interval() - self._mono()
        if left > 0:
            if self._stopping:
                self._sleep(left)
            else:
                self._stop.wait(left / self._time_scale)

    def _pace(self) -> None:
        self._wait_slot()
        self._guard.mark_poll()
        self._last = self._mono()

    # -- PipeWire: узлы, mute (одно место), ref-counted LevelMeter ---------------------------------------

    def _audio_loop(self) -> None:
        while not self._shutting_down:
            now = self._mono()
            if self._pw_nodes is None or now - self._last_audio_scan >= AUDIO_INTERVAL * self._time_scale:
                self._scan_audio()
            elif self._mute_dirty or now - self._last_mute_poll >= AUDIO_INTERVAL * self._time_scale:
                self._mute_dirty = False
                self._read_mute()
            self._sync_meter()
            if self.meter_running:
                self._emit_levels()
                self._audio_wake.wait(1.0 / METER_HZ)
            else:
                self._audio_wake.wait(0.25)
            self._audio_wake.clear()
        self._stop_meter()

    def _scan_audio(self) -> None:
        self._last_audio_scan = self._mono()
        pw_cfg = self.config.pipewire
        filter_name = pw_cfg.companion_filter_node if (pw_cfg.warn_double_processing and pw_cfg.companion_filter_node) else ""
        filter_present: bool | None = None
        try:
            core_scan = getattr(self._core, "scan_audio", None)
            if callable(core_scan):
                nodes, filter_present = core_scan(filter_name)
            elif (
                isinstance(self._core, RealCore)
                and hasattr(PW, "scan_audio")
                and (not filter_name or self._find_filter is PW.find_node_by_name)
            ):
                nodes, filter_present = PW.scan_audio(filter_name)
            else:
                nodes = self._core.find_sc3()
        except Exception as exc:  # noqa: BLE001
            log.warning("PipeWire: %s", exc)
            nodes = None
            filter_present = False if filter_name else None
        changed = False
        with self._state_lock:
            if nodes != self._pw_nodes:
                self._pw_nodes = nodes
                changed = True
                self._state = replace(self._state, audio=replace(self._state.audio, present=nodes is not None))
        if changed:
            self._sync_meter()
        self._mute_dirty = False
        self._read_mute(emit_on_change=True)
        self._update_double_processing(filter_present=filter_present)
        if changed:
            self._emit_state()

    def _read_mute(self, *, emit_on_change: bool = True) -> bool | None:
        self._last_mute_poll = self._mono()
        nodes = self._pw_nodes
        if nodes is None:
            mute = None
        else:
            try:
                mute = self._core.get_mute(nodes)
            except Exception as exc:  # noqa: BLE001
                log.warning("PipeWire mute: %s", exc)
                mute = None
            if mute is None:
                # PipeWire мог перезапуститься — сбросим кэш узлов, чтобы пересканировать на следующем тике
                with self._state_lock:
                    if self._pw_nodes is nodes:
                        self._pw_nodes = None
                        self._state = replace(self._state, audio=replace(self._state.audio, present=False))
                self._sync_meter()
        changed = False
        with self._state_lock:
            if self._state.audio.pw_muted != mute:
                self._state = replace(self._state, audio=replace(self._state.audio, pw_muted=mute))
                changed = True
        if changed and emit_on_change:
            self._emit_state()
        return mute

    def _set_mute(self, muted: bool) -> bool | None:
        """ЕДИНСТВЕННОЕ место в `daemon.py`, где вызывается `self._core.set_mute`."""
        nodes = self._pw_nodes
        if nodes is None:
            raise ipc.IpcError(ipc.ERR_SC3_UNAVAILABLE, "SC3_UNAVAILABLE", "узлы SC3 не найдены в PipeWire")
        try:
            self._core.set_mute(nodes, muted)
        except Exception as exc:  # noqa: BLE001
            raise ipc.IpcError(ipc.ERR_INTERNAL, "INTERNAL", f"PipeWire: {exc}") from None
        self._mute_dirty = True
        self._audio_wake.set()
        return self._read_mute(emit_on_change=True)

    def _sync_meter(self) -> None:
        with self._state_lock:
            pw_nodes = self._pw_nodes
        with self._lock:
            want = (
                (self._levels_subs > 0 or bool(self._overlay_clients))
                and pw_nodes is not None
                and not self._shutting_down
            )
        key = (
            (str(getattr(pw_nodes, "source_name", "") or ""), str(getattr(pw_nodes, "sink_name", "") or ""))
            if pw_nodes is not None
            else None
        )
        need_stop = False
        with self._meter_lock:
            if want:
                if self._meter is not None and self._meter_nodes != key:
                    old_meter, self._meter, self._meter_nodes = self._meter, None, None
                    with contextlib.suppress(Exception):
                        old_meter.stop()
                if self._meter is None:
                    try:
                        meter = self._core.meter(pw_nodes)
                        meter.start()
                        self._meter = meter
                        self._meter_nodes = key
                    except Exception as exc:  # noqa: BLE001
                        log.warning("LevelMeter: %s", exc)
                        self._meter = None
                        self._meter_nodes = None
            elif self._meter is not None:
                need_stop = True
        if need_stop:
            self._stop_meter()

    def _stop_meter(self) -> None:
        with self._meter_lock:
            meter, self._meter, self._meter_nodes = self._meter, None, None
            if meter is not None:
                with contextlib.suppress(Exception):
                    meter.stop()
        with self._state_lock:
            if self._state.audio.to_pc_db is not None or self._state.audio.from_pc_db is not None:
                self._state = replace(self._state, audio=replace(self._state.audio, to_pc_db=None, from_pc_db=None))

    def _emit_levels(self) -> None:
        with self._meter_lock:
            meter = self._meter
            if meter is None:
                return
            try:
                to_pc, from_pc = meter.peaks()
            except Exception as exc:  # noqa: BLE001
                log.warning("LevelMeter peaks: %s", exc)
                return
        with self._state_lock:
            self._state = replace(
                self._state, audio=replace(self._state.audio, to_pc_db=to_pc, from_pc_db=from_pc)
            )
        self._emit("levels", {"to_pc_db": to_pc, "from_pc_db": from_pc}, droppable=True)
        self._schedule_overlay_levels(to_pc, from_pc)

    def _update_double_processing(self, *, filter_present: bool | None = None) -> None:
        cfg = self.config.pipewire
        present = False
        if cfg.warn_double_processing and cfg.companion_filter_node:
            if filter_present is not None:
                present = bool(filter_present)
            elif self._find_filter is not None:
                try:
                    present = bool(self._find_filter(cfg.companion_filter_node))
                except Exception as exc:  # noqa: BLE001
                    log.warning("проверка фильтра PipeWire: %s", exc)
                    present = False
        with self._state_lock:
            active_prof = self._applied_profile not in ("", "clean", "factory")
            eq_active = _eq_is_active(self._state.sc3.nodes)
            dp = bool(present and (active_prof or eq_active))
            changed = (dp != self._double_processing) or (present != self._filter_present)
            self._filter_present = present
            self._double_processing = dp
        if changed:
            self._emit_state()

    # -- подготовка и постановка заданий ------------------------------------------------------------------

    def _check_idempotency(self, params: Mapping[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
        raw = params.get("idempotency_key")
        if raw is None or raw == "":
            return None, None
        if not isinstance(raw, str) or len(raw) > MAX_IDEMPOTENCY_KEY:
            raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", "недопустимый idempotency_key")
        now = self._mono()
        with self._lock:
            expired = [k for k, (ts, _res) in self._idem_cache.items() if now - ts > IDEMPOTENCY_TTL]
            for k in expired:
                del self._idem_cache[k]
            hit = self._idem_cache.get(raw)
            if hit is not None:
                return raw, {**hit[1], "duplicate": True}
        return raw, None

    def _remember_idempotency(self, key: str | None, result: dict[str, Any]) -> None:
        if not key:
            return
        with self._lock:
            self._idem_cache[key] = (self._mono(), dict(result))

    def _check_write_preconditions(self) -> str:
        with self._lock:
            tier = self._cfg.safety.write_tier
            live = self._live
            link = self._link
            busy = self._active_job is not None or self._in_apply
        if tier == "off":
            raise ipc.IpcError(ipc.ERR_WRITE_DISABLED, "WRITE_DISABLED", WRITE_OFF)
        if live is not Live.OFF:
            raise ipc.IpcError(ipc.ERR_LIVE_GUARD_BLOCKED, "LIVE_GUARD_BLOCKED", f"эфир: {live.value}")
        if link is not Link.CONNECTED:
            raise ipc.IpcError(ipc.ERR_SC3_UNAVAILABLE, "SC3_UNAVAILABLE", f"SC3 {view.LINK_WORDS[link]}")
        if busy:
            raise ipc.IpcError(ipc.ERR_WRITE_IN_PROGRESS, "WRITE_IN_PROGRESS", "другая запись уже выполняется")
        return tier

    def _estimate_plan_budget_and_frames(self, plan: W.Plan, tier: str) -> int:
        nodes = _nodes_dict_int(self.state.sc3.nodes)
        addrs = {w.param.addr for w in plan.targets}
        if addrs and addrs.issubset(nodes):
            try:
                fresh = W.plan_write(plan.targets, nodes, allowed_tier=tier)
                if self._query_dict is not None:
                    est_cpu, est_ram = W.estimate_budget(fresh.writes, nodes, self._query_dict)
                    cfg = self.config.safety
                    if est_cpu > cfg.cpu_ceiling_pct or est_ram > cfg.ram_ceiling_pct:
                        raise ipc.IpcError(
                            ipc.ERR_DSP_BUDGET_EXCEEDED,
                            "DSP_BUDGET_EXCEEDED",
                            f"превышен бюджет DSP: CPU {est_cpu:.1f}% (лимит {cfg.cpu_ceiling_pct}%), "
                            f"RAM {est_ram:.1f}% (лимит {cfg.ram_ceiling_pct}%)",
                        )
                return len(fresh.writes)
            except W.WriteError as exc:
                code, err_code = _classify_write_error(exc)
                raise ipc.IpcError(code, err_code, str(exc)) from None
        return len(plan.writes)

    def _next_job_id(self) -> str:
        with self._lock:
            self._job_seq += 1
            return f"job-{self._ipc.epoch}-{self._job_seq}"

    def _queue_job(self, job: _WriteJob) -> dict[str, Any]:
        with self._lock:
            if self._active_job is not None or self._in_apply:
                raise ipc.IpcError(ipc.ERR_WRITE_IN_PROGRESS, "WRITE_IN_PROGRESS", "другая запись уже выполняется")
            self._stop.clear()
            self._stop_req = False
            self._active_job = job
        result: dict[str, Any] = {
            "job_id": job.job_id,
            "status": "queued",
            "frames": job.total,
            "what": job.what,
        }
        if job.profile_name is not None:
            result["profile"] = job.profile_name
        if job.undoes is not None:
            result["undoes"] = job.undoes
        if job.ab_slot is not None:
            result["slot"] = job.ab_slot
        self._remember_idempotency(job.idempotency_key, result)
        self._signal_wake()
        return result

    def _load_factory(self) -> PR.Profile | None:
        baseline = F.load_baseline(self._baseline_path)
        tier = "dsp_full" if self.config.safety.write_tier == "dsp_full" else "dsp_safe"
        return F.factory_profile(baseline, tier=tier)

    def _prepare_profile_job(
        self,
        name: str,
        *,
        ab_slot: str | None = None,
        idempotency_key: str | None = None,
    ) -> _WriteJob:
        tier = self._check_write_preconditions()
        try:
            prof = PR.load_profile(name, factory_profile=self._load_factory())
        except FileNotFoundError:
            raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", f"профиль не найден: {name!r}") from None
        except (OSError, ValueError, TypeError) as exc:
            raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", str(exc)) from None
        if W.TIERS.get(prof.tier, 99) > W.TIERS.get(tier, 0):
            raise ipc.IpcError(
                ipc.ERR_WRITE_DISABLED,
                "TIER_DENIED",
                f"профиль {prof.name!r} требует уровень {prof.tier}, а разрешён {tier}",
            )
        try:
            plan = W.plan_write(prof.items, allowed_tier=tier)
        except W.WriteError as exc:
            code, err_code = _classify_write_error(exc)
            raise ipc.IpcError(code, err_code, str(exc)) from None
        total = self._estimate_plan_budget_and_frames(plan, tier)
        return _WriteJob(
            job_id=self._next_job_id(),
            plan=plan,
            what=f"daemon profile {prof.name}",
            title=prof.title,
            profile_name=prof.name,
            ab_slot=ab_slot,
            total=total,
            idempotency_key=idempotency_key,
        )

    def _parse_patch_items(self, raw_items: Any) -> list[tuple[str, object]]:
        if isinstance(raw_items, Mapping):
            return [(str(k), v) for k, v in raw_items.items()]
        if isinstance(raw_items, (list, tuple)):
            out: list[tuple[str, object]] = []
            for entry in raw_items:
                if not isinstance(entry, (list, tuple)) or len(entry) != 2 or not isinstance(entry[0], str):
                    raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "элементы items должны быть парами [key, value]")
                out.append((entry[0], entry[1]))
            return out
        raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "items должен быть объектом или списком пар")

    def _enqueue_section(self, section: str) -> list[int]:
        addrs = _section_addrs(section)
        with self._lock:
            existing = set(self._section_queue)
            queued: list[int] = []
            for addr in addrs:
                pair = (section, addr)
                if pair not in existing:
                    self._section_queue.append(pair)
                    queued.append(addr)
        self._signal_wake()
        return queued

    # -- диспетчер JSON-RPC 2.0 ---------------------------------------------------------------------------

    async def _handle_rpc(self, method: str, params: dict[str, Any], _client: ipc.ClientSession) -> Any:
        if method == "session.hello":
            snap = self._snapshot_payload()
            return {
                "protocol_version": ipc.PROTOCOL_VERSION,
                "daemon_version": DAEMON_VERSION,
                "epoch": snap["epoch"],
                "seq": snap["seq"],
                "capabilities": list(CAPABILITIES),
                "state": snap["state"],
                "pipewire": snap["pipewire"],
                "config": C.to_dict(self.config),
                "active_job": snap["active_job"],
                "double_processing": snap["double_processing"],
                "profile_label": snap["profile_label"],
            }

        if method == "state.snapshot":
            return self._snapshot_payload()

        if method == "params.patch":
            idem_key, cached = self._check_idempotency(params)
            if cached is not None:
                return cached
            tier = self._check_write_preconditions()
            items = self._parse_patch_items(params.get("items"))
            if not items:
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "items не должен быть пустым")
            try:
                plan = W.plan_write(items, allowed_tier=tier)
            except W.WriteError as exc:
                code, err_code = _classify_write_error(exc)
                raise ipc.IpcError(code, err_code, str(exc)) from None
            total = self._estimate_plan_budget_and_frames(plan, tier)
            job = _WriteJob(
                job_id=self._next_job_id(),
                plan=plan,
                what="daemon params.patch",
                title="Параметры DSP",
                total=total,
                idempotency_key=idem_key,
            )
            return self._queue_job(job)

        if method == "profile.list":
            factory = self._load_factory()
            profs = PR.list_profiles(factory_profile=factory)
            voices = PR.list_profiles(kind="voice")
            return {
                "profiles": [_profile_summary(p) for p in profs],
                "voices": [_profile_summary(v) for v in voices],
                "errors": PR.list_profile_errors(),
                "voice_errors": PR.list_profile_errors(kind="voice"),
                "active": self.config.profiles.active,
                "ab_slot_b": self.config.profiles.ab_slot_b,
                "has_factory": factory is not None,
            }

        if method == "profile.duplicate":
            src = params.get("src")
            name = params.get("name")
            title = params.get("title")
            kind = str(params.get("kind", "profile"))
            if kind not in ("profile", "voice"):
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", f"неизвестный тип kind: {kind!r}")
            if not isinstance(src, str) or not src or not isinstance(name, str) or not name:
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "требуются строковые поля src и name")
            clean_title = title.strip() if isinstance(title, str) and title.strip() else None
            try:
                prof = PR.duplicate_profile(
                    src, name, clean_title, kind=kind, factory_profile=self._load_factory() if kind == "profile" else None
                )
            except (FileNotFoundError, OSError, ValueError, TypeError, W.WriteError) as exc:
                raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", str(exc)) from None
            return _profile_summary(prof)

        if method == "profile.update":
            name = params.get("name")
            kind = params.get("kind", "profile")
            title = params.get("title")
            description = params.get("description")
            notes = params.get("notes")
            if not isinstance(name, str) or not name:
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "требуется строковое имя профиля name")
            if not isinstance(kind, str) or kind not in PR.VALID_KINDS:
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", f"неизвестный тип kind: {kind!r}")
            if title is not None and not isinstance(title, str):
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "поле title должно быть строкой")
            if description is not None and not isinstance(description, str):
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "поле description должно быть строкой")
            if notes is not None and (
                not isinstance(notes, list) or not all(isinstance(n, str) for n in notes)
            ):
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "поле notes должно быть списком строк")
            try:
                prof = PR.update_profile_metadata(
                    name,
                    title=title,
                    description=description,
                    notes=notes,
                    kind=kind,
                )
            except (FileNotFoundError, OSError, ValueError, TypeError, W.WriteError) as exc:
                raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", str(exc)) from None
            return _profile_summary(prof)

        if method == "profile.rename":
            name = params.get("name")
            new_name = params.get("new_name")
            title = params.get("title")
            kind = params.get("kind", "profile")
            if not isinstance(name, str) or not name or not isinstance(new_name, str) or not new_name:
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "требуются строковые поля name и new_name")
            if not isinstance(kind, str) or kind not in PR.VALID_KINDS:
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", f"неизвестный тип kind: {kind!r}")
            if title is not None and not isinstance(title, str):
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "поле title должно быть строкой")
            try:
                prof = PR.rename_profile(name, new_name, new_title=title, kind=kind)
            except (FileNotFoundError, OSError, ValueError, TypeError, W.WriteError) as exc:
                raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", str(exc)) from None
            if kind == "profile":
                new_cfg: C.Config | None = None
                with self._lock:
                    patch: dict[str, str] = {}
                    if self._cfg.profiles.active == name:
                        patch["profiles.active"] = prof.name
                    if self._cfg.profiles.ab_slot_b == name:
                        patch["profiles.ab_slot_b"] = prof.name
                    if patch:
                        cand = C.update_config(self._cfg, patch)
                        try:
                            C.save_config(cand, self._config_path)
                        except (OSError, ValueError, TypeError) as exc:
                            log.warning(
                                "не удалось сохранить config.toml после переименования %s -> %s: %s",
                                name,
                                prof.name,
                                exc,
                            )
                        else:
                            self._cfg = cand
                            new_cfg = cand
                if new_cfg is not None:
                    self._emit("config", C.to_dict(new_cfg))
            return _profile_summary(prof)

        if method == "profile.apply":
            idem_key, cached = self._check_idempotency(params)
            if cached is not None:
                return cached
            name = params.get("name")
            if not isinstance(name, str) or not name:
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "требуется строковое имя профиля name")
            return self._queue_job(self._prepare_profile_job(name, idempotency_key=idem_key))

        if method == "profile.save":
            name = params.get("name")
            title = params.get("title")
            kind = params.get("kind", "profile")
            if not isinstance(name, str) or not isinstance(title, str):
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "требуются строковые поля name и title")
            try:
                if "items" in params and params["items"] is not None:
                    raw_items = self._parse_patch_items(params["items"])
                    prof = PR.Profile(
                        name=name,
                        title=title,
                        items=tuple(raw_items),
                        notes=tuple(params.get("notes") or ()),
                        draft=bool(params.get("draft", False)),
                        description=str(params.get("description", "")),
                        tier=str(params.get("tier", "dsp_safe")),
                        builtin=False,
                    )
                else:
                    nodes = _nodes_dict_int(self.state.sc3.nodes)
                    prof = PR.snapshot_to_profile(
                        name,
                        title,
                        nodes,
                        kind=str(kind),
                        notes=tuple(params.get("notes") or ()),
                        description=str(params.get("description", "")),
                        tier=str(params.get("tier", "dsp_safe")),
                    )
                    if not prof.items:
                        if str(kind) == "voice":
                            self._enqueue_section("voice")
                            raise ipc.IpcError(
                                ipc.ERR_INVALID_PARAM,
                                "INVALID_PARAM",
                                "голосовые узлы SC3 ещё не прочитаны; чтение секции voice поставлено в очередь — "
                                "повторите через пару секунд",
                            )
                        raise ipc.IpcError(
                            ipc.ERR_INVALID_PARAM,
                            "INVALID_PARAM",
                            "нет прочитанных узлов SC3 для сохранения профиля",
                        )
                path = PR.save_profile(prof, kind=str(kind), validate=True)
            except (OSError, ValueError, TypeError, W.WriteError) as exc:
                raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", str(exc)) from None
            return {**_profile_summary(prof), "path": str(path)}

        if method == "profile.delete":
            name = params.get("name")
            kind = str(params.get("kind", "profile"))
            if not isinstance(name, str) or not name:
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "требуется строковое имя профиля name")
            try:
                PR.delete_profile(name, kind=kind)
            except FileNotFoundError:
                raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", f"профиль не найден: {name!r}") from None
            except (OSError, ValueError) as exc:
                raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", str(exc)) from None
            return {"deleted": name}

        if method == "profile.ab_toggle":
            idem_key, cached = self._check_idempotency(params)
            if cached is not None:
                return cached
            cfg_p = self.config.profiles
            slot_a = cfg_p.active or "podcast"
            slot_b = cfg_p.ab_slot_b or "factory"
            if slot_b == "factory" and self._load_factory() is None:
                slot_b = "clean"
            target_slot = "b" if self._ab_side == "a" else "a"
            target_name = slot_b if target_slot == "b" else slot_a
            job = self._prepare_profile_job(target_name, ab_slot=target_slot, idempotency_key=idem_key)
            return self._queue_job(job)

        if method == "write.history":
            raw_limit = params.get("limit", 20)
            if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "limit должен быть целым числом")
            limit = max(1, min(100, raw_limit))
            sessions = await asyncio.to_thread(W.list_sessions, self._journal_path(), limit)
            return {"sessions": sessions}

        if method == "write.undo":
            idem_key, cached = self._check_idempotency(params)
            if cached is not None:
                return cached
            tier = self._check_write_preconditions()
            jpath = self._journal_path()
            if jpath is None:
                return {"job_id": None, "status": "noop", "message": "журнал записи не настроен"}
            prepared = W.prepare_undo(jpath)
            if prepared is None:
                return {"job_id": None, "status": "noop", "message": "возвращать нечего"}
            sid, writes = prepared
            try:
                plan = W.plan_write(writes, allowed_tier=tier)
            except W.WriteError as exc:
                code, err_code = _classify_write_error(exc)
                raise ipc.IpcError(code, err_code, str(exc)) from None
            total = self._estimate_plan_budget_and_frames(plan, tier)
            job = _WriteJob(
                job_id=self._next_job_id(),
                plan=plan,
                what=f"daemon undo {sid}",
                title="Возврат",
                undoes=sid,
                total=total,
                idempotency_key=idem_key,
            )
            return self._queue_job(job)

        if method == "write.cancel":
            want_id = params.get("job_id")
            with self._lock:
                queued_job = self._active_job
                running_job = self._running_job
                job = running_job or queued_job
                in_apply = self._in_apply
                if not in_apply and job is None:
                    return {"cancelled": False, "job_id": want_id}
                if want_id is not None and job is not None and job.job_id != want_id:
                    raise ipc.IpcError(
                        ipc.ERR_INVALID_PARAM,
                        "INVALID_PARAM",
                        f"активно другое задание ({job.job_id}), а не {want_id!r}",
                    )
                if not in_apply and running_job is None and queued_job is not None:
                    self._active_job = None
                    self._stop.clear()
                    self._stop_req = False
                    cancelled_id = queued_job.job_id
                else:
                    self._stop_req = True
                    self._stop.set()
                    cancelled_id = job.job_id if job is not None else want_id
            if not in_apply and running_job is None and queued_job is not None:
                self._finish_job(
                    queued_job, status="cancelled", done_count=0, skipped=[], error="отменено до начала записи"
                )
            self._signal_wake()
            return {"cancelled": True, "job_id": cancelled_id}

        if method == "audio.set_mute":
            muted = params.get("muted")
            if not isinstance(muted, bool):
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "muted должен быть булевым")
            pw_muted = await asyncio.to_thread(self._set_mute, muted)
            return {"pw_muted": pw_muted}

        if method == "config.get":
            return C.to_dict(self.config)

        if method == "config.update":
            patch = params.get("patch") if "patch" in params else params
            if not isinstance(patch, Mapping):
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "ожидался объект patch")
            try:
                new_cfg = C.update_config(self.config, patch)
                C.save_config(new_cfg, self._config_path)
            except (OSError, ValueError, TypeError) as exc:
                raise ipc.IpcError(ipc.ERR_INVALID_PARAM, "INVALID_PARAM", str(exc)) from None
            drop_reason = ""
            with self._lock:
                old_tier = self._cfg.safety.write_tier
                new_cfg_tier = new_cfg.safety.write_tier
                self._cfg = new_cfg
                lowered = W.TIERS.get(new_cfg_tier, 0) < W.TIERS.get(old_tier, 0)
                lowered_to_off = new_cfg_tier == "off"
                if lowered_to_off:
                    self._hotplug_apply_at = None
                    self._drift_reapply_pending = False
                    if self._in_apply or self._running_job is not None:
                        self._stop_req = True
                        self._stop.set()
                    drop_reason = WRITE_OFF
                elif lowered:
                    if (self._in_apply or self._running_job is not None) and _plan_exceeds_tier(
                        self._running_job, new_cfg_tier
                    ):
                        self._stop_req = True
                        self._stop.set()
                    if _plan_exceeds_tier(self._active_job, new_cfg_tier):
                        drop_reason = f"отменено: уровень записи понижен до {new_cfg_tier}"
            if drop_reason:
                self._drop_queued_job(drop_reason)
            await self._sync_overlay_ws()
            self._update_double_processing()
            cfg_dict = C.to_dict(new_cfg)
            self._emit("config", cfg_dict)
            self._signal_wake()
            return cfg_dict

        if method == "factory.capture":
            st = self.state.sc3
            if st.link is not Link.CONNECTED or not st.nodes:
                raise ipc.IpcError(
                    ipc.ERR_SC3_UNAVAILABLE, "SC3_UNAVAILABLE", "нет прочитанных узлов SC3 для снимка"
                )
            source = str(params.get("source", "daemon_capture"))
            try:
                path = F.save_baseline(
                    st.nodes,
                    firmware=P.V22_VERSION.hex(),
                    source=source,
                    path=self._baseline_path,
                )
            except (OSError, ValueError, TypeError) as exc:
                raise ipc.IpcError(ipc.ERR_INTERNAL, "INTERNAL", str(exc)) from None
            return {"path": str(path), "node_count": len(st.nodes), "partial": len(st.nodes) < 25}

        if method == "device.refresh":
            with self._lock:
                was_blocked = bool(self._blocked)
                self._blocked = ""
                self._blocked_link = None
                self._next_live_at = 0.0
                self._refresh_pending = True
                self._last_audio_scan = -math.inf
            self._audio_wake.set()
            self._signal_wake()
            return {"ok": True, "circuit_reset": was_blocked}

        if method == "device.read_section":
            section = params.get("section")
            if not isinstance(section, str) or not section:
                raise ipc.IpcError(ipc.ERR_BAD_PARAMS, "BAD_PARAMS", "требуется строковое имя секции section")
            return {"section": section, "queued": self._enqueue_section(section)}

        raise ipc.IpcError(ipc.ERR_METHOD_NOT_FOUND, "METHOD_NOT_FOUND", f"неизвестный метод: {method!r}")


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="sc3d", description="OpenSC3 user daemon")
    ap.add_argument("--socket", type=Path, default=None, help="путь к Unix-сокету sc3d")
    ap.add_argument("--config", type=Path, default=None, help="путь к config.toml")
    ap.add_argument("--fake", default=None, help="запуск на поддельном устройстве (имя сценария)")
    ap.add_argument("-v", "--verbose", action="store_true", help="подробный вывод журнала (DEBUG)")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.fake is not None:
        from .app.fake import FakeCore
        core: Core = FakeCore(args.fake)
    else:
        core = RealCore()
    daemon = Daemon(core=core, socket_path=args.socket, config_path=args.config)

    async def _run() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, daemon.request_shutdown)
        await daemon.serve_forever()

    try:
        asyncio.run(_run())
    except (OSError, ValueError) as exc:
        print(f"✗ sc3d: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
