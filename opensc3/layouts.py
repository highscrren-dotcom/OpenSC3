"""Раскладка блоков и узлов ACP по открытому SDK MVsilicon BP10 v0.1.12 (communication.c), сверенная с SC3.

Только расшифровка того, что прочитано, — ничего не шлёт. Источники полей — docs/RESEARCH.md, разделы 4.2 и 12.
"""
from __future__ import annotations

import math
import struct

from .protocol import SAMPLE_RATES


def words(body: bytes) -> list[int]:
    """Тело блока `FF <u16> <u16> …` → беззнаковые слова."""
    rest = body[1:] if body[:1] == b"\xff" else body
    k = len(rest) // 2
    return list(struct.unpack(f"<{k}H", rest[: 2 * k]))


def _named(fields: tuple[str, ...], body: bytes) -> dict:
    return dict(zip(fields, words(body)))


def _need_len(name: str, seq, minimum: int) -> None:
    if len(seq) < minimum:
        raise ValueError(f"{name}: ожидалось ≥ {minimum}, получено {len(seq)}")


def version(body: bytes) -> dict:
    _need_len("version", body, 7)
    return {"chip": body[0], "effects": tuple(body[1:4]), "library": tuple(body[4:7])}


SYSTEM_FIELDS = ("sys_mode", "sys_reset", "sr_enable", "sr_index", "mclk_enable", "mclk_src", "default_set")
PGA0_FIELDS = ("line1_en", "line2_en", "line4_en", "line5_en",
               "line1_gain", "line2_gain", "line4_gain", "line5_gain",
               "diff_mode", "line_sel")
ADC_FIELDS = ("channels", "mute", "vol_l", "vol_r", "sr_index", "lr_swap", "hpf", "fade", "mclk_src",
              "dc_blocker")
PGA1_FIELDS = ("mic1_en", "mic2_en", "mic1_gain", "mic1_boost", "mic2_gain", "mic2_boost", "mic_line_sel",
               "mic1_pin", "mic2_pin")
AGC_FIELDS = ("mode", "max_level", "target_level", "max_gain", "min_gain", "gain_offset", "frame_time",
              "hold_time", "attack_time", "decay_time", "gate_en", "gate_threshold", "gate_mode", "gate_hold")

# Усиление PGA микрофона, дБ, по индексу регистра (регистр = 31 − значение в ACP); таблица из audio_adc.h SDK.
MIC_PGA_DB = (21.14, 19.76, 18.29, 17.04, 15.94, 14.67, 13.56, 12.12, 10.89, 9.48, 7.98, 6.48, 5.19, 4.07,
              2.78, 1.52, 0.42, -0.86, -1.98, -3.19, -4.46, -5.57, -6.85, -8.1, -9.3, -10.56, -11.82, -13.08,
              -14.42, -15.7, -17.0, -18.29)
# boost в ACP 0…4 → MIC_BOOST_LIST = (4 «выкл.», 0, 1, 2, 3) → 0/6/12/20 дБ
MIC_BOOST = ("выкл.", "0 дБ", "+6 дБ", "+12 дБ", "+20 дБ")
ADC_HPF = ("20 Гц", "40 Гц", "40 Гц (при 32 кГц)")


def system(body: bytes) -> dict:
    return _named(SYSTEM_FIELDS, body)


def adc(body: bytes) -> dict:
    return _named(ADC_FIELDS, body)


def pga0(body: bytes) -> dict:
    """0x03: PGA0 (линейные входы; раскладка по открытому SDK BP10, на железе не сверялась)."""
    return _named(PGA0_FIELDS, body)


def pga1(body: bytes) -> dict:
    return _named(PGA1_FIELDS, body)


def agc(body: bytes) -> dict:
    return _named(AGC_FIELDS, body)


def query(body: bytes) -> dict:
    """0x02: `FF <ОЗУ u16> <MCPS u16> <AutoRefresh u8> <макс. МГц u16> <макс. ОЗУ u16>`."""
    if len(body) < 10:
        raise struct.error(f"query: ожидалось ≥ 10 байт, получено {len(body)}")
    ram, mcps, auto, mhz, ram_max = struct.unpack_from("<HHBHH", body, 1)
    return {"ram_kb": ram, "mcps": mcps, "auto_refresh": auto, "cpu_mhz": mhz, "ram_max_kb": ram_max}


def sample_rate(index: int) -> int | None:
    return SAMPLE_RATES[index] if 0 <= index < len(SAMPLE_RATES) else None


def mic_pga_db(acp_gain: int) -> float | None:
    if isinstance(acp_gain, bool) or not isinstance(acp_gain, int):
        return None
    reg = 31 - acp_gain
    return MIC_PGA_DB[reg] if 0 <= reg < len(MIC_PGA_DB) else None


def adc_vol_db(v: int) -> float:
    """Цифровая громкость АЦП: линейно, 0 = тишина, 0xFFF = 0 дБ, до 0x3FFF."""
    return -math.inf if v <= 0 else 20 * math.log10(v / 0xFFF)


def q12_db(g: int) -> float:
    """Узел усиления: Q12, 4096 = 0 дБ."""
    return -math.inf if g <= 0 else 20 * math.log10(g / 4096)


EQ_TYPES = ("peak", "lowshelf", "highshelf", "lowpass", "highpass", "bandpass", "notch")


def eq(values: list[int]) -> dict:
    """Узел EQ (тип 4): [enable, pregain Q8.8, count, 10 × (en, type, f0, Q Q6.10, gain Q8.8)]."""
    _need_len("eq", values, 53)
    filters = []
    for k in range(10):
        en, t, f0, q, g = values[3 + 5 * k: 8 + 5 * k]
        if en:
            filters.append({"type": EQ_TYPES[t] if 0 <= t < len(EQ_TYPES) else t, "f0": f0,
                            "q": round(q / 1024, 2), "gain_db": round(g / 256, 1)})
    return {"enable": values[0], "pregain_db": round(values[1] / 256, 1), "filters": filters}


AUTOTUNE_KEYS = {"a": "A♭", "A": "A", "b": "B♭", "B": "B", "C": "C", "d": "D♭", "D": "D", "e": "E♭", "E": "E",
                 "F": "F", "g": "G♭", "G": "G", "X": "хроматический"}


def autotune(values: list[int]) -> dict:
    """Узел Auto Tune (тип 0): [enable, key (буква ASCII), snap (n/u/l), точность]."""
    _need_len("autotune", values, 4)
    key = chr(values[1]) if 0 < values[1] < 128 else "?"
    snap = chr(values[2]) if 0 < values[2] < 128 else "?"
    return {"enable": values[0], "key": AUTOTUNE_KEYS.get(key, key), "snap": snap, "accuracy": values[3]}


def expander(values: list[int]) -> dict:
    """Узел шумодава/экспандера (тип 5): [enable, threshold 0,01 дБ, ratio, attack мс, release мс]."""
    _need_len("expander", values, 5)
    return {
        "enable": values[0],
        "threshold_db": round(values[1] / 100, 2),
        "ratio": values[2],
        "attack_ms": values[3],
        "release_ms": values[4],
    }


def pitch_shifter(values: list[int]) -> dict:
    """Узел сдвига высоты (тип 9/22): [enable, key]."""
    _need_len("pitch_shifter", values, 2)
    return {"enable": values[0], "key": values[1]}


def voice_changer(values: list[int]) -> dict:
    """Узел voice changer (тип 14/19): [enable, pitch, formant]."""
    _need_len("voice_changer", values, 3)
    return {"enable": values[0], "pitch": values[1], "formant": values[2]}


def echo(values: list[int]) -> dict:
    """Узел эхо (тип 3): [enable, fc, attenuation, delay, direct, max_delay]."""
    _need_len("echo", values, 6)
    return {
        "enable": values[0],
        "fc": values[1],
        "attenuation": values[2],
        "delay": values[3],
        "direct": values[4],
        "max_delay": values[5],
    }


def reverb(values: list[int]) -> dict:
    """Узел ревербератора (тип 10): [enable, dry, wet, width, roomsize, damping, mono]."""
    _need_len("reverb", values, 7)
    return {
        "enable": values[0],
        "dry": values[1],
        "wet": values[2],
        "width": values[3],
        "roomsize": values[4],
        "damping": values[5],
        "mono": values[6],
    }


def plate_reverb(values: list[int]) -> dict:
    """Узел пластинчатого ревербератора (раскладка по открытому SDK BP10, на железе не сверялась)."""
    _need_len("plate_reverb", values, 8)
    return {
        "enable": values[0],
        "highcut_freq": values[1],
        "modulation_en": values[2],
        "predelay": values[3],
        "diffusion": values[4],
        "decay": values[5],
        "damping": values[6],
        "wetdrymix": values[7],
    }


def freq_shifter(values: list[int]) -> dict:
    """Узел сдвига частоты (раскладка по открытому SDK BP10, на железе не сверялась): [enable, deltaf]."""
    _need_len("freq_shifter", values, 2)
    return {"enable": values[0], "deltaf": values[1]}


def howling(values: list[int]) -> dict:
    """Узел подавления завязки (тип 7): [enable, mode (0 выкл., 1 точно, 2 отладка)]."""
    _need_len("howling", values, 2)
    return {"enable": values[0], "mode": values[1]}


def drc(values: list[int]) -> dict:
    """Узел DRC (тип 2): [enable, fc, mode, q[0..1], threshold[0..2], ratio[0..2], attack[0..2],
    release[0..2], pregain1, pregain2]."""
    _need_len("drc", values, 19)
    return {
        "enable": values[0],
        "fc": values[1],
        "mode": values[2],
        "q": tuple(values[3:5]),
        "threshold_db": tuple(round(x / 100, 2) for x in values[5:8]),
        "ratio": tuple(values[8:11]),
        "attack_ms": tuple(values[11:14]),
        "release_ms": tuple(values[14:17]),
        "pregain1_db": round(q12_db(values[17]), 2) if values[17] > 0 else -math.inf,
        "pregain2_db": round(q12_db(values[18]), 2) if values[18] > 0 else -math.inf,
    }


def gain_node(values: list[int]) -> dict:
    """Узел усиления (тип 15): [enable, mute, gain Q12]."""
    _need_len("gain_node", values, 3)
    raw = values[2]
    return {"enable": values[0], "mute": values[1], "gain": raw, "gain_db": q12_db(raw)}
