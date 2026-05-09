"""
Separa una mezcla musical en stems (voces, batería, bajo, otros) usando Demucs.

Uso:
  py separate.py cancion.mp3
  py separate.py tema.wav --model htdemucs_ft --out ./salida
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

MODELS = ("htdemucs", "htdemucs_ft", "mdx_extra", "mdx_extra_q")
STEMS = ("vocals", "drums", "bass", "other")


def build_demucs_command(
    inputs: list[Path],
    model: str,
    out: Path,
    device: str,
    two_stems: str | None,
) -> list[str]:
    """Construye la línea de comandos para `demucs.separate` (mismo intérprete que este script)."""
    cmd = [
        sys.executable,
        "-m",
        "demucs.separate",
        "-n",
        model,
        "-o",
        str(out.resolve()),
    ]
    if device != "auto":
        cmd.extend(["-d", device])
    if two_stems:
        cmd.extend(["--two-stems", two_stems])
    cmd.extend(str(p.resolve()) for p in inputs)
    return cmd


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Separa pistas de audio con Demucs (uso local, gratuito)."
    )
    parser.add_argument(
        "inputs",
        nargs="+",
        type=Path,
        help="Archivo(s) de audio (mp3, wav, flac, etc.)",
    )
    parser.add_argument(
        "-n",
        "--model",
        default="htdemucs",
        choices=list(MODELS),
        help="htdemucs: equilibrio; htdemucs_ft: mejor calidad, más lento; mdx_*: alternativas.",
    )
    parser.add_argument(
        "-o",
        "--out",
        type=Path,
        default=Path("separated"),
        help="Carpeta donde guardar los stems (por defecto: ./separated)",
    )
    parser.add_argument(
        "--two-stems",
        choices=list(STEMS),
        metavar="STEM",
        help="Solo dos salidas: el stem elegido y el resto mezclado (más rápido).",
    )
    parser.add_argument(
        "--device",
        choices=("auto", "cpu", "cuda"),
        default="auto",
        help="CPU o GPU NVIDIA (cuda). auto detecta GPU si está disponible.",
    )
    args = parser.parse_args()

    for p in args.inputs:
        if not p.is_file():
            print(f"No existe el archivo: {p}", file=sys.stderr)
            return 1

    args.out.mkdir(parents=True, exist_ok=True)

    cmd = build_demucs_command(
        list(args.inputs),
        args.model,
        args.out,
        args.device,
        args.two_stems,
    )

    print("Ejecutando:", " ".join(cmd))
    result = subprocess.run(cmd)
    return int(result.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
