"""Бэкенд окна: один `AppState`, его свойства для QML и рабочие потоки ядра.

Потоки (ни одного ввода-вывода в потоке интерфейса):
- главный — только состояние, свойства и сигналы;
- «sc3-control» — SC3 и OBS: hotplug (QSocketNotifier на `hotplug.Watcher`), статус эфира раз в 3 с, чтения ACP.
  Все решения гварда — здесь же, в одном потоке с чтением (CLAUDE.md, правила 3 и 4);
- «sc3-audio» — PipeWire: узлы SC3, mute источника, уровни ~25 Гц (это PipeWire, SC3 не опрашивается).

Как читается SC3 (решение 9, `guard.CONTINUOUS_POLLING`):
- **окно видно и эфир OFF** — лёгкий опрос: SC3 открыт один раз на весь опрос, перед открытием — свежий
  `live_status()`; дальше ровно одно чтение раз в 0,5 с по сетке монотонных часов (`poll.py`: сначала полный
  набор по одному чтению на слот, затем круг 07/07/07/B6), каждое — через `AcpGuard.check_poll()`. Стоп и
  закрытие: окно скрыто, эфир не OFF (статус — раз в 3 с), SC3 пропал, 3 неудачи подряд (тогда — до
  переподключения). «Обновить» не добавляет чтений: узлы голосов и ELECTRIC занимают ближайшие слоты;
- **окно скрыто** — полный набор `read_state` по событию (старт, переподключение), не чаще раза в 5 с.
Причина, по которой SC3 сейчас не читается, — `AppState.acp_note` (видна в шапке).

Запись (решения 4 и 9, docs/WRITE.md): ручка-поправка MIC (`mic.trim`), профиль «Подкаст» и «Вернуть как было»
(как `sc3 undo`) из меню профиля — только в идущем опросе, в том же потоке и той же сессии SC3. Просьба ждёт
ближайшего слота (значения ручки сливаются — пишется последнее; после смены пресета кнопкой — сперва перечитать
узлы), и слот вместо чтения отдаётся `write.apply` — из ОДНОГО места окна, `ControlWorker._apply_plan` (сторож:
tests/test_safety.py). Внутри сеанса каждое обращение к SC3 — типы узлов, снимок, кадр, чтение назад — занимает свой
слот 0,5 с (`Sc3.pace`), перед сеансом и перед кадром OBS спрашивается заново. «Стоп» — стоп и откат записанного
в этом сеансе; эфир посреди сеанса — стоп без отката, как в CLI. Журнал — общий с CLI `writes.jsonl`.
Предохранитель «Разрешить запись в SC3» (меню-шестерёнка) по умолчанию выключен и хранится в настройках окна.

Подпись профиля в шапке — `poll.profile_label`: «Подкаст», «заводской» (пресет панели: как после подключения или
нажатия кнопки) или «свой» (с тех пор записывали); чей набор был в SC3 при подключении — по журналу записи.
"""
from __future__ import annotations

import logging
import math
import queue
import threading
import time
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import (
    Property,
    QCoreApplication,
    QEventLoop,
    QMetaObject,
    QObject,
    QSocketNotifier,
    Qt,
    QThread,
    QTimer,
    Signal,
    Slot,
)

from opensc3 import config as C
from opensc3 import factory as F
from opensc3 import ipc
from opensc3 import profiles as PR
from opensc3 import protocol as P
from opensc3 import reader as R
from opensc3 import write as W
from opensc3.model import AppState, AudioState, Link, Live, Sc3State
from opensc3.write import TRIM_DB

from . import i18n, poll, view
from .core import SC3_BUSY, WRITE_KEY, Core, OpenFailed, RealCore

log = logging.getLogger("opensc3.app")

LIVE_INTERVAL = 3.0     # статус эфира из OBS
PROBE_FALLBACK = 3.0    # если hotplug.Watcher не завёлся: проверка присутствия (sysfs, не USB) раз в 3 с
AUDIO_INTERVAL = 2.0    # mute источника и поиск узлов SC3 в PipeWire
PW_RESCAN_COOLDOWN = 4.0  # пауза между повторными поисками узлов при потере mute в PipeWire
METER_HZ = 25           # полоса 9 + 9
NOTE_HOLD_MS = 5000     # сколько видна разовая причина отказа («рано: …»)

# Поводы для набора чтений. Отказ гварда показывается только на просьбу пользователя и из-за эфира:
# автоматические поводы сливаются (старт + показ окна + подключение — один набор).
WHY_START, WHY_CONNECT, WHY_SHOW, WHY_USER = "start", "connect", "show", "user"

WRITE_OFF = "Запись в SC3 выключена — включите в настройках"
TRIM_WHAT = "window mic.trim"   # `what` в журнале записи: так `sc3 undo` называет сеанс окна
PATCH_TITLE = "Параметры DSP"
PODCAST, STREAM, RADIO, STUDIO, CLEAN, UNDO, FACTORY = (
    "podcast", "stream", "radio", "studio", "clean", "undo", "factory",
)   # встроенные действия меню профиля
JOB_TITLE = {
    PODCAST: "Подкаст", STREAM: "Стрим", RADIO: "Радио", STUDIO: "Студия",
    CLEAN: "Без обработки", FACTORY: "Как с завода", UNDO: "Возврат",
}
BUILTIN_VOICES = ("male", "female", "robot", "monster", "baby", "elder")


def _unwrap_qt(value):
    return value.toVariant() if hasattr(value, "toVariant") else value


def _pct(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return -1
    return max(0, min(100, round(value)))


def _section_addrs(section: str) -> tuple[int, ...]:
    if section not in R.SECTION_NODES:
        return ()
    out: list[int] = []
    for addr in R.SECTION_NODES[section]:
        if addr in P.NEVER:
            continue
        if addr in P.SYSTEM or (P.NODE_MIN <= addr <= P.NODE_MAX and addr not in P.WRITE_NEVER):
            out.append(addr)
    return tuple(out)


def _normalize_changes(changes) -> list[tuple[str, object]]:
    raw = _unwrap_qt(changes)
    if isinstance(raw, Mapping):
        pairs = [(str(k), v) for k, v in raw.items()]
    elif isinstance(raw, (list, tuple)):
        pairs = []
        for entry in raw:
            entry = _unwrap_qt(entry)
            if not isinstance(entry, (list, tuple)) or len(entry) != 2 or not isinstance(entry[0], str):
                raise ValueError("элементы должны быть парами [key, value]")
            pairs.append((entry[0], entry[1]))
    else:
        raise TypeError("ожидался словарь или список пар [key, value]")
    return pairs


class WriteStopped(Exception):
    """«Стоп» из окна посреди сеанса записи: `write.apply` откатывает записанное и отдаёт это исключение дальше."""


class ProgressJournal(W.Journal):
    """Журнал записи (тот же `writes.jsonl`), который ещё и сообщает о каждом кадре: прогресс в шапке и прочитанное
    назад значение (ящик MIC меняется по ходу записи, а не только после неё)."""

    def __init__(self, path, *, what: str, undoes: str | None, step) -> None:
        super().__init__(path, what=what, undoes=undoes)
        self.step = step

    def add(self, op, w, ack, back):
        e = super().add(op, w, ack, back)
        self.step(op, sum(1 for x in self.entries if x.get("op") == op),
                  sum(1 for x in self.entries if x.get("op") == "write"), w.param, back)
        return e


class ControlWorker(QObject):
    """Поток «sc3-control»: всё, что трогает SC3 (ACP) или спрашивает OBS."""

    probed = Signal(object, object)       # Link, подробность (str | None)
    liveSeen = Signal(object, object, str)  # Live, начало эфира или None, причина гварда для этого эфира
    readStarted = Signal()
    readDone = Signal(object, str)        # Sc3State, что пошло не так («» — ничего)
    readRefused = Signal(str, str)        # причина, повод
    polled = Signal(object)               # dict: поля Sc3State из очередного чтения опроса (poll.merge)
    pollChanged = Signal(bool, str)       # опрос идёт?, почему нет («» — без замечаний)
    trimDone = Signal(float, object, str)  # просили (дБ), прочитано назад (дБ | None), что не так («» — ничего)
    jobDone = Signal(str, str, bool)      # профиль/возврат: заголовок, итог для шапки, удалось ли
    writeProgress = Signal(str, int, int)  # заголовок («Подкаст», «Подкаст — откат»), сделано, всего (0 — неизвестно)
    blockRead = Signal(int, object)        # системный блок (0x06/0x07/0x08/…), тело ответа bytes
    dspMetrics = Signal(object)            # dict из view.dsp_metrics

    def __init__(self, core: Core, live_interval: float, full_set_first: bool = True,
                 write_enabled: bool = False, write_tier: str | None = None,
                 cpu_ceiling_pct: float = 92.0, ram_ceiling_pct: float = 88.0) -> None:
        super().__init__()
        self._core = core
        self._time_scale = float(getattr(core, "time_scale", 1.0))
        self._mono = getattr(core, "clock", time.monotonic)
        self._sleep = getattr(core, "sleep", time.sleep)
        self._live_interval = live_interval
        self._full_set_first = full_set_first
        self._guard = None
        self._watcher = None
        self._notifier: QSocketNotifier | None = None
        self._timers: list[QTimer] = []
        self._link = Link.DISCONNECTED
        self._live = Live.UNKNOWN
        # лёгкий опрос (решение 9)
        self._visible = False
        self._session = None
        self._plan: poll.Plan | None = None
        self._slot_timer: QTimer | None = None
        self._t0 = self._at = self._last = 0.0
        self._k = 0
        self._fails = 0
        self._blocked = ""   # почему опрос выключен до переподключения SC3
        self._blocked_link: Link | None = None
        self._section_queue: list[tuple[str, int]] = []
        # запись из окна: ручка-поправка MIC, патч параметров, профиль, возврат
        if write_tier is None:
            self._write_tier = "dsp_safe" if write_enabled else "off"
        else:
            self._write_tier = write_tier if write_tier in C.WRITE_TIERS else "off"
        self._write_enabled = self._write_tier != "off"
        self._cpu_ceiling_pct = float(cpu_ceiling_pct)
        self._ram_ceiling_pct = float(ram_ceiling_pct)
        self._lock = threading.Lock()
        self._trim_want: float | None = None   # последнее значение ручки, ждёт слота (значения сливаются)
        self._trim_since = -math.inf            # просьбы до этой неудачи — мимо: ручка уже вернулась к прочитанному
        self._patch_want: dict[str, object] = {}   # слияние правок параметров по ключу до ближайшего слота
        self._patch_since = -math.inf
        self._job: str | None = None             # профиль или возврат из меню, ждёт слота
        self._pending_jobs: dict[str, PR.Profile] = {}  # снимок профиля для потока записи (без гонки с UI)
        self._stop = threading.Event()           # «Стоп» из окна: ставится из потока интерфейса (request_stop)
        self._stop_req = False                   # отмена ещё до начала сеанса (не затирается при входе в _apply_plan)
        self._in_apply = False
        self._shutting_down = False
        self._stopping = False                   # этот сеанс уже останавливается — откат не прерывать

    def _every(self, seconds: float, slot) -> None:
        t = QTimer(self)
        t.setInterval(max(1, round(seconds * 1000 / self._time_scale)))
        t.timeout.connect(slot)
        t.start()
        self._timers.append(t)

    def _cleanup_timers(self) -> None:
        for t in self._timers:
            t.stop()
            t.deleteLater()
        self._timers.clear()
        if self._slot_timer is not None:
            self._slot_timer.stop()
            self._slot_timer.deleteLater()
            self._slot_timer = None
        if self._notifier is not None:
            self._notifier.setEnabled(False)
            self._notifier.deleteLater()
            self._notifier = None
        if self._watcher is not None:
            close = getattr(self._watcher, "close", None)
            if close is not None:
                close()
            self._watcher = None

    @Slot()
    def init(self) -> None:
        self._cleanup_timers()
        self._shutting_down = False
        self._guard = self._core.guard()
        self._slot_timer = QTimer(self)
        self._slot_timer.setSingleShot(True)
        self._slot_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._slot_timer.timeout.connect(self._slot)
        try:
            self._watcher = self._core.watcher()
            self._notifier = QSocketNotifier(self._watcher.fileno(), QSocketNotifier.Type.Read, self)
            self._notifier.activated.connect(self._on_hotplug)
        except Exception as e:  # noqa: BLE001 — без udev-событий окно живёт, просто узнаёт о SC3 медленнее
            log.warning("hotplug: %s — проверяю присутствие SC3 раз в %g с", e, PROBE_FALLBACK)
            self._every(PROBE_FALLBACK, self._probe)
        self._probe()
        self._every(self._live_interval, self._poll_live)
        self._poll_live()

    @Slot()
    def shutdown(self) -> None:
        with self._lock:
            self._shutting_down = True
            self._stop_req = True
            self._stop.set()
        self._stop_poll("")
        self._cleanup_timers()

    @Slot()
    def _shutdown_and_quit(self) -> None:
        self.shutdown()
        self.deleteLater()
        if (t := QThread.currentThread()) is not None:
            t.quit()

    def _on_hotplug(self, *_args) -> None:
        try:
            changed = self._watcher.poll()
        except Exception as e:  # noqa: BLE001
            log.warning("hotplug: %s", e)
            changed = True
        if changed:
            self._probe()

    def _probe(self) -> None:
        try:
            link, detail = self._core.probe()
        except Exception as e:  # noqa: BLE001
            link, detail = Link.ERROR, f"проверка присутствия SC3: {e}"
        self._link = link
        if link is not Link.CONNECTED:
            self._blocked = ""  # «до переподключения»: SC3 пропал — следующее подключение снова можно опрашивать
            self._blocked_link = None
            with self._lock:
                self._section_queue.clear()
        self.probed.emit(link, detail)
        self._update_poll()

    def _live_status(self) -> tuple[Live, float | None]:
        """Свежий статус эфира из OBS (ошибка — UNKNOWN, то есть как в эфире); его видит и интерфейс."""
        try:
            live, since = self._core.live_status()
        except Exception as e:  # noqa: BLE001 — не знаем, значит как в эфире
            log.warning("OBS: %s", e)
            live, since = Live.UNKNOWN, None
        self._live = live
        # Для ON/UNKNOWN check() отвечает сразу, не глядя на отметку времени.
        self.liveSeen.emit(live, since, "" if live is Live.OFF else self._guard.check(live))
        return live, since

    def _poll_live(self) -> None:
        self._live_status()
        self._update_poll()

    @Slot(str)
    def read(self, why: str) -> None:
        """Полный набор чтений по событию (окно скрыто или постоянного опроса нет)."""
        if self._session is not None:  # SC3 и так опрашивается: набор пачкой не нужен
            self.readRefused.emit("", why)
            return
        if self._link is not Link.CONNECTED:
            self.readRefused.emit(f"SC3 {view.LINK_WORDS[self._link]}", why)
            return
        live, _since = self._live_status()  # свежий статус: правило «Эфир» — перед КАЖДЫМ обращением к SC3
        note = self._guard.check(live)
        if note:
            self.readRefused.emit(note, why)
            return
        self.readStarted.emit()
        problem = ""
        try:
            st = self._core.read_state(time.time())
        except Exception as e:  # noqa: BLE001 — открыть/прочитать не вышло: показать, но не падать
            st, problem = Sc3State(link=Link.ERROR), str(e)
        finally:
            self._guard.mark()
        if st.link is Link.ERROR and not problem:
            problem = "чтения ACP не прошли"
        self.readDone.emit(st, problem)

    # --- лёгкий опрос (решение 9) ---------------------------------------------------------------------

    @Slot(bool)
    def set_visible(self, visible: bool) -> None:
        self._visible = visible
        self._update_poll()

    @Slot()
    def refresh_poll(self) -> None:
        """«Обновить» при видимом окне: в идущем опросе — то, чего нет в круге (poll.REFRESH), в ближайший слот
        (без пачки; голос и ELECTRIC и так в круге); если опрос стоял — попробовать начать его сейчас."""
        if self._session is not None:
            self._plan.refresh()
        elif self._blocked:
            if self._blocked_link is Link.ERROR:
                self._blocked = ""
                self._blocked_link = None
                self._update_poll(user=True)
            else:
                self.pollChanged.emit(False, self._blocked)
        else:
            self._update_poll(user=True)

    def _poll_unwanted(self) -> str:
        """«» — опрос нужен и можно; иначе почему нет."""
        if not self._core.continuous_polling:
            return "постоянный опрос выключен"
        if not self._visible:
            return "окно скрыто"
        if self._link is not Link.CONNECTED:
            return "SC3 не на связи"
        if self._blocked:
            return self._blocked
        if self._live is not Live.OFF:
            return "эфир"
        return ""

    def _update_poll(self, user: bool = False) -> None:
        if self._guard is None:
            return
        unwanted = self._poll_unwanted()
        if unwanted and self._session is not None:
            self._stop_poll("")
        elif not unwanted and self._session is None:
            self._start_poll(user)

    def _start_poll(self, user: bool) -> None:
        live, _since = self._live_status()  # правило 3 — прямо перед открытием
        if live is not Live.OFF:
            return
        note = self._guard.check_poll(live)
        if note:
            if user:
                self.pollChanged.emit(False, note)
            return  # следующая попытка — на ближайшем тике статуса эфира
        # Первые слоты — полный набор (по одному чтению на слот), если его разрешает правило полных наборов
        # (раз в 5 с, отметка общая с CLI); иначе — сразу круг 07/07/07/B6 (окно только что спрятали и показали).
        full = self._full_set_first and not self._guard.check(live)  # поправка MIC — в любом случае, первой
        self._guard.mark_poll()  # verify() читает 0x00 — это первый слот
        try:
            session = self._core.open_sc3()
        except OpenFailed as e:
            if e.note != SC3_BUSY:
                self._guard.mark()
            if e.link is not None:  # чужая сборка или verify не прошёл — до переподключения
                self._blocked = e.note
                self._blocked_link = e.link
                self.readDone.emit(Sc3State(link=e.link), e.note)
            self.pollChanged.emit(False, e.note)
            return
        except Exception as e:  # noqa: BLE001
            self._guard.mark()
            self.pollChanged.emit(False, f"SC3 не открылся: {e}")
            return
        if full:
            self._guard.mark()
        self._session, self._plan = session, poll.Plan(full, dsp=True)
        self._t0 = self._last = self._mono()
        self._k, self._fails = 0, 0
        written, sid = self._journal_info()
        self.polled.emit({"link": Link.CONNECTED, "firmware": "V22", "read_at": time.time(),
                          "written": written, "written_sid": sid, "poll_start": True})
        self.pollChanged.emit(True, "")
        self._schedule()

    def _schedule(self) -> None:
        self._k, self._at = poll.next_slot(self._t0, self._k, self._mono(), self._last)
        self._arm()

    def _arm(self) -> None:
        self._slot_timer.start(max(0, math.ceil((self._at - self._mono()) * 1000 / self._time_scale)))

    def _slot(self) -> None:
        if self._session is None:
            return
        if self._mono() < self._at:  # таймер пришёл чуть раньше слота
            self._arm()
            return
        note = self._guard.check_poll(self._live)
        if note:
            if self._live is not Live.OFF:
                self._stop_poll("")
            else:  # слот раньше разрешённого (прошлое чтение началось позже своего слота): подождать остаток
                self._at = self._last + poll.POLL_INTERVAL
                self._arm()
            return
        with self._lock:
            pending = self._job is not None or bool(self._patch_want) or self._trim_want is not None
            cancelled = self._stop_req or self._stop.is_set()
        if pending and (cancelled or self._plan.ready_to_write()):
            self._run_job()  # слот — записи (узлы прочитаны, пресет кнопки перечитан) или отмена до записи
            if self._session is not None:
                self._schedule()
            return
        if not self._plan.queue:
            with self._lock:
                sec_item = self._section_queue.pop(0) if self._section_queue else None
            if sec_item is not None:
                self._handle_section_slot(*sec_item)
                if self._session is not None:
                    self._schedule()
                return
        ctrl = self._plan.next()
        self._guard.mark_poll()
        self._last = self._mono()
        try:
            body = self._session.read(ctrl)
        except Exception as e:  # noqa: BLE001 — транспорт порвался (SET_REPORT): та же неудача, что молчание
            log.info("опрос %#04x: %s", ctrl, e)
            body = None
        update = None
        if body is not None:
            if ctrl == R.QUERY:
                self.dspMetrics.emit(view.dsp_metrics(body))
            try:
                update = self._plan.parse(ctrl, body, now=self._mono())
            except poll.BadReply as e:
                log.info("опрос: %s", e)
        if update is None:
            self._plan.retry(ctrl)
            self._fails += 1
            if self._fails >= poll.MAX_FAILS:
                self._blocked = f"{poll.MAX_FAILS} неудачи чтения подряд — опрос SC3 выключен до переподключения"
                self._blocked_link = Link.ERROR
                self._stop_poll(self._blocked)
                self.readDone.emit(Sc3State(link=Link.ERROR, firmware="V22"), self._blocked)
                return
        else:
            self._fails = 0
            if update:
                update["read_at"] = time.time()
                self.polled.emit(update)
        self._schedule()

    def _handle_section_slot(self, section: str, ctrl: int) -> None:
        """Один ленивый слот для узлов секции ящика или системных блоков (не входит в POLL_CYCLE)."""
        self._guard.mark_poll()
        self._last = self._mono()
        if self._plan is not None:
            self._plan.delay_mute(poll.POLL_INTERVAL)
        ok = False
        try:
            if ctrl in P.SYSTEM:
                body = self._session.read(ctrl)
                if body is not None:
                    ok = True
                    self.blockRead.emit(ctrl, body)
                    if ctrl == R.QUERY:
                        self.dspMetrics.emit(view.dsp_metrics(body))
            else:
                vals = self._session.node(ctrl)
                if vals is not None and len(vals) >= R.NEED.get(ctrl, 0):
                    ok = True
                    tvals = tuple(vals)
                    if self._plan is not None:
                        self._plan.nodes[ctrl] = tvals
                    update: dict = {"nodes": {ctrl: tvals}, "read_at": time.time()}
                    if ctrl == R.MIC_TRIM:
                        update["mic_trim"] = R.mic_trim(vals)
                    elif ctrl == R.PITCH:
                        update["voice"] = R.voice(vals)
                    elif ctrl == R.AUTOTUNE:
                        update["electric_key"] = R.electric_key(vals)
                    self.polled.emit(update)
        except Exception as e:  # noqa: BLE001
            log.info("секция %s %#04x: %s", section, ctrl, e)
            ok = False
        if not ok:
            self._fails += 1
            if self._fails >= poll.MAX_FAILS:
                self._blocked = f"{poll.MAX_FAILS} неудачи чтения подряд — опрос SC3 выключен до переподключения"
                self._blocked_link = Link.ERROR
                self._stop_poll(self._blocked)
                self.readDone.emit(Sc3State(link=Link.ERROR, firmware="V22"), self._blocked)
                return
        else:
            self._fails = 0

    def _stop_poll(self, note: str) -> None:
        if self._session is None:
            return
        with self._lock:
            self._section_queue.clear()
        self._drop_writes(note or self._poll_unwanted() or "опрос SC3 остановлен")
        if self._slot_timer is not None:
            self._slot_timer.stop()
        session, self._session = self._session, None
        try:
            session.close()
        except Exception as e:  # noqa: BLE001
            log.warning("закрытие SC3: %s", e)
        self._guard.mark()  # SC3 опрашивали: CLI после окна выждет интервал полных наборов
        self.pollChanged.emit(False, note)

    # --- запись: ручка-поправка MIC, профиль, возврат --------------------------------------------------

    @Slot(bool)
    def set_write_enabled(self, enabled: bool) -> None:
        """Предохранитель записи (меню окна). Выключили — ждущие просьбы не пишутся."""
        self._write_enabled = bool(enabled)
        if not self._write_enabled:
            self._write_tier = "off"
            self._drop_writes("запись в SC3 выключена")
        elif self._write_tier == "off":
            self._write_tier = "dsp_safe"

    @Slot(str)
    def set_write_tier(self, tier: str) -> None:
        """Уровень допуска записи: off | dsp_safe | dsp_full."""
        if tier not in C.WRITE_TIERS:
            return
        self._write_tier = tier
        self._write_enabled = tier != "off"
        if tier == "off":
            self._drop_writes("запись в SC3 выключена")

    @Slot(float, float)
    def set_budget_ceilings(self, cpu_pct: float, ram_pct: float) -> None:
        self._cpu_ceiling_pct = float(cpu_pct)
        self._ram_ceiling_pct = float(ram_pct)

    @Slot(str)
    def want_section(self, section: str) -> None:
        """Поставить в ленивую очередь узлы и системные блоки секции ящика (по 1 чтению на слот)."""
        addrs = _section_addrs(section)
        if not addrs:
            return
        with self._lock:
            existing = set(self._section_queue)
            for addr in addrs:
                pair = (section, addr)
                if pair not in existing:
                    self._section_queue.append(pair)
                    existing.add(pair)

    def _queue_profile_snapshot(self, slug: str, profile: PR.Profile) -> None:
        with self._lock:
            self._pending_jobs[slug] = profile

    def _job_title(self, job: str) -> str:
        with self._lock:
            prof = self._pending_jobs.get(job)
        if prof is not None:
            return prof.title
        if job in PR.PROFILES:
            return PR.PROFILES[job].title
        return JOB_TITLE.get(job, job)

    def begin_write(self) -> None:
        """Новая явная просьба записи из окна (только когда сеанс не идёт)."""
        with self._lock:
            if not self._in_apply and not self._shutting_down:
                self._stop.clear()
                self._stop_req = False

    def is_rolling_back(self) -> bool:
        with self._lock:
            return self._in_apply and self._stopping

    def request_stop(self) -> None:
        """«Стоп» — ЗОВЁТСЯ ИЗ ПОТОКА ИНТЕРФЕЙСА напрямую, не сигналом: сеанс записи держит этот поток, и сигнал дошёл
        бы только после него. `threading.Event` потокобезопасен; сеанс увидит флаг перед следующим кадром, а
        ждущая просьба — до начала записи."""
        with self._lock:
            self._stop_req = True
            self._stop.set()
            self._trim_want = None
            self._patch_want.clear()

    @Slot(float, float)
    def want_trim(self, db: float, asked_at: float) -> None:
        """Ручка-поправка MIC: значение ждёт ближайшего слота опроса; новое заменяет старое (пишется последнее).
        `asked_at` — монотонные часы просьбы: просьбы, отправленные до неудачи записи, уже не нужны."""
        if asked_at < self._trim_since:
            return
        if why := self._write_unwanted():
            self.trimDone.emit(db, None, f"поправка MIC не записана: {why}")
            return
        with self._lock:
            if self._stop_req or self._stop.is_set():
                self.trimDone.emit(db, None, "поправка MIC не записана: остановлено до начала записи")
                return
            self._trim_want = db

    @Slot(object, float)
    def want_patch(self, pairs: object, asked_at: float) -> None:
        """Слияние произвольных правок параметров по ключу до ближайшего слота опроса."""
        if asked_at < self._patch_since:
            return
        if why := self._write_unwanted():
            self.jobDone.emit(PATCH_TITLE, f"{PATCH_TITLE}: не записано — {why}", False)
            return
        with self._lock:
            if self._stop_req or self._stop.is_set():
                self.jobDone.emit(PATCH_TITLE, f"{PATCH_TITLE}: остановлено до начала записи", False)
                return
            for key, val in pairs:
                self._patch_want.pop(key, None)
                self._patch_want[key] = val
                if key == "mic.trim":
                    self._trim_want = None

    @Slot(str)
    def want_job(self, job: str) -> None:
        """Меню профиля: профиль (`podcast`, `clean`, `factory`, пользовательский) или `undo`."""
        title = self._job_title(job)
        if why := self._write_unwanted():
            with self._lock:
                self._pending_jobs.pop(job, None)
            self.jobDone.emit(title, f"{title}: не записано — {why}", False)
        elif self._job is not None:
            self.jobDone.emit(title, f"{title}: уже ждёт слота", False)
        else:
            with self._lock:
                if self._stop_req or self._stop.is_set():
                    self._pending_jobs.pop(job, None)
                    self.jobDone.emit(title, f"{title}: остановлено до начала записи", False)
                    return
                self._trim_want = None   # ждущая поправка MIC не должна перезаписать выбранный профиль
                self._patch_want.clear()
                self._job = job

    def _write_unwanted(self) -> str:
        """«» — писать можно (предохранитель включён, SC3 опрашивается, эфира нет); иначе — почему нет."""
        if not self._write_enabled or self._write_tier == "off":
            return WRITE_OFF
        if self._session is None:
            return self._poll_unwanted() or "SC3 сейчас не опрашивается"
        if self._live is not Live.OFF:
            return "эфир"
        return ""

    def _drop_writes(self, why: str) -> None:
        """Ждущие просьбы — мимо (опрос остановлен, предохранитель выключен): сказать окну."""
        if self._trim_want is not None:
            db, self._trim_want = self._trim_want, None
            self.trimDone.emit(db, None, f"поправка MIC не записана: {why}")
        with self._lock:
            had_patch = bool(self._patch_want)
            self._patch_want.clear()
        if had_patch:
            self.jobDone.emit(PATCH_TITLE, f"{PATCH_TITLE}: не записано — {why}", False)
        if self._job is not None:
            job, self._job = self._job, None
            title = self._job_title(job)
            with self._lock:
                self._pending_jobs.pop(job, None)
            self.jobDone.emit(title, f"{title}: не записано — {why}", False)

    def _journal_info(self) -> tuple[dict[str, int], str | None]:
        """Что оставил последний сеанс журнала записи и его id (для подписи профиля): чтение файла — здесь."""
        path = self._core.journal_path()
        if path is None:
            return {}, None
        try:
            rows = W.last_session(path)
            written = poll.journal_written(rows)
            return written, (rows[0]["session"] if written else None)
        except Exception as e:  # noqa: BLE001 — журнал не прочитался: подпись просто будет осторожнее
            log.info("журнал записи: %s", e)
            return {}, None

    def _run_job(self) -> None:
        """Слот — записи: профиль/возврат, затем объединённый патч параметров, иначе ручка MIC.
        План — здесь, запись — `_apply_plan`."""
        with self._lock:
            cancelled = self._stop_req or self._stop.is_set()
        if self._job is None:
            with self._lock:
                patch_items = list(self._patch_want.items())
                self._patch_want.clear()
            if patch_items:
                if cancelled:
                    self.jobDone.emit(PATCH_TITLE, f"{PATCH_TITLE}: остановлено до начала записи", False)
                    return
                try:
                    plan = W.plan_write(patch_items, allowed_tier=self._write_tier)
                except W.WriteError as e:
                    self._patch_since = self._mono()
                    self.jobDone.emit(PATCH_TITLE, f"{PATCH_TITLE}: не записано — {e}", False)
                    return
                extra = tuple(dict.fromkeys(w.param.addr for w in plan.targets if w.param.addr not in R.DSP_NODES))
                t_start = self._mono()
                self._apply_plan(plan, "window params.patch", title=PATCH_TITLE, extra_addrs=extra, is_patch=True)
                if self._plan is not None:
                    self._plan.delay_mute(self._mono() - t_start)
                return
            db, self._trim_want = self._trim_want, None
            if cancelled:
                self.trimDone.emit(db, None, "поправка MIC не записана: остановлено до начала записи")
                return
            try:
                plan = W.plan_write([("mic.trim", db)], allowed_tier=self._write_tier)
            except W.WriteError as e:
                self.trimDone.emit(db, None, f"поправка MIC не записана: {e}")
                return
            t_start = self._mono()
            self._apply_plan(plan, TRIM_WHAT, trim=db)
            if self._plan is not None:
                self._plan.delay_mute(self._mono() - t_start)
            return
        job, self._job = self._job, None
        with self._lock:
            snap_prof = self._pending_jobs.pop(job, None)
        title = snap_prof.title if snap_prof is not None else self._job_title(job)
        if cancelled:
            self.jobDone.emit(title, f"{title}: остановлено до начала записи", False)
            return
        try:
            if job == UNDO:   # тот же путь, что `sc3 undo --write` (включая скобочные on=1)
                path = self._core.journal_path()
                prepared = W.prepare_undo(path) if path is not None else None
                if prepared is None:
                    self.jobDone.emit(title, "Возвращать нечего: журнал пуст или последний сеанс ничего не изменил",
                                      True)
                    return
                sid, writes = prepared
                plan, what, undoes = W.plan_write(writes, allowed_tier=self._write_tier), f"window undo {sid}", sid
            else:
                prof = snap_prof if snap_prof is not None else PR.PROFILES.get(job)
                if prof is None:
                    raise W.WriteError(f"профиль не найден: {job!r}")
                plan = W.plan_write(prof.items, allowed_tier=self._write_tier)
                what, undoes = f"window profile {prof.name}", None
        except W.WriteError as e:
            self.jobDone.emit(title, f"{title}: не записано — {e}", False)
            return
        extra = tuple(dict.fromkeys(w.param.addr for w in plan.targets if w.param.addr not in R.DSP_NODES))
        t_start = self._mono()
        self._apply_plan(plan, what, undoes=undoes, title=title, extra_addrs=extra)
        if self._plan is not None:
            self._plan.delay_mute(self._mono() - t_start)

    def _apply_plan(self, plan, what: str, *, undoes: str | None = None, title: str = "",
                    trim: float | None = None, extra_addrs: tuple[int, ...] = (), is_patch: bool = False) -> None:
        """ЕДИНСТВЕННОЕ место окна, где зовётся `write.apply` (сторож: tests/test_safety.py, класс Window): ручка MIC
        (`trim`), профиль и возврат (`title`). Тот же путь, что у `sc3 set|profile apply|undo --write`: белый список,
        эфир (OBS спрашивается заново перед сеансом и перед каждым кадром — `_live_before_acp`), verify и типы узлов,
        снимок «до», кадры по одному с чтением назад, откат при расхождении, журнал `writes.jsonl` (`sc3 undo` его
        видит). Темп общий с опросом: каждое обращение сеанса к SC3 ждёт свой слот (`Sc3.pace` → `_pace`) — вместе с
        опросом не больше одного обращения за 0,5 с. «Стоп» (`request_stop`) — перед следующим кадром: стоп и откат
        записанного в этом сеансе; эфир — стоп без отката (вернуть после эфира). Поток всё это время занят."""
        if why := self._write_unwanted():
            if trim is not None:
                self.trimDone.emit(trim, None, f"поправка MIC не записана: {why}")
            else:
                self.jobDone.emit(title, f"{title}: не записано — {why}", False)
            return
        with self._lock:
            if self._stop.is_set() or self._stop_req:
                if trim is not None:
                    self.trimDone.emit(trim, None, "поправка MIC не записана: остановлено до начала записи")
                else:
                    self.jobDone.emit(title, f"{title}: остановлено до начала записи", False)
                return
            self._in_apply = True
            self._stopping = False
        session = self._session
        total = self._frames(plan) if title else 0

        def step(op: str, n: int, written: int, param, back) -> None:
            if op == "rollback":
                with self._lock:
                    self._stopping = True
            if not title:
                return
            if back is not None and param.addr in self._plan.nodes:   # прочитано назад — это чтение узла
                vals = list(self._plan.nodes[param.addr])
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
                    self._plan.nodes[param.addr] = tuple(vals)
                    update = {"nodes": {param.addr: tuple(vals)}}
                    if param.addr == R.MIC_TRIM:
                        update["mic_trim"] = R.mic_trim(vals)
                    self.polled.emit(update)
            if op == "rollback":
                self.writeProgress.emit(f"{title} — откат", n, written)
            else:
                self.writeProgress.emit(title, n, max(total, n))

        journal = ProgressJournal(self._core.journal_path(), what=what, undoes=undoes, step=step)
        if title:
            self.writeProgress.emit(title, 0, total)
        session.pace = self._pace
        res, err = None, None
        try:
            res = W.apply(session, plan, live=self._live_before_acp, guard=poll.WriteGuard(self._guard),
                          journal=journal, clock=self._mono, sleep=self._sleep,
                          allowed_tier=self._write_tier, cpu_ceiling_pct=self._cpu_ceiling_pct,
                          ram_ceiling_pct=self._ram_ceiling_pct, batch_verify=True)
        except (WriteStopped, W.WriteRefused, W.WriteError) as e:
            err = e
        except Exception as e:  # noqa: BLE001 — сбой транспорта и прочее: показать, поток жив
            log.warning("запись (%s): %s", what, e)
            err = e
        finally:
            session.pace = None
            with self._lock:
                self._in_apply = False
                self._stopping = False
        if trim is not None:
            self._trim_result(trim, res, err)
        else:
            self._job_result(title, total, res, err, journal, undoes=undoes,
                             extra_addrs=extra_addrs, is_patch=is_patch)
        self._update_poll()  # эфир, увиденный перед кадром, закрывает SC3 сразу, а не на тике статуса

    def _frames(self, plan) -> int:
        """Сколько кадров займёт план по прочитанным узлам (для «12 из 24»); 0 — не знаем."""
        try:
            return len(W.plan_write(plan.targets, self._plan.nodes_state(), allowed_tier=self._write_tier).writes)
        except W.WriteError:
            return 0

    def _trim_result(self, db: float, res, err) -> None:
        if err is None:
            back = next((d.readback for d in res.done if d.write.param.key == "mic.trim"), None)
            if back is None:  # писать было нечего: в SC3 уже так
                back = W.target("mic.trim", db).value
            update = {"mic_trim": R.mic_trim([0, 0, back]), "read_at": time.time()}
            if R.MIC_TRIM in self._plan.nodes:
                vals = list(self._plan.nodes[R.MIC_TRIM])
                vals[2] = back
                self._plan.nodes[R.MIC_TRIM] = tuple(vals)
                update["nodes"] = {R.MIC_TRIM: tuple(vals)}
            self.polled.emit(update)
            self.trimDone.emit(db, update["mic_trim"], "")
            return
        # не записано: ждущие значения — мимо, поправку — перечитать (ручка вернётся к прочитанному)
        self._trim_want = None
        self._trim_since = self._mono()
        if not isinstance(err, W.WriteRefused) and self._plan is not None:
            self._plan.retry(R.MIC_TRIM)
        self.trimDone.emit(db, None, f"поправка MIC не записана: {err}")

    def _job_result(self, title: str, total: int, res, err, journal: W.Journal, *, undoes: str | None = None,
                    extra_addrs: tuple[int, ...] = (), is_patch: bool = False) -> None:
        """Итог профиля или возврата — в шапку; узлы — перечитать по одному на слот (ящик и подпись профиля)."""
        if self._plan is not None:
            self._plan.reread(R.DSP_NODES)
        if extra_addrs:
            with self._lock:
                existing = set(self._section_queue)
                for addr in extra_addrs:
                    pair = ("refresh", addr)
                    if pair not in existing:
                        self._section_queue.append(pair)
                        existing.add(pair)
        if err is None:
            if undoes is not None and not res.skipped:
                written, sid = self._journal_info()
                self.polled.emit({"undo_sid": undoes, "written": written, "written_sid": sid})
            n = len(res.done)
            note = f"{title}: записано кадров — {n}" if n else f"{title}: писать нечего — в SC3 уже так"
            if res.skipped:
                note += "; пропущено (меняли с панели): " + ", ".join(w.param.key for w in res.skipped)
            self.jobDone.emit(title, note, True)
            return
        if is_patch:
            with self._lock:
                self._patch_want.clear()
            self._patch_since = self._mono()
        wrote = sum(1 for e in journal.entries if e.get("op") == "write")
        if isinstance(err, WriteStopped):
            back = sum(1 for e in journal.entries if e.get("op") == "rollback" and e.get("ok"))
            note = (f"{title}: остановлено — ничего не записано" if not wrote
                    else f"{title}: остановлено — записанное в этом сеансе ({wrote}) возвращено" if back == wrote
                    else f"{title}: остановлено, но вернуть удалось не всё — выдерни USB для полного сброса (вне эфира)")
        elif isinstance(err, W.WriteRefused):
            done = len(err.done)
            note = (f"{title}: остановлено — {err}; записано {done} из {total or '?'}, "
                    "вернуть после эфира: «Вернуть как было»" if done else f"{title}: не записано — {err}")
        else:
            note = f"{title}: не записано — {err}"
        self.jobDone.emit(title, note, False)

    def _live_before_acp(self) -> Live:
        """Статус эфира для `write.apply`: сначала дождаться своего слота, потом спросить OBS заново — ответ свежий
        прямо перед обращением к SC3 (правило 3), а не до паузы. Здесь же — «Стоп»: один раз за сеанс, чтобы
        откат (он тоже спрашивает эфир) шёл до конца."""
        self._wait_slot()
        with self._lock:
            stop_now = self._stop.is_set() and not self._stopping
            if stop_now:
                self._stopping = True
        if stop_now:
            raise WriteStopped("остановлено из окна")
        return self._live_status()[0]

    def _wait_slot(self) -> None:
        left = self._last + poll.POLL_INTERVAL - self._mono()
        if left > 0:
            if self._stopping:
                self._sleep(left)
            else:
                self._stop.wait(left / self._time_scale)

    def _pace(self) -> None:
        """`Sc3.pace` на время сеанса записи: обращение к SC3 — не раньше 0,5 с после прошлого (чтения опроса или
        обращения записи), слот отмечается в гварде так же, как чтение опроса."""
        self._wait_slot()
        self._guard.mark_poll()
        self._last = self._mono()


class AudioWorker(QObject):
    """Поток «sc3-audio»: PipeWire. SC3 по ACP отсюда не трогается."""

    nodesSeen = Signal(bool)
    nodesInfoSeen = Signal(object)        # Sc3Nodes | None
    muteSeen = Signal(object)             # bool | None
    muteFailed = Signal(str)
    peaksSeen = Signal(object, object)    # dBFS в ПК, из ПК (None — нет данных)
    doubleProcessingSeen = Signal(bool)   # найден ли внешний фильтр PipeWire из config.pipewire

    def __init__(self, core: Core, companion_node: str = "", warn_double: bool = True) -> None:
        super().__init__()
        self._core = core
        self._nodes = None
        self._meter = None
        self._meter_wanted = False
        self._companion_node = companion_node
        self._warn_double = bool(warn_double)
        self._filter_present = False
        if isinstance(core, RealCore):
            from opensc3 import pipewire
            self._find_filter = pipewire.find_node_by_name
        else:
            self._find_filter = getattr(core, "find_node_by_name", None)
        self._slow: QTimer | None = None
        self._fast: QTimer | None = None
        self._shutting_down = False
        self._last_rescan = -math.inf

    def _cleanup_timers(self) -> None:
        for attr in ("_slow", "_fast"):
            t = getattr(self, attr)
            if t is not None:
                t.stop()
                t.deleteLater()
                setattr(self, attr, None)

    @Slot()
    def init(self) -> None:
        self._cleanup_timers()
        self._shutting_down = False
        self._slow = QTimer(self)
        self._slow.setInterval(int(AUDIO_INTERVAL * 1000))
        self._slow.timeout.connect(self._tick)
        self._slow.start()
        self._fast = QTimer(self)
        self._fast.setInterval(1000 // METER_HZ)
        self._fast.timeout.connect(self._tick_meter)
        self._scan()

    @Slot()
    def shutdown(self) -> None:
        self._shutting_down = True
        self._cleanup_timers()
        self._stop_meter()

    @Slot()
    def _shutdown_and_quit(self) -> None:
        self.shutdown()
        self.deleteLater()
        if (t := QThread.currentThread()) is not None:
            t.quit()

    def _scan(self) -> None:
        if self._shutting_down:
            return
        try:
            nodes = self._core.find_sc3()
        except Exception as e:  # noqa: BLE001
            log.warning("PipeWire: %s", e)
            nodes = None
        if nodes != self._nodes:
            self._nodes = nodes
            self.nodesSeen.emit(nodes is not None)
            self.nodesInfoSeen.emit(nodes)
            self._restart_meter()
        self._read_mute()
        self._check_filter_node()

    def _check_filter_node(self) -> None:
        present = False
        if self._warn_double and self._companion_node and self._find_filter is not None:
            try:
                present = bool(self._find_filter(self._companion_node))
            except Exception as e:  # noqa: BLE001
                log.warning("PipeWire фильтр: %s", e)
                present = False
        if present != self._filter_present:
            self._filter_present = present
            self.doubleProcessingSeen.emit(present)

    @Slot(str, bool)
    def set_filter_config(self, node_name: str, warn: bool) -> None:
        self._companion_node = str(node_name)
        self._warn_double = bool(warn)
        self._check_filter_node()

    def _read_mute(self) -> bool | None:
        if self._nodes is None:
            self.muteSeen.emit(None)
            return None
        try:
            mute = self._core.get_mute(self._nodes)
        except Exception as e:  # noqa: BLE001
            log.warning("PipeWire mute: %s", e)
            mute = None
        self.muteSeen.emit(mute)
        return mute

    def _tick(self) -> None:
        if self._shutting_down:
            return
        if self._nodes is None:
            self._scan()        # SC3 ещё не появился в PipeWire
        elif self._read_mute() is None:   # PipeWire мог перезапуститься (старые id умерли)
            now = time.monotonic()
            if now - self._last_rescan >= PW_RESCAN_COOLDOWN:
                self._last_rescan = now
                self._scan()
        self._check_filter_node()

    @Slot()
    def rescan(self) -> None:
        """После события hotplug: PipeWire заводит узлы не сразу — посмотреть сейчас и ещё дважды."""
        self._scan()
        QTimer.singleShot(1500, self, self._scan)
        QTimer.singleShot(4000, self, self._scan)

    @Slot(bool)
    def set_mute(self, muted: bool) -> None:
        if self._nodes is None:
            self.muteFailed.emit("SC3 нет в PipeWire — заглушить нечего")
            return
        try:
            self._core.set_mute(self._nodes, muted)
        except Exception as e:  # noqa: BLE001
            self.muteFailed.emit(f"PipeWire: {e}")
        self._read_mute()

    @Slot(bool)
    def set_meter(self, wanted: bool) -> None:
        self._meter_wanted = wanted
        self._restart_meter()

    def _stop_meter(self) -> None:
        if self._meter is not None:
            try:
                self._meter.stop()
            except Exception as e:  # noqa: BLE001
                log.warning("уровни: %s", e)
            self._meter = None

    def _restart_meter(self) -> None:
        self._stop_meter()
        if self._fast is not None:
            self._fast.stop()
        if self._meter_wanted and self._nodes is not None:
            try:
                self._meter = self._core.meter(self._nodes)
                self._meter.start()
                self._fast.start()
            except Exception as e:  # noqa: BLE001
                log.warning("уровни: %s", e)
                self._meter = None
        self.peaksSeen.emit(None, None)

    def _tick_meter(self) -> None:
        try:
            a, b = self._meter.peaks()
        except Exception as e:  # noqa: BLE001
            log.warning("уровни: %s", e)
            self._restart_meter()
            return
        self.peaksSeen.emit(a, b)


def _prop(name: str, kind, notify):
    """Свойство QML только для чтения из словаря `_props` (имена — как в DemoState.qml)."""
    return Property(kind, lambda self: self._props[name], notify=notify)


class Backend(QObject):
    """Объект `sc3` для QML (той же формы, что design/panel/scenes/DemoState.qml) и источник состояния трея."""

    stateChanged = Signal()
    panelChanged = Signal()
    dspChanged = Signal()
    profileChanged = Signal()
    profileActionChanged = Signal()
    driftChanged = Signal()
    writeHistoryChanged = Signal()
    writeChanged = Signal()
    settingsChanged = Signal()
    levelsChanged = Signal()
    rtaChanged = Signal()
    voiceCheckChanged = Signal()
    clockChanged = Signal()
    appStateChanged = Signal(object)      # AppState — трею и всем, кто живёт в Python

    _readRequest = Signal(str)
    _visibleRequest = Signal(bool)
    _pollRefresh = Signal()
    _muteRequest = Signal(bool)
    _meterRequest = Signal(bool)
    _rescanRequest = Signal()
    _audioCfgRequest = Signal(str, bool)
    _trimRequest = Signal(float, float)   # дБ, монотонные часы просьбы
    _patchRequest = Signal(object, float)  # list[(key, val)], монотонные часы просьбы
    _writeEnabledRequest = Signal(bool)
    _writeTierRequest = Signal(str)
    _budgetRequest = Signal(float, float)
    _jobRequest = Signal(str)             # slug профиля или UNDO
    _sectionRequest = Signal(str)         # секция ящика для ленивого чтения
    # IPC-режим (sc3d): сигналы из фоновых потоков в главный поток Qt
    _ipcHello = Signal(object)
    _ipcEvent = Signal(str, object)
    _ipcConnected = Signal(bool)
    _ipcActionError = Signal(str)
    _ipcCallback = Signal(object)
    _ipcProfiles = Signal(object)
    _ipcConfig = Signal(object)
    _ipcNote = Signal(str)

    # --- свойства для QML: SC3
    link = _prop("link", str, panelChanged)
    connected = _prop("connected", bool, panelChanged)
    firmware = _prop("firmware", str, panelChanged)
    faderMic = _prop("faderMic", float, panelChanged)
    faderLineIn = _prop("faderLineIn", float, panelChanged)
    faderHeadphone = _prop("faderHeadphone", float, panelChanged)
    faderLineOut = _prop("faderLineOut", float, panelChanged)
    muteMic = _prop("muteMic", bool, panelChanged)
    muteLineIn = _prop("muteLineIn", bool, panelChanged)
    muteLineOut = _prop("muteLineOut", bool, panelChanged)
    micMonitor = _prop("micMonitor", bool, panelChanged)
    phantom = _prop("phantom", bool, panelChanged)
    electricKey = _prop("electricKey", str, panelChanged)
    voice = _prop("voice", str, panelChanged)
    customLit = _prop("customLit", str, panelChanged)
    trimMic = _prop("trimMic", float, panelChanged)            # просьба ручки, пока не подтверждена; потом — чтение
    trimMicPending = _prop("trimMicPending", bool, panelChanged)  # значение ручки ещё пишется
    trimLineIn = _prop("trimLineIn", float, panelChanged)
    writeEnabled = _prop("writeEnabled", bool, settingsChanged)   # предохранитель «Разрешить запись в SC3»
    writeTier = _prop("writeTier", str, settingsChanged)          # off | dsp_safe | dsp_full
    lang = _prop("lang", str, settingsChanged)                    # ru | en
    config = _prop("config", "QVariantMap", settingsChanged)
    unknown = _prop("unknown", "QVariantMap", panelChanged)
    guess = _prop("guess", "QVariantMap", panelChanged)   # клавиша горит по догадке (Channel.muted_guess)
    dsp = _prop("dsp", "QVariantMap", dspChanged)
    dspLoadPct = _prop("dspLoadPct", int, dspChanged)
    dspRamPct = _prop("dspRamPct", int, dspChanged)
    lastPoll = _prop("lastPoll", str, panelChanged)
    acpNote = _prop("acpNote", str, panelChanged)
    busy = _prop("busy", bool, panelChanged)
    polling = _prop("polling", bool, panelChanged)     # идёт лёгкий опрос: данные в реальном времени
    doubleProcessingWarning = _prop("doubleProcessingWarning", bool, panelChanged)
    daemonConnected = _prop("daemonConnected", bool, panelChanged)
    # PipeWire
    audioPresent = _prop("audioPresent", bool, panelChanged)
    pipewireMute = _prop("pipewireMute", bool, panelChanged)
    levelIn = _prop("levelIn", float, levelsChanged)
    levelOut = _prop("levelOut", float, levelsChanged)
    # OBS
    live = _prop("live", str, panelChanged)
    onAir = _prop("onAir", bool, panelChanged)
    frozen = _prop("frozen", bool, panelChanged)
    onAirTime = _prop("onAirTime", str, clockChanged)
    # профили и голоса
    profile = _prop("profile", str, profileChanged)            # подпись: «Подкаст» | «заводской» | «свой» | «»
    profiles = _prop("profiles", "QVariantList", profileChanged)  # меню профиля: [{name, note, action, enabled, active}]
    voices = _prop("voices", "QVariantList", profileChanged)
    profileErrors = _prop("profileErrors", "QVariantMap", profileChanged)
    factoryAvailable = _prop("factoryAvailable", bool, profileChanged)
    abActive = _prop("abActive", bool, profileChanged)
    profileHint = _prop("profileHint", str, profileChanged)    # почему пункты меню неактивны («» — активны)
    profileActionStatus = _prop("profileActionStatus", str, profileActionChanged)
    profileActionError = _prop("profileActionError", str, profileActionChanged)
    drift = _prop("drift", bool, driftChanged)
    driftProfile = _prop("driftProfile", str, driftChanged)
    canUndo = _prop("canUndo", bool, writeHistoryChanged)
    undoSummary = _prop("undoSummary", str, writeHistoryChanged)
    writeHistory = _prop("writeHistory", "QVariantList", writeHistoryChanged)
    # идущая запись профиля/возврата: «Подкаст: 12 из 24» и «Стоп»
    writeTitle = _prop("writeTitle", str, writeChanged)      # «» — записи нет
    writeDone = _prop("writeDone", int, writeChanged)
    writeTotal = _prop("writeTotal", int, writeChanged)     # 0 — сколько всего, неизвестно
    # RTA-анализатор спектра, тест голоса (5 с в RAM) и URL OBS-оверлея
    rtaEnabled = _prop("rtaEnabled", bool, rtaChanged)
    rtaBins = _prop("rtaBins", "QVariantList", rtaChanged)
    voiceCheckState = _prop("voiceCheckState", str, voiceCheckChanged)
    voiceCheckProgress = _prop("voiceCheckProgress", float, voiceCheckChanged)
    voiceCheckHasClip = _prop("voiceCheckHasClip", bool, voiceCheckChanged)
    voiceCheckNote = _prop("voiceCheckNote", str, voiceCheckChanged)
    overlayUrl = _prop("overlayUrl", str, settingsChanged)

    _DSP_KEYS = frozenset({"dsp", "dspLoadPct", "dspRamPct"})
    _PROFILE_KEYS = frozenset({
        "profile", "profiles", "profileHint", "factoryAvailable", "voices", "profileErrors", "abActive",
    })
    _PROFILE_ACTION_KEYS = frozenset({"profileActionStatus", "profileActionError"})
    _DRIFT_KEYS = frozenset({"drift", "driftProfile"})
    _WRITE_HISTORY_KEYS = frozenset({"canUndo", "undoSummary", "writeHistory"})
    _WRITE_KEYS = frozenset({"writeTitle", "writeDone", "writeTotal"})
    _SETTINGS_KEYS = frozenset({"writeEnabled", "writeTier", "lang", "config", "overlayUrl"})
    _LEVEL_KEYS = frozenset({"levelIn", "levelOut"})
    _CLOCK_KEYS = frozenset({"onAirTime"})
    _PANEL_KEYS = frozenset({
        "link", "connected", "firmware", "faderMic", "faderLineIn", "faderHeadphone", "faderLineOut",
        "muteMic", "muteLineIn", "muteLineOut", "micMonitor", "phantom", "electricKey", "voice", "customLit",
        "trimMic", "trimMicPending", "trimLineIn", "unknown", "guess", "lastPoll", "acpNote", "busy", "polling",
        "audioPresent", "pipewireMute", "live", "onAir", "frozen", "doubleProcessingWarning", "daemonConnected",
    })

    def __init__(self, core: Core, parent: QObject | None = None, *, live_interval: float = LIVE_INTERVAL,
                 full_set_first: bool = True, use_daemon: bool | None = None,
                 socket_path: Path | None = None) -> None:
        super().__init__(parent)
        self._core = core
        self._is_real = isinstance(core, RealCore)
        self._live_interval = live_interval
        self._full_set_first = full_set_first
        self._socket_path = ipc.default_socket_path() if socket_path is None else Path(socket_path)
        self._mono = getattr(core, "clock", time.monotonic)
        self._continuous = bool(core.continuous_polling)
        self._visible = False
        self._polling = False
        self._state = AppState()            # эфир UNKNOWN до первого ответа OBS — всё под замком
        self._probe_link = Link.DISCONNECTED
        self._busy = False
        self._read_pending = False
        self._note_is_live = False
        self._sticky_note = ""              # предупреждение о частичной записи в эфире — держим до сброса/записи
        self._levels = (0.0, 0.0)
        self._levels_t = self._mono()
        self._pw_nodes = None
        self._rta_enabled = False
        self._rta_bins: list[float] = []
        self._rta = None
        self._voice_check = None
        self._vc_state = "idle"
        self._vc_progress = 0.0
        self._vc_has_clip = False
        self._vc_note = ""
        self._settings = core.settings()
        # Изолированные хранилища в памяти для подделки/тестов (никаких записей в ~/.config/opensc3/)
        self._mem_cfg = C.Config()
        self._mem_profiles: dict[str, PR.Profile] = {}
        self._mem_voices: dict[str, PR.Profile] = {}
        self._mem_baseline: dict | None = None
        self._cfg = self._load_cfg()
        self._lang = self._cfg.ui.language
        self._write_tier = self._cfg.safety.write_tier
        self._write_enabled = self._write_tier != "off"
        self._trim_target: float | None = None   # значение ручки MIC, ещё не подтверждённое чтением назад
        self._progress: tuple[str, int, int] = ("", 0, 0)   # запись профиля: заголовок, сделано, всего
        self._blocks: dict[int, bytes] = {}      # лениво прочитанные блоки 0x06/0x07/0x08 (и 0x02 в IPC)
        self._dsp_load_pct = -1
        self._dsp_ram_pct = -1
        self._filter_present = False
        self._daemon_double_processing = False
        self._daemon_profile_label = ""
        self._daemon_connected = False
        self._active_profile_slug = ""
        self._pending_profile_slug = ""
        self._active_voice_slug = ""
        self._ab_active = False
        self._drift = False
        self._drift_profile = ""
        self._daemon_drift = False
        self._drift_dismissed = False
        self._can_undo = False
        self._undo_summary = ""
        self._write_history: list[dict] = []
        self._profile_action_status = ""
        self._profile_action_error = ""
        # Кэш профилей, голосов, ошибок и заводского снимка (никакого дискового I/O на тиках опроса!)
        self._factory_profile: PR.Profile | None = None
        self._factory_available = False
        self._user_profiles: dict[str, PR.Profile] = {}
        self._user_voices: dict[str, PR.Profile] = {}
        self._daemon_profiles: list[PR.Profile] | None = None
        self._profile_errors: dict[str, str] = {}
        self._reload_profiles()
        # подпись профиля (poll.profile_label): чей набор в SC3 — пресета панели или записанный
        self._base_mode = poll.BASE_CONNECT
        self._base: dict | None = None        # узлы пресета (BASE_KNOWN)
        self._base_new: dict = {}             # собираются после нажатия кнопки (BASE_PRESET)
        self._fresh_nodes: set[int] = set()   # узлы, прочитанные в текущей сессии опроса
        self._written: dict | None = None     # что оставил последний сеанс журнала (от рабочего потока)
        self._written_sid: str | None = None  # id того сеанса журнала
        # Режим IPC sc3d: авто-включение только для RealCore при доступном сокете
        if use_daemon is None:
            self._use_daemon = self._probe_daemon() if self._is_real else False
        else:
            self._use_daemon = bool(use_daemon)
        self._ipc_stop = threading.Event()
        self._ipc_resub = threading.Event()
        self._ipc_stream: ipc.EventStream | None = None
        self._ipc_event_thread: threading.Thread | None = None
        self._ipc_cmd_thread: threading.Thread | None = None
        self._ipc_cmd_queue: queue.Queue = queue.Queue()
        self._ipc_stream_lock = threading.Lock()
        self._daemon_patch_buf: dict[str, object] = {}
        self._daemon_patch_timer = QTimer(self)
        self._daemon_patch_timer.setSingleShot(True)
        self._daemon_patch_timer.setInterval(0)
        self._daemon_patch_timer.timeout.connect(self._flush_daemon_patch)
        self._ipcHello.connect(self._on_ipc_hello)
        self._ipcEvent.connect(self._on_ipc_event)
        self._ipcConnected.connect(self._on_ipc_connected)
        self._ipcActionError.connect(self._on_ipc_action_error)
        self._ipcCallback.connect(self._run_ipc_callback, Qt.ConnectionType.QueuedConnection)
        self._ipcProfiles.connect(self._apply_ipc_profiles)
        self._ipcConfig.connect(self._apply_cfg_from_daemon)
        self._ipcNote.connect(lambda msg: self._set_note(msg, live=False))

        if not self._use_daemon:
            self._refresh_write_history_local(publish=False)
        self._props = self._compute()
        self._started = False
        self._control_thread: QThread | None = None
        self._control: ControlWorker | None = None
        self._audio_thread: QThread | None = None
        self._audio: AudioWorker | None = None
        if not self._use_daemon:
            self._build_workers()

        self._clock = QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self._on_clock)
        self._note_timer = QTimer(self)
        self._note_timer.setSingleShot(True)
        self._note_timer.setInterval(NOTE_HOLD_MS)
        self._note_timer.timeout.connect(self._clear_transient_note)
        self._rta_timer = QTimer(self)
        self._rta_timer.setInterval(1000 // 15)
        self._rta_timer.timeout.connect(self._tick_rta)
        self._vc_timer = QTimer(self)
        self._vc_timer.setInterval(100)
        self._vc_timer.timeout.connect(self._tick_voice_check)

    def _probe_daemon(self) -> bool:
        try:
            with ipc.IpcClient(self._socket_path, timeout=0.5) as client:
                res = client.ping(timeout=0.5)
                return bool(res and res.get("ok"))
        except (ipc.IpcUnavailable, ipc.IpcError, OSError, TimeoutError):
            return False

    def _build_workers(self) -> None:
        self._control_thread = QThread(self)
        self._control_thread.setObjectName("sc3-control")
        self._control = ControlWorker(
            self._core,
            self._live_interval,
            self._full_set_first,
            self._write_enabled,
            write_tier=self._write_tier,
            cpu_ceiling_pct=self._cfg.safety.cpu_ceiling_pct,
            ram_ceiling_pct=self._cfg.safety.ram_ceiling_pct,
        )
        self._control.moveToThread(self._control_thread)
        self._control_thread.started.connect(self._control.init)
        self._control.probed.connect(self._on_probed)
        self._control.liveSeen.connect(self._on_live)
        self._control.readStarted.connect(self._on_read_started)
        self._control.readDone.connect(self._on_read_done)
        self._control.readRefused.connect(self._on_read_refused)
        self._control.polled.connect(self._on_polled)
        self._control.pollChanged.connect(self._on_poll_changed)
        self._control.trimDone.connect(self._on_trim_done)
        self._control.jobDone.connect(self._on_job_done)
        self._control.writeProgress.connect(self._on_write_progress)
        self._control.blockRead.connect(self._on_block_read)
        self._control.dspMetrics.connect(self._on_dsp_metrics)
        self._readRequest.connect(self._control.read)
        self._visibleRequest.connect(self._control.set_visible)
        self._pollRefresh.connect(self._control.refresh_poll)
        self._trimRequest.connect(self._control.want_trim)
        self._patchRequest.connect(self._control.want_patch)
        self._writeEnabledRequest.connect(self._control.set_write_enabled)
        self._writeTierRequest.connect(self._control.set_write_tier)
        self._budgetRequest.connect(self._control.set_budget_ceilings)
        self._jobRequest.connect(self._control.want_job)
        self._sectionRequest.connect(self._control.want_section)

        self._audio_thread = QThread(self)
        self._audio_thread.setObjectName("sc3-audio")
        self._audio = AudioWorker(
            self._core,
            companion_node=self._cfg.pipewire.companion_filter_node,
            warn_double=self._cfg.pipewire.warn_double_processing,
        )
        self._audio.moveToThread(self._audio_thread)
        self._audio_thread.started.connect(self._audio.init)
        self._audio.nodesSeen.connect(self._on_nodes)
        self._audio.nodesInfoSeen.connect(self._on_nodes_info)
        self._audio.muteSeen.connect(self._on_mute)
        self._audio.muteFailed.connect(self._on_mute_failed)
        self._audio.peaksSeen.connect(self._on_peaks)
        self._audio.doubleProcessingSeen.connect(self._on_filter_node)
        self._muteRequest.connect(self._audio.set_mute)
        self._meterRequest.connect(self._audio.set_meter)
        self._rescanRequest.connect(self._audio.rescan)
        self._audioCfgRequest.connect(self._audio.set_filter_config)

    # --- жизнь ----------------------------------------------------------------------------------------

    @property
    def state(self) -> AppState:
        return self._state

    def start(self) -> None:
        """Запустить потоки (либо клиент IPC sc3d, либо встроенные воркеры)."""
        if self._started:
            return
        self._started = True
        if self._use_daemon:
            self._ipc_stop.clear()
            self._ipc_resub.clear()
            self._ipc_cmd_queue = queue.Queue()
            self._ipc_event_thread = threading.Thread(
                target=self._ipc_event_loop, name="sc3-ipc-events", daemon=True,
            )
            self._ipc_cmd_thread = threading.Thread(
                target=self._ipc_cmd_loop, name="sc3-ipc-cmd", daemon=True,
            )
            self._ipc_event_thread.start()
            self._ipc_cmd_thread.start()
            self._clock.start()
            return
        if self._control is None or self._audio is None:
            self._build_workers()
        self._control_thread.start()
        self._audio_thread.start()
        self._visibleRequest.emit(self._visible)
        self._meterRequest.emit(self._visible)
        self._clock.start()
        if not self._polls():  # видимое окно опрашивает само, полный набор пачкой ему не нужен
            self._request_read(WHY_START)

    def _polls(self) -> bool:
        """Сейчас SC3 читает лёгкий опрос (а не наборы по событию)."""
        return self._continuous and self._visible

    def stop(self) -> None:
        """Остановить потоки (выход из приложения) без вечной блокировки UI и SIGABRT: асинхронный `shutdown`,
        ожидание завершения с потолком (дольше — если идёт откат), очистка воркеров в их потоках."""
        self._daemon_patch_timer.stop()
        self._daemon_patch_buf.clear()
        self._clock.stop()
        self._note_timer.stop()
        self._stop_rta()
        self._stop_voice_check()
        if self._use_daemon:
            self._ipc_stop.set()
            self._ipc_resub.set()
            with self._ipc_stream_lock:
                stream, self._ipc_stream = self._ipc_stream, None
            if stream is not None:
                stream.close()
            self._ipc_cmd_queue.put(None)
            for thread in (self._ipc_event_thread, self._ipc_cmd_thread):
                if thread is not None and thread.is_alive():
                    thread.join(timeout=2.0)
            self._ipc_event_thread = None
            self._ipc_cmd_thread = None
            self._daemon_connected = False
            self._polling = False
            self._started = False
            return
        rolling = self._control is not None and (self._control.is_rolling_back() or bool(self._progress[0]))
        if self._control is not None:
            self._control.request_stop()
        pairs = ((self._control, self._control_thread), (self._audio, self._audio_thread))
        for worker, thread in pairs:
            if worker is not None and thread is not None and thread.isRunning():
                QMetaObject.invokeMethod(worker, "_shutdown_and_quit", Qt.ConnectionType.QueuedConnection)
        deadline = time.monotonic() + (20.0 if rolling else 3.0)
        for _worker, thread in pairs:
            if thread is None:
                continue
            while thread.isRunning() and time.monotonic() < deadline:
                if thread.wait(20):
                    break
                if QCoreApplication.instance() is not None:
                    QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 10)
            if thread.isRunning():
                log.warning("поток %s не остановился", thread.objectName())
                thread.setParent(None)  # не допустить SIGABRT при уничтожении QThread
        # Если потоки остановились — ссылки очищаются (повторный start() создаст свежие воркеры без дублей).
        if self._control_thread is None or not self._control_thread.isRunning():
            self._control = None
            self._control_thread = None
        if self._audio_thread is None or not self._audio_thread.isRunning():
            self._audio = None
            self._audio_thread = None
        self._polling = False
        self._started = False

    def set_window_visible(self, visible: bool) -> None:
        """Окно показали/спрятали: уровни и опрос SC3 нужны только видимому окну (скрыли — SC3 закрывается)."""
        visible = bool(visible)
        if visible == self._visible and self._use_daemon:
            return
        self._visible = visible
        if self._use_daemon:
            self._ipc_resub.set()
            with self._ipc_stream_lock:
                stream = self._ipc_stream
            if stream is not None:
                stream.close()
            if not visible:
                self._stop_rta()
                self._levels = (0.0, 0.0)
                self._props["levelIn"], self._props["levelOut"] = (0.0, 0.0)
                self.levelsChanged.emit()
            else:
                self._sync_rta()
            return
        self._meterRequest.emit(visible)
        self._visibleRequest.emit(visible)
        self._sync_rta()
        if visible and not self._continuous:
            self._request_read(WHY_SHOW)

    # --- хранилища config / profiles / factory (диск на RealCore, память на FakeCore) -----------------

    def _load_cfg(self) -> C.Config:
        if hasattr(self._core, "config_override"):
            return self._core.config_override
        if self._is_real:
            return C.load_config()
        return self._mem_cfg

    def _save_cfg(self, cfg: C.Config) -> None:
        if hasattr(self._core, "config_override"):
            self._core.config_override = cfg
        elif self._is_real:
            C.save_config(cfg)
        else:
            self._mem_cfg = cfg

    def _profile_store(self, kind: str = "profile") -> dict[str, PR.Profile]:
        attr = "voice_store" if kind == "voice" else "profile_store"
        if hasattr(self._core, attr):
            return getattr(self._core, attr)
        return self._mem_voices if kind == "voice" else self._mem_profiles

    def _load_baseline(self) -> dict | None:
        if hasattr(self._core, "baseline_override"):
            return self._core.baseline_override
        if self._is_real:
            return F.load_baseline()
        return self._mem_baseline

    def _save_baseline(self, nodes: Mapping[int, object]) -> None:
        if hasattr(self._core, "baseline_override"):
            clean = F._sanitize_int_nodes(nodes)
            self._core.baseline_override = {
                "firmware": P.V22_VERSION.hex(),
                "source": "gui_capture",
                "nodes": clean,
            }
        elif self._is_real:
            F.save_baseline(nodes, firmware=P.V22_VERSION.hex(), source="gui_capture")
        else:
            clean = F._sanitize_int_nodes(nodes)
            self._mem_baseline = {
                "firmware": P.V22_VERSION.hex(),
                "source": "gui_capture",
                "nodes": clean,
            }

    def _reload_profiles(self) -> None:
        tier = "dsp_full" if self._write_tier == "dsp_full" else "dsp_safe"
        if self._is_real and not hasattr(self._core, "profile_store"):
            baseline = self._load_baseline()
            self._factory_profile = F.factory_profile(baseline, tier=tier)
            self._factory_available = self._factory_profile is not None
            all_profs = PR.list_profiles(kind="profile", factory_profile=self._factory_profile)
            self._user_profiles = {p.name: p for p in all_profs if not p.builtin and p.name not in PR.RESERVED_NAMES}
            all_voices = PR.list_profiles(kind="voice")
            self._user_voices = {v.name: v for v in all_voices if not v.builtin}
            prof_errs = PR.list_profile_errors(kind="profile")
            voice_errs = PR.list_profile_errors(kind="voice")
            self._profile_errors = {**prof_errs, **{f"voice/{k}": v for k, v in voice_errs.items()}}
        else:
            baseline = self._load_baseline()
            self._factory_profile = F.factory_profile(baseline, tier=tier)
            self._factory_available = self._factory_profile is not None
            self._user_profiles = dict(self._profile_store("profile"))
            self._user_voices = dict(self._profile_store("voice"))
            prof_errs = dict(getattr(self._core, "profile_errors_override", {}) or {})
            voice_errs = dict(getattr(self._core, "voice_errors_override", {}) or {})
            self._profile_errors = {**prof_errs, **{f"voice/{k}": v for k, v in voice_errs.items()}}

    def _lookup_profile(self, slug: str) -> PR.Profile | None:
        if self._daemon_profiles is not None:
            for p in self._daemon_profiles:
                if p.name == slug:
                    return p
        if slug in PR.PROFILES:
            return PR.PROFILES[slug]
        if slug == FACTORY:
            return self._factory_profile
        return self._user_profiles.get(slug)

    # --- IPC-режим (sc3d) -----------------------------------------------------------------------------

    def _desired_topics(self) -> list[str]:
        return list(ipc.ALL_TOPICS) if self._visible else list(ipc.DEFAULT_TOPICS)

    def _ipc_enqueue(
        self, method: str, params: dict | None = None, *, on_ok=None, on_err=None, error_prefix: str = ""
    ) -> None:
        self._ipc_cmd_queue.put((method, dict(params or {}), on_ok, on_err, error_prefix))

    @Slot(object)
    def _run_ipc_callback(self, fn: object) -> None:
        if callable(fn):
            fn()

    def _clear_trim_target(self) -> None:
        if self._trim_target is not None:
            self._trim_target = None
            self._publish()

    @Slot(str)
    def _on_ipc_action_error(self, msg: str) -> None:
        if self._trim_target is not None and (msg.startswith(PATCH_TITLE) or "params.patch" in msg):
            self._trim_target = None
        self._set_note(msg, live=False)

    def _ipc_cmd_loop(self) -> None:
        with ipc.IpcClient(self._socket_path, timeout=2.0) as client:
            while not self._ipc_stop.is_set():
                try:
                    item = self._ipc_cmd_queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                if item is None:
                    break
                method, params, on_ok, on_err, err_prefix = item
                try:
                    res = client.call(method, params)
                except (ipc.IpcError, ipc.IpcUnavailable, OSError, TimeoutError) as exc:
                    msg = f"{err_prefix}: {exc}" if err_prefix else str(exc)
                    if method == "params.patch":
                        self._ipcCallback.emit(self._clear_trim_target)
                    if on_err is not None:
                        self._ipcCallback.emit(lambda fn=on_err, e=exc: fn(e))
                    self._ipcActionError.emit(msg)
                    continue
                if on_ok is not None:
                    self._ipcCallback.emit(lambda fn=on_ok, r=res: fn(r))

    def _ipc_event_loop(self) -> None:
        while not self._ipc_stop.is_set():
            topics = self._desired_topics()
            self._ipc_resub.clear()
            try:
                with ipc.IpcClient(self._socket_path, timeout=2.0) as client:
                    hello = client.call("session.hello")
                    profs = client.call("profile.list")
                    snap = client.call("state.snapshot")
                self._ipcConnected.emit(True)
                self._ipcHello.emit({**(hello or {}), "profiles_resp": profs, "snapshot": snap})
                stream = ipc.EventStream(self._socket_path, topics=topics, timeout=0.2)
                with self._ipc_stream_lock:
                    self._ipc_stream = stream
                try:
                    while not self._ipc_stop.is_set() and not self._ipc_resub.is_set():
                        ev = stream.next(timeout=0.2)
                        if ev is None:
                            continue
                        self._ipcEvent.emit(str(ev.get("event", "")), ev.get("data"))
                finally:
                    with self._ipc_stream_lock:
                        if self._ipc_stream is stream:
                            self._ipc_stream = None
                    stream.close()
            except (ipc.IpcUnavailable, ipc.IpcError, OSError, TimeoutError) as exc:
                if self._ipc_stop.is_set():
                    break
                if self._ipc_resub.is_set():
                    continue
                log.info("sc3d IPC: %s", exc)
                self._ipcConnected.emit(False)
                self._ipc_stop.wait(1.0)

    def _on_ipc_connected(self, connected: bool) -> None:
        if connected == self._daemon_connected:
            return
        self._daemon_connected = connected
        if connected:
            self.refreshWriteHistory()
        else:
            self._polling = False
        self._publish()

    def _on_ipc_hello(self, payload: object) -> None:
        if not isinstance(payload, Mapping):
            return
        if isinstance(payload.get("config"), Mapping):
            self._apply_cfg_from_daemon(payload["config"])
        if isinstance(payload.get("profiles_resp"), Mapping):
            self._apply_ipc_profiles(payload["profiles_resp"])
        snap = payload.get("snapshot") if isinstance(payload.get("snapshot"), Mapping) else payload
        self._apply_ipc_snapshot(snap)

    def _apply_ipc_profiles(self, resp: object) -> None:
        if not isinstance(resp, Mapping):
            return

        def _parse_prof(entry: object) -> PR.Profile | None:
            if not isinstance(entry, Mapping):
                return None
            name = str(entry.get("name", ""))
            if not name:
                return None
            raw_items = entry.get("items") or []
            parsed_items = tuple(
                (str(pair[0]), pair[1])
                for pair in raw_items
                if isinstance(pair, (list, tuple)) and len(pair) == 2
            )
            return PR.Profile(
                name=name,
                title=str(entry.get("title", name)),
                items=parsed_items,
                notes=tuple(str(n) for n in (entry.get("notes") or ())),
                draft=bool(entry.get("draft", False)),
                description=str(entry.get("description", "")),
                tier=str(entry.get("tier", "dsp_safe")),
                builtin=bool(entry.get("builtin", False)),
            )

        profs = [p for entry in (resp.get("profiles") or []) if (p := _parse_prof(entry)) is not None]
        if "voices" in resp and isinstance(resp.get("voices"), list):
            voices = [v for entry in resp["voices"] if (v := _parse_prof(entry)) is not None]
            self._user_voices = {v.name: v for v in voices if not v.builtin and v.name not in PR.VOICE_PRESETS}
        self._daemon_profiles = profs
        prof_errs = dict(resp.get("errors") or {})
        voice_errs = dict(resp.get("voice_errors") or {})
        self._profile_errors = {**prof_errs, **{f"voice/{k}": v for k, v in voice_errs.items()}}
        self._factory_available = bool(resp.get("has_factory", False))
        self._factory_profile = next((p for p in profs if p.name == FACTORY), None)
        self._user_profiles = {p.name: p for p in profs if not p.builtin and p.name not in PR.RESERVED_NAMES}
        self._publish()

    def _apply_ipc_snapshot(self, data: Mapping) -> None:
        raw_state = data.get("state")
        if not isinstance(raw_state, Mapping):
            return
        try:
            st = ipc.deserialize_state(raw_state)
        except (ValueError, TypeError) as exc:
            log.warning("IPC state: %s", exc)
            return
        self._probe_link = st.sc3.link
        raw_pw = data.get("pipewire")
        if "pipewire" in data:
            if isinstance(raw_pw, Mapping):
                from opensc3.pipewire import Sc3Nodes
                new_nodes = Sc3Nodes(
                    source_id=raw_pw.get("source_id"),
                    source_name=raw_pw.get("source_name"),
                    sink_id=raw_pw.get("sink_id"),
                    sink_name=raw_pw.get("sink_name"),
                )
            else:
                new_nodes = None
            if new_nodes != self._pw_nodes:
                self._pw_nodes = new_nodes
                self._sync_rta()
        if st.live is Live.ON and self._vc_state != "idle":
            self._stop_voice_check(note=i18n.tr("mic.voice_check.live_blocked", self._lang))
        prev_active = self._active_profile_slug
        prev_label = self._daemon_profile_label
        self._daemon_double_processing = bool(data.get("double_processing", False))
        self._daemon_profile_label = str(data.get("profile_label", "") or "")
        if st.profile:
            self._active_profile_slug = st.profile
        else:
            self._active_profile_slug = ""
        if "drift" in data:
            raw_drift = bool(data.get("drift"))
            if raw_drift:
                if not self._daemon_drift:
                    self._drift_dismissed = False
                    self._drift_profile = prev_active or self._drift_profile or prev_label
                self._daemon_drift = True
                self._drift = not self._drift_dismissed
            else:
                self._daemon_drift = False
                self._drift_dismissed = False
                self._drift = False
                self._drift_profile = ""
        elif st.sc3.link is not Link.CONNECTED:
            self._daemon_drift = False
            self._drift_dismissed = False
            self._drift = False
            self._drift_profile = ""
        raw_blocks = data.get("section_blocks")
        if isinstance(raw_blocks, Mapping):
            new_blocks = dict(self._blocks)
            for k, entry in raw_blocks.items():
                if not isinstance(entry, Mapping):
                    continue
                hex_str = entry.get("hex")
                if not isinstance(hex_str, str):
                    continue
                try:
                    addr = int(str(k), 16) if str(k).lower().startswith("0x") else int(str(k))
                    new_blocks[addr] = bytes.fromhex(hex_str)
                except ValueError:
                    continue
            self._blocks = new_blocks
        dsp_metrics = data.get("dsp_metrics")
        if 0x02 in self._blocks:
            metrics = view.dsp_metrics(self._blocks[0x02])
            self._dsp_load_pct = _pct(metrics.get("cpuPct"))
            self._dsp_ram_pct = _pct(metrics.get("ramPct"))
        elif isinstance(dsp_metrics, Mapping):
            self._dsp_load_pct = _pct(dsp_metrics.get("cpuPct"))
            self._dsp_ram_pct = _pct(dsp_metrics.get("ramPct"))
        elif st.sc3.dsp_load is not None:
            self._dsp_load_pct = _pct(st.sc3.dsp_load * 100.0)
        elif st.sc3.link is not Link.CONNECTED:
            self._dsp_load_pct = -1
            self._dsp_ram_pct = -1
            self._blocks = {}
        circuit_open = bool(data.get("circuit_open", False))
        self._polling = (st.sc3.link is Link.CONNECTED and st.live is Live.OFF and not circuit_open)
        aj = data.get("active_job")
        if isinstance(aj, Mapping):
            title = str(aj.get("title", "") or aj.get("what", ""))
            total = int(aj.get("total", 0))
            if title and not self._progress[0]:
                self._progress = (title, 0, total)
        elif aj is None and self._progress[0]:
            self._progress = ("", 0, 0)
        if self._sticky_note:
            st = replace(st, acp_note=self._sticky_note)
        self._state = st
        self._publish()

    def _on_ipc_event(self, event_name: str, data: object) -> None:
        if not isinstance(data, Mapping):
            return
        if event_name == "state":
            self._apply_ipc_snapshot(data)
        elif event_name == "levels":
            self._on_peaks(data.get("to_pc_db"), data.get("from_pc_db"))
        elif event_name == "write.progress":
            title = str(data.get("title", ""))
            done = int(data.get("done", 0))
            total = int(data.get("total", 0))
            if title:
                self._progress = (title, done, total)
                self._publish()
        elif event_name == "write.done":
            self._progress = ("", 0, 0)
            self._trim_target = None
            status = str(data.get("status", ""))
            title = str(data.get("title", "") or data.get("what", ""))
            err = str(data.get("error", ""))
            done_count = int(data.get("done_count", 0))
            if status == "ok":
                self._sticky_note = ""
                self._daemon_drift = False
                self._drift_dismissed = False
                self._drift = False
                self._drift_profile = ""
                if data.get("profile"):
                    self._active_profile_slug = str(data["profile"])
                elif data.get("undoes"):
                    self._active_profile_slug = ""
                note = (f"{title}: записано кадров — {done_count}" if done_count
                        else f"{title}: писать нечего — в SC3 уже так")
            elif status == "cancelled":
                note = f"{title}: остановлено — {err}" if err else f"{title}: остановлено"
            else:
                note = f"{title}: не записано — {err}" if err else f"{title}: ошибка"
            if status != "ok" and "вернуть после эфира" in note:
                self._sticky_note = note
                self._note_is_live = False
                self._note_timer.stop()
                self._state = replace(self._state, acp_note=note)
                self._publish()
            else:
                self._set_note(note, live=False)
            self.refreshWriteHistory()
            if self._daemon_patch_buf and not self._daemon_patch_timer.isActive():
                self._daemon_patch_timer.start()
        elif event_name == "config":
            self._apply_cfg_from_daemon(data)
        elif event_name == "notice":
            msg = str(data.get("message", ""))
            if data.get("kind") == "drift":
                prev_active = self._active_profile_slug
                prev_label = self._daemon_profile_label
                self._active_profile_slug = ""
                self._daemon_drift = True
                self._drift_dismissed = False
                self._drift_profile = prev_active or self._drift_profile or prev_label
                self._drift = True
                if not msg:
                    self._publish()
            if msg:
                self._set_note(msg, live=False)

    def _apply_cfg_from_daemon(self, raw_cfg: object) -> None:
        if not isinstance(raw_cfg, Mapping):
            return
        new_cfg = C._config_from_mapping(raw_cfg, strict=False)
        self._apply_new_config(new_cfg, sync_workers=False)

    def _apply_new_config(self, new_cfg: C.Config, *, sync_workers: bool) -> None:
        old_lang = self._lang
        old_tier = self._write_tier
        self._cfg = new_cfg
        self._lang = new_cfg.ui.language
        self._write_tier = new_cfg.safety.write_tier
        self._write_enabled = self._write_tier != "off"
        if self._write_tier != old_tier:
            self._settings.setValue(WRITE_KEY, self._write_enabled)
            sync = getattr(self._settings, "sync", None)
            if sync is not None:
                sync()
            if not self._use_daemon:
                self._reload_profiles()
            if self._write_tier == "off":
                self._trim_target = None
                self._daemon_patch_buf.clear()
                self._daemon_patch_timer.stop()
                if self._control is not None:
                    self._control.request_stop()
        if sync_workers:
            self._writeTierRequest.emit(self._write_tier)
            self._writeEnabledRequest.emit(self._write_enabled)
            self._budgetRequest.emit(float(new_cfg.safety.cpu_ceiling_pct), float(new_cfg.safety.ram_ceiling_pct))
            self._audioCfgRequest.emit(
                new_cfg.pipewire.companion_filter_node, new_cfg.pipewire.warn_double_processing,
            )
        self._publish()
        if self._lang != old_lang:
            self.profileChanged.emit()
            self.panelChanged.emit()
            self.dspChanged.emit()

    def _flush_daemon_patch(self) -> None:
        if not self._use_daemon or not self._daemon_patch_buf or self._progress[0]:
            return
        items = [[k, v] for k, v in self._daemon_patch_buf.items()]
        self._daemon_patch_buf.clear()
        self._ipc_enqueue("params.patch", {"items": items}, error_prefix=PATCH_TITLE)

    # --- для QML и трея -------------------------------------------------------------------------------

    @Slot(str, result=str)
    def tr(self, key: str) -> str:
        """Локализация строки интерфейса по словарю opensc3.app.i18n (RU/EN)."""
        return i18n.tr(key, self._lang)

    @Slot()
    def refresh(self) -> None:
        """Кнопка «Обновить»: в опросе — узлы голосов и ELECTRIC в ближайшие слоты; иначе — один набор чтений,
        если гвард разрешит."""
        if self._use_daemon:
            self._ipc_enqueue("device.refresh")
            self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)
            return
        self._reload_profiles()
        if self._polls():
            self._pollRefresh.emit()
        else:
            self._request_read(WHY_USER)

    @Slot()
    def toggleMicMute(self) -> None:
        self.setMicMute(self._state.audio.pw_muted is not True)

    @Slot(bool)
    def setMicMute(self, muted: bool) -> None:
        if self._mute_route() == "pipewire":
            if self._use_daemon:
                self._ipc_enqueue("audio.set_mute", {"muted": bool(muted)}, error_prefix="PipeWire")
            else:
                self._muteRequest.emit(muted)

    def _mute_route(self) -> str:
        """ЕДИНСТВЕННОЕ место, где решается, чем глушить микрофон (решение 8).

        Аппаратного Mute в белом списке записи нет (решение 4), поэтому сейчас всегда «pipewire» — mute источника
        SC3 в PipeWire, и в эфире, и вне его. Когда (и если) владелец разрешит эту категорию: вне эфира
        (`self._state.live is Live.OFF`) — «sc3», аппаратный Mute (клавиша на корпусе загорится; кадр — через
        модуль записи с его белым списком и проверкой эфира), в эфире — по-прежнему «pipewire».
        """
        return "pipewire"

    # --- запись: предохранитель, уровни допуска, конфигурация, ручка MIC, патч параметров -------------

    @Slot(str)
    def setWriteTier(self, tier: str) -> None:
        """Уровень допуска записи: off | dsp_safe | dsp_full."""
        if tier not in C.WRITE_TIERS:
            self._set_note(f"Недопустимый уровень записи: {tier}", live=False)
            return
        if tier == self._write_tier:
            return
        if self._use_daemon and tier == "off":
            self._daemon_patch_buf.clear()
            self._daemon_patch_timer.stop()
            self._trim_target = None
            self._ipc_enqueue("write.cancel")
        self.updateConfig({"safety.write_tier": tier})

    @Slot(bool)
    def setWriteEnabled(self, enabled: bool) -> None:
        """Обратная совместимость: False → off, True → dsp_safe (если было off)."""
        if not bool(enabled):
            self.setWriteTier("off")
        elif self._write_tier == "off":
            self.setWriteTier("dsp_safe")

    @Slot("QVariant")
    def updateConfig(self, patch) -> None:
        """Обновить config.toml (или отправить config.update в sc3d; в памяти на FakeCore)."""
        raw = _unwrap_qt(patch)
        if not isinstance(raw, Mapping):
            self._set_note("Некорректный формат настроек", live=False)
            return
        clean_patch = dict(raw)
        if self._use_daemon:
            self._ipc_enqueue("config.update", {"patch": clean_patch}, on_ok=self._ipcConfig.emit)
            return
        try:
            new_cfg = C.update_config(self._cfg, clean_patch)
            self._save_cfg(new_cfg)
        except (OSError, ValueError, TypeError) as exc:
            self._set_note(f"Настройки не сохранены: {exc}", live=False)
            return
        self._apply_new_config(new_cfg, sync_workers=True)

    @Slot(str)
    def setLanguage(self, lang: str) -> None:
        """Переключение языка меню (ru | en)."""
        if lang in ("ru", "en"):
            self.updateConfig({"ui.language": lang})

    @Slot(str)
    def requestSectionNodes(self, section: str) -> None:
        """Ленивое чтение узлов и блоков секции ящика (mic | voice | electric | routing)."""
        if section not in R.SECTION_NODES:
            self._set_note(f"Неизвестная секция: {section}", live=False)
            return
        if self._use_daemon:
            self._ipc_enqueue("device.read_section", {"section": section})
            return
        self._sectionRequest.emit(section)

    @Slot("QVariant")
    def patchParams(self, changes) -> None:
        """Записать произвольный набор параметров `[key, value]` или `{key: value}` со слиянием повторов."""
        try:
            pairs = _normalize_changes(changes)
        except (TypeError, ValueError) as exc:
            self._set_note(f"Некорректные параметры: {exc}", live=False)
            return
        if not pairs:
            return
        if why := self._write_refusal():
            self._set_note(why, live=False)
            return
        try:
            W.plan_write(pairs, allowed_tier=self._write_tier)
        except W.WriteError as exc:
            self._set_note(f"{PATCH_TITLE}: {exc}", live=False)
            return
        if self._use_daemon:
            for k, v in pairs:
                self._daemon_patch_buf.pop(k, None)
                self._daemon_patch_buf[k] = v
            if not self._progress[0] and not self._daemon_patch_timer.isActive():
                self._daemon_patch_timer.start()
            return
        if self._progress[0] and self._progress[0] != PATCH_TITLE:
            self._set_note(f"запись уже идёт ({self._progress[0]})", live=False)
            return
        if self._control is not None:
            self._control.begin_write()
        self._patchRequest.emit(pairs, self._mono())

    @Slot(float)
    def setMicTrim(self, db: float) -> None:
        """Ручка-поправка MIC (бриф №5): новое значение, дБ (шаг 0,5, границы белого списка). Пишет рабочий поток в
        ближайшем слоте опроса через `write.apply`; значения сливаются — пишется последнее. Пока запись не
        подтверждена чтением назад, ручка показывает просьбу (`trimMicPending`); не сошлось — вернётся к
        прочитанному, причина — в шапке."""
        if why := self._trim_refusal():
            self._set_note(why, live=False)
            return
        db = poll.trim_step(float(db), *TRIM_DB)
        self._trim_target = db
        if self._use_daemon:
            self._daemon_patch_buf["mic.trim"] = db
            if not self._daemon_patch_timer.isActive():
                self._daemon_patch_timer.start()
            self._publish()
            return
        if self._control is not None:
            self._control.begin_write()
        self._trimRequest.emit(db, self._mono())
        self._publish()

    def _write_refusal(self) -> str:
        """«» — писать в SC3 сейчас можно; иначе — почему нет (то же решает рабочий поток и сам write.apply)."""
        st = self._state
        if self._use_daemon and not self._daemon_connected:
            return i18n.tr("header.daemon_offline", self._lang)
        if not self._write_enabled or self._write_tier == "off":
            return WRITE_OFF
        if st.live is not Live.OFF:
            return "идёт эфир — изменения выключены" if st.live is Live.ON else "эфир не определён — изменения выключены"
        if st.sc3.link is not Link.CONNECTED:
            return "SC3 не на связи — записать нельзя"
        if not self._polling:
            return "SC3 сейчас не опрашивается — записать нельзя"
        return ""

    def _trim_refusal(self) -> str:
        """«» — ручку MIC можно крутить; иначе — почему нет."""
        if why := self._write_refusal():
            return why
        if self._progress[0]:
            return f"идёт запись ({self._progress[0]}) — ручка подождёт"
        if self._state.sc3.mic.trim_db is None:
            return "поправка MIC ещё не прочитана"
        return ""

    # --- профиль: меню, CRUD, A/B, factory, прогресс, подпись -----------------------------------------

    @Slot(str)
    def applyProfile(self, slug: str) -> None:
        """Применить профиль (`podcast`, `clean`, `factory`, пользовательский) или `undo`."""
        slug = str(slug or "")
        if not slug:
            return
        if self._use_daemon:
            if why := self._write_refusal():
                self._set_note(why, live=False)
                return
            if self._progress[0]:
                self._set_note(f"запись уже идёт ({self._progress[0]})", live=False)
                return
            if slug == UNDO:
                self._ipc_enqueue("write.undo", error_prefix="Возврат")
            else:
                self._ipc_enqueue("profile.apply", {"name": slug}, error_prefix=slug)
            return
        if slug == UNDO:
            title = JOB_TITLE[UNDO]
            prof = None
        else:
            prof = self._lookup_profile(slug)
            if prof is None:
                msg = (i18n.tr("profile.factory_missing", self._lang) if slug == FACTORY
                       else f"Профиль не найден: {slug}")
                self._set_note(msg, live=False)
                return
            title = prof.title
        if why := self._write_refusal():
            self._set_note(why, live=False)
            return
        if prof is not None and W.TIERS.get(prof.tier, 99) > W.TIERS.get(self._write_tier, 0):
            self._set_note(i18n.tr("tier.blocked", self._lang, tier=prof.tier), live=False)
            return
        if self._progress[0]:
            self._set_note(f"запись уже идёт ({self._progress[0]})", live=False)
            return
        self._trim_target = None
        self._pending_profile_slug = "" if slug == UNDO else slug
        self._progress = (title, 0, 0)
        if self._control is not None:
            if prof is not None:
                self._control._queue_profile_snapshot(slug, prof)
            self._control.begin_write()
        self._jobRequest.emit(slug)
        self._publish()

    @Slot(str)
    def profileAction(self, action: str) -> None:
        """Совместимость: делегирует в applyProfile."""
        self.applyProfile(action)

    def _set_profile_action_state(self, *, status: str = "", error: str = "", publish: bool = True) -> None:
        if status != self._profile_action_status or error != self._profile_action_error:
            self._profile_action_status = status
            self._profile_action_error = error
            if publish:
                self._publish()

    @Slot()
    def dismissDrift(self) -> None:
        """Скрыть уведомление о дрейфе профиля после нажатия кнопки на корпусе."""
        self._drift_dismissed = True
        if self._drift or self._drift_profile:
            self._drift = False
            self._drift_profile = ""
            self._publish()

    def _refresh_write_history_local(self, *, publish: bool = True) -> None:
        path = self._core.journal_path()
        if path is None:
            sessions: list[dict] = []
            can_undo = False
            summary = ""
        else:
            try:
                sessions = [dict(s) for s in W.list_sessions(path, limit=20)]
            except (OSError, ValueError, TypeError) as exc:
                log.info("история записи: %s", exc)
                sessions = []
            try:
                prepared = W.prepare_undo(path)
            except (OSError, ValueError, TypeError) as exc:
                log.info("prepare_undo: %s", exc)
                prepared = None
            can_undo = prepared is not None
            if prepared is not None:
                sid, writes = prepared
                match = next((s for s in sessions if s.get("session") == sid), None)
                what = str(match.get("what", "") or "").strip() if match else ""
                summary = f"{what} ({len(writes)})" if what else str(len(writes))
            else:
                summary = ""
        self._write_history = sessions
        self._can_undo = can_undo
        self._undo_summary = summary
        if publish:
            self._publish()

    def _apply_ipc_write_history(self, resp: object) -> None:
        if not isinstance(resp, Mapping):
            return
        raw_sessions = resp.get("sessions")
        if not isinstance(raw_sessions, list):
            return
        sessions = [dict(s) for s in raw_sessions if isinstance(s, Mapping)]
        candidate = None
        for s in sessions:
            writes_n = int(s.get("writes", 0) or 0)
            rollbacks_n = int(s.get("rollbacks", 0) or 0)
            undoes = s.get("undoes")
            ended = bool(s.get("ended", False))
            if undoes and not ended:
                continue
            if not undoes and not ended and (writes_n == 0 or rollbacks_n >= writes_n):
                continue
            if writes_n > 0:
                candidate = s
                break
        self._write_history = sessions
        if candidate is not None:
            self._can_undo = True
            what = str(candidate.get("what", "") or "").strip()
            cnt = int(candidate.get("count", 0) or candidate.get("writes", 0) or 0)
            self._undo_summary = f"{what} ({cnt})" if what and cnt else (what or str(cnt))
        else:
            self._can_undo = False
            self._undo_summary = ""
        self._publish()

    @Slot()
    def refreshWriteHistory(self) -> None:
        """Обновить историю последних сеансов записи и сводку отката."""
        if self._use_daemon:
            self._ipc_enqueue("write.history", {"limit": 20}, on_ok=self._apply_ipc_write_history)
            return
        self._refresh_write_history_local()

    @Slot(str, str)
    @Slot(str, str, str)
    def saveProfile(self, slug: str, title: str, tier: str = "dsp_safe") -> None:
        """Сохранить текущие узлы DSP как пользовательский профиль (в памяти на FakeCore)."""
        try:
            clean_tier = PR._check_tier(str(tier or "dsp_safe"))
            clean_slug = PR.validate_slug(slug, allow_reserved=False)
            clean_title = PR._check_clean_text(title, field="title", max_len=PR.MAX_TITLE_LEN).strip()
            if not clean_title:
                raise ValueError("поле 'title' не должно быть пустым")
        except (ValueError, TypeError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")

            def _after_save(_res) -> None:
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(f"Профиль «{clean_title}» сохранён", live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_save_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.save",
                {"name": clean_slug, "title": clean_title, "tier": clean_tier},
                on_ok=_after_save,
                on_err=_on_save_err,
                error_prefix="Сохранение профиля",
            )
            return
        if not self._state.sc3.nodes:
            msg = "Нет прочитанных узлов SC3 для сохранения профиля"
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        try:
            nodes = {a: list(v) for a, v in self._state.sc3.nodes.items()}
            prof = PR.snapshot_to_profile(clean_slug, clean_title, nodes, tier=clean_tier)
            if not prof.items:
                raise ValueError("нет параметров для сохранения профиля")
            if self._is_real and not hasattr(self._core, "profile_store"):
                PR.save_profile(prof, kind="profile", validate=True)
            else:
                self._profile_store("profile")[clean_slug] = prof
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(f"Профиль «{clean_title}» сохранён", live=False)

    @Slot(str)
    def deleteProfile(self, slug: str) -> None:
        """Удалить пользовательский профиль (встроенные защищены)."""
        try:
            clean_slug = PR.validate_slug(slug, allow_reserved=False)
        except ValueError as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")

            def _after_del(_res) -> None:
                if self._active_profile_slug == clean_slug:
                    self._active_profile_slug = ""
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(f"Профиль «{clean_slug}» удалён", live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_del_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.delete",
                {"name": clean_slug},
                on_ok=_after_del,
                on_err=_on_del_err,
                error_prefix="Удаление профиля",
            )
            return
        try:
            if self._is_real and not hasattr(self._core, "profile_store"):
                PR.delete_profile(clean_slug, kind="profile")
            else:
                store = self._profile_store("profile")
                if clean_slug not in store:
                    raise FileNotFoundError(f"профиль не найден: {clean_slug!r}")
                del store[clean_slug]
        except (OSError, ValueError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        if self._active_profile_slug == clean_slug:
            self._active_profile_slug = ""
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(f"Профиль «{clean_slug}» удалён", live=False)

    @Slot(str, result="QVariantList")
    def profileDiff(self, slug: str) -> list[dict]:
        """Сравнение параметров профиля с текущими прочитанными узлами SC3."""
        prof = self._lookup_profile(str(slug or ""))
        if prof is None:
            return []
        state = {a: list(v) for a, v in self._state.sc3.nodes.items()} if self._state.sc3.nodes else None
        return [{"key": r.key, "now": r.now, "target": r.target, "same": r.same} for r in PR.diff(prof, state)]

    @Slot(str, str, str)
    def duplicateProfile(self, src: str, new_slug: str, new_title: str) -> None:
        """Дублировать встроенный или пользовательский профиль под новым именем."""
        src_slug = str(src or "").strip()
        try:
            clean_slug = PR.validate_slug(new_slug, allow_reserved=False)
            raw_title = str(new_title or "").strip()
            clean_title = (
                PR._check_clean_text(raw_title, field="title", max_len=PR.MAX_TITLE_LEN).strip()
                if raw_title else None
            )
        except (ValueError, TypeError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")

            def _after_dup(_res) -> None:
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(i18n.tr("profile.cloned", self._lang), live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_dup_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.duplicate",
                {"src": src_slug, "name": clean_slug, "title": clean_title},
                on_ok=_after_dup,
                on_err=_on_dup_err,
                error_prefix="Дублирование профиля",
            )
            return
        base = self._lookup_profile(src_slug)
        if base is None:
            msg = f"Профиль не найден: {src_slug}"
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        dup = PR.Profile(
            name=clean_slug,
            title=clean_title or f"{base.title} (копия)",
            items=base.items,
            notes=base.notes,
            draft=base.draft,
            description=base.description,
            tier=base.tier,
            builtin=False,
        )
        try:
            if self._is_real and not hasattr(self._core, "profile_store"):
                PR.save_profile(dup, kind="profile", validate=True)
            else:
                self._profile_store("profile")[clean_slug] = dup
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(i18n.tr("profile.cloned", self._lang), live=False)

    @Slot(str, str, result=str)
    @Slot(str, str, str, result=str)
    def renameProfile(self, old_slug: str, new_slug: str, new_title: str = "") -> str:
        """Переименовать пользовательский профиль. Возвращает '' при успехе/постановке в IPC или текст ошибки."""
        try:
            src_slug = PR.validate_slug(str(old_slug or "").strip(), allow_reserved=False)
            dst_slug = PR.validate_slug(str(new_slug or "").strip(), allow_reserved=False)
            if src_slug == dst_slug:
                raise ValueError(f"новое имя совпадает с текущим: {dst_slug!r}")
            raw_title = str(new_title or "").strip()
            clean_title = (
                PR._check_clean_text(raw_title, field="title", max_len=PR.MAX_TITLE_LEN).strip()
                if raw_title else None
            )
        except (ValueError, TypeError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return msg
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")
            params: dict[str, object] = {"name": src_slug, "new_name": dst_slug, "kind": "profile"}
            if clean_title is not None:
                params["title"] = clean_title

            def _after_ren(_res) -> None:
                if self._active_profile_slug == src_slug:
                    self._active_profile_slug = dst_slug
                if self._drift_profile == src_slug:
                    self._drift_profile = dst_slug
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(f"Профиль переименован: «{dst_slug}»", live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_ren_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.rename",
                params,
                on_ok=_after_ren,
                on_err=_on_ren_err,
                error_prefix="Переименование профиля",
            )
            return ""
        try:
            if self._is_real and not hasattr(self._core, "profile_store"):
                PR.rename_profile(src_slug, dst_slug, new_title=clean_title, kind="profile")
            else:
                store = self._profile_store("profile")
                if src_slug not in store:
                    raise FileNotFoundError(f"профиль не найден: {src_slug!r}")
                if dst_slug in store:
                    raise FileExistsError(f"профиль {dst_slug!r} уже существует")
                existing = store[src_slug]
                store[dst_slug] = PR.Profile(
                    name=dst_slug,
                    title=clean_title or existing.title,
                    items=existing.items,
                    notes=existing.notes,
                    draft=existing.draft,
                    description=existing.description,
                    tier=existing.tier,
                    builtin=False,
                )
                del store[src_slug]
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return msg
        cfg_patch: dict[str, str] = {}
        if self._cfg.profiles.active == src_slug:
            cfg_patch["profiles.active"] = dst_slug
        if self._cfg.profiles.ab_slot_b == src_slug:
            cfg_patch["profiles.ab_slot_b"] = dst_slug
        if cfg_patch:
            try:
                new_cfg = C.update_config(self._cfg, cfg_patch)
                self._save_cfg(new_cfg)
                self._apply_new_config(new_cfg, sync_workers=False)
            except (OSError, ValueError, TypeError) as exc:
                log.warning("config.toml после переименования %s -> %s: %s", src_slug, dst_slug, exc)
        if self._active_profile_slug == src_slug:
            self._active_profile_slug = dst_slug
        if self._drift_profile == src_slug:
            self._drift_profile = dst_slug
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(f"Профиль переименован: «{dst_slug}»", live=False)
        return ""

    @Slot(str, str, result=str)
    @Slot(str, str, str, result=str)
    @Slot(str, str, str, "QVariant", result=str)
    def updateProfileMeta(self, slug: str, title: str, description: str = "", notes=None) -> str:
        """Обновить метаданные пользовательского профиля. Возвращает '' при успехе/IPC или текст ошибки."""
        try:
            clean_slug = PR.validate_slug(str(slug or "").strip(), allow_reserved=False)
            clean_title = PR._check_clean_text(str(title), field="title", max_len=PR.MAX_TITLE_LEN).strip()
            if not clean_title:
                raise ValueError("поле 'title' не должно быть пустым")
            clean_desc = PR._check_clean_text(
                str(description or ""), field="description", max_len=PR.MAX_DESCRIPTION_LEN
            )
            raw_notes = _unwrap_qt(notes)
            if raw_notes is None:
                clean_notes: list[str] | None = None
            else:
                if not isinstance(raw_notes, (list, tuple)):
                    raise TypeError("поле 'notes' должно быть списком строк")
                clean_notes = [
                    PR._check_clean_text(str(n), field="notes", max_len=PR.MAX_DESCRIPTION_LEN)
                    for n in raw_notes
                ]
        except (ValueError, TypeError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return msg
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")
            params: dict[str, object] = {
                "name": clean_slug,
                "kind": "profile",
                "title": clean_title,
                "description": clean_desc,
            }
            if clean_notes is not None:
                params["notes"] = clean_notes

            def _after_upd(_res) -> None:
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(f"Профиль «{clean_title}» обновлён", live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_upd_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.update",
                params,
                on_ok=_after_upd,
                on_err=_on_upd_err,
                error_prefix="Обновление профиля",
            )
            return ""
        try:
            if self._is_real and not hasattr(self._core, "profile_store"):
                PR.update_profile_metadata(
                    clean_slug,
                    title=clean_title,
                    description=clean_desc,
                    notes=clean_notes,
                    kind="profile",
                )
            else:
                store = self._profile_store("profile")
                if clean_slug not in store:
                    raise FileNotFoundError(f"профиль не найден: {clean_slug!r}")
                existing = store[clean_slug]
                store[clean_slug] = PR.Profile(
                    name=existing.name,
                    title=clean_title,
                    items=existing.items,
                    notes=existing.notes if clean_notes is None else tuple(clean_notes),
                    draft=existing.draft,
                    description=clean_desc,
                    tier=existing.tier,
                    builtin=False,
                )
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return msg
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(f"Профиль «{clean_title}» обновлён", live=False)
        return ""

    @Slot(str, result=str)
    def exportProfileToml(self, slug: str) -> str:
        """Экспорт профиля в TOML-строку."""
        prof = self._lookup_profile(str(slug or ""))
        if prof is None:
            return ""
        return PR.export_toml(prof)

    @Slot(str, str, result=str)
    def importProfileToml(self, toml_text: str, slug_hint: str = "") -> str:
        """Импорт пользовательского профиля из TOML-текста. Возвращает '' при успехе/IPC или текст ошибки."""
        hint = str(slug_hint or "").strip()
        try:
            prof = PR.import_toml(str(toml_text or ""), slug_hint=hint)
            clean_slug = PR.validate_slug(prof.name, allow_reserved=False)
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg)
            return msg
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")

            def _after_imp(_res) -> None:
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(i18n.tr("profile.import_ok", self._lang), live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_imp_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.save",
                {
                    "name": clean_slug,
                    "title": prof.title,
                    "items": [[k, v] for k, v in prof.items],
                    "notes": list(prof.notes),
                    "draft": prof.draft,
                    "description": prof.description,
                    "tier": prof.tier,
                },
                on_ok=_after_imp,
                on_err=_on_imp_err,
                error_prefix="Импорт профиля",
            )
            return ""
        try:
            if self._is_real and not hasattr(self._core, "profile_store"):
                PR.save_profile(prof, kind="profile", validate=True)
            else:
                self._profile_store("profile")[clean_slug] = prof
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg)
            return msg
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(i18n.tr("profile.import_ok", self._lang), live=False)
        return ""

    @Slot(str, str)
    def saveVoice(self, slug: str, title: str) -> None:
        """Сохранить текущие голосовые узлы DSP (0x83..0x8B) как пользовательский голос (не зависит от writeTier)."""
        try:
            clean_slug = PR.validate_slug(slug, allow_reserved=False, kind="voice")
            clean_title = PR._check_clean_text(title, field="title", max_len=PR.MAX_TITLE_LEN).strip()
            if not clean_title:
                raise ValueError("поле 'title' не должно быть пустым")
        except (ValueError, TypeError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")

            def _after_save(_res) -> None:
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(f"Голос «{clean_title}» сохранён", live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_save_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.save",
                {"name": clean_slug, "title": clean_title, "kind": "voice", "tier": "dsp_full"},
                on_ok=_after_save,
                on_err=_on_save_err,
                error_prefix="Сохранение голоса",
            )
            return
        try:
            nodes = {a: list(v) for a, v in self._state.sc3.nodes.items()}
            prof = PR.snapshot_to_profile(clean_slug, clean_title, nodes, kind="voice", tier="dsp_full")
            if not prof.items:
                self.requestSectionNodes("voice")
                raise ValueError(
                    "голосовые узлы SC3 ещё не прочитаны; чтение секции voice поставлено в очередь — "
                    "повторите через пару секунд"
                )
            if self._is_real and not hasattr(self._core, "voice_store"):
                PR.save_profile(prof, kind="voice", validate=True)
            else:
                self._profile_store("voice")[clean_slug] = prof
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(f"Голос «{clean_title}» сохранён", live=False)

    @Slot(str)
    def applyVoice(self, slug: str) -> None:
        """Применить встроенный пресет голоса (`VOICE_PRESETS`) или пользовательский голос через `patchParams`."""
        name = str(slug or "").strip()
        prof = PR.VOICE_PRESETS.get(name) or self._user_voices.get(name)
        if prof is None:
            self._set_note(f"Голос не найден: {name}", live=False)
            return
        if why := self._write_refusal():
            self._set_note(why, live=False)
            return
        if self._write_tier != "dsp_full":
            self._set_note(i18n.tr("tier.blocked", self._lang, tier="dsp_full"), live=False)
            return
        if self._progress[0]:
            self._set_note(f"запись уже идёт ({self._progress[0]})", live=False)
            return
        self._active_voice_slug = prof.name
        self.patchParams([[k, v] for k, v in prof.items])

    @Slot(str)
    def deleteVoice(self, slug: str) -> None:
        """Удалить пользовательский голос (встроенные защищены)."""
        try:
            clean_slug = PR.validate_slug(slug, allow_reserved=False, kind="voice")
        except ValueError as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")

            def _after_del(_res) -> None:
                if self._active_voice_slug == clean_slug:
                    self._active_voice_slug = ""
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(f"Голос «{clean_slug}» удалён", live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_del_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.delete",
                {"name": clean_slug, "kind": "voice"},
                on_ok=_after_del,
                on_err=_on_del_err,
                error_prefix="Удаление голоса",
            )
            return
        try:
            if self._is_real and not hasattr(self._core, "voice_store"):
                PR.delete_profile(clean_slug, kind="voice")
            else:
                store = self._profile_store("voice")
                if clean_slug not in store:
                    raise FileNotFoundError(f"голос не найден: {clean_slug!r}")
                del store[clean_slug]
        except (OSError, ValueError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        if self._active_voice_slug == clean_slug:
            self._active_voice_slug = ""
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(f"Голос «{clean_slug}» удалён", live=False)

    @Slot(str, str, result=str)
    @Slot(str, str, str, result=str)
    def duplicateVoice(self, src_slug: str, new_slug: str, new_title: str = "") -> str:
        """Дублировать встроенный или пользовательский голос. Возвращает '' при успехе/IPC или текст ошибки."""
        src = str(src_slug or "").strip()
        try:
            clean_slug = PR.validate_slug(str(new_slug or "").strip(), allow_reserved=False, kind="voice")
            raw_title = str(new_title or "").strip()
            clean_title = (
                PR._check_clean_text(raw_title, field="title", max_len=PR.MAX_TITLE_LEN).strip()
                if raw_title else None
            )
        except (ValueError, TypeError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return msg
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")

            def _after_dup(_res) -> None:
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(f"Голос «{clean_slug}» сохранён", live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_dup_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.duplicate",
                {"src": src, "name": clean_slug, "title": clean_title, "kind": "voice"},
                on_ok=_after_dup,
                on_err=_on_dup_err,
                error_prefix="Дублирование голоса",
            )
            return ""
        try:
            if self._is_real and not hasattr(self._core, "voice_store"):
                PR.duplicate_profile(src, clean_slug, clean_title, kind="voice")
            else:
                base = PR.VOICE_PRESETS.get(src) or self._user_voices.get(src)
                if base is None:
                    raise FileNotFoundError(f"голос не найден: {src!r}")
                self._profile_store("voice")[clean_slug] = PR.Profile(
                    name=clean_slug,
                    title=clean_title or f"{base.title} (копия)",
                    items=base.items,
                    notes=base.notes,
                    draft=base.draft,
                    description=base.description,
                    tier=base.tier,
                    builtin=False,
                )
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return msg
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(f"Голос «{clean_slug}» сохранён", live=False)
        return ""

    @Slot(str, result=str)
    def exportVoiceToml(self, slug: str) -> str:
        """Экспорт встроенного или пользовательского голоса в TOML-строку."""
        name = str(slug or "").strip()
        prof = PR.VOICE_PRESETS.get(name) or self._user_voices.get(name)
        if prof is None:
            return ""
        return PR.export_toml(prof)

    @Slot(str, result=str)
    @Slot(str, str, result=str)
    def importVoiceToml(self, text: str, slug_hint: str = "") -> str:
        """Импорт пользовательского голоса из TOML-текста. Возвращает '' при успехе/IPC или текст ошибки."""
        hint = str(slug_hint or "").strip()
        try:
            prof = PR.import_toml(str(text or ""), slug_hint=hint)
            clean_slug = PR.validate_slug(prof.name, allow_reserved=False, kind="voice")
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg)
            return msg
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")

            def _after_imp(_res) -> None:
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(f"Голос «{prof.title}» импортирован", live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_imp_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.save",
                {
                    "name": clean_slug,
                    "title": prof.title,
                    "kind": "voice",
                    "items": [[k, v] for k, v in prof.items],
                    "notes": list(prof.notes),
                    "draft": prof.draft,
                    "description": prof.description,
                    "tier": prof.tier,
                },
                on_ok=_after_imp,
                on_err=_on_imp_err,
                error_prefix="Импорт голоса",
            )
            return ""
        try:
            if self._is_real and not hasattr(self._core, "voice_store"):
                PR.save_profile(prof, kind="voice", validate=True)
            else:
                self._profile_store("voice")[clean_slug] = prof
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg)
            return msg
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(f"Голос «{prof.title}» импортирован", live=False)
        return ""

    @Slot(str, str, result=str)
    @Slot(str, str, str, result=str)
    def renameVoice(self, old_slug: str, new_slug: str, new_title: str = "") -> str:
        """Переименовать пользовательский голос. Возвращает '' при успехе/IPC или текст ошибки."""
        try:
            src_slug = PR.validate_slug(str(old_slug or "").strip(), allow_reserved=False, kind="voice")
            dst_slug = PR.validate_slug(str(new_slug or "").strip(), allow_reserved=False, kind="voice")
            if src_slug == dst_slug:
                raise ValueError(f"новое имя совпадает с текущим: {dst_slug!r}")
            raw_title = str(new_title or "").strip()
            clean_title = (
                PR._check_clean_text(raw_title, field="title", max_len=PR.MAX_TITLE_LEN).strip()
                if raw_title else None
            )
        except (ValueError, TypeError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return msg
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")
            params: dict[str, object] = {"name": src_slug, "new_name": dst_slug, "kind": "voice"}
            if clean_title is not None:
                params["title"] = clean_title

            def _after_ren(_res) -> None:
                if self._active_voice_slug == src_slug:
                    self._active_voice_slug = dst_slug
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note(f"Голос переименован: «{dst_slug}»", live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_ren_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "profile.rename",
                params,
                on_ok=_after_ren,
                on_err=_on_ren_err,
                error_prefix="Переименование голоса",
            )
            return ""
        try:
            if self._is_real and not hasattr(self._core, "voice_store"):
                PR.rename_profile(src_slug, dst_slug, new_title=clean_title, kind="voice")
            else:
                store = self._profile_store("voice")
                if src_slug not in store:
                    raise FileNotFoundError(f"голос не найден: {src_slug!r}")
                if dst_slug in store:
                    raise FileExistsError(f"голос {dst_slug!r} уже существует")
                existing = store[src_slug]
                store[dst_slug] = PR.Profile(
                    name=dst_slug,
                    title=clean_title or existing.title,
                    items=existing.items,
                    notes=existing.notes,
                    draft=existing.draft,
                    description=existing.description,
                    tier=existing.tier,
                    builtin=False,
                )
                del store[src_slug]
        except (OSError, ValueError, TypeError, W.WriteError) as exc:
            msg = str(exc)
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return msg
        if self._active_voice_slug == src_slug:
            self._active_voice_slug = dst_slug
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note(f"Голос переименован: «{dst_slug}»", live=False)
        return ""

    @Slot()
    def abToggle(self) -> None:
        """Переключить A/B между config.profiles.active (или podcast) и config.profiles.ab_slot_b (fallback clean)."""
        slot_a = self._cfg.profiles.active or PODCAST
        raw_b = self._cfg.profiles.ab_slot_b or FACTORY
        fallback_clean = (raw_b == FACTORY and not self._factory_available)
        slot_b = CLEAN if fallback_clean else raw_b
        next_active = not self._ab_active
        target = slot_b if next_active else slot_a
        if why := self._write_refusal():
            self._set_note(why, live=False)
            return
        if self._progress[0]:
            self._set_note(f"запись уже идёт ({self._progress[0]})", live=False)
            return
        if self._use_daemon:
            prev_active = self._ab_active

            def _revert(_exc) -> None:
                self._ab_active = prev_active
                self._publish()

            self._ab_active = next_active
            self._ipc_enqueue("profile.ab_toggle", {}, on_err=_revert, error_prefix="A/B")
            self._publish()
            return
        self.applyProfile(target)
        if self._progress[0]:
            self._ab_active = next_active
            self._publish()

    @Slot()
    def captureFactory(self) -> None:
        """Сохранить локальный заводской снимок (только числовые адреса и int16; в памяти на FakeCore)."""
        if self._use_daemon:
            self._set_profile_action_state(status="pending", error="")

            def _after_cap(_res) -> None:
                self._set_profile_action_state(status="ok", error="", publish=False)
                self._set_note("Заводской снимок сохранён", live=False)
                self._ipc_enqueue("profile.list", on_ok=self._ipcProfiles.emit)

            def _on_cap_err(exc) -> None:
                self._set_profile_action_state(status="error", error=str(exc))

            self._ipc_enqueue(
                "factory.capture",
                {"source": "gui_capture"},
                on_ok=_after_cap,
                on_err=_on_cap_err,
                error_prefix="Заводской снимок",
            )
            return
        st = self._state.sc3
        if st.link is not Link.CONNECTED or not st.nodes:
            msg = "Нет прочитанных узлов SC3 для снимка"
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        try:
            self._save_baseline(st.nodes)
        except (OSError, ValueError, TypeError) as exc:
            msg = f"Заводской снимок не сохранён: {exc}"
            self._set_profile_action_state(status="error", error=msg, publish=False)
            self._set_note(msg, live=False)
            return
        self._reload_profiles()
        self._set_profile_action_state(status="ok", error="", publish=False)
        self._set_note("Заводской снимок сохранён", live=False)

    @Slot()
    def stopWrite(self) -> None:
        """«Стоп»: сеанс записи останавливается перед следующим кадром и откатывает записанное в этом сеансе."""
        if self._use_daemon:
            self._daemon_patch_buf.clear()
            self._daemon_patch_timer.stop()
            self._ipc_enqueue("write.cancel")
            if self._progress[0]:
                self._set_note(f"{self._progress[0]}: останавливаю и возвращаю записанное…", live=False)
            return
        if self._progress[0]:
            if self._control is not None:
                self._control.request_stop()  # напрямую: поток записи занят сеансом и сигнал не прочтёт
            self._set_note(f"{self._progress[0]}: останавливаю и возвращаю записанное…", live=False)

    def _on_write_progress(self, title: str, done: int, total: int) -> None:
        if title:
            self._progress = (title, done, total)
            self._publish()

    def _on_job_done(self, title: str, note: str, ok: bool) -> None:
        self._progress = ("", 0, 0)
        pending = self._pending_profile_slug
        self._pending_profile_slug = ""
        if ok and pending:
            self._active_profile_slug = pending
        elif ok and title == JOB_TITLE[UNDO]:
            self._active_profile_slug = ""
        if not ok and "вернуть после эфира" in note:
            self._sticky_note = note
            self._note_is_live = False
            self._note_timer.stop()
            self._state = replace(self._state, acp_note=note)
            self._publish()
            return
        if ok:
            self._sticky_note = ""
            self._drift = False
            self._drift_profile = ""
            self._drift_dismissed = False
        self._refresh_write_history_local(publish=False)
        if note:
            self._set_note(note, live=False)
        else:
            self._publish()

    @Slot()
    def clearNote(self) -> None:
        """Явно снять закреплённое предупреждение (например, после эфира)."""
        self._sticky_note = ""
        if not self._note_is_live and self._state.acp_note:
            self._state = replace(self._state, acp_note="")
            self._publish()

    def _profile_rows(self, label: str) -> list[dict]:
        lang = self._lang
        can_base = not self._write_refusal() and not self._progress[0]
        tier_lvl = W.TIERS.get(self._write_tier, 0)

        def _row(prof: PR.Profile, name: str, note: str) -> dict:
            tier_ok = W.TIERS.get(prof.tier, 99) <= tier_lvl
            if prof.name == PODCAST:
                active = (label == poll.PODCAST_LABEL or self._active_profile_slug == PODCAST)
            else:
                active = (self._active_profile_slug == prof.name)
            return {
                "name": name,
                "note": note,
                "slug": prof.name,
                "action": prof.name,
                "enabled": bool(can_base and tier_ok),
                "active": bool(active),
                "builtin": bool(prof.builtin),
                "tier": prof.tier,
            }

        rows = [
            _row(PR.PODCAST, i18n.tr("profile.podcast", lang), i18n.tr("profile.podcast.note", lang)),
            _row(PR.STREAM, i18n.tr("profile.stream", lang), i18n.tr("profile.stream.note", lang)),
            _row(PR.RADIO, i18n.tr("profile.radio", lang), i18n.tr("profile.radio.note", lang)),
            _row(PR.STUDIO, i18n.tr("profile.studio", lang), i18n.tr("profile.studio.note", lang)),
            _row(PR.CLEAN, i18n.tr("profile.clean", lang), i18n.tr("profile.clean.note", lang)),
        ]
        if self._factory_available and self._factory_profile is not None:
            rows.append(
                _row(self._factory_profile, i18n.tr("profile.factory", lang), i18n.tr("profile.factory.note", lang))
            )
        for prof in sorted(self._user_profiles.values(), key=lambda p: p.name):
            note = prof.description or (prof.notes[0] if prof.notes else i18n.tr("profile.user", lang))
            rows.append(_row(prof, prof.title, note))
        rows.append({
            "name": i18n.tr("profile.undo", lang),
            "note": i18n.tr("profile.undo.note", lang),
            "slug": "",
            "action": UNDO,
            "enabled": bool(can_base),
            "active": False,
            "builtin": True,
            "tier": "dsp_safe",
        })
        return rows

    def _voice_rows(self) -> list[dict]:
        lang = self._lang
        can_base = not self._write_refusal() and not self._progress[0]
        tier_lvl = W.TIERS.get(self._write_tier, 0)
        can_full = bool(can_base and tier_lvl >= W.TIERS["dsp_full"])
        rows: list[dict] = []
        for slug in BUILTIN_VOICES:
            title = i18n.tr(f"voice.preset.{slug}", lang)
            rows.append({
                "name": slug,
                "title": title,
                "note": i18n.tr("voice.factory", lang),
                "action": slug,
                "enabled": can_full,
                "active": self._state.sc3.voice == slug,
                "builtin": True,
            })
        for v in sorted(self._user_voices.values(), key=lambda p: p.name):
            tier_ok = W.TIERS.get(v.tier, 99) <= tier_lvl
            rows.append({
                "name": v.name,
                "title": v.title,
                "note": v.description or (v.notes[0] if v.notes else i18n.tr("voice.custom", lang)),
                "action": v.name,
                "enabled": bool(can_base and tier_ok),
                "active": self._active_voice_slug == v.name,
                "builtin": False,
            })
        return rows

    def _dsp_processing_active(self) -> bool:
        if self._active_profile_slug not in ("", CLEAN, FACTORY):
            return True
        vals = self._state.sc3.nodes.get(W.VOICE_EQ)
        if not vals or len(vals) < 53 or not vals[0]:
            return False
        return any(vals[3 + 5 * slot] for slot in range(10))

    def _on_block_read(self, ctrl: int, body: object) -> None:
        if not isinstance(body, (bytes, bytearray)):
            return
        self._blocks[ctrl] = bytes(body)
        self._publish()

    def _on_dsp_metrics(self, metrics: object) -> None:
        if not isinstance(metrics, Mapping):
            return
        cpu = _pct(metrics.get("cpuPct"))
        ram = _pct(metrics.get("ramPct"))
        if cpu != self._dsp_load_pct or ram != self._dsp_ram_pct:
            self._dsp_load_pct = cpu
            self._dsp_ram_pct = ram
            self._publish()

    def _on_filter_node(self, present: bool) -> None:
        present = bool(present)
        if present != self._filter_present:
            self._filter_present = present
            self._publish()

    def _base_update(self, update: dict) -> None:
        """Подпись профиля: «заводской» — пока в SC3 пресет панели. Пресет узнаётся по набору, прочитанному сразу
        после нажатия кнопки голоса/ELECTRIC (`preset_changed` → `preset`), а при старте опроса — по журналу: если
        в SC3 ровно то, что оставил последний сеанс записи, набор свой, иначе это пресет."""
        if update.get("poll_start"):
            self._base_mode, self._base, self._base_new = poll.BASE_CONNECT, None, {}
            self._fresh_nodes.clear()
            self._written = None
            self._written_sid = None
        if "nodes" in update:
            self._fresh_nodes.update(update["nodes"].keys())
        if update.get("undo_sid") and self._base_mode == poll.BASE_WRITTEN and (
                self._written_sid is None or update["undo_sid"] == self._written_sid):
            self._base_mode, self._base = poll.BASE_KNOWN, dict(self._state.sc3.nodes)
        if "written" in update:
            self._written = update["written"]
        if "written_sid" in update:
            self._written_sid = update["written_sid"]
        if update.get("preset_changed"):
            prev_active = self._active_profile_slug
            prev_label = self._state.profile or ""
            self._base_mode, self._base, self._base_new = poll.BASE_PRESET, None, {}
            self._active_profile_slug = ""
            if prev_active or (prev_label and prev_label != "заводской"):
                self._drift = True
                self._drift_dismissed = False
                self._drift_profile = prev_active or prev_label
        if "preset" in update and self._base_mode == poll.BASE_PRESET:
            self._base_new.update(update["preset"])
            if all(c in self._base_new for c in R.DSP_NODES):
                self._base_mode, self._base = poll.BASE_KNOWN, dict(self._base_new)
        nodes = self._state.sc3.nodes
        if (self._base_mode == poll.BASE_CONNECT and self._written is not None
                and all(c in self._fresh_nodes for c in R.DSP_NODES) and all(c in nodes for c in R.DSP_NODES)):
            if poll.written_matches(self._written, nodes):
                self._base_mode, self._base = poll.BASE_WRITTEN, None
            else:
                self._base_mode, self._base = poll.BASE_KNOWN, dict(nodes)

    def _on_trim_done(self, want: float, got: float | None, note: str) -> None:
        self._refresh_write_history_local(publish=False)
        if note:  # не записано: ручка — к прочитанному значению (если её не крутили дальше), причина — в шапке
            if self._trim_target == want:
                self._trim_target = None
            self._set_note(note, live=False)
        elif self._trim_target == want:  # подтверждено чтением назад (новую просьбу ещё ждём — её не трогаем)
            self._trim_target = None
            self._publish()
        else:
            self._publish()

    # --- чтения SC3 -----------------------------------------------------------------------------------

    def _request_read(self, why: str) -> None:
        if not self._started:
            return
        if self._read_pending:  # набор уже в очереди или идёт: повод сливается с ним
            if why == WHY_USER:
                self._set_note("набор чтений уже идёт", live=False)
            return
        self._read_pending = True
        self._readRequest.emit(why)

    def _on_read_started(self) -> None:
        self._busy = True
        self._publish()

    def _on_read_done(self, st: Sc3State, problem: str) -> None:
        self._busy = False
        self._read_pending = False
        if self._probe_link is not Link.CONNECTED:  # SC3 выдернули, пока читали: значения уже не о нём
            self._publish()
            return
        self._note_is_live = False
        self._note_timer.stop()
        self._state = replace(self._state, sc3=st, acp_note=problem)
        self._publish()

    def _on_read_refused(self, note: str, why: str) -> None:
        self._read_pending = False
        if not note:   # SC3 и так опрашивается
            self._publish()
        elif self._state.live is not Live.OFF:
            self._set_note(note, live=True)
        elif why == WHY_USER:
            self._set_note(note, live=False)
        else:
            self._publish()

    def _set_note(self, note: str, *, live: bool) -> None:
        self._note_is_live = live
        self._state = replace(self._state, acp_note=note)
        if live:
            self._note_timer.stop()
        else:
            self._note_timer.start()
        self._publish()

    def _clear_transient_note(self) -> None:
        if not self._note_is_live and not self._sticky_note and self._state.acp_note:
            self._state = replace(self._state, acp_note="")
            self._publish()

    # --- лёгкий опрос ---

    def _on_polled(self, update: dict) -> None:
        if self._probe_link is not Link.CONNECTED:
            return
        self._state = replace(self._state, sc3=poll.merge(self._state.sc3, update))
        self._base_update(update)
        self._publish()

    def _on_poll_changed(self, active: bool, note: str) -> None:
        self._polling = active
        if active and not self._note_is_live and not self._sticky_note:
            self._state = replace(self._state, acp_note="")
            self._note_timer.stop()
        elif note:  # «занят», «3 неудачи…» — видно, пока причина не уйдёт
            self._note_is_live = False
            self._note_timer.stop()
            self._state = replace(self._state, acp_note=note)
        self._publish()

    # --- присутствие и эфир ---------------------------------------------------------------------------

    def _on_probed(self, link: Link, detail: str | None) -> None:
        prev = self._probe_link
        self._probe_link = link
        if link is not prev:  # (пере)подключили или выдернули: после питания в SC3 снова пресет — решать заново
            self._base_mode, self._base, self._base_new = poll.BASE_CONNECT, None, {}
            self._fresh_nodes.clear()
            self._written, self._written_sid = None, None
        if link is not Link.CONNECTED:
            # Нет на шине или нет прав: прежние значения уже не про это устройство.
            self._trim_target = None
            self._sticky_note = ""
            self._active_profile_slug = ""
            self._drift = False
            self._drift_profile = ""
            self._drift_dismissed = False
            self._blocks = {}
            self._dsp_load_pct = -1
            self._dsp_ram_pct = -1
            self._state = replace(self._state, sc3=Sc3State(link=link))
            self._publish()
        elif prev is not Link.CONNECTED:
            # (Пере)подключили: SC3 после включения — с заводскими значениями, старые не годятся.
            self._state = replace(self._state, sc3=Sc3State(link=Link.CONNECTED))
            self._publish()
            if not self._polls():  # видимое окно начнёт опрос само
                self._request_read(WHY_CONNECT)
        if link is not prev:
            self._rescanRequest.emit()
        if detail:
            log.info("SC3: %s (%s)", link.value, detail)

    def _on_live(self, live: Live, since: float | None, note: str) -> None:
        if live is Live.ON and self._vc_state != "idle":
            self._stop_voice_check(note=i18n.tr("mic.voice_check.live_blocked", self._lang))
        st = replace(self._state, live=live, live_since=since if live is Live.ON else None)
        if self._sticky_note:
            st = replace(st, acp_note=self._sticky_note)
            self._note_is_live = False
            self._note_timer.stop()
        elif live is not Live.OFF:
            st = replace(st, acp_note=note)
            self._note_is_live = True
            self._note_timer.stop()
        elif self._note_is_live:  # эфир кончился — его причина больше не причина
            st = replace(st, acp_note="")
            self._note_is_live = False
        self._state = st
        self._publish()

    # --- PipeWire -------------------------------------------------------------------------------------

    def _on_nodes(self, present: bool) -> None:
        audio = self._state.audio
        self._state = replace(self._state, audio=replace(audio, present=present) if present else AudioState())
        if not present:
            self._pw_nodes = None
            self._sync_rta()
            self._levels = (0.0, 0.0)
            self.levelsChanged.emit()
        self._publish()

    def _on_nodes_info(self, nodes: object) -> None:
        self._pw_nodes = nodes
        self._sync_rta()

    # --- RTA-анализатор спектра, тест голоса (5 с в RAM) и буфер обмена -------------------------------

    def _emit_rta(self) -> None:
        self._props["rtaEnabled"] = self._rta_enabled
        self._props["rtaBins"] = list(self._rta_bins)
        self.rtaChanged.emit()

    def _stop_rta(self) -> None:
        self._rta_timer.stop()
        rta, self._rta = self._rta, None
        if rta is not None:
            try:
                rta.stop()
            except Exception as exc:  # noqa: BLE001
                log.warning("RTA stop: %s", exc)
        if self._rta_bins:
            self._rta_bins = []
            self._emit_rta()

    def _sync_rta(self) -> None:
        src = getattr(self._pw_nodes, "source_name", None) if self._pw_nodes is not None else None
        want = bool(self._rta_enabled and self._visible and src)
        if not want:
            self._stop_rta()
            return
        if self._rta is not None and getattr(self._rta, "target", src) == src:
            if not self._rta_timer.isActive():
                self._rta_timer.start()
            return
        self._stop_rta()
        try:
            rta = self._core.spectrum(self._pw_nodes)
            rta.start()
            self._rta = rta
            self._rta_timer.start()
        except Exception as exc:  # noqa: BLE001
            log.warning("RTA start: %s", exc)
            self._rta = None

    def _tick_rta(self) -> None:
        if self._rta is None:
            self._rta_timer.stop()
            return
        try:
            bins = self._rta.bins()
        except Exception as exc:  # noqa: BLE001
            log.warning("RTA bins: %s", exc)
            bins = None
        new_bins = list(bins) if bins is not None else []
        if new_bins != self._rta_bins:
            self._rta_bins = new_bins
            self._emit_rta()

    @Slot(bool)
    def setRtaEnabled(self, enabled: bool) -> None:
        """Включить или выключить живой RTA-анализатор спектра поверх `EqGraph`."""
        enabled = bool(enabled)
        if enabled == self._rta_enabled:
            return
        self._rta_enabled = enabled
        self._sync_rta()
        self._emit_rta()

    def _emit_voice_check(self) -> None:
        self._props["voiceCheckState"] = self._vc_state
        self._props["voiceCheckProgress"] = self._vc_progress
        self._props["voiceCheckHasClip"] = self._vc_has_clip
        self._props["voiceCheckNote"] = self._vc_note
        self.voiceCheckChanged.emit()

    def _ensure_voice_check(self):
        src = getattr(self._pw_nodes, "source_name", None) if self._pw_nodes is not None else None
        if not src:
            return None
        if self._voice_check is None or getattr(self._voice_check, "source", src) != src:
            if self._voice_check is not None:
                try:
                    self._voice_check.stop()
                except Exception as exc:  # noqa: BLE001
                    log.warning("voice check stop: %s", exc)
            self._voice_check = self._core.voice_check(self._pw_nodes)
        return self._voice_check

    def _stop_voice_check(self, *, note: str = "") -> None:
        self._vc_timer.stop()
        vc = self._voice_check
        if vc is not None:
            try:
                vc.stop()
            except Exception as exc:  # noqa: BLE001
                log.warning("voice check stop: %s", exc)
            try:
                st, prog, has_clip, err = vc.status()
            except Exception:  # noqa: BLE001
                st, prog, has_clip, err = "idle", 0.0, self._vc_has_clip, ""
            self._vc_state = st
            self._vc_progress = float(prog)
            self._vc_has_clip = bool(has_clip)
            self._vc_note = note or str(err)
        else:
            self._vc_state = "idle"
            self._vc_progress = 0.0
            self._vc_note = note
        self._emit_voice_check()

    def _tick_voice_check(self) -> None:
        vc = self._voice_check
        if vc is None:
            self._vc_timer.stop()
            return
        try:
            st, prog, has_clip, err = vc.status()
        except Exception as exc:  # noqa: BLE001
            st, prog, has_clip, err = "idle", 0.0, self._vc_has_clip, str(exc)
        changed = (
            st != self._vc_state
            or abs(float(prog) - self._vc_progress) >= 0.005
            or bool(has_clip) != self._vc_has_clip
            or str(err) != self._vc_note
        )
        self._vc_state = st
        self._vc_progress = float(prog)
        self._vc_has_clip = bool(has_clip)
        self._vc_note = str(err)
        if st == "idle":
            self._vc_timer.stop()
        if changed:
            self._emit_voice_check()

    @Slot()
    def startVoiceCheck(self) -> None:
        """Записать короткую пробу голоса (до 5 с) в RAM для прослушки вне эфира."""
        if self._state.live is Live.ON:
            self._vc_note = i18n.tr("mic.voice_check.live_blocked", self._lang)
            self._emit_voice_check()
            return
        vc = self._ensure_voice_check()
        if vc is None:
            self._vc_note = i18n.tr("mic.voice_check.no_audio", self._lang)
            self._emit_voice_check()
            return
        try:
            vc.start_record()
            self._vc_state, self._vc_progress, self._vc_has_clip, self._vc_note = vc.status()
            self._vc_timer.start()
        except Exception as exc:  # noqa: BLE001
            self._vc_state = "idle"
            self._vc_progress = 0.0
            self._vc_note = str(exc)
        self._emit_voice_check()

    @Slot()
    def playVoiceCheck(self) -> None:
        """Воспроизвести записанную пробу голоса из RAM."""
        if self._state.live is Live.ON:
            self._vc_note = i18n.tr("mic.voice_check.live_blocked", self._lang)
            self._emit_voice_check()
            return
        vc = self._voice_check
        if vc is None:
            self._vc_note = i18n.tr("mic.voice_check.no_audio", self._lang)
            self._emit_voice_check()
            return
        try:
            vc.start_play()
            self._vc_state, self._vc_progress, self._vc_has_clip, self._vc_note = vc.status()
            if self._vc_state == "playing":
                self._vc_timer.start()
        except Exception as exc:  # noqa: BLE001
            self._vc_state = "idle"
            self._vc_progress = 0.0
            self._vc_note = str(exc)
        self._emit_voice_check()

    @Slot()
    def stopVoiceCheck(self) -> None:
        """Остановить запись или воспроизведение пробы голоса."""
        self._stop_voice_check()

    @Slot(str)
    def copyText(self, text: str) -> None:
        """Скопировать строку (например, URL OBS-оверлея) в системный буфер обмена."""
        from PySide6.QtGui import QGuiApplication
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(str(text))

    def _on_mute(self, muted: bool | None) -> None:
        if muted != self._state.audio.pw_muted:
            self._state = replace(self._state, audio=replace(self._state.audio, pw_muted=muted))
            self._publish()

    def _on_mute_failed(self, why: str) -> None:
        log.warning("mute: %s", why)
        self._set_note(why, live=False)

    def _on_peaks(self, to_pc: float | None, from_pc: float | None) -> None:
        now = self._mono()
        dt, self._levels_t = now - self._levels_t, now
        self._state = replace(self._state, audio=replace(self._state.audio, to_pc_db=to_pc, from_pc_db=from_pc))
        if to_pc is None and from_pc is None:
            new = (0.0, 0.0)  # уровнемер остановлен или узлов нет
        else:
            target = view.levels(self._state)
            new = (view.meter_step(self._levels[0], target[0], dt), view.meter_step(self._levels[1], target[1], dt))
        if new != self._levels:
            self._levels = new
            self._props["levelIn"], self._props["levelOut"] = new
            self.levelsChanged.emit()

    # --- публикация -----------------------------------------------------------------------------------

    def _compute(self) -> dict:
        props = view.qml_state(self._state, time.time())
        props["dsp"] = view.drawer_dsp(self._state.sc3, blocks=self._blocks)
        props["busy"] = self._busy
        props["polling"] = self._polling
        props["levelIn"], props["levelOut"] = self._levels
        props["writeEnabled"] = self._write_enabled
        props["writeTier"] = self._write_tier
        props["lang"] = self._lang
        props["config"] = C.to_dict(self._cfg)
        props["dspLoadPct"] = self._dsp_load_pct
        props["dspRamPct"] = self._dsp_ram_pct
        props["doubleProcessingWarning"] = (
            self._daemon_double_processing if self._use_daemon
            else bool(self._filter_present and self._dsp_processing_active())
        )
        props["daemonConnected"] = self._daemon_connected
        props["factoryAvailable"] = self._factory_available
        props["profileErrors"] = dict(self._profile_errors)
        props["abActive"] = self._ab_active
        props["trimMicPending"] = self._trim_target is not None
        if self._trim_target is not None:
            props["trimMic"] = self._trim_target
        if self._use_daemon:
            label = self._daemon_profile_label or (self._state.profile or "")
        else:
            label = poll.profile_label(self._state.sc3.nodes, self._base_mode, self._base)
        props["profile"] = label
        props["profiles"] = self._profile_rows(label)
        props["voices"] = self._voice_rows()
        props["profileHint"] = "" if self._progress[0] else self._write_refusal()
        props["profileActionStatus"] = self._profile_action_status
        props["profileActionError"] = self._profile_action_error
        props["drift"] = self._drift
        props["driftProfile"] = self._drift_profile
        props["canUndo"] = self._can_undo
        props["undoSummary"] = self._undo_summary
        props["writeHistory"] = list(self._write_history)
        props["writeTitle"], props["writeDone"], props["writeTotal"] = self._progress
        props["rtaEnabled"] = self._rta_enabled
        props["rtaBins"] = list(self._rta_bins)
        props["voiceCheckState"] = self._vc_state
        props["voiceCheckProgress"] = self._vc_progress
        props["voiceCheckHasClip"] = self._vc_has_clip
        props["voiceCheckNote"] = self._vc_note
        props["overlayUrl"] = f"http://127.0.0.1:{self._cfg.obs.overlay_ws_port}/"
        return props

    def _publish(self) -> None:
        props = self._compute()
        label = props["profile"] or None
        if label != self._state.profile:
            self._state = replace(self._state, profile=label)
        changed = {k for k, v in props.items() if v != self._props.get(k)}
        if changed:
            self._props = props
            if changed & self._PANEL_KEYS:
                self.panelChanged.emit()
            if changed & self._DSP_KEYS:
                self.dspChanged.emit()
            if changed & self._PROFILE_KEYS:
                self.profileChanged.emit()
            if changed & self._PROFILE_ACTION_KEYS:
                self.profileActionChanged.emit()
            if changed & self._DRIFT_KEYS:
                self.driftChanged.emit()
            if changed & self._WRITE_HISTORY_KEYS:
                self.writeHistoryChanged.emit()
            if changed & self._WRITE_KEYS:
                self.writeChanged.emit()
            if changed & self._SETTINGS_KEYS:
                self.settingsChanged.emit()
            if changed & self._LEVEL_KEYS:
                self.levelsChanged.emit()
            self.stateChanged.emit()
        if changed & self._CLOCK_KEYS:
            self.clockChanged.emit()
        self.appStateChanged.emit(self._state)

    def _on_clock(self) -> None:
        t = view.on_air_time(self._state, time.time())
        if t != self._props["onAirTime"]:
            self._props["onAirTime"] = t
            self.clockChanged.emit()
