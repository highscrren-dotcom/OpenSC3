"""Локальный заводской снимок (`factory-v22.json`) — только числовые адреса и массивы int16.

Никаких имён узлов из прошивки Fifine (решение 5): сохраняются исключительно числовые адреса
в диапазоне `protocol.NODE_MIN..protocol.NODE_MAX` и списки значений `int16`. Все строковые поля
(включая `"name"` при импорте `sc3 dump`) отбрасываются немедленно.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import config as C
from . import profiles as PR
from . import protocol as P
from . import write as W

BASELINE_SCHEMA_VERSION = 1
MAX_DUMP_BYTES = 2 * 1024 * 1024
MAX_BASELINE_BYTES = 512 * 1024
MAX_VALUES_PER_NODE = 256
_INT16_MIN, _INT16_MAX = -32768, 32767
_HEX_ADDR_RE = re.compile(r"\A0[xX]([0-9a-fA-F]{2})\Z")
_HEX_STR_RE = re.compile(r"\A[0-9a-fA-F]+\Z")


def default_baseline_path() -> Path:
    """Путь к локальному базовому снимку (`$XDG_DATA_HOME/opensc3/factory-v22.json`)."""
    return C._xdg_dir("XDG_DATA_HOME", (".local", "share")) / "factory-v22.json"


def _sanitize_values(raw_values: Any) -> list[int] | None:
    if not isinstance(raw_values, Sequence) or isinstance(raw_values, (str, bytes, bytearray)):
        return None
    if len(raw_values) > MAX_VALUES_PER_NODE:
        return None
    clean: list[int] = []
    for v in raw_values:
        if isinstance(v, bool) or not isinstance(v, int) or not (_INT16_MIN <= v <= _INT16_MAX):
            return None
        clean.append(int(v))
    return clean


def _sanitize_int_nodes(nodes: Mapping[Any, Any]) -> dict[int, list[int]]:
    clean: dict[int, list[int]] = {}
    for addr, raw_vals in nodes.items():
        if isinstance(addr, bool) or not isinstance(addr, int):
            continue
        if not (P.NODE_MIN <= addr <= P.NODE_MAX):
            continue
        vals = _sanitize_values(raw_vals)
        if vals is not None:
            clean[addr] = vals
    return dict(sorted(clean.items()))


def _parse_hex_addr(raw_addr: Any) -> int | None:
    if not isinstance(raw_addr, str):
        return None
    m = _HEX_ADDR_RE.match(raw_addr)
    if not m:
        return None
    addr = int(m.group(1), 16)
    return addr if P.NODE_MIN <= addr <= P.NODE_MAX else None


def _sanitize_source(source: Any) -> str:
    if not isinstance(source, str):
        return "cold_boot"
    cleaned = "".join(ch for ch in source if 0x20 <= ord(ch) < 0x7F or ord(ch) >= 0xA0)[:64].strip()
    return cleaned or "cold_boot"


def _normalize_firmware(raw_fw: Any) -> str | None:
    if not isinstance(raw_fw, str):
        return None
    compact = "".join(raw_fw.split()).lower()
    if not compact or not _HEX_STR_RE.match(compact) or len(compact) % 2 != 0:
        return None
    return compact


def save_baseline(
    nodes: Mapping[int, Sequence[int]],
    *,
    firmware: str = P.V22_VERSION.hex(),
    source: str = "cold_boot",
    path: Path | None = None,
) -> Path:
    """Сохраняет базовый снимок атомарно (`0o600`), оставляя только числовые адреса и списки int16."""
    if not isinstance(nodes, Mapping):
        raise TypeError("nodes должен быть отображением {адрес: [int, ...]}")
    fw = _normalize_firmware(firmware)
    if fw is None:
        raise ValueError(f"недопустимая hex-строка версии прошивки: {firmware!r}")
    clean_nodes = _sanitize_int_nodes(nodes)
    payload = {
        "schema_version": BASELINE_SCHEMA_VERSION,
        "firmware": fw,
        "source": _sanitize_source(source),
        "nodes": {f"{addr:#04x}": vals for addr, vals in clean_nodes.items()},
    }
    target = default_baseline_path() if path is None else Path(path)
    text = json.dumps(payload, indent=2) + "\n"
    return C._atomic_write_text(target, text, backup=False, max_backup_bytes=MAX_BASELINE_BYTES)


def load_baseline(path: Path | None = None) -> dict[str, Any] | None:
    """Читает локальный базовый снимок; при отсутствии или повреждении возвращает `None`."""
    target = default_baseline_path() if path is None else Path(path)
    try:
        text = C._read_regular_text(target, max_bytes=MAX_BASELINE_BYTES)
        data = json.loads(text)
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, Mapping):
        return None
    version = data.get("schema_version", BASELINE_SCHEMA_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version != BASELINE_SCHEMA_VERSION:
        return None
    fw = _normalize_firmware(data.get("firmware"))
    raw_nodes = data.get("nodes")
    if fw is None or not isinstance(raw_nodes, Mapping):
        return None
    nodes: dict[int, list[int]] = {}
    for raw_addr, raw_vals in raw_nodes.items():
        addr = _parse_hex_addr(raw_addr)
        if addr is None:
            continue
        vals = _sanitize_values(raw_vals)
        if vals is not None:
            nodes[addr] = vals
    if not nodes:
        return None
    return {
        "firmware": fw,
        "source": _sanitize_source(data.get("source", "cold_boot")),
        "nodes": dict(sorted(nodes.items())),
    }


def import_clean_dump(dump_path: Path, out_path: Path | None = None) -> Path:
    """Импортирует числовые значения узлов из пользовательского дампа `sc3 dump` (<= 2 MiB).

    Проверяет совпадение `version` с V22, отказывает симлинкам и отбрасывает все строковые поля, включая `"name"`.
    """
    src = Path(dump_path)
    if src.is_symlink():
        raise ValueError(f"отказ читать симлинк: {src}")
    try:
        text = C._read_regular_text(src, max_bytes=MAX_DUMP_BYTES)
    except FileNotFoundError:
        raise
    except (OSError, UnicodeDecodeError) as err:
        raise ValueError(f"не удалось прочитать дамп {src}: {err}") from None
    try:
        dump = json.loads(text)
    except ValueError as err:
        raise ValueError(f"некорректный JSON в дампе {src}: {err}") from None
    if not isinstance(dump, Mapping):
        raise TypeError("корень дампа должен быть JSON-объектом")

    expected_fw = P.V22_VERSION.hex().lower()
    actual_fw = _normalize_firmware(dump.get("version"))
    if actual_fw != expected_fw:
        raise ValueError(f"версия прошивки {dump.get('version')!r} не совпадает с V22 ({expected_fw})")

    raw_nodes = dump.get("nodes")
    if not isinstance(raw_nodes, Mapping):
        raise TypeError("в дампе отсутствует объект 'nodes'")

    extracted: dict[int, list[int]] = {}
    for raw_addr, entry in raw_nodes.items():
        addr = _parse_hex_addr(raw_addr)
        if addr is None or not isinstance(entry, Mapping):
            continue
        vals = _sanitize_values(entry.get("values"))
        if vals is not None:
            extracted[addr] = vals
    if not extracted:
        raise ValueError("в дампе не найдено ни одного валидного узла в диапазоне SC3")
    return save_baseline(extracted, firmware=expected_fw, source="import_dump", path=out_path)


def factory_profile(baseline: dict[str, Any] | None, *, tier: str = "dsp_safe") -> PR.Profile | None:
    """Собирает встроенный профиль `factory` из базового снимка для запрошенного уровня записи."""
    if tier not in PR.VALID_TIERS:
        raise ValueError(f"недопустимый уровень записи tier: {tier!r}")
    if not isinstance(baseline, Mapping):
        return None
    raw_nodes = baseline.get("nodes")
    if not isinstance(raw_nodes, Mapping):
        return None
    nodes = _sanitize_int_nodes(raw_nodes)
    if not nodes:
        return None

    items: list[tuple[str, object]] = []
    for p in W.PARAMS:
        if W.BY_SLOT.get((p.addr, p.idx)) is not p:
            continue
        p_tier = getattr(p, "tier", "dsp_safe")
        if tier == "dsp_safe" and p_tier != "dsp_safe":
            continue
        if p_tier not in PR.VALID_TIERS:
            continue
        vals = nodes.get(p.addr)
        if vals is None:
            continue
        if isinstance(p, W.GroupParam):
            end = p.offset + p.count
            if len(vals) < end:
                continue
            raw_val: int | Sequence[int] = vals[p.offset:end]
        else:
            if len(vals) <= p.idx:
                continue
            raw = vals[p.idx]
            if not PR.eq_enable_consistent(p, raw, nodes):
                continue
            raw_val = raw
        human_val = PR.raw_to_human_value(p, raw_val)
        if human_val is not None:
            items.append((p.key, human_val))
    if not items:
        return None
    return PR.Profile(
        name="factory",
        title="Как с завода",
        items=tuple(items),
        notes=("Снято с локального числового снимка V22 без проприетарных имён узлов.",),
        draft=False,
        description="Локальный заводской снимок параметров DSP.",
        tier=tier,
        builtin=True,
    )
