"""Профили звука SC3 и пользовательские голоса — наборы значений из белого списка записи (write.py).

Профиль — только данные: применить его — `write.plan_write(profile.items)` → `write.apply(...)`. Запись живёт до
отключения питания, и любая кнопка голоса / ELECTRIC на панели перепишет узлы своим пресетом (docs/GOTCHAS.md) —
служба этапа 4 будет применять профиль заново. Обоснование значений — docs/WRITE.md, «Профиль «Подкаст»».
"""
from __future__ import annotations

import logging
import math
import os
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config as C
from . import write as W
from .layouts import EQ_TYPES

log = logging.getLogger(__name__)

PROFILE_SCHEMA_VERSION = 1
MAX_PROFILE_BYTES = 256 * 1024
MAX_PROFILE_ITEMS = 128
MAX_TITLE_LEN = 120
MAX_DESCRIPTION_LEN = 500
VALID_KINDS = ("profile", "voice")
VALID_TIERS = ("dsp_safe", "dsp_full")
VOICE_NODE_MIN, VOICE_NODE_MAX = 0x83, 0x8B
_PROFILE_DEFAULT_ADDRS = (W.MIC_TRIM, W.LINE_TRIM, W.VOICE_EQ, W.GATE)


@dataclass(frozen=True)
class Profile:
    name: str
    title: str
    items: tuple[tuple[str, object], ...]  # (ключ белого списка, значение для людей) — в порядке записи
    notes: tuple[str, ...] = ()
    draft: bool = True                     # черновик: владелец ещё не утвердил на слух
    description: str = ""
    tier: str = "dsp_safe"
    builtin: bool = False


# «Подкаст» — голос в самом SC3: обработанный голос получат все приложения, включая те, что берут SC3 напрямую.
# Всё — в узлах, которые по графу SDK стоят на пути в USB: шумодав 0x82 → EQ голоса 0xA2 → поправка 0xAC (docs/WRITE.md).
PODCAST = Profile(
    name="podcast",
    title="Подкаст",
    items=(
        # срез низа 80 Гц в две ступени (≈ 24 дБ/окт, как hp1 + hp2): гул, стук по столу, дыхание; заводской
        # фильтр 1 (ФВЧ 50 Гц, выключен) становится первой ступенью, пустой слот 4 — второй
        ("eq.1.type", "highpass"), ("eq.1.freq", 80), ("eq.1.q", 0.7), ("eq.1.gain", 0), ("eq.1.on", "on"),
        # ФНЧ 16 кГц (фильтр 2) — задаём явно, чтобы профиль полностью описывал полосу
        ("eq.2.type", "lowpass"), ("eq.2.freq", 16000), ("eq.2.q", 0.7), ("eq.2.on", "on"),
        # «бочка» близкого голоса: −3 дБ на 300 Гц (Q 1) вместо заводской полки +2 дБ ниже 350 Гц (фильтр 3)
        ("eq.3.type", "peak"), ("eq.3.freq", 300), ("eq.3.q", 1.0), ("eq.3.gain", -3), ("eq.3.on", "on"),
        # вторая ступень среза низа 80 Гц
        ("eq.4.type", "highpass"), ("eq.4.freq", 80), ("eq.4.q", 0.7), ("eq.4.gain", 0), ("eq.4.on", "on"),
        # разборчивость: +3 дБ на 4 кГц (Q 0,8) — голос «впереди» игры
        ("eq.5.type", "peak"), ("eq.5.freq", 4000), ("eq.5.q", 0.8), ("eq.5.gain", 3), ("eq.5.on", "on"),
        # «воздух»: полка +2 дБ от 10 кГц — AM8T сам заваливает верх
        ("eq.6.type", "highshelf"), ("eq.6.freq", 10000), ("eq.6.q", 0.7), ("eq.6.gain", 2), ("eq.6.on", "on"),
        # оставшиеся слоты EQ явно выключены
        ("eq.7.on", "off"), ("eq.8.on", "off"), ("eq.9.on", "off"), ("eq.10.on", "off"),
        # шумодав: мягкий экспандер на заводских порогах (−45 дБ, 1:2) — комнатный шум (≈ −62 dBFS) тише ещё
        # на ~17 дБ, речь выше порога не трогается; спад длиннее заводского, чтобы не «дышал» на хвостах слов
        ("gate.threshold", -45), ("gate.ratio", 2), ("gate.attack", 3), ("gate.release", 120), ("gate.on", "on"),
        # уровень: речь в ПК сейчас около −29 dBFS; OBS добавляет +10 дБ — здесь +6 (дальше 0xB0 даёт ещё +5 дБ,
        # а лимитера до USB нет — запас на смех и крик)
        ("mic.trim", 6),
    ),
    notes=(
        "Черновик: значения утверждает владелец на слух, вне эфира.",
        ("Пока профиль в SC3, внешний эквалайзер PipeWire и «Усиление» OBS обрабатывают голос второй "
         "раз — их нужно ослабить или выключить (решение владельца)."),
        "Компрессора в профиле нет: по SDK DRC микрофона стоит только в мониторе наушников, не на пути в ПК.",
        "Кнопка голоса или ELECTRIC на панели перепишет профиль заводским пресетом.",
    ),
    builtin=True,
)

CLEAN = Profile(
    name="clean",
    title="Без обработки",
    items=(
        *((f"eq.{n}.on", "off") for n in range(1, 11)),
        ("gate.on", "off"),
        ("mic.trim", 0),
    ),
    notes=(
        "Все 10 фильтров EQ и шумодав выключены, поправка уровня MIC в ПК — 0 дБ.",
        "Кнопка голоса или ELECTRIC на панели перепишет узлы заводским пресетом.",
    ),
    draft=False,
    description="Нейтральный профиль без эквалайзера и шумодава.",
    tier="dsp_safe",
    builtin=True,
)

STREAM = Profile(
    name="stream",
    title="Стрим",
    items=(
        ("eq.1.type", "highpass"), ("eq.1.freq", 100), ("eq.1.q", 0.7), ("eq.1.gain", 0), ("eq.1.on", "on"),
        ("eq.2.type", "lowpass"), ("eq.2.freq", 15000), ("eq.2.q", 0.7), ("eq.2.on", "on"),
        ("eq.3.type", "peak"), ("eq.3.freq", 250), ("eq.3.q", 1.1), ("eq.3.gain", -3.5), ("eq.3.on", "on"),
        ("eq.4.type", "highpass"), ("eq.4.freq", 100), ("eq.4.q", 0.7), ("eq.4.gain", 0), ("eq.4.on", "on"),
        ("eq.5.type", "peak"), ("eq.5.freq", 3500), ("eq.5.q", 0.9), ("eq.5.gain", 3.5), ("eq.5.on", "on"),
        ("eq.6.type", "highshelf"), ("eq.6.freq", 10000), ("eq.6.q", 0.7), ("eq.6.gain", 1.5), ("eq.6.on", "on"),
        ("eq.7.on", "off"), ("eq.8.on", "off"), ("eq.9.on", "off"), ("eq.10.on", "off"),
        ("gate.threshold", -42), ("gate.ratio", 3), ("gate.attack", 2), ("gate.release", 90), ("gate.on", "on"),
        ("mic.trim", 6),
    ),
    notes=(
        "Черновик: срез низа 100 Гц и акцент 3,5 кГц, чтобы голос пробивался поверх игр.",
        "Кнопка голоса или ELECTRIC на панели перепишет профиль заводским пресетом.",
    ),
    draft=True,
    description="Чёткий голос поверх громких игр: срез низа 100 Гц, акцент 3,5 кГц, плотный гейт.",
    tier="dsp_safe",
    builtin=True,
)

RADIO = Profile(
    name="radio",
    title="Радио",
    items=(
        ("eq.1.type", "highpass"), ("eq.1.freq", 65), ("eq.1.q", 0.7), ("eq.1.gain", 0), ("eq.1.on", "on"),
        ("eq.2.type", "lowpass"), ("eq.2.freq", 14000), ("eq.2.q", 0.7), ("eq.2.on", "on"),
        ("eq.3.type", "peak"), ("eq.3.freq", 120), ("eq.3.q", 0.9), ("eq.3.gain", 2.5), ("eq.3.on", "on"),
        ("eq.4.type", "peak"), ("eq.4.freq", 450), ("eq.4.q", 1.2), ("eq.4.gain", -2.5), ("eq.4.on", "on"),
        ("eq.5.type", "peak"), ("eq.5.freq", 3000), ("eq.5.q", 0.9), ("eq.5.gain", 3), ("eq.5.on", "on"),
        ("eq.6.type", "highshelf"), ("eq.6.freq", 8000), ("eq.6.q", 0.7), ("eq.6.gain", 2), ("eq.6.on", "on"),
        ("eq.7.on", "off"), ("eq.8.on", "off"), ("eq.9.on", "off"), ("eq.10.on", "off"),
        ("gate.threshold", -48), ("gate.ratio", 2), ("gate.attack", 4), ("gate.release", 150), ("gate.on", "on"),
        ("mic.trim", 5),
    ),
    notes=(
        "Черновик: дикторский акцент низа 120 Гц и чистой середины без гула.",
        "Кнопка голоса или ELECTRIC на панели перепишет профиль заводским пресетом.",
    ),
    draft=True,
    description="Плотный дикторский тембр: тёплый низ 120 Гц, чистая середина, мягкий гейт.",
    tier="dsp_safe",
    builtin=True,
)

STUDIO = Profile(
    name="studio",
    title="Студия",
    items=(
        ("eq.1.type", "highpass"), ("eq.1.freq", 75), ("eq.1.q", 0.7), ("eq.1.gain", 0), ("eq.1.on", "on"),
        ("eq.2.type", "lowpass"), ("eq.2.freq", 18000), ("eq.2.q", 0.7), ("eq.2.on", "on"),
        ("eq.3.type", "peak"), ("eq.3.freq", 280), ("eq.3.q", 1.0), ("eq.3.gain", -1.5), ("eq.3.on", "on"),
        ("eq.4.type", "peak"), ("eq.4.freq", 4500), ("eq.4.q", 0.8), ("eq.4.gain", 1.5), ("eq.4.on", "on"),
        ("eq.5.type", "highshelf"), ("eq.5.freq", 11000), ("eq.5.q", 0.7), ("eq.5.gain", 1.5), ("eq.5.on", "on"),
        ("eq.6.on", "off"), ("eq.7.on", "off"), ("eq.8.on", "off"), ("eq.9.on", "off"), ("eq.10.on", "off"),
        ("gate.threshold", -52), ("gate.ratio", 2), ("gate.attack", 5), ("gate.release", 180), ("gate.on", "on"),
        ("mic.trim", 4),
    ),
    notes=(
        "Черновик: деликатная коррекция с широкой полосой до 18 кГц и мягким экспандером.",
        "Кнопка голоса или ELECTRIC на панели перепишет профиль заводским пресетом.",
    ),
    draft=True,
    description="Естественный ровный голос с деликатной коррекцией и мягким экспандером.",
    tier="dsp_safe",
    builtin=True,
)

PROFILES = {p.name: p for p in (PODCAST, STREAM, RADIO, STUDIO, CLEAN)}
RESERVED_NAMES = frozenset({*PROFILES, "factory"})

VOICE_PRESETS: dict[str, Profile] = {
    p.name: p for p in (
        Profile(
            name="clear",
            title="Обычный голос",
            items=(
                ("autotune.on", "off"), ("pitch.on", "off"), ("vc.on", "off"), ("vcpro.on", "off"),
                ("echo.on", "off"), ("reverb.on", "off"), ("plate.on", "off"), ("freqshift.on", "off"),
            ),
            draft=False,
            description="Отключает все голосовые и пространственные эффекты.",
            tier="dsp_full",
            builtin=True,
        ),
        Profile(
            name="male",
            title="Мужской",
            items=(
                ("autotune.on", "off"), ("vc.on", "off"), ("vcpro.on", "off"), ("echo.on", "off"),
                ("reverb.on", "off"), ("plate.on", "off"), ("freqshift.on", "off"),
                ("pitch.semitones", -3.0), ("pitch.on", "on"),
            ),
            draft=False,
            description="Сдвиг высоты голоса на −3 полутона.",
            tier="dsp_full",
            builtin=True,
        ),
        Profile(
            name="female",
            title="Женский",
            items=(
                ("autotune.on", "off"), ("vc.on", "off"), ("vcpro.on", "off"), ("echo.on", "off"),
                ("reverb.on", "off"), ("plate.on", "off"), ("freqshift.on", "off"),
                ("pitch.semitones", 4.0), ("pitch.on", "on"),
            ),
            draft=False,
            description="Сдвиг высоты голоса на +4 полутона.",
            tier="dsp_full",
            builtin=True,
        ),
        Profile(
            name="robot",
            title="Робот",
            items=(
                ("autotune.on", "off"), ("pitch.on", "off"), ("vc.on", "off"), ("echo.on", "off"),
                ("reverb.on", "off"), ("plate.on", "off"), ("freqshift.on", "off"),
                ("vcpro.pitch", 100), ("vcpro.formant", 75), ("vcpro.on", "on"),
            ),
            draft=False,
            description="Сдвиг формант (высота 100%, форманты 75%).",
            tier="dsp_full",
            builtin=True,
        ),
        Profile(
            name="monster",
            title="Монстр",
            items=(
                ("autotune.on", "off"), ("pitch.on", "off"), ("vc.on", "off"), ("echo.on", "off"),
                ("reverb.on", "off"), ("plate.on", "off"), ("freqshift.on", "off"),
                ("vcpro.pitch", 70), ("vcpro.formant", 65), ("vcpro.on", "on"),
            ),
            draft=False,
            description="Низкий голос (высота 70%, форманты 65%).",
            tier="dsp_full",
            builtin=True,
        ),
        Profile(
            name="baby",
            title="Ребёнок",
            items=(
                ("autotune.on", "off"), ("pitch.on", "off"), ("vc.on", "off"), ("echo.on", "off"),
                ("reverb.on", "off"), ("plate.on", "off"), ("freqshift.on", "off"),
                ("vcpro.pitch", 145), ("vcpro.formant", 145), ("vcpro.on", "on"),
            ),
            draft=False,
            description="Высокий голос (высота 145%, форманты 145%).",
            tier="dsp_full",
            builtin=True,
        ),
        Profile(
            name="elder",
            title="Пожилой",
            items=(
                ("autotune.on", "off"), ("pitch.on", "off"), ("vc.on", "off"), ("echo.on", "off"),
                ("reverb.on", "off"), ("plate.on", "off"), ("freqshift.on", "off"),
                ("vcpro.pitch", 88), ("vcpro.formant", 118), ("vcpro.on", "on"),
            ),
            draft=False,
            description="Пониженная высота и приподнятые форманты (88% / 118%).",
            tier="dsp_full",
            builtin=True,
        ),
        Profile(
            name="hall",
            title="Зал",
            items=(
                ("autotune.on", "off"), ("pitch.on", "off"), ("vc.on", "off"), ("vcpro.on", "off"),
                ("plate.predelay", 18), ("plate.decay", 45), ("plate.wet", 25), ("plate.on", "on"),
            ),
            draft=False,
            description="Лёгкий пластинчатый ревербератор (предзадержка 18 мс, хвост 45%, баланс 25%).",
            tier="dsp_full",
            builtin=True,
        ),
        Profile(
            name="radio_fx",
            title="Рация",
            items=(
                ("autotune.on", "off"), ("pitch.on", "off"), ("vc.on", "off"), ("vcpro.on", "off"),
                ("freqshift.delta", 12), ("freqshift.on", "on"),
                ("echo.delay", 25), ("echo.atten", 3000), ("echo.on", "on"),
            ),
            draft=False,
            description="Лёгкий сдвиг частоты (+12 Гц) и короткое эхо (25 мс).",
            tier="dsp_full",
            builtin=True,
        ),
    )
}

RESERVED_VOICE_NAMES = frozenset(VOICE_PRESETS)


@dataclass(frozen=True)
class Row:
    key: str
    now: str      # сейчас (для людей); «?» — неизвестно
    target: str   # в профиле
    same: bool


def diff(profile: Profile, state: dict[int, Sequence[int]] | None) -> list[Row]:
    """Профиль против снимка {узел: [enable, p1, …]}: по строке на ключ, в порядке профиля."""
    rows = []
    for key, value in profile.items:
        w = W.target(key, value)
        now = W.current(w.param, state)
        rows.append(Row(key, w.param.fmt(now), w.param.fmt(w.value), now == w.value))
    return rows


def lines(profile: Profile) -> list[str]:
    """Профиль для людей: ключ, значение, что это."""
    out = []
    for key, value in profile.items:
        w = W.target(key, value)
        out.append(f"{key:<14} {w.param.fmt(w.value):<14} {w.param.text}")
    return out


# -- пути и проверка имён ---------------------------------------------------------------------------------

def profiles_dir() -> Path:
    """Каталог пользовательских профилей (`$XDG_CONFIG_HOME/opensc3/profiles`)."""
    return C._xdg_dir("XDG_CONFIG_HOME", (".config",)) / "profiles"


def voices_dir() -> Path:
    """Каталог пользовательских голосов (`$XDG_CONFIG_HOME/opensc3/voices`)."""
    return C._xdg_dir("XDG_CONFIG_HOME", (".config",)) / "voices"


def _check_kind(kind: str) -> str:
    if kind not in VALID_KINDS:
        raise ValueError(f"неизвестный тип набора: {kind!r} (ожидалось: {', '.join(VALID_KINDS)})")
    return kind


def _resolve_dir(kind: str, base_dir: Path | None) -> Path:
    _check_kind(kind)
    if base_dir is not None:
        return Path(base_dir)
    return profiles_dir() if kind == "profile" else voices_dir()


def validate_slug(slug: str, *, allow_reserved: bool = True, kind: str = "profile") -> str:
    """Проверяет безопасное имя профиля (`^[a-z0-9][a-z0-9_-]{0,47}$`).

    При `allow_reserved=False` дополнительно отклоняет встроенные имена (`podcast`, `clean`, `factory`),
    а для `kind="voice"` — ещё и имена встроенных голосов (`RESERVED_VOICE_NAMES`).
    """
    if not isinstance(slug, str) or not C.SLUG_RE.match(slug):
        raise ValueError(f"недопустимое имя профиля/голоса: {slug!r}")
    if not allow_reserved:
        if slug in RESERVED_NAMES:
            raise ValueError(f"имя {slug!r} зарезервировано встроенным профилем")
        if kind == "voice" and slug in VOICE_PRESETS:
            raise ValueError(f"имя {slug!r} зарезервировано встроенным голосом")
    return slug


def _profile_path(dir_path: Path, slug: str) -> Path:
    path = dir_path / f"{slug}.toml"
    if path.parent != dir_path:
        raise ValueError(f"недопустимый путь профиля: {slug!r}")
    return path


# -- преобразование сырых значений ------------------------------------------------------------------------

def eq_enable_consistent(param: W.Param, raw: int, nodes: Mapping[int, Sequence[int]]) -> bool:
    """Для включения фильтра EQ проверяет, что частота и Q в этом же слоте находятся в рабочих границах."""
    if param.unit != "on" or raw != 1 or W.NODE_TYPES.get(param.addr) != W.EQ_T or param.idx < 3:
        return True
    vals = nodes.get(param.addr)
    if vals is None or len(vals) < param.idx + 4:
        return False
    f0 = vals[param.idx + 2]
    q = vals[param.idx + 3]
    if any(isinstance(x, bool) or not isinstance(x, int) for x in (f0, q)):
        return False
    return W.EQ_FREQ[0] <= f0 <= W.EQ_FREQ[1] and W.EQ_Q[0] <= q <= W.EQ_Q[1]


def _scalar_raw_to_human(param: W.AnyParam, raw: int) -> int | float | str | None:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    if not param.lo <= raw <= param.hi:
        return None
    if param.unit == "gain":
        if raw <= 0:
            return None
        db = W.q12_db(raw)
        if not math.isfinite(db):
            return None
        short = float(round(db, 1))
        return short if W.q12(short) == raw else float(round(db, 4))
    if param.unit == "eqgain":
        return raw / 256
    if param.unit == "cdb":
        return raw / 100
    if param.unit == "q":
        return raw / 1024
    if param.unit == "st10":
        return raw / 10
    if param.unit in ("hz", "ms", "xratio", "ratio", "pct", "int"):
        return raw
    if param.unit in ("atkey", "atsnap"):
        if not 0 < raw < 128:
            return None
        return chr(raw)
    if param.unit == "on":
        return "on" if raw else "off"
    if param.unit == "eqtype":
        if not 0 <= raw < len(EQ_TYPES):
            return None
        return EQ_TYPES[raw]
    return None


def raw_to_human_value(param: W.AnyParam, raw: int | Sequence[int]) -> object | None:
    """Сырое значение int16 (или кортеж для `GroupParam`) → человеческие единицы с точной обратимостью."""
    if isinstance(param, W.GroupParam):
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)) or len(raw) != param.count:
            return None
        converted: list[int | float] = []
        for elem in raw:
            hv = _scalar_raw_to_human(param, elem)
            if isinstance(hv, bool) or not isinstance(hv, (int, float)):
                return None
            converted.append(hv)
        if any(isinstance(x, float) for x in converted):
            val: object = tuple(float(x) for x in converted)
        else:
            val = tuple(int(x) for x in converted)
        try:
            w = W.target(param.key, val)
        except W.WriteError:
            return None
        return val if w.value == tuple(raw) else None
    if not isinstance(param, W.Param):
        return None
    val = _scalar_raw_to_human(param, raw)
    if val is None:
        return None
    try:
        w = W.target(param.key, val)
    except W.WriteError:
        return None
    return val if w.value == raw else None


# -- сериализация и разбор TOML ---------------------------------------------------------------------------

def _check_clean_text(value: Any, *, field: str, max_len: int) -> str:
    if not isinstance(value, str):
        raise TypeError(f"поле {field!r} должно быть строкой")
    if len(value) > max_len or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"поле {field!r} содержит недопустимые символы или длиннее {max_len}")
    return value


def _check_tier(value: Any) -> str:
    if not isinstance(value, str) or value not in VALID_TIERS:
        raise ValueError(f"недопустимый уровень записи tier: {value!r}")
    return value


def _flatten_items(raw_items: Mapping[str, Any], prefix: str = "") -> list[tuple[str, object]]:
    out: list[tuple[str, object]] = []
    for k, v in raw_items.items():
        if not isinstance(k, str) or not k:
            raise ValueError(f"недопустимый ключ параметра: {k!r}")
        full_key = f"{prefix}.{k}" if prefix else k
        if isinstance(v, Mapping):
            out.extend(_flatten_items(v, full_key))
        else:
            out.append((full_key, v))
    return out


def _validate_items(items: Sequence[tuple[str, object]], *, validate: bool) -> list[tuple[str, object]]:
    if len(items) > MAX_PROFILE_ITEMS:
        raise ValueError(f"слишком много параметров в профиле: {len(items)} > {MAX_PROFILE_ITEMS}")
    seen: set[str] = set()
    result: list[tuple[str, object]] = []
    for key, value in items:
        if not isinstance(key, str) or not key:
            raise ValueError(f"недопустимый ключ параметра: {key!r}")
        if key in seen:
            raise ValueError(f"повторяющийся ключ параметра: {key!r}")
        seen.add(key)
        if isinstance(value, bool):
            if validate:
                w = W.target(key, value)
                if w.param.unit != "on":
                    raise ValueError(f"{key}: булево значение недопустимо")
                norm_val: object = "on" if value else "off"
            else:
                norm_val = value
        elif isinstance(value, (int, float, str)):
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError(f"{key}: ожидалось конечное число")
            if validate:
                W.target(key, value)
            norm_val = value
        elif isinstance(value, (list, tuple)):
            if not value:
                raise ValueError(f"{key}: пустая последовательность недопустима")
            for elem in value:
                if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                    raise TypeError(f"{key}: элементы группы должны быть int или float, получено {type(elem).__name__}")
                if isinstance(elem, float) and not math.isfinite(elem):
                    raise ValueError(f"{key}: ожидалось конечное число")
            if any(type(x) is float for x in value):
                norm_val = tuple(float(x) for x in value)
            else:
                norm_val = tuple(int(x) for x in value)
            if validate:
                W.target(key, norm_val)
        else:
            raise TypeError(f"{key}: неподдерживаемый тип значения {type(value).__name__}")
        result.append((key, norm_val))
    return result


def profile_to_toml(profile: Profile, *, validate: bool = True) -> str:
    """Сериализует профиль в детерминированный TOML."""
    slug = validate_slug(profile.name, allow_reserved=True)
    title = _check_clean_text(profile.title, field="title", max_len=MAX_TITLE_LEN)
    if not title:
        raise ValueError("поле 'title' не должно быть пустым")
    description = _check_clean_text(profile.description, field="description", max_len=MAX_DESCRIPTION_LEN)
    tier = _check_tier(profile.tier)
    if not isinstance(profile.draft, bool):
        raise TypeError("поле 'draft' должно быть булевым")
    notes = tuple(_check_clean_text(n, field="notes", max_len=MAX_DESCRIPTION_LEN) for n in profile.notes)
    clean_items = _validate_items(profile.items, validate=validate)

    out = [
        f"schema_version = {PROFILE_SCHEMA_VERSION}",
        f"name = {C._toml_string(slug)}",
        f"title = {C._toml_string(title)}",
        f"description = {C._toml_string(description)}",
        f"tier = {C._toml_string(tier)}",
        f"draft = {C._toml_value(profile.draft)}",
    ]
    if notes:
        out.append("notes = [")
        for note in notes:
            out.append(f"  {C._toml_string(note)},")
        out.append("]")
    else:
        out.append("notes = []")
    out.append("")
    out.append("[items]")
    for key, value in clean_items:
        out.append(f"{C._toml_string(key)} = {C._toml_value(value)}")
    out.append("")
    return "\n".join(out)


def profile_from_toml(text: str, *, slug_hint: str = "", validate: bool = True) -> Profile:
    """Разбирает TOML в `Profile` со строгой проверкой структуры и белого списка `write.py`."""
    if not isinstance(text, str):
        raise TypeError("ожидался текст TOML")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise ValueError(f"некорректный TOML: {err}") from None
    if not isinstance(data, Mapping):
        raise TypeError("корень TOML должен быть таблицей")

    version = data.get("schema_version", PROFILE_SCHEMA_VERSION)
    if not C._is_int(version) or version != PROFILE_SCHEMA_VERSION:
        raise ValueError(f"неподдерживаемая версия схемы профиля: {version!r}")

    raw_name = data.get("name", slug_hint)
    slug = validate_slug(raw_name, allow_reserved=True)
    raw_title = data.get("title", slug)
    title = _check_clean_text(raw_title, field="title", max_len=MAX_TITLE_LEN)
    if not title:
        raise ValueError("поле 'title' не должно быть пустым")
    description = _check_clean_text(data.get("description", ""), field="description", max_len=MAX_DESCRIPTION_LEN)
    tier = _check_tier(data.get("tier", "dsp_safe"))
    draft = data.get("draft", False)
    if not isinstance(draft, bool):
        raise TypeError("поле 'draft' должно быть булевым")
    raw_notes = data.get("notes", [])
    if not isinstance(raw_notes, list):
        raise TypeError("поле 'notes' должно быть списком строк")
    notes = tuple(_check_clean_text(n, field="notes", max_len=MAX_DESCRIPTION_LEN) for n in raw_notes)

    raw_items = data.get("items")
    if not isinstance(raw_items, Mapping):
        raise TypeError("требуется таблица [items]")
    flat_items = _flatten_items(raw_items)
    clean_items = _validate_items(flat_items, validate=validate)
    return Profile(
        name=slug,
        title=title,
        items=tuple(clean_items),
        notes=notes,
        draft=draft,
        description=description,
        tier=tier,
        builtin=False,
    )


export_toml = profile_to_toml
import_toml = profile_from_toml


# -- CRUD -------------------------------------------------------------------------------------------------

def _scan_user_dir(dir_path: Path, *, kind: str = "profile") -> tuple[list[Profile], dict[str, str]]:
    found: list[Profile] = []
    errors: dict[str, str] = {}
    if not os.path.lexists(dir_path):
        return found, errors
    if dir_path.is_symlink() or not dir_path.is_dir():
        msg = "каталог является симлинком или не каталогом"
        log.warning("пропуск каталога профилей %s: %s", dir_path, msg)
        errors[dir_path.name] = msg
        return found, errors
    for entry in sorted(dir_path.iterdir(), key=lambda p: p.name):
        if entry.suffix != ".toml":
            continue
        if entry.is_symlink():
            msg = "симлинк запрещён"
            log.warning("пропуск %s: %s", entry, msg)
            errors[entry.name] = msg
            continue
        try:
            slug = validate_slug(entry.stem, allow_reserved=False, kind=kind)
            text = C._read_regular_text(entry, max_bytes=MAX_PROFILE_BYTES)
            prof = profile_from_toml(text, slug_hint=slug, validate=True)
            if prof.name != slug:
                raise ValueError(f"имя внутри файла ({prof.name!r}) не совпадает с именем файла ({slug!r})")
            found.append(prof)
        except (OSError, ValueError, TypeError, UnicodeDecodeError, W.WriteError) as err:
            msg = str(err)
            log.warning("пропуск повреждённого файла %s: %s", entry, msg)
            errors[entry.name] = msg
    return found, errors


def list_profiles(
    base_dir: Path | None = None,
    *,
    kind: str = "profile",
    factory_profile: Profile | None = None,
) -> list[Profile]:
    """Возвращает встроенные профили, необязательный `factory_profile` и валидные пользовательские TOML."""
    dir_path = _resolve_dir(kind, base_dir)
    out: list[Profile] = []
    if kind == "profile":
        out.extend(PROFILES.values())
    if factory_profile is not None:
        out.append(factory_profile)
    user_profiles, _errors = _scan_user_dir(dir_path, kind=kind)
    out.extend(user_profiles)
    return out


def list_voice_presets(base_dir: Path | None = None) -> list[Profile]:
    """Возвращает встроенные пресеты голосов (`VOICE_PRESETS`) и пользовательские TOML-голоса."""
    dir_path = _resolve_dir("voice", base_dir)
    out: list[Profile] = list(VOICE_PRESETS.values())
    user_voices, _errors = _scan_user_dir(dir_path, kind="voice")
    out.extend(user_voices)
    return out


def load_voice_preset(slug: str, base_dir: Path | None = None) -> Profile:
    """Загружает встроенный или пользовательский пресет голоса по имени."""
    valid_slug = validate_slug(slug, allow_reserved=True)
    if valid_slug in VOICE_PRESETS:
        return VOICE_PRESETS[valid_slug]
    return load_profile(valid_slug, base_dir=base_dir, kind="voice")


def list_profile_errors(base_dir: Path | None = None, *, kind: str = "profile") -> dict[str, str]:
    """Возвращает словарь `{имя_файла: причина}` для пропущенных повреждённых или небезопасных TOML."""
    dir_path = _resolve_dir(kind, base_dir)
    _found, errors = _scan_user_dir(dir_path, kind=kind)
    return errors


def load_profile(
    slug: str,
    base_dir: Path | None = None,
    *,
    kind: str = "profile",
    factory_profile: Profile | None = None,
) -> Profile:
    """Загружает встроенный, `factory` или пользовательский профиль/голос по имени."""
    dir_path = _resolve_dir(kind, base_dir)
    valid_slug = validate_slug(slug, allow_reserved=True)
    if kind == "profile" and valid_slug in PROFILES:
        return PROFILES[valid_slug]
    if valid_slug == "factory" and factory_profile is not None:
        return factory_profile
    if valid_slug in RESERVED_NAMES:
        raise FileNotFoundError(f"встроенный профиль {valid_slug!r} недоступен")
    if dir_path.is_symlink():
        raise ValueError(f"отказ читать из каталога-симлинка: {dir_path}")
    path = _profile_path(dir_path, valid_slug)
    text = C._read_regular_text(path, max_bytes=MAX_PROFILE_BYTES)
    prof = profile_from_toml(text, slug_hint=valid_slug, validate=True)
    if prof.name != valid_slug:
        raise ValueError(f"имя внутри файла ({prof.name!r}) не совпадает с запрошенным ({valid_slug!r})")
    return prof


def save_profile(
    profile: Profile,
    base_dir: Path | None = None,
    *,
    kind: str = "profile",
    validate: bool = True,
) -> Path:
    """Сохраняет пользовательский профиль или голос атомарно (`0o600`), защищая встроенные имена."""
    dir_path = _resolve_dir(kind, base_dir)
    slug = validate_slug(profile.name, allow_reserved=False, kind=kind)
    text = profile_to_toml(profile, validate=validate)
    path = _profile_path(dir_path, slug)
    return C._atomic_write_text(path, text, backup=False, max_backup_bytes=MAX_PROFILE_BYTES)


def delete_profile(slug: str, base_dir: Path | None = None, *, kind: str = "profile") -> None:
    """Удаляет пользовательский профиль/голос, отклоняя встроенные имена и симлинки."""
    dir_path = _resolve_dir(kind, base_dir)
    valid_slug = validate_slug(slug, allow_reserved=False, kind=kind)
    if dir_path.is_symlink():
        raise ValueError(f"отказ удалять из каталога-симлинка: {dir_path}")
    path = _profile_path(dir_path, valid_slug)
    if path.is_symlink():
        raise ValueError(f"отказ удалять симлинк: {path}")
    if not path.exists():
        raise FileNotFoundError(f"профиль не найден: {valid_slug!r}")
    if not path.is_file():
        raise ValueError(f"не обычный файл: {path}")
    path.unlink()


def duplicate_profile(
    src_slug: str,
    new_slug: str,
    new_title: str | None = None,
    base_dir: Path | None = None,
    *,
    kind: str = "profile",
    factory_profile: Profile | None = None,
) -> Profile:
    """Копирует существующий профиль или голос под новым безопасным именем."""
    if kind == "voice":
        src = load_voice_preset(src_slug, base_dir=base_dir)
    else:
        src = load_profile(src_slug, base_dir=base_dir, kind=kind, factory_profile=factory_profile)
    dst_slug = validate_slug(new_slug, allow_reserved=False, kind=kind)
    if new_title is not None:
        title = new_title
    else:
        suffix = " (копия)"
        title = f"{src.title[: MAX_TITLE_LEN - len(suffix)].rstrip()}{suffix}"
    copy = Profile(
        name=dst_slug,
        title=title,
        items=src.items,
        notes=src.notes,
        draft=src.draft,
        description=src.description,
        tier=src.tier,
        builtin=False,
    )
    save_profile(copy, base_dir=base_dir, kind=kind, validate=True)
    return copy


def update_profile_metadata(
    slug: str,
    *,
    title: str | None = None,
    description: str | None = None,
    notes: Sequence[str] | None = None,
    base_dir: Path | None = None,
    kind: str = "profile",
) -> Profile:
    """Обновляет заголовок, описание и/или заметки пользовательского профиля или голоса атомарно."""
    dir_path = _resolve_dir(kind, base_dir)
    valid_slug = validate_slug(slug, allow_reserved=False, kind=kind)
    existing = load_profile(valid_slug, base_dir=dir_path, kind=kind)
    if title is None:
        new_title = existing.title
    else:
        new_title = _check_clean_text(title, field="title", max_len=MAX_TITLE_LEN)
        if not new_title.strip():
            raise ValueError("поле 'title' не должно быть пустым")
    new_desc = existing.description if description is None else _check_clean_text(
        description, field="description", max_len=MAX_DESCRIPTION_LEN
    )
    if notes is None:
        new_notes = existing.notes
    else:
        if not isinstance(notes, Sequence) or isinstance(notes, (str, bytes, bytearray)):
            raise TypeError("поле 'notes' должно быть списком строк")
        new_notes = tuple(_check_clean_text(n, field="notes", max_len=MAX_DESCRIPTION_LEN) for n in notes)
    updated = Profile(
        name=existing.name,
        title=new_title,
        items=existing.items,
        notes=new_notes,
        draft=existing.draft,
        description=new_desc,
        tier=existing.tier,
        builtin=False,
    )
    save_profile(updated, base_dir=dir_path, kind=kind, validate=True)
    return updated


def rename_profile(
    old_slug: str,
    new_slug: str,
    *,
    new_title: str | None = None,
    base_dir: Path | None = None,
    kind: str = "profile",
) -> Profile:
    """Переименовывает пользовательский профиль или голос: сначала атомарно пишет новый файл, затем удаляет старый."""
    dir_path = _resolve_dir(kind, base_dir)
    src_slug = validate_slug(old_slug, allow_reserved=False, kind=kind)
    dst_slug = validate_slug(new_slug, allow_reserved=False, kind=kind)
    if src_slug == dst_slug:
        raise ValueError(f"новое имя совпадает с текущим: {dst_slug!r}")
    if dir_path.is_symlink():
        raise ValueError(f"отказ переименовывать в каталоге-симлинке: {dir_path}")
    existing = load_profile(src_slug, base_dir=dir_path, kind=kind)
    dst_path = _profile_path(dir_path, dst_slug)
    if os.path.lexists(dst_path):
        raise FileExistsError(f"профиль {dst_slug!r} уже существует")
    if new_title is None:
        title = existing.title
    else:
        title = _check_clean_text(new_title, field="title", max_len=MAX_TITLE_LEN)
        if not title.strip():
            raise ValueError("поле 'title' не должно быть пустым")
    renamed = Profile(
        name=dst_slug,
        title=title,
        items=existing.items,
        notes=existing.notes,
        draft=existing.draft,
        description=existing.description,
        tier=existing.tier,
        builtin=False,
    )
    save_profile(renamed, base_dir=dir_path, kind=kind, validate=True)
    delete_profile(src_slug, base_dir=dir_path, kind=kind)
    return renamed


def snapshot_to_profile(
    slug: str,
    title: str,
    nodes: dict[int, Sequence[int]],
    *,
    keys: Sequence[str] | None = None,
    kind: str = "profile",
    notes: Sequence[str] = (),
    description: str = "",
    tier: str = "dsp_safe",
) -> Profile:
    """Преобразует снимок узлов `{addr: values}` в `Profile` через белый список `write.py`."""
    _check_kind(kind)
    valid_slug = validate_slug(slug, allow_reserved=True)
    valid_title = _check_clean_text(title, field="title", max_len=MAX_TITLE_LEN)
    if not valid_title:
        raise ValueError("поле 'title' не должно быть пустым")
    valid_desc = _check_clean_text(description, field="description", max_len=MAX_DESCRIPTION_LEN)
    valid_tier = _check_tier(tier)
    valid_notes = tuple(_check_clean_text(n, field="notes", max_len=MAX_DESCRIPTION_LEN) for n in notes)

    if keys is not None:
        params: list[W.AnyParam] = []
        for k in keys:
            p = W.BY_KEY.get(k)
            if p is None:
                raise W.WriteError(f"«{k}» писать нельзя: нет в белом списке (sc3 params)")
            params.append(p)
    elif kind == "profile":
        if valid_tier == "dsp_full":
            params = [p for p in W.PARAMS if p.tier in VALID_TIERS]
        else:
            params = [p for p in W.PARAMS if p.addr in _PROFILE_DEFAULT_ADDRS]
    else:
        params = [p for p in W.PARAMS if VOICE_NODE_MIN <= p.addr <= VOICE_NODE_MAX]

    items: list[tuple[str, object]] = []
    for p in params:
        vals = nodes.get(p.addr)
        if not isinstance(vals, Sequence) or isinstance(vals, (str, bytes, bytearray)):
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
            if not eq_enable_consistent(p, raw, nodes):
                continue
            raw_val = raw
        human_val = raw_to_human_value(p, raw_val)
        if human_val is not None:
            items.append((p.key, human_val))

    return Profile(
        name=valid_slug,
        title=valid_title,
        items=tuple(items),
        notes=valid_notes,
        draft=False,
        description=valid_desc,
        tier=valid_tier,
        builtin=False,
    )
