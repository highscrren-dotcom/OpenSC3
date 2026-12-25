# Состояние проекта

Обновлено: **2026-12-25**, s1dPC. Файл перезаписывается целиком в конце каждой сессии. История — `docs/JOURNAL.md`.

## Что работает (проверено 25.12 вживую через `sc3d` и офлайн-тестами)

- **Аудит и стабилизация (Трек 1):** сводка — `docs/AUDIT.md`. Закрыты Critical/High баги в `obs.py` (fail-closed, Flatpak/XDG, `ObsSession`), `write.py` (без двойного отката, `Journal` `0o600`/`O_NOFOLLOW`/`fsync`, `undo` со скобками EQ/gate, `last_session()`, `Pacer.wait()`/`mark()`, `check_live`, запрет `freq 1..19`/`q 1..306`, скобки `gate.release`), `protocol.py`/`usb.py` (`ALLOWED_CTL`, `0x16`, границы `parse_hid`), `install.py` (path traversal, `"!"`-хеш, симлинки, `mkstemp`), `guard.py` (без `/tmp`, `flock`), `pipewire.py`, `hotplug.py`, `cli.py`, `backend.py` («Стоп»/выход, предохранитель, оба бага подписи профиля, конфликт `mic.trim` и профиля), QML-геометрии (`Main`/`Header`/`Fader`/`Notice`/`TrimKnob`/`EqGraph`). Упаковка (`PKGBUILD`/`.SRCINFO`/`pyproject.toml`: `MIT` + `OFL-1.1`, `pipewire-audio`, `qt6-svg`, `hicolor-icon-theme`, `checkdepends`), `desktop-file-validate` 0 предупреждений, `udev/70-fifine-sc3.rules` установлен владельцем (`sc3 doctor` зелёный). Санитаризированы §6.3–§6.4 `docs/RESEARCH.md`. Усилен `tests/test_safety.py`.
- **Полная настраиваемость и `sc3d` (Трек 2):**
  - `config.py` (`~/.config/opensc3/config.toml`, по умолчанию `write_tier = "off"`), `profiles.py` (`PODCAST`, `CLEAN`, пользовательские TOML профили/голоса), `factory.py` (снят живой эталон `~/.local/share/opensc3/factory-v22.json`, права `0600`, только числа узлов `0x82`/`0xa2`/`0xac` без имён Fifine);
  - двухуровневый белый список ACP (`dsp_safe`: 4 узла; `dsp_full`: 25 узлов, групповые кадры DRC `LEN=5/7`, взаимное исключение автотюна/голосов, CPU/RAM-сторож `0x02`, `batch_verify`, `reader.SECTION_NODES`);
  - служба `sc3d.service` (`Type=notify`, `READY=1`/`STOPPING=1`, `active (running)`, сокет `/run/user/1000/opensc3/sc3d.sock` `0600` + `SO_PEERCRED`, `sc3 daemon status` отвечает мгновенно). Живое чтение подтвердило `V22`, `CPU 74 % (238/320 МГц)`, `RAM 59 % (188/320 КБ)`, `mic` / `line_in`, PipeWire (`present: true`), 0 ошибок USB в `journalctl -k`;
  - интерактивное окно Qt6/QML (`MicDrawer`, `VoiceDrawer`, `ElectricDrawer`, `RoutingDrawer`, `ProfileManagerDialog`, `SettingsDialog`, `TrimStrip`, динамический `tray.py`, RU/EN `i18n.py` на 346 ключей). Offscreen-снимок `1200x938` (353 КБ) чистый.
- **Read-only дизассемблирование V22 (Трек 3 + Часть B; заметки — `firmware/v22-re-notes.md`, вне git):**
  - подтверждён локальный V22 (`CRC16/XMODEM 0x4531`, round-trip `IDENTICAL`);
  - **`0xAC`, `0xAD` и `0xB0` влияют на USB-захват; `0xAE`, `0x9F` и `0xA6` работают только на вторичной внутренней DAC-ветке** (в USB-поток на ПК не попадают — пробы записи в них пропущены осознанно, заметки в QML/`WRITE.md`/`GOTCHAS.md` обновлены); `4092` в `0xAB` статически задаётся пресетами;
  - `0x06`/`0x08` принимают запись без проверки `LEN` (`0x06` игнорирует индексы `6..8`) — остаются read-only;
  - `ELECTRIC`: единый индекс `0..11` (без `X`), расхождение подписей — разводка светодиодов на плате;
  - **загрузчик `0000:2244`:** внутри `TYPE_CODE`, однобанковый, без аппаратной кнопки recovery, без проверки CRC16 заголовка, автопереход на внешние носители (не PC USB). Переписывание с нуля отклонено (`DECISIONS.md`, решение 12).
- **Продуктовый апгрейд V22 (25.12):**
  - встроенный read-only **OBS Browser Source оверлей** ([overlay.html](opensc3/app/overlay.html)) отдаётся `sc3d` по `http://127.0.0.1:4466/` (строгий CSP, без CDN/внешних URL, `?theme=transparent|dark|light|auto&compact=1&lang=ru|en&meter=0|1`, `/health`, WS на `/` и `/ws`, `LevelMeter` просыпается при подключении клиента);
  - чисто-питоний **RTA-анализатор спектра** (`opensc3/spectrum.py`, 1024-точечный FFT, 32 лог-полосы, `2,03 мс/кадр`) поверх `EqGraph.qml` и **тест голоса на 5 с в RAM** (`pipewire.VoiceCheck`, без файлов на диске, блок в эфире) в `MicDrawer.qml`, URL оверлея и кнопка копирования в `SettingsDialog.qml`;
  - библиотека пресетов: встроенные `dsp_safe` профили `PODCAST`, `STREAM`, `RADIO`, `STUDIO`, `CLEAN` и 9 `dsp_full` пресетов голосов (`VOICE_PRESETS`), динамический трей (RU/EN);
  - CLI автоматизации и хоткеев: `sc3 watch [--format json|waybar]`, `sc3 ab`, `sc3 voice list|show|apply`, `sc3 electric <key|off>`, `sc3 overlay [--url|--check]`.
- **Пакет UX / D-Bus / Completions / Packaging (26.12 — проверено):**
  - полный цикл профилей и голосов: RPC `profile.duplicate` и `voices` в `profile.list` (`daemon.py`), слоты `profileDiff`, `duplicateProfile`, `exportProfileToml`, `importProfileToml`, `saveVoice`, `applyVoice`, `deleteVoice` (`backend.py`, `DemoState.qml`, `i18n.py`), обновлённые `ProfileManagerDialog.qml` (фильтр `undo`, `rowSlug`, inline Diff, Clone, TOML export/import) и `VoiceDrawer.qml` (mutex-чистые пресеты, `clear`/`hall`/`radio_fx`, свои голоса Apply/Delete);
  - управление по D-Bus (`dev.s1dd1.opensc3` / `/Panel`: `activate`, `toggle`, `toggleMicMute`, `setMicMute`, `applyProfile`, `abToggle`, `openSection`), живая привязка `config.ui.close_to_tray` (`Main.qml`), `--section routing` и `--apply` для всех 5 встроенных профилей (`main.py`);
  - автодополнение оболочки `completions/{sc3.fish,sc3.bash,_sc3}` + `sc3 install --completions` (`install.py`, `cli.py`);
  - доработан `packaging/arch/PKGBUILD` / `.SRCINFO` (изолированный `XDG_RUNTIME_DIR` + `offscreen` в `check()`, установка `sc3d.service` и completions в `package()`);
  - руководство [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md) (OBS, Waybar, KDE/Hyprland/Sway, completions), тесты в `test_app_main.py`, `test_app_backend.py` (поправлено ожидание `requestSectionNodes("voice")`), `test_daemon.py`, `test_app_qml.py`, `test_install.py`.
- **Полировка и харденинг (26.12, ч. 2 — проверено):**
  - `Card.qml`: ширина заголовка ограничена до `badgeRect` / правого края с `elide: Text.ElideRight`; компактные ключи `voice.card.{reverb,plate,freqshift,howling,pitch}` в `i18n.py` и `VoiceDrawer.qml` (все заголовки в правой колонке помещаются полностью);
  - `profiles.py`: `RESERVED_VOICE_NAMES`, защита встроенных имён голосов в `validate_slug(..., kind=...)`, `save_profile`, `delete_profile`, `duplicate_profile`, копирование встроенных голосов через `load_voice_preset`;
  - `daemon.py`: helper `_enqueue_section`, отказ в `profile.save` при пустом снимке и автопостановка секции `voice` в очередь для `kind="voice"`;
  - автодополнения `fish`/`bash`/`zsh` установлены в `$HOME` командой `sc3 install --daemon --completions`.
- **Проверки (26.12, ч. 2):** `sc3 doctor` — **всё в порядке** (0 проблем); `ruff check .` — чисто; offscreen-рендер `voice` `1200x1424` — без обрезки заголовков; `sc3d.service` — `active` (`connected`, эфир `OFF`, `kernel: clean`); полный прогон (при работающем `sc3d.service`) — **459/459 OK** за 66,02 с (0 ошибок, 0 пропусков, 0 предупреждений; включает `tests/test_safety.py`).

## Следующие шаги (по желанию владельца)

1. **Прослушка вживую (вне эфира):** включить `write_tier = "dsp_safe"` в настройках окна, сделать A/B-прослушку «Подкаст» против PipeWire+OBS (`stream-style`), проверить `pw-top` под `batch_verify`, при желании — живые пробы `0xAD`/`0xAF`/голосов/`ELECTRIC` (`dsp_full`).
2. **Публикация / `git push`:** изменения закоммичены локально на `main` (без `push`); отправить в remote — по команде владельца.
3. **Если нужен Вариант B (патчи V22):** только после покупки запасного SC3, вскрытия платы (SiP vs внешняя SPI NOR Flash) и отработки точек перехвата (`0xFC`, `s0`–`s3`, `CUSTOM 1–4`, I2C RGB `0x3C`) из `firmware/v22-re-notes.md`.
4. Каталог `~/dev/sc3-linux` → `~/dev/opensc3` — переименует владелец при удобном случае.
