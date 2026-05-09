"""
Extraer una pista "guitar_focus" desde Demucs `other.wav`.

Objetivo: que la guitarra (especialmente distorsionada) quede más clara para estudio,
reduciendo residuos con un filtrado + puerta espectral suave.

Esto es un "realce", no una separación perfecta por IA.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

try:
    import librosa

    HAS_LIBROSA = True
except ImportError:
    librosa = None  # type: ignore
    HAS_LIBROSA = False

try:
    from scipy import signal as scipy_signal

    HAS_SCIPY = True
except ImportError:
    scipy_signal = None  # type: ignore
    HAS_SCIPY = False


def _to_float_stereo(data: np.ndarray) -> np.ndarray:
    if data.ndim == 1:
        data = data[:, np.newaxis]
    data = data.astype(np.float32, copy=False)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    return data


def _butter_band(srtype: str, cutoff_hz: float | tuple[float, float], sr: int, order: int = 4):
    assert scipy_signal is not None
    nyq = 0.5 * float(sr)
    if isinstance(cutoff_hz, tuple):
        lo, hi = cutoff_hz
        wn = (max(10.0, float(lo)) / nyq, min(nyq * 0.98, float(hi)) / nyq)
    else:
        wn = min(nyq * 0.98, float(cutoff_hz)) / nyq
    return scipy_signal.butter(order, wn, btype=srtype, output="sos")


def _spectral_gate(y: np.ndarray, sr: int, noise_pct: float, thr_mult: float) -> np.ndarray:
    """Puerta espectral suave sobre y mono float32."""
    assert librosa is not None
    n_fft = 4096
    hop = 1024
    S = librosa.stft(y.astype(np.float32), n_fft=n_fft, hop_length=hop, window="hann")
    mag = np.abs(S).astype(np.float32)
    # Estima "ruido" por bin como percentil bajo a lo largo del tiempo.
    noise = np.percentile(mag, float(noise_pct), axis=1).astype(np.float32)
    noise = noise[:, np.newaxis]
    # Umbral suave; ratio >1 => más limpieza.
    thr = noise * float(thr_mult)
    mask = (mag - thr) / (mag + 1e-6)
    mask = np.clip(mask, 0.0, 1.0)
    # Suavizado simple en tiempo para evitar "granulado"
    mask = librosa.decompose.nn_filter(mask, aggregate=np.median, metric="cosine", width=9)
    mask = np.clip(mask, 0.0, 1.0).astype(np.float32)
    S2 = S * mask
    out = librosa.istft(S2, hop_length=hop, window="hann", length=y.shape[0]).astype(np.float32)
    return out


def extract_guitar_focus(other_wav: Path, out_wav: Path, mode: str = "Natural") -> tuple[bool, str]:
    if not other_wav.is_file():
        return False, f"No existe: {other_wav.name}"
    if not HAS_SCIPY:
        return False, "Falta scipy. Instala dependencias con INSTALAR.bat o: pip install scipy"
    if not HAS_LIBROSA:
        return False, "Falta librosa. Instala dependencias con INSTALAR.bat o: pip install librosa"

    try:
        data, sr = sf.read(str(other_wav), always_2d=True, dtype="float32")
    except Exception as e:
        return False, f"No se pudo leer {other_wav.name}: {e}"

    x = _to_float_stereo(np.asarray(data))
    sr_i = int(sr)
    if x.shape[0] < sr_i // 2:
        return False, "Audio demasiado corto para procesar."

    assert scipy_signal is not None
    m = (mode or "").strip().lower()
    if m.startswith("ag"):
        # Más limpieza (puede comerse sustain / sonar más "granulado")
        hp = 90.0
        lp = 8200.0
        noise_pct = 25.0
        thr_mult = 2.1
    else:
        # Más natural (menos artefactos)
        hp = 80.0
        lp = 9000.0
        noise_pct = 20.0
        thr_mult = 1.6

    # Filtrado útil para distorsión: quita subgraves y aire excesivo.
    sos_hp = _butter_band("highpass", hp, sr_i, order=4)
    sos_lp = _butter_band("lowpass", lp, sr_i, order=4)

    y = x.astype(np.float32, copy=True)
    for ch in range(y.shape[1]):
        y[:, ch] = scipy_signal.sosfiltfilt(sos_hp, y[:, ch]).astype(np.float32)
        y[:, ch] = scipy_signal.sosfiltfilt(sos_lp, y[:, ch]).astype(np.float32)

    # Puerta espectral en mono y volver a estéreo (mantiene la imagen original promediando).
    mono = y.mean(axis=1).astype(np.float32)
    gated = _spectral_gate(mono, sr_i, noise_pct=noise_pct, thr_mult=thr_mult)
    y2 = np.stack([gated, gated], axis=1).astype(np.float32)

    # Normalización suave
    peak = float(np.max(np.abs(y2)))
    if peak > 1e-6:
        y2 = (y2 / peak) * 0.95

    try:
        sf.write(str(out_wav), y2, sr_i, subtype="FLOAT")
    except Exception as e:
        return False, f"No se pudo guardar {out_wav.name}: {e}"

    return True, f"Generado: {out_wav.name}"

