#!/usr/bin/env python3
"""Esperimento con A2 e letture tramite @8010.

Il banco imposta R5 in base alla geometria dell'immagine selezionata e
ricava il lato dall'indirizzo di traccia usato dalla ROM. L'ingresso
CRU 0x12 segue il CRC del campo letto.
La ROM produce le risposte, inclusi gli errori delle unità assenti.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections import Counter
from collections.abc import Mapping, Set
from pathlib import Path
from struct import pack

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "emulatore"))

from controller_a3 import ControllerA3
from fdc import ControllerTask
from percorsi import DISCO_LAVORO
from sessione import SessioneDS990


def verifica_lettura(io, params, risposta) -> bool:
    comando, stato = params[1], risposta[1]
    if comando >> 8 != 0x0A or stato != 0:
        return False
    numero = comando & 3
    lettore = io.bus.lettore_unita(numero)
    if lettore is None:
        raise ValueError(f"Lettura riuscita su unità assente: {numero}")
    traccia = (params[6] & 0x7FF) * lettore.lati + ((params[6] >> 11) & 1)
    settore = (params[7] & 0xFF) - int(lettore.lati == 1)
    adu = traccia * lettore.SETTORI + settore
    quanti = params[4]
    settori = (quanti + lettore.dimensione - 1) // lettore.dimensione
    attesi = b"".join(lettore.settore(adu + i) for i in range(settori))[:quanti]
    parole = risposta[9:]
    dati = pack(f">{len(parole)}H", *parole)
    # Con W dispari la ROM invia anche il byte basso dell'ultima word.
    if (risposta[0] != 0x12 + quanti or risposta[6] != quanti
            or len(parole) != (quanti + 1) // 2 or len(attesi) != quanti
            or dati[:quanti] != attesi):
        raise ValueError(f"Dati diversi dall'immagine dell'unità {numero}, ADU {adu}")
    return True


class ControllerProvaA3(ControllerTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.esiti = Counter()
        self.letture_verificate = 0

    def _prepara(self, params):
        risposta = self.io_processor.scambia([0x12, *params], limite=1_000_000)
        comando, stato = params[1], risposta[1]
        self.esiti[comando, stato] += 1
        if comando >> 8 == 0x0E:
            self.fase1_count += 1
        self.letture_verificate += verifica_lettura(self.io_processor, params, risposta)
        self._inietta_risposta(risposta)


class ControllerProvaCRU(ControllerA3):
    """Confronta le letture del controller normale con l'immagine montata."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.letture_verificate = 0

    def _registra(self, richiesta, risposta, scartata):
        super()._registra(richiesta, risposta, scartata)
        self.letture_verificate += verifica_lettura(self.io_processor, richiesta[1:9], risposta)


def sessione_sperimentale(cru: bool = False, disco: Path = DISCO_LAVORO,
                          altre_unita: Mapping[int, Path] | None = None,
                          unita_scrivibili: Set[int] = frozenset()) -> SessioneDS990:
    altre_unita = altre_unita or {}
    if not unita_scrivibili <= altre_unita.keys():
        raise ValueError("Solo le unità aggiuntive montate possono essere scrivibili")
    s = SessioneDS990(disco=disco, ctrl_cls=ControllerProvaCRU if cru else ControllerProvaA3)
    if not cru:
        s.m.io_processor.attiva_a3(s.disk_data)
    for numero, percorso in altre_unita.items():
        s.monta_unita(numero, percorso, scrivibile=numero in unita_scrivibili)
    return s


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cru", action="store_true", help="scambia una word alla volta via CRU")
    parser.add_argument("--disco", type=Path, default=DISCO_LAVORO, help="immagine dell'unità 0")
    for numero in (1, 2, 3):
        parser.add_argument(f"--unita{numero}", type=Path, help=f"immagine dell'unità {numero}")
    args = parser.parse_args()
    immagini = {numero: percorso for numero, percorso in
                enumerate((args.unita1, args.unita2, args.unita3), start=1)
                if percorso is not None}
    print("Prova A3 con R5 dalla geometria, lato dall'indirizzo di traccia e CRU in 12 da CRC")
    s = sessione_sperimentale(cru=args.cru, disco=args.disco, altre_unita=immagini)
    raggiunto = s.avvia_fino_al_prompt()
    print(f"prompt={raggiunto} main={s.m.cpu.istruzioni} "
          f"A2={s.m.io_processor.cpu.istruzioni} IRQ3={s.irq3n} IRQ9={s.irq9n} "
          f"xfers={s.ctrl.xfers} task={len(s.ctrl.task_requests)}")
    for (comando, stato), n in sorted(s.ctrl.esiti.items()):
        print(f"H1={comando:04X} H0={stato:04X} n={n}")
    print(f"letture verificate={s.ctrl.letture_verificate}")
    if args.cru:
        print(f"risposte scartate dal main={len(s.ctrl.risposte_scartate)}")
    print(f"SHA-256 RAM={hashlib.sha256(s.m.ram).hexdigest()}")
    return 0 if raggiunto else 1


if __name__ == "__main__":
    raise SystemExit(main())
