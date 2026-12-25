"""Чисто-питоний анализатор спектра (RTA) на radix-2 FFT без внешних зависимостей.

Используется для отрисовки живого спектра микрофона поверх кривой EQ в `EqGraph.qml`
(поток идёт из PipeWire, к USB/ACP SC3 уходит 0 кадров).
"""
from __future__ import annotations

import math
from collections.abc import Sequence

FFT_SIZE = 1024
SAMPLE_RATE = 48000
NUM_BINS = 32
F_MIN = 20.0
F_MAX = 20000.0
FLOOR_DB = -72.0

_HALF = FFT_SIZE // 2
_LOG2_N = int(math.log2(FFT_SIZE))

_HANN: tuple[float, ...] = tuple(
    0.5 * (1.0 - math.cos(2.0 * math.pi * i / (FFT_SIZE - 1))) for i in range(FFT_SIZE)
)
_HANN_SUM_HALF: float = sum(_HANN) / 2.0


def _build_bitrev(n: int, bits: int) -> tuple[int, ...]:
    out = [0] * n
    for i in range(n):
        j = 0
        x = i
        for _ in range(bits):
            j = (j << 1) | (x & 1)
            x >>= 1
        out[i] = j
    return tuple(out)


def _build_twiddles(n: int) -> tuple[tuple[tuple[float, ...], tuple[float, ...]], ...]:
    stages: list[tuple[tuple[float, ...], tuple[float, ...]]] = []
    size = 2
    while size <= n:
        half = size // 2
        step = -2.0 * math.pi / size
        cs = tuple(math.cos(step * k) for k in range(half))
        sn = tuple(math.sin(step * k) for k in range(half))
        stages.append((cs, sn))
        size <<= 1
    return tuple(stages)


_BITREV: tuple[int, ...] = _build_bitrev(FFT_SIZE, _LOG2_N)
_TWIDDLES: tuple[tuple[tuple[float, ...], tuple[float, ...]], ...] = _build_twiddles(FFT_SIZE)


def log_bin_freqs(
    num_bins: int = NUM_BINS,
    *,
    f_min: float = F_MIN,
    f_max: float = F_MAX,
) -> tuple[float, ...]:
    """Центральные частоты `num_bins` логарифмических полос (Гц)."""
    if num_bins <= 0:
        return ()
    if num_bins == 1:
        return (math.sqrt(f_min * f_max),)
    ratio = f_max / f_min
    return tuple(f_min * (ratio ** ((i + 0.5) / num_bins)) for i in range(num_bins))


def _band_spans(
    sample_rate: int,
    num_bins: int,
    *,
    f_min: float = F_MIN,
    f_max: float = F_MAX,
) -> tuple[tuple[int, int], ...]:
    if num_bins <= 0 or sample_rate <= 0:
        return ()
    nyq = sample_rate / 2.0
    df = sample_rate / FFT_SIZE
    hi_f = min(f_max, nyq)
    lo_f = min(f_min, hi_f)
    ratio = hi_f / lo_f if lo_f > 0 else 1.0
    spans: list[tuple[int, int]] = []
    for i in range(num_bins):
        f0 = lo_f * (ratio ** (i / num_bins))
        f1 = lo_f * (ratio ** ((i + 1) / num_bins))
        b0 = max(1, min(_HALF, math.floor(f0 / df)))
        b1 = max(b0 + 1, min(_HALF + 1, math.ceil(f1 / df)))
        spans.append((b0, b1))
    return tuple(spans)


BIN_FREQS: tuple[float, ...] = log_bin_freqs(NUM_BINS)
_DEFAULT_SPANS: tuple[tuple[int, int], ...] = _band_spans(SAMPLE_RATE, NUM_BINS)
_SPAN_CACHE: dict[tuple[int, int], tuple[tuple[int, int], ...]] = {
    (SAMPLE_RATE, NUM_BINS): _DEFAULT_SPANS,
}


def fft_magnitudes(samples: Sequence[float]) -> list[float]:
    """Линейные амплитуды `FFT_SIZE // 2 + 1` бинов оконного (Ханна) вещественного сигнала.

    Короткий вход дополняется нулями справа; длинный обрезается до последних `FFT_SIZE` отсчётов.
    Неконечные значения (`NaN`/`inf`) трактуются как тишина (`0.0`).
    """
    n = len(samples)
    if n == 0:
        return [0.0] * (_HALF + 1)
    start = n - FFT_SIZE if n > FFT_SIZE else 0
    re = [0.0] * FFT_SIZE
    im = [0.0] * FFT_SIZE
    hann = _HANN
    bitrev = _BITREV
    count = min(n, FFT_SIZE)
    for i in range(count):
        x = float(samples[start + i])
        if math.isfinite(x):
            re[bitrev[i]] = x * hann[i]
    size = 2
    for cs, sn in _TWIDDLES:
        half = size >> 1
        for base in range(0, FFT_SIZE, size):
            for k in range(half):
                idx1 = base + k
                idx2 = idx1 + half
                wr = cs[k]
                wi = sn[k]
                xr = re[idx2]
                xi = im[idx2]
                tr = wr * xr - wi * xi
                ti = wr * xi + wi * xr
                re[idx2] = re[idx1] - tr
                im[idx2] = im[idx1] - ti
                re[idx1] += tr
                im[idx1] += ti
        size <<= 1
    inv = 1.0 / _HANN_SUM_HALF
    return [math.hypot(re[k], im[k]) * inv for k in range(_HALF + 1)]


def compute_spectrum(
    samples: Sequence[float],
    *,
    sample_rate: int = SAMPLE_RATE,
    num_bins: int = NUM_BINS,
    floor_db: float = FLOOR_DB,
) -> list[float]:
    """Возвращает `num_bins` логарифмически разнесённых уровней в `[0.0, 1.0]`."""
    if num_bins <= 0:
        return []
    if not samples or sample_rate <= 0 or floor_db >= 0.0:
        return [0.0] * num_bins
    spans = _SPAN_CACHE.get((sample_rate, num_bins))
    if spans is None:
        spans = _band_spans(sample_rate, num_bins)
        _SPAN_CACHE[(sample_rate, num_bins)] = spans
    mags = fft_magnitudes(samples)
    inv_span = 1.0 / (-floor_db)
    out: list[float] = []
    for b0, b1 in spans:
        peak = max(mags[b0:b1])
        if peak <= 0.0 or not math.isfinite(peak):
            out.append(0.0)
            continue
        db = 20.0 * math.log10(peak)
        norm = (db - floor_db) * inv_span
        out.append(0.0 if norm <= 0.0 else min(1.0, norm))
    return out


def smooth_bins(
    prev: Sequence[float] | None,
    current: Sequence[float],
    *,
    attack: float = 0.72,
    decay: float = 0.25,
) -> list[float]:
    """Баллистическое сглаживание: быстрая атака, плавный спад; значения ограничены `[0.0, 1.0]`."""
    cur = [0.0 if not math.isfinite(v) else (0.0 if v < 0.0 else 1.0 if v > 1.0 else float(v)) for v in current]
    if prev is None or len(prev) != len(cur):
        return cur
    out: list[float] = []
    for p, c in zip(prev, cur):
        pv = 0.0 if not math.isfinite(p) else (0.0 if p < 0.0 else 1.0 if p > 1.0 else float(p))
        alpha = attack if c >= pv else decay
        out.append(pv + alpha * (c - pv))
    return out
