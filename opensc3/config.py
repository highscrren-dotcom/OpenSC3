"""Конфигурация OpenSC3 в TOML (stdlib `tomllib` + детерминированный сериализатор).

Путь по умолчанию — `$XDG_CONFIG_HOME/opensc3/config.toml` (если переменная абсолютная) или
`~/.config/opensc3/config.toml`. По умолчанию `safety.write_tier = "off"`. При отсутствии `config.toml`
поддерживается одноразовая миграция `write/enabled=true` из старого `opensc3.conf` в `"dsp_safe"`.
"""
from __future__ import annotations

import configparser
import contextlib
import logging
import math
import os
import re
import stat
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
MAX_CONFIG_BYTES = 256 * 1024
MAX_LEGACY_BYTES = 64 * 1024
MAX_FILTER_NODE_LEN = 128

SLUG_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,47}\Z")

WRITE_TIERS = ("off", "dsp_safe", "dsp_full")
APPLY_MODES = ("auto_debounced", "manual_batch")
BACKGROUND_MODES = ("off", "drift_only")
ON_BUTTON_OVERWRITE_MODES = ("notify", "reapply_on_off")
LANGUAGES = ("ru", "en")

_CPU_CEILING_BOUNDS = (50, 96)
_RAM_CEILING_BOUNDS = (50, 95)
_POLL_INTERVAL_BOUNDS = (500, 10000)
_HOTPLUG_SETTLE_BOUNDS = (500, 10000)
_OVERLAY_WS_PORT_BOUNDS = (1024, 65535)


# -- безопасная работа с путями и файлами -----------------------------------------------------------------

def _xdg_dir(env_name: str, fallback: tuple[str, ...]) -> Path:
    raw = os.environ.get(env_name)
    if raw and "\x00" not in raw and os.path.isabs(raw):
        return Path(raw) / "opensc3"
    return Path.home().joinpath(*fallback, "opensc3")


def default_config_path() -> Path:
    """Путь к `config.toml` с проверкой абсолютности `$XDG_CONFIG_HOME`."""
    return _xdg_dir("XDG_CONFIG_HOME", (".config",)) / "config.toml"


def _read_regular_bytes(path: Path, *, max_bytes: int) -> bytes:
    """Читает обычный файл без следования по симлинкам и с ограничением размера."""
    if path.is_symlink():
        raise OSError(f"отказ читать симлинк: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"не обычный файл: {path}")
        if st.st_size > max_bytes:
            raise ValueError(f"файл слишком велик ({st.st_size} > {max_bytes} байт): {path}")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"файл слишком велик (> {max_bytes} байт): {path}")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _read_regular_text(path: Path, *, max_bytes: int) -> str:
    return _read_regular_bytes(path, max_bytes=max_bytes).decode("utf-8")


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _ensure_private_parent(parent: Path) -> None:
    if os.path.lexists(parent):
        st = os.lstat(parent)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise OSError(f"родительский путь — не каталог или симлинк: {parent}")
        if (stat.S_IMODE(st.st_mode) & 0o077) and st.st_uid == os.getuid():
            with contextlib.suppress(OSError):
                os.chmod(parent, 0o700)
        return
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(parent, 0o700)


def _atomic_write_bytes(path: Path, data: bytes, *, backup: bool = False, max_backup_bytes: int = MAX_CONFIG_BYTES) -> Path:
    """Атомарная запись файла (`mkstemp` + `0o600` + `fsync` + `os.replace`) с отказом для симлинков."""
    if path.is_symlink():
        raise OSError(f"отказ писать в симлинк: {path}")
    parent = path.parent
    _ensure_private_parent(parent)
    if backup and os.path.lexists(path):
        old_data = _read_regular_bytes(path, max_bytes=max_backup_bytes)
        bak_path = path.with_name(f"{path.name}.bak")
        _atomic_write_bytes(bak_path, old_data, backup=False)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=parent)
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if path.is_symlink():
            raise OSError(f"отказ заменить симлинк: {path}")
        os.replace(tmp_path, path)
        _fsync_dir(parent)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise
    return path


def _atomic_write_text(path: Path, text: str, *, backup: bool = False, max_backup_bytes: int = MAX_CONFIG_BYTES) -> Path:
    return _atomic_write_bytes(path, text.encode("utf-8"), backup=backup, max_backup_bytes=max_backup_bytes)


# -- сериализация TOML ------------------------------------------------------------------------------------

_TOML_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def _toml_string(value: str) -> str:
    parts = ['"']
    for ch in value:
        esc = _TOML_ESCAPES.get(ch)
        if esc is not None:
            parts.append(esc)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            parts.append(f"\\u{ord(ch):04x}")
        else:
            parts.append(ch)
    parts.append('"')
    return "".join(parts)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"недопустимое число с плавающей точкой для TOML: {value!r}")
        return str(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, (list, tuple)):
        if not value:
            raise ValueError("пустой список не поддерживается для числового значения TOML")
        elem_type = type(value[0])
        if elem_type not in (int, float):
            raise ValueError(f"список TOML должен содержать только int или float: {value!r}")
        if any(type(x) is not elem_type for x in value):
            raise ValueError(f"список TOML должен быть однородным (только int или только float): {value!r}")
        return "[" + ", ".join(_toml_value(x) for x in value) + "]"
    raise ValueError(f"неподдерживаемый тип значения TOML: {type(value).__name__}")


# -- схема конфигурации -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class SafetyConfig:
    write_tier: str = "off"
    cpu_ceiling_pct: int = 92
    ram_ceiling_pct: int = 88
    apply_mode: str = "auto_debounced"


@dataclass(frozen=True)
class PollingConfig:
    interval_ms: int = 500
    background_mode: str = "off"


@dataclass(frozen=True)
class ProfilesConfig:
    active: str = ""
    auto_apply_on_hotplug: bool = True
    hotplug_settle_ms: int = 1500
    on_button_overwrite: str = "notify"
    ab_slot_b: str = "factory"


@dataclass(frozen=True)
class ObsConfig:
    enabled: bool = True
    overlay_ws_enabled: bool = False
    overlay_ws_port: int = 4466


@dataclass(frozen=True)
class PipeWireConfig:
    companion_filter_node: str = ""
    warn_double_processing: bool = True


@dataclass(frozen=True)
class UiConfig:
    language: str = "ru"
    close_to_tray: bool = True


@dataclass(frozen=True)
class Config:
    schema_version: int = SCHEMA_VERSION
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    polling: PollingConfig = field(default_factory=PollingConfig)
    profiles: ProfilesConfig = field(default_factory=ProfilesConfig)
    obs: ObsConfig = field(default_factory=ObsConfig)
    pipewire: PipeWireConfig = field(default_factory=PipeWireConfig)
    ui: UiConfig = field(default_factory=UiConfig)


# -- валидация --------------------------------------------------------------------------------------------

def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _norm_int(value: Any, default: int, bounds: tuple[int, int], *, strict: bool, label: str) -> int:
    lo, hi = bounds
    if not _is_int(value):
        if strict:
            raise ValueError(f"{label}: ожидалось целое число, получено {value!r}")
        return default
    if value < lo or value > hi:
        if strict:
            raise ValueError(f"{label}: значение {value} вне допустимого диапазона {lo}..{hi}")
        return max(lo, min(hi, value))
    return value


def _norm_bool(value: Any, default: bool, *, strict: bool, label: str) -> bool:
    if not isinstance(value, bool):
        if strict:
            raise ValueError(f"{label}: ожидалось булево значение, получено {value!r}")
        return default
    return value


def _norm_enum(value: Any, default: str, choices: tuple[str, ...], *, strict: bool, label: str) -> str:
    if not isinstance(value, str) or value not in choices:
        if strict:
            raise ValueError(f"{label}: ожидалось одно из {', '.join(choices)}, получено {value!r}")
        return default
    return value


def _norm_slug(value: Any, default: str, *, strict: bool, label: str) -> str:
    if not isinstance(value, str):
        if strict:
            raise ValueError(f"{label}: ожидалась строка, получено {value!r}")
        return default
    if value == "":
        return ""
    if not SLUG_RE.match(value):
        if strict:
            raise ValueError(f"{label}: недопустимое имя профиля {value!r}")
        return default
    return value


def _norm_filter_node(value: Any, default: str, *, strict: bool, label: str) -> str:
    if not isinstance(value, str):
        if strict:
            raise ValueError(f"{label}: ожидалась строка, получено {value!r}")
        return default
    if len(value) > MAX_FILTER_NODE_LEN or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        if strict:
            raise ValueError(f"{label}: недопустимое имя узла PipeWire {value!r}")
        return default
    return value


def _parse_section(data: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    raw = data.get(name)
    return raw if isinstance(raw, Mapping) else {}


def _validate_field(section: str, key: str, value: Any, *, strict: bool) -> Any:
    label = f"{section}.{key}"
    defaults = Config()
    if section == "safety":
        if key == "write_tier":
            return _norm_enum(value, defaults.safety.write_tier, WRITE_TIERS, strict=strict, label=label)
        if key == "cpu_ceiling_pct":
            return _norm_int(value, defaults.safety.cpu_ceiling_pct, _CPU_CEILING_BOUNDS, strict=strict, label=label)
        if key == "ram_ceiling_pct":
            return _norm_int(value, defaults.safety.ram_ceiling_pct, _RAM_CEILING_BOUNDS, strict=strict, label=label)
        if key == "apply_mode":
            return _norm_enum(value, defaults.safety.apply_mode, APPLY_MODES, strict=strict, label=label)
    elif section == "polling":
        if key == "interval_ms":
            return _norm_int(value, defaults.polling.interval_ms, _POLL_INTERVAL_BOUNDS, strict=strict, label=label)
        if key == "background_mode":
            return _norm_enum(value, defaults.polling.background_mode, BACKGROUND_MODES, strict=strict, label=label)
    elif section == "profiles":
        if key == "active":
            return _norm_slug(value, defaults.profiles.active, strict=strict, label=label)
        if key == "auto_apply_on_hotplug":
            return _norm_bool(value, defaults.profiles.auto_apply_on_hotplug, strict=strict, label=label)
        if key == "hotplug_settle_ms":
            return _norm_int(
                value, defaults.profiles.hotplug_settle_ms, _HOTPLUG_SETTLE_BOUNDS, strict=strict, label=label
            )
        if key == "on_button_overwrite":
            return _norm_enum(
                value, defaults.profiles.on_button_overwrite, ON_BUTTON_OVERWRITE_MODES, strict=strict, label=label
            )
        if key == "ab_slot_b":
            return _norm_slug(value, defaults.profiles.ab_slot_b, strict=strict, label=label)
    elif section == "obs":
        if key == "enabled":
            return _norm_bool(value, defaults.obs.enabled, strict=strict, label=label)
        if key == "overlay_ws_enabled":
            return _norm_bool(value, defaults.obs.overlay_ws_enabled, strict=strict, label=label)
        if key == "overlay_ws_port":
            return _norm_int(value, defaults.obs.overlay_ws_port, _OVERLAY_WS_PORT_BOUNDS, strict=strict, label=label)
    elif section == "pipewire":
        if key == "companion_filter_node":
            return _norm_filter_node(value, defaults.pipewire.companion_filter_node, strict=strict, label=label)
        if key == "warn_double_processing":
            return _norm_bool(value, defaults.pipewire.warn_double_processing, strict=strict, label=label)
    elif section == "ui":
        if key == "language":
            return _norm_enum(value, defaults.ui.language, LANGUAGES, strict=strict, label=label)
        if key == "close_to_tray":
            return _norm_bool(value, defaults.ui.close_to_tray, strict=strict, label=label)
    raise ValueError(f"неизвестный параметр конфигурации: {label!r}")


_SECTION_FIELDS: dict[str, tuple[str, ...]] = {
    "safety": ("write_tier", "cpu_ceiling_pct", "ram_ceiling_pct", "apply_mode"),
    "polling": ("interval_ms", "background_mode"),
    "profiles": ("active", "auto_apply_on_hotplug", "hotplug_settle_ms", "on_button_overwrite", "ab_slot_b"),
    "obs": ("enabled", "overlay_ws_enabled", "overlay_ws_port"),
    "pipewire": ("companion_filter_node", "warn_double_processing"),
    "ui": ("language", "close_to_tray"),
}

_SECTION_TYPES: dict[str, type] = {
    "safety": SafetyConfig,
    "polling": PollingConfig,
    "profiles": ProfilesConfig,
    "obs": ObsConfig,
    "pipewire": PipeWireConfig,
    "ui": UiConfig,
}


def _config_from_mapping(data: Mapping[str, Any], *, strict: bool) -> Config:
    raw_version = data.get("schema_version", SCHEMA_VERSION)
    if not _is_int(raw_version) or raw_version != SCHEMA_VERSION:
        if strict:
            raise ValueError(f"неподдерживаемая версия схемы: {raw_version!r}")
        if _is_int(raw_version) and raw_version > SCHEMA_VERSION:
            log.warning("config.toml: версия схемы %d новее поддерживаемой %d", raw_version, SCHEMA_VERSION)
    kwargs: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    defaults = Config()
    for sec, fields in _SECTION_FIELDS.items():
        raw_sec = _parse_section(data, sec)
        def_sec = getattr(defaults, sec)
        vals = {
            name: _validate_field(sec, name, raw_sec[name], strict=strict) if name in raw_sec else getattr(def_sec, name)
            for name in fields
        }
        kwargs[sec] = _SECTION_TYPES[sec](**vals)
    return Config(**kwargs)


def _validate_config(cfg: Config) -> Config:
    return _config_from_mapping(to_dict(cfg), strict=True)


# -- миграция старого opensc3.conf -----------------------------------------------------------------------

def _legacy_write_enabled(path: Path) -> bool:
    if not os.path.lexists(path):
        return False
    try:
        text = _read_regular_text(path, max_bytes=MAX_LEGACY_BYTES)
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(text)
        raw = parser.get("write", "enabled", fallback="").strip().lower()
        return raw in ("true", "1", "yes", "on")
    except (OSError, ValueError, UnicodeDecodeError, configparser.Error) as err:
        log.warning("не удалось прочитать старый конфиг %s: %s", path, err)
        return False


# -- публичный API ----------------------------------------------------------------------------------------

def to_dict(cfg: Config) -> dict[str, Any]:
    """JSON-сериализуемый словарь конфигурации для IPC и QML."""
    return {
        "schema_version": cfg.schema_version,
        "safety": {
            "write_tier": cfg.safety.write_tier,
            "cpu_ceiling_pct": cfg.safety.cpu_ceiling_pct,
            "ram_ceiling_pct": cfg.safety.ram_ceiling_pct,
            "apply_mode": cfg.safety.apply_mode,
        },
        "polling": {
            "interval_ms": cfg.polling.interval_ms,
            "background_mode": cfg.polling.background_mode,
        },
        "profiles": {
            "active": cfg.profiles.active,
            "auto_apply_on_hotplug": cfg.profiles.auto_apply_on_hotplug,
            "hotplug_settle_ms": cfg.profiles.hotplug_settle_ms,
            "on_button_overwrite": cfg.profiles.on_button_overwrite,
            "ab_slot_b": cfg.profiles.ab_slot_b,
        },
        "obs": {
            "enabled": cfg.obs.enabled,
            "overlay_ws_enabled": cfg.obs.overlay_ws_enabled,
            "overlay_ws_port": cfg.obs.overlay_ws_port,
        },
        "pipewire": {
            "companion_filter_node": cfg.pipewire.companion_filter_node,
            "warn_double_processing": cfg.pipewire.warn_double_processing,
        },
        "ui": {
            "language": cfg.ui.language,
            "close_to_tray": cfg.ui.close_to_tray,
        },
    }


def to_toml(cfg: Config) -> str:
    """Детерминированная сериализация конфигурации в TOML со строгой проверкой значений."""
    valid = _validate_config(cfg)
    data = to_dict(valid)
    out = [f"schema_version = {_toml_value(data['schema_version'])}"]
    for sec, fields in _SECTION_FIELDS.items():
        out.append("")
        out.append(f"[{sec}]")
        sec_data = data[sec]
        for name in fields:
            out.append(f"{name} = {_toml_value(sec_data[name])}")
    out.append("")
    return "\n".join(out)


def load_config(path: Path | None = None, *, legacy_conf: Path | None = None) -> Config:
    """Читает `config.toml`; при отсутствии или ошибке возвращает безопасные значения (`write_tier = "off"`).

    Если `config.toml` ещё не существует, проверяется старый `opensc3.conf` (по умолчанию
    `<config_dir>/opensc3.conf` только при `path is None`): `write/enabled=true` мигрирует в `"dsp_safe"`.
    """
    target = default_config_path() if path is None else Path(path)
    if not os.path.lexists(target):
        legacy_target = (
            Path(legacy_conf) if legacy_conf is not None
            else (target.parent / "opensc3.conf" if path is None else None)
        )
        if legacy_target is not None and _legacy_write_enabled(legacy_target):
            return Config(safety=SafetyConfig(write_tier="dsp_safe"))
        return Config()
    try:
        text = _read_regular_text(target, max_bytes=MAX_CONFIG_BYTES)
        parsed = tomllib.loads(text)
    except (OSError, ValueError, UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
        log.warning("конфиг %s повреждён или недоступен (%s) — безопасные настройки по умолчанию", target, err)
        return Config()
    if not isinstance(parsed, Mapping):
        log.warning("конфиг %s имеет неверную структуру — безопасные настройки по умолчанию", target)
        return Config()
    return _config_from_mapping(parsed, strict=False)


def save_config(cfg: Config, path: Path | None = None) -> Path:
    """Атомарно сохраняет `config.toml` (`0o600`), предварительно делая `.bak` при наличии старого файла."""
    target = default_config_path() if path is None else Path(path)
    text = to_toml(cfg)
    return _atomic_write_text(target, text, backup=True, max_backup_bytes=MAX_CONFIG_BYTES)


def update_config(cfg: Config, patch: Mapping[str, Any]) -> Config:
    """Строго проверяет и применяет вложенный или точечный патч к конфигурации."""
    if not isinstance(patch, Mapping):
        raise TypeError("patch должен быть отображением")
    updates: dict[str, dict[str, Any]] = {}
    for raw_key, value in patch.items():
        if not isinstance(raw_key, str) or not raw_key:
            raise ValueError(f"недопустимый ключ конфигурации: {raw_key!r}")
        if "." in raw_key:
            parts = raw_key.split(".")
            if len(parts) != 2:
                raise ValueError(f"неизвестный параметр конфигурации: {raw_key!r}")
            sec, name = parts
            if sec not in _SECTION_FIELDS or name not in _SECTION_FIELDS[sec]:
                raise ValueError(f"неизвестный параметр конфигурации: {raw_key!r}")
            updates.setdefault(sec, {})[name] = _validate_field(sec, name, value, strict=True)
        elif raw_key in _SECTION_FIELDS:
            if not isinstance(value, Mapping):
                raise ValueError(f"секция {raw_key!r} должна быть отображением")
            sec_updates = updates.setdefault(raw_key, {})
            for sub_key, sub_val in value.items():
                if not isinstance(sub_key, str) or sub_key not in _SECTION_FIELDS[raw_key]:
                    raise ValueError(f"неизвестный параметр конфигурации: {raw_key}.{sub_key}")
                sec_updates[sub_key] = _validate_field(raw_key, sub_key, sub_val, strict=True)
        else:
            raise ValueError(f"неизвестный параметр конфигурации: {raw_key!r}")
    replaced = {sec: replace(getattr(cfg, sec), **vals) for sec, vals in updates.items()}
    return replace(cfg, **replaced)
