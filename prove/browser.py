#!/usr/bin/env python3
"""Console DS990/1 nel browser, servita sullo stesso Mac."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
import webbrowser
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Condition, Lock, Thread
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "emulatore"))
from ds990 import BASE_SPIE_TASTIERA, NUM_SPIE_TASTIERA
from percorsi import DISCHI, DISCO_LAVORO
from sessione import SessioneDS990
from tastiera import BIT_PAPER_ADV, IRQ_TASTIERA, MODS, SCAN_FUNZIONI, SCAN_NUMERICO_TI, SCAN_SPECIALI_TI, TASTI
from video import COLONNE, MARKER, carica_font, png_schermo, testo_riga

ASSET = Path(__file__).resolve().with_name("browser")
ESEMPI = {
    "basic": ("BASIC 4.3.0", DISCHI / "b430_fe.img", False),
    "mill": ("MILL_DS01", DISCO_LAVORO, False),
    "mil": ("MILL_DS02", DISCHI / "MILL_DS02.dsk", True),
    "fmt": ("Diagnostico FMT · TI-771", DISCHI / "prove_hfe/FMT_OK.hfe", False),
    "games": ("BGAMES · TI-771", DISCHI / "prove_hfe/BGAMES_1S1D.hfe", True),
    "tempi": ("MILL · prova tempi", DISCHI / "TEMPI_MILL_FD1000.HFE", False),
    "vola": ("VOLA · FD1000", DISCHI / "VOLA_FD1000_TX5.HFE", True),
    "scratch": ("SCRATCH · FD800", DISCHI / "SCRATCH_FD800_SSSD.HFE", True),
}
AVVIABILI = ("basic", "mill", "mil", "fmt", "games", "tempi")
FUNZIONI = {f"F{n}": scan for n, scan in enumerate(SCAN_FUNZIONI, 1)}
SCAN_WEB = {**FUNZIONI, **SCAN_SPECIALI_TI}
SCAN_CARATTERI_WEB = {scan for scan, _ in TASTI.values()} | set(SCAN_NUMERICO_TI)
TastoWeb = str | tuple[int, int]
FILE_STATICI = {
    "/": ("index.html", "text/html"),
    "/console.css": ("console.css", "text/css"),
    "/console.js": ("console.js", "text/javascript"),
}
ESTENSIONI = {".img", ".dsk", ".hfe"}
MAX_IMMAGINE = 8 * 1024 * 1024
MAX_TASTI = 1024
ISTRUZIONI_PER_PASSO = 2_000
# Lascia alla routine di input il tempo di sostituire il prompt precedente.
PAUSA_DOPO_CONFERMA = 50_000
PERIODO_SPIE = 1 / 60
# Frequenza efficace per il conteggio nominale dei cicli, tarata con MILL.TEMPI.
CICLI_AL_SECONDO = 2_800_000
TICK_TX5_AL_SECONDO = 250


class ConsoleWeb:
    def __init__(self, disco: Path | None, appoggio: Path):
        self.s = SessioneDS990(disco=disco, pausa=6_000)
        self.s.m.registra_scritture_cru = False
        self.appoggio = appoggio
        self.nomi = {0: disco.name} if disco is not None else {}
        self.caricati: dict[int, Path] = {}
        self.font = carica_font()
        self.coda: deque[TastoWeb] = deque()
        self.prossimo_tasto = 0
        self.quadro: tuple[bytes, bool, bool] | None = None
        self.fotogramma = 0
        self.png = b""
        self.stato_avvio = ""
        self.ritmo_reale = True
        self.sessione_stampa = uuid4().hex
        self.avvia()

    def avvia(self) -> None:
        self.coda.clear()
        self.prossimo_tasto = 0
        self.rilascio_carta = 0
        self.azzera_spie()
        self.s.m.aggiungi_callback_scrittura_cru(self.osserva_spia)
        self.s.m.imposta_ingresso_cru(BIT_PAPER_ADV, 1)
        self.avvio_pendente = self.s.disco is not None
        self.avvio_tx5 = None
        self.stato_avvio = "Caricamento da DS01…" if self.avvio_pendente else "Inserisci un floppy in DS01"
        self.imposta_ritmo(self.ritmo_reale)

    def imposta_ritmo(self, attivo: bool) -> None:
        self.ritmo_reale = attivo
        self.s.imposta_timer_a_cicli(CICLI_AL_SECONDO // TICK_TX5_AL_SECONDO if attivo else None)
        self.scadenza_ritmo = time.monotonic()
        self.azzera_spie()

    def passo_temporizzato(self) -> float:
        if self.avvio_pendente:
            self.avvio_pendente = False
            self.s.imposta_timer_a_cicli(None)
            self.azzera_spie()
            if self.s.formato_unita(0) == "SSSD":
                self.concludi_avvio(self.s.avvia_771())
            else:
                self.avvio_tx5 = self.s.avvio_menu_a_blocchi(ISTRUZIONI_PER_PASSO, irq_libere=True)
        if self.avvio_tx5 is not None:
            try:
                next(self.avvio_tx5)
                self.campiona_spie()
            except StopIteration as esito:
                self.avvio_tx5 = None
                self.concludi_avvio(esito.value)
            return 0
        if self.s.disco is None:
            return 0.02
        inizio = time.monotonic()
        cpu = self.s.m.cpu
        prima = cpu.cicli
        istruzioni = cpu.istruzioni
        self.passo()
        self.campiona_spie()
        if prima is None:
            return 0 if cpu.istruzioni != istruzioni else 0.002
        dopo = cpu.cicli
        if dopo == prima:
            return 0.002
        # L'orologio assoluto evita di sommare il costo Python e il ritardo
        # dello scheduler. Dopo una pausa si recuperano al massimo 100 ms.
        self.scadenza_ritmo = max(self.scadenza_ritmo, inizio - 0.1) + (dopo - prima) / CICLI_AL_SECONDO
        return max(0.0, self.scadenza_ritmo - time.monotonic())

    def tempo_spie(self) -> int:
        cpu = self.s.m.cpu
        return cpu.istruzioni if cpu.cicli is None else cpu.cicli

    def concludi_avvio(self, ok: bool) -> None:
        self.stato_avvio = "In esecuzione" if ok else "Avvio incompleto"
        self.imposta_ritmo(self.ritmo_reale)

    def azzera_spie(self) -> None:
        self.campione_spie = self.tempo_spie()
        self.prossimo_campione_spie = time.monotonic() + PERIODO_SPIE
        self.uscite_spie = list(self.s.m.spie_tastiera)
        self.ultimo_fronte_spia = [self.campione_spie] * NUM_SPIE_TASTIERA
        self.durata_spia = [0] * NUM_SPIE_TASTIERA
        self.spie = tuple(int(accesa) * 15 for accesa in self.uscite_spie)

    def osserva_spia(self, bit: int, valore: int) -> None:
        indice = bit - BASE_SPIE_TASTIERA
        if not 0 <= indice < NUM_SPIE_TASTIERA or valore == self.uscite_spie[indice]:
            return
        ora = self.tempo_spie()
        if self.uscite_spie[indice]:
            self.durata_spia[indice] += ora - self.ultimo_fronte_spia[indice]
        self.ultimo_fronte_spia[indice] = ora
        self.uscite_spie[indice] = valore

    def campiona_spie(self) -> None:
        istante = time.monotonic()
        if istante < self.prossimo_campione_spie:
            return
        ora = self.tempo_spie()
        intervallo = ora - self.campione_spie
        if not intervallo:
            return
        livelli = []
        for i, accesa in enumerate(self.uscite_spie):
            durata = self.durata_spia[i] + (ora - self.ultimo_fronte_spia[i] if accesa else 0)
            # La radice rende visibile il duty cycle degli impulsi brevi.
            livelli.append(max(1, round(15 * (durata / intervallo) ** .5)) if durata else 0)
            self.durata_spia[i] = 0
            self.ultimo_fronte_spia[i] = ora
        self.spie = tuple(livelli)
        self.campione_spie = ora
        self.prossimo_campione_spie = istante + PERIODO_SPIE

    def unita(self, numero: int):
        return self.s.m.io_processor.bus.lettore_unita(numero)

    def accoda(self, tasti: list[object]) -> None:
        if self.s.disco is None:
            raise ValueError("Inserisci un floppy in DS01")
        if len(self.coda) + len(tasti) > MAX_TASTI:
            raise ValueError("La coda dei tasti è piena")
        sequenza: list[TastoWeb] = []
        for tasto in tasti:
            if isinstance(tasto, str) and (tasto in TASTI or tasto in SCAN_WEB or tasto == "paper-adv"):
                sequenza.append(tasto)
            elif (isinstance(tasto, list) and len(tasto) == 2 and
                  all(type(n) is int for n in tasto) and
                  tasto[0] in SCAN_CARATTERI_WEB and tasto[1] in MODS):
                sequenza.append((tasto[0], tasto[1]))
            else:
                raise ValueError("Tasto non disponibile sulla tastiera TI")
        if "\x1b" in sequenza:
            self.coda.clear()
        self.coda.extend(sequenza)

    def passo(self) -> None:
        s = self.s
        cpu = s.m.cpu
        if self.rilascio_carta and cpu.istruzioni >= self.rilascio_carta:
            s.m.imposta_ingresso_cru(BIT_PAPER_ADV, 1)
            self.rilascio_carta = 0
        if self.coda and cpu.istruzioni >= self.prossimo_tasto:
            tasto = self.coda[0]
            if tasto == "paper-adv":
                self.coda.popleft()
                s.m.imposta_ingresso_cru(BIT_PAPER_ADV, 0)
                self.rilascio_carta = cpu.istruzioni + 60_000
            else:
                self.passo_tasto(tasto)
        s.esegui_fino_a(None, limite=ISTRUZIONI_PER_PASSO)

    def passo_tasto(self, tasto: TastoWeb) -> None:
        s = self.s
        cpu = s.m.cpu
        if isinstance(tasto, tuple):
            scan, variante = tasto
            con_irq = variante == 3
        elif tasto in SCAN_WEB:
            scan, variante = SCAN_WEB[tasto], 1
            con_irq = True
        else:
            scan, variante = TASTI[tasto]
            con_irq = tasto == "\x07"
        video = s.video_bytes()
        if s.modo_771 or tasto == "\x1b":
            pronto = True
        elif con_irq:
            pronto = (cpu.st & 0xF) >= IRQ_TASTIERA
        else:
            pronto = MARKER in video or (
                (scan, variante) == TASTI["!"] and b'TYPE "!" TO RETURN TO THE BASIC SYSTEM' in video
            )
        if pronto:
            self.coda.popleft()
            s.premi_codice(scan, variante, pausa=0)
            pausa = PAUSA_DOPO_CONFERMA if tasto in ("\r", "\t", "enter") else s.pausa
            self.prossimo_tasto = cpu.istruzioni + pausa

    def aggiorna_quadro(self) -> None:
        quadro = (self.s.video_bytes(), self.s.m.video_acceso, self.s.m.cursore_inverso)
        if quadro != self.quadro:
            self.quadro = quadro
            self.fotogramma += 1
            self.png = b""

    def immagine(self) -> bytes:
        self.aggiorna_quadro()
        if not self.png:
            video, acceso, inverso = self.quadro
            self.png = png_schermo(video, self.font, acceso=acceso, cursore_inverso=inverso, verde=True)
        return self.png

    def stato(self) -> dict:
        self.aggiorna_quadro()
        return {
            "fotogramma": self.fotogramma,
            "stato": self.stato_avvio,
            "ritmo_reale": self.ritmo_reale,
            "lunghezza_stampa": self.s.stampante.lunghezza,
            "sessione_stampa": self.sessione_stampa,
            "spie": [2 if livello == 15 else int(livello > 0) for livello in self.spie],
            "spie_intensita": self.spie,
            "testo": "\n".join(testo_riga(self.quadro[0][i:i + COLONNE]).rstrip()
                               for i in range(0, len(self.quadro[0]), COLONNE)) if self.quadro[1] else "",
            "unita": [
                {"nome": self.nomi.get(n), "formato": self.s.formato_unita(n),
                 "scrivibile": bool(unita and unita.scrivibile),
                 "modificata": bool(unita and unita.ha_scritture)}
                for n in range(4)
                for unita in (self.unita(n),)
            ],
            "esempi": [{"id": id, "nome": nome, "avviabile": id in AVVIABILI}
                       for id, (nome, percorso, _) in ESEMPI.items() if percorso.is_file()],
        }

    def destinazione_overlay(self, numero: int) -> Path | None:
        unita = self.unita(numero)
        if unita is None or not unita.ha_scritture:
            return None
        base = DISCHI / "sessioni-browser"
        base.mkdir(exist_ok=True)
        data_ora = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        return base / f"DS{numero + 1:02}-{data_ora}.hfe"

    def attendi_floppy_libero(self, *, attendi_prompt: bool) -> None:
        s = self.s
        if self.avvio_tx5 is not None:
            raise ValueError("Attendi il completamento del caricamento da DS01")

        def pronto() -> bool:
            if s.m.io_processor.scambio_in_corso:
                return False
            if not attendi_prompt or s.modo_771 or self.stato_avvio != "In esecuzione":
                return True
            video = s.video_bytes()
            return MARKER in video or b'TYPE "!" TO RETURN TO THE BASIC SYSTEM' in video

        if not pronto() and not s.esegui_fino_a(pronto, limite=800_000):
            raise ValueError("Attendi il prompt prima di cambiare o esportare il floppy")

    def cambia(self, numero: int, percorso: Path | None, nome: str = "", *,
               scrivibile: bool = False) -> str:
        self.attendi_floppy_libero(attendi_prompt=numero != 0)
        uscita = self.destinazione_overlay(numero)
        if numero == 0:
            self.s.cambia_disco_avvio(percorso, scrivibile=scrivibile, esporta_precedente=uscita)
        else:
            self.s.cambia_supporto(numero, percorso, scrivibile=scrivibile, esporta_precedente=uscita)
        caricato = self.caricati.pop(numero, None)
        if caricato is not None:
            caricato.unlink(missing_ok=True)
        if percorso is None:
            self.nomi.pop(numero, None)
        else:
            self.nomi[numero] = nome
        if numero == 0:
            self.avvia()
        if uscita is not None:
            print(f"Overlay salvato in {uscita}", flush=True)
            return f"Overlay precedente salvato in {uscita}"
        return ""

    def carica(self, numero: int, nome: str, dati: bytes, scrivibile: bool) -> str:
        nome = Path(nome).name
        suffisso = Path(nome).suffix.lower()
        if suffisso not in ESTENSIONI:
            raise ValueError("Scegli un'immagine IMG, DSK o HFE")
        with tempfile.NamedTemporaryFile(dir=self.appoggio, suffix=suffisso, delete=False) as file:
            percorso = Path(file.name)
            file.write(dati)
        try:
            messaggio = self.cambia(numero, percorso, nome, scrivibile=scrivibile)
        except Exception:
            percorso.unlink(missing_ok=True)
            raise
        self.caricati[numero] = percorso
        return messaggio

    def scarica_disco(self, numero: int) -> bytes:
        self.attendi_floppy_libero(attendi_prompt=True)
        with tempfile.TemporaryDirectory(dir=self.appoggio) as cartella:
            percorso = Path(cartella) / "disco.hfe"
            self.s.esporta_unita(numero, percorso)
            return percorso.read_bytes()

    def chiudi(self) -> None:
        if any(self.unita(n) is not None and self.unita(n).ha_scritture for n in range(4)):
            self.attendi_floppy_libero(attendi_prompt=True)
        for numero in range(4):
            percorso = self.destinazione_overlay(numero)
            if percorso is not None:
                self.s.esporta_unita(numero, percorso)
                print(f"Overlay salvato in {percorso}", flush=True)


class Richiesta(BaseHTTPRequestHandler):
    def setup(self) -> None:
        self.request.settimeout(8)
        super().setup()

    def log_message(self, _formato: str, *_args) -> None:
        pass

    def rispondi(self, dati: bytes, mime: str, *, scarica: str = "", stato: int = 200) -> None:
        self.send_response(stato)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(dati)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        if scarica:
            self.send_header("Content-Disposition", f'attachment; filename="{scarica}"')
        self.end_headers()
        self.wfile.write(dati)

    def json(self, oggetto: dict, stato: int = 200) -> None:
        self.rispondi(json.dumps(oggetto).encode(), "application/json", stato=stato)

    def valida_origine(self) -> bool:
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host or (
                self.command == "POST" and self.headers.get("Origin") != f"http://{host}"):
            self.json({"errore": "Apri la console dall'indirizzo locale indicato"}, 403)
            return False
        return True

    def leggi(self, massimo: int) -> bytes:
        quanti = int(self.headers.get("Content-Length", "0"))
        if not 0 < quanti <= massimo:
            raise ValueError("Dimensione della richiesta non valida")
        dati = self.rfile.read(quanti)
        if len(dati) != quanti:
            raise ValueError("Caricamento incompleto")
        return dati

    @staticmethod
    def numero(query: dict) -> int:
        numero = int(query.get("unita", ["0"])[0])
        if numero not in range(4):
            raise ValueError("Scegli un'unità da DS01 a DS04")
        return numero

    def flusso_spie(self) -> None:
        server = self.server
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        precedenti = None
        try:
            while True:
                with server.spie_pronte:
                    aggiornate = server.spie_pronte.wait_for(
                        lambda: server.chiusura or server.console.spie != precedenti, timeout=1,
                    )
                    if server.chiusura:
                        return
                    precedenti = server.console.spie
                evento = f"data: {json.dumps(precedenti)}\n\n" if aggiornate else ":\n\n"
                self.wfile.write(evento.encode("ascii"))
        except OSError:
            pass

    def do_GET(self) -> None:
        if not self.valida_origine():
            return
        url = urlsplit(self.path)
        console = self.server.console
        try:
            if url.path in FILE_STATICI:
                nome, mime = FILE_STATICI[url.path]
                self.rispondi((ASSET / nome).read_bytes(), f"{mime}; charset=utf-8")
            elif url.path == "/stato":
                with self.server.blocco:
                    dati = console.stato()
                self.json(dati)
            elif url.path == "/spie":
                self.flusso_spie()
            elif url.path in ("/video.png", "/schermata.png"):
                nome = "DS990.png" if url.path == "/schermata.png" else ""
                with self.server.blocco:
                    immagine = console.immagine()
                self.rispondi(immagine, "image/png", scarica=nome)
            elif url.path == "/stampa":
                query = parse_qs(url.query)
                da = int(query.get("da", ["0"])[0])
                with self.server.blocco:
                    stampante = console.s.stampante
                    a = int(query.get("a", [stampante.lunghezza])[0])
                    if not 0 <= da <= a <= stampante.lunghezza:
                        raise ValueError("Intervallo di stampa non disponibile")
                    testo = stampante.testo(da=da, a=a)
                self.rispondi(testo.encode("ascii"), "text/plain; charset=us-ascii")
            elif url.path == "/disco":
                numero = self.numero(parse_qs(url.query))
                with self.server.blocco:
                    disco = console.scarica_disco(numero)
                self.rispondi(disco, "application/octet-stream",
                              scarica=f"DS{numero + 1:02}.hfe")
            else:
                self.json({"errore": "Risorsa assente"}, 404)
        except (ValueError, OSError) as exc:
            self.json({"errore": str(exc)}, 400)

    def do_POST(self) -> None:
        if not self.valida_origine():
            return
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        try:
            if url.path not in ("/tasti", "/riavvia", "/monta", "/esempio", "/espelli", "/ritmo"):
                self.json({"errore": "Risorsa assente"}, 404)
                return
            corpo = self.leggi(MAX_IMMAGINE) if url.path == "/monta" else None
            tasti = json.loads(self.leggi(8192)) if url.path == "/tasti" else None
            with self.server.blocco:
                if self.server.chiusura:
                    raise ValueError("Chiusura della sessione in corso")
                messaggio = self.azione(url.path, query, corpo, tasti)
                self.server.spie_pronte.notify_all()
        except (ValueError, OSError, RuntimeError) as exc:
            self.json({"errore": str(exc)}, 400)
            return
        self.json({"messaggio": messaggio})

    def azione(self, azione: str, query: dict, corpo: bytes | None, tasti) -> str:
        console = self.server.console
        if azione == "/tasti":
            if not isinstance(tasti, list):
                raise ValueError("Sequenza dei tasti non valida")
            console.accoda(tasti)
            return ""
        if azione == "/riavvia":
            console.s.riaccendi()
            console.avvia()
            return ""
        if azione == "/ritmo":
            attivo = query.get("attivo", [""])[0]
            if attivo not in ("0", "1"):
                raise ValueError("Impostazione del ritmo non valida")
            if console.avvio_tx5 is None:
                console.imposta_ritmo(attivo == "1")
            else:
                console.ritmo_reale = attivo == "1"
            return ""
        numero = self.numero(query)
        if azione == "/monta":
            nome = query.get("nome", [""])[0]
            scrivibile = query.get("scrittura", ["0"])[0] == "1"
            return console.carica(numero, nome, corpo, scrivibile)
        if azione == "/esempio":
            id = query.get("id", [""])[0]
            if id not in ESEMPI or (numero == 0 and id not in AVVIABILI):
                raise ValueError("Esempio non disponibile per l'unità selezionata")
            _, percorso, scrivibile = ESEMPI[id]
            return console.cambia(numero, percorso, percorso.name, scrivibile=scrivibile)
        return console.cambia(numero, None)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--porta", type=int, default=9901, help="porta HTTP sul Mac, 0 per sceglierla automaticamente")
    parser.add_argument("--disco", type=Path, help="monta un floppy su DS01 all'apertura")
    parser.add_argument("--apri", action="store_true", help="apri la console nel browser predefinito")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ds990-browser-") as appoggio:
        with ThreadingHTTPServer(("127.0.0.1", args.porta), Richiesta) as server:
            server.daemon_threads = False
            server.blocco = Lock()
            server.spie_pronte = Condition(server.blocco)
            server.chiusura = False
            print("Avvio del DS990/1…", flush=True)
            try:
                console = ConsoleWeb(args.disco, Path(appoggio))
            except FileNotFoundError as exc:
                parser.exit(2, f"File di avvio mancante: {exc.filename}\n")
            server.console = console
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"Console DS990/1 · {url}\nCtrl+C chiude la sessione", flush=True)
            Thread(target=server.serve_forever, daemon=True).start()
            if args.apri:
                webbrowser.open(url)
            while True:
                try:
                    while True:
                        with server.blocco:
                            spie_prima = console.spie
                            pausa = console.passo_temporizzato()
                            if console.spie != spie_prima:
                                server.spie_pronte.notify_all()
                        time.sleep(pausa)
                except KeyboardInterrupt:
                    try:
                        with server.blocco:
                            console.chiudi()
                            server.chiusura = True
                            server.spie_pronte.notify_all()
                    except (OSError, ValueError) as exc:
                        print(f"Sessione ancora aperta. Errore nel salvataggio: {exc}", file=sys.stderr)
                        continue
                    server.shutdown()
                    break


if __name__ == "__main__":
    main()
