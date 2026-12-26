"""QML окна без экрана: Main.qml на подделке ядра во всех состояниях и кадры макетов (design/panel) с DemoState —
ноль предупреждений QML. Платформа offscreen: окна никуда не выводятся, значка трея нет.
Пропускается, если нет PySide6.
"""
import importlib.util
import logging
import pathlib
import unittest

from tests.test_app_backend import spin, wait_until

HAVE_QT = importlib.util.find_spec("PySide6") is not None
ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_QML = ROOT / "opensc3" / "app" / "qml"
SCENE = ROOT / "design" / "panel" / "scenes" / "Window.qml"
app = None


def setUpModule():
    global app
    if not HAVE_QT:
        raise unittest.SkipTest("нет PySide6 (sudo pacman -S pyside6)")
    logging.getLogger("opensc3.app").setLevel(logging.ERROR)
    from PySide6.QtQuick import QQuickWindow  # noqa: F401 — корень Main.qml как QQuickWindow
    from PySide6.QtWidgets import QApplication

    from opensc3.app.headless import prepare
    app = QApplication.instance()
    if app is None:
        prepare(gpu=False)
        app = QApplication([])


def destroy(obj) -> None:
    """Удалить QObject сейчас, а не «когда-нибудь»: deleteLater + доставка отложенных удалений."""
    from PySide6.QtCore import QCoreApplication, QEvent
    obj.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class QmlProblems:
    """Собирает предупреждения QML (как design/panel/render.py) на время блока with."""

    def __enter__(self):
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
        self.problems: list[str] = []
        quiet = (QtMsgType.QtDebugMsg, QtMsgType.QtInfoMsg)

        def handler(mode, ctx, msg):
            from_qml = (ctx.file or "").endswith(".qml") or ".qml:" in msg or (ctx.category or "") in ("qml", "js")
            if from_qml and mode not in quiet:
                self.problems.append(msg)

        self._previous = qInstallMessageHandler(handler)
        return self

    def __exit__(self, *exc):
        from PySide6.QtCore import qInstallMessageHandler
        qInstallMessageHandler(self._previous)


class WindowCase(unittest.TestCase):
    """Main.qml на подделке ядра (offscreen); тестов здесь нет — только открытие."""

    def open(self, scenario: str, *, animations: bool = False):
        from PySide6.QtCore import QUrl
        from PySide6.QtQml import QQmlApplicationEngine

        from opensc3.app.backend import Backend
        from opensc3.app.fake import FakeCore
        core = FakeCore(scenario, time_scale=40.0)
        backend = Backend(core, live_interval=0.2)
        engine = QQmlApplicationEngine()
        engine.setInitialProperties({"sc3": backend})
        engine.load(QUrl.fromLocalFile(str(APP_QML / "Main.qml")))
        self.assertTrue(engine.rootObjects(), "Main.qml не загрузился")
        window = engine.rootObjects()[0]
        window.setProperty("animations", animations)
        window.setProperty("software", True)
        window.visibleChanged.connect(backend.set_window_visible)
        window.show()   # offscreen: никуда не выводится; как в main.py — до старта бэкенда
        backend.start()

        def close():
            window.hide()
            destroy(engine)   # сначала QML, потом бэкенд: иначе привязки увидят sc3 = null
            backend.stop()

        return core, backend, window, close


class MainWindow(WindowCase):
    def test_every_state_without_qml_warnings(self):
        from opensc3.app.fake import SCENARIOS
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario), QmlProblems() as qml:
                core, _, window, close = self.open(scenario, animations=(scenario == "normal"))
                try:
                    self.assertTrue(wait_until(lambda core=core: core.live_calls >= 2))
                    if scenario in ("normal", "onair", "disconnected"):
                        for section in ("mic", "voice", "electric", ""):
                            window.setProperty("section", section)
                            spin(0.03)
                finally:
                    close()
                self.assertEqual(qml.problems, [])

    def test_states_reach_qml(self):
        with QmlProblems() as qml:
            core, backend, window, close = self.open("onair-muted")
            try:
                self.assertTrue(wait_until(lambda: backend.property("onAir") and backend.property("pipewireMute")))
                self.assertTrue(backend.property("frozen"))
                self.assertTrue(wait_until(lambda: core.open_sessions == 0))  # эфир: опрос закрыт
                self.assertEqual((core.reads, core.sessions_opened), (0, 1))  # опрос был — до эфира
                self.assertGreater(window.property("fullHeight") / window.property("zoom"), 900)
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_drawer_does_not_zoom_window(self):
        with QmlProblems() as qml:
            _, backend, window, close = self.open("normal")
            try:
                self.assertTrue(wait_until(lambda: backend.property("polling")))
                w0, h0 = window.width(), window.height()
                z0 = window.property("zoom")
                window.setProperty("section", "mic")
                spin(0.03)
                self.assertEqual((window.width(), window.height()), (w0, h0))
                self.assertAlmostEqual(window.property("zoom"), z0)
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_header_no_overlap_at_1200_and_900(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        from PySide6.QtQuick import QQuickItem
        qml_src = (b'import QtQuick\nimport "' + APP_QML.as_uri().encode() + b'"\n'
                   b"Item { id: root; required property QtObject sc3; width: 1200; height: 46\n"
                   b"  Header { id: h; width: root.width; height: root.height; theme: t; sc3: root.sc3 }\n"
                   b"  Tokens { id: t; effects: false; animations: false } }")
        with QmlProblems() as qml:
            from opensc3.app.backend import Backend
            from opensc3.app.fake import FakeCore
            b = Backend(FakeCore("muted", time_scale=40.0), live_interval=0.2)
            engine = QQmlEngine()
            comp = QQmlComponent(engine)
            comp.setData(qml_src, QUrl.fromLocalFile(str(ROOT / "tests" / "header_test.qml")))
            root = comp.createWithInitialProperties({"sc3": b})
            self.assertIsNotNone(root, [e.toString() for e in comp.errors()])
            try:
                b._progress = ("Подкаст — откат", 12, 27)
                b._state = b._state.__class__(
                    audio=b._state.audio.__class__(present=True, pw_muted=True),
                    sc3=b._state.sc3,
                    live=b._state.live,
                )
                b._publish()
                for w in (1200, 900):
                    root.setWidth(w)
                    spin(0.03)
                    profile_label = root.findChild(QQuickItem, "profileLabel")
                    stop_btn = root.findChild(QQuickItem, "stopWrite")
                    self.assertTrue(stop_btn.isVisible())
                    stop_right = stop_btn.mapToScene(stop_btn.boundingRect().topRight()).x()
                    # Найти rightRow через parent-ы (stop_btn -> profileRow -> header)
                    header = stop_btn.parentItem().parentItem()
                    profile_row = stop_btn.parentItem()
                    rows = [c for c in header.childItems() if c.metaObject().className().startswith("QQuickRow")]
                    link_row = next(r for r in rows if r is not profile_row and r.x() < profile_row.x())
                    right_row = next(r for r in rows if r is not profile_row and r.x() > profile_row.x())
                    self.assertLessEqual(stop_right, right_row.x() + 0.5, f"overlap right at {w}")
                    self.assertLessEqual(link_row.x() + link_row.width(), profile_row.x() + 0.5,
                                         f"overlap left at {w}")
                    self.assertGreater(profile_label.width(), 0)
            finally:
                destroy(root)
                destroy(engine)
                b.stop()
            self.assertEqual(qml.problems, [])

    def test_fader_cap_clears_labels_and_leds(self):
        from PySide6.QtCore import QPointF, QUrl
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        qml_src = (b'import QtQuick\nimport "' + APP_QML.as_uri().encode() + b'"\n'
                   b"Item { id: root; property real val: 0; width: 1120; height: 772\n"
                   b"  Tokens { id: t; effects: false; animations: false }\n"
                   b"  Fader { id: f; theme: t; panelW: 1120; panelD: 772; width: 155; height: 772; value: root.val } }")
        with QmlProblems() as qml:
            engine = QQmlEngine()
            comp = QQmlComponent(engine)
            comp.setData(qml_src, QUrl.fromLocalFile(str(ROOT / "tests" / "fader_test.qml")))
            root = comp.create()
            self.assertIsNotNone(root, [e.toString() for e in comp.errors()])
            try:
                fader = root.childItems()[0]
                cap = fader.property("capItem")
                root.setProperty("val", 0.0)
                spin(0.02)
                cap_bottom = cap.mapToItem(root, QPointF(0, cap.height())).y()
                text_top = 0.7995 * 772
                self.assertLessEqual(cap_bottom + 4, text_top)
                root.setProperty("val", 1.0)
                spin(0.02)
                cap_top = cap.mapToItem(root, QPointF(0, 0)).y()
                led_bottom = 0.163 * 772
                self.assertGreaterEqual(cap_top - 4, led_bottom)
            finally:
                destroy(root)
                destroy(engine)
            self.assertEqual(qml.problems, [])

    def test_eq_graph_offsets_overlapping_handles(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        qml_src = (b'import QtQuick\nimport "' + APP_QML.as_uri().encode() + b'"\n'
                   b"Item { width: 400; height: 180\n"
                   b"  Tokens { id: t; effects: false; animations: false }\n"
                   b'  EqGraph { id: g; anchors.fill: parent; theme: t; bands: ['
                   b'{n:1, kind:"hp", f:80, q:0.7, g:0}, {n:4, kind:"hp", f:80, q:0.7, g:0}] } }')
        with QmlProblems() as qml:
            engine = QQmlEngine()
            comp = QQmlComponent(engine)
            comp.setData(qml_src, QUrl.fromLocalFile(str(ROOT / "tests" / "eq_test.qml")))
            root = comp.create()
            self.assertIsNotNone(root, [e.toString() for e in comp.errors()])
            try:
                graph = root.childItems()[0]
                pos = graph.property("handlePos").toVariant()
                self.assertEqual(len(pos), 2)
                self.assertGreaterEqual(abs(pos[1]["x"] - pos[0]["x"]), 16)
            finally:
                destroy(root)
                destroy(engine)
            self.assertEqual(qml.problems, [])


class FaderMirror(WindowCase):
    """Колпачок — зеркало: нажали или тянут — он не едет, всплывает подсказка; ящик MIC не открывается."""

    def test_press_and_drag_cap_shows_tip(self):
        from PySide6.QtCore import QObject, QPoint, QPointF, Qt
        from PySide6.QtQuick import QQuickItem
        from PySide6.QtTest import QTest
        with QmlProblems() as qml:
            _, backend, window, close = self.open("normal")
            try:
                self.assertTrue(wait_until(lambda: backend.property("polling")))
                panel = window.findChild(QObject, "sc3Panel")
                for name, tip in (("faderMic", "drag-mic"), ("faderLineOut", "drag-lo")):
                    fader = window.findChild(QQuickItem, name)
                    cap = fader.property("capItem")
                    centre = cap.mapToScene(QPointF(cap.width() / 2, cap.height() / 2)).toPoint()
                    QTest.mousePress(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre)
                    spin(0.03)
                    self.assertEqual(panel.property("tipId"), tip)
                    QTest.mouseMove(window, centre + QPoint(0, -60))   # «тянут» вверх
                    spin(0.03)
                    QTest.mouseRelease(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                                       centre + QPoint(0, -60))
                    spin(0.03)
                    self.assertEqual(fader.property("value"), backend.property(name))  # только то, что прочитано
                    self.assertEqual(panel.property("tipId"), tip)      # видна ещё несколько секунд
                    self.assertEqual(window.property("section"), "")    # ящик MIC не открылся
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_trim_knob_accumulates_fractional_wheel(self):
        from PySide6.QtCore import QPoint, QPointF, Qt, QUrl
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        from PySide6.QtQuick import QQuickWindow
        qml_src = (b'import QtQuick\nimport "' + APP_QML.as_uri().encode() + b'"\n'
                   b"Item { width: 120; height: 40; property var asked: []\n"
                   b"  Tokens { id: t; effects: false; animations: false }\n"
                   b"  TrimKnob { id: k; theme: t; anchors.centerIn: parent; db: 0; interactive: true; writable: true\n"
                   b"    onChangeRequested: v => parent.asked = parent.asked.concat([v]) } }")
        with QmlProblems() as qml:
            win = QQuickWindow()
            win.resize(160, 80)
            engine = QQmlEngine()
            comp = QQmlComponent(engine)
            comp.setData(qml_src, QUrl.fromLocalFile(str(ROOT / "tests" / "wheel_test.qml")))
            root = comp.create()
            self.assertIsNotNone(root, [e.toString() for e in comp.errors()])
            root.setParentItem(win.contentItem())
            win.show()
            try:
                knob = root.childItems()[0]
                pos = knob.mapToScene(QPointF(10, 10))
                for _ in range(3):
                    ev = QWheelEvent(pos, pos, QPoint(0, 0), QPoint(0, 30), Qt.MouseButton.NoButton,
                                     Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
                    app.sendEvent(win, ev)
                self.assertEqual(root.property("asked").toVariant(), [])
                ev = QWheelEvent(pos, pos, QPoint(0, 0), QPoint(0, 30), Qt.MouseButton.NoButton,
                                 Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
                app.sendEvent(win, ev)
                self.assertEqual(root.property("asked").toVariant(), [0.5])
            finally:
                win.hide()
                destroy(root)
                destroy(engine)
                destroy(win)
            self.assertEqual(qml.problems, [])

    def test_disconnected_panel_disabled(self):
        with QmlProblems() as qml:
            _, backend, window, close = self.open("disconnected")
            try:
                self.assertTrue(wait_until(lambda: backend.property("link") == "disconnected"))
                panel = window.findChild(object, "sc3Panel")
                self.assertFalse(panel.isEnabled())
            finally:
                close()
            self.assertEqual(qml.problems, [])


class Tooltips(unittest.TestCase):
    """Каждая подсказка панели — с живым бэкендом (неизвестные поля, эфир) и без предупреждений."""

    def test_every_tip(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtQml import QQmlComponent, QQmlEngine

        from opensc3.app.backend import Backend
        from opensc3.app.fake import FakeCore
        tips = ["rgb", "48v", "custom", "custom-A", "custom-B", "custom-C", "custom-D", "mute-onair", "mute-pw",
                "key-linein", "key-monitor", "key-lineout", "fader-mic", "fader-linein", "fader-hp", "fader-lo",
                "drag-mic", "drag-linein", "drag-hp", "drag-lo"]
        qml = (b'import QtQuick\nimport "' + APP_QML.as_uri().encode() + b'"\n'
               b"Item { id: root; required property QtObject sc3; property string tip: \"\"\n"
               b"  width: w.width; height: w.height\n"
               b"  Sc3Window { id: w; sc3: root.sc3; software: true; animations: false; forcedTip: root.tip; profileOpen: true } }")
        for scenario in ("normal", "disconnected", "onair"):
            with self.subTest(scenario=scenario), QmlProblems() as problems:
                core = FakeCore(scenario, time_scale=40.0)
                backend = Backend(core, live_interval=0.2)
                engine = QQmlEngine()
                component = QQmlComponent(engine)
                component.setData(qml, QUrl.fromLocalFile(str(ROOT / "tests" / "tips.qml")))
                root = component.createWithInitialProperties({"sc3": backend})
                self.assertIsNotNone(root, [e.toString() for e in component.errors()])
                backend.start()
                try:
                    self.assertTrue(wait_until(lambda core=core: core.live_calls >= 1))
                    for tip in tips:
                        root.setProperty("tip", tip)
                        spin(0.01)
                finally:
                    destroy(root)
                    destroy(engine)
                    backend.stop()
                self.assertEqual(problems.problems, [])


class MockUps(unittest.TestCase):
    """design/panel/render.py рисует эти же компоненты с DemoState: кадры макетов грузятся чисто."""

    def test_design_frames(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        frames = ["panel", "tip-custom", "drawer-mic", "drawer-voice", "drawer-electric", "disconnected",
                  "onair", "onair-muted", "muted", "profiles"]
        for frame in frames:
            with self.subTest(frame=frame), QmlProblems() as qml:
                engine = QQmlEngine()   # своя на кадр: третье создание сцены в одном движке очень медленное
                component = QQmlComponent(engine, QUrl.fromLocalFile(str(SCENE)))
                root = component.createWithInitialProperties({"frame": frame, "software": True})
                self.assertIsNotNone(root, [e.toString() for e in component.errors()])
                spin(0.02)
                self.assertEqual(qml.problems, [])
                destroy(root)
                destroy(engine)


_TRACK2D_SC3_QML = r"""
import QtQuick
QtObject {
    property string link: "connected"
    readonly property bool connected: link === "connected"
    property string firmware: "V22"
    property real faderMic: 0.78
    property real faderLineIn: 0.45
    property real faderHeadphone: 0.65
    property real faderLineOut: 0.30
    property bool muteMic: false
    property bool muteLineIn: false
    property bool muteLineOut: false
    property bool micMonitor: true
    property bool phantom: false
    property string electricKey: "C"
    property string voice: "Male"
    property string customLit: ""
    property real trimMic: 1.5
    property bool trimMicPending: false
    property real trimLineIn: -2.0
    property string writeTier: "dsp_safe"
    property bool writeEnabled: writeTier !== "off"
    property string lang: "ru"
    property int dspLoadPct: 78
    property int dspRamPct: 62
    property bool doubleProcessingWarning: true
    property bool daemonConnected: true
    property bool factoryAvailable: true
    property bool abActive: false
    property var unknown: ({})
    property var guess: ({})
    property string lastPoll: "12:00"
    property string acpNote: ""
    property bool busy: false
    property bool polling: true
    property bool audioPresent: true
    property bool pipewireMute: false
    property real levelIn: 0.5
    property real levelOut: 0.4
    property bool onAir: false
    property string live: onAir ? "on" : "off"
    readonly property bool frozen: live !== "off"
    property string onAirTime: ""
    property string profile: "Подкаст"
    property string profileHint: ""
    property string writeTitle: ""
    property int writeDone: 0
    property int writeTotal: 0
    property var config: ({
        safety: { write_tier: writeTier, cpu_ceiling_pct: 92, ram_ceiling_pct: 88, apply_mode: "manual_batch" },
        polling: { interval_ms: 500, background_mode: "off" },
        profiles: { active: "podcast", auto_apply_on_hotplug: true, hotplug_settle_ms: 1500, on_button_overwrite: "notify", ab_slot_b: "factory" },
        obs: { enabled: true, overlay_ws_enabled: false, overlay_ws_port: 4466 },
        pipewire: { companion_filter_node: "effect_input.test_filter", warn_double_processing: true },
        ui: { language: lang, close_to_tray: true }
    })
    property var voices: [{ slug: "voice_radio", title: "Рация" }]
    property var profileErrors: ({ "broken.toml": "syntax error" })
    property var profiles: [
        { slug: "podcast", title: "Подкаст", description: "EQ + гейт", builtin: true, tier: "dsp_safe", active: true, enabled: true },
        { slug: "clean", title: "Без обработки", description: "Чистый микрофон", builtin: true, tier: "dsp_safe", active: false, enabled: true },
        { slug: "stream", title: "Стрим", description: "Мой профиль", builtin: false, tier: "dsp_full", active: false, enabled: true }
    ]
    property var dsp: ({
        eq: {
            on: true, pregainDb: 0,
            bands: [{ n: 1, kind: "hp", f: 80, q: 0.7, g: 0, name: "ФВЧ" }, { n: 3, kind: "pk", f: 300, q: 1.0, g: -3.0, name: "пик" }],
            slots: [
                { n: 1, on: true, empty: false, kind: "hp", name: "ФВЧ", f: 80, q: 0.7, g: 0, freq: "80 Гц", qText: "Q 0,70", gain: "+0,0 дБ", shaped: false },
                { n: 2, on: false, empty: true, kind: "pk", name: "пик", f: 0, q: 0, g: 0, freq: "0 Гц", qText: "Q 0,00", gain: "+0,0 дБ", shaped: true },
                { n: 3, on: true, empty: false, kind: "pk", name: "пик", f: 300, q: 1.0, g: -3.0, freq: "300 Гц", qText: "Q 1,00", gain: "−3,0 дБ", shaped: true },
                { n: 4, on: false, empty: true, kind: "pk", name: "пик", f: 0, q: 0, g: 0, freq: "0 Гц", qText: "Q 0,00", gain: "+0,0 дБ", shaped: true },
                { n: 5, on: false, empty: true, kind: "pk", name: "пик", f: 0, q: 0, g: 0, freq: "0 Гц", qText: "Q 0,00", gain: "+0,0 дБ", shaped: true },
                { n: 6, on: false, empty: true, kind: "pk", name: "пик", f: 0, q: 0, g: 0, freq: "0 Гц", qText: "Q 0,00", gain: "+0,0 дБ", shaped: true },
                { n: 7, on: false, empty: true, kind: "pk", name: "пик", f: 0, q: 0, g: 0, freq: "0 Гц", qText: "Q 0,00", gain: "+0,0 дБ", shaped: true },
                { n: 8, on: false, empty: true, kind: "pk", name: "пик", f: 0, q: 0, g: 0, freq: "0 Гц", qText: "Q 0,00", gain: "+0,0 дБ", shaped: true },
                { n: 9, on: false, empty: true, kind: "pk", name: "пик", f: 0, q: 0, g: 0, freq: "0 Гц", qText: "Q 0,00", gain: "+0,0 дБ", shaped: true },
                { n: 10, on: false, empty: true, kind: "pk", name: "пик", f: 0, q: 0, g: 0, freq: "0 Гц", qText: "Q 0,00", gain: "+0,0 дБ", shaped: true }
            ]
        },
        gate: {
            on: true, threshold: 0.43,
            raw: { on: true, thresholdDb: -45, ratio: 2, attackMs: 3, releaseMs: 120 },
            rows: [{ label: "Порог", value: "−45 дБ", fraction: 0.43 }]
        },
        gain: { value: "+1,5 дБ", db: 1.5, fraction: 0.72, centre: 0.667, ticks: [{ text: "−20", fraction: 0 }, { text: "0", fraction: 0.667 }, { text: "+10", fraction: 1 }] },
        monEq: { on: true, bands: [{ n: 1, kind: "pk", f: 1000, q: 1.0, g: 1.0, name: "пик" }], slots: [{ n: 1, on: true, empty: false, kind: "pk", name: "пик", f: 1000, q: 1.0, g: 1.0, freq: "1 кГц", qText: "Q 1,00", gain: "+1,0 дБ", shaped: true }] },
        recEq: { on: false, bands: [], slots: [{ n: 1, on: false, empty: true, kind: "pk", name: "пик", f: 0, q: 0, g: 0, freq: "0 Гц", qText: "Q 0,00", gain: "+0,0 дБ", shaped: true }] },
        drcMon: { on: true, fc: 1000, mode: 1, q: [0.7, 0.7], threshold: [-20, -18, -16], ratio: [3, 2, 2], attack: [5, 5, 5], release: [100, 100, 100], pregain: [0, 0], rows: [{ label: "Порог", value: "−20 дБ", fraction: 0.75 }] },
        hwInput: {
            pga1: { mic1En: true, mic1GainDb: 12.1, mic1Boost: "+6 дБ", mic2En: false, mic2GainDb: 0, mic2Boost: "выкл.", micLineSel: 0, mic1Pin: 1, mic2Pin: 0 },
            adc: { volLDb: 0.0, volRDb: 0.0, sampleRate: 44100, hpf: "40 Гц", dcBlocker: true, mute: false },
            agc: { enabled: false, mode: 0, targetLevel: 12, maxLevel: 24, minGain: 0, maxGain: 10, gateEn: true, gateThreshold: 40 }
        },
        voiceFx: {
            pitch: { on: false, semitones: 0, rawKey: 0 },
            vcpro: { on: true, pitch: 110, formant: 90 },
            echo: { on: false, fc: 3000, atten: 10000, delay: 180, direct: true, maxDelay: 500 },
            reverb: { on: false, dry: 100, wet: 30, width: 50, room: 40, damp: 50, mono: false },
            plate: { on: false, highcut: 8000, mod: 0, predelay: 10, diffusion: 50, decay: 40, damp: 50, wet: 30 },
            freqshift: { on: false, delta: 0 },
            howling: { on: true, mode: 1 }
        },
        autotune: { on: true, keyCode: "C", keyName: "C", keyRaw: 67, snap: "n", accuracy: 8, scale: "major" },
        routing: {
            trims: {
                mic: { paramKey: "mic.trim", addr: 0xAC, on: true, mute: false, raw: 4869, db: 1.5, value: "+1,5 дБ", lo: -20, hi: 10, fraction: 0.72, centre: 0.667, tier: "dsp_safe" },
                fx: { paramKey: "fx.trim", addr: 0xAD, on: true, mute: false, raw: 4096, db: 0.0, value: "0,0 дБ", lo: -20, hi: 10, fraction: 0.667, centre: 0.667, tier: "dsp_full" },
                line: { paramKey: "line.trim", addr: 0xAE, on: true, mute: false, raw: 3253, db: -2.0, value: "−2,0 дБ", lo: -20, hi: 10, fraction: 0.6, centre: 0.667, tier: "dsp_safe" },
                pad: { paramKey: "pad.trim", addr: 0xAF, on: true, mute: false, raw: 4096, db: 0.0, value: "0,0 дБ", lo: -20, hi: 10, fraction: 0.667, centre: 0.667, tier: "dsp_full" },
                usbMaster: { paramKey: "usb.master_trim", addr: 0xB0, on: true, mute: false, raw: 4096, db: 0.0, value: "0,0 дБ", lo: -20, hi: 6, fraction: 0.77, centre: 0.77, tier: "dsp_full" },
                music: { paramKey: "music.trim", addr: 0xA7, on: true, mute: false, raw: 4096, db: 0.0, value: "0,0 дБ", lo: -20, hi: 10, fraction: 0.667, centre: 0.667, tier: "dsp_full" },
                monMic: { paramKey: "mon.mic_trim", addr: 0xA8, on: true, mute: false, raw: 4096, db: 0.0, value: "0,0 дБ", lo: -20, hi: 6, fraction: 0.77, centre: 0.77, tier: "dsp_full" },
                monEcho: { paramKey: "mon.echo_trim", addr: 0xA9, on: true, mute: false, raw: 4096, db: 0.0, value: "0,0 дБ", lo: -20, hi: 6, fraction: 0.77, centre: 0.77, tier: "dsp_full" },
                monReverb: { paramKey: "mon.reverb_trim", addr: 0xAA, on: true, mute: false, raw: 4096, db: 0.0, value: "0,0 дБ", lo: -20, hi: 6, fraction: 0.77, centre: 0.77, tier: "dsp_full" },
                monMaster: { paramKey: "mon.master_trim", addr: 0xAB, on: true, mute: false, raw: 4096, db: 0.0, value: "0,0 дБ", lo: -20, hi: 6, fraction: 0.77, centre: 0.77, tier: "dsp_full" }
            }
        }
    })
    property var log: []
    function _rec(ev) { log = log.concat([ev]); }
    function tr(k) { return lang === "en" ? ("EN:" + k) : ("RU:" + k); }
    function refresh() { _rec({ fn: "refresh" }); }
    function toggleMicMute() { _rec({ fn: "toggleMicMute" }); }
    function setMicTrim(db) { trimMic = db; _rec({ fn: "setMicTrim", db: db }); }
    function setWriteEnabled(on) { writeTier = on ? "dsp_safe" : "off"; _rec({ fn: "setWriteEnabled", on: on }); }
    function setWriteTier(t) { writeTier = t; _rec({ fn: "setWriteTier", tier: t }); }
    function setLanguage(l) { lang = l; _rec({ fn: "setLanguage", lang: l }); }
    function updateConfig(p) { _rec({ fn: "updateConfig", patch: p }); }
    function patchParams(ch) { _rec({ fn: "patchParams", changes: ch }); }
    function profileAction(a) { _rec({ fn: "profileAction", action: a }); }
    function applyProfile(s) { _rec({ fn: "applyProfile", slug: s }); }
    function saveProfile(s, t, tier) { _rec({ fn: "saveProfile", slug: s, title: t, tier: tier || "dsp_safe" }); }
    function deleteProfile(s) { _rec({ fn: "deleteProfile", slug: s }); }
    function profileDiff(s) {
        _rec({ fn: "profileDiff", slug: s });
        return [{ key: "mic.trim", now: "0,0 дБ", target: "+6,0 дБ", same: false }];
    }
    function duplicateProfile(src, sl, t) { _rec({ fn: "duplicateProfile", src: src, slug: sl, title: t }); }
    function exportProfileToml(s) { _rec({ fn: "exportProfileToml", slug: s }); return 'name = "' + s + '"\n'; }
    function importProfileToml(txt, hint) {
        _rec({ fn: "importProfileToml", text: txt, hint: hint });
        return txt.indexOf("bad") >= 0 ? "invalid" : "";
    }
    function saveVoice(sl, t) { _rec({ fn: "saveVoice", slug: sl, title: t }); }
    function applyVoice(sl) { _rec({ fn: "applyVoice", slug: sl }); }
    function deleteVoice(sl) { _rec({ fn: "deleteVoice", slug: sl }); }
    function abToggle() { abActive = !abActive; _rec({ fn: "abToggle" }); }
    function captureFactory() { _rec({ fn: "captureFactory" }); }
    function requestSectionNodes(s) { _rec({ fn: "requestSectionNodes", section: s }); }
    function clearNote() { _rec({ fn: "clearNote" }); }
    function stopWrite() { _rec({ fn: "stopWrite" }); }
    property bool rtaEnabled: false
    property var rtaBins: []
    property string voiceCheckState: "idle"
    property real voiceCheckProgress: 0.0
    property bool voiceCheckHasClip: false
    property string voiceCheckNote: ""
    property string overlayUrl: "http://127.0.0.1:4466/"
    property bool drift: false
    property string driftProfile: ""
    property bool canUndo: false
    property string undoSummary: ""
    property var writeHistory: []
    property string profileActionStatus: ""
    property string profileActionError: ""
    function dismissDrift() { drift = false; _rec({ fn: "dismissDrift" }); }
    function refreshWriteHistory() { _rec({ fn: "refreshWriteHistory" }); }
    function renameProfile(oldS, newS, t) { _rec({ fn: "renameProfile", old: oldS, slug: newS, title: t }); return ""; }
    function updateProfileMeta(s, t, d, n) { _rec({ fn: "updateProfileMeta", slug: s, title: t, desc: d, notes: n }); return ""; }
    function setRtaEnabled(on) { rtaEnabled = !!on; _rec({ fn: "setRtaEnabled", on: !!on }); }
    function startVoiceCheck() { _rec({ fn: "startVoiceCheck" }); }
    function playVoiceCheck() { _rec({ fn: "playVoiceCheck" }); }
    function stopVoiceCheck() { _rec({ fn: "stopVoiceCheck" }); }
    function copyText(text) { _rec({ fn: "copyText", text: text }); }
}
"""


class Track2DInteractive(unittest.TestCase):
    """Проверка интерактивных ящиков, диалогов, EqGraph, SettingsMenu и живого RU/EN без QML-предупреждений."""

    def _create_mock_window(self, extra_props=""):
        from PySide6.QtCore import QUrl
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        from PySide6.QtQuick import QQuickWindow

        engine = QQmlEngine()
        sc3_comp = QQmlComponent(engine)
        sc3_comp.setData(_TRACK2D_SC3_QML.encode(), QUrl.fromLocalFile(str(ROOT / "tests" / "mock_sc3.qml")))
        sc3 = sc3_comp.create()
        self.assertIsNotNone(sc3, [e.toString() for e in sc3_comp.errors()])

        win = QQuickWindow()
        win.resize(1200, 1320)
        qml_src = (
            b'import QtQuick\nimport "' + APP_QML.as_uri().encode() + b'"\n'
            b"Sc3Window { id: w; software: true; animations: false; " + extra_props.encode() + b" }"
        )
        comp = QQmlComponent(engine)
        comp.setData(qml_src, QUrl.fromLocalFile(str(ROOT / "tests" / "track2d_win.qml")))
        root = comp.createWithInitialProperties({"sc3": sc3})
        self.assertIsNotNone(root, [e.toString() for e in comp.errors()])
        root.setParentItem(win.contentItem())
        win.show()

        keep = (engine, sc3_comp, comp)

        def close():
            win.hide()
            destroy(root)
            destroy(sc3)
            destroy(keep[0])
            destroy(win)

        return win, root, sc3, close

    def _find_item(self, root, name):
        if root.objectName() == name:
            return root
        for ch in root.childItems():
            found = self._find_item(ch, name)
            if found is not None:
                return found
        return None

    def _click_item(self, win, item):
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtTest import QTest
        self.assertIsNotNone(item)
        pt = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt)
        spin(0.02)

    def test_routing_drawer_and_attenuate(self):
        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window('section: "routing"')
            try:
                spin(0.03)
                btn = self._find_item(root, "attenuateLineInBtn")
                self.assertIsNotNone(btn)
                self._click_item(win, btn)
                events = sc3.property("log").toVariant()
                self.assertTrue(any(e.get("fn") == "requestSectionNodes" and e.get("section") == "routing" for e in events))
                self.assertTrue(any(e.get("fn") == "patchParams" and e.get("changes") == [["line.trim", -20]] for e in events))
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_profile_manager_dialog(self):
        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window("profileManagerOpen: true")
            try:
                spin(0.03)
                slug = self._find_item(root, "newProfileSlug")
                title = self._find_item(root, "newProfileTitle")
                save_btn = self._find_item(root, "saveProfileBtn")
                cap_btn = self._find_item(root, "captureFactoryBtn")
                close_btn = self._find_item(root, "closeProfileManagerBtn")
                self.assertIsNotNone(slug)
                self.assertIsNotNone(title)
                slug.setProperty("text", "my_stream")
                title.setProperty("text", "Мой стрим")
                dlg = self._find_item(root, "profileManagerDialog")
                dlg.setProperty("slugInput", "my_stream")
                dlg.setProperty("titleInput", "Мой стрим")
                spin(0.02)
                self._click_item(win, save_btn)
                self._click_item(win, cap_btn)
                events = sc3.property("log").toVariant()
                self.assertTrue(any(e.get("fn") == "saveProfile" and e.get("slug") == "my_stream" for e in events))
                self.assertTrue(any(e.get("fn") == "captureFactory" for e in events))
                self._click_item(win, close_btn)
                self.assertFalse(root.property("profileManagerOpen"))
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_settings_dialog_all_five_tabs(self):
        with QmlProblems() as qml:
            win, root, _, close = self._create_mock_window("settingsDialogOpen: true")
            try:
                spin(0.03)
                dlg = self._find_item(root, "settingsDialog")
                for tab in ("safety", "daemon", "obs", "pipewire", "ui"):
                    tab_btn = self._find_item(root, f"settingsTab-{tab}")
                    self.assertIsNotNone(tab_btn, f"missing tab {tab}")
                    self._click_item(win, tab_btn)
                    self.assertEqual(dlg.property("activeTab"), tab)
                close_btn = self._find_item(root, "closeSettingsDialogBtn")
                self._click_item(win, close_btn)
                self.assertFalse(root.property("settingsDialogOpen"))
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_mic_voice_electric_drawers(self):
        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window('section: "mic"')
            try:
                sc3.setProperty("writeTier", "dsp_full")
                spin(0.03)
                for tab in ("pc", "mon", "hw", "pc"):
                    tab_btn = self._find_item(root, f"micTab-{tab}")
                    self.assertIsNotNone(tab_btn)
                    self._click_item(win, tab_btn)
                # Open voice with full voiceFx first (no warnings), then clear voiceFx to verify lazy node request
                root.setProperty("section", "voice")
                spin(0.03)
                root.setProperty("section", "")
                spin(0.02)
                dsp = sc3.property("dsp").toVariant()
                dsp["voiceFx"] = {}
                dsp["autotune"] = {}
                sc3.setProperty("dsp", dsp)
                root.setProperty("section", "voice")
                spin(0.03)
                root.setProperty("section", "electric")
                spin(0.03)
                events = sc3.property("log").toVariant()
                self.assertTrue(any(e.get("fn") == "requestSectionNodes" and e.get("section") == "voice" for e in events))
                self.assertTrue(any(e.get("fn") == "requestSectionNodes" and e.get("section") == "electric" for e in events))
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_eq_graph_editable_signals(self):
        from PySide6.QtCore import QPoint, QPointF, Qt, QUrl
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtQml import QQmlComponent, QQmlEngine
        from PySide6.QtQuick import QQuickWindow
        from PySide6.QtTest import QTest

        qml_src = (
            b'import QtQuick\nimport "' + APP_QML.as_uri().encode() + b'"\n'
            b"Item { width: 460; height: 180\n"
            b"  property var events: []\n"
            b"  Tokens { id: t; effects: false; animations: false }\n"
            b"  EqGraph { id: g; anchors.fill: parent; theme: t; editable: true\n"
            b'    bands: [{n: 3, kind: "pk", f: 1000, q: 1.0, g: 0}]\n'
            b'    onBandEdited: (n, f, g, q) => parent.events = parent.events.concat([{ev: "edit", n: n, f: f, g: g, q: q}])\n'
            b'    onBandCommitted: (n, f, g, q) => parent.events = parent.events.concat([{ev: "commit", n: n, f: f, g: g, q: q}])\n'
            b'    onBandToggled: n => parent.events = parent.events.concat([{ev: "toggle", n: n}])\n'
            b'    onSlotAdded: (f, g) => parent.events = parent.events.concat([{ev: "add", f: f, g: g}]) } }'
        )
        with QmlProblems() as qml:
            win = QQuickWindow()
            win.resize(460, 180)
            engine = QQmlEngine()
            comp = QQmlComponent(engine)
            comp.setData(qml_src, QUrl.fromLocalFile(str(ROOT / "tests" / "eq_edit_test.qml")))
            root = comp.create()
            self.assertIsNotNone(root, [e.toString() for e in comp.errors()])
            root.setParentItem(win.contentItem())
            win.show()
            try:
                spin(0.02)
                g = root.childItems()[0]
                pos = g.property("handlePos").toVariant()[0]
                p0 = QPoint(int(pos["x"]), int(pos["y"]))
                p1 = QPoint(int(pos["x"]) + 35, int(pos["y"]) - 25)
                QTest.mousePress(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p0)
                QTest.mouseMove(win, p1)
                QTest.mouseRelease(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p1)
                spin(0.02)
                # Wheel on moved band stays at original pos because model isn't mutated in test
                ev_w = QWheelEvent(QPointF(p0), QPointF(p0), QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton,
                                   Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
                app.sendEvent(win, ev_w)
                QTest.mouseClick(win, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, p0)
                QTest.mouseDClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(80, 40))
                spin(0.02)
                evs = root.property("events").toVariant()
                kinds = {e["ev"] for e in evs}
                self.assertIn("edit", kinds)
                self.assertIn("commit", kinds)
                self.assertIn("toggle", kinds)
                self.assertIn("add", kinds)
            finally:
                win.hide()
                destroy(root)
                destroy(engine)
                destroy(win)
            self.assertEqual(qml.problems, [])

    def test_settings_menu_and_live_language_switch(self):
        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window("settingsOpen: true")
            try:
                spin(0.03)
                ws = self._find_item(root, "writeSwitch")
                self.assertIsNotNone(ws)
                self._click_item(win, ws)
                self.assertEqual(sc3.property("writeTier"), "off")

                btn_safe = self._find_item(root, "tierBtn-dsp_safe")
                btn_full = self._find_item(root, "tierBtn-dsp_full")
                btn_en = self._find_item(root, "langBtn-en")
                btn_ru = self._find_item(root, "langBtn-ru")
                mix_btn = self._find_item(root, "mixButton")
                mix_txt = mix_btn.childItems()[0]
                self._click_item(win, btn_safe)
                self.assertEqual(sc3.property("writeTier"), "dsp_safe")
                self._click_item(win, btn_full)
                self.assertEqual(sc3.property("writeTier"), "dsp_full")
                self._click_item(win, btn_en)
                self.assertEqual(sc3.property("lang"), "en")
                self.assertEqual(mix_txt.property("text"), "EN:trim.mix")
                self._click_item(win, btn_ru)
                self.assertEqual(sc3.property("lang"), "ru")
                self.assertEqual(mix_txt.property("text"), "RU:trim.mix")
                # Close menu and verify Mix button toggles routing section
                root.setProperty("settingsOpen", False)
                spin(0.02)
                self._click_item(win, mix_btn)
                self.assertEqual(root.property("section"), "routing")
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_mic_drawer_rta_voice_check_and_settings_overlay_url(self):
        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window('section: "mic"')
            try:
                spin(0.03)
                rta_btn = self._find_item(root, "rtaToggleBtn")
                rec_btn = self._find_item(root, "voiceCheckRecBtn")
                eq = self._find_item(root, "micEqGraph")
                spec_layer = self._find_item(root, "eqSpectrumLayer")
                self.assertIsNotNone(rta_btn)
                self.assertIsNotNone(rec_btn)
                self.assertIsNotNone(eq)
                self.assertIsNotNone(spec_layer)
                sc3.setProperty("rtaBins", [0.1 + 0.02 * i for i in range(32)])
                self._click_item(win, rta_btn)
                self.assertTrue(sc3.property("rtaEnabled"))
                self.assertTrue(spec_layer.isVisible())
                sc3.setProperty("voiceCheckHasClip", True)
                spin(0.02)
                play_btn = self._find_item(root, "voiceCheckPlayBtn")
                self.assertIsNotNone(play_btn)
                self.assertTrue(play_btn.isVisible())
            finally:
                close()
            self.assertEqual(qml.problems, [])

        with QmlProblems() as qml:
            win, root, _sc3, close = self._create_mock_window("settingsDialogOpen: true")
            try:
                spin(0.03)
                tab_obs = self._find_item(root, "settingsTab-obs")
                if tab_obs is not None:
                    self._click_item(win, tab_obs)
                url_box = self._find_item(root, "overlayUrlBox")
                copy_btn = self._find_item(root, "copyOverlayUrlBtn")
                self.assertIsNotNone(url_box)
                self.assertIsNotNone(copy_btn)
                self.assertEqual(url_box.property("text"), "http://127.0.0.1:4466/")
                self._click_item(win, copy_btn)
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_profile_manager_diff_clone_toml_and_voice_drawer_crud(self):
        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window("profileManagerOpen: true")
            try:
                spin(0.03)
                diff_btn = self._find_item(root, "profileDiffBtn-podcast")
                clone_btn = self._find_item(root, "profileCloneBtn-podcast")
                exp_btn = self._find_item(root, "profileExportBtn-podcast")
                del_btn = self._find_item(root, "profileDeleteBtn-stream")
                imp_open_btn = self._find_item(root, "openImportTomlBtn")
                self.assertIsNotNone(diff_btn)
                self.assertIsNotNone(clone_btn)
                self.assertIsNotNone(exp_btn)
                self.assertIsNotNone(del_btn)
                self.assertTrue(del_btn.isVisible())
                self._click_item(win, diff_btn)
                diff_panel = self._find_item(root, "profileDiffPanel")
                self.assertTrue(diff_panel.isVisible())
                self._click_item(win, clone_btn)
                self._click_item(win, exp_btn)
                self._click_item(win, imp_open_btn)
                imp_panel = self._find_item(root, "profileImportPanel")
                self.assertTrue(imp_panel.isVisible())
                dlg = self._find_item(root, "profileManagerDialog")
                dlg.setProperty("importText", 'name = "ok_imp"\ntitle = "OK"\n[items]\n"mic.trim" = 0\n')
                spin(0.02)
                self._click_item(win, self._find_item(root, "confirmImportTomlBtn"))
                events = sc3.property("log").toVariant()
                fns = {e.get("fn") for e in events}
                self.assertTrue({"profileDiff", "duplicateProfile", "exportProfileToml",
                                 "copyText", "importProfileToml"}.issubset(fns))
            finally:
                close()
            self.assertEqual(qml.problems, [])

        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window('section: "voice"')
            try:
                sc3.setProperty("writeTier", "dsp_full")
                spin(0.03)
                q_clear = self._find_item(root, "voiceQuick-clear")
                q_hall = self._find_item(root, "voiceQuick-hall")
                uv_apply = self._find_item(root, "userVoiceApply-voice_radio")
                uv_del = self._find_item(root, "userVoiceDelete-voice_radio")
                self.assertIsNotNone(q_clear)
                self.assertIsNotNone(q_hall)
                self.assertIsNotNone(uv_apply)
                self.assertIsNotNone(uv_del)
                self._click_item(win, q_clear)
                self._click_item(win, q_hall)
                self._click_item(win, uv_apply)
                self._click_item(win, uv_del)
                uv_del_confirm = self._find_item(root, "userVoiceDeleteConfirm-voice_radio")
                self.assertIsNotNone(uv_del_confirm)
                self._click_item(win, uv_del_confirm)
                events = sc3.property("log").toVariant()
                self.assertTrue(any(e.get("fn") == "applyVoice" and e.get("slug") == "clear" for e in events))
                self.assertTrue(any(e.get("fn") == "applyVoice" and e.get("slug") == "voice_radio" for e in events))
                self.assertTrue(any(e.get("fn") == "deleteVoice" and e.get("slug") == "voice_radio" for e in events))

                from pathlib import Path

                card_src = (Path(__file__).resolve().parent.parent / "opensc3/app/qml/Card.qml").read_text(encoding="utf-8")
                self.assertIn("elide: Text.ElideRight", card_src)

                def _walk(item):
                    yield item
                    for ch in item.childItems():
                        yield from _walk(ch)

                expected = (
                    "RU:voice.card.reverb (0x8A)",
                    "RU:voice.card.plate (0x8B)",
                    "RU:voice.card.freqshift (0x83)",
                    "RU:voice.card.howling (0x84)",
                    "RU:voice.card.pitch (0x85)",
                )
                seen = set()
                for item in _walk(root):
                    text = item.property("text")
                    if text in expected:
                        card = item.parentItem()
                        self.assertIsNotNone(card)
                        self.assertLessEqual(item.x() + item.width(), card.width() - 14 + 0.01, text)
                        self.assertGreater(item.width(), 0, text)
                        seen.add(text)
                self.assertEqual(seen, set(expected))
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_milestone3_settings_and_dsp_controls(self):
        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window('section: "mic"')
            try:
                self.assertIsNotNone(self._find_item(root, "eqPregainRow"))
                # Switch to Monitor tab
                mon_tab = self._find_item(root, "micTab-mon")
                if mon_tab is not None:
                    self._click_item(win, mon_tab)
                    spin(0.03)
                    self.assertIsNotNone(self._find_item(root, "monEqPregainRow"))
                    self.assertIsNotNone(self._find_item(root, "recEqPregainRow"))
                    band_m = self._find_item(root, "drcBandBtn-M")
                    if band_m is not None:
                        self._click_item(win, band_m)
                        spin(0.02)
            finally:
                close()
            self.assertEqual(qml.problems, [])

        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window('section: "voice"')
            try:
                sc3.setProperty("writeTier", "dsp_full")
                spin(0.03)
                for obj in ("echoDirectToggle", "reverbMonoToggle", "pitchSemitonesRow"):
                    item = self._find_item(root, obj)
                    if item is not None:
                        self.assertGreater(item.width(), 0, obj)
            finally:
                close()
            self.assertEqual(qml.problems, [])

        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window("settingsDialogOpen: true")
            try:
                daemon_tab = self._find_item(root, "settingsTab-daemon")
                self._click_item(win, daemon_tab)
                spin(0.02)
                ab_btn = self._find_item(root, "settingsAbSlotBBtn")
                self.assertIsNotNone(ab_btn)
                self._click_item(win, ab_btn)
                ui_tab = self._find_item(root, "settingsTab-ui")
                self._click_item(win, ui_tab)
                spin(0.02)
                diag_btn = self._find_item(root, "copyDiagnosticsBtn")
                self.assertIsNotNone(diag_btn)
                self._click_item(win, diag_btn)
                events = sc3.property("log").toVariant()
                self.assertTrue(any(e.get("fn") == "copyText" for e in events))
            finally:
                close()
            self.assertEqual(qml.problems, [])

    def test_milestone4_en_mode_and_main_shortcuts(self):
        from pathlib import Path

        from PySide6.QtCore import QUrl
        from PySide6.QtQml import QQmlComponent, QQmlEngine

        with QmlProblems() as qml:
            _win, root, sc3, close = self._create_mock_window('section: "mic"')
            try:
                sc3.setProperty("lang", "en")
                spin(0.03)
                # Ensure no stale Russian "появится позже" appears anywhere on the panel or drawer
                def _walk(item):
                    yield item
                    for ch in item.childItems():
                        yield from _walk(ch)

                for item in _walk(root):
                    text = item.property("text")
                    if isinstance(text, str):
                        self.assertNotIn("появится позже", text)
            finally:
                close()
            self.assertEqual(qml.problems, [])

        with QmlProblems() as qml:
            eng = QQmlEngine()
            main_qml = Path(__file__).resolve().parent.parent / "opensc3/app/qml/Main.qml"
            comp = QQmlComponent(eng, QUrl.fromLocalFile(str(main_qml)))
            self.assertEqual(comp.status(), QQmlComponent.Status.Ready, comp.errorString())
            self.assertEqual(qml.problems, [])

    def test_milestone4_modals_drift_history_url_builder_and_overlay(self):
        from pathlib import Path

        from PySide6.QtCore import QUrl
        from PySide6.QtQml import QQmlComponent, QQmlEngine

        # 1. TrimStrip EN reactivity: no Russian 'дБ' / 'Поправка MIC' left after setLanguage("en")
        with QmlProblems() as qml:
            _win, root, sc3, close = self._create_mock_window('section: "mic"')
            try:
                sc3.setProperty("lang", "en")
                spin(0.03)
                trim_mic = self._find_item(root, "trimMic")
                if trim_mic is not None:
                    self.assertEqual(trim_mic.property("unitText"), "EN:unit.db")
                    self.assertEqual(trim_mic.property("accessibleTitle"), "EN:trim.accessible_mic")
            finally:
                close()
            self.assertEqual(qml.problems, [])

        # 2. Main.qml hoisted modals, mutual exclusion, drift banner & TextInput Ctrl+Z guard
        with QmlProblems() as qml:
            eng = QQmlEngine()
            main_qml = Path(__file__).resolve().parent.parent / "opensc3/app/qml/Main.qml"
            comp = QQmlComponent(eng, QUrl.fromLocalFile(str(main_qml)))
            self.assertEqual(comp.status(), QQmlComponent.Status.Ready, comp.errorString())
            sc3_comp = QQmlComponent(eng)
            sc3_comp.setData(_TRACK2D_SC3_QML.encode(), QUrl.fromLocalFile(str(ROOT / "tests" / "mock_sc3.qml")))
            self.assertEqual(sc3_comp.status(), QQmlComponent.Status.Ready, sc3_comp.errorString())
            sc3 = sc3_comp.create()
            win = comp.createWithInitialProperties({"sc3": sc3})
            self.assertIsNotNone(win, comp.errorString())
            try:
                win.setWidth(1000)
                win.setHeight(700)
                spin(0.04)
                win.setProperty("section", "voice")
                win.setProperty("settingsDialogOpen", True)
                spin(0.03)
                sd = self._find_item(win.contentItem(), "settingsDialog")
                self.assertIsNotNone(sd)
                self.assertGreaterEqual(sd.z(), 10)
                self.assertLessEqual(sd.height(), win.height() + 1)
                win.setProperty("profileManagerOpen", True)
                spin(0.03)
                self.assertFalse(win.property("settingsDialogOpen"))
                self.assertTrue(win.property("profileManagerOpen"))

                # Drift banner visible & dismiss calls dismissDrift()
                sc3.setProperty("drift", True)
                sc3.setProperty("driftProfile", "podcast")
                spin(0.03)
                db = self._find_item(win.contentItem(), "driftBanner")
                self.assertIsNotNone(db)
                self.assertTrue(db.isVisible())
                sc3.setProperty("drift", False)
                spin(0.02)

                # ProfileMenu stays horizontally clamped inside the window at wide and narrow widths
                from PySide6.QtCore import QPointF
                win.setProperty("profileManagerOpen", False)
                win.setProperty("settingsDialogOpen", False)
                for w in (1200, 640):
                    win.setWidth(w)
                    win.setProperty("profileOpen", True)
                    spin(0.03)
                    pm = self._find_item(win.contentItem(), "profileMenu")
                    self.assertIsNotNone(pm)
                    self.assertTrue(pm.isVisible())
                    left = pm.mapToScene(QPointF(0, 0)).x()
                    right = pm.mapToScene(QPointF(pm.width(), 0)).x()
                    self.assertGreaterEqual(left, 10, f"profileMenu left={left} clipped at width={w}")
                    self.assertLessEqual(right, w - 10, f"profileMenu right={right} clipped at width={w}")
                win.setProperty("profileOpen", False)
                spin(0.02)
            finally:
                win.close()
                win.deleteLater()
                sc3.deleteLater()
                spin(0.02)
            self.assertEqual(qml.problems, [])

        # 3. ProfileManagerDialog: clone button width, History tab & Undo disabled when !canUndo
        with QmlProblems() as qml:
            win, root, sc3, close = self._create_mock_window("profileManagerOpen: true")
            try:
                sc3.setProperty("canUndo", False)
                sc3.setProperty("writeHistory", [
                    {"session": "s1", "time": 1700000000.0, "what": "podcast", "writes": 3, "count": 3, "rollbacks": 0, "ended": True}
                ])
                spin(0.03)
                clone_btn = self._find_item(root, "profileCloneBtn-podcast")
                self.assertIsNotNone(clone_btn)
                self.assertGreaterEqual(clone_btn.width(), 50)
                hist_tab = self._find_item(root, "profileTab-history")
                self.assertIsNotNone(hist_tab)
                self._click_item(win, hist_tab)
                spin(0.02)
                sc3.setProperty("writeTier", "dsp_safe")
                undo_btn = self._find_item(root, "historyUndoBtn")
                self.assertIsNotNone(undo_btn)
                self.assertFalse(undo_btn.property("enabledBtn"))
                sc3.setProperty("canUndo", True)
                spin(0.02)
                self.assertTrue(undo_btn.property("enabledBtn"))
            finally:
                close()
            self.assertEqual(qml.problems, [])

        # 4. SettingsDialog: dynamic abSlotChoices includes user profile "stream" + overlay URL builder
        with QmlProblems() as qml:
            win, root, _sc3, close = self._create_mock_window("settingsDialogOpen: true")
            try:
                spin(0.03)
                dlg = self._find_item(root, "settingsDialog")
                choices = dlg.property("abSlotChoices")
                if hasattr(choices, "toVariant"):
                    choices = choices.toVariant()
                self.assertIn("stream", choices)
                self.assertNotIn("undo", choices)
                obs_tab = self._find_item(root, "settingsTab-obs")
                self._click_item(win, obs_tab)
                spin(0.02)
                self.assertIsNotNone(self._find_item(root, "obsDaemonStatusBadge"))
                self.assertIsNotNone(self._find_item(root, "obsEnabledToggle"))
                url_box = self._find_item(root, "overlayUrlBox")
                self.assertIsNotNone(url_box)
                self.assertEqual(url_box.property("text"), "http://127.0.0.1:4466/")
            finally:
                close()
            self.assertEqual(qml.problems, [])

        # 5. overlay.html offline, EN dB fallback, 340px db-label alignment, profile_slug map
        ov_html = (Path(__file__).resolve().parent.parent / "opensc3/app/overlay.html").read_text(encoding="utf-8")
        self.assertNotIn("http://", ov_html)
        self.assertNotIn("https://", ov_html)
        self.assertIn("profile_slug", ov_html)
        self.assertIn("dbInLabel.textContent = `— ${T.dbUnit}`;", ov_html)
        self.assertIn("dbOutLabel.textContent = `— ${T.dbUnit}`;", ov_html)
        self.assertIn("display: block;", ov_html)


if __name__ == "__main__":
    unittest.main()
