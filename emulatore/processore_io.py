"""Secondo TMS9900 del DS990/1 e bus della scheda A2."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Optional, Sequence

from lettore_a3 import LettoreA3
from tms9900 import CPU, CRU_MASK

DIM_ROM = 0x2000
BASE_RAM = 0xF800
MAILBOX = 0xC000
PORTE_A3 = (0x8000, 0x8010, 0x8020, 0x80A0, 0x80E0)
# Ordine delle istruzioni SBO nella tabella della ROM A2 a >04C6.
SELEZIONE_UNITA = (0x0A, 0x0B, 0x00, 0x01)


class BusIO:
    """Bus dell'I/O Processor con porte A3 provvisorie e mailbox a word.

    La RAM copre il tratto esercitato dall'autotest della ROM. La mappa
    fisica e gli eventuali alias restano da determinare.
    """

    def __init__(self, rom: bytes):
        if len(rom) != DIM_ROM:
            raise ValueError("La ROM I/O deve contenere 8192 byte")
        self.rom = rom
        self.ram = bytearray(0x10000 - BASE_RAM)
        self.ingresso: deque[int] = deque()
        self.uscita: list[int] = []
        self.mailbox_main_attiva: Optional[bool] = None
        self.conferme_mailbox = 0
        self.porte = dict.fromkeys(PORTE_A3, 0)
        self._unita: Optional[dict[int, LettoreA3]] = None
        self._posizioni_a_vuoto: dict[int, tuple[int, int]] = {}
        self.uscite_cru: dict[int, int] = {}
        self.ingressi_cru: dict[int, int] = {}

    def monta_unita(self, numero: int, lettore: Optional[LettoreA3]) -> None:
        if numero not in range(len(SELEZIONE_UNITA)):
            raise ValueError(f"Unità A3 non valida: {numero}")
        if self._unita is None:
            self._unita = {}
        if lettore is None:
            self._unita.pop(numero, None)
        else:
            self._unita[numero] = lettore

    def lettore_unita(self, numero: int) -> Optional[LettoreA3]:
        return self._unita.get(numero) if self._unita is not None else None

    def cambia_supporto(self, numero: int, nuovo: Optional[LettoreA3]) -> None:
        precedente = self.lettore_unita(numero)
        if precedente is None:
            posizione = self._posizioni_a_vuoto.get(numero, (0, 0))
        else:
            posizione = precedente.cilindro, precedente.lato
        self.monta_unita(numero, nuovo)
        if nuovo is None:
            self._posizioni_a_vuoto[numero] = posizione
        else:
            cilindro, lato = posizione
            nuovo.cilindro = cilindro
            nuovo.lato = min(lato, nuovo.lati - 1)
            self._posizioni_a_vuoto.pop(numero, None)

    @property
    def lettore(self) -> Optional[LettoreA3]:
        """Lettore dell'unità 0 per il banco a disco singolo."""
        return self.lettore_unita(0)

    @lettore.setter
    def lettore(self, lettore: Optional[LettoreA3]) -> None:
        self.monta_unita(0, lettore)

    @property
    def lettore_selezionato(self) -> Optional[LettoreA3]:
        selezionate = [numero for numero, bit in enumerate(SELEZIONE_UNITA)
                       if self.uscite_cru.get(bit)]
        if len(selezionate) == 1:
            return self.lettore_unita(selezionate[0])
        return None

    def read_word(self, addr: int) -> int:
        a = addr & 0xFFFE
        if a < DIM_ROM:
            return (self.rom[a] << 8) | self.rom[a + 1]
        if a >= BASE_RAM:
            offset = a - BASE_RAM
            return (self.ram[offset] << 8) | self.ram[offset + 1]
        if a == MAILBOX:
            return self.ingresso.popleft() if self.ingresso else 0
        if a == 0x8010 and self._unita is not None:
            lettore = self.lettore_selezionato
            return lettore.leggi() if lettore is not None else 0
        return self.porte.get(a, 0)

    def read_byte(self, addr: int) -> int:
        w = self.read_word(addr)
        return w & 0xFF if addr & 1 else w >> 8

    def write_word(self, addr: int, value: int) -> None:
        a = addr & 0xFFFE
        w = value & 0xFFFF
        if a >= BASE_RAM:
            offset = a - BASE_RAM
            self.ram[offset] = w >> 8
            self.ram[offset + 1] = w & 0xFF
        elif a == MAILBOX:
            self.uscita.append(w)
        elif a in self.porte:
            self.porte[a] = w
            if a in (0x8000, 0x8020, 0x80E0):
                lettore = self.lettore_selezionato
                if lettore is not None:
                    lettore.scrivi_porta(a, w)

    def write_byte(self, addr: int, value: int) -> None:
        a = addr & 0xFFFF
        v = value & 0xFF
        if a >= BASE_RAM:
            self.ram[a - BASE_RAM] = v
        elif (a & 0xFFFE) == MAILBOX:
            self.write_word(a, v if a & 1 else v << 8)
        elif (a & 0xFFFE) in self.porte:
            w = self.porte[a & 0xFFFE]
            self.write_word(a, (w & 0xFF00) | v if a & 1 else (v << 8) | (w & 0xFF))

    def cru_in(self, bit: int) -> int:
        b = bit & CRU_MASK
        if b == 0x11:
            if self.mailbox_main_attiva is not None:
                return int(self.mailbox_main_attiva)
            return int(bool(self.ingresso))
        if self._unita is not None and b == 3:
            lettore = self.lettore_selezionato
            if lettore is not None and lettore.crc_id_errato:
                return self.ingressi_cru.get(b, 1)
        if self._unita is not None and b in (6, 7):
            lettore = self.lettore_selezionato
            if b in self.ingressi_cru:
                return self.ingressi_cru[b]
            if b == 7:
                return int(lettore is not None and not lettore.scrivibile)
            if lettore is not None:
                return lettore.leggi_indice()
        if self._unita is not None and b in (5, 0x0A, 0x12):
            lettore = self.lettore_selezionato
            if b == 5:
                valore = lettore is not None and lettore.cilindro == 0
            elif b == 0x0A:
                # La ROM controlla questo ingresso dopo aver selezionato un'unità.
                valore = lettore is not None
            else:
                # La ROM campiona il bit dopo il campo e le due word finali.
                valore = lettore is not None and lettore.crc_valido
            return self.ingressi_cru.get(b, int(valore))
        if b < 0x10:
            # Loopback locale provvisorio, derivato dagli harness di trace.
            return self.ingressi_cru.get(b, self.uscite_cru.get(b, 0))
        return self.ingressi_cru.get(b, 0)

    def cru_out(self, bit: int, value: int) -> None:
        b = bit & CRU_MASK
        v = int(bool(value))
        self.uscite_cru[b] = v
        if b == 0x11 and v:
            self.conferme_mailbox += 1
        if self._unita is not None and b in (4, 5, 0x0C, 0x0D, 0x0F):
            lettore = self.lettore_selezionato
            if lettore is not None:
                lettore.uscita_cru(b, v)


class ProcessoreIO:
    """Esegue la ROM A2 con stato persistente tra gli scambi di frame."""

    def __init__(self, rom: bytes):
        self.bus = BusIO(rom)
        self.cpu = CPU(self.bus)
        self.cpu.reset()
        self._scambio_in_corso = False

    @property
    def scambio_in_corso(self) -> bool:
        if self.bus.mailbox_main_attiva is None:
            # scambia() lascia una copia della risposta nel bus fino al prossimo frame.
            return self._scambio_in_corso
        return bool(self.bus.mailbox_main_attiva or self.bus.ingresso or self.bus.uscita)

    def nuova_accensione(self) -> ProcessoreIO:
        """Riavvia A2 e riporta i drive montati a riposo."""
        nuovo = ProcessoreIO(self.bus.rom)
        for numero in range(len(SELEZIONE_UNITA)):
            lettore = self.bus.lettore_unita(numero)
            if lettore is not None:
                lettore.riporta_a_riposo()
                nuovo.bus.monta_unita(numero, lettore)
                nuovo.cpu.trace = nuovo._seleziona_formato_e_lato
        return nuovo

    def attiva_a3(self, immagine: bytes, *, scrivibile: bool = False) -> None:
        """Monta il disco di sistema e abilita la selezione sperimentale A3."""
        self.bus.lettore = LettoreA3(immagine, scrivibile=scrivibile)
        self.cpu.trace = self._seleziona_formato_e_lato

    def _seleziona_formato_e_lato(self, cpu: CPU, pc: int, opcode: int) -> None:
        # La geometria sostituisce le linee fisiche di formato e lato
        # finché la decodifica della scheda A3 rimane incompleta.
        if pc not in (0x0352, 0x037A, 0x0C74, 0x0FE0):
            return
        lettore = self.bus.lettore_selezionato
        if lettore is None or lettore.lati != 2:
            return
        if pc == 0x0352:
            # Offset della seconda word nelle tabelle 005A/005E/0062.
            cpu.w(5, 2)
        else:
            # H6 al dispatch. R6 dopo il riposizionamento intra-frame.
            traccia = self.bus.read_word(0xF82C) if pc == 0x037A else cpu.r(6)
            lettore.lato = (traccia >> 11) & 1

    @classmethod
    def da_dump(cls, directory: Path) -> ProcessoreIO:
        directory = Path(directory)
        alto = (directory / "2267377-1.u11").read_bytes()
        basso = (directory / "2267377-2.u9").read_bytes()
        if len(alto) != DIM_ROM // 2 or len(basso) != DIM_ROM // 2:
            raise ValueError("U11/U9 devono contenere 4096 byte ciascuna")
        rom = bytearray(DIM_ROM)
        rom[::2] = alto
        rom[1::2] = basso
        return cls(bytes(rom))

    def scambia(self, frame: Sequence[int], limite: int = 200_000) -> list[int]:
        """Consegna un frame e avanza A2 fino al ritorno al ciclo di attesa."""
        if self._scambio_in_corso:
            raise RuntimeError("Il precedente scambio con A2 è ancora in corso")
        self._scambio_in_corso = True
        self.bus.ingresso.extend(frame)
        self.bus.uscita.clear()
        for _ in range(limite):
            if not self.cpu.step():
                break
            # Il firmware torna a segnalare idle a 0108 dopo l'invio.
            if self.cpu.pc == 0x0108 and self.bus.uscita and not self.bus.ingresso:
                w = self.bus.uscita[0]
                if w < 0x12 or len(self.bus.uscita) != (w + 1) // 2:
                    raise ValueError(f"Risposta A2 incompleta o non valida (W={w:04X})")
                self._scambio_in_corso = False
                return list(self.bus.uscita)
        raise TimeoutError(f"A2 non tornata in attesa (PC={self.cpu.pc:04X})")
