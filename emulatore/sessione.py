#!/usr/bin/env python3
"""Sessione di emulazione DS990/1: CPU, floppy, tastiera, stampante e timer.

Questo modulo consolida il comportamento usato negli script sperimentali
(exp_basic.py / exp_task_proto.py) in una classe riutilizzabile da script e
test di regressione.  Non contiene scorciatoie sul contenuto del BASIC o del
sistema operativo: esegue soltanto istruzioni del firmware originale e
fornisce gli ingressi hardware (settori del disco, bit CRU della tastiera,
interrupt di timer e del controller).

Fonti degli ingressi simulati:

- I/O: il collegamento CRU trasferisce una word alla volta alla ROM A2
  sul secondo TMS9900. L'I/O floppy passa per le porte A3;
- tastiera: matrice in `tastiera.py` (tabella riversata dal firmware);
- IRQ3: interrupt periodico usato dal test per far girare lo scheduler e i
  task del firmware (il timer reale e' gestito dalla scheda I/O, non ancora
  emulata);
- IRQ9: livello alzato dal controller FDC quando c'e' una risposta in coda.
- IRQ7: conferma del carattere trasmesso sul canale seriale di LP01.

I tempi (pausa fra i tasti, periodo IRQ3) sono parametri della sessione:
cambiarli cambia solo quando gli ingressi arrivano alla CPU, non il
comportamento del firmware.
"""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from typing import Callable, Generator, List, Optional, Sequence

from controller_a3 import ControllerA3
from ds990 import DS990Model1
from fdc import ControllerTask, CRU_FDC, m_istr
from immagine_hfe import FIRME_HFE
from lettore_a3 import LettoreA3
from percorsi import DISCO_LAVORO, IO_ROMS, ROMS
from stampante import IRQ_LP01, StampanteLP01
from tastiera import IRQ_TASTIERA, TASTI, Tastiera771, configura_cru
from video import VIDEO_BASE, VIDEO_FINE, carica_font, png_schermo, testo_schermo


class SessioneDS990:
    """Macchina DS990/1 con FDC, tastiera e interrupt per prove headless."""

    def __init__(self, disco: Path | None = DISCO_LAVORO,
                 rom_dir: Path = ROMS,
                 responder: Optional[Callable] = None,
                 overlay_rule: str = "99",
                 pausa: int = 30000,
                 periodo_irq3: int = 5000,
                 ctrl_cls: Optional[Callable[..., ControllerTask]] = None,
                 io_rom_dir: Optional[Path] = IO_ROMS,
                 *, sistema_scrivibile: bool = False):
        self.disco = Path(disco) if disco is not None else None
        self._percorsi_unita: dict[int, Path] = {0: self.disco} if self.disco is not None else {}
        self.rom_dir = Path(rom_dir)
        self.pausa = pausa
        self.periodo_irq3 = periodo_irq3

        self.disk_data = self.disco.read_bytes() if self.disco is not None else b""
        self.m = DS990Model1(rom_dir=self.rom_dir, overlay_rule=overlay_rule,
                             io_rom_dir=io_rom_dir)
        if ctrl_cls is None:
            ctrl_cls = (ControllerA3 if responder is None and self.m.io_processor is not None
                        else ControllerTask)
        if ctrl_cls is ControllerTask and self.disk_data.startswith(FIRME_HFE):
            raise ValueError("Per montare un HFE occorre il controller A3")
        self._ctrl_cls = ctrl_cls
        self._responder = responder
        self.ctrl = self._crea_controller()
        if isinstance(self.ctrl, ControllerA3):
            if self.m.io_processor is None or responder is not None:
                raise ValueError("Il controller A3 richiede la ROM I/O e gestisce tutti i frame")
            if self.disco is not None:
                self.m.io_processor.attiva_a3(self.disk_data, scrivibile=sistema_scrivibile)
        elif sistema_scrivibile:
            raise ValueError("L'overlay del disco di sistema richiede il controller A3")
        self._collega_controller()
        self.stampante = StampanteLP01()
        self.stampante.collega(self.m)
        self._azzera_temporizzazione()

    def _crea_controller(self) -> ControllerTask:
        ctrl = self._ctrl_cls(self.disk_data, responder=self._responder)
        ctrl.io_processor = self.m.io_processor
        return ctrl

    def _collega_controller(self) -> None:
        if isinstance(self.ctrl, ControllerA3):
            self.ctrl.collega()
        for b in CRU_FDC:
            self.m.imposta_ingresso_cru(b, self.ctrl.cru_in)
        self.m.aggiungi_callback_lettura_cru(self.ctrl.read_cb)
        self.m.aggiungi_callback_scrittura_cru(self.ctrl.write_cb)

    def _azzera_temporizzazione(self) -> None:
        self.irq3n = 0
        self.irq9n = 0
        self._last_irq3 = 0
        self._periodo_irq3_cicli: int | None = None
        self._irq_al_dispatcher = True
        self._menu_raggiunto = False
        self._tastiera_771: Tastiera771 | None = None

    def riaccendi(self) -> None:
        """Riparte dallo stato di accensione con gli stessi dischi montati."""
        self.m = self.m.nuova_accensione()
        self.ctrl = self._crea_controller()
        self._collega_controller()
        self.stampante.collega(self.m)
        self._azzera_temporizzazione()

    def imposta_timer_a_cicli(self, periodo: int | None) -> None:
        """Seleziona un periodo IRQ3 in cicli CPU per l'esecuzione temporizzata."""
        if periodo is not None and periodo <= 0:
            raise ValueError("Il periodo IRQ3 deve essere positivo")
        self._periodo_irq3_cicli = periodo
        self.m.cpu.cicli = 0 if periodo is not None else None
        self._last_irq3 = self._tempo_irq3()

    def _tempo_irq3(self) -> int:
        cpu = self.m.cpu
        return cpu.istruzioni if cpu.cicli is None else cpu.cicli

    # ------------------------------------------------------------ utilità
    def leggi_word(self, addr: int) -> int:
        return (self.m.ram[addr & 0xFFFE] << 8) | self.m.ram[(addr & 0xFFFE) + 1]

    def video_bytes(self) -> bytes:
        return bytes(self.m.ram[VIDEO_BASE:VIDEO_FINE])

    @property
    def modo_771(self) -> bool:
        return self._tastiera_771 is not None

    def schermata(self, solo_non_vuote: bool = True) -> List[str]:
        return testo_schermo(bytes(self.m.ram), solo_non_vuote=solo_non_vuote)

    def dump_ram(self, percorso: Path) -> None:
        Path(percorso).write_bytes(bytes(self.m.ram))

    def salva_schermata(self, percorso: Path) -> None:
        """Esporta il raster del VDU in un nuovo file PNG."""
        dati = png_schermo(self.video_bytes(), carica_font(), acceso=self.m.video_acceso,
                           cursore_inverso=self.m.cursore_inverso)
        file = percorso.open("xb")
        try:
            with file:
                file.write(dati)
        except BaseException:
            with suppress(OSError):
                percorso.unlink()
            raise

    def monta_unita(self, numero: int, percorso: Path, *, scrivibile: bool = False) -> None:
        """Monta un HFE o un IMG su DS02–DS04, con overlay facoltativo."""
        io = self.m.io_processor
        if io is None or (io.bus.lettore is None and not isinstance(self.ctrl, ControllerA3)):
            raise ValueError("Il montaggio di unità aggiuntive richiede il controller A3")
        if numero not in (1, 2, 3):
            raise ValueError("Unità aggiuntiva attesa fra 1 e 3")
        percorso = Path(percorso)
        io.bus.monta_unita(numero, LettoreA3(percorso.read_bytes(), scrivibile=scrivibile))
        self._percorsi_unita[numero] = percorso

    def percorso_unita(self, numero: int) -> Path | None:
        return self._percorsi_unita.get(numero)

    def formato_unita(self, numero: int) -> str | None:
        """Formato del supporto montato sulla singola unità A3."""
        io = self.m.io_processor
        lettore = io.bus.lettore_unita(numero) if io is not None else None
        if lettore is None:
            return None
        return "SSSD" if lettore.lati == 1 else "DSDD"

    def cambia_supporto(self, numero: int, percorso: Path | None, *,
                        scrivibile: bool = False, esporta_precedente: Path | None = None) -> None:
        """Espelle o sostituisce un floppy dati a macchina accesa."""
        if numero not in (1, 2, 3):
            raise ValueError("Il cambio disco è disponibile su DS02–DS04")
        self._sostituisci_supporto(numero, percorso, scrivibile, esporta_precedente)

    def cambia_disco_avvio(self, percorso: Path | None, *, scrivibile: bool = False,
                          esporta_precedente: Path | None = None) -> None:
        """Sostituisce o espelle DS01 e riaccende la macchina."""
        self._sostituisci_supporto(0, percorso, scrivibile, esporta_precedente)
        self.riaccendi()

    def _sostituisci_supporto(self, numero: int, percorso: Path | None,
                             scrivibile: bool, esporta_precedente: Path | None) -> None:
        io = self.m.io_processor
        if io is None or (io.bus.lettore is None and not isinstance(self.ctrl, ControllerA3)):
            raise ValueError("Il cambio disco richiede il controller A3")
        bus = io.bus
        if io.scambio_in_corso:
            raise ValueError("Scambio A2 in corso. Riprova al prompt TX5.")
        precedente = bus.lettore_unita(numero)
        if esporta_precedente is None and precedente is not None and precedente.ha_scritture:
            raise ValueError("Indica un file di uscita per conservare le scritture del disco montato")
        nuovo = None
        dati = b""
        if percorso is not None:
            percorso = Path(percorso)
            dati = percorso.read_bytes()
            nuovo = LettoreA3(dati, scrivibile=scrivibile)
        if esporta_precedente is not None:
            self.esporta_unita(numero, esporta_precedente)
        bus.cambia_supporto(numero, nuovo)
        if percorso is None:
            self._percorsi_unita.pop(numero, None)
        else:
            self._percorsi_unita[numero] = percorso
        if numero == 0:
            self.disco = percorso
            self.disk_data = dati

    def esporta_unita(self, numero: int, percorso: Path) -> None:
        """Applica l'overlay a un nuovo IMG o HFE, secondo l'estensione."""
        io = self.m.io_processor
        lettore = io.bus.lettore_unita(numero) if io is not None else None
        if lettore is None or not lettore.scrivibile:
            raise ValueError(f"L'unità {numero} non ha un overlay di scrittura")
        percorso = Path(percorso)
        if percorso.suffix.lower() == ".hfe":
            dati = lettore.esporta_hfe()
        else:
            if lettore.errori_crc_residui:
                raise ValueError("Scegli un file di uscita .HFE per conservare i CRC errati")
            if lettore.ha_record_cancellati:
                raise ValueError("Scegli un file di uscita .HFE per conservare le marche FM F8")
            dati = lettore.esporta()
        file = percorso.open("xb")
        try:
            with file:
                file.write(dati)
        except BaseException:
            with suppress(OSError):
                percorso.unlink()
            raise

    # ------------------------------------------------------------ avvio
    def avvia_da_load(self) -> None:
        self.m.avvia_da_load()

    @staticmethod
    def _completa_avvio(passi: Generator[None, None, bool]) -> bool:
        try:
            while True:
                next(passi)
        except StopIteration as esito:
            return esito.value

    def _inizializza_avvio(self) -> bool:
        return self._completa_avvio(self._inizializza_avvio_a_blocchi(12_000))

    def _inizializza_avvio_a_blocchi(self, blocco: int) -> Generator[None, None, bool]:
        m = self.m
        self.avvia_da_load()
        # Fase di boot fino all'ingresso del ciclo di inizializzazione.
        for i in range(1_000_000):
            if i and i % blocco == 0:
                yield
            m_istr[0] = m.cpu.istruzioni
            if m.cpu.pc == 0x6328:
                break
            if m.cpu.pc == 0xFD42 and m.cpu.wp == 0xFB00:
                # La ROM ha già scritto LOAD ERROR e resta su JMP >FD42.
                return False
            if not m.cpu.step():
                break
        # Inizializzazione con 10 interrupt di timer (IRQ3) come negli script.
        irq_init = 0
        for i in range(400_000):
            if i and i % blocco == 0:
                yield
            pc = m.cpu.pc
            if pc in (0x6328, 0x63BE) and (m.cpu.st & 0x0F) >= 3 and irq_init < 10:
                irq_init += 1
                m.cpu.interrupt(3)
            if m.cpu.pc == 0x4A7C and irq_init >= 10:
                break
            if not m.cpu.step():
                break
        return True

    def avvia_al_menu(self, limite_menu: int = 6_000_000, *, irq_libere: bool = False) -> bool:
        """Esegue il boot fino al messaggio del menu TX5 in RAM video."""
        return self._completa_avvio(self.avvio_menu_a_blocchi(12_000, limite_menu, irq_libere=irq_libere))

    def avvio_menu_a_blocchi(self, blocco: int, limite_menu: int = 6_000_000, *,
                            irq_libere: bool = False) -> Generator[None, None, bool]:
        if not (yield from self._inizializza_avvio_a_blocchi(blocco)):
            return False
        m = self.m
        # Ciclo del menu: servire le risposte FDC con IRQ9 finché il menu
        # non viene disegnato in RAM video.
        for i in range(limite_menu):
            if i and i % blocco == 0:
                yield
            m_istr[0] = m.cpu.istruzioni
            pc = m.cpu.pc
            if pc == 0x4A80 and self.ctrl.irq_level == 9 and (m.cpu.st & 0x0F) >= 9:
                self.irq9n += 1
                m.cpu.interrupt(9)
            if b"ENTER SELECTED CHARACTER" in self.video_bytes():
                self._menu_raggiunto = True
                self._last_irq3 = self._tempo_irq3()
                self._irq_al_dispatcher = not irq_libere
                return True
            if not m.cpu.step():
                break
        return False

    def avvia_configurato(self, limite: int = 3_000_000) -> bool:
        """Lascia eseguire il boot di un sistema con avvio automatico SETMOD."""
        if not self._inizializza_avvio():
            return False
        self._last_irq3 = self._tempo_irq3()
        self._irq_al_dispatcher = False
        self.esegui_fino_a(None, limite=limite)
        return True

    def avvia_da_disco(self, *, automatico: bool = False) -> bool:
        """Avvia la console del sistema secondo il supporto su DS01."""
        if self.formato_unita(0) == "SSSD":
            return self.avvia_771()
        if automatico:
            return self.avvia_configurato()
        return self.avvia_al_menu(irq_libere=True)

    def avvia_771(self, limite: int = 2_000_000) -> bool:
        """Carica il bootstrap 771 da DS01 nel banco DS990/1."""
        io = self.m.io_processor
        lettore = io.bus.lettore if io is not None else None
        if not isinstance(self.ctrl, ControllerA3) or lettore is None or lettore.lati != 1:
            raise ValueError("L'avvio 771 richiede un floppy FD800 SSSD su DS01 e il controller A3")

        m = self.m
        self.avvia_da_load()
        # A FC8E il caricatore DS990/1 sta per inviare la prima lettura.
        # Il ramo FM della ROM A2 numera i settori da 1.
        if not self.esegui_fino_a(lambda: m.cpu.pc in (0xFC8E, 0xFD42), limite=500_000):
            return False
        if m.cpu.pc != 0xFC8E:
            return False
        m.write_word(0xFC20, 0x0101)
        if not self.esegui_fino_a(lambda: m.cpu.pc in (0xFCAA, 0xFD42), limite=500_000):
            return False
        if m.cpu.pc != 0xFCAA or self.leggi_word(0x00A0) != 0x00AA:
            return False

        # A FCAA il caricatore DS990/1 si aspetta un volume TX5. Entra
        # invece nel bootstrap 771 appena letto e indica l'unità DS01.
        m.write_byte(0x00A9, 0)
        m.cpu.pc = self.leggi_word(0x00A0)
        self._tastiera_771 = Tastiera771(m)
        self._irq_al_dispatcher = False
        self._last_irq3 = self._tempo_irq3()
        pronto = self.esegui_fino_a(
            lambda: (b"771   SYSTEM READY" in self.video_bytes()
                     or b"ENTER SELECTED CHARACTER" in self.video_bytes()), limite=limite)
        if pronto:
            self.attendi(1000)
        return pronto

    # ------------------------------------------------------------ esecuzione
    def esegui_fino_a(self, condizione: Optional[Callable[[], bool]] = None,
                      limite: int = 1_000_000) -> bool:
        """Esegue istruzioni servendo le periferiche e il timer periodico.

        Il percorso di sviluppo conserva la temporizzazione di riferimento
        a 0x4A80. In run-only il firmware attende anche fuori dal dispatcher:
        il timer periodico e il controller interrompono secondo la maschera.
        """
        m = self.m
        stampante = self.stampante
        a_cicli = self._periodo_irq3_cicli is not None
        periodo = self._periodo_irq3_cicli or self.periodo_irq3
        if not self._last_irq3:
            self._last_irq3 = self._tempo_irq3()
        for _ in range(limite):
            m_istr[0] = m.cpu.istruzioni
            dispatcher = not self._irq_al_dispatcher or m.cpu.pc == 0x4A80
            if dispatcher or a_cicli or stampante.irq_pendente:
                maschera = m.cpu.st & 0x0F
                dati_pronti = dispatcher and maschera >= 9 and self.ctrl.irq_level == 9
                ora = m.cpu.cicli if a_cicli else m.cpu.istruzioni
                trascorso = ora - self._last_irq3
                timer_scaduto = (dispatcher or a_cicli) and maschera >= 3 and trascorso >= periodo
                if timer_scaduto and (a_cicli or not self._irq_al_dispatcher or not dati_pronti):
                    self._last_irq3 = ora - trascorso % periodo if a_cicli else ora
                    self.irq3n += 1
                    m.cpu.interrupt(3)
                    continue
                if stampante.irq_pendente and maschera >= IRQ_LP01:
                    stampante.conferma_carattere()
                    m.cpu.interrupt(IRQ_LP01)
                    continue
                if dati_pronti:
                    self.irq9n += 1
                    m.cpu.interrupt(9)
                    continue
                if (self._tastiera_771 is not None and self._tastiera_771.pronto
                        and maschera >= IRQ_TASTIERA):
                    m.cpu.interrupt(IRQ_TASTIERA)
                    continue
            if not m.cpu.step():
                break
            if condizione is not None and condizione():
                return True
        return condizione is not None and condizione()

    def attendi(self, n: int, limite: int = 2_000_000) -> bool:
        """Esegue fino a quando sono state eseguite almeno n istruzioni."""
        obiettivo = self.m.cpu.istruzioni + n
        return self.esegui_fino_a(lambda: self.m.cpu.istruzioni >= obiettivo,
                                  limite=limite)

    # ------------------------------------------------------------ tastiera
    def inietta(self, codice: int, variante: int) -> None:
        if self._tastiera_771 is not None:
            self._tastiera_771.presenta(codice, variante)
        else:
            configura_cru(self.m, codice, variante)
            self.m.cpu.interrupt(IRQ_TASTIERA)

    def attendi_consumo(self, timeout: int = 400_000) -> bool:
        t0 = self.m.cpu.istruzioni
        tastiera = self._tastiera_771
        if tastiera is not None:
            # Aspetta la conferma CRU e l'eventuale rientro dal workspace
            # di IRQ12 prima del tasto successivo.
            wp_tastiera = self.leggi_word(IRQ_TASTIERA * 4)
            return self.esegui_fino_a(
                lambda: (not tastiera.pronto and self.m.cpu.wp != wp_tastiera
                         and self.m.cpu.istruzioni - t0 > 1000),
                limite=timeout)
        ok = self.esegui_fino_a(
            lambda: self.m.ram[0x082E] == 0 and
            self.m.cpu.istruzioni - t0 > 1000, limite=timeout)
        return ok

    def premi_carattere(self, ch: str, pausa: Optional[int] = None) -> bool:
        if ch not in TASTI:
            raise KeyError(f"carattere non presente nella matrice tastiera: {ch!r}")
        return self.premi_codice(*TASTI[ch], pausa=pausa)

    def premi_codice(self, codice: int, variante: int, pausa: Optional[int] = None) -> bool:
        """Invia una scansione e attende che il firmware la consumi."""
        pausa = self.pausa if pausa is None else pausa
        if pausa:
            self.attendi(pausa)
        self.inietta(codice, variante)
        return self.attendi_consumo()

    def premi(self, testo: str, pausa: Optional[int] = None) -> bool:
        """Digita `testo` un carattere alla volta, attendendone il consumo."""
        for ch in testo:
            if not self.premi_carattere(ch, pausa):
                return False
        return True

    def premi_codici(self, sequenza: Sequence[tuple]) -> bool:
        """Digita una sequenza di coppie (codice, variante)."""
        for k, var in sequenza:
            if not self.premi_codice(k, var):
                return False
        return True

    # ------------------------------------------------------------ prompt
    def attendi_prompt_data_ora(self, limite: int = 3_000_000) -> bool:
        return self.esegui_fino_a(
            lambda: b"MM/DD/YY HH:MM:SS?" in self.video_bytes(),
            limite=limite)

    def attendi_pronto_basic(self, limite: int = 2_000_000) -> bool:
        return self.esegui_fino_a(
            lambda: b"BYTES FREE" in self.video_bytes(), limite=limite)

    def seleziona_menu(self, testo: str = "D\r",
                       attesa_iniziale: int = 1000) -> bool:
        """Digita la scelta al menu TX5 (primo tasto dopo attesa_iniziale).

        Il primo carattere viene iniettato dopo `attesa_iniziale` istruzioni
        (negli script di riferimento: 1000), i successivi dopo `pausa`.
        """
        if not testo:
            return True
        self.attendi(attesa_iniziale)
        k, var = TASTI[testo[0]]
        self.inietta(k, var)
        if not self.attendi_consumo():
            return False
        if not self.premi(testo[1:]):
            return False
        self._irq_al_dispatcher = testo[0].upper() != "R"
        return True

    def avvia_fino_al_prompt(self, scelta: str = "D\r") -> bool:
        if not self.avvia_al_menu():
            return False
        if not self.seleziona_menu(scelta):
            return False
        return self.attendi_prompt_data_ora()

    def avvia_fino_al_basic(self, data_ora: str = "01/01/80 12:00:00",
                            passi_finali: int = 800000) -> bool:
        """Percorso completo menu -> data/ora -> pronto BASIC.

        Dopo l'invio di data/ora esegue `passi_finali` istruzioni, stessa
        temporizzazione usata negli script di regressione storici.
        """
        if not self.avvia_fino_al_prompt():
            return False
        if not self.premi(data_ora + "\r"):
            return False
        self.esegui_fino_a(None, limite=passi_finali)
        return self.attendi_pronto_basic()

    def configura_run_only(self) -> bool:
        """Assegna la memoria alla console dopo l'immissione della data in R."""
        for domanda, risposta in ((b"STATION NUMBER: ", "1"),
                                  (b"PERCENT MEMORY: ", "100"),
                                  (b"STATION NUMBER: ", "")):
            if not self._attendi_richiesta(domanda) or not self.premi(risposta + "\r"):
                return False
        return self._attendi_richiesta(b"PROGRAM: ")

    def _attendi_richiesta(self, domanda: bytes) -> bool:
        # Il marker distingue il prompt corrente da eventuali occorrenze
        # rimaste sullo schermo dopo una risposta.
        prompt = domanda + b"\x7f"
        return self.esegui_fino_a(lambda: prompt in self.video_bytes())


def premuto_da_tasto(testo: str) -> List[tuple]:
    """Traduce un testo in coppie (codice scan, variante)."""
    return [TASTI[ch] for ch in testo]
