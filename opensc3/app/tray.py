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
    def __init__(
        self,
        backend,
        *,
        show_window,
        toggle_window,
        quit_app,
        open_settings=None,
        is_window_visible=None,
        visible: bool = True,
    ) -> None:
        super().__init__(backend)
        self._backend = backend
        self._show_window = show_window
        self._toggle_window = toggle_window
        self._open_settings = open_settings
        self._is_window_visible = is_window_visible
        self._icons: dict[tuple[str, str], QIcon] = {}
        self._shown: tuple[str, str, str, str, str] | None = None

        self.menu = QMenu()
        self.status_act = self.menu.addAction("")
        self.status_act.setEnabled(False)
        self.menu.addSeparator()

        self.profiles_menu = self.menu.addMenu(self._tr("tray.profiles", "Профили"))
        self._profile_actions: list[QAction] = []
        self._profile_sig: tuple = ()

        self.ab_act = self.menu.addAction(self._tr("tray.ab", "A/B переключение"))
        self.ab_act.triggered.connect(lambda: backend.abToggle() if hasattr(backend, "abToggle") else None)
        self.undo_act = self.menu.addAction(self._tr("tray.undo", "Вернуть как было"))
        self.undo_act.triggered.connect(lambda: self._apply_profile_action("undo"))
        self.stop_write_act = self.menu.addAction(self._tr("tray.stop_write", "Остановить запись"))
        self.stop_write_act.triggered.connect(lambda: backend.stopWrite() if hasattr(backend, "stopWrite") else None)
        self.stop_write_act.setVisible(False)
        self.menu.addSeparator()

        self.mute = self.menu.addAction(self._tr("tray.mute_mic", "Заглушить микрофон"))
        self.mute.setCheckable(True)
        self.mute.triggered.connect(backend.setMicMute)
        self.refresh_act = self.menu.addAction(self._tr("tray.refresh", "Обновить"))
        self.refresh_act.triggered.connect(lambda: backend.refresh() if hasattr(backend, "refresh") else None)
        self.settings_act = None
        if open_settings is not None:
            self.settings_act = self.menu.addAction(self._tr("tray.settings", "Настройки…"))
            self.settings_act.triggered.connect(open_settings)
        self.show_act = self.menu.addAction(self._tr("tray.show", "Показать окно"))
        self.show_act.triggered.connect(self._on_show_toggle)
        self.menu.addSeparator()
        self.quit_act = self.menu.addAction(self._tr("tray.quit", "Выход"))
        self.quit_act.triggered.connect(quit_app)
        menu = self.menu
        self.destroyed.connect(menu.deleteLater)

        self.icon = QSystemTrayIcon(self)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(
            lambda reason: toggle_window() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.menu.aboutToShow.connect(self._sync_show_label)
        backend.appStateChanged.connect(self.update)
        if hasattr(backend, "profileChanged"):
            backend.profileChanged.connect(self._on_profile_changed)
        if hasattr(backend, "settingsChanged"):
            backend.settingsChanged.connect(self._sync_labels)
        if hasattr(backend, "writeChanged"):
            backend.writeChanged.connect(self._sync_write_state)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._theme_changed)
        self._sync_labels()
        self.update(backend.state)
        if visible:  # тесты: без show() значок нигде не регистрируется
            self.icon.show()

    def _on_show_toggle(self) -> None:
        if self._is_window_visible is not None and self._is_window_visible():
            self._toggle_window()
        else:
            self._show_window()

    def _sync_show_label(self) -> None:
        if self._is_window_visible is not None and self._is_window_visible():
            self.show_act.setText(self._tr("tray.hide", "Скрыть окно"))
        else:
            self.show_act.setText(self._tr("tray.show", "Показать окно"))

    def _tr(self, key: str, fallback: str) -> str:
        tr_fn = getattr(self._backend, "tr", None)
        if callable(tr_fn):
            val = tr_fn(key)
            if val and val != key:
                return val
        return fallback

    def _sync_labels(self) -> None:
        self.profiles_menu.setTitle(self._tr("tray.profiles", "Профили"))
        self.ab_act.setText(self._tr("tray.ab", "A/B переключение"))
        self.undo_act.setText(self._tr("tray.undo", "Вернуть как было"))
        self.stop_write_act.setText(self._tr("tray.stop_write", "Остановить запись"))
        self.mute.setText(self._tr("tray.mute_mic", "Заглушить микрофон"))
        self.refresh_act.setText(self._tr("tray.refresh", "Обновить"))
        if self.settings_act is not None:
            self.settings_act.setText(self._tr("tray.settings", "Настройки…"))
        self._sync_show_label()
        self.quit_act.setText(self._tr("tray.quit", "Выход"))
        self._sync_profiles()
        self._sync_write_state()
        self._shown = None
        self.update(self._backend.state)

    def _sync_write_state(self) -> None:
        wt = str(self._backend.property("writeTitle") or "")
        self.stop_write_act.setVisible(wt != "")
        tier = str(self._backend.property("writeTier") or "off")
        st = self._backend.state
        self.ab_act.setEnabled(
            wt == "" and tier != "off" and st.sc3.link.value == "connected" and st.live.value == "off"
        )

    def _on_profile_changed(self) -> None:
        self._sync_profiles()
        self._shown = None
        self.update(self._backend.state)

    def _apply_profile_action(self, action_id: str) -> None:
        apply_fn = getattr(self._backend, "applyProfile", None)
        if callable(apply_fn):
            apply_fn(action_id)
        else:
            self._backend.profileAction(action_id)

    def _sync_profiles(self) -> None:
        all_rows = [r for r in (self._backend.property("profiles") or []) if r.get("action")]
        undo_row = next((r for r in all_rows if r.get("action") == "undo"), None)
        rows = [r for r in all_rows if r.get("action") != "undo"]
        if undo_row is not None:
            self.undo_act.setVisible(True)
            self.undo_act.setText(undo_row.get("name") or self._tr("tray.undo", "Вернуть как было"))
            self.undo_act.setEnabled(bool(undo_row.get("enabled")))
        else:
            self.undo_act.setVisible(False)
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
            self.profiles_menu.removeAction(act)
            act.deleteLater()
        self._profile_actions.clear()
        if not rows:
            act = QAction(self._tr("profile.empty", "Профилей пока нет"), self.profiles_menu)
            act.setEnabled(False)
            self.profiles_menu.addAction(act)
            self._profile_actions.append(act)
            return
        for r in rows:
            label = r.get("name", "")
            act_id = r["action"]
            act = QAction(label, self.profiles_menu)
            act.setEnabled(bool(r.get("enabled")))
            if r.get("active"):
                act.setCheckable(True)
                act.setChecked(True)
            act.triggered.connect(lambda _checked=False, a=act_id: self._apply_profile_action(a))
            self.profiles_menu.addAction(act)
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
        lang = str(self._backend.property("lang") or "ru")
        tier = str(self._backend.property("writeTier") or "off")
        prof = str(self._backend.property("profile") or st.profile or "")
        tip = view.tray_tooltip(st, time.time(), lang=lang)
        if prof and prof not in tip.splitlines():
            tip = f"{tip}\n{prof}"
        shown = (view.tray_icon(st), tip, panel_theme(), prof, tier)
        if shown != self._shown:
            self._shown = shown
            self.icon.setIcon(self._icon(shown[0]))
            self.icon.setToolTip(shown[1])
            parts = [tip.splitlines()[0]]
            if st.live.value == "on":
                parts.append(self._tr("header.on_air", "ЭФИР"))
            if prof:
                parts.append(prof)
            parts.append(tier)
            self.status_act.setText(" · ".join(parts))
        self.mute.setEnabled(st.audio.present)
        self.mute.setChecked(st.audio.pw_muted is True)
        self._sync_write_state()

    def hide(self) -> None:
        self.icon.hide()
