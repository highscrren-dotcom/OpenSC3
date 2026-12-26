"""Идёт ли эфир или запись в OBS — для правила «Эфир» (CLAUDE.md, правило 3). Только два запроса на чтение.

obs-websocket v5 на 127.0.0.1; порт и пароль — из настроек самой OBS (как ~/dev/stream-style/tools/obsws.py),
в репо их нет. Спрашиваем ровно `GetStreamStatus` и `GetRecordStatus` (tests/test_safety.py следит), без подписки
на события. OBS не запущена → OFF; запущена, но ответа нет (сервер выключен, пароль не тот, таймаут) → UNKNOWN —
и с SC3 тогда обращаемся как в эфире. Библиотека `websockets` (python-websockets) импортируется внутри функции:
ядро без неё импортируется, а `live_status()` честно вернёт UNKNOWN.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import math
import os
import re
import time
from pathlib import Path
from typing import Self

from .model import Live

_CONFIG_REL = Path("obs-studio/plugin_config/obs-websocket/config.json")
CONFIG = Path.home() / ".config" / _CONFIG_REL
MAX_CONFIG_BYTES = 65536
HOST = "127.0.0.1"
REQUESTS = ("GetStreamStatus", "GetRecordStatus")  # больше ничего OBS не шлём
PROC = Path("/proc")


class ObsError(Exception):
    pass


def config_paths() -> list[Path]:
    """Пути к config.json obs-websocket (XDG, ~/.config, Flatpak), без дубликатов."""
    raw: list[Path] = []
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg and os.path.isabs(xdg):
        raw.append(Path(xdg) / _CONFIG_REL)
    raw.append(Path.home() / ".config" / _CONFIG_REL)
    raw.append(Path.home() / ".var/app/com.obsproject.Studio/config" / _CONFIG_REL)
    out: list[Path] = []
    seen: set[Path] = set()
    for p in raw:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _load_config() -> tuple[str, str, bool]:
    """Читает первый подходящий (не symlink, включённый) config.json → (url, password, auth_required)."""
    disabled = False
    for p in config_paths():
        try:
            if p.is_symlink():
                continue
            if not p.is_file():
                continue
            if p.stat().st_size > MAX_CONFIG_BYTES:
                raise ObsError("config.json OBS слишком большой")
            c = json.loads(p.read_text(encoding="utf-8"))
        except ObsError:
            raise
        except (OSError, ValueError) as e:
            raise ObsError(f"не прочитать config.json OBS: {e}") from None
        if not isinstance(c, dict):
            raise ObsError("некорректный config.json OBS")
        if not c.get("server_enabled", True):
            disabled = True
            continue
        raw_port = c.get("server_port", 4455)
        if isinstance(raw_port, bool):
            raise ObsError("некорректный порт OBS")
        try:
            port = int(raw_port)
        except (TypeError, ValueError):
            raise ObsError("некорректный порт OBS") from None
        if not 1 <= port <= 65535:
            raise ObsError(f"порт OBS вне диапазона: {port}")
        raw_auth = c.get("auth_required", True)
        auth_required = True if not isinstance(raw_auth, bool) else raw_auth
        password = str(c.get("server_password", "")) if auth_required else ""
        return f"ws://{HOST}:{port}", password, auth_required
    if disabled:
        raise ObsError("obs-websocket выключен")
    raise ObsError("config.json OBS не найден")


def obs_running(proc: Path = PROC) -> bool:
    """Есть ли процесс `obs` (comm; так же называется и во flatpak)."""
    try:
        entries = list(proc.iterdir())
    except OSError:
        return True  # не знаем — считаем, что запущена: дальше это даст UNKNOWN, а не OFF
    for d in entries:
        if not d.name.isdigit():
            continue
        try:
            if (d / "comm").read_text().strip() == "obs":
                return True
        except OSError:
            continue
    return False


def _auth(password: str, salt: str, challenge: str) -> str:
    secret = base64.b64encode(hashlib.sha256((password + salt).encode()).digest()).decode()
    return base64.b64encode(hashlib.sha256((secret + challenge).encode()).digest()).decode()


def _recv_msg(ws, left) -> dict:
    msg = json.loads(ws.recv(timeout=left()))
    if not isinstance(msg, dict) or not isinstance(msg.get("d"), dict):
        raise ObsError(f"непонятное сообщение: {str(msg)[:80]}")
    return msg


def _handshake(ws, password: str, auth_required: bool, left) -> None:
    hello = _recv_msg(ws, left)
    if hello.get("op") != 0:
        raise ObsError("нет Hello")
    ident: dict = {"rpcVersion": 1, "eventSubscriptions": 0}
    a = hello["d"].get("authentication")
    if auth_required and not a:
        raise ObsError("требуется аутентификация, но сервер не прислал challenge")
    if a:
        ident["authentication"] = _auth(password, a["salt"], a["challenge"])
    ws.send(json.dumps({"op": 1, "d": ident}))
    if _recv_msg(ws, left).get("op") != 2:
        raise ObsError("не пустили (пароль?)")


def _query(ws, left, prefix: str = "") -> dict[str, dict]:
    expected_ids: dict[str, str] = {}
    for i, rtype in enumerate(REQUESTS):
        rid = f"{prefix}{i}"
        expected_ids[rtype] = rid
        ws.send(json.dumps({"op": 6, "d": {"requestType": rtype, "requestId": rid, "requestData": {}}}))
    out: dict[str, dict] = {}
    while len(out) < len(REQUESTS):
        msg = _recv_msg(ws, left)
        d = msg["d"]
        rtype = d.get("requestType")
        if msg.get("op") != 7 or rtype not in REQUESTS:
            continue  # события не заказывали; чужое — пропускаем
        if d.get("requestId") != expected_ids.get(rtype):
            raise ObsError(f"{rtype}: неверный requestId")
        status = d.get("requestStatus")
        if not isinstance(status, dict) or not status.get("result"):
            raise ObsError(f"{rtype}: {status}")
        data = d.get("responseData")
        if not isinstance(data, dict):
            raise ObsError(f"{rtype}: responseData не словарь")
        out[rtype] = data
    return out


def _ask(url: str, password: str, timeout: float, auth_required: bool = True) -> dict[str, dict]:
    """Одно соединение: Hello → Identify (без событий) → два запроса. Ответы по requestType."""
    from websockets.sync.client import connect
    from websockets.typing import Subprotocol

    deadline = time.monotonic() + timeout

    def left() -> float:
        r = deadline - time.monotonic()
        if r <= 0:
            raise TimeoutError("OBS не ответила вовремя")
        return r

    with connect(url, subprotocols=[Subprotocol("obswebsocket.json")], open_timeout=timeout, close_timeout=0.2,
                 proxy=None, compression=None, max_size=2**20) as ws:
        _handshake(ws, password, auth_required, left)
        return _query(ws, left)


def interpret(answers: dict[str, dict], now: float) -> tuple[Live, float | None]:
    """Ответы → (ON/OFF, time.time() начала). Пауза или переподключение — всё ещё ON.
    Начало — самого раннего из идущих. Отсутствующий или битый ответ — ObsError (fail-closed)."""
    if not isinstance(answers, dict):
        raise ObsError("ответы OBS не словарь")
    active = []
    for t in REQUESTS:
        r = answers.get(t)
        if not isinstance(r, dict) or not isinstance(r.get("outputActive"), bool):
            raise ObsError(f"{t}: отсутствует булево outputActive")
        if r.get("outputActive") is True or r.get("outputReconnecting") is True or r.get("outputPaused") is True:
            active.append(r)
    if not active:
        return Live.OFF, None
    durations = [
        d for r in active
        if isinstance((d := r.get("outputDuration")), (int, float))
        and not isinstance(d, bool) and math.isfinite(d) and d >= 0
    ]
    return Live.ON, (now - max(durations) / 1000 if durations else None)


def _sanitize_error(exc: BaseException, secret: str = "") -> str:
    text = str(exc).strip() or type(exc).__name__
    if secret:
        text = text.replace(secret, "***")
    text = re.sub(
        r'((?:server_password|password|authentication)\s*["\']?\s*[:=]\s*["\']?)([^"\'\s,}]+)',
        r"\1***",
        text,
        flags=re.IGNORECASE,
    )
    return " ".join(text.split())[:160]


class ObsSession:
    """Долгоживущая read-only сессия obs-websocket (на время многокадровой записи): один сокет,
    но каждый `status()` шлёт свежие запросы. При обрыве сокета — один повтор в рамках бюджета timeout;
    при любой другой ошибке — закрывает сокет и возвращает UNKNOWN."""

    def __init__(self, timeout: float = 1.0):
        self.timeout = timeout
        self._cm = None
        self._ws = None
        self._seq = 0
        self._secret = ""
        self.last_error = ""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        cm, self._cm = self._cm, None
        ws, self._ws = self._ws, None
        self._secret = ""
        if cm is not None:
            with contextlib.suppress(Exception):
                cm.__exit__(None, None, None)
        elif ws is not None:
            with contextlib.suppress(Exception):
                ws.close()

    def _connect(self, left) -> None:
        from websockets.sync.client import connect
        from websockets.typing import Subprotocol

        url, password, auth_required = _load_config()
        self._secret = password
        cm = connect(url, subprotocols=[Subprotocol("obswebsocket.json")], open_timeout=left(), close_timeout=0.2,
                     proxy=None, compression=None, max_size=2**20)
        ws = cm.__enter__()
        try:
            _handshake(ws, password, auth_required, left)
        except BaseException:
            with contextlib.suppress(Exception):
                cm.__exit__(None, None, None)
            raise
        self._cm = cm
        self._ws = ws

    def status(self) -> tuple[Live, float | None]:
        if not obs_running():
            self.close()
            self.last_error = ""
            return Live.OFF, None
        deadline = time.monotonic() + self.timeout

        def left() -> float:
            r = deadline - time.monotonic()
            if r <= 0:
                raise TimeoutError("OBS не ответила вовремя")
            return r

        reused = self._ws is not None
        for attempt in range(2):
            try:
                if self._ws is None:
                    self._connect(left)
                self._seq += 1
                answers = _query(self._ws, left, prefix=f"{self._seq}-")
                live, since = interpret(answers, time.time())
                self.last_error = ""
                return live, since
            except Exception as exc:  # noqa: BLE001 — fail-closed: любая ошибка значит UNKNOWN
                secret = self._secret
                can_retry = (
                    reused
                    and attempt == 0
                    and not isinstance(exc, (ObsError, TimeoutError))
                    and deadline - time.monotonic() > 0
                )
                self.close()
                if can_retry:
                    reused = False
                    continue
                self.last_error = _sanitize_error(exc, secret)
                return Live.UNKNOWN, None
        return Live.UNKNOWN, None


def live_status_detail(timeout: float = 1.0) -> tuple[Live, float | None, str]:
    """Как `live_status()`, но третьим элементом возвращает безопасное описание ошибки (или `""`)."""
    if not obs_running():
        return Live.OFF, None, ""
    secret = ""
    try:
        url, secret, auth_required = _load_config()
        answers = _ask(url, secret, timeout, auth_required=auth_required)
        live, since = interpret(answers, time.time())
        return live, since, ""
    except Exception as exc:  # noqa: BLE001 — нет библиотеки, отказ, таймаут, мусор: любая ошибка значит «не знаем»
        return Live.UNKNOWN, None, _sanitize_error(exc, secret)


def live_status(timeout: float = 1.0) -> tuple[Live, float | None]:
    """OFF — OBS не запущена или ничего не ведёт; ON — эфир или запись (и с какого момента); UNKNOWN — не узнать.
    Блокирует до `timeout` секунд (для окна — вызывать не в потоке интерфейса)."""
    live, since, _err = live_status_detail(timeout=timeout)
    return live, since
