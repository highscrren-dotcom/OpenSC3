"""Представление `AppState` для окна и трея — чистые функции: без Qt и без ввода-вывода.

Окно получает плоские свойства; их имена и смысл совпадают с `design/panel/scenes/DemoState.qml` (макеты рисуют
те же QML-компоненты с демо-данными). Всё, чего ядро не знает (`None` в model.py), попадает в словарь `unknown`
и рисуется нейтрально: без огня, без колпачка-догадки. Значение рядом с таким именем — лишь заглушка нужного типа.
"""
from __future__ import annotations

import math
import struct
import time
from collections.abc import Mapping, Sequence

from opensc3 import layouts as L
from opensc3 import reader as R
from opensc3 import write as W
from opensc3.layouts import EQ_TYPES, q12_db
from opensc3.model import VOICES, AppState, Link, Live, Sc3State

METER_FLOOR_DB = -54.0   # низ полосы из 9 светодиодов: 6 дБ на светодиод, верхний — 0 dBFS
METER_FALL_PER_S = 1.6   # спад показаний: вся полоса за ~0,6 с (подъём — мгновенный)

LINK_WORDS = {  # для подсказки трея; окно пишет своё в Header.qml
    Link.CONNECTED: "подключён",
    Link.DISCONNECTED: "отключён",
    Link.NO_ACCESS: "нет прав на USB",
    Link.FOREIGN: "чужая сборка прошивки",
    Link.ERROR: "не отвечает на чтения",
}


def db_to_level(db: float | None) -> float:
    """Пик в dBFS → доля половины полосы 0..1 (линейно по децибелам). `None` — тишина."""
    if db is None:
        return 0.0
    return min(1.0, max(0.0, (db - METER_FLOOR_DB) / -METER_FLOOR_DB))


def meter_step(shown: float, target: float, dt: float) -> float:
    """Баллистика полосы: вверх сразу, вниз — плавно (бриф №9: светодиоды мягко гаснут)."""
    return target if target >= shown else max(target, shown - METER_FALL_PER_S * max(dt, 0.0))


def clock_text(ts: float | None) -> str:
    """time.time() → «ЧЧ:ММ» по местному времени; «» — не было."""
    return "" if ts is None else time.strftime("%H:%M", time.localtime(ts))


def duration_text(seconds: float) -> str:
    """Сколько идёт эфир: «1:23:45»."""
    if not math.isfinite(seconds):
        return "0:00:00"
    s = max(0, int(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def printed_voice(v: str) -> str:
    """Голос из model.VOICES («male») → как напечатано на корпусе («Male»)."""
    return v.capitalize() if v in VOICES else v


def on_air_time(st: AppState, now: float) -> str:
    return duration_text(now - st.live_since) if st.live is Live.ON and st.live_since is not None else ""


def qml_state(st: AppState, now: float) -> dict:
    """Свойства окна, кроме уровней (их отдаёт `levels`) и `busy` (это знает только бэкенд)."""
    s = st.sc3
    unknown: dict[str, bool] = {}

    def known(name: str, value, stub):
        if value is None:
            unknown[name] = True
            return stub
        return value

    voice = known("voice", s.voice, "")
    props = {
        "link": s.link.value,
        "connected": s.link is Link.CONNECTED,
        "firmware": s.firmware or "",
        "faderMic": float(known("faderMic", s.mic.fader, 0.5)),
        "faderLineIn": float(known("faderLineIn", s.line_in.fader, 0.5)),
        "faderHeadphone": float(known("faderHeadphone", s.headphone.fader, 0.5)),
        "faderLineOut": float(known("faderLineOut", s.line_out.fader, 0.5)),
        "muteMic": bool(known("muteMic", s.mic.muted, False)),
        "muteLineIn": bool(known("muteLineIn", s.line_in.muted, False)),
        "muteLineOut": bool(known("muteLineOut", s.line_out.muted, False)),
        "micMonitor": bool(known("micMonitor", s.mic_monitor, False)),
        "phantom": bool(known("phantom", None, False)),      # 48V с ПК не узнать
        "electricKey": known("electricKey", s.electric_key, ""),
        "voice": printed_voice(voice),
        "customLit": known("customLit", None, ""),           # звуковые пэды CUSTOM — только корпус
        "trimMic": float(known("trimMic", s.mic.trim_db, 0.0)),
        "trimLineIn": float(known("trimLineIn", s.line_in.trim_db, 0.0)),
        "unknown": unknown,
        "guess": {k: True for k, ch in (("muteMic", s.mic), ("muteLineIn", s.line_in))
                  if ch.muted is True and ch.muted_guess},   # клавиша горит по догадке опроса — «≈»
        "dsp": drawer_dsp(s),                                 # ящик MIC: EQ, шумодав, поправка (голоса — позже)
        "lastPoll": clock_text(s.read_at),
        "acpNote": st.acp_note,
        "audioPresent": st.audio.present,
        "pipewireMute": st.audio.pw_muted is True,
        "live": st.live.value,
        "onAir": st.live is Live.ON,
        "frozen": st.live is not Live.OFF,
        "onAirTime": on_air_time(st, now),
        "profile": st.profile or "",
        "profiles": [],                                       # профили — этап 3–4
    }
    return props


# --- ящик MIC: узлы обработки голоса (форма — design/panel/scenes/demo-dsp.js) ------------------------------

EQ_KIND = {"peak": "pk", "lowshelf": "ls", "highshelf": "hs", "lowpass": "lp", "highpass": "hp", "bandpass": "bp",
           "notch": "notch"}
EQ_NAME = {"peak": "пик", "lowshelf": "полка НЧ", "highshelf": "полка ВЧ", "lowpass": "ФНЧ", "highpass": "ФВЧ",
           "bandpass": "полоса", "notch": "режекция"}
GATE_SCALE = 80.0   # шкала порога шумодава: −80…0 дБ
TRIM_LO, TRIM_HI = W.TRIM_DB

_VOICE_FX_SPECS: tuple[tuple[str, int, int], ...] = (
    ("pitch", W.PITCH, R.NEED[W.PITCH]),
    ("vc", W.VC, R.NEED[W.VC]),
    ("vcpro", W.VC_PRO, R.NEED[W.VC_PRO]),
    ("echo", W.ECHO, R.NEED[W.ECHO]),
    ("reverb", W.REVERB, R.NEED[W.REVERB]),
    ("plate", W.PLATE_REVERB, R.NEED[W.PLATE_REVERB]),
    ("freqshift", W.FREQ_SHIFTER, R.NEED[W.FREQ_SHIFTER]),
    ("howling", W.HOWLING, R.NEED[W.HOWLING]),
)

# (ключ в routing.trims, адрес узла, ключ write.py, диапазон дБ, уровень допуска)
_ROUTING_TRIMS: tuple[tuple[str, int, str, tuple[float, float], str], ...] = (
    ("music", W.MUSIC_TRIM, "music.trim", W.TRIM_DB, "dsp_full"),
    ("monMic", W.MON_MIC_TRIM, "mon.mic_trim", W.TRIM_SAFE_DB, "dsp_full"),
    ("monEcho", W.MON_ECHO_TRIM, "mon.echo_trim", W.TRIM_SAFE_DB, "dsp_full"),
    ("monReverb", W.MON_REVERB_TRIM, "mon.reverb_trim", W.TRIM_SAFE_DB, "dsp_full"),
    ("monMaster", W.MON_MASTER_TRIM, "mon.master_trim", W.TRIM_SAFE_DB, "dsp_full"),
    ("mic", W.MIC_TRIM, "mic.trim", W.TRIM_DB, "dsp_safe"),
    ("fx", W.FX_TRIM, "fx.trim", W.TRIM_DB, "dsp_full"),
    ("line", W.LINE_TRIM, "line.trim", W.TRIM_DB, "dsp_safe"),
    ("pad", W.PAD_TRIM, "pad.trim", W.TRIM_DB, "dsp_full"),
    ("usbMaster", W.USB_MASTER_TRIM, "usb.master_trim", W.TRIM_SAFE_DB, "dsp_full"),
)


def _frac(x: float) -> float:
    return min(1.0, max(0.0, x))


def _safe_db(x: float) -> float | None:
    return round(float(x), 2) if math.isfinite(x) else None


def _hz(f: int) -> str:
    """80 Гц, 4 кГц, 1,5 кГц."""
    if f < 1000:
        return f"{f} Гц"
    k = f / 1000
    return (f"{k:.0f}" if k == int(k) else f"{k:.1f}".replace(".", ",")) + " кГц"


def eq_data(values) -> dict:
    """Узел EQ (`0xA0`, `0xA1`, `0xA2`, `0xA5`, `0xA6`) → карточка: `on`, `pregainDb`, 10 слотов и `bands`
    для кривой (при выключенном EQ `bands` сохраняются с `on: False`, чтобы редактор мог рисовать их тускло
    и разрешать правку/включение). Пустой слот — частота или Q равны 0."""
    if not values or len(values) < 53:
        return {"on": False, "pregainDb": 0.0, "bands": [], "slots": []}
    on, slots, bands = bool(values[0]), [], []
    pregain_db = round(float(values[1]) / 256, 1)
    for k in range(10):
        en, t, f0, q, g = values[3 + 5 * k: 8 + 5 * k]
        kind = EQ_TYPES[t] if 0 <= t < len(EQ_TYPES) else None
        empty = f0 <= 0 or q <= 0 or kind is None
        slot = {"n": k + 1, "on": bool(en) and not empty, "empty": empty, "kind": EQ_KIND.get(kind, ""),
                "name": EQ_NAME.get(kind, "?"), "f": f0, "q": q / 1024, "g": g / 256,
                "freq": _hz(f0), "qText": W.human("q", q), "gain": W.human("eqgain", g),
                "shaped": kind in ("peak", "lowshelf", "highshelf")}   # у этих типов усиление что-то значит
        slots.append(slot)
        if slot["on"]:
            bands.append({"n": k + 1, "kind": slot["kind"], "f": f0, "q": q / 1024, "g": g / 256, "name": slot["name"]})
    return {"on": on, "pregainDb": pregain_db, "bands": bands, "slots": slots}


def gate_data(values) -> dict:
    """Шумодав `0x82` / `0x81` (экспандер): [вкл., порог 0,01 дБ, степень, атака мс, спад мс] → карточка «Гейт»."""
    if not values or len(values) < 5:
        return {}
    on, thr, ratio, attack, release = values[:5]
    thr_db = round(float(thr) / 100, 2)
    return {
        "on": bool(on),
        "threshold": _frac((thr / 100 + GATE_SCALE) / GATE_SCALE),
        "raw": {
            "on": bool(on),
            "thresholdDb": thr_db,
            "ratio": int(ratio),
            "attackMs": int(attack),
            "releaseMs": int(release),
        },
        "rows": [{"label": "Порог", "value": W.human("cdb", thr), "fraction": _frac((thr / 100 + 80) / 80)},
                 {"label": "Степень", "value": f"1:{ratio}", "fraction": _frac((ratio - 1) / 9)},
                 {"label": "Атака", "value": W.human("ms", attack), "fraction": _frac(attack / 100)},
                 {"label": "Спад", "value": W.human("ms", release), "fraction": _frac(release / 2000)}],
    }


def trim_data(values) -> dict:
    """Поправка MIC `0xAC` → карточка: значение, `db` и положение на шкале −20…+10 дБ (0 дБ — `centre`)."""
    if not values or len(values) < 3:
        return {}
    raw = values[2]
    span = TRIM_HI - TRIM_LO
    db_raw = q12_db(raw) if raw > 0 else TRIM_LO
    db = float(db_raw) if math.isfinite(db_raw) else float(TRIM_LO)
    return {"value": W.human("gain", raw), "db": round(db, 2), "fraction": _frac((db - TRIM_LO) / span),
            "centre": -TRIM_LO / span,
            "ticks": [{"text": "−20", "fraction": 0.0}, {"text": "0", "fraction": -TRIM_LO / span},
                      {"text": "+10", "fraction": 1.0}]}


def drc_data(values) -> dict:
    """Узел DRC (`0x9D`, `0x9E`, `0x9F`) через `layouts.drc()` → структурированная карточка и сырые группы."""
    if not values or len(values) < 19:
        return {}
    try:
        vals = list(values)
        d = L.drc(vals)
    except (ValueError, TypeError):
        return {}
    p1 = _safe_db(d["pregain1_db"])
    p2 = _safe_db(d["pregain2_db"])
    thr0 = d["threshold_db"][0]
    ratio0 = int(d["ratio"][0])
    atk0 = int(d["attack_ms"][0])
    rel0 = int(d["release_ms"][0])
    return {
        "on": bool(d["enable"]),
        "fc": int(d["fc"]),
        "mode": int(d["mode"]),
        "q": [round(float(x) / 1024, 2) for x in d["q"]],
        "threshold": [float(x) for x in d["threshold_db"]],
        "ratio": [int(x) for x in d["ratio"]],
        "attack": [int(x) for x in d["attack_ms"]],
        "release": [int(x) for x in d["release_ms"]],
        "pregain": [p1, p2],
        "raw": {
            "q": [int(x) for x in d["q"]],
            "threshold": [int(x) for x in vals[5:8]],
            "ratio": [int(x) for x in vals[8:11]],
            "attack": [int(x) for x in vals[11:14]],
            "release": [int(x) for x in vals[14:17]],
            "pregain": [int(vals[17]), int(vals[18])],
        },
        "rows": [
            {"label": "Раздел", "value": _hz(int(d["fc"])), "fraction": _frac(d["fc"] / 20000)},
            {"label": "Режим", "value": str(int(d["mode"])), "fraction": _frac(d["mode"] / 4)},
            {"label": "Порог", "value": W.human("cdb", vals[5]), "fraction": _frac((thr0 + 80) / 80)},
            {"label": "Степень", "value": f"{ratio0}:1", "fraction": _frac((ratio0 - 1) / 99)},
            {"label": "Атака", "value": W.human("ms", vals[11]), "fraction": _frac(atk0 / 500)},
            {"label": "Спад", "value": W.human("ms", vals[14]), "fraction": _frac(rel0 / 2000)},
            {"label": "Подъём 1", "value": W.human("gain", vals[17]),
             "fraction": _frac(((p1 if p1 is not None else -20.0) + 20) / 26)},
            {"label": "Подъём 2", "value": W.human("gain", vals[18]),
             "fraction": _frac(((p2 if p2 is not None else -20.0) + 20) / 26)},
        ],
    }


def hw_input_data(blocks: Mapping[int, bytes] | None) -> dict:
    """Диагностика аппаратного входа (только чтение) из блоков `0x06` (PGA1), `0x07` (ADC), `0x08` (AGC)."""
    if not blocks:
        return {}
    out: dict = {}
    b_pga1 = blocks.get(0x06)
    if isinstance(b_pga1, (bytes, bytearray)) and len(L.words(b_pga1)) >= len(L.PGA1_FIELDS):
        try:
            p = L.pga1(b_pga1)
            b1, b2 = p["mic1_boost"], p["mic2_boost"]
            out["pga1"] = {
                "mic1En": bool(p["mic1_en"]),
                "mic2En": bool(p["mic2_en"]),
                "mic1GainRaw": int(p["mic1_gain"]),
                "mic1GainDb": L.mic_pga_db(p["mic1_gain"]),
                "mic1BoostRaw": int(b1),
                "mic1Boost": L.MIC_BOOST[b1] if 0 <= b1 < len(L.MIC_BOOST) else f"?({b1})",
                "mic2GainRaw": int(p["mic2_gain"]),
                "mic2GainDb": L.mic_pga_db(p["mic2_gain"]),
                "mic2BoostRaw": int(b2),
                "mic2Boost": L.MIC_BOOST[b2] if 0 <= b2 < len(L.MIC_BOOST) else f"?({b2})",
                "micLineSel": int(p["mic_line_sel"]),
                "mic1Pin": int(p["mic1_pin"]),
                "mic2Pin": int(p["mic2_pin"]),
            }
        except (struct.error, ValueError, TypeError, KeyError, IndexError):
            pass

    b_adc = blocks.get(0x07)
    if isinstance(b_adc, (bytes, bytearray)) and len(L.words(b_adc)) >= len(L.ADC_FIELDS):
        try:
            a = L.adc(b_adc)
            hpf = a["hpf"]
            out["adc"] = {
                "channels": int(a["channels"]),
                "mute": bool(a["mute"]),
                "volL": int(a["vol_l"]),
                "volR": int(a["vol_r"]),
                "volLDb": _safe_db(L.adc_vol_db(a["vol_l"])),
                "volRDb": _safe_db(L.adc_vol_db(a["vol_r"])),
                "sampleRate": L.sample_rate(a["sr_index"]),
                "srIndex": int(a["sr_index"]),
                "lrSwap": bool(a["lr_swap"]),
                "hpfRaw": int(hpf),
                "hpf": L.ADC_HPF[hpf] if 0 <= hpf < len(L.ADC_HPF) else f"?({hpf})",
                "fade": int(a["fade"]),
                "dcBlocker": bool(a["dc_blocker"]),
            }
        except (struct.error, ValueError, TypeError, KeyError, IndexError):
            pass

    b_agc = blocks.get(0x08)
    if isinstance(b_agc, (bytes, bytearray)) and len(L.words(b_agc)) >= len(L.AGC_FIELDS):
        try:
            g = L.agc(b_agc)
            out["agc"] = {
                "mode": int(g["mode"]),
                "enabled": bool(g["mode"]),
                "maxLevel": int(g["max_level"]),
                "targetLevel": int(g["target_level"]),
                "maxGain": int(g["max_gain"]),
                "minGain": int(g["min_gain"]),
                "gainOffset": int(g["gain_offset"]),
                "frameTime": int(g["frame_time"]),
                "holdTime": int(g["hold_time"]),
                "attackTime": int(g["attack_time"]),
                "decayTime": int(g["decay_time"]),
                "gateEn": bool(g["gate_en"]),
                "gateThreshold": int(g["gate_threshold"]),
                "gateMode": int(g["gate_mode"]),
                "gateHold": int(g["gate_hold"]),
            }
        except (struct.error, ValueError, TypeError, KeyError, IndexError):
            pass

    return out


def voice_fx_data(nodes: Mapping[int, Sequence[int]]) -> dict:
    """Эффекты конструктора голоса (`0x85`, `0x87`, `0x88`, `0x89`, `0x8A`, `0x8B`, `0x83`, `0x84`) через `layouts.*`."""
    if not nodes:
        return {}
    out: dict = {}
    for key, addr, need in _VOICE_FX_SPECS:
        raw = nodes.get(addr)
        if not raw or len(raw) < need:
            continue
        vals = list(raw)
        try:
            if addr == W.PITCH:
                d = L.pitch_shifter(vals)
                out[key] = {"on": bool(d["enable"]), "semitones": round(float(d["key"]) / 10, 1),
                            "rawKey": int(d["key"])}
            elif addr in (W.VC, W.VC_PRO):
                d = L.voice_changer(vals)
                out[key] = {"on": bool(d["enable"]), "pitch": int(d["pitch"]), "formant": int(d["formant"])}
            elif addr == W.ECHO:
                d = L.echo(vals)
                out[key] = {"on": bool(d["enable"]), "fc": int(d["fc"]), "atten": int(d["attenuation"]),
                            "delay": int(d["delay"]), "direct": bool(d["direct"]), "maxDelay": int(d["max_delay"])}
            elif addr == W.REVERB:
                d = L.reverb(vals)
                out[key] = {"on": bool(d["enable"]), "dry": int(d["dry"]), "wet": int(d["wet"]),
                            "width": int(d["width"]), "room": int(d["roomsize"]), "damp": int(d["damping"]),
                            "mono": bool(d["mono"])}
            elif addr == W.PLATE_REVERB:
                d = L.plate_reverb(vals)
                out[key] = {"on": bool(d["enable"]), "highcut": int(d["highcut_freq"]),
                            "mod": int(d["modulation_en"]), "predelay": int(d["predelay"]),
                            "diffusion": int(d["diffusion"]), "decay": int(d["decay"]),
                            "damp": int(d["damping"]), "wet": int(d["wetdrymix"])}
            elif addr == W.FREQ_SHIFTER:
                d = L.freq_shifter(vals)
                out[key] = {"on": bool(d["enable"]), "delta": int(d["deltaf"])}
            elif addr == W.HOWLING:
                d = L.howling(vals)
                out[key] = {"on": bool(d["enable"]), "mode": int(d["mode"])}
        except (ValueError, TypeError):
            continue
    return out


def autotune_data(values) -> dict:
    """Узел автотюна `0x86` через `layouts.autotune()` — включая ASCII `keyCode`, `snap`, `accuracy`, `on`."""
    if not values or len(values) < 4:
        return {}
    try:
        vals = list(values)
        d = L.autotune(vals)
        key_raw = int(vals[1])
        key_code = chr(key_raw) if 0 < key_raw < 128 else "?"
        return {
            "on": bool(d["enable"]),
            "keyCode": key_code,
            "keyName": d["key"],
            "keyRaw": key_raw,
            "snap": d["snap"],
            "accuracy": int(d["accuracy"]),
            "scale": "chromatic" if key_code == "X" else "major",
        }
    except (ValueError, TypeError):
        return {}


def routing_data(nodes: Mapping[int, Sequence[int]]) -> dict:
    """Маршрутизация и микс: усиления `0xA7..0xB0`, шумодав музыки `0x81`, EQ музыки `0xA0`/`0xA1`, DRC `0x9D`."""
    if not nodes:
        return {}
    trims: dict[str, dict] = {}
    for name, addr, param_key, (lo, hi), tier in _ROUTING_TRIMS:
        vals = nodes.get(addr)
        if not vals or len(vals) < R.NEED[addr]:
            continue
        try:
            raw = int(vals[2])
            db = _safe_db(q12_db(raw)) if raw > 0 else None
            span = hi - lo
            shown_db = db if db is not None else lo
            trims[name] = {
                "paramKey": param_key,
                "addr": addr,
                "on": bool(vals[0]),
                "mute": bool(vals[1]),
                "raw": raw,
                "db": db,
                "value": W.human("gain", raw),
                "lo": lo,
                "hi": hi,
                "fraction": _frac((shown_db - lo) / span),
                "centre": -lo / span,
                "tier": tier,
            }
        except (ValueError, TypeError):
            continue

    out: dict = {}
    if trims:
        out["trims"] = trims
    for key, addr, build in (
        ("musicGate", W.MUSIC_GATE, gate_data),
        ("musicEq1", W.MUSIC_EQ1, eq_data),
        ("musicEq2", W.MUSIC_EQ2, eq_data),
        ("drcMusic", W.DRC_MUSIC, drc_data),
    ):
        vals = nodes.get(addr)
        if vals and len(vals) >= R.NEED[addr]:
            built = build(vals)
            if built:
                out[key] = built
    return out


def dsp_metrics(query_body: bytes | None) -> dict:
    """Тело ответа `0x02` → метрики DSP для полосы TrimStrip; при ошибке или None — все поля `None`."""
    empty = {"cpuPct": None, "ramPct": None, "ramKb": None, "ramMaxKb": None, "mcps": None, "cpuMhz": None}
    if not isinstance(query_body, (bytes, bytearray)):
        return empty
    try:
        qd = L.query(bytes(query_body))
    except (struct.error, ValueError, TypeError):
        return empty
    mcps = int(qd["mcps"])
    cpu_mhz = int(qd["cpu_mhz"])
    ram_kb = int(qd["ram_kb"])
    ram_max_kb = int(qd["ram_max_kb"])
    return {
        "cpuPct": round((mcps / cpu_mhz) * 100.0) if cpu_mhz > 0 else None,
        "ramPct": round((ram_kb / ram_max_kb) * 100.0) if ram_max_kb > 0 else None,
        "ramKb": ram_kb,
        "ramMaxKb": ram_max_kb,
        "mcps": mcps,
        "cpuMhz": cpu_mhz,
    }


def drawer_dsp(s: Sc3State, *, blocks: dict[int, bytes] | None = None) -> dict:
    """Что ящики знают из прочитанных узлов и системных блоков (`blocks`). Не прочитано — ключа нет."""
    out: dict = {}
    n = s.nodes
    for key, ctrl, build in (
        ("eq", R.VOICE_EQ, eq_data),
        ("gate", R.GATE, gate_data),
        ("gain", R.MIC_TRIM, trim_data),
        ("monEq", W.MON_EQ, eq_data),
        ("recEq", W.REC_EQ, eq_data),
        ("drcMon", W.DRC_MON, drc_data),
        ("drcRec", W.DRC_REC, drc_data),
        ("autotune", W.AUTOTUNE, autotune_data),
    ):
        need = 4 if ctrl == W.AUTOTUNE else R.NEED[ctrl]
        if ctrl in n and len(n[ctrl]) >= need:
            built = build(n[ctrl])
            if built:
                out[key] = built
    if hw := hw_input_data(blocks):
        out["hwInput"] = hw
    if fx := voice_fx_data(n):
        out["voiceFx"] = fx
    if rt := routing_data(n):
        out["routing"] = rt
    return out


def levels(st: AppState) -> tuple[float, float]:
    """(в ПК, из ПК) — доли половин полосы 9 + 9."""
    return db_to_level(st.audio.to_pc_db), db_to_level(st.audio.from_pc_db)


# --- трей ------------------------------------------------------------------------------------------------

def mic_muted(st: AppState) -> bool:
    """Микрофон заглушён хоть где-то: клавишей на корпусе или в PipeWire."""
    return st.audio.pw_muted is True or (st.sc3.link is Link.CONNECTED and st.sc3.mic.muted is True)


def tray_icon(st: AppState) -> str:
    """Имя значка в `icons/`: connected | muted | disconnected | onair | onair-muted.
    «Эфир» — только когда OBS сказала ON; неизвестный эфир значок не красит (подсказка скажет)."""
    if st.sc3.link is Link.DISCONNECTED:
        return "disconnected"
    muted = mic_muted(st)
    if st.live is Live.ON:
        return "onair-muted" if muted else "onair"
    return "muted" if muted else "connected"


def tray_tooltip(st: AppState, now: float, lang: str = "ru") -> str:
    from . import i18n

    if lang == "en":
        link_word = i18n.tr(f"link.{st.sc3.link.value}", "en")
    else:
        link_word = LINK_WORDS[st.sc3.link]
    lines = [i18n.tr("tray.tooltip_title", lang, state=link_word)]
    if st.sc3.link is not Link.DISCONNECTED:
        if st.audio.pw_muted is True:
            lines.append(i18n.tr("tray.mic_muted_pw", lang))
        elif mic_muted(st):
            key = "tray.mic_muted_hw_guess" if st.sc3.mic.muted_guess else "tray.mic_muted_hw"
            lines.append(i18n.tr(key, lang))
        else:
            lines.append(i18n.tr("tray.mic_open", lang))
    if st.live is Live.ON:
        t = on_air_time(st, now)
        lines.append(i18n.tr("tray.on_air_time", lang, time=t) if t else i18n.tr("tray.on_air", lang))
    elif st.live is Live.UNKNOWN:
        lines.append(i18n.tr("tray.unknown_live", lang))
    if st.profile:
        lines.append(st.profile)
    if st.acp_note:
        lines.append(st.acp_note)
    return "\n".join(lines)
