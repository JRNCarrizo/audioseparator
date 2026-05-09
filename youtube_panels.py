"""Pestañas YouTube → MP3 y descarga de video (yt-dlp)."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from youtube_tools import mp3_command, parse_ytdlp_pct, stdio_encoding, video_command

_ROOT = Path(__file__).resolve().parent
DEFAULT_MP3_DIR = _ROOT / "youtube_downloads" / "mp3"
DEFAULT_VIDEO_DIR = _ROOT / "youtube_downloads" / "video"


def open_folder_in_explorer(folder: Path) -> tuple[bool, str]:
    """Abre una carpeta en el explorador del sistema. Devuelve (ok, mensaje error)."""
    folder = folder.expanduser().resolve()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return False, str(e)
    if not folder.is_dir():
        return False, "La ruta no es una carpeta."
    try:
        if sys.platform == "win32":
            os.startfile(folder)
        elif sys.platform == "darwin":
            subprocess.run(["open", str(folder)], check=False)
        else:
            subprocess.run(["xdg-open", str(folder)], check=False)
    except OSError as e:
        return False, str(e)
    return True, ""


class YouTubeMp3Panel(ctk.CTkFrame):
    def __init__(self, parent: ctk.CTkFrame) -> None:
        super().__init__(parent, fg_color="transparent")
        self._running = False
        self._log_q: queue.Queue[str | None] = queue.Queue()
        self._out_var = tk.StringVar(value=str(DEFAULT_MP3_DIR))

        disc = ctk.CTkLabel(
            self,
            text=(
                "Usa solo contenido que tengas derecho a descargar. "
                "Hace falta FFmpeg instalado y en el PATH para convertir a MP3."
            ),
            wraplength=820,
            justify="left",
            font=ctk.CTkFont(size=12),
            text_color=("gray45", "gray55"),
        )
        disc.pack(anchor="w", pady=(0, 12))

        ctk.CTkLabel(self, text="URL de YouTube", font=ctk.CTkFont(size=14, weight="bold")).pack(
            anchor="w"
        )
        self._url = ctk.CTkEntry(self, placeholder_text="https://www.youtube.com/watch?v=…", height=38)
        self._url.pack(fill="x", pady=(6, 12))

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(row, text="Carpeta de salida (MP3)").pack(side="left")
        btns = ctk.CTkFrame(row, fg_color="transparent")
        btns.pack(side="right")
        ctk.CTkButton(
            btns,
            text="Abrir carpeta",
            width=118,
            command=self._open_out_folder,
            corner_radius=8,
            fg_color=("gray42", "gray32"),
            hover_color=("gray38", "gray28"),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btns, text="Examinar…", width=100, command=self._browse, corner_radius=8).pack(
            side="left"
        )
        ctk.CTkEntry(row, textvariable=self._out_var, height=36, corner_radius=8).pack(
            fill="x", expand=True, padx=(12, 12)
        )

        prog = ctk.CTkFrame(self, fg_color="transparent")
        prog.pack(fill="x", pady=(12, 6))
        self._status = ctk.CTkLabel(prog, text="Listo", font=ctk.CTkFont(size=13))
        self._status.pack(anchor="w")
        self._bar = ctk.CTkProgressBar(self, mode="determinate", height=12, corner_radius=6)
        self._bar.set(0)
        self._bar.pack(fill="x", pady=(8, 0))

        self._btn = ctk.CTkButton(
            self,
            text="Descargar audio (MP3)",
            command=self._start,
            height=40,
            width=220,
            corner_radius=10,
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self._btn.pack(anchor="w", pady=(16, 10))

        ctk.CTkLabel(self, text="Registro", font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w")
        self._log = ctk.CTkTextbox(self, height=200, font=ctk.CTkFont(family="Consolas", size=11))
        self._log.pack(fill="both", expand=True, pady=(6, 0))
        self._log.configure(state="disabled")

        self.after(120, self._drain_log)

    def _browse(self) -> None:
        d = filedialog.askdirectory(title="Carpeta para MP3", initialdir=self._out_var.get())
        if d:
            self._out_var.set(d)

    def _open_out_folder(self) -> None:
        ok, err = open_folder_in_explorer(Path(self._out_var.get().strip() or str(DEFAULT_MP3_DIR)))
        if not ok:
            messagebox.showerror("Carpeta", err or "No se pudo abrir la carpeta.")

    def _append(self, t: str) -> None:
        self._log.configure(state="normal")
        self._log.insert("end", t)
        self._log.see("end")
        self._log.configure(state="disabled")

    def _drain_log(self) -> None:
        try:
            while True:
                item = self._log_q.get_nowait()
                if item is None:
                    break
                self._append(item)
        except queue.Empty:
            pass
        self.after(120, self._drain_log)

    def _apply_pct(self, pct: float) -> None:
        try:
            self._bar.set(pct / 100.0)
            self._status.configure(text=f"Descargando… {pct:.1f}%")
        except tk.TclError:
            pass

    def _start(self) -> None:
        if self._running:
            return
        url = self._url.get().strip()
        if not url or not url.startswith(("http://", "https://")):
            messagebox.showwarning("URL", "Pega una dirección http(s) válida de YouTube.")
            return
        out = Path(self._out_var.get().strip() or str(DEFAULT_MP3_DIR))
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Carpeta", str(e))
            return

        cmd = mp3_command(url, out, sys.executable)
        self._running = True
        self._btn.configure(state="disabled")
        self._bar.set(0)
        self._status.configure(text="Iniciando…")
        self._append(f"\n---\n{' '.join(cmd)}\n\n")

        last_pct = -1.0

        def worker() -> None:
            nonlocal last_pct
            code = 1
            kw: dict = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "encoding": stdio_encoding(),
                "errors": "replace",
                "bufsize": 1,
                "cwd": str(_ROOT),
            }
            if sys.platform == "win32":
                kw["creationflags"] = subprocess.CREATE_NO_WINDOW
            try:
                proc = subprocess.Popen(cmd, **kw)
                assert proc.stdout is not None
                for line in proc.stdout:
                    self._log_q.put(line)
                    p = parse_ytdlp_pct(line)
                    if p is not None and abs(p - last_pct) >= 0.5:
                        last_pct = p
                        self.after(0, lambda x=p: self._apply_pct(x))
                code = proc.wait()
                self._log_q.put(f"\n{'Listo.' if code == 0 else f'Error (código {code}).'}\n")
            except Exception as e:
                self._log_q.put(f"\nError: {e}\n")
                code = 1
            finally:
                self._log_q.put(None)
                self.after(0, lambda c=code: self._done(c))

        threading.Thread(target=worker, daemon=True).start()

    def _done(self, code: int) -> None:
        self._running = False
        self._btn.configure(state="normal")
        try:
            if code == 0:
                self._bar.set(1.0)
                self._status.configure(text="Completado · 100%", text_color=("#2fa572", "#2fa572"))
            else:
                self._status.configure(text="Error o cancelado.", text_color=("#c94c4c", "#d98585"))
        except tk.TclError:
            pass


class YouTubeVideoPanel(ctk.CTkFrame):
    def __init__(self, parent: ctk.CTkFrame) -> None:
        super().__init__(parent, fg_color="transparent")
        self._running = False
        self._log_q: queue.Queue[str | None] = queue.Queue()
        self._out_var = tk.StringVar(value=str(DEFAULT_VIDEO_DIR))

        disc = ctk.CTkLabel(
            self,
            text=(
                "Usa solo contenido que tengas derecho a descargar. "
                "Hace falta FFmpeg en el PATH para unir vídeo y audio en un solo MP4; "
                "si el archivo sale sin sonido, comprueba FFmpeg y vuelve a descargar."
            ),
            wraplength=820,
            justify="left",
            font=ctk.CTkFont(size=12),
            text_color=("gray45", "gray55"),
        )
        disc.pack(anchor="w", pady=(0, 12))

        ctk.CTkLabel(self, text="URL de YouTube", font=ctk.CTkFont(size=14, weight="bold")).pack(
            anchor="w"
        )
        self._url = ctk.CTkEntry(self, placeholder_text="https://www.youtube.com/watch?v=…", height=38)
        self._url.pack(fill="x", pady=(6, 12))

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(row, text="Carpeta de salida (video)").pack(side="left")
        btns = ctk.CTkFrame(row, fg_color="transparent")
        btns.pack(side="right")
        ctk.CTkButton(
            btns,
            text="Abrir carpeta",
            width=118,
            command=self._open_out_folder,
            corner_radius=8,
            fg_color=("gray42", "gray32"),
            hover_color=("gray38", "gray28"),
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(btns, text="Examinar…", width=100, command=self._browse, corner_radius=8).pack(
            side="left"
        )
        ctk.CTkEntry(row, textvariable=self._out_var, height=36, corner_radius=8).pack(
            fill="x", expand=True, padx=(12, 12)
        )

        prog = ctk.CTkFrame(self, fg_color="transparent")
        prog.pack(fill="x", pady=(12, 6))
        self._status = ctk.CTkLabel(prog, text="Listo", font=ctk.CTkFont(size=13))
        self._status.pack(anchor="w")
        self._bar = ctk.CTkProgressBar(self, mode="determinate", height=12, corner_radius=6)
        self._bar.set(0)
        self._bar.pack(fill="x", pady=(8, 0))

        self._btn = ctk.CTkButton(
            self,
            text="Descargar video (MP4)",
            command=self._start,
            height=40,
            width=240,
            corner_radius=10,
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self._btn.pack(anchor="w", pady=(16, 10))

        ctk.CTkLabel(self, text="Registro", font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w")
        self._log = ctk.CTkTextbox(self, height=200, font=ctk.CTkFont(family="Consolas", size=11))
        self._log.pack(fill="both", expand=True, pady=(6, 0))
        self._log.configure(state="disabled")

        self.after(120, self._drain_log)

    def _browse(self) -> None:
        d = filedialog.askdirectory(title="Carpeta para videos", initialdir=self._out_var.get())
        if d:
            self._out_var.set(d)

    def _open_out_folder(self) -> None:
        ok, err = open_folder_in_explorer(Path(self._out_var.get().strip() or str(DEFAULT_VIDEO_DIR)))
        if not ok:
            messagebox.showerror("Carpeta", err or "No se pudo abrir la carpeta.")

    def _append(self, t: str) -> None:
        self._log.configure(state="normal")
        self._log.insert("end", t)
        self._log.see("end")
        self._log.configure(state="disabled")

    def _drain_log(self) -> None:
        try:
            while True:
                item = self._log_q.get_nowait()
                if item is None:
                    break
                self._append(item)
        except queue.Empty:
            pass
        self.after(120, self._drain_log)

    def _apply_pct(self, pct: float) -> None:
        try:
            self._bar.set(pct / 100.0)
            self._status.configure(text=f"Descargando… {pct:.1f}%")
        except tk.TclError:
            pass

    def _start(self) -> None:
        if self._running:
            return
        url = self._url.get().strip()
        if not url or not url.startswith(("http://", "https://")):
            messagebox.showwarning("URL", "Pega una dirección http(s) válida de YouTube.")
            return
        out = Path(self._out_var.get().strip() or str(DEFAULT_VIDEO_DIR))
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Carpeta", str(e))
            return

        cmd = video_command(url, out, sys.executable)
        self._running = True
        self._btn.configure(state="disabled")
        self._bar.set(0)
        self._status.configure(text="Iniciando…")
        self._append(f"\n---\n{' '.join(cmd)}\n\n")

        last_pct = -1.0

        def worker() -> None:
            nonlocal last_pct
            code = 1
            kw: dict = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "encoding": stdio_encoding(),
                "errors": "replace",
                "bufsize": 1,
                "cwd": str(_ROOT),
            }
            if sys.platform == "win32":
                kw["creationflags"] = subprocess.CREATE_NO_WINDOW
            try:
                proc = subprocess.Popen(cmd, **kw)
                assert proc.stdout is not None
                for line in proc.stdout:
                    self._log_q.put(line)
                    p = parse_ytdlp_pct(line)
                    if p is not None and abs(p - last_pct) >= 0.5:
                        last_pct = p
                        self.after(0, lambda x=p: self._apply_pct(x))
                code = proc.wait()
                self._log_q.put(f"\n{'Listo.' if code == 0 else f'Error (código {code}).'}\n")
            except Exception as e:
                self._log_q.put(f"\nError: {e}\n")
                code = 1
            finally:
                self._log_q.put(None)
                self.after(0, lambda c=code: self._done(c))

        threading.Thread(target=worker, daemon=True).start()

    def _done(self, code: int) -> None:
        self._running = False
        self._btn.configure(state="normal")
        try:
            if code == 0:
                self._bar.set(1.0)
                self._status.configure(text="Completado · 100%", text_color=("#2fa572", "#2fa572"))
            else:
                self._status.configure(text="Error o cancelado.", text_color=("#c94c4c", "#d98585"))
        except tk.TclError:
            pass
