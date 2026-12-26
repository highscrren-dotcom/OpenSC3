"""Окно и трей OpenSC3: `python3 -m opensc3.app` или `opensc3`. Подключается к службе `sc3d` (или работает напрямую
в fallback-режиме). Чтение и запись идут через белый список `write.py` и `safety.write_tier` (по умолчанию `off`;
решение 4 и 13, `docs/WRITE.md`).

Один экземпляр: имя на сессионной шине D-Bus (`dev.s1dd1.opensc3` / `/Panel`); второй запуск просит первый показать
окно и выходит. Закрытие окна — в трей (при `ui.close_to_tray` и наличии трея). `--fake [сценарий]` — на подделке
ядра, без SC3, OBS и PipeWire. `--screenshot файл.png` — отрисовать окно без экрана (offscreen) и выйти.
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
from pathlib import Path

from .fake import SCENARIOS

APP_ID = "opensc3"                         # имя приложения и .desktop (data/opensc3.desktop)
DBUS_SERVICE = "dev.s1dd1.opensc3"
DBUS_PATH = "/Panel"
DBUS_INTERFACE = "dev.s1dd1.opensc3.Panel"
QML_MAIN = Path(__file__).resolve().parent / "qml" / "Main.qml"
SHOT_SETTLE_MS = 4400                      # --screenshot: голос, нота, узлы MIC + полный набор подделки, эфир
SHOT_LIVE_INTERVAL = 1.0
# --screenshot --tip: подсказка полосы поправок (как в макетах) или открытое меню (шестерёнка, профиль)
SHOT_TIPS = {"trim-off": "forcedTip", "trim-mic": "forcedTip", "trim-linein": "forcedTip", "settings": "settingsOpen",
             "profiles": "profileOpen"}
SHOT_APPLY_MS = 2000                       # --screenshot --apply: когда нажать пункт меню (запись ждёт узлы)

log = logging.getLogger("opensc3.app")


VALID_SECTIONS = ("", "mic", "voice", "electric", "routing")
SHOT_PROFILES = ("podcast", "stream", "radio", "studio", "clean")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="opensc3", description="Окно и трей fifine AmpliGame SC3.")
    ap.add_argument("--fake", nargs="?", const="normal", choices=list(SCENARIOS), metavar="СЦЕНАРИЙ",
                    help="подделка ядра вместо SC3/OBS/PipeWire: " + ", ".join(SCENARIOS) + " (по умолчанию normal)")
    ap.add_argument("--tray", action="store_true", help="запуститься в трей, не показывая окно")
    ap.add_argument("--screenshot", type=Path, metavar="PNG", help="без экрана: отрисовать окно в PNG и выйти")
    ap.add_argument("--section", choices=list(VALID_SECTIONS[1:]), help="с --screenshot: открыть этот ящик")
    ap.add_argument("--software", action="store_true", help="с --screenshot: без GPU (плоский вид)")
    ap.add_argument("--tip", choices=list(SHOT_TIPS), help="с --screenshot: показать подсказку или меню")
    ap.add_argument("--apply", dest="shot_profile", choices=list(SHOT_PROFILES),
                    help="с --screenshot и --fake: применить профиль (снять прогресс)")
    ap.add_argument("--settle", type=int, default=SHOT_SETTLE_MS, metavar="МС",
                    help=f"с --screenshot: сколько ждать до снимка (по умолчанию {SHOT_SETTLE_MS})")
    ap.add_argument("-v", "--verbose", action="store_true", help="подробный журнал")
    return ap.parse_args(argv)


def install_sigint_handler(app, QTimer):
    """Безопасный обработчик SIGINT: флаг ставится в signal handler, app.quit() зовётся из цикла событий Qt."""
    pending = {"quit": False}
    prev = signal.getsignal(signal.SIGINT)

    def _on_sigint(_signum, _frame) -> None:
        pending["quit"] = True

    signal.signal(signal.SIGINT, _on_sigint)
    timer = QTimer(app)
    timer.setInterval(200)

    def _check() -> None:
        if pending["quit"]:
            timer.stop()
            app.quit()

    timer.timeout.connect(_check)
    timer.start()
    return timer, prev


def claim_single_instance(on_activate, controls: dict | None = None):
    """True — мы первые (имя занято, объект D-Bus принимает `activate` и команды удалённого управления);
    False — уже запущено, окно там показано; None — сессионной шины нет (или ошибка вызова первого экземпляра)."""
    from PySide6.QtCore import ClassInfo, QObject, Slot
    from PySide6.QtDBus import QDBusConnection, QDBusConnectionInterface, QDBusInterface, QDBusMessage

    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        log.warning("нет сессионной шины D-Bus: второй экземпляр не узнает о первом")
        return None
    ctrl = controls if controls is not None else {}

    @ClassInfo({"D-Bus Interface": DBUS_INTERFACE})
    class Activator(QObject):
        @Slot()
        def activate(self) -> None:
            on_activate()

        @Slot()
        def toggle(self) -> None:
            fn = ctrl.get("toggle")
            (fn if fn is not None else on_activate)()

        @Slot()
        def toggleMicMute(self) -> None:
            if (fn := ctrl.get("toggle_mic_mute")) is not None:
                fn()

        @Slot(bool)
        def setMicMute(self, muted: bool) -> None:
            if (fn := ctrl.get("set_mic_mute")) is not None:
                fn(bool(muted))

        @Slot(str)
        def applyProfile(self, slug: str) -> None:
            if (fn := ctrl.get("apply_profile")) is not None:
                fn(str(slug))

        @Slot()
        def abToggle(self) -> None:
            if (fn := ctrl.get("ab_toggle")) is not None:
                fn()

        @Slot(str)
        def openSection(self, section: str) -> None:
            sec = str(section)
            if sec not in VALID_SECTIONS:
                return
            if (fn := ctrl.get("open_section")) is not None:
                fn(sec)

    # Регистрируем объект ДО имени службы: иначе второй экземпляр может позвать activate() до появления объекта.
    activator = Activator()
    if not bus.registerObject(DBUS_PATH, activator, QDBusConnection.RegisterOption.ExportAllSlots):
        log.warning("D-Bus: не удалось зарегистрировать %s", DBUS_PATH)
        return None

    reply = bus.interface().registerService(
        DBUS_SERVICE,
        QDBusConnectionInterface.ServiceQueueOptions.DontQueueService,
        QDBusConnectionInterface.ServiceReplacementOptions.DontAllowReplacement,
    )
    if not reply.isValid():
        bus.unregisterObject(DBUS_PATH)
        log.warning("D-Bus: %s — второй экземпляр не узнает о первом", reply.error().message())
        return None
    registered = QDBusConnectionInterface.RegisterServiceReply.ServiceRegistered
    if int(reply.value()) == registered.value:  # PySide6 отдаёт здесь int, а не enum
        claim_single_instance.activator = activator  # жить, пока живёт процесс
        return True
    bus.unregisterObject(DBUS_PATH)
    first = QDBusInterface(DBUS_SERVICE, DBUS_PATH, DBUS_INTERFACE, bus)
    first.setTimeout(3000)
    call_reply = first.call("activate")
    if call_reply.type() == QDBusMessage.MessageType.ErrorMessage:
        log.warning("D-Bus activate: %s", call_reply.errorMessage())
        return None
    return False


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="opensc3: %(message)s")
    if args.screenshot:
        from .headless import prepare
        prepare(gpu=not args.software)
    try:
        from PySide6.QtCore import QTimer, QUrl
        from PySide6.QtGui import QIcon
        from PySide6.QtQml import QQmlApplicationEngine
        from PySide6.QtQuick import QQuickWindow  # noqa: F401 — корень Main.qml придёт как QQuickWindow, не QWindow
        from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    except ImportError:
        print("opensc3: нужен PySide6 — в CachyOS: sudo pacman -S pyside6", file=sys.stderr)
        return 1
    from .backend import LIVE_INTERVAL, Backend
    from .core import RealCore
    from .fake import FakeCore

    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName("OpenSC3")
    app.setDesktopFileName(APP_ID)
    if QIcon.hasThemeIcon(APP_ID):  # значок в теме (sc3 install, пакет); нет — как было (KDE иначе даст «неизвестный»)
        app.setWindowIcon(QIcon.fromTheme(APP_ID))
    app.setQuitOnLastWindowClosed(False)

    window = None

    def show_window() -> None:
        if window is not None:
            window.show()
            window.raise_()
            window.requestActivate()

    def toggle_window() -> None:
        if window is not None and window.isVisible():
            window.hide()
        else:
            show_window()

    def open_section(sec: str) -> None:
        if window is not None and sec in VALID_SECTIONS:
            window.setProperty("section", sec)
            if sec:
                show_window()

    controls: dict = {}
    if not args.screenshot and claim_single_instance(show_window, controls) is False:
        return 0  # окно показал уже запущенный экземпляр

    core = FakeCore(args.fake, demo=True) if args.fake else RealCore()
    backend = Backend(core, live_interval=SHOT_LIVE_INTERVAL if args.screenshot else LIVE_INTERVAL)
    engine = QQmlApplicationEngine()
    engine.setInitialProperties({"sc3": backend})
    engine.load(QUrl.fromLocalFile(str(QML_MAIN)))
    if not engine.rootObjects():
        print(f"opensc3: не загрузился {QML_MAIN}", file=sys.stderr)
        return 1
    window = engine.rootObjects()[0]
    window.visibleChanged.connect(backend.set_window_visible)
    controls.update({
        "toggle": toggle_window,
        "toggle_mic_mute": backend.toggleMicMute,
        "set_mic_mute": backend.setMicMute,
        "apply_profile": backend.applyProfile,
        "ab_toggle": backend.abToggle,
        "open_section": open_section,
    })

    def open_settings() -> None:
        if window is not None:
            window.setProperty("profileManagerOpen", False)
            window.setProperty("settingsDialogOpen", True)
            show_window()

    tray = None
    if not args.screenshot and QSystemTrayIcon.isSystemTrayAvailable():
        from .tray import Tray
        tray = Tray(
            backend,
            show_window=show_window,
            toggle_window=toggle_window,
            quit_app=app.quit,
            open_settings=open_settings,
            is_window_visible=lambda: bool(window is not None and window.isVisible()),
        )
    window.setProperty("trayAvailable", tray is not None)
    window.setProperty("closeToTray", False)
    app.aboutToQuit.connect(backend.stop)
    # Окно показывается до старта бэкенда: видимое окно сразу идёт в лёгкий опрос, без лишнего полного набора.
    if args.screenshot:
        prepare_screenshot(window, args)
    elif not (args.tray and tray is not None):
        show_window()
    backend.start()
    if args.screenshot and args.shot_profile and args.fake:   # только на подделке: снимок прогресса записи
        QTimer.singleShot(SHOT_APPLY_MS, lambda: backend.profileAction(args.shot_profile))
    sigint_timer, prev_sigint = install_sigint_handler(app, QTimer) if not args.screenshot else (None, None)
    try:
        rc = screenshot(app, window, args, QTimer) if args.screenshot else app.exec()
    finally:
        if sigint_timer is not None:
            sigint_timer.stop()
            signal.signal(signal.SIGINT, prev_sigint)
    window = None
    del engine  # сначала QML, потом бэкенд: иначе привязки на выходе увидят sc3 = null
    return rc


def prepare_screenshot(window, args) -> None:
    """Окно на платформе offscreen (никуда не выводится). Размер — до show(): у offscreen-окна с OpenGL
    поверхность после показа не растёт (кадр обрезается)."""
    window.setProperty("animations", False)
    if getattr(args, "software", False):
        window.setProperty("software", True)
    if args.section:
        window.setProperty("section", args.section)
    if args.tip:
        prop = SHOT_TIPS[args.tip]
        window.setProperty(prop, args.tip if prop == "forcedTip" else True)
    window.setWidth(round(window.property("designWidth")))  # 1:1, а не под экран offscreen (800×600)
    window.setHeight(round(window.property("fullHeight")))  # по содержимому: ящик целиком, без прокрутки
    window.show()


def screenshot(app, window, args, QTimer) -> int:
    """Дать подделке ответить (опрос, эфир), снять кадр и выйти."""
    result = {"rc": 1}

    def grab() -> None:
        image = window.grabWindow()
        args.screenshot.parent.mkdir(parents=True, exist_ok=True)
        if not image.isNull() and image.save(str(args.screenshot)):
            print(f"ok   {args.screenshot}  {image.width()}x{image.height()}")
            result["rc"] = 0
        else:
            print(f"opensc3: не удалось снять {args.screenshot}", file=sys.stderr)
        app.quit()

    QTimer.singleShot(args.settle, grab)
    app.exec()
    return result["rc"]


if __name__ == "__main__":
    sys.exit(main())
