"""Comandos y utilidades para yt-dlp (YouTube → MP3 / video)."""

from __future__ import annotations

import locale
import re
import sys
from pathlib import Path

# [download]  45.2% of ...
YTDLP_PROGRESS = re.compile(r"\[download\][^\n\r]*?(\d+(?:\.\d+)?)\s*%")


def stdio_encoding() -> str:
    for stream in (sys.stdout, sys.stderr):
        enc = getattr(stream, "encoding", None) if stream is not None else None
        if enc:
            return enc
    return locale.getpreferredencoding(False) or "utf-8"


def parse_ytdlp_pct(line: str) -> float | None:
    m = YTDLP_PROGRESS.search(line)
    if not m:
        return None
    try:
        return max(0.0, min(100.0, float(m.group(1))))
    except ValueError:
        return None


def mp3_command(url: str, out_dir: Path, python_exe: str) -> list[str]:
    """Extrae audio y lo convierte a MP3 (requiere FFmpeg en PATH para convertir desde opus/webm)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tpl = str(out_dir / "%(title)s.%(ext)s")
    return [
        python_exe,
        "-m",
        "yt_dlp",
        "-x",
        "--audio-format",
        "mp3",
        "--audio-quality",
        "0",
        "--no-playlist",
        "--newline",
        "-o",
        tpl,
        url.strip(),
    ]


def video_command(url: str, out_dir: Path, python_exe: str) -> list[str]:
    """Mejor vídeo + mejor audio y fusión a MP4 (requiere FFmpeg en el PATH).

    Tras mezclar, convierte el audio a AAC: muchos reproductores de Windows no
    reproducen bien Opus dentro del MP4; AAC suele funcionar en todos lados.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    tpl = str(out_dir / "%(title)s.%(ext)s")
    return [
        python_exe,
        "-m",
        "yt_dlp",
        "-f",
        # Mejor vídeo + mejor audio; si no, archivo único con ambos (progresivo).
        "bestvideo+bestaudio/best",
        "--merge-output-format",
        "mp4",
        # Audio AAC tras fusionar (compatible con Reproductor de Windows / Groove, etc.)
        "--postprocessor-args",
        "Merger+ffmpeg:-c:v copy -c:a aac -b:a 192k",
        "--no-playlist",
        "--newline",
        "-o",
        tpl,
        url.strip(),
    ]
