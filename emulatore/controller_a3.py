"""Collega il bus floppy A3 al CRU del processore principale."""

from __future__ import annotations

from collections import Counter

from collegamento_a2 import CollegamentoA2
from fdc import ControllerTask, m_istr


class ControllerA3(ControllerTask):
    """Interfaccia FDC compatibile con le sessioni e servita dalla ROM A2."""

    def collega(self) -> None:
        self.esiti: Counter[tuple[int, int]] = Counter()
        self.risposte_scartate: list[list[int]] = []
        self.collegamento = CollegamentoA2(self.io_processor, self._registra)

    def _registra(self, richiesta: list[int], risposta: list[int], scartata: bool) -> None:
        self.frames.append([f"{parola:04X}" for parola in richiesta])
        self.xfers += 1
        if scartata:
            self.risposte_scartate.append(risposta[:])
        if richiesta[0] > 0x12:
            self.task_requests.append((richiesta[1:9], richiesta[9:], m_istr[0]))
        comando = richiesta[2]
        self.esiti[comando, risposta[1]] += 1
        if comando >> 8 == 0x0E:
            self.fase1_count += 1

    def cru_in(self, bit: int) -> int:
        return self.collegamento.cru_in(bit)

    def write_cb(self, bit: int, valore: int) -> None:
        self.collegamento.write_cb(bit, valore)
        self.irq_level = self.collegamento.irq_level

    def read_cb(self, bit: int, valore: int) -> None:
        self.collegamento.read_cb(bit, valore)
        self.irq_level = self.collegamento.irq_level
