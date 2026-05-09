"""
Interfaz gráfica (CustomTkinter) para separar pistas con Demucs y vista previa mezclada.

Ejecutar:
  .\\.venv\\Scripts\\python.exe gui.py
"""

from __future__ import annotations

import ctypes
import json
import locale
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from separate import MODELS, STEMS, build_demucs_command
from stem_mixer import StemMixerEngine
from youtube_panels import YouTubeMp3Panel, YouTubeVideoPanel
from guitar_focus import extract_guitar_focus

ROOT = Path(__file__).resolve().parent
DEFAULT_OUT = ROOT / "separated"
APP_ICO = ROOT / "assets" / "app.ico"
GUI_SETTINGS_PATH = ROOT / "gui_settings.json"

THEME_SEG_LABELS = ("Oscuro", "Claro")
THEME_LABEL_TO_MODE = {"Oscuro": "dark", "Claro": "light"}

# Identidad en la barra de tareas de Windows (evita agrupar con otras apps Python).
WIN_APP_USER_MODEL_ID = "Usuario.AudioSeparator.DemucsGUI.1"

TAB_SEP = "Separar"
TAB_MIX = "Mezcla"
TAB_YT_MP3 = "YouTube → MP3"
TAB_YT_VID = "Video YouTube"

APP_COPYRIGHT = "© AudioSeparator JrnC"
APP_CREDIT = "desarrollado por jrncarrizo@gmail.com"

# Salida tipo tqdm de Demucs: "  45%|####..."
_TQDM_PCT = re.compile(r"(\d+)\s*%")

STEM_LABELS = ("4 stems (completo)",) + tuple(STEMS)
STEM_DISPLAY_TO_VALUE: dict[str, str | None] = {
    "4 stems (completo)": None,
    "vocals": "vocals",
    "drums": "drums",
    "bass": "bass",
    "other": "other",
}

MODEL_HINTS: dict[str, str] = {
    "htdemucs": "Buen equilibrio calidad y tiempo. Lo más recomendable para empezar.",
    "htdemucs_ft": "Máxima calidad; tarda más y exige más CPU/GPU. Elige esto si puedes esperar.",
    "mdx_extra": "Otro motor de separación (MDX). Útil si quieres comparar resultados con htdemucs.",
    "mdx_extra_q": "Variante más rápida/ligera del MDX extra; algo menos pesada que mdx_extra.",
}

DEVICE_HINTS: dict[str, str] = {
    "auto": "Usa GPU NVIDIA si está disponible; si no, usa solo el procesador.",
    "cpu": "Solo procesador. Elige esto si no tienes GPU NVIDIA o va muy justa de memoria.",
    "cuda": "Obliga a usar GPU NVIDIA (necesitas CUDA). Fallará si no hay GPU compatible.",
}

MODE_HINTS: dict[str, str] = {
    "4 stems (completo)": "Cuatro archivos: voces, batería, bajo y resto instrumental.",
    "vocals": "Dos archivos: solo voces y todo lo demás junto (más rápido que cuatro stems).",
    "drums": "Dos archivos: solo batería/percusión y el resto mezclado.",
    "bass": "Dos archivos: solo bajo y el resto mezclado.",
    "other": "Dos archivos: solo la pista «other» y el resto mezclado.",
}

def _load_saved_appearance_mode() -> str:
    try:
        raw = GUI_SETTINGS_PATH.read_text(encoding="utf-8")
        data = json.loads(raw)
        m = data.get("appearance_mode", "dark")
        if m == "system":
            return "dark"
        if m in ("dark", "light"):
            return m
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return "dark"


def _save_appearance_mode(mode: str) -> None:
    data: dict = {}
    try:
        if GUI_SETTINGS_PATH.is_file():
            data = json.loads(GUI_SETTINGS_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
    except (OSError, json.JSONDecodeError):
        data = {}
    data["appearance_mode"] = mode
    try:
        GUI_SETTINGS_PATH.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass


_INITIAL_APPEARANCE = _load_saved_appearance_mode()
ctk.set_appearance_mode(_INITIAL_APPEARANCE)
ctk.set_default_color_theme("dark-blue")


def _stdio_encoding() -> str:
    for stream in (sys.stdout, sys.stderr):
        enc = getattr(stream, "encoding", None) if stream is not None else None
        if enc:
            return enc
    return locale.getpreferredencoding(False) or "utf-8"


def _windows_set_taskbar_icons(window: ctk.CTk, ico_path: str) -> None:
    """Fuerza pequeño/grande icono en el HWND (la barra de tareas suele ignorar solo iconbitmap)."""
    user32 = ctypes.windll.user32
    WM_SETICON = 0x0080
    ICON_SMALL = 0
    ICON_BIG = 1
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    GA_ROOT = 2

    def load(cx: int, cy: int) -> int:
        h = user32.LoadImageW(None, ico_path, IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
        return int(h) if h else 0

    h_small = load(16, 16) or load(0, 0)
    h_big = load(32, 32) or load(0, 0)
    if not h_small and not h_big:
        return

    try:
        wid = int(window.winfo_id())
    except tk.TclError:
        return
    hwnd = int(user32.GetAncestor(wid, GA_ROOT)) or wid

    if h_small:
        user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_small)
    if h_big:
        user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_big)


def _register_windows_app_user_model_id() -> None:
    """Antes de crear la ventana: Windows asocia el botón de la barra a esta app (no solo a python.exe)."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WIN_APP_USER_MODEL_ID)
    except OSError:
        pass


def _set_window_icon(window: ctk.CTk) -> None:
    """Icono de barra de título y barra de tareas (Windows: .ico + HWND)."""
    if not APP_ICO.is_file():
        return
    path = str(APP_ICO.resolve())
    try:
        window.iconbitmap(path)
    except tk.TclError:
        pass
    if sys.platform == "win32":
        # Tras el primer ciclo de eventos el HWND existe del todo (CustomTk/Tk).
        window.after_idle(lambda: _windows_set_taskbar_icons(window, path))


def _fmt_time(seconds: float) -> str:
    if seconds < 0:
        seconds = 0
    m = int(seconds // 60)
    s = int(seconds % 60)
    return f"{m}:{s:02d}"


def _parse_demucs_progress_pct(line: str) -> int | None:
    m = _TQDM_PCT.search(line)
    if not m:
        return None
    try:
        return max(0, min(100, int(m.group(1))))
    except ValueError:
        return None


def _format_eq_band_hz(hz: float) -> str:
    if hz >= 10000:
        return f"{hz / 1000:.1f} kHz"
    if hz >= 1000:
        return f"{hz / 1000:g} kHz"
    return f"{int(round(hz))} Hz"


class MixerEqDialog(ctk.CTkToplevel):
    """Modal con ecualizador de 6 bandas (solo salida de reproducción en Mezcla)."""

    def __init__(
        self,
        master: ctk.CTk | tk.Toplevel,
        engine: StemMixerEngine,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self._engine = engine
        self._on_closed = on_closed
        self._sliders: list[ctk.CTkSlider] = []

        self.title("Ecualizador")
        self.geometry("440x540")
        self.resizable(False, False)
        try:
            self.transient(master.winfo_toplevel())
        except tk.TclError:
            pass

        bod = ctk.CTkFrame(self, fg_color="transparent")
        bod.pack(fill="both", expand=True, padx=18, pady=18)

        ctk.CTkLabel(
            bod,
            text="Ajuste en dB (−18 … +18) · solo escucha Mezcla, no graba archivo",
            font=ctk.CTkFont(size=13),
            text_color=("gray40", "gray60"),
            wraplength=390,
            justify="left",
        ).pack(anchor="w", pady=(0, 14))

        bands = engine.eq_band_labels_hz()
        for i, hz in enumerate(bands):
            row = ctk.CTkFrame(bod, fg_color="transparent")
            row.pack(fill="x", pady=(0, 10))
            ctk.CTkLabel(row, text=_format_eq_band_hz(hz), width=88, anchor="w", font=ctk.CTkFont(size=13, weight="bold")).pack(
                side="left", padx=(0, 12)
            )
            ctk.CTkLabel(row, text="−", width=16, font=ctk.CTkFont(size=11), text_color="gray55").pack(side="left")
            gd0 = engine.eq_get_band_db(i)

            def make_slider_cmd(idx: int):
                def _cmd(v: float) -> None:
                    self._engine.eq_set_band_db(idx, float(v))

                return _cmd

            sl = ctk.CTkSlider(
                row,
                from_=-18,
                to=18,
                number_of_steps=144,
                width=248,
                command=make_slider_cmd(i),
            )
            sl.set(gd0)
            sl.pack(side="left", padx=(8, 8))
            ctk.CTkLabel(row, text="+", width=16, font=ctk.CTkFont(size=11), text_color="gray55").pack(side="left")
            self._sliders.append(sl)

        btns = ctk.CTkFrame(bod, fg_color="transparent")
        btns.pack(fill="x", pady=(14, 0))
        ctk.CTkButton(
            btns,
            text="Todo plano · 0 dB",
            width=140,
            height=34,
            corner_radius=8,
            fg_color=("gray45", "gray38"),
            hover_color=("gray40", "gray32"),
            command=self._reset_sliders,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            btns,
            text="Cerrar",
            width=100,
            height=34,
            corner_radius=8,
            command=self._close_dialog,
        ).pack(side="left")

        self.protocol("WM_DELETE_WINDOW", self._close_dialog)
        self.after(80, lambda: self._safe_grab())

    def _safe_grab(self) -> None:
        try:
            self.grab_set()
        except tk.TclError:
            pass

    def _reset_sliders(self) -> None:
        self._engine.eq_reset_flat()
        for i, sl in enumerate(self._sliders):
            gd = self._engine.eq_get_band_db(i)
            sl.set(gd)

    def _close_dialog(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        cb = self._on_closed
        self.destroy()
        if cb is not None:
            cb()


class PreviewMixerPanel(ctk.CTkFrame):
    _SCROLL_LABEL_PAD = 28

    def __init__(self, parent: ctk.CTkFrame) -> None:
        super().__init__(parent, fg_color="transparent")
        self._engine = StemMixerEngine()
        self._scroll_inner: ctk.CTkScrollableFrame | None = None
        self._tracks_holder: ctk.CTkFrame | None = None
        self._last_scroll_canvas_h: int | None = None
        self._mute_checks: list[ctk.CTkCheckBox] = []
        self._solo_checks: list[ctk.CTkCheckBox] = []
        self._suppress_seek_command = 0
        self._user_marked_loop_points = False
        self._eq_modal: MixerEqDialog | None = None
        self._guitar_job_running = False
        self._guitar_mode_var = tk.StringVar(value="Natural")

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", pady=(0, 10))
        ctk.CTkButton(
            top,
            text="Cargar carpeta de stems…",
            command=self._load_folder,
            width=205,
            corner_radius=8,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).pack(side="left")
        ctk.CTkButton(
            top,
            text="Cargar archivo de audio…",
            command=self._load_audio_file,
            width=200,
            corner_radius=8,
            font=ctk.CTkFont(size=13),
            fg_color=("gray45", "gray38"),
            hover_color=("gray40", "gray32"),
        ).pack(side="left", padx=(10, 0))
        ctk.CTkButton(
            top,
            text="Ecualizador…",
            command=self._open_eq_modal,
            width=130,
            corner_radius=8,
            font=ctk.CTkFont(size=13),
            fg_color=("gray42", "gray32"),
            hover_color=("gray38", "gray28"),
        ).pack(side="left", padx=(10, 0))
        ctk.CTkButton(
            top,
            text="Guitarra (desde other)…",
            command=self._extract_guitar_from_other,
            width=190,
            corner_radius=8,
            font=ctk.CTkFont(size=13),
            fg_color=("#6b4f1d", "#6b4f1d"),
            hover_color=("#5a4218", "#5a4218"),
        ).pack(side="left", padx=(10, 0))
        ctk.CTkComboBox(
            top,
            values=["Natural", "Agresivo"],
            width=120,
            corner_radius=8,
            state="readonly",
            variable=self._guitar_mode_var,
            font=ctk.CTkFont(size=12),
        ).pack(side="left", padx=(8, 0))
        self._status = ctk.CTkLabel(top, text="Sin pistas cargadas.", text_color="gray60")
        self._status.pack(side="left", padx=(16, 0))

        transport = ctk.CTkFrame(self, fg_color="transparent")
        transport.pack(fill="x", pady=(0, 12))
        for txt, cmd in (
            ("▶  Reproducir", self._play),
            ("⏸  Pausa", self._pause),
            ("⏹  Detener", self._stop),
            ("Quitar solo", self._clear_solo),
        ):
            ctk.CTkButton(
                transport,
                text=txt,
                command=cmd,
                width=120,
                corner_radius=8,
                fg_color=("gray40", "gray35"),
                hover_color=("gray35", "gray30"),
            ).pack(side="left", padx=(0, 8))

        speed_fr = ctk.CTkFrame(self, fg_color="transparent")
        speed_fr.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(speed_fr, text="Velocidad", font=ctk.CTkFont(size=13, weight="bold")).pack(
            side="left", padx=(0, 10)
        )
        self._speed_slider = ctk.CTkSlider(
            speed_fr,
            from_=25,
            to=400,
            number_of_steps=375,
            width=240,
            command=self._on_playback_speed_slider,
        )
        self._speed_slider.set(100)
        self._speed_slider.pack(side="left", padx=(0, 10))
        self._speed_label = ctk.CTkLabel(
            speed_fr,
            text="100 % (normal)",
            font=ctk.CTkFont(size=13),
            text_color=("gray45", "gray65"),
            width=130,
            anchor="w",
        )
        self._speed_label.pack(side="left")
        try:
            self._speed_label.configure(cursor="hand2")
        except tk.TclError:
            pass
        self._speed_label.bind("<Button-1>", lambda _e: self._reset_playback_speed())

        ctk.CTkButton(
            speed_fr,
            text="Normal · 100 %",
            width=118,
            height=28,
            corner_radius=8,
            fg_color=("gray45", "gray38"),
            hover_color=("gray40", "gray32"),
            font=ctk.CTkFont(size=12),
            command=self._reset_playback_speed,
        ).pack(side="left", padx=(8, 16))

        ctk.CTkLabel(speed_fr, text="Tiempo", font=ctk.CTkFont(size=13, weight="bold")).pack(
            side="left", padx=(0, 10)
        )
        time_col = ctk.CTkFrame(speed_fr, fg_color="transparent")
        time_col.pack(side="left", padx=(0, 12), fill="x")
        self._position_slider = ctk.CTkSlider(
            time_col,
            from_=0,
            to=100,
            number_of_steps=500,
            width=320,
            command=self._on_seek_slider,
            state="disabled",
        )
        self._position_slider.set(0)
        self._position_slider.pack(side="top", fill="x")
        self._loop_marker_canvas = tk.Canvas(
            time_col,
            height=12,
            highlightthickness=0,
            borderwidth=0,
            bg=self._mixer_timeline_bg(),
        )
        self._loop_marker_canvas.pack(side="top", fill="x", pady=(4, 0))
        self._loop_marker_canvas.bind("<Configure>", lambda _e: self._draw_loop_markers())
        ctk.CTkLabel(
            time_col,
            text="Marcadores bucle: A azul · B rojo",
            font=ctk.CTkFont(size=11),
            text_color=("gray42", "gray58"),
            anchor="w",
        ).pack(side="top", anchor="w")
        self._time_label = ctk.CTkLabel(
            speed_fr,
            text="0:00 / 0:00",
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self._time_label.pack(side="left")

        loop_fr = ctk.CTkFrame(self, fg_color="transparent")
        loop_fr.pack(fill="x", pady=(0, 10))
        self._loop_repeat_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            loop_fr,
            text="Repetir tramo (A–B)",
            variable=self._loop_repeat_var,
            command=self._on_loop_repeat_toggle,
            font=ctk.CTkFont(size=12),
        ).pack(side="left")
        ctk.CTkButton(
            loop_fr,
            text="Marcar A",
            command=self._mark_loop_a,
            width=78,
            height=28,
            corner_radius=8,
            fg_color=("gray45", "gray38"),
            hover_color=("gray40", "gray32"),
            font=ctk.CTkFont(size=12),
        ).pack(side="left", padx=(12, 6))
        ctk.CTkButton(
            loop_fr,
            text="Marcar B",
            command=self._mark_loop_b,
            width=78,
            height=28,
            corner_radius=8,
            fg_color=("gray45", "gray38"),
            hover_color=("gray40", "gray32"),
            font=ctk.CTkFont(size=12),
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            loop_fr,
            text="Quitar bucle",
            command=self._clear_ab_loop_ui,
            width=100,
            height=28,
            corner_radius=8,
            fg_color=("gray45", "gray38"),
            hover_color=("gray40", "gray32"),
            font=ctk.CTkFont(size=12),
        ).pack(side="left", padx=(0, 12))
        self._loop_range_label = ctk.CTkLabel(
            loop_fr,
            text="A: —    B: —",
            font=ctk.CTkFont(size=12),
            text_color=("gray40", "gray60"),
            anchor="w",
        )
        self._loop_range_label.pack(side="left")

        self._tracks_holder = ctk.CTkFrame(self, fg_color="transparent")
        self._tracks_holder.pack(fill="both", expand=True)
        self._tracks_holder.bind("<Configure>", lambda _e: self._sync_tracks_viewport_height())

        self._scroll_inner = ctk.CTkScrollableFrame(
            self._tracks_holder,
            label_text="",
            height=240,
            corner_radius=10,
        )
        self._scroll_inner.pack(fill="both", expand=True)

        self.after(250, self._tick_time)

    def shutdown(self) -> None:
        self._engine.shutdown()

    def _on_eq_modal_closed(self) -> None:
        self._eq_modal = None

    def _open_eq_modal(self) -> None:
        if self._engine.eq_band_count() < 1:
            messagebox.showinfo(
                "Ecualizador",
                "No está disponible porque falta scipy en este entorno.\n"
                "Instalá dependencias con INSTALAR.bat o: pip install scipy",
            )
            return
        root = self.winfo_toplevel()
        if self._eq_modal is not None:
            try:
                if self._eq_modal.winfo_exists():
                    self._eq_modal.lift()
                    self._eq_modal.focus_force()
                    return
            except tk.TclError:
                self._eq_modal = None
        self._eq_modal = MixerEqDialog(root, self._engine, on_closed=self._on_eq_modal_closed)

    def _extract_guitar_from_other(self) -> None:
        if self._guitar_job_running:
            return
        folder = self._engine.loaded_folder()
        if folder is None:
            messagebox.showinfo(
                "Guitarra",
                "Esta función necesita que cargues una carpeta de stems (Demucs).\n"
                "Cargá una carpeta que contenga other.wav y vuelve a intentar.",
            )
            return

        other_path = folder / "other.wav"
        if not other_path.is_file():
            # fallback: buscar por nombre aproximado
            cand = next(iter(folder.glob("*other*.wav")), None)
            if cand is None:
                messagebox.showwarning(
                    "Guitarra",
                    "No encontré other.wav en esa carpeta.\n"
                    "Asegúrate de estar en la carpeta final de Demucs (donde están vocals/drums/bass/other).",
                )
                return
            other_path = cand

        out_path = folder / "guitar_focus.wav"
        if out_path.is_file():
            if not messagebox.askyesno(
                "Guitarra",
                "Ya existe guitar_focus.wav.\n¿Querés reemplazarlo?",
            ):
                return

        self._guitar_job_running = True
        mode = str(self._guitar_mode_var.get() or "Natural")
        self._status.configure(text=f"Generando guitarra ({mode})…", text_color=("gray60", "gray60"))

        def worker() -> None:
            ok, msg = extract_guitar_focus(other_path, out_path, mode=mode)

            def done() -> None:
                self._guitar_job_running = False
                if ok:
                    self._status.configure(text=msg, text_color=("#2fa572", "#2fa572"))
                    # recargar carpeta para que aparezca como nueva pista
                    self._engine.load_folder(folder)
                    self._rebuild_rows()
                    self._update_time_display()
                else:
                    self._status.configure(text=msg, text_color=("#c94c4c", "#c94c4c"))
                    messagebox.showerror("Guitarra", msg)

            try:
                self.after(0, done)
            except tk.TclError:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _sync_tracks_viewport_height(self) -> None:
        if self._tracks_holder is None or self._scroll_inner is None:
            return
        self.update_idletasks()
        try:
            h = self._tracks_holder.winfo_height()
        except tk.TclError:
            return
        if h < 72:
            return
        canvas_h = max(120, h - self._SCROLL_LABEL_PAD)
        if self._last_scroll_canvas_h == canvas_h:
            return
        self._last_scroll_canvas_h = canvas_h
        self._scroll_inner.configure(height=canvas_h)

    def _set_stem_gain(self, stem_idx: int, value: float) -> None:
        self._engine.set_gain(stem_idx, max(0.0, float(value) / 100.0))

    def _load_folder(self) -> None:
        d = filedialog.askdirectory(title="Carpeta con archivos .wav de stems")
        if not d:
            return
        ok, msg = self._engine.load_folder(Path(d))
        self._status.configure(text=msg, text_color=("#2fa572", "#2fa572") if ok else ("#c94c4c", "#c94c4c"))
        if not ok:
            messagebox.showerror("Carga", msg)
            return
        self._sync_loop_after_new_track()
        self._rebuild_rows()
        self._update_time_display()

    def _load_audio_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Archivo de música (mezcla completa o cualquier audio)",
            filetypes=[
                (
                    "Audio",
                    "*.wav *.flac *.ogg *.mp3 *.m4a *.aac *.wma *.opus",
                ),
                ("Todos los archivos", "*.*"),
            ],
        )
        if not path:
            return
        ok, msg = self._engine.load_audio_file(Path(path))
        self._status.configure(text=msg, text_color=("#2fa572", "#2fa572") if ok else ("#c94c4c", "#c94c4c"))
        if not ok:
            messagebox.showerror("Carga", msg)
            return
        self._sync_loop_after_new_track()
        self._rebuild_rows()
        self._update_time_display()

    def load_folder_auto(self, folder: Path) -> None:
        ok, msg = self._engine.load_folder(folder)
        self._status.configure(text=msg, text_color=("#2fa572", "#2fa572") if ok else ("#c94c4c", "#c94c4c"))
        if ok:
            self._sync_loop_after_new_track()
            self._rebuild_rows()
            self._update_time_display()

    def _rebuild_rows(self) -> None:
        assert self._scroll_inner is not None
        for w in self._scroll_inner.winfo_children():
            w.destroy()
        self._mute_checks.clear()
        self._solo_checks.clear()

        names = self._engine.stem_names()
        for i, name in enumerate(names):
            row = i
            ctk.CTkLabel(self._scroll_inner, text=name, anchor="w").grid(
                row=row, column=0, sticky="w", pady=6
            )

            def make_slider_cmd(idx: int):
                def _cmd(v: float) -> None:
                    self._set_stem_gain(idx, v)

                return _cmd

            slider = ctk.CTkSlider(
                self._scroll_inner,
                from_=0,
                to=150,
                number_of_steps=150,
                command=make_slider_cmd(i),
                width=260,
            )
            slider.set(100)
            slider.grid(row=row, column=1, sticky="ew", padx=(8, 12), pady=6)

            var_m = tk.BooleanVar(value=False)
            var_s = tk.BooleanVar(value=False)

            def make_mute(idx: int, var: tk.BooleanVar):
                def _m() -> None:
                    self._engine.set_mute(idx, var.get())

                return _m

            def make_solo(idx: int, var: tk.BooleanVar):
                def _s() -> None:
                    self._engine.set_solo(idx, var.get())

                return _s

            mb = ctk.CTkCheckBox(
                self._scroll_inner,
                text="M",
                width=52,
                font=ctk.CTkFont(size=13),
                variable=var_m,
                command=make_mute(i, var_m),
            )
            mb.grid(row=row, column=2, padx=8)
            sb = ctk.CTkCheckBox(
                self._scroll_inner,
                text="S",
                width=52,
                font=ctk.CTkFont(size=13),
                variable=var_s,
                command=make_solo(i, var_s),
            )
            sb.grid(row=row, column=3, padx=8)
            self._mute_checks.append(mb)
            self._solo_checks.append(sb)

        self._scroll_inner.columnconfigure(1, weight=1)
        self.after_idle(self._sync_tracks_viewport_height)

    def _play(self) -> None:
        ok, err = self._engine.play()
        if not ok:
            messagebox.showerror("Reproducir", err or "No se pudo iniciar la reproducción.")

    def _pause(self) -> None:
        self._engine.pause()

    def _stop(self) -> None:
        self._engine.stop(close_stream=False)

    def _clear_solo(self) -> None:
        self._engine.clear_solo()
        for cb in self._solo_checks:
            cb.deselect()

    def _speed_pct_to_label(self, pct: float) -> str:
        p = int(round(pct))
        if p == 100:
            return "100 % (normal)"
        return f"{p} %"

    def _on_playback_speed_slider(self, value: float) -> None:
        pct = float(value)
        self._engine.set_playback_speed(pct / 100.0)
        self._speed_label.configure(text=self._speed_pct_to_label(pct))

    def _reset_playback_speed(self) -> None:
        self._speed_slider.set(100)
        self._engine.set_playback_speed(1.0)
        self._speed_label.configure(text=self._speed_pct_to_label(100))

    def _mixer_timeline_bg(self) -> str:
        return "#383838" if ctk.get_appearance_mode() == "Dark" else "#d4d4d4"

    def _draw_loop_markers(self) -> None:
        c = getattr(self, "_loop_marker_canvas", None)
        if c is None:
            return
        try:
            w = max(int(c.winfo_width()), 4)
            h = max(int(c.winfo_height()), 8)
        except tk.TclError:
            return
        bg = self._mixer_timeline_bg()
        try:
            if str(c.cget("bg")) != bg:
                c.configure(bg=bg)
        except tk.TclError:
            pass
        c.delete("all")
        if not self._user_marked_loop_points:
            return
        if self._engine.duration_seconds <= 0:
            return
        _, ra, rb = self._engine.loop_ab_state()
        pa = self._engine.loop_marker_slider_percent(ra)
        pb = self._engine.loop_marker_slider_percent(rb)
        xa = int(round((pa / 100.0) * max(w - 1, 1)))
        xb = int(round((pb / 100.0) * max(w - 1, 1)))
        xa = max(0, min(w - 1, xa))
        xb = max(0, min(w - 1, xb))
        color_a = "#2563eb"
        color_b = "#dc2626"
        for x, col in ((xa, color_a), (xb, color_b)):
            c.create_rectangle(x - 1, 0, x + 2, h, fill=col, outline=col)

    def _sync_loop_after_new_track(self) -> None:
        self._user_marked_loop_points = False
        self._loop_repeat_var.set(False)
        self._refresh_loop_ab_label()

    def _on_loop_repeat_toggle(self) -> None:
        want = bool(self._loop_repeat_var.get())
        if want and not self._engine.ab_loop_is_valid():
            messagebox.showinfo(
                "Bucle A–B",
                "Primero ubicá el cursor en el tiempo (reproduciendo o con la barra), "
                "pulsa «Marcar A» en el inicio del tramo y «Marcar B» en el final. "
                "Tiene que haber un trecho razonable entre A y B.",
            )
            self._loop_repeat_var.set(False)
            return
        self._engine.set_loop_enabled(want)

    def _mark_loop_a(self) -> None:
        ok, msg = self._engine.mark_loop_a_here()
        if not ok:
            messagebox.showwarning("Marcar A", msg)
            return
        self._user_marked_loop_points = True
        self._refresh_loop_ab_label()

    def _mark_loop_b(self) -> None:
        ok, msg = self._engine.mark_loop_b_here()
        if not ok:
            messagebox.showwarning("Marcar B", msg)
            return
        self._user_marked_loop_points = True
        self._refresh_loop_ab_label()

    def _clear_ab_loop_ui(self) -> None:
        self._user_marked_loop_points = False
        self._loop_repeat_var.set(False)
        self._engine.clear_ab_loop()
        self._refresh_loop_ab_label()

    def _refresh_loop_ab_label(self) -> None:
        _en, ra, rb = self._engine.loop_ab_state()
        dur = self._engine.duration_seconds
        if dur <= 0:
            self._loop_range_label.configure(text="A: —    B: —")
            self._draw_loop_markers()
            return
        ta = ra * dur
        tb = rb * dur
        hint = ""
        if _en:
            hint = "   · ON"
        self._loop_range_label.configure(text=f"A: {_fmt_time(ta)}    B: {_fmt_time(tb)}{hint}")
        self._draw_loop_markers()

    def _on_seek_slider(self, value: float) -> None:
        if self._suppress_seek_command > 0:
            return
        if self._engine.duration_seconds <= 0:
            return
        self._engine.seek_ratio(float(value) / 100.0)

    def _update_time_display(self) -> None:
        dur = self._engine.duration_seconds
        cur = self._engine.current_time_seconds()
        self._time_label.configure(text=f"{_fmt_time(cur)} / {_fmt_time(dur)}")
        if dur > 0:
            self._position_slider.configure(state="normal")
            pct = max(0.0, min(100.0, 100.0 * cur / dur))
            self._suppress_seek_command += 1
            try:
                self._position_slider.set(pct)
            finally:
                self._suppress_seek_command -= 1
        else:
            self._suppress_seek_command += 1
            try:
                self._position_slider.set(0)
            finally:
                self._suppress_seek_command -= 1
            self._position_slider.configure(state="disabled")
        self._refresh_loop_ab_label()

    def _tick_time(self) -> None:
        self._update_time_display()
        self.after(250, self._tick_time)


class SeparatorGUI(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Separador de pistas · Demucs")
        _set_window_icon(self)
        self.minsize(820, 680)
        self.geometry("920x780")

        self._paths: list[Path] = []
        self._log_queue: queue.Queue[str | None] = queue.Queue()
        self._running = False
        self._sep_out_dir: Path | None = None
        self._sep_model_name: str | None = None
        self._sep_last_inputs: list[Path] = []

        main = ctk.CTkFrame(self, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=18, pady=18)

        head = ctk.CTkFrame(main, fg_color="transparent")
        head.pack(fill="x", pady=(0, 14))
        head_l = ctk.CTkFrame(head, fg_color="transparent")
        head_l.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            head_l,
            text="Audio Separator",
            font=ctk.CTkFont(family="Segoe UI", size=26, weight="bold"),
        ).pack(anchor="w", pady=(0, 4))
        ctk.CTkLabel(
            head_l,
            text="Separación Demucs · Mezcla · YouTube (MP3 / video)",
            font=ctk.CTkFont(size=14),
            text_color=("gray50", "gray65"),
        ).pack(anchor="w")

        seg_fr = ctk.CTkFrame(head, fg_color="transparent")
        seg_fr.pack(side="right", anchor="ne")
        ctk.CTkLabel(seg_fr, text="Tema", font=ctk.CTkFont(size=12)).pack(anchor="e", pady=(0, 4))
        theme_init = next(
            (lab for lab, m in THEME_LABEL_TO_MODE.items() if m == _INITIAL_APPEARANCE),
            "Oscuro",
        )
        self._theme_seg = ctk.CTkSegmentedButton(
            seg_fr,
            values=list(THEME_SEG_LABELS),
            command=self._on_theme_segment,
            font=ctk.CTkFont(size=12),
            height=32,
            corner_radius=8,
        )
        self._theme_seg.pack(anchor="e")
        self._theme_seg.set(theme_init)

        # Pie anclado abajo primero; si no, el Tabview con expand se come todo el alto y el pie queda fuera de pantalla.
        foot = ctk.CTkFrame(main, fg_color="transparent")
        foot.pack(side="bottom", fill="x", pady=(10, 0))
        ctk.CTkLabel(
            foot,
            text=APP_COPYRIGHT,
            font=ctk.CTkFont(size=12),
            text_color=("gray35", "gray65"),
        ).pack(anchor="center")
        ctk.CTkLabel(
            foot,
            text=APP_CREDIT,
            font=ctk.CTkFont(size=12),
            text_color=("gray35", "gray65"),
        ).pack(anchor="center")

        self._tabview = ctk.CTkTabview(main, height=620, corner_radius=12, border_width=1)
        self._tabview.pack(fill="both", expand=True, pady=(0, 8))

        tab_sep = self._tabview.add(TAB_SEP)
        tab_mix = self._tabview.add(TAB_MIX)
        tab_ytmp3 = self._tabview.add(TAB_YT_MP3)
        tab_ytvid = self._tabview.add(TAB_YT_VID)

        YouTubeMp3Panel(tab_ytmp3).pack(fill="both", expand=True)
        YouTubeVideoPanel(tab_ytvid).pack(fill="both", expand=True)

        tab_sep.columnconfigure(0, weight=1)
        tab_sep.rowconfigure(1, weight=1)
        tab_sep.rowconfigure(9, weight=2)

        ctk.CTkLabel(tab_sep, text="Archivos de audio", font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, sticky="w", pady=(4, 6)
        )

        list_fr = ctk.CTkFrame(tab_sep, fg_color=("gray85", "gray17"), corner_radius=10)
        list_fr.grid(row=1, column=0, columnspan=3, sticky="nsew", pady=(0, 10))
        list_fr.rowconfigure(0, weight=1)
        list_fr.columnconfigure(0, weight=1)

        self._listbox = tk.Listbox(
            list_fr,
            height=9,
            selectmode=tk.EXTENDED,
            bg="#2b2b2b",
            fg="#dce4ee",
            selectbackground="#1f538d",
            selectforeground="#ffffff",
            borderwidth=0,
            highlightthickness=0,
            font=("Segoe UI", 11),
        )
        self._listbox.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)

        sb = ctk.CTkScrollbar(list_fr, command=self._listbox.yview, orientation="vertical")
        sb.grid(row=0, column=1, sticky="ns", pady=8)
        self._listbox.configure(yscrollcommand=sb.set)
        self._apply_listbox_theme()

        btn_fr = ctk.CTkFrame(tab_sep, fg_color="transparent")
        btn_fr.grid(row=2, column=0, columnspan=3, sticky="w", pady=(0, 12))
        ctk.CTkButton(
            btn_fr,
            text="Añadir archivos…",
            command=self._add_files,
            width=160,
            corner_radius=8,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            btn_fr,
            text="Quitar seleccionados",
            command=self._remove_selected,
            width=170,
            corner_radius=8,
            fg_color=("gray45", "gray38"),
            hover_color=("gray40", "gray32"),
        ).pack(side="left")

        ctk.CTkLabel(tab_sep, text="Carpeta de salida", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=3, column=0, sticky="w", pady=(8, 4)
        )
        self._out_var = tk.StringVar(value=str(DEFAULT_OUT))
        out_entry = ctk.CTkEntry(tab_sep, textvariable=self._out_var, height=36, corner_radius=8)
        out_entry.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        ctk.CTkButton(tab_sep, text="Examinar…", command=self._browse_out, width=100, corner_radius=8).grid(
            row=4, column=2, sticky="e", padx=(12, 0), pady=(0, 10)
        )

        opts = ctk.CTkFrame(tab_sep, fg_color="transparent")
        opts.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(0, 8))

        opts_row = ctk.CTkFrame(opts, fg_color="transparent")
        opts_row.pack(fill="x")

        ctk.CTkLabel(opts_row, text="Modelo").pack(side="left")
        self._model_combo = ctk.CTkComboBox(
            opts_row,
            values=list(MODELS),
            width=190,
            corner_radius=8,
            state="readonly",
            command=lambda _v: self._refresh_option_hints(),
        )
        self._model_combo.set("htdemucs")
        self._model_combo.pack(side="left", padx=(10, 28))

        ctk.CTkLabel(opts_row, text="Dispositivo").pack(side="left")
        self._device_combo = ctk.CTkComboBox(
            opts_row,
            values=["auto", "cpu", "cuda"],
            width=110,
            corner_radius=8,
            state="readonly",
            command=lambda _v: self._refresh_option_hints(),
        )
        self._device_combo.set("auto")
        self._device_combo.pack(side="left", padx=(10, 28))

        ctk.CTkLabel(opts_row, text="Modo").pack(side="left")
        self._stem_combo = ctk.CTkComboBox(
            opts_row,
            values=list(STEM_LABELS),
            width=210,
            corner_radius=8,
            state="readonly",
            command=lambda _v: self._refresh_option_hints(),
        )
        self._stem_combo.set("4 stems (completo)")
        self._stem_combo.pack(side="left", padx=(10, 0))

        self._option_hints = ctk.CTkLabel(
            opts,
            text="",
            wraplength=820,
            justify="left",
            anchor="w",
            font=ctk.CTkFont(size=12),
            text_color=("gray38", "gray58"),
        )
        self._option_hints.pack(fill="x", pady=(12, 4), anchor="w")

        self._run_btn = ctk.CTkButton(
            tab_sep,
            text="Separar pistas",
            command=self._run,
            height=42,
            width=200,
            corner_radius=10,
            font=ctk.CTkFont(size=15, weight="bold"),
        )
        self._run_btn.grid(row=6, column=0, sticky="w", pady=(4, 12))

        prog_fr = ctk.CTkFrame(tab_sep, fg_color="transparent")
        prog_fr.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(4, 6))
        prog_fr.columnconfigure(1, weight=1)
        ctk.CTkLabel(prog_fr, text="Progreso", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=0, column=0, sticky="w", padx=(0, 12)
        )
        self._sep_status = ctk.CTkLabel(
            prog_fr,
            text="En espera",
            font=ctk.CTkFont(size=13),
            text_color=("gray40", "gray60"),
        )
        self._sep_status.grid(row=0, column=1, sticky="w")
        self._sep_progress = ctk.CTkProgressBar(
            prog_fr,
            mode="determinate",
            height=14,
            corner_radius=6,
        )
        self._sep_progress.set(0)
        self._sep_progress.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))

        ctk.CTkLabel(tab_sep, text="Salida del proceso", font=ctk.CTkFont(size=14, weight="bold")).grid(
            row=8, column=0, sticky="w", pady=(10, 4)
        )
        self._log = ctk.CTkTextbox(tab_sep, height=200, corner_radius=10, font=ctk.CTkFont(family="Consolas", size=12))
        self._log.grid(row=9, column=0, columnspan=3, sticky="nsew", pady=(0, 0))
        self._log.configure(state="disabled")

        self._mixer_panel = PreviewMixerPanel(tab_mix)
        self._mixer_panel.pack(fill="both", expand=True)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._drain_log_queue)
        self._refresh_option_hints()

    def _on_theme_segment(self, label: str) -> None:
        mode = THEME_LABEL_TO_MODE.get(label, "dark")
        ctk.set_appearance_mode(mode)
        _save_appearance_mode(mode)
        self._apply_listbox_theme()

    def _apply_listbox_theme(self) -> None:
        """El listado de archivos es un tk.Listbox; CustomTkinter no lo retinta solo."""
        try:
            if ctk.get_appearance_mode() == "Dark":
                self._listbox.configure(
                    bg="#2b2b2b",
                    fg="#dce4ee",
                    selectbackground="#1f538d",
                    selectforeground="#ffffff",
                )
            else:
                self._listbox.configure(
                    bg="#ebebeb",
                    fg="#1c1c1c",
                    selectbackground="#1f538d",
                    selectforeground="#ffffff",
                )
        except tk.TclError:
            pass

    def _refresh_option_hints(self, _unused: str | None = None) -> None:
        m = self._model_combo.get()
        d = self._device_combo.get()
        s = self._stem_combo.get()
        lines = [
            f"Modelo — {MODEL_HINTS.get(m, '')}",
            f"Dispositivo — {DEVICE_HINTS.get(d, '')}",
            f"Modo — {MODE_HINTS.get(s, '')}",
        ]
        self._option_hints.configure(text="\n".join(lines))

    def _on_close(self) -> None:
        self._mixer_panel.shutdown()
        self.destroy()

    def _append_log(self, text: str) -> None:
        self._log.configure(state="normal")
        self._log.insert("end", text)
        self._log.see("end")
        self._log.configure(state="disabled")

    def _apply_sep_percent(self, pct: int) -> None:
        try:
            self._sep_progress.set(pct / 100.0)
            self._sep_status.configure(
                text=f"Separando… {pct}%",
                text_color=("gray25", "gray75"),
            )
        except tk.TclError:
            pass

    def _drain_log_queue(self) -> None:
        try:
            while True:
                item = self._log_queue.get_nowait()
                if item is None:
                    break
                self._append_log(item)
        except queue.Empty:
            pass
        self.after(100, self._drain_log_queue)

    def _sync_listbox(self) -> None:
        self._listbox.delete(0, tk.END)
        for p in self._paths:
            self._listbox.insert(tk.END, str(p))

    def _add_files(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Archivos de audio",
            filetypes=[
                ("Audio", "*.mp3 *.wav *.flac *.ogg *.m4a *.aac *.wma"),
                ("Todos los archivos", "*.*"),
            ],
        )
        for p in paths:
            path = Path(p)
            if path not in self._paths:
                self._paths.append(path)
        self._sync_listbox()

    def _remove_selected(self) -> None:
        sel = list(self._listbox.curselection())
        sel.reverse()
        for i in sel:
            del self._paths[i]
        self._sync_listbox()

    def _browse_out(self) -> None:
        d = filedialog.askdirectory(title="Carpeta de salida", initialdir=self._out_var.get())
        if d:
            self._out_var.set(d)

    def _two_stems_arg(self) -> str | None:
        return STEM_DISPLAY_TO_VALUE.get(self._stem_combo.get())

    def _run(self) -> None:
        if self._running:
            return
        if not self._paths:
            messagebox.showwarning("Sin archivos", "Añade al menos un archivo de audio.")
            return
        for p in self._paths:
            if not p.is_file():
                messagebox.showerror("Archivo no encontrado", f"No existe:\n{p}")
                return

        out = Path(self._out_var.get().strip() or str(DEFAULT_OUT))
        model = self._model_combo.get()
        device = self._device_combo.get()
        two = self._two_stems_arg()

        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Carpeta", f"No se pudo crear la carpeta de salida:\n{e}")
            return

        cmd = build_demucs_command(self._paths, model, out, device, two)

        self._sep_out_dir = out
        self._sep_model_name = model
        self._sep_last_inputs = list(self._paths)

        self._running = True
        self._run_btn.configure(state="disabled")
        self._sep_progress.set(0)
        self._apply_sep_percent(0)
        self._append_log(f"\n---\nEjecutando:\n{' '.join(cmd)}\n\n")

        def worker() -> None:
            exit_code = 1
            last_pct = -1
            popen_kw: dict = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "encoding": _stdio_encoding(),
                "errors": "replace",
                "bufsize": 1,
                "cwd": str(ROOT),
            }
            if sys.platform == "win32":
                popen_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
            try:
                proc = subprocess.Popen(cmd, **popen_kw)
                assert proc.stdout is not None
                for line in proc.stdout:
                    self._log_queue.put(line)
                    pct = _parse_demucs_progress_pct(line)
                    if pct is not None and pct != last_pct:
                        last_pct = pct
                        self.after(0, lambda p=pct: self._apply_sep_percent(p))
                exit_code = proc.wait()
                self._log_queue.put(
                    f"\n{'Listo.' if exit_code == 0 else f'Error (código {exit_code}).'}\n"
                )
            except Exception as e:
                self._log_queue.put(f"\nError: {e}\n")
                exit_code = 1
            finally:
                self._log_queue.put(None)
                self.after(0, lambda ec=exit_code: self._run_finished(ec))

        threading.Thread(target=worker, daemon=True).start()

    def _run_finished(self, exit_code: int = 1) -> None:
        self._running = False
        self._run_btn.configure(state="normal")
        try:
            if exit_code == 0:
                self._sep_progress.set(1.0)
                self._sep_status.configure(
                    text="Separación terminada · 100%",
                    text_color=("#2fa572", "#2fa572"),
                )
            else:
                self._sep_status.configure(
                    text="Terminado con error o cancelación.",
                    text_color=("#c94c4c", "#d98585"),
                )
        except tk.TclError:
            pass

        if exit_code != 0:
            return
        out = self._sep_out_dir
        mname = self._sep_model_name
        if out is None or mname is None:
            return
        for p in reversed(self._sep_last_inputs):
            folder = out / mname / p.stem
            if folder.is_dir() and any(folder.glob("*.wav")):
                self._mixer_panel.load_folder_auto(folder)
                try:
                    self._tabview.set(TAB_MIX)
                except tk.TclError:
                    pass
                break


def main() -> None:
    _register_windows_app_user_model_id()
    app = SeparatorGUI()
    app.mainloop()


if __name__ == "__main__":
    main()
