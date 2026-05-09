"""
Reproductor de stems sincronizado: mezcla en tiempo real con volumen, mute y solo.
"""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf

try:
    import librosa

    HAS_LIBROSA = True
except ImportError:
    librosa = None  # type: ignore
    HAS_LIBROSA = False

# Time-stretch por bloques: trozos demasiado cortos (< ventana STFT) suenan a vibración/zumbido.
_TS_MIN_SRC_SAMPLES = 12288
_TS_CROSSFADE = 384


def _to_float_stereo(data: np.ndarray) -> np.ndarray:
    """(frames, ch) float en [-1,1]; si es mono, duplica a estéreo."""
    if data.ndim == 1:
        data = data[:, np.newaxis]
    data = data.astype(np.float32, copy=False)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    return data


def _mix_stems_at_indices(
    blocks: list[np.ndarray],
    gains: list[float],
    mute: list[bool],
    solo: list[bool],
    src_idx: np.ndarray,
) -> np.ndarray:
    """Mezcla stems en índices fraccionarios del mismo timeline."""
    any_solo = any(solo)
    ch = blocks[0].shape[1]
    out = np.zeros((src_idx.shape[0], ch), dtype=np.float32)
    for i, block in enumerate(blocks):
        if mute[i]:
            continue
        if any_solo and not solo[i]:
            continue
        out += _interp_stereo(block, src_idx) * gains[i]
    return out


def _interp_stereo(block: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """Interpola filas de block (N, C) en índices fraccionarios idx (frames,)."""
    L = block.shape[0]
    if L == 0:
        return np.zeros((idx.shape[0], block.shape[1]), dtype=np.float32)
    idx_clamped = np.clip(idx, 0.0, float(L - 1))
    i0 = np.floor(idx_clamped).astype(np.int64)
    i1 = np.minimum(i0 + 1, L - 1)
    t = (idx_clamped - i0.astype(np.float64)).astype(np.float32)[:, np.newaxis]
    a = block[i0].astype(np.float32)
    b = block[i1].astype(np.float32)
    return a * (1.0 - t) + b * t


def _resample_linear(y: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
    if orig_sr == target_sr:
        return y.astype(np.float32)
    n_out = max(int(round(y.shape[0] * target_sr / orig_sr)), 1)
    x_old = np.linspace(0.0, 1.0, num=y.shape[0], endpoint=False, dtype=np.float64)
    x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False, dtype=np.float64)
    out = np.empty((n_out, y.shape[1]), dtype=np.float32)
    for c in range(y.shape[1]):
        out[:, c] = np.interp(x_new, x_old, y[:, c].astype(np.float64)).astype(np.float32)
    return out


class _NoOpGraphicEQ:
    def set_sample_rate(self, _sr: int) -> None:
        pass

    def flush(self) -> None:
        pass

    def process_inplace(self, _x: np.ndarray) -> None:
        pass

    def band_labels_hz(self) -> list[float]:
        return []

    def band_count(self) -> int:
        return 0

    def get_band_db(self, _index: int) -> float:
        return 0.0

    def set_band_db(self, _index: int, _gain_db: float) -> None:
        pass

    def reset_all_bands(self) -> None:
        pass


def _make_graphic_eq(sample_rate: int):
    try:
        from audio_eq import StreamingGraphicEQ

        return StreamingGraphicEQ(sample_rate=sample_rate)
    except (ImportError, RuntimeError):
        return _NoOpGraphicEQ()


class StemMixerEngine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._names: list[str] = []
        self._blocks: list[np.ndarray] = []
        self._gain: list[float] = []
        self._mute: list[bool] = []
        self._solo: list[bool] = []
        self._sample_rate = 44100
        self._n_channels = 2
        self._length = 0
        self._pos = 0.0
        self._playback_speed = 1.0
        self._preserve_pitch = HAS_LIBROSA
        self._playing = False
        self._stream: sd.OutputStream | None = None
        self._ts_carry = np.zeros((0, 2), dtype=np.float32)
        self._loop_enabled = False
        self._loop_a_ratio = 0.0
        self._loop_b_ratio = 1.0
        self._graphic_eq = _make_graphic_eq(self._sample_rate)
        self._loaded_folder: Path | None = None

    @property
    def loaded(self) -> bool:
        return len(self._blocks) > 0

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def duration_seconds(self) -> float:
        if self._length <= 0 or self._sample_rate <= 0:
            return 0.0
        return self._length / float(self._sample_rate)

    def current_time_seconds(self) -> float:
        with self._lock:
            if self._sample_rate <= 0:
                return 0.0
            return float(self._pos) / float(self._sample_rate)

    def stem_names(self) -> list[str]:
        return list(self._names)

    def position_ratio(self) -> float:
        if self._length <= 0:
            return 0.0
        return float(self._pos) / float(self._length)

    @property
    def playback_speed(self) -> float:
        with self._lock:
            return self._playback_speed

    def set_playback_speed(self, speed: float) -> None:
        """1.0 = normal; 0.5 = mitad de velocidad (más lento); 2.0 = el doble."""
        s = float(speed)
        s = max(0.25, min(4.0, s))
        with self._lock:
            if abs(s - self._playback_speed) > 1e-6:
                self._ts_carry = np.zeros((0, self._n_channels), dtype=np.float32)
            self._playback_speed = s

    @property
    def preserve_pitch(self) -> bool:
        with self._lock:
            return self._preserve_pitch

    def set_preserve_pitch(self, enabled: bool) -> None:
        """Si True y hay librosa, la velocidad no cambia la altura tonal (time-stretch)."""
        with self._lock:
            self._preserve_pitch = bool(enabled) if HAS_LIBROSA else False
            self._ts_carry = np.zeros((0, self._n_channels), dtype=np.float32)

    def load_folder(self, folder: Path) -> tuple[bool, str]:
        self.stop(close_stream=True)
        folder = folder.resolve()
        if not folder.is_dir():
            return False, "La ruta no es una carpeta."

        wavs = sorted(folder.glob("*.wav"))
        if not wavs:
            return False, "No hay archivos .wav en esa carpeta."

        blocks: list[np.ndarray] = []
        names: list[str] = []
        target_sr: int | None = None

        for w in wavs:
            try:
                data, sr = sf.read(str(w), always_2d=True, dtype="float32")
            except OSError as e:
                return False, f"No se pudo leer {w.name}: {e}"

            data = _to_float_stereo(data)
            if target_sr is None:
                target_sr = int(sr)
                self._sample_rate = target_sr
            elif int(sr) != target_sr:
                data = _resample_linear(data, int(sr), target_sr)

            blocks.append(data)
            names.append(w.stem)

        lens = [b.shape[0] for b in blocks]
        n = min(lens)
        if n <= 0:
            return False, "Audio vacío."

        blocks = [b[:n].astype(np.float32) for b in blocks]

        with self._lock:
            self._names = names
            self._blocks = blocks
            self._length = n
            self._pos = 0.0
            self._gain = [1.0] * len(blocks)
            self._mute = [False] * len(blocks)
            self._solo = [False] * len(blocks)
            self._n_channels = blocks[0].shape[1]
            self._ts_carry = np.zeros((0, self._n_channels), dtype=np.float32)
            self._reset_ab_loop_unlocked()
            self._graphic_eq.set_sample_rate(target_sr)
            self._loaded_folder = folder

        return True, f"{len(names)} pistas cargadas ({target_sr} Hz, {n / target_sr:.1f} s)."

    def load_audio_file(self, path: Path) -> tuple[bool, str]:
        """Carga una mezcla estéreo (p. ej. MP3/WAV) sin stems; misma reproducción y velocidad que los stems."""
        self.stop(close_stream=True)
        path = path.resolve()
        if not path.is_file():
            return False, "No es un archivo válido."

        data: np.ndarray | None = None
        sr: int | None = None

        try:
            raw, sr_read = sf.read(str(path), always_2d=True, dtype="float32")
            data = raw
            sr = int(sr_read)
        except OSError:
            try:
                import torchaudio

                wav, sr_t = torchaudio.load(str(path))
                sr = int(sr_t)
                # torchaudio: (canales, muestras) -> (muestras, canales)
                data = wav.detach().cpu().numpy().astype(np.float32).T
            except Exception as e:
                return (
                    False,
                    "No se pudo abrir el archivo. Prueba WAV o FLAC, o instala FFmpeg "
                    f"y vuelve a intentar con MP3/M4A. ({e})",
                )

        assert data is not None and sr is not None
        data = _to_float_stereo(data)
        n = int(data.shape[0])
        if n <= 0:
            return False, "Audio vacío."

        target_sr = sr
        self._sample_rate = target_sr
        blocks = [data.astype(np.float32)]
        names = [path.stem]

        with self._lock:
            self._names = names
            self._blocks = blocks
            self._length = n
            self._pos = 0.0
            self._gain = [1.0]
            self._mute = [False]
            self._solo = [False]
            self._n_channels = blocks[0].shape[1]
            self._ts_carry = np.zeros((0, self._n_channels), dtype=np.float32)
            self._reset_ab_loop_unlocked()
            self._graphic_eq.set_sample_rate(target_sr)
            self._loaded_folder = None

        return True, f"Mezcla: {path.name} ({target_sr} Hz, {n / target_sr:.1f} s)."

    def loaded_folder(self) -> Path | None:
        with self._lock:
            return self._loaded_folder

    def set_gain(self, index: int, value: float) -> None:
        """value en [0, 2] tipico desde UI (0–100% → 0–1, opcional boost)."""
        with self._lock:
            if 0 <= index < len(self._gain):
                self._gain[index] = max(0.0, float(value))

    def set_mute(self, index: int, muted: bool) -> None:
        with self._lock:
            if 0 <= index < len(self._mute):
                self._mute[index] = muted

    def set_solo(self, index: int, solo: bool) -> None:
        with self._lock:
            if 0 <= index < len(self._solo):
                self._solo[index] = solo

    def clear_solo(self) -> None:
        with self._lock:
            for i in range(len(self._solo)):
                self._solo[i] = False

    def play(self) -> tuple[bool, str]:
        with self._lock:
            if not self._blocks:
                return False, "No hay pistas cargadas."
            self._playing = True
        err = self._ensure_stream()
        if err:
            with self._lock:
                self._playing = False
            return False, err
        return True, ""

    def pause(self) -> None:
        with self._lock:
            self._playing = False
            self._ts_carry = np.zeros((0, self._n_channels), dtype=np.float32)
            self._graphic_eq.flush()

    def stop(self, close_stream: bool = False) -> None:
        with self._lock:
            self._playing = False
            self._pos = 0.0
            self._ts_carry = np.zeros((0, self._n_channels), dtype=np.float32)
            self._graphic_eq.flush()
        if close_stream:
            self._close_stream()

    def seek_ratio(self, ratio: float) -> None:
        ratio = max(0.0, min(1.0, ratio))
        with self._lock:
            if self._length > 1:
                self._pos = float(ratio) * float(self._length - 1)
            else:
                self._pos = 0.0
            self._ts_carry = np.zeros((0, self._n_channels), dtype=np.float32)
            self._graphic_eq.flush()

    def eq_band_labels_hz(self) -> list[float]:
        return self._graphic_eq.band_labels_hz()

    def eq_band_count(self) -> int:
        return self._graphic_eq.band_count()

    def eq_get_band_db(self, index: int) -> float:
        with self._lock:
            return self._graphic_eq.get_band_db(index)

    def eq_set_band_db(self, index: int, gain_db: float) -> None:
        with self._lock:
            self._graphic_eq.set_band_db(index, gain_db)

    def eq_reset_flat(self) -> None:
        with self._lock:
            self._graphic_eq.reset_all_bands()

    def _reset_ab_loop_unlocked(self) -> None:
        self._loop_enabled = False
        self._loop_a_ratio = 0.0
        self._loop_b_ratio = 1.0

    def set_loop_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._loop_enabled = bool(enabled)

    def loop_ab_state(self) -> tuple[bool, float, float]:
        with self._lock:
            return (self._loop_enabled, self._loop_a_ratio, self._loop_b_ratio)

    def loop_marker_slider_percent(self, marker_ratio: float) -> float:
        """Posición 0–100 en la misma escala que la barra de tiempo de la GUI."""
        with self._lock:
            L = int(self._length)
            if L <= 1:
                return 0.0
            pos_s = float(marker_ratio) * float(max(L - 1, 1))
            return max(0.0, min(100.0, 100.0 * pos_s / float(L)))

    def clear_ab_loop(self) -> None:
        with self._lock:
            self._reset_ab_loop_unlocked()

    def mark_loop_a_here(self) -> tuple[bool, str]:
        with self._lock:
            if self._length <= 1:
                return False, "No hay audio cargado."
            r = float(self._pos) / float(max(self._length - 1, 1))
            self._loop_a_ratio = max(0.0, min(1.0, r))
            if self._loop_b_ratio < self._loop_a_ratio:
                self._loop_a_ratio, self._loop_b_ratio = self._loop_b_ratio, self._loop_a_ratio
            return True, ""

    def mark_loop_b_here(self) -> tuple[bool, str]:
        with self._lock:
            if self._length <= 1:
                return False, "No hay audio cargado."
            r = float(self._pos) / float(max(self._length - 1, 1))
            self._loop_b_ratio = max(0.0, min(1.0, r))
            if self._loop_b_ratio < self._loop_a_ratio:
                self._loop_a_ratio, self._loop_b_ratio = self._loop_b_ratio, self._loop_a_ratio
            return True, ""

    def _ab_loop_gap_ok_unlocked(self) -> bool:
        if self._length <= 2:
            return False
        denom = float(max(self._length - 1, 1))
        lo = self._loop_a_ratio * denom
        hi = self._loop_b_ratio * denom
        min_gap = max(256.0, 0.03 * float(self._sample_rate))
        return hi > lo + min_gap

    def ab_loop_is_valid(self) -> bool:
        with self._lock:
            return self._ab_loop_gap_ok_unlocked()

    def _maybe_wrap_ab_loop_unlocked(self) -> None:
        if not self._loop_enabled or not self._ab_loop_gap_ok_unlocked():
            return
        denom = float(max(self._length - 1, 1))
        lo = self._loop_a_ratio * denom
        hi = self._loop_b_ratio * denom
        guard = 0
        while self._pos >= hi and guard < 8:
            guard += 1
            self._pos = lo
            self._ts_carry = np.zeros((0, self._n_channels), dtype=np.float32)

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _ensure_stream(self) -> str:
        if self._stream is not None:
            return ""
        try:

            def callback(outdata: np.ndarray, frames: int, _time, status) -> None:
                if status:
                    pass
                out = np.zeros((frames, self._n_channels), dtype=np.float32)
                with self._lock:
                    if not self._playing or not self._blocks:
                        outdata[:] = out
                        return
                    speed = self._playback_speed
                    preserve = self._preserve_pitch and HAS_LIBROSA
                    pos_play = float(self._pos)
                    if pos_play >= self._length - 1:
                        self._playing = False
                        self._pos = 0.0
                        outdata[:] = out
                        return

                    use_vinyl = (not preserve) or (abs(speed - 1.0) < 1e-3)

                    if use_vinyl:
                        j = np.arange(frames, dtype=np.float64)
                        src_idx = pos_play + j * speed
                        edge = (src_idx < float(self._length)).astype(np.float32)[:, np.newaxis]
                        for i, block in enumerate(self._blocks):
                            if self._mute[i]:
                                continue
                            if any(self._solo) and not self._solo[i]:
                                continue
                            g = self._gain[i]
                            out += _interp_stereo(block, src_idx) * g
                        out *= edge
                        self._pos = pos_play + speed * float(frames)
                    else:
                        assert librosa is not None
                        buf = self._ts_carry
                        pv_pos = float(self._pos)
                        speed_f = float(speed)
                        stretch_passes = 0

                        while (
                            buf.shape[0] < frames
                            and pv_pos < float(self._length) - 1.0
                            and stretch_passes < 12
                        ):
                            stretch_passes += 1
                            remaining_src = float(self._length) - pv_pos
                            n_avail = int(np.floor(remaining_src))
                            if n_avail < 32:
                                break
                            n_goal = max(
                                _TS_MIN_SRC_SAMPLES,
                                int(np.ceil(float(frames) * speed_f * 2.5)),
                            )
                            n_in = min(n_goal, n_avail)
                            if n_in < 512:
                                n_in = n_avail

                            idx_line = np.minimum(
                                np.arange(n_in, dtype=np.float64) + pv_pos,
                                float(self._length - 1),
                            )
                            mixed_in = np.clip(
                                _mix_stems_at_indices(
                                    self._blocks,
                                    self._gain,
                                    self._mute,
                                    self._solo,
                                    idx_line,
                                ),
                                -1.0,
                                1.0,
                            )
                            try:
                                y_st = librosa.effects.time_stretch(
                                    mixed_in.T,
                                    rate=speed_f,
                                    hop_length=1024,
                                    n_fft=4096,
                                )
                            except TypeError:
                                y_st = librosa.effects.time_stretch(mixed_in.T, rate=speed_f)
                            seg = y_st.T.astype(np.float32)

                            xfade = min(_TS_CROSSFADE, buf.shape[0], seg.shape[0])
                            if buf.shape[0] == 0:
                                buf = seg
                            elif xfade > 0:
                                fade = np.linspace(
                                    0.0,
                                    1.0,
                                    xfade,
                                    dtype=np.float32,
                                    endpoint=False,
                                )[:, np.newaxis]
                                seam = buf[-xfade:] * (1.0 - fade) + seg[:xfade] * fade
                                buf = np.vstack([buf[:-xfade], seam, seg[xfade:]])
                            else:
                                buf = np.vstack([buf, seg])

                            pv_pos += float(n_in)

                        n_take = min(frames, buf.shape[0])
                        out[:n_take] = buf[:n_take]
                        if n_take < frames:
                            out[n_take:] = 0.0
                        self._ts_carry = buf[n_take:]
                        self._pos = pv_pos

                    out = np.clip(out, -1.0, 1.0)
                    self._graphic_eq.process_inplace(out)
                    self._maybe_wrap_ab_loop_unlocked()
                    if self._pos >= float(self._length):
                        self._playing = False
                        self._pos = 0.0
                    outdata[:] = out

            self._stream = sd.OutputStream(
                samplerate=self._sample_rate,
                channels=self._n_channels,
                dtype="float32",
                callback=callback,
                blocksize=2048,
                latency="low",
            )
            self._stream.start()
        except Exception as e:
            self._stream = None
            return str(e)
        return ""

    def shutdown(self) -> None:
        self.stop(close_stream=True)
