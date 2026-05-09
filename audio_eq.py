"""
Ecualizador gráfico en tiempo real: bandas peaking encadenadas (RBJ) vía SOS + scipy sosfilt.
"""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np

try:
    from scipy import signal as scipy_signal

    HAS_SCIPY = True
except ImportError:
    scipy_signal = None  # type: ignore
    HAS_SCIPY = False


def _clamp_freq_hz(freq: float, sr: float) -> float:
    nyq = sr * 0.499
    return float(np.clip(freq, 20.0, nyq))


def peaking_biquad_coeffs(freq_hz: float, gain_db: float, sample_rate: float, q: float = 1.4142135623730951):
    """Retorna SOS fila estándar scipy [[b0,b1,b2, a0,a1,a2]]."""
    if abs(gain_db) < 0.02:
        return np.array([[1.0, 0.0, 0.0, 1.0, 0.0, 0.0]], dtype=np.float64)
    f = _clamp_freq_hz(freq_hz, sample_rate)
    w0 = 2.0 * math.pi * f / float(sample_rate)
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = sin_w0 / (2.0 * float(q))
    a_lin = math.pow(10.0, gain_db / 40.0)

    b0 = 1.0 + alpha * a_lin
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a_lin
    a0 = 1.0 + alpha / a_lin
    a1c = -2.0 * cos_w0
    a2c = 1.0 - alpha / a_lin
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1c / a0, a2c / a0]], dtype=np.float64)


DEFAULT_BAND_HZ = (100.0, 240.0, 620.0, 1600.0, 4000.0, 9200.0)


class StreamingGraphicEQ:
    def __init__(
        self,
        sample_rate: int = 44100,
        band_centers_hz: Sequence[float] | None = None,
        q: float = 1.4142135623730951,
    ) -> None:
        if not HAS_SCIPY:
            raise RuntimeError("El ecualizador requiere scipy (instala las dependencias del proyecto).")
        self._sr = int(sample_rate)
        self._q = float(q)
        self._centers = np.asarray(
            tuple(band_centers_hz) if band_centers_hz is not None else DEFAULT_BAND_HZ,
            dtype=np.float64,
        )
        self._n = int(len(self._centers))
        self._gain_db = np.zeros(self._n, dtype=np.float64)
        self._sos: list[np.ndarray] = []
        self._zi: np.ndarray | None = None  # shape (bands, 2 estado, channels)
        self._recompute_all_sos_and_zi()

    def band_count(self) -> int:
        return self._n

    def band_labels_hz(self) -> list[float]:
        return [float(h) for h in self._centers]

    def set_sample_rate(self, sample_rate: int) -> None:
        sr = max(8000, int(sample_rate))
        if sr == self._sr:
            return
        self._sr = sr
        self._recompute_all_sos_and_zi()

    def flush(self) -> None:
        if self._zi is not None:
            self._zi.fill(0.0)

    def get_band_db(self, index: int) -> float:
        if 0 <= index < self._n:
            return float(self._gain_db[index])
        return 0.0

    def set_band_db(self, index: int, gain_db: float) -> None:
        if not (0 <= index < self._n):
            return
        g = float(np.clip(gain_db, -18.0, 18.0))
        if abs(g - self._gain_db[index]) < 1e-6:
            return
        self._gain_db[index] = g
        self._sos[index] = peaking_biquad_coeffs(
            float(self._centers[index]), g, float(self._sr), self._q
        )
        assert self._zi is not None
        self._zi[index, :, :] = 0.0

    def reset_all_bands(self) -> None:
        self._gain_db.fill(0.0)
        self._recompute_all_sos_and_zi()

    def _recompute_all_sos_and_zi(self) -> None:
        self._sos = [
            peaking_biquad_coeffs(
                float(self._centers[i]), float(self._gain_db[i]), float(self._sr), self._q
            )
            for i in range(self._n)
        ]
        self._zi = np.zeros((self._n, 2, 2), dtype=np.float64)

    def process_inplace(self, x: np.ndarray) -> None:
        """x: (frames, ch) float32; en sitio después de sosfilt."""
        if x.size == 0:
            return
        assert scipy_signal is not None and self._zi is not None
        xr = np.asarray(x, dtype=np.float64, order="C")
        ch = xr.shape[1]
        max_ch = min(ch, self._zi.shape[2])
        for i in range(self._n):
            sos = self._sos[i]
            for ci in range(max_ch):
                zi_in = self._zi[i, :, ci].reshape(1, 2)
                col, zi_out = scipy_signal.sosfilt(sos, xr[:, ci], zi=zi_in, axis=-1)
                xr[:, ci] = col
                self._zi[i, :, ci] = np.asarray(zi_out).reshape(2)
        np.copyto(x, np.clip(xr.astype(np.float32), -1.0, 1.0))
