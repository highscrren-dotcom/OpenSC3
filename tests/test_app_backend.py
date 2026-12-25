"""Бэкенд окна на подделке ядра: когда читается SC3, куда идёт mute, в каких потоках ввод-вывод.

Без экрана (QT_QPA_PLATFORM=offscreen), без SC3, OBS и PipeWire. Пропускается, если нет PySide6.
"""
import importlib.util
import itertools
import logging
import threading
import time
import unittest

from opensc3 import reader as R
from opensc3.app import poll

HAVE_QT = importlib.util.find_spec("PySide6") is not None
app = None


def setUpModule():
    global app
    if not HAVE_QT:
        raise unittest.SkipTest("нет PySide6 (sudo pacman -S pyside6)")
    logging.getLogger("opensc3.app").setLevel(logging.ERROR)  # отказы подделки ожидаемы — без шума в выводе
    from PySide6.QtWidgets import QApplication

    from opensc3.app.headless import prepare
    app = QApplication.instance()
    if app is None:
        prepare(gpu=False)
        app = QApplication([])


def spin(seconds: float) -> None:
    from PySide6.QtCore import QCoreApplication, QEventLoop
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        time.sleep(0.005)


def wait_until(cond, timeout: float = 5.0) -> bool:
    from PySide6.QtCore import QCoreApplication, QEventLoop
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if cond():
            return True
        time.sleep(0.005)
    return cond()


class BackendCase(unittest.TestCase):
    def make(self, scenario="normal", *, live=None, min_interval=5.0, full_set_first=True, time_scale=40.0):
        from opensc3.app.backend import Backend
        from opensc3.app.fake import FakeCore
        core = FakeCore(scenario, min_interval=min_interval, time_scale=time_scale)
        if live is not None:
            core.live = live
        b = Backend(core, live_interval=0.2, full_set_first=full_set_first)
        self.addCleanup(b.stop)
        return core, b

    def visible(self, scenario="normal", **kw):
        """Окно показано до старта (как в main.py): сразу лёгкий опрос."""
        core, b = self.make(scenario, **kw)
        b.set_window_visible(True)
        b.start()
        return core, b


class OnAir(BackendCase):
    def test_on_air_acp_is_never_touched(self):
        from opensc3.model import Live
        for live in (Live.ON, Live.UNKNOWN):
            with self.subTest(live=live):
                core, b = self.visible(live=live)
                b.refresh()
                self.assertTrue(wait_until(lambda core=core: core.live_calls >= 5))
                b.set_window_visible(False)
                b.refresh()                      # скрытое окно: путь полных наборов
                b.set_window_visible(True)
                b.refresh()
                spin(0.05)
                self.assertEqual((core.reads, core.sessions_opened, len(core.poll_reads)), (0, 0, 0))
                self.assertTrue(b.state.acp_note)
                self.assertTrue(b.property("frozen"))
                self.assertFalse(b.property("polling"))

    def test_going_live_stops_poll_and_closes_sc3(self):
        from opensc3.model import Live
        core, b = self.visible()
        self.assertTrue(wait_until(lambda: len(core.poll_reads) >= 2))
        core.live = Live.ON
        self.assertTrue(wait_until(lambda: core.open_sessions == 0 and b.property("frozen")))
        n = len(core.poll_reads)
        spin(0.08)
        self.assertEqual(len(core.poll_reads), n)
        self.assertFalse(b.property("polling"))


class Poll(BackendCase):
    """Лёгкий опрос (решение 9): видимое окно, эфир OFF."""

    def test_realtime_poll_pacing_smoke(self):
        """Единственный реальный (time_scale=1.0) прогон опроса: живой интервал 0,5 с."""
        core, b = self.visible(full_set_first=False, time_scale=1.0)
        self.assertTrue(wait_until(lambda: len(core.poll_reads) >= 4, timeout=4.0))
        times = [r[1] for r in core.poll_reads[:4]]
        gaps = [b_ - a for a, b_ in itertools.pairwise(times)]
        self.assertGreaterEqual(min(gaps), 0.499, gaps)
        self.assertLess(max(gaps), 0.65, gaps)
        self.assertTrue(b.property("polling"))

    def test_one_read_per_half_second_even_with_refresh(self):
        core, b = self.visible()
        self.assertTrue(wait_until(lambda: b.property("polling")))
        for _ in range(3):                       # «Обновить» в первые секунды — поглощается полным набором
            b.refresh()
            spin(0.015)
        start = poll.Plan(dsp=True).queue                       # голос, нота, узлы обработки голоса, остаток набора
        self.assertTrue(wait_until(lambda: len(core.poll_reads) >= len(start) + 1, timeout=5))
        ctrls = [r[0] for r in core.poll_reads]
        self.assertEqual(ctrls[:len(start) + 1], [*start, R.ADC1])  # по одному чтению на слот
        times = [r[1] for r in core.poll_reads]
        gaps = [b_ - a for a, b_ in itertools.pairwise(times)]
        self.assertGreaterEqual(min(gaps), 0.499, gaps)       # не больше одного чтения за 0,5 с
        self.assertLess(max(gaps), 1.5, gaps)                 # и без заметных пропусков (с учётом time_scale)
        self.assertEqual(core.reads, 0)                       # ни одного полного набора пачкой
        self.assertEqual(core.sessions_opened, 1)             # одно открытие на весь опрос
        self.assertAlmostEqual(b.property("faderMic"), round(0.8 * 4092) / 4092)
        self.assertAlmostEqual(b.property("faderLineIn"), 16 / 31)
        self.assertEqual((b.property("electricKey"), b.property("voice")), ("C", ""))
        self.assertNotIn("voice", b.property("unknown"))
        self.assertTrue(b.property("polling"))
        self.assertEqual(b.property("acpNote"), "")

    def test_cycle_order(self):
        core, _ = self.visible(full_set_first=False)
        self.assertTrue(wait_until(lambda: len(core.poll_reads) >= 5, timeout=3))
        # и без полного набора голос, нота и узлы обработки голоса — первыми (их мог поменять CLI или кнопка)
        self.assertEqual([r[0] for r in core.poll_reads[:5]], [R.PITCH, R.AUTOTUNE, *R.DSP_NODES])
        self.assertTrue(wait_until(lambda: len(core.poll_reads) >= 8, timeout=3))
        self.assertEqual([r[0] for r in core.poll_reads[5:8]], list(R.POLL_CYCLE[:3]))

    def test_hidden_window_closes_sc3(self):
        core, b = self.visible(full_set_first=False)
        self.assertTrue(wait_until(lambda: core.open_sessions == 1 and core.poll_reads))
        b.set_window_visible(False)
        self.assertTrue(wait_until(lambda: core.open_sessions == 0))
        n = len(core.poll_reads)
        spin(0.08)
        self.assertEqual(len(core.poll_reads), n)
        self.assertFalse(b.property("polling"))
        b.set_window_visible(True)               # показали снова — опрос сразу, без полного набора
        self.assertTrue(wait_until(lambda: core.open_sessions == 1 and len(core.poll_reads) > n))

    def test_three_failures_stop_until_reconnect(self):
        from opensc3.model import Link
        core, b = self.visible(full_set_first=False, min_interval=0.5)
        self.assertTrue(wait_until(lambda: len(core.poll_reads) >= 1))
        core.fail_reads = 3
        self.assertTrue(wait_until(
            lambda: core.open_sessions == 0 and b.property("link") == "error" and "3 неудачи" in b.property("acpNote"),
            timeout=3,
        ))
        self.assertIn("3 неудачи", b.property("acpNote"))
        self.assertEqual(b.property("link"), "error")
        n, opened = len(core.poll_reads), core.sessions_opened
        spin(0.08)                               # фоновые тики сами не переоткрывают до переподключения
        self.assertEqual((len(core.poll_reads), core.sessions_opened), (n, opened))
        core.plug(Link.DISCONNECTED)
        self.assertTrue(wait_until(lambda: b.property("link") == "disconnected"))
        core.plug(Link.CONNECTED)
        self.assertTrue(wait_until(lambda: core.sessions_opened == opened + 1 and b.property("polling")))
        self.assertEqual(b.property("link"), "connected")

    def test_link_error_refresh_retries_but_foreign_stays_blocked(self):
        core, b = self.visible(full_set_first=False, min_interval=0.5)
        self.assertTrue(wait_until(lambda: len(core.poll_reads) >= 1))
        core.fail_reads = 3
        self.assertTrue(wait_until(lambda: b.property("link") == "error" and core.open_sessions == 0, timeout=3))
        opened = core.sessions_opened
        b.refresh()                              # явное «Обновить» на Link.ERROR сбрасывает блок и пробует заново
        self.assertTrue(wait_until(lambda: core.sessions_opened == opened + 1 and b.property("polling"), timeout=3))
        self.assertEqual(b.property("link"), "connected")

        core2, b2 = self.visible("foreign")
        self.assertTrue(wait_until(lambda: b2.property("link") == "foreign", timeout=3))
        opened2 = core2.sessions_opened
        b2.refresh()                             # Link.FOREIGN остаётся заблокированным
        spin(0.08)
        self.assertEqual(core2.sessions_opened, opened2)
        self.assertEqual(b2.property("link"), "foreign")

    def test_busy_says_so_and_retries(self):
        from opensc3.app.core import SC3_BUSY
        core, b = self.make()
        core.busy = True
        b.set_window_visible(True)
        b.start()
        self.assertTrue(wait_until(lambda: b.property("acpNote") == SC3_BUSY))
        self.assertEqual(core.sessions_opened, 0)
        core.busy = False                        # CLI отпустил SC3 — следующий тик статуса эфира открывает
        self.assertTrue(wait_until(lambda: b.property("polling") and b.property("acpNote") == ""))

    def test_sc3_busy_does_not_mark_guard(self):
        from unittest import mock

        from opensc3.app.core import SC3_BUSY
        core, b = self.make()
        core.busy = True
        real_guard = core.guard()
        with mock.patch.object(real_guard, "mark", wraps=real_guard.mark) as mark, \
                mock.patch.object(core, "guard", return_value=real_guard):
            b.set_window_visible(True)
            b.start()
            self.assertTrue(wait_until(lambda: b.property("acpNote") == SC3_BUSY))
            mark.assert_not_called()

    def test_reads_and_io_are_not_in_main_thread(self):
        core, b = self.visible(full_set_first=False)
        self.assertTrue(wait_until(lambda: len(core.poll_reads) >= 2))
        main = threading.main_thread().name
        self.assertNotIn(main, {r[2] for r in core.poll_reads})
        b.toggleMicMute()
        self.assertTrue(wait_until(lambda: core.mute_calls))
        self.assertNotEqual(core.mute_calls[0][2], main)

    def test_granular_signals_do_not_spam_profile_or_dsp(self):
        core, b = self.visible(full_set_first=False)
        self.assertTrue(wait_until(lambda: b.property("profile") != "" and b.property("dsp").get("gate") is not None))
        counts = {"panel": 0, "dsp": 0, "profile": 0, "settings": 0}
        b.panelChanged.connect(lambda: counts.__setitem__("panel", counts["panel"] + 1))
        b.dspChanged.connect(lambda: counts.__setitem__("dsp", counts["dsp"] + 1))
        b.profileChanged.connect(lambda: counts.__setitem__("profile", counts["profile"] + 1))
        b.settingsChanged.connect(lambda: counts.__setitem__("settings", counts["settings"] + 1))
        core.demo = True
        n = len(core.poll_reads)
        self.assertTrue(wait_until(lambda: len(core.poll_reads) >= n + 6, timeout=3))
        self.assertGreater(counts["panel"], 0)
        self.assertEqual(counts["dsp"], 0)
        self.assertEqual(counts["profile"], 0)
        self.assertEqual(counts["settings"], 0)

    def test_repeated_start_stop_clean(self):
        core, b = self.visible(full_set_first=False)
        self.assertTrue(wait_until(lambda: b.property("polling")))
        b.stop()
        self.assertEqual(core.open_sessions, 0)
        b.start()
        self.assertTrue(wait_until(lambda: b.property("polling")))
        self.assertEqual(len(b._control._timers), 1)
        b.stop()
        self.assertEqual(core.open_sessions, 0)


class HiddenWindow(BackendCase):
    """Окно скрыто (в трее): SC3 не опрашивается, полный набор — только по событию и не чаще раза в 5 с."""

    def test_refresh_twice_second_refused_by_guard(self):
        from opensc3.model import Live
        core, b = self.make(live=Live.UNKNOWN)  # старт под замком: стартовый набор не состоится
        b.start()
        self.assertTrue(wait_until(lambda: core.live_calls >= 2))
        core.live = Live.OFF
        self.assertTrue(wait_until(lambda: b.state.live is Live.OFF))
        self.assertEqual(core.reads, 0)
        b.refresh()
        self.assertTrue(wait_until(lambda: core.reads == 1 and not b.property("busy") and b.state.sc3.read_at))
        b.refresh()
        self.assertTrue(wait_until(lambda: b.state.acp_note.startswith("рано")))
        spin(0.05)
        self.assertEqual(core.reads, 1)

    def test_no_poll_while_hidden(self):
        core, b = self.make()
        b.start()
        self.assertTrue(wait_until(lambda: core.reads == 1))
        spin(0.08)                   # статус эфира за это время спрошен раз шесть
        self.assertGreaterEqual(core.live_calls, 5)
        self.assertEqual((core.reads, core.sessions_opened, len(core.poll_reads)), (1, 0, 0))
        self.assertNotIn("MainThread", core.read_threads)

    def test_reconnect_reads_again_and_unplug_forgets(self):
        from opensc3.model import Link
        core, b = self.make("disconnected", min_interval=0.5)
        b.start()
        self.assertTrue(wait_until(lambda: core.probes >= 1))
        spin(0.05)
        self.assertEqual(core.reads, 0)
        self.assertEqual(b.property("link"), "disconnected")
        core.plug(Link.CONNECTED)                       # событие hotplug → probe → набор чтений
        self.assertTrue(wait_until(lambda: b.property("connected") and not b.property("unknown").get("faderMic")))
        self.assertEqual(core.reads, 1)
        self.assertAlmostEqual(b.property("faderMic"), 0.8)
        core.plug(Link.DISCONNECTED)
        self.assertTrue(wait_until(lambda: b.property("link") == "disconnected"))
        self.assertTrue(b.property("unknown").get("faderMic"))

    def test_foreign_firmware(self):
        for visible in (False, True):
            with self.subTest(visible=visible):
                core, b = self.make("foreign")
                b.set_window_visible(visible)
                b.start()
                self.assertTrue(wait_until(lambda b=b: b.property("link") == "foreign"))
                self.assertFalse(b.property("connected"))
                spin(0.05)
                self.assertEqual((core.open_sessions, len(core.poll_reads)), (0, 0))


class Mute(BackendCase):
    def test_mute_goes_to_pipewire_off_air_and_on_air(self):
        from opensc3.model import Live
        for live in (Live.OFF, Live.ON):
            with self.subTest(live=live):
                core, b = self.make(live=live)
                b.start()
                self.assertTrue(wait_until(lambda b=b: b.property("audioPresent")))
                b.toggleMicMute()
                self.assertTrue(wait_until(lambda b=b: b.property("pipewireMute")))
                self.assertEqual([(c[0], c[1]) for c in core.mute_calls], [(41, True)])
                b.setMicMute(False)
                self.assertTrue(wait_until(lambda b=b: not b.property("pipewireMute")))
                self.assertEqual([(c[0], c[1]) for c in core.mute_calls], [(41, True), (41, False)])
                self.assertFalse(b.property("muteMic"))  # аппаратный Mute не тронут: записи в SC3 нет

    def test_mute_without_pipewire_nodes(self):
        core, b = self.make("disconnected")
        b.start()
        spin(0.05)
        b.toggleMicMute()
        self.assertTrue(wait_until(lambda: "PipeWire" in b.state.acp_note))
        self.assertEqual(core.mute_calls, [])

    def test_audio_worker_pipewire_recovery(self):
        from opensc3.app.backend import AudioWorker
        from opensc3.app.fake import FakeCore, FakeNodes
        core = FakeCore("normal")
        worker = AudioWorker(core)
        nodes_seen = []
        mute_seen = []
        worker.nodesSeen.connect(nodes_seen.append)
        worker.muteSeen.connect(mute_seen.append)
        worker._scan()
        self.assertEqual(nodes_seen, [True])
        self.assertEqual(mute_seen[-1], False)
        # Симуляция перезапуска PipeWire: старый source_id перестал отвечать (get_mute → None),
        # затем find_sc3() возвращает новый узел id=99.
        core.pw_muted = None
        core.nodes = FakeNodes(source_id=99)
        worker._tick()
        self.assertEqual(nodes_seen, [True, True])
        self.assertEqual(worker._nodes.source_id, 99)
        # В пределах кулдауна (4 с) повторного скана нет.
        worker._tick()
        self.assertEqual(len(nodes_seen), 2)
        core.pw_muted = True
        worker._last_rescan -= 5.0
        worker._tick()
        self.assertEqual(mute_seen[-1], True)


class Levels(BackendCase):
    def test_levels_only_while_window_visible(self):
        _, b = self.make()
        b.start()
        b.set_window_visible(True)
        self.assertTrue(wait_until(lambda: b.property("levelOut") > 0.3))
        b.set_window_visible(False)
        self.assertTrue(wait_until(lambda: b.property("levelOut") == 0.0 and b.property("levelIn") == 0.0))


class TrayMenu(BackendCase):
    """Меню и значок трея по состоянию. Значок не показывается (без show() он нигде не регистрируется)."""

    @staticmethod
    def drop_tray(tray) -> None:
        """Удалить трей сейчас (до бэкенда — его родителя), а не отложенным событием, которое переживёт тест."""
        from PySide6.QtCore import QCoreApplication, QEvent
        tray.deleteLater()
        QCoreApplication.sendPostedEvents(tray, QEvent.Type.DeferredDelete)

    def test_tray_follows_state_and_mutes_through_pipewire(self):
        from opensc3.app.tray import Tray
        core, b = self.make()
        calls = []
        tray = Tray(b, show_window=lambda: calls.append("show"), toggle_window=lambda: calls.append("toggle"),
                    quit_app=lambda: calls.append("quit"), visible=False)
        self.addCleanup(self.drop_tray, tray)
        self.assertFalse(tray.icon.icon().isNull())
        self.assertFalse(tray.mute.isEnabled())          # узлов PipeWire ещё не видели
        b.start()
        self.assertTrue(wait_until(lambda: tray.mute.isEnabled()))
        tray.mute.trigger()                              # «Заглушить микрофон» → PipeWire
        self.assertTrue(wait_until(lambda: tray.mute.isChecked() and b.property("pipewireMute")))
        self.assertEqual([(c[0], c[1]) for c in core.mute_calls], [(41, True)])
        self.assertIn("PipeWire", tray.icon.toolTip())
        prof_texts = [a.text() for a in tray.profiles_menu.actions() if not a.isSeparator()]
        self.assertEqual(prof_texts, ["Подкаст", "Стрим", "Радио", "Студия", "Без обработки"])
        self.assertFalse(tray.profiles_menu.actions()[0].isEnabled())   # предохранитель выключен
        top_texts = [a.text() for a in tray.menu.actions() if not a.isSeparator() and a.isVisible()]
        self.assertIn("Профили", top_texts)
        self.assertIn("A/B переключение", top_texts)
        self.assertIn("Вернуть как было", top_texts)
        self.assertIn("Заглушить микрофон", top_texts)
        self.assertIn("Обновить", top_texts)
        self.assertIn("Показать окно", top_texts)
        self.assertIn("Выход", top_texts)
        b.setWriteEnabled(True)
        b.set_window_visible(True)
        self.assertTrue(wait_until(lambda: tray.profiles_menu.actions()[0].isEnabled(), timeout=3))
        self.assertTrue(tray.profiles_menu.actions()[1].isEnabled())
        self.assertTrue(tray.profiles_menu.actions()[2].isEnabled())
        # Переключение языка и динамический пользовательский профиль в трее.
        b.setLanguage("en")
        self.assertTrue(wait_until(lambda: b.property("lang") == "en"))
        en_prof_texts = [a.text() for a in tray.profiles_menu.actions() if not a.isSeparator()]
        self.assertEqual(en_prof_texts, ["Podcast", "Stream", "Radio", "Studio", "Clean"])
        en_top_texts = [a.text() for a in tray.menu.actions() if not a.isSeparator() and a.isVisible()]
        self.assertIn("Profiles", en_top_texts)
        self.assertIn("Mute microphone", en_top_texts)
        self.assertIn("Quit", en_top_texts)
        self.assertIn("microphone muted (PipeWire)", tray.icon.toolTip())
        self.assertTrue(wait_until(lambda: all(n in b.state.sc3.nodes for n in R.DSP_NODES), timeout=3))
        b.saveProfile("custom_stream", "Stream Voice")
        self.assertTrue(wait_until(lambda: any("Stream Voice" == a.text() for a in tray.profiles_menu.actions())))


class Track2DConfigAndI18n(BackendCase):
    def test_dsp_metrics_and_lazy_section_nodes(self):
        core, b = self.visible(full_set_first=True)
        self.assertEqual((b.property("dspLoadPct"), b.property("dspRamPct")), (-1, -1))
        self.assertTrue(wait_until(lambda: b.property("dspLoadPct") == 86 and b.property("dspRamPct") == 31, timeout=4))
        b.requestSectionNodes("bogus")
        self.assertIn("Неизвестная секция", b.property("acpNote"))
        b.requestSectionNodes("mic")
        self.assertTrue(wait_until(lambda: "hwInput" in b.property("dsp")
                                   and "pga1" in b.property("dsp")["hwInput"]
                                   and "adc" in b.property("dsp")["hwInput"]
                                   and "agc" in b.property("dsp")["hwInput"]
                                   and "monEq" in b.property("dsp")
                                   and "drcMon" in b.property("dsp"), timeout=5))
        self.assertNotIn(0x06, R.POLL_CYCLE)
        self.assertNotIn(0x08, R.POLL_CYCLE)
        self.assertEqual(core.reads, 0)

    def test_language_switch_emits_all_signals_and_translates(self):
        _core, b = self.make()
        counts = {"settings": 0, "profile": 0, "panel": 0, "dsp": 0}
        b.settingsChanged.connect(lambda: counts.__setitem__("settings", counts["settings"] + 1))
        b.profileChanged.connect(lambda: counts.__setitem__("profile", counts["profile"] + 1))
        b.panelChanged.connect(lambda: counts.__setitem__("panel", counts["panel"] + 1))
        b.dspChanged.connect(lambda: counts.__setitem__("dsp", counts["dsp"] + 1))
        self.assertEqual(b.tr("profile.podcast"), "Подкаст")
        b.setLanguage("en")
        self.assertEqual(b.property("lang"), "en")
        self.assertEqual(b.tr("profile.podcast"), "Podcast")
        self.assertEqual(b.property("config")["ui"]["language"], "en")
        self.assertEqual(b.property("profiles")[0]["name"], "Podcast")
        self.assertEqual(b.property("voices")[0]["title"], "Male")
        self.assertGreater(counts["settings"], 0)
        self.assertGreater(counts["profile"], 0)
        self.assertGreater(counts["panel"], 0)
        self.assertGreater(counts["dsp"], 0)
        b.setLanguage("de")  # неподдерживаемый язык игнорируется
        self.assertEqual(b.property("lang"), "en")
        b.setLanguage("ru")
        self.assertEqual(b.tr("profile.podcast"), "Подкаст")

    def test_double_processing_warning(self):
        core, b = self.visible(full_set_first=False)
        self.assertTrue(wait_until(lambda: all(n in b.state.sc3.nodes for n in R.DSP_NODES), timeout=4))
        self.assertFalse(b.property("doubleProcessingWarning"))
        core.companion_nodes.add("ext-filter")
        b.updateConfig({"pipewire.companion_filter_node": "ext-filter", "pipewire.warn_double_processing": True})
        self.assertTrue(wait_until(lambda: b.property("doubleProcessingWarning"), timeout=4))
        b.updateConfig({"pipewire.warn_double_processing": False})
        self.assertTrue(wait_until(lambda: not b.property("doubleProcessingWarning"), timeout=4))


class DaemonIpcMode(unittest.TestCase):
    def test_backend_ipc_mode_with_offline_daemon(self):
        import asyncio
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock

        from opensc3 import write as W
        from opensc3.app.backend import Backend
        from opensc3.app.fake import FakeCore
        from opensc3.daemon import Daemon

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sock = root / "sc3d.sock"
            cfg_path = root / "config.toml"
            base_path = root / "factory-v22.json"
            journal_path = root / "writes.jsonl"
            env_patch = {
                "XDG_CONFIG_HOME": str(root / "cfg"),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"),
            }
            with mock.patch.dict(os.environ, env_patch):
                daemon_core = FakeCore("normal", time_scale=40.0)
                daemon = Daemon(
                    daemon_core,
                    socket_path=sock,
                    config_path=cfg_path,
                    baseline_path=base_path,
                    journal_path=journal_path,
                )
                ready = threading.Event()
                loop_holder: list[asyncio.AbstractEventLoop] = []

                def run_daemon() -> None:
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    loop_holder.append(loop)
                    loop.run_until_complete(daemon.start())
                    ready.set()
                    try:
                        loop.run_forever()
                    finally:
                        loop.run_until_complete(daemon.stop())
                        loop.close()

                t = threading.Thread(target=run_daemon, name="test-sc3d", daemon=True)
                t.start()
                self.addCleanup(lambda: (
                    loop_holder[0].call_soon_threadsafe(loop_holder[0].stop) if loop_holder else None,
                    t.join(timeout=5.0),
                ))
                self.assertTrue(ready.wait(timeout=5.0))

                client_core = FakeCore("normal", time_scale=40.0)
                b = Backend(client_core, use_daemon=True, socket_path=sock)
                self.addCleanup(b.stop)
                b.set_window_visible(True)
                b.start()
                self.assertTrue(wait_until(lambda: b.property("daemonConnected") and b.property("connected"), timeout=5))
                self.assertTrue(wait_until(lambda: daemon.meter_running, timeout=4))
                self.assertTrue(wait_until(lambda: all(n in b.state.sc3.nodes for n in R.DSP_NODES), timeout=5))
                self.assertTrue(wait_until(lambda: b.property("dspLoadPct") == 86, timeout=5))
                self.assertEqual(client_core.sessions_opened, 0)
                self.assertEqual(client_core.mute_calls, [])

                b.setWriteTier("dsp_safe")
                self.assertTrue(wait_until(lambda: b.property("writeTier") == "dsp_safe", timeout=4))
                self.assertTrue(b.property("writeEnabled"))

                b.patchParams([["mic.trim", 3.0]])
                self.assertTrue(wait_until(lambda: daemon_core.sc3_nodes[R.MIC_TRIM][2] == W.q12(3.0), timeout=5))

                b.captureFactory()
                self.assertTrue(wait_until(lambda: b.property("factoryAvailable"), timeout=4))

                b.saveProfile("ipc_prof", "IPC Profile")
                self.assertTrue(wait_until(lambda: any(r["action"] == "ipc_prof" for r in b.property("profiles")), timeout=4))
                b.deleteProfile("ipc_prof")
                self.assertTrue(wait_until(lambda: all(r["action"] != "ipc_prof" for r in b.property("profiles")), timeout=4))

                b.requestSectionNodes("mic")
                self.assertTrue(wait_until(lambda: "hwInput" in b.property("dsp"), timeout=5))

                b.setMicMute(True)
                self.assertTrue(wait_until(lambda: b.property("pipewireMute"), timeout=4))
                self.assertEqual(client_core.mute_calls, [])
                self.assertEqual([(c[0], c[1]) for c in daemon_core.mute_calls], [(41, True)])

                b.set_window_visible(False)
                self.assertTrue(wait_until(lambda: not daemon.meter_running, timeout=4))
                self.assertEqual(client_core.sessions_opened, 0)


class Shape(BackendCase):
    def test_backend_has_every_demo_state_property(self):
        from PySide6.QtCore import QObject

        from tests.test_app_view import demo_names
        _, b = self.make()
        meta = b.metaObject()
        first = QObject.staticMetaObject.propertyCount()   # objectName — от QObject
        names = {meta.property(i).name() for i in range(first, meta.propertyCount())}
        self.assertEqual(names, demo_names())
        for slot in (
            "refresh()",
            "toggleMicMute()",
            "tr(QString)",
            "patchParams(QVariant)",
            "applyProfile(QString)",
            "saveProfile(QString,QString)",
            "deleteProfile(QString)",
            "abToggle()",
            "captureFactory()",
            "setWriteTier(QString)",
            "updateConfig(QVariant)",
            "setLanguage(QString)",
            "requestSectionNodes(QString)",
            "clearNote()",
            "setRtaEnabled(bool)",
            "startVoiceCheck()",
            "playVoiceCheck()",
            "stopVoiceCheck()",
            "copyText(QString)",
            "profileDiff(QString)",
            "duplicateProfile(QString,QString,QString)",
            "exportProfileToml(QString)",
            "importProfileToml(QString,QString)",
            "saveVoice(QString,QString)",
            "applyVoice(QString)",
            "deleteVoice(QString)",
        ):
            self.assertGreaterEqual(meta.indexOfMethod(slot), 0, slot)

    def test_profile_lifecycle_and_voices_crud(self):
        from opensc3 import write as W
        core, b = self.visible("write")
        self.assertTrue(wait_until(lambda: all(n in b.state.sc3.nodes for n in R.DSP_NODES), timeout=4))
        rows = b.property("profiles")
        podcast_row = next(r for r in rows if r["action"] == "podcast")
        undo_row = next(r for r in rows if r["action"] == "undo")
        self.assertEqual(podcast_row["slug"], "podcast")
        self.assertEqual(undo_row["slug"], "")

        diff_rows = b.profileDiff("podcast")
        self.assertTrue(diff_rows)
        self.assertEqual(set(diff_rows[0]), {"key", "now", "target", "same"})

        b.duplicateProfile("podcast", "pod_copy", "Подкаст копия")
        self.assertTrue(wait_until(lambda: any(r["slug"] == "pod_copy" for r in b.property("profiles")), timeout=2))
        toml_text = b.exportProfileToml("pod_copy")
        self.assertIn('name = "pod_copy"', toml_text)

        err_reserved = b.importProfileToml(toml_text.replace("pod_copy", "podcast"), "")
        self.assertTrue(err_reserved)
        imp_err = b.importProfileToml(toml_text.replace("pod_copy", "pod_imp"), "")
        self.assertEqual(imp_err, "")
        self.assertTrue(wait_until(lambda: any(r["slug"] == "pod_imp" for r in b.property("profiles")), timeout=2))

        b.requestSectionNodes("voice")
        self.assertTrue(wait_until(lambda: all(n in b.state.sc3.nodes for n in R.SECTION_NODES["voice"]), timeout=4))
        b.saveVoice("my_voice", "Мой голос")
        self.assertTrue(wait_until(lambda: any(v["name"] == "my_voice" for v in b.property("voices")), timeout=2))
        b.setWriteTier("dsp_full")
        b.applyVoice("robot")
        self.assertTrue(wait_until(lambda: core.sc3_nodes[W.VC_PRO][0] == 1, timeout=4))
        b.deleteVoice("my_voice")
        self.assertTrue(wait_until(lambda: all(v["name"] != "my_voice" for v in b.property("voices")), timeout=2))

    def test_rta_voice_check_and_overlay_url(self):
        from opensc3.model import Live
        core, b = self.visible()
        self.assertEqual(b.property("overlayUrl"), "http://127.0.0.1:4466/")
        b.updateConfig({"obs": {"overlay_ws_port": 4477}})
        self.assertTrue(wait_until(lambda: b.property("overlayUrl") == "http://127.0.0.1:4477/", timeout=2))

        b.setRtaEnabled(True)
        self.assertTrue(b.property("rtaEnabled"))
        self.assertTrue(wait_until(lambda: len(b.property("rtaBins")) == 32, timeout=2))
        b.set_window_visible(False)
        self.assertTrue(wait_until(lambda: b.property("rtaBins") == [], timeout=2))
        b.setRtaEnabled(False)
        b.set_window_visible(True)

        b.startVoiceCheck()
        self.assertEqual(b.property("voiceCheckState"), "recording")
        self.assertTrue(wait_until(lambda: b.property("voiceCheckHasClip") and b.property("voiceCheckState") == "idle", timeout=2))
        b.playVoiceCheck()
        self.assertEqual(b.property("voiceCheckState"), "playing")
        self.assertTrue(wait_until(lambda: b.property("voiceCheckState") == "idle", timeout=2))

        # Refused during Live.ON
        core.live = Live.ON
        self.assertTrue(wait_until(lambda: b.property("live") == "on", timeout=3))
        b.startVoiceCheck()
        self.assertEqual(b.property("voiceCheckState"), "idle")
        self.assertTrue(b.property("voiceCheckNote"))
        b.copyText("http://127.0.0.1:4477/")

    def test_daemon_snapshot_dsp_metrics_and_trim_coalescing(self):
        from pathlib import Path

        from opensc3 import ipc
        from opensc3.app.backend import Backend
        from opensc3.app.fake import FakeCore
        from opensc3.model import AppState, Channel, Link, Live, Sc3State
        b = Backend(FakeCore("write"), use_daemon=True, socket_path=Path("/tmp/nonexistent-sc3d.sock"))
        try:
            st = AppState(
                sc3=Sc3State(link=Link.CONNECTED, firmware="V22", dsp_load=0.72, mic=Channel(trim_db=0.0)),
                live=Live.OFF,
            )
            b._apply_ipc_snapshot({
                "state": ipc.serialize_state(st),
                "dsp_metrics": {"cpuPct": 72, "ramPct": 58},
                "active_job": None,
            })
            self.assertEqual(b.property("dspLoadPct"), 72)
            self.assertEqual(b.property("dspRamPct"), 58)

            enqueued = []
            b._ipc_enqueue = lambda m, p=None, **kw: enqueued.append((m, p))
            b._daemon_connected = True
            b._polling = True
            b._write_enabled = True
            b._write_tier = "dsp_safe"
            b._state = st
            b.setMicTrim(1.0)
            b.setMicTrim(2.5)
            b._flush_daemon_patch()
            self.assertEqual(enqueued, [("params.patch", {"items": [["mic.trim", 2.5]]})])
        finally:
            b.stop()


if __name__ == "__main__":
    unittest.main()
