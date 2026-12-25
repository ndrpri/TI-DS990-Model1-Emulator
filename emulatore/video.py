#!/usr/bin/env python3
"""VDU del DS990/1 Model 1: buffer schermo 24x80 e generatore TMS4710NL.

Fatti verificati sul firmware e sul dump del generatore di caratteri:

- il buffer video e' in RAM da 0x0080 a 0x07FF: 24 righe da 80 colonne,
  riga r a 0x0080 + r*80; ogni byte e' il codice del carattere (spazio =
  0x20);
- il codice 0x7F e' il cursore scritto dal firmware. Il suo glifo in
  TMS4710NL e' vuoto, mentre FMT descrive una C normale o inversa;
- TMS4710NL.BIN ha 1024 byte, glifo del codice c a c*8, 8 righe da 8
  pixel con il bit 7 come pixel piu' a sinistra.
- Nell'immagine video, il bit 7 seleziona la mezza intensità. Il test
  Dual Intensity di FMT usa >4F sui bordi e >CF nei quadranti.

Il raster riproduce la C con il glifo del carattere ordinario. Restano
da verificare la forma e la temporizzazione sul VDU reale e il Graph Set.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import List, Tuple

from percorsi import FONT_VDU

VIDEO_BASE = 0x0080
VIDEO_FINE = 0x0800
COLONNE = 80
RIGHE = 24
MARKER = 0x7F
CARATTERE_CURSORE = ord("C")
MASCHERA_CARATTERE = 0x7F
MEZZA_INTENSITA = 0x80
_TESTO = bytes(c if 0x20 <= c < MARKER else 0x2E for c in range(128)) * 2
_PALETTE_VERDE = bytes(livello * canale // 255 for livello in range(256)
                      for canale in (112, 247, 155))


def carica_font(percorso: Path = FONT_VDU) -> bytes:
    """Carica il generatore di caratteri TMS4710NL (1024 byte)."""
    font = Path(percorso).read_bytes()
    if len(font) != 1024:
        raise ValueError(f"TMS4710NL deve essere di 1024 byte, trovati {len(font)}")
    return font


def glifo(font: bytes, codice: int) -> bytes:
    """Restituisce le 8 righe di pixel del carattere `codice`."""
    base = (codice & MASCHERA_CARATTERE) * 8
    return font[base:base + 8]


def righe_ram(ram: bytes) -> List[bytes]:
    """Estrae dal buffer video le 24 righe da 80 codici."""
    return [bytes(ram[VIDEO_BASE + r * COLONNE:VIDEO_BASE + (r + 1) * COLONNE])
            for r in range(RIGHE)]


def testo_riga(riga: bytes) -> str:
    """Converte una riga in testo: stampabili 0x20..0x7E, resto '.'."""
    return riga.translate(_TESTO).decode("ascii")


def testo_schermo(ram: bytes, solo_non_vuote: bool = False) -> List[str]:
    """Restituisce le righe del buffer video (eventualmente solo non vuote)."""
    righe = [testo_riga(r) for r in righe_ram(ram)]
    if solo_non_vuote:
        righe = [r.rstrip() for r in righe if r.strip()]
    return righe


def cursore(ram: bytes) -> List[Tuple[int, int]]:
    """Posizioni (riga, colonna) del marker 0x7F nel buffer video."""
    pos = []
    for r in range(RIGHE):
        base = VIDEO_BASE + r * COLONNE
        for c in range(COLONNE):
            if ram[base + c] == MARKER:
                pos.append((r, c))
    return pos


def bitmap_da_ram(ram: bytes, font: bytes) -> List[bytearray]:
    """Rende il buffer video come bitmap 1 bit: 192 righe da 80 byte.

    Ogni byte di uscita contiene 8 pixel; il bit 7 e' il pixel piu' a
    sinistra.  Il marker 0x7F ha glifo vuoto in TMS4710NL: non viene
    disegnato in questa vista dei glifi grezzi.
    """
    righe = righe_ram(ram)
    uscita: List[bytearray] = []
    for r in range(RIGHE):
        riga_codici = righe[r]
        for pr in range(8):
            out = bytearray(COLONNE)
            for c, cod in enumerate(riga_codici):
                out[c] = font[((cod & MASCHERA_CARATTERE) * 8) + pr]
            uscita.append(out)
    return uscita


def _chunk_png(tipo: bytes, dati: bytes) -> bytes:
    corpo = tipo + dati
    return struct.pack(">I", len(dati)) + corpo + struct.pack(">I", zlib.crc32(corpo))


def png_schermo(video: bytes, font: bytes, *, acceso: bool, cursore_inverso: bool,
                verde: bool = False) -> bytes:
    """Codifica le 24×80 celle con attributi VDU in un PNG 640×192."""
    if len(video) != COLONNE * RIGHE:
        raise ValueError(f"Il buffer video deve contenere {COLONNE * RIGHE} celle")
    larghezza = COLONNE * 8
    altezza = RIGHE * 8
    if not acceso:
        righe = bytes((larghezza + 1) * altezza)
    else:
        celle: dict[int, list[bytes]] = {}
        for codice in set(video):
            marker = (codice & MASCHERA_CARATTERE) == MARKER
            glifo_cella = glifo(font, CARATTERE_CURSORE if marker else codice)
            inverso = marker and cursore_inverso
            livello = 128 if codice & MEZZA_INTENSITA else 255
            celle[codice] = [
                bytes(livello if bool(riga & (0x80 >> x)) != inverso else 0
                      for x in range(8))
                for riga in glifo_cella
            ]
        righe = b"".join(
            b"\0" + b"".join(celle[codice][riga_pixel]
                           for codice in video[inizio:inizio + COLONNE])
            for inizio in range(0, len(video), COLONNE)
            for riga_pixel in range(8)
        )
    intestazione = struct.pack(">IIBBBBB", larghezza, altezza, 8, 3 if verde else 0, 0, 0, 0)
    palette = _chunk_png(b"PLTE", _PALETTE_VERDE) if verde else b""
    return (b"\x89PNG\r\n\x1a\n" + _chunk_png(b"IHDR", intestazione) + palette
            + _chunk_png(b"IDAT", zlib.compress(righe)) + _chunk_png(b"IEND", b""))
