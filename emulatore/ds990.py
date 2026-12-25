#!/usr/bin/env python3
"""Macchina minima DS990/1 (Model 1) per l'esecuzione del firmware di boot.

Modello dichiaratamente incompleto e configurabile:

- RAM da 64K byte (64 KiB), indirizzabile anche a byte (pari = byte alto,
  dispari = byte basso, come sul bus del TMS9900).
- Overlay di lettura della ROM di boot a >FC00->FFFF (1024 byte ottenuti
  dall'interleave di U63 = byte alto e U64 = byte basso, 512 byte ciascuno).
  Le scritture in >FC00->FFFF vanno sempre nella RAM sottostante.
- CRU a 4096 bit con ingressi configurati dal chiamante; i bit non
  configurati leggono 0 e vengono registrati come "non gestiti".
- Regola di overlay adottata come ipotesi di lavoro, coerente con il
  firmware: dopo che il boot ha eseguito LDCR @>FFE6,16 con valore >0003
  (bit CRU >98 e >99 a 1, base R12=>0130), l'overlay di lettura viene
  disattivato e la CPU vede la RAM (nella quale il loop di copia ha gia'
  replicato il contenuto della ROM). La regola e' isolata in
  _aggiorna_overlay() per poterla cambiare quando sara' chiarita.

Fatti verificati (dump di Piero, analisi firmware) e ipotesi sono distinti
nei commenti. Il modulo non contiene scorciatoie che simulino il risultato
del boot: esegue le istruzioni reali del firmware tramite tms9900.CPU.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Dict, Optional, Union

from processore_io import ProcessoreIO
from tms9900 import CPU, CRU_MASK

# Indirizzi della ROM di boot sulla scheda RAM 64K (A5).
ROM_BASE = 0xFC00
ROM_SIZE = 0x0400
ROM_END = ROM_BASE + ROM_SIZE  # esclusivo: 0x10000

# Bit CRU usati dal firmware per l'overlay della ROM (ipotesi di lavoro).
BIT_OVERLAY_98 = 0x98
BIT_OVERLAY_99 = 0x99

# Otto uscite della tastiera, nell'ordine del test LED di FMT.
BASE_SPIE_TASTIERA = 0x98
NUM_SPIE_TASTIERA = 8

# Uscite VDU osservate nei test FMT 2, 4 e 5.
BIT_VIDEO_ACCESO = 0xA5
BIT_CURSORE_INVERSO = 0xA6

# Bit CRU che il firmware interroga all'ingresso del boot (>FDD6: TB >000C
# con R12=>01E0, base >F0 -> bit >FC). Verificato sul listato full_A2.txt
# (>FDE0 JNE >FDE6; >FDE2 B @>FC2C):
#   - bit >FC = 0 -> EQ=0 -> JNE >FDE6 (percorso VDU/tastiera);
#   - bit >FC = 1 -> EQ=1 -> fall-through >FDE2 -> >FC2C (percorso FDC).
BIT_FC = 0xFC


class DS990Model1:
    """Bus + macchina minima del DS990/1."""

    def __init__(self, rom_dir: Optional[Union[str, Path]] = None,
                 cru_input_default: int = 0,
                 overlay_rule: str = "98e99",
                 io_rom_dir: Optional[Path] = None):
        self.ram = bytearray(0x10000)
        self.rom = bytearray(ROM_SIZE)
        self._rom_caricata = False
        if rom_dir is not None:
            self.carica_rom(rom_dir)

        # CRU: bit 0..4095. Ogni ingresso puo' essere un intero 0/1 oppure
        # un callable che riceve il numero di bit e ritorna 0/1.
        self._cru_inputs: Dict[int, Union[int, Callable[[int], int]]] = {}
        self._cru_bits = [0] * 4096
        self._cru_default = 1 if cru_input_default else 0
        self.registra_scritture_cru = True
        self.cru_scritture: list[tuple[int, int]] = []
        self.cru_letture_non_gestite: set[int] = set()
        self._cru_watch: list[Callable[[int, int], None]] = []
        self._cru_read_watch: list[Callable[[int, int], None]] = []

        self._overlay_rule = overlay_rule
        self.overlay_attivo = True

        self.cpu = CPU(self)
        self.cpu.fermo = False
        self.io_processor = (ProcessoreIO.da_dump(io_rom_dir)
                             if io_rom_dir is not None else None)

    # ------------------------------------------------------------- ROM
    def carica_rom(self, rom_dir: Union[str, Path]) -> None:
        """Carica U63 (byte alto) e U64 (byte basso) con interleave A."""
        d = Path(rom_dir)
        alto = (d / "2267371-1.u63").read_bytes()
        basso = (d / "2267371-2.u64").read_bytes()
        if len(alto) != 512 or len(basso) != 512:
            raise ValueError("U63/U64 devono essere 512 byte ciascuna")
        for i in range(512):
            self.rom[2 * i] = alto[i]
            self.rom[2 * i + 1] = basso[i]
        self._rom_caricata = True

    # ------------------------------------------------------------- memoria
    def _overlay_attivo_per_lettura(self) -> bool:
        return self.overlay_attivo

    def _aggiorna_overlay(self) -> None:
        """Calcola lo stato dell'overlay dai bit CRU >98/>99.

        Ipotesi di lavoro: overlay attivo finche' i due bit non valgono
        entrambi 1 (valore >0003 inviato a >98..>A7 dal boot). Sono accettate
        anche le regole alternative per esperimenti:
          - '98e99': disattivato se bit >98=1 e >99=1 (predefinita)
          - '98':    disattivato se bit >98=1
          - '99':    disattivato se bit >99=1
          - 'sempre': sempre attivo
          - 'mai':    sempre disattivato
        """
        b98 = self._cru_bits[BIT_OVERLAY_98]
        b99 = self._cru_bits[BIT_OVERLAY_99]
        if self._overlay_rule == "98e99":
            self.overlay_attivo = not (b98 and b99)
        elif self._overlay_rule == "98":
            self.overlay_attivo = not b98
        elif self._overlay_rule == "99":
            self.overlay_attivo = not b99
        elif self._overlay_rule == "sempre":
            self.overlay_attivo = True
        elif self._overlay_rule == "mai":
            self.overlay_attivo = False
        else:
            raise ValueError(f"regola overlay sconosciuta: {self._overlay_rule}")

    def read_byte(self, addr: int) -> int:
        a = addr & 0xFFFF
        if a >= ROM_BASE and self._overlay_attivo_per_lettura() and self._rom_caricata:
            return self.rom[a - ROM_BASE]
        return self.ram[a]

    def read_word(self, addr: int) -> int:
        a = addr & 0xFFFE
        if a >= ROM_BASE and self._overlay_attivo_per_lettura() and self._rom_caricata:
            if a >= ROM_END:
                return 0
            off = a - ROM_BASE
            if off + 1 < ROM_SIZE:
                return (self.rom[off] << 8) | self.rom[off + 1]
            return self.rom[off] << 8
        return (self.ram[a] << 8) | self.ram[a + 1]

    def write_byte(self, addr: int, value: int) -> None:
        self.ram[addr & 0xFFFF] = value & 0xFF

    def write_word(self, addr: int, value: int) -> None:
        a = addr & 0xFFFE
        self.ram[a] = (value >> 8) & 0xFF
        self.ram[a + 1] = value & 0xFF

    # ------------------------------------------------------------- CRU
    @property
    def video_acceso(self) -> bool:
        return bool(self._cru_bits[BIT_VIDEO_ACCESO])

    @property
    def cursore_inverso(self) -> bool:
        return bool(self._cru_bits[BIT_CURSORE_INVERSO])

    @property
    def spie_tastiera(self) -> tuple[bool, ...]:
        """Stato delle uscite LED, indipendente dagli ingressi CRU della tastiera."""
        return tuple(bool(v) for v in
                     self._cru_bits[BASE_SPIE_TASTIERA:BASE_SPIE_TASTIERA + NUM_SPIE_TASTIERA])

    def imposta_ingresso_cru(self, bit: int, valore: Union[int, Callable[[int], int]]) -> None:
        """Imposta un ingresso CRU (intero 0/1 o callable)."""
        self._cru_inputs[bit & CRU_MASK] = valore

    def aggiungi_callback_scrittura_cru(self, cb: Callable[[int, int], None]) -> None:
        self._cru_watch.append(cb)

    def aggiungi_callback_lettura_cru(self, cb: Callable[[int, int], None]) -> None:
        self._cru_read_watch.append(cb)

    def cru_in(self, bit: int) -> int:
        b = bit & CRU_MASK
        if b in self._cru_inputs:
            v = self._cru_inputs[b]
            if callable(v):
                v = v(b)
            v = 1 if v else 0
        elif b in self._cru_bits:
            v = self._cru_bits[b] if self._cru_default == 0 else self._cru_bits[b]
        else:  # pragma: no cover
            v = 0
        # Un bit scritto dalla CPU e' anche leggibile (latch di uscita);
        # gli ingressi configurati esplicitamente hanno la precedenza.
        if b not in self._cru_inputs and self._cru_bits[b]:
            v = self._cru_bits[b]
        if b not in self._cru_inputs:
            self.cru_letture_non_gestite.add(b)
        for cb in self._cru_read_watch:
            cb(b, v)
        return v

    def cru_out(self, bit: int, value: int) -> None:
        b = bit & CRU_MASK
        v = 1 if value else 0
        self._cru_bits[b] = v
        if self.registra_scritture_cru:
            self.cru_scritture.append((b, v))
        for cb in self._cru_watch:
            cb(b, v)
        if b in (BIT_OVERLAY_98, BIT_OVERLAY_99):
            self._aggiorna_overlay()

    # ------------------------------------------------------------- avvio
    def nuova_accensione(self) -> DS990Model1:
        """Crea lo stato volatile di accensione usando le ROM già caricate."""
        nuova = DS990Model1(cru_input_default=self._cru_default, overlay_rule=self._overlay_rule)
        nuova.registra_scritture_cru = self.registra_scritture_cru
        nuova.rom[:] = self.rom
        nuova._rom_caricata = self._rom_caricata
        if self.io_processor is not None:
            nuova.io_processor = self.io_processor.nuova_accensione()
        return nuova

    def avvia_da_load(self) -> None:
        """Applica il vettore LOAD (>FFFC/>FFFE) con overlay attivo."""
        self.cpu.load()

    def avvia_da_reset(self) -> None:
        """Applica il vettore RESET (>0000/>0002)."""
        self.cpu.reset()
