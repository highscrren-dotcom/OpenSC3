# OpenSC3

English · [Русский](README.ru.md)

**OpenSC3** is an open Linux control panel and background daemon for the **fifine AmpliGame SC3** USB audio mixer
(USB `3142:0c33`, MVsilicon BP1048B2). FIFINE ships no Linux software for the SC3; on Linux it works as a plain USB
audio device, and everything else — gains, the built-in voice EQ, noise gate, DRC, voice changer, auto-tune key —
sits behind a vendor HID interface that the kernel does not bind. OpenSC3 talks to it directly.

**Status: pre-alpha**, developed and tested on one machine (CachyOS, KDE Plasma 6 Wayland, PipeWire).
Only firmware **V22** is supported.

## What it does

- **Native mixer window** (Qt6/QML, **RU/EN** switchable) that looks like the SC3 from above, mirrors physical
  faders in real time, shows active voice / ELECTRIC (auto-tune) state, guesses hardware MUTE keys, shows PipeWire
  input/output levels, and displays live DSP CPU/RAM load.
- **Interactive DSP drawers (100 % coverage — 344 / 344 writable parameters across 29 nodes):**
  - **MIC:** reusable 10-band parametric `EqEditor` for voice EQ (`0xA2`), monitor EQ (`0xA5`), and Rec DAC EQ (`0xA6`)
    with inline slot/type editor, hover readout, double-click reset, optional live PipeWire **RTA spectrum** overlay
    (0 USB frames), **5s RAM-only voice check** (off-air record/playback), noise gate/expander (`0x82`) with live input
    bar, mic trim (`0xAC`), monitor DRC (`0x9E`, `DrcCard` with 2-word crossover `Q1`/`Q2` & `L/M/H` bands), and
    read-only hardware frontend diagnostics (`PGA1`/`ADC1`/`AGC1`).
  - **VOICE** (`dsp_full` tier): 6 preset tiles via `applyVoice`, quick presets (`clear`, `hall`, `radio_fx`), saved user
    voice CRUD (**apply / duplicate / rename / TOML export-import / 2-step delete**), interactive 2D Pitch×Formant pad
    (`0x88`/`0x85`), and **Spatial / Modulation** tabs: Echo (`0x89`), Reverb (`0x8A`), Plate (`0x8B`, `0–200 ms`,
    `0–100 %`), Freq Shifter (`0x83`), Howling (`0x84`, 3-way mode), Pitch (`0x85`).
  - **ELECTRIC** (`dsp_full` tier): 12-key wheel plus **chromatic `X`** mode (unavailable on the hardware panel),
    snap mode (`n`/`u`/`l`), and accuracy.
  - **Routing / Mix (3 sub-tabs):** **Trims / Buses** (`0xAC`–`0xB0`, `0xA7`–`0xAB`, Line In CPU warning, PipeWire
    companion-filter alert), **Music DSP** (`0x81` `music_gate`, `0xA0`/`0xA1` `music_eq1`/`music_eq2`, `0x9D`
    `drc_music`), and **Rec DAC** (`0x9F` `drc_rec`, DAC-only on stock V22).
- **Daemon `sc3d` (`systemd --user`):** single USB owner communicating over a local Unix socket
  (`$XDG_RUNTIME_DIR/opensc3/sc3d.sock`, mode `0600`, `SO_PEERCRED`), auto-applying the active profile on hotplug,
  detecting preset overwrites by chassis buttons (`DriftMonitor`), and serving an optional read-only **OBS Browser
  Source overlay** + WebSocket (`http://127.0.0.1:4466/`, `?theme=transparent|dark|light|auto&compact=1&lang=en|ru&meter=0|1&dsp=1&out=1&profile=0|1&fx=0|1&live=0|1&hide_when_ok=1&align=left|center|right&ws=ws://127.0.0.1:4466/ws`,
  off by default). The GUI and CLI fall back transparently to direct mode if `sc3d` is
  not running.
- **Profiles, history & baseline:** built-in `PODCAST`, `STREAM`, `RADIO`, `STUDIO`, and `CLEAN` profiles plus 9
  built-in voice presets (`clear`, `male`, `female`, `robot`, `monster`, `baby`, `elder`, `hall`, `radio_fx`), user
  profiles and voices in `~/.config/opensc3/{profiles,voices}/*.toml`, Profile Manager with **Diff / Duplicate / Rename
  / Metadata edit / TOML import-export / Write History & Undo tab**, dismissible **Drift banner**, quick `A/B` toggle,
  interactive **OBS Overlay URL builder** in Settings, dynamic tray menu, and local `"Factory"` baseline
  (`~/.local/share/opensc3/factory-v22.json`, numeric node values only — including DRC `GroupParam`s in `dsp_full`).
- **Microphone mute & D-Bus remote control:** mute from the window, tray (PipeWire), or session D-Bus
  (`dev.s1dd1.opensc3` / `/Panel`: `activate`, `toggle`, `toggleMicMute`, `setMicMute`, `applyProfile`, `abToggle`,
  `openSection`). Ready recipes for OBS, Waybar, KDE, Hyprland, and Sway: [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md) (Russian).
- **CLI** `sc3`: `doctor [--json] [--report]`, `status [--json]`, `descriptor`, `listen`, `state`, `dump`,
  `live [--json]`, `config path|get|set|reset`, `params [--tier] [--json]`, `set` (supports CSV/JSON DRC groups),
  `profile list|show|diff|apply|save|delete|duplicate|rename|export|import`, `undo [--list [--json] [--limit N]]`,
  `factory status|capture|import`, `daemon run|status|refresh|cancel|section`,
  `watch [--topics ...] [--format json|waybar] [--once]`, `ab`,
  `voice list|show|apply|save|delete|duplicate|rename|export|import`, `electric <key|off>`, `overlay [--url|--check]`,
  `install [--daemon] [--autostart] [--completions]`, `uninstall`.
- **Stream-aware:** while OBS is streaming, recording, or reconnecting — or when OBS status is unknown (fail-closed)
  — OpenSC3 sends zero control frames to the SC3 (read-only `obs-websocket`).

What the SC3 cannot do on stock V22 firmware: physical buttons send no HID events to the PC, and Headphone / Line Out
faders, `MIC MONITOR`, `48V`, and RGB LEDs are invisible to software.

## Safety first

The ACP protocol contains commands that reflash the device or hang its control channel. OpenSC3 verifies the HID
descriptor and V22 build before the first request, enforces an explicit USB control-transfer whitelist
(`ALLOWED_CTL`), never issues HID Feature requests (`0x03xx`), never modifies USB configuration or detaches kernel
drivers, and polls no faster than once per 0.5 s.

Writing is **off by default** (`safety.write_tier = "off"` in `~/.config/opensc3/config.toml`):
- `dsp_safe` (Tier 1): mic trim (`0xAC`), line trim (`0xAE`), voice EQ (`0xA2`), noise gate (`0x82`).
- `dsp_full` (Tier 2): voice effects (`0x83`–`0x8B` with mutual exclusion), monitor/music EQ & gate, routing trims
  (`0xB0` capped at +6 dB), and DRC (`0x9D`–`0x9F` via multi-word group frames `LEN=5/7`).

Writes are checked against a DSP CPU/RAM budget (`0x02`, default ceiling 92 % / 88 %), verified by ACK and readback,
rolled back on mismatch/cancel, logged (`0o600`, `O_NOFOLLOW`, `fsync`), and undoable with `sc3 undo` (every write
is volatile — unplug USB for a full reset). Hard-banned nodes (`0x00`–`0x0D` incl. `ADC1`, `0x11`, `0x80`, `0x8C`,
`0x90`, `0xA3`, `0xA4`, `0xB1`–`0xB6`, `> 0xB6`, `0xFB`–`0xFF`) are blocked in `protocol.py` and verified by AST and
exhaustive unit tests in [tests/test_safety.py](tests/test_safety.py). Details: [docs/WRITE.md](docs/WRITE.md),
[docs/AUDIT.md](docs/AUDIT.md), [docs/GOTCHAS.md](docs/GOTCHAS.md), [docs/RESEARCH.md](docs/RESEARCH.md) (Russian).

## Install

Requirements: Python ≥ 3.11, `libusb`, `pipewire`, `pipewire-audio` (`pw-record`), `wireplumber` (`wpctl`), and for
the window: `pyside6`, `qt6-declarative`, `qt6-svg`, `hicolor-icon-theme`. Optional: `python-websockets`
(**required when OBS is running**, otherwise LiveGuard stays fail-closed `UNKNOWN`), `python-pyudev` (hotplug),
`python-evdev` (`sc3 listen`).

```sh
git clone https://github.com/highscrren-dotcom/OpenSC3.git && cd OpenSC3
sudo install -m 644 udev/70-fifine-sc3.rules /etc/udev/rules.d/
sudo udevadm control --reload
sudo udevadm trigger --action=change --attr-match=idVendor=3142 --attr-match=idProduct=0c33
python3 -m opensc3 doctor            # checks setup without touching the device
python3 -m opensc3 install --daemon  # menu entry, tray icons, and user sc3d.service (no sudo)
```

> **Security note on udev `uaccess`:** granting the logged-in user `rw-` access to the raw `/dev/bus/usb` node of
> the SC3 allows any process in that desktop session to send arbitrary USB requests to the mixer. Keep the rule
> scoped strictly to `3142:0c33`. An Arch package draft is in [packaging/arch](packaging/arch) (not in the AUR yet).

## Use

```sh
python3 -m opensc3.app                       # window and tray (connects to sc3d if running)
python3 -m opensc3 daemon run                # run sc3d daemon in foreground (or enable sc3d.service)
python3 -m opensc3 daemon status             # check running sc3d daemon
python3 -m opensc3 status                    # readable state (~20 read requests, or via sc3d)
python3 -m opensc3 live                      # is OBS streaming, recording, or reconnecting?
python3 -m opensc3 profile list              # built-in, factory, and user profiles
python3 -m opensc3 set mic.trim 3            # dry run: shows frames, sends nothing
python3 -m opensc3 set mic.trim 3 --write    # writes (off-air only), then: python3 -m opensc3 undo --write
```

Installed as a package, the commands are `sc3 …`, `sc3d`, and `opensc3` (the window).

## Credits

Built on public work: [dank0i/sc3](https://github.com/dank0i/sc3) (ACP protocol, firmware analysis),
[wopln/FIFINE-SC3-RGB-Plus](https://github.com/wopln/FIFINE-SC3-RGB-Plus) (firmware identification, bootloader
protocol), [Austrum-lab/fifine-am8](https://github.com/Austrum-lab/fifine-am8) (same protocol on AM8 under Linux),
and the public MVsilicon BP10 SDK ([leadercxn/bp1048_sdk_v0.1.12](https://github.com/leadercxn/bp1048_sdk_v0.1.12)).

## Disclaimer

OpenSC3 is an unofficial project, not affiliated with or endorsed by FIFINE or MVsilicon. "FIFINE" and "AmpliGame"
are trademarks of their respective owners; "SC3" only names the compatible model. No vendor firmware or data is
included. Use at your own risk.

License: [MIT](LICENSE) for code; bundled Arimo fonts under [SIL OFL 1.1](opensc3/app/fonts/Arimo-LICENSE.txt).
