# OpenSC3

[English](README.md) · Русский

**OpenSC3** — открытый пульт и фоновая служба под Linux для USB-микшера **fifine AmpliGame SC3** (USB `3142:0c33`,
MVsilicon BP1048B2). Под Linux FIFINE для SC3 ничего не выпускает; система видит его как обычную USB-звуковую карту,
а всё остальное — усиления, встроенные эквалайзер, шумодав, DRC, смена голоса, тональность автотюна — спрятано за
вендорским HID-интерфейсом, который ядро не берёт. OpenSC3 говорит с ним напрямую.

**Состояние: пре-альфа**, разработано и проверено на одной машине (CachyOS, KDE Plasma 6 Wayland, PipeWire).
Поддерживается только прошивка **V22**.

## Что умеет

- **Нативное окно в виде микшера** (Qt6/QML, переключение **RU/EN**): вид сверху, зеркало физических ползунков в
  реальном времени, активный голос / нота ELECTRIC (автотюн), догадка аппаратных клавиш MUTE, уровни входа/выхода из
  PipeWire и живая загрузка DSP (CPU/RAM).
- **Интерактивные ящики DSP (покрытие 100 % — 344 / 344 записываемых параметров в 29 узлах):**
  - **MIC:** переиспользуемый 10-полосный `EqEditor` для EQ голоса (`0xA2`), монитора (`0xA5`) и Rec DAC (`0xA6`) со
    слотами/типами, всплывающим readout, двойным кликом сброса, живым **RTA-спектром из PipeWire** (0 кадров к USB),
    **тестом голоса на 5 с в RAM** (вне эфира), гейтом (`0x82`) с индикатором входа, поправкой MIC (`0xAC`), DRC монитора
    (`0x9E`, `DrcCard`: 2 слова `Q1`/`Q2` и полосы `L/M/H`) и read-only диагностикой входа (`PGA1`/`ADC1`/`AGC1`).
  - **VOICE** (уровень `dsp_full`): 6 плиток через `applyVoice`, быстрые пресеты (`clear`, `hall`, `radio_fx`), свои
    голоса (**применение / дублирование / переименование / TOML / 2-шаговое удаление**), 2D-площадка Pitch×Formant
    (`0x88`/`0x85`), вкладки **Пространство / Модуляция**: Эхо (`0x89`), Реверб (`0x8A`), Пластина (`0x8B`, `0–200 мс`,
    `0–100 %`), Сдвиг Гц (`0x83`), Антизавязка (`0x84`, 3 режима), Высота (`0x85`).
  - **ELECTRIC** (уровень `dsp_full`): колесо из 12 тональностей и **хроматический режим `X`** (недоступный с
    корпуса), привязка (`n`/`u`/`l`) и точность.
  - **Микс / Маршрутизация (3 вкладки):** **Усиления и шины** (`0xAC`–`0xB0`, `0xA7`–`0xAB`, предупреждение Line In и
    двойной обработки PipeWire), **Музыка DSP** (`0x81` `music_gate`, `0xA0`/`0xA1` `music_eq1`/`music_eq2`, `0x9D`
    `drc_music`) и **Запись DAC** (`0x9F` `drc_rec`, в стоке V22 только внутренняя DAC-ветка).
- **Служба `sc3d` (`systemd --user`):** единый владелец USB-интерфейса 4 с локальным Unix-сокетом
  (`$XDG_RUNTIME_DIR/opensc3/sc3d.sock`, права `0600`, `SO_PEERCRED`), автоприменение активного профиля при
  подключении, слежение за перезаписью узлов кнопками корпуса (`DriftMonitor`) и опциональный read-only **оверлей OBS
  Browser Source** + WebSocket (`http://127.0.0.1:4466/`, `?theme=transparent|dark|light|auto&compact=1&lang=ru|en&meter=0|1&dsp=1&out=1&profile=0|1&fx=0|1&live=0|1&hide_when_ok=1&align=left|center|right&ws=ws://127.0.0.1:4466/ws`,
  по умолчанию выключен). Без запущенного `sc3d` окно и CLI автоматически работают напрямую.
- **Профили, история и эталон:** встроенные `PODCAST`, `STREAM`, `RADIO`, `STUDIO` и `CLEAN`, 9 встроенных пресетов
  голосов (`clear`, `male`, `female`, `robot`, `monster`, `baby`, `elder`, `hall`, `radio_fx`), пользовательские профили
  и голоса в `~/.config/opensc3/{profiles,voices}/*.toml`, менеджер профилей с **Diff / дублированием / переименованием
  / метаданными / TOML / вкладкой «История записей»**, закрываемый **баннер дрейфа**, быстрое сравнение `A/B`,
  интерактивный **конструктор URL OBS-оверлея** в настройках, динамический трей и локальный эталон «Как с завода»
  (`~/.local/share/opensc3/factory-v22.json`, только числа узлов, включая DRC `GroupParam` в `dsp_full`).
- **Mute микрофона и управление по D-Bus:** из окна, трея (PipeWire) или сессионной шины (`dev.s1dd1.opensc3` /
  `/Panel`: `activate`, `toggle`, `toggleMicMute`, `setMicMute`, `applyProfile`, `abToggle`, `openSection`). Готовые
  рецепты для OBS, Waybar, KDE, Hyprland и Sway — [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md).
- **Командная строка** `sc3`: `doctor [--json] [--report]`, `status [--json]`, `descriptor`, `listen`, `state`, `dump`,
  `live [--json]`, `config path|get|set|reset`, `params [--tier] [--json]`, `set` (CSV/JSON для групп DRC),
  `profile list|show|diff|apply|save|delete|duplicate|rename|export|import`, `undo [--list [--json] [--limit N]]`,
  `factory status|capture|import`, `daemon run|status|refresh|cancel|section`,
  `watch [--topics ...] [--format json|waybar] [--once]`, `ab`,
  `voice list|show|apply|save|delete|duplicate|rename|export|import`, `electric <key|off>`, `overlay [--url|--check]`,
  `install [--daemon] [--autostart] [--completions]`, `uninstall`.
- **Помнит про эфир:** пока OBS ведёт трансляцию, запись, переподключается или не отвечает (fail-closed `UNKNOWN`),
  OpenSC3 к управляющему каналу микшера не обращается вовсе (read-only `obs-websocket`).

Чего SC3 на заводской прошивке V22 не позволяет: кнопки ничего не шлют компьютеру, а ползунки Headphone / Line Out,
`MIC MONITOR`, `48V` и RGB-подсветка программе не видны.

## Сначала — безопасность

В протоколе ACP есть команды, которые перепрошивают устройство или вешают управляющий канал. OpenSC3 перед первым
запросом сверяет HID-дескриптор и сборку V22, держит жёсткий белый список USB control-запросов (`ALLOWED_CTL`),
никогда не шлёт HID Feature-запросы (`0x03xx`), не трогает конфигурацию USB, не отцепляет драйверы ядра и опрашивает
не чаще раза в 0,5 с.

Запись **по умолчанию выключена** (`safety.write_tier = "off"` в `~/.config/opensc3/config.toml`):
- `dsp_safe` (Tier 1): поправка MIC (`0xAC`), Line In (`0xAE`), EQ голоса (`0xA2`), шумодав (`0x82`).
- `dsp_full` (Tier 2): эффекты голоса (`0x83`–`0x8B` с взаимным исключением), мониторные/музыкальные EQ и шумодав,
  тримы маршрутизации (`0xB0` ограничен +6 дБ) и DRC (`0x9D`–`0x9F` групповыми кадрами `LEN=5/7`).

Перед включением эффектов проверяется бюджет DSP (`0x02`, потолок по умолчанию 92 % CPU / 88 % RAM). Записи идут с
проверкой подтверждения и чтением назад, откатываются при расхождении/отмене, журналируются (`0o600`, `O_NOFOLLOW`,
`fsync`) и отменяются через `sc3 undo` (запись не переживает отключения питания — полный сброс выдёргиванием USB).
Запрещённые узлы (`0x00`–`0x0D` вкл. `ADC1`, `0x11`, `0x80`, `0x8C`, `0x90`, `0xA3`, `0xA4`, `0xB1`–`0xB6`, `> 0xB6`,
`0xFB`–`0xFF`) закрыты в `protocol.py` и проверяются AST/перебором в [tests/test_safety.py](tests/test_safety.py).
Подробно: [docs/WRITE.md](docs/WRITE.md), [docs/AUDIT.md](docs/AUDIT.md), [docs/GOTCHAS.md](docs/GOTCHAS.md),
[docs/RESEARCH.md](docs/RESEARCH.md).

## Установка

Нужно: Python ≥ 3.11, `libusb`, `pipewire`, `pipewire-audio` (`pw-record`), `wireplumber` (`wpctl`), а для окна:
`pyside6`, `qt6-declarative`, `qt6-svg`, `hicolor-icon-theme`. По желанию: `python-websockets` (**нужен при
запущенной OBS**, иначе LiveGuard блокирует доступ с `UNKNOWN`), `python-pyudev` (hotplug), `python-evdev`
(`sc3 listen`).

```sh
git clone https://github.com/highscrren-dotcom/OpenSC3.git && cd OpenSC3
sudo install -m 644 udev/70-fifine-sc3.rules /etc/udev/rules.d/
sudo udevadm control --reload
sudo udevadm trigger --action=change --attr-match=idVendor=3142 --attr-match=idProduct=0c33
python3 -m opensc3 doctor            # проверяет установку, к устройству ничего не шлёт
python3 -m opensc3 install --daemon  # ярлык в меню, значки трея и пользовательский sc3d.service (без sudo)
```

> **Замечание по безопасности udev `uaccess`:** доступ `rw-` к сырому USB-узлу `/dev/bus/usb` SC3 открывает любому
> процессу в сессии пользователя возможность слать устройству произвольные USB-запросы. Держите правило ограниченным
> строго `3142:0c33`. Черновик пакета Arch — [packaging/arch](packaging/arch) (в AUR пока нет).

## Использование

```sh
python3 -m opensc3.app                       # окно и трей (подключится к sc3d, если служба запущена)
python3 -m opensc3 daemon run                # запуск службы sc3d в консоли (либо через sc3d.service)
python3 -m opensc3 daemon status             # состояние службы sc3d
python3 -m opensc3 status                    # понятная сводка (~20 чтений или через sc3d)
python3 -m opensc3 live                      # эфир, запись или переподключение OBS?
python3 -m opensc3 profile list              # встроенные, заводской и пользовательские профили
python3 -m opensc3 set mic.trim 3            # сухой прогон: показывает кадры, ничего не шлёт
python3 -m opensc3 set mic.trim 3 --write    # запись (вне эфира), вернуть: python3 -m opensc3 undo --write
```

После установки пакетом команды называются `sc3 …`, `sc3d` и `opensc3` (окно).

## Благодарности

Опирается на открытые работы: [dank0i/sc3](https://github.com/dank0i/sc3) (протокол ACP, разбор прошивки),
[wopln/FIFINE-SC3-RGB-Plus](https://github.com/wopln/FIFINE-SC3-RGB-Plus) (опознание прошивки, протокол
загрузчика), [Austrum-lab/fifine-am8](https://github.com/Austrum-lab/fifine-am8) (тот же протокол на AM8 под Linux) и
открытый SDK MVsilicon BP10 ([leadercxn/bp1048_sdk_v0.1.12](https://github.com/leadercxn/bp1048_sdk_v0.1.12)).

## Оговорка

OpenSC3 — неофициальный проект, не связан с FIFINE и MVsilicon и не одобрен ими. «FIFINE» и «AmpliGame» — товарные
знаки их владельцев; «SC3» лишь называет совместимую модель. Прошивки и данных производителя в репозитории нет.
Используйте на свой страх и риск.

Лицензия: [MIT](LICENSE) для кода; встроенные шрифты Arimo — [SIL OFL 1.1](opensc3/app/fonts/Arimo-LICENSE.txt).
