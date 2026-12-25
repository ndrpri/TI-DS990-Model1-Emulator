#!/usr/bin/env python3
"""Avvia TX5 o il bootstrap 771, in base al floppy su DS01.

Esegue il firmware originale e i settori di `mill_ok.dsk` tramite
`emulatore/sessione.py`, senza percorsi assoluti.  Per default stampa la
schermata e gli SHA-256 degli snapshot RAM al prompt data/ora, al pronto
BASIC e dopo il comando (default `PRINT 6*7`).

Esempi (dalla directory `progetti/Emulatore-DS990`):

    python3 prove/riproduci.py
    python3 prove/riproduci.py --comando 'PRINT 1+1'
    python3 prove/riproduci.py --data-ora '12/31/79 23:59:59' \
        --comando '10 PRINT 123' --comando 'RUN'
    python3 prove/riproduci.py --dump-prompt /tmp/ram_prompt.bin \
        --dump-basic /tmp/ram_final.bin --dump-comando /tmp/ram_cmd.bin

I dump e gli hash sono deterministici a parita' di parametri temporali
(`--pausa`, `--periodo-irq3`, `--limite-finale`).
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "emulatore"))
from fdc import ControllerTask  # noqa: E402
from percorsi import valida_uscita  # noqa: E402
from sessione import SessioneDS990  # noqa: E402


def sha256_ram(s: SessioneDS990) -> str:
    return hashlib.sha256(bytes(s.m.ram)).hexdigest()


def stampa_schermo(s: SessioneDS990) -> None:
    print("--- schermata ---")
    for riga in s.schermata(solo_non_vuote=True):
        print(riga)


def stampa_stato(s: SessioneDS990, fase: str) -> None:
    cpu = s.m.cpu
    print(f"{fase} istr={cpu.istruzioni} PC={cpu.pc:04X} WP={cpu.wp:04X} "
          f"irq3={s.irq3n} irq9={s.irq9n} xfers={s.ctrl.xfers}")
    print(f"{fase} sha256={sha256_ram(s)}")


def avvia_con_menu(s: SessioneDS990, args: argparse.Namespace) -> bool:
    if not s.avvia_fino_al_prompt("R\r" if args.run_only else "D\r"):
        print("ERRORE: prompt data/ora non raggiunto", file=sys.stderr)
        print(f"PC={s.m.cpu.pc:04X} istr={s.m.cpu.istruzioni}", file=sys.stderr)
        stampa_schermo(s)
        return False
    stampa_stato(s, "prompt")
    if args.dump_prompt:
        s.dump_ram(args.dump_prompt)
    if not s.premi(args.data_ora + "\r"):
        print("ERRORE: data/ora non consumata", file=sys.stderr)
        return False
    if args.run_only:
        if not s.configura_run_only():
            print("ERRORE: prompt PROGRAM non raggiunto", file=sys.stderr)
            stampa_schermo(s)
            return False
    else:
        s.esegui_fino_a(None, limite=args.limite_finale)
    if b"BYTES FREE" not in s.video_bytes():
        print("ERRORE: pronto BASIC non raggiunto", file=sys.stderr)
        print(f"PC={s.m.cpu.pc:04X} istr={s.m.cpu.istruzioni}", file=sys.stderr)
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--disco", type=Path, default=None,
                    help="IMG o HFE di sistema su DS01, con riconoscimento del formato")
    ap.add_argument("--salva-sistema", type=Path, metavar="USCITA",
                    help="abilita ed esporta l'overlay del disco di sistema su DS01")
    ap.add_argument("--controller-diretto", action="store_true",
                    help="usa il controller storico a settori per confronto")
    for numero in (1, 2, 3):
        ap.add_argument(f"--unita{numero}", type=Path,
                        help=f"IMG o HFE su DS{numero + 1:02}")
        ap.add_argument(f"--salva-unita{numero}", type=Path, metavar="USCITA",
                        help=f"abilita ed esporta l'overlay su DS{numero + 1:02}")
    ap.add_argument("--data-ora", default="01/01/80 12:00:00",
                    help="stringa inviata al prompt MM/DD/YY HH:MM:SS")
    modalita = ap.add_mutually_exclusive_group()
    modalita.add_argument("--run-only", metavar="VOLUME.FILE",
                          help="sceglie R e avvia il programma indicato")
    modalita.add_argument("--avvio-automatico", action="store_true",
                          help="segui l'avvio configurato sul disco da SETMOD")
    modalita.add_argument("--menu", action="store_true",
                          help="apre il menu TX5 o il sistema 771, secondo il disco su DS01")
    modalita.add_argument("--avvio-771", action="store_true",
                          help="avvia il bootstrap originale del 771 da un floppy SSSD su DS01")
    ap.add_argument("--interattivo", action="store_true",
                    help="apre la console 80×24 dopo l'avvio e i comandi iniziali")
    ap.add_argument("--comando", action="append", default=None,
                    help="riga da digitare in console (ripetibile); "
                         "default in D: PRINT 6*7")
    ap.add_argument("--pausa", type=int, default=30000,
                    help="istruzioni tra un tasto e il successivo")
    ap.add_argument("--periodo-irq3", type=int, default=5000,
                    help="periodo in istruzioni degli interrupt di timer")
    ap.add_argument("--limite-finale", type=int, default=800000,
                    help="istruzioni eseguite dopo data/ora e dopo ogni comando")
    ap.add_argument("--dump-prompt", type=Path,
                    help="scrive la RAM (65536 B) al prompt data/ora")
    ap.add_argument("--dump-basic", type=Path,
                    help="scrive la RAM (65536 B) alla fine della fase di avvio scelta")
    ap.add_argument("--dump-comando", type=Path,
                    help="scrive la RAM (65536 B) dopo l'ultimo comando")
    ap.add_argument("--schermata-png", type=Path, metavar="USCITA",
                    help="salva la schermata finale del VDU in un nuovo PNG")
    args = ap.parse_args()
    if args.interattivo and not (sys.stdin.isatty() and sys.stdout.isatty()):
        ap.error("--interattivo richiede un terminale")
    if (args.avvio_automatico or args.menu or args.avvio_771) and args.dump_prompt is not None:
        ap.error("--dump-prompt richiede l'avvio con data e ora")
    if args.avvio_771 and args.controller_diretto:
        ap.error("--avvio-771 richiede il controller A3")
    if args.run_only is not None and (not args.run_only.strip() or not args.run_only.isascii()
                                      or not args.run_only.isprintable() or '"' in args.run_only):
        ap.error("--run-only richiede il percorso TX5 del programma, senza virgolette nel valore")

    unita = {0: (args.disco, args.salva_sistema)}
    unita.update({n: (getattr(args, f"unita{n}"), getattr(args, f"salva_unita{n}"))
                  for n in (1, 2, 3)})
    uscite: dict[int, Path] = {}
    for numero, (origine, uscita) in unita.items():
        if args.controller_diretto and numero != 0 and origine is not None:
            ap.error("Le unità aggiuntive richiedono il controller A3")
        if uscita is None:
            continue
        if numero != 0 and origine is None:
            ap.error(f"--salva-unita{numero} richiede --unita{numero}")
        try:
            valida_uscita(uscita, uscite.values())
        except (OSError, RuntimeError, ValueError) as err:
            ap.error(str(err))
        uscite[numero] = uscita

    if args.schermata_png is not None:
        dump = (args.dump_prompt, args.dump_basic, args.dump_comando)
        try:
            valida_uscita(args.schermata_png, [*uscite.values(), *(p for p in dump if p is not None)])
        except (OSError, RuntimeError, ValueError) as err:
            ap.error(str(err))

    kwargs = dict(pausa=args.pausa, periodo_irq3=args.periodo_irq3,
                  sistema_scrivibile=args.salva_sistema is not None)
    if args.disco is not None:
        kwargs["disco"] = args.disco
    if args.controller_diretto:
        kwargs["ctrl_cls"] = ControllerTask
    try:
        s = SessioneDS990(**kwargs)
        for numero, (origine, uscita) in unita.items():
            if numero != 0 and origine is not None:
                s.monta_unita(numero, origine, scrivibile=uscita is not None)
    except (OSError, ValueError) as err:
        ap.error(str(err))

    sistema_sssd = s.formato_unita(0) == "SSSD"
    if sistema_sssd and (args.avvio_automatico or args.run_only or args.dump_prompt is not None):
        ap.error("DS01 contiene un disco SSSD. --run-only, --avvio-automatico e --dump-prompt "
                 "richiedono il percorso TX5 DS990/1. Per l'avvio 771 basta --disco.")

    riavvia = partial(s.avvia_da_disco, automatico=args.avvio_automatico)
    if args.avvio_771 or sistema_sssd:
        print("DS01 SSSD · avvio 771" if sistema_sssd else "Avvio 771 richiesto")
        try:
            raggiunto = s.avvia_771() if args.avvio_771 else riavvia()
        except ValueError as err:
            ap.error(str(err))
        if not raggiunto:
            print("ERRORE: DS01 richiede un floppy 771 avviabile", file=sys.stderr)
            stampa_schermo(s)
            return 1
        fase = "771"
    elif args.avvio_automatico:
        if not riavvia():
            print("ERRORE: caricamento del disco di sistema fallito", file=sys.stderr)
            stampa_schermo(s)
            return 1
        if b"ENTER SELECTED CHARACTER" in s.video_bytes():
            print("ERRORE: TX5 attende una modalità al menu", file=sys.stderr)
            stampa_schermo(s)
            return 1
        fase = "automatico"
    elif args.menu:
        if not riavvia():
            print("ERRORE: menu TX5 non raggiunto", file=sys.stderr)
            stampa_schermo(s)
            return 1
        fase = "menu"
    elif not avvia_con_menu(s, args):
        return 1
    else:
        fase = "basic"
    stampa_stato(s, fase)
    if args.dump_basic:
        s.dump_ram(args.dump_basic)

    if args.run_only:
        comandi = [f'"{args.run_only}"', *(args.comando or [])]
    elif args.comando is not None:
        comandi = args.comando
    else:
        comandi = ["PRINT 6*7"] if fase == "basic" and not args.interattivo else []
    if comandi and fase == "basic" and args.run_only is None:
        # Stesso allineamento degli script storici: il controllo di "BYTES
        # FREE" esegue un'istruzione prima di verificare la condizione.
        s.attendi_pronto_basic()
    for comando in comandi:
        if not s.premi(comando + "\r"):
            print("ERRORE: comando non consumato: %r" % comando,
                  file=sys.stderr)
            return 1
        s.esegui_fino_a(None, limite=args.limite_finale)
    if args.interattivo:
        from curses import error as ErroreConsole
        from console import apri_console

        try:
            apri_console(s, args.limite_finale, avvia=riavvia, uscite=uscite)
        except KeyboardInterrupt:
            print("Console interrotta", file=sys.stderr)
            return 130
        except ErroreConsole as err:
            print(f"ERRORE: console interattiva: {err}", file=sys.stderr)
            return 1
    stampa_stato(s, "comando")
    if args.dump_comando:
        s.dump_ram(args.dump_comando)
    stampa_schermo(s)
    for numero, uscita in sorted(uscite.items()):
        try:
            s.esporta_unita(numero, uscita)
        except (OSError, ValueError) as err:
            print(f"ERRORE: esportazione DS{numero + 1:02}: {err}", file=sys.stderr)
            return 1
        print(f"DS{numero + 1:02} esportata in {uscita}")
    if args.schermata_png is not None:
        try:
            s.salva_schermata(args.schermata_png)
        except (OSError, ValueError) as err:
            print(f"ERRORE: esportazione schermata: {err}", file=sys.stderr)
            return 1
        print(f"Schermata salvata in {args.schermata_png}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
