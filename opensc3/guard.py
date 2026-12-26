"""Правило 4 в коде: когда можно обратиться к SC3 по ACP. Ничего не шлёт и не открывает — только решает.

Два правила, оба — никогда в эфире и при неизвестном эфире:
- **полный набор** чтений (`reader.read_state`, `sc3 status|dump|state`): `live_status()` → `check(live)` →
  (если «») набор → `mark()`; не чаще раза в `min_interval` (5 с), отметка общая для CLI и окна;
- **лёгкий опрос** окна (решение 9, docs/DECISIONS.md): `check_poll(live)` → одно чтение → `mark_poll()`;
  не больше одного чтения за `POLL_INTERVAL` (0,5 с) — та же нагрузка, что на стенде этапа 2. Отметка — в памяти:
  опрашивает только окно, и SC3 оно держит открытым (CLI в это время получит «занято»).
Причины отказа — по-русски, их показывает интерфейс (`AppState.acp_note`).

`stamp` — общий для процессов файл с моментом последнего набора (CLOCK_MONOTONIC, общий на всю загрузку):
без него `watch -n1 sc3 state` обходил бы интервал, ведь у каждого запуска CLI своя память.
"""
from __future__ import annotations

import contextlib
import fcntl
import math
import os
import stat
import tempfile
import time
from pathlib import Path

from .model import Live

CONTINUOUS_POLLING = True   # решение 9 (docs/DECISIONS.md): стенд этапа 2 пройден — окну можно опрашивать SC3
MIN_INTERVAL_FLOOR = 0.5    # чаще раза в 0,5 с — никогда, даже после стенда
POLL_INTERVAL = 0.5         # лёгкий опрос: не больше одного чтения ACP за 0,5 с (решение 9)


def _is_under_tmp(path: Path) -> bool:
    parts = path.parts
    return len(parts) >= 2 and parts[0] == "/" and parts[1] == "tmp"


def default_stamp() -> Path:
    """Файл отметки в каталоге сеанса ($XDG_RUNTIME_DIR), общий для CLI и окна (никогда `/tmp`)."""
    env = os.environ.get("XDG_RUNTIME_DIR")
    if env and "\x00" not in env and os.path.isabs(env):
        cand = Path(env)
        if not _is_under_tmp(cand):
            return cand / "opensc3" / "acp-last"
    return Path.home() / ".local" / "state" / "opensc3" / "acp-last"


def _seconds(x: float) -> str:
    return f"{x:g}".replace(".", ",")


class AcpGuard:
    def __init__(self, min_interval: float = 5.0, clock=time.monotonic, stamp: Path | None = None,
                 poll_interval: float = POLL_INTERVAL):
        for name, v in (("min_interval", min_interval), ("poll_interval", poll_interval)):
            if not v >= MIN_INTERVAL_FLOOR:  # `not >=` ловит и NaN
                raise ValueError(f"{name} {v} < {MIN_INTERVAL_FLOOR} с: так часто SC3 опрашивать нельзя")
        self.min_interval, self.clock, self.stamp = float(min_interval), clock, stamp
        self.poll_interval = float(poll_interval)
        self._last: float | None = None
        self._last_poll: float | None = None

    @contextlib.contextmanager
    def _lock(self):
        parent = self.stamp.parent
        if os.path.lexists(parent):
            pst = os.lstat(parent)
            if stat.S_ISLNK(pst.st_mode) or not stat.S_ISDIR(pst.st_mode):
                raise OSError(f"каталог отметки — симлинк или не каталог: {parent}")
        else:
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = parent / f"{self.stamp.name}.lock"
        if lock_path.is_symlink():
            raise OSError(f"отказ использовать симлинк lock-файла: {lock_path}")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _read_stamp(self) -> float | None:
        if self.stamp.is_symlink() or self.stamp.parent.is_symlink():
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(self.stamp, flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return None
            raw = os.read(fd, 128)
        finally:
            os.close(fd)
        return float(raw.decode("utf-8").strip())

    def _last_mark(self) -> float | None:
        last = self._last
        if self.stamp is not None and os.path.lexists(self.stamp):
            if self.stamp.is_symlink() or self.stamp.parent.is_symlink():
                return last
            t: float | None = None
            try:
                with self._lock():
                    t = self._read_stamp()
            except OSError:
                try:
                    t = self._read_stamp()
                except (OSError, ValueError):
                    t = None
            except ValueError:
                t = None
            if t is not None and math.isfinite(t) and t <= self.clock() and (last is None or t > last):
                last = t  # отметка из будущего (другая загрузка, порча) — не в счёт
        return last

    @staticmethod
    def _live(live: Live) -> str:
        if live is Live.ON:
            return "идёт эфир или запись"
        if live is not Live.OFF:
            return "эфир неизвестен — OBS не отвечает"
        return ""

    def check_live(self, live: Live) -> str:
        """Только эфир, без интервала: «» — эфира точно нет. Сеанс записи спрашивает это перед каждым кадром."""
        return self._live(live)

    def check(self, live: Live) -> str:
        """«» — набор чтений разрешён; иначе причина отказа."""
        if note := self._live(live):
            return note
        last = self._last_mark()
        if last is not None and self.clock() - last < self.min_interval:
            return f"рано: не чаще раза в {_seconds(self.min_interval)} с"
        return ""

    def mark(self) -> None:
        """Сразу после набора чтений — удачного или нет: устройство всё равно опрашивали."""
        self._last = self.clock()
        if self.stamp is None or self.stamp.is_symlink() or self.stamp.parent.is_symlink():
            return
        tmp_path: Path | None = None
        try:
            with self._lock():
                if self.stamp.is_symlink():
                    return
                fd, tmp_name = tempfile.mkstemp(prefix=".acp-last-", dir=self.stamp.parent)
                tmp_path = Path(tmp_name)
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(f"{self._last:.3f}\n")
                    fh.flush()
                if self.stamp.is_symlink():
                    raise OSError(f"отказ заменить симлинк отметки: {self.stamp}")
                os.replace(tmp_path, self.stamp)
                tmp_path = None
        except OSError:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            # без файла остаётся отметка в памяти

    def check_poll(self, live: Live) -> str:
        """«» — одно чтение лёгкого опроса разрешено; иначе причина отказа (эфир важнее интервала)."""
        if note := self._live(live):
            return note
        if not CONTINUOUS_POLLING:
            return "постоянный опрос SC3 выключен"
        if self._last_poll is not None and self.clock() - self._last_poll < self.poll_interval:
            return f"рано: не больше одного чтения за {_seconds(self.poll_interval)} с"
        return ""

    def mark_poll(self) -> None:
        """Перед каждым чтением лёгкого опроса (и verify при открытии): слот занят, даже если чтение не удастся."""
        self._last_poll = self.clock()
