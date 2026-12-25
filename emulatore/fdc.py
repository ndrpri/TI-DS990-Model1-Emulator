#!/usr/bin/env python3
"""Controller FDC visto dal firmware del DS990/1 (prototipo comportamentale).

Il modello copre due protocolli che il firmware usa sulle stesse linee CRU:

- protocollo di boot: comando W=0x0012, 8 word di parametri, risposta con
  byte count (0x12 + n), 8 word di header e i dati big-endian;
- protocollo task: comando W>=0x0014 (W-0x12 = numero di byte extra),
  8 word di header richiesta e (W-0x12+1)//2 word di dati; la risposta entra
  in coda FIFO e viene notificata con IRQ9.

Nel modello senza processore I/O, le risposte sotto riproducono i trace di
`ioA.bin`. Per le richieste con byte alto di H1 = 0x28 (0x2800/0x2801) il firmware
originale dell'I/O Processor (`ioA.bin`, percorso diretto 01C2-0298)
risponde con W=0x0012 e gli 8 word di header ricevuti invariati (H0..H7 in
eco) e nessuna word extra. La word dati eventualmente presente nella
richiesta (W=0x0014) viene consumata e, nel firmware vero, scritta in RAM
I/O all'indirizzo H7 (`061A`/`0428`/`029C`); non fa parte della risposta.

Per le richieste di boot/fase 1 con H1=0x0E00..0x0E03 il comando 0676
dell'I/O Processor (`ioA.bin`) invia W=0x0012, l'header ricevuto invariato
e nessuna word extra. Il percorso 0E00 lascia H0=0x0000 e H2=0x0000;
0E01..0E03 riportano H0=0x0005 e H2=0x4000 (stato/errore del test).

Le operazioni di lettura ricavano cilindro, testina e settore dai parametri
FC1E/FC20 e leggono l'immagine disco. La scrittura non e' ancora modellata.
Nessuna routine conosce il contenuto dei file TIB o il BASIC: il controller
si limita a eseguire i comandi ricevuti.

Con il processore I/O collegato, i frame vengono elaborati dalla ROM A2.
Le letture 0x0A di boot usano ancora la lettura diretta dei settori del disco.
`risposta_eco_provvisoria` resta disponibile nel modello senza A2.
"""

from __future__ import annotations

from typing import Callable, List, Optional, Sequence, Tuple

from processore_io import ProcessoreIO

SECT = 288
NSECT_TRACK = 26

# Etichette delle linee CRU del controller (viste dal firmware di boot).
BIT_FC = 0xFC
BIT_COMPLETO = 0x48
BIT_RESET = 0x4C
BIT_DATI_MIN = 0x50
BIT_DATI_MAX = 0x5F

# Linee CRU che il modello collega al controller.
CRU_FDC = tuple(range(0x40, 0x60)) + (0x98, 0x99, 0x9C, 0x9E, 0x9F, 0xA5, BIT_FC)


def wordize(data: bytes) -> List[int]:
    """Converte byte in word big-endian (byte pari = alto)."""
    return [(data[i] << 8) | (data[i + 1] if i + 1 < len(data) else 0)
            for i in range(0, len(data), 2)]


class ControllerFDC:
    """Protocollo FDC di base (boot W=0x0012)."""

    def __init__(self, disk: bytes, log: Optional[list] = None):
        self.disk = disk
        self.log = log if log is not None else []
        self.xfers = 0
        self.fase1_count = 0
        self.reset_xfer()

    # ------------------------------------------------------------ stato
    def reset_xfer(self) -> None:
        self.out_words: List[int] = []
        self.cur_out = 0
        self.in_words: List[int] = []
        self.in_idx = 0
        self.soglia: Optional[int] = None

    def _inietta_risposta(self, words: Sequence[int]) -> None:
        self.in_words = list(words)
        self.in_idx = 0
        self.soglia = len(words)
        self.xfers += 1

    # ------------------------------------------------------------ disco
    def settore(self, adu: int) -> bytes:
        """Restituisce i 288 byte dell'ADU fisico indicato (0-based)."""
        return self.disk[adu * SECT:(adu + 1) * SECT]

    def _prepara(self, params: Sequence[int]) -> None:
        """Prepara la risposta ai parametri FC12..FC20 (8 word, params[0..7])."""
        p1 = params[1]
        dst = params[3]
        count = params[4]
        # FC1E = cilindro | (testina << 11); FC20 = settore | 0x0100.
        cyl = params[6] & 0x07FF
        head = (params[6] >> 11) & 1
        track = cyl * 2 + head
        sector = params[7] & 0xFF
        # L'header di risposta (8 word, FC02..FC10) replica i parametri 1..7;
        # la word 0 riporta lo stato nel byte basso (FC03).
        hdr = [0] + list(params[1:8])
        if (p1 & 0xFF00) == 0x0E00:
            self.fase1_count += 1
            words = self._risposta_fase1(params)
            extra_txt = " ".join(f"{x:04X}" for x in words[9:]) or "-"
            self.log.append(("fase1", [f"{p:04X}" for p in params],
                             f"extra={extra_txt}"))
        else:
            n = (count + SECT - 1) // SECT
            data = b"".join(self.settore(track * NSECT_TRACK + sector + i)
                            for i in range(n))
            data = data[:count]
            words = [0x12 + len(data)] + hdr + wordize(data)
            self.log.append(("read", [f"{p:04X}" for p in params],
                             f"track={track} sect={sector} n={n} "
                             f"dst={dst:04X} len={len(data)}"))
        self._inietta_risposta(words)

    def _risposta_fase1(self, params: Sequence[int]) -> list[int]:
        w, hdr, extra = risposta_comando_0e(params)
        return [w] + hdr + extra

    # ------------------------------------------------------------ CRU
    def cru_in(self, bit: int) -> int:
        if bit == BIT_FC:
            return 1
        if bit in (0x4A, 0x4F):
            return 0
        if bit in (0x49, 0x4B):
            return 1
        if bit == BIT_COMPLETO:
            if not self.in_words:
                return 1
            return 1 if self.in_idx >= (self.soglia or 0) else 0
        if BIT_DATI_MIN <= bit <= BIT_DATI_MAX:
            idx = bit - BIT_DATI_MIN
            w = self.in_words[self.in_idx] if self.in_idx < len(self.in_words) else 0
            return (w >> idx) & 1
        return 0

    def read_cb(self, bit: int, val: int) -> None:
        if bit == BIT_DATI_MAX:
            self.in_idx += 1

    def _ricevi_word(self, w: int) -> None:
        """Hook chiamato quando la CPU ha completato una word di comando."""
        self.out_words.append(w)
        if len(self.out_words) == 1 and w != 0x0012:
            self.log.append(("ATTENZIONE comando", f"{w:04X}"))
        if len(self.out_words) == 9:
            params = self.out_words[1:]
            self._prepara(params)
            self.out_words = []

    def write_cb(self, bit: int, val: int) -> None:
        if bit == BIT_RESET and val == 0:
            self.reset_xfer()
            return
        if BIT_DATI_MIN <= bit <= BIT_DATI_MAX:
            idx = bit - BIT_DATI_MIN
            if val:
                self.cur_out |= (1 << idx)
            else:
                self.cur_out &= ~(1 << idx)
            if bit == BIT_DATI_MAX:
                w = self.cur_out & 0xFFFF
                self.cur_out = 0
                self._ricevi_word(w)


def risposta_diretta_28xx(req_hdr: Sequence[int]
                          ) -> Tuple[int, List[int], List[int]]:
    """Risposta reale dell'I/O Processor per H1=0x28xx.

    Verificata con trace di `ioA.bin` su frame reali W=0x0014 con header
    0x2800/0x2801 (H3=0x1D46, H5=0x0002, H7=0xF85E, extra 0x003C):
    l'extra viene scritto in RAM I/O all'indirizzo H7 tramite `0208`/`029C`
    con `R9=@F82E`; il dispatch `02D2` seleziona `061A` (`R6=@F82A`);
    `0620 BL 0428` scandisce la tabella `F854..F859` senza match e
    `0624 B 0256` (`CLR R6`) porta a `0258`: la risposta e' W=0x0012, gli
    8 header in eco invariati e nessuna extra. Il percorso con H0/H2
    modificati (`0x023A`/`0x0248`) non viene eseguito per H1=0x28xx.
    """
    return 0x0012, list(req_hdr[:8]), []


def risposta_comando_0e(req_hdr: Sequence[int]
                         ) -> Tuple[int, List[int], List[int]]:
    """Risposta reale dell'I/O Processor per H1=0x0E00..0x0E03.

    Verificata con trace di `ioA.bin`: il percorso `0676` invia W=0x0012,
    gli 8 header e nessuna word extra. Per `0E00` l'header e' in eco
    (H0=0x0000, H2=0x0000); per `0E01..0E03` il firmware modifica H0 in
    0x0005 e H2 in 0x4000, lasciando H1 e H3..H7 invariati.
    """
    hdr = list(req_hdr[:8])
    if (req_hdr[1] & 0xFFFF) != 0x0E00:
        hdr[0] = 0x0005
        hdr[2] = 0x4000
    return 0x0012, hdr, []


def risposta_eco_provvisoria(req_hdr: Sequence[int],
                              req_data: Sequence[int]
                              ) -> Tuple[List[int], List[int]]:
    """Fallback task provvisorio (comandi non 0x28xx): H0=0 e dati in eco."""
    return [0x0000] + list(req_hdr[1:]), list(req_data) if req_data else [0x0000]


class ControllerTask(ControllerFDC):
    """Controller FDC con il protocollo task 0x0014 e coda FIFO risposte.

    - W=0x0012 (9 word): protocollo di boot, delega a `_prepara`.
    - W>=0x0014 (1+8+ceil(n/2) word, n=W-0x12 byte): protocollo task,
      eseguito dalla ROM se A2 è collegata. Nel modello senza A2,
      Per H1=0x28xx la risposta e' quella reale di `risposta_diretta_28xx`
      (W=0x0012, 8 header in eco, nessuna extra). `responder(req_hdr,
      req_data)`, se fornito, puo' restituire (hdr8, data_words) oppure
      (word_count, hdr8, data_words) e ha la precedenza; un comando non
      0x28xx senza responder usa il fallback `risposta_eco_provvisoria`.

    Le risposte sono accodate in FIFO: la testa e' esposta su
    in_words/in_idx/soglia e `irq_level=9` resta alto finche' la coda non
    e' vuota. Il polling del boot consuma le risposte con maschera 0; i task
    le ricevono via IRQ9.
    """

    def __init__(self, disk: bytes, log: Optional[list] = None,
                 responder: Optional[Callable] = None):
        self.reset_log = []
        self.resp_queue: List[List[int]] = []
        self.frames: List[List[str]] = []
        self.task_requests = []
        self._expect: Optional[int] = None
        self.irq_level: Optional[int] = None
        super().__init__(disk, log)
        self.responder = responder
        self.io_processor: Optional[ProcessoreIO] = None

    def _risposta_fase1(self, params: Sequence[int]) -> list[int]:
        if self.io_processor is not None:
            return self.io_processor.scambia([0x0012, *params])
        return super()._risposta_fase1(params)

    def reset_xfer(self) -> None:
        if hasattr(self, "reset_log"):
            self.reset_log.append((m_istr[0], list(self.resp_queue),
                                   list(getattr(self, "in_words", [])),
                                   getattr(self, "in_idx", None),
                                   getattr(self, "soglia", None)))
        super().reset_xfer()
        self._expect = None
        self.irq_level = None
        self.resp_queue = []

    def _inietta_risposta(self, words: Sequence[int]) -> None:
        self.resp_queue.append(list(words))
        self.xfers += 1
        self._aggiorna_coda()

    def _aggiorna_coda(self) -> None:
        """Mantiene in_words sulla testa della coda FIFO delle risposte."""
        if self.in_words and (self.soglia is None or self.in_idx < self.soglia):
            self.irq_level = 9
            return
        if self.resp_queue:
            self.in_words = self.resp_queue.pop(0)
            self.in_idx = 0
            self.soglia = len(self.in_words)
            self.irq_level = 9
        else:
            self.in_words = []
            self.in_idx = 0
            self.soglia = None
            self.irq_level = None

    def _frame_done(self, words: Sequence[int]) -> None:
        w = words[0]
        self.frames.append([f"{x:04X}" for x in words])
        if w == 0x0012 and len(words) == 9:
            if self.io_processor is not None and (words[2] >> 8) not in (0x0A, 0x0E):
                self._inietta_risposta(self.io_processor.scambia(words))
            else:
                # Chiamata virtuale: le sottoclassi possono tracciare _prepara.
                self._prepara(words[1:])
            return
        if w >= 0x0014 and len(words) == 1 + 8 + ((w - 0x0012 + 1) // 2):
            req_hdr = words[1:9]
            req_data = words[9:]
            self.task_requests.append(
                (list(req_hdr), list(req_data), m_istr[0] if m_istr else None))
            self.log.append(("task", f"W={w:04X}",
                             [f"{p:04X}" for p in req_hdr],
                             [f"{p:04X}" for p in req_data]))
            res = self.responder(req_hdr, req_data) if self.responder else None
            if res is None and self.io_processor is not None:
                self._inietta_risposta(self.io_processor.scambia(words))
                return
            if res is None:
                if (req_hdr[1] & 0xFF00) == 0x2800:
                    w_resp, hdr, data = risposta_diretta_28xx(req_hdr)
                else:
                    hdr, data = risposta_eco_provvisoria(req_hdr, req_data)
                    w_resp = 0x0012 + 2 * len(data)
            else:
                if len(res) == 3:
                    w_resp, hdr, data = res
                else:
                    hdr, data = res
                    w_resp = 0x0012 + 2 * len(data)
                hdr, data = list(hdr), list(data)
            resp = [w_resp] + list(hdr) + list(data)
            self._inietta_risposta(resp)
            return
        self.log.append(("frame sconosciuto", [f"{x:04X}" for x in words]))

    def read_cb(self, bit: int, val: int) -> None:
        super().read_cb(bit, val)
        if bit == BIT_DATI_MAX:
            self._aggiorna_coda()

    def _ricevi_word(self, w: int) -> None:
        self.out_words.append(w)
        if len(self.out_words) == 1:
            if w == 0x0012:
                self._expect = 9
            elif w >= 0x0014:
                self._expect = 1 + 8 + ((w - 0x0012 + 1) // 2)
            else:
                self._expect = 9
        if len(self.out_words) >= (self._expect or 9):
            words = self.out_words
            self.out_words = []
            self._expect = None
            self._frame_done(words)


# Indirizzo dell'istruzione in corso (istruzioni eseguite) al momento del
# frame, condiviso con chi esegue il ciclo (SistemaDS990 lo aggiorna).
m_istr = [None]
