# Интеграции OpenSC3

Готовые рецепты для OBS Studio, Waybar, горячих клавиш KDE Plasma 6 / Hyprland / Sway и автодополнения оболочки.

> **Безопасность:** все команды записи в SC3 (`sc3 set|profile|ab|voice|electric --write` и D-Bus `applyProfile`/`abToggle`) проходят через `safety.write_tier` (по умолчанию `off`) и `OBS LiveGuard` — во время эфира, записи, переподключения или при недоступном OBS к устройству не уходит ни одного кадра ACP.

## 1. OBS Studio — Browser Source оверлей

1. Включите **Настройки → OBS → Локальный WebSocket оверлея** (или `obs.overlay_ws_enabled = true` в `~/.config/opensc3/config.toml`).
2. Добавьте источник **Браузер (Browser Source)** с URL:

```text
http://127.0.0.1:4466/?theme=transparent&lang=ru&meter=1
```

Быстро скопировать адрес из терминала:

```sh
python3 -m opensc3 overlay --url
python3 -m opensc3 overlay --check
```

Параметры строки запроса:
- `theme`: `transparent` (по умолчанию, для OBS), `dark`, `light`, `auto`
- `compact`: `1` (компактная капсула) или `0`
- `lang`: `ru` или `en`
- `meter`: `1` (показывать VU-бар с peak-hold) или `0`
- `out`: `1` (добавить второй VU-бар выхода) или `0`
- `dsp`: `1` (показывать CPU/RAM DSP) или `0`
- `profile`: `1` (по умолчанию) или `0` (скрыть имя профиля)
- `fx`: `1` (по умолчанию) или `0` (скрыть бейджи голоса/ELECTRIC)
- `live`: `1` (по умолчанию) или `0` (скрыть бейдж эфира)
- `hide_when_ok`: `1` (скрывать оверлей, когда всё штатно и нет эфира/мута/ошибок) или `0`
- `align`: `left`, `center`, `right`
- `ws`: свой локальный WebSocket (принимаются только `ws://127.0.0.1:<порт>/…` и `ws://localhost:<порт>/…`)

Оверлей строго read-only и не тянет никаких внешних шрифтов, скриптов или CDN (CSP `default-src 'none'`). Рекомендуемый размер источника: `420 × 84` (обычный вид) или `260 × 56` (`compact=1`).

## 2. Waybar — модуль статуса и быстрых кликов

```jsonc
"custom/opensc3": {
  "exec": "sc3 watch --format waybar",
  "return-type": "json",
  "restart-interval": 3,
  "on-click": "qdbus6 dev.s1dd1.opensc3 /Panel toggle",
  "on-click-right": "qdbus6 dev.s1dd1.opensc3 /Panel toggleMicMute",
  "on-click-middle": "qdbus6 dev.s1dd1.opensc3 /Panel abToggle"
}
```

CSS-классы для `~/.config/waybar/style.css`: `.connected`, `.disconnected`, `.no_access`, `.foreign`, `.error`, `.active`, `.muted`, `.muted-hw`, `.muted-pw`, `.onair`, `.live-unknown`.

```css
#custom-opensc3.muted-hw { color: #ef4444; }
#custom-opensc3.muted-pw { color: #f59e0b; }
#custom-opensc3.onair    { font-weight: 700; color: #f87171; }
```

## 3. Горячие клавиши (D-Bus и CLI)

Работающее окно OpenSC3 (видимое или в трее) регистрирует на сессионной шине D-Bus интерфейс `dev.s1dd1.opensc3.Panel` по адресу `dev.s1dd1.opensc3` / `/Panel`.

> **Важно:** D-Bus `/Panel` доступен только пока запущен GUI-процесс `opensc3` (окно или трей). Для управления без окна (headless) используйте команды CLI `sc3` — они напрямую обращаются к фоновой службе `sc3d` (`sc3 ab --write`, `sc3 profile apply ... --write`, `sc3 voice apply ... --write`, `sc3 electric ... --write`, `sc3 undo --list --json`, `sc3 doctor --report`).

| Метод | Действие |
|---|---|
| `activate` | Показать и поднять окно |
| `toggle` | Показать или скрыть окно |
| `toggleMicMute` | Переключить программный mute микрофона в PipeWire (работает и в эфире) |
| `setMicMute true\|false` | Явно включить/выключить mute в PipeWire |
| `applyProfile <slug>` | Применить профиль (`podcast`, `stream`, `radio`, `studio`, `clean`, `factory`, пользовательский, `undo`) |
| `abToggle` | Переключить слоты A/B |
| `openSection <sec>` | Открыть ящик (`mic`, `voice`, `electric`, `routing` или `""`) |

### KDE Plasma 6

**Параметры системы → Комбинации клавиш → Добавить команду**:
- Mute микрофона: `qdbus6 dev.s1dd1.opensc3 /Panel toggleMicMute`
- Показать/скрыть окно: `qdbus6 dev.s1dd1.opensc3 /Panel toggle`
- Переключение A/B (вне эфира): `qdbus6 dev.s1dd1.opensc3 /Panel abToggle`

### Hyprland

```ini
bind = SUPER, M, exec, qdbus6 dev.s1dd1.opensc3 /Panel toggleMicMute
bind = SUPER SHIFT, S, exec, qdbus6 dev.s1dd1.opensc3 /Panel toggle
bind = SUPER SHIFT, A, exec, sc3 ab --write
```

> **Примечание:** для `electric` и `voice apply` требуется уровень допуска `safety.write_tier = "dsp_full"` (или явный `--tier dsp_full` в прямом режиме); в режиме `sc3d` служба проверяет `safety.write_tier` из `config.toml`.

### Sway

```text
bindsym $mod+m exec qdbus6 dev.s1dd1.opensc3 /Panel toggleMicMute
bindsym $mod+Shift+s exec qdbus6 dev.s1dd1.opensc3 /Panel toggle
bindsym $mod+Shift+e exec sc3 electric X --write
bindsym $mod+Shift+v exec sc3 voice apply clear --write
```

## 4. Автодополнение оболочки (fish, bash, zsh)

Установка для текущего пользователя (без `sudo`, отслеживается в манифесте и удаляется через `sc3 uninstall`):

```sh
python3 -m opensc3 install --daemon --completions
```

После установки доступны подсказки для всех подкоманд `sc3` (включая `doctor --json/--report`, `profile rename`, `voice rename/export/import`, `undo --list --json --limit`), ключей `config`, флагов (`--write`, `--direct`, `--tier`, `--format`, `--snap`, `--accuracy`), встроенных профилей, пресетов голосов и тональностей `ELECTRIC`.

В Arch-пакете (`packaging/arch/PKGBUILD`) completions ставятся системно:
- `/usr/share/fish/vendor_completions.d/sc3.fish`
- `/usr/share/bash-completion/completions/sc3`
- `/usr/share/zsh/site-functions/_sc3`
