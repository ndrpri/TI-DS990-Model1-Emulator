#!/usr/bin/env python3
"""Test unitari dei moduli periferici consolidati dell'emulatore DS990/1.

Coprono:

- `fdc.py`: protocollo di boot W=0x0012, protocollo task W>=0x0014, coda
  FIFO delle risposte, IRQ9, mapping cilindro/testina/settore -> ADU fisico;
- `tastiera.py`: matrice completa, varianti e linee CRU 0x90..0x9F;
- `video.py`: font TMS4710NL, buffer 24x80, marker 0x7F, bitmap.

Le prove usano dati sintetici per FDC e RAM; il font e' il dump autentico
TMS4710NL.BIN.
"""

from __future__ import annotations

import os
import sys
import unittest
import zlib
from binascii import crc_hqx
from collections import Counter, deque
from pathlib import Path
from struct import pack, unpack_from
from unittest.mock import patch

PROGETTO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGETTO / "emulatore"))

import fdc  # noqa: E402
from ds990 import DS990Model1  # noqa: E402
from lettore_a3 import LettoreA3  # noqa: E402
from percorsi import FONT_VDU, IO_ROMS  # noqa: E402
from processore_io import ProcessoreIO  # noqa: E402
import tastiera  # noqa: E402
import video  # noqa: E402

TEST_FIRMWARE = os.environ.get("DS990_INTEGRATION_TESTS") == "1"
ROM_IO_DISPONIBILI = TEST_FIRMWARE and all(
    (IO_ROMS / nome).is_file() for nome in ("2267377-1.u11", "2267377-2.u9")
)


def invia_parola(ctrl: fdc.ControllerFDC, word: int) -> None:
    """Simula la scrittura CRU di una word (16 bit, 0x50..0x5F)."""
    for i in range(16):
        ctrl.write_cb(0x50 + i, (word >> i) & 1)


def leggi_parola(ctrl: fdc.ControllerFDC) -> int:
    """Simula la lettura CRU di una word (16 bit, 0x50..0x5F)."""
    word = 0
    for i in range(16):
        bit = ctrl.cru_in(0x50 + i)
        ctrl.read_cb(0x50 + i, bit)
        word |= (bit & 1) << i
    return word


class TestLettoreA3(unittest.TestCase):
    def test_marca_id_dati_e_crc_dsdd(self):
        immagine = bytearray(77 * 2 * 26 * 288)
        dati = bytes(i % 251 for i in range(288))
        immagine[26 * 288:27 * 288] = dati
        lettore = LettoreA3(immagine, lato=1)
        lettore.uscita_cru(4, 0)
        self.assertFalse(lettore.crc_valido)
        self.assertEqual(lettore.leggi(), 0x550A)
        ident = pack(">HHH", 0x0800, 0x1A00, 0x0120)
        self.assertEqual([lettore.leggi() for _ in range(3)], fdc.wordize(ident))
        crc = lettore.leggi()
        self.assertEqual(crc_hqx(b"\x0a" + ident + pack(">H", crc), 0xFFFF), 0)
        lettore.uscita_cru(4, 1)
        self.assertTrue(lettore.crc_valido)
        lettore.uscita_cru(4, 0)
        self.assertFalse(lettore.crc_valido)
        self.assertEqual(lettore.leggi(), 0x550B)
        self.assertEqual([lettore.leggi() for _ in range(144)], fdc.wordize(dati))
        self.assertFalse(lettore.crc_valido)
        crc = lettore.leggi()
        self.assertEqual(crc_hqx(b"\x0b" + dati + pack(">H", crc), 0xFFFF), 0)
        self.assertEqual(lettore.leggi(), 0x5555)
        self.assertTrue(lettore.crc_valido)

    def test_geometria(self):
        with self.assertRaises(ValueError):
            LettoreA3(bytes(288))
        with self.assertRaises(ValueError):
            LettoreA3(bytes(77 * 26 * 128), lato=1)

    @unittest.skipUnless(ROM_IO_DISPONIBILI, "Optional local A2 ROMs required")
    def test_sssd_attraversa_traccia_e_ritorna_a_zero(self):
        io = ProcessoreIO.da_dump(IO_ROMS)
        disco = bytes(i % 251 for i in range(77 * 26 * 128))
        io.bus.lettore = LettoreA3(disco)
        io.scambia([0x12, 0, 0x0E00, 0, 0xA0, 0x6C0, 0, 0, 0x100])
        for cilindro, settore, n in ((0, 25, 3), (3, 8, 2), (0, 1, 1)):
            with self.subTest(cilindro=cilindro, settore=settore):
                frame = [0x12, 0, 0x0A00, 0, 0xA0, n * 128, 0, cilindro, 0x100 + settore]
                risposta = io.scambia(frame)
                inizio = (cilindro * 26 + settore - 1) * 128
                self.assertEqual(risposta[1], 0)
                self.assertEqual(risposta[6], n * 128)
                self.assertEqual(risposta[9:], fdc.wordize(disco[inizio:inizio + n * 128]))
                self.assertEqual(io.bus.lettore.cilindro, (inizio // 128 + n - 1) // 26)
                self.assertEqual(io.bus.cru_in(5), int(io.bus.lettore.cilindro == 0))


@unittest.skipUnless(ROM_IO_DISPONIBILI, "Optional local A2 ROMs required")
class TestProcessoreIO(unittest.TestCase):
    def test_boot_e_task_sulla_stessa_cpu(self):
        io = ProcessoreIO.da_dump(IO_ROMS)
        ctrl = fdc.ControllerTask(b"")
        ctrl.io_processor = io

        def scambia(frame):
            for word in frame:
                invia_parola(ctrl, word)
            self.assertEqual(ctrl.irq_level, 9)
            resp = [leggi_parola(ctrl) for _ in range(9)]
            self.assertIsNone(ctrl.irq_level)
            return resp

        self.assertEqual((io.cpu.wp, io.cpu.pc), (0x0022, 0x00A4))
        boot = [0x12, 0, 0x0E00, 0, 0x00A0, 0x06C0, 0, 0, 0x0100]
        self.assertEqual(scambia(boot), boot)
        self.assertEqual(io.cpu.pc, 0x0108)
        valore_iniziale = io.bus.read_word(0xF85E)
        for comando in (0x2800, 0x2801):
            frame = [0x12, 0, comando, 0, 0x1D46, 0, 0, 0, 0xF85E]
            self.assertEqual(scambia(frame), frame)
            self.assertEqual(io.bus.read_word(0xF85E), valore_iniziale)

        for comando, valore in ((0x2800, 0x003C), (0x2801, 0x1234)):
            frame = [0x14, 0, comando, 0, 0x1D46, 0, 2, 0, 0xF85E, valore]
            self.assertEqual(scambia(frame), [0x12, *frame[1:9]])
            self.assertEqual(io.bus.read_word(0xF85E), valore)

        for comando in (0x0E01, 0x0E02, 0x0E03):
            self.assertEqual(scambia([0x12, 0, comando, 0, *boot[4:]]),
                             [0x12, 5, comando, 0x4000, *boot[4:]])
        self.assertEqual(ctrl.xfers, 8)
        self.assertEqual(len(ctrl.task_requests), 2)

    def test_lettura_0a00_con_stream_sintetico(self):
        boot = [0x12, 0, 0x0E00, 0, 0x00A0, 0x06C0, 0, 0, 0x0100]
        frame = [0x12, 0, 0x0A00, 0, 0x00A0, 0x0080, 0, 0, 0x0100]
        dati = list(range(0x6601, 0x6641))
        flusso = [0xFE, 0, 0, 0, 0, 0xFB, *dati, 0, 0]
        errore = [0x12, 9, 0x0A00, 0x4000, *frame[4:]]
        percorso_lettura = {
            0x05F2: 1, 0x05FA: 1, 0x0602: 1, 0x05AC: 1, 0x05B0: 1,
            0x0BFA: 1, 0x0C22: 64, 0x0C2A: 1, 0x0C2E: 1,
        }
        frame_lungo = [0x12, 0, 0x0A00, 0, 0xEC86, 0x0120, 0, 0, 0x0100]
        dati_lunghi = list(range(0x6601, 0x6691))
        flusso_lungo = [0x550A, 0, 0x1A00, 0x0120, 0, 0, 0x550B, *dati_lunghi, 0, 0]
        for richiesta, sequenza, cru12, forza_r5, atteso, letture in (
            (frame, [], 0, False, errore, {0x05F2: 1025}),
            (frame, flusso, 0, False, errore, {**percorso_lettura, 0x05F2: 1026}),
            (frame, flusso, 1, False,
             [0x92, 0, 0x0A00, 0, 0x00A0, 0x0080, 0x0080, 0, 0x0100, *dati],
             percorso_lettura),
            (frame_lungo, flusso_lungo, 1, True,
             [0x0132, 0, 0x0A00, 0, 0xEC86, 0x0120, 0x0120, 0, 0x0100, *dati_lunghi],
             {0x058C: 1, 0x0594: 1, 0x059C: 1, 0x05A4: 1, 0x05AC: 1, 0x05B0: 1,
              0x0C1A: 1, 0x0C22: 144, 0x0C2A: 1, 0x0C2E: 1}),
        ):
            with self.subTest(stream=bool(sequenza), cru12=cru12, forza_r5=forza_r5):
                io = ProcessoreIO.da_dump(IO_ROMS)
                io.scambia(boot)
                io.bus.ingressi_cru[0x12] = cru12
                fifo = deque(sequenza)
                conteggio = Counter()
                leggi_bus = io.bus.read_word
                pc = 0

                def osserva(cpu, indirizzo, opcode):
                    nonlocal pc
                    pc = indirizzo
                    if forza_r5 and pc == 0x0352:
                        # Solo per raggiungere il ramo a 288 byte in isolamento.
                        cpu.w(5, 2)

                def leggi(addr):
                    if addr == 0x8010:
                        conteggio[pc] += 1
                        return fifo.popleft() if fifo else 0
                    return leggi_bus(addr)

                io.cpu.trace = osserva
                with patch.object(io.bus, "read_word", leggi):
                    self.assertEqual(io.scambia(richiesta), atteso)
                self.assertEqual(conteggio, letture)
                self.assertFalse(fifo)


class TestTastiera(unittest.TestCase):
    def test_matrice_completa(self):
        # Tutti i caratteri ASCII stampabili hanno una voce nella matrice.
        for c in range(0x20, 0x7F):
            self.assertIn(chr(c), tastiera.TASTI, chr(c))
        # Voci chiave verificate sul firmware (tabella a 0x27A1 in RAM).
        self.assertEqual(tastiera.TASTI["D"], (0x5A, 2))
        self.assertEqual(tastiera.TASTI["*"], (0x5C, 2))
        self.assertEqual(tastiera.TASTI["("], (0x54, 2))
        self.assertEqual(tastiera.TASTI[")"], (0x4C, 2))
        self.assertEqual(tastiera.TASTI["["], (0x44, 2))
        self.assertEqual(tastiera.TASTI["\r"], (0x4E, 1))
        self.assertEqual(tastiera.TASTI["\n"], (0x4E, 1))
        self.assertEqual(tastiera.TASTI["\t"], (0x46, 1))
        self.assertEqual(tastiera.TASTI["\x7f"], (0x45, 3))

    def test_codifica(self):
        self.assertEqual(tastiera.codifica("6"), (0x68, 1))
        with self.assertRaises(KeyError):
            tastiera.codifica("\x00")

    def test_configura_cru(self):
        class MacchinaFinta:
            def __init__(self):
                self.ingressi = {}

            def imposta_ingresso_cru(self, bit, valore):
                self.ingressi[bit] = valore

        # Variante 2 (shift): 0x99=0, 0x98=1, 0x97=1.
        mac = MacchinaFinta()
        tastiera.configura_cru(mac, 0x5C, 2)
        for i in range(7):
            self.assertEqual(mac.ingressi[0x90 + i], (0x5C >> i) & 1)
        self.assertEqual(mac.ingressi[0x99], 0)
        self.assertEqual(mac.ingressi[0x98], 1)
        self.assertEqual(mac.ingressi[0x97], 1)
        self.assertEqual(mac.ingressi[0x9C], 1)
        self.assertEqual(mac.ingressi[0x9A], 0)

        # Variante 1 (minuscole/cifre): 0x99=0, 0x98=0, 0x97=0.
        mac = MacchinaFinta()
        tastiera.configura_cru(mac, 0x4E, 1)
        self.assertEqual((mac.ingressi[0x99], mac.ingressi[0x98],
                          mac.ingressi[0x97]), (0, 0, 0))


@unittest.skipUnless(TEST_FIRMWARE and FONT_VDU.is_file(), "Optional TMS4710NL test")
class TestVideo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.font = video.carica_font()

    def test_font_tms4710(self):
        f = self.font
        self.assertEqual(len(f), 1024)
        self.assertEqual(video.glifo(f, ord("A")),
                         bytes.fromhex("001c22223e222222"))
        self.assertEqual(video.glifo(f, ord("1")),
                         bytes.fromhex("000818080808081c"))
        self.assertEqual(video.glifo(f, ord(".")),
                         bytes.fromhex("0000000000001818"))
        self.assertEqual(video.glifo(f, ord("*")),
                         bytes.fromhex("0000081c3e1c0800"))
        self.assertEqual(video.glifo(f, ord("T")),
                         bytes.fromhex("003e080808080808"))
        self.assertEqual(video.glifo(f, ord("I")),
                         bytes.fromhex("001c08080808081c"))
        # Marker/cursore e spazio non hanno glifo nel generatore.
        for codice in (0x00, 0x20, 0x7F):
            self.assertEqual(video.glifo(f, codice), b"\x00" * 8)

    def test_buffer_24x80(self):
        ram = bytearray(0x10000)
        for r in range(video.RIGHE):
            for c in range(video.COLONNE):
                ram[video.VIDEO_BASE + r * video.COLONNE + c] = 0x20
        ram[video.VIDEO_BASE + 2 * 80 + 3] = ord("A")
        ram[video.VIDEO_BASE + 23 * 80 + 79] = video.MARKER
        righe = video.righe_ram(bytes(ram))
        self.assertEqual(len(righe), 24)
        self.assertTrue(all(len(r) == 80 for r in righe))
        self.assertEqual(righe[2][3], ord("A"))
        schermo = video.testo_schermo(bytes(ram), solo_non_vuote=True)
        self.assertEqual(len(schermo), 2)
        self.assertEqual(schermo[0][3], "A")
        self.assertEqual(video.cursore(bytes(ram)), [(23, 79)])

    def test_bitmap(self):
        ram = bytearray(0x10000)
        for i in range(24 * 80):
            ram[video.VIDEO_BASE + i] = 0x20
        ram[video.VIDEO_BASE] = ord("A") | 0x80
        self.assertEqual(video.testo_schermo(bytes(ram))[0][0], "A")
        bmp = video.bitmap_da_ram(bytes(ram), self.font)
        self.assertEqual(len(bmp), 24 * 8)
        self.assertTrue(all(len(r) == 80 for r in bmp))
        self.assertEqual(bytes(bmp[0][:1]), video.glifo(self.font, ord("A"))[:1])
        self.assertEqual(bytes(bmp[7][:1]), video.glifo(self.font, ord("A"))[7:8])
        self.assertEqual(bmp[0][1], 0)

    def test_png_cursore_intensita_e_spegnimento_cru(self):
        m = DS990Model1()
        vram = b"\x7fO\xcf" + b" " * (24 * 80 - 3)

        def pixel():
            png = video.png_schermo(vram, self.font, acceso=m.video_acceso,
                                    cursore_inverso=m.cursore_inverso)
            self.assertEqual(unpack_from(">II", png, 16), (640, 192))
            lunghezza = unpack_from(">I", png, 33)[0]
            self.assertEqual(png[37:41], b"IDAT")
            return zlib.decompress(png[41:41 + lunghezza])

        self.assertEqual(pixel(), bytes(641 * 192))
        m.cru_out(0xA5, 1)
        normale = pixel()
        self.assertEqual(set(normale[642:650]), {0, 255})
        self.assertEqual(set(normale[650:658]), {0, 255})
        self.assertEqual(set(normale[658:666]), {0, 128})
        m.cru_out(0xA6, 1)
        inverso = pixel()
        self.assertEqual(inverso[642:650], bytes(255 - p for p in normale[642:650]))
        self.assertEqual(inverso[650:666], normale[650:666])
        m.cru_out(0xA5, 0)
        self.assertEqual(pixel(), bytes(641 * 192))
        nuova = m.nuova_accensione()
        self.assertFalse(nuova.video_acceso)
        self.assertFalse(nuova.cursore_inverso)


class TestFDC(unittest.TestCase):
    def setUp(self):
        # Disco sintetico: 4 tracce x 26 settori x 288 B con byte distinti.
        self.disk = bytes((i * 7 + 3) & 0xFF for i in range(4 * 26 * 288))
        self.track_word = (0 << 11) | 1  # cilindro 1, testina 0 -> track 2
        self.settore = 5
        self.adu = (1 * 2 + 0) * 26 + self.settore
        self.params = [0x0000, 0x0A00, 0x0000, 0x2000, 288, 0x0000,
                       self.track_word, 0x0100 | self.settore]

    def test_wordize(self):
        self.assertEqual(fdc.wordize(b"\x12\x34\x56"), [0x1234, 0x5600])
        self.assertEqual(fdc.wordize(b""), [])

    def test_boot_lettura_settore(self):
        ctrl = fdc.ControllerFDC(self.disk)
        invia_parola(ctrl, 0x0012)
        for p in self.params:
            invia_parola(ctrl, p)
        # Risposta: byte count, header a 8 word, dati big-endian.
        self.assertEqual(len(ctrl.in_words), 1 + 8 + 144)
        self.assertEqual(leggi_parola(ctrl), 0x0012 + 288)
        hdr = [leggi_parola(ctrl) for _ in range(8)]
        self.assertEqual(hdr[0], 0x0000)
        self.assertEqual(hdr[1:], self.params[1:])
        parole = [leggi_parola(ctrl) for _ in range(144)]
        atteso = fdc.wordize(self.disk[self.adu * 288:(self.adu + 1) * 288])
        self.assertEqual(parole, atteso)
        self.assertEqual(ctrl.cru_in(0x48), 1)

    def test_fase1_disco(self):
        # Comando 0x0E dell'I/O Processor (0676): W=0x0012, header in eco
        # per 0E00; 0E01..0E03 riportano H0=0x0005, H2=0x4000; nessuna extra.
        ctrl = fdc.ControllerFDC(self.disk)
        params = list(self.params)
        params[1] = 0x0E00
        ctrl._prepara(params)
        self.assertEqual(ctrl.in_words, [0x0012] + params)
        for i in (1, 2, 3):
            params[1] = 0x0E00 | i
            ctrl._prepara(params)
            atteso = [0x0005] + params[1:2] + [0x4000] + params[3:]
            self.assertEqual(ctrl.in_words, [0x0012] + atteso)
        # Verifica anche il percorso via ControllerTask (frame W=0x0012).
        task = fdc.ControllerTask(self.disk)
        invia_parola(task, 0x0012)
        for w in [0x0000, 0x0E03, 0x0000, 0x00A0,
                  0x06C0, 0x0000, 0x0000, 0x0100]:
            invia_parola(task, w)
        self.assertEqual(leggi_parola(task), 0x0012)
        self.assertEqual([leggi_parola(task) for _ in range(8)],
                         [0x0005, 0x0E03, 0x4000, 0x00A0,
                          0x06C0, 0x0000, 0x0000, 0x0100])
        self.assertEqual(task.in_words, [])

    def test_risposta_comando_0e(self):
        hdr = [0x0000, 0x0E02, 0x0000, 0x00A0,
               0x06C0, 0x0000, 0x0000, 0x0100]
        w, h, d = fdc.risposta_comando_0e(hdr)
        self.assertEqual(w, 0x0012)
        self.assertEqual(h, [0x0005, 0x0E02, 0x4000, 0x00A0,
                             0x06C0, 0x0000, 0x0000, 0x0100])
        self.assertEqual(d, [])
        hdr00 = [0x0000, 0x0E00, 0x0000, 0x00A0,
                 0x06C0, 0x0000, 0x0000, 0x0100]
        self.assertEqual(fdc.risposta_comando_0e(hdr00),
                         (0x0012, hdr00, []))

    def test_task_fifo_e_irq9(self):
        chiamate = []

        def responder(hdr, data):
            chiamate.append((list(hdr), list(data)))
            return [0x0000, hdr[1], 0x0000, hdr[3], 0x0000, 0x0002,
                    0x0000, hdr[7]], [0x1234]

        ctrl = fdc.ControllerTask(self.disk, responder=responder)
        hdr = [0x2800, 0x0001, 0x0000, 0x1D46, 0x0000, 0x0002,
               0x0000, 0xF85E]
        # Due richieste accodate prima di consumare le risposte.
        for dato in (0x003C, 0x003D):
            invia_parola(ctrl, 0x0014)  # W - 0x12 = 2 byte -> 1 word dati
            for w in hdr:
                invia_parola(ctrl, w)
            invia_parola(ctrl, dato)
        self.assertEqual(len(chiamate), 2)
        self.assertEqual(len(ctrl.resp_queue), 1)
        self.assertEqual(ctrl.irq_level, 9)
        # Testa della coda: W=0x14, header, dato.
        self.assertEqual(leggi_parola(ctrl), 0x0014)
        h = [leggi_parola(ctrl) for _ in range(8)]
        self.assertEqual(h[0], 0x0000)
        self.assertEqual(h[5], 0x0002)
        self.assertEqual(leggi_parola(ctrl), 0x1234)
        # Resta la seconda risposta, ancora con IRQ9 alto.
        self.assertEqual(ctrl.irq_level, 9)
        self.assertEqual(leggi_parola(ctrl), 0x0014)
        for _ in range(8):
            leggi_parola(ctrl)
        self.assertEqual(leggi_parola(ctrl), 0x1234)
        # Coda esaurita: IRQ9 scende.
        self.assertIsNone(ctrl.irq_level)
        self.assertEqual(ctrl.cru_in(0x48), 1)
        self.assertEqual(len(ctrl.task_requests), 2)

    def test_risposta_diretta_28xx(self):
        # Protocollo reale per H1=0x28xx ricavato da trace su ioA.bin
        # (frame W=0x0014 con H3=0x1D46, H5=2, H7=0xF85E, extra 0x003C):
        # W=0x0012, 8 header in eco invariati e nessuna extra.
        hdr = [0x0000, 0x2800, 0x0000, 0x1D46, 0x0000, 0x0002, 0x0000, 0xF85E]
        w, h, d = fdc.risposta_diretta_28xx(hdr)
        self.assertEqual(w, 0x0012)
        self.assertEqual(h, hdr)
        self.assertEqual(d, [])
        ctrl = fdc.ControllerTask(self.disk)
        invia_parola(ctrl, 0x0014)
        for x in hdr:
            invia_parola(ctrl, x)
        invia_parola(ctrl, 0x003C)
        self.assertEqual(leggi_parola(ctrl), 0x0012)
        self.assertEqual([leggi_parola(ctrl) for _ in range(8)], hdr)
        # La coda e' esaurita dopo l'ottava header: nessuna extra.
        self.assertEqual(ctrl.in_words, [])
        self.assertIsNone(ctrl.irq_level)
        self.assertEqual(len(ctrl.task_requests), 1)

    def test_risposta_eco_provvisoria(self):
        # Fallback dichiarato per i comandi non 0x28xx: H0=0, dati in eco.
        hdr = [0x0A00, 0x1111, 0x0000, 0x1D46, 0x0000, 0x0002, 0x0000, 0xF85E]
        data = [0x003C]
        h, d = fdc.risposta_eco_provvisoria(hdr, data)
        self.assertEqual(h, [0x0000] + hdr[1:])
        self.assertEqual(d, data)
        ctrl = fdc.ControllerTask(self.disk)
        invia_parola(ctrl, 0x0014)
        for w in hdr:
            invia_parola(ctrl, w)
        invia_parola(ctrl, 0x003C)
        self.assertEqual(leggi_parola(ctrl), 0x0014)
        for _ in range(8):
            leggi_parola(ctrl)
        self.assertEqual(leggi_parola(ctrl), 0x003C)


if __name__ == "__main__":
    unittest.main()
