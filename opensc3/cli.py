"""sc3 — командная строка к микшеру fifine SC3. Чтение; запись — только по белому списку (docs/WRITE.md).

  sc3 doctor [--json] [--report [-o файл]]  подключён ли SC3, udev, sc3d, конфиг, эталон, PipeWire, OBS (без ACP)
  sc3 status [--json]     сводка: сборка, микрофон, гейт, эффекты, EQ, усиления (~20 чтений ACP или снимок sc3d)
  sc3 dump [-o файл]      всё, что читается (~123 чтения): блоки, типы, имена и значения 54 узлов
  sc3 descriptor          только стандартный GET_DESCRIPTOR интерфейса 4
  sc3 listen [секунд]     что шлют кнопки: evdev (без захвата) + сырой hidraw + громкость PipeWire по умолчанию
  sc3 live [--json]       идёт ли эфир или запись в OBS (GetStreamStatus, GetRecordStatus) — к SC3 не обращается
  sc3 state               состояние для окна (JSON): эфир → разрешение на ACP → один набор чтений (8) + PipeWire
  sc3 config path|get|set|reset           конфигурация OpenSC3 (через sc3d или ~/.config/opensc3/config.toml)
  sc3 daemon run|status|refresh|cancel|section   управление службой пользователя sc3d
  sc3 factory status|capture|import       эталонный снимок узлов SC3 без имён прошивки
  sc3 watch [--topics ...] [--format json|waybar] [--once]   поток событий sc3d
  sc3 overlay [--url] [--check]           URL и проверка локального оверлея OBS Browser Source
  sc3 install [--autostart] [--daemon] [--completions] [--dry-run]   ярлык, значки, служба и дополнения — без sudo
  sc3 uninstall [--dry-run]               убрать ровно поставленное (по манифесту ~/.local/share/opensc3/installed.json)

Запись (этап 3; по умолчанию — сухой прогон: план и кадры, к SC3 не обращается; отправка — только с --write):
  sc3 params [--tier dsp_safe|dsp_full] [--json]   что можно писать: ключи белого списка, узлы, границы
  sc3 set <ключ> <знач.>  один параметр (для групп DRC — через запятую или JSON-массив); --from дамп.json
  sc3 profile list|show|diff|apply|save|delete|duplicate|rename|export|import   профили звука
  sc3 voice list|show|apply|save|delete|duplicate|rename|export|import          пресеты и пользовательские голоса
  sc3 electric <тональность> [--snap n|u|l] [--accuracy 0..10]           автотюн ELECTRIC (в т.ч. X и off)
  sc3 ab                  переключение A/B между активным профилем и слотом B
  sc3 undo [--list [--limit N] [--json]]  вернуть исходные значения последнего сеанса записи (по журналу)

status, dump, descriptor, state, profile diff и запись идут к SC3 только вне эфира (OBS: OFF) и не чаще раза в 5 с
(отметка общая с окном) — иначе отказ до открытия USB, код 3 (state — JSON с acp_note). Обхода нет. Запись — ещё и
не чаще одного кадра за 0,5 с, с чтением назад и откатом (write.py).

Запуск из каталога проекта: python3 -m opensc3 <команда>.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import select
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

from . import layouts as L
from . import protocol as P

BY_ID = Path("/dev/input/by-id")
SYS_INPUT = Path("/sys/class/input")
SYS_HIDRAW = Path("/sys/class/hidraw")
RULE = Path("/etc/udev/rules.d/70-fifine-sc3.rules")
SYSTEM_RULE = Path("/usr/lib/udev/rules.d/70-fifine-sc3.rules")  # так его ставит пакет (packaging/arch)
REPO_RULE = Path(__file__).resolve().parent.parent / "udev" / "70-fifine-sc3.rules"


def _dev_under_usb(dev_node: Path, usb_dir: Path, sys_class: Path) -> bool:
    try:
        target = dev_node.resolve().name
        link = (sys_class / target / "device").resolve()
        base = usb_dir.resolve()
        return link == base or base in link.parents
    except OSError:
        return False


def _find_input_devices(by_id: Path = BY_ID) -> tuple[Path | None, Path | None]:
    """Поиск evdev и hidraw SC3 по USB VID:PID через sysfs (с приоритетом /dev/input/by-id)."""
    usb_dir = _usb_dev()
    event: Path | None = None
    hidraw: Path | None = None
    if usb_dir is not None and by_id.is_dir():
        try:
            entries = sorted(by_id.iterdir())
        except OSError:
            entries = []
        for p in entries:
            if event is None and p.name.endswith("-event-if03") and _dev_under_usb(p, usb_dir, SYS_INPUT):
                event = p
            elif hidraw is None and p.name.endswith("-if03-hidraw") and _dev_under_usb(p, usb_dir, SYS_HIDRAW):
                hidraw = p
    if usb_dir is not None:
        if event is None and SYS_INPUT.is_dir():
            for cls_dir in sorted(SYS_INPUT.glob("event*")):
                cand = Path("/dev/input") / cls_dir.name
                if _dev_under_usb(cand, usb_dir, SYS_INPUT):
                    event = cand
                    break
        if hidraw is None and SYS_HIDRAW.is_dir():
            for cls_dir in sorted(SYS_HIDRAW.glob("hidraw*")):
                cand = Path("/dev") / cls_dir.name
                if _dev_under_usb(cand, usb_dir, SYS_HIDRAW):
                    hidraw = cand
                    break
    return event, hidraw


def _usb_dev() -> Path | None:
    from .hotplug import usb_device
    return usb_device()


def _rules(p: Path) -> list[str]:
    """Действующие строки правила udev — без комментариев и пустых строк."""
    return [ln.strip() for ln in p.read_text().splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def _rule() -> Path | None:
    """Действующее правило udev: /etc перекрывает /usr/lib (пакет) с тем же именем."""
    return next((p for p in (RULE, SYSTEM_RULE) if p.exists()), None)


def _safe_write_text(path: Path, text: str) -> None:
    """Атомарная запись текста с отказом для симлинков (цели и родительского каталога) и `O_NOFOLLOW`."""
    import secrets
    import stat

    if not path.name or path.name in (".", ".."):
        raise OSError(f"некорректный путь файла: {path}")
    if path.is_symlink():
        raise OSError(f"отказ писать в симлинк: {path}")
    parent = path.parent
    if parent.is_symlink():
        raise OSError(f"отказ писать через каталог-симлинк: {parent}")
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    dir_fd = os.open(parent, dir_flags)
    try:
        try:
            st = os.lstat(path.name, dir_fd=dir_fd)
        except FileNotFoundError:
            st = None
        if st is not None:
            if stat.S_ISLNK(st.st_mode):
                raise OSError(f"отказ писать в симлинк: {path}")
            if not stat.S_ISREG(st.st_mode):
                raise OSError(f"не обычный файл: {path}")
        tmp_name = f".{path.name}.{secrets.token_hex(8)}.tmp"
        file_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp_name, file_flags, 0o600, dir_fd=dir_fd)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(text.encode("utf-8"))
                fh.flush()
                os.fsync(fh.fileno())
            try:
                st_after = os.lstat(path.name, dir_fd=dir_fd)
            except FileNotFoundError:
                st_after = None
            if st_after is not None and not stat.S_ISREG(st_after.st_mode):
                raise OSError(f"отказ заменить симлинк или спецфайл: {path}")
            os.replace(tmp_name, path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            with contextlib.suppress(OSError):
                os.fsync(dir_fd)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name, dir_fd=dir_fd)
            raise
    finally:
        os.close(dir_fd)


def _redact_secrets(text: str) -> str:
    """Скрывает возможные пароли/токены в строках ошибок для `doctor` и отчёта."""
    import re
    cleaned = re.sub(
        r'((?:server_password|password|authentication|token|secret)["\']?\s*[:=]\s*)(?:"[^"]*"|\'[^\']*\'|[^\s,}]+)',
        r"\1***",
        text,
        flags=re.IGNORECASE,
    )
    return " ".join(cleaned.split())[:200]


def _doctor_probe_sc3d() -> dict[str, object]:
    from . import ipc
    sock = ipc.default_socket_path()
    info: dict[str, object] = {
        "socket": str(sock),
        "socket_exists": os.path.lexists(sock),
        "running": False,
        "protocol_version": None,
        "link": None,
        "live": None,
        "error": "",
    }
    try:
        with ipc.IpcClient(sock, timeout=1.0) as client:
            hello = client.ping(timeout=0.5)
            snap = client.call("state.snapshot", timeout=1.0)
        st = (snap.get("state") or {}) if isinstance(snap, dict) else {}
        sc3 = st.get("sc3") or {}
        info["running"] = True
        info["protocol_version"] = hello.get("protocol_version") if isinstance(hello, dict) else None
        info["link"] = sc3.get("link")
        info["live"] = st.get("live")
    except (ipc.IpcUnavailable, ipc.IpcError, OSError, TimeoutError) as exc:
        info["error"] = _redact_secrets(str(exc))
    return info


def _doctor_probe_config() -> dict[str, object]:
    import tomllib

    from . import config as C
    cfg_path = C.default_config_path()
    exists = os.path.lexists(cfg_path)
    info: dict[str, object] = {
        "path": str(cfg_path),
        "exists": exists,
        "valid": True,
        "write_tier": "off",
        "error": "",
    }
    if exists:
        try:
            raw = C._read_regular_text(cfg_path, max_bytes=C.MAX_CONFIG_BYTES)
            tomllib.loads(raw)
            cfg = C.load_config(cfg_path)
            info["write_tier"] = cfg.safety.write_tier
        except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
            info["valid"] = False
            info["error"] = _redact_secrets(str(exc))
    else:
        cfg = C.load_config()
        info["write_tier"] = cfg.safety.write_tier
    return info


def cmd_doctor(a) -> int:
    import ctypes
    import platform

    from . import factory as F
    from . import obs as OBS
    from . import pipewire as PW
    from . import write as W

    as_json = bool(getattr(a, "json", False))
    as_report = bool(getattr(a, "report", False))
    out_file = getattr(a, "output", None)
    bad = 0
    checks: list[dict[str, object]] = []
    lines_out: list[str] = []

    def record(cid: str, ok: bool, text: str, *, required: bool = True, hint: str = "") -> None:
        nonlocal bad
        if required and not ok:
            bad += 1
        checks.append({
            "id": cid,
            "ok": ok,
            "severity": "required" if required else "info",
            "message": text,
            "hint": hint if hint and not ok else "",
        })
        sym = "✓" if ok else ("✗" if required else "•")
        rendered = f"{sym} {text}" + (f"\n    → {hint}" if hint and not ok else "")
        lines_out.append(rendered)

    dev = _usb_dev()
    usb_info: dict[str, object] | None = None
    node: Path | None = None
    record("usb_device", dev is not None, "SC3 подключён (USB 3142:0c33)", hint="воткни USB")
    if dev is not None:
        try:
            bus = int((dev / "busnum").read_text())
            num = int((dev / "devnum").read_text())
            speed = (dev / "speed").read_text().strip()
        except (OSError, ValueError) as e:
            record("usb_sysfs", False, f"не прочитать атрибуты sysfs {dev.name}: {e}")
        else:
            node = Path(f"/dev/bus/usb/{bus:03d}/{num:03d}")
            ifaces: dict[str, str] = {}
            lines_out.append(f"  {dev.name}: шина {bus}, адрес {num}, {speed} Мбит/с")
            for i in (3, 4):
                drv = dev / f"{dev.name}:1.{i}" / "driver"
                try:
                    name = os.path.basename(os.readlink(drv)) if drv.exists() else "нет"
                except OSError:
                    name = "нет"
                ifaces[str(i)] = name
                lines_out.append(f"  интерфейс {i}: драйвер {name}")
            usb_info = {
                "device": dev.name,
                "bus": bus,
                "dev": num,
                "speed": speed,
                "node": str(node),
                "interfaces": ifaces,
            }

    rule = _rule()
    if REPO_RULE.exists():
        hint = f"sudo install -m 644 {REPO_RULE} /etc/udev/rules.d/"
    else:
        hint = "установи правило 70-fifine-sc3.rules (из пакета или репозитория) в /etc/udev/rules.d/"
    record("udev_rule", rule is not None, f"правило udev {rule or RULE}", hint=hint)
    matches_repo: bool | None = None
    if rule is not None and REPO_RULE.exists():
        try:
            matches_repo = _rules(rule) == _rules(REPO_RULE)
        except OSError as e:
            matches_repo = False
            lines_out.append(f"  не прочитать правило udev: {e}")
        record("udev_match", matches_repo, "правило совпадает с udev/ в репо (без комментариев)",
               hint="переустановить из репо и sudo udevadm control --reload")

    event, hidraw = _find_input_devices() if dev is not None else (None, None)
    input_info: dict[str, dict[str, object] | None] = {"evdev": None, "hidraw": None}
    for key, p, what in (("evdev", event, "кнопки (evdev)"), ("hidraw", hidraw, "кнопки (hidraw)")):
        if p is None:
            record(f"input_{key}", False, f"{what}: не найдено для SC3 (опционально)", required=False,
                   hint="проверь подключение и правило udev")
        else:
            readable = p.exists() and os.access(p, os.R_OK)
            input_info[key] = {"path": str(p), "readable": readable}
            record(f"input_{key}", readable, f"{what}: {p.name}", required=False,
                   hint="sudo udevadm trigger --action=change " + str(p))

    if node is not None:
        record("usb_node_access", os.access(node, os.R_OK | os.W_OK),
               f"USB-узел {node} для ACP (нужны чтение и запись)",
               hint="этап 2 правила; sudo udevadm trigger --action=change --attr-match=idVendor=3142 --attr-match=idProduct=0c33")

    try:
        ctypes.CDLL("libusb-1.0.so.0")
        record("libusb", True, "libusb-1.0")
    except OSError:
        record("libusb", False, "libusb-1.0", hint="sudo pacman -S libusb")

    has_evdev = importlib.util.find_spec("evdev") is not None
    record("python_evdev", has_evdev,
           "python-evdev (для кнопок)" if has_evdev else "python-evdev (для кнопок, не установлен — опционально)",
           required=False, hint="sudo pacman -S python-evdev")

    card = Path("/proc/asound/SC3")
    record("alsa_card", card.exists(), "звуковая карта ALSA «SC3»")

    modules_info: dict[str, bool] = {"evdev": has_evdev}
    for mod, purpose in (("websockets", "OBS LiveGuard"), ("pyudev", "hotplug в окне")):
        ok = importlib.util.find_spec(mod) is not None
        modules_info[mod] = ok
        record(f"mod_{mod}", ok, f"{mod} ({purpose}{'' if ok else ', не установлен'})", required=False)

    tools_info: dict[str, bool] = {}
    for tool, purpose in (
        ("pw-dump", "поиск узлов PipeWire"),
        ("pw-record", "индикаторы уровней"),
        ("pw-play", "проверка голоса"),
        ("wpctl", "mute в PipeWire"),
        ("stdbuf", "потоковый вывод уровней"),
    ):
        ok = shutil.which(tool) is not None
        tools_info[tool] = ok
        record(f"tool_{tool}", ok, f"{tool} ({purpose}{'' if ok else ', не найден'})", required=False)

    sc3d_info = _doctor_probe_sc3d()
    if sc3d_info["running"]:
        record(
            "sc3d", True,
            f"sc3d: работает (протокол {sc3d_info['protocol_version'] or '?'}, "
            f"связь {sc3d_info['link'] or '?'}, эфир {str(sc3d_info['live'] or '?').upper()})",
            required=False,
        )
    else:
        record("sc3d", False, f"sc3d: не запущен ({sc3d_info['socket']})", required=False)

    cfg_info = _doctor_probe_config()
    if cfg_info["valid"]:
        cfg_label = f"config.toml: write_tier={cfg_info['write_tier']}" + ("" if cfg_info["exists"] else " (по умолчанию)")
        record("config", True, cfg_label, required=False)
    else:
        record("config", False, f"config.toml: ошибка чтения ({cfg_info['error']})", required=False)

    base_path = F.default_baseline_path()
    base_data = F.load_baseline(base_path)
    factory_info: dict[str, object] = {
        "path": str(base_path),
        "exists": base_data is not None,
        "node_count": len((base_data or {}).get("nodes") or {}),
        "firmware": (base_data or {}).get("firmware"),
        "source": (base_data or {}).get("source"),
    }
    if base_data is not None:
        record("factory", True, f"factory-v22.json: {factory_info['node_count']} узлов ({base_path})", required=False)
    else:
        record("factory", False, f"factory-v22.json: не найден ({base_path})", required=False)

    pw_err = ""
    try:
        pw_nodes = PW.find_sc3()
    except Exception as exc:  # noqa: BLE001 — диагностика не должна падать
        pw_nodes = None
        pw_err = _redact_secrets(str(exc))
    pw_info: dict[str, object] = {
        "present": pw_nodes is not None,
        "source_id": getattr(pw_nodes, "source_id", None) if pw_nodes is not None else None,
        "source_name": getattr(pw_nodes, "source_name", None) if pw_nodes is not None else None,
        "sink_id": getattr(pw_nodes, "sink_id", None) if pw_nodes is not None else None,
        "sink_name": getattr(pw_nodes, "sink_name", None) if pw_nodes is not None else None,
    }
    if pw_nodes is not None:
        record("pipewire_sc3", True,
               f"PipeWire SC3: source={pw_info['source_name'] or pw_info['source_id'] or '—'}, "
               f"sink={pw_info['sink_name'] or pw_info['sink_id'] or '—'}",
               required=False)
    else:
        msg = "PipeWire SC3: узлы не найдены" + (f" ({pw_err})" if pw_err else "")
        record("pipewire_sc3", False, msg, required=False)

    try:
        live, since, obs_detail = OBS.live_status_detail(timeout=1.0)
    except Exception as exc:  # noqa: BLE001 — диагностика не должна падать
        from .model import Live
        live, since, obs_detail = Live.UNKNOWN, None, str(exc)
    safe_obs_detail = _redact_secrets(obs_detail) if obs_detail else ""
    obs_info: dict[str, object] = {
        "live": live.value,
        "since": since,
        "detail": safe_obs_detail,
    }
    obs_msg = f"OBS LiveGuard: {live.value.upper()}" + (f" ({safe_obs_detail})" if safe_obs_detail else "")
    record("obs_live", live.value != "unknown", obs_msg, required=False)

    summary = "всё в порядке" if not bad else f"проблем: {bad}"
    lines_out.append(summary)

    report: dict[str, object] = {
        "ok": bad == 0,
        "bad_count": bad,
        "checks": checks,
        "usb": usb_info,
        "udev": {"rule": str(rule) if rule is not None else None, "matches_repo": matches_repo},
        "input": input_info,
        "modules": modules_info,
        "tools": tools_info,
        "sc3d": sc3d_info,
        "config": cfg_info,
        "factory": factory_info,
        "pipewire": pw_info,
        "obs": obs_info,
    }

    if as_report:
        sessions = W.list_sessions(W.default_journal(), limit=10)
        clean_sessions = [
            {**s, "what": _redact_secrets(str(s.get("what", "")))}
            for s in sessions
        ]
        meta = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "recent_sessions": clean_sessions,
        }
        report["bundle"] = meta
        if as_json:
            text = json.dumps(report, ensure_ascii=False, indent=1) + "\n"
        else:
            header = [
                "OpenSC3 bug-report bundle (без чтения ACP и без секретов)",
                f"generated_at: {meta['generated_at']}",
                f"python: {meta['python']}",
                f"platform: {meta['platform']}",
                "",
                *lines_out,
                "",
                f"recent_sessions: {len(clean_sessions)}",
            ]
            for s in clean_sessions:
                header.append(
                    f"  {s.get('session', '?')}  {s.get('what', '?')}  writes={s.get('writes', 0)}  ended={bool(s.get('ended'))}"
                )
            text = "\n".join(header) + "\n"
    elif as_json:
        text = json.dumps(report, ensure_ascii=False, indent=1) + "\n"
    else:
        text = "\n".join(lines_out) + "\n"

    if out_file:
        try:
            _safe_write_text(Path(out_file), text)
        except OSError as exc:
            print(f"✗ не удалось сохранить {out_file}: {exc}", file=sys.stderr)
            return 1
        if not as_json:
            print(f"✓ отчёт сохранён: {out_file}")
    else:
        print(text, end="")
    return 1 if bad else 0


SC3_BUSY = P.Sc3Busy.TEXT  # интерфейс 4 держит другой процесс — окно опрашивает SC3 (решение 9)


def _open():
    """SC3 для набора чтений. Занят окном — `Sc3Busy` (его текст и печатается)."""
    from .device import Sc3
    return Sc3.open()


class Refused(Exception):
    """К SC3 сейчас нельзя: эфир, неизвестный эфир или правило 4. Обхода нет."""


@contextlib.contextmanager
def _acp():
    """Сессия ACP для status/dump/descriptor: свежий статус OBS → AcpGuard (общая отметка с окном и `sc3 state`)
    → открыть SC3. Отказ — до открытия USB. Отметка ставится и при неудачном открытии/чтении."""
    from .guard import AcpGuard, default_stamp
    from .obs import live_status
    live, _since = live_status()
    guard = AcpGuard(stamp=default_stamp())
    note = guard.check(live)
    if note:
        raise Refused(note)
    try:
        with _open() as s:
            yield s
    finally:
        guard.mark()


def cmd_descriptor(_a) -> int:
    with _acp() as s:
        parsed = s.check_descriptor()
        print(f"дескриптор интерфейса 4 ({len(s.descriptor)} байт): {s.descriptor.hex(' ')}")
        print(f"  страница {parsed['page']:#06x}, usage {parsed['usage']:#06x}, Report ID {parsed['report_ids'] or 'нет'}, "
              f"вход {parsed['in'] // 8}, выход {parsed['out'] // 8}, feature {parsed['feature'] // 8} байт")
    return 0


def _onoff(v: int) -> str:
    return "вкл." if v else "выкл."


def _try_daemon_client(direct: bool = False):
    """Возвращает живой `IpcClient` к `sc3d`, если не задан `--direct` и сокет отвечает на `ping`."""
    if direct:
        return None
    from . import ipc
    client = ipc.IpcClient(timeout=1.5)
    try:
        client.ping(timeout=0.5)
        return client
    except (ipc.IpcUnavailable, ipc.IpcError, OSError, TimeoutError):
        client.close()
        return None


def _cli_tier(a) -> str:
    """Уровень допуска для CLI: явный `--tier`, иначе `dsp_full` из `config.toml`, иначе `dsp_safe`."""
    from . import config as C
    explicit = getattr(a, "tier", None)
    if explicit is not None:
        return explicit
    cfg = C.load_config()
    return "dsp_full" if cfg.safety.write_tier == "dsp_full" else "dsp_safe"


def _load_cli_profile(name: str, *, tier: str = "dsp_safe"):
    from . import factory as F
    from . import profiles as PR
    baseline = F.load_baseline()
    fp = F.factory_profile(baseline, tier=tier)
    return PR.load_profile(name, factory_profile=fp)


def _ipc_run_write(client, method: str, params: dict, label: str, *, label_fn=None) -> int:
    """Отправляет задание записи в `sc3d` и ждёт `write.done` через поток NDJSON."""
    from . import ipc
    try:
        stream = client.subscribe(("write",), timeout=15.0)
    except (ipc.IpcUnavailable, ipc.IpcError, OSError, TimeoutError) as exc:
        print(f"✗ не удалось подписаться на события sc3d: {exc}", file=sys.stderr)
        return 1
    try:
        try:
            res = client.call(method, params, timeout=5.0)
        except ipc.IpcError as exc:
            if exc.code == ipc.ERR_LIVE_GUARD_BLOCKED:
                raise Refused(exc.message) from None
            print(f"✗ {exc.message}", file=sys.stderr)
            return 1
        except (ipc.IpcUnavailable, OSError, TimeoutError) as exc:
            print(f"✗ связь с sc3d потеряна: {exc}", file=sys.stderr)
            return 1
        if not isinstance(res, dict):
            print("✗ неожиданный ответ sc3d", file=sys.stderr)
            return 1
        if label_fn is not None:
            label = label_fn(res)
        if res.get("status") == "noop":
            print(res.get("message") or "писать нечего")
            return 0
        job_id = res.get("job_id")
        if not job_id:
            print("✓ задание принято")
            return 0
        while True:
            ev = stream.next(timeout=35.0)
            if ev is None:
                print(f"✗ таймаут ожидания write.done от sc3d ({label})", file=sys.stderr)
                return 1
            name = ev.get("event")
            data = ev.get("data") or {}
            if data.get("job_id") != job_id:
                continue
            if name == "write.progress" and data.get("op") not in ("start", "intent", None):
                print(f"  [{data.get('done', 0)}/{data.get('total', '?')}] {data.get('key', '')}")
            elif name == "write.done":
                status = data.get("status")
                if status == "ok":
                    n = data.get("done_count", 0)
                    print(f"✓ {label}: записано кадров — {n}" if n else "писать было нечего: всё уже так")
                    for sk in data.get("skipped") or ():
                        print(f"• {sk}: пропуск (значение меняли с панели)")
                    return 0
                if status == "refused":
                    raise Refused(data.get("error") or "запись отклонена")
                print(f"✗ {label}: {data.get('error') or status}", file=sys.stderr)
                return 1
    finally:
        stream.close()


def _status_from_snapshot(snap: dict, *, as_json: bool = False) -> int:
    st = snap.get("state") or {}
    sc3 = st.get("sc3") or {}
    if as_json:
        print(json.dumps(snap, ensure_ascii=False, indent=1))
        return 0 if sc3.get("link") == "connected" else 2
    audio = st.get("audio") or {}
    load = sc3.get("dsp_load")
    load_s = f"{round(load * 100)} %" if isinstance(load, (int, float)) else "?"
    print(f"SC3 (через sc3d): связь {sc3.get('link', '?')}, сборка {sc3.get('firmware') or '?'}, "
          f"эфир {str(st.get('live', '?')).upper()}, загрузка DSP {load_s}")
    mic = sc3.get("mic") or {}
    line_in = sc3.get("line_in") or {}
    print(f"Микрофон: ползунок {mic.get('fader')}, trim {mic.get('trim_db')} дБ, "
          f"hw mute {mic.get('muted')}, PipeWire mute {audio.get('pw_muted')}")
    print(f"Line In: ползунок {line_in.get('fader')}; "
          f"CHANGE VOICE {sc3.get('voice') or 'выкл.'}, ELECTRIC {sc3.get('electric_key') or 'выкл.'}")
    if snap.get("profile_label"):
        print(f"Профиль: {snap['profile_label']}")
    if snap.get("double_processing"):
        print("⚠ Обнаружена возможная двойная обработка PipeWire")
    if st.get("acp_note"):
        print(f"• {st['acp_note']}")
    return 0 if sc3.get("link") == "connected" else 2


def cmd_status(a) -> int:
    as_json = bool(getattr(a, "json", False))
    client = _try_daemon_client(getattr(a, "direct", False))
    if client is not None:
        try:
            snap = client.call("state.snapshot")
        finally:
            client.close()
        return _status_from_snapshot(snap, as_json=as_json)
    from .reader import STEP, electric_key, voice
    with _acp() as s:
        v_raw = s.verify()
        q_raw = s.read(0x02)
        sys_raw = s.read(0x01)
        adc_raw = s.read(0x07)
        pga_raw = s.read(0x06)
        agc_raw = s.read(0x08)
        addrs = (0x82, 0x83, 0x85, 0x86, 0x87, 0x88, 0x89, 0x8A, 0xA2, 0xA5, 0xAB, 0xAC, 0xAE, 0xB0, 0xB6)
        nodes = {a: s.node(a) for a in addrs}
        ok, fail = s.ok, s.fail
    try:
        v = L.version(v_raw)
        ver = f"чип {v['chip']:#04x}, эффекты {'.'.join(map(str, v['effects']))}, библиотека {'.'.join(map(str, v['library']))}"
    except ValueError:
        ver = "?"
    try:
        q = L.query(q_raw) if q_raw is not None else None
    except (ValueError, struct.error):
        q = None
    sysb = L.system(sys_raw) if sys_raw is not None else {}
    adc1 = L.adc(adc_raw) if adc_raw is not None else {}
    pga1 = L.pga1(pga_raw) if pga_raw is not None else {}
    agc1 = L.agc(agc_raw) if agc_raw is not None else {}
    sr = L.sample_rate(sysb.get("sr_index", -1))
    load = (f"{q['mcps']}/{q['cpu_mhz']} МГц ({100 * q['mcps'] // max(q['cpu_mhz'], 1)} %)"
            if q and q.get("cpu_mhz") else "?")
    vol = adc1.get("vol_l")
    pga = L.mic_pga_db(pga1["mic1_gain"]) if "mic1_gain" in pga1 else None
    boost_i = pga1.get("mic1_boost")
    boost_s = L.MIC_BOOST[boost_i] if isinstance(boost_i, int) and 0 <= boost_i < len(L.MIC_BOOST) else "?"
    hpf_i = adc1.get("hpf")
    hpf_s = L.ADC_HPF[hpf_i] if isinstance(hpf_i, int) and 0 <= hpf_i < len(L.ADC_HPF) else "?"
    vc = voice(nodes[0x85]) if nodes[0x85] and len(nodes[0x85]) > 1 else None
    ek = electric_key(nodes[0x86]) if nodes[0x86] and len(nodes[0x86]) > 1 else None
    if as_json:
        eq_out: dict[str, object] = {}
        for eq_addr in (0xA2, 0xA5):
            if nodes[eq_addr]:
                try:
                    eq_out[f"{eq_addr:#04x}"] = L.eq(nodes[eq_addr])
                except ValueError:
                    eq_out[f"{eq_addr:#04x}"] = None
        gains = {
            f"{addr:#04x}": (
                {"raw": nodes[addr][2], "db": round(L.q12_db(nodes[addr][2]), 2)}
                if nodes[addr] and len(nodes[addr]) >= 3 else None
            )
            for addr in (0xAB, 0xAC, 0xAE, 0xB0, 0xB6)
        }
        payload = {
            "source": "direct",
            "firmware": ver,
            "sample_rate_hz": sr,
            "dsp_load": q,
            "mic": {
                "vol": vol,
                "vol_db": round(L.adc_vol_db(vol), 2) if vol is not None else None,
                "pga_db": round(pga, 2) if pga is not None else None,
                "boost": boost_s,
                "hpf": hpf_s,
                "dc_blocker": bool(adc1["dc_blocker"]) if "dc_blocker" in adc1 else None,
            },
            "gate": {
                "agc_gate": bool(agc1["gate_en"]) if "gate_en" in agc1 else None,
                "agc_mode": bool(agc1["mode"]) if "mode" in agc1 else None,
                "gate_threshold": agc1.get("gate_threshold"),
                "ns_0x82": nodes[0x82],
            },
            "voice": vc,
            "electric_key": ek,
            "eq": eq_out,
            "gains": gains,
            "counters": {"ok": ok, "fail": fail},
        }
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return 0 if not fail else 2
    print(f"SC3: сборка V22 ({ver}); DSP {sr or '?'} Гц, загрузка {load}")
    if vol is None:
        mic_vol = "?"
    else:
        # MUTE MIC лишь обнуляет эту громкость (флаг mute в 0x07 не меняется): 0 — MUTE или ползунок внизу (§14)
        where = " — MUTE или ползунок внизу" if vol == 0 else f" — ползунок Mic, ступень {round(vol / STEP)}/31"
        mic_vol = f"{vol} ({L.adc_vol_db(vol):+.1f} дБ){where}"
    pga_s = f"{pga:+.2f} дБ" if pga is not None else "?"
    dc_s = _onoff(adc1["dc_blocker"]) if "dc_blocker" in adc1 else "?"
    print(f"Микрофон: цифровая громкость {mic_vol}; PGA {pga_s}, boost {boost_s}; ФВЧ {hpf_s}, DC-блокер {dc_s}")
    ns = nodes[0x82]
    ns_s = f"{_onoff(ns[0])} ({ns[1] / 100:.0f} дБ, {ns[2]}:1)" if ns and len(ns) >= 3 else "?"
    agc_gate = _onoff(agc1["gate_en"]) if "gate_en" in agc1 else "?"
    agc_mode = _onoff(agc1["mode"]) if "mode" in agc1 else "?"
    print(f"Гейт AGC1: {agc_gate} (порог {agc1.get('gate_threshold', '?')}); AGC {agc_mode}; шумодав 0x82: {ns_s}")
    fx = []
    if nodes[0x85] and len(nodes[0x85]) >= 2 and nodes[0x85][0]:
        fx.append(f"сдвиг высоты {nodes[0x85][1]}")
    for fx_addr, label in ((0x83, "сдвиг частоты"), (0x87, "voice changer"), (0x88, "voice changer pro"),
                           (0x89, "эхо"), (0x8A, "реверберация")):
        if nodes[fx_addr] and nodes[fx_addr][0]:
            fx.append(label)
    try:
        at = L.autotune(nodes[0x86]) if nodes[0x86] else None
    except ValueError:
        at = None
    if at and at["enable"]:
        fx.append(f"автотюн (по SDK {at['key']}, привязка {at['snap']})")
    print("Эффекты голоса: " + (", ".join(fx) if fx else "все выключены")
          + (f"; тональность автотюна по SDK {at['key']}" if at and not at["enable"] else ""))
    print(f"Панель: CHANGE VOICE {vc or ('выкл.' if vc == '' else '?')}, "
          f"ELECTRIC {ek or ('выкл.' if ek == '' else '?')} (подпись как на панели)")
    for eq_addr in (0xA2, 0xA5):
        if nodes[eq_addr]:
            try:
                e = L.eq(nodes[eq_addr])
            except ValueError:
                print(f"EQ {eq_addr:#04x}: ?")
                continue
            fl = "; ".join(f"{f['type']} {f['f0']} Гц {f['gain_db']:+.1f} дБ" for f in e["filters"]) or "фильтров нет"
            print(f"EQ {eq_addr:#04x}: {_onoff(e['enable'])}: {fl}")

    def fmt_gain(addr: int) -> str:
        vals = nodes[addr]
        if not vals or len(vals) < 3:
            return "?"
        return f"{vals[2]} ({L.q12_db(vals[2]):+.1f} дБ)"

    b6 = nodes[0xB6]
    b6_s = (f"{b6[2]} (ступень {round(b6[2] / STEP)}/31; 0 — MUTE LINE IN или ползунок внизу)"
            if b6 and len(b6) >= 3 else "?")
    print(f"Усиления: 0xAB {fmt_gain(0xAB)}, 0xAC {fmt_gain(0xAC)}, 0xAE {fmt_gain(0xAE)}, "
          f"0xB0 {fmt_gain(0xB0)}, Line In 0xB6 {b6_s}")
    print(f"чтений: {ok} ok, {fail} неудач")
    return 0 if not fail else 2


def cmd_dump(a) -> int:
    with _acp() as s:
        s.verify()
        res = s.dump()
    text = json.dumps(res, ensure_ascii=False, indent=1)
    if a.output:
        try:
            _safe_write_text(Path(a.output), text)
        except OSError as e:
            print(f"✗ не удалось сохранить {a.output}: {e}", file=sys.stderr)
            return 1
        print(f"сохранено: {a.output}; чтений {res['counters']['ok']} ok, {res['counters']['fail']} неудач")
    else:
        print(text)
    return 0 if not res["counters"]["fail"] else 2


def cmd_listen(a) -> int:
    try:
        import evdev
        from evdev import ecodes
    except ImportError:
        sys.exit("✗ нужен python-evdev: sudo pacman -S python-evdev")
    event, hidraw = _find_input_devices()
    if event is None or hidraw is None:
        print("✗ не найдены устройства ввода SC3 (evdev/hidraw)", file=sys.stderr)
        return 1
    try:
        dev = evdev.InputDevice(str(event))  # без grab: KDE видит то же, что и мы
    except OSError as e:
        print(f"✗ не открыть {event}: {e}", file=sys.stderr)
        return 1
    try:
        hr = os.open(hidraw, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as e:
        dev.close()
        print(f"✗ не открыть {hidraw}: {e}", file=sys.stderr)
        return 1
    t0 = time.monotonic()

    def ts() -> str:
        return f"{time.monotonic() - t0:7.2f}s  {time.strftime('%H:%M:%S')}"

    def vol(target: str) -> str:
        try:
            return subprocess.run(["wpctl", "get-volume", target], capture_output=True, text=True,
                                  timeout=2, check=False).stdout.strip()
        except (OSError, subprocess.SubprocessError) as e:
            return f"? {e}"

    last = {t: vol(t) for t in ("@DEFAULT_AUDIO_SINK@", "@DEFAULT_AUDIO_SOURCE@")}
    print(ts(), f"слушаю {a.seconds:.0f} с: {dev.name}; громкость: {last}", flush=True)
    n_ev = n_hr = 0
    next_poll = 0.0
    try:
        while (now := time.monotonic() - t0) < a.seconds:
            r, _, _ = select.select([dev.fd, hr], [], [], 0.25)
            if dev.fd in r:
                for e in dev.read():
                    if e.type == ecodes.EV_SYN:
                        continue
                    n_ev += 1
                    if e.type == ecodes.EV_KEY:
                        state = {0: "отпущена", 1: "нажата", 2: "повтор"}.get(e.value, e.value)
                        print(ts(), "evdev", ecodes.KEY.get(e.code, e.code), state, flush=True)
                    elif e.type == ecodes.EV_MSC:
                        print(ts(), f"evdev MSC scan={e.value:#x}", flush=True)
            if hr in r:
                try:
                    data = os.read(hr, 64)
                except BlockingIOError:
                    data = b""
                if data:
                    n_hr += 1
                    print(ts(), "hidraw", data.hex(" "), f"(биты {data[0]:08b})", flush=True)
            if now >= next_poll:
                next_poll = now + 0.5
                for t, was in list(last.items()):
                    v = vol(t)
                    if v != was:
                        print(ts(), "PipeWire", t, was, "->", v, flush=True)
                        last[t] = v
    except KeyboardInterrupt:
        pass
    finally:
        os.close(hr)
        dev.close()
    print(ts(), f"конец: событий evdev {n_ev}, отчётов hidraw {n_hr}")
    return 0


def _clock(t: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t))


def cmd_live(a) -> int:
    from .app.view import duration_text
    from .obs import live_status
    live, since = live_status()
    if getattr(a, "json", False):
        dur = max(0.0, time.time() - since) if since is not None else None
        print(json.dumps({"live": live.value, "since": since, "duration_s": round(dur, 1) if dur is not None else None},
                         ensure_ascii=False))
        return 0
    text = {"off": "не идёт", "on": "идёт эфир или запись", "unknown": "неизвестно — OBS не отвечает"}[live.value]
    if since is not None:
        text += f", с {_clock(since)} ({duration_text(time.time() - since)})"
    print(f"эфир: {live.value.upper()} — {text}")
    return 0


def _jsonable(x):
    """dataclass/Enum → JSON: Enum — значением, остальное как есть."""
    import dataclasses
    import enum
    if dataclasses.is_dataclass(x):
        return {f.name: _jsonable(getattr(x, f.name)) for f in dataclasses.fields(x)}
    if isinstance(x, enum.Enum):
        return x.value
    return x


def cmd_state(a) -> int:
    """Один кадр AppState. При работающем `sc3d` (и без `--direct`) берёт снимок через IPC."""
    client = _try_daemon_client(getattr(a, "direct", False))
    if client is not None:
        try:
            snap = client.call("state.snapshot")
        finally:
            client.close()
        out = dict(snap.get("state") or {})
        out["pipewire"] = snap.get("pipewire")
        out["double_processing"] = bool(snap.get("double_processing", False))
        print(json.dumps(out, ensure_ascii=False, indent=1))
        link = ((out.get("sc3") or {}).get("link") or "")
        return 0 if link in ("connected", "disconnected", "no_access") else 2
    from . import pipewire as PW
    from .guard import AcpGuard, default_stamp
    from .hotplug import probe
    from .model import AppState, AudioState, Link, Sc3State
    from .obs import live_status
    from .reader import read_state

    live, since = live_status()
    guard = AcpGuard(stamp=default_stamp())
    link, node = probe()
    sc3, note = Sc3State(link=link), guard.check(live)
    if link is Link.DISCONNECTED:
        note = "SC3 не подключён"
    elif link is Link.NO_ACCESS:
        note = f"нет прав на {node} (правило udev, этап 2)"
    elif not note:
        try:
            with _open() as s:  # открытие — уже не обращение к ACP; первый кадр шлёт verify() в read_state
                sc3 = read_state(s, time.time())
        except P.ProtocolError as e:
            sc3, note = Sc3State(link=Link.ERROR), str(e)
        finally:
            guard.mark()
        if sc3.link is Link.FOREIGN:
            note = "сборка прошивки не V22 — ACP не трогаю"
        elif sc3.link is Link.ERROR and not note:
            note = "чтения ACP не прошли"
    nodes = PW.find_sc3()
    muted = PW.get_mute(nodes.source_id) if nodes and nodes.source_id else None
    app = AppState(sc3=sc3, audio=AudioState(present=nodes is not None, pw_muted=muted), live=live,
                   live_since=since, acp_note=note)
    out = _jsonable(app)
    out["pipewire"] = _jsonable(nodes)  # узлы SC3 (вне AppState: окну они нужны для mute и индикаторов)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if sc3.link in (Link.CONNECTED, Link.DISCONNECTED, Link.NO_ACCESS) else 2


def _state_from(path: str | None) -> dict[int, list[int]] | None:
    """Снимок узлов из дампа `sc3 dump` (без обращения к SC3) или None."""
    if path is None:
        return None
    from .write import state_from_dump
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError("корень JSON не объект")
        return state_from_dump(data)
    except (OSError, ValueError, TypeError, AttributeError) as e:
        raise P.ProtocolError(f"дамп {path}: {e}") from None


def _show_plan(plan, state_known: bool) -> None:
    for line in plan.lines():
        print("  " + line)
    if not plan.writes:
        print("  писать нечего: всё уже так")
        return
    if state_known:
        print("откат («как было»), в обратном порядке:")
        for w in reversed(plan.writes):
            print("  " + w.undo().describe())
    else:
        print("исходные значения неизвестны: снимок узлов снимается перед записью, по нему же уточнится порядок "
              "(--from дамп.json — посмотреть заранее)")
    n = len(plan.writes)
    print(f"кадров записи: {n} — не чаще одного за 0,5 с, после каждого чтение назад (≈ {n * 0.5:.0f} с)")


def _write(plan, what: str, undoes: str | None = None, *, allowed_tier: str = "dsp_safe",
           direct: bool = False, ipc_call: tuple[str, dict] | None = None, ipc_label_fn=None) -> int:
    """Отправка: при работающем `sc3d` и без `--direct` — через IPC; иначе эфир (OBS) → AcpGuard → открыть SC3 →
    write.apply (verify, типы узлов, снимок, по кадру раз в 0,5 с, чтение назад, откат при расхождении, журнал).
    Отказ — до открытия USB. Перед каждым кадром apply спрашивает OBS заново (`live_status`), а не верит ответу,
    полученному здесь."""
    if ipc_call is not None:
        client = _try_daemon_client(direct)
        if client is not None:
            try:
                return _ipc_run_write(client, ipc_call[0], ipc_call[1], what, label_fn=ipc_label_fn)
            finally:
                client.close()
    from . import write as W
    from .guard import AcpGuard, default_stamp
    from .obs import live_status
    live, _since = live_status()
    guard = AcpGuard(stamp=default_stamp())
    note = guard.check(live)
    if note:
        raise Refused(note)
    journal = W.Journal(W.default_journal(), what=what, undoes=undoes)
    try:
        try:
            s = _open()
        except BaseException:
            guard.mark()
            raise
        with s:
            res = W.apply(s, plan, live=lambda: live_status()[0], guard=guard, journal=journal,
                          allowed_tier=allowed_tier)
    except W.WriteRefused as e:
        for d in e.done:
            print(f"  записано до отказа: {d.write.describe()}")
        if e.done:
            print("вернуть после эфира: sc3 undo --write")
        raise Refused(str(e)) from None
    for d in res.done:
        print(f"✓ {d.write.describe()}" + ("" if d.ack else "   (без подтверждения; чтение назад сошлось)"))
    for w in res.skipped:
        print(f"• {w.param.key}: пропуск — сейчас {w.param.fmt(w.before)}, сеанс оставил {w.param.fmt(w.expect)}; "
              "не трогаю")
    if not res.done and not res.skipped:
        print("писать было нечего: всё уже так")
    if res.done:
        print(f"записано кадров: {len(res.done)}; журнал: {journal.path}" +
              (f" — НЕ ДОПИСАН ({journal.broken}): исходные значения — в строках выше" if journal.broken else ""))
        print("снова применить отменённое: sc3 undo --write" if undoes else "вернуть как было: sc3 undo --write",
              end="; полный сброс — выдернуть USB (вне эфира)\n")
    return 0


_EQ_COLLAPSE_PREFIXES = ("eq", "mon_eq", "rec_eq", "music_eq1", "music_eq2")


def _parse_config_value(default_val: object, raw: str) -> object:
    if isinstance(default_val, bool):
        low = raw.strip().lower()
        if low in ("true", "1", "yes", "on", "вкл", "да"):
            return True
        if low in ("false", "0", "no", "off", "выкл", "нет"):
            return False
        raise ValueError(f"ожидалось булево значение (true/false/on/off/1/0), получено: {raw!r}")
    if isinstance(default_val, int):
        try:
            return int(raw.strip())
        except ValueError:
            raise ValueError(f"ожидалось целое число, получено: {raw!r}") from None
    return raw


def _config_dict_read(direct: bool, socket: str | None) -> dict:
    from . import config as C
    from . import ipc
    if not direct:
        sock = Path(socket) if socket is not None else ipc.default_socket_path()
        try:
            with ipc.IpcClient(sock, timeout=1.5) as client:
                client.ping(timeout=0.5)
                res = client.call("config.get")
            if isinstance(res, dict):
                return res
        except (ipc.IpcUnavailable, ipc.IpcError, OSError, TimeoutError):
            pass
    return C.to_dict(C.load_config())


def _config_patch_write(patch: dict, direct: bool, socket: str | None) -> dict:
    from . import config as C
    from . import ipc
    if not direct:
        sock = Path(socket) if socket is not None else ipc.default_socket_path()
        try:
            with ipc.IpcClient(sock, timeout=1.5) as client:
                client.ping(timeout=0.5)
                res = client.call("config.update", {"patch": patch})
            if isinstance(res, dict):
                return res
        except ipc.IpcError as exc:
            raise ValueError(exc.message) from None
        except (ipc.IpcUnavailable, OSError, TimeoutError):
            pass
    new_cfg = C.update_config(C.load_config(), patch)
    C.save_config(new_cfg)
    return C.to_dict(new_cfg)


def _fmt_cfg_scalar(val: object) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    return str(val)


def cmd_config(a) -> int:
    from . import config as C
    act = a.config_action
    if act == "path":
        print(C.default_config_path())
        return 0
    defaults = C.to_dict(C.Config())
    if act == "get":
        data = _config_dict_read(a.direct, a.socket)
        key = a.key
        if key is None:
            if a.json:
                print(json.dumps(data, ensure_ascii=False, indent=1))
                return 0
            for sec, body in data.items():
                if isinstance(body, dict):
                    for k, v in body.items():
                        print(f"{sec}.{k} = {_fmt_cfg_scalar(v)}")
                else:
                    print(f"{sec} = {_fmt_cfg_scalar(body)}")
            return 0
        if "." in key:
            parts = key.split(".")
            if len(parts) != 2 or parts[0] not in data or not isinstance(data[parts[0]], dict) or parts[1] not in data[parts[0]]:
                print(f"✗ неизвестный ключ конфигурации: {key}", file=sys.stderr)
                return 1
            val = data[parts[0]][parts[1]]
            print(json.dumps(val, ensure_ascii=False) if a.json else _fmt_cfg_scalar(val))
            return 0
        if key not in data:
            print(f"✗ неизвестная секция/ключ конфигурации: {key}", file=sys.stderr)
            return 1
        val = data[key]
        if a.json:
            print(json.dumps(val, ensure_ascii=False, indent=1))
        elif isinstance(val, dict):
            for k, v in val.items():
                print(f"{key}.{k} = {_fmt_cfg_scalar(v)}")
        else:
            print(_fmt_cfg_scalar(val))
        return 0
    if act == "set":
        key = a.key
        if "." not in key:
            print(f"✗ нужен точечный ключ вида секция.поле (например safety.write_tier), получено: {key}", file=sys.stderr)
            return 1
        sec, field = key.split(".", 1)
        if sec not in defaults or not isinstance(defaults[sec], dict) or field not in defaults[sec]:
            print(f"✗ неизвестный ключ конфигурации: {key}", file=sys.stderr)
            return 1
        try:
            parsed = _parse_config_value(defaults[sec][field], a.value)
            res = _config_patch_write({key: parsed}, a.direct, a.socket)
        except (OSError, ValueError, TypeError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        print(f"{key} = {_fmt_cfg_scalar(res[sec][field])}")
        return 0
    # reset
    key = a.key
    if key is None:
        patch = {sec: dict(body) for sec, body in defaults.items() if isinstance(body, dict)}
    elif "." in key:
        sec, field = key.split(".", 1)
        if sec not in defaults or not isinstance(defaults[sec], dict) or field not in defaults[sec]:
            print(f"✗ неизвестный ключ конфигурации: {key}", file=sys.stderr)
            return 1
        patch = {key: defaults[sec][field]}
    else:
        if key not in defaults or not isinstance(defaults[key], dict):
            print(f"✗ неизвестная секция конфигурации: {key}", file=sys.stderr)
            return 1
        patch = {key: dict(defaults[key])}
    try:
        res = _config_patch_write(patch, a.direct, a.socket)
    except (OSError, ValueError, TypeError) as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    if key is None:
        print("✓ конфигурация сброшена к значениям по умолчанию")
    elif "." in key:
        sec, field = key.split(".", 1)
        print(f"✓ сброшено: {key} = {_fmt_cfg_scalar(res[sec][field])}")
    else:
        print(f"✓ секция сброшена: {key}")
    return 0


def cmd_params(a) -> int:
    from .write import PARAMS, GroupParam, human
    tier_filter = getattr(a, "tier", None)
    as_json = bool(getattr(a, "json", False))
    rows = []
    for p in PARAMS:
        if tier_filter == "dsp_safe" and p.tier != "dsp_safe":
            continue
        parts = p.key.split(".")
        if not as_json and parts[0] in _EQ_COLLAPSE_PREFIXES and len(parts) >= 3 and parts[1].isdigit() and parts[1] != "1":
            continue
        rows.append(p)
    if as_json:
        out = [
            {
                "key": p.key,
                "addr": f"{p.addr:#04x}",
                "idx": p.idx,
                "tier": p.tier,
                "unit": p.unit,
                "lo": p.lo,
                "hi": p.hi,
                "lo_human": human(p.unit, p.lo),
                "hi_human": human(p.unit, p.hi),
                "group": isinstance(p, GroupParam),
                "text": p.text,
            }
            for p in rows
        ]
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    for p in rows:
        lo, hi = human(p.unit, p.lo), human(p.unit, p.hi)
        tier_tag = "safe" if p.tier == "dsp_safe" else "full"
        print(f"{p.key:<22} {p.addr:#04x}[{p.idx:>2}] {tier_tag:<4}  {lo} … {hi:<14} {p.text}")
    print("*.N.* (eq, mon_eq, rec_eq, music_eq1, music_eq2) — фильтры N = 1…10 (показан первый). "
          "Включённый фильтр — всегда с частотой 20…20000 Гц и Q 0,3…8")
    return 0


def _parse_group_value(raw: str) -> tuple[int | float, ...]:
    """Разбирает групповое значение DRC: CSV (`-24,-22,-20` / `0.7,0.8`) или JSON-массив (`[-24,-22,-20]`)."""
    import math
    import re

    from . import write as W

    text = raw.strip()
    if not text:
        raise W.WriteError("ожидался список чисел (через запятую или JSON-массив)")
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise W.WriteError(f"некорректный JSON-массив {raw!r}: {exc}") from None
        if not isinstance(parsed, list) or not parsed:
            raise W.WriteError(f"ожидался непустой JSON-массив чисел, получено: {raw!r}")
        out: list[int | float] = []
        for elem in parsed:
            if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                raise W.WriteError(f"элемент массива должен быть числом, получено: {elem!r}")
            if isinstance(elem, float) and not math.isfinite(elem):
                raise W.WriteError(f"элемент массива должен быть конечным числом, получено: {elem!r}")
            out.append(elem)
        return tuple(out)
    parts = [part.strip() for part in text.split(",")]
    out = []
    for part in parts:
        if not part:
            raise W.WriteError(f"пустой элемент в списке чисел: {raw!r}")
        if re.fullmatch(r"[+-]?\d+", part):
            out.append(int(part))
            continue
        try:
            val = float(part)
        except ValueError:
            raise W.WriteError(f"ожидалось число, получено: {part!r}") from None
        if not math.isfinite(val):
            raise W.WriteError(f"ожидалось конечное число, получено: {part!r}")
        out.append(val)
    return tuple(out)


def cmd_set(a) -> int:
    from . import write as W
    state = _state_from(a.source)
    p = W.BY_KEY.get(a.key)
    value: object = _parse_group_value(a.value) if isinstance(p, W.GroupParam) else a.value
    preview_tier = a.tier or "dsp_full"
    plan = W.plan_write([(a.key, value)], state, allowed_tier=preview_tier)
    ipc_val = list(value) if isinstance(value, tuple) else value
    if a.write:
        write_tier = _cli_tier(a)
        write_plan = W.plan_write([(a.key, value)], state, allowed_tier=write_tier)
        return _write(
            write_plan,
            f"set {a.key} {a.value}",
            allowed_tier=write_tier,
            direct=a.direct,
            ipc_call=("params.patch", {"items": {a.key: ipc_val}}),
        )
    hint = " (отправить: --write --tier dsp_full)" if p is not None and p.tier == "dsp_full" else " (отправить: --write)"
    print(f"сухой прогон — к SC3 не обращаюсь{hint}")
    _show_plan(plan, state is not None)
    return 0


def _capture_nodes_for_save(*, kind: str, source: str | None, direct: bool) -> tuple[dict[int, list[int]] | None, object | None]:
    """Возвращает `(nodes, None)` для локального сохранения или `(None, daemon_client)` для сохранения через `sc3d`."""
    from . import profiles as PR
    from . import reader as R
    if source is not None:
        return _state_from(source) or {}, None
    client = _try_daemon_client(direct)
    if client is not None:
        return None, client
    if kind == "voice":
        addrs = list(range(PR.VOICE_NODE_MIN, PR.VOICE_NODE_MAX + 1))
    else:
        from . import write as W
        addrs = sorted({p.addr for p in W.PARAMS if p.tier == "dsp_safe"})
    with _acp() as s:
        s.verify()
        nodes = R.read_nodes(s, addrs)
    return nodes, None


def cmd_profile(a) -> int:
    import dataclasses

    from . import factory as F
    from . import ipc
    from . import profiles as PR
    from .write import plan_write
    tier = _cli_tier(a)
    if a.action == "list":
        fp = F.factory_profile(F.load_baseline(), tier=tier)
        for p in PR.list_profiles(factory_profile=fp):
            tag = "встроенный" if p.builtin else "пользовательский"
            draft = " (черновик)" if p.draft else ""
            print(f"  {p.name:<18} {p.tier:<10} [{tag}] {p.title}{draft}")
        for fname, reason in PR.list_profile_errors().items():
            print(f"  ✗ {fname}: {reason}", file=sys.stderr)
        return 0
    if a.action == "save":
        nodes, client = _capture_nodes_for_save(kind="profile", source=a.source, direct=a.direct)
        if client is not None:
            try:
                res = client.call("profile.save", {"name": a.name, "title": a.target, "kind": "profile", "tier": tier})
            except ipc.IpcError as exc:
                print(f"✗ {exc.message}", file=sys.stderr)
                return 1
            finally:
                client.close()
            print(f"✓ профиль сохранён: {res.get('name')} — {res.get('title')} ({res.get('path')})")
            return 0
        try:
            prof = PR.snapshot_to_profile(a.name, a.target, nodes or {}, kind="profile", tier=tier)
            if not prof.items:
                print("✗ нет прочитанных узлов SC3 для сохранения профиля", file=sys.stderr)
                return 1
            path = PR.save_profile(prof, kind="profile", validate=True)
        except (OSError, ValueError, TypeError) as exc:
            print(f"✗ не удалось сохранить профиль: {exc}", file=sys.stderr)
            return 1
        print(f"✓ профиль сохранён: {prof.name} — {prof.title} ({path})")
        return 0
    if a.action == "delete":
        client = _try_daemon_client(a.direct)
        if client is not None:
            try:
                client.call("profile.delete", {"name": a.name, "kind": "profile"})
            except ipc.IpcError as exc:
                print(f"✗ {exc.message}", file=sys.stderr)
                return 1
            finally:
                client.close()
            print(f"✓ профиль удалён: {a.name}")
            return 0
        try:
            PR.delete_profile(a.name, kind="profile")
        except FileNotFoundError:
            print(f"✗ профиль не найден: {a.name}", file=sys.stderr)
            return 1
        except (OSError, ValueError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        print(f"✓ профиль удалён: {a.name}")
        return 0
    if a.action == "duplicate":
        client = _try_daemon_client(a.direct)
        if client is not None:
            try:
                params: dict = {"src": a.name, "name": a.target, "kind": "profile"}
                if a.title:
                    params["title"] = a.title
                res = client.call("profile.duplicate", params)
            except ipc.IpcError as exc:
                print(f"✗ {exc.message}", file=sys.stderr)
                return 1
            finally:
                client.close()
            print(f"✓ профиль скопирован: {res.get('name')} — {res.get('title')}")
            return 0
        try:
            fp = F.factory_profile(F.load_baseline(), tier=tier)
            prof = PR.duplicate_profile(a.name, a.target, a.title or None, kind="profile", factory_profile=fp)
        except (FileNotFoundError, OSError, ValueError, TypeError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        print(f"✓ профиль скопирован: {prof.name} — {prof.title}")
        return 0
    if a.action == "rename":
        client = _try_daemon_client(a.direct)
        if client is not None:
            try:
                params = {"name": a.name, "new_name": a.target, "kind": "profile"}
                if a.title:
                    params["title"] = a.title
                res = client.call("profile.rename", params)
            except ipc.IpcError as exc:
                print(f"✗ {exc.message}", file=sys.stderr)
                return 1
            finally:
                client.close()
            print(f"✓ профиль переименован: {a.name} → {res.get('name')} — {res.get('title')}")
            return 0
        try:
            prof = PR.rename_profile(a.name, a.target, new_title=a.title or None, kind="profile")
        except (FileNotFoundError, OSError, ValueError, TypeError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        print(f"✓ профиль переименован: {a.name} → {prof.name} — {prof.title}")
        return 0
    if a.action == "import":
        from . import config as C
        src_path = Path(a.name)
        try:
            raw_text = C._read_regular_text(src_path, max_bytes=PR.MAX_PROFILE_BYTES)
            prof = PR.profile_from_toml(raw_text, slug_hint=a.slug or src_path.stem, validate=True)
            if a.slug:
                prof = dataclasses.replace(prof, name=PR.validate_slug(a.slug))
            out_path = PR.save_profile(prof, kind="profile", validate=True)
        except (OSError, ValueError, TypeError) as exc:
            print(f"✗ не удалось импортировать профиль {src_path}: {exc}", file=sys.stderr)
            return 1
        print(f"✓ профиль импортирован: {prof.name} — {prof.title} ({out_path})")
        return 0
    try:
        prof = _load_cli_profile(a.name, tier=tier)
    except (FileNotFoundError, OSError, ValueError, TypeError) as exc:
        print(f"✗ профиля «{a.name}» нет или он повреждён: {exc}", file=sys.stderr)
        return 1
    if a.action == "export":
        try:
            text = PR.profile_to_toml(prof, validate=True)
        except (ValueError, TypeError) as exc:
            print(f"✗ не удалось экспортировать профиль: {exc}", file=sys.stderr)
            return 1
        if a.output:
            try:
                _safe_write_text(Path(a.output), text)
            except OSError as exc:
                print(f"✗ не удалось сохранить {a.output}: {exc}", file=sys.stderr)
                return 1
            print(f"✓ профиль экспортирован: {a.output}")
        else:
            print(text, end="")
        return 0
    if a.action == "show":
        print(f"{prof.title} ({prof.name}){' — черновик' if prof.draft else ''}:")
        for line in PR.lines(prof):
            print("  " + line)
        for n in prof.notes:
            print("• " + n)
        return 0
    state = _state_from(a.source)
    if a.action == "diff":
        if state is None:
            client = _try_daemon_client(a.direct)
            if client is not None:
                try:
                    snap = client.call("state.snapshot")
                finally:
                    client.close()
                raw_nodes = ((snap.get("state") or {}).get("sc3") or {}).get("nodes") or {}
                state = {int(k, 16) if isinstance(k, str) and k.startswith("0x") else int(k): list(v)
                         for k, v in raw_nodes.items()}
            else:  # только чтение: те же эфир и AcpGuard, что у status
                from .write import snapshot, target
                with _acp() as s:
                    s.verify()
                    state = snapshot(s, {target(k, v).param.addr for k, v in prof.items})
        rows = PR.diff(prof, state)
        for r in rows:
            print(f"  {'=' if r.same else '≠'} {r.key:<14} сейчас {r.now:<14} в профиле {r.target}")
        print(f"отличается: {sum(not r.same for r in rows)} из {len(rows)}")
        return 0
    plan = plan_write(prof.items, state, allowed_tier=tier)
    if a.write:
        return _write(
            plan,
            f"profile {prof.name}",
            allowed_tier=tier,
            direct=a.direct,
            ipc_call=("profile.apply", {"name": prof.name}),
        )
    print(f"сухой прогон профиля «{prof.title}» — к SC3 не обращаюсь (отправить: --write)")
    _show_plan(plan, state is not None)
    return 0


def cmd_undo(a) -> int:
    from . import write as W
    if getattr(a, "list", False):
        limit = max(1, min(100, int(getattr(a, "limit", 20))))
        as_json = bool(getattr(a, "json", False))
        jpath = W.default_journal()
        client = _try_daemon_client(getattr(a, "direct", False))
        if client is not None:
            from . import ipc
            try:
                res = client.call("write.history", {"limit": limit})
            except ipc.IpcError as exc:
                print(f"✗ {exc.message}", file=sys.stderr)
                return 1
            finally:
                client.close()
            raw_sessions = res.get("sessions") if isinstance(res, dict) else []
            sessions = raw_sessions if isinstance(raw_sessions, list) else []
        else:
            sessions = W.list_sessions(jpath, limit=limit)
        if as_json:
            print(json.dumps(sessions, ensure_ascii=False, indent=1))
            return 0
        if not sessions:
            print(f"журнал пуст: {jpath}")
            return 0
        for info in sessions:
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(info.get("time") or 0.0)))
            status = "ok" if info.get("ended") else "не завершён"
            undoes = info.get("undoes")
            undo_s = f" (отменяет {undoes})" if undoes else ""
            rollbacks = int(info.get("rollbacks") or 0)
            rb_s = f", откатов {rollbacks}" if rollbacks else ""
            print(
                f"  {info.get('session', '?')}  {ts}  {info.get('what', '?')}{undo_s}"
                f" — кадров {info.get('writes', 0)}{rb_s} [{status}]"
            )
        return 0
    prepared = W.prepare_undo()
    if prepared is None:
        print("возвращать нечего: журнал пуст или последний сеанс ничего не изменил")
        return 0
    session, writes = prepared
    rows = W.last_session(W.default_journal())
    what = rows[0].get("what") if rows else None
    if a.write:
        write_tier = _cli_tier(a)
        write_plan = W.plan_write(writes, allowed_tier=write_tier)
        return _write(write_plan, f"undo {session}", undoes=session, allowed_tier=write_tier, direct=a.direct,
                      ipc_call=("write.undo", {}))
    preview_tier = a.tier or "dsp_full"
    plan = W.plan_write(writes, allowed_tier=preview_tier)
    print(f"сухой прогон отката сеанса {session} ({what or '?'}) — к SC3 не обращаюсь "
          "(отправить: --write)")
    for w in plan.writes:
        print(f"  {w.param.key:<14} → {w.param.fmt(w.value)} (если сейчас {w.param.fmt(w.expect)})   {w.hex()}")
    return 0


def cmd_daemon(a) -> int:
    from . import ipc
    if a.daemon_action == "run":
        from . import daemon as D
        argv: list[str] = []
        if a.socket is not None:
            argv += ["--socket", str(a.socket)]
        if a.config is not None:
            argv += ["--config", str(a.config)]
        if a.fake is not None:
            argv += ["--fake", a.fake]
        return D.main(argv)
    sock = Path(a.socket) if a.socket is not None else ipc.default_socket_path()
    try:
        with ipc.IpcClient(sock, timeout=1.5) as client:
            if a.daemon_action == "refresh":
                res = client.call("device.refresh")
                print(json.dumps(res, ensure_ascii=False) if a.json else
                      f"✓ обновление запрошено (сброс блокировки: {'да' if res.get('circuit_reset') else 'нет'})")
                return 0
            if a.daemon_action == "cancel":
                params = {"job_id": a.target} if a.target else {}
                res = client.call("write.cancel", params)
                print(json.dumps(res, ensure_ascii=False) if a.json else
                      (f"✓ отмена запрошена: {res.get('job_id')}" if res.get("cancelled") else "• активной записи нет"))
                return 0
            if a.daemon_action == "section":
                res = client.call("device.read_section", {"section": a.target})
                print(json.dumps(res, ensure_ascii=False) if a.json else
                      f"✓ секция {res.get('section')}: {'поставлена в очередь' if res.get('queued') else 'не поставлена'}")
                return 0
            hello = client.ping()
            snap = client.call("state.snapshot")
    except ipc.IpcError as exc:
        print(f"✗ {exc.message}", file=sys.stderr)
        return 1
    except (ipc.IpcUnavailable, OSError, TimeoutError) as exc:
        print(f"sc3d не запущен ({sock}): {exc}")
        return 1
    st = snap.get("state") or {}
    sc3 = st.get("sc3") or {}
    if a.json:
        print(json.dumps({"socket": str(sock), "hello": hello, "snapshot": snap}, ensure_ascii=False, indent=1))
        return 0
    print(f"sc3d работает: {sock}; протокол {hello.get('protocol_version')}, epoch {hello.get('epoch')}, "
          f"seq {hello.get('seq')}, связь {sc3.get('link')}, эфир {str(st.get('live', '?')).upper()}")
    return 0


def cmd_factory(a) -> int:
    from . import factory as F
    from . import ipc
    from . import reader as R
    if a.factory_action == "status":
        path = Path(a.output) if a.output else F.default_baseline_path()
        data = F.load_baseline(path)
        if a.json:
            payload = {
                "path": str(path),
                "exists": data is not None,
                "node_count": len((data or {}).get("nodes") or {}),
                "firmware": (data or {}).get("firmware"),
                "source": (data or {}).get("source"),
            }
            print(json.dumps(payload, ensure_ascii=False, indent=1))
            return 0 if data is not None else 1
        if data is None:
            print(f"• заводской снимок не найден: {path}")
            return 1
        nodes_d = data.get("nodes") or {}
        print(f"✓ заводской снимок: {path}")
        print(f"  узлов: {len(nodes_d)}, прошивка: {data.get('firmware') or '?'}, "
              f"источник: {data.get('source') or '?'}")
        return 0
    out_path = Path(a.output) if a.output else None
    if a.factory_action == "import":
        try:
            saved = F.import_clean_dump(Path(a.dump), out_path=out_path)
        except (OSError, ValueError, TypeError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        print(f"✓ заводской снимок сохранён: {saved}")
        return 0
    if out_path is None and not getattr(a, "direct", False):
        sock = Path(a.socket) if getattr(a, "socket", None) is not None else ipc.default_socket_path()
        client = _try_daemon_client(False) if a.socket is None else None
        if a.socket is not None:
            try:
                client = ipc.IpcClient(sock, timeout=1.5)
                client.ping(timeout=0.5)
            except (ipc.IpcUnavailable, ipc.IpcError, OSError, TimeoutError):
                if client is not None:
                    client.close()
                client = None
        if client is not None:
            try:
                res = client.call("factory.capture", {"source": "cli_daemon_capture"})
            except ipc.IpcError as exc:
                hint = " (попробуйте --direct или откройте окно OpenSC3)" if exc.code == ipc.ERR_SC3_UNAVAILABLE else ""
                print(f"✗ {exc.message}{hint}", file=sys.stderr)
                return 1
            finally:
                client.close()
            print(f"✓ заводской снимок сохранён через sc3d ({res.get('node_count')} узлов): {res.get('path')}")
            if res.get("partial"):
                print(
                    "⚠ снимок неполный (у sc3d прочитаны не все узлы): "
                    "для полного эталона из 44 узлов выполните `sc3 factory capture --direct`"
                )
            return 0
    addrs = [addr for addr in range(P.NODE_MIN, P.NODE_MAX + 1) if addr not in P.NEVER and addr not in P.WRITE_NEVER]
    with _acp() as s:
        s.verify()
        nodes = R.read_nodes(s, addrs)
    if not nodes:
        print("✗ не удалось прочитать ни одного узла SC3", file=sys.stderr)
        return 1
    saved = F.save_baseline(nodes, firmware=P.V22_VERSION.hex(), source="cli_capture", path=out_path)
    print(f"✓ заводской снимок сохранён ({len(nodes)} узлов): {saved}")
    return 0


ELECTRIC_ALIASES: dict[str, str] = {
    "ab": "a", "g#": "a", "a♭": "a", "g♯": "a",
    "a": "A",
    "bb": "b", "a#": "b", "b♭": "b", "a♯": "b",
    "b": "B",
    "c": "C",
    "db": "d", "c#": "d", "d♭": "d", "c♯": "d",
    "d": "D",
    "eb": "e", "d#": "e", "e♭": "e", "d♯": "e",
    "e": "E",
    "f": "F",
    "gb": "g", "f#": "g", "g♭": "g", "f♯": "g",
    "g": "G",
    "x": "X", "chrom": "X", "chromatic": "X", "хром": "X",
}


def resolve_electric_key(raw: str) -> str | None:
    """Преобразует дружественное имя ноты (`Ab`, `C#`, `X`, `a`..`G`) в код прошивки; `off` → `None`."""
    text = raw.strip()
    if text.lower() in ("off", "выкл", "none", "0"):
        return None
    if len(text) == 1 and text in "aAbBCdDeEFgGX":
        return text
    alias = ELECTRIC_ALIASES.get(text.lower())
    if alias is not None:
        return alias
    raise ValueError(f"неизвестная тональность ELECTRIC: {raw!r} (допустимо: off, aAbBCdDeEFgGX, Ab/C#/Eb/…, chromatic)")


def format_waybar(snap: dict) -> dict:
    """Формирует JSON-объект для Waybar custom-модуля из снимка или события `sc3d`."""
    st = snap.get("state") if isinstance(snap.get("state"), dict) else snap
    sc3 = st.get("sc3") or {}
    audio = st.get("audio") or {}
    mic = sc3.get("mic") or {}
    link = str(sc3.get("link") or "disconnected")
    live = str(st.get("live") or "unknown")
    profile = str(snap.get("profile_label") or st.get("profile") or "")
    voice = str(sc3.get("voice") or "")
    ekey = str(sc3.get("electric_key") or "")
    hw_muted = mic.get("muted") is True
    pw_muted = audio.get("pw_muted") is True
    classes: list[str] = [link]

    if link != "connected":
        text = "SC3 —"
        alt = "disconnected"
    elif hw_muted:
        text = "SC3 MUTE HW"
        alt = "muted-hw"
        classes.append("muted")
        classes.append("muted-hw")
    elif pw_muted:
        text = "SC3 MUTE"
        alt = "muted-pw"
        classes.append("muted")
        classes.append("muted-pw")
    else:
        text = f"SC3 {profile}" if profile else "SC3 ON"
        alt = "connected"
        classes.append("active")

    if live == "on":
        text += " ●"
        classes.append("onair")
    elif live == "unknown":
        classes.append("live-unknown")

    tips = [f"SC3: {link}", f"Эфир: {live.upper()}"]
    if profile:
        tips.append(f"Профиль: {profile}")
    if voice:
        tips.append(f"Голос: {voice}")
    if ekey:
        tips.append(f"ELECTRIC: {ekey}")
    dsp = snap.get("dsp_metrics") or {}
    if isinstance(dsp, dict) and dsp.get("cpuPct") is not None:
        tips.append(f"DSP: CPU {dsp['cpuPct']}%" + (f", RAM {dsp['ramPct']}%" if dsp.get("ramPct") is not None else ""))
    if hw_muted:
        tips.append("Микрофон заглушён на корпусе")
    elif pw_muted:
        tips.append("Микрофон заглушён в PipeWire")

    return {"text": text, "tooltip": "\n".join(tips), "class": classes, "alt": alt}


def cmd_watch(a) -> int:
    from . import ipc
    sock = Path(a.socket) if a.socket is not None else ipc.default_socket_path()
    raw_topics = [t.strip() for t in str(a.topics).split(",") if t.strip()]
    if not raw_topics:
        raw_topics = ["state"]
    for t in raw_topics:
        if t not in ipc.ALL_TOPICS:
            print(f"✗ неизвестная тема подписки: {t!r} (допустимо: {', '.join(ipc.ALL_TOPICS)})", file=sys.stderr)
            return 1
    try:
        with ipc.IpcClient(sock, timeout=1.5) as client:
            snap = client.call("state.snapshot")
    except (ipc.IpcUnavailable, ipc.IpcError, OSError, TimeoutError) as exc:
        print(f"✗ sc3d не запущен ({sock}): {exc}", file=sys.stderr)
        return 1

    def _emit_snap(payload: dict) -> None:
        if a.format == "waybar":
            print(json.dumps(format_waybar(payload), ensure_ascii=False), flush=True)
        else:
            print(json.dumps({"event": "snapshot", "data": payload}, ensure_ascii=False), flush=True)

    _emit_snap(snap if isinstance(snap, dict) else {})
    if a.once:
        return 0
    try:
        with ipc.EventStream(sock, topics=raw_topics, timeout=1.0) as stream:
            while True:
                ev = stream.next(timeout=1.0)
                if ev is None:
                    continue
                if a.format == "waybar":
                    if ev.get("event") == "state" and isinstance(ev.get("data"), dict):
                        print(json.dumps(format_waybar(ev["data"]), ensure_ascii=False), flush=True)
                else:
                    print(json.dumps(ev, ensure_ascii=False), flush=True)
    except KeyboardInterrupt:
        return 0
    except (ipc.IpcUnavailable, ipc.IpcError, OSError, TimeoutError) as exc:
        print(f"✗ поток sc3d прерван: {exc}", file=sys.stderr)
        return 1


def cmd_ab(a) -> int:
    from . import config as C
    from .write import plan_write
    tier = _cli_tier(a)
    cfg = C.load_config()
    slot_a = cfg.profiles.active or "podcast"
    slot_b = cfg.profiles.ab_slot_b or "factory"
    try:
        target = _load_cli_profile(slot_b, tier=tier)
    except (FileNotFoundError, OSError, ValueError, TypeError):
        target = _load_cli_profile("clean", tier=tier)
    plan = plan_write(target.items, allowed_tier=tier)
    if a.write:
        def _ab_label(res: dict) -> str:
            prof_name = res.get("profile") or target.name
            slot = res.get("slot")
            slot_s = f" (слот {str(slot).upper()})" if slot else ""
            return f"ab {prof_name}{slot_s}"

        return _write(
            plan,
            f"ab {target.name}",
            allowed_tier=tier,
            direct=a.direct,
            ipc_call=("profile.ab_toggle", {}),
            ipc_label_fn=_ab_label,
        )
    print(f"A/B: слот A «{slot_a}» ↔ слот B «{slot_b}» (цель прямого прогона: {target.name})")
    print("сухой прогон — к SC3 не обращаюсь (переключить: --write)")
    _show_plan(plan, False)
    return 0


def cmd_voice(a) -> int:
    import dataclasses

    from . import ipc
    from . import profiles as PR
    from .write import WriteError, plan_write
    if a.voice_action == "list":
        for p in PR.list_voice_presets():
            tag = "встроенный" if p.builtin else "пользовательский"
            desc = f" — {p.description}" if p.description else ""
            print(f"  {p.name:<14} {p.tier:<10} [{tag}] {p.title}{desc}")
        return 0
    if a.voice_action == "save":
        voice_tier = a.tier or "dsp_full"
        nodes, client = _capture_nodes_for_save(kind="voice", source=a.source, direct=a.direct)
        if client is not None:
            try:
                res = client.call("profile.save", {"name": a.name, "title": a.target, "kind": "voice", "tier": voice_tier})
            except ipc.IpcError as exc:
                print(f"✗ {exc.message}", file=sys.stderr)
                return 1
            finally:
                client.close()
            print(f"✓ голос сохранён: {res.get('name')} — {res.get('title')} ({res.get('path')})")
            return 0
        try:
            prof = PR.snapshot_to_profile(a.name, a.target, nodes or {}, kind="voice", tier=voice_tier)
            if not prof.items:
                print("✗ нет прочитанных голосовых узлов SC3 для сохранения", file=sys.stderr)
                return 1
            path = PR.save_profile(prof, kind="voice", validate=True)
        except (OSError, ValueError, TypeError) as exc:
            print(f"✗ не удалось сохранить голос: {exc}", file=sys.stderr)
            return 1
        print(f"✓ голос сохранён: {prof.name} — {prof.title} ({path})")
        return 0
    if a.voice_action == "delete":
        client = _try_daemon_client(a.direct)
        if client is not None:
            try:
                client.call("profile.delete", {"name": a.name, "kind": "voice"})
            except ipc.IpcError as exc:
                print(f"✗ {exc.message}", file=sys.stderr)
                return 1
            finally:
                client.close()
            print(f"✓ голос удалён: {a.name}")
            return 0
        try:
            PR.delete_profile(a.name, kind="voice")
        except FileNotFoundError:
            print(f"✗ голос не найден: {a.name}", file=sys.stderr)
            return 1
        except (OSError, ValueError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        print(f"✓ голос удалён: {a.name}")
        return 0
    if a.voice_action == "duplicate":
        client = _try_daemon_client(a.direct)
        if client is not None:
            try:
                params: dict = {"src": a.name, "name": a.target, "kind": "voice"}
                if a.title:
                    params["title"] = a.title
                res = client.call("profile.duplicate", params)
            except ipc.IpcError as exc:
                print(f"✗ {exc.message}", file=sys.stderr)
                return 1
            finally:
                client.close()
            print(f"✓ голос скопирован: {res.get('name')} — {res.get('title')}")
            return 0
        try:
            prof = PR.duplicate_profile(a.name, a.target, a.title or None, kind="voice")
        except (FileNotFoundError, OSError, ValueError, TypeError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        print(f"✓ голос скопирован: {prof.name} — {prof.title}")
        return 0
    if a.voice_action == "rename":
        client = _try_daemon_client(a.direct)
        if client is not None:
            try:
                params = {"name": a.name, "new_name": a.target, "kind": "voice"}
                if a.title:
                    params["title"] = a.title
                res = client.call("profile.rename", params)
            except ipc.IpcError as exc:
                print(f"✗ {exc.message}", file=sys.stderr)
                return 1
            finally:
                client.close()
            print(f"✓ голос переименован: {a.name} → {res.get('name')} — {res.get('title')}")
            return 0
        try:
            prof = PR.rename_profile(a.name, a.target, new_title=a.title or None, kind="voice")
        except (FileNotFoundError, OSError, ValueError, TypeError) as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        print(f"✓ голос переименован: {a.name} → {prof.name} — {prof.title}")
        return 0
    if a.voice_action == "import":
        from . import config as C
        src_path = Path(a.name)
        try:
            raw_text = C._read_regular_text(src_path, max_bytes=PR.MAX_PROFILE_BYTES)
            prof = PR.profile_from_toml(raw_text, slug_hint=a.slug or src_path.stem, validate=True)
            if a.slug:
                prof = dataclasses.replace(prof, name=PR.validate_slug(a.slug, allow_reserved=False, kind="voice"))
            out_path = PR.save_profile(prof, kind="voice", validate=True)
        except (OSError, ValueError, TypeError) as exc:
            print(f"✗ не удалось импортировать голос {src_path}: {exc}", file=sys.stderr)
            return 1
        print(f"✓ голос импортирован: {prof.name} — {prof.title} ({out_path})")
        return 0
    try:
        prof = PR.load_voice_preset(a.name)
    except (FileNotFoundError, OSError, ValueError, TypeError) as exc:
        print(f"✗ пресета голоса «{a.name}» нет или он повреждён: {exc}", file=sys.stderr)
        return 1
    if a.voice_action == "export":
        try:
            text = PR.profile_to_toml(prof, validate=True)
        except (ValueError, TypeError) as exc:
            print(f"✗ не удалось экспортировать голос: {exc}", file=sys.stderr)
            return 1
        if a.output:
            try:
                _safe_write_text(Path(a.output), text)
            except OSError as exc:
                print(f"✗ не удалось сохранить {a.output}: {exc}", file=sys.stderr)
                return 1
            print(f"✓ голос экспортирован: {a.output}")
        else:
            print(text, end="")
        return 0
    if a.voice_action == "show":
        print(f"{prof.title} ({prof.name}):")
        for line in PR.lines(prof):
            print("  " + line)
        if prof.description:
            print("• " + prof.description)
        return 0
    preview_tier = a.tier or "dsp_full"
    try:
        plan = plan_write(prof.items, allowed_tier=preview_tier)
    except WriteError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    if a.write:
        write_tier = _cli_tier(a)
        write_plan = plan_write(prof.items, allowed_tier=write_tier)
        return _write(
            write_plan,
            f"voice {prof.name}",
            allowed_tier=write_tier,
            direct=a.direct,
            ipc_call=("params.patch", {"items": [[k, v] for k, v in prof.items]}),
        )
    print(f"сухой прогон голоса «{prof.title}» — к SC3 не обращаюсь (отправить: --write --tier dsp_full)")
    _show_plan(plan, False)
    return 0


def cmd_electric(a) -> int:
    from .write import WriteError, plan_write
    try:
        key = resolve_electric_key(a.key)
    except ValueError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    if key is None:
        items: list[tuple[str, object]] = [("autotune.on", "off")]
    else:
        items = [("pitch.on", "off"), ("vc.on", "off"), ("vcpro.on", "off"), ("autotune.key", key)]
        if a.snap is not None:
            items.append(("autotune.snap", a.snap))
        if a.accuracy is not None:
            items.append(("autotune.accuracy", a.accuracy))
        items.append(("autotune.on", "on"))
    preview_tier = a.tier or "dsp_full"
    try:
        plan = plan_write(items, allowed_tier=preview_tier)
    except WriteError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    if a.write:
        write_tier = _cli_tier(a)
        write_plan = plan_write(items, allowed_tier=write_tier)
        return _write(
            write_plan,
            f"electric {a.key}",
            allowed_tier=write_tier,
            direct=a.direct,
            ipc_call=("params.patch", {"items": [[k, v] for k, v in items]}),
        )
    print(f"сухой прогон ELECTRIC «{a.key}» — к SC3 не обращаюсь (отправить: --write --tier dsp_full)")
    _show_plan(plan, False)
    return 0


def cmd_overlay(a) -> int:
    import urllib.error
    import urllib.request

    from . import config as C
    from . import ipc
    sock = Path(a.socket) if a.socket is not None else ipc.default_socket_path()
    enabled = False
    port = 4466
    try:
        with ipc.IpcClient(sock, timeout=1.0) as client:
            cfg = client.call("config.get")
        obs = (cfg or {}).get("obs") or {}
        enabled = bool(obs.get("overlay_ws_enabled", False))
        port = int(obs.get("overlay_ws_port", 4466))
    except (ipc.IpcUnavailable, ipc.IpcError, OSError, TimeoutError, ValueError, TypeError):
        local_cfg = C.load_config()
        enabled = bool(local_cfg.obs.overlay_ws_enabled)
        port = int(local_cfg.obs.overlay_ws_port)
    url = f"http://127.0.0.1:{port}/"
    if a.url:
        print(url)
        return 0
    health_ok = False
    health_note = ""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/health", timeout=1.5) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read(4096).decode("utf-8"))
                health_ok = bool(isinstance(payload, dict) and payload.get("ok"))
    except urllib.error.HTTPError as exc:
        health_note = str(exc)
        exc.close()
    except (urllib.error.URLError, OSError, ValueError, UnicodeDecodeError) as exc:
        health_note = str(exc)
    print(f"OBS Browser Source URL: {url}")
    print(f"  параметры: {url}?theme=transparent&lang=ru&compact=0&meter=1&dsp=1&out=1")
    print(f"  в конфиге: {'включён' if enabled else 'выключен'} (obs.overlay_ws_enabled)")
    if health_ok:
        print("  проверка /health: ✓ отвечает")
    else:
        print(f"  проверка /health: ✗ недоступен{f' ({health_note})' if health_note else ''}")
    if a.check:
        return 0 if (enabled and health_ok) else 1
    return 0


def _udev_check() -> None:
    """Правило udev ставит владелец (sudo): `sc3 install` его только проверяет и печатает команды для fish."""
    import shlex
    rule = _rule()
    if rule is not None and (not REPO_RULE.exists() or _rules(rule) == _rules(REPO_RULE)):
        print(f"✓ правило udev {rule}")
        return
    state = f"{rule} отличается от udev/ в репо" if rule else "не стоит"
    print(f"✗ правило udev {state} — его ставит владелец (sudo), команды для fish:")
    if REPO_RULE.exists():
        print(f"    sudo install -m 644 {shlex.quote(str(REPO_RULE))} /etc/udev/rules.d/")
    print("    sudo udevadm control --reload")
    print("    sudo udevadm trigger --action=change --attr-match=idVendor=3142 --attr-match=idProduct=0c33")


def _not_root() -> bool:
    if os.geteuid() == 0:
        print("✗ не под sudo: ставится в домашний каталог пользователя (~/.local, ~/.config)", file=sys.stderr)
        return False
    return True


def cmd_install(a) -> int:
    from . import install as I
    if not _not_root():
        return 1
    try:
        rc = I.install(I.plan(autostart=a.autostart, daemon=a.daemon, completions=a.completions), dry_run=a.dry_run)
    except I.InstallError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1
    if rc == 0 and a.daemon and not a.dry_run:
        print("• чтобы запустить службу пользователя sc3d:")
        print("    systemctl --user daemon-reload")
        print("    systemctl --user enable --now sc3d.service")
    system = Path("/usr/share/applications/opensc3.desktop")
    if rc == 0 and system.exists():
        print(f"• есть и системный {system} (пакет): ярлык из ~/.local перекрывает его")
    _udev_check()
    return rc


def cmd_uninstall(a) -> int:
    from . import install as I
    if not _not_root():
        return 1
    try:
        return I.uninstall(I.manifest_path(), dry_run=a.dry_run)
    except I.InstallError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1


def _send_flags(p) -> None:
    g = p.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="только план и кадры (по умолчанию)")
    g.add_argument("--write", action="store_true", help="отправить в SC3 (вне эфира)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="sc3", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    doc = sub.add_parser("doctor")
    doc.add_argument("--json", action="store_true", help="вывести отчёт диагностики в JSON")
    doc.add_argument("--report", action="store_true", help="сформировать обезличенный пакет для отчёта об ошибке")
    doc.add_argument("-o", "--output", default=None, help="файл для сохранения отчёта (без симлинков)")
    doc.set_defaults(fn=cmd_doctor)
    stm = sub.add_parser("status")
    stm.add_argument("--direct", action="store_true", help="обратиться к SC3 напрямую, в обход sc3d")
    stm.add_argument("--json", action="store_true", help="вывести сводку в JSON")
    stm.set_defaults(fn=cmd_status)
    sub.add_parser("descriptor").set_defaults(fn=cmd_descriptor)
    d = sub.add_parser("dump")
    d.add_argument("-o", "--output")
    d.set_defaults(fn=cmd_dump)
    li = sub.add_parser("listen")
    li.add_argument("seconds", nargs="?", type=float, default=180.0)
    li.set_defaults(fn=cmd_listen)
    lv = sub.add_parser("live")
    lv.add_argument("--json", action="store_true", help="вывести статус эфира в JSON")
    lv.set_defaults(fn=cmd_live)
    stp = sub.add_parser("state")
    stp.add_argument("--direct", action="store_true", help="обратиться к SC3 напрямую, в обход sc3d")
    stp.set_defaults(fn=cmd_state)
    cf = sub.add_parser("config", help="чтение и изменение конфигурации OpenSC3")
    cf.add_argument("config_action", choices=("path", "get", "set", "reset"))
    cf.add_argument("key", nargs="?", help="ключ секция.поле (или секция для get/reset)")
    cf.add_argument("value", nargs="?", help="значение для set")
    cf.add_argument("--json", action="store_true", help="вывести в JSON (для get)")
    cf.add_argument("--direct", action="store_true", help="работать напрямую с config.toml, в обход sc3d")
    cf.add_argument("--socket", default=None, help="путь к Unix-сокету sc3d")
    cf.set_defaults(fn=cmd_config)
    pm = sub.add_parser("params")
    pm.add_argument("--tier", choices=("dsp_safe", "dsp_full"), default=None, help="фильтр по уровню допуска")
    pm.add_argument("--json", action="store_true", help="вывести полный список параметров в JSON")
    pm.set_defaults(fn=cmd_params)
    st = sub.add_parser("set")
    st.add_argument("key")
    st.add_argument("value")
    st.add_argument("--from", dest="source", metavar="ДАМП")
    st.add_argument("--direct", action="store_true", help="писать напрямую, в обход sc3d")
    st.add_argument("--tier", choices=("dsp_safe", "dsp_full"), default=None, help="уровень допуска записи")
    _send_flags(st)
    st.set_defaults(fn=cmd_set)
    pr = sub.add_parser("profile")
    pr.add_argument(
        "action",
        choices=("list", "show", "diff", "apply", "save", "delete", "duplicate", "rename", "export", "import"),
    )
    pr.add_argument("name", nargs="?", metavar="ИМЯ")
    pr.add_argument("target", nargs="?", metavar="ЗАГОЛОВОК|НОВЫЙ")
    pr.add_argument("--title", default=None, help="заголовок для duplicate/rename")
    pr.add_argument("--slug", default=None, help="имя (slug) для import")
    pr.add_argument("-o", "--output", default=None, help="файл для export")
    pr.add_argument("--from", dest="source", metavar="ДАМП")
    pr.add_argument("--direct", action="store_true", help="работать напрямую, в обход sc3d")
    pr.add_argument("--tier", choices=("dsp_safe", "dsp_full"), default=None, help="уровень допуска записи")
    _send_flags(pr)
    pr.set_defaults(fn=cmd_profile)
    un = sub.add_parser("undo")
    un.add_argument("--list", action="store_true", help="показать последние сеансы журнала без обращения к SC3")
    un.add_argument("--limit", type=int, default=20, help="сколько последних сеансов показать с --list")
    un.add_argument("--json", action="store_true", help="вывести историю в JSON (с --list)")
    un.add_argument("--direct", action="store_true", help="откатить напрямую, в обход sc3d")
    un.add_argument("--tier", choices=("dsp_safe", "dsp_full"), default=None, help="уровень допуска записи")
    _send_flags(un)
    un.set_defaults(fn=cmd_undo)
    dm = sub.add_parser("daemon", help="управление службой пользователя sc3d")
    dm.add_argument("daemon_action", choices=("run", "status", "refresh", "cancel", "section"))
    dm.add_argument("target", nargs="?", metavar="ID|СЕКЦИЯ")
    dm.add_argument("--socket", default=None, help="путь к Unix-сокету sc3d")
    dm.add_argument("--config", default=None, help="для `run`: путь к config.toml")
    dm.add_argument("--fake", default=None, help="для `run`: сценарий поддельного устройства")
    dm.add_argument("--json", action="store_true", help="вывести ответ в JSON")
    dm.set_defaults(fn=cmd_daemon)
    fc = sub.add_parser("factory", help="заводской снимок узлов SC3 без имён прошивки")
    fc_sub = fc.add_subparsers(dest="factory_action", required=True)
    fc_st = fc_sub.add_parser("status")
    fc_st.add_argument("-o", "--output", default=None)
    fc_st.add_argument("--json", action="store_true", help="вывести статус в JSON")
    fc_st.set_defaults(fn=cmd_factory)
    fc_cap = fc_sub.add_parser("capture")
    fc_cap.add_argument("-o", "--output", default=None)
    fc_cap.add_argument("--direct", action="store_true", help="снять снимок напрямую, в обход sc3d")
    fc_cap.add_argument("--socket", default=None, help="путь к Unix-сокету sc3d")
    fc_cap.set_defaults(fn=cmd_factory)
    fc_imp = fc_sub.add_parser("import")
    fc_imp.add_argument("dump")
    fc_imp.add_argument("-o", "--output", default=None)
    fc_imp.set_defaults(fn=cmd_factory)
    wt = sub.add_parser("watch", help="поток состояния sc3d (JSON или Waybar)")
    wt.add_argument("--topics", default="state", help="темы через запятую (state,notice,write,config,section,levels)")
    wt.add_argument("--format", choices=("json", "waybar"), default="json")
    wt.add_argument("--once", action="store_true", help="вывести снимок и завершиться")
    wt.add_argument("--socket", default=None, help="путь к Unix-сокету sc3d")
    wt.set_defaults(fn=cmd_watch)
    ab = sub.add_parser("ab", help="переключение A/B между активным профилем и слотом B")
    ab.add_argument("--direct", action="store_true", help="работать напрямую, в обход sc3d")
    ab.add_argument("--tier", choices=("dsp_safe", "dsp_full"), default=None, help="уровень допуска записи")
    _send_flags(ab)
    ab.set_defaults(fn=cmd_ab)
    vo = sub.add_parser("voice", help="пресеты голосов и пользовательские голоса")
    vo.add_argument(
        "voice_action",
        choices=("list", "show", "apply", "save", "delete", "duplicate", "rename", "export", "import"),
    )
    vo.add_argument("name", nargs="?", metavar="ИМЯ")
    vo.add_argument("target", nargs="?", metavar="ЗАГОЛОВОК|НОВЫЙ")
    vo.add_argument("--title", default=None, help="заголовок для duplicate/rename")
    vo.add_argument("--slug", default=None, help="имя (slug) для import")
    vo.add_argument("-o", "--output", default=None, help="файл для export")
    vo.add_argument("--from", dest="source", metavar="ДАМП")
    vo.add_argument("--direct", action="store_true", help="работать напрямую, в обход sc3d")
    vo.add_argument("--tier", choices=("dsp_safe", "dsp_full"), default=None, help="уровень допуска записи")
    _send_flags(vo)
    vo.set_defaults(fn=cmd_voice)
    el = sub.add_parser("electric", help="автотюн ELECTRIC (включая хроматический X и off)")
    el.add_argument("key", help="off, aAbBCdDeEFgGX, Ab/C#/Eb/…, chromatic")
    el.add_argument("--snap", choices=("n", "u", "l"), default=None, help="привязка нот")
    el.add_argument("--accuracy", type=int, choices=range(11), metavar="0..10", default=None)
    el.add_argument("--direct", action="store_true", help="работать напрямую, в обход sc3d")
    el.add_argument("--tier", choices=("dsp_safe", "dsp_full"), default=None, help="уровень допуска записи")
    _send_flags(el)
    el.set_defaults(fn=cmd_electric)
    ov = sub.add_parser("overlay", help="URL и проверка локального оверлея OBS Browser Source")
    ov.add_argument("--url", action="store_true", help="вывести только URL")
    ov.add_argument("--check", action="store_true", help="вернуть 0 только если оверлей включён и отвечает")
    ov.add_argument("--socket", default=None, help="путь к Unix-сокету sc3d")
    ov.set_defaults(fn=cmd_overlay)
    ins = sub.add_parser("install", help="ярлык, значки, автозапуск — для пользователя, без sudo")
    ins.add_argument("--autostart", action="store_true", help="ещё и автозапуск в трей (~/.config/autostart)")
    ins.add_argument("--daemon", action="store_true", help="ещё и служба пользователя sc3d (~/.config/systemd/user)")
    ins.add_argument("--completions", action="store_true", help="автодополнение оболочки (fish, bash, zsh)")
    ins.add_argument("--dry-run", action="store_true", help="только список: что и куда, ничего не пишет")
    ins.set_defaults(fn=cmd_install)
    uni = sub.add_parser("uninstall", help="убрать поставленное `sc3 install` (по манифесту)")
    uni.add_argument("--dry-run", action="store_true", help="только список, ничего не удаляет")
    uni.set_defaults(fn=cmd_uninstall)
    a = ap.parse_args(argv)
    if a.cmd == "config":
        if a.config_action == "set" and (not a.key or a.value is None):
            ap.error("для `config set` требуются <ключ> и <значение>")
        if a.config_action == "path" and (a.key is not None or a.value is not None):
            ap.error("`config path` не принимает аргументов")
    if a.cmd == "daemon":
        if a.daemon_action == "section" and a.target not in ("mic", "voice", "electric", "routing"):
            ap.error("для `daemon section` укажи секцию: mic, voice, electric или routing")
        if a.daemon_action in ("run", "status", "refresh") and a.target is not None:
            ap.error(f"`daemon {a.daemon_action}` не принимает позиционного аргумента")
    if a.cmd == "profile":
        if a.action != "list" and not a.name:
            ap.error(f"для `profile {a.action}` требуется имя/путь")
        if a.action == "save" and not a.target:
            ap.error("для `profile save` требуются <slug> и <заголовок>")
        if a.action in ("duplicate", "rename") and not a.target:
            ap.error(f"для `profile {a.action}` требуются <исходный> и <новый_slug>")
        if a.action != "apply" and a.write:
            ap.error(f"--write не поддерживается для `profile {a.action}`")
    if a.cmd == "voice":
        if a.voice_action != "list" and not a.name:
            ap.error(f"для `voice {a.voice_action}` требуется имя/путь")
        if a.voice_action == "save" and not a.target:
            ap.error("для `voice save` требуются <slug> и <заголовок>")
        if a.voice_action in ("duplicate", "rename") and not a.target:
            ap.error(f"для `voice {a.voice_action}` требуются <исходный> и <новый_slug>")
        if a.voice_action != "apply" and a.write:
            ap.error(f"--write не поддерживается для `voice {a.voice_action}`")
    if a.cmd == "undo":
        if a.list and a.write:
            ap.error("--list несовместим с --write")
        if a.json and not a.list:
            ap.error("--json поддерживается только с --list")
        if a.limit < 1:
            ap.error("--limit должен быть >= 1")
    if getattr(a, "write", False) and getattr(a, "source", None):
        ap.error("--from — только для сухого прогона: перед записью снимок снимается с самого SC3")
    try:
        return a.fn(a)
    except Refused as e:
        print(f"✗ к SC3 не обращаюсь: {e}", file=sys.stderr)
        return 3
    except P.ProtocolError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1
