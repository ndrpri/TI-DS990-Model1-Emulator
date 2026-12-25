#!/usr/bin/env python3
"""Crea immagini HFE v1 TI FD1000 DSDD o FD800 SSSD.

Geometria, campi e gap secondo TI 2261885-9701, tabelle 1-15 e 1-16.
I dischi vuoti hanno riempimento DB67 in DSDD ed E5 in SSSD.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'emulatore'))

from immagine_hfe import BYTE_SETTORE_FM, CILINDRI, SETTORI, crea_hfe


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("uscita", metavar="HFE", type=Path, nargs="+")
    sorgente = parser.add_mutually_exclusive_group()
    sorgente.add_argument("--sssd", action="store_true", help="crea un floppy FD800 SSSD vuoto")
    sorgente.add_argument("--img", metavar="FILE", type=Path, help="codifica un IMG TI SSSD o DSDD")
    args = parser.parse_args()
    destinazioni = args.uscita
    if len({file.resolve() for file in destinazioni}) != len(destinazioni):
        parser.error("I percorsi di uscita devono essere distinti")
    for file in destinazioni:
        if file.exists():
            parser.error(f"Il file esiste già: {file}")
    try:
        dati = None
        if args.sssd:
            dati = b"\xE5" * (CILINDRI * SETTORI * BYTE_SETTORE_FM)
        elif args.img is not None:
            dati = args.img.read_bytes()
        immagine = crea_hfe(dati)
    except (OSError, ValueError) as err:
        parser.error(str(err))
    for file in destinazioni:
        with file.open("xb") as stream:
            stream.write(immagine)
        print(f"{file} ({len(immagine)} byte)")


if __name__ == "__main__":
    main()
