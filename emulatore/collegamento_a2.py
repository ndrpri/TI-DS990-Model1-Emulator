"""Collegamento sperimentale fra main e A2 attraverso le linee CRU."""

from __future__ import annotations

from typing import Callable

from fdc import BIT_COMPLETO, BIT_DATI_MAX, BIT_DATI_MIN, BIT_FC, BIT_RESET
from processore_io import ProcessoreIO

BIT_TRASMISSIONE = 0x49
BIT_RISPOSTA = 0x4B
IO_IN_ATTESA = 0x10
IO_RISPOSTA = 0x13


class CollegamentoA2:
    """Avanza A2 agli eventi CRU e trasferisce una word alla volta.

    Durante la trasmissione del main aspetta una nuova conferma di A2
    per ogni word. In lettura espone una word di risposta fino allo
    STCR del main. Il modello non assegna durate elettriche alle attese.
    """

    def __init__(self, processore: ProcessoreIO,
                 registra: Callable[[list[int], list[int], bool], None]):
        self.cpu = processore.cpu
        self.bus = processore.bus
        self.registra = registra
        self.bus.mailbox_main_attiva = False
        self._dati = 0
        self._word: int | None = None
        self._richiesta: list[int] = []
        self._risposta: list[int] = []
        self._avanza(lambda: bool(self.bus.uscite_cru.get(IO_IN_ATTESA)),
                     conferma=True)

    @property
    def irq_level(self) -> int | None:
        if self.bus.uscita and self.bus.uscite_cru.get(IO_RISPOSTA):
            return 9
        return None

    def _avanza(self, condizione: Callable[[], bool], conferma: bool = False) -> None:
        for _ in range(600_000):
            precedente = self.bus.conferme_mailbox
            if not self.cpu.step():
                break
            if condizione() and (not conferma or self.bus.conferme_mailbox != precedente):
                return
        raise TimeoutError(f"Collegamento A2 in attesa a PC={self.cpu.pc:04X}")

    def _consegna_word(self, finale: bool = False) -> None:
        if self._word is None or self.bus.ingresso:
            raise RuntimeError("Mailbox main → A2 priva di una nuova word")
        self.bus.ingresso.append(self._word)
        self._richiesta.append(self._word)
        self._word = None
        if finale:
            # Ipotesi di riarmo del latch prima della nuova risposta.
            self.bus.uscite_cru[IO_RISPOSTA] = 0
            self._avanza(lambda: self.irq_level == 9)
        else:
            self._avanza(lambda: not self.bus.ingresso, conferma=True)

    def write_cb(self, bit: int, valore: int) -> None:
        if BIT_DATI_MIN <= bit <= BIT_DATI_MAX:
            maschera = 1 << (bit - BIT_DATI_MIN)
            self._dati = (self._dati & ~maschera) | (maschera if valore else 0)
            if bit == BIT_DATI_MAX:
                self._word = self._dati
        elif bit == BIT_TRASMISSIONE:
            if valore and not self.bus.mailbox_main_attiva:
                if self.bus.uscita:
                    raise RuntimeError("Nuova richiesta con risposta ancora pendente")
                self._richiesta = []
                self._risposta = []
                self.bus.mailbox_main_attiva = True
                self._consegna_word()
            elif not valore and self.bus.mailbox_main_attiva:
                self.bus.mailbox_main_attiva = False
                self._consegna_word(finale=True)
        elif bit == BIT_RISPOSTA and not valore and self.bus.mailbox_main_attiva:
            self._consegna_word()
        elif bit == BIT_RESET and not valore and self.bus.uscita:
            # Il main può abbandonare una risposta prima di consumarla.
            self._avanza(lambda: bool(self.bus.uscite_cru.get(IO_IN_ATTESA)))
            self._risposta.extend(self.bus.uscita)
            self.bus.uscita.clear()
            self.registra(self._richiesta, self._risposta, True)

    def cru_in(self, bit: int) -> int:
        if bit == BIT_FC:
            return 1
        if BIT_DATI_MIN <= bit <= BIT_DATI_MAX:
            parola = self.bus.uscita[0] if self.bus.uscita else 0
            return (parola >> (bit - BIT_DATI_MIN)) & 1
        if BIT_COMPLETO <= bit <= BIT_RISPOSTA:
            return self.bus.uscite_cru.get(IO_IN_ATTESA + bit - BIT_COMPLETO, 0)
        return 0

    def read_cb(self, bit: int, valore: int) -> None:
        if bit == BIT_DATI_MAX and self.bus.uscita:
            self._risposta.append(self.bus.uscita.pop(0))
            self._avanza(lambda: bool(self.bus.uscita
                                      or self.bus.uscite_cru.get(IO_IN_ATTESA)))
            if not self.bus.uscita:
                self.registra(self._richiesta, self._risposta, False)
