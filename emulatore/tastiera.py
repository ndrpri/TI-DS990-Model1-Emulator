#!/usr/bin/env python3
"""Matrice tastiera del DS990/1 Model 1 e configurazione delle linee CRU.

La tastiera e' letta dal firmware attraverso le linee CRU di ingresso:

- 0x90..0x96: codice scan a 7 bit (bit 0 = linea 0x90);
- 0x97, 0x98, 0x99: modificatori (maiuscole/shift/controllo);
- 0x9C: abilita la decodifica di un nuovo tasto;
- 0x9A: linea di controllo usata dal firmware (portata a 0 a riposo).

I codici carattere per ogni combinazione (tasto, variante) sono quelli
riversati dalla tabella viva in RAM a 0x27A1 (4 byte per tasto, tasti
0x40..0x75) durante il menu TX5.  Le varianti sono:

    0 = upper case lock      (0x97=1, 0x98=0, 0x99=0)
    1 = minuscole/cifre      (0x97=0, 0x98=0, 0x99=0)
    2 = shift                (0x97=1, 0x98=1, 0x99=0)
    3 = controllo            (0x97=1, 0x98=0, 0x99=1)

Il firmware traduce poi il codice console in carattere con la propria
tabella; l'emulatore non introduce alcuna traduzione propria.
"""

from __future__ import annotations

from typing import Dict, Tuple

IRQ_TASTIERA = 12

# Variante -> (bit 0x99, bit 0x98, bit 0x97)
MODS: Dict[int, Tuple[int, int, int]] = {
    0: (0, 0, 1),
    1: (0, 0, 0),
    2: (0, 1, 1),
    3: (1, 0, 1),
}

# Carattere -> (codice scan, variante).  I codici di controllo \r, \n, \x1b
# equivalgono ai tasti RETURN/ESC; \x7f e' la variante CTRL del tasto 0x45.
# Il terminale usa Tab per SKIP e \x07 per CTRL+G.
TASTI: Dict[str, Tuple[int, int]] = {
    ' ': (0x73, 1), '!': (0x40, 2), '"': (0x47, 2), '#': (0x50, 2), '$': (0x58, 2), '%': (0x60, 2),
    '&': (0x70, 2), "'": (0x47, 1), '(': (0x54, 2), ')': (0x4C, 2), '*': (0x5C, 2), '+': (0x44, 1),
    ',': (0x6F, 1), '-': (0x45, 1), '.': (0x66, 1), '/': (0x57, 1), '0': (0x4C, 1), '1': (0x40, 1),
    '2': (0x48, 1), '3': (0x50, 1), '4': (0x58, 1), '5': (0x60, 1), '6': (0x68, 1), '7': (0x70, 1),
    '8': (0x5C, 1), '9': (0x54, 1), ':': (0x4F, 2), ';': (0x4F, 1), '<': (0x6F, 2), '=': (0x4D, 2),
    '>': (0x66, 2), '?': (0x57, 2), '@': (0x48, 2), 'A': (0x4A, 2), 'B': (0x6B, 2), 'C': (0x5B, 2),
    'D': (0x5A, 2), 'E': (0x51, 2), 'F': (0x62, 2), 'G': (0x6A, 2), 'H': (0x72, 2), 'I': (0x64, 2),
    'J': (0x74, 2), 'K': (0x67, 2), 'L': (0x5F, 2), 'M': (0x6E, 2), 'N': (0x6C, 2), 'O': (0x65, 2),
    'P': (0x75, 2), 'Q': (0x41, 2), 'R': (0x59, 2), 'S': (0x52, 2), 'T': (0x61, 2), 'U': (0x71, 2),
    'V': (0x63, 2), 'W': (0x49, 2), 'X': (0x53, 2), 'Y': (0x69, 2), 'Z': (0x43, 2), '[': (0x44, 2),
    '\\': (0x4D, 3), ']': (0x45, 2), '^': (0x68, 2), '_': (0x4D, 1), '`': (0x54, 3), 'a': (0x4A, 1),
    'b': (0x6B, 1), 'c': (0x5B, 1), 'd': (0x5A, 1), 'e': (0x51, 1), 'f': (0x62, 1), 'g': (0x6A, 1),
    'h': (0x72, 1), 'i': (0x64, 1), 'j': (0x74, 1), 'k': (0x67, 1), 'l': (0x5F, 1), 'm': (0x6E, 1),
    'n': (0x6C, 1), 'o': (0x65, 1), 'p': (0x75, 1), 'q': (0x41, 1), 'r': (0x59, 1), 's': (0x52, 1),
    't': (0x61, 1), 'u': (0x71, 1), 'v': (0x63, 1), 'w': (0x49, 1), 'x': (0x53, 1), 'y': (0x69, 1),
    'z': (0x43, 1), '{': (0x4F, 3), '|': (0x5C, 3), '}': (0x47, 3), '~': (0x4C, 3),
    '\r': (0x4E, 1), '\n': (0x4E, 1), '\t': (0x46, 1), '\x1b': (0x55, 1),
    '\x7f': (0x45, 3), '\x07': (0x6A, 3),
}

# F1–F10 in ordine fisico, come nel test Key Code del disco FMT_OK.hfe.
# Per questi scan il firmware usa la tabella a >2782 senza modificatori.
SCAN_FUNZIONI = (0x14, 0x1C, 0x15, 0x1D, 0x1E, 0x00, 0x08, 0x01, 0x02, 0x03)

# Scansioni del test Key Code FMT. ENTER e RETURN sono due tasti fisici.
SCAN_SPECIALI_TI = {
    "erase-field": 0x04, "erase-input": 0x0C, "print": 0x05, "up": 0x0D,
    "left": 0x06, "home": 0x0E, "right": 0x16, "insert-char": 0x07,
    "down": 0x0F, "delete-char": 0x17, "enter": 0x42,
    "char": 0x6D, "field": 0x5D,
}
SCAN_NUMERICO_TI = (0x10, 0x09, 0x11, 0x19, 0x0A, 0x12, 0x1A, 0x0B, 0x13, 0x1B, 0x18)
# PAPER ADV è un ingresso separato, attivo basso nel test Key Code.
BIT_PAPER_ADV = 0x9B


def codifica(carattere: str) -> Tuple[int, int]:
    """Restituisce (codice scan, variante) per un carattere della matrice."""
    try:
        return TASTI[carattere]
    except KeyError as exc:  # pragma: no cover - messaggio utile agli script
        raise KeyError(f"carattere non presente nella matrice tastiera: {carattere!r}") from exc


def configura_cru(macchina, codice: int, variante: int) -> None:
    """Imposta le linee di ingresso CRU 0x90..0x9F per un tasto."""
    for i in range(7):
        macchina.imposta_ingresso_cru(0x90 + i, (codice >> i) & 1)
    b99, b98, b97 = MODS[variante]
    macchina.imposta_ingresso_cru(0x99, b99)
    macchina.imposta_ingresso_cru(0x98, b98)
    macchina.imposta_ingresso_cru(0x97, b97)
    macchina.imposta_ingresso_cru(0x9C, 1)
    macchina.imposta_ingresso_cru(0x9A, 0)


class Tastiera771:
    """Conserva una scansione fino alla conferma del firmware 771."""

    def __init__(self, macchina):
        self.macchina = macchina
        self.pronto = False
        self._letto = False
        configura_cru(macchina, 0x7F, 1)
        macchina.imposta_ingresso_cru(0x9C, 0)
        macchina.aggiungi_callback_lettura_cru(self._leggi)
        macchina.aggiungi_callback_scrittura_cru(self._scrivi)

    def presenta(self, codice: int, variante: int) -> None:
        configura_cru(self.macchina, codice, variante)
        self.pronto = True
        self._letto = False

    def _leggi(self, bit: int, _valore: int) -> None:
        if bit == 0x96 and self.pronto:
            self._letto = True

    def _scrivi(self, bit: int, valore: int) -> None:
        # FMT esegue un impulso su >3D prima del polling e un altro
        # dopo STCR. Soltanto il secondo conferma una scansione letta.
        if bit == 0x3D and not valore and self._letto:
            self.pronto = False
            self._letto = False
            for b in range(0x90, 0x97):
                self.macchina.imposta_ingresso_cru(b, 1)
            self.macchina.imposta_ingresso_cru(0x9C, 0)
