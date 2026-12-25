"""Console interattiva 80×24 basata sul buffer video del DS990/1."""

from __future__ import annotations

import curses
from collections import deque
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path
from typing import Callable

from percorsi import valida_uscita
from sessione import SessioneDS990
from tastiera import IRQ_TASTIERA, SCAN_FUNZIONI, TASTI
from video import CARATTERE_CURSORE, COLONNE, MARKER, MASCHERA_CARATTERE, MEZZA_INTENSITA, RIGHE

_STAMPABILI = (b" " * 0x20 + bytes(range(0x20, MARKER)) + bytes([CARATTERE_CURSORE])) * 2
_RITORNO_C = b'TYPE "!" TO RETURN TO THE BASIC SYSTEM'
_TASTO_MENU = "\x07"
_FUNZIONI_TERMINALE = {getattr(curses, f"KEY_F{n}"): scan for n, scan in enumerate(SCAN_FUNZIONI, 1)}
_TASTI_TERMINALE = {
    curses.KEY_ENTER: "\r",
    curses.KEY_BACKSPACE: "\x7f",
    curses.KEY_DC: "\x7f",
    "\b": "\x7f",
}


def _mostra(schermo: curses.window, video: bytes, avviso: str, *,
            acceso: bool, cursore_inverso: bool) -> None:
    altezza, larghezza = schermo.getmaxyx()
    schermo.erase()
    if altezza < RIGHE or larghezza < COLONNE:
        schermo.addnstr(0, 0, "Ingrandisci il terminale a 80×24. Ctrl+G apre il menu.",
                         max(0, larghezza - 1))
    else:
        for riga in range(RIGHE if acceso else 0):
            inizio = riga * COLONNE
            codici = video[inizio:inizio + COLONNE]
            testo = codici.translate(_STAMPABILI).decode("ascii")
            # ncurses può segnalare la fine della finestra dopo aver
            # scritto l'ultima cella di un terminale esattamente 80×24.
            with suppress(curses.error):
                schermo.addstr(riga, 0, testo)
            for colonna, codice in enumerate(codici):
                attributo = curses.A_DIM if codice & MEZZA_INTENSITA else 0
                if cursore_inverso and (codice & MASCHERA_CARATTERE) == MARKER:
                    attributo |= curses.A_REVERSE
                if attributo:
                    schermo.chgat(riga, colonna, 1, attributo)
        if altezza > RIGHE:
            schermo.addnstr(RIGHE, 0, avviso or "Ctrl+G Menu emulatore", larghezza - 1)
    schermo.refresh()


def _dialogo(schermo: curses.window, righe: list[str]) -> None:
    altezza, larghezza = schermo.getmaxyx()
    schermo.erase()
    for riga, testo in enumerate(righe[:altezza]):
        schermo.addnstr(riga, 0, testo, larghezza - 1)


def _menu_emulatore(schermo: curses.window) -> str | None:
    schermo.timeout(-1)
    while True:
        _dialogo(schermo, ["Menu emulatore DS990/1", "D   Dischi dati", "S   Cambia disco di avvio e riavvia",
                          "R   Riavvia", "P   Salva schermata PNG",
                          "Q   Salva e chiudi", "Esc Torna alla macchina"])
        schermo.refresh()
        tasto = schermo.get_wch()
        if tasto == "\x1b":
            return None
        if isinstance(tasto, str) and tasto.lower() in ("d", "s", "r", "p", "q", _TASTO_MENU):
            return tasto.lower()


def _leggi_riga(schermo: curses.window, righe: list[str]) -> str | None:
    valore = ""
    while True:
        _, larghezza = schermo.getmaxyx()
        _dialogo(schermo, righe + [valore[-max(1, larghezza - 2):]])
        with suppress(curses.error):
            schermo.move(len(righe), min(len(valore), larghezza - 2))
        schermo.refresh()
        tasto = schermo.get_wch()
        if tasto == "\x1b":
            return None
        if tasto in ("\r", "\n", curses.KEY_ENTER):
            return valore
        if tasto in ("\b", "\x7f", curses.KEY_BACKSPACE):
            valore = valore[:-1]
        elif isinstance(tasto, str) and tasto.isprintable():
            valore += tasto


def _cambia_disco(schermo: curses.window, s: SessioneDS990, uscite: dict[int, Path], *,
                  sistema: bool = False) -> bool:
    schermo.timeout(-1)
    try:
        with suppress(curses.error):
            curses.curs_set(1)
        if sistema:
            numero = 0
            titolo = "Cambio disco di avvio DS01    Esc annulla"
            richiesta = "Percorso del nuovo IMG/HFE (riavvio dopo il cambio)"
        else:
            unita = []
            for n in (1, 2, 3):
                formato = s.formato_unita(n)
                montato = f"{formato}  {s.percorso_unita(n)}" if formato else "(vuota)"
                unita.append(f"DS{n + 1:02}  {montato}")
            scelta = _leggi_riga(schermo, ["Cambio floppy    Esc annulla", *unita,
                                         "Unità (2, 3 o 4)"])
            if scelta is None:
                return False
            if scelta not in ("2", "3", "4"):
                raise ValueError("Seleziona un'unità fra DS02 e DS04")
            numero = int(scelta) - 1
            titolo = f"Cambio floppy DS{scelta.zfill(2)}    Esc annulla"
            richiesta = "Percorso del nuovo IMG/HFE (vuoto per espellere)"
        origine = _leggi_riga(schermo, [titolo, richiesta])
        if origine is None:
            return False
        percorso = Path(origine).expanduser() if origine else None
        if sistema and percorso is None:
            raise ValueError("Indica il percorso del nuovo disco di avvio")
        uscita = None
        if percorso is not None:
            nome = _leggi_riga(schermo, [titolo, "Nuovo file di uscita IMG/HFE (vuoto per sola lettura)"])
            if nome is None:
                return False
            if nome:
                uscita = Path(nome).expanduser()
                valida_uscita(uscita, uscite.values())
        precedente = uscite.get(numero)
        if sistema:
            s.cambia_disco_avvio(percorso, scrivibile=uscita is not None, esporta_precedente=precedente)
        else:
            s.cambia_supporto(numero, percorso, scrivibile=uscita is not None, esporta_precedente=precedente)
        if uscita is None:
            uscite.pop(numero, None)
        else:
            uscite[numero] = uscita
        return True
    except (OSError, RuntimeError, ValueError) as err:
        _dialogo(schermo, ["Cambio floppy interrotto", str(err), "Premi un tasto per tornare"])
        schermo.refresh()
        schermo.get_wch()
        return False
    finally:
        with suppress(curses.error):
            curses.curs_set(0)


def _salva_schermata(schermo: curses.window, s: SessioneDS990, occupate: Iterable[Path]) -> str:
    nome = _leggi_riga(schermo, ["Salva schermata PNG    Esc annulla", "Percorso del nuovo file"])
    if not nome:
        return ""
    try:
        percorso = Path(nome).expanduser()
        valida_uscita(percorso, occupate)
        s.salva_schermata(percorso)
    except (OSError, RuntimeError, ValueError) as err:
        _dialogo(schermo, ["Schermata non salvata", str(err), "Premi un tasto per tornare"])
        schermo.refresh()
        schermo.get_wch()
        return ""
    return f"Schermata salvata in {percorso}"


def _ciclo(schermo: curses.window, s: SessioneDS990, passi_dopo_invio: int,
           avvia: Callable[[], bool], uscite: dict[int, Path]) -> None:
    with suppress(curses.error):
        curses.curs_set(0)
    curses.set_escdelay(30)
    precedente = None
    avviso = ""
    coda: deque[str | int] = deque()
    prossimo_tasto = 0
    while True:
        video = s.video_bytes()
        acceso = s.m.video_acceso
        inverso = s.m.cursore_inverso
        quadro = (schermo.getmaxyx(), video, avviso, acceso, inverso)
        if quadro != precedente:
            _mostra(schermo, video, avviso, acceso=acceso, cursore_inverso=inverso)
            precedente = quadro
        schermo.timeout(0 if coda else 20)
        try:
            tasto = schermo.get_wch()
        except curses.error:
            tasto = None
        if tasto == _TASTO_MENU:
            comando = _menu_emulatore(schermo)
            precedente = None
            if comando == "q":
                return
            elif comando == "p":
                avviso = _salva_schermata(schermo, s, uscite.values())
            elif comando == "d":
                if not coda and (MARKER in video or _RITORNO_C in video):
                    _cambia_disco(schermo, s, uscite)
                    avviso = ""
                else:
                    avviso = "Attendi il prompt per cambiare floppy."
            elif comando in ("r", "s"):
                if comando == "r":
                    s.riaccendi()
                elif not _cambia_disco(schermo, s, uscite, sistema=True):
                    continue
                coda.clear()
                prossimo_tasto = 0
                _mostra(schermo, video, "Riavvio DS990/1…", acceso=acceso, cursore_inverso=inverso)
                avviso = "" if avvia() else "Avvio fallito. Ctrl+G apre il menu emulatore."
                curses.flushinp()
            if comando != _TASTO_MENU:
                continue
        tasto = _TASTI_TERMINALE.get(tasto, tasto)
        if tasto in TASTI or tasto in _FUNZIONI_TERMINALE:
            if tasto == "\x1b":
                coda.clear()
            coda.append(tasto)
        if coda:
            tasto = coda[0]
            funzione = _FUNZIONI_TERMINALE.get(tasto)
            uscita_c = tasto == "!" and _RITORNO_C in video
            cpu = s.m.cpu
            # Il 771 accetta anche testo e SKIP nelle schermate senza cursore.
            if s.modo_771:
                puo_ricevere = True
            elif funzione is not None or tasto == _TASTO_MENU:
                puo_ricevere = (cpu.st & 0xF) >= IRQ_TASTIERA
            else:
                puo_ricevere = MARKER in video
            pronto = puo_ricevere and cpu.istruzioni >= prossimo_tasto
            if tasto == "\x1b" or uscita_c or pronto:
                coda.popleft()
                scan, variante = (funzione, 1) if funzione is not None else TASTI[tasto]
                avviso = ("" if s.premi_codice(scan, variante, pausa=0)
                          else "Tasto in attesa. Ctrl+G apre il menu emulatore.")
                # Invio e SKIP possono iniziare un comando con I/O.
                # Usa la stessa attesa dello script fra due righe incollate.
                pausa = passi_dopo_invio if tasto in ("\r", "\n", "\t") else s.pausa
                prossimo_tasto = s.m.cpu.istruzioni + pausa
        s.esegui_fino_a(None, limite=12_000)


def apri_console(s: SessioneDS990, passi_dopo_invio: int, *, avvia: Callable[[], bool],
                 uscite: dict[int, Path]) -> None:
    """Mostra il VDU e invia i tasti alla matrice CRU fino alla chiusura."""
    curses.wrapper(_ciclo, s, passi_dopo_invio, avvia, uscite)
