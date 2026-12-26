"""SC3 в PipeWire: узлы входа и выхода, mute входа, пиковые уровни. SC3 по ACP здесь не опрашивается вовсе.

Узлы ищутся по `pw-dump` (JSON): устройство ALSA с `device.vendor.id`/`device.product.id` = 3142:0c33 (серийник
20190808 общий для устройств MVsilicon — по нему нельзя), запасной признак — `alsa.components` = USB3142:0c33.

⚠ `set_mute` на узле входа SC3 — не чисто программный mute: у маршрута analog-input-mic есть аппаратный
выключатель (ALSA «Mic Capture Switch», Feature Unit 5), и WirePlumber ставит mute через него — это стандартный
запрос USB Audio Class к SC3 (не ACP). Вызывается только из окна (tests/test_safety.py), CLI его не зовёт.

Уровни — `LevelMeter`: два процесса `pw-record` в режиме пиков (`resample.peaks`, как индикаторы pavucontrol через
pipewire-pulse): 25 значений в секунду, звук никуда не пишется, ссылки пассивные — спящий узел не будят, формат
и частоту устройства не меняют, на другое устройство не переезжают (`node.dont-fallback`, `node.dont-reconnect`).
"""
from __future__ import annotations

import json
import logging
import math
import os
import struct
import subprocess
import threading
import time
from dataclasses import dataclass

log = logging.getLogger(__name__)

VID, PID = 0x3142, 0x0C33
ALSA_COMPONENTS = "USB3142:0c33"
TIMEOUT = 3.0


class PipeWireError(Exception):
    pass


@dataclass(frozen=True)
class Sc3Nodes:
    """Узлы SC3 в PipeWire. Вход («в ПК») — Audio/Source, выход («из ПК», наушники) — Audio/Sink."""
    source_id: int | None
    source_name: str | None   # node.name — по нему цепляется LevelMeter (переживает переподключение)
    sink_id: int | None
    sink_name: str | None


def _hex(v) -> int | None:
    try:
        return int(str(v), 16)
    except ValueError:
        return None


def _is_node_id(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def parse_dump(objects: list) -> Sc3Nodes | None:
    """Разбор вывода `pw-dump`. Несколько узлов одного класса (профиль pro-audio) — берётся первый по id."""
    devices = set()
    for o in objects:
        if not isinstance(o, dict):
            continue
        p = (o.get("info") or {}).get("props") or {}
        if not isinstance(p, dict):
            continue
        dev_id = o.get("id")
        if (o.get("type") == "PipeWire:Interface:Device" and _is_node_id(dev_id)
                and (_hex(p.get("device.vendor.id")), _hex(p.get("device.product.id"))) == (VID, PID)):
            devices.add(dev_id)
    nodes = [
        o for o in objects
        if isinstance(o, dict) and o.get("type") == "PipeWire:Interface:Node" and _is_node_id(o.get("id"))
    ]
    found: dict[str, tuple[int, str | None]] = {}
    for o in sorted(nodes, key=lambda o: o["id"]):
        p = (o.get("info") or {}).get("props") or {}
        if not isinstance(p, dict):
            continue
        cls = p.get("media.class")
        if cls not in ("Audio/Source", "Audio/Sink") or cls in found:
            continue
        if p.get("device.id") in devices or p.get("alsa.components") == ALSA_COMPONENTS:
            found[cls] = (o["id"], p.get("node.name"))
    if not found:
        return None
    src, snk = found.get("Audio/Source", (None, None)), found.get("Audio/Sink", (None, None))
    return Sc3Nodes(source_id=src[0], source_name=src[1], sink_id=snk[0], sink_name=snk[1])


def _dump_objects(run=subprocess.run) -> list | None:
    try:
        r = run(["pw-dump"], capture_output=True, text=True, timeout=TIMEOUT, check=False)
        if r.returncode != 0:
            return None
        objects = json.loads(r.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return objects if isinstance(objects, list) else None


def _has_node_name(objects: list, name: str) -> bool:
    if not isinstance(name, str) or not name or "\x00" in name or "\n" in name:
        return False
    for o in objects:
        if not isinstance(o, dict) or o.get("type") != "PipeWire:Interface:Node":
            continue
        p = (o.get("info") or {}).get("props") or {}
        if isinstance(p, dict) and p.get("node.name") == name:
            return True
    return False


def scan_audio(filter_node: str = "", run=subprocess.run) -> tuple[Sc3Nodes | None, bool]:
    """Один вызов `pw-dump` → `(узлы SC3, найден ли узел filter_node)`."""
    objects = _dump_objects(run)
    if objects is None:
        return None, False
    nodes = parse_dump(objects)
    present = _has_node_name(objects, filter_node) if filter_node else False
    return nodes, present


def find_node_by_name(name: str, run=subprocess.run) -> bool:
    """Есть ли в графе PipeWire узел с указанным `node.name` (по `pw-dump`)."""
    if not isinstance(name, str) or not name or "\x00" in name or "\n" in name:
        return False
    objects = _dump_objects(run)
    return _has_node_name(objects, name) if objects is not None else False


def find_sc3(run=subprocess.run) -> Sc3Nodes | None:
    """Узлы SC3 или None (нет SC3, нет PipeWire). ~60 мс — для событий, не для частого опроса."""
    objects = _dump_objects(run)
    return parse_dump(objects) if objects is not None else None


def _node(node_id) -> str:
    """Только числовой id: «@DEFAULT_AUDIO_SOURCE@» и имена сюда не пролезут — mute не уйдёт не туда."""
    if isinstance(node_id, bool) or not isinstance(node_id, int) or node_id <= 0:
        raise PipeWireError(f"нужен числовой id узла, а не {node_id!r}")
    return str(node_id)


def get_mute(node_id, run=subprocess.run) -> bool | None:
    """mute узла по `wpctl get-volume` («Volume: 1.00 [MUTED]»); None — не узнать."""
    try:
        r = run(["wpctl", "get-volume", _node(node_id)], capture_output=True, text=True, timeout=TIMEOUT,
                check=False)
    except (OSError, subprocess.SubprocessError, PipeWireError):
        return None
    if r.returncode != 0 or not r.stdout.startswith("Volume:"):
        return None
    return "[MUTED]" in r.stdout


def set_mute(node_id, muted: bool, run=subprocess.run) -> None:
    """mute узла через `wpctl set-mute`. Только из окна; ошибка — PipeWireError."""
    try:
        r = run(["wpctl", "set-mute", _node(node_id), "1" if muted else "0"], capture_output=True, text=True,
                timeout=TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise PipeWireError(f"wpctl set-mute: {e}") from None
    if r.returncode != 0:
        raise PipeWireError(f"wpctl set-mute {node_id}: {(r.stderr or r.stdout).strip() or r.returncode}")


# -- уровни ------------------------------------------------------------------------------------------------------

RATE = 25          # значений в секунду (как у pavucontrol); ≤ 30 Гц
FLOOR_DB = -100.0  # цифровая тишина и всё, что тише
STALE = 0.5        # нет свежих данных дольше — уровень неизвестен (None)
RETRY = (2.0, 30.0)  # перезапуск потока после выхода pw-record: от 2 с, удваиваясь до 30 с
FRAME = struct.Struct("<ff")  # f32 LE, два канала


def to_db(peak: float) -> float:
    return FLOOR_DB if peak <= 0 else max(FLOOR_DB, 20 * math.log10(peak))


def record_cmd(target: str, sink: bool, latency: str = "1024/48000") -> list[str]:
    """Команда пикового потока. `stdbuf -o0`: pw-record пишет через stdio, иначе 8 байт кадра копились бы
    в буфере 4 КиБ (~20 с). `node.latency` = обычный квант графа — поток не меняет квант устройства."""
    if not isinstance(target, str) or not target or "\x00" in target or "\n" in target or target.startswith("-"):
        raise PipeWireError(f"некорректный target PipeWire: {target!r}")
    props = {
        "node.name": "opensc3-meter-" + ("out" if sink else "in"),
        "node.description": "OpenSC3: индикатор " + ("из ПК" if sink else "в ПК"),
        "resample.peaks": "true",       # ресемплер отдаёт пик |x| за период, а не звук
        "stream.monitor": "true",       # быстрый конвертер; в задержке соседей не учитывается
        "node.passive": "true",         # не будит спящий узел и не держит его
        "node.dont-fallback": "true",   # нет SC3 — не цепляться к устройству по умолчанию
        "node.dont-reconnect": "true",  # SC3 пропал — не переезжать, а выйти
        "node.latency": latency,
    }
    if sink:
        props["stream.capture.sink"] = "true"  # монитор выхода SC3
    spa = " ".join(f"{k} = {v if v == 'true' else json.dumps(v, ensure_ascii=False)}" for k, v in props.items())
    return ["stdbuf", "-o0", "pw-record", "--target", target, "--rate", str(RATE), "--channels", "2",
            "--format", "f32", "--raw", "-P", "{ " + spa + " }", "-"]


def _close_stream(stream) -> None:
    if stream is not None:
        try:
            stream.close()
        except (OSError, ValueError):
            pass


class _Stream:
    """Один пиковый поток в своём потоке Python: читает канал постоянно (pw-record не встанет на полном канале),
    при выходе процесса перезапускает его с паузой."""

    def __init__(self, cmd: list[str], spawn, clock):
        self.cmd, self.spawn, self.clock = cmd, spawn, clock
        self.lock = threading.Lock()
        self.stop_ev = threading.Event()
        self.proc = None
        self.peak: float | None = None   # максимум с прошлого peaks()
        self.last: float | None = None   # последнее значение
        self.at: float | None = None     # когда пришло
        self.thread = threading.Thread(target=self._run, name="sc3-meter", daemon=True)

    def _run(self) -> None:
        delay = RETRY[0]
        spawn_failed = False
        while not self.stop_ev.is_set():
            got = False
            p = None
            try:
                p = self.spawn(self.cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, close_fds=True)
                spawn_failed = False
            except OSError as exc:
                p = None
                if not spawn_failed:
                    log.warning("PipeWire индикатор: не удалось запустить pw-record: %s", exc)
                    spawn_failed = True
            with self.lock:
                self.proc = p
                stopping = self.stop_ev.is_set()
            if p is not None and stopping:
                self._reap(close_stdout=True)
                _close_stream(getattr(p, "stdout", None))
                break
            if p is not None:
                try:
                    buf = b""
                    fd = p.stdout.fileno() if p.stdout is not None else None
                    while fd is not None and not self.stop_ev.is_set():
                        try:
                            chunk = os.read(fd, 4096)
                        except (OSError, ValueError):
                            chunk = b""
                        if not chunk:
                            break  # pw-record вышел: SC3 пропал, PipeWire перезапущен, нас остановили
                        buf += chunk
                        n = len(buf) // FRAME.size
                        if n:
                            v = max(max(abs(a), abs(b)) for a, b in FRAME.iter_unpack(buf[: n * FRAME.size]))
                            buf = buf[n * FRAME.size:]
                            if math.isfinite(v):
                                got = True
                                with self.lock:
                                    self.peak = v if self.peak is None else max(self.peak, v)
                                    self.last, self.at = v, self.clock()
                finally:
                    self._reap(close_stdout=True)
                    _close_stream(getattr(p, "stdout", None))
            delay = RETRY[0] if got else min(delay * 2, RETRY[1])
            self.stop_ev.wait(delay)

    def _reap(self, *, close_stdout: bool = False) -> None:
        with self.lock:
            p, self.proc = self.proc, None
        if p is None:
            return
        try:
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=2)
        except (OSError, subprocess.SubprocessError):
            try:
                p.kill()
                p.wait(timeout=1)
            except (OSError, subprocess.SubprocessError):
                pass
        if close_stdout and p.stdout:
            try:
                p.stdout.close()
            except OSError:
                pass

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_ev.set()
        with self.lock:
            p = self.proc
        if p is not None:
            try:
                p.terminate()  # read() в потоке получит EOF
            except OSError:
                pass
        self.thread.join(timeout=3)
        self._reap(close_stdout=not self.thread.is_alive())

    def take(self) -> float | None:
        with self.lock:
            if self.at is None or self.clock() - self.at > STALE:
                self.peak = None
                return None
            v = self.peak if self.peak is not None else self.last
            self.peak = None
        return to_db(v)


class LevelMeter:
    """Пиковые уровни SC3: (в ПК, из ПК) в dBFS, не чаще 25 раз в секунду, без блокировок.

    None — свежих данных нет: SC3 нет, узел спит (в выход SC3 ничего не играет — пассивный поток его не будит),
    поток ещё поднимается. Тишина — FLOOR_DB. Узлы ищутся при start(), если не даны; SC3 переподключили —
    поток сам поднимется заново (по node.name), но если узлы сменили имена — stop() и start().
    """

    def __init__(self, nodes: Sc3Nodes | None = None, *, spawn=subprocess.Popen, clock=time.monotonic,
                 find=find_sc3):
        self._explicit_nodes = nodes
        self.nodes, self.spawn, self.clock, self.find = nodes, spawn, clock, find
        self._streams: dict[str, _Stream] = {}

    def start(self) -> None:
        if self._streams:
            return
        nodes = self.nodes or self.find()
        if nodes is None:
            return  # SC3 нет — peaks() отдаёт (None, None); позже start() ещё раз
        self.nodes = nodes
        for key, name, sink in (("in", nodes.source_name, False), ("out", nodes.sink_name, True)):
            if name:
                s = _Stream(record_cmd(name, sink), self.spawn, self.clock)
                self._streams[key] = s
                s.start()

    def stop(self) -> None:
        streams, self._streams = self._streams, {}
        for s in streams.values():
            s.stop()
        self.nodes = self._explicit_nodes

    @property
    def running(self) -> bool:
        return bool(self._streams)

    def peaks(self) -> tuple[float | None, float | None]:
        """(в ПК, из ПК): максимум с прошлого вызова или последнее значение, dBFS; None — нет свежих данных."""
        return tuple(self._streams[k].take() if k in self._streams else None for k in ("in", "out"))


# -- RTA-анализатор спектра и тест голоса (только PipeWire, без записи на диск) -------------------------------

RTA_RATE = 48000
RTA_FPS = 15
_RTA_SAMPLE = struct.Struct("<f")

VOICE_CHECK_RATE = 48000
VOICE_CHECK_MAX_SEC = 5.0
VOICE_CHECK_MAX_BYTES = int(VOICE_CHECK_RATE * 2 * VOICE_CHECK_MAX_SEC)
_VOICE_PLAY_CHUNK = 9600  # 0.1 с моно s16le @ 48 кГц


def _check_target(target: str) -> str:
    if not isinstance(target, str) or not target or "\x00" in target or "\n" in target or target.startswith("-"):
        raise PipeWireError(f"некорректный target PipeWire: {target!r}")
    return target


def _spa_props(props: dict[str, str]) -> str:
    return "{ " + " ".join(f"{k} = {v if v == 'true' else json.dumps(v, ensure_ascii=False)}" for k, v in props.items()) + " }"


def spectrum_cmd(target: str, latency: str = "1024/48000") -> list[str]:
    """Команда пассивного моно-потока f32 для RTA-анализатора спектра (вывод только в stdout `-`)."""
    target = _check_target(target)
    props = {
        "node.name": "opensc3-rta",
        "node.description": "OpenSC3: анализатор спектра",
        "stream.monitor": "true",
        "node.passive": "true",
        "node.dont-fallback": "true",
        "node.dont-reconnect": "true",
        "node.latency": latency,
    }
    return ["stdbuf", "-o0", "pw-record", "--target", target, "--rate", str(RTA_RATE), "--channels", "1",
            "--format", "f32", "--raw", "-P", _spa_props(props), "-"]


def voice_record_cmd(target: str, latency: str = "1024/48000") -> list[str]:
    """Команда короткой записи голоса s16le в память (вывод только в stdout `-`, без файлов на диске)."""
    target = _check_target(target)
    props = {
        "node.name": "opensc3-voicecheck-rec",
        "node.description": "OpenSC3: тест голоса (запись)",
        "node.dont-fallback": "true",
        "node.dont-reconnect": "true",
        "node.latency": latency,
    }
    return ["stdbuf", "-o0", "pw-record", "--target", target, "--rate", str(VOICE_CHECK_RATE), "--channels", "1",
            "--format", "s16", "--raw", "-P", _spa_props(props), "-"]


def voice_play_cmd(target: str | None = None, latency: str = "1024/48000") -> list[str]:
    """Команда воспроизведения записанной в RAM пробы голоса (чтение только из stdin `-`)."""
    if target is not None:
        target = _check_target(target)
    props = {
        "node.name": "opensc3-voicecheck-play",
        "node.description": "OpenSC3: тест голоса (воспроизведение)",
        "node.dont-reconnect": "true",
        "node.latency": latency,
    }
    if target is not None:
        props["node.dont-fallback"] = "true"
    cmd = ["pw-play"]
    if target is not None:
        cmd += ["--target", target]
    cmd += ["--rate", str(VOICE_CHECK_RATE), "--channels", "1", "--format", "s16",
            "--raw", "-P", _spa_props(props), "-"]
    return cmd


def _reap_proc(proc, *, close_stdout: bool = False, close_stdin: bool = False) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=2)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
            proc.wait(timeout=1)
        except (OSError, subprocess.SubprocessError):
            pass
    if close_stdout and getattr(proc, "stdout", None):
        try:
            proc.stdout.close()
        except OSError:
            pass
    if close_stdin and getattr(proc, "stdin", None):
        try:
            proc.stdin.close()
        except OSError:
            pass


class SpectrumAnalyzer:
    """Живой RTA-анализатор спектра (`num_bins` полос в `0..1`) из пассивного потока `pw-record`."""

    def __init__(
        self,
        target: str,
        *,
        spawn=subprocess.Popen,
        clock=time.monotonic,
        num_bins: int = 32,
    ) -> None:
        from . import spectrum as SP

        self._sp = SP
        self.target = _check_target(target)
        self.spawn = spawn
        self.clock = clock
        self.num_bins = int(num_bins)
        self.cmd = spectrum_cmd(self.target)
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._proc = None
        self._thread: threading.Thread | None = None
        self._bins: list[float] | None = None
        self._at: float | None = None

    @property
    def running(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive() and not self._stop_ev.is_set()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_ev.clear()
        t = threading.Thread(target=self._run, name="sc3-rta", daemon=True)
        self._thread = t
        t.start()

    def stop(self) -> None:
        self._stop_ev.set()
        with self._lock:
            p = self._proc
        if p is not None:
            try:
                p.terminate()
            except OSError:
                pass
        t, self._thread = self._thread, None
        if t is not None:
            t.join(timeout=3)
        self._reap(close_stdout=t is None or not t.is_alive())
        with self._lock:
            self._bins = None
            self._at = None

    def bins(self) -> list[float] | None:
        with self._lock:
            if self._bins is None or self._at is None or self.clock() - self._at > STALE:
                return None
            return list(self._bins)

    def _reap(self, *, close_stdout: bool = False) -> None:
        with self._lock:
            p, self._proc = self._proc, None
        _reap_proc(p, close_stdout=close_stdout)

    def _run(self) -> None:
        sp = self._sp
        delay = RETRY[0]
        min_period = 1.0 / RTA_FPS
        spawn_failed = False
        while not self._stop_ev.is_set():
            got = False
            p = None
            try:
                p = self.spawn(self.cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, close_fds=True)
                spawn_failed = False
            except OSError as exc:
                p = None
                if not spawn_failed:
                    log.warning("PipeWire спектр: не удалось запустить pw-record: %s", exc)
                    spawn_failed = True
            with self._lock:
                self._proc = p
                stopping = self._stop_ev.is_set()
            if p is not None and stopping:
                self._reap(close_stdout=True)
                _close_stream(getattr(p, "stdout", None))
                break
            if p is not None:
                try:
                    raw_buf = b""
                    ring: list[float] = []
                    prev: list[float] | None = None
                    last_calc = -math.inf
                    fd = p.stdout.fileno() if p.stdout is not None else None
                    while fd is not None and not self._stop_ev.is_set():
                        try:
                            chunk = os.read(fd, 8192)
                        except (OSError, ValueError):
                            chunk = b""
                        if not chunk:
                            break
                        raw_buf += chunk
                        n = len(raw_buf) // _RTA_SAMPLE.size
                        if n:
                            ring.extend(v for (v,) in _RTA_SAMPLE.iter_unpack(raw_buf[: n * _RTA_SAMPLE.size]))
                            raw_buf = raw_buf[n * _RTA_SAMPLE.size:]
                            if len(ring) > sp.FFT_SIZE:
                                del ring[: len(ring) - sp.FFT_SIZE]
                            now = self.clock()
                            if len(ring) >= sp.FFT_SIZE and now - last_calc >= min_period:
                                last_calc = now
                                raw_bins = sp.compute_spectrum(ring, sample_rate=RTA_RATE, num_bins=self.num_bins)
                                smoothed = sp.smooth_bins(prev, raw_bins)
                                prev = smoothed
                                got = True
                                with self._lock:
                                    self._bins = smoothed
                                    self._at = now
                finally:
                    self._reap(close_stdout=True)
                    _close_stream(getattr(p, "stdout", None))
            delay = RETRY[0] if got else min(delay * 2, RETRY[1])
            self._stop_ev.wait(delay)


class VoiceCheck:
    """Короткая запись (по умолчанию до 5 с) и повтор голоса в RAM без создания файлов."""

    def __init__(
        self,
        source: str,
        sink: str | None = None,
        *,
        max_seconds: float = VOICE_CHECK_MAX_SEC,
        spawn=subprocess.Popen,
        clock=time.monotonic,
    ) -> None:
        self.source = _check_target(source)
        self.sink = _check_target(sink) if sink is not None else None
        self.max_seconds = max(0.5, float(max_seconds))
        self.max_bytes = int(VOICE_CHECK_RATE * 2 * self.max_seconds)
        self.spawn = spawn
        self.clock = clock
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._proc = None
        self._thread: threading.Thread | None = None
        self._clip = b""
        self._state = "idle"
        self._progress = 0.0
        self._error = ""

    def status(self) -> tuple[str, float, bool, str]:
        with self._lock:
            return (self._state, self._progress, bool(self._clip), self._error)

    def start_record(self) -> None:
        self.stop()
        with self._lock:
            self._clip = b""
            self._state = "recording"
            self._progress = 0.0
            self._error = ""
        self._stop_ev.clear()
        t = threading.Thread(target=self._run_record, name="sc3-voicecheck-rec", daemon=True)
        self._thread = t
        t.start()

    def start_play(self) -> None:
        self.stop()
        with self._lock:
            if not self._clip:
                self._error = "нет записанной пробы"
                self._state = "idle"
                self._progress = 0.0
                return
            clip = self._clip
            self._state = "playing"
            self._progress = 0.0
            self._error = ""
        self._stop_ev.clear()
        t = threading.Thread(target=self._run_play, args=(clip,), name="sc3-voicecheck-play", daemon=True)
        self._thread = t
        t.start()

    def stop(self) -> None:
        self._stop_ev.set()
        with self._lock:
            p = self._proc
        if p is not None:
            try:
                p.terminate()
            except OSError:
                pass
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=3)
        alive = t is not None and t is not threading.current_thread() and t.is_alive()
        with self._lock:
            p2, self._proc = self._proc, None
            self._state = "idle"
            self._progress = 0.0
        _reap_proc(p2, close_stdout=not alive, close_stdin=not alive)

    def _run_record(self) -> None:
        buf = bytearray()
        err = ""
        p = None
        try:
            cmd = voice_record_cmd(self.source)
            p = self.spawn(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, close_fds=True)
        except OSError as exc:
            err = f"pw-record: {exc}"
        with self._lock:
            self._proc = p
            stopping = self._stop_ev.is_set()
        if p is not None and not stopping:
            try:
                fd = p.stdout.fileno() if p.stdout is not None else None
                while fd is not None and not self._stop_ev.is_set() and len(buf) < self.max_bytes:
                    need = min(8192, self.max_bytes - len(buf))
                    try:
                        chunk = os.read(fd, need)
                    except (OSError, ValueError) as exc:
                        err = f"ошибка чтения аудио: {exc}"
                        break
                    if not chunk:
                        break
                    buf.extend(chunk)
                    with self._lock:
                        self._progress = min(1.0, len(buf) / self.max_bytes)
            finally:
                with self._lock:
                    proc, self._proc = self._proc, None
                _reap_proc(proc, close_stdout=True)
                _close_stream(getattr(p, "stdout", None))
        elif p is not None:
            with self._lock:
                proc, self._proc = self._proc, None
            _reap_proc(proc, close_stdout=True)
            _close_stream(getattr(p, "stdout", None))
        with self._lock:
            if buf:
                self._clip = bytes(buf)
            elif not err and not self._stop_ev.is_set():
                err = "не удалось записать звук с микрофона"
            self._error = err
            self._state = "idle"
            self._progress = 0.0

    def _run_play(self, clip: bytes) -> None:
        err = ""
        p = None
        try:
            cmd = voice_play_cmd(self.sink)
            p = self.spawn(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, close_fds=True)
        except OSError as exc:
            err = f"pw-play: {exc}"
        with self._lock:
            self._proc = p
            stopping = self._stop_ev.is_set()
        if p is not None and not stopping:
            try:
                total = len(clip)
                pos = 0
                stdin = p.stdin
                while stdin is not None and pos < total and not self._stop_ev.is_set():
                    end = min(total, pos + _VOICE_PLAY_CHUNK)
                    try:
                        stdin.write(clip[pos:end])
                        stdin.flush()
                    except (OSError, ValueError, BrokenPipeError) as exc:
                        if not self._stop_ev.is_set():
                            err = f"ошибка воспроизведения: {exc}"
                        break
                    pos = end
                    with self._lock:
                        self._progress = min(1.0, pos / total)
                if stdin is not None:
                    _close_stream(stdin)
                if not err and not self._stop_ev.is_set():
                    deadline = self.clock() + len(clip) / (VOICE_CHECK_RATE * 4) + 2.5
                    while not self._stop_ev.is_set() and p.poll() is None and self.clock() < deadline:
                        self._stop_ev.wait(0.05)
            finally:
                with self._lock:
                    proc, self._proc = self._proc, None
                _reap_proc(proc, close_stdin=True)
                _close_stream(getattr(p, "stdin", None))
        elif p is not None:
            with self._lock:
                proc, self._proc = self._proc, None
            _reap_proc(proc, close_stdin=True)
            _close_stream(getattr(p, "stdin", None))
        with self._lock:
            self._error = err
            self._state = "idle"
            self._progress = 0.0
