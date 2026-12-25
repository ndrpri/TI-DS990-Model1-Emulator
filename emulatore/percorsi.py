#!/usr/bin/env python3
"""Percorsi e costanti condivisi del prototipo emulatore DS990/1.

Tutti i percorsi sono calcolati dalla posizione di questo file, quindi gli
script funzionano da qualunque directory di lavoro del Mac.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

PROGETTO = Path(__file__).resolve().parents[1]
RADICE = PROGETTO.parent.parent

# Firmware di boot autentico (U63/U64 sulla scheda RAM 64K A5).
ROMS = PROGETTO / "Model 1 Roms" / "RAM"
IO_ROMS = ROMS.parent / "IO Processor"

# VDU: generatore di caratteri TMS4710NL e PROM grafica opzionale.
FONT_VDU = PROGETTO / "Model 1 Roms" / "VDU" / "TMS4710NL.BIN"
GRUPPO_GRAFICO = PROGETTO / "Model 1 Roms" / "VDU" / "Graphic kit"
GFX_U25 = GRUPPO_GRAFICO / "GraphicsROM2923-1.BIN"
GFX_U14 = GRUPPO_GRAFICO / "GraphicsROM2923-2.BIN"

# Il pacchetto portatile ha i floppy accanto all'emulatore.
DISCHI = PROGETTO / "dischi"
if not DISCHI.is_dir():
    DISCHI = RADICE / "estratti" / "DS990" / "dischi"
DISCO_LAVORO = DISCHI / "MILL_DS01.dsk"


def valida_uscita(percorso: Path, occupate: Iterable[Path]) -> None:
    if (percorso.exists() or percorso.is_symlink()
            or percorso.resolve() in {p.resolve() for p in occupate}):
        raise ValueError(f"Il percorso di esportazione deve essere nuovo e distinto: {percorso}")
    if not percorso.parent.is_dir():
        raise ValueError(f"Directory di esportazione mancante: {percorso.parent}")
