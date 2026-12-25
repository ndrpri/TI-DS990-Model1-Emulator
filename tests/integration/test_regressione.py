#!/usr/bin/env python3
"""Test di regressione end-to-end sul percorso di avvio TX5 -> BASIC.

Esegue il firmware originale e l'immagine disco di lavoro `MILL_DS01.dsk`
attraverso `emulatore/sessione.py`:

    boot -> menu TX5 -> D+CR -> TIB/DEVMODE -> prompt data/ora
    -> pronto BASIC -> PRINT 6*7 -> 42
    -> 10 PRINT 123 / RUN / LIST (nessun ERROR #14, consumo 1001/tasto)

Verifica schermata, stato dei registri principali e SHA-256 degli snapshot
RAM, che sono deterministici a parita' dei parametri della sessione.
Richiede `dischi/MILL_DS01.dsk` e i dump ROM locali.
"""

from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from struct import pack_into, unpack_from

PROGETTO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROGETTO))
sys.path.insert(0, str(PROGETTO / "emulatore"))

from lettore_a3 import LettoreA3  # noqa: E402
from controller_a3 import ControllerA3  # noqa: E402
from fdc import ControllerTask  # noqa: E402
from immagine_hfe import RIBALTA_BIT, crea_hfe, leggi_hfe  # noqa: E402
from percorsi import DISCHI  # noqa: E402
from sessione import SessioneDS990  # noqa: E402
from tastiera import SCAN_FUNZIONI, SCAN_NUMERICO_TI, TASTI  # noqa: E402
from prove.traccia_a3 import sessione_sperimentale  # noqa: E402
from tools.estrai_ti990 import Disco  # noqa: E402

SHA_PROMPT = "99f9b6938124302359301515a0d8666b6466b5aab0cfd38139449d6fe5b8168a"
SHA_BASIC = "7281b543576ede9a6de849c94a9045bfdc15096b26489bc5485d81d929903611"
SHA_COMANDO = "880a9fa3f95cc4797182c5fabc443ee6514e449fdabedbd31cb960db394b7dd2"
SHA_LIST = "d41f0ebb70585a928b095539f7357e02d66287a4b25790fd35b10120ee0d8994"


def _premi_misurando(s: SessioneDS990, testo: str):
    """Digita `testo` registrando le istruzioni impiegate da ogni tasto."""
    conteggi = []
    for ch in testo:
        k, var = TASTI[ch]
        s.attendi(s.pausa)
        t0 = s.m.cpu.istruzioni
        s.inietta(k, var)
        ok = s.esegui_fino_a(
            lambda: s.m.ram[0x082E] == 0 and s.m.cpu.istruzioni - t0 > 1000,
            limite=400_000)
        if not ok:
            raise AssertionError(f"tasto non consumato: {ch!r}")
        conteggi.append(s.m.cpu.istruzioni - t0)
    return conteggi


class TestProvaDSDD(unittest.TestCase):
    def test_hfe_interleave_e_crc_originali(self):
        dati = bytes(range(251)) * ((77 * 2 * 26 * 288) // 251 + 1)
        dati = dati[:77 * 2 * 26 * 288]
        ordine = tuple(reversed(range(26)))
        hfe = bytearray(crea_hfe(dati, {0: ordine}))
        blocco, _ = unpack_from("<HH", hfe, 512)

        # Due CRC dati e un CRC ID del lato 0. I bit modificati
        # appartengono ai dati MFM e lasciano intatte le marche.
        for word in (419, 491, 1203):
            blocchetto, posizione = divmod(word * 2, 256)
            hfe[(blocco + blocchetto) * 512 + posizione] ^= 0x02

        lettore = LettoreA3(hfe)
        self.assertEqual(lettore.immagine, dati)
        self.assertEqual(lettore.ordine_settori(0), ordine)
        protetto = bytearray(hfe)
        protetto[20] = 0
        with self.assertRaises(ValueError):
            LettoreA3(protetto, scrivibile=True)

        io = sessione_sperimentale().m.io_processor
        io.bus.lettore = lettore
        inizializza = [0x12, 0, 0x0E00, 0, 0xA0, 6, 0, 0, 0x100]
        self.assertEqual(io.scambia(inizializza), inizializza)
        leggi = [0x12, 0, 0x0A00, 0, 0xA0, 288, 0, 0, 0x0100]
        for settore, esito in ((25, 8), (24, 9), (22, 0)):
            with self.subTest(settore=settore):
                leggi[-1] = 0x100 + settore
                self.assertEqual(io.scambia(leggi, limite=600_000)[1], esito)

        lettore = LettoreA3(hfe, scrivibile=True)
        io.bus.lettore = lettore
        self.assertEqual(io.scambia(inizializza), inizializza)
        scrivi = [0x16, 0, 0x0C00, 0, 0xA0, 0, 4, 0, 0x0119, 0x1234, 0xABCD]
        self.assertEqual(io.scambia(scrivi)[1], 0)
        leggi[-1] = 0x0119
        risposta = io.scambia(leggi)
        self.assertEqual(risposta[1], 0)
        self.assertEqual(risposta[9:], [0x1234, 0xABCD] + [0] * 142)

        riscritta = lettore.esporta_hfe()
        self.assertTrue(lettore.errori_crc_residui)
        riletta = LettoreA3(riscritta)
        self.assertEqual(riletta.immagine, lettore.esporta())
        self.assertEqual(riletta.ordine_settori(0), ordine)
        self.assertEqual(riletta.esporta_hfe(), riscritta)
        # I record CRC alterati dei due settori vicini restano identici.
        for word in (491, 1203):
            blocchetto, posizione = divmod(word * 2, 256)
            offset = (blocco + blocchetto) * 512 + posizione
            self.assertEqual(riscritta[offset:offset + 4], hfe[offset:offset + 4])
        self.assertEqual(riscritta[:blocco * 512], hfe[:blocco * 512])
        io.bus.lettore = riletta
        self.assertEqual(io.scambia(inizializza), inizializza)
        for settore, esito in ((23, 8), (25, 0), (24, 9)):
            leggi[-1] = 0x100 + settore
            self.assertEqual(io.scambia(leggi, limite=600_000)[1], esito)

        io.bus.lettore = lettore
        self.assertEqual(io.scambia(inizializza), inizializza)
        formatta = [0x15, 0, 0x1200, 0, 0, 288, 3, 0, 0x0100, 0x4C20, 0x4C4C]
        self.assertEqual(io.scambia(formatta, limite=600_000)[1], 0)
        self.assertFalse(lettore.errori_crc_residui)
        riletta = LettoreA3(lettore.esporta_hfe())
        self.assertEqual(riletta.ordine_settori(0)[:5], (0, 9, 18, 1, 10))
        io.bus.lettore = riletta
        self.assertEqual(io.scambia(inizializza), inizializza)
        for settore in (25, 24, 23):
            leggi[-1] = 0x100 + settore
            self.assertEqual(io.scambia(leggi, limite=600_000)[1], 0)

    def test_scrittura_hfe_attraverso_indice(self):
        hfe = bytearray(crea_hfe())
        blocco, lunghezza = unpack_from("<HH", hfe, 512)
        n = lunghezza // 2
        flusso = b"".join(hfe[blocco * 512 + i * 2:blocco * 512 + i * 2 + min(256, n - i)]
                          for i in range(0, n, 256)).translate(RIBALTA_BIT)
        # L'indice cade nel payload del settore 0 a una posizione
        # non allineata al byte. Marca e CRC restano ai lati del giro.
        n_bit = n * 8
        scarto = 200 * 16 + 3
        intero = int.from_bytes(flusso, "big")
        rotato = ((intero << scarto) & ((1 << n_bit) - 1)) | (intero >> (n_bit - scarto))
        flusso = rotato.to_bytes(n, "big").translate(RIBALTA_BIT)
        for i in range(0, n, 256):
            parte = flusso[i:i + 256]
            inizio = blocco * 512 + i * 2
            hfe[inizio:inizio + len(parte)] = parte
        lettore = LettoreA3(hfe, scrivibile=True)
        self.assertEqual(lettore.ordine_settori(0)[-1], 0)

        io = sessione_sperimentale().m.io_processor
        io.bus.lettore = lettore
        inizializza = [0x12, 0, 0x0E00, 0, 0xA0, 6, 0, 0, 0x100]
        self.assertEqual(io.scambia(inizializza), inizializza)
        scrivi = [0x132, 0, 0x0C00, 0, 0xA0, 0, 288, 0, 0x0100] + [0xF123] * 144
        self.assertEqual(io.scambia(scrivi)[1], 0)
        riletta = LettoreA3(lettore.esporta_hfe())
        self.assertEqual(riletta.ordine_settori(0), lettore.ordine_settori(0))
        self.assertEqual(riletta.immagine, lettore.esporta())
        io.bus.lettore = riletta
        self.assertEqual(io.scambia(inizializza), inizializza)
        leggi = [0x12, 0, 0x0A00, 0, 0xA0, 288, 0, 0, 0x0100]
        risposta = io.scambia(leggi)
        self.assertEqual(risposta[1], 0)
        self.assertEqual(risposta[9:], [0xF123] * 144)

    def test_formattazione_scrittura_e_protezione_a3(self):
        io = sessione_sperimentale().m.io_processor
        dati_base = b"\x7A" * (77 * 2 * 26 * 288)
        disco = LettoreA3(dati_base, scrivibile=True)
        io.bus.monta_unita(1, disco)

        for numero in (0, 1):
            inizializza = [0x12, 0, 0x0E00 + numero, 0, 0xA0, 6, 0, 0, 0x100]
            self.assertEqual(io.scambia(inizializza), inizializza)
        scrivi = [0x16, 0, 0x0C00, 0, 0xA0, 0, 4, 0x0801, 0x0105, 0x1234, 0xABCD]
        self.assertEqual(io.scambia(scrivi)[1], 6)

        formatta = [0x15, 0, 0x1201, 0, 0, 288, 3, 0x0801, 0x0100, 0x4C20, 0x4C4C]
        self.assertEqual(io.scambia(formatta, limite=600_000)[1], 0)
        traccia = 3
        self.assertEqual(disco.ordine_settori(traccia)[:5], (0, 9, 18, 1, 10))
        formato = disco.settore(traccia * 26 + 4)
        self.assertEqual(disco.settore(2 * 26 + 4), b"\x7A" * 288)
        self.assertNotEqual(formato, b"\x7A" * 288)

        scrivi[2] = 0x0C01
        self.assertEqual(io.scambia(scrivi)[1], 0)
        leggi = [0x12, 0, 0x0A01, 0, 0xA0, 288, 0, 0x0801, 0x0105]
        risposta = io.scambia(leggi)
        self.assertEqual(risposta[1], 0)
        self.assertEqual(risposta[9:], [0x1234, 0xABCD] + [0] * 142)
        adu = traccia * 26 + 5
        self.assertEqual(disco.esporta()[adu * 288:(adu + 1) * 288],
                         bytes.fromhex("1234ABCD") + bytes(284))
        self.assertEqual(disco.immagine, dati_base)
        self.assertEqual(disco.settore(adu + 1), formato)

    def test_lettura_dsdd_oltre_lato_e_cilindro(self):
        s = sessione_sperimentale()
        io = s.m.io_processor
        disco = bytearray(77 * 2 * 26 * 288)
        # Ultimo settore C0/L0, tutta C0/L1 e primo settore C1/L0.
        for adu in range(25, 53):
            inizio = adu * 288
            disco[inizio:inizio + 288] = bytes([adu]) * 288
        io.bus.lettore = LettoreA3(disco)

        for lato, fine in ((0, (0, 1)), (1, (1, 0))):
            with self.subTest(lato=lato):
                frame = [0x12, 0, 0x0A00, 0, 0x00A0, 576, 0, lato << 11, 0x0119]
                risposta = io.scambia(frame)
                self.assertEqual(risposta[:9],
                                 [0x0252, 0, 0x0A00, 0, 0x00A0, 576, 576, lato << 11, 0x0119])
                adu = 25 + lato * 26
                dati = [adu * 0x0101] * 144 + [(adu + 1) * 0x0101] * 144
                self.assertEqual(risposta[9:], dati)
                self.assertEqual((io.bus.lettore.cilindro, io.bus.lettore.lato), fine)

        parziale = [0x12, 0, 0x0A00, 0, 0x00A0, 289, 0, 0, 0x0119]
        for parola in parziale:
            for bit in range(16):
                s.m.cru_out(0x50 + bit, (parola >> bit) & 1)
        risposta = s.ctrl.in_words
        self.assertEqual(risposta[:9], [0x0133, 0, 0x0A00, 0, 0x00A0, 289, 289, 0, 0x0119])
        self.assertEqual(risposta[9:], [0x1919] * 144 + [0x1A1A])
        self.assertEqual(s.ctrl.letture_verificate, 1)

        fine_disco = [0x12, 0, 0x0A00, 0, 0x00A0, 576, 0, 0x084C, 0x0119]
        risposta = io.scambia(fine_disco, limite=1_000_000)
        self.assertEqual(risposta, [0x12, 0x000D, 0x0A00, 0x4000, 0x00A0, 576, 288, 0x084C, 0x0119])
        self.assertEqual((io.bus.lettore.cilindro, io.bus.lettore.lato), (76, 1))

        ultimo_settore = fine_disco[:]
        ultimo_settore[5] = 288
        risposta = io.scambia(ultimo_settore)
        self.assertEqual(risposta[:9], [0x0132, 0, 0x0A00, 0, 0x00A0, 288, 288, 0x084C, 0x0119])
        self.assertEqual(len(risposta[9:]), 144)

    def test_unita_a3_e_posizionamento_indipendenti(self):
        io = sessione_sperimentale().m.io_processor
        geometrie = {0: (2, 288), 1: (1, 128), 3: (2, 288)}
        campioni = [(0, 1, 1, 0xA1), (1, 3, 0, 0xB3),
                    (3, 2, 1, 0xC2), (0, 1, 0, 0xA0)]
        for numero, (lati, dimensione) in geometrie.items():
            disco = bytearray(77 * 26 * lati * dimensione)
            for unita, cilindro, lato, byte in campioni:
                if unita == numero:
                    inizio = (cilindro * lati + lato) * 26 * dimensione
                    disco[inizio:inizio + dimensione] = bytes([byte]) * dimensione
            io.bus.monta_unita(numero, LettoreA3(disco))

        assente = [0x12, 0, 0x0A02, 0, 0xA0, 288, 0, 0, 0x0100]
        self.assertEqual(io.scambia(assente), [0x12, 5, 0x0A02, 0x4000, *assente[4:]])
        for unita, cilindro, lato, byte in campioni:
            with self.subTest(unita=unita, lato=lato):
                lati, dimensione = geometrie[unita]
                frame = [0x12, 0, 0x0A00 | unita, 0, 0xA0, dimensione, 0,
                         cilindro | (lato << 11), 0x0100 + int(lati == 1)]
                risposta = io.scambia(frame)
                self.assertEqual(risposta[1], 0)
                self.assertEqual(risposta[9:], [byte * 0x0101] * (dimensione // 2))
                self.assertIs(io.bus.lettore_selezionato, io.bus.lettore_unita(unita))

        self.assertEqual([io.bus.lettore_unita(u).cilindro for u in (0, 1, 3)], [1, 3, 2])
        ricalibra = [0x12, 0, 0x0E01, 0, 0xA0, 6, 0, 0, 0x0101]
        self.assertEqual(io.scambia(ricalibra), ricalibra)
        self.assertEqual([io.bus.lettore_unita(u).cilindro for u in (0, 1, 3)], [1, 0, 2])
        io.bus.monta_unita(2, LettoreA3(bytes([0xD2]) * (77 * 2 * 26 * 288)))
        presente = io.scambia(assente)
        self.assertEqual(presente[1], 0)
        self.assertEqual(presente[9:], [0xD2D2] * 144)

    def test_errori_id_e_dati(self):
        class LettoreConCrcDatiErrato(LettoreA3):
            def _prossimo_campo(self):
                super()._prossimo_campo()
                if self._parole[0] == 0x550B:
                    self._parole[-2] ^= 1

        boot = [0x12, 0, 0x0E00, 0, 0xA0, 0x06C0, 0, 0, 0x0100]
        frame = [0x12, 0, 0x0A00, 0, 0xA0, 0x0120, 0, 0, 0x0100]
        for forza_dsdd, in3, lettore, stato in (
            (False, 0, LettoreA3, 9),
            (True, 1, LettoreA3, 9),
            (True, 0, LettoreConCrcDatiErrato, 8),
        ):
            with self.subTest(forza_dsdd=forza_dsdd, in3=in3, lettore=lettore.__name__):
                s = sessione_sperimentale()
                io = s.m.io_processor
                if not forza_dsdd:
                    io.cpu.trace = None
                io.bus.ingressi_cru[3] = in3
                io.bus.lettore = lettore(s.disk_data)
                self.assertEqual(io.scambia(boot), boot)
                self.assertEqual(io.scambia(frame), [0x12, stato, 0x0A00, 0x4000, *frame[4:]])

    def test_letture_a3_fino_al_prompt(self):
        for cru in (False, True):
            with self.subTest(cru=cru):
                s = sessione_sperimentale(cru=cru)
                self.assertTrue(s.avvia_fino_al_prompt())
                self.assertEqual(s.ctrl.letture_verificate, 259)
                esiti = {
                    (0x0A00, 0): 259, (0x0A01, 5): 7,
                    (0x0E00, 0): 2, (0x0E01, 5): 1,
                }
                if cru:
                    esiti.update({(0x2800, 0): 1, (0x2801, 0): 1})
                self.assertEqual(s.ctrl.esiti, esiti)
                self.assertEqual(s.ctrl.xfers, 271)
                self.assertEqual([(h[1], extra) for h, extra, _ in s.ctrl.task_requests],
                                 [(0x2800, [0x003C]), (0x2801, [0x003C])])
                self.assertEqual(s.m.io_processor.bus.read_word(0xF85E), 0x003C)
                self.assertEqual(hashlib.sha256(s.m.ram).hexdigest(),
                                 "4f558890995a873e2f2eba0454d506f580dea67963b3bc5b04116cb1bbe99ffc")
                if cru:
                    hdr, _, _ = s.ctrl.task_requests[0]
                    self.assertEqual(s.ctrl.risposte_scartate, [[0x12, *hdr]])


class TestProvaSSSD(unittest.TestCase):
    def test_avvio_771_e_caricamento_fmt(self):
        percorso = DISCHI / "prove_hfe/FMT_OK.hfe"
        if not percorso.is_file():
            self.skipTest("Copia di lavoro FMT_OK.hfe assente")
        s = SessioneDS990()
        sistema_tx5 = s.disco
        self.assertEqual(s.formato_unita(0), "DSDD")
        s.cambia_disco_avvio(percorso)
        self.assertEqual(s.formato_unita(0), "SSSD")
        self.assertTrue(s.avvia_da_disco(), s.schermata())
        self.assertTrue(any("771   SYSTEM READY" in r for r in s.schermata()))
        self.assertTrue(s.premi_codice(SCAN_FUNZIONI[8], 1))
        s.attendi(160_000)
        self.assertTrue(any("OP:" in r for r in s.schermata()))
        self.assertTrue(s.premi_codice(SCAN_FUNZIONI[0], 1))
        s.attendi(160_000)
        self.assertTrue(any("START PROGRAM" in r for r in s.schermata()))
        self.assertTrue(s.premi("FMT\t"))
        s.attendi(160_000)
        self.assertTrue(s.premi("\t"))
        self.assertTrue(s.esegui_fino_a(lambda: b"FIELD MAINTENANCE TEST" in s.video_bytes()),
                        s.schermata())
        self.assertTrue(any("771 FIELD MAINTENANCE TEST" in r for r in s.schermata()))

        self.assertTrue(s.premi("3\t"), s.schermata())
        self.assertTrue(s.esegui_fino_a(lambda: b"KEY ROLLOVER" in s.video_bytes()), s.schermata())
        self.assertTrue(s.premi("4\t"), s.schermata())
        self.assertTrue(s.esegui_fino_a(lambda: (s.m.cpu.st & 0xF) == 0
                                               and b"LED LIGHTS" in s.video_bytes()), s.schermata())
        # FMT legge la scansione dalla CRU con gli interrupt disabilitati.
        sequenza = [(SCAN_FUNZIONI[2], 1 << led) for led in range(8)]
        sequenza.extend([(SCAN_FUNZIONI[3], 0xFF), (SCAN_FUNZIONI[3], 0)])
        for scan, maschera in sequenza:
            prima = len(s.m.cru_scritture)
            self.assertTrue(s.premi_codice(scan, 1), s.schermata())
            scritture = dict(s.m.cru_scritture[prima:])
            attese = {0x98 + led: (maschera >> led) & 1 for led in range(8)}
            self.assertEqual({bit: scritture.get(bit) for bit in attese}, attese)
            self.assertEqual(s.m.spie_tastiera, tuple(bool(v) for v in attese.values()))
        self.assertTrue(s.premi_codice(SCAN_FUNZIONI[1], 1), s.schermata())
        self.assertTrue(s.esegui_fino_a(lambda: b"KEY ROLLOVER" in s.video_bytes()), s.schermata())

        s.cambia_disco_avvio(sistema_tx5)
        self.assertEqual(s.formato_unita(0), "DSDD")
        self.assertTrue(s.avvia_da_disco(), s.schermata())
        self.assertIn(b"ENTER SELECTED CHARACTER", s.video_bytes())

    def test_load_error_su_disco_fm(self):
        with tempfile.TemporaryDirectory() as cartella:
            disco = Path(cartella) / "fd800.img"
            disco.write_bytes(bytes(77 * 26 * 128))
            s = SessioneDS990(disco=disco)
            for avvia in (s.avvia_configurato, s.avvia_al_menu):
                s.riaccendi()
                self.assertFalse(avvia())
                self.assertEqual(s.ctrl.esiti[0x0A00, 9], 1)
                self.assertIn(b"LOAD ERROR 22", s.video_bytes())

    def test_scrittura_fm_e_formattazione_hfe(self):
        s = sessione_sperimentale()
        io = s.m.io_processor
        dati = bytes(range(128)) * (77 * 26)
        with tempfile.TemporaryDirectory() as cartella:
            origine = Path(cartella) / "origine.img"
            origine.write_bytes(dati)
            s.monta_unita(1, origine, scrivibile=True)
            inizializza = [0x12, 0, 0x0E01, 0, 0xA0, 6, 0, 0, 0x0101]
            self.assertEqual(io.scambia(inizializza), inizializza)
            scrittura = [0x94, 0, 0x0C01, 0, 0xA0, 0, 130, 0, 0x011A]
            scrittura += [0xABCD] * 64 + [0x1234]
            self.assertEqual(io.scambia(scrittura)[1], 0)
            leggi = [0x12, 0, 0x0A01, 0, 0xA0, 256, 0, 0, 0x011A]
            self.assertEqual(io.scambia(leggi)[9:], [0xABCD] * 64 + [0x1234] + [0] * 63)

            controllo = [0x16, 0, 0x1001, 0, 0xA0, 0, 4, 1, 0x0101, 0x4431, 0x5555]
            self.assertEqual(io.scambia(controllo)[1], 0)
            img = Path(cartella) / "overlay.img"
            with self.assertRaisesRegex(ValueError, "marche FM F8"):
                s.esporta_unita(1, img)
            hfe = Path(cartella) / "overlay.hfe"
            s.esporta_unita(1, hfe)
            campione = leggi_hfe(hfe.read_bytes())
            self.assertEqual(campione.marche_dati, {26: 0xF8})
            self.assertEqual(campione.dati[:25 * 128], dati[:25 * 128])
            self.assertEqual(campione.dati[27 * 128:], dati[27 * 128:])
            self.assertFalse(campione.crc_dati_errati)
            self.assertFalse(campione.crc_id_errati)

            s.monta_unita(1, hfe, scrivibile=True)
            self.assertEqual(io.scambia(inizializza), inizializza)
            leggi[5:] = [128, 0, 1, 0x0101]
            self.assertEqual(io.scambia(leggi)[1], 0x0A)
            leggi[2] = 0x1101
            risposta = io.scambia(leggi)
            self.assertEqual(risposta[1], 0)
            self.assertEqual(risposta[9:], [0x4431, 0x5555] + [0] * 62)

            formatta = [0x15, 0, 0x1201, 0, 0, 128, 3, 1, 0x0101, 0x4C20, 0x4C4C]
            self.assertEqual(io.scambia(formatta, limite=600_000)[1], 0)
            uscita = Path(cartella) / "formattato.hfe"
            s.esporta_unita(1, uscita)
            formattato = leggi_hfe(uscita.read_bytes())
            self.assertEqual(formattato.ordini[1][:5], (0, 9, 18, 1, 10))
            self.assertEqual(formattato.dati[26 * 128:52 * 128], b"\xE5" * (26 * 128))
            self.assertEqual(formattato.dati[:26 * 128], campione.dati[:26 * 128])
            self.assertEqual(formattato.dati[52 * 128:], campione.dati[52 * 128:])
            self.assertFalse(formattato.marche_dati or formattato.crc_id_errati or formattato.crc_dati_errati)
            self.assertEqual(origine.read_bytes(), dati)


class TestBitmapTX5(unittest.TestCase):
    def test_bitmap_fino_al_secondo_record(self):
        dati = bytearray(4004 * 288)
        pack_into(">HBB", dati, 8, 4004, 2, 2)
        pack_into(">H", dati, 2 * 288, 3)
        dati[2 * 288 + 255] = 0x01  # ADU 2031, ultima posizione del primo record.
        dati[2 * 288 + 256] = 0xFF  # Padding del settore fuori dal record.
        dati[3 * 288] = 0xFF  # Testata del secondo record, esterna alla bitmap.
        dati[3 * 288 + 2] = 0x80  # ADU 2032.
        dati[3 * 288 + 248] = 0x10  # ADU 4003.

        with tempfile.TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "volume.img"
            percorso.write_bytes(dati)
            disco = Disco(percorso)
            self.assertEqual(disco.hdr, 3)
            self.assertEqual([adu for adu in range(disco.tna) if disco.bit_allocato(adu)],
                             [2031, 2032, 4003])


class TestPercorsoBASIC(unittest.TestCase):
    def test_stampa_lp01_da_basic(self):
        s = SessioneDS990()
        self.assertTrue(s.avvia_fino_al_basic())
        for comando in ('10 OPEN #1:"LP01"', '20 PRINT #1:"LINEA 1"',
                        '30 PRINT #1:"LINEA 2"', '40 CLOSE #1', '50 PRINT 42', 'RUN'):
            self.assertTrue(s.premi(comando + "\r"), comando)
            s.attendi(125_000)
        s.attendi(250_000)
        self.assertIn(" 42", s.schermata())
        self.assertEqual(s.stampante.testo(), "LINEA 1\nLINEA 2\n")
        self.assertFalse(s.stampante.irq_pendente)

        s.riaccendi()
        self.assertEqual(s.stampante.testo(), "LINEA 1\nLINEA 2\n")

    def test_tasti_ti_decodificati_da_tx5(self):
        s = SessioneDS990()
        self.assertTrue(s.avvia_al_menu(irq_libere=True), s.schermata())
        attesi = (0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9B, 0x9C)
        casi = [(f"F{n}", scan, 1, atteso)
                for n, (scan, atteso) in enumerate(zip(SCAN_FUNZIONI, attesi, strict=True), 1)]
        casi.extend((f"{chr(atteso)} numerico", scan, 1, atteso)
                    for scan, atteso in zip(SCAN_NUMERICO_TI, b"0123456789.", strict=True))
        casi.extend([
            ("a", *TASTI["a"], ord("a")),
            ("Upper Case Lock+A", 0x4A, 0, ord("A")),
            ("Shift+A", *TASTI["A"], ord("A")),
            ("Control+G", *TASTI["\x07"], 0x07),
        ])
        for tasto, scan, variante, atteso in casi:
            with self.subTest(tasto=tasto):
                s.inietta(scan, variante)
                # Prima che il gestore TX5 interpreti il codice secondo il contesto.
                self.assertTrue(s.esegui_fino_a(lambda: s.m.cpu.pc == 0x276C, limite=5000))
                self.assertEqual(s.m.cpu.r(10) >> 8, atteso)
                self.assertTrue(s.attendi_consumo())

    def test_cambio_supporto_con_scritture_e_posizione(self):
        s = sessione_sperimentale()
        io = s.m.io_processor
        with tempfile.TemporaryDirectory() as cartella:
            primo = Path(cartella) / "primo.img"
            secondo = Path(cartella) / "secondo.img"
            uscita = Path(cartella) / "primo-scritto.img"
            dati = bytes(77 * 2 * 26 * 288)
            primo.write_bytes(dati)
            secondo.write_bytes(b"\x9A" * len(dati))
            s.monta_unita(1, primo, scrivibile=True)
            vecchio = io.bus.lettore_unita(1)
            inizializza = [0x12, 0, 0x0E01, 0, 0xA0, 6, 0, 0, 0x100]
            self.assertEqual(io.scambia(inizializza), inizializza)
            scrivi = [0x132, 0, 0x0C01, 0, 0xA0, 0, 288, 0x0802, 0x0108] + [0xABCD] * 144
            self.assertEqual(io.scambia(scrivi)[1], 0)
            self.assertEqual((vecchio.cilindro, vecchio.lato), (2, 1))

            with self.assertRaises(ValueError):
                s.cambia_supporto(1, secondo)
            with self.assertRaises(FileNotFoundError):
                s.cambia_supporto(1, secondo.with_name("assente.img"), esporta_precedente=uscita)
            self.assertFalse(uscita.exists())
            with self.assertRaises(FileExistsError):
                s.cambia_supporto(1, secondo, esporta_precedente=primo)
            self.assertIs(io.bus.lettore_unita(1), vecchio)
            self.assertEqual(s.percorso_unita(1), primo)

            s.cambia_supporto(1, secondo, esporta_precedente=uscita)
            nuovo = io.bus.lettore_unita(1)
            self.assertEqual((nuovo.cilindro, nuovo.lato), (2, 1))
            self.assertEqual(s.percorso_unita(1), secondo)
            adu = 5 * 26 + 8
            self.assertEqual(uscita.read_bytes()[adu * 288:(adu + 1) * 288], b"\xAB\xCD" * 144)
            self.assertEqual(primo.read_bytes(), dati)

            leggi = [0x12, 0, 0x0A01, 0, 0xA0, 288, 0, 0x0802, 0x0108]
            self.assertEqual(io.scambia(leggi)[9:], [0x9A9A] * 144)
            s.cambia_supporto(1, None)
            self.assertIsNone(s.percorso_unita(1))
            self.assertEqual(io.scambia(leggi)[1], 5)
            s.cambia_supporto(1, secondo)
            reinserito = io.bus.lettore_unita(1)
            self.assertEqual((reinserito.cilindro, reinserito.lato), (2, 1))
            self.assertEqual(io.scambia(leggi)[9:], [0x9A9A] * 144)

    def test_riaccensione_conserva_overlay(self):
        s = sessione_sperimentale()
        with tempfile.TemporaryDirectory() as cartella:
            disco = Path(cartella) / "vuoto.IMG"
            dati = bytes(77 * 2 * 26 * 288)
            disco.write_bytes(dati)
            s.monta_unita(1, disco, scrivibile=True)
            macchina = s.m
            io = macchina.io_processor
            inizializza = [0x12, 0, 0x0E01, 0, 0xA0, 6, 0, 0, 0x100]
            self.assertEqual(io.scambia(inizializza), inizializza)
            scrivi = [0x132, 0, 0x0C01, 0, 0xA0, 0, 288, 0x0802, 0x0108] + [0xABCD] * 144
            self.assertEqual(io.scambia(scrivi)[1], 0)
            macchina.ram[0xA000] = 0x3C

            s.riaccendi()
            self.assertIsNot(s.m, macchina)
            self.assertEqual(s.m.ram[0xA000], 0)
            self.assertEqual(s.m.rom, macchina.rom)
            self.assertTrue(s.avvia_al_menu(irq_libere=True), s.schermata())
            lettore = s.m.io_processor.bus.lettore_unita(1)
            adu = 5 * 26 + 8
            self.assertEqual(lettore.settore(adu), b"\xAB\xCD" * 144)
            self.assertEqual(disco.read_bytes(), dati)

    def test_comunicazioni_rientra_al_menu(self):
        s = SessioneDS990()
        self.assertTrue(s.avvia_al_menu(), s.schermata())
        self.assertTrue(s.seleziona_menu("C\r"), s.schermata())
        self.assertTrue(s.esegui_fino_a(lambda: b'TYPE "!" TO RETURN' in s.video_bytes()),
                        s.schermata())
        self.assertTrue(s.premi("!"), s.schermata())
        self.assertTrue(s.esegui_fino_a(lambda: b"ENTER SELECTED CHARACTER" in s.video_bytes()),
                        s.schermata())

    def test_run_only_carica_utility_da_disco(self):
        s = SessioneDS990()
        self.assertTrue(s.avvia_fino_al_prompt("R\r"), s.schermata())
        self.assertTrue(s.premi("01/01/80 12:00:00\r"))
        self.assertTrue(s.configura_run_only(), s.schermata())
        self.assertTrue(s.premi('".TIB.MAPDSK"\r'), s.schermata())
        self.assertTrue(s.esegui_fino_a(lambda: b"DISK/DIRECTORY NAME (DS01):" in s.video_bytes()),
                        s.schermata())

    def test_montaggio_esportazione_a3(self):
        s = SessioneDS990()
        self.assertIsInstance(s.ctrl, ControllerA3)
        with tempfile.TemporaryDirectory() as cartella:
            base = Path(cartella) / "base.img"
            uscita = Path(cartella) / "nuovo.img"
            dati = b"\x7A" * (77 * 2 * 26 * 288)
            base.write_bytes(dati)
            s.monta_unita(1, base)
            with self.assertRaises(ValueError):
                s.esporta_unita(1, uscita)
            s.monta_unita(1, base, scrivibile=True)
            with self.assertRaises(FileExistsError):
                s.esporta_unita(1, base)
            s.esporta_unita(1, uscita)
            self.assertEqual(base.read_bytes(), dati)
            self.assertEqual(uscita.read_bytes(), dati)
            hfe = Path(cartella) / "nuovo.HFE"
            s.esporta_unita(1, hfe)
            self.assertEqual(LettoreA3(hfe.read_bytes()).immagine, dati)
            with self.assertRaises(ValueError):
                s.esporta_unita(0, uscita)
            sistema = SessioneDS990(disco=base, sistema_scrivibile=True)
            copia_sistema = Path(cartella) / "sistema.img"
            sistema.esporta_unita(0, copia_sistema)
            self.assertEqual(copia_sistema.read_bytes(), dati)

    def test_boot_menu_prompt_basic_print(self):
        s = SessioneDS990(ctrl_cls=ControllerTask)
        self.assertIsNone(s.ctrl.irq_level)

        # 1) Boot fino al menu TX5.
        self.assertTrue(s.avvia_al_menu(), "menu TX5 non raggiunto")
        self.assertIn("ENTER SELECTED CHARACTER", "\n".join(s.schermata()))
        self.assertGreater(s.ctrl.xfers, 0)

        # 2) Scelta D + CR -> prompt data/ora, caricando TIB/DEVMODE.
        self.assertTrue(s.seleziona_menu("D\r"))
        self.assertTrue(s.attendi_prompt_data_ora(), "prompt data/ora non raggiunto")
        self.assertEqual(hashlib.sha256(bytes(s.m.ram)).hexdigest(), SHA_PROMPT)
        schermo_prompt = "\n".join(s.schermata())
        self.assertIn("TEXAS INSTRUMENTS BASIC VERSION 4.3.0", schermo_prompt)
        self.assertIn("MM/DD/YY HH:MM:SS?", schermo_prompt)
        self.assertEqual(s.leggi_word(0x49A4), 0x17EC)
        self.assertEqual(s.leggi_word(0x49A6), 0x14A8)
        self.assertEqual(len(s.ctrl.task_requests), 2)
        self.assertEqual(s.ctrl.xfers, 271)
        self.assertEqual(s.leggi_word(0x1D46), 0x003C)
        self.assertEqual(s.m.io_processor.bus.read_word(0xF85E), 0x003C)

        # 3) Data/ora -> pronto BASIC.
        self.assertTrue(s.premi("01/01/80 12:00:00\r"))
        s.esegui_fino_a(None, limite=800000)
        # Il pronto BASIC deve essere gia' visibile dopo i passi finali
        # storici: non eseguiamo altre istruzioni prima dello snapshot.
        self.assertIn(b"BYTES FREE", s.video_bytes(),
                      "pronto BASIC non raggiunto")
        self.assertEqual(hashlib.sha256(bytes(s.m.ram)).hexdigest(), SHA_BASIC)
        schermo_basic = "\n".join(s.schermata())
        self.assertIn("TEXAS INSTRUMENTS BASIC, VERSION 4.3.0, 13368 BYTES FREE",
                      schermo_basic)
        # Prompt BASIC "." (0x2E) seguito dal marker 0x7F.
        self.assertEqual(bytes(s.m.ram[0x07B0:0x07B2]), b".\x7f")

        # 4) Comando BASIC con operatore non banale.
        # Negli script storici il controllo del pronto BASIC (run_until)
        # esegue un'istruzione prima di verificare la condizione, gia' vera:
        # mantenerlo per riprodurre lo stesso allineamento temporale.
        self.assertTrue(s.attendi_pronto_basic())
        self.assertTrue(s.premi("PRINT 6*7\r"))
        s.esegui_fino_a(None, limite=800000)
        self.assertEqual(hashlib.sha256(bytes(s.m.ram)).hexdigest(), SHA_COMANDO)
        schermo = s.schermata()
        self.assertIn(".PRINT 6*7", schermo)
        self.assertIn(" 42", schermo)
        self.assertEqual(s.leggi_word(0x082E), 0x0000)

    def test_programma_run_list(self):
        """Programma memorizzato, RUN e LIST senza ERROR #14.

        Riproduce il vecchio errore `LIST`/`ERROR #14` con la sessione
        consolidata: la pausa `limite_finale` dopo ogni comando lascia
        completare RUN prima di digitare LIST.
        """
        s = SessioneDS990(ctrl_cls=ControllerTask)
        self.assertTrue(s.avvia_fino_al_prompt())
        self.assertTrue(s.premi("01/01/80 12:00:00\r"))
        s.esegui_fino_a(None, limite=800000)
        self.assertIn(b"BYTES FREE", s.video_bytes(),
                      "pronto BASIC non raggiunto")
        self.assertEqual(hashlib.sha256(bytes(s.m.ram)).hexdigest(), SHA_BASIC)
        # Stesso allineamento di prove/riproduci.py (un passo del controllo
        # prima del primo comando).
        self.assertTrue(s.attendi_pronto_basic())

        conteggi = {}
        for comando in ("10 PRINT 123", "RUN", "LIST"):
            conteggi[comando] = _premi_misurando(s, comando + "\r")
            s.esegui_fino_a(None, limite=800000)

        # Ogni tasto (inclusa la S di LIST, codice 0x52 variante 2) viene
        # consumato in 1001 istruzioni, senza attese anomale.
        self.assertEqual(TASTI["S"], (0x52, 2))
        for comando, lista in conteggi.items():
            self.assertEqual(
                lista, [1001] * (len(comando) + 1),
                f"consumo tasti anomalo per {comando!r}")

        self.assertEqual(hashlib.sha256(bytes(s.m.ram)).hexdigest(), SHA_LIST)
        schermo = "\n".join(s.schermata())
        self.assertIn(".10 PRINT 123", schermo)
        self.assertIn(".RUN", schermo)
        self.assertIn(" 123", schermo)
        self.assertIn(".LIST", schermo)
        self.assertIn("\n10 PRINT 123", schermo)
        self.assertNotIn("ERROR #14", schermo)
        self.assertEqual(s.leggi_word(0x082E), 0x0000)


if __name__ == "__main__":
    unittest.main()
