"""Значок SC3 в трее (StatusNotifierItem через Qt) и его меню (бриф №8: окно + трей).

Значок — по состоянию (view.tray_icon): подключён / заглушён / отключён / эфир / эфир + заглушён. Сначала — из темы
значков: `opensc3-<состояние>` (SVG в стиле current-color-scheme кладёт `sc3 install` или пакет). Такой значок трей
получает по имени, и Plasma сама перекрашивает его под панель. Нет в теме (не поставлено) — картинки `icons/png/`
(их рисует design/panel/icons/draw.py + export.py): готовые PNG Plasma не перекрашивает, поэтому вариант под тёмную
или светлую панель выбирается по палитре приложения.
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QObject, QSize
from PySide6.QtGui import QAction, QGuiApplication, QIcon, QPalette
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from opensc3.model import AppState

from . import view

PNG = Path(__file__).resolve().parent / "icons" / "png"
SIZES = (22, 32)
THEME_NAME = "opensc3-{}"  # имя в теме значков (opensc3/install.py)


def theme_icon(name: str) -> QIcon | None:
    """Значок `name` из темы значков или None, если его там нет."""
    themed = THEME_NAME.format(name)
    return QIcon.fromTheme(themed) if QIcon.hasThemeIcon(themed) else None


def icon_files(name: str, theme: str) -> list[tuple[Path, int]]:
    """Файлы значка `name` для темы панели `theme` ("dark" | "light") с их размером в пикселях."""
    out = []
    for size in SIZES:
        out.append((PNG / f"sc3-{name}-{size}-{theme}.png", size))
        out.append((PNG / f"sc3-{name}-{size}-{theme}@2x.png", size * 2))
    return out


def panel_theme() -> str:
    """"dark" — светлый знак для тёмной панели (Breeze Dark), "light" — наоборот."""
    window = QGuiApplication.palette().color(QPalette.ColorRole.Window)
    return "dark" if window.lightness() < 128 else "light"


class Tray(QObject):
    def __init__(self, backend, *, show_window, toggle_window, quit_app, visible: bool = True) -> None:
        super().__init__(backend)
        self._backend = backend
        self._icons: dict[tuple[str, str], QIcon] = {}
        self._shown: tuple[str, str, str] | None = None

        self.menu = QMenu()
        self._profile_actions = []
        self._profile_sig: tuple = ()
        self._profile_sep = self.menu.addSeparator()
        self.mute = self.menu.addAction(self._tr("tray.mute_mic", "Заглушить микрофон"))
        self.mute.setCheckable(True)
        self.mute.triggered.connect(backend.setMicMute)
        self.show_act = self.menu.addAction(self._tr("tray.show", "Открыть окно SC3"))
        self.show_act.triggered.connect(show_window)
        self.menu.addSeparator()
        self.quit_act = self.menu.addAction(self._tr("tray.quit", "Выход"))
        self.quit_act.triggered.connect(quit_app)
        menu = self.menu
        self.destroyed.connect(menu.deleteLater)

        self.icon = QSystemTrayIcon(self)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(
            lambda reason: toggle_window() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        backend.appStateChanged.connect(self.update)
        if hasattr(backend, "profileChanged"):
            backend.profileChanged.connect(self._sync_profiles)
        if hasattr(backend, "settingsChanged"):
            backend.settingsChanged.connect(self._sync_labels)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._theme_changed)
        self._sync_labels()
        self.update(backend.state)
        if visible:  # тесты: без show() значок нигде не регистрируется
            self.icon.show()

    def _tr(self, key: str, fallback: str) -> str:
        tr_fn = getattr(self._backend, "tr", None)
        if callable(tr_fn):
            return tr_fn(key)
        return fallback

    def _sync_labels(self) -> None:
        self.mute.setText(self._tr("tray.mute_mic", "Заглушить микрофон"))
        self.show_act.setText(self._tr("tray.show", "Открыть окно SC3"))
        self.quit_act.setText(self._tr("tray.quit", "Выход"))
        self._sync_profiles()

    def _apply_profile_action(self, action_id: str) -> None:
        apply_fn = getattr(self._backend, "applyProfile", None)
        if callable(apply_fn):
            apply_fn(action_id)
        else:
            self._backend.profileAction(action_id)

    def _sync_profiles(self) -> None:
        rows = [r for r in (self._backend.property("profiles") or []) if r.get("action")]
        lang = self._backend.property("lang") or "ru"
        sig = (
            lang,
            tuple((r.get("name", ""), r.get("action", ""), bool(r.get("enabled")), bool(r.get("active")))
                  for r in rows),
        )
        if sig == self._profile_sig:
            return
        self._profile_sig = sig
        for act in self._profile_actions:
            self.menu.removeAction(act)
            act.deleteLater()
        self._profile_actions.clear()
        if not rows:
            act = QAction(self._tr("profile.empty", "Профилей пока нет"), self.menu)
            act.setEnabled(False)
            self.menu.insertAction(self._profile_sep, act)
            self._profile_actions.append(act)
            return
        for r in rows:
            label = r.get("name", "")
            act_id = r["action"]
            act = QAction(label, self.menu)
            act.setEnabled(bool(r.get("enabled")))
            if r.get("active"):
                act.setCheckable(True)
                act.setChecked(True)
            act.triggered.connect(lambda _checked=False, a=act_id: self._apply_profile_action(a))
            self.menu.insertAction(self._profile_sep, act)
            self._profile_actions.append(act)

    def _icon(self, name: str) -> QIcon:
        key = (name, panel_theme())
        if key not in self._icons:
            icon = theme_icon(name)
            if icon is None:
                icon = QIcon()
                for path, size in icon_files(*key):
                    icon.addFile(str(path), QSize(size, size))
            self._icons[key] = icon
        return self._icons[key]

    def _theme_changed(self, *_args) -> None:
        self._icons.clear()
        self._shown = None
        self.update(self._backend.state)

    def update(self, st: AppState) -> None:
        # Опрос SC3 обновляет состояние дважды в секунду: значок и подсказку трогаем, только когда они меняются.
        shown = (view.tray_icon(st), view.tray_tooltip(st, time.time()), panel_theme())
        if shown != self._shown:
            self._shown = shown
            self.icon.setIcon(self._icon(shown[0]))
            self.icon.setToolTip(shown[1])
        self.mute.setEnabled(st.audio.present)
        self.mute.setChecked(st.audio.pw_muted is True)

    def hide(self) -> None:
        self.icon.hide()
