# Состояние проекта

Обновлено: **2026-12-26**, s1dPC. Файл перезаписывается целиком в конце каждой сессии. История — `docs/JOURNAL.md`.

## Что работает (проверено 26.12 вживую через `sc3d` и полным прогоном тестов)

- **Аудит и стабилизация (Трек 1):** сводка — `docs/AUDIT.md`. Закрыты Critical/High баги в `obs.py`, `write.py`, `protocol.py`, `usb.py`, `install.py`, `guard.py`, `pipewire.py`, `hotplug.py`, `cli.py`, `backend.py`, QML-геометриях и упаковке. Усилен `tests/test_safety.py`, санитаризированы §6.3–§6.4 `docs/RESEARCH.md`, правило `udev/70-fifine-sc3.rules` установлено владельцем (`sc3 doctor` зелёный).
- **Полная настраиваемость и `sc3d` (Трек 2):**
  - `config.py` (`~/.config/opensc3/config.toml`, по умолчанию `safety.write_tier = "off"`), `profiles.py` (`PODCAST`, `STREAM`, `RADIO`, `STUDIO`, `CLEAN`, 9 `VOICE_PRESETS`, пользовательские TOML профили/голоса), `factory.py` (эталон `~/.local/share/opensc3/factory-v22.json`, права `0600`, без имён вендора);
  - двухуровневый белый список ACP (**344 параметра `PARAMS`**: 59 Tier 1 `dsp_safe` + 285 Tier 2 `dsp_full`, групповые кадры DRC, взаимное исключение автотюна/голосов, CPU/RAM-сторож `0x02`, `batch_verify`, `reader.SECTION_NODES`);
  - служба `sc3d.service` (`Type=notify`, `active`, сокет `/run/user/1000/opensc3/sc3d.sock` `0600` + `SO_PEERCRED`), D-Bus `dev.s1dd1.opensc3` / `/Panel`, автодополнения `completions/{sc3.fish,sc3.bash,_sc3}`;
  - встроенный read-only **OBS Browser Source оверлей** (`opensc3/app/overlay.html`, `http://127.0.0.1:4466/`, 100 % офлайн, CSP + `Referrer-Policy: no-referrer`, защита WS от CSWSH), RTA-анализатор спектра (`opensc3/spectrum.py`) и тест голоса на 5 с в RAM (`pipewire.VoiceCheck`).
- **Read-only дизассемблирование V22 (Трек 3 + Часть B; заметки — `firmware/v22-re-notes.md`, вне git):**
  - подтверждён локальный V22 (`CRC16/XMODEM 0x4531`, round-trip `IDENTICAL`);
  - `0xAC`, `0xAD` и `0xB0` влияют на USB-захват; `0xAE`, `0x9F` и `0xA6` работают только на вторичной внутренней DAC-ветке; `0x06`/`0x08` остаются read-only; `ELECTRIC` использует единый индекс `0..11`;
  - загрузчик `0000:2244` однобанковый и без аппаратной кнопки recovery — переписывание прошивки с нуля отклонено (`docs/DECISIONS.md`, решение 12).
- **Ночной пакет улучшений (26.12, `2062e14..b296d0b`):** IPC EOF, `0xA6` в `SECTION_NODES["mic"]`, троттлинг `wpctl`, `overlay.html` v2, `SettingsDialog`, `eq.pregain`/`mon_eq.pregain`/`rec_eq.pregain`, `drc_mon` `L/M/H`, RU/EN, хоткеи, паритет CLI и фикс сброса сетки в `Daemon._schedule()` (проверено ранее: 466/466 OK).
- **Глубокий аудит v2, 100 % DSP UI и харденинг (26.12, 6 коммитов `4681dbc..8d8e8b5`):**
  - `4681dbc` — надёжность PipeWire, OBS, Write, Guard, Config, IPC и `sc3d`: безопасное завершение `VoiceCheck` и единый `scan_audio()`, `ObsSession` с реконнектом и маскированием ошибок, `batch_verify` с проверкой `live` после `_flush_batch()` и без двойного журналирования, учёт существующих полос в `eq.on`, ротация/запрет симлинков в `Journal` и `list_sessions()`, запрет симлинков/`/tmp` в `guard.py`, `0o700` и числовые массивы в `config.py`, сброс сокета по таймауту и `ERR_INVALID_REQUEST` в `ipc.py`, проверка `Origin` (`403`) на WS оверлея, блокировки `_section_queue`/`_meter_lock`, `device.refresh` через `_refresh_pending`, отмена задачи при понижении `dsp_full` → `dsp_safe`, `write.history` RPC и `partial` в `factory.capture`.
  - `3548fb9` — DRC `GroupParam` в `profiles.py`/`factory.py` (включая `0xAE` в `_PROFILE_DEFAULT_ADDRS`, защиту имён встроенных голосов через `kind=kind`, обрезку `" (копия)"`, выключение `reverb`/`plate`/`freqshift` в `VOICE_PRESETS`), RPC `profile.update`/`profile.rename`, безопасная атомарная запись `_safe_write_text()` в `cli.py`, расширенный `sc3 doctor --json --report`, `GroupParam` в `sc3 set`, `profile rename`, `voice rename|export|import`, `undo --list --json --limit`, тест паритета completions.
  - `9452497` — **100 % покрытие DSP (344/344 записываемых `PARAMS` в UI)**: новые `EqEditor.qml` и `DrcCard.qml` (починен P0-краш `*.q`), `MicDrawer.qml`, `RoutingDrawer.qml` (3 подвкладки, Music DSP и Rec DAC), `VoiceDrawer.qml` (6 плиток, `echo.fc === 0`, `plate.predelay`/`mod`, вкладки Spatial/Mod, CRUD голосов с 2-шаговым удалением), проброс IPC-колбэков в главный поток (`Signal(object)`), состояние дрейфа (`drift`/`driftProfile`/`dismissDrift`), история записей (`writeHistory`), `voice_errors`, полировка `tray.py`.
  - `65b26ec` — вынос `ProfileManagerDialog`/`SettingsDialog` в корень `Main.qml` (`z: 10`, поверх `Header`, взаимоисключение), защита `Ctrl+R/M/B/Z` при фокусе в полях ввода, баннер дрейфа `driftBanner`, липкое закрываемое уведомление `Notice.qml` с Undo, вкладка истории/отката в `ProfileManagerDialog.qml`, динамические `abSlotChoices`, статусы демона и интерактивный 11-параметрический конструктор URL оверлея в `SettingsDialog.qml`, локализация и вёрстка `overlay.html`, убраны тернарники `lang === "en"`, добавлены `activeFocusOnTab`/Space/Return/`Accessible`.
  - `6f1c1fc` — харденинг `packaging/systemd/sc3d.service` (`UMask=0077`, `TimeoutStopSec=15`, `LockPersonality=yes`, `RestrictRealtime=yes`, `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK`), изоляция `HOME`/`XDG_*` в `packaging/arch/PKGBUILD` (`check()`) и перегенерация `.SRCINFO`, `Development Status :: 2 - Pre-Alpha` в `pyproject.toml`, экранирование `%` → `%%` и предупреждения при удалении в `opensc3/install.py`, синхронизация документации (`WRITE.md`, `PLAN.md`, `GOTCHAS.md`, `INTEGRATIONS.md`, `README.md`, `README.ru.md`). В `pyproject.toml` осознанно сохранён `icons/png/*.png` — это 40 отслеживаемых запасных PNG-значков трея, используемых в `opensc3/app/tray.py` и проверяемых `tests/test_app_view.py`.
  - `8d8e8b5` — привязка `ProfileMenu` по горизонтали в границах `Header` (`[14, header.width - 14]`), расширение `implicitWidth: 352 → 376` (устранена обрезка правой рамки и русских описаний на скриншоте `profiles`), регрессионный тест границ при ширине `1200` и `640` в `tests/test_app_qml.py`.

## Ограничение / нюанс

- `profiles.MAX_PROFILE_ITEMS = 128` и `write.MAX_WRITES = 128`: полный 29-узловой снимок `dsp_full` (344 параметра) собирается в памяти, но сериализация >128 элементов в TOML или применение >128 изменённых записей за один проход упирается в эти защитные лимиты (намеренно не ослаблены).

## Проверки (26.12, финал)

- `sc3d.service` — `active` (`/run/user/1000/opensc3/sc3d.sock`, протокол `1.0`, связь `connected`, эфир `OFF`); `safety.write_tier = off`; `journalctl -k -p err -b` — `-- No entries --`.
- `sc3 doctor --json` — `ok: True`, `bad_count: 0`.
- Оверлей `http://127.0.0.1:4466/` — `GET 200` (`25 398` Б), `HEAD 200` (`Content-Security-Policy` есть, `Referrer-Policy: no-referrer`), WS с чужим `Origin: https://evil.example` → **`InvalidStatus 403`**.
- Offscreen-снимок `profiles` после фикса `8d8e8b5` (`1200x938`) проверен визуально — правая рамка, тень и описания `Стрим`/`Радио`/`Студия` без обрезки; временные PNG удалены.
- `ruff check .` — `All checks passed!`.
- Полный прогон `QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software python3 -B -W default -m unittest discover -s tests -v` — **519/519 OK за 73,058 с** (0 ошибок, 0 пропусков, 0 проектных предупреждений; только shutdown `gc: 65 uncollectable objects` от PySide6).

## Следующие шаги (по желанию владельца)

1. **Прослушка вживую (вне эфира):** включить `write_tier = "dsp_safe"` в настройках окна, сделать A/B-прослушку «Подкаст» против PipeWire+OBS, проверить `pw-top` под `batch_verify`, при желании — пробы `0xAD`/`0xAF`/голосов/`ELECTRIC` (`dsp_full`).
2. **OBS Browser Source и хоткеи:** добавить `http://127.0.0.1:4466/` через конструктор URL в настройках окна и привязать D-Bus-вызовы `dev.s1dd1.opensc3` / `/Panel`.
3. **Если нужен Вариант B (патчи V22):** только после покупки запасного SC3, вскрытия платы (SiP vs внешняя SPI NOR Flash) и отработки точек перехвата из `firmware/v22-re-notes.md`.
4. Каталог `~/dev/sc3-linux` → `~/dev/opensc3` — переименует владелец при удобном случае.
