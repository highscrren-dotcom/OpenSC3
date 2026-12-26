"""Запись в SC3 (этап 3+, docs/WRITE.md) — единственное место, где собираются кадры с LEN > 0 (кроме имён 0x80).

Кадр записи — один параметр узла (`LEN = 3`: `A5 5A <узел> 03 <idx> <int16 LE> 16`) или группа DRC (`LEN = 5/7`:
2 или 3 слова int16 LE). Белый список — данные (`PARAMS`) с двумя уровнями допуска:
- `dsp_safe` (Tier 1, по умолчанию в `plan_write`/`apply`): `0xA2` (вкл., pregain, фильтры EQ), `0x82` (шумодав),
  `0xAC` (поправка MIC), `0xAE` (поправка LINE IN);
- `dsp_full` (Tier 2): голоса, автотюн, эхо, ревербераторы, сдвиг частоты, подавление завязки, музыкальные/мониторные/
  записные EQ, DRC, поправки маршрутизации (`0xA7`–`0xAB`, `0xAD`, `0xAF`, `0xB0`).
Уровень `off` запрещает любую запись. `check_frame` (protocol.py) сверяется с белым списком последним рубежом перед USB,
а запреты protocol.py (блоки системы с громкостью `0x07`, `0x8C`, `0x90`, `0xA3`, `0xA4`, `0xB1`–`0xB5`, ползунок `0xB6`,
`0x11`, `0xFB`–`0xFF`, всё выше `0xB6`, `idx = 0xFF`) действуют независимо от него.

`plan_write` — кадры и описание без отправки (сухой прогон). `apply` — отправка с защитами:
1. уровень допуска (`allowed_tier`), эфир OFF и AcpGuard (в эфире и при неизвестном эфире — ни одного кадра), затем verify();
2. типы узлов с устройства (`0x80`, индекс 0) совпадают с ожидаемыми — адреса не уехали;
3. снимок «до» (включая узлы взаимоисключения): откат обязан быть возможен (исходные значения — в белом списке),
   а включённый фильтр EQ ни на одном шаге — ни записи, ни отката — не остаётся с частотой или Q, равными 0;
4. проверка бюджета CPU/RAM по `0x02` при включении узлов или полос EQ;
5. кадры записи — по одному, не чаще раза в 0,5 с, без повторов; перед каждым — снова эфир; после — подтверждение
   и чтение назад; не сошлось — откат всего записанного в обратном порядке и ошибка;
6. каждое действие — в журнал; `undo_writes` по журналу возвращает исходные значения последнего сеанса.
Запись живёт до отключения питания: полный сброс — выдернуть USB (вне эфира).
"""
from __future__ import annotations

import contextlib
import itertools
import json
import math
import os
import stat
import struct
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from . import protocol as P
from .guard import MIN_INTERVAL_FLOOR
from .layouts import AUTOTUNE_KEYS, EQ_TYPES, q12_db
from .layouts import query as parse_query
from .model import Live

WRITE_INTERVAL = 0.5  # не больше одного кадра записи за 0,5 с (та же нагрузка, что у лёгкого опроса, решение 9)
MAX_WRITES = 128      # кадров записи за сеанс; больше — ошибка в плане, а не профиль

# Уровни допуска записи (Track 2B): "off" запрещает всё, "dsp_safe" — Tier 1, "dsp_full" — Tier 1 + Tier 2.
TIERS: dict[str, int] = {"off": 0, "dsp_safe": 1, "dsp_full": 2}

# Узлы — по графу звука SDK (docs/WRITE.md, «Где что стоит»).
# Tier 1 (`dsp_safe`):
MIC_TRIM = 0xAC    # сухой голос в запись/USB — после ползунка (громкость ADC1 0x07); в наушники не идёт
LINE_TRIM = 0xAE   # «музыка» (Line In) в запись
VOICE_EQ = 0xA2    # EQ сухого голоса, до ответвления в запись
GATE = 0x82        # шумодав микрофона (экспандер) — первый в цепочке микрофона

# Tier 2 (`dsp_full`):
MUSIC_GATE = 0x81
FREQ_SHIFTER = 0x83
HOWLING = 0x84
PITCH = 0x85
AUTOTUNE = 0x86
VC = 0x87
VC_PRO = 0x88
ECHO = 0x89
REVERB = 0x8A
PLATE_REVERB = 0x8B
DRC_MUSIC = 0x9D
DRC_MON = 0x9E
DRC_REC = 0x9F
MUSIC_EQ1 = 0xA0
MUSIC_EQ2 = 0xA1
MON_EQ = 0xA5
REC_EQ = 0xA6
MUSIC_TRIM = 0xA7
MON_MIC_TRIM = 0xA8
MON_ECHO_TRIM = 0xA9
MON_REVERB_TRIM = 0xAA
MON_MASTER_TRIM = 0xAB
FX_TRIM = 0xAD
PAD_TRIM = 0xAF
USB_MASTER_TRIM = 0xB0

# Типы узлов SDK MVsilicon BP10 (communication.c) и их длины в словах.
AUTOTUNE_T = 0
DRC_T = 2
ECHO_T = 3
EQ_T = 4
EXPANDER_T = 5
FREQ_SHIFTER_T = 6
HOWLING_T = 7
PITCH_T = 9
REVERB_T = 10
VC_T = 14
GAIN_T = 15
PLATE_REVERB_T = 17
VC_PRO_T = 19

NODE_TYPES = {
    MUSIC_GATE: EXPANDER_T, GATE: EXPANDER_T,
    FREQ_SHIFTER: FREQ_SHIFTER_T, HOWLING: HOWLING_T,
    PITCH: PITCH_T, AUTOTUNE: AUTOTUNE_T,
    VC: VC_T, VC_PRO: VC_PRO_T,
    ECHO: ECHO_T, REVERB: REVERB_T, PLATE_REVERB: PLATE_REVERB_T,
    DRC_MUSIC: DRC_T, DRC_MON: DRC_T, DRC_REC: DRC_T,
    MUSIC_EQ1: EQ_T, MUSIC_EQ2: EQ_T, VOICE_EQ: EQ_T, MON_EQ: EQ_T, REC_EQ: EQ_T,
    MUSIC_TRIM: GAIN_T, MON_MIC_TRIM: GAIN_T, MON_ECHO_TRIM: GAIN_T,
    MON_REVERB_TRIM: GAIN_T, MON_MASTER_TRIM: GAIN_T,
    MIC_TRIM: GAIN_T, FX_TRIM: GAIN_T, LINE_TRIM: GAIN_T, PAD_TRIM: GAIN_T, USB_MASTER_TRIM: GAIN_T,
}
NODE_LEN = {
    AUTOTUNE_T: 4, DRC_T: 19, ECHO_T: 6, EQ_T: 53, EXPANDER_T: 5,
    FREQ_SHIFTER_T: 2, HOWLING_T: 2, PITCH_T: 2, REVERB_T: 7,
    VC_T: 3, GAIN_T: 3, PLATE_REVERB_T: 8, VC_PRO_T: 3,
}
# Группы DRC: индекс группы в кадре записи -> (смещение в ответе чтения, число слов).
DRC_GROUPS: dict[int, tuple[int, int]] = {
    3: (3, 2),    # q
    4: (5, 3),    # threshold
    5: (8, 3),    # ratio
    6: (11, 3),   # attack
    7: (14, 3),   # release
    8: (17, 2),   # pregain
}

Q12_ONE = 4096
TRIM_DB = (-20.0, 10.0)      # дальше 0xB0 добавляет +5 дБ, а лимитера до USB нет — выше +10 дБ пики срежутся
TRIM_SAFE_DB = (-20.0, 6.0)  # мониторные шины и общий мастер USB (0xB0) ограничены +6 дБ
EQ_PREGAIN_RAW = (-3072, 1536)  # −12…+6 дБ в Q8.8
EQ_FREQ, EQ_Q = (20, 20000), (307, 8192)  # у включённого фильтра; 0 — только у выключенного (пустой слот)

AT_KEYS = "aAbBCdDeEFgGX"
AT_KEY_CODES = frozenset(ord(c) for c in AT_KEYS)
AT_SNAPS = "nul"
AT_SNAP_CODES = frozenset(ord(c) for c in AT_SNAPS)

# Взаимоисключение: автотюн нельзя держать одновременно со сдвигом высоты / изменением голоса.
MUTEX_GROUPS: dict[str, tuple[str, ...]] = {
    "autotune.on": ("pitch.on", "vc.on", "vcpro.on"),
    "pitch.on": ("autotune.on",),
    "vc.on": ("autotune.on",),
    "vcpro.on": ("autotune.on",),
}

# Оценка стоимости включения узлов для сторожа бюджета DSP (чтение 0x02).
EQ_BAND_CPU_COST = 0.5
CPU_COSTS: dict[int, float] = {
    MUSIC_GATE: 1.0, GATE: 1.0,
    FREQ_SHIFTER: 1.5, HOWLING: 1.5,
    PITCH: 4.0, AUTOTUNE: 7.0,
    VC: 3.0, VC_PRO: 3.0,
    ECHO: 2.0, REVERB: 8.0, PLATE_REVERB: 8.0,
    DRC_MUSIC: 2.5, DRC_MON: 2.5, DRC_REC: 2.5,
}
RAM_COSTS: dict[int, float] = {
    PITCH: 40.0, AUTOTUNE: 33.0,
    ECHO: 10.0, REVERB: 16.0, PLATE_REVERB: 16.0,
}
HEAVY_FX = frozenset((PITCH, AUTOTUNE, VC, VC_PRO, ECHO, REVERB, PLATE_REVERB))


class WriteError(P.ProtocolError):
    """Запись не прошла или не начата. `left` — что осталось записанным (откат не удался); пусто — всё вернули.
    `rolled` — откат уже сделан тем, кто бросил ошибку."""

    def __init__(self, msg: str, left: Sequence[Write] = (), rolled: bool = False):
        super().__init__(msg)
        self.left, self.rolled = list(left), rolled


class WriteRefused(Exception):
    """Эфир или правило 4: к SC3 сейчас нельзя. `done` — что успели записать до отказа (вернуть — после эфира)."""

    def __init__(self, msg: str, done: Sequence[Done] = ()):
        super().__init__(msg)
        self.done = list(done)


# -- единицы ----------------------------------------------------------------------------------------------

def _num(v) -> float:
    if isinstance(v, bool):
        raise TypeError("ждали число")
    x = float(v.replace(",", ".")) if isinstance(v, str) else float(v)
    if not math.isfinite(x):
        raise ValueError("ждали конечное число")
    return x


def _int(v) -> int:
    x = _num(v)
    if x != int(x):
        raise ValueError("ждали целое")
    return int(x)


def _on(v) -> int:
    if isinstance(v, bool):
        return int(v)
    t = str(v).strip().lower()
    if t in ("1", "on", "вкл", "да"):
        return 1
    if t in ("0", "off", "выкл", "нет"):
        return 0
    raise ValueError("ждали on/off")


def _eqtype(v) -> int:
    t = str(v).strip().lower()
    if t not in EQ_TYPES:
        raise ValueError(f"тип фильтра — один из: {', '.join(EQ_TYPES)}")
    return EQ_TYPES.index(t)


def q12(db: float) -> int:
    """дБ → усиление Q12 (4096 = 0 дБ)."""
    return round(Q12_ONE * 10 ** (db / 20))


def _at_code(v, chars: str, label: str) -> int:
    if isinstance(v, bool):
        raise TypeError(f"ждали {label}")
    if isinstance(v, str):
        if len(v) == 1 and v in chars:
            return ord(v)
        raise ValueError(f"ждали один из символов: {chars}")
    code = _int(v)
    if code not in {ord(c) for c in chars}:
        raise ValueError(f"недопустимый код {label}: {code}")
    return code


TO_RAW: dict[str, Callable[[object], int]] = {
    "gain": lambda v: q12(_num(v)),            # дБ → Q12
    "eqgain": lambda v: round(_num(v) * 256),  # дБ → Q8.8
    "cdb": lambda v: round(_num(v) * 100),     # дБ → сотые дБ
    "q": lambda v: round(_num(v) * 1024),      # Q → Q6.10
    "st10": lambda v: round(_num(v) * 10),     # полутоны → 0,1 полутона
    "hz": _int, "ms": _int, "xratio": _int, "ratio": _int, "pct": _int, "int": _int,
    "on": _on, "eqtype": _eqtype,
    "atkey": lambda v: _at_code(v, AT_KEYS, "тональность"),
    "atsnap": lambda v: _at_code(v, AT_SNAPS, "привязка"),
}


def _f(x: float, nd: int = 1, sign: bool = True) -> str:
    if round(x, nd) == 0:
        x = 0.0
    return (f"{x:+.{nd}f}" if sign else f"{x:.{nd}f}").replace(".", ",").replace("-", "−")


def human(unit: str, raw: int | Sequence[int] | None) -> str:
    """Сырое значение → для людей: «+1,0 дБ», «80 Гц», «Q 0,71», «вкл.»; None — «?»."""
    if raw is None:
        return "?"
    if isinstance(raw, (tuple, list)):
        return "(" + ", ".join(human(unit, x) for x in raw) + ")"
    if unit == "gain":
        db = q12_db(raw)
        return "−∞ дБ" if db == -math.inf else f"{_f(db)} дБ"
    if unit in ("eqgain", "cdb"):
        return f"{_f(raw / (256 if unit == 'eqgain' else 100))} дБ"
    if unit == "q":
        return f"Q {_f(raw / 1024, 2, sign=False)}"
    if unit == "st10":
        return f"{_f(raw / 10)} пт"
    if unit == "eqtype":
        return EQ_TYPES[raw] if 0 <= raw < len(EQ_TYPES) else f"тип {raw}"
    if unit == "atkey":
        if raw in AT_KEY_CODES:
            ch = chr(raw)
            return f"{ch} ({AUTOTUNE_KEYS.get(ch, ch)})"
        return f"?({raw})"
    if unit == "atsnap":
        return chr(raw) if raw in AT_SNAP_CODES else f"?({raw})"
    return {"hz": f"{raw} Гц", "ms": f"{raw} мс", "xratio": f"1:{raw} ниже порога", "ratio": f"{raw}:1",
            "pct": f"{raw}%", "int": str(raw), "on": "вкл." if raw else "выкл."}.get(unit, str(raw))


# -- белый список -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Param:
    """Что можно писать: узел `addr`, индекс `idx` в кадре записи — он же место в ответе чтения `[enable, p1, …]`
    (0 — включение узла). `lo`/`hi` — границы сырого значения, включительно."""
    key: str
    addr: int
    idx: int
    lo: int
    hi: int
    unit: str
    text: str
    tier: str = "dsp_safe"
    allowed: frozenset[int] | None = None

    def fmt(self, raw: int | Sequence[int] | None) -> str:
        return human(self.unit, raw)


@dataclass(frozen=True)
class GroupParam:
    """Групповой параметр DRC: узел `addr`, индекс группы `idx` (LEN = 1 + 2 * count), срез `offset..offset+count`
    в ответе чтения. `lo`/`hi` — границы каждого слова int16, включительно."""
    key: str
    addr: int
    idx: int
    offset: int
    count: int
    lo: int
    hi: int
    unit: str
    text: str
    tier: str = "dsp_full"
    allowed: frozenset[int] | None = None

    def fmt(self, raw: int | Sequence[int] | None) -> str:
        return human(self.unit, raw)


AnyParam = Param | GroupParam
WriteValue = int | tuple[int, ...]


def _scalar_ok(p: AnyParam, v: int) -> bool:
    return p.lo <= v <= p.hi and (p.allowed is None or v in p.allowed)


def _value_ok(p: AnyParam, value: WriteValue) -> bool:
    if isinstance(p, GroupParam):
        return (isinstance(value, tuple) and len(value) == p.count
                and all(not isinstance(x, bool) and isinstance(x, int) and _scalar_ok(p, x) for x in value))
    return not isinstance(value, bool) and isinstance(value, int) and _scalar_ok(p, value)


def _eq(prefix: str, addr: int, what: str, tier: str = "dsp_safe") -> list[Param]:
    """EQ (10 фильтров): вкл. узла (0), предусиление −12…+6 дБ (1) и фильтры 3…52 (вкл., тип, частота, Q, усиление).
    Число фильтров (индекс 2) устройство считает само — только чтение."""
    out = [
        Param(f"{prefix}.on", addr, 0, 0, 1, "on", f"{what}: вкл./выкл.", tier=tier),
        Param(f"{prefix}.pregain", addr, 1, EQ_PREGAIN_RAW[0], EQ_PREGAIN_RAW[1], "eqgain",
              f"{what}: предусиление (−12…+6 дБ)", tier=tier),
    ]
    for n in range(1, 11):
        i = 3 + 5 * (n - 1)
        out += [
            Param(f"{prefix}.{n}.on", addr, i, 0, 1, "on", f"{what}, фильтр {n}: вкл./выкл.", tier=tier),
            Param(f"{prefix}.{n}.type", addr, i + 1, 0, len(EQ_TYPES) - 1, "eqtype", f"{what}, фильтр {n}: тип", tier=tier),
            Param(f"{prefix}.{n}.freq", addr, i + 2, 0, EQ_FREQ[1], "hz",
                  f"{what}, фильтр {n}: частота ({EQ_FREQ[0]}…{EQ_FREQ[1]}; 0 — пустой слот)", tier=tier),
            Param(f"{prefix}.{n}.q", addr, i + 3, 0, EQ_Q[1], "q",
                  f"{what}, фильтр {n}: Q (0,3…8; 0 — пустой слот)", tier=tier),
            Param(f"{prefix}.{n}.gain", addr, i + 4, -3840, 3840, "eqgain",
                  f"{what}, фильтр {n}: усиление (±15 дБ)", tier=tier),
        ]
    return out


def _gate(prefix: str, addr: int, what: str, tier: str = "dsp_safe") -> list[Param]:
    return [
        Param(f"{prefix}.on", addr, 0, 0, 1, "on", f"{what} (экспандер): вкл./выкл.", tier=tier),
        Param(f"{prefix}.threshold", addr, 1, -8000, -2000, "cdb", f"{what}: порог", tier=tier),
        Param(f"{prefix}.ratio", addr, 2, 1, 10, "xratio", f"{what}: степень ниже порога", tier=tier),
        Param(f"{prefix}.attack", addr, 3, 1, 100, "ms", f"{what}: атака", tier=tier),
        Param(f"{prefix}.release", addr, 4, 10, 2000, "ms", f"{what}: спад", tier=tier),
    ]


def _drc(prefix: str, addr: int, what: str, tier: str = "dsp_full") -> list[AnyParam]:
    return [
        Param(f"{prefix}.on", addr, 0, 0, 1, "on", f"{what}: вкл./выкл.", tier=tier),
        Param(f"{prefix}.fc", addr, 1, 0, 20000, "hz", f"{what}: частота раздела", tier=tier),
        Param(f"{prefix}.mode", addr, 2, 0, 4, "int", f"{what}: режим", tier=tier),
        GroupParam(f"{prefix}.q", addr, 3, 3, 2, 307, 8192, "q", f"{what}: Q фильтров (2 слова)", tier=tier),
        GroupParam(f"{prefix}.threshold", addr, 4, 5, 3, -8000, 0, "cdb", f"{what}: порог (3 полосы)", tier=tier),
        GroupParam(f"{prefix}.ratio", addr, 5, 8, 3, 1, 100, "ratio", f"{what}: степень сжатия (3 полосы)", tier=tier),
        GroupParam(f"{prefix}.attack", addr, 6, 11, 3, 1, 500, "ms", f"{what}: атака (3 полосы)", tier=tier),
        GroupParam(f"{prefix}.release", addr, 7, 14, 3, 10, 2000, "ms", f"{what}: спад (3 полосы)", tier=tier),
        GroupParam(f"{prefix}.pregain", addr, 8, 17, 2, 0, 8192, "gain", f"{what}: предусиление (2 слова, до +6 дБ)", tier=tier),
    ]


PARAMS: tuple[AnyParam, ...] = (
    # Tier 1 (`dsp_safe`):
    Param("mic.trim", MIC_TRIM, 2, q12(TRIM_DB[0]), q12(TRIM_DB[1]), "gain",
          "поправка MIC в ПК после ползунка", tier="dsp_safe"),
    Param("line.trim", LINE_TRIM, 2, q12(TRIM_DB[0]), q12(TRIM_DB[1]), "gain",
          "поправка LINE IN в ПК после ползунка", tier="dsp_safe"),
    *_eq("eq", VOICE_EQ, "EQ голоса", tier="dsp_safe"),
    *_gate("gate", GATE, "шумодав микрофона", tier="dsp_safe"),
    # Tier 2 (`dsp_full`) — голос и автотюн:
    Param("pitch.on", PITCH, 0, 0, 1, "on", "сдвиг высоты: вкл./выкл.", tier="dsp_full"),
    Param("pitch.semitones", PITCH, 1, -120, 120, "st10", "сдвиг высоты: полутоны (±12)", tier="dsp_full"),
    Param("autotune.on", AUTOTUNE, 0, 0, 1, "on", "автотюн: вкл./выкл.", tier="dsp_full"),
    Param("autotune.key", AUTOTUNE, 1, min(AT_KEY_CODES), max(AT_KEY_CODES), "atkey",
          "автотюн: тональность", tier="dsp_full", allowed=AT_KEY_CODES),
    Param("autotune.snap", AUTOTUNE, 2, min(AT_SNAP_CODES), max(AT_SNAP_CODES), "atsnap",
          "автотюн: привязка (n/u/l)", tier="dsp_full", allowed=AT_SNAP_CODES),
    Param("autotune.accuracy", AUTOTUNE, 3, 0, 10, "int", "автотюн: точность (0…10)", tier="dsp_full"),
    Param("vc.on", VC, 0, 0, 1, "on", "изменение голоса: вкл./выкл.", tier="dsp_full"),
    Param("vc.pitch", VC, 1, 50, 200, "pct", "изменение голоса: высота", tier="dsp_full"),
    Param("vc.formant", VC, 2, 50, 200, "pct", "изменение голоса: форманты", tier="dsp_full"),
    Param("vcpro.on", VC_PRO, 0, 0, 1, "on", "изменение голоса Pro: вкл./выкл.", tier="dsp_full"),
    Param("vcpro.pitch", VC_PRO, 1, 50, 200, "pct", "изменение голоса Pro: высота", tier="dsp_full"),
    Param("vcpro.formant", VC_PRO, 2, 50, 200, "pct", "изменение голоса Pro: форманты", tier="dsp_full"),
    Param("echo.on", ECHO, 0, 0, 1, "on", "эхо: вкл./выкл.", tier="dsp_full"),
    Param("echo.fc", ECHO, 1, 0, 20000, "hz", "эхо: срез ВЧ", tier="dsp_full"),
    Param("echo.atten", ECHO, 2, 0, 32767, "int", "эхо: затухание", tier="dsp_full"),
    Param("echo.delay", ECHO, 3, 0, 500, "ms", "эхо: задержка (до 500 мс)", tier="dsp_full"),
    Param("echo.direct", ECHO, 4, 0, 1, "on", "эхо: прямой сигнал", tier="dsp_full"),
    Param("echo.max_delay", ECHO, 5, 0, 500, "ms", "эхо: макс. задержка (защита SRAM, до 500 мс)", tier="dsp_full"),
    Param("reverb.on", REVERB, 0, 0, 1, "on", "ревербератор: вкл./выкл.", tier="dsp_full"),
    Param("reverb.dry", REVERB, 1, 0, 200, "pct", "ревербератор: сухой", tier="dsp_full"),
    Param("reverb.wet", REVERB, 2, 0, 200, "pct", "ревербератор: обработанный", tier="dsp_full"),
    Param("reverb.width", REVERB, 3, 0, 100, "pct", "ревербератор: ширина", tier="dsp_full"),
    Param("reverb.room", REVERB, 4, 0, 100, "pct", "ревербератор: комната", tier="dsp_full"),
    Param("reverb.damp", REVERB, 5, 0, 100, "pct", "ревербератор: демпфирование", tier="dsp_full"),
    Param("reverb.mono", REVERB, 6, 0, 1, "on", "ревербератор: моно", tier="dsp_full"),
    Param("plate.on", PLATE_REVERB, 0, 0, 1, "on", "пластинчатый ревербератор: вкл./выкл.", tier="dsp_full"),
    Param("plate.highcut", PLATE_REVERB, 1, 0, 20000, "hz", "пластинчатый ревербератор: срез ВЧ", tier="dsp_full"),
    Param("plate.mod", PLATE_REVERB, 2, 0, 100, "pct", "пластинчатый ревербератор: модуляция", tier="dsp_full"),
    Param("plate.predelay", PLATE_REVERB, 3, 0, 200, "ms", "пластинчатый ревербератор: предзадержка", tier="dsp_full"),
    Param("plate.diffusion", PLATE_REVERB, 4, 0, 100, "pct", "пластинчатый ревербератор: диффузия", tier="dsp_full"),
    Param("plate.decay", PLATE_REVERB, 5, 0, 100, "pct", "пластинчатый ревербератор: затухание", tier="dsp_full"),
    Param("plate.damp", PLATE_REVERB, 6, 0, 100, "pct", "пластинчатый ревербератор: демпфирование", tier="dsp_full"),
    Param("plate.wet", PLATE_REVERB, 7, 0, 200, "pct", "пластинчатый ревербератор: баланс", tier="dsp_full"),
    Param("freqshift.on", FREQ_SHIFTER, 0, 0, 1, "on", "сдвиг частоты: вкл./выкл.", tier="dsp_full"),
    Param("freqshift.delta", FREQ_SHIFTER, 1, -100, 100, "hz", "сдвиг частоты: сдвиг (±100 Гц)", tier="dsp_full"),
    Param("howling.on", HOWLING, 0, 0, 1, "on", "подавление завязки: вкл./выкл.", tier="dsp_full"),
    Param("howling.mode", HOWLING, 1, 0, 2, "int", "подавление завязки: режим (0…2)", tier="dsp_full"),
    # Tier 2 (`dsp_full`) — монитор, музыка и маршрутизация:
    *_eq("mon_eq", MON_EQ, "EQ монитора", tier="dsp_full"),
    *_eq("rec_eq", REC_EQ, "EQ записи", tier="dsp_full"),
    *_eq("music_eq1", MUSIC_EQ1, "EQ музыки 1", tier="dsp_full"),
    *_eq("music_eq2", MUSIC_EQ2, "EQ музыки 2", tier="dsp_full"),
    *_gate("music_gate", MUSIC_GATE, "шумодав музыки", tier="dsp_full"),
    Param("music.trim", MUSIC_TRIM, 2, q12(TRIM_DB[0]), q12(TRIM_DB[1]), "gain", "поправка музыки", tier="dsp_full"),
    Param("mon.mic_trim", MON_MIC_TRIM, 2, q12(TRIM_SAFE_DB[0]), q12(TRIM_SAFE_DB[1]), "gain",
          "поправка микрофона в мониторе (до +6 дБ)", tier="dsp_full"),
    Param("mon.echo_trim", MON_ECHO_TRIM, 2, q12(TRIM_SAFE_DB[0]), q12(TRIM_SAFE_DB[1]), "gain",
          "поправка эхо в мониторе (до +6 дБ)", tier="dsp_full"),
    Param("mon.reverb_trim", MON_REVERB_TRIM, 2, q12(TRIM_SAFE_DB[0]), q12(TRIM_SAFE_DB[1]), "gain",
          "поправка ревербератора в мониторе (до +6 дБ)", tier="dsp_full"),
    Param("mon.master_trim", MON_MASTER_TRIM, 2, q12(TRIM_SAFE_DB[0]), q12(TRIM_SAFE_DB[1]), "gain",
          "мастер монитора (до +6 дБ)", tier="dsp_full"),
    Param("fx.trim", FX_TRIM, 2, q12(TRIM_DB[0]), q12(TRIM_DB[1]), "gain", "поправка эффектов FX", tier="dsp_full"),
    Param("pad.trim", PAD_TRIM, 2, q12(TRIM_DB[0]), q12(TRIM_DB[1]), "gain", "поправка пэдов", tier="dsp_full"),
    Param("usb.master_trim", USB_MASTER_TRIM, 2, q12(TRIM_SAFE_DB[0]), q12(TRIM_SAFE_DB[1]), "gain",
          "мастер USB (до +6 дБ)", tier="dsp_full"),
    *_drc("drc_music", DRC_MUSIC, "DRC музыки", tier="dsp_full"),
    *_drc("drc_mon", DRC_MON, "DRC монитора", tier="dsp_full"),
    *_drc("drc_rec", DRC_REC, "DRC записи", tier="dsp_full"),
)
BY_KEY = {p.key: p for p in PARAMS}
BY_SLOT = {(p.addr, p.idx): p for p in PARAMS}


def _check_tier(allowed_tier: str, params: Iterable[AnyParam]) -> None:
    if allowed_tier not in TIERS:
        raise WriteError(f"неизвестный уровень записи: {allowed_tier!r}")
    lvl = TIERS[allowed_tier]
    if lvl == 0:
        raise WriteError("запись в SC3 выключена (уровень off)")
    for p in params:
        need = TIERS.get(p.tier, 99)
        if need > lvl:
            raise WriteError(f"{p.key}: требует уровень {p.tier}, а разрешён {allowed_tier}")


def check_write_frame(ctrl: int, idx: int, values: tuple[int, ...]) -> None:
    """Для `check_frame`: кадр записи — параметр (LEN 3) или группа DRC (LEN 5/7) из белого списка."""
    p = BY_SLOT.get((ctrl, idx))
    if p is None:
        raise P.ProtocolError(f"запись {ctrl:#04x}[{idx}] не в белом списке")
    if isinstance(p, GroupParam):
        if NODE_TYPES.get(ctrl) != DRC_T or DRC_GROUPS.get(idx) != (p.offset, p.count):
            raise P.ProtocolError(f"запись группы {p.key}: запрещённый узел/индекс {ctrl:#04x}[{idx}]")
        if len(values) != p.count:
            raise P.ProtocolError(f"запись {p.key}: {len(values)} слов, а нужно {p.count}")
        for v in values:
            if not _scalar_ok(p, v):
                raise P.ProtocolError(f"запись {p.key}: слово {v} вне {p.lo}…{p.hi}")
    else:
        if len(values) != 1:
            raise P.ProtocolError(f"запись {p.key}: {len(values)} слов, а нужно 1")
        if not _scalar_ok(p, values[0]):
            raise P.ProtocolError(f"запись {p.key} = {values[0]}: вне {p.lo}…{p.hi}")


def write_frame(p: AnyParam, value: WriteValue) -> bytes:
    """Кадр записи параметра или группы DRC: `A5 5A <узел> <len> <idx> <int16 LE…> 16` (через protocol.frame)."""
    if not _value_ok(p, value):
        raise WriteError(f"{p.key} = {value!r}: вне {p.lo}…{p.hi}")
    if isinstance(p, GroupParam):
        assert isinstance(value, tuple)
        body = bytes([p.idx]) + struct.pack(f"<{p.count}h", *value)
    else:
        assert isinstance(value, int)
        body = bytes([p.idx]) + struct.pack("<h", value)
    return P.frame(p.addr, body)


# -- план -------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Write:
    """Один кадр записи. `before` — что было (снимок; None — неизвестно); `expect` — писать, только если сейчас так
    (откат по журналу: значение с тех пор не меняли)."""
    param: AnyParam
    value: WriteValue
    before: WriteValue | None = None
    expect: WriteValue | None = None

    @property
    def frame(self) -> bytes:
        return write_frame(self.param, self.value)

    def hex(self) -> str:
        """Кадр записи для показа (сухой прогон)."""
        return self.frame.hex(" ")

    def undo(self) -> Write:
        if self.before is None:
            raise WriteError(f"{self.param.key}: исходное значение неизвестно — откатить нечем")
        return Write(self.param, self.before, before=self.value)

    def describe(self) -> str:
        p = self.param
        was = f"{p.fmt(self.before)} → " if self.before is not None else ""
        return f"{p.key:<14} {p.addr:#04x}[{p.idx:>2}]  {was + p.fmt(self.value):<24} {self.frame.hex(' ')}"


def _check_eq_value(p: AnyParam, raw: WriteValue) -> None:
    """Для EQ: 0 допустим (пустой слот), промежуточные 1…19 Гц и 1…306 Q — нет."""
    if isinstance(p, GroupParam) or NODE_TYPES.get(p.addr) != EQ_T or p.idx < 3:
        return
    assert isinstance(raw, int)
    if p.unit == "hz" and 0 < raw < EQ_FREQ[0]:
        raise WriteError(f"{p.key} = {raw}: допустимо 0 (пустой слот) или {EQ_FREQ[0]}…{EQ_FREQ[1]} Гц")
    if p.unit == "q" and 0 < raw < EQ_Q[0]:
        raise WriteError(f"{p.key} = {raw / 1024:.2f}: допустимо 0 (пустой слот) или 0,3…8")


def target(key: str, value) -> Write:
    """Ключ белого списка и значение в единицах для людей → кадр записи. Чужое и вне границ — WriteError до USB."""
    p = BY_KEY.get(key)
    if p is None:
        raise WriteError(f"«{key}» писать нельзя: нет в белом списке (sc3 params)")
    if isinstance(p, GroupParam):
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise WriteError(f"{key} = {value!r}: ждали последовательность из {p.count} значений")
        if len(value) != p.count:
            raise WriteError(f"{key} = {value!r}: ждали {p.count} значений, получили {len(value)}")
        raw_list: list[int] = []
        for elem in value:
            try:
                rv = TO_RAW[p.unit](elem)
            except (ValueError, TypeError, OverflowError) as e:
                raise WriteError(f"{key} = {value!r}: {e}") from None
            if not _scalar_ok(p, rv):
                raise WriteError(f"{key} = {elem}: вне {human(p.unit, p.lo)} … {human(p.unit, p.hi)}")
            raw_list.append(rv)
        return Write(p, tuple(raw_list))
    try:
        raw = TO_RAW[p.unit](value)
    except (ValueError, TypeError, OverflowError) as e:
        raise WriteError(f"{key} = {value!r}: {e}") from None
    if not _scalar_ok(p, raw):
        raise WriteError(f"{key} = {value}: вне {p.fmt(p.lo)} … {p.fmt(p.hi)}")
    _check_eq_value(p, raw)
    return Write(p, raw)


def current(p: AnyParam, state: dict[int, Sequence[int]] | None) -> WriteValue | None:
    """Значение параметра в снимке {узел: [enable, p1, …]}; None — узла нет или он короче, чем нужно."""
    vals = (state or {}).get(p.addr)
    if vals is None:
        return None
    if isinstance(p, GroupParam):
        end = p.offset + p.count
        return tuple(vals[p.offset:end]) if len(vals) >= end else None
    return vals[p.idx] if len(vals) > p.idx else None


def state_from_dump(dump: dict) -> dict[int, list[int]]:
    """Снимок из дампа `sc3 dump` (JSON): {узел: значения} — для сухого прогона без обращения к SC3."""
    return {int(a, 16): list(n["values"]) for a, n in (dump.get("nodes") or {}).items() if n.get("values")}


def _eq_slot(p: AnyParam) -> int | None:
    """Номер фильтра EQ (0…9), к которому относится параметр, или None."""
    return (p.idx - 3) // 5 if not isinstance(p, GroupParam) and NODE_TYPES.get(p.addr) == EQ_T and p.idx >= 3 else None


def _on_param(addr: int, slot: int) -> Param:
    p = BY_SLOT[(addr, 3 + 5 * slot)]
    assert isinstance(p, Param)
    return p


def order(writes: Iterable[Write], state: dict[int, Sequence[int]] | None = None) -> tuple[list[Write], list[Write]]:
    """План по снимку: (что писать по порядку, что пропущено). Повторы ключа — последнее значение; «уже так» —
    вон; `expect` не сошёлся — в пропущенные. Взаимоисключающие эффекты выключаются ДО включения нового.
    Внутри узла выключения — первыми, включения — последними; фильтр EQ, который сейчас включён и меняется,
    на время правки (тип/нули/некорректное состояние) выключается. Без снимка — только порядок, без «до» и скобок."""
    last: dict[str, Write] = {}
    for w in writes:
        last.pop(w.param.key, None)
        last[w.param.key] = w
    # Явный конфликт в одном запросе (например, autotune.on=1 и pitch.on=1) — ошибка до USB.
    for key, peers in MUTEX_GROUPS.items():
        if key in last and last[key].value == 1:
            for peer in peers:
                if peer in last and last[peer].value == 1:
                    raise WriteError(f"нельзя одновременно включить {key} и {peer}")
    todo: list[Write] = []
    skipped: list[Write] = []
    for w in last.values():
        now = current(w.param, state) if state is not None else None
        if state is not None and now is None:
            raise WriteError(f"{w.param.key}: узла {w.param.addr:#04x} нет в снимке — не пишу")
        if now is not None and now == w.value:
            continue
        if w.expect is not None and now is not None and now != w.expect:
            skipped.append(replace(w, before=now))
            continue
        todo.append(replace(w, before=now))
    keys = {w.param.key for w in todo}
    if state is not None:
        # Взаимоисключение: выключить конфликтующие эффекты, если они сейчас включены.
        for w in list(todo):
            if w.param.key in MUTEX_GROUPS and w.value == 1:
                for peer in MUTEX_GROUPS[w.param.key]:
                    if peer in keys:
                        continue
                    peer_p = BY_KEY[peer]
                    if current(peer_p, state) == 1:
                        todo.append(Write(peer_p, 0, before=1))
                        keys.add(peer)
        # Скобки выкл./вкл. там, где прошивка требует переинициализации.
        slots = {(w.param.addr, s) for w in todo if (s := _eq_slot(w.param)) is not None and w.param.unit != "on"}
        for addr, slot in sorted(slots):
            on = _on_param(addr, slot)
            if on.key in keys or current(on, state) != 1:
                continue
            vals = state[addr]
            base = 3 + 5 * slot
            _en, _t, f0, q, _g = vals[base: base + 5]
            slot_ws = [w for w in todo if w.param.addr == addr and _eq_slot(w.param) == slot]
            needs_bracket = (
                not (EQ_FREQ[0] <= f0 <= EQ_FREQ[1] and EQ_Q[0] <= q <= EQ_Q[1])
                or any(w.param.unit == "eqtype" for w in slot_ws)
                or any(w.param.unit in ("hz", "q") and w.value == 0 for w in slot_ws)
            )
            if needs_bracket:
                todo += [Write(on, 0, before=1), Write(on, 1, before=0)]
        for gprefix in ("gate", "music_gate"):
            if f"{gprefix}.release" in keys and f"{gprefix}.on" not in keys and current(BY_KEY[f"{gprefix}.on"], state) == 1:
                gon = BY_KEY[f"{gprefix}.on"]
                todo += [Write(gon, 0, before=1), Write(gon, 1, before=0)]
    # Выключения взаимоисключающих узлов ставим в самое начало плана (до включения нового эффекта).
    enabling = {w.param.key for w in todo if w.param.key in MUTEX_GROUPS and w.value == 1}
    mutex_peer_keys = {peer for k in enabling for peer in MUTEX_GROUPS[k]}
    mutex_offs = [w for w in todo if w.param.key in mutex_peer_keys and w.param.unit == "on" and w.value == 0]
    mutex_off_keys = {w.param.key for w in mutex_offs}
    rest = [w for w in todo if w.param.key not in mutex_off_keys]
    out: list[Write] = list(mutex_offs)
    for addr in dict.fromkeys(w.param.addr for w in rest):
        ws = [w for w in rest if w.param.addr == addr]
        out += [w for w in ws if w.param.unit == "on" and w.value == 0]
        out += [w for w in ws if w.param.unit != "on"]
        out += [w for w in ws if w.param.unit == "on" and w.value != 0]
    return out, skipped


def check_undo(plan: Sequence[Write]) -> None:
    """Писать только то, что можно вернуть: исходное значение известно и само лежит в белом списке."""
    for w in plan:
        if w.before is None:
            raise WriteError(f"{w.param.key}: исходное значение неизвестно — без снимка не пишу")
        if not _value_ok(w.param, w.before):
            raise WriteError(f"{w.param.key}: исходное {w.before} вне белого списка — вернуть не смогу, не пишу")


def check_filters(plan: Sequence[Write], state: dict[int, Sequence[int]]) -> None:
    """Ни на одном шаге записи и отката включённый фильтр EQ не остаётся с частотой вне 20…20000 Гц или Q вне
    0,3…8; промежуточные значения 1…19 Гц и 1…306 Q запрещены и у выключенного фильтра (только 0 — пустой слот)."""
    sim = {a: list(v) for a, v in state.items()}

    def step(w: Write) -> None:
        _check_eq_value(w.param, w.value)
        if isinstance(w.param, GroupParam):
            assert isinstance(w.value, tuple)
            if w.param.addr in sim:
                sim[w.param.addr][w.param.offset: w.param.offset + w.param.count] = list(w.value)
            return
        assert isinstance(w.value, int)
        sim[w.param.addr][w.param.idx] = w.value
        slot = _eq_slot(w.param)
        if slot is None:
            return
        en, _t, f0, q, _g = sim[w.param.addr][3 + 5 * slot: 8 + 5 * slot]
        if (0 < f0 < EQ_FREQ[0]) or (0 < q < EQ_Q[0]):
            raise WriteError(f"фильтр {slot + 1} узла {w.param.addr:#04x}: частота {f0} и Q {q / 1024:.2f} "
                             f"после «{w.param.key}» вне рабочего диапазона (допустим только 0 для пустого слота)")
        if en and not (EQ_FREQ[0] <= f0 <= EQ_FREQ[1] and EQ_Q[0] <= q <= EQ_Q[1]):
            raise WriteError(f"фильтр {slot + 1} узла {w.param.addr:#04x} включён с частотой {f0} и Q {q / 1024:.2f}"
                             f" после «{w.param.key}» — сначала частота и Q, потом включение; не пишу")

    for w in plan:
        step(w)
    for w in reversed(plan):
        step(w.undo())


def _is_eq_band_on(p: AnyParam) -> bool:
    return (not isinstance(p, GroupParam) and NODE_TYPES.get(p.addr) == EQ_T
            and p.idx >= 3 and (p.idx - 3) % 5 == 0)


def _is_eq_master_on(p: AnyParam) -> bool:
    return not isinstance(p, GroupParam) and NODE_TYPES.get(p.addr) == EQ_T and p.idx == 0


def _eq_enabled_bands(addr: int, state: dict[int, Sequence[int]] | None) -> int:
    vals = (state or {}).get(addr)
    if not vals:
        return 0
    return sum(1 for n in range(10) if (idx := 3 + 5 * n) < len(vals) and vals[idx] == 1)


def _eq_final_enabled_bands(addr: int, state: dict[int, Sequence[int]], last: dict[str, Write]) -> int:
    vals = state.get(addr)
    if not vals:
        return 0
    count = 0
    for n in range(10):
        idx = 3 + 5 * n
        if idx >= len(vals):
            break
        p = BY_SLOT.get((addr, idx))
        val = last[p.key].value if p is not None and p.key in last else vals[idx]
        if val == 1:
            count += 1
    return count


def _needs_budget_check(writes: Sequence[Write], state: dict[int, Sequence[int]] | None = None) -> bool:
    for w in writes:
        if w.param.unit == "on" and w.value == 1:
            if w.param.addr in CPU_COSTS and w.param.idx == 0:
                return True
            if _is_eq_band_on(w.param):
                return True
            if _is_eq_master_on(w.param) and state is not None:
                was = w.before if w.before is not None else current(w.param, state)
                if was == 0 and _eq_enabled_bands(w.param.addr, state) > 0:
                    return True
    return False


def estimate_budget(targets: Iterable[Write] | Iterable[tuple[str, object]],
                    state: dict[int, Sequence[int]] | None,
                    query_dict: dict) -> tuple[float, float]:
    """Оценка `(cpu_pct, ram_pct)` после применения `targets` относительно `query_dict` (из `layouts.query`)."""
    cpu_mhz = query_dict.get("cpu_mhz") or 0
    ram_max = query_dict.get("ram_max_kb") or 0
    base_cpu = (query_dict.get("mcps", 0) / cpu_mhz) * 100.0 if cpu_mhz else 0.0
    base_ram_kb = float(query_dict.get("ram_kb", 0))
    cpu_delta = 0.0
    ram_delta_kb = 0.0
    # Дедупликация по ключу (последнее значение побеждает).
    last: dict[str, Write] = {}
    for item in targets:
        w = item if isinstance(item, Write) else target(*item)
        last[w.param.key] = w
    # Учитываем авто-выключение взаимоисключающих узлов при наличии снимка.
    if state is not None:
        for w in list(last.values()):
            if w.param.key in MUTEX_GROUPS and w.value == 1:
                for peer in MUTEX_GROUPS[w.param.key]:
                    if peer not in last and current(BY_KEY[peer], state) == 1:
                        last[peer] = Write(BY_KEY[peer], 0, before=1)
    # При переключении мастер-выключателя EQ (0 -> 1 или 1 -> 0) считаем полосы по узлу целиком без двойного счёта.
    eq_master_addrs: set[int] = set()
    if state is not None:
        for w in last.values():
            if not _is_eq_master_on(w.param):
                continue
            was = current(w.param, state)
            if w.value == 1 and was == 0:
                eq_master_addrs.add(w.param.addr)
                cpu_delta += _eq_final_enabled_bands(w.param.addr, state, last) * EQ_BAND_CPU_COST
            elif w.value == 0 and was == 1:
                eq_master_addrs.add(w.param.addr)
                cpu_delta -= _eq_enabled_bands(w.param.addr, state) * EQ_BAND_CPU_COST
    for w in last.values():
        was = current(w.param, state) if state is not None else None
        if _is_eq_band_on(w.param):
            if w.param.addr in eq_master_addrs:
                continue
            if w.value == 1 and was != 1:
                cpu_delta += EQ_BAND_CPU_COST
            elif w.value == 0 and was == 1:
                cpu_delta -= EQ_BAND_CPU_COST
        elif not isinstance(w.param, GroupParam) and w.param.idx == 0 and w.param.addr in CPU_COSTS:
            if w.value == 1 and was != 1:
                cpu_delta += CPU_COSTS[w.param.addr]
                ram_delta_kb += RAM_COSTS.get(w.param.addr, 0.0)
            elif w.value == 0 and was == 1:
                cpu_delta -= CPU_COSTS[w.param.addr]
                ram_delta_kb -= RAM_COSTS.get(w.param.addr, 0.0)
    est_cpu = max(0.0, base_cpu + cpu_delta)
    est_ram = max(0.0, ((base_ram_kb + ram_delta_kb) / ram_max) * 100.0) if ram_max else 0.0
    return est_cpu, est_ram


@dataclass(frozen=True)
class Plan:
    writes: list[Write]   # по порядку; с «до», если был снимок
    skipped: list[Write]  # не пишем: значение с тех пор меняли (откат по журналу)
    targets: list[Write]  # что просили (apply пересчитает план по свежему снимку)

    def lines(self) -> list[str]:
        out = [w.describe() for w in self.writes]
        out += [f"{w.param.key:<14} пропуск: сейчас {w.param.fmt(w.before)}, а сеанс оставил "
                f"{w.param.fmt(w.expect)} — меняли с панели?" for w in self.skipped]
        return out


def plan_write(items: Iterable[tuple[str, object]] | Iterable[Write],
               state: dict[int, Sequence[int]] | None = None,
               *, allowed_tier: str = "dsp_safe") -> Plan:
    """Сухой прогон: (ключ, значение) или готовые Write → план с кадрами. Ничего не шлёт. Со снимком — с «до»,
    без «уже так» и с проверками: уровень допуска, откат возможен, включённый фильтр EQ всегда настоящий."""
    if allowed_tier not in TIERS:
        raise WriteError(f"неизвестный уровень записи: {allowed_tier!r}")
    if TIERS[allowed_tier] == 0:
        raise WriteError("запись в SC3 выключена (уровень off)")
    targets = [x if isinstance(x, Write) else target(*x) for x in items]
    _check_tier(allowed_tier, [w.param for w in targets])
    for w in targets:  # готовые Write (откат по журналу) — тоже в границах белого списка, до первого кадра
        if not _value_ok(w.param, w.value):
            raise WriteError(f"{w.param.key} = {w.value!r}: вне {w.param.lo}…{w.param.hi} — не пишу")
        _check_eq_value(w.param, w.value)
    writes, skipped = order(targets, state)
    _check_tier(allowed_tier, [w.param for w in writes])
    if len(writes) > MAX_WRITES:
        raise WriteError(f"кадров записи {len(writes)} > {MAX_WRITES} — это не профиль, а ошибка")
    if state is not None:
        check_undo(writes)
        check_filters(writes, state)
    return Plan(writes, skipped, targets)


# -- журнал -----------------------------------------------------------------------------------------------

_SESSIONS = itertools.count(1)
MAX_JOURNAL_BYTES = 4 * 1024 * 1024
ROTATE_JOURNAL_BYTES = 2 * 1024 * 1024
ROTATE_KEEP_SESSIONS = 50
ROTATE_KEEP_BYTES = 512 * 1024


def default_journal() -> Path:
    env = os.environ.get("XDG_STATE_HOME")
    base = Path(env) if env and os.path.isabs(env) else Path.home() / ".local" / "state"
    return base / "opensc3" / "writes.jsonl"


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


def _read_tail_bytes(path: Path, max_bytes: int) -> tuple[bytes, bool] | None:
    """Читает до `max_bytes` с хвоста обычного файла без следования по симлинкам."""
    if path.is_symlink() or path.parent.is_symlink():
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        truncated = False
        if st.st_size > max_bytes:
            os.lseek(fd, st.st_size - max_bytes, os.SEEK_SET)
            truncated = True
        raw = bytearray()
        remaining = max_bytes
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            raw.extend(chunk)
            remaining -= len(chunk)
    except OSError:
        return None
    finally:
        os.close(fd)
    if truncated:
        nl = raw.find(b"\n")
        if nl < 0:
            return b"", True
        del raw[: nl + 1]
    return bytes(raw), truncated


def _select_recent_session_lines(raw_lines: list[bytes], keep_sessions: int, keep_bytes: int) -> bytes:
    parsed: list[tuple[bytes, str | None]] = []
    first_idx: dict[str, int] = {}
    for idx, raw_ln in enumerate(raw_lines):
        sid: str | None = None
        try:
            obj = json.loads(raw_ln.decode("utf-8", errors="replace"))
        except ValueError:
            obj = None
        if isinstance(obj, dict) and isinstance(obj.get("session"), str):
            sid = obj["session"]
            first_idx.setdefault(sid, idx)
        parsed.append((raw_ln, sid))
    session_order: list[str] = []
    session_set: set[str] = set()
    for _raw_ln, sid in reversed(parsed):
        if sid is None or sid in session_set:
            continue
        session_set.add(sid)
        session_order.append(sid)
        if len(session_order) >= keep_sessions:
            break
    if not session_order:
        return b""
    suffix = [0] * (len(parsed) + 1)
    for i in range(len(parsed) - 1, -1, -1):
        suffix[i] = suffix[i + 1] + len(parsed[i][0]) + 1
    kept_sids = list(session_order)
    while len(kept_sids) > 1:
        cut = min(first_idx[s] for s in kept_sids)
        if suffix[cut] <= keep_bytes:
            return b"".join(ln + b"\n" for ln, _ in parsed[cut:])
        kept_sids.pop()
    cut = first_idx[kept_sids[0]]
    tail_lines = [ln + b"\n" for ln, _ in parsed[cut:]]
    if suffix[cut] <= keep_bytes:
        return b"".join(tail_lines)
    out: list[bytes] = []
    total = 0
    for ln in reversed(tail_lines):
        if total + len(ln) > keep_bytes:
            break
        out.append(ln)
        total += len(ln)
    out.reverse()
    return b"".join(out)


class Journal:
    """Журнал записанного, строки JSON. На каждый кадр — «намерение» (`intent`, до отправки) и итог (`write` или
    `rollback`, с чтением назад); в конце удачного сеанса — `end`. `undoes` — сеанс, который этот сеанс отменяет
    (`sc3 undo`). Файл открывается на дозапись до первого кадра (`open`): не открылся — к SC3 не идём. Без файла —
    только в памяти."""

    def __init__(self, path: Path | None = None, what: str = "", undoes: str | None = None, clock=time.time):
        self.path, self.what, self.undoes, self.clock = path, what, undoes, clock
        self.entries: list[dict] = []
        self.session = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}-{next(_SESSIONS)}"
        self.fh = None
        self.broken = ""  # почему файл перестал дописываться посреди сеанса (строки остаются в памяти)

    def _rotate_if_needed(self) -> None:
        if self.path is None or not os.path.lexists(self.path):
            return
        st = os.lstat(self.path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size <= ROTATE_JOURNAL_BYTES:
            return
        backup = self.path.with_name(f"{self.path.name}.1")
        if os.path.lexists(backup):
            bst = os.lstat(backup)
            if stat.S_ISLNK(bst.st_mode) or not stat.S_ISREG(bst.st_mode):
                raise OSError(f"резервный файл журнала — симлинк или не обычный файл: {backup}")
        res = _read_tail_bytes(self.path, MAX_JOURNAL_BYTES)
        if res is None:
            raise OSError(f"не удалось прочитать журнал для ротации: {self.path}")
        raw_bytes, _truncated = res
        kept = _select_recent_session_lines(raw_bytes.splitlines(), ROTATE_KEEP_SESSIONS, ROTATE_KEEP_BYTES)
        old_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        old_fd = os.open(self.path, old_flags)
        try:
            ost = os.fstat(old_fd)
            if not stat.S_ISREG(ost.st_mode):
                raise OSError(f"журнал — не обычный файл: {self.path}")
            if (stat.S_IMODE(ost.st_mode) & 0o077) and ost.st_uid == os.getuid():
                os.fchmod(old_fd, 0o600)
        finally:
            os.close(old_fd)
        parent = self.path.parent
        fd, tmp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=parent)
        tmp_path = Path(tmp_name)
        tmp_bak: Path | None = None
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(kept)
                fh.flush()
                os.fsync(fh.fileno())
            if os.path.lexists(backup):
                bst = os.lstat(backup)
                if stat.S_ISLNK(bst.st_mode) or not stat.S_ISREG(bst.st_mode):
                    raise OSError(f"резервный файл журнала — симлинк или не обычный файл: {backup}")
            if self.path.is_symlink():
                raise OSError(f"отказ ротировать симлинк журнала: {self.path}")
            cand_bak = parent / f".{self.path.name}.{os.getpid()}.{time.monotonic_ns()}.bak.tmp"
            try:
                os.link(self.path, cand_bak, follow_symlinks=False)
            except OSError:
                os.replace(self.path, backup)
                try:
                    os.replace(tmp_path, self.path)
                except BaseException:
                    with contextlib.suppress(OSError):
                        os.replace(backup, self.path)
                    raise
            else:
                tmp_bak = cand_bak
                os.replace(tmp_bak, backup)
                tmp_bak = None
                if self.path.is_symlink():
                    raise OSError(f"отказ заменить симлинк журнала: {self.path}")
                os.replace(tmp_path, self.path)
            tmp_path = None
            _fsync_dir(parent)
        finally:
            if tmp_bak is not None:
                with contextlib.suppress(OSError):
                    tmp_bak.unlink()
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink()

    def open(self) -> None:
        if self.path is None or self.fh is not None:
            return
        try:
            parent = self.path.parent
            if os.path.lexists(parent):
                pst = os.lstat(parent)
                if stat.S_ISLNK(pst.st_mode) or not stat.S_ISDIR(pst.st_mode):
                    raise OSError(f"каталог журнала — симлинк или не каталог: {parent}")
                if (stat.S_IMODE(pst.st_mode) & 0o077) and pst.st_uid == os.getuid():
                    os.chmod(parent, 0o700)
            else:
                parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.chmod(parent, 0o700)
            self._rotate_if_needed()
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
            fd = os.open(self.path, flags, 0o600)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise OSError(f"журнал — не обычный файл: {self.path}")
                if (stat.S_IMODE(st.st_mode) & 0o077) and st.st_uid == os.getuid():
                    os.fchmod(fd, 0o600)
                self.fh = os.fdopen(fd, "a", encoding="utf-8")
            except BaseException:
                os.close(fd)
                raise
        except OSError as e:
            raise WriteError(f"журнал {self.path} не открыть ({e}) — без журнала не пишу") from None

    def close(self) -> None:
        if self.fh is not None:
            try:
                self.fh.close()
            except OSError as err:
                self.broken = str(err)
            finally:
                self.fh = None

    def intent(self, phase: str, w: Write) -> dict:
        """Перед кадром: что и поверх чего собираемся записать. Для кадров сеанса строка обязана лечь в файл —
        иначе WriteError до отправки; для отката — нет (откат важнее журнала)."""
        return self._put({"op": "intent", "phase": phase, "key": w.param.key, "addr": w.param.addr,
                          "idx": w.param.idx, "before": w.before, "value": w.value}, strict=phase == "write")

    def add(self, op: str, w: Write, ack: bool, back: WriteValue | None) -> dict:
        """Итог кадра: `op` write — кадр сеанса, rollback — кадр отката после сбоя."""
        return self._put({"op": op, "key": w.param.key, "addr": w.param.addr, "idx": w.param.idx,
                          "before": w.before, "value": w.value, "ack": ack, "readback": back, "ok": back == w.value})

    def end(self) -> dict:
        """Сеанс прошёл до конца: всё записано и сверено."""
        return self._put({"op": "end"})

    def _put(self, e: dict, strict: bool = False) -> dict:
        e = {"time": round(self.clock(), 3), "session": self.session, "what": self.what,
             **({"undoes": self.undoes} if self.undoes else {}), **e}
        self.entries.append(e)
        if self.fh is not None:
            try:
                self.fh.write(json.dumps(e, ensure_ascii=False) + "\n")
                self.fh.flush()
                if strict:
                    os.fsync(self.fh.fileno())
            except OSError as err:
                self.broken = str(err)
                if strict:
                    raise WriteError(f"журнал перестал дописываться ({err}) — дальше не пишу") from None
        return e


def _read_journal_rows(path: Path) -> list[dict]:
    res = _read_tail_bytes(path, MAX_JOURNAL_BYTES)
    if res is None:
        return []
    raw_bytes, _truncated = res
    lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
    rows = []
    for ln in lines:  # битые строки (обрыв записи, правка руками) — мимо
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("session"), str):
            rows.append(r)
    return rows


def list_sessions(path: Path | None = None, limit: int = 20) -> list[dict]:
    """Сводка сеансов журнала от новых к старым (пусто — журнала нет или `limit <= 0`).

    Каждый элемент: `session`, `time`, `what`, `undoes`, `writes`, `rollbacks`, `ended`, `keys`, `count`
    (число уникальных параметров в `keys`)."""
    if limit <= 0:
        return []
    rows = _read_journal_rows(default_journal() if path is None else path)
    if not rows:
        return []
    sessions: dict[str, dict] = {}
    seen_keys: dict[str, set[str]] = {}
    for r in rows:
        sid = r["session"]
        raw_t = r.get("time")
        ts = float(raw_t) if isinstance(raw_t, (int, float)) and not isinstance(raw_t, bool) and math.isfinite(raw_t) else 0.0
        undoes = r.get("undoes") if isinstance(r.get("undoes"), str) and r.get("undoes") else None
        entry = sessions.get(sid)
        if entry is None:
            entry = {
                "session": sid,
                "time": ts,
                "what": str(r.get("what", "?")),
                "undoes": undoes,
                "writes": 0,
                "rollbacks": 0,
                "ended": False,
                "keys": [],
                "count": 0,
            }
            sessions[sid] = entry
            seen_keys[sid] = set()
        elif entry["undoes"] is None and undoes is not None:
            entry["undoes"] = undoes
        op = r.get("op")
        if op == "write":
            entry["writes"] += 1
        elif op == "rollback":
            entry["rollbacks"] += 1
        elif op == "end":
            entry["ended"] = True
        if op in ("intent", "write") and isinstance(r.get("key"), str):
            key = r["key"]
            if key not in seen_keys[sid]:
                seen_keys[sid].add(key)
                entry["keys"].append(key)
    for entry in sessions.values():
        entry["count"] = len(entry["keys"])
    return list(reversed(list(sessions.values())))[:limit]


def last_session_with_pending(path: Path) -> tuple[list[dict], list[list[dict]]]:
    """Последний сеанс для отката + список прерванных попыток отката (`undoes=S`, без `end`), которые
    шли после него (от старых к новым). Неудачные полностью откаченные сеансы без `undoes` и `end` пропускаются,
    чтобы не скрывать более ранний зафиксированный сеанс."""
    rows = _read_journal_rows(path)
    sessions = [r["session"] for r in rows if r.get("op") in ("intent", "write")]
    if not sessions:
        return [], []
    order_rev = list(dict.fromkeys(reversed(sessions)))
    session: str | None = order_rev[0]
    seen: set[str] = set()
    pending_undos: list[list[dict]] = []
    first_candidate: list[dict] = []
    while session is not None and session not in seen:
        seen.add(session)
        mine = [r for r in rows if r.get("session") == session]
        if not mine:
            break
        undoes = next((r["undoes"] for r in mine if r.get("undoes")), None)
        has_end = any(r.get("op") == "end" for r in mine)
        if undoes is not None and not has_end:
            pending_undos.append(mine)
            session = undoes
            continue
        if undoes is None and not has_end and not undo_writes(mine):
            if not first_candidate:
                first_candidate = mine
            session = next((s for s in order_rev if s not in seen), None)
            continue
        pending_undos.reverse()
        return mine, pending_undos
    return first_candidate, []


def last_session(path: Path) -> list[dict]:
    """Строки последнего сеанса записи из файла журнала (пусто — журнала нет). Удачный откат по журналу — тоже
    сеанс: повторный `sc3 undo` вернёт отменённое. Прерванный или сорвавшийся откат (нет строки `end`) — нет:
    вместо него возвращается сеанс, который он отменял, и повторный `sc3 undo` доделает начатое.
    Полностью откаченный неудачный сеанс (без `undoes`, `end` и изменений) пропускается."""
    mine, _pending = last_session_with_pending(path)
    return mine


def _parse_val(p: AnyParam, v) -> WriteValue:
    if isinstance(p, GroupParam):
        if not isinstance(v, (list, tuple)) or len(v) != p.count:
            raise TypeError(f"ждали список из {p.count} целых: {v!r}")
        return tuple(_whole(x) for x in v)
    return _whole(v)


def _parse_session_changes(entries: Sequence[dict]) -> tuple[dict[str, WriteValue], dict[str, WriteValue]]:
    first: dict[str, WriteValue] = {}
    final: dict[str, WriteValue] = {}
    for e in entries:
        if not isinstance(e, dict) or e.get("key") not in BY_KEY:
            continue
        p = BY_KEY[e["key"]]
        try:
            op, key = e.get("op"), e["key"]
            if op in ("intent", "write") and e.get("phase", "write") == "write":
                if e.get("before") is not None:
                    first.setdefault(key, _parse_val(p, e["before"]))
                back = e.get("readback") if op == "write" else None
                final[key] = _parse_val(p, back if back is not None else e["value"])
            elif op == "rollback" and e.get("readback") is not None:
                final[key] = _parse_val(p, e["readback"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return first, final


def undo_writes(entries: Sequence[dict], pending: Sequence[Sequence[dict]] = ()) -> list[Write]:
    """Сеанс из журнала → «вернуть как было»: каждому тронутому параметру — его исходное значение, если сейчас там
    то, что сеанс оставил (иначе меняли с панели — пропуск, решает `order` по снимку). Порядок — обратный.
    Если предыдущий `sc3 undo` прервался (передано `pending`) и оставил скобочный `eq.N.on`/`gate.on` выключенным,
    добавляется его возврат в `1`."""
    first, final = _parse_session_changes(entries)
    writes = [Write(BY_KEY[k], first[k], expect=final[k]) for k in reversed(list(first))
              if k in final and final[k] != first[k]]
    if pending:
        covered = {w.param.key for w in writes}
        flat = [e for grp in pending for e in grp]
        p_first, p_final = _parse_session_changes(flat)
        for k, was in p_first.items():
            p = BY_KEY[k]
            if p.unit == "on" and k not in covered and was == 1 and p_final.get(k) == 0:
                writes.append(Write(p, 1, expect=0))
    return writes


def prepare_undo(path: Path | None = None) -> tuple[str, list[Write]] | None:
    """Подготовить откат последнего сеанса из журнала → (session_id, writes) или None, если откатывать нечего."""
    rows, pending = last_session_with_pending(default_journal() if path is None else path)
    writes = undo_writes(rows, pending=pending)
    if not rows or not writes:
        return None
    return rows[0]["session"], writes


def _whole(v) -> int:
    """Целое из журнала: bool, дроби, Infinity и NaN — TypeError."""
    if isinstance(v, bool) or not isinstance(v, int):
        raise TypeError(f"не целое: {v!r}")
    return v


# -- отправка ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Done:
    write: Write
    ack: bool                   # пришло подтверждение `<узел> 00 …`
    readback: WriteValue | None  # что прочиталось назад


@dataclass(frozen=True)
class Result:
    done: list[Done]      # записано и сверено
    skipped: list[Write]  # не писали: значение с тех пор меняли (откат по журналу); `before` — что там сейчас


class Pacer:
    """Не чаще одного кадра записи за `interval` (не меньше 0,5 с)."""

    def __init__(self, interval: float = WRITE_INTERVAL, clock=None, sleep=None):
        if not interval >= MIN_INTERVAL_FLOOR:  # `not >=` ловит и NaN
            raise ValueError(f"интервал записи {interval} < {MIN_INTERVAL_FLOOR} с")
        self.interval, self.clock, self.sleep = float(interval), clock or time.monotonic, sleep or time.sleep
        self.last: float | None = None

    def wait(self) -> None:
        if self.last is not None:
            left = self.interval - (self.clock() - self.last)
            if left > 0:
                self.sleep(left)

    def mark(self) -> None:
        self.last = self.clock()


def _send(sc3, frame: bytes) -> bool:
    """Один кадр записи, без повторов (повтор — уже второй кадр записи). True — пришло подтверждение. Перед кадром —
    очередь по темпу владельца сессии (`Sc3.turn`: окно ставит кадр в слот опроса; у CLI темпа нет)."""
    sc3.turn()
    sc3.t.set_output(frame)
    time.sleep(sc3.DELAY)
    try:
        r = sc3.t.get_input()
    except P.ProtocolError:
        return False
    return P.write_ack(r, frame[2])


def _readback(sc3, p: AnyParam) -> WriteValue | None:
    vals = sc3.node(p.addr)
    return current(p, {p.addr: vals}) if vals is not None else None


def _check_budget(sc3, writes: Sequence[Write], state: dict[int, Sequence[int]], *,
                  cpu_ceiling_pct: float, ram_ceiling_pct: float,
                  check_live: Callable[[], None] | None = None) -> None:
    """Проверить бюджет CPU/RAM через `0x02` перед первым кадром записи, если план включает узлы/полосы EQ."""
    if not _needs_budget_check(writes, state):
        return
    if check_live is not None:
        check_live()
    enables_heavy = any(
        w.param.addr in HEAVY_FX and not isinstance(w.param, GroupParam) and w.param.idx == 0 and w.value == 1
        for w in writes
    )
    try:
        body = sc3.read(0x02)
        qd = parse_query(body) if body is not None else None
    except (P.ProtocolError, struct.error, ValueError):
        qd = None
    if qd is None:
        if enables_heavy:
            raise WriteError("бюджет DSP (0x02) не прочитался — тяжёлые эффекты не включаю")
        return
    est_cpu, est_ram = estimate_budget(writes, state, qd)
    if est_cpu > cpu_ceiling_pct or est_ram > ram_ceiling_pct:
        raise WriteError(
            f"превышен бюджет DSP: CPU {est_cpu:.1f}% (лимит {cpu_ceiling_pct:.1f}%), "
            f"RAM {est_ram:.1f}% (лимит {ram_ceiling_pct:.1f}%)"
        )


def check_types(sc3, addrs: Iterable[int], *, check_live: Callable[[], None] | None = None) -> None:
    """Типы узлов с устройства (`0x80`, индекс 0) — те, что ждём: иначе адреса у этой сборки другие."""
    if check_live is not None:
        check_live()
    types = sc3.types()
    if types is None:
        raise WriteError("таблица типов узлов не прочиталась — не пишу")
    for a in sorted(set(addrs)):
        k, want = a - P.NODE_MIN, NODE_TYPES.get(a)
        got = types[k] if 0 <= k < len(types) else None
        if want is None or got != want:
            raise WriteError(f"узел {a:#04x}: тип {got}, ждали {want} — раскладка не та, не пишу")


def snapshot(sc3, addrs: Iterable[int], *, check_live: Callable[[], None] | None = None) -> dict[int, list[int]]:
    """Снимок «до»: каждый узел читается один раз; не прочитался или длина не та — WriteError."""
    state = {}
    for a in sorted(set(addrs)):
        if check_live is not None:
            check_live()
        vals = sc3.node(a)
        if vals is None:
            raise WriteError(f"узел {a:#04x} не прочитался — не пишу")
        want = NODE_LEN.get(NODE_TYPES.get(a, -1))
        if want is not None and len(vals) != want:
            raise WriteError(f"узел {a:#04x}: {len(vals)} значений, ждали {want} — не пишу")
        state[a] = vals
    return state


def _flush_batch(sc3, pending: list[tuple[Write, bool]], journal: Journal, done: list[Done]) -> tuple[Write, WriteValue | None, str] | None:
    """Сверить отложенные записи одного узла одним `sc3.node(addr)`. Возвращает первый несовпавший `(w, back, err)`
    или None, если вся пачка сошлась."""
    addr = pending[0][0].param.addr
    err = ""
    try:
        vals = sc3.node(addr)
    except P.ProtocolError as e:
        vals, err = None, f" ({e})"
    mismatch: tuple[Write, WriteValue | None, str] | None = None
    items, pending[:] = list(pending), []
    for bw, ack in items:
        back = current(bw.param, {addr: vals}) if vals is not None else None
        journal.add("write", bw, ack, back)
        if back != bw.value and mismatch is None:
            mismatch = (bw, back, err)
        elif back == bw.value:
            done.append(Done(bw, ack, back))
    return mismatch


def _journal_pending_unknown(pending: list[tuple[Write, bool]], journal: Journal) -> None:
    if not pending:
        return
    items, pending[:] = list(pending), []
    for bw, ack in items:
        journal.add("write", bw, ack, None)


def apply(sc3, plan: Plan | Sequence[Write], *, live: Callable[[], Live], guard, journal: Journal | None = None,
          clock=None, sleep=None, interval: float = WRITE_INTERVAL, batch_verify: bool = False,
          allowed_tier: str = "dsp_safe", cpu_ceiling_pct: float = 92.0, ram_ceiling_pct: float = 88.0,
          check_budget: bool = True) -> Result:
    """Записать с защитами (порядок — в описании модуля). `live` — свежий статус эфира: спрашивается после паузы,
    прямо перед каждым кадром, перед проверкой типов/снимком и перед чтением назад. `guard` — AcpGuard (эфир и
    правило 4; отметка ставится в конце в любом случае). `batch_verify=True` — для подряд идущих не-включающих
    записей одного узла проверяет ACK на каждый кадр и сверяет всю пачку одним чтением перед включением или в
    конце группы узла."""
    pacer = Pacer(interval, clock, sleep)
    journal = journal if journal is not None else Journal()
    targets = plan.targets if isinstance(plan, Plan) else list(plan)
    plan_write(targets, allowed_tier=allowed_tier)  # уровень и границы белого списка — до эфира, журнала и USB
    if note := guard.check(live()):
        raise WriteRefused(note)
    journal.open()
    try:
        if not sc3.verified:
            sc3.verify()
        addrs = {w.param.addr for w in targets}
        for w in targets:
            if w.param.key in MUTEX_GROUPS and w.value == 1:
                addrs.update(BY_KEY[peer].addr for peer in MUTEX_GROUPS[w.param.key])
        done: list[Done] = []
        pending_batch: list[tuple[Write, bool]] = []

        def _ensure_live() -> None:
            if note := guard.check_live(live()):
                reported = [*done, *(Done(bw, ack, None) for bw, ack in pending_batch)]
                raise WriteRefused(f"{note} — запись остановлена", reported)

        check_types(sc3, addrs, check_live=_ensure_live)
        snap = snapshot(sc3, addrs, check_live=_ensure_live)
        fresh = plan_write(targets, snap, allowed_tier=allowed_tier)
        if not fresh.writes:
            return Result(done, fresh.skipped)
        if check_budget:
            _check_budget(
                sc3, fresh.writes, snap,
                cpu_ceiling_pct=cpu_ceiling_pct, ram_ceiling_pct=ram_ceiling_pct,
                check_live=_ensure_live,
            )
        sent: list[Write] = []  # ушли или могли уйти: откатываем всё это
        rolling = False
        try:
            for i, w in enumerate(fresh.writes):
                is_enable = w.param.unit == "on" and w.value != 0
                next_w = fresh.writes[i + 1] if i + 1 < len(fresh.writes) else None
                defer = batch_verify and not is_enable and next_w is not None and next_w.param.addr == w.param.addr
                pacer.wait()
                _ensure_live()
                if pending_batch and (is_enable or w.param.addr != pending_batch[0][0].param.addr):
                    mismatch = _flush_batch(sc3, pending_batch, journal, done)
                    if mismatch is not None:
                        mw, mback, merr = mismatch
                        rolling = True
                        left = _rollback(sc3, sent, pacer, journal, live, guard)
                        rolling = False
                        raise WriteError(f"{mw.param.key}: записал {mw.param.fmt(mw.value)}, прочитал "
                                         f"{mw.param.fmt(mback)}{merr}{_left_text(left)}", left, rolled=True)
                    _ensure_live()
                journal.intent("write", w)
                sent.append(w)
                pacer.mark()
                if defer:
                    err = ""
                    try:
                        ack = _send(sc3, w.frame)
                    except P.ProtocolError as e:
                        ack, err = False, f" ({e})"
                    if not ack:
                        _journal_pending_unknown(pending_batch, journal)
                        journal.add("write", w, False, None)
                        rolling = True
                        left = _rollback(sc3, sent, pacer, journal, live, guard)
                        rolling = False
                        raise WriteError(f"{w.param.key}: нет подтверждения записи{err}{_left_text(left)}",
                                         left, rolled=True)
                    pending_batch.append((w, ack))
                    continue
                if batch_verify and pending_batch:
                    try:
                        ack = _send(sc3, w.frame)
                    except P.ProtocolError as e:
                        _journal_pending_unknown(pending_batch, journal)
                        journal.add("write", w, False, None)
                        rolling = True
                        left = _rollback(sc3, sent, pacer, journal, live, guard)
                        rolling = False
                        raise WriteError(f"{w.param.key}: ошибка отправки ({e}){_left_text(left)}", left, rolled=True)
                    pending_batch.append((w, ack))
                    _ensure_live()
                    mismatch = _flush_batch(sc3, pending_batch, journal, done)
                    if mismatch is not None:
                        mw, mback, merr = mismatch
                        rolling = True
                        left = _rollback(sc3, sent, pacer, journal, live, guard)
                        rolling = False
                        raise WriteError(f"{mw.param.key}: записал {mw.param.fmt(mw.value)}, прочитал "
                                         f"{mw.param.fmt(mback)}{merr}{_left_text(left)}", left, rolled=True)
                    continue
                ack, back, err = _step(sc3, w, journal, "write", check_live=_ensure_live)
                if back != w.value:
                    rolling = True
                    left = _rollback(sc3, sent, pacer, journal, live, guard)
                    rolling = False
                    raise WriteError(f"{w.param.key}: записал {w.param.fmt(w.value)}, прочитал "
                                     f"{w.param.fmt(back)}{err}{_left_text(left)}", left, rolled=True)
                done.append(Done(w, ack, back))
        except WriteRefused:
            _journal_pending_unknown(pending_batch, journal)
            raise
        except BaseException as e:  # журнал, Ctrl+C, сбой не транспорта: вернуть отправленное, потом — дальше
            _journal_pending_unknown(pending_batch, journal)
            if rolling or (isinstance(e, WriteError) and e.rolled):
                raise
            rolling = True
            left = _rollback(sc3, sent, pacer, journal, live, guard) if sent else []
            rolling = False
            if isinstance(e, WriteError):
                raise WriteError(f"{e}{_left_text(left)}", left, rolled=True) from None
            raise
        journal.end()
        return Result(done, fresh.skipped)
    finally:
        journal.close()
        guard.mark()


def _left_text(left: Sequence[Write]) -> str:
    if not left:
        return "; всё записанное вернул"
    return (f"; вернуть не удалось: {', '.join(w.param.key for w in left)} — выдерни USB для полного сброса "
            "(вне эфира): запись не переживает питание")


def _step(sc3, w: Write, journal: Journal, op: str, *,
          check_live: Callable[[], None] | None = None) -> tuple[bool, WriteValue | None, str]:
    """Кадр записи и чтение назад. Строка журнала пишется в любом случае — и при Ctrl+C (чтение назад = None)."""
    ack, back, err = False, None, ""
    try:
        ack = _send(sc3, w.frame)
        if check_live is not None:
            check_live()
        back = _readback(sc3, w.param)
    except P.ProtocolError as e:
        err = f" ({e})"
    finally:
        journal.add(op, w, ack, back)
    return ack, back, err


def _rollback(sc3, written: Sequence[Write], pacer: Pacer, journal: Journal, live, guard) -> list[Write]:
    """Вернуть записанное в обратном порядке. На первой неудаче (или если начался эфир) — стоп: следующие шаги
    отката проверены только от состояния после этого шага. Возвращает всё, что вернуть не удалось."""
    def _ensure_live() -> None:
        if note := guard.check_live(live()):
            raise WriteRefused(note)

    todo = list(reversed(written))
    for k, w in enumerate(todo):
        pacer.wait()
        if guard.check_live(live()):
            return todo[k:]
        u = w.undo()
        journal.intent("rollback", u)
        pacer.mark()
        try:
            _ack, back, _err = _step(sc3, u, journal, "rollback", check_live=_ensure_live)
        except WriteRefused:
            return todo[k:]
        if back != u.value:
            return todo[k:]
    return []
